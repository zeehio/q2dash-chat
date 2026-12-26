"""Adapter around the q2dash PyPI wheel."""
from __future__ import annotations

import base64
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Protocol


class Q2DashBridgeError(RuntimeError):
    pass


class Q2DashBridge(Protocol):
    def inspect(self, source: str, base_dir: str) -> dict[str, Any]: ...
    def apply_operation(self, source: str, base_dir: str, op: dict[str, Any]) -> dict[str, Any]: ...
    def skill_text(self) -> str: ...
    def bundle_python(self, source: str, base_dir: str, app_dir: str, init_sql: str | None = None, requirements: str | None = None) -> dict[str, Any]: ...
    def validate_live(self, source: str, base_dir: str, credentials: dict[str, str]) -> dict[str, Any]: ...
    def render_fragment(self, source: str, base_dir: str, credentials: dict[str, str]) -> dict[str, Any]: ...
    def export_html(self, source: str, base_dir: str, credentials: dict[str, str], tables: list[str] | None = None, max_rows: int | None = None) -> dict[str, Any]: ...
    def live_create(self, source: str, base_dir: str, credentials: dict[str, str]) -> dict[str, Any]: ...
    def live_destroy(self, handle: int) -> None: ...
    def live_render(self, handle: int) -> dict[str, Any]: ...
    def live_metadata(self, handle: int) -> dict[str, Any]: ...
    def live_state(self, handle: int) -> dict[str, Any]: ...
    def live_event(self, handle: int, event: dict[str, Any]) -> dict[str, Any]: ...
    def live_export(self, handle: int, component_id: str, format: str) -> dict[str, Any]: ...


