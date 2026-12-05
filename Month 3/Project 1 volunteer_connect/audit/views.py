"""Read-only Audit History views for Administrators and Event-owning Organizers."""
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_GET

from accounts.models import User
from audit import selectors
from core.permissions import is_event_organizer, role_required
from events.models import Event


@require_GET
@role_required(User.Role.ADMIN)
def admin_audit_log_list_view(request):
    """Admin-only platform-wide read-only AuditLog explorer with filters and pagination."""
    context = selectors.get_admin_audit_logs_context(request.GET)
    context.update({
        'page_title': 'Platform Audit History',
        'is_admin_explorer': True,
        'reset_url_name': 'audit:admin_audit_log_list',
    })
    return render(request, 'audit/audit_log_list.html', context)


@require_GET
@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def organizer_event_audit_log_list_view(request, event_id: int):
    """Event-scoped read-only AuditLog view strictly for the owning Organizer or Admin."""
    event = get_object_or_404(Event.objects.select_related('organizer'), pk=event_id)
    if not is_event_organizer(request.user, event):
        raise PermissionDenied('You do not have permission to inspect audit history for this event.')

    context = selectors.get_organizer_event_audit_logs_context(event=event, params=request.GET)
    context.update({
        'page_title': f'Audit History: {event.title}',
        'is_admin_explorer': False,
        'reset_url_name': 'audit:organizer_event_audit_logs',
    })
    return render(request, 'audit/audit_log_list.html', context)
