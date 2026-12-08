from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from ora_compare.domain.models import (
    CompareResult,
    DbConnectionConfig,
    OracleObjectMetadata,
    PrefixMappingRule,
    SchemaProgress,
)


class ISecretStore(ABC):
    @abstractmethod
    def save_secret(self, key: str, plaintext: str) -> str:
        """Persist secret securely and return reference key."""

    @abstractmethod
    def get_secret(self, key: str) -> Optional[str]:
        """Retrieve decrypted secret by reference key."""

    @abstractmethod
    def delete_secret(self, key: str) -> None:
        """Delete stored secret."""


class IConfigRepository(ABC):
    @abstractmethod
    def list_environments(self) -> list[str]:
        ...

    @abstractmethod
    def upsert_database(self, config: DbConnectionConfig) -> None:
        ...

    @abstractmethod
    def delete_database(self, env_name: str, db_name: str) -> None:
        ...

    @abstractmethod
    def get_databases_by_env(self, env_name: str) -> list[DbConnectionConfig]:
        ...

    @abstractmethod
    def get_database(self, env_name: str, db_name: str) -> Optional[DbConnectionConfig]:
        ...

    @abstractmethod
    def get_prefix_mappings(self) -> dict[str, list[str]]:
        ...

    @abstractmethod
    def get_prefix_rules(self) -> list[PrefixMappingRule]:
        ...

    @abstractmethod
    def save_prefix_rule(
        self,
        excel_suffixes: list[str],
        target_suffixes: list[str],
        rule_id: Optional[str] = None,
    ) -> str:
        ...

    @abstractmethod
    def save_prefix_mapping(self, excel_suffix: str, target_suffixes: list[str]) -> None:
        ...

    @abstractmethod
    def delete_prefix_rule(self, rule_id: str) -> None:
        ...

    @abstractmethod
    def delete_prefix_mapping(self, excel_suffix: str) -> None:
        ...


class IHistoryRepository(ABC):
    @abstractmethod
    def create_session(
        self,
        session_id: str,
        excel_path: str,
        source_env: str,
        source_db: str,
        target_env: str,
        target_db: str,
    ) -> None:
        ...

    @abstractmethod
    def upsert_schema_progress(self, progress: SchemaProgress) -> None:
        ...

    @abstractmethod
    def get_schema_progress(self, session_id: str) -> list[SchemaProgress]:
        ...

    @abstractmethod
    def save_compare_results(self, session_id: str, results: list[CompareResult]) -> None:
        ...

    @abstractmethod
    def get_compare_results(self, session_id: str) -> list[CompareResult]:
        ...


class IOracleRepository(ABC):
    @abstractmethod
    def find_objects_batch(
        self,
        env_name: str,
        db_name: str,
        owner: str,
        candidate_names: list[str],
    ) -> dict[str, list[OracleObjectMetadata]]:
        """Return mapping from UPPER(OBJECT_NAME) -> list of matching PROCEDURE/TYPE metadata."""

    @abstractmethod
    def get_object_source(
        self,
        env_name: str,
        db_name: str,
        owner: str,
        object_name: str,
        object_type: str,
    ) -> str:
        """Fetch full Oracle DDL source ordered by LINE."""

    @abstractmethod
    def prefetch_schema_sources(
        self,
        env_name: str,
        db_name: str,
        owner: str,
        object_names: list[str],
    ) -> dict[tuple[str, str], str]:
        """Bulk fetch (OBJECT_NAME, OBJECT_TYPE) -> concatenated SQL source for a schema."""
