import calendar
import datetime
import os
import re

from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import Group, User
from django.utils import timezone
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from ..models import (
    Company, CompanyChangeLog, EngineerCertificateRequest, EngineerLeave,
    Enginer, EnginerStatusLog, InspectorReview, PesticideTransportPermit,
    PirmetChangeLog, PirmetClearance, PirmetDocument, PublicHealthExamRequest,
    PublicHealthExamRequestDocument, RequirementInsuranceRequest,
    WasteDisposalPermit, WasteDisposalRequest, WasteDisposalRequestDocument,
    WasteDisposalInspectionPhoto,
)
from ..forms import StaffRegistrationForm
from .common import (
    ALLOWED_DOC_EXTENSIONS, PEST_ACTIVITY_ORDER, PEST_ACTIVITY_KEYS,
    PUBLIC_HEALTH_ACTIVITY_KEYS, GROUP_NAME_ALIASES, ROLE_CAPABILITIES,
    INSPECTION_REPORT_PHOTO_PREFIX, VEHICLE_INSPECTION_REPORT_PHOTO_PREFIX,
    _parse_int, _parse_int_list, _parse_date, _calculate_permit_expiry,
    _add_months, _expired_trade_license_notice, _activities_for_enginer,
    _restricted_activities_for_enginer, _has_any_group, _role_is_admin,
    _role_is_inspector, _role_is_data_entry, _role_is_head, _user_roles,
    _has_capability, _can_admin, _can_inspector, _can_data_entry, _can_head,
    _company_has_active_extension, _can_create_exam_request,
    _inspector_users_qs, _display_user_name, _inspector_review_name,
    _inspection_report_decision_from_note, _inspection_report_photo_count_from_note,
    _inspection_report_photo_docs_by_prefix, _inspection_report_photo_docs,
    _vehicle_inspection_report_photo_docs, _request_documents,
    _latest_expired_activity_permit_before, _delay_months_after_first_month,
    _initial_violation_reference_expiry, _violation_reference_expiry_date,
    _log_pirmet_change, _log_company_change, _split_activities, _translate_log_note,
    _activity_keys_for_company, _permit_label_ar, _permit_detail_url_name,
    _certificate_type_for_exam, _certificate_expiry, _enginer_has_passed_for_certificate,
    _is_effective_active_permit, _engineer_no_certificate_notice,
    _group_clearances_by_status, _validate_engineer_for_type,
)
@login_required
def waste_permit(request):
    if not _can_data_entry(request.user):
        return redirect('clearance_list')

    companies = Company.objects.select_related('enginer').all().order_by('name')
    selected_company_id = _parse_int(request.GET.get('company_id') or request.POST.get('company_id'))
    selected_company = (
        Company.objects.select_related('enginer').filter(id=selected_company_id).first()
        if selected_company_id
        else None
    )
    _valid_wc = {c[0] for c in WasteDisposalRequest.WASTE_CLASSIFICATION_CHOICES}
    _valid_wt = {c[0] for c in WasteDisposalRequest.WASTE_TYPE_CHOICES}
    _valid_ms = {c[0] for c in WasteDisposalRequest.MATERIAL_STATE_CHOICES}

    form_data = {
        'request_email': '',
        'waste_classification': 'hazardous',
        'waste_types': 'empty_pesticide_containers',
        'material_state': 'solid',
    }
    form_errors = []
    invalid_docs = []

    if request.method == 'POST':
        company_id = _parse_int(request.POST.get('company_id'))
        company = (
            Company.objects.select_related('enginer').filter(id=company_id).first()
            if company_id
            else None
        )
        if not company:
            form_errors.append('company_select_invalid')
        elif _company_has_active_extension(company):
            form_errors.append('company_has_active_extension')

        wc = request.POST.get('waste_classification', 'hazardous')
        wt = request.POST.get('waste_types', 'empty_pesticide_containers')
        ms = request.POST.get('material_state', 'solid')
        form_data.update({
            'request_email': (request.POST.get('request_email') or '').strip(),
            'waste_classification': wc if wc in _valid_wc else 'hazardous',
            'waste_types': wt if wt in _valid_wt else 'empty_pesticide_containers',
            'material_state': ms if ms in _valid_ms else 'solid',
        })
        if not form_data['request_email']:
            form_errors.append('request_email_required')

        documents = request.FILES.getlist('documents')
        if not documents:
            form_errors.append('documents_required')
        else:
            for doc in documents:
                ext = os.path.splitext(doc.name)[1].lower()
                if ext not in ALLOWED_DOC_EXTENSIONS:
                    invalid_docs.append(doc.name)
            if invalid_docs:
                form_errors.append('documents_invalid')

        if not form_errors:
            permit = PirmetClearance.objects.create(
                company=company,
                permit_type='waste_disposal',
                status='payment_pending',
                request_email=form_data['request_email'] or None,
            )
            WasteDisposalPermit.objects.create(
                pirmet=permit,
                waste_classification=form_data['waste_classification'],
                waste_types=form_data['waste_types'],
                material_state=form_data['material_state'],
            )
            for doc in documents:
                PirmetDocument.objects.create(pirmet=permit, file=doc)
            _log_pirmet_change(
                permit,
                'created',
                request.user,
                new_status=permit.status,
                notes='Waste disposal base permit created.',
            )
            _log_pirmet_change(
                permit,
                'document_upload',
                request.user,
                notes=f'Documents uploaded: {len(documents)}',
            )
            _log_company_change(
                company,
                'waste_permit_created',
                request.user,
                notes=f'تم إنشاء تصريح التخلص من النفايات رقم {permit.permit_no}.',
            )
            return redirect('waste_permit_detail', id=permit.id)

    context = {
        'companies': companies,
        'selected_company_id': selected_company_id,
        'selected_company': selected_company,
        'form_data': form_data,
        'form_errors': form_errors,
        'waste_detail_choices': {
            'waste_classification': WasteDisposalRequest.WASTE_CLASSIFICATION_CHOICES,
            'waste_types': WasteDisposalRequest.WASTE_TYPE_CHOICES,
            'material_state': WasteDisposalRequest.MATERIAL_STATE_CHOICES,
        },
    }
    if invalid_docs:
        context['invalid_docs'] = invalid_docs
    return render(request, 'hcsd/waste_permit.html', context)


