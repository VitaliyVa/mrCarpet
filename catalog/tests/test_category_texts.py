"""Category page copy: shown on page 1 only; data migration never overwrites admin edits."""

import importlib

from django.apps import apps as django_apps
from django.test import TestCase

from catalog.models import ProductCategory

mig = importlib.import_module("catalog.migrations.0049_fill_category_texts_2026_11")


class CategoryTextMigrationTests(TestCase):
    def test_fills_empty_fields_and_old_meta_only(self):
        c = ProductCategory.objects.create(
            title="Турецькі", slug="turetski", meta_title="Турецькі килими купити в Україні"
        )
        mine = ProductCategory.objects.create(
            title="Українські", slug="ukrayinski", intro="Свій текст", meta_title="Мій заголовок"
        )
        mig.forwards(django_apps, None)
        mig.forwards(django_apps, None)
        c.refresh_from_db(); mine.refresh_from_db()
        self.assertTrue(c.intro and c.body and len(c.faq) == 3)
        self.assertNotEqual(c.meta_title, "Турецькі килими купити в Україні")
        self.assertEqual(mine.intro, "Свій текст")
        self.assertEqual(mine.meta_title, "Мій заголовок")
        self.assertTrue(mine.body)
        for text in (c.intro, c.body, c.meta_title, c.meta_description):
            self.assertNotIn("—", text)
            self.assertNotIn("–", text)


class CategoryTextTemplateTests(TestCase):
    def setUp(self):
        self.cat = ProductCategory.objects.create(
            title="Турецькі", slug="turetski", intro="Вступ про турецькі",
            body="<p>Текст про турецькі килими</p>", faq=[{"q": "Питання тест?", "a": "Відповідь тест."}],
        )

    def test_page_one_shows_intro_body_and_faq(self):
        html = self.client.get(self.cat.get_absolute_url()).content.decode()
        self.assertIn("Вступ про турецькі", html)
        self.assertIn("Текст про турецькі килими", html)
        self.assertIn("Питання тест?", html)


kids_mig = importlib.import_module("catalog.migrations.0055_kids_category_more_products")


class KidsCategoryMigrationTests(TestCase):
    def setUp(self):
        from catalog.models import Product

        self.cat = ProductCategory.objects.create(title="В дитячу", slug="v-ditiachu")
        self.tiger = Product.objects.create(title="Тигр", slug=kids_mig.PRODUCTS[0])
        self.other = Product.objects.create(title="Інший", slug="kilim-inshii")

    def test_links_products_and_swaps_0049_texts_once(self):
        mig.forwards(django_apps, None)  # the 0049 copy, as on prod
        self.cat.refresh_from_db()
        tail = self.cat.body[len(kids_mig.OLD["body"]):]
        self.assertTrue(tail)  # tips + delivery that follow
        kids_mig.forwards(django_apps, None)
        kids_mig.forwards(django_apps, None)
        self.cat.refresh_from_db()
        self.assertIn(self.cat, self.tiger.categories.all())
        self.assertNotIn(self.cat, self.other.categories.all())
        self.assertEqual(self.cat.meta_title, kids_mig.NEW["meta_title"])
        self.assertEqual(self.cat.meta_description, kids_mig.NEW["meta_description"])
        self.assertEqual(self.cat.intro, kids_mig.NEW["intro"])
        self.assertEqual(self.cat.body, kids_mig.NEW["body"] + tail)
        self.assertEqual(self.cat.body.count("Estera"), 1)
        for text in kids_mig.NEW.values():
            self.assertNotIn("—", text)
            self.assertNotIn("–", text)

    def test_admin_edits_win(self):
        self.cat.meta_title = "Мій заголовок"
        self.cat.intro = "Свій вступ"
        self.cat.body = "<p>Свій текст</p>"
        self.cat.save()
        kids_mig.forwards(django_apps, None)
        self.cat.refresh_from_db()
        self.assertEqual(self.cat.meta_title, "Мій заголовок")
        self.assertEqual(self.cat.intro, "Свій вступ")
        self.assertEqual(self.cat.body, "<p>Свій текст</p>")
        self.assertIn(self.cat, self.tiger.categories.all())


class KidsLinksStayOffMarketplacesTests(TestCase):
    def test_feed_guard_lists_the_same_products(self):
        from project.prom_feed import SITE_ONLY_CATEGORY_LINKS

        self.assertEqual(SITE_ONLY_CATEGORY_LINKS["v-ditiachu"], frozenset(kids_mig.PRODUCTS))
