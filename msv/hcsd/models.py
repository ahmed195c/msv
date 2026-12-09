import posixpath
import random
import re
import uuid

from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.storage import FileSystemStorage
from django.core.validators import FileExtensionValidator, MaxValueValidator, MinValueValidator
from django.db import IntegrityError, models
from django.utils import timezone
from django.utils.deconstruct import deconstructible

ACTIVITY_PERMIT_FOLDER = 'تجديد تصريح النشاط'
ACTIVITY_PERMIT_DOCS_FOLDER = 'أوراق الطلب'
ACTIVITY_PERMIT_PDFS_FOLDER = 'التصاريح'
PERMIT_RECEIPT_LABEL = 'إيصال دفع التصريح'
INSPECTION_RECEIPT_LABEL = 'إيصال دفع التفتيش'
COMPANY_FOLDER_MAX_LEN = 40
_UNSAFE_FOLDER_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def company_folder_name(company):
    """Company name made safe as a Windows folder/file name."""
    name = _UNSAFE_FOLDER_CHARS.sub('_', company.name or '')
    return name[:COMPANY_FOLDER_MAX_LEN].strip(' .') or f'company_{company.pk}'


@deconstructible
class ActivityPermitUploadPath:
    """upload_to for files attached to a permit. In the desktop build,
    activity (pest_control) permit files are filed for browsing in Explorer
    as تجديد تصريح النشاط/أوراق الطلب/<YYYY-MM of the permit>/<company name>/<file>; every
    other permit type, and the server, keep the flat default_dir."""

    def __init__(self, default_dir, file_label=None):
        self.default_dir = default_dir
        self.file_label = file_label

    def __call__(self, instance, filename):
        permit = getattr(instance, 'pirmet', instance)
        if not (settings.DESKTOP_MODE and permit.permit_type == 'pest_control'):
            return posixpath.join(self.default_dir, filename)
        month = (permit.dateOfCreation or timezone.localdate()).strftime('%Y-%m')
        if self.file_label:
            # e.g. "إيصال دفع التصريح - <company>.pdf", keeping the upload's extension.
            ext = _UNSAFE_FOLDER_CHARS.sub('', posixpath.splitext(filename)[1].lower())
            filename = f'{self.file_label} - {company_folder_name(permit.company)}{ext}'
        return posixpath.join(
            ACTIVITY_PERMIT_FOLDER, ACTIVITY_PERMIT_DOCS_FOLDER, month,
            company_folder_name(permit.company), filename,
        )

    def __eq__(self, other):
        return (
            isinstance(other, ActivityPermitUploadPath)
            and other.default_dir == self.default_dir
            and other.file_label == self.file_label
        )


@deconstructible
class ActivityPermitStorage(FileSystemStorage):
    """Default storage, except the desktop build keeps spaces in file names
    (Django turns them into '_') so labelled receipts read naturally in
    Explorer. Names reaching here were already sanitized by
    ActivityPermitUploadPath / company_folder_name."""

    def get_valid_name(self, name):
        if not settings.DESKTOP_MODE:
            return super().get_valid_name(name)
        return _UNSAFE_FOLDER_CHARS.sub('_', name).strip(' .') or super().get_valid_name(name)

    def get_available_name(self, name, max_length=None):
        # A re-uploaded labelled receipt replaces the old one under the same
        # name instead of piling up "<name>_<random>" copies.
        if settings.DESKTOP_MODE and posixpath.basename(name).startswith(
            (PERMIT_RECEIPT_LABEL, INSPECTION_RECEIPT_LABEL)
        ):
            self.delete(name)
            return name
        return super().get_available_name(name, max_length=max_length)


BUSINESS_ACTIVITY_CHOICES = [
    ('pest_control', 'نشاط مكافحة'),
    ('buy_sell', 'نشاط بيع وشراء'),
    ('cleaning', 'نشاط نظافة'),
]


class Company(models.Model):
    name = models.CharField(max_length=100)
    number = models.CharField(max_length=50)
    address = models.CharField(max_length=255)
    trade_license_exp = models.DateField(null=True, blank=True)
    business_activity = models.TextField(null=True, blank=True)
    landline = models.CharField(max_length=30, null=True, blank=True)
    owner_phone = models.CharField(max_length=30, null=True, blank=True)
    email = models.EmailField(null=True, blank=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    location_area = models.CharField(max_length=150, null=True, blank=True)
    location_street = models.CharField(max_length=180, null=True, blank=True)
    pest_control_type = models.CharField(
        max_length=30,
        null=True,
        blank=True,
        choices=[
            ('public_health_pest_control', 'Public Health Pest Control'),
            ('termite_control', 'Termite Control'),
            ('grain_pests', 'Grain Pests Control'),
        ],
    )
    enginer = models.ForeignKey(
        'Enginer', on_delete=models.SET_NULL, null=True, blank=True
    )
    engineers = models.ManyToManyField(
        'Enginer',
        blank=True,
        related_name='companies',
    )
    companyDocuments = models.FileField(upload_to='company_documents/', null=True, blank=True)

    def business_activity_list(self):
        if not self.business_activity:
            return []
        return [
            item.strip()
            for item in self.business_activity.split(',')
            if item.strip()
        ]

    @property
    def business_activity_display(self):
        labels = []
        lookup = dict(BUSINESS_ACTIVITY_CHOICES)
        for item in self.business_activity_list():
            labels.append(lookup.get(item, item))
        return '، '.join(labels)

    def __str__(self):
        return self.name
    
class Enginer(models.Model):
    name = models.CharField(max_length=100)
    national_or_unified_number = models.CharField(max_length=50, null=True, blank=True)
    email = models.EmailField(blank=True, default='')
    phone = models.CharField(max_length=20)
    card_number = models.CharField(max_length=4, unique=True, null=True, blank=True, editable=False)
    public_health_cert = models.FileField(
        upload_to='engineer_certificates/', null=True, blank=True
    )
    public_health_cert_issue_date = models.DateField(null=True, blank=True)
    public_health_cert_expiry_date = models.DateField(null=True, blank=True)
    termite_cert = models.FileField(
        upload_to='engineer_certificates/', null=True, blank=True
    )
    termite_cert_issue_date = models.DateField(null=True, blank=True)
    termite_cert_expiry_date = models.DateField(null=True, blank=True)

    @property
    def has_public_health_cert(self):
        return bool(self.public_health_cert)

    @property
    def has_termite_cert(self):
        return bool(self.termite_cert)

    @staticmethod
    def _random_card_number():
        return f"{random.randint(0, 9999):04d}"

    def _generate_unique_card_number(self):
        for _ in range(12000):
            candidate = self._random_card_number()
            exists = Enginer.objects.filter(card_number=candidate)
            if self.pk:
                exists = exists.exclude(pk=self.pk)
            if not exists.exists():
                return candidate
        raise RuntimeError('Unable to generate a unique 4-digit card number.')

    def save(self, *args, **kwargs):
        if not self.card_number:
            self.card_number = self._generate_unique_card_number()
        try:
            return super().save(*args, **kwargs)
        except IntegrityError:
            # Retry once in case of a concurrent write collision.
            self.card_number = self._generate_unique_card_number()
            return super().save(*args, **kwargs)

    def __str__(self):
        return self.name
    
class PirmetClearance(models.Model):
    STATUS_CHOICES = [
        ('order_received', 'تم استلام الطلب'),
        ('inspection_payment_pending', 'بانتظار دفع التفتيش'),
        ('review_pending', 'بانتظار مراجعة المفتش'),
        ('needs_completion', 'يحتاج استكمال'),
        ('approved', 'معتمد من المفتش'),
        ('payment_pending', 'بانتظار الدفع'),
        ('issued', 'صادر'),
        ('inspection_pending', 'بانتظار التفتيش'),
        ('inspection_completed', 'اكتمل التفتيش'),
        ('violation_payment_link_pending', 'بانتظار رابط دفع المخالفة'),
        ('violation_payment_pending', 'بانتظار دفع المخالفة'),
        ('head_approved', 'الاعتماد النهائي'),
        ('closed_requirements_pending', 'مغلق - متطلبات معلقة'),
        ('cancelled_admin', 'مغلق'),
        ('disposal_approved', 'موافقة على التخلص'),
        ('disposal_rejected', 'رفض التخلص'),
    ]
    unapprovedReason = models.TextField(null=True, blank=True)
    unapprovedBy = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='unapproved_pirmets')
    approvedBy = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='approved_pirmets')
    approvedRemarks = models.TextField(null=True, blank=True)
    head_approved_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='head_approved_pirmets')
    head_approved_date = models.DateField(null=True, blank=True)
    head_approved_notes = models.TextField(null=True, blank=True)
    company = models.ForeignKey(Company, on_delete=models.CASCADE)
    dateOfCreation = models.DateField(auto_now_add=True)
    dateOfExpiry = models.DateField(null=True, blank=True)
    permit_no = models.CharField(max_length=50, null=True, blank=True, unique=True, editable=False)
    issue_date = models.DateField(null=True, blank=True)
    allowed_activities = models.TextField(null=True, blank=True)
    restricted_activities = models.TextField(null=True, blank=True)
    allowed_other = models.CharField(max_length=255, null=True, blank=True)
    restricted_other = models.CharField(max_length=255, null=True, blank=True)
    company_rep = models.CharField(max_length=150, null=True, blank=True)
    department_stamp = models.CharField(max_length=150, null=True, blank=True)
    permit_type = models.CharField(
        max_length=30,
        default='pest_control',
        choices=[
            ('pest_control', 'Pest Control Permit'),
            ('pesticide_transport', 'Pesticide Transport Permit'),
            ('waste_disposal', 'Waste Disposal Permit'),
            ('engineer_addition', 'Engineer Addition Request'),
        ],
    )
    engineer_to_add = models.ForeignKey(
        'Enginer',
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='addition_requests',
    )
    payment_date = models.DateField(null=True, blank=True)
    payment_link = models.CharField(max_length=500, null=True, blank=True)
    PaymentNumber = models.CharField(max_length=100, null=True, blank=True)
    payment_email = models.EmailField(null=True, blank=True)
    payment_receipt = models.FileField(
        upload_to=ActivityPermitUploadPath('pirmet_documents/payment_receipts', PERMIT_RECEIPT_LABEL),
        storage=ActivityPermitStorage(),
        max_length=255, null=True, blank=True
    )
    inspection_payment_date = models.DateField('تاريخ دفع التفتيش', null=True, blank=True)
    inspection_payment_link = models.CharField(max_length=500, null=True, blank=True)
    inspection_payment_reference = models.CharField(max_length=100, null=True, blank=True)
    inspection_payment_email = models.EmailField(null=True, blank=True)
    inspection_payment_receipt = models.FileField(
        upload_to=ActivityPermitUploadPath('pirmet_documents/inspection_receipts', INSPECTION_RECEIPT_LABEL),
        storage=ActivityPermitStorage(),
        max_length=255, null=True, blank=True
    )
    violation_reference_expiry = models.DateField(null=True, blank=True)
    violation_payment_order_number = models.CharField(max_length=100, null=True, blank=True)
    violation_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    violation_payment_receipt = models.FileField(
        upload_to=ActivityPermitUploadPath('pirmet_documents/violation_receipts'),
        max_length=255, null=True, blank=True
    )
    inspection_requires_insurance = models.BooleanField(default=False)
    insurance_payment_order_number = models.CharField(max_length=100, null=True, blank=True)
    insurance_payment_receipt = models.FileField(
        upload_to=ActivityPermitUploadPath('pirmet_documents/insurance_receipts'),
        max_length=255, null=True, blank=True
    )
    request_email = models.EmailField(null=True, blank=True)
    request_documents_bundle = models.FileField(
        upload_to=ActivityPermitUploadPath('pirmet_documents/bundles'),
        max_length=255, null=True, blank=True
    )
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='order_received')
    
    def _generate_permit_no(self):
        return str(self.pk)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        desired_no = self._generate_permit_no()
        if self.permit_no != desired_no:
            self.permit_no = desired_no
            super().save(update_fields=['permit_no'])

    def __str__(self):
        return f"{self.company.name} - {self.status}"


