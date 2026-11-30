from django.contrib import admin
from .models import WatchTask


@admin.register(WatchTask)
class WatchTaskAdmin(admin.ModelAdmin):
    list_display = ("id", "user_id", "mode", "url", "interval_seconds", "is_active", "last_checked_at")
    list_filter = ("mode", "is_active")
    search_fields = ("url", "selector", "last_value")
    list_editable = ("interval_seconds", "is_active")
