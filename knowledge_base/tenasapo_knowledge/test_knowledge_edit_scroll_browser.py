"""Offline Chromium checks execute the shared script and real accordion helper."""

import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from django.test import SimpleTestCase


class KnowledgeEditScrollBrowserTests(SimpleTestCase):
    def run_page(self, seed, assertions, *, kind='article', setup='', during=''):
        candidates = [shutil.which('google-chrome'), shutil.which('chromium'),
                      r'C:\Program Files\Google\Chrome\Application\chrome.exe',
                      r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe']
        browser = next((path for path in candidates if path and Path(path).is_file()), None)
        if not browser:
            self.skipTest('Chrome/Edge/Chromium is required')
        root = Path(__file__).resolve().parent.parent
        common = (root / 'templates/includes/knowledge_list_edit_scroll.html').read_text(encoding='utf-8')
        script = common.split('<script>', 1)[1].split('</script>', 1)[0]
        template = (root / f'tenasapo_knowledge/templates/tenasapo_knowledge/{kind}_list.html').read_text(encoding='utf-8')
        ending = r'\n    \}' if kind == 'article' else r'\n\}'
        helper = re.search(r'function adjustExpandedItemIntoView\(panel\) \{.*?' + ending,
                           template, re.S).group(0)
        page = '''<!doctype html><meta charset="utf-8">
<style>html,body{margin:0;overflow:hidden}.knowledge-results{width:300px;height:200px;overflow:auto;scroll-behavior:smooth}
#content{width:1800px;height:2200px}.faq-item{margin-top:1000px;height:300px}</style>
<div class="knowledge-results"><div id="content"><div class="faq-item"><div id="panel"></div></div>
<a id="edit" data-knowledge-edit-link href="?edit=1"><span id="label">edit</span></a>
<a id="other" href="?page=3">page</a></div></div><pre id="result">PENDING</pre>
<script>
const url = location.href.split('#')[0], key = 'knowledge-list-edit-scroll:' + url;
const results = document.querySelector('.knowledge-results');
const assert = (ok, message) => {if (!ok) throw new Error(message);};
const state = {url, x:140, y:430, savedAt:Date.now() - 23*60*60*1000};
window.addEventListener('error', e => {document.getElementById('result').textContent = 'FAIL: uncaught ' + e.message;});
SEED
SETUP
</script>
COMMON
<script>HELPER
results.addEventListener('shown.bs.collapse', () => adjustExpandedItemIntoView(document.getElementById('panel')));
document.querySelectorAll('a').forEach(link => link.addEventListener('click', e => e.preventDefault()));
window.addEventListener('load', () => {
 DURING
 setTimeout(() => {
  try {
   ASSERTIONS
   if (!document.getElementById('result').textContent.startsWith('FAIL:')) document.getElementById('result').textContent = 'PASS';
  } catch (error) {document.getElementById('result').textContent = 'FAIL: ' + error.message;}
 }, 1300);
});</script>'''
        for name, value in (('SEED', seed), ('SETUP', setup), ('COMMON', common),
                            ('HELPER', helper), ('DURING', during), ('ASSERTIONS', assertions)):
            page = page.replace(name, value)
        page = page.replace('REEXECUTE', 'new Function(' + json.dumps(script) + ')();')
        with tempfile.TemporaryDirectory(prefix='knowledge-edit-scroll-') as directory:
            path = Path(directory) / 'list.html'
            path.write_text(page, encoding='utf-8')
            result = subprocess.run([
                browser, '--headless=new', '--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage',
                '--no-first-run', '--disable-background-networking', f'--user-data-dir={directory}/profile',
                '--disable-component-update', '--disable-sync', '--no-proxy-server',
                '--host-resolver-rules=MAP * ~NOTFOUND', '--virtual-time-budget=3500',
                '--dump-dom', path.as_uri() + '?list=' + kind + '&page=2&q=original',
            ], capture_output=True, encoding='utf-8', errors='replace', timeout=60, check=False)
            self.assertEqual(result.returncode, 0, result.stderr[-2000:])
            output = re.search(r'<pre id="result">(.*?)</pre>', result.stdout, re.S)
            self.assertIsNotNone(output, result.stdout[-2000:])
            self.assertEqual(output.group(1), 'PASS')

    def test_both_lists_restore_after_layout_and_accordion_then_consume_once(self):
        for kind in ('article', 'tips'):
            with self.subTest(kind=kind):
                self.run_page('sessionStorage.setItem(key, JSON.stringify(state));', '''
assert(results.scrollTop === 430 && results.scrollLeft === 140, 'restore both inner coordinates after layout');
assert(window.scrollX === 0 && window.scrollY === 0, 'do not scroll window');
assert(!sessionStorage.getItem(key), 'consume matching state');
assert(!results.dataset.knowledgeScrollRestoring, 'release accordion suppression');
results.scrollTo({top:90,left:20,behavior:'instant'});
REEXECUTE
assert(results.scrollTop === 90 && results.scrollLeft === 20, 'state restores only once');
// 'auto' inherits this fixture's smooth CSS. Headless compositor timing differs
// across platforms; verify the production request and geometry, not animation.
const nativeScrollTo = results.scrollTo.bind(results);
const ordinaryScrollRequests = [];
results.scrollTo = options => {
 ordinaryScrollRequests.push({...options});
 nativeScrollTo({...options, behavior:'instant'});
};
const expectedTop = results.scrollTop + document.querySelector('.faq-item').getBoundingClientRect().top
    - results.getBoundingClientRect().top - 12;
adjustExpandedItemIntoView(document.getElementById('panel'));
assert(ordinaryScrollRequests.length === 1, 'ordinary accordion requests scrolling after restoration');
assert(ordinaryScrollRequests[0].behavior === 'auto'
    && Math.abs(ordinaryScrollRequests[0].top - expectedTop) < 1, 'ordinary accordion requests correct target');
assert(Math.abs(results.scrollTop - expectedTop) < 1, 'ordinary accordion positions item at viewport inset');
''', kind=kind, setup="document.getElementById('content').style.height='220px';", during='''
setTimeout(() => {
 document.getElementById('content').style.height='2200px';
 results.dispatchEvent(new Event('shown.bs.collapse', {bubbles:true}));
}, 350);
''')

    def test_save_ordinary_edit_clicks_but_ignore_modifiers_and_other_navigation(self):
        for kind in ('article', 'tips'):
            with self.subTest(kind=kind):
                self.run_page('', '''
results.scrollTo({top:570,left:210,behavior:'instant'});
const link = document.getElementById('edit'), label = document.getElementById('label');
label.click();
let saved = JSON.parse(sessionStorage.getItem(key));
assert(saved.url === url && saved.y === 570 && saved.x === 210 && Date.now()-saved.savedAt < 1000, 'save original list URL and coordinates');
assert(!sessionStorage.getItem('knowledge-list-edit-scroll:' + link.href), 'not keyed by edit destination');
sessionStorage.removeItem(key);
for (const options of [{ctrlKey:true},{metaKey:true},{shiftKey:true},{altKey:true},{button:1},{button:2}]) {
 label.dispatchEvent(new MouseEvent('click', {...options,bubbles:true,cancelable:true}));
 assert(!sessionStorage.getItem(key), 'ignore modified or non-primary clicks');
}
for (const target of ['_blank','named-window','_parent','_top']) {
 link.target = target; label.click();
 assert(!sessionStorage.getItem(key), 'ignore other browsing contexts');
}
link.removeAttribute('target'); link.setAttribute('download',''); label.click();
assert(!sessionStorage.getItem(key), 'ignore downloads');
link.removeAttribute('download');
document.getElementById('other').click();
assert(!sessionStorage.getItem(key), 'ignore pagination/non-edit links');
const cancelled = new MouseEvent('click', {bubbles:true,cancelable:true}); cancelled.preventDefault();
label.dispatchEvent(cancelled); assert(!sessionStorage.getItem(key), 'ignore already-cancelled clicks');
const originalHref = link.href; link.href='https://other.example/edit'; label.click();
assert(!sessionStorage.getItem(key), 'ignore cross-origin links'); link.href=originalHref;
const base = document.createElement('base'); base.target='_blank'; document.head.appendChild(base);
label.click(); assert(!sessionStorage.getItem(key), 'ignore inherited new-tab target'); base.remove();
link.target='_self'; label.click();
assert(JSON.parse(sessionStorage.getItem(key)).y === 570, 'explicit same-tab target saves');
''', kind=kind)

    def test_user_scroll_cancels_pending_restoration(self):
        self.run_page('sessionStorage.setItem(key, JSON.stringify(state));', '''
assert(results.scrollTop === 80 && results.scrollLeft === 30, 'do not overwrite user scroll');
assert(!results.dataset.knowledgeScrollRestoring, 'release suppression on interaction');
assert(!sessionStorage.getItem(key), 'interaction does not leave stale restoration');
''', during='''
setTimeout(() => {
 results.dispatchEvent(new WheelEvent('wheel', {bubbles:true}));
 results.scrollTo({top:80,left:30,behavior:'instant'});
}, 350);
''')

    def test_invalid_and_expired_states_do_not_restore(self):
        seeds = ["'broken json'", "'null'", "JSON.stringify({...state,x:-1})",
                 "JSON.stringify({...state,y:'430'})", "JSON.stringify({...state,x:null})",
                 "JSON.stringify({...state,y:1e100})", "JSON.stringify({...state,x:1e400})",
                 "JSON.stringify({...state,savedAt:Date.now()-86400001})",
                 "JSON.stringify({...state,savedAt:Date.now()+60000})",
                 "JSON.stringify({...state,savedAt:'now'})"]
        for seed in seeds:
            with self.subTest(seed=seed):
                self.run_page('sessionStorage.setItem(key, ' + seed + ');', '''
assert(results.scrollTop === 0 && results.scrollLeft === 0, 'invalid state cannot scroll');
assert(!results.dataset.knowledgeScrollRestoring, 'invalid state cannot suppress accordion');
assert(!sessionStorage.getItem(key), 'discard invalid matching entry');
''')

    def test_other_urls_and_edit_pages_do_not_consume_list_state(self):
        for suffix in ('&page=3', '&q=different', '&list=tips'):
            with self.subTest(suffix=suffix):
                self.run_page('''
const otherUrl = url + SUFFIX;
const otherKey = 'knowledge-list-edit-scroll:' + otherUrl;
const raw = JSON.stringify({...state,url:otherUrl});
sessionStorage.setItem(otherKey, raw);
sessionStorage.setItem(key, raw);
'''.replace('SUFFIX', json.dumps(suffix)), '''
assert(results.scrollTop === 0 && results.scrollLeft === 0, 'nonmatching URL cannot scroll');
assert(sessionStorage.getItem(key) === raw && sessionStorage.getItem(otherKey) === raw, 'preserve nonmatching entries');
''')
        self.run_page('sessionStorage.setItem(key, JSON.stringify(state));', '''
assert(sessionStorage.getItem(key) === JSON.stringify(state), 'edit page cannot consume list entry');
''', setup="results.remove();")

    def test_storage_failures_do_not_throw_or_block_clicks(self):
        self.run_page('', '''
document.getElementById('label').click();
assert(!results.dataset.knowledgeScrollRestoring, 'storage failures leave no restoration');
''', setup='''
Storage.prototype.getItem = Storage.prototype.setItem = Storage.prototype.removeItem = () => {throw new Error('storage blocked');};
''')