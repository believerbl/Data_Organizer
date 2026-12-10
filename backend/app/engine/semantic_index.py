import logging
import re
import sys
import time
from typing import List, Optional
import app.config as config
from app.database.db import get_db

logger = logging.getLogger(__name__)

_CHROMA_FILES_STORE = None
_CHROMA_INIT_ATTEMPTED = False


def _get_storage_files_store():
    """
    Lazily acquires AJ's shared CPU-only `all-MiniLM-L6-v2` ChromaDB namespace
    (`storage_files`), consuming 0 MB of GPU VRAM.
    """
    global _CHROMA_FILES_STORE, _CHROMA_INIT_ATTEMPTED
    if _CHROMA_INIT_ATTEMPTED:
        return _CHROMA_FILES_STORE
    _CHROMA_INIT_ATTEMPTED = True

    if not config.USE_AJ_AI or not config.AJ_DIR.exists():
        return None
    try:
        aj_str = str(config.AJ_DIR)
        if aj_str not in sys.path:
            sys.path.insert(0, aj_str)
        from memory.rag_memory import RAGMemory  # type: ignore

        _CHROMA_FILES_STORE = RAGMemory(collection_name="storage_files")
        return _CHROMA_FILES_STORE
    except Exception as exc:
        logger.debug(f"[SemanticIndex] AJ ChromaDB store unavailable: {exc}")
        return None


def _sanitize_fts_query(raw_query: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9_]{2,}", raw_query)
    if not tokens:
        return ""
    # Prefix-OR query over top meaningful tokens for resilient FTS5 matching
    stop = {"show", "find", "what", "which", "files", "related", "about", "with", "that", "from", "have", "please", "everything"}
    filtered = [t for t in tokens if t.lower() not in stop] or tokens
    return " OR ".join(f'"{t}"*' for t in filtered[:6])


def index_semantic_batch(limit: int = 150) -> dict:
    """
    Incrementally embeds un-embedded text-bearing, project, or document files
    into AJ's CPU ChromaDB `storage_files` collection (`0 MB GPU VRAM`).
    """
    store = _get_storage_files_store()
    if store is None or store.collection is None:
        return {"indexed": 0, "available": False}

    now = time.time()
    indexed = 0
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT f.id, f.filename, f.path, f.size,
                   c.category, c.tags, c.project_root,
                   cm.extracted_text
            FROM files f
            JOIN classifications c ON f.id = c.file_id
            LEFT JOIN content_meta cm ON f.id = cm.file_id
            WHERE f.is_quarantined = 0 AND f.is_deleted = 0
              AND (cm.embedded_at IS NULL OR cm.file_id IS NULL)
              AND (
                  (cm.extracted_text IS NOT NULL AND LENGTH(cm.extracted_text) > 0)
                  OR c.category IN ('sensitive_document', 'document', 'source_code', 'project_asset', 'archive')
              )
            ORDER BY c.importance_score DESC, f.modified_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

        if not rows:
            return {"indexed": 0, "available": True}

        docs: List[str] = []
        ids: List[str] = []
        metas: List[dict] = []
        file_ids: List[int] = []

        for r in rows:
            snippet = (r["extracted_text"] or "")[:600]
            proj = r["project_root"] or ""
            doc_text = (
                f"File: {r['filename']} | Category: {r['category']} | "
                f"Project: {proj} | Path: {r['path']} | Tags: {r['tags'] or ''} | {snippet}"
            ).strip()
            docs.append(doc_text)
            ids.append(f"file:{r['id']}")
            metas.append({
                "file_id": int(r["id"]),
                "path": r["path"],
                "category": r["category"],
                "project_root": proj,
            })
            file_ids.append(int(r["id"]))

        try:
            store.collection.upsert(documents=docs, metadatas=metas, ids=ids)
            for fid in file_ids:
                conn.execute(
                    """
                    INSERT INTO content_meta (file_id, embedded_at)
                    VALUES (?, ?)
                    ON CONFLICT(file_id) DO UPDATE SET embedded_at = excluded.embedded_at
                    """,
                    (fid, now),
                )
            conn.commit()
            indexed = len(file_ids)
        except Exception as exc:
            logger.warning(f"[SemanticIndex] batch upsert failed: {exc}")

    return {"indexed": indexed, "available": True}


