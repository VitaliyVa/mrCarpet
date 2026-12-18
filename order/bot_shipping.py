"""The shipping chat: a separate Telegram group for whoever takes parcels to
Nova Poshta or Meest. It sees only what the parcel needs: who, where, what,
cash on delivery, who pays the delivery. No email, promo codes or checks.

Main shop chat, under the order card:
  ordsh:<pk>  «🚚 Передати на відправку»: posts the card to the shipping chat,
              a second tap refreshes it there (after a corrected address).
Shipping chat, under the card:
  shtn:<pk>   «✍️ Ввести ТТН»: the same TTN prompt as the main chat; the reply
              sets the TTN and «Відправлено» (order/bot_status.handle_ttn_reply)
  shdl:<pk>   «🗑 Видалити» -> shdy:<pk> yes / shdn:<pk> no
  /clean      removes the cards of shipped, completed and cancelled orders
Any chat:
  /chatid     the chat and topic id, to paste into the admin

The card follows the order: cancelled -> «НЕ ВІДПРАВЛЯТИ» plus a reply (an
edit alone does not ping anyone), shipped -> TTN shown, buttons gone.
"""

from __future__ import annotations

import html
import logging
import threading

from django.db import close_old_connections, transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

CB_SEND = "ordsh"
CB_TTN = "shtn"
CB_DELETE = "shdl"
CB_DELETE_YES = "shdy"
CB_DELETE_NO = "shdn"
SHIP_ACTIONS = (CB_TTN, CB_DELETE, CB_DELETE_YES, CB_DELETE_NO)
EXTRA_IDS_MAX = 255


def _esc(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=False)


def _settings():
    from project.models import TelegramSettings

    return TelegramSettings.load()


def shipping_chat() -> tuple[str, str] | None:
    """(chat id, topic id or "") of the shipping group, None when off."""
    try:
        settings = _settings()
    except Exception:
        logger.exception("telegram settings load failed")
        return None
    if not settings.shipping_ready:
        return None
    return settings.shipping_chat_id.strip(), (settings.shipping_thread_id or "").strip()


def is_shipping_chat(chat_id) -> bool:
    chat = shipping_chat()
    return bool(chat) and str(chat_id or "").strip() == chat[0]


def _number(order) -> str:
    return str(order.order_number or order.pk)


# ---------------------------------------------------------------- card ---


def unpaid(order) -> bool:
    """Money first: these must not leave the shop yet."""
    from order.models import Order

    if order.payment_type == Order.PAYMENT_ROZETKA_UNPAID:
        return True
    if order.status == Order.STATUS_AWAITING_PAYMENT:  # LiqPay not paid yet
        return True
    return order.payment_type == Order.PAYMENT_PREPAY and order.status not in (
        Order.STATUS_PAID, Order.STATUS_SHIPPED, Order.STATUS_COMPLETED,
    )


def _payment_line(order) -> str:
    from order.models import Order

    total = f"{float(order.total_price or 0):.0f} грн"
    if unpaid(order):
        return "⛔ Ще не оплачено. Не відправляти"
    if order.payment_type == Order.PAYMENT_CASH:
        return f"💰 Накладений платіж: {total}"
    return "✅ Оплачено, без накладеного платежу"


def _payer_line(order) -> str:
    from order.customer_contact import ROZETKA_DELIVERY, carrier

    if carrier(order) == ROZETKA_DELIVERY:
        return "🧾 Доставка ROZETKA Delivery: ТТН і етикетка кнопкою нижче"
    if getattr(order, "rozetka_smart", None) is True:
        return "🧾 Доставку платить: третя особа (Rozetka Smart)"
    if order.free_shipping:
        return "🧾 Доставку платить: ми (відправник)"
    return "🧾 Доставку платить: отримувач"


