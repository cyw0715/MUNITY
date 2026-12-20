"""Admin-only XLSX setup. Preview and commit use identical parsers and validation."""
import io
import hashlib
from zipfile import ZipFile

from fastapi import APIRouter, Depends, HTTPException, UploadFile, Form, Response
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import text
from sqlalchemy.orm import Session

from database import get_db
from models import AgendaItem, Committee, Delegation, User
from models.user import staff_committee_association
from services import require_role, hash_password, validate_password_strength
from utils.document_types import BUILTIN_KEY_BY_NAME

router = APIRouter(prefix="/api/admin/setup", tags=["整场初始化"])
admin = require_role("admin")
HEADERS = {
    "委员会": ["委员会", "功能（逗号分隔）", "议事规则", "主发言秒数", "已有学团账号（逗号分隔）"],
    "代表团": ["委员会", "代表团", "英文缩写"],
    "代表": ["委员会", "代表团", "用户名", "初始密码", "席位", "阁首"],
    "议程": ["委员会", "标题", "层级"],
    "动议类型": ["委员会", "名称", "需要名单", "单位秒数", "总秒数"],
    "文件类型": ["委员会", "名称", "联署", "保密选项", "部门选项"],
}
FEATURES = {"议程": "agenda", "指令": "directives", "局势更新": "updates",
            "时间线": "timeline", "主发言名单": "main_speakers"}
ENDORSE = {"必需": "required", "可选": "optional", "无": "none"}
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.get("/template")
def template(user: User = Depends(admin)):
    wb = Workbook()
    sheet = wb.active
    sheet.title = "填写说明"
    for line in [
        "仅创建新委员会。按工作表顺序填写，第一行保留，空白行忽略。每个委员会可配置多个代表团。",
        "功能可填 " + "、".join(FEATURES) + "，用逗号分隔。议事规则填供主席查阅的文本。学团账号选填，必须已存在。",
        "代表团英文缩写选填。每位代表一行，账号全站唯一。请为每人填写独立强密码，妥善保管并在发放后安全处理工作簿。",
        "阁首、需要名单、保密选项、部门选项均填 是 或 否。议程按顺序填，层级 1 至 5，相邻最多深入一级。",
        "动议计时按秒填，0 表示不启用。联署填 必需、可选 或 无。类型表不填时使用内置默认，填写后使用该会场的完整列表。",
        "示例（仅供参考，不会导入）",
    ]:
        sheet.append([line])
    sheet.column_dimensions["A"].width = 130
    for key, example in zip(HEADERS, [
        "安理会 | 议程,指令,局势更新,主发言名单 | 简单多数 | 60 | ",
        "安理会 | 中国 | CHN", "安理会 | 中国 | delegate01 | 自行设置 | A01 | 是",
        "安理会 | 开幕 | 1", "安理会 | 有主持核心磋商 | 是 | 60 | 600", "安理会 | 声明 | 可选 | 否 | 否",
    ]):
        sheet.append([key + "    " + example])
        tab = wb.create_sheet(key)
        tab.append(HEADERS[key])
        tab.freeze_panes = "A2"
        for cell in tab[1]:
            cell.fill = PatternFill("solid", fgColor="194967")
            cell.font = Font(color="FFFFFF", bold=True)
            col = tab.column_dimensions[get_column_letter(cell.column)]
            col.width = 32
            col.number_format = "@"
    out = io.BytesIO()
    wb.save(out)
    return Response(out.getvalue(), media_type=XLSX,
                    headers={"Content-Disposition": "attachment; filename=munity-setup.xlsx"})


def parse(raw):
    try:
        with ZipFile(io.BytesIO(raw)) as z:
            if len(z.infolist()) > 100 or sum(i.file_size for i in z.infolist()) > 12 * 1024**2:
                raise HTTPException(413, "工作簿解压后过大")
        wb = load_workbook(io.BytesIO(raw), read_only=True, keep_links=False)
        rows = {}
        if set(wb.sheetnames) - set(HEADERS) - {"填写说明"}:
            raise HTTPException(400, "请使用标准模板，不要添加工作表")
        for key, headers in HEADERS.items():
            if key not in wb.sheetnames:
                raise HTTPException(400, f"缺少工作表「{key}」")
            tab = wb[key]
            if (tab.max_column or 0) > 20 or (tab.max_row or 0) > 5001:
                raise HTTPException(400, f"{key} 超出单表 5000 行限制")
            rows[key] = []
            for n, cells in enumerate(tab.iter_rows(max_row=tab.max_row or 5001, max_col=20), 1):
                if key == "代表" and n > 1 and cells[3].value is not None:
                    password = cells[3].value
                    if not isinstance(password, str) or password != password.strip():
                        raise HTTPException(400, f"代表 第 {n} 行初始密码须为文本且首尾无空格")
                if any(c.data_type in ("f", "e") for c in cells):
                    raise HTTPException(400, f"{key} 第 {n} 行不能含公式或错误值")
                values = [str(c.value).strip() if c.value is not None else "" for c in cells]
                if any(values[len(headers):]):
                    raise HTTPException(400, f"{key} 第 {n} 行有额外列")
                values = values[:len(headers)]
                if n == 1:
                    if values != headers:
                        raise HTTPException(400, f"{key} 表头不匹配")
                elif any(values):
                    rows[key].append((n, values))
        wb.close()
        return rows
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(400, "无法解析工作簿，请下载标准 xlsx 模板重新填写") from None


def split(value):
    return list(dict.fromkeys(x.strip() for x in value.replace("，", ",").split(",") if x.strip()))


