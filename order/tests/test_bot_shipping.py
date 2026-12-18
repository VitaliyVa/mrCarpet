from itertools import count
from unittest.mock import patch

from django.test import TestCase, override_settings

from order import bot_shipping, bot_status
from order.customer_contact import handle_order_callback, order_keyboard
from order.models import Order
from order.shipping import normalize_ttn_for
from order.tests.test_customer_contact import _Fixture
from project.models import TelegramSettings

MAIN, SHIP = -100, -200


class _FakeTelegram:
    """Stands in for project.telegram_api.api_call and records every call."""

    def __init__(self):
        self.calls = []
        self.ids = count(500)
        self.fail = set()

    def __call__(self, method, payload=None, **kwargs):
        self.calls.append((method, payload or {}))
        if method in self.fail:
            return {"ok": False, "description": "Bad Request: message can't be deleted"}
        return {"ok": True, "result": {"message_id": next(self.ids)}}

    def of(self, method):
        return [p for m, p in self.calls if m == method]

    def texts(self, method="sendMessage"):
        return " ".join(p.get("text", "") for p in self.of(method))


class _ShipSetup(_Fixture):
    def setUp(self):
        TelegramSettings.objects.update_or_create(pk=1, defaults={
            "bot_token": "t", "chat_id": str(MAIN), "message_thread_id": "5",
            "shipping_chat_id": str(SHIP), "is_enabled": True,
        })
        self.tg = _FakeTelegram()
        patcher = patch("project.telegram_api.api_call", self.tg)
        patcher.start()
        self.addCleanup(patcher.stop)
        inline = patch("order.bot_shipping.start_background", lambda fn, *a: fn(*a))
        inline.start()
        self.addCleanup(inline.stop)

    def _cq(self, data, chat=MAIN, message_id=7, markup=None):
        msg = {"message_id": message_id, "chat": {"id": chat}, "text": "x"}
        if markup:
            msg["reply_markup"] = markup
        return {"id": "1", "data": data, "message": msg, "from": {"first_name": "Оля"}}

    def _buttons(self, markup):
        return [b for row in markup["inline_keyboard"] for b in row]

    def _sent_card(self, **extra):
        order = self._order(**extra)
        self.assertTrue(bot_shipping.send_card(order)[0])
        order.refresh_from_db()
        return order


