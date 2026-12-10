"""ROZETKA Delivery TTN from the Telegram bot (10.12.2026)."""

from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.test import TestCase

from order.bot_ttn import CB_TTN, CB_TTN_GO, CB_TTN_LABEL, ttn_button
from order.customer_contact import handle_order_callback, order_items, order_keyboard
from order.models import Order
from order.tests.test_rozetka_delivery_texts import NP_ADDRESS, _Rz
from project import rozetka_delivery as rd
from project.models import TelegramSettings

INFO = {
    "name": "Власенко Ірина Генрихівна",
    "phone": "380636501202",
    "amount": "621.00",
    "city": "Київ",
    "street": "просп. Повітряних Сил",
    "houseNumber": "36",
    "departmentId": "a1b2",
    "departmentRestrictions": {"max_physical_weight": 40, "max_weight": None, "max_length": None},
}


def _ship(weight, package):
    return {"title": "x", "size": "", "quantity": 1, "length": None, "last": False,
            "ship": {"weight_kg": weight, "package": package}}


class ParcelTests(TestCase):
    def test_single_roll(self):
        box = rd.parcel([_ship(1.1, (13, 13, 63))])
        self.assertEqual((box["length"], box["width"], box["height"]), (63, 13, 13))
        self.assertEqual(box["weight"], 1.1)
        self.assertFalse(box["folded"])
        self.assertAlmostEqual(box["volume"], 0.011, places=3)

    def test_long_roll_is_folded(self):
        box = rd.parcel([_ship(2.1, (16, 16, 83))])
        self.assertTrue(box["folded"])
        self.assertEqual(box["length"], 43)
        self.assertEqual(box["height"], 23)

    def test_too_big_and_unknown(self):
        with self.assertRaises(rd.DeliveryError):
            rd.parcel([_ship(9, (40, 40, 203))])
        with self.assertRaises(rd.DeliveryError):
            rd.parcel([{"quantity": 1, "ship": None}])

    def test_branch_by_weight(self):
        self.assertIn("Незалежності", rd.sender_branch(4)[1])
        self.assertIn("Грушевського", rd.sender_branch(12)[1])
        with self.assertRaises(rd.DeliveryError):
            rd.sender_branch(31)


class PayloadTests(TestCase):
    def test_shape_matches_cabinet_form(self):
        box = {"weight": 1.1, "length": 63, "width": 13, "height": 13, "volume": 0.011, "folded": False}
        body = rd.build_payload(914963150, INFO, box)
        self.assertEqual(body["carrier"], rd.CARRIER_MEEST)
        self.assertEqual(body["order_id"], 914963150)
        self.assertEqual(body["places"], 1)
        self.assertEqual(body["payer"], "sender")
        self.assertTrue(body["has_paid"])
        self.assertEqual(body["declared_insurance_cost"], 621.0)
        self.assertEqual(body["sender"]["phones"], ["380963988875"])
        self.assertEqual(body["sender"]["city"], "Ланівці")
        self.assertEqual(body["sender"]["department"], rd.SENDER_BRANCHES[0][0])
        self.assertEqual(body["recipient"]["department"], "a1b2")
        self.assertEqual(body["recipient"]["address"], "просп. Повітряних Сил, 36")
        self.assertEqual(body["recipient"]["phones"], ["380636501202"])
        self.assertEqual(body["params"]["length"], 63)

    def test_limits(self):
        rd.check_limits(INFO, {"weight": 5, "length": 60, "width": 10, "height": 10})
        with self.assertRaises(rd.DeliveryError):
            rd.check_limits(INFO, {"weight": 41, "length": 60, "width": 10, "height": 10})

    def test_find_ttn(self):
        self.assertEqual(rd._find_ttn({"ttn": "RZ123456"}), "RZ123456")
        self.assertEqual(rd._find_ttn({"model": {"track_number": "20450012345678"}}), "20450012345678")
        self.assertEqual(rd._find_ttn([{"number": "MEEST777888"}]), "MEEST777888")
        self.assertEqual(rd._find_ttn(True), "")


