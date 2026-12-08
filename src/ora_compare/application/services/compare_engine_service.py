from __future__ import annotations

import difflib
import re

from ora_compare.domain.models import DiffDocument, DiffOpType, DiffRow


class CompareEngineService:
    """
    Araxis Merge / Beyond Compare style line + intra-line word diff and merge engine.
    """

    _TOKEN_PATTERN = re.compile(r"(\w+|\s+|[^\w\s])")

    @staticmethod
    def normalize_sql(sql_text: str, ignore_trailing_whitespace: bool = True) -> str:
        normalized = sql_text.replace("\r\n", "\n").replace("\r", "\n")
        if ignore_trailing_whitespace:
            lines = [line.rstrip() for line in normalized.split("\n")]
            return "\n".join(lines).strip("\n")
        return normalized

    def _compute_word_spans(
        self, left_line: str, right_line: str
    ) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
        left_tokens = self._TOKEN_PATTERN.findall(left_line)
        right_tokens = self._TOKEN_PATTERN.findall(right_line)

        left_offsets: list[tuple[int, int]] = []
        pos = 0
        for tok in left_tokens:
            left_offsets.append((pos, pos + len(tok)))
            pos += len(tok)

        right_offsets: list[tuple[int, int]] = []
        pos = 0
        for tok in right_tokens:
            right_offsets.append((pos, pos + len(tok)))
            pos += len(tok)

        matcher = difflib.SequenceMatcher(None, left_tokens, right_tokens, autojunk=False)
        left_spans: list[tuple[int, int]] = []
        right_spans: list[tuple[int, int]] = []

        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag in ("replace", "delete") and i1 < i2:
                left_spans.append((left_offsets[i1][0], left_offsets[i2 - 1][1]))
            if tag in ("replace", "insert") and j1 < j2:
                right_spans.append((right_offsets[j1][0], right_offsets[j2 - 1][1]))

        return left_spans, right_spans

    def compare(
        self,
        source_sql: str,
        target_sql: str,
        ignore_trailing_whitespace: bool = True,
    ) -> DiffDocument:
        norm_src = self.normalize_sql(source_sql, ignore_trailing_whitespace)
        norm_tgt = self.normalize_sql(target_sql, ignore_trailing_whitespace)

        if norm_src == norm_tgt:
            src_lines = norm_src.split("\n") if norm_src else []
            rows = [
                DiffRow(
                    left_line_no=idx + 1,
                    left_text=line,
                    right_line_no=idx + 1,
                    right_text=line,
                    op_type=DiffOpType.EQUAL,
                )
                for idx, line in enumerate(src_lines)
            ]
            return DiffDocument(
                source_sql=norm_src,
                target_sql=norm_tgt,
                rows=rows,
                hunk_indices=[],
                is_identical=True,
            )

        src_lines = norm_src.split("\n") if norm_src else []
        tgt_lines = norm_tgt.split("\n") if norm_tgt else []
        matcher = difflib.SequenceMatcher(None, src_lines, tgt_lines, autojunk=False)

        rows: list[DiffRow] = []
        hunk_indices: list[int] = []

        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                for offset in range(i2 - i1):
                    rows.append(
                        DiffRow(
                            left_line_no=i1 + offset + 1,
                            left_text=src_lines[i1 + offset],
                            right_line_no=j1 + offset + 1,
                            right_text=tgt_lines[j1 + offset],
                            op_type=DiffOpType.EQUAL,
                        )
                    )
            elif tag == "replace":
                hunk_indices.append(len(rows))
                max_len = max(i2 - i1, j2 - j1)
                for offset in range(max_len):
                    has_left = (i1 + offset) < i2
                    has_right = (j1 + offset) < j2
                    if has_left and has_right:
                        l_text = src_lines[i1 + offset]
                        r_text = tgt_lines[j1 + offset]
                        l_spans, r_spans = self._compute_word_spans(l_text, r_text)
                        rows.append(
                            DiffRow(
                                left_line_no=i1 + offset + 1,
                                left_text=l_text,
                                right_line_no=j1 + offset + 1,
                                right_text=r_text,
                                op_type=DiffOpType.REPLACE,
                                left_word_spans=l_spans,
                                right_word_spans=r_spans,
                            )
                        )
                    elif has_left:
                        rows.append(
                            DiffRow(
                                left_line_no=i1 + offset + 1,
                                left_text=src_lines[i1 + offset],
                                right_line_no=None,
                                right_text="",
                                op_type=DiffOpType.DELETE,
                            )
                        )
                    else:
                        rows.append(
                            DiffRow(
                                left_line_no=None,
                                left_text="",
                                right_line_no=j1 + offset + 1,
                                right_text=tgt_lines[j1 + offset],
                                op_type=DiffOpType.INSERT,
                            )
                        )
            elif tag == "delete":
                hunk_indices.append(len(rows))
                for offset in range(i2 - i1):
                    rows.append(
                        DiffRow(
                            left_line_no=i1 + offset + 1,
                            left_text=src_lines[i1 + offset],
                            right_line_no=None,
                            right_text="",
                            op_type=DiffOpType.DELETE,
                        )
                    )
            elif tag == "insert":
                hunk_indices.append(len(rows))
                for offset in range(j2 - j1):
                    rows.append(
                        DiffRow(
                            left_line_no=None,
                            left_text="",
                            right_line_no=j1 + offset + 1,
                            right_text=tgt_lines[j1 + offset],
                            op_type=DiffOpType.INSERT,
                        )
                    )

        return DiffDocument(
            source_sql=norm_src,
            target_sql=norm_tgt,
            rows=rows,
            hunk_indices=hunk_indices,
            is_identical=False,
        )

    def copy_left_to_right(self, doc: DiffDocument, row_index: int) -> str:
        """Copies a diff hunk starting at row_index from left (Source) into right (Target)."""
        updated_rows = list(doc.rows)
        start, end = self._find_hunk_bounds(updated_rows, row_index)
        for idx in range(start, end):
            r = updated_rows[idx]
            updated_rows[idx] = DiffRow(
                left_line_no=r.left_line_no,
                left_text=r.left_text,
                right_line_no=r.left_line_no,
                right_text=r.left_text,
                op_type=DiffOpType.EQUAL if r.left_line_no is not None else DiffOpType.DELETE,
            )
        new_right_lines = [r.right_text for r in updated_rows if r.right_line_no is not None]
        return "\n".join(new_right_lines)

    def copy_right_to_left(self, doc: DiffDocument, row_index: int) -> str:
        """Copies a diff hunk starting at row_index from right (Target) into left (Source)."""
        updated_rows = list(doc.rows)
        start, end = self._find_hunk_bounds(updated_rows, row_index)
        for idx in range(start, end):
            r = updated_rows[idx]
            updated_rows[idx] = DiffRow(
                left_line_no=r.right_line_no,
                left_text=r.right_text,
                right_line_no=r.right_line_no,
                right_text=r.right_text,
                op_type=DiffOpType.EQUAL if r.right_line_no is not None else DiffOpType.INSERT,
            )
        new_left_lines = [r.left_text for r in updated_rows if r.left_line_no is not None]
        return "\n".join(new_left_lines)

    @staticmethod
    def _find_hunk_bounds(rows: list[DiffRow], row_index: int) -> tuple[int, int]:
        if not rows or row_index < 0 or row_index >= len(rows):
            return 0, 0
        if rows[row_index].op_type == DiffOpType.EQUAL:
            return row_index, row_index + 1
        start = row_index
        while start > 0 and rows[start - 1].op_type != DiffOpType.EQUAL:
            start -= 1
        end = row_index + 1
        while end < len(rows) and rows[end].op_type != DiffOpType.EQUAL:
            end += 1
        return start, end
