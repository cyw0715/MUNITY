from pydantic import BaseModel, Field
from datetime import datetime


class DelegationBase(BaseModel):
    name: str
    abbreviation: str | None = Field(default=None, max_length=32)


class DelegationCreate(DelegationBase):
    committee_id: int


class DelegationOut(BaseModel):
    id: int
    abbreviation: str | None = None
    name: str
    committee_id: int
    created_at: datetime

    class Config:
        from_attributes = True
