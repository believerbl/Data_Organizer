import json
import re
import time
from typing import List, Optional
from app.database.db import get_db
from app.engine.semantic_index import hybrid_search_files
from app.engine.aj_bridge import run_aj_chat, record_aj_feedback


def format_bytes(num_bytes: int) -> str:
    """Helper to format bytes into readable units."""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    elif num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    elif num_bytes < 1024 * 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.1f} MB"
    else:
        return f"{num_bytes / (1024 * 1024 * 1024):.2f} GB"


def _evidence_synthesizer(user_message: str) -> dict:
    """
    Deterministic SQL + FTS5 + Semantic RAG + Relationships evidence engine.
    Powers Data Organizer cleanly when AJ's GGUF model is unloaded, training,
    or unavailable in headless test environments.
    """
    msg = user_message.lower().strip()

    with get_db() as conn:
        total_files = conn.execute(
            "SELECT COUNT(*) FROM files WHERE is_quarantined = 0 AND is_deleted = 0"
        ).fetchone()[0]
        total_bytes = conn.execute(
            "SELECT COALESCE(SUM(size), 0) FROM files WHERE is_quarantined = 0 AND is_deleted = 0"
        ).fetchone()[0]

        def _group_stats(keys: tuple[str, ...]) -> tuple[int, int]:
            placeholders = ",".join("?" for _ in keys)
            row = conn.execute(
                f"SELECT COUNT(*), COALESCE(SUM(potential_saving_bytes), 0) FROM recommendations WHERE group_key IN ({placeholders}) AND status = 'PENDING'",
                keys,
            ).fetchone()
            return int(row[0] or 0), int(row[1] or 0)

        dupe_count, dupe_savings = _group_stats(("exact_duplicates",))
        near_count, near_savings = _group_stats(("near_duplicates",))
        arch_count, arch_savings = _group_stats(("archive_duplicates",))
        ver_count, ver_savings = _group_stats(("version_chains",))
        inst_count, inst_savings = _group_stats(("obsolete_installers",))
        build_count, build_savings = _group_stats(("build_artifacts",))
        other_count, other_savings = _group_stats(("aged_screenshots", "temporary_exports"))
        large_count, large_savings = _group_stats(("large_inactive",))

        high_conf_savings = dupe_savings + inst_savings
        medium_conf_savings = near_savings + arch_savings + ver_savings + build_savings + other_savings
        total_potential_savings = high_conf_savings + medium_conf_savings + large_savings

        # 1. Backup / Laptop loss safety check
        if any(kw in msg for kw in ("backup", "backed up", "lose", "dies", "only copy")):
            backed = conn.execute(
                """
                SELECT COUNT(*), COALESCE(SUM(f.size), 0)
                FROM classifications c JOIN files f ON c.file_id = f.id
                WHERE c.is_backed_up = 1 AND f.is_quarantined = 0 AND f.is_deleted = 0
                """
            ).fetchone()
            unbacked_important = conn.execute(
                """
                SELECT f.filename, f.path, f.size, c.category
                FROM files f JOIN classifications c ON f.id = c.file_id
                WHERE c.is_backed_up = 0
                  AND c.category IN ('sensitive_document', 'source_code', 'project_asset', 'document')
                  AND f.is_quarantined = 0 AND f.is_deleted = 0
                ORDER BY c.importance_score DESC, f.size DESC
                LIMIT 6
                """
            ).fetchall()
            lines = [
                f"I verified **{int(backed[0] or 0)} files ({format_bytes(int(backed[1] or 0))})** that have an identical SHA-256 copy on another drive.",
                "",
                "**High-value files existing in only one location (no verified secondary-drive copy):**",
            ]
            for u in unbacked_important:
                lines.append(f"- `{u['filename']}` ({format_bytes(u['size'])}, {u['category']}) — `{u['path']}`")
            if not unbacked_important:
                lines.append("- None detected among your indexed documents/projects.")
            return {"response": "\n".join(lines), "type": "backup", "potential_savings": 0}

        # 2. "Why are you recommending ...?"
        if "why" in msg and any(w in msg for w in ("recommend", "delete", "quarantine", "this", "file")):
            top_recs = conn.execute(
                """
                SELECT f.filename, f.size, r.recommendation_type, r.confidence, r.reason, r.has_verified_backup
                FROM recommendations r JOIN files f ON r.file_id = f.id
                WHERE r.status = 'PENDING'
                ORDER BY r.potential_saving_bytes DESC LIMIT 4
                """
            ).fetchall()
            if top_recs:
                lines = ["Here is the concrete evidence behind your top pending recommendations:"]
                for r in top_recs:
                    b_str = "verified duplicate/backup exists" if r["has_verified_backup"] else "unique copy — review carefully"
                    lines.append(
                        f"- **{r['filename']}** ({format_bytes(r['size'])}, `{r['recommendation_type']}` at {int(r['confidence']*100)}% confidence, {b_str}): {r['reason']}"
                    )
                return {"response": "\n".join(lines), "type": "explanation", "potential_savings": total_potential_savings}

        # 3. Project queries
        if "project" in msg or "python" in msg or "code" in msg:
            projects = conn.execute(
                """
                SELECT c.project_root, COUNT(*) as cnt, COALESCE(SUM(f.size), 0) as total_bytes,
                       COALESCE(SUM(CASE WHEN c.category = 'build_artifact' THEN f.size ELSE 0 END), 0) as build_bytes
                FROM files f JOIN classifications c ON f.id = c.file_id
                WHERE c.project_root IS NOT NULL AND c.project_root != ''
                  AND f.is_quarantined = 0 AND f.is_deleted = 0
                GROUP BY c.project_root
                ORDER BY total_bytes DESC LIMIT 6
                """
            ).fetchall()
            hits = hybrid_search_files(user_message, limit=6)
            lines = []
            if projects:
                lines.append(f"Detected **{len(projects)} active software project roots** (all source code is protected from automatic deletion):")
                for p in projects:
                    lines.append(
                        f"- `{p['project_root']}` — {p['cnt']} files ({format_bytes(p['total_bytes'])}; reclaimable build outputs: {format_bytes(p['build_bytes'])})"
                    )
            if hits:
                lines.append("\n**Matching project & code files:**")
                for h in hits[:5]:
                    lines.append(f"- `{h['filename']}` ({format_bytes(h['size'])}, {h.get('category')}) — `{h['path']}`")
            if lines:
                return {"response": "\n".join(lines), "type": "projects", "potential_savings": build_savings}

        # 4. Files larger than X GB / MB
        size_match = re.search(r"larger\s+than\s+(\d+(?:\.\d+)?)\s*(gb|mb)", msg)
        if size_match or "largest" in msg or "big" in msg:
            threshold_bytes = 100 * 1024 * 1024
            if size_match:
                val = float(size_match.group(1))
                unit = size_match.group(2)
                threshold_bytes = int(val * (1024**3 if unit == "gb" else 1024**2))
            big_rows = conn.execute(
                """
                SELECT f.filename, f.path, f.size, c.category, c.deletion_risk
                FROM files f LEFT JOIN classifications c ON f.id = c.file_id
                WHERE f.size >= ? AND f.is_quarantined = 0 AND f.is_deleted = 0
                ORDER BY f.size DESC LIMIT 8
                """,
                (threshold_bytes,),
            ).fetchall()
            lines = [f"Found **{len(big_rows)} top files >= {format_bytes(threshold_bytes)}**:"]
            for b in big_rows:
                lines.append(f"- `{b['filename']}` ({format_bytes(b['size'])}, {b['category'] or 'general'}, risk={b['deletion_risk'] or 'medium'}) — `{b['path']}`")
            return {"response": "\n".join(lines), "type": "large_files", "potential_savings": large_savings}

        # 5. Duplicates (exact + near-duplicate + archive + version chains)
        if "duplicate" in msg or "similar" in msg or "version" in msg:
            top_dupes = conn.execute(
                """
                SELECT f.filename, f.size, r.group_key, r.reason
                FROM recommendations r JOIN files f ON r.file_id = f.id
                WHERE r.group_key IN ('exact_duplicates', 'near_duplicates', 'archive_duplicates', 'version_chains')
                  AND r.status = 'PENDING'
                ORDER BY r.potential_saving_bytes DESC LIMIT 5
                """
            ).fetchall()
            response = (
                f"I found **{dupe_count} exact SHA-256 duplicates** ({format_bytes(dupe_savings)}), "
                f"**{near_count} near-duplicate photos** ({format_bytes(near_savings)}), "
                f"**{arch_count} archive duplicates** ({format_bytes(arch_savings)}), and "
                f"**{ver_count} superseded file versions** ({format_bytes(ver_savings)}).\n\n"
            )
            if top_dupes:
                response += "**Top candidates:**\n"
                for d in top_dupes:
                    response += f"- `{d['filename']}` ({format_bytes(d['size'])}, {d['group_key']})\n"
            return {"response": response, "type": "duplicates", "potential_savings": dupe_savings + near_savings + arch_savings + ver_savings}

        # 6. Installers
        if "installer" in msg or "setup" in msg:
            response = (
                f"I found **{inst_count} old installers** accounting for **{format_bytes(inst_savings)}**.\n\n"
                "These executables (`.exe`, `.msi`, `.iso`, `.apk`) have remained unused past the retention threshold and can safely move to Quarantine."
            )
            return {"response": response, "type": "installers", "potential_savings": inst_savings}

        # 7. Screenshots
        if "screenshot" in msg:
            return {
                "response": (
                    f"I identified **{other_count} aged screenshots & temporary exports** "
                    f"totaling **{format_bytes(other_savings)}**. Review them before moving to the 30-day Quarantine Vault."
                ),
                "type": "screenshots",
                "potential_savings": other_savings,
            }

        # 8. "Can I free X GB?" / cleanup space
        free_match = re.search(r"free\s+(\d+)\s*(gb|mb)?", msg)
        is_free_query = any(k in msg for k in ("free", "clean", "space", "recover", "junk"))
        if is_free_query:
            target_str = ""
            if free_match:
                target_str = f" towards your goal of {free_match.group(1)} {(free_match.group(2) or 'gb').upper()}"

            response = (
                f"Yes! Across {total_files:,} indexed files ({format_bytes(total_bytes)}), "
                f"I identified **{format_bytes(total_potential_savings)}** of reviewable space{target_str}.\n\n"
                f"**High-Confidence Candidates (Instant Safe Wins — {format_bytes(high_conf_savings)}):**\n"
                f"- **{format_bytes(dupe_savings)}** — {dupe_count} exact SHA-256 duplicates\n"
                f"- **{format_bytes(inst_savings)}** — {inst_count} obsolete downloaded installers\n\n"
                f"**Medium-Confidence (User Review — {format_bytes(medium_conf_savings + large_savings)}):**\n"
                f"- **{format_bytes(near_savings + arch_savings + ver_savings)}** — near-duplicate media, archive mirrors & version chains\n"
                f"- **{format_bytes(build_savings + other_savings)}** — project build outputs, aged screenshots & draft exports\n"
                f"- **{format_bytes(large_savings)}** — large inactive files (>6 months)\n\n"
                "I will **not** touch `source_code`, `project_asset`, or `sensitive_document` files automatically."
            )
            return {"response": response, "type": "free_space", "potential_savings": total_potential_savings}

        # 9. Topic / Natural-Language Hybrid Search across FTS5 + ChromaDB
        if any(w in msg for w in ("find", "search", "show", "where", "related", "tax", "document", "photo", "video")):
            hits = hybrid_search_files(user_message, limit=8)
            if hits:
                lines = [f"Found **{len(hits)} matching files** via hybrid FTS5 + semantic index:"]
                for h in hits:
                    b_badge = " [Backed Up]" if h.get("is_backed_up") else ""
                    lines.append(
                        f"- `{h['filename']}` ({format_bytes(h['size'])}, {h.get('category') or 'general'}{b_badge}) — `{h['path']}`"
                    )
                return {"response": "\n".join(lines), "type": "semantic_search", "potential_savings": total_potential_savings}

        # 10. General overview fallback
        categories = conn.execute(
            """
            SELECT category, COUNT(*) as cnt, SUM(f.size) as total_size
            FROM classifications c
            JOIN files f ON c.file_id = f.id
            WHERE f.is_quarantined = 0 AND f.is_deleted = 0
            GROUP BY category
            ORDER BY total_size DESC
            """
        ).fetchall()
        cat_summary = "\n".join(
            f"- **{row['category'].replace('_', ' ').title()}**: {row['cnt']:,} files ({format_bytes(row['total_size'] or 0)})"
            for row in categories[:5]
        )
        response = (
            f"Storage overview ({format_bytes(total_bytes)} across {total_files:,} indexed files):\n\n"
            f"{cat_summary}\n\n"
            f"I have **{format_bytes(total_potential_savings)}** ready in the Review Hub. "
            "Try asking *'Can I free 10 GB?'*, *'Show my Python projects'*, *'Which files are backed up?'*, or *'Find files larger than 500 MB'*."
        )
        return {"response": response, "type": "general", "potential_savings": total_potential_savings}


