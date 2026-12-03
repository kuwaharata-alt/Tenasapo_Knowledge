"""Fiscal display integration using only the CI test database and real templates."""

from datetime import date
import re
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from . import views
from .models import KnowledgeArticle, TipsArticle, UserProfile


class SummaryFiscalPeriodTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user('fiscal-staff', is_staff=True)
        cls.member = get_user_model().objects.create_user('fiscal-member')
        group, _ = Group.objects.get_or_create(name=views.CONTRIBUTOR_GROUP_NAME)
        cls.member.groups.add(group)
        UserProfile.objects.create(user=cls.member, display_name='期別集計', uid='009999')
        for month in ('2026-03', '2026-04', '2027-03', '2027-04', '2028-03', '2028-04'):
            for model in (KnowledgeArticle, TipsArticle):
                post = model.objects.create(title='期別投稿', body='本文', created_by=cls.member,
                                            visible_to_customer=True,
                                            is_approved=model is KnowledgeArticle)
                model.objects.filter(pk=post.pk).update(created_at=month + '-05T12:00:00+09:00')

    def setUp(self):
        self.client.force_login(self.staff)
        self.enterContext(patch.object(views, 'should_force_password_change', return_value=False))
        self.enterContext(patch.object(views.timezone, 'localdate', return_value=date(2028, 4, 12)))

    def monthly_details(self, response):
        html = response.content.decode()
        return [html.split(f'id="monthly-breakdown-{key}"', 1)[1].split('</script>', 1)[0]
                for key in ('total', '1')]

    def test_duplicate_panels_removed_and_independent_scope_is_explicit(self):
        for empty in (False, True):
            if empty:
                KnowledgeArticle.objects.all().delete()
                TipsArticle.objects.all().delete()
            for period in ('current', 'previous', 'all', ''):
                with self.subTest(empty=empty, period=period):
                    response = self.client.get(reverse('summary'), {'period': period})
                    self.assertNotContains(response, '表示期間の投稿・承認状況')
                    self.assertNotContains(response, '当月実績（表示期間とは別）')
                    self.assertContains(response, '期別・月別内訳', count=6)  # heading, help, ARIA
                    for detail in self.monthly_details(response):
                        self.assertIn('上部の表示期間フィルターとは独立', detail)
                        self.assertIn('未来日付を含む', detail)
                        self.assertIn('data-default-month="all"', detail)
                        self.assertIn('data-current-month="2028-04"', detail)

    def test_explicit_scope_matches_filter_cutoffs_and_unbounded_all_data(self):
        # Local midnight belongs to April, even though its stored UTC date is March.
        for at in ('2028-04-01T00:00:00+09:00', '2028-04-12T23:59:59+09:00',
                   '2028-04-13T00:00:00+09:00'):
            article = KnowledgeArticle.objects.create(
                title='期間境界', body='本文', created_by=self.member, visible_to_customer=True)
            KnowledgeArticle.objects.filter(pk=article.pk).update(created_at=at)
        for period, start, end, total, text in (
            ('current', date(2028, 4, 1), date(2028, 4, 12), 4, '2028/04/01〜2028/04/12の投稿実績'),
            ('previous', date(2028, 3, 1), date(2028, 3, 31), 2, '2028/03/01〜2028/03/31の投稿実績'),
            ('all', None, None, 15, '全期間（開始制限なし・終了制限なし）'),
            ('invalid', None, None, 15, '全期間（開始制限なし・終了制限なし）'),
        ):
            with self.subTest(period=period):
                response = self.client.get(reverse('summary'), {'period': period})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context['summary_period_start'], start)
                self.assertEqual(response.context['summary_period_end'], end)
                self.assertEqual(response.context['summary_as_of'], date(2028, 4, 12))
                self.assertContains(response, text)
                self.assertContains(response, '集計基準日：2028/04/12')
                self.assertEqual(response.context['summary_totals']['post_count_total'], total)
                self.assertEqual(response.context['summary_totals']['current_month_post_count_total'], 4)
                # The lower widget includes future rows like existing all scope;
                # upper current still stops at today, and no global counts change.
                fiscal = response.context['summary_totals']['fiscal_monthly_totals']
                self.assertEqual(sum(row['post_count_total'] for row in fiscal), 15)
                if start:
                    months = response.context['summary_totals']['monthly_totals']
                    self.assertEqual([row['month'] for row in months], [start.strftime('%Y-%m')])
                    self.assertEqual(months[0]['post_count_total'], total)
                else:
                    self.assertContains(response, '実データ：2026/03/05〜2028/04/13')

    def test_existing_filters_keep_counts_but_fiscal_scope_is_independent(self):
        for period, labels, selected, total, months in (
            ('all', ['47期', '46期', '45期', '44期'], '2026', 12,
             ['2028-04', '2028-03', '2027-04', '2027-03', '2026-04', '2026-03']),
            ('current', ['47期', '46期', '45期', '44期'], '2026', 2, ['2028-04']),
            ('previous', ['47期', '46期', '45期', '44期'], '2026', 2, ['2028-03']),
        ):
            with self.subTest(period=period):
                response = self.client.get(reverse('summary'), {'period': period})
                self.assertEqual(response.status_code, 200)
                for stats in (response.context['summary_totals'], response.context['member_summaries'][0]):
                    self.assertEqual(stats['post_count_total'], total)
                    self.assertEqual(stats['approved_count_total'], total // 2)
                    self.assertEqual([row['month'] for row in stats['monthly_totals']], months)
                    self.assertEqual(sum(row['post_count_total'] for row in stats['fiscal_monthly_totals']), 12)
                    self.assertEqual(sum(row['approved_count_total'] for row in stats['fiscal_monthly_totals']), 6)
                for detail in self.monthly_details(response):
                    self.assertEqual(re.findall(r'class="summary-fiscal-label">(\d+期)</span>', detail), labels)
                    buttons = re.findall(r'<button\b[^>]*role="tab"[^>]*>(.*?)</button>', detail, re.S)
                    self.assertEqual(buttons, [f'<span class="summary-fiscal-label">{label}</span>'
                                               for label in labels])
                    self.assertEqual(detail.count('aria-selected="true"'), 1)
                    self.assertIn(f'-{selected}" aria-selected="true" tabindex="0"', detail)
                    for label in labels:
                        year = int(label[:-1]) + 1981
                        pane = re.search(
                            rf'id="fiscal-panel-[^"]+-{year}"[^>]*>.*?'
                            r'<p class="summary-fiscal-range small text-muted mb-2">([^<]+)</p>',
                            detail, re.S,
                        )
                        self.assertIsNotNone(pane)
                        self.assertEqual(pane.group(1), f'{label}の期間：{year}/4/1～{year + 1}/3/31')
                    self.assertIn('上部の表示期間フィルターとは独立', detail)
                    self.assertEqual(detail.count('class="text-nowrap summary-month-label"'), 12 * len(labels))
                    # Every paired month has posting counts followed by approvals.
                    rows = re.findall(r'<tr class="summary-month-(?:start|approved)">(.*?)</tr>',
                                      detail, re.S)
                    counts = [[int(value) for value in re.findall(r'data-count="(\d+)"', row)]
                              for row in rows]
                    self.assertEqual(sum(row[0] for row in counts[::2]), 12)
                    self.assertEqual(sum(row[0] for row in counts[1::2]), 6)
                    self.assertTrue(all(row[1] == row[2] for row in counts[::2]))
                    self.assertTrue(all(row[2] == 0 for row in counts[1::2]))

    def test_empty_data_has_fixed_default_and_current_year_twelve_zero_months_each(self):
        KnowledgeArticle.objects.all().delete()
        TipsArticle.objects.all().delete()
        for period, label, first, last in (
            ('all', '47期', '2028-04', '2029-03'),
            ('current', '47期', '2028-04', '2029-03'),
            ('previous', '47期', '2028-04', '2029-03'),
        ):
            with self.subTest(period=period):
                response = self.client.get(reverse('summary'), {'period': period})
                self.assertIsNone(response.context['summary_data_start'])
                self.assertIsNone(response.context['summary_data_end'])
                if period == 'all':
                    self.assertContains(response, '全期間（開始制限なし・終了制限なし）／実データなし')
                for detail in self.monthly_details(response):
                    self.assertEqual(re.findall(r'class="summary-fiscal-label">(\d+期)</span>', detail), [label, '45期'])
                    self.assertIn('-2026" aria-selected="true" tabindex="0"', detail)
                    months = re.findall(r'class="text-nowrap summary-month-label">([^<]+)</th>', detail)
                    self.assertEqual(len(months), 24)
                    self.assertEqual((months[0], months[11]), (first, last))
                    self.assertEqual((months[12], months[-1]), ('2026-04', '2027-03'))
                    self.assertEqual(re.findall(r'data-count="(\d+)"', detail), ['0'] * 144)
                    footers = re.findall(r'<tfoot\b.*?</tfoot>', detail, re.S)
                    self.assertEqual(len(footers), 2)
                    for footer in footers:
                        self.assertEqual(re.findall(r'<td class="text-end">(\d+)</td>', footer), ['0'] * 6)

    def test_widget_renders_separate_presets_and_preselected_month_toggles(self):
        response = self.client.get(reverse('summary'), {'period': 'previous'})
        for detail in self.monthly_details(response):
            self.assertIn('JavaScriptが無効のため、各期の年間・全12か月を表示', detail)
            self.assertIn('月は複数選択できます。選択中の月を押すと解除', detail)
            for label, panel in re.findall(
                r'<div class="summary-half-panel"[^>]*data-fiscal-label="(\d+期)"[^>]*>(.*?)</table>',
                detail, re.S,
            ):
                with self.subTest(label=label):
                    preset_group = re.search(r'<div class="summary-period-filters"[^>]*>(.*?)</div>', panel, re.S)
                    month_group = re.search(r'<div class="summary-month-filters"[^>]*>(.*?)</div>', panel, re.S)
                    self.assertIsNotNone(preset_group)
                    self.assertIsNotNone(month_group)
                    self.assertLess(preset_group.end(), month_group.start())
                    self.assertEqual(re.findall(r'>([^<>]+)</button>', preset_group.group(1)),
                                     ['年間', '上半期', '下半期'])
                    self.assertEqual(re.findall(r'>([^<>]+)</button>', month_group.group(1)),
                                     ['当月'] + [f'{month}月' for month in (*range(4, 13), 1, 2, 3)])
                    self.assertEqual(preset_group.group(1).count('aria-pressed="true"'), 1)
                    self.assertEqual(month_group.group(1).count('aria-pressed="true"'), 12)
                    self.assertEqual(month_group.group(1).count('aria-pressed="false"'), 1)
                    self.assertIn('aria-live="polite"', panel)
                    self.assertEqual(panel.count('data-half="first"'), 6)
                    self.assertEqual(panel.count('data-half="second"'), 6)
                    self.assertIn(f'選択期間：{label} 年間', panel)

    def test_scope_end_dates_include_leap_year_and_year_boundary(self):
        for today, period, start, end in (
            (date(2028, 3, 1), 'previous', date(2028, 2, 1), date(2028, 2, 29)),
            (date(2027, 1, 1), 'previous', date(2026, 12, 1), date(2026, 12, 31)),
            (date(2027, 1, 1), 'current', date(2027, 1, 1), date(2027, 1, 1)),
        ):
            with self.subTest(today=today, period=period), \
                 patch.object(views.timezone, 'localdate', return_value=today):
                response = self.client.get(reverse('summary'), {'period': period})
                self.assertEqual(response.context['summary_period_start'], start)
                self.assertEqual(response.context['summary_period_end'], end)
                self.assertContains(response, f'{start:%Y/%m/%d}〜{end:%Y/%m/%d}の投稿実績')

    def test_all_data_bounds_follow_member_and_visibility_filters_and_local_tip_dates(self):
        hidden = get_user_model().objects.create_user('fiscal-hidden')
        hidden.groups.add(Group.objects.get(name=views.CONTRIBUTOR_GROUP_NAME))
        UserProfile.objects.create(user=hidden, display_name='非表示', uid='009998',
                                   exclude_from_analysis=True)
        for owner, visible, at in (
            (hidden, True, '2020-01-01T00:00:00+09:00'),
            (self.staff, True, '2019-01-01T00:00:00+09:00'),
            (self.member, False, '2018-01-01T00:00:00+09:00'),
            (self.member, True, '2028-04-01T00:00:00+09:00'),
            (self.member, True, '2029-03-31T23:59:59+09:00'),
        ):
            tip = TipsArticle.objects.create(
                title='範囲の対象', body='本文', created_by=owner, visible_to_customer=visible,
                visible_to_systena=False)
            TipsArticle.objects.filter(pk=tip.pk).update(created_at=at)
        for include_hidden, earliest, total in (('0', date(2026, 3, 5), 14),
                                                ('1', date(2020, 1, 1), 15)):
            with self.subTest(include_hidden=include_hidden):
                response = self.client.get(reverse('summary'), {
                    'period': 'all', 'include_hidden': include_hidden, 'sort_by': 'post_count',
                })
                self.assertEqual(response.context['summary_data_start'], earliest)
                self.assertEqual(response.context['summary_data_end'], date(2029, 3, 31))
                self.assertContains(response, f'実データ：{earliest:%Y/%m/%d}〜2029/03/31')
                self.assertEqual(response.context['summary_totals']['post_count_total'], total)
                months = {row['month']: row for row in response.context['summary_totals']['monthly_totals']}
                self.assertEqual(months['2028-04']['post_count_total'], 3)
                self.assertEqual(months['2028-03']['post_count_total'], 2)
                self.assertEqual(months['2029-03']['post_count_total'], 1)

    def test_monthly_panels_open_without_expanding_outer_details_or_help(self):
        for period in ('all', 'current', 'previous'):
            with self.subTest(period=period):
                response = self.client.get(reverse('summary'), {'period': period})
                html = response.content.decode()
                panels = re.findall(r'<details([^>]*)>\s*<summary>(.*?)</summary>', html, re.S)
                current = [attrs for attrs, title in panels if '期別・月別内訳' in title]
                self.assertEqual(len(current), 2)  # Total and member use the same include.
                self.assertTrue(all(re.search(r'\bopen\b', attrs) for attrs in current))
                for key in ('summaryMonthly', 'memberMonthly1'):
                    self.assertContains(response, f'<tr class="collapse" id="{key}">')
                    self.assertContains(response, f'aria-expanded="false" aria-controls="{key}"')
                self.assertContains(response, '<details class="mt-2" id="summary-counting-help">')

    def test_annual_default_and_current_month_shortcut_ignore_previous_and_future_posts(self):
        for month in (1, 2, 3):
            with self.subTest(month=month), patch.object(
                views.timezone, 'localdate', return_value=date(2027, month, 12),
            ):
                response = self.client.get(reverse('summary'), {'period': 'previous'})
                for detail in self.monthly_details(response):
                    self.assertIn('data-default-month="all"', detail)
                    self.assertIn('data-current-month="2027-%02d"' % month, detail)
                    self.assertIn('-2026" aria-selected="true" tabindex="0"', detail)
                    self.assertIn('45期の期間：2026/4/1～2027/3/31', detail)

    def test_member_sum_visibility_saved_names_zero_members_and_query_budget(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        def query_count():
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(reverse('summary'), {'period': 'previous'})
                self.assertEqual(response.status_code, 200)
            return response, len(queries)

        _, baseline = query_count()
        group = Group.objects.get(name=views.CONTRIBUTOR_GROUP_NAME)
        for index in range(8):
            user = get_user_model().objects.create_user(f'fiscal-extra-{index}')
            user.groups.add(group)
            UserProfile.objects.create(user=user, display_name=f'追加{index}', uid=f'0080{index:02d}',
                                       exclude_from_analysis=index == 7)
            for model in (KnowledgeArticle, TipsArticle):
                for visible in (True, False):
                    post = model.objects.create(
                        title='クエリ検証', body='本文', created_by=user,
                        # Saved name wins, just as the upper table.
                        created_by_name='期別集計' if index == 0 else f'追加{index}',
                        visible_to_customer=visible, visible_to_systena=False,
                        is_approved=model is KnowledgeArticle,
                    )
                    model.objects.filter(pk=post.pk).update(created_at='2027-01-02T00:00:00+09:00')
        response, expanded = query_count()
        self.assertLessEqual(expanded, baseline + 2, 'no article/member dependent query growth')
        rows = response.context['member_summaries']
        self.assertEqual(len(rows), 8)
        zero = next(row for row in rows if row['name'] == '追加0')
        self.assertEqual(zero['fiscal_monthly_totals'], [])
        self.assertEqual(sum(row['post_count_total'] for row in response.context['summary_totals']['fiscal_monthly_totals']), 26)
        totals = {row['month']: row for row in response.context['summary_totals']['fiscal_monthly_totals']}
        for month, total in totals.items():
            for key in ('post_count_total', 'faq_post_count', 'tips_post_count',
                        'approved_count_total', 'faq_approved_count', 'tips_approved_count'):
                self.assertEqual(total[key], sum(
                    entry[key] for member in rows for entry in member['fiscal_monthly_totals']
                    if entry['month'] == month))
        shown = self.client.get(reverse('summary'), {'include_hidden': '1'})
        self.assertEqual(sum(row['post_count_total'] for row in shown.context['summary_totals']['fiscal_monthly_totals']), 28)

    def test_non_staff_cannot_read_analysis(self):
        self.client.force_login(self.member)
        with patch.object(views.SummaryView, 'get_context_data', side_effect=AssertionError('private')):
            response = self.client.get(reverse('summary'))
        self.assertIn(response.status_code, (302, 403))