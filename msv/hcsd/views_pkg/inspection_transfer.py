"""
Desktop app side of the inspection transfer (see hcsd/inspection_transfer.py).

- inspection_transfer_export: a permit awaiting inspection → request file.
- inspection_transfer_drag: the same request as text for the drag card
  (GET), and registering it once the card is dragged (POST).
- inspection_transfer_import: drop the website's result file → the result is
  recorded on the permit exactly like an inspector's report.
"""

import logging
import uuid

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.files.base import ContentFile
from django.db import transaction
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import content_disposition_header
from django.views.decorators.http import require_POST

from ..inspection_transfer import (
    SUPPORTED_TYPES, TransferError, build_request_file, drag_text, parse_result_file,
)
from ..models import InspectionTransfer, InspectorReview, PirmetClearance
from .common import _can_admin, _can_data_entry, _log_pirmet_change
from .engineer_addition import apply_engineer_addition_inspection_report
from .pest_control import apply_activity_inspection_report
from .vehicle import apply_vehicle_inspection_report

logger = logging.getLogger(__name__)

DETAIL_URL_NAMES = {
    'pest_control': 'pest_control_permit_detail',
    'pesticide_transport': 'vehicle_permit_detail',
    'engineer_addition': 'engineer_addition_detail',
}
RECENT_TRANSFERS = 50


def can_send_for_inspection(user):
    """Only admins and data entry send requests to the website for inspection
    and bring the results back."""
    return _can_admin(user) or _can_data_entry(user)


def _require_desktop(user):
    if not settings.DESKTOP_MODE:
        raise Http404
    return can_send_for_inspection(user)


def _pending_pirmet(pirmet_id):
    return get_object_or_404(
        PirmetClearance.objects.select_related(
            'company', 'company__enginer', 'engineer_to_add', 'transport_details',
        ),
        pk=pirmet_id, permit_type__in=SUPPORTED_TYPES,
    )


def _open_transfer(pirmet):
    return pirmet.inspection_transfers.filter(result_imported_at__isnull=True).first()


def _register_transfer(pirmet, user, token=None):
    """The permit's open transfer, created (and logged) the first time it is sent.
    Sending twice gives the same request, so the website never gets two
    requests for one inspection."""
    transfer = _open_transfer(pirmet)
    if transfer is None:
        extra = {'token': token} if token else {}
        transfer = InspectionTransfer.objects.create(pirmet=pirmet, exported_by=user, **extra)
        _log_pirmet_change(pirmet, 'details_update', user, notes='inspection_request_exported')
    return transfer


@login_required
@require_POST
def inspection_transfer_export(request, pirmet_id):
    if not _require_desktop(request.user):
        return redirect('home')
    pirmet = _pending_pirmet(pirmet_id)
    detail_url = DETAIL_URL_NAMES[pirmet.permit_type]
    if pirmet.status != 'inspection_pending':
        messages.error(request, 'لا يمكن إرسال الطلب للتفتيش إلا وهو بانتظار التفتيش.')
        return redirect(detail_url, id=pirmet.id)

    filename, content = build_request_file(_register_transfer(pirmet, request.user))
    response = HttpResponse(content, content_type='application/zip')
    response['Content-Disposition'] = content_disposition_header(True, filename)
    return response


@login_required
def inspection_transfer_drag(request, pirmet_id):
    """GET: the request as drag text (nothing saved: a new request gets a fresh
    token). POST token=…: the card was dragged, so register that token."""
    if not _require_desktop(request.user):
        return HttpResponse(status=403)
    pirmet = _pending_pirmet(pirmet_id)
    if pirmet.status != 'inspection_pending':
        return HttpResponse(status=409)
    if request.method == 'POST':
        try:
            token = uuid.UUID(request.POST.get('token', ''))
        except ValueError:
            return HttpResponseBadRequest()
        with transaction.atomic():
            PirmetClearance.objects.select_for_update().filter(pk=pirmet.pk).first()
            if not InspectionTransfer.objects.filter(token=token).exists():
                # Two pages opened before either was dragged carry different
                # tokens: keep both, whichever result comes back first applies.
                if _open_transfer(pirmet) is None:
                    _register_transfer(pirmet, request.user, token)
                else:
                    InspectionTransfer.objects.create(
                        pirmet=pirmet, exported_by=request.user, token=token)
        return HttpResponse(status=204)
    transfer = _open_transfer(pirmet) or InspectionTransfer(
        pirmet=pirmet, exported_at=timezone.now(),
    )
    response = HttpResponse(drag_text(*build_request_file(transfer)),
                            content_type='text/plain; charset=utf-8')
    response['X-Transfer-Token'] = str(transfer.token)
    return response


