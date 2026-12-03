"""
Field-work monthly comparison report (Excel).

Same per-order sheets as the monthly report, plus analysis sheets:
summary KPIs, most-complained pests, most-used pesticides, areas,
supervisors and complaint sources. The chosen month is compared against a
comparison month the user picks (default: the month before), and against
the previous month too when the user picked a different comparison month.
With mode=single the same report covers one month only, and each table
shows every row's share of the month's orders instead of the changes.

URL: /field-work/export/comparison/?month=YYYY-MM&compare_month=YYYY-MM
     /field-work/export/comparison/?month=YYYY-MM&mode=single
"""

import collections
import datetime as _dt
import io
import re

from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import redirect
from django.utils import timezone
from openpyxl.utils import get_column_letter

from ..models import FieldWorkOrder
from . import field_work_comparison_xlsx as X
from .common import _can_admin, _can_data_entry
from .field_work import (
    _ACTIVE_INGREDIENTS, _FW_DANGEROUS_INFESTATION_GROUPS, _FW_TRULY_CLOSED,
    _MONTH_ABBR, _fw_write_orders_sheet, _sup_name,
)


TOP_PESTS = 15
TOP_PESTICIDES = 20
TOP_AREAS = 20
IN_PROGRESS_STATUSES = ('supervisor_assigned', 'order_received')

MONTH_NAMES_AR = [
    'يناير', 'فبراير', 'مارس', 'أبريل', 'مايو', 'يونيو',
    'يوليو', 'أغسطس', 'سبتمبر', 'أكتوبر', 'نوفمبر', 'ديسمبر',
]

# Complaint pest names arrive in Arabic, English, with or without "ال",
# and sometimes misspelled ("بعوذ"). Map them onto one label per pest so
# "البعوض", "بعوض", "Mosquitoes" and "Mosquito Aedes" count together.
# Order matters: the first group whose keyword matches wins.
_PEST_CANONICAL = [
    ('النحل والدبابير',  ['نحل', 'دبور', 'دبابير', 'bee', 'wasp']),
    ('العناكب',          ['غير سام', 'non poisonous']),
    ('العناكب السامة',   ['عناكب السامة', 'عنكبوت سام', 'poisonous spider']),
    ('العناكب',          ['عنكب', 'عناكب', 'spider']),
    ('البعوض',           ['بعوض', 'بعوذ', 'mosquito']),
    ('الذباب',           ['ذباب', 'fly', 'flies']),
    ('الصراصير',         ['صرصور', 'صراصير', 'cockroach']),
    ('القوارض',          ['قوارض', 'جرذ', 'فأر', 'فئران', 'rodent', 'rat', 'mouse', 'mice']),
    ('النمل الأبيض',     ['نمل الأبيض', 'نمل ابيض', 'أرضة', 'termite']),
    ('النمل',            ['نمل', 'ant']),
    ('السحالي',          ['سحال', 'سحلية', 'lizard']),
    ('الأفاعي',          ['أفاعي', 'افاعي', 'أفعى', 'افعى', 'ثعبان', 'ثعابين', 'snake']),
    ('العقارب',          ['عقرب', 'عقارب', 'scorpion']),
    ('البق',             ['بق', 'bed bug', 'bedbug']),
    ('البراغيث',         ['برغوث', 'براغيث', 'flea']),
]
_PEST_SPLIT_RE = re.compile(r'[,،/;\n]+')
_WORD_RE = re.compile(r'\w+')


# ---------------------------------------------------------------------------
# Periods
# ---------------------------------------------------------------------------

def _parse_month(value):
    """'YYYY-MM' → first day of that month, or None."""
    try:
        year, month = (int(part) for part in (value or '').strip().split('-')[:2])
        return _dt.date(year, month, 1)
    except (TypeError, ValueError):
        return None


