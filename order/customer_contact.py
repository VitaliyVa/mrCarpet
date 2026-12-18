"""Order follow-up helpers for the shop Telegram chat.

* order_checks(order): warnings and hints shown under the «Нове замовлення»
  notification (wrong phone, parcel too long for a post box, repeat or
  previously cancelled buyer, last item in stock, ...).
* customer_message(order): ready text the manager copies into Viber,
  Telegram or SMS to confirm the order without a call.
* call_script(order): what to say when calling the buyer.
* order_keyboard(order) / handle_order_callback(cq): the two bot buttons.

Everything here is best effort: any failure returns an empty result, so the
order notification itself is never blocked.
"""

from __future__ import annotations

import html
import logging
import re
from datetime import timedelta

from django.conf import settings as django_settings
from django.core import signing
from django.utils import timezone

logger = logging.getLogger(__name__)

CB_MESSAGE = "ordtx"
CB_CALL = "ordcl"
CB_REQUISITES = "ordrq"
CB_WAIT = "ordwt"
SIGN_SALT = "order-viber"
LINK_MAX_AGE = 60 * 60 * 24 * 30

# Nova Poshta limits (approximate, from NP rules as of 2026): post boxes hold
# parcels up to about 60 cm and 20 kg; branches «до N кг» take items up to
# about 120 cm on the longest side.
POST_BOX_MAX_CM = 60
POST_BOX_MAX_KG = 20
LIMITED_BRANCH_MAX_CM = 120
BIG_COD_SUM = 3000
FREE_SHIPPING_HINT_GAP = 500

_MOBILE_CODES = {
    "39", "50", "63", "66", "67", "68", "73", "77", "91", "92", "93", "94",
    "95", "96", "97", "98", "99",
}
_BRANCH_LIMIT_RE = re.compile(r"до\s*(\d+)\s*кг", re.IGNORECASE)


def _esc(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=False)


def normalize_phone(phone: str | None) -> str:
    """'+380 73 209 59 12' / '073 209 5912' -> '380732095912' ('' if unknown)."""
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 10 and digits.startswith("0"):
        digits = "38" + digits
    elif len(digits) == 9:
        digits = "380" + digits
    return digits if len(digits) == 12 and digits.startswith("380") else ""


def is_mobile(phone: str | None) -> bool:
    digits = normalize_phone(phone)
    return bool(digits) and digits[3:5] in _MOBILE_CODES


# ---------------------------------------------------------------- items ---


def _product_params(product) -> dict:
    from project.merchant_feed import product_specs
    from project.prom_feed import _ROZETKA_SPEC_NAMES

    params = {}
    for name, value in product_specs(product):
        mapped = _ROZETKA_SPEC_NAMES.get(name.lower(), name)
        if mapped and mapped not in params:
            params[mapped] = value
    return params


def order_items(order) -> list[dict]:
    """[{title, size, quantity, length, last, ship}] for the order cart."""
    from project.merchant_feed import format_size
    from project.rozetka_logistics import logistics

    try:
        rows = order.cart.cart_products.select_related(
            "product_attr__product", "product_attr__size"
        )
    except Exception:
        return []
    items = []
    for cp in rows:
        attr = cp.product_attr
        product = getattr(attr, "product", None)
        size = format_size(attr.size.title if attr and attr.size else "")
        ship = None
        if product is not None and size:
            try:
                ship = logistics(product.title, size, _product_params(product))
            except Exception:
                ship = None
        items.append(
            {
                "title": getattr(product, "title", "") or "—",
                "size": size,
                "quantity": cp.quantity or 1,
                "length": cp.length,
                "last": bool(
                    attr is not None
                    and not getattr(attr, "custom_attribute", False)
                    and (attr.quantity or 0) <= 0
                ),
                "ship": ship,
            }
        )
    return items


def _parcel(items) -> tuple[float, int] | None:
    """(total kg, longest package side cm) or None when unknown."""
    known = [i for i in items if i["ship"]]
    if not known or len(known) != len(items):
        return None
    weight = sum(i["ship"]["weight_kg"] * i["quantity"] for i in known)
    longest = max(max(i["ship"]["package"]) for i in known)
    return round(weight, 1), int(longest)


