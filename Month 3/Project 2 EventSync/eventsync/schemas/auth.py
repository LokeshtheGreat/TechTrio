from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _require_tz_aware(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Timestamp must include an explicit timezone offset or 'Z'.")
    return dt


def _validate_email(value: str) -> str:
    cleaned = value.strip().lower()
    if len(cleaned) > 255 or not _EMAIL_RE.match(cleaned):
        raise ValueError("Invalid email address format.")
    return cleaned


AwareDatetime = Annotated[datetime, AfterValidator(_require_tz_aware)]
EmailStr = Annotated[str, AfterValidator(_validate_email)]


class StrictSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def _check_bcrypt_byte_limit(value: str) -> str:
    if len(value.encode("utf-8")) > 72:
        raise ValueError("Password must be 72 UTF-8 bytes or fewer.")
    return value


class SignupRequest(StrictSchema):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=1, max_length=150)
    invitation_token: str | None = Field(default=None, min_length=16, max_length=256)

    @field_validator("password")
    @classmethod
    def _validate_bcrypt_byte_limit(cls, value: str) -> str:
        return _check_bcrypt_byte_limit(value)


class ActivateAccountRequest(StrictSchema):
    token: str = Field(min_length=16, max_length=256)


class ResendActivationRequest(StrictSchema):
    email: EmailStr


class LoginRequest(StrictSchema):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)
    requested_role: str | None = Field(
        default=None,
        pattern="^(participant|volunteer|organizer|admin)$",
    )


class SwitchRoleRequest(StrictSchema):
    role: str = Field(pattern="^(participant|volunteer|organizer|admin)$")


class ForgotPasswordRequest(StrictSchema):
    email: EmailStr


class ResetPasswordRequest(StrictSchema):
    token: str = Field(min_length=16, max_length=256)
    password: str = Field(min_length=8, max_length=128)

    @field_validator("password")
    @classmethod
    def _validate_bcrypt_byte_limit(cls, value: str) -> str:
        return _check_bcrypt_byte_limit(value)