class PirmetDocument(models.Model):
    DOC_TYPE_ENGINEER = 'engineer_doc'
    DOC_TYPE_INSPECTION = 'inspection_photo'
    DOC_TYPE_CHOICES = [
        (DOC_TYPE_ENGINEER, 'مستند مهندس'),
        (DOC_TYPE_INSPECTION, 'صورة/مستند تفتيش'),
    ]

    pirmet = models.ForeignKey(PirmetClearance, on_delete=models.CASCADE, related_name='documents')
    file = models.FileField(upload_to=ActivityPermitUploadPath('pirmet_documents'), max_length=255)
    doc_type = models.CharField(max_length=30, choices=DOC_TYPE_CHOICES, default=DOC_TYPE_ENGINEER)
    notes = models.TextField(blank=True, default='')
    uploadedAt = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.pirmet.company.name} - {self.file.name}"


class PesticideTransportPermit(models.Model):
    pirmet = models.OneToOneField(
        PirmetClearance, on_delete=models.CASCADE, related_name='transport_details'
    )
    contact_number = models.CharField(max_length=30, null=True, blank=True)
    activity_type = models.CharField(max_length=150, null=True, blank=True)
    vehicle_type = models.CharField(max_length=120, null=True, blank=True)
    vehicle_color = models.CharField(max_length=50, null=True, blank=True)
    vehicle_number = models.CharField(max_length=50, null=True, blank=True)
    vehicle_license_expiry = models.DateField(null=True, blank=True)
    issue_authority = models.CharField(max_length=120, null=True, blank=True)

    def __str__(self):
        return f"{self.pirmet.company.name} - Transport Details"


class WasteDisposalPermit(models.Model):
    pirmet = models.OneToOneField(
        PirmetClearance, on_delete=models.CASCADE, related_name='waste_details'
    )
    waste_classification = models.CharField(max_length=120, null=True, blank=True)
    waste_quantity_monthly = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    waste_types = models.TextField(null=True, blank=True)
    material_state = models.CharField(max_length=80, null=True, blank=True)
    project_number = models.CharField(max_length=80, null=True, blank=True)
    project_type = models.CharField(max_length=120, null=True, blank=True)
    contractors = models.CharField(max_length=150, null=True, blank=True)
    employee_number = models.CharField(max_length=50, null=True, blank=True)
    
    def __str__(self):
        return f"{self.pirmet.company.name} - Waste Details"


class WasteDisposalRequest(models.Model):
    STATUS_CHOICES = [
        ('payment_pending', 'بانتظار الدفع'),
        ('inspection_pending', 'بانتظار التفتيش'),
        ('approved', 'معتمد'),
        ('rejected', 'مرفوض'),
        ('completed', 'مكتمل'),
        ('cancelled_admin', 'مغلق'),
    ]

    WASTE_CLASSIFICATION_CHOICES = [
        ('hazardous', 'المخلفات الخطرة'),
        ('non_hazardous', 'المخلفات الغير خطرة'),
    ]

    WASTE_TYPE_CHOICES = [
        ('empty_pesticide_containers', 'عبوات مبيدات فارغة'),
        ('general_waste', 'نفايات عامة'),
        ('sorted_dry_waste', 'نفايات جافة مفرزة'),
        ('green_waste', 'المخلفات الخضراء'),
        ('tires', 'إطارات'),
        ('commercial_industrial_waste', 'المخلفات التجارية والصناعية'),
        ('wood', 'خشب'),
        ('liquid_waste', 'النفايات السائلة'),
        ('construction_demolition_waste', 'مخلفات الهدم والبناء'),
    ]

    MATERIAL_STATE_CHOICES = [
        ('solid', 'صلبة'),
        ('gas', 'غازية'),
    ]

    permit = models.ForeignKey(
        PirmetClearance,
        on_delete=models.CASCADE,
        related_name='waste_disposal_requests',
    )
    waste_classification = models.CharField(
        max_length=20,
        choices=WASTE_CLASSIFICATION_CHOICES,
        default='hazardous',
    )
    waste_type = models.CharField(
        max_length=40,
        choices=WASTE_TYPE_CHOICES,
        default='empty_pesticide_containers',
    )
    material_state = models.CharField(
        max_length=10,
        choices=MATERIAL_STATE_CHOICES,
        default='solid',
    )
    request_date = models.DateField(auto_now_add=True)
    disposal_reference = models.CharField(max_length=100, null=True, blank=True)
    disposal_payment_receipt = models.FileField(
        upload_to='pirmet_documents/waste_disposal_receipts/', null=True, blank=True
    )
    inspection_notes = models.TextField(null=True, blank=True)
    inspected_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='waste_disposal_inspections',
    )
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='payment_pending')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # ── Timeline tracking (who did what, and when) ──
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='waste_disposal_requests_created',
    )
    reference_recorded_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='waste_disposal_references_recorded',
    )
    reference_recorded_at = models.DateTimeField(null=True, blank=True)
    payment_confirmed_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='waste_disposal_payments_confirmed',
    )
    payment_confirmed_at = models.DateTimeField(null=True, blank=True)
    received_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='waste_disposal_requests_received',
    )
    received_at = models.DateTimeField(null=True, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='waste_disposal_requests_cancelled',
    )
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancellation_reason = models.TextField(null=True, blank=True)

    def __str__(self):
        return f"{self.permit.company.name} - Disposal Request #{self.id}"


class WasteDisposalRequestDocument(models.Model):
    disposal_request = models.ForeignKey(
        WasteDisposalRequest,
        on_delete=models.CASCADE,
        related_name='documents',
    )
    file = models.FileField(upload_to='pirmet_documents/waste_disposal_request_documents/')
    uploaded_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.disposal_request.permit.company.name} - Waste Request Doc #{self.id}"


class WasteDisposalInspectionPhoto(models.Model):
    disposal_request = models.ForeignKey(
        WasteDisposalRequest,
        on_delete=models.CASCADE,
        related_name='inspection_photos',
    )
    file = models.FileField(upload_to='pirmet_documents/waste_disposal_inspection_photos/')
    uploaded_at = models.DateTimeField(auto_now_add=True)
    uploaded_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='waste_inspection_photos_uploaded',
    )

    def __str__(self):
        return f"{self.disposal_request.permit.company.name} - Inspection Photo #{self.id}"


class InspectorReview(models.Model):
    pirmet = models.OneToOneField(PirmetClearance, on_delete=models.CASCADE)
    inspector = models.ForeignKey(Enginer, on_delete=models.SET_NULL, null=True)
    inspector_user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='inspector_reviews',
    )
    reviewDate = models.DateTimeField(auto_now_add=True)
    isApproved = models.BooleanField(default=False)
    comments = models.TextField(blank=True)
    
    def __str__(self):
        return (
            f"{self.pirmet.company.name} - "
            f"{'Approved' if self.isApproved else 'Pending'}"
        )


class EnginerStatusLog(models.Model):
    ACTION_CHOICES = [
        ('created', 'Created'),
        ('public_health_cert_uploaded', 'Public Health Certificate Uploaded'),
        ('termite_cert_uploaded', 'Termite Certificate Uploaded'),
        ('leave_recorded', 'Leave Recorded'),
        ('leave_closed', 'Leave Closed'),
        ('removed_from_company', 'Removed From Company'),
    ]

    enginer = models.ForeignKey(
        Enginer, on_delete=models.CASCADE, related_name='status_logs'
    )
    action = models.CharField(max_length=40, choices=ACTION_CHOICES)
    notes = models.TextField(blank=True)
    changed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    archived_file = models.FileField(
        upload_to='engineer_certificates/archive/', null=True, blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.enginer.name} - {self.action}"


class EngineerLeave(models.Model):
    """Records an engineer's leave period with optional substitute assignment."""

    engineer = models.ForeignKey(
        Enginer, on_delete=models.CASCADE, related_name='leaves'
    )
    substitute = models.ForeignKey(
        Enginer,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='substitute_for',
    )
    start_date = models.DateField()
    expected_return_date = models.DateField(null=True, blank=True)
    actual_return_date = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='engineer_leaves_created'
    )
    closed_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='engineer_leaves_closed'
    )
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def is_active(self):
        return self.actual_return_date is None

    def __str__(self):
        return f"{self.engineer.name} - إجازة من {self.start_date}"


class PublicHealthExamRequest(models.Model):
    STATUS_CHOICES = [
        ('submitted', 'بانتظار الاعتماد'),
        ('inspector_approved', 'تم الاعتماد'),
        ('payment_pending', 'بانتظار الدفع'),
        ('scheduled', 'تم حجز الموعد'),
        ('rejected', 'مرفوض'),
        # Legacy statuses kept for old records.
        ('payment_received', 'بانتظار الدفع'),
        ('completed', 'مكتمل'),
    ]

    enginer = models.ForeignKey(
        Enginer,
        on_delete=models.CASCADE,
        related_name='public_health_exam_requests',
    )
    company = models.ForeignKey(
        Company,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='public_health_exam_requests',
    )
    serial_number = models.CharField(max_length=100, null=True, blank=True)
    attempt_number = models.PositiveIntegerField()
    exam_fee = models.DecimalField(max_digits=10, decimal_places=2, default=200)
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='submitted')

    request_submission_date = models.DateField(null=True, blank=True)
    exam_number = models.CharField(max_length=100, null=True, blank=True)
    unified_number = models.CharField(max_length=100, null=True, blank=True)
    identity_number = models.CharField(max_length=100, null=True, blank=True)
    exam_language = models.CharField(max_length=50, null=True, blank=True)
    exam_type = models.CharField(max_length=120, null=True, blank=True)
    qualified_technician_name = models.CharField(max_length=200, null=True, blank=True)
    phone_number = models.CharField(max_length=30, null=True, blank=True)
    company_trade_name = models.CharField(max_length=200, null=True, blank=True)
    trade_license_number = models.CharField(max_length=100, null=True, blank=True)

    request_notes = models.TextField(blank=True)
    request_document = models.FileField(
        upload_to='public_health_exam_requests/documents/',
        null=True,
        blank=True,
    )

    reviewed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='public_health_exam_reviews',
    )
    review_notes = models.TextField(blank=True)
    recommendation = models.TextField(blank=True)
    exam_result = models.CharField(max_length=120, null=True, blank=True)

    payment_link = models.CharField(max_length=500, null=True, blank=True)
    payment_reference = models.CharField(max_length=120, null=True, blank=True)
    payment_receipt_number = models.CharField(max_length=120, null=True, blank=True)
    payment_receipt_date = models.DateField(null=True, blank=True)
    payment_receipt = models.FileField(
        upload_to='public_health_exam_requests/receipts/',
        null=True,
        blank=True,
    )
    payment_received_at = models.DateTimeField(null=True, blank=True)

    exam_datetime = models.DateTimeField(null=True, blank=True)
    exam_location = models.CharField(max_length=200, null=True, blank=True)

    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='public_health_exam_requests_created',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    @staticmethod
    def fee_for_attempt(attempt_number):
        if attempt_number <= 1:
            return 200
        if attempt_number == 2:
            return 500
        return 1000

    @classmethod
    def next_attempt_number(cls, enginer, exam_type=None):
        if not enginer:
            return 1
        qs = cls.objects.filter(enginer=enginer)
        if exam_type:
            qs = qs.filter(exam_type=exam_type)
        return qs.count() + 1

    def save(self, *args, **kwargs):
        if not self.attempt_number:
            self.attempt_number = self.next_attempt_number(self.enginer, exam_type=self.exam_type)
        if not self.exam_fee:
            self.exam_fee = self.fee_for_attempt(self.attempt_number)
        if not self.request_submission_date:
            self.request_submission_date = timezone.localdate()
        if self.company:
            if not self.company_trade_name:
                self.company_trade_name = self.company.name
            if not self.trade_license_number:
                self.trade_license_number = self.company.number
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.enginer.name} - Exam Request #{self.id} (Attempt {self.attempt_number})"


