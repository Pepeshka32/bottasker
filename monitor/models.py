from django.db import models


class WatchTask(models.Model):
    class Mode(models.TextChoices):
        HTML = "html", "HTML (aiohttp + BeautifulSoup)"
        JSON = "json", "REST API (JSON)"
        PLAYWRIGHT = "playwright", "JS / SPA (Playwright)"

    user_id = models.BigIntegerField(db_index=True)
    url = models.URLField(max_length=1000)
    mode = models.CharField(max_length=20, choices=Mode.choices, default=Mode.HTML)
    selector = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="CSS-селектор или путь в JSON (например: h1, .price, data.rate.USD)",
    )
    interval_seconds = models.PositiveIntegerField(default=60)
    last_value = models.TextField(blank=True, default="")
    last_checked_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Задача мониторинга"
        verbose_name_plural = "Задачи мониторинга"

    def __str__(self) -> str:
        return f"#{self.pk} [{self.mode}] {self.url}"