def _previous_waste_permit_expiry(company, exclude_pk):
    """dateOfExpiry of the company's most recent other waste_disposal permit,
    or None if it's never had one before."""
    prev = (
        PirmetClearance.objects
        .filter(company=company, permit_type='waste_disposal', dateOfExpiry__isnull=False)
        .exclude(pk=exclude_pk)
        .order_by('-dateOfExpiry')
        .first()
    )
    return prev.dateOfExpiry if prev else None


PAYMENT_ORDER_NUMBER_MAX_LENGTH = 100
PAYMENT_ORDER_NUMBER_ERROR = 'رقم أمر الدفع يجب أن يحتوي على أرقام فقط.'


def _is_valid_payment_order_number(value):
    """Payment order numbers are plain ASCII digits (0-9) only."""
    return (
        0 < len(value) <= PAYMENT_ORDER_NUMBER_MAX_LENGTH
        and value.isascii()
        and value.isdigit()
    )


WASTE_PERMIT_TERM_MONTHS = 6
# An issued waste permit moves through these statuses as disposal requests
# are filed and inspected; it is still an issued permit in all of them.
WASTE_PERMIT_ISSUED_STATUSES = frozenset({
    'issued', 'inspection_pending', 'disposal_approved', 'disposal_rejected',
})


def _is_issued_waste_permit(permit):
    return permit.status in WASTE_PERMIT_ISSUED_STATUSES and permit.issue_date is not None


def _permit_status_before_disposal_request(permit, request_id):
    """The status the permit had when this disposal request's payment moved it
    to 'inspection_pending', as recorded in its change log."""
    log = PirmetChangeLog.objects.filter(
        pirmet=permit,
        notes=f'waste_disposal_payment_received:{request_id}',
    ).order_by('-created_at').first()
    if log and log.old_status in WASTE_PERMIT_ISSUED_STATUSES and log.old_status != 'inspection_pending':
        return log.old_status
    return 'issued'


def _new_waste_permit_dates(start_mode, prev_expiry, today, post):
    """(issue_date, expiry_date, error) for a waste permit being issued now.

    The issue date is always the day it is actually issued. Only the expiry
    is counted from the term's start: today for a first permit, the previous
    permit's expiry for a seamless renewal, or a date the user enters when
    the previous permit lapsed more than a year ago."""
    if start_mode == 'today':
        term_start = today
    elif start_mode == 'continue':
        term_start = prev_expiry
    else:
        term_start = _parse_date((post.get('issue_date') or '').strip())
        if not term_start:
            return None, None, 'التصريح السابق منتهٍ منذ أكثر من سنة — يرجى إدخال تاريخ بداية احتساب مدة التصريح الجديد يدوياً.'
    return today, _add_months(term_start, WASTE_PERMIT_TERM_MONTHS), None


def _cascade_waste_permit_renewals(permit, old_expiry, user):
    """A renewal issued in 'continue' mode runs its term from the previous
    permit's expiry (its expiry = previous expiry + term). When that expiry is
    edited, shift the chain of continuing renewals' expiries so there's no
    gap/overlap; their issue dates are the real issuance days and stay put.
    Returns permit numbers moved."""
    moved = []
    current, prev_old_expiry = permit, old_expiry
    while prev_old_expiry and current.dateOfExpiry != prev_old_expiry:
        nxt = (
            PirmetClearance.objects
            .filter(company=current.company, permit_type='waste_disposal',
                    status__in=WASTE_PERMIT_ISSUED_STATUSES,
                    dateOfExpiry=_add_months(prev_old_expiry, WASTE_PERMIT_TERM_MONTHS))
            .exclude(pk__in=[permit.pk, current.pk])
            .first()
        )
        if not nxt:
            break
        nxt_old_expiry = nxt.dateOfExpiry
        nxt.dateOfExpiry = _add_months(current.dateOfExpiry, WASTE_PERMIT_TERM_MONTHS)
        nxt.save(update_fields=['dateOfExpiry'])
        _log_pirmet_change(
            nxt,
            'details_update',
            user,
            notes=(
                f'تم تعديل تاريخ الانتهاء تلقائياً تبعاً لتعديل التصريح السابق #{current.permit_no}: '
                f'{_fmt_date(nxt_old_expiry)} ← {_fmt_date(nxt.dateOfExpiry)}.'
            ),
        )
        moved.append(nxt.permit_no)
        current, prev_old_expiry = nxt, nxt_old_expiry
    return moved


def _fmt_date(value):
    return value.strftime('%d/%m/%Y') if value else '—'


@transaction.atomic
def _edit_issued_waste_permit(request, pirmet):
    """Admin / data-entry correction of an issued (active or expired) waste permit's
    dates, payment data and the company's trade-license expiry. Returns a
    list of validation errors (empty on success)."""
    errors = []
    if not _can_data_entry(request.user):
        return ['ليس لديك صلاحية لتعديل بيانات التصريح.']
    if not _is_issued_waste_permit(pirmet):
        return ['يمكن تعديل بيانات التصريح بعد إصداره فقط.']

    post = request.POST
    issue_date = _parse_date((post.get('issue_date') or '').strip())
    expiry_date = _parse_date((post.get('expiry_date') or '').strip())
    payment_date_raw = (post.get('payment_date') or '').strip()
    payment_date = _parse_date(payment_date_raw)
    license_exp_raw = (post.get('trade_license_exp') or '').strip()
    license_exp = _parse_date(license_exp_raw)
    payment_number = (post.get('payment_number') or '').strip()

    if not issue_date:
        errors.append('يرجى إدخال تاريخ إصدار صحيح.')
    if not expiry_date:
        errors.append('يرجى إدخال تاريخ انتهاء صحيح.')
    if issue_date and expiry_date and expiry_date <= issue_date:
        errors.append('تاريخ الانتهاء يجب أن يكون بعد تاريخ الإصدار.')
    if payment_date_raw and not payment_date:
        errors.append('تاريخ الدفع غير صالح.')
    if license_exp_raw and not license_exp:
        errors.append('تاريخ انتهاء الرخصة التجارية غير صالح.')
    if payment_number and not _is_valid_payment_order_number(payment_number):
        errors.append(PAYMENT_ORDER_NUMBER_ERROR)
    if errors:
        return errors

    changes = []
    old_expiry = pirmet.dateOfExpiry
    for field, label, new in (
        ('issue_date', 'تاريخ الإصدار', issue_date),
        ('dateOfExpiry', 'تاريخ الانتهاء', expiry_date),
        ('payment_date', 'تاريخ الدفع', payment_date),
    ):
        old = getattr(pirmet, field)
        if old != new:
            changes.append(f'{label}: {_fmt_date(old)} ← {_fmt_date(new)}')
            setattr(pirmet, field, new)
    if (pirmet.PaymentNumber or '') != payment_number:
        changes.append(f'رقم أمر الدفع: {pirmet.PaymentNumber or "—"} ← {payment_number or "—"}')
        pirmet.PaymentNumber = payment_number or None
    pirmet.save(update_fields=['issue_date', 'dateOfExpiry', 'payment_date', 'PaymentNumber'])

    company = pirmet.company
    if company.trade_license_exp != license_exp:
        changes.append(
            f'تاريخ انتهاء الرخصة التجارية: {_fmt_date(company.trade_license_exp)} ← {_fmt_date(license_exp)}'
        )
        _log_company_change(
            company,
            'trade_license_exp_updated',
            request.user,
            notes=(
                f'تم تعديل تاريخ انتهاء الرخصة التجارية من تصريح التخلص #{pirmet.permit_no}: '
                f'{_fmt_date(company.trade_license_exp)} ← {_fmt_date(license_exp)}.'
            ),
        )
        company.trade_license_exp = license_exp
        company.save(update_fields=['trade_license_exp'])

    if not changes:
        return []

    moved = _cascade_waste_permit_renewals(pirmet, old_expiry, request.user)
    if moved:
        changes.append('تم تعديل تواريخ التصاريح اللاحقة تلقائياً: ' + '، '.join(f'#{n}' for n in moved))
    notes = ' | '.join(changes)
    _log_pirmet_change(pirmet, 'details_update', request.user, notes=notes)
    _log_company_change(
        company,
        'waste_permit_edited',
        request.user,
        notes=f'تم تعديل بيانات تصريح التخلص #{pirmet.permit_no}.',
    )
    return []


