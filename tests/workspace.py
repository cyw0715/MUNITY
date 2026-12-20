"""In-process end-to-end checks of chair workflows. Run with python tests/workspace.py."""
import io
import os
import json
import tempfile
import secrets
import sys
from pathlib import Path
from uuid import uuid4

from docx import Document as Word
from openpyxl import load_workbook
from fastapi.testclient import TestClient

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "backend"))
temp = tempfile.TemporaryDirectory()
password = secrets.token_urlsafe(18)
os.environ.update(MUNITY_DATA_DIR=temp.name, DATABASE_URL="sqlite:///" + Path(temp.name, "work.db").as_posix(),
                  SECRET_KEY=secrets.token_hex(32), ENV="production",
                  DEFAULT_ADMIN_USERNAME="admin", DEFAULT_ADMIN_PASSWORD=password)
import main
import auto_save
from database import engine

main.on_startup()
cli = TestClient(main.app)


def request(auth, method, path, status=200, **params):
    response = cli.request(method, "/api/" + path, headers=auth, **params)
    assert response.status_code == status, (method, path, response.status_code, response.text[:120])
    if "json" in response.headers["content-type"]:
        return response.json()
    return response.content


def login(name):
    d = request({}, "POST", "auth/login", json=dict(username=name, password=password))
    return {"Authorization": "Bearer " + d["access_token"]}


