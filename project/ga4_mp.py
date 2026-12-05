"""GA4 Measurement Protocol — server-side purchase (cash + LiqPay paid)."""

from __future__ import annotations

import hashlib
import logging
import threading
from typing import Any
from urllib.parse import urlencode

import requests
from django.conf import settings
from django.db import close_old_connections, transaction

logger = logging.getLogger(__name__)

MP_COLLECT = "https://www.google-analytics.com/mp/collect"
MP_DEBUG = "https://www.google-analytics.com/debug/mp/collect"
MP_TIMEOUT = 8


def _measurement_id() -> str:
    return (getattr(settings, "GA4_MEASUREMENT_ID", "") or "").strip()


def _api_secret() -> str:
    return (getattr(settings, "GA4_API_SECRET", "") or "").strip()


def mp_configured() -> bool:
    return bool(_measurement_id() and _api_secret())


def client_id_from_ga_cookie(cookie_value: str | None) -> str | None:
    """Parse _ga=GA1.1.XXXXXXXXXX.YYYYYYYYYY → XXXXXXXXXX.YYYYYYYYYY."""
    if not cookie_value:
        return None
    parts = str(cookie_value).strip().split(".")
    if len(parts) >= 4 and parts[-2].isdigit() and parts[-1].isdigit():
        return f"{parts[-2]}.{parts[-1]}"
    return None


def session_cookie_name() -> str:
    """GA4 keeps the session in `_ga_<measurement id without "G-">`."""
    mid = _measurement_id()
    if mid.upper().startswith("G-"):
        mid = mid[2:]
    return f"_ga_{mid}" if mid else ""


def session_id_from_ga4_cookie(cookie_value: str | None) -> str | None:
    """Pull the session id out of the `_ga_<ID>` cookie.

    Two formats are in the wild:
      GS1.1.1732456789.3.1.1732457000.0.0.0   → 1732456789
      GS2.1.s1732456789$o3$g1$t1732457000$j60$l0$h0 → 1732456789
    """
    if not cookie_value:
        return None
    parts = str(cookie_value).strip().split(".")
    if len(parts) < 3:
        return None
    head = parts[0].upper()
    if head == "GS1":
        sid = parts[2]
    elif head.startswith("GS"):
        first = parts[2].split("$", 1)[0]
        sid = first[1:] if first[:1].lower() == "s" else ""
    else:
        return None
    return sid if sid.isdigit() else None


def session_id_from_request(request) -> str | None:
    name = session_cookie_name()
    if request is None or not name:
        return None
    try:
        return session_id_from_ga4_cookie(request.COOKIES.get(name))
    except Exception:
        return None


def client_id_for_order(order, request=None) -> str:
    if request is not None:
        cid = client_id_from_ga_cookie(request.COOKIES.get("_ga"))
        if cid:
            return cid
    seed = f"mrcarpet-order:{getattr(order, 'order_number', None) or order.pk}"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
    return f"{int(digest[:8], 16)}.{int(digest[8:16], 16)}"


def _mp_payload_from_purchase(
    purchase: dict,
    client_id: str,
    session_id: str | None = None,
    event_name: str = "purchase",
) -> dict:
    params: dict[str, Any] = {
        "currency": purchase.get("currency") or "UAH",
        "transaction_id": str(purchase.get("transaction_id") or ""),
        "value": float(purchase.get("value") or 0),
        "engagement_time_msec": 1,
    }
    # Only the buyer's real GA4 session ties the sale to the source that
    # brought them. This used to be a slice of the order number: GA4 saw a
    # session it had never met and filed every sale under "Unassigned",
    # which leaves ad platforms nothing to optimise against.
    if session_id:
        params["session_id"] = str(session_id)
    if purchase.get("shipping") is not None:
        params["shipping"] = float(purchase["shipping"] or 0)
    if purchase.get("payment_type"):
        params["payment_type"] = purchase["payment_type"]
    items = []
    for it in purchase.get("items") or []:
        items.append(
            {
                "item_id": str(it.get("item_id") or ""),
                "item_name": it.get("item_name") or "",
                "item_brand": it.get("item_brand") or "mr.Carpet",
                "item_category": it.get("item_category") or "",
                "item_variant": it.get("item_variant") or "",
                "price": float(it.get("price") or 0),
                "quantity": int(it.get("quantity") or 1),
                "index": int(it.get("index") or 0),
            }
        )
    if items:
        params["items"] = items
    return {
        "client_id": client_id,
        "events": [{"name": event_name, "params": params}],
    }


