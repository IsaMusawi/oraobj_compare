from __future__ import annotations

import inspect
import uuid
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QColor, QFont, QKeySequence, QPalette, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QSplitter,
    QStyle,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ora_compare.application.services.compare_engine_service import CompareEngineService
from ora_compare.application.services.prefix_mapping_service import PrefixMappingService
from ora_compare.application.services.source_extractor_service import SourceExtractorService
from ora_compare.application.services.sql_export_service import SqlExportService, sanitize_type_folder_name
from ora_compare.application.use_cases.run_batch_compare import RunBatchCompareUseCase
from ora_compare.domain.interfaces import (
    IConfigRepository,
    IHistoryRepository,
    IOracleRepository,
    ISecretStore,
)
from ora_compare.domain.models import (
    CompareResult,
    CompareStatus,
    ExcelObjectInput,
    LookupStatus,
    OBJECT_TYPE_EXPORT_ORDER,
    SchemaProgress,
)
from ora_compare.infrastructure.excel.excel_reader import ExcelReaderService
from ora_compare.infrastructure.oracle.connection_manager import OracleConnectionManager
from ora_compare.presentation.models.result_table_model import ResultTableModel
from ora_compare.presentation.widgets.connection_dialog import ConnectionConfigDialog
from ora_compare.presentation.widgets.diff_viewer_widget import SideBySideDiffViewer
from ora_compare.presentation.widgets.local_compare_dialog import LocalCompareDialog
from ora_compare.presentation.widgets.prefix_dialog import PrefixMappingDialog
from ora_compare.presentation.widgets.sheet_select_dialog import ExcelSheetSelectionDialog
from ora_compare.presentation.widgets.source_path_dialog import SourceScriptPathDialog, build_source_at_paths
from ora_compare.presentation.workers.compare_worker import BatchCompareWorker


