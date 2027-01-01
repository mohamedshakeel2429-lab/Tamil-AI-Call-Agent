from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


Language = Literal["ta", "tanglish", "en", "unknown"]


class CallStart(BaseModel):
    caller_number: str | None = Field(default=None, max_length=32)
    source: str = Field(default="manual", max_length=32)


class CallComplete(BaseModel):
    transcript: str = Field(min_length=1, max_length=100_000)
    language: Language = "unknown"
    duration_seconds: int | None = Field(default=None, ge=0)


class CallReport(BaseModel):
    id: UUID
    caller_number: str | None
    source: str
    status: Literal["started", "completed"]
    language: Language
    transcript: str | None
    summary: str | None
    duration_seconds: int | None
    created_at: datetime
    completed_at: datetime | None

