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
    action_type: str  # "LINE_L2R" | "LINE_R2L" | "BLOCK_MENU"
    doc_row_idx: int
    hunk_idx: int
    tooltip: str


class DiffPlainTextEdit(QPlainTextEdit):
    """QPlainTextEdit dengan copy SQL bersih serta context menu Git Merge per-line & per-block."""

    merge_line_requested = Signal(str)  # "L2R" | "R2L" | "BOTH"
    merge_block_requested = Signal(str)  # "L2R" | "R2L" | "BOTH"

    def __init__(self, side_label: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._side_label = side_label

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

        act_l2r_line = QAction(f"Git Merge ({scope_label}): Left → Right", self)
        act_l2r_line.triggered.connect(lambda: self.merge_line_requested.emit("L2R"))
        menu.addAction(act_l2r_line)

        act_r2l_line = QAction(f"Git Merge ({scope_label}): Right → Left", self)
        act_r2l_line.triggered.connect(lambda: self.merge_line_requested.emit("R2L"))
        menu.addAction(act_r2l_line)

        act_both_line = QAction(f"Git Merge ({scope_label}): Add Both to Right (+)", self)
        act_both_line.triggered.connect(lambda: self.merge_line_requested.emit("BOTH"))
        menu.addAction(act_both_line)

        menu.addSeparator()

        act_l2r_blk = QAction("Git Merge (Entire Block): Left → Right", self)
        act_l2r_blk.triggered.connect(lambda: self.merge_block_requested.emit("L2R"))
        menu.addAction(act_l2r_blk)

        act_r2l_blk = QAction("Git Merge (Entire Block): Right → Left", self)
        act_r2l_blk.triggered.connect(lambda: self.merge_block_requested.emit("R2L"))
        menu.addAction(act_r2l_blk)

        act_both_blk = QAction("Git Merge (Entire Block): Add Both to Right (+)", self)
        act_both_blk.triggered.connect(lambda: self.merge_block_requested.emit("BOTH"))
        menu.addAction(act_both_blk)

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
    Gutter tengah interaktif bergaya VS Code Git Merge:
    - Tombol `→` dan `←` pada setiap baris diff untuk merge per-line
    - Badge `[B#]` pada awal setiap blok untuk merge / add-both per-block
    """

    line_merge_clicked = Signal(str, int)  # ("L2R" | "R2L", doc_row_idx)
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

        self.setFixedWidth(68)
        self.setMouseTracking(True)

    def set_interactive(self, enabled: bool) -> None:
        self._interactive = enabled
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

                        # 1. Tombol Per-Line Left -> Right (`→`)
                        r_l2r = QRect(4, btn_y, 18, btn_h)
                        self._hit_targets.append(
                            _GutterHitTarget(
                                rect=r_l2r,
                                action_type="LINE_L2R",
                                doc_row_idx=doc_idx,
                                hunk_idx=hunk_idx,
                                tooltip="Samakan/tambah 1 baris ini: Left → Right",
                            )
                        )
                        self._draw_gutter_button(painter, r_l2r, "→", "#93C5FD")

                        # 2. Badge Blok (`B1`, `B2`, ...) pada baris pertama blok
                        hunk = self._hunk_by_start_doc_row.get(doc_idx)
                        if hunk is not None:
                            r_blk = QRect(23, btn_y, 22, btn_h)
                            self._hit_targets.append(
                                _GutterHitTarget(
                                    rect=r_blk,
                                    action_type="BLOCK_MENU",
                                    doc_row_idx=doc_idx,
                                    hunk_idx=hunk.hunk_index,
                                    tooltip=f"Aksi Blok #{hunk.hunk_index + 1} ({hunk.header})",
                                )
                            )
                            self._draw_gutter_button(
                                painter, r_blk, f"B{hunk.hunk_index + 1}", "#FDE68A", bg="#374151"
                            )

                        # 3. Tombol Per-Line Right -> Left (`←`)
                        r_r2l = QRect(w - 22, btn_y, 18, btn_h)
                        self._hit_targets.append(
                            _GutterHitTarget(
                                rect=r_r2l,
                                action_type="LINE_R2L",
                                doc_row_idx=doc_idx,
                                hunk_idx=hunk_idx,
                                tooltip="Samakan/tambah 1 baris ini: Right → Left",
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
                    if target.action_type == "LINE_L2R":
                        self.line_merge_clicked.emit("L2R", target.doc_row_idx)
                    elif target.action_type == "LINE_R2L":
                        self.line_merge_clicked.emit("R2L", target.doc_row_idx)
                    elif target.action_type == "BLOCK_MENU":
                        self.block_menu_clicked.emit(target.hunk_idx, event.globalPosition().toPoint())
                    return
        super().mousePressEvent(event)


class SideBySideDiffViewer(QWidget):
    """VS Code Git Diff / Merge inspired side-by-side PL/SQL diff and merge widget."""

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

        # Undo / Redo stack untuk proses Git Merge
        self._undo_stack: list[tuple[str, str]] = []
        self._redo_stack: list[tuple[str, str]] = []

        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        # Toolbar utama Git Diff & Merge
        toolbar = QHBoxLayout()
        self.btn_prev = QPushButton("◀ Prev Block")
        self.btn_next = QPushButton("Next Block ▶")
        self.chk_only_diff = QCheckBox("Only Diffs")
        self.chk_ignore_ws = QCheckBox("Ignore Whitespace (-w)")

        # Aksi Per-Block (atau Range Terpilih)
        self.btn_block_l2r = QPushButton("Accept Block →")
        self.btn_block_l2r.setToolTip("Samakan seluruh blok aktif (atau baris terpilih) dari Left ke Right")
        self.btn_block_r2l = QPushButton("← Accept Block")
        self.btn_block_r2l.setToolTip("Samakan seluruh blok aktif (atau baris terpilih) dari Right ke Left")

        self.btn_accept_both = QToolButton()
        self.btn_accept_both.setText("Accept Both (+)")
        self.btn_accept_both.setToolTip("Tambahkan kedua perubahan (Left + Right) tanpa saling menimpa")
        self.btn_accept_both.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        both_menu = QMenu(self.btn_accept_both)
        act_both_r_lf = both_menu.addAction("Add Both to Right (Left + Right)")
        act_both_r_rf = both_menu.addAction("Add Both to Right (Right + Left)")
        both_menu.addSeparator()
        act_both_l_lf = both_menu.addAction("Add Both to Left (Left + Right)")
        act_both_l_rf = both_menu.addAction("Add Both to Left (Right + Left)")
        self.btn_accept_both.setMenu(both_menu)

        # Aksi Per-Line
        self.btn_line_l2r = QPushButton("Line →")
        self.btn_line_l2r.setToolTip("Samakan/tambah 1 baris pada posisi kursor: Left → Right")
        self.btn_line_r2l = QPushButton("← Line")
        self.btn_line_r2l.setToolTip("Samakan/tambah 1 baris pada posisi kursor: Right → Left")

        # Undo / Redo & Copy / Manual Edit
        self.btn_undo = QPushButton("Undo")
        self.btn_undo.setEnabled(False)
        self.btn_undo.setToolTip("Batalkan langkah merge terakhir (Ctrl+Z)")
        self.btn_redo = QPushButton("Redo")
        self.btn_redo.setEnabled(False)
        self.btn_redo.setToolTip("Ulangi langkah merge (Ctrl+Y)")

        self.btn_copy_selected = QPushButton("Copy Selected")
        self.btn_copy_selected.setToolTip("Copy teks SQL yang diblok ke clipboard tanpa nomor baris (Ctrl+C)")

        self.btn_manual_edit = QPushButton("Manual Edit")
        self.btn_manual_edit.setCheckable(True)
        self.btn_manual_edit.setToolTip("Aktifkan mode edit bebas untuk merge/copy-paste manual")
        self.btn_recompare = QPushButton("Apply & Re-Compare")
        self.btn_recompare.setVisible(False)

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
        toolbar.addWidget(self.btn_block_l2r)
        toolbar.addWidget(self.btn_block_r2l)
        toolbar.addWidget(self.btn_accept_both)

        toolbar.addSpacing(8)
        toolbar.addWidget(self.btn_line_l2r)
        toolbar.addWidget(self.btn_line_r2l)

        toolbar.addSpacing(8)
        toolbar.addWidget(self.btn_undo)
        toolbar.addWidget(self.btn_redo)
        toolbar.addWidget(self.btn_copy_selected)
        toolbar.addWidget(self.btn_manual_edit)
        toolbar.addWidget(self.btn_recompare)
        toolbar.addStretch()
        toolbar.addWidget(self.lbl_hunk_status)
        layout.addLayout(toolbar)

        header_bar = QHBoxLayout()
        self.lbl_left_header = QLabel("SOURCE")
        self.lbl_left_header.setStyleSheet("font-weight: bold; padding: 4px; background: #E5E7EB; color: #111827;")
        self.lbl_right_header = QLabel("TARGET")
        self.lbl_right_header.setStyleSheet("font-weight: bold; padding: 4px; background: #E5E7EB; color: #111827;")
        header_bar.addWidget(self.lbl_left_header, 1)
        header_bar.addSpacing(68)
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

        self.btn_block_l2r.clicked.connect(lambda: self._merge_active_block_or_selection("L2R"))
        self.btn_block_r2l.clicked.connect(lambda: self._merge_active_block_or_selection("R2L"))
        self.btn_accept_both.clicked.connect(
            lambda: self._merge_active_block_or_selection("BOTH", target_side="RIGHT", order="LEFT_FIRST")
        )
        act_both_r_lf.triggered.connect(
            lambda: self._merge_active_block_or_selection("BOTH", target_side="RIGHT", order="LEFT_FIRST")
        )
        act_both_r_rf.triggered.connect(
            lambda: self._merge_active_block_or_selection("BOTH", target_side="RIGHT", order="RIGHT_FIRST")
        )
        act_both_l_lf.triggered.connect(
            lambda: self._merge_active_block_or_selection("BOTH", target_side="LEFT", order="LEFT_FIRST")
        )
        act_both_l_rf.triggered.connect(
            lambda: self._merge_active_block_or_selection("BOTH", target_side="LEFT", order="RIGHT_FIRST")
        )

        self.btn_line_l2r.clicked.connect(lambda: self._merge_cursor_line_or_selection("L2R"))
        self.btn_line_r2l.clicked.connect(lambda: self._merge_cursor_line_or_selection("R2L"))

        self.btn_undo.clicked.connect(self._undo_merge)
        self.btn_redo.clicked.connect(self._redo_merge)
        self.btn_copy_selected.clicked.connect(self._handle_copy_selected_to_clipboard)
        self.btn_manual_edit.toggled.connect(self._toggle_manual_edit_mode)
        self.btn_recompare.clicked.connect(self._apply_manual_edits)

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
        if not self.btn_manual_edit.isChecked():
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
        if self.btn_manual_edit.isChecked():
            self.btn_manual_edit.blockSignals(True)
            self.btn_manual_edit.setChecked(False)
            self.btn_manual_edit.blockSignals(False)
            self._set_editors_editable(False)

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
    # Git Merge Operations (Per-Line, Per-Block, Per-Selection, Accept Both)
    # -------------------------------------------------------------------------

    def _commit_merge_result(self, new_source_sql: str, new_target_sql: str) -> None:
        if not self._doc:
            return
        if new_source_sql == self._doc.source_sql and new_target_sql == self._doc.target_sql:
            return

        self._undo_stack.append((self._doc.source_sql, self._doc.target_sql))
        self._redo_stack.clear()
        self._update_undo_redo_buttons()

        self.load_diff(
            self.lbl_left_header.text(),
            self.lbl_right_header.text(),
            new_source_sql,
            new_target_sql,
            preserve_history=True,
        )
        self.content_merged.emit(new_source_sql, new_target_sql)

    def _undo_merge(self) -> None:
        if not self._doc or not self._undo_stack:
            return
        self._redo_stack.append((self._doc.source_sql, self._doc.target_sql))
        prev_src, prev_tgt = self._undo_stack.pop()
        self._update_undo_redo_buttons()

        self.load_diff(
            self.lbl_left_header.text(),
            self.lbl_right_header.text(),
            prev_src,
            prev_tgt,
            preserve_history=True,
        )
        self.content_merged.emit(prev_src, prev_tgt)

    def _redo_merge(self) -> None:
        if not self._doc or not self._redo_stack:
            return
        self._undo_stack.append((self._doc.source_sql, self._doc.target_sql))
        next_src, next_tgt = self._redo_stack.pop()
        self._update_undo_redo_buttons()

        self.load_diff(
            self.lbl_left_header.text(),
            self.lbl_right_header.text(),
            next_src,
            next_tgt,
            preserve_history=True,
        )
        self.content_merged.emit(next_src, next_tgt)

    def _update_undo_redo_buttons(self) -> None:
        self.btn_undo.setEnabled(bool(self._undo_stack))
        self.btn_redo.setEnabled(bool(self._redo_stack))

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
        if not self._doc:
            return
        if direction == "L2R":
            new_tgt = self._git_merge.apply_rows_left_to_right(self._doc, {doc_row_idx})
            self._commit_merge_result(self._doc.source_sql, new_tgt)
        elif direction == "R2L":
            new_src = self._git_merge.apply_rows_right_to_left(self._doc, {doc_row_idx})
            self._commit_merge_result(new_src, self._doc.target_sql)

    def _on_gutter_block_menu(self, hunk_idx: int, global_pos: QPoint) -> None:
        if not self._doc or not (0 <= hunk_idx < len(self._hunks)):
            return
        hunk = self._hunks[hunk_idx]
        menu = QMenu(self)

        act_l2r = menu.addAction(f"Blok #{hunk_idx + 1}: Samakan Left → Right")
        act_r2l = menu.addAction(f"Blok #{hunk_idx + 1}: Samakan Right → Left")
        menu.addSeparator()
        act_both_r = menu.addAction(f"Blok #{hunk_idx + 1}: Tambah Keduanya ke Right (Left + Right)")
        act_both_l = menu.addAction(f"Blok #{hunk_idx + 1}: Tambah Keduanya ke Left (Left + Right)")

        chosen = menu.exec(global_pos)
        if chosen == act_l2r:
            self._apply_hunk_merge(hunk, "L2R")
        elif chosen == act_r2l:
            self._apply_hunk_merge(hunk, "R2L")
        elif chosen == act_both_r:
            self._apply_hunk_merge(hunk, "BOTH", target_side="RIGHT", order="LEFT_FIRST")
        elif chosen == act_both_l:
            self._apply_hunk_merge(hunk, "BOTH", target_side="LEFT", order="LEFT_FIRST")

    def _apply_hunk_merge(
        self,
        hunk: GitDiffHunk,
        direction: str,
        target_side: str = "RIGHT",
        order: str = "LEFT_FIRST",
    ) -> None:
        if not self._doc:
            return
        row_set = set(range(hunk.start_row, hunk.end_row + 1))
        if direction == "L2R":
            new_tgt = self._git_merge.apply_rows_left_to_right(self._doc, row_set)
            self._commit_merge_result(self._doc.source_sql, new_tgt)
        elif direction == "R2L":
            new_src = self._git_merge.apply_rows_right_to_left(self._doc, row_set)
            self._commit_merge_result(new_src, self._doc.target_sql)
        elif direction == "BOTH":
            merged = self._git_merge.append_both_rows(
                self._doc,
                hunk.start_row,
                hunk.end_row,
                target_side=target_side,  # type: ignore[arg-type]
                order=order,  # type: ignore[arg-type]
            )
            if target_side == "RIGHT":
                self._commit_merge_result(self._doc.source_sql, merged)
            else:
                self._commit_merge_result(merged, self._doc.target_sql)

    def _merge_cursor_line_or_selection(self, direction: str) -> None:
        if not self._doc:
            return
        sel_range = self._get_selected_doc_row_range()
        if sel_range is not None:
            start_r, end_r = sel_range
        else:
            r_idx = self._current_cursor_doc_row()
            start_r, end_r = r_idx, r_idx

        row_set = set(range(start_r, end_r + 1))
        if direction == "L2R":
            new_tgt = self._git_merge.apply_rows_left_to_right(self._doc, row_set)
            self._commit_merge_result(self._doc.source_sql, new_tgt)
        elif direction == "R2L":
            new_src = self._git_merge.apply_rows_right_to_left(self._doc, row_set)
            self._commit_merge_result(new_src, self._doc.target_sql)
        elif direction == "BOTH":
            merged = self._git_merge.append_both_rows(self._doc, start_r, end_r, target_side="RIGHT")
            self._commit_merge_result(self._doc.source_sql, merged)

    def _merge_active_block_or_selection(
        self,
        direction: str,
        target_side: str = "RIGHT",
        order: str = "LEFT_FIRST",
    ) -> None:
        if not self._doc:
            return

        # Jika ada seleksi baris manual, terapkan ke rentang yang dipilih
        sel_range = self._get_selected_doc_row_range()
        if sel_range is not None:
            start_r, end_r = sel_range
            row_set = set(range(start_r, end_r + 1))
            if direction == "L2R":
                new_tgt = self._git_merge.apply_rows_left_to_right(self._doc, row_set)
                self._commit_merge_result(self._doc.source_sql, new_tgt)
            elif direction == "R2L":
                new_src = self._git_merge.apply_rows_right_to_left(self._doc, row_set)
                self._commit_merge_result(new_src, self._doc.target_sql)
            elif direction == "BOTH":
                merged = self._git_merge.append_both_rows(
                    self._doc,
                    start_r,
                    end_r,
                    target_side=target_side,  # type: ignore[arg-type]
                    order=order,  # type: ignore[arg-type]
                )
                if target_side == "RIGHT":
                    self._commit_merge_result(self._doc.source_sql, merged)
                else:
                    self._commit_merge_result(merged, self._doc.target_sql)
            return

        # Jika tidak ada seleksi, terapkan ke seluruh blok/hunk pada posisi kursor
        cur_row = self._current_cursor_doc_row()
        hunk = self._find_hunk_for_doc_row(cur_row)
        if hunk is not None:
            self._apply_hunk_merge(hunk, direction, target_side=target_side, order=order)

    def _handle_copy_selected_to_clipboard(self) -> None:
        for editor in (self._last_focused_editor, self.left_editor, self.right_editor):
            if editor is not None and editor.textCursor().hasSelection():
                editor.copy_clean_to_clipboard()
                return

    def _set_editors_editable(self, editable: bool) -> None:
        self.left_editor.setReadOnly(not editable)
        self.right_editor.setReadOnly(not editable)
        self.btn_recompare.setVisible(editable)
        self.chk_only_diff.setEnabled(not editable)
        self.chk_ignore_ws.setEnabled(not editable)
        self.btn_block_l2r.setEnabled(not editable)
        self.btn_block_r2l.setEnabled(not editable)
        self.btn_accept_both.setEnabled(not editable)
        self.btn_line_l2r.setEnabled(not editable)
        self.btn_line_r2l.setEnabled(not editable)
        self.gutter.set_interactive(not editable)

        if editable:
            self.btn_manual_edit.setStyleSheet("font-weight: bold; background-color: #FEF3C7; color: #111827;")
        else:
            self.btn_manual_edit.setStyleSheet("")

    def _toggle_manual_edit_mode(self, checked: bool) -> None:
        if checked:
            if self.chk_only_diff.isChecked():
                self.chk_only_diff.setChecked(False)
            self._set_editors_editable(True)
        else:
            self._apply_manual_edits()

    def commit_pending_manual_edits(self) -> None:
        if self.btn_manual_edit.isChecked():
            self.btn_manual_edit.setChecked(False)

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
            self._set_editors_editable(False)
            return

        new_source_sql = self._extract_full_clean_sql(self.left_editor)
        new_target_sql = self._extract_full_clean_sql(self.right_editor)
        self._commit_merge_result(new_source_sql, new_target_sql)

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