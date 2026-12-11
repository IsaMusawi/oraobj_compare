from __future__ import annotations

import dataclasses
import re
import threading
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ora_compare.application.services.compare_engine_service import CompareEngineService
from ora_compare.application.services.prefix_mapping_service import PrefixMappingService
from ora_compare.application.services.source_extractor_service import SourceExtractorService
from ora_compare.domain.interfaces import IConfigRepository
from ora_compare.domain.models import CompareResult, CompareStatus, LookupStatus, ObjectType

_KNOWN_TYPE_FOLDERS = {t.value for t in ObjectType} | {
    "TYPE_BODY",
    "PACKAGE",
    "PACKAGE_BODY",
    "VIEW",
    "TRIGGER",
}

_EXPORT_BANNER_RE = re.compile(
    r"^\s*-{5,}\s*\n\s*--\s*New\s+[A-Z0-9_ ]+\s*\n\s*--[^\n]+\n\s*-{5,}\s*\n?",
    re.IGNORECASE,
)
_CREATE_HEADER_RE = re.compile(
    r"^(?P<leading>(?:\s|--[^\n]*\n|/\*[\s\S]*?\*/)*)"
    r"CREATE\s+(?:OR\s+REPLACE\s+)?"
    r"(?P<obj_type>PROCEDURE|FUNCTION|PACKAGE\s+BODY|PACKAGE|TYPE\s+BODY|TYPE)\s+"
    r"(?:(?:\"[^\"]+\"|[A-Za-z0-9_$#]+)\s*\.\s*)?"
    r"(?P<obj_name>\"[^\"]+\"|[A-Za-z0-9_$#]+)",
    re.IGNORECASE,
)
_OBJ_TYPE_DETECT_RE = re.compile(
    r"\bCREATE\s+(?:GLOBAL\s+TEMPORARY\s+|OR\s+REPLACE\s+)?"
    r"(PROCEDURE|FUNCTION|TYPE|TABLE)\b"
    r"|\b(PROCEDURE|FUNCTION|TYPE|TABLE)\s+\"?[A-Z0-9_$#]+\"?",
    re.IGNORECASE,
)


def build_compare_result_safe(**kwargs) -> CompareResult:
    """Membangun CompareResult secara aman mengikuti seluruh field dataclass yang tersedia."""
    valid_fields = {f.name: f for f in dataclasses.fields(CompareResult)}
    init_args = {}
    for name, field_info in valid_fields.items():
        if name in kwargs:
            init_args[name] = kwargs[name]
        elif (
            field_info.default is not dataclasses.MISSING
            or field_info.default_factory is not dataclasses.MISSING
        ):
            continue
        else:
            init_args[name] = ""
    return CompareResult(**init_args)


def normalize_exported_ddl_for_compare(sql_text: str) -> str:
    """
    Menghapus wrapper hasil export (banner `--New ...`, `CREATE OR REPLACE`, kualifikasi `"OWNER".`,
    dan terminator `/`) agar perbandingan antara file hasil export dengan DDL DB akurat.
    """
    if not sql_text:
        return ""
    text = sql_text.replace("\r\n", "\n").replace("\r", "\n")
    text = _EXPORT_BANNER_RE.sub("", text, count=1)

    match = _CREATE_HEADER_RE.match(text)
    if match:
        leading = match.group("leading") or ""
        raw_type = re.sub(r"\s+", " ", match.group("obj_type")).strip().upper()
        raw_name = match.group("obj_name").strip()
        text = f"{leading}{raw_type} {raw_name}" + text[match.end() :]

    lines = text.rstrip().splitlines()
    if lines and lines[-1].strip() == "/":
        lines.pop()

    return "\n".join(lines).strip("\n")


def detect_sql_object_type(sql_text: str, fallback: str = "PROCEDURE") -> str:
    m = _OBJ_TYPE_DETECT_RE.search(sql_text or "")
    if not m:
        return fallback
    found = (m.group(1) or m.group(2) or fallback).strip().upper()
    if found in {"TABLE", "TYPE", "FUNCTION", "PROCEDURE"}:
        return found
    return fallback


