from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ora_compare.application.services.compare_engine_service import CompareEngineService
from ora_compare.application.services.git_merge_service import GitDiffHunk, GitMergeService
from ora_compare.domain.models import DiffDocument, DiffOpType, DiffRow
from ora_compare.presentation.widgets.sql_highlighter import OracleSqlHighlighter

_GUTTER_PREFIX_RE = re.compile(r"^\s*\d*\s\|(?:\s|$)")
_EMPTY_PAD_LINE_RE = re.compile(r"^\s+\|\s?$")


@dataclass
class _GutterHitTarget:
    rect: QRect
    action_type: str  # "LINE_R2L" | "BLOCK_MENU"
    doc_row_idx: int
    hunk_idx: int
    tooltip: str


class DiffPlainTextEdit(QPlainTextEdit):
    """QPlainTextEdit dengan copy SQL bersih serta context menu merge satu arah (Target → Source)."""

    merge_line_requested = Signal(str)  # "R2L" | "BOTH_LF" | "BOTH_RF"
    merge_block_requested = Signal(str)  # "R2L" | "BOTH_LF" | "BOTH_RF"

    def __init__(self, side_label: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._side_label = side_label
        self._merge_actions_enabled = True

    def set_merge_actions_enabled(self, enabled: bool) -> None:
        self._merge_actions_enabled = enabled

    @staticmethod
    def strip_gutter_prefix(line: str) -> str:
        return _GUTTER_PREFIX_RE.sub("", line, count=1)

    def get_clean_selected_text(self) -> str:
        cursor = self.textCursor()
        if not cursor.hasSelection():
            return ""

        doc = self.document()
        sel_start = cursor.selectionStart()
        sel_end = cursor.selectionEnd()

        start_block = doc.findBlock(sel_start)
        end_block = doc.findBlock(sel_end)

        start_num = start_block.blockNumber()
        end_num = end_block.blockNumber()

        if end_num > start_num and (sel_end - end_block.position()) == 0:
            end_num -= 1
            end_block = doc.findBlockByNumber(end_num)

        cleaned_lines: list[str] = []
        block = start_block
        while block.isValid() and block.blockNumber() <= end_num:
            raw_line = block.text()
            b_num = block.blockNumber()

            if _EMPTY_PAD_LINE_RE.match(raw_line) and start_num != end_num:
                block = block.next()
                continue

            prefix_match = _GUTTER_PREFIX_RE.match(raw_line)
            prefix_len = len(prefix_match.group(0)) if prefix_match else 0
            clean_line = raw_line[prefix_len:]

            col_start = 0
            col_end = len(clean_line)

            if b_num == start_num:
                raw_col_start = sel_start - block.position()
                col_start = max(0, raw_col_start - prefix_len)
            if b_num == end_num:
                raw_col_end = sel_end - block.position()
                col_end = max(0, raw_col_end - prefix_len)

            cleaned_lines.append(clean_line[col_start:col_end])
            block = block.next()

        return "\n".join(cleaned_lines)

    def copy_clean_to_clipboard(self) -> bool:
        clean_text = self.get_clean_selected_text()
        if not clean_text:
            return False
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(clean_text)
            return True
        return False

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        if event.matches(QKeySequence.StandardKey.Copy):
            if self.copy_clean_to_clipboard():
                return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event) -> None:  # type: ignore[override]
        menu = QMenu(self)
        has_sel = self.textCursor().hasSelection()
        scope_label = "Selected Lines" if has_sel else "Current Line"

        if self._merge_actions_enabled:
            act_r2l_line = QAction(f"Merge ({scope_label}): Target → Source", self)
            act_r2l_line.triggered.connect(lambda: self.merge_line_requested.emit("R2L"))
            menu.addAction(act_r2l_line)

            act_both_line_lf = QAction(f"Merge ({scope_label}): Add Both to Source (Source + Target)", self)
            act_both_line_lf.triggered.connect(lambda: self.merge_line_requested.emit("BOTH_LF"))
            menu.addAction(act_both_line_lf)

            act_both_line_rf = QAction(f"Merge ({scope_label}): Add Both to Source (Target + Source)", self)
            act_both_line_rf.triggered.connect(lambda: self.merge_line_requested.emit("BOTH_RF"))
            menu.addAction(act_both_line_rf)

            menu.addSeparator()

            act_r2l_blk = QAction("Merge (Entire Block): Target → Source", self)
            act_r2l_blk.triggered.connect(lambda: self.merge_block_requested.emit("R2L"))
            menu.addAction(act_r2l_blk)

            act_both_blk_lf = QAction("Merge (Entire Block): Add Both to Source (Source + Target)", self)
            act_both_blk_lf.triggered.connect(lambda: self.merge_block_requested.emit("BOTH_LF"))
            menu.addAction(act_both_blk_lf)

            act_both_blk_rf = QAction("Merge (Entire Block): Add Both to Source (Target + Source)", self)
            act_both_blk_rf.triggered.connect(lambda: self.merge_block_requested.emit("BOTH_RF"))
            menu.addAction(act_both_blk_rf)

            menu.addSeparator()

        act_copy_clean = QAction("Copy Selected SQL (Clean)", self)
        act_copy_clean.setShortcut(QKeySequence.StandardKey.Copy)
        act_copy_clean.setEnabled(has_sel)
        act_copy_clean.triggered.connect(self.copy_clean_to_clipboard)
        menu.addAction(act_copy_clean)

        act_select_all = QAction("Select All", self)
        act_select_all.setShortcut(QKeySequence.StandardKey.SelectAll)
        act_select_all.triggered.connect(self.selectAll)
        menu.addAction(act_select_all)

        if not self.isReadOnly():
            menu.addSeparator()
            act_cut = QAction("Cut", self)
            act_cut.setEnabled(has_sel)
            act_cut.triggered.connect(self.cut)
            menu.addAction(act_cut)

            act_paste = QAction("Paste", self)
            act_paste.triggered.connect(self.paste)
            menu.addAction(act_paste)

        menu.exec(event.globalPos())


