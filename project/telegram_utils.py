"""
Відправка сповіщень у Telegram (Bot API sendMessage).
Той самий підхід, що SMTP: fail-silently, async thread, API не блокується.

Фаза 2 (керування через бота: статус / email / viber) — див. telegram_bot.py.
"""
import html
import logging
import threading

import requests
from django.conf import settings as django_settings
from django.db import close_old_connections, transaction

from .models import TelegramSettings

logger = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org"
TELEGRAM_TIMEOUT_SECONDS = 12


def _get_settings():
    try:
        return TelegramSettings.load()
    except Exception as exc:
        logger.exception("TelegramSettings load failed: %s", exc)
        return None


def product_absolute_url(product) -> str:
    base = getattr(django_settings, "SITE_URL", "https://mrcarpet24.com").rstrip("/")
    try:
        path = product.get_absolute_url()
    except Exception:
        slug = getattr(product, "slug", "") or ""
        path = f"/catalog/product/{slug}/" if slug else ""
    if not path:
        return base
    return f"{base}{path}"


def _delivery_line(order) -> str:
    try:
        from order.email_utils import format_delivery_line

        return format_delivery_line(order.city, order.address)
    except Exception:
        city = (getattr(order, "city", None) or "").strip()
        address = (getattr(order, "address", None) or "").strip()
        if city and address and city.casefold() != address.casefold():
            return f"{city}, {address}"
        return city or address or "—"


def order_admin_absolute_url(order) -> str:
    """Absolute Django admin change URL for an order (uses DB pk)."""
    base = getattr(django_settings, "SITE_URL", "https://mrcarpet24.com").rstrip("/")
    pk = getattr(order, "pk", None)
    if not pk:
        return f"{base}/admin/order/order/"
    try:
        from django.urls import reverse

        path = reverse("admin:order_order_change", args=[pk])
    except Exception:
        path = f"/admin/order/order/{pk}/change/"
    return f"{base}{path}"


def send_telegram_message(text, fail_silently=True, parse_mode=None, reply_markup=None):
    """
    Синхронна відправка тексту в налаштований chat_id.
    Повертає True при успіху, False якщо вимкнено / помилка.
    """
    settings = _get_settings()
    if not settings or not settings.is_configured:
        return False

    token = settings.bot_token.strip()
    chat_id = settings.chat_id.strip()
    url = f"{TELEGRAM_API}/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": True,
    }
    if parse_mode:
        payload["parse_mode"] = parse_mode
    if reply_markup:
        payload["reply_markup"] = reply_markup
    thread_id = (settings.message_thread_id or "").strip()
    if thread_id:
        try:
            payload["message_thread_id"] = int(thread_id)
        except ValueError:
            payload["message_thread_id"] = thread_id

    try:
        response = requests.post(url, json=payload, timeout=TELEGRAM_TIMEOUT_SECONDS)
        data = response.json() if response.content else {}
        if response.ok and data.get("ok"):
            return True
        # HTML parse error → retry plain
        if parse_mode and not data.get("ok"):
            payload.pop("parse_mode", None)
            response = requests.post(url, json=payload, timeout=TELEGRAM_TIMEOUT_SECONDS)
            data = response.json() if response.content else {}
            if response.ok and data.get("ok"):
                return True
        logger.warning(
            "Telegram send failed: status=%s body=%s",
            response.status_code,
            data,
        )
        print(f"[telegram] FAILED: {response.status_code} {data}")
        if not fail_silently:
            response.raise_for_status()
        return False
    except Exception as exc:
        logger.exception("Telegram send failed: %s", exc)
        print(f"[telegram] FAILED: {exc}")
        if not fail_silently:
            raise
        return False


# --- product photos above an order card ----------------------------------

PHOTO_MAX_SIDE = 1280
PHOTO_MAX_ITEMS = 10  # Telegram album limit
TELEGRAM_UPLOAD_TIMEOUT_SECONDS = 30


def order_photos(order) -> list[tuple[str, str]]:
    """[(storage name, caption)] of the ordered products, one per product.

    Product.image first, else the first gallery photo; the placeholder
    (products/default.png) and missing files are skipped.
    """
    try:
        rows = order.cart.cart_products.select_related(
            "product_attr__product", "product_attr__size"
        ).order_by("pk")
    except Exception:
        return []
    result = []
    seen = set()
    for cp in rows:
        attr = cp.product_attr
        product = getattr(attr, "product", None)
        if product is None or product.pk in seen:
            continue
        seen.add(product.pk)
        name = ""
        image = getattr(product, "image", None)
        if image and image.name and not image.name.endswith("default.png"):
            name = image.name
        else:
            extra = product.images.order_by("pk").first() if hasattr(product, "images") else None
            if extra is not None and extra.image:
                name = extra.image.name
        if not name:
            continue
        size = getattr(getattr(attr, "size", None), "title", "") or ""
        caption = f"{product.title}" + (f", {size}" if size else "") + f" × {cp.quantity or 1}"
        result.append((name, caption[:1024]))
        if len(result) >= PHOTO_MAX_ITEMS:
            break
    return result


