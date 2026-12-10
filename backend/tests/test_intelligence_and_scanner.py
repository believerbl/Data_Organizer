import os
import time
import zipfile
from PIL import Image, ImageDraw
from app.database.db import get_db
from app.engine.scanner import scan_directories
from app.engine.recommender import generate_recommendations
from app.engine.health_score import compute_health_metrics


def test_perceptual_near_duplicate_images_detected(tmp_path):
    img_dir = tmp_path / "photos"
    img_dir.mkdir()

    # Create base photo and a slightly resized/recompressed copy (different bytes, similar dHash)
    img1 = Image.new("RGB", (400, 300), color=(240, 240, 240))
    draw = ImageDraw.Draw(img1)
    draw.rectangle([40, 40, 180, 220], fill=(20, 80, 200))
    draw.ellipse([210, 60, 350, 240], fill=(220, 60, 40))

    p1 = img_dir / "vacation_high.png"
    p2 = img_dir / "vacation_small.jpg"
    img1.save(p1)
    img1.resize((200, 150)).save(p2, quality=75)

    scan_directories([str(img_dir)])
    generate_recommendations()

    with get_db() as conn:
        rels = conn.execute(
            "SELECT * FROM relationships WHERE relationship_type = 'near_duplicate_image'"
        ).fetchall()
        assert len(rels) == 1
        rec = conn.execute(
            "SELECT * FROM recommendations WHERE group_key = 'near_duplicates' AND status = 'PENDING'"
        ).fetchone()
        assert rec is not None


def test_archive_mirrors_and_version_chains_and_health_scores(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()

    # Two zips with identical entries compressed differently (semantic duplicate, different SHA-256)
    z1 = docs / "project-final.zip"
    z2 = docs / "project-final-2.zip"
    with zipfile.ZipFile(z1, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("src/app.py", "print('hello world')\n" * 20)
        zf.writestr("README.md", "Project Opal docs")
    with zipfile.ZipFile(z2, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("src/app.py", "print('hello world')\n" * 20)
        zf.writestr("README.md", "Project Opal docs")

    # Version chain in same folder
    v1 = docs / "report.pdf"
    v2 = docs / "report_final.pdf"
    v3 = docs / "report_final2.pdf"
    now = time.time()
    v1.write_bytes(b"%PDF-1.4 v1")
    v2.write_bytes(b"%PDF-1.4 v2")
    v3.write_bytes(b"%PDF-1.4 v3")
    os.utime(v1, (now - 300, now - 300))
    os.utime(v2, (now - 200, now - 200))
    os.utime(v3, (now - 10, now - 10))

    scan_directories([str(docs)])
    generate_recommendations()

    with get_db() as conn:
        arch_rels = conn.execute("SELECT * FROM relationships WHERE relationship_type = 'archive_mirror'").fetchall()
        assert len(arch_rels) == 1

        ver_rels = conn.execute("SELECT * FROM relationships WHERE relationship_type = 'version_chain'").fetchall()
        assert len(ver_rels) == 2

        v1_id = conn.execute("SELECT id FROM files WHERE path = ?", (str(v1),)).fetchone()["id"]
        v2_id = conn.execute("SELECT id FROM files WHERE path = ?", (str(v2),)).fetchone()["id"]
        v3_id = conn.execute("SELECT id FROM files WHERE path = ?", (str(v3),)).fetchone()["id"]

    # Incremental re-scan skips unchanged files & prunes deleted file and its relationships
    v1.unlink()
    res2 = scan_directories([str(docs)], incremental=True)
    assert res2["skipped_unchanged"] >= 3
    assert res2["pruned_missing"] == 1

    with get_db() as conn:
        stale_rels = conn.execute(
            "SELECT * FROM relationships WHERE source_file_id = ? OR target_file_id = ?",
            (v1_id, v1_id),
        ).fetchall()
        assert len(stale_rels) == 0

        surviving_ver = conn.execute(
            "SELECT source_file_id, target_file_id, group_id FROM relationships WHERE relationship_type = 'version_chain'"
        ).fetchall()
        assert len(surviving_ver) == 1
        assert surviving_ver[0]["source_file_id"] == v2_id
        assert surviving_ver[0]["target_file_id"] == v3_id

    metrics = compute_health_metrics()
    assert metrics["indexed"]["archive_mirror_groups_count"] == 1
    assert metrics["indexed"]["version_chain_groups_count"] == 1
    assert 0 <= metrics["sub_scores"]["organization"] <= 100
    assert 0 <= metrics["sub_scores"]["safety"] <= 100


def test_loose_project_artifact_matching_single_and_multi_word(tmp_path):
    proj_single = tmp_path / "Opal"
    proj_single.mkdir()
    (proj_single / ".git").mkdir()
    (proj_single / "app.py").write_text("print('opal')", encoding="utf-8")

    proj_multi = tmp_path / "Data Hub"
    proj_multi.mkdir()
    (proj_multi / "pyproject.toml").write_text("[project]\nname='data-hub'\n", encoding="utf-8")

    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    # Single-word project artifact
    (downloads / "opal-demo.mp4").write_bytes(b"MP4" * 20)
    # Multi-word project artifact
    (downloads / "data hub_export.zip").write_bytes(b"PK" * 20)
    # Matches at most once even if multiple project tokens appear
    (downloads / "opal_data hub.mp4").write_bytes(b"MP4" * 15)

    scan_directories([str(tmp_path)])
    generate_recommendations()

    with get_db() as conn:
        arts = conn.execute(
            """
            SELECT f.filename, rel.group_id
            FROM relationships rel
            JOIN files f ON rel.source_file_id = f.id
            WHERE rel.relationship_type = 'project_artifact'
            """
        ).fetchall()
        by_name = [dict(r) for r in arts]
        assert len(by_name) == 3
        names = [r["filename"] for r in by_name]
        assert sorted(names) == ["data hub_export.zip", "opal-demo.mp4", "opal_data hub.mp4"]
        assert any(r["filename"] == "opal-demo.mp4" and r["group_id"].endswith("Opal") for r in by_name)
        assert any(r["filename"] == "data hub_export.zip" and r["group_id"].endswith("Data Hub") for r in by_name)

