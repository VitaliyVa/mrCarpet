"""0014: FAQ blocks for the older articles (idempotent, never overwrites)."""

import importlib
from datetime import timedelta

from django.apps import apps as django_apps
from django.test import TestCase
from django.utils import timezone

from blog.models import Article
from project.ai_search import article_faq_items

migration = importlib.import_module("blog.migrations.0014_faq_for_older_articles")
SLUG = "iakii-kilim-mozhna-klasti-na-teplu-pidlogu-poradi-ta-rekomendatsiyi"


class FaqForOlderArticlesTests(TestCase):
    def _make(self, slug, body):
        return Article.objects.create(
            title="Тепла підлога", slug=slug, description=body,
            status=Article.Status.PUBLISHED, published_at=timezone.now() - timedelta(days=30),
        )

    def test_adds_faq_once(self):
        article = self._make(SLUG, "<p>Текст статті</p>")
        migration.forwards(django_apps, None)
        migration.forwards(django_apps, None)
        article.refresh_from_db()
        self.assertTrue(article.description.startswith("<p>Текст статті</p>"))
        self.assertEqual(article.description.count('class="bl-faq"'), 1)
        questions = [q for q, _ in article_faq_items(article.description)]
        self.assertIn("Чи можна класти килим на теплу підлогу?", questions)
        self.assertEqual(len(questions), len(migration.FAQ[SLUG]))

    def test_existing_faq_is_kept(self):
        body = '<div class="bl-faq"><details><summary>Своє?</summary><p>Так.</p></details></div>'
        article = self._make(SLUG, body)
        migration.forwards(django_apps, None)
        article.refresh_from_db()
        self.assertEqual(article.description, body)

    def test_texts_follow_house_style(self):
        for items in migration.FAQ.values():
            for q, a in items:
                self.assertNotIn("—", q + a)
                self.assertTrue(q.endswith("?"), q)
