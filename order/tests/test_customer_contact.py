from unittest.mock import patch

from django.test import TestCase, override_settings

from cart.models import Cart, CartProduct
from catalog.models import Product, ProductAttribute, Size
from order.customer_contact import (
    call_script,
    customer_message,
    handle_order_callback,
    is_mobile,
    normalize_phone,
    order_checks,
    order_keyboard,
    viber_link_token,
)
from order.models import Order
from project.models import TelegramSettings
from project.telegram_utils import format_order_message

BRANCH = "Відділення №104 (до 30 кг на одне місце): вул. Карла Мікльоша, 19"


class PhoneTests(TestCase):
    def test_normalize(self):
        self.assertEqual(normalize_phone("+380 73 209 59 12"), "380732095912")
        self.assertEqual(normalize_phone("073 209 5912"), "380732095912")
        self.assertEqual(normalize_phone("12345"), "")
        self.assertTrue(is_mobile("+380 97 606 34 09"))
        self.assertFalse(is_mobile("+380 44 123 45 67"))  # Kyiv landline


class _Fixture:
    def _order(self, *, title="Килим овальний сірий Fantasy Grey 12500.16 O",
                size="1.0х2.0", stock=0, address=BRANCH, phone="+380 73 209 59 12",
                **extra):
        product = Product.objects.create(title=title, slug=f"p-{Product.objects.count()}")
        attr = ProductAttribute.objects.create(
            product=product, size=Size.objects.create(title=size), price=1400, quantity=stock
        )
        fields = dict(
            order_number=5252854628389 + Order.objects.count(),
            name="Тетяна", surname="Пуняк", phone=phone, city="Львів",
            address=address, payment_type=Order.PAYMENT_CASH, total_price=1400,
        )
        fields.update(extra)
        order = Order.objects.create(**fields)
        cart = Cart.objects.create(order=order)
        CartProduct.objects.create(cart=cart, product_attr=attr, quantity=1)
        return order


class OrderChecksTests(_Fixture, TestCase):
    def test_parcel_and_last_item(self):
        checks = order_checks(self._order())
        self.assertTrue(any(c.startswith("📦 Посилка: ~4.8 кг") for c in checks), checks)
        self.assertTrue(any("Останній на складі" in c for c in checks))
        self.assertFalse(any(c.startswith("⚠️") for c in checks), checks)

    def test_post_box_and_long_roll(self):
        box = order_checks(self._order(address="Поштомат \"Нова Пошта\" №5512: вул. Шевченка, 1"))
        self.assertTrue(any("Поштомат" in c for c in box), box)
        big = order_checks(self._order(size="2.0х3.0"))
        self.assertTrue(any("можуть не прийняти" in c for c in big), big)

    def test_bad_phone_repeat_and_history(self):
        first = self._order(status=Order.STATUS_CANCELLED)
        second = self._order(phone="0732095912")
        checks = order_checks(second)
        self.assertTrue(any("скасовано замовлень: 1" in c for c in checks), checks)
        self.assertFalse(any("дубль" in c for c in checks))  # cancelled one is not a dupe
        third = self._order(phone="+380732095912")
        self.assertTrue(any(f"№{second.order_number}" in c for c in order_checks(third)))
        self.assertTrue(any("неправильний" in c for c in order_checks(self._order(phone="+380 44 1"))))
        self.assertIsNotNone(first)

    def test_rozetka_unpaid(self):
        checks = order_checks(self._order(payment_type=Order.PAYMENT_ROZETKA_UNPAID, source="rozetka"))
        self.assertIn("⚠️ Rozetka: ще не оплачено, не відправляти", checks)

    def test_checks_in_notification(self):
        text = format_order_message(self._order())
        self.assertIn("Перевірки:", text)
        self.assertIn("📦 Посилка", text)


class TextsTests(_Fixture, TestCase):
    def test_customer_message(self):
        text = customer_message(self._order())
        self.assertRegex(text, r"(Доброго ранку|Добрий день|Добрий вечір|Вітаю), Тетяна! 👋")
        self.assertIn("Fantasy Grey 12500.16 O, 100x200 см, 1 шт.", text)
        self.assertIn("💰 1400 грн, оплата при отриманні", text)
        self.assertIn("🚚 Нова Пошта: Львів, Відділення №104: вул. Карла Мікльоша, 19", text)
        self.assertIn("✅", text)
        self.assertIn("за тарифом Нової Пошти", text)
        self.assertNotIn("—", text)

    def test_call_script(self):
        order = self._order(address="Поштомат №1: вул. Шевченка, 1")
        text = call_script(order)
        self.assertIn("розмір 1 на 2 м", text)
        self.assertIn("Уточнити під час дзвінка:", text)
        self.assertIn("Поштомат", text)
        self.assertNotIn("—", text)


