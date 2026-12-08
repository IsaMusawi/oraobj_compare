from __future__ import annotations

import logging
import threading
from collections import defaultdict
from datetime import datetime, timezone
from typing import Callable, Optional

from ora_compare.application.services.compare_engine_service import CompareEngineService
from ora_compare.application.services.prefix_mapping_service import PrefixMappingService
from ora_compare.application.services.source_extractor_service import SourceExtractorService
from ora_compare.domain.interfaces import IHistoryRepository, IOracleRepository
from ora_compare.domain.models import (
    CompareResult,
    CompareStatus,
    ExcelObjectInput,
    LookupStatus,
    SchemaProgress,
    SchemaStatus,
)

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int, int, str, SchemaProgress], None]


class RunBatchCompareUseCase:
    """
    Orchestrates multi-schema batch object lookup, prefix expansion, source extraction,
    diff evaluation, and SQLite state persistence with cancellation support.
    """

    def __init__(
        self,
        oracle_repo: IOracleRepository,
        history_repo: IHistoryRepository,
        prefix_service: PrefixMappingService,
        extractor_service: SourceExtractorService,
        compare_service: CompareEngineService,
    ) -> None:
        self._oracle_repo = oracle_repo
        self._history_repo = history_repo
        self._prefix_service = prefix_service
        self._extractor_service = extractor_service
        self._compare_service = compare_service

    def execute(
        self,
        session_id: str,
        items: list[ExcelObjectInput],
        source_env: str,
        source_db: str,
        target_env: str,
        target_db: str,
        selected_schemas: Optional[set[str]] = None,
        cancel_event: Optional[threading.Event] = None,
        on_progress: Optional[ProgressCallback] = None,
    ) -> list[CompareResult]:
        grouped: dict[str, list[ExcelObjectInput]] = defaultdict(list)
        for item in items:
            if selected_schemas and item.owner not in selected_schemas:
                continue
            grouped[item.owner].append(item)

        total_items = sum(len(v) for v in grouped.values())
        processed_total = 0
        all_results: list[CompareResult] = []

        for schema_name, schema_items in grouped.items():
            init_prog = SchemaProgress(
                session_id=session_id,
                schema_name=schema_name,
                status=SchemaStatus.NOT_COMPARED,
                total_objects=len(schema_items),
                processed_objects=0,
            )
            self._history_repo.upsert_schema_progress(init_prog)

        for schema_name, schema_items in grouped.items():
            if cancel_event and cancel_event.is_set():
                logger.warning("Batch compare cancelled before processing schema %s", schema_name)
                break

            in_prog = SchemaProgress(
                session_id=session_id,
                schema_name=schema_name,
                status=SchemaStatus.IN_PROGRESS,
                total_objects=len(schema_items),
                processed_objects=0,
            )
            self._history_repo.upsert_schema_progress(in_prog)
            if on_progress:
                on_progress(processed_total, total_items, schema_name, in_prog)

            try:
                schema_results = self._process_single_schema(
                    schema_name=schema_name,
                    schema_items=schema_items,
                    source_env=source_env,
                    source_db=source_db,
                    target_env=target_env,
                    target_db=target_db,
                    cancel_event=cancel_event,
                    on_item_done=lambda idx, current_prog_base=processed_total: (
                        on_progress(
                            current_prog_base + idx,
                            total_items,
                            schema_name,
                            SchemaProgress(
                                session_id=session_id,
                                schema_name=schema_name,
                                status=SchemaStatus.IN_PROGRESS,
                                total_objects=len(schema_items),
                                processed_objects=idx,
                            ),
                        )
                        if on_progress
                        else None
                    ),
                )
                processed_total += len(schema_results)
                all_results.extend(schema_results)
                self._history_repo.save_compare_results(session_id, schema_results)

                final_status = (
                    SchemaStatus.NOT_COMPARED
                    if (cancel_event and cancel_event.is_set())
                    else SchemaStatus.COMPARED
                )
                done_prog = SchemaProgress(
                    session_id=session_id,
                    schema_name=schema_name,
                    status=final_status,
                    total_objects=len(schema_items),
                    processed_objects=len(schema_results),
                    updated_at=datetime.now(timezone.utc).isoformat(),
                )
                self._history_repo.upsert_schema_progress(done_prog)
                if on_progress:
                    on_progress(processed_total, total_items, schema_name, done_prog)

            except Exception as exc:
                logger.exception("Error comparing schema %s: %s", schema_name, exc)
                err_prog = SchemaProgress(
                    session_id=session_id,
                    schema_name=schema_name,
                    status=SchemaStatus.ERROR,
                    total_objects=len(schema_items),
                    processed_objects=0,
                    error_message=str(exc),
                    updated_at=datetime.now(timezone.utc).isoformat(),
                )
                self._history_repo.upsert_schema_progress(err_prog)
                if on_progress:
                    on_progress(processed_total, total_items, schema_name, err_prog)

        return all_results

    def _process_single_schema(
        self,
        schema_name: str,
        schema_items: list[ExcelObjectInput],
        source_env: str,
        source_db: str,
        target_env: str,
        target_db: str,
        cancel_event: Optional[threading.Event],
        on_item_done: Callable[[int], None],
    ) -> list[CompareResult]:
        source_names = [item.object_name for item in schema_items]
        candidate_map: dict[str, list[str]] = {
            item.object_name: self._prefix_service.generate_candidates(item.object_name)
            for item in schema_items
        }
        all_target_candidates = [
            cand for cand_list in candidate_map.values() for cand in cand_list
        ]

        src_meta_map = self._oracle_repo.find_objects_batch(
            source_env, source_db, schema_name, source_names
        )
        tgt_meta_map = self._oracle_repo.find_objects_batch(
            target_env, target_db, schema_name, all_target_candidates
        )

        self._extractor_service.prefetch_schema(
            source_env, source_db, schema_name, list(src_meta_map.keys())
        )
        self._extractor_service.prefetch_schema(
            target_env, target_db, schema_name, list(tgt_meta_map.keys())
        )

        results: list[CompareResult] = []
        for idx, item in enumerate(schema_items, start=1):
            if cancel_event and cancel_event.is_set():
                break

            src_metas = src_meta_map.get(item.object_name, [])
            if item.object_type:
                src_metas = [m for m in src_metas if m.object_type == item.object_type]

            candidates = candidate_map[item.object_name]
            matched_target_metas = []
            for cand in candidates:
                for m in tgt_meta_map.get(cand, []):
                    if item.object_type and m.object_type != item.object_type:
                        continue
                    matched_target_metas.append(m)

            src_status = LookupStatus.FOUND if src_metas else LookupStatus.NOT_FOUND
            tgt_status = LookupStatus.FOUND if matched_target_metas else LookupStatus.NOT_FOUND

            resolved_type = (
                src_metas[0].object_type.value
                if src_metas
                else (
                    matched_target_metas[0].object_type.value
                    if matched_target_metas
                    else (item.object_type.value if item.object_type else "UNKNOWN")
                )
            )
            matched_names = [m.object_name for m in matched_target_metas]
            primary_target_name = matched_names[0] if matched_names else ""

            if src_status == LookupStatus.NOT_FOUND or tgt_status == LookupStatus.NOT_FOUND:
                cmp_status = (
                    CompareStatus.NOT_FOUND
                    if (src_status == LookupStatus.NOT_FOUND and tgt_status == LookupStatus.NOT_FOUND)
                    else CompareStatus.NOT_APPLICABLE
                )
            else:
                try:
                    src_sql = self._extractor_service.get_source(
                        source_env, source_db, schema_name, item.object_name, resolved_type
                    )
                    tgt_sql = self._extractor_service.get_source(
                        target_env, target_db, schema_name, primary_target_name, resolved_type
                    )
                    diff_doc = self._compare_service.compare(src_sql, tgt_sql)
                    cmp_status = CompareStatus.SAME if diff_doc.is_identical else CompareStatus.DIFFERENT
                except Exception as exc:
                    logger.error("Compare failed for %s.%s: %s", schema_name, item.object_name, exc)
                    cmp_status = CompareStatus.ERROR

            results.append(
                CompareResult(
                    owner=schema_name,
                    excel_object_name=item.object_name,
                    matched_target_name=primary_target_name,
                    object_type=resolved_type,
                    source_env=source_env,
                    source_db=source_db,
                    target_env=target_env,
                    target_db=target_db,
                    source_status=src_status,
                    target_status=tgt_status,
                    compare_status=cmp_status,
                    matched_candidates=matched_names,
                    remark=item.remark,
                    pic=item.pic,
                )
            )

            if idx % 25 == 0 or idx == len(schema_items):
                on_item_done(idx)

        return results
