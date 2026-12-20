"""Start and stop the real ASGI lifespan and both background services in isolation."""
import os
import secrets
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

with tempfile.TemporaryDirectory() as temp:
    os.environ.update(MUNITY_DATA_DIR=temp, ENV="production", SECRET_KEY=secrets.token_urlsafe(32),
                      DEFAULT_ADMIN_PASSWORD=secrets.token_urlsafe(24))
    os.environ.pop("DATABASE_URL", None)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
    import main
    from auto_save import CURRENT, load_snapshot
    for _ in range(2):
        with TestClient(main.app) as client:
            assert client.get("/api/health").json() == {"ok": True}
        assert not main.auto_saver.enabled
        assert len(load_snapshot(CURRENT)["tables"]["users"]) == 1
    main.engine.dispose()
    print("ASGI startup, shutdown and restart OK")
