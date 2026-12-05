import time
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from project import contact_guard
from project.models import ContactRequest


def _old_token(age=10):
    with mock.patch("project.contact_guard.time.time", return_value=time.time() - age):
        return contact_guard.make_form_token()


class ContactGuardTests(TestCase):
    def setUp(self):
        cache.clear()
        self.url = reverse("contact")
        self.base = {"name": "Юля", "email": "yulia@example.com", "text": "Скільки коштує?"}

    def _post(self, extra=None, **headers):
        return self.client.post(
            self.url, {**self.base, **(extra or {})}, format="json", **headers
        )

    @mock.patch("project.api.views.send_contact_submit_mp")
    @mock.patch("project.api.views.notify_contact")
    @mock.patch("project.api.views.send_smtp_mail_async")
    def test_human_post_keeps_where_it_came_from(self, mail, notify, mp):
        resp = self._post(
            {"form_token": _old_token(), "website": ""},
            HTTP_REFERER="https://mrcarpet24.com/catalog/product/x/?utm_x=1#top",
            HTTP_X_REAL_IP="203.0.113.7",
            HTTP_USER_AGENT="Mozilla/5.0 Test",
        )
        self.assertEqual(resp.status_code, 201)
        c = ContactRequest.objects.get()
        self.assertFalse(c.is_spam)
        self.assertEqual(c.page_url, "https://mrcarpet24.com/catalog/product/x/?utm_x=1")
        self.assertEqual(c.ip, "203.0.113.7")
        self.assertEqual(c.user_agent, "Mozilla/5.0 Test")
        self.assertEqual(c.source, "form")
        mail.assert_called_once()
        notify.assert_called_once()
        mp.assert_called_once()

    @mock.patch("project.api.views.notify_contact")
    @mock.patch("project.api.views.send_smtp_mail_async")
    def test_honeypot_is_saved_flagged_and_silent(self, mail, notify):
        resp = self._post({"form_token": _old_token(), "website": "http://spam.example"})
        self.assertEqual(resp.status_code, 201)
        c = ContactRequest.objects.get()
        self.assertTrue(c.is_spam)
        self.assertEqual(c.spam_reason, "honeypot")
        mail.assert_not_called()
        notify.assert_not_called()

    @mock.patch("project.api.views.notify_contact")
    @mock.patch("project.api.views.send_smtp_mail_async")
    def test_post_without_token_is_flagged(self, mail, notify):
        self.assertEqual(self._post().status_code, 201)
        c = ContactRequest.objects.get()
        self.assertEqual((c.is_spam, c.spam_reason), (True, "no_token"))
        mail.assert_not_called()
        notify.assert_not_called()

    def test_token_too_fast_forged_and_expired(self):
        self.assertEqual(contact_guard.check_form_token(contact_guard.make_form_token()), "too_fast")
        self.assertEqual(contact_guard.check_form_token("garbage"), "bad_token")
        self.assertEqual(contact_guard.check_form_token(_old_token(age=25 * 3600)), "token_expired")
        self.assertEqual(contact_guard.check_form_token(_old_token()), "")

    @mock.patch("project.api.views.send_contact_submit_mp")
    @mock.patch("project.api.views.notify_contact")
    @mock.patch("project.api.views.send_smtp_mail_async")
    def test_ip_limit_returns_429_with_message(self, *_):
        for _i in range(4):
            self.assertEqual(self._post({"form_token": _old_token()}, HTTP_X_REAL_IP="198.51.100.1").status_code, 201)
        resp = self._post({"form_token": _old_token()}, HTTP_X_REAL_IP="198.51.100.1")
        self.assertEqual(resp.status_code, 429)
        self.assertIn("message", resp.json())
        # another visitor is not affected
        self.assertEqual(self._post({"form_token": _old_token()}, HTTP_X_REAL_IP="198.51.100.2").status_code, 201)

    def test_forged_forwarded_for_does_not_dodge_the_limit(self):
        req = mock.Mock(META={"HTTP_X_FORWARDED_FOR": "1.2.3.4", "HTTP_X_REAL_IP": "9.9.9.9"})
        self.assertEqual(contact_guard.client_ip(req), "9.9.9.9")

    def test_text_is_capped(self):
        resp = self._post({"text": "я" * 3001, "form_token": _old_token()})
        self.assertEqual(resp.status_code, 400)

    def test_header_form_renders_traps(self):
        html = self.client.get("/").content.decode()
        self.assertIn('name="website"', html)
        self.assertIn('name="form_token"', html)
        self.assertEqual(html.count('name="form_token"'), 1)


class AuthRateLimitTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_admin_login_posts_are_capped(self):
        codes = [
            self.client.post("/admin/login/", {"username": "x", "password": "y"}, HTTP_X_REAL_IP="203.0.113.50").status_code
            for _ in range(11)
        ]
        self.assertNotIn(429, codes[:10])
        self.assertEqual(codes[10], 429)
        # another visitor and plain GETs are untouched
        self.assertNotEqual(
            self.client.post("/admin/login/", {"username": "x", "password": "y"}, HTTP_X_REAL_IP="203.0.113.51").status_code, 429
        )
        self.assertEqual(self.client.get("/admin/login/", HTTP_X_REAL_IP="203.0.113.50").status_code, 200)

    def test_api_login_limit_answers_json_message(self):
        for _ in range(10):
            self.client.post("/api/users/user_login/", {"email": "a@b.co", "password": "x"}, HTTP_X_REAL_IP="203.0.113.60")
        resp = self.client.post("/api/users/user_login/", {"email": "a@b.co", "password": "x"}, HTTP_X_REAL_IP="203.0.113.60")
        self.assertEqual(resp.status_code, 429)
        self.assertIn("message", resp.json())
