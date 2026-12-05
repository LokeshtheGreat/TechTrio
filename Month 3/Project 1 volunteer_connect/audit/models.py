"""Append-only AuditLog model for VolunteerConnect."""
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


class AuditLogQuerySet(models.QuerySet):
    """QuerySet that enforces application-level append-only immutability."""

    def update(self, **kwargs):
        raise ValidationError('AuditLog entries are append-only and cannot be updated.')

    def delete(self):
        raise ValidationError('AuditLog entries are append-only and cannot be deleted.')


class AuditLogManager(models.Manager):
    """Manager using AuditLogQuerySet to block bulk updates and deletes."""

    def get_queryset(self):
        return AuditLogQuerySet(self.model, using=self._db)


class AuditLog(models.Model):
    """Immutable audit trail entry for state changes, failures, and admin overrides."""

    class Result(models.TextChoices):
        SUCCESS = 'SUCCESS', 'Success'
        FAILURE = 'FAILURE', 'Failure'

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='audit_logs',
    )
    actor_username_snapshot = models.CharField(max_length=150, blank=True)
    actor_role_snapshot = models.CharField(max_length=20, blank=True)
    action = models.CharField(max_length=64)
    entity_type = models.CharField(max_length=64)
    entity_id = models.CharField(max_length=64)
    previous_state = models.JSONField(null=True, blank=True)
    new_state = models.JSONField(null=True, blank=True)
    reason = models.TextField(blank=True)
    result = models.CharField(max_length=20, choices=Result.choices)
    details = models.TextField(blank=True)
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = AuditLogManager()

    class Meta:
        ordering = ['-timestamp', '-id']

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError('AuditLog entries are append-only and cannot be modified.')
        if self.actor_id and not self.actor_username_snapshot:
            self.actor_username_snapshot = (
                self.actor.display_username
                if getattr(self.actor, 'is_deleted', False)
                else self.actor.username
            )
        if self.actor_id and not self.actor_role_snapshot:
            self.actor_role_snapshot = self.actor.role
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('AuditLog entries are append-only and cannot be deleted.')

    def __str__(self) -> str:
        actor_label = self.actor_username_snapshot or 'system'
        return f'[{self.result}] {self.action} on {self.entity_type}:{self.entity_id} by {actor_label}'
