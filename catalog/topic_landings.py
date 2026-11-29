"""
Indexable landing pages for popular search themes that are not a category:
/catalog/bezvorsovi-kylymy/ («безворсовий килим», 100-1k searches a month in
Ukraine and growing, see docs/keyword-research-2026-11.md).

Same rules as the size landings (catalog/size_landings.py): the product set
comes from the data (here the «Висота ворса» spec), a page exists only while
at least MIN_PRODUCTS different products are in stock, every number in the
text is computed, and the static text says nothing a product page would not.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from django.urls import reverse

from . import size_landings as sl

MIN_PRODUCTS = sl.MIN_PRODUCTS

_PILE_KEYS = ("висота ворс",)
_BASE_KEYS = ("основа",)


@dataclass(frozen=True)
class Topic:
    slug: str
    h1: str
    title_lead: str  # the start of <title>, the words people search
    intro_lead: str  # first sentence of the intro
    body: str  # simple HTML, house style
    faq: tuple  # ((question, answer), ...)
    guide_words: tuple  # article title words for «Корисні статті»


TOPICS: dict[str, Topic] = {
    "bezvorsovi-kylymy": Topic(
        slug="bezvorsovi-kylymy",
        h1="Безворсові килими",
        title_lead="Безворсові килими купити: на гумовій і джутовій основі",
        intro_lead="Тут зібрані всі безворсові килими, які зараз є в наявності.",
        body=(
            "<p>Безворсовий килим не має ворсу, це щільне тонке плетіння. Крихти, пісок і шерсть "
            "не застрягають, тому його легко пропилососити, а пролите витерти вологою губкою.</p>"
            "<p>Двері над ним відчиняються вільно, стільці і робот-пилосос проїжджають без "
            "проблем. Тому такі килими беруть на кухню, у коридор, у дитячу і під робочий стіл.</p>"
            "<p>Безворсові на гумовій основі лежать рівно і не їздять по плитці. Основу кожної "
            "моделі видно в її характеристиках.</p>"
        ),
        faq=(
            (
                "Що таке безворсовий килим?",
                "Це килим без ворсу, з щільним тонким плетінням. Він легкий, швидко сохне і "
                "легко чиститься.",
            ),
            (
                "Чи не ковзає безворсовий килим?",
                "Безворсові килими на гумовій основі лежать рівно і не їздять по плитці та "
                "ламінату. Основу моделі дивіться в характеристиках.",
            ),
            (
                "Як доглядати за безворсовим килимом?",
                "Пилососьте раз на тиждень, а пролите відразу витирайте вологою губкою. "
                "Гарячою водою не мийте.",
            ),
            (
                "Чи можна класти безворсовий килим на теплу підлогу?",
                "Так, тонкий безворсовий килим добре пропускає тепло. Найкраще брати модель "
                "на джутовій основі.",
            ),
        ),
        guide_words=("безворс", "ворс"),
    ),
}


def topic_url(slug: str) -> str:
    return reverse("topic_landing", kwargs={"slug": slug})


def _topic_product_ids(topic: Topic) -> set[int]:
    """In-stock products of the theme. Only «безворсовий» exists for now."""
    from catalog.models import ProductSpecification, Specification

    spec_ids = [
        pk
        for pk, title in Specification.objects.values_list("pk", "title")
        if any(key in (title or "").lower() for key in _PILE_KEYS)
    ]
    if not spec_ids:
        return set()
    flat = set()
    for product_id, value in ProductSpecification.objects.filter(
        specification_id__in=spec_ids
    ).values_list("product_id", "spec_value__title"):
        if "безворс" in (value or "").lower():
            flat.add(product_id)
    in_stock = set(
        sl._buyable_attrs().filter(product_id__in=flat).values_list("product_id", flat=True)
    )
    return in_stock


@dataclass
class TopicLanding:
    topic: Topic
    product_ids: set[int]
    price_from: int | None = None
    bases: list[str] = field(default_factory=list)
    materials: list[str] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.product_ids)

    @property
    def path(self) -> str:
        return topic_url(self.topic.slug)


def get_topic_landing(slug: str) -> TopicLanding | None:
    topic = TOPICS.get(slug)
    if topic is None:
        return None
    product_ids = _topic_product_ids(topic)
    if len(product_ids) < MIN_PRODUCTS:
        return None
    attrs = sl._buyable_attrs().filter(product_id__in=product_ids)
    return TopicLanding(
        topic=topic,
        product_ids=product_ids,
        price_from=sl._final_price_low(attrs),
        bases=sl._spec_values(product_ids, _BASE_KEYS),
        materials=sl._spec_values(product_ids, sl._MATERIAL_KEYS),
    )


def live_topic_slugs() -> list[str]:
    return [slug for slug in TOPICS if get_topic_landing(slug) is not None]


# --- texts: every number from the data ----------------------------------------


def topic_meta_title(landing: TopicLanding) -> str:
    title = landing.topic.title_lead
    if landing.price_from:
        title += f", від {landing.price_from} грн"
    return title


def topic_meta_description(landing: TopicLanding) -> str:
    text = (
        f"{landing.topic.h1} в наявності: {landing.count} {sl._models_word(landing.count)}"
        + (f", ціни від {landing.price_from} грн." if landing.price_from else ".")
        + " Легко чистяться, не заважають дверям і роботу-пилососу."
    )
    threshold = sl._free_shipping_threshold()
    text += (
        f" Доставка по Україні, безкоштовно від {threshold} грн." if threshold else " Доставка по Україні."
    )
    return text


def topic_intro(landing: TopicLanding) -> str:
    parts = [
        landing.topic.intro_lead,
        f"Зараз це {landing.count} {sl._models_word(landing.count)}"
        + (f", ціни від {landing.price_from} грн." if landing.price_from else "."),
    ]
    if landing.bases:
        parts.append(f"Основа: {sl._join([sl._lower_word(b) for b in landing.bases])}.")
    if landing.materials:
        word = "Матеріал" if len(landing.materials) == 1 else "Матеріали"
        parts.append(f"{word}: {sl._join([sl._lower_word(m) for m in landing.materials])}.")
    threshold = sl._free_shipping_threshold()
    if threshold:
        parts.append(f"Доставка по Україні безкоштовна від {threshold} грн.")
    return " ".join(parts)


def topic_guides(landing: TopicLanding, limit: int = 3):
    """«Корисні статті»: articles about the theme first, then the newest."""
    from django.db.models import Q

    from blog.models import Article
    from project.seo_content import get_seo_guides

    fields = ("id", "title", "slug", "description", "image", "meta_description")
    query = Q()
    for word in landing.topic.guide_words:
        query |= Q(title__icontains=word)
    matched = list(
        Article.objects.public().filter(query).order_by("-published_at", "-pk").only(*fields)[:limit]
    )
    if len(matched) >= limit:
        return matched
    seen = {a.pk for a in matched}
    rest = [a for a in get_seo_guides(limit=limit + len(matched)) if a.pk not in seen]
    return matched + rest[: limit - len(matched)]
