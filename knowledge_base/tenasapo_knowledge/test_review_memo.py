"""Dedicated memo writes must never act as approval, remand, or article edits."""

from unittest.mock import patch

from django.core import mail
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser, Group
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse

from .models import KnowledgeArticle, TipsArticle
from .views import ReviewMemoView, can_edit_review_memo


class ReviewMemoTests(TestCase):
    kinds = (('faq', KnowledgeArticle), ('tips', TipsArticle))

    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.reviewer = users.objects.create_user(username='memo-reviewer')
        cls.reviewer.groups.add(Group.objects.get_or_create(name='レビュアー')[0])
        cls.creator = users.objects.create_user(username='memo-creator', email='creator@example.invalid')
        cls.editor = users.objects.create_user(username='memo-editor', is_staff=True)
        cls.admin = users.objects.create_user(username='memo-admin', is_superuser=True)
        cls.customer = users.objects.create_user(username='memo-customer')
        cls.customer.groups.add(Group.objects.get_or_create(name='カスタマー')[0])
        cls.demo = users.objects.create_user(username='memo-demo')
        cls.demo.groups.add(Group.objects.get_or_create(name='demo')[0])

    def setUp(self):
        self.client.force_login(self.reviewer)

    def make_item(self, model, **values):
        return model.objects.create(title='対象', body='本文', created_by=self.creator,
                                    reviewer_comment='既存', ai_review='AI', **values)

    def url(self, kind, item):
        return reverse('review_memo', args=[kind, item.pk])

    def snapshot(self, item):
        return type(item).objects.filter(pk=item.pk).values().get()

    def test_all_states_change_only_comment_without_notifications(self):
        for kind, model in self.kinds:
            for state in ('registered', 'corrected', 'remanded', 'approved'):
                with self.subTest(kind=kind, state=state):
                    item = self.make_item(
                        model, is_approved=state == 'approved', is_corrected=state == 'corrected',
                        remand_reason='修正理由' if state in ('corrected', 'remanded') else '',
                        approved_by=self.reviewer if state == 'approved' else None,
                        approved_by_name='承認者' if state == 'approved' else '',
                        is_published=False, visible_to_customer=False, standard_contract_only=True,
                    )
                    before = self.snapshot(item)
                    with patch('tenasapo_knowledge.views._build_review_mail_draft_redirect_url') as draft, \
                            patch('django.core.mail.EmailMessage.send') as send, \
                            patch('requests.sessions.Session.request') as network:
                        response = self.client.post(self.url(kind, item), {
                            'reviewer_comment': ' \n <script>メモ & "確認"</script>\n二行目 \t ',
                            'body': '不正本文', 'is_approved': '1', 'ai_review': '不正AI',
                            'remand_reason': '不正理由', 'visible_to_customer': '1',
                        })
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json(), {
                        'ok': True, 'reviewer_comment': '<script>メモ & "確認"</script>\n二行目',
                    })
                    after = self.snapshot(item)
                    self.assertEqual(after.pop('reviewer_comment'), response.json()['reviewer_comment'])
                    before.pop('reviewer_comment')
                    self.assertEqual(after, before)  # Includes updated_at and every content/status field.
                    draft.assert_not_called()
                    send.assert_not_called()
                    network.assert_not_called()
                    self.assertEqual(len(mail.outbox), 0)

    def test_browser_line_endings_are_normalized(self):
        for kind, model in self.kinds:
            with self.subTest(kind=kind):
                item = self.make_item(model)
                response = self.client.post(self.url(kind, item), {
                    'reviewer_comment': ' \r\n一行目\r\n二行目\r三行目\n四行目\r\n ',
                })
                self.assertEqual(response.status_code, 200)
                expected = '一行目\n二行目\n三行目\n四行目'
                self.assertEqual(response.json()['reviewer_comment'], expected)
                item.refresh_from_db()
                self.assertEqual(item.reviewer_comment, expected)

    def test_missing_key_empty_clear_long_notes_and_method(self):
        for kind, model in self.kinds:
            with self.subTest(kind=kind):
                item = self.make_item(model)
                before = self.snapshot(item)
                self.assertEqual(self.client.post(self.url(kind, item), {}).status_code, 400)
                self.assertEqual(self.snapshot(item), before)
                for value in ('', ' \n\t ', '長いメモ' * 20000):
                    response = self.client.post(self.url(kind, item), {'reviewer_comment': value})
                    self.assertEqual(response.status_code, 200)
                    item.refresh_from_db()
                    self.assertEqual(item.reviewer_comment, value.strip())
                    self.assertEqual(item.updated_at, before['updated_at'])
                for method in ('get', 'put', 'delete'):
                    self.assertEqual(getattr(self.client, method)(self.url(kind, item)).status_code, 405)

    def test_permissions_ui_and_api_match(self):
        for user in (self.creator, self.editor, self.admin, self.customer, self.demo):
            self.client.force_login(user)
            for kind, model in self.kinds:
                for state in ('registered', 'corrected', 'remanded', 'approved'):
                    with self.subTest(user=user.username, kind=kind, state=state):
                        item = self.make_item(model, is_approved=state == 'approved',
                                              is_corrected=state == 'corrected',
                                              remand_reason='理由' if state == 'remanded' else '')
                        before = self.snapshot(item)
                        self.assertFalse(can_edit_review_memo(user))
                        self.assertEqual(self.client.post(self.url(kind, item), {
                            'reviewer_comment': '禁止',
                        }).status_code, 403)
                        self.assertEqual(self.snapshot(item), before)
            if user in (self.editor, self.admin):
                response = self.client.get(reverse('review_list'))
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, 'id="reviewMemoForm"')
                self.assertNotContains(response, 'class="btn btn-outline-secondary btn-sm text-nowrap review-memo-open-btn"')

    def test_forced_demo_cs_and_mixed_roles_are_denied(self):
        item = self.make_item(KnowledgeArticle)
        for mode in ('demo', 'cs'):
            with self.subTest(mode=mode):
                session = self.client.session
                session['account_view_mode'] = mode
                session.save()
                self.assertEqual(self.client.post(self.url('faq', item), {
                    'reviewer_comment': '禁止',
                }).status_code, 403)
        for user in (self.demo, self.customer):
            user.groups.add(Group.objects.get(name='レビュアー'))
            self.assertFalse(can_edit_review_memo(user))
            self.client.force_login(user)
            session = self.client.session
            session.pop('account_view_mode', None)
            session.save()
            response = self.client.get(reverse('review_list'))
            self.assertNotContains(response, 'id="reviewMemoForm"')
            self.assertEqual(self.client.post(self.url('faq', item), {
                'reviewer_comment': '禁止',
            }).status_code, 403)

    def test_anonymous_csrf_bad_kind_missing_deleted_and_kind_isolation(self):
        faq = self.make_item(KnowledgeArticle)
        tip = self.make_item(TipsArticle)
        # Same integer IDs in separate models must never redirect a write to the other kind.
        self.assertEqual(faq.pk, tip.pk)
        self.client.post(self.url('tips', tip), {'reviewer_comment': 'Tipsだけ'})
        faq.refresh_from_db()
        self.assertEqual(faq.reviewer_comment, '既存')
        for kind in ('bad', 'FAQ', 'tip'):
            self.assertEqual(self.client.post(reverse('review_memo', args=[kind, faq.pk]), {
                'reviewer_comment': '禁止',
            }).status_code, 404)
        for kind, model in self.kinds:
            item = self.make_item(model)
            url = self.url(kind, item)
            item.delete()
            self.assertEqual(self.client.post(url, {'reviewer_comment': '削除後'}).status_code, 404)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.reviewer)
        self.assertEqual(csrf.post(self.url('faq', faq), {'reviewer_comment': '禁止'}).status_code, 403)
        csrf.get(reverse('review_list'))
        token = csrf.cookies['csrftoken'].value
        response = csrf.post(self.url('faq', faq), {
            'reviewer_comment': 'CSRFあり', 'csrfmiddlewaretoken': token,
        })
        self.assertEqual(response.status_code, 200)
        self.client.logout()
        before = self.snapshot(faq)
        self.assertEqual(self.client.post(self.url('faq', faq), {'reviewer_comment': '禁止'}).status_code, 302)
        request = RequestFactory().post(self.url('faq', faq), {'reviewer_comment': '禁止'})
        request.user = AnonymousUser()
        self.assertEqual(ReviewMemoView.as_view()(request, kind='faq', pk=faq.pk).status_code, 403)
        self.assertEqual(self.snapshot(faq), before)

    def test_browser_line_endings_are_normalized_for_both_kinds(self):
        for kind, model in self.kinds:
            item = self.make_item(model)
            response = self.client.post(self.url(kind, item), {
                'reviewer_comment': ' \r\n一行目\r\n二行目\r三行目\n ',
            })
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['reviewer_comment'], '一行目\n二行目\n三行目')
            item.refresh_from_db()
            self.assertEqual(item.reviewer_comment, '一行目\n二行目\n三行目')