def _header(order) -> str:
    from order.models import Order

    if order.status == Order.STATUS_CANCELLED:
        return "❌ СКАСОВАНО, НЕ ВІДПРАВЛЯТИ"
    if order.status in (Order.STATUS_SHIPPED, Order.STATUS_COMPLETED):
        return "✅ Відправлено"
    return "🚚 На відправку"


def card_text(order) -> str:
    from order.customer_contact import _is_rozetka, _item_label, _parcel, carrier, order_items
    from order.email_utils import delivery_parts
    from order.models import Order

    items = order_items(order)
    city, branch = delivery_parts(order.city, order.address)
    name = f"{order.name or ''} {order.surname or ''}".strip() or "—"
    lines = [
        f"<b>{_esc(_header(order))}</b> · №{_esc(_number(order))}"
        + (" · ROZETKA" if _is_rozetka(order) else ""),
    ]
    if getattr(order, "is_test", False):
        lines.append("🧪 ТЕСТОВЕ замовлення, не відправляти")
    lines += [
        "",
        f"👤 {_esc(name)}",
        f"📞 <code>{_esc(order.phone or '—')}</code>",
        f"🚛 {_esc(carrier(order))}",
        f"📍 {_esc(city or '—')}" + (f", {_esc(branch)}" if branch else ", ⚠️ відділення не вказано"),
        "",
    ]
    lines += [f"🛍 {_esc(_item_label(i))}" for i in items] or ["🛍 (див. замовлення)"]
    parcel = _parcel(items)
    if parcel:
        lines.append(f"📦 ~{parcel[0]:g} кг, найдовша сторона ~{parcel[1]} см (оцінка)")
    lines += [
        "",
        _esc(_payment_line(order)),
        f"🛡 Оголошена вартість: {float(order.total_price or 0):.0f} грн",
        _esc(_payer_line(order)),
    ]
    ttn = (order.ttn or "").strip()
    if ttn:
        lines.append(f"🧾 ТТН: <code>{_esc(ttn)}</code>")
    if order.source == Order.SOURCE_SITE and (order.message or "").strip():
        lines.append(f"💬 {_esc(order.message.strip()[:300])}")
    return "\n".join(lines)


def card_keyboard(order) -> dict:
    from order.bot_ttn import can_ship, ttn_button
    from order.models import Order

    rows = []
    active = order.status not in (Order.STATUS_CANCELLED, Order.STATUS_SHIPPED, Order.STATUS_COMPLETED)
    if order.status != Order.STATUS_CANCELLED:
        if can_ship(order):  # ROZETKA Delivery: create the TTN / print the label here
            button = ttn_button(order)
            if button is not None:
                rows.append([button])
        elif active and not unpaid(order):
            rows.append([{"text": "✍️ Ввести ТТН", "callback_data": f"{CB_TTN}:{order.pk}"}])
    rows.append([{"text": "🗑 Видалити", "callback_data": f"{CB_DELETE}:{order.pk}"}])
    return {"inline_keyboard": rows}


def main_button(order, sent_by: str = "") -> dict | None:
    """The button under the order card in the main chat, None when off/irrelevant."""
    from order.models import Order

    if order.status in (Order.STATUS_CANCELLED, Order.STATUS_SHIPPED, Order.STATUS_COMPLETED):
        return None
    if not shipping_chat():
        return None
    callback = f"{CB_SEND}:{order.pk}"
    if order.shipping_message_id:
        text = f"🚚 На відправці: {sent_by} · оновити" if sent_by else "🚚 На відправці · оновити"
        return {"text": text[:60], "callback_data": callback}
    return {"text": "🚚 Передати на відправку", "callback_data": callback}


# ---------------------------------------------------------- bookkeeping ---


def _extra_ids(order) -> list[int]:
    return [int(x) for x in (order.shipping_extra_ids or "").split(",") if x.strip().isdigit()]


