from .portal import portal_landing
from .dashboard import home
from .common import set_app_language
from .tracker import all_requests, bulk_assign_requests
from .company import (
    company_list,
    extension_followup,
    add_company,
    company_detail,
    requirement_insurance_request_detail,
    requirement_insurance_create,
)
from .engineers import (
    enginer_list,
    enginer_add,
    enginer_detail,
    public_health_exam_request_list,
    public_health_exam_request_detail,
    engineer_certificate_request_list,
    engineer_certificate_request_detail,
)
from .permit_archive import permit_archive
from .permit_inspection_summary import permit_archive_inspection
from .clearance import clearance_list, permit_types, permits_report_excel, permits_monthly_report_excel, inspector_report_excel
from .vehicle import vehicle_permit, vehicle_permit_detail
from .waste import waste_permit, waste_permit_detail, waste_disposal_request_detail
from .pest_control import (
    pest_control_permit,
    pest_control_permit_detail,
    pest_control_permit_print,
    pest_control_permit_view,
)
from .pest_control_word import pest_control_permit_word
from .misc import register, vehicle_permit_print, waste_disposal_permit_print, printer
from .engineer_addition import engineer_addition_create, engineer_addition_detail
from .field_work import field_work_dashboard, field_work_list, field_work_create, field_work_detail, field_work_report, field_work_report_print, field_work_excel_import, field_work_excel_review, field_work_supervisors, field_work_supervisor_orders, field_work_excel_report, field_work_monthly_excel, field_work_materials_excel, field_work_recurring_list, field_work_recurring_edit, field_work_recurring_toggle, field_work_recurring_delete
from .field_work_comparison import field_work_comparison_excel
from .inspection_transfer import inspection_transfer_drag, inspection_transfer_export, inspection_transfer_import
from .remote_inspection import (
    remote_inspection_list, remote_inspection_detail, remote_inspection_result,
    remote_inspection_result_drag,
)
from .weed_removal import (
    weed_list, weed_create, weed_detail,
    weed_assign_inspector, weed_take_inspection, weed_inspector_done,
    weed_assign_supervisor, weed_take_supervision,
    weed_work_start, weed_report_submit, weed_add_photos,
    weed_reject, weed_close, weed_photo_delete, weed_delete,
    weed_pdf_import, weed_pdf_review,
    weed_save_location, weed_delete_location,
)
from .container_transfer import (
    container_list, container_create, container_pdf_import, container_pdf_review, container_detail,
    container_assign_inspector, container_save_location, container_contact_biaa,
    container_mark_transferred, container_submit_report, container_close,
    container_photo_delete, container_reject, container_delete,
)
from .rodent_control import (
    rodent_control_home, rodent_control_list, rodent_control_building_create, rodent_control_building_detail,
    rodent_control_monthly_excel,
)
from .campaign import campaign_list, campaign_create, campaign_detail, campaign_delete, campaign_report_excel
from .medical_waste import (
    medical_waste_home, medical_waste_create, medical_waste_edit, medical_waste_detail,
    medical_waste_print, medical_waste_pdf, medical_waste_delete,
)
from .medical_facilities import (
    medical_facility_list, medical_facility_create, medical_facility_edit, medical_facility_detail,
    medical_facility_delete,
)
from .garden import (
    garden_list, garden_create, garden_detail, garden_delete,
    garden_area_review_toggle, garden_visit_report, garden_change_log,
    garden_daily_report_create, garden_daily_report_list,
    garden_daily_report_detail, garden_daily_report_delete,
    garden_daily_report_edit,
)

__all__ = [
    'portal_landing', 'home', 'set_app_language',
    'company_list', 'extension_followup', 'add_company', 'company_detail',
    'requirement_insurance_request_detail', 'requirement_insurance_create',
    'enginer_list', 'enginer_add', 'enginer_detail',
    'public_health_exam_request_list', 'public_health_exam_request_detail',
    'engineer_certificate_request_list', 'engineer_certificate_request_detail',
    'permit_archive', 'permit_archive_inspection', 'clearance_list', 'permit_types', 'permits_report_excel', 'permits_monthly_report_excel', 'inspector_report_excel',
    'vehicle_permit', 'vehicle_permit_detail',
    'waste_permit', 'waste_permit_detail', 'waste_disposal_request_detail',
    'pest_control_permit', 'pest_control_permit_detail',
    'pest_control_permit_print', 'pest_control_permit_view', 'pest_control_permit_word',
    'register', 'vehicle_permit_print', 'waste_disposal_permit_print', 'printer',
    'engineer_addition_create', 'engineer_addition_detail',
    'field_work_dashboard',
    'field_work_list', 'field_work_create', 'field_work_detail', 'field_work_report',
    'field_work_report_print', 'field_work_excel_import', 'field_work_excel_review', 'field_work_supervisors',
    'field_work_supervisor_orders', 'field_work_excel_report', 'field_work_monthly_excel', 'field_work_materials_excel', 'field_work_comparison_excel',
    'inspection_transfer_drag', 'inspection_transfer_export', 'inspection_transfer_import',
    'remote_inspection_list', 'remote_inspection_detail', 'remote_inspection_result',
    'remote_inspection_result_drag',
    'field_work_recurring_list', 'field_work_recurring_edit', 'field_work_recurring_toggle', 'field_work_recurring_delete',
    'container_list', 'container_create', 'container_pdf_import', 'container_pdf_review', 'container_detail',
    'container_assign_inspector', 'container_save_location', 'container_contact_biaa',
    'container_mark_transferred', 'container_submit_report', 'container_close',
    'container_photo_delete', 'container_reject', 'container_delete',
    'weed_list', 'weed_create', 'weed_detail',
    'weed_assign_inspector', 'weed_take_inspection', 'weed_inspector_done',
    'weed_assign_supervisor', 'weed_take_supervision',
    'weed_work_start', 'weed_report_submit', 'weed_add_photos',
    'weed_reject', 'weed_close', 'weed_photo_delete', 'weed_delete',
    'weed_pdf_import', 'weed_pdf_review', 'weed_save_location', 'weed_delete_location',
    'rodent_control_home', 'rodent_control_list', 'rodent_control_building_create', 'rodent_control_building_detail',
    'rodent_control_monthly_excel',
    'campaign_list', 'campaign_create', 'campaign_detail', 'campaign_delete', 'campaign_report_excel',
    'medical_waste_home', 'medical_waste_create', 'medical_waste_edit', 'medical_waste_detail',
    'medical_waste_print', 'medical_waste_pdf', 'medical_waste_delete',
    'medical_facility_list', 'medical_facility_create', 'medical_facility_edit', 'medical_facility_detail',
    'medical_facility_delete',
    'garden_list', 'garden_create', 'garden_detail', 'garden_delete',
    'garden_area_review_toggle', 'garden_visit_report', 'garden_change_log',
    'garden_daily_report_create', 'garden_daily_report_list',
    'garden_daily_report_detail', 'garden_daily_report_delete',
    'garden_daily_report_edit',
    'all_requests', 'bulk_assign_requests',
]