class PublicHealthExamRequestDocument(models.Model):
    exam_request = models.ForeignKey(
        PublicHealthExamRequest,
        on_delete=models.CASCADE,
        related_name='documents',
    )
    file = models.FileField(upload_to='public_health_exam_requests/documents/')
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['uploaded_at']


class EngineerCertificateRequest(models.Model):
    CERTIFICATE_TYPE_CHOICES = [
        ('public_health', 'شهادة اختبار عام'),
        ('termite', 'شهادة النمل الأبيض'),
    ]
    STATUS_CHOICES = [
        ('submitted', 'تم تقديم طلب الشهادة'),
        ('payment_pending', 'بانتظار سداد رسوم الشهادة'),
        ('payment_received', 'تم استلام الإيصال والهوية الإماراتية'),
        ('issued', 'تم إصدار الشهادة'),
        ('rejected', 'مرفوض'),
    ]

    exam_request = models.OneToOneField(
        PublicHealthExamRequest,
        on_delete=models.CASCADE,
        related_name='certificate_request',
        null=True,
        blank=True,
    )
    enginer = models.ForeignKey(
        Enginer,
        on_delete=models.CASCADE,
        related_name='certificate_requests',
    )
    certificate_type = models.CharField(max_length=30, choices=CERTIFICATE_TYPE_CHOICES)
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='submitted')

    payment_link = models.CharField(max_length=500, null=True, blank=True)
    payment_order_number = models.CharField(max_length=120, null=True, blank=True)
    payment_receipt = models.FileField(
        upload_to='engineer_certificate_requests/receipts/',
        null=True,
        blank=True,
    )
    emirates_id_document = models.FileField(
        upload_to='engineer_certificate_requests/emirates_id/',
        null=True,
        blank=True,
    )
    payment_received_at = models.DateTimeField(null=True, blank=True)

    issued_certificate = models.FileField(
        upload_to='engineer_certificate_requests/issued_certificates/',
        null=True,
        blank=True,
    )
    certificate_issue_date = models.DateField(null=True, blank=True)
    issued_at = models.DateTimeField(null=True, blank=True)
    issued_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='issued_engineer_certificates',
    )
    rejection_reason = models.TextField(blank=True)
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='engineer_certificate_requests_created',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.enginer.name} - Certificate Request #{self.id}"


class CompanyChangeLog(models.Model):
    ACTION_CHOICES = [
        ('created', 'Created'),
        ('updated', 'Updated'),
        ('engineer_changed', 'Engineer Changed'),
        ('extension_requested', 'Extension Requested'),
        ('extension_closed', 'Extension Closed'),
        ('requirements_followup_needed', 'Requirements Follow-up Needed'),
        ('requirements_insurance_created', 'Requirements Insurance Created'),
        ('requirements_insurance_paid', 'Requirements Insurance Paid'),
        ('requirements_insurance_refunded', 'Requirements Insurance Refunded'),
        ('requirements_met', 'Requirements Met'),
        ('waste_permit_created', 'Waste Permit Created'),
        ('waste_permit_payment_reference', 'Waste Permit Payment Reference'),
        ('waste_permit_paid', 'Waste Permit Paid'),
        ('waste_permit_issued', 'Waste Permit Issued'),
        ('waste_permit_edited', 'Waste Permit Edited'),
        ('trade_license_exp_updated', 'Trade License Expiry Updated'),
        ('waste_request_created', 'Waste Request Created'),
        ('waste_request_payment_reference', 'Waste Request Payment Reference'),
        ('waste_request_paid', 'Waste Request Paid'),
        ('waste_request_inspected', 'Waste Request Inspected'),
        ('location_saved', 'Location Saved'),
    ]

    company = models.ForeignKey(
        Company, on_delete=models.CASCADE, related_name='change_logs'
    )
    action = models.CharField(max_length=60, choices=ACTION_CHOICES)
    notes = models.TextField(blank=True)
    changed_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True
    )
    attachment = models.FileField(
        upload_to='company_extension_requests/', null=True, blank=True
    )
    extension_start_date = models.DateField(null=True, blank=True)
    extension_end_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.company.name} - {self.action}"


class PirmetChangeLog(models.Model):
    CHANGE_CHOICES = [
        ('created', 'Created'),
        ('status_change', 'Status Changed'),
        ('payment_update', 'Payment Updated'),
        ('document_upload', 'Documents Uploaded'),
        ('details_update', 'Details Updated'),
    ]

    pirmet = models.ForeignKey(
        PirmetClearance, on_delete=models.CASCADE, related_name='changes'
    )
    change_type = models.CharField(max_length=30, choices=CHANGE_CHOICES)
    old_status = models.CharField(max_length=40, null=True, blank=True)
    new_status = models.CharField(max_length=40, null=True, blank=True)
    notes = models.TextField(blank=True)
    changed_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.pirmet.company.name} - {self.change_type}"


class RequirementInsuranceRequest(models.Model):
    STATUS_CHOICES = [
        ('created', 'تم إنشاء الطلب'),
        ('payment_order_recorded', 'تم إدخال أمر دفع التأمين'),
        ('active', 'تم دفع التأمين'),
        ('refunded', 'تم استرداد التأمين'),
        ('cancelled', 'مغلق'),
    ]
    DURATION_CHOICES = [
        (1, 'شهر واحد'),
        (3, '3 أشهر'),
        (6, '6 أشهر'),
    ]

    company = models.ForeignKey(
        Company,
        on_delete=models.CASCADE,
        related_name='requirement_insurance_requests',
    )
    related_permit = models.ForeignKey(
        PirmetClearance,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='requirement_insurance_requests',
    )
    duration_months = models.PositiveSmallIntegerField(choices=DURATION_CHOICES)
    requirements_notes = models.TextField(blank=True)
    payment_order_number = models.CharField(max_length=100, null=True, blank=True)
    payment_receipt = models.FileField(
        upload_to='requirement_insurance/payment_receipts/',
        null=True,
        blank=True,
    )
    payment_received_at = models.DateTimeField(null=True, blank=True)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    refund_reference_number = models.CharField(max_length=100, null=True, blank=True)
    refund_receipt = models.FileField(
        upload_to='requirement_insurance/refund_receipts/',
        null=True,
        blank=True,
    )
    refunded_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='created')
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='requirement_insurance_requests_created',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f"{self.company.name} - Requirement Insurance #{self.id}"


# ---------------------------------------------------------------------------
# Field Work Orders
# ---------------------------------------------------------------------------

