"""Mark existing owner/staff orders as tests (idempotent, no deletes).

An order whose email or phone belongs to a staff user is a test: the owner
tried checkout (e.g. «Vitaliy St», Тернопіль 600 грн). New orders get the flag
at checkout (project/internal_traffic.py).
"""

import re

from django.conf import settings
from django.db import migrations


def _digits(phone):
    d = re.sub(r"\D", "", str(phone or ""))
    return d[-9:] if len(d) >= 9 else ""


def mark(apps, schema_editor):
    Order = apps.get_model("order", "Order")
    app_label, model_name = settings.AUTH_USER_MODEL.split(".")
    User = apps.get_model(app_label, model_name)
    emails, phones = set(), set()
    for email, phone in User.objects.filter(is_staff=True).values_list("email", "phone_number"):
        if email:
            emails.add(email.strip().lower())
        if _digits(phone):
            phones.add(_digits(phone))
    if not emails and not phones:
        return
    for order in Order.objects.filter(is_test=False).only("pk", "email", "phone"):
        reason = ""
        if (order.email or "").strip().lower() in emails:
            reason = "email працівника магазину"
        elif _digits(order.phone) and _digits(order.phone) in phones:
            reason = "телефон працівника магазину"
        if reason:
            Order.objects.filter(pk=order.pk).update(is_test=True, test_reason=reason)


class Migration(migrations.Migration):
    dependencies = [
        ("order", "0027_test_flags"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [migrations.RunPython(mark, migrations.RunPython.noop)]
