"""Initial assistant message: available tables and starter dashboard topics."""
from __future__ import annotations

import os
import re
import unicodedata
from typing import Any

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "data", "datos", "dashboard",
    "de", "del", "demo", "draft", "el", "en", "es", "explorer", "for", "from", "in",
    "is", "it", "la", "las", "lo", "los", "my", "new", "nuevo", "of", "on", "or",
    "para", "por", "report", "resumen", "sobre", "the", "to", "un", "una", "view",
    "vista", "with", "y", "your", "panel", "analysis", "analisis", "app",
}
_GENERIC_TITLES = {
    "dashboard", "new dashboard", "my dashboard", "untitled", "untitled dashboard",
    "test", "testing", "demo", "draft", "sample", "prueba", "borrador", "nuevo dashboard",
}
_SYNONYMS = {
    "venta": "sales", "ventas": "sales", "ingreso": "revenue", "ingresos": "revenue",
    "cliente": "customer", "clientes": "customer", "pedido": "order", "pedidos": "order",
    "producto": "product", "productos": "product", "categoria": "category",
    "categorias": "category", "region": "region", "regiones": "region",
    "fecha": "date", "fechas": "date", "gasto": "expense", "gastos": "expense",
    "beneficio": "profit", "beneficios": "profit", "empleado": "employee",
    "empleados": "employee", "tienda": "store", "tiendas": "store",
}
_NUMERIC_TYPE = re.compile(r"(INT|NUM|DEC|REAL|FLOA|DOUB|MONEY|CURRENCY|PERCENT|RATIO)", re.IGNORECASE)
_DATE_TYPE = re.compile(r"(DATE|TIME|TIMESTAMP|INTERVAL)", re.IGNORECASE)
_TEXT_TYPE = re.compile(r"(CHAR|TEXT|STRING|CLOB|UUID|BOOL|ENUM)", re.IGNORECASE)
_ID_NAME = re.compile(r"(^id$|^id_|_id$|^key$|_key$)", re.IGNORECASE)
_MEASURE_NAME = re.compile(
    r"(amount|total|revenue|price|cost|qty|quantity|count|value|sales|profit|margin|score|number|sum|ingresos|ventas|gasto|beneficio)",
    re.IGNORECASE,
)
_DATE_NAME = re.compile(r"(date|time|timestamp|_at$|^day$|^month$|^year$|fecha)", re.IGNORECASE)


