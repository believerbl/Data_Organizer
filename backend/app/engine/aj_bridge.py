import json
import logging
import os
import sys
import threading
from pathlib import Path
from typing import List, Optional
import app.config as config
from app.database.db import get_db, get_db_path
from app.engine.semantic_index import hybrid_search_files
from app.engine.health_score import compute_health_metrics

logger = logging.getLogger(__name__)

_RUNTIME_LOCK = threading.RLock()
_AJ_RUNTIME = None
_AJ_RUNTIME_DB_PATH: Optional[str] = None
_PROPOSAL_QUEUE: list[dict] = []


def _ensure_aj_on_path() -> bool:
    if not config.USE_AJ_AI:
        return False
    aj_dir = Path(config.AJ_DIR)
    if not aj_dir.exists():
        return False
    aj_str = str(aj_dir)
    if aj_str not in sys.path:
        sys.path.insert(0, aj_str)
    return True


def _build_enriched_storage_tools() -> list:
    from tools.guardrails import CapabilityMode  # type: ignore
    from tools.registry import ToolSpec  # type: ignore

    sandbox_modes = frozenset({CapabilityMode.SANDBOXED_HOST_TOOLS, CapabilityMode.READ_ONLY})

    def search_files_semantic(query: str) -> str:
        hits = hybrid_search_files(query, limit=12)
        if not hits:
            return json.dumps({"matches": [], "note": "No matching indexed files found."})
        return json.dumps({"matches": hits}, ensure_ascii=False)

    def get_project_summary(project_query: str = "") -> str:
        q = project_query.strip().lower()
        with get_db() as conn:
            rows = conn.execute(
                """
                SELECT c.project_root,
                       COUNT(*) as file_count,
                       SUM(f.size) as total_bytes,
                       SUM(CASE WHEN c.category = 'build_artifact' THEN f.size ELSE 0 END) as build_bytes,
                       SUM(CASE WHEN c.category IN ('source_code', 'project_asset') THEN f.size ELSE 0 END) as active_bytes
                FROM files f
                JOIN classifications c ON f.id = c.file_id
                WHERE c.project_root IS NOT NULL AND c.project_root != ''
                  AND f.is_quarantined = 0 AND f.is_deleted = 0
                GROUP BY c.project_root
                ORDER BY total_bytes DESC
                LIMIT 25
                """
            ).fetchall()
        items = [dict(r) for r in rows if not q or q in r["project_root"].lower()]
        return json.dumps({"projects": items[:15]}, ensure_ascii=False)

    def explain_file_recommendation(file_query: str) -> str:
        q = file_query.strip()
        with get_db() as conn:
            if q.isdigit():
                where_sql, param = "f.id = ?", int(q)
            else:
                where_sql, param = "LOWER(f.filename) LIKE ? OR LOWER(f.path) LIKE ?", None

            if param is not None:
                row = conn.execute(
                    f"""
                    SELECT f.id, f.filename, f.path, f.size, f.modified_at, f.hash,
                           c.category, c.importance_score, c.deletion_risk, c.project_root,
                           c.is_backed_up, c.backup_locations, c.reasons,
                           r.recommendation_type, r.confidence, r.reason as rec_reason, r.confirmation_tier
                    FROM files f
                    LEFT JOIN classifications c ON f.id = c.file_id
                    LEFT JOIN recommendations r ON f.id = r.file_id AND r.status = 'PENDING'
                    WHERE {where_sql}
                    LIMIT 1
                    """,
                    (param,),
                ).fetchone()
            else:
                like = f"%{q.lower()}%"
                row = conn.execute(
                    """
                    SELECT f.id, f.filename, f.path, f.size, f.modified_at, f.hash,
                           c.category, c.importance_score, c.deletion_risk, c.project_root,
                           c.is_backed_up, c.backup_locations, c.reasons,
                           r.recommendation_type, r.confidence, r.reason as rec_reason, r.confirmation_tier
                    FROM files f
                    LEFT JOIN classifications c ON f.id = c.file_id
                    LEFT JOIN recommendations r ON f.id = r.file_id AND r.status = 'PENDING'
                    WHERE LOWER(f.filename) LIKE ? OR LOWER(f.path) LIKE ?
                    ORDER BY f.size DESC
                    LIMIT 1
                    """,
                    (like, like),
                ).fetchone()

            if not row:
                return json.dumps({"found": False, "query": q})
            rels = conn.execute(
                "SELECT relationship_type, group_id, confidence, details FROM relationships WHERE source_file_id = ? OR target_file_id = ? LIMIT 10",
                (row["id"], row["id"]),
            ).fetchall()

        data = dict(row)
        data["relationships"] = [dict(rel) for rel in rels]
        return json.dumps({"found": True, "evidence": data}, ensure_ascii=False)

    def get_storage_overview(_ignored: str = "") -> str:
        metrics = compute_health_metrics()
        with get_db() as conn:
            groups = conn.execute(
                """
                SELECT group_key, COUNT(*) as cnt, COALESCE(SUM(potential_saving_bytes), 0) as bytes
                FROM recommendations
                WHERE status = 'PENDING'
                GROUP BY group_key
                ORDER BY bytes DESC
                """
            ).fetchall()
        return json.dumps(
            {
                "overall_health_score": metrics["overall_health_score"],
                "sub_scores": metrics["sub_scores"],
                "indexed": metrics["indexed"],
                "pending_groups": [dict(g) for g in groups],
            },
            ensure_ascii=False,
        )

    return [
        ToolSpec(
            name="search_files_semantic",
            description="Hybrid FTS5 + semantic vector search over indexed files, documents, and projects",
            input_example="python project or tax receipt",
            handler=search_files_semantic,
            allowed_modes=sandbox_modes,
        ),
        ToolSpec(
            name="get_project_summary",
            description="Summarize detected software projects, active code size, and build artifact savings",
            input_example="opal",
            handler=get_project_summary,
            allowed_modes=sandbox_modes,
        ),
        ToolSpec(
            name="explain_file_recommendation",
            description="Fetch exact evidence, backup state, risk, and relationships for a file or recommendation",
            input_example="setup.exe",
            handler=explain_file_recommendation,
            allowed_modes=sandbox_modes,
        ),
        ToolSpec(
            name="get_storage_overview",
            description="Get live Storage Health Score, indexed totals, and pending cleanup breakdown by category",
            input_example="summary",
            handler=get_storage_overview,
            allowed_modes=sandbox_modes,
        ),
    ]


