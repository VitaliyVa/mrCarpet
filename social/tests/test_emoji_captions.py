"""Emoji captions data migration (0032): words stay, emojis are added."""

import importlib
import json
import re
from pathlib import Path

from django.test import TestCase

from social.models import SocialPost

mig = importlib.import_module("social.migrations.0032_emoji_captions")
EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2300-\u23FF\uFE0F\u200D\u20E3\u2190-\u21FF\u2122\u2139\u3030\u303D\u00A9\u00AE]"
)


def words(text: str) -> str:
    return re.sub(r"[\s.]", "", EMOJI.sub("", text))


class EmojiCaptionTests(TestCase):
    lines = json.loads(mig.DATA.read_text(encoding="utf-8"))

    def test_map_keeps_words(self):
        bad = [k for k, v in self.lines.items() if words(k) != words(v)]
        self.assertEqual(bad, [])
        self.assertTrue(all(EMOJI.match(v) or v.startswith("«") for v in self.lines.values()))

    def test_fixed_lines_and_untouched_ones(self):
        text = "Кінь\nПовна стаття за посиланням у профілі\nЧитайте повністю 👉 https://x.y/?a=1\n#килим #mrcarpet"
        out = mig.emojify(text, {"Кінь": "🐴 Кінь"})
        self.assertEqual(
            out,
            "🐴 Кінь\n📲 Повна стаття за посиланням у профілі\n📖 Читайте повністю 👉 https://x.y/?a=1\n#килим #mrcarpet",
        )
        self.assertEqual(mig.emojify(out, {"Кінь": "🐴 Кінь"}), out)  # idempotent

    def test_scheduled_posts_were_converted(self):
        posts = SocialPost.objects.filter(article__isnull=False, status="scheduled")
        self.assertGreater(posts.count(), 100)
        for post in posts:
            for text in (post.caption_ig, post.caption_fb):
                for line in text.split("\n"):
                    self.assertNotIn(line.strip(), self.lines, post.pk)
            self.assertIn("📲 Повна стаття", post.caption_ig)
            self.assertIn("utm_source=facebook", post.caption_fb)
