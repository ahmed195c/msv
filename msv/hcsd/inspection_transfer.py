"""
Desktop ↔ website inspection transfer files.

Request file (.msvreq), made by the desktop app, dropped on the website:
    zip { request.json }
Result file (.msvres), made by the website, dropped into the desktop app:
    zip { result.json, photos/<n>.<ext> ... }

Both are plain zips with a JSON manifest. The token (a UUID created by the
desktop when it exports) ties the result back to the permit it came from;
the desktop only accepts a result whose token it issued itself.
Only what the inspector needs leaves the desktop: no receipts or documents.
"""

import base64
import io
import json
import posixpath
import uuid
import zipfile

from django.utils import timezone
from PIL import Image, UnidentifiedImageError

REQUEST_FORMAT = 'msv-inspection-request'
RESULT_FORMAT = 'msv-inspection-result'
FORMAT_VERSION = 1
REQUEST_EXT = '.msvreq'
RESULT_EXT = '.msvres'

REQUEST_JSON = 'request.json'
RESULT_JSON = 'result.json'
MAX_REQUEST_BYTES = 1 * 1024 * 1024
MAX_RESULT_BYTES = 200 * 1024 * 1024
MAX_JSON_BYTES = 512 * 1024
MAX_PHOTOS = 40
MAX_PHOTO_BYTES = 15 * 1024 * 1024
MAX_FIELD_CHARS = 2000
PHOTO_EXTENSIONS = {'.jpg', '.jpeg', '.png'}
# Dragging a card from one window to the other carries the same zip as text:
# prefix + base64. The drop zone turns it back into a file before submitting.
DRAG_PREFIXES = {REQUEST_EXT: 'MSVREQ1:', RESULT_EXT: 'MSVRES1:'}

SUPPORTED_TYPES = {
    'pest_control': 'تجديد تصريح النشاط',
    'pesticide_transport': 'تصريح مركبة نقل مبيدات',
    'engineer_addition': 'إضافة مهندس',
}
DECISIONS = {
    'pest_control': {'approved', 'requirements_required', 'rejected'},
    'pesticide_transport': {'approved', 'rejected'},
    'engineer_addition': {'approved', 'rejected'},
}


class TransferError(Exception):
    """A transfer file was rejected; the message is shown to the user."""


# ---------------------------------------------------------------------------
# Request snapshot (desktop)
# ---------------------------------------------------------------------------

def _fmt(value):
    if value is None:
        return ''
    if hasattr(value, 'strftime'):
        return value.strftime('%d/%m/%Y')
    return str(value).strip()


def _company_fields(company):
    return [
        ('اسم الشركة', company.name),
        ('رقم الرخصة التجارية', company.number),
        ('انتهاء الرخصة التجارية', company.trade_license_exp),
        ('العنوان', company.address),
        ('المنطقة', company.location_area),
        ('الشارع', company.location_street),
        ('هاتف الشركة', company.landline),
        ('هاتف المالك', company.owner_phone),
    ]


def _engineer_names(company):
    names = [e.name for e in company.engineers.all()]
    if company.enginer and company.enginer.name not in names:
        names.insert(0, company.enginer.name)
    return '، '.join(names)


def _type_fields(pirmet):
    company = pirmet.company
    if pirmet.permit_type == 'pest_control':
        return [
            ('النشاط', company.business_activity),
            ('المهندسون', _engineer_names(company)),
        ]
    if pirmet.permit_type == 'pesticide_transport':
        details = getattr(pirmet, 'transport_details', None)
        if not details:
            return []
        return [
            ('رقم التواصل', details.contact_number),
            ('نوع النشاط', details.activity_type),
            ('نوع المركبة', details.vehicle_type),
            ('لون المركبة', details.vehicle_color),
            ('رقم المركبة', details.vehicle_number),
            ('انتهاء ملكية المركبة', details.vehicle_license_expiry),
            ('جهة الإصدار', details.issue_authority),
        ]
    engineer = pirmet.engineer_to_add
    if not engineer:
        return []
    return [
        ('المهندس المراد إضافته', engineer.name),
        ('رقم الهوية', engineer.national_or_unified_number),
        ('هاتف المهندس', engineer.phone),
    ]