class NativeQ2DashBridge:
    """Uses the installed `q2dash` wheel (PyO3 extension)."""

    def __init__(self) -> None:
        try:
            from q2dash import dash_python as native  # type: ignore
        except ImportError as exc:  # pragma: no cover - depends on installed wheel
            raise Q2DashBridgeError(
                "the q2dash wheel is not installed; install q2dash or inject a test bridge"
            ) from exc
        self.native = native

    def inspect(self, source: str, base_dir: str) -> dict[str, Any]:
        return json.loads(self.native.qmd_inspect(source, base_dir))

    def apply_operation(self, source: str, base_dir: str, op: dict[str, Any]) -> dict[str, Any]:
        return json.loads(self.native.qmd_apply_operation(source, base_dir, json.dumps(op)))

    def skill_text(self) -> str:
        return str(self.native.skill_text())

    def bundle_python(self, source: str, base_dir: str, app_dir: str, init_sql: str | None = None, requirements: str | None = None) -> dict[str, Any]:
        return json.loads(self.native.shiny_bundle_python(source, base_dir, app_dir, init_sql, requirements))

    def _with_session(self, source: str, base_dir: str, credentials: dict[str, str], use_render: bool) -> dict[str, Any]:
        inspected = self.inspect(source, base_dir)
        if not inspected.get("parse_ok"):
            return {"ok": False, "error": inspected.get("parse_error", "invalid dashboard"), "parse_ok": False, "diagnostics": inspected.get("diagnostics", [])}
        raw_dashboard = inspected.get("raw_dashboard")
        created = json.loads(
            self.native.dash_create(json.dumps(raw_dashboard), "", json.dumps(credentials), base_dir)
        )
        if not created.get("ok"):
            return {"ok": False, "error": created.get("error", "dashboard validation failed"), "parse_ok": True, "diagnostics": inspected.get("diagnostics", [])}
        handle = created["handle"]
        try:
            if use_render:
                rendered = json.loads(self.native.dash_render(handle))
            else:
                rendered = {"ok": True}
        finally:
            self.native.dash_destroy(handle)
        rendered["parse_ok"] = True
        rendered.setdefault("diagnostics", inspected.get("diagnostics", []))
        return rendered

    def validate_live(self, source: str, base_dir: str, credentials: dict[str, str]) -> dict[str, Any]:
        return self._with_session(source, base_dir, credentials, use_render=False)

    def render_fragment(self, source: str, base_dir: str, credentials: dict[str, str]) -> dict[str, Any]:
        return self._with_session(source, base_dir, credentials, use_render=True)

    def export_html(
        self,
        source: str,
        base_dir: str,
        credentials: dict[str, str],
        tables: list[str] | None = None,
        max_rows: int | None = None,
    ) -> dict[str, Any]:
        """Build one self-contained interactive HTML document for preview.

        Writes the working QMD to a short-lived file so multi-file declarations
        resolve relative to it, calls q2dash's standalone exporter with the
        viewer's credentials and bounded/selected tables, then reads and removes
        the generated HTML.
        """
        base = Path(base_dir)
        base.mkdir(parents=True, exist_ok=True)
        qmd_fd, qmd_name = tempfile.mkstemp(prefix="q2dash-preview-", suffix=".qmd", dir=base)
        os.close(qmd_fd)
        qmd_path = Path(qmd_name)
        out_dir = Path(tempfile.mkdtemp(prefix="q2dash-preview-", dir=base))
        try:
            qmd_path.write_text(source, encoding="utf-8")
            output = out_dir / "preview.html"
            result = json.loads(
                self.native.export_dashboard(
                    str(qmd_path),
                    str(output),
                    None,
                    None,
                    json.dumps(credentials),
                    json.dumps(tables) if tables is not None else None,
                    max_rows,
                )
            )
            if result.get("ok") and output.is_file():
                result["html"] = output.read_text(encoding="utf-8")
            result.pop("output", None)
            return result
        finally:
            qmd_path.unlink(missing_ok=True)
            shutil.rmtree(out_dir, ignore_errors=True)


    # Native live preview session methods (q2dash dash_python session engine)
    def live_create(self, source: str, base_dir: str, credentials: dict[str, str]) -> dict[str, Any]:
        inspected = self.inspect(source, base_dir)
        if not inspected.get("parse_ok"):
            return {"ok": False, "error": inspected.get("parse_error", "invalid dashboard")}
        raw_dashboard = inspected.get("raw_dashboard")
        return json.loads(
            self.native.dash_create(
                json.dumps(raw_dashboard), "", json.dumps(credentials), base_dir
            )
        )

    def live_destroy(self, handle: int) -> None:
        try:
            self.native.dash_destroy(handle)
        except Exception:
            pass

    def live_render(self, handle: int) -> dict[str, Any]:
        return json.loads(self.native.dash_render(handle))

    def live_metadata(self, handle: int) -> dict[str, Any]:
        return json.loads(self.native.dash_metadata(handle))

    def live_state(self, handle: int) -> dict[str, Any]:
        return json.loads(self.native.dash_state(handle))

    def live_event(self, handle: int, event: dict[str, Any]) -> dict[str, Any]:
        return json.loads(self.native.dash_event(handle, json.dumps(event)))

    def live_export(self, handle: int, component_id: str, format: str) -> dict[str, Any]:
        return json.loads(self.native.dash_export(handle, component_id, format))


