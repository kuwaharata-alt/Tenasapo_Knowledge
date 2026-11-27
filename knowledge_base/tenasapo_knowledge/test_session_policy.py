"""Session policy regressions. Run ONLY with config.settings_ci (memory DB).

The Google entry point below mocks the provider, runs the existing adapter and
auth.login(), and never contacts Google. The real CI middleware is retained.
"""

import hashlib
import hmac
import time
import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from asgiref.sync import async_to_sync
from django.conf import settings
from django.contrib import auth
from django.contrib.auth.decorators import login_not_required
from django.contrib.auth.models import AnonymousUser, Group
from django.contrib.sessions.backends.db import SessionStore as OriginalDBSessionStore
from django.contrib.sessions.models import Session
from django.http import HttpResponse, JsonResponse
from django.test import Client, RequestFactory, TestCase, TransactionTestCase, override_settings
from django.urls import path, reverse
from django.utils import timezone

from .adapters import ExistingUserGoogleAdapter
from .features.shared.access import SYSTENA_GROUP_NAME, is_systena_account
from .middleware import SafeSessionMiddleware
from .models import UserProfile
from .session_backend import (
    SYSTENA_SERVER_EXPIRY, SYSTENA_SERVER_EXPIRY_MARKER, SessionStore,
)
from .views import can_switch_account_view_mode


@login_not_required
def probe(request):
    return JsonResponse({'authenticated': request.user.is_authenticated})


@login_not_required
def normal_login(request):
    user = auth.authenticate(request, username=request.POST['username'], password='session-test')
    if user is None:
        return HttpResponse(status=403)
    auth.login(request, user)
    return HttpResponse()


@login_not_required
def mock_google_login(request):
    user = auth.get_user_model().objects.get(username=request.POST['username'])
    sociallogin = SimpleNamespace(
        user=user, is_existing=True,
        account=SimpleNamespace(provider='google', uid='offline-google', extra_data={}),
    )
    ExistingUserGoogleAdapter().pre_social_login(request, sociallogin)
    auth.login(request, user, backend='allauth.account.auth_backends.AuthenticationBackend')
    return HttpResponse()


@login_not_required
def logout(request):
    auth.logout(request)
    return HttpResponse()


def change_own_password(request):
    request.user.set_password('changed-session-test')
    request.user.save(update_fields=['password'])
    auth.update_session_auth_hash(request, request.user)
    return HttpResponse()


urlpatterns = [
    # The existing consent gate exempts terms_detail, but still checks demo expiry.
    path('probe/', probe, name='terms_detail'),
    path('accounts/login/', normal_login, name='login'),
    path('accounts/google/mock/', mock_google_login),
    path('accounts/logout/', logout, name='logout'),
    path('accounts/password-reset/change/', change_own_password, name='password_change'),
]


