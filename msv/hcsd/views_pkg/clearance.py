import calendar
import datetime
import io
import os

from django.conf import settings
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import Group, User
from django.http import HttpResponse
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
    FieldWorkSupervisorProfile, WasteDisposalRequest, WasteDisposalRequestDocument,
)
from ..forms import StaffRegistrationForm
from .transfer_marks import add_sent_status, mark_sent_for_inspection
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
    _log_pirmet_change, _log_company_change, _split_activities,
    _activity_keys_for_company, _permit_label_ar, _permit_detail_url_name,
    _certificate_type_for_exam, _certificate_expiry, _enginer_has_passed_for_certificate,
    _is_effective_active_permit, _engineer_no_certificate_notice,
    _group_clearances_by_status, _validate_engineer_for_type,
)

# Colour of each stage card / group on the requests-tracking page:
# action = waiting on payment, error = violation, head = final approval,
# process = with the inspector, waiting = not started yet.
_ACTIVE_STAGE_TONES = {
    'waste_disposal_payment_pending':    'action',
    'waste_disposal_inspection_pending': 'process',
    'inspection_pending':                'process',
    'inspection_received':               'process',
    'inspection_sent':                   'waiting',
    'order_received':                    'waiting',
    'inspection_payment_pending':        'action',
    'review_pending':                    'process',
    'approved':                          'process',
    'inspection_completed':              'process',
    'head_approved':                     'head',
    'payment_pending':                   'action',
    'pesticide_payment_link_pending':    'action',
    'violation_payment_link_pending':    'error',
    'violation_payment_pending':         'error',
}
_FINISHED_STAGE_TONES = {
    'issued':                      'issued',
    'disposal_approved':           'done',
    'closed_requirements_pending': 'action',
    'needs_completion':            'error',
    'rejected':                    'error',
    'disposal_rejected':           'error',
    'cancelled_admin':             'error',
    'disposal_request_closed':     'error',
}

# A request still in progress this many days after it was made counts as late.
CLEARANCE_LATE_DAYS = 7
_NEEDS_ACTION_TONES = frozenset({'action', 'error'})


def _days_label(days):
    if days == 1:
        return 'يوم'
    if days == 2:
        return 'يومان'
    if days <= 10:
        return f'{days} أيام'
    return f'{days} يومًا'


def _age_label(days):
    if days <= 0:
        return 'اليوم'
    if days == 1:
        return 'منذ يوم'
    if days == 2:
        return 'منذ يومين'
    return f'منذ {_days_label(days)}'


# Stages waiting on the company (a payment), not on us: their days are not delay.
CLIENT_WAIT_STATUSES = frozenset({'inspection_payment_pending', 'payment_pending', 'violation_payment_pending'})
CLIENT_WAIT_KEYS = CLIENT_WAIT_STATUSES | {'waste_disposal_payment_pending'}
_DISPOSAL_PAID_NOTE = 'waste_disposal_payment_received:{}'


def _start_of_day(day):
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))


def _our_days(item, transitions, disposal_paid_at, now):
    """Days the request has been with us: its age minus the time spent waiting
    for the company to pay. None while it is waiting for the company now."""
    if getattr(item, 'status_key', item.status) in CLIENT_WAIT_KEYS:
        return None
    if item.active_waste_request:
        # A disposal request is ours from its payment on.
        start = disposal_paid_at.get(item.active_waste_request.id) or _start_of_day(item.row_date)
        return max((now - start).days, 0)
    start = _start_of_day(item.dateOfCreation)
    client_wait = datetime.timedelta()
    status, since = None, start
    for changed_at, old_status, new_status in transitions.get(item.id, ()):
        if status is None:
            status = old_status
        if status in CLIENT_WAIT_STATUSES and changed_at > since:
            client_wait += changed_at - since
        status, since = new_status, max(changed_at, start)
    return max((now - start - client_wait).days, 0)


def _status_transitions(items):
    """Each permit's logged status changes, oldest first, in one query."""
    transitions = {}
    for permit_id, changed_at, old_status, new_status in (
        PirmetChangeLog.objects.filter(pirmet_id__in=[item.id for item in items])
        .exclude(new_status__isnull=True).exclude(new_status='')
        .order_by('created_at').values_list('pirmet_id', 'created_at', 'old_status', 'new_status')
    ):
        transitions.setdefault(permit_id, []).append((changed_at, old_status, new_status))
    return transitions


def _disposal_payment_times(items):
    """When each active disposal request's payment was confirmed, in one query."""
    request_ids = {item.active_waste_request.id for item in items if item.active_waste_request}
    notes = [_DISPOSAL_PAID_NOTE.format(request_id) for request_id in request_ids]
    paid_at = {}
    for note, changed_at in PirmetChangeLog.objects.filter(notes__in=notes).values_list('notes', 'created_at'):
        request_id = int(note.rsplit(':', 1)[1])
        paid_at[request_id] = min(paid_at.get(request_id, changed_at), changed_at)
    return paid_at


def _clearance_summary(active_groups, finished_count):
    """Mark each active request's age and our delay, and count the summary cards."""
    items = [item for group in active_groups for item in group['items']]
    transitions = _status_transitions(items)
    disposal_paid_at = _disposal_payment_times(items)
    now, today = timezone.now(), timezone.localdate()
    late = 0
    for item in items:
        age_days = (today - item.row_date).days if item.row_date else None
        item.age_label = _age_label(age_days) if age_days is not None else ''
        item.our_days = _our_days(item, transitions, disposal_paid_at, now)
        item.waits_for_client = item.our_days is None
        item.is_late = item.our_days is not None and item.our_days >= CLEARANCE_LATE_DAYS
        item.late_label = f'مدة الإنجاز: {_days_label(item.our_days)}' if item.is_late else ''
        late += item.is_late
    return {
        'active': len(items),
        'needs_action': sum(len(g['items']) for g in active_groups if g['tone'] in _NEEDS_ACTION_TONES),
        'late': late,
        'late_days': CLEARANCE_LATE_DAYS,
        'finished': finished_count,
    }


def _current_inspection_receipt(clearance, review, receive_log, report_log):
    """(receiver user, received_at, report_at) for the request's CURRENT
    inspection — not an earlier one on the same permit.

    The permit's change log keeps every past 'received by' entry, so the
    latest one may belong to an earlier inspection (a waste permit's previous
    disposal request, for instance). Who holds the request now is what the
    receive action records: the active disposal request's inspector for a
    waste disposal request, otherwise the permit's InspectorReview."""
    if clearance.permit_type == 'waste_disposal':
        wr = clearance.active_waste_request
        if wr and wr.status == 'inspection_pending' and wr.inspected_by_id:
            return wr.inspected_by, wr.received_at, None
        if not wr and clearance.status in {'disposal_approved', 'disposal_rejected'}:
            # Finished disposal inspection: keep the duration indicator.
            if receive_log and report_log and report_log.created_at >= receive_log.created_at:
                return None, receive_log.created_at, report_log.created_at
        return None, None, None
    if not (review and review.inspector_user_id):
        return None, None, None
    received_at = receive_log.created_at if receive_log else None
    report_at = (
        report_log.created_at
        if report_log and received_at and report_log.created_at >= received_at
        else None
    )
    return review.inspector_user, received_at, report_at