class GitMergeGutter(QWidget):
    """
    Gutter tengah interaktif untuk merge satu arah (Target → Source):
    - Badge `[B#]` pada awal setiap blok untuk mengambil blok atau menggabungkan keduanya ke Source
    - Tombol `←` pada setiap baris diff untuk mengambil baris dari Target ke Source
    """

    line_merge_clicked = Signal(str, int)  # ("R2L", doc_row_idx)
    block_menu_clicked = Signal(int, QPoint)  # (hunk_idx, global_pos)

    def __init__(self, left_edit: QPlainTextEdit, right_edit: QPlainTextEdit) -> None:
        super().__init__()
        self._left = left_edit
        self._right = right_edit
        self._displayed_rows: list[DiffRow] = []
        self._row_to_doc_idx: list[int] = []
        self._hunk_by_start_doc_row: dict[int, GitDiffHunk] = {}
        self._doc_row_to_hunk_idx: dict[int, int] = {}
        self._hit_targets: list[_GutterHitTarget] = []
        self._hovered_target: Optional[_GutterHitTarget] = None
        self._interactive = True

        self.setFixedWidth(64)
        self.setMouseTracking(True)

    def set_interactive(self, enabled: bool) -> None:
        self._interactive = enabled
        if not enabled:
            self._hovered_target = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.setToolTip("")
        self.update()

    def set_diff_state(
        self,
        displayed_rows: list[DiffRow],
        row_to_doc_idx: list[int],
        hunks: list[GitDiffHunk],
    ) -> None:
        self._displayed_rows = displayed_rows
        self._row_to_doc_idx = row_to_doc_idx
        self._hunk_by_start_doc_row = {h.start_row: h for h in hunks}
        self._doc_row_to_hunk_idx = {}
        for h in hunks:
            for r_i in range(h.start_row, h.end_row + 1):
                self._doc_row_to_hunk_idx[r_i] = h.hunk_index
        self._hovered_target = None
        self.update()

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#1F2937"))

        self._hit_targets.clear()
        if not self._displayed_rows:
            return

        btn_font = QFont("Consolas", 8, QFont.Weight.Bold)
        painter.setFont(btn_font)

        first_block = self._left.firstVisibleBlock()
        disp_idx = first_block.blockNumber()
        geom = self._left.blockBoundingGeometry(first_block).translated(self._left.contentOffset())
        top = int(geom.top())

        w = self.width()

        while first_block.isValid() and top <= self.height():
            rect = self._left.blockBoundingRect(first_block)
            block_height = max(16, int(rect.height()))

            if disp_idx < len(self._displayed_rows):
                row = self._displayed_rows[disp_idx]
                doc_idx = self._row_to_doc_idx[disp_idx]
                op = row.op_type

                if op != DiffOpType.EQUAL:
                    band_color, edge_color = {
                        DiffOpType.REPLACE: (QColor(245, 158, 11, 55), QColor("#F59E0B")),
                        DiffOpType.DELETE: (QColor(239, 68, 68, 55), QColor("#EF4444")),
                        DiffOpType.INSERT: (QColor(16, 185, 129, 55), QColor("#10B981")),
                    }.get(op, (QColor(156, 163, 175, 45), QColor("#9CA3AF")))

                    path = QPainterPath()
                    y1 = top
                    y2 = top + block_height
                    path.moveTo(0, y1)
                    path.lineTo(w, y1)
                    path.lineTo(w, y2)
                    path.lineTo(0, y2)
                    path.closeSubpath()
                    painter.fillPath(path, band_color)

                    # Strip indikator vertikal di sisi kiri & kanan gutter
                    painter.fillRect(0, y1, 3, block_height, edge_color)
                    painter.fillRect(w - 3, y1, 3, block_height, edge_color)

                    if self._interactive:
                        hunk_idx = self._doc_row_to_hunk_idx.get(doc_idx, 0)
                        btn_y = top + 1
                        btn_h = max(12, block_height - 2)

                        # 1. Badge Blok (`B1`, `B2`, ...) pada baris pertama blok
                        hunk = self._hunk_by_start_doc_row.get(doc_idx)
                        if hunk is not None:
                            r_blk = QRect(6, btn_y, 26, btn_h)
                            self._hit_targets.append(
                                _GutterHitTarget(
                                    rect=r_blk,
                                    action_type="BLOCK_MENU",
                                    doc_row_idx=doc_idx,
                                    hunk_idx=hunk.hunk_index,
                                    tooltip=f"Aksi Blok #{hunk.hunk_index + 1} ke Source ({hunk.header})",
                                )
                            )
                            self._draw_gutter_button(
                                painter, r_blk, f"B{hunk.hunk_index + 1}", "#FDE68A", bg="#374151"
                            )

                        # 2. Tombol Per-Line Target -> Source (`←`)
                        r_r2l = QRect(w - 28, btn_y, 22, btn_h)
                        self._hit_targets.append(
                            _GutterHitTarget(
                                rect=r_r2l,
                                action_type="LINE_R2L",
                                doc_row_idx=doc_idx,
                                hunk_idx=hunk_idx,
                                tooltip="Ambil 1 baris ini dari Target ke Source (Target → Source)",
                            )
                        )
                        self._draw_gutter_button(painter, r_r2l, "←", "#6EE7B7")

            first_block = first_block.next()
            top += block_height
            disp_idx += 1

    def _draw_gutter_button(
        self,
        painter: QPainter,
        rect: QRect,
        text: str,
        fg_hex: str,
        bg: str = "#111827",
    ) -> None:
        is_hovered = self._hovered_target is not None and self._hovered_target.rect == rect
        fill_color = QColor("#2563EB") if is_hovered else QColor(bg)
        border_color = QColor("#60A5FA") if is_hovered else QColor("#4B5563")
        text_color = QColor("#FFFFFF") if is_hovered else QColor(fg_hex)

        painter.setPen(QPen(border_color, 1))
        painter.setBrush(fill_color)
        painter.drawRoundedRect(rect, 3, 3)

        painter.setPen(text_color)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if not self._interactive:
            super().mouseMoveEvent(event)
            return

        pos = event.position().toPoint()
        found: Optional[_GutterHitTarget] = None
        for target in self._hit_targets:
            if target.rect.contains(pos):
                found = target
                break

        if found != self._hovered_target:
            self._hovered_target = found
            if found:
                self.setCursor(Qt.CursorShape.PointingHandCursor)
                self.setToolTip(found.tooltip)
            else:
                self.setCursor(Qt.CursorShape.ArrowCursor)
                self.setToolTip("")
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        if self._hovered_target is not None:
            self._hovered_target = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton and self._interactive:
            pos = event.position().toPoint()
            for target in self._hit_targets:
                if target.rect.contains(pos):
                    if target.action_type == "LINE_R2L":
                        self.line_merge_clicked.emit("R2L", target.doc_row_idx)
                    elif target.action_type == "BLOCK_MENU":
                        self.block_menu_clicked.emit(target.hunk_idx, event.globalPosition().toPoint())
                    return
        super().mousePressEvent(event)