class ExportByTypeDialog(QDialog):
    """Dialog konfigurasi ekspor SQL berdasarkan OBJECT_TYPE dan pemilihan object spesifik."""

    def __init__(self, results: list[CompareResult], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Export SQL by Object Type")
        self.resize(760, 580)
        self.setMinimumSize(640, 480)

        self._results = list(results)
        self._type_checkboxes: dict[str, QCheckBox] = {}

        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        form = QFormLayout()
        form.setSpacing(8)

        # 1. Direktori Tujuan
        dir_row = QHBoxLayout()
        self.txt_dir = QLineEdit(str(Path("export").resolve()))
        btn_browse = QPushButton("Browse...")
        dir_row.addWidget(self.txt_dir, 1)
        dir_row.addWidget(btn_browse)
        form.addRow("Export Folder:", dir_row)

        # 2. Pilihan Object Type
        available_types = sorted(
            {(r.object_type or "UNKNOWN").strip().upper() for r in self._results},
            key=lambda t: (OBJECT_TYPE_EXPORT_ORDER.get(t, 99), t),
        )
        types_box = QGroupBox("Pilih Object Type yang Akan Diekspor")
        types_lay = QHBoxLayout(types_box)
        for obj_type in available_types:
            chk = QCheckBox(obj_type)
            chk.setChecked(True)
            chk.toggled.connect(self._refresh_object_visibility)
            self._type_checkboxes[obj_type] = chk
            types_lay.addWidget(chk)
        types_lay.addStretch()
        form.addRow(types_box)

        # 3. Side (Source / Target)
        side_row = QHBoxLayout()
        self.chk_include_source = QCheckBox("Export Source")
        self.chk_include_source.setChecked(True)
        self.chk_include_target = QCheckBox("Export Target")
        self.chk_include_target.setChecked(False)
        side_row.addWidget(self.chk_include_source)
        side_row.addWidget(self.chk_include_target)
        side_row.addStretch()
        form.addRow("Side:", side_row)

        # 4. Format Output
        self.rb_folder_per_type = QRadioButton(
            "Folder per Type (<ENV>/<SCHEMA>/<OBJECT_TYPE>/<OBJECT>.sql)"
        )
        self.rb_single_file_per_type = QRadioButton(
            "1 File Gabungan per Type (<ENV>/<SCHEMA>/01_TABLE.sql, 02_TYPE.sql, 03_FUNCTION.sql, ...)"
        )
        self.rb_folder_per_type.setChecked(True)
        form.addRow("Format:", self.rb_folder_per_type)
        form.addRow("", self.rb_single_file_per_type)

        # 5. Filter Status DIFFERENT
        self.chk_only_diff = QCheckBox("Hanya object dengan status DIFFERENT")
        self.chk_only_diff.setChecked(False)
        self.chk_only_diff.toggled.connect(self._refresh_object_visibility)
        form.addRow("Filter:", self.chk_only_diff)

        layout.addLayout(form)

        # 6. Pemilihan Object Spesifik (Default: Tercentang Semua)
        obj_box = QGroupBox("Pilih Object yang Akan Diekspor (Default: Tercentang Semua)")
        obj_lay = QVBoxLayout(obj_box)
        obj_lay.setSpacing(6)

        obj_toolbar = QHBoxLayout()
        self.txt_obj_search = QLineEdit()
        self.txt_obj_search.setClearButtonEnabled(True)
        self.txt_obj_search.setPlaceholderText("Cari nama object atau schema...")

        self.btn_select_all = QPushButton("Select All")
        self.btn_unselect_all = QPushButton("Unselect All")
        self.lbl_selected_count = QLabel()
        self.lbl_selected_count.setStyleSheet("font-weight: 600; padding: 2px 6px;")

        obj_toolbar.addWidget(self.txt_obj_search, 1)
        obj_toolbar.addWidget(self.btn_select_all)
        obj_toolbar.addWidget(self.btn_unselect_all)
        obj_toolbar.addWidget(self.lbl_selected_count)
        obj_lay.addLayout(obj_toolbar)

        self.tbl_objects = QTableWidget(len(self._results), 5)
        self.tbl_objects.setHorizontalHeaderLabels(["✓", "OWNER", "OBJECT NAME", "TYPE", "STATUS"])
        self.tbl_objects.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_objects.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_objects.verticalHeader().setVisible(False)

        header = self.tbl_objects.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)

        self._populate_object_table()
        obj_lay.addWidget(self.tbl_objects, 1)
        layout.addWidget(obj_box, 1)

        # 7. Tombol Aksi Dialog
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_ok = QPushButton("Export Now")
        btn_ok.setStyleSheet(
            "font-weight: bold; background-color: #2563EB; color: white; padding: 6px 16px; border-radius: 5px;"
        )
        btn_cancel = QPushButton("Cancel")
        btn_row.addWidget(btn_ok)
        btn_row.addWidget(btn_cancel)
        layout.addLayout(btn_row)

        # Signals
        btn_browse.clicked.connect(self._on_browse)
        self.txt_obj_search.textChanged.connect(self._refresh_object_visibility)
        self.btn_select_all.clicked.connect(lambda: self._set_visible_checked(True))
        self.btn_unselect_all.clicked.connect(lambda: self._set_visible_checked(False))
        self.tbl_objects.itemChanged.connect(self._on_table_item_changed)
        btn_ok.clicked.connect(self._on_accept)
        btn_cancel.clicked.connect(self.reject)

        self._refresh_object_visibility()

    def _populate_object_table(self) -> None:
        self.tbl_objects.blockSignals(True)
        status_styles = {
            CompareStatus.SAME: (QColor("#DCFCE7"), QColor("#065F46")),
            CompareStatus.DIFFERENT: (QColor("#FEF3C7"), QColor("#92400E")),
            CompareStatus.NOT_FOUND: (QColor("#FEE2E2"), QColor("#991B1B")),
            CompareStatus.ERROR: (QColor("#FECACA"), QColor("#7F1D1D")),
        }
        bold_font = QFont()
        bold_font.setBold(True)

        for row_idx, res in enumerate(self._results):
            chk_item = QTableWidgetItem()
            chk_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            chk_item.setCheckState(Qt.CheckState.Checked)
            chk_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

            obj_display = (
                f"{res.excel_object_name} -> {res.matched_target_name}"
                if res.matched_target_name and res.matched_target_name != res.excel_object_name
                else res.excel_object_name
            )
            owner_item = QTableWidgetItem(res.owner)
            name_item = QTableWidgetItem(obj_display)
            type_item = QTableWidgetItem((res.object_type or "UNKNOWN").strip().upper())
            status_item = QTableWidgetItem(res.compare_status.value)
            status_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            status_item.setFont(bold_font)

            if res.compare_status in status_styles:
                bg, fg = status_styles[res.compare_status]
                status_item.setBackground(bg)
                status_item.setForeground(fg)

            self.tbl_objects.setItem(row_idx, 0, chk_item)
            self.tbl_objects.setItem(row_idx, 1, owner_item)
            self.tbl_objects.setItem(row_idx, 2, name_item)
            self.tbl_objects.setItem(row_idx, 3, type_item)
            self.tbl_objects.setItem(row_idx, 4, status_item)

        self.tbl_objects.blockSignals(False)

    def _matches_active_filters(self, res: CompareResult) -> bool:
        obj_type = (res.object_type or "UNKNOWN").strip().upper()
        if obj_type not in self.selected_types():
            return False
        if self.chk_only_diff.isChecked() and res.compare_status != CompareStatus.DIFFERENT:
            return False
        return True

    def _refresh_object_visibility(self) -> None:
        search_txt = self.txt_obj_search.text().strip().upper()
        for row_idx, res in enumerate(self._results):
            visible = self._matches_active_filters(res)
            if visible and search_txt:
                target_name = (res.matched_target_name or "").upper()
                if (
                    search_txt not in res.excel_object_name.upper()
                    and search_txt not in target_name
                    and search_txt not in res.owner.upper()
                ):
                    visible = False
            self.tbl_objects.setRowHidden(row_idx, not visible)
        self._update_selected_counter()

    def _set_visible_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.tbl_objects.blockSignals(True)
        for row_idx in range(self.tbl_objects.rowCount()):
            if not self.tbl_objects.isRowHidden(row_idx):
                item = self.tbl_objects.item(row_idx, 0)
                if item is not None:
                    item.setCheckState(state)
        self.tbl_objects.blockSignals(False)
        self._update_selected_counter()

    def _on_table_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() == 0:
            self._update_selected_counter()

    def _update_selected_counter(self) -> None:
        eligible_total = 0
        eligible_checked = 0
        for row_idx, res in enumerate(self._results):
            if not self._matches_active_filters(res):
                continue
            eligible_total += 1
            chk_item = self.tbl_objects.item(row_idx, 0)
            if chk_item is not None and chk_item.checkState() == Qt.CheckState.Checked:
                eligible_checked += 1
        self.lbl_selected_count.setText(f"Terpilih: {eligible_checked} / {eligible_total} object")

    def _on_browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Export Directory", self.txt_dir.text())
        if folder:
            self.txt_dir.setText(folder)

    def _on_accept(self) -> None:
        if not self.selected_types():
            QMessageBox.warning(self, "Validation", "Pilih minimal satu Object Type.")
            return
        if not self.chk_include_source.isChecked() and not self.chk_include_target.isChecked():
            QMessageBox.warning(self, "Validation", "Pilih minimal Source atau Target.")
            return
        if not self.selected_results():
            QMessageBox.warning(self, "Validation", "Pilih minimal satu object untuk diekspor.")
            return
        self.accept()

    def selected_types(self) -> set[str]:
        return {t for t, chk in self._type_checkboxes.items() if chk.isChecked()}

    def selected_results(self) -> list[CompareResult]:
        chosen: list[CompareResult] = []
        for row_idx, res in enumerate(self._results):
            if not self._matches_active_filters(res):
                continue
            chk_item = self.tbl_objects.item(row_idx, 0)
            if chk_item is not None and chk_item.checkState() == Qt.CheckState.Checked:
                chosen.append(res)
        return chosen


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
        self.setWindowTitle("Oracle Database Object Comparator (Procedure, Function, Type & Table)")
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

        self._settings = QSettings("OraCompare", "OraCompareApp")
        self._group_export_by_type: bool = self._settings.value(
            "export/group_by_type", False, type=bool
        )

        self._excel_path: Optional[Path] = None
        self._available_sheets: list[str] = []
        self._active_sheets: list[str] = []
        self._excel_items: list[ExcelObjectInput] = []
        self._current_session_id: str = str(uuid.uuid4())
        self._worker: Optional[BatchCompareWorker] = None
        self._selected_result: Optional[CompareResult] = None
        self._current_left_sql: str = ""
        self._current_right_sql: str = ""
        self._merged_entries: dict[tuple[str, str, str], dict[str, str]] = {}
        self._local_left_sql_map: dict[tuple[str, str], str] = {}
        self._local_right_sql_map: dict[tuple[str, str], str] = {}

        self._setup_ui()
        self._reload_env_combos()

    def _is_dark_theme(self) -> bool:
        return self.palette().color(QPalette.ColorRole.Window).lightness() < 128

    def _make_vsep(self) -> QFrame:
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.VLine)
        sep.setFrameShadow(QFrame.Shadow.Sunken)
        return sep

    def _apply_modern_stylesheet(self) -> None:
        is_dark = self._is_dark_theme()
        if is_dark:
            self.setStyleSheet(
                """
                QFrame#ToolbarCard {
                    background-color: #1E2430;
                    border: 1px solid #2E3748;
                    border-radius: 8px;
                }
                QLabel#SectionCaption {
                    color: #94A3B8;
                    font-size: 11px;
                    font-weight: 600;
                }
                QPushButton {
                    background-color: #283142;
                    color: #E2E8F0;
                    border: 1px solid #3B465E;
                    border-radius: 6px;
                    padding: 5px 11px;
                    font-size: 12px;
                }
                QPushButton:hover {
                    background-color: #334155;
                    border-color: #60A5FA;
                }
                QPushButton:pressed {
                    background-color: #1E293B;
                }
                QPushButton:disabled {
                    background-color: #1A202C;
                    color: #64748B;
                    border-color: #283142;
                }
                QComboBox, QLineEdit {
                    background-color: #161B24;
                    color: #F1F5F9;
                    border: 1px solid #334155;
                    border-radius: 6px;
                    padding: 4px 8px;
                    min-height: 22px;
                }
                QComboBox:focus, QLineEdit:focus {
                    border-color: #3B82F6;
                }
                QHeaderView::section {
                    background-color: #1E2430;
                    color: #CBD5E1;
                    border: none;
                    border-bottom: 1px solid #334155;
                    border-right: 1px solid #283142;
                    padding: 6px 8px;
                    font-weight: bold;
                }
                QProgressBar {
                    background-color: #1E2430;
                    border: 1px solid #334155;
                    border-radius: 5px;
                    text-align: center;
                    font-size: 11px;
                    max-height: 16px;
                }
                QProgressBar::chunk {
                    background-color: #3B82F6;
                    border-radius: 4px;
                }
                """
            )
        else:
            self.setStyleSheet(
                """
                QFrame#ToolbarCard {
                    background-color: #F8FAFC;
                    border: 1px solid #E2E8F0;
                    border-radius: 8px;
                }
                QLabel#SectionCaption {
                    color: #64748B;
                    font-size: 11px;
                    font-weight: 600;
                }
                QPushButton {
                    background-color: #FFFFFF;
                    color: #1E293B;
                    border: 1px solid #CBD5E1;
                    border-radius: 6px;
                    padding: 5px 11px;
                    font-size: 12px;
                }
                QPushButton:hover {
                    background-color: #F1F5F9;
                    border-color: #3B82F6;
                }
                QPushButton:pressed {
                    background-color: #E2E8F0;
                }
                QPushButton:disabled {
                    background-color: #F1F5F9;
                    color: #94A3B8;
                    border-color: #E2E8F0;
                }
                QComboBox, QLineEdit {
                    background-color: #FFFFFF;
                    color: #0F172A;
                    border: 1px solid #CBD5E1;
                    border-radius: 6px;
                    padding: 4px 8px;
                    min-height: 22px;
                }
                QComboBox:focus, QLineEdit:focus {
                    border-color: #2563EB;
                }
                QHeaderView::section {
                    background-color: #F1F5F9;
                    color: #334155;
                    border: none;
                    border-bottom: 1px solid #CBD5E1;
                    border-right: 1px solid #E2E8F0;
                    padding: 6px 8px;
                    font-weight: bold;
                }
                QProgressBar {
                    background-color: #E2E8F0;
                    border: none;
                    border-radius: 5px;
                    text-align: center;
                    font-size: 11px;
                    max-height: 16px;
                }
                QProgressBar::chunk {
                    background-color: #2563EB;
                    border-radius: 5px;
                }
                """
            )

    def _make_badge_label(self, text: str, bg_hex: str, fg_hex: str, border_hex: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet(
            f"background-color: {bg_hex}; color: {fg_hex}; border: 1px solid {border_hex}; "
            "border-radius: 5px; padding: 3px 8px; font-size: 11px; font-weight: 600;"
        )
        return lbl

    def _setup_ui(self) -> None:
        self._apply_modern_stylesheet()
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(10, 8, 10, 8)
        main_layout.setSpacing(8)

        is_dark = self._is_dark_theme()
        style = self.style()

        # =====================================================================
        # BARIS 1: WORKSPACE ACTIONS (INPUT, CONFIG, EXPORT & MERGING)
        # =====================================================================
        top_card = QFrame()
        top_card.setObjectName("ToolbarCard")
        top_row = QHBoxLayout(top_card)
        top_row.setContentsMargins(10, 7, 10, 7)
        top_row.setSpacing(6)

        # Input & Source
        self.btn_load_excel = QPushButton("Load Excel")
        self.btn_load_excel.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_DialogOpenButton))
        self.btn_load_excel.setToolTip("Muat daftar object Oracle dari file Excel (.xlsx) [Ctrl+O]")

        self.btn_select_sheets = QPushButton("Select Sheets")
        self.btn_select_sheets.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_FileDialogDetailedView))
        self.btn_select_sheets.setToolTip("Pilih sheet aktif dari workbook Excel yang sedang dimuat")
        self.btn_select_sheets.setEnabled(False)

        self.btn_compare_local = QPushButton("Compare Local")
        self.btn_compare_local.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_FileDialogContentsView))
        self.btn_compare_local.setToolTip(
            "Bandingkan file .sql lokal (Source) terhadap Target DB atau folder/file lokal lainnya"
        )

        # Configuration
        self.btn_conn_cfg = QPushButton("Connections")
        self.btn_conn_cfg.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_DriveNetIcon))
        self.btn_conn_cfg.setToolTip("Atur koneksi database Oracle (Read-Only) untuk environment DEV, SIT, UAT, dan PROD")

        self.btn_prefix_cfg = QPushButton("Prefix Mapping")
        self.btn_prefix_cfg.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_BrowserReload))
        self.btn_prefix_cfg.setToolTip("Kelola aturan pemetaan suffix/prefix nama object antara Source dan Target")

        # Export & Merging (Save Merging hanya menyimpan sisi Source)
        self.btn_save_merging = QPushButton("Save Merging")
        self.btn_save_merging.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_DialogSaveButton))
        self.btn_save_merging.setToolTip("Simpan hasil merging SQL sisi Source ke folder export/ [Ctrl+S]")
        if is_dark:
            self.btn_save_merging.setStyleSheet(
                "font-weight: bold; background-color: #065F46; color: #ECFDF5; "
                "border: 1px solid #10B981; padding: 5px 12px; border-radius: 6px;"
            )
        else:
            self.btn_save_merging.setStyleSheet(
                "font-weight: bold; background-color: #DCFCE7; color: #065F46; "
                "border: 1px solid #16A34A; padding: 5px 12px; border-radius: 6px;"
            )

        self.btn_export_by_type = QPushButton("Export by Type...")
        self.btn_export_by_type.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_FileDialogListView))
        self.btn_export_by_type.setToolTip(
            "Pilih object dan OBJECT_TYPE (TABLE, TYPE, FUNCTION, PROCEDURE) yang akan diekspor"
        )

        self.btn_source_paths = QPushButton("Source @Paths")
        self.btn_source_paths.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_FileLinkIcon))
        self.btn_source_paths.setToolTip("Generate, pilih checklist, dan salin daftar @path\\file.sql untuk SQL*Plus / SQLcl")

        self.btn_export_diff = QPushButton("Export Report")
        self.btn_export_diff.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_FileDialogInfoView))
        self.btn_export_diff.setToolTip("Ekspor hasil perbandingan object terpilih ke file Combined SQL (.sql) atau Unified Diff (.diff)")

        self.chk_group_by_type = QCheckBox("Group by Type")
        self.chk_group_by_type.setChecked(self._group_export_by_type)
        self.chk_group_by_type.setToolTip(
            "Kelompokkan hasil Save Merging ke subfolder <ENV>/<SCHEMA>/<OBJECT_TYPE>/"
        )

        top_row.addWidget(self.btn_load_excel)
        top_row.addWidget(self.btn_select_sheets)
        top_row.addWidget(self.btn_compare_local)
        top_row.addWidget(self._make_vsep())
        top_row.addWidget(self.btn_conn_cfg)
        top_row.addWidget(self.btn_prefix_cfg)
        top_row.addStretch()
        top_row.addWidget(self.btn_save_merging)
        top_row.addWidget(self.btn_export_by_type)
        top_row.addWidget(self.btn_source_paths)
        top_row.addWidget(self.btn_export_diff)
        top_row.addWidget(self.chk_group_by_type)

        main_layout.addWidget(top_card)

        # =====================================================================
        # BARIS 2: COMPARE EXECUTION PIPELINE BAR
        # =====================================================================
        exec_card = QFrame()
        exec_card.setObjectName("ToolbarCard")
        lay_exec = QHBoxLayout(exec_card)
        lay_exec.setContentsMargins(10, 7, 10, 7)
        lay_exec.setSpacing(8)

        self.cmb_src_env = QComboBox()
        self.cmb_src_env.setMinimumWidth(75)
        self.cmb_src_env.setToolTip("Environment Source (objek yang berubah / akan diselaraskan)")
        self.cmb_src_db = QComboBox()
        self.cmb_src_db.setMinimumWidth(115)

        self.cmb_tgt_env = QComboBox()
        self.cmb_tgt_env.setMinimumWidth(75)
        self.cmb_tgt_env.setToolTip("Environment Target (referensi read-only pembanding)")
        self.cmb_tgt_db = QComboBox()
        self.cmb_tgt_db.setMinimumWidth(115)

        self.cmb_sheet = QComboBox()
        self.cmb_sheet.setMinimumWidth(180)
        self.cmb_sheet.setMaximumWidth(260)
        self.cmb_sheet.addItem("NO EXCEL LOADED")

        self.cmb_schema = QComboBox()
        self.cmb_schema.setMinimumWidth(135)
        self.cmb_schema.addItem("ALL SCHEMAS")

        self.btn_run = QPushButton("Run Compare")
        self.btn_run.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_MediaPlay))
        self.btn_run.setMinimumWidth(125)
        self.btn_run.setToolTip("Mulai proses perbandingan batch antara Source dan Target DB [F5]")
        self.btn_run.setStyleSheet(
            "font-weight: bold; background-color: #2563EB; color: white; "
            "border: 1px solid #3B82F6; padding: 6px 16px; border-radius: 6px;"
        )

        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_MediaStop))
        self.btn_cancel.setMinimumWidth(82)
        self.btn_cancel.setToolTip("Hentikan proses compare yang sedang berjalan")
        self.btn_cancel.setEnabled(False)

        lbl_src = QLabel("Source:")
        lbl_src.setObjectName("SectionCaption")
        lbl_tgt = QLabel("Target (Ref):")
        lbl_tgt.setObjectName("SectionCaption")
        lbl_sh = QLabel("Sheet:")
        lbl_sh.setObjectName("SectionCaption")
        lbl_sc = QLabel("Schema:")
        lbl_sc.setObjectName("SectionCaption")

        lay_exec.addWidget(lbl_src)
        lay_exec.addWidget(self.cmb_src_env)
        lay_exec.addWidget(self.cmb_src_db)
        lay_exec.addWidget(QLabel("→"))
        lay_exec.addWidget(lbl_tgt)
        lay_exec.addWidget(self.cmb_tgt_env)
        lay_exec.addWidget(self.cmb_tgt_db)
        lay_exec.addWidget(self._make_vsep())
        lay_exec.addWidget(lbl_sh)
        lay_exec.addWidget(self.cmb_sheet)
        lay_exec.addWidget(lbl_sc)
        lay_exec.addWidget(self.cmb_schema)
        lay_exec.addStretch()
        lay_exec.addWidget(self.btn_run)
        lay_exec.addWidget(self.btn_cancel)

        main_layout.addWidget(exec_card)

        # =====================================================================
        # BARIS 3: KPI SUMMARY BADGES & PROGRESS BAR
        # =====================================================================
        dash_bar = QHBoxLayout()
        dash_bar.setSpacing(6)

        if is_dark:
            self.badge_total = self._make_badge_label(
                "Total: 0  (Proc: 0 · Func: 0 · Type: 0 · Table: 0)", "#1E293B", "#E2E8F0", "#334155"
            )
            self.badge_found = self._make_badge_label(
                "Found: 0 | Not Found: 0", "#1E293B", "#CBD5E1", "#334155"
            )
            self.badge_same = self._make_badge_label("Same: 0", "#064E3B", "#6EE7B7", "#059669")
            self.badge_diff = self._make_badge_label("Diff: 0", "#78350F", "#FDE68A", "#D97706")
            self.badge_error = self._make_badge_label("Error: 0", "#7F1D1D", "#FCA5A5", "#DC2626")
            self.badge_schemas = self._make_badge_label(
                "Schemas: 0 (Compared: 0, Pending: 0)", "#1E293B", "#93C5FD", "#334155"
            )
        else:
            self.badge_total = self._make_badge_label(
                "Total: 0  (Proc: 0 · Func: 0 · Type: 0 · Table: 0)", "#F1F5F9", "#0F172A", "#CBD5E1"
            )
            self.badge_found = self._make_badge_label(
                "Found: 0 | Not Found: 0", "#F8FAFC", "#334155", "#CBD5E1"
            )
            self.badge_same = self._make_badge_label("Same: 0", "#DCFCE7", "#065F46", "#86EFAC")
            self.badge_diff = self._make_badge_label("Diff: 0", "#FEF3C7", "#92400E", "#FCD34D")
            self.badge_error = self._make_badge_label("Error: 0", "#FEE2E2", "#991B1B", "#FCA5A5")
            self.badge_schemas = self._make_badge_label(
                "Schemas: 0 (Compared: 0, Pending: 0)", "#EFF6FF", "#1E40AF", "#BFDBFE"
            )

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setMinimumWidth(160)
        self.progress_bar.setMaximumWidth(240)
        self.lbl_eta = QLabel("ETA: --")
        self.lbl_eta.setObjectName("SectionCaption")

        dash_bar.addWidget(self.badge_total)
        dash_bar.addWidget(self.badge_found)
        dash_bar.addWidget(self.badge_same)
        dash_bar.addWidget(self.badge_diff)
        dash_bar.addWidget(self.badge_error)
        dash_bar.addWidget(self.badge_schemas)
        dash_bar.addStretch()
        dash_bar.addWidget(self.progress_bar)
        dash_bar.addWidget(self.lbl_eta)
        main_layout.addLayout(dash_bar)

        # =====================================================================
        # MAIN CONTENT SPLITTER (SCHEMA + GRID + DIFF VIEWER)
        # =====================================================================
        upper_splitter = QSplitter(Qt.Orientation.Horizontal)

        self.tbl_schemas = QTableWidget(0, 3)
        self.tbl_schemas.setHorizontalHeaderLabels(["SCHEMA", "OBJECTS", "STATUS"])
        self.tbl_schemas.horizontalHeader().setStretchLastSection(True)
        upper_splitter.addWidget(self.tbl_schemas)

        right_grid_panel = QWidget()
        grid_layout = QVBoxLayout(right_grid_panel)
        grid_layout.setContentsMargins(0, 0, 0, 0)
        grid_layout.setSpacing(6)

        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(6)
        self.txt_search = QLineEdit()
        self.txt_search.setClearButtonEnabled(True)
        self.txt_search.setPlaceholderText("Search object name or schema...")

        self.cmb_type_filter = QComboBox()
        self.cmb_type_filter.addItems(["ALL TYPES", "PROCEDURE", "FUNCTION", "TYPE", "TABLE"])

        self.cmb_status_filter = QComboBox()
        self.cmb_status_filter.addItems(["ALL STATUS", "DIFFERENT", "SAME", "NOT FOUND", "N/A", "ERROR"])

        self.cmb_candidate_select = QComboBox()
        self.cmb_candidate_select.setMinimumWidth(230)

        lbl_cand = QLabel("Target Candidate:")
        lbl_cand.setObjectName("SectionCaption")

        filter_bar.addWidget(self.txt_search, 1)
        filter_bar.addWidget(self.cmb_type_filter)
        filter_bar.addWidget(self.cmb_status_filter)
        filter_bar.addWidget(lbl_cand)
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
        upper_splitter.setSizes([310, 1110])

        vertical_splitter = QSplitter(Qt.Orientation.Vertical)
        vertical_splitter.addWidget(upper_splitter)
        self.diff_viewer = SideBySideDiffViewer(self._compare_service)
        vertical_splitter.addWidget(self.diff_viewer)
        vertical_splitter.setSizes([380, 500])
        main_layout.addWidget(vertical_splitter, 1)

        # =====================================================================
        # SIGNALS & KEYBOARD SHORTCUTS
        # =====================================================================
        self.btn_load_excel.clicked.connect(self._on_load_excel)
        self.btn_select_sheets.clicked.connect(self._on_choose_sheets_dialog)
        self.btn_compare_local.clicked.connect(self._on_open_local_compare)
        self.cmb_sheet.currentIndexChanged.connect(self._on_sheet_combo_changed)
        self.btn_conn_cfg.clicked.connect(self._on_open_connections)
        self.btn_prefix_cfg.clicked.connect(self._on_open_prefixes)
        self.cmb_src_env.currentTextChanged.connect(lambda env: self._populate_db_combo(self.cmb_src_db, env))
        self.cmb_tgt_env.currentTextChanged.connect(lambda env: self._populate_db_combo(self.cmb_tgt_db, env))
        self.btn_run.clicked.connect(self._on_run_compare)
        self.btn_cancel.clicked.connect(self._on_cancel_compare)
        self.txt_search.textChanged.connect(self._apply_grid_filter)
        self.cmb_type_filter.currentTextChanged.connect(self._apply_grid_filter)
        self.cmb_status_filter.currentTextChanged.connect(self._apply_grid_filter)
        self.tbl_results.selectionModel().selectionChanged.connect(self._on_result_selected)
        self.cmb_candidate_select.currentTextChanged.connect(self._on_candidate_changed)
        self.diff_viewer.content_merged.connect(self._on_diff_content_merged)
        self.btn_export_by_type.clicked.connect(self._on_export_by_type)
        self.chk_group_by_type.toggled.connect(self._set_group_export_by_type)
        self.btn_save_merging.clicked.connect(self._on_save_merging)
        self.btn_export_diff.clicked.connect(self._on_export_compare_report)

        self.tbl_results.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tbl_results.customContextMenuRequested.connect(self._on_results_context_menu)
        self.btn_source_paths.clicked.connect(self._on_open_source_paths)

        QShortcut(QKeySequence("Ctrl+O"), self, activated=self._on_load_excel)
        QShortcut(QKeySequence("F5"), self, activated=self._on_run_compare)
        QShortcut(QKeySequence("Ctrl+S"), self, activated=self._on_save_merging)

    def _set_group_export_by_type(self, enabled: bool) -> None:
        self._group_export_by_type = enabled
        self._settings.setValue("export/group_by_type", enabled)

    def _planned_batch_path(
        self,
        base_dir: Path,
        env_name: str,
        owner: str,
        object_name: str,
        object_type: str,
        group_by_type: bool,
    ) -> Path:
        folder = base_dir / env_name.upper() / owner.upper()
        if group_by_type and object_type.strip():
            folder = folder / sanitize_type_folder_name(object_type)
        return folder / f"{object_name.upper()}.sql"

    def _confirm_overwrite_files(
        self,
        title: str,
        target_paths: list[Path],
    ) -> bool:
        existing: list[Path] = []
        seen: set[Path] = set()
        for p in target_paths:
            resolved = p.resolve()
            if resolved not in seen and p.exists():
                seen.add(resolved)
                existing.append(p)

        if not existing:
            return True

        max_preview = 15
        preview_lines = [f"• {p}" for p in existing[:max_preview]]
        if len(existing) > max_preview:
            preview_lines.append(f"... dan {len(existing) - max_preview} file lainnya.")

        msg_box = QMessageBox(self)
        msg_box.setIcon(QMessageBox.Icon.Warning)
        msg_box.setWindowTitle(title)
        msg_box.setText(
            f"Ditemukan {len(existing)} file yang sudah ada dan akan di-replace.\n"
            "Apakah Anda yakin ingin menimpa file tersebut?"
        )
        msg_box.setInformativeText("\n".join(preview_lines))
        btn_replace = msg_box.addButton("Replace", QMessageBox.ButtonRole.AcceptRole)
        btn_cancel = msg_box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        msg_box.setDefaultButton(btn_cancel)

        msg_box.exec()
        return msg_box.clickedButton() == btn_replace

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

    def _populate_sheet_combo(self, chosen_sheets: list[str]) -> None:
        self.cmb_sheet.blockSignals(True)
        self.cmb_sheet.clear()
        if len(chosen_sheets) > 1:
            summary_label = f"{len(chosen_sheets)} Sheets Selected"
            self.cmb_sheet.addItem(summary_label, chosen_sheets)
            self.cmb_sheet.setItemData(0, ", ".join(chosen_sheets), Qt.ItemDataRole.ToolTipRole)
        for s in self._available_sheets:
            self.cmb_sheet.addItem(s, [s])
            idx = self.cmb_sheet.count() - 1
            self.cmb_sheet.setItemData(idx, s, Qt.ItemDataRole.ToolTipRole)
        if len(chosen_sheets) == 1:
            idx = self.cmb_sheet.findText(chosen_sheets[0])
            if idx >= 0:
                self.cmb_sheet.setCurrentIndex(idx)
        self.cmb_sheet.setToolTip(", ".join(chosen_sheets))
        self.cmb_sheet.blockSignals(False)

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
            self._populate_sheet_combo(chosen_sheets)
            self._load_items_from_sheets(chosen_sheets, show_popup=True)
        except Exception as exc:
            QMessageBox.critical(self, "Excel Error", str(exc))

    def _on_choose_sheets_dialog(self) -> None:
        if not self._excel_path or not self._available_sheets:
            return
        dlg = ExcelSheetSelectionDialog(self._available_sheets, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            chosen = dlg.selected_sheets()
            self._populate_sheet_combo(chosen)
            self._load_items_from_sheets(chosen, show_popup=True)

    def _on_sheet_combo_changed(self, index: int) -> None:
        if index < 0 or not self._excel_path:
            return
        sheets_data = self.cmb_sheet.itemData(index)
        if isinstance(sheets_data, list) and sheets_data:
            self.cmb_sheet.setToolTip(", ".join(sheets_data))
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
        self._merged_entries.clear()
        self._local_left_sql_map.clear()
        self._local_right_sql_map.clear()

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

    def _on_open_local_compare(self) -> None:
        self._prefix_service.set_mappings(self._config_repo.get_prefix_mappings())
        dlg = LocalCompareDialog(
            config_repo=self._config_repo,
            prefix_service=self._prefix_service,
            extractor_service=self._extractor_service,
            compare_service=self._compare_service,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        results = dlg.compare_results
        self._merged_entries.clear()
        self._local_left_sql_map = dict(dlg.left_sql_map)
        self._local_right_sql_map = dict(dlg.right_sql_map)
        self._selected_result = None

        schemas = sorted({r.owner for r in results})
        self.tbl_schemas.setRowCount(len(schemas))
        for idx, sch in enumerate(schemas):
            cnt = sum(1 for r in results if r.owner == sch)
            self.tbl_schemas.setItem(idx, 0, QTableWidgetItem(sch))
            self.tbl_schemas.setItem(idx, 1, QTableWidgetItem(str(cnt)))
            self.tbl_schemas.setItem(idx, 2, QTableWidgetItem("COMPARED"))

        self.result_model.set_results(results)
        self._update_dashboard_summary(results)
        if results:
            self.tbl_results.selectRow(0)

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

        self._merged_entries.clear()
        self._local_left_sql_map.clear()
        self._local_right_sql_map.clear()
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
        self.lbl_eta.setText(f"ETA: {eta_sec:.1f}s")

        for row_idx in range(self.tbl_schemas.rowCount()):
            cell = self.tbl_schemas.item(row_idx, 0)
            if cell and cell.text() == schema_name:
                self.tbl_schemas.setItem(row_idx, 2, QTableWidgetItem(schema_prog.status.value))
                break

    def _on_worker_finished(self, results: list[CompareResult]) -> None:
        self.btn_run.setEnabled(True)
        self.btn_cancel.setEnabled(False)
        self.progress_bar.setValue(100)
        self.lbl_eta.setText("Done")
        self.result_model.set_results(results)
        self._update_dashboard_summary(results)

    def _on_worker_failed(self, error_msg: str) -> None:
        self.btn_run.setEnabled(True)
        self.btn_cancel.setEnabled(False)
        QMessageBox.critical(self, "Compare Failed", error_msg)

    def _apply_grid_filter(self) -> None:
        search_txt = self.txt_search.text().strip()
        type_val = self.cmb_type_filter.currentText()
        status_raw = self.cmb_status_filter.currentText()
        status_val = "ALL" if status_raw == "ALL STATUS" else status_raw

        params = inspect.signature(self.result_model.set_filter).parameters
        if len(params) >= 3:
            self.result_model.set_filter(search_txt, status_val, type_val)  # type: ignore[call-arg]
        else:
            effective_search = search_txt or ("" if type_val == "ALL TYPES" else type_val)
            self.result_model.set_filter(effective_search, status_val)

    def _active_target_name(self, res: CompareResult) -> str:
        selected_cand = self.cmb_candidate_select.currentText().strip()
        if selected_cand and selected_cand != "N/A":
            return selected_cand
        return res.matched_target_name or res.excel_object_name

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

    def _on_diff_content_merged(self, new_left_sql: str, new_right_sql: str) -> None:
        self._current_left_sql = new_left_sql
        self._current_right_sql = new_right_sql
        if self._selected_result:
            res = self._selected_result
            target_name = self._active_target_name(res)
            key = (res.owner, res.excel_object_name, target_name)
            self._merged_entries[key] = {
                "source_env": res.source_env,
                "target_env": res.target_env,
                "owner": res.owner,
                "object_type": res.object_type,
                "source_object_name": res.excel_object_name,
                "target_object_name": target_name,
                "left_sql": new_left_sql,
                "right_sql": new_right_sql,
            }

    def _load_diff_for_result(self, res: CompareResult, target_name: Optional[str]) -> None:
        resolved_target = target_name or res.excel_object_name
        key = (res.owner, res.excel_object_name, resolved_target)
        cached_merge = self._merged_entries.get(key)

        if cached_merge is not None:
            src_sql = cached_merge["left_sql"]
            tgt_sql = cached_merge["right_sql"]
        else:
            src_sql = ""
            tgt_sql = ""
            if res.source_status == LookupStatus.FOUND:
                local_left = self._local_left_sql_map.get((res.owner, res.excel_object_name))
                if local_left is not None:
                    src_sql = local_left
                else:
                    src_sql = self._extractor_service.get_source(
                        res.source_env, res.source_db, res.owner, res.excel_object_name, res.object_type
                    )
            if res.target_status == LookupStatus.FOUND and target_name:
                local_right = self._local_right_sql_map.get((res.owner, target_name))
                if local_right is not None:
                    tgt_sql = local_right
                else:
                    tgt_sql = self._extractor_service.get_source(
                        res.target_env, res.target_db, res.owner, target_name, res.object_type
                    )

        self._current_left_sql = src_sql
        self._current_right_sql = tgt_sql

        self.diff_viewer.load_diff(
            f"SOURCE (WORKING): {res.source_env}.{res.source_db} ({res.owner}.{res.excel_object_name})",
            f"TARGET (READ-ONLY): {res.target_env}.{res.target_db} ({res.owner}.{target_name or 'NOT FOUND'})",
            src_sql,
            tgt_sql,
        )

    def _update_dashboard_summary(self, results: list[CompareResult]) -> None:
        total = len(results) if results else len(self._excel_items)

        def _count_type(type_name: str) -> int:
            if results:
                return sum(1 for r in results if (r.object_type or "").upper() == type_name)
            return sum(1 for i in self._excel_items if i.object_type and i.object_type.value == type_name)

        proc = _count_type("PROCEDURE")
        func = _count_type("FUNCTION")
        typ = _count_type("TYPE")
        tbl = _count_type("TABLE")

        found = sum(1 for r in results if r.target_status == LookupStatus.FOUND)
        not_found = sum(1 for r in results if r.target_status == LookupStatus.NOT_FOUND)
        same = sum(1 for r in results if r.compare_status == CompareStatus.SAME)
        diff = sum(1 for r in results if r.compare_status == CompareStatus.DIFFERENT)
        err = sum(1 for r in results if r.compare_status == CompareStatus.ERROR)

        progress_rows = self._history_repo.get_schema_progress(self._current_session_id)
        total_sch = self.tbl_schemas.rowCount()
        compared_sch = sum(1 for p in progress_rows if p.status.value == "COMPARED")
        if compared_sch == 0 and results and total_sch > 0:
            compared_sch = total_sch
        pending_sch = max(total_sch - compared_sch, 0)

        self.badge_total.setText(f"Total: {total}  (Proc: {proc} · Func: {func} · Type: {typ} · Table: {tbl})")
        self.badge_found.setText(f"Found: {found} | Not Found: {not_found}")
        self.badge_same.setText(f"Same: {same}")
        self.badge_diff.setText(f"Diff: {diff}")
        self.badge_error.setText(f"Error: {err}")
        self.badge_schemas.setText(f"Schemas: {total_sch} (Compared: {compared_sch}, Pending: {pending_sch})")

    def _on_export_by_type(self) -> None:
        results = self.result_model.all_results()
        if not results:
            QMessageBox.warning(self, "Validation", "Jalankan compare terlebih dahulu.")
            return

        dlg = ExportByTypeDialog(results, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        target_results = dlg.selected_results()
        if not target_results:
            QMessageBox.information(self, "Export by Type", "Tidak ada object yang dipilih untuk diekspor.")
            return

        out_dir = Path(dlg.txt_dir.text().strip() or "export")
        exported_files = self._export_service.export_grouped_by_type(
            base_export_dir=out_dir,
            results=target_results,
            fetch_source_sql=self._fetch_source_sql_for_result,
            fetch_target_sql=self._fetch_target_sql_for_result,
            allowed_types=dlg.selected_types(),
            include_source=dlg.chk_include_source.isChecked(),
            include_target=dlg.chk_include_target.isChecked(),
            consolidate_per_type=dlg.rb_single_file_per_type.isChecked(),
            include_env_schema_subfolders=True,
        )
        QMessageBox.information(
            self,
            "Export by Type Complete",
            f"Berhasil mengekspor {len(target_results)} object ({len(exported_files)} file) ke '{out_dir.resolve()}'.",
        )

    def _on_save_merging(self) -> None:
        self.diff_viewer.commit_pending_manual_edits()

        base_dir = Path("export")
        group_by_type = self._group_export_by_type
        items_to_save: list[tuple[str, str, str, str, str]] = []

        # Simpan eksklusif sisi Source (Target bersifat read-only reference)
        if self._merged_entries:
            for entry in self._merged_entries.values():
                obj_type = entry.get("object_type", "")
                if entry["left_sql"].strip():
                    items_to_save.append(
                        (
                            entry["source_env"],
                            entry["owner"],
                            entry["source_object_name"],
                            entry["left_sql"],
                            obj_type,
                        )
                    )
        elif self._selected_result:
            res = self._selected_result
            if self._current_left_sql.strip():
                items_to_save.append(
                    (
                        res.source_env,
                        res.owner,
                        res.excel_object_name,
                        self._current_left_sql,
                        res.object_type,
                    )
                )
        else:
            QMessageBox.warning(self, "Validation", "Pilih atau lakukan merge pada object terlebih dahulu.")
            return

        if not items_to_save:
            QMessageBox.warning(self, "Validation", "Tidak ada konten SQL Source untuk disimpan.")
            return

        planned_paths = [
            self._planned_batch_path(base_dir, env, owner, obj_name, obj_type, group_by_type)
            for env, owner, obj_name, _sql, obj_type in items_to_save
        ]

        if not self._confirm_overwrite_files(
            "Konfirmasi Replace - Save Merging",
            planned_paths,
        ):
            return

        count = 0
        for env, owner, obj_name, sql_text, obj_type in items_to_save:
            self._export_service.export_batch_item(
                base_dir,
                env,
                owner,
                obj_name,
                sql_text,
                object_type=obj_type,
                group_by_type=group_by_type,
            )
            count += 1

        QMessageBox.information(
            self,
            "Save Merging",
            f"Berhasil menyimpan {count} file SQL Source hasil merging ke folder '{base_dir.resolve()}'.",
        )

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
        out_path = Path(file_str)
        if "Unified Diff" in selected_filter or out_path.suffix.lower() == ".diff":
            self._export_service.export_unified_diff(
                out_path, res, self._current_left_sql, self._current_right_sql
            )
        else:
            self._export_service.export_compare_sql(
                out_path, res, self._current_left_sql, self._current_right_sql
            )
        QMessageBox.information(self, "Export Complete", f"Laporan compare tersimpan di {out_path}")

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(2000)
        self._conn_manager.close_all()
        super().closeEvent(event)

    def _fetch_source_sql_for_result(self, res: CompareResult) -> str:
        if res.source_status != LookupStatus.FOUND:
            return ""
        for m_val in self._merged_entries.values():
            if (
                m_val["owner"].strip().upper() == res.owner.strip().upper()
                and m_val["source_object_name"].strip().upper() == res.excel_object_name.strip().upper()
            ):
                return m_val["left_sql"]
        local_left = self._local_left_sql_map.get((res.owner, res.excel_object_name))
        if local_left is not None:
            return local_left
        return self._extractor_service.get_source(
            res.source_env, res.source_db, res.owner, res.excel_object_name, res.object_type
        )

    def _fetch_target_sql_for_result(self, res: CompareResult) -> str:
        if res.target_status != LookupStatus.FOUND or not res.matched_target_name:
            return ""
        for m_val in self._merged_entries.values():
            if (
                m_val["owner"].strip().upper() == res.owner.strip().upper()
                and m_val["target_object_name"].strip().upper() == res.matched_target_name.strip().upper()
            ):
                return m_val["right_sql"]
        local_right = self._local_right_sql_map.get((res.owner, res.matched_target_name))
        if local_right is not None:
            return local_right
        return self._extractor_service.get_source(
            res.target_env, res.target_db, res.owner, res.matched_target_name, res.object_type
        )

    def _on_open_source_paths(self) -> None:
        all_res = self.result_model.all_results()
        if not all_res:
            QMessageBox.warning(self, "Validation", "Jalankan compare terlebih dahulu.")
            return

        dlg = SourceScriptPathDialog(
            all_results=all_res,
            filtered_results=self.result_model.filtered_results(),
            selected_result=self._selected_result,
            merged_entries=self._merged_entries,
            fetch_source_sql=self._fetch_source_sql_for_result,
            export_batch_callback=self._export_service.export_batch_item,
            default_group_by_type=self._group_export_by_type,
            parent=self,
        )
        dlg.exec()

    def _on_results_context_menu(self, pos) -> None:
        index = self.tbl_results.indexAt(pos)
        if not index.isValid():
            return
        res = self.result_model.get_row(index.row())
        if not res:
            return

        group_by_type = self._group_export_by_type
        type_seg = f"{sanitize_type_folder_name(res.object_type)}\\" if group_by_type and res.object_type else ""
        menu = QMenu(self)
        act_copy_default = menu.addAction(
            f"Copy Source @Path (export\\{res.source_env}\\{res.owner}\\{type_seg}{res.excel_object_name}.sql)"
        )
        act_copy_default.setEnabled(res.source_status == LookupStatus.FOUND)

        act_open_dialog = menu.addAction("Generate Source @Paths (Custom Folder / Batch)...")

        chosen = menu.exec(self.tbl_results.viewport().mapToGlobal(pos))
        if chosen == act_copy_default:
            lines = build_source_at_paths(
                [res],
                Path("export"),
                use_env_schema_subfolders=True,
                use_type_subfolders=group_by_type,
            )
            if lines and QApplication.clipboard() is not None:
                QApplication.clipboard().setText(lines[0])
        elif chosen == act_open_dialog:
            self._on_open_source_paths()