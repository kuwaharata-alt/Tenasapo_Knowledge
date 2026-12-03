"""Monthly widget targets; never compare a team post count with one person's quota."""

from datetime import date

from .models import POSTING_QUOTA_START, PostingQuota
from .posting_quotas import quota_progress
from .templatetags.summary_extras import fiscal_years


def monthly_quota_status(row, target, *, before_start=False, members=None):
    """Pure presentation data. Team achievement requires each member's own minima."""
    is_team = members is not None
    member_count = len(members) if is_team else None

    def achievements(counts):
        return {
            'total': quota_progress(counts.get('faq_post_count', 0),
                                    counts.get('tips_post_count', 0), target)['achieved'],
            'faq': counts.get('faq_post_count', 0) >= target['faq'],
            'tips': counts.get('tips_post_count', 0) >= target['tips'],
        }

    applicable = not before_start and (not is_team or member_count > 0)
    results = [achievements(counts) for counts in (members if is_team else [row])] if applicable and target is not None else []
    cells = {}
    for kind in ('total', 'faq', 'tips'):
        achieved_count = sum(result[kind] for result in results)
        achieved = bool(results) and achieved_count == len(results)
        if not applicable:
            state, label = 'not_applicable', '対象外'
        elif target is None:
            state, label = 'unset', '目標未確定'
        else:
            state = 'achieved' if achieved else 'unachieved'
            label = ('全員達成' if is_team else '達成') if achieved else '未達成'
        cells[kind] = {
            'state': state, 'label': label, 'achieved': achieved,
            'target': target[kind] if target is not None else None,
            'alpha': target['alpha'] if target is not None and kind == 'total' else None,
            'is_team': is_team, 'member_count': member_count,
            'achieved_count': achieved_count,
            'percent': achieved_count / member_count * 100 if results and is_team else None,
            'reason': '2026年6月開始前' if before_start else '対象メンバーなし',
        }
    return cells


def attach_monthly_quota_rows(totals, members, today):
    """Called by the view once. Preserve sparse counts and fetch all widget quotas once.

    The registry has current visibility/group/name rules, not historical membership.
    Zero-post members remain in every month's denominator; duplicate display names
    are already merged by SummaryView.member_registry, exactly like the post counts.
    """
    stats_list = [totals, *members]
    for stats in stats_list:
        stats['fiscal_monthly_rows'] = [
            row for year in fiscal_years(stats['fiscal_monthly_totals'], today)
            for row in year['months']
        ]
    months = {date.fromisoformat(row['month'] + '-01')
              for stats in stats_list for row in stats['fiscal_monthly_rows']}
    targets = {
        quota.effective_month.strftime('%Y-%m'): {
            'faq': quota.faq_count, 'tips': quota.tips_count, 'alpha': quota.alpha_count,
            'total': quota.faq_count + quota.tips_count + quota.alpha_count,
        }
        for quota in PostingQuota.objects.filter(effective_month__in=months)
    }
    counts_by_member = [{row['month']: row for row in member['fiscal_monthly_totals']}
                        for member in members]
    for stats in stats_list:
        for row in stats['fiscal_monthly_rows']:
            month = row['month']
            row['monthly_quota'] = monthly_quota_status(
                row, targets.get(month),
                before_start=date.fromisoformat(month + '-01') < POSTING_QUOTA_START,
                members=[counts.get(month, {}) for counts in counts_by_member] if stats is totals else None,
            )