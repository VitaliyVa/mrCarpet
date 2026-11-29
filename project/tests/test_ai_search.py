"""Being found by AI assistants: FAQPage in articles, /llms.txt, IndexNow."""

import json
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from blog.models import Article
from project.ai_search import article_faq_items, ping_indexnow, ping_new_articles

KEY = "0123456789abcdef0123456789abcdef"

FAQ_HTML = """
<h2 id="chasti-pitannia">Часті питання</h2>
<div class="bl-faq">
  <details>
    <summary>А якщо подарунок не підійде?</summary>
    <p>Протягом 14 днів килимок можна <strong>повернути</strong>.</p>
  </details>
  <details>
    <summary>Скільки коштує доставка?</summary>
    <p>Від 1499 грн доставка безкоштовна.</p>
  </details>
</div>
"""


class FaqItemsTests(SimpleTestCase):
    def test_reads_questions_and_plain_answers(self):
        self.assertEqual(
            article_faq_items(FAQ_HTML),
            [
                ("А якщо подарунок не підійде?", "Протягом 14 днів килимок можна повернути."),
                ("Скільки коштує доставка?", "Від 1499 грн доставка безкоштовна."),
            ],
        )

    def test_no_block_no_items(self):
        self.assertEqual(article_faq_items("<p>Без питань</p>"), [])
        self.assertEqual(article_faq_items(""), [])


def _article(slug, published_at, description="<p>Текст</p>"):
    return Article.objects.create(
        title=f"Стаття {slug}",
        slug=slug,
        description=description,
        meta_description=f"Опис {slug}",
        status=Article.Status.PUBLISHED,
        published_at=published_at,
    )


@override_settings(SEO_INDEXING_ENABLED=True, SITE_URL="https://mrcarpet24.com")
class ArticleFaqJsonLdTests(TestCase):
    def test_article_page_has_faqpage(self):
        article = _article("faq-test", timezone.now() - timedelta(hours=1), FAQ_HTML)
        html = self.client.get(article.get_absolute_url()).content.decode()
        self.assertIn('"@type":"FAQPage"', html.replace(" ", ""))
        self.assertIn("Скільки коштує доставка?", html)

    def test_article_without_faq_has_no_faqpage(self):
        article = _article("no-faq", timezone.now() - timedelta(hours=1))
        html = self.client.get(article.get_absolute_url()).content.decode()
        self.assertNotIn("FAQPage", html)


@override_settings(SEO_INDEXING_ENABLED=True, SITE_URL="https://mrcarpet24.com", INDEXNOW_KEY=KEY)
class LlmsTxtAndKeyTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_llms_txt_lists_live_articles_only(self):
        _article("live-one", timezone.now() - timedelta(days=1))
        _article("future-one", timezone.now() + timedelta(days=3))
        response = self.client.get("/llms.txt")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("text/plain"))
        text = response.content.decode()
        self.assertIn("# mr.Carpet", text)
        self.assertIn("https://mrcarpet24.com/blog/article/live-one/", text)
        self.assertIn("Опис live-one", text)
        self.assertNotIn("future-one", text)

    def test_key_file(self):
        response = self.client.get(f"/{KEY}.txt")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content.decode(), KEY)
        self.assertEqual(self.client.get("/ffffffffffffffffffffffffffffffff.txt").status_code, 404)


@override_settings(SEO_INDEXING_ENABLED=True, SITE_URL="https://mrcarpet24.com", INDEXNOW_KEY=KEY)
class IndexNowTests(TestCase):
    def setUp(self):
        cache.clear()

    def _ok(self):
        response = MagicMock(status=200)
        response.__enter__ = lambda s: s
        response.__exit__ = lambda s, *a: False
        return response

    def test_ping_payload(self):
        with patch("project.ai_search.urllib.request.urlopen", return_value=self._ok()) as urlopen:
            self.assertTrue(ping_indexnow(["https://mrcarpet24.com/blog/article/a/"]))
        body = json.loads(urlopen.call_args[0][0].data)
        self.assertEqual(body["host"], "mrcarpet24.com")
        self.assertEqual(body["key"], KEY)
        self.assertEqual(body["keyLocation"], f"https://mrcarpet24.com/{KEY}.txt")

    def test_new_article_pinged_once(self):
        _article("fresh", timezone.now() - timedelta(minutes=3))
        _article("old", timezone.now() - timedelta(days=5))
        _article("later", timezone.now() + timedelta(hours=5))
        with patch("project.ai_search.urllib.request.urlopen", return_value=self._ok()) as urlopen:
            self.assertTrue(ping_new_articles().startswith("indexnow: "))
            self.assertEqual(ping_new_articles(), "")  # remembered, not sent again
        urls = json.loads(urlopen.call_args[0][0].data)["urlList"]
        self.assertIn("https://mrcarpet24.com/blog/article/fresh/", urls)
        self.assertNotIn("https://mrcarpet24.com/blog/article/old/", urls)
        self.assertNotIn("https://mrcarpet24.com/blog/article/later/", urls)
        self.assertEqual(urlopen.call_count, 1)

    def test_failure_is_retried_next_tick(self):
        _article("fresh2", timezone.now() - timedelta(minutes=3))
        with patch("project.ai_search.urllib.request.urlopen", side_effect=OSError("down")):
            self.assertEqual(ping_new_articles(), "indexnow failed")
        with patch("project.ai_search.urllib.request.urlopen", return_value=self._ok()):
            self.assertTrue(ping_new_articles().startswith("indexnow: "))

    @override_settings(SEO_INDEXING_ENABLED=False)
    def test_nothing_sent_when_indexing_closed(self):
        _article("fresh3", timezone.now() - timedelta(minutes=3))
        with patch("project.ai_search.urllib.request.urlopen") as urlopen:
            self.assertEqual(ping_new_articles(), "")
        urlopen.assert_not_called()