def get_aj_runtime():
    """Lazily builds and caches AJRuntime configured strictly in SANDBOXED_HOST_TOOLS mode."""
    global _AJ_RUNTIME, _AJ_RUNTIME_DB_PATH
    with _RUNTIME_LOCK:
        current_db = str(get_db_path())
        if _AJ_RUNTIME is not None and _AJ_RUNTIME_DB_PATH == current_db:
            return _AJ_RUNTIME
        if not _ensure_aj_on_path():
            return None
        try:
            import config as aj_config  # type: ignore
            from core.profiles import AgentProfile, BUILTIN_PROFILES  # type: ignore
            from integrations.data_organizer import create_data_organizer_runtime  # type: ignore

            # Require local GGUF base weights + llama_cpp to run full AJ LLM inference
            if not aj_config.MODEL_PATH.exists():
                logger.info(f"[AJBridge] GGUF model missing at {aj_config.MODEL_PATH}; using evidence fallback.")
                return None

            base_prof = BUILTIN_PROFILES["storage_organizer"]
            enriched_profile = AgentProfile(
                name=base_prof.name,
                system_preamble=base_prof.system_preamble,
                capability_mode=base_prof.capability_mode,
                memory_namespace=base_prof.memory_namespace,
                dataset_domain=base_prof.dataset_domain,
                adapter_domain=base_prof.adapter_domain,
                allow_web_search=False,
                vision_on_demand=True,
                decoding_preset="chat",
                extra_rules=(
                    f"{base_prof.extra_rules} "
                    "SQLite schema tables: files(id,path,filename,extension,size,modified_at,hash,is_quarantined,is_deleted), "
                    "classifications(file_id,category,importance_score,deletion_risk,confidence,project_root,is_backed_up,backup_locations), "
                    "recommendations(id,file_id,recommendation_type,group_key,title,reason,confidence,potential_saving_bytes,status,confirmation_tier), "
                    "relationships(source_file_id,target_file_id,relationship_type,group_id,details), "
                    "quarantine(id,file_id,original_path,file_size,purge_at,status). "
                    "Always prefer get_storage_overview, search_files_semantic, get_project_summary, or explain_file_recommendation before raw SQL."
                ),
            )
            rt = create_data_organizer_runtime(
                db_path=get_db_path(),
                quarantine_queue=_PROPOSAL_QUEUE,
            )
            extra = _build_enriched_storage_tools()
            # Keep existing Data Organizer tools (`query_storage_db`, `inspect_archive`, `propose_storage_action`)
            rt.register_profile(enriched_profile)
            for spec in extra:
                rt.register_tool(spec, profile_name="storage_organizer")
            _AJ_RUNTIME = rt
            _AJ_RUNTIME_DB_PATH = current_db
            return _AJ_RUNTIME
        except Exception as exc:
            logger.warning(f"[AJBridge] Failed to initialize AJRuntime: {exc}")
            return None


def is_aj_training_active() -> bool:
    """Checks AJ's cross-process VRAM lease so Data Organizer never fights QLoRA training."""
    if not _ensure_aj_on_path():
        return False
    try:
        from core.vram_arbiter import get_vram_arbiter  # type: ignore

        lease = get_vram_arbiter().read_external_lease()
        return lease.get("state") == "training" and lease.get("holder_pid") != os.getpid()
    except Exception:
        return False