def _item_label(item) -> str:
    size = f", {item['size']}" if item["size"] else ""
    length = f", {item['length']} м" if item["length"] else ""
    return f"{item['title']}{size}{length}, {item['quantity']} шт."


# --------------------------------------------------------------- checks ---


def _same_phone_orders(order):
    from order.models import Order

    digits = normalize_phone(order.phone)
    if not digits:
        return Order.objects.none()
    pattern = r"\D*".join(digits[-9:]) + r"\D*$"
    return Order.objects.exclude(pk=order.pk).filter(phone__regex=pattern)


def _shop_threshold() -> int:
    try:
        from project.free_shipping import get_shop_settings

        settings = get_shop_settings()
        if settings.free_shipping_enabled:
            return int(settings.free_shipping_threshold or 0)
    except Exception:
        pass
    return 0


def order_checks(order, items=None) -> list[str]:
    """Plain-text lines, each starting with ⚠️ (act) or ℹ️ (good to know)."""
    from order.models import Order

    lines: list[str] = []
    try:
        items = order_items(order) if items is None else items
        address = (order.address or "").lower()

        if getattr(order, "is_test", False):
            reason = getattr(order, "test_reason", "") or "позначка в адмінці"
            lines.append(f"🧪 ТЕСТОВЕ замовлення ({reason}). Не відправляти")
        if order.payment_type == Order.PAYMENT_ROZETKA_UNPAID:
            lines.append("⚠️ Rozetka: ще не оплачено, не відправляти")
        if getattr(order, "rozetka_smart", None) is True:
            if carrier(order) == ROZETKA_DELIVERY:
                lines.append(
                    "ℹ️ Smart, ROZETKA Delivery: одне місце, сторона до 120 см, до 15 кг. "
                    "Відправлення створити в модулі ROZETKA Delivery. Здаєте в Meest: сторона до 70 см"
                )
            else:
                lines.append(
                    "ℹ️ Smart: одне місце, сторона до 120 см, до 30 кг. "
                    "Платник доставки в ТТН: третя особа (Rozetka). Більша посилка = доставку платимо ми"
                )
        if order.payment_type == Order.PAYMENT_PREPAY:
            lines.append(
                "⚠️ Оплата на рахунок: надішліть реквізити (кнопка «💳 Текст з реквізитами»), "
                "відправляйте тільки після того, як гроші прийдуть"
            )
        if not order.phone:
            lines.append("⚠️ Немає телефону")
        elif not is_mobile(order.phone):
            lines.append("⚠️ Номер схожий на неправильний, перевірте його")

        parcel = _parcel(items)
        if parcel:
            weight, longest = parcel
            lines.append(f"📦 Посилка: ~{weight:g} кг, найдовша сторона ~{longest} см")
            if "поштомат" in address and (
                longest > POST_BOX_MAX_CM or weight > POST_BOX_MAX_KG
            ):
                lines.append(
                    "⚠️ Поштомат: килим туди не влізе. Запропонуйте відділення"
                )
            else:
                limit = _BRANCH_LIMIT_RE.search(address)
                if limit and weight > int(limit.group(1)):
                    lines.append(
                        f"⚠️ Відділення приймає до {limit.group(1)} кг, "
                        f"а посилка ~{weight:g} кг. Запропонуйте інше відділення"
                    )
                elif limit and longest > LIMITED_BRANCH_MAX_CM:
                    lines.append(
                        f"⚠️ Рулон ~{longest} см: у відділення «до {limit.group(1)} кг» "
                        "можуть не прийняти (там до ~120 см). Краще вантажне відділення"
                    )

        for item in items:
            if item["last"]:
                lines.append(
                    f"ℹ️ Останній на складі: {item['title']} {item['size']}. "
                    "Перевірте, що він є"
                )

        others = _same_phone_orders(order)
        day_ago = (order.created or timezone.now()) - timedelta(hours=24)
        recent = [
            o.order_number or o.pk
            for o in others.filter(created__gte=day_ago).exclude(
                status=Order.STATUS_CANCELLED
            )[:3]
        ]
        if recent:
            lines.append(
                "⚠️ З цього номера ще замовлення за добу: "
                + ", ".join(f"№{n}" for n in recent)
                + ". Можливо, дубль"
            )
        cancelled = others.filter(status=Order.STATUS_CANCELLED).count()
        if cancelled:
            lines.append(f"⚠️ Раніше з цього номера скасовано замовлень: {cancelled}")
        done = others.filter(
            status__in=(Order.STATUS_SHIPPED, Order.STATUS_COMPLETED)
        ).count()
        if done:
            lines.append(f"ℹ️ Вже купував у нас: {done} раз(и)")

        if order.payment_type == Order.PAYMENT_CASH:
            total = float(order.total_price or 0)
            if total >= BIG_COD_SUM:
                lines.append(
                    f"ℹ️ Оплата при отриманні на {total:.0f} грн. "
                    "Можна попросити передоплату 200 грн"
                )
            threshold = _shop_threshold()
            if (
                order.source == Order.SOURCE_SITE
                and not order.free_shipping
                and threshold
                and 0 < threshold - total <= FREE_SHIPPING_HINT_GAP
            ):
                lines.append(
                    f"ℹ️ До безкоштовної доставки не вистачило {threshold - total:.0f} грн"
                )
    except Exception:
        logger.exception("order checks failed for order %s", getattr(order, "pk", "?"))
    return lines


