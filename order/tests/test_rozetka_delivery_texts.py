"""Who pays the delivery, ROZETKA Delivery wording, the requisites button (09.12.2026)."""

from unittest.mock import patch

from django.test import TestCase

from order.customer_contact import (
    ROZETKA_DELIVERY,
    call_script,
    carrier,
    customer_message,
    delivery_payer_line,
    handle_order_callback,
    order_checks,
    order_keyboard,
    requisites_message,
)
from order.models import Order
from order.tests.test_customer_contact import _Fixture
from project.models import ShopSettings, TelegramSettings
from project.telegram_utils import format_order_message

RD_ADDRESS = "ROZETKA Delivery, Повітряних сил пр-т, 36"
NP_ADDRESS = "Нова Пошта №12, вул. Городоцька, 359"


class _Rz(_Fixture):
    def _rz(self, **extra):
        fields = dict(
            source=Order.SOURCE_ROZETKA, rozetka_order_id=914963150 + Order.objects.count(),
            city="Київ", address=RD_ADDRESS, total_price=621,
            payment_type=Order.PAYMENT_PREPAY, rozetka_smart=True,
        )
        fields.update(extra)
        return self._order(**fields)


class PayerLineTests(_Rz, TestCase):
    def test_carrier(self):
        self.assertEqual(carrier(self._rz()), ROZETKA_DELIVERY)
        self.assertEqual(carrier(self._rz(address=NP_ADDRESS)), "Нова Пошта")
        self.assertEqual(carrier(self._order()), "Нова Пошта")

    def test_rozetka_smart(self):
        line = delivery_payer_line(self._rz())
        self.assertIn("безкоштовна (Smart), платить Rozetka", line)
        self.assertIn("З нас 18 грн", line)
        np_line = delivery_payer_line(self._rz(address=NP_ADDRESS, total_price=900))
        self.assertIn("З нас 30 грн", np_line)
        self.assertIn("третя особа", np_line)

    def test_rozetka_not_smart_never_uses_site_threshold(self):
        order = self._rz(address=NP_ADDRESS, rozetka_smart=False, total_price=621,
                         payment_type=Order.PAYMENT_CASH)
        line = delivery_payer_line(order)
        self.assertIn("Доставку оплачує покупець", line)
        self.assertNotIn("платимо ми", line)
        self.assertNotIn("1499", line)
        rd = delivery_payer_line(self._rz(rozetka_smart=False, total_price=621))
        self.assertIn("покупцю 49 грн", rd)
        self.assertIn("з нас 35 грн", rd)
        rd_big = delivery_payer_line(self._rz(rozetka_smart=False, total_price=1200))
        self.assertIn("покупцю безкоштовна", rd_big)

    def test_site_orders(self):
        self.assertIn("оплачує покупець", delivery_payer_line(self._order()))
        free = self._order(free_shipping=True, free_shipping_threshold=1499, total_price=1600)
        self.assertIn("платимо ми", delivery_payer_line(free))
        self.assertIn("від 1499 грн", delivery_payer_line(free))

    def test_card_shows_carrier_and_payer(self):
        html = format_order_message(self._rz(), event="new")
        self.assertIn("Відділення (ROZETKA Delivery):", html)
        self.assertIn("платить Rozetka", html)
        self.assertIn("Відділення НП:", format_order_message(self._order(), event="new"))


class TextsTests(_Rz, TestCase):
    def test_customer_message_and_call_script(self):
        order = self._rz()
        msg = customer_message(order)
        self.assertIn("🚚 ROZETKA Delivery: Київ, Повітряних сил пр-т, 36", msg)
        self.assertNotIn("Нова Пошта", msg)
        self.assertIn("оплата на рахунок", msg)
        script = call_script(order)
        self.assertIn("у магазин ROZETKA", script)
        self.assertIn("надішлю реквізити", script)
        self.assertNotIn("оплату вже отримали", script)

    def test_rozetka_np_not_smart(self):
        order = self._rz(address=NP_ADDRESS, rozetka_smart=False, payment_type=Order.PAYMENT_CASH)
        msg = customer_message(order)
        self.assertIn("🚚 Нова Пошта: Київ, №12, вул. Городоцька, 359", msg)
        self.assertIn("Доставка за тарифом Нової Пошти", msg)

    def test_prepay_check_line(self):
        self.assertTrue(any("Текст з реквізитами" in c for c in order_checks(self._rz())))