@override_settings(
    ROOT_URLCONF=__name__, PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'],
)
class SessionPolicyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = auth.get_user_model()
        cls.systena = users.objects.create_user('session-systena', password='session-test',
                                                email='session@systena.co.jp')
        cls.customer = users.objects.create_user('session-customer', password='session-test',
                                                 email='session@example.test')
        UserProfile.objects.create(user=cls.systena, user_type=UserProfile.USER_TYPE_SYSTENA)
        UserProfile.objects.create(user=cls.customer, user_type=UserProfile.USER_TYPE_CUSTOMER)

    def setUp(self):
        self.factory = RequestFactory()
        self.middleware = SafeSessionMiddleware(lambda request: HttpResponse())

    def request(self, user=None, session=None):
        request = self.factory.get('/')
        request.user = AnonymousUser() if user is None else user
        request.session = SessionStore() if session is None else session
        if request.session.session_key:
            request.COOKIES[settings.SESSION_COOKIE_NAME] = request.session.session_key
        return request

    def authenticated_request(self, user):
        request = self.request(user)
        auth.login(request, user, backend='django.contrib.auth.backends.ModelBackend')
        return request

    def login(self, user, google=False):
        browser = Client()
        response = browser.post('/accounts/google/mock/' if google else '/accounts/login/',
                                {'username': user.username})
        self.assertEqual(response.status_code, 200)
        return browser, response

    def assert_cookie_policy(self, response, systena):
        cookie = response.cookies[settings.SESSION_COOKIE_NAME]
        self.assertTrue(cookie.value)
        if systena:
            self.assertEqual(cookie['expires'], '')
            self.assertEqual(cookie['max-age'], '')
        else:
            self.assertTrue(cookie['expires'])
            self.assertEqual(cookie['max-age'], 1800)
        return cookie

    def test_ci_uses_real_middleware_and_memory_db(self):
        self.assertEqual(settings.DATABASES['default']['ENGINE'], 'django.db.backends.sqlite3')
        self.assertIn('mode=memory', settings.DATABASES['default']['NAME'])
        self.assertEqual(settings.SESSION_ENGINE, 'tenasapo_knowledge.session_backend')
        self.assertEqual(settings.SESSION_COOKIE_AGE, 1800)
        self.assertTrue(settings.SESSION_SAVE_EVERY_REQUEST)
        self.assertIn('tenasapo_knowledge.middleware.SafeSessionMiddleware', settings.MIDDLEWARE)

    def test_profile_is_authoritative_group_fallback_only_without_profile(self):
        group, _ = Group.objects.get_or_create(name=SYSTENA_GROUP_NAME)
        self.customer.groups.add(group)
        unknown = auth.get_user_model().objects.create_user('session-unknown')
        group_only = auth.get_user_model().objects.create_user('session-group-only')
        group_only.groups.add(group)
        for user, expected in ((None, False), (AnonymousUser(), False), (unknown, False),
                               (self.customer, False), (self.systena, True), (group_only, True)):
            with self.subTest(user=str(user)):
                self.assertEqual(is_systena_account(user), expected)
                if user is not None:
                    self.assertEqual(can_switch_account_view_mode(user), expected)
        UserProfile.objects.create(user=group_only, user_type='unknown')
        group_only = auth.get_user_model().objects.get(pk=group_only.pk)
        self.assertFalse(is_systena_account(group_only))

    def test_admin_has_no_automatic_inclusion_or_exclusion(self):
        admin = auth.get_user_model().objects.create_superuser('session-admin', password='session-test')
        self.assertFalse(is_systena_account(admin))
        _, response = self.login(admin)
        self.assert_cookie_policy(response, False)
        UserProfile.objects.create(user=admin, user_type=UserProfile.USER_TYPE_SYSTENA)
        _, response = self.login(admin)
        self.assert_cookie_policy(response, True)

    def test_normal_and_mock_google_login_apply_on_first_response(self):
        for user in (self.systena, self.customer):
            for google in (False, True):
                with self.subTest(user=user.username, google=google):
                    browser, response = self.login(user, google)
                    systena = user.pk == self.systena.pk
                    cookie = self.assert_cookie_policy(response, systena)
                    row = Session.objects.get(session_key=cookie.value)
                    self.assertEqual(row.get_decoded()[auth.SESSION_KEY], str(user.pk))
                    if systena:
                        self.assertEqual(row.expire_date, SYSTENA_SERVER_EXPIRY)
                    else:
                        self.assertAlmostEqual((row.expire_date - timezone.now()).total_seconds(),
                                               1800, delta=5)
                    if google:
                        self.assertEqual(row.get_decoded()['auth_provider'], 'google')
                    self.assertTrue(browser.get('/probe/').json()['authenticated'])

    def test_existing_default_db_auth_session_is_upgraded_without_relogin(self):
        old = OriginalDBSessionStore()
        old.update({auth.SESSION_KEY: str(self.systena.pk),
                    auth.BACKEND_SESSION_KEY: 'django.contrib.auth.backends.ModelBackend',
                    auth.HASH_SESSION_KEY: self.systena.get_session_auth_hash()})
        old.save()
        browser = Client()
        browser.cookies[settings.SESSION_COOKIE_NAME] = old.session_key
        response = browser.get('/probe/')
        self.assertTrue(response.json()['authenticated'])
        cookie = self.assert_cookie_policy(response, True)
        self.assertEqual(cookie.value, old.session_key)
        self.assertEqual(Session.objects.get(session_key=old.session_key).expire_date,
                         SYSTENA_SERVER_EXPIRY)
        # Both directions use the same signing salt and serialized DB format.
        self.assertEqual(OriginalDBSessionStore(old.session_key)[auth.SESSION_KEY], str(self.systena.pk))

    def test_real_db_load_and_authentication_after_31_minutes_and_over_one_day(self):
        for advance in (timedelta(minutes=31), timedelta(days=2)):
            for user in (self.systena, self.customer):
                with self.subTest(advance=advance, user=user.username):
                    browser, response = self.login(user)
                    key = response.cookies[settings.SESSION_COOKIE_NAME].value
                    with patch('django.utils.timezone.now', return_value=timezone.now() + advance):
                        loaded = SessionStore(key).load()
                        expected = user.pk == self.systena.pk
                        self.assertEqual(auth.SESSION_KEY in loaded, expected)
                        response = browser.get('/probe/')
                        self.assertEqual(response.json()['authenticated'], expected)
                        if expected:
                            self.assert_cookie_policy(response, True)

    def test_customer_activity_still_refreshes_rolling_30_minutes(self):
        browser, response = self.login(self.customer)
        key = response.cookies[settings.SESSION_COOKIE_NAME].value
        initial_expiry = Session.objects.get(session_key=key).expire_date
        with patch('django.utils.timezone.now', return_value=timezone.now() + timedelta(minutes=20)):
            self.assert_cookie_policy(browser.get('/probe/'), False)
        self.assertGreater(Session.objects.get(session_key=key).expire_date,
                           initial_expiry + timedelta(minutes=19))

    def test_real_affiliation_ignores_cs_and_demo_display_modes(self):
        for user in (self.systena, self.customer):
            for mode in ('cs', 'demo'):
                with self.subTest(user=user.username, mode=mode):
                    browser, _ = self.login(user)
                    session = browser.session
                    session['account_view_mode'] = mode
                    session.save()
                    response = browser.get('/probe/')
                    self.assertTrue(response.json()['authenticated'])
                    self.assert_cookie_policy(response, user.pk == self.systena.pk)
                    actual_user = auth.get_user_model().objects.get(pk=user.pk)
                    actual_user._view_mode_override = mode
                    self.assertEqual(is_systena_account(actual_user), user.pk == self.systena.pk)

    def test_affiliation_change_resets_only_dedicated_marker(self):
        browser, _ = self.login(self.systena)
        UserProfile.objects.filter(user=self.systena).update(user_type=UserProfile.USER_TYPE_CUSTOMER)
        response = browser.get('/probe/')
        cookie = self.assert_cookie_policy(response, False)
        row = Session.objects.get(session_key=cookie.value)
        self.assertNotIn('_session_expiry', row.get_decoded())
        self.assertAlmostEqual((row.expire_date - timezone.now()).total_seconds(), 1800, delta=5)
        request = self.authenticated_request(self.customer)
        other_expiry = timezone.now() + timedelta(hours=4)
        request.session.set_expiry(other_expiry)
        self.middleware.process_response(request, HttpResponse())
        self.assertEqual(request.session.get_expiry_date(), other_expiry)

    def test_group_only_affiliation_change_resets_marker(self):
        user = auth.get_user_model().objects.create_user('session-group-change', password='session-test')
        group, _ = Group.objects.get_or_create(name=SYSTENA_GROUP_NAME)
        user.groups.add(group)
        browser, response = self.login(user)
        self.assert_cookie_policy(response, True)
        user.groups.remove(group)
        self.assert_cookie_policy(browser.get('/probe/'), False)

    def test_logout_deletes_server_session_and_does_not_restore_cookie(self):
        browser, response = self.login(self.systena)
        key = response.cookies[settings.SESSION_COOKIE_NAME].value
        response = browser.post('/accounts/logout/')
        self.assertFalse(Session.objects.filter(session_key=key).exists())
        self.assertEqual(response.cookies[settings.SESSION_COOKIE_NAME]['max-age'], 0)
        self.assertFalse(browser.get('/probe/').json()['authenticated'])

    def test_disabled_user_and_changed_auth_hash_cannot_authenticate(self):
        for change in ('disabled', 'password'):
            with self.subTest(change=change):
                user = auth.get_user_model().objects.get(pk=self.systena.pk)
                browser, response = self.login(user)
                key = response.cookies[settings.SESSION_COOKIE_NAME].value
                if change == 'disabled':
                    user.is_active = False
                else:
                    user.set_password('admin-reset-password')
                user.save()
                self.assertFalse(browser.get('/probe/').json()['authenticated'])
                if change == 'password':
                    self.assertFalse(Session.objects.filter(session_key=key).exists())
                user.is_active = True
                user.set_password('session-test')
                user.save()

    def test_update_session_auth_hash_keeps_own_session_and_invalidates_old_key(self):
        browser, response = self.login(self.systena)
        key = response.cookies[settings.SESSION_COOKIE_NAME].value
        response = browser.post('/accounts/password-reset/change/')
        self.assertEqual(response.status_code, 200)
        cookie = self.assert_cookie_policy(response, True)
        self.assertNotEqual(cookie.value, key)
        self.assertFalse(Session.objects.filter(session_key=key).exists())
        self.assertTrue(browser.get('/probe/').json()['authenticated'])

    def test_demo_deadline_still_logs_out_even_with_systena_affiliation(self):
        group, _ = Group.objects.get_or_create(name='demo')
        self.systena.groups.add(group)
        UserProfile.objects.filter(user=self.systena).update(
            demo_account_expires_at=timezone.now() + timedelta(minutes=5))
        browser, response = self.login(self.systena)
        key = response.cookies[settings.SESSION_COOKIE_NAME].value
        self.assert_cookie_policy(response, True)
        self.assertTrue(browser.get('/probe/').json()['authenticated'])
        with patch('django.utils.timezone.now', return_value=timezone.now() + timedelta(minutes=6)):
            response = browser.get('/probe/')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, '/accounts/login/')
        self.assertFalse(Session.objects.filter(session_key=key).exists())
        self.assertNotIn(auth.SESSION_KEY, browser.session)

    def test_concurrent_session_deletion_is_not_recreated(self):
        request = self.authenticated_request(self.systena)
        key = request.session.session_key
        Session.objects.filter(session_key=key).delete()
        response = HttpResponse('original response')
        self.assertIs(self.middleware.process_response(request, response), response)
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
        self.assertFalse(Session.objects.filter(session_key=key).exists())

    def test_5xx_never_changes_expiry_or_saves(self):
        for status in (500, 503):
            for marker in (False, True):
                with self.subTest(status=status, marker=marker):
                    request = self.authenticated_request(self.customer if marker else self.systena)
                    if marker:
                        request.session.set_expiry(SYSTENA_SERVER_EXPIRY)
                    request.session.save()
                    before = Session.objects.get(session_key=request.session.session_key)
                    expiry = request.session.get('_session_expiry')
                    with patch.object(request.session, 'set_expiry') as set_expiry, patch.object(
                        request.session, 'save', side_effect=AssertionError('5xx must not save'),
                    ):
                        response = self.middleware.process_response(request, HttpResponse(status=status))
                    set_expiry.assert_not_called()
                    self.assertEqual(request.session.get('_session_expiry'), expiry)
                    self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
                    after = Session.objects.get(session_key=before.session_key)
                    self.assertEqual((before.session_data, before.expire_date),
                                     (after.session_data, after.expire_date))

    @override_settings(SESSION_COOKIE_SECURE=True, SESSION_COOKIE_HTTPONLY=True,
                       SESSION_COOKIE_SAMESITE='Strict', SESSION_COOKIE_PATH='/session/',
                       SESSION_COOKIE_DOMAIN='.example.test')
    def test_cookie_security_and_unrelated_cookies_are_preserved(self):
        request = self.authenticated_request(self.systena)
        response = HttpResponse()
        response.set_cookie('other', 'keep', max_age=60)
        response = self.middleware.process_response(request, response)
        cookie = self.assert_cookie_policy(response, True)
        self.assertTrue(cookie['secure'])
        self.assertTrue(cookie['httponly'])
        self.assertEqual(cookie['samesite'], 'Strict')
        self.assertEqual(cookie['path'], '/session/')
        self.assertEqual(cookie['domain'], '.example.test')
        self.assertIn('Cookie', response['Vary'])
        self.assertEqual(response.cookies['other']['max-age'], 60)

    def test_empty_anonymous_and_flushed_sessions_are_not_promoted(self):
        for user in (AnonymousUser(), self.systena):
            with self.subTest(user=str(user)):
                request = self.request(user)
                with self.assertNumQueries(0):
                    response = self.middleware.process_response(request, HttpResponse())
                self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
                self.assertNotIn('_session_expiry', request.session)
        request = self.request()
        request.session['oauth_state'] = 'ordinary anonymous state'
        response = self.middleware.process_response(request, HttpResponse())
        self.assert_cookie_policy(response, False)
        self.assertNotIn('_session_expiry', request.session)
        for residual in (False, True):
            request = self.authenticated_request(self.systena)
            key = request.session.session_key
            request.COOKIES[settings.SESSION_COOKIE_NAME] = key
            request.session.flush()
            if residual:
                request.session['message'] = 'post-flush data, not authentication'
            response = self.middleware.process_response(request, HttpResponse())
            self.assertFalse(Session.objects.filter(session_key=key).exists())
            self.assertNotIn('_session_expiry', request.session)
            self.assertNotIn(auth.SESSION_KEY, request.session)
            if not residual:
                self.assertEqual(response.cookies[settings.SESSION_COOKIE_NAME]['max-age'], 0)

    def test_year_9999_marker_is_server_only_in_sync_and_async_backend(self):
        session = SessionStore()
        session.set_expiry(0)
        self.assertEqual(session.get_expiry_age(), 1800)  # 0 alone is insufficient.
        session.set_expiry(SYSTENA_SERVER_EXPIRY)
        self.assertEqual(session.get_expiry_date(), SYSTENA_SERVER_EXPIRY)
        self.assertTrue(session.get_expire_at_browser_close())
        self.assertTrue(async_to_sync(session.aget_expire_at_browser_close)())
        self.assertEqual(async_to_sync(session.aget_expiry_date)(), SYSTENA_SERVER_EXPIRY)
        self.assertEqual(session['_session_expiry'], SYSTENA_SERVER_EXPIRY_MARKER)
        # The real super() response must succeed on Windows, not format year 9999.
        request = self.authenticated_request(self.systena)
        self.assert_cookie_policy(self.middleware.process_response(request, HttpResponse()), True)

    def test_signed_gas_request_never_evaluates_browser_user_or_creates_cookie(self):
        from django.utils.functional import SimpleLazyObject

        def signed_view(request):
            return HttpResponse()

        signed_view.customer_application_signed_endpoint = True
        request = self.request()
        request.resolver_match = SimpleNamespace(func=signed_view)
        request.user = SimpleLazyObject(lambda: self.fail('GAS must not evaluate browser user'))
        with self.assertNumQueries(0):
            response = self.middleware.process_response(request, HttpResponse())
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
        self.assertIsNone(request.session.session_key)


