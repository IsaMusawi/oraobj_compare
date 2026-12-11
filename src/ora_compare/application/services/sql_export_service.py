from __future__ import annotations

import difflib
import logging
import re
from pathlib import Path

from ora_compare.domain.models import CompareResult
from ora_compare.infrastructure.logging_service import log_timing

logger = logging.getLogger(__name__)

_DDL_HEADER_RE = re.compile(
    r"^(?P<leading>(?:\s|--[^\n]*\n|/\*[\s\S]*?\*/)*)"
    r"(?:CREATE\s+(?:OR\s+REPLACE\s+)?)?"
    r"(?P<obj_type>PROCEDURE|FUNCTION|PACKAGE\s+BODY|PACKAGE|TYPE\s+BODY|TYPE)\s+"
    r"(?:(?:\"(?P<existing_owner>[^\"]+)\"|(?P<existing_owner_unquoted>[A-Za-z0-9_$#]+))\s*\.\s*)?"
    r"(?:\"(?P<obj_name>[^\"]+)\"|(?P<obj_name_unquoted>[A-Za-z0-9_$#]+))",
    re.IGNORECASE,
)

_EMBEDDED_TYPE_BODY_RE = re.compile(
    r"(?m)^(?P<indent>[ \t]*)(?:CREATE\s+(?:OR\s+REPLACE\s+)?)?TYPE\s+BODY\s+"
    r"(?:(?:\"(?P<existing_owner>[^\"]+)\"|(?P<existing_owner_unquoted>[A-Za-z0-9_$#]+))\s*\.\s*)?"
    r"(?:\"(?P<obj_name>[^\"]+)\"|(?P<obj_name_unquoted>[A-Za-z0-9_$#]+))",
    re.IGNORECASE,
)


class SqlExportService:
    """Exports single DDL scripts, hierarchical batch directories, and SQL/Unified compare reports."""

    @classmethod
    def format_compilable_ddl(
        cls,
        sql_content: str,
        owner: str = "",
        object_name: str = "",
        object_type: str = "",
    ) -> str:
        """
        Mengonversi DDL mentah dari ALL_SOURCE menjadi script Oracle siap compile:
        - Menambahkan banner komentar (--New PROCEDURE / --New TYPE)
        - Menyisipkan `CREATE OR REPLACE <TYPE> "<OWNER>"."<OBJECT_NAME>"`
        - Menambahkan `/` sebelum `TYPE BODY` (jika ada) dan `/` di akhir blok PL/SQL
        """
        if not sql_content or not sql_content.strip():
            return ""

        normalized = sql_content.replace("\r\n", "\n").replace("\r", "\n").strip("\n")

        resolved_owner = owner.strip().upper()
        detected_name = object_name.strip().upper()
        detected_type = object_type.strip().upper()

        match = _DDL_HEADER_RE.match(normalized)
        if match:
            leading = match.group("leading") or ""
            raw_type = re.sub(r"\s+", " ", match.group("obj_type")).strip().upper()
            if not detected_type:
                detected_type = raw_type

            existing_owner = (
                match.group("existing_owner") or match.group("existing_owner_unquoted") or ""
            ).strip().upper()
            existing_name = (
                match.group("obj_name") or match.group("obj_name_unquoted") or ""
            ).strip().upper()

            final_owner = resolved_owner or existing_owner
            final_name = detected_name or existing_name
            detected_name = final_name

            qualified_target = (
                f'"{final_owner}"."{final_name}"' if final_owner else f'"{final_name}"'
            )
            replacement = f"{leading}CREATE OR REPLACE {raw_type} {qualified_target}"
            normalized = replacement + normalized[match.end() :]

        # Jika TYPE dan TYPE BODY digabung dalam satu source, pisahkan dengan '/'
        body_match = _EMBEDDED_TYPE_BODY_RE.search(normalized)
        if body_match and body_match.start() > 0:
            tb_owner = resolved_owner or (
                body_match.group("existing_owner") or body_match.group("existing_owner_unquoted") or ""
            ).strip().upper()
            tb_name = detected_name or (
                body_match.group("obj_name") or body_match.group("obj_name_unquoted") or ""
            ).strip().upper()

            qualified_tb = f'"{tb_owner}"."{tb_name}"' if tb_owner else f'"{tb_name}"'
            before_tb = normalized[: body_match.start()].rstrip()
            if not before_tb.endswith("/"):
                before_tb = f"{before_tb}\n/\n\n"
            else:
                before_tb = f"{before_tb}\n\n"

            after_tb = normalized[body_match.end() :]
            normalized = f"{before_tb}CREATE OR REPLACE TYPE BODY {qualified_tb}{after_tb}"

        # Pastikan diakhiri karakter '/' pada baris baru agar langsung di-compile saat dijalankan via @file.sql
        lines = normalized.rstrip().splitlines()
        if not lines or lines[-1].strip() != "/":
            normalized = f"{normalized.rstrip()}\n/"

        # Tambahkan header komentar standar Oracle jika belum ada
        has_banner = normalized.lstrip().startswith("---------------------------\n--New ")
        if not has_banner and detected_name:
            banner_type = detected_type or "PROCEDURE"
            banner = (
                "---------------------------\n"
                f"--New {banner_type}\n"
                f"--{detected_name}\n"
                "---------------------------\n"
            )
            normalized = f"{banner}{normalized.lstrip()}"

        return f"{normalized}\n"

    @log_timing("Export.single_source")
    def export_single_source(
        self,
        output_dir: Path,
        object_name: str,
        env_name: str,
        sql_content: str,
        owner: str = "",
        object_type: str = "",
    ) -> Path:
        output_dir.mkdir(parents=True, exist_ok=True)
        filename = f"{object_name.upper()}_{env_name.upper()}.sql"
        target_path = output_dir / filename
        compilable_sql = self.format_compilable_ddl(
            sql_content=sql_content,
            owner=owner,
            object_name=object_name,
            object_type=object_type,
        )
        target_path.write_text(compilable_sql, encoding="utf-8")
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
        object_type: str = "",
    ) -> Path:
        folder = base_export_dir / env_name.upper() / schema_name.upper()
        folder.mkdir(parents=True, exist_ok=True)
        file_path = folder / f"{object_name.upper()}.sql"
        compilable_sql = self.format_compilable_ddl(
            sql_content=sql_content,
            owner=schema_name,
            object_name=object_name,
            object_type=object_type,
        )
        file_path.write_text(compilable_sql, encoding="utf-8")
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
        target_name = result.matched_target_name or result.excel_object_name
        formatted_src = self.format_compilable_ddl(
            sql_content=source_sql,
            owner=result.owner,
            object_name=result.excel_object_name,
            object_type=result.object_type,
        )
        formatted_tgt = self.format_compilable_ddl(
            sql_content=target_sql,
            owner=result.owner,
            object_name=target_name,
            object_type=result.object_type,
        )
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
            f"/* SOURCE */\n{formatted_src.rstrip()}\n\n"
            f"/* TARGET */\n{formatted_tgt.rstrip()}\n"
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