def request_payload(transfer):
    pirmet, company = transfer.pirmet, transfer.pirmet.company
    fields = [
        [label, _fmt(value)]
        for label, value in [('رقم الطلب', pirmet.permit_no or pirmet.pk)]
        + _company_fields(company) + _type_fields(pirmet)
        if _fmt(value)
    ]
    location = None
    if company.latitude is not None and company.longitude is not None:
        location = {'lat': str(company.latitude), 'lng': str(company.longitude)}
    return {
        'format': REQUEST_FORMAT,
        'version': FORMAT_VERSION,
        'token': str(transfer.token),
        'request_type': pirmet.permit_type,
        'desktop_permit_id': pirmet.pk,
        'company_name': company.name,
        'fields': fields,
        'location': location,
        'exported_at': timezone.localtime(transfer.exported_at).isoformat(),
    }


def _safe_name_part(text):
    cleaned = ''.join(ch for ch in str(text) if ch not in '\\/:*?"<>|').strip()
    return cleaned[:60] or 'طلب'


def build_request_file(transfer):
    """→ (filename, bytes) for the desktop's export download."""
    payload = request_payload(transfer)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(REQUEST_JSON, json.dumps(payload, ensure_ascii=False, indent=1))
    name = f'طلب تفتيش - {_safe_name_part(payload["company_name"])}{REQUEST_EXT}'
    return name, buf.getvalue()


def drag_text(filename, content):
    """(filename, zip bytes) from build_*_file → the text a drag card carries."""
    ext = REQUEST_EXT if filename.endswith(REQUEST_EXT) else RESULT_EXT
    return DRAG_PREFIXES[ext] + base64.b64encode(content).decode('ascii')


# ---------------------------------------------------------------------------
# Reading files (shared)
# ---------------------------------------------------------------------------

def _open_zip(uploaded, ext, max_bytes, what):
    if not uploaded:
        raise TransferError(f'يرجى اختيار ملف {what}.')
    if not uploaded.name.lower().endswith(ext):
        raise TransferError(f'هذا ليس ملف {what} (يجب أن ينتهي بـ {ext}).')
    if uploaded.size > max_bytes:
        raise TransferError(f'ملف {what} أكبر من الحجم المسموح.')
    try:
        return zipfile.ZipFile(io.BytesIO(uploaded.read()))
    except zipfile.BadZipFile as exc:
        raise TransferError(f'ملف {what} تالف أو غير صالح.') from exc


def _read_json(zf, name, expected_format, what):
    try:
        info = zf.getinfo(name)
    except KeyError as exc:
        raise TransferError(f'ملف {what} غير صالح.') from exc
    if info.file_size > MAX_JSON_BYTES:
        raise TransferError(f'ملف {what} غير صالح.')
    try:
        data = json.loads(zf.read(info).decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TransferError(f'ملف {what} تالف أو غير صالح.') from exc
    if not isinstance(data, dict) or data.get('format') != expected_format:
        raise TransferError(f'هذا ليس ملف {what}.')
    if data.get('version') != FORMAT_VERSION:
        raise TransferError(f'إصدار ملف {what} غير مدعوم. حدّث النظام ثم أعد المحاولة.')
    return data


def _text(value, limit=MAX_FIELD_CHARS):
    return str(value if value is not None else '').strip()[:limit]


def _token(value, what):
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise TransferError(f'ملف {what} غير صالح.') from exc


def _coordinate(value, low, high):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, 6) if low <= number <= high else None


def _location(value):
    if not isinstance(value, dict):
        return None, None
    lat = _coordinate(value.get('lat'), -90, 90)
    lng = _coordinate(value.get('lng'), -180, 180)
    return (lat, lng) if lat is not None and lng is not None else (None, None)


