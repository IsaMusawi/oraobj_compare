from __future__ import annotations

import sqlite3
from pathlib import Path


class SQLiteDatabase:
    """Manages SQLite schema initialization, migration, and thread-safe connections."""

    DEFAULT_ENVS = ("DEV", "QA", "UAT", "PRODLIKE", "PROD")

    def __init__(self, db_path: Path = Path("data/ora_compare.db")) -> None:
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        return conn

    def _initialize(self) -> None:
        ddl = """
        CREATE TABLE IF NOT EXISTS environments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            description TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS databases (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            env_id INTEGER NOT NULL,
            db_name TEXT NOT NULL,
            host TEXT NOT NULL,
            port INTEGER NOT NULL DEFAULT 1521,
            service_name TEXT NOT NULL,
            username TEXT NOT NULL,
            secret_ref TEXT NOT NULL,
            call_timeout INTEGER NOT NULL DEFAULT 30000,
            UNIQUE(env_id, db_name),
            FOREIGN KEY (env_id) REFERENCES environments(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS prefix_rule_groups (
            rule_id TEXT PRIMARY KEY,
            excel_suffixes_csv TEXT NOT NULL,
            target_suffixes_csv TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS prefix_mappings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            excel_suffix TEXT NOT NULL,
            target_suffix TEXT NOT NULL,
            priority INTEGER NOT NULL DEFAULT 1,
            UNIQUE(excel_suffix, target_suffix)
        );

        CREATE TABLE IF NOT EXISTS compare_sessions (
            session_id TEXT PRIMARY KEY,
            created_at TEXT NOT NULL,
            excel_path TEXT NOT NULL,
            source_env TEXT NOT NULL,
            source_db TEXT NOT NULL,
            target_env TEXT NOT NULL,
            target_db TEXT NOT NULL,
            status TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS schema_progress (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            schema_name TEXT NOT NULL,
            status TEXT NOT NULL,
            total_objects INTEGER NOT NULL DEFAULT 0,
            processed_objects INTEGER NOT NULL DEFAULT 0,
            error_message TEXT DEFAULT '',
            updated_at TEXT NOT NULL,
            UNIQUE(session_id, schema_name),
            FOREIGN KEY (session_id) REFERENCES compare_sessions(session_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS compare_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            owner TEXT NOT NULL,
            excel_object_name TEXT NOT NULL,
            matched_target_name TEXT NOT NULL,
            object_type TEXT NOT NULL,
            source_env TEXT NOT NULL,
            source_db TEXT NOT NULL,
            target_env TEXT NOT NULL,
            target_db TEXT NOT NULL,
            source_status TEXT NOT NULL,
            target_status TEXT NOT NULL,
            compare_status TEXT NOT NULL,
            matched_candidates_json TEXT DEFAULT '[]',
            remark TEXT DEFAULT '',
            pic TEXT DEFAULT '',
            error_message TEXT DEFAULT '',
            updated_at TEXT NOT NULL,
            UNIQUE(session_id, owner, excel_object_name, object_type),
            FOREIGN KEY (session_id) REFERENCES compare_sessions(session_id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_results_session_owner
            ON compare_results(session_id, owner);
        CREATE INDEX IF NOT EXISTS idx_results_session_status
            ON compare_results(session_id, compare_status);
        """
        with self.connect() as conn:
            conn.executescript(ddl)
            for env_name in self.DEFAULT_ENVS:
                conn.execute(
                    "INSERT OR IGNORE INTO environments (name, description) VALUES (?, ?)",
                    (env_name, f"{env_name} Environment"),
                )