class FieldWorkOrder(models.Model):
    STATUS_CHOICES = [
        ('new',                  'جديد'),
        ('supervisor_assigned',  'تم تعيين مراقب'),
        ('order_received',       'تم استلام الطلب'),
        ('private_company',   'شركة خاصة'),
        ('cust_declined',     'العميل رفض الخدمة'),
        ('wrong_phone',       'رقم الهاتف خاطئ'),
        ('phone_off',         'الهاتف مغلق'),
        ('no_answer',         'لا يوجد رد'),
        ('completed',         'تم إنجاز الخدمة'),
        ('postponed_client',  'تأجيل من العميل'),
        ('gov_dept',          'جهة حكومية — يلزم إرسال موافقة'),
        ('other_municipal',          'تابعة لبلدية أخرى'),
        ('closed_private_building',  'مغلق — شركة نظافة خاصة (داخل بناية)'),
        ('closed_no_answer',         'مغلق — لم يرد العميل على الهاتف'),
        ('closed_other_municipal',   'مغلق — تابع لبلدية أخرى'),
        ('closed_observation',       'مغلق — ملاحظة'),
        ('closed_low_infestation',   'مغلق — تفشٍ خفيف'),
        ('closed_moderate_infestation', 'مغلق — تفشٍ متوسط'),
        ('closed_high_infestation',  'مغلق — تفشٍ شديد'),
        ('closed_out_of_service',    'مغلق — خارج نطاق الخدمة'),
        ('closed_customer_refused',  'مغلق — العميل رفض الخدمة'),
        ('closed_mobile_off',        'مغلق — هاتف العميل مغلق'),
        ('closed_not_attending',     'مغلق — العميل لا يرد على المكالمات'),
        ('closed_not_available',     'مغلق — العميل غير متاح'),
        ('closed_scheduled_client',  'مغلق — تم الجدولة من قِبل العميل'),
    ]

    SOURCE_CHOICES = [
        ('manual',    'يدوي'),
        ('excel',     'مستورد من Excel'),
        ('recurring', 'طلب دوري متكرر'),
    ]

    # ── Original generic fields ───────────────────────────────────────────
    site_name      = models.CharField(max_length=200, blank=True, verbose_name='اسم الموقع')
    work_type      = models.CharField(max_length=200, blank=True, verbose_name='نوع العمل')
    location       = models.CharField(max_length=300, blank=True, verbose_name='العنوان')
    description    = models.TextField(blank=True, verbose_name='وصف العمل')
    work_date      = models.DateField(null=True, blank=True, verbose_name='تاريخ التنفيذ')
    workers_count  = models.PositiveIntegerField(null=True, blank=True, verbose_name='عدد العمال')
    equipment_used = models.TextField(blank=True, verbose_name='المعدات المستخدمة')
    work_completed   = models.BooleanField(null=True, blank=True, verbose_name='اكتملت العملية')
    notes            = models.TextField(blank=True, verbose_name='ملاحظات')
    # ── Assignment ────────────────────────────────────────────────────────
    assigned_supervisor = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='field_work_assigned', verbose_name='المراقب المعيّن',
    )
    assigned_at = models.DateTimeField(null=True, blank=True, verbose_name='تاريخ التعيين')
    received_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='field_work_received', verbose_name='المراقب المستلِم',
    )
    received_at = models.DateTimeField(null=True, blank=True, verbose_name='تاريخ الاستلام')
    # ── GPS location ──────────────────────────────────────────────────────
    gps_lat          = models.FloatField(null=True, blank=True, verbose_name='خط العرض')
    gps_lng          = models.FloatField(null=True, blank=True, verbose_name='خط الطول')
    location_saved_at = models.DateTimeField(null=True, blank=True, verbose_name='وقت حفظ الموقع')
    location_saved_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='field_work_locations_saved', verbose_name='حفظ الموقع',
    )
    # ── Supervisor report fields ──────────────────────────────────────────
    building_type    = models.CharField(max_length=100, blank=True, verbose_name='نوع المبنى')
    vehicles_count   = models.PositiveIntegerField(null=True, blank=True, verbose_name='عدد السيارات')
    postponed_until  = models.DateField(null=True, blank=True, verbose_name='تاريخ التأجيل')
    pesticides_used  = models.TextField(blank=True, verbose_name='المبيدات المستخدمة')
    supervisor_notes = models.TextField(blank=True, verbose_name='ملاحظات المراقب')
    no_answer_screenshot = models.ImageField(
        upload_to='field_work/no_answer/', null=True, blank=True,
        verbose_name='صورة عدم الرد',
    )
    report_submitted_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='field_work_reports', verbose_name='أدخل التقرير',
    )
    report_submitted_at = models.DateTimeField(null=True, blank=True, verbose_name='تاريخ التقرير')
    time_in             = models.DateTimeField(null=True, blank=True, verbose_name='وقت الوصول')
    status         = models.CharField(
        max_length=30, choices=STATUS_CHOICES, default='new', db_index=True, verbose_name='الحالة',
    )
    source = models.CharField(
        max_length=10, choices=SOURCE_CHOICES, default='manual', db_index=True, verbose_name='المصدر',
    )
    COMPLAINT_SOURCE_CHOICES = [
        ('electronic',      'طلبات إلكترونية'),
        ('correspondence',  'تراسل'),
        ('office',          'طلبات مكتب'),
        ('hotline',         'خط ساخن'),
    ]
    complaint_source = models.CharField(
        max_length=20, choices=COMPLAINT_SOURCE_CHOICES, blank=True, default='',
        verbose_name='مصدر الشكوى',
    )
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='field_work_orders_created', verbose_name='أنشئ بواسطة',
    )
    recurring_template = models.ForeignKey(
        'FieldWorkRecurringOrder', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='generated_orders', verbose_name='الطلب الدوري المصدر',
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True, verbose_name='تاريخ الإنشاء')
    updated_at = models.DateTimeField(auto_now=True)

    # ── Excel import fields ───────────────────────────────────────────────
    order_number        = models.CharField(max_length=30, blank=True, db_index=True, verbose_name='رقم الطلب')
    request_date        = models.DateField(null=True, blank=True, verbose_name='تاريخ الطلب')
    close_date          = models.DateField(null=True, blank=True, verbose_name='تاريخ الإغلاق')
    customer_name       = models.CharField(max_length=200, blank=True, verbose_name='اسم المتعامل')
    mobile              = models.CharField(max_length=30, blank=True, verbose_name='الموبايل')
    street_number       = models.CharField(max_length=50, blank=True, verbose_name='رقم الشارع')
    house_number        = models.CharField(max_length=50, blank=True, verbose_name='رقم المنزل')
    area                = models.CharField(max_length=200, blank=True, verbose_name='المنطقة')
    pest_types          = models.CharField(max_length=300, blank=True, verbose_name='نوع الحشرات')
    supervisor_name     = models.CharField(max_length=200, blank=True, verbose_name='المشرف المعالج')
    worker_name         = models.CharField(max_length=200, blank=True, verbose_name='العامل')
    excel_status        = models.CharField(max_length=100, blank=True, verbose_name='حالة الطلب (Excel)')
    excel_status_note   = models.CharField(max_length=100, blank=True, verbose_name='ملاحظة الحالة (Excel)')
    month_sheet         = models.CharField(max_length=20, blank=True, verbose_name='الشهر')

    spray_location       = models.CharField(max_length=300, blank=True, verbose_name='مكان الرش')
    spray_entries        = models.JSONField(default=list, blank=True, verbose_name='سجلات الرش')
    report_findings      = models.JSONField(default=list, blank=True, verbose_name='الملاحظات الميدانية')
    pests_found          = models.JSONField(default=list, blank=True, verbose_name='الحشرات الموجودة')
    client_signature     = models.TextField(blank=True, verbose_name='توقيع العميل')
    supervisor_signature = models.TextField(blank=True, verbose_name='توقيع المراقب')

    # Pest treatment checkboxes
    treated_ant       = models.BooleanField(default=False, verbose_name='نمل')
    treated_cockroach = models.BooleanField(default=False, verbose_name='صراصير')
    treated_mosquito  = models.BooleanField(default=False, verbose_name='بعوض')
    treated_fly       = models.BooleanField(default=False, verbose_name='ذباب')
    treated_rat       = models.BooleanField(default=False, verbose_name='فئران')
    treated_snake     = models.BooleanField(default=False, verbose_name='ثعبان')
    treated_scorpion  = models.BooleanField(default=False, verbose_name='عقارب')
    treated_wasps     = models.BooleanField(default=False, verbose_name='دبابير')
    treated_bees      = models.BooleanField(default=False, verbose_name='نحل')
    treated_other     = models.BooleanField(default=False, verbose_name='أخرى')

    # Chemical materials used
    used_boom          = models.BooleanField(default=False, verbose_name='BOOM')
    used_kothreni      = models.BooleanField(default=False, verbose_name='K OTHRENI')
    used_diesel        = models.BooleanField(default=False, verbose_name='DIESEL')
    used_petrol        = models.BooleanField(default=False, verbose_name='PETROL')
    used_cyphorce      = models.BooleanField(default=False, verbose_name='CYPHORCE')
    used_rat_poison    = models.BooleanField(default=False, verbose_name='RAT POISON')
    used_eco_larvacide = models.BooleanField(default=False, verbose_name='ECO LARVACIDE')
    used_snake_deter   = models.BooleanField(default=False, verbose_name='SNAKE DETER')
    used_hymenopthor   = models.BooleanField(default=False, verbose_name='HYMENOPTHOR GR')
    used_permothor     = models.BooleanField(default=False, verbose_name='PERMOTHOR DUST')
    used_rat_glue      = models.BooleanField(default=False, verbose_name='RAT GLUE')
    used_rapetr_gel    = models.BooleanField(default=False, verbose_name='RAPETR GEL')
    used_graibait      = models.BooleanField(default=False, verbose_name='GRAIBAIT')
    used_difron        = models.BooleanField(default=False, verbose_name='DIFRON 25 SC')
    used_fly_attractant = models.BooleanField(default=False, verbose_name='FLY ATTRACTANT')

    def __str__(self):
        if self.order_number:
            return f"#{self.order_number} — {self.customer_name or self.area or ''}"
        return f"#{self.id} — {self.work_type} — {self.site_name or 'بدون موقع'}"

    STATUS_LABELS_EN = {
        'new':                        'New',
        'supervisor_assigned':         'Supervisor Assigned',
        'order_received':              'Order Received',
        'private_company':            'Private Company',
        'cust_declined':              'Customer Declined',
        'wrong_phone':                'Wrong Phone',
        'phone_off':                  'Phone Off',
        'no_answer':                  'No Answer',
        'completed':                  'Completed',
        'postponed_client':           'Postponed by Client',
        'gov_dept':                   'Government Dept.',
        'other_municipal':            'Other Municipality',
        'closed_private_building':    'Closed — Private Building',
        'closed_no_answer':           'Closed — No Answer',
        'closed_other_municipal':     'Closed — Other Municipality',
        'closed_observation':         'Closed — Observation',
        'closed_low_infestation':     'Closed — Low Infestation',
        'closed_moderate_infestation':'Closed — Moderate Infestation',
        'closed_high_infestation':    'Closed — High Infestation',
        'closed_out_of_service':      'Closed — Out of Service',
        'closed_customer_refused':    'Closed — Customer Refused',
        'closed_mobile_off':          'Closed — Mobile Off',
        'closed_not_attending':       'Closed — Not Attending',
        'closed_not_available':       'Closed — Not Available',
        'closed_scheduled_client':    'Closed — Scheduled by Client',
    }

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'أمر عمل ميداني'
        verbose_name_plural = 'أوامر العمل الميداني'
        indexes = [
            models.Index(fields=['status', 'created_at'], name='fw_status_created_idx'),
            models.Index(fields=['request_date'], name='fw_request_date_idx'),
            models.Index(fields=['assigned_supervisor', 'status'], name='fw_sup_status_idx'),
        ]

    @property
    def status_en(self):
        return self.STATUS_LABELS_EN.get(self.status, self.status)

    def photos_by_phase(self, phase):
        return self.photos.filter(phase=phase)


class FieldWorkPhoto(models.Model):
    PHASE_CHOICES = [
        ('work',   'صور العمل'),
        ('before', 'قبل العمل'),
        ('during', 'أثناء العمل'),
        ('after',  'بعد العمل'),
    ]

    work_order = models.ForeignKey(
        FieldWorkOrder, on_delete=models.CASCADE, related_name='photos',
        verbose_name='أمر العمل',
    )
    phase = models.CharField(max_length=10, choices=PHASE_CHOICES, verbose_name='المرحلة')
    file = models.ImageField(upload_to='field_work/photos/', verbose_name='الصورة')
    caption = models.CharField(max_length=200, blank=True, verbose_name='وصف الصورة')
    uploaded_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='field_work_photos', verbose_name='رُفعت بواسطة',
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['phase', 'uploaded_at']
        verbose_name = 'صورة عمل ميداني'
        verbose_name_plural = 'صور العمل الميداني'

    def __str__(self):
        return f"{self.get_phase_display()} — {self.work_order}"


class FieldWorkOrderLog(models.Model):
    ACTION_CHOICES = [
        ('created',          'إنشاء الأمر'),
        ('assigned',         'تعيين مراقب'),
        ('reassigned',       'إعادة تعيين مراقب'),
        ('unassigned',       'إلغاء تعيين مراقب'),
        ('received',         'استلام الأمر'),
        ('status_changed',   'تغيير الحالة'),
        ('postponed',        'تأجيل الموعد'),
        ('closed',           'إغلاق الأمر'),
        ('completed',        'إتمام الخدمة'),
    ]
    _ACTION_EN = {
        'created':        'Order Created',
        'assigned':       'Supervisor Assigned',
        'reassigned':     'Supervisor Reassigned',
        'unassigned':     'Supervisor Unassigned',
        'received':       'Order Received',
        'status_changed': 'Status Changed',
        'postponed':      'Appointment Postponed',
        'closed':         'Order Closed',
        'completed':      'Service Completed',
    }

    @property
    def action_en(self):
        return self._ACTION_EN.get(self.action, self.action)

    order      = models.ForeignKey(FieldWorkOrder, on_delete=models.CASCADE, related_name='logs', verbose_name='الأمر')
    action     = models.CharField(max_length=20, choices=ACTION_CHOICES, verbose_name='الإجراء')
    actor      = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='fw_logs', verbose_name='بواسطة')
    timestamp  = models.DateTimeField(auto_now_add=True, db_index=True, verbose_name='التوقيت')
    from_value = models.CharField(max_length=200, blank=True, verbose_name='من')
    to_value   = models.CharField(max_length=200, blank=True, verbose_name='إلى')
    note       = models.CharField(max_length=300, blank=True, verbose_name='ملاحظة')

    class Meta:
        ordering = ['-timestamp']
        verbose_name = 'سجل تغيير'
        verbose_name_plural = 'سجل تغييرات الأوامر'

    def __str__(self):
        return f"{self.get_action_display()} — {self.order_id}"


class FieldWorkRecurringOrder(models.Model):
    WEEKDAY_CHOICES = [
        (0, 'يوم اثنين'),
        (1, 'يوم ثلاثاء'),
        (2, 'يوم أربعاء'),
        (3, ' يوم خميس'),
        (4, ' يوم جمعة'),
        (5, ' يوم سبت '),
        (6, 'يوم أحد'),
    ]

    site_name        = models.CharField(max_length=200, blank=True, verbose_name='اسم الموقع')
    customer_name    = models.CharField(max_length=200, blank=True, verbose_name='اسم المتعامل')
    mobile           = models.CharField(max_length=30, blank=True, verbose_name='الموبايل')
    location         = models.CharField(max_length=300, blank=True, verbose_name='العنوان')
    area             = models.CharField(max_length=200, blank=True, verbose_name='المنطقة')
    street_number    = models.CharField(max_length=50, blank=True, verbose_name='رقم الشارع')
    house_number     = models.CharField(max_length=50, blank=True, verbose_name='رقم المنزل')
    pest_types       = models.CharField(max_length=300, blank=True, verbose_name='نوع الحشرات')
    complaint_source = models.CharField(
        max_length=20, choices=FieldWorkOrder.COMPLAINT_SOURCE_CHOICES, blank=True, default='',
        verbose_name='مصدر الشكوى',
    )
    notes = models.TextField(blank=True, verbose_name='ملاحظات')

    weekday   = models.PositiveSmallIntegerField(choices=WEEKDAY_CHOICES, verbose_name='يوم التكرار')
    is_active = models.BooleanField(default=True, verbose_name='مفعّل')

    last_generated_on = models.DateField(null=True, blank=True, verbose_name='آخر إنشاء تلقائي')

    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='field_work_recurring_orders_created', verbose_name='أنشئ بواسطة',
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاريخ الإنشاء')

    class Meta:
        ordering = ['weekday', '-created_at']
        verbose_name = 'طلب دوري متكرر'
        verbose_name_plural = 'الطلبات الدورية المتكررة'

    def __str__(self):
        return f"{self.customer_name or self.site_name or '—'} — {self.get_weekday_display()}"

    def generate_order(self, on_date=None):
        """Create this template's field-work order for `on_date` (default: today) and mark it generated."""
        from django.utils import timezone
        on_date = on_date or timezone.localdate()
        order = FieldWorkOrder.objects.create(
            site_name=self.site_name,
            customer_name=self.customer_name,
            mobile=self.mobile,
            area=self.area,
            street_number=self.street_number,
            house_number=self.house_number,
            location=self.location,
            pest_types=self.pest_types,
            complaint_source=self.complaint_source,
            notes=self.notes,
            request_date=on_date,
            status='new',
            source='recurring',
            created_by=self.created_by,
            recurring_template=self,
        )
        self.last_generated_on = on_date
        self.save(update_fields=['last_generated_on'])
        return order


