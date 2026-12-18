from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import BigInteger, Identity, JSON, Integer
from sqlalchemy.dialects.postgresql import JSONB


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


PKType = BigInteger().with_variant(Integer(), "sqlite")
JSONType = JSON().with_variant(JSONB(), "postgresql")


def pk_identity() -> Identity:
    """Identity generator for PostgreSQL BIGINT PKs."""
    return Identity(always=True)
