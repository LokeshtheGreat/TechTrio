from __future__ import annotations

from pydantic import Field, model_validator

from eventsync.schemas.auth import AwareDatetime, StrictSchema


class CreateEventRequest(StrictSchema):
    title: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)


class AdminCreateEventRequest(CreateEventRequest):
    organizer_id: int | None = Field(default=None, gt=0)


class UpdateEventRequest(StrictSchema):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    status: str | None = Field(default=None, pattern="^(draft|published|cancelled|completed)$")


class CreateSessionRequest(StrictSchema):
    title: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    venue: str | None = Field(default=None, max_length=200)
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    capacity: int = Field(gt=0, le=100000)
    cancellation_deadline: AwareDatetime

    @model_validator(mode="after")
    def validate_times(self) -> CreateSessionRequest:
        if self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be strictly after starts_at.")
        if self.cancellation_deadline > self.starts_at:
            raise ValueError("cancellation_deadline cannot be after starts_at.")
        return self


class UpdateSessionRequest(StrictSchema):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    venue: str | None = Field(default=None, max_length=200)
    starts_at: AwareDatetime | None = None
    ends_at: AwareDatetime | None = None
    cancellation_deadline: AwareDatetime | None = None
    status: str | None = Field(default=None, pattern="^(scheduled|ongoing|completed|cancelled)$")


class UpdateCapacityRequest(StrictSchema):
    capacity: int = Field(gt=0, le=100000)
