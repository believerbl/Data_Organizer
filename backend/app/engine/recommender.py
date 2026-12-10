import time
from app.database.db import get_db
from app.engine.relationships import pick_primary_and_duplicates, rebuild_relationships_and_backups


def _get_suppressed_file_ids(conn) -> set[int]:
    """
    Returns file IDs that should NOT be re-recommended because the user previously
    clicked 'Keep File' (DISMISSED) or restored them from Quarantine, unless modified afterward.
    """
    suppressed: set[int] = set()
    dismissed = conn.execute(
        """
        SELECT r.file_id, r.created_at, f.modified_at
        FROM recommendations r
        JOIN files f ON r.file_id = f.id
        WHERE r.status = 'DISMISSED'
        """
    ).fetchall()
    for row in dismissed:
        if float(row["modified_at"] or 0.0) <= float(row["created_at"] or 0.0) + 1.0:
            suppressed.add(row["file_id"])

    restored = conn.execute(
        """
        SELECT f.id, ud.timestamp, f.modified_at
        FROM user_decisions ud
        JOIN files f ON ud.file_path = f.path
        WHERE ud.decision = 'RESTORE'
        """
    ).fetchall()
    for row in restored:
        if float(row["modified_at"] or 0.0) <= float(row["timestamp"] or 0.0) + 1.0:
            suppressed.add(row["id"])

    return suppressed


def _confirmation_tier(rec_type: str, confidence: float, is_backed_up: bool, is_duplicate: bool) -> str:
    if rec_type == "DELETE" and (is_duplicate or is_backed_up) and confidence >= 0.90:
        return "high_confidence_duplicate"
    if not is_duplicate and not is_backed_up and confidence < 0.85:
        return "high_risk_unique"
    return "medium_confidence_review"


