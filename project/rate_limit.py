"""Attempt limits for login, registration and password reset.

Nothing here stops a visitor from reading the site; it only caps how many
times one IP may POST to the few endpoints that guess passwords, create
accounts or send an email to an address the visitor typed. Counted in the
local-memory cache of each gunicorn process, so the real ceiling is up to
2x the numbers below (2 workers). Enough against guessing and mail cannons.
"""

from __future__ import annotations

from django.core.cache import cache
from django.http import HttpResponse, JsonResponse

from project.contact_guard import client_ip

# (path prefix, name, attempts, window in seconds)
LIMITS = (
    ("/admin/login/", "admin_login", 10, 15 * 60),
    ("/api/users/user_login/", "user_login", 10, 15 * 60),
    ("/api/users/register/", "user_register", 10, 60 * 60),
    ("/password-reset/", "password_reset", 5, 60 * 60),
)

MESSAGE = "Забагато спроб. Спробуйте пізніше."


def hit(name: str, ident: str, limit: int, window: int) -> bool:
    """Count one attempt. True when it is still within the limit."""
    key = f"rl:{name}:{ident}"
    if cache.add(key, 1, window):
        return True
    try:
        return cache.incr(key) <= limit
    except ValueError:  # key expired between add and incr
        cache.add(key, 1, window)
        return True


class AuthRateLimitMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method == "POST":
            path = request.path
            for prefix, name, limit, window in LIMITS:
                if path.startswith(prefix):
                    if not hit(name, client_ip(request) or "unknown", limit, window):
                        if path.startswith("/api/"):
                            return JsonResponse({"message": MESSAGE}, status=429)
                        return HttpResponse(MESSAGE, status=429, content_type="text/plain; charset=utf-8")
                    break
        return self.get_response(request)