@override_settings(SITE_URL="https://mrcarpet24.com")
class ShippingChatTests(_ShipSetup, TestCase):
    # ------------------------------------------------------------ card ---

    def test_card_has_only_parcel_facts(self):
        order = self._order(email="buyer@example.com", message="Подзвоніть до обіду")
        text = bot_shipping.card_text(order)
        for part in ("🚚 На відправку", "Тетяна Пуняк", "<code>+380 73 209 59 12</code>",
                     "🚛 Нова Пошта", "Львів", "Fantasy Grey 12500.16 O, 100x200 см, 1 шт.",
                     "💰 Накладений платіж: 1400 грн", "Оголошена вартість: 1400 грн",
                     "Доставку платить: отримувач", "Подзвоніть до обіду"):
            self.assertIn(part, text)
        self.assertNotIn("buyer@example.com", text)
        self.assertNotIn("Перевірки", text)

    def test_payment_and_payer_variants(self):
        paid = bot_shipping.card_text(self._order(payment_type=Order.PAYMENT_LIQPAY, free_shipping=True))
        self.assertIn("Оплачено, без накладеного платежу", paid)
        self.assertIn("Доставку платить: ми (відправник)", paid)
        smart = bot_shipping.card_text(self._order(
            payment_type=Order.PAYMENT_ROZETKA, source=Order.SOURCE_ROZETKA,
            rozetka_order_id=11, rozetka_smart=True))
        self.assertIn("третя особа (Rozetka Smart)", smart)
        self.assertIn("ROZETKA", smart)
        prepay = self._order(payment_type=Order.PAYMENT_PREPAY)
        self.assertIn("Не відправляти", bot_shipping.card_text(prepay))
        self.assertFalse(bot_shipping.send_card(prepay)[0])

    def test_no_shipping_button_in_shop_chat(self):
        texts = str(order_keyboard(self._order()))
        self.assertNotIn("відправку", texts)
        self.assertNotIn("ordsh", texts)

    # ------------------------------------------------------------ send ---

    def test_send_then_refresh(self):
        order = self._sent_card()
        card = self.tg.of("sendMessage")[0]
        self.assertEqual(card["chat_id"], str(SHIP))
        self.assertNotIn("message_thread_id", card)  # the shop topic 5 is not used there
        self.assertEqual([b["text"] for b in self._buttons(card["reply_markup"])], ["🗑 Видалити"])
        self.assertIsNotNone(order.shipping_message_id)
        self.assertIsNotNone(order.shipping_sent_at)
        self.assertTrue(bot_shipping.send_card(order)[0])  # admin action again: edit, no copy
        self.assertEqual(len(self.tg.of("editMessageText")), 1)
        self.assertEqual(len([p for p in self.tg.of("sendMessage") if "На відправку" in p["text"]]), 1)

    def test_corrected_address_updates_card(self):
        order = self._sent_card()
        with self.captureOnCommitCallbacks(execute=True):
            order.address = "Відділення №7: вул. Городоцька, 2"
            order.save()
        self.assertIn("Городоцька", self.tg.of("editMessageText")[-1]["text"])
        self.assertEqual(len(self.tg.of("sendMessage")), 1)  # only the card itself: edited quietly

    def test_card_deleted_by_hand_is_forgotten(self):
        order = self._sent_card()
        Order.objects.filter(pk=order.pk).update(shipping_extra_ids="801")
        real = self.tg.__call__

        def gone(method, payload=None, **kw):
            if method in ("editMessageText", "editMessageCaption"):
                self.tg.calls.append((method, payload))
                return {"ok": False, "description": "Bad Request: message to edit not found"}
            return real(method, payload, **kw)

        with patch("project.telegram_api.api_call", gone), self.captureOnCommitCallbacks(execute=True):
            bot_status.apply_status(order.pk, Order.STATUS_CANCELLED)
        self.assertEqual(len(self.tg.of("sendMessage")), 1)  # no «СКАСОВАНО» for a card nobody sees
        self.assertIn(801, {p["message_id"] for p in self.tg.of("deleteMessage")})
        order.refresh_from_db()
        self.assertIsNone(order.shipping_message_id)
        with self.captureOnCommitCallbacks(execute=True):
            bot_status.apply_status(order.pk, Order.STATUS_NEW)
        self.assertEqual(len(self.tg.of("sendMessage")), 1)

    def test_foreign_chat_refused(self):
        order = self._order()
        handle_order_callback(self._cq(f"shdl:{order.pk}", chat=-999))
        self.assertIn("Чужий чат", self.tg.of("answerCallbackQuery")[-1]["text"])
        handle_order_callback(self._cq(f"ordtx:{order.pk}", chat=SHIP))  # shop buttons stay in the shop chat
        self.assertIn("Чужий чат", self.tg.of("answerCallbackQuery")[-1]["text"])

    # ------------------------------------------------------------- TTN ---

    @patch("order.shipping.enqueue_shipped_email")
    def test_shipped_in_shop_chat_marks_card(self, _email):
        order = self._sent_card()
        with self.captureOnCommitCallbacks(execute=True):
            ok, _ = bot_status.apply_status(order.pk, Order.STATUS_SHIPPED, ttn="20450012345678")
        self.assertTrue(ok)
        edited = self.tg.of("editMessageText")[-1]
        self.assertIn("✅ Відправлено", edited["text"])
        self.assertIn("20450012345678", edited["text"])
        self.assertEqual([b["text"] for b in self._buttons(edited["reply_markup"])], ["🗑 Видалити"])

    def test_rozetka_delivery_card_has_no_action_buttons(self):
        order = self._order(source=Order.SOURCE_ROZETKA, rozetka_order_id=12,
                            payment_type=Order.PAYMENT_ROZETKA,
                            address="ROZETKA Delivery, магазин №5: вул. Хрещатик, 1")
        self.assertEqual(bot_shipping.card_keyboard(order),
                         {"inline_keyboard": [[{"text": "🗑 Видалити", "callback_data": f"shdl:{order.pk}"}]]})
        self.assertIn("етикетку ТТН дадуть з основного чату", bot_shipping.card_text(order))

    def test_ttn_formats(self):
        np = self._order()
        self.assertEqual(normalize_ttn_for(np, "2045 0012 3456 78"), "20450012345678")
        self.assertEqual(normalize_ttn_for(np, "MX123456789"), "")
        meest = self._order(address="Meest, Відділення №3: вул. Шевченка, 1")
        self.assertEqual(normalize_ttn_for(meest, "mx 1234 5678"), "MX12345678")
        self.assertEqual(normalize_ttn_for(meest, "12"), "")

    # ------------------------------------------------- follow the order ---

    def test_cancel_marks_card_and_pings(self):
        order = self._sent_card()
        with self.captureOnCommitCallbacks(execute=True):
            ok, _ = bot_status.apply_status(order.pk, Order.STATUS_CANCELLED)
        self.assertTrue(ok)
        self.assertIn("СКАСОВАНО, НЕ ВІДПРАВЛЯТИ", self.tg.of("editMessageText")[-1]["text"])
        self.assertIn("Не відправляйте!", self.tg.texts())
        sent = len(self.tg.of("sendMessage"))
        with self.captureOnCommitCallbacks(execute=True):
            bot_status.apply_status(order.pk, Order.STATUS_NEW)
        self.assertIn("🚚 На відправку", self.tg.of("editMessageText")[-1]["text"])
        self.assertEqual(len(self.tg.of("sendMessage")), sent)  # back to normal quietly

    def test_untouched_card_not_edited(self):
        order = self._sent_card()
        with self.captureOnCommitCallbacks(execute=True):
            order.message = "внутрішня примітка"
            order.save()
        self.assertEqual(self.tg.of("editMessageText"), [])

    # ---------------------------------------------------------- delete ---

    def test_delete_asks_then_removes_everything(self):
        order = self._sent_card()
        Order.objects.filter(pk=order.pk).update(shipping_extra_ids="801,802")
        card_id = order.shipping_message_id
        handle_order_callback(self._cq(f"shdl:{order.pk}", chat=SHIP, message_id=card_id))
        confirm = self._buttons(self.tg.of("editMessageReplyMarkup")[-1]["reply_markup"])
        self.assertEqual(confirm[0]["text"], "🗑 Так (ще НЕ відправлено)")
        handle_order_callback(self._cq(f"shdn:{order.pk}", chat=SHIP, message_id=card_id))
        self.assertEqual(self.tg.of("deleteMessage"), [])
        handle_order_callback(self._cq(f"shdy:{order.pk}", chat=SHIP, message_id=card_id))
        deleted = {p["message_id"] for p in self.tg.of("deleteMessage")}
        self.assertEqual(deleted, {801, 802, card_id})
        order.refresh_from_db()
        self.assertIsNone(order.shipping_message_id)
        self.assertEqual(order.shipping_extra_ids, "")
        self.assertIsNotNone(order.shipping_sent_at)
        self.assertFalse(bot_shipping.auto_eligible(order))  # a deleted card does not come back by itself

    def test_old_card_shrinks_when_telegram_refuses(self):
        order = self._sent_card()
        self.tg.fail.add("deleteMessage")
        bot_shipping.delete_card(order)
        self.assertIn("прибрано", self.tg.of("editMessageText")[-1]["text"])

    def test_clean_command_and_chatid(self):
        live = self._sent_card()
        done = self._sent_card()
        Order.objects.filter(pk=done.pk).update(status=Order.STATUS_CANCELLED)
        self.assertTrue(bot_shipping.handle_command(
            {"message_id": 1, "chat": {"id": SHIP}, "text": "/clean@mrcarpet_bot"}))
        self.assertNotIn("Прибрано", self.tg.texts())  # quiet
        self.assertIn(1, {p["message_id"] for p in self.tg.of("deleteMessage")})  # the /clean itself
        live.refresh_from_db()
        done.refresh_from_db()
        self.assertIsNotNone(live.shipping_message_id)
        self.assertIsNone(done.shipping_message_id)
        self.assertFalse(bot_shipping.handle_command({"chat": {"id": MAIN}, "text": "/clean"}))
        self.assertTrue(bot_shipping.handle_command(
            {"message_id": 2, "chat": {"id": -333}, "message_thread_id": 8, "text": "/chatid"}))
        answer = self.tg.of("sendMessage")[-1]
        self.assertIn("<code>-333</code>", answer["text"])
        self.assertIn("<code>8</code>", answer["text"])
        self.assertEqual(answer["message_thread_id"], 8)
        self.assertFalse(bot_shipping.handle_command({"chat": {"id": SHIP}, "text": "/start"}))


