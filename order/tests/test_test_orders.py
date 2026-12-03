"""Owner / staff test orders are flagged at checkout and kept out of stats."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase

from cart.models import Cart, CartProduct
from catalog.models import Product, ProductAttribute, Size
from order.ads_conversions import candidate_orders
from order.customer_contact import order_checks
from order.models import Order
from project.ga4_mp import send_order_placed_mp, send_order_purchase_mp
from project.internal_traffic import is_internal_request, test_order_reason


class ReasonTests(TestCase):
    def setUp(self):
        get_user_model().objects.create_user(
            email="Owner@Shop.ua", password="x",
            is_staff=True, phone_number="+380964042174",
        )

    def _order(self, **kw):
        base = dict(name="Оксана", surname="Коваль", email="buyer@example.com", phone="+380501112233")
        base.update(kw)
        return SimpleNamespace(**base)

    def test_real_buyer_is_not_a_test(self):
        self.assertEqual(test_order_reason(self._order()), "")

    def test_staff_email_and_phone(self):
        self.assertIn("email", test_order_reason(self._order(email="owner@shop.ua ")))
        self.assertIn("телефон", test_order_reason(self._order(phone="096 404 21 74")))

    def test_test_name(self):
        self.assertTrue(test_order_reason(self._order(name="Тест")))
        self.assertTrue(test_order_reason(self._order(surname="test")))
        self.assertEqual(test_order_reason(self._order(surname="Тестоєдов")), "")

    def test_internal_cookie_and_staff_session(self):
        rf = RequestFactory()
        req = rf.get("/")
        req.user = SimpleNamespace(is_staff=False)
        self.assertFalse(is_internal_request(req))
        req.COOKIES["mrc_internal"] = "1"
        self.assertTrue(is_internal_request(req))
        staff = rf.get("/")
        staff.user = SimpleNamespace(is_staff=True)
        self.assertTrue(is_internal_request(staff))
        self.assertIn("браузера", test_order_reason(self._order(), staff))
        self.assertFalse(is_internal_request(None))


@patch("order.api.views.enqueue_order_telegram")
@patch("order.api.views.enqueue_order_confirmation_email")
class CheckoutFlagTests(TestCase):
    def _checkout(self, cookies=None, name="Оксана Коваль"):
        product = Product.objects.create(title="Килим", slug=f"kylym-t-{Product.objects.count()}")
        attr = ProductAttribute.objects.create(
            product=product, size=Size.objects.create(title="1.6 x 2.3"), price=1600, quantity=5
        )
        cart = Cart.objects.create()
        CartProduct.objects.create(cart=cart, product_attr=attr, quantity=1)
        session = self.client.session
        session["cart_id"] = cart.id
        session.save()
        for key, value in (cookies or {}).items():
            self.client.cookies[key] = value
        response = self.client.post(
            "/api/create-order/",
            {"name": name, "phone": "+380501112233", "city": "Київ",
             "address": "Відділення 1", "payment_method": "cash"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        return Order.objects.get(order_number=response.json()["order_number"])

    def test_real_order_is_not_flagged(self, *_):
        order = self._checkout()
        self.assertFalse(order.is_test)
        self.assertFalse(any("ТЕСТОВЕ" in line for line in order_checks(order)))

    def test_internal_browser_order_is_flagged_and_skipped(self, *_):
        order = self._checkout(cookies={"mrc_internal": "1"})
        self.assertTrue(order.is_test)
        self.assertIn("браузера", order.test_reason)
        self.assertTrue(order_checks(order)[0].startswith("🧪 ТЕСТОВЕ"))
        with patch("project.ga4_mp.send_mp_purchase") as send:
            self.assertFalse(send_order_placed_mp(order))
            self.assertFalse(send_order_purchase_mp(order, force=True))
        send.assert_not_called()

    def test_test_orders_never_go_to_ads_export(self, *_):
        order = self._checkout(cookies={"mrc_internal": "1"})
        Order.objects.filter(pk=order.pk).update(status=Order.STATUS_COMPLETED, gclid="abc")
        self.assertFalse(candidate_orders().filter(pk=order.pk).exists())
        Order.objects.filter(pk=order.pk).update(is_test=False)
        self.assertTrue(candidate_orders().filter(pk=order.pk).exists())