def parse_request_file(uploaded):
    """Website: validate a dropped request file → clean dict."""
    what = 'طلب التفتيش'
    with _open_zip(uploaded, REQUEST_EXT, MAX_REQUEST_BYTES, what) as zf:
        data = _read_json(zf, REQUEST_JSON, REQUEST_FORMAT, what)
    request_type = data.get('request_type')
    if request_type not in SUPPORTED_TYPES:
        raise TransferError('نوع الطلب في الملف غير مدعوم.')
    try:
        permit_id = int(data.get('desktop_permit_id'))
    except (TypeError, ValueError) as exc:
        raise TransferError(f'ملف {what} غير صالح.') from exc
    fields = [
        [_text(pair[0], 100), _text(pair[1])]
        for pair in (data.get('fields') or [])[:40]
        if isinstance(pair, (list, tuple)) and len(pair) == 2
    ]
    lat, lng = _location(data.get('location'))
    return {
        'token': _token(data.get('token'), what),
        'request_type': request_type,
        'desktop_permit_id': permit_id,
        'company_name': _text(data.get('company_name'), 200) or '—',
        'data': {'fields': fields, 'location': {'lat': lat, 'lng': lng} if lat is not None else None,
                 'exported_at': _text(data.get('exported_at'), 40)},
    }


# ---------------------------------------------------------------------------
# Result file (website → desktop)
# ---------------------------------------------------------------------------

def _photo_ext(name):
    ext = posixpath.splitext(name)[1].lower()
    return ext if ext in PHOTO_EXTENSIONS else '.jpg'


def build_result_file(remote):
    """Website: → (filename, bytes) holding the inspection result and photos."""
    photos = []
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for index, photo in enumerate(remote.photos.all(), start=1):
            name = f'photos/{index}{_photo_ext(photo.image.name)}'
            with photo.image.open('rb') as fh:
                zf.writestr(name, fh.read())
            photos.append(name)
        location = None
        if remote.latitude is not None and remote.longitude is not None:
            location = {'lat': str(remote.latitude), 'lng': str(remote.longitude)}
        payload = {
            'format': RESULT_FORMAT,
            'version': FORMAT_VERSION,
            'token': str(remote.token),
            'request_type': remote.request_type,
            'desktop_permit_id': remote.desktop_permit_id,
            'decision': remote.decision,
            'notes': remote.notes,
            'inspector_name': inspector_display_name(remote.inspector),
            'completed_at': timezone.localtime(remote.completed_at).isoformat() if remote.completed_at else '',
            'location': location,
            'photos': photos,
        }
        zf.writestr(RESULT_JSON, json.dumps(payload, ensure_ascii=False, indent=1))
    name = f'نتيجة تفتيش - {_safe_name_part(remote.company_name)}{RESULT_EXT}'
    return name, buf.getvalue()


def inspector_display_name(user):
    if not user:
        return ''
    return user.get_full_name() or user.username


def _read_photo(zf, name):
    if name not in zf.namelist() or posixpath.splitext(name)[1].lower() not in PHOTO_EXTENSIONS:
        raise TransferError('ملف النتيجة يحتوي صورة غير صالحة.')
    if zf.getinfo(name).file_size > MAX_PHOTO_BYTES:
        raise TransferError('إحدى صور التفتيش أكبر من الحجم المسموح.')
    content = zf.read(name)
    try:
        with Image.open(io.BytesIO(content)) as img:
            img.verify()
    except (UnidentifiedImageError, OSError, SyntaxError) as exc:
        raise TransferError('ملف النتيجة يحتوي صورة تالفة.') from exc
    return posixpath.basename(name), content


def parse_result_file(uploaded):
    """Desktop: validate a dropped result file → clean dict with photo bytes."""
    what = 'نتيجة التفتيش'
    with _open_zip(uploaded, RESULT_EXT, MAX_RESULT_BYTES, what) as zf:
        data = _read_json(zf, RESULT_JSON, RESULT_FORMAT, what)
        request_type = data.get('request_type')
        if request_type not in SUPPORTED_TYPES:
            raise TransferError('نوع الطلب في الملف غير مدعوم.')
        decision = data.get('decision')
        if decision not in DECISIONS[request_type]:
            raise TransferError('نتيجة التفتيش في الملف غير صالحة.')
        names = data.get('photos') or []
        if not isinstance(names, list) or len(names) > MAX_PHOTOS:
            raise TransferError('عدد صور التفتيش في الملف غير صالح.')
        photos = [_read_photo(zf, str(name)) for name in names]
    lat, lng = _location(data.get('location'))
    return {
        'token': _token(data.get('token'), what),
        'request_type': request_type,
        'decision': decision,
        'notes': _text(data.get('notes'), 5000),
        'inspector_name': _text(data.get('inspector_name'), 150),
        'latitude': lat,
        'longitude': lng,
        'photos': photos,
    }
