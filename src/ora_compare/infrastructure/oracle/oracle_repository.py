from __future__ import annotations

import logging
import re
import weakref
from itertools import islice
from typing import Any, Iterable, TypeVar

import oracledb

from ora_compare.domain.exceptions import (
    DatabaseConnectionError,
    DatabaseQueryTimeoutError,
    OraCompareError,
)
from ora_compare.domain.interfaces import IOracleRepository
from ora_compare.domain.models import ObjectType, OracleObjectMetadata
from ora_compare.infrastructure.logging_service import log_timing
from ora_compare.infrastructure.oracle.connection_manager import OracleConnectionManager

logger = logging.getLogger(__name__)
T = TypeVar("T")

PLSQL_SOURCE_TYPES = {
    "PROCEDURE",
    "FUNCTION",
    "TYPE",
    "TYPE BODY",
    "PACKAGE",
    "PACKAGE BODY",
    "TRIGGER",
}

_METADATA_TRANSFORM_PLSQL = """
BEGIN
    DBMS_METADATA.SET_TRANSFORM_PARAM(DBMS_METADATA.SESSION_TRANSFORM, 'STORAGE', FALSE);
    DBMS_METADATA.SET_TRANSFORM_PARAM(DBMS_METADATA.SESSION_TRANSFORM, 'TABLESPACE', FALSE);
    DBMS_METADATA.SET_TRANSFORM_PARAM(DBMS_METADATA.SESSION_TRANSFORM, 'SEGMENT_ATTRIBUTES', FALSE);
    DBMS_METADATA.SET_TRANSFORM_PARAM(DBMS_METADATA.SESSION_TRANSFORM, 'SQLTERMINATOR', TRUE);
    DBMS_METADATA.SET_TRANSFORM_PARAM(DBMS_METADATA.SESSION_TRANSFORM, 'PRETTY', TRUE);
END;
""".strip()

_FORBIDDEN_SQL_TOKENS = re.compile(
    r"\b("
    r"INSERT|UPDATE|DELETE|MERGE|UPSERT|"
    r"CREATE|ALTER|DROP|TRUNCATE|RENAME|"
    r"GRANT|REVOKE|COMMENT|"
    r"EXECUTE|EXEC|CALL|BEGIN|DECLARE|"
    r"COMMIT|ROLLBACK|SAVEPOINT|LOCK\s+TABLE"
    r")\b",
    re.IGNORECASE,
)


def _chunked(iterable: Iterable[T], size: int) -> Iterable[list[T]]:
    it = iter(iterable)
    while batch := list(islice(it, size)):
        yield batch


def _strip_comments_and_strings(sql: str) -> str:
    without_block = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    without_line = re.sub(r"--[^\r\n]*", " ", without_block)
    return re.sub(r"'(?:''|[^'])*'", "''", without_line)


def validate_read_only_sql(sql: str) -> None:
    """
    Memvalidasi bahwa setiap statement yang dikirim ke Oracle murni query baca (SELECT / WITH)
    atau konfigurasi transformasi output DBMS_METADATA pada memori sesi lokal.
    """
    stripped = sql.strip()
    if stripped == _METADATA_TRANSFORM_PLSQL:
        return

    sanitized = _strip_comments_and_strings(stripped).strip()
    if not sanitized:
        raise OraCompareError("Statement SQL kosong tidak diizinkan.")

    if ";" in sanitized.rstrip(";"):
        raise OraCompareError("Multi-statement SQL diblokir pada mode read-only.")

    upper_sql = sanitized.upper()
    if not (upper_sql.startswith("SELECT") or upper_sql.startswith("WITH")):
        raise OraCompareError(f"Statement non-SELECT diblokir pada mode read-only: {stripped[:80]}")

    if re.search(r"\bFOR\s+UPDATE\b", upper_sql):
        raise OraCompareError("Query pengunci baris (SELECT ... FOR UPDATE) diblokir.")

    match = _FORBIDDEN_SQL_TOKENS.search(sanitized)
    if match:
        raise OraCompareError(
            f"Keyword SQL terlarang '{match.group(1).upper()}' diblokir pada mode read-only."
        )