# ---------------------------------------------------------------- texts ---


def _delivery_text(order) -> str:
    try:
        from order.email_utils import delivery_parts

        city, branch = delivery_parts(order.city, order.address)
    except Exception:
        city, branch = order.city or "", order.address or ""
    branch = re.sub(r"\s*\([^)]*кг[^)]*\)", "", branch or "").strip()
    parts = [p for p in (city, branch) if p]
    return ", ".join(parts) if parts else ""


def _payment_text(order) -> str:
    from order.models import Order

    total = f"{float(order.total_price or 0):.0f} грн"
    if order.payment_type == Order.PAYMENT_CASH:
        return f"{total}, оплата при отриманні"
    if order.payment_type in (Order.PAYMENT_LIQPAY, Order.PAYMENT_ROZETKA):
        return f"{total}, вже оплачено"
    if order.payment_type == Order.PAYMENT_PREPAY:
        if _is_rozetka(order):
            return f"{total}, оплата на рахунок. Реквізити надішлемо окремим повідомленням"
        return f"{total}, передоплата на картку"
    if order.payment_type == Order.PAYMENT_ROZETKA_UNPAID:
        return f"{total}, оплата онлайн на Rozetka (ще не пройшла)"
    return total


def greeting_word(now=None) -> str:
    """By Kyiv time (settings.TIME_ZONE is UTC): ранок 5-11, день 11-17,
    вечір 17-22, else a neutral «Вітаю» (a «Доброї ночі» reads like goodbye)."""
    from zoneinfo import ZoneInfo

    now = now or timezone.now()
    hour = timezone.localtime(now, ZoneInfo("Europe/Kyiv")).hour
    if 5 <= hour < 11:
        return "Доброго ранку"
    if 11 <= hour < 17:
        return "Добрий день"
    if 17 <= hour < 22:
        return "Добрий вечір"
    return "Вітаю"


def farewell(now=None) -> str:
    """«Гарного дня» / «Гарного вечора» to match greeting_word()."""
    word = greeting_word(now)
    if word == "Добрий вечір" or word == "Вітаю":
        return "Гарного вечора"
    return "Гарного дня"


def greeting(name: str = "", now=None) -> str:
    """«Добрий вечір, Анна!» / «Доброго ранку!»."""
    name = (name or "").strip()
    word = greeting_word(now)
    return f"{word}, {name}!" if name else f"{word}!"


# Buyers on Rozetka see our shop under its cabinet name, not mr.Carpet.
ROZETKA_SHOP_NAME = "Ворсинка"
ROZETKA_ORDER_URL = "https://seller.rozetka.com.ua/main/orders/all/{id}"


def _is_rozetka(order) -> bool:
    return getattr(order, "source", "") == "rozetka" and bool(getattr(order, "rozetka_order_id", None))


def _shop_intro(order) -> str:
    if _is_rozetka(order):
        return f"Це магазин килимів «{ROZETKA_SHOP_NAME}» на Rozetka."
    return "Це магазин килимів mr.Carpet."


