from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from sqlalchemy.orm import Session
from typing import List, Optional
from pydantic import BaseModel
from datetime import datetime, timezone
from database import get_db
from models.user import User
from models.delegation import Delegation
from models.committee import Committee
from models.async_message import AsyncMessage, get_receiver_ids, get_receiver_delegation_ids, is_message_visible_to
from services import require_role, require_feature
from services.websocket_manager import ws_manager
import json
import uuid
from sqlalchemy import text
import logging

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["非对称消息"])


# ==================== Schema ====================

class AsyncMessageCreate(BaseModel):
    committee_ids: List[int] = []
    receiver_ids: List[int] = []            # 多代表
    receiver_delegation_ids: List[int] = []  # 多代表团
    receiver_id: Optional[int] = None        # 兼容旧版
    receiver_delegation_id: Optional[int] = None  # 兼容旧版
    title: str
    content: str = ""
    visibility: str = "private"  # public / delegation / private


class AsyncMessageOut(BaseModel):
    batch_id: Optional[str] = None
    id: int
    committee_id: int
    sender_id: int
    sender_name: str = ""
    receiver_ids: List[int] = []
    receiver_names: List[str] = []
    receiver_delegation_ids: List[int] = []
    receiver_delegation_names: List[str] = []
    receiver_id: Optional[int] = None
    receiver_name: Optional[str] = None
    receiver_delegation_id: Optional[int] = None
    receiver_delegation_name: Optional[str] = None
    title: str
    content: str
    visibility: str
    is_read: bool
    read_at: Optional[datetime] = None
    created_at: datetime

    class Config:
        from_attributes = True


# ==================== 辅助函数 ====================

def get_staff_committee_list(current_user: User) -> list[int]:
    """获取学团的所有可访问委员会ID"""
    from sqlalchemy import text
    from database import engine
    
    committee_ids = set()
    # 从 staff_committees 表获取
    with engine.connect() as conn:
        result = conn.execute(
            text("SELECT committee_id FROM staff_committees WHERE staff_id = :sid"),
            {"sid": current_user.id}
        )
        for row in result:
            committee_ids.add(row[0])
    
    # 兼容旧版 committee_id 字段
    if current_user.committee_id:
        committee_ids.add(current_user.committee_id)
    
    if not committee_ids:
        raise HTTPException(status_code=400, detail="您尚未分配到任何委员会")
    return sorted(committee_ids)


def get_primary_committee(current_user: User) -> int:
    """获取学团的主委员会（默认用第一个）"""
    committees = get_staff_committee_list(current_user)
    # 优先用 primary committee_id
    if current_user.committee_id and current_user.committee_id in committees:
        return current_user.committee_id
    return committees[0]


def format_messages(messages, db, viewer_id=None):
    ids = {m.sender_id for m in messages}
    ids.update(uid for m in messages for uid in get_receiver_ids(m))
    dids = {did for m in messages for did in get_receiver_delegation_ids(m)}
    users = {u.id: u for u in db.query(User).filter(User.id.in_(ids))} if ids else {}
    groups = {d.id: d for d in db.query(Delegation).filter(Delegation.id.in_(dids))} if dids else {}
    return [msg_to_dict(m, users, groups, viewer_id) for m in messages]


def msg_to_dict(msg, users, groups, viewer_id):
    sender = users.get(msg.sender_id)
    is_read, read_at = msg.is_read, msg.read_at
    if viewer_id is not None:
        try:
            receipt = next((r for r in json.loads(msg.read_by or "[]")
                            if r.get("user_id") == viewer_id), None)
        except ValueError:
            receipt = None
        is_read = receipt is not None
        read_at = receipt and receipt.get("read_at")
    recv_ids = get_receiver_ids(msg)
    recv_dlg_ids = get_receiver_delegation_ids(msg)
    
    receiver_names = []
    for rid in recv_ids:
        u = users.get(rid)
        receiver_names.append(u.seat or u.username if u else f"用户{rid}")
    
    delegation_names = []
    for did in recv_dlg_ids:
        d = groups.get(did)
        delegation_names.append(d.name if d else f"代表团{did}")
    
    # 兼容旧字段
    old_receiver = users.get(msg.receiver_id)
    old_delegation = groups.get(msg.receiver_delegation_id)
    return {
        "batch_id": msg.batch_id,
        "id": msg.id,
        "committee_id": msg.committee_id,
        "sender_id": msg.sender_id,
        "sender_name": sender.seat or sender.username if sender else "未知",
        "receiver_ids": recv_ids,
        "receiver_names": receiver_names,
        "receiver_delegation_ids": recv_dlg_ids,
        "receiver_delegation_names": delegation_names,
        "receiver_id": msg.receiver_id if not recv_ids else (recv_ids[0] if len(recv_ids) == 1 else None),
        "receiver_name": old_receiver.seat or old_receiver.username if old_receiver else (receiver_names[0] if len(receiver_names) == 1 else None),
        "receiver_delegation_id": msg.receiver_delegation_id if not recv_dlg_ids else (recv_dlg_ids[0] if len(recv_dlg_ids) == 1 else None),
        "receiver_delegation_name": old_delegation.name if old_delegation else (delegation_names[0] if len(delegation_names) == 1 else None),
        "title": msg.title,
        "content": msg.content or "",
        "visibility": msg.visibility,
        "is_read": is_read,
        "read_at": read_at.isoformat() if isinstance(read_at, datetime) else read_at,
        "created_at": msg.created_at.isoformat() if msg.created_at else None,
    }


