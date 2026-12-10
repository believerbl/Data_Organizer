import os
import time
from app.database.db import get_db
from app.engine.scanner import scan_directories
from app.engine.recommender import generate_recommendations
from app.engine.quarantine import quarantine_file, restore_file, purge_expired_quarantined
from app.engine.feedback import get_calibration_profile
from app.engine.background_service import run_maintenance_cycle
from app.main import dismiss_recommendation


def test_dismiss_and_restore_suppress_re_recommendation_and_calibrate(tmp_path):
    shots = tmp_path / "Pictures" / "Screenshots"
    shots.mkdir(parents=True)
    old_ts = time.time() - (45 * 86400)

    files = []
    for i in range(4):
        p = shots / f"screenshot_{i}.png"
        p.write_bytes(f"PNG_DATA_{i}".encode() * 50)
        os.utime(p, (old_ts, old_ts))
        files.append(p)

    scan_directories([str(shots)])
    generate_recommendations()

    with get_db() as conn:
        recs = conn.execute("SELECT id, file_id FROM recommendations WHERE group_key = 'aged_screenshots'").fetchall()
        assert len(recs) == 4
        rec_to_dismiss = recs[0]["id"]
        dismissed_file_id = recs[0]["file_id"]
        file_to_quarantine = recs[1]["file_id"]

    # 1. Dismiss -> logged + excluded on next scan
    dismiss_recommendation(rec_to_dismiss)

    # 2. Quarantine + Restore -> excluded on next scan + calibration shifts conservatively
    q_res = quarantine_file(file_to_quarantine, retention_days=30)
    restore_file(q_res["quarantine_id"])

    cal = get_calibration_profile()
    assert cal["category_confidence_adjustments"]["screenshot"] < 0
    assert cal["screenshot_retention_days"] == 90  # Adjusted conservatively after negative feedback

    # Next scan & recommendation pass MUST NOT re-recommend the dismissed or restored files
    scan_directories([str(shots)])
    generate_recommendations()
    with get_db() as conn:
        pending_fids = {
            r["file_id"]
            for r in conn.execute("SELECT file_id FROM recommendations WHERE status = 'PENDING'").fetchall()
        }
        assert dismissed_file_id not in pending_fids
        assert file_to_quarantine not in pending_fids


def test_quarantine_expiry_sweep_and_digest_generation(tmp_path):
    dl = tmp_path / "Downloads"
    dl.mkdir()
    old_ts = time.time() - (40 * 86400)
    setup = dl / "installer_old.exe"
    setup.write_bytes(b"MZ" * 500)
    os.utime(setup, (old_ts, old_ts))

    scan_directories([str(dl)])
    generate_recommendations()

    with get_db() as conn:
        fid = conn.execute("SELECT id FROM files WHERE filename = 'installer_old.exe'").fetchone()["id"]
    q = quarantine_file(fid, retention_days=30)

    # Simulate expiry past purge_at
    with get_db() as conn:
        conn.execute("UPDATE quarantine SET purge_at = ? WHERE id = ?", (time.time() - 60, q["quarantine_id"]))
        conn.commit()

    sweep = purge_expired_quarantined(auto_purge=True)
    assert sweep["purged_count"] == 1
    assert not os.path.exists(q["quarantine_path"])

    # Create another candidate and run maintenance digest
    setup2 = dl / "installer_second.exe"
    setup2.write_bytes(b"MZ" * 800)
    os.utime(setup2, (old_ts, old_ts))
    cycle = run_maintenance_cycle(force=True, targets=[str(dl)], digest_type="weekly")
    assert cycle["ran"] is True
    assert cycle["digest"] is not None
    assert "safe review candidates" in cycle["digest"]["title"]
