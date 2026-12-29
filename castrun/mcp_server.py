"""B2 MCP Server + Antigravity MCP App (`ui://castrun/monitor.html`).

Run via your virtualenv Python:
  .venv/bin/python -m castrun.mcp_server
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
from typing import Any

from . import __version__, security
from .archive import extract_archive_preview, get_archive_summary, list_archived
from .cli import build_handoff
from .config import load_config
from .engine import DispatcherEngine
from .external_sessions import list_external_sessions
from .i18n import get_runtime_lang, use_lang
from .ide_bridge import (
    consume_monitor_focus,
    extract_monitor_config_patch,
    read_antigravity_desktop_context,
)
from .monitor_config import (
    load_monitor_config,
    reset_monitor_config,
    save_monitor_config,
)
from .notify import (
    create_manual_acceptance_conversation,
    resolve_run_handoff_target,
)
from .origin import is_antigravity_ide, normalize_origin, resolve_origin
from .overlay_hosts import (
    OverlayOwnerLeaseKeeper,
    authorize_overlay_host,
    get_overlay_diagnostics,
    register_overlay_owner,
    unregister_overlay_owner,
)
from .store import RunStore
from .timeline import (
    _build_workspace_index,
    _normalize_workspace_input,
    _resolve_run_project,
    get_active_resource_locks,
    get_run_live_detail,
    get_task_artifacts,
    kill_run_process,
    list_runs,
    read_code_workspace_folders,
    resolve_workspace_filter,
)

APP_URI = "ui://castrun/monitor.html"
APP_MIME = "text/html;profile=mcp-app"

try:
    import mcp.types as types
    from mcp.server.lowlevel import Server
    from mcp.server.stdio import stdio_server

    _MCP_AVAILABLE = True
except ImportError:
    _MCP_AVAILABLE = False


_HTML_CACHE: tuple[str, int, int, str] | None = None
_MERMAID_CACHE: tuple[str, int, int, str] | None = None
_KATEX_CACHE: tuple[str, int, int, str] | None = None


def load_monitor_html() -> str:
    """Load self-contained monitor.html from env override or packaged UI directory (mtime-cached)."""
    global _HTML_CACHE
    env_path = os.environ.get("CASTRUN_APP_HTML")
    html_path = (
        Path(env_path).expanduser().resolve()
        if env_path
        else Path(__file__).resolve().parent / "ui" / "monitor.html"
    )
    if not html_path.is_file():
        return (
            "<!doctype html><html><body><h3>CastRun UI not built</h3>"
            f"<p>Missing file: {html_path}</p></body></html>"
        )
    stat = html_path.stat()
    key = (str(html_path), stat.st_mtime_ns, stat.st_size)
    if _HTML_CACHE is not None and _HTML_CACHE[:3] == key:
        return _HTML_CACHE[3]
    text = html_path.read_text(encoding="utf-8")
    _HTML_CACHE = (*key, text)
    return text


def load_mermaid_bundle() -> str:
    """Load lazy-loaded mermaid.js bundle from packaged UI directory (mtime-cached)."""
    global _MERMAID_CACHE
    mermaid_path = Path(__file__).resolve().parent / "ui" / "mermaid.js"
    if not mermaid_path.is_file():
        return ""
    stat = mermaid_path.stat()
    key = (str(mermaid_path), stat.st_mtime_ns, stat.st_size)
    if _MERMAID_CACHE is not None and _MERMAID_CACHE[:3] == key:
        return _MERMAID_CACHE[3]
    text = mermaid_path.read_text(encoding="utf-8")
    _MERMAID_CACHE = (*key, text)
    return text


def load_katex_bundle() -> str:
    """Load lazy-loaded katex.js bundle from packaged UI directory (mtime-cached)."""
    global _KATEX_CACHE
    katex_path = Path(__file__).resolve().parent / "ui" / "katex.js"
    if not katex_path.is_file():
        return ""
    stat = katex_path.stat()
    key = (str(katex_path), stat.st_mtime_ns, stat.st_size)
    if _KATEX_CACHE is not None and _KATEX_CACHE[:3] == key:
        return _KATEX_CACHE[3]
    text = katex_path.read_text(encoding="utf-8")
    _KATEX_CACHE = (*key, text)
    return text


def _tool_definitions() -> list[Any]:
    if not _MCP_AVAILABLE:
        return []

    open_meta = {
        "ui": {"resourceUri": APP_URI},
        "com.google.antigravity/ui": {
            "entrypoints": [
                {"type": "aux_pane", "title": "CastRun"},
                {"type": "global", "title": "CastRun"},
            ]
        },
    }
    app_only_meta = {"ui": {"visibility": ["app"]}}

    open_monitor_description = (
        "Open the CastRun side-pane MCP App inside the Agent panel. "
        "In Antigravity IDE, do NOT call this tool automatically after starting a castrun task "
        "because the editor-tab CastRun Monitor opens automatically; only call this when the user "
        "explicitly asks to open the Agent side-pane plugin monitor."
        if is_antigravity_ide()
        else (
            "Open the live CastRun side-pane / full-page monitor to watch "
            "CodeBuddy, Cursor, and Antigravity worker timelines, diffs, and logs. "
            "In Antigravity IDE, prefer the editor-tab CastRun Monitor opened automatically by "
            "`castrun run` instead of calling this tool."
        )
    )

    return [
        types.Tool(
            name="open_monitor",
            title="CastRun",
            description=open_monitor_description,
            inputSchema={
                "type": "object",
                "properties": {
                    "run_id": {
                        "type": "string",
                        "description": "Optional dispatch run ID to focus; defaults to most recent run.",
                    },
                    "workspace": {
                        "type": "string",
                        "description": (
                            "Optional workspace alias, .code-workspace file, or directory path "
                            "to scope the monitor view."
                        ),
                    },
                },
            },
            _meta=open_meta,
        ),
        types.Tool(
            name="list_runs",
            title="List Dispatch Runs",
            description="List recent castrun runs with status, task counts, and read-only archive summary hints.",
            inputSchema={
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Maximum number of runs to return (default 20)."},
                    "include_archived": {
                        "type": "boolean",
                        "description": "Include archived runs (read-only metadata) in the returned list (default false).",
                        "default": False,
                    },
                },
            },
        ),
        types.Tool(
            name="get_run_status",
            title="Get Dispatch Run Status",
            description="Get current status, elapsed seconds, and worker/model for a dispatch run.",
            inputSchema={
                "type": "object",
                "properties": {"run_id": {"type": "string"}},
                "required": ["run_id"],
            },
        ),
        types.Tool(
            name="inspect_run",
            title="Inspect Dispatch Run",
            description="Inspect diff paths, boundary audit, verification output, and diagnostics for a run.",
            inputSchema={
                "type": "object",
                "properties": {
                    "run_id": {"type": "string"},
                    "task_id": {"type": "string"},
                },
                "required": ["run_id"],
            },
        ),
        types.Tool(
            name="reply_task",
            title="Reply to Waiting Task",
            description=(
                "Deliver a user reply (or abort/escalate) to a task paused in needs_input state. "
                "CRITICAL: Only call this tool AFTER presenting the pending question verbatim to the user "
                "and obtaining explicit confirmation; NEVER answer on the user's behalf. "
                "（重要：仅可在将问题单原样展示给用户并获得明确确认后调用，严禁擅自代答。）"
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "run_id": {"type": "string", "description": "Target dispatch run ID."},
                    "task_id": {
                        "type": "string",
                        "description": "Optional task ID (auto-selected only when exactly one task is waiting).",
                    },
                    "answer": {"type": "string", "description": "Free-text answer or supplemental note."},
                    "option_id": {"type": "string", "description": "Selected option ID from pending_question.options."},
                    "abort": {"type": "boolean", "description": "True to cancel the waiting task."},
                    "escalate": {"type": "boolean", "description": "True to escalate this task on resume."},
                    "origin": {"type": "string", "description": "Optional client origin override."},
                },
                "required": ["run_id"],
            },
        ),
        # App-only tools (hidden from model, zero token cost for live UI polling)
        types.Tool(
            name="app_list_runs",
            title="App List Runs",
            description="Internal UI tool to list recent dispatch runs.",
            inputSchema={
                "type": "object",
                "properties": {
                    "limit": {"type": "integer"},
                    "workspace_file": {"type": "string"},
                    "workspace_folders": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
            },
            _meta=app_only_meta,
        ),
        types.Tool(
            name="app_list_external_sessions",
            title="App List External Sessions",
            description="Internal UI tool to list recent local IDE and CLI sessions outside dispatcher runs.",
            inputSchema={
                "type": "object",
                "properties": {
                    "max_age_seconds": {
                        "type": "integer",
                        "description": "Only sessions touched within this many seconds (default 1800).",
                    }
                },
            },
            _meta=app_only_meta,
        ),
        types.Tool(
            name="app_get_run_detail",
            title="App Get Run Detail",
            description="Internal UI tool to fetch live task timelines and metadata for a run.",
            inputSchema={
                "type": "object",
                "properties": {"run_id": {"type": "string"}},
                "required": ["run_id"],
            },
            _meta=app_only_meta,
        ),
        types.Tool(
            name="app_get_task_diff",
            title="App Get Task Artifacts",
            description="Internal UI tool to fetch diff.patch, stderr logs, and prompt for a task.",
            inputSchema={
                "type": "object",
                "properties": {
                    "run_id": {"type": "string"},
                    "task_id": {"type": "string"},
                },
                "required": ["run_id", "task_id"],
            },
            _meta=app_only_meta,
        ),
        types.Tool(
            name="app_get_handoff",
            title="App Get Handoff Prompt",
            description="Internal UI tool to build a fresh-session acceptance handoff prompt.",
            inputSchema={
                "type": "object",
                "properties": {"run_id": {"type": "string"}},
                "required": ["run_id"],
            },
            _meta=app_only_meta,
        ),
        types.Tool(
            name="app_create_acceptance_session",
            title="App Create Acceptance Session",
            description="Internal UI tool to create an Antigravity acceptance conversation in the run's target workspace.",
            inputSchema={
                "type": "object",
                "properties": {
                    "run_id": {"type": "string"},
                    "prompt": {"type": "string"},
                },
                "required": ["run_id"],
            },
            _meta=app_only_meta,
        ),
        types.Tool(
            name="app_kill_run",
            title="App Kill Detached Run",
            description="Internal UI tool to terminate a running detached dispatcher process.",
            inputSchema={
                "type": "object",
                "properties": {"run_id": {"type": "string"}},
                "required": ["run_id"],
            },
            _meta=app_only_meta,
        ),
        types.Tool(
            name="app_get_control_state",
            title="App Get Control State",
            description="Internal UI tool to fetch global pause_writes status and active resource locks.",
            inputSchema={"type": "object", "properties": {}},
            _meta=app_only_meta,
        ),
        types.Tool(
            name="app_set_pause_writes",
            title="App Set Pause Writes",
            description="Internal UI tool to toggle global write pause (emergency stop).",
            inputSchema={
                "type": "object",
                "properties": {
                    "paused": {"type": "boolean", "description": "True to pause all write tasks, False to resume."},
                    "reason": {"type": "string", "description": "Optional reason for pausing writes."},
                },
                "required": ["paused"],
            },
            _meta=app_only_meta,
        ),
        types.Tool(
            name="app_rollback_run",
            title="App Rollback Run",
            description="Internal UI tool to restore direct-mode git checkpoints for a run, task, or repo.",
            inputSchema={
                "type": "object",
                "properties": {
                    "run_id": {"type": "string"},
                    "task_id": {"type": "string"},
                    "repo": {"type": "string"},
                },
                "required": ["run_id"],
            },
            _meta=app_only_meta,
        ),
        types.Tool(
            name="app_reply_task",
            title="App Reply Task",
            description="Internal UI tool to deliver a user reply (or abort/escalate) to a needs_input task.",
            inputSchema={
                "type": "object",
                "properties": {
                    "run_id": {"type": "string"},
                    "task_id": {"type": "string"},
                    "answer": {"type": "string"},
                    "option_id": {"type": "string"},
                    "abort": {"type": "boolean"},
                    "escalate": {"type": "boolean"},
                    "origin": {"type": "string"},
                },
                "required": ["run_id", "task_id"],
            },
            _meta=app_only_meta,
        ),
        types.Tool(
            name="app_get_monitor_config",
            title="App Get Monitor Config",
            description="Internal UI tool to load unified Monitor configuration from monitor.json.",
            inputSchema={"type": "object", "properties": {}},
            _meta=app_only_meta,
        ),
        types.Tool(
            name="app_update_monitor_config",
            title="App Update Monitor Config",
            description="Internal UI tool to apply a partial patch to Monitor configuration.",
            inputSchema={
                "type": "object",
                "properties": {
                    "patch": {
                        "type": "object",
                        "description": "Partial Monitor config patch object.",
                    }
                },
                "additionalProperties": True,
            },
            _meta=app_only_meta,
        ),
        types.Tool(
            name="app_reset_monitor_config",
            title="App Reset Monitor Config",
            description="Internal UI tool to reset Monitor configuration to defaults.",
            inputSchema={"type": "object", "properties": {}},
            _meta=app_only_meta,
        ),
        types.Tool(
            name="app_get_overlay_diagnostics",
            title="App Get Overlay Diagnostics",
            description="Internal UI tool to inspect overlay daemon and host CDP diagnostics.",
            inputSchema={"type": "object", "properties": {}},
            _meta=app_only_meta,
        ),
        types.Tool(
            name="app_authorize_overlay_host",
            title="App Authorize Overlay Host",
            description="Internal UI tool to patch a host argv.json with remote-debugging-port.",
            inputSchema={
                "type": "object",
                "properties": {
                    "host": {"type": "string", "description": "Target overlay host ID (e.g. cursor)."}
                },
                "required": ["host"],
            },
            _meta=app_only_meta,
        ),
        types.Tool(
            name="app_consume_monitor_focus",
            title="App Consume Monitor Focus",
            description="Internal UI tool to read and consume pending Monitor focus directive for this origin.",
            inputSchema={"type": "object", "properties": {}},
            _meta=app_only_meta,
        ),
        types.Tool(
            name="app_load_mermaid_bundle",
            title="App Load Mermaid Bundle",
            description="Internal UI tool to lazily load the offline Mermaid renderer bundle on demand.",
            inputSchema={"type": "object", "properties": {}},
            _meta=app_only_meta,
        ),
        types.Tool(
            name="app_load_katex_bundle",
            title="App Load KaTeX Bundle",
            description="Internal UI tool to lazily load the offline KaTeX renderer bundle on demand.",
            inputSchema={"type": "object", "properties": {}},
            _meta=app_only_meta,
        ),
    ]


def _ok_result(text: str, structured: dict[str, Any]) -> Any:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structuredContent=structured,
        isError=False,
    )


def _err_result(message: str) -> Any:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=message)],
        isError=True,
    )


def _trim_detail_for_inline(detail: dict[str, Any] | None) -> dict[str, Any] | None:
    if detail is None:
        return None
    encoded = json.dumps(detail, ensure_ascii=False).encode("utf-8")
    if len(encoded) <= 350_000:
        return detail
    trimmed = dict(detail)
    trimmed_tasks = []
    for t in detail.get("tasks", []):
        tc = dict(t)
        tl = tc.get("timeline") or []
        if len(tl) > 30:
            tc["timeline"] = tl[-30:]
        trimmed_tasks.append(tc)
    trimmed["tasks"] = trimmed_tasks
    return trimmed


async def _try_list_roots_folders(ctx: Any) -> list[str]:
    """Best-effort MCP roots/list fallback; silently ignores missing capability or errors."""
    session = getattr(ctx, "session", None)
    if session is None or not hasattr(session, "list_roots"):
        return []
    caps = getattr(session, "client_capabilities", None)
    if caps is not None and getattr(caps, "roots", None) is None:
        return []
    try:
        res = await asyncio.wait_for(session.list_roots(), timeout=0.5)
    except Exception:
        return []
    folders: list[str] = []
    for root in getattr(res, "roots", None) or []:
        raw_uri = str(getattr(root, "uri", "") or "").strip()
        if not raw_uri:
            continue
        norm = _normalize_workspace_input(raw_uri)
        if norm and norm not in folders:
            folders.append(norm)
    return folders


def _workspace_inputs_from_target(
    raw_target: str,
    config: dict[str, Any],
) -> tuple[str | None, list[str]]:
    """Split a workspace alias, .code-workspace path, or directory into (workspace_file, workspace_folders)."""
    raw_ws = raw_target.strip()
    if not raw_ws:
        return None, []
    workspaces = config.get("workspaces") if isinstance(config, dict) else {}
    if isinstance(workspaces, dict) and raw_ws in workspaces:
        entry = workspaces[raw_ws]
        raw_path = entry.get("path") if isinstance(entry, dict) else entry
        norm_path = _normalize_workspace_input(str(raw_path or ""))
        if not norm_path:
            return None, []
        if norm_path.endswith(".code-workspace"):
            return norm_path, read_code_workspace_folders(norm_path)
        return None, [norm_path]

    norm = _normalize_workspace_input(raw_ws)
    if not norm:
        return None, []
    if norm.endswith(".code-workspace"):
        return norm, read_code_workspace_folders(norm)
    return None, [norm]


def _has_workspace_context(ws_context: dict[str, Any] | None) -> bool:
    if not isinstance(ws_context, dict):
        return False
    return bool(
        ws_context.get("workspace_file")
        or ws_context.get("workspace_folders")
        or ws_context.get("matched_project_keys")
        or ws_context.get("matched_paths")
    )


def _norm_match_path(raw: str | None) -> str:
    if not isinstance(raw, str):
        return ""
    val = raw.strip()
    if not val:
        return ""
    if len(val) > 1:
        val = val.rstrip("/\\")
    return val


def _paths_match(candidate: str, target: str) -> bool:
    if not candidate or not target:
        return False
    if candidate == target:
        return True
    if target.endswith(".code-workspace") or candidate.endswith(".code-workspace"):
        return False
    c_posix = candidate.replace("\\", "/")
    t_posix = target.replace("\\", "/")
    if c_posix == t_posix:
        return True
    t_prefix = t_posix if t_posix.endswith("/") else f"{t_posix}/"
    c_prefix = c_posix if c_posix.endswith("/") else f"{c_posix}/"
    return c_posix.startswith(t_prefix) or t_posix.startswith(c_prefix)


def _run_matches_workspace_context(
    run: dict[str, Any] | None,
    ws_context: dict[str, Any] | None,
) -> bool:
    if not isinstance(run, dict) or not _has_workspace_context(ws_context) or not ws_context:
        return False
    run_key = str(run.get("project_key") or "").strip()
    matched_keys = ws_context.get("matched_project_keys") or []
    if run_key and run_key in matched_keys:
        return True

    candidate_targets: list[str] = []
    for raw in [
        *(ws_context.get("matched_paths") or []),
        ws_context.get("workspace_file") or "",
        *(ws_context.get("workspace_folders") or []),
    ]:
        norm = _norm_match_path(raw)
        if norm and norm not in candidate_targets:
            candidate_targets.append(norm)

    run_path = _norm_match_path(run.get("project_path"))
    if run_path and any(_paths_match(run_path, target) for target in candidate_targets):
        return True

    if run_key and (
        run_key.startswith("/")
        or "\\" in run_key
        or (len(run_key) > 2 and run_key[1] == ":")
    ):
        norm_key_path = _norm_match_path(run_key)
        if norm_key_path and any(_paths_match(norm_key_path, target) for target in candidate_targets):
            return True

    ws_file = str(ws_context.get("workspace_file") or "").strip()
    if ws_file and "/" not in ws_file and "\\" not in ws_file:
        if run_key == f"ws:{ws_file}" or str(run.get("project_label") or "").strip() == ws_file:
            return True

    return False


def _resolve_target_run_meta(
    run_id: str,
    runs: list[dict[str, Any]],
    *,
    config: dict[str, Any],
    home_override: Path | str | None,
    origin: str,
) -> dict[str, Any]:
    """Return lightweight metadata for *run_id* without parsing task timelines.

    Prefers an already-loaded entry from *runs*; falls back to ``RunStore.load_manifest``
    so explicit historical run IDs outside the recent list still validate and resolve
    workspace metadata. Raises ``FileNotFoundError`` if the run does not exist.
    """
    for item in runs:
        if isinstance(item, dict) and str(item.get("run_id") or "") == run_id:
            return item

    store = RunStore(home_override=home_override, origin=origin)
    manifest = store.load_manifest(run_id)
    alias_to_path, ws_path_to_alias, folder_to_alias = _build_workspace_index(config)
    with use_lang(get_runtime_lang(home_override=home_override)):
        proj = _resolve_run_project(
            manifest,
            alias_to_path,
            ws_path_to_alias,
            folder_to_alias,
        )
    return {
        "run_id": manifest.run_id,
        "status": manifest.status,
        "project_key": proj.get("project_key"),
        "project_label": proj.get("project_label"),
        "project_path": proj.get("project_path"),
    }


def _resolve_open_monitor_workspace_context(
    *,
    raw_workspace: str | None,
    detail: dict[str, Any] | None,
    root_folders: list[str],
    config: dict[str, Any],
    infer_from_detail: bool = True,
    home_override: Path | str | None = None,
    origin: str | None = None,
) -> dict[str, Any]:
    workspace_file: str | None = None
    workspace_folders: list[str] = []

    if raw_workspace:
        workspace_file, workspace_folders = _workspace_inputs_from_target(raw_workspace, config)
        ws_filter = resolve_workspace_filter(
            workspace_file=workspace_file,
            workspace_folders=workspace_folders,
            config=config,
            home_override=home_override,
            origin=origin,
        )
    elif root_folders:
        workspace_folders = list(root_folders)
        ws_filter = resolve_workspace_filter(
            workspace_file=None,
            workspace_folders=workspace_folders,
            config=config,
            home_override=home_override,
            origin=origin,
        )
    elif infer_from_detail and detail is not None:
        proj_path = str(detail.get("project_path") or "").strip()
        proj_key = str(detail.get("project_key") or "").strip()
        proj_label = str(detail.get("project_label") or "").strip()
        if proj_path:
            workspace_file, workspace_folders = _workspace_inputs_from_target(proj_path, config)
            ws_filter = resolve_workspace_filter(
                workspace_file=workspace_file,
                workspace_folders=workspace_folders,
                config=config,
                home_override=home_override,
                origin=origin,
            )
        elif proj_key and proj_key != "unknown":
            ws_filter = {
                "matched_project_keys": [proj_key],
                "matched_paths": [],
                "workspace_label": proj_label or None,
            }
        else:
            ws_filter = {
                "matched_project_keys": [],
                "matched_paths": [],
                "workspace_label": None,
            }
    else:
        ws_filter = {
            "matched_project_keys": [],
            "matched_paths": [],
            "workspace_label": None,
        }

    return {
        "workspace_file": workspace_file,
        "workspace_folders": workspace_folders,
        "matched_project_keys": ws_filter["matched_project_keys"],
        "matched_paths": ws_filter["matched_paths"],
        "workspace_label": ws_filter["workspace_label"],
    }


def _resolve_focus_workspace_context(
    focus: dict[str, Any] | None,
    *,
    config: dict[str, Any],
    runs: list[dict[str, Any]] | None = None,
    home_override: Path | str | None = None,
    origin: str | None = None,
) -> dict[str, Any] | None:
    """Resolve a WorkspaceContext from focus directive hints (workspace, folders, or project_label)."""
    if not isinstance(focus, dict):
        return None
    raw_ws = str(focus.get("workspace") or "").strip()
    if raw_ws:
        ctx = _resolve_open_monitor_workspace_context(
            raw_workspace=raw_ws,
            detail=None,
            root_folders=[],
            config=config,
            infer_from_detail=False,
            home_override=home_override,
            origin=origin,
        )
        if _has_workspace_context(ctx):
            return ctx

    raw_folders = focus.get("workspace_folders")
    folders = (
        [str(f).strip() for f in raw_folders if isinstance(f, str) and str(f).strip()]
        if isinstance(raw_folders, list)
        else []
    )
    if folders:
        ctx = _resolve_open_monitor_workspace_context(
            raw_workspace=None,
            detail=None,
            root_folders=folders,
            config=config,
            infer_from_detail=False,
            home_override=home_override,
            origin=origin,
        )
        if _has_workspace_context(ctx):
            return ctx

    proj_label = str(focus.get("project_label") or "").strip()
    if proj_label:
        label_lower = proj_label.lower()
        workspaces = config.get("workspaces") if isinstance(config, dict) else {}
        if isinstance(workspaces, dict):
            for alias in workspaces:
                al = str(alias).strip()
                if al and (al.lower() == label_lower or f"[{al.lower()}]" in label_lower):
                    ctx = _resolve_open_monitor_workspace_context(
                        raw_workspace=al,
                        detail=None,
                        root_folders=[],
                        config=config,
                        infer_from_detail=False,
                        home_override=home_override,
                        origin=origin,
                    )
                    if _has_workspace_context(ctx):
                        return ctx
        for item in runs or []:
            if not isinstance(item, dict):
                continue
            r_label = str(item.get("project_label") or "").strip()
            r_path = str(item.get("project_path") or "").strip()
            if r_label and (r_label.lower() == label_lower or f"[{r_label.lower()}]" in label_lower):
                if r_path:
                    ctx = _resolve_open_monitor_workspace_context(
                        raw_workspace=r_path,
                        detail=None,
                        root_folders=[],
                        config=config,
                        infer_from_detail=False,
                        home_override=home_override,
                        origin=origin,
                    )
                    if _has_workspace_context(ctx):
                        return ctx
    return None


def _build_archive_hint(
    *,
    home_override: Path | str | None,
    origin: str,
) -> dict[str, int]:
    """Compute lightweight read-only archive summary hint (best-effort)."""
    try:
        summary = get_archive_summary(home_override=home_override, origin=origin)
        return {
            "candidate_count": int(summary.get("eligible_count") or 0),
            "reclaimable_bytes": int(summary.get("eligible_bytes") or 0),
            "purge_candidate_count": int(summary.get("purge_eligible_count") or 0),
            "archived_count": int(summary.get("archived_count") or 0),
        }
    except Exception:
        return {
            "candidate_count": 0,
            "reclaimable_bytes": 0,
            "purge_candidate_count": 0,
            "archived_count": 0,
        }


def _normalize_archived_run_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """Normalize an archived run index entry to align with list_runs items."""
    raw_id = str(entry.get("id") or entry.get("item_id") or "")
    if raw_id.startswith("run:"):
        raw_id = raw_id[4:]
    return {
        "run_id": raw_id,
        "item_id": str(entry.get("item_id") or f"run:{raw_id}"),
        "run_name": str(entry.get("run_name") or raw_id),
        "status": str(entry.get("status") or "unknown"),
        "workspace": str(entry.get("workspace") or ""),
        "archived": True,
        "compressed_bytes": int(entry.get("archive_size_bytes") or 0),
        "original_size_bytes": int(entry.get("original_size_bytes") or 0),
        "archived_at": entry.get("archived_at"),
        "pinned": bool(entry.get("pinned", False)),
    }


def _locate_preview_run_dir(preview_base: Path, entry: dict[str, Any] | None) -> Path | None:
    """Locate the extracted run directory containing manifest.json inside a preview dir."""
    candidates: list[Path] = []
    if isinstance(entry, dict):
        arc_root = str(entry.get("arc_root_name") or "").strip()
        if arc_root:
            candidates.append(preview_base / arc_root)
    candidates.append(preview_base)
    if preview_base.is_dir():
        candidates.extend(sorted(d for d in preview_base.iterdir() if d.is_dir()))
    for cand in candidates:
        if (cand / "manifest.json").is_file():
            return cand
    manifest_path = min(preview_base.rglob("manifest.json"), key=lambda p: len(p.parts), default=None)
    return manifest_path.parent if manifest_path is not None else None


def _inspect_archived_run_preview(
    run_id: str,
    *,
    task_id: str | None,
    home_override: Path | str | None,
    origin: str,
) -> dict[str, Any]:
    """Read-only inspect fallback for an archived run via temp preview extraction."""
    archived_entries = list_archived(kind="run", home_override=home_override, origin=origin)
    entry = next(
        (
            e
            for e in archived_entries
            if run_id in (str(e.get("item_id") or ""), str(e.get("id") or ""))
        ),
        None,
    )
    lookup_id = str(entry.get("item_id") or run_id) if entry is not None else run_id
    preview = extract_archive_preview(lookup_id, home_override=home_override, origin=origin)
    preview_base = Path(str(preview["preview_dir"]))
    run_root = _locate_preview_run_dir(preview_base, entry)
    if run_root is None:
        raise FileNotFoundError(f"Archived run manifest missing in preview: {run_id}")

    manifest_raw = json.loads((run_root / "manifest.json").read_text(encoding="utf-8"))
    routes_map: dict[str, Any] = {}
    for route in manifest_raw.get("routes") or []:
        if isinstance(route, dict) and route.get("task_id"):
            routes_map[str(route["task_id"])] = route

    results_map = manifest_raw.get("results") or {}
    items: list[dict[str, Any]] = []
    for tid, res in results_map.items():
        if task_id and tid != task_id:
            continue
        res_dict = res if isinstance(res, dict) else {}
        tdir = run_root / "tasks" / str(tid)
        status = str(res_dict.get("status") or "")
        diagnostics = (
            DispatcherEngine._collect_diagnostics(tdir)
            if tdir.is_dir() and status in ("failed", "verify_failed")
            else None
        )
        items.append(
            {
                "diagnostics": diagnostics,
                "task_id": str(tid),
                "route": routes_map.get(str(tid)),
                "result": res_dict,
                "diff_path": str(tdir / "diff.patch"),
                "events_path": str(tdir / "events.jsonl"),
                "stderr_path": str(tdir / "stderr.log"),
            }
        )

    canonical_run_id = str(manifest_raw.get("run_id") or (entry or {}).get("id") or run_id)
    archive_info = (
        dict(entry)
        if isinstance(entry, dict)
        else {
            "item_id": preview.get("item_id"),
            "archived_at": preview.get("archived_at"),
            "origin": preview.get("origin"),
        }
    )
    return {
        "run_id": canonical_run_id,
        "run_name": str(manifest_raw.get("run_name") or canonical_run_id),
        "status": str(manifest_raw.get("status") or "unknown"),
        "tasks": items,
        "archived": True,
        "archive_info": archive_info,
        "restore_hint": f"castrun archive restore {canonical_run_id}",
    }


def build_mcp_server(
    home_override: Path | str | None = None,
    origin: str | None = None,
) -> Any:
    """Construct the stdio lowlevel MCP Server with MCP App UI support."""
    if not _MCP_AVAILABLE:
        raise RuntimeError(
            "The `mcp` package is not installed in this Python interpreter. "
            "Install optional MCP dependencies (`pip install '.[mcp]'`) and run via `.venv/bin/python -m castrun.mcp_server`."
        )

    resolved_origin = resolve_origin(origin)

    async def on_list_tools(ctx: Any, params: Any) -> Any:
        return types.ListToolsResult(tools=_tool_definitions())

    async def on_list_resources(ctx: Any, params: Any) -> Any:
        return types.ListResourcesResult(
            resources=[
                types.Resource(
                    name="CastRun Monitor",
                    title="CastRun Monitor",
                    uri=APP_URI,
                    description="Live timeline, diff, and log viewer for castrun runs.",
                    mimeType=APP_MIME,
                    _meta={"ui": {"prefersBorder": False, "permissions": {"clipboardWrite": {}}}},
                )
            ]
        )

    async def on_read_resource(ctx: Any, params: Any) -> Any:
        uri_str = str(params.uri)
        if uri_str != APP_URI:
            raise ValueError(f"Unknown resource URI: {uri_str}")
        return types.ReadResourceResult(
            contents=[
                types.TextResourceContents(
                    uri=APP_URI,
                    mimeType=APP_MIME,
                    text=load_monitor_html(),
                    _meta={"ui": {"prefersBorder": False, "permissions": {"clipboardWrite": {}}}},
                )
            ]
        )

    async def on_call_tool(ctx: Any, params: Any) -> Any:
        name = params.name
        args = dict(params.arguments or {})
        try:
            if name == "open_monitor":
                runs = list_runs(limit=30, home_override=home_override, origin=resolved_origin)
                monitor_config = load_monitor_config(home_override=home_override)
                desktop_focus_key = (
                    "antigravity_desktop"
                    if resolved_origin in ("antigravity", "unknown")
                    else None
                )
                focus = consume_monitor_focus(
                    home_override,
                    resolved_origin,
                    focus_key=desktop_focus_key,
                )
                raw_req_id = args.get("run_id")
                req_id = str(raw_req_id).strip() if isinstance(raw_req_id, str) and raw_req_id.strip() else None
                focus_run_id = (
                    str(focus["run_id"]).strip()
                    if isinstance(focus, dict)
                    and isinstance(focus.get("run_id"), str)
                    and focus["run_id"].strip()
                    else None
                )
                raw_ws_arg = args.get("workspace")
                raw_ws = str(raw_ws_arg).strip() if isinstance(raw_ws_arg, str) and raw_ws_arg.strip() else None
                try:
                    cfg = load_config(home_override, origin=resolved_origin)
                except Exception:
                    cfg = {}

                focus_ws_context = (
                    _resolve_focus_workspace_context(
                        focus,
                        config=cfg,
                        runs=runs,
                        home_override=home_override,
                        origin=resolved_origin,
                    )
                    if not raw_ws
                    else None
                )
                if focus_ws_context is None and not raw_ws and desktop_focus_key is not None:
                    desktop_ctx = read_antigravity_desktop_context(home_override)
                    focus_ws_context = _resolve_focus_workspace_context(
                        desktop_ctx,
                        config=cfg,
                        runs=runs,
                        home_override=home_override,
                        origin=resolved_origin,
                    )
                if focus_ws_context is not None:
                    host_ws_context = focus_ws_context
                else:
                    root_folders = await _try_list_roots_folders(ctx) if not raw_ws else []
                    host_ws_context = _resolve_open_monitor_workspace_context(
                        raw_workspace=raw_ws,
                        detail=None,
                        root_folders=root_folders,
                        config=cfg,
                        infer_from_detail=False,
                        home_override=home_override,
                        origin=resolved_origin,
                    )

                def _pick_default_run_id() -> str | None:
                    if _has_workspace_context(host_ws_context):
                        for item in runs:
                            if _run_matches_workspace_context(item, host_ws_context):
                                return str(item["run_id"])
                        return None
                    return str(runs[0]["run_id"]) if runs else None

                explicit_target = False
                if req_id:
                    target_id: str | None = req_id
                    explicit_target = True
                elif focus_run_id:
                    target_id = focus_run_id
                    explicit_target = True
                else:
                    target_id = _pick_default_run_id()

                target_run: dict[str, Any] | None = None
                if target_id:
                    try:
                        target_run = _resolve_target_run_meta(
                            target_id,
                            runs,
                            config=cfg,
                            home_override=home_override,
                            origin=resolved_origin,
                        )
                    except FileNotFoundError:
                        if not req_id and focus_run_id and target_id == focus_run_id:
                            target_id = _pick_default_run_id()
                            explicit_target = False
                            target_run = (
                                _resolve_target_run_meta(
                                    target_id,
                                    runs,
                                    config=cfg,
                                    home_override=home_override,
                                    origin=resolved_origin,
                                )
                                if target_id
                                else None
                            )
                        else:
                            raise

                if _has_workspace_context(host_ws_context):
                    ws_context = host_ws_context
                else:
                    ws_context = _resolve_open_monitor_workspace_context(
                        raw_workspace=None,
                        detail=target_run,
                        root_folders=[],
                        config=cfg,
                        infer_from_detail=explicit_target,
                        home_override=home_override,
                        origin=resolved_origin,
                    )

                target_status = target_run.get("status") if isinstance(target_run, dict) else None
                summary = (
                    f"Opened CastRun Monitor for `{target_id}` (status={target_status})."
                    if target_id and target_run
                    else "Opened CastRun Monitor (no runs found yet)."
                )
                return _ok_result(
                    security.redact_secrets(summary),
                    security.redact_deep(
                        {
                            "origin": resolved_origin,
                            "runs": runs,
                            "selected_run_id": target_id,
                            "detail": None,
                            "detail_deferred": bool(target_id),
                            "workspace_context": ws_context,
                            "monitor_config": monitor_config,
                            "focus": focus,
                        }
                    ),
                )

            if name == "list_runs":
                limit = int(args.get("limit") or 20)
                include_archived = bool(args.get("include_archived", False))
                runs = list(list_runs(limit=limit, home_override=home_override, origin=resolved_origin))
                if include_archived:
                    existing_ids = {str(r.get("run_id") or "") for r in runs if isinstance(r, dict)}
                    try:
                        archived_entries = list_archived(
                            kind="run",
                            home_override=home_override,
                            origin=resolved_origin,
                        )
                    except Exception:
                        archived_entries = []
                    for entry in archived_entries:
                        norm_entry = _normalize_archived_run_entry(entry)
                        if norm_entry["run_id"] and norm_entry["run_id"] not in existing_ids:
                            runs.append(norm_entry)
                            existing_ids.add(norm_entry["run_id"])
                    if limit > 0:
                        runs = runs[:limit]
                archive_hint = _build_archive_hint(home_override=home_override, origin=resolved_origin)
                payload = security.redact_deep({"runs": runs, "archive_hint": archive_hint})
                return _ok_result(json.dumps(payload, ensure_ascii=False, indent=2), payload)

            if name == "get_run_status":
                run_id = str(args["run_id"])
                detail = security.redact_deep(
                    get_run_live_detail(run_id, home_override=home_override, origin=resolved_origin)
                )
                lite_tasks: list[dict[str, Any]] = []
                for t in detail["tasks"]:
                    task_entry: dict[str, Any] = {
                        "task_id": t["task_id"],
                        "status": t["status"],
                        "worker": t["worker"],
                        "model": t["model"],
                        "elapsed_seconds": t["elapsed_seconds"],
                        "latest_step": t["timeline"][-1] if t["timeline"] else None,
                    }
                    if t.get("pending_question") is not None:
                        task_entry["pending_question"] = t["pending_question"]
                    lite_tasks.append(task_entry)
                lite = {
                    "run_id": detail["run_id"],
                    "run_name": detail["run_name"],
                    "status": detail["status"],
                    "runner_pid": detail["runner_pid"],
                    "runner_alive": detail["runner_alive"],
                    "needs_input_count": int(detail.get("needs_input_count") or 0),
                    "tasks": lite_tasks,
                }
                return _ok_result(json.dumps(lite, ensure_ascii=False, indent=2), lite)

            if name == "inspect_run":
                run_id = str(args["run_id"])
                task_id = args.get("task_id")
                norm_task_id = str(task_id) if task_id else None
                try:
                    payload = DispatcherEngine(home_override=home_override, origin=resolved_origin).inspect_run(
                        run_id, task_id=norm_task_id
                    )
                except FileNotFoundError as active_err:
                    try:
                        payload = _inspect_archived_run_preview(
                            run_id,
                            task_id=norm_task_id,
                            home_override=home_override,
                            origin=resolved_origin,
                        )
                    except FileNotFoundError:
                        raise active_err
                redacted = security.redact_deep(payload)
                return _ok_result(json.dumps(redacted, ensure_ascii=False, indent=2), redacted)

            if name in ("reply_task", "app_reply_task"):
                raw_run_id = args.get("run_id")
                if not isinstance(raw_run_id, str) or not raw_run_id.strip():
                    raise ValueError(f"{name} requires non-empty string 'run_id'")
                run_id = security.validate_safe_id(raw_run_id.strip(), label="run_id")

                raw_task_id = args.get("task_id")
                if name == "app_reply_task":
                    if not isinstance(raw_task_id, str) or not raw_task_id.strip():
                        raise ValueError("app_reply_task requires non-empty string 'task_id'")
                    task_id: str | None = security.validate_safe_id(raw_task_id.strip(), label="task_id")
                elif raw_task_id is None or (isinstance(raw_task_id, str) and not raw_task_id.strip()):
                    task_id = None
                elif isinstance(raw_task_id, str):
                    task_id = security.validate_safe_id(raw_task_id.strip(), label="task_id")
                else:
                    raise ValueError("task_id must be a string")

                raw_answer = args.get("answer")
                if raw_answer is not None and not isinstance(raw_answer, str):
                    raise ValueError("answer must be a string")

                raw_option_id = args.get("option_id")
                if raw_option_id is not None:
                    if isinstance(raw_option_id, bool) or not isinstance(raw_option_id, (str, int)):
                        raise ValueError("option_id must be a string")
                    option_id: str | None = str(raw_option_id)
                else:
                    option_id = None

                raw_origin = args.get("origin")
                if raw_origin is not None:
                    if not isinstance(raw_origin, str):
                        raise ValueError(f"Invalid origin identifier: {raw_origin!r}")
                    target_origin = (
                        normalize_origin(raw_origin, strict=True)
                        if raw_origin.strip()
                        else resolved_origin
                    )
                else:
                    target_origin = resolved_origin

                res = DispatcherEngine(
                    home_override=home_override,
                    origin=target_origin,
                ).reply_task(
                    run_id,
                    task_id,
                    answer=raw_answer,
                    option_id=option_id,
                    abort=bool(args.get("abort", False)),
                    escalate=bool(args.get("escalate", False)),
                    replied_by="mcp",
                    detach=True,
                )
                redacted = security.redact_deep(res)
                return _ok_result(json.dumps(redacted, ensure_ascii=False, indent=2), redacted)

            if name == "app_list_runs":
                limit = int(args.get("limit") or 30)
                runs = list_runs(limit=limit, home_override=home_override, origin=resolved_origin)
                ws_filter = resolve_workspace_filter(
                    workspace_file=args.get("workspace_file"),
                    workspace_folders=args.get("workspace_folders"),
                    home_override=home_override,
                    origin=resolved_origin,
                )
                return _ok_result(
                    f"{len(runs)} runs",
                    security.redact_deep(
                        {
                            "origin": resolved_origin,
                            "runs": runs,
                            "matched_project_keys": ws_filter["matched_project_keys"],
                            "matched_paths": ws_filter["matched_paths"],
                            "workspace_label": ws_filter["workspace_label"],
                        }
                    ),
                )

            if name == "app_list_external_sessions":
                kwargs: dict[str, Any] = {
                    "home_override": home_override,
                    "origin": resolved_origin,
                }
                if args.get("max_age_seconds") not in (None, ""):
                    kwargs["max_age_seconds"] = int(args["max_age_seconds"])
                payload = security.redact_deep(list_external_sessions(**kwargs))
                count = len(payload["sessions"])
                return _ok_result(f"{count} external sessions", payload)

            if name == "app_get_run_detail":
                run_id = str(args["run_id"])
                detail = security.redact_deep(
                    get_run_live_detail(run_id, home_override=home_override, origin=resolved_origin)
                )
                return _ok_result(f"Run {run_id}: {detail['status']}", detail)

            if name == "app_get_task_diff":
                run_id = str(args["run_id"])
                task_id = str(args["task_id"])
                artifacts = get_task_artifacts(
                    run_id,
                    task_id,
                    home_override=home_override,
                    origin=resolved_origin,
                )
                redacted = security.redact_deep(artifacts)
                summary_text = security.redact_secrets(f"Artifacts for {run_id}/{task_id}")
                return _ok_result(summary_text, redacted)

            if name == "app_get_handoff":
                run_id = security.validate_safe_id(str(args["run_id"]), label="run_id")
                prompt = security.redact_secrets(
                    build_handoff(run_id, home_override=home_override, origin=resolved_origin)
                )
                target = resolve_run_handoff_target(
                    run_id,
                    home_override=home_override,
                    origin=resolved_origin,
                )
                payload = security.redact_deep(
                    {
                        "run_id": run_id,
                        "handoff_prompt": prompt,
                        "target_workspace": target.get("target_workspace", ""),
                        "target_project_label": target.get("target_project_label", ""),
                        "target_project_id": target.get("target_project_id"),
                    }
                )
                return _ok_result(prompt, payload)

            if name == "app_create_acceptance_session":
                run_id = security.validate_safe_id(str(args.get("run_id") or ""), label="run_id")
                raw_prompt = args.get("prompt")
                if raw_prompt is not None and not isinstance(raw_prompt, str):
                    return _err_result("app_create_acceptance_session requires string 'prompt'")
                result = create_manual_acceptance_conversation(
                    run_id,
                    home_override=home_override,
                    origin=resolved_origin,
                    handoff_prompt=raw_prompt,
                )
                redacted = security.redact_deep(result)
                return _ok_result(json.dumps(redacted, ensure_ascii=False), redacted)

            if name == "app_kill_run":
                run_id = str(args["run_id"])
                res = security.redact_deep(
                    kill_run_process(run_id, home_override=home_override, origin=resolved_origin)
                )
                return _ok_result(json.dumps(res, ensure_ascii=False), res)

            if name == "app_get_control_state":
                pause_state = security.get_writes_paused_state(home_override)
                active_locks = get_active_resource_locks(
                    home_override=home_override,
                    origin=resolved_origin,
                )
                payload = {
                    "runtime_version": __version__,
                    "pause_writes": pause_state,
                    "active_locks": active_locks,
                    "resource_locks": active_locks,
                }
                return _ok_result(json.dumps(payload, ensure_ascii=False), payload)

            if name == "app_set_pause_writes":
                raw_paused = args.get("paused")
                if not isinstance(raw_paused, bool):
                    return _err_result("app_set_pause_writes requires boolean 'paused'")
                reason = str(args.get("reason") or "")
                state = security.set_writes_paused(
                    raw_paused,
                    reason=reason,
                    home_override=home_override,
                )
                payload = {"pause_writes": state, **state}
                return _ok_result(json.dumps(payload, ensure_ascii=False), payload)

            if name == "app_rollback_run":
                run_id = str(args["run_id"])
                raw_task_id = args.get("task_id")
                raw_repo = args.get("repo")
                task_id = str(raw_task_id).strip() if raw_task_id not in (None, "") else None
                repo = str(raw_repo).strip() if raw_repo not in (None, "") else None
                report = DispatcherEngine(
                    home_override=home_override,
                    origin=resolved_origin,
                ).rollback_run(
                    run_id,
                    task_id=task_id,
                    repo=repo,
                )
                redacted = security.redact_deep(report)
                return _ok_result(json.dumps(redacted, ensure_ascii=False, indent=2), redacted)

            if name == "app_get_monitor_config":
                payload = security.redact_deep(load_monitor_config(home_override=home_override))
                return _ok_result(json.dumps(payload, ensure_ascii=False), payload)

            if name == "app_update_monitor_config":
                patch = extract_monitor_config_patch(args)
                updated = security.redact_deep(
                    save_monitor_config(patch, home_override=home_override)
                )
                return _ok_result(json.dumps(updated, ensure_ascii=False), updated)

            if name == "app_reset_monitor_config":
                defaults = security.redact_deep(reset_monitor_config(home_override=home_override))
                return _ok_result(json.dumps(defaults, ensure_ascii=False), defaults)

            if name == "app_get_overlay_diagnostics":
                diag = security.redact_deep(get_overlay_diagnostics(home_override=home_override))
                return _ok_result(json.dumps(diag, ensure_ascii=False), diag)

            if name == "app_authorize_overlay_host":
                raw_host = args.get("host")
                if not isinstance(raw_host, str) or not raw_host.strip():
                    return _err_result("app_authorize_overlay_host requires non-empty string 'host'")
                res = security.redact_deep(
                    authorize_overlay_host(raw_host.strip(), home_override=home_override)
                )
                return _ok_result(json.dumps(res, ensure_ascii=False), res)

            if name == "app_consume_monitor_focus":
                desktop_focus_key = (
                    "antigravity_desktop"
                    if resolved_origin in ("antigravity", "unknown")
                    else None
                )
                consumed_focus = consume_monitor_focus(
                    home_override,
                    resolved_origin,
                    focus_key=desktop_focus_key,
                )
                desktop_ws_ctx: dict[str, Any] | None = None
                desktop_ctx_ts: float | None = None
                if isinstance(consumed_focus, dict) or desktop_focus_key is not None:
                    try:
                        cfg = load_config(home_override, origin=resolved_origin)
                    except Exception:
                        cfg = {}
                else:
                    cfg = {}

                if isinstance(consumed_focus, dict):
                    recent_runs = (
                        list_runs(limit=30, home_override=home_override, origin=resolved_origin)
                        if consumed_focus.get("project_label") and not consumed_focus.get("workspace_folders")
                        else []
                    )
                    ws_ctx = _resolve_focus_workspace_context(
                        consumed_focus,
                        config=cfg,
                        runs=recent_runs,
                        home_override=home_override,
                        origin=resolved_origin,
                    )
                    if ws_ctx is None and desktop_focus_key is not None:
                        desktop_ctx = read_antigravity_desktop_context(home_override)
                        if desktop_ctx is not None:
                            if desktop_ctx.get("project_label") and not desktop_ctx.get("workspace_folders") and not recent_runs:
                                recent_runs = list_runs(limit=30, home_override=home_override, origin=resolved_origin)
                            ws_ctx = _resolve_focus_workspace_context(
                                desktop_ctx,
                                config=cfg,
                                runs=recent_runs,
                                home_override=home_override,
                                origin=resolved_origin,
                            )
                    if ws_ctx is not None:
                        consumed_focus["workspace_context"] = ws_ctx
                elif desktop_focus_key is not None:
                    desktop_ctx = read_antigravity_desktop_context(home_override)
                    if desktop_ctx is not None:
                        recent_runs = (
                            list_runs(limit=30, home_override=home_override, origin=resolved_origin)
                            if desktop_ctx.get("project_label") and not desktop_ctx.get("workspace_folders")
                            else []
                        )
                        desktop_ws_ctx = _resolve_focus_workspace_context(
                            desktop_ctx,
                            config=cfg,
                            runs=recent_runs,
                            home_override=home_override,
                            origin=resolved_origin,
                        )
                        if desktop_ws_ctx is not None:
                            desktop_ctx_ts = float(desktop_ctx.get("ts") or 0.0)

                result_body: dict[str, Any] = {
                    "origin": resolved_origin,
                    "focus": consumed_focus,
                }
                if desktop_ws_ctx is not None:
                    result_body["desktop_workspace_context"] = desktop_ws_ctx
                    if desktop_ctx_ts:
                        result_body["desktop_context_ts"] = desktop_ctx_ts
                payload = security.redact_deep(result_body)
                return _ok_result(json.dumps(payload, ensure_ascii=False), payload)

            if name == "app_load_mermaid_bundle":
                js_code = load_mermaid_bundle()
                payload = {"ok": bool(js_code), "js": js_code}
                return _ok_result(json.dumps(payload, ensure_ascii=False), payload)

            if name == "app_load_katex_bundle":
                js_code = load_katex_bundle()
                payload = {"ok": bool(js_code), "js": js_code}
                return _ok_result(json.dumps(payload, ensure_ascii=False), payload)

            return _err_result(f"Unknown tool: {name}")
        except Exception as exc:
            return _err_result(security.redact_secrets(f"{name} failed: {exc}"))

    return Server(
        "castrun",
        version=__version__,
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
        on_list_resources=on_list_resources,
        on_read_resource=on_read_resource,
    )


async def _serve_stdio(
    home_override: Path | str | None = None,
    origin: str | None = None,
) -> None:
    resolved_origin = resolve_origin(origin)
    server = build_mcp_server(home_override=home_override, origin=resolved_origin)
    lease_keeper = OverlayOwnerLeaseKeeper(
        "mcp",
        os.getpid(),
        home_override=home_override,
        spawn_if_needed=True,
        register_fn=register_overlay_owner,
        unregister_fn=unregister_overlay_owner,
    )
    lease_keeper.start()
    try:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(
                read_stream,
                write_stream,
                server.create_initialization_options(),
            )
    finally:
        lease_keeper.stop()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="castrun.mcp_server")
    parser.add_argument("--home", default=None, help="castrun home directory override")
    parser.add_argument(
        "--origin",
        default=None,
        help="Dispatch client origin override (antigravity|cursor|codebuddy)",
    )
    args = parser.parse_args(argv)
    home: Path | None = Path(args.home).expanduser() if args.home else None
    resolved_origin = resolve_origin(args.origin)
    asyncio.run(_serve_stdio(home_override=home, origin=resolved_origin))


if __name__ == "__main__":
    main()
