from __future__ import annotations

import threading
import time
from typing import Optional

from PySide6.QtCore import QThread, Signal

from ora_compare.application.use_cases.run_batch_compare import RunBatchCompareUseCase
from ora_compare.domain.models import CompareResult, ExcelObjectInput, SchemaProgress


class BatchCompareWorker(QThread):
    """Runs batch comparison off the Qt GUI thread with ETA tracking and cancellation."""

    progress_updated = Signal(int, int, float, str, object)
    batch_finished = Signal(list)
    batch_failed = Signal(str)

    def __init__(
        self,
        use_case: RunBatchCompareUseCase,
        session_id: str,
        items: list[ExcelObjectInput],
        source_env: str,
        source_db: str,
        target_env: str,
        target_db: str,
        selected_schemas: Optional[set[str]] = None,
    ) -> None:
        super().__init__()
        self._use_case = use_case
        self._session_id = session_id
        self._items = items
        self._source_env = source_env
        self._source_db = source_db
        self._target_env = target_env
        self._target_db = target_db
        self._selected_schemas = selected_schemas
        self._cancel_event = threading.Event()
        self._start_time = 0.0

    def cancel(self) -> None:
        self._cancel_event.set()

    def _handle_progress(
        self, processed: int, total: int, schema_name: str, schema_prog: SchemaProgress
    ) -> None:
        elapsed = max(time.perf_counter() - self._start_time, 0.001)
        if processed > 0 and total >= processed:
            rate = processed / elapsed
            eta_seconds = (total - processed) / rate if rate > 0 else 0.0
        else:
            eta_seconds = 0.0
        self.progress_updated.emit(processed, total, eta_seconds, schema_name, schema_prog)

    def run(self) -> None:
        self._start_time = time.perf_counter()
        try:
            results: list[CompareResult] = self._use_case.execute(
                session_id=self._session_id,
                items=self._items,
                source_env=self._source_env,
                source_db=self._source_db,
                target_env=self._target_env,
                target_db=self._target_db,
                selected_schemas=self._selected_schemas,
                cancel_event=self._cancel_event,
                on_progress=self._handle_progress,
            )
            self.batch_finished.emit(results)
        except Exception as exc:
            self.batch_failed.emit(str(exc))