def generate_recommendations() -> int:
    """
    Analyzes indexed files, content metadata, relationships, and backup state to
    produce actionable, explainable recommendations while respecting prior user decisions.
    """
    now = time.time()
    count = 0

    with get_db() as conn:
        # Rebuild perceptual, archive, version-chain, project, and backup graph first
        rebuild_relationships_and_backups(conn)

        suppressed_ids = _get_suppressed_file_ids(conn)

        # Clear only previous PENDING recommendations; keep DISMISSED / ACTED history intact
        conn.execute("DELETE FROM recommendations WHERE status = 'PENDING'")
        recommended_ids: set[int] = set()

        def _insert_rec(
            file_id: int,
            rec_type: str,
            group_key: str,
            title: str,
            reason: str,
            confidence: float,
            savings_bytes: int,
            is_backed_up: bool,
            is_duplicate: bool = False,
        ) -> None:
            nonlocal count
            if file_id in suppressed_ids or file_id in recommended_ids:
                return
            tier = _confirmation_tier(rec_type, confidence, is_backed_up, is_duplicate)
            conn.execute(
                """
                INSERT INTO recommendations (
                    file_id, recommendation_type, group_key, title, reason,
                    confidence, potential_saving_bytes, status, created_at,
                    confirmation_tier, has_verified_backup
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?)
                """,
                (
                    file_id,
                    rec_type,
                    group_key,
                    title,
                    reason,
                    round(confidence, 3),
                    savings_bytes,
                    now,
                    tier,
                    1 if is_backed_up else 0,
                ),
            )
            recommended_ids.add(file_id)
            count += 1

        # 1. Exact Cryptographic Duplicates (smart primary selection + hardlink guard)
        duplicate_groups = conn.execute(
            """
            SELECT hash, COUNT(*) as cnt
            FROM files
            WHERE hash IS NOT NULL AND is_symlink = 0 AND is_quarantined = 0 AND is_deleted = 0
            GROUP BY hash
            HAVING cnt > 1
            """
        ).fetchall()

        for group in duplicate_groups:
            dupes = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT f.id, f.path, f.filename, f.size, f.created_at, f.modified_at,
                           f.inode, f.device_id, f.nlink,
                           c.category, c.deletion_risk, c.project_root, c.is_backed_up
                    FROM files f
                    JOIN classifications c ON f.id = c.file_id
                    WHERE f.hash = ? AND f.is_symlink = 0 AND f.is_quarantined = 0 AND f.is_deleted = 0
                    """,
                    (group["hash"],),
                ).fetchall()
            ]
            if len(dupes) < 2:
                continue

            primary_file, redundant_files = pick_primary_and_duplicates(dupes)
            primary_inode_key = (
                (primary_file.get("device_id"), primary_file.get("inode"))
                if primary_file.get("inode")
                else None
            )

            for red in redundant_files:
                # Skip hardlinks pointing to the exact same disk blocks as primary
                red_inode_key = (red.get("device_id"), red.get("inode")) if red.get("inode") else None
                if primary_inode_key and red_inode_key == primary_inode_key:
                    continue

                is_protected = red["deletion_risk"] == "protected" or red["category"] in ("source_code", "project_asset")
                rec_type = "REVIEW" if is_protected else "DELETE"
                confidence = 0.72 if is_protected else 0.99
                reason = (
                    f"Exact byte-for-byte duplicate (SHA-256 match) of primary '{primary_file['filename']}' "
                    f"at '{primary_file['path']}'. Primary copy is preserved."
                )
                _insert_rec(
                    red["id"],
                    rec_type,
                    "exact_duplicates",
                    f"Duplicate of {primary_file['filename']}",
                    reason,
                    confidence,
                    red["size"],
                    is_backed_up=True,
                    is_duplicate=True,
                )

        # 2. Perceptual Near-Duplicate Photos
        near_dupes = conn.execute(
            """
            SELECT r.source_file_id, r.target_file_id, r.confidence, r.details,
                   f.filename, f.size, c.deletion_risk, c.is_backed_up
            FROM relationships r
            JOIN files f ON r.source_file_id = f.id
            JOIN classifications c ON f.id = c.file_id
            WHERE r.relationship_type = 'near_duplicate_image'
              AND f.is_quarantined = 0 AND f.is_deleted = 0
            """
        ).fetchall()
        for nd in near_dupes:
            if nd["deletion_risk"] == "protected":
                continue
            _insert_rec(
                nd["source_file_id"],
                "REVIEW",
                "near_duplicates",
                f"Near-duplicate image: {nd['filename']}",
                f"{nd['details']}. Review before removing in case this frame captures a unique moment.",
                float(nd["confidence"] or 0.80),
                nd["size"],
                is_backed_up=bool(nd["is_backed_up"]),
                is_duplicate=True,
            )

        # 3. Semantic Archive Mirrors (identical archive contents under different names/compression)
        arch_mirrors = conn.execute(
            """
            SELECT r.source_file_id, r.confidence, r.details,
                   f.filename, f.size, c.deletion_risk, c.is_backed_up
            FROM relationships r
            JOIN files f ON r.source_file_id = f.id
            JOIN classifications c ON f.id = c.file_id
            WHERE r.relationship_type = 'archive_mirror'
              AND f.is_quarantined = 0 AND f.is_deleted = 0
            """
        ).fetchall()
        for am in arch_mirrors:
            _insert_rec(
                am["source_file_id"],
                "REVIEW",
                "archive_duplicates",
                f"Archive duplicate: {am['filename']}",
                f"{am['details']}. Verified archive manifest match; keep one canonical archive.",
                float(am["confidence"] or 0.88),
                am["size"],
                is_backed_up=True,
                is_duplicate=True,
            )

        # 4. Version Chains (`report.pdf` -> `report_final.pdf` -> `report_final2.pdf`)
        ver_rows = conn.execute(
            """
            SELECT r.source_file_id, r.confidence, r.details,
                   f.filename, f.size, c.is_backed_up
            FROM relationships r
            JOIN files f ON r.source_file_id = f.id
            JOIN classifications c ON f.id = c.file_id
            WHERE r.relationship_type = 'version_chain'
              AND f.is_quarantined = 0 AND f.is_deleted = 0
            """
        ).fetchall()
        for vr in ver_rows:
            _insert_rec(
                vr["source_file_id"],
                "REVIEW",
                "version_chains",
                f"Older version candidate: {vr['filename']}",
                f"{vr['details']}. Confirm the newest retained version contains everything you need.",
                float(vr["confidence"] or 0.78),
                vr["size"],
                is_backed_up=bool(vr["is_backed_up"]),
                is_duplicate=False,
            )

        # 5. Obsolete Installers
        installers = conn.execute(
            """
            SELECT f.id, f.filename, f.size, c.confidence, c.reasons, c.is_backed_up
            FROM files f
            JOIN classifications c ON f.id = c.file_id
            WHERE c.category = 'installer' AND c.subcategory = 'obsolete_installer'
              AND f.is_quarantined = 0 AND f.is_deleted = 0
            """
        ).fetchall()
        for inst in installers:
            conf = float(inst["confidence"] or 0.92)
            rec_type = "DELETE" if conf >= 0.88 else "REVIEW"
            reason = (
                f"Downloaded software installer '{inst['filename']}' ({inst['size'] // (1024*1024)} MB). "
                f"{inst['reasons']}"
            )
            _insert_rec(
                inst["id"],
                rec_type,
                "obsolete_installers",
                f"Obsolete installer: {inst['filename']}",
                reason,
                conf,
                inst["size"],
                is_backed_up=bool(inst["is_backed_up"]),
            )

        # 6. Project Build Artifacts (`dist/`, `build/`, `target/`)
        build_items = conn.execute(
            """
            SELECT f.id, f.filename, f.size, c.confidence, c.reasons, c.is_backed_up
            FROM files f
            JOIN classifications c ON f.id = c.file_id
            WHERE c.category = 'build_artifact'
              AND f.is_quarantined = 0 AND f.is_deleted = 0
            """
        ).fetchall()
        for bi in build_items:
            _insert_rec(
                bi["id"],
                "REVIEW",
                "build_artifacts",
                f"Build artifact: {bi['filename']}",
                f"{bi['reasons']} Can typically be regenerated from project source code.",
                float(bi["confidence"] or 0.86),
                bi["size"],
                is_backed_up=bool(bi["is_backed_up"]),
            )

        # 7. Aged Screenshots
        screenshots = conn.execute(
            """
            SELECT f.id, f.filename, f.size, c.confidence, c.reasons, c.is_backed_up
            FROM files f
            JOIN classifications c ON f.id = c.file_id
            WHERE c.category = 'screenshot' AND c.subcategory = 'aged_screenshot'
              AND f.is_quarantined = 0 AND f.is_deleted = 0
            """
        ).fetchall()
        for sc in screenshots:
            _insert_rec(
                sc["id"],
                "REVIEW",
                "aged_screenshots",
                f"Aged screenshot: {sc['filename']}",
                f"{sc['reasons']} Screenshots are predominantly transient visual references.",
                float(sc["confidence"] or 0.84),
                sc["size"],
                is_backed_up=bool(sc["is_backed_up"]),
            )

        # 8. Temporary / Intermediate Exports & Renders (excluding source code/project assets)
        temp_exports = conn.execute(
            """
            SELECT f.id, f.filename, f.size, c.confidence, c.is_backed_up
            FROM files f
            JOIN classifications c ON f.id = c.file_id
            WHERE c.category = 'temporary_export'
              AND c.deletion_risk != 'protected'
              AND f.is_quarantined = 0 AND f.is_deleted = 0
            """
        ).fetchall()
        for te in temp_exports:
            reason = (
                f"File '{te['filename']}' appears to be a generated export, test render, or temporary draft. "
                "Review to confirm whether a final version exists."
            )
            _insert_rec(
                te["id"],
                "REVIEW",
                "temporary_exports",
                f"Temporary export: {te['filename']}",
                reason,
                float(te["confidence"] or 0.80),
                te["size"],
                is_backed_up=bool(te["is_backed_up"]),
            )

        # 9. Large Inactive Files (> 100MB, not modified in 6 months, strictly protecting code/projects)
        six_months_ago = now - (180 * 24 * 3600)
        large_inactive = conn.execute(
            """
            SELECT f.id, f.filename, f.size, c.category, c.is_backed_up, c.backup_locations
            FROM files f
            JOIN classifications c ON f.id = c.file_id
            WHERE f.size > 100 * 1024 * 1024
              AND f.modified_at < ?
              AND c.deletion_risk NOT IN ('protected', 'high')
              AND c.category NOT IN ('source_code', 'project_asset', 'sensitive_document')
              AND (c.project_root IS NULL OR c.project_root = '')
              AND f.is_quarantined = 0 AND f.is_deleted = 0
            """,
            (six_months_ago,),
        ).fetchall()
        for lf in large_inactive:
            backup_note = (
                f" Verified copy exists at: {lf['backup_locations']}."
                if lf["is_backed_up"]
                else " No verified backup copy detected—consider archiving rather than deleting."
            )
            reason = (
                f"Large file ({lf['size'] // (1024*1024)} MB) untouched for over 6 months.{backup_note}"
            )
            _insert_rec(
                lf["id"],
                "ARCHIVE",
                "large_inactive",
                f"Large inactive file: {lf['filename']}",
                reason,
                0.76 if lf["is_backed_up"] else 0.68,
                lf["size"],
                is_backed_up=bool(lf["is_backed_up"]),
            )

        conn.commit()
    return count

