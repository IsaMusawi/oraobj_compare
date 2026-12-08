from __future__ import annotations

import uuid
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ora_compare.application.services.compare_engine_service import CompareEngineService
from ora_compare.application.services.prefix_mapping_service import PrefixMappingService
from ora_compare.application.services.source_extractor_service import SourceExtractorService
from ora_compare.application.services.sql_export_service import SqlExportService
from ora_compare.application.use_cases.run_batch_compare import RunBatchCompareUseCase
from ora_compare.domain.interfaces import (
    IConfigRepository,
    IHistoryRepository,
    IOracleRepository,
    ISecretStore,
)
from ora_compare.domain.models import CompareResult, CompareStatus, ExcelObjectInput, LookupStatus, SchemaProgress
from ora_compare.infrastructure.excel.excel_reader import ExcelReaderService
from ora_compare.infrastructure.oracle.connection_manager import OracleConnectionManager
from ora_compare.presentation.models.result_table_model import ResultTableModel
from ora_compare.presentation.widgets.connection_dialog import ConnectionConfigDialog
from ora_compare.presentation.widgets.diff_viewer_widget import SideBySideDiffViewer
from ora_compare.presentation.widgets.prefix_dialog import PrefixMappingDialog
from ora_compare.presentation.widgets.sheet_select_dialog import ExcelSheetSelectionDialog
from ora_compare.presentation.workers.compare_worker import BatchCompareWorker