class BotTtnTests(_Rz, TestCase):
    def setUp(self):
        cache.clear()
        TelegramSettings.objects.update_or_create(
            pk=1, defaults={"bot_token": "t", "chat_id": "-100", "is_enabled": True}
        )

    def _cb(self, data):
        return {"id": "1", "data": data, "message": {"message_id": 7, "chat": {"id": -100}}}

    def test_button_only_for_rozetka_delivery(self):
        order = self._rz(size="0.6х1.0", status=Order.STATUS_PAID)
        self.assertEqual(ttn_button(order)["callback_data"], f"{CB_TTN}:{order.pk}")
        buttons = [b for row in order_keyboard(order)["inline_keyboard"] for b in row]
        self.assertTrue(any(b["text"].startswith("📦 Створити ТТН") for b in buttons))
        self.assertIsNone(ttn_button(self._rz(address=NP_ADDRESS)))
        self.assertIsNone(ttn_button(self._order()))
        order.ttn = "RZ555"
        self.assertEqual(ttn_button(order)["callback_data"], f"{CB_TTN_LABEL}:{order.pk}")

    def test_parcel_from_real_item(self):
        box = rd.parcel(order_items(self._rz(size="0.6х1.0", status=Order.STATUS_PAID)))
        self.assertEqual(box["length"], 63)
        self.assertLessEqual(box["weight"], 10)

    @patch("project.telegram_api.answer_callback_query")
    @patch("project.telegram_api.send_message")
    @patch("project.rozetka_api.RozetkaClient")
    def test_preview_then_create(self, client_cls, send, answer):
        client = MagicMock()
        client.request.side_effect = lambda method, path, **kw: (
            INFO if "get-user-info" in path else {"ttn": "RZ0001112223"}
        )
        client.request_file.return_value = b"%PDF-1.4"
        client_cls.return_value = client
        order = self._rz(size="0.6х1.0", status=Order.STATUS_PAID)

        self.assertTrue(handle_order_callback(self._cb(f"{CB_TTN}:{order.pk}")))
        preview = send.call_args.args[0]
        self.assertIn("Власенко", preview)
        self.assertIn("Meest №2", preview)
        self.assertIn("63x", preview)
        go = send.call_args.kwargs["reply_markup"]["inline_keyboard"][0][0]
        self.assertEqual(go["callback_data"], f"{CB_TTN_GO}:{order.pk}")
        client.request.assert_called_once()  # preview creates nothing

        with patch("project.telegram_api.send_document", return_value={"ok": True}) as doc:
            self.assertTrue(handle_order_callback(self._cb(go["callback_data"])))
        create = [c for c in client.request.call_args_list if c.args[1].endswith("create-ttn")]
        self.assertEqual(len(create), 1)
        self.assertEqual(create[0].kwargs["json"]["order_id"], order.rozetka_order_id)
        order.refresh_from_db()
        self.assertEqual(order.ttn, "RZ0001112223")
        self.assertEqual(doc.call_args.args[0], b"%PDF-1.4")
        self.assertEqual(doc.call_args.kwargs["filename"], "ttn-RZ0001112223.pdf")

        # a second tap never creates a second TTN
        handle_order_callback(self._cb(go["callback_data"]))
        create = [c for c in client.request.call_args_list if c.args[1].endswith("create-ttn")]
        self.assertEqual(len(create), 1)

    @patch("project.telegram_api.answer_callback_query")
    @patch("project.telegram_api.send_message")
    @patch("project.rozetka_api.RozetkaClient")
    def test_create_error_is_reported(self, client_cls, send, answer):
        from project.rozetka_api import RozetkaError

        client = MagicMock()

        def request(method, path, **kw):
            if "get-user-info" in path:
                return INFO
            raise RozetkaError("POST create-ttn: [1005] Перевірте дані")

        client.request.side_effect = request
        client_cls.return_value = client
        order = self._rz(size="0.6х1.0", status=Order.STATUS_PAID)
        handle_order_callback(self._cb(f"{CB_TTN_GO}:{order.pk}"))
        self.assertIn("Rozetka не створила ТТН", send.call_args.args[0])
        self.assertIn("1005", send.call_args.args[0])
        order.refresh_from_db()
        self.assertEqual(order.ttn, "")