def remember(order_pk: int, data) -> None:
    """Keep a bot message id (a sendMessage result) to delete with the card."""
    from order.models import Order

    try:
        message_id = int(((data or {}).get("result") or {}).get("message_id") or 0)
    except (TypeError, ValueError, AttributeError):
        return
    if not message_id:
        return
    order = Order.objects.filter(pk=order_pk).only("shipping_extra_ids").first()
    if order is None:
        return
    ids = _extra_ids(order) + [message_id]
    value = ",".join(str(i) for i in ids)
    while len(value) > EXTRA_IDS_MAX:  # oldest first out
        ids = ids[1:]
        value = ",".join(str(i) for i in ids)
    Order.objects.filter(pk=order_pk).update(shipping_extra_ids=value)


def remember_if_shipping(order, chat_id, data) -> None:
    if is_shipping_chat(chat_id):
        remember(order.pk, data)


def _send(text, *, markup=None, reply_to=None):
    from project.telegram_api import send_message

    chat, thread = shipping_chat()
    return send_message(
        text,
        chat_id=chat,
        message_thread_id=thread,  # "" = no topic, never the shop chat's one
        reply_markup=markup,
        reply_to_message_id=reply_to,
        parse_mode="HTML",
    )


def _edit_card(order) -> bool:
    from project.telegram_api import edit_message_text

    chat, _thread = shipping_chat()
    data = edit_message_text(
        chat, order.shipping_message_id, card_text(order),
        reply_markup=card_keyboard(order), parse_mode="HTML",
    )
    return bool(data.get("ok")) or "not modified" in str(data.get("description", "")).lower()


# ------------------------------------------------------------------ send ---


def send_card(order) -> tuple[bool, str]:
    """Post (or refresh) the card in the shipping chat. Returns (ok, message)."""
    from order.models import Order

    if not shipping_chat():
        return False, "Чат відправок не налаштовано: адмінка → Налаштування Telegram"
    if order.status == Order.STATUS_CANCELLED:
        return False, "Замовлення скасоване"
    if order.status in (Order.STATUS_SHIPPED, Order.STATUS_COMPLETED):
        return False, "Вже відправлено"
    if unpaid(order):
        return False, "Спершу оплата: коли гроші прийдуть, поставте «Оплачено»"
    if order.shipping_message_id and _edit_card(order):
        remember(order.pk, _send(
            f"✏️ №{_esc(_number(order))}: дані оновлено, дивіться картку",
            reply_to=order.shipping_message_id,
        ))
        return True, "Оновлено в чаті відправок"
    data = _send(card_text(order), markup=card_keyboard(order))
    message_id = ((data or {}).get("result") or {}).get("message_id")
    if not message_id:
        return False, "Telegram не прийняв повідомлення. Чи є бот у групі відправок?"
    Order.objects.filter(pk=order.pk).update(
        shipping_message_id=message_id,
        shipping_sent_at=order.shipping_sent_at or timezone.now(),
    )
    order.refresh_from_db()
    return True, "Передано в чат відправок"


# ------------------------------------------------------------ automatic ---


def auto_eligible(order) -> bool:
    """Posted by itself once: not a test, not cancelled or shipped, paid if it
    has to be. Unpaid ones come later, on the save that marks them paid."""
    from order.models import Order

    return bool(
        shipping_chat()
        and not order.shipping_sent_at
        and not getattr(order, "is_test", False)
        and order.status not in (Order.STATUS_CANCELLED, Order.STATUS_SHIPPED, Order.STATUS_COMPLETED)
        and not unpaid(order)
    )


def auto_send(order_pk: int) -> bool:
    """The new order's card, posted together with the shop chat card.

    shipping_sent_at is claimed with one UPDATE first, so the checkout hook
    and the «paid» save cannot both post it.
    """
    from order.models import Order

    order = Order.objects.filter(pk=order_pk).first()
    if order is None or not auto_eligible(order):
        return False
    now = timezone.now()
    if not Order.objects.filter(pk=order_pk, shipping_sent_at__isnull=True).update(shipping_sent_at=now):
        return False
    order.refresh_from_db()
    ok, result = send_card(order)
    if not ok:
        Order.objects.filter(pk=order_pk, shipping_message_id__isnull=True).update(shipping_sent_at=None)
        logger.warning("shipping chat: order %s not posted: %s", order_pk, result)
    return ok


