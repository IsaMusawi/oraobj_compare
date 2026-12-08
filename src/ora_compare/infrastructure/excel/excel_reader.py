from __future__ import annotations

import logging
from pathlib import Path

import openpyxl
import pandas as pd

from ora_compare.domain.exceptions import ExcelValidationError
from ora_compare.domain.models import ExcelObjectInput, ObjectType
from ora_compare.infrastructure.logging_service import log_timing

logger = logging.getLogger(__name__)


class ExcelReaderService:
    """Reads Oracle object definitions from Excel supporting PROCEDURE/Procedure/procedure sheets."""

    REQUIRED_COLUMNS = {"OWNER", "OBJECT NAME"}
    TARGET_SHEET_LOWER = "procedure"

    @log_timing("ExcelReader.read_objects")
    def read_objects(self, file_path: Path) -> list[ExcelObjectInput]:
        if not file_path.exists():
            raise ExcelValidationError(f"File Excel tidak ditemukan: {file_path}")

        try:
            wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
            matched_sheet = next(
                (name for name in wb.sheetnames if name.strip().lower() == self.TARGET_SHEET_LOWER),
                None,
            )
            wb.close()
        except Exception as exc:
            logger.error("Failed opening Excel workbook '%s': %s", file_path, exc)
            raise ExcelValidationError(f"File Excel rusak atau tidak dapat dibaca: {exc}") from exc

        if not matched_sheet:
            raise ExcelValidationError(
                "Sheet 'PROCEDURE' (atau 'Procedure'/'procedure') tidak ditemukan pada file Excel."
            )

        try:
            df = pd.read_excel(file_path, sheet_name=matched_sheet, dtype=str, engine="openpyxl")
        except Exception as exc:
            raise ExcelValidationError(f"Gagal mem-parsing sheet '{matched_sheet}': {exc}") from exc

        df.columns = [str(col).strip().upper().replace("_", " ") for col in df.columns]
        missing = self.REQUIRED_COLUMNS - set(df.columns)
        if missing:
            raise ExcelValidationError(
                f"Kolom wajib tidak ditemukan pada sheet '{matched_sheet}': {', '.join(sorted(missing))}"
            )

        df = df.fillna("")
        seen_keys: set[tuple[str, str]] = set()
        items: list[ExcelObjectInput] = []

        for _, row in df.iterrows():
            owner = str(row.get("OWNER", "")).strip().upper()
            obj_name = str(row.get("OBJECT NAME", "")).strip().upper()
            if not owner or not obj_name:
                continue

            raw_type = str(row.get("OBJECT TYPE", "")).strip().upper()
            parsed_type: ObjectType | None = None
            if raw_type:
                if raw_type in {"PROCEDURE", "TYPE"}:
                    parsed_type = ObjectType(raw_type)
                else:
                    logger.debug("Skipping unsupported object type '%s' for %s.%s", raw_type, owner, obj_name)
                    continue

            dedup_key = (owner, obj_name)
            if dedup_key in seen_keys:
                logger.warning("Duplicate row skipped in Excel: %s.%s", owner, obj_name)
                continue
            seen_keys.add(dedup_key)

            items.append(
                ExcelObjectInput(
                    owner=owner,
                    object_name=obj_name,
                    object_type=parsed_type,
                    remark=str(row.get("REMARK", "")).strip(),
                    pic=str(row.get("PIC", "")).strip(),
                )
            )

        logger.info("Loaded %d unique objects from Excel '%s' (sheet: %s)", len(items), file_path.name, matched_sheet)
        return items
