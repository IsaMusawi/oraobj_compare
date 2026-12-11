from __future__ import annotations

import difflib
import logging
import re
from collections import defaultdict
from pathlib import Path
from typing import Callable, Iterable, Optional

from ora_compare.domain.models import CompareResult, LookupStatus, OBJECT_TYPE_EXPORT_ORDER
from ora_compare.infrastructure.logging_service import log_timing

logger = logging.getLogger(__name__)

NON_PLSQL_DDL_TYPES = {
    "TABLE",
    "VIEW",
    "SEQUENCE",
    "INDEX",
    "MATERIALIZED VIEW",
    "SYNONYM",
}

_DDL_HEADER_RE = re.compile(
    r"^(?P<leading>(?:\s|--[^\n]*\n|/\*[\s\S]*?\*/)*)"
    r"(?:CREATE\s+(?:OR\s+REPLACE\s+)?)?"
    r"(?P<obj_type>PROCEDURE|FUNCTION|PACKAGE\s+BODY|PACKAGE|TYPE\s+BODY|TYPE)\s+"
    r"(?:(?:\"(?P<existing_owner>[^\"]+)\"|(?P<existing_owner_unquoted>[A-Za-z0-9_$#]+))\s*\.\s*)?"
    r"(?:\"(?P<obj_name>[^\"]+)\"|(?P<obj_name_unquoted>[A-Za-z0-9_$#]+))",
    re.IGNORECASE,
)

