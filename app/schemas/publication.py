import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: uuid.UUID
    event: str
    message: str
    metadata: dict[str, Any] = Field(validation_alias="event_metadata")
    created_at: datetime


class ComponentHealth(BaseModel):
    ok: bool
    label: str
    detail: str


class HealthOut(BaseModel):
    database: ComponentHealth
    scheduler: ComponentHealth
    instagram: ComponentHealth
    storage: ComponentHealth