def _media_bytes(name: str) -> bytes:
    """Bytes of a media file from the public site (raises on any failure)."""
    from urllib.parse import quote

    base = getattr(django_settings, "SITE_URL", "https://mrcarpet24.com").rstrip("/")
    media = (getattr(django_settings, "MEDIA_URL", "/media/") or "/media/").strip("/")
    url = f"{base}/{media}/{quote(name.lstrip('/'))}"
    response = requests.get(url, timeout=TELEGRAM_UPLOAD_TIMEOUT_SECONDS)
    response.raise_for_status()
    return response.content


def _photo_jpeg(name: str) -> bytes | None:
    """Storage file -> JPEG bytes Telegram accepts as a photo (webp, big png...)."""
    from io import BytesIO

    from django.core.files.storage import default_storage
    from PIL import Image

    try:
        try:
            with default_storage.open(name, "rb") as fh:
                image = Image.open(fh)
                image.load()
        except (FileNotFoundError, OSError):
            # A process without the media volume (an older rozetka-poller
            # container): take the same file from the public /media URL.
            image = Image.open(BytesIO(_media_bytes(name)))
            image.load()
        if image.mode not in ("RGB", "L"):
            background = Image.new("RGB", image.size, (255, 255, 255))
            rgba = image.convert("RGBA")
            background.paste(rgba, mask=rgba.split()[-1])
            image = background
        elif image.mode != "RGB":
            image = image.convert("RGB")
        image.thumbnail((PHOTO_MAX_SIDE, PHOTO_MAX_SIDE))
        out = BytesIO()
        image.save(out, "JPEG", quality=85)
        return out.getvalue()
    except Exception:
        logger.info("telegram: cannot read photo %s", name, exc_info=True)
        return None


def send_order_photos(photos: list[tuple[str, str]]) -> bool:
    """Send product photos (an album when 2+) to the orders chat. Never raises."""
    import json

    settings = _get_settings()
    if not settings or not settings.is_configured or not photos:
        return False
    files = {}
    media = []
    for index, (name, caption) in enumerate(photos[:PHOTO_MAX_ITEMS]):
        blob = _photo_jpeg(name)
        if not blob:
            continue
        key = f"photo{index}"
        files[key] = (f"{key}.jpg", blob, "image/jpeg")
        media.append({"type": "photo", "media": f"attach://{key}", "caption": caption})
    if not media:
        return False
    token = settings.bot_token.strip()
    data = {"chat_id": settings.chat_id.strip()}
    thread_id = (settings.message_thread_id or "").strip()
    if thread_id:
        data["message_thread_id"] = thread_id
    try:
        if len(media) == 1:
            key = media[0]["media"].split("//", 1)[1]
            data["caption"] = media[0]["caption"]
            url = f"{TELEGRAM_API}/bot{token}/sendPhoto"
            response = requests.post(url, data=data, files={"photo": files[key]},
                                     timeout=TELEGRAM_UPLOAD_TIMEOUT_SECONDS)
        else:
            data["media"] = json.dumps(media, ensure_ascii=False)
            url = f"{TELEGRAM_API}/bot{token}/sendMediaGroup"
            response = requests.post(url, data=data, files=files,
                                     timeout=TELEGRAM_UPLOAD_TIMEOUT_SECONDS)
        payload = response.json() if response.content else {}
        if response.ok and payload.get("ok"):
            return True
        logger.warning("Telegram photos failed: %s %s", response.status_code, payload)
    except Exception:
        logger.exception("Telegram photos failed")
    return False


