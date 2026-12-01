"""Display-only fiscal calendar: April 2026 starts period 45."""

from datetime import date


def fiscal_start_year(day: date) -> int:
    return day.year if day.month >= 4 else day.year - 1


def fiscal_year_number(day: date) -> int:
    return fiscal_start_year(day) - 2026 + 45


def fiscal_half_label(day: date) -> str:
    half = '上期' if 4 <= day.month <= 9 else '下期'
    return f'{fiscal_year_number(day)}期{half}'


def format_half_year_period(start: date, end: date) -> str:
    return (f'{fiscal_half_label(start)}（'
            f'{start.year}/{start.month}/{start.day}～'
            f'{end.year}/{end.month}/{end.day}）')