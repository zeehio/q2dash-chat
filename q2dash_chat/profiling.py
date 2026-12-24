"""Bounded, read-only column profiling shared by SQL catalog adapters."""
from __future__ import annotations

from typing import Any, Callable, Iterable

LOW_CARDINALITY_LIMIT = 30
MAX_TOP_N = 50
DEFAULT_TOP_N = 20
MAX_DEFAULT_COLUMNS = 20


class ProfileError(RuntimeError):
    pass


_NUMERIC_MARKERS = ("INT", "FLOAT", "DOUBLE", "NUMERIC", "DECIMAL", "REAL", "NUMBER")
_STRING_MARKERS = ("CHAR", "TEXT", "STRING", "CLOB", "VARCHAR")


def _is_numeric(type_name: str) -> bool:
    upper = (type_name or "").upper()
    return any(marker in upper for marker in _NUMERIC_MARKERS)


def _is_string(type_name: str) -> bool:
    upper = (type_name or "").upper()
    return any(marker in upper for marker in _STRING_MARKERS)


def _value_lookup(row: dict[str, Any], key: str) -> Any:
    if key in row:
        return row[key]
    for name, value in row.items():
        if str(name).lower() == key.lower():
            return value
    return None


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _select_columns(
    all_columns: list[dict[str, Any]],
    requested: list[str] | None,
) -> tuple[list[dict[str, Any]], bool]:
    if not all_columns:
        raise ProfileError("table has no columns to profile")
    if requested is None:
        selected = all_columns[:MAX_DEFAULT_COLUMNS]
        return selected, len(all_columns) > MAX_DEFAULT_COLUMNS
    by_lower = {str(col.get("name", "")).lower(): col for col in all_columns}
    selected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in requested:
        if not isinstance(raw, str) or not raw.strip():
            raise ProfileError("columns must be non-empty column names")
        key = raw.strip().lower()
        if key in seen:
            continue
        if key not in by_lower:
            raise ProfileError(
                f"unknown column {raw!r}; available columns: {', '.join(str(c.get('name')) for c in all_columns)}"
            )
        seen.add(key)
        selected.append(by_lower[key])
    if not selected:
        raise ProfileError("columns must contain at least one column name")
    return selected, False


def profile_table(
    *,
    query: Callable[[str], list[dict[str, Any]]],
    table_sql: str,
    all_columns: list[dict[str, Any]],
    quote_ident: Callable[[str], str],
    length_expr: Callable[[str], str],
    columns: list[str] | None = None,
    top_n: int = DEFAULT_TOP_N,
) -> dict[str, Any]:
    """Return bounded column profiles using aggregate/group-by SQL only."""
    try:
        top_n = int(top_n)
    except (TypeError, ValueError) as exc:
        raise ProfileError("top_n must be an integer between 1 and 50") from exc
    if top_n < 1 or top_n > MAX_TOP_N:
        raise ProfileError(f"top_n must be between 1 and {MAX_TOP_N}")
    selected, truncated_columns = _select_columns(all_columns, columns)
    row = query(f"SELECT COUNT(*) AS row_count FROM {table_sql}")[0]
    row_count = int(_value_lookup(row, "row_count") or 0)
    profiles: dict[str, Any] = {}
    for col in selected:
        name = str(col.get("name", ""))
        type_name = str(col.get("type", ""))
        quoted = quote_ident(name)
        numeric = _is_numeric(type_name)
        stats_sql = (
            f"SELECT COUNT(DISTINCT {quoted}) AS distinct_count, COUNT({quoted}) AS non_null_count, "
            f"MIN({quoted}) AS min_value, MAX({quoted}) AS max_value"
        )
        if numeric:
            stats_sql += f", AVG({quoted}) AS avg_value"
        stats_sql += f" FROM {table_sql}"
        stats = query(stats_sql)[0]
        distinct_count = int(_value_lookup(stats, "distinct_count") or 0)
        non_null_count = int(_value_lookup(stats, "non_null_count") or 0)
        profile: dict[str, Any] = {
            "type": type_name,
            "distinct_count": distinct_count,
            "null_count": max(0, row_count - non_null_count),
            "non_null_count": non_null_count,
        }
        if distinct_count == 0:
            classification = "all_null"
        elif distinct_count == 1:
            classification = "constant"
        elif distinct_count == 2:
            classification = "boolean"
        elif distinct_count <= LOW_CARDINALITY_LIMIT:
            classification = "low_cardinality"
        else:
            classification = "high_cardinality"
        profile["cardinality"] = classification
        value_limit = max(top_n, LOW_CARDINALITY_LIMIT) if distinct_count <= LOW_CARDINALITY_LIMIT else top_n
        if value_limit > 0 and distinct_count > 0:
            value_rows = query(
                f"SELECT {quoted} AS value, COUNT(*) AS count FROM {table_sql} "
                f"WHERE {quoted} IS NOT NULL GROUP BY {quoted} ORDER BY count DESC, value ASC LIMIT {value_limit}"
            )
            profile["values"] = [
                {"value": _json_value(_value_lookup(r, "value")), "count": int(_value_lookup(r, "count") or 0)}
                for r in value_rows
            ]
            profile["truncated"] = len(profile["values"]) < distinct_count
        else:
            profile["values"] = []
            profile["truncated"] = False
        if _is_string(type_name) or not numeric:
            lengths = query(
                f"SELECT MIN({length_expr(quoted)}) AS min_length, MAX({length_expr(quoted)}) AS max_length "
                f"FROM {table_sql} WHERE {quoted} IS NOT NULL"
            )[0]
            min_len = _value_lookup(lengths, "min_length")
            max_len = _value_lookup(lengths, "max_length")
            if max_len is not None:
                profile["min_value_length"] = int(min_len) if min_len is not None else None
                profile["max_value_length"] = int(max_len)
        if numeric:
            summary = {
                "min": _json_value(_value_lookup(stats, "min_value")),
                "max": _json_value(_value_lookup(stats, "max_value")),
            }
            avg = _value_lookup(stats, "avg_value")
            if avg is not None:
                try:
                    summary["mean"] = float(avg)
                except (TypeError, ValueError):
                    summary["mean"] = _json_value(avg)
            profile["numeric_summary"] = summary
        profiles[name] = profile
    result: dict[str, Any] = {
        "row_count": row_count,
        "columns": profiles,
        "truncated_columns": truncated_columns,
    }
    return result
