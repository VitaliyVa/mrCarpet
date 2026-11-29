"""Facebook page comment with links to the rugs on an article carousel."""

from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from blog.models import Article
from catalog.models import Product, ProductAttribute, Size
from social.models import SocialDelivery, SocialPost
from social.services import product_links


def _card(product):
    return {"title": product.title, "price": "350", "unit": "грн", "from_label": product.slug == "b"}


class ProductLinksTests(TestCase):
    def setUp(self):
        from social.services.article_post import article_specs

        article_specs.cache_clear()
        self.article = Article.objects.create(title="Стаття", slug="stattia")
        size = Size.objects.create(title="60x100")
        for slug in ("a", "b", "c", "d"):
            p = Product.objects.create(title=f"Килим {slug.upper()}")
            # save() builds the slug from the title: pin a short one.
            ProductAttribute.objects.create(product=p, size=size, price=350, quantity=1)
            Product.admin_objects.filter(pk=p.pk).order_by().update(slug=slug, image=f"photos/{slug}.jpg")
        self.post = SocialPost.objects.create(
            media_kind=SocialPost.MediaKind.PHOTOS,
            article=self.article,
            utm_campaign="blog-stattia",
            status=SocialPost.Status.PUBLISHED,
        )
        self.fb = SocialDelivery.objects.create(
            post=self.post,
            platform=SocialDelivery.Platform.FACEBOOK,
            status=SocialDelivery.Status.PUBLISHED,
            external_id="111_222",
            finished_at=timezone.now(),
        )
        self.specs = mock.patch.object(
            product_links, "_spec_products", return_value={"stattia": ["b", "missing", "a", "c", "d"]}
        )
        self.specs.start()
        self.card = mock.patch("blog.services.product_cards.build_card", side_effect=_card)
        self.card.start()

    def tearDown(self):
        mock.patch.stopall()

    def test_text_lists_slide_products_with_utm_links(self):
        text = product_links.links_comment_text(self.post)
        self.assertTrue(text.startswith("Килими з поста"))
        self.assertIn("Килим B, від 350 грн", text)
        self.assertIn("Килим A, 350 грн", text)
        self.assertIn(
            "/catalog/product/b/?utm_source=facebook&utm_medium=social&utm_campaign=blog-stattia", text
        )
        self.assertNotIn("Килим D", text)  # max 3, like the slide
        self.assertLess(text.index("Килим B"), text.index("Килим A"))

    @staticmethod
    def fake_graph(calls):
        def graph(method, path, params=None, data=None):
            calls.append((method, path))
            if method == "GET":
                subs = [{"target": {"id": f"ph{i}"}} for i in range(1, 7)]
                return {"attachments": {"data": [{"subattachments": {"data": subs}}]}}
            return {"id": f"c-{path.split('/')[0]}"}
        return graph

    def test_comments_on_post_and_rugs_photo_once(self):
        calls = []
        with mock.patch("social.services.meta._graph", side_effect=self.fake_graph(calls)):
            self.assertEqual(product_links.add_links_comment(self.fb), "c-111_222|c-ph2")
            self.assertEqual(product_links.sweep_links_comments(), "")
        self.assertEqual(
            calls, [("POST", "111_222/comments"), ("GET", "111_222"), ("POST", "ph2/comments")]
        )

    def test_old_layout_uses_last_photo(self):
        self.fb.finished_at = product_links.PRODUCTS_SECOND_SINCE - timedelta(hours=1)
        self.fb.save()
        calls = []
        with mock.patch("social.services.meta._graph", side_effect=self.fake_graph(calls)):
            self.assertEqual(product_links.add_links_comment(self.fb), "c-111_222|c-ph6")

    def test_backfills_photo_comment_for_old_marker(self):
        self.fb.links_comment_id = "old1"
        self.fb.save()
        calls = []
        with mock.patch("social.services.meta._graph", side_effect=self.fake_graph(calls)):
            self.assertEqual(product_links.sweep_links_comments(), "fb product comments: 1")
        self.assertEqual(calls, [("GET", "111_222"), ("POST", "ph2/comments")])
        self.fb.refresh_from_db()
        self.assertEqual(self.fb.links_comment_id, "old1|c-ph2")

    @mock.patch("social.services.meta._graph", side_effect=RuntimeError("no perms"))
    def test_failure_marks_dash_and_never_retries(self, graph):
        self.assertEqual(product_links.add_links_comment(self.fb), "-|-")
        self.assertEqual(product_links.sweep_links_comments(), "")
        self.assertEqual(graph.call_count, 2)

    def test_sweep_skips_instagram_old_and_video(self):
        SocialDelivery.objects.create(
            post=self.post, platform=SocialDelivery.Platform.INSTAGRAM,
            status=SocialDelivery.Status.PUBLISHED, external_id="ig1", finished_at=timezone.now(),
        )
        self.fb.finished_at = timezone.now() - timedelta(days=40)
        self.fb.save()
        calls = []
        with mock.patch("social.services.meta._graph", side_effect=self.fake_graph(calls)):
            self.assertEqual(product_links.sweep_links_comments(), "")
            self.assertEqual(calls, [])
            self.fb.finished_at = timezone.now()
            self.fb.save()
            self.assertEqual(product_links.sweep_links_comments(), "fb product comments: 1")

    @mock.patch("social.services.meta._graph")
    def test_no_products_no_comment(self, graph):
        mock.patch.object(product_links, "_spec_products", return_value={}).start()
        self.assertEqual(product_links.add_links_comment(self.fb), "-")
        graph.assert_not_called()

    def test_real_spec_files_load(self):
        mock.patch.stopall()
        from social.services.article_post import article_specs

        article_specs.cache_clear()
        specs = product_links._spec_products()
        self.assertGreater(len(specs), 50)
        self.assertTrue(all(isinstance(v, list) and v for v in specs.values()))
