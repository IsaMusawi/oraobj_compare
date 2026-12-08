from __future__ import annotations

import threading

from ora_compare.domain.interfaces import IOracleRepository


class SourceExtractorService:
    """Caches and normalizes Oracle DDL source code across batch and interactive views."""

    def __init__(self, oracle_repo: IOracleRepository) -> None:
        self._repo = oracle_repo
        self._cache: dict[tuple[str, str, str, str, str], str] = {}
        self._lock = threading.RLock()

    @staticmethod
    def normalize_line_endings(sql_text: str) -> str:
        return sql_text.replace("\r\n", "\n").replace("\r", "\n")

    def prefetch_schema(
        self,
        env_name: str,
        db_name: str,
        owner: str,
        object_names: list[str],
    ) -> None:
        fetched = self._repo.prefetch_schema_sources(env_name, db_name, owner, object_names)
        with self._lock:
            for (obj_name, obj_type), raw_sql in fetched.items():
                key = (
                    env_name.upper(),
                    db_name.upper(),
                    owner.upper(),
                    obj_name.upper(),
                    obj_type.upper(),
                )
                self._cache[key] = self.normalize_line_endings(raw_sql)

    def get_source(
        self,
        env_name: str,
        db_name: str,
        owner: str,
        object_name: str,
        object_type: str,
        use_cache: bool = True,
    ) -> str:
        key = (
            env_name.upper(),
            db_name.upper(),
            owner.upper(),
            object_name.upper(),
            object_type.upper(),
        )
        if use_cache:
            with self._lock:
                if key in self._cache:
                    return self._cache[key]

        raw_sql = self._repo.get_object_source(env_name, db_name, owner, object_name, object_type)
        normalized = self.normalize_line_endings(raw_sql)
        with self._lock:
            self._cache[key] = normalized
        return normalized

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()
