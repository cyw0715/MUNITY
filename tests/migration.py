"""Build a disposable legacy database from the audited commit and run the production upgrade twice."""
import io
import os
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
baseline = "e348178658afbf39a4146c97d81c5f68d42e1e26"
with tempfile.TemporaryDirectory() as temp:
    data = Path(temp)
    archive = subprocess.check_output(
        ["git", "archive", "--format=zip", baseline, "backend/models", "backend/config.py", "backend/database.py"], cwd=root)
    with zipfile.ZipFile(io.BytesIO(archive)) as source:
        source.extractall(data)
    db = data / "legacy.db"
    env = dict(os.environ, SECRET_KEY=secrets.token_urlsafe(32), MUNITY_DATA_DIR=temp,
               DATABASE_URL="sqlite:///" + db.as_posix())
    subprocess.run([sys.executable, "-c", "import models, database; database.Base.metadata.create_all(database.engine)"],
                   env=env, cwd=data / "backend", check=True)
    con = sqlite3.connect(db)
    con.executescript("""
        INSERT INTO committees (id,name,motion_types_configured,document_types_configured) VALUES (1,'legacy',0,0);
        INSERT INTO users (id,username,password_hash,role,committee_id) VALUES(1,'chair','fixture','staff',1);
        INSERT INTO staff_committees(staff_id,committee_id) VALUES(1,1),(1,1);
        INSERT INTO delegations (id,name,committee_id) VALUES (1,'A',1);
        INSERT INTO main_speakers(committee_id,delegation_id,"order") VALUES(1,1,2),(1,1,2);
        INSERT INTO documents(committee_id,delegation_id,drafter,doc_type,title,file_path,published,recalled)
            VALUES(1,1,'A','declaration','old','test.docx',1,1);
        INSERT INTO updates(committee_id,sender_id,title,type,file_path) VALUES(1,1,'old','file','test.docx');
    """)
    con.close()
    for _ in range(2):
        subprocess.run([sys.executable, str(root / "backend/migrate.py")], cwd=data, env=env, check=True)
    con = sqlite3.connect(db)
    assert con.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert not con.execute("PRAGMA foreign_key_check").fetchall()
    assert con.execute("SELECT COUNT(*) FROM staff_committees").fetchone() == (1,)
    assert con.execute('SELECT "order" FROM main_speakers ORDER BY id').fetchall() == [(1,), (2,)]
    assert con.execute("SELECT source_document_id,withdrawn FROM updates").fetchone() == (1, 1)
    assert con.execute("SELECT password_hash FROM users").fetchone() == ("fixture",)
    con.close()
    backups = list((data / "backups").glob("*.db"))
    assert len(backups) == 1
    old = sqlite3.connect(backups[0])
    assert old.execute("SELECT COUNT(*) FROM staff_committees").fetchone() == (2,)
    old.close()
    print("Legacy data, deduplication, backup and repeat upgrade OK")