@override_settings(ROOT_URLCONF='config.urls', CUSTOMER_APPLICATION_BACKEND='gas',
                   GOOGLE_WORKSPACE_DOMAIN='example.test')
class SignedGasSessionPolicyTests(TransactionTestCase):
    def test_real_signed_gas_http_request_creates_no_browser_session(self):
        actor = auth.get_user_model().objects.create_user(
            'session-gas-actor', email='session-gas@example.test', is_staff=True)
        UserProfile.objects.create(user=actor, user_type=UserProfile.USER_TYPE_SYSTENA)
        secret = 'offline-session-gas-secret-' + 's' * 40
        path = reverse('customer_application_gas_status')
        timestamp, nonce, body = str(int(time.time())), uuid.uuid4().hex, b'{}'
        canonical = '\n'.join(['nexus-gas-v1', 'production', 'POST', path,
                               timestamp, nonce, hashlib.sha256(body).hexdigest()])
        signature = hmac.new(secret.encode(), canonical.encode(), hashlib.sha256).hexdigest()
        with override_settings(CUSTOMER_APPLICATION_GAS_ACTOR_ID=str(actor.pk),
                               CUSTOMER_APPLICATION_GAS_SECRET=secret,
                               CUSTOMER_APPLICATION_GAS_MAILBOX=actor.email):
            response = self.client.post(
                path, data=body, content_type='application/json', secure=True,
                HTTP_X_NEXUS_TIMESTAMP=timestamp, HTTP_X_NEXUS_NONCE=nonce,
                HTTP_X_NEXUS_SIGNATURE=signature,
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['ok'])
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
        self.assertFalse(Session.objects.exists())