class FieldWorkSupervisorProfile(models.Model):
    user         = models.OneToOneField(
        User, on_delete=models.CASCADE,
        related_name='fw_supervisor_profile', verbose_name='المستخدم',
    )
    name_ar      = models.CharField(max_length=100, blank=True, verbose_name='الاسم بالعربية')
    name_en      = models.CharField(max_length=100, blank=True, verbose_name='الاسم بالإنجليزية')
    admin_number = models.CharField(max_length=50,  blank=True, verbose_name='الرقم الإداري')

    class Meta:
        verbose_name = 'ملف مراقب عمل ميداني'
        verbose_name_plural = 'ملفات مراقبي العمل الميداني'

    def __str__(self):
        return self.name_ar or self.user.get_full_name() or self.user.username


class FieldWorkSupervisorArea(models.Model):
    supervisor = models.ForeignKey(
        User, on_delete=models.CASCADE,
        related_name='fw_supervisor_areas', verbose_name='المراقب',
        limit_choices_to={'groups__name__in': ['fw_supervisor', 'Field Work Supervisor']},
    )
    area = models.CharField(max_length=200, verbose_name='المنطقة')
    assigned_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='fw_area_assignments_made', verbose_name='عُيِّن بواسطة',
    )
    assigned_at = models.DateTimeField(auto_now_add=True, verbose_name='تاريخ التعيين')

    class Meta:
        unique_together = [('supervisor', 'area')]
        ordering = ['supervisor__first_name', 'area']
        verbose_name = 'منطقة مراقب عمل ميداني'
        verbose_name_plural = 'مناطق مراقبي العمل الميداني'

    def __str__(self):
        return f"{self.supervisor.get_full_name() or self.supervisor.username} — {self.area}"


# ══════════════════════════════════════════
#  User Profile
# ══════════════════════════════════════════

class UserProfile(models.Model):
    user = models.OneToOneField(
        User, on_delete=models.CASCADE,
        related_name='profile', verbose_name='المستخدم',
    )
    admin_number = models.CharField(
        max_length=150, blank=True, verbose_name='الرقم الإداري',
    )

    class Meta:
        verbose_name = 'ملف المستخدم'
        verbose_name_plural = 'ملفات المستخدمين'

    def __str__(self):
        return f"{self.user.get_full_name() or self.user.username} ({self.admin_number})"


# ══════════════════════════════════════════
#  Container Transfer Requests
# ══════════════════════════════════════════

class ContainerTransferRequest(models.Model):
    STATUS_CHOICES = [
        ('new',               'جديد'),
        ('assigned',          'بانتظار المفتش'),
        ('location_saved',    'تم حفظ الموقع'),
        ('biaa_contacted',    'تم التواصل مع بيئة'),
        ('biaa_transferred',  'تم نقل الحاوية'),
        ('report_submitted',  'تم تقديم التقرير'),
        ('closed',            'مغلق'),
        ('rejected',          'مرفوض'),
    ]

    complaint_number = models.CharField(max_length=100, verbose_name='رقم الشكوى')
    pdf_file = models.FileField(
        upload_to='container_requests/pdfs/',
        null=True, blank=True,
        verbose_name='ملف PDF',
    )
    complainant_name   = models.CharField(max_length=200, blank=True, verbose_name='اسم المتعامل')
    complainant_mobile = models.CharField(max_length=30,  blank=True, verbose_name='رقم الموبايل')
    area               = models.CharField(max_length=200, blank=True, verbose_name='المنطقة')
    house_number       = models.CharField(max_length=50,  blank=True, verbose_name='رقم المنزل')
    notes              = models.TextField(blank=True, verbose_name='تفاصيل الطلب')
    status = models.CharField(
        max_length=30, choices=STATUS_CHOICES, default='new',
        verbose_name='الحالة',
    )
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='container_requests_created',
        verbose_name='أضيف بواسطة',
    )
    created_at  = models.DateTimeField(auto_now_add=True)
    updated_at  = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name        = 'طلب نقل حاوية'
        verbose_name_plural = 'طلبات نقل الحاويات'

    def __str__(self):
        return f"حاوية #{self.complaint_number}"


class ContainerTransferInspection(models.Model):
    request = models.OneToOneField(
        ContainerTransferRequest, on_delete=models.CASCADE,
        related_name='inspection', verbose_name='الطلب',
    )
    inspector = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True,
        related_name='container_inspections', verbose_name='المفتش',
    )
    assigned_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='container_inspections_assigned', verbose_name='أسند بواسطة',
    )
    assigned_at = models.DateTimeField(auto_now_add=True)

    # Location (saved by inspector before work)
    latitude        = models.FloatField(null=True, blank=True, verbose_name='خط العرض')
    longitude       = models.FloatField(null=True, blank=True, verbose_name='خط الطول')
    location_notes  = models.TextField(blank=True, verbose_name='ملاحظات الموقع')
    location_saved_at = models.DateTimeField(null=True, blank=True, verbose_name='وقت حفظ الموقع')

    # Bee'ah contact
    biaa_contacted_at    = models.DateTimeField(null=True, blank=True, verbose_name='وقت التواصل مع بيئة')
    biaa_contact_notes   = models.TextField(blank=True, verbose_name='ملاحظات التواصل مع بيئة')
    biaa_transferred_at  = models.DateTimeField(null=True, blank=True, verbose_name='وقت نقل الحاوية')

    # Final report
    report_notes   = models.TextField(blank=True, verbose_name='ملاحظات التقرير')
    completed_at   = models.DateTimeField(null=True, blank=True, verbose_name='تاريخ الإغلاق')

    # Rejection
    rejection_reason = models.TextField(blank=True, verbose_name='سبب الرفض')
    rejected_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='container_inspections_rejected', verbose_name='رُفض بواسطة',
    )
    rejected_at = models.DateTimeField(null=True, blank=True, verbose_name='تاريخ الرفض')

    class Meta:
        verbose_name        = 'تفتيش طلب حاوية'
        verbose_name_plural = 'تفتيش طلبات الحاويات'

    def __str__(self):
        return f"تفتيش — {self.request}"


class ContainerTransferPhoto(models.Model):
    PHASE_CHOICES = [
        ('before', 'صور قبل النقل'),
        ('after',  'صور بعد النقل'),
    ]
    request = models.ForeignKey(
        ContainerTransferRequest, on_delete=models.CASCADE,
        related_name='photos', verbose_name='الطلب',
    )
    phase       = models.CharField(max_length=10, choices=PHASE_CHOICES, verbose_name='المرحلة')
    file        = models.ImageField(upload_to='container_requests/photos/', verbose_name='الصورة')
    uploaded_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='container_photos', verbose_name='رُفعت بواسطة',
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['uploaded_at']
        verbose_name        = 'صورة حاوية'
        verbose_name_plural = 'صور الحاويات'

    def __str__(self):
        return f"{self.get_phase_display()} — {self.request}"


# ═══════════════════════════════════════════════════════════════════════════════
# Weed Removal
# ═══════════════════════════════════════════════════════════════════════════════

class WeedRemovalRequest(models.Model):
    STATUS_CHOICES = [
        ('new',                 'جديد'),
        ('inspector_assigned',  'بانتظار المفتش'),
        ('inspection_done',     'اكتمل التفتيش'),
        ('supervisor_assigned', 'بانتظار المراقب'),
        ('work_in_progress',    'العمل جارٍ'),
        ('work_paused',         'العمل متوقف مؤقتاً'),
        ('work_done',           'تم إنهاء العمل'),
        ('closed',              'مغلق'),
        ('rejected',            'مرفوض'),
    ]

    complaint_number   = models.CharField(max_length=100, verbose_name='رقم الشكوى')
    pdf_file           = models.FileField(
        upload_to='weed_removal/pdfs/', null=True, blank=True, verbose_name='ملف PDF',
    )
    complainant_name   = models.CharField(max_length=200, blank=True, verbose_name='اسم المتعامل')
    complainant_mobile = models.CharField(max_length=30,  blank=True, verbose_name='رقم الموبايل')
    area               = models.CharField(max_length=200, blank=True, verbose_name='المنطقة')
    house_number       = models.CharField(max_length=50,  blank=True, verbose_name='رقم المنزل')
    notes              = models.TextField(blank=True, verbose_name='ملاحظات')
    status             = models.CharField(
        max_length=30, choices=STATUS_CHOICES, default='new', verbose_name='الحالة',
    )
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='weed_requests_created', verbose_name='أضيف بواسطة',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name        = 'طلب إزالة حشائش'
        verbose_name_plural = 'طلبات إزالة الحشائش'

    def __str__(self):
        return f"حشائش #{self.complaint_number}"


class WeedRemovalInspection(models.Model):
    request = models.OneToOneField(
        WeedRemovalRequest, on_delete=models.CASCADE, related_name='inspection',
    )
    inspector = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True,
        related_name='weed_inspections', verbose_name='المفتش',
    )
    assigned_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='weed_inspections_assigned', verbose_name='عُيِّن بواسطة',
    )
    assigned_at      = models.DateTimeField(auto_now_add=True)
    inspection_notes = models.TextField(blank=True, verbose_name='ملاحظات التفتيش')
    completed_at     = models.DateTimeField(null=True, blank=True, verbose_name='وقت الإتمام')

    # Location
    latitude         = models.FloatField(null=True, blank=True, verbose_name='خط العرض')
    longitude        = models.FloatField(null=True, blank=True, verbose_name='خط الطول')
    location_notes   = models.TextField(blank=True, verbose_name='ملاحظات الموقع')
    location_saved_at = models.DateTimeField(null=True, blank=True, verbose_name='وقت حفظ الموقع')

    # Rejection
    rejection_reason = models.TextField(blank=True, verbose_name='سبب الرفض')
    rejected_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='weed_inspections_rejected', verbose_name='رُفض بواسطة',
    )
    rejected_at = models.DateTimeField(null=True, blank=True, verbose_name='وقت الرفض')

    class Meta:
        verbose_name        = 'تفتيش إزالة حشائش'
        verbose_name_plural = 'تفتيش طلبات إزالة الحشائش'

    def __str__(self):
        return f"تفتيش — {self.request}"


class WeedRemovalSupervisorTask(models.Model):
    request = models.OneToOneField(
        WeedRemovalRequest, on_delete=models.CASCADE, related_name='supervisor_task',
    )
    supervisor = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True,
        related_name='weed_supervisor_tasks', verbose_name='المراقب',
    )
    assigned_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='weed_supervisor_tasks_assigned', verbose_name='عُيِّن بواسطة',
    )
    assigned_at   = models.DateTimeField(auto_now_add=True)
    workers_count = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name='عدد العمال')
    report_notes  = models.TextField(blank=True, verbose_name='ملاحظات التقرير')
    completed_at  = models.DateTimeField(null=True, blank=True, verbose_name='وقت الإتمام')

    class Meta:
        verbose_name        = 'مهمة مراقب إزالة حشائش'
        verbose_name_plural = 'مهام مراقبي إزالة الحشائش'

    def __str__(self):
        return f"مراقب — {self.request}"


