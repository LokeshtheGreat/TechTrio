from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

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


class SignupRequest(StrictSchema):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=1, max_length=150)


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