def _ascii_lower(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode("ascii")
    return normalized.lower()


def _canon(word: str) -> str:
    word = _SYNONYMS.get(word, word)
    if len(word) > 4 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    return _SYNONYMS.get(word, word)


def _words(value: str) -> list[str]:
    tokens: list[str] = []
    for raw in re.split(r"[^a-z0-9]+", _ascii_lower(value)):
        if len(raw) < 2:
            continue
        token = _canon(raw)
        if token not in tokens:
            tokens.append(token)
    return tokens


def _theme_tokens(title: str, subtitle: str = "") -> list[str]:
    tokens: list[str] = []
    for raw in re.split(r"[^a-z0-9]+", _ascii_lower(title + " " + subtitle)):
        if len(raw) < 3:
            continue
        token = _canon(raw)
        if token in _STOPWORDS or token in {"untitled", "nuevo", "borrador", "sample"}:
            continue
        if token not in tokens:
            tokens.append(token)
    return tokens


def _has_theme(title: str, subtitle: str = "") -> bool:
    clean = _ascii_lower(title.strip())
    if not clean and not subtitle.strip():
        return False
    if clean in _GENERIC_TITLES:
        return False
    return bool(_theme_tokens(title, subtitle))


def _token_matches(token: str, candidate: str) -> bool:
    if token == candidate:
        return True
    if len(token) >= 4 and len(candidate) >= 4 and (token in candidate or candidate in token):
        return True
    prefix = os.path.commonprefix([token, candidate])
    return len(prefix) >= 5 and len(prefix) >= min(len(token), len(candidate)) - 2


def _matches_any(token: str, words: list[str]) -> bool:
    return any(_token_matches(token, word) for word in words)


def _column_kind(column: dict[str, Any]) -> str:
    name = str(column.get("name") or "")
    data_type = str(column.get("type") or "")
    if _ID_NAME.search(name):
        return "id"
    if _DATE_TYPE.search(data_type) or _DATE_NAME.search(name):
        return "date"
    if _NUMERIC_TYPE.search(data_type) or _MEASURE_NAME.search(name):
        if _TEXT_TYPE.search(data_type) and not _NUMERIC_TYPE.search(data_type):
            return "category"
        return "measure"
    if _TEXT_TYPE.search(data_type):
        return "category"
    return "category"


def _column_profile(row: dict[str, Any]) -> dict[str, list[str]]:
    profile: dict[str, list[str]] = {"measure": [], "category": [], "date": []}
    for column in row.get("columns") or []:
        if not isinstance(column, dict) or not column.get("name"):
            continue
        name = str(column["name"])
        kind = _column_kind(column)
        if kind in profile and name not in profile[kind]:
            profile[kind].append(name)
    return profile


def _prefer_matching(names: list[str], tokens: list[str]) -> list[str]:
    if not tokens:
        return names
    matched = [name for name in names if _matches_any(_canon(_ascii_lower(name)), tokens)]
    rest = [name for name in names if name not in matched]
    return matched + rest


def _table_suggestions(row: dict[str, Any], title_tokens: list[str], limit: int = 2) -> list[str]:
    display = row["display"]
    profile = _column_profile(row)
    measures = _prefer_matching(profile["measure"], title_tokens)
    categories = _prefer_matching(profile["category"], title_tokens)
    dates = _prefer_matching(profile["date"], title_tokens)
    topics: list[str] = []
    if measures and categories:
        topics.append(f"Show total {measures[0]} by {categories[0]} from {display}.")
    if measures and dates:
        topics.append(f"Track {measures[0]} over time from {display}.")
    if len(categories) >= 2:
        topics.append(f"Compare {categories[0]} and {categories[1]} in {display}.")
    if measures and len(topics) < limit:
        topics.append(f"Add a KPI for total {measures[0]} from {display}.")
    if not topics:
        if categories:
            topics.append(f"Explore counts by {categories[0]} from {display}.")
        else:
            topics.append(f"Explore {display} with a chart and a KPI.")
    return topics[:limit]


def _related_score(row: dict[str, Any], theme_tokens: list[str]) -> int:
    score = 0
    table_words = _words(str(row.get("table") or ""))
    description_words = _words(str(row.get("description") or ""))
    column_words = [_words(str(col.get("name") or "")) for col in (row.get("columns") or []) if isinstance(col, dict)]
    for token in theme_tokens:
        matched_table = _matches_any(token, table_words)
        if matched_table:
            score += 4
        matched_column = False
        for words in column_words:
            if _matches_any(token, words):
                matched_column = True
                break
        if matched_column:
            score += 3 if matched_table else 2
        if _matches_any(token, description_words):
            score += 1
    return score


def _collect_tables(catalog: Any, dialect: str, max_tables: int = 60, metadata_limit: int = 24) -> tuple[list[dict[str, Any]], bool, str]:
    rows: list[dict[str, Any]] = []
    truncated = False
    try:
        catalogs = [str(c) for c in catalog.catalogs()][:15]
    except Exception as exc:
        return [], False, str(exc)[:240]
    for catalog_name in catalogs:
        try:
            schemas = [str(s) for s in catalog.schemas(catalog_name)][:20]
        except Exception:
            continue
        for schema_name in schemas:
            try:
                table_names = [str(t) for t in catalog.tables(catalog_name, schema_name)]
            except Exception:
                continue
            for table_name in table_names:
                if len(rows) >= max_tables:
                    truncated = True
                    break
                if dialect == "sqlite":
                    display = f"{catalog_name}.{table_name}" if schema_name == catalog_name else f"{schema_name}.{table_name}"
                else:
                    display = f"{catalog_name}.{schema_name}.{table_name}"
                row: dict[str, Any] = {
                    "full_name": f"{catalog_name}.{schema_name}.{table_name}",
                    "display": display,
                    "catalog": catalog_name,
                    "schema": schema_name,
                    "table": table_name,
                    "columns": [],
                    "description": "",
                }
                if len(rows) < metadata_limit:
                    try:
                        info = catalog.describe(row["full_name"], detailed=False)
                        if isinstance(info, dict):
                            columns = info.get("columns") or []
                            row["columns"] = [col for col in columns if isinstance(col, dict) and col.get("name")]
                            row["description"] = str(info.get("description") or "")
                    except Exception:
                        pass
                rows.append(row)
            if truncated:
                break
        if truncated:
            break
    return rows, truncated, ""


def _unique(items: list[str], limit: int) -> list[str]:
    out: list[str] = []
    for item in items:
        if item and item not in out:
            out.append(item)
        if len(out) >= limit:
            break
    return out


def build_welcome(
    catalog: Any,
    *,
    title: str = "",
    subtitle: str = "",
    dialect: str = "",
    max_tables: int = 60,
    metadata_limit: int = 24,
) -> dict[str, Any]:
    """Build the initial assistant message from the source catalog and dashboard theme."""
    title = str(title or "").strip()
    subtitle = str(subtitle or "").strip()
    rows, truncated, error = _collect_tables(catalog, dialect, max_tables=max_tables, metadata_limit=metadata_limit)
    if error:
        return {
            "greeting": f"I couldn't list the available tables right now ({error}). Tell me what domain or data you want to explore and I can inspect the source once it is reachable.",
            "title": None,
            "tables": [],
            "related": [],
            "suggestions": ["Describe the domain you want to explore, for example sales, customers or orders."],
            "note": "",
        }
    tables = [row["display"] for row in rows]
    note = f"Showing the first {max_tables} tables." if truncated else ""
    if not rows:
        return {
            "greeting": "No tables were found in this dashboard's data source. Tell me what data you want to use, or check the source configuration.",
            "title": None,
            "tables": [],
            "related": [],
            "suggestions": ["Describe the domain you want to explore and I will help shape the dashboard."],
            "note": "",
        }
    has_theme = _has_theme(title, subtitle)
    theme_tokens = _theme_tokens(title, subtitle) if has_theme else []
    related_rows: list[dict[str, Any]] = []
    if has_theme:
        scored = [(_related_score(row, theme_tokens), row) for row in rows]
        related_rows = [row for score, row in sorted(scored, key=lambda pair: -pair[0]) if score > 0][:5]
    related = [row["display"] for row in related_rows]
    theme_label = title or subtitle
    if has_theme:
        if related_rows:
            greeting = (
                f'You are editing “{theme_label}”. I found {len(related_rows)} table(s) related to that topic '
                "(listed below); the complete available table list is also shown. Pick a suggestion or tell me "
                "what you want to build."
            )
            source_rows = related_rows
        else:
            greeting = (
                f'You are editing “{theme_label}”. I could not match that title to a specific table, but these '
                "tables are available; pick a suggestion or describe the dashboard you want to build."
            )
            source_rows = rows[:3]
    else:
        greeting = (
            "This dashboard has no title or theme yet. I listed the available tables below and suggested a few "
            "dashboard topics to get started; pick one or describe your own idea."
        )
        source_rows = rows[:3]
    raw_suggestions: list[str] = []
    for index, row in enumerate(source_rows):
        per_table = 2 if index == 0 else 1
        raw_suggestions.extend(_table_suggestions(row, theme_tokens, limit=per_table))
    suggestions = _unique(raw_suggestions, 5)
    return {
        "greeting": greeting,
        "title": theme_label if has_theme else None,
        "tables": tables,
        "related": related,
        "suggestions": suggestions,
        "note": note,
    }