NOVA_POSHTA = "Нова Пошта"
ROZETKA_DELIVERY = "ROZETKA Delivery"
# Rozetka seller terms (sellerhelp p732, p828), checked 09.12.2026.
ROZETKA_DELIVERY_SELLER_FEE = 35
ROZETKA_DELIVERY_BUYER_FEE = 49
ROZETKA_DELIVERY_FREE_FROM = 1000
_CARRIERS = (
    ("rozetka delivery", ROZETKA_DELIVERY),
    ("meest", "Meest"),
    ("укрпошт", "Укрпошта"),
)
_CARRIER_OF = {
    NOVA_POSHTA: "Нової Пошти",
    "Укрпошта": "Укрпошти",
}
_CARRIER_TO = {
    NOVA_POSHTA: "на Нову Пошту",
    ROZETKA_DELIVERY: "у магазин ROZETKA",
    "Meest": "на Meest",
    "Укрпошта": "на Укрпошту",
}


def carrier(order) -> str:
    """Who delivers: Rozetka imports keep the service name in the address."""
    text = f"{order.address or ''} {order.city or ''}".lower()
    for needle, name in _CARRIERS:
        if needle in text:
            return name
    return NOVA_POSHTA


def _place_text(order) -> str:
    """City and branch without the carrier name repeated in front."""
    text = _delivery_text(order)
    name = carrier(order)
    return re.sub(rf"(^|,\s*){re.escape(name)}\s*,?\s*", r"\1", text, count=1, flags=re.I).strip(" ,")


def _rozetka_delivery_buyer_fee(order) -> int:
    total = float(order.total_price or 0)
    return 0 if total >= ROZETKA_DELIVERY_FREE_FROM else ROZETKA_DELIVERY_BUYER_FEE


def delivery_payer_line(order) -> str:
    """For the shop chat: who pays the delivery and what it costs us."""
    name = carrier(order)
    if _is_rozetka(order):
        if getattr(order, "rozetka_smart", None) is True:
            from project.rozetka_orders import smart_fee

            line = (
                "🚚 Доставка: для покупця безкоштовна (Smart), платить Rozetka. "
                f"З нас {smart_fee(order.total_price)} грн, спишуть з балансу"
            )
            if name == ROZETKA_DELIVERY:
                return line + f" (і, можливо, {ROZETKA_DELIVERY_SELLER_FEE} грн за видачу)"
            return line + ". У ТТН платник: третя особа"
        if name == ROZETKA_DELIVERY:
            fee = _rozetka_delivery_buyer_fee(order)
            buyer = "безкоштовна" if fee == 0 else f"{fee} грн"
            return (
                f"🚚 Доставка: покупцю {buyer} (умови Rozetka), "
                f"з нас {ROZETKA_DELIVERY_SELLER_FEE} грн за видачу"
            )
        return (
            f"🚚 Доставку оплачує покупець за тарифом {_CARRIER_OF.get(name, name)}. "
            "Безкоштовна доставка від суми діє тільки на сайті"
        )
    if order.free_shipping:
        threshold = getattr(order, "free_shipping_threshold", None)
        since = f" (від {threshold} грн)" if threshold else ""
        return f"🎁 Безкоштовна доставка{since}: платимо ми, у ТТН платник відправник"
    return f"🚚 Доставку оплачує покупець за тарифом {_CARRIER_OF.get(name, name)}"


def _free_delivery(order) -> bool:
    return bool(order.free_shipping) or getattr(order, "rozetka_smart", None) is True


def _shipping_lines(order) -> list[str]:
    """«📦 ...» and, for site orders under the threshold, «🎁 ...»."""
    from order.models import Order

    if getattr(order, "rozetka_smart", None) is True:
        return ["📦 Доставка для вас безкоштовна (Rozetka Smart)"]
    if order.free_shipping:
        return ["📦 Доставка для вас безкоштовна"]
    if _is_rozetka(order):
        if carrier(order) == ROZETKA_DELIVERY:
            fee = _rozetka_delivery_buyer_fee(order)
            return ["📦 Доставка для вас безкоштовна" if fee == 0
                    else f"📦 Доставка в магазин ROZETKA: {fee} грн, за умовами Rozetka"]
        via = carrier(order)
        return [f"📦 Доставка за тарифом {_CARRIER_OF.get(via, via)}, оплата при отриманні"]
    lines = ["📦 Доставка за тарифом Нової Пошти, оплата на пошті"]
    threshold = _shop_threshold() if order.source == Order.SOURCE_SITE else 0
    if threshold:
        gap = threshold - float(order.total_price or 0)
        if 0 < gap <= FREE_SHIPPING_HINT_GAP:
            lines.append(
                f"🎁 У нас безкоштовна доставка від {threshold} грн, вам не вистачило лише "
                f"{gap:.0f} грн. Хочете щось додати? Напишіть, і доставка буде безкоштовною"
            )
        else:
            lines.append(f"🎁 У нас безкоштовна доставка від {threshold} грн")
    return lines


