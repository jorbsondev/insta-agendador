from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, TimestampMixin, UUIDMixin


class Video(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "videos"
    __table_args__ = (
        CheckConstraint("file_size > 0", name="file_size_positive"),
        Index("ix_videos_library", text("created_at DESC"), postgresql_where=text("deleted_at IS NULL")),
    )

    filename: Mapped[str] = mapped_column(String(255))
    stored_filename: Mapped[str] = mapped_column(String(100), unique=True)
    storage_path: Mapped[str] = mapped_column(String(255))
    thumbnail_path: Mapped[str | None] = mapped_column(String(255))
    mime_type: Mapped[str] = mapped_column(String(50))
    file_size: Mapped[int] = mapped_column(BigInteger)
    duration: Mapped[float]
    width: Mapped[int]
    height: Mapped[int]
    fps: Mapped[float]
    video_codec: Mapped[str] = mapped_column(String(20))
    audio_codec: Mapped[str | None] = mapped_column(String(20))
    # Exclusão lógica: o arquivo é apagado, mas a linha sustenta o histórico.
    deleted_at: Mapped[datetime | None]
