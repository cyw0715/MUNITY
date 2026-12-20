"""Exercise real Nginx + Uvicorn on loopback with an isolated SQLite directory (Linux)."""
import io
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, ProxyHandler, Request
from zipfile import ZipFile, ZIP_STORED

from docx import Document
from websockets.sync.client import connect


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def stop(proc):
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


root = Path(__file__).resolve().parents[1]
nginx = os.environ.get("NGINX_BIN") or shutil.which("nginx")
assert nginx and (root / "frontend/dist/index.html").is_file(), "Require nginx and a frontend build"
opener = build_opener(ProxyHandler({}))
password = secrets.token_urlsafe(24)
upstream, proxy = port(), port()
while proxy == upstream:
    proxy = port()
url = f"http://127.0.0.1:{proxy}"


def request(path, data=None, user=None, upload=None):
    headers = {}
    content = None
    if user:
        headers["Authorization"] = "Bearer " + user["access_token"]
    if upload is not None:
        boundary = secrets.token_hex(16)
        headers["Content-Type"] = "multipart/form-data; boundary=" + boundary
        content = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
                   'filename="sample.docx"\r\nContent-Type: application/octet-stream\r\n\r\n').encode()
        content += upload + f"\r\n--{boundary}--\r\n".encode()
    elif data is not None:
        headers["Content-Type"] = "application/json"
        content = json.dumps(data).encode()
    with opener.open(Request(url + path, content, headers), timeout=12) as resp:
        body = resp.read()
        if "application/json" in resp.headers.get("content-type", ""):
            return json.loads(body)
        return body


def exercise():
    for _ in range(100):
        try:
            if request("/api/health")["ok"]:
                break
        except (URLError, ConnectionError):
            pass
        time.sleep(0.1)
    else:
        raise RuntimeError("Service failed to start")
    assert b'id="app"' in request("/login")
    login = "/api/auth/login"
    admin = request(login, dict(username="admin", password=password))
    room = request("/api/admin/committees", dict(name="proxy", features=["updates"]), admin)
    request("/api/admin/staff", dict(username="chair", role="staff",
            password=password, committee_id=room["id"]), admin)
    chair = request(login, dict(username="chair", password=password))
    group = request("/api/staff/delegations", dict(name="A"), chair)
    request("/api/staff/delegates", dict(username="speaker", password=password,
            seat="A1", delegation_id=group["id"]), chair)
    delegate = request(login, dict(username="speaker", password=password))
    auth = {"Authorization": "Bearer " + delegate["access_token"]}
    with connect(f"ws://127.0.0.1:{proxy}/api/ws/{delegate['user_id']}", origin=url,
                 additional_headers=auth, proxy=None, open_timeout=5) as ws:
        assert ws.response.status_code == 101
        ws.send("ping")
        assert ws.recv(timeout=5) == "pong"
        for i in range(2):
            sent = request("/api/staff/async-messages", dict(title=str(i), visibility="public"), chair)
            event = json.loads(ws.recv(timeout=5))
            assert event["message"]["id"] == sent["id"]
        print("Proxy route, delegate HTTP 101, heartbeat and two staff events OK")
    doc = io.BytesIO()
    Document().save(doc)
    with ZipFile(doc, "a", compression=ZIP_STORED) as archive:
        archive.writestr("word/media/padding.bin", bytes(2 * 1024**2))
    body = doc.getvalue()
    file = request("/api/staff/upload-file", user=chair, upload=body)
    assert request("/api/staff/download/" + file["filename"], user=chair) == body
    try:
        request("/api/staff/upload-file", user=chair, upload=body + bytes(18 * 1024**2))
    except HTTPError as exc:
        assert exc.code == 413 and "20MB" in json.load(exc)["detail"]
    else:
        raise AssertionError("Oversize document accepted")
    print("2 MiB DOCX byte comparison and 20 MiB application limit OK")


with tempfile.TemporaryDirectory() as temp:
    base = Path(temp)
    shutil.copytree(root / "frontend/dist", base / "dist")
    config = (root / "deploy/nginx.conf").read_text()
    config = config.replace("127.0.0.1:8080", f"127.0.0.1:{proxy}").replace(
        "127.0.0.1:8000", f"127.0.0.1:{upstream}").replace("/opt/munity/current/frontend/dist", str(base / "dist"))
    paths = "\n".join(f"{name}_temp_path {base}/{name};" for name in (
        "client_body", "proxy", "fastcgi", "uwsgi", "scgi"))
    if os.getuid() == 0:
        base.chmod(0o711)
    (base / "test.conf").write_text(f"daemon off; error_log stderr crit; pid {base}/pid;\n"
                                   + "events {} http { access_log off;\n" + paths + "\n" + config + "\n}")
    command = [nginx, "-p", temp, "-c", str(base / "test.conf"), "-e", "stderr"]
    subprocess.run(command + ["-t"], check=True)
    env = dict(os.environ, ENV="production", SECRET_KEY=secrets.token_urlsafe(32),
               DEFAULT_ADMIN_USERNAME="admin", DEFAULT_ADMIN_PASSWORD=password,
               MUNITY_DATA_DIR=str(base / "state"), PYTHONDONTWRITEBYTECODE="1")
    env.pop("DATABASE_URL", None)
    api = subprocess.Popen([sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1",
                            "--port", str(upstream), "--no-access-log", "--log-level", "error"],
                           env=env, cwd=root / "backend")
    try:
        gateway = subprocess.Popen(command)
        try:
            exercise()
        finally:
            stop(gateway)
    finally:
        stop(api)