def _execute_read_only(
    cur: oracledb.Cursor,
    sql: str,
    params: dict[str, Any] | None = None,
) -> None:
    validate_read_only_sql(sql)
    if params is not None:
        cur.execute(sql, params)
    else:
        cur.execute(sql)


class OracleRepository(IOracleRepository):
    """
    Strictly read-only Oracle Data Dictionary repository with automatic DBA_SOURCE / ALL_SOURCE
    fallback, DBMS_METADATA.GET_DDL support for TABLE objects, 900-item IN-clause batching,
    and high arraysize streaming.
    """

    BATCH_SIZE = 900

    def __init__(self, conn_manager: OracleConnectionManager) -> None:
        self._conn_manager = conn_manager
        self._dba_privilege_cache: dict[tuple[str, str], bool] = {}
        self._transformed_conns: weakref.WeakSet[oracledb.Connection] = weakref.WeakSet()

    def _has_dba_view_access(self, conn: oracledb.Connection, env_name: str, db_name: str) -> bool:
        key = (env_name.upper(), db_name.upper())
        if key in self._dba_privilege_cache:
            return self._dba_privilege_cache[key]

        try:
            with conn.cursor() as cur:
                _execute_read_only(cur, "SELECT 1 FROM DBA_SOURCE WHERE ROWNUM = 1")
                cur.fetchone()
            self._dba_privilege_cache[key] = True
            logger.info("Using DBA_OBJECTS / DBA_SOURCE for %s.%s", key[0], key[1])
        except oracledb.DatabaseError:
            self._dba_privilege_cache[key] = False
            logger.info("Falling back to ALL_OBJECTS / ALL_SOURCE for %s.%s", key[0], key[1])

        return self._dba_privilege_cache[key]

    def _ensure_metadata_transforms(self, conn: oracledb.Connection) -> None:
        """
        Konfigurasi session transform DBMS_METADATA agar DDL TABLE bersih
        (tanpa STORAGE, TABLESPACE, dan SEGMENT_ATTRIBUTES yang berbeda antar environment).
        """
        if conn in self._transformed_conns:
            return

        try:
            with conn.cursor() as cur:
                _execute_read_only(cur, _METADATA_TRANSFORM_PLSQL)
            self._transformed_conns.add(conn)
        except oracledb.DatabaseError as exc:
            logger.warning("Tidak dapat mengatur DBMS_METADATA session transform: %s", exc)

    def _get_metadata_ddl(
        self,
        conn: oracledb.Connection,
        env_name: str,
        db_name: str,
        owner: str,
        object_name: str,
        object_type: str,
    ) -> str:
        self._ensure_metadata_transforms(conn)
        sql = """
            SELECT DBMS_METADATA.GET_DDL(:obj_type, :obj_name, :owner)
            FROM DUAL
        """
        try:
            with conn.cursor() as cur:
                _execute_read_only(
                    cur,
                    sql,
                    {
                        "obj_type": object_type,
                        "obj_name": object_name,
                        "owner": owner,
                    },
                )
                row = cur.fetchone()
                if not row or row[0] is None:
                    return ""
                lob = row[0]
                # Baca isi CLOB sepenuhnya sebelum cursor dan koneksi dikembalikan ke pool
                ddl = lob.read() if hasattr(lob, "read") else str(lob)
                return ddl.strip()
        except oracledb.DatabaseError as exc:
            err_obj = exc.args[0]
            err_code = getattr(err_obj, "code", 0)
            # ORA-31603: object not found in schema -> kembalikan string kosong agar status menjadi NOT FOUND
            if err_code == 31603:
                return ""
            if err_code == 1013:
                raise DatabaseQueryTimeoutError(
                    f"Query timeout saat mengambil DDL {owner}.{object_name} di {env_name}.{db_name}."
                ) from exc
            raise DatabaseConnectionError(
                f"Gagal mengambil DDL {object_type} {owner}.{object_name} dari {env_name}.{db_name}: {exc}"
            ) from exc

    @log_timing("Oracle.find_objects_batch")
    def find_objects_batch(
        self,
        env_name: str,
        db_name: str,
        owner: str,
        candidate_names: list[str],
    ) -> dict[str, list[OracleObjectMetadata]]:
        if not candidate_names:
            return {}

        unique_names = sorted({n.strip().upper() for n in candidate_names if n.strip()})
        found_map: dict[str, list[OracleObjectMetadata]] = {}
        supported_types_sql = ", ".join(f"'{t.value}'" for t in ObjectType)

        with self._conn_manager.acquire_connection(env_name, db_name) as conn:
            use_dba = self._has_dba_view_access(conn, env_name, db_name)
            view_name = "DBA_OBJECTS" if use_dba else "ALL_OBJECTS"

            for batch in _chunked(unique_names, self.BATCH_SIZE):
                bind_placeholders = ", ".join(f":n{i}" for i in range(len(batch)))
                sql = f"""
                    SELECT OWNER, OBJECT_NAME, OBJECT_TYPE, STATUS
                    FROM {view_name}
                    WHERE OWNER = :owner
                      AND OBJECT_TYPE IN ({supported_types_sql})
                      AND OBJECT_NAME IN ({bind_placeholders})
                    ORDER BY OBJECT_NAME, OBJECT_TYPE
                """
                binds: dict[str, str] = {"owner": owner.strip().upper()}
                for i, name in enumerate(batch):
                    binds[f"n{i}"] = name

                try:
                    with conn.cursor() as cur:
                        cur.arraysize = 1000
                        _execute_read_only(cur, sql, binds)
                        for row_owner, obj_name, obj_type, status in cur:
                            meta = OracleObjectMetadata(
                                owner=row_owner,
                                object_name=obj_name,
                                object_type=ObjectType(obj_type),
                                status=status or "VALID",
                            )
                            found_map.setdefault(obj_name.upper(), []).append(meta)
                except oracledb.DatabaseError as exc:
                    err_obj = exc.args[0]
                    if getattr(err_obj, "code", 0) == 1013:
                        raise DatabaseQueryTimeoutError(
                            f"Query timeout saat lookup object di {env_name}.{db_name} schema {owner}."
                        ) from exc
                    raise DatabaseConnectionError(
                        f"Query error pada {env_name}.{db_name}: {exc}"
                    ) from exc

        return found_map

    @log_timing("Oracle.get_object_source")
    def get_object_source(
        self,
        env_name: str,
        db_name: str,
        owner: str,
        object_name: str,
        object_type: str,
    ) -> str:
        clean_owner = owner.strip().upper()
        clean_name = object_name.strip().upper()
        clean_type = object_type.strip().upper()

        with self._conn_manager.acquire_connection(env_name, db_name) as conn:
            if clean_type not in PLSQL_SOURCE_TYPES:
                return self._get_metadata_ddl(
                    conn, env_name, db_name, clean_owner, clean_name, clean_type
                )

            use_dba = self._has_dba_view_access(conn, env_name, db_name)
            source_view = "DBA_SOURCE" if use_dba else "ALL_SOURCE"

            sql = f"""
                SELECT TYPE, LINE, TEXT
                FROM {source_view}
                WHERE OWNER = :owner
                  AND NAME = :name
                  AND TYPE IN (:primary_type, :secondary_type)
                ORDER BY CASE TYPE
                           WHEN 'TYPE' THEN 1
                           WHEN 'TYPE BODY' THEN 2
                           WHEN 'PACKAGE' THEN 1
                           WHEN 'PACKAGE BODY' THEN 2
                           ELSE 1
                         END,
                         LINE ASC
            """
            if clean_type == "TYPE":
                secondary = "TYPE BODY"
            elif clean_type == "PACKAGE":
                secondary = "PACKAGE BODY"
            else:
                secondary = clean_type

            try:
                with conn.cursor() as cur:
                    cur.arraysize = 5000
                    cur.prefetchrows = 5001
                    _execute_read_only(
                        cur,
                        sql,
                        {
                            "owner": clean_owner,
                            "name": clean_name,
                            "primary_type": clean_type,
                            "secondary_type": secondary,
                        },
                    )
                    spec_lines: list[str] = []
                    body_lines: list[str] = []
                    for row_type, _line, text in cur:
                        chunk = text if text is not None else ""
                        if row_type in ("TYPE BODY", "PACKAGE BODY"):
                            body_lines.append(chunk)
                        else:
                            spec_lines.append(chunk)

                full_spec = "".join(spec_lines)
                if body_lines:
                    full_body = "".join(body_lines)
                    return f"{full_spec.rstrip()}\n/\n\n{full_body}"
                return full_spec
            except oracledb.DatabaseError as exc:
                raise DatabaseConnectionError(
                    f"Gagal mengambil source {clean_owner}.{clean_name} dari {env_name}.{db_name}: {exc}"
                ) from exc

    @log_timing("Oracle.prefetch_schema_sources")
    def prefetch_schema_sources(
        self,
        env_name: str,
        db_name: str,
        owner: str,
        object_names: list[str],
    ) -> dict[tuple[str, str], str]:
        if not object_names:
            return {}

        clean_owner = owner.strip().upper()
        unique_names = sorted({n.strip().upper() for n in object_names if n.strip()})
        buffers: dict[tuple[str, str], list[str]] = {}

        with self._conn_manager.acquire_connection(env_name, db_name) as conn:
            use_dba = self._has_dba_view_access(conn, env_name, db_name)
            source_view = "DBA_SOURCE" if use_dba else "ALL_SOURCE"

            for batch in _chunked(unique_names, self.BATCH_SIZE):
                bind_placeholders = ", ".join(f":n{i}" for i in range(len(batch)))
                sql = f"""
                    SELECT NAME, TYPE, LINE, TEXT
                    FROM {source_view}
                    WHERE OWNER = :owner
                      AND TYPE IN ('PROCEDURE', 'FUNCTION', 'TYPE', 'TYPE BODY')
                      AND NAME IN ({bind_placeholders})
                    ORDER BY NAME ASC,
                             CASE TYPE WHEN 'TYPE' THEN 1 WHEN 'TYPE BODY' THEN 2 ELSE 1 END,
                             LINE ASC
                """
                binds: dict[str, str] = {"owner": clean_owner}
                for i, name in enumerate(batch):
                    binds[f"n{i}"] = name

                with conn.cursor() as cur:
                    cur.arraysize = 5000
                    cur.prefetchrows = 5001
                    _execute_read_only(cur, sql, binds)
                    for name, row_type, _line, text in cur:
                        buffers.setdefault((name.upper(), row_type.upper()), []).append(text or "")

        result: dict[tuple[str, str], str] = {}
        all_names = {name for (name, _) in buffers}
        for name in all_names:
            for single_type in ("PROCEDURE", "FUNCTION"):
                if (name, single_type) in buffers:
                    result[(name, single_type)] = "".join(buffers[(name, single_type)])
            if (name, "TYPE") in buffers:
                spec = "".join(buffers[(name, "TYPE")])
                if (name, "TYPE BODY") in buffers:
                    body = "".join(buffers[(name, "TYPE BODY")])
                    result[(name, "TYPE")] = f"{spec.rstrip()}\n/\n\n{body}"
                else:
                    result[(name, "TYPE")] = spec

        return result