def test():
    admin = login("admin")
    for name in ("chair", "other"):
        request(admin, "POST", "admin/staff", json=dict(username=name, role="staff", password=password))
    wb = load_workbook(io.BytesIO(request(admin, "GET", "admin/setup/template")))
    wb["委员会"].append(["海事会议", "议程,指令,局势更新,主发言名单", "自由磋商", 60, "chair,other"])
    wb["代表团"].append(["海事会议", "中国", "CHN"])
    wb["代表"].append(["海事会议", "中国", "alice", password, "A01", "是"])
    wb["代表"].append(["海事会议", "中国", "bob", password, "A02", "否"])
    wb["议程"].append(["海事会议", "交流", 1])
    wb["动议类型"].append(["海事会议", "讨论", "是", 30, 180])
    wb["文件类型"].append(["海事会议", "声明", "可选", "否", "否"])

    def upload(digest="", status=200):
        buf = io.BytesIO()
        wb.save(buf)
        return request(admin, "POST", "admin/setup/import", status, files={"file": ("test.xlsx", buf.getvalue())},
                       data={"confirm": digest})

    wb["议程"]["C2"] = 3
    upload(status=400)
    wb["议程"]["C2"] = 1
    prev = upload()
    assert password not in str(prev) and not request(admin, "GET", "admin/committees")
    upload("bad", 409)
    buf = io.BytesIO()
    wb.save(buf)
    import hashlib
    payload = buf.getvalue()
    request(admin, "POST", "admin/setup/import", files={"file": ("test.xlsx", payload)},
            data={"confirm": hashlib.sha256(payload).hexdigest()})
    upload(status=400)
    s, b, d, d2 = map(login, ["chair", "other", "alice", "bob"])
    cid = request(s, "GET", "staff/committee")["id"]
    assert request(s, "GET", "staff/committee")["procedure_rules"] == "自由磋商"
    copy = request(admin, "POST", f"admin/committees/{cid}/copy", json={"name": "新一届"})["id"]
    with engine.connect() as c:
        assert c.exec_driver_sql("select count(*) from delegations where committee_id=?", (copy,)).scalar() == 0
        assert c.exec_driver_sql("select procedure_rules from committees where id=?", (copy,)).scalar() == "自由磋商"
    opts = request(s, "GET", "staff/speaker-options")
    assert "zg" in opts["groups"][0]["alias"] and "CHN" in opts["groups"][0]["alias"]
    group = opts["groups"][0]["id"]
    request(s, "PUT", f"staff/delegations/{group}/abbreviation", json={"abbreviation":"CN"})
    assert request(s, "GET", "staff/delegations")[0]["abbreviation"] == "CN"
    member = opts["people"][0]["id"]
    entry = dict(delegation_id=group, delegate_id=member)
    batch = dict(committee_id=cid, entries=[entry, dict(delegation_id=9999)])
    request(s, "POST", "staff/speakers/batch", 400, json=batch)
    assert not request(s, "GET", "staff/main-speakers")
    batch["entries"][1] = dict(delegation_id=group)
    request(s, "POST", "staff/speakers/batch", json=batch)
    speakers = request(s, "GET", "staff/main-speakers")
    assert len(speakers) == 2
    finish = {"run": str(uuid4()), "duration": 20}
    for _ in range(2):
        request(s, "PUT", f"staff/main-speakers/{speakers[0]['id']}/end", json=finish)
    assert len(request(s, "GET", "staff/records")) == 1
    mid = request(s, "POST", "staff/motions", json=dict(type="讨论", unit_duration=30, total_duration=180))["id"]
    request(s, "POST", "staff/speakers/batch", 403, json=batch)
    request(s, "POST", "staff/speakers/batch", json=dict(batch, motion_id=mid))
    assert len(request(s, "GET", f"staff/motions/{mid}/speakers")) == 2
    print("PASS import, copy, atomic batch queue and speech history")

    for u in (d, d2):
        request(u, "POST", "delegate/inquiries", json={"content": "请问议程？"})
    request(d, "POST", "delegate/directives", json=dict(drafter="alice", content="指令正文", departments=["办公室"]))
    request(d, "POST", "delegate/documents", data=dict(title="文件甲", content="正文", doc_type="declaration"))
    request(d, "GET", "staff/inbox", 403)
    request(d, "GET", "staff/minutes", 403)
    request(d, "GET", "staff/report/docx", 403)

    def items(kind):
        return [t for t in request(s, "GET", "staff/inbox")["items"] if t["kind"] == kind]

    def action(who, op, tasks, status=200, message="收到"):
        return request(who, "POST", "staff/inbox", status, json=dict(committee_id=cid, targets=tasks, action=op, note=message))

    group_name = opts["groups"][0]["name"]
    assert items("document")[0]["sender"].count(group_name) == 1
    msgs = items("message")
    action(s, "claim", msgs)
    action(b, "claim", msgs, 409)
    action(b, "reply", items("message"), 409)
    action(s, "reply", items("message"))
    assert len(request(d, "GET", "delegate/inquiries")) == 1
    assert request(d2, "GET", "delegate/inquiries")[0]["response"] == "收到"
    action(s, "urgent", items("directive"))
    action(s, "approve", items("directive") + items("document"))
    action(s, "simulate", items("directive"))
    assert items("directive")[0]["done"] and items("document")[0]["done"]
    assert not request(s, "GET", "staff/documents")[0]["published"]
    assert request(s, "GET", "staff/documents")[0]["review"] == "审核通过"
    docid = request(s, "GET", "staff/documents")[0]["id"]
    request(s, "PUT", f"staff/documents/{docid}", json={"title": "修订文件甲"})
    assert not items("document")[0]["done"]
    print("PASS queue claims, competing writes, revised documents and private replies")
    note = dict(committee_id=cid, speaker="主席", topic="开幕", content="待校订")
    request(s, "POST", "staff/minutes", 409, json=dict(note, committee_id=copy))
    saved = request(s, "POST", "staff/minutes", json=note)
    note.update(version=1, content="=内部纪要<核对>\n第二行")
    request(s, "PUT", f"staff/minutes/{saved['id']}", json=note)
    request(b, "PUT", f"staff/minutes/{saved['id']}", 409, json=note)
    assert request(b, "GET", "staff/minutes")["entries"][0]["version"] == 2
    request(s, "POST", "staff/votes", json={"title":"表决"})
    regular = load_workbook(io.BytesIO(request(s, "GET", "staff/report/xlsx")))
    assert "主席纪要" not in regular and "指令" not in regular and regular["文件与联署"].max_row == 1
    full = load_workbook(io.BytesIO(request(s, "GET", "staff/report/xlsx?internal=true")))
    cell = full["主席纪要"]["E2"]
    assert cell.data_type == "s" and cell.value == note["content"]
    assert full["指令"]["F2"].value == "指令正文" and full["表决"]["B2"].value == "表决"
    pdf = request(s, "GET", "staff/report/pdf?internal=true")
    assert pdf.startswith(b"%PDF-") and b"%%EOF" in pdf[-20:]
    doc = Word(io.BytesIO(request(s, "GET", "staff/report/docx?internal=true")))
    assert any("内部纪要" in p.text for p in doc.paragraphs)
    assert auto_save.auto_saver._save_state()
    snap = auto_save.recovery_candidate(auto_save.CURRENT)
    assert snap["tables"]["chair_minutes"][0]["content"] == note["content"]
    assert len(snap["tables"]["chair_inquiries"]) == 2
    for table in ("chair_reviews", "chair_inquiries", "chair_minutes"):
        snap["tables"].pop(table)
    for table, field in (("speech_records", "main_run"), ("committees", "procedure_rules"), ("delegations", "abbreviation")):
        for row in snap["tables"][table]:
            row.pop(field)
    snap["checksum"] = auto_save.digest(auto_save.canonical(snap))
    old = Path(temp.name, "legacy.json")
    old.write_text(json.dumps(snap))
    assert auto_save.recovery_candidate(old)["tables"]["chair_minutes"] == []
    request(admin, "DELETE", f"admin/committees/{cid}")
    with engine.connect() as c:
        assert not c.exec_driver_sql("pragma foreign_key_check").fetchall()
        for table in ("chair_minutes", "chair_reviews", "chair_inquiries"):
            assert c.exec_driver_sql("select count(*) from " + table).scalar() == 0
    print("PASS private notes, report formats, old snapshots and deletion")


try:
    test()
finally:
    main.auto_saver.stop()
    main.monitor.stop()
    cli.close()
    engine.dispose()
    temp.cleanup()
