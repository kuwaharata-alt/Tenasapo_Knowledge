"""Real edit requests retain the validated list destination across submissions."""

from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from django.test import TestCase
from django.urls import reverse

from .test_knowledge_block_forms import KnowledgeBlockFormFixture, SECTION, SPECS
from .test_knowledge_list_pagination import PaginationDOM


class KnowledgeEditReturnTests(KnowledgeBlockFormFixture, TestCase):
    def setUp(self):
        super().setUp()
        for target in ('socket.socket.connect', 'socket.socket.connect_ex',
                       'urllib.request.urlopen', 'requests.sessions.Session.request'):
            guard = self.enterContext(patch(target, side_effect=AssertionError('live network forbidden')))
            self.addCleanup(guard.assert_not_called)

    def cases(self):
        for model, prefix, _, _ in SPECS:
            item = model.objects.create(title='編集前', body=SECTION, created_by=self.user)
            yield model, prefix, item, reverse(prefix + '_edit', args=[item.pk])

    def assert_destination(self, response, prefix, destination):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(str(response.context['return_to']), destination)
        dom = PaginationDOM(response.content.decode())
        main, = [index for index, node in dom.find('form')
                 if node['attrs'].get('id') == ('articleMainForm' if prefix == 'article' else 'tipsMainForm')]
        hidden, = [node['attrs'] for _, node in dom.find('input', within=main)
                   if node['attrs'].get('name') == 'next']
        self.assertEqual(hidden, {'type': 'hidden', 'name': 'next', 'value': destination})
        self.assertTrue(any(node['attrs'].get('href') == destination
                            for _, node in dom.find('a', within=main)))
        self.assertTemplateNotUsed(response, 'includes/knowledge_list_edit_scroll.html')

    def test_real_edit_get_invalid_post_and_success_preserve_page_and_filters(self):
        for model, prefix, item, edit_url in self.cases():
            with self.subTest(prefix=prefix):
                destination = reverse(prefix + '_list') + '?' + urlencode({
                    'page': '2', 'q': '日本語 & "検索"', 'category': 'PC/設定',
                    'tags': ['one', 'two'], 'target_os': 'Windows PC',
                }, doseq=True)
                response = self.client.get(edit_url, {'next': destination})
                self.assert_destination(response, prefix, destination)
                # Submit to the bare edit URL: retaining the GET query is not enough.
                invalid = self.client.post(edit_url, self.payload(title='', next=destination))
                self.assertTrue(invalid.context['form'].errors)
                self.assert_destination(invalid, prefix, destination)
                response = self.client.post(edit_url, self.payload(title='編集後', next=destination))
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.url, destination)
                item.refresh_from_db()
                self.assertEqual(item.title, '編集後')

    def test_actual_page_two_edit_link_and_return_keep_filtered_page(self):
        query = '対象 & 日本語'
        for model, prefix, _, _ in SPECS:
            with self.subTest(prefix=prefix):
                for _ in range(21):
                    model.objects.create(
                        title=query + ' 編集前', body=SECTION, created_by=self.user,
                        category='PC/設定', target_os='Windows PC 11', expires_on=None,
                    )
                destination = reverse(prefix + '_list') + '?' + urlencode({
                    'page': '2', 'q': query, 'category': 'PC/設定', 'target_os': 'Windows PC',
                    'extra': ['a&b', '日本語', ''],
                }, doseq=True)
                listing = self.client.get(destination)
                self.assertEqual(listing.status_code, 200)
                self.assertEqual(listing.context['page_obj'].number, 2)
                self.assertEqual(listing.context['paginator'].count, 21)
                self.assertTemplateUsed(listing, 'includes/knowledge_list_edit_scroll.html')
                links = [node['attrs']['href'] for _, node in PaginationDOM(listing.content.decode()).find('a')
                         if 'data-knowledge-edit-link' in node['attrs']]
                self.assertEqual(len(links), 1)
                self.assertEqual(parse_qs(urlsplit(links[0]).query)['next'], [destination])
                self.assert_destination(self.client.get(links[0]), prefix, destination)
                edit_path = urlsplit(links[0]).path
                self.assert_destination(self.client.post(edit_path, self.payload(title='', next=destination)),
                                        prefix, destination)
                response = self.client.post(edit_path, self.payload(title=query + ' 編集後', next=destination))
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.url, destination)
                returned = self.client.get(response.url)
                self.assertEqual(returned.context['page_obj'].number, 2)
                self.assertEqual(returned.context['paginator'].count, 21)

    def test_safe_fallback_for_missing_external_and_unsafe_destinations(self):
        for _, prefix, _, edit_url in self.cases():
            fallback = reverse(prefix + '_list')
            for candidate in ('', 'https://evil.example/list?page=2', '//evil.example/list',
                              'javascript:alert(1)', '/\\evil.example/list', '///evil.example/list'):
                with self.subTest(prefix=prefix, candidate=candidate):
                    self.assert_destination(self.client.get(edit_url, {'next': candidate}), prefix, fallback)
                    response = self.client.post(edit_url, self.payload(next=candidate))
                    self.assertEqual(response.status_code, 302)
                    self.assertEqual(response.url, fallback)
                    invalid = self.client.post(edit_url, self.payload(title='', next=candidate))
                    self.assert_destination(invalid, prefix, fallback)

    def test_post_precedence_get_compatibility_and_https_safety(self):
        for _, prefix, _, edit_url in self.cases():
            destination = reverse(prefix + '_list') + '?page=2&q=original'
            queried = edit_url + '?' + urlencode({'next': destination})
            with self.subTest(prefix=prefix):
                self.assert_destination(self.client.post(queried, self.payload(title='')), prefix, destination)
                response = self.client.post(queried, self.payload())
                self.assertEqual(response.url, destination)
                response = self.client.post(queried, self.payload(next='https://evil.example/'))
                self.assertEqual(response.url, reverse(prefix + '_list'))
                safe = 'https://testserver' + destination
                self.assert_destination(self.client.get(edit_url, {'next': '  ' + safe + '  '}, secure=True), prefix, safe)
                response = self.client.post(edit_url, self.payload(next='http://testserver' + destination), secure=True)
                self.assertEqual(response.url, reverse(prefix + '_list'))