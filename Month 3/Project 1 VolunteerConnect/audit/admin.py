from django.contrib import admin

from .models import AuditLog


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ('timestamp', 'action', 'entity_type', 'entity_id', 'actor_username_snapshot', 'result')
    list_filter = ('result', 'entity_type', 'action')
    readonly_fields = (
        'actor',
        'actor_username_snapshot',
        'actor_role_snapshot',
        'action',
        'entity_type',
        'entity_id',
        'previous_state',
        'new_state',
        'reason',
        'result',
        'details',
        'timestamp',
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