def prepare(rows, db):
    rooms = {}
    groups = {}
    people = []
    agenda = []
    accounts = {name for name, in db.query(User.username)}
    chairs = dict(db.query(User.username, User.id).filter_by(role="staff").all())
    existing = {name for name, in db.query(Committee.name)}
    levels = {}
    assignments = {}

    def require(condition, message):
        if not condition:
            raise HTTPException(400, f"{sheet} 第 {n} 行 · {message}")

    def flag(s):
        require(s in ("是", "否"), "开关须填写是或否")
        return s == "是"

    def number(s, low=0, high=86400):
        require(s.isdecimal() and len(s) <= 6 and low <= int(s) <= high, f"请输入 {low} 至 {high} 的整数")
        return int(s)

    if not rows["委员会"]:
        raise HTTPException(400, "请至少填写一个委员会")
    for sheet, data in rows.items():
        for n, (name, *fields) in data:
            require(name and len(name) <= 100, "缺少委员会名称或名称过长")
            if sheet == "委员会":
                features, rules, seconds, owners = fields
                require(name not in existing and name not in rooms, "委员会已存在或重复")
                require(all(key in FEATURES for key in split(features)), "功能名称不正确")
                require(all(key in chairs for key in split(owners)), "学团账号不存在")
                assignments[name] = [chairs[key] for key in split(owners)]
                rooms[name] = Committee(name=name, features=[FEATURES[k] for k in split(features)],
                                        procedure_rules=rules, main_unit_duration=number(seconds or "60", 5, 3600),
                                        motion_types=[], document_types=[])
                continue
            require(name in rooms, "未在委员会工作表中定义")
            room = rooms[name]
            key = (name, fields[0])
            if sheet == "代表团":
                group, short = fields
                require(group and len(group) <= 100 and len(short) <= 32 and key not in groups, "代表团为空、重复或过长")
                groups[key] = Delegation(name=group, abbreviation=short)
            elif sheet == "代表":
                group, username, password, seat, leader = fields
                require(key in groups, "代表团不存在")
                require(username and len(username) <= 50 and username not in accounts, "账号为空、过长或重复")
                require(seat and len(seat) <= 100, "席位为空或过长")
                try:
                    validate_password_strength(password)
                except HTTPException as exc:
                    require(False, exc.detail)
                accounts.add(username)
                people.append((key, username, password, seat, flag(leader)))
            elif sheet == "议程":
                title, depth = fields
                level = number(depth, 1, 5)
                require(title and len(title) <= 200 and level <= levels.get(name, 0) + 1, "标题或层级错误")
                require("agenda" in room.features, "请在委员会表启用议程")
                levels[name] = level
                agenda.append((name, title, level))
            else:
                label = fields[0]
                items = room.motion_types if sheet == "动议类型" else room.document_types
                require(label and len(label) <= 30 and not any(i["name"] == label for i in items), "类型为空、过长或重复")
                if sheet == "动议类型":
                    unit, total = map(number, fields[2:])
                    require(not total or unit <= total, "单位时长超过总时长")
                    items.append(dict(name=label, need_speakers_list=flag(fields[1]), need_unit_duration=bool(unit),
                                      need_total_duration=bool(total), default_unit_duration=unit, default_total_duration=total))
                    room.motion_types_configured = True
                else:
                    require(fields[1] in ENDORSE, "联署须填必需、可选或无")
                    items.append(dict(name=label, key=BUILTIN_KEY_BY_NAME.get(label), endorsement=ENDORSE[fields[1]],
                                      need_secrecy=flag(fields[2]), need_departments=flag(fields[3])))
                    room.document_types_configured = True
    return rooms, groups, people, agenda, assignments


@router.post("/import")
def setup(file: UploadFile, confirm: str = Form(""), user: User = Depends(admin), db: Session = Depends(get_db)):
    raw = file.file.read(3 * 1024**2 + 1)
    if len(raw) > 3 * 1024**2:
        raise HTTPException(413, "工作簿限 3 MiB")
    digest = hashlib.sha256(raw).hexdigest()
    if confirm and digest != confirm:
        raise HTTPException(409, "文件已更换，请重新预览")
    rows = parse(raw)
    rooms, groups, people, agenda, assignments = prepare(rows, db)
    result = dict(rooms=list(rooms), counts={k: len(v) for k, v in rows.items()}, digest=digest)
    if not confirm:
        return result
    # Expensive password hashing must not monopolize SQLite's write lock.
    passwords = {u: hash_password(p) for _, u, p, _, _ in people}
    db.rollback()
    db.execute(text("BEGIN IMMEDIATE"))
    rooms, groups, people, agenda, assignments = prepare(rows, db)
    db.add_all(rooms.values())
    db.flush()
    for room, ids in assignments.items():
        for sid in ids:
            db.execute(staff_committee_association.insert().values(staff_id=sid, committee_id=rooms[room].id))
    for (room, _), group in groups.items():
        group.committee_id = rooms[room].id
        db.add(group)
    db.flush()
    for key, username, _, seat, leader in people:
        db.add(User(username=username, password_hash=passwords[username], role="delegate", seat=seat,
                    is_leader=leader, delegation_id=groups[key].id, created_by=user.id))
    positions = {}
    for room, title, level in agenda:
        positions[room] = positions.get(room, 0) + 1
        db.add(AgendaItem(committee_id=rooms[room].id, title=title, level=level, order=positions[room]))
    db.commit()
    from services.websocket_manager import ws_manager
    for sid in {sid for ids in assignments.values() for sid in ids}:
        ids = db.query(staff_committee_association.c.committee_id).filter_by(staff_id=sid)
        ws_manager.refresh_user(sid, [v for v, in ids])
    return result
