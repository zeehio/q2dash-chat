"""Validated, read-only interaction suggestion generation for the editor.

Suggestions connect existing inputs/components/models using q2dash studio
operations. Nothing is applied here: every candidate is validated by applying
its operations to a throwaway copy through the q2dash bridge and inspecting
the result. The editor only applies an accepted suggestion later, atomically,
through the normal revision-checked commit pipeline.
"""
from __future__ import annotations

import re
from typing import Any

_MODEL_REF = re.compile(r"\{\{\s*models\.([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
_IDENT = re.compile(r"[^a-z0-9]+")


def _slug(value: str) -> str:
    text = _IDENT.sub("_", str(value).strip().lower()).strip("_")
    return text or "selection"


def _query_dimensions(item: dict[str, Any], declared: list[str]) -> list[str]:
    query = str(item.get("query") or "")
    found = [name for name in declared if re.search(rf"\b{re.escape(name)}\b", query, re.IGNORECASE)]
    if found:
        return found
    # Fall back to simple non-aggregate SELECT expressions (e.g. `region`,
    # `orders.region`, `date_trunc(...) AS week` -> only simple identifiers).
    head = re.split(r"\bVISUALI[ZS]E\b", query, maxsplit=1, flags=re.IGNORECASE)[0]
    match = re.search(r"\bSELECT\b(.*?)\bFROM\b", head, flags=re.IGNORECASE | re.DOTALL)
    if not match:
        return []
    out: list[str] = []
    for part in match.group(1).split(","):
        expr = re.sub(r"\s+AS\s+\w+\s*$", "", part.strip(), flags=re.IGNORECASE)
        expr = expr.strip().strip('"`')
        if re.fullmatch(r"(?:[A-Za-z_][A-Za-z0-9_]*\.)?[A-Za-z_][A-Za-z0-9_]*", expr):
            name = expr.split(".")[-1]
            if name.upper() not in {"DISTINCT", "ALL"} and name not in out:
                out.append(name)
    return out


def _model_refs(query: str) -> list[str]:
    seen: list[str] = []
    for match in _MODEL_REF.finditer(query or ""):
        name = match.group(1)
        if name not in seen:
            seen.append(name)
    return seen


def _label(item: dict[str, Any]) -> str:
    return str(item.get("title") or item.get("id") or "component")


def suggest_interactions(
    bridge: Any,
    qmd: str,
    base_dir: str,
    inspect: dict[str, Any],
    *,
    base_revision: str = "",
    max_suggestions: int = 3,
) -> list[dict[str, Any]]:
    """Return up to ``max_suggestions`` validated interaction suggestions."""
    view = (inspect or {}).get("dashboard") or {}
    items = list(view.get("items") or [])
    declared = [str(key) for key in (view.get("dimensions") or {}).keys()]
    models = view.get("models") or {}
    selections = view.get("selections") or {}

    suggestions: list[dict[str, Any]] = []

    def validate_ops(ops: list[dict[str, Any]]) -> tuple[bool, str, dict[str, Any]]:
        text = qmd
        for op in ops:
            try:
                result = bridge.apply_operation(text, base_dir, op)
            except Exception:
                return False, text, {}
            if not isinstance(result, dict) or not result.get("ok"):
                return False, text, {}
            text = str(result.get("text", ""))
        try:
            info = bridge.inspect(text, base_dir)
        except Exception:
            return False, text, {}
        return bool(info.get("parse_ok") and info.get("valid", False)), text, info

    def unique_component_id(base: str) -> str:
        existing = {str(item.get("id")) for item in items if item.get("id")}
        existing.update(str(value) for value in (view.get("component_ids") or []))
        root = _slug(base)
        candidate = root
        index = 2
        while candidate in existing:
            candidate = f"{root}_{index}"
            index += 1
        return candidate

    sources = [
        item
        for item in items
        if item.get("kind") in ("plot", "table") and item.get("id") and item.get("query")
    ]
    seen_keys: set[tuple[str, str, str, str]] = set()

    # Input -> model suggestions: connect a simple parameter to a model that
    # does not reference it yet, without changing the model's selected columns.
    params = view.get("params") or {}
    dimensions = view.get("dimensions") or {}
    referenced_models: list[str] = []
    for item in items:
        for name in _model_refs(str(item.get("query") or "")):
            if name not in referenced_models:
                referenced_models.append(name)
    allowed_types = {"select", "search_select", "text", "search"}
    for model_name in referenced_models:
        model = models.get(model_name)
        if not isinstance(model, dict):
            continue
        sql = str(model.get("sql") or "")
        if not sql.strip():
            continue
        for param_name, param in params.items():
            if len(suggestions) >= max_suggestions:
                return suggestions
            if not isinstance(param, dict) or str(param.get("type") or "") not in allowed_types:
                continue
            if re.search(r"\{\{\s*params\." + re.escape(str(param_name)) + r"\s*\}\}", sql):
                continue
            expr: str | None = None
            declared_dim = dimensions.get(param_name)
            if isinstance(declared_dim, dict) and isinstance(declared_dim.get("from"), str):
                candidate = declared_dim["from"].strip()
                if candidate and len(candidate) <= 160 and ";" not in candidate:
                    expr = candidate
            if expr is None and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(param_name)) and re.search(
                rf"\b{re.escape(str(param_name))}\b", sql, re.IGNORECASE
            ):
                expr = str(param_name)
            if expr is None:
                continue
            inner = sql.rstrip().rstrip(";")
            filtered_sql = (
                "SELECT * FROM (\n" + inner + "\n) AS q2dash_filtered\n"
                f"WHERE ({{{{params.{param_name}}}}} = 'all' OR ({expr}) = {{{{params.{param_name}}}}})"
            )
            new_model: dict[str, Any] = {"sql": filtered_sql, "filter_by": [str(x) for x in (model.get("filter_by") or [])]}
            if model.get("execution") is not None:
                new_model["execution"] = model.get("execution")
            ops: list[dict[str, Any]] = [{"op": "upsert_model", "name": model_name, "model": new_model}]
            try:
                res = bridge.apply_operation(qmd, base_dir, ops[0])
                if not isinstance(res, dict) or not res.get("ok"):
                    continue
                info = bridge.inspect(str(res.get("text") or ""), base_dir)
            except Exception:
                continue
            if not info.get("parse_ok") or not info.get("valid", False):
                continue
            label = str(param.get("label") or param_name)
            suggestions.append(
                {
                    "id": f"suggest-{len(suggestions) + 1}-input-{_slug(param_name)}",
                    "title": f"Filter {model_name} with input {label}",
                    "summary": f"Use the input «{label}» to filter model {model_name} by {expr}.",
                    "details": [
                        f"Model {model_name}: wrap the SQL with a WHERE on {expr} driven by params.{param_name}.",
                        "Selected columns and existing filter_by selections are preserved.",
                    ],
                    "ops": ops,
                    "base_revision": base_revision,
                }
            )

    if len(sources) < 2:
        sources = []
    for src in sources:
        src_dims = _query_dimensions(src, declared)
        if not src_dims:
            continue
        src_id = str(src["id"])
        for tgt in sources:
            if tgt is src:
                continue
            tgt_id = str(tgt["id"])
            if tgt_id == src_id:
                continue
            common = [dim for dim in src_dims if dim in _query_dimensions(tgt, declared)]
            if not common:
                continue
            dim = common[0]
            refs = _model_refs(str(tgt.get("query") or ""))
            if not refs:
                continue
            for model_name in refs:
                model = models.get(model_name)
                if not isinstance(model, dict) or not str(model.get("sql") or "").strip():
                    continue
                key = (src_id, tgt_id, model_name, dim.lower())
                if key in seen_keys:
                    continue
                existing_filters = [str(x) for x in (model.get("filter_by") or [])]
                already = False
                for name in existing_filters:
                    definition = selections.get(name)
                    if (
                        isinstance(definition, dict)
                        and str(definition.get("from") or "") == src_id
                        and dim.lower() in [str(d).lower() for d in (definition.get("dimensions") or [])]
                    ):
                        already = True
                        break
                if already:
                    continue
                base_name = f"pick_{_slug(src_id)}_{_slug(dim)}"
                name = base_name
                suffix = 2
                while name in selections:
                    name = f"{base_name}_{suffix}"
                    suffix += 1
                gesture = "row_click" if src.get("kind") == "table" else "click"
                new_model: dict[str, Any] = {"sql": str(model.get("sql") or ""), "filter_by": existing_filters + [name]}
                if model.get("execution") is not None:
                    new_model["execution"] = model.get("execution")
                ops: list[dict[str, Any]] = [
                    {
                        "op": "upsert_selection",
                        "name": name,
                        "selection": {
                            "from": src_id,
                            "on": gesture,
                            "dimensions": [dim],
                            "mode": "replace",
                            "self": "highlight",
                        },
                    },
                    {"op": "upsert_model", "name": model_name, "model": new_model},
                ]
                # Validate on a throwaway copy: apply every op and inspect.
                text = qmd
                valid = True
                for op in ops:
                    try:
                        result = bridge.apply_operation(text, base_dir, op)
                    except Exception:
                        valid = False
                        break
                    if not isinstance(result, dict) or not result.get("ok"):
                        valid = False
                        break
                    text = str(result.get("text", ""))
                if not valid:
                    continue
                try:
                    info = bridge.inspect(text, base_dir)
                except Exception:
                    continue
                if not info.get("parse_ok") or not info.get("valid", False):
                    continue
                action = "row" if src.get("kind") == "table" else "click"
                summary = (
                    f"{action.capitalize()} on {_label(src)} filters {_label(tgt)} by {dim}."
                    if action == "click"
                    else f"Select a row in {_label(src)} to filter {_label(tgt)} by {dim}."
                )
                details = [
                    f"Selection {name}: from {src_id}, on {gesture}, dimension {dim}, self highlight.",
                    f"Model {model_name}: add filter_by {name} (SQL unchanged).",
                ]
                suggestions.append(
                    {
                        "id": f"suggest-{len(suggestions) + 1}-{name}",
                        "title": f"Cross-filter {_label(tgt)} from {_label(src)}",
                        "summary": summary,
                        "details": details,
                        "ops": ops,
                        "base_revision": base_revision,
                    }
                )
                seen_keys.add(key)
                if len(suggestions) >= max_suggestions:
                    return suggestions

    # New-component selection sources -> model filter_by suggestions.
    def model_has_dimension(model: dict[str, Any], dim: str) -> bool:
        sql = str(model.get("sql") or "")
        if not sql.strip():
            return False
        if re.search(rf"\b{re.escape(dim)}\b", sql, re.IGNORECASE):
            return True
        declared = dimensions.get(dim)
        if isinstance(declared, dict):
            expr = str(declared.get("from") or "").strip()
            if expr and expr.lower() in sql.lower():
                return True
        return False

    new_sources = [
        item
        for item in items
        if item.get("kind") in ("funnel", "pivot", "image") and item.get("id")
    ]
    for src in new_sources:
        if len(suggestions) >= max_suggestions:
            return suggestions
        src_id = str(src["id"])
        emitted = [
            (name, definition)
            for name, definition in selections.items()
            if isinstance(definition, dict) and str(definition.get("from") or "") == src_id
        ]
        if not emitted:
            continue
        config = src.get("config") if isinstance(src.get("config"), dict) else {}
        areas_model = config.get("areas_model") or src.get("areas_model")
        for sel_name, definition in emitted:
            dims = [str(d) for d in (definition.get("dimensions") or [])]
            if not dims:
                continue
            for model_name, model in models.items():
                if len(suggestions) >= max_suggestions:
                    return suggestions
                if not isinstance(model, dict):
                    continue
                if src.get("kind") == "image" and model_name == areas_model:
                    continue
                if not all(model_has_dimension(model, dim) for dim in dims):
                    continue
                existing_filters = [str(x) for x in (model.get("filter_by") or [])]
                if sel_name in existing_filters:
                    continue
                key = (src_id, str(model_name), "filter", sel_name)
                if key in seen_keys:
                    continue
                new_model: dict[str, Any] = {
                    "sql": str(model.get("sql") or ""),
                    "filter_by": existing_filters + [sel_name],
                }
                if model.get("execution") is not None:
                    new_model["execution"] = model.get("execution")
                ops = [{"op": "upsert_model", "name": model_name, "model": new_model}]
                valid, _text, _info = validate_ops(ops)
                if not valid:
                    continue
                suggestions.append(
                    {
                        "id": f"suggest-{len(suggestions) + 1}-{_slug(src_id)}-{_slug(str(model_name))}",
                        "title": f"Filter {model_name} from {_label(src)}",
                        "summary": f"Use selection {sel_name} from {_label(src)} to filter model {model_name} by {', '.join(dims)}.",
                        "details": [
                            f"Selection {sel_name}: from {src_id}, dimensions {', '.join(dims)}.",
                            f"Model {model_name}: add filter_by {sel_name} (SQL unchanged).",
                        ],
                        "ops": ops,
                        "base_revision": base_revision,
                    }
                )
                seen_keys.add(key)

    # Button action suggestions for existing parameters/selections/tabs.
    def collect_actions() -> list[dict[str, Any]]:
        actions: list[dict[str, Any]] = []
        for item in items:
            config = item.get("config") if isinstance(item.get("config"), dict) else {}
            if item.get("kind") == "button" and isinstance(config.get("action"), dict):
                actions.append(config["action"])
            if item.get("kind") == "image":
                for area in config.get("areas") or []:
                    if isinstance(area, dict) and isinstance(area.get("action"), dict):
                        actions.append(area["action"])
        return actions

    def add_button_suggestion(
        *,
        action: dict[str, Any],
        label: str,
        title: str,
        summary: str,
        detail: str,
    ) -> None:
        if len(suggestions) >= max_suggestions:
            return
        new_id = unique_component_id(f"button_{action.get('type')}_{action.get('name') or action.get('tab') or 'action'}")
        add_op = {"op": "add_item", "kind": "button", "id": new_id, "title": label}
        text = qmd
        try:
            added = bridge.apply_operation(text, base_dir, add_op)
        except Exception:
            return
        if not isinstance(added, dict) or not added.get("ok"):
            return
        text = str(added.get("text") or "")
        try:
            info = bridge.inspect(text, base_dir)
        except Exception:
            return
        new_item = next(
            (
                candidate
                for candidate in ((info.get("dashboard") or {}).get("items") or [])
                if isinstance(candidate, dict) and candidate.get("id") == new_id
            ),
            None,
        )
        if new_item is None:
            return
        update_op = {
            "op": "update_item",
            "path": new_item.get("path"),
            "id": new_id,
            "label": label,
            "action": action,
        }
        ops = [add_op, update_op]
        valid, _text, final_info = validate_ops(ops)
        if not valid or not (final_info.get("dashboard") or {}):
            return
        suggestions.append(
            {
                "id": f"suggest-{len(suggestions) + 1}-button-{_slug(str(action.get('type') or 'action'))}",
                "title": title,
                "summary": summary,
                "details": [detail, f"Adds a {label!r} button with the declarative action."],
                "ops": ops,
                "base_revision": base_revision,
            }
        )

    actions = collect_actions()
    action_types = {str(a.get("type") or "") for a in actions if isinstance(a, dict)}
    if selections and "reset_selections" not in action_types:
        add_button_suggestion(
            action={"type": "reset_selections"},
            label="Clear selections",
            title="Add a button to clear selections",
            summary="A button can call reset_selections so users can clear every active cross-filter at once.",
            detail="Button action: reset_selections.",
        )
    if params and "reset_params" not in action_types:
        add_button_suggestion(
            action={"type": "reset_params"},
            label="Reset filters",
            title="Add a button to reset parameters",
            summary="A button can call reset_params to restore every input parameter to its default.",
            detail="Button action: reset_params.",
        )
    for param_name, param in params.items():
        if len(suggestions) >= max_suggestions:
            break
        if not isinstance(param, dict) or param.get("type") != "multi_select":
            continue
        choices = param.get("choices") or []
        if not choices:
            continue
        value = choices[0]
        already = any(
            a.get("type") == "set_param" and a.get("name") == param_name and a.get("mode") == "toggle"
            for a in actions
            if isinstance(a, dict)
        )
        if already:
            continue
        label = str(param.get("label") or param_name)
        add_button_suggestion(
            action={"type": "set_param", "name": param_name, "value": value, "mode": "toggle"},
            label=f"Toggle {value}",
            title=f"Add a toggle button for {label}",
            summary=f"A button can toggle {value!r} in the multi-select parameter {param_name}.",
            detail=f"Button action: set_param name={param_name}, value={value!r}, mode=toggle.",
        )
    if view.get("explicit_tabs"):
        tabs = [tab for tab in (view.get("tabs") or []) if isinstance(tab, dict)]
        if len(tabs) >= 2:
            existing_switch = any(
                a.get("type") == "switch_tab" for a in actions if isinstance(a, dict)
            )
            if not existing_switch:
                target = tabs[1]
                target_id = str(target.get("id") or "")
                target_title = str(target.get("title") or target_id)
                add_button_suggestion(
                    action={"type": "switch_tab", "tab": target_id},
                    label=f"Go to {target_title}",
                    title="Add a button to switch tabs",
                    summary=f"A button can switch directly to the {target_title!r} tab.",
                    detail=f"Button action: switch_tab tab={target_id!r}.",
                )
    return suggestions
