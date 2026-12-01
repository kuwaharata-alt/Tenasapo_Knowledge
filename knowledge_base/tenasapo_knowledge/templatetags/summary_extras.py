"""Display-only fiscal grouping for independent full-scope monthly widgets."""

from calendar import monthrange
from datetime import date

from django import template

from ..fiscal_periods import fiscal_start_year, fiscal_year_number, format_half_year_period

register = template.Library()
COUNT_KEYS = (
    'post_count_total', 'faq_post_count', 'tips_post_count',
    'approved_count_total', 'faq_approved_count', 'tips_approved_count',
)
DEFAULT_FISCAL_START_YEAR = 2026  # Requested fixed initial display: period 45.


@register.filter
def fiscal_years(months, target_month=None):
    """Keep period 45 annual by default and supply the actual current shortcut."""
    by_month = {row['month']: row for row in (months or [])}
    anchor = target_month if isinstance(target_month, date) else date.today()
    anchor_year = fiscal_start_year(anchor)
    years = {fiscal_start_year(date.fromisoformat(key + '-01')) for key in by_month}
    years.update((DEFAULT_FISCAL_START_YEAR, anchor_year))
    result = []
    for year in sorted(years, reverse=True):
        rows = []
        for offset in range(12):
            month = (offset + 3) % 12 + 1
            month_year = year if month >= 4 else year + 1
            key = f'{month_year:04d}-{month:02d}'
            row = {
                'month': key,
                'month_label': f'{month}月',
                'start': date(month_year, month, 1),
                'end': date(month_year, month, monthrange(month_year, month)[1]),
                **dict.fromkeys(COUNT_KEYS, 0),
            }
            row.update(by_month.get(key, {}))
            rows.append(row)
        result.append({'key': str(year), 'label': f'{fiscal_year_number(date(year, 4, 1))}期',
                       'start': date(year, 4, 1), 'end': date(year + 1, 3, 31),
                       'active': year == DEFAULT_FISCAL_START_YEAR, 'months': rows,
                       'periods': [
                           {'key': key, 'label': label, 'start': rows[first]['start'],
                            'end': rows[last]['end']}
                           for key, label, first, last in (
                               ('all', '年間', 0, 11), ('first', '上半期', 0, 5),
                               ('second', '下半期', 6, 11))
                       ],
                       'default_month': 'all',
                       'current_year': str(anchor_year), 'current_month': anchor.strftime('%Y-%m'),
                       'totals': {key: sum(row[key] for row in rows) for key in COUNT_KEYS}})
    return result


@register.filter
def fiscal_half_period(start, end):
    return format_half_year_period(start, end)