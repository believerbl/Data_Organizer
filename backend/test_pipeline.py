import os
import shutil
import tempfile
import time

# Isolate test DB & Quarantine from production storage_agent.db
_SANDBOX_ROOT = tempfile.mkdtemp(prefix="data_organizer_pipeline_")
os.environ["DO_DB_PATH"] = os.path.join(_SANDBOX_ROOT, "test_storage.db")
os.environ["DO_QUARANTINE_DIR"] = os.path.join(_SANDBOX_ROOT, ".quarantine")
os.environ["DO_DISABLE_BACKGROUND"] = "1"
os.environ["DO_NO_TOAST"] = "1"

import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.database.db import init_db, get_db
from app.engine.scanner import scan_directories
from app.engine.recommender import generate_recommendations
from app.engine.quarantine import quarantine_file, restore_file
from app.engine.health_score import compute_health_metrics
from app.engine.advisor import query_advisor


def run_test():
    print(">>> Initializing isolated Data Organizer Test Database...")
    init_db()

    temp_dir = os.path.join(_SANDBOX_ROOT, "files")
    os.makedirs(temp_dir, exist_ok=True)
    print(f">>> Created test sandbox at: {temp_dir}")

    try:
        file1 = os.path.join(temp_dir, "original_dataset.csv")
        file2 = os.path.join(temp_dir, "duplicate_dataset.csv")
        dummy_content = b"ID,Name,Amount\n1,Alpha,100\n2,Beta,200\n3,Gamma,300\n" * 50
        with open(file1, "wb") as f:
            f.write(dummy_content)
        time.sleep(0.05)
        with open(file2, "wb") as f:
            f.write(dummy_content)

        installer = os.path.join(temp_dir, "old_setup_v1.0.exe")
        with open(installer, "wb") as f:
            f.write(b"MOCK_EXE_HEADER" * 100)
        old_time = time.time() - (30 * 24 * 3600)
        os.utime(installer, (old_time, old_time))

        tax_file = os.path.join(temp_dir, "tax_return_2025.pdf")
        with open(tax_file, "wb") as f:
            f.write(b"%PDF-1.4 Mock tax return" * 10)

        print(">>> Scanning test sandbox...")
        scan_res = scan_directories([temp_dir])
        print(f"Scanned {scan_res['total_files']} files, {scan_res['total_bytes']} bytes.")

        recs_count = generate_recommendations()
        print(f">>> Generated {recs_count} recommendations.")

        with get_db() as conn:
            recs = conn.execute("SELECT title, recommendation_type, reason, confidence FROM recommendations").fetchall()
            for r in recs:
                print(f"  * [{r['recommendation_type']}] {r['title']} (Confidence: {r['confidence']*100:.0f}%)")

            tax_rec = conn.execute(
                """
                SELECT r.* FROM recommendations r
                JOIN files f ON r.file_id = f.id
                WHERE f.filename = 'tax_return_2025.pdf' AND r.recommendation_type = 'DELETE'
                """
            ).fetchone()
            assert tax_rec is None, "Safety failure: Protected tax file was recommended for deletion!"

            dup_row = conn.execute(
                "SELECT id FROM files WHERE filename = 'duplicate_dataset.csv' AND path LIKE ?",
                (f"{temp_dir}%",),
            ).fetchone()
            dup_id = dup_row["id"]
            q_res = quarantine_file(dup_id, retention_days=30)
            assert not os.path.exists(file2), "Original file should no longer be at original path"
            assert os.path.exists(q_res["quarantine_path"]), "File should exist in quarantine"

            rest_res = restore_file(q_res["quarantine_id"])
            assert os.path.exists(rest_res["restored_path"]), "File should be restored to original path"

        metrics = compute_health_metrics()
        print(f">>> Overall Health Score: {metrics['overall_health_score']}/100")

        advisor_res = query_advisor("Can I free space?", use_aj=False)
        print(">>> Advisor Response:")
        print(advisor_res["response"])
        print("\n>>> ALL PIPELINE CHECKS PASSED!")
    finally:
        shutil.rmtree(_SANDBOX_ROOT, ignore_errors=True)


if __name__ == "__main__":
    run_test()
