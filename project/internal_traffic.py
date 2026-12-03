"""Owner / staff / test traffic: spot it at once, keep it out of stats.

The browser side (templates/includes/analytics_head.html) marks a test
browser with the ``mrc_internal=1`` cookie: a staff session sets it for a
year, ``?mrc_internal=1`` sets it on any phone. GA4 drops those hits by the
«Internal Traffic» filter. This module does the same for the server: orders
and chat conversations from such browsers are flagged as tests, so the
Telegram card says so and no GA4 / Google Ads conversion is sent for them.
"""

from __future__ import annotations

import re

INTERNAL_COOKIE = "mrc_internal"

# A name like «Тест Тестович» / «test» is a test too, whoever types it.
_TEST_NAME_RE = re.compile(r"\b(?:test|тест|тестовий|тестова|тестове)\b", re.IGNORECASE)


def _digits(phone) -> str:
    digits = re.sub(r"\D", "", str(phone or ""))
    return digits[-9:] if len(digits) >= 9 else ""


def is_internal_request(request) -> bool:
    """Staff user or a browser marked with the mrc_internal cookie."""
    if request is None:
        return False
    request = getattr(request, "_request", request)  # DRF Request -> Django
    try:
        user = getattr(request, "user", None)
        if user is not None and getattr(user, "is_staff", False):
            return True
        return (request.COOKIES or {}).get(INTERNAL_COOKIE) == "1"
    except Exception:
        return False


def _staff_contacts() -> tuple[set[str], set[str]]:
    from django.contrib.auth import get_user_model

    emails, phones = set(), set()
    model = get_user_model()
    for email, phone in model.objects.filter(is_staff=True).values_list(
        "email", "phone_number"
    ):
        if email:
            emails.add(email.strip().lower())
        if _digits(phone):
            phones.add(_digits(phone))
    return emails, phones


def test_order_reason(order, request=None) -> str:
    """Why the order looks like a test ('' when it looks real)."""
    if is_internal_request(request):
        return "оформлено з браузера власника/адміна"
    try:
        emails, phones = _staff_contacts()
    except Exception:
        emails, phones = set(), set()
    email = (getattr(order, "email", "") or "").strip().lower()
    if email and email in emails:
        return "email працівника магазину"
    phone = _digits(getattr(order, "phone", ""))
    if phone and phone in phones:
        return "телефон працівника магазину"
    name = f"{getattr(order, 'name', '') or ''} {getattr(order, 'surname', '') or ''}"
    if _TEST_NAME_RE.search(name):
        return "ім'я схоже на тестове"
    return ""