def schedule_auto(order_pk: int) -> None:
    transaction.on_commit(lambda: start_background(auto_send, order_pk))


# ------------------------------------------------------- follow the order ---


def start_background(fn, *args) -> None:
    """Separate thread (tests replace this to run inline)."""

    def _run():
        close_old_connections()
        try:
            fn(*args)
        except Exception:
            logger.exception("shipping chat sync failed")
        finally:
            close_old_connections()

    threading.Thread(target=_run, daemon=True, name="shipping-chat").start()


def schedule_sync(order_pk: int, before_status: str | None) -> None:
    transaction.on_commit(lambda: start_background(sync_card, order_pk, before_status))


def sync_card(order_pk: int, before_status: str | None) -> None:
    """Status / TTN changed anywhere (admin, bot, Nova Poshta, Rozetka)."""
    from order.models import Order

    order = Order.objects.filter(pk=order_pk).first()
    if order is None or not order.shipping_message_id or not shipping_chat():
        return
    _edit_card(order)
    number = _esc(_number(order))
    if order.status == Order.STATUS_CANCELLED and before_status != Order.STATUS_CANCELLED:
        note = f"❌ №{number} СКАСОВАНО. Не відправляйте!"
    elif before_status == Order.STATUS_CANCELLED and order.status != Order.STATUS_CANCELLED:
        note = f"↩️ №{number} знову актуальне, можна відправляти"
    else:
        return
    remember(order.pk, _send(note, reply_to=order.shipping_message_id))


# -------------------------------------------------------------- deleting ---


def delete_card(order, card_message_id: int | None = None) -> int:
    """Delete the card and the bot's other messages about the order.

    A message Telegram will not delete (older than ~48 h) is shrunk to one
    line instead, so the chat still gets shorter. Returns how many went.
    """
    from order.models import Order
    from project.telegram_api import delete_message, edit_message_text

    chat, _thread = shipping_chat()
    card_id = card_message_id or order.shipping_message_id
    removed = 0
    for message_id in _extra_ids(order):
        if delete_message(chat, message_id):
            removed += 1
    if card_id:
        if delete_message(chat, card_id):
            removed += 1
        else:
            edit_message_text(chat, card_id, f"🗑 №{_number(order)} прибрано", reply_markup={"inline_keyboard": []})
    fields = {"shipping_extra_ids": ""}
    if not card_message_id or card_message_id == order.shipping_message_id:
        fields["shipping_message_id"] = None
    Order.objects.filter(pk=order.pk).update(**fields)
    return removed


def clean_chat() -> int:
    """/clean: cards of orders nobody has to ship any more."""
    from order.models import Order

    done = Order.objects.filter(
        shipping_message_id__isnull=False,
        status__in=(Order.STATUS_SHIPPED, Order.STATUS_COMPLETED, Order.STATUS_CANCELLED),
    )
    count = 0
    for order in done[:100]:
        delete_card(order)
        count += 1
    return count


# ------------------------------------------------------------- telegram ---


def _who(callback: dict) -> str:
    user = callback.get("from") or {}
    return str(user.get("first_name") or user.get("username") or "").strip()[:30]


def handle_send(callback: dict, order, chat_id: str) -> None:
    """Main chat: «🚚 Передати на відправку»."""
    from order.customer_contact import order_keyboard
    from project.telegram_api import answer_callback_query, edit_reply_markup

    ok, result = send_card(order)
    answer_callback_query(callback.get("id"), result, show_alert=not ok)
    message = callback.get("message") or {}
    if ok and message.get("message_id"):
        order.refresh_from_db()
        edit_reply_markup(chat_id, message["message_id"], order_keyboard(order, shipped_by=_who(callback)))