def _record_inspector(pirmet, result, actor):
    name = result['inspector_name'] or 'مفتش الموقع'
    InspectorReview.objects.update_or_create(
        pirmet=pirmet,
        defaults={
            'inspector': None,
            'inspector_user': None,
            'isApproved': result['decision'] == 'approved',
            'comments': f'تم التفتيش عبر الموقع — المفتش: {name}',
        },
    )
    _log_pirmet_change(pirmet, 'details_update', actor, notes=f'inspection_received_by:{name}')


def _apply_to_permit(pirmet, result, actor):
    photos = [ContentFile(content, name=name) for name, content in result['photos']]
    decision, notes = result['decision'], result['notes']
    if pirmet.permit_type == 'pest_control':
        apply_activity_inspection_report(
            pirmet, actor, decision, notes, photos, result['latitude'], result['longitude'],
        )
    elif pirmet.permit_type == 'pesticide_transport':
        apply_vehicle_inspection_report(pirmet, actor, decision, notes, photos)
    else:
        apply_engineer_addition_inspection_report(pirmet, actor, decision, notes, photos)


def import_result(result, actor):
    """Record a parsed result file on the permit it was exported from.
    Returns the permit; raises TransferError with a user-facing message."""
    with transaction.atomic():
        transfer = (
            InspectionTransfer.objects.select_for_update()
            .select_related('pirmet', 'pirmet__company')
            .filter(token=result['token']).first()
        )
        if transfer is None:
            raise TransferError('هذه النتيجة لا تخص أي طلب أُرسل للتفتيش من هذا الجهاز.')
        if transfer.result_imported_at:
            raise TransferError('تم استيراد نتيجة هذا الطلب مسبقاً.')
        pirmet = transfer.pirmet
        if pirmet.permit_type != result['request_type']:
            raise TransferError('نوع الطلب في ملف النتيجة لا يطابق الطلب.')
        if pirmet.status != 'inspection_pending':
            raise TransferError('الطلب لم يعد بانتظار التفتيش، لذلك لا يمكن تسجيل النتيجة عليه.')
        _record_inspector(pirmet, result, actor)
        _apply_to_permit(pirmet, result, actor)
        transfer.result_imported_at = timezone.now()
        transfer.result_imported_by = actor
        transfer.result_decision = result['decision']
        transfer.inspector_name = result['inspector_name']
        transfer.save(update_fields=[
            'result_imported_at', 'result_imported_by', 'result_decision', 'inspector_name',
        ])
    return pirmet


@login_required
def inspection_transfer_import(request):
    if not _require_desktop(request.user):
        return redirect('home')
    errors = []
    if request.method == 'POST':
        try:
            pirmet = import_result(parse_result_file(request.FILES.get('transfer_file')), request.user)
        except TransferError as exc:
            errors.append(str(exc))
        else:
            messages.success(request, f'تم تسجيل نتيجة التفتيش على طلب {pirmet.company.name}.')
            return redirect(DETAIL_URL_NAMES[pirmet.permit_type], id=pirmet.id)

    transfers = (
        InspectionTransfer.objects.select_related('pirmet', 'pirmet__company')
        [:RECENT_TRANSFERS]
    )
    rows = [
        {'transfer': t, 'detail_url_name': DETAIL_URL_NAMES.get(t.pirmet.permit_type),
         'type_label': SUPPORTED_TYPES.get(t.pirmet.permit_type, '')}
        for t in transfers
    ]
    return render(request, 'hcsd/inspection_transfer_import.html', {
        'errors': errors, 'rows': rows,
    })