class TestBridge:
    """Small deterministic bridge for tests and offline development."""

    def __init__(self, skill: str = "q2dash skill", inspect_result: dict[str, Any] | None = None) -> None:
        self.skill = skill
        self.inspect_result = inspect_result
        self.operations: list[dict[str, Any]] = []
        self.export_calls: list[dict[str, Any]] = []

    def inspect(self, source: str, base_dir: str) -> dict[str, Any]:
        if self.inspect_result is not None:
            return dict(self.inspect_result)
        return {
            "ok": True,
            "parse_ok": True,
            "valid": True,
            "dashboard": {"title": "Test", "tabs": [], "items": []},
            "raw_dashboard": {"title": "Test", "layout": []},
            "diagnostics": [],
            "lsp_diagnostics": [],
        }

    def apply_operation(self, source: str, base_dir: str, op: dict[str, Any]) -> dict[str, Any]:
        self.operations.append(op)
        return {"ok": True, "text": source + f"\n<!-- {op.get('op')} -->\n"}

    def skill_text(self) -> str:
        return self.skill

    def bundle_python(self, source: str, base_dir: str, app_dir: str, init_sql: str | None = None, requirements: str | None = None) -> dict[str, Any]:
        path = Path(app_dir)
        path.mkdir(parents=True, exist_ok=True)
        (path / "app.py").write_text("# test bundle\n", encoding="utf-8")
        (path / "dashboard.json").write_text("{}", encoding="utf-8")
        (path / "requirements.txt").write_text(requirements or "shiny\nq2dash\n", encoding="utf-8")
        return {"ok": True, "app_dir": str(path), "entrypoint": str(path / "app.py")}

    def validate_live(self, source: str, base_dir: str, credentials: dict[str, str]) -> dict[str, Any]:
        return {"ok": True, "parse_ok": True, "diagnostics": []}

    def render_fragment(self, source: str, base_dir: str, credentials: dict[str, str]) -> dict[str, Any]:
        return {"ok": True, "html": "<div class='card'>preview</div>", "diagnostics": []}

    def export_html(
        self,
        source: str,
        base_dir: str,
        credentials: dict[str, str],
        tables: list[str] | None = None,
        max_rows: int | None = None,
    ) -> dict[str, Any]:
        self.export_calls.append(
            {
                "source": source,
                "base_dir": base_dir,
                "credentials": dict(credentials),
                "tables": tables,
                "max_rows": max_rows,
            }
        )
        return {
            "ok": True,
            "html": "<!DOCTYPE html><html><body><div id='preview'>interactive preview</div></body></html>",
            "tables": [{"name": t, "rows": 0, "columns": 0} for t in (tables or [])],
            "warnings": [],
            "diagnostics": [],
        }

    def live_create(self, source: str, base_dir: str, credentials: dict[str, str]) -> dict[str, Any]:
        self._next_handle = getattr(self, "_next_handle", 0) + 1
        self.live_creates = getattr(self, "live_creates", 0) + 1
        self.live_events = getattr(self, "live_events", [])
        return {"ok": True, "handle": self._next_handle}

    def live_destroy(self, handle: int) -> None:
        return None

    def live_render(self, handle: int) -> dict[str, Any]:
        export = (
            "<div class='dash-export' data-dash-export data-dash-export-component='trend' "
            "data-dash-export-basename='test-trend' data-dash-export-kind='plot'>"
            "<details class='dash-export-details'><summary class='dash-export-toggle'>Export</summary>"
            "<div class='dash-export-menu' role='menu'>"
            "<div class='dash-export-group'><div class='dash-export-group-label'>Image</div>"
            "<button type='button' class='dash-export-item' data-dash-export-format='svg'>SVG</button>"
            "<button type='button' class='dash-export-item' data-dash-export-format='pdf'>PDF</button></div>"
            "<div class='dash-export-group'><div class='dash-export-group-label'>Data</div>"
            "<button type='button' class='dash-export-item' data-dash-export-format='csv'>CSV</button>"
            "<button type='button' class='dash-export-item' data-dash-export-format='xlsx'>XLSX</button></div>"
            "</div></details><span class='dash-export-error' data-dash-export-error role='alert' hidden></span></div>"
        )
        return {"ok": True, "html": f"<div class='card'>{export}<div data-component='trend'><svg><rect data-dash-mark='0'></rect></svg></div><script type='application/json' id='dash-plot-data'>{{\"trend\":{{\"columns\":[\"region\"],\"rows\":[[\"North\"]]}}}}</script></div>"}

    def live_metadata(self, handle: int) -> dict[str, Any]:
        return {"ok": True, "selections": {"region_pick": {"from": "trend", "on": "click", "dimensions": ["region"], "mode": "toggle"}}, "params": {}}

    def live_state(self, handle: int) -> dict[str, Any]:
        return {"ok": True, "params": {}, "selections": {}}

    def live_event(self, handle: int, event: dict[str, Any]) -> dict[str, Any]:
        self.live_events = getattr(self, "live_events", [])
        self.live_events.append(event)
        return {"ok": True, "state": {"params": {}, "selections": {}}}

    def live_export(self, handle: int, component_id: str, format: str) -> dict[str, Any]:
        self.live_exports = getattr(self, "live_exports", [])
        self.live_exports.append((handle, component_id, format))
        payload = f"export:{component_id}:{format}\n".encode("utf-8")
        media_type = {
            "csv": "text/csv; charset=utf-8",
            "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "svg": "image/svg+xml",
            "pdf": "application/pdf",
        }.get(format, "application/octet-stream")
        return {
            "ok": True,
            "bytes_base64": base64.b64encode(payload).decode("ascii"),
            "content_type": media_type,
            "filename": f"{component_id}.{format}",
        }


def local_work_dir(prefix: str = "q2dash-chat-") -> str:
    return tempfile.mkdtemp(prefix=prefix, dir=os.environ.get("TMPDIR") or None)
