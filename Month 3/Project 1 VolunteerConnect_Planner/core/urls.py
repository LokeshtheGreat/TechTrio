"""URL routing for core dashboards and error pages."""
from django.urls import path

from . import views

app_name = 'core'

urlpatterns = [
    path('', views.home_view, name='home'),
    # Database-independent platform health probe (no trailing slash on purpose so
    # monitoring never receives an APPEND_SLASH redirect).
    path('healthz', views.healthz_view, name='healthz'),
    path('dashboard/', views.dashboard_router_view, name='dashboard'),
    path('admin-panel/dashboard/', views.admin_dashboard_view, name='admin_dashboard'),
    path('admin-panel/system/data-reset/', views.admin_data_reset_overview_view, name='admin_data_reset'),
    path(
        'admin-panel/system/data-reset/operational/',
        views.admin_operational_reset_confirm_view,
        name='admin_operational_reset',
    ),
    path(
        'admin-panel/system/data-reset/complete/',
        views.admin_complete_reset_confirm_view,
        name='admin_complete_reset',
    ),
    path('organizer/dashboard/', views.organizer_dashboard_view, name='organizer_dashboard'),
    path('zone-lead/dashboard/', views.zone_lead_dashboard_view, name='zone_lead_dashboard'),
    path('volunteer/dashboard/', views.volunteer_dashboard_view, name='volunteer_dashboard'),
    path('notifications/', views.notification_centre_view, name='notification_centre'),
    path('notifications/<int:notification_id>/open/', views.notification_open_view, name='notification_open'),
    path('notifications/<int:notification_id>/read/', views.notification_mark_read_view, name='notification_mark_read'),
    path('notifications/read-all/', views.notification_mark_all_read_view, name='notification_mark_all_read'),
    path('api/live/notifications/', views.live_notifications_summary_api, name='live_notifications_summary'),
    path('access-denied/', views.access_denied_view, name='access_denied'),
]
