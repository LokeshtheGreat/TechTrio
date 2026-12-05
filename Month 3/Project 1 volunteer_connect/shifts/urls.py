"""URL routes for Organizer/Admin Shift management and Volunteer Shift Discovery/Signup."""
from django.urls import path

from . import views

app_name = 'shifts'

urlpatterns = [
    # Organizer / Admin Shift Management (M3)
    path('organizer/shifts/', views.shift_list_view, name='shift_list'),
    path('organizer/events/<int:event_id>/shifts/create/', views.shift_create_view, name='shift_create'),
    path('organizer/shifts/<int:shift_id>/', views.shift_detail_view, name='shift_detail'),
    path('organizer/shifts/<int:shift_id>/edit/', views.shift_edit_view, name='shift_edit'),
    path('organizer/shifts/<int:shift_id>/publish/', views.shift_publish_view, name='shift_publish'),
    path('organizer/shifts/<int:shift_id>/cancel/', views.shift_cancel_view, name='shift_cancel'),
    path(
        'organizer/shifts/<int:shift_id>/report/review/',
        views.organizer_report_review_view,
        name='organizer_report_review',
    ),
    # Volunteer Discovery, Signup & Schedule (M4) + Tasks (P0)
    path('volunteer/shifts/', views.volunteer_shift_list_view, name='volunteer_shift_list'),
    path('volunteer/shifts/<int:shift_id>/', views.volunteer_shift_detail_view, name='volunteer_shift_detail'),
    path('volunteer/shifts/<int:shift_id>/signup/', views.volunteer_signup_create_view, name='volunteer_signup_create'),
    path('volunteer/schedule/', views.volunteer_schedule_view, name='volunteer_schedule'),
    path(
        'volunteer/notifications/<int:notification_id>/read/',
        views.volunteer_notification_read_view,
        name='volunteer_notification_read',
    ),
    path(
        'volunteer/notifications/read-all/',
        views.volunteer_notifications_read_all_view,
        name='volunteer_notifications_read_all',
    ),
    path('volunteer/signups/<int:signup_id>/withdraw/', views.volunteer_signup_withdraw_view, name='volunteer_signup_withdraw'),
    path('volunteer/signups/<int:signup_id>/cancel/', views.volunteer_signup_cancel_view, name='volunteer_signup_cancel'),
    path('volunteer/tasks/', views.volunteer_task_list_view, name='volunteer_task_list'),
    path('volunteer/tasks/<int:task_id>/', views.volunteer_task_detail_view, name='volunteer_task_detail'),
    path('volunteer/tasks/<int:task_id>/start/', views.volunteer_task_start_view, name='volunteer_task_start'),
    path('volunteer/tasks/<int:task_id>/submit/', views.volunteer_task_submit_view, name='volunteer_task_submit'),
    path('api/live/volunteer/shifts/', views.live_volunteer_shift_list_api, name='live_volunteer_shift_list'),
    path('api/live/my-schedule/', views.live_volunteer_schedule_api, name='live_volunteer_schedule'),
    # Zone Lead Notifications, Request Review, Roster, Attendance, Tasks & Completion Reports
    path('zone-lead/notifications/', views.zone_lead_notifications_view, name='zone_lead_notifications'),
    path(
        'zone-lead/notifications/<int:notification_id>/read/',
        views.zone_lead_notification_read_view,
        name='zone_lead_notification_read',
    ),
    path(
        'zone-lead/notifications/read-all/',
        views.zone_lead_notifications_read_all_view,
        name='zone_lead_notifications_read_all',
    ),
    path('zone-lead/requests/', views.zone_lead_request_list_view, name='zone_lead_request_list'),
    path('zone-lead/shifts/<int:shift_id>/', views.zone_lead_shift_detail_view, name='zone_lead_shift_detail'),
    path(
        'zone-lead/shifts/<int:shift_id>/tasks/create/',
        views.zone_lead_task_create_view,
        name='zone_lead_task_create',
    ),
    path(
        'zone-lead/shifts/<int:shift_id>/report/',
        views.zone_lead_report_submit_view,
        name='zone_lead_report_submit',
    ),
    path('zone-lead/tasks/<int:task_id>/', views.zone_lead_task_detail_view, name='zone_lead_task_detail'),
    path('zone-lead/tasks/<int:task_id>/edit/', views.zone_lead_task_edit_view, name='zone_lead_task_edit'),
    path(
        'zone-lead/tasks/<int:task_id>/verify-direct/',
        views.zone_lead_task_verify_direct_view,
        name='zone_lead_task_verify_direct',
    ),
    path(
        'zone-lead/tasks/<int:task_id>/submissions/<int:submission_id>/approve/',
        views.zone_lead_submission_approve_view,
        name='zone_lead_submission_approve',
    ),
    path(
        'zone-lead/tasks/<int:task_id>/submissions/<int:submission_id>/reject/',
        views.zone_lead_submission_reject_view,
        name='zone_lead_submission_reject',
    ),
    path('zone-lead/requests/<int:signup_id>/', views.zone_lead_signup_detail_view, name='zone_lead_signup_detail'),
    path(
        'zone-lead/requests/<int:signup_id>/approve/',
        views.zone_lead_signup_approve_view,
        name='zone_lead_signup_approve',
    ),
    path(
        'zone-lead/requests/<int:signup_id>/reject/',
        views.zone_lead_signup_reject_view,
        name='zone_lead_signup_reject',
    ),
    path(
        'zone-lead/requests/<int:signup_id>/cancel/',
        views.zone_lead_signup_cancel_view,
        name='zone_lead_signup_cancel',
    ),
    path('zone-lead/attendance/', views.zone_lead_roster_attendance_view, name='zone_lead_attendance_list'),
    path(
        'zone-lead/signups/<int:signup_id>/attendance/',
        views.zone_lead_attendance_record_view,
        name='zone_lead_attendance_record',
    ),
    path('api/live/zone-lead/dashboard/', views.live_zone_lead_dashboard_api, name='live_zone_lead_dashboard'),
    path('api/live/zone-lead/requests/', views.live_zone_lead_request_list_api, name='live_zone_lead_requests'),
    # Admin Global Pending Requests & Emergency Overrides (M5)
    path('admin-panel/signups/pending/', views.admin_pending_requests_view, name='admin_pending_requests'),
    path('admin-panel/signups/<int:signup_id>/', views.admin_signup_detail_view, name='admin_signup_detail'),
    path('admin-panel/signups/<int:signup_id>/approve/', views.admin_signup_approve_view, name='admin_signup_approve'),
    path('admin-panel/signups/<int:signup_id>/reject/', views.admin_signup_reject_view, name='admin_signup_reject'),
    path(
        'admin-panel/signups/<int:signup_id>/cancel/',
        views.admin_signup_cancel_view,
        name='admin_signup_cancel',
    ),
    path(
        'admin-panel/signups/<int:signup_id>/attendance/',
        views.admin_signup_attendance_view,
        name='admin_signup_attendance',
    ),
    path('api/live/admin/signups/pending/', views.live_admin_pending_requests_api, name='live_admin_pending_requests'),
    # Issue #9: shift-specific application restriction reversal / acknowledgement
    path(
        'zone-lead/application-restrictions/<int:restriction_id>/remove/',
        views.zone_lead_remove_application_restriction,
        name='zone_lead_remove_application_restriction',
    ),
    path(
        'admin/application-restrictions/<int:restriction_id>/remove/',
        views.admin_remove_application_restriction,
        name='admin_remove_application_restriction',
    ),
    path(
        'zone-lead/application-restrictions/<int:restriction_id>/acknowledge/',
        views.zone_lead_acknowledge_application_restriction,
        name='zone_lead_acknowledge_application_restriction',
    ),
    path(
        'admin/application-restrictions/<int:restriction_id>/acknowledge/',
        views.admin_acknowledge_application_restriction,
        name='admin_acknowledge_application_restriction',
    ),
]
