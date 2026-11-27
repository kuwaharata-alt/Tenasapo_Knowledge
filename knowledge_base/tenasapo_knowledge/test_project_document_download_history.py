"""Download auditing and private API regressions; use test_knowledge_tabs_settings.

All four explicit Drive-backed fields are temporarily replaced with memory
storage and restored on cleanup. No production DB, Drive or browser is used.
"""

import json
import os
import re
from datetime import timedelta
from unittest.mock import patch

from allauth.socialaccount.models import SocialAccount
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.files.storage import InMemoryStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError
from django.http import FileResponse, Http404
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import views
from .models import (
    ProjectDocument, ProjectDocumentDownloadHistory, ProjectDocumentRevisionHistory,
    TipsArticle, UserProfile,
)
from .test_knowledge_tabs import NoNetwork, OfflineChrome


@override_settings(PASSWORD_MANAGER_USERNAMES=['Admin', 'SystenaAdmin'])
class ProjectDocumentDownloadHistoryTests(NoNetwork, OfflineChrome, TestCase):
    def setUp(self):
        super().setUp()
        self.storage = InMemoryStorage()
        for model in (ProjectDocument, ProjectDocumentRevisionHistory):
            for field in ('file_office', 'file_pdf'):
                self.enterContext(patch.object(model._meta.get_field(field), 'storage', self.storage))
        self.factory = RequestFactory()
        users = get_user_model()
        self.admin = users.objects.create_user(username='aDmIn', is_staff=True)
        self.systena_admin = users.objects.create_user(username='sYsTeNaAdMiN', is_superuser=True)
        self.staff = users.objects.create_user(username='download-staff', is_staff=True)
        self.superuser = users.objects.create_user(username='download-root', is_superuser=True)
        self.member = users.objects.create_user(username='download-member')
        self.named_member = users.objects.create_user(username='ADMIN')
        self.profile, _ = UserProfile.objects.update_or_create(
            user=self.member, defaults={'display_name': '取得時の表示名', 'user_type': UserProfile.USER_TYPE_SYSTENA},
        )
        SocialAccount.objects.create(user=self.member, provider='google', uid='download-test-google')
        self.document = ProjectDocument.objects.create(
            title='対象ドキュメント', category='テスト',
            document_type=ProjectDocument.DOCUMENT_TYPE_PROCEDURE,
            file_office=self.upload('current.docx'), file_pdf=self.upload('current.pdf'),
        )
        self.revision = ProjectDocumentRevisionHistory.objects.create(
            document=self.document, updated_by_name='更新者', revision_note='改訂',
            file_office=self.upload('revision.docx'), file_pdf=self.upload('revision.pdf'),
        )
        self.targets = (
            ('project-document-office', self.document, 'file_office', 'office'),
            ('project-document-pdf', self.document, 'file_pdf', 'pdf'),
            ('project-document-revision-office', self.revision, 'file_office', 'office'),
            ('project-document-revision-pdf', self.revision, 'file_pdf', 'pdf'),
        )

    @staticmethod
    def upload(name):
        return SimpleUploadedFile(name, b'download test content')

    def request(self, user=None, *, data=None, mode='', path='/', method='get'):
        request = getattr(self.factory, method)(path, data or {})
        request.user = self.member if user is None else user
        request.session = {'account_view_mode': mode} if mode else {}
        return request

    def download(self, kind, obj, value='1', *, user=None):
        return views.KnowledgeFileDownloadView.as_view()(
            self.request(user, data={'download': value}), kind=kind, pk=obj.pk,
        )

    def api(self, user=None, *, pk=None, page=None, mode='', method='get'):
        return views.ProjectDocumentDownloadHistoryAPIView.as_view()(
            self.request(self.admin if user is None else user, data={'page': page} if page is not None else {},
                         mode=mode, method=method),
            pk=self.document.pk if pk is None else pk,
        )

    def history(self, **overrides):
        values = dict(document=self.document, downloaded_by=self.member,
                      downloaded_by_name='保存名', downloaded_by_username='保存ID',
                      file_type='office', filename='保存.docx', revision_label='現行版')
        values.update(overrides)
        return ProjectDocumentDownloadHistory.objects.create(**values)

    def test_four_download_kinds_record_snapshots_after_response_construction(self):
        for kind, obj, field, file_type in self.targets:
            with self.subTest(kind=kind):
                before = ProjectDocumentDownloadHistory.objects.count()

                def construct(*args, **kwargs):
                    self.assertEqual(ProjectDocumentDownloadHistory.objects.count(), before)
                    return FileResponse(*args, **kwargs)

                with patch.object(views, 'FileResponse', side_effect=construct):
                    response = self.download(kind, obj)
                self.addCleanup(response.close)
                self.assertIsInstance(response, FileResponse)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response['Content-Disposition'].startswith('attachment;'))
                row = ProjectDocumentDownloadHistory.objects.first()
                self.assertEqual(ProjectDocumentDownloadHistory.objects.count(), before + 1)
                self.assertEqual(row.document_id, self.document.pk)
                self.assertEqual(row.revision_id, self.revision.pk if obj == self.revision else None)
                self.assertEqual(row.downloaded_by_id, self.member.pk)
                self.assertEqual(row.downloaded_by_name, '取得時の表示名')
                self.assertEqual(row.downloaded_by_username, self.member.username)
                self.assertEqual(row.file_type, file_type)
                self.assertEqual(row.filename, os.path.basename(getattr(obj, field).name))
                label = '現行版' if obj == self.document else (
                    '改訂版 ' + timezone.localtime(self.revision.updated_at).strftime('%Y/%m/%d %H:%M:%S'))
                self.assertEqual(row.revision_label, label)
                self.assertIsNotNone(row.downloaded_at)
                self.assertEqual(b''.join(response.streaming_content), b'download test content')
                response.close()

    def test_truthy_parameters_and_repeated_downloads_are_not_deduplicated(self):
        for kind, obj, _, _ in self.targets:
            for value in ('1', 'true', 'yes', 'on', ' TRUE '):
                response = self.download(kind, obj, value)
                response.close()
        self.assertEqual(ProjectDocumentDownloadHistory.objects.count(), 20)

    def test_preview_and_false_parameters_never_record(self):
        for kind, obj, _, _ in self.targets:
            for value in ('', '0', 'false', 'no', 'off'):
                with self.subTest(kind=kind, value=value):
                    response = self.download(kind, obj, value)
                    self.assertTrue(response['Content-Disposition'].startswith('inline;'))
                    response.close()
        # The inline-text early return is also intentionally unaudited.
        self.document.file_office = self.upload('preview.txt')
        self.document.save()
        response = self.download('project-document-office', self.document, '')
        self.assertEqual(response.content, b'download test content')
        self.assertFalse(ProjectDocumentDownloadHistory.objects.exists())

    def test_google_and_anonymous_denials_happen_before_file_lookup(self):
        for kind, obj, _, _ in self.targets:
            for user, status in ((self.admin, 403), (AnonymousUser(), 302)):
                with self.subTest(kind=kind, user=str(user)), patch.object(
                    views, 'get_object_or_404', side_effect=AssertionError('private lookup'),
                ):
                    response = self.download(kind, obj, user=user)
                    self.assertEqual(response.status_code, status)
        self.assertFalse(ProjectDocumentDownloadHistory.objects.exists())

    def test_missing_file_and_storage_open_errors_never_record(self):
        for kind, obj, field, _ in self.targets:
            with self.subTest(kind=kind):
                name = getattr(obj, field).name
                setattr(obj, field, '')
                obj.save()
                with self.assertRaises(Http404):
                    self.download(kind, obj)
                setattr(obj, field, name)
                obj.save()
                for error in (FileNotFoundError('missing'), OSError('storage unavailable')):
                    with patch.object(self.storage, 'open', side_effect=error), self.assertRaises(type(error)):
                        self.download(kind, obj)
                self.assertFalse(ProjectDocumentDownloadHistory.objects.exists())

    def test_unknown_kind_and_missing_object_never_record(self):
        with self.assertRaises(Http404):
            self.download('unknown', self.document)
        request = self.request(data={'download': '1'})
        with self.assertRaises(Http404):
            views.KnowledgeFileDownloadView.as_view()(request, kind='project-document-pdf', pk=999999)
        self.assertFalse(ProjectDocumentDownloadHistory.objects.exists())

    def test_other_protected_files_keep_routing_and_do_not_record_document_history(self):
        # FieldFile's instance storage avoids modifying a fifth model field.
        tip = TipsArticle.objects.create(title='Tips', body='本文', pdf_file='tip.pdf')
        tip.pdf_file.storage = self.storage
        self.storage.save('tip.pdf', self.upload('tip.pdf'))
        with patch.object(views, 'get_object_or_404', return_value=tip) as lookup:
            response = self.download('tip-pdf', tip)
        lookup.assert_called_once_with(TipsArticle, pk=tip.pk)
        self.assertEqual(b''.join(response.streaming_content), b'download test content')
        response.close()
        self.assertFalse(ProjectDocumentDownloadHistory.objects.exists())

    def test_audit_write_failure_closes_response_and_propagates_for_all_four_kinds(self):
        for kind, obj, _, _ in self.targets:
            responses = []
            closers = []

            def construct(*args, **kwargs):
                closers.append(self.enterContext(patch.object(args[0], 'close', wraps=args[0].close)))
                response = FileResponse(*args, **kwargs)
                responses.append(response)
                return response

            with self.subTest(kind=kind), patch.object(views, 'FileResponse', side_effect=construct), patch.object(
                ProjectDocumentDownloadHistory.objects, 'create', side_effect=DatabaseError('audit failed'),
            ), self.assertRaisesMessage(DatabaseError, 'audit failed'):
                self.download(kind, obj)
            self.assertEqual(len(responses), 1)
            self.assertTrue(responses[0].closed)
            # InMemoryStorage uses ContentFile.close(), intentionally a no-op.
            closers[0].assert_called_once_with()
        self.assertFalse(ProjectDocumentDownloadHistory.objects.exists())

    def test_response_construction_failure_never_records(self):
        with patch.object(views, 'FileResponse', side_effect=ValueError('response failed')), self.assertRaises(ValueError):
            self.download('project-document-pdf', self.document)
        self.assertFalse(ProjectDocumentDownloadHistory.objects.exists())

    def test_snapshots_survive_user_rename_delete_and_revision_changes_delete(self):
        response = self.download('project-document-revision-pdf', self.revision)
        response.close()
        row = ProjectDocumentDownloadHistory.objects.get()
        label, filename = row.revision_label, row.filename
        self.member.username = 'renamed-login'
        self.member.save()
        self.profile.display_name = '変更後の表示名'
        self.profile.save()
        self.revision.file_pdf = self.upload('renamed.pdf')
        self.revision.save()
        ProjectDocumentRevisionHistory.objects.filter(pk=self.revision.pk).update(updated_at=timezone.now() + timedelta(days=1))
        for deleted in (False, True):
            if deleted:
                self.member.delete()
                self.revision.delete()
            row.refresh_from_db()
            self.assertEqual(row.downloaded_by_name, '取得時の表示名')
            self.assertEqual(row.downloaded_by_username, 'download-member')
            self.assertEqual(row.revision_label, label)
            self.assertEqual(row.filename, filename)
            item = json.loads(self.api().content)['history'][0]
            self.assertEqual(item['downloaded_by_name'], row.downloaded_by_name)
            self.assertEqual(item['downloaded_by_username'], row.downloaded_by_username)
            self.assertEqual(item['revision_label'], label)
            self.assertEqual(item['filename'], filename)
        self.assertIsNone(row.downloaded_by_id)
        self.assertIsNone(row.revision_id)
        self.document.delete()
        self.assertFalse(ProjectDocumentDownloadHistory.objects.exists())

    def test_display_name_falls_back_to_login_snapshot(self):
        self.profile.display_name = ''
        self.profile.save()
        request_user = get_user_model().objects.get(pk=self.member.pk)
        response = self.download('project-document-pdf', self.document, user=request_user)
        response.close()
        self.assertEqual(ProjectDocumentDownloadHistory.objects.get().downloaded_by_name, 'download-member')

    def test_api_only_upper_admins_including_anonymous_403_without_private_queries(self):
        self.history()
        for user in (self.admin, self.systena_admin):
            self.assertEqual(self.api(user).status_code, 200)
            self.client.force_login(user)
            response = self.client.get(reverse('project_document_download_history', args=[self.document.pk]))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response['Cache-Control'], 'private, no-store')
        for user in (self.staff, self.superuser, self.member, self.named_member, AnonymousUser()):
            for pk in (self.document.pk, 999999):
                with self.subTest(user=str(user), pk=pk), self.assertNumQueries(0), patch.object(
                    views, 'get_object_or_404', side_effect=AssertionError('private lookup'),
                ):
                    response = self.api(user, pk=pk)
                self.assertEqual(response.status_code, 403)
                self.assertEqual(json.loads(response.content)['ok'], False)
                self.assertEqual(response['Cache-Control'], 'private, no-store')
        self.client.logout()
        self.assertEqual(self.client.get(reverse('project_document_download_history', args=[self.document.pk])).status_code, 403)

    def test_preview_modes_deny_upper_admins_before_private_queries(self):
        for original in (self.admin, self.systena_admin):
            for mode in ('demo', 'cs'):
                for source in ('session', 'user'):
                    user = get_user_model().objects.get(pk=original.pk)
                    if source == 'user':
                        user._view_mode_override = mode
                    with self.subTest(user=user.username, mode=mode, source=source), self.assertNumQueries(0):
                        response = self.api(user, mode=mode if source == 'session' else '')
                    self.assertEqual(response.status_code, 403)
                    self.assertEqual(response['Cache-Control'], 'private, no-store')

    def test_anonymous_api_remains_403_with_production_login_middleware(self):
        from django.conf import settings

        middleware = [*settings.MIDDLEWARE,
                      'tenasapo_knowledge.middleware.LoginRequiredExceptAssetsMiddleware']
        with override_settings(MIDDLEWARE=middleware):
            response = self.client.get(reverse('project_document_download_history', args=[self.document.pk]))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response['Cache-Control'], 'private, no-store')

    def test_list_get_shows_history_menu_and_modal_only_to_upper_admins(self):
        for user in (self.admin, self.systena_admin, self.staff, self.superuser, self.member, self.named_member):
            self.client.force_login(user)
            response = self.client.get(reverse('project_document_list'))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.context['can_view_document_download_history'], user in (self.admin, self.systena_admin))
            if user in (self.admin, self.systena_admin):
                self.assertContains(response, 'data-download-history-url="' + reverse('project_document_download_history', args=[self.document.pk]) + '"')
                self.assertContains(response, 'id="downloadHistoryModal"')
            else:
                self.assertNotContains(response, 'data-download-history-url')
                self.assertNotContains(response, 'id="downloadHistoryModal"')
                self.assertNotContains(response, 'window.openDownloadHistoryModal')
        for mode in ('demo', 'cs'):
            for source in ('session', 'user'):
                user = get_user_model().objects.get(pk=self.admin.pk)
                if source == 'user':
                    user._view_mode_override = mode
                view = views.ProjectDocumentListView()
                request = self.request(user, mode=mode if source == 'session' else '')
                view.setup(request)
                # Inspect GET context even when the existing CS dispatch redirects.
                self.assertFalse(view.get(request).context_data['can_view_document_download_history'])

    def test_configured_names_are_read_dynamically_by_api_and_list_flag(self):
        with override_settings(PASSWORD_MANAGER_USERNAMES=['DOWNLOAD-STAFF']):
            self.assertEqual(self.api(self.staff).status_code, 200)
            self.assertEqual(self.api(self.admin).status_code, 403)
            self.client.force_login(self.staff)
            self.assertTrue(self.client.get(reverse('project_document_list')).context['can_view_document_download_history'])

    def test_pagination_descending_datetime_id_isolation_labels_and_no_store(self):
        timestamp = timezone.now().replace(microsecond=0)
        rows = [self.history(filename=f'{index:03}.docx') for index in range(52)]
        ProjectDocumentDownloadHistory.objects.update(downloaded_at=timestamp)
        older = self.history(filename='older.pdf', file_type='pdf')
        ProjectDocumentDownloadHistory.objects.filter(pk=older.pk).update(downloaded_at=timestamp - timedelta(days=1))
        other = ProjectDocument.objects.create(title='別ドキュメント')
        self.history(document=other, filename='isolated.docx')
        expected = [row.filename for row in reversed(rows)] + ['older.pdf']
        for parameter, number, filenames in ((None, 1, expected[:50]), ('invalid', 1, expected[:50]),
                                              ('2', 2, expected[50:]), ('999', 2, expected[50:]), ('0', 2, expected[50:])):
            with self.subTest(page=parameter):
                response = self.api(page=parameter)
                data = json.loads(response.content)
                self.assertEqual(response['Cache-Control'], 'private, no-store')
                self.assertEqual(data['title'], self.document.title)
                self.assertTrue(data['ok'])
                self.assertEqual((data['page'], data['num_pages'], data['total']), (number, 2, 53))
                self.assertEqual(data['has_previous'], number == 2)
                self.assertEqual(data['has_next'], number == 1)
                self.assertEqual([item['filename'] for item in data['history']], filenames)
                for item in data['history']:
                    self.assertEqual(set(item), {'downloaded_at', 'downloaded_by_name', 'downloaded_by_username',
                                                 'file_type', 'filename', 'revision_label'})
                    self.assertEqual(item['file_type'], 'PDF' if item['filename'] == 'older.pdf' else 'Office')
                    self.assertEqual(item['downloaded_by_name'], '保存名')
                    self.assertEqual(item['downloaded_by_username'], '保存ID')
                    self.assertEqual(item['revision_label'], '現行版')
                    date = timestamp - timedelta(days=1) if item['filename'] == 'older.pdf' else timestamp
                    self.assertEqual(item['downloaded_at'], timezone.localtime(date).strftime('%Y/%m/%d %H:%M:%S'))

    def test_empty_api_get_page_and_non_get_method(self):
        data = json.loads(self.api(page='invalid').content)
        self.assertEqual(data['history'], [])
        self.assertEqual((data['page'], data['num_pages'], data['total']), (1, 1, 0))
        self.assertFalse(data['has_previous'])
        self.assertFalse(data['has_next'])
        self.assertEqual(self.api(method='post').status_code, 405)
        self.assertEqual(self.api(self.member, method='post').status_code, 403)
        with self.assertRaises(Http404):
            self.api(pk=999999)

    def test_offline_history_modal_paging_empty_errors_races_and_safe_text(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse('project_document_list'))
        rendered = response.content.decode()
        scripts = re.findall(r'<script\b[^>]*>(.*?)</script\s*>', rendered, re.S | re.I)
        production = next(script for script in scripts if 'window.openDownloadHistoryModal' in script)
        source = re.sub(r'<script\b[^>]*>.*?</script\s*>', '', rendered, flags=re.S | re.I)
        source = re.sub(r'<link\b[^>]*>', '', source, flags=re.I)
        source = source.replace('<head>', '''<head><meta http-equiv="Content-Security-Policy"
content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'none'">''', 1)
        harness = '''<pre id="result">PENDING</pre><script>
history.replaceState(null, '', '?offline');
window.bootstrap = {Modal: {getOrCreateInstance: () => ({show() {}})}};
const assert = (value, message) => { if (!value) throw new Error(message); };
const unsafe = '<img src=x onerror="window.injected=true">';
const calls = [];
let payload = {ok:true, page:1, num_pages:2, total:51, has_previous:false, has_next:true,
 history:[{downloaded_at:'2026/11/27 10:00:00', downloaded_by_name:unsafe,
 downloaded_by_username:'member-id', file_type:'PDF', filename:unsafe, revision_label:'現行版'}]};
window.fetch = async (url, options) => {
 calls.push({url, options});
 return {ok:true, json:async () => payload};
};
</script><script>''' + production + '''</script><script>
(async () => {
try {
const button = document.querySelector('[data-download-history-url]');
const body = document.getElementById('downloadHistoryTableBody');
const previous = document.getElementById('downloadHistoryPrevious');
const next = document.getElementById('downloadHistoryNext');
const status = document.getElementById('downloadHistoryPageStatus');
button.dataset.documentTitle = unsafe;
await window.openDownloadHistoryModal(button);
assert(document.getElementById('downloadHistoryDocTitle').textContent === unsafe, 'safe title');
assert(body.rows.length === 1 && body.rows[0].cells.length === 5, 'table layout');
assert(body.rows[0].cells[1].textContent.includes(unsafe) && body.rows[0].cells[1].textContent.includes('member-id'), 'name and login ID');
assert(!body.querySelector('img') && !window.injected, 'snapshot XSS');
assert(previous.disabled && !next.disabled, 'first page navigation');
assert(status.textContent === '全51件（1 / 2ページ）', 'page count');
assert(calls[0].options.cache === 'no-store' && calls[0].options.credentials === 'same-origin', 'private fetch');
assert(new URL(calls[0].url).searchParams.get('page') === '1', 'first page URL');
payload = {...payload, page:2, has_previous:true, has_next:false};
next.click();
await new Promise(resolve => setTimeout(resolve, 0));
assert(new URL(calls[1].url).searchParams.get('page') === '2', 'next page URL');
assert(!previous.disabled && next.disabled, 'last page navigation');
payload = {...payload, page:1, has_previous:false, has_next:true};
previous.click();
await new Promise(resolve => setTimeout(resolve, 0));
assert(new URL(calls[2].url).searchParams.get('page') === '1', 'previous page URL');
payload = {...payload, history:[], num_pages:1, total:0, has_next:false};
await window.openDownloadHistoryModal(button);
assert(body.textContent.includes('ダウンロード履歴はありません。'), 'empty state');
assert(previous.disabled && next.disabled, 'empty navigation');
window.fetch = async () => ({ok:false, status:403});
await window.openDownloadHistoryModal(button);
assert(status.textContent === '取得エラー' && previous.disabled && next.disabled, 'permission error');
window.fetch = async () => {throw new Error('offline');};
await window.openDownloadHistoryModal(button);
assert(body.textContent.includes('履歴を取得できませんでした。'), 'network error');
let resolveOld;
window.fetch = () => new Promise(resolve => {resolveOld = resolve;});
const oldRequest = window.openDownloadHistoryModal(button);
window.fetch = async () => ({ok:true, json:async () => payload});
await window.openDownloadHistoryModal(button);
resolveOld({ok:true, json:async () => ({...payload, history:[{filename:'stale-file'}]})});
await oldRequest;
assert(!body.textContent.includes('stale-file'), 'stale response ignored');
document.getElementById('result').textContent = 'PASS: download history';
} catch (error) {document.getElementById('result').textContent = 'FAIL: ' + error.message;}
})();
</script>'''
        source = source.replace('</body>', harness + '</body>', 1)
        self.run_offline_page(source, expected='PASS: download history')

    def test_offline_pdf_preview_download_link_requests_audited_attachment(self):
        self.client.force_login(self.admin)
        rendered = self.client.get(reverse('project_document_list')).content.decode()
        production = rendered[rendered.index('window.openPdfModal = async function'):]
        production = production[:production.index('</script>')]
        self.run_offline_page('''<!DOCTYPE html><html><head><meta http-equiv="Content-Security-Policy"
content="default-src 'none'; script-src 'unsafe-inline'; connect-src 'none'"></head><body>
<div id="pdfModal"></div><div id="pdfModalLabel"></div><a id="pdfDownloadLink"></a>
<div id="pdfPageStack"></div><div id="pdfLoadingMsg"></div><div id="pdfModalBody"></div>
<pre id="result">PENDING</pre><script>
const bootstrap = {Modal: {getOrCreateInstance: () => ({show() {}})}};
let previewUrl;
const pdfjsLib = {getDocument(url) {previewUrl = url; return {promise:Promise.resolve({numPages:0})};}};
</script><script>''' + production + '''</script><script>
(async () => {
try {
 const url = 'https://example.test/files/project-document-pdf/1/?preserved=yes';
 await window.openPdfModal({dataset:{pdfUrl:url, pdfTitle:'PDF'}});
 const downloadUrl = new URL(document.getElementById('pdfDownloadLink').href);
 if (previewUrl !== url || downloadUrl.searchParams.get('download') !== '1'
     || downloadUrl.searchParams.get('preserved') !== 'yes') throw new Error('preview/download split');
 document.getElementById('result').textContent = 'PASS: audited PDF link';
} catch (error) {document.getElementById('result').textContent = 'FAIL: ' + error.message;}
})();
</script></body></html>''', expected='PASS: audited PDF link')