def customer_message(order, items=None) -> str:
    """Text for Viber / Telegram / SMS: one fact per line, an emoji as its marker.

    Short lines with a leading icon read faster in a messenger than a
    paragraph; emojis mark lines, they do not decorate. No em dashes.
    """
    items = order_items(order) if items is None else items
    name = (order.name or "").strip()
    lines = [
        f"{greeting(name)} 👋",
        f"{_shop_intro(order)} Ми отримали ваше замовлення №{order.order_number or order.pk} ✅",
        "",
    ]
    lines += [f"🛍 {_item_label(i)}" for i in items] or ["🛍 (див. замовлення)"]
    lines.append(f"💰 {_payment_text(order)}")
    delivery = _place_text(order)
    if delivery:
        lines.append(f"🚚 {carrier(order)}: {delivery}")
    lines += _shipping_lines(order)
    lines += [
        "",
        "Підтвердіть, будь ласка, що все вірно 🙏",
        ("Номер накладної з'явиться у вашому замовленні на Rozetka. Дякуємо!"
         if _is_rozetka(order) else "Після відправки надішлемо номер накладної. Дякуємо!"),
    ]
    return "\n".join(lines)


def payment_requisites() -> str:
    try:
        from project.free_shipping import get_shop_settings

        return (get_shop_settings().payment_requisites or "").strip()
    except Exception:
        logger.exception("cannot read payment requisites")
        return ""


def requisites_message(order, requisites: str | None = None, items=None) -> str:
    """Order summary first (as in the welcome text), then why and how to pay
    by bank transfer, then the bank details. Simple words, one fact per line."""
    requisites = payment_requisites() if requisites is None else requisites
    items = order_items(order) if items is None else items
    number = order.order_number or order.pk
    name = (order.name or "").strip()
    total = f"{float(order.total_price or 0):.0f} грн"
    lines = [
        f"{greeting(name)} 👋",
        f"{_shop_intro(order)} Ми отримали ваше замовлення №{number} ✅",
        "",
    ]
    lines += [f"🛍 {_item_label(i)}" for i in items] or ["🛍 (див. замовлення)"]
    delivery = _place_text(order)
    if delivery:
        lines.append(f"🚚 {carrier(order)}: {delivery}")
    lines += _shipping_lines(order)[:1]
    lines += [
        "",
        "Ви обрали оплату на рахунок, тобто переказом за реквізитами 🙂",
        "Це можна зробити в застосунку будь-якого банку: «Платежі» → «За реквізитами» (IBAN).",
        "",
        "💳 Реквізити для переказу:",
        requisites,
        "",
        f"💰 Сума: {total}",
        "📝 Призначення платежу: «Оплата за товар»",
        f"(можна додати №{number}, так ми швидше знайдемо ваш платіж)",
        "",
        "Коли оплатите, надішліть, будь ласка, квитанцію або просто напишіть нам 🙏",
        "Ми одразу підготуємо ваш килим і відправимо його в той же або наступний робочий день 🚚",
    ]
    return "\n".join(lines)


