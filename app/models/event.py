import enum
import uuid
from datetime import datetime
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from app.models.base import Base, TimestampMixin

class SyncStatus(str, enum.Enum):
    PENDING = "pending"  # change saved locally, not push on Google yet 
    SYNCED = "synced"
    FAILED = "failed"  # failed push, retry worker will try again


class Event(TimestampMixin, Base):
    __tablename__ = "events"
    __table_args__ = (
        # this is the local id to google id mapping. 
        UniqueConstraint("account_id", "calendar_id", "google_event_id"),
        CheckConstraint("end_at >= start_at", name="end_after_start"),
        Index("ix_events_account_start", "account_id", "start_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("google_accounts.id", ondelete="CASCADE")
    )
    calendar_id: Mapped[str] = mapped_column(String(255))

    google_event_id: Mapped[str | None] = mapped_column(String(1024))
    google_etag: Mapped[str | None] = mapped_column(String(255))
    google_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    title: Mapped[str] = mapped_column(String(500))
    description: Mapped[str | None] = mapped_column(Text)
    location: Mapped[str | None] = mapped_column(String(1024))
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    timezone: Mapped[str] = mapped_column(String(64))
    is_all_day: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())

    # Google's recurrent list same to same
    recurrence_rules: Mapped[list[str] | None] = mapped_column(JSONB)

    # when this row is a modified/cancelled occurence of a recurring series -> set
    recurring_event_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("events.id", ondelete="CASCADE"), index=True
    )
    original_start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    sync_status: Mapped[SyncStatus] = mapped_column(
        Enum(SyncStatus, name="sync_status", values_callable=lambda e: [m.value for m in e]),
        default=SyncStatus.PENDING,
        server_default=SyncStatus.PENDING.value,
        index=True,
    )
    last_sync_error: Mapped[str | None] = mapped_column(Text)