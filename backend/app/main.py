from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import json
import os
import psutil
import threading
import time
from typing import List, Optional

from app.config import DEFAULT_SCAN_TARGETS
from app.database.db import init_db, get_db
from app.engine.scanner import scan_directories
from app.engine.recommender import generate_recommendations
from app.engine.quarantine import quarantine_file, restore_file, purge_file
from app.engine.health_score import compute_health_metrics
from app.engine.advisor import query_advisor, submit_advisor_feedback
from app.engine.feedback import record_user_decision
from app.engine.relationships import pick_primary_and_duplicates
from app.engine.semantic_index import index_semantic_batch
from app.engine.aj_bridge import get_aj_status, evict_aj_vram
from app.engine.background_service import automation_service, run_maintenance_cycle


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    automation_service.start()
    try:
        yield
    finally:
        automation_service.stop()


app = FastAPI(
    title="Data Organizer API",
    description="Local-first AI storage intelligence agent powered by Augmented Jackdaw (AJ)",
    version="2.0.0",
    lifespan=lifespan,
)

# CORS enabled for Vite frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Request Models
class ScanRequest(BaseModel):
    targets: List[str]
    max_files: Optional[int] = None
    incremental: Optional[bool] = True


class QuarantineActionRequest(BaseModel):
    file_id: int
    retention_days: Optional[int] = 30


class BatchQuarantineRequest(BaseModel):
    file_ids: List[int]
    retention_days: Optional[int] = 30


class RestoreRequest(BaseModel):
    quarantine_id: int


class PurgeRequest(BaseModel):
    quarantine_id: int


class ChatRequest(BaseModel):
    message: str
    session_id: Optional[str] = None
    images: Optional[List[str]] = None
    use_aj: Optional[bool] = True


class ChatFeedbackRequest(BaseModel):
    turn_id: Optional[str] = None
    outcome: str
    corrected_response: Optional[str] = None


class NotificationStatusRequest(BaseModel):
    status: str  # READ | IGNORED | ACTED


class CadenceRequest(BaseModel):
    cadence_mode: str  # weekly | daily


# Thread-safe scan status
scan_state_lock = threading.Lock()
scan_state = {
    "is_scanning": False,
    "current_step": "idle",
    "progress_percent": 0,
    "current_index": 0,
    "total_files": 0,
    "current_file": "",
    "last_result": None,
    "error": None,
}


def scan_progress_callback(info: dict):
    with scan_state_lock:
        curr = info.get("current", 0)
        tot = max(1, info.get("total", 1))
        scan_state["current_step"] = info.get("step", "scanning")
        scan_state["current_index"] = curr
        scan_state["total_files"] = tot
        scan_state["current_file"] = info.get("current_file", "")
        scan_state["progress_percent"] = min(99, int((curr / tot) * 100))