@login_required
def waste_permit_detail(request, id):
    pirmet = get_object_or_404(
        PirmetClearance.objects.select_related('company', 'waste_details').prefetch_related('documents', 'waste_disposal_requests'),
        id=id,
        permit_type='waste_disposal',
    )
    review_errors = []
    today = datetime.date.today()
    waste_details = getattr(pirmet, 'waste_details', None)
    is_active = bool(
        pirmet.status == 'issued'
        and pirmet.issue_date
        and pirmet.dateOfExpiry
        and pirmet.dateOfExpiry >= today
    )

    # New permit's start date: continue seamlessly from the previous permit's
    # expiry if it's still within the last year; if the gap is bigger than
    # that (or there's no previous permit), treat it as a fresh issuance —
    # 'today' for a first-ever permit, manual entry for a stale renewal
    # where assuming continuity wouldn't make sense.
    _prev_expiry = _previous_waste_permit_expiry(pirmet.company, pirmet.pk)
    _one_year_ago = today - datetime.timedelta(days=365)
    if _prev_expiry is None:
        waste_permit_start_mode = 'today'
    elif _prev_expiry >= _one_year_ago:
        waste_permit_start_mode = 'continue'
    else:
        waste_permit_start_mode = 'manual'

    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'send_payment_link':
            if not _can_admin(request.user):
                review_errors.append('ليس لديك صلاحية لإدخال رقم الدفع.')
            if pirmet.status != 'payment_pending':
                review_errors.append('هذا الطلب ليس بانتظار إدخال رقم دفع التصريح.')
            payment_number = (request.POST.get('payment_number') or '').strip()
            old_number = (pirmet.PaymentNumber or '').strip()
            if not payment_number:
                review_errors.append('يرجى إدخال رقم أمر دفع التصريح.')
            elif not _is_valid_payment_order_number(payment_number):
                review_errors.append(PAYMENT_ORDER_NUMBER_ERROR)
            if not review_errors and payment_number != old_number:
                pirmet.PaymentNumber = payment_number
                pirmet.save(update_fields=['PaymentNumber'])
                if old_number:
                    log_note = f'رقم أمر الدفع: {old_number} ← {payment_number}'
                    company_note = (
                        f'تم تعديل رقم أمر دفع تصريح التخلص #{pirmet.permit_no} '
                        f'من {old_number} إلى {payment_number}.'
                    )
                else:
                    log_note = 'Waste permit payment reference recorded.'
                    company_note = f'تم تسجيل رقم دفع تصريح التخلص #{pirmet.permit_no}.'
                _log_pirmet_change(pirmet, 'details_update', request.user, notes=log_note)
                _log_company_change(
                    pirmet.company,
                    'waste_permit_payment_reference',
                    request.user,
                    notes=company_note,
                )
            if not review_errors:
                return redirect('waste_permit_detail', id=pirmet.id)

        if action == 'payment':
            if not _can_admin(request.user):
                review_errors.append('ليس لديك صلاحية لتأكيد الدفع.')
            if pirmet.status != 'payment_pending':
                review_errors.append('هذا الطلب ليس بانتظار الدفع.')
            if not (pirmet.PaymentNumber or '').strip():
                review_errors.append('يرجى إدخال رقم أمر الدفع أولاً.')
            receipt = (
                request.FILES.get('payment_receipt_camera')
                or request.FILES.get('payment_receipt')
            )
            if not receipt:
                review_errors.append('يرجى إرفاق إيصال الدفع.')
            else:
                ext = os.path.splitext(receipt.name)[1].lower()
                if ext not in ALLOWED_DOC_EXTENSIONS:
                    review_errors.append('يُسمح فقط بملفات PDF أو صور للإيصال.')

            issue_date, expiry_date, date_error = _new_waste_permit_dates(
                waste_permit_start_mode, _prev_expiry, today, request.POST,
            )
            if date_error:
                review_errors.append(date_error)

            if not review_errors:
                old_status = pirmet.status
                pirmet.payment_receipt = receipt
                pirmet.payment_date = today
                pirmet.issue_date = issue_date
                pirmet.dateOfExpiry = expiry_date
                # New flow: after permit payment proof, issue the permit directly.
                pirmet.status = 'issued'
                pirmet.save()
                _log_pirmet_change(
                    pirmet,
                    'status_change',
                    request.user,
                    old_status=old_status,
                    new_status=pirmet.status,
                    notes='Waste permit payment received and permit issued.',
                )
                _log_company_change(
                    pirmet.company,
                    'waste_permit_paid',
                    request.user,
                    notes=f'تم تأكيد دفع تصريح التخلص #{pirmet.permit_no}.',
                )
                _log_company_change(
                    pirmet.company,
                    'waste_permit_issued',
                    request.user,
                    notes=f'تم إصدار تصريح التخلص #{pirmet.permit_no} لمدة 6 أشهر.',
                )
                return redirect('waste_permit_detail', id=pirmet.id)

        if action == 'issue':
            if not _can_admin(request.user):
                review_errors.append('ليس لديك صلاحية لإصدار التصريح.')
            if pirmet.status != 'payment_pending':
                review_errors.append('لا يمكن إصدار التصريح قبل تأكيد الدفع.')

            issue_date, expiry_date, date_error = _new_waste_permit_dates(
                waste_permit_start_mode, _prev_expiry, today, request.POST,
            )
            if date_error:
                review_errors.append(date_error)

            if not review_errors:
                old_status = pirmet.status
                pirmet.issue_date = issue_date
                pirmet.dateOfExpiry = expiry_date
                pirmet.status = 'issued'
                pirmet.save(update_fields=['issue_date', 'dateOfExpiry', 'status'])
                _log_pirmet_change(
                    pirmet,
                    'status_change',
                    request.user,
                    old_status=old_status,
                    new_status=pirmet.status,
                    notes='Waste permit issued for 6 months.',
                )
                _log_company_change(
                    pirmet.company,
                    'waste_permit_issued',
                    request.user,
                    notes=f'تم إصدار تصريح التخلص #{pirmet.permit_no} لمدة 6 أشهر.',
                )
                return redirect('waste_permit_detail', id=pirmet.id)

        if action == 'cancel_admin':
            if not _can_admin(request.user):
                review_errors.append('ليس لديك صلاحية لإغلاق الطلب.')
            elif pirmet.status in {'issued', 'cancelled_admin'}:
                review_errors.append('لا يمكن إغلاق هذا الطلب في حالته الحالية.')
            else:
                cancel_reason = (request.POST.get('cancel_reason') or '').strip()
                if not cancel_reason:
                    review_errors.append('يرجى كتابة سبب الإغلاق.')
                else:
                    old_status = pirmet.status
                    pirmet.status = 'cancelled_admin'
                    pirmet.save(update_fields=['status'])
                    _log_pirmet_change(
                        pirmet,
                        'status_change',
                        request.user,
                        old_status=old_status,
                        new_status=pirmet.status,
                        notes=f'Administrative cancellation: {cancel_reason}',
                    )
                    return redirect('waste_permit_detail', id=pirmet.id)

        if action == 'edit_permit_data':
            review_errors.extend(_edit_issued_waste_permit(request, pirmet))
            if not review_errors:
                return redirect('waste_permit_detail', id=pirmet.id)

        if action == 'edit_waste_details':
            if not _can_admin(request.user):
                review_errors.append('ليس لديك صلاحية لتعديل بيانات التخلص.')
            else:
                wc_key = (request.POST.get('waste_classification') or '').strip()
                wt_key = (request.POST.get('waste_types') or '').strip()
                ms_key = (request.POST.get('material_state') or '').strip()
                valid_wc = {c[0] for c in WasteDisposalRequest.WASTE_CLASSIFICATION_CHOICES}
                valid_wt = {c[0] for c in WasteDisposalRequest.WASTE_TYPE_CHOICES}
                valid_ms = {c[0] for c in WasteDisposalRequest.MATERIAL_STATE_CHOICES}
                if wc_key not in valid_wc:
                    review_errors.append('تصنيف النفايات غير صالح.')
                if wt_key not in valid_wt:
                    review_errors.append('نوع النفايات غير صالح.')
                if ms_key not in valid_ms:
                    review_errors.append('حالة المادة غير صالحة.')
                if not review_errors:
                    if waste_details is None:
                        waste_details = WasteDisposalPermit(pirmet=pirmet)
                    waste_details.waste_classification = wc_key
                    waste_details.waste_types = wt_key
                    waste_details.material_state = ms_key
                    if waste_details.pk:
                        waste_details.save(update_fields=[
                            'waste_classification', 'waste_types', 'material_state'
                        ])
                    else:
                        waste_details.save()
                    _log_pirmet_change(
                        pirmet,
                        'details_update',
                        request.user,
                        notes='تم تحديث بيانات التخلص: التصنيف / النوع / حالة المادة.',
                    )
                    return redirect('waste_permit_detail', id=pirmet.id)

    disposal_requests = list(
        pirmet.waste_disposal_requests.select_related('inspected_by').order_by('-created_at')
    )
    for disposal_request in disposal_requests:
        disposal_request.inspected_by_name = _display_user_name(disposal_request.inspected_by) or '-'
    _wc_map = dict(WasteDisposalRequest.WASTE_CLASSIFICATION_CHOICES)
    _wt_map = dict(WasteDisposalRequest.WASTE_TYPE_CHOICES)
    _ms_map = dict(WasteDisposalRequest.MATERIAL_STATE_CHOICES)
    waste_detail_labels = {
        'waste_classification': _wc_map.get(
            waste_details.waste_classification if waste_details else '',
            waste_details.waste_classification or '—' if waste_details else '—',
        ),
        'waste_types': _wt_map.get(
            waste_details.waste_types if waste_details else '',
            waste_details.waste_types or '—' if waste_details else '—',
        ),
        'material_state': _ms_map.get(
            waste_details.material_state if waste_details else '',
            waste_details.material_state or '—' if waste_details else '—',
        ),
    }

    change_logs = list(pirmet.changes.select_related('changed_by').order_by('-created_at'))
    for log in change_logs:
        log.notes_ar = _translate_log_note(log.notes)

    return render(
        request,
        'hcsd/waste_permit_detail.html',
        {
            'pirmet': pirmet,
            'waste_details': waste_details,
            'waste_detail_labels': waste_detail_labels,
            'change_logs': change_logs,
            'waste_detail_choices': {
                'waste_classification': WasteDisposalRequest.WASTE_CLASSIFICATION_CHOICES,
                'waste_types': WasteDisposalRequest.WASTE_TYPE_CHOICES,
                'material_state': WasteDisposalRequest.MATERIAL_STATE_CHOICES,
            },
            'review_errors': review_errors,
            'request_documents': _request_documents(pirmet),
            'can_record_payment': _can_admin(request.user),
            'can_issue_pirmet': _can_admin(request.user),
            'can_edit_waste_details': _can_admin(request.user),
            'can_edit_permit_data': _can_data_entry(request.user) and _is_issued_waste_permit(pirmet),
            'is_active': is_active,
            'disposal_requests': disposal_requests,
            'show_admin_close_form': (
                _can_admin(request.user)
                and pirmet.status not in {'issued', 'cancelled_admin'}
            ),
            'waste_permit_start_mode': waste_permit_start_mode,
            'waste_permit_prev_expiry': _prev_expiry,
            'waste_permit_continue_expiry': (
                _add_months(_prev_expiry, WASTE_PERMIT_TERM_MONTHS) if _prev_expiry else None
            ),
        },
    )


