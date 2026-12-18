"""Telegram webhook ingress (prod)."""
import hmac
import json
import logging

from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from project.models import TelegramSettings
from project.telegram_bot import handle_update_async

logger = logging.getLogger(__name__)


@csrf_exempt
@require_POST
def telegram_webhook(request):
    settings = TelegramSettings.load()
    secret = (settings.webhook_secret or "").strip()
    # AI on + empty secret → refuse (open ingress). Telegram sends
    # X-Telegram-Bot-Api-Secret-Token when setWebhook(secret_token=…).
    if settings.ai_ready and not secret:
        logger.error("telegram webhook: ai_ready but webhook_secret empty")
        return HttpResponse(status=403)
    if secret:
        header = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not hmac.compare_digest(header, secret):
            return HttpResponse(status=403)

    try:
        update = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return HttpResponse(status=400)

    # Кнопки під «Нове замовлення»: текст для месенджера / сценарій дзвінка.
    try:
        from order.customer_contact import handle_order_callback

        cq = update.get("callback_query")
        if cq and handle_order_callback(cq):
            return JsonResponse({"ok": True, "handled": "order_callback"})

        from order.bot_shipping import handle_command
        from order.bot_status import handle_ttn_reply

        msg = update.get("message") or {}
        if (msg.get("text") or "").startswith("/") and handle_command(msg):
            return JsonResponse({"ok": True, "handled": "command"})
        if msg.get("reply_to_message") and handle_ttn_reply(msg):
            return JsonResponse({"ok": True, "handled": "order_ttn"})
    except Exception:
        logger.exception("order callback handler failed")

    # HITL-відповіді на коменти: наші callback-кнопки (crok:/crre:/crno:)
    # і reply оператора на алерт/чернетку — перехоплюємо ДО AI-агента.
    try:
        from social.services.comment_reply import (
            handle_reply_callback,
            maybe_handle_staff_reply,
        )

        cq = update.get("callback_query")
        if cq and handle_reply_callback(cq):
            return JsonResponse({"ok": True, "handled": "comment_reply_callback"})

        staff_msg = update.get("message") or {}
        if staff_msg and maybe_handle_staff_reply(staff_msg):
            return JsonResponse({"ok": True, "handled": "comment_reply_draft"})
    except Exception:
        logger.exception("comment reply handler failed")

    # Products discussion: staff comment mirror + optional FAQ.
    # Never forward discussion-group updates to the family AI/HITL agent.
    try:
        from social.services.comment_notify import notify_telegram_discussion_message
        from social.services.tg_isolation import is_products_discussion_chat
        from social.services.telegram_products import handle_discussion_comment

        msg = update.get("message") or update.get("edited_message") or {}
        chat = msg.get("chat") or {}
        if is_products_discussion_chat(chat.get("id")):
            notified = notify_telegram_discussion_message(msg)
            handled = handle_discussion_comment(update)
            if handled:
                tag = "products_faq"
            elif notified:
                tag = "products_comment_mirrored"
            else:
                tag = "products_discussion_skip"
            return JsonResponse({"ok": True, "handled": tag})
        if handle_discussion_comment(update):
            return JsonResponse({"ok": True, "handled": "products_faq"})
    except Exception:
        logger.exception("products discussion handler failed")

    if not settings.ai_ready:
        return JsonResponse({"ok": True, "ignored": "ai_disabled"})

    handle_update_async(update)
    return JsonResponse({"ok": True})