def handle_shipping_callback(callback: dict) -> bool:
    """Buttons under the card in the shipping chat. True when handled."""
    data = callback.get("data") or ""
    action, _, raw_pk = data.partition(":")
    if action not in SHIP_ACTIONS:
        return False

    from order.bot_status import ttn_prompt
    from order.models import Order
    from project.telegram_api import answer_callback_query, edit_reply_markup, send_message

    cq_id = callback.get("id")
    message = callback.get("message") or {}
    chat_id = str((message.get("chat") or {}).get("id") or "")
    message_id = message.get("message_id")
    try:
        if not is_shipping_chat(chat_id):
            answer_callback_query(cq_id, "Чужий чат", show_alert=True)
            return True
        order = Order.objects.filter(pk=int(raw_pk or 0)).first()
        if order is None:
            answer_callback_query(cq_id, "Замовлення не знайдено", show_alert=True)
            return True
        if action == CB_TTN:
            if order.status == Order.STATUS_CANCELLED:
                answer_callback_query(cq_id, "Замовлення скасоване, не відправляйте", show_alert=True)
                return True
            remember(order.pk, send_message(
                ttn_prompt(order), chat_id=chat_id,
                message_thread_id=message.get("message_thread_id") or "",
                reply_markup={"force_reply": True, "input_field_placeholder": "Номер накладної"},
            ))
            answer_callback_query(cq_id)
        elif action == CB_DELETE:
            sure = "🗑 Так, видалити"
            if order.status not in (Order.STATUS_SHIPPED, Order.STATUS_COMPLETED, Order.STATUS_CANCELLED):
                sure = "🗑 Так (ще НЕ відправлено)"
            edit_reply_markup(chat_id, message_id, {"inline_keyboard": [[
                {"text": sure, "callback_data": f"{CB_DELETE_YES}:{order.pk}"},
                {"text": "↩️ Ні", "callback_data": f"{CB_DELETE_NO}:{order.pk}"},
            ]]})
            answer_callback_query(cq_id, "Видалити картку?")
        elif action == CB_DELETE_NO:
            edit_reply_markup(chat_id, message_id, card_keyboard(order))
            answer_callback_query(cq_id)
        else:  # CB_DELETE_YES
            delete_card(order, message_id)
            answer_callback_query(cq_id, "Видалено")
    except Exception:
        logger.exception("shipping callback failed: %s", data)
        try:
            answer_callback_query(cq_id, "Помилка, спробуйте ще раз", show_alert=True)
        except Exception:
            pass
    return True


def handle_command(message: dict) -> bool:
    """/chatid anywhere, /clean in the shipping chat. True when handled."""
    from project.telegram_api import delete_message, send_message

    text = (message.get("text") or "").strip().lower()
    command = text.split()[0].split("@")[0] if text.startswith("/") else ""
    if command not in ("/chatid", "/clean"):
        return False
    chat_id = str((message.get("chat") or {}).get("id") or "")
    thread = message.get("message_thread_id")
    if command == "/chatid":
        lines = [f"Chat ID: <code>{_esc(chat_id)}</code>"]
        if thread:
            lines.append(f"Topic ID: <code>{_esc(thread)}</code>")
        lines.append("Вставте в адмінці: Налаштування Telegram → «Чат відправок».")
        send_message("\n".join(lines), chat_id=chat_id, message_thread_id=thread or "",
                     reply_to_message_id=message.get("message_id"), parse_mode="HTML")
        return True
    if not is_shipping_chat(chat_id):
        return False
    count = clean_chat()
    delete_message(chat_id, message.get("message_id"))
    send_message(
        f"🧹 Прибрано карток: {count} (відправлені і скасовані)" if count
        else "🧹 Прибирати нічого: відправлених і скасованих карток немає",
        chat_id=chat_id, message_thread_id=thread or "",
    )
    return True
