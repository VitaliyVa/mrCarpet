"""Manual (admin-composed) social posts, their images, deliveries and replies."""

from __future__ import annotations

from django.db import models
from django.utils import timezone

from s_content.models import AbstractCreatedUpdated


class SocialPost(AbstractCreatedUpdated):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        #: Waiting for scheduled_at. Separate from QUEUED on purpose:
        #: social_publish_worker publishes every QUEUED post at once.
        SCHEDULED = "scheduled", "Scheduled"
        QUEUED = "queued", "Queued"
        PUBLISHING = "publishing", "Publishing"
        PUBLISHED = "published", "Published"
        PARTIAL = "partial", "Partial success"
        FAILED = "failed", "Failed"

    class MediaKind(models.TextChoices):
        VIDEO = "video", "Video"
        PHOTOS = "photos", "Photo gallery"

    product = models.ForeignKey(
        "catalog.Product",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="social_posts",
    )
    media_kind = models.CharField(
        max_length=16,
        choices=MediaKind.choices,
        default=MediaKind.VIDEO,
        db_index=True,
        help_text="video → Reels/FB/TT video; photos → IG/FB/TT photo carousel.",
    )
    video = models.FileField(
        upload_to="social/videos/%Y/%m/",
        blank=True,
        help_text="MP4, бажано 9:16, 5–90 с для Reels.",
    )
    cover = models.ImageField(
        upload_to="social/covers/%Y/%m/",
        blank=True,
    )
    caption = models.TextField(
        blank=True,
        help_text="Базовий підпис (fallback для всіх платформ).",
    )
    caption_ig = models.TextField(blank=True)
    caption_fb = models.TextField(blank=True)
    caption_tt = models.TextField(blank=True)
    promo_code = models.CharField(max_length=64, blank=True, default="")
    utm_campaign = models.CharField(max_length=64, blank=True, default="social")

    target_instagram = models.BooleanField(default=True)
    target_facebook = models.BooleanField(default=True)
    target_tiktok = models.BooleanField(default=False)

    # TikTok compliance (audit-ready UI)
    tt_privacy_level = models.CharField(
        max_length=32,
        blank=True,
        default="",
        help_text="Обери явно: PUBLIC_TO_EVERYONE / MUTUAL_FOLLOW_FRIENDS / SELF_ONLY. Без default.",
    )
    tt_allow_comment = models.BooleanField(default=True)
    tt_allow_duet = models.BooleanField(default=False)
    tt_allow_stitch = models.BooleanField(default=False)
    tt_commercial_disclosure = models.BooleanField(
        default=False,
        help_text="Your brand / branded content disclosure (TikTok).",
    )
    tt_music_usage_confirmed = models.BooleanField(
        default=False,
        help_text="Підтвердження music usage перед публікацією в TikTok.",
    )

    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.DRAFT,
        db_index=True,
    )
    ai_generated = models.BooleanField(default=False)
    ai_prompt = models.TextField(blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)

    scheduled_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text=(
            "Коли опублікувати (статус Scheduled). Планувальник перевіряє "
            "кожні 5 хв. Час у формі за UTC."
        ),
    )
    article = models.ForeignKey(
        "blog.Article",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="social_posts",
        help_text=(
            "Анонс статті. Пост не вийде, поки сама стаття не стане "
            "публічною, і веде на неї з UTM."
        ),
    )

    class Meta:
        ordering = ("-created",)
        verbose_name = "Social post"
        verbose_name_plural = "Social posts"

    def __str__(self) -> str:
        if self.product_id:
            label = self.product.title
        elif self.article_id:
            label = self.article.title
        else:
            label = f"#{self.pk}"
        return f"SocialPost {self.pk}: {label} [{self.status}]"

    def caption_for(self, platform: str) -> str:
        mapping = {
            "instagram": self.caption_ig,
            "facebook": self.caption_fb,
            "tiktok": self.caption_tt,
        }
        specific = (mapping.get(platform) or "").strip()
        return specific or (self.caption or "").strip()

    def product_url(self) -> str:
        from social.services.media_urls import product_share_url

        return product_share_url(self)

    def ordered_images(self):
        return self.images.order_by("sort_order", "id")


class SocialPostImage(AbstractCreatedUpdated):
    post = models.ForeignKey(
        SocialPost,
        on_delete=models.CASCADE,
        related_name="images",
    )
    image = models.ImageField(upload_to="social/images/%Y/%m/")
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ("sort_order", "id")
        verbose_name = "Social post image"
        verbose_name_plural = "Social post images"

    def __str__(self) -> str:
        return f"SocialPostImage {self.pk} post={self.post_id} #{self.sort_order}"


