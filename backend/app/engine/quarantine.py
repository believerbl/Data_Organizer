import os
import shutil
import time
from pathlib import Path
import app.config as config
from app.database.db import get_db
from app.engine.feedback import record_user_decision


def get_quarantine_dir() -> Path:
    env_override = os.getenv("DO_QUARANTINE_DIR")
    if env_override:
        return Path(env_override)
    return Path(config.QUARANTINE_DIR)


def quarantine_file(file_id: int, retention_days: int = 30) -> dict:
    """
    Safely moves a file to the managed quarantine vault.
    Never immediately deletes files. Records original metadata so it can be restored anytime.
    """
    q_dir = get_quarantine_dir()
    os.makedirs(q_dir, exist_ok=True)

    with get_db() as conn:
        row = conn.execute(
            """
            SELECT f.*, c.category FROM files f
            LEFT JOIN classifications c ON f.id = c.file_id
            WHERE f.id = ?
            """,
            (file_id,),
        ).fetchone()
        if not row:
            raise ValueError(f"File with ID {file_id} not found.")

        orig_path = row["path"]
        if not os.path.exists(orig_path):
            raise FileNotFoundError(f"Source file does not exist on disk: {orig_path}")
        if os.path.islink(orig_path):
            raise ValueError(f"Refusing to quarantine symbolic link: {orig_path}")

        file_size = row["size"]
        file_hash = row["hash"]
        filename = row["filename"]
        category = row["category"]

        now = time.time()
        purge_at = now + (retention_days * 24 * 3600)

        # Subdirectory per day/batch for neat vault storage
        date_folder = time.strftime("%Y-%m-%d", time.localtime(now))
        vault_subfolder = q_dir / date_folder
        os.makedirs(vault_subfolder, exist_ok=True)

        target_name = f"{int(now)}_{file_id}_{filename}"
        dest_path = vault_subfolder / target_name

        # Perform safe move
        shutil.move(orig_path, str(dest_path))

        # Update files table & record in quarantine table
        conn.execute("UPDATE files SET is_quarantined = 1 WHERE id = ?", (file_id,))
        cur = conn.execute(
            """
            INSERT INTO quarantine (
                file_id, original_path, quarantine_path, file_size,
                quarantined_at, retention_days, purge_at, file_hash, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'QUARANTINED')
            """,
            (
                file_id, orig_path, str(dest_path), file_size,
                now, retention_days, purge_at, file_hash,
            ),
        )
        quarantine_id = cur.lastrowid

        # Mark pending recommendations as acted
        conn.execute(
            "UPDATE recommendations SET status = 'ACTED' WHERE file_id = ? AND status = 'PENDING'",
            (file_id,),
        )
        conn.commit()

    record_user_decision(
        decision="QUARANTINE",
        file_path=orig_path,
        category=category,
        notes="File moved to safe quarantine vault",
    )

    return {
        "success": True,
        "quarantine_id": quarantine_id,
        "original_path": orig_path,
        "quarantine_path": str(dest_path),
        "retention_days": retention_days,
        "purge_at": purge_at,
    }


def restore_file(quarantine_id: int) -> dict:
    """
    Restores a file from the quarantine vault back to its exact original path.
    Recreates directories if deleted and prevents re-recommendation of restored copies.
    """
    with get_db() as conn:
        q_row = conn.execute("SELECT * FROM quarantine WHERE id = ?", (quarantine_id,)).fetchone()
        if not q_row:
            raise ValueError(f"Quarantine record {quarantine_id} not found.")

        quarantine_path = q_row["quarantine_path"]
        orig_path = q_row["original_path"]
        file_id = q_row["file_id"]

        if not os.path.exists(quarantine_path):
            raise FileNotFoundError(f"Quarantined copy missing: {quarantine_path}")

        os.makedirs(os.path.dirname(orig_path), exist_ok=True)

        target_restore_path = orig_path
        if os.path.exists(orig_path):
            p = Path(orig_path)
            target_restore_path = str(p.parent / f"{p.stem}_restored{p.suffix}")

        shutil.move(quarantine_path, target_restore_path)

        now = time.time()
        conn.execute(
            "UPDATE quarantine SET status = 'RESTORED', restored_at = ? WHERE id = ?",
            (now, quarantine_id),
        )

        category = None
        if file_id:
            conn.execute("UPDATE files SET is_quarantined = 0 WHERE id = ?", (file_id,))
            conn.execute(
                "UPDATE recommendations SET status = 'DISMISSED' WHERE file_id = ?",
                (file_id,),
            )
            cat_row = conn.execute(
                "SELECT category FROM classifications WHERE file_id = ?", (file_id,)
            ).fetchone()
            if cat_row:
                category = cat_row["category"]

        conn.commit()

    record_user_decision(
        decision="RESTORE",
        file_path=orig_path,
        category=category,
        notes="File restored from quarantine to original location",
    )

    return {
        "success": True,
        "restored_path": target_restore_path,
        "quarantine_id": quarantine_id,
    }


def purge_file(quarantine_id: int) -> dict:
    """Permanently deletes a file from the quarantine vault."""
    with get_db() as conn:
        q_row = conn.execute("SELECT * FROM quarantine WHERE id = ?", (quarantine_id,)).fetchone()
        if not q_row:
            raise ValueError(f"Quarantine record {quarantine_id} not found.")

        quarantine_path = q_row["quarantine_path"]
        file_id = q_row["file_id"]

        if os.path.exists(quarantine_path):
            os.remove(quarantine_path)

        conn.execute("UPDATE quarantine SET status = 'PURGED' WHERE id = ?", (quarantine_id,))
        if file_id:
            conn.execute("UPDATE files SET is_deleted = 1 WHERE id = ?", (file_id,))

        conn.commit()
        return {"success": True, "quarantine_id": quarantine_id}


def purge_expired_quarantined(auto_purge: bool = False) -> dict:
    """
    Finds quarantined items past `purge_at`.
    If `auto_purge=True`, purges them automatically; otherwise returns expiring/expired
    counts so the notification engine can alert the user safely.
    """
    now = time.time()
    soon = now + (48 * 3600)
    with get_db() as conn:
        expired = conn.execute(
            "SELECT id, original_path, file_size FROM quarantine WHERE status = 'QUARANTINED' AND purge_at <= ?",
            (now,),
        ).fetchall()
        expiring_soon = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(file_size), 0) FROM quarantine "
            "WHERE status = 'QUARANTINED' AND purge_at > ? AND purge_at <= ?",
            (now, soon),
        ).fetchone()

    purged_ids = []
    if auto_purge:
        for row in expired:
            try:
                purge_file(row["id"])
                purged_ids.append(row["id"])
            except Exception:
                continue

    return {
        "expired_count": len(expired),
        "expired_bytes": sum(int(r["file_size"] or 0) for r in expired),
        "purged_count": len(purged_ids),
        "expiring_soon_count": int(expiring_soon[0] or 0),
        "expiring_soon_bytes": int(expiring_soon[1] or 0),
    }
