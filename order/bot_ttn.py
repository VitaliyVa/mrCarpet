"""Telegram buttons for ROZETKA Delivery shipments (see project/rozetka_delivery.py).

📦 Створити ТТН  -> preview: buyer branch, our Meest branch, weight and box
✅ Так, створити -> creates the TTN on Rozetka, saves it in the order, sends the label PDF
🖨 Етикетка ТТН  -> the label PDF again
"""

from __future__ import annotations

import html
import logging

from django.core.cache import cache

logger = logging.getLogger(__name__)

CB_TTN = "ordtn"
CB_TTN_GO = "ordtg"
CB_TTN_LABEL = "ordtl"
ACTIONS = (CB_TTN, CB_TTN_GO, CB_TTN_LABEL)


def _esc(value) -> str:
    return html.escape(str(value or ""), quote=False)


def can_ship(order) -> bool:
    from order.customer_contact import ROZETKA_DELIVERY, _is_rozetka, carrier

    return bool(_is_rozetka(order) and carrier(order) == ROZETKA_DELIVERY)


def waits_for_money(order) -> bool:
    """Payment to our account: no TTN until the order is marked «Оплачено»."""
    from order.models import Order

    return order.payment_type == Order.PAYMENT_PREPAY and order.status not in (
        Order.STATUS_PAID, Order.STATUS_SHIPPED, Order.STATUS_COMPLETED,
    )


def ttn_button(order) -> dict | None:
    if not can_ship(order):
        return None
    if waits_for_money(order) and not (order.ttn or "").strip():
        return None
    if (order.ttn or "").strip():
        return {"text": f"🖨 Етикетка ТТН {order.ttn.strip()}"[:60], "callback_data": f"{CB_TTN_LABEL}:{order.pk}"}
    return {"text": "📦 Створити ТТН ROZETKA Delivery", "callback_data": f"{CB_TTN}:{order.pk}"}


def _plan(order, client):
    from order.customer_contact import order_items
    from project import rozetka_delivery as rd

    info = rd.user_info(client, int(order.rozetka_order_id))
    box = rd.parcel(order_items(order))
    rd.check_limits(info, box)
    branch = rd.sender_branch(box["weight"])
    return info, box, branch


def preview_text(order, info: dict, box: dict, branch) -> str:
    number = order.rozetka_order_id
    street = ", ".join(p for p in (info.get("street"), info.get("houseNumber")) if p)
    roll = "складіть вдвоє і скрутіть рулоном" if box["folded"] else "скрутіть рулоном"
    amount = str(info.get("amount") or order.total_price or "").split(".")[0]
    payer = "Rozetka (Smart), з нас тільки комісія" if order.rozetka_smart else "ми (відправник), Rozetka спише з балансу"
    lines = [
        f"<b>📦 ТТН ROZETKA Delivery, замовлення №{_esc(number)}</b>",
        "",
        f"👤 Отримувач: {_esc(info.get('name'))}, {_esc(info.get('phone'))}",
        f"📍 {_esc(info.get('city'))}, {_esc(street)}",
        f"🏤 Здаємо: Meest {_esc(branch[3])}, {_esc(branch[1])} (до {branch[2]:g} кг)",
        f"⚖️ Посилка: {box['weight']:g} кг, {box['length']}x{box['width']}x{box['height']} см ({roll})",
        f"🛡 Оголошена вартість: {_esc(amount)} грн",
        f"🚚 Доставку платить: {payer}",
        "",
        "Вага і розмір пораховані з розміру килима в замовленні. Якщо відправляєте інший килим "
        "або цифри не ті, створіть ТТН у кабінеті Rozetka (Модулі → ROZETKA Delivery).",
    ]
    return "\n".join(lines)


def _reply(text, message, chat_id, markup=None, order=None):
    from project.telegram_api import send_message

    data = send_message(
        text,
        chat_id=chat_id,
        message_thread_id=message.get("message_thread_id"),
        reply_to_message_id=message.get("message_id"),
        reply_markup=markup,
        parse_mode="HTML",
    )
    if order is not None:
        _remember(order, chat_id, data)
    return data