def collect_local_sql_files(
    folder: Path,
    *,
    recursive: bool = True,
    default_owner: str = "LOCAL",
) -> list[tuple[str, str, Path]]:
    """
    Mengembalikan list `(owner, object_name, file_path)` dari folder lokal.
    Mendukung struktur:
    - `<ENV>/<SCHEMA>/<OBJECT>.sql`
    - `<ENV>/<SCHEMA>/<OBJECT_TYPE>/<OBJECT>.sql`
    """
    if not folder.is_dir():
        return []

    pattern = "**/*.sql" if recursive else "*.sql"
    files = sorted(p for p in folder.glob(pattern) if p.is_file())
    resolved_root = folder.resolve()
    collected: list[tuple[str, str, Path]] = []

    for fpath in files:
        obj_name = fpath.stem.strip().upper()
        if not obj_name:
            continue

        rel_parts = fpath.resolve().relative_to(resolved_root).parts
        if len(rel_parts) >= 3 and rel_parts[-2].strip().upper() in _KNOWN_TYPE_FOLDERS:
            inferred_owner = rel_parts[-3].strip().upper() or default_owner
        elif len(rel_parts) >= 2 and rel_parts[-2].strip().upper() not in _KNOWN_TYPE_FOLDERS:
            inferred_owner = rel_parts[-2].strip().upper() or default_owner
        else:
            folder_name = resolved_root.name.strip().upper()
            inferred_owner = (
                default_owner.strip().upper()
                if default_owner.strip()
                else (folder_name or "LOCAL")
            )
        collected.append((inferred_owner, obj_name, fpath))

    return collected


