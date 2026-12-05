"""Read-only selectors for the Admin-reviewed account deletion request workflow."""
from django.core.paginator import Paginator
from django.db.models import Case, QuerySet, Value, When

from accounts.models import AccountDeletionRequest, User


def get_pending_deletion_request_for_user(user: User) -> AccountDeletionRequest | None:
    """Return the requester's own pending deletion request, if one exists."""
    if user is None or not getattr(user, 'pk', None):
        return None
    return (
        AccountDeletionRequest.objects.select_related('requester')
        .filter(
            requester_id=user.pk,
            status=AccountDeletionRequest.Status.PENDING,
        )
        .order_by('-requested_at', '-id')
        .first()
    )


def get_user_deletion_request_history(user: User) -> list[AccountDeletionRequest]:
    """Return the requester's own request history (newest first) without other users' data."""
    if user is None or not getattr(user, 'pk', None):
        return []
    return list(
        AccountDeletionRequest.objects.select_related('requester', 'reviewed_by')
        .filter(requester_id=user.pk)
        .order_by('-requested_at', '-id')[:10]
    )


def get_admin_deletion_request_queryset(params) -> tuple[QuerySet, dict]:
    """Return the Admin review queue (pending first) with a status filter and search."""
    status_filter = (params.get('status') or '').strip()
    if status_filter not in AccountDeletionRequest.Status.values:
        status_filter = ''
    search_query = (params.get('q') or '').strip()

    qs = AccountDeletionRequest.objects.select_related('requester', 'reviewed_by')
    if status_filter:
        qs = qs.filter(status=status_filter)
    if search_query:
        qs = qs.filter(
            requester__is_deleted=False,
        ).filter(
            requester__username__icontains=search_query,
        )

    # Pending requests are the actionable rows, so they are listed first.
    qs = qs.order_by(
        Case(
            When(status=AccountDeletionRequest.Status.PENDING, then=Value(0)),
            default=Value(1),
        ),
        '-requested_at',
        '-id',
    )
    paginator = Paginator(qs, 15)
    page_obj = paginator.get_page(params.get('page'))
    return page_obj, {
        'page_obj': page_obj,
        'requests': page_obj.object_list,
        'total_count': paginator.count,
        'status_choices': AccountDeletionRequest.Status.choices,
        'status_filter': status_filter,
        'search_query': search_query,
        'pending_count': AccountDeletionRequest.objects.filter(
            status=AccountDeletionRequest.Status.PENDING
        ).count(),
    }