class RequisitesButtonTests(_Rz, TestCase):
    def setUp(self):
        TelegramSettings.objects.update_or_create(
            pk=1, defaults={"bot_token": "t", "chat_id": "-100", "is_enabled": True}
        )

    def _cq(self, data):
        return {"id": "1", "data": data, "message": {"message_id": 7, "chat": {"id": -100}}}

    def _button(self, order):
        for row in order_keyboard(order)["inline_keyboard"]:
            for b in row:
                if b["text"].startswith("💳"):
                    return b
        return None

    def test_button_only_for_prepay(self):
        self.assertIsNotNone(self._button(self._rz()))
        self.assertIsNone(self._button(self._rz(payment_type=Order.PAYMENT_CASH)))

    def test_message_text(self):
        text = requisites_message(self._rz(), "ФОП Тест\nIBAN UA00 0000")
        self.assertIn("«Ворсинка» на Rozetka", text)
        self.assertIn("ФОП Тест\nIBAN UA00 0000", text)
        self.assertIn("💰 Сума: 621 грн", text)
        self.assertIn("Призначення платежу: «Оплата за товар»", text)
        self.assertIn("🛍 Килим овальний сірий Fantasy Grey", text)
        self.assertIn("🚚 ROZETKA Delivery: Київ, Повітряних сил пр-т, 36", text)
        self.assertIn("Доставка для вас безкоштовна (Rozetka Smart)", text)
        self.assertIn("Ви обрали оплату на рахунок", text)
        # order summary goes before the bank details
        self.assertLess(text.index("🛍"), text.index("💳 Реквізити"))
        self.assertNotIn("—", text)

    @patch("project.telegram_api.answer_callback_query")
    @patch("project.telegram_api.send_message")
    def test_callback_with_and_without_requisites(self, send, answer):
        order = self._rz()
        data = self._button(order)["callback_data"]
        self.assertTrue(handle_order_callback(self._cq(data)))
        self.assertIn("не заповнені", send.call_args.args[0])
        shop = ShopSettings.load()
        shop.payment_requisites = "ФОП Тест\nIBAN UA00"
        shop.save()
        handle_order_callback(self._cq(data))
        self.assertIn("<pre>", send.call_args.args[0])
        self.assertIn("IBAN UA00", send.call_args.args[0])


class PhotoFallbackTests(TestCase):
    @patch("project.telegram_utils.requests.get")
    def test_missing_file_is_fetched_from_site(self, get):
        from io import BytesIO

        from PIL import Image

        from project.telegram_utils import _photo_jpeg

        buf = BytesIO()
        Image.new("RGB", (20, 10), (200, 0, 0)).save(buf, "PNG")
        get.return_value.content = buf.getvalue()
        get.return_value.raise_for_status.return_value = None
        blob = _photo_jpeg("products/no-such-file.png")
        self.assertTrue(blob and blob[:2] == b"\xff\xd8")
        self.assertIn("/media/products/no-such-file.png", get.call_args.args[0])


class OutOfStockTemplateTests(_Rz, TestCase):
    def setUp(self):
        TelegramSettings.objects.update_or_create(
            pk=1, defaults={"bot_token": "t", "chat_id": "-100", "is_enabled": True}
        )

    def test_text(self):
        from order.customer_contact import out_of_stock_message

        text = out_of_stock_message(self._rz())
        self.assertIn("🛍 Килим овальний сірий Fantasy Grey", text)
        self.assertIn("немає в магазині", text)
        self.assertIn("Вибачте", text)
        self.assertIn("за 2-3 дні", text)
        self.assertIn("Чи зможете трохи зачекати?", text)
        self.assertIn("Оплачувати поки не потрібно", text)  # prepay order
        self.assertLess(text.index("🛍"), text.index("немає в магазині"))
        self.assertNotIn("—", text)
        cash = out_of_stock_message(self._order())
        self.assertNotIn("Оплачувати поки", cash)
        self.assertIn("mr.Carpet", cash)

    @patch("project.telegram_api.answer_callback_query")
    @patch("project.telegram_api.send_message")
    def test_button_on_every_order(self, send, answer):
        from order.customer_contact import handle_order_callback, order_keyboard

        order = self._order()
        buttons = [b for row in order_keyboard(order)["inline_keyboard"] for b in row]
        wait = [b for b in buttons if b["text"] == "⏳ Немає в наявності"]
        self.assertEqual(len(wait), 1)
        self.assertTrue(handle_order_callback(
            {"id": "1", "data": wait[0]["callback_data"],
             "message": {"message_id": 7, "chat": {"id": -100}}}))
        self.assertIn("<pre>", send.call_args.args[0])
        self.assertIn("за 2-3 дні", send.call_args.args[0])
