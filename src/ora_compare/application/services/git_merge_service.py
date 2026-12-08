from __future__ import annotations

import bisect
import difflib
import re
from dataclasses import dataclass
from typing import Literal

from ora_compare.domain.models import DiffDocument, DiffOpType, DiffRow

MergeTargetSide = Literal["LEFT", "RIGHT"]
MergeBothOrder = Literal["LEFT_FIRST", "RIGHT_FIRST"]


@dataclass
class GitDiffHunk:
    """Representasi satu blok perubahan (hunk) bergaya Git."""

    hunk_index: int
    start_row: int
    end_row: int  # inklusif
    left_start_line: int
    left_count: int
    right_start_line: int
    right_count: int

    @property
    def header(self) -> str:
        return f"@@ -{self.left_start_line},{self.left_count} +{self.right_start_line},{self.right_count} @@"


class GitMergeService:
    """
    Engine diff & merge bergaya Git (Patience anchors + Myers shortest edit script)
    dengan dukungan merge granular per-line, per-block (hunk), dan accept-both.
    """

    @staticmethod
    def _normalize_ws(line: str) -> str:
        return re.sub(r"\s+", " ", line).strip()

    @staticmethod
    def _word_spans(left_text: str, right_text: str) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
        matcher = difflib.SequenceMatcher(None, left_text, right_text, autojunk=False)
        left_spans: list[tuple[int, int]] = []
        right_spans: list[tuple[int, int]] = []
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag != "equal":
                if i2 > i1:
                    left_spans.append((i1, i2))
                if j2 > j1:
                    right_spans.append((j1, j2))
        return left_spans, right_spans

    @staticmethod
    def _patience_anchors(a: list[str], b: list[str]) -> list[tuple[int, int]]:
        """Mencari baris unik yang cocok di kedua sisi sebagai anchor struktural."""
        counts_a: dict[str, int] = {}
        pos_a: dict[str, int] = {}
        for idx, line in enumerate(a):
            if not line.strip():
                continue
            counts_a[line] = counts_a.get(line, 0) + 1
            pos_a[line] = idx

        counts_b: dict[str, int] = {}
        pos_b: dict[str, int] = {}
        for idx, line in enumerate(b):
            if not line.strip():
                continue
            counts_b[line] = counts_b.get(line, 0) + 1
            pos_b[line] = idx

        matches: list[tuple[int, int]] = []
        for line, cnt_a in counts_a.items():
            if cnt_a == 1 and counts_b.get(line, 0) == 1:
                matches.append((pos_a[line], pos_b[line]))

        if not matches:
            return []

        matches.sort(key=lambda pair: pair[1])

        # Longest Increasing Subsequence (LIS) berdasarkan indeks di `a`
        tails: list[int] = []
        tails_match_idx: list[int] = []
        prev_idx: list[int] = [-1] * len(matches)

        for m_idx, (a_idx, _b_idx) in enumerate(matches):
            pos = bisect.bisect_left(tails, a_idx)
            if pos == len(tails):
                tails.append(a_idx)
                tails_match_idx.append(m_idx)
            else:
                tails[pos] = a_idx
                tails_match_idx[pos] = m_idx
            if pos > 0:
                prev_idx[m_idx] = tails_match_idx[pos - 1]

        lis: list[tuple[int, int]] = []
        curr = tails_match_idx[-1]
        while curr != -1:
            lis.append(matches[curr])
            curr = prev_idx[curr]
        lis.reverse()
        return lis

    @classmethod
    def _myers_diff_ops(cls, a: list[str], b: list[str]) -> list[tuple[str, int, int, int, int]]:
        """Algoritma Myers O(ND) untuk menghasilkan edit script minimal."""
        n = len(a)
        m = len(b)
        if n == 0 and m == 0:
            return []
        if n == 0:
            return [("insert", 0, 0, 0, m)]
        if m == 0:
            return [("delete", 0, n, 0, 0)]

        max_d = n + m
        v: dict[int, int] = {1: 0}
        trace: list[dict[int, int]] = []

        for d in range(max_d + 1):
            trace.append(dict(v))
            for k in range(-d, d + 1, 2):
                if k == -d or (k != d and v.get(k - 1, -1) < v.get(k + 1, -1)):
                    x = v.get(k + 1, 0)
                else:
                    x = v.get(k - 1, 0) + 1
                y = x - k
                while x < n and y < m and a[x] == b[y]:
                    x += 1
                    y += 1
                v[k] = x
                if x >= n and y >= m:
                    return cls._backtrack_myers(trace, a, b)

        return [("delete", 0, n, 0, 0), ("insert", n, n, 0, m)]

    @staticmethod
    def _backtrack_myers(
        trace: list[dict[int, int]], a: list[str], b: list[str]
    ) -> list[tuple[str, int, int, int, int]]:
        x = len(a)
        y = len(b)
        raw_ops: list[tuple[str, int, int, int, int]] = []

        for d in range(len(trace) - 1, -1, -1):
            v_prev = trace[d]
            k = x - y
            if k == -d or (k != d and v_prev.get(k - 1, -1) < v_prev.get(k + 1, -1)):
                prev_k = k + 1
            else:
                prev_k = k - 1

            prev_x = v_prev.get(prev_k, 0)
            prev_y = prev_x - prev_k

            if d > 0:
                if prev_k == k + 1:
                    edit_start_x, edit_start_y = prev_x, prev_y + 1
                else:
                    edit_start_x, edit_start_y = prev_x + 1, prev_y

                if x > edit_start_x:
                    raw_ops.append(("equal", edit_start_x, x, edit_start_y, y))

                if prev_k == k + 1:
                    raw_ops.append(("insert", prev_x, prev_x, prev_y, prev_y + 1))
                else:
                    raw_ops.append(("delete", prev_x, prev_x + 1, prev_y, prev_y))

                x, y = prev_x, prev_y
            else:
                if x > 0 and y > 0:
                    raw_ops.append(("equal", 0, x, 0, y))

        raw_ops.reverse()

        # Gabungkan operasi berurutan bertipe sama
        merged: list[tuple[str, int, int, int, int]] = []
        for tag, i1, i2, j1, j2 in raw_ops:
            if merged and merged[-1][0] == tag and merged[-1][2] == i1 and merged[-1][4] == j1:
                prev_tag, pi1, _pi2, pj1, _pj2 = merged[-1]
                merged[-1] = (prev_tag, pi1, i2, pj1, j2)
            else:
                merged.append((tag, i1, i2, j1, j2))
        return merged

    @classmethod
    def _git_opcodes(cls, a: list[str], b: list[str]) -> list[tuple[str, int, int, int, int]]:
        """Patience anchors + Myers diff dengan trim prefix/suffix O(N)."""
        n, m = len(a), len(b)
        prefix = 0
        while prefix < n and prefix < m and a[prefix] == b[prefix]:
            prefix += 1

        suffix = 0
        while (n - suffix - 1) >= prefix and (m - suffix - 1) >= prefix and a[n - suffix - 1] == b[m - suffix - 1]:
            suffix += 1

        ops: list[tuple[str, int, int, int, int]] = []
        if prefix > 0:
            ops.append(("equal", 0, prefix, 0, prefix))

        mid_a = a[prefix : n - suffix]
        mid_b = b[prefix : m - suffix]

        anchors = cls._patience_anchors(mid_a, mid_b)
        cur_a = 0
        cur_b = 0

        for anc_a, anc_b in anchors:
            if cur_a < anc_a or cur_b < anc_b:
                for tag, i1, i2, j1, j2 in cls._myers_diff_ops(mid_a[cur_a:anc_a], mid_b[cur_b:anc_b]):
                    ops.append((tag, prefix + cur_a + i1, prefix + cur_a + i2, prefix + cur_b + j1, prefix + cur_b + j2))
            ops.append(("equal", prefix + anc_a, prefix + anc_a + 1, prefix + anc_b, prefix + anc_b + 1))
            cur_a = anc_a + 1
            cur_b = anc_b + 1

        if cur_a < len(mid_a) or cur_b < len(mid_b):
            for tag, i1, i2, j1, j2 in cls._myers_diff_ops(mid_a[cur_a:], mid_b[cur_b:]):
                ops.append((tag, prefix + cur_a + i1, prefix + cur_a + i2, prefix + cur_b + j1, prefix + cur_b + j2))

        if suffix > 0:
            ops.append(("equal", n - suffix, n, m - suffix, m))

        # Gabungkan kembali opcode bersebelahan dengan tag identik
        coalesced: list[tuple[str, int, int, int, int]] = []
        for tag, i1, i2, j1, j2 in ops:
            if coalesced and coalesced[-1][0] == tag and coalesced[-1][2] == i1 and coalesced[-1][4] == j1:
                pt, pi1, _pi2, pj1, _pj2 = coalesced[-1]
                coalesced[-1] = (pt, pi1, i2, pj1, j2)
            else:
                coalesced.append((tag, i1, i2, j1, j2))
        return coalesced

    def compute_rows_and_hunks(
        self,
        source_sql: str,
        target_sql: str,
        ignore_whitespace: bool = False,
    ) -> tuple[list[DiffRow], list[GitDiffHunk]]:
        src_lines = source_sql.splitlines() if source_sql else []
        tgt_lines = target_sql.splitlines() if target_sql else []

        key_src = [self._normalize_ws(l) for l in src_lines] if ignore_whitespace else src_lines
        key_tgt = [self._normalize_ws(l) for l in tgt_lines] if ignore_whitespace else tgt_lines

        opcodes = self._git_opcodes(key_src, key_tgt)

        # Gabungkan delete + insert yang bersebelahan menjadi satu blok terpadu
        grouped_blocks: list[tuple[str, int, int, int, int]] = []
        idx = 0
        while idx < len(opcodes):
            tag, i1, i2, j1, j2 = opcodes[idx]
            if tag == "equal":
                grouped_blocks.append((tag, i1, i2, j1, j2))
                idx += 1
            else:
                blk_i1, blk_i2 = i1, i2
                blk_j1, blk_j2 = j1, j2
                idx += 1
                while idx < len(opcodes) and opcodes[idx][0] != "equal":
                    _, ni1, ni2, nj1, nj2 = opcodes[idx]
                    blk_i2 = ni2
                    blk_j2 = nj2
                    idx += 1
                grouped_blocks.append(("change", blk_i1, blk_i2, blk_j1, blk_j2))

        rows: list[DiffRow] = []
        hunks: list[GitDiffHunk] = []

        for tag, i1, i2, j1, j2 in grouped_blocks:
            if tag == "equal":
                for offset in range(i2 - i1):
                    l_idx = i1 + offset
                    r_idx = j1 + offset
                    rows.append(
                        DiffRow(
                            op_type=DiffOpType.EQUAL,
                            left_line_no=l_idx + 1,
                            right_line_no=r_idx + 1,
                            left_text=src_lines[l_idx],
                            right_text=tgt_lines[r_idx],
                            left_word_spans=[],
                            right_word_spans=[],
                        )
                    )
            else:
                hunk_start = len(rows)
                del_count = i2 - i1
                ins_count = j2 - j1
                paired = min(del_count, ins_count)

                for k in range(paired):
                    l_txt = src_lines[i1 + k]
                    r_txt = tgt_lines[j1 + k]
                    l_spans, r_spans = self._word_spans(l_txt, r_txt)
                    rows.append(
                        DiffRow(
                            op_type=DiffOpType.REPLACE,
                            left_line_no=i1 + k + 1,
                            right_line_no=j1 + k + 1,
                            left_text=l_txt,
                            right_text=r_txt,
                            left_word_spans=l_spans,
                            right_word_spans=r_spans,
                        )
                    )

                for k in range(paired, del_count):
                    rows.append(
                        DiffRow(
                            op_type=DiffOpType.DELETE,
                            left_line_no=i1 + k + 1,
                            right_line_no=None,
                            left_text=src_lines[i1 + k],
                            right_text="",
                            left_word_spans=[],
                            right_word_spans=[],
                        )
                    )

                for k in range(paired, ins_count):
                    rows.append(
                        DiffRow(
                            op_type=DiffOpType.INSERT,
                            left_line_no=None,
                            right_line_no=j1 + k + 1,
                            left_text="",
                            right_text=tgt_lines[j1 + k],
                            left_word_spans=[],
                            right_word_spans=[],
                        )
                    )

                hunk_end = len(rows) - 1
                hunks.append(
                    GitDiffHunk(
                        hunk_index=len(hunks),
                        start_row=hunk_start,
                        end_row=hunk_end,
                        left_start_line=(i1 + 1) if del_count > 0 else i1,
                        left_count=del_count,
                        right_start_line=(j1 + 1) if ins_count > 0 else j1,
                        right_count=ins_count,
                    )
                )

        return rows, hunks

    @staticmethod
    def apply_rows_left_to_right(doc: DiffDocument, row_indices: set[int]) -> str:
        """Menyamakan/menambah baris terpilih pada `row_indices` dari Left ke Right."""
        new_right_lines: list[str] = []
        for idx, r in enumerate(doc.rows):
            if idx in row_indices:
                if r.left_line_no is not None:
                    new_right_lines.append(r.left_text)
            else:
                if r.right_line_no is not None:
                    new_right_lines.append(r.right_text)
        return "\n".join(new_right_lines)

    @staticmethod
    def apply_rows_right_to_left(doc: DiffDocument, row_indices: set[int]) -> str:
        """Menyamakan/menambah baris terpilih pada `row_indices` dari Right ke Left."""
        new_left_lines: list[str] = []
        for idx, r in enumerate(doc.rows):
            if idx in row_indices:
                if r.right_line_no is not None:
                    new_left_lines.append(r.right_text)
            else:
                if r.left_line_no is not None:
                    new_left_lines.append(r.left_text)
        return "\n".join(new_left_lines)

    @staticmethod
    def append_both_rows(
        doc: DiffDocument,
        start_row: int,
        end_row: int,
        target_side: MergeTargetSide = "RIGHT",
        order: MergeBothOrder = "LEFT_FIRST",
    ) -> str:
        """
        Menambahkan kedua sisi (Accept Both Changes) pada rentang `start_row..end_row`
        tanpa menimpa baris yang sudah ada.
        """
        out_lines: list[str] = []
        idx = 0
        total = len(doc.rows)

        while idx < total:
            if idx == start_row:
                span = doc.rows[start_row : end_row + 1]
                left_part = [r.left_text for r in span if r.left_line_no is not None]
                right_part = [
                    r.right_text
                    for r in span
                    if r.right_line_no is not None and r.op_type != DiffOpType.EQUAL
                ]
                # Jika semua baris dalam span ternyata REPLACE/INSERT, pastikan right_part terisi lengkap
                if not right_part:
                    right_part = [r.right_text for r in span if r.right_line_no is not None]

                if order == "LEFT_FIRST":
                    out_lines.extend(left_part)
                    out_lines.extend(right_part)
                else:
                    out_lines.extend(right_part)
                    out_lines.extend(left_part)
                idx = end_row + 1
            else:
                r = doc.rows[idx]
                if target_side == "RIGHT":
                    if r.right_line_no is not None:
                        out_lines.append(r.right_text)
                else:
                    if r.left_line_no is not None:
                        out_lines.append(r.left_text)
                idx += 1

        return "\n".join(out_lines)