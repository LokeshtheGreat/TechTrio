from __future__ import annotations

from pydantic import Field

from eventsync.schemas.auth import StrictSchema


class CheckinSubmitRequest(StrictSchema):
    token: str = Field(min_length=16, max_length=256)


class SubmitCorrectionRequest(StrictSchema):
    registration_id: int = Field(gt=0)
    correction_type: str = Field(pattern="^(mark_present|mark_absent)$")
    target_checkin_id: int | None = Field(default=None, gt=0)
    reason: str = Field(min_length=1, max_length=2000)


class ReviewCorrectionRequest(StrictSchema):
    review_note: str | None = Field(default=None, max_length=2000)


class DirectCorrectionRequest(StrictSchema):
    registration_id: int = Field(gt=0)
    correction_type: str = Field(pattern="^(mark_present|mark_absent)$")
    target_checkin_id: int | None = Field(default=None, gt=0)
    reason: str = Field(min_length=1, max_length=2000)