class SideBySideDiffViewer(QWidget):
    """Side-by-side PL/SQL diff and one-way merge widget (Target Read-Only → Source Working)."""

    content_merged = Signal(str, str)

    COLOR_ADDED = QColor("#DCFCE7")
    COLOR_REMOVED = QColor("#FEE2E2")
    COLOR_MODIFIED = QColor("#FEF3C7")
    COLOR_WORD_DIFF = QColor("#FBBF24")
    COLOR_EMPTY_PAD = QColor("#F3F4F6")
    COLOR_LIGHT_BG_TEXT = QColor("#111827")

    def __init__(self, compare_service: CompareEngineService, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._compare_service = compare_service
        self._git_merge = GitMergeService()
        self._doc: Optional[DiffDocument] = None
        self._hunks: list[GitDiffHunk] = []
        self._displayed_rows: list[DiffRow] = []
        self._row_to_doc_idx: list[int] = []
        self._displayed_hunks: list[int] = []
        self._current_hunk_cursor = -1
        self._syncing_scroll = False
        self._last_focused_editor: Optional[DiffPlainTextEdit] = None

        # State khusus Manual Edit Source
        self._is_manual_editing: bool = False
        self._manual_edit_backup_sql: Optional[str] = None

        # Undo / Redo stack untuk perubahan pada Source
        self._undo_stack: list[tuple[str, str]] = []
        self._redo_stack: list[tuple[str, str]] = []

        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        # Toolbar utama Git Diff & One-Way Merge (Target -> Source)
        toolbar = QHBoxLayout()
        self.btn_prev = QPushButton("◀ Prev Block")
        self.btn_next = QPushButton("Next Block ▶")
        self.chk_only_diff = QCheckBox("Only Diffs")
        self.chk_ignore_ws = QCheckBox("Ignore Whitespace (-w)")

        # Aksi Per-Block (atau Range Terpilih) -> hanya ke Source
        self.btn_block_r2l = QPushButton("← Accept Target Block")
        self.btn_block_r2l.setToolTip(
            "Ambil seluruh blok aktif (atau baris terpilih) dari Target (Read-Only) ke Source"
        )

        self.btn_accept_both = QToolButton()
        self.btn_accept_both.setText("Accept Both (+) → Source")
        self.btn_accept_both.setToolTip(
            "Gabungkan kedua perubahan (Source + Target) ke dalam Source tanpa mengubah Target"
        )
        self.btn_accept_both.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        both_menu = QMenu(self.btn_accept_both)
        act_both_l_lf = both_menu.addAction("Add Both to Source (Source + Target)")
        act_both_l_rf = both_menu.addAction("Add Both to Source (Target + Source)")
        self.btn_accept_both.setMenu(both_menu)

        # Aksi Per-Line -> hanya ke Source
        self.btn_line_r2l = QPushButton("← Accept Target Line")
        self.btn_line_r2l.setToolTip(
            "Ambil 1 baris pada posisi kursor dari Target (Read-Only) ke Source"
        )

        # Undo / Redo & Copy / Manual Edit (khusus Source)
        self.btn_undo = QPushButton("Undo")
        self.btn_undo.setEnabled(False)
        self.btn_undo.setToolTip("Batalkan langkah merge terakhir pada Source (Ctrl+Z)")
        self.btn_redo = QPushButton("Redo")
        self.btn_redo.setEnabled(False)
        self.btn_redo.setToolTip("Ulangi langkah merge pada Source (Ctrl+Y)")

        self.btn_copy_selected = QPushButton("Copy Selected")
        self.btn_copy_selected.setToolTip("Copy teks SQL yang diblok ke clipboard tanpa nomor baris (Ctrl+C)")

        self.btn_manual_edit = QPushButton("Manual Edit Source")
        self.btn_manual_edit.setCheckable(True)
        self.btn_manual_edit.setToolTip(
            "Masuk ke mode edit manual pada panel Source (panel Target tetap terkunci Read-Only)"
        )

        self.btn_recompare = QPushButton("Apply & Re-Compare")
        self.btn_recompare.setToolTip("Terapkan perubahan manual edit pada Source dan bandingkan ulang")
        self.btn_recompare.setStyleSheet(
            "font-weight: bold; background-color: #16A34A; color: #FFFFFF; "
            "border: 1px solid #15803D; padding: 4px 10px; border-radius: 4px;"
        )
        self.btn_recompare.setVisible(False)

        self.btn_cancel_manual_edit = QPushButton("Cancel Manual Edit")
        self.btn_cancel_manual_edit.setToolTip(
            "Batalkan manual edit dan kembalikan isi Source ke kondisi sebelum edit"
        )
        self.btn_cancel_manual_edit.setStyleSheet(
            "font-weight: bold; background-color: #FEE2E2; color: #991B1B; "
            "border: 1px solid #EF4444; padding: 4px 10px; border-radius: 4px;"
        )
        self.btn_cancel_manual_edit.setVisible(False)

        self.lbl_hunk_status = QLabel("Block: 0 / 0")
        self.lbl_hunk_status.setStyleSheet("font-weight: bold;")

        for w in (
            self.btn_prev,
            self.btn_next,
            self.chk_only_diff,
            self.chk_ignore_ws,
        ):
            toolbar.addWidget(w)

        toolbar.addSpacing(8)
        toolbar.addWidget(self.btn_block_r2l)
        toolbar.addWidget(self.btn_accept_both)

        toolbar.addSpacing(8)
        toolbar.addWidget(self.btn_line_r2l)

        toolbar.addSpacing(8)
        toolbar.addWidget(self.btn_undo)
        toolbar.addWidget(self.btn_redo)
        toolbar.addWidget(self.btn_copy_selected)
        toolbar.addWidget(self.btn_manual_edit)
        toolbar.addWidget(self.btn_recompare)
        toolbar.addWidget(self.btn_cancel_manual_edit)
        toolbar.addStretch()
        toolbar.addWidget(self.lbl_hunk_status)
        layout.addLayout(toolbar)

        header_bar = QHBoxLayout()
        self.lbl_left_header = QLabel("SOURCE (WORKING)")
        self.lbl_left_header.setStyleSheet(
            "font-weight: bold; padding: 4px 6px; background: #DBEAFE; color: #1E3A8A; border-radius: 3px;"
        )
        self.lbl_right_header = QLabel("TARGET (READ-ONLY REFERENCE)")
        self.lbl_right_header.setStyleSheet(
            "font-weight: bold; padding: 4px 6px; background: #E5E7EB; color: #374151; border-radius: 3px;"
        )
        header_bar.addWidget(self.lbl_left_header, 1)
        header_bar.addSpacing(64)
        header_bar.addWidget(self.lbl_right_header, 1)
        layout.addLayout(header_bar)

        mono_font = QFont("Consolas", 10)
        self.left_editor = DiffPlainTextEdit("LEFT")
        self.right_editor = DiffPlainTextEdit("RIGHT")
        for ed in (self.left_editor, self.right_editor):
            ed.setFont(mono_font)
            ed.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
            ed.setReadOnly(True)

        OracleSqlHighlighter(self.left_editor.document())
        OracleSqlHighlighter(self.right_editor.document())

        self.gutter = GitMergeGutter(self.left_editor, self.right_editor)

        editor_container = QWidget()
        editor_layout = QHBoxLayout(editor_container)
        editor_layout.setContentsMargins(0, 0, 0, 0)
        editor_layout.setSpacing(0)
        editor_layout.addWidget(self.left_editor, 1)
        editor_layout.addWidget(self.gutter)
        editor_layout.addWidget(self.right_editor, 1)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(editor_container)
        layout.addWidget(splitter, 1)

        # Koneksi sinyal
        self.btn_prev.clicked.connect(self.previous_difference)
        self.btn_next.clicked.connect(self.next_difference)
        self.chk_only_diff.toggled.connect(self._render_document)
        self.chk_ignore_ws.toggled.connect(self._recompute_current_doc)

        self.btn_block_r2l.clicked.connect(lambda: self._merge_active_block_or_selection("R2L"))
        self.btn_accept_both.clicked.connect(
            lambda: self._merge_active_block_or_selection("BOTH", target_side="LEFT", order="LEFT_FIRST")
        )
        act_both_l_lf.triggered.connect(
            lambda: self._merge_active_block_or_selection("BOTH", target_side="LEFT", order="LEFT_FIRST")
        )
        act_both_l_rf.triggered.connect(
            lambda: self._merge_active_block_or_selection("BOTH", target_side="LEFT", order="RIGHT_FIRST")
        )

        self.btn_line_r2l.clicked.connect(lambda: self._merge_cursor_line_or_selection("R2L"))

        self.btn_undo.clicked.connect(self._undo_merge)
        self.btn_redo.clicked.connect(self._redo_merge)
        self.btn_copy_selected.clicked.connect(self._handle_copy_selected_to_clipboard)
        self.btn_manual_edit.clicked.connect(self._enter_manual_edit_mode)
        self.btn_recompare.clicked.connect(self._apply_manual_edits)
        self.btn_cancel_manual_edit.clicked.connect(self._cancel_manual_edits)

        # Sinyal dari Gutter & Context Menu
        self.gutter.line_merge_clicked.connect(self._on_gutter_line_merge)
        self.gutter.block_menu_clicked.connect(self._on_gutter_block_menu)

        self.left_editor.merge_line_requested.connect(self._merge_cursor_line_or_selection)
        self.right_editor.merge_line_requested.connect(self._merge_cursor_line_or_selection)
        self.left_editor.merge_block_requested.connect(self._merge_active_block_or_selection)
        self.right_editor.merge_block_requested.connect(self._merge_active_block_or_selection)

        self.left_editor.selectionChanged.connect(lambda: self._set_active_editor(self.left_editor))
        self.right_editor.selectionChanged.connect(lambda: self._set_active_editor(self.right_editor))
        self.left_editor.cursorPositionChanged.connect(lambda: self._set_active_editor(self.left_editor))
        self.right_editor.cursorPositionChanged.connect(lambda: self._set_active_editor(self.right_editor))

        self.left_editor.verticalScrollBar().valueChanged.connect(self._sync_vscroll_from_left)
        self.right_editor.verticalScrollBar().valueChanged.connect(self._sync_vscroll_from_right)
        self.left_editor.horizontalScrollBar().valueChanged.connect(self._sync_hscroll_from_left)
        self.right_editor.horizontalScrollBar().valueChanged.connect(self._sync_hscroll_from_right)

    def _set_active_editor(self, editor: DiffPlainTextEdit) -> None:
        self._last_focused_editor = editor

    def _active_editor(self) -> DiffPlainTextEdit:
        if self.right_editor.hasFocus():
            return self.right_editor
        if self.left_editor.hasFocus():
            return self.left_editor
        return self._last_focused_editor or self.left_editor

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        if not self._is_manual_editing:
            if event.matches(QKeySequence.StandardKey.Undo):
                self._undo_merge()
                return
            if event.matches(QKeySequence.StandardKey.Redo):
                self._redo_merge()
                return
        super().keyPressEvent(event)

    def load_diff(
        self,
        left_title: str,
        right_title: str,
        source_sql: str,
        target_sql: str,
        *,
        preserve_history: bool = False,
    ) -> None:
        self._manual_edit_backup_sql = None
        if self._is_manual_editing:
            self._set_manual_edit_state(False)

        if not preserve_history:
            self._undo_stack.clear()
            self._redo_stack.clear()
            self._update_undo_redo_buttons()

        self.lbl_left_header.setText(left_title)
        self.lbl_right_header.setText(right_title)

        base_doc = self._compare_service.compare(source_sql, target_sql)
        git_rows, git_hunks = self._git_merge.compute_rows_and_hunks(
            source_sql,
            target_sql,
            ignore_whitespace=self.chk_ignore_ws.isChecked(),
        )
        base_doc.source_sql = source_sql
        base_doc.target_sql = target_sql
        base_doc.rows = git_rows
        base_doc.hunk_indices = [h.start_row for h in git_hunks]

        self._doc = base_doc
        self._hunks = git_hunks
        if not preserve_history:
            self._current_hunk_cursor = 0 if self._hunks else -1
        else:
            self._current_hunk_cursor = min(self._current_hunk_cursor, len(self._hunks) - 1) if self._hunks else -1

        self._render_document()

    def _recompute_current_doc(self) -> None:
        if not self._doc:
            return
        self.load_diff(
            self.lbl_left_header.text(),
            self.lbl_right_header.text(),
            self._doc.source_sql,
            self._doc.target_sql,
            preserve_history=True,
        )

    def _render_document(self) -> None:
        if not self._doc:
            return

        v_scroll = self.left_editor.verticalScrollBar().value()
        only_diffs = self.chk_only_diff.isChecked()

        rows: list[DiffRow] = []
        row_to_doc_idx: list[int] = []
        for doc_idx, r in enumerate(self._doc.rows):
            if only_diffs and r.op_type == DiffOpType.EQUAL:
                continue
            rows.append(r)
            row_to_doc_idx.append(doc_idx)

        self._displayed_rows = rows
        self._row_to_doc_idx = row_to_doc_idx

        left_lines: list[str] = []
        right_lines: list[str] = []
        for r in rows:
            l_prefix = f"{r.left_line_no:>5} | " if r.left_line_no is not None else "      | "
            r_prefix = f"{r.right_line_no:>5} | " if r.right_line_no is not None else "      | "
            left_lines.append(f"{l_prefix}{r.left_text}")
            right_lines.append(f"{r_prefix}{r.right_text}")

        self.left_editor.setPlainText("\n".join(left_lines))
        self.right_editor.setPlainText("\n".join(right_lines))
        # Pastikan panel Target selalu read-only
        self.right_editor.setReadOnly(True)
        self.gutter.set_diff_state(rows, row_to_doc_idx, self._hunks)

        self._apply_highlights(rows)
        self._displayed_hunks = self._compute_displayed_hunks(rows)
        self._update_hunk_label()

        self.left_editor.verticalScrollBar().setValue(v_scroll)

    def _apply_highlights(self, rows: list[DiffRow]) -> None:
        left_selections: list[QTextEdit.ExtraSelection] = []
        right_selections: list[QTextEdit.ExtraSelection] = []
        prefix_len = 8

        for idx, row in enumerate(rows):
            if row.op_type == DiffOpType.EQUAL:
                continue

            l_block = self.left_editor.document().findBlockByNumber(idx)
            r_block = self.right_editor.document().findBlockByNumber(idx)

            if row.op_type == DiffOpType.DELETE:
                left_selections.append(self._make_line_selection(l_block, self.COLOR_REMOVED))
                right_selections.append(self._make_line_selection(r_block, self.COLOR_EMPTY_PAD))
            elif row.op_type == DiffOpType.INSERT:
                left_selections.append(self._make_line_selection(l_block, self.COLOR_EMPTY_PAD))
                right_selections.append(self._make_line_selection(r_block, self.COLOR_ADDED))
            elif row.op_type == DiffOpType.REPLACE:
                left_selections.append(self._make_line_selection(l_block, self.COLOR_MODIFIED))
                right_selections.append(self._make_line_selection(r_block, self.COLOR_MODIFIED))

                for s, e in row.left_word_spans:
                    left_selections.append(
                        self._make_span_selection(l_block, prefix_len + s, prefix_len + e, self.COLOR_WORD_DIFF)
                    )
                for s, e in row.right_word_spans:
                    right_selections.append(
                        self._make_span_selection(r_block, prefix_len + s, prefix_len + e, self.COLOR_WORD_DIFF)
                    )

        self.left_editor.setExtraSelections(left_selections)
        self.right_editor.setExtraSelections(right_selections)

    @classmethod
    def _make_line_selection(cls, block, color: QColor) -> QTextEdit.ExtraSelection:
        sel = QTextEdit.ExtraSelection()
        sel.format.setBackground(color)
        sel.format.setForeground(cls.COLOR_LIGHT_BG_TEXT)
        sel.format.setProperty(QTextCharFormat.Property.FullWidthSelection, True)
        cursor = QTextCursor(block)
        cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
        sel.cursor = cursor
        return sel

    @classmethod
    def _make_span_selection(cls, block, start: int, end: int, color: QColor) -> QTextEdit.ExtraSelection:
        sel = QTextEdit.ExtraSelection()
        sel.format.setBackground(color)
        sel.format.setForeground(cls.COLOR_LIGHT_BG_TEXT)
        cursor = QTextCursor(block)
        cursor.setPosition(block.position() + start)
        cursor.setPosition(block.position() + end, QTextCursor.MoveMode.KeepAnchor)
        sel.cursor = cursor
        return sel

    @staticmethod
    def _compute_displayed_hunks(rows: list[DiffRow]) -> list[int]:
        hunks: list[int] = []
        in_hunk = False
        for idx, r in enumerate(rows):
            if r.op_type != DiffOpType.EQUAL and not in_hunk:
                hunks.append(idx)
                in_hunk = True
            elif r.op_type == DiffOpType.EQUAL:
                in_hunk = False
        return hunks

    def _update_hunk_label(self) -> None:
        total = len(self._displayed_hunks)
        if 0 <= self._current_hunk_cursor < total and self._current_hunk_cursor < len(self._hunks):
            h = self._hunks[self._current_hunk_cursor]
            self.lbl_hunk_status.setText(f"Block: {self._current_hunk_cursor + 1} / {total} ({h.header})")
        else:
            self.lbl_hunk_status.setText(f"Block: 0 / {total}")

    def jump_to_row(self, row_idx: int) -> None:
        block = self.left_editor.document().findBlockByNumber(row_idx)
        if block.isValid():
            cursor = QTextCursor(block)
            self.left_editor.setTextCursor(cursor)
            self.left_editor.centerCursor()

    def next_difference(self) -> None:
        if not self._displayed_hunks:
            return
        self._current_hunk_cursor = (self._current_hunk_cursor + 1) % len(self._displayed_hunks)
        self.jump_to_row(self._displayed_hunks[self._current_hunk_cursor])
        self._update_hunk_label()

    def previous_difference(self) -> None:
        if not self._displayed_hunks:
            return
        self._current_hunk_cursor = (self._current_hunk_cursor - 1) % len(self._displayed_hunks)
        self.jump_to_row(self._displayed_hunks[self._current_hunk_cursor])
        self._update_hunk_label()

    # -------------------------------------------------------------------------
    # One-Way Merge Operations (Target Read-Only → Source Working)
    # -------------------------------------------------------------------------

    def _commit_source_merge_result(self, new_source_sql: str) -> None:
        if not self._doc:
            return
        immutable_target_sql = self._doc.target_sql
        if new_source_sql == self._doc.source_sql:
            self._render_document()
            return

        self._undo_stack.append((self._doc.source_sql, immutable_target_sql))
        self._redo_stack.clear()
        self._update_undo_redo_buttons()

        self.load_diff(
            self.lbl_left_header.text(),
            self.lbl_right_header.text(),
            new_source_sql,
            immutable_target_sql,
            preserve_history=True,
        )
        self.content_merged.emit(new_source_sql, immutable_target_sql)

    def _undo_merge(self) -> None:
        if not self._doc or not self._undo_stack or self._is_manual_editing:
            return
        immutable_target_sql = self._doc.target_sql
        self._redo_stack.append((self._doc.source_sql, immutable_target_sql))
        prev_src, _ = self._undo_stack.pop()
        self._update_undo_redo_buttons()

        self.load_diff(
            self.lbl_left_header.text(),
            self.lbl_right_header.text(),
            prev_src,
            immutable_target_sql,
            preserve_history=True,
        )
        self.content_merged.emit(prev_src, immutable_target_sql)

    def _redo_merge(self) -> None:
        if not self._doc or not self._redo_stack or self._is_manual_editing:
            return
        immutable_target_sql = self._doc.target_sql
        self._undo_stack.append((self._doc.source_sql, immutable_target_sql))
        next_src, _ = self._redo_stack.pop()
        self._update_undo_redo_buttons()

        self.load_diff(
            self.lbl_left_header.text(),
            self.lbl_right_header.text(),
            next_src,
            immutable_target_sql,
            preserve_history=True,
        )
        self.content_merged.emit(next_src, immutable_target_sql)

    def _update_undo_redo_buttons(self) -> None:
        self.btn_undo.setEnabled(not self._is_manual_editing and bool(self._undo_stack))
        self.btn_redo.setEnabled(not self._is_manual_editing and bool(self._redo_stack))

    def _get_selected_doc_row_range(self) -> Optional[tuple[int, int]]:
        for editor in (self._active_editor(), self.left_editor, self.right_editor):
            cursor = editor.textCursor()
            if cursor.hasSelection() and self._row_to_doc_idx:
                doc = editor.document()
                sel_start = cursor.selectionStart()
                sel_end = cursor.selectionEnd()

                start_num = doc.findBlock(sel_start).blockNumber()
                end_block = doc.findBlock(sel_end)
                end_num = end_block.blockNumber()
                if end_num > start_num and (sel_end - end_block.position()) == 0:
                    end_num -= 1

                start_num = max(0, min(start_num, len(self._row_to_doc_idx) - 1))
                end_num = max(0, min(end_num, len(self._row_to_doc_idx) - 1))
                if end_num >= start_num:
                    return (self._row_to_doc_idx[start_num], self._row_to_doc_idx[end_num])
        return None

    def _current_cursor_doc_row(self) -> int:
        editor = self._active_editor()
        block_num = editor.textCursor().blockNumber()
        if self._row_to_doc_idx and 0 <= block_num < len(self._row_to_doc_idx):
            return self._row_to_doc_idx[block_num]
        if 0 <= self._current_hunk_cursor < len(self._hunks):
            return self._hunks[self._current_hunk_cursor].start_row
        return 0

    def _find_hunk_for_doc_row(self, doc_row_idx: int) -> Optional[GitDiffHunk]:
        for h in self._hunks:
            if h.start_row <= doc_row_idx <= h.end_row:
                return h
        if 0 <= self._current_hunk_cursor < len(self._hunks):
            return self._hunks[self._current_hunk_cursor]
        return self._hunks[0] if self._hunks else None

    def _on_gutter_line_merge(self, direction: str, doc_row_idx: int) -> None:
        if not self._doc or self._is_manual_editing or direction != "R2L":
            return
        new_src = self._git_merge.apply_rows_right_to_left(self._doc, {doc_row_idx})
        self._commit_source_merge_result(new_src)

    def _on_gutter_block_menu(self, hunk_idx: int, global_pos: QPoint) -> None:
        if not self._doc or self._is_manual_editing or not (0 <= hunk_idx < len(self._hunks)):
            return
        hunk = self._hunks[hunk_idx]
        menu = QMenu(self)

        act_r2l = menu.addAction(f"Blok #{hunk_idx + 1}: Ambil dari Target → Source")
        menu.addSeparator()
        act_both_l_lf = menu.addAction(f"Blok #{hunk_idx + 1}: Tambah Keduanya ke Source (Source + Target)")
        act_both_l_rf = menu.addAction(f"Blok #{hunk_idx + 1}: Tambah Keduanya ke Source (Target + Source)")

        chosen = menu.exec(global_pos)
        if chosen == act_r2l:
            self._apply_hunk_merge(hunk, "R2L")
        elif chosen == act_both_l_lf:
            self._apply_hunk_merge(hunk, "BOTH", target_side="LEFT", order="LEFT_FIRST")
        elif chosen == act_both_l_rf:
            self._apply_hunk_merge(hunk, "BOTH", target_side="LEFT", order="RIGHT_FIRST")

    def _apply_hunk_merge(
        self,
        hunk: GitDiffHunk,
        direction: str,
        target_side: str = "LEFT",
        order: str = "LEFT_FIRST",
    ) -> None:
        if not self._doc or self._is_manual_editing:
            return
        row_set = set(range(hunk.start_row, hunk.end_row + 1))
        if direction == "R2L":
            new_src = self._git_merge.apply_rows_right_to_left(self._doc, row_set)
            self._commit_source_merge_result(new_src)
        elif direction in ("BOTH", "BOTH_LF", "BOTH_RF"):
            effective_order = "RIGHT_FIRST" if direction == "BOTH_RF" else order
            merged_src = self._git_merge.append_both_rows(
                self._doc,
                hunk.start_row,
                hunk.end_row,
                target_side="LEFT",  # Selalu simpan ke Source
                order=effective_order,  # type: ignore[arg-type]
            )
            self._commit_source_merge_result(merged_src)

    def _merge_cursor_line_or_selection(self, direction: str) -> None:
        if not self._doc or self._is_manual_editing:
            return
        sel_range = self._get_selected_doc_row_range()
        if sel_range is not None:
            start_r, end_r = sel_range
        else:
            r_idx = self._current_cursor_doc_row()
            start_r, end_r = r_idx, r_idx

        row_set = set(range(start_r, end_r + 1))
        if direction == "R2L":
            new_src = self._git_merge.apply_rows_right_to_left(self._doc, row_set)
            self._commit_source_merge_result(new_src)
        elif direction in ("BOTH", "BOTH_LF", "BOTH_RF"):
            effective_order = "RIGHT_FIRST" if direction == "BOTH_RF" else "LEFT_FIRST"
            merged_src = self._git_merge.append_both_rows(
                self._doc,
                start_r,
                end_r,
                target_side="LEFT",
                order=effective_order,  # type: ignore[arg-type]
            )
            self._commit_source_merge_result(merged_src)

    def _merge_active_block_or_selection(
        self,
        direction: str,
        target_side: str = "LEFT",
        order: str = "LEFT_FIRST",
    ) -> None:
        if not self._doc or self._is_manual_editing:
            return

        effective_order = "RIGHT_FIRST" if direction == "BOTH_RF" else order

        # Jika ada seleksi baris manual, terapkan ke rentang yang dipilih (hanya ke Source)
        sel_range = self._get_selected_doc_row_range()
        if sel_range is not None:
            start_r, end_r = sel_range
            row_set = set(range(start_r, end_r + 1))
            if direction == "R2L":
                new_src = self._git_merge.apply_rows_right_to_left(self._doc, row_set)
                self._commit_source_merge_result(new_src)
            elif direction in ("BOTH", "BOTH_LF", "BOTH_RF"):
                merged_src = self._git_merge.append_both_rows(
                    self._doc,
                    start_r,
                    end_r,
                    target_side="LEFT",
                    order=effective_order,  # type: ignore[arg-type]
                )
                self._commit_source_merge_result(merged_src)
            return

        # Jika tidak ada seleksi, terapkan ke seluruh blok/hunk pada posisi kursor
        cur_row = self._current_cursor_doc_row()
        hunk = self._find_hunk_for_doc_row(cur_row)
        if hunk is not None:
            self._apply_hunk_merge(hunk, direction, target_side="LEFT", order=effective_order)

    def _handle_copy_selected_to_clipboard(self) -> None:
        for editor in (self._last_focused_editor, self.left_editor, self.right_editor):
            if editor is not None and editor.textCursor().hasSelection():
                editor.copy_clean_to_clipboard()
                return

    def _set_manual_edit_state(self, editing: bool) -> None:
        self._is_manual_editing = editing

        # Hanya panel kiri (Source) yang boleh diedit; panel kanan (Target) selalu Read-Only
        self.left_editor.setReadOnly(not editing)
        self.right_editor.setReadOnly(True)

        self.left_editor.set_merge_actions_enabled(not editing)
        self.right_editor.set_merge_actions_enabled(not editing)

        self.btn_manual_edit.blockSignals(True)
        self.btn_manual_edit.setChecked(editing)
        # Saat ditekan, kunci tombol Manual Edit agar user menyelesaikan lewat Apply atau Cancel
        self.btn_manual_edit.setEnabled(not editing)
        if editing:
            self.btn_manual_edit.setText("Editing Source...")
            self.btn_manual_edit.setStyleSheet(
                "font-weight: bold; background-color: #FEF3C7; color: #92400E; "
                "border: 1px solid #F59E0B; padding: 4px 10px; border-radius: 4px;"
            )
        else:
            self.btn_manual_edit.setText("Manual Edit Source")
            self.btn_manual_edit.setStyleSheet("")
        self.btn_manual_edit.blockSignals(False)

        self.btn_recompare.setVisible(editing)
        self.btn_cancel_manual_edit.setVisible(editing)

        self.chk_only_diff.setEnabled(not editing)
        self.chk_ignore_ws.setEnabled(not editing)
        self.btn_block_r2l.setEnabled(not editing)
        self.btn_accept_both.setEnabled(not editing)
        self.btn_line_r2l.setEnabled(not editing)
        self.gutter.set_interactive(not editing)
        self._update_undo_redo_buttons()

    def _enter_manual_edit_mode(self) -> None:
        if not self._doc:
            self.btn_manual_edit.setChecked(False)
            return
        if self._is_manual_editing:
            self.left_editor.setFocus()
            return

        if self.chk_only_diff.isChecked():
            self.chk_only_diff.setChecked(False)

        self._manual_edit_backup_sql = self._doc.source_sql
        self._set_manual_edit_state(True)
        self.left_editor.setFocus()

    def _cancel_manual_edits(self) -> None:
        if not self._is_manual_editing:
            return

        if self._doc and self._manual_edit_backup_sql is not None:
            self._doc.source_sql = self._manual_edit_backup_sql
        self._manual_edit_backup_sql = None

        self._set_manual_edit_state(False)
        self._render_document()

    def commit_pending_manual_edits(self) -> None:
        if self._is_manual_editing:
            self._apply_manual_edits()

    @staticmethod
    def _extract_full_clean_sql(editor: DiffPlainTextEdit) -> str:
        clean_lines: list[str] = []
        for raw_line in editor.toPlainText().splitlines():
            if _EMPTY_PAD_LINE_RE.match(raw_line):
                continue
            clean_lines.append(editor.strip_gutter_prefix(raw_line))
        return "\n".join(clean_lines)

    def _apply_manual_edits(self) -> None:
        if not self._doc:
            self._manual_edit_backup_sql = None
            self._set_manual_edit_state(False)
            return

        new_source_sql = self._extract_full_clean_sql(self.left_editor)
        self._manual_edit_backup_sql = None
        self._set_manual_edit_state(False)
        self._commit_source_merge_result(new_source_sql)

    def _sync_vscroll_from_left(self, value: int) -> None:
        if not self._syncing_scroll:
            self._syncing_scroll = True
            self.right_editor.verticalScrollBar().setValue(value)
            self.gutter.update()
            self._syncing_scroll = False

    def _sync_vscroll_from_right(self, value: int) -> None:
        if not self._syncing_scroll:
            self._syncing_scroll = True
            self.left_editor.verticalScrollBar().setValue(value)
            self.gutter.update()
            self._syncing_scroll = False

    def _sync_hscroll_from_left(self, value: int) -> None:
        if not self._syncing_scroll:
            self._syncing_scroll = True
            self.right_editor.horizontalScrollBar().setValue(value)
            self._syncing_scroll = False

    def _sync_hscroll_from_right(self, value: int) -> None:
        if not self._syncing_scroll:
            self._syncing_scroll = True
            self.left_editor.horizontalScrollBar().setValue(value)
            self._syncing_scroll = False