def _remember(order, chat_id, data) -> None:
    """In the shipping chat, these go away together with the card."""
    try:
        from order.bot_shipping import remember_if_shipping

        remember_if_shipping(order, chat_id, data)
    except Exception:
        logger.exception("shipping chat remember failed")


def _send_label(client, order, message, chat_id) -> bool:
    from project import rozetka_delivery as rd
    from project.telegram_api import send_document

    ttn = (order.ttn or "").strip()
    try:
        pdf = rd.label_pdf(client, ttn)
    except Exception as exc:
        logger.warning("rozetka label %s failed: %s", ttn, exc)
        _reply(
            f"🖨 Етикетку ТТН {_esc(ttn)} не вдалося отримати: {_esc(exc)}\n"
            "Її можна роздрукувати в кабінеті: Модулі → ROZETKA Delivery → Список ТТН.",
            message, chat_id, order=order,
        )
        return False
    result = send_document(
        pdf,
        filename=f"ttn-{ttn}.pdf",
        caption=f"🖨 Етикетка ТТН {ttn}, замовлення №{order.rozetka_order_id}. "
                "Наклейте на рулон і здайте у відділення Meest.",
        chat_id=chat_id,
        message_thread_id=message.get("message_thread_id"),
        reply_to_message_id=message.get("message_id"),
    )
    _remember(order, chat_id, result)
    return bool(result.get("ok"))


def handle(callback: dict, order, chat_id: str, action: str) -> None:
    from project import rozetka_delivery as rd
    from project.rozetka_api import RozetkaClient
    from project.telegram_api import answer_callback_query

    cq_id = callback.get("id")
    message = callback.get("message") or {}
    if not can_ship(order):
        answer_callback_query(cq_id, "Це не замовлення з доставкою ROZETKA Delivery", show_alert=True)
        return
    client = RozetkaClient()

    if action == CB_TTN_LABEL:
        answer_callback_query(cq_id, "Завантажую етикетку…")
        _send_label(client, order, message, chat_id)
        return

    if (order.ttn or "").strip():
        answer_callback_query(cq_id, f"ТТН уже є: {order.ttn}", show_alert=True)
        return
    if waits_for_money(order):
        answer_callback_query(
            cq_id, "Спершу оплата: коли гроші прийдуть, поставте статус «Оплачено» (🔄 Статус)",
            show_alert=True,
        )
        return

    if action == CB_TTN:
        answer_callback_query(cq_id, "Перевіряю дані на Rozetka…")
        try:
            info, box, branch = _plan(order, client)
        except Exception as exc:
            _reply(f"📦 ТТН зараз не створити: {_esc(exc)}", message, chat_id, order=order)
            return
        markup = {"inline_keyboard": [[
            {"text": "✅ Так, створити ТТН", "callback_data": f"{CB_TTN_GO}:{order.pk}"},
        ]]}
        _reply(preview_text(order, info, box, branch), message, chat_id, markup, order=order)
        return

    # CB_TTN_GO: one creation at a time per order, even on a double tap.
    lock = f"rd-ttn-{order.pk}"
    if not cache.add(lock, 1, 120):
        answer_callback_query(cq_id, "ТТН уже створюється, зачекайте", show_alert=True)
        return
    answer_callback_query(cq_id, "Створюю ТТН…")
    try:
        info, box, _branch = _plan(order, client)
        payload = rd.build_payload(int(order.rozetka_order_id), info, box)
        ttn = rd.create_ttn(client, int(order.rozetka_order_id), payload)
    except Exception as exc:
        logger.warning("rozetka create-ttn for order %s failed: %s", order.pk, exc)
        _reply(
            f"❌ Rozetka не створила ТТН: {_esc(exc)}\n"
            "Можна створити в кабінеті: Модулі → ROZETKA Delivery → Створення ТТН.",
            message, chat_id, order=order,
        )
        cache.delete(lock)
        return
    order.ttn = ttn
    order.save(update_fields=["ttn"])
    _reply(
        f"✅ ТТН створено: <code>{_esc(ttn)}</code>\n"
        f"Замовлення №{_esc(order.rozetka_order_id)}, {box['weight']:g} кг, "
        f"{box['length']}x{box['width']}x{box['height']} см. Етикетка нижче.",
        message, chat_id, order=order,
    )
    _send_label(client, order, message, chat_id)