def out_of_stock_message(order, items=None) -> str:
    """Apology: the rug is not in the shop now, we can bring it from our
    warehouse in 2-3 days. Asks whether the buyer will wait."""
    from order.models import Order

    items = order_items(order) if items is None else items
    number = order.order_number or order.pk
    name = (order.name or "").strip()
    goods = [f"🛍 {_item_label(i)}" for i in items] or ["🛍 (див. замовлення)"]
    one = len(goods) == 1
    rug = "цього килима" if one else "цих килимів"
    lines = [
        f"{greeting(name)} 👋",
        f"{_shop_intro(order)} Дякуємо за ваше замовлення №{number} 🙏",
        "",
        *goods,
        "",
        f"На жаль, саме {rug} зараз немає в магазині 😔 Вибачте, будь ласка, що так вийшло.",
        f"Ми можемо привезти {'його' if one else 'їх'} з нашого складу за 2-3 дні "
        "і одразу відправимо вам 🚚",
        "",
        "Чи зможете трохи зачекати? ⏳",
    ]
    if order.payment_type == Order.PAYMENT_PREPAY:
        lines.append("Оплачувати поки не потрібно: напишемо вам, щойно килим буде у нас.")
    lines += [
        "Якщо чекати незручно, підберемо схожий килим, який є в наявності, "
        "або скасуємо замовлення. Як вам краще?",
    ]
    return "\n".join(lines)


def _say_size(size: str) -> str:
    match = re.match(r"(\d+)x(\d+)", size or "")
    if not match:
        return size
    a, b = (int(v) / 100 for v in match.groups())
    return f"{a:g} на {b:g} м".replace(".", ",")


def call_script(order, items=None, checks=None) -> str:
    """Plain text: what to say on the phone, step by step."""
    from order.models import Order

    items = order_items(order) if items is None else items
    checks = order_checks(order, items) if checks is None else checks
    name = (order.name or "").strip()
    goods = "; ".join(
        f"{i['title']}, розмір {_say_size(i['size'])}"
        + (f", {i['quantity']} шт." if i["quantity"] > 1 else "")
        for i in items
    ) or "товар із замовлення"
    total = f"{float(order.total_price or 0):.0f} грн"
    lines = [
        f"📞 {name or 'Покупець'}, {order.phone or 'телефон не вказано'}",
        "",
        f"1. «{greeting(name)} {_shop_intro(order)} "
        "Ви оформили у нас замовлення. Зручно говорити хвилинку?»",
        f"2. «Ви замовили: {goods}. Все вірно?»",
    ]
    if order.payment_type == Order.PAYMENT_CASH:
        pay = f"3. «Сума {total}, оплата при отриманні на пошті."
    elif order.payment_type == Order.PAYMENT_ROZETKA_UNPAID:
        pay = f"3. «Сума {total}. Бачимо, що оплата на Розетці ще не пройшла. Підкажіть, будь ласка, коли зможете оплатити?"
    elif order.payment_type == Order.PAYMENT_PREPAY:
        pay = (f"3. «Сума {total}, оплата на рахунок. Зараз надішлю реквізити повідомленням, "
               "а після оплати одразу підготуємо і відправимо килим.")
    else:
        pay = f"3. «Сума {total}, оплату вже отримали, дякуємо."
    via = carrier(order)
    if _free_delivery(order):
        pay += " Доставка для вас безкоштовна.»"
    elif _is_rozetka(order) and via == ROZETKA_DELIVERY:
        fee = _rozetka_delivery_buyer_fee(order)
        pay += (" Доставка для вас безкоштовна.»" if fee == 0
                else f" Доставка в магазин ROZETKA коштує {fee} грн, за умовами Rozetka.»")
    else:
        pay += f" Доставку {via} рахує окремо, за своїм тарифом.»"
    lines.append(pay)
    delivery = _place_text(order)
    lines.append(
        f"4. «Відправляємо {_CARRIER_TO.get(via, via)}: {delivery}. Правильно?»"
        if delivery
        else "4. «На яке відділення Нової Пошти відправити?» (адреси немає)"
    )
    lines.append(
        "5. «Відправимо найближчим часом, номер накладної з'явиться у вашому замовленні на Rozetka.»"
        if _is_rozetka(order)
        else "5. «Відправимо найближчим часом, номер накладної надішлемо у Viber або SMS.»"
    )
    to_ask = [c for c in checks if c.startswith("⚠️") or "безкоштовної" in c]
    if to_ask:
        lines.append("")
        lines.append("Уточнити під час дзвінка:")
        lines.extend(to_ask)
        if any("безкоштовної" in c for c in to_ask):
            lines.append(
                "Можна сказати: «Якщо додасте ще щось на цю суму, доставка буде безкоштовна.»"
            )
    lines += [
        "",
        f"6. «Дякуємо за замовлення! {farewell()}.»",
        "",
        "Не відповідає: надішліть текст кнопкою «✉️ Текст для месенджера».",
        "Передумав: змініть статус на «Скасовано» в адмінці.",
    ]
    return "\n".join(lines)


