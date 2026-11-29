"""Page comment with links to the rugs shown on an article carousel.

The last slide of an article carousel shows up to three rugs («Килими до
поради»), but a picture is not a link. On Facebook the page's own comment
with clickable product links fixes that; it goes out right after the post
and, for posts published before this existed, from the content scheduler
sweep (``sweep_links_comments``).

Instagram is left out on purpose: links in IG comments are not clickable.

``SocialDelivery.links_comment_id`` keeps the comment id, or «-» when there
was nothing to add or Meta refused, so a post never gets a second comment.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from urllib.parse import urlencode

from django.utils import timezone

logger = logging.getLogger(__name__)

DONE_NOTHING = "-"
SWEEP_DAYS = 30
SWEEP_LIMIT = 10


def _spec_products() -> dict[str, list[str]]:
    """article slug → product slugs from the carousel specs in social/data."""
    from social.services.article_post import article_specs

    out: dict[str, list[str]] = {}
    for slug, spec in article_specs().items():
        products = [str(s).strip().lower() for s in spec.get("products") or [] if str(s).strip()]
        if products:
            out[slug] = products
    return out


def post_products(post) -> list:
    """The rugs on the carousel's last slide, in slide order (same rule as
    blog.services.social_cards.product_tiles, without opening images)."""
    article = getattr(post, "article", None) if getattr(post, "article_id", None) else None
    if article is None:
        return []
    from blog.services.product_cards import build_card
    from blog.services.social_cards import MAX_PRODUCTS, article_product_slugs
    from catalog.models import Product

    slugs = _spec_products().get(article.slug) or article_product_slugs(article)
    if not slugs:
        return []
    found = {
        p.slug: p
        for p in Product.objects.filter(slug__in=slugs).prefetch_related("product_attr")
    }
    rows = []
    for slug in slugs:
        product = found.get(slug)
        card = build_card(product) if product else None
        if card:
            rows.append((product, card))
    with_photo = [r for r in rows if r[0].image and "default" not in (r[0].image.name or "")]
    return (with_photo or rows)[:MAX_PRODUCTS]


def product_link(product, post, platform: str = "facebook") -> str:
    from social.services.media_urls import article_campaign, site_base

    campaign = (getattr(post, "utm_campaign", "") or "").strip()
    if campaign in ("", "social") and getattr(post, "article_id", None):
        campaign = article_campaign(post.article)
    params = {"utm_source": platform, "utm_medium": "social", "utm_campaign": campaign or "social"}
    return f"{site_base()}{product.get_absolute_url()}?{urlencode(params)}"


def links_comment_text(post, platform: str = "facebook") -> str:
    rows = post_products(post)
    if not rows:
        return ""
    lines = ["Килими з поста 👇"]
    for product, card in rows:
        price = f"{card['price']} {card['unit']}"
        if card.get("from_label"):
            price = f"від {price}"
        title = card.get("title") or product.title
        lines.append(f"\n▫️ {title}, {price}\n{product_link(product, post, platform)}")
    return "\n".join(lines)


def add_links_comment(delivery) -> str:
    """Post the comment under a published Facebook carousel. Never raises.
    Returns the stored marker (comment id or «-»), or "" when not applicable."""
    from social.models import SocialDelivery, SocialPost

    if delivery.platform != SocialDelivery.Platform.FACEBOOK:
        return ""
    if delivery.status != SocialDelivery.Status.PUBLISHED or not delivery.external_id:
        return ""
    if delivery.links_comment_id:
        return delivery.links_comment_id
    post = delivery.post
    if not post.article_id or post.media_kind != SocialPost.MediaKind.PHOTOS:
        return ""

    marker = DONE_NOTHING
    try:
        text = links_comment_text(post, "facebook")
        if text:
            from social.services.meta import _graph

            data = _graph("POST", f"{delivery.external_id}/comments", data={"message": text})
            marker = str(data.get("id") or "") or DONE_NOTHING
    except Exception:
        logger.exception("links comment failed for delivery %s", delivery.pk)
        marker = DONE_NOTHING
    delivery.links_comment_id = marker[:128]
    delivery.save(update_fields=["links_comment_id", "updated"])
    return marker


def sweep_links_comments(days: int = SWEEP_DAYS, limit: int = SWEEP_LIMIT) -> str:
    """Comment under recent Facebook carousels that have none yet."""
    from social.models import SocialDelivery, SocialPost

    since = timezone.now() - timedelta(days=days)
    due = (
        SocialDelivery.objects.select_related("post", "post__article")
        .filter(
            platform=SocialDelivery.Platform.FACEBOOK,
            status=SocialDelivery.Status.PUBLISHED,
            links_comment_id="",
            post__article__isnull=False,
            post__media_kind=SocialPost.MediaKind.PHOTOS,
            finished_at__gte=since,
        )
        .exclude(external_id="")
        .order_by("finished_at")[:limit]
    )
    added = sum(1 for d in due if add_links_comment(d) not in ("", DONE_NOTHING))
    return f"fb product comments: {added}" if added else ""
