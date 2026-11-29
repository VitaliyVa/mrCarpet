"""Theme landings: /catalog/bezvorsovi-kylymy/ (keyword research 29.11.2026)."""

import importlib
import re
from datetime import datetime, timezone

from django.apps import apps as django_apps
from django.test import TestCase, override_settings

from catalog import topic_landings as tl
from catalog.models import (
    Product,
    ProductAttribute,
    ProductCategory,
    ProductSpecification,
    Size,
    Specification,
    SpecificationValue,
)
from catalog.templatetags.catalog_filters import category_phrase

PATH = "/catalog/bezvorsovi-kylymy/"


@override_settings(SEO_INDEXING_ENABLED=True, SITE_URL="https://mrcarpet24.com")
class FlatRugLandingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        pile = Specification.objects.create(title="Висота ворса")
        flat = SpecificationValue.objects.create(title="Безворсовий", specification=pile)
        fluffy = SpecificationValue.objects.create(title="25 мм", specification=pile)
        size = Size.objects.create(title="0.8х1.5")
        cls.flat_products = []
        for i in range(6):
            p = Product.objects.create(title=f"Килим безворсовий {i}", slug=f"flat-{i}")
            ProductAttribute.objects.create(product=p, size=size, price=500 + i * 100, quantity=2)
            ProductSpecification.objects.create(product=p, specification=pile, spec_value=flat)
            cls.flat_products.append(p)
        shaggy = Product.objects.create(title="Килим пухнастий", slug="shaggy-1")
        ProductAttribute.objects.create(product=shaggy, size=size, price=300, quantity=2)
        ProductSpecification.objects.create(product=shaggy, specification=pile, spec_value=fluffy)

    def test_page_lists_only_flat_rugs(self):
        response = self.client.get(PATH)
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn("Безворсові килими", re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S).group(1))
        self.assertIn("Килим безворсовий 0", html)
        self.assertNotIn("Килим пухнастий", html)
        self.assertIn('<link rel="canonical" href="https://mrcarpet24.com/catalog/bezvorsovi-kylymy/"', html)
        self.assertIn("FAQPage", html)
        self.assertIn("Зараз це 6 моделей, ціни від 500 грн.", html)
        self.assertIn("від 500 грн", re.search(r"<title>(.*?)</title>", html, re.S).group(1))

    def test_in_sitemap(self):
        xml = self.client.get("/sitemap.xml").content.decode()
        self.assertIn("/catalog/bezvorsovi-kylymy/", xml)

    def test_too_few_in_stock_is_404(self):
        ProductAttribute.objects.filter(product=self.flat_products[0]).update(quantity=0)
        self.assertEqual(self.client.get(PATH).status_code, 404)
        self.assertNotIn("/catalog/bezvorsovi-kylymy/", self.client.get("/sitemap.xml").content.decode())

    def test_unknown_theme_404(self):
        self.assertEqual(self.client.get("/catalog/nema-takoi/").status_code, 404)


class DoorMatsTests(TestCase):
    def test_h1_phrase(self):
        self.assertEqual(category_phrase("Під двері"), "Придверні килимки під двері")

    def test_meta_title_migration(self):
        migration = importlib.import_module("catalog.migrations.0054_door_mats_title")
        cat = ProductCategory.objects.create(
            title="Під двері", slug="pid-dveri", meta_title=migration.OLD[1]
        )
        migration.forwards(django_apps, None)
        cat.refresh_from_db()
        self.assertEqual(cat.meta_title, migration.NEW)
        cat.meta_title = "Своя назва"
        cat.save()
        migration.forwards(django_apps, None)
        cat.refresh_from_db()
        self.assertEqual(cat.meta_title, "Своя назва")


class OfficeChairSwapTests(TestCase):
    def test_swap_dates_once(self):
        from blog.models import Article

        migration = importlib.import_module("blog.migrations.0015_office_chair_article_earlier")
        Article.objects.filter(slug__in=[migration.CHAIR, migration.BEDROOM]).delete()
        chair = Article.objects.create(
            title="Крісло", slug=migration.CHAIR, status="published", published_at=migration.CHAIR_OLD
        )
        bed = Article.objects.create(
            title="Спальня", slug=migration.BEDROOM, status="published", published_at=migration.BEDROOM_OLD
        )
        migration.forwards(django_apps, None)
        migration.forwards(django_apps, None)  # second run changes nothing
        chair.refresh_from_db()
        bed.refresh_from_db()
        self.assertEqual(chair.published_at, datetime(2026, 12, 15, 8, 0, tzinfo=timezone.utc))
        self.assertEqual(bed.published_at, datetime(2027, 1, 12, 8, 0, tzinfo=timezone.utc))
