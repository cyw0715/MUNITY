"""Versioned, atomic snapshots of application data. Never export credentials."""
import hashlib
import json
import logging
import os
import secrets
import threading
from datetime import date, datetime, timezone
from uuid import uuid4

from sqlalchemy import Date
from config import DATA_DIR, DEFAULT_ADMIN_PASSWORD, DEFAULT_ADMIN_USERNAME
from database import Base, SessionLocal, UTCDateTime
from services import hash_password, validate_password_strength

logger = logging.getLogger(__name__)
SAVE_DIR = DATA_DIR / "auto_saves"
SAVE_INTERVAL = 30
CURRENT = SAVE_DIR / "meeting_state.json"
PREVIOUS = SAVE_DIR / "meeting_state.previous.json"
UPLOADS = DATA_DIR / "uploads"


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_name(f".{path.name}.{uuid4().hex}")
    try:
        with temp.open("xb") as handle:
            temp.chmod(0o600)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      default=lambda value: value.isoformat()).encode()


def load_snapshot(path):
    state = json.loads(path.read_bytes())
    if not isinstance(state, dict) or state.get("format") != 2:
        raise ValueError("旧版或未知快照不能自动覆盖数据库，请用旧版本导出或恢复数据库备份")
    expected = state.pop("checksum")
    if digest(canonical(state)) != expected:
        raise ValueError("快照校验失败")
    tables = state["tables"]
    added = {"chair_minutes", "chair_reviews", "chair_inquiries"}
    if set(tables) == set(Base.metadata.tables) - added:
        for key in added:
            tables[key] = []
        for speech in tables["speech_records"]:
            speech["main_run"] = None
        for group in tables["delegations"]:
            group["abbreviation"] = None
        for committee in tables["committees"]:
            committee["procedure_rules"] = None
    if set(tables) != set(Base.metadata.tables):
        raise ValueError("快照校验或数据库结构不匹配")
    return state


def recovery_candidate(path):
    state = load_snapshot(path)
    if set(referenced_files(state["tables"])) != set(state["files"]):
        raise ValueError("快照附件清单不完整")
    for sha in set(state["files"].values()):
        if len(sha) != 64 or not all(c in "0123456789abcdef" for c in sha):
            raise ValueError("附件摘要异常")
        if digest((SAVE_DIR / "objects" / sha).read_bytes()) != sha:
            raise ValueError("附件校验失败")
    return state


def referenced_files(tables):
    for table, key, folder in (("committees", "logo_image", "logos/"),
                               ("documents", "file_path", ""), ("updates", "file_path", "")):
        for row in tables[table]:
            name = row[key]
            if not name:
                continue
            if name in (".", "..") or any(c in name for c in ("/", chr(92), ":", chr(0))):
                raise ValueError("附件名称异常")
            yield folder + name


def file_path(relative):
    path = (UPLOADS / relative).resolve()
    if not path.is_relative_to(UPLOADS.resolve()):
        raise ValueError("附件目录异常")
    return path


class AutoSaver:
    def __init__(self):
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self.last_save = None
        self.error = None
        self._cache = {}

    @property
    def enabled(self):
        return bool(self._thread and self._thread.is_alive())

    def start(self):
        if not self.enabled:
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join()

    def _loop(self):
        while not self._stop.wait(SAVE_INTERVAL):
            self._save_state()

    def _save_state(self):
        with self._lock:
            try:
                with SessionLocal() as db:
                    db.connection().exec_driver_sql("BEGIN")
                    tables = {}
                    for table in Base.metadata.sorted_tables:
                        columns = [c for c in table.columns if c.name != "password_hash"]
                        tables[table.name] = [dict(row) for row in db.execute(
                            table.select().with_only_columns(*columns)).mappings()]
                files = {}
                for relative in set(referenced_files(tables)):
                    src = file_path(relative)
                    stat = src.stat()
                    key = (relative, stat.st_mtime_ns, stat.st_size)
                    sha = self._cache.get(key)
                    if not sha or not (SAVE_DIR / "objects" / sha).exists():
                        data = src.read_bytes()
                        sha = digest(data)
                        atomic_write(SAVE_DIR / "objects" / sha, data)
                        self._cache[key] = sha
                    files[relative] = sha
                stamp = datetime.now(timezone.utc).isoformat()
                state = dict(format=2, saved_at=stamp, tables=tables, files=files)
                state["checksum"] = digest(canonical(state))
                if CURRENT.exists():
                    try:
                        load_snapshot(CURRENT)
                    except (ValueError, KeyError, TypeError):
                        # Preserve invalid or legacy files separately for manual recovery.
                        atomic_write(SAVE_DIR / f"unverified-{uuid4().hex}.json", CURRENT.read_bytes())
                    else:
                        atomic_write(PREVIOUS, CURRENT.read_bytes())
                atomic_write(CURRENT, canonical(state))
                self.last_save, self.error = stamp, None
                return True
            except Exception as exc:
                self.error = type(exc).__name__
                logger.exception("快照写入失败，保留上次成功版本")
                return False

    def restore_state(self):
        with SessionLocal() as db:
            if any(db.execute(t.select().limit(1)).first() for t in Base.metadata.sorted_tables):
                return False
            if not CURRENT.exists() and not PREVIOUS.exists():
                return False
            if not DEFAULT_ADMIN_PASSWORD:
                raise RuntimeError("空库快照恢复需显式设置 DEFAULT_ADMIN_PASSWORD")
            admin_password = DEFAULT_ADMIN_PASSWORD
            validate_password_strength(admin_password)
            try:
                state = recovery_candidate(CURRENT)
            except (OSError, ValueError, KeyError, TypeError):
                if not PREVIOUS.exists():
                    raise RuntimeError("无可用快照，已停止启动，避免覆盖原始数据")
                state = recovery_candidate(PREVIOUS)
                logger.warning("使用上一份校验通过的快照 %s", state["saved_at"])
            tables = state["tables"]
            for relative, sha in state["files"].items():
                data = (SAVE_DIR / "objects" / sha).read_bytes()
                target = file_path(relative)
                if digest(data) != sha or (target.exists() and digest(target.read_bytes()) != sha):
                    raise ValueError("快照附件损坏或与已有附件冲突")
                if not target.exists():
                    atomic_write(target, data)
            placeholder = hash_password(secrets.token_urlsafe(32))
            for table in Base.metadata.sorted_tables:
                rows = tables[table.name]
                for row in rows:
                    if table.name == "users":
                        row["password_hash"] = placeholder
                        if row["username"] == DEFAULT_ADMIN_USERNAME:
                            if row["role"] != "admin":
                                raise ValueError("恢复管理员账号与非管理员重名")
                            row["password_hash"] = hash_password(admin_password)
                    if set(row) != set(table.columns.keys()):
                        raise ValueError(f"快照字段不匹配 {table.name}")
                    for col in table.columns:
                        if row[col.name] is None:
                            continue
                        if isinstance(col.type, UTCDateTime):
                            row[col.name] = datetime.fromisoformat(row[col.name])
                        elif isinstance(col.type, Date):
                            row[col.name] = date.fromisoformat(row[col.name])
                if rows:
                    db.execute(table.insert(), rows)
            db.commit()
            self.last_save = state["saved_at"]
            logger.warning("恢复完成。除恢复管理员外，其余用户需要重设口令。")
            return True


auto_saver = AutoSaver()
