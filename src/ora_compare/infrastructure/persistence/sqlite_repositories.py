from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Optional

from ora_compare.domain.interfaces import IConfigRepository, IHistoryRepository
from ora_compare.domain.models import (
    CompareResult,
    CompareStatus,
    DbConnectionConfig,
    LookupStatus,
    PrefixMappingRule,
    SchemaProgress,
    SchemaStatus,
)
from ora_compare.infrastructure.persistence.sqlite_db import SQLiteDatabase


class SQLiteConfigRepository(IConfigRepository):
    def __init__(self, db: SQLiteDatabase) -> None:
        self._db = db
        self._indexes_ensured = False
        self._ensure_indexes()

    def _ensure_indexes(self) -> None:
        if self._indexes_ensured:
            return
        with self._db.connect() as conn:
            db_tbl = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='databases'"
            ).fetchone()
            if not db_tbl:
                return
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_databases_env_db_upsert
                ON databases (env_id, db_name)
                """
            )
            rule_tbl = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='prefix_rule_groups'"
            ).fetchone()
            if rule_tbl:
                conn.execute(
                    """
                    CREATE UNIQUE INDEX IF NOT EXISTS idx_prefix_rule_groups_upsert
                    ON prefix_rule_groups (rule_id)
                    """
                )
        self._indexes_ensured = True

    def list_environments(self) -> list[str]:
        with self._db.connect() as conn:
            rows = conn.execute("SELECT name FROM environments ORDER BY id ASC").fetchall()
            return [row["name"] for row in rows]

    def upsert_database(self, config: DbConnectionConfig) -> None:
        self._ensure_indexes()
        with self._db.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO environments (name) VALUES (?)",
                (config.env_name.upper(),),
            )
            env_row = conn.execute(
                "SELECT id FROM environments WHERE name = ?",
                (config.env_name.upper(),),
            ).fetchone()
            env_id = env_row["id"]
            conn.execute(
                """
                INSERT INTO databases (
                    env_id, db_name, host, port, service_name, username, secret_ref, call_timeout
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(env_id, db_name) DO UPDATE SET
                    host = excluded.host,
                    port = excluded.port,
                    service_name = excluded.service_name,
                    username = excluded.username,
                    secret_ref = excluded.secret_ref,
                    call_timeout = excluded.call_timeout
                """,
                (
                    env_id,
                    config.db_name.upper(),
                    config.host.strip(),
                    int(config.port),
                    config.service_name.strip(),
                    config.username.strip(),
                    config.secret_ref,
                    int(config.call_timeout_ms),
                ),
            )

    def delete_database(self, env_name: str, db_name: str) -> None:
        with self._db.connect() as conn:
            conn.execute(
                """
                DELETE FROM databases
                WHERE db_name = ?
                  AND env_id = (SELECT id FROM environments WHERE name = ?)
                """,
                (db_name.upper(), env_name.upper()),
            )

    def get_databases_by_env(self, env_name: str) -> list[DbConnectionConfig]:
        with self._db.connect() as conn:
            rows = conn.execute(
                """
                SELECT e.name AS env_name, d.db_name, d.host, d.port,
                       d.service_name, d.username, d.secret_ref, d.call_timeout
                FROM databases d
                JOIN environments e ON d.env_id = e.id
                WHERE e.name = ?
                ORDER BY d.db_name ASC
                """,
                (env_name.upper(),),
            ).fetchall()
            return [
                DbConnectionConfig(
                    env_name=r["env_name"],
                    db_name=r["db_name"],
                    host=r["host"],
                    port=r["port"],
                    service_name=r["service_name"],
                    username=r["username"],
                    secret_ref=r["secret_ref"],
                    call_timeout_ms=r["call_timeout"],
                )
                for r in rows
            ]

    def get_database(self, env_name: str, db_name: str) -> Optional[DbConnectionConfig]:
        for cfg in self.get_databases_by_env(env_name):
            if cfg.db_name == db_name.upper():
                return cfg
        return None

    @staticmethod
    def _clean_tokens(values: list[str]) -> list[str]:
        out: list[str] = []
        for raw in values:
            for part in str(raw).split(","):
                tok = part.strip().upper()
                if tok and tok not in out:
                    out.append(tok)
        return out

    def get_prefix_rules(self) -> list[PrefixMappingRule]:
        with self._db.connect() as conn:
            rows = conn.execute(
                """
                SELECT rule_id, excel_suffixes_csv, target_suffixes_csv
                FROM prefix_rule_groups
                ORDER BY created_at ASC, rowid ASC
                """
            ).fetchall()

            if rows:
                return [
                    PrefixMappingRule(
                        rule_id=r["rule_id"],
                        excel_suffixes=self._clean_tokens([r["excel_suffixes_csv"]]),
                        target_suffixes=self._clean_tokens([r["target_suffixes_csv"]]),
                    )
                    for r in rows
                ]

            legacy_rows = conn.execute(
                """
                SELECT excel_suffix, target_suffix
                FROM prefix_mappings
                ORDER BY excel_suffix ASC, priority ASC, id ASC
                """
            ).fetchall()
            grouped: dict[str, list[str]] = {}
            for lr in legacy_rows:
                grouped.setdefault(lr["excel_suffix"], []).append(lr["target_suffix"])
            return [
                PrefixMappingRule(
                    rule_id=f"legacy:{k}",
                    excel_suffixes=[k],
                    target_suffixes=v,
                )
                for k, v in grouped.items()
            ]

    def get_prefix_mappings(self) -> dict[str, list[str]]:
        mappings: dict[str, list[str]] = {}
        for rule in self.get_prefix_rules():
            for ex_suf in rule.excel_suffixes:
                existing = mappings.setdefault(ex_suf, [])
                for tgt_suf in rule.target_suffixes:
                    if tgt_suf not in existing:
                        existing.append(tgt_suf)
        return mappings

    def _rebuild_legacy_prefix_table(self, conn) -> None:
        conn.execute("DELETE FROM prefix_mappings")
        rules = conn.execute(
            "SELECT excel_suffixes_csv, target_suffixes_csv FROM prefix_rule_groups ORDER BY created_at ASC"
        ).fetchall()
        merged: dict[str, list[str]] = {}
        for r in rules:
            ex_list = self._clean_tokens([r["excel_suffixes_csv"]])
            tgt_list = self._clean_tokens([r["target_suffixes_csv"]])
            for ex in ex_list:
                bucket = merged.setdefault(ex, [])
                for t in tgt_list:
                    if t not in bucket:
                        bucket.append(t)
        for ex, tgts in merged.items():
            for idx, tgt in enumerate(tgts, start=1):
                conn.execute(
                    "INSERT INTO prefix_mappings (excel_suffix, target_suffix, priority) VALUES (?, ?, ?)",
                    (ex, tgt, idx),
                )

    def save_prefix_rule(
        self,
        excel_suffixes: list[str],
        target_suffixes: list[str],
        rule_id: Optional[str] = None,
    ) -> str:
        self._ensure_indexes()
        clean_excel = self._clean_tokens(excel_suffixes)
        clean_targets = self._clean_tokens(target_suffixes)
        if not clean_excel or not clean_targets:
            return ""

        rid = rule_id or str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        with self._db.connect() as conn:
            conn.execute(
                """
                INSERT INTO prefix_rule_groups (
                    rule_id, excel_suffixes_csv, target_suffixes_csv, created_at
                ) VALUES (?, ?, ?, ?)
                ON CONFLICT(rule_id) DO UPDATE SET
                    excel_suffixes_csv = excluded.excel_suffixes_csv,
                    target_suffixes_csv = excluded.target_suffixes_csv
                """,
                (rid, ", ".join(clean_excel), ", ".join(clean_targets), now),
            )
            self._rebuild_legacy_prefix_table(conn)
        return rid

    def save_prefix_mapping(self, excel_suffix: str, target_suffixes: list[str]) -> None:
        clean_excel = self._clean_tokens([excel_suffix])
        if not clean_excel:
            return
        existing_id = None
        for r in self.get_prefix_rules():
            if r.excel_suffixes == clean_excel:
                existing_id = r.rule_id
                break
        self.save_prefix_rule(clean_excel, target_suffixes, rule_id=existing_id)

    def delete_prefix_rule(self, rule_id: str) -> None:
        with self._db.connect() as conn:
            conn.execute("DELETE FROM prefix_rule_groups WHERE rule_id = ?", (rule_id,))
            self._rebuild_legacy_prefix_table(conn)

    def delete_prefix_mapping(self, excel_suffix: str) -> None:
        clean_excel = self._clean_tokens([excel_suffix])
        for r in self.get_prefix_rules():
            if r.excel_suffixes == clean_excel or excel_suffix.strip().upper() in r.excel_suffixes:
                self.delete_prefix_rule(r.rule_id)


class SQLiteHistoryRepository(IHistoryRepository):
    def __init__(self, db: SQLiteDatabase) -> None:
        self._db = db
        self._indexes_ensured = False
        self._ensure_indexes()

    def _ensure_indexes(self) -> None:
        if self._indexes_ensured:
            return
        with self._db.connect() as conn:
            res_tbl = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='compare_results'"
            ).fetchone()
            if not res_tbl:
                return

            # Bersihkan duplikat lama jika ada sebelum membuat UNIQUE INDEX
            conn.execute(
                """
                DELETE FROM compare_results
                WHERE rowid NOT IN (
                    SELECT MAX(rowid)
                    FROM compare_results
                    GROUP BY session_id, owner, excel_object_name, object_type
                )
                """
            )
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_compare_results_upsert
                ON compare_results (session_id, owner, excel_object_name, object_type)
                """
            )

            prog_tbl = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_progress'"
            ).fetchone()
            if prog_tbl:
                conn.execute(
                    """
                    DELETE FROM schema_progress
                    WHERE rowid NOT IN (
                        SELECT MAX(rowid)
                        FROM schema_progress
                        GROUP BY session_id, schema_name
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE UNIQUE INDEX IF NOT EXISTS idx_schema_progress_upsert
                    ON schema_progress (session_id, schema_name)
                    """
                )
        self._indexes_ensured = True

    def create_session(
        self,
        session_id: str,
        excel_path: str,
        source_env: str,
        source_db: str,
        target_env: str,
        target_db: str,
    ) -> None:
        self._ensure_indexes()
        now = datetime.now(timezone.utc).isoformat()
        with self._db.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO compare_sessions (
                    session_id, created_at, excel_path, source_env, source_db,
                    target_env, target_db, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'RUNNING')
                """,
                (session_id, now, excel_path, source_env, source_db, target_env, target_db),
            )

    def upsert_schema_progress(self, progress: SchemaProgress) -> None:
        self._ensure_indexes()
        with self._db.connect() as conn:
            conn.execute(
                """
                INSERT INTO schema_progress (
                    session_id, schema_name, status, total_objects,
                    processed_objects, error_message, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id, schema_name) DO UPDATE SET
                    status = excluded.status,
                    total_objects = excluded.total_objects,
                    processed_objects = excluded.processed_objects,
                    error_message = excluded.error_message,
                    updated_at = excluded.updated_at
                """,
                (
                    progress.session_id,
                    progress.schema_name,
                    progress.status.value,
                    progress.total_objects,
                    progress.processed_objects,
                    progress.error_message,
                    progress.updated_at,
                ),
            )

    def get_schema_progress(self, session_id: str) -> list[SchemaProgress]:
        with self._db.connect() as conn:
            rows = conn.execute(
                """
                SELECT session_id, schema_name, status, total_objects,
                       processed_objects, error_message, updated_at
                FROM schema_progress
                WHERE session_id = ?
                ORDER BY schema_name ASC
                """,
                (session_id,),
            ).fetchall()
            return [
                SchemaProgress(
                    session_id=r["session_id"],
                    schema_name=r["schema_name"],
                    status=SchemaStatus(r["status"]),
                    total_objects=r["total_objects"],
                    processed_objects=r["processed_objects"],
                    error_message=r["error_message"],
                    updated_at=r["updated_at"],
                )
                for r in rows
            ]

    def save_compare_results(self, session_id: str, results: list[CompareResult]) -> None:
        if not results:
            return
        self._ensure_indexes()
        with self._db.connect() as conn:
            conn.executemany(
                """
                INSERT INTO compare_results (
                    session_id, owner, excel_object_name, matched_target_name,
                    object_type, source_env, source_db, target_env, target_db,
                    source_status, target_status, compare_status,
                    matched_candidates_json, remark, pic, error_message, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id, owner, excel_object_name, object_type) DO UPDATE SET
                    matched_target_name = excluded.matched_target_name,
                    source_status = excluded.source_status,
                    target_status = excluded.target_status,
                    compare_status = excluded.compare_status,
                    matched_candidates_json = excluded.matched_candidates_json,
                    error_message = excluded.error_message,
                    updated_at = excluded.updated_at
                """,
                [
                    (
                        session_id,
                        r.owner,
                        r.excel_object_name,
                        r.matched_target_name,
                        r.object_type,
                        r.source_env,
                        r.source_db,
                        r.target_env,
                        r.target_db,
                        r.source_status.value,
                        r.target_status.value,
                        r.compare_status.value,
                        json.dumps(r.matched_candidates),
                        r.remark,
                        r.pic,
                        r.error_message,
                        r.updated_at,
                    )
                    for r in results
                ],
            )

    def get_compare_results(self, session_id: str) -> list[CompareResult]:
        with self._db.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM compare_results
                WHERE session_id = ?
                ORDER BY owner ASC, excel_object_name ASC
                """,
                (session_id,),
            ).fetchall()
            return [
                CompareResult(
                    owner=r["owner"],
                    excel_object_name=r["excel_object_name"],
                    matched_target_name=r["matched_target_name"],
                    object_type=r["object_type"],
                    source_env=r["source_env"],
                    source_db=r["source_db"],
                    target_env=r["target_env"],
                    target_db=r["target_db"],
                    source_status=LookupStatus(r["source_status"]),
                    target_status=LookupStatus(r["target_status"]),
                    compare_status=CompareStatus(r["compare_status"]),
                    matched_candidates=json.loads(r["matched_candidates_json"] or "[]"),
                    remark=r["remark"],
                    pic=r["pic"],
                    error_message=r["error_message"],
                    updated_at=r["updated_at"],
                )
                for r in rows
            ]