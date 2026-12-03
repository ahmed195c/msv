"""
Excel layout primitives for the field-work comparison report: page
setup, title band, KPI cards, two-level comparison tables and bar charts.

A comparison table has, from right to left (sheets are RTL):
    labels | one value column per month | (difference, % change) per
    comparison month | optional extra columns (e.g. quantities)
Values are written as real numbers with number formats, so Excel can
sort, sum and chart them.
"""

from openpyxl.chart import BarChart, Reference, Series
from openpyxl.formatting.rule import DataBarRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

FONT_NAME = 'Arial'
NAVY = '1F3864'
NAVY_2 = '2F5597'
INK = '262626'
MUTED = '7F7F7F'
LINE = 'D9DEE7'
BAND = 'F5F7FA'
SELECTED = 'E8F0FB'
CARD = 'F3F6FA'
UP = 'C0392B'
DOWN = '1E8449'
SERIES_COLORS = ['1F3864', '8FAADC', 'F4B183']

FMT = {
    'count': ('#,##0', '+#,##0;-#,##0;0'),
    'days': ('0.0', '+0.0;-0.0;0'),
    'rate': ('0.0%', '+0.0" نقطة";-0.0" نقطة";0'),
}
PCT_FMT = '"▲ "0.0%;"▼ "0.0%;0.0%'

_thin = Side(style='thin', color=LINE)
BORDER = Border(left=_thin, right=_thin, top=_thin, bottom=_thin)
RIGHT = Alignment(horizontal='right', vertical='center', wrap_text=True, readingOrder=2)
CENTER = Alignment(horizontal='center', vertical='center', wrap_text=True, readingOrder=2)


def font(size=10, bold=False, color=INK):
    return Font(name=FONT_NAME, size=size, bold=bold, color=color)


def fill(color):
    return PatternFill('solid', fgColor=color)


def setup_sheet(wb, title, widths):
    ws = wb.create_sheet(title=title)
    ws.sheet_view.rightToLeft = True
    ws.sheet_view.showGridLines = False
    ws.page_setup.orientation = 'landscape'
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    for idx, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width
    return ws


def title_band(ws, title, subtitle, n_cols):
    """Rows 1-2: navy title band and grey subtitle. Returns the next free row."""
    for row, text, style, height in (
        (1, title, font(16, True, 'FFFFFF'), 36),
        (2, subtitle, font(10, color=MUTED), 22),
    ):
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=n_cols)
        cell = ws.cell(row=row, column=1, value=text)
        cell.font, cell.alignment = style, RIGHT
        ws.row_dimensions[row].height = height
    for col in range(1, n_cols + 1):
        ws.cell(row=1, column=col).fill = fill(NAVY)
    return 4


def kpi_cards(ws, row, cards):
    """cards: [(label, value, number_format, change_text)]. One card per
    column, three rows tall. Returns the next free row."""
    for col, (label, value, number_format, change) in enumerate(cards, start=1):
        rows = (
            (label, font(10, color=MUTED), None),
            ('—' if value is None else value, font(20, True, NAVY), number_format),
            (change, font(9, True, NAVY_2), None),
        )
        for offset, (val, style, fmt) in enumerate(rows):
            cell = ws.cell(row=row + offset, column=col, value=val)
            cell.font, cell.alignment, cell.fill = style, CENTER, fill(CARD)
            if fmt:
                cell.number_format = fmt
            side = Side(style='medium', color=NAVY) if offset == 0 else None
            cell.border = Border(top=side, left=_thin, right=_thin,
                                 bottom=_thin if offset == 2 else None)
    ws.row_dimensions[row + 1].height = 34
    ws.row_dimensions[row + 2].height = 20
    return row + 4


