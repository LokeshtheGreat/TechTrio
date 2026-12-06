"""Atomic single-use submission claims for form idempotency.

Each rendered form receives a fresh random token. The first request that submits
a token inserts a row keyed by its hash; any later request carrying the same
token collides on that primary key and is treated as a retry. The database
serialises the race, so the guarantee holds across separate gunicorn workers and
instances -- no session, cache or timestamp heuristic is involved.
"""
from __future__ import annotations

import hashlib
import secrets

from django.db import IntegrityError, transaction

from core.models import IdempotentSubmission

TOKEN_MIN_LENGTH = 16
TOKEN_MAX_LENGTH = 128


def issue_submission_token() -> str:
    """Return a fresh, unguessable token for one rendered form."""
    return secrets.token_urlsafe(32)


def is_well_formed_submission_token(token) -> bool:
    """Reject missing or malformed tokens before they reach the database."""
    if not isinstance(token, str):
        return False
    candidate = token.strip()
    return (
        TOKEN_MIN_LENGTH <= len(candidate) <= TOKEN_MAX_LENGTH
        and all(ch.isalnum() or ch in '-_' for ch in candidate)
    )


def _token_hash(*, scope: str, actor_id: int, token: str) -> str:
    material = f'{scope}:{actor_id}:{token.strip()}'.encode('utf-8')
    return hashlib.sha256(material).hexdigest()


def claim_submission(*, scope: str, actor, token: str):
    """Attempt to claim a single-use token.

    Returns ``(claim, None)`` for the request that owns the submission, or
    ``(None, existing)`` when another request already consumed the token. A
    failed insert is rolled back to its own savepoint, so the caller stays inside
    a usable transaction and can return the winning record.

    The caller must already be inside ``transaction.atomic()`` so that the claim
    and everything the caller writes for it commit or roll back together.
    """
    token_hash = _token_hash(scope=scope, actor_id=actor.pk, token=token)
    try:
        with transaction.atomic():
            claim = IdempotentSubmission.objects.create(
                token_hash=token_hash,
                scope=scope,
                actor=actor,
            )
    except IntegrityError:
        return None, IdempotentSubmission.objects.filter(pk=token_hash).first()
    return claim, None
