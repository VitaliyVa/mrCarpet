"""Being found by AI assistants (ChatGPT, Claude, Perplexity, Copilot), not only Google.

* ``article_faq_items``: the questions of an article's «Часті питання» block,
  for FAQPage JSON-LD next to the Article graph.
* ``build_llms_txt``: /llms.txt, a plain map of the shop for language models:
  what we sell, the terms, categories and every published article.
* IndexNow: Bing (the index behind ChatGPT search and Copilot) and Yandex
  hear about a new article the minute it goes live instead of on their next
  crawl. The key is public by design: it is served at /<key>.txt.
"""

from __future__ import annotations

import html
import json
import logging
import re
import urllib.request
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from django.utils.html import strip_tags

logger = logging.getLogger(__name__)

INDEXNOW_ENDPOINT = "https://api.indexnow.org/indexnow"
INDEXNOW_KEY_RE = re.compile(r"^[a-f0-9]{32}$")

_FAQ_BLOCK = re.compile(r'<div class="bl-faq">(.*?)</div>', re.S)
_FAQ_ITEM = re.compile(r"<summary>(.*?)</summary>\s*(.*?)</details>", re.S)


def _text(fragment: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(strip_tags(fragment or ""))).strip()


def article_faq_items(content: str) -> list[tuple[str, str]]:
    """[(question, answer)] from the article's <div class="bl-faq"> details."""
    items = []
    for block in _FAQ_BLOCK.findall(content or ""):
        for question, answer in _FAQ_ITEM.findall(block):
            q, a = _text(question), _text(answer)
            if q and a:
                items.append((q, a))
    return items


# --- llms.txt -----------------------------------------------------------------


def build_llms_txt() -> str:
    from blog.models import Article
    from catalog.models import ProductCategory
    from django.db.models import Count, Q

    from project.free_shipping import RETURN_DAYS, delivery_terms
    from project.seo_urls import absolute_site_url

    terms = delivery_terms()
    free = (
        f", безкоштовно від {terms['threshold']} грн" if terms.get("free_enabled") else ""
    )
    lines = [
        "# mr.Carpet",
        "",
        "> Інтернет-магазин килимів в Україні: mrcarpet24.com. Килими для вітальні, спальні, "
        "дитячої, кухні, коридору, килимки у ванну і під двері, українського й турецького "
        "виробництва. Ціни в гривнях на сторінках товарів.",
        "",
        f"- Доставка: Новою Поштою по всій Україні{free}.",
        "- Оплата: при отриманні або онлайн карткою.",
        f"- Повернення: протягом {RETURN_DAYS} днів.",
        f"- Питання: {absolute_site_url('/contacts/')}",
        "",
        "## Каталог",
        "",
        f"- [Усі килими]({absolute_site_url('/catalog/collection/')}): усі моделі з цінами і розмірами",
    ]
    categories = (
        ProductCategory.objects.annotate(n=Count("products", distinct=True))
        .filter(n__gt=0)
        .order_by("-n")
    )
    for category in categories:
        lines.append(
            f"- [{category.title}]({absolute_site_url(category.get_absolute_url())}): "
            f"{category.n} моделей"
        )
    lines += [
        "",
        "## Умови",
        "",
        f"- [Доставка і оплата]({absolute_site_url('/delivery/')})",
        f"- [Повернення]({absolute_site_url('/refund/')})",
        f"- [Питання і відповіді]({absolute_site_url('/faq/')})",
        "",
        "## Статті: як вибрати килим і доглядати",
        "",
    ]
    now = timezone.now()
    articles = (
        Article.objects.filter(status=Article.Status.PUBLISHED)
        .filter(Q(published_at__isnull=True) | Q(published_at__lte=now))
        .order_by("-published_at")
        .only("title", "slug", "meta_description", "description", "published_at")
    )
    for article in articles:
        summary = _text(article.meta_description or "")[:200]
        lines.append(
            f"- [{article.title}]({absolute_site_url(article.get_absolute_url())})"
            + (f": {summary}" if summary else "")
        )
    return "\n".join(lines) + "\n"


# --- IndexNow -----------------------------------------------------------------


def indexnow_key() -> str:
    key = (getattr(settings, "INDEXNOW_KEY", "") or "").strip().lower()
    return key if INDEXNOW_KEY_RE.match(key) else ""


def ping_indexnow(urls: list[str]) -> bool:
    """POST the URLs to IndexNow. False (logged) on any failure; never raises."""
    from project.seo_indexing import SITE_CANONICAL_ORIGIN

    key = indexnow_key()
    if not urls or not key or not getattr(settings, "SEO_INDEXING_ENABLED", False):
        return False
    body = json.dumps(
        {
            "host": SITE_CANONICAL_ORIGIN.split("://", 1)[-1],
            "key": key,
            "keyLocation": f"{SITE_CANONICAL_ORIGIN}/{key}.txt",
            "urlList": urls[:1000],
        }
    ).encode()
    request = urllib.request.Request(
        INDEXNOW_ENDPOINT,
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return 200 <= response.status < 300
    except Exception as exc:  # network, 4xx/5xx
        logger.warning("IndexNow ping failed: %s", exc)
        return False


def ping_new_articles(now=None) -> str:
    """Articles that went public in the last day and were not pinged yet.

    A scheduled article goes live by its published_at alone (no save, no
    signal), so the content scheduler calls this on every tick.
    """
    from blog.models import Article

    from project.seo_urls import absolute_site_url

    if not indexnow_key() or not getattr(settings, "SEO_INDEXING_ENABLED", False):
        return ""
    now = now or timezone.now()
    fresh = Article.objects.filter(
        status=Article.Status.PUBLISHED,
        published_at__lte=now,
        published_at__gt=now - timedelta(days=1),
    ).only("id", "slug")
    due = [a for a in fresh if not cache.get(f"indexnow:article:{a.pk}")]
    if not due:
        return ""
    urls = [absolute_site_url(a.get_absolute_url()) for a in due]
    urls.append(absolute_site_url("/blog/"))
    if not ping_indexnow(urls):
        return "indexnow failed"
    for article in due:
        cache.set(f"indexnow:article:{article.pk}", 1, 60 * 60 * 48)
    return f"indexnow: {len(due)} article(s)"
