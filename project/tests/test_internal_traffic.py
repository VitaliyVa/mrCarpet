"""GA4: owner/staff visits are tagged internal; hidden (prefetched) pages send nothing."""

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings


@override_settings(GA4_MEASUREMENT_ID="G-TEST123", GTM_CONTAINER_ID="")
class InternalTrafficTests(TestCase):
    def test_visitor_is_not_internal_by_default(self):
        html = self.client.get("/").content.decode()
        self.assertIn("var staff = false;", html)
        self.assertIn("traffic_type: window.__mrInternal ? 'internal' : undefined", html)

    def test_staff_is_internal(self):
        user = get_user_model().objects.create_user("o@example.com", "x", is_staff=True)
        self.client.force_login(user)
        html = self.client.get("/").content.decode()
        self.assertIn("var staff = true;", html)

    def test_ga_waits_until_page_is_visible(self):
        html = self.client.get("/").content.decode()
        self.assertIn("document.visibilityState === 'visible'", html)
        self.assertIn("prerenderingchange", html)