def send_telegram_message_async(text, parse_mode=None, reply_markup=None, photos=None, before=None):
    """Фонова відправка — HTTP-відповідь клієнту не чекає Telegram.

    photos: [(storage name, caption)] sent first, so the card with its
    buttons stays the last message under them.
    before: runs first in the same thread (the shipping chat card), and
    reply_markup may be a callable built after it, so the buttons show
    what `before` did.
    """

    def _run():
        close_old_connections()
        try:
            if before is not None:
                try:
                    before()
                except Exception:
                    logger.exception("telegram: step before the message failed")
            markup = reply_markup() if callable(reply_markup) else reply_markup
            if photos:
                send_order_photos(photos)
            ok = send_telegram_message(
                text, fail_silently=True, parse_mode=parse_mode, reply_markup=markup
            )
            if ok:
                print("[telegram] sent OK")
        finally:
            close_old_connections()

    threading.Thread(target=_run, daemon=True, name="telegram-notify").start()


def _should_notify(kind: str) -> bool:
    settings = _get_settings()
    if not settings or not settings.is_configured:
        return False
    flags = {
        "order": settings.notify_orders,
        "contact": settings.notify_contacts,
        "stock": settings.notify_stock,
    }
    return bool(flags.get(kind, True))


def _price(value):
    if value is None:
        return "—"
    try:
        return f"{float(value):.0f} грн"
    except (TypeError, ValueError):
        return str(value)


def _esc(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=False)


def _order_items_lines(order, *, html_links=False):
    try:
        cart = order.cart
    except Exception:
        return []
    lines = []
    try:
        products = cart.cart_products.select_related(
            "product_attr__product", "product_attr__size"
        ).all()
    except Exception:
        return []
    for cp in products:
        product = getattr(cp.product_attr, "product", None)
        title = getattr(product, "title", None) or "—"
        size = ""
        try:
            if cp.product_attr and cp.product_attr.size:
                size = f" ({cp.product_attr.size})"
        except Exception:
            pass
        length = f", {cp.length} м" if cp.length else ""
        label = f"{title}{size}{length} × {cp.quantity}"
        if html_links and product is not None:
            href = html.escape(product_absolute_url(product), quote=True)
            lines.append(f"• <a href=\"{href}\">{_esc(label)}</a>")
        else:
            lines.append(f"• {label}")
    return lines


def format_order_message(order, event="new"):
    """
    event: new | awaiting_payment | paid
    Returns HTML (Telegram parse_mode=HTML) with clickable product links.
    """
    headers = {
        "new": "🛒 Нове замовлення",
        "awaiting_payment": "💳 Замовлення очікує оплати",
        "paid": "✅ Замовлення оплачено",
    }
    header = headers.get(event, "🛒 Замовлення")
    if getattr(order, "source", "site") == "rozetka":
        header = f"ROZETKA {header}"
    number = order.order_number or order.pk or "?"
    customer = f"{order.name} {order.surname}".strip() or "—"
    admin_url = order_admin_absolute_url(order)
    lines = [
        f"{_esc(header)} №{_esc(number)}",
        f'<a href="{_esc(admin_url)}">Відкрити в адмінці</a>',
        f"Статус: {_esc(order.get_status_display())}",
        f"Клієнт: {_esc(customer)}",
        f"Телефон: {_esc(order.phone or '—')}",
        f"Email: {_esc(order.email or '—')}",
    ]
    try:
        from order.email_utils import delivery_parts

        city_part, warehouse = delivery_parts(order.city, order.address)
    except Exception:
        city_part = (getattr(order, "city", None) or "").strip()
        warehouse = (getattr(order, "address", None) or "").strip()
        if warehouse and city_part and warehouse.casefold() == city_part.casefold():
            warehouse = ""
    try:
        from order.customer_contact import NOVA_POSHTA, carrier, delivery_payer_line

        via = carrier(order)
        payer_line = delivery_payer_line(order)
    except Exception:
        logger.exception("delivery payer line failed")
        via, NOVA_POSHTA, payer_line = "НП", "НП", ""
    branch_label = "Відділення НП" if via == NOVA_POSHTA else f"Відділення ({via})"
    lines.append(f"Місто: {_esc(city_part or '—')}")
    lines.append(
        f"{_esc(branch_label)}: {_esc(warehouse)}"
        if warehouse
        else f"{_esc(branch_label)}: ⚠️ не вказано"
    )
    if payer_line:
        lines.append(_esc(payer_line))
    promo_label = getattr(order, "promocode_label", "") or ""
    if promo_label:
        lines.append(f"Промокод: {_esc(promo_label)}")
    lines.extend(
        [
            f"Оплата: {_esc(order.get_payment_type_display())}",
            f"Сума: {_esc(_price(order.total_price))}",
        ]
    )
    if order.message:
        lines.append(f"Коментар: {_esc(order.message)}")
    items = _order_items_lines(order, html_links=True)
    if items:
        lines.append("Товари:")
        lines.extend(items)
    try:
        from order.customer_contact import order_checks

        checks = order_checks(order)
    except Exception:
        logger.exception("order checks failed")
        checks = []
    if checks:
        lines.append("")
        lines.append("Перевірки:")
        lines.extend(_esc(line) for line in checks)
    return "\n".join(lines)


