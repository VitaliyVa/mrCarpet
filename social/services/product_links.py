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
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from urllib.parse import urlencode

from django.utils import timezone

logger = logging.getLogger(__name__)

DONE_NOTHING = "-"
SWEEP_DAYS = 30
SWEEP_LIMIT = 10
#: Posts released from this moment carry the rugs on slide 2 (deploy 233c574).
PRODUCTS_SECOND_SINCE = datetime(2026, 11, 29, 20, 0, tzinfo=dt_timezone.utc)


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


def _products_photo_id(post_id: str, after_switch: bool) -> str:
    """Facebook id of the photo that shows the rugs inside a multi-photo post.
    The rugs are slide 2 since PRODUCTS_SECOND_SINCE, the last slide before."""
    from social.services.meta import _graph

    data = _graph(
        "GET",
        post_id,
        params={"fields": "attachments{subattachments.limit(20){target{id}}}"},
    )
    attachments = (data.get("attachments") or {}).get("data") or []
    subs = ((attachments[0] if attachments else {}).get("subattachments") or {}).get("data") or []
    ids = [str((s.get("target") or {}).get("id") or "") for s in subs]
    ids = [i for i in ids if i]
    if len(ids) < 2:
        return ""
    return ids[1] if after_switch else ids[-1]


def add_links_comment(delivery) -> str:
    """Comment with the rug links under a published Facebook carousel, and the
    same comment under the rugs photo: a photo opened on its own shows only its
    own comments. Never raises. The marker is «<post comment>|<photo comment>»,
    «-» in a slot that has nothing to add or failed. Returns the marker, or ""
    when not applicable."""
    from social.models import SocialDelivery, SocialPost
    from social.services.meta import _graph

    if delivery.platform != SocialDelivery.Platform.FACEBOOK:
        return ""
    if delivery.status != SocialDelivery.Status.PUBLISHED or not delivery.external_id:
        return ""
    current = delivery.links_comment_id or ""
    if current == DONE_NOTHING or "|" in current:
        return current
    post = delivery.post
    if not post.article_id or post.media_kind != SocialPost.MediaKind.PHOTOS:
        return ""

    try:
        text = links_comment_text(post, "facebook")
    except Exception:
        logger.exception("links comment text failed for delivery %s", delivery.pk)
        text = ""
    if not text:
        marker = DONE_NOTHING
    else:
        on_post = current
        if not on_post:
            try:
                data = _graph("POST", f"{delivery.external_id}/comments", data={"message": text})
                on_post = str(data.get("id") or "") or DONE_NOTHING
            except Exception:
                logger.exception("links comment failed for delivery %s", delivery.pk)
                on_post = DONE_NOTHING
        on_photo = DONE_NOTHING
        try:
            after = bool(delivery.finished_at and delivery.finished_at >= PRODUCTS_SECOND_SINCE)
            photo_id = _products_photo_id(delivery.external_id, after)
            if photo_id:
                data = _graph("POST", f"{photo_id}/comments", data={"message": text})
                on_photo = str(data.get("id") or "") or DONE_NOTHING
        except Exception:
            logger.exception("photo links comment failed for delivery %s", delivery.pk)
        marker = f"{on_post}|{on_photo}"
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
            post__article__isnull=False,
            post__media_kind=SocialPost.MediaKind.PHOTOS,
            finished_at__gte=since,
        )
        .exclude(external_id="")
        .exclude(links_comment_id=DONE_NOTHING)
        .exclude(links_comment_id__contains="|")
        .order_by("finished_at")[:limit]
    )
    added = sum(1 for d in due if add_links_comment(d) not in ("", DONE_NOTHING, "-|-"))
    return f"fb product comments: {added}" if added else ""
