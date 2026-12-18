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
        self.assertTrue(handle_order_callback(self._cq(f"ordsh:{order.pk}")))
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

    def test_main_button_only_when_configured_and_open(self):
        order = self._order()
        self.assertIn("🚚 Передати на відправку",
                      [b["text"] for b in self._buttons(order_keyboard(order))])
        Order.objects.filter(pk=order.pk).update(status=Order.STATUS_SHIPPED)
        order.refresh_from_db()
        self.assertIsNone(bot_shipping.main_button(order))
        TelegramSettings.objects.filter(pk=1).update(shipping_chat_id="")
        self.assertIsNone(bot_shipping.main_button(self._order()))

    # ------------------------------------------------------------ send ---

    def test_send_then_refresh(self):
        order = self._sent_card()
        card = self.tg.of("sendMessage")[0]
        self.assertEqual(card["chat_id"], str(SHIP))
        self.assertNotIn("message_thread_id", card)  # the shop topic 5 is not used there
        self.assertIn("✍️ Ввести ТТН", [b["text"] for b in self._buttons(card["reply_markup"])])
        self.assertIsNotNone(order.shipping_message_id)
        self.assertIsNotNone(order.shipping_sent_at)
        main = self.tg.of("editMessageReplyMarkup")[0]
        self.assertIn("🚚 На відправці: Оля · оновити",
                      [b["text"] for b in self._buttons(main["reply_markup"])])

        handle_order_callback(self._cq(f"ordsh:{order.pk}"))
        self.assertEqual(len(self.tg.of("editMessageText")), 1)  # card edited in place
        self.assertIn("дані оновлено", self.tg.texts())
        self.assertEqual(len([p for p in self.tg.of("sendMessage") if "На відправку" in p["text"]]), 1)

    def test_foreign_chat_refused(self):
        order = self._order()
        handle_order_callback(self._cq(f"shtn:{order.pk}", chat=-999))
        self.assertIn("Чужий чат", self.tg.of("answerCallbackQuery")[-1]["text"])
        handle_order_callback(self._cq(f"ordtx:{order.pk}", chat=SHIP))  # shop buttons stay in the shop chat
        self.assertIn("Чужий чат", self.tg.of("answerCallbackQuery")[-1]["text"])

    # ------------------------------------------------------------- TTN ---

    @patch("order.shipping.enqueue_shipped_email")
    def test_ttn_from_shipping_chat(self, _email):
        order = self._sent_card()
        handle_order_callback(self._cq(f"shtn:{order.pk}", chat=SHIP, message_id=order.shipping_message_id))
        prompt = self.tg.of("sendMessage")[-1]
        self.assertEqual(prompt["chat_id"], str(SHIP))
        self.assertIn(bot_status.TTN_PROMPT, prompt["text"])
        reply = {"message_id": 900, "chat": {"id": SHIP}, "text": "2045 0012 3456 78",
                 "from": {"first_name": "Петро"}, "reply_to_message": {"text": prompt["text"]}}
        with self.captureOnCommitCallbacks(execute=True):
            self.assertTrue(bot_status.handle_ttn_reply(reply))
        order.refresh_from_db()
        self.assertEqual((order.status, order.ttn), (Order.STATUS_SHIPPED, "20450012345678"))
        to_main = [p for p in self.tg.of("sendMessage") if p["chat_id"] == str(MAIN)]
        self.assertTrue(any("відправлено, ТТН" in p["text"] and "Петро" in p["text"] for p in to_main))
        self.assertTrue(any("<pre>" in p["text"] for p in to_main))  # Viber text goes to the shop chat
        edited = self.tg.of("editMessageText")[-1]
        self.assertIn("✅ Відправлено", edited["text"])
        self.assertNotIn("Ввести ТТН", str(edited["reply_markup"]))
        self.assertIn("900", order.shipping_extra_ids)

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
        with self.captureOnCommitCallbacks(execute=True):
            bot_status.apply_status(order.pk, Order.STATUS_NEW)
        self.assertIn("знову актуальне", self.tg.texts())

    def test_untouched_card_not_edited(self):
        order = self._sent_card()
        with self.captureOnCommitCallbacks(execute=True):
            order.name = "Таня"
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
        self.assertEqual(bot_shipping.main_button(order)["text"], "🚚 Передати на відправку")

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
        self.assertIn("Прибрано карток: 1", self.tg.texts())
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
        shop_buttons = [b["text"] for b in self._buttons(kwargs["reply_markup"]())]
        self.assertIn("🚚 На відправці · оновити", shop_buttons)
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


class ThreadFallbackTests(TestCase):
    def test_shop_topic_only_in_shop_chat(self):
        from project.telegram_api import _default_thread

        settings = TelegramSettings(chat_id="-100", message_thread_id="5")
        self.assertEqual(_default_thread(settings, "-100", None), "5")
        self.assertIsNone(_default_thread(settings, "-200", None))
        self.assertEqual(_default_thread(settings, "-200", 9), 9)
        self.assertEqual(_default_thread(settings, "-100", ""), "")
