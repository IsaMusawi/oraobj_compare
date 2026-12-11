from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable


@dataclass(frozen=True)
class _NormalizedRule:
    excel_suffixes: tuple[str, ...]
    target_suffixes: tuple[str, ...]


class PrefixMappingService:
    """
    Menghasilkan kandidat nama object pada Target DB dengan cara:
    1. Membersihkan nama object dari trailing Excel suffix (longest-match first).
    2. Menyertakan nama asli, nama dasar tanpa suffix, dan kombinasi base_name + target_suffix.
    """

    def __init__(self, mappings: Any = None) -> None:
        self._rules: list[_NormalizedRule] = []
        if mappings:
            self.set_mappings(mappings)

    @staticmethod
    def _clean_suffix_list(items: Iterable[str]) -> tuple[str, ...]:
        seen: list[str] = []
        for raw in items:
            cleaned = str(raw).strip().upper().lstrip("_")
            if cleaned and cleaned not in seen:
                seen.append(cleaned)
        return tuple(seen)

    def set_mappings(self, mappings: Any) -> None:
        normalized: list[_NormalizedRule] = []
        if not mappings:
            self._rules = []
            return

        if isinstance(mappings, dict):
            for excel_key, target_vals in mappings.items():
                ex_list = self._clean_suffix_list([excel_key])
                tgt_list = self._clean_suffix_list(target_vals or [])
                if ex_list or tgt_list:
                    normalized.append(_NormalizedRule(excel_suffixes=ex_list, target_suffixes=tgt_list))
        else:
            for item in mappings:
                if hasattr(item, "excel_suffixes") and hasattr(item, "target_suffixes"):
                    ex_list = self._clean_suffix_list(item.excel_suffixes or [])
                    tgt_list = self._clean_suffix_list(item.target_suffixes or [])
                elif isinstance(item, (tuple, list)) and len(item) == 2:
                    ex_list = self._clean_suffix_list(item[0] or [])
                    tgt_list = self._clean_suffix_list(item[1] or [])
                else:
                    continue

                if ex_list or tgt_list:
                    normalized.append(_NormalizedRule(excel_suffixes=ex_list, target_suffixes=tgt_list))

        self._rules = normalized

    def _resolve_base_and_rules(self, clean_name: str) -> tuple[str, list[_NormalizedRule]]:
        """
        Menghapus Excel suffix terpanjang yang cocok di akhir `clean_name`.
        Jika tidak ada Excel suffix yang cocok, kembalikan `clean_name` apa adanya
        beserta semua rule yang terdaftar agar tetap dicek dengan target_suffixes.
        """
        suffix_pairs: list[tuple[str, _NormalizedRule]] = []
        for rule in self._rules:
            for ex_suffix in rule.excel_suffixes:
                suffix_pairs.append((ex_suffix, rule))

        # Urutkan dari suffix terpanjang agar REU_POTPEN dicek sebelum REU
        suffix_pairs.sort(key=lambda pair: len(pair[0]), reverse=True)

        for ex_suffix, _rule in suffix_pairs:
            token = f"_{ex_suffix}"
            if clean_name.endswith(token) and len(clean_name) > len(token):
                base_name = clean_name[: -len(token)]
                matched_rules = [r for r in self._rules if ex_suffix in r.excel_suffixes]
                return base_name, matched_rules

        return clean_name, list(self._rules)

    def strip_excel_suffix(self, object_name: str) -> str:
        clean_name = object_name.strip().upper()
        if not clean_name:
            return ""
        base_name, _ = self._resolve_base_and_rules(clean_name)
        return base_name

    extract_base_name = strip_excel_suffix

    def resolve_candidates(self, object_name: str) -> list[str]:
        clean_name = object_name.strip().upper()
        if not clean_name:
            return []

        base_name, applicable_rules = self._resolve_base_and_rules(clean_name)

        candidates: list[str] = []

        def _add(name: str) -> None:
            if name and name not in candidates:
                candidates.append(name)

        # 1. Nama persis seperti di Excel
        _add(clean_name)

        # 2. Nama dasar yang sudah terbebas dari Excel suffix (tanpa suffix)
        _add(base_name)

        # 3. Nama dasar + setiap Target DB suffix
        for rule in applicable_rules:
            for tgt_suffix in rule.target_suffixes:
                _add(f"{base_name}_{tgt_suffix}")

        return candidates

    # Alias untuk menjaga kompatibilitas jika caller menggunakan nama method lain
    get_target_candidates = resolve_candidates
    generate_candidates = resolve_candidates
    build_candidates = resolve_candidates