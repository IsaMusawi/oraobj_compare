from __future__ import annotations

import re
from PySide6.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat, QTextDocument


class OracleSqlHighlighter(QSyntaxHighlighter):
    """Lightweight PL/SQL syntax highlighter for Procedure and Object Type DDL."""

    KEYWORDS = (
        "CREATE", "OR", "REPLACE", "PROCEDURE", "TYPE", "BODY", "AS", "IS",
        "BEGIN", "END", "EXCEPTION", "WHEN", "THEN", "ELSE", "ELSIF", "IF",
        "LOOP", "FOR", "WHILE", "RETURN", "SELECT", "FROM", "WHERE", "INSERT",
        "INTO", "VALUES", "UPDATE", "SET", "DELETE", "DECLARE", "CURSOR",
        "OPEN", "FETCH", "CLOSE", "IN", "OUT", "NOCOPY", "DEFAULT", "NULL",
        "NOT", "AND", "OR", "VARCHAR2", "NUMBER", "DATE", "TIMESTAMP", "CLOB",
        "BLOB", "BOOLEAN", "PLS_INTEGER", "BINARY_INTEGER", "OBJECT", "TABLE",
        "MEMBER", "STATIC", "FUNCTION", "CONSTRUCTOR", "SELF", "RESULT",
    )

    def __init__(self, parent: QTextDocument) -> None:
        super().__init__(parent)
        self._rules: list[tuple[re.Pattern[str], QTextCharFormat]] = []

        kw_fmt = QTextCharFormat()
        kw_fmt.setForeground(QColor("#005CC5"))
        kw_fmt.setFontWeight(QFont.Weight.Bold)
        kw_pattern = r"\b(" + "|".join(self.KEYWORDS) + r")\b"
        self._rules.append((re.compile(kw_pattern, re.IGNORECASE), kw_fmt))

        str_fmt = QTextCharFormat()
        str_fmt.setForeground(QColor("#032F62"))
        self._rules.append((re.compile(r"'[^']*'"), str_fmt))

        num_fmt = QTextCharFormat()
        num_fmt.setForeground(QColor("#005CC5"))
        self._rules.append((re.compile(r"\b\d+(\.\d+)?\b"), num_fmt))

        comment_fmt = QTextCharFormat()
        comment_fmt.setForeground(QColor("#6A737D"))
        comment_fmt.setFontItalic(True)
        self._rules.append((re.compile(r"--[^\n]*"), comment_fmt))

    def highlightBlock(self, text: str) -> None:
        for pattern, fmt in self._rules:
            for match in pattern.finditer(text):
                start, end = match.span()
                self.setFormat(start, end - start, fmt)