_NON_PLSQL_HEADER_RE = re.compile(
    r"^(?P<leading>(?:\s|--[^\n]*\n|/\*[\s\S]*?\*/)*)"
    r"CREATE\s+(?:GLOBAL\s+TEMPORARY\s+|OR\s+REPLACE\s+)?"
    r"(?P<obj_type>TABLE|VIEW|SEQUENCE|INDEX|MATERIALIZED\s+VIEW|SYNONYM)\s+"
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


def sanitize_type_folder_name(object_type: str) -> str:
    cleaned = re.sub(r"\s+", "_", (object_type or "UNKNOWN").strip().upper())
    return cleaned or "UNKNOWN"


class SqlExportService:
    """Exports single DDL scripts, hierarchical batch directories (optionally by object type), and compare reports."""

    @classmethod
    def format_compilable_ddl(
        cls,
        sql_content: str,
        owner: str = "",
        object_name: str = "",
        object_type: str = "",
    ) -> str:
        """
        Mengonversi DDL mentah menjadi script Oracle siap jalan:
        - PL/SQL (PROCEDURE, FUNCTION, TYPE, PACKAGE): menyisipkan `CREATE OR REPLACE` & diakhiri `/`
        - Non-PL/SQL (TABLE, VIEW, dll.): mempertahankan `CREATE TABLE ...;` tanpa trailing `/` ganda
        """
        if not sql_content or not sql_content.strip():
            return ""

        normalized = sql_content.replace("\r\n", "\n").replace("\r", "\n").strip("\n")

        resolved_owner = owner.strip().upper()
        detected_name = object_name.strip().upper()
        detected_type = object_type.strip().upper()

        non_plsql_match = _NON_PLSQL_HEADER_RE.match(normalized)
        is_non_plsql = (detected_type in NON_PLSQL_DDL_TYPES) or (non_plsql_match is not None)

        if is_non_plsql:
            if non_plsql_match:
                raw_type = re.sub(r"\s+", " ", non_plsql_match.group("obj_type")).strip().upper()
                if not detected_type:
                    detected_type = raw_type
                if not detected_name:
                    detected_name = (
                        non_plsql_match.group("obj_name")
                        or non_plsql_match.group("obj_name_unquoted")
                        or ""
                    ).strip().upper()

            lines = normalized.rstrip().splitlines()
            while lines and lines[-1].strip() == "/":
                lines.pop()
            body = "\n".join(lines).rstrip()
            if body and not body.endswith(";"):
                body = f"{body};"

            has_banner = body.lstrip().startswith("---------------------------\n--New ")
            if not has_banner and detected_name:
                banner_type = detected_type or "TABLE"
                banner = (
                    "---------------------------\n"
                    f"--New {banner_type}\n"
                    f"--{detected_name}\n"
                    "---------------------------\n"
                )
                body = f"{banner}{body.lstrip()}"
            return f"{body}\n"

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

        lines = normalized.rstrip().splitlines()
        if not lines or lines[-1].strip() != "/":
            normalized = f"{normalized.rstrip()}\n/"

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
        group_by_type: bool = False,
    ) -> Path:
        folder = base_export_dir / env_name.upper() / schema_name.upper()
        if group_by_type and object_type.strip():
            folder = folder / sanitize_type_folder_name(object_type)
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

    @log_timing("Export.grouped_by_type")
    def export_grouped_by_type(
        self,
        base_export_dir: Path,
        results: Iterable[CompareResult],
        fetch_source_sql: Callable[[CompareResult], str],
        fetch_target_sql: Optional[Callable[[CompareResult], str]] = None,
        *,
        allowed_types: Optional[set[str]] = None,
        include_source: bool = True,
        include_target: bool = False,
        consolidate_per_type: bool = False,
        include_env_schema_subfolders: bool = True,
    ) -> list[Path]:
        """
        Mengekspor object dikelompokkan berdasarkan OBJECT_TYPE (TABLE, TYPE, FUNCTION, PROCEDURE, dll.).
        - consolidate_per_type=False:
            <base>/<ENV>/<SCHEMA>/<OBJECT_TYPE>/<OBJECT_NAME>.sql
        - consolidate_per_type=True:
            <base>/<ENV>/<SCHEMA>/01_TABLE.sql, 02_TYPE.sql, 03_FUNCTION.sql, 04_PROCEDURE.sql
        """
        normalized_allowed = (
            {t.strip().upper() for t in allowed_types if t.strip()}
            if allowed_types is not None
            else None
        )

        # (side_label, env_name, schema_name, obj_type) -> list[(object_name, formatted_sql)]
        grouped_blocks: dict[tuple[str, str, str, str], list[tuple[str, str]]] = defaultdict(list)

        for res in results:
            obj_type = (res.object_type or "UNKNOWN").strip().upper()
            if normalized_allowed is not None and obj_type not in normalized_allowed:
                continue

            if include_source and res.source_status == LookupStatus.FOUND:
                raw_src = fetch_source_sql(res)
                if raw_src and raw_src.strip():
                    fmt_src = self.format_compilable_ddl(
                        sql_content=raw_src,
                        owner=res.owner,
                        object_name=res.excel_object_name,
                        object_type=obj_type,
                    )
                    grouped_blocks[("SOURCE", res.source_env.upper(), res.owner.upper(), obj_type)].append(
                        (res.excel_object_name.upper(), fmt_src)
                    )

            if (
                include_target
                and fetch_target_sql is not None
                and res.target_status == LookupStatus.FOUND
                and res.matched_target_name
            ):
                raw_tgt = fetch_target_sql(res)
                if raw_tgt and raw_tgt.strip():
                    fmt_tgt = self.format_compilable_ddl(
                        sql_content=raw_tgt,
                        owner=res.owner,
                        object_name=res.matched_target_name,
                        object_type=obj_type,
                    )
                    grouped_blocks[("TARGET", res.target_env.upper(), res.owner.upper(), obj_type)].append(
                        (res.matched_target_name.upper(), fmt_tgt)
                    )

        exported_files: list[Path] = []
        sorted_keys = sorted(
            grouped_blocks.keys(),
            key=lambda k: (
                k[1],
                k[2],
                OBJECT_TYPE_EXPORT_ORDER.get(k[3], 99),
                k[3],
            ),
        )

        for _side, env_name, schema_name, obj_type in sorted_keys:
            entries = grouped_blocks[(_side, env_name, schema_name, obj_type)]
            if not entries:
                continue

            type_folder_name = sanitize_type_folder_name(obj_type)
            root_dir = (
                base_export_dir / env_name / schema_name
                if include_env_schema_subfolders
                else base_export_dir
            )

            if consolidate_per_type:
                root_dir.mkdir(parents=True, exist_ok=True)
                order_prefix = f"{OBJECT_TYPE_EXPORT_ORDER.get(obj_type, 99):02d}"
                out_file = root_dir / f"{order_prefix}_{type_folder_name}.sql"
                header = (
                    "/* ============================================================\n"
                    f"   ENVIRONMENT : {env_name}\n"
                    f"   SCHEMA      : {schema_name}\n"
                    f"   OBJECT TYPE : {obj_type} (Total: {len(entries)})\n"
                    "   ============================================================ */\n\n"
                )
                body = "\n\n".join(sql_txt.strip() for _name, sql_txt in entries)
                out_file.write_text(f"{header}{body}\n", encoding="utf-8")
                exported_files.append(out_file)
            else:
                type_dir = root_dir / type_folder_name
                type_dir.mkdir(parents=True, exist_ok=True)
                for obj_name, sql_txt in entries:
                    out_file = type_dir / f"{obj_name}.sql"
                    out_file.write_text(sql_txt, encoding="utf-8")
                    exported_files.append(out_file)

        return exported_files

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