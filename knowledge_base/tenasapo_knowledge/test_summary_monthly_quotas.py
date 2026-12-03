"""Monthly quota regression: CI in-memory DB only, no notification execution."""

from datetime import date
import re
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from . import views
from .models import KnowledgeArticle, PostingQuota, TipsArticle, UserProfile
from .summary_monthly_quotas import attach_monthly_quota_rows, monthly_quota_status
from .templatetags.summary_extras import fiscal_years


class MonthlyQuotaStatusTests(SimpleTestCase):
    target = {'faq': 2, 'tips': 3, 'alpha': 1, 'total': 6}

    def status(self, faq, tips, target=None):
        return monthly_quota_status(
            {'faq_post_count': faq, 'tips_post_count': tips},
            self.target if target is None else target,
        )

    def test_below_equal_above_each_target(self):
        for kind, counts in (
            ('faq', ((1, 0), (2, 0), (3, 0))),
            ('tips', ((0, 2), (0, 3), (0, 4))),
            ('total', ((2, 3), (3, 3), (4, 3))),
        ):
            for (faq, tips), achieved in zip(counts, (False, True, True)):
                with self.subTest(kind=kind, faq=faq, tips=tips):
                    status = self.status(faq, tips)[kind]
                    self.assertEqual(status['achieved'], achieved)
                    self.assertEqual(status['label'], '達成' if achieved else '未達成')
                    self.assertEqual(status['target'], self.target[kind])

    def test_independent_minima_alpha_and_no_approval_comparison(self):
        for faq, tips, expected in ((2, 3, (False, True, True)),
                                    (6, 0, (False, True, False)),
                                    (0, 6, (False, False, True)),
                                    (2, 4, (True, True, True))):
            with self.subTest(faq=faq, tips=tips):
                cells = self.status(faq, tips)
                self.assertEqual(tuple(cells[kind]['achieved'] for kind in ('total', 'faq', 'tips')), expected)
        cells = monthly_quota_status({'approved_count_total': 100}, self.target)
        self.assertTrue(all(not cell['achieved'] for cell in cells.values()))

    def test_zero_unset_and_not_applicable_are_distinct(self):
        zero = dict.fromkeys(('faq', 'tips', 'alpha', 'total'), 0)
        for actual in (0, 10):
            self.assertTrue(all(cell['achieved'] for cell in self.status(actual, actual, zero).values()))
        for kwargs, expected in (({}, 'unset'), ({'before_start': True}, 'not_applicable'),
                                  ({'members': []}, 'not_applicable')):
            cells = monthly_quota_status({}, None, **kwargs)
            self.assertTrue(all(cell['state'] == expected for cell in cells.values()))
            self.assertTrue(all(cell['target'] is None for cell in cells.values()))

    def test_team_rate_cannot_be_filled_by_someone_elses_excess(self):
        counts = [{'faq_post_count': 100, 'tips_post_count': 100}, {}]
        cells = monthly_quota_status(counts[0], self.target, members=counts)
        for cell in cells.values():
            self.assertEqual((cell['achieved_count'], cell['member_count'], cell['percent']), (1, 2, 50))
            self.assertEqual(cell['label'], '未達成')
        counts[1] = {'faq_post_count': 2, 'tips_post_count': 4}
        cells = monthly_quota_status({}, self.target, members=counts)
        self.assertTrue(all(cell['label'] == '全員達成' and cell['percent'] == 100 for cell in cells.values()))

    def test_team_total_faq_and_tips_rates_are_independent(self):
        counts = [{'faq_post_count': 2, 'tips_post_count': 3},
                  {'faq_post_count': 6, 'tips_post_count': 0}]
        cells = monthly_quota_status({}, self.target, members=counts)
        self.assertEqual([cells[kind]['percent'] for kind in ('total', 'faq', 'tips')], [0, 100, 50])
        self.assertEqual([cells[kind]['label'] for kind in ('total', 'faq', 'tips')], ['未達成', '全員達成', '未達成'])

    def test_display_filter_keeps_attached_status_without_database(self):
        row = dict(month='2026-06', monthly_quota=self.status(2, 4))
        year = next(year for year in fiscal_years([row], date(2026, 12, 2)) if year['key'] == '2026')
        self.assertEqual(year['months'][2]['monthly_quota'], row['monthly_quota'])

    @override_settings(USE_THOUSAND_SEPARATOR=True, LANGUAGE_CODE='en')
    def test_numeric_attributes_are_not_localized_with_badges(self):
        html = render_to_string('tenasapo_knowledge/includes/summary_monthly_breakdown.html', {
            'detail_key': 'localized', 'summary_as_of': date(2026, 12, 2),
            'months': [{'month': '2026-06', 'post_count_total': 1234, 'faq_post_count': 1230,
                        'tips_post_count': 4, 'monthly_quota': self.status(1230, 4)}],
        })
        self.assertIn('data-count="1234"', html)
        self.assertIn('data-count="1230"', html)
        self.assertNotIn('data-count="1,234"', html)


class SummaryMonthlyQuotaTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user('monthly-quota-staff', is_staff=True)
        cls.group, _ = Group.objects.get_or_create(name=views.CONTRIBUTOR_GROUP_NAME)
        cls.member = cls.make_member('monthly-quota-member', '目標メンバー', '007001')
        cls.zero = cls.make_member('monthly-quota-zero', '投稿ゼロ', '007002')
        cls.hidden = cls.make_member('monthly-quota-hidden', '非表示目標', '007003', hidden=True)
        for month, faq, tips, alpha in ((6, 2, 1, 1), (7, 4, 0, 0), (9, 0, 0, 0)):
            PostingQuota.objects.create(effective_month=date(2026, month, 1), faq_count=faq,
                                        tips_count=tips, alpha_count=alpha)
        for month in (6, 7, 8):
            for model, count in ((KnowledgeArticle, 3), (TipsArticle, 1)):
                for _ in range(count):
                    cls.make_post(model, cls.member, month)

    @classmethod
    def make_member(cls, username, name, uid, hidden=False):
        user = get_user_model().objects.create_user(username)
        user.groups.add(cls.group)
        UserProfile.objects.create(user=user, display_name=name, uid=uid, exclude_from_analysis=hidden)
        return user

    @staticmethod
    def make_post(model, user, month, **kwargs):
        post = model.objects.create(title='月次目標', body='本文', created_by=user,
                                    visible_to_customer=kwargs.pop('visible', True),
                                    visible_to_systena=False, is_approved=False, **kwargs)
        model.objects.filter(pk=post.pk).update(created_at=f'2026-{month:02d}-05T12:00:00+09:00')
        return post

    def setUp(self):
        self.client.force_login(self.staff)
        self.enterContext(patch.object(views, 'should_force_password_change', return_value=False))
        self.enterContext(patch.object(views.timezone, 'localdate', return_value=date(2026, 12, 2)))

    @staticmethod
    def rows(stats):
        return {row['month']: row for row in stats['fiscal_monthly_rows']}

    def test_actual_view_month_changes_missing_zero_and_filters(self):
        for period in ('all', 'current', 'previous'):
            with self.subTest(period=period):
                response = self.client.get(reverse('summary'), {'period': period})
                self.assertEqual(response.status_code, 200)
                member = next(item for item in response.context['member_summaries'] if item['name'] == '目標メンバー')
                rows = self.rows(member)
                for month, target, state in (('2026-06', 4, 'achieved'), ('2026-07', 4, 'unachieved'),
                                              ('2026-08', None, 'unset'), ('2026-09', 0, 'achieved'),
                                              ('2026-05', None, 'not_applicable')):
                    cell = rows[month]['monthly_quota']['total']
                    self.assertEqual((cell['target'], cell['state']), (target, state))
                self.assertEqual(rows['2026-07']['monthly_quota']['tips']['state'], 'achieved')
                self.assertEqual(rows['2026-07']['monthly_quota']['faq']['state'], 'unachieved')
                self.assertEqual(rows['2026-06']['approved_count_total'], 0)
                self.assertEqual(sum(row['post_count_total'] for row in rows.values()), 12)

    def test_team_denominator_zero_posts_hidden_names_and_article_visibility(self):
        duplicate = self.make_member('monthly-quota-duplicate', '目標メンバー', '007004')
        admin = self.make_member('monthly-quota-admin', 'Admin', '007005')
        for owner in (self.hidden, self.staff, admin):
            self.make_post(KnowledgeArticle, owner, 6)
        self.make_post(KnowledgeArticle, self.zero, 6, visible=False)
        # Saved contributor name wins: this counts toward the first member, not the zero member.
        self.make_post(KnowledgeArticle, self.zero, 6, created_by_name='目標メンバー')
        self.make_post(TipsArticle, duplicate, 6)
        for include_hidden, expected_members, expected_total in (('0', 2, 6), ('1', 3, 7)):
            response = self.client.get(reverse('summary'), {'include_hidden': include_hidden})
            stats = response.context['summary_totals']
            row = self.rows(stats)['2026-06']
            self.assertEqual(row['post_count_total'], expected_total)
            for cell in row['monthly_quota'].values():
                self.assertEqual(cell['member_count'], expected_members)
                self.assertEqual(cell['achieved_count'], 1)
                self.assertEqual(cell['label'], '未達成')
            zero = next(item for item in response.context['member_summaries'] if item['name'] == '投稿ゼロ')
            self.assertEqual(self.rows(zero)['2026-06']['post_count_total'], 0)

    def test_rendered_post_badges_only_and_unambiguous_explanations(self):
        response = self.client.get(reverse('summary'))
        html = response.content.decode()
        self.assertIn('現在の分析対象メンバー全員（投稿0件を含む）', html)
        self.assertIn('過去の在籍人数を表すものではありません', html)
        for row in re.findall(r'<tr class="summary-month-start">(.*?)</tr>', html, re.S):
            self.assertEqual(row.count('data-quota-state='), 3)
            self.assertEqual(row.count('data-count='), 3)
        for row in re.findall(r'<tr class="summary-month-approved">(.*?)</tr>|<tfoot\b[^>]*>(.*?)</tfoot>', html, re.S):
            self.assertNotIn('data-quota-state=', ''.join(row))
        self.assertIn('達成 1/2人（50%）', html)
        self.assertIn('1人目標 4件', html)
        self.assertIn('目標未確定', html)

    def test_one_bulk_quota_query_even_for_many_members_and_years(self):
        totals = {'fiscal_monthly_totals': [{'month': '2031-02'}]}
        members = [{'fiscal_monthly_totals': [{'month': '2027-01'}]} for _ in range(10)]
        with CaptureQueriesContext(connection) as queries:
            attach_monthly_quota_rows(totals, members, date(2028, 2, 29))
        self.assertEqual(len(queries), 1)
        self.assertIn('effective_month', queries[0]['sql'])
        self.assertEqual(self.rows(totals)['2026-06']['monthly_quota']['faq']['member_count'], 10)
        self.assertEqual(self.rows(totals)['2031-02']['monthly_quota']['faq']['state'], 'unset')
        self.assertEqual(self.rows(members[0])['2026-06']['post_count_total'], 0)

    def test_no_members_is_not_vacuous_team_achievement(self):
        totals = {'fiscal_monthly_totals': []}
        attach_monthly_quota_rows(totals, [], date(2026, 12, 2))
        for cell in self.rows(totals)['2026-09']['monthly_quota'].values():
            self.assertEqual(cell['state'], 'not_applicable')
            self.assertEqual(cell['reason'], '対象メンバーなし')
            self.assertFalse(cell['achieved'])