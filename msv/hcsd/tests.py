import base64
import datetime
import io
import shutil
import tempfile
from unittest import mock
from urllib.parse import unquote

from django.contrib.auth.models import Group, User
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.http import content_disposition_header
from PIL import Image

from .medical_waste_pdf import pdf_filename
from .models import MedicalFacility as Facility
from .models import MedicalWasteInspection as Report


def _contract_data(**overrides):
    data = {
        'inspector_name': 'مفتش', 'inspection_date': '2026-11-05',
        'inspection_type': Report.TYPE_CONTRACT, 'visit_type': Report.VISIT_PERIODIC,
        'point_1': 'yes', 'point_2': 'no', 'point_3': 'yes', 'point_4': 'no',
        'contract_action': Report.ACTION_NOTICE, 'notice_days': '7', 'submit_action': 'save',
    }
    data.update(overrides)
    return data


class MedicalWasteBase(TestCase):
    def setUp(self):
        media = tempfile.mkdtemp(prefix='msv_mw_test_')
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        override = override_settings(MEDIA_ROOT=media)
        override.enable()
        self.addCleanup(override.disable)
        self.admin = User.objects.create_superuser('mw_admin', password='x')
        self.facility = Facility.objects.create(
            name='عيادة الاختبار', license_number='123', address='الشارقة', phone='065000000',
        )
        self.client.force_login(self.admin)
        # No browser here: the real rendering needs Chrome/Edge on the machine.
        patcher = mock.patch('hcsd.medical_waste_pdf._render_pdf_bytes', return_value=b'%PDF-test')
        self.render_pdf = patcher.start()
        self.addCleanup(patcher.stop)
        browser = mock.patch('hcsd.medical_waste_pdf._find_browser', return_value='browser')
        browser.start()
        self.addCleanup(browser.stop)

    def _data(self, **overrides):
        return _contract_data(facility=str(self.facility.pk), **overrides)

    def _report(self, **overrides):
        fields = {
            'inspector_name': 'مفتش', 'inspection_date': datetime.date(2026, 11, 5),
            'facility_name': 'عيادة', 'inspection_type': Report.TYPE_NO_WASTE,
        }
        fields.update(overrides)
        return Report.objects.create(**fields)


class MedicalWasteFormTests(MedicalWasteBase):
    def test_contract_report_is_saved_with_pdf(self):
        response = self.client.post(reverse('medical_waste_create'), self._data())
        report = Report.objects.get()
        self.assertRedirects(response, reverse('medical_waste_detail', args=[report.pk]))
        self.assertEqual(report.created_by, self.admin)
        self.assertEqual(
            (report.point_1, report.point_2, report.point_3, report.point_4),
            (True, False, True, False),
        )
        self.assertEqual(report.notice_days, 7)
        self.assertTrue(report.pdf_file.storage.exists(report.pdf_file.name))
        self.assertIn('medical_waste/reports/', report.pdf_file.name)

    def test_save_and_print_goes_to_autoprint(self):
        response = self.client.post(reverse('medical_waste_create'), self._data(submit_action='save_print'))
        report = Report.objects.get()
        self.assertEqual(response.url, f"{reverse('medical_waste_print', args=[report.pk])}?autoprint=1")
        self.assertContains(self.client.get(response.url), 'window.print()')

    def test_contract_type_requires_its_fields(self):
        data = self._data(visit_type='', point_3='', contract_action='notice', notice_days='')
        response = self.client.post(reverse('medical_waste_create'), data)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Report.objects.exists())
        for field in ('visit_type', 'point_3', 'notice_days'):
            self.assertIn(field, response.context['form'].errors)

    def test_expired_waste_requires_a_waste_type(self):
        response = self.client.post(reverse('medical_waste_create'), {
            'inspector_name': 'مفتش', 'inspection_date': '2026-11-05', 'facility': self.facility.pk,
            'inspection_type': Report.TYPE_EXPIRED,
        })
        self.assertIn('waste_medicines', response.context['form'].errors)
        self.assertFalse(Report.objects.exists())

    def test_changing_type_drops_the_other_types_answers(self):
        report = self._report(
            inspection_type=Report.TYPE_CONTRACT, visit_type=Report.VISIT_PERIODIC, point_1=True,
            contract_action=Report.ACTION_COMPLIANT,
        )
        self.client.post(reverse('medical_waste_edit', args=[report.pk]), self._data(
            inspection_type=Report.TYPE_EXPIRED, waste_cosmetics='on', estimated_weight='5 كجم',
            letter_action='on', notice_days='abc',
        ))
        report.refresh_from_db()
        self.assertEqual(report.inspection_type, Report.TYPE_EXPIRED)
        self.assertTrue(report.waste_cosmetics)
        self.assertEqual((report.visit_type, report.point_1, report.notice_days), ('', None, None))

    def test_only_writers_can_fill_the_form(self):
        viewer = User.objects.create_user('mw_viewer', password='x')
        self.client.force_login(viewer)
        self.assertEqual(self.client.post(reverse('medical_waste_create'), self._data()).status_code, 403)
        self.assertFalse(Report.objects.exists())

    def test_anonymous_is_sent_to_login(self):
        self.client.logout()
        for name, args in (('medical_waste_home', []), ('medical_waste_create', [])):
            self.assertIn('/login/', self.client.get(reverse(name, args=args)).url)

    def test_pdf_failure_keeps_the_report_and_says_so(self):
        self.render_pdf.side_effect = OSError('boom')
        response = self.client.post(reverse('medical_waste_create'), self._data(), follow=True)
        self.assertEqual(Report.objects.get().pdf_file.name, '')
        self.assertContains(response, 'تعذّر إنشاء نسخة PDF')

    def test_facility_text_is_escaped_in_print(self):
        report = self._report(facility_name='<script>alert(1)</script>')
        response = self.client.get(reverse('medical_waste_print', args=[report.pk]))
        self.assertNotContains(response, '<script>alert(1)')


