"""One consistent read of the committee for each chair-only export."""
import io
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Literal
from xml.sax.saxutils import escape

from fastapi import APIRouter, Depends, Response
from sqlalchemy import text
from sqlalchemy.orm import Session, selectinload

from database import get_db
from models import (AgendaItem, Committee, Delegation, Directive, Document, Minute, Motion, Review,
                    RollCall, SpeechRecord, Update, User, Vote)
from routers.chair import staff
from routers.inbox import endorsement
from models.workspace import source_key
from routers.staff import get_staff_committee

router = APIRouter(prefix="/api/staff", tags=["会议报告"])
TZ = timezone(timedelta(hours=8))
MOTIONS = {"moderated_caucus": "有主持核心磋商", "unmoderated_caucus": "自由辩论",
           "free_caucus": "自由磋商", "speakers_list": "轮席发言"}
STATUS = {"active": "进行中", "ended": "已结束", "archived": "已归档", "deleted": "已归档",
          "passed": "通过", "failed": "未通过", "voting": "表决中", "pending": "待开始",
          "pending_simulate": "待推演", "simulated": "已推演", "no_simulate": "不推演", "unread": "未读"}


def stamp(dt):
    return dt.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S") if dt else "—"


def collect(db, cid, internal):
    room = db.get(Committee, cid)
    features = room.features or []

    def rows(model):
        return db.query(model).filter_by(committee_id=cid).order_by(model.id).all()

    groups = {g.id: g.name for g in rows(Delegation)}
    people = {p.id: p.seat or p.username for p in db.query(User).filter(
        User.role == "delegate", User.delegation_id.in_(groups)).order_by(User.id)}
    speeches = rows(SpeechRecord)
    counts = Counter(s.delegation_id for s in speeches)
    duration = Counter()
    for s in speeches:
        duration[s.delegation_id] += s.duration or 0
    calls = rows(RollCall)
    sections = {
        "会议概览": (["项目", "内容"], [
            ["委员会", room.name], ["生成时间（北京时间）", stamp(datetime.now(TZ))],
            ["范围", "主席内部 · 含机密信息" if internal else "常规 · 不含主席笔记、指令和非公开文件"],
            ["议事规则", room.procedure_rules or "未填写"], ["代表团", len(groups)], ["代表", len(people)],
            ["发言次数", len(speeches)], ["发言总秒数", sum(duration.values())]]),
        "点名": (["轮次", "代表团", "席位", "出席", "更新时间"], [
            [r.session_id, groups.get(r.delegation_id), people.get(r.delegate_id, "团级记录"),
             "是" if r.is_present else "否", stamp(r.updated_at)] for r in calls]),
        "发言统计": (["代表团", "次数", "累计秒数"], [[name, counts[k], duration[k]] for k, name in groups.items()]),
    }
    marked = {r.delegate_id for r in calls}
    for u in db.query(User).filter(User.id.in_(people)).order_by(User.id):
        if u.id not in marked:
            sections["点名"][1].append(["—", groups[u.delegation_id], people[u.id], "未点名", "—"])
    if "agenda" in features:
        sections["议程"] = (["顺序", "层级", "标题", "当前"], [
            [a.order, a.level, a.title, "是" if a.is_active else ""] for a in sorted(rows(AgendaItem), key=lambda x: x.order)])
    motions = rows(Motion)
    sections["动议"] = (["编号", "时间", "类型", "主题", "提出方", "单次秒数", "总秒数", "状态"], [
        [m.id, stamp(m.created_at), MOTIONS.get(m.type, m.type), m.topic, groups.get(m.proposer_delegation_id),
         m.unit_duration, m.total_duration, STATUS.get(m.status, m.status)] for m in motions])
    sections["发言记录"] = (["时间", "动议编号", "代表团", "席位", "秒数", "内容"], [
        [stamp(s.created_at), s.motion_id or ("主名单" if s.main_run else "旧记录"), groups.get(s.delegation_id),
         people.get(s.delegate_id), s.duration, s.content if internal else "略"] for s in speeches])
    votes = []
    for v in db.query(Vote).options(selectinload(Vote.records)).filter_by(committee_id=cid).order_by(Vote.id):
        tally = Counter(r.choice for r in v.records if r.can_vote and not r.is_observer)
        rule = {"simple_majority": "简单多数", "qualified_majority": "特定多数"}.get(v.rule, v.rule)
        if v.rule == "custom":
            rule = f"自定义比例 {(v.custom_rule or {}).get('threshold', '—')}"
        votes.append([stamp(v.created_at), v.title, rule, tally["yes"], tally["no"], tally["abstain"],
                      tally[None], STATUS.get(v.status, v.status)])
    sections["表决"] = (["时间", "议题", "规则", "赞成", "反对", "弃权", "未投", "结果"], votes)
    docs = []
    reviews = {r.source: r.decision for r in rows(Review)}
    for d in rows(Document):
        if not internal and (not d.published or d.recalled or d.secrecy != "public"):
            continue
        docs.append([stamp(d.created_at), d.title, groups.get(d.delegation_id), d.revision,
                     endorsement(d), reviews.get(source_key("document", d)) if internal else "",
                     "撤回" if d.recalled else "已发布" if d.published else "未发布"])
    sections["文件与联署"] = (["提交时间", "文件名", "提交方", "版本", "联署", "内部审核", "发布状态"], docs)
    if internal:
        sections["主席纪要"] = (["时间", "主题", "发言人", "记录人", "内容"], [
            [stamp(m.created_at), m.topic, m.speaker, m.author, m.content] for m in rows(Minute)])
        if "directives" in features:
            sections["指令"] = (["时间", "提交方", "起草人", "密级", "状态", "内容"], [
                [stamp(d.created_at), groups.get(d.delegation_id), d.drafter, d.secrecy,
                 STATUS.get(d.status, d.status), d.content] for d in rows(Directive)])
    if "updates" in features:
        sections["局势更新"] = (["时间", "标题", "状态", "内容"], [
            [stamp(u.created_at), u.title, "已撤回" if u.withdrawn else "有效", u.content]
            for u in rows(Update) if internal or (not u.withdrawn and not u.visibility and not u.source_document_id)])
    return room.name, sections


