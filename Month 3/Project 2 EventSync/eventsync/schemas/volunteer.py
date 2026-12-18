from __future__ import annotations

from pydantic import Field

from eventsync.schemas.auth import EmailStr, StrictSchema


class InviteVolunteerRequest(StrictSchema):
    email: EmailStr
    target_role: str | None = Field(default=None, min_length=1, max_length=20)


class InviteRoleRequest(StrictSchema):
    email: EmailStr
    target_role: str = Field(min_length=1, max_length=20)


class AcceptInvitationRequest(StrictSchema):
    token: str = Field(min_length=16, max_length=256)


class AssignVolunteerRequest(StrictSchema):
    volunteer_id: int = Field(gt=0)