def run_aj_chat(
    user_input: str,
    *,
    session_id: Optional[str] = None,
    images: Optional[List[str]] = None,
) -> Optional[dict]:
    """
    Executes a turn through AJ's `storage_organizer` runtime if model & VRAM are ready.
    Returns None when unavailable so `advisor.py` can transparently serve its deterministic
    evidence synthesizer.
    """
    if is_aj_training_active():
        logger.info("[AJBridge] AJ is currently QLoRA sleep-training; yielding VRAM and using evidence engine.")
        return None

    rt = get_aj_runtime()
    if rt is None:
        return None

    if getattr(rt.engine, "model", None) is None:
        # Check if llama_cpp actually imports cleanly before running a turn
        try:
            import core.llm_engine as aj_llm  # type: ignore

            if aj_llm.Llama is None:
                return None
        except Exception:
            return None

    before_len = len(_PROPOSAL_QUEUE)
    try:
        res = rt.run_turn(
            user_input,
            session_id=session_id or "data-organizer-ui",
            profile_name="storage_organizer",
            images=images or [],
            capture_screen=False,
        )
        new_proposals = _PROPOSAL_QUEUE[before_len:]
        # Resolve file_ids for queued proposals so the frontend can 1-click Quarantine
        enriched_proposals = []
        if new_proposals:
            with get_db() as conn:
                for p in new_proposals:
                    item = dict(p)
                    if item.get("path"):
                        frow = conn.execute(
                            "SELECT id, filename, size FROM files WHERE path = ? AND is_quarantined = 0 AND is_deleted = 0",
                            (item["path"],),
                        ).fetchone()
                        if frow:
                            item["file_id"] = frow["id"]
                            item["filename"] = frow["filename"]
                            item["size"] = frow["size"]
                    enriched_proposals.append(item)

        if res.status == "error" or not (res.response or "").strip():
            return None

        return {
            "response": res.response,
            "turn_id": res.turn_id,
            "session_id": res.session_id,
            "tool_trace": res.tool_trace,
            "proposals": enriched_proposals,
            "engine_mode": "aj_local_gguf",
        }
    except Exception as exc:
        logger.warning(f"[AJBridge] AJ turn fell back to evidence engine: {exc}")
        return None


def record_aj_feedback(turn_id: str, outcome: str, corrected_response: Optional[str] = None) -> bool:
    rt = get_aj_runtime()
    if rt is None:
        return False
    try:
        return bool(
            rt.record_feedback(
                turn_id=turn_id,
                outcome=outcome,
                profile_name="storage_organizer",
                corrected_response=corrected_response,
            )
        )
    except Exception as exc:
        logger.debug(f"[AJBridge] record_feedback skipped: {exc}")
        return False


def save_storage_memory(fact: str) -> bool:
    if not _ensure_aj_on_path():
        return False
    try:
        from memory.rag_memory import RAGMemory  # type: ignore

        mem = RAGMemory(collection_name="storage_memory")
        res = mem.add_memory(fact)
        return not res.startswith("Error")
    except Exception:
        return False


def get_aj_status() -> dict:
    available = _ensure_aj_on_path()
    status = {
        "aj_available": available,
        "aj_dir": str(config.AJ_DIR),
        "profile": "storage_organizer",
        "capability_mode": "sandboxed_host_tools",
        "os_control_enabled": False,
        "model_loaded": False,
        "loaded_adapter": None,
        "vram_state": "idle",
        "vram_holder_pid": None,
        "training_active": False,
        "storage_memory_count": 0,
    }
    if not available:
        return status

    try:
        import config as aj_config  # type: ignore
        from core.vram_arbiter import get_vram_arbiter  # type: ignore
        from memory.rag_memory import RAGMemory  # type: ignore

        arbiter = get_vram_arbiter()
        ext = arbiter.read_external_lease()
        status["model_exists"] = aj_config.MODEL_PATH.exists()
        status["vram_state"] = ext.get("state", "idle")
        status["vram_holder_pid"] = ext.get("holder_pid")
        status["training_active"] = ext.get("state") == "training" and ext.get("holder_pid") != os.getpid()

        if _AJ_RUNTIME is not None:
            status["model_loaded"] = getattr(_AJ_RUNTIME.engine, "model", None) is not None
            status["loaded_adapter"] = getattr(_AJ_RUNTIME.engine, "loaded_adapter_path", None)
            status["has_vision"] = getattr(_AJ_RUNTIME.engine, "has_vision", False)

        mem = RAGMemory(collection_name="storage_memory")
        status["storage_memory_count"] = mem.memory_count()
    except Exception as exc:
        status["error"] = str(exc)

    return status


def evict_aj_vram() -> dict:
    if _AJ_RUNTIME is not None:
        _AJ_RUNTIME.arbiter.evict_inference(reason="api_evict")
        return {"evicted": True, "state": _AJ_RUNTIME.arbiter.status().state}
    return {"evicted": False, "state": "idle"}