# ------------------------------------------------------------- telegram ---


CB_ROZETKA_TAKE = "ordrz"


def rozetka_take_button(order) -> dict | None:
    """«✅ Взяти в роботу» for a Rozetka order still waiting; after that a
    marker that shows it is taken (pressing it again only says so)."""
    from order.models import Order
    from project.rozetka_status import already_done, confirm_push

    if getattr(order, "source", "") != Order.SOURCE_ROZETKA or not order.rozetka_order_id:
        return None
    callback = f"{CB_ROZETKA_TAKE}:{order.pk}"
    if already_done(order.message, confirm_push()):
        return {"text": "🟢 В роботі на Rozetka", "callback_data": callback}
    if order.status != Order.STATUS_NEW:
        return None
    return {"text": "✅ Взяти в роботу (Rozetka)", "callback_data": callback}


def order_keyboard(order, *, taken_by: str = "", shipped_by: str = "") -> dict:
    rows = [
        [
            {"text": "✉️ Текст для месенджера", "callback_data": f"{CB_MESSAGE}:{order.pk}"},
            {"text": "📞 Сценарій дзвінка", "callback_data": f"{CB_CALL}:{order.pk}"},
        ],
    ]
    try:
        from order.bot_shipping import main_button

        ship = main_button(order, shipped_by)
    except Exception:
        logger.exception("shipping button failed for order %s", order.pk)
        ship = None
    if ship is not None:
        rows.append([ship])
    try:
        take = rozetka_take_button(order)
    except Exception:
        logger.exception("rozetka take button failed for order %s", order.pk)
        take = None
    if take is not None:
        if taken_by and take["text"].startswith("🟢"):
            take = {**take, "text": f"🟢 В роботі: {taken_by}"[:60]}
        rows.append([take])
    rows.append([{"text": "🔄 Статус", "callback_data": f"ordst:{order.pk}"}])
    try:
        from order.bot_ttn import ttn_button

        ttn = ttn_button(order)
    except Exception:
        logger.exception("ttn button failed for order %s", order.pk)
        ttn = None
    if ttn is not None:
        rows.append([ttn])
    extra = []
    if order.payment_type == "prepay":
        extra.append({"text": "💳 Текст з реквізитами", "callback_data": f"{CB_REQUISITES}:{order.pk}"})
    extra.append({"text": "⏳ Немає в наявності", "callback_data": f"{CB_WAIT}:{order.pk}"})
    rows.append(extra)
    return {"inline_keyboard": rows}


def _who(callback: dict) -> str:
    user = callback.get("from") or {}
    return str(user.get("first_name") or user.get("username") or "").strip()[:30]


def handle_rozetka_take(callback: dict, order, chat_id: str) -> None:
    """Push «Опрацьовується менеджером» to Rozetka and mark the card."""
    from project.rozetka_status import confirm_push, push_status
    from project.telegram_api import answer_callback_query, api_call

    cq_id = callback.get("id")
    message = callback.get("message") or {}
    ok, result = push_status(order.pk, confirm_push())
    order.refresh_from_db()
    if not ok:
        answer_callback_query(cq_id, f"Rozetka не прийняла: {result}"[:190], show_alert=True)
        return
    answer_callback_query(cq_id, "На Rozetka: «Опрацьовується менеджером»")
    if message.get("message_id"):
        api_call("editMessageReplyMarkup", {
            "chat_id": chat_id,
            "message_id": message["message_id"],
            "reply_markup": order_keyboard(order, taken_by=_who(callback)),
        })


def viber_link_token(order) -> str:
    return signing.dumps(order.pk, salt=SIGN_SALT)


def order_from_viber_token(token: str):
    from order.models import Order

    try:
        pk = signing.loads(token, salt=SIGN_SALT, max_age=LINK_MAX_AGE)
    except signing.BadSignature:
        return None
    return Order.objects.filter(pk=pk).first()


def rozetka_chat_button(order) -> dict | None:
    """Order page in the seller cabinet: «Написати» there opens the buyer chat."""
    if not _is_rozetka(order):
        return None
    return {
        "text": "💬 Чат у Rozetka",
        "url": ROZETKA_ORDER_URL.format(id=int(order.rozetka_order_id)),
    }


