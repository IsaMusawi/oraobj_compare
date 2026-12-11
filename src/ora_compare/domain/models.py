from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Optional


class ObjectType(str, Enum):
    TABLE = "TABLE"
    TYPE = "TYPE"
    FUNCTION = "FUNCTION"
    PROCEDURE = "PROCEDURE"


OBJECT_TYPE_EXPORT_ORDER: dict[str, int] = {
    "TABLE": 1,
    "TYPE": 2,
    "TYPE BODY": 3,
    "FUNCTION": 4,
    "PROCEDURE": 5,
    "PACKAGE": 6,
    "PACKAGE BODY": 7,
    "VIEW": 8,
    "TRIGGER": 9,
}


class LookupStatus(str, Enum):
    FOUND = "FOUND"
    NOT_FOUND = "NOT FOUND"
    ERROR = "ERROR"


class CompareStatus(str, Enum):
    SAME = "SAME"
    DIFFERENT = "DIFFERENT"
    NOT_FOUND = "NOT FOUND"
    NOT_APPLICABLE = "N/A"
    ERROR = "ERROR"


class SchemaStatus(str, Enum):
    NOT_COMPARED = "NOT COMPARED"
    IN_PROGRESS = "IN PROGRESS"
    COMPARED = "COMPARED"
    ERROR = "ERROR"


class DiffOpType(str, Enum):
    EQUAL = "equal"
    REPLACE = "replace"
    INSERT = "insert"
    DELETE = "delete"


@dataclass(slots=True)
class DbConnectionConfig:
    env_name: str
    db_name: str
    host: str
    port: int
    service_name: str
    username: str
    secret_ref: str
    call_timeout_ms: int = 30000


@dataclass(slots=True)
class PrefixMappingRule:
    rule_id: str
    excel_suffixes: list[str]
    target_suffixes: list[str]


@dataclass(slots=True)
class ExcelObjectInput:
    owner: str
    object_name: str
    object_type: Optional[ObjectType] = None
    source_sheet: str = ""
    remark: str = ""
    pic: str = ""


@dataclass(slots=True)
class OracleObjectMetadata:
    owner: str
    object_name: str
    object_type: ObjectType
    status: str = "VALID"


@dataclass(slots=True)
class DiffRow:
    left_line_no: Optional[int]
    left_text: str
    right_line_no: Optional[int]
    right_text: str
    op_type: DiffOpType
    left_word_spans: list[tuple[int, int]] = field(default_factory=list)
    right_word_spans: list[tuple[int, int]] = field(default_factory=list)


@dataclass(slots=True)
class DiffDocument:
    source_sql: str
    target_sql: str
    rows: list[DiffRow]
    hunk_indices: list[int]
    is_identical: bool


@dataclass(slots=True)
class CompareResult:
    owner: str
    excel_object_name: str
    matched_target_name: str
    object_type: str
    source_env: str
    source_db: str
    target_env: str
    target_db: str
    source_status: LookupStatus
    target_status: LookupStatus
    compare_status: CompareStatus
    matched_candidates: list[str] = field(default_factory=list)
    remark: str = ""
    pic: str = ""
    error_message: str = ""
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


@dataclass(slots=True)
class SchemaProgress:
    session_id: str
    schema_name: str
    status: SchemaStatus
    total_objects: int = 0
    processed_objects: int = 0
    error_message: str = ""
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())