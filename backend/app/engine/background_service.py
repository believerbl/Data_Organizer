import ctypes
import json
import logging
import os
import subprocess
import sys
import threading
import time
from typing import List, Optional
import psutil
import app.config as config
from app.database.db import get_db
from app.engine.aj_bridge import get_aj_runtime, is_aj_training_active
from app.engine.quarantine import purge_expired_quarantined
from app.engine.recommender import generate_recommendations
from app.engine.scanner import scan_directories
from app.engine.semantic_index import index_semantic_batch

logger = logging.getLogger(__name__)


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


def get_idle_seconds() -> float:
    if sys.platform != "win32":
        return 0.0
    try:
        info = _LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(info)
        if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            elapsed_ms = ctypes.windll.kernel32.GetTickCount() - info.dwTime
            return max(0.0, elapsed_ms / 1000.0)
    except Exception:
        pass
    return 0.0


def is_on_low_battery() -> bool:
    try:
        batt = psutil.sensors_battery()
        if batt is not None and not batt.power_plugged and batt.percent < 35:
            return True
    except Exception:
        pass
    return False


def is_system_ready_for_background(idle_threshold: Optional[int] = None) -> tuple[bool, str]:
    threshold = config.IDLE_AUTOMATION_THRESHOLD_SECONDS if idle_threshold is None else idle_threshold
    if is_aj_training_active():
        return False, "aj_training_active"
    if is_on_low_battery():
        return False, "low_battery"
    idle_sec = get_idle_seconds()
    if idle_sec < threshold:
        return False, f"user_active (idle={idle_sec:.1f}s < {threshold}s)"
    try:
        if psutil.cpu_percent(interval=0.05) > 80.0:
            return False, "cpu_busy"
    except Exception:
        pass
    return True, "idle_ready"


def _compute_adaptive_digest_interval(conn) -> int:
    """
    Implements notification fatigue prevention (Data_Organizer.txt Section 10):
    doubles digest interval if recent notifications were ignored.
    """
    base = config.WEEKLY_DIGEST_INTERVAL_SECONDS
    recent = conn.execute(
        "SELECT status FROM notifications WHERE digest_type IN ('weekly', 'daily', 'threshold') ORDER BY created_at DESC LIMIT 3"
    ).fetchall()
    ignored_count = sum(1 for r in recent if r["status"] == "IGNORED")
    if ignored_count >= 2:
        return base * 4
    if ignored_count == 1:
        return base * 2
    return base


def _send_windows_toast(title: str, body: str) -> None:
    if sys.platform != "win32" or os.getenv("DO_NO_TOAST", "0") == "1":
        return
    try:
        safe_title = title.replace("'", " ")[:80]
        safe_body = body.replace("'", " ")[:180]
        ps_script = (
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
            "$tpl = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
            "[Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
            "$texts = $tpl.GetElementsByTagName('text');"
            f"$texts.Item(0).AppendChild($tpl.CreateTextNode('{safe_title}')) > $null;"
            f"$texts.Item(1).AppendChild($tpl.CreateTextNode('{safe_body}')) > $null;"
            "$toast = [Windows.UI.Notifications.ToastNotification]::new($tpl);"
            "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Data Organizer').Show($toast);"
        )
        subprocess.Popen(
            ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps_script],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


def generate_storage_digest(digest_type: str = "weekly", force: bool = False) -> Optional[dict]:
    """
    Creates an explainable Storage Review notification when recoverable candidates exist
    and cadence/fatigue rules allow.
    """
    now = time.time()
    with get_db() as conn:
        interval = _compute_adaptive_digest_interval(conn)
        last_notif = conn.execute(
            "SELECT created_at FROM notifications WHERE digest_type = ? ORDER BY created_at DESC LIMIT 1",
            (digest_type,),
        ).fetchone()
        if not force and last_notif and (now - float(last_notif["created_at"])) < interval:
            return None

        breakdown = conn.execute(
            """
            SELECT group_key, COUNT(*) as cnt, COALESCE(SUM(potential_saving_bytes), 0) as bytes
            FROM recommendations
            WHERE status = 'PENDING'
            GROUP BY group_key
            ORDER BY bytes DESC
            """
        ).fetchall()
        total_bytes = sum(int(r["bytes"] or 0) for r in breakdown)
        total_items = sum(int(r["cnt"] or 0) for r in breakdown)
        if total_items == 0 and not force:
            return None

        gb_val = total_bytes / (1024**3)
        mb_val = total_bytes / (1024**2)
        size_label = f"{gb_val:.2f} GB" if gb_val >= 1.0 else f"{mb_val:.1f} MB"
        title = f"Storage Review — {size_label} safe review candidates"
        parts = [
            f"{r['group_key'].replace('_', ' ')}: {r['cnt']} items ({int(r['bytes'] or 0) / (1024**2):.1f} MB)"
            for r in breakdown[:4]
        ]
        summary = (
            f"Found {total_items} reviewable files ({size_label}). " + "; ".join(parts)
            if parts
            else "Storage index is healthy with zero pending cleanup candidates."
        )
        payload = {"breakdown": [dict(r) for r in breakdown], "total_items": total_items}

        cur = conn.execute(
            """
            INSERT INTO notifications (
                digest_type, title, summary, potential_savings_bytes, payload_json, status, created_at
            ) VALUES (?, ?, ?, ?, ?, 'UNREAD', ?)
            """,
            (digest_type, title, summary, total_bytes, json.dumps(payload), now),
        )
        notif_id = cur.lastrowid
        conn.commit()

    _send_windows_toast(title, summary)
    return {"id": notif_id, "title": title, "summary": summary, "potential_savings_bytes": total_bytes}