def run_background_scan(targets: List[str], max_files: Optional[int], incremental: bool = True):
    global scan_state
    try:
        with scan_state_lock:
            scan_state["is_scanning"] = True
            scan_state["current_step"] = "discovering_files"
            scan_state["progress_percent"] = 5
            scan_state["error"] = None

        res = scan_directories(
            targets,
            progress_callback=scan_progress_callback,
            max_files=max_files,
            incremental=incremental,
        )

        with scan_state_lock:
            scan_state["current_step"] = "generating_recommendations"
            scan_state["progress_percent"] = 88

        recs_count = generate_recommendations()
        res["recommendations_generated"] = recs_count

        with scan_state_lock:
            scan_state["current_step"] = "semantic_indexing"
            scan_state["progress_percent"] = 95

        sem_res = index_semantic_batch(limit=150)
        res["semantic_indexed"] = sem_res.get("indexed", 0)

        with get_db() as conn:
            savings = conn.execute(
                "SELECT COALESCE(SUM(potential_saving_bytes), 0) FROM recommendations WHERE status = 'PENDING'"
            ).fetchone()[0]
            conn.execute(
                """
                INSERT INTO scan_history (
                    scanned_paths, total_files, total_bytes, potential_savings_bytes, duration_ms, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    json.dumps(targets),
                    res.get("total_files", 0),
                    res.get("total_bytes", 0),
                    int(savings or 0),
                    res.get("duration_ms", 0),
                    time.time(),
                ),
            )
            conn.commit()

        with scan_state_lock:
            scan_state["last_result"] = res
            scan_state["current_step"] = "completed"
            scan_state["progress_percent"] = 100
    except Exception as e:
        with scan_state_lock:
            scan_state["error"] = str(e)
            scan_state["current_step"] = "error"
    finally:
        with scan_state_lock:
            scan_state["is_scanning"] = False


@app.get("/api/health")
def health():
    return {"status": "ok", "app": "Data Organizer", "version": "2.0.0"}


@app.get("/api/stats")
def get_stats():
    """Returns Storage Health Score, multi-drive usage, and indexed category metrics."""
    return compute_health_metrics()


@app.get("/api/scan/targets")
def get_scan_targets():
    """Lists available system directories and local drives (defaulting safely to user folders)."""
    available_drives = []
    for part in psutil.disk_partitions(all=False):
        try:
            if "cdrom" in part.opts or part.fstype == "":
                continue
            usage = psutil.disk_usage(part.mountpoint)
            available_drives.append({
                "path": part.mountpoint,
                "label": f"Drive {part.mountpoint.rstrip('\\')} ({usage.total // (1024**3)} GB)",
                "fstype": part.fstype,
                "total_bytes": usage.total,
                "free_bytes": usage.free,
                "used_bytes": usage.used,
                "percent_used": usage.percent,
            })
        except Exception:
            continue

    user_folders = []
    for target in DEFAULT_SCAN_TARGETS:
        if os.path.exists(target):
            user_folders.append({
                "path": target,
                "label": os.path.basename(target),
            })

    return {
        "drives": available_drives,
        "user_folders": user_folders,
        "default_targets": [f["path"] for f in user_folders] or [d["path"] for d in available_drives],
    }


@app.post("/api/scan/start")
def start_scan(req: ScanRequest):
    global scan_state
    with scan_state_lock:
        if scan_state["is_scanning"]:
            return {
                "success": True,
                "already_running": True,
                "message": "A scan is already actively running in the background",
                "status": scan_state,
            }

        scan_state["is_scanning"] = True
        scan_state["progress_percent"] = 0
        scan_state["current_step"] = "starting"
        scan_state["total_files"] = 0
        scan_state["current_file"] = ""
        scan_state["error"] = None

    t = threading.Thread(
        target=run_background_scan,
        args=(req.targets, req.max_files, bool(req.incremental)),
        daemon=True,
    )
    t.start()

    return {
        "success": True,
        "already_running": False,
        "message": "Scan started in background",
        "status": scan_state,
    }


@app.get("/api/scan/status")
def get_scan_status():
    with scan_state_lock:
        return dict(scan_state)


@app.get("/api/recommendations")
def get_recommendations(status: str = "PENDING", group_key: Optional[str] = None, limit: int = 50, offset: int = 0):
    """Fetches recommendations with pagination, confirmation tiers, and backup safety signals."""
    with get_db() as conn:
        where_clauses = ["r.status = ?"]
        params: list = [status]

        if group_key and group_key != "all":
            where_clauses.append("r.group_key = ?")
            params.append(group_key)

        where_sql = " AND ".join(where_clauses)

        total_count = conn.execute(f"SELECT COUNT(*) FROM recommendations r WHERE {where_sql}", params).fetchone()[0]
        total_savings = conn.execute(
            f"SELECT COALESCE(SUM(r.potential_saving_bytes), 0) FROM recommendations r WHERE {where_sql}",
            params,
        ).fetchone()[0]

        query = f"""
            SELECT
                r.id, r.file_id, r.recommendation_type, r.group_key, r.title,
                r.reason, r.confidence, r.potential_saving_bytes, r.status, r.created_at,
                r.confirmation_tier, r.has_verified_backup,
                f.path, f.filename, f.size, f.modified_at,
                c.category, c.deletion_risk, c.importance_score,
                c.project_root, c.is_backed_up, c.backup_locations
            FROM recommendations r
            JOIN files f ON r.file_id = f.id
            JOIN classifications c ON f.id = c.file_id
            WHERE {where_sql}
            ORDER BY r.potential_saving_bytes DESC
            LIMIT ? OFFSET ?
        """
        recs = conn.execute(query, params + [limit, offset]).fetchall()

        return {
            "total_count": total_count,
            "total_savings_bytes": total_savings,
            "limit": limit,
            "offset": offset,
            "items": [dict(row) for row in recs],
        }


@app.get("/api/duplicates")
def get_duplicate_groups(mode: str = "exact", limit: int = 30, offset: int = 0):
    """
    Returns paginated duplicate/similarity clusters across 4 modes:
    - exact: SHA-256 identical files (smart primary ranking)
    - near: perceptual near-duplicate images (`near_duplicate_image`)
    - versions: filename version chains (`version_chain`)
    - archives: semantic archive mirrors (`archive_mirror`)
    """
    rel_map = {
        "near": "near_duplicate_image",
        "versions": "version_chain",
        "archives": "archive_mirror",
    }

    with get_db() as conn:
        if mode in rel_map:
            rel_type = rel_map[mode]
            total_groups_count = conn.execute(
                """
                SELECT COUNT(DISTINCT r.group_id)
                FROM relationships r
                JOIN files f ON r.source_file_id = f.id
                WHERE r.relationship_type = ? AND f.is_quarantined = 0 AND f.is_deleted = 0
                """,
                (rel_type,),
            ).fetchone()[0]

            groups = conn.execute(
                """
                SELECT r.group_id, MAX(r.target_file_id) as primary_id, SUM(f.size) as total_size
                FROM relationships r
                JOIN files f ON r.source_file_id = f.id
                WHERE r.relationship_type = ? AND f.is_quarantined = 0 AND f.is_deleted = 0
                GROUP BY r.group_id
                ORDER BY total_size DESC
                LIMIT ? OFFSET ?
                """,
                (rel_type, limit, offset),
            ).fetchall()

            result = []
            for g in groups:
                primary_row = conn.execute(
                    """
                    SELECT f.id, f.path, f.filename, f.size, f.created_at, f.modified_at,
                           c.category, c.deletion_risk, cm.width, cm.height
                    FROM files f
                    LEFT JOIN classifications c ON f.id = c.file_id
                    LEFT JOIN content_meta cm ON f.id = cm.file_id
                    WHERE f.id = ? AND f.is_quarantined = 0 AND f.is_deleted = 0
                    """,
                    (g["primary_id"],),
                ).fetchone()

                dup_rows = conn.execute(
                    """
                    SELECT f.id, f.path, f.filename, f.size, f.created_at, f.modified_at,
                           c.category, c.deletion_risk, cm.width, cm.height,
                           r.details, r.confidence
                    FROM relationships r
                    JOIN files f ON r.source_file_id = f.id
                    LEFT JOIN classifications c ON f.id = c.file_id
                    LEFT JOIN content_meta cm ON f.id = cm.file_id
                    WHERE r.relationship_type = ? AND r.group_id = ?
                      AND f.is_quarantined = 0 AND f.is_deleted = 0
                    ORDER BY f.size DESC
                    """,
                    (rel_type, g["group_id"]),
                ).fetchall()

                if dup_rows:
                    result.append({
                        "hash": g["group_id"],
                        "mode": mode,
                        "total_size": g["total_size"],
                        "primary": dict(primary_row) if primary_row else None,
                        "duplicates": [dict(d) for d in dup_rows],
                    })

            return {
                "total_groups": total_groups_count,
                "limit": limit,
                "offset": offset,
                "mode": mode,
                "groups": result,
            }

        # Default: Exact cryptographic SHA-256 duplicates
        total_groups_count = conn.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT hash FROM files
                WHERE hash IS NOT NULL AND is_symlink = 0 AND is_quarantined = 0 AND is_deleted = 0
                GROUP BY hash
                HAVING COUNT(*) > 1
            )
            """
        ).fetchone()[0]

        groups = conn.execute(
            """
            SELECT hash, COUNT(*) as cnt, SUM(size) as total_size
            FROM files
            WHERE hash IS NOT NULL AND is_symlink = 0 AND is_quarantined = 0 AND is_deleted = 0
            GROUP BY hash
            HAVING cnt > 1
            ORDER BY total_size DESC
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        ).fetchall()

        result = []
        for g in groups:
            files_in_group = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT f.id, f.path, f.filename, f.size, f.created_at, f.modified_at,
                           c.category, c.deletion_risk, c.project_root
                    FROM files f
                    JOIN classifications c ON f.id = c.file_id
                    WHERE f.hash = ? AND f.is_symlink = 0 AND f.is_quarantined = 0 AND f.is_deleted = 0
                    """,
                    (g["hash"],),
                ).fetchall()
            ]
            if len(files_in_group) > 1:
                primary, duplicates = pick_primary_and_duplicates(files_in_group)
                result.append({
                    "hash": g["hash"],
                    "mode": "exact",
                    "total_size": g["total_size"],
                    "primary": primary,
                    "duplicates": duplicates,
                })

        return {
            "total_groups": total_groups_count,
            "limit": limit,
            "offset": offset,
            "mode": "exact",
            "groups": result,
        }


