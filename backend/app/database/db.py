import sqlite3
import os
from contextlib import contextmanager
from pathlib import Path
import app.config as config


def get_db_path() -> Path:
    env_override = os.getenv("DO_DB_PATH")
    if env_override:
        return Path(env_override)
    return Path(config.DB_PATH)


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, col_def: str) -> None:
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def};")


def init_db():
    db_path = get_db_path()
    os.makedirs(db_path.parent, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA foreign_keys = ON;")

    with conn:
        # Files metadata table
        conn.execute("""
        CREATE TABLE IF NOT EXISTS files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            path TEXT UNIQUE NOT NULL,
            filename TEXT NOT NULL,
            extension TEXT NOT NULL,
            size INTEGER NOT NULL,
            created_at REAL NOT NULL,
            modified_at REAL NOT NULL,
            accessed_at REAL,
            hash TEXT,
            partial_hash TEXT,
            mime_type TEXT,
            scanned_at REAL NOT NULL,
            is_quarantined INTEGER DEFAULT 0,
            is_deleted INTEGER DEFAULT 0,
            inode TEXT,
            device_id TEXT,
            nlink INTEGER DEFAULT 1,
            is_symlink INTEGER DEFAULT 0
        );
        """)
        _ensure_column(conn, "files", "inode", "TEXT")
        _ensure_column(conn, "files", "device_id", "TEXT")
        _ensure_column(conn, "files", "nlink", "INTEGER DEFAULT 1")
        _ensure_column(conn, "files", "is_symlink", "INTEGER DEFAULT 0")

        # Fast lookup indexes
        conn.execute("CREATE INDEX IF NOT EXISTS idx_files_hash ON files(hash);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_files_partial_hash ON files(partial_hash);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_files_size ON files(size);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_files_extension ON files(extension);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_files_modified ON files(modified_at);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_files_hash_quar_del ON files(hash, is_quarantined, is_deleted, size);")

        # Content metadata (visual hashes, dimensions, extracted text, archive manifests)
        conn.execute("""
        CREATE TABLE IF NOT EXISTS content_meta (
            file_id INTEGER PRIMARY KEY,
            visual_hash TEXT,
            is_image INTEGER DEFAULT 0,
            width INTEGER,
            height INTEGER,
            is_archive INTEGER DEFAULT 0,
            archive_file_count INTEGER,
            extracted_text TEXT,
            archive_manifest TEXT,
            archive_hash TEXT,
            exif_date TEXT,
            embedded_at REAL,
            FOREIGN KEY (file_id) REFERENCES files (id) ON DELETE CASCADE
        );
        """)
        _ensure_column(conn, "content_meta", "extracted_text", "TEXT")
        _ensure_column(conn, "content_meta", "archive_manifest", "TEXT")
        _ensure_column(conn, "content_meta", "archive_hash", "TEXT")
        _ensure_column(conn, "content_meta", "exif_date", "TEXT")
        _ensure_column(conn, "content_meta", "embedded_at", "REAL")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_content_visual_hash ON content_meta(visual_hash);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_content_archive_hash ON content_meta(archive_hash);")

        # Classification & Importance
        conn.execute("""
        CREATE TABLE IF NOT EXISTS classifications (
            file_id INTEGER PRIMARY KEY,
            category TEXT NOT NULL,
            subcategory TEXT,
            importance_score INTEGER NOT NULL,
            deletion_risk TEXT NOT NULL,
            confidence REAL NOT NULL,
            tags TEXT,
            reasons TEXT,
            project_root TEXT,
            is_backed_up INTEGER DEFAULT 0,
            backup_locations TEXT,
            archival_score INTEGER DEFAULT 50,
            FOREIGN KEY (file_id) REFERENCES files (id) ON DELETE CASCADE
        );
        """)
        _ensure_column(conn, "classifications", "project_root", "TEXT")
        _ensure_column(conn, "classifications", "is_backed_up", "INTEGER DEFAULT 0")
        _ensure_column(conn, "classifications", "backup_locations", "TEXT")
        _ensure_column(conn, "classifications", "archival_score", "INTEGER DEFAULT 50")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_class_category ON classifications(category);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_class_risk ON classifications(deletion_risk);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_class_project ON classifications(project_root);")

        # Recommendations
        conn.execute("""
        CREATE TABLE IF NOT EXISTS recommendations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_id INTEGER NOT NULL,
            recommendation_type TEXT NOT NULL,
            group_key TEXT NOT NULL,
            title TEXT NOT NULL,
            reason TEXT NOT NULL,
            confidence REAL NOT NULL,
            potential_saving_bytes INTEGER NOT NULL,
            status TEXT DEFAULT 'PENDING',
            created_at REAL NOT NULL,
            confirmation_tier TEXT DEFAULT 'medium_confidence_review',
            has_verified_backup INTEGER DEFAULT 0,
            FOREIGN KEY (file_id) REFERENCES files (id) ON DELETE CASCADE
        );
        """)
        _ensure_column(conn, "recommendations", "confirmation_tier", "TEXT DEFAULT 'medium_confidence_review'")
        _ensure_column(conn, "recommendations", "has_verified_backup", "INTEGER DEFAULT 0")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_rec_status ON recommendations(status);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_rec_type ON recommendations(recommendation_type);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_rec_status_savings ON recommendations(status, potential_saving_bytes DESC, file_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_rec_group_status ON recommendations(group_key, status, potential_saving_bytes DESC);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_rec_file_id ON recommendations(file_id);")

        # Relationships Graph (projects, version chains, near-duplicate images, archive mirrors, backups)
        conn.execute("""
        CREATE TABLE IF NOT EXISTS relationships (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_file_id INTEGER NOT NULL,
            target_file_id INTEGER,
            relationship_type TEXT NOT NULL,
            group_id TEXT NOT NULL,
            confidence REAL NOT NULL,
            details TEXT,
            created_at REAL NOT NULL,
            FOREIGN KEY (source_file_id) REFERENCES files (id) ON DELETE CASCADE,
            FOREIGN KEY (target_file_id) REFERENCES files (id) ON DELETE CASCADE
        );
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_rel_type_group ON relationships(relationship_type, group_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_rel_source ON relationships(source_file_id);")

        # Quarantine Vault (with restore ability)
        conn.execute("""
        CREATE TABLE IF NOT EXISTS quarantine (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_id INTEGER,
            original_path TEXT NOT NULL,
            quarantine_path TEXT NOT NULL,
            file_size INTEGER NOT NULL,
            quarantined_at REAL NOT NULL,
            retention_days INTEGER DEFAULT 30,
            purge_at REAL NOT NULL,
            file_hash TEXT,
            status TEXT DEFAULT 'QUARANTINED',
            restored_at REAL,
            FOREIGN KEY (file_id) REFERENCES files (id) ON DELETE SET NULL
        );
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_quarantine_status ON quarantine(status);")

        # User Decisions log
        conn.execute("""
        CREATE TABLE IF NOT EXISTS user_decisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recommendation_id INTEGER,
            file_path TEXT NOT NULL,
            decision TEXT NOT NULL,
            timestamp REAL NOT NULL,
            notes TEXT
        );
        """)

        # Adaptive personalization calibration
        conn.execute("""
        CREATE TABLE IF NOT EXISTS adaptive_preferences (
            pref_key TEXT PRIMARY KEY,
            accept_count INTEGER DEFAULT 0,
            dismiss_count INTEGER DEFAULT 0,
            restore_count INTEGER DEFAULT 0,
            confidence_adjustment REAL DEFAULT 0.0,
            retention_days_override INTEGER,
            updated_at REAL NOT NULL
        );
        """)

        # Proactive digest notifications
        conn.execute("""
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            digest_type TEXT NOT NULL,
            title TEXT NOT NULL,
            summary TEXT NOT NULL,
            potential_savings_bytes INTEGER DEFAULT 0,
            payload_json TEXT,
            status TEXT DEFAULT 'UNREAD',
            created_at REAL NOT NULL
        );
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_notif_status ON notifications(status, created_at DESC);")

        # AI Advisor Audit & Feedback Log
        conn.execute("""
        CREATE TABLE IF NOT EXISTS ai_audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            turn_id TEXT,
            session_id TEXT,
            user_query TEXT NOT NULL,
            response TEXT NOT NULL,
            tool_trace_json TEXT,
            proposals_json TEXT,
            engine_mode TEXT,
            outcome TEXT DEFAULT 'pending',
            created_at REAL NOT NULL
        );
        """)

        # Scan History
        conn.execute("""
        CREATE TABLE IF NOT EXISTS scan_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scanned_paths TEXT NOT NULL,
            total_files INTEGER NOT NULL,
            total_bytes INTEGER NOT NULL,
            potential_savings_bytes INTEGER NOT NULL,
            duration_ms INTEGER NOT NULL,
            created_at REAL NOT NULL
        );
        """)

        # SQLite FTS5 Search Index
        conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(
            file_id UNINDEXED,
            filename,
            path,
            category,
            tags,
            extracted_text,
            project_root
        );
        """)

    conn.close()


def upsert_fts_entry(
    conn: sqlite3.Connection,
    file_id: int,
    filename: str,
    path: str,
    category: str,
    tags: str,
    extracted_text: str | None = None,
    project_root: str | None = None,
) -> None:
    """Keep FTS5 entry synchronized for a file without duplicates."""
    conn.execute("DELETE FROM files_fts WHERE file_id = ?", (file_id,))
    conn.execute(
        """
        INSERT INTO files_fts (file_id, filename, path, category, tags, extracted_text, project_root)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            file_id,
            filename or "",
            path or "",
            category or "",
            tags or "",
            (extracted_text or "")[:2000],
            project_root or "",
        ),
    )


@contextmanager
def get_db():
    conn = sqlite3.connect(get_db_path(), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
    finally:
        conn.close()
