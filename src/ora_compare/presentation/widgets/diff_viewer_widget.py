from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ora_compare.application.services.compare_engine_service import CompareEngineService
from ora_compare.domain.models import DiffDocument, DiffOpType, DiffRow
from ora_compare.presentation.widgets.sql_highlighter import OracleSqlHighlighter


class DiffConnectorGutter(QWidget):
    """Draws Araxis Merge style bezier connectors between changed blocks in Left and Right editors."""

    def __init__(self, left_edit: QPlainTextEdit, right_edit: QPlainTextEdit) -> None:
        super().__init__()
        self._left = left_edit
        self._right = right_edit
        self._rows: list[DiffRow] = []
        self.setFixedWidth(28)

    def set_rows(self, rows: list[DiffRow]) -> None:
        self._rows = rows
        self.update()

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#F3F4F6"))

        if not self._rows:
            return

        first_block = self._left.firstVisibleBlock()
        block_num = first_block.blockNumber()
        top = int(self._left.blockBoundingGeometry(first_block).translated(self._left.contentOffset()).top())
        block_height = int(self._left.blockBoundingRect(first_block).height())

        while first_block.isValid() and top <= self.height():
            if block_num < len(self._rows):
                op = self._rows[block_num].op_type
                if op != DiffOpType.EQUAL:
                    color = {
                        DiffOpType.REPLACE: QColor("#F59E0B"),
                        DiffOpType.DELETE: QColor("#EF4444"),
                        DiffOpType.INSERT: QColor("#10B981"),
                    }.get(op, QColor("#9CA3AF"))

                    path = QPainterPath()
                    y1 = top + 2
                    y2 = top + block_height - 2
                    w = self.width()
                    path.moveTo(0, y1)
                    path.cubicTo(w * 0.5, y1, w * 0.5, y1, w, y1)
                    path.lineTo(w, y2)
                    path.cubicTo(w * 0.5, y2, w * 0.5, y2, 0, y2)
                    path.closeSubpath()
                    painter.fillPath(path, color)

            first_block = first_block.next()
            top += block_height
            block_num += 1


