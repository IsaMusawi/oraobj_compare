from __future__ import annotations


class PrefixMappingService:
    """
    Expands Excel object names into target DB candidate names using trailing suffix rules.
    Supports comma-separated multi-prefix keys and comma-separated target DB suffixes.

    Example:
        object_name = 'USP_CEK_DATA_REU_OLD'
        mapping = {'REU, REU_OLD': ['REU', 'REU_POTGA', 'REU_POTPEN']}
        -> ['USP_CEK_DATA_REU', 'USP_CEK_DATA_REU_POTGA', 'USP_CEK_DATA_REU_POTPEN', 'USP_CEK_DATA_REU_OLD']
    """

    def __init__(self, mappings: dict[str, list[str]] | None = None) -> None:
        self._mappings: dict[str, list[str]] = {}
        if mappings:
            self.set_mappings(mappings)

    def set_mappings(self, mappings: dict[str, list[str]]) -> None:
        normalized: dict[str, list[str]] = {}
        for raw_excel_keys, raw_db_suffixes in mappings.items():
            target_tokens: list[str] = []
            for item in raw_db_suffixes:
                for part in str(item).split(","):
                    clean_tgt = part.strip().upper()
                    if clean_tgt and clean_tgt not in target_tokens:
                        target_tokens.append(clean_tgt)

            for key_part in str(raw_excel_keys).split(","):
                clean_key = key_part.strip().upper()
                if clean_key:
                    bucket = normalized.setdefault(clean_key, [])
                    for tgt in target_tokens:
                        if tgt not in bucket:
                            bucket.append(tgt)
        self._mappings = normalized

    def generate_candidates(self, excel_object_name: str) -> list[str]:
        clean_name = excel_object_name.strip().upper()
        if not clean_name:
            return []

        candidates: list[str] = []
        sorted_suffixes = sorted(self._mappings.keys(), key=len, reverse=True)

        for excel_suffix in sorted_suffixes:
            token = f"_{excel_suffix}"
            if clean_name.endswith(token) and len(clean_name) > len(token):
                stem = clean_name[: -len(token)]
                for target_suffix in self._mappings[excel_suffix]:
                    candidate = f"{stem}_{target_suffix}"
                    if candidate not in candidates:
                        candidates.append(candidate)
                break

        if not candidates:
            candidates.append(clean_name)
        elif clean_name not in candidates:
            candidates.append(clean_name)

        return candidates