class WeedRemovalWorkSession(models.Model):
    END_TYPE_CHOICES = [
        ('postponed', 'مؤجل'),
        ('completed', 'مكتمل'),
    ]
    task          = models.ForeignKey(
        WeedRemovalSupervisorTask, on_delete=models.CASCADE,
        related_name='work_sessions', verbose_name='المهمة',
    )
    started_at    = models.DateTimeField(verbose_name='وقت البدء')
    ended_at      = models.DateTimeField(null=True, blank=True, verbose_name='وقت الانتهاء')
    end_type      = models.CharField(
        max_length=10, choices=END_TYPE_CHOICES,
        null=True, blank=True, verbose_name='نوع الإنهاء',
    )
    workers_count = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name='عدد العمال')
    notes         = models.TextField(blank=True, verbose_name='ملاحظات التقرير')

    class Meta:
        ordering            = ['started_at']
        verbose_name        = 'جلسة عمل إزالة حشائش'
        verbose_name_plural = 'جلسات عمل إزالة الحشائش'

    def __str__(self):
        return f"جلسة {self.started_at:%Y-%m-%d} — {self.task}"


class WeedRemovalSessionVehicle(models.Model):
    VEHICLE_TYPE_CHOICES = [
        ('pickup',  'بيك آب'),
        ('bobcat',  'بوبكات'),
        ('tractor', 'تراكتور'),
        ('truck',   'شاحنة'),
        ('loader',  'لودر'),
        ('other',   'أخرى'),
    ]
    session      = models.ForeignKey(
        WeedRemovalWorkSession, on_delete=models.CASCADE,
        related_name='vehicles', verbose_name='الجلسة',
    )
    vehicle_type = models.CharField(
        max_length=20, choices=VEHICLE_TYPE_CHOICES, verbose_name='نوع المركبة',
    )
    count        = models.PositiveSmallIntegerField(default=1, verbose_name='العدد')
    notes        = models.CharField(max_length=200, blank=True, verbose_name='ملاحظات')

    class Meta:
        verbose_name        = 'مركبة جلسة إزالة حشائش'
        verbose_name_plural = 'مركبات جلسات إزالة الحشائش'

    def __str__(self):
        return f"{self.get_vehicle_type_display()} × {self.count}"


class WeedRemovalVehicle(models.Model):
    VEHICLE_TYPE_CHOICES = [
        ('pickup',  'بيك آب'),
        ('bobcat',  'بوبكات'),
        ('tractor', 'تراكتور'),
        ('truck',   'شاحنة'),
        ('loader',  'لودر'),
        ('other',   'أخرى'),
    ]
    task         = models.ForeignKey(
        WeedRemovalSupervisorTask, on_delete=models.CASCADE, related_name='vehicles',
    )
    vehicle_type = models.CharField(max_length=20, choices=VEHICLE_TYPE_CHOICES, verbose_name='نوع المركبة')
    count        = models.PositiveSmallIntegerField(default=1, verbose_name='العدد')
    notes        = models.CharField(max_length=200, blank=True, verbose_name='ملاحظات')

    class Meta:
        verbose_name        = 'مركبة إزالة حشائش'
        verbose_name_plural = 'مركبات إزالة الحشائش'

    def __str__(self):
        return f"{self.get_vehicle_type_display()} × {self.count}"


class WeedRemovalPhoto(models.Model):
    PHASE_CHOICES = [
        ('before', 'صور قبل العمل'),
        ('during', 'صور أثناء العمل'),
        ('after',  'صور بعد العمل'),
    ]
    request = models.ForeignKey(
        WeedRemovalRequest, on_delete=models.CASCADE, related_name='photos',
    )
    session = models.ForeignKey(
        'WeedRemovalWorkSession', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='photos', verbose_name='الجلسة',
    )
    phase       = models.CharField(max_length=10, choices=PHASE_CHOICES, verbose_name='المرحلة')
    file        = models.ImageField(upload_to='weed_removal/photos/', verbose_name='الصورة')
    uploaded_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='weed_photos_uploaded',
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['uploaded_at']
        verbose_name        = 'صورة إزالة حشائش'
        verbose_name_plural = 'صور إزالة الحشائش'

    def __str__(self):
        return f"{self.get_phase_display()} — {self.request}"


class EngineerCompanyRemoval(models.Model):
    enginer    = models.ForeignKey('Enginer', on_delete=models.CASCADE, related_name='company_removals')
    company    = models.ForeignKey('Company', on_delete=models.CASCADE, related_name='engineer_removals')
    removed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='engineer_removals_recorded')
    removed_at = models.DateTimeField(auto_now_add=True)
    notes      = models.TextField(blank=True)

    class Meta:
        ordering = ['-removed_at']
        verbose_name        = 'سجل إزالة مهندس'
        verbose_name_plural = 'سجلات إزالة المهندسين'

    def __str__(self):
        return f"{self.enginer.name} ← {self.company.name}"


class EngineerRemovalDocument(models.Model):
    removal     = models.ForeignKey(EngineerCompanyRemoval, on_delete=models.CASCADE, related_name='documents')
    file        = models.FileField(upload_to='engineer_removals/')
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['uploaded_at']
        verbose_name        = 'مستند إزالة مهندس'
        verbose_name_plural = 'مستندات إزالة المهندسين'

    def __str__(self):
        return f"مستند — {self.removal}"


# ══════════════════════════════════════════
#  Rodent Control — building trap monitoring
# ══════════════════════════════════════════

class RodentControlBuilding(models.Model):
    """A building/site tracked for rodent-control trap (RBS) monitoring.
    One trap per building — monthly visit records track its status over time."""
    name          = models.CharField(max_length=200, verbose_name='اسم البناية')
    number        = models.CharField(max_length=50, blank=True, verbose_name='رقم البناية')
    area          = models.CharField(max_length=150, blank=True, verbose_name='المنطقة')
    location      = models.CharField(max_length=300, blank=True, verbose_name='الموقع')
    latitude      = models.FloatField(null=True, blank=True, verbose_name='خط العرض')
    longitude     = models.FloatField(null=True, blank=True, verbose_name='خط الطول')
    notes         = models.TextField(blank=True, verbose_name='ملاحظات')
    is_active     = models.BooleanField(default=True, verbose_name='قيد المتابعة')
    created_by    = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='rodent_buildings_created',
    )
    created_at    = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        verbose_name        = 'بناية متابعة مصايد'
        verbose_name_plural = 'بنايات متابعة المصايد'

    def __str__(self):
        return self.name


class RodentControlVisit(models.Model):
    """One monthly trap-status record for a building. Auto-generated on the
    1st of each month by generate_rodent_control_visits; filled in when the
    team actually visits."""
    building        = models.ForeignKey(
        RodentControlBuilding, on_delete=models.CASCADE, related_name='visits',
    )
    period_start    = models.DateField(verbose_name='شهر المتابعة')  # always day=1

    visit_date      = models.DateField(null=True, blank=True, verbose_name='تاريخ الزيارة')
    visited_by      = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='rodent_visits_recorded',
    )

    # Summary flags — kept for the list-page badge and for the historical
    # data imported from the old spreadsheets (which only ever had this much
    # detail). Auto-derived from the counts below whenever a visit is
    # recorded through the real field-report form.
    inspected       = models.BooleanField(default=False, verbose_name='تم التفتيش')
    infested        = models.BooleanField(default=False, verbose_name='بها إصابة')
    damaged         = models.BooleanField(default=False, verbose_name='تالفة')
    newly_installed = models.BooleanField(default=False, verbose_name='تم تركيب مصيدة جديدة')
    replenished     = models.BooleanField(default=False, verbose_name='تم تعبئتها')

    # ── Field-report detail (matches the team leader's real visit report) ──
    team_leader_name = models.CharField(max_length=150, blank=True, verbose_name='اسم قائد الفريق')
    team_leader_id   = models.CharField(max_length=50, blank=True, verbose_name='الرقم الوظيفي')
    time_in          = models.TimeField(null=True, blank=True, verbose_name='وقت الدخول')
    time_out         = models.TimeField(null=True, blank=True, verbose_name='وقت الخروج')

    rbs_inspected_count     = models.PositiveIntegerField(null=True, blank=True, verbose_name='إجمالي المصايد المفتشة')
    rbs_lock_ok              = models.BooleanField(default=True, verbose_name='قفل المصيدة سليم')
    rbs_infested_count      = models.PositiveIntegerField(null=True, blank=True, verbose_name='المصايد المصابة')
    rbs_damaged_count       = models.PositiveIntegerField(null=True, blank=True, verbose_name='المصايد التالفة')
    rbs_new_installed_count = models.PositiveIntegerField(null=True, blank=True, verbose_name='المصايد المركبة حديثاً')
    stick_change_ok          = models.BooleanField(default=True, verbose_name='تم تغيير اللاصقة')
    rbs_replenished_count   = models.PositiveIntegerField(null=True, blank=True, verbose_name='المصايد المعاد تعبئتها')

    manholes_inspected_count = models.PositiveIntegerField(null=True, blank=True, verbose_name='إجمالي المناهيل المفتشة')
    manholes_treated_count   = models.PositiveIntegerField(null=True, blank=True, verbose_name='المناهيل المعالجة')
    manholes_treated_qty     = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True, verbose_name='كمية معالجة المناهيل')
    manholes_infested_count  = models.PositiveIntegerField(null=True, blank=True, verbose_name='المناهيل المصابة')

    burrows_outside_count  = models.PositiveIntegerField(null=True, blank=True, verbose_name='الجحور الخارجية')
    burrows_infested_count = models.PositiveIntegerField(null=True, blank=True, verbose_name='الجحور المصابة')

    trees_inspected_count = models.PositiveIntegerField(null=True, blank=True, verbose_name='إجمالي النخيل المفتش')
    trees_treated_count   = models.PositiveIntegerField(null=True, blank=True, verbose_name='النخيل المعالج')
    trees_infested_count  = models.PositiveIntegerField(null=True, blank=True, verbose_name='النخيل المصاب')

    rodenticide_type     = models.CharField(max_length=150, blank=True, verbose_name='نوع المادة')
    rodenticide_quantity = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True, verbose_name='الكمية',
    )

    # ── Matches the monthly "Rodent Team Report" spreadsheet columns ──
    technicians_count = models.PositiveIntegerField(null=True, blank=True, verbose_name='عدد الفنيين')

    bldg_villa_inspected_count = models.PositiveIntegerField(null=True, blank=True, verbose_name='إجمالي المباني/الفلل المفتشة')
    bldg_villa_infested_count  = models.PositiveIntegerField(null=True, blank=True, verbose_name='المباني/الفلل المصابة')

    construction_inspected_count = models.PositiveIntegerField(null=True, blank=True, verbose_name='إجمالي الإنشاءات المفتشة')
    construction_infested_count  = models.PositiveIntegerField(null=True, blank=True, verbose_name='الإنشاءات المصابة')

    masjed_inspected_count = models.PositiveIntegerField(null=True, blank=True, verbose_name='إجمالي المساجد المفتشة')
    masjed_infested_count  = models.PositiveIntegerField(null=True, blank=True, verbose_name='المساجد المصابة')

    electrical_inspected_count = models.PositiveIntegerField(null=True, blank=True, verbose_name='إجمالي الغرف الكهربائية المفتشة')
    electrical_infested_count  = models.PositiveIntegerField(null=True, blank=True, verbose_name='الغرف الكهربائية المصابة')

    gov_offices_count = models.PositiveIntegerField(null=True, blank=True, verbose_name='المكاتب الحكومية')

    rodenticide_surefire_qty  = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True, verbose_name='SUREFIRE ALL WEATHER')
    rodenticide_facorat_qty   = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True, verbose_name='FACORAT PELLETS')
    rodenticide_vertox_qty    = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True, verbose_name='VERTOX Okta Blocks')
    rodenticide_sellioxid_qty = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True, verbose_name='SELLIOX D')
    rodenticide_victor_qty    = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True, verbose_name='VICTOR V FAST KILL')
    rodenticide_protect_qty   = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True, verbose_name='Protect Sensation 2in1')
    rodenticide_nocurat_qty   = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True, verbose_name='NOCURAT PARAFFINATO')

    notes           = models.TextField(blank=True, verbose_name='ملاحظات الزيارة')

    created_at      = models.DateTimeField(auto_now_add=True)
    updated_at      = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-period_start']
        verbose_name        = 'زيارة متابعة مصيدة'
        verbose_name_plural = 'زيارات متابعة المصايد'

    def __str__(self):
        return f"{self.building.name} — {self.period_start:%Y-%m}"