def send_mp_purchase(
    purchase: dict,
    *,
    client_id: str,
    session_id: str | None = None,
    debug: bool = False,
    event_name: str = "purchase",
) -> bool:
    """POST purchase to MP. Returns True on HTTP 2xx (debug also checks validation).

    `event_name` lets the same ecommerce payload go out as `order_placed`
    (cash on delivery at checkout, not a sale yet).
    """
    if not mp_configured():
        logger.info("[ga4-mp] skip: GA4_MEASUREMENT_ID / GA4_API_SECRET not set")
        return False
    tid = str(purchase.get("transaction_id") or "")
    if not tid:
        logger.warning("[ga4-mp] skip: empty transaction_id")
        return False

    qs = urlencode(
        {"measurement_id": _measurement_id(), "api_secret": _api_secret()}
    )
    url = f"{MP_DEBUG if debug else MP_COLLECT}?{qs}"
    body = _mp_payload_from_purchase(purchase, client_id, session_id, event_name)
    try:
        resp = requests.post(url, json=body, timeout=MP_TIMEOUT)
        if debug:
            data = resp.json() if resp.content else {}
            msgs = data.get("validationMessages") or []
            if msgs:
                logger.warning("[ga4-mp] validation: %s", msgs)
                print(f"[ga4-mp] validation FAILED: {msgs}")
                return False
            print(f"[ga4-mp] validation OK tx={tid}")
            return True
        if 200 <= resp.status_code < 300:
            print(f"[ga4-mp] {event_name} sent tx={tid} status={resp.status_code}")
            return True
        logger.warning(
            "[ga4-mp] HTTP %s body=%s", resp.status_code, (resp.text or "")[:300]
        )
        print(f"[ga4-mp] FAILED HTTP {resp.status_code}")
        return False
    except Exception as exc:
        logger.exception("[ga4-mp] send failed: %s", exc)
        print(f"[ga4-mp] FAILED: {exc}")
        return False


def send_order_purchase_mp(
    order,
    request=None,
    *,
    session_id: str | None = None,
    force: bool = False,
) -> bool:
    """Build payload from order.cart and send once (dedupe via ga4_mp_sent).

    Кожна відмова логується: без цього неможливо зрозуміти, чому покупка
    не доїхала до GA4 (а мовчазний `return False` виглядає як «все ок»).
    """
    oid = getattr(order, "pk", None)
    if getattr(order, "source", "site") != "site":
        # Marketplace order (Rozetka): never a site conversion, even with force.
        return False
    if getattr(order, "is_test", False):
        logger.info("[ga4-mp] skip order=%s: тестове замовлення", oid)
        return False
    if not mp_configured():
        logger.warning("[ga4-mp] skip order=%s: GA4_MEASUREMENT_ID/API_SECRET не задані", oid)
        return False
    if getattr(order, "ga4_mp_sent", False) and not force:
        logger.info("[ga4-mp] skip order=%s: вже відправлено раніше", oid)
        return False

    from project.ga4_ecommerce import order_purchase_is_due, purchase_payload

    if not order_purchase_is_due(order) and not force:
        logger.warning(
            "[ga4-mp] skip order=%s: статус '%s' (оплата %s) ще не продаж "
            "(картка: paid/shipped/completed; готівка: paid/completed, "
            "див. ADS_COD_PURCHASE_STAGE)",
            oid,
            getattr(order, "status", None),
            getattr(order, "payment_type", None),
        )
        return False

    cart = getattr(order, "cart", None)
    if cart is None:
        logger.warning("[ga4-mp] skip order=%s: до замовлення не привʼязаний кошик", oid)
        return False

    try:
        purchase = purchase_payload(order, cart)
    except Exception as exc:
        logger.exception("[ga4-mp] payload failed: %s", exc)
        return False

    client_id = client_id_for_order(order, request=request)
    sid = (
        session_id
        or session_id_from_request(request)
        or (getattr(order, "ga4_session_id", "") or None)
    )
    ok = send_mp_purchase(
        purchase, client_id=client_id, session_id=sid, debug=False
    )
    if ok and hasattr(order, "ga4_mp_sent"):
        try:
            type(order).objects.filter(pk=order.pk, ga4_mp_sent=False).update(
                ga4_mp_sent=True
            )
        except Exception:
            logger.exception("[ga4-mp] failed to mark ga4_mp_sent")
    return ok


