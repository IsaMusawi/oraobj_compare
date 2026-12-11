from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QColor

from ora_compare.domain.models import CompareResult, CompareStatus


class ResultTableModel(QAbstractTableModel):
    """Virtualized QAbstractTableModel capable of rendering 5,000+ rows instantaneously."""

    HEADERS = [
        "OWNER",
        "OBJECT NAME",
        "OBJECT TYPE",
        "SOURCE ENV",
        "TARGET ENV",
        "SOURCE STATUS",
        "TARGET STATUS",
        "COMPARE STATUS",
    ]

    def __init__(self) -> None:
        super().__init__()
        self._all_rows: list[CompareResult] = []
        self._filtered_rows: list[CompareResult] = []
        self._search_text = ""
        self._status_filter = "ALL"

    def set_results(self, results: list[CompareResult]) -> None:
        self.beginResetModel()
        self._all_rows = list(results)
        self._apply_filter_internal()
        self.endResetModel()

    def set_filter(self, search_text: str, status_filter: str) -> None:
        self.beginResetModel()
        self._search_text = search_text.strip().upper()
        self._status_filter = status_filter.strip().upper()
        self._apply_filter_internal()
        self.endResetModel()

    def _apply_filter_internal(self) -> None:
        out: list[CompareResult] = []
        for r in self._all_rows:
            if self._status_filter != "ALL" and r.compare_status.value != self._status_filter:
                continue
            if self._search_text and (
                self._search_text not in r.excel_object_name.upper()
                and self._search_text not in r.owner.upper()
                and self._search_text not in r.object_type.upper()
            ):
                continue
            out.append(r)
        self._filtered_rows = out

    def get_row(self, row_index: int) -> Optional[CompareResult]:
        if 0 <= row_index < len(self._filtered_rows):
            return self._filtered_rows[row_index]
        return None

    def all_results(self) -> list[CompareResult]:
        return self._all_rows

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._filtered_rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.HEADERS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        row = self._filtered_rows[index.row()]
        col = index.column()

        if role == Qt.ItemDataRole.DisplayRole:
            target_display = (
                f"{row.excel_object_name} -> {row.matched_target_name}"
                if row.matched_target_name and row.matched_target_name != row.excel_object_name
                else row.excel_object_name
            )
            values = [
                row.owner,
                target_display,
                row.object_type,
                f"{row.source_env}.{row.source_db}",
                f"{row.target_env}.{row.target_db}",
                row.source_status.value,
                row.target_status.value,
                row.compare_status.value,
            ]
            return values[col]

        if role == Qt.ItemDataRole.BackgroundRole and col == 7:
            colors = {
                CompareStatus.SAME: QColor("#DCFCE7"),
                CompareStatus.DIFFERENT: QColor("#FEF3C7"),
                CompareStatus.NOT_FOUND: QColor("#FEE2E2"),
                CompareStatus.ERROR: QColor("#FECACA"),
            }
            return colors.get(row.compare_status)

        return None

    def all_results(self) -> list[CompareResult]:
        return self._all_rows

    def filtered_results(self) -> list[CompareResult]:
        return list(self._filtered_rows)
