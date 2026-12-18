import random

from django.db import models

from s_content.models import AbstractCreatedUpdated


class Order(AbstractCreatedUpdated):
    STATUS_NEW = "new"
    STATUS_AWAITING_PAYMENT = "awaiting_payment"
    STATUS_PAID = "paid"
    STATUS_SHIPPED = "shipped"
    STATUS_COMPLETED = "completed"
    STATUS_CANCELLED = "cancelled"

    STATUS_CHOICES = (
        (STATUS_NEW, "Нове"),
        (STATUS_AWAITING_PAYMENT, "Очікує оплати"),
        (STATUS_PAID, "Оплачено, комплектується"),
        (STATUS_SHIPPED, "Відправлено"),
        (STATUS_COMPLETED, "Виконано"),
        (STATUS_CANCELLED, "Скасовано"),
    )

    PAYMENT_CASH = "cash"
    PAYMENT_LIQPAY = "liqpay"
    # Paid through the marketplace (card, Rozetka Pay, credit...): the money
    # reaches us from Rozetka, not through our LiqPay.
    PAYMENT_ROZETKA = "rozetka"
    # Rozetka «Передплата на картку продавця» / «Оплата на рахунок продавця»:
    # the buyer pays us directly, so check the money arrived before shipping.
    PAYMENT_PREPAY = "prepay"
    # Online payment on Rozetka (card, Apple/Google Pay, parts): the order
    # arrives before the buyer pays; the poller flips it to PAYMENT_ROZETKA.
    PAYMENT_ROZETKA_UNPAID = "rozetka_unpaid"
    PAYMENT_CHOICES = (
        (PAYMENT_CASH, "Оплата при отриманні"),
        (PAYMENT_LIQPAY, "Онлайн оплата (LiqPay)"),
        (PAYMENT_ROZETKA, "Оплачено на Rozetka"),
        (PAYMENT_PREPAY, "Передоплата продавцю (перевірте, чи прийшли гроші)"),
        (PAYMENT_ROZETKA_UNPAID, "Онлайн на Rozetka: ще НЕ оплачено, не відправляти"),
    )

    SOURCE_SITE = "site"
    SOURCE_ROZETKA = "rozetka"
    SOURCE_CHOICES = (
        (SOURCE_SITE, "Сайт"),
        (SOURCE_ROZETKA, "Rozetka"),
    )

    order_number = models.BigIntegerField(
        verbose_name="Номер замовлення",
        blank=True,
        null=True,
        editable=False,
        db_index=True,
    )
    status = models.CharField(
        verbose_name="Статус замовлення",
        max_length=32,
        choices=STATUS_CHOICES,
        default=STATUS_NEW,
        db_index=True,
    )
    source = models.CharField(
        verbose_name="Джерело",
        max_length=16,
        choices=SOURCE_CHOICES,
        default=SOURCE_SITE,
        db_index=True,
        help_text="Звідки замовлення: наш сайт чи маркетплейс.",
    )
    rozetka_order_id = models.BigIntegerField(
        verbose_name="Номер замовлення на Rozetka",
        null=True,
        blank=True,
        unique=True,
        editable=False,
        help_text="Захист від дубля при імпорті: одне замовлення Rozetka = один запис.",
    )
    rozetka_smart = models.BooleanField(
        verbose_name="Rozetka Smart",
        null=True,
        blank=True,
        editable=False,
        help_text=(
            "Так: у покупця підписка Smart, доставка для нього безкоштовна, "
            "ми доплачуємо Rozetka 12/18/30 грн. Порожньо: не Rozetka або ще невідомо."
        ),
    )
    name = models.CharField(
        verbose_name="Ім'я",
        max_length=512,
    )
    surname = models.CharField(
        verbose_name="Прізвище",
        max_length=512,
    )
    email = models.EmailField(
        verbose_name="Email",
        max_length=254,
        blank=True,
        default="",
    )
    phone = models.CharField(
        verbose_name="Телефон",
        max_length=512,
        blank=True,
        null=True,
    )
    city = models.CharField(
        verbose_name="Місто",
        max_length=255,
        blank=True,
        default="",
        db_index=True,
    )
    address = models.CharField(
        verbose_name="Відділення НП",
        max_length=512,
        blank=True,
        null=True,
        help_text="Назва відділення / поштомату Нової Пошти",
    )
    ttn = models.CharField(
        verbose_name="ТТН",
        max_length=64,
        blank=True,
        default="",
        help_text=(
            "Номер накладної Нової Пошти. Для замовлень з Rozetka обов'язковий "
            "при статусі «Відправлено»: його отримає Rozetka, і далі посилку "
            "вона відстежує сама."
        ),
    )
    message = models.CharField(
        verbose_name="Повідомлення",
        max_length=1024,
        blank=True,
        null=True,
    )
    total_price = models.FloatField(
        verbose_name="Сума",
        blank=True,
        null=True,
        db_index=True,
    )
    payment_type = models.CharField(
        verbose_name="Спосіб оплати",
        max_length=128,
        choices=PAYMENT_CHOICES,
        blank=False,
        null=False,
    )
    promocode = models.ForeignKey(
        verbose_name="Промокод",
        to="catalog.PromoCode",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="orders",
    )
    promocode_code = models.CharField(
        verbose_name="Промокод (код)",
        max_length=115,
        blank=True,
        default="",
        help_text="Знімок коду на момент замовлення (навіть якщо промокод видалять).",
    )
    promocode_discount = models.PositiveIntegerField(
        verbose_name="Промокод (знижка %)",
        blank=True,
        null=True,
        help_text="Знімок знижки % на момент замовлення.",
    )
    free_shipping = models.BooleanField(
        verbose_name="Безкоштовна доставка",
        default=False,
        db_index=True,
        help_text="Доставка за рахунок магазину (поріг на момент оформлення).",
    )
    free_shipping_threshold = models.PositiveIntegerField(
        verbose_name="Поріг безкоштовної доставки (грн)",
        null=True,
        blank=True,
        help_text="Який поріг діяв, коли замовлення отримало безкоштовну доставку.",
    )
    is_test = models.BooleanField(
        verbose_name="Тестове",
        default=False,
        db_index=True,
        help_text=(
            "Замовлення власника чи адміна (браузер з позначкою mrc_internal, "
            "email або телефон працівника, ім'я «тест»). Не йде в GA4 і Google Ads."
        ),
    )
    test_reason = models.CharField(
        verbose_name="Чому тестове", max_length=120, blank=True, default=""
    )
    ga4_mp_sent = models.BooleanField(
        verbose_name="GA4 MP purchase надіслано",
        default=False,
        editable=False,
        help_text="Measurement Protocol purchase already sent (dedupe).",
    )
    completed_at = models.DateTimeField(
        verbose_name="Стало «Виконано»",
        null=True,
        blank=True,
        editable=False,
        help_text=(
            "Момент переходу в статус «Виконано». Окреме поле, бо `updated` "
            "зсувається від будь-якої правки замовлення."
        ),
    )
    review_request_sent_at = models.DateTimeField(
        verbose_name="Прохання про відгук надіслано",
        null=True,
        blank=True,
        editable=False,
        help_text="Порожньо = ще не просили. Один лист на замовлення, не більше.",
    )
    stock_returned = models.BooleanField(
        verbose_name="Залишок повернено на склад",
        default=False,
        editable=False,
        help_text="Після скасування товар повернувся на склад (рівно один раз).",
    )
    shipped_email_sent_at = models.DateTimeField(
        verbose_name="Лист «відправлено» надіслано",
        null=True,
        blank=True,
        editable=False,
    )
    shipping_sent_at = models.DateTimeField(
        verbose_name="Передано в чат відправок",
        null=True,
        blank=True,
        editable=False,
    )
    shipping_message_id = models.BigIntegerField(null=True, blank=True, editable=False)
    # Other bot messages about this order in the shipping chat (TTN prompt,
    # confirmations, label): removed together with the card.
    shipping_extra_ids = models.CharField(max_length=255, blank=True, default="", editable=False)
    np_status_code = models.CharField(
        verbose_name="Нова Пошта: код статусу", max_length=8, blank=True, default="", editable=False
    )
    np_status = models.CharField(
        verbose_name="Нова Пошта: статус посилки", max_length=255, blank=True, default="", editable=False
    )
    np_checked_at = models.DateTimeField(
        verbose_name="Нова Пошта: перевірено", null=True, blank=True, editable=False
    )
    np_arrived_at = models.DateTimeField(
        verbose_name="Посилка прибула у відділення", null=True, blank=True, editable=False
    )
    np_notified = models.CharField(
        verbose_name="Нова Пошта: про що вже повідомили",
        max_length=255,
        blank=True,
        default="",
        editable=False,
        help_text="Ключі подій через кому (arrived, remind, refused, ...), щоб не дублювати.",
    )
    ga4_client_id = models.CharField(
        verbose_name="GA4 client_id",
        max_length=64,
        blank=True,
        default="",
        editable=False,
        help_text=(
            "Значення з куки _ga на момент оформлення. Потрібне, щоб покупка "
            "прив'язалась до сесії, з якої людина прийшла."
        ),
    )
    ga4_session_id = models.CharField(
        verbose_name="GA4 session_id",
        max_length=32,
        blank=True,
        default="",
        editable=False,
        help_text=(
            "Значення з куки _ga_<ID> на момент оформлення. Без нього GA4 "
            "кладе покупку в «Unassigned», а не в джерело, що привело покупця."
        ),
    )
    # Ad click that brought the buyer (project/ad_attribution.py). Kept so a
    # paid order can be uploaded to Google Ads as an offline conversion.
    gclid = models.CharField(
        verbose_name="Google Ads gclid",
        max_length=255,
        blank=True,
        default="",
        editable=False,
        db_index=True,
    )
    gbraid = models.CharField(
        verbose_name="Google Ads gbraid",
        max_length=255,
        blank=True,
        default="",
        editable=False,
    )
    wbraid = models.CharField(
        verbose_name="Google Ads wbraid",
        max_length=255,
        blank=True,
        default="",
        editable=False,
    )
    ad_click_at = models.DateTimeField(
        verbose_name="Час кліку по рекламі",
        null=True,
        blank=True,
        editable=False,
    )
    utm_source = models.CharField(
        verbose_name="utm_source",
        max_length=150,
        blank=True,
        default="",
        editable=False,
    )
    utm_medium = models.CharField(
        verbose_name="utm_medium",
        max_length=150,
        blank=True,
        default="",
        editable=False,
    )
    utm_campaign = models.CharField(
        verbose_name="utm_campaign",
        max_length=150,
        blank=True,
        default="",
        editable=False,
    )

    class Meta:
        verbose_name = "Замовлення"
        verbose_name_plural = "Замовлення"
        ordering = ("-created",)

    def __str__(self):
        number = self.order_number or self.pk or "?"
        customer = f"{self.name} {self.surname}".strip() or "—"
        return f"№{number} — {customer}"

    @property
    def is_marketplace(self) -> bool:
        """Order came from a marketplace, not from the site's own checkout."""
        return self.source != self.SOURCE_SITE

    def can_order(self) -> bool:
        for cart_product in self.cart.cart_products.all():
            if cart_product.product.quantity < cart_product.quantity:
                return False
        return True

    def generate_order_number(self):
        return random.randint(1000000000000, 9999999999999)

    def save(self, *args, **kwargs):
        if not self.order_number:
            self.order_number = self.generate_order_number()
        return super().save(*args, **kwargs)

    @property
    def promocode_label(self) -> str:
        """Текст для адмінки / Telegram / листів."""
        code = (self.promocode_code or "").strip()
        if not code and self.promocode_id:
            code = self.promocode.code
        if not code:
            return ""
        discount = self.promocode_discount
        if discount is None and self.promocode_id:
            discount = self.promocode.discount
        if discount is not None:
            return f"{code} (−{discount}%)"
        return code


class PromoCodeRedemption(AbstractCreatedUpdated):
    """Факт використання промокоду в замовленні (лічильник лімітів)."""

    promocode = models.ForeignKey(
        verbose_name="Промокод",
        to="catalog.PromoCode",
        on_delete=models.CASCADE,
        related_name="redemptions",
    )
    order = models.OneToOneField(
        verbose_name="Замовлення",
        to=Order,
        on_delete=models.CASCADE,
        related_name="promo_redemption",
    )
    user = models.ForeignKey(
        verbose_name="Користувач",
        to="users.CustomUser",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="promo_redemptions",
    )
    email = models.EmailField(
        verbose_name="Email",
        max_length=254,
        blank=True,
        default="",
        db_index=True,
    )

    class Meta:
        verbose_name = "Використання промокоду"
        verbose_name_plural = "Використання промокодів"
        indexes = [
            models.Index(fields=["promocode", "email"]),
        ]

    def __str__(self):
        return f"{self.promocode_id} → order {self.order_id}"
