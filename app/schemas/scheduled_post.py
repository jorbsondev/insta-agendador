import uuid
from datetime import datetime

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.database.models import PostStatus


class PostCreate(BaseModel):
    video_id: uuid.UUID
    caption: str = Field(default="", max_length=5000)
    scheduled_at: AwareDatetime | None = Field(default=None, description="Com fuso. Ausente: rascunho.")
    idempotency_key: uuid.UUID | None = None


class PostUpdate(BaseModel):
    caption: str = Field(max_length=5000)
    scheduled_at: AwareDatetime | None


class ReorderIn(BaseModel):
    ids: list[uuid.UUID] = Field(max_length=1000)


class PostOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    video_id: uuid.UUID
    caption: str
    scheduled_at: datetime | None
    status: PostStatus
    attempts: int
    last_error: str | None
    published_media_id: str | None
    permalink: str | None
    published_at: datetime | None
    created_at: datetime
    updated_at: datetime
