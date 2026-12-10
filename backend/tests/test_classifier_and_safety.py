import os
import time
from app.database.db import get_db
from app.engine.classifier import classify_file
from app.engine.relationships import pick_primary_and_duplicates
from app.engine.scanner import scan_directories
from app.engine.recommender import generate_recommendations


def test_source_code_and_test_files_not_classified_as_temp(tmp_path):
    now = time.time()
    proj = tmp_path / "my_app"
    proj.mkdir()
    (proj / ".git").mkdir()

    for fname in ("test_pipeline.py", "export_handler.ts", "sample_config.json", "app_v2.py"):
        p = proj / fname
        p.write_text("print('ok')", encoding="utf-8")
        res = classify_file(
            {
                "path": str(p),
                "filename": fname,
                "extension": p.suffix,
                "size": 120,
                "modified_at": now - 365 * 86400,
            },
            project_root=str(proj),
        )
        assert res["category"] == "source_code"
        assert res["deletion_risk"] == "high"


def test_content_sensitive_document_caught_with_generic_filename(tmp_path):
    p = tmp_path / "scan_00412.txt"
    p.write_text("Annual Tax Return W2 and Invoice summary for 2025", encoding="utf-8")
    res = classify_file(
        {
            "path": str(p),
            "filename": p.name,
            "extension": p.suffix,
            "size": 512,
            "modified_at": time.time(),
        },
        extracted_text=p.read_text(encoding="utf-8"),
    )
    assert res["category"] == "sensitive_document"
    assert res["deletion_risk"] == "protected"


def test_smart_primary_keeps_organized_copy_over_older_downloads_copy():
    now = time.time()
    rows = [
        {
            "id": 1,
            "path": r"C:\Users\Alice\Downloads\report (1).pdf",
            "filename": "report (1).pdf",
            "created_at": now - 5000,
            "category": "document",
            "deletion_risk": "medium",
            "project_root": None,
        },
        {
            "id": 2,
            "path": r"D:\Users\Alice\Documents\Projects\Opal\report.pdf",
            "filename": "report.pdf",
            "created_at": now - 100,
            "category": "project_asset",
            "deletion_risk": "high",
            "project_root": r"D:\Users\Alice\Documents\Projects\Opal",
        },
    ]
    primary, dupes = pick_primary_and_duplicates(rows)
    assert primary["id"] == 2
    assert [d["id"] for d in dupes] == [1]


def test_large_inactive_never_flags_project_assets_or_build_dist(tmp_path):
    proj = tmp_path / "Opal"
    proj.mkdir()
    (proj / "pyproject.toml").write_text("[project]\nname='opal'\n", encoding="utf-8")
    dist_dir = proj / "dist"
    dist_dir.mkdir()

    # Large model file inside project root -> protected as project_asset
    weights = proj / "model_weights.bin"
    weights.write_bytes(b"X" * 1024)
    old_ts = time.time() - (240 * 86400)
    os.utime(weights, (old_ts, old_ts))

    # Equally old, equally large non-project file -> eligible for ARCHIVE (large_inactive)
    outside = tmp_path / "Standalone"
    outside.mkdir()
    outside_blob = outside / "legacy_blob.bin"
    outside_blob.write_bytes(b"Y" * 1024)
    os.utime(outside_blob, (old_ts, old_ts))

    # Build artifact inside dist/
    artifact = dist_dir / "bundle.tar.gz"
    artifact.write_bytes(b"B" * 2048)

    scan_directories([str(tmp_path)])
    # Simulate >100MB size on both files in DB to verify positive rule & project-asset exclusion
    with get_db() as conn:
        conn.execute(
            "UPDATE files SET size = ? WHERE filename IN ('model_weights.bin', 'legacy_blob.bin')",
            (150 * 1024 * 1024,),
        )
        conn.commit()

    generate_recommendations()
    with get_db() as conn:
        bad_rec = conn.execute(
            """
            SELECT r.* FROM recommendations r
            JOIN files f ON r.file_id = f.id
            WHERE f.filename = 'model_weights.bin'
            """
        ).fetchone()
        assert bad_rec is None

        archive_rec = conn.execute(
            """
            SELECT r.* FROM recommendations r
            JOIN files f ON r.file_id = f.id
            WHERE f.filename = 'legacy_blob.bin'
              AND r.recommendation_type = 'ARCHIVE'
              AND r.group_key = 'large_inactive'
            """
        ).fetchone()
        assert archive_rec is not None

        build_rec = conn.execute(
            """
            SELECT r.* FROM recommendations r
            JOIN files f ON r.file_id = f.id
            WHERE f.filename = 'bundle.tar.gz' AND r.group_key = 'build_artifacts'
            """
        ).fetchone()
        assert build_rec is not None
