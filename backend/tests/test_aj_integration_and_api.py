import importlib
import os
import time
from pathlib import Path
from fastapi.testclient import TestClient
import app.config as config
import app.main as main_mod
from app.main import app
from app.engine.scanner import scan_directories
from app.engine.recommender import generate_recommendations


def test_app_import_does_not_init_db_until_lifespan(tmp_path, monkeypatch):
    fresh_db = tmp_path / "fresh_lifespan.db"
    monkeypatch.setenv("DO_DB_PATH", str(fresh_db))
    monkeypatch.setattr(config, "DB_PATH", fresh_db)
    assert not fresh_db.exists()

    reloaded = importlib.reload(main_mod)
    assert not fresh_db.exists(), "Importing app.main must not call init_db() at module import time"

    with TestClient(reloaded.app) as client:
        assert fresh_db.exists(), "App lifespan must initialize database on startup"
        res = client.get("/api/health")
        assert res.status_code == 200
        assert res.json()["status"] == "ok"


def test_fastapi_endpoints_and_evidence_advisor(tmp_path):
    proj = tmp_path / "Opal"
    proj.mkdir()
    (proj / ".git").mkdir()
    (proj / "main.py").write_text("print('opal project')\n", encoding="utf-8")

    dl = tmp_path / "Downloads"
    dl.mkdir()
    inst = dl / "chrome_installer.exe"
    inst.write_bytes(b"MZ" * 400)
    old_ts = time.time() - (30 * 86400)
    os.utime(inst, (old_ts, old_ts))

    scan_directories([str(tmp_path)])
    generate_recommendations()

    with TestClient(app) as client:
        # Default scan targets should not force full partitions
        targets_res = client.get("/api/scan/targets")
        assert targets_res.status_code == 200
        t_json = targets_res.json()
        assert len(t_json["default_targets"]) >= 1

        # Stats & Projects
        stats = client.get("/api/stats").json()
        assert stats["indexed"]["project_count"] >= 1
        projects = client.get("/api/projects").json()["projects"]
        assert any(p["name"] == "Opal" for p in projects)

        # Chat (evidence engine mode without requiring GPU inference in unit test)
        chat_free = client.post("/api/chat", json={"message": "Can I free 1 GB?", "use_aj": False})
        assert chat_free.status_code == 200
        assert "reviewable space" in chat_free.json()["response"].lower()

        chat_proj = client.post("/api/chat", json={"message": "Show my Python projects", "use_aj": False})
        assert chat_proj.status_code == 200
        assert "opal" in chat_proj.json()["response"].lower()

        # AI status & automation endpoints
        ai_stat = client.get("/api/ai/status")
        assert ai_stat.status_code == 200
        assert ai_stat.json()["os_control_enabled"] is False
        assert ai_stat.json()["capability_mode"] == "sandboxed_host_tools"

        cad = client.post("/api/automation/cadence", json={"cadence_mode": "daily"})
        assert cad.status_code == 200
        assert cad.json()["cadence_mode"] == "daily"


def test_aj_sandboxed_runtime_integration(tmp_path):
    """
    Verifies real integration with D:\\codes\\projects\\AJ when present:
    - `AJRuntime` initializes in `SANDBOXED_HOST_TOOLS` (`os_control` strictly absent)
    - Enriched tools (`search_files_semantic`, `get_project_summary`, etc.) execute safely
    - Scoped `storage_memory` & `storage_files` operate without touching `aj_memory`
    """
    if not Path(config.AJ_DIR).exists():
        return

    import app.engine.aj_bridge as aj_bridge
    aj_bridge._AJ_RUNTIME = None

    import hashlib
    from app.engine.aj_bridge import get_aj_runtime, save_storage_memory
    from app.engine.semantic_index import index_semantic_batch, hybrid_search_files, _get_storage_files_store
    from app.database.db import get_db

    note = tmp_path / "university_thesis.txt"
    note.write_text("Deep learning storage optimizer project notes for 2026", encoding="utf-8")
    scan_directories([str(tmp_path)])
    with get_db() as conn:
        fid = conn.execute("SELECT id FROM files WHERE filename = 'university_thesis.txt'").fetchone()["id"]

    mem_fact = "TEST_ONLY: User preserves university thesis files."
    try:
        sem = index_semantic_batch(limit=20)
        assert sem["available"] is True
        assert sem["indexed"] >= 1

        hits = hybrid_search_files("university thesis storage optimizer", limit=5)
        assert any(h["filename"] == "university_thesis.txt" for h in hits)

        assert save_storage_memory(mem_fact) is True

        rt = get_aj_runtime()
        if rt is not None:
            prof = rt.profiles["storage_organizer"]
            reg = rt._build_registry(prof)
            permitted = set(reg.names_for_mode(prof.capability_mode))
            assert "os_control" not in permitted
            assert "web_search" not in permitted
            assert "query_storage_db" in permitted
            assert "search_files_semantic" in permitted
            assert "get_project_summary" in permitted
            assert "explain_file_recommendation" in permitted
            assert "get_storage_overview" in permitted
            assert "propose_storage_action" in permitted
            assert "university_thesis.txt" in reg.get("search_files_semantic").handler("university thesis")
            aj_bridge._AJ_RUNTIME = None
    finally:
        store = _get_storage_files_store()
        if store is not None and store.collection is not None:
            try:
                store.collection.delete(ids=[f"file:{fid}"])
            except Exception:
                pass
        try:
            from memory.rag_memory import RAGMemory
            mem = RAGMemory(collection_name="storage_memory")
            if mem.collection is not None:
                mem.collection.delete(ids=[hashlib.md5(mem_fact.encode("utf-8")).hexdigest()])
        except Exception:
            pass