def format_contact_message(contact):
    lines = [
        "📩 Нова контактна форма",
        f"Ім'я: {contact.name}",
        f"Email: {contact.email}",
        f"Коментар: {contact.text}",
    ]
    # Where the message came from (empty for chat requests and old rows).
    page = getattr(contact, "page_url", "") or ""
    if page:
        lines.append(f"Сторінка: {page}")
    utm = [
        v
        for v in (
            getattr(contact, "utm_source", ""),
            getattr(contact, "utm_medium", ""),
            getattr(contact, "utm_campaign", ""),
        )
        if v
    ]
    if utm:
        lines.append("Реклама: " + " / ".join(utm))
    elif getattr(contact, "ad_click_id", ""):
        lines.append("Реклама: клік Google Ads")
    return "\n".join(lines)


def format_stock_message(inquiry):
    return "\n".join(
        [
            "📦 Запит наявності",
            f"Ім'я: {inquiry.name}",
            f"Телефон: {inquiry.phone}",
            f"Email: {inquiry.email}",
            f"Товар: {inquiry.product_title or '—'}",
            f"Розмір: {inquiry.size_label or '—'}",
        ]
    )


def notify_contact(contact):
    if not _should_notify("contact"):
        return
    send_telegram_message_async(format_contact_message(contact))


def notify_stock(inquiry):
    if not _should_notify("stock"):
        return
    send_telegram_message_async(format_stock_message(inquiry))


def _remember_agent_notify(plain_text: str) -> None:
    """Feed outbound order notifies into AI chat memory (same thread)."""
    try:
        settings = _get_settings()
        if not settings or not settings.ai_ready:
            return
        from project.telegram_agent.memory import append_message

        append_message(
            settings.chat_id,
            settings.message_thread_id,
            "assistant",
            (plain_text or "")[:2000],
        )
    except Exception:
        logger.exception("remember agent notify failed")


def notify_order(order, event="new"):
    if not _should_notify("order"):
        return
    html_text = format_order_message(order, event=event)
    try:
        from order.customer_contact import order_keyboard

        keyboard = order_keyboard(order) if order.pk else None
    except Exception:
        keyboard = None
    extra = {}
    if event == "new":
        try:
            photos = order_photos(order) if order.pk else []
        except Exception:
            logger.exception("order photos failed")
            photos = []
        if photos:
            extra["photos"] = photos
    if event in ("new", "paid") and order.pk:
        # The shipping chat gets its card at the same moment (order/bot_shipping.py);
        # the shop card's buttons are built after it, so they show «На відправці».
        try:
            from order.bot_shipping import auto_send, shipping_chat

            if shipping_chat():
                pk = order.pk
                extra["before"] = lambda: auto_send(pk)
                keyboard = lambda: _fresh_keyboard(pk)  # noqa: E731
        except Exception:
            logger.exception("shipping chat hook failed")
    send_telegram_message_async(html_text, parse_mode="HTML", reply_markup=keyboard, **extra)
    # Plain fact for LLM context (order № survives for later «покажи деталі»)
    _remember_agent_notify(
        f"Нотифікація: замовлення №{order.order_number} "
        f"статус={order.get_status_display()} ({order.status}) "
        f"клієнт={order.name} {order.surname} "
        f"тел={order.phone or '—'} email={order.email or '—'} "
        f"сума={order.total_price} event={event}"
    )


def _fresh_keyboard(order_pk):
    from order.customer_contact import order_keyboard
    from order.models import Order

    order = Order.objects.filter(pk=order_pk).first()
    return order_keyboard(order) if order else None


def enqueue_order_telegram(order_id, event="new"):
    """Після commit БД — TG у фон (як order email)."""

    def _after_commit():
        close_old_connections()
        try:
            from order.models import Order

            order = (
                Order.objects.filter(pk=order_id)
                .select_related("promocode")
                .first()
            )
            if not order:
                print(f"[telegram] skip: order #{order_id} not found")
                return
            notify_order(order, event=event)
            print(f"[telegram] queued order #{order.order_number} ({event})")
        except Exception as exc:
            logger.exception("enqueue order telegram failed: %s", exc)
            print(f"[telegram] enqueue FAILED: {exc}")
        finally:
            close_old_connections()

    transaction.on_commit(_after_commit)
