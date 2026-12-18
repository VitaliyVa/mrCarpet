"""One-off: a sample card (real rug photo, made-up buyer) in the shipping chat,
so the owner sees it right after the deploy. Only the shipping chat gets it,
nothing is saved, and it is skipped where that chat is not set up (local
databases, the test database). Any failure is swallowed: a Telegram hiccup
must not block the deploy. Later samples: type /test in the shipping chat.
"""

import logging
import sys

from django.db import migrations

logger = logging.getLogger(__name__)


def send_sample(apps, schema_editor):
    if "test" in sys.argv:
        return
    TelegramSettings = apps.get_model("project", "TelegramSettings")
    ready = (
        TelegramSettings.objects.filter(pk=1, is_enabled=True)
        .exclude(bot_token="")
        .exclude(shipping_chat_id="")
        .exists()
    )
    if not ready:
        return
    try:
        from order.bot_shipping import send_test_card

        ok, result = send_test_card()
        print(f"\n  [shipping chat] test card: {result}")
    except Exception:
        logger.exception("shipping chat test card failed")


class Migration(migrations.Migration):
    dependencies = [
        ("order", "0029_shipping_chat"),
        ("project", "0023_shipping_chat"),
    ]

    operations = [migrations.RunPython(send_sample, migrations.RunPython.noop)]