def _company_log_for_disposal_request(company, action, req_id):
    """Best-effort lookup of the actor/timestamp for an older disposal
    request from the shared company activity log, for records that predate
    the dedicated tracking fields added directly to WasteDisposalRequest.
    The log's notes are free text but reliably embed 'رقم <id>' (not
    followed by another digit, so id=6 doesn't match a logged id=60/61...).
    """
    pattern = re.compile(rf'رقم\s+{req_id}(?!\d)')
    for log in company.change_logs.filter(action=action).order_by('created_at'):
        if pattern.search(log.notes or ''):
            return log
    return None


def _permit_log_for_disposal_cancellation(permit, req_id):
    """Best-effort lookup of who cancelled an older disposal request and
    why, from the permit's change log — cancellation was never logged to
    the company activity log, only here, with the reason embedded in the
    free-text notes as 'waste_disposal_request_cancelled:<id>:<reason>'.
    """
    pattern = re.compile(rf'waste_disposal_request_cancelled:{req_id}(?!\d):(.*)')
    for log in permit.changes.filter(change_type='status_change').order_by('created_at'):
        m = pattern.search(log.notes or '')
        if m:
            return log, m.group(1)
    return None, ''


def _build_disposal_timeline(disposal_request):
    """Chronological lifecycle timeline for a waste disposal request, built
    from its own tracking fields (who did what, and when) — falling back to
    the company activity log for older requests created before those fields
    existed, so history isn't lost for existing data."""
    events = []
    company = disposal_request.permit.company
    req_id = disposal_request.id

    created_by = disposal_request.created_by
    if not created_by:
        log = _company_log_for_disposal_request(company, 'waste_request_created', req_id)
        if log:
            created_by = log.changed_by
    if disposal_request.created_at:
        events.append({
            'action': 'created', 'label': 'إنشاء الطلب',
            'actor': created_by, 'timestamp': disposal_request.created_at, 'note': '',
        })

    ref_by, ref_at = disposal_request.reference_recorded_by, disposal_request.reference_recorded_at
    if not ref_at:
        log = _company_log_for_disposal_request(company, 'waste_request_payment_reference', req_id)
        if log:
            ref_by, ref_at = log.changed_by, log.created_at
    if ref_at:
        events.append({
            'action': 'reference', 'label': 'تسجيل رقم أمر الدفع',
            'actor': ref_by, 'timestamp': ref_at, 'note': disposal_request.disposal_reference or '',
        })

    paid_by, paid_at = disposal_request.payment_confirmed_by, disposal_request.payment_confirmed_at
    if not paid_at:
        log = _company_log_for_disposal_request(company, 'waste_request_paid', req_id)
        if log:
            paid_by, paid_at = log.changed_by, log.created_at
    if paid_at:
        events.append({
            'action': 'paid', 'label': 'تأكيد الدفع',
            'actor': paid_by, 'timestamp': paid_at, 'note': '',
        })

    if disposal_request.received_at:
        events.append({
            'action': 'received', 'label': 'استلام المفتش للطلب',
            'actor': disposal_request.received_by, 'timestamp': disposal_request.received_at, 'note': '',
        })

    decided_at = disposal_request.decided_at
    if not decided_at:
        log = _company_log_for_disposal_request(company, 'waste_request_inspected', req_id)
        if log:
            decided_at = log.created_at
    if decided_at:
        if disposal_request.status == 'completed':
            label, action = 'اعتماد الطلب بعد التفتيش', 'approved'
        elif disposal_request.status == 'rejected':
            label, action = 'رفض الطلب بعد التفتيش', 'rejected'
        else:
            label, action = 'تسجيل نتيجة التفتيش', 'decided'
        events.append({
            'action': action, 'label': label,
            'actor': disposal_request.inspected_by, 'timestamp': decided_at,
            'note': disposal_request.inspection_notes or '',
        })

    cancelled_by = disposal_request.cancelled_by
    cancelled_at = disposal_request.cancelled_at
    cancellation_reason = disposal_request.cancellation_reason or ''
    if not cancelled_at:
        log, reason = _permit_log_for_disposal_cancellation(disposal_request.permit, req_id)
        if log:
            cancelled_by, cancelled_at, cancellation_reason = log.changed_by, log.created_at, reason
    if cancelled_at:
        events.append({
            'action': 'cancelled', 'label': 'إغلاق الطلب',
            'actor': cancelled_by, 'timestamp': cancelled_at,
            'note': cancellation_reason,
        })

    events.sort(key=lambda e: e['timestamp'])
    return events


