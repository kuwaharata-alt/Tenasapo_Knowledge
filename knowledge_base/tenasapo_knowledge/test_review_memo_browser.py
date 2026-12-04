"""Real Bootstrap modal, production DOM/script, and CSRF-protected Django POSTs.

Offline assets must be cached in the OS temp directory as
nexus-review-bootstrap-5.3.3.min.js / .min.css (or provided with
REVIEW_TEST_BOOTSTRAP_JS / REVIEW_TEST_BOOTSTRAP_CSS). No CDN runs in the browser.
"""

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.http import HttpResponse
from django.test import LiveServerTestCase, override_settings
from django.urls import include, path, reverse

from .models import KnowledgeArticle, TipsArticle


_fixture_html = ''
_fixture_cookies = {}


def browser_fixture(request):
    response = HttpResponse(_fixture_html)
    for name, value in _fixture_cookies.items():
        response.set_cookie(name, value)
    return response


browser_fixture.login_required = False
urlpatterns = [path('__memo_browser__/', browser_fixture),
               path('', include('config.urls'))]


@override_settings(ROOT_URLCONF=__name__)
class ReviewMemoBrowserTests(LiveServerTestCase):
    def test_real_modal_save_error_discard_and_cross_kind_isolation(self):
        global _fixture_html, _fixture_cookies
        candidates = [shutil.which('chromium'), shutil.which('google-chrome'),
                      r'C:\Program Files\Google\Chrome\Application\chrome.exe',
                      r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe']
        browser = next((name for name in candidates if name and Path(name).is_file()), None)
        if not browser:
            self.skipTest('Chrome/Edge/Chromium is required')
        assets = {}
        for suffix in ('js', 'css'):
            asset = Path(os.environ.get(f'REVIEW_TEST_BOOTSTRAP_{suffix.upper()}',
                         str(Path(tempfile.gettempdir()) / f'nexus-review-bootstrap-5.3.3.min.{suffix}')))
            if not asset.is_file():
                self.skipTest(f'Cache Bootstrap 5.3.3 {suffix} locally before this offline test')
            assets[suffix] = asset.read_text(encoding='utf-8')

        reviewer = get_user_model().objects.create_user(username='memo-browser-reviewer')
        reviewer.groups.add(Group.objects.get_or_create(name='レビュアー')[0])
        faq = KnowledgeArticle.objects.create(title='FAQ <script>literal</script>', body='FAQ本文',
                                              is_approved=True, reviewer_comment='FAQ保存済み')
        tip = TipsArticle.objects.create(title='Tips対象', body='Tips本文', reviewer_comment='Tips保存済み',
                                        is_corrected=True, remand_reason='以前の理由')
        self.assertEqual(faq.pk, tip.pk)
        originals = {type(item): type(item).objects.filter(pk=item.pk).values().get() for item in (faq, tip)}
        self.client.force_login(reviewer)
        response = self.client.get(reverse('review_list'), {'sort': 'title', 'sort_dir': 'asc'})
        self.assertEqual(response.status_code, 200)
        rendered = response.content.decode()
        # Locate the review script specifically, not another base-template listener.
        marker = rendered.index("const REVIEW_LAST_FOCUS_KEY")
        start = rendered.rfind('<script>', 0, marker) + len('<script>')
        end = rendered.index('</script>', marker)
        production_script = rendered[start:end]
        self.assertIn('reviewMemoForm', production_script)
        shell = re.sub(r'<script\b[^>]*>.*?</script>', '', rendered, flags=re.S)
        shell = re.sub(r'<link\b[^>]*>', '', shell)
        # Real Bootstrap CSS/JS, but no external resources, base scripts, or notification code.
        shell = shell.replace('</head>', f'''<meta http-equiv="Content-Security-Policy"
            content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'">
            <style>{assets['css']} .review-results {{max-height:180px; overflow:auto;}}</style></head>''')
        checks = r'''
<pre id="memo-browser-result">PENDING</pre>
<script>
window.browserErrors = [];
window.addEventListener('error', e => window.browserErrors.push(e.message));
window.addEventListener('unhandledrejection', e => window.browserErrors.push(String(e.reason)));
document.addEventListener('DOMContentLoaded', async () => {
    const assert = (ok, message) => { if (!ok) throw new Error(message); };
    const byId = id => document.getElementById(id);
    const wait = async predicate => {
        for (let i=0; i<500; i++) {
            if (predicate()) return;
            await new Promise(resolve => setTimeout(resolve, 10));
        }
        throw new Error('Timed out: ' + predicate);
    };
    const open = async button => {
        button.click();
        await wait(() => document.activeElement === byId('reviewMemoComment'));
        assert(byId('reviewMemoModal').classList.contains('show'), 'real Bootstrap modal shown');
    };
    const close = async () => {
        const modal = byId('reviewMemoModal');
        modal.querySelector('[data-bs-dismiss="modal"]').click();
        await wait(() => !document.body.classList.contains('modal-open'));
    };
    try {
        const faqKey = 'faq-__FAQ__', tipKey = 'tips-__TIP__';
        const faqRow = byId('review-row-' + faqKey), tipRow = byId('review-row-' + tipKey);
        const faqMemo = faqRow.querySelector('.review-memo-open-btn');
        const tipMemo = tipRow.querySelector('.review-memo-open-btn');
        const input = byId('reviewMemoComment'), form = byId('reviewMemoForm');
        const save = byId('reviewMemoSaveBtn'), message = byId('reviewMemoMessage');
        const originalUrl = location.href;
        const scroller = document.querySelector('.review-results');
        const actionCell = tipMemo.closest('td');
        const rootFontSize = parseFloat(getComputedStyle(document.documentElement).fontSize);
        assert(actionCell.getBoundingClientRect().width >= 18 * rootFontSize - 1, 'wider action column');
        const actionButtons = [...actionCell.querySelector('.review-main-actions').children];
        const actionTop = actionButtons[0].getBoundingClientRect().top;
        assert(actionButtons.length === 3 && actionButtons.every(button =>
            Math.abs(button.getBoundingClientRect().top - actionTop) < 1), 'edit review memo fit one row');
        scroller.scrollTop = 40;
        const scroll = scroller.scrollTop;
        await open(faqMemo);
        assert(input.value === 'FAQ保存済み', 'saved FAQ memo loaded');
        assert(byId('reviewMemoTargetTitle').textContent === ('FAQ <' + 'script>literal<' + '/script>'), 'safe target title');
        assert(byId('reviewMemoTargetTitle').childElementCount === 0, 'title is not HTML');
        const draft = '<img src=x onerror="window.memoXss=1">メモ & "引用"\n二行目';
        input.value = draft;
        input.dispatchEvent(new Event('input', {bubbles:true}));
        const realFetch = window.fetch;
        let release, calls = [];
        window.fetch = (url, options) => {
            calls.push({url, values:Object.fromEntries(options.body)});
            return new Promise(resolve => { release = () => resolve(realFetch(url, options)); });
        };
        form.requestSubmit(); form.requestSubmit();
        assert(save.disabled && input.disabled && calls.length === 1, 'double submit prevented');
        bootstrap.Modal.getInstance(byId('reviewMemoModal')).hide();
        assert(byId('reviewMemoModal').classList.contains('show'), 'cannot close during save');
        tipMemo.click();
        assert(input.value === draft, 'cannot switch article during save');
        assert(calls[0].url === faqMemo.dataset.memoUrl, 'FAQ API target');
        assert(Object.keys(calls[0].values).sort().join(',') === 'csrfmiddlewaretoken,reviewer_comment', 'only memo and CSRF posted');
        release();
        await wait(() => message.textContent === 'メモを保存しました。');
        window.fetch = realFetch;
        assert(!save.disabled && !input.disabled, 'controls re-enabled');
        assert(faqMemo.dataset.reviewerComment === draft, 'memo button synchronized');
        assert(faqRow.querySelector('.review-open-btn').dataset.reviewerComment === draft, 'review button synchronized');
        assert(faqRow.querySelector('.review-summary-open-btn').dataset.reviewerComment === draft, 'summary synchronized');
        assert(tipMemo.dataset.reviewerComment === 'Tips保存済み', 'same PK Tips untouched');
        const display = byId('review-content-' + faqKey).querySelector('.review-comment-display');
        assert(display.dataset.popupContent === draft && !display.hidden, 'source comment synchronized');
        assert(location.href === originalUrl && scroller.scrollTop === scroll, 'URL/filter/scroll retained');
        await close();
        faqRow.querySelector('.review-open-btn').click();
        await wait(() => byId('reviewModal').classList.contains('show'));
        assert(byId('reviewReviewerComment').value === draft, 'existing review editor loads new memo');
        const popup = byId('reviewPreviewBody').querySelector('.review-comment-display');
        popup.click();
        assert(popup.nextElementSibling.textContent === draft, 'literal saved comment displayed');
        assert(popup.nextElementSibling.childElementCount === 0 && !window.memoXss, 'no HTML execution');
        await wait(() => bootstrap.Modal.getInstance(byId('reviewModal'))._isTransitioning === false);
        byId('reviewModal').querySelector('[data-bs-dismiss="modal"]').click();
        await wait(() => !document.body.classList.contains('modal-open'));
        await open(faqMemo);
        input.value = '保存しない下書き';
        await close();
        await open(faqMemo);
        assert(input.value === draft, 'closing discards unsaved draft');
        await close();
        await open(tipMemo);
        assert(input.value === 'Tips保存済み', 'Tips loads its own memo');
        input.value = 'エラー時の下書き';
        const csrf = form.querySelector('[name="csrfmiddlewaretoken"]'), token = csrf.value;
        csrf.value = '';
        form.requestSubmit();
        await wait(() => message.classList.contains('text-danger'));
        assert(!save.disabled && input.value === 'エラー時の下書き', 'actual CSRF error retains draft and allows retry');
        assert(tipMemo.dataset.reviewerComment === 'Tips保存済み', 'failure leaves DOM data unchanged');
        csrf.value = token;
        input.value = '';
        form.requestSubmit();
        await wait(() => message.textContent === 'メモを保存しました。');
        assert(tipMemo.dataset.reviewerComment === '', 'empty memo clears');
        assert(byId('review-content-' + tipKey).querySelector('.review-comment-display').hidden, 'empty display hidden');
        assert(faqMemo.dataset.reviewerComment === draft, 'Tips write does not leak into FAQ');
        assert(window.browserErrors.length === 0, window.browserErrors.join('; '));
        byId('memo-browser-result').textContent = 'PASS';
    } catch(error) {
        byId('memo-browser-result').textContent = 'FAIL: ' + error.message;
    }
});
</script>'''.replace('__FAQ__', str(faq.pk)).replace('__TIP__', str(tip.pk))
        _fixture_html = shell.replace('</body>', f'<script>{assets["js"]}</script>'
                                      f'<script>{production_script}</script>{checks}</body>')
        _fixture_cookies = {settings.SESSION_COOKIE_NAME: self.client.cookies[settings.SESSION_COOKIE_NAME].value,
                            settings.CSRF_COOKIE_NAME: self.client.cookies[settings.CSRF_COOKIE_NAME].value}
        with tempfile.TemporaryDirectory(prefix='nexus-review-memo-browser-') as directory, \
                patch('tenasapo_knowledge.views._build_review_mail_draft_redirect_url') as notification:
            completed = subprocess.run([
                browser, '--headless=new', '--disable-gpu', '--no-sandbox', '--no-first-run',
                '--disable-background-networking', f'--user-data-dir={directory}/profile',
                '--virtual-time-budget=15000', '--dump-dom',
                self.live_server_url + '/__memo_browser__/?sort=title&sort_dir=asc',
            ], capture_output=True, encoding='utf-8', errors='replace', timeout=90, check=False)
            self.assertEqual(completed.returncode, 0, completed.stderr[-2000:])
            outcome = re.search(r'<pre id="memo-browser-result">(.*?)</pre>', completed.stdout, re.S)
            self.assertIsNotNone(outcome, completed.stdout[-2500:] + completed.stderr[-1500:])
            self.assertEqual(outcome.group(1), 'PASS')
            notification.assert_not_called()
        for item, expected in ((faq, '<img src=x onerror="window.memoXss=1">メモ & "引用"\n二行目'), (tip, '')):
            after = type(item).objects.filter(pk=item.pk).values().get()
            self.assertEqual(after.pop('reviewer_comment'), expected)
            before = originals[type(item)].copy()
            before.pop('reviewer_comment')
            self.assertEqual(after, before)