class SideBySideDiffViewer(QWidget):
    """Araxis Merge / Beyond Compare inspired side-by-side PL/SQL diff and merge widget."""

    content_merged = Signal(str, str)

    COLOR_ADDED = QColor("#DCFCE7")
    COLOR_REMOVED = QColor("#FEE2E2")
    COLOR_MODIFIED = QColor("#FEF3C7")
    COLOR_WORD_DIFF = QColor("#FBBF24")
    COLOR_EMPTY_PAD = QColor("#F3F4F6")

    def __init__(self, compare_service: CompareEngineService, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._compare_service = compare_service
        self._doc: Optional[DiffDocument] = None
        self._displayed_rows: list[DiffRow] = []
        self._displayed_hunks: list[int] = []
        self._current_hunk_cursor = -1
        self._syncing_scroll = False

        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        toolbar = QHBoxLayout()
        self.btn_prev = QPushButton("Previous Diff")
        self.btn_next = QPushButton("Next Diff")
        self.chk_only_diff = QCheckBox("Show Only Differences")
        self.btn_copy_l2r = QPushButton("Copy Left -> Right")
        self.btn_copy_r2l = QPushButton("Copy Right -> Left")
        self.lbl_hunk_status = QLabel("Diff: 0 / 0")

        toolbar.addWidget(self.btn_prev)
        toolbar.addWidget(self.btn_next)
        toolbar.addWidget(self.chk_only_diff)
        toolbar.addSpacing(12)
        toolbar.addWidget(self.btn_copy_l2r)
        toolbar.addWidget(self.btn_copy_r2l)
        toolbar.addStretch()
        toolbar.addWidget(self.lbl_hunk_status)
        layout.addLayout(toolbar)

        header_bar = QHBoxLayout()
        self.lbl_left_header = QLabel("SOURCE")
        self.lbl_left_header.setStyleSheet("font-weight: bold; padding: 4px; background: #E5E7EB;")
        self.lbl_right_header = QLabel("TARGET")
        self.lbl_right_header.setStyleSheet("font-weight: bold; padding: 4px; background: #E5E7EB;")
        header_bar.addWidget(self.lbl_left_header, 1)
        header_bar.addSpacing(28)
        header_bar.addWidget(self.lbl_right_header, 1)
        layout.addLayout(header_bar)

        mono_font = QFont("Consolas", 10)
        self.left_editor = QPlainTextEdit()
        self.right_editor = QPlainTextEdit()
        for ed in (self.left_editor, self.right_editor):
            ed.setFont(mono_font)
            ed.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
            ed.setReadOnly(True)

        OracleSqlHighlighter(self.left_editor.document())
        OracleSqlHighlighter(self.right_editor.document())

        self.gutter = DiffConnectorGutter(self.left_editor, self.right_editor)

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

        self.btn_prev.clicked.connect(self.previous_difference)
        self.btn_next.clicked.connect(self.next_difference)
        self.chk_only_diff.toggled.connect(self._render_document)
        self.btn_copy_l2r.clicked.connect(self._handle_copy_left_to_right)
        self.btn_copy_r2l.clicked.connect(self._handle_copy_right_to_left)

        self.left_editor.verticalScrollBar().valueChanged.connect(self._sync_vscroll_from_left)
        self.right_editor.verticalScrollBar().valueChanged.connect(self._sync_vscroll_from_right)
        self.left_editor.horizontalScrollBar().valueChanged.connect(self._sync_hscroll_from_left)
        self.right_editor.horizontalScrollBar().valueChanged.connect(self._sync_hscroll_from_right)

    def load_diff(self, left_title: str, right_title: str, source_sql: str, target_sql: str) -> None:
        self.lbl_left_header.setText(left_title)
        self.lbl_right_header.setText(right_title)
        self._doc = self._compare_service.compare(source_sql, target_sql)
        self._current_hunk_cursor = 0 if self._doc.hunk_indices else -1
        self._render_document()

    def _render_document(self) -> None:
        if not self._doc:
            return

        only_diffs = self.chk_only_diff.isChecked()
        rows = (
            [r for r in self._doc.rows if r.op_type != DiffOpType.EQUAL]
            if only_diffs
            else self._doc.rows
        )
        self._displayed_rows = rows

        left_lines: list[str] = []
        right_lines: list[str] = []
        for r in rows:
            l_prefix = f"{r.left_line_no:>5} | " if r.left_line_no is not None else "      | "
            r_prefix = f"{r.right_line_no:>5} | " if r.right_line_no is not None else "      | "
            left_lines.append(f"{l_prefix}{r.left_text}")
            right_lines.append(f"{r_prefix}{r.right_text}")

        self.left_editor.setPlainText("\n".join(left_lines))
        self.right_editor.setPlainText("\n".join(right_lines))
        self.gutter.set_rows(rows)

        self._apply_highlights(rows)
        self._displayed_hunks = self._compute_displayed_hunks(rows)
        self._update_hunk_label()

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

    @staticmethod
    def _make_line_selection(block, color: QColor) -> QTextEdit.ExtraSelection:
        sel = QTextEdit.ExtraSelection()
        sel.format.setBackground(color)
        sel.format.setProperty(QTextCharFormat.Property.FullWidthSelection, True)
        cursor = QTextCursor(block)
        sel.cursor = cursor
        return sel

    @staticmethod
    def _make_span_selection(block, start: int, end: int, color: QColor) -> QTextEdit.ExtraSelection:
        sel = QTextEdit.ExtraSelection()
        sel.format.setBackground(color)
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
        curr = self._current_hunk_cursor + 1 if (0 <= self._current_hunk_cursor < total) else 0
        self.lbl_hunk_status.setText(f"Diff: {curr} / {total}")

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

    def _current_doc_row_index(self) -> int:
        block_num = self.left_editor.textCursor().blockNumber()
        if not self._displayed_rows or block_num >= len(self._displayed_rows):
            return 0
        target_row = self._displayed_rows[block_num]
        if self._doc:
            for idx, r in enumerate(self._doc.rows):
                if r is target_row:
                    return idx
        return 0

    def _handle_copy_left_to_right(self) -> None:
        if not self._doc:
            return
        row_idx = self._current_doc_row_index()
        new_target_sql = self._compare_service.copy_left_to_right(self._doc, row_idx)
        self.load_diff(
            self.lbl_left_header.text(),
            self.lbl_right_header.text(),
            self._doc.source_sql,
            new_target_sql,
        )
        self.content_merged.emit(self._doc.source_sql, new_target_sql)

    def _handle_copy_right_to_left(self) -> None:
        if not self._doc:
            return
        row_idx = self._current_doc_row_index()
        new_source_sql = self._compare_service.copy_right_to_left(self._doc, row_idx)
        self.load_diff(
            self.lbl_left_header.text(),
            self.lbl_right_header.text(),
            new_source_sql,
            self._doc.target_sql,
        )
        self.content_merged.emit(new_source_sql, self._doc.target_sql)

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