def send_order_placed_mp(order, request=None, *, session_id: str | None = None) -> bool:
    """Cash on delivery at checkout: `order_placed`, not `purchase`.

    The parcel may never be picked up, so this is not revenue yet. Same
    ecommerce payload as purchase, so GA4 reports still see every order; the
    real `purchase` follows when the order becomes paid / completed
    (order/signals.py). Keep `order_placed` out of Ads bidding (observation
    or not imported at all).
    """
    oid = getattr(order, "pk", None)
    if getattr(order, "source", "site") != "site":
        return False
    if getattr(order, "is_test", False):
        logger.info("[ga4-mp] skip order_placed order=%s: тестове замовлення", oid)
        return False
    if not mp_configured():
        logger.warning("[ga4-mp] skip order_placed order=%s: MP не налаштовано", oid)
        return False
    cart = getattr(order, "cart", None)
    if cart is None:
        logger.warning("[ga4-mp] skip order_placed order=%s: немає кошика", oid)
        return False

    from project.ga4_ecommerce import purchase_payload

    try:
        payload = purchase_payload(order, cart)
    except Exception as exc:
        logger.exception("[ga4-mp] order_placed payload failed: %s", exc)
        return False
    sid = (
        session_id
        or session_id_from_request(request)
        or (getattr(order, "ga4_session_id", "") or None)
    )
    return send_mp_purchase(
        payload,
        client_id=client_id_for_order(order, request=request),
        session_id=sid,
        event_name="order_placed",
    )


def enqueue_order_placed_mp(
    order_id: int,
    client_id: str | None = None,
    session_id: str | None = None,
) -> None:
    """Fire `order_placed` after DB commit (non-blocking)."""
    _enqueue(order_id, client_id, session_id, send_order_placed_mp)


def enqueue_order_purchase_mp(
    order_id: int,
    client_id: str | None = None,
    session_id: str | None = None,
) -> None:
    """Fire MP purchase after DB commit (non-blocking)."""
    _enqueue(order_id, client_id, session_id, send_order_purchase_mp)


def _enqueue(order_id, client_id, session_id, sender) -> None:
    def _after_commit():
        close_old_connections()
        try:
            from order.models import Order

            order = (
                Order.objects.select_related("cart")
                .filter(pk=order_id)
                .first()
            )
            if not order:
                return

            class _Req:
                COOKIES = {"_ga": f"GA1.1.{client_id}"} if client_id else {}

            req = _Req() if client_id else None
            sender(order, request=req, session_id=session_id)
        except Exception as exc:
            logger.exception("[ga4-mp] enqueue failed: %s", exc)
            print(f"[ga4-mp] enqueue FAILED: {exc}")
        finally:
            close_old_connections()

    def _run():
        try:
            _after_commit()
        except Exception:
            logger.exception("[ga4-mp] thread failed")

    def _schedule():
        threading.Thread(target=_run, daemon=True).start()

    transaction.on_commit(_schedule)


def send_contact_submit_mp(contact, request) -> None:
    """`contact_submit` with the page the form was sent from (non-blocking).

    The browser already sends `generate_lead`, but that never arrives from a
    visitor who blocks analytics or from a script, so a lead could not be tied
    to a page. This one goes from the server with the page from the Referer
    header. A different name keeps the lead count in GA4 from doubling.
    Skipped without the `_ga` cookie (nobody to attach the event to) and for
    the owner's own test browsers.
    """
    from project.internal_traffic import is_internal_request

    if not mp_configured() or contact.is_spam or is_internal_request(request):
        return
    cid = client_id_from_ga_cookie(request.COOKIES.get("_ga"))
    if not cid:
        return
    params = {
        "page_location": contact.page_url or "",
        "form": "contact",
        "engagement_time_msec": 1,
    }
    sid = session_id_from_request(request)
    if sid:
        params["session_id"] = sid
    body = {
        "client_id": cid,
        "events": [{"name": "contact_submit", "params": params}],
    }
    qs = urlencode(
        {"measurement_id": _measurement_id(), "api_secret": _api_secret()}
    )

    def _run():
        try:
            requests.post(f"{MP_COLLECT}?{qs}", json=body, timeout=MP_TIMEOUT)
        except Exception:
            logger.exception("[ga4-mp] contact_submit failed")

    threading.Thread(target=_run, daemon=True).start()
