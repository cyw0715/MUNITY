from sqlalchemy import Column, Integer, String, Text, JSON, ForeignKey
from datetime import datetime, timezone
from database import Base, UTCDateTime as DateTime


class Update(Base):
    __tablename__ = "updates"

    id = Column(Integer, primary_key=True, index=True)
    committee_id = Column(Integer, ForeignKey("committees.id"), nullable=False)
    sender_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    title = Column(String(200), nullable=False)
    content = Column(Text, nullable=True)
    type = Column(String(20), default="text")  # text / file
    file_path = Column(String(500), nullable=True)
    source_document_id = Column(Integer, nullable=True, index=True)
    withdrawn = Column(Integer, default=0, nullable=False)
    visibility = Column(JSON, default=list)  # 可见代表ID列表，空=全部可见
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