class SocialDelivery(AbstractCreatedUpdated):
    class Platform(models.TextChoices):
        INSTAGRAM = "instagram", "Instagram"
        FACEBOOK = "facebook", "Facebook"
        TIKTOK = "tiktok", "TikTok"

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        UPLOADING = "uploading", "Uploading"
        PUBLISHED = "published", "Published"
        PUBLISHED_PRIVATE = "published_private", "Published (private/self-only)"
        FAILED = "failed", "Failed"
        SKIPPED = "skipped", "Skipped"

    post = models.ForeignKey(
        SocialPost,
        on_delete=models.CASCADE,
        related_name="deliveries",
    )
    platform = models.CharField(max_length=16, choices=Platform.choices)
    status = models.CharField(
        max_length=32,
        choices=Status.choices,
        default=Status.QUEUED,
        db_index=True,
    )
    external_id = models.CharField(max_length=128, blank=True, default="")
    external_url = models.URLField(blank=True, default="")
    error = models.TextField(blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    finished_at = models.DateTimeField(null=True, blank=True)
    links_comment_id = models.CharField(
        "Коментар з посиланнями на килими",
        max_length=128,
        blank=True,
        default="",
        help_text="ID коментаря сторінки з посиланнями на килими з поста; «-» = нема що додати або не вдалося.",
    )

    class Meta:
        ordering = ("-created",)
        unique_together = (("post", "platform"),)
        verbose_name = "Social delivery"
        verbose_name_plural = "Social deliveries"

    def __str__(self) -> str:
        return f"{self.platform} [{self.status}] post={self.post_id}"

    def mark(self, status: str, *, error: str = "", external_id: str = "", external_url: str = ""):
        self.status = status
        self.attempts = (self.attempts or 0) + 1
        if error:
            self.error = error[:4000]
        if external_id:
            self.external_id = external_id
        if external_url:
            self.external_url = external_url
        if status in (
            self.Status.PUBLISHED,
            self.Status.PUBLISHED_PRIVATE,
            self.Status.FAILED,
            self.Status.SKIPPED,
        ):
            self.finished_at = timezone.now()
        self.save(
            update_fields=[
                "status",
                "attempts",
                "error",
                "external_id",
                "external_url",
                "finished_at",
                "updated",
            ]
        )


class SocialCommentReply(AbstractCreatedUpdated):
    """HITL-відповідь на комент із соцмережі через сімейний чат.

    Життєвий цикл: mirrored (алерт у staff topic) → awaiting_confirm
    (оператор reply-нув, LLM згенерував чернетку) → sent / cancelled / failed.
    """

    class Status(models.TextChoices):
        MIRRORED = "mirrored", "Mirrored to staff"
        AWAITING = "awaiting_confirm", "Awaiting confirm"
        SENDING = "sending", "Sending"
        SENT = "sent", "Sent"
        CANCELLED = "cancelled", "Cancelled"
        FAILED = "failed", "Failed"

    platform = models.CharField(max_length=16, db_index=True)
    # IG/FB: id коментаря в Graph; TG: пусто (використовуються tg_* поля)
    external_comment_id = models.CharField(max_length=128, blank=True, default="")
    tg_chat_id = models.CharField(max_length=64, blank=True, default="")
    tg_message_id = models.CharField(max_length=64, blank=True, default="")

    comment_text = models.TextField(blank=True)
    author_name = models.CharField(max_length=256, blank=True, default="")
    post_url = models.URLField(blank=True, default="")

    # Де лежить копія в сімейній групі (ключ матчингу reply оператора)
    alert_chat_id = models.CharField(max_length=64, db_index=True)
    alert_message_id = models.CharField(max_length=64, db_index=True)

    raw_operator_text = models.TextField(blank=True)
    draft_text = models.TextField(blank=True)
    draft_message_id = models.CharField(max_length=64, blank=True, default="")
    drafted_by_tg_user = models.CharField(max_length=64, blank=True, default="")
    # Дедуп ретраїв Telegram: останнє оброблене повідомлення оператора
    last_operator_message_id = models.CharField(
        max_length=64, blank=True, default=""
    )

    status = models.CharField(
        max_length=32,
        choices=Status.choices,
        default=Status.MIRRORED,
        db_index=True,
    )
    sent_external_id = models.CharField(max_length=128, blank=True, default="")
    error = models.TextField(blank=True)

    class Meta:
        ordering = ("-created",)
        verbose_name = "Social comment reply"
        verbose_name_plural = "Social comment replies"

    def __str__(self) -> str:
        return f"{self.platform} reply #{self.pk} [{self.status}]"


class SocialAiGenerationLog(models.Model):
    """Daily budget tracking for Wan I2V."""

    day = models.DateField(db_index=True)
    count = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = (("day",),)

    @classmethod
    def increment_today(cls) -> int:
        today = timezone.localdate()
        obj, _ = cls.objects.get_or_create(day=today, defaults={"count": 0})
        obj.count = (obj.count or 0) + 1
        obj.save(update_fields=["count"])
        return obj.count

    @classmethod
    def today_count(cls) -> int:
        today = timezone.localdate()
        obj = cls.objects.filter(day=today).first()
        return int(obj.count) if obj else 0
