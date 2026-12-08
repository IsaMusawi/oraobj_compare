from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from ora_compare.domain.interfaces import IConfigRepository


class PrefixMappingDialog(QDialog):
    """Dialog for configuring trailing suffix mapping rules (Excel suffix -> DB suffixes)."""

    def __init__(self, config_repo: IConfigRepository, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Suffix Prefix Mapping Configuration")
        self.resize(520, 320)
        self._config_repo = config_repo
        self._setup_ui()
        self._refresh_list()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        self.lst_rules = QListWidget()
        layout.addWidget(self.lst_rules)

        form = QFormLayout()
        self.txt_excel_suffix = QLineEdit()
        self.txt_excel_suffix.setPlaceholderText("e.g. REU")
        self.txt_db_suffixes = QLineEdit()
        self.txt_db_suffixes.setPlaceholderText("e.g. REU, REU_POTGA, REU_POTPEN")
        form.addRow("Excel Suffix:", self.txt_excel_suffix)
        form.addRow("Target DB Suffixes (comma separated):", self.txt_db_suffixes)
        layout.addLayout(form)

        btn_bar = QHBoxLayout()
        self.btn_save = QPushButton("Add / Update Rule")
        self.btn_delete = QPushButton("Delete Selected")
        btn_bar.addWidget(self.btn_save)
        btn_bar.addWidget(self.btn_delete)
        layout.addLayout(btn_bar)

        self.btn_save.clicked.connect(self._save_rule)
        self.btn_delete.clicked.connect(self._delete_rule)

    def _refresh_list(self) -> None:
        self.lst_rules.clear()
        for k, v in self._config_repo.get_prefix_mappings().items():
            self.lst_rules.addItem(f"{k} -> {', '.join(v)}")

    def _save_rule(self) -> None:
        excel_suf = self.txt_excel_suffix.text().strip().upper()
        targets = [x.strip().upper() for x in self.txt_db_suffixes.text().split(",") if x.strip()]
        if not excel_suf or not targets:
            QMessageBox.warning(self, "Validation", "Excel Suffix dan Target DB Suffixes wajib diisi.")
            return
        self._config_repo.save_prefix_mapping(excel_suf, targets)
        self._refresh_list()

    def _delete_rule(self) -> None:
        current = self.lst_rules.currentItem()
        if current:
            excel_suf = current.text().split("->")[0].strip()
            self._config_repo.delete_prefix_mapping(excel_suf)
            self._refresh_list()
