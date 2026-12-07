"""
Website side of the inspection transfer (see hcsd/inspection_transfer.py):
inspection requests brought from the desktop app as files.

URL prefix: /pest-control-inspections/ (a standalone section: own layout, no link from the main site)
- list + drop zone to bring in a request file (admin / data entry)
- detail: the inspector receives the request and writes the report
- result: download the result file to drop into the desktop app
- result/drag: the same result as text for the drag card
"""

import io
import logging
import os

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import content_disposition_header
from django.views.decorators.http import require_POST
from PIL import Image, ImageOps, UnidentifiedImageError

from ..inspection_transfer import (
    DECISIONS, MAX_PHOTO_BYTES, MAX_PHOTOS, PHOTO_EXTENSIONS, TransferError,
    build_result_file, drag_text, parse_request_file,
)
from ..models import RemoteInspectionPhoto, RemoteInspectionRequest
from .common import _can_admin, _can_data_entry, _can_inspector

logger = logging.getLogger(__name__)

TABS = {
    'active': ('الطلبات الحالية', ('pending', 'received')),
    'pending': ('بانتظار الاستلام', ('pending',)),
    'received': ('قيد التفتيش', ('received',)),
    'completed': ('اكتمل التفتيش', ('completed',)),
}
DECISION_ORDER = ['approved', 'requirements_required', 'rejected']
# Phone photos are shrunk when saved so the result (which carries them, also
# when copied or dragged as text) stays small: still clear for a report.
PHOTO_MAX_SIDE = 1600
PHOTO_JPEG_QUALITY = 82
PHOTO_KEEP_UNDER_BYTES = 600 * 1024


def _require_website():
    if settings.DESKTOP_MODE:
        raise Http404


def _can_manage(user):
    return _can_admin(user) or _can_data_entry(user)


def _can_view(user):
    return _can_manage(user) or _can_inspector(user)


def _import_request_file(request):
    """Create a RemoteInspectionRequest from the dropped file, or return an error."""
    try:
        parsed = parse_request_file(request.FILES.get('transfer_file'))
    except TransferError as exc:
        return None, str(exc)
    existing = RemoteInspectionRequest.objects.filter(token=parsed['token']).first()
    if existing:
        return existing, 'هذا الطلب موجود مسبقاً في الموقع.'
    try:
        with transaction.atomic():
            remote = RemoteInspectionRequest.objects.create(imported_by=request.user, **parsed)
    except IntegrityError:  # the same file dropped twice at once
        return RemoteInspectionRequest.objects.get(token=parsed['token']), 'هذا الطلب موجود مسبقاً في الموقع.'
    return remote, None


@login_required
def remote_inspection_list(request):
    _require_website()
    if not _can_view(request.user):
        return redirect('portal_landing')
    can_manage = _can_manage(request.user)
    errors = []
    if request.method == 'POST' and can_manage:
        remote, error = _import_request_file(request)
        if remote and error:
            messages.info(request, error)
            return redirect('remote_inspection_detail', pk=remote.pk)
        if error:
            errors.append(error)
        else:
            messages.success(request, f'تم إنشاء طلب التفتيش: {remote.company_name}.')
            return redirect('remote_inspection_detail', pk=remote.pk)

    tab = request.GET.get('tab') if request.GET.get('tab') in TABS else 'active'
    base = RemoteInspectionRequest.objects.select_related('inspector')
    counts = {key: base.filter(status__in=statuses).count() for key, (_l, statuses) in TABS.items()}
    return render(request, 'hcsd/remote_inspection_list.html', {
        'requests': base.filter(status__in=TABS[tab][1]),
        'tabs': [{'key': k, 'label': label, 'count': counts[k]} for k, (label, _s) in TABS.items()],
        'tab': tab, 'can_manage': can_manage, 'errors': errors,
    })


def _receive(request, remote):
    if not _can_inspector(request.user):
        return 'استلام الطلب للمفتشين فقط.'
    with transaction.atomic():
        locked = RemoteInspectionRequest.objects.select_for_update().get(pk=remote.pk)
        if locked.status != 'pending':
            return 'تم استلام هذا الطلب مسبقاً.'
        locked.status, locked.inspector, locked.received_at = 'received', request.user, timezone.now()
        locked.save(update_fields=['status', 'inspector', 'received_at'])
    return None


def _clean_photos(files):
    if len(files) > MAX_PHOTOS:
        return None, f'الحد الأقصى {MAX_PHOTOS} صورة.'
    for f in files:
        if os.path.splitext(f.name)[1].lower() not in PHOTO_EXTENSIONS:
            return None, 'يُسمح فقط برفع صور JPG/PNG لتقرير التفتيش.'
        if f.size > MAX_PHOTO_BYTES:
            return None, f'الصورة "{f.name}" أكبر من الحجم المسموح.'
        content = f.read()
        try:
            with Image.open(io.BytesIO(content)) as img:
                img.verify()
        except (UnidentifiedImageError, OSError, SyntaxError):
            return None, f'الملف "{f.name}" ليس صورة صالحة.'
        f.seek(0)
    return files, None


