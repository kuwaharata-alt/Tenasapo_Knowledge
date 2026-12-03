"""Exact-width and script-disabled regression using real fiscal widget markup."""

from datetime import date
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from .summary_monthly_quotas import monthly_quota_status
from .templatetags.summary_extras import COUNT_KEYS, fiscal_years


class SummaryFiscalWidgetBrowserTests(SimpleTestCase):
    def test_exact_mobile_desktop_and_script_disabled_widgets(self):
        candidates = [shutil.which('chromium'), shutil.which('google-chrome'),
                      r'C:\Program Files\Google\Chrome\Application\chrome.exe',
                      r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe']
        browser = next((path for path in candidates if path and Path(path).is_file()), None)
        if not browser:
            self.skipTest('Chrome/Edge/Chromium is required')
        source = (Path(__file__).parent / 'templates/tenasapo_knowledge/summary.html').read_text(encoding='utf-8')
        styles = source.split('{% block extra_css %}', 1)[1].split('{% endblock %}', 1)[0].replace('{{ block.super }}', '')
        with tempfile.TemporaryDirectory(prefix='nexus-fiscal-widget-') as directory:
            cases = []
            for width in (320, 1280):
                for scripts in (False, True):
                    for empty, anchor in ((empty, anchor) for empty in (False, True)
                                          for anchor in (date(2026, 12, 1), date(2027, 1, 12),
                                                         date(2027, 3, 31), date(2027, 4, 12),
                                                         date(2028, 2, 15), date(2030, 1, 12))):
                        name = f'widget-{width}-{scripts}-{empty}-{anchor}.html'
                        stats = {'fiscal_monthly_totals': [] if empty else [
                            {'month': month, **dict(zip(COUNT_KEYS, (count, count - 1, 1, count - 1, count - 2, 1)))}
                            for month, count in (('2026-04', 2), ('2026-06', 4), ('2026-09', 3), ('2026-10', 5),
                                                 ('2027-01', 7), ('2027-03', 13), ('2027-04', 11))
                        ]}
                        widgets = ''
                        for key in ('total', 'member'):
                            rows = [row for year in fiscal_years(stats['fiscal_monthly_totals'], anchor)
                                    for row in year['months']]
                            for row in rows:
                                target = (None if row['month'] == '2026-07' else
                                          dict(faq=0, tips=0, alpha=0, total=0) if row['month'] == '2026-08'
                                          else dict(faq=2, tips=1, alpha=1, total=4))
                                row['monthly_quota'] = monthly_quota_status(
                                    row, target, before_start=row['month'] < '2026-06',
                                    members=[row, {}] if key == 'total' else None,
                                )
                            widgets += render_to_string(
                                'tenasapo_knowledge/includes/summary_posting_details.html',
                                {'stats': {**stats, 'fiscal_monthly_rows': rows},
                                 'detail_key': key, 'summary_as_of': anchor},
                            )
                        # sandbox without allow-scripts is a real no-JS document;
                        # the parent can still inspect its layout and numbers.
                        child = Path(directory) / name
                        child.write_text('''<!doctype html><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<style>* {box-sizing:border-box;} body {margin:0;} .table-responsive {overflow-x:auto;}
.summary-details-cell {padding:8px;} table {width:100%;} .outer {table-layout:fixed;}</style>'''
                                         + styles + '<table class="outer"><tbody><tr><td class="summary-details-cell">'
                                         + widgets + '</td></tr></tbody></table>', encoding='utf-8')
                        cases.append({'url': child.as_uri(), 'width': width, 'scripts': scripts, 'empty': empty,
                                      'currentMonth': anchor.strftime('%Y-%m'),
                                      'currentYear': str(anchor.year if anchor.month >= 4 else anchor.year - 1)})
            checks = r'''
const assert = (ok, message) => {if (!ok) throw new Error(message);};
let remaining = cases.length;
const failures = [];
cases.forEach(test => {
 const frame = document.createElement('iframe');
 frame.style.cssText = `width:${test.width}px;height:900px;border:0;display:block;`;
 frame.setAttribute('sandbox', 'allow-same-origin' + (test.scripts ? ' allow-scripts' : ''));
 frame.onload = () => {
    if (frame.contentWindow.location.href === 'about:blank') return;
  try {
   const doc = frame.contentDocument, win = frame.contentWindow;
   assert(win.innerWidth === test.width, 'exact viewport width');
   assert(doc.documentElement.scrollWidth <= test.width + 1, 'no document-wide horizontal overflow');
   const roots = Array.from(doc.querySelectorAll('.summary-posting-details'));
   assert(roots.length === 2, 'total and member share markup');
   roots.forEach(root => {
    const panels = Array.from(root.querySelectorAll('.summary-half-panel'));
    const visible = panels.filter(panel => !panel.hidden);
    const expectedYears = new Set(['2026', test.currentYear, ...(test.empty ? [] : ['2027'])]);
    assert(panels.length === expectedYears.size, 'fixed 45, current, and data years are available');
    assert(visible.length === (test.scripts ? 1 : expectedYears.size), 'scriptless all fiscal years are readable');
    const table = visible[0].querySelector('table');
    const wrapper = table.parentElement;
    assert(wrapper.getBoundingClientRect().right <= test.width + 1, 'table scroll wrapper fits viewport');
    if (test.width === 320) assert(wrapper.scrollWidth > wrapper.clientWidth, 'mobile scrolls table locally');
    const fixed = panels.find(panel => panel.id.endsWith('-2026'));
    const current = panels.find(panel => panel.id.endsWith('-' + test.currentYear));
    assert(current, 'actual current fiscal year exists even without data');
    const bodies = Array.from(fixed.querySelectorAll('tbody[data-month]'));
    assert(bodies.length === 12, 'all twelve source rows exist without fetching');
    assert(bodies.every(body => body.querySelectorAll('.summary-month-start [data-quota-state]').length === 3), 'all three posting cells have status');
    assert(!root.querySelector('.summary-month-approved .summary-month-quota'), 'approvals never get posting target badges');
    assert(!root.querySelector('tfoot .summary-month-quota'), 'period sums never get monthly target badges');
    assert(bodies[0].querySelector('[data-quota-state="not_applicable"]'), 'before start is not applicable');
    assert(bodies[3].querySelector('[data-quota-state="unset"]'), 'unset July never inherits June');
    assert(bodies[4].querySelectorAll('[data-quota-state="achieved"]').length === 3, 'zero target is explicitly achieved');
    assert(bodies[4].querySelector('.summary-month-quota').textContent.includes('0件'), 'zero target value is readable');
    bodies.forEach(body => body.querySelectorAll('.summary-month-quota .badge').forEach(badge => {
     assert(badge.getBoundingClientRect().width <= badge.closest('td').getBoundingClientRect().width, 'status badge stays inside its cell');
    }));
    if (root.querySelector('details').id.endsWith('-total')) {
     assert(bodies[2].querySelector('.summary-month-quota').textContent.includes('1人目標'), 'team shows per-person target');
     assert(bodies[2].querySelector('.summary-month-quota').textContent.includes('/2人'), 'team denominator includes zero-post member');
     assert(bodies[2].querySelector('[data-quota-state="unachieved"]'), 'concentrated total cannot achieve for all members');
    }
    if (!test.scripts) {
        panels.forEach(panel => {
         assert(panel.querySelectorAll('tbody[data-month]').length === 12, 'noJS twelve slots in every fiscal year');
         assert(Array.from(panel.querySelectorAll('tbody')).every(body => !body.hidden && body.getBoundingClientRect().height > 0), 'all months readable with scripts blocked');
         assert(Array.from(panel.querySelectorAll('[role="group"]')).every(group => group.hidden), 'noJS nonfunctional filters hidden');
         assert(panel.querySelector('.summary-selection-label').textContent.includes('年間'), 'noJS annual label');
        });
     assert(root.querySelector('[role="tablist"]').hidden, 'nonfunctional tabs not exposed');
        assert(root.querySelector('noscript').textContent.includes('全12か月'), 'noJS fallback explained');
        assert(fixed.querySelector('tfoot td').textContent === (test.empty ? '0' : '34'), 'scriptless annual total');
    assert(bodies[9].querySelector('td').dataset.count === (test.empty ? '0' : '7'), 'scriptless January number');
    } else {
    const tabs = Array.from(root.querySelectorAll('[role="tab"]'));
    const selected = () => panels.find(panel => !panel.hidden);
    const pressed = panel => Array.from(panel.querySelectorAll('button[aria-pressed="true"]'));
    const shown = panel => Array.from(panel.querySelectorAll('tbody[data-month]:not([hidden])'));
    const checkTotals = panel => {
     const sums = Array(6).fill(0);
    shown(panel).forEach(body => body.querySelectorAll('td').forEach((cell, index) => sums[index] += Number(cell.dataset.count)));
     assert(Array.from(panel.querySelectorAll('tfoot td'), cell => Number(cell.textContent)).join() === sums.join(), 'all six footer cells sum only visible months');
        const keys = shown(panel).map(body => body.dataset.month);
        panel.querySelectorAll('button[data-month]').forEach(button => {
         assert((button.getAttribute('aria-pressed') === 'true') === keys.includes(button.dataset.month), 'each month ARIA matches selection');
        });
        const all = Array.from(panel.querySelectorAll('tbody[data-month]'));
        panel.querySelectorAll('button[data-period]').forEach(button => {
         const expected = all.filter(body => button.dataset.period === 'all' || body.dataset.half === button.dataset.period);
         const matches = expected.length === keys.length && expected.every(body => keys.includes(body.dataset.month));
         assert((button.getAttribute('aria-pressed') === 'true') === matches, 'preset ARIA is exact set equality');
        });
        const shortcut = panel.querySelector('[data-current-month]');
        assert((shortcut.getAttribute('aria-pressed') === 'true') === (panel === current && keys.length === 1 && keys[0] === test.currentMonth), 'current ARIA is exact singleton in correct fiscal year');
        panel.querySelectorAll('button[aria-controls]').forEach(button => assert(doc.getElementById(button.getAttribute('aria-controls')), 'ARIA control target exists'));
        assert(panel.querySelector('.summary-selection-label').getAttribute('aria-live') === 'polite', 'selection changes announced');
    };
    assert(selected() === fixed && bodies.every(body => !body.hidden), 'initial 45 annual despite future data or current year');
        assert(fixed.querySelector('tfoot td').textContent === (test.empty ? '0' : '34'), 'initial annual total');
        checkTotals(fixed);
    assert(fixed.querySelector('.summary-selection-label').textContent === '選択期間：45期 年間（2026/4/1～2027/3/31）', 'initial annual label');
    assert(tabs.find(tab => tab.getAttribute('aria-selected') === 'true').textContent === '45期', 'short initial tab');
    const periods = fixed.querySelector('.summary-period-filters');
    const months = fixed.querySelector('.summary-month-filters');
    assert(periods !== months && periods.nextElementSibling === months, 'period and month rows are separate adjacent containers');
    assert(periods.getBoundingClientRect().bottom <= months.getBoundingClientRect().top, 'period row is above month row');
    assert(root.querySelector('[role="tablist"]').getBoundingClientRect().bottom <= periods.getBoundingClientRect().top, 'fiscal tabs are above period row');
    assert(Array.from(periods.children, button => button.textContent).join() === '年間,上半期,下半期', 'second row labels');
    assert(Array.from(months.children, button => button.textContent).join() === '当月,4月,5月,6月,7月,8月,9月,10月,11月,12月,1月,2月,3月', 'third row fiscal month order');
    for (const [value, expected, total, label] of [
    ['first', bodies.slice(0, 6), 9, '選択期間：45期 上半期（2026/4/1～2026/9/30）'],
     ['second', bodies.slice(6), 25, '選択期間：45期 下半期（2026/10/1～2027/3/31）'],
    ['all', bodies, 34, '選択期間：45期 年間（2026/4/1～2027/3/31）']]) {
     periods.querySelector(`[data-period="${value}"]`).click();
     assert(shown(fixed).map(body => body.dataset.month).join() === expected.map(body => body.dataset.month).join(), 'annual/half visible months: ' + value);
     assert(fixed.querySelector('tfoot td').textContent === String(test.empty ? 0 : total), 'explicit period total: ' + value);
     assert(fixed.querySelector('.summary-selection-label').textContent === label, 'explicit period label');
     checkTotals(fixed);
    }
    const toggle = key => fixed.querySelector(`button[data-month="${key}"]`).click();
    const emptySelection = () => {
     shown(fixed).forEach(body => toggle(body.dataset.month));
     assert(shown(fixed).length === 0, 'deselecting all stays empty, never falls back to annual');
     assert(fixed.querySelector('.summary-selection-label').textContent === '選択期間：45期 月が選択されていません（0件）', 'empty selection explicitly announced');
     assert(Array.from(fixed.querySelectorAll('tfoot td')).every(cell => cell.textContent === '0'), 'all six empty totals are zero');
     assert(pressed(fixed).length === 0, 'nothing pressed for empty selection');
     checkTotals(fixed);
    };
    emptySelection();
    bodies.forEach(body => {
     toggle(body.dataset.month);
     assert(shown(fixed).length === 1 && shown(fixed)[0] === body, 'adding each month displays exactly its pair');
     assert(fixed.querySelector('.summary-selection-label').textContent === body.dataset.periodLabel, 'month label exact');
     checkTotals(fixed);
     toggle(body.dataset.month);
     assert(!shown(fixed).length, 'second click removes month');
     checkTotals(fixed);
    });
    toggle('2026-04');
    toggle('2026-06');
    assert(shown(fixed).map(body => body.dataset.month).join() === '2026-04,2026-06', 'independent nonconsecutive month toggles');
    assert(fixed.querySelector('.summary-selection-label').textContent === '選択期間：45期 4月（2026/4/1～2026/4/30）・6月（2026/6/1～2026/6/30）', 'nonconsecutive label never implies May is selected');
    assert(fixed.querySelector('tfoot td').textContent === (test.empty ? '0' : '6'), 'nonconsecutive total');
    checkTotals(fixed);
    for (const [value, expected] of [['first', bodies.slice(0, 6)], ['second', bodies.slice(6)], ['all', bodies]]) {
     periods.querySelector(`[data-period="${value}"]`).click();
     toggle(expected[0].dataset.month);
     assert(periods.querySelector(`[data-period="${value}"]`).getAttribute('aria-pressed') === 'false', 'partial preset is not pressed');
     checkTotals(fixed);
     toggle(expected[0].dataset.month);
     assert(periods.querySelector(`[data-period="${value}"]`).getAttribute('aria-pressed') === 'true', 'manual exact selection infers preset');
     checkTotals(fixed);
    }
    emptySelection();
    toggle('2026-12');
    toggle('2027-01');
    toggle('2027-03');
    assert(shown(fixed).map(body => body.dataset.month).join() === '2026-12,2027-01,2027-03', 'multiple months across calendar year stay in period 45');
    assert(fixed.querySelector('.summary-selection-label').textContent.includes('2026/12/1～2026/12/31）・1月（2027/1/1～2027/1/31）・3月（2027/3/1～2027/3/31'), 'cross-year nonconsecutive dates are enumerated');
    checkTotals(fixed);
    toggle('2026-12');
    toggle('2027-03');
    assert(fixed.querySelector('.summary-selection-label').textContent === '選択期間：45期 1月（2027/1/1～2027/1/31）', 'January crosses calendar year');
    assert(fixed.querySelector('tfoot td').textContent === (test.empty ? '0' : '7'), 'January total');
        // Arrow/Home/End only move focus, never silently change toggle selection.
    for (const group of [periods, months]) {
     const buttons = Array.from(group.children);
         const before = shown(fixed).map(body => body.dataset.month).join();
     buttons[1].focus();
     for (const [key, index] of [['End', buttons.length - 1], ['ArrowRight', 0], ['ArrowLeft', buttons.length - 1], ['Home', 0]]) {
      win.document.activeElement.dispatchEvent(new win.KeyboardEvent('keydown', {key, bubbles:true}));
            assert(doc.activeElement === buttons[index], 'row keyboard focus: ' + key);
            assert(shown(fixed).map(body => body.dataset.month).join() === before && selected() === fixed, 'keyboard focus does not change selection or fiscal year');
            checkTotals(fixed);
     }
    }
    // Current moves across fiscal years, including to a wholly zero-filled year.
    fixed.querySelector('[data-current-month]').click();
    assert(selected() === current && shown(current).map(body => body.dataset.month).join() === test.currentMonth, 'current shortcut changes year and selects actual month');
    assert(doc.activeElement === current.querySelector('[data-current-month]'), 'current focus follows destination');
    assert(tabs.find(tab => tab.getAttribute('aria-selected') === 'true').getAttribute('aria-controls') === current.id, 'current selected tab matches');
    const [year, month] = test.currentMonth.split('-').map(Number);
    const last = new Date(year, month, 0).getDate();
    assert(current.querySelector('.summary-selection-label').textContent.endsWith(`${month}月（${year}/${month}/1～${year}/${month}/${last}）`), 'current label covers full actual month, including leap day');
    checkTotals(current);
    current.querySelector(`button[data-month="${test.currentMonth}"]`).click();
    assert(shown(current).length === 0 && current.querySelector('[data-current-month]').getAttribute('aria-pressed') === 'false', 'toggling off current yields empty selection');
    checkTotals(current);
    current.querySelector(`button[data-month="${test.currentMonth}"]`).click();
    assert(current.querySelector('[data-current-month]').getAttribute('aria-pressed') === 'true', 'manual current singleton also presses shortcut');
    const extra = Array.from(current.querySelectorAll('button[data-month]')).find(button => button.dataset.month !== test.currentMonth);
    extra.click();
    assert(shown(current).length === 2 && current.querySelector('[data-current-month]').getAttribute('aria-pressed') === 'false', 'current plus another month is not current singleton');
    checkTotals(current);
    tabs.forEach(tab => {
     tab.click();
    assert(shown(selected()).length === 12 && selected().querySelector('[data-period="all"]').getAttribute('aria-pressed') === 'true', 'every tab activation resets to annual');
     checkTotals(selected());
    });
    tabs[0].focus();
    for (const [key, index] of [['End', tabs.length - 1], ['ArrowRight', 0], ['ArrowLeft', tabs.length - 1], ['Home', 0]]) {
     doc.activeElement.dispatchEvent(new win.KeyboardEvent('keydown', {key, bubbles:true}));
     assert(doc.activeElement === tabs[index] && tabs[index].getAttribute('aria-selected') === 'true', 'tab keyboard selection/focus: ' + key);
     assert(shown(selected()).length === 12, 'keyboard year activation resets to annual');
    }
    tabs.find(tab => tab.getAttribute('aria-controls') === fixed.id).click();
    root.querySelectorAll('.summary-period-filters button, .summary-month-filters button').forEach(button => {
      if (button.closest('[hidden]')) return;
      assert(button.getBoundingClientRect().right <= test.width + 1, 'month filters wrap within mobile viewport');
     });
    }
   });
   if (test.scripts) {
    const memberBefore = roots[1].innerHTML;
    roots[0].querySelector('.summary-half-panel:not([hidden]) button[data-period="first"]').click();
    assert(roots[1].innerHTML === memberBefore, 'all state is widget-local');
   }
  } catch (error) {failures.push(JSON.stringify(test) + ': ' + error.message);}
  remaining--;
  if (!remaining) document.getElementById('result').textContent = failures.length ? failures.join('\n') : 'PASS';
 };
 document.body.append(frame);
 frame.src = test.url;
});
'''
            page = Path(directory) / 'runner.html'
            page.write_text('<!doctype html><meta charset="utf-8"><output id="result">PENDING</output><script>'
                            + 'const cases = ' + json.dumps(cases) + ';' + checks + '</script>', encoding='utf-8')
            result = subprocess.run([
                browser, '--headless=new', '--disable-gpu', '--no-sandbox', '--no-first-run',
                '--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND',
                '--allow-file-access-from-files', f'--user-data-dir={directory}/profile',
                '--virtual-time-budget=3000', '--dump-dom', page.as_uri(),
            ], capture_output=True, encoding='utf-8', errors='replace', timeout=60, check=False)
            self.assertEqual(result.returncode, 0, result.stderr[-2000:])
            outcome = re.search(r'<output id="result">(.*?)</output>', result.stdout, re.S)
            self.assertIsNotNone(outcome, result.stdout[-2000:])
            self.assertEqual(outcome.group(1), 'PASS', outcome.group(1))