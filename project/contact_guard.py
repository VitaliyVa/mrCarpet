"""Guard and context for public forms (contact, stock inquiry, newsletter).

Why this exists: a contact message used to carry only name, email and text, so
a stranger's message could not be tied to a page, a visit or a bot. Now every
message keeps where it came from (page, referrer, ad click, GA4 client id, IP,
browser) and obvious bots are caught without a captcha:

* honeypot: a field real people never see, bots fill every field;
* signed form token: the page puts a timestamped token into the form, the
  API refuses a post that has none (a script that posts straight to the API
  never loaded the page) or one sent faster than a person can type.

Flagged messages are still saved (is_spam, reason) so a real lead caught by
mistake can be found in the admin, but they do not ping Telegram and do not
get the auto-reply email (which would turn the form into a mail cannon).
"""

from __future__ import annotations

import time
from urllib.parse import urlsplit, urlunsplit

from django.conf import settings
from django.core import signing
from rest_framework.throttling import SimpleRateThrottle

TOKEN_SALT = "project.contact_guard"
TOKEN_MAX_AGE = 24 * 60 * 60  # a form left open for a day is stale
TOKEN_MIN_AGE = 3  # seconds: nobody types name, email and text faster

HONEYPOT_FIELD = "website"
TOKEN_FIELD = "form_token"


def client_ip(request) -> str:
    """Visitor IP. X-Real-IP is set by our nginx from the TCP peer.

    X-Forwarded-For is not used: nginx appends to whatever the visitor sent,
    so its first entry can be forged to dodge limits.
    """
    real = (request.META.get("HTTP_X_REAL_IP") or "").strip()
    if real:
        return real
    return request.META.get("REMOTE_ADDR") or ""


def make_form_token() -> str:
    return signing.dumps({"t": int(time.time())}, salt=TOKEN_SALT)


def check_form_token(token) -> str:
    """'' when the token is fine, else a short reason."""
    token = (token or "").strip() if isinstance(token, str) else ""
    if not token:
        return "no_token"
    try:
        data = signing.loads(token, salt=TOKEN_SALT, max_age=TOKEN_MAX_AGE)
    except signing.SignatureExpired:
        return "token_expired"
    except signing.BadSignature:
        return "bad_token"
    issued = data.get("t") if isinstance(data, dict) else None
    if not isinstance(issued, int):
        return "bad_token"
    if time.time() - issued < TOKEN_MIN_AGE:
        return "too_fast"
    return ""


def spam_reason(data) -> str:
    """Reason a submission looks automated, '' when it looks human."""
    trap = data.get(HONEYPOT_FIELD)
    if trap not in (None, "", [], False):
        return "honeypot"
    return check_form_token(data.get(TOKEN_FIELD))


def _clean_url(raw: str, limit: int = 500) -> str:
    """URL without fragment and credentials, capped to the column size."""
    raw = (raw or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return ""
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, host, parts.path, parts.query, ""))[:limit]


def request_meta(request) -> dict:
    """Where a form post came from, for ContactRequest-like models."""
    from project.ad_attribution import read_cookie

    ads = {}
    try:
        ads = read_cookie(request) or {}
    except Exception:
        ads = {}
    click = ads.get("gclid") or ads.get("gbraid") or ads.get("wbraid") or ""
    ga = (request.COOKIES.get("_ga") or "").strip().split(".")
    ga_client = f"{ga[-2]}.{ga[-1]}" if len(ga) >= 4 and ga[-2].isdigit() and ga[-1].isdigit() else ""
    ip = client_ip(request)
    return {
        "page_url": _clean_url(request.META.get("HTTP_REFERER", "")),
        "ip": ip or None,
        "user_agent": (request.META.get("HTTP_USER_AGENT") or "")[:300],
        "accept_language": (request.META.get("HTTP_ACCEPT_LANGUAGE") or "")[:100],
        "utm_source": str(ads.get("utm_source") or "")[:150],
        "utm_medium": str(ads.get("utm_medium") or "")[:150],
        "utm_campaign": str(ads.get("utm_campaign") or "")[:150],
        "ad_click_id": str(click)[:255],
        "ga_client_id": ga_client,
    }


class _IpThrottle(SimpleRateThrottle):
    """Per-IP limit using the real visitor IP (see client_ip)."""

    def get_cache_key(self, request, view):
        return self.cache_format % {
            "scope": self.scope,
            "ident": client_ip(request) or "unknown",
        }


class FormBurstThrottle(_IpThrottle):
    scope = "form_burst"


class FormHourThrottle(_IpThrottle):
    scope = "form_hour"


FORM_THROTTLES = [FormBurstThrottle, FormHourThrottle]
