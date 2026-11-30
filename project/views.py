from django.shortcuts import render
from django.http import Http404, HttpResponse
from django.db.models import Prefetch

from catalog.models import Product, ProductAttribute, ProductSale
from catalog.ordering import diversified
from blog.models import Article
from cart.utils import get_cart
from project.seo_jsonld import dumps_jsonld, faq_graph, get_faq_items

# Create your views here.
def index(request):
    product_attrs = Prefetch(
        "product_attr",
        queryset=ProductAttribute.objects.select_related("size").order_by("sort_order", "id"),
    )
    # In stock first, then kinds take turns (catalog/ordering.py), so the
    # newest batch of bath mats does not fill the whole slider.
    products = diversified(Product.objects.all()).prefetch_related(product_attrs)[:24]
    # A finished sale is not shown: the block used to stay up for months after
    # the end date, a «Розпродаж» of full-price rugs with a timer at 00:00:00.
    from django.utils import timezone

    main_sale = (
        ProductSale.objects.filter(main_sale=True, date_end__gt=timezone.now())
        .prefetch_related(Prefetch("products", queryset=Product.objects.prefetch_related(product_attrs)))
        .first()
    )
    if main_sale:
        main_sale_date = main_sale.date_end
        sale_products = main_sale.products.all()[:24]
    else:
        main_sale_date = None
        sale_products = []
    # Public only: this block listed drafts and would list scheduled articles
    # days before their date.
    posts = list(Article.objects.public().order_by("-id")[:12])
    return render(
        request,
        "index.html",
        context={
            "products": products,
            "posts": posts,
            "sale_products": sale_products,
            "main_sale_date": main_sale_date,
        },
    )


def about(request):
    # Live number, like the collection page description: stays true as the
    # range changes. Every product page is a model the shop sells.
    return render(request, 'about.html', {"models_count": Product.objects.count()})


def checkout(request):
    cart = get_cart(request)
    context = {
        'cart': cart,
    }
    return render(request, 'checkout.html', context)


def delivery(request):
    return render(request, 'delivery.html')


def _maps_url() -> str:
    """Google Maps link for the shop: its Business Profile once
    GOOGLE_PLACE_ID is set, else a search for the street address."""
    from urllib.parse import urlencode

    from django.conf import settings

    from project.seo_jsonld import ORG_LOCALITY, ORG_NAME, ORG_STREET

    params = {"api": "1", "query": f"{ORG_NAME}, {ORG_STREET}, {ORG_LOCALITY}"}
    place_id = (getattr(settings, "GOOGLE_PLACE_ID", "") or "").strip()
    if place_id:
        params["query_place_id"] = place_id
    return "https://www.google.com/maps/search/?" + urlencode(params)


def contacts(request):
    """Contacts page: the same NAP as the Organization JSON-LD (ORG_*)."""
    from project.seo_jsonld import (
        ORG_EMAIL,
        ORG_LOCALITY,
        ORG_PHONE,
        ORG_REGION,
        ORG_STREET,
    )

    phone = ORG_PHONE  # +380963988875
    contact = {
        "phone": phone,
        # "+380 96 398 88 75", as in the header and footer
        "phone_display": f"{phone[:4]} {phone[4:6]} {phone[6:9]} {phone[9:11]} {phone[11:]}",
        "email": ORG_EMAIL,
        "street": ORG_STREET,
        "locality": ORG_LOCALITY,
        "region": ORG_REGION.replace("область", "обл."),
        "maps_url": _maps_url(),
    }
    return render(request, "contacts.html", {"contact": contact})


def faq(request):
    faq_items = get_faq_items()
    return render(
        request,
        "faq.html",
        {
            "faq_items": faq_items,
            "faq_jsonld": dumps_jsonld(faq_graph(faq_items)),
        },
    )


def refund_page(request):
    return render(request, 'refund.html')


def terms(request):
    return render(request, 'terms.html')


def policy(request):
    return render(request, 'policy.html')


def newsletter_unsubscribe_preview(request):
    """Demo page for admin email preview (не реальна відписка)."""
    return render(
        request,
        "unsubscribe.html",
        {"state": "preview"},
    )


def newsletter_unsubscribe(request, token):
    """One-click відписка з листа (GET confirm → POST)."""
    from project.models import Subscription
    from project.newsletter import unsubscribe_subscription

    sub = Subscription.objects.filter(unsubscribe_token=token).first()
    if not sub:
        return render(
            request,
            "unsubscribe.html",
            {"state": "not_found"},
            status=404,
        )

    if request.method == "POST":
        unsubscribe_subscription(sub)
        return render(
            request,
            "unsubscribe.html",
            {"state": "done", "email": sub.email},
        )

    if not sub.is_active:
        return render(
            request,
            "unsubscribe.html",
            {"state": "already", "email": sub.email},
        )

    return render(
        request,
        "unsubscribe.html",
        {"state": "confirm", "email": sub.email, "token": token},
    )


