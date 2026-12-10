import os
import sys
from pathlib import Path
import pytest

BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

os.environ.setdefault("DO_DISABLE_BACKGROUND", "1")
os.environ.setdefault("DO_NO_TOAST", "1")


@pytest.fixture(autouse=True)
def isolated_storage_env(tmp_path, monkeypatch):
    db_file = tmp_path / "test_organizer.db"
    q_dir = tmp_path / ".quarantine"
    monkeypatch.setenv("DO_DB_PATH", str(db_file))
    monkeypatch.setenv("DO_QUARANTINE_DIR", str(q_dir))
    monkeypatch.setenv("DO_DISABLE_BACKGROUND", "1")
    monkeypatch.setenv("DO_NO_TOAST", "1")

    import app.config as config
    monkeypatch.setattr(config, "DB_PATH", db_file)
    monkeypatch.setattr(config, "QUARANTINE_DIR", q_dir)

    from app.database.db import init_db
    init_db()
    yield tmp_path
