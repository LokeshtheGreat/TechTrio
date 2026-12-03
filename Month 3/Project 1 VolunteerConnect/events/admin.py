from django.contrib import admin

from core.locks import MaintenanceLockedAdminMixin

from .models import Announcement, Event, EventRegistration, Zone


@admin.register(Event)
class EventAdmin(MaintenanceLockedAdminMixin, admin.ModelAdmin):
    list_display = ('title', 'location', 'start_date', 'end_date', 'status', 'organizer')
    list_filter = ('status', 'start_date')


@admin.register(Zone)
class ZoneAdmin(MaintenanceLockedAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'event', 'zone_lead', 'created_by')
    list_filter = ('event',)


@admin.register(Announcement)
class AnnouncementAdmin(MaintenanceLockedAdminMixin, admin.ModelAdmin):
    list_display = ('title', 'event', 'priority', 'is_system_generated', 'is_active', 'created_at')
    list_filter = ('priority', 'is_system_generated', 'is_active')


@admin.register(EventRegistration)
class EventRegistrationAdmin(MaintenanceLockedAdminMixin, admin.ModelAdmin):
    list_display = ('event', 'volunteer', 'status', 'reviewed_by', 'reviewed_at', 'created_at')
    list_filter = ('status', 'event')
