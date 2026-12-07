"""«В дитячу»: more products and copy that matches them (08.12.2026).

The kids page had 5 products while competitors on «килим у дитячу» show
dozens, so Google saw a thin category. These 8 products already say «у
дитячу / дитячій» in their own descriptions, so they join the category.
Marketplace feeds ignore the new links (project.prom_feed.SITE_ONLY_CATEGORY_LINKS).

Copy facts are from the live site (08.12.2026): Estera MR-452/460/461 are
polyester faux fur 60x110 from 950 грн; oranzhevii 60x100 from 500 грн;
oranzhevo-zhovtii 60x100 and 100x200 from 500 грн; Kolibri tiger 80x150
from 850 грн; 1918/19 oval 50x80 from 250 грн.

Safety (runs on prod during deploy): links are only added (never removed);
texts are replaced only while they still hold the value written by 0049,
so an admin edit wins; missing rows are skipped; errors are caught.
"""

from django.db import migrations

CATEGORY = "v-ditiachu"
PRODUCTS = (
    "kilim-priamokutnii-tigr-kolibri-11122190",
    "kilim-priamokutnii-riznokolorovii-bez-nazvi",
    "kilim-ovalnii-oranzhevii",
    "kilim-ovalnii-oranzhevo-zhovtii",
    "kilim-priamokutnii-buzkovii-estera-mr-452",
    "kilim-priamokutnii-bezhevii-estera-mr-460-beige",
    "kilim-priamokutnii-svitlo-sirii-estera-mr-461-light-grey",
    "kilim-ovalnii-191819",
)

OLD = {
    "meta_title": "Дитячі килими купити: Місто, Пазли, Міккі, від 400 грн",
    "meta_description": (
        "Дитячі килими з дорогами, пазлами і Міккі Маусом: поліпропілен, низький ворс, "
        "розміри від 80x150 до 200x300 см. Ціни від 400 грн. Доставка Новою поштою."
    ),
    "intro": (
        "Дитячі килими з дорогами, пазлами і Міккі Маусом, на яких зручно гратися. "
        "Поліпропілен на джутовій основі, ціни від 400 грн."
    ),
    "body": (
        "<p>Тут килими для дитячої кімнати. Усі з поліпропілену на джутовій основі. "
        "У зеленого Міста, Пазлів і Міккі Мауса низький ворс 4 мм, тож кубики стоять рівно, "
        "а машинки легко їздять.</p><p>Зелений килим Місто з дорогами, будиночками й озером "
        "є в чотирьох розмірах, від 80x150 до 200x300 см. Синє Місто з футбольним полем і "
        "Пазли мають розмір 100x200 см, овальний Міккі Маус 120x200 см. А маленький круглий "
        "килимок Teppich Smile діаметром 67 см можна покласти біля ліжечка. Ціни від 400 грн.</p>"
    ),
}

NEW = {
    "meta_title": "Килими в дитячу кімнату купити в Україні: дитячі килими від 250 грн",
    "meta_description": (
        "Дитячі килими з дорогами, пазлами і Міккі Маусом, яскраві овальні та пухнасті "
        "килимки біля ліжечка. Розміри від 50x80 до 200x300 см, ціни від 250 грн. "
        "Доставка Новою поштою по Україні."
    ),
    "intro": (
        "Килими в дитячу кімнату: з дорогами, пазлами і Міккі Маусом для ігор, яскраві "
        "овальні килимки і пухнасті килимки біля ліжечка. Ціни від 250 грн."
    ),
    "body": (
        "<p>Тут килими для дитячої кімнати. Ігрові килими Місто, Пазли і Міккі Маус "
        "з поліпропілену на джутовій основі. У зеленого Міста, Пазлів і Міккі Мауса низький "
        "ворс 4 мм, тож кубики стоять рівно, а машинки легко їздять.</p><p>Зелений килим Місто "
        "з дорогами, будиночками й озером є в чотирьох розмірах, від 80x150 до 200x300 см. "
        "Синє Місто з футбольним полем і Пазли мають розмір 100x200 см, овальний Міккі Маус "
        "120x200 см. А маленький круглий килимок Teppich Smile діаметром 67 см можна покласти "
        "біля ліжечка.</p><p>Хочеться більше кольору? Є оранжевий і оранжево-жовтий овальні "
        "килимки від 60x100 см і килим з тигром Kolibri 80x150 см. Для теплих ніжок біля "
        "ліжечка підійдуть пухнасті килимки Estera під хутро, 60x110 см: бузковий, бежевий "
        "і світло-сірий. Найменший овальний килимок 50x80 см коштує від 250 грн.</p>"
    ),
}


def forwards(apps, schema_editor):
    Category = apps.get_model("catalog", "ProductCategory")
    Product = apps.get_model("catalog", "Product")
    try:
        cat = Category.objects.filter(slug=CATEGORY).first()
        if cat is None:
            print("\n  [catalog] kids category not found, skipped")
            return
        linked = 0
        for product in Product._base_manager.filter(slug__in=PRODUCTS):
            if not product.categories.filter(pk=cat.pk).exists():
                product.categories.add(cat)
                linked += 1
        changed = []
        body = cat.body or ""
        for field, old in OLD.items():
            value = getattr(cat, field) or ""
            if field == "body":
                # 0049 body continues after these two paragraphs (tips, delivery).
                if body.startswith(old):
                    cat.body = NEW["body"] + body[len(old):]
                    changed.append(field)
            elif value.strip() in ("", old):
                setattr(cat, field, NEW[field])
                changed.append(field)
        if changed:
            cat.save(update_fields=changed)
    except Exception as exc:  # pragma: no cover - defensive
        print(f"\n  [catalog] kids category update skipped: {exc}")
        return
    print(f"\n  [catalog] kids category: +{linked} products, texts {changed}")


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0054_door_mats_title"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
