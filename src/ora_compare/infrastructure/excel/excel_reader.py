from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

import openpyxl
import pandas as pd

from ora_compare.domain.exceptions import ExcelValidationError
from ora_compare.domain.models import ExcelObjectInput, ObjectType
from ora_compare.infrastructure.logging_service import log_timing

logger = logging.getLogger(__name__)


class ExcelReaderService:
    """
    Reads Oracle object definitions from Excel supporting PROCEDURE, TYPE, FUNCTION, and TABLE sheets
    (case-insensitive) as well as user-selected sheets.
    """

    REQUIRED_COLUMNS = {"OWNER", "OBJECT NAME"}
    SUPPORTED_SHEET_NAMES = {"procedure", "type", "function", "table"}

    @classmethod
    def is_default_supported_sheet(cls, sheet_name: str) -> bool:
        return sheet_name.strip().lower() in cls.SUPPORTED_SHEET_NAMES

    @staticmethod
    def infer_object_type_from_sheet(sheet_name: str) -> Optional[ObjectType]:
        lowered = sheet_name.strip().lower()
        if "procedure" in lowered:
            return ObjectType.PROCEDURE
        if "function" in lowered:
            return ObjectType.FUNCTION
        if "table" in lowered:
            return ObjectType.TABLE
        if "type" in lowered:
            return ObjectType.TYPE
        return None

    def get_sheet_names(self, file_path: Path) -> list[str]:
        if not file_path.exists():
            raise ExcelValidationError(f"File Excel tidak ditemukan: {file_path}")
        try:
            wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
            names = list(wb.sheetnames)
            wb.close()
            return names
        except Exception as exc:
            logger.error("Failed inspecting Excel sheets '%s': %s", file_path, exc)
            raise ExcelValidationError(f"File Excel rusak atau tidak dapat dibaca: {exc}") from exc

    @log_timing("ExcelReader.read_objects")
    def read_objects(
        self,
        file_path: Path,
        selected_sheets: Optional[list[str]] = None,
    ) -> list[ExcelObjectInput]:
        all_sheets = self.get_sheet_names(file_path)

        if selected_sheets is not None:
            sheet_lookup = {s.strip().lower(): s for s in all_sheets}
            target_sheets: list[str] = []
            for req in selected_sheets:
                matched = sheet_lookup.get(req.strip().lower())
                if not matched:
                    raise ExcelValidationError(f"Sheet '{req}' tidak ditemukan pada file Excel.")
                if matched not in target_sheets:
                    target_sheets.append(matched)
        else:
            target_sheets = [s for s in all_sheets if self.is_default_supported_sheet(s)]

        if not target_sheets:
            raise ExcelValidationError(
                "Sheet 'PROCEDURE', 'TYPE', 'FUNCTION', atau 'TABLE' tidak ditemukan pada file Excel."
            )

        seen_keys: set[tuple[str, str, Optional[ObjectType]]] = set()
        items: list[ExcelObjectInput] = []

        for sheet_name in target_sheets:
            try:
                df = pd.read_excel(file_path, sheet_name=sheet_name, dtype=str, engine="openpyxl")
            except Exception as exc:
                raise ExcelValidationError(f"Gagal mem-parsing sheet '{sheet_name}': {exc}") from exc

            df.columns = [str(col).strip().upper().replace("_", " ") for col in df.columns]
            missing = self.REQUIRED_COLUMNS - set(df.columns)
            if missing:
                raise ExcelValidationError(
                    f"Kolom wajib tidak ditemukan pada sheet '{sheet_name}': {', '.join(sorted(missing))}"
                )

            inferred_type = self.infer_object_type_from_sheet(sheet_name)
            df = df.fillna("")

            for _, row in df.iterrows():
                owner = str(row.get("OWNER", "")).strip().upper()
                obj_name = str(row.get("OBJECT NAME", "")).strip().upper()
                if not owner or not obj_name:
                    continue

                raw_type = str(row.get("OBJECT TYPE", "")).strip().upper()
                parsed_type: Optional[ObjectType] = inferred_type
                if raw_type:
                    try:
                        parsed_type = ObjectType(raw_type)
                    except ValueError:
                        logger.debug(
                            "Skipping unsupported object type '%s' for %s.%s in sheet '%s'",
                            raw_type,
                            owner,
                            obj_name,
                            sheet_name,
                        )
                        continue

                dedup_key = (owner, obj_name, parsed_type)
                if dedup_key in seen_keys:
                    logger.warning(
                        "Duplicate row skipped in Excel: %s.%s (%s)",
                        owner,
                        obj_name,
                        parsed_type.value if parsed_type else "AUTO",
                    )
                    continue
                seen_keys.add(dedup_key)

                items.append(
                    ExcelObjectInput(
                        owner=owner,
                        object_name=obj_name,
                        object_type=parsed_type,
                        source_sheet=sheet_name,
                        remark=str(row.get("REMARK", "")).strip(),
                        pic=str(row.get("PIC", "")).strip(),
                    )
                )

        logger.info(
            "Loaded %d unique objects from Excel '%s' (sheets: %s)",
            len(items),
            file_path.name,
            ", ".join(target_sheets),
        )
        return items