# ══════════════════════════════════════════
#  Campaign Follow-up — independent, standalone tracking
# ══════════════════════════════════════════

class CampaignRequest(models.Model):
    """A single site flagged for a campaign visit. An inspector marks it
    handled by writing a note and/or picking an action type — no fixed
    workflow beyond that."""
    ACTION_TYPE_CHOICES = [
        ('violation', 'مخالفة'),
        ('followup',  'متابعة'),
    ]

    company_name    = models.CharField(max_length=200, verbose_name='اسم الشركة')
    photo           = models.ImageField(upload_to='campaign/photos/', null=True, blank=True, verbose_name='صورة')
    building_number = models.CharField(max_length=50, blank=True, verbose_name='رقم البناية')
    area            = models.CharField(max_length=150, blank=True, verbose_name='المنطقة')
    infestation_location = models.CharField(max_length=300, blank=True, verbose_name='مكان الإصابة')
    google_maps_url = models.URLField(max_length=500, blank=True, verbose_name='رابط الموقع على خرائط قوقل')

    note      = models.TextField(blank=True, verbose_name='ملاحظة المفتش')
    action_type = models.CharField(
        max_length=20, blank=True, choices=ACTION_TYPE_CHOICES, verbose_name='نوع الإجراء',
    )
    noted_by  = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='campaign_notes_written',
    )
    noted_at  = models.DateTimeField(null=True, blank=True)

    assigned_inspector = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='campaign_requests_assigned', verbose_name='المفتش المستلم',
    )
    assigned_at = models.DateTimeField(null=True, blank=True, verbose_name='تاريخ الاستلام')

    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='campaign_requests_created',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name        = 'طلب متابعة حملة'
        verbose_name_plural = 'طلبات متابعة الحملة'

    def __str__(self):
        return self.company_name

    @property
    def is_done(self):
        return bool(self.note.strip()) or bool(self.action_type)


class CampaignActionLog(models.Model):
    """One audit-trail entry per note/action submission on a
    CampaignRequest — kept even after the request's current note/action_type
    is later changed, so the full history of who did what stays intact."""
    request = models.ForeignKey(
        CampaignRequest, on_delete=models.CASCADE, related_name='action_logs',
    )
    action_type = models.CharField(
        max_length=20, blank=True, choices=CampaignRequest.ACTION_TYPE_CHOICES,
        verbose_name='نوع الإجراء',
    )
    note = models.TextField(blank=True, verbose_name='الملاحظة')
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='campaign_action_logs',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name        = 'سجل إجراء حملة'
        verbose_name_plural = 'سجل إجراءات الحملة'

    def __str__(self):
        return f"{self.request.company_name} — {self.get_action_type_display() or 'ملاحظة'}"


# ══════════════════════════════════════════
#  Garden Follow-up — independent, standalone tracking
# ══════════════════════════════════════════

GARDEN_INFESTATION_TYPE_CHOICES = [
    ('norway_rat', 'جرذ النرويج / Norway Rat'),
    ('roof_rat', 'جرذ السطح / Roof Rat'),
    ('house_mouse', 'فأر المنزل / House Mouse'),
]


class GardenVisit(models.Model):
    """A single site review under the manhole/area rodent-follow-up
    program ("متابعة المناطق") — one row per site visit."""
    visit_date      = models.DateField(verbose_name='التاريخ')
    area_name       = models.CharField(max_length=150, blank=True, verbose_name='اسم المنطقة')
    location_details = models.CharField(
        max_length=200, blank=True, verbose_name='تفاصيل الموقع',
        help_text='لتمييز المواقع التي تشترك في نفس اسم المنطقة، مثال: بجانب مسجد كذا، رقم المبنى 12',
    )

    google_maps_url = models.URLField(max_length=500, blank=True, verbose_name='رابط خرائط قوقل')
    latitude        = models.FloatField(null=True, blank=True, verbose_name='خط العرض')
    longitude       = models.FloatField(null=True, blank=True, verbose_name='خط الطول')

    infested_manholes   = models.PositiveIntegerField(null=True, blank=True, verbose_name='مناهيل مصابة')
    infested_outside    = models.PositiveIntegerField(null=True, blank=True, verbose_name='إصابة خارجية')
    total_infested_bldg = models.PositiveIntegerField(null=True, blank=True, verbose_name='إجمالي المباني المصابة')

    infestation_type = models.CharField(
        max_length=100, blank=True, verbose_name='نوع الإصابة',
        help_text='قيم مفصولة بفاصلة من: ' + ', '.join(c for c, _ in GARDEN_INFESTATION_TYPE_CHOICES),
    )

    notes = models.TextField(blank=True, verbose_name='ملاحظات')

    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='garden_visits_created',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-visit_date', '-created_at']
        verbose_name        = 'زيارة متابعة المناطق'
        verbose_name_plural = 'زيارات متابعة المناطق'

    def __str__(self):
        return f"{self.area_name or 'بدون منطقة'} — {self.visit_date}"

    @property
    def has_location(self):
        return bool(self.google_maps_url) or (self.latitude is not None and self.longitude is not None)

    def infestation_type_list(self):
        if not self.infestation_type:
            return []
        return [
            item.strip()
            for item in self.infestation_type.split(',')
            if item.strip()
        ]

    @property
    def infestation_type_display(self):
        labels = []
        lookup = dict(GARDEN_INFESTATION_TYPE_CHOICES)
        for item in self.infestation_type_list():
            labels.append(lookup.get(item, item))
        return '، '.join(labels)


class GardenAreaReview(models.Model):
    """Whether an area's data has been reviewed for a given month — tracked
    per area_name, independent of individual GardenVisit rows, since one
    area can have many visit rows (one per manhole) in the same month."""
    area_name    = models.CharField(max_length=150)
    period_start = models.DateField(verbose_name='الشهر')

    is_reviewed  = models.BooleanField(default=False, verbose_name='تمت المراجعة هذا الشهر')
    reviewed_by  = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='garden_area_reviews',
    )
    reviewed_at  = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = [('area_name', 'period_start')]
        ordering = ['area_name']
        verbose_name        = 'مراجعة منطقة'
        verbose_name_plural = 'مراجعات المناطق'

    def __str__(self):
        return f"{self.area_name} — {self.period_start:%Y-%m}"


class GardenVisitPhoto(models.Model):
    """A photo for one infestation spot within a GardenVisit — a visit can
    have several spots (spot_number), each with its own photos and an
    optional short shared description."""
    garden_visit = models.ForeignKey(
        GardenVisit, on_delete=models.CASCADE, related_name='photos',
    )
    spot_number  = models.PositiveIntegerField(verbose_name='رقم مكان الإصابة')
    description  = models.CharField(max_length=255, blank=True, verbose_name='وصف مكان الإصابة')
    file         = models.ImageField(upload_to='garden_visits/photos/', verbose_name='الصورة')
    uploaded_by  = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='garden_visit_photos',
    )
    created_at   = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['spot_number', 'id']
        verbose_name        = 'صورة مكان إصابة'
        verbose_name_plural = 'صور أماكن الإصابة'

    def __str__(self):
        return f"{self.garden_visit} — مكان {self.spot_number}"


class GardenVisitChangeLog(models.Model):
    """Audit trail for garden/area follow-up data — visible to admins only.
    area_name is stored directly (not just via the FK) so the entry stays
    meaningful even after its GardenVisit is deleted."""
    ACTION_CHOICES = [
        ('created', 'تمت الإضافة'),
        ('updated', 'تحديث بيانات الإصابة'),
        ('location_updated', 'تحديث الموقع'),
        ('review_toggled', 'تغيير حالة المراجعة'),
        ('deleted', 'تم الحذف'),
    ]
    visit = models.ForeignKey(
        GardenVisit, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='change_logs',
    )
    area_name  = models.CharField(max_length=150, blank=True, verbose_name='اسم المنطقة')
    action     = models.CharField(max_length=30, choices=ACTION_CHOICES, verbose_name='الإجراء')
    notes      = models.TextField(blank=True, verbose_name='التفاصيل')
    changed_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='garden_change_logs',
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='التاريخ')

    class Meta:
        ordering = ['-created_at']
        verbose_name        = 'سجل تغييرات المنطقة'
        verbose_name_plural = 'سجل تغييرات المناطق'

    def __str__(self):
        return f"{self.area_name or 'بدون منطقة'} — {self.get_action_display()}"


class GardenDailyReport(models.Model):
    """A field team's daily work summary for an entire area (aggregate
    counts across many buildings/manholes for one day) — distinct from
    GardenVisit (one location) and RodentControlVisit (one building/month)."""
    report_date     = models.DateField(default=timezone.localdate, verbose_name='التاريخ')
    area_name       = models.CharField(max_length=150, verbose_name='المنطقة')
    team_leader_name = models.CharField(max_length=150, blank=True, verbose_name='قائد الفريق')
    team_leader_id   = models.CharField(max_length=50, blank=True, verbose_name='الرقم الوظيفي')
    start_from      = models.CharField(max_length=200, blank=True, verbose_name='بدأ من')
    time_in         = models.TimeField(null=True, blank=True, verbose_name='وقت الدخول')
    time_out        = models.TimeField(null=True, blank=True, verbose_name='وقت الخروج')

    total_bldg_villa    = models.PositiveIntegerField(null=True, blank=True, verbose_name='إجمالي المباني/الفلل')
    infested_bldg_villa = models.PositiveIntegerField(null=True, blank=True, verbose_name='مباني/فلل مصابة')

    total_manholes    = models.PositiveIntegerField(null=True, blank=True, verbose_name='إجمالي المناهيل')
    treated_manholes  = models.PositiveIntegerField(null=True, blank=True, verbose_name='مناهيل معالجة')
    infested_manholes = models.PositiveIntegerField(null=True, blank=True, verbose_name='مناهيل مصابة')

    total_outside    = models.PositiveIntegerField(null=True, blank=True, verbose_name='إجمالي الإصابة الخارجية')
    infested_outside = models.PositiveIntegerField(null=True, blank=True, verbose_name='إصابة خارجية مصابة')

    total_construction    = models.PositiveIntegerField(null=True, blank=True, verbose_name='إجمالي الإنشاءات')
    infested_construction = models.PositiveIntegerField(null=True, blank=True, verbose_name='إنشاءات مصابة')

    total_masjid    = models.PositiveIntegerField(null=True, blank=True, verbose_name='إجمالي المساجد')
    infested_masjid = models.PositiveIntegerField(null=True, blank=True, verbose_name='مساجد مصابة')

    total_tree    = models.PositiveIntegerField(null=True, blank=True, verbose_name='إجمالي النخيل/الأشجار')
    treated_tree  = models.PositiveIntegerField(null=True, blank=True, verbose_name='أشجار معالجة')
    infested_tree = models.PositiveIntegerField(null=True, blank=True, verbose_name='أشجار مصابة')

    electrical_rooms  = models.PositiveIntegerField(null=True, blank=True, verbose_name='غرف كهربائية')
    infested_ers      = models.PositiveIntegerField(null=True, blank=True, verbose_name='غرف كهربائية مصابة')

    gov_office = models.PositiveIntegerField(null=True, blank=True, verbose_name='مكاتب حكومية')

    rodenticide_1_name = models.CharField(max_length=150, blank=True, verbose_name='المبيد 1')
    rodenticide_1_qty  = models.CharField(max_length=50, blank=True, verbose_name='كمية المبيد 1')
    rodenticide_2_name = models.CharField(max_length=150, blank=True, verbose_name='المبيد 2')
    rodenticide_2_qty  = models.CharField(max_length=50, blank=True, verbose_name='كمية المبيد 2')

    notes = models.TextField(blank=True, verbose_name='ملاحظات')

    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='garden_daily_reports',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-report_date', '-created_at']
        verbose_name        = 'تقرير يومي - متابعة المناطق'
        verbose_name_plural = 'تقارير يومية - متابعة المناطق'

    def __str__(self):
        return f"{self.area_name} — {self.report_date}"