def clean(value):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", str(value)) if value is not None else ""


def workbook(name, sections, out):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    wb = Workbook()
    wb.remove(wb.active)
    for title, (header, data) in sections.items():
        sheet = wb.create_sheet(title)
        sheet.freeze_panes = "A2"
        sheet.append(header)
        for col, cell in enumerate(sheet[1], 1):
            cell.font = Font(color="FFFFFF", bold=True)
            cell.fill = PatternFill("solid", fgColor="174661")
            sheet.column_dimensions[get_column_letter(col)].width = 65 if cell.value == "内容" else 24
        row = 1
        for values in data:
            # Excel truncates cells at 32767 characters. Keep continuation rows.
            chunks = [[v] if isinstance(v, int) else
                      [clean(v)[i:i+30000] for i in range(0, len(clean(v)), 30000)] or [""] for v in values]
            for i in range(max(map(len, chunks))):
                row += 1
                for j, parts in enumerate(chunks, 1):
                    value = parts[i] if i < len(parts) else ""
                    cell = sheet.cell(row, j, value)
                    if isinstance(value, str):
                        cell.data_type = "s"
                    cell.alignment = Alignment(wrap_text=True, vertical="top")
        sheet.auto_filter.ref = sheet.dimensions
    wb.save(out)


def lines(sections):
    for title, (header, data) in sections.items():
        yield True, f"{title}  ·  {len(data)}"
        if not data:
            yield False, "暂无记录"
        for values in data:
            yield False, "   |   ".join(f"{h}：{clean(v)}" for h, v in zip(header, values) if v not in (None, ""))


def word(name, sections, out):
    from docx import Document as Word
    from docx.oxml.ns import qn
    doc = Word()
    for key in ("Normal", "Heading 1", "Title"):
        style = doc.styles[key]
        style.font.name = "Calibri"
        style.element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
    doc.add_heading(clean(name) + " · 会议报告", 0)
    for heading, value in lines(sections):
        if heading:
            doc.add_heading(value, 1)
        else:
            doc.add_paragraph(value)
    doc.save(out)


def pdf(name, sections, out):
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate, Paragraph
    face = "STSong-Light"
    pdfmetrics.registerFont(UnicodeCIDFont(face))
    doc = SimpleDocTemplate(out, pagesize=A4, leftMargin=42, rightMargin=42, topMargin=46, bottomMargin=46)
    heading = ParagraphStyle("header", fontName=face, fontSize=16, leading=23, textColor="#174661",
                             wordWrap="CJK", spaceAfter=10, spaceBefore=10, keepWithNext=True)
    normal = ParagraphStyle("row", fontName=face, fontSize=10, leading=16, wordWrap="CJK", spaceAfter=7)
    story = [Paragraph(escape(clean(name)) + " · 会议报告", heading)]
    for head, row in lines(sections):
        story.append(Paragraph(escape(row).replace("\n", "<br/>"), heading if head else normal))

    def page(canvas, doc):
        canvas.setFont(face, 9)
        canvas.drawRightString(545, 24, f"MUNITY     /     {doc.page}")
    doc.build(story, onFirstPage=page, onLaterPages=page)


@router.get("/report/{fmt}")
def report(fmt: Literal["docx", "pdf", "xlsx"], internal: bool = False, user: User = Depends(staff),
           db: Session = Depends(get_db)):
    db.execute(text("BEGIN"))
    name, sections = collect(db, get_staff_committee(user), internal)
    db.rollback()
    out = io.BytesIO()
    renderer, mime = {
        "docx": (word, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        "xlsx": (workbook, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        "pdf": (pdf, "application/pdf"),
    }[fmt]
    renderer(name, sections, out)
    return Response(out.getvalue(), media_type=mime, headers={
        "Cache-Control": "no-store", "Content-Disposition": f"attachment; filename=meeting-report.{fmt}"})