def change_text(current, previous, kind, against):
    """'▲ 20.6% عن أكتوبر 2026' for a KPI card (points for rates)."""
    if current is None or previous is None:
        return '—'

    if kind == 'rate':
        diff = round((current - previous) * 100, 1)
        text = f'{abs(diff)} نقطة'
    elif previous:
        diff = round((current - previous) * 100 / previous, 1)
        text = f'{abs(diff)}%'
    else:
        return 'جديد' if current else '—'
    arrow = '▲' if diff > 0 else '▼' if diff < 0 else '•'
    return f'{arrow} {text} عن {against}'


def section_title(ws, row, text, n_cols):
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=n_cols)
    cell = ws.cell(row=row, column=1, value=text)
    cell.font, cell.alignment = font(12, True, NAVY), RIGHT
    for col in range(1, n_cols + 1):
        ws.cell(row=row, column=col).border = Border(bottom=Side(style='medium', color=NAVY))
    ws.row_dimensions[row].height = 24


def table_width(n_labels, n_periods, n_extra=0, share=False):
    return n_labels + n_periods + 2 * (n_periods - 1) + n_extra + int(share)


def _has_share(spec):
    """Single-month tables replace the change columns with each row's
    share of the month's orders (spec['share_total'])."""
    return len(spec['periods']) == 1 and bool(spec.get('share_total'))


def _header(ws, row, col, text, color, span_cols=1, span_rows=1):
    if span_cols > 1 or span_rows > 1:
        ws.merge_cells(start_row=row, start_column=col,
                       end_row=row + span_rows - 1, end_column=col + span_cols - 1)
    for r in range(row, row + span_rows):
        for c in range(col, col + span_cols):
            cell = ws.cell(row=r, column=c)
            cell.fill, cell.border = fill(color), BORDER
    cell = ws.cell(row=row, column=col, value=text)
    cell.font, cell.alignment = font(10, True, 'FFFFFF'), CENTER


def _table_headers(ws, row, spec):
    """Two header rows: groups on top, month names / الفرق / النسبة below."""
    periods, labels = spec['periods'], spec['label_headers']
    for col, text in enumerate(labels, start=1):
        _header(ws, row, col, text, NAVY, span_rows=2)
    col = len(labels) + 1
    _header(ws, row, col, spec.get('value_name', 'العدد'), NAVY, span_cols=len(periods))
    for i, p in enumerate(periods):
        _header(ws, row + 1, col + i, p['label'], NAVY_2)
    col += len(periods)
    if _has_share(spec):
        _header(ws, row, col, 'النسبة من إجمالي الطلبات', NAVY, span_rows=2)
        col += 1
    for p in periods[1:]:
        _header(ws, row, col, f'التغير عن {p["label"]}', NAVY, span_cols=2)
        _header(ws, row + 1, col, 'الفرق', NAVY_2)
        _header(ws, row + 1, col + 1, 'النسبة', NAVY_2)
        col += 2
    extra = spec.get('extra')
    if extra:
        _header(ws, row, col, extra['title'], NAVY, span_cols=len(extra['headers']))
        for i, text in enumerate(extra['headers']):
            _header(ws, row + 1, col + i, text, NAVY_2)
    ws.row_dimensions[row].height = 22
    ws.row_dimensions[row + 1].height = 30


def _data_cell(ws, row, col, value, band, number_format=None, style=None, align=CENTER):
    cell = ws.cell(row=row, column=col, value=value)
    cell.font, cell.alignment, cell.border = style or font(), align, BORDER
    if band:
        cell.fill = band
    if number_format and isinstance(value, (int, float)):
        cell.number_format = number_format
    return cell


def _change_cells(ws, row, col, current, base, kind, band, colored):
    """Write الفرق and النسبة for one comparison month."""
    value_fmt, diff_fmt = FMT[kind]
    if current is None or base is None:
        diff, pct = None, None
    elif kind == 'rate':
        diff, pct = round((current - base) * 100, 1), None
    else:
        diff = current - base
        pct = (diff / base) if base else None
    style = font()
    if colored and diff:
        style = font(10, True, UP if diff > 0 else DOWN)
    _data_cell(ws, row, col, '—' if diff is None else diff, band, diff_fmt, style)
    if pct is None:
        pct_text = 'جديد' if (kind != 'rate' and base == 0 and current) else '—'
        _data_cell(ws, row, col + 1, pct_text, band, style=style)
    else:
        _data_cell(ws, row, col + 1, round(pct, 4), band, PCT_FMT, style)


