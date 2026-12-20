"""Idempotent SQLite upgrade. Run with the service stopped before deployment."""
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import inspect
from database import engine
from models import User  # importing models registers all tables
from config import DATA_DIR

VERSION = 3
# Only additive changes with defined defaults can be applied to existing tables.
ADDITIONS = {
    "delegations": {"abbreviation": "TEXT"},
    "committees": {
        "procedure_rules": "TEXT", "main_unit_duration": "INTEGER DEFAULT 60", "logo_icon": "TEXT",
        "logo_image": "TEXT", "display_title": "TEXT",
        "motion_types": "JSON DEFAULT '[]'", "document_types": "JSON DEFAULT '[]'",
        "motion_types_configured": "BOOLEAN NOT NULL DEFAULT 0",
        "document_types_configured": "BOOLEAN NOT NULL DEFAULT 0",
    },
    "motions": {
        "current_speaker_id": "INTEGER", "timer_version": "INTEGER NOT NULL DEFAULT 0",
        "timer_updated_at": "DATETIME",
        **{k: "INTEGER DEFAULT 0" for k in (
            "timer_running", "timer_unit_remaining", "timer_total_remaining", "timer_elapsed")},
    },
    "main_speakers": {"content": "TEXT"},
    "speech_records": {"main_run": "TEXT", "speaker_id": "INTEGER", "delegate_id": "INTEGER", "content": "TEXT"},
    "updates": {"source_document_id": "INTEGER", "withdrawn": "INTEGER NOT NULL DEFAULT 0"},
    "async_messages": {"batch_id": "TEXT", "receiver_ids": "TEXT DEFAULT '[]'",
                       "receiver_delegation_ids": "TEXT DEFAULT '[]'", "read_by": "TEXT DEFAULT '[]'"},
    "documents": {"revision": "INTEGER NOT NULL DEFAULT 1", "previous_versions": "JSON"},
}


def upgrade(db=engine):
    if db.dialect.name != "sqlite":
        raise RuntimeError("Only SQLite migrations are supported")
    metadata = User.metadata
    known = set(inspect(db).get_table_names())
    with db.connect() as conn:
        current = conn.exec_driver_sql("PRAGMA user_version").scalar()
        if current > VERSION:
            raise RuntimeError("数据库版本较新，请使用匹配的程序")
        if current == VERSION:
            return
        if known:
            folder = DATA_DIR / "backups"
            folder.mkdir(mode=0o700, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
            dest = folder / f"pre-v{VERSION}-{stamp}.db"
            target = sqlite3.connect(dest)
            try:
                conn.connection.driver_connection.backup(target)
            finally:
                target.close()
            dest.chmod(0o600)
            print("迁移前备份", dest)
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        metadata.create_all(conn)
        for table in metadata.sorted_tables:
            names = {col["name"] for col in inspect(conn).get_columns(table.name)}
            for column in table.columns:
                if column.name in names:
                    continue
                ddl = ADDITIONS.get(table.name, {}).get(column.name)
                if not ddl:
                    raise RuntimeError(f"未识别的旧表结构 {table.name}.{column.name}，已停止升级")
                conn.exec_driver_sql(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {ddl}')
        # v3 only adds columns and tables. Never replay v2 timer and publication repairs.
        if current == 2:
            conn.exec_driver_sql(f"PRAGMA user_version={VERSION}")
            conn.commit()
            return
        for sql in (
            "DELETE FROM staff_committees WHERE id NOT IN (SELECT MIN(id) FROM staff_committees GROUP BY staff_id, committee_id)",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_staff_pair ON staff_committees(staff_id, committee_id)",
            "INSERT OR IGNORE INTO staff_committees(staff_id,committee_id) SELECT u.id,c.id FROM users u JOIN committees c ON c.id=u.committee_id WHERE u.role='staff'",
            "CREATE INDEX IF NOT EXISTS ix_updates_source_document_id ON updates(source_document_id)",
            "CREATE INDEX IF NOT EXISTS ix_async_messages_batch_id ON async_messages(batch_id)",
            "UPDATE motions SET timer_total_remaining=total_duration,timer_unit_remaining=unit_duration WHERE timer_updated_at IS NULL AND timer_elapsed=0 AND timer_total_remaining=0 AND timer_unit_remaining=0",
            # Only link legacy publications with a unique, exact attachment match.
            """UPDATE updates SET source_document_id=(
                 SELECT MIN(d.id) FROM documents d WHERE d.committee_id=updates.committee_id
                 AND d.file_path=updates.file_path AND d.published=1 HAVING COUNT(*)=1)
               WHERE type='file' AND file_path IS NOT NULL AND source_document_id IS NULL""",
            "UPDATE updates SET withdrawn=1 WHERE source_document_id IN (SELECT id FROM documents WHERE recalled=1)",
            "UPDATE documents SET revision=1 WHERE revision IS NULL",
        ):
            conn.exec_driver_sql(sql)
        for table, parent in (("speakers_entries", "motion_id"), ("main_speakers", "committee_id")):
            conn.exec_driver_sql(f"""
                WITH ranked AS (
                    SELECT id, ROW_NUMBER() OVER(PARTITION BY {parent} ORDER BY "order", id) AS position
                    FROM {table}
                )
                UPDATE {table} SET "order"=(SELECT position FROM ranked WHERE ranked.id={table}.id)
            """)
            conn.exec_driver_sql(f'CREATE UNIQUE INDEX IF NOT EXISTS uq_{table}_position ON {table}({parent}, "order")')
        conn.exec_driver_sql(f"PRAGMA user_version={VERSION}")
        conn.commit()


if __name__ == "__main__":
    print("SQLite", Path(engine.url.database).resolve())
    upgrade()
    print("schema", VERSION)
