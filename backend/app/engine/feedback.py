import logging
import time
from pathlib import Path
from typing import Optional
from app.database.db import get_db

logger = logging.getLogger(__name__)


def get_calibration_profile() -> dict:
    """
    Derives conservative per-category thresholds and confidence adjustments
    from persisted user decisions (`adaptive_preferences`).
    Never lowers protection for `sensitive_document`, `source_code`, or `project_asset`.
    """
    profile = {
        "screenshot_retention_days": None,
        "installer_retention_days": None,
        "category_confidence_adjustments": {},
    }
    try:
        with get_db() as conn:
            rows = conn.execute(
                "SELECT pref_key, accept_count, dismiss_count, restore_count, "
                "confidence_adjustment, retention_days_override FROM adaptive_preferences"
            ).fetchall()
            for r in rows:
                key = r["pref_key"]
                if key.startswith("category:"):
                    cat = key.split(":", 1)[1]
                    profile["category_confidence_adjustments"][cat] = float(r["confidence_adjustment"] or 0.0)
                    if cat == "screenshot" and r["retention_days_override"]:
                        profile["screenshot_retention_days"] = int(r["retention_days_override"])
                    elif cat == "installer" and r["retention_days_override"]:
                        profile["installer_retention_days"] = int(r["retention_days_override"])
    except Exception as exc:
        logger.debug(f"[Feedback] calibration lookup skipped: {exc}")
    return profile


def record_user_decision(
    *,
    decision: str,
    file_path: str,
    category: Optional[str] = None,
    recommendation_id: Optional[int] = None,
    notes: str = "",
) -> dict:
    """
    Persists user decision (`QUARANTINE`, `RESTORE`, `DISMISSED`), updates
    `adaptive_preferences`, and forwards strong preference signals to AJ's
    scoped `storage_memory` namespace when available.
    """
    now = time.time()
    norm_decision = decision.upper()
    resolved_cat = category

    with get_db() as conn:
        if not resolved_cat and file_path:
            row = conn.execute(
                """
                SELECT c.category FROM files f
                JOIN classifications c ON f.id = c.file_id
                WHERE f.path = ?
                """,
                (file_path,),
            ).fetchone()
            if row:
                resolved_cat = row["category"]

        conn.execute(
            """
            INSERT INTO user_decisions (recommendation_id, file_path, decision, timestamp, notes)
            VALUES (?, ?, ?, ?, ?)
            """,
            (recommendation_id, file_path, norm_decision, now, notes),
        )

        updated_pref = None
        if resolved_cat:
            pref_key = f"category:{resolved_cat}"
            existing = conn.execute(
                "SELECT * FROM adaptive_preferences WHERE pref_key = ?", (pref_key,)
            ).fetchone()

            acc = int(existing["accept_count"]) if existing else 0
            dis = int(existing["dismiss_count"]) if existing else 0
            res = int(existing["restore_count"]) if existing else 0
            retention_override = existing["retention_days_override"] if existing else None

            if norm_decision == "QUARANTINE":
                acc += 1
            elif norm_decision == "DISMISSED":
                dis += 1
            elif norm_decision == "RESTORE":
                res += 1

            # Conservative calibration:
            # Restores weigh 2x dismissals so false positives rapidly make the engine more cautious.
            # Accepts nudge confidence slightly up (capped at +0.06), never overriding safety locks.
            total_negative = dis + (res * 2)
            raw_adj = (acc * 0.01) - (total_negative * 0.03)
            adj = max(-0.20, min(0.06, round(raw_adj, 3)))

            if resolved_cat == "screenshot":
                if total_negative >= 3:
                    retention_override = 90
                elif acc >= 5 and total_negative == 0:
                    retention_override = 21

            conn.execute(
                """
                INSERT INTO adaptive_preferences (
                    pref_key, accept_count, dismiss_count, restore_count,
                    confidence_adjustment, retention_days_override, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(pref_key) DO UPDATE SET
                    accept_count = excluded.accept_count,
                    dismiss_count = excluded.dismiss_count,
                    restore_count = excluded.restore_count,
                    confidence_adjustment = excluded.confidence_adjustment,
                    retention_days_override = excluded.retention_days_override,
                    updated_at = excluded.updated_at
                """,
                (pref_key, acc, dis, res, adj, retention_override, now),
            )
            updated_pref = {
                "pref_key": pref_key,
                "accept_count": acc,
                "dismiss_count": dis,
                "restore_count": res,
                "confidence_adjustment": adj,
                "retention_days_override": retention_override,
            }

        conn.commit()

    # Forward high-signal preferences to AJ's isolated storage_memory RAG store (non-fatal)
    if updated_pref and resolved_cat:
        _sync_preference_to_aj_memory(resolved_cat, norm_decision, updated_pref, file_path)

    return {"recorded": True, "category": resolved_cat, "preference": updated_pref}


def _sync_preference_to_aj_memory(category: str, decision: str, pref: dict, file_path: str) -> None:
    try:
        from app.engine.aj_bridge import save_storage_memory

        neg = pref["dismiss_count"] + pref["restore_count"] * 2
        if decision == "RESTORE":
            ext = Path(file_path).suffix.lower() or "files"
            save_storage_memory(
                f"User restored '{Path(file_path).name}' ({category}, {ext}) from quarantine; "
                f"treat similar {category} files conservatively."
            )
        elif decision == "DISMISSED" and neg >= 3 and neg % 3 == 0:
            save_storage_memory(
                f"User repeatedly preserves {category} files (dismissals={pref['dismiss_count']}, "
                f"restores={pref['restore_count']}); prefer KEEP or REVIEW."
            )
        elif pref["accept_count"] >= 5 and pref["accept_count"] % 5 == 0 and neg == 0:
            save_storage_memory(
                f"User consistently approves quarantine of {category} candidates "
                f"(accepted={pref['accept_count']})."
            )
    except Exception as exc:
        logger.debug(f"[Feedback] AJ memory sync skipped: {exc}")
