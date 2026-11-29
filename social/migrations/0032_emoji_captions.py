"""More emojis in the captions of scheduled article carousels (owner, 29.11.2026).

The words stay the same: every line gets a topical emoji in front and one or
two inside. The line-by-line map lives in social/data/caption_emoji_2026_11.json
({old line: new line}); two fixed lines are handled here:
- «Повна стаття за посиланням у профілі» → «📲 Повна стаття за посиланням у профілі»
- «Читайте повністю 👉 <link>» → «📖 Читайте повністю 👉 <link>»

Safety for prod: waiting posts only (never queued/published), only lines that
match the map exactly (hand-edited lines stay), hashtag and link lines are
never touched, idempotent, never raises, reverse is a no-op.
"""

import json
from pathlib import Path

from django.db import migrations

DATA = Path(__file__).resolve().parent.parent / "data" / "caption_emoji_2026_11.json"
WAITING = ("draft", "scheduled", "failed")
PROFILE_LINE = "Повна стаття за посиланням у профілі"
READ_MORE = "Читайте повністю 👉 http"


def emojify(text: str, lines: dict) -> str:
    out = []
    for raw in (text or "").split("\n"):
        line = raw.strip()
        if line == PROFILE_LINE:
            out.append(f"📲 {PROFILE_LINE}")
        elif line.startswith(READ_MORE):
            out.append(f"📖 {line}")
        elif line and not line.startswith("#") and line in lines:
            out.append(lines[line])
        else:
            out.append(raw)
    return "\n".join(out)


def forwards(apps, schema_editor):
    try:
        lines = json.loads(DATA.read_text(encoding="utf-8"))
    except Exception as exc:  # pragma: no cover - defensive
        print(f"  [social] emoji captions skipped: {exc}")
        return

    SocialPost = apps.get_model("social", "SocialPost")
    changed = 0
    for post in SocialPost.objects.filter(article__isnull=False, status__in=WAITING):
        try:
            fields = []
            for name in ("caption", "caption_ig", "caption_fb"):
                old = getattr(post, name) or ""
                new = emojify(old, lines)
                if new != old:
                    setattr(post, name, new)
                    fields.append(name)
            if fields:
                post.save(update_fields=fields)
                changed += 1
        except Exception as exc:  # pragma: no cover - defensive
            print(f"  [social] post {post.pk}: emoji caption not updated: {exc}")
    print(f"\n  [social] captions with more emojis: {changed}")


class Migration(migrations.Migration):
    dependencies = [
        ("social", "0031_socialdelivery_links_comment_id"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
