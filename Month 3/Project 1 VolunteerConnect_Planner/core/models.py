"""Core app holds shared utilities, foundational permissions, and shared records."""
from django.conf import settings
from django.db import models


class IdempotentSubmission(models.Model):
    """Durable single-use claim for one rendered form submission.

    The token hash is the primary key, so the first request to submit a token
    inserts the row and every later request carrying the same token conflicts on
    that key. PostgreSQL serialises that conflict for us, which makes the claim
    atomic across separate application workers and instances without relying on
    sessions, caches or timestamp heuristics.

    ``entity_id`` records what the winning submission created (for example a Shift
    id) so a retry can resolve to that record instead of creating a second one.
    Rows are small; they can be pruned by ``created_at`` whenever they are no
    longer needed for retry resolution.
    """

    token_hash = models.CharField(max_length=64, primary_key=True)
    scope = models.CharField(max_length=32)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='idempotent_submissions',
    )
    entity_id = models.PositiveBigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Idempotent submission'
        verbose_name_plural = 'Idempotent submissions'
        indexes = [
            models.Index(fields=['created_at'], name='core_idem_created_idx'),
        ]

    def __str__(self) -> str:
        return f'{self.scope}:{self.token_hash[:12]}'
