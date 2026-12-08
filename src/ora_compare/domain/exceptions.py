from __future__ import annotations


class OraCompareError(Exception):
    """Base exception for the Oracle Object Comparator application."""


class ExcelValidationError(OraCompareError):
    """Raised when the Excel workbook is unreadable, corrupted, or missing required sheets/columns."""


class DatabaseConnectionError(OraCompareError):
    """Raised when connecting to an Oracle Database fails or credentials are invalid."""


class DatabaseQueryTimeoutError(OraCompareError):
    """Raised when an Oracle dictionary query exceeds the configured timeout."""


class CredentialStorageError(OraCompareError):
    """Raised when encrypting, decrypting, or storing credentials fails."""