@override_settings(SITE_URL="https://mrcarpet24.com")
class AutoPostTests(_ShipSetup, TestCase):
    """The card appears in the shipping chat together with the order."""

    def _notify(self, order, event="new"):
        from project.telegram_utils import notify_order

        with patch("project.telegram_utils.send_telegram_message_async") as send, \
                patch("project.telegram_utils._remember_agent_notify"):
            notify_order(order, event=event)
        return send.call_args.kwargs

    def _ship_cards(self):
        return [p for p in self.tg.of("sendMessage")
                if p["chat_id"] == str(SHIP) and "На відправку" in p["text"]]

    def test_new_order_posts_card_before_shop_card(self):
        order = self._order()
        kwargs = self._notify(order)
        kwargs["before"]()  # what the background thread runs first
        self.assertEqual(len(self._ship_cards()), 1)
        order.refresh_from_db()
        self.assertIsNotNone(order.shipping_message_id)
        self._notify(order, event="paid")["before"]()  # no second card
        self.assertEqual(len(self._ship_cards()), 1)

    def test_liqpay_waits_for_money(self):
        order = self._order(payment_type=Order.PAYMENT_LIQPAY, status=Order.STATUS_AWAITING_PAYMENT)
        self.assertNotIn("before", self._notify(order, event="awaiting_payment"))
        with self.captureOnCommitCallbacks(execute=True):
            order.status = Order.STATUS_PAID
            order.save()
        self.assertEqual(len(self._ship_cards()), 1)
        self.assertIn("Оплачено, без накладеного платежу", self._ship_cards()[0]["text"])

    def test_rozetka_online_payment_arrives(self):
        order = self._order(payment_type=Order.PAYMENT_ROZETKA_UNPAID,
                            source=Order.SOURCE_ROZETKA, rozetka_order_id=77)
        self._notify(order)["before"]()
        self.assertEqual(self._ship_cards(), [])
        with self.captureOnCommitCallbacks(execute=True):
            order.payment_type = Order.PAYMENT_ROZETKA
            order.save(update_fields=["payment_type"])
        self.assertEqual(len(self._ship_cards()), 1)

    def test_test_orders_and_failures(self):
        self.assertFalse(bot_shipping.auto_send(self._order(is_test=True).pk))
        self.tg.fail.add("sendMessage")
        order = self._order()
        self.assertFalse(bot_shipping.auto_send(order.pk))
        order.refresh_from_db()
        self.assertIsNone(order.shipping_sent_at)  # free to try again
        self.tg.fail.clear()
        self.assertTrue(bot_shipping.auto_send(order.pk))

    def test_off_without_shipping_chat(self):
        TelegramSettings.objects.filter(pk=1).update(shipping_chat_id="")
        kwargs = self._notify(self._order())
        self.assertNotIn("before", kwargs)
        self.assertIsInstance(kwargs["reply_markup"], dict)


