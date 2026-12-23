"""Spreadsheet formula-injection-safe CSV export helpers."""

from __future__ import annotations

import csv
import io
from typing import Any, Iterable

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def sanitize_csv_cell(value: Any) -> str:
    """Escape cell values that could execute formulas in spreadsheet applications.

    Args:
        value: Arbitrary cell value.

    Returns:
        CSV-safe string value.
    """
    if value is None:
        return ""
    text = str(value)
    if text and text[0] in _FORMULA_PREFIXES:
        return f"'{text}"
    return text


def render_safe_csv(headers: list[str], rows: Iterable[list[Any]]) -> str:
    """Render headers and rows into a formula-safe UTF-8 CSV string.

    Args:
        headers: Column header labels.
        rows: Iterable of row value sequences.

    Returns:
        Complete CSV text.
    """
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([sanitize_csv_cell(h) for h in headers])
    for row in rows:
        writer.writerow([sanitize_csv_cell(cell) for cell in row])
    return buf.getvalue()
