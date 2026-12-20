"""Staff review queue and private messages from delegates to the chair."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from database import get_db
from models import Committee, Delegation, Directive, Document, Inquiry, Review, User
from models.workspace import source_key
from routers.chair import staff, check_room
from routers.staff import get_staff_committee
from services import require_feature
from services.websocket_manager import ws_manager

router = APIRouter(prefix="/api", tags=["待办中心"])
delegate = require_feature("updates", "delegate")


def identity(user):
    return f"{user.id}:{user.created_at.isoformat()}"


class Question(BaseModel):
    content: str = Field(min_length=1, max_length=4000)


@router.post("/delegate/inquiries")
async def ask(data: Question, user: User = Depends(delegate), db: Session = Depends(get_db)):
    group = db.get(Delegation, user.delegation_id)
    if not group or not data.content.strip():
        raise HTTPException(400, "请填写消息内容并确认代表团分配")
    cid = group.committee_id
    db.add(Inquiry(committee_id=cid, sender=identity(user), label=f"{group.name} · {user.seat or user.username}",
                   content=data.content.strip()))
    db.commit()
    await ws_manager.send_to_committee_staff(cid, {"type": "inbox_changed"}, db)
    return {"ok": True}


@router.get("/delegate/inquiries")
def questions(user: User = Depends(delegate), db: Session = Depends(get_db)):
    group = db.get(Delegation, user.delegation_id)
    return [dict(id=q.id, content=q.content, response=q.response, created_at=q.created_at)
            for q in db.query(Inquiry).filter_by(committee_id=group.committee_id, sender=identity(user))
            .order_by(Inquiry.id.desc())]


def endorsement(doc):
    states = [(doc.endorsement_data or {}).get(str(did), {}).get("status", "pending")
              for did in doc.endorsing_delegations or []]
    if not states:
        return "无联署"
    if "rejected" in states:
        return "联署被拒"
    return "联署完成" if all(s == "approved" for s in states) else "联署中"


def sources(db, cid):
    features = db.get(Committee, cid).features or []
    for doc in db.query(Document).filter_by(committee_id=cid, published=False, recalled=False):
        yield "document", doc, endorsement(doc)
    if "directives" in features:
        for d in db.query(Directive).filter_by(committee_id=cid):
            yield "directive", d, d.status
    if "updates" in features:
        for q in db.query(Inquiry).filter_by(committee_id=cid):
            yield "message", q, "已回复" if q.response else "待回复"


def completed(kind, row, review):
    if kind == "directive":
        return row.status in ("no_simulate", "simulated")
    if kind == "message":
        return bool(row.response)
    return bool(review and review.decision)


def sender_label(group, drafter):
    if not drafter or drafter == group:
        return group
    if drafter.startswith(group + " · "):
        return drafter
    return f"{group} · {drafter}"


@router.get("/staff/inbox")
def inbox(user: User = Depends(staff), db: Session = Depends(get_db)):
    cid = get_staff_committee(user)
    groups = dict(db.query(Delegation.id, Delegation.name).filter_by(committee_id=cid).all())
    reviews = {r.source: r for r in db.query(Review).filter_by(committee_id=cid)}
    items = []
    for kind, row, state in sources(db, cid):
        key = source_key(kind, row)
        review = reviews.get(key)
        title = {"directive": "指令", "message": "代表来信"}.get(kind, "")
        items.append(dict(key=key, kind=kind, state=state, version=review.version if review else 0,
                          owner=review.owner if review else None, urgent=review.urgent if review else False,
                          decision=review.decision if review else None, note=review.note if review else "",
                          done=completed(kind, row, review), created_at=row.created_at,
                          title=getattr(row, "title", title), content=row.content or "",
                          attachment=getattr(row, "file_path", None), secrecy=getattr(row, "secrecy", None),
                          sender=row.label if kind == "message" else
                          sender_label(groups.get(row.delegation_id, "未知"), row.drafter)))
    return dict(committee_id=cid, username=user.username, items=items)


class Target(BaseModel):
    key: str
    version: int
    state: str


class Action(BaseModel):
    committee_id: int
    targets: list[Target] = Field(min_length=1, max_length=200)
    action: Literal["claim", "release", "urgent", "normal", "approve", "reject", "simulate", "reply", "reopen"]
    note: str = Field(default="", max_length=4000)


@router.post("/staff/inbox")
async def handle(data: Action, user: User = Depends(staff), db: Session = Depends(get_db)):
    db.execute(text("BEGIN IMMEDIATE"))
    cid = data.committee_id
    check_room(user, cid)
    rows = {source_key(k, row): (k, row, state) for k, row, state in sources(db, cid)}
    reviews = {r.source: r for r in db.query(Review).filter_by(committee_id=cid)}
    action = data.action
    note = data.note.strip()
    if action in ("reply", "reject") and not note:
        raise HTTPException(400, "请填写回复或退回理由")
    if len({t.key for t in data.targets}) != len(data.targets):
        raise HTTPException(400, "重复选择")
    notify = set()
    for target in data.targets:
        if target.key not in rows:
            raise HTTPException(409, "待办已变更，请刷新")
        kind, row, state = rows[target.key]
        item = reviews.get(target.key)
        if not item:
            item = Review(source=target.key, committee_id=cid, version=0)
            db.add(item)
        if item.version != target.version or target.state != state:
            raise HTTPException(409, "他人已处理或内容有更新，请刷新")
        if item.owner and item.owner != user.username:
            raise HTTPException(409, f"此项由 {item.owner} 认领，请先协调移交")
        if completed(kind, row, item) and action != "reopen":
            raise HTTPException(409, "该项已经处理")
        item.version += 1
        if action == "claim":
            item.owner = user.username
        elif action == "release":
            item.owner = None
        elif action in ("urgent", "normal"):
            item.urgent = action == "urgent"
        elif action == "reopen" and kind != "message":
            item.decision, item.owner, item.note = None, None, None
            if kind == "directive":
                row.status = "unread"
        elif action == "reply" and kind == "message":
            row.response = item.note = note
            item.decision = "已回复"
            notify.add(int(row.sender.split(":")[0]))
        elif action in ("approve", "reject", "simulate") and kind == "directive":
            row.status = {"approve": "pending_simulate", "reject": "no_simulate", "simulate": "simulated"}[action]
            item.decision = {"approve": "待推演", "reject": "不推演", "simulate": "已推演"}[action]
            item.note = note
        elif action in ("approve", "reject") and kind == "document":
            if action == "approve" and state in ("联署中", "联署被拒"):
                raise HTTPException(409, "联署尚未通过，不能批量通过审核")
            item.decision = "审核通过" if action == "approve" else "审核退回"
            item.note = note
        else:
            raise HTTPException(400, "所选事项不能一起执行该操作")
        if action in ("approve", "reject", "simulate", "reply"):
            item.owner = user.username
    db.commit()
    await ws_manager.send_to_committee_staff(cid, {"type": "inbox_changed"}, db)
    for uid in notify:
        await ws_manager.send_to_user(uid, {"type": "inquiry_answered"})
    return {"count": len(data.targets)}