@override_settings(SITE_URL="https://mrcarpet24.com")
class PhotoCardTests(_ShipSetup, TestCase):
    def setUp(self):
        super().setUp()
        self.photo = patch("project.telegram_api.send_photo",
                           return_value={"ok": True, "result": {"message_id": 41}})
        self.album = patch("project.telegram_api.send_media_group",
                           return_value={"ok": True, "result": [{"message_id": 31}, {"message_id": 32}]})
        self.jpeg = patch("order.bot_shipping._jpeg", return_value=b"jpg")
        self.send_photo = self.photo.start()
        self.send_album = self.album.start()
        self.jpeg.start()
        for p in (self.photo, self.album, self.jpeg):
            self.addCleanup(p.stop)

    def test_one_rug_is_a_photo_with_the_card_as_caption(self):
        order = self._order()
        with patch("order.bot_shipping._photos", return_value=[("products/rug.webp", "x")]):
            self.assertTrue(bot_shipping.send_card(order)[0])
        kwargs = self.send_photo.call_args.kwargs
        self.assertIn("💰 Накладений платіж", kwargs["caption"])
        self.assertEqual(kwargs["parse_mode"], "HTML")
        self.assertEqual(kwargs["chat_id"], str(SHIP))
        self.assertIn("Видалити", str(kwargs["reply_markup"]))
        order.refresh_from_db()
        self.assertEqual(order.shipping_message_id, 41)
        self.assertEqual(self.tg.of("sendMessage"), [])

        # a photo has a caption, not text: the edit falls back to it
        self.tg.fail.add("editMessageText")
        self.tg.calls.clear()
        real = self.tg.__call__

        def no_text(method, payload=None, **kw):
            if method == "editMessageText":
                self.tg.calls.append((method, payload))
                return {"ok": False, "description": "Bad Request: there is no text in the message to edit"}
            return real(method, payload, **kw)

        with patch("project.telegram_api.api_call", no_text), self.captureOnCommitCallbacks(execute=True):
            bot_status.apply_status(order.pk, Order.STATUS_CANCELLED)
        self.assertIn("СКАСОВАНО", self.tg.of("editMessageCaption")[-1]["caption"])

    def test_several_rugs_album_then_card(self):
        order = self._order()
        photos = [("products/a.webp", "a"), ("products/b.webp", "b")]
        with patch("order.bot_shipping._photos", return_value=photos):
            self.assertTrue(bot_shipping.send_card(order)[0])
        self.send_photo.assert_not_called()
        self.assertEqual(self.send_album.call_args.kwargs["chat_id"], str(SHIP))
        order.refresh_from_db()
        self.assertEqual(order.shipping_extra_ids, "31,32")  # deleted with the card
        self.assertIn("На відправку", self.tg.of("sendMessage")[0]["text"])

    def test_photo_refused_falls_back_to_text(self):
        self.send_photo.return_value = {"ok": False}
        order = self._order()
        with patch("order.bot_shipping._photos", return_value=[("products/rug.webp", "x")]):
            self.assertTrue(bot_shipping.send_card(order)[0])
        self.assertIn("На відправку", self.tg.of("sendMessage")[0]["text"])

    def test_sample_card_only_in_shipping_chat(self):
        order = self._order(stock=3)
        product = order.cart.cart_products.first().product_attr.product
        with patch("project.telegram_utils.product_photo_name", return_value="products/rug.webp"):
            self.assertTrue(bot_shipping.handle_command(
                {"message_id": 3, "chat": {"id": SHIP}, "text": "/test"}))
        kwargs = self.send_photo.call_args.kwargs
        self.assertEqual(kwargs["chat_id"], str(SHIP))
        self.assertIn("№ТЕСТ", kwargs["caption"])
        self.assertIn("ТЕСТОВЕ", kwargs["caption"])
        self.assertIn(product.title, kwargs["caption"])
        self.assertFalse([p for m, p in self.tg.calls if p.get("chat_id") == str(MAIN)])
        self.assertEqual(Order.objects.count(), 1)  # nothing saved
        handle_order_callback(self._cq("shdx:0", chat=SHIP, message_id=41))
        self.assertEqual(self.tg.of("deleteMessage")[-1]["message_id"], 41)


class ThreadFallbackTests(TestCase):
    def test_shop_topic_only_in_shop_chat(self):
        from project.telegram_api import _default_thread

        settings = TelegramSettings(chat_id="-100", message_thread_id="5")
        self.assertEqual(_default_thread(settings, "-100", None), "5")
        self.assertIsNone(_default_thread(settings, "-200", None))
        self.assertEqual(_default_thread(settings, "-200", 9), 9)
        self.assertEqual(_default_thread(settings, "-100", ""), "")


@override_settings(SITE_URL="https://mrcarpet24.com")
class OldSampleCardTests(_ShipSetup, TestCase):
    def test_old_ttn_button_only_hides_itself(self):
        handle_order_callback(self._cq("shdx:ttn", chat=SHIP, message_id=50))
        self.assertEqual(self.tg.of("deleteMessage"), [])
        markup = self.tg.of("editMessageReplyMarkup")[-1]["reply_markup"]
        self.assertEqual([b["text"] for b in self._buttons(markup)], ["🗑 Видалити"])