class MainWindow(QMainWindow):
    def __init__(
        self,
        config_repo: IConfigRepository,
        history_repo: IHistoryRepository,
        oracle_repo: IOracleRepository,
        conn_manager: OracleConnectionManager,
        secret_store: ISecretStore,
        excel_reader: ExcelReaderService,
        prefix_service: PrefixMappingService,
        extractor_service: SourceExtractorService,
        compare_service: CompareEngineService,
        export_service: SqlExportService,
    ) -> None:
        super().__init__()
        self.setWindowTitle("Oracle Database Object Comparator (Procedure & Type)")
        self.resize(1440, 900)

        self._config_repo = config_repo
        self._history_repo = history_repo
        self._oracle_repo = oracle_repo
        self._conn_manager = conn_manager
        self._secret_store = secret_store
        self._excel_reader = excel_reader
        self._prefix_service = prefix_service
        self._extractor_service = extractor_service
        self._compare_service = compare_service
        self._export_service = export_service

        self._excel_path: Optional[Path] = None
        self._available_sheets: list[str] = []
        self._active_sheets: list[str] = []
        self._excel_items: list[ExcelObjectInput] = []
        self._current_session_id: str = str(uuid.uuid4())
        self._worker: Optional[BatchCompareWorker] = None
        self._selected_result: Optional[CompareResult] = None

        self._setup_ui()
        self._reload_env_combos()

    def _setup_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)

        top_bar = QHBoxLayout()
        self.btn_load_excel = QPushButton("Load Excel")
        self.btn_select_sheets = QPushButton("Select Sheets")
        self.btn_select_sheets.setEnabled(False)
        self.btn_conn_cfg = QPushButton("Database Connections")
        self.btn_prefix_cfg = QPushButton("Prefix Mapping")
        self.btn_export_single = QPushButton("Export Selected SQL")
        self.btn_export_batch = QPushButton("Export Batch Folder")
        self.btn_export_diff = QPushButton("Export Compare Report")

        for b in (
            self.btn_load_excel,
            self.btn_select_sheets,
            self.btn_conn_cfg,
            self.btn_prefix_cfg,
            self.btn_export_single,
            self.btn_export_batch,
            self.btn_export_diff,
        ):
            top_bar.addWidget(b)
        top_bar.addStretch()
        main_layout.addLayout(top_bar)

        sel_bar = QHBoxLayout()
        self.cmb_src_env = QComboBox()
        self.cmb_src_db = QComboBox()
        self.cmb_tgt_env = QComboBox()
        self.cmb_tgt_db = QComboBox()
        self.cmb_sheet = QComboBox()
        self.cmb_sheet.setMinimumWidth(190)
        self.cmb_sheet.addItem("NO EXCEL LOADED")
        self.cmb_schema = QComboBox()
        self.cmb_schema.addItem("ALL SCHEMAS")

        self.btn_run = QPushButton("Run Compare")
        self.btn_run.setStyleSheet("font-weight: bold; background-color: #2563EB; color: white; padding: 6px 14px;")
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setEnabled(False)

        sel_bar.addWidget(QLabel("Source:"))
        sel_bar.addWidget(self.cmb_src_env)
        sel_bar.addWidget(self.cmb_src_db)
        sel_bar.addSpacing(10)
        sel_bar.addWidget(QLabel("Target:"))
        sel_bar.addWidget(self.cmb_tgt_env)
        sel_bar.addWidget(self.cmb_tgt_db)
        sel_bar.addSpacing(10)
        sel_bar.addWidget(QLabel("Sheet:"))
        sel_bar.addWidget(self.cmb_sheet)
        sel_bar.addSpacing(10)
        sel_bar.addWidget(QLabel("Schema:"))
        sel_bar.addWidget(self.cmb_schema)
        sel_bar.addStretch()
        sel_bar.addWidget(self.btn_run)
        sel_bar.addWidget(self.btn_cancel)
        main_layout.addLayout(sel_bar)

        dash_bar = QHBoxLayout()
        self.lbl_summary = QLabel(
            "Total: 0 | Proc: 0 | Type: 0 | Found: 0 | Not Found: 0 | Same: 0 | Diff: 0 | Error: 0 | "
            "Schemas: 0 (Compared: 0, Pending: 0)"
        )
        self.lbl_summary.setStyleSheet("font-weight: bold; padding: 4px;")
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.lbl_eta = QLabel("ETA: --")
        dash_bar.addWidget(self.lbl_summary, 3)
        dash_bar.addWidget(self.progress_bar, 1)
        dash_bar.addWidget(self.lbl_eta)
        main_layout.addLayout(dash_bar)

        upper_splitter = QSplitter(Qt.Orientation.Horizontal)

        self.tbl_schemas = QTableWidget(0, 3)
        self.tbl_schemas.setHorizontalHeaderLabels(["SCHEMA", "OBJECTS", "STATUS"])
        self.tbl_schemas.horizontalHeader().setStretchLastSection(True)
        upper_splitter.addWidget(self.tbl_schemas)

        right_grid_panel = QWidget()
        grid_layout = QVBoxLayout(right_grid_panel)
        grid_layout.setContentsMargins(0, 0, 0, 0)

        filter_bar = QHBoxLayout()
        self.txt_search = QLineEdit()
        self.txt_search.setPlaceholderText("Filter object, type, or schema...")
        self.cmb_status_filter = QComboBox()
        self.cmb_status_filter.addItems(["ALL", "DIFFERENT", "SAME", "NOT FOUND", "N/A", "ERROR"])
        self.cmb_candidate_select = QComboBox()
        self.cmb_candidate_select.setMinimumWidth(240)
        filter_bar.addWidget(self.txt_search)
        filter_bar.addWidget(self.cmb_status_filter)
        filter_bar.addWidget(QLabel("Target Candidate:"))
        filter_bar.addWidget(self.cmb_candidate_select)
        grid_layout.addLayout(filter_bar)

        self.result_model = ResultTableModel()
        self.tbl_results = QTableView()
        self.tbl_results.setModel(self.result_model)
        self.tbl_results.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.tbl_results.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.tbl_results.horizontalHeader().setStretchLastSection(True)
        grid_layout.addWidget(self.tbl_results)
        upper_splitter.addWidget(right_grid_panel)
        upper_splitter.setSizes([320, 1100])

        vertical_splitter = QSplitter(Qt.Orientation.Vertical)
        vertical_splitter.addWidget(upper_splitter)
        self.diff_viewer = SideBySideDiffViewer(self._compare_service)
        vertical_splitter.addWidget(self.diff_viewer)
        vertical_splitter.setSizes([380, 500])
        main_layout.addWidget(vertical_splitter, 1)

        self.btn_load_excel.clicked.connect(self._on_load_excel)
        self.btn_select_sheets.clicked.connect(self._on_choose_sheets_dialog)
        self.cmb_sheet.currentIndexChanged.connect(self._on_sheet_combo_changed)
        self.btn_conn_cfg.clicked.connect(self._on_open_connections)
        self.btn_prefix_cfg.clicked.connect(self._on_open_prefixes)
        self.cmb_src_env.currentTextChanged.connect(lambda env: self._populate_db_combo(self.cmb_src_db, env))
        self.cmb_tgt_env.currentTextChanged.connect(lambda env: self._populate_db_combo(self.cmb_tgt_db, env))
        self.btn_run.clicked.connect(self._on_run_compare)
        self.btn_cancel.clicked.connect(self._on_cancel_compare)
        self.txt_search.textChanged.connect(self._apply_grid_filter)
        self.cmb_status_filter.currentTextChanged.connect(self._apply_grid_filter)
        self.tbl_results.selectionModel().selectionChanged.connect(self._on_result_selected)
        self.cmb_candidate_select.currentTextChanged.connect(self._on_candidate_changed)
        self.btn_export_single.clicked.connect(self._on_export_single)
        self.btn_export_batch.clicked.connect(self._on_export_batch)
        self.btn_export_diff.clicked.connect(self._on_export_compare_report)

    def _reload_env_combos(self) -> None:
        envs = self._config_repo.list_environments()
        for cmb, default_idx in ((self.cmb_src_env, 0), (self.cmb_tgt_env, min(2, len(envs) - 1))):
            cmb.clear()
            cmb.addItems(envs)
            if envs:
                cmb.setCurrentIndex(default_idx)
        self._populate_db_combo(self.cmb_src_db, self.cmb_src_env.currentText())
        self._populate_db_combo(self.cmb_tgt_db, self.cmb_tgt_env.currentText())

    def _populate_db_combo(self, combo: QComboBox, env_name: str) -> None:
        combo.clear()
        for cfg in self._config_repo.get_databases_by_env(env_name):
            combo.addItem(cfg.db_name)

    def _on_load_excel(self) -> None:
        file_str, _ = QFileDialog.getOpenFileName(
            self, "Select Oracle Object List Excel", "", "Excel Files (*.xlsx)"
        )
        if not file_str:
            return
        try:
            path = Path(file_str)
            sheet_names = self._excel_reader.get_sheet_names(path)
            if not sheet_names:
                QMessageBox.warning(self, "Excel Error", "Workbook tidak memiliki sheet.")
                return

            chosen_sheets: list[str]
            if len(sheet_names) > 1:
                dlg = ExcelSheetSelectionDialog(sheet_names, self)
                if dlg.exec() != QDialog.DialogCode.Accepted:
                    return
                chosen_sheets = dlg.selected_sheets()
            else:
                chosen_sheets = sheet_names

            self._excel_path = path
            self._available_sheets = sheet_names
            self.btn_select_sheets.setEnabled(True)

            self.cmb_sheet.blockSignals(True)
            self.cmb_sheet.clear()
            if len(chosen_sheets) > 1:
                self.cmb_sheet.addItem(f"SELECTED ({', '.join(chosen_sheets)})", chosen_sheets)
            for s in sheet_names:
                self.cmb_sheet.addItem(s, [s])
            if len(chosen_sheets) == 1:
                idx = self.cmb_sheet.findText(chosen_sheets[0])
                if idx >= 0:
                    self.cmb_sheet.setCurrentIndex(idx)
            self.cmb_sheet.blockSignals(False)

            self._load_items_from_sheets(chosen_sheets, show_popup=True)
        except Exception as exc:
            QMessageBox.critical(self, "Excel Error", str(exc))

    def _on_choose_sheets_dialog(self) -> None:
        if not self._excel_path or not self._available_sheets:
            return
        dlg = ExcelSheetSelectionDialog(self._available_sheets, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            chosen = dlg.selected_sheets()
            self.cmb_sheet.blockSignals(True)
            self.cmb_sheet.clear()
            if len(chosen) > 1:
                self.cmb_sheet.addItem(f"SELECTED ({', '.join(chosen)})", chosen)
            for s in self._available_sheets:
                self.cmb_sheet.addItem(s, [s])
            if len(chosen) == 1:
                idx = self.cmb_sheet.findText(chosen[0])
                if idx >= 0:
                    self.cmb_sheet.setCurrentIndex(idx)
            self.cmb_sheet.blockSignals(False)
            self._load_items_from_sheets(chosen, show_popup=True)

    def _on_sheet_combo_changed(self, index: int) -> None:
        if index < 0 or not self._excel_path:
            return
        sheets_data = self.cmb_sheet.itemData(index)
        if isinstance(sheets_data, list) and sheets_data:
            try:
                self._load_items_from_sheets(sheets_data, show_popup=False)
            except Exception as exc:
                QMessageBox.critical(self, "Excel Error", str(exc))

    def _load_items_from_sheets(self, target_sheets: list[str], show_popup: bool = False) -> None:
        if not self._excel_path:
            return
        items = self._excel_reader.read_objects(self._excel_path, selected_sheets=target_sheets)
        self._active_sheets = target_sheets
        self._excel_items = items

        schemas = sorted({i.owner for i in items})
        self.cmb_schema.clear()
        self.cmb_schema.addItem("ALL SCHEMAS")
        self.cmb_schema.addItems(schemas)

        self.tbl_schemas.setRowCount(len(schemas))
        for idx, sch in enumerate(schemas):
            cnt = sum(1 for i in items if i.owner == sch)
            self.tbl_schemas.setItem(idx, 0, QTableWidgetItem(sch))
            self.tbl_schemas.setItem(idx, 1, QTableWidgetItem(str(cnt)))
            self.tbl_schemas.setItem(idx, 2, QTableWidgetItem("NOT COMPARED"))

        self.result_model.set_results([])
        self._update_dashboard_summary([])
        if show_popup:
            QMessageBox.information(
                self,
                "Excel Loaded",
                f"Berhasil memuat {len(items)} object dari sheet [{', '.join(target_sheets)}] ({len(schemas)} schema).",
            )

    def _on_open_connections(self) -> None:
        dlg = ConnectionConfigDialog(self._config_repo, self._secret_store, self._conn_manager, self)
        dlg.exec()
        self._reload_env_combos()

    def _on_open_prefixes(self) -> None:
        dlg = PrefixMappingDialog(self._config_repo, self)
        dlg.exec()
        self._prefix_service.set_mappings(self._config_repo.get_prefix_mappings())

    def _on_run_compare(self) -> None:
        if not self._excel_items:
            QMessageBox.warning(self, "Validation", "Silakan load file Excel terlebih dahulu.")
            return
        src_env, src_db = self.cmb_src_env.currentText(), self.cmb_src_db.currentText()
        tgt_env, tgt_db = self.cmb_tgt_env.currentText(), self.cmb_tgt_db.currentText()
        if not src_db or not tgt_db:
            QMessageBox.warning(self, "Validation", "Pilih database Source dan Target terlebih dahulu.")
            return

        self._prefix_service.set_mappings(self._config_repo.get_prefix_mappings())
        self._current_session_id = str(uuid.uuid4())
        self._history_repo.create_session(
            self._current_session_id,
            str(self._excel_path or ""),
            src_env,
            src_db,
            tgt_env,
            tgt_db,
        )

        selected_schema = self.cmb_schema.currentText()
        schema_filter = None if selected_schema == "ALL SCHEMAS" else {selected_schema}

        use_case = RunBatchCompareUseCase(
            oracle_repo=self._oracle_repo,
            history_repo=self._history_repo,
            prefix_service=self._prefix_service,
            extractor_service=self._extractor_service,
            compare_service=self._compare_service,
        )

        self._worker = BatchCompareWorker(
            use_case=use_case,
            session_id=self._current_session_id,
            items=self._excel_items,
            source_env=src_env,
            source_db=src_db,
            target_env=tgt_env,
            target_db=tgt_db,
            selected_schemas=schema_filter,
        )
        self._worker.progress_updated.connect(self._on_worker_progress)
        self._worker.batch_finished.connect(self._on_worker_finished)
        self._worker.batch_failed.connect(self._on_worker_failed)

        self.btn_run.setEnabled(False)
        self.btn_cancel.setEnabled(True)
        self.progress_bar.setValue(0)
        self._worker.start()

    def _on_cancel_compare(self) -> None:
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self.btn_cancel.setEnabled(False)

    def _on_worker_progress(
        self, processed: int, total: int, eta_sec: float, schema_name: str, schema_prog: SchemaProgress
    ) -> None:
        pct = int((processed / total) * 100) if total > 0 else 0
        self.progress_bar.setValue(pct)
        self.lbl_eta.setText(f"ETA: {eta_sec:.1f}s ({pct}%)")

        for row_idx in range(self.tbl_schemas.rowCount()):
            cell = self.tbl_schemas.item(row_idx, 0)
            if cell and cell.text() == schema_name:
                self.tbl_schemas.setItem(row_idx, 2, QTableWidgetItem(schema_prog.status.value))
                break

    def _on_worker_finished(self, results: list[CompareResult]) -> None:
        self.btn_run.setEnabled(True)
        self.btn_cancel.setEnabled(False)
        self.progress_bar.setValue(100)
        self.lbl_eta.setText("ETA: 0.0s (100%)")
        self.result_model.set_results(results)
        self._update_dashboard_summary(results)

    def _on_worker_failed(self, error_msg: str) -> None:
        self.btn_run.setEnabled(True)
        self.btn_cancel.setEnabled(False)
        QMessageBox.critical(self, "Compare Failed", error_msg)

    def _apply_grid_filter(self) -> None:
        self.result_model.set_filter(self.txt_search.text(), self.cmb_status_filter.currentText())

    def _on_result_selected(self) -> None:
        indexes = self.tbl_results.selectionModel().selectedRows()
        if not indexes:
            return
        res = self.result_model.get_row(indexes[0].row())
        if not res:
            return
        self._selected_result = res

        self.cmb_candidate_select.blockSignals(True)
        self.cmb_candidate_select.clear()
        self.cmb_candidate_select.addItems(res.matched_candidates or [res.matched_target_name or "N/A"])
        self.cmb_candidate_select.blockSignals(False)

        self._load_diff_for_result(res, res.matched_target_name)

    def _on_candidate_changed(self, target_name: str) -> None:
        if self._selected_result and target_name and target_name != "N/A":
            self._load_diff_for_result(self._selected_result, target_name)

    def _load_diff_for_result(self, res: CompareResult, target_name: str) -> None:
        src_sql = ""
        tgt_sql = ""
        if res.source_status == LookupStatus.FOUND:
            src_sql = self._extractor_service.get_source(
                res.source_env, res.source_db, res.owner, res.excel_object_name, res.object_type
            )
        if res.target_status == LookupStatus.FOUND and target_name:
            tgt_sql = self._extractor_service.get_source(
                res.target_env, res.target_db, res.owner, target_name, res.object_type
            )

        self.diff_viewer.load_diff(
            f"SOURCE: {res.source_env}.{res.source_db} ({res.owner}.{res.excel_object_name})",
            f"TARGET: {res.target_env}.{res.target_db} ({res.owner}.{target_name or 'NOT FOUND'})",
            src_sql,
            tgt_sql,
        )

    def _update_dashboard_summary(self, results: list[CompareResult]) -> None:
        total = len(results) if results else len(self._excel_items)
        proc = (
            sum(1 for r in results if r.object_type == "PROCEDURE")
            if results
            else sum(1 for i in self._excel_items if i.object_type and i.object_type.value == "PROCEDURE")
        )
        typ = (
            sum(1 for r in results if r.object_type == "TYPE")
            if results
            else sum(1 for i in self._excel_items if i.object_type and i.object_type.value == "TYPE")
        )
        found = sum(1 for r in results if r.target_status == LookupStatus.FOUND)
        not_found = sum(1 for r in results if r.target_status == LookupStatus.NOT_FOUND)
        same = sum(1 for r in results if r.compare_status == CompareStatus.SAME)
        diff = sum(1 for r in results if r.compare_status == CompareStatus.DIFFERENT)
        err = sum(1 for r in results if r.compare_status == CompareStatus.ERROR)

        progress_rows = self._history_repo.get_schema_progress(self._current_session_id)
        total_sch = self.tbl_schemas.rowCount()
        compared_sch = sum(1 for p in progress_rows if p.status.value == "COMPARED")
        pending_sch = max(total_sch - compared_sch, 0)

        self.lbl_summary.setText(
            f"Total: {total} | Proc: {proc} | Type: {typ} | Found: {found} | Not Found: {not_found} | "
            f"Same: {same} | Diff: {diff} | Error: {err} | "
            f"Schemas: {total_sch} (Compared: {compared_sch}, Pending: {pending_sch})"
        )

    def _on_export_single(self) -> None:
        if not self._selected_result:
            return
        folder = QFileDialog.getExistingDirectory(self, "Select Export Directory")
        if not folder:
            return
        res = self._selected_result
        out_dir = Path(folder)
        if res.source_status == LookupStatus.FOUND:
            src_sql = self._extractor_service.get_source(
                res.source_env, res.source_db, res.owner, res.excel_object_name, res.object_type
            )
            self._export_service.export_single_source(out_dir, res.excel_object_name, res.source_env, src_sql)
        if res.target_status == LookupStatus.FOUND and res.matched_target_name:
            tgt_sql = self._extractor_service.get_source(
                res.target_env, res.target_db, res.owner, res.matched_target_name, res.object_type
            )
            self._export_service.export_single_source(out_dir, res.matched_target_name, res.target_env, tgt_sql)
        QMessageBox.information(self, "Export Complete", f"Source SQL diekspor ke {out_dir}")

    def _on_export_batch(self) -> None:
        results = self.result_model.all_results()
        if not results:
            return
        base_dir = Path("export")
        count = 0
        for res in results:
            if res.source_status == LookupStatus.FOUND:
                s_sql = self._extractor_service.get_source(
                    res.source_env, res.source_db, res.owner, res.excel_object_name, res.object_type
                )
                self._export_service.export_batch_item(
                    base_dir, res.source_env, res.owner, res.excel_object_name, s_sql
                )
                count += 1
            if res.target_status == LookupStatus.FOUND and res.matched_target_name:
                t_sql = self._extractor_service.get_source(
                    res.target_env, res.target_db, res.owner, res.matched_target_name, res.object_type
                )
                self._export_service.export_batch_item(
                    base_dir, res.target_env, res.owner, res.matched_target_name, t_sql
                )
                count += 1
        QMessageBox.information(self, "Batch Export", f"Berhasil mengekspor {count} file SQL ke folder '{base_dir.resolve()}'.")

    def _on_export_compare_report(self) -> None:
        if not self._selected_result:
            return
        res = self._selected_result
        file_str, selected_filter = QFileDialog.getSaveFileName(
            self,
            "Export Compare Result",
            f"{res.excel_object_name}_COMPARE.sql",
            "Combined SQL (*.sql);;Unified Diff (*.diff)",
        )
        if not file_str:
            return
        src_sql = (
            self._extractor_service.get_source(
                res.source_env, res.source_db, res.owner, res.excel_object_name, res.object_type
            )
            if res.source_status == LookupStatus.FOUND
            else ""
        )
        tgt_sql = (
            self._extractor_service.get_source(
                res.target_env, res.target_db, res.owner, res.matched_target_name, res.object_type
            )
            if res.target_status == LookupStatus.FOUND and res.matched_target_name
            else ""
        )
        out_path = Path(file_str)
        if "Unified Diff" in selected_filter or out_path.suffix.lower() == ".diff":
            self._export_service.export_unified_diff(out_path, res, src_sql, tgt_sql)
        else:
            self._export_service.export_compare_sql(out_path, res, src_sql, tgt_sql)
        QMessageBox.information(self, "Export Complete", f"Laporan compare tersimpan di {out_path}")

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(2000)
        self._conn_manager.close_all()
        super().closeEvent(event)
