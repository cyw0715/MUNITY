from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form
from fastapi.responses import FileResponse
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.orm import Session
from typing import List
from pydantic import BaseModel
from datetime import datetime, timezone
import os
from config import DATA_DIR
import uuid
import logging
from database import get_db
from models.user import User
from models.delegation import Delegation
from models.committee import Committee
from models.directive import Directive
from models.document import Document
from models.update import Update
from services import require_role, require_feature
from models.agenda import AgendaItem
from utils.document_types import (
    find_document_type,
    resolve_document_types,
    ENDORSEMENT_REQUIRED,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/delegate", tags=["代表"])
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


def get_delegate_info(current_user: User) -> tuple:
    """获取代表所属委员会和代表团"""
    if not current_user.delegation_id:
        raise HTTPException(status_code=400, detail="您尚未分配到任何代表团")
    return current_user.delegation_id


def drafter_display_name(current_user: User, delegation) -> str:
    """起草人默认值：「代表团 · 席位」，比登录账号更贴合会议场景。

    席位或代表团缺失时逐级退化，最终退回账号，保证不会为空。
    """
    parts = [getattr(delegation, "name", None), getattr(current_user, "seat", None)]
    parts = [p for p in parts if p]
    if parts:
        return " · ".join(parts)
    return current_user.username or ""


def recalled_file_paths(db: Session, committee_id: int) -> set:
    """本委员会内「已撤回文件」对应的存储文件名集合。

    文件发布到会议文件时只生成一条 type="file" 的 Update，二者仅以 file_path 关联；
    而撤回只改 Document.recalled。因此读取端必须据此过滤，
    否则代表仍能在会议文件/局势更新里看到并下载已撤回的文件。
    恢复（recalled=False）后会自动重新可见。
    """
    if not committee_id:
        return set()
    rows = db.query(Document.file_path).filter(
        Document.committee_id == committee_id,
        Document.recalled.is_(True),
        Document.file_path.isnot(None)
    ).all()
    return {r[0] for r in rows if r[0]}


# ==================== 提交指令 ====================

class DirectiveCreate(BaseModel):
    drafter: str
    secrecy: str = "public"  # public / secret
    content: str = ""
    departments: List[str] = []  # 涉及部门


@router.post("/directives")
async def submit_directive(
    data: DirectiveCreate,
    current_user: User = Depends(require_feature("directives", "delegate")),
    db: Session = Depends(get_db)
):
    delegation_id = get_delegate_info(current_user)
    delegation = db.query(Delegation).filter(Delegation.id == delegation_id).first()
    if not delegation:
        raise HTTPException(status_code=400, detail="代表团不存在")

    # 验证涉及部门
    if not data.departments:
        raise HTTPException(status_code=400, detail="请至少选择一个涉及部门")

    directive = Directive(
        committee_id=delegation.committee_id,
        delegation_id=delegation_id,
        drafter=data.drafter or drafter_display_name(current_user, delegation),
        secrecy=data.secrecy,
        content=data.content,
        departments=data.departments
    )
    db.add(directive)
    db.commit()

    # 通知本委员会学团：有新的指令待处理（学团端据此点亮「指令管理」提示）
    try:
        from services.websocket_manager import ws_manager
        await ws_manager.send_to_committee_staff(delegation.committee_id, {
            "type": "directives_changed",
            "action": "created",
            "directive_id": directive.id
        }, db)
    except Exception:
        pass

    return {"message": "提交成功"}


@router.get("/directives")
def list_my_directives(current_user: User = Depends(require_feature("directives", "delegate")), db: Session = Depends(get_db)):
    """代表查看自己提交的指令。

    不返回 status：指令的处理进度（未读/推演与否）是学团内部工作流，
    代表端不应查询，故显式挑字段而非直接序列化模型。
    """
    delegation_id = get_delegate_info(current_user)
    directives = db.query(Directive).filter(
        Directive.delegation_id == delegation_id
    ).order_by(Directive.created_at.desc()).all()
    return [{
        "id": d.id,
        "committee_id": d.committee_id,
        "delegation_id": d.delegation_id,
        "drafter": d.drafter,
        "secrecy": d.secrecy,
        "content": d.content,
        "departments": d.departments or [],
        "created_at": d.created_at.isoformat() if d.created_at else None,
    } for d in directives]


# ==================== 提交文件 ====================

class DocumentCreate(BaseModel):
    drafter: str
    doc_type: str  # declaration / memorandum / agreement
    title: str
    content: str = ""
    signing_countries: List[int] = []  # 签署国家（代表团ID列表，协定专用）
    secrecy: str = "public"  # public / secret（协定专用）


@router.post("/documents")
async def submit_document(
    drafter: str = Form(""),
    doc_type: str = Form("declaration"),
    title: str = Form(""),
    content: str = Form(""),
    secrecy: str = Form("public"),
    departments: str = Form("[]"),
    endorsing_delegations: str = Form("[]"),
    file: UploadFile = File(None),
    current_user: User = Depends(require_role("delegate")),
    db: Session = Depends(get_db)
):
    delegation_id = get_delegate_info(current_user)
    delegation = db.query(Delegation).filter(Delegation.id == delegation_id).first()
    if not delegation:
        raise HTTPException(status_code=400, detail="代表团不存在")

    import json

    # 该委员会的文件类型配置决定本次提交需要哪些字段
    committee = db.query(Committee).filter(Committee.id == delegation.committee_id).first()
    type_cfg = find_document_type(committee, doc_type)
    if not type_cfg:
        available = "、".join(t["name"] for t in resolve_document_types(committee)) or "（无）"
        raise HTTPException(status_code=400, detail=f"未知的文件类型，当前可选：{available}")

    need_endorsement = type_cfg["endorsement"] != "none"
    require_endorsement = type_cfg["endorsement"] == ENDORSEMENT_REQUIRED

    # 解析联署代表团；类型不需要联署时忽略传入值
    endorsing_list = json.loads(endorsing_delegations) if endorsing_delegations else []
    if not need_endorsement:
        endorsing_list = []

    # 非阁首代表提交需联署文件时，自动将本代表团加入联署名单（使其阁首能审批）
    if endorsing_list and not current_user.is_leader:
        if delegation_id not in endorsing_list:
            endorsing_list.insert(0, delegation_id)

    if require_endorsement and not endorsing_list:
        raise HTTPException(status_code=400, detail=f"「{type_cfg['name']}」必须选择联署代表团")

    # 解析涉及部门；类型不启用该项时不校验也不落库
    department_list = []
    if type_cfg["need_departments"]:
        department_list = json.loads(departments) if departments else []
        if not department_list:
            raise HTTPException(status_code=400, detail=f"「{type_cfg['name']}」必须选择涉及部门")
    # 类型未启用密级时一律按公开处理
    if not type_cfg["need_secrecy"]:
        secrecy = "public"

    endorsement_data = {}
    now_str = datetime.now(timezone.utc).isoformat()
    if endorsing_list:
        for ed_id in endorsing_list:
            endorsement_data[str(ed_id)] = {"status": "pending", "note": "", "updated_at": now_str}

    # 处理文件上传：与学团端统一走 save_upload_safely。
    # 原先直接拼 uuid_原始文件名，中文标点会原样存盘，下载时被 safe_join 判为非法文件名。
    file_path = None
    if file and file.filename:
        from utils.security import save_upload_safely
        file_path = await save_upload_safely(file, UPLOAD_DIR, uuid.uuid4().hex)

    document = Document(
        committee_id=delegation.committee_id,
        delegation_id=delegation_id,
        drafter=drafter or drafter_display_name(current_user, delegation),
        doc_type=doc_type,
        title=title,
        content=content,
        departments=department_list or None,
        file_path=file_path,
        signing_countries=None,
        secrecy=secrecy,
        endorsing_delegations=endorsing_list if endorsing_list else None,
        endorsement_data=endorsement_data if endorsement_data else None
    )
    db.add(document)
    db.commit()

    # WS 广播：向委员会成员通知文件变更，向联署国阁首推送审批通知
    try:
        from services.websocket_manager import ws_manager
        await ws_manager.broadcast_committee(delegation.committee_id, {
            "type": "documents_changed"
        })
        if endorsing_list:
            # 向联署代表团各成员发送通知
            for ed_id in endorsing_list:
                await ws_manager.send_to_delegation(ed_id, {
                    "type": "endorsement_new",
                    "doc_id": document.id,
                    "title": document.title,
                    "doc_type": document.doc_type,
                    "delegation_name": delegation.name
                }, db)
    except Exception:
        pass

    return {"message": "提交成功"}


@router.get("/documents")
def list_my_documents(current_user: User = Depends(require_role("delegate")), db: Session = Depends(get_db)):
    """本代表团提交过的文件。

    不过滤 recalled：代表应当能回顾自己提交过的历史记录（含被学团撤回的），
    撤回只影响其他代表团看到的可见性。
    """
    delegation_id = get_delegate_info(current_user)
    rows = db.query(Document).filter(
        Document.delegation_id == delegation_id
    ).order_by(Document.created_at.desc()).all()
    fields = ("id", "delegation_id", "drafter", "doc_type", "title", "content", "revision",
              "departments", "file_path", "signing_countries", "secrecy", "published",
              "recalled", "endorsing_delegations", "created_at")
    return [{key: getattr(row, key) for key in fields} for row in rows]


# ==================== 联署管理 ====================

@router.get("/endorsements")
def list_endorsements(
    current_user: User = Depends(require_role("delegate")),
    db: Session = Depends(get_db)
):
    """获取当前代表需要审批的联署列表（仅阁首）"""
    if not current_user.is_leader:
        raise HTTPException(status_code=403, detail="只有阁首才能查看联署审批")
    
    delegation_id = get_delegate_info(current_user)
    delegation = db.query(Delegation).filter(Delegation.id == delegation_id).first()
    
    # 不做 recalled / published 过滤：撤回只影响代表端可见性，发布是学团放行的旁路，
    # 都不应让阁首失去联署审批入口。可见性只取决于「同会场 + 本代表团在联署名单里」。
    documents = db.query(Document).filter(
        Document.committee_id == delegation.committee_id,
        Document.endorsing_delegations != None
    ).all()
    
    result = []
    for d in documents:
        ed_ids = d.endorsing_delegations or []
        if delegation_id not in ed_ids:
            continue
        del_obj = db.query(Delegation).filter(Delegation.id == d.delegation_id).first()
        endorsement_data = d.endorsement_data or {}
        my_status = endorsement_data.get(str(delegation_id), {})
        result.append({
            "id": d.id,
            "title": d.title,
            "doc_type": d.doc_type,
            "drafter": d.drafter,
            "delegation_name": del_obj.name if del_obj else "未知",
            "content": d.content,
            "departments": d.departments or [],
            "file_path": d.file_path, "revision": d.revision,
            "secrecy": d.secrecy or "public",
            "status": my_status.get("status", "pending"),
            "note": my_status.get("note", ""),
            "updated_at": my_status.get("updated_at", ""),
            "created_at": d.created_at.isoformat() if d.created_at else None
        })
    return result


@router.put("/endorsements/{doc_id}")
async def review_endorsement(
    doc_id: int,
    data: dict,
    current_user: User = Depends(require_role("delegate")),
    db: Session = Depends(get_db)
):
    """阁首审批联署：通过或拒绝"""
    from sqlalchemy import text
    db.execute(text("BEGIN IMMEDIATE"))
    if not current_user.is_leader:
        raise HTTPException(status_code=403, detail="只有阁首才能审批联署")
    delegation_id = get_delegate_info(current_user)
    status = data.get("status")
    note = data.get("note", "")
    if status not in ("approved", "rejected"):
        raise HTTPException(status_code=400, detail="状态必须为 approved 或 rejected")
    doc = db.query(Document).filter(Document.id == doc_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="文件不存在")
    if data.get("revision", 1) != doc.revision:
        raise HTTPException(409, "文件已修订，请刷新后重新审批")
    if delegation_id not in (doc.endorsing_delegations or []):
        raise HTTPException(status_code=403, detail="当前代表团不在联署名单中")
    endorsement_data = doc.endorsement_data or {}
    endorsement_data[str(delegation_id)] = {"status": status, "note": note, "updated_at": datetime.now(timezone.utc).isoformat()}
    doc.endorsement_data = endorsement_data
    from sqlalchemy.orm.attributes import flag_modified
    flag_modified(doc, "endorsement_data")
    db.commit()

    # WS 广播：通知文件变更，通知提交方联署审批结果
    from services.websocket_manager import ws_manager
    
    # 广播到委员会所有在线用户（文件变更通知）
    try:
        await ws_manager.broadcast_committee(doc.committee_id, {
            "type": "documents_changed"
        })
    except Exception as e:
        logger.error(f"review_endorsement broadcast_committee error: {e}")
    
    # 推送到学团成员（文件变更通知，兜底）
    try:
        await ws_manager.send_to_committee_staff(doc.committee_id, {
            "type": "documents_changed"
        }, db)
    except Exception as e:
        logger.error(f"review_endorsement send_to_committee_staff error: {e}")
    
    # 通知文件提交方代表团
    try:
        await ws_manager.send_to_delegation(doc.delegation_id, {
            "type": "endorsement_reviewed",
            "doc_id": doc.id,
            "title": doc.title,
        }, db)
    except Exception as e:
        logger.error(f"review_endorsement send_to_delegation error: {e}")

    # 检查联署是否已全部完成
    endorsing_list = doc.endorsing_delegations or []
    all_approved = True
    any_rejected = False
    for ed_id in endorsing_list:
        ed_key = str(int(ed_id))
        edata = endorsement_data.get(ed_key, {})
        estatus = edata.get("status", "pending")
        if estatus == "rejected":
            any_rejected = True
            all_approved = False
            break
        elif estatus != "approved":
            all_approved = False
    if all_approved or any_rejected:
        result_type = "approved" if all_approved else "rejected"
        label = "已全部通过" if all_approved else "未通过（有代表团拒绝联署）"
        logger.info(f"联署完成: doc={doc.id} title={doc.title} result={result_type}")
        # 仅推送到学团端（不对代表开放）
        try:
            await ws_manager.send_to_committee_staff(doc.committee_id, {
                "type": "endorsement_completed",
                "doc_id": doc.id,
                "title": doc.title,
                "result": result_type,
                "label": label
            }, db)
        except Exception as e:
            logger.error(f"review_endorsement endorsement_completed error: {e}")
    else:
        logger.info(f"联署尚未完成: doc={doc.id}, 已审批={len([k for k,v in (endorsement_data or {}).items() if v.get('status') in ('approved','rejected')])}/{len(endorsing_list)}")

    return {"message": "审批成功"}


@router.get("/endorsements/my-status")
def list_my_endorsement_status(
    current_user: User = Depends(require_role("delegate")),
    db: Session = Depends(get_db)
):
    """查看当前代表团提交的文件的联署情况。

    只返回参与联署的代表团名单，不返回各自的审批结果：
    某个国家是否通过/拒绝属于该联署方与学团之间的事，提交方不应看到。
    """
    delegation_id = get_delegate_info(current_user)
    documents = db.query(Document).filter(
        Document.delegation_id == delegation_id,
        Document.endorsing_delegations != None,
        Document.recalled == False
    ).all()
    result = []
    for d in documents:
        del_objs = []
        for ed_id in (d.endorsing_delegations or []):
            del_obj = db.query(Delegation).filter(Delegation.id == int(ed_id)).first()
            del_objs.append({
                "delegation_id": int(ed_id),
                "delegation_name": del_obj.name if del_obj else f"ID:{ed_id}",
            })
        result.append({
            "id": d.id,
            "title": d.title,
            "doc_type": d.doc_type,
            "endorsements": del_objs,
            "created_at": d.created_at.isoformat() if d.created_at else None
        })
    return result


# ==================== 接收局势更新 ====================

@router.get("/updates")
def list_updates_for_me(
    keyword: str = None,
    current_user: User = Depends(require_feature("updates", "delegate")),
    db: Session = Depends(get_db)
):
    """获取局势更新（包括文本和文件类型），支持关键字搜索（包括附件内容）"""
    from utils.file_parser import extract_text_from_file
    
    delegation_id = get_delegate_info(current_user)
    delegation = db.query(Delegation).filter(Delegation.id == delegation_id).first()
    if not delegation:
        raise HTTPException(status_code=400, detail="代表团不存在")

    # 获取所有类型的更新（文本和文件）
    all_updates = db.query(Update).filter(
        Update.withdrawn == 0,
        Update.committee_id == delegation.committee_id
    ).order_by(Update.created_at.desc()).all()

    recalled = recalled_file_paths(db, delegation.committee_id)
    result = []
    for u in all_updates:
        # 已撤回文件对应的更新不再对代表可见
        if u.file_path and u.file_path in recalled:
            continue
        if not u.visibility or current_user.id in u.visibility:
            # 如果有关键字，检查是否匹配
            if keyword:
                keyword_lower = keyword.lower()
                title_match = keyword_lower in (u.title or "").lower()
                content_match = keyword_lower in (u.content or "").lower()
                
                # 检查附件内容
                file_content_match = False
                if u.file_path and not (title_match or content_match):
                    file_text = extract_text_from_file(u.file_path)
                    file_content_match = keyword_lower in file_text.lower()
                
                if not (title_match or content_match or file_content_match):
                    continue
            
            result.append({
                "id": u.id,
                "title": u.title,
                "content": u.content,
                "type": u.type,
                "file_path": u.file_path,
                "created_at": u.created_at.isoformat()
            })
    return result


# ==================== 会议文件 ====================

@router.get("/meeting-files")
def list_meeting_files_for_me(
    keyword: str = None,
    current_user: User = Depends(require_role("delegate")),
    db: Session = Depends(get_db)
):
    """获取会议文件（仅文件类型），支持关键字搜索（包括 docx 附件内容）"""
    from utils.file_parser import extract_text_from_file
    
    delegation_id = get_delegate_info(current_user)
    delegation = db.query(Delegation).filter(Delegation.id == delegation_id).first()
    if not delegation:
        raise HTTPException(status_code=400, detail="代表团不存在")

    # 只获取文件类型的更新
    all_updates = db.query(Update).filter(
        Update.withdrawn == 0,
        Update.committee_id == delegation.committee_id,
        Update.type == "file"
    ).order_by(Update.created_at.desc()).all()

    recalled = recalled_file_paths(db, delegation.committee_id)
    result = []
    for u in all_updates:
        # 已撤回的文件不再出现在会议文件页
        if u.file_path and u.file_path in recalled:
            continue
        if not u.visibility or current_user.id in u.visibility:
            # 如果有关键字，检查是否匹配
            if keyword:
                keyword_lower = keyword.lower()
                title_match = keyword_lower in (u.title or "").lower()
                content_match = keyword_lower in (u.content or "").lower()
                
                # 解析 docx 附件内容
                file_content_match = False
                if u.file_path and not (title_match or content_match):
                    file_text = extract_text_from_file(u.file_path)
                    file_content_match = keyword_lower in file_text.lower()
                
                if not (title_match or content_match or file_content_match):
                    continue
            
            result.append({
                "id": u.id,
                "title": u.title,
                "content": u.content,
                "file_path": u.file_path,
                "created_at": u.created_at.isoformat()
            })
    return result


# ==================== 代表信息 ====================

@router.get("/delegations")
def list_delegations(current_user: User = Depends(require_role("delegate")), db: Session = Depends(get_db)):
    """获取当前委员会的所有代表团（用于签署国家选择）"""
    delegation = db.query(Delegation).filter(Delegation.id == current_user.delegation_id).first()
    if not delegation:
        return []
    return db.query(Delegation).filter(Delegation.committee_id == delegation.committee_id).all()


@router.get("/me")
def get_me(current_user: User = Depends(require_role("delegate")), db: Session = Depends(get_db)):
    delegation = db.query(Delegation).filter(Delegation.id == current_user.delegation_id).first()
    from models.committee import Committee
    committee = db.query(Committee).filter(Committee.id == delegation.committee_id).first() if delegation else None
    return {
        "id": current_user.id,
        "username": current_user.username,
        "role": current_user.role,
        "seat": current_user.seat,
        "is_leader": current_user.is_leader,
        "delegation_id": current_user.delegation_id,
        "delegation_name": delegation.name if delegation else None,
        "committee_features": committee.features if committee else [],
        "committee_id": committee.id if committee else None,
        "logo_icon": committee.logo_icon if committee else None,
        "logo_image": committee.logo_image if committee else None,
        "display_title": committee.display_title if committee else None,
        "document_types": resolve_document_types(committee),
        "document_types_configured": bool(committee.document_types_configured) if committee else False
    }
# ==================== 文件上传/下载 ====================

UPLOAD_DIR = str(DATA_DIR / "uploads")


@router.post("/upload-document")
async def upload_document(
    file: UploadFile = File(...),
    current_user: User = Depends(require_role("delegate")),
    db: Session = Depends(get_db)
):
    """代表上传docx文件"""
    from utils.security import save_upload_safely

    delegation_id = get_delegate_info(current_user)
    delegation = db.query(Delegation).filter(Delegation.id == delegation_id).first()
    if not delegation:
        raise HTTPException(status_code=400, detail="代表团不存在")

    filename = await save_upload_safely(file, UPLOAD_DIR, uuid.uuid4().hex)

    document = Document(
        committee_id=delegation.committee_id,
        delegation_id=delegation_id,
        drafter=drafter_display_name(current_user, delegation),
        doc_type="file",
        title=file.filename,
        content="",
        file_path=filename
    )
    db.add(document)
    db.commit()

    return {"message": "上传成功", "filename": filename}


@router.get("/download/{filename}")
def download_file(
    filename: str,
    db: Session = Depends(get_db),
    credentials: HTTPAuthorizationCredentials = Depends(HTTPBearer(auto_error=False)),
):
    """下载文件（仅接受 Authorization 头，避免 token 进入 URL / 访问日志）"""
    from utils.security import safe_join, original_display_name
    from services import get_user_from_token
    from models.document import Document
    from models.update import Update

    raw_token = credentials.credentials if credentials else None
    if not raw_token:
        raise HTTPException(status_code=401, detail="缺少认证凭据")

    user = get_user_from_token(raw_token, db)
    if user.role not in ("delegate", "staff", "admin"):
        raise HTTPException(status_code=403, detail="权限不足")

    filepath = safe_join(UPLOAD_DIR, filename)
    if not os.path.exists(filepath):
        raise HTTPException(status_code=404, detail="文件不存在")

    if user.role == "delegate":
        # 代表的委员会归属来自代表团，而非 User.committee_id
        delegation = db.query(Delegation).filter(Delegation.id == user.delegation_id).first() if user.delegation_id else None
        my_committee = delegation.committee_id if delegation else user.committee_id
        docs = db.query(Document).filter(Document.file_path == filename).all()
        updates = db.query(Update).filter(Update.file_path == filename).all()
        # 阁首对「本代表团在联署名单里」的文件始终可下载：
        # 撤回只影响代表端可见性，不应妨碍阁首查看内容来完成联署审批。
        is_endorsement_leader = bool(user.is_leader and user.delegation_id and my_committee) and any(
            d.committee_id == my_committee
            and any(int(x) == user.delegation_id for x in (d.endorsing_delegations or []))
            for d in docs
        )
        # 本代表团自己提交的文件同样始终可下载：代表应能回顾自己的历史提交
        is_own_submission = bool(user.delegation_id) and any(
            d.delegation_id == user.delegation_id for d in docs
        )
        # 已撤回的文件不允许下载（即使拿到了文件名）；
        # 阁首的联署文件、以及本代表团自己的提交除外
        if not (is_endorsement_leader or is_own_submission) and filename in recalled_file_paths(db, my_committee):
            raise HTTPException(status_code=403, detail="该文件已被撤回")
        visible = any(u.committee_id == my_committee and not u.withdrawn
                      and (not u.visibility or user.id in u.visibility) for u in updates)
        if not (is_endorsement_leader or is_own_submission or visible):
            raise HTTPException(403, "无权下载此文件")
    elif user.role == "staff":
        from routers.staff import download_file as staff_download
        return staff_download(filename, db, credentials)

    original_name = original_display_name(filename)
    return FileResponse(filepath, filename=original_name)


# ==================== 议程查看 ====================

@router.get("/agenda", response_model=List[AgendaItemOut])
def list_agenda(current_user: User = Depends(require_feature("agenda", "delegate")), db: Session = Depends(get_db)):
    """代表查看议程（只读）"""
    delegation_id = get_delegate_info(current_user)
    delegation = db.query(Delegation).filter(Delegation.id == delegation_id).first()
    if not delegation:
        raise HTTPException(status_code=400, detail="代表团不存在")
    return db.query(AgendaItem).filter(
        AgendaItem.committee_id == delegation.committee_id
    ).order_by(AgendaItem.order).all()


# ==================== 代表信息 ====================

# ==================== 时间线查看 ====================

from datetime import timedelta

@router.get("/timeline")
def get_delegate_timeline(
    current_user: User = Depends(require_feature("timeline", "delegate")),
    db: Session = Depends(get_db)
):
    """代表查看当前会议日期"""
    delegation_id = get_delegate_info(current_user)
    delegation = db.query(Delegation).filter(Delegation.id == delegation_id).first()
    if not delegation:
        raise HTTPException(status_code=400, detail="代表团不存在")
    
    from models.timeline import Timeline
    timeline = db.query(Timeline).filter(Timeline.committee_id == delegation.committee_id).first()
    
    if not timeline:
        return {
            "has_timeline": False,
            "conference_date": None,
            "days_per_hour": None,
            "current_date": None
        }
    
    # 计算当前会议日期
    now = datetime.now(timezone.utc)
    elapsed_hours = (now - timeline.last_updated).total_seconds() / 3600
    elapsed_days = elapsed_hours * timeline.hours_per_day
    current_date = timeline.conference_date + timedelta(days=elapsed_days)
    
    return {
        "has_timeline": True,
        "server_time": now.isoformat(),
        "last_updated": timeline.last_updated.isoformat(),
        "conference_date": timeline.conference_date.isoformat(),
        "days_per_hour": timeline.hours_per_day,
        "current_date": current_date.isoformat()
    }
