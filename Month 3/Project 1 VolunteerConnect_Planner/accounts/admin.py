from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.core.exceptions import PermissionDenied, ValidationError

from accounts.session_services import revoke_all_user_sessions
from core.locks import MaintenanceLockedAdminMixin

from .models import SocialAccount, User


@admin.register(SocialAccount)
class SocialAccountAdmin(MaintenanceLockedAdminMixin, admin.ModelAdmin):
    list_display = ('user', 'provider', 'email', 'email_verified', 'linked_at', 'last_login_at')
    list_filter = ('provider', 'email_verified')
    search_fields = ('user__username', 'user__email', 'email', 'provider_user_id')
    readonly_fields = ('linked_at', 'updated_at', 'last_login_at')


@admin.register(User)
class UserAdmin(MaintenanceLockedAdminMixin, BaseUserAdmin):
    list_display = (
        'safe_username',
        'safe_email',
        'role',
        'is_email_verified',
        'is_legacy_email_exempt',
        'is_active',
        'is_deleted',
        'deleted_at',
        'is_staff',
        'created_at',
    )
    list_filter = (
        'role',
        'is_email_verified',
        'is_legacy_email_exempt',
        'is_active',
        'is_deleted',
        'is_staff',
    )
    fieldsets = BaseUserAdmin.fieldsets + (
        (
            'VolunteerConnect Profile',
            {
                'fields': (
                    'role',
                    'is_email_verified',
                    'email_verified_at',
                    'is_legacy_email_exempt',
                    'is_two_factor_enabled',
                    'two_factor_enabled_at',
                    'phone',
                    'skills_bio',
                    'is_deleted',
                    'deleted_at',
                )
            },
        ),
    )

    @admin.display(description='Username', ordering='username')
    def safe_username(self, obj: User) -> str:
        return obj.display_username

    @admin.display(description='Email', ordering='email')
    def safe_email(self, obj: User) -> str:
        return '—' if obj.is_deleted else obj.email

    def get_readonly_fields(self, request, obj=None):
        base = list(super().get_readonly_fields(request, obj))
        if obj is not None and obj.is_deleted:
            all_fields = [f.name for f in self.model._meta.fields]
            all_fields.extend(['groups', 'user_permissions'])
            return tuple(dict.fromkeys([*base, *all_fields]))
        for protected in ('is_deleted', 'deleted_at'):
            if protected not in base:
                base.append(protected)
        return tuple(base)

    def has_change_permission(self, request, obj=None):
        if obj is not None and obj.is_deleted:
            return False
        return super().has_change_permission(request, obj=obj)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and obj.is_deleted:
            return False
        return super().has_delete_permission(request, obj=obj)

    def delete_queryset(self, request, queryset):
        if queryset.filter(is_deleted=True).exists():
            self.message_user(
                request,
                'Deleted user tombstones cannot be removed or modified through Django Admin.',
                level=messages.ERROR,
            )
            queryset = queryset.filter(is_deleted=False)
        if queryset.exists():
            super().delete_queryset(request, queryset)

    def get_search_results(self, request, queryset, search_term):
        qs, use_distinct = super().get_search_results(request, queryset, search_term)
        if (search_term or '').strip():
            qs = qs.filter(is_deleted=False)
        return qs, use_distinct

    def save_model(self, request, obj, form, change):
        if change and obj.pk:
            db_state = User.objects.filter(pk=obj.pk).values('is_deleted').first()
            if db_state and db_state['is_deleted']:
                raise PermissionDenied('Deleted user tombstones are immutable and cannot be reactivated or modified.')
        if obj.is_deleted and obj.is_active:
            raise ValidationError('A deleted user account cannot be active.')
        super().save_model(request, obj, form, change)
        if not change:
            return
        changed = set(getattr(form, 'changed_data', []) or [])
        if 'is_active' in changed and not obj.is_active:
            revoke_all_user_sessions(user=obj, actor=request.user, reason='account_deactivated')
        elif 'password' in changed:
            revoke_all_user_sessions(user=obj, actor=request.user, reason='admin_password_changed')
        elif 'role' in changed:
            revoke_all_user_sessions(user=obj, actor=request.user, reason='admin_role_changed')
    add_fieldsets = BaseUserAdmin.add_fieldsets + (
        (
            'VolunteerConnect Profile',
            {
                'fields': (
                    'email',
                    'role',
                    'is_email_verified',
                    'is_legacy_email_exempt',
                    'phone',
                    'skills_bio',
                )
            },
        ),
    )