@override_settings(SITE_URL="https://mrcarpet24.com")
class CallbackTests(_Fixture, TestCase):
    def setUp(self):
        TelegramSettings.objects.update_or_create(
            pk=1, defaults={"bot_token": "t", "chat_id": "-100", "is_enabled": True}
        )

    def _cq(self, data, chat=-100):
        return {"id": "1", "data": data,
                "message": {"message_id": 7, "chat": {"id": chat}}}

    @patch("project.telegram_api.answer_callback_query")
    @patch("project.telegram_api.send_message")
    def test_message_button(self, send, answer):
        order = self._order()
        self.assertTrue(handle_order_callback(self._cq(order_keyboard(order)["inline_keyboard"][0][0]["callback_data"])))
        text = send.call_args.args[0]
        self.assertRegex(text, r"<pre>(Доброго ранку|Добрий день|Добрий вечір|Вітаю), Тетяна!")
        buttons = send.call_args.kwargs["reply_markup"]["inline_keyboard"][0]
        self.assertEqual([b["text"] for b in buttons], ["Viber", "Telegram", "WhatsApp"])
        self.assertEqual(buttons[2]["url"], "https://wa.me/380732095912")

    @patch("project.telegram_api.answer_callback_query")
    @patch("project.telegram_api.send_message")
    def test_call_button_and_foreign_chat(self, send, answer):
        order = self._order()
        self.assertTrue(handle_order_callback(self._cq(f"ordcl:{order.pk}")))
        self.assertIn("Це магазин килимів mr.Carpet", send.call_args.args[0])
        send.reset_mock()
        self.assertTrue(handle_order_callback(self._cq(f"ordcl:{order.pk}", chat=5)))
        send.assert_not_called()
        self.assertFalse(handle_order_callback(self._cq("crok:1")))

    def test_viber_page(self):
        order = self._order()
        response = self.client.get(f"/api/order-viber/{viber_link_token(order)}/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "viber://chat?number=%2B380732095912")
        self.assertEqual(self.client.get("/api/order-viber/bad:token/").status_code, 404)


class FreeShippingHintTests(_Fixture, TestCase):
    @patch("order.customer_contact._shop_threshold", return_value=1499)
    def test_threshold_and_gap(self, _):
        text = customer_message(self._order(total_price=1400))
        self.assertIn("🎁 У нас безкоштовна доставка від 1499 грн", text)
        self.assertIn("не вистачило лише 99 грн", text)
        far = customer_message(self._order(total_price=400))
        self.assertIn("🎁 У нас безкоштовна доставка від 1499 грн", far)
        self.assertNotIn("не вистачило", far)
        free = customer_message(self._order(total_price=2000, free_shipping=True))
        self.assertIn("📦 Доставка для вас безкоштовна", free)
        self.assertNotIn("від 1499", free)


class RozetkaTakeTests(_Fixture, TestCase):
    def setUp(self):
        TelegramSettings.objects.update_or_create(
            pk=1, defaults={"bot_token": "t", "chat_id": "-100", "is_enabled": True}
        )

    def _rz(self, **extra):
        extra.setdefault("rozetka_order_id", 913980433)
        return self._order(source=Order.SOURCE_ROZETKA, **extra)

    def _cq(self, data, chat=-100):
        return {"id": "1", "data": data, "from": {"first_name": "Микола"},
                "message": {"message_id": 7, "chat": {"id": chat}}}

    @staticmethod
    def _texts(keyboard):
        return [b["text"] for row in keyboard["inline_keyboard"] for b in row]

    def test_button_only_for_new_rozetka_orders(self):
        self.assertNotIn("✅ Взяти в роботу (Rozetka)", self._texts(order_keyboard(self._order())))
        self.assertIn("✅ Взяти в роботу (Rozetka)", self._texts(order_keyboard(self._rz())))
        shipped = self._rz(status=Order.STATUS_SHIPPED, order_number=1, rozetka_order_id=2)
        self.assertNotIn("✅ Взяти в роботу (Rozetka)", self._texts(order_keyboard(shipped)))

    def test_taken_order_shows_marker(self):
        order = self._rz(message="Rozetka ✓ [26] Опрацьовується менеджером, 01.12 16:30")
        self.assertIn("🟢 В роботі на Rozetka", self._texts(order_keyboard(order)))

    @patch("project.telegram_api.api_call")
    @patch("project.telegram_api.answer_callback_query")
    @patch("project.rozetka_status.push_status")
    def test_take_pushes_status_and_marks_card(self, push, answer, api):
        order = self._rz()

        def fake_push(pk, p):
            Order.objects.filter(pk=pk).update(
                message="Rozetka ✓ [26] Опрацьовується менеджером, 01.12 16:30")
            return True, "ok"

        push.side_effect = fake_push
        self.assertTrue(handle_order_callback(self._cq(f"ordrz:{order.pk}")))
        self.assertEqual(push.call_args.args[1].status, 26)
        self.assertIn("Опрацьовується", answer.call_args.args[1])
        method, payload = api.call_args.args
        self.assertEqual(method, "editMessageReplyMarkup")
        self.assertIn("🟢 В роботі: Микола", self._texts(payload["reply_markup"]))
        self.assertIn("📞 Сценарій дзвінка", self._texts(payload["reply_markup"]))

    @patch("project.telegram_api.api_call")
    @patch("project.telegram_api.answer_callback_query")
    @patch("project.rozetka_status.push_status", return_value=(False, "timeout"))
    def test_take_failure_keeps_button_and_alerts(self, push, answer, api):
        order = self._rz()
        self.assertTrue(handle_order_callback(self._cq(f"ordrz:{order.pk}")))
        self.assertTrue(answer.call_args.kwargs.get("show_alert"))
        self.assertIn("timeout", answer.call_args.args[1])
        api.assert_not_called()

    @patch("project.rozetka_status.push_status")
    def test_foreign_chat_cannot_take(self, push):
        order = self._rz()
        with patch("project.telegram_api.answer_callback_query"):
            self.assertTrue(handle_order_callback(self._cq(f"ordrz:{order.pk}", chat=5)))
        push.assert_not_called()


class OrderPhotoTests(_Fixture, TestCase):
    def setUp(self):
        import shutil
        import tempfile

        from PIL import Image

        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, True)
        self.override = override_settings(MEDIA_ROOT=self.media)
        self.override.enable()
        self.addCleanup(self.override.disable)
        import os

        os.makedirs(os.path.join(self.media, "products"), exist_ok=True)
        Image.new("RGBA", (2000, 1000), (200, 10, 10, 128)).save(
            os.path.join(self.media, "products", "rug.webp"), "WEBP")
        TelegramSettings.objects.update_or_create(
            pk=1, defaults={"bot_token": "t", "chat_id": "-100", "is_enabled": True,
                            "notify_orders": True}
        )

    def _with_photo(self):
        order = self._order(title="Килим Flex 19163-80", size="0.5х0.8")
        product = order.cart.cart_products.first().product_attr.product
        product.image.name = "products/rug.webp"
        product.save(update_fields=["image"])
        return order

    def test_photos_list_skips_placeholder(self):
        from project.telegram_utils import order_photos

        self.assertEqual(order_photos(self._order()), [])  # default.png
        photos = order_photos(self._with_photo())
        self.assertEqual(photos, [("products/rug.webp", "Килим Flex 19163-80, 0.5х0.8 × 1")])

    def test_photo_converted_to_jpeg(self):
        from project.telegram_utils import _photo_jpeg

        blob = _photo_jpeg("products/rug.webp")
        self.assertTrue(blob.startswith(b"\xff\xd8"))
        from io import BytesIO

        from PIL import Image

        self.assertEqual(max(Image.open(BytesIO(blob)).size), 1280)
        self.assertIsNone(_photo_jpeg("products/missing.jpg"))

    @patch("project.telegram_utils._remember_agent_notify")
    @patch("project.telegram_utils.send_telegram_message_async")
    def test_new_order_notify_passes_photos(self, send, _):
        from project.telegram_utils import notify_order

        order = self._with_photo()
        notify_order(order, event="new")
        self.assertEqual(send.call_args.kwargs["photos"][0][0], "products/rug.webp")
        notify_order(order, event="paid")
        self.assertNotIn("photos", send.call_args.kwargs)

    @patch("project.telegram_utils.requests.post")
    def test_single_photo_uses_send_photo(self, post):
        from project.telegram_utils import send_order_photos

        post.return_value.ok = True
        post.return_value.content = b"1"
        post.return_value.json.return_value = {"ok": True}
        self.assertTrue(send_order_photos([("products/rug.webp", "Килим")]))
        self.assertTrue(post.call_args.args[0].endswith("/sendPhoto"))
        self.assertEqual(post.call_args.kwargs["data"]["caption"], "Килим")
        self.assertTrue(send_order_photos([("products/rug.webp", "A"), ("products/rug.webp", "B")]))
        self.assertTrue(post.call_args.args[0].endswith("/sendMediaGroup"))


