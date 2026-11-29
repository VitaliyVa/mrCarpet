"""Swap two scheduled articles (owner's choice, 29.11.2026, keyword research):
«Килим під робочий стіл і офісне крісло» from 12.01.2027 to 15.12.2026, because
«килимок під крісло» is searched 100-1k times a month; «Килим у спальню: біля
ліжка чи під ним» takes its old date. Their carousels (SocialPost) move too.

Safety for prod: matched by slug, a date is changed only while it still holds
the planned value, so a manual reschedule in the admin wins; idempotent,
never raises, reverse is a no-op.
"""

from datetime import datetime, timezone

from django.db import migrations

CHAIR = "kilim-pid-robochii-stil"
BEDROOM = "kilim-u-spalniu-bilia-lizhka"
CHAIR_OLD = datetime(2027, 1, 12, 8, 0, tzinfo=timezone.utc)
BEDROOM_OLD = datetime(2026, 12, 15, 8, 0, tzinfo=timezone.utc)
POST_CHAIR_OLD = datetime(2027, 1, 12, 16, 0, tzinfo=timezone.utc)
POST_BEDROOM_OLD = datetime(2026, 12, 15, 16, 0, tzinfo=timezone.utc)


def forwards(apps, schema_editor):
    Article = apps.get_model("blog", "Article")
    SocialPost = apps.get_model("social", "SocialPost")
    moved = 0
    try:
        chair = Article.objects.filter(slug=CHAIR, published_at=CHAIR_OLD).first()
        bedroom = Article.objects.filter(slug=BEDROOM, published_at=BEDROOM_OLD).first()
        if chair is None or bedroom is None:
            print("\n  [blog] office chair swap: nothing to do")
            return
        chair.published_at, bedroom.published_at = BEDROOM_OLD, CHAIR_OLD
        chair.save(update_fields=["published_at"])
        bedroom.save(update_fields=["published_at"])
        moved += 2
        for article, old, new in (
            (chair, POST_CHAIR_OLD, POST_BEDROOM_OLD),
            (bedroom, POST_BEDROOM_OLD, POST_CHAIR_OLD),
        ):
            moved += SocialPost.objects.filter(
                article_id=article.pk, status="scheduled", scheduled_at=old
            ).update(scheduled_at=new)
    except Exception as exc:  # pragma: no cover - defensive
        print(f"  [blog] office chair swap skipped: {exc}")
        return
    print(f"\n  [blog] office chair article moved to 15.12 ({moved} rows)")


class Migration(migrations.Migration):
    dependencies = [
        ("blog", "0014_faq_for_older_articles"),
        ("social", "0030_plain_instagram_captions"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
