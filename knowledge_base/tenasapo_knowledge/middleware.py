from django.conf import settings
from django.contrib import messages
from django.contrib.auth import SESSION_KEY, logout
from django.contrib.auth.middleware import LoginRequiredMiddleware
from django.contrib.sessions.exceptions import SessionInterrupted
from django.contrib.sessions.middleware import SessionMiddleware
from django.shortcuts import redirect
from django.urls import reverse

from .features.shared.access import is_systena_account
from .session_backend import SYSTENA_SERVER_EXPIRY, SYSTENA_SERVER_EXPIRY_MARKER


ACCOUNT_VIEW_MODE_SESSION_KEY = 'account_view_mode'
ACCOUNT_VIEW_MODES = {'demo', 'cs'}
PUBLIC_AUTH_PATH_PREFIXES = (
    '/accounts/login/',
    '/accounts/logout/',
    '/accounts/password-reset/',
    '/accounts/reset/',
)


class SafeSessionMiddleware(SessionMiddleware):
    def process_response(self, request, response):
        browser_session = False
        session = getattr(request, 'session', None)
        match = getattr(request, 'resolver_match', None)
        signed_endpoint = getattr(
            getattr(match, 'func', None), 'customer_application_signed_endpoint', False,
        )
        # Never extend a failed request or recreate a flushed/anonymous session.
        # Signed GAS endpoints do not participate in browser authentication.
        if (response.status_code < 500 and not signed_endpoint
                and session is not None and not session.is_empty()
                and SESSION_KEY in session):
            user = getattr(request, 'user', None)
            if user is not None and user.is_authenticated:
                browser_session = is_systena_account(user)
                expiry = session.get('_session_expiry')
                if browser_session:
                    if expiry != SYSTENA_SERVER_EXPIRY_MARKER:
                        session.set_expiry(SYSTENA_SERVER_EXPIRY)
                elif expiry == SYSTENA_SERVER_EXPIRY_MARKER:
                    session.set_expiry(None)
        try:
            response = super().process_response(request, response)
        except SessionInterrupted:
            return response
        if browser_session and settings.SESSION_COOKIE_NAME in response.cookies:
            # Strip only lifetime attributes; keep security/domain/path/Vary.
            cookie = response.cookies[settings.SESSION_COOKIE_NAME]
            cookie['expires'] = ''
            cookie['max-age'] = ''
        return response


class LoginRequiredExceptAssetsMiddleware(LoginRequiredMiddleware):
    def process_view(self, request, view_func, view_args, view_kwargs):
        if getattr(view_func, 'customer_application_signed_endpoint', False):
            return None
        user = getattr(request, 'user', None)
        if user and getattr(user, 'is_authenticated', False):
            mode = str(request.session.get(ACCOUNT_VIEW_MODE_SESSION_KEY) or '').strip().lower()
            effective_mode = mode if mode in ACCOUNT_VIEW_MODES else ''
            setattr(user, '_view_mode_override', effective_mode)
            if effective_mode:
                setattr(user, '_original_is_staff', user.is_staff)
                setattr(user, '_original_is_superuser', user.is_superuser)
                user.is_staff = False
                user.is_superuser = False

        path = request.path
        static_url = getattr(settings, 'STATIC_URL', '')
        media_url = getattr(settings, 'MEDIA_URL', '')

        if static_url and path.startswith(static_url):
            return None
        if media_url and path.startswith(media_url):
            return None
        for prefix in PUBLIC_AUTH_PATH_PREFIXES:
            if path.startswith(prefix):
                return None

        if user and getattr(user, 'is_authenticated', False):
            from .views import is_demo_account_expired, should_force_password_change

            if is_demo_account_expired(user):
                logout(request)
                messages.error(request, 'デモアカウントの有効期限が切れています。管理者へ連絡してください。')
                return redirect('login')

            # Public terms and their separately authorized editor must remain
            # reachable even with an initial password or no consent yet.
            match = request.resolver_match
            route_name = match.url_name if match else ''
            if route_name in {'terms_detail', 'terms_edit', 'terms_accept', 'password_change',
                              'logout', 'account_logout'}:
                return super().process_view(request, view_func, view_args, view_kwargs)
            if getattr(view_func, '__module__', '').startswith('allauth.'):
                return super().process_view(request, view_func, view_args, view_kwargs)

            from .terms import requires_terms_acceptance

            if requires_terms_acceptance(user):
                return redirect('terms_accept')

            password_change_path = reverse('password_change')
            if should_force_password_change(user, request=request) and not path.startswith(password_change_path):
                return redirect(password_change_path)

        return super().process_view(request, view_func, view_args, view_kwargs)