def run_maintenance_cycle(
    *,
    force: bool = False,
    targets: Optional[List[str]] = None,
    digest_type: str = "weekly",
    send_digest: bool = True,
) -> dict:
    """
    Executes one background maintenance pass:
    1. Quarantine expiry sweep
    2. Incremental user-folder scan + recommendations + CPU semantic embedding batch
    3. Proactive storage digest generation
    4. Idle VRAM eviction check on AJ runtime
    """
    if not force:
        ready, reason = is_system_ready_for_background()
        if not ready:
            return {"ran": False, "skipped_reason": reason}

    q_sweep = purge_expired_quarantined(auto_purge=config.AUTO_PURGE_EXPIRED_QUARANTINE)
    if q_sweep["expired_count"] > 0 or q_sweep["expiring_soon_count"] > 0:
        with get_db() as conn:
            now = time.time()
            recent_q_alert = conn.execute(
                "SELECT id FROM notifications WHERE digest_type = 'quarantine_expiry' AND created_at > ?",
                (now - 24 * 3600,),
            ).fetchone()
            if not recent_q_alert:
                conn.execute(
                    """
                    INSERT INTO notifications (
                        digest_type, title, summary, potential_savings_bytes, payload_json, status, created_at
                    ) VALUES ('quarantine_expiry', ?, ?, ?, ?, 'UNREAD', ?)
                    """,
                    (
                        "Quarantine Retention Notice",
                        f"{q_sweep['expired_count']} expired and {q_sweep['expiring_soon_count']} expiring-soon quarantined files ready for purge review.",
                        q_sweep["expired_bytes"] + q_sweep["expiring_soon_bytes"],
                        json.dumps(q_sweep),
                        now,
                    ),
                )
                conn.commit()

    scan_targets = targets or [p for p in config.DEFAULT_SCAN_TARGETS if os.path.isdir(p)]
    scan_res = None
    recs_count = 0
    if scan_targets:
        scan_res = scan_directories(
            scan_targets,
            incremental=True,
            should_pause=(lambda: get_idle_seconds() < 5.0) if not force else None,
        )
        if not scan_res.get("paused_early"):
            recs_count = generate_recommendations()

    sem_res = index_semantic_batch(limit=120)

    digest = generate_storage_digest(digest_type=digest_type, force=force) if send_digest else None

    # Evict idle AJ GGUF inference weights to preserve 4 GB VRAM headroom
    rt = get_aj_runtime() if os.getenv("DO_USE_AJ", "1") == "1" else None
    vram_evicted = False
    if rt is not None:
        try:
            vram_evicted = bool(rt.arbiter.evict_if_idle())
        except Exception:
            pass

    return {
        "ran": True,
        "quarantine_sweep": q_sweep,
        "scan": scan_res,
        "recommendations_generated": recs_count,
        "semantic_indexed": sem_res,
        "digest": digest,
        "vram_evicted": vram_evicted,
    }


class BackgroundAutomationService:
    """Lightweight daemon thread supervising idle scans, digests, and VRAM hygiene."""

    def __init__(self, poll_seconds: int = 30) -> None:
        self.poll_seconds = poll_seconds
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.last_run_at: Optional[float] = None
        self.last_result: Optional[dict] = None
        self.cadence_mode: str = "weekly"  # "weekly" | "daily"

    def start(self) -> None:
        if os.getenv("DO_DISABLE_BACKGROUND", "0") == "1":
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="do-idle-automation")
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2)

    def _loop(self) -> None:
        # Delay initial check so server startup completes instantaneously
        self._stop_event.wait(10)
        while not self._stop_event.is_set():
            try:
                now = time.time()
                min_gap = 24 * 3600 if self.cadence_mode == "daily" else 6 * 3600
                if self.last_run_at is None or (now - self.last_run_at) >= min_gap:
                    res = run_maintenance_cycle(force=False, digest_type=self.cadence_mode)
                    if res.get("ran"):
                        self.last_run_at = now
                        self.last_result = res
            except Exception as exc:
                logger.debug(f"[BackgroundService] cycle error: {exc}")
            self._stop_event.wait(self.poll_seconds)

    def status(self) -> dict:
        ready, reason = is_system_ready_for_background()
        return {
            "enabled": os.getenv("DO_DISABLE_BACKGROUND", "0") != "1",
            "cadence_mode": self.cadence_mode,
            "idle_seconds": round(get_idle_seconds(), 1),
            "idle_threshold_seconds": config.IDLE_AUTOMATION_THRESHOLD_SECONDS,
            "system_ready": ready,
            "readiness_reason": reason,
            "last_run_at": self.last_run_at,
            "last_result": self.last_result,
        }


automation_service = BackgroundAutomationService()
