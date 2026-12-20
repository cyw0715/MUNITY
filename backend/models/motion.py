from sqlalchemy import Column, Integer, String, Text, ForeignKey
from sqlalchemy.orm import relationship
from datetime import datetime, timezone
from database import Base, UTCDateTime as DateTime


class Motion(Base):
    __tablename__ = "motions"

    id = Column(Integer, primary_key=True, index=True)
    committee_id = Column(Integer, ForeignKey("committees.id"), nullable=False)
    type = Column(String(30), nullable=False)
    topic = Column(String(200), nullable=True)
    unit_duration = Column(Integer, nullable=True)
    total_duration = Column(Integer, nullable=True)
    status = Column(String(20), default="pending")
    proposer_delegation_id = Column(Integer, ForeignKey("delegations.id"), nullable=True)
    proposer_delegate_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    # 计时器服务端状态（持久化基准）
    current_speaker_id = Column(Integer, nullable=True)
    timer_version = Column(Integer, default=0, nullable=False)
    timer_running = Column(Integer, default=0)        # 0/1
    timer_unit_remaining = Column(Integer, default=0)
    timer_total_remaining = Column(Integer, default=0)
    timer_elapsed = Column(Integer, default=0)
    timer_updated_at = Column(DateTime, nullable=True)

    committee = relationship("Committee")
    speakers = relationship("SpeakerEntry", back_populates="motion", cascade="all, delete-orphan")


class SpeakerEntry(Base):
    __tablename__ = "speakers_entries"

    id = Column(Integer, primary_key=True, index=True)
    motion_id = Column(Integer, ForeignKey("motions.id"), nullable=False)
    delegation_id = Column(Integer, ForeignKey("delegations.id"), nullable=False)
    delegate_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    order = Column(Integer, default=0)
    has_spoken = Column(Integer, default=0)
    duration = Column(Integer, default=0)
    content = Column(Text, nullable=True)  # 发言内容记录
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    motion = relationship("Motion", back_populates="speakers")
    delegation = relationship("Delegation")
    delegate = relationship("User")


class MainSpeaker(Base):
    """主发言名单：不依附于动议，每个会场一份。

    与动议发言名单（SpeakerEntry）结构相近，增删/排序逻辑一致；
    但不参与计时与发言记录——没有动议就没有单位时长。
    """
    __tablename__ = "main_speakers"
    content = Column(Text, nullable=True)

    id = Column(Integer, primary_key=True, index=True)
    committee_id = Column(Integer, ForeignKey("committees.id"), nullable=False)
    delegation_id = Column(Integer, ForeignKey("delegations.id"), nullable=False)
    delegate_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    order = Column(Integer, default=0)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    delegation = relationship("Delegation")
    delegate = relationship("User")