class PaymentGateTests(_Rz, TestCase):
    def setUp(self):
        cache.clear()
        TelegramSettings.objects.update_or_create(
            pk=1, defaults={"bot_token": "t", "chat_id": "-100", "is_enabled": True}
        )

    def test_unpaid_prepay_has_no_ttn_button(self):
        order = self._rz(size="0.6х1.0", status=Order.STATUS_AWAITING_PAYMENT)
        self.assertIsNone(ttn_button(order))
        cash = self._rz(size="0.6х1.0", payment_type=Order.PAYMENT_CASH)
        self.assertIsNotNone(ttn_button(cash))

    @patch("project.telegram_api.answer_callback_query")
    @patch("project.rozetka_api.RozetkaClient")
    def test_unpaid_prepay_refuses_create(self, client_cls, answer):
        order = self._rz(size="0.6х1.0")
        handle_order_callback({"id": "1", "data": f"{CB_TTN_GO}:{order.pk}",
                               "message": {"message_id": 7, "chat": {"id": -100}}})
        client_cls.return_value.request.assert_not_called()
        self.assertIn("Спершу оплата", answer.call_args.args[1])

    def test_awaiting_payment_pushes_status_55(self):
        from project.rozetka_status import RZ_AWAITING_PAYMENT, push_for_change

        order = self._rz(status=Order.STATUS_AWAITING_PAYMENT)
        push = push_for_change(order, {"status": Order.STATUS_NEW, "ttn": ""})
        self.assertEqual(push.status, RZ_AWAITING_PAYMENT)
        self.assertEqual(push.label, "Очікує отримання оплати")
        self.assertIsNone(push_for_change(order, {"status": Order.STATUS_AWAITING_PAYMENT, "ttn": ""}))

    def test_shipped_with_rozetka_delivery_ttn_pushes_nothing(self):
        from order.bot_status import consequences
        from project.rozetka_status import RZ_SHIPPED, push_for_change

        order = self._rz(status=Order.STATUS_SHIPPED, ttn="RMP-541837986")
        self.assertIsNone(push_for_change(order, {"status": Order.STATUS_PAID, "ttn": "RMP-541837986"}))
        text = "\n".join(consequences(order, Order.STATUS_SHIPPED))
        self.assertIn("ТТН уже є: RMP-541837986", text)
        self.assertNotIn("14 цифр", text)
        # Nova Poshta TTN still goes to Rozetka as before.
        order.ttn = "20450012345678"
        self.assertEqual(push_for_change(order, {"status": Order.STATUS_PAID, "ttn": ""}).status, RZ_SHIPPED)


    @patch("project.rozetka_status.schedule")
    @patch("project.telegram_api.answer_callback_query")
    @patch("project.telegram_api.edit_message_text")
    def test_ttn_button_appears_after_paid_in_bot(self, edit, answer, schedule):
        order = self._rz(size="0.6х1.0", status=Order.STATUS_AWAITING_PAYMENT)
        handle_order_callback({"id": "1", "data": f"ordok:{order.pk}:p",
                               "message": {"message_id": 9, "chat": {"id": -100}}})
        order.refresh_from_db()
        self.assertEqual(order.status, Order.STATUS_PAID)
        buttons = [b for row in edit.call_args.kwargs["reply_markup"]["inline_keyboard"] for b in row]
        self.assertTrue(any(b["callback_data"] == f"{CB_TTN}:{order.pk}" for b in buttons), buttons)