class RozetkaTextsTests(_Fixture, TestCase):
    def _rz(self, **extra):
        extra.setdefault("rozetka_order_id", 913980433)
        return self._order(source=Order.SOURCE_ROZETKA, **extra)

    def test_chat_button_only_for_rozetka(self):
        from order.customer_contact import messenger_buttons

        rows = messenger_buttons(self._rz())["inline_keyboard"]
        self.assertEqual([b["text"] for b in rows[0]], ["Viber", "Telegram", "WhatsApp"])
        self.assertEqual(rows[1][0]["text"], "💬 Чат у Rozetka")
        self.assertEqual(rows[1][0]["url"], "https://seller.rozetka.com.ua/main/orders/all/913980433")
        site = messenger_buttons(self._order(order_number=1))["inline_keyboard"]
        self.assertEqual(len(site), 1)
        no_phone = messenger_buttons(self._rz(phone="", order_number=2, rozetka_order_id=5))
        self.assertEqual(no_phone["inline_keyboard"][0][0]["text"], "💬 Чат у Rozetka")

    def test_rozetka_texts_use_cabinet_shop_name(self):
        order = self._rz()
        text = customer_message(order)
        self.assertIn("«Ворсинка» на Rozetka", text)
        self.assertNotIn("mr.Carpet", text)
        self.assertIn("у вашому замовленні на Rozetka", text)
        script = call_script(order)
        self.assertIn("«Ворсинка» на Rozetka", script)
        self.assertIn("на Rozetka.»", script)
        self.assertIn("mr.Carpet", customer_message(self._order(order_number=3)))

    def test_smart_delivery_is_free_in_texts(self):
        order = self._rz(rozetka_smart=True)
        self.assertIn("безкоштовна (Rozetka Smart)", customer_message(order))
        self.assertIn("Доставка для вас безкоштовна", call_script(order))
        self.assertIn("за тарифом Нової Пошти", customer_message(self._rz(order_number=4, rozetka_order_id=6, rozetka_smart=False)))