# ==================== WebSocket 端点 ====================

@router.websocket("/ws/{user_id}")
async def websocket_endpoint(websocket: WebSocket, user_id: int):
    """WebSocket 连接端点（支持多委员会学团）

    鉴权：连接时必须携带有效 JWT（Authorization: Bearer / access_token query），
    且 token 中的 user_id 必须与路径一致，否则拒绝连接。
    """
    from services import decode_token
    from database import SessionLocal

    # 来源校验：WebSocket 不受同源策略保护，恶意网页可在用户已登录时发起连接
    # 并接收实时推送。浏览器一定会带 Origin，因此非同源一律拒绝；
    # 非浏览器客户端（无 Origin）放行，仍由下面的 JWT 把关。
    origin = websocket.headers.get("origin")
    if origin:
        from urllib.parse import urlparse
        from config import CORS_ORIGINS
        host = (websocket.headers.get("host") or "").lower()
        same_origin = bool(host) and urlparse(origin).netloc.lower() == host
        if not same_origin and origin not in CORS_ORIGINS:
            logger.warning("WebSocket 拒绝跨站连接: origin=%s host=%s", origin, host)
            await websocket.close(code=4403)
            return

    token = (
        websocket.query_params.get("access_token")
        or websocket.query_params.get("token")
        or ""
    )
    auth_header = websocket.headers.get("authorization") or ""
    if not token and auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()

    if not token:
        await websocket.close(code=4401)
        return

    try:
        payload = decode_token(token)
        token_uid = int(payload.get("user_id"))
    except Exception:
        await websocket.close(code=4401)
        return

    if token_uid != user_id:
        await websocket.close(code=4403)
        return

    committee_ids = None
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            await websocket.close(code=4401)
            return
        if user.role == "delegate":
            committee_ids = [_delegate_committee_id(db, user)] if user.delegation_id else []
        elif user.role == "staff":
            committee_ids = [c.id for c in user.staff_committees_rel] or ([user.committee_id] if user.committee_id else [])
    except Exception:
        await websocket.close(code=4500)
        return
    finally:
        db.close()

    await ws_manager.connect(websocket, user_id, committee_ids=committee_ids)
    try:
        while True:
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket, user_id)
    except Exception:
        ws_manager.disconnect(websocket, user_id)


# ==================== 学团端 API ====================

@router.get("/staff/async-messages", response_model=List[AsyncMessageOut])
def staff_list_async_messages(
    visibility: Optional[str] = None,
    current_user: User = Depends(require_feature("updates", "staff")),
    db: Session = Depends(get_db)
):
    """学团查看所有可访问委员会的非对称消息"""
    committee_ids = get_staff_committee_list(current_user)
    query = db.query(AsyncMessage).filter(
        AsyncMessage.committee_id.in_(committee_ids)
    )
    if visibility:
        query = query.filter(AsyncMessage.visibility == visibility)
    messages = query.order_by(AsyncMessage.created_at.desc()).all()
    return format_messages(messages, db)


