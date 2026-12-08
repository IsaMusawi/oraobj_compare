from __future__ import annotations


class PrefixMappingService:
    """
    Expands Excel object names into target DB candidate names using trailing suffix rules.
    Example:
        object_name = 'USP_CEK_DATA_REU'
        mapping = {'REU': ['REU', 'REU_POTGA', 'REU_POTPEN']}
        -> ['USP_CEK_DATA_REU', 'USP_CEK_DATA_REU_POTGA', 'USP_CEK_DATA_REU_POTPEN']
    """

    def __init__(self, mappings: dict[str, list[str]] | None = None) -> None:
        self._mappings: dict[str, list[str]] = {}
        if mappings:
            self.set_mappings(mappings)

    def set_mappings(self, mappings: dict[str, list[str]]) -> None:
        normalized: dict[str, list[str]] = {}
        for excel_suffix, db_suffixes in mappings.items():
            clean_key = excel_suffix.strip().upper()
            if clean_key:
                normalized[clean_key] = [s.strip().upper() for s in db_suffixes if s.strip()]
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
            candidates.insert(0, clean_name)

        return candidates
