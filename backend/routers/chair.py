"""Chair operations are scoped to the current staff committee."""
from typing import Optional
from uuid import UUID
from functools import lru_cache

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from database import get_db
from models import Committee, Delegation, Minute, Motion, SpeechRecord, SpeakerEntry, User
from models.motion import MainSpeaker
from routers.staff import get_staff_committee, get_rollcall, _ensure_no_active_motion
from services import require_feature, require_role
from services.websocket_manager import ws_manager

router = APIRouter(prefix="/api/staff", tags=["主席工作台"])
staff = require_role("staff")


def check_room(user, expected):
    if get_staff_committee(user) != expected:
        raise HTTPException(409, "当前会场已经切换，请刷新后重试")


@lru_cache(maxsize=2048)
def aliases(name):
    from pypinyin import lazy_pinyin
    parts = lazy_pinyin(name or "", errors=lambda s: s.split())
    return " ".join(("".join(parts), "".join(p[0] for p in parts if p)))


class Alias(BaseModel):
    abbreviation: str = Field(max_length=32)


@router.put("/delegations/{group_id}/abbreviation")
def set_abbreviation(group_id: int, data: Alias, user: User = Depends(staff), db: Session = Depends(get_db)):
    group = db.query(Delegation).filter_by(id=group_id, committee_id=get_staff_committee(user)).first()
    if not group:
        raise HTTPException(404, "代表团不存在")
    group.abbreviation = data.abbreviation.strip()
    db.commit()
    return {"ok": True}


@router.get("/speaker-options")
def options(user: User = Depends(staff), db: Session = Depends(get_db)):
    cid = get_staff_committee(user)
    groups = db.query(Delegation).filter_by(committee_id=cid).order_by(Delegation.id).all()
    names = dict(db.query(User.id, User.username).filter(
        User.role == "delegate", User.delegation_id.in_([g.id for g in groups])).all())
    people = get_rollcall(user, db)
    for p in people:
        p["username"] = names.get(p["id"], "")
        p["alias"] = aliases(p["username"]) + " " + aliases(p["seat"])
    return dict(committee_id=cid, people=people, groups=[
        dict(id=g.id, name=g.name, alias=aliases(g.name) + " " + (g.abbreviation or "")) for g in groups])


class Entry(BaseModel):
    delegation_id: int
    delegate_id: Optional[int] = None


class SpeakerBatch(BaseModel):
    committee_id: int
    motion_id: Optional[int] = None
    entries: list[Entry] = Field(min_length=1, max_length=300)


@router.post("/speakers/batch")
async def add_many(data: SpeakerBatch, user: User = Depends(staff), db: Session = Depends(get_db)):
    db.execute(text("BEGIN IMMEDIATE"))
    cid = data.committee_id
    check_room(user, cid)
    if data.motion_id is None:
        if "main_speakers" not in (db.get(Committee, cid).features or []):
            raise HTTPException(403, "主发言名单未启用")
        _ensure_no_active_motion(db, cid)
        model, scope = MainSpeaker, dict(committee_id=cid)
    else:
        motion = db.query(Motion).filter_by(id=data.motion_id, committee_id=cid, status="active").first()
        if not motion:
            raise HTTPException(409, "动议已变更，请刷新")
        model, scope = SpeakerEntry, dict(motion_id=motion.id)
    groups = {gid for gid, in db.query(Delegation.id).filter_by(committee_id=cid)}
    members = dict(db.query(User.id, User.delegation_id).filter(
        User.role == "delegate", User.delegation_id.in_(groups)).all())
    pos = db.query(func.max(model.order)).filter_by(**scope).scalar() or 0
    for entry in data.entries:
        if entry.delegation_id not in groups or (entry.delegate_id is not None and
                members.get(entry.delegate_id) != entry.delegation_id):
            raise HTTPException(400, "名单包含无效代表团或席位，整批未写入")
        pos += 1
        db.add(model(**scope, **entry.model_dump(), order=pos))
    db.commit()
    event = "main_speakers_updated" if data.motion_id is None else "speakers_updated"
    await ws_manager.broadcast_committee(cid, dict(type=event, action="added", motion_id=data.motion_id))
    return {"added": len(data.entries)}


class Note(BaseModel):
    committee_id: int
    topic: str = Field(default="", max_length=200)
    speaker: str = Field(default="", max_length=150)
    content: str = Field(min_length=1, max_length=30000)
    version: int = 0


@router.get("/minutes")
def minutes(user: User = Depends(staff), db: Session = Depends(get_db)):
    cid = get_staff_committee(user)
    return dict(committee_id=cid, entries=db.query(Minute).filter_by(
        committee_id=cid).order_by(Minute.id.desc()).all())


@router.post("/minutes")
@router.put("/minutes/{note_id}")
async def save_note(data: Note, note_id: Optional[int] = None,
                    user: User = Depends(staff), db: Session = Depends(get_db)):
    db.execute(text("BEGIN IMMEDIATE"))
    check_room(user, data.committee_id)
    if not data.content.strip():
        raise HTTPException(400, "不能保存空记录")
    if note_id is None:
        note = Minute(committee_id=data.committee_id, author=user.username)
        db.add(note)
    else:
        note = db.query(Minute).filter_by(id=note_id, committee_id=data.committee_id).first()
        if not note or note.version != data.version:
            raise HTTPException(409, "记录已被修改，请保留草稿，核对最新记录后再编辑")
        note.version += 1
    note.topic, note.speaker, note.content = data.topic.strip(), data.speaker.strip(), data.content.strip()
    db.commit()
    db.refresh(note)
    await ws_manager.send_to_committee_staff(data.committee_id, {"type": "minutes_changed"}, db)
    return note


class MainEnd(BaseModel):
    run: UUID
    duration: int = Field(ge=0)


@router.put("/main-speakers/{speaker_id}/end")
def finish_main(speaker_id: int, data: MainEnd, user: User = Depends(require_feature("main_speakers", "staff")),
                db: Session = Depends(get_db)):
    db.execute(text("BEGIN IMMEDIATE"))
    cid = get_staff_committee(user)
    if db.query(SpeechRecord.id).filter_by(committee_id=cid, main_run=str(data.run)).first():
        return {"ok": True}
    _ensure_no_active_motion(db, cid)
    entry = db.query(MainSpeaker).filter_by(committee_id=cid, id=speaker_id).first()
    if not entry:
        raise HTTPException(404, "找不到主名单条目")
    db.add(SpeechRecord(committee_id=cid, main_run=str(data.run), delegation_id=entry.delegation_id,
                        delegate_id=entry.delegate_id, duration=data.duration, speaker_id=entry.id, content=entry.content))
    db.commit()
    return {"ok": True}
