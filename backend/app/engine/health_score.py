import os
import psutil
from app.database.db import get_db


def compute_health_metrics() -> dict:
    """
    Computes Storage Health Score (0-100) and real sub-scores across ALL detected drives:
    capacity, duplicates, junk cleanliness, organization, and backup/protection safety.
    """
    drives_list = []
    total_disk_bytes = 0
    total_used_bytes = 0
    total_free_bytes = 0

    try:
        for part in psutil.disk_partitions(all=False):
            try:
                if "cdrom" in part.opts or part.fstype == "":
                    continue
                usage = psutil.disk_usage(part.mountpoint)
                total_disk_bytes += usage.total
                total_used_bytes += usage.used
                total_free_bytes += usage.free

                drives_list.append({
                    "drive": part.mountpoint,
                    "device": part.device,
                    "fstype": part.fstype,
                    "total_bytes": usage.total,
                    "used_bytes": usage.used,
                    "free_bytes": usage.free,
                    "percent_used": usage.percent,
                })
            except (PermissionError, OSError):
                continue
    except Exception:
        pass

    if not drives_list:
        try:
            cur_drive = os.path.splitdrive(os.getcwd())[0] or "C:"
            if not cur_drive.endswith("\\"):
                cur_drive += "\\"
            usage = psutil.disk_usage(cur_drive)
            total_disk_bytes = usage.total
            total_used_bytes = usage.used
            total_free_bytes = usage.free
            drives_list.append({
                "drive": cur_drive,
                "device": cur_drive,
                "fstype": "NTFS",
                "total_bytes": usage.total,
                "used_bytes": usage.used,
                "free_bytes": usage.free,
                "percent_used": usage.percent,
            })
        except Exception:
            total_disk_bytes = 500 * (1024**3)
            total_used_bytes = 250 * (1024**3)
            total_free_bytes = 250 * (1024**3)

    disk_percent_used = (total_used_bytes / total_disk_bytes * 100) if total_disk_bytes > 0 else 50.0

    with get_db() as conn:
        total_files = conn.execute(
            "SELECT COUNT(*) FROM files WHERE is_quarantined = 0 AND is_deleted = 0"
        ).fetchone()[0]
        total_bytes = conn.execute(
            "SELECT COALESCE(SUM(size), 0) FROM files WHERE is_quarantined = 0 AND is_deleted = 0"
        ).fetchone()[0]

        dupe_stats = conn.execute(
            """
            SELECT COUNT(*), COALESCE(SUM(dupe_bytes), 0) FROM (
                SELECT hash, SUM(size) - MIN(size) AS dupe_bytes
                FROM files
                WHERE hash IS NOT NULL AND is_symlink = 0 AND is_quarantined = 0 AND is_deleted = 0
                GROUP BY hash
                HAVING COUNT(*) > 1
            )
            """
        ).fetchone()
        duplicate_groups_count = int(dupe_stats[0] or 0)
        dupe_bytes = int(dupe_stats[1] or 0)

        junk_bytes = conn.execute(
            """
            SELECT COALESCE(SUM(f.size), 0)
            FROM files f
            JOIN classifications c ON f.id = c.file_id
            WHERE c.category IN ('installer', 'screenshot', 'temporary_export', 'build_artifact')
              AND c.importance_score < 40
              AND f.is_quarantined = 0 AND f.is_deleted = 0
            """
        ).fetchone()[0]

        # Clutter vs organized calculation for real organization_score
        messy_bytes = conn.execute(
            """
            SELECT COALESCE(SUM(f.size), 0)
            FROM files f
            JOIN classifications c ON f.id = c.file_id
            WHERE (c.category IN ('temporary_export', 'versioned_duplicate', 'build_artifact')
                   OR (LOWER(f.path) LIKE '%\\downloads\\%' AND c.category IN ('installer', 'archive', 'general')))
              AND f.is_quarantined = 0 AND f.is_deleted = 0
            """
        ).fetchone()[0]

        protected_total = conn.execute(
            """
            SELECT COUNT(*) FROM classifications c
            JOIN files f ON c.file_id = f.id
            WHERE (c.deletion_risk IN ('protected', 'high') OR c.category IN ('sensitive_document', 'source_code', 'project_asset'))
              AND f.is_quarantined = 0 AND f.is_deleted = 0
            """
        ).fetchone()[0]

        backed_up_important = conn.execute(
            """
            SELECT COUNT(*) FROM classifications c
            JOIN files f ON c.file_id = f.id
            WHERE c.is_backed_up = 1
              AND (c.deletion_risk IN ('protected', 'high') OR c.category IN ('sensitive_document', 'source_code', 'project_asset', 'document', 'media'))
              AND f.is_quarantined = 0 AND f.is_deleted = 0
            """
        ).fetchone()[0]

        backed_up_count = conn.execute(
            "SELECT COUNT(*) FROM classifications WHERE is_backed_up = 1"
        ).fetchone()[0]

        protected_count = conn.execute(
            "SELECT COUNT(*) FROM classifications WHERE deletion_risk = 'protected'"
        ).fetchone()[0]

        project_count = conn.execute(
            "SELECT COUNT(DISTINCT project_root) FROM classifications WHERE project_root IS NOT NULL AND project_root != ''"
        ).fetchone()[0]

        near_duplicate_groups_count = conn.execute(
            "SELECT COUNT(DISTINCT group_id) FROM relationships WHERE relationship_type = 'near_duplicate_image'"
        ).fetchone()[0]

        version_chain_groups_count = conn.execute(
            "SELECT COUNT(DISTINCT group_id) FROM relationships WHERE relationship_type = 'version_chain'"
        ).fetchone()[0]

        archive_mirror_groups_count = conn.execute(
            "SELECT COUNT(DISTINCT group_id) FROM relationships WHERE relationship_type = 'archive_mirror'"
        ).fetchone()[0]

        semantic_indexed_count = conn.execute(
            "SELECT COUNT(*) FROM content_meta WHERE embedded_at IS NOT NULL"
        ).fetchone()[0]

        quarantine_stats = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(file_size), 0) FROM quarantine WHERE status = 'QUARANTINED'"
        ).fetchone()
        quarantined_count = quarantine_stats[0]
        quarantined_bytes = quarantine_stats[1]

        rec_stats = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(potential_saving_bytes), 0) FROM recommendations WHERE status = 'PENDING'"
        ).fetchone()
        pending_rec_count = rec_stats[0]
        potential_savings_bytes = rec_stats[1]

    # Dynamic multi-dimensional sub-scores
    capacity_score = max(10, min(100, int(100 - (disk_percent_used * 0.9))))

    if total_bytes > 0:
        dupe_ratio = dupe_bytes / total_bytes
        duplicates_score = max(15, min(100, int(100 - (dupe_ratio * 200))))
        junk_ratio = junk_bytes / total_bytes
        junk_score = max(15, min(100, int(100 - (junk_ratio * 150))))
        messy_ratio = messy_bytes / total_bytes
        version_penalty = min(20, version_chain_groups_count * 2)
        organization_score = max(20, min(100, int(96 - (messy_ratio * 140) - version_penalty)))
    else:
        duplicates_score = 100
        junk_score = 100
        organization_score = 100

    # Safety & Backup sub-score: baseline 65 for quarantine + protection locks + up to 35 for verified backups
    if protected_total > 0:
        backup_ratio = min(1.0, backed_up_important / max(1, protected_total))
        safety_score = max(55, min(100, int(65 + (backup_ratio * 35))))
    else:
        safety_score = 92

    overall_health = int(
        (capacity_score * 0.25)
        + (duplicates_score * 0.25)
        + (junk_score * 0.20)
        + (organization_score * 0.15)
        + (safety_score * 0.15)
    )

    return {
        "overall_health_score": overall_health,
        "sub_scores": {
            "capacity": capacity_score,
            "duplicates": duplicates_score,
            "junk_cleanliness": junk_score,
            "organization": organization_score,
            "safety": safety_score,
        },
        "disk": {
            "total_bytes": total_disk_bytes,
            "used_bytes": total_used_bytes,
            "free_bytes": total_free_bytes,
            "percent_used": disk_percent_used,
            "drives": drives_list,
        },
        "indexed": {
            "total_files": total_files,
            "total_bytes": total_bytes,
            "duplicate_bytes": dupe_bytes,
            "duplicate_groups_count": duplicate_groups_count,
            "near_duplicate_groups_count": near_duplicate_groups_count,
            "version_chain_groups_count": version_chain_groups_count,
            "archive_mirror_groups_count": archive_mirror_groups_count,
            "junk_bytes": junk_bytes,
            "protected_files_count": protected_count,
            "backed_up_count": backed_up_count,
            "project_count": project_count,
            "semantic_indexed_count": semantic_indexed_count,
            "quarantined_count": quarantined_count,
            "quarantined_bytes": quarantined_bytes,
            "pending_recommendations_count": pending_rec_count,
            "potential_savings_bytes": potential_savings_bytes,
        },
    }
