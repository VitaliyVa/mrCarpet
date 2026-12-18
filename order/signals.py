from django.db.models.signals import post_save, pre_save
from django.utils import timezone
from django.dispatch import receiver

from .models import Order, PromoCodeRedemption


@receiver(pre_save, sender=Order)
def release_promocode_on_cancel(sender, instance: Order, **kwargs):
    """Скасоване замовлення звільняє слот ліміту промокоду."""
    if not instance.pk:
        return
    try:
        previous = Order.objects.only("status").get(pk=instance.pk)
    except Order.DoesNotExist:
        return
    if (
        previous.status != Order.STATUS_CANCELLED
        and instance.status == Order.STATUS_CANCELLED
    ):
        PromoCodeRedemption.objects.filter(order_id=instance.pk).delete()


@receiver(pre_save, sender=Order)
def stamp_completed_at(sender, instance: Order, **kwargs):
    """
    Record when an order became "Виконано".

    The review invitation counts days from this moment, and `updated` cannot
    serve: it moves on every edit, so correcting a phone number three weeks
    later would push the invitation three weeks further away — forever, if
    anyone kept touching the order.

    Set once. Bouncing the status out of completed and back does not restart
    the clock, because the customer received the rug the first time.
    """
    if not instance.pk:
        if instance.status == Order.STATUS_COMPLETED and not instance.completed_at:
            instance.completed_at = timezone.now()
        return
    try:
        previous = Order.objects.only("status", "completed_at").get(pk=instance.pk)
    except Order.DoesNotExist:
        return
    if (
        instance.status == Order.STATUS_COMPLETED
        and previous.status != Order.STATUS_COMPLETED
        and not previous.completed_at
    ):
        instance.completed_at = timezone.now()


# What the shipping chat card shows besides status and TTN.
SHIPPING_DETAILS = ("name", "surname", "phone", "city", "address", "total_price", "free_shipping")


@receiver(pre_save, sender=Order)
def remember_previous_status(sender, instance: Order, **kwargs):
    """Keep the status before this save for the post_save purchase check."""
    previous = None
    previous_ttn = ""
    previous_payment = None
    details = None
    if instance.pk:
        row = (
            Order.objects.filter(pk=instance.pk)
            .values_list("status", "ttn", "payment_type", *SHIPPING_DETAILS)
            .first()
        )
        if row:
            previous, previous_ttn, previous_payment = row[0], row[1] or "", row[2]
            details = tuple(row[3:])
    instance._status_before_save = previous
    instance._ttn_before_save = previous_ttn
    instance._payment_before_save = previous_payment
    instance._shipping_details_before_save = details


@receiver(post_save, sender=Order)
def send_cod_purchase_on_delivery(sender, instance: Order, created, **kwargs):
    """
    Cash on delivery becomes a GA4 `purchase` once the money is real.

    Checkout sends only `order_placed` for cash orders (project/ga4_mp.py),
    because a parcel nobody picks up is not revenue, and Google Ads bids on
    whatever purchase value it is fed. The real purchase goes out here, on
    the first move into paid / completed, with the GA4 ids stored at checkout
    so the sale stays with the session that brought the buyer.

    Card orders are not touched: the LiqPay callback sends theirs.
    Order.ga4_mp_sent dedupes, so orders already reported at creation (the
    old behaviour, or ADS_COD_PURCHASE_STAGE=order) are never sent twice.
    """
    if created or kwargs.get("raw"):
        return
    if instance.payment_type != Order.PAYMENT_CASH or instance.ga4_mp_sent:
        return

    from project.ga4_ecommerce import cod_purchase_stage, order_purchase_is_due

    if cod_purchase_stage() != "delivery" or not order_purchase_is_due(instance):
        return
    before = getattr(instance, "_status_before_save", None)
    if before == instance.status:
        return

    from project.ga4_mp import enqueue_order_purchase_mp

    enqueue_order_purchase_mp(
        instance.pk,
        client_id=instance.ga4_client_id or None,
        session_id=instance.ga4_session_id or None,
    )


@receiver(post_save, sender=Order)
def move_stock_on_cancel(sender, instance: Order, created, **kwargs):
    """Cancel gives the rugs back to stock; undoing the cancel takes them again."""
    if created or kwargs.get("raw"):
        return
    before = getattr(instance, "_status_before_save", None)
    if before == instance.status:
        return
    from .stock import return_stock, take_stock_again

    try:
        if instance.status == Order.STATUS_CANCELLED:
            return_stock(instance.pk)
        elif before == Order.STATUS_CANCELLED:
            take_stock_again(instance.pk)
    except Exception:  # never block saving the order over stock
        import logging

        logging.getLogger(__name__).exception("stock move failed for order %s", instance.pk)


@receiver(post_save, sender=Order)
def post_paid_to_shipping_chat(sender, instance: Order, created, **kwargs):
    """An order that waited for money (LiqPay, prepay, Rozetka online) goes to
    the shipping chat by itself once a save makes it paid."""
    if created or kwargs.get("raw") or instance.shipping_sent_at:
        return
    if (
        getattr(instance, "_status_before_save", None) == instance.status
        and getattr(instance, "_payment_before_save", None) == instance.payment_type
    ):
        return
    from .bot_shipping import auto_eligible, schedule_auto

    if auto_eligible(instance):
        schedule_auto(instance.pk)


@receiver(post_save, sender=Order)
def sync_shipping_card(sender, instance: Order, created, **kwargs):
    """The card in the shipping chat follows the status and the TTN."""
    if created or kwargs.get("raw") or not instance.shipping_message_id:
        return
    before = getattr(instance, "_status_before_save", None)
    before_ttn = getattr(instance, "_ttn_before_save", "")
    before_details = getattr(instance, "_shipping_details_before_save", None)
    details = tuple(getattr(instance, f) for f in SHIPPING_DETAILS)
    details_changed = before_details is not None and before_details != details
    if before == instance.status and before_ttn == (instance.ttn or "") and not details_changed:
        return
    from .bot_shipping import schedule_sync

    schedule_sync(instance.pk, before, details_changed)


@receiver(post_save, sender=Order)
def email_tracking_number(sender, instance: Order, created, **kwargs):
    """«Посилку відправлено, ТТН ...» once, when a site order is shipped with a TTN."""
    if kwargs.get("raw") or instance.status != Order.STATUS_SHIPPED:
        return
    if instance.shipped_email_sent_at or not (instance.ttn or "").strip():
        return
    before = getattr(instance, "_status_before_save", None)
    before_ttn = getattr(instance, "_ttn_before_save", "")
    if not created and before == Order.STATUS_SHIPPED and before_ttn == instance.ttn:
        return
    from .shipping import enqueue_shipped_email

    enqueue_shipped_email(instance.pk)
