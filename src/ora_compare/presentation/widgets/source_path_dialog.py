from __future__ import annotations

from pathlib import Path
from typing import Callable, Iterable, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from ora_compare.application.services.sql_export_service import SqlExportService, sanitize_type_folder_name
from ora_compare.domain.models import CompareResult, LookupStatus


def build_source_at_paths(
    results: Iterable[CompareResult],
    base_dir: Path,
    *,
    use_env_schema_subfolders: bool = False,
    use_type_subfolders: bool = False,
    only_existing_files: bool = False,
) -> list[str]:
    """
    Menghasilkan daftar path + nama file SQL untuk Source dengan prefix '@'.
    """
    resolved_base = base_dir.resolve()
    lines: list[str] = []
    seen_paths: set[str] = set()

    for res in results:
        if res.source_status != LookupStatus.FOUND:
            continue

        obj_name = res.excel_object_name.strip()
        if not obj_name:
            continue

        file_name = obj_name if obj_name.lower().endswith(".sql") else f"{obj_name}.sql"
        full_path = resolved_base
        if use_env_schema_subfolders:
            full_path = full_path / res.source_env.strip() / res.owner.strip()
        if use_type_subfolders and (res.object_type or "").strip():
            full_path = full_path / sanitize_type_folder_name(res.object_type)
        full_path = full_path / file_name

        if only_existing_files and not full_path.is_file():
            continue

        formatted = f"@{full_path}"
        if formatted not in seen_paths:
            seen_paths.add(formatted)
            lines.append(formatted)

    return lines


