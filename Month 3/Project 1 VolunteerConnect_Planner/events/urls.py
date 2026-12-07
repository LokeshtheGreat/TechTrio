"""URL routes for Event and Zone management and live JSON polling."""
from django.urls import path

from . import views

app_name = 'events'

urlpatterns = [
    path('organizer/events/', views.event_list_view, name='event_list'),
    path('organizer/events/create/', views.event_create_view, name='event_create'),
    path('organizer/events/<int:event_id>/', views.event_detail_view, name='event_detail'),
    path('organizer/events/<int:event_id>/edit/', views.event_edit_view, name='event_edit'),
    path('organizer/events/<int:event_id>/status/', views.event_status_update_view, name='event_status_update'),
    path('organizer/events/<int:event_id>/publish/', views.event_publish_view, name='event_publish'),
    path('organizer/events/<int:event_id>/complete/', views.event_complete_view, name='event_complete'),
    path('organizer/events/<int:event_id>/cancel/', views.event_cancel_view, name='event_cancel'),
    path('organizer/zones/', views.zone_overview_view, name='zone_overview'),
    path('organizer/events/<int:event_id>/zones/', views.zone_list_view, name='zone_list'),
    path('organizer/events/<int:event_id>/zones/create/', views.zone_create_view, name='zone_create'),
    path('organizer/events/<int:event_id>/zones/<int:zone_id>/', views.zone_detail_view, name='zone_detail'),
    path('organizer/events/<int:event_id>/zones/<int:zone_id>/edit/', views.zone_edit_view, name='zone_edit'),
    path('admin-panel/zone-leads/', views.admin_zone_lead_list_view, name='admin_zone_lead_list'),
    path('zones/<int:zone_id>/assign-lead/', views.zone_assign_lead_view, name='zone_assign_lead'),
    # Published Events discovery (Shift Signup is the sole participation mechanism)
    path('volunteer/events/', views.volunteer_event_list_view, name='volunteer_event_list'),
    # Announcements Feed & Management (Phase 2)
    path('announcements/', views.volunteer_announcements_view, name='volunteer_announcements'),
    path(
        'zone-lead/announcements/',
        views.zone_lead_announcements_view,
        name='zone_lead_announcements',
    ),
    path('organizer/announcements/', views.organizer_announcement_list_view, name='organizer_announcement_list'),
    path('organizer/announcements/create/', views.organizer_announcement_create_view, name='organizer_announcement_create'),
    path(
        'organizer/announcements/<int:announcement_id>/edit/',
        views.organizer_announcement_edit_view,
        name='organizer_announcement_edit',
    ),
    path(
        'organizer/announcements/<int:announcement_id>/deactivate/',
        views.organizer_announcement_deactivate_view,
        name='organizer_announcement_deactivate',
    ),
    path('admin-panel/announcements/', views.admin_announcement_list_view, name='admin_announcement_list'),
    path('admin-panel/announcements/create/', views.admin_announcement_create_view, name='admin_announcement_create'),
    path(
        'admin-panel/announcements/<int:announcement_id>/edit/',
        views.admin_announcement_edit_view,
        name='admin_announcement_edit',
    ),
    path(
        'admin-panel/announcements/<int:announcement_id>/deactivate/',
        views.admin_announcement_deactivate_view,
        name='admin_announcement_deactivate',
    ),
    # Live AJAX polling JSON endpoints
    path('api/live/events/', views.live_event_list_api, name='live_event_list'),
    path('api/live/zones/', views.live_zone_overview_api, name='live_zone_overview'),
    path('api/live/events/<int:event_id>/zones/', views.live_event_zones_api, name='live_event_zones'),
]
