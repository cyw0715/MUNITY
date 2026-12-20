from sqlalchemy import Column, Integer, String, ForeignKey
from datetime import datetime, timezone
from database import Base, UTCDateTime as DateTime


class SpeechRecord(Base):
    __tablename__ = "speech_records"

    id = Column(Integer, primary_key=True, index=True)
    delegation_id = Column(Integer, ForeignKey("delegations.id"), nullable=False)
    committee_id = Column(Integer, ForeignKey("committees.id"), nullable=False)
    motion_id = Column(Integer, ForeignKey("motions.id"), nullable=True)
    main_run = Column(String(36), nullable=True)
    speaker_id = Column(Integer, nullable=True)
    delegate_id = Column(Integer, nullable=True)
    content = Column(String, nullable=True)
    duration = Column(Integer, default=0)  # 发言时长（秒）
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
