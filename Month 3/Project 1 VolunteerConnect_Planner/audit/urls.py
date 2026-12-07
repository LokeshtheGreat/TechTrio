"""Read-only URL routes for Platform and Event-Scoped Audit History."""
from django.urls import path

from . import views

app_name = 'audit'

urlpatterns = [
    path('admin-panel/audit-logs/', views.admin_audit_log_list_view, name='admin_audit_log_list'),
    path(
        'organizer/events/<int:event_id>/audit/',
        views.organizer_event_audit_log_list_view,
        name='organizer_event_audit_logs',
    ),
]
