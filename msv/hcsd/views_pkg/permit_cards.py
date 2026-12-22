"""The permit cards on the company page: each issued permit drawn as a small
copy of the printed permit, with its validity state and days remaining."""
import datetime

from django.urls import reverse

# A permit this close to its expiry date is flagged as "expiring soon".
EXPIRING_SOON_DAYS = 30

# permit_type -> how its card is titled and where its pages are.
PERMIT_CARD_TYPES = (
    {
        'permit_type': 'pest_control',
        'label': 'تصريح النشاط',
        'title': 'تصريح مزاولة نشاط مكافحة آفات الصحة العامة',
        'view_url': 'pest_control_permit_view',
        'print_url': 'pest_control_permit_print',
        'new_url': 'pest_control_permit',
    },
    {
        'permit_type': 'pesticide_transport',
        'label': 'تصريح المركبة',
        'title': 'تصريح مركبة نقل مبيدات',
        'view_url': 'vehicle_permit_detail',
        'print_url': 'vehicle_permit_print',
        'new_url': 'vehicle_permit',
    },
    {
        'permit_type': 'waste_disposal',
        'label': 'تصريح النفايات',
        'title': 'تصريح التخلص من النفايات',
        'view_url': 'waste_permit_detail',
        'print_url': 'waste_disposal_permit_print',
        'new_url': 'waste_permit',
    },
)

STATE_LABELS = {
    'active': 'ساري',
    'expiring': 'ينتهي قريباً',
    'expired': 'منتهي',
    'none': 'لا يوجد',
}


def _validity(permit, is_active, today):
    """(state, days_left, elapsed_pct) for an issued permit."""
    expiry = permit.dateOfExpiry
    days_left = (expiry - today).days if expiry else None
    if not is_active or days_left is None or days_left < 0:
        state = 'expired'
    elif days_left <= EXPIRING_SOON_DAYS:
        state = 'expiring'
    else:
        state = 'active'
    elapsed_pct = 100
    if permit.issue_date and expiry and expiry > permit.issue_date:
        total = (expiry - permit.issue_date).days
        elapsed = (today - permit.issue_date).days
        elapsed_pct = max(0, min(100, round(elapsed * 100 / total)))
    return state, days_left, elapsed_pct


def _detail_line(permit):
    """One permit-type specific (label, value) shown on the card, or None."""
    if permit.permit_type == 'pest_control':
        engineer = getattr(permit.company, 'enginer', None)
        return ('المهندس', engineer.name) if engineer and engineer.name else None
    if permit.permit_type == 'pesticide_transport':
        details = getattr(permit, 'transport_details', None)
        if details and details.vehicle_number:
            return ('رقم المركبة', details.vehicle_number)
        return None
    details = getattr(permit, 'waste_details', None)
    if details and details.waste_classification:
        return ('تصنيف النفايات', details.waste_classification)
    return None


def build_permit_cards(company, active_permits, latest_issued_permits, today=None):
    """One card dict per permit type, for the company page's permit cards.
    The permit shown is the active one, else the latest issued one."""
    today = today or datetime.date.today()
    cards = []
    for card_type in PERMIT_CARD_TYPES:
        kind = card_type['permit_type']
        active = active_permits.get(kind)
        permit = active or latest_issued_permits.get(kind)
        card = {
            'label': card_type['label'],
            'title': card_type['title'],
            'permit': permit,
            'new_url': f"{reverse(card_type['new_url'])}?company_id={company.id}",
            'can_renew': not active,
        }
        if permit is None:
            card.update(state='none', state_label=STATE_LABELS['none'])
        else:
            state, days_left, elapsed_pct = _validity(permit, bool(active), today)
            card.update(
                state=state,
                state_label=STATE_LABELS[state],
                days_left=days_left,
                days_ago=-days_left if days_left is not None and days_left < 0 else None,
                elapsed_pct=elapsed_pct,
                detail=_detail_line(permit),
                view_url=reverse(card_type['view_url'], args=[permit.id]),
                print_url=reverse(card_type['print_url'], args=[permit.id]),
            )
        cards.append(card)
    return cards


# ── Requests in progress: where each request stands in its workflow ──

# permit_type -> (stage labels, status -> index of the stage it is waiting at).
REQUEST_STAGES = {
    'pest_control': (
        ('استلام الطلب', 'دفع التفتيش', 'التفتيش', 'الاعتماد النهائي', 'دفع التصريح', 'الإصدار'),
        {
            'order_received': 0, 'inspection_payment_pending': 1,
            'inspection_pending': 2, 'review_pending': 2, 'needs_completion': 2,
            'approved': 3, 'inspection_completed': 3,
            'head_approved': 4, 'violation_payment_link_pending': 4,
            'violation_payment_pending': 4, 'payment_pending': 4,
        },
    ),
    'pesticide_transport': (
        ('تقديم الطلب', 'التفتيش', 'دفع التصريح', 'الإصدار'),
        {'inspection_pending': 1, 'inspection_completed': 2, 'payment_pending': 2},
    ),
    'waste_disposal': (
        ('تقديم الطلب', 'دفع التصريح', 'الإصدار'),
        {'payment_pending': 1},
    ),
}

# Statuses that need someone to act on a problem, and those waiting on a payment.
REQUEST_PROBLEM_STATUSES = frozenset({
    'needs_completion', 'violation_payment_link_pending', 'violation_payment_pending',
})
REQUEST_PAYMENT_STATUSES = frozenset({'inspection_payment_pending', 'payment_pending'})


def build_request_rows(pending_permits, today=None):
    """Display data for the company page's requests in progress."""
    today = today or datetime.date.today()
    rows = []
    for permit in pending_permits:
        labels, positions = REQUEST_STAGES.get(permit.permit_type, ((), {}))
        current = positions.get(permit.status)
        if permit.status in REQUEST_PROBLEM_STATUSES:
            tone = 'problem'
        elif permit.status in REQUEST_PAYMENT_STATUSES:
            tone = 'payment'
        else:
            tone = 'progress'
        created = permit.dateOfCreation
        rows.append({
            'permit': permit,
            'tone': tone,
            'stages': [
                {'label': label, 'state': 'done' if i < current else 'current' if i == current else 'todo'}
                for i, label in enumerate(labels)
            ] if current is not None else [],
            'stage_no': current + 1 if current is not None else None,
            'stage_total': len(labels),
            'days_open': (today - created).days if created else None,
        })
    return rows


# ── Issued permits archive ──

PRINT_URL_BY_TYPE = {t['permit_type']: t['print_url'] for t in PERMIT_CARD_TYPES}
LABEL_BY_TYPE = {t['permit_type']: t['label'] for t in PERMIT_CARD_TYPES}


def build_archive_rows(issued_permits, today=None):
    """Display data for the company page's issued permits archive, newest first."""
    today = today or datetime.date.today()
    rows = []
    for permit in issued_permits:
        state, days_left, elapsed_pct = _validity(permit, permit.is_effective_active, today)
        print_url = PRINT_URL_BY_TYPE.get(permit.permit_type)
        rows.append({
            'permit': permit,
            'kind': permit.permit_type,
            'kind_label': LABEL_BY_TYPE.get(permit.permit_type, permit.permit_label_ar),
            'state': state,
            'state_label': STATE_LABELS[state],
            'days_left': days_left,
            'elapsed_pct': elapsed_pct,
            'print_url': reverse(print_url, args=[permit.id]) if print_url else None,
        })
    rows.sort(key=lambda r: (r['permit'].issue_date or datetime.date.min, r['permit'].id), reverse=True)
    return rows
