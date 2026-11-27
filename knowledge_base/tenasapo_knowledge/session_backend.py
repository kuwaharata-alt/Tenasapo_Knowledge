"""Django DB sessions with independent server and browser expiry policies."""

from datetime import datetime, timezone

from django.contrib.sessions.backends.db import SessionStore as DBSessionStore


# DB側だけの実質無期限。datetimeの最大値ではなく年初にして演算の余地を残す。
# この専用日付は所属変更時に通常の30分へ戻すための識別子も兼ねる。
SYSTENA_SERVER_EXPIRY = datetime(9999, 1, 1, tzinfo=timezone.utc)
SYSTENA_SERVER_EXPIRY_MARKER = SYSTENA_SERVER_EXPIRY.isoformat()


class SessionStore(DBSessionStore):
    """Keep Django's DB format/signing salt, authentication and deletion intact.

    Only the dedicated marker emits a browser-session cookie. In particular,
    get_expiry_date() still returns year 9999 for database persistence. Asking
    Django to format that date as a cookie first raises OSError on Windows.
    """

    def get_expire_at_browser_close(self):
        return (
            self.get('_session_expiry') == SYSTENA_SERVER_EXPIRY_MARKER
            or super().get_expire_at_browser_close()
        )

    async def aget_expire_at_browser_close(self):
        return (
            await self.aget('_session_expiry') == SYSTENA_SERVER_EXPIRY_MARKER
            or await super().aget_expire_at_browser_close()
        )