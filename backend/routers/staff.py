from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Query
from fastapi.responses import FileResponse
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy import func, text
from sqlalchemy.orm import Session, joinedload
from typing import List, Optional
from pydantic import BaseModel
from datetime import datetime, timezone
import os
from config import DATA_DIR
import uuid
from database import get_db
from models.workspace import Review, source_key
from models.user import User
from models.committee import Committee
from models.delegation import Delegation
from models.agenda import AgendaItem
from models.motion import Motion, SpeakerEntry, MainSpeaker
from models.roll_call import RollCall
from models.speech_record import SpeechRecord
from models.directive import Directive
from models.document import Document
from models.update import Update
from schemas.user import UserOut
from schemas.delegation import DelegationBase, DelegationOut
from services import hash_password, require_role, require_feature, validate_password_strength
from utils.file_parser import extract_text_from_file
from utils.document_types import (
    resolve_document_types,
    find_document_type,
    document_type_label,
    ENDORSEMENT_REQUIRED,
)

router = APIRouter(prefix="/api/staff", tags=["学团"])


# 代表创建 schema（不需要 role，后端自动设为 delegate）
class DelegateCreate(BaseModel):
    username: str
    password: str
    seat: str
    delegation_id: Optional[int] = None
    is_leader: bool = False


def get_staff_committee(current_user: User) -> int:
    """获取学团的主委员会ID（支持多委员会）"""
    from sqlalchemy import text
    from database import engine
    
    # 优先使用用户当前选中的 committee_id
    if current_user.committee_id:
        # 验证该委员会确实属于该学团
        with engine.connect() as conn:
            result = conn.execute(
                text("SELECT committee_id FROM staff_committees WHERE staff_id = :sid AND committee_id = :cid"),
                {"sid": current_user.id, "cid": current_user.committee_id}
            )
            if result.first():
                return current_user.committee_id
    
    # 从 staff_committees 表获取第一个
    cids = []
    with engine.connect() as conn:
        result = conn.execute(
            text("SELECT committee_id FROM staff_committees WHERE staff_id = :sid"),
            {"sid": current_user.id}
        )
        cids = [row[0] for row in result]
    
    if cids:
        return cids[0]
    
    # 降级到旧字段
    if not current_user.committee_id:
        raise HTTPException(status_code=400, detail="您尚未分配到任何委员会")
    return current_user.committee_id


def get_staff_committee_list(current_user: User) -> list[int]:
    """获取学团的所有可访问委员会ID"""
    from sqlalchemy import text
    from database import engine
    
    committee_ids = set()
    with engine.connect() as conn:
        result = conn.execute(
            text("SELECT committee_id FROM staff_committees WHERE staff_id = :sid"),
            {"sid": current_user.id}
        )
        for row in result:
            committee_ids.add(row[0])
    
    if current_user.committee_id:
        committee_ids.add(current_user.committee_id)
    
    if not committee_ids:
        raise HTTPException(status_code=400, detail="您尚未分配到任何委员会")
    return sorted(committee_ids)


# ==================== 代表管理 ====================

@router.get("/delegates", response_model=List[UserOut])
def list_delegates(current_user: User = Depends(require_role("staff")), db: Session = Depends(get_db)):
    committee_id = get_staff_committee(current_user)
    # 获取该委员会下所有代表团的代表
    delegations = db.query(Delegation).filter(Delegation.committee_id == committee_id).all()
    delegation_ids = [d.id for d in delegations]

    # 查询：属于该委员会代表团的代表，或未分配代表团但由当前学团创建的代表
    query = db.query(User).filter(User.role == "delegate")
    if delegation_ids:
        query = query.filter(
            (User.delegation_id.in_(delegation_ids)) |
            (User.delegation_id.is_(None) & (User.created_by == current_user.id))
        )
    else:
        query = query.filter(
            User.delegation_id.is_(None) & (User.created_by == current_user.id)
        )
    return query.all()


