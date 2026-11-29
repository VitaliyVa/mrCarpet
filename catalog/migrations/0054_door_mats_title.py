"""«Під двері»: lead with the words people search (keyword research 29.11.2026):
«придверний килимок» and «килимок під двері» are 100-1k searches a month each.

The category title stays «Під двері» (menu label; prom_feed maps it to the
Rozetka category). The H1 comes from category_phrase (catalog_filters.py),
this migration only changes <title>, and only while it still holds one of the
known old values, so a newer admin edit wins. Idempotent, never raises.
"""

from django.db import migrations

SLUG = "pid-dveri"
# Written by 0049, then edited in the admin to the second one (live 29.11).
OLD = ("Килими під двері купити — придверні килимки", "Килими під двері купити: придверні килимки від 300 грн")
NEW = "Придверні килимки під двері купити: гумові й ворсові, від 300 грн"


def forwards(apps, schema_editor):
    Category = apps.get_model("catalog", "ProductCategory")
    try:
        changed = Category.objects.filter(slug=SLUG, meta_title__in=OLD).update(meta_title=NEW)
    except Exception as exc:  # pragma: no cover - defensive
        print(f"  [catalog] door mats title skipped: {exc}")
        return
    print(f"\n  [catalog] door mats meta title: {changed}")


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0053_legenda_0391_turkey_spec"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