@router.get("/staff/my-committees")
def staff_my_committees(
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """学团获取自己的委员会列表"""
    from sqlalchemy import text
    from database import engine
    
    committees = []
    with engine.connect() as conn:
        result = conn.execute(
            text("SELECT c.id, c.name FROM committees c "
                 "JOIN staff_committees sc ON c.id = sc.committee_id "
                 "WHERE sc.staff_id = :sid"),
            {"sid": current_user.id}
        )
        committees = [{"id": row[0], "name": row[1]} for row in result]
    
    # 兼容旧版
    if not committees and current_user.committee_id:
        c = db.query(Committee).filter(Committee.id == current_user.committee_id).first()
        if c:
            committees = [{"id": c.id, "name": c.name}]
    
    return committees


@router.get("/staff/available-delegates")
def staff_available_delegates(
    current_user: User = Depends(require_feature("updates", "staff")),
    db: Session = Depends(get_db)
):
    """获取学团可选的代表和代表团（跨委员会）"""
    committee_ids = get_staff_committee_list(current_user)
    delegations = db.query(Delegation).filter(
        Delegation.committee_id.in_(committee_ids)
    ).all()
    delegation_ids = [d.id for d in delegations]
    
    delegates = db.query(User).filter(
        User.role == "delegate",
        User.delegation_id.in_(delegation_ids)
    ).all()
    
    return {
        "delegations": [
            {"id": d.id, "name": d.name, "committee_id": d.committee_id}
            for d in delegations
        ],
        "delegates": [
            {"id": u.id, "username": u.username, "seat": u.seat,
             "delegation_id": u.delegation_id, "is_leader": u.is_leader}
            for u in delegates
        ]
    }


@router.post("/staff/async-messages", response_model=AsyncMessageOut)
async def staff_create_async_message(
    data: AsyncMessageCreate,
    current_user: User = Depends(require_feature("updates", "staff")),
    db: Session = Depends(get_db)
):
    """学团发布非对称消息（支持多接收者）"""
    committee_ids = get_staff_committee_list(current_user)

    # 合并旧版字段
    recv_ids = list(set(data.receiver_ids or []))
    recv_dlg_ids = list(set(data.receiver_delegation_ids or []))
    if data.receiver_id and data.receiver_id not in recv_ids:
        recv_ids.append(data.receiver_id)
    if data.receiver_delegation_id and data.receiver_delegation_id not in recv_dlg_ids:
        recv_dlg_ids.append(data.receiver_delegation_id)

    targets = {}
    if data.visibility == "public":
        for cid in data.committee_ids or [get_primary_committee(current_user)]:
            targets[cid] = []
    elif data.visibility == "private":
        rows = db.query(User.id, Delegation.committee_id).join(
            Delegation, User.delegation_id == Delegation.id
        ).filter(User.id.in_(recv_ids), User.role == "delegate").all()
        if len(rows) != len(recv_ids):
            raise HTTPException(400, "收件人无效")
        for uid, cid in rows:
            targets.setdefault(cid, []).append(uid)
    elif data.visibility == "delegation":
        rows = db.query(Delegation.id, Delegation.committee_id).filter(
            Delegation.id.in_(recv_dlg_ids)).all()
        if len(rows) != len(recv_dlg_ids):
            raise HTTPException(400, "代表团无效")
        for did, cid in rows:
            targets.setdefault(cid, []).append(did)
    if not targets:
        raise HTTPException(400, "请选择接收对象")
    enabled = {c.id for c in db.query(Committee).filter(Committee.id.in_(committee_ids))
               if "updates" in (c.features or [])}
    if not targets.keys() <= enabled:
        raise HTTPException(403, "目标会场不可用，请检查分配及功能开关")

    batch_id = uuid.uuid4().hex if len(targets) > 1 else None
    created = []
    for cid, ids in targets.items():
        users = ids if data.visibility == "private" else []
        groups = ids if data.visibility == "delegation" else []
        msg = AsyncMessage(
            committee_id=cid, sender_id=current_user.id, batch_id=batch_id,
            receiver_id=users[0] if users else None,
            receiver_delegation_id=groups[0] if groups else None,
            receiver_ids=json.dumps(users), receiver_delegation_ids=json.dumps(groups),
            title=data.title, content=data.content, visibility=data.visibility,
        )
        db.add(msg)
        created.append(msg)
    db.flush()
    payloads = format_messages(created, db)
    db.commit()
    for message in payloads:
        payload = {"type": "new_async_message", "message": message}
        for uid in message["receiver_ids"]:
            await ws_manager.send_to_user(uid, payload)
        for did in message["receiver_delegation_ids"]:
            await ws_manager.send_to_delegation(did, payload, db)
        if data.visibility == "public":
            await ws_manager.broadcast_committee(message["committee_id"], payload)
    return payloads[0]


@router.delete("/staff/async-messages/{message_id}")
async def staff_delete_async_message(
    message_id: int, batch: bool = False,
    current_user: User = Depends(require_feature("updates", "staff")),
    db: Session = Depends(get_db)
):
    """学团撤回非对称消息"""
    committee_ids = get_staff_committee_list(current_user)
    msg = db.query(AsyncMessage).filter(
        AsyncMessage.id == message_id,
        AsyncMessage.committee_id.in_(committee_ids)
    ).first()
    if not msg:
        raise HTTPException(status_code=404, detail="消息不存在")
    rows = [msg]
    if batch and msg.batch_id:
        rows = db.query(AsyncMessage).filter(AsyncMessage.batch_id == msg.batch_id).all()
        if any(row.committee_id not in committee_ids for row in rows):
            raise HTTPException(403, "无权撤回整个批次")
    rooms = {row.committee_id for row in rows}
    for row in rows:
        db.delete(row)
    db.commit()
    for cid in rooms:
        await ws_manager.broadcast_committee(cid, {"type": "async_messages_changed"})
    return {"message": "撤回成功"}


# ==================== 代表端 API ====================

def _delegate_committee_id(db: Session, user: User) -> int:
    """解析代表所属委员会。

    代表的委员会归属来自其代表团，而非 User.committee_id —— 后者在创建代表时
    从未写入，恒为 NULL，用它过滤会让代表查不到任何消息。
    """
    if not user.delegation_id:
        raise HTTPException(status_code=400, detail="您尚未分配到任何代表团")
    delegation = db.query(Delegation).filter(Delegation.id == user.delegation_id).first()
    if not delegation:
        raise HTTPException(status_code=400, detail="代表团不存在")
    return delegation.committee_id


@router.get("/delegate/async-messages", response_model=List[AsyncMessageOut])
def delegate_list_async_messages(
    current_user: User = Depends(require_feature("updates", "delegate")),
    db: Session = Depends(get_db)
):
    """代表查看自己可见的非对称消息"""
    user = current_user
    committee_id = _delegate_committee_id(db, user)
    # 获取同委员会的所有可见消息
    messages = db.query(AsyncMessage).filter(
        AsyncMessage.committee_id == committee_id
    ).order_by(AsyncMessage.created_at.desc()).all()

    # 过滤可见性
    result = []
    for m in messages:
        if m.visibility == "public":
            result.append(m)
        elif user.id in get_receiver_ids(m):
            result.append(m)
        elif m.visibility == "delegation" and user.delegation_id in get_receiver_delegation_ids(m):
            result.append(m)
    return format_messages(result, db, user.id)


@router.put("/delegate/async-messages/{message_id}/read")
def delegate_mark_read(
    message_id: int,
    current_user: User = Depends(require_feature("updates", "delegate")),
    db: Session = Depends(get_db)
):
    """代表标记消息为已读"""
    db.execute(text("BEGIN IMMEDIATE"))
    committee_id = _delegate_committee_id(db, current_user)
    msg = db.query(AsyncMessage).filter(
        AsyncMessage.id == message_id,
        AsyncMessage.committee_id == committee_id
    ).first()
    if not msg:
        raise HTTPException(status_code=404, detail="消息不存在")

    # 可见性校验：不可见（他人私密消息）不得标记已读
    if not is_message_visible_to(msg, current_user.id, current_user.delegation_id):
        raise HTTPException(status_code=403, detail="无权访问该消息")
    
    # 更新 read_by 数组
    try:
        read_by = json.loads(msg.read_by) if msg.read_by and msg.read_by != "[]" else []
    except Exception:
        read_by = []
    
    # 添加当前用户的已读记录
    existing = [r for r in read_by if r.get("user_id") == current_user.id]
    if not existing:
        read_by.append({
            "user_id": current_user.id,
            "is_read": True,
            "read_at": datetime.now(timezone.utc).isoformat()
        })
    
    msg.read_by = json.dumps(read_by)
    
    # 旧字段兼容
    msg.is_read = True
    msg.read_at = datetime.now(timezone.utc)
    db.commit()
    return {"message": "已标记为已读"}


@router.get("/delegate/async-messages/unread-count")
def delegate_unread_count(
    current_user: User = Depends(require_feature("updates", "delegate")),
    db: Session = Depends(get_db)
):
    """代表获取未读消息数量"""
    user = current_user
    committee_id = _delegate_committee_id(db, user)
    messages = db.query(AsyncMessage).filter(
        AsyncMessage.committee_id == committee_id
    ).all()
    
    unread = 0
    for m in messages:
        if not is_message_visible_to(m, user.id, user.delegation_id):
            continue
        try:
            read_by = json.loads(m.read_by) if m.read_by and m.read_by != "[]" else []
        except Exception:
            read_by = []
        if not any(r.get("user_id") == user.id for r in read_by):
            unread += 1
    return {"count": unread}