@router.post("/delegates", response_model=UserOut)
def create_delegate(
    user_data: DelegateCreate,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    committee_id = get_staff_committee(current_user)

    # 检查用户名是否已存在
    existing = db.query(User).filter(User.username == user_data.username).first()
    if existing:
        raise HTTPException(status_code=400, detail="用户名已存在")

    # 如果指定了代表团，检查代表团是否属于当前委员会
    if user_data.delegation_id:
        delegation = db.query(Delegation).filter(
            Delegation.id == user_data.delegation_id,
            Delegation.committee_id == committee_id
        ).first()
        if not delegation:
            raise HTTPException(status_code=400, detail="代表团不存在或不属于当前委员会")

    validate_password_strength(user_data.password)
    delegate = User(
        username=user_data.username,
        password_hash=hash_password(user_data.password),
        role="delegate",
        seat=user_data.seat,
        created_by=current_user.id,
        delegation_id=user_data.delegation_id,
        is_leader=user_data.is_leader
    )
    db.add(delegate)
    db.commit()
    db.refresh(delegate)
    return delegate


@router.put("/delegates/{delegate_id}/leader")
def set_delegate_leader(
    delegate_id: int,
    is_leader: bool = True,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    committee_id = get_staff_committee(current_user)
    delegate = db.query(User).filter(User.id == delegate_id, User.role == "delegate").first()
    if not delegate:
        raise HTTPException(status_code=404, detail="代表不存在")
    # 验证代表属于当前委员会
    if not delegate.delegation_id and delegate.created_by != current_user.id:
        raise HTTPException(403, "无权管理该代表")
    if delegate.delegation_id:
        delegation = db.query(Delegation).filter(
            Delegation.id == delegate.delegation_id,
            Delegation.committee_id == committee_id
        ).first()
        if not delegation:
            raise HTTPException(status_code=403, detail="无权操作此代表")
    delegate.is_leader = is_leader
    db.commit()
    return {"message": "设置成功"}


class SeatUpdate(BaseModel):
    seat: str


@router.put("/delegates/{delegate_id}/seat")
def update_delegate_seat(
    delegate_id: int,
    data: SeatUpdate,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """修改代表席位"""
    committee_id = get_staff_committee(current_user)
    delegate = db.query(User).filter(User.id == delegate_id, User.role == "delegate").first()
    if not delegate:
        raise HTTPException(status_code=404, detail="代表不存在")
    # 验证代表属于当前委员会
    if not delegate.delegation_id and delegate.created_by != current_user.id:
        raise HTTPException(403, "无权管理该代表")
    if delegate.delegation_id:
        delegation = db.query(Delegation).filter(
            Delegation.id == delegate.delegation_id,
            Delegation.committee_id == committee_id
        ).first()
        if not delegation:
            raise HTTPException(status_code=403, detail="无权操作此代表")
    delegate.seat = data.seat
    db.commit()
    return {"message": "修改成功"}


class PasswordReset(BaseModel):
    password: str


@router.put("/delegates/{delegate_id}/password")
def reset_delegate_password(
    delegate_id: int,
    data: PasswordReset,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """覆写代表密码（代表忘记密码或需要学团代为设置时使用）"""
    committee_id = get_staff_committee(current_user)
    delegate = db.query(User).filter(User.id == delegate_id, User.role == "delegate").first()
    if not delegate:
        raise HTTPException(status_code=404, detail="代表不存在")
    # 验证代表属于当前委员会
    if not delegate.delegation_id and delegate.created_by != current_user.id:
        raise HTTPException(403, "无权管理该代表")
    if delegate.delegation_id:
        delegation = db.query(Delegation).filter(
            Delegation.id == delegate.delegation_id,
            Delegation.committee_id == committee_id
        ).first()
        if not delegation:
            raise HTTPException(status_code=403, detail="无权操作此代表")
    validate_password_strength(data.password)
    delegate.password_hash = hash_password(data.password)
    db.commit()
    return {"message": "密码已重置"}


@router.delete("/delegates/{delegate_id}")
def delete_delegate(
    delegate_id: int,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    committee_id = get_staff_committee(current_user)
    delegate = db.query(User).filter(User.id == delegate_id, User.role == "delegate").first()
    if not delegate:
        raise HTTPException(status_code=404, detail="代表不存在")
    # 验证代表属于当前委员会，避免跨委员会删除
    if not delegate.delegation_id and delegate.created_by != current_user.id:
        raise HTTPException(403, "无权管理该代表")
    if delegate.delegation_id:
        delegation = db.query(Delegation).filter(
            Delegation.id == delegate.delegation_id,
            Delegation.committee_id == committee_id
        ).first()
        if not delegation:
            raise HTTPException(status_code=403, detail="无权操作此代表")
    db.query(RollCall).filter_by(delegate_id=delegate.id).delete()
    db.delete(delegate)
    db.commit()
    from services.websocket_manager import ws_manager
    ws_manager.forget_user(delegate_id)
    return {"message": "删除成功"}


@router.put("/delegates/{delegate_id}/assign/{delegation_id}")
def assign_delegate_to_delegation(
    delegate_id: int,
    delegation_id: int,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    committee_id = get_staff_committee(current_user)
    delegate = db.query(User).filter(User.id == delegate_id, User.role == "delegate").first()
    if not delegate:
        raise HTTPException(status_code=404, detail="代表不存在")
    delegation = db.query(Delegation).filter(
        Delegation.id == delegation_id,
        Delegation.committee_id == committee_id
    ).first()
    if not delegation:
        raise HTTPException(status_code=404, detail="代表团不存在或不属于当前委员会")
    if delegate.delegation_id:
        if not db.query(Delegation).filter_by(id=delegate.delegation_id, committee_id=committee_id).first():
            raise HTTPException(403, "代表不属于当前会场")
    elif delegate.created_by != current_user.id:
        raise HTTPException(403, "无权操作未分配代表")
    delegate.delegation_id = delegation_id
    db.query(RollCall).filter_by(delegate_id=delegate.id).update({"delegation_id": delegation_id})
    db.commit()
    from services.websocket_manager import ws_manager
    ws_manager.refresh_user(delegate.id, [committee_id])
    return {"message": "分配成功"}


# ==================== 代表团管理 ====================

@router.get("/delegations", response_model=List[DelegationOut])
def list_delegations(current_user: User = Depends(require_role("staff")), db: Session = Depends(get_db)):
    committee_id = get_staff_committee(current_user)
    return db.query(Delegation).filter(Delegation.committee_id == committee_id).all()


@router.post("/delegations", response_model=DelegationOut)
def create_delegation(
    data: DelegationBase,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    committee_id = get_staff_committee(current_user)
    delegation = Delegation(name=data.name, abbreviation=data.abbreviation, committee_id=committee_id)
    db.add(delegation)
    db.commit()
    db.refresh(delegation)
    return delegation


@router.delete("/delegations/{delegation_id}")
def delete_delegation(
    delegation_id: int,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    committee_id = get_staff_committee(current_user)
    delegation = db.query(Delegation).filter(
        Delegation.id == delegation_id,
        Delegation.committee_id == committee_id
    ).first()
    if not delegation:
        raise HTTPException(status_code=404, detail="代表团不存在")
    # 检查是否有代表
    members = db.query(User).filter(User.delegation_id == delegation_id).count()
    if members > 0:
        raise HTTPException(status_code=400, detail=f"该代表团下有 {members} 名代表，请先移除代表")
    db.delete(delegation)
    db.commit()
    return {"message": "删除成功"}


# ==================== 议程管理 ====================

class AgendaItemCreate(BaseModel):
    title: str
    level: int = 1
    order: int = 0
    parent_id: Optional[int] = None


class AgendaReorderItem(BaseModel):
    id: int
    order: int
    level: int


class AgendaReorderRequest(BaseModel):
    items: List[AgendaReorderItem]


class AgendaItemOut(BaseModel):
    id: int
    committee_id: int
    title: str
    level: int
    order: int
    is_active: bool
    created_at: datetime
    class Config:
        from_attributes = True


async def _agenda_changed(committee_id):
    from services.websocket_manager import ws_manager
    await ws_manager.broadcast_committee(committee_id, {"type": "agenda_changed", "action": "edited"})


@router.get("/agenda", response_model=List[AgendaItemOut])
def list_agenda(current_user: User = Depends(require_feature("agenda", "staff")), db: Session = Depends(get_db)):
    committee_id = get_staff_committee(current_user)
    return db.query(AgendaItem).filter(
        AgendaItem.committee_id == committee_id
    ).order_by(AgendaItem.order).all()


@router.post("/agenda", response_model=AgendaItemOut)
async def create_agenda_item(
    data: AgendaItemCreate,
    current_user: User = Depends(require_feature("agenda", "staff")),
    db: Session = Depends(get_db)
):
    committee_id = get_staff_committee(current_user)
    db.execute(text("BEGIN IMMEDIATE"))
    rows = db.query(AgendaItem).filter_by(committee_id=committee_id).order_by(AgendaItem.order, AgendaItem.id).all()
    position = len(rows)
    if data.parent_id is not None:
        idx = next((i for i, row in enumerate(rows) if row.id == data.parent_id), None)
        if idx is None or rows[idx].level >= 5:
            raise HTTPException(409, "上级议程不存在或层级已达上限")
        data.level = rows[idx].level + 1
        position = next((j for j in range(idx + 1, len(rows)) if rows[j].level < data.level), len(rows))
    for i, row in enumerate(rows):
        row.order = i + (i >= position)
    data.order = position
    item = AgendaItem(
        committee_id=committee_id,
        title=data.title,
        level=data.level,
        order=data.order
    )
    db.add(item)
    db.commit()
    await _agenda_changed(committee_id)
    db.refresh(item)
    return item


class AgendaBatchImport(BaseModel):
    items: List[AgendaItemCreate]


@router.post("/agenda/batch")
async def batch_import_agenda(
    data: AgendaBatchImport,
    current_user: User = Depends(require_feature("agenda", "staff")),
    db: Session = Depends(get_db)
):
    """批量导入议程"""
    committee_id = get_staff_committee(current_user)
    db.execute(text("BEGIN IMMEDIATE"))
    count = 0
    offset = (db.query(func.max(AgendaItem.order)).filter_by(committee_id=committee_id).scalar() or 0) + 1
    for item_data in data.items:
        item = AgendaItem(
            committee_id=committee_id,
            title=item_data.title,
            level=item_data.level,
            order=offset + count
        )
        db.add(item)
        count += 1
    db.commit()
    await _agenda_changed(committee_id)
    return {"message": f"成功导入 {count} 项议程", "count": count}


@router.delete("/agenda/batch/all")
async def delete_all_agenda(
    current_user: User = Depends(require_feature("agenda", "staff")),
    db: Session = Depends(get_db)
):
    """删除所有议程"""
    committee_id = get_staff_committee(current_user)
    db.execute(text("BEGIN IMMEDIATE"))
    count = db.query(AgendaItem).filter(
        AgendaItem.committee_id == committee_id
    ).delete()
    db.commit()
    await _agenda_changed(committee_id)
    return {"message": f"已删除 {count} 项议程", "count": count}


@router.put("/agenda/reorder")
async def reorder_agenda(
    data: AgendaReorderRequest,
    current_user: User = Depends(require_feature("agenda", "staff")),
    db: Session = Depends(get_db)
):
    """批量更新议程顺序和层级"""
    committee_id = get_staff_committee(current_user)
    db.execute(text("BEGIN IMMEDIATE"))
    rows = {item.id: item for item in db.query(AgendaItem).filter_by(committee_id=committee_id)}
    count = len(rows)
    if len(data.items) != count or {item.id for item in data.items} != set(rows):
        raise HTTPException(409, "议程已变化，请刷新后重试")
    previous = 0
    for order, upd in enumerate(sorted(data.items, key=lambda row: row.order)):
        if not 1 <= upd.level <= min(5, previous + 1):
            raise HTTPException(400, "议程层级不连续")
        rows[upd.id].order = order
        rows[upd.id].level = previous = upd.level
    db.commit()
    await _agenda_changed(committee_id)
    return {"message": f"已更新 {count} 项议程顺序", "count": count}


class AgendaLevelUpdate(BaseModel):
    level: int


@router.put("/agenda/{item_id}/level")
async def update_agenda_level(
    item_id: int,
    data: AgendaLevelUpdate,
    current_user: User = Depends(require_feature("agenda", "staff")),
    db: Session = Depends(get_db)
):
    """更新单条议程的层级"""
    committee_id = get_staff_committee(current_user)
    db.execute(text("BEGIN IMMEDIATE"))
    item = db.query(AgendaItem).filter(
        AgendaItem.id == item_id,
        AgendaItem.committee_id == committee_id
    ).first()
    if not item:
        raise HTTPException(status_code=404, detail="议程不存在")
    if data.level < 1 or data.level > 5:
        raise HTTPException(status_code=400, detail="层级必须在 1-5 之间")
    ordered = db.query(AgendaItem).filter_by(committee_id=committee_id).order_by(AgendaItem.order, AgendaItem.id).all()
    index = ordered.index(item)
    if data.level > (ordered[index - 1].level if index else 0) + 1:
        raise HTTPException(400, "缺少上级议程")
    delta = data.level - item.level
    for child in ordered[index + 1:]:
        if child.level <= item.level:
            break
        child.level += delta
        if child.level > 5:
            raise HTTPException(400, "子议程层级超过上限")
    item.level = data.level
    db.commit()
    await _agenda_changed(committee_id)
    return {"message": "层级已更新", "level": item.level}


@router.delete("/agenda/{item_id}")
async def delete_agenda_item(
    item_id: int,
    current_user: User = Depends(require_feature("agenda", "staff")),
    db: Session = Depends(get_db)
):
    committee_id = get_staff_committee(current_user)
    db.execute(text("BEGIN IMMEDIATE"))
    item = db.query(AgendaItem).filter(
        AgendaItem.id == item_id,
        AgendaItem.committee_id == committee_id
    ).first()
    if not item:
        raise HTTPException(status_code=404, detail="议程不存在")
    for child in db.query(AgendaItem).filter(AgendaItem.committee_id == committee_id,
                                               AgendaItem.order > item.order).order_by(AgendaItem.order):
        if child.level <= item.level:
            break
        child.level -= 1
    db.delete(item)
    db.commit()
    await _agenda_changed(committee_id)
    return {"message": "删除成功"}


@router.put("/agenda/{item_id}/activate")
async def activate_agenda_item(
    item_id: int,
    current_user: User = Depends(require_feature("agenda", "staff")),
    db: Session = Depends(get_db)
):
    committee_id = get_staff_committee(current_user)
    # 取消当前活跃议程
    db.query(AgendaItem).filter(
        AgendaItem.committee_id == committee_id,
        AgendaItem.is_active == True
    ).update({"is_active": False})
    # 设置新活跃议程
    item = db.query(AgendaItem).filter(
        AgendaItem.id == item_id,
        AgendaItem.committee_id == committee_id
    ).first()
    if not item:
        raise HTTPException(status_code=404, detail="议程不存在")
    item.is_active = True
    db.commit()

    # WS 广播：当前议程变更
    try:
        from services.websocket_manager import ws_manager
        await ws_manager.broadcast_committee(committee_id, {
            "type": "agenda_changed",
            "action": "activated",
            "item_id": item_id
        })
    except Exception:
        pass

    return {"message": "已激活"}


# ==================== 委员会信息 ====================

@router.get("/committee")
def get_committee_info(current_user: User = Depends(require_role("staff")), db: Session = Depends(get_db)):
    committee_id = get_staff_committee(current_user)
    committee = db.query(Committee).filter(Committee.id == committee_id).first()
    if not committee:
        raise HTTPException(status_code=404, detail="委员会不存在")
    return {
        "id": committee.id,
        "name": committee.name,
        "features": committee.features or [],
        "logo_icon": committee.logo_icon,
        "logo_image": committee.logo_image,
        "display_title": committee.display_title,
        "procedure_rules": committee.procedure_rules or "",
        "motion_types": committee.motion_types or [],
        "motion_types_configured": bool(committee.motion_types_configured),
        "document_types": resolve_document_types(committee),
        "document_types_configured": bool(committee.document_types_configured)
    }


@router.put("/document-types")
def update_document_types(
    data: dict,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """更新委员会的文件类型配置

    每项：{ name, key?, endorsement: required|optional|none,
            need_secrecy: bool, need_departments: bool }
    内置类型本可带 key（declaration/memorandum/agreement），自定义类型不带。
    """
    committee_id = get_staff_committee(current_user)
    committee = db.query(Committee).filter(Committee.id == committee_id).first()
    if not committee:
        raise HTTPException(status_code=404, detail="委员会不存在")

    raw = data.get("document_types", [])
    if not isinstance(raw, list):
        raise HTTPException(status_code=400, detail="document_types 必须为数组")

    cleaned = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = (item.get("name") or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="文件类型名称不能为空")
        if name in seen:
            raise HTTPException(status_code=400, detail=f"文件类型「{name}」重复")
        seen.add(name)

        entry = {"name": name}
        key = item.get("key")
        if key:
            entry["key"] = key
        endorsement = item.get("endorsement")
        if endorsement not in ("required", "optional", "none"):
            raise HTTPException(status_code=400, detail=f"「{name}」的联署设置不合法")
        entry["endorsement"] = endorsement
        entry["need_secrecy"] = bool(item.get("need_secrecy", False))
        entry["need_departments"] = bool(item.get("need_departments", False))
        cleaned.append(entry)

    committee.document_types = cleaned
    # 标记为已配置：此后即使删空也不再回退内置默认
    committee.document_types_configured = True
    db.commit()
    return {"document_types": resolve_document_types(committee)}


@router.put("/motion-types")
def update_motion_types(
    data: dict,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """更新委员会的动议类型配置"""
    committee_id = get_staff_committee(current_user)
    committee = db.query(Committee).filter(Committee.id == committee_id).first()
    if not committee:
        raise HTTPException(status_code=404, detail="委员会不存在")
    
    motion_types = data.get("motion_types", [])
    committee.motion_types = motion_types
    # 标记为已配置：此后即使删空也不再回退内置默认
    committee.motion_types_configured = True
    db.commit()
    return {"motion_types": committee.motion_types}


# ==================== 点名 ====================
@router.get("/rollcall")
def get_rollcall(current_user: User = Depends(require_role("staff")), db: Session = Depends(get_db)):
    """获取当前委员会的点名状态（按代表统计，显示席位）"""
    committee_id = get_staff_committee(current_user)
    delegations = db.query(Delegation).filter(Delegation.committee_id == committee_id).all()
    if not delegations:
        return []

    delegation_ids = [d.id for d in delegations]
    delegation_map = {d.id: d.name for d in delegations}
    
    delegates = db.query(User).filter(
        User.role == "delegate",
        User.delegation_id.in_(delegation_ids)
    ).order_by(User.delegation_id, User.is_leader.desc()).all()

    # 获取点名记录（按代表ID索引）
    rollcall_records = db.query(RollCall).filter(
        RollCall.committee_id == committee_id
    ).all()
    rollcall_map = {r.delegate_id: r.is_present for r in rollcall_records if r.delegate_id}

    result = []
    for m in delegates:
        result.append({
            "id": m.id,
            "delegation_id": m.delegation_id,
            "delegation_name": delegation_map.get(m.delegation_id, "未分配"),
            "seat": m.seat or delegation_map.get(m.delegation_id, "未分配"),
            "is_leader": m.is_leader,
            "is_present": rollcall_map.get(m.id, False)
        })
    return result


@router.put("/rollcall/all")
async def set_all_rollcall(
    data: dict,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """一键设置本委员会全部代表的出席状态。

    必须注册在 /rollcall/{delegate_id} 之前，否则 "all" 会被当作 delegate_id
    解析失败而返回 422。
    """
    is_present = bool(data.get("is_present", True))
    committee_id = get_staff_committee(current_user)

    delegation_ids = [d.id for d in db.query(Delegation).filter(
        Delegation.committee_id == committee_id).all()]
    if not delegation_ids:
        return {"message": "更新成功", "updated": 0}

    delegates = db.query(User).filter(
        User.role == "delegate",
        User.delegation_id.in_(delegation_ids)
    ).all()
    if not delegates:
        return {"message": "更新成功", "updated": 0}

    ids = [u.id for u in delegates]
    existing = {
        r.delegate_id: r
        for r in db.query(RollCall).filter(
            RollCall.committee_id == committee_id,
            RollCall.delegate_id.in_(ids)
        ).all()
    }
    for u in delegates:
        rec = existing.get(u.id)
        if rec:
            rec.is_present = is_present
        else:
            db.add(RollCall(
                committee_id=committee_id,
                delegation_id=u.delegation_id,
                delegate_id=u.id,
                is_present=is_present
            ))
    db.commit()

    # WebSocket 广播：scope=all 表示整表变更，客户端应重新拉取
    try:
        from services.websocket_manager import ws_manager
        await ws_manager.broadcast_committee(committee_id, {
            "type": "rollcall_updated",
            "scope": "all",
            "is_present": is_present
        })
    except Exception:
        pass

    return {"message": "更新成功", "updated": len(delegates), "is_present": is_present}


@router.put("/rollcall/{delegate_id}")
async def update_delegate_rollcall(
    delegate_id: int,
    data: dict,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """更新某个代表的出席状态"""
    is_present = data.get("is_present", False)
    committee_id = get_staff_committee(current_user)
    delegate = db.query(User).filter(User.id == delegate_id, User.role == "delegate").first()
    if not delegate:
        raise HTTPException(status_code=404, detail="代表不存在")

    # 校验代表属于本委员会，避免跨委员会写入点名
    if not delegate.delegation_id and delegate.created_by != current_user.id:
        raise HTTPException(403, "无权管理该代表")
    if delegate.delegation_id:
        delegation = db.query(Delegation).filter(
            Delegation.id == delegate.delegation_id,
            Delegation.committee_id == committee_id
        ).first()
        if not delegation:
            raise HTTPException(status_code=403, detail="无权操作此代表")

    existing = db.query(RollCall).filter(
        RollCall.committee_id == committee_id,
        RollCall.delegate_id == delegate_id
    ).first()

    if existing:
        existing.is_present = is_present
    else:
        record = RollCall(
            committee_id=committee_id,
            delegation_id=delegate.delegation_id,
            delegate_id=delegate_id,
            is_present=is_present
        )
        db.add(record)

    db.commit()

    # WebSocket 广播：点名状态变更
    try:
        from services.websocket_manager import ws_manager
        await ws_manager.broadcast_committee(committee_id, {
            "type": "rollcall_updated",
            "delegate_id": delegate_id,
            "is_present": is_present
        })
    except Exception:
        pass

    return {"message": "更新成功"}


# ==================== 会议主持 ====================

def _check_speaker(db, committee_id, group_id, user_id):
    if not db.query(Delegation.id).filter_by(id=group_id, committee_id=committee_id).first():
        raise HTTPException(400, "代表团不属于当前会场")
    if user_id is not None and not db.query(User.id).filter_by(
            id=user_id, role="delegate", delegation_id=group_id).first():
        raise HTTPException(400, "发言人不属于所选代表团")


class MotionCreate(BaseModel):
    type: str  # moderated_caucus / unmoderated_caucus / speakers_list
    topic: str = ""
    unit_duration: int = 0
    total_duration: int = 0
    proposer_delegation_id: Optional[int] = None
    proposer_delegate_id: Optional[int] = None


class MotionOut(BaseModel):
    id: int
    committee_id: int
    type: str
    topic: str
    unit_duration: int
    total_duration: int
    status: str
    proposer_delegation_id: Optional[int] = None
    proposer_delegate_id: Optional[int] = None
    created_at: datetime
    class Config:
        from_attributes = True


@router.get("/motions")
def list_motions(current_user: User = Depends(require_role("staff")), db: Session = Depends(get_db)):
    committee_id = get_staff_committee(current_user)
    motions = db.query(Motion).filter(Motion.committee_id == committee_id, Motion.status != "archived").order_by(Motion.created_at.desc()).all()
    
    result = []
    groups = {d.id: d for d in db.query(Delegation).filter_by(committee_id=committee_id)}
    users = {u.id: u for u in db.query(User).filter(User.id.in_({m.proposer_delegate_id for m in motions}))}
    for m in motions:
        delegation = groups.get(m.proposer_delegation_id)
        delegate = users.get(m.proposer_delegate_id)
        result.append({
            "id": m.id,
            "committee_id": m.committee_id,
            "type": m.type,
            "topic": m.topic,
            "unit_duration": m.unit_duration,
            "total_duration": m.total_duration,
            "status": m.status,
            "proposer_delegation_id": m.proposer_delegation_id,
            "proposer_delegation_name": delegation.name if delegation else None,
            "proposer_delegate_id": m.proposer_delegate_id,
            "proposer_delegate_name": delegate.username if delegate else None,
            "created_at": m.created_at.isoformat() if m.created_at else None,
            # 计时器服务端状态
            "timer_running": bool(m.timer_running),
            "current_speaker_id": m.current_speaker_id,
            "timer_unit_remaining": m.timer_unit_remaining,
            "timer_total_remaining": m.timer_total_remaining,
            "timer_elapsed": m.timer_elapsed,
            "timer_updated_at": m.timer_updated_at.isoformat() if m.timer_updated_at else None,
            "timer_unit_duration": m.unit_duration,
            "timer_total_duration": m.total_duration,
        })
    return result


@router.post("/motions")
async def create_motion(
    data: MotionCreate,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    committee_id = get_staff_committee(current_user)
    db.execute(text("BEGIN IMMEDIATE"))
    if data.proposer_delegation_id or data.proposer_delegate_id:
        _check_speaker(db, committee_id, data.proposer_delegation_id, data.proposer_delegate_id)
    # 自动结束上一动议
    prev_motions = db.query(Motion).filter(
        Motion.committee_id == committee_id,
        Motion.status == "active"
    ).all()
    for prev in prev_motions:
        prev.status = "ended"
        prev.timer_running = 0

    motion = Motion(
        committee_id=committee_id,
        type=data.type,
        topic=data.topic,
        unit_duration=data.unit_duration,
        total_duration=data.total_duration,
        proposer_delegation_id=data.proposer_delegation_id,
        proposer_delegate_id=data.proposer_delegate_id,
        status="active",
        # 初始化计时器状态为配置时长
        timer_unit_remaining=data.unit_duration or 0,
        timer_total_remaining=data.total_duration or 0,
        timer_elapsed=0,
        timer_running=0,
    )
    db.add(motion)
    db.flush()

    # 自动将提出者加入发言名单
    if data.proposer_delegation_id:
        max_order = db.query(SpeakerEntry).filter(
            SpeakerEntry.motion_id == motion.id
        ).count()
        speaker = SpeakerEntry(
            motion_id=motion.id,
            delegation_id=data.proposer_delegation_id,
            delegate_id=data.proposer_delegate_id,
            order=max_order + 1,
            has_spoken=0
        )
        db.add(speaker)
        db.flush()
        motion.current_speaker_id = speaker.id
    db.commit()

    # WebSocket 广播：旧动议结束 + 新动议创建
    try:
        from services.websocket_manager import ws_manager
        for prev in prev_motions:
            await ws_manager.broadcast_committee(committee_id, {
                "type": "motion_changed",
                "action": "ended",
                "motion_id": prev.id
            })
        # 广播新动议
        await ws_manager.broadcast_committee(committee_id, {
            "type": "motion_changed",
            "action": "created",
            "motion_id": motion.id
        })
    except Exception:
        pass

    return {
        "id": motion.id,
        "committee_id": motion.committee_id,
        "type": motion.type,
        "topic": motion.topic,
        "unit_duration": motion.unit_duration,
        "total_duration": motion.total_duration,
        "status": motion.status,
        "proposer_delegation_id": motion.proposer_delegation_id,
        "proposer_delegate_id": motion.proposer_delegate_id,
        "created_at": motion.created_at.isoformat() if motion.created_at else None,
        "timer_running": False,
        "timer_unit_remaining": motion.unit_duration or 0,
        "timer_total_remaining": motion.total_duration or 0,
        "timer_elapsed": 0,
    }


@router.put("/motions/{motion_id}/status")
async def update_motion_status(
    motion_id: int,
    status: str,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    committee_id = get_staff_committee(current_user)
    motion = db.query(Motion).filter(
        Motion.id == motion_id,
        Motion.committee_id == committee_id
    ).first()
    if not motion:
        raise HTTPException(status_code=404, detail="动议不存在")
    if status not in ("active", "ended", "pending") or motion.status == "archived":
        raise HTTPException(409, "不可切换到此状态")
    motion.status = status
    if status != "active":
        motion.timer_running = 0
    db.commit()

    # WebSocket 广播
    try:
        from services.websocket_manager import ws_manager
        await ws_manager.broadcast_committee(committee_id, {
            "type": "motion_changed",
            "action": "status_updated",
            "motion_id": motion_id,
            "status": status
        })
    except Exception:
        pass

    return {"message": "更新成功"}


@router.delete("/motions/{motion_id}")
async def delete_motion(
    motion_id: int,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    committee_id = get_staff_committee(current_user)
    motion = db.query(Motion).filter(
        Motion.id == motion_id,
        Motion.committee_id == committee_id
    ).first()
    if not motion:
        raise HTTPException(status_code=404, detail="动议不存在")
    # Keep references and note snapshots for history after removing the motion from the UI.
    motion.status = "archived"
    motion.timer_running = 0
    db.commit()
    from services.websocket_manager import ws_manager
    await ws_manager.broadcast_committee(committee_id, {"type": "motion_changed", "motion_id": motion_id})
    return {"message": "删除成功"}


# ==================== 发言名单 ====================

def _motion(db, user, motion_id):
    motion = db.query(Motion).filter_by(id=motion_id, committee_id=get_staff_committee(user)).first()
    if not motion or motion.status == "archived":
        raise HTTPException(404, "动议不存在")
    return motion


class SpeakerAdd(BaseModel):
    delegation_id: int
    delegate_id: Optional[int] = None


@router.get("/motions/{motion_id}/speakers")
def get_speakers(
    motion_id: int,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """获取发言名单"""
    motion = _motion(db, current_user, motion_id)
    speakers = db.query(SpeakerEntry).options(
        joinedload(SpeakerEntry.delegation), joinedload(SpeakerEntry.delegate)
    ).filter_by(motion_id=motion_id).order_by(
        SpeakerEntry.order, SpeakerEntry.id).all()
    speakers.sort(key=lambda row: row.id != motion.current_speaker_id)

    result = []
    for s in speakers:
        delegation = s.delegation
        delegate = s.delegate
        result.append({
            "id": s.id,
            "delegation_id": s.delegation_id,
            "delegation_name": delegation.name if delegation else "未知",
            "delegate_id": s.delegate_id,
            "delegate_name": delegate.username if delegate else None,
            "delegate_seat": delegate.seat if delegate else None,
            "order": s.order,
            "has_spoken": s.has_spoken,
            "is_current": s.id == motion.current_speaker_id,
            "content": s.content,
            "created_at": s.created_at.isoformat() if s.created_at else None,
            "duration": s.duration
        })
    return result


@router.post("/motions/{motion_id}/speakers")
async def add_speaker(
    motion_id: int,
    data: SpeakerAdd,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """添加发言者到发言名单"""
    db.execute(text("BEGIN IMMEDIATE"))
    committee_id = get_staff_committee(current_user)
    motion = db.query(Motion).filter(
        Motion.id == motion_id,
        Motion.committee_id == committee_id
    ).first()
    if not motion or motion.status != "active":
        raise HTTPException(409, "动议不在进行中")

    _check_speaker(db, committee_id, data.delegation_id, data.delegate_id)
    max_order = db.query(func.max(SpeakerEntry.order)).filter_by(motion_id=motion_id).scalar() or 0
    speaker = SpeakerEntry(
        motion_id=motion_id,
        delegation_id=data.delegation_id,
        delegate_id=data.delegate_id,
        order=max_order + 1,
        has_spoken=0
    )
    db.add(speaker)
    db.commit()
    db.refresh(speaker)

    # WebSocket 广播
    try:
        from services.websocket_manager import ws_manager
        await ws_manager.broadcast_committee(committee_id, {
            "type": "speakers_updated",
            "motion_id": motion_id,
            "action": "added"
        })
    except Exception:
        pass

    return {"message": "添加成功", "id": speaker.id}


@router.delete("/motions/{motion_id}/speakers/{speaker_id}")
async def remove_speaker(
    motion_id: int,
    speaker_id: int,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """从发言名单中移除"""
    db.execute(text("BEGIN IMMEDIATE"))
    motion = _motion(db, current_user, motion_id)
    speaker = db.query(SpeakerEntry).filter(
        SpeakerEntry.id == speaker_id,
        SpeakerEntry.motion_id == motion_id
    ).first()
    if not speaker:
        raise HTTPException(status_code=404, detail="发言者不存在")
    if motion.current_speaker_id == speaker_id:
        _reset_speaker_clock(motion, None)
    db.delete(speaker)
    db.commit()

    # WebSocket 广播
    try:
        from services.websocket_manager import ws_manager
        committee_id = get_staff_committee(current_user)
        await ws_manager.broadcast_committee(committee_id, {
            "type": "speakers_updated",
            "motion_id": motion_id,
            "action": "removed"
        })
    except Exception:
        pass

    return {"message": "移除成功"}


# 发言名单重排序
def _reorder(db, query, ids):
    db.execute(text("BEGIN IMMEDIATE"))
    rows = {s.id: s for s in query}
    if not isinstance(ids, list) or not all(type(i) is int for i in ids) or len(ids) != len(rows) or set(ids) != set(rows):
        raise HTTPException(409, "名单已变化，请刷新")
    # Two passes avoid transient collisions when swapping unique positions.
    for i, sid in enumerate(ids, 1):
        rows[sid].order = -i
    db.flush()
    for i, sid in enumerate(ids, 1):
        rows[sid].order = i


@router.put("/motions/{motion_id}/speakers/reorder")
async def reorder_speakers(
    motion_id: int,
    data: dict,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """重排序发言名单：接收 speaker_ids 有序数组"""
    speaker_ids = data.get("speaker_ids", [])
    committee_id = get_staff_committee(current_user)
    motion = db.query(Motion).filter(
        Motion.id == motion_id,
        Motion.committee_id == committee_id
    ).first()
    if not motion:
        raise HTTPException(status_code=404, detail="动议不存在")

    _reorder(db, db.query(SpeakerEntry).filter_by(motion_id=motion_id), speaker_ids)
    db.commit()

    try:
        from services.websocket_manager import ws_manager
        await ws_manager.broadcast_committee(committee_id, {
            "type": "speakers_updated",
            "motion_id": motion_id,
            "action": "reordered"
        })
    except Exception:
        pass

    return {"message": "排序成功"}


@router.get("/motions/{motion_id}/timer-state")
def get_timer_state(
    motion_id: int,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """获取服务端持久化的计时器状态（用于页面切换后恢复）"""
    committee_id = get_staff_committee(current_user)
    motion = db.query(Motion).filter(
        Motion.id == motion_id,
        Motion.committee_id == committee_id
    ).first()
    if not motion or motion.status == "archived":
        raise HTTPException(status_code=404, detail="动议不存在")
    return _timer_state(motion)


def _timer_state(motion):
    unit = motion.timer_unit_remaining or 0
    total = motion.timer_total_remaining or 0
    elapsed = motion.timer_elapsed or 0
    running = bool(motion.timer_running)
    if running and motion.timer_updated_at:
        delta = max(0, int((datetime.now(timezone.utc) - motion.timer_updated_at).total_seconds()))
        limits = []
        if motion.total_duration:
            limits.append(total)
        if motion.unit_duration and motion.current_speaker_id:
            limits.append(unit)
        if limits and delta >= min(limits):
            delta = min(limits)
            running = False
        unit, total = max(0, unit - delta), max(0, total - delta)
        elapsed += delta
    return dict(running=running, unit_remaining=unit, total_remaining=total, elapsed=elapsed,
                version=motion.timer_version, unit_duration=motion.unit_duration,
                total_duration=motion.total_duration, updated_at=motion.timer_updated_at.isoformat() if motion.timer_updated_at else None)


def _reset_speaker_clock(motion, speaker_id):
    motion.timer_total_remaining = _timer_state(motion)["total_remaining"]
    motion.current_speaker_id = speaker_id
    motion.timer_version += 1
    motion.timer_running = 0
    motion.timer_unit_remaining = motion.unit_duration or 0
    motion.timer_elapsed = 0
    motion.timer_updated_at = datetime.now(timezone.utc)


@router.put("/motions/{motion_id}/timer-sync")
async def sync_timer(motion_id: int, data: dict, current_user: User = Depends(require_role("staff")),
                     db: Session = Depends(get_db)):
    motion = _motion(db, current_user, motion_id)
    if motion.status != "active":
        raise HTTPException(409, "动议已结束")
    if type(data.get("version")) is not int or type(data.get("running")) is not bool:
        raise HTTPException(422, "需要当前计时版本和运行状态")
    values = {}
    for key in ("unit_remaining", "total_remaining", "elapsed"):
        value = data.get(key)
        if type(value) is not int or value < 0:
            raise HTTPException(422, "时间必须是非负整数")
        values["timer_" + key] = value
    version = data["version"]
    values.update(timer_running=int(bool(data.get("running"))),
                  timer_updated_at=datetime.now(timezone.utc), timer_version=Motion.timer_version + 1)
    changed = db.query(Motion).filter_by(id=motion_id, timer_version=version, status="active").update(
        values, synchronize_session=False)
    if not changed:
        raise HTTPException(409, "计时器已由其他终端更新")
    db.commit()
    timer = _timer_state(motion)
    from services.websocket_manager import ws_manager
    await ws_manager.broadcast_committee(motion.committee_id, {
        "type": "timer_sync", "motion_id": motion_id, "timer": timer})
    return {"message": "synced", "version": version + 1}


@router.put("/motions/{motion_id}/speakers/{speaker_id}/start")
async def start_speaking(
    motion_id: int,
    speaker_id: int,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """开始发言"""
    db.execute(text("BEGIN IMMEDIATE"))
    motion = _motion(db, current_user, motion_id)
    speaker = db.query(SpeakerEntry).filter(
        SpeakerEntry.id == speaker_id,
        SpeakerEntry.motion_id == motion_id
    ).first()
    if not speaker:
        raise HTTPException(status_code=404, detail="发言者不存在")
    if motion.status != "active" or speaker.has_spoken:
        raise HTTPException(409, "动议或发言已经结束，请新增发言条目")
    _reset_speaker_clock(motion, speaker.id)
    timer = _timer_state(motion)
    db.commit()

    # WebSocket 广播：发言者变更
    try:
        from services.websocket_manager import ws_manager
        committee_id = get_staff_committee(current_user)
        await ws_manager.broadcast_committee(committee_id, {
            "type": "speakers_updated",
            "motion_id": motion_id,
            "action": "started", "timer": timer
        })
    except Exception:
        pass

    return {"message": "已开始", "timer": timer}


@router.put("/motions/{motion_id}/speakers/{speaker_id}/end")
async def end_speaking(
    motion_id: int,
    speaker_id: int,
    duration: int = 0,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """结束发言"""
    db.execute(text("BEGIN IMMEDIATE"))
    motion = _motion(db, current_user, motion_id)
    speaker = db.query(SpeakerEntry).filter(
        SpeakerEntry.id == speaker_id,
        SpeakerEntry.motion_id == motion_id
    ).first()
    if not speaker:
        raise HTTPException(status_code=404, detail="发言者不存在")
    if duration < 0:
        raise HTTPException(422, "时长不能为负")
    changed = db.query(SpeakerEntry).filter_by(id=speaker.id, has_spoken=0).update(
        {"has_spoken": 1, "duration": duration}, synchronize_session=False)
    if not changed:
        return {"message": "已结束"}
    committee_id = motion.committee_id
    if motion.current_speaker_id == speaker.id:
        _reset_speaker_clock(motion, None)
    db.add(SpeechRecord(delegation_id=speaker.delegation_id, delegate_id=speaker.delegate_id,
                        speaker_id=speaker.id, content=speaker.content, committee_id=committee_id,
                        motion_id=motion_id, duration=duration))
    db.commit()

    # WebSocket 广播：发言结束
    try:
        from services.websocket_manager import ws_manager
        await ws_manager.broadcast_committee(committee_id, {
            "type": "speakers_updated",
            "motion_id": motion_id,
            "action": "ended"
        })
    except Exception:
        pass

    return {"message": "已结束"}


class SpeakerContentUpdate(BaseModel):
    content: str


@router.put("/motions/{motion_id}/speakers/{speaker_id}/content")
def update_speaker_content(
    motion_id: int,
    speaker_id: int,
    data: SpeakerContentUpdate,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """更新发言内容"""
    db.execute(text("BEGIN IMMEDIATE"))
    _motion(db, current_user, motion_id)
    speaker = db.query(SpeakerEntry).filter(
        SpeakerEntry.id == speaker_id,
        SpeakerEntry.motion_id == motion_id
    ).first()
    if not speaker:
        raise HTTPException(status_code=404, detail="发言者不存在")
    if speaker.has_spoken:
        raise HTTPException(409, "发言已结束，不能覆盖历史笔记")
    speaker.content = data.content
    db.commit()
    return {"message": "更新成功"}


@router.get("/motions/{motion_id}/speakers/{speaker_id}")
def get_speaker_detail(
    motion_id: int,
    speaker_id: int,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """获取发言者详情（包括发言内容）"""
    _motion(db, current_user, motion_id)
    speaker = db.query(SpeakerEntry).filter(
        SpeakerEntry.id == speaker_id,
        SpeakerEntry.motion_id == motion_id
    ).first()
    if not speaker:
        raise HTTPException(status_code=404, detail="发言者不存在")
    delegation = db.query(Delegation).filter(Delegation.id == speaker.delegation_id).first()
    delegate = db.query(User).filter(User.id == speaker.delegate_id).first() if speaker.delegate_id else None
    return {
        "id": speaker.id,
        "motion_id": speaker.motion_id,
        "delegation_id": speaker.delegation_id,
        "delegation_name": delegation.name if delegation else "未知",
        "delegate_id": speaker.delegate_id,
        "delegate_name": delegate.username if delegate else None,
        "order": speaker.order,
        "has_spoken": speaker.has_spoken,
        "duration": speaker.duration,
        "content": speaker.content
    }


# ==================== 主发言名单 ====================
#
# 主发言名单独立于动议存在（每个会场一份），动议结束后显示的就是它；
# 新建动议后会议页切到该动议自己的发言名单，主发言名单保持不动。
# 动议进行中禁止改动主发言名单——它只在没有活跃动议时才可编辑。

class MainSpeakerAdd(BaseModel):
    delegation_id: int
    delegate_id: Optional[int] = None


def _main_speaker_dict(s: MainSpeaker) -> dict:
    delegation = s.delegation
    delegate = s.delegate
    return {
        "id": s.id,
        "committee_id": s.committee_id,
        "delegation_id": s.delegation_id,
        "delegation_name": delegation.name if delegation else "未知",
        "delegate_id": s.delegate_id,
        "delegate_name": delegate.username if delegate else None,
        "delegate_seat": delegate.seat if delegate else None,
        "order": s.order,
        # 前端复用发言名单的行渲染，补齐它用到的字段
        "has_spoken": 0,
        "duration": 0,
        "is_main": True,
        "content": s.content,
        "created_at": s.created_at.isoformat() if s.created_at else None,
    }


def _ensure_no_active_motion(db: Session, committee_id: int) -> None:
    active = db.query(Motion).filter(
        Motion.committee_id == committee_id,
        Motion.status == "active"
    ).first()
    if active:
        raise HTTPException(status_code=403, detail="动议进行中，无法修改主发言名单")


async def _broadcast_main_speakers(committee_id: int, action: str) -> None:
    try:
        from services.websocket_manager import ws_manager
        await ws_manager.broadcast_committee(committee_id, {
            "type": "main_speakers_updated",
            "action": action
        })
    except Exception:
        pass


@router.get("/main-speakers")
def list_main_speakers(
    current_user: User = Depends(require_feature("main_speakers", "staff")),
    db: Session = Depends(get_db)
):
    """获取主发言名单"""
    committee_id = get_staff_committee(current_user)
    rows = db.query(MainSpeaker).options(joinedload(MainSpeaker.delegation), joinedload(MainSpeaker.delegate)).filter(
        MainSpeaker.committee_id == committee_id
    ).order_by(MainSpeaker.order, MainSpeaker.id).all()
    return [_main_speaker_dict(s) for s in rows]


@router.post("/main-speakers")
async def add_main_speaker(
    data: MainSpeakerAdd,
    current_user: User = Depends(require_feature("main_speakers", "staff")),
    db: Session = Depends(get_db)
):
    """添加发言者到主发言名单"""
    db.execute(text("BEGIN IMMEDIATE"))
    committee_id = get_staff_committee(current_user)
    _ensure_no_active_motion(db, committee_id)

    _check_speaker(db, committee_id, data.delegation_id, data.delegate_id)
    max_order = db.query(func.max(MainSpeaker.order)).filter_by(committee_id=committee_id).scalar() or 0
    entry = MainSpeaker(
        committee_id=committee_id,
        delegation_id=data.delegation_id,
        delegate_id=data.delegate_id,
        order=max_order + 1
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    await _broadcast_main_speakers(committee_id, "created")
    return _main_speaker_dict(entry)


@router.delete("/main-speakers/{speaker_id}")
async def remove_main_speaker(
    speaker_id: int,
    current_user: User = Depends(require_feature("main_speakers", "staff")),
    db: Session = Depends(get_db)
):
    """从主发言名单移除"""
    committee_id = get_staff_committee(current_user)
    _ensure_no_active_motion(db, committee_id)

    entry = db.query(MainSpeaker).filter(
        MainSpeaker.id == speaker_id,
        MainSpeaker.committee_id == committee_id
    ).first()
    if not entry:
        raise HTTPException(status_code=404, detail="发言者不存在")
    db.delete(entry)
    db.commit()
    await _broadcast_main_speakers(committee_id, "removed")
    return {"message": "移除成功"}


@router.put("/main-speakers/reorder")
async def reorder_main_speakers(
    data: dict,
    current_user: User = Depends(require_feature("main_speakers", "staff")),
    db: Session = Depends(get_db)
):
    """重排序主发言名单：接收 speaker_ids 有序数组"""
    committee_id = get_staff_committee(current_user)
    _ensure_no_active_motion(db, committee_id)

    _reorder(db, db.query(MainSpeaker).filter_by(committee_id=committee_id), data.get("speaker_ids", []))
    db.commit()
    await _broadcast_main_speakers(committee_id, "reordered")
    return {"message": "排序成功"}


@router.put("/main-speakers/{speaker_id}/content")
def save_main_notes(speaker_id: int, data: SpeakerContentUpdate,
                    current_user: User = Depends(require_feature("main_speakers", "staff")),
                    db: Session = Depends(get_db)):
    row = db.query(MainSpeaker).filter_by(id=speaker_id, committee_id=get_staff_committee(current_user)).first()
    if not row:
        raise HTTPException(404, "发言人不存在")
    row.content = data.content
    db.commit()
    return {"message": "已保存"}


class MainUnitDuration(BaseModel):
    unit_duration: int


@router.get("/main-speakers/unit-duration")
def get_main_unit_duration(
    current_user: User = Depends(require_feature("main_speakers", "staff")),
    db: Session = Depends(get_db)
):
    """主发言名单的单位时长（秒）"""
    committee_id = get_staff_committee(current_user)
    committee = db.query(Committee).filter(Committee.id == committee_id).first()
    value = committee.main_unit_duration if committee and committee.main_unit_duration else 60
    return {"unit_duration": value}


@router.put("/main-speakers/unit-duration")
async def set_main_unit_duration(
    data: MainUnitDuration,
    current_user: User = Depends(require_feature("main_speakers", "staff")),
    db: Session = Depends(get_db)
):
    """调整主发言名单的单位时长（5–3600 秒）。

    与名单本身一样，动议进行中不允许修改。
    """
    committee_id = get_staff_committee(current_user)
    _ensure_no_active_motion(db, committee_id)

    committee = db.query(Committee).filter(Committee.id == committee_id).first()
    if not committee:
        raise HTTPException(status_code=404, detail="会场不存在")

    value = max(5, min(3600, int(data.unit_duration or 60)))
    committee.main_unit_duration = value
    db.commit()
    await _broadcast_main_speakers(committee_id, "duration_changed")
    return {"message": "已更新", "unit_duration": value}


# ==================== 局势更新 ====================

class UpdateCreate(BaseModel):
    title: str
    content: str
    type: str = "text"


@router.get("/updates")
def list_updates(
    keyword: str = None,
    current_user: User = Depends(require_feature("updates", "staff")),
    db: Session = Depends(get_db)
):
    """获取局势更新列表，支持关键字搜索（包括附件内容）"""
    
    committee_id = get_staff_committee(current_user)
    updates = db.query(Update).filter(Update.committee_id == committee_id).order_by(Update.created_at.desc()).all()
    
    if not keyword:
        return updates
    
    # 过滤匹配的结果
    result = []
    keyword_lower = keyword.lower()
    for u in updates:
        title_match = keyword_lower in (u.title or "").lower()
        content_match = keyword_lower in (u.content or "").lower()
        
        # 检查附件内容
        file_content_match = False
        if u.file_path and not (title_match or content_match):
            file_text = extract_text_from_file(u.file_path)
            file_content_match = keyword_lower in file_text.lower()
        
        if title_match or content_match or file_content_match:
            result.append(u)
    
    return result


@router.post("/updates")
async def create_update(
    data: UpdateCreate,
    current_user: User = Depends(require_feature("updates", "staff")),
    db: Session = Depends(get_db)
):
    # 只发布到当前所属会场，与文件发布保持一致
    committee_id = get_staff_committee(current_user)
    update = Update(
        committee_id=committee_id,
        sender_id=current_user.id,
        title=data.title,
        content=data.content,
        type=data.type,
        visibility=None  # 所有更新对所有代表可见
    )
    db.add(update)
    db.commit()

    # WS 广播：当前会场
    try:
        from services.websocket_manager import ws_manager
        await ws_manager.broadcast_committee(committee_id, {
            "type": "updates_changed",
            "action": "created"
        })
    except Exception:
        pass

    return {"message": "发布成功"}


@router.delete("/updates/{update_id}")
async def delete_update(
    update_id: int,
    current_user: User = Depends(require_feature("updates", "staff")),
    db: Session = Depends(get_db)
):
    # 与发布保持一致：只操作当前所属会场内的更新
    committee_id = get_staff_committee(current_user)
    update = db.query(Update).filter(
        Update.id == update_id,
        Update.committee_id == committee_id
    ).first()
    if not update:
        raise HTTPException(status_code=404, detail="更新不存在")
    if update.type == "file":
        raise HTTPException(409, "请从文件管理撤回文件")
    db.delete(update)
    db.commit()

    # WS 广播：当前会场
    try:
        from services.websocket_manager import ws_manager
        await ws_manager.broadcast_committee(committee_id, {
            "type": "updates_changed",
            "action": "deleted"
        })
    except Exception:
        pass

    return {"message": "删除成功"}


# ==================== 指令/文件管理 ====================

@router.get("/directives")
def list_directives(current_user: User = Depends(require_feature("directives", "staff")), db: Session = Depends(get_db)):
    committee_id = get_staff_committee(current_user)
    directives = db.query(Directive).filter(Directive.committee_id == committee_id).order_by(Directive.created_at.desc()).all()
    
    result = []
    for d in directives:
        delegation = db.query(Delegation).filter(Delegation.id == d.delegation_id).first()
        result.append({
            "id": d.id,
            "committee_id": d.committee_id,
            "delegation_id": d.delegation_id,
            "delegation_name": delegation.name if delegation else "未知",
            "drafter": d.drafter,
            "secrecy": d.secrecy,
            "content": d.content,
            "departments": d.departments or [],
            "status": d.status,
            "created_at": d.created_at.isoformat() if d.created_at else None
        })
    return result


@router.put("/directives/{directive_id}/status")
async def update_directive_status(
    directive_id: int,
    status: str,
    current_user: User = Depends(require_feature("directives", "staff")),
    db: Session = Depends(get_db)
):
    committee_id = get_staff_committee(current_user)
    directive = db.query(Directive).filter(
        Directive.id == directive_id,
        Directive.committee_id == committee_id
    ).first()
    if not directive:
        raise HTTPException(status_code=404, detail="指令不存在")
    if status not in {"unread", "pending_simulate", "simulated", "no_simulate"}:
        raise HTTPException(400, "指令状态无效")
    review = db.query(Review).filter_by(committee_id=committee_id, source=source_key("directive", directive)).first()
    if review and review.owner and review.owner != current_user.username:
        raise HTTPException(409, "请先在待办中心协调移交")
    if review:
        review.version += 1
        review.decision = None
    directive.status = status
    db.commit()
    from services.websocket_manager import ws_manager
    await ws_manager.send_to_committee_staff(committee_id, {"type": "inbox_changed"}, db)
    return {"message": "更新成功"}


@router.get("/documents")
def list_documents(
    keyword: str = None,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """获取文件列表，支持关键字搜索（包括 docx 附件内容）"""
    
    committee_id = get_staff_committee(current_user)
    docs = db.query(Document).filter(Document.committee_id == committee_id).order_by(Document.created_at.desc()).all()
    
    groups = {g.id: g for g in db.query(Delegation).filter(Delegation.committee_id == committee_id)}
    reviews = {r.source: r for r in db.query(Review).filter_by(committee_id=committee_id)}
    result = []
    for d in docs:
        # 如果有关键字，先检查是否匹配
        if keyword:
            keyword_lower = keyword.lower()
            title_match = keyword_lower in (d.title or "").lower()
            content_match = keyword_lower in (d.content or "").lower()
            
            # 解析 docx 附件内容
            file_content_match = False
            if d.file_path and not (title_match or content_match):
                file_text = extract_text_from_file(d.file_path)
                file_content_match = keyword_lower in file_text.lower()
            
            if not (title_match or content_match or file_content_match):
                continue
        
        delegation = groups.get(d.delegation_id)
        # 解析联署状态
        endorsements_info = []
        endorsement_data = d.endorsement_data or {}
        if d.endorsing_delegations:
            for ed_id in (d.endorsing_delegations or []):
                del_obj = groups.get(int(ed_id))
                edata = endorsement_data.get(str(ed_id), {})
                endorsements_info.append({
                    "delegation_id": int(ed_id),
                    "delegation_name": del_obj.name if del_obj else f"ID:{ed_id}",
                    "status": edata.get("status", "pending"),
                    "note": edata.get("note", ""),
                    "updated_at": edata.get("updated_at", "")
                })
        result.append({
            "id": d.id, "review": review.decision if (review := reviews.get(source_key("document", d))) else None,
            "type": "document", "revision": d.revision,
            "committee_id": d.committee_id,
            "delegation_id": d.delegation_id,
            "delegation_name": delegation.name if delegation else "未知",
            "drafter": d.drafter,
            "doc_type": d.doc_type,
            "title": d.title,
            "content": d.content,
            "departments": d.departments or [],
            "file_path": d.file_path,
            "secrecy": d.secrecy or "public",
            "published": d.published or False,
            "recalled": d.recalled or False,
            "endorsing_delegations": d.endorsing_delegations or [],
            "endorsement_data": d.endorsement_data or {},
            "endorsements_info": endorsements_info,
            "created_at": d.created_at.isoformat() if d.created_at else None
        })
    
    return result


class DocumentUpdate(BaseModel):
    title: Optional[str] = None
    content: Optional[str] = None
    doc_type: Optional[str] = None


@router.put("/documents/{doc_id}")
async def update_document(
    doc_id: int,
    data: DocumentUpdate,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """编辑文件"""
    db.execute(text("BEGIN IMMEDIATE"))
    committee_id = get_staff_committee(current_user)
    doc = db.query(Document).filter(
        Document.id == doc_id,
        Document.committee_id == committee_id
    ).first()
    if not doc:
        raise HTTPException(status_code=404, detail="文件不存在")
    fields = ("title", "content", "doc_type")
    changes = {key: getattr(data, key) for key in fields if getattr(data, key) is not None
               and getattr(doc, key) != getattr(data, key)}
    if changes:
        if doc.published or "doc_type" in changes:
            raise HTTPException(409, "已发布文件或文件类型变更请重新提交")
        doc.previous_versions = [*(doc.previous_versions or []), {
            **{key: getattr(doc, key) for key in fields},
            "revision": doc.revision, "endorsement_data": doc.endorsement_data,
        }]
        for key, value in changes.items():
            setattr(doc, key, value)
        doc.revision += 1
        doc.endorsement_data = {
            str(did): {"status": "pending", "note": "", "updated_at": datetime.now(timezone.utc).isoformat()}
            for did in (doc.endorsing_delegations or [])
        }
        db.commit()
        from services.websocket_manager import ws_manager
        await ws_manager.broadcast_committee(committee_id, {"type": "documents_changed"})
    return {"message": "更新成功"}


@router.put("/documents/{doc_id}/recall")
async def recall_document(
    doc_id: int,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """撤回文件（不删除，仅让代表不可见）"""
    db.execute(text("BEGIN IMMEDIATE"))
    committee_id = get_staff_committee(current_user)
    doc = db.query(Document).filter(
        Document.id == doc_id,
        Document.committee_id == committee_id
    ).first()
    if not doc:
        raise HTTPException(status_code=404, detail="文件不存在")
    doc.recalled = True
    db.query(Update).filter(Update.committee_id == committee_id,
                            Update.source_document_id == doc.id).update({Update.withdrawn: 1})
    db.commit()

    # WS 广播：文件撤回
    try:
        from services.websocket_manager import ws_manager
        await ws_manager.broadcast_committee(committee_id, {
            "type": "documents_changed",
            "action": "recalled",
            "doc_id": doc_id,
            # 带上操作者，前端据此避免给自己的操作弹提示
            "actor_id": current_user.id
        })
    except Exception:
        pass

    return {"message": "撤回成功"}


@router.put("/documents/{doc_id}/restore")
async def restore_document(
    doc_id: int,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """恢复撤回的文件"""
    db.execute(text("BEGIN IMMEDIATE"))
    committee_id = get_staff_committee(current_user)
    doc = db.query(Document).filter(
        Document.id == doc_id,
        Document.committee_id == committee_id
    ).first()
    if not doc:
        raise HTTPException(status_code=404, detail="文件不存在")
    doc.recalled = False
    db.query(Update).filter(Update.committee_id == committee_id,
                            Update.source_document_id == doc.id).update({Update.withdrawn: 0})
    db.commit()

    # WS 广播：文件恢复
    try:
        from services.websocket_manager import ws_manager
        await ws_manager.broadcast_committee(committee_id, {
            "type": "documents_changed",
            "action": "restored",
            "doc_id": doc_id,
            "actor_id": current_user.id
        })
    except Exception:
        pass

    return {"message": "恢复成功"}


class DirectPublish(BaseModel):
    title: str
    doc_type: str = "declaration"
    content: str = ""


@router.post("/publish-direct")
async def publish_direct(
    data: DirectPublish,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """主席团直接发布文件到会议文件"""
    # 只发布到当前所属会场，避免一条文件出现在学团可访问的所有会场里
    committee_id = get_staff_committee(current_user)

    # 类型显示名取自本委员会的文件类型配置，自定义类型也能正确展示
    committee = db.query(Committee).filter(Committee.id == committee_id).first()
    type_label = document_type_label(committee, data.doc_type)
    title = f"[{type_label}] {data.title}"
    content = f"主席团发布\n\n{data.content}"

    update = Update(
        committee_id=committee_id,
        sender_id=current_user.id,
        title=title,
        content=content,
        type="file",
        visibility=[]
    )
    db.add(update)
    db.commit()

    # WS 广播：当前会场
    try:
        from services.websocket_manager import ws_manager
        await ws_manager.broadcast_committee(committee_id, {
            "type": "updates_changed",
            "action": "created"
        })
    except Exception:
        pass

    return {"message": "发布成功"}


class PublishToUpdates(BaseModel):
    visibility: List[int] = []


@router.post("/documents/{doc_id}/publish")
async def publish_document_to_updates(
    doc_id: int,
    data: PublishToUpdates,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """将文件发布到会议文件（仅当前所属会场）"""
    db.execute(text("BEGIN IMMEDIATE"))
    committee_id = get_staff_committee(current_user)
    doc = db.query(Document).filter(
        Document.id == doc_id,
        Document.committee_id == committee_id
    ).first()
    if not doc:
        raise HTTPException(status_code=404, detail="文件不存在")

    if doc.recalled or doc.published:
        raise HTTPException(409, "文件已撤回或已发布")
    # 该委员会的文件类型配置（用于校验与显示名）
    committee = db.query(Committee).filter(Committee.id == doc.committee_id).first()
    type_cfg = find_document_type(committee, doc.doc_type) or {}

    # 强制联署且标为秘密的文件不能公开到会议文件
    if type_cfg.get("endorsement") == ENDORSEMENT_REQUIRED and doc.secrecy == "secret":
        raise HTTPException(status_code=403, detail="秘密且需强制联署的文件不能发布")

    # 获取代表团名称
    delegation = db.query(Delegation).filter(Delegation.id == doc.delegation_id).first()
    delegation_name = delegation.name if delegation else "未知"

    # 解析签署国家名称
    signing_names = []
    if doc.signing_countries:
        for cid in doc.signing_countries:
            c = db.query(Delegation).filter(Delegation.id == cid).first()
            if c:
                signing_names.append(c.name)

    type_label = document_type_label(committee, doc.doc_type)
    title = f"[{type_label}] {doc.title}"

    # 内容包含起草人和签署国家信息
    content_parts = [f"来源代表团：{delegation_name}", f"起草人：{doc.drafter}"]
    if signing_names:
        content_parts.append(f"签署国家：{'、'.join(signing_names)}")
    content_parts.append(f"\n{doc.content or ''}")
    content = "\n".join(content_parts)

    update = Update(
        committee_id=committee_id,
        sender_id=current_user.id,
        title=title,
        content=content,
        type="file",
        source_document_id=doc.id,
        file_path=doc.file_path,
        visibility=data.visibility
    )
    db.add(update)
    # 标记文档为已发布
    doc.published = True
    db.commit()

    # WS 广播：当前会场
    try:
        from services.websocket_manager import ws_manager
        await ws_manager.broadcast_committee(committee_id, {
            "type": "updates_changed",
            "action": "created"
        })
    except Exception:
        pass

    return {"message": "发布成功"}


# ==================== 发言记录 ====================

@router.get("/records")
def list_records(current_user: User = Depends(require_role("staff")), db: Session = Depends(get_db),
                 before_id: Optional[int] = Query(None, ge=1), limit: Optional[int] = Query(None, ge=1, le=200)):
    committee_id = get_staff_committee(current_user)
    rows = db.query(SpeechRecord, Delegation.name).outerjoin(
        Delegation, Delegation.id == SpeechRecord.delegation_id).filter(
        SpeechRecord.committee_id == committee_id).order_by(SpeechRecord.id.desc())
    if before_id is not None:
        rows = rows.filter(SpeechRecord.id < before_id)
    if limit is not None:
        rows = rows.limit(limit)
    return [dict(id=r.id, delegation_id=r.delegation_id, delegation_name=name or "未知",
                 legacy_unmatched=r.speaker_id is None,
                 duration=r.duration, speaker_id=r.speaker_id, delegate_id=r.delegate_id,
                 content=r.content, created_at=r.created_at.isoformat()) for r, name in rows]


@router.get("/records/stats")
def get_record_stats(current_user: User = Depends(require_role("staff")), db: Session = Depends(get_db)):
    count = func.count(SpeechRecord.id)
    rows = db.query(SpeechRecord.delegation_id, Delegation.name, count,
                    func.sum(SpeechRecord.duration)).outerjoin(
        Delegation, Delegation.id == SpeechRecord.delegation_id).filter(
        SpeechRecord.committee_id == get_staff_committee(current_user)).group_by(
        SpeechRecord.delegation_id, Delegation.name).order_by(count.desc()).all()
    return [dict(delegation_id=did, delegation_name=name or "未知", count=n, total_duration=seconds)
            for did, name, n, seconds in rows]


# ==================== 存档/恢复 ====================

import json
from pathlib import Path
from auto_save import atomic_write

ARCHIVE_DIR = str(DATA_DIR / "archives")
os.makedirs(ARCHIVE_DIR, exist_ok=True)


@router.post("/archive")
def archive_meeting(current_user: User = Depends(require_role("staff")), db: Session = Depends(get_db)):
    """存档当前会议状态"""
    db.connection().exec_driver_sql("BEGIN")
    committee_id = get_staff_committee(current_user)

    data = {
        "version": 2,
        "committee_id": committee_id,
        "committee_created": db.get(Committee, committee_id).created_at.isoformat(),
        "delegations": [],
        "agenda": [],
        "motions": [],
        "directives": [],
        "updates": [],
        "rollcall": []
    }

    # 代表团
    delegations = db.query(Delegation).options(joinedload(Delegation.members)).filter_by(committee_id=committee_id).all()
    for d in delegations:
        members = [m for m in d.members if m.role == "delegate"]
        data["delegations"].append({
            "id": d.id, "name": d.name,
            "members": [{"id": m.id, "username": m.username, "is_leader": m.is_leader} for m in members]
        })

    # 议程
    agenda = db.query(AgendaItem).filter(AgendaItem.committee_id == committee_id).all()
    data["agenda"] = [{"id": a.id, "title": a.title, "level": a.level, "order": a.order, "is_active": a.is_active} for a in agenda]

    # 动议
    motions = db.query(Motion).options(joinedload(Motion.speakers)).filter_by(committee_id=committee_id).all()
    for m in motions:
        speakers = m.speakers
        data["motions"].append({
            "id": m.id, "type": m.type, "topic": m.topic,
            "unit_duration": m.unit_duration, "total_duration": m.total_duration,
            "status": m.status,
            "speakers": [{"delegation_id": s.delegation_id, "has_spoken": s.has_spoken, "duration": s.duration} for s in speakers]
        })

    # 点名
    rollcall = db.query(RollCall).filter(RollCall.committee_id == committee_id).all()
    data["rollcall"] = [
        dict(delegation_id=r.delegation_id, delegate_id=r.delegate_id,
             session_id=r.session_id, is_present=r.is_present) for r in rollcall
    ]
    for model, key in ((Directive, "directives"), (Update, "updates")):
        data[key] = [dict(row) for row in db.execute(
            model.__table__.select().where(model.committee_id == committee_id)).mappings()]
    filename = f"archive_{committee_id}_{datetime.now():%Y%m%d_%H%M%S_%f}.json"
    atomic_write(Path(ARCHIVE_DIR) / filename, json.dumps(
        data, default=lambda dt: dt.isoformat(), ensure_ascii=False, indent=2).encode())

    return {"message": "存档成功", "filename": filename}


@router.get("/archives")
def list_archives(current_user: User = Depends(require_role("staff"))):
    """列出所有存档"""
    committee_id = get_staff_committee(current_user)
    files = []
    for f in os.listdir(ARCHIVE_DIR):
        if f.startswith(f"archive_{committee_id}_") and f.endswith(".json"):
            filepath = os.path.join(ARCHIVE_DIR, f)
            stat = os.stat(filepath)
            files.append({
                "filename": f,
                "size": stat.st_size,
                "created_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat()
            })
    return sorted(files, key=lambda x: x["created_at"], reverse=True)


@router.post("/archives/{filename}/restore")
async def restore_archive(
    filename: str,
    preview: bool = False,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """从存档恢复"""
    committee_id = get_staff_committee(current_user)
    from utils.security import safe_join
    filepath = safe_join(ARCHIVE_DIR, filename)
    if not os.path.exists(filepath):
        raise HTTPException(status_code=404, detail="存档不存在")

    try:
        data = json.loads(Path(filepath).read_bytes())
    except (ValueError, OSError):
        raise HTTPException(422, "无法读取存档，点名未修改")
    if not isinstance(data, dict) or data.get("committee_id") != committee_id:
        raise HTTPException(403, "该存档不属于当前委员会")
    if data.get("version") != 2 or data.get("committee_created") != db.get(Committee, committee_id).created_at.isoformat():
        raise HTTPException(409, "旧版或其他会场存档不能覆盖当前点名")
    db.execute(text("BEGIN IMMEDIATE"))
    rows = data.get("rollcall")
    if not isinstance(rows, list):
        raise HTTPException(422, "缺少点名记录")
    roster = dict(db.query(User.id, User.delegation_id).join(
        Delegation, Delegation.id == User.delegation_id).filter(
        Delegation.committee_id == committee_id, User.role == "delegate").all())
    archived_roster = {(u["id"], g["id"], u["username"]) for g in data.get("delegations", [])
                       for u in g.get("members", [])}
    active_roster = {(u.id, u.delegation_id, u.username) for u in db.query(User).filter(User.id.in_(roster.keys()))}
    if archived_roster != active_roster:
        raise HTTPException(409, "代表名单已变化，不能覆盖点名")
    seen = set()
    for row in rows:
        if (not isinstance(row, dict) or type(row.get("delegate_id")) is not int
                or row["delegate_id"] not in roster or row["delegate_id"] in seen
                or roster[row["delegate_id"]] != row.get("delegation_id")
                or type(row.get("session_id")) is not int or type(row.get("is_present")) is not bool):
            raise HTTPException(409, "点名记录重复、缺失或代表归属已变化，未覆盖")
        seen.add(row["delegate_id"])
    current = db.query(RollCall).filter(RollCall.committee_id == committee_id)
    if preview:
        return {"before": current.filter(RollCall.is_present.is_(True)).count(),
                "after": sum(row["is_present"] for row in rows), "total": len(roster)}
    current.delete()
    for row in rows:
        db.add(RollCall(committee_id=committee_id, delegate_id=row["delegate_id"],
                        delegation_id=row["delegation_id"], session_id=row["session_id"],
                        is_present=row["is_present"]))
    db.commit()
    from services.websocket_manager import ws_manager
    await ws_manager.broadcast_committee(committee_id, {"type": "rollcall_updated", "scope": "all"})
    return {"message": "恢复成功"}


# ==================== 主席团发布的文件 ====================

@router.put("/staff-files/{file_id}/status")
async def set_file_status(file_id: int, withdrawn: bool, current_user: User = Depends(require_role("staff")),
                          db: Session = Depends(get_db)):
    from services.websocket_manager import ws_manager
    cid = get_staff_committee(current_user)
    row = db.query(Update).filter_by(id=file_id, committee_id=cid, type="file", source_document_id=None).first()
    if not row:
        raise HTTPException(404, "发布记录不存在")
    row.withdrawn = int(withdrawn)
    db.commit()
    await ws_manager.broadcast_committee(cid, {"type": "updates_changed"})
    return {"withdrawn": withdrawn}


@router.get("/staff-files")
def list_staff_files(keyword: str = "", current_user: User = Depends(require_role("staff")), db: Session = Depends(get_db)):
    """获取主席团发布的文件（Updates with type=file）"""
    committee_id = get_staff_committee(current_user)
    
    staff_files = db.query(Update).filter(
        Update.committee_id == committee_id,
        Update.type == "file", Update.source_document_id.is_(None)
    ).order_by(Update.created_at.desc()).all()
    
    result = []
    senders = {u.id: u for u in db.query(User).filter(User.id.in_({f.sender_id for f in staff_files}))}
    for f in staff_files:
        if keyword and keyword.lower() not in (f.title + (f.content or "")).lower():
            if not f.file_path or keyword.lower() not in extract_text_from_file(f.file_path).lower():
                continue
        sender = senders.get(f.sender_id)
        result.append({
            "id": f.id,
            "type": "staff_file", "recalled": bool(f.withdrawn), "published": True,
            "delegation_name": "主席团或旧版发布", "doc_type": "会议文件",
            "drafter": sender.username if sender else "未知",
            "title": f.title,
            "content": f.content,
            "file_path": f.file_path,
            "created_at": f.created_at.isoformat() if f.created_at else None
        })
    return result


# ==================== 文件上传/下载 ====================

UPLOAD_DIR = str(DATA_DIR / "uploads")


@router.post("/upload-file")
async def upload_file(
    file: UploadFile = File(...),
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """独立上传只进入会场暂存区，不进入发布目录或自动快照。"""
    from utils.security import save_upload_safely
    staging = DATA_DIR / "staging" / str(get_staff_committee(current_user))
    filename = await save_upload_safely(file, str(staging), uuid.uuid4().hex)
    return {"filename": filename, "original_name": file.filename}


@router.post("/publish-with-file")
async def publish_with_file(
    title: str = Form(...),
    doc_type: str = Form("declaration"),
    content: str = Form(""),
    file: UploadFile = File(None),
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """主席团发布带附件的文件（仅当前所属会场）"""
    # 只发布到当前所属会场
    committee_id = get_staff_committee(current_user)
    
    file_path = None
    if file and file.filename:
        from utils.security import save_upload_safely
        file_path = await save_upload_safely(file, UPLOAD_DIR, uuid.uuid4().hex)
    
    committee = db.query(Committee).filter(Committee.id == committee_id).first()
    type_label = document_type_label(committee, doc_type)
    update_title = f"[{type_label}] {title}"
    update_content = f"主席团发布\n\n{content}" if content else "主席团发布"
    
    update = Update(
        committee_id=committee_id,
        sender_id=current_user.id,
        title=update_title,
        content=update_content,
        type="file",
        file_path=file_path,
        visibility=[]
    )
    db.add(update)
    db.commit()

    # WS 广播：当前会场
    try:
        from services.websocket_manager import ws_manager
        await ws_manager.broadcast_committee(committee_id, {
            "type": "updates_changed",
            "action": "created"
        })
    except Exception:
        pass

    return {"message": "发布成功"}


@router.get("/download/{filename}")
def download_file(
    filename: str,
    db: Session = Depends(get_db),
    credentials: HTTPAuthorizationCredentials = Depends(HTTPBearer(auto_error=False)),
):
    """下载文件（仅接受 Authorization 头，避免 token 进入 URL / 访问日志）"""
    from utils.security import safe_join, original_display_name
    from services import get_user_from_token

    raw_token = credentials.credentials if credentials else None
    if not raw_token:
        raise HTTPException(status_code=401, detail="缺少认证凭据")

    user = get_user_from_token(raw_token, db)
    if user.role not in ("staff", "admin"):
        raise HTTPException(status_code=403, detail="权限不足")

    filepath = safe_join(UPLOAD_DIR, filename)
    if not os.path.exists(filepath) and user.role == "staff":
        folder = DATA_DIR / "staging" / str(get_staff_committee(user))
        staged = safe_join(str(folder), filename)
        if os.path.isfile(staged):
            return FileResponse(staged, filename=original_display_name(filename))
    if not os.path.exists(filepath):
        raise HTTPException(status_code=404, detail="文件不存在")

    # 归属校验：学团只能下载本委员会相关文件
    if user.role == "staff":
        from models.document import Document
        from models.update import Update

        staff_committee_ids = get_staff_committee_list(user)
        owned = db.query(Document).filter(Document.file_path == filename).all()
        owned += db.query(Update).filter(Update.file_path == filename).all()
        if not owned:
            raise HTTPException(403, "文件未关联会场")
        if owned:
            allowed = any(
                (getattr(item, "committee_id", None) in staff_committee_ids)
                for item in owned
            )
            if not allowed:
                raise HTTPException(status_code=403, detail="无权下载此文件")

    original_name = original_display_name(filename)
    return FileResponse(filepath, filename=original_name)


# ==================== 时间线管理 ====================

from datetime import date as date_type, timedelta

class TimelineUpdate(BaseModel):
    conference_date: Optional[str] = None  # 格式: "2026-05-18"
    days_per_hour: Optional[float] = None  # 每现实小时 = x会议天


@router.get("/timeline")
def get_timeline(
    current_user: User = Depends(require_feature("timeline", "staff")),
    db: Session = Depends(get_db)
):
    """获取当前委员会的时间线设置"""
    committee_id = get_staff_committee(current_user)
    from models.timeline import Timeline
    
    timeline = db.query(Timeline).filter(Timeline.committee_id == committee_id).first()
    if not timeline:
        return {
            "conference_date": None,
            "days_per_hour": None,
            "current_date": None,
            "last_updated": None
        }
    
    # 计算当前会议日期
    now = datetime.now(timezone.utc)
    elapsed_hours = (now - timeline.last_updated).total_seconds() / 3600
    elapsed_days = elapsed_hours * timeline.hours_per_day
    current_date = timeline.conference_date + timedelta(days=elapsed_days)
    
    return {
        "conference_date": timeline.conference_date.isoformat(),
        "days_per_hour": timeline.hours_per_day,
        "current_date": current_date.isoformat(),
        "server_time": datetime.now(timezone.utc).isoformat(),
        "last_updated": timeline.last_updated.isoformat()
    }


@router.put("/timeline")
async def update_timeline(
    data: TimelineUpdate,
    current_user: User = Depends(require_feature("timeline", "staff")),
    db: Session = Depends(get_db)
):
    """更新时间线设置"""
    committee_id = get_staff_committee(current_user)
    from models.timeline import Timeline

    timeline = db.query(Timeline).filter(Timeline.committee_id == committee_id).first()

    # 解析日期
    new_date = None
    if data.conference_date:
        try:
            new_date = date_type.fromisoformat(data.conference_date)
        except ValueError:
            raise HTTPException(status_code=400, detail="日期格式错误，请使用 YYYY-MM-DD 格式")

    if not timeline:
        # 创建新的时间线
        now = datetime.now(timezone.utc)
        timeline = Timeline(
            committee_id=committee_id,
            conference_date=new_date or date_type.today(),
            hours_per_day=data.days_per_hour if data.days_per_hour is not None else 1.0,
            last_updated=now
        )
        db.add(timeline)
    else:
        # 更新现有时间线
        now = datetime.now(timezone.utc)

        if new_date is not None or data.days_per_hour is not None:
            # 先根据当前流速计算到现在的会议日期
            elapsed_hours = (now - timeline.last_updated).total_seconds() / 3600
            elapsed_days = elapsed_hours * timeline.hours_per_day
            current_date = timeline.conference_date + timedelta(days=elapsed_days)

            # 应用新的设置
            if new_date is not None:
                timeline.conference_date = new_date
            else:
                timeline.conference_date = current_date

            if data.days_per_hour is not None:
                timeline.hours_per_day = data.days_per_hour

            timeline.last_updated = now

    db.commit()
    db.refresh(timeline)

    # 返回更新后的当前日期
    elapsed_hours = (datetime.now(timezone.utc) - timeline.last_updated).total_seconds() / 3600
    elapsed_days = elapsed_hours * timeline.hours_per_day
    current_date = timeline.conference_date + timedelta(days=elapsed_days)

    # WS 广播：时间线更新
    try:
        from services.websocket_manager import ws_manager
        await ws_manager.broadcast_committee(committee_id, {
            "type": "timeline_changed",
            "conference_date": timeline.conference_date.isoformat(),
            "days_per_hour": timeline.hours_per_day,
            "current_date": current_date.isoformat()
        })
    except Exception:
        pass

    return {
        "conference_date": timeline.conference_date.isoformat(),
        "days_per_hour": timeline.hours_per_day,
        "current_date": current_date.isoformat(),
        "server_time": datetime.now(timezone.utc).isoformat(),
        "last_updated": timeline.last_updated.isoformat()
    }


# ==================== 学团切换会场 ====================

class SwitchCommitteeRequest(BaseModel):
    committee_id: int


@router.post("/switch-committee")
def switch_committee(
    data: SwitchCommitteeRequest,
    current_user: User = Depends(require_role("staff")),
    db: Session = Depends(get_db)
):
    """学团切换当前工作会场"""
    from sqlalchemy import text
    from database import engine
    
    # 验证该委员会属于该学团
    with engine.connect() as conn:
        result = conn.execute(
            text("SELECT 1 FROM staff_committees WHERE staff_id = :sid AND committee_id = :cid"),
            {"sid": current_user.id, "cid": data.committee_id}
        )
        if not result.first():
            raise HTTPException(status_code=403, detail="您无权访问此委员会")
    
    committee = db.query(Committee).filter(Committee.id == data.committee_id).first()
    if not committee:
        raise HTTPException(status_code=404, detail="委员会不存在")
    
    # 更新用户的当前委员会
    current_user.committee_id = data.committee_id
    db.commit()
    
    return {
        "message": f"已切换到委员会: {committee.name}",
        "committee_id": committee.id,
        "committee_name": committee.name,
        "features": committee.features or []
    }