def _shrink_photo(name, content):
    """→ (name, bytes): photos larger than PHOTO_MAX_SIDE or
    PHOTO_KEEP_UNDER_BYTES are turned upright, scaled down and saved as JPEG."""
    with Image.open(io.BytesIO(content)) as img:
        if max(img.size) <= PHOTO_MAX_SIDE and len(content) <= PHOTO_KEEP_UNDER_BYTES:
            return name, content
        img = ImageOps.exif_transpose(img)
        img.thumbnail((PHOTO_MAX_SIDE, PHOTO_MAX_SIDE), Image.LANCZOS)
        if img.mode != 'RGB':
            img = img.convert('RGB')
        out = io.BytesIO()
        img.save(out, 'JPEG', quality=PHOTO_JPEG_QUALITY, optimize=True)
    return os.path.splitext(name)[0] + '.jpg', out.getvalue()


def _coordinate(raw, low, high):
    try:
        value = float((raw or '').strip())
    except ValueError:
        return None
    return round(value, 6) if low <= value <= high else None


def _report_errors(request, remote, decision, notes):
    errors = []
    if remote.status != 'received' or remote.inspector_id != request.user.id:
        errors.append('فقط المفتش الذي استلم الطلب يمكنه إدخال التقرير.')
    if decision not in DECISIONS[remote.request_type]:
        errors.append('يرجى اختيار نتيجة التقرير.')
    if decision == 'rejected' and not notes:
        errors.append('يرجى كتابة ملاحظات سبب عدم الاعتماد.')
    return errors


def _submit_report(request, remote):
    decision = (request.POST.get('decision') or '').strip()
    notes = (request.POST.get('notes') or '').strip()[:5000]
    errors = _report_errors(request, remote, decision, notes)
    photos, photo_error = _clean_photos(request.FILES.getlist('photos'))
    if photo_error:
        errors.append(photo_error)
    if errors:
        return errors
    lat = _coordinate(request.POST.get('latitude'), -90, 90)
    lng = _coordinate(request.POST.get('longitude'), -180, 180)
    with transaction.atomic():
        remote.decision, remote.notes = decision, notes
        if lat is not None and lng is not None:
            remote.latitude, remote.longitude = lat, lng
        remote.status, remote.completed_at = 'completed', timezone.now()
        remote.save(update_fields=['decision', 'notes', 'latitude', 'longitude',
                                   'status', 'completed_at'])
        for f in photos:
            name, content = _shrink_photo(os.path.basename(f.name), f.read())
            RemoteInspectionPhoto.objects.create(
                request=remote, image=ContentFile(content, name=name),
            )
    return []


@login_required
def remote_inspection_detail(request, pk):
    _require_website()
    if not _can_view(request.user):
        return redirect('portal_landing')
    remote = get_object_or_404(RemoteInspectionRequest.objects.select_related('inspector'), pk=pk)
    errors = []
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'receive':
            error = _receive(request, remote)
            errors = [error] if error else []
        elif action == 'submit_report':
            errors = _submit_report(request, remote)
        else:
            errors = ['إجراء غير معروف.']
        if not errors:
            return redirect('remote_inspection_detail', pk=remote.pk)

    decisions = [(key, label) for key, label in RemoteInspectionRequest.DECISION_CHOICES
                 if key in DECISIONS[remote.request_type]]
    is_my_inspection = remote.status == 'received' and remote.inspector_id == request.user.id
    return render(request, 'hcsd/remote_inspection_detail.html', {
        'remote': remote,
        'fields': remote.data.get('fields', []),
        'location': remote.data.get('location'),
        'photos': remote.photos.all(),
        'decisions': decisions,
        'errors': errors,
        'can_receive': remote.status == 'pending' and _can_inspector(request.user),
        'can_report': is_my_inspection,
        'can_download': remote.status == 'completed' and (
            _can_manage(request.user) or remote.inspector_id == request.user.id),
    })


def _result_allowed(user, remote):
    return remote.status == 'completed' and (
        _can_manage(user) or remote.inspector_id == user.id)


def _mark_result_taken(remote):
    if not remote.result_downloaded_at:
        remote.result_downloaded_at = timezone.now()
        remote.save(update_fields=['result_downloaded_at'])


@login_required
@require_POST
def remote_inspection_result(request, pk):
    _require_website()
    remote = get_object_or_404(RemoteInspectionRequest, pk=pk)
    if not _result_allowed(request.user, remote):
        return redirect('remote_inspection_detail', pk=pk)
    filename, content = build_result_file(remote)
    _mark_result_taken(remote)
    response = HttpResponse(content, content_type='application/zip')
    response['Content-Disposition'] = content_disposition_header(True, filename)
    return response


@login_required
def remote_inspection_result_drag(request, pk):
    """GET: the result as drag text. POST: the card was dragged out."""
    _require_website()
    remote = get_object_or_404(RemoteInspectionRequest, pk=pk)
    if not _result_allowed(request.user, remote):
        return HttpResponse(status=403)
    if request.method == 'POST':
        _mark_result_taken(remote)
        return HttpResponse(status=204)
    return HttpResponse(drag_text(*build_result_file(remote)),
                        content_type='text/plain; charset=utf-8')
