"""System-wide PostgreSQL maintenance lock coordination helpers.

Global lock hierarchy across VolunteerConnect services:
    SystemMaintenanceAdvisoryLock -> Event -> Zone -> User -> Shift -> Signup
    -> ShiftTask -> TaskSubmission -> ShiftCompletionReport -> Notification.

Operational write services acquire the SHARED transaction-scoped advisory lock
as their first statement inside ``transaction.atomic()``. System reset services
acquire the EXCLUSIVE transaction-scoped advisory lock before locking or
deleting any rows. PostgreSQL releases transaction-scoped advisory locks
automatically on commit, rollback, or connection drop.
"""
from contextlib import contextmanager

from django.db import connections, transaction

MAINTENANCE_LOCK_KEY = 847291035


def _get_connection(using: str | None = None):
    return connections[using or 'default']


def acquire_maintenance_shared_lock(*, using: str | None = None) -> None:
    """Acquire shared maintenance advisory lock for normal operational writes."""
    conn = _get_connection(using)
    if not conn.in_atomic_block:
        raise RuntimeError('Maintenance lock must be acquired inside an atomic transaction.')
    if conn.vendor == 'postgresql':
        with conn.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_xact_lock_shared(%s)', [MAINTENANCE_LOCK_KEY])


def acquire_maintenance_exclusive_lock(*, using: str | None = None) -> None:
    """Acquire exclusive maintenance advisory lock for system reset operations."""
    conn = _get_connection(using)
    if not conn.in_atomic_block:
        raise RuntimeError('Maintenance exclusive lock must be acquired inside an atomic transaction.')
    if conn.vendor == 'postgresql':
        with conn.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_xact_lock(%s)', [MAINTENANCE_LOCK_KEY])


@contextmanager
def maintenance_write_transaction(*, using: str | None = None):
    """Run an operational write inside transaction.atomic() under the shared lock."""
    with transaction.atomic(using=using):
        acquire_maintenance_shared_lock(using=using)
        yield


class MaintenanceLockedAdminMixin:
    """Ensure Django /admin/ POST mutations acquire the shared maintenance lock first."""

    def changeform_view(self, request, object_id=None, form_url='', extra_context=None):
        if request.method == 'POST':
            with maintenance_write_transaction():
                return super().changeform_view(request, object_id, form_url, extra_context)
        return super().changeform_view(request, object_id, form_url, extra_context)

    def delete_view(self, request, object_id, extra_context=None):
        if request.method == 'POST':
            with maintenance_write_transaction():
                return super().delete_view(request, object_id, extra_context)
        return super().delete_view(request, object_id, extra_context)

    def changelist_view(self, request, extra_context=None):
        if request.method == 'POST':
            with maintenance_write_transaction():
                return super().changelist_view(request, extra_context)
        return super().changelist_view(request, extra_context)
