"""
Permits archive: issued permits that are no longer in use, i.e. expired,
superseded by a newer permit, or cancelled. Active and expiring permits are
followed on the permits page and the company page, not here.
"""
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode

from ..models import PirmetClearance
from .common import _is_effective_active_permit, _permit_detail_url_name
from .permit_cards import LABEL_BY_TYPE, PRINT_URL_BY_TYPE, _validity

ARCHIVE_PAGE_SIZE = 50
SEARCH_MAX_LENGTH = 100

# (key, chip label, row pill label); the order the chips are shown in.
ARCHIVE_STATES = (
    ('expired', 'منتهية', 'منتهي'),
    ('old', 'قديمة', 'قديم'),
    ('cancelled', 'ملغاة', 'ملغي'),
)
STATE_PILLS = {key: pill for key, _, pill in ARCHIVE_STATES}
ARCHIVE_TYPES = tuple(LABEL_BY_TYPE)


def _issued_permits():
    """Every issued permit, newest first, so the first one seen for a
    company and permit type is its current one."""
    return (
        PirmetClearance.objects
        .filter(Q(issue_date__isnull=False) | Q(status='issued'), permit_type__in=ARCHIVE_TYPES)
        .select_related('company')
        .order_by('-issue_date', '-id')
    )


def _state_of(permit, is_latest, today):
    """(state, days_left) of one issued permit."""
    if permit.status == 'cancelled_admin':
        return 'cancelled', None
    if not is_latest:
        return 'old', None
    state, days_left, _ = _validity(permit, _is_effective_active_permit(permit, today), today)
    return state, days_left


def _view_url(permit):
    if permit.permit_type == 'pest_control':
        return reverse('pest_control_permit_view', kwargs={'id': permit.id})
    return reverse(_permit_detail_url_name(permit.permit_type), kwargs={'id': permit.id})


def _build_rows(permits, today):
    seen = set()
    rows = []
    for permit in permits:
        key = (permit.company_id, permit.permit_type)
        state, days_left = _state_of(permit, key not in seen, today)
        seen.add(key)
        if state not in STATE_PILLS:
            continue  # still in use: not archived
        print_url = PRINT_URL_BY_TYPE[permit.permit_type]
        rows.append({
            'permit': permit,
            'kind': permit.permit_type,
            'kind_label': LABEL_BY_TYPE[permit.permit_type],
            'state': state,
            'state_label': STATE_PILLS[state],
            'days_left': days_left,
            'days_ago': -days_left if days_left is not None and days_left < 0 else None,
            'view_url': _view_url(permit),
            'print_url': reverse(print_url, args=[permit.id]),
        })
    return rows


def _matches_search(row, query):
    permit = row['permit']
    company = permit.company
    haystack = ' '.join(filter(None, (
        company.name if company else '', company.number if company else '', permit.permit_no,
    ))).lower()
    return query.lower() in haystack


def _query_string(params, **overrides):
    """The current filters as a query string, with some changed or dropped."""
    merged = {**params, **overrides}
    return urlencode({k: v for k, v in merged.items() if v})


@login_required
def permit_archive(request):
    today = timezone.localdate()
    state = request.GET.get('state', '')
    kind = request.GET.get('type', '')
    query = (request.GET.get('q') or '').strip()[:SEARCH_MAX_LENGTH]
    if state not in STATE_PILLS:
        state = ''
    if kind not in ARCHIVE_TYPES:
        kind = ''

    rows = _build_rows(_issued_permits(), today)
    if kind:
        rows = [r for r in rows if r['kind'] == kind]
    if query:
        rows = [r for r in rows if _matches_search(r, query)]

    counts = {key: 0 for key in STATE_PILLS}
    for row in rows:
        counts[row['state']] += 1
    if state:
        rows = [r for r in rows if r['state'] == state]

    params = {'state': state, 'type': kind, 'q': query}
    chips = [{'key': '', 'label': 'الكل', 'count': sum(counts.values()),
              'url': '?' + _query_string(params, state='', page='')}]
    chips += [
        {'key': key, 'label': label, 'count': counts[key],
         'url': '?' + _query_string(params, state=key, page='')}
        for key, label, _ in ARCHIVE_STATES
        if counts[key] or key == state or key != 'cancelled'
    ]
    page = Paginator(rows, ARCHIVE_PAGE_SIZE).get_page(request.GET.get('page'))
    return render(request, 'hcsd/permit_archive.html', {
        'page': page,
        'chips': chips,
        'state': state,
        'kind': kind,
        'query': query,
        'types': [(t, LABEL_BY_TYPE[t]) for t in ARCHIVE_TYPES],
        'page_params': _query_string(params),
        'is_filtered': bool(state or kind or query),
    })