def _shift_month(first_day, months):
    index = first_day.year * 12 + first_day.month - 1 + months
    return _dt.date(index // 12, index % 12 + 1, 1)


def _month_label(first_day):
    return f'{MONTH_NAMES_AR[first_day.month - 1]} {first_day.year}'


def _month_orders(first_day):
    """Orders of one month, grouped the same way as the monthly report:
    by request_date, falling back to the creation date."""
    last_day = _shift_month(first_day, 1) - _dt.timedelta(days=1)
    date_q = (
        Q(request_date__gte=first_day, request_date__lte=last_day)
        | Q(request_date__isnull=True,
            created_at__date__gte=first_day, created_at__date__lte=last_day)
    )
    return list(
        FieldWorkOrder.objects.filter(date_q)
        .select_related(
            'assigned_supervisor', 'assigned_supervisor__fw_supervisor_profile',
            'received_by', 'received_by__fw_supervisor_profile',
        )
        .order_by('request_date', 'created_at', 'pk')
    )


def _build_periods(month, compare_month=None):
    """[selected, comparison(, previous)] — each {'start', 'label', 'orders'}.
    Without a comparison month: just [selected]."""
    starts = [month]
    if compare_month:
        starts.append(compare_month)
        previous = _shift_month(month, -1)
        if previous not in starts:
            starts.append(previous)
    return [
        {'start': start, 'label': _month_label(start), 'orders': _month_orders(start)}
        for start in starts
    ]


# ---------------------------------------------------------------------------
# Counting
# ---------------------------------------------------------------------------

def _canonical_pest(raw_name):
    """Map a raw pest name onto its _PEST_CANONICAL label. Single-word
    keywords must start a word (after dropping Arabic "ال"), so "ant" does
    not match "plant"; multi-word keywords match anywhere."""
    name = raw_name.strip()
    lname = name.lower()
    words = [
        w[2:] if w.startswith('ال') and len(w) > 3 else w
        for w in _WORD_RE.findall(lname)
    ]
    for label, keywords in _PEST_CANONICAL:
        for kw in keywords:
            if (' ' in kw and kw in lname) or any(w.startswith(kw) for w in words):
                return label
    return name


def _order_pests(order):
    """Complained-about pests of an order (once each): the request's pest
    text, or the supervisor's spray entries when the request has none."""
    raw = [p for p in _PEST_SPLIT_RE.split(order.pest_types or '') if p.strip()]
    if not raw:
        raw = [str(p) for e in (order.spray_entries or []) for p in e.get('pests', []) if p]
    return {_canonical_pest(p) for p in raw if p.strip()}


def _to_number(value):
    try:
        return float(str(value).strip().replace(',', '.'))
    except (TypeError, ValueError):
        return None


def _pesticide_usage(orders):
    """{name: {'orders': n, 'qty': {unit: total}}} from the spray entries."""
    usage = collections.defaultdict(lambda: {'orders': 0, 'qty': collections.Counter()})
    for order in orders:
        seen = set()
        for entry in (order.spray_entries or []):
            for item in entry.get('pesticides', []):
                name = (item.get('name') or '').strip() if isinstance(item, dict) else ''
                if not name:
                    continue
                if name not in seen:
                    seen.add(name)
                    usage[name]['orders'] += 1
                qty = _to_number(item.get('qty'))
                if qty is not None:
                    usage[name]['qty'][(item.get('unit') or '').strip()] += qty
    return usage


def _avg_close_days(orders):
    days = [
        (o.close_date - o.request_date).days
        for o in orders
        if o.close_date and o.request_date and o.close_date >= o.request_date
    ]
    return round(sum(days) / len(days), 1) if days else None


def _summary_rows(orders):
    """[(label, value, kind)] — kind picks the number format and how the
    change is measured ('rate' changes are in percentage points)."""
    total = len(orders)
    completed = sum(o.status == 'completed' for o in orders)
    return [
        ('إجمالي الطلبات', total, 'count'),
        ('مكتمل', completed, 'count'),
        ('مغلق', sum(o.status in _FW_TRULY_CLOSED for o in orders), 'count'),
        ('مؤجل', sum(o.status == 'postponed_client' for o in orders), 'count'),
        ('قيد التنفيذ', sum(o.status in IN_PROGRESS_STATUSES for o in orders), 'count'),
        ('جديد (لم يُعيَّن)', sum(o.status == 'new' for o in orders), 'count'),
        ('نسبة الإنجاز', round(completed / total, 4) if total else 0, 'rate'),
        ('متوسط أيام الإغلاق', _avg_close_days(orders), 'days'),
        ('عدد المناطق', len({o.area or o.location for o in orders if o.area or o.location}), 'count'),
    ]


def _dangerous_counts(orders):
    counts = collections.Counter()
    for order in orders:
        names = ' '.join(_order_pests(order)).lower()
        for _key, label_ar, _en, keywords in _FW_DANGEROUS_INFESTATION_GROUPS:
            if any(kw.lower() in names for kw in keywords):
                counts[label_ar] += 1
    return counts


def _counter_by(orders, key_fn):
    return collections.Counter(key for key in map(key_fn, orders) if key)


def _supervisor_of(order):
    return (
        _sup_name(order.received_by) or _sup_name(order.assigned_supervisor)
        or order.supervisor_name or 'غير معيّن'
    )


# ---------------------------------------------------------------------------
# Sheets
# ---------------------------------------------------------------------------

REPORT_TITLE = 'تقرير الأداء الشهري — العمل الميداني'
SINGLE_REPORT_TITLE = 'التقرير الشهري التفصيلي — العمل الميداني'
CHART_ROWS = 10
STATUS_ROWS = slice(1, 6)  # مكتمل … جديد in _summary_rows


def _ranked(counters, limit):
    """Keys present in any counter, ranked by the selected month then the rest."""
    keys = set().union(*counters)
    ordered = sorted(keys, key=lambda k: tuple(-c.get(k, 0) for c in counters) + (str(k),))
    return ordered[:limit]


def _subtitle(periods, what=''):
    prefix = f'{what} · ' if what else ''
    period = periods[0]['label']
    if len(periods) > 1:
        period += ' مقارنة مع ' + '، '.join(p['label'] for p in periods[1:])
    return f'{prefix}{period} · صدر في {timezone.localdate():%d/%m/%Y}'


def _sheet(wb, title, periods, widths, what):
    ws = X.setup_sheet(wb, title, widths)
    report_title = REPORT_TITLE if len(periods) > 1 else SINGLE_REPORT_TITLE
    return ws, X.title_band(ws, report_title, _subtitle(periods, what), len(widths))


def _change_widths(n):
    """Columns after the month values: (الفرق, النسبة) per comparison
    month, or the single share-of-total column for a one-month report."""
    return [12, 13] * (n - 1) if n > 1 else [14]


def _share_total(periods):
    return len(periods[0]['orders'])


def _chart_beside(ws, width, row, title, label_col, first_col, periods, first, last,
                  horizontal=True):
    if last < first:
        return
    X.bar_chart(ws, f'{get_column_letter(width + 2)}{row}', title, label_col, first_col,
                [p['label'] for p in periods], first, min(last, first + CHART_ROWS - 1),
                horizontal=horizontal)


def _single_card_notes(summary):
    """Footer line of each KPI card in a one-month report (no comparison)."""
    total, completed = summary[0][1], summary[1][1]
    closed, postponed = summary[2][1], summary[3][1]
    share = f'{completed * 100 / total:.1f}% من الطلبات' if total else '—'
    return {
        0: f'{summary[8][1]} منطقة',
        1: share,
        6: f'مغلق {closed} · مؤجل {postponed}',
        7: 'من تاريخ الطلب إلى الإغلاق',
    }


def _write_summary_sheet(wb, periods):
    n = len(periods)
    width = max(X.table_width(1, n), 4)
    sheet_title = 'ملخص المقارنة' if n > 1 else 'الملخص'
    ws, row = _sheet(wb, sheet_title, periods, [30] + [22] * (width - 1), 'الملخص')
    per_period = [_summary_rows(p['orders']) for p in periods]
    sel = per_period[0]
    cards = []
    single_notes = _single_card_notes(sel)
    for idx in (0, 1, 6, 7):
        label, value, kind = sel[idx]
        change = (X.change_text(value, per_period[1][idx][1], kind, periods[1]['label'])
                  if n > 1 else single_notes[idx])
        cards.append((label, value, X.FMT[kind][0], change))
    row = X.kpi_cards(ws, row, cards)

    rows = [
        {'labels': [label], 'kind': kind, 'values': [pp[i][1] for pp in per_period]}
        for i, (label, _v, kind) in enumerate(sel)
    ]
    chart_row = row
    row, first, _last = X.write_table(ws, row, {
        'title': 'المؤشرات العامة', 'label_headers': ['المؤشر'], 'periods': periods, 'rows': rows,
    })
    _chart_beside(ws, width, chart_row, 'حالات الطلبات', 1, 2, periods,
                  first + STATUS_ROWS.start, first + STATUS_ROWS.stop - 1, horizontal=False)

    dangerous = [_dangerous_counts(p['orders']) for p in periods]
    rows = [{'labels': [g[1]], 'values': [c.get(g[1], 0) for c in dangerous]}
            for g in _FW_DANGEROUS_INFESTATION_GROUPS]
    rows.sort(key=lambda r: -r['values'][0])
    X.write_table(ws, row, {
        'title': 'الآفات الخطرة الناقلة للأمراض', 'label_headers': ['الفئة'],
        'value_name': 'عدد الطلبات', 'periods': periods, 'rows': rows, 'colored': True,
        'share_total': _share_total(periods),
    })


def _pest_counters(periods):
    counters, top_area = [], collections.defaultdict(collections.Counter)
    for idx, p in enumerate(periods):
        counter = collections.Counter()
        for order in p['orders']:
            for pest in _order_pests(order):
                counter[pest] += 1
                if idx == 0:
                    top_area[pest][order.area or order.location or '—'] += 1
        counters.append(counter)
    return counters, top_area


def _write_pests_sheet(wb, periods):
    n = len(periods)
    widths = [6, 24] + [15] * n + _change_widths(n) + [26]
    ws, row = _sheet(wb, 'الحشرات الأكثر شكوى', periods, widths, 'الحشرات الأكثر شكوى')
    counters, top_area = _pest_counters(periods)
    rows = [
        {'labels': [rank, pest], 'values': [c.get(pest, 0) for c in counters],
         'extra': [top_area[pest].most_common(1)[0][0] if top_area[pest] else '—']}
        for rank, pest in enumerate(_ranked(counters, TOP_PESTS), start=1)
    ]
    chart_row = row
    _next, first, last = X.write_table(ws, row, {
        'title': f'أكثر {TOP_PESTS} حشرة شكوى عليها', 'label_headers': ['#', 'نوع الحشرة'],
        'value_name': 'عدد الشكاوى', 'periods': periods, 'rows': rows,
        'extra': {'title': 'أكثر منطقة شكوى', 'headers': [periods[0]['label']]},
        'colored': True, 'data_bar': True, 'share_total': _share_total(periods),
    })
    _chart_beside(ws, len(widths), chart_row, f'أكثر {CHART_ROWS} حشرات شكوى', 2, 3,
                  periods, first, last)


def _format_qty(qty_by_unit):
    parts = [f'{round(v, 2):g} {unit}'.strip() for unit, v in sorted(qty_by_unit.items()) if v]
    return ' + '.join(parts) if parts else '—'


def _write_pesticides_sheet(wb, periods):
    n = len(periods)
    widths = [6, 24, 34] + [14] * n + _change_widths(n) + [16] * n
    ws, row = _sheet(wb, 'المبيدات الأكثر استعمالاً', periods, widths, 'المبيدات الأكثر استعمالاً')
    usage = [_pesticide_usage(p['orders']) for p in periods]
    counters = [collections.Counter({k: v['orders'] for k, v in u.items()}) for u in usage]
    rows = [
        {'labels': [rank, name, _ACTIVE_INGREDIENTS.get(name, '—')],
         'values': [c.get(name, 0) for c in counters],
         'extra': [_format_qty(u[name]['qty']) if name in u else '—' for u in usage]}
        for rank, name in enumerate(_ranked(counters, TOP_PESTICIDES), start=1)
    ]
    chart_row = row
    _next, first, last = X.write_table(ws, row, {
        'title': f'أكثر {TOP_PESTICIDES} مبيد استعمالاً',
        'label_headers': ['#', 'اسم المبيد', 'المادة الفعالة'],
        'value_name': 'عدد الطلبات', 'periods': periods, 'rows': rows, 'data_bar': True,
        'extra': {'title': 'الكمية المستخدمة', 'headers': [p['label'] for p in periods]},
        'share_total': _share_total(periods),
    })
    _chart_beside(ws, len(widths), chart_row, f'أكثر {CHART_ROWS} مبيدات استعمالاً', 2, 4,
                  periods, first, last)


def _write_breakdown_sheet(wb, periods):
    n = len(periods)
    widths = [32] + [15] * n + _change_widths(n)
    ws, row = _sheet(wb, 'المناطق والمراقبين', periods, widths, 'المناطق والمراقبين')
    sections = [
        (f'أكثر {TOP_AREAS} منطقة طلبات', 'المنطقة', lambda o: o.area or o.location, TOP_AREAS),
        ('الطلبات حسب المراقب', 'المراقب', _supervisor_of, None),
        ('الطلبات المكتملة حسب المراقب', 'المراقب',
         lambda o: _supervisor_of(o) if o.status == 'completed' else None, None),
        ('الطلبات حسب مصدر الشكوى', 'مصدر الشكوى',
         lambda o: o.get_complaint_source_display() or 'غير محدد', None),
    ]
    for title, label, key_fn, limit in sections:
        counters = [_counter_by(p['orders'], key_fn) for p in periods]
        rows = [{'labels': [k], 'values': [c.get(k, 0) for c in counters]}
                for k in _ranked(counters, limit)]
        row, _first, _last = X.write_table(ws, row, {
            'title': title, 'label_headers': [label], 'value_name': 'عدد الطلبات',
            'periods': periods, 'rows': rows, 'data_bar': True,
            'share_total': _share_total(periods),
        })


def _build_workbook(periods):
    import openpyxl
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    _write_summary_sheet(wb, periods)
    _write_pests_sheet(wb, periods)
    _write_pesticides_sheet(wb, periods)
    _write_breakdown_sheet(wb, periods)
    for p in periods:
        start = p['start']
        ws = wb.create_sheet(title=f'{_MONTH_ABBR[start.month - 1]} - {str(start.year)[-2:]}')
        _fw_write_orders_sheet(ws, p['orders'])
    return wb


@login_required
def field_work_comparison_excel(request):
    if not (_can_admin(request.user) or _can_data_entry(request.user)):
        return redirect('field_work_list')

    today = timezone.localdate()
    month = _parse_month(request.GET.get('month')) or today.replace(day=1)
    if request.GET.get('mode') == 'single':
        compare_month = None
        filename = f'FieldWork_Month_{month:%Y-%m}.xlsx'
    else:
        compare_month = _parse_month(request.GET.get('compare_month'))
        if not compare_month or compare_month == month:
            compare_month = _shift_month(month, -1)
        filename = f'FieldWork_Performance_{month:%Y-%m}_vs_{compare_month:%Y-%m}.xlsx'

    wb = _build_workbook(_build_periods(month, compare_month))

    buf = io.BytesIO()
    wb.save(buf)
    response = HttpResponse(
        buf.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response
