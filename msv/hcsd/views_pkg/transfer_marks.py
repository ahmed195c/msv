"""
Desktop app: show which permits awaiting inspection were already sent to the
website (an open InspectionTransfer), in the requests list.
"""

from ..models import InspectionTransfer

SENT_STATUS_KEY = 'inspection_sent'
SENT_FILTER_LABEL = 'أُرسل للتفتيش بالموقع'
SENT_SECTION_LABEL = 'طلبات أُرسلت للتفتيش بالموقع'
NOT_SENT_FILTER_LABEL = 'بانتظار الإرسال للتفتيش'
NOT_SENT_SECTION_LABEL = 'طلبات بانتظار الإرسال للتفتيش'


def open_transfer_times(pirmet_ids):
    """{pirmet_id: when it was last sent} for transfers still awaiting a result."""
    rows = (
        InspectionTransfer.objects
        .filter(pirmet_id__in=pirmet_ids, result_imported_at__isnull=True)
        .order_by('pirmet_id', '-exported_at')
        .values_list('pirmet_id', 'exported_at')
    )
    times = {}
    for pirmet_id, exported_at in rows:
        times.setdefault(pirmet_id, exported_at)
    return times


def mark_sent_for_inspection(clearances):
    """Give each permit sent to the website its own status key and send time."""
    times = open_transfer_times([c.id for c in clearances])
    for clearance in clearances:
        clearance.sent_for_inspection_at = times.get(clearance.id)
        if clearance.sent_for_inspection_at and clearance.status_key == 'inspection_pending':
            clearance.status_key = SENT_STATUS_KEY


def add_sent_status(filter_labels, section_labels, active_order):
    """Desktop wording: a request is sent to the website, not received here."""
    filter_labels['inspection_pending'] = NOT_SENT_FILTER_LABEL
    section_labels['inspection_pending'] = NOT_SENT_SECTION_LABEL
    filter_labels[SENT_STATUS_KEY] = SENT_FILTER_LABEL
    section_labels[SENT_STATUS_KEY] = SENT_SECTION_LABEL
    if 'inspection_pending' in active_order and SENT_STATUS_KEY not in active_order:
        active_order.insert(active_order.index('inspection_pending') + 1, SENT_STATUS_KEY)
