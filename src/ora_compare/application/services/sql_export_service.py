from __future__ import annotations

import difflib
import logging
from pathlib import Path

from ora_compare.domain.models import CompareResult
from ora_compare.infrastructure.logging_service import log_timing

logger = logging.getLogger(__name__)


class SqlExportService:
    """Exports single DDL scripts, hierarchical batch directories, and SQL/Unified compare reports."""

    @log_timing("Export.single_source")
    def export_single_source(
        self,
        output_dir: Path,
        object_name: str,
        env_name: str,
        sql_content: str,
    ) -> Path:
        output_dir.mkdir(parents=True, exist_ok=True)
        filename = f"{object_name.upper()}_{env_name.upper()}.sql"
        target_path = output_dir / filename
        target_path.write_text(sql_content, encoding="utf-8")
        logger.info("Exported single source SQL to %s", target_path)
        return target_path

    @log_timing("Export.batch_hierarchy")
    def export_batch_item(
        self,
        base_export_dir: Path,
        env_name: str,
        schema_name: str,
        object_name: str,
        sql_content: str,
    ) -> Path:
        folder = base_export_dir / env_name.upper() / schema_name.upper()
        folder.mkdir(parents=True, exist_ok=True)
        file_path = folder / f"{object_name.upper()}.sql"
        file_path.write_text(sql_content, encoding="utf-8")
        return file_path

    @log_timing("Export.compare_sql")
    def export_compare_sql(
        self,
        output_file: Path,
        result: CompareResult,
        source_sql: str,
        target_sql: str,
    ) -> Path:
        output_file.parent.mkdir(parents=True, exist_ok=True)
        header = (
            "/* ============================================================\n"
            f"   OBJECT : {result.owner}.{result.excel_object_name} ({result.object_type})\n"
            f"   SOURCE : {result.source_env}.{result.source_db}\n"
            f"   TARGET : {result.target_env}.{result.target_db} ({result.matched_target_name})\n"
            f"   STATUS : {result.compare_status.value}\n"
            "   ============================================================ */\n\n"
        )
        content = (
            f"{header}"
            f"/* SOURCE */\n{source_sql.rstrip()}\n\n"
            f"/* TARGET */\n{target_sql.rstrip()}\n"
        )
        output_file.write_text(content, encoding="utf-8")
        logger.info("Exported combined SQL compare file to %s", output_file)
        return output_file

    @log_timing("Export.unified_diff")
    def export_unified_diff(
        self,
        output_file: Path,
        result: CompareResult,
        source_sql: str,
        target_sql: str,
    ) -> Path:
        output_file.parent.mkdir(parents=True, exist_ok=True)
        diff_lines = difflib.unified_diff(
            source_sql.splitlines(keepends=True),
            target_sql.splitlines(keepends=True),
            fromfile=f"SOURCE ({result.source_env}.{result.source_db}/{result.owner}.{result.excel_object_name})",
            tofile=f"TARGET ({result.target_env}.{result.target_db}/{result.owner}.{result.matched_target_name})",
        )
        output_file.write_text("".join(diff_lines), encoding="utf-8")
        logger.info("Exported unified diff file to %s", output_file)
        return output_file