class GreetingTests(TestCase):
    def test_by_kyiv_time(self):
        from datetime import datetime, timezone as tz

        from order.customer_contact import greeting

        def utc(h, m=0):  # December: Kyiv = UTC+2
            return datetime(2026, 12, 1, h, m, tzinfo=tz.utc)

        self.assertEqual(greeting("Анна", utc(4, 30)), "Доброго ранку, Анна!")  # 06:30
        self.assertEqual(greeting("Анна", utc(9)), "Добрий день, Анна!")  # 11:00
        self.assertEqual(greeting("Анна", utc(15)), "Добрий вечір, Анна!")  # 17:00
        self.assertEqual(greeting("", utc(20)), "Вітаю!")  # 22:00
        self.assertEqual(greeting("Анна", utc(1)), "Вітаю, Анна!")  # 03:00
        from order.customer_contact import farewell

        self.assertEqual(farewell(utc(9)), "Гарного дня")
        self.assertEqual(farewell(utc(16)), "Гарного вечора")

    def test_rozetka_shipped_texts_use_cabinet_name(self):
        from order.models import Order
        from order.shipping import pickup_reminder_text, shipped_messenger_text

        order = Order(source=Order.SOURCE_ROZETKA, rozetka_order_id=1, name="Анна",
                      order_number=1, ttn="20450000000000")
        self.assertIn("«Ворсинка»", shipped_messenger_text(order))
        self.assertIn("Це «Ворсинка».", pickup_reminder_text(order))
        site = Order(name="Анна", order_number=2, ttn="20450000000000")
        self.assertIn("mr.Carpet", shipped_messenger_text(site))