MEDICAL_WASTE_MAX_NOTICE_DAYS = 365


class MedicalFacility(models.Model):
    """A medical facility inspected for medical waste; its reports copy its data."""

    name = models.CharField('اسم المنشأة', max_length=200)
    license_number = models.CharField('رقم الرخصة', max_length=100, blank=True)
    address = models.CharField('العنوان', max_length=255, blank=True)
    phone = models.CharField('رقم الهاتف', max_length=50, blank=True)
    email = models.EmailField('البريد الإلكتروني', max_length=254, blank=True)
    google_maps_url = models.URLField('رابط الموقع على خرائط قوقل', max_length=500, blank=True)
    notes = models.TextField('ملاحظات', blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='medical_facilities_created', editable=False,
    )

    class Meta:
        ordering = ['name', 'id']
        verbose_name = 'منشأة طبية'
        verbose_name_plural = 'المنشآت الطبية'
        constraints = [
            models.UniqueConstraint(
                fields=['license_number'], condition=~models.Q(license_number=''),
                name='medical_facility_unique_license',
                violation_error_message='توجد منشأة مسجلة بنفس رقم الرخصة.',
            ),
        ]

    def __str__(self):
        return f'{self.name} ({self.license_number})' if self.license_number else self.name


class MedicalWasteInspection(models.Model):
    """One filled-in "نموذج التفتيش على المنشآت الطبية" report. The facility's
    data is copied into it on save, so a printed report never changes later."""

    TYPE_CONTRACT = 'contract'
    TYPE_EXPIRED = 'expired_waste'
    TYPE_NO_WASTE = 'no_waste'
    TYPE_CHOICES = [
        (TYPE_CONTRACT, 'التفتيش بغرض التأكد من تطبيق متطلبات التعاقد مع شركة وقاية'),
        (TYPE_EXPIRED, 'تفتيش معاينة نفايات منتهية الصلاحية لغرض التخلص السليم منها'),
        (TYPE_NO_WASTE, 'التفتيش على المنشآت الطبية التي لا ينتج عنها نفايات طبية'),
    ]
    VISIT_PERIODIC = 'periodic'
    VISIT_FOLLOWUP = 'followup'
    VISIT_CHOICES = [
        (VISIT_PERIODIC, 'دوري، جديد'),
        (VISIT_FOLLOWUP, 'متابعة (إخطار، مخالفة)'),
    ]
    ACTION_COMPLIANT = 'compliant'
    ACTION_NOTICE = 'notice'
    CONTRACT_ACTION_CHOICES = [
        (ACTION_COMPLIANT, 'المنشأة مستوفية المتطلبات أعلاه'),
        (ACTION_NOTICE, 'المنشأة غير مستوفية المتطلبات أعلاه وتمنح إخطار لتنفيذها خلال مدة'),
    ]
    # Each point's text, line by line, exactly as on the printed form.
    INSPECTION_POINTS = (
        (1, ('وجود عقد خدمات ساري المفعول لجمع ونقل ومعالجة النفايات الطبية مع شركة وقاية',)),
        (2, (
            'فرز وفصل النفايات الطبية بالمنشأة بشكل آمن وسليم عن النفايات الأخرى',
            'فرز النفايات الطبية بالمنشأة حسب النوع بشكل آمن مع فرز النفايات الطبية عن النفايات العامة',
        )),
        (3, (
            'وجود منطقة مخصصة بالمنشأة لتجميع النفايات الطبية مزودة بلوحات إرشادية وتحذيرية',
            'وجود مكان مخصص لتجميع النفايات الطبية مع لوحة تعريفية بالنفايات',
        )),
        (4, ('وجود متدرب مؤهل حاصل على برنامج تدريبي من شركة وقاية للتعامل مع النفايات الطبية',)),
    )
    WASTE_TYPE_FIELDS = (
        ('waste_medicines', 'أدوية'),
        ('waste_cosmetics', 'مستحضرات تجميل'),
        ('waste_lab_chemicals', 'مواد كيمائية خاصة بالمختبرات المدرسية'),
        ('waste_damaged_supplies', 'مستلزمات طبية تالفة'),
    )
    LETTER_ACTION_LABEL = 'رسالة الى شركة النفايات الطبية (وقاية) لإجراء اللازم.'
    SITE_REPORT_ACTION_LABEL = 'تمت معاينة المنشأة وسيتم رفع تقرير مصور الى شركة وقاية بطبيعة نشاط المنشأة'

    # Header
    inspector_name = models.CharField('اسم المفتش', max_length=150)
    inspection_date = models.DateField('تاريخ التفتيش')
    facility = models.ForeignKey(
        MedicalFacility, on_delete=models.PROTECT, null=True, blank=True,
        related_name='inspections', verbose_name='المنشأة',
    )
    facility_name = models.CharField('اسم المنشأة', max_length=200)
    license_number = models.CharField('رقم الرخصة', max_length=100, blank=True)
    address = models.CharField('العنوان', max_length=255, blank=True)
    phone = models.CharField('رقم الهاتف', max_length=50, blank=True)
    inspection_type = models.CharField('نوع التفتيش', max_length=20, choices=TYPE_CHOICES)

    # Type 1: contract requirements
    visit_type = models.CharField('نوع الزيارة', max_length=20, choices=VISIT_CHOICES, blank=True)
    point_1 = models.BooleanField('نقطة التفتيش 1', null=True, blank=True)
    point_2 = models.BooleanField('نقطة التفتيش 2', null=True, blank=True)
    point_3 = models.BooleanField('نقطة التفتيش 3', null=True, blank=True)
    point_4 = models.BooleanField('نقطة التفتيش 4', null=True, blank=True)
    contract_action = models.CharField('الإجراء المتخذ', max_length=20, choices=CONTRACT_ACTION_CHOICES, blank=True)
    notice_days = models.PositiveSmallIntegerField(
        'مدة الإخطار (أيام)', null=True, blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(MEDICAL_WASTE_MAX_NOTICE_DAYS)],
    )

    # Type 2: expired waste
    waste_medicines = models.BooleanField('أدوية', default=False)
    waste_cosmetics = models.BooleanField('مستحضرات تجميل', default=False)
    waste_lab_chemicals = models.BooleanField('مواد كيمائية خاصة بالمختبرات المدرسية', default=False)
    waste_damaged_supplies = models.BooleanField('مستلزمات طبية تالفة', default=False)
    estimated_weight = models.CharField('الوزن التقديري للنفايات', max_length=100, blank=True)
    letter_action = models.BooleanField('رسالة إلى شركة وقاية', default=False)

    # Type 3: no medical waste
    site_report_action = models.BooleanField('رفع تقرير مصور إلى شركة وقاية', default=False)

    # Signatures and attachments
    inspector_signature = models.ImageField(
        'صورة توقيع المفتش', upload_to='medical_waste/signatures', max_length=255, blank=True,
        validators=[FileExtensionValidator(['png', 'jpg', 'jpeg'])],
    )
    representative_signature = models.ImageField(
        'صورة توقيع ممثل المنشأة', upload_to='medical_waste/signatures', max_length=255, blank=True,
        validators=[FileExtensionValidator(['png', 'jpg', 'jpeg'])],
    )
    notice_attachment = models.FileField(
        'نسخة من الإخطار الممنوح للمنشأة', upload_to='medical_waste/notices', max_length=255, blank=True,
        validators=[FileExtensionValidator(['pdf', 'png', 'jpg', 'jpeg'])],
    )
    pdf_file = models.FileField(upload_to='medical_waste/reports', max_length=255, blank=True, editable=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='medical_waste_inspections', editable=False,
    )

    class Meta:
        ordering = ['-inspection_date', '-id']
        verbose_name = 'تقرير تفتيش منشأة طبية'
        verbose_name_plural = 'تقارير تفتيش المنشآت الطبية'

    def __str__(self):
        return f'#{self.pk} {self.facility_name} ({self.inspection_date})'

    def copy_facility_data(self):
        """Take the linked facility's current data into the report's own fields."""
        if self.facility_id:
            facility = self.facility
            self.facility_name = facility.name
            self.license_number = facility.license_number
            self.address = facility.address
            self.phone = facility.phone

    @property
    def point_rows(self):
        return [
            {'number': number, 'lines': lines, 'answer': getattr(self, f'point_{number}')}
            for number, lines in self.INSPECTION_POINTS
        ]

    @property
    def waste_type_rows(self):
        return [
            {'label': label, 'checked': getattr(self, field)}
            for field, label in self.WASTE_TYPE_FIELDS
        ]

    @property
    def uploaded_files(self):
        return [self.inspector_signature, self.representative_signature, self.notice_attachment, self.pdf_file]


# ---------------------------------------------------------------------------
# Desktop ↔ website inspection transfer
# ---------------------------------------------------------------------------
# The desktop app has no inspectors. A permit awaiting inspection is exported
# from the desktop as a request file, dropped on the website (which creates a
# RemoteInspectionRequest), inspected there, and the result file is dropped
# back into the desktop, which records it on the permit.

class InspectionTransfer(models.Model):
    """Desktop side: one permit's inspection request sent to the website."""

    pirmet = models.ForeignKey(
        PirmetClearance, on_delete=models.CASCADE, related_name='inspection_transfers',
    )
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    exported_at = models.DateTimeField(auto_now_add=True)
    exported_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    result_imported_at = models.DateTimeField(null=True, blank=True)
    result_imported_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    result_decision = models.CharField(max_length=30, blank=True)
    inspector_name = models.CharField(max_length=150, blank=True)

    class Meta:
        ordering = ['-exported_at']

    def __str__(self):
        return f'{self.pirmet_id} - {self.token}'


class RemoteInspectionRequest(models.Model):
    """Website side: an inspection request brought from the desktop app."""

    TYPE_CHOICES = [
        ('pest_control', 'تجديد تصريح النشاط'),
        ('pesticide_transport', 'تصريح مركبة نقل مبيدات'),
        ('engineer_addition', 'إضافة مهندس'),
    ]
    STATUS_CHOICES = [
        ('pending', 'بانتظار الاستلام'),
        ('received', 'تم الاستلام للتفتيش'),
        ('completed', 'اكتمل التفتيش'),
    ]
    DECISION_CHOICES = [
        ('approved', 'معتمد'),
        ('requirements_required', 'اشتراطات واجبة الاستيفاء'),
        ('rejected', 'غير معتمد'),
    ]

    token = models.UUIDField(unique=True)
    request_type = models.CharField(max_length=30, choices=TYPE_CHOICES)
    desktop_permit_id = models.PositiveIntegerField()
    company_name = models.CharField(max_length=200)
    data = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', db_index=True)
    imported_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    imported_at = models.DateTimeField(auto_now_add=True)
    inspector = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='remote_inspections',
    )
    received_at = models.DateTimeField(null=True, blank=True)
    decision = models.CharField(max_length=30, choices=DECISION_CHOICES, blank=True)
    notes = models.TextField(blank=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    result_downloaded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-imported_at']

    def __str__(self):
        return f'{self.company_name} - {self.get_request_type_display()}'


class RemoteInspectionPhoto(models.Model):
    request = models.ForeignKey(
        RemoteInspectionRequest, on_delete=models.CASCADE, related_name='photos',
    )
    image = models.ImageField(upload_to='remote_inspections/%Y/%m/')
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['uploaded_at', 'pk']