class LocalVsDbCompareWorker(QThread):
    """Worker background untuk membandingkan file .sql lokal terhadap Target DB."""

    progress_updated = Signal(int, int, str)
    finished_compare = Signal(list, dict, dict)
    failed_compare = Signal(str)

    def __init__(
        self,
        local_entries: list[tuple[str, str, Path]],
        source_label: str,
        target_env: str,
        target_db: str,
        object_type_mode: str,
        strip_export_wrapper: bool,
        prefix_service: PrefixMappingService,
        extractor_service: SourceExtractorService,
        compare_service: CompareEngineService,
    ) -> None:
        super().__init__()
        self._local_entries = local_entries
        self._source_label = source_label
        self._target_env = target_env
        self._target_db = target_db
        self._object_type_mode = object_type_mode
        self._strip_export_wrapper = strip_export_wrapper
        self._prefix_service = prefix_service
        self._extractor_service = extractor_service
        self._compare_service = compare_service
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def _infer_type_from_path_or_sql(self, file_path: Path, raw_sql: str) -> str:
        if self._object_type_mode != "AUTO":
            return self._object_type_mode
        parent_name = file_path.parent.name.strip().upper()
        if parent_name in {"PROCEDURE", "FUNCTION", "TYPE", "TABLE"}:
            return parent_name
        return detect_sql_object_type(raw_sql)

    def run(self) -> None:
        results: list[CompareResult] = []
        left_sql_map: dict[tuple[str, str], str] = {}
        right_sql_map: dict[tuple[str, str], str] = {}
        total = len(self._local_entries)

        try:
            for idx, (owner, obj_name, file_path) in enumerate(self._local_entries, start=1):
                if self._cancel_event.is_set():
                    break

                self.progress_updated.emit(idx, total, f"{owner}.{obj_name}")

                raw_local_sql = file_path.read_text(encoding="utf-8", errors="replace")
                obj_type = self._infer_type_from_path_or_sql(file_path, raw_local_sql)

                left_display_sql = (
                    normalize_exported_ddl_for_compare(raw_local_sql)
                    if self._strip_export_wrapper
                    else raw_local_sql
                )
                left_sql_map[(owner, obj_name)] = left_display_sql

                candidates = self._prefix_service.resolve_candidates(obj_name)
                matched_candidates: list[str] = []
                matched_target_name: Optional[str] = None
                matched_target_sql = ""
                error_msg: Optional[str] = None

                for cand in candidates:
                    if self._cancel_event.is_set():
                        break
                    try:
                        cand_sql = self._extractor_service.get_source(
                            self._target_env,
                            self._target_db,
                            owner,
                            cand,
                            obj_type,
                        )
                    except Exception as exc:
                        error_msg = str(exc)
                        break

                    if cand_sql and cand_sql.strip():
                        clean_cand_sql = (
                            normalize_exported_ddl_for_compare(cand_sql)
                            if self._strip_export_wrapper
                            else cand_sql
                        )
                        matched_candidates.append(cand)
                        right_sql_map[(owner, cand)] = clean_cand_sql
                        if matched_target_name is None:
                            matched_target_name = cand
                            matched_target_sql = clean_cand_sql

                if error_msg is not None:
                    res = build_compare_result_safe(
                        owner=owner,
                        excel_object_name=obj_name,
                        object_type=obj_type,
                        source_env=self._source_label,
                        source_db="LOCAL_FILE",
                        target_env=self._target_env,
                        target_db=self._target_db,
                        matched_target_name=None,
                        matched_candidates=[],
                        source_status=LookupStatus.FOUND,
                        target_status=LookupStatus.NOT_FOUND,
                        compare_status=CompareStatus.ERROR,
                        error_message=error_msg,
                    )
                elif matched_target_name is None:
                    res = build_compare_result_safe(
                        owner=owner,
                        excel_object_name=obj_name,
                        object_type=obj_type,
                        source_env=self._source_label,
                        source_db="LOCAL_FILE",
                        target_env=self._target_env,
                        target_db=self._target_db,
                        matched_target_name=None,
                        matched_candidates=[],
                        source_status=LookupStatus.FOUND,
                        target_status=LookupStatus.NOT_FOUND,
                        compare_status=CompareStatus.NOT_FOUND,
                    )
                else:
                    diff_doc = self._compare_service.compare(left_display_sql, matched_target_sql)
                    cmp_status = (
                        CompareStatus.SAME if diff_doc.is_identical else CompareStatus.DIFFERENT
                    )
                    res = build_compare_result_safe(
                        owner=owner,
                        excel_object_name=obj_name,
                        object_type=obj_type,
                        source_env=self._source_label,
                        source_db="LOCAL_FILE",
                        target_env=self._target_env,
                        target_db=self._target_db,
                        matched_target_name=matched_target_name,
                        matched_candidates=matched_candidates,
                        source_status=LookupStatus.FOUND,
                        target_status=LookupStatus.FOUND,
                        compare_status=cmp_status,
                    )
                results.append(res)

            self.finished_compare.emit(results, left_sql_map, right_sql_map)
        except Exception as exc:
            self.failed_compare.emit(str(exc))