def query_advisor(
    user_message: str,
    *,
    session_id: Optional[str] = None,
    images: Optional[List[str]] = None,
    use_aj: bool = True,
) -> dict:
    """
    Conversational Storage Advisor powered by Augmented Jackdaw (AJ) in
    SANDBOXED_HOST_TOOLS mode, with seamless fallback to the deterministic SQL/FTS5/RAG
    evidence engine whenever AJ is training or unavailable.
    """
    now = time.time()
    aj_result = None
    if use_aj:
        aj_result = run_aj_chat(user_message, session_id=session_id, images=images)

    if aj_result is not None:
        result = {
            "response": aj_result["response"],
            "type": "aj_agent",
            "engine_mode": aj_result["engine_mode"],
            "turn_id": aj_result.get("turn_id"),
            "session_id": aj_result.get("session_id"),
            "tool_trace": aj_result.get("tool_trace", []),
            "proposals": aj_result.get("proposals", []),
        }
    else:
        fallback = _evidence_synthesizer(user_message)
        result = {
            "response": fallback["response"],
            "type": fallback["type"],
            "potential_savings": fallback.get("potential_savings", 0),
            "engine_mode": "evidence_engine",
            "turn_id": None,
            "session_id": session_id or "local",
            "tool_trace": [],
            "proposals": [],
        }

    # Audit log every AI response
    try:
        with get_db() as conn:
            conn.execute(
                """
                INSERT INTO ai_audit_log (
                    turn_id, session_id, user_query, response, tool_trace_json,
                    proposals_json, engine_mode, outcome, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    result.get("turn_id"),
                    result.get("session_id"),
                    user_message,
                    result["response"],
                    json.dumps(result.get("tool_trace", []), ensure_ascii=False),
                    json.dumps(result.get("proposals", []), ensure_ascii=False),
                    result["engine_mode"],
                    now,
                ),
            )
            conn.commit()
    except Exception:
        pass

    return result


def submit_advisor_feedback(
    *,
    turn_id: Optional[str],
    outcome: str,
    corrected_response: Optional[str] = None,
    audit_id: Optional[int] = None,
) -> dict:
    """Forwards user rating/corrections on Advisor answers to both SQLite audit & AJ QLoRA logger."""
    norm = outcome.lower()
    if norm not in ("accepted", "rejected", "corrected"):
        raise ValueError("outcome must be 'accepted', 'rejected', or 'corrected'")

    with get_db() as conn:
        if turn_id:
            conn.execute("UPDATE ai_audit_log SET outcome = ? WHERE turn_id = ?", (norm, turn_id))
        elif audit_id:
            conn.execute("UPDATE ai_audit_log SET outcome = ? WHERE id = ?", (norm, audit_id))
        conn.commit()

    aj_updated = False
    if turn_id:
        aj_updated = record_aj_feedback(turn_id, norm, corrected_response=corrected_response)

    return {"success": True, "outcome": norm, "aj_updated": aj_updated}

