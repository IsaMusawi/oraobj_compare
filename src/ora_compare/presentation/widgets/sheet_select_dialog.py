from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from ora_compare.infrastructure.excel.excel_reader import ExcelReaderService


class ExcelSheetSelectionDialog(QDialog):
    """Allows users to select one or more Excel sheets (e.g., PROCEDURE and TYPE) to load."""

    def __init__(self, sheet_names: list[str], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Pilih Sheet Excel (PROCEDURE / TYPE)")
        self.resize(440, 320)
        self._sheet_names = sheet_names
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        lbl = QLabel(
            "Pilih sheet yang akan dimuat untuk proses compare:\n"
            "(Sheet PROCEDURE dan TYPE otomatis dicentang secara default)"
        )
        layout.addWidget(lbl)

        self.lst_sheets = QListWidget()
        for name in self._sheet_names:
            inferred = ExcelReaderService.infer_object_type_from_sheet(name)
            tag = f"  [{inferred.value}]" if inferred else ""
            item = QListWidgetItem(f"{name}{tag}")
            item.setData(Qt.ItemDataRole.UserRole, name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            checked = (
                Qt.CheckState.Checked
                if ExcelReaderService.is_default_supported_sheet(name)
                else Qt.CheckState.Unchecked
            )
            item.setCheckState(checked)
            self.lst_sheets.addItem(item)

        if not any(
            self.lst_sheets.item(i).checkState() == Qt.CheckState.Checked
            for i in range(self.lst_sheets.count())
        ) and self.lst_sheets.count() > 0:
            self.lst_sheets.item(0).setCheckState(Qt.CheckState.Checked)

        layout.addWidget(self.lst_sheets)

        quick_bar = QHBoxLayout()
        btn_supported = QPushButton("Procedure & Type")
        btn_all = QPushButton("Select All")
        btn_none = QPushButton("Clear")
        quick_bar.addWidget(btn_supported)
        quick_bar.addWidget(btn_all)
        quick_bar.addWidget(btn_none)
        layout.addLayout(quick_bar)

        action_bar = QHBoxLayout()
        action_bar.addStretch()
        btn_ok = QPushButton("Load Selected Sheets")
        btn_ok.setStyleSheet("font-weight: bold; background-color: #2563EB; color: white; padding: 5px 12px;")
        btn_cancel = QPushButton("Cancel")
        action_bar.addWidget(btn_ok)
        action_bar.addWidget(btn_cancel)
        layout.addLayout(action_bar)

        btn_supported.clicked.connect(self._select_supported)
        btn_all.clicked.connect(self._select_all)
        btn_none.clicked.connect(self._clear_all)
        btn_ok.clicked.connect(self._accept_selection)
        btn_cancel.clicked.connect(self.reject)

    def _select_supported(self) -> None:
        for i in range(self.lst_sheets.count()):
            item = self.lst_sheets.item(i)
            raw_name = item.data(Qt.ItemDataRole.UserRole)
            item.setCheckState(
                Qt.CheckState.Checked
                if ExcelReaderService.is_default_supported_sheet(raw_name)
                else Qt.CheckState.Unchecked
            )

    def _select_all(self) -> None:
        for i in range(self.lst_sheets.count()):
            self.lst_sheets.item(i).setCheckState(Qt.CheckState.Checked)

    def _clear_all(self) -> None:
        for i in range(self.lst_sheets.count()):
            self.lst_sheets.item(i).setCheckState(Qt.CheckState.Unchecked)

    def _accept_selection(self) -> None:
        if not self.selected_sheets():
            QMessageBox.warning(self, "Validation", "Pilih minimal satu sheet Excel.")
            return
        self.accept()

    def selected_sheets(self) -> list[str]:
        chosen: list[str] = []
        for i in range(self.lst_sheets.count()):
            item = self.lst_sheets.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                chosen.append(item.data(Qt.ItemDataRole.UserRole))
        return chosen