@login_required
def waste_disposal_request_detail(request, permit_id, request_id=None):
    permit = get_object_or_404(
        PirmetClearance.objects.select_related('company'),
        id=permit_id,
        permit_type='waste_disposal',
    )
    today = datetime.date.today()

    if request_id is None:
        if not permit.dateOfExpiry or permit.dateOfExpiry < today:
            return redirect('waste_permit_detail', id=permit.id)
        if not _can_data_entry(request.user):
            return redirect('waste_permit_detail', id=permit.id)
        active_request = (
            permit.waste_disposal_requests.filter(status__in={'payment_pending', 'inspection_pending'})
            .order_by('-id')
            .first()
        )
        if active_request:
            return redirect(
                'waste_disposal_request_detail',
                permit_id=permit.id,
                request_id=active_request.id,
            )
        if permit.status not in {'issued', 'disposal_approved', 'disposal_rejected'}:
            return redirect('waste_permit_detail', id=permit.id)
        review_errors = []
        if request.method == 'POST':
            action = request.POST.get('action')
            if action == 'create_request':
                documents = request.FILES.getlist('request_documents')
                waste_classification = request.POST.get('waste_classification', 'hazardous')
                waste_type = request.POST.get('waste_type', 'empty_pesticide_containers')
                material_state = request.POST.get('material_state', 'solid')
                valid_classifications = {c[0] for c in WasteDisposalRequest.WASTE_CLASSIFICATION_CHOICES}
                valid_types = {c[0] for c in WasteDisposalRequest.WASTE_TYPE_CHOICES}
                valid_states = {c[0] for c in WasteDisposalRequest.MATERIAL_STATE_CHOICES}
                if waste_classification not in valid_classifications:
                    waste_classification = 'hazardous'
                if waste_type not in valid_types:
                    waste_type = 'empty_pesticide_containers'
                if material_state not in valid_states:
                    material_state = 'solid'
                invalid_docs = []
                for doc in documents:
                    ext = os.path.splitext(doc.name)[1].lower()
                    if ext not in ALLOWED_DOC_EXTENSIONS:
                        invalid_docs.append(doc.name)
                if not documents:
                    review_errors.append('يرجى إرفاق مستند واحد على الأقل قبل إنشاء طلب التخلص.')
                if invalid_docs:
                    review_errors.append('يُسمح فقط بملفات PDF أو صور: ' + ', '.join(invalid_docs))

                if not review_errors:
                    disposal_request = WasteDisposalRequest.objects.create(
                        permit=permit,
                        status='payment_pending',
                        waste_classification=waste_classification,
                        waste_type=waste_type,
                        material_state=material_state,
                        created_by=request.user,
                    )
                    for doc in documents:
                        WasteDisposalRequestDocument.objects.create(
                            disposal_request=disposal_request,
                            file=doc,
                        )
                    _log_company_change(
                        permit.company,
                        'waste_request_created',
                        request.user,
                        notes=(
                            f'تم إنشاء طلب التخلص رقم {disposal_request.id} للتصريح '
                            f'#{permit.permit_no} مع {len(documents)} مستند.'
                        ),
                    )
                    _log_pirmet_change(
                        permit,
                        'document_upload',
                        request.user,
                        notes=f'waste_disposal_request_documents:{disposal_request.id}:{len(documents)}',
                    )
                    return redirect(
                        'waste_disposal_request_detail',
                        permit_id=permit.id,
                        request_id=disposal_request.id,
                    )

        return render(
            request,
            'hcsd/waste_disposal_request_detail.html',
            {
                'permit': permit,
                'disposal_request': None,
                'review_errors': review_errors,
                'create_mode': True,
                'can_create_disposal_request': _can_data_entry(request.user),
                'disposal_request_choices': {
                    'waste_classification': WasteDisposalRequest.WASTE_CLASSIFICATION_CHOICES,
                    'waste_type': WasteDisposalRequest.WASTE_TYPE_CHOICES,
                    'material_state': WasteDisposalRequest.MATERIAL_STATE_CHOICES,
                },
            },
        )

    disposal_request = get_object_or_404(
        WasteDisposalRequest.objects.select_related('permit', 'permit__company', 'inspected_by'),
        id=request_id,
        permit=permit,
    )
    request_documents = list(disposal_request.documents.order_by('-uploaded_at'))
    inspection_photos = list(disposal_request.inspection_photos.select_related('uploaded_by').order_by('uploaded_at'))
    review_errors = []
    assigned_inspector = disposal_request.inspected_by
    can_upload_inspection_photos = (
        _can_inspector(request.user)
        and disposal_request.status == 'inspection_pending'
        and assigned_inspector
        and assigned_inspector.id == request.user.id
    )
    can_receive_disposal_request = (
        _can_inspector(request.user)
        and disposal_request.status == 'inspection_pending'
        and not assigned_inspector
    )
    can_reassign_disposal_inspector = (
        _can_admin(request.user)
        and disposal_request.status == 'inspection_pending'
        and assigned_inspector
    )
    can_submit_disposal_report = (
        _can_inspector(request.user)
        and disposal_request.status == 'inspection_pending'
        and assigned_inspector
        and assigned_inspector.id == request.user.id
    )

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'send_payment_link':
            if not _can_admin(request.user):
                review_errors.append('ليس لديك صلاحية لإدخال رقم الدفع.')
            old_reference = (disposal_request.disposal_reference or '').strip()
            if old_reference:
                if disposal_request.status == 'cancelled_admin':
                    review_errors.append('لا يمكن تعديل رقم أمر الدفع لطلب مغلق.')
            elif disposal_request.status != 'payment_pending':
                review_errors.append('الطلب ليس بانتظار الدفع.')
            reference = (request.POST.get('disposal_reference') or '').strip()
            if not reference:
                review_errors.append('يرجى إدخال رقم أمر دفع طلب التخلص.')
            elif not _is_valid_payment_order_number(reference):
                review_errors.append(PAYMENT_ORDER_NUMBER_ERROR)
            if not review_errors and reference == old_reference:
                return redirect('waste_disposal_request_detail', permit_id=permit.id, request_id=disposal_request.id)
            if not review_errors:
                if old_reference:
                    change_note = (
                        f'تم تعديل رقم أمر دفع طلب التخلص رقم {disposal_request.id} '
                        f'من {old_reference} إلى {reference}.'
                    )
                else:
                    change_note = f'تم تسجيل رقم دفع طلب التخلص رقم {disposal_request.id}.'
                disposal_request.disposal_reference = reference
                disposal_request.reference_recorded_by = request.user
                disposal_request.reference_recorded_at = timezone.now()
                disposal_request.save(update_fields=[
                    'disposal_reference', 'reference_recorded_by', 'reference_recorded_at',
                ])
                _log_pirmet_change(
                    permit,
                    'details_update',
                    request.user,
                    notes=f'waste_disposal_payment_reference:{disposal_request.id}',
                )
                _log_company_change(
                    permit.company,
                    'waste_request_payment_reference',
                    request.user,
                    notes=change_note,
                )
                return redirect('waste_disposal_request_detail', permit_id=permit.id, request_id=disposal_request.id)

        if action == 'upload_inspection_photos':
            if not _can_inspector(request.user):
                review_errors.append('ليس لديك صلاحية لرفع صور التفتيش.')
            elif disposal_request.status != 'inspection_pending':
                review_errors.append('لا يمكن رفع صور التفتيش في هذه المرحلة.')
            elif not assigned_inspector or assigned_inspector.id != request.user.id:
                review_errors.append('فقط المفتش المستلم يمكنه رفع صور التفتيش.')
            else:
                photos = request.FILES.getlist('inspection_photos')
                invalid_photos = [
                    f.name for f in photos
                    if os.path.splitext(f.name)[1].lower() not in ALLOWED_DOC_EXTENSIONS
                ]
                if not photos:
                    review_errors.append('يرجى اختيار صورة أو مستند واحد على الأقل.')
                elif invalid_photos:
                    review_errors.append('يُسمح فقط بملفات PDF أو صور: ' + ', '.join(invalid_photos))
                else:
                    for photo in photos:
                        WasteDisposalInspectionPhoto.objects.create(
                            disposal_request=disposal_request,
                            file=photo,
                            uploaded_by=request.user,
                        )
                    return redirect('waste_disposal_request_detail', permit_id=permit.id, request_id=disposal_request.id)

        if action == 'delete_inspection_photo':
            photo_id = _parse_int(request.POST.get('photo_id'))
            photo = WasteDisposalInspectionPhoto.objects.filter(id=photo_id, disposal_request=disposal_request).first()
            if photo and _can_inspector(request.user):
                photo.file.delete(save=False)
                photo.delete()
            return redirect('waste_disposal_request_detail', permit_id=permit.id, request_id=disposal_request.id)

        if action == 'payment':
            if not _can_admin(request.user):
                review_errors.append('ليس لديك صلاحية لتأكيد الدفع.')
            if disposal_request.status != 'payment_pending':
                review_errors.append('الطلب ليس بانتظار الدفع.')
            if not (disposal_request.disposal_reference or '').strip():
                review_errors.append('يرجى إدخال رقم أمر الدفع أولاً.')
            receipt = request.FILES.get('disposal_payment_receipt')
            if not receipt:
                review_errors.append('يرجى إرفاق إيصال الدفع.')
            else:
                ext = os.path.splitext(receipt.name)[1].lower()
                if ext not in ALLOWED_DOC_EXTENSIONS:
                    review_errors.append('يُسمح فقط بملفات PDF أو صور للإيصال.')
            if not review_errors:
                old_permit_status = permit.status
                disposal_request.disposal_payment_receipt = receipt
                disposal_request.status = 'inspection_pending'
                disposal_request.inspected_by = None
                disposal_request.payment_confirmed_by = request.user
                disposal_request.payment_confirmed_at = timezone.now()
                disposal_request.save(
                    update_fields=[
                        'disposal_payment_receipt', 'status', 'inspected_by', 'updated_at',
                        'payment_confirmed_by', 'payment_confirmed_at',
                    ]
                )
                permit_update_fields = []
                if permit.status != 'inspection_pending':
                    permit.status = 'inspection_pending'
                    permit_update_fields.append('status')
                if permit.unapprovedReason:
                    permit.unapprovedReason = None
                    permit_update_fields.append('unapprovedReason')
                if permit_update_fields:
                    permit.save(update_fields=permit_update_fields)
                InspectorReview.objects.update_or_create(
                    pirmet=permit,
                    defaults={
                        'inspector': None,
                        'inspector_user': None,
                        'isApproved': False,
                        'comments': 'بانتظار استلام مفتش لطلب التخلص.',
                    },
                )
                _log_pirmet_change(
                    permit,
                    'status_change',
                    request.user,
                    old_status=old_permit_status,
                    new_status=permit.status,
                    notes=f'waste_disposal_payment_received:{disposal_request.id}',
                )
                _log_company_change(
                    permit.company,
                    'waste_request_paid',
                    request.user,
                    notes=f'تم تأكيد دفع طلب التخلص رقم {disposal_request.id}.',
                )
                return redirect('waste_disposal_request_detail', permit_id=permit.id, request_id=disposal_request.id)

        if action == 'receive_for_inspection':
            if not _can_inspector(request.user):
                review_errors.append('ليس لديك صلاحية لاستلام الطلب للتفتيش.')
            if disposal_request.status != 'inspection_pending':
                review_errors.append('الطلب ليس جاهزًا للاستلام للتفتيش.')
            if disposal_request.inspected_by_id and disposal_request.inspected_by_id != request.user.id:
                review_errors.append('تم استلام الطلب بواسطة مفتش آخر.')

            if not review_errors:
                if not disposal_request.inspected_by_id:
                    disposal_request.inspected_by = request.user
                    disposal_request.received_by = request.user
                    disposal_request.received_at = timezone.now()
                    disposal_request.save(update_fields=['inspected_by', 'updated_at', 'received_by', 'received_at'])
                    InspectorReview.objects.update_or_create(
                        pirmet=permit,
                        defaults={
                            'inspector': None,
                            'inspector_user': request.user,
                            'isApproved': False,
                            'comments': 'تم استلام طلب التخلص للتفتيش.',
                        },
                    )
                    _log_pirmet_change(
                        permit,
                        'details_update',
                        request.user,
                        notes=f'inspection_received_by:{_display_user_name(request.user)}',
                    )
                return redirect(
                    'waste_disposal_request_detail',
                    permit_id=permit.id,
                    request_id=disposal_request.id,
                )

        if action == 'reassign_inspector':
            if not _can_admin(request.user):
                review_errors.append('ليس لديك صلاحية لتغيير المفتش المستلم.')
            if disposal_request.status != 'inspection_pending':
                review_errors.append('الطلب ليس في مرحلة التفتيش.')
            if not disposal_request.inspected_by_id:
                review_errors.append('لا يمكن تغيير المفتش قبل استلام الطلب.')
            inspector_id = _parse_int(request.POST.get('inspector_id'))
            inspector_user = (
                _inspector_users_qs().filter(id=inspector_id).first()
                if inspector_id
                else None
            )
            if not inspector_user:
                review_errors.append('يرجى اختيار مفتش صحيح.')

            if not review_errors:
                disposal_request.inspected_by = inspector_user
                disposal_request.received_by = inspector_user
                disposal_request.received_at = timezone.now()
                disposal_request.save(update_fields=['inspected_by', 'updated_at', 'received_by', 'received_at'])
                InspectorReview.objects.update_or_create(
                    pirmet=permit,
                    defaults={
                        'inspector': None,
                        'inspector_user': inspector_user,
                        'isApproved': False,
                        'comments': 'تم تغيير المفتش المستلم لطلب التخلص.',
                    },
                )
                _log_pirmet_change(
                    permit,
                    'details_update',
                    request.user,
                    notes=f'inspection_received_by:{_display_user_name(inspector_user)}',
                )
                return redirect(
                    'waste_disposal_request_detail',
                    permit_id=permit.id,
                    request_id=disposal_request.id,
                )

        if action == 'submit_inspection_report':
            if not _can_inspector(request.user):
                review_errors.append('ليس لديك صلاحية لإضافة تقرير التفتيش.')
            if disposal_request.status != 'inspection_pending':
                review_errors.append('الطلب ليس في مرحلة التفتيش.')
            if not disposal_request.inspected_by:
                review_errors.append('يجب استلام الطلب من قبل مفتش قبل إدخال التقرير.')
            elif disposal_request.inspected_by_id != request.user.id:
                review_errors.append('فقط المفتش الذي استلم الطلب يمكنه إدخال تقرير التفتيش.')
            decision = (request.POST.get('inspection_decision') or '').strip().lower()
            notes = (request.POST.get('inspection_notes') or '').strip()
            if decision not in {'approved', 'rejected'}:
                review_errors.append('يرجى اختيار نتيجة التقرير.')
            if decision == 'rejected' and not notes:
                review_errors.append('يرجى كتابة سبب الرفض.')
            photos = request.FILES.getlist('inspection_photos')
            invalid_photos = [
                f.name for f in photos
                if os.path.splitext(f.name)[1].lower() not in ALLOWED_DOC_EXTENSIONS
            ]
            if invalid_photos:
                review_errors.append('يُسمح فقط بملفات PDF أو صور: ' + ', '.join(invalid_photos))
            if not review_errors:
                for photo in photos:
                    WasteDisposalInspectionPhoto.objects.create(
                        disposal_request=disposal_request,
                        file=photo,
                        uploaded_by=request.user,
                    )
                old_permit_status = permit.status
                if decision == 'approved':
                    disposal_request.status = 'completed'
                    permit.status = 'disposal_approved'
                    if permit.unapprovedReason:
                        permit.unapprovedReason = None
                else:
                    disposal_request.status = 'rejected'
                    permit.status = 'disposal_rejected'
                    permit.unapprovedReason = notes or 'Waste disposal inspection rejected.'
                disposal_request.inspection_notes = notes or None
                disposal_request.inspected_by = request.user
                disposal_request.decided_at = timezone.now()
                disposal_request.save(update_fields=[
                    'status', 'inspection_notes', 'inspected_by', 'updated_at', 'decided_at',
                ])
                permit_update_fields = ['status']
                if decision == 'approved' and permit.unapprovedReason is None:
                    pass
                else:
                    permit_update_fields.append('unapprovedReason')
                permit.save(update_fields=permit_update_fields)
                InspectorReview.objects.update_or_create(
                    pirmet=permit,
                    defaults={
                        'inspector': None,
                        'inspector_user': request.user,
                        'isApproved': decision == 'approved',
                        'comments': notes or ('تمت الموافقة على طلب التخلص.' if decision == 'approved' else 'تم رفض طلب التخلص.'),
                    },
                )
                _log_pirmet_change(
                    permit,
                    'status_change',
                    request.user,
                    old_status=old_permit_status,
                    new_status=permit.status,
                    notes=f'Waste disposal request {disposal_request.id} decision: {decision}.',
                )
                _log_pirmet_change(
                    permit,
                    'details_update',
                    request.user,
                    notes=f'waste_disposal_inspection:{disposal_request.id}:{decision}',
                )
                _log_pirmet_change(
                    permit,
                    'details_update',
                    request.user,
                    notes=f'inspection_report:{decision}',
                )
                if notes:
                    _log_pirmet_change(
                        permit,
                        'details_update',
                        request.user,
                        notes=f'inspection_report_notes:{notes}',
                    )
                _log_company_change(
                    permit.company,
                    'waste_request_inspected',
                    request.user,
                    notes=f'نتيجة تفتيش طلب التخلص رقم {disposal_request.id}: {"معتمد" if decision == "approved" else "مرفوض"}.',
                )
                return redirect('waste_disposal_request_detail', permit_id=permit.id, request_id=disposal_request.id)

        if action == 'cancel_admin':
            if not _can_admin(request.user):
                review_errors.append('ليس لديك صلاحية لإغلاق الطلب.')
            elif disposal_request.status in {'approved', 'completed', 'cancelled_admin'}:
                review_errors.append('لا يمكن إغلاق هذا الطلب في حالته الحالية.')
            else:
                cancel_reason = (request.POST.get('cancel_reason') or '').strip()
                if not cancel_reason:
                    review_errors.append('يرجى كتابة سبب الإغلاق.')
                else:
                    disposal_request.status = 'cancelled_admin'
                    disposal_request.cancelled_by = request.user
                    disposal_request.cancelled_at = timezone.now()
                    disposal_request.cancellation_reason = cancel_reason
                    disposal_request.save(update_fields=[
                        'status', 'updated_at', 'cancelled_by', 'cancelled_at', 'cancellation_reason',
                    ])
                    old_permit_status = permit.status
                    # Paying for the request moved the permit itself to
                    # 'inspection_pending'; closing the request ends that
                    # inspection, so the permit returns to its earlier status.
                    if permit.status == 'inspection_pending':
                        permit.status = _permit_status_before_disposal_request(permit, disposal_request.id)
                        permit.save(update_fields=['status'])
                        InspectorReview.objects.filter(pirmet=permit).update(inspector_user=None)
                    _log_pirmet_change(
                        permit,
                        'status_change',
                        request.user,
                        old_status=old_permit_status,
                        new_status=permit.status,
                        notes=f'waste_disposal_request_cancelled:{disposal_request.id}:{cancel_reason}',
                    )
                    return redirect('waste_disposal_request_detail', permit_id=permit.id, request_id=disposal_request.id)

    _final_statuses = {'approved', 'completed', 'cancelled_admin', 'rejected'}
    return render(
        request,
        'hcsd/waste_disposal_request_detail.html',
        {
            'permit': permit,
            'disposal_request': disposal_request,
            'request_documents': request_documents,
            'review_errors': review_errors,
            'can_record_payment': _can_admin(request.user),
            'can_review_request': _can_inspector(request.user),
            'can_receive_disposal_request': can_receive_disposal_request,
            'can_reassign_disposal_inspector': can_reassign_disposal_inspector,
            'can_submit_disposal_report': can_submit_disposal_report,
            'can_upload_inspection_photos': can_upload_inspection_photos,
            'inspection_photos': inspection_photos,
            'assigned_inspector_name': _display_user_name(assigned_inspector) if assigned_inspector else None,
            'assigned_inspector_id': assigned_inspector.id if assigned_inspector else None,
            'inspector_users': _inspector_users_qs(),
            'create_mode': False,
            'show_admin_close_form': (
                _can_admin(request.user)
                and disposal_request.status not in _final_statuses
            ),
            'timeline': _build_disposal_timeline(disposal_request),
        },
    )