@login_required
def clearance_list(request):
    search_query = (request.GET.get('q') or '').strip()

    _permit_type_tabs = [
        ('pest_control',        'تصاريح مزاولة النشاط'),
        ('pesticide_transport', 'تصاريح المركبة'),
        ('waste_disposal',      'تصاريح التخلص من النفايات'),
        ('engineer_addition',   'طلبات إضافة مهندس'),
    ]
    _valid_tab_keys = {k for k, _ in _permit_type_tabs}
    active_tab = (request.GET.get('tab') or '').strip()
    if active_tab not in _valid_tab_keys:
        active_tab = 'pest_control'

    # Lightweight per-tab active counts (single aggregate query for tab badges)
    _finished_statuses_set = {
        'issued', 'closed_requirements_pending', 'cancelled_admin',
        'disposal_approved', 'disposal_rejected', 'needs_completion', 'rejected',
    }

    _inspector_pirmet_ids = []
    if search_query:
        _via_review = InspectorReview.objects.filter(
            inspector_user__username__icontains=search_query
        ).values_list('pirmet_id', flat=True)
        _via_report = PirmetChangeLog.objects.filter(
            change_type='details_update',
            notes__startswith='inspection_report:',
            changed_by__username__icontains=search_query,
        ).values_list('pirmet_id', flat=True)
        _inspector_pirmet_ids = (
            list(_via_review) + list(_via_report)
        )

    # A permit sitting at 'inspection_completed' whose latest inspection report
    # was NOT approved (rejected / requirements_required) is effectively
    # finished too — same rule the detailed active/finished split below uses —
    # even though its status hasn't transitioned to 'needs_completion'/
    # 'rejected' yet. Exclude those from the "active" tab-badge count as well,
    # otherwise it overcounts requests that are actually done.
    _inspection_completed_ids = list(
        PirmetClearance.objects.filter(
            permit_type__in=list(_valid_tab_keys), status='inspection_completed',
        ).values_list('id', flat=True)
    )
    _non_approved_inspection_completed_ids = set()
    if _inspection_completed_ids:
        _latest_report_logs = (
            PirmetChangeLog.objects.filter(
                pirmet_id__in=_inspection_completed_ids,
                change_type='details_update',
                notes__startswith='inspection_report:',
            )
            .order_by('pirmet_id', '-created_at')
        )
        _seen_pirmet_ids = set()
        for log in _latest_report_logs:
            if log.pirmet_id in _seen_pirmet_ids:
                continue
            _seen_pirmet_ids.add(log.pirmet_id)
            decision = _inspection_report_decision_from_note(log.notes)
            if decision and decision != 'approved':
                _non_approved_inspection_completed_ids.add(log.pirmet_id)

    _counts_base = PirmetClearance.objects.filter(
        permit_type__in=list(_valid_tab_keys)
    ).exclude(status__in=_finished_statuses_set).exclude(id__in=_non_approved_inspection_completed_ids)
    if search_query:
        _counts_base = _counts_base.filter(
            Q(company__name__icontains=search_query)
            | Q(company__number__icontains=search_query)
            | Q(id__in=_inspector_pirmet_ids)
        )
    _tab_active_counts = dict(
        _counts_base.values('permit_type').annotate(c=Count('id')).values_list('permit_type', 'c')
    )
    tab_nav = [
        {'key': k, 'label': l, 'active_count': _tab_active_counts.get(k, 0), 'is_active': k == active_tab}
        for k, l in _permit_type_tabs
    ]

    # Only fetch the active tab's records — not all 4 types at once
    clearances_qs = (
        PirmetClearance.objects.filter(permit_type=active_tab)
        .select_related('company', 'company__enginer', 'transport_details')
        .order_by('-dateOfCreation')
    )
    if search_query:
        clearances_qs = clearances_qs.filter(
            Q(company__name__icontains=search_query)
            | Q(company__number__icontains=search_query)
            | Q(id__in=_inspector_pirmet_ids)
        )
    # Evaluate once — reuse the ID list for all related queries to avoid subqueries
    clearances = list(clearances_qs)
    clearance_ids = [c.id for c in clearances]

    reviews = InspectorReview.objects.filter(pirmet_id__in=clearance_ids).select_related('inspector', 'inspector_user')
    review_map = {review.pirmet_id: review for review in reviews}
    inspection_receive_changes = (
        PirmetChangeLog.objects.filter(
            pirmet_id__in=clearance_ids,
            change_type='details_update',
            notes__startswith='inspection_received_by:',
        )
        .order_by('pirmet_id', '-created_at')
    )
    inspection_report_changes = (
        PirmetChangeLog.objects.filter(
            pirmet_id__in=clearance_ids,
            change_type='details_update',
            notes__startswith='inspection_report:',
        )
        .select_related('changed_by')
        .order_by('pirmet_id', '-created_at')
    )
    inspection_receive_map = {}
    for change in inspection_receive_changes:
        if change.pirmet_id not in inspection_receive_map:
            inspection_receive_map[change.pirmet_id] = change
    inspection_report_map = {}
    for change in inspection_report_changes:
        if change.pirmet_id not in inspection_report_map:
            inspection_report_map[change.pirmet_id] = change

    # Bulk-fetch all documents in one query instead of one query per clearance
    _all_docs = PirmetDocument.objects.filter(pirmet_id__in=clearance_ids).order_by('uploadedAt')
    _docs_map: dict = {}
    for _doc in _all_docs:
        name = _doc.file.name or ''
        if INSPECTION_REPORT_PHOTO_PREFIX in name or VEHICLE_INSPECTION_REPORT_PHOTO_PREFIX in name:
            continue
        _docs_map.setdefault(_doc.pirmet_id, []).append(_doc)

    waste_requests_qs = (
        WasteDisposalRequest.objects.filter(permit_id__in=clearance_ids)
        .select_related('inspected_by')
        .order_by('permit_id', '-created_at', '-id')
    )
    latest_waste_request_map = {}
    latest_active_waste_request_map = {}
    for waste_request in waste_requests_qs:
        if waste_request.permit_id not in latest_waste_request_map:
            latest_waste_request_map[waste_request.permit_id] = waste_request
        if (
            waste_request.status in {'payment_pending', 'inspection_pending'}
            and waste_request.permit_id not in latest_active_waste_request_map
        ):
            latest_active_waste_request_map[waste_request.permit_id] = waste_request

    for clearance in clearances:
        clearance.permit_label_ar = _permit_label_ar(clearance.permit_type)
        clearance.detail_url_name = _permit_detail_url_name(clearance.permit_type)
        clearance.detail_url = reverse(clearance.detail_url_name, kwargs={'id': clearance.id})
        clearance.active_waste_request = None
        # The row's date: the permit request's date, or — when the row stands
        # for a disposal request — that disposal request's own date.
        clearance.row_date = clearance.dateOfCreation
        clearance.disposal_request_closed = False
        if clearance.permit_type == 'waste_disposal':
            latest_waste_request = (
                latest_active_waste_request_map.get(clearance.id)
                or latest_waste_request_map.get(clearance.id)
            )
            if latest_waste_request:
                clearance.row_date = latest_waste_request.request_date
                clearance.disposal_request_closed = latest_waste_request.status == 'cancelled_admin'
                clearance.permit_label_ar = 'طلب التخلص من النفايات'
                clearance.detail_url = reverse(
                    'waste_disposal_request_detail',
                    kwargs={'permit_id': clearance.id, 'request_id': latest_waste_request.id},
                )
            clearance.active_waste_request = latest_active_waste_request_map.get(clearance.id)
        company = clearance.company
        engineer = company.enginer if company else None
        engineer_phone = (engineer.phone or '').strip() if engineer else ''
        owner_phone = (company.owner_phone or '').strip() if company else ''
        landline_phone = (company.landline or '').strip() if company else ''
        clearance.contact_number = engineer_phone or owner_phone or landline_phone or None
        clearance.company_location = (company.address or '').strip() if company and company.address else '-'
        review = review_map.get(clearance.id)
        clearance.inspector_name = _inspector_review_name(review)
        request_docs = _docs_map.get(clearance.id, [])
        clearance.request_documents_count = len(request_docs)
        clearance.has_request_documents = bool(
            clearance.request_documents_bundle
            or clearance.request_documents_count
        )
        receiver, received_at, finished_at = _current_inspection_receipt(
            clearance,
            review,
            inspection_receive_map.get(clearance.id),
            inspection_report_map.get(clearance.id),
        )
        clearance.inspection_assigned_user_id = receiver.id if receiver else None
        clearance.inspection_receiver_name = _display_user_name(receiver) if receiver else None
        # Inspection duration for the admin indicator: receipt -> report, or
        # receipt -> now while the inspection is still open.
        clearance.inspection_duration_hours = None
        clearance.inspection_duration_display = None
        if received_at and (finished_at or clearance.status == 'inspection_pending'):
            delta = (finished_at or timezone.now()) - received_at
            hours = max(int(delta.total_seconds() // 3600), 0)
            clearance.inspection_duration_hours = hours
            clearance.inspection_duration_display = f'{hours // 24} يوم' if hours >= 24 else f'{hours} ساعة'
        clearance.status_key = clearance.status
        if clearance.disposal_request_closed:
            # The row stands for the closed request; the permit stays valid.
            clearance.status_key = 'disposal_request_closed'
        elif clearance.active_waste_request:
            wr_status = clearance.active_waste_request.status
            if wr_status == 'payment_pending':
                clearance.status_key = 'waste_disposal_payment_pending'
            elif wr_status == 'inspection_pending':
                clearance.status_key = 'waste_disposal_inspection_pending'
        elif (
            clearance.status == 'inspection_pending'
            and clearance.inspection_receiver_name
        ):
            clearance.status_key = 'inspection_received'
        report_change = inspection_report_map.get(clearance.id)
        clearance.inspection_report_decision = (
            _inspection_report_decision_from_note(report_change.notes)
            if report_change
            else None
        )
        if not clearance.inspection_report_decision and clearance.permit_type == 'waste_disposal':
            if clearance.status == 'disposal_approved':
                clearance.inspection_report_decision = 'approved'
            elif clearance.status == 'disposal_rejected':
                clearance.inspection_report_decision = 'rejected'
        if (
            clearance.status == 'inspection_completed'
            and clearance.inspection_report_decision == 'approved'
            and clearance.permit_type == 'pesticide_transport'
        ):
            clearance.status_key = 'pesticide_payment_link_pending'

    if settings.DESKTOP_MODE:
        mark_sent_for_inspection(clearances)

    finished_statuses = {
        'issued',
        'closed_requirements_pending',
        'cancelled_admin',
        'disposal_approved',
        'disposal_rejected',
        'needs_completion',
        'rejected',
    }
    active_clearances = []
    finished_clearances = []
    for _item in clearances:
        has_active_waste_request = (
            _item.permit_type == 'waste_disposal'
            and _item.id in latest_active_waste_request_map
        )
        if has_active_waste_request:
            active_clearances.append(_item)
        elif _item.status in finished_statuses:
            finished_clearances.append(_item)
        elif (
            _item.status == 'inspection_completed'
            and _item.inspection_report_decision != 'approved'
        ):
            finished_clearances.append(_item)
        else:
            active_clearances.append(_item)
    inspector_scope_only = _can_inspector(request.user) and not _can_admin(request.user)

    if _can_inspector(request.user):
        current_user_id = request.user.id

        def _active_inspector_sort_key(item):
            item_status = getattr(item, 'status_key', item.status)
            is_ready_to_receive = item_status == 'inspection_pending'
            is_received = item_status == 'inspection_received'
            assigned_to_current = bool(
                is_received
                and item.inspection_assigned_user_id
                and item.inspection_assigned_user_id == current_user_id
            )
            if is_ready_to_receive:
                priority = 0
            elif assigned_to_current:
                priority = 1
            elif is_received:
                priority = 2
            else:
                priority = 3
            created_ordinal = item.dateOfCreation.toordinal() if item.dateOfCreation else 0
            return (priority, -created_ordinal, -item.id)

        active_clearances.sort(key=_active_inspector_sort_key)
    elif _can_admin(request.user):
        def _active_admin_sort_key(item):
            item_status = getattr(item, 'status_key', item.status)
            needs_head_approval = (
                item_status == 'inspection_completed'
                and getattr(item, 'inspection_report_decision', None) == 'approved'
            )
            priority = 0 if needs_head_approval else 1
            created_ordinal = item.dateOfCreation.toordinal() if item.dateOfCreation else 0
            return (priority, -created_ordinal, -item.id)
        active_clearances.sort(key=_active_admin_sort_key)
    else:
        active_clearances.sort(
            key=lambda item: (
                -(item.dateOfCreation.toordinal() if item.dateOfCreation else 0),
                -item.id,
            )
        )

    finished_ids = [item.id for item in finished_clearances]
    finished_completion_map = {}
    if finished_ids:
        completion_logs = (
            PirmetChangeLog.objects.filter(
                pirmet_id__in=finished_ids,
                change_type='status_change',
            )
            .order_by('pirmet_id', '-created_at')
        )
        for log in completion_logs:
            if log.pirmet_id not in finished_completion_map:
                finished_completion_map[log.pirmet_id] = log.created_at
    for item in finished_clearances:
        item._completion_date = finished_completion_map.get(item.id)
    finished_clearances.sort(
        key=lambda item: (
            -(item._completion_date.timestamp() if item._completion_date else 0),
            -item.id,
        )
    )

    status_filter_label_map = {
        'waste_disposal_payment_pending':    'بانتظار دفع طلب الإتلاف',
        'waste_disposal_inspection_pending': 'طلب إتلاف جاهز للاستلام',
        'inspection_received':              'تم استلام الطلب للتفتيش',
        'inspection_pending':              'جاهز للاستلام',
        'order_received':                  'بانتظار إصدار رابط دفع التفتيش',
        'inspection_payment_pending':      'بانتظار دفع التفتيش',
        'review_pending':                  'بانتظار مراجعة المفتش',
        'approved':                        'معتمد من المفتش',
        'head_approved':                   'الاعتماد النهائي',
        'needs_completion':                'غير معتمد',
        'rejected':                        'مرفوض',
        'payment_pending':                 'بانتظار دفع التصريح',
        'issued':                          'تم إصدار التصريح',
        'inspection_completed':            'اكتمل التفتيش',
        'pesticide_payment_link_pending':  'تصريح المركبة - بانتظار إرسال رابط الدفع',
        'violation_payment_link_pending':  'بانتظار إرسال رابط دفع المخالفة',
        'violation_payment_pending':       'بانتظار دفع المخالفة',
        'closed_requirements_pending':     'مغلق - اشتراطات واجبة الاستيفاء',
        'cancelled_admin':                 'مغلق',
        'disposal_approved':               'إتلاف معتمد',
        'disposal_rejected':               'إتلاف مرفوض',
        'disposal_request_closed':         'طلب تخلص مغلق',
    }
    status_section_label_map = {
        'waste_disposal_payment_pending':    'طلبات إتلاف بانتظار الدفع',
        'waste_disposal_inspection_pending': 'طلبات إتلاف جاهزة للاستلام',
        'inspection_received':              'طلبات تم استلامها للتفتيش',
        'inspection_pending':              'طلبات جاهزة للاستلام',
        'order_received':                  'بانتظار إصدار رابط دفع التفتيش',
        'inspection_payment_pending':      'طلبات بانتظار دفع التفتيش',
        'review_pending':                  'طلبات بانتظار مراجعة المفتش',
        'approved':                        'طلبات معتمدة من المفتش',
        'head_approved':                   'طلبات الاعتماد النهائي',
        'needs_completion':                'طلبات غير معتمدة',
        'rejected':                        'طلبات مرفوضة',
        'payment_pending':                 'طلبات بانتظار دفع التصريح',
        'violation_payment_link_pending':  'طلبات بانتظار إرسال رابط دفع المخالفة',
        'violation_payment_pending':       'طلبات بانتظار دفع المخالفة',
        'issued':                          'طلبات صادرة',
        'inspection_completed':            'طلبات اكتمل تفتيشها',
        'pesticide_payment_link_pending':  'تصاريح المركبات - بانتظار إرسال رابط الدفع',
        'closed_requirements_pending':     'طلبات مغلقة - اشتراطات واجبة الاستيفاء',
        'cancelled_admin':                 'طلبات مغلقة',
        'disposal_approved':               'طلبات إتلاف معتمدة',
        'disposal_rejected':               'طلبات إتلاف مرفوضة',
        'disposal_request_closed':         'طلبات تخلص مغلقة',
    }
    active_status_order = [
        'waste_disposal_payment_pending',
        'waste_disposal_inspection_pending',
        'inspection_pending',
        'inspection_received',
        'order_received',
        'inspection_payment_pending',
        'review_pending',
        'approved',
        'head_approved',
        'payment_pending',
        'pesticide_payment_link_pending',
        'violation_payment_link_pending',
        'violation_payment_pending',
    ]
    finished_status_order = [
        'needs_completion',
        'rejected',
        'issued',
        'inspection_completed',
        'closed_requirements_pending',
        'cancelled_admin',
        'disposal_approved',
        'disposal_rejected',
        'disposal_request_closed',
    ]
    if inspector_scope_only:
        active_status_order = ['inspection_pending', 'inspection_received']
        finished_status_order = []
    if settings.DESKTOP_MODE:
        add_sent_status(status_filter_label_map, status_section_label_map, active_status_order)
    all_status_order = active_status_order + finished_status_order

    status_filter = (request.GET.get('status') or 'all').strip()
    if status_filter != 'all' and status_filter not in status_filter_label_map:
        status_filter = 'all'

    if status_filter != 'all':
        active_clearances = [
            item for item in active_clearances
            if getattr(item, 'status_key', item.status) == status_filter
        ]
        finished_clearances = [
            item for item in finished_clearances
            if getattr(item, 'status_key', item.status) == status_filter
        ]

    status_filter_options = [
        {'value': 'all', 'label': 'كل الحالات'},
        *[
            {'value': status_key, 'label': status_filter_label_map.get(status_key, status_key)}
            for status_key in all_status_order
        ],
    ]
    status_filter_label = (
        status_filter_label_map.get(status_filter, 'كل الحالات')
        if status_filter != 'all'
        else 'كل الحالات'
    )

    active_clearance_groups = _group_clearances_by_status(active_clearances, active_status_order, status_section_label_map)
    finished_clearance_groups = _group_clearances_by_status(finished_clearances, finished_status_order, status_section_label_map)
    for group in active_clearance_groups:
        group['tone'] = _ACTIVE_STAGE_TONES.get(group['status'], 'waiting')
    for group in finished_clearance_groups:
        group['tone'] = _FINISHED_STAGE_TONES.get(group['status'], 'waiting')
    summary = _clearance_summary(active_clearance_groups, len(finished_clearances))

    return render(
        request,
        'hcsd/clearance_list.html',
        {
            'clearances': active_clearances,
            'active_clearances': active_clearances,
            'finished_clearances': finished_clearances,
            'active_clearance_groups': active_clearance_groups,
            'finished_clearance_groups': finished_clearance_groups,
            'tab_nav': tab_nav,
            'active_tab': active_tab,
            'query': search_query,
            'status_filter': status_filter,
            'status_filter_label': status_filter_label,
            'status_filter_options': status_filter_options,
            'show_finished_section': not inspector_scope_only,
            'can_create_pirmet': _can_data_entry(request.user),
            'user_is_admin': _can_admin(request.user),
            'form_errors': [],
            'summary': summary,
        },
    )


@login_required
def permit_types(request):
    today = timezone.localdate()
    week_later = today + datetime.timedelta(days=7)

    permit_label_map = {
        'pest_control': 'تصريح مزاولة النشاط',
        'pesticide_transport': 'تصريح المركبة',
        'waste_disposal': 'تصريح التخلص من النفايات',
    }

    def _latest_per_company_type(qs):
        """Keep only the newest permit per (company, permit_type) pair."""
        seen = {}
        for p in qs:
            key = (p.company_id, p.permit_type)
            if key not in seen:
                seen[key] = p
        return list(seen.values())

    def _enrich(permits):
        result = []
        for p in permits:
            engineer = p.company.enginer if p.company else None
            phone = (engineer.phone or '').strip() if engineer else ''
            if not phone and p.company:
                phone = (p.company.owner_phone or p.company.landline or '').strip()
            p.contact_phone = phone or '—'
            p.permit_label = permit_label_map.get(p.permit_type, p.permit_type)
            result.append(p)
        return result

    # Fetch all issued permits ordered newest first so _latest_per_company_type keeps the newest
    all_issued = list(
        PirmetClearance.objects
        .select_related('company', 'company__enginer')
        .filter(status='issued')
        .order_by('-issue_date', '-id')
    )
    latest_issued = _latest_per_company_type(all_issued)

    expiring_permits = []
    for p in latest_issued:
        if p.dateOfExpiry and today <= p.dateOfExpiry <= week_later:
            p.days_left = (p.dateOfExpiry - today).days
            expiring_permits.append(p)
    expiring_permits.sort(key=lambda p: p.dateOfExpiry)

    finished_permits = sorted(
        [p for p in latest_issued if p.dateOfExpiry and p.dateOfExpiry < today],
        key=lambda p: p.dateOfExpiry,
        reverse=True,
    )[:50]

    # Companies with a currently valid waste_disposal permit (for the quick-create modal).
    # A waste permit's status moves on to 'disposal_approved'/'disposal_rejected'
    # once a disposal request against it is decided — those are later stages of
    # the same still-valid permit, not a sign it's no longer issued, so
    # status='issued' alone was wrongly excluding every permit past its first
    # disposal request. _is_effective_active_permit is the already-correct,
    # permit_type-agnostic notion of "currently valid" used elsewhere.
    active_disposal_permits = [
        {'id': p.id, 'company__name': p.company.name, 'company__number': p.company.number}
        for p in PirmetClearance.objects
        .select_related('company')
        .filter(permit_type='waste_disposal')
        .order_by('company__name')
        if _is_effective_active_permit(p, today)
    ]

    # Build latest issued permit expiry per company, per permit type
    from ..models import Company as _Company

    def _latest_expiry_by_company(permit_type):
        seen = set()
        result = {}
        for p in PirmetClearance.objects.filter(
            permit_type=permit_type
        ).order_by('-id'):
            if p.company_id in seen:
                continue
            if not _is_effective_active_permit(p, today):
                continue
            seen.add(p.company_id)
            result[p.company_id] = p.dateOfExpiry
        return result

    def _latest_vehicle_permits_by_company():
        # One entry per (company, physical vehicle) — the latest issued permit
        # for each vehicle_number, not every historical renewal. A company can
        # have more than one active vehicle permit (one per vehicle), so
        # collapsing to "the latest permit overall" was hiding the others; but
        # keeping every renewal ever issued cluttered the list with old,
        # already-superseded permits for the same vehicle.
        seen = set()
        result = {}
        qs = (
            PirmetClearance.objects.filter(permit_type='pesticide_transport', status='issued')
            .select_related('transport_details')
            .order_by('-dateOfCreation', '-id')
        )
        for p in qs:
            vehicle_number = (getattr(p.transport_details, 'vehicle_number', '') or '').strip()
            # No vehicle number on record — don't merge these together, each
            # is its own unknown vehicle rather than risk hiding a real one.
            key = (p.company_id, vehicle_number or f'_pk{p.id}')
            if key in seen:
                continue
            seen.add(key)
            result.setdefault(p.company_id, []).append((p.id, p.dateOfExpiry))
        return result

    pest_expiry_map      = _latest_expiry_by_company('pest_control')
    vehicle_expiries_map = _latest_vehicle_permits_by_company()
    waste_expiry_map     = _latest_expiry_by_company('waste_disposal')

    all_companies = []
    for c in _Company.objects.order_by('name').values('id', 'name', 'number'):
        def _info(expiry_map):
            exp = expiry_map.get(c['id'])
            return exp.isoformat() if exp else '', exp is not None and exp < today

        p_exp, p_expired = _info(pest_expiry_map)
        w_exp, w_expired = _info(waste_expiry_map)
        vehicle_permits = [
            {'id': pk, 'expiry': exp.isoformat() if exp else '', 'expired': exp is not None and exp < today}
            for pk, exp in vehicle_expiries_map.get(c['id'], [])
        ]
        all_companies.append({
            'id': c['id'], 'name': c['name'], 'number': c['number'],
            'pest_expiry': p_exp,     'pest_expired': p_expired,
            'vehicle_permits': vehicle_permits,
            'waste_expiry': w_exp,    'waste_expired': w_expired,
        })

    return render(
        request,
        'hcsd/permit_types.html',
        {
            'can_create_pirmet': _can_data_entry(request.user),
            'expiring_permits': _enrich(expiring_permits),
            'finished_permits': _enrich(finished_permits),
            'active_disposal_permits': active_disposal_permits,
            'all_companies': all_companies,
        },
    )


@login_required
def permits_report_excel(request):
    """Export one row per company with permit status columns (check/cross + permit no)."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    today = timezone.localdate()

    ACTIVITY_LABEL = {
        'public_health_pest_control': 'مكافحة آفات الصحة العامة',
        'termite_control': 'مكافحة النمل الأبيض',
        'grain_pests': 'مكافحة آفات الحبوب',
    }

    # Fetch all companies with related engineer
    companies = list(
        Company.objects.select_related('enginer')
    )
    company_ids = [c.id for c in companies]

    # Fetch all permits ordered: issued first, then newest creation date
    all_permits = list(
        PirmetClearance.objects
        .filter(company_id__in=company_ids)
        .order_by('company_id', 'permit_type', '-dateOfCreation', '-id')
    )

    # Build map: company_id -> {permit_type -> permit}
    # Prefer the latest *issued* permit over any in-progress permit
    permit_map = {}
    for p in all_permits:
        cid = p.company_id
        pt = p.permit_type
        if cid not in permit_map:
            permit_map[cid] = {}
        existing = permit_map[cid].get(pt)
        if existing is None:
            permit_map[cid][pt] = p
        elif existing.status != 'issued' and p.status == 'issued':
            # Replace in-progress permit with an issued one
            permit_map[cid][pt] = p

    # Sort companies: newest pest_control permit first, companies with no permit last
    def _company_sort_key(company):
        pc = permit_map.get(company.id, {}).get('pest_control')
        if pc:
            return (0, -pc.dateOfCreation.toordinal())
        return (1, 0)

    companies.sort(key=_company_sort_key)

    # Active leave map for all engineers
    all_eng_ids = {c.enginer_id for c in companies if c.enginer_id}
    active_leave_map = {
        leave.engineer_id: leave
        for leave in EngineerLeave.objects.filter(
            actual_return_date__isnull=True,
            engineer_id__in=all_eng_ids,
        ).select_related('substitute')
    }

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'تقرير الشركات والتصاريح'
    ws.sheet_view.rightToLeft = True

    # ── Styles ──
    header_font = Font(bold=True, color='FFFFFF', size=11)
    header_fill = PatternFill('solid', fgColor='304357')
    sub_header_fill = PatternFill('solid', fgColor='455c75')
    center = Alignment(horizontal='center', vertical='center', wrap_text=True, readingOrder=2)
    right_align = Alignment(horizontal='right', vertical='center', wrap_text=True, readingOrder=2)
    thin = Side(border_style='thin', color='C0C8D0')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    green_fill = PatternFill('solid', fgColor='D1FAE5')
    red_fill   = PatternFill('solid', fgColor='FEE2E2')
    green_font = Font(bold=True, color='065F46', size=13)
    red_font   = Font(bold=True, color='991B1B', size=13)

    # ── Headers ──
    # Row 1: group headers
    # Row 2: column headers
    PERMIT_TYPES = [
        ('pest_control',       'تصريح النشاط'),
        ('pesticide_transport','تصريح المركبة'),
        ('waste_disposal',     'تصريح النفايات'),
    ]

    # columns: م | اسم الشركة | رقم الرخصة | العنوان | المنطقة | الهاتف | المهندس | حالة المهندس
    #          | [for each permit type: الحالة | رقم التصريح | تاريخ الانتهاء]
    info_cols = ['م', 'اسم الشركة', 'رقم الرخصة', 'العنوان', 'هاتف الشركة', 'المهندس', 'حالة المهندس', 'الأنشطة المرخصة']
    n_info = len(info_cols)
    permit_sub_cols = ['الحالة', 'رقم التصريح', 'تاريخ الانتهاء']
    n_permit_cols = len(permit_sub_cols)

    ws.row_dimensions[1].height = 28
    ws.row_dimensions[2].height = 24

    # Row 1: info group header (merge) + permit group headers (merge each)
    # Merge info cols in row 1
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=n_info)
    cell = ws.cell(row=1, column=1, value='بيانات الشركة')
    cell.font = header_font
    cell.fill = header_fill
    cell.alignment = center
    cell.border = border

    for ti, (pt_key, pt_label) in enumerate(PERMIT_TYPES):
        start_col = n_info + ti * n_permit_cols + 1
        end_col   = start_col + n_permit_cols - 1
        ws.merge_cells(start_row=1, start_column=start_col, end_row=1, end_column=end_col)
        cell = ws.cell(row=1, column=start_col, value=pt_label)
        cell.font = header_font
        cell.fill = sub_header_fill
        cell.alignment = center
        cell.border = border

    # Row 2: individual column headers
    for col_idx, label in enumerate(info_cols, 1):
        cell = ws.cell(row=2, column=col_idx, value=label)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = center
        cell.border = border

    for ti in range(len(PERMIT_TYPES)):
        for si, sub_label in enumerate(permit_sub_cols):
            col_idx = n_info + ti * n_permit_cols + si + 1
            cell = ws.cell(row=2, column=col_idx, value=sub_label)
            cell.font = header_font
            cell.fill = sub_header_fill
            cell.alignment = center
            cell.border = border

    # Column widths
    col_widths = [4, 32, 16, 32, 14, 24, 14, 30]  # info cols
    for _ in PERMIT_TYPES:
        col_widths += [8, 14, 14]                  # status, permit_no, expiry
    for i, w in enumerate(col_widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w

    # ── Data rows ──
    row_num = 3
    for idx, company in enumerate(companies, 1):
        engineer = company.enginer
        eng_name = engineer.name if engineer else ''
        if engineer:
            active_leave = active_leave_map.get(engineer.id)
            eng_status = 'في إجازة' if active_leave else 'في العمل'
        else:
            eng_status = ''

        phone = ''
        if engineer:
            phone = (engineer.phone or '').strip()
        if not phone:
            phone = (company.owner_phone or company.landline or '').strip()

        # Get allowed activities from the latest active pest_control permit
        active_pc_permit = permit_map.get(company.id, {}).get('pest_control')
        activities_display = ''
        if active_pc_permit and active_pc_permit.allowed_activities:
            keys = [k.strip() for k in active_pc_permit.allowed_activities.split(',') if k.strip()]
            activities_display = ' / '.join(
                ACTIVITY_LABEL.get(k, k) for k in keys
            )

        info_data = [
            idx,
            company.name or '',
            company.number or '',
            company.address or '',
            phone,
            eng_name,
            eng_status,
            activities_display,
        ]

        ws.row_dimensions[row_num].height = 20
        for col_idx, value in enumerate(info_data, 1):
            cell = ws.cell(row=row_num, column=col_idx, value=value)
            cell.alignment = center if col_idx == 1 else right_align
            cell.border = border

        company_permits = permit_map.get(company.id, {})
        for ti, (pt_key, _) in enumerate(PERMIT_TYPES):
            p = company_permits.get(pt_key)
            base_col = n_info + ti * n_permit_cols + 1

            if p is None:
                # No permit at all
                status_val = '✗'
                permit_no_val = ''
                expiry_val = ''
                s_fill = red_fill
                s_font = red_font
            else:
                is_active = (
                    p.status == 'issued'
                    and (not p.dateOfExpiry or p.dateOfExpiry >= today)
                )
                status_val = '✓' if is_active else '✗'
                permit_no_val = p.permit_no or ''
                expiry_val = p.dateOfExpiry.strftime('%d/%m/%Y') if p.dateOfExpiry else ''
                s_fill = green_fill if is_active else red_fill
                s_font = green_font if is_active else red_font

            # Status cell (✓ / ✗)
            c = ws.cell(row=row_num, column=base_col, value=status_val)
            c.font = s_font
            c.fill = s_fill
            c.alignment = center
            c.border = border

            # Permit number
            c2 = ws.cell(row=row_num, column=base_col + 1, value=permit_no_val)
            c2.alignment = center
            c2.border = border

            # Expiry date
            c3 = ws.cell(row=row_num, column=base_col + 2, value=expiry_val)
            c3.alignment = center
            c3.border = border

        row_num += 1

    ws.freeze_panes = 'B3'

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    filename = f"companies_report_{today.strftime('%Y%m%d')}.xlsx"
    response = HttpResponse(
        output.read(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@login_required
def inspector_report_excel(request):
    """Export inspector performance report: rows = inspectors, cols = permit type × decision."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    today = timezone.localdate()

    PERMIT_TYPES = [
        ('pest_control',        'تصريح النشاط'),
        ('pesticide_transport', 'تصريح المركبة'),
        ('waste_disposal',      'تصريح النفايات'),
    ]
    PT_KEYS = [k for k, _ in PERMIT_TYPES]

    # Only count permits where inspection is actually completed
    COMPLETED_STATUSES = {
        'inspection_completed', 'head_approved', 'approved',
        'violation_payment_link_pending', 'violation_payment_pending',
        'payment_pending', 'issued', 'cancelled_admin',
        'closed_requirements_pending', 'needs_completion',
    }

    # Fetch all reviews with related data (completed permits only)
    reviews = list(
        InspectorReview.objects
        .select_related('inspector_user', 'pirmet')
        .filter(
            inspector_user__isnull=False,
            pirmet__status__in=COMPLETED_STATUSES,
        )
    )

    # Fetch change-log decisions for all permits (new-flow stores decision here)
    from collections import defaultdict
    pirmet_ids = [r.pirmet_id for r in reviews if r.pirmet_id]
    log_decisions = {}
    for log in (
        PirmetChangeLog.objects
        .filter(
            pirmet_id__in=pirmet_ids,
            change_type='details_update',
            notes__startswith='inspection_report:',
        )
        .order_by('pirmet_id', '-created_at')
        .values('pirmet_id', 'notes')
    ):
        pid = log['pirmet_id']
        if pid not in log_decisions:
            dec = log['notes'].split(':', 1)[1].strip().lower()
            if dec in {'approved', 'rejected', 'requirements_required'}:
                log_decisions[pid] = dec

    # Build: {user_id: {permit_type: {approved: N, rejected: N}}}
    stats = defaultdict(lambda: {pt: {'approved': 0, 'rejected': 0} for pt in PT_KEYS})
    user_map = {}

    for r in reviews:
        uid = r.inspector_user_id
        pt = r.pirmet.permit_type if r.pirmet_id else None
        if pt not in PT_KEYS:
            continue
        user_map[uid] = r.inspector_user

        # New flow: decision stored in change log (accurate)
        # Old flow: no change log entry → fall back to isApproved
        log_dec = log_decisions.get(r.pirmet_id)
        if log_dec == 'approved':
            decision = 'approved'
        elif log_dec in ('rejected', 'requirements_required'):
            decision = 'rejected'
        elif r.isApproved:
            decision = 'approved'
        else:
            decision = 'rejected'

        stats[uid][pt][decision] += 1

    # Sort inspectors by total reviews desc
    inspector_ids = sorted(
        user_map.keys(),
        key=lambda uid: sum(
            stats[uid][pt]['approved'] + stats[uid][pt]['rejected']
            for pt in PT_KEYS
        ),
        reverse=True,
    )

    # ── Styles ──
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'تقرير المفتشين'
    ws.sheet_view.rightToLeft = True

    header_font   = Font(bold=True, color='FFFFFF', size=11)
    header_fill   = PatternFill('solid', fgColor='1e293b')
    sub_fill_ap   = PatternFill('solid', fgColor='166534')
    sub_fill_rj   = PatternFill('solid', fgColor='991b1b')
    sub_fill_tot  = PatternFill('solid', fgColor='374151')
    center        = Alignment(horizontal='center', vertical='center', wrap_text=True, readingOrder=2)
    right_align   = Alignment(horizontal='right',  vertical='center', wrap_text=True, readingOrder=2)
    thin          = Side(border_style='thin', color='C0C8D0')
    border        = Border(left=thin, right=thin, top=thin, bottom=thin)

    green_fill = PatternFill('solid', fgColor='D1FAE5')
    red_fill   = PatternFill('solid', fgColor='FEE2E2')
    green_font = Font(bold=True, color='065F46')
    red_font   = Font(bold=True, color='991B1B')
    gray_fill  = PatternFill('solid', fgColor='F3F4F6')
    gray_font  = Font(bold=True, color='374151')

    ws.row_dimensions[1].height = 26
    ws.row_dimensions[2].height = 22

    # ── Row 1: group headers ──
    # Info group
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=2)
    c = ws.cell(row=1, column=1, value='بيانات المفتش')
    c.font = header_font; c.fill = header_fill; c.alignment = center; c.border = border

    # Permit type groups (3 cols each: اعتماد | رفض | المجموع)
    for ti, (_, pt_label) in enumerate(PERMIT_TYPES):
        sc = 3 + ti * 3
        ws.merge_cells(start_row=1, start_column=sc, end_row=1, end_column=sc + 2)
        c = ws.cell(row=1, column=sc, value=pt_label)
        c.font = header_font; c.fill = header_fill; c.alignment = center; c.border = border

    # Total group
    total_col = 3 + len(PERMIT_TYPES) * 3
    ws.merge_cells(start_row=1, start_column=total_col, end_row=1, end_column=total_col + 2)
    c = ws.cell(row=1, column=total_col, value='الإجمالي')
    c.font = header_font; c.fill = header_fill; c.alignment = center; c.border = border

    # ── Row 2: sub-headers ──
    for ci, label in enumerate(['م', 'اسم المفتش'], 1):
        c = ws.cell(row=2, column=ci, value=label)
        c.font = header_font; c.fill = header_fill; c.alignment = center; c.border = border

    sub_labels = ['اعتماد', 'رفض', 'المجموع']
    for ti in range(len(PERMIT_TYPES)):
        for si, sl in enumerate(sub_labels):
            col = 3 + ti * 3 + si
            c = ws.cell(row=2, column=col, value=sl)
            c.font = header_font
            c.fill = sub_fill_ap if si == 0 else (sub_fill_rj if si == 1 else sub_fill_tot)
            c.alignment = center; c.border = border

    for si, sl in enumerate(sub_labels):
        col = total_col + si
        c = ws.cell(row=2, column=col, value=sl)
        c.font = header_font
        c.fill = sub_fill_ap if si == 0 else (sub_fill_rj if si == 1 else sub_fill_tot)
        c.alignment = center; c.border = border

    # ── Column widths ──
    ws.column_dimensions['A'].width = 5
    ws.column_dimensions['B'].width = 26
    for ti in range(len(PERMIT_TYPES)):
        for si in range(3):
            ws.column_dimensions[get_column_letter(3 + ti * 3 + si)].width = 10
    for si in range(3):
        ws.column_dimensions[get_column_letter(total_col + si)].width = 10

    # ── Data rows ──
    row_num = 3
    total_approved_all = 0
    total_rejected_all = 0

    for idx, uid in enumerate(inspector_ids, 1):
        user = user_map[uid]
        name = user.get_full_name() or user.username
        ws.row_dimensions[row_num].height = 19

        ws.cell(row=row_num, column=1, value=idx).alignment = center
        ws.cell(row=row_num, column=1).border = border
        ws.cell(row=row_num, column=2, value=name).alignment = right_align
        ws.cell(row=row_num, column=2).border = border

        row_approved = 0
        row_rejected = 0

        for ti, (pt_key, _) in enumerate(PERMIT_TYPES):
            ap = stats[uid][pt_key]['approved']
            rj = stats[uid][pt_key]['rejected']
            tot = ap + rj
            row_approved += ap
            row_rejected += rj

            base = 3 + ti * 3
            ca = ws.cell(row=row_num, column=base, value=ap or '')
            ca.alignment = center; ca.border = border
            if ap: ca.fill = green_fill; ca.font = green_font

            cr = ws.cell(row=row_num, column=base + 1, value=rj or '')
            cr.alignment = center; cr.border = border
            if rj: cr.fill = red_fill; cr.font = red_font

            ct = ws.cell(row=row_num, column=base + 2, value=tot or '')
            ct.alignment = center; ct.border = border
            if tot: ct.fill = gray_fill; ct.font = gray_font

        total_approved_all += row_approved
        total_rejected_all += row_rejected

        ca2 = ws.cell(row=row_num, column=total_col, value=row_approved or '')
        ca2.alignment = center; ca2.border = border
        if row_approved: ca2.fill = green_fill; ca2.font = green_font

        cr2 = ws.cell(row=row_num, column=total_col + 1, value=row_rejected or '')
        cr2.alignment = center; cr2.border = border
        if row_rejected: cr2.fill = red_fill; cr2.font = red_font

        ct2 = ws.cell(row=row_num, column=total_col + 2, value=(row_approved + row_rejected) or '')
        ct2.alignment = center; ct2.border = border
        if row_approved + row_rejected: ct2.fill = gray_fill; ct2.font = gray_font

        row_num += 1

    # ── Totals row ──
    ws.row_dimensions[row_num].height = 20
    total_font = Font(bold=True, size=11)
    total_fill = PatternFill('solid', fgColor='E2E8F0')

    ws.merge_cells(start_row=row_num, start_column=1, end_row=row_num, end_column=2)
    ct = ws.cell(row=row_num, column=1, value='الإجمالي')
    ct.font = total_font; ct.fill = total_fill; ct.alignment = center; ct.border = border

    grand_approved = 0
    grand_rejected = 0
    for ti, (pt_key, _) in enumerate(PERMIT_TYPES):
        ap_total = sum(stats[uid][pt_key]['approved'] for uid in inspector_ids)
        rj_total = sum(stats[uid][pt_key]['rejected'] for uid in inspector_ids)
        grand_approved += ap_total
        grand_rejected += rj_total
        base = 3 + ti * 3

        c = ws.cell(row=row_num, column=base, value=ap_total or '')
        c.font = total_font; c.fill = total_fill; c.alignment = center; c.border = border
        c = ws.cell(row=row_num, column=base + 1, value=rj_total or '')
        c.font = total_font; c.fill = total_fill; c.alignment = center; c.border = border
        c = ws.cell(row=row_num, column=base + 2, value=(ap_total + rj_total) or '')
        c.font = total_font; c.fill = total_fill; c.alignment = center; c.border = border

    c = ws.cell(row=row_num, column=total_col, value=grand_approved or '')
    c.font = total_font; c.fill = total_fill; c.alignment = center; c.border = border
    c = ws.cell(row=row_num, column=total_col + 1, value=grand_rejected or '')
    c.font = total_font; c.fill = total_fill; c.alignment = center; c.border = border
    c = ws.cell(row=row_num, column=total_col + 2, value=(grand_approved + grand_rejected) or '')
    c.font = total_font; c.fill = total_fill; c.alignment = center; c.border = border

    ws.freeze_panes = 'C3'

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    filename = f"inspector_report_{today.strftime('%Y%m%d')}.xlsx"
    response = HttpResponse(
        output.read(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@login_required
def permits_monthly_report_excel(request):
    """Monthly Excel report: issued permits within a date range, grouped by type."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
    from collections import Counter

    today = timezone.localdate()

    raw_from = (request.GET.get('date_from') or '').strip()
    raw_to   = (request.GET.get('date_to')   or '').strip()
    try:
        date_from = datetime.date.fromisoformat(raw_from)
    except ValueError:
        date_from = today.replace(day=1)
    try:
        date_to = datetime.date.fromisoformat(raw_to)
    except ValueError:
        date_to = today

    PERMIT_TYPE_LABELS = {
        'pest_control':        'تصريح مزاولة النشاط',
        'pesticide_transport': 'تصريح المركبة',
        'waste_disposal':      'تصريح التخلص من النفايات',
        'engineer_addition':   'إضافة مهندس',
    }

    from ..models import InspectorReview, PirmetChangeLog

    # pest_control and waste_disposal permits reuse `status` for their
    # ongoing lifecycle after issuance (periodic re-inspection for activity
    # permits; each individual container-disposal request for waste-disposal
    # permits), so a permit issued this month with any later activity is no
    # longer status='issued' by report time. issue_date is the stable record
    # of "was this permit issued in range" — a reverted/cancelled issuance
    # clears issue_date back to null, so this still correctly excludes those.
    permits = list(
        PirmetClearance.objects
        .filter(issue_date__gte=date_from, issue_date__lte=date_to)
        .select_related('company', 'approvedBy', 'head_approved_by')
        .order_by('permit_type', 'issue_date', 'id')
    )

    permit_ids = [p.id for p in permits]

    # Inspector: OneToOne InspectorReview → inspector_user
    inspector_map = {
        r.pirmet_id: r.inspector_user
        for r in InspectorReview.objects
            .filter(pirmet_id__in=permit_ids)
            .select_related('inspector_user')
    }

    # Creator: first PirmetChangeLog with change_type='created'
    creator_map = {}
    for log in (PirmetChangeLog.objects
                .filter(pirmet_id__in=permit_ids, change_type='created')
                .select_related('changed_by')
                .order_by('created_at')):
        if log.pirmet_id not in creator_map:
            creator_map[log.pirmet_id] = log.changed_by

    NCOLS = 8

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'التقرير الشهري'
    ws.sheet_view.rightToLeft = True

    def _side():
        return Side(style='thin', color='999999')

    thin_border = Border(left=_side(), right=_side(), top=_side(), bottom=_side())
    header_fill = PatternFill('solid', fgColor='1a5276')
    subhdr_fill = PatternFill('solid', fgColor='2e86c1')
    total_fill  = PatternFill('solid', fgColor='d4e8c2')
    alt_fill    = PatternFill('solid', fgColor='f0f7ff')

    def _cell(r, col, value, bold=False, fill=None, align='center', fcolor='000000', size=11):
        c = ws.cell(row=r, column=col, value=value)
        c.font = Font(name='Arial', bold=bold, color=fcolor, size=size)
        c.alignment = Alignment(horizontal=align, vertical='center', wrap_text=True)
        c.border = thin_border
        if fill:
            c.fill = fill
        return c

    # Title
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=NCOLS)
    t = ws.cell(row=1, column=1,
                value=f'التقرير الشهري للتصاريح المنجزة  —  {date_from.strftime("%d/%m/%Y")} إلى {date_to.strftime("%d/%m/%Y")}')
    t.font = Font(name='Arial', bold=True, size=14, color='FFFFFF')
    t.fill = header_fill
    t.alignment = Alignment(horizontal='center', vertical='center')
    ws.row_dimensions[1].height = 32

    # Summary
    type_counts = Counter(p.permit_type for p in permits)
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=NCOLS)
    parts = [f'{PERMIT_TYPE_LABELS.get(pt, pt)}: {cnt}' for pt, cnt in type_counts.items()]
    parts.append(f'الإجمالي: {len(permits)}')
    s = ws.cell(row=2, column=1, value='   |   '.join(parts))
    s.font = Font(name='Arial', bold=True, size=11, color='1a5276')
    s.fill = PatternFill('solid', fgColor='d6eaf8')
    s.alignment = Alignment(horizontal='center', vertical='center')
    ws.row_dimensions[2].height = 22

    # Column headers
    HEADERS    = ['#', 'اسم الشركة', 'نوع التصريح', 'رقم التصريح', 'تاريخ الإصدار', 'تاريخ الانتهاء', 'منشئ الطلب', 'اسم المفتش']
    COL_WIDTHS = [5,   30,           22,             14,             14,               14,               20,            20]
    for col, (hdr, w) in enumerate(zip(HEADERS, COL_WIDTHS), start=1):
        _cell(3, col, hdr, bold=True, fill=subhdr_fill, fcolor='FFFFFF')
        ws.column_dimensions[get_column_letter(col)].width = w
    ws.row_dimensions[3].height = 20

    # Data rows
    current_type = None
    row = 4
    counter = 0
    for p in permits:
        if p.permit_type != current_type:
            current_type = p.permit_type
            ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=NCOLS)
            label = PERMIT_TYPE_LABELS.get(p.permit_type, p.permit_type)
            sep = ws.cell(row=row, column=1, value=f'{label}  ({type_counts[p.permit_type]} تصريح)')
            sep.font = Font(name='Arial', bold=True, size=11, color='1a5276')
            sep.fill = PatternFill('solid', fgColor='eaf4fb')
            sep.alignment = Alignment(horizontal='right', vertical='center')
            sep.border = thin_border
            ws.row_dimensions[row].height = 18
            row += 1
            counter = 0

        counter += 1
        fill = alt_fill if counter % 2 == 0 else None

        inspector = inspector_map.get(p.id)
        insp_name = inspector.get_full_name() or inspector.username if inspector else '—'
        creator   = creator_map.get(p.id)
        cre_name  = creator.get_full_name() or creator.username if creator else '—'

        _cell(row, 1, counter, fill=fill)
        _cell(row, 2, p.company.name if p.company else '—', align='right', fill=fill)
        _cell(row, 3, PERMIT_TYPE_LABELS.get(p.permit_type, p.permit_type), fill=fill)
        _cell(row, 4, p.permit_no or '—', fill=fill)
        _cell(row, 5, p.issue_date.strftime('%d/%m/%Y') if p.issue_date else '—', fill=fill)
        _cell(row, 6, p.dateOfExpiry.strftime('%d/%m/%Y') if p.dateOfExpiry else '—', fill=fill)
        _cell(row, 7, cre_name, fill=fill)
        _cell(row, 8, insp_name, fill=fill)
        ws.row_dimensions[row].height = 17
        row += 1

    # Total row
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=6)
    _cell(row, 1, f'الإجمالي: {len(permits)} تصريح منجز', bold=True, fill=total_fill, align='right')
    ws.merge_cells(start_row=row, start_column=7, end_row=row, end_column=NCOLS)
    _cell(row, 7, f'{date_from.strftime("%d/%m/%Y")} — {date_to.strftime("%d/%m/%Y")}', bold=True, fill=total_fill)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    filename = f'permits_monthly_{date_from.strftime("%Y-%m")}.xlsx'
    response = HttpResponse(
        output.read(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response
