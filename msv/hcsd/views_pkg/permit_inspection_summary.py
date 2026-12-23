"""
The inspection of one archived permit, in short: its steps, who inspected
it, the result, the inspection photos and the request documents.
Opened from a row of the permits archive.
"""
import os

from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, render

from ..models import PirmetClearance
from .common import (
    INSPECTION_REPORT_PHOTO_PREFIX, VEHICLE_INSPECTION_REPORT_PHOTO_PREFIX,
    _display_user_name, _inspection_report_decision_from_note,
    _inspection_report_photo_docs, _inspector_review_name,
    _vehicle_inspection_report_photo_docs,
)
from .permit_archive import ARCHIVE_TYPES

DECISION_LABELS = {
    'approved': 'معتمد',
    'rejected': 'مرفوض',
    'requirements_required': 'اشتراطات واجبة الاستيفاء',
}
INSPECTION_PAYMENT_NOTES = ('Inspection payment received.', 'Inspection receipt uploaded.')
HEAD_APPROVAL_NOTE = 'Head of section final approval.'
IMAGE_EXTENSIONS = frozenset({'.png', '.jpg', '.jpeg', '.webp'})
PHOTO_NAME_MARKERS = (INSPECTION_REPORT_PHOTO_PREFIX, VEHICLE_INSPECTION_REPORT_PHOTO_PREFIX)


def _latest(logs, prefix):
    """The newest change log entry whose note starts with prefix."""
    return next((log for log in reversed(logs) if log.notes.startswith(prefix)), None)


def _step(label, at=None, by='', note=''):
    return {'label': label, 'done': bool(at), 'at': at, 'by': by, 'note': note}


def _file_entry(field_file, label=None):
    name = os.path.basename(field_file.name or '')
    return {
        'url': field_file.url,
        'name': label or name,
        'is_image': os.path.splitext(name)[1].lower() in IMAGE_EXTENSIONS,
    }


def _inspection_steps(pirmet, logs, review):
    created = next((log for log in logs if log.change_type == 'created'), None)
    received = _latest(logs, 'inspection_received_by:')
    report = _latest(logs, 'inspection_report:')
    transfer = pirmet.inspection_transfers.exclude(result_imported_at=None).first()
    decision = _inspection_report_decision_from_note(report.notes) if report else None

    steps = [_step('تقديم الطلب', created.created_at if created else pirmet.dateOfCreation)]
    if pirmet.permit_type == 'pest_control':
        paid = next((log for log in reversed(logs) if log.notes in INSPECTION_PAYMENT_NOTES), None)
        steps.append(_step('دفع التفتيش', paid.created_at if paid else pirmet.inspection_payment_date))
    inspector = (received.notes.split(':', 1)[1] if received else '') or _inspector_review_name(review) or ''
    steps.append(_step(
        'استلام الطلب للتفتيش', received.created_at if received else None, inspector,
        'عبر الموقع' if transfer else '',
    ))
    steps.append(_step(
        'تقرير التفتيش', report.created_at if report else None,
        _display_user_name(report.changed_by) if report else '',
        DECISION_LABELS.get(decision, ''),
    ))
    if pirmet.permit_type == 'pest_control':
        head = _latest(logs, HEAD_APPROVAL_NOTE)
        steps.append(_step('الاعتماد النهائي', head.created_at if head else None,
                           _display_user_name(head.changed_by) if head else ''))
    steps.append(_step('إصدار التصريح', pirmet.issue_date))
    return steps, inspector, decision


def _photos_and_documents(pirmet):
    if pirmet.permit_type == 'pesticide_transport':
        photo_docs = _vehicle_inspection_report_photo_docs(pirmet)
    else:
        photo_docs = _inspection_report_photo_docs(pirmet)
    photo_ids = {doc.id for doc in photo_docs}
    documents = [
        _file_entry(doc.file) for doc in pirmet.documents.all()
        if doc.id not in photo_ids and not any(m in doc.file.name for m in PHOTO_NAME_MARKERS)
    ]
    if pirmet.request_documents_bundle:
        documents.insert(0, _file_entry(pirmet.request_documents_bundle, 'مستندات الطلب (ملف مجمّع)'))
    return [_file_entry(doc.file) for doc in photo_docs], documents


def _disposal_inspections(pirmet):
    """A waste permit is inspected per disposal request, not on its own."""
    rows = []
    for request in (
        pirmet.waste_disposal_requests
        .select_related('inspected_by', 'received_by')
        .prefetch_related('inspection_photos', 'documents')
        .order_by('-created_at')
    ):
        inspector = request.inspected_by or request.received_by
        rows.append({
            'request': request,
            'inspector': _display_user_name(inspector) if inspector else '',
            'photos': [_file_entry(p.file) for p in request.inspection_photos.all()],
            'documents': [_file_entry(d.file) for d in request.documents.all()],
        })
    return rows


def _report_notes(logs):
    log = _latest(logs, 'inspection_report_notes:')
    return log.notes.split(':', 1)[1].strip() if log else ''


@login_required
def permit_archive_inspection(request, pk):
    pirmet = get_object_or_404(
        PirmetClearance.objects.select_related('company'),
        pk=pk, permit_type__in=ARCHIVE_TYPES,
    )
    logs = list(pirmet.changes.select_related('changed_by').order_by('created_at'))
    review = getattr(pirmet, 'inspectorreview', None)
    context = {'pirmet': pirmet, 'is_waste': pirmet.permit_type == 'waste_disposal'}
    if pirmet.permit_type == 'waste_disposal':
        context['disposals'] = _disposal_inspections(pirmet)
        context['photos'], context['documents'] = [], _photos_and_documents(pirmet)[1]
    else:
        steps, inspector, decision = _inspection_steps(pirmet, logs, review)
        photos, documents = _photos_and_documents(pirmet)
        context.update(
            steps=steps, inspector=inspector, photos=photos, documents=documents,
            decision=decision, decision_label=DECISION_LABELS.get(decision, ''),
            comments=_report_notes(logs) or (review.comments if review else '').strip(),
        )
    return render(request, 'hcsd/_archive_inspection.html', context)
