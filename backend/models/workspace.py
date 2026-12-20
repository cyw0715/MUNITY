"""Committee-scoped chair tools. No audio or credentials are stored here."""
from datetime import datetime, timezone
from sqlalchemy import Boolean, Column, ForeignKey, Integer, String, Text, UniqueConstraint

from database import Base, UTCDateTime


def now():
    return datetime.now(timezone.utc)


class Minute(Base):
    __tablename__ = "chair_minutes"
    id = Column(Integer, primary_key=True)
    committee_id = Column(Integer, ForeignKey("committees.id"), index=True, nullable=False)
    author = Column(String(50), nullable=False)
    topic = Column(String(200), nullable=False)
    speaker = Column(String(150), nullable=False)
    content = Column(Text, nullable=False)
    version = Column(Integer, nullable=False, default=1)
    created_at = Column(UTCDateTime, default=now)
    updated_at = Column(UTCDateTime, default=now, onupdate=now)


class Inquiry(Base):
    __tablename__ = "chair_inquiries"
    id = Column(Integer, primary_key=True)
    committee_id = Column(Integer, ForeignKey("committees.id"), index=True, nullable=False)
    sender = Column(String, nullable=False)
    label = Column(String, nullable=False)
    content = Column(Text, nullable=False)
    response = Column(Text, nullable=False, default="")
    created_at = Column(UTCDateTime, default=now)


class Review(Base):
    __tablename__ = "chair_reviews"
    __table_args__ = (UniqueConstraint("committee_id", "source"),)
    id = Column(Integer, primary_key=True)
    committee_id = Column(Integer, ForeignKey("committees.id"), index=True, nullable=False)
    source = Column(String, nullable=False)
    owner = Column(String)
    urgent = Column(Boolean, default=False, nullable=False)
    decision = Column(String)
    note = Column(Text)
    version = Column(Integer, default=0, nullable=False)
    updated_at = Column(UTCDateTime, default=now, onupdate=now)


def source_key(kind, row):
    # IDs can be reused by SQLite. A revised document always needs a fresh review.
    created = row.created_at.isoformat() if row.created_at else "legacy"
    return f"{kind}:{row.id}:{created}:{getattr(row, 'revision', 1)}"