@app.get("/api/projects")
def get_projects(limit: int = 20):
    """Returns project-aware storage breakdown across detected software/work projects."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT c.project_root,
                   COUNT(*) as file_count,
                   COALESCE(SUM(f.size), 0) as total_bytes,
                   COALESCE(SUM(CASE WHEN c.category IN ('source_code', 'project_asset') THEN f.size ELSE 0 END), 0) as active_bytes,
                   COALESCE(SUM(CASE WHEN c.category = 'build_artifact' THEN f.size ELSE 0 END), 0) as build_bytes,
                   COALESCE(SUM(CASE WHEN c.is_backed_up = 1 THEN 1 ELSE 0 END), 0) as backed_up_files
            FROM files f
            JOIN classifications c ON f.id = c.file_id
            WHERE c.project_root IS NOT NULL AND c.project_root != ''
              AND f.is_quarantined = 0 AND f.is_deleted = 0
            GROUP BY c.project_root
            ORDER BY total_bytes DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

        projects = []
        for r in rows:
            proj_root = r["project_root"]
            ext_rows = conn.execute(
                """
                SELECT COUNT(*), COALESCE(SUM(f.size), 0)
                FROM relationships rel
                JOIN files f ON rel.source_file_id = f.id
                WHERE rel.relationship_type = 'project_artifact'
                  AND rel.group_id = ?
                  AND f.is_quarantined = 0 AND f.is_deleted = 0
                """,
                (f"proj:{proj_root}",),
            ).fetchone()
            projects.append({
                "project_root": proj_root,
                "name": os.path.basename(proj_root.rstrip("\\/")) or proj_root,
                "file_count": r["file_count"],
                "total_bytes": r["total_bytes"],
                "active_bytes": r["active_bytes"],
                "build_bytes": r["build_bytes"],
                "backed_up_files": r["backed_up_files"],
                "related_external_count": int(ext_rows[0] or 0),
                "related_external_bytes": int(ext_rows[1] or 0),
            })
        return {"projects": projects}


@app.post("/api/recommendations/quarantine")
def quarantine_recommendation(req: QuarantineActionRequest):
    """Safely moves a recommended file to Quarantine."""
    try:
        return quarantine_file(req.file_id, req.retention_days or 30)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/recommendations/quarantine-batch")
def quarantine_batch(req: BatchQuarantineRequest):
    """Safely batch moves approved files to Quarantine."""
    results = []
    errors = []
    for fid in req.file_ids:
        try:
            res = quarantine_file(fid, req.retention_days or 30)
            results.append(res)
        except Exception as e:
            errors.append({"file_id": fid, "error": str(e)})
    return {"quarantined_count": len(results), "errors": errors}


@app.post("/api/recommendations/dismiss/{rec_id}")
def dismiss_recommendation(rec_id: int):
    """Dismisses a recommendation and feeds adaptive personalization + AJ memory."""
    file_path = None
    category = None
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT r.file_id, f.path, c.category
            FROM recommendations r
            JOIN files f ON r.file_id = f.id
            LEFT JOIN classifications c ON f.id = c.file_id
            WHERE r.id = ?
            """,
            (rec_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Recommendation {rec_id} not found")
        file_path = row["path"]
        category = row["category"]
        conn.execute("UPDATE recommendations SET status = 'DISMISSED' WHERE id = ?", (rec_id,))
        conn.commit()

    fb = record_user_decision(
        decision="DISMISSED",
        file_path=file_path,
        category=category,
        recommendation_id=rec_id,
        notes="User chose Keep File / Dismiss recommendation",
    )
    return {"success": True, "dismissed_id": rec_id, "calibration": fb.get("preference")}


@app.get("/api/quarantine")
def get_quarantine_items():
    """Lists all files in the Quarantine Vault with countdown and restore status."""
    with get_db() as conn:
        items = conn.execute(
            """
            SELECT id, file_id, original_path, quarantine_path, file_size,
                   quarantined_at, retention_days, purge_at, file_hash, status
            FROM quarantine
            WHERE status = 'QUARANTINED'
            ORDER BY quarantined_at DESC
            """
        ).fetchall()
        return [dict(item) for item in items]


@app.post("/api/quarantine/restore")
def restore_quarantined_item(req: RestoreRequest):
    """Restores a file from the Quarantine Vault back to its original location."""
    try:
        return restore_file(req.quarantine_id)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/quarantine/purge")
def purge_quarantined_item(req: PurgeRequest):
    """Permanently purges a file from the Quarantine Vault."""
    try:
        return purge_file(req.quarantine_id)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/chat")
def chat_with_advisor(req: ChatRequest):
    """Conversational Storage Advisor backed by AJ + hybrid FTS5/ChromaDB evidence."""
    return query_advisor(
        req.message,
        session_id=req.session_id,
        images=req.images,
        use_aj=True if req.use_aj is None else req.use_aj,
    )


@app.post("/api/chat/feedback")
def chat_feedback(req: ChatFeedbackRequest):
    """Records user rating/corrections for AJ continuous learning."""
    try:
        return submit_advisor_feedback(
            turn_id=req.turn_id,
            outcome=req.outcome,
            corrected_response=req.corrected_response,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/ai/status")
def ai_status():
    """Reports Augmented Jackdaw (AJ) integration status, capability mode, and VRAM lease."""
    return get_aj_status()


@app.post("/api/ai/vram/evict")
def ai_vram_evict():
    """Releases AJ inference weights from VRAM."""
    return evict_aj_vram()


@app.get("/api/notifications")
def list_notifications(limit: int = 10):
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT id, digest_type, title, summary, potential_savings_bytes, payload_json, status, created_at
            FROM notifications
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        items = []
        for r in rows:
            item = dict(r)
            try:
                item["payload"] = json.loads(item["payload_json"]) if item.get("payload_json") else None
            except Exception:
                item["payload"] = None
            items.append(item)
        return {"notifications": items}


@app.post("/api/notifications/{notif_id}/status")
def update_notification_status(notif_id: int, req: NotificationStatusRequest):
    norm = req.status.upper()
    if norm not in ("READ", "IGNORED", "ACTED"):
        raise HTTPException(status_code=400, detail="status must be READ, IGNORED, or ACTED")
    with get_db() as conn:
        conn.execute("UPDATE notifications SET status = ? WHERE id = ?", (norm, notif_id))
        conn.commit()
    return {"success": True, "id": notif_id, "status": norm}


@app.get("/api/automation/status")
def get_automation_status():
    return automation_service.status()


@app.post("/api/automation/cadence")
def set_automation_cadence(req: CadenceRequest):
    if req.cadence_mode not in ("weekly", "daily"):
        raise HTTPException(status_code=400, detail="cadence_mode must be 'weekly' or 'daily'")
    automation_service.cadence_mode = req.cadence_mode
    return {"success": True, "cadence_mode": automation_service.cadence_mode}


@app.post("/api/automation/run-now")
def trigger_automation_now():
    return run_maintenance_cycle(force=True, digest_type=automation_service.cadence_mode)