def hybrid_search_files(query: str, limit: int = 12) -> List[dict]:
    """
    Combines SQLite FTS5 lexical matching, ChromaDB semantic similarity (when active),
    and SQL LIKE fallback for rows scanned before FTS5 backfill.
    """
    ordered_ids: List[int] = []
    seen_ids: set[int] = set()

    def _add_id(fid: int) -> None:
        if fid not in seen_ids:
            seen_ids.add(fid)
            ordered_ids.append(fid)

    # 1. SQLite FTS5 query
    fts_expr = _sanitize_fts_query(query)
    with get_db() as conn:
        if fts_expr:
            try:
                fts_rows = conn.execute(
                    "SELECT file_id FROM files_fts WHERE files_fts MATCH ? LIMIT ?",
                    (fts_expr, limit * 2),
                ).fetchall()
                for r in fts_rows:
                    _add_id(int(r["file_id"]))
            except Exception as exc:
                logger.debug(f"[SemanticIndex] FTS query skipped: {exc}")

        # 2. AJ CPU ChromaDB semantic query
        store = _get_storage_files_store()
        if store is not None and store.collection is not None and store.memory_count() > 0:
            try:
                res = store.collection.query(
                    query_texts=[query],
                    n_results=min(limit, store.memory_count()),
                )
                for meta in (res.get("metadatas") or [[]])[0]:
                    if meta and meta.get("file_id") is not None:
                        _add_id(int(meta["file_id"]))
            except Exception as exc:
                logger.debug(f"[SemanticIndex] Chroma query skipped: {exc}")

        # 3. Fallback SQL LIKE search if FTS5 has few hits (e.g. legacy un-backfilled rows)
        if len(ordered_ids) < limit:
            tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9_]{2,}", query)[:4]]
            for tok in tokens:
                like_pat = f"%{tok}%"
                like_rows = conn.execute(
                    """
                    SELECT f.id FROM files f
                    LEFT JOIN classifications c ON f.id = c.file_id
                    WHERE f.is_quarantined = 0 AND f.is_deleted = 0
                      AND (LOWER(f.filename) LIKE ? OR LOWER(f.path) LIKE ? OR LOWER(COALESCE(c.project_root, '')) LIKE ?)
                    ORDER BY f.size DESC
                    LIMIT ?
                    """,
                    (like_pat, like_pat, like_pat, limit),
                ).fetchall()
                for r in like_rows:
                    _add_id(int(r["id"]))
                if len(ordered_ids) >= limit:
                    break

        if not ordered_ids:
            return []

        top_ids = ordered_ids[:limit]
        placeholders = ",".join("?" for _ in top_ids)
        rows = conn.execute(
            f"""
            SELECT f.id, f.filename, f.path, f.size, f.modified_at,
                   c.category, c.deletion_risk, c.importance_score, c.project_root,
                   c.is_backed_up, c.backup_locations, cm.extracted_text
            FROM files f
            LEFT JOIN classifications c ON f.id = c.file_id
            LEFT JOIN content_meta cm ON f.id = cm.file_id
            WHERE f.id IN ({placeholders}) AND f.is_quarantined = 0 AND f.is_deleted = 0
            """,
            top_ids,
        ).fetchall()
        by_id = {int(r["id"]): dict(r) for r in rows}

    results = []
    for fid in top_ids:
        item = by_id.get(fid)
        if item:
            if item.get("extracted_text"):
                item["extracted_text"] = item["extracted_text"][:220]
            results.append(item)
    return results