class SourceScriptPathDialog(QDialog):
    """Dialog untuk memilih, menandai hasil merging, export, dan copy daftar @path\\file.sql Source."""

    def __init__(
        self,
        all_results: list[CompareResult],
        filtered_results: list[CompareResult],
        selected_result: Optional[CompareResult],
        merged_entries: dict[tuple[str, str, str], dict[str, str]],
        fetch_source_sql: Callable[[CompareResult], str],
        export_batch_callback: Callable[..., Path],
        default_group_by_type: bool = False,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Generate Source Script Paths (@path\\file.sql)")
        self.resize(860, 520)

        self._all_results = all_results
        self._filtered_results = filtered_results
        self._selected_result = selected_result
        self._merged_entries = merged_entries
        self._fetch_source_sql = fetch_source_sql
        self._export_batch_callback = export_batch_callback
        self._default_group_by_type = default_group_by_type

        self._merged_source_keys: set[tuple[str, str]] = {
            (v["owner"].strip().upper(), v["source_object_name"].strip().upper())
            for v in self._merged_entries.values()
        }

        self._setup_ui()
        self._refresh_list()

    def _is_dark_theme(self) -> bool:
        return self.palette().color(QPalette.ColorRole.Window).lightness() < 128

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)

        folder_row = QHBoxLayout()
        folder_row.addWidget(QLabel("Source Folder:"))
        self.txt_folder = QLineEdit(str(Path("export").resolve()))
        self.btn_browse = QPushButton("Browse...")
        folder_row.addWidget(self.txt_folder, 1)
        folder_row.addWidget(self.btn_browse)
        layout.addLayout(folder_row)

        opt_row = QHBoxLayout()
        opt_row.addWidget(QLabel("Scope:"))
        self.cmb_scope = QComboBox()
        self.cmb_scope.addItem("All Found Source Objects", "ALL")
        self.cmb_scope.addItem("Filtered Grid Rows (Found Source)", "FILTERED")
        self.cmb_scope.addItem("Selected Row Only", "SELECTED")
        self.cmb_scope.addItem("Merged Source Objects Only", "MERGED")
        opt_row.addWidget(self.cmb_scope)

        self.chk_subfolders = QCheckBox("Subfolder <ENV>/<SCHEMA>")
        self.chk_subfolders.setChecked(True)
        opt_row.addWidget(self.chk_subfolders)

        self.chk_type_subfolders = QCheckBox("Subfolder <OBJECT_TYPE>")
        self.chk_type_subfolders.setChecked(self._default_group_by_type)
        self.chk_type_subfolders.setToolTip(
            "Kelompokkan berdasarkan tipe object (TABLE, TYPE, FUNCTION, PROCEDURE)"
        )
        opt_row.addWidget(self.chk_type_subfolders)

        self.chk_existing_only = QCheckBox("Hanya file yang ada")
        self.chk_existing_only.setChecked(False)
        opt_row.addWidget(self.chk_existing_only)
        opt_row.addStretch()
        layout.addLayout(opt_row)

        check_bar = QHBoxLayout()
        self.btn_check_all = QPushButton("Select All")
        self.btn_uncheck_all = QPushButton("Unselect All")
        self.btn_check_merged = QPushButton("Select Merged Only")
        self.btn_check_merged.setEnabled(bool(self._merged_source_keys))
        self.btn_check_merged.setToolTip("Hanya centang object yang sudah melalui proses merging")

        self.lbl_legend = QLabel("■ [MERGED] = Object sudah di-merging")
        if self._is_dark_theme():
            self.lbl_legend.setStyleSheet("color: #6EE7B7; font-weight: bold; padding-left: 6px;")
        else:
            self.lbl_legend.setStyleSheet("color: #065F46; font-weight: bold; padding-left: 6px;")

        check_bar.addWidget(self.btn_check_all)
        check_bar.addWidget(self.btn_uncheck_all)
        check_bar.addWidget(self.btn_check_merged)
        check_bar.addStretch()
        check_bar.addWidget(self.lbl_legend)
        layout.addLayout(check_bar)

        self.lst_paths = QListWidget()
        self.lst_paths.setFont(QFont("Consolas", 9))
        self.lst_paths.setAlternatingRowColors(False)
        layout.addWidget(self.lst_paths, 1)

        footer_row = QHBoxLayout()
        self.lbl_count = QLabel("Selected: 0 / 0 file (Merged: 0)")
        self.lbl_count.setStyleSheet("font-weight: bold;")

        self.btn_export_and_copy = QPushButton("Export Source SQL && Copy")
        self.btn_export_and_copy.setToolTip(
            "Ekspor file .sql Source yang dicentang ke folder di atas lalu salin daftar @path ke clipboard"
        )
        self.btn_copy = QPushButton("Copy to Clipboard")
        self.btn_copy.setStyleSheet("font-weight: bold; background-color: #2563EB; color: white; padding: 5px 12px;")
        self.btn_save_script = QPushButton("Save Runner (.sql)")
        self.btn_close = QPushButton("Close")

        footer_row.addWidget(self.lbl_count)
        footer_row.addStretch()
        footer_row.addWidget(self.btn_export_and_copy)
        footer_row.addWidget(self.btn_copy)
        footer_row.addWidget(self.btn_save_script)
        footer_row.addWidget(self.btn_close)
        layout.addLayout(footer_row)

        self.btn_browse.clicked.connect(self._on_browse_folder)
        self.txt_folder.textChanged.connect(lambda: self._refresh_list())
        self.cmb_scope.currentIndexChanged.connect(lambda: self._refresh_list())
        self.chk_subfolders.toggled.connect(lambda: self._refresh_list())
        self.chk_type_subfolders.toggled.connect(lambda: self._refresh_list())
        self.chk_existing_only.toggled.connect(lambda: self._refresh_list())

        self.btn_check_all.clicked.connect(self._check_all_items)
        self.btn_uncheck_all.clicked.connect(self._uncheck_all_items)
        self.btn_check_merged.clicked.connect(self._check_merged_only)
        self.lst_paths.itemChanged.connect(self._update_counter_label)

        self.btn_export_and_copy.clicked.connect(self._on_export_and_copy)
        self.btn_copy.clicked.connect(self._on_copy_clipboard)
        self.btn_save_script.clicked.connect(self._on_save_runner_script)
        self.btn_close.clicked.connect(self.accept)

    def _on_browse_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Pilih Folder Source SQL", self.txt_folder.text())
        if not folder:
            return
        self.txt_folder.setText(folder)
        if Path(folder).name.lower() != "export":
            self.chk_subfolders.setChecked(False)

    def _scoped_results(self) -> list[CompareResult]:
        scope = self.cmb_scope.currentData()
        if scope == "FILTERED":
            return self._filtered_results
        if scope == "SELECTED":
            return [self._selected_result] if self._selected_result else []
        if scope == "MERGED":
            return [
                r
                for r in self._all_results
                if (r.owner.strip().upper(), r.excel_object_name.strip().upper()) in self._merged_source_keys
            ]
        return self._all_results

    def _is_result_merged(self, res: CompareResult) -> bool:
        return (res.owner.strip().upper(), res.excel_object_name.strip().upper()) in self._merged_source_keys

    def _refresh_list(self, preserve_checked_paths: Optional[set[str]] = None) -> None:
        self.lst_paths.blockSignals(True)
        self.lst_paths.clear()

        folder_text = self.txt_folder.text().strip()
        if not folder_text:
            self.lst_paths.blockSignals(False)
            self._update_counter_label()
            return

        resolved_base = Path(folder_text).resolve()
        use_subfolders = self.chk_subfolders.isChecked()
        use_type_subfolders = self.chk_type_subfolders.isChecked()
        only_existing = self.chk_existing_only.isChecked()
        seen_paths: set[str] = set()

        is_dark = self._is_dark_theme()
        merged_bg = QColor("#132A22") if is_dark else QColor("#DCFCE7")
        merged_fg = QColor("#6EE7B7") if is_dark else QColor("#065F46")

        for res in self._scoped_results():
            if res.source_status != LookupStatus.FOUND:
                continue

            obj_name = res.excel_object_name.strip()
            if not obj_name:
                continue

            file_name = obj_name if obj_name.lower().endswith(".sql") else f"{obj_name}.sql"
            full_path = resolved_base
            if use_subfolders:
                full_path = full_path / res.source_env.strip() / res.owner.strip()
            if use_type_subfolders and (res.object_type or "").strip():
                full_path = full_path / sanitize_type_folder_name(res.object_type)
            full_path = full_path / file_name

            if only_existing and not full_path.is_file():
                continue

            at_path = f"@{full_path}"
            if at_path in seen_paths:
                continue
            seen_paths.add(at_path)

            is_merged = self._is_result_merged(res)
            display_text = f"[MERGED]  {at_path}" if is_merged else at_path

            item = QListWidgetItem(display_text)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)

            if preserve_checked_paths is not None:
                checked = at_path in preserve_checked_paths
            else:
                checked = True
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

            if is_merged:
                item.setBackground(merged_bg)
                item.setForeground(merged_fg)
                bold_font = item.font()
                bold_font.setBold(True)
                item.setFont(bold_font)
                item.setToolTip(f"Object {res.owner}.{res.excel_object_name} sudah di-merging")
            else:
                item.setToolTip(f"Object {res.owner}.{res.excel_object_name} (belum di-merging)")

            item.setData(
                Qt.ItemDataRole.UserRole,
                {
                    "result": res,
                    "at_path": at_path,
                    "is_merged": is_merged,
                },
            )
            self.lst_paths.addItem(item)

        self.lst_paths.blockSignals(False)
        self._update_counter_label()

    def _update_counter_label(self) -> None:
        total = self.lst_paths.count()
        checked = 0
        merged_total = 0
        for i in range(total):
            item = self.lst_paths.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                checked += 1
            meta = item.data(Qt.ItemDataRole.UserRole) or {}
            if meta.get("is_merged"):
                merged_total += 1
        self.lbl_count.setText(f"Selected: {checked} / {total} file (Merged: {merged_total})")

    def _check_all_items(self) -> None:
        self.lst_paths.blockSignals(True)
        for i in range(self.lst_paths.count()):
            self.lst_paths.item(i).setCheckState(Qt.CheckState.Checked)
        self.lst_paths.blockSignals(False)
        self._update_counter_label()

    def _uncheck_all_items(self) -> None:
        self.lst_paths.blockSignals(True)
        for i in range(self.lst_paths.count()):
            self.lst_paths.item(i).setCheckState(Qt.CheckState.Unchecked)
        self.lst_paths.blockSignals(False)
        self._update_counter_label()

    def _check_merged_only(self) -> None:
        self.lst_paths.blockSignals(True)
        for i in range(self.lst_paths.count()):
            item = self.lst_paths.item(i)
            meta = item.data(Qt.ItemDataRole.UserRole) or {}
            is_merged = bool(meta.get("is_merged"))
            item.setCheckState(Qt.CheckState.Checked if is_merged else Qt.CheckState.Unchecked)
        self.lst_paths.blockSignals(False)
        self._update_counter_label()

    def _checked_entries(self) -> list[dict]:
        selected: list[dict] = []
        for i in range(self.lst_paths.count()):
            item = self.lst_paths.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                meta = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(meta, dict):
                    selected.append(meta)
        return selected

    def _checked_at_paths_text(self) -> str:
        return "\n".join(entry["at_path"] for entry in self._checked_entries())

    def _on_copy_clipboard(self) -> None:
        content = self._checked_at_paths_text().strip()
        if not content:
            QMessageBox.warning(self, "Validation", "Pilih (centang) minimal satu object untuk disalin.")
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(content)
        QMessageBox.information(
            self,
            "Copied",
            f"Berhasil menyalin {len(content.splitlines())} baris @path Source ke clipboard.",
        )

    def _on_export_and_copy(self) -> None:
        folder_text = self.txt_folder.text().strip()
        if not folder_text:
            QMessageBox.warning(self, "Validation", "Tentukan folder tujuan terlebih dahulu.")
            return

        checked = self._checked_entries()
        if not checked:
            QMessageBox.warning(self, "Validation", "Pilih (centang) minimal satu object terlebih dahulu.")
            return

        base_dir = Path(folder_text)
        use_subfolders = self.chk_subfolders.isChecked()
        use_type_subfolders = self.chk_type_subfolders.isChecked()
        preserved_paths = {entry["at_path"] for entry in checked}
        exported = 0

        for entry in checked:
            res: CompareResult = entry["result"]
            sql_text = ""
            for m_val in self._merged_entries.values():
                if (
                    m_val["owner"].strip().upper() == res.owner.strip().upper()
                    and m_val["source_object_name"].strip().upper() == res.excel_object_name.strip().upper()
                ):
                    sql_text = m_val["left_sql"]
                    break
            if not sql_text:
                sql_text = self._fetch_source_sql(res)

            if not sql_text.strip():
                continue

            if use_subfolders:
                self._export_batch_callback(
                    base_dir,
                    res.source_env,
                    res.owner,
                    res.excel_object_name,
                    sql_text,
                    object_type=res.object_type,
                    group_by_type=use_type_subfolders,
                )
            else:
                out_dir = (
                    base_dir / sanitize_type_folder_name(res.object_type)
                    if use_type_subfolders and (res.object_type or "").strip()
                    else base_dir
                )
                out_dir.mkdir(parents=True, exist_ok=True)
                file_name = (
                    res.excel_object_name
                    if res.excel_object_name.lower().endswith(".sql")
                    else f"{res.excel_object_name}.sql"
                )
                compilable_sql = SqlExportService.format_compilable_ddl(
                    sql_content=sql_text,
                    owner=res.owner,
                    object_name=res.excel_object_name,
                    object_type=res.object_type,
                )
                (out_dir / file_name).write_text(compilable_sql, encoding="utf-8")
            exported += 1

        self._refresh_list(preserve_checked_paths=preserved_paths)
        content = self._checked_at_paths_text().strip()
        clipboard = QApplication.clipboard()
        if clipboard is not None and content:
            clipboard.setText(content)

        QMessageBox.information(
            self,
            "Export & Copy Complete",
            f"Berhasil mengekspor {exported} file Source SQL ke '{base_dir.resolve()}' dan menyalin daftar @path ke clipboard.",
        )

    def _on_save_runner_script(self) -> None:
        content = self._checked_at_paths_text().strip()
        if not content:
            QMessageBox.warning(self, "Validation", "Pilih (centang) minimal satu object untuk disimpan.")
            return
        file_str, _ = QFileDialog.getSaveFileName(
            self,
            "Save SQL Runner Script",
            "run_source_objects.sql",
            "SQL Script (*.sql);;Text File (*.txt)",
        )
        if not file_str:
            return
        out_path = Path(file_str)
        out_path.write_text(content + "\n", encoding="utf-8")
        QMessageBox.information(self, "Saved", f"Runner script tersimpan di {out_path}")