def success(request):
    """
    Emit GA4 purchase only for eligible orders.
    LiqPay: callback may lag behind result_url — one short retry while awaiting_payment.
    """
    from order.models import Order
    from project.ga4_ecommerce import order_allows_purchase_event

    # The purchase event is sent server-side, so this page no longer carries
    # an ecommerce payload. What is left is cleanup: sessions written before
    # the change still hold a payload, and leaving it there would keep it in
    # the cookie jar for the session's lifetime for no reason.
    session = getattr(request, "session", None)
    if session is not None:
        session.pop("ga4_purchase", None)
        session.pop("ga4_purchase_retry", None)

    from project.customer_reviews import pop_optin

    try:
        gcr_optin = pop_optin(request)
    except Exception:
        # A thank-you page must never fail over an optional widget.
        gcr_optin = None

    return render(request, "success.html", {"gcr_optin": gcr_optin})

def google_merchant_feed(request):
    """Product feed for Google Merchant Center (scheduled fetch)."""
    from project.merchant_feed import build_feed

    return HttpResponse(build_feed(), content_type="application/xml; charset=utf-8")


def rozetka_feed(request):
    """YML price list for Rozetka Marketplace (scheduled fetch)."""
    from project.prom_feed import build_rozetka_feed

    return HttpResponse(build_rozetka_feed(), content_type="application/xml; charset=utf-8")


_ROZETKA_IMAGE_TYPES = {
    "webp": "image/webp", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "png": "image/png", "gif": "image/gif",
}


def rozetka_image(request, kind, pk, ext):
    """ASCII alias for product photos whose file name has Cyrillic or other
    characters Rozetka cannot fetch (project.prom_feed.rozetka_image_alias_url).
    kind "p" = Product.image, "g" = ProductImage.image (AI images excluded)."""
    from django.http import FileResponse

    from catalog.models import ProductImage

    if kind == "p":
        # admin_objects: the default manager hides products without sizes
        product = Product.admin_objects.filter(pk=pk).only("image").first()
        field = product.image if product else None
    else:
        img = ProductImage.objects.filter(pk=pk, is_ai=False).only("image").first()
        field = img.image if img else None
    if not field or not field.name or field.name.endswith("default.png"):
        raise Http404
    try:
        handle = field.open("rb")
    except (FileNotFoundError, OSError):
        raise Http404
    response = FileResponse(handle, content_type=_ROZETKA_IMAGE_TYPES.get(ext, "image/jpeg"))
    response["Cache-Control"] = "public, max-age=86400"
    response["X-Robots-Tag"] = "noindex"
    return response


def robots_txt(request):
    """
    robots.txt gated by SEO_INDEXING_ENABLED (default False = full Disallow).

    Go-live: set SEO_INDEXING_ENABLED=true — see docs/seo.md.
    Private paths stay Disallow even when open (basket/checkout/profile/…).
    """
    from project.seo_indexing import SITE_CANONICAL_ORIGIN, build_robots_txt

    # Never derive from request host: www.mrcarpet24.com would advertise a
    # www sitemap and split the site into two hosts for Google.
    sitemap_url = f"{SITE_CANONICAL_ORIGIN}/sitemap.xml"
    return HttpResponse(
        build_robots_txt(sitemap_url=sitemap_url),
        content_type="text/plain; charset=utf-8",
    )


def llms_txt(request):
    """/llms.txt: a plain map of the shop for AI assistants (project/ai_search.py)."""
    from django.core.cache import cache

    from project.ai_search import build_llms_txt

    text = cache.get("llms_txt")
    if text is None:
        text = build_llms_txt()
        cache.set("llms_txt", text, 60 * 30)
    return HttpResponse(text, content_type="text/plain; charset=utf-8")


def indexnow_key_file(request, key):
    """/<key>.txt that proves to IndexNow the pings come from this site."""
    from project.ai_search import indexnow_key

    if not indexnow_key() or key != indexnow_key():
        raise Http404
    return HttpResponse(key, content_type="text/plain; charset=utf-8")


def google_site_verification_file(request):
    """Google Search Console HTML-file ownership verification."""
    return HttpResponse(
        "google-site-verification: google67459f697e641b7f.html" + chr(10),
        content_type="text/html; charset=utf-8",
    )


# TikTok verifies domain ownership per environment: production and every
# sandbox each issue their own signature file, and pull_from_url is rejected
# with url_ownership_unverified unless the environment doing the pull has its
# own token served. Adding an environment means adding a line here.
TIKTOK_SITE_VERIFICATION_TOKENS = {
    "tiktokxfkAe8tZDvfpCs644EJmGm1b51LUG1xX.txt": (
        "xfkAe8tZDvfpCs644EJmGm1b51LUG1xX"
    ),  # production
    "tiktokih1eb1o8sZH5SELDIV4hmBPQTvLHQ6af.txt": (
        "ih1eb1o8sZH5SELDIV4hmBPQTvLHQ6af"
    ),  # sandbox mrcarpet-dev
}


def tiktok_site_verification_file(request, filename):
    """
    TikTok for Developers URL-prefix ownership verification (signature file).

    Required for the Content Posting API pull_from_url transfer and for the
    Terms/Privacy URLs on the app profile. Served from the site root.
    """
    token = TIKTOK_SITE_VERIFICATION_TOKENS.get(filename)
    if not token:
        raise Http404("unknown TikTok verification file")
    return HttpResponse(
        f"tiktok-developers-site-verification={token}" + chr(10),
        content_type="text/plain; charset=utf-8",
    )