def messenger_buttons(order) -> dict | None:
    rows = []
    digits = normalize_phone(order.phone)
    if digits:
        base = getattr(django_settings, "SITE_URL", "https://mrcarpet24.com").rstrip("/")
        viber = f"{base}/api/order-viber/{viber_link_token(order)}/"
        rows.append([
            {"text": "Viber", "url": viber},
            {"text": "Telegram", "url": f"https://t.me/+{digits}"},
            {"text": "WhatsApp", "url": f"https://wa.me/{digits}"},
        ])
    chat = rozetka_chat_button(order)
    if chat:
        rows.append([chat])
    return {"inline_keyboard": rows} if rows else None


def handle_order_callback(callback: dict) -> bool:
    """True when the callback is one of our order buttons (handled)."""
    data = callback.get("data") or ""
    action, _, raw_pk = data.partition(":")
    from order.bot_shipping import CB_SEND, handle_shipping_callback, is_shipping_chat
    from order.bot_ttn import ACTIONS as TTN_ACTIONS

    if handle_shipping_callback(callback):
        return True
    if action not in (CB_MESSAGE, CB_CALL, CB_ROZETKA_TAKE, CB_REQUISITES, CB_WAIT, CB_SEND, *TTN_ACTIONS):
        from order.bot_status import handle_status_callback

        return handle_status_callback(callback)

    from order.models import Order
    from project.models import TelegramSettings
    from project.telegram_api import answer_callback_query, send_message

    cq_id = callback.get("id")
    message = callback.get("message") or {}
    chat_id = str((message.get("chat") or {}).get("id") or "")
    try:
        settings = TelegramSettings.load()
        main = bool(chat_id) and chat_id == str(settings.chat_id or "").strip()
        # ROZETKA Delivery TTN / label buttons also live on the shipping card.
        if not main and not (action in TTN_ACTIONS and is_shipping_chat(chat_id)):
            answer_callback_query(cq_id, "Чужий чат", show_alert=True)
            return True
        order = Order.objects.filter(pk=int(raw_pk or 0)).first()
        if order is None:
            answer_callback_query(cq_id, "Замовлення не знайдено", show_alert=True)
            return True
        if action == CB_ROZETKA_TAKE:
            handle_rozetka_take(callback, order, chat_id)
            return True
        if action == CB_SEND:
            from order.bot_shipping import handle_send

            handle_send(callback, order, chat_id)
            return True
        if action in TTN_ACTIONS:
            from order.bot_ttn import handle as handle_ttn

            handle_ttn(callback, order, chat_id, action)
            return True
        items = order_items(order)
        if action == CB_MESSAGE:
            text = (
                "Скопіюйте і надішліть покупцю (натисніть на текст):\n"
                f"<pre>{_esc(customer_message(order, items))}</pre>"
            )
            markup = messenger_buttons(order)
        elif action == CB_WAIT:
            text = (
                "Скопіюйте і надішліть покупцю (натисніть на текст):"+"\n"
                f"<pre>{_esc(out_of_stock_message(order, items))}</pre>"
            )
            markup = messenger_buttons(order)
        elif action == CB_REQUISITES:
            requisites = payment_requisites()
            if requisites:
                text = (
                    "Скопіюйте і надішліть покупцю (натисніть на текст):\n"
                    f"<pre>{_esc(requisites_message(order, requisites))}</pre>"
                )
                markup = messenger_buttons(order)
            else:
                text = (
                    "Реквізити ще не заповнені. Адмінка → «Налаштування магазину» → "
                    "«Реквізити для оплати на рахунок». На Rozetka можна натиснути "
                    "«Надіслати реквізити» в самому замовленні."
                )
                markup = None
        else:
            text = _esc(call_script(order, items))
            markup = None
        send_message(
            text,
            chat_id=chat_id,
            message_thread_id=message.get("message_thread_id"),
            reply_to_message_id=message.get("message_id"),
            reply_markup=markup,
            parse_mode="HTML",
        )
        answer_callback_query(cq_id)
    except Exception:
        logger.exception("order callback failed: %s", data)
        try:
            answer_callback_query(cq_id, "Помилка, спробуйте ще раз", show_alert=True)
        except Exception:
            pass
    return True
