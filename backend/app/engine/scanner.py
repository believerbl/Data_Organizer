import os
import time
from pathlib import Path
from typing import Callable, Optional
from app.config import IGNORE_DIR_NAMES, IMAGE_EXTENSIONS
from app.database.db import get_db, upsert_fts_entry
from app.engine.hasher import compute_partial_hash, compute_full_hash
from app.engine.perceptual import compute_image_meta
from app.engine.extractor import extract_file_content
from app.engine.classifier import classify_file
from app.engine.feedback import get_calibration_profile
from app.engine.relationships import ProjectDetector


def _escape_like_prefix(prefix: str) -> str:
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def scan_directories(
    target_paths: list[str],
    progress_callback: Callable[[dict], None] | None = None,
    max_files: int | None = None,
    incremental: bool = True,
    should_pause: Optional[Callable[[], bool]] = None,
) -> dict:
    """
    Recursively scans target directories incrementally, gathers stat/link metadata,
    extracts text/archive/image content, detects project roots, updates FTS5,
    and resolves two-tier SHA-256 duplicates.
    """
    start_time = time.time()
    total_files_scanned = 0
    total_bytes_scanned = 0
    skipped_unchanged = 0
    pruned_missing = 0
    paused_early = False
    errors: list[str] = []

    project_detector = ProjectDetector()
    calibration = get_calibration_profile()
    file_candidates: list[dict] = []
    seen_paths: set[str] = set()
    completed_roots: list[str] = []

    # 1. Load existing index state for incremental skipping
    existing_map: dict[str, dict] = {}
    with get_db() as conn:
        for target in target_paths:
            t_path = Path(target)
            if not t_path.exists() or not t_path.is_dir():
                continue
            norm_root = os.path.normpath(str(t_path))
            rows = conn.execute(
                """
                SELECT id, path, size, modified_at, partial_hash, hash
                FROM files
                WHERE is_quarantined = 0 AND is_deleted = 0
                  AND (path = ? OR path LIKE ? ESCAPE '\\')
                """,
                (norm_root, _escape_like_prefix(norm_root.rstrip("\\/") + os.sep)),
            ).fetchall()
            for r in rows:
                existing_map[r["path"]] = dict(r)

    # 2. Traverse directories
    hit_limit = False
    for target in target_paths:
        target_path = Path(target)
        if not target_path.exists() or not target_path.is_dir():
            continue

        root_completed = True
        for root, dirs, files in os.walk(target, topdown=True):
            if should_pause and should_pause():
                paused_early = True
                root_completed = False
                break

            dirs[:] = [d for d in dirs if d.lower() not in IGNORE_DIR_NAMES and not d.startswith(".")]
            project_root = project_detector.detect_for_dir(root)

            for fname in files:
                full_path = os.path.normpath(os.path.join(root, fname))
                try:
                    is_link = os.path.islink(full_path)
                    stat = os.lstat(full_path) if is_link else os.stat(full_path)
                    size = int(stat.st_size)
                    created_at = float(stat.st_ctime)
                    modified_at = float(stat.st_mtime)
                    accessed_at = float(getattr(stat, "st_atime", modified_at))
                    ext = Path(fname).suffix.lower()

                    seen_paths.add(full_path)
                    file_candidates.append({
                        "path": full_path,
                        "filename": fname,
                        "extension": ext,
                        "size": size,
                        "created_at": created_at,
                        "modified_at": modified_at,
                        "accessed_at": accessed_at,
                        "inode": str(getattr(stat, "st_ino", "") or ""),
                        "device_id": str(getattr(stat, "st_dev", "") or ""),
                        "nlink": int(getattr(stat, "st_nlink", 1) or 1),
                        "is_symlink": 1 if is_link else 0,
                        "project_root": project_root,
                    })

                    total_files_scanned += 1
                    total_bytes_scanned += size

                    if max_files and total_files_scanned >= max_files:
                        hit_limit = True
                        root_completed = False
                        break
                except (PermissionError, FileNotFoundError, OSError) as e:
                    errors.append(f"Error accessing {full_path}: {e}")
            if hit_limit or paused_early:
                break

        if root_completed:
            completed_roots.append(os.path.normpath(str(target_path)))
        if hit_limit or paused_early:
            break

    # 3. Ingest metadata, content, and classifications
    now = time.time()
    unchanged_ids: list[int] = []
    total_candidates = len(file_candidates)

    with get_db() as conn:
        for idx, item in enumerate(file_candidates):
            if should_pause and idx % 50 == 0 and should_pause():
                paused_early = True
                break

            prev = existing_map.get(item["path"])
            if (
                incremental
                and prev is not None
                and prev["size"] == item["size"]
                and abs(float(prev["modified_at"]) - item["modified_at"]) < 1e-4
                and (prev["partial_hash"] is not None or item["is_symlink"] == 1)
            ):
                unchanged_ids.append(prev["id"])
                skipped_unchanged += 1
                if progress_callback and idx % 50 == 0:
                    progress_callback({
                        "step": "indexing",
                        "current": idx + 1,
                        "total": total_candidates,
                        "current_file": item["filename"],
                    })
                continue

            partial_h = None if item["is_symlink"] else compute_partial_hash(item["path"])

            conn.execute(
                """
                INSERT INTO files (
                    path, filename, extension, size, created_at, modified_at, accessed_at,
                    partial_hash, hash, scanned_at, is_quarantined, is_deleted,
                    inode, device_id, nlink, is_symlink
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, 0, 0, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    size = excluded.size,
                    modified_at = excluded.modified_at,
                    accessed_at = excluded.accessed_at,
                    partial_hash = excluded.partial_hash,
                    hash = CASE
                        WHEN files.size != excluded.size OR ABS(files.modified_at - excluded.modified_at) >= 1e-4
                        THEN NULL ELSE files.hash END,
                    scanned_at = excluded.scanned_at,
                    is_deleted = 0,
                    inode = excluded.inode,
                    device_id = excluded.device_id,
                    nlink = excluded.nlink,
                    is_symlink = excluded.is_symlink
                """,
                (
                    item["path"], item["filename"], item["extension"], item["size"],
                    item["created_at"], item["modified_at"], item["accessed_at"],
                    partial_h, now,
                    item["inode"], item["device_id"], item["nlink"], item["is_symlink"],
                ),
            )

            row = conn.execute("SELECT id FROM files WHERE path = ?", (item["path"],)).fetchone()
            file_id = row["id"]

            # Content extraction (text/archive) and perceptual image metadata
            extracted_text = None
            if not item["is_symlink"]:
                if item["extension"] in IMAGE_EXTENSIONS:
                    img_meta = compute_image_meta(item["path"])
                    if img_meta:
                        conn.execute(
                            """
                            INSERT INTO content_meta (file_id, visual_hash, is_image, width, height, exif_date)
                            VALUES (?, ?, 1, ?, ?, ?)
                            ON CONFLICT(file_id) DO UPDATE SET
                                visual_hash = excluded.visual_hash,
                                width = excluded.width,
                                height = excluded.height,
                                exif_date = excluded.exif_date
                            """,
                            (file_id, img_meta["visual_hash"], img_meta["width"], img_meta["height"], img_meta.get("exif_date")),
                        )

                content_info = extract_file_content(item["path"], item["extension"], item["size"])
                if content_info:
                    extracted_text = content_info.get("extracted_text")
                    conn.execute(
                        """
                        INSERT INTO content_meta (
                            file_id, is_archive, archive_file_count, archive_manifest, archive_hash, extracted_text
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(file_id) DO UPDATE SET
                            is_archive = COALESCE(excluded.is_archive, content_meta.is_archive),
                            archive_file_count = COALESCE(excluded.archive_file_count, content_meta.archive_file_count),
                            archive_manifest = COALESCE(excluded.archive_manifest, content_meta.archive_manifest),
                            archive_hash = COALESCE(excluded.archive_hash, content_meta.archive_hash),
                            extracted_text = COALESCE(excluded.extracted_text, content_meta.extracted_text),
                            embedded_at = NULL
                        """,
                        (
                            file_id,
                            content_info.get("is_archive", 0),
                            content_info.get("archive_file_count"),
                            content_info.get("archive_manifest"),
                            content_info.get("archive_hash"),
                            extracted_text,
                        ),
                    )

            classification = classify_file(
                item,
                project_root=item["project_root"],
                extracted_text=extracted_text,
                calibration=calibration,
            )
            conn.execute(
                """
                INSERT INTO classifications (
                    file_id, category, subcategory, importance_score,
                    deletion_risk, confidence, tags, reasons, project_root, archival_score
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(file_id) DO UPDATE SET
                    category = excluded.category,
                    subcategory = excluded.subcategory,
                    importance_score = excluded.importance_score,
                    deletion_risk = excluded.deletion_risk,
                    confidence = excluded.confidence,
                    tags = excluded.tags,
                    reasons = excluded.reasons,
                    project_root = excluded.project_root,
                    archival_score = excluded.archival_score
                """,
                (
                    file_id,
                    classification["category"],
                    classification["subcategory"],
                    classification["importance_score"],
                    classification["deletion_risk"],
                    classification["confidence"],
                    classification["tags"],
                    classification["reasons"],
                    classification.get("project_root"),
                    classification.get("archival_score", 50),
                ),
            )

            upsert_fts_entry(
                conn,
                file_id=file_id,
                filename=item["filename"],
                path=item["path"],
                category=classification["category"],
                tags=classification["tags"],
                extracted_text=extracted_text,
                project_root=classification.get("project_root"),
            )

            if progress_callback and idx % 25 == 0:
                progress_callback({
                    "step": "indexing",
                    "current": idx + 1,
                    "total": total_candidates,
                    "current_file": item["filename"],
                })

        # Bulk update scanned_at for skipped unchanged files
        if unchanged_ids:
            for chunk_start in range(0, len(unchanged_ids), 500):
                chunk = unchanged_ids[chunk_start : chunk_start + 500]
                placeholders = ",".join("?" for _ in chunk)
                conn.execute(
                    f"UPDATE files SET scanned_at = ? WHERE id IN ({placeholders})",
                    [now] + chunk,
                )

        # Mark missing files deleted when a root scan finished completely
        if completed_roots and not paused_early and not hit_limit:
            for root_str in completed_roots:
                prefix = root_str.rstrip("\\/") + os.sep
                stale_ids = [
                    fid
                    for path, meta in existing_map.items()
                    if (path == root_str or path.startswith(prefix)) and path not in seen_paths
                    for fid in (meta["id"],)
                ]
                for chunk_start in range(0, len(stale_ids), 500):
                    chunk = stale_ids[chunk_start : chunk_start + 500]
                    placeholders = ",".join("?" for _ in chunk)
                    conn.execute(f"UPDATE files SET is_deleted = 1 WHERE id IN ({placeholders})", chunk)
                    conn.execute(f"DELETE FROM files_fts WHERE file_id IN ({placeholders})", chunk)
                    conn.execute(
                        f"DELETE FROM relationships WHERE source_file_id IN ({placeholders}) OR target_file_id IN ({placeholders})",
                        chunk + chunk,
                    )
                    conn.execute(
                        f"DELETE FROM recommendations WHERE status = 'PENDING' AND file_id IN ({placeholders})",
                        chunk,
                    )
                    pruned_missing += len(chunk)

        conn.commit()

        # 4. Two-Tier Deduplication: Resolve exact SHA-256 only for collision groups missing hashes
        if not paused_early:
            collision_groups = conn.execute(
                """
                SELECT size, partial_hash, COUNT(*) as cnt
                FROM files
                WHERE partial_hash IS NOT NULL AND size > 0
                  AND is_symlink = 0 AND is_quarantined = 0 AND is_deleted = 0
                GROUP BY size, partial_hash
                HAVING cnt > 1
                """
            ).fetchall()

            for group in collision_groups:
                matching_files = conn.execute(
                    """
                    SELECT id, path, hash FROM files
                    WHERE size = ? AND partial_hash = ?
                      AND is_symlink = 0 AND is_quarantined = 0 AND is_deleted = 0
                    """,
                    (group["size"], group["partial_hash"]),
                ).fetchall()

                for f in matching_files:
                    if f["hash"]:
                        continue
                    full_h = compute_full_hash(f["path"])
                    if full_h:
                        conn.execute("UPDATE files SET hash = ? WHERE id = ?", (full_h, f["id"]))
            conn.commit()

    duration_ms = int((time.time() - start_time) * 1000)

    return {
        "scanned_paths": target_paths,
        "total_files": total_files_scanned,
        "total_bytes": total_bytes_scanned,
        "skipped_unchanged": skipped_unchanged,
        "pruned_missing": pruned_missing,
        "paused_early": paused_early,
        "duration_ms": duration_ms,
        "errors_count": len(errors),
    }
