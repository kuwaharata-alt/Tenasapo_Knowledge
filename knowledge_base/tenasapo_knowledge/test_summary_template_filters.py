from copy import deepcopy
from datetime import date

from django.test import SimpleTestCase

from .templatetags.summary_extras import COUNT_KEYS, fiscal_half_period, fiscal_years


class FiscalYearTests(SimpleTestCase):
    def test_twelve_slots_counts_and_source_are_preserved(self):
        source = [{'month': '2026-11', **dict.fromkeys(COUNT_KEYS, 7)}]
        original = deepcopy(source)
        result = fiscal_years(source, date(2026, 11, 1))
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['label'], '45期')
        self.assertEqual((result[0]['start'], result[0]['end']),
                 (date(2026, 4, 1), date(2027, 3, 31)))
        self.assertTrue(result[0]['active'])
        self.assertEqual([row['month'] for row in result[0]['months']],
                         [f'2026-{month:02d}' for month in range(4, 13)]
                         + [f'2027-{month:02d}' for month in range(1, 4)])
        for key in COUNT_KEYS:
            self.assertEqual(result[0]['months'][7][key], 7)
            self.assertTrue(all(row[key] == 0 for index, row in enumerate(result[0]['months'])
                                if index != 7))
        self.assertEqual(source, original)

    def test_empty_input_uses_target_fiscal_year_including_january_to_march(self):
        for source in ([], None):
            for month in range(1, 4):
                with self.subTest(source=source, month=month):
                    result = fiscal_years(source, date(2027, month, 1))
                    self.assertEqual([year['label'] for year in result], ['45期'])
                    self.assertEqual(len(result[0]['months']), 12)
                    self.assertTrue(all(row[key] == 0 for row in result[0]['months']
                                        for key in COUNT_KEYS))

    def test_dynamic_years_44_45_46_47_and_no_cross_year_contamination(self):
        source = [{'month': key, 'post_count_total': count} for key, count in (
            ('2026-03', 44), ('2026-04', 45), ('2027-03', 145),
            ('2027-04', 46), ('2028-03', 146), ('2028-04', 47), ('2029-03', 147))]
        result = fiscal_years(source, date(2026, 11, 1))
        self.assertEqual([year['label'] for year in result], ['47期', '46期', '45期', '44期'])
        self.assertEqual([year['label'] for year in result if year['active']], ['45期'])
        for year in result:
            self.assertEqual(len(year['months']), 12)
            self.assertEqual(year['start'], date(int(year['key']), 4, 1))
            self.assertEqual(year['end'], date(int(year['key']) + 1, 3, 31))
            self.assertEqual([int(row['month'][5:]) for row in year['months']],
                             list(range(4, 13)) + [1, 2, 3])
            start = int(year['key'])
            self.assertTrue(all(row['month'].startswith(str(start if index < 9 else start + 1))
                                for index, row in enumerate(year['months'])))
        flattened = {row['month']: row['post_count_total']
                     for year in result for row in year['months']}
        self.assertEqual(len(flattened), 48)
        for row in source:
            self.assertEqual(flattened[row['month']], row['post_count_total'])

    def test_current_year_is_available_even_without_posts(self):
        source = [{'month': '2025-11'}, {'month': '2028-04'}]
        result = fiscal_years(source, date(2027, 1, 1))
        self.assertEqual([year['label'] for year in result], ['47期', '45期', '44期'])
        self.assertEqual([year['label'] for year in result if year['active']], ['45期'])
        result = fiscal_years(source, date(2024, 1, 1))
        self.assertEqual([year['label'] for year in result], ['47期', '45期', '44期', '42期'])
        self.assertEqual([year['label'] for year in result if year['active']], ['45期'])

    def test_totals_defaults_leap_month_and_fiscal_boundary(self):
        source = [{'month': key, **dict.fromkeys(COUNT_KEYS, value)}
                  for key, value in (('2026-04', 2), ('2027-01', 3), ('2027-03', 4),
                                     ('2027-04', 5), ('2028-02', 6))]
        for month in (1, 2, 3):
            years = fiscal_years(source, date(2027, month, 5))
            current = next(year for year in years if year['active'])
            self.assertEqual(current['label'], '45期')
            self.assertEqual(current['default_month'], 'all')
            self.assertEqual(current['current_month'], f'2027-{month:02d}')
            self.assertEqual(current['current_year'], '2026')
            self.assertEqual(current['totals'], dict.fromkeys(COUNT_KEYS, 9))
            other = next(year for year in years if not year['active'])
            self.assertEqual(other['default_month'], 'all')
            self.assertEqual(other['months'][10]['end'], date(2028, 2, 29))
            self.assertEqual(other['totals'], dict.fromkeys(COUNT_KEYS, 11))

    def test_default_stays_45_while_shortcut_tracks_january_and_april(self):
        source = [{'month': '2026-11'}, {'month': '2027-04'}]
        for anchor, current_year in ((date(2027, 1, 1), '2026'), (date(2027, 4, 1), '2027')):
            with self.subTest(anchor=anchor):
                years = fiscal_years(source, anchor)
                self.assertEqual([year['label'] for year in years if year['active']], ['45期'])
                self.assertTrue(all(year['default_month'] == 'all' for year in years))
                self.assertTrue(all(year['current_year'] == current_year for year in years))
                self.assertTrue(all(year['current_month'] == anchor.strftime('%Y-%m') for year in years))

    def test_empty_future_has_fixed_default_and_current_year_without_mutation(self):
        for anchor in (date(2028, 2, 29), date(2030, 4, 1)):
            with self.subTest(anchor=anchor):
                years = fiscal_years([], anchor)
                self.assertEqual([year['key'] for year in years], [str(anchor.year if anchor.month >= 4 else anchor.year - 1), '2026'])
                self.assertEqual([year['key'] for year in years if year['active']], ['2026'])
                self.assertTrue(all(len(year['months']) == 12 for year in years))
                self.assertTrue(all(year['default_month'] == 'all' for year in years))
                self.assertTrue(all(value == 0 for year in years for value in year['totals'].values()))

    def test_half_period_label_and_unpadded_dates(self):
        for start, end, label in (
            (date(2026, 4, 1), date(2026, 9, 30), '45期上期（2026/4/1～2026/9/30）'),
            (date(2026, 10, 1), date(2027, 3, 31), '45期下期（2026/10/1～2027/3/31）'),
            (date(2025, 10, 1), date(2026, 3, 31), '44期下期（2025/10/1～2026/3/31）'),
            (date(2027, 10, 1), date(2028, 3, 31), '46期下期（2027/10/1～2028/3/31）'),
            (date(2028, 4, 1), date(2028, 9, 30), '47期上期（2028/4/1～2028/9/30）'),
        ):
            with self.subTest(label=label):
                self.assertEqual(fiscal_half_period(start, end), label)

    def test_future_only_data_preserves_fixed_default_and_empty_current_year(self):
        source = [{'month': '2035-01', **dict.fromkeys(COUNT_KEYS, 8)}]
        original = deepcopy(source)
        years = fiscal_years(source, date(2028, 2, 15))
        self.assertEqual([year['key'] for year in years], ['2034', '2027', '2026'])
        self.assertEqual([year['label'] for year in years if year['active']], ['45期'])
        for year in years:
            self.assertEqual(year['default_month'], 'all')
            self.assertEqual((year['current_year'], year['current_month']), ('2027', '2028-02'))
            self.assertEqual(year['totals'], dict.fromkeys(COUNT_KEYS, 8 if year['key'] == '2034' else 0))
        self.assertEqual(source, original)

    def test_annual_and_half_ranges_follow_fiscal_year_not_calendar_year(self):
        for start in (2026, 2027):
            with self.subTest(start=start):
                years = fiscal_years([], date(start, 4, 1))
                year = next(year for year in years if year['key'] == str(start))
                self.assertEqual(year['periods'], [
                    {'key': 'all', 'label': '年間', 'start': date(start, 4, 1), 'end': date(start + 1, 3, 31)},
                    {'key': 'first', 'label': '上半期', 'start': date(start, 4, 1), 'end': date(start, 9, 30)},
                    {'key': 'second', 'label': '下半期', 'start': date(start, 10, 1), 'end': date(start + 1, 3, 31)},
                ])
