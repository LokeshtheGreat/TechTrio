"""URL routes for authentication, profile management, and Admin user management."""
from django.urls import path

from . import views

app_name = 'accounts'

urlpatterns = [
    path('login/', views.CustomLoginView.as_view(), name='login'),
    path('login/verify-2fa/', views.two_factor_verify_view, name='two_factor_verify'),
    path('login/verify-2fa/resend/', views.two_factor_resend_view, name='two_factor_resend'),
    path('login/verify-2fa/cancel/', views.two_factor_cancel_view, name='two_factor_cancel'),
    path('logout/', views.CustomLogoutView.as_view(), name='logout'),
    path('register/', views.register_view, name='register'),
    path('oauth/google/login/', views.google_oauth_login_view, name='google_login'),
    path('oauth/google/callback/', views.google_oauth_callback_view, name='google_callback'),
    path(
        'oauth/google/complete-registration/',
        views.google_complete_registration_view,
        name='google_complete_registration',
    ),
    path('verify-email/pending/', views.verification_pending_view, name='verification_pending'),
    path('verify-email/resend/', views.resend_verification_view, name='resend_verification'),
    path('verify-email/confirm/<str:token>/', views.verify_email_view, name='verify_email'),
    path('password-reset/', views.CustomPasswordResetView.as_view(), name='password_reset'),
    path('password-reset/done/', views.CustomPasswordResetDoneView.as_view(), name='password_reset_done'),
    path('reset/<uidb64>/<token>/', views.CustomPasswordResetConfirmView.as_view(), name='password_reset_confirm'),
    path('reset/done/', views.CustomPasswordResetCompleteView.as_view(), name='password_reset_complete'),
    path('profile/', views.profile_view, name='profile'),
    path('profile/set-password/', views.set_password_view, name='set_password'),
    path('profile/delete/', views.account_delete_view, name='account_delete'),
    path('profile/delete/otp/start/', views.account_delete_otp_start_view, name='account_delete_otp_start'),
    path('profile/delete/otp/cancel/', views.account_delete_otp_cancel_view, name='account_delete_otp_cancel'),
    path('account-deleted/', views.account_deleted_view, name='account_deleted'),
    path('profile/security/2fa/enroll/start/', views.two_factor_enroll_start_view, name='two_factor_enroll_start'),
    path('profile/security/2fa/enroll/verify/', views.two_factor_enroll_verify_view, name='two_factor_enroll_verify'),
    path('profile/security/2fa/enroll/resend/', views.two_factor_action_resend_view, {'action_key': 'enroll'}, name='two_factor_enroll_resend'),
    path('profile/security/2fa/enroll/cancel/', views.two_factor_action_cancel_view, {'action_key': 'enroll'}, name='two_factor_enroll_cancel'),
    path('profile/security/2fa/disable/start/', views.two_factor_disable_start_view, name='two_factor_disable_start'),
    path('profile/security/2fa/disable/confirm/', views.two_factor_disable_confirm_view, name='two_factor_disable_confirm'),
    path('profile/security/2fa/disable/resend/', views.two_factor_action_resend_view, {'action_key': 'disable'}, name='two_factor_disable_resend'),
    path('profile/security/2fa/disable/cancel/', views.two_factor_action_cancel_view, {'action_key': 'disable'}, name='two_factor_disable_cancel'),
    path('profile/security/2fa/recovery/start/', views.two_factor_recovery_start_view, name='two_factor_recovery_start'),
    path('profile/security/2fa/recovery/verify/', views.two_factor_recovery_verify_view, name='two_factor_recovery_verify'),
    path('profile/security/2fa/recovery/resend/', views.two_factor_action_resend_view, {'action_key': 'regenerate'}, name='two_factor_recovery_resend'),
    path('profile/security/2fa/recovery/cancel/', views.two_factor_action_cancel_view, {'action_key': 'regenerate'}, name='two_factor_recovery_cancel'),
    path('profile/security/2fa/recovery-codes/', views.two_factor_recovery_codes_view, name='two_factor_recovery_codes'),
    path('profile/security/sessions/<uuid:session_id>/revoke/', views.revoke_session_view, name='session_revoke'),
    path('profile/security/sessions/revoke-others/', views.revoke_other_sessions_view, name='sessions_revoke_others'),
    path('profile/google/connect/', views.google_link_start_view, name='google_link_start'),
    path('profile/google/disconnect/', views.google_disconnect_view, name='google_disconnect'),
    path(
        'profile/google/disconnect/<int:social_id>/',
        views.google_disconnect_view,
        name='google_disconnect_by_id',
    ),
    path('admin-panel/users/', views.admin_user_list_view, name='admin_user_list'),
    path('admin-panel/users/<int:user_id>/', views.admin_user_detail_view, name='admin_user_detail'),
    path(
        'admin-panel/users/<int:user_id>/change-role/',
        views.admin_user_change_role_view,
        name='admin_user_change_role',
    ),
]
