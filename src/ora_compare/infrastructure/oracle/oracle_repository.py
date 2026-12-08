from __future__ import annotations

import logging
from itertools import islice
from typing import Iterable, TypeVar

import oracledb

from ora_compare.domain.exceptions import DatabaseConnectionError, DatabaseQueryTimeoutError
from ora_compare.domain.interfaces import IOracleRepository
from ora_compare.domain.models import ObjectType, OracleObjectMetadata
from ora_compare.infrastructure.logging_service import log_timing
from ora_compare.infrastructure.oracle.connection_manager import OracleConnectionManager

logger = logging.getLogger(__name__)
T = TypeVar("T")


def _chunked(iterable: Iterable[T], size: int) -> Iterable[list[T]]:
    it = iter(iterable)
    while batch := list(islice(it, size)):
        yield batch


class OracleRepository(IOracleRepository):
    """
    Oracle Data Dictionary repository with automatic DBA_SOURCE / ALL_SOURCE fallback,
    900-item IN-clause batching, and high arraysize streaming.
    """

    BATCH_SIZE = 900

    def __init__(self, conn_manager: OracleConnectionManager) -> None:
        self._conn_manager = conn_manager
        self._dba_privilege_cache: dict[tuple[str, str], bool] = {}

    def _has_dba_view_access(self, conn: oracledb.Connection, env_name: str, db_name: str) -> bool:
        key = (env_name.upper(), db_name.upper())
        if key in self._dba_privilege_cache:
            return self._dba_privilege_cache[key]

        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM DBA_SOURCE WHERE ROWNUM = 1")
                cur.fetchone()
            self._dba_privilege_cache[key] = True
            logger.info("Using DBA_OBJECTS / DBA_SOURCE for %s.%s", key[0], key[1])
        except oracledb.DatabaseError:
            self._dba_privilege_cache[key] = False
            logger.info("Falling back to ALL_OBJECTS / ALL_SOURCE for %s.%s", key[0], key[1])

        return self._dba_privilege_cache[key]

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

        with self._conn_manager.acquire_connection(env_name, db_name) as conn:
            use_dba = self._has_dba_view_access(conn, env_name, db_name)
            view_name = "DBA_OBJECTS" if use_dba else "ALL_OBJECTS"

            for batch in _chunked(unique_names, self.BATCH_SIZE):
                bind_placeholders = ", ".join(f":n{i}" for i in range(len(batch)))
                sql = f"""
                    SELECT OWNER, OBJECT_NAME, OBJECT_TYPE, STATUS
                    FROM {view_name}
                    WHERE OWNER = :owner
                      AND OBJECT_TYPE IN ('PROCEDURE', 'TYPE')
                      AND OBJECT_NAME IN ({bind_placeholders})
                    ORDER BY OBJECT_NAME, OBJECT_TYPE
                """
                binds: dict[str, str] = {"owner": owner.strip().upper()}
                for i, name in enumerate(batch):
                    binds[f"n{i}"] = name

                try:
                    with conn.cursor() as cur:
                        cur.arraysize = 1000
                        cur.execute(sql, binds)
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
            use_dba = self._has_dba_view_access(conn, env_name, db_name)
            source_view = "DBA_SOURCE" if use_dba else "ALL_SOURCE"

            sql = f"""
                SELECT TYPE, LINE, TEXT
                FROM {source_view}
                WHERE OWNER = :owner
                  AND NAME = :name
                  AND TYPE IN (:primary_type, :secondary_type)
                ORDER BY CASE TYPE WHEN 'TYPE' THEN 1 WHEN 'TYPE BODY' THEN 2 ELSE 1 END, LINE ASC
            """
            secondary = "TYPE BODY" if clean_type == "TYPE" else clean_type

            try:
                with conn.cursor() as cur:
                    cur.arraysize = 5000
                    cur.prefetchrows = 5001
                    cur.execute(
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
                        if row_type == "TYPE BODY":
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
                      AND TYPE IN ('PROCEDURE', 'TYPE', 'TYPE BODY')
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
                    cur.execute(sql, binds)
                    for name, row_type, _line, text in cur:
                        buffers.setdefault((name.upper(), row_type.upper()), []).append(text or "")

        result: dict[tuple[str, str], str] = {}
        all_names = {name for (name, _) in buffers}
        for name in all_names:
            if (name, "PROCEDURE") in buffers:
                result[(name, "PROCEDURE")] = "".join(buffers[(name, "PROCEDURE")])
            if (name, "TYPE") in buffers:
                spec = "".join(buffers[(name, "TYPE")])
                if (name, "TYPE BODY") in buffers:
                    body = "".join(buffers[(name, "TYPE BODY")])
                    result[(name, "TYPE")] = f"{spec.rstrip()}\n/\n\n{body}"
                else:
                    result[(name, "TYPE")] = spec

        return result