def _signature_data_url(fmt='PNG', size=(120, 40)):
    buffer = io.BytesIO()
    Image.new('RGBA' if fmt == 'PNG' else 'RGB', size, (11, 42, 107)).save(buffer, format=fmt)
    return 'data:image/png;base64,' + base64.b64encode(buffer.getvalue()).decode()


class MedicalWasteSignatureTests(MedicalWasteBase):
    def _create(self, **fields):
        self.client.post(reverse('medical_waste_create'), self._data(**fields))
        return Report.objects.get()

    def test_drawn_signature_is_saved_as_an_image(self):
        report = self._create(inspector_signature_data=_signature_data_url())
        self.assertTrue(report.inspector_signature.name.endswith('.png'))
        self.assertEqual(Image.open(report.inspector_signature.path).format, 'PNG')
        self.assertFalse(report.representative_signature)

    def test_bad_signatures_are_rejected(self):
        bad_values = (
            'data:image/png;base64,not-base64!',
            'data:image/svg+xml;base64,' + base64.b64encode(b'<svg onload="x()"/>').decode(),
            'data:image/png;base64,' + base64.b64encode(b'not an image').decode(),
            _signature_data_url('JPEG'),
            _signature_data_url(size=(2000, 40)),
        )
        for value in bad_values:
            response = self.client.post(
                reverse('medical_waste_create'), self._data(inspector_signature_data=value),
            )
            self.assertIn('inspector_signature_data', response.context['form'].errors, value[:40])
        self.assertFalse(Report.objects.exists())

    def test_edit_keeps_replaces_and_clears_the_signature(self):
        report = self._create(inspector_signature_data=_signature_data_url())
        first, storage = report.inspector_signature.name, report.inspector_signature.storage
        url = reverse('medical_waste_edit', args=[report.pk])

        self.client.post(url, self._data())
        report.refresh_from_db()
        self.assertEqual(report.inspector_signature.name, first)

        self.client.post(url, self._data(inspector_signature_data=_signature_data_url(size=(90, 30))))
        report.refresh_from_db()
        second = report.inspector_signature.name
        self.assertNotEqual(second, first)
        self.assertFalse(storage.exists(first))

        self.client.post(url, self._data(inspector_signature_clear='1'))
        report.refresh_from_db()
        self.assertFalse(report.inspector_signature)
        self.assertFalse(storage.exists(second))


class MedicalWasteArchiveTests(MedicalWasteBase):
    def test_filters(self):
        wanted = self._report(facility_name='مستشفى النور', inspector_name='سالم', license_number='CN-5521')
        self._report(facility_name='عيادة', inspector_name='خالد', inspection_date=datetime.date(2026, 1, 1))
        for params in ({'facility': 'النور'}, {'license': '5521'}, {'date_from': '2026-06-01'}):
            page = self.client.get(reverse('medical_waste_home'), params).context['page']
            self.assertEqual(list(page.object_list), [wanted], params)

    def test_delete_is_admin_only_post_and_removes_files(self):
        report = self._report()
        report.pdf_file.save('r.pdf', ContentFile(b'x'))
        name, storage = report.pdf_file.name, report.pdf_file.storage
        url = reverse('medical_waste_delete', args=[report.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.force_login(User.objects.create_user('mw_viewer', password='x'))
        self.assertEqual(self.client.post(url).status_code, 403)
        self.assertTrue(Report.objects.filter(pk=report.pk).exists())
        self.client.force_login(self.admin)
        self.client.post(url)
        self.assertFalse(Report.objects.filter(pk=report.pk).exists())
        self.assertFalse(storage.exists(name))

    def test_pdf_filename_has_date_facility_and_number(self):
        report = self._report(facility_name='a/b:c')
        self.assertEqual(pdf_filename(report), f'2026-11-05 - abc - تقرير {report.pk}.pdf')


class MedicalFacilityTests(MedicalWasteBase):
    def test_report_takes_the_facility_data(self):
        self.client.post(reverse('medical_waste_create'), self._data())
        report = Report.objects.get()
        self.assertEqual(report.facility, self.facility)
        self.assertEqual(
            (report.facility_name, report.license_number, report.address, report.phone),
            ('عيادة الاختبار', '123', 'الشارقة', '065000000'),
        )

    def test_report_needs_a_facility(self):
        response = self.client.post(reverse('medical_waste_create'), _contract_data())
        self.assertIn('facility', response.context['form'].errors)
        self.assertFalse(Report.objects.exists())

    def test_new_report_from_a_facility_preselects_it(self):
        url = f"{reverse('medical_waste_create')}?facility={self.facility.pk}"
        form = self.client.get(url).context['form']
        self.assertEqual(form['facility'].value(), self.facility.pk)
        form = self.client.get(f"{reverse('medical_waste_create')}?facility=abc").context['form']
        self.assertIsNone(form['facility'].value())

    def test_editing_a_facility_keeps_saved_reports(self):
        self.client.post(reverse('medical_waste_create'), self._data())
        self.client.post(reverse('medical_facility_edit', args=[self.facility.pk]), {'name': 'اسم جديد'})
        self.facility.refresh_from_db()
        self.assertEqual(self.facility.name, 'اسم جديد')
        self.assertEqual(Report.objects.get().facility_name, 'عيادة الاختبار')

    def test_create_and_duplicate_license(self):
        response = self.client.post(reverse('medical_facility_create'), {'name': ' صيدلية ', 'license_number': '77'})
        created = Facility.objects.get(license_number='77')
        self.assertRedirects(response, reverse('medical_facility_detail', args=[created.pk]))
        self.assertEqual(created.name, 'صيدلية')
        response = self.client.post(reverse('medical_facility_create'), {'name': 'أخرى', 'license_number': '77'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Facility.objects.filter(license_number='77').count(), 1)
        Facility.objects.create(name='بدون رخصة 1')
        self.client.post(reverse('medical_facility_create'), {'name': 'بدون رخصة 2'})
        self.assertEqual(Facility.objects.filter(license_number='').count(), 2)

    def test_list_search_and_detail(self):
        Facility.objects.create(name='مستشفى النور', license_number='CN-9')
        page = self.client.get(reverse('medical_facility_list'), {'q': 'CN-9'}).context['page']
        self.assertEqual([f.name for f in page.object_list], ['مستشفى النور'])
        self.client.post(reverse('medical_waste_create'), self._data())
        response = self.client.get(reverse('medical_facility_detail', args=[self.facility.pk]))
        self.assertEqual(list(response.context['reports']), list(Report.objects.all()))

    def test_location_accepts_only_google_maps_links(self):
        url = reverse('medical_facility_edit', args=[self.facility.pk])
        for link in ('https://evil.com/maps', 'https://google.evil.com/maps', 'javascript:alert(1)'):
            response = self.client.post(url, {'name': 'عيادة', 'google_maps_url': link})
            self.assertIn('google_maps_url', response.context['form'].errors, link)
        link = 'https://maps.app.goo.gl/AbC123'
        self.client.post(url, {'name': 'عيادة', 'google_maps_url': link})
        self.facility.refresh_from_db()
        self.assertEqual(self.facility.google_maps_url, link)
        self.assertContains(self.client.get(reverse('medical_facility_detail', args=[self.facility.pk])), link)

    def test_email_is_optional_and_checked(self):
        url = reverse('medical_facility_edit', args=[self.facility.pk])
        response = self.client.post(url, {'name': 'عيادة', 'email': 'not-an-email'})
        self.assertIn('email', response.context['form'].errors)
        self.client.post(url, {'name': 'عيادة', 'email': ' Clinic@Example.com '})
        self.facility.refresh_from_db()
        self.assertEqual(self.facility.email, 'clinic@example.com')
        self.client.post(url, {'name': 'عيادة'})
        self.facility.refresh_from_db()
        self.assertEqual(self.facility.email, '')

    def test_delete_only_without_reports_and_by_admin(self):
        self.client.post(reverse('medical_waste_create'), self._data())
        self.client.post(reverse('medical_facility_delete', args=[self.facility.pk]))
        self.assertTrue(Facility.objects.filter(pk=self.facility.pk).exists())
        empty = Facility.objects.create(name='فارغة')
        url = reverse('medical_facility_delete', args=[empty.pk])
        self.client.force_login(User.objects.create_user('mw_viewer', password='x'))
        self.assertEqual(self.client.post(url).status_code, 403)
        self.assertEqual(self.client.post(reverse('medical_facility_create'), {'name': 'x'}).status_code, 403)
        self.client.force_login(self.admin)
        self.client.post(url)
        self.assertFalse(Facility.objects.filter(pk=empty.pk).exists())


class MedicalWasteReadAccessTests(TestCase):
    def test_any_logged_in_user_can_read_the_archive(self):
        reader = User.objects.create_user('mw_reader', password='x')
        reader.groups.add(Group.objects.create(name='unrelated'))
        self.client.force_login(reader)
        self.assertEqual(self.client.get(reverse('medical_waste_home')).status_code, 200)


class CompanyPermitCardTests(TestCase):
    def setUp(self):
        from .models import Company
        self.company = Company.objects.create(name='شركة', number='C-1', address='الشارقة')
        self.client.force_login(User.objects.create_superuser('card_admin', password='x'))

    def _permit(self, **fields):
        from .models import PirmetClearance
        return PirmetClearance.objects.create(company=self.company, permit_type='pest_control', **fields)

    def _card_permit(self):
        response = self.client.get(reverse('company_detail', args=[self.company.id]))
        return response, response.context['display_pest_permit']

    def test_closed_request_does_not_replace_the_issued_permit(self):
        issued = self._permit(
            status='issued', issue_date=datetime.date(2025, 1, 1), dateOfExpiry=datetime.date(2026, 1, 1),
        )
        self._permit(status='cancelled_admin', dateOfExpiry=datetime.date(2027, 6, 30))
        response, permit = self._card_permit()
        self.assertEqual(permit, issued)
        self.assertNotContains(response, '30/06/2027')

    def test_only_a_closed_request_shows_no_permit(self):
        self._permit(status='cancelled_admin', dateOfExpiry=datetime.date(2027, 6, 30))
        response, permit = self._card_permit()
        self.assertIsNone(permit)
        self.assertNotContains(response, '30/06/2027')


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(prefix='msv_permit_test_'))
class ActivityPermitPaymentDateTests(TestCase):
    def setUp(self):
        from .models import Company, PirmetClearance
        self.company = Company.objects.create(
            name='شركة', number='C-2', address='الشارقة', latitude='25.349326', longitude='55.469057',
        )
        self.permit = PirmetClearance.objects.create(
            company=self.company, permit_type='pest_control', status='inspection_payment_pending',
            inspection_payment_reference='111',
        )
        self.client.force_login(User.objects.create_superuser('pay_admin', password='x'))

    def test_inspection_payment_records_its_own_date(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.post(reverse('pest_control_permit_detail', args=[self.permit.id]), {
            'action': 'inspection_payment',
            'inspection_payment_receipt': SimpleUploadedFile('r.pdf', b'%PDF-1', content_type='application/pdf'),
        })
        self.permit.refresh_from_db()
        self.assertEqual(self.permit.status, 'inspection_pending')
        self.assertEqual(self.permit.inspection_payment_date, datetime.date.today())
        self.assertIsNone(self.permit.payment_date)

    def test_view_page_shows_both_payment_dates_and_location(self):
        self.permit.status = 'issued'
        self.permit.inspection_payment_date = datetime.date(2026, 2, 23)
        self.permit.payment_date = datetime.date(2026, 2, 25)
        self.permit.save()
        response = self.client.get(reverse('pest_control_permit_view', args=[self.permit.id]))
        self.assertContains(response, '23/02/2026')
        self.assertContains(response, '25/02/2026')
        self.assertContains(response, 'https://www.google.com/maps?q=25.349326,55.469057')


class ClearanceDelayTests(TestCase):
    """Days waiting for the company to pay are not counted as our delay."""

    def _item(self, status, created):
        from types import SimpleNamespace
        return SimpleNamespace(id=1, status=status, status_key=status, dateOfCreation=created, active_waste_request=None)

    def test_client_payment_wait_is_not_delay(self):
        from django.utils import timezone
        from .views_pkg.clearance import _our_days, _start_of_day
        created = datetime.date(2026, 11, 1)
        start = _start_of_day(created)
        day = datetime.timedelta(days=1)
        transitions = {1: [
            (start + day, 'order_received', 'inspection_payment_pending'),
            (start + 15 * day, 'inspection_payment_pending', 'inspection_pending'),
        ]}
        now = start + 20 * day
        # 20 days old, 14 of them waiting for the company to pay the inspection.
        self.assertEqual(_our_days(self._item('inspection_pending', created), transitions, {}, now), 6)
        self.assertIsNone(_our_days(self._item('payment_pending', created), transitions, {}, now))
        self.assertEqual(_our_days(self._item('inspection_pending', created), {}, {}, now), 20)
        self.assertTrue(timezone.is_aware(start))


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(prefix='msv_eng_add_test_'))
class EngineerAdditionCreateTests(TestCase):
    def test_form_creates_the_request_with_documents(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from .models import Company, PirmetClearance
        company = Company.objects.create(name='شركة', number='C-3', address='الشارقة')
        self.client.force_login(User.objects.create_superuser('ea_admin', password='x'))
        page = self.client.get(reverse('engineer_addition_create'))
        self.assertContains(page, 'id="company_search"')
        response = self.client.post(reverse('engineer_addition_create'), {
            'company_id': str(company.id), 'engineer_name': 'مهندس', 'engineer_phone': '0500000000',
            'request_email': 'a@b.com', 'has_general_cert': 'on',
            'general_cert_file': SimpleUploadedFile('c.pdf', b'%PDF-1', content_type='application/pdf'),
            'engineer_documents': [
                SimpleUploadedFile('d1.pdf', b'%PDF-1', content_type='application/pdf'),
                SimpleUploadedFile('d2.jpg', b'\xff\xd8\xff', content_type='image/jpeg'),
            ],
        })
        permit = PirmetClearance.objects.get(permit_type='engineer_addition')
        self.assertRedirects(response, reverse('engineer_addition_detail', args=[permit.id]), fetch_redirect_response=False)
        self.assertEqual(permit.company, company)
        self.assertEqual(permit.engineer_to_add.name, 'مهندس')
        self.assertTrue(permit.engineer_to_add.public_health_cert)
        self.assertEqual(permit.documents.count(), 2)

    def test_missing_company_keeps_the_typed_values(self):
        self.client.force_login(User.objects.create_superuser('ea_admin2', password='x'))
        response = self.client.post(reverse('engineer_addition_create'), {'engineer_name': 'مهندس محفوظ', 'engineer_phone': '05'})
        self.assertContains(response, 'يرجى اختيار الشركة.')
        self.assertContains(response, 'value="مهندس محفوظ"')


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(prefix='msv_pest_form_test_'))
class PestControlRequestFormTests(TestCase):
    def test_form_creates_the_request_with_all_documents(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from .models import Company, Enginer, PirmetClearance
        engineer = Enginer.objects.create(name='مهندس', phone='0500000001')
        company = Company.objects.create(
            name='شركة', number='C-4', address='الشارقة', enginer=engineer,
            trade_license_exp=datetime.date.today() + datetime.timedelta(days=200),
        )
        self.client.force_login(User.objects.create_superuser('pc_admin', password='x'))
        page = self.client.get(f"{reverse('pest_control_permit')}?company_id={company.id}")
        self.assertContains(page, 'id="engineer_search"')
        self.client.post(reverse('pest_control_permit'), {
            'company_id': str(company.id), 'company_name': company.name, 'trade_license_no': company.number,
            'company_address': company.address, 'trade_license_exp': company.trade_license_exp.isoformat(),
            'request_email': 'req@example.com', 'engineer_id': str(engineer.id), 'engineer_phone': '0500000001',
            'documents': [
                SimpleUploadedFile('a.pdf', b'%PDF-1', content_type='application/pdf'),
                SimpleUploadedFile('b.jpg', b'\xff\xd8\xff', content_type='image/jpeg'),
            ],
        })
        permit = PirmetClearance.objects.get(permit_type='pest_control', company=company)
        self.assertEqual(permit.documents.count(), 2)
        self.assertEqual(permit.request_email, 'req@example.com')


class FieldWorkComparisonReportTests(TestCase):
    URL = '/field-work/export/comparison/'

    def setUp(self):
        from .models import FieldWorkOrder
        self.admin = User.objects.create_superuser('fw_cmp_admin', password='x')
        spray = [{'pests': [], 'pesticides': [{'name': 'Actellic 50 EC', 'qty': '8', 'unit': 'ML'}]}]
        rows = [
            (datetime.date(2026, 7, 5), 'البعوض,الذباب', 'completed', spray),
            (datetime.date(2026, 7, 9), 'Mosquitoes', 'completed', spray),
            (datetime.date(2026, 7, 20), 'القوارض', 'postponed_client', []),
            (datetime.date(2026, 6, 3), 'بعوض', 'completed', []),
            (datetime.date(2026, 4, 3), 'الصراصير', 'completed', []),
        ]
        for i, (day, pests, status, entries) in enumerate(rows):
            FieldWorkOrder.objects.create(
                order_number=f'CMP-{i}', request_date=day, pest_types=pests,
                status=status, area='الرمثا', spray_entries=entries,
            )

    def _sheets(self, **params):
        import openpyxl
        self.client.force_login(self.admin)
        response = self.client.get(self.URL, params)
        self.assertEqual(response.status_code, 200)
        return openpyxl.load_workbook(io.BytesIO(response.content))

    def _rows(self, ws):
        return [list(r) for r in ws.iter_rows(values_only=True)]

    def _row(self, ws, label, col=1):
        """First table row whose label is `label` and that carries numbers."""
        return next(
            r for r in self._rows(ws)
            if r[col - 1] == label and isinstance(r[col], (int, float))
        )

    def test_compares_chosen_month_and_adds_previous_month(self):
        wb = self._sheets(month='2026-07', compare_month='2026-04')
        self.assertEqual(wb.sheetnames[:4], [
            'ملخص المقارنة', 'الحشرات الأكثر شكوى', 'المبيدات الأكثر استعمالاً', 'المناطق والمراقبين',
        ])
        self.assertEqual(wb.sheetnames[4:], ['JUL - 26', 'APR - 26', 'JUN - 26'])
        totals = self._row(wb['ملخص المقارنة'], 'إجمالي الطلبات')
        self.assertEqual(totals[1:4], [3, 1, 1])
        # الفرق / النسبة against April: 3 vs 1 → +2, +200%
        self.assertEqual(totals[4:6], [2, 2.0])

    def test_completion_rate_change_is_in_points(self):
        wb = self._sheets(month='2026-07', compare_month='2026-06')
        rate = self._row(wb['ملخص المقارنة'], 'نسبة الإنجاز')
        # July 2/3 = 66.67% vs June 1/1 = 100% → −33.3 points, no % change
        self.assertEqual(rate[1:3], [0.6667, 1.0])
        self.assertEqual(rate[3:5], [-33.3, '—'])

    def test_pest_names_in_any_spelling_count_together(self):
        wb = self._sheets(month='2026-07', compare_month='2026-06')
        ws = wb['الحشرات الأكثر شكوى']
        mosquito = self._row(ws, 'البعوض', col=2)
        self.assertEqual(mosquito[2:6], [2, 1, 1, 1.0])
        self.assertEqual(self._row(ws, 'القوارض', col=2)[2:6], [1, 0, 1, 'جديد'])

    def test_pesticides_count_orders_and_sum_quantities(self):
        wb = self._sheets(month='2026-07', compare_month='2026-06')
        row = next(r for r in self._rows(wb['المبيدات الأكثر استعمالاً']) if r[1] == 'Actellic 50 EC')
        self.assertEqual(row[1:5], ['Actellic 50 EC', 'Primiphos Methyl 50%', 2, 0])
        self.assertIn('16 ML', row)

    def test_single_month_has_no_comparison_and_shows_share(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.URL, {'month': '2026-07', 'mode': 'single'})
        self.assertEqual(
            response['Content-Disposition'],
            content_disposition_header(True, 'التقرير الشهري التفصيلي - يوليو 2026.xlsx'),
        )
        wb = self._sheets(month='2026-07', mode='single')
        self.assertEqual(wb.sheetnames, [
            'الملخص', 'الحشرات الأكثر شكوى', 'المبيدات الأكثر استعمالاً', 'المناطق والمراقبين',
            'JUL - 26',
        ])
        self.assertEqual(self._row(wb['الملخص'], 'إجمالي الطلبات')[1:2], [3])
        # البعوض: 2 of July's 3 orders → 66.67%, then the top-area column
        mosquito = self._row(wb['الحشرات الأكثر شكوى'], 'البعوض', col=2)
        self.assertEqual(mosquito[2:5], [2, 0.6667, 'الرمثا'])
        all_text = ' '.join(str(v) for ws in wb.worksheets[:4]
                            for r in self._rows(ws) for v in r if v)
        self.assertNotIn('التغير عن', all_text)

    def test_bad_month_falls_back_to_current_month(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.URL, {'month': 'junk'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('تقرير الأداء الشهري - ', unquote(response['Content-Disposition']))

    def test_download_names_carry_report_name_and_dates(self):
        self.client.force_login(self.admin)
        cases = [
            (self.URL, {'month': '2026-07', 'compare_month': '2026-04'},
             'تقرير الأداء الشهري - يوليو 2026 مقارنة مع أبريل 2026.xlsx'),
            (reverse('field_work_monthly_excel'), {'date_from': '2026-07-01', 'date_to': '2026-07-31'},
             'التقرير الشهري - 01-07-2026 إلى 31-07-2026.xlsx'),
            (reverse('field_work_materials_excel'), {'date_from': '2026-07-01', 'date_to': '2026-07-31'},
             'تقرير المواد - 01-07-2026 إلى 31-07-2026.xlsx'),
        ]
        for url, params, expected in cases:
            response = self.client.get(url, params)
            self.assertEqual(response['Content-Disposition'],
                             content_disposition_header(True, expected))

    def test_requires_admin_or_data_entry(self):
        self.client.force_login(User.objects.create_user('fw_cmp_viewer', password='x'))
        response = self.client.get(self.URL, {'month': '2026-07'})
        self.assertRedirects(response, reverse('field_work_list'), fetch_redirect_response=False)


def _png_bytes():
    buf = io.BytesIO()
    Image.new('RGB', (8, 8), (200, 30, 30)).save(buf, format='PNG')
    return buf.getvalue()


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(prefix='msv_transfer_test_'))
class InspectionTransferTests(TestCase):
    """Desktop → request file → website inspection → result file → desktop."""

    def setUp(self):
        from .models import Company, PirmetClearance
        self.admin = User.objects.create_superuser('tx_admin', password='x')
        self.inspector = User.objects.create_user('tx_inspector', password='x', first_name='سالم')
        self.inspector.groups.add(Group.objects.get_or_create(name='inspector')[0])
        self.company = Company.objects.create(
            name='شركة الاختبار', number='TL-1', address='الشارقة', landline='065555555',
        )
        self.permit = PirmetClearance.objects.create(
            company=self.company, permit_type='pest_control', status='inspection_pending',
        )

    def _upload(self, name, content):
        from django.core.files.uploadedfile import SimpleUploadedFile
        return SimpleUploadedFile(name, content, content_type='application/octet-stream')

    def _export(self):
        self.client.force_login(self.admin)
        with self.settings(DESKTOP_MODE=True):
            response = self.client.post(reverse('inspection_transfer_export', args=[self.permit.pk]))
        self.assertEqual(response.status_code, 200)
        return b''.join(response.streaming_content) if response.streaming else response.content

    def _website_inspection(self, request_file, decision='approved', **extra):
        from .models import RemoteInspectionRequest
        self.client.force_login(self.admin)
        self.client.post(reverse('remote_inspection_list'),
                         {'transfer_file': self._upload('req.msvreq', request_file)})
        remote = RemoteInspectionRequest.objects.get()
        self.client.force_login(self.inspector)
        url = reverse('remote_inspection_detail', args=[remote.pk])
        self.client.post(url, {'action': 'receive'})
        self.client.post(url, {
            'action': 'submit_report', 'decision': decision, 'notes': 'ملاحظة',
            'photos': [self._upload('p.png', _png_bytes())], **extra,
        })
        remote.refresh_from_db()
        self.client.force_login(self.admin)
        response = self.client.post(reverse('remote_inspection_result', args=[remote.pk]))
        return remote, response.content

    def _import(self, result_file):
        self.client.force_login(self.admin)
        with self.settings(DESKTOP_MODE=True):
            return self.client.post(reverse('inspection_transfer_import'),
                                    {'transfer_file': self._upload('res.msvres', result_file)})

    def test_full_round_trip_records_result_on_desktop_permit(self):
        from .models import InspectionTransfer, PirmetDocument
        request_file = self._export()
        self.assertEqual(self._export(), request_file, 'exporting twice must reuse the same request')
        remote, result_file = self._website_inspection(
            request_file, latitude='25.3463', longitude='55.4209')
        self.assertEqual(remote.status, 'completed')
        self.assertEqual(remote.company_name, 'شركة الاختبار')
        self.assertIn(['هاتف الشركة', '065555555'], remote.data['fields'])

        response = self._import(result_file)
        self.assertRedirects(response, reverse('pest_control_permit_detail', args=[self.permit.pk]),
                             fetch_redirect_response=False)
        self.permit.refresh_from_db()
        self.company.refresh_from_db()
        self.assertEqual(self.permit.status, 'inspection_completed')
        self.assertEqual(str(self.company.latitude), '25.346300')
        self.assertEqual(PirmetDocument.objects.filter(pirmet=self.permit).count(), 1)
        transfer = InspectionTransfer.objects.get()
        self.assertEqual((transfer.result_decision, transfer.inspector_name), ('approved', 'سالم'))
        self.assertTrue(self.permit.changes.filter(notes='inspection_report_notes:ملاحظة').exists())

        again = self._import(result_file)
        self.assertContains(again, 'تم استيراد نتيجة هذا الطلب مسبقاً')

    def _from_drag(self, text, prefix):
        import base64
        self.assertTrue(text.startswith(prefix))
        return base64.b64decode(text[len(prefix):])

    def test_drag_cards_carry_the_same_request_and_result(self):
        from .models import InspectionTransfer
        url = reverse('inspection_transfer_drag', args=[self.permit.pk])
        self.client.force_login(self.admin)
        with self.settings(DESKTOP_MODE=True):
            response = self.client.get(url)
            self.assertFalse(InspectionTransfer.objects.exists(), 'viewing must not send anything')
            token = response['X-Transfer-Token']
            self.assertEqual(self.client.post(url, {'token': token}).status_code, 204)
            self.client.post(url, {'token': token})
        transfer = InspectionTransfer.objects.get()
        self.assertEqual(str(transfer.token), token)
        self.assertEqual(self.permit.changes.filter(notes='inspection_request_exported').count(), 1)

        request_file = self._from_drag(response.content.decode(), 'MSVREQ1:')
        remote, _ = self._website_inspection(request_file)
        self.assertEqual(str(remote.token), token)
        self.client.force_login(self.inspector)
        drag_url = reverse('remote_inspection_result_drag', args=[remote.pk])
        result_file = self._from_drag(self.client.get(drag_url).content.decode(), 'MSVRES1:')
        self._import(result_file)
        self.permit.refresh_from_db()
        self.assertEqual(self.permit.status, 'inspection_completed')

    def test_large_photos_are_shrunk(self):
        import io
        from PIL import Image
        from .models import RemoteInspectionPhoto
        buf = io.BytesIO()
        Image.new('RGB', (4000, 3000), (200, 80, 40)).save(buf, 'PNG')
        self._website_inspection(self._export(), photos=[self._upload('big.png', buf.getvalue())])
        photo = RemoteInspectionPhoto.objects.get()
        self.assertTrue(photo.image.name.endswith('.jpg'))
        with photo.image.open('rb') as fh, Image.open(fh) as img:
            self.assertEqual(img.size, (1600, 1200))

    def test_drag_endpoints_check_permissions(self):
        self.client.force_login(self.inspector)
        with self.settings(DESKTOP_MODE=True):
            url = reverse('inspection_transfer_drag', args=[self.permit.pk])
            self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.get(url).status_code, 404, 'desktop only')

    def test_rejected_decision_keeps_reason(self):
        _remote, result_file = self._website_inspection(self._export(), decision='rejected')
        self._import(result_file)
        self.permit.refresh_from_db()
        self.assertEqual((self.permit.status, self.permit.unapprovedReason),
                         ('inspection_completed', 'ملاحظة'))

    def test_vehicle_permit_cannot_get_requirements_decision(self):
        from .models import RemoteInspectionRequest
        self.permit.permit_type = 'pesticide_transport'
        self.permit.save(update_fields=['permit_type'])
        remote, _ = self._website_inspection(self._export(), decision='requirements_required')
        self.assertEqual(remote.status, 'received')
        self.assertEqual(RemoteInspectionRequest.objects.get().decision, '')

    def test_engineer_addition_and_vehicle_results_are_recorded(self):
        from .models import InspectorReview, PirmetDocument
        for permit_type in ('engineer_addition', 'pesticide_transport'):
            with self.subTest(permit_type=permit_type):
                from .models import InspectionTransfer, RemoteInspectionRequest
                InspectionTransfer.objects.all().delete()
                RemoteInspectionRequest.objects.all().delete()
                self.permit.permit_type, self.permit.status = permit_type, 'inspection_pending'
                self.permit.save(update_fields=['permit_type', 'status'])
                _remote, result_file = self._website_inspection(self._export())
                self._import(result_file)
                self.permit.refresh_from_db()
                self.assertEqual(self.permit.status, 'inspection_completed')
                self.assertTrue(InspectorReview.objects.get(pirmet=self.permit).isApproved)
        self.assertEqual(PirmetDocument.objects.filter(pirmet=self.permit).count(), 2)

    def test_bad_and_foreign_files_are_rejected(self):
        response = self._import(b'not a zip')
        self.assertContains(response, 'تالف أو غير صالح')
        self.client.force_login(self.admin)
        response = self.client.post(reverse('remote_inspection_list'),
                                    {'transfer_file': self._upload('x.txt', b'hello')})
        self.assertContains(response, 'هذا ليس ملف طلب التفتيش')

    def test_pages_only_exist_on_their_side(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse('inspection_transfer_import')).status_code, 404)
        with self.settings(DESKTOP_MODE=True):
            self.assertEqual(self.client.get(reverse('remote_inspection_list')).status_code, 404)

    def test_only_the_receiving_inspector_can_report(self):
        from .models import RemoteInspectionRequest
        self.client.force_login(self.admin)
        self.client.post(reverse('remote_inspection_list'),
                         {'transfer_file': self._upload('req.msvreq', self._export())})
        remote = RemoteInspectionRequest.objects.get()
        url = reverse('remote_inspection_detail', args=[remote.pk])
        self.client.force_login(self.inspector)
        self.client.post(url, {'action': 'receive'})
        other = User.objects.create_user('tx_other', password='x')
        other.groups.add(Group.objects.get(name='inspector'))
        self.client.force_login(other)
        response = self.client.post(url, {'action': 'submit_report', 'decision': 'approved'})
        self.assertContains(response, 'فقط المفتش الذي استلم الطلب')