def write_table(ws, row, spec):
    """spec: title, label_headers, periods, rows=[{'labels', 'values',
    'kind'?, 'extra'?}], value_name?, extra?={'title','headers'},
    colored?, data_bar?, share_total? (single month only). Returns (next_row, first_data_row, last_data_row)."""
    periods, n_labels = spec['periods'], len(spec['label_headers'])
    n_extra = len(spec['extra']['headers']) if spec.get('extra') else 0
    share = _has_share(spec)
    width = table_width(n_labels, len(periods), n_extra, share)
    section_title(ws, row, spec['title'], width)
    _table_headers(ws, row + 1, spec)
    first = row + 3
    if not spec['rows']:
        ws.cell(row=first, column=1, value='لا توجد بيانات لهذه الفترة').font = font(color=MUTED)
        return first + 3, first, first - 1
    for i, data in enumerate(spec['rows']):
        r, band = first + i, fill(BAND) if i % 2 else None
        kind = data.get('kind', 'count')
        for col, val in enumerate(data['labels'], start=1):
            _data_cell(ws, r, col, val, band, align=CENTER if isinstance(val, int) else RIGHT)
        col = n_labels + 1
        for j, val in enumerate(data['values']):
            _data_cell(ws, r, col + j, '—' if val is None else val,
                       fill(SELECTED) if j == 0 else band, FMT[kind][0], font(10, j == 0))
        col += len(periods)
        if share:
            val = data['values'][0]
            _data_cell(ws, r, col, round(val / spec['share_total'], 4)
                       if isinstance(val, (int, float)) else '—', band, '0.0%')
            col += 1
        for base in data['values'][1:]:
            _change_cells(ws, r, col, data['values'][0], base, kind, band, spec.get('colored'))
            col += 2
        for j, val in enumerate(data.get('extra', [])):
            _data_cell(ws, r, col + j, val, band)
        ws.row_dimensions[r].height = 20
    last = first + len(spec['rows']) - 1
    if spec.get('data_bar'):
        letter = get_column_letter(n_labels + 1)
        ws.conditional_formatting.add(f'{letter}{first}:{letter}{last}', DataBarRule(
            start_type='num', start_value=0, end_type='max', color='8FAADC'))
    return last + 3, first, last


def bar_chart(ws, anchor, title, label_col, first_col, titles, first_row, last_row,
              horizontal=True):
    """Clustered bar chart of rows first_row..last_row: one series per
    month column (first_col onwards), named by `titles`."""
    chart = BarChart()
    chart.type = 'bar' if horizontal else 'col'
    chart.grouping = 'clustered'
    chart.title = title
    chart.height = max(7.5, 1.0 * (last_row - first_row + 1) + 3) if horizontal else 8
    chart.width = 18
    chart.legend.position = 'b'
    for i, (name, color) in enumerate(zip(titles, SERIES_COLORS)):
        values = Reference(ws, min_col=first_col + i, min_row=first_row, max_row=last_row)
        series = Series(values, title=name)
        series.graphicalProperties.solidFill = color
        series.graphicalProperties.line.solidFill = color
        chart.series.append(series)
    chart.set_categories(Reference(ws, min_col=label_col, min_row=first_row, max_row=last_row))
    chart.x_axis.delete = False
    chart.y_axis.delete = False
    chart.y_axis.majorGridlines = None
    chart.x_axis.tickLblSkip = 1
    if horizontal:
        chart.x_axis.scaling.orientation = 'maxMin'
    ws.add_chart(chart, anchor)
