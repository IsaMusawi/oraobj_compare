from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from ora_compare.domain.interfaces import IConfigRepository
from ora_compare.domain.models import PrefixMappingRule


class PrefixMappingDialog(QDialog):
    """
    Dialog for configuring trailing suffix mapping rules supporting comma-separated
    multiple Excel suffixes mapped to comma-separated Target DB suffixes.
    """

    def __init__(self, config_repo: IConfigRepository, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Suffix Prefix Mapping Configuration")
        self.resize(620, 380)
        self._config_repo = config_repo
        self._selected_rule_id: Optional[str] = None
        self._setup_ui()
        self._refresh_list()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)

        hint = QLabel(
            "Aturan prefix (suffix di belakang nama object). Pisahkan dengan koma jika lebih dari satu.\n"
            "Contoh Excel Suffixes: REU, REU_OLD   |   Target DB Suffixes: REU, REU_POTGA, REU_POTPEN"
        )
        hint.setStyleSheet("color: #6B7280; padding-bottom: 4px;")
        layout.addWidget(hint)

        self.lst_rules = QListWidget()
        layout.addWidget(self.lst_rules)

        form = QFormLayout()
        self.txt_excel_suffixes = QLineEdit()
        self.txt_excel_suffixes.setPlaceholderText("e.g. REU, REU_OLD, REU_BKP")
        self.txt_db_suffixes = QLineEdit()
        self.txt_db_suffixes.setPlaceholderText("e.g. REU, REU_POTGA, REU_POTPEN")
        form.addRow("Excel Suffixes (comma separated):", self.txt_excel_suffixes)
        form.addRow("Target DB Suffixes (comma separated):", self.txt_db_suffixes)
        layout.addLayout(form)

        btn_bar = QHBoxLayout()
        self.btn_new = QPushButton("New Rule")
        self.btn_save = QPushButton("Save Rule")
        self.btn_delete = QPushButton("Delete Selected")
        btn_bar.addWidget(self.btn_new)
        btn_bar.addWidget(self.btn_save)
        btn_bar.addWidget(self.btn_delete)
        layout.addLayout(btn_bar)

        self.lst_rules.currentItemChanged.connect(self._on_rule_selected)
        self.btn_new.clicked.connect(self._clear_form)
        self.btn_save.clicked.connect(self._save_rule)
        self.btn_delete.clicked.connect(self._delete_rule)

    def _refresh_list(self) -> None:
        self.lst_rules.clear()
        rules: list[PrefixMappingRule] = self._config_repo.get_prefix_rules()
        for rule in rules:
            label = f"[{', '.join(rule.excel_suffixes)}]  ->  [{', '.join(rule.target_suffixes)}]"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, rule)
            self.lst_rules.addItem(item)

    def _on_rule_selected(self, current: Optional[QListWidgetItem], _previous) -> None:
        if not current:
            return
        rule: PrefixMappingRule | None = current.data(Qt.ItemDataRole.UserRole)
        if rule:
            self._selected_rule_id = rule.rule_id
            self.txt_excel_suffixes.setText(", ".join(rule.excel_suffixes))
            self.txt_db_suffixes.setText(", ".join(rule.target_suffixes))

    def _clear_form(self) -> None:
        self._selected_rule_id = None
        self.lst_rules.clearSelection()
        self.txt_excel_suffixes.clear()
        self.txt_db_suffixes.clear()
        self.txt_excel_suffixes.setFocus()

    def _save_rule(self) -> None:
        excel_list = [x.strip().upper() for x in self.txt_excel_suffixes.text().split(",") if x.strip()]
        target_list = [x.strip().upper() for x in self.txt_db_suffixes.text().split(",") if x.strip()]
        if not excel_list or not target_list:
            QMessageBox.warning(
                self,
                "Validation",
                "Excel Suffixes dan Target DB Suffixes wajib diisi (pisahkan dengan koma jika lebih dari 1).",
            )
            return
        self._config_repo.save_prefix_rule(
            excel_suffixes=excel_list,
            target_suffixes=target_list,
            rule_id=self._selected_rule_id,
        )
        self._clear_form()
        self._refresh_list()

    def _delete_rule(self) -> None:
        current = self.lst_rules.currentItem()
        if not current:
            return
        rule: PrefixMappingRule | None = current.data(Qt.ItemDataRole.UserRole)
        if rule:
            self._config_repo.delete_prefix_rule(rule.rule_id)
            self._clear_form()
            self._refresh_list()
