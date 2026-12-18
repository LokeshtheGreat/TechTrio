from __future__ import annotations

import hashlib
import hmac
import secrets

import bcrypt
from flask import current_app, request, session


def hash_password(plain_password: str) -> str:
    """Hash a password with bcrypt."""
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(plain_password.encode("utf-8"), salt).decode("utf-8")


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored bcrypt hash."""
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


def generate_opaque_token() -> str:
    """Generate a high-entropy URL-safe bearer token."""
    return secrets.token_urlsafe(32)


def hash_token(raw_token: str) -> str:
    """Return lowercase 64-char SHA-256 hex digest of a raw token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_registration_code() -> str:
    """Generate a persistent human-readable booking reference."""
    return f"REG-{secrets.token_hex(6).upper()}"


def ensure_csrf_token() -> str:
    """Return the session-bound CSRF token, creating one if absent."""
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def validate_csrf_request() -> bool:
    """Validate X-CSRF-Token header against session CSRF token."""
    if not current_app.config.get("CSRF_ENFORCED", True):
        return True
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return True
    expected = session.get("_csrf_token")
    provided = request.headers.get(current_app.config.get("CSRF_HEADER_NAME", "X-CSRF-Token"))
    if not expected or not provided:
        return False
    return hmac.compare_digest(expected, provided)
