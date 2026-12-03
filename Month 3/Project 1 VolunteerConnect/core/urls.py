"""URL routing for core dashboards and error pages."""
from django.urls import path

from . import views

app_name = 'core'

urlpatterns = [
    path('', views.home_view, name='home'),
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
    path('access-denied/', views.access_denied_view, name='access_denied'),
]
