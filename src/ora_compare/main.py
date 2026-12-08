from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from ora_compare.application.services.compare_engine_service import CompareEngineService
from ora_compare.application.services.prefix_mapping_service import PrefixMappingService
from ora_compare.application.services.source_extractor_service import SourceExtractorService
from ora_compare.application.services.sql_export_service import SqlExportService
from ora_compare.infrastructure.excel.excel_reader import ExcelReaderService
from ora_compare.infrastructure.logging_service import setup_logging
from ora_compare.infrastructure.oracle.connection_manager import OracleConnectionManager
from ora_compare.infrastructure.oracle.oracle_repository import OracleRepository
from ora_compare.infrastructure.persistence.sqlite_db import SQLiteDatabase
from ora_compare.infrastructure.persistence.sqlite_repositories import (
    SQLiteConfigRepository,
    SQLiteHistoryRepository,
)
from ora_compare.infrastructure.security.credential_vault import HybridCredentialVault
from ora_compare.presentation.main_window import MainWindow


def bootstrap() -> MainWindow:
    setup_logging(Path("logs"))

    sqlite_db = SQLiteDatabase(Path("data/ora_compare.db"))
    config_repo = SQLiteConfigRepository(sqlite_db)
    history_repo = SQLiteHistoryRepository(sqlite_db)
    secret_store = HybridCredentialVault(Path("data/vault.enc"))

    conn_manager = OracleConnectionManager(config_repo, secret_store)
    oracle_repo = OracleRepository(conn_manager)

    excel_reader = ExcelReaderService()
    prefix_service = PrefixMappingService(config_repo.get_prefix_mappings())
    extractor_service = SourceExtractorService(oracle_repo)
    compare_service = CompareEngineService()
    export_service = SqlExportService()

    return MainWindow(
        config_repo=config_repo,
        history_repo=history_repo,
        oracle_repo=oracle_repo,
        conn_manager=conn_manager,
        secret_store=secret_store,
        excel_reader=excel_reader,
        prefix_service=prefix_service,
        extractor_service=extractor_service,
        compare_service=compare_service,
        export_service=export_service,
    )


def main() -> int:
    app = QApplication(sys.argv)
    window = bootstrap()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