class LocalCompareDialog(QDialog):
    """
    Dialog untuk membandingkan file .sql lokal (hasil export source) terhadap:
    1. Target Database (batch per folder)
    2. Folder / File .sql lokal lainnya (offline)
    """

    def __init__(
        self,
        config_repo: IConfigRepository,
        prefix_service: PrefixMappingService,
        extractor_service: SourceExtractorService,
        compare_service: CompareEngineService,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Compare Local Exported Source Files")
        self.resize(740, 440)

        self._config_repo = config_repo
        self._prefix_service = prefix_service
        self._extractor_service = extractor_service
        self._compare_service = compare_service
        self._worker: Optional[LocalVsDbCompareWorker] = None

        self.compare_results: list[CompareResult] = []
        self.left_sql_map: dict[tuple[str, str], str] = {}
        self.right_sql_map: dict[tuple[str, str], str] = {}

        self._setup_ui()
        self._populate_target_envs()

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_local_vs_db_tab(), "Local Source Folder vs Target DB")
        self.tabs.addTab(self._build_local_vs_local_tab(), "Local Folder / File vs Local Folder / File")
        root.addWidget(self.tabs, 1)

        prog_row = QHBoxLayout()
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.lbl_progress = QLabel("Ready")
        prog_row.addWidget(self.progress_bar, 1)
        prog_row.addWidget(self.lbl_progress)
        root.addLayout(prog_row)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.btn_run_local_cmp = QPushButton("Run Local Compare")
        self.btn_run_local_cmp.setStyleSheet(
            "font-weight: bold; background-color: #2563EB; color: white; padding: 6px 14px;"
        )
        self.btn_cancel_worker = QPushButton("Cancel")
        self.btn_cancel_worker.setEnabled(False)
        self.btn_close = QPushButton("Close")

        btn_row.addWidget(self.btn_run_local_cmp)
        btn_row.addWidget(self.btn_cancel_worker)
        btn_row.addWidget(self.btn_close)
        root.addLayout(btn_row)

        self.btn_run_local_cmp.clicked.connect(self._on_run_clicked)
        self.btn_cancel_worker.clicked.connect(self._on_cancel_worker)
        self.btn_close.clicked.connect(self.reject)

    def _build_local_vs_db_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        src_group = QGroupBox("1. Local Source Folder (Hasil Export)")
        src_form = QFormLayout(src_group)

        folder_row = QHBoxLayout()
        self.txt_db_local_dir = QLineEdit(str(Path("export").resolve()))
        btn_browse_local = QPushButton("Browse...")
        folder_row.addWidget(self.txt_db_local_dir, 1)
        folder_row.addWidget(btn_browse_local)
        src_form.addRow("Source Folder:", folder_row)

        self.txt_db_default_owner = QLineEdit("SRR")
        self.txt_db_default_owner.setPlaceholderText("Digunakan jika folder tidak berstruktur <ENV>/<SCHEMA>")
        src_form.addRow("Default Schema / Owner:", self.txt_db_default_owner)

        self.txt_db_source_label = QLineEdit("LOCAL_SRC")
        src_form.addRow("Source Label:", self.txt_db_source_label)

        self.chk_db_recursive = QCheckBox("Scan subfolder secara rekursif (<ENV>/<SCHEMA>/<OBJECT>.sql)")
        self.chk_db_recursive.setChecked(True)
        src_form.addRow("", self.chk_db_recursive)

        self.chk_db_strip_wrapper = QCheckBox(
            "Abaikan wrapper export (banner --New, CREATE OR REPLACE, Schema, '/')"
        )
        self.chk_db_strip_wrapper.setChecked(True)
        src_form.addRow("", self.chk_db_strip_wrapper)
        layout.addWidget(src_group)

        tgt_group = QGroupBox("2. Target Database Pembanding")
        tgt_form = QFormLayout(tgt_group)

        tgt_row = QHBoxLayout()
        self.cmb_tgt_env = QComboBox()
        self.cmb_tgt_db = QComboBox()
        tgt_row.addWidget(QLabel("Env:"))
        tgt_row.addWidget(self.cmb_tgt_env)
        tgt_row.addSpacing(12)
        tgt_row.addWidget(QLabel("Database:"))
        tgt_row.addWidget(self.cmb_tgt_db, 1)
        tgt_form.addRow("Target Connection:", tgt_row)

        self.cmb_db_obj_type = QComboBox()
        self.cmb_db_obj_type.addItems(["AUTO", "PROCEDURE", "FUNCTION", "TYPE", "TABLE"])
        tgt_form.addRow("Object Type:", self.cmb_db_obj_type)
        layout.addWidget(tgt_group)
        layout.addStretch()

        btn_browse_local.clicked.connect(self._browse_db_local_folder)
        self.cmb_tgt_env.currentTextChanged.connect(self._populate_target_dbs)
        return tab

    def _build_local_vs_local_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        mode_row = QHBoxLayout()
        self.rb_local_folder_mode = QRadioButton("Compare Folder vs Folder")
        self.rb_local_file_mode = QRadioButton("Compare File vs File")
        self.rb_local_folder_mode.setChecked(True)
        mode_row.addWidget(self.rb_local_folder_mode)
        mode_row.addWidget(self.rb_local_file_mode)
        mode_row.addStretch()
        layout.addLayout(mode_row)

        form = QFormLayout()

        left_row = QHBoxLayout()
        self.txt_ll_left_path = QLineEdit(str(Path("export").resolve()))
        btn_ll_left = QPushButton("Browse...")
        left_row.addWidget(self.txt_ll_left_path, 1)
        left_row.addWidget(btn_ll_left)
        form.addRow("Left (Source Local):", left_row)

        right_row = QHBoxLayout()
        self.txt_ll_right_path = QLineEdit()
        self.txt_ll_right_path.setPlaceholderText("Pilih folder atau file .sql pembanding (Right)...")
        btn_ll_right = QPushButton("Browse...")
        right_row.addWidget(self.txt_ll_right_path, 1)
        right_row.addWidget(btn_ll_right)
        form.addRow("Right (Target Local):", right_row)

        self.txt_ll_owner = QLineEdit("LOCAL")
        form.addRow("Schema / Owner Label:", self.txt_ll_owner)

        self.chk_ll_recursive = QCheckBox("Scan subfolder secara rekursif (mode Folder)")
        self.chk_ll_recursive.setChecked(True)
        form.addRow("", self.chk_ll_recursive)

        self.chk_ll_use_suffix = QCheckBox("Gunakan Prefix/Suffix Mapping saat mencocokkan file di Folder Right")
        self.chk_ll_use_suffix.setChecked(True)
        form.addRow("", self.chk_ll_use_suffix)

        self.chk_ll_strip_wrapper = QCheckBox(
            "Abaikan wrapper export (banner --New, CREATE OR REPLACE, Schema, '/')"
        )
        self.chk_ll_strip_wrapper.setChecked(False)
        form.addRow("", self.chk_ll_strip_wrapper)

        layout.addLayout(form)
        layout.addStretch()

        btn_ll_left.clicked.connect(lambda: self._browse_ll_path(self.txt_ll_left_path, "Pilih Left Source"))
        btn_ll_right.clicked.connect(lambda: self._browse_ll_path(self.txt_ll_right_path, "Pilih Right Target"))
        self.rb_local_folder_mode.toggled.connect(self._on_ll_mode_toggled)
        return tab

    def _populate_target_envs(self) -> None:
        envs = self._config_repo.list_environments()
        self.cmb_tgt_env.clear()
        self.cmb_tgt_env.addItems(envs)
        if envs:
            self.cmb_tgt_env.setCurrentIndex(min(2, len(envs) - 1))
        self._populate_target_dbs(self.cmb_tgt_env.currentText())

    def _populate_target_dbs(self, env_name: str) -> None:
        self.cmb_tgt_db.clear()
        for cfg in self._config_repo.get_databases_by_env(env_name):
            self.cmb_tgt_db.addItem(cfg.db_name)

    def _browse_db_local_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Pilih Folder Source Lokal", self.txt_db_local_dir.text()
        )
        if not folder:
            return
        self.txt_db_local_dir.setText(folder)
        p = Path(folder)
        if p.parent.name.upper() in {"DEV", "SIT", "UAT", "PROD", "LOCAL"} and p.name:
            self.txt_db_default_owner.setText(p.name.upper())
            self.txt_db_source_label.setText(p.parent.name.upper())

    def _browse_ll_path(self, target_edit: QLineEdit, title: str) -> None:
        if self.rb_local_folder_mode.isChecked():
            chosen = QFileDialog.getExistingDirectory(self, title, target_edit.text())
        else:
            chosen, _ = QFileDialog.getOpenFileName(
                self, title, target_edit.text(), "SQL Files (*.sql);;All Files (*)"
            )
        if chosen:
            target_edit.setText(chosen)

    def _on_ll_mode_toggled(self, is_folder_mode: bool) -> None:
        self.chk_ll_recursive.setEnabled(is_folder_mode)
        self.chk_ll_use_suffix.setEnabled(is_folder_mode)

    def _on_run_clicked(self) -> None:
        if self.tabs.currentIndex() == 0:
            self._run_local_vs_db()
        else:
            self._run_local_vs_local()

    def _run_local_vs_db(self) -> None:
        folder_str = self.txt_db_local_dir.text().strip()
        if not folder_str:
            QMessageBox.warning(self, "Validation", "Pilih folder source lokal terlebih dahulu.")
            return
        folder = Path(folder_str)
        if not folder.is_dir():
            QMessageBox.warning(self, "Validation", f"Folder tidak ditemukan:\n{folder}")
            return

        tgt_env = self.cmb_tgt_env.currentText().strip()
        tgt_db = self.cmb_tgt_db.currentText().strip()
        if not tgt_env or not tgt_db:
            QMessageBox.warning(self, "Validation", "Pilih Target Environment dan Database.")
            return

        default_owner = self.txt_db_default_owner.text().strip().upper() or "SRR"
        entries = collect_local_sql_files(
            folder,
            recursive=self.chk_db_recursive.isChecked(),
            default_owner=default_owner,
        )
        if not entries:
            QMessageBox.warning(self, "Validation", "Tidak ditemukan file .sql di folder tersebut.")
            return

        self._prefix_service.set_mappings(self._config_repo.get_prefix_mappings())
        self.btn_run_local_cmp.setEnabled(False)
        self.btn_cancel_worker.setEnabled(True)
        self.progress_bar.setValue(0)

        self._worker = LocalVsDbCompareWorker(
            local_entries=entries,
            source_label=self.txt_db_source_label.text().strip().upper() or "LOCAL_SRC",
            target_env=tgt_env,
            target_db=tgt_db,
            object_type_mode=self.cmb_db_obj_type.currentText(),
            strip_export_wrapper=self.chk_db_strip_wrapper.isChecked(),
            prefix_service=self._prefix_service,
            extractor_service=self._extractor_service,
            compare_service=self._compare_service,
        )
        self._worker.progress_updated.connect(self._on_worker_progress)
        self._worker.finished_compare.connect(self._on_worker_finished)
        self._worker.failed_compare.connect(self._on_worker_failed)
        self._worker.start()

    def _on_cancel_worker(self) -> None:
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self.btn_cancel_worker.setEnabled(False)

    def _on_worker_progress(self, current: int, total: int, label: str) -> None:
        pct = int((current / total) * 100) if total > 0 else 0
        self.progress_bar.setValue(pct)
        self.lbl_progress.setText(f"{current}/{total}: {label}")

    def _on_worker_finished(self, results: list, left_map: dict, right_map: dict) -> None:
        self.btn_run_local_cmp.setEnabled(True)
        self.btn_cancel_worker.setEnabled(False)
        self.progress_bar.setValue(100)
        self.compare_results = results
        self.left_sql_map = left_map
        self.right_sql_map = right_map
        self.accept()

    def _on_worker_failed(self, err_msg: str) -> None:
        self.btn_run_local_cmp.setEnabled(True)
        self.btn_cancel_worker.setEnabled(False)
        QMessageBox.critical(self, "Local Compare Error", err_msg)

    def _run_local_vs_local(self) -> None:
        left_str = self.txt_ll_left_path.text().strip()
        right_str = self.txt_ll_right_path.text().strip()
        if not left_str or not right_str:
            QMessageBox.warning(self, "Validation", "Path Left dan Right wajib diisi.")
            return

        left_path = Path(left_str)
        right_path = Path(right_str)
        owner_label = self.txt_ll_owner.text().strip().upper() or "LOCAL"
        strip_wrapper = self.chk_ll_strip_wrapper.isChecked()

        results: list[CompareResult] = []
        left_map: dict[tuple[str, str], str] = {}
        right_map: dict[tuple[str, str], str] = {}

        if self.rb_local_file_mode.isChecked():
            if not left_path.is_file() or not right_path.is_file():
                QMessageBox.warning(self, "Validation", "Pastikan kedua path menunjuk ke file .sql yang valid.")
                return

            raw_l = left_path.read_text(encoding="utf-8", errors="replace")
            raw_r = right_path.read_text(encoding="utf-8", errors="replace")
            sql_l = normalize_exported_ddl_for_compare(raw_l) if strip_wrapper else raw_l
            sql_r = normalize_exported_ddl_for_compare(raw_r) if strip_wrapper else raw_r

            l_name = left_path.stem.upper()
            r_name = right_path.stem.upper()
            obj_type = detect_sql_object_type(raw_l)

            left_map[(owner_label, l_name)] = sql_l
            right_map[(owner_label, r_name)] = sql_r

            diff_doc = self._compare_service.compare(sql_l, sql_r)
            cmp_status = CompareStatus.SAME if diff_doc.is_identical else CompareStatus.DIFFERENT

            results.append(
                build_compare_result_safe(
                    owner=owner_label,
                    excel_object_name=l_name,
                    object_type=obj_type,
                    source_env="LOCAL_LEFT",
                    source_db=left_path.parent.name,
                    target_env="LOCAL_RIGHT",
                    target_db=right_path.parent.name,
                    matched_target_name=r_name,
                    matched_candidates=[r_name],
                    source_status=LookupStatus.FOUND,
                    target_status=LookupStatus.FOUND,
                    compare_status=cmp_status,
                )
            )
        else:
            if not left_path.is_dir() or not right_path.is_dir():
                QMessageBox.warning(self, "Validation", "Pastikan kedua path menunjuk ke folder yang valid.")
                return

            recursive = self.chk_ll_recursive.isChecked()
            left_entries = collect_local_sql_files(left_path, recursive=recursive, default_owner=owner_label)
            right_entries = collect_local_sql_files(right_path, recursive=recursive, default_owner=owner_label)

            if not left_entries:
                QMessageBox.warning(self, "Validation", "Tidak ditemukan file .sql di folder Left.")
                return

            right_by_name: dict[str, Path] = {}
            for _r_owner, r_obj, r_fpath in right_entries:
                right_by_name.setdefault(r_obj, r_fpath)

            use_suffix = self.chk_ll_use_suffix.isChecked()
            if use_suffix:
                self._prefix_service.set_mappings(self._config_repo.get_prefix_mappings())

            for owner, obj_name, fpath in left_entries:
                raw_l = fpath.read_text(encoding="utf-8", errors="replace")
                sql_l = normalize_exported_ddl_for_compare(raw_l) if strip_wrapper else raw_l
                obj_type = detect_sql_object_type(raw_l)
                left_map[(owner, obj_name)] = sql_l

                candidates = (
                    self._prefix_service.resolve_candidates(obj_name)
                    if use_suffix
                    else [obj_name]
                )
                matched_cands: list[str] = []
                matched_name: Optional[str] = None
                matched_sql = ""

                for cand in candidates:
                    cand_path = right_by_name.get(cand)
                    if cand_path is not None:
                        raw_r = cand_path.read_text(encoding="utf-8", errors="replace")
                        sql_r = normalize_exported_ddl_for_compare(raw_r) if strip_wrapper else raw_r
                        matched_cands.append(cand)
                        right_map[(owner, cand)] = sql_r
                        if matched_name is None:
                            matched_name = cand
                            matched_sql = sql_r

                if matched_name is None:
                    results.append(
                        build_compare_result_safe(
                            owner=owner,
                            excel_object_name=obj_name,
                            object_type=obj_type,
                            source_env="LOCAL_LEFT",
                            source_db=left_path.name,
                            target_env="LOCAL_RIGHT",
                            target_db=right_path.name,
                            matched_target_name=None,
                            matched_candidates=[],
                            source_status=LookupStatus.FOUND,
                            target_status=LookupStatus.NOT_FOUND,
                            compare_status=CompareStatus.NOT_FOUND,
                        )
                    )
                else:
                    diff_doc = self._compare_service.compare(sql_l, matched_sql)
                    cmp_status = (
                        CompareStatus.SAME if diff_doc.is_identical else CompareStatus.DIFFERENT
                    )
                    results.append(
                        build_compare_result_safe(
                            owner=owner,
                            excel_object_name=obj_name,
                            object_type=obj_type,
                            source_env="LOCAL_LEFT",
                            source_db=left_path.name,
                            target_env="LOCAL_RIGHT",
                            target_db=right_path.name,
                            matched_target_name=matched_name,
                            matched_candidates=matched_cands,
                            source_status=LookupStatus.FOUND,
                            target_status=LookupStatus.FOUND,
                            compare_status=cmp_status,
                        )
                    )

        self.compare_results = results
        self.left_sql_map = left_map
        self.right_sql_map = right_map
        self.accept()