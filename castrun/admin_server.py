"""Pure-local loopback Admin HTTP + SSE server (`127.0.0.1:28891`) for CastRun Monitor."""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import threading
import time
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from . import __version__, security
from .cli import build_handoff
from .config import atomic_write_json, get_home_dir
from .engine import DispatcherEngine
from .external_sessions import list_external_sessions
from .mcp_server import load_katex_bundle, load_mermaid_bundle, load_monitor_html
from .monitor_config import (
    SUPPORTED_OVERLAY_HOSTS,
    load_monitor_config,
    reset_monitor_config,
    save_monitor_config,
)
from .notify import (
    create_manual_acceptance_conversation,
    resolve_run_handoff_target,
)
from .origin import normalize_origin, resolve_origin
from .overlay_hosts import authorize_overlay_host, get_overlay_diagnostics
from .store import RunStore
from .timeline import (
    get_active_resource_locks,
    get_run_detail_from_dir,
    get_run_live_detail,
    get_task_artifacts,
    get_task_artifacts_from_dir,
    kill_run_process,
    list_runs,
    resolve_workspace_filter,
)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 28891

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_ACTIVE_RUN_STATUSES = frozenset({"queued", "running", "pending"})
_FAILED_STATUSES = frozenset({"failed", "partial", "verify_failed"})
_FOCUS_TTL_SECONDS = 30.0
_VALID_FOCUS_TABS = ("timeline", "diff", "logs")
_FOCUS_LOCK = threading.Lock()
_MAX_REQUEST_BODY_BYTES = 1 * 1024 * 1024  # 1 MiB
_MAX_SSE_CONNECTIONS = 32
_ADMIN_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)


def is_loopback_host(host_header: str | None) -> bool:
    """Return True strictly when *host_header* targets a loopback host with optional valid port."""
    if not host_header or not isinstance(host_header, str):
        return False
    raw = host_header.strip()
    if not raw or any(ch in raw for ch in ("/", "\\", "@", " ", "\t", "\r", "\n")):
        return False

    hostname = ""
    port_str: str | None = None

    if raw.startswith("["):
        end_bracket = raw.find("]")
        if end_bracket <= 1:
            return False
        hostname = raw[1:end_bracket].lower()
        rest = raw[end_bracket + 1 :]
        if rest:
            if not rest.startswith(":"):
                return False
            port_str = rest[1:]
    else:
        if raw.count(":") > 1:
            return False
        if ":" in raw:
            hostname_raw, port_str = raw.split(":", 1)
            hostname = hostname_raw.lower()
        else:
            hostname = raw.lower()

    if hostname not in _LOOPBACK_HOSTS:
        return False

    if port_str is not None:
        if not port_str.isdigit():
            return False
        port = int(port_str)
        if port < 1 or port > 65535:
            return False

    return True


def is_loopback_origin(origin_header: str | None) -> bool:
    """Return True if *origin_header* is absent or strictly a loopback http(s) origin."""
    if origin_header is None:
        return True
    raw = origin_header.strip()
    if not raw or raw.lower() == "null":
        return False
    try:
        parsed = urlparse(raw)
    except Exception:
        return False
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return False
    hostname = (parsed.hostname or "").lower()
    if hostname not in _LOOPBACK_HOSTS:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    if port is not None and (port < 1 or port > 65535):
        return False
    return True


class _EventBroadcaster:
    """Thread-safe signal hub waking active SSE streams immediately on local mutations."""

    def __init__(self, max_connections: int = _MAX_SSE_CONNECTIONS) -> None:
        self._lock = threading.Lock()
        self._waiters: set[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = set()
        self._max_connections = max(1, int(max_connections))

    def register(self, loop: asyncio.AbstractEventLoop, event: asyncio.Event) -> None:
        with self._lock:
            self._waiters.add((loop, event))

    def try_register(self, loop: asyncio.AbstractEventLoop, event: asyncio.Event) -> bool:
        with self._lock:
            if len(self._waiters) >= self._max_connections:
                return False
            self._waiters.add((loop, event))
            return True

    def unregister(self, loop: asyncio.AbstractEventLoop, event: asyncio.Event) -> None:
        with self._lock:
            self._waiters.discard((loop, event))

    def notify(self) -> None:
        with self._lock:
            waiters = list(self._waiters)
        for loop, event in waiters:
            if not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(event.set)
                except RuntimeError:
                    pass


def _parse_int_param(raw: str | None, default: int, *, minimum: int, maximum: int) -> int:
    if raw is None or not str(raw).strip():
        return default
    try:
        val = int(str(raw).strip())
    except ValueError:
        return default
    return max(minimum, min(maximum, val))


def _parse_float_param(raw: str | None, default: float, *, minimum: float, maximum: float) -> float:
    if raw is None or not str(raw).strip():
        return default
    try:
        val = float(str(raw).strip())
    except ValueError:
        return default
    return max(minimum, min(maximum, val))


def _format_sse_event(event_name: str, payload: dict[str, Any]) -> str:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event_name}\ndata: {data}\n\n"


def _parse_iso_ts(raw: Any) -> float | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    cleaned = raw.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _compute_run_elapsed(run: dict[str, Any], now: float) -> float:
    status = str(run.get("status") or "")
    created_ts = _parse_iso_ts(run.get("created_at"))
    updated_ts = _parse_iso_ts(run.get("updated_at"))
    if status in _ACTIVE_RUN_STATUSES:
        if created_ts is not None:
            return round(max(0.0, now - created_ts), 1)
        task_elapsed = [
            float(t["elapsed_seconds"])
            for t in (run.get("active_tasks") or [])
            if isinstance(t, dict)
            and isinstance(t.get("elapsed_seconds"), (int, float))
            and not isinstance(t.get("elapsed_seconds"), bool)
        ]
        return round(max(task_elapsed, default=0.0), 1)
    if created_ts is not None and updated_ts is not None:
        return round(max(0.0, updated_ts - created_ts), 1)
    return 0.0


def _get_focus_file_path(home_override: Path | str | None = None) -> Path:
    return get_home_dir(home_override) / "state" / "monitor_focus.json"


def _read_focus_map_unlocked(path: Path) -> dict[str, dict[str, Any]]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for k, v in raw.items():
        if isinstance(k, str) and isinstance(v, dict):
            out[k] = v
    return out


def _is_focus_valid(entry: Any, now: float, ttl: float = _FOCUS_TTL_SECONDS) -> bool:
    if not isinstance(entry, dict):
        return False
    ts = entry.get("ts")
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        return False
    return (now - float(ts)) <= ttl


def _write_monitor_focus(
    home_override: Path | str | None,
    origin_key: str,
    *,
    storage_key: str | None = None,
    run_id: str | None,
    task_id: str | None,
    open_settings: bool,
    workspace: str | None = None,
    conversation_id: str | None = None,
    project_id: str | None = None,
    project_label: str | None = None,
    tab: str | None = None,
) -> dict[str, Any]:
    now = time.time()
    focus: dict[str, Any] = {
        "origin": origin_key,
        "run_id": run_id,
        "task_id": task_id,
        "open_settings": bool(open_settings),
        "ts": now,
    }
    if storage_key:
        focus["host_id"] = storage_key
    if workspace:
        focus["workspace"] = workspace
    if conversation_id:
        focus["conversation_id"] = conversation_id
    if project_id:
        focus["project_id"] = project_id
    if project_label:
        focus["project_label"] = project_label
    if tab in _VALID_FOCUS_TABS:
        focus["tab"] = tab
    focus_path = _get_focus_file_path(home_override)
    key_to_store = (storage_key or "").strip() or origin_key
    with _FOCUS_LOCK:
        data = _read_focus_map_unlocked(focus_path)
        cleaned = {k: v for k, v in data.items() if _is_focus_valid(v, now)}
        cleaned[key_to_store] = focus
        atomic_write_json(focus_path, cleaned)
    return focus


def _read_monitor_focus(
    home_override: Path | str | None,
    origin_key: str,
    *,
    consume: bool = False,
) -> dict[str, Any] | None:
    now = time.time()
    focus_path = _get_focus_file_path(home_override)
    with _FOCUS_LOCK:
        data = _read_focus_map_unlocked(focus_path)
        entry = data.get(origin_key)
        if not _is_focus_valid(entry, now):
            if origin_key in data:
                del data[origin_key]
                atomic_write_json(focus_path, data)
            return None
        assert entry is not None
        focus: dict[str, Any] = {
            "origin": str(entry.get("origin") or origin_key),
            "run_id": entry.get("run_id"),
            "task_id": entry.get("task_id"),
            "open_settings": bool(entry.get("open_settings", False)),
            "ts": float(entry["ts"]),
        }
        for extra_key in ("workspace", "conversation_id", "project_id", "project_label"):
            val = entry.get(extra_key)
            if isinstance(val, str) and val.strip():
                focus[extra_key] = val.strip()
        raw_tab = entry.get("tab")
        if isinstance(raw_tab, str):
            tab_val = raw_tab.strip()
            if tab_val in _VALID_FOCUS_TABS:
                focus["tab"] = tab_val
        if consume:
            del data[origin_key]
            atomic_write_json(focus_path, data)
        return focus


def _config_digest(cfg: dict[str, Any]) -> str:
    encoded = json.dumps(cfg, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


_ARCHIVE_SUMMARY_TTL_SECONDS = 15.0


class _ArchiveSummaryCache:
    """Thread-safe short-TTL cache for `/api/archive/summary` payloads."""

    def __init__(self, ttl: float = _ARCHIVE_SUMMARY_TTL_SECONDS) -> None:
        self._ttl = ttl
        self._lock = threading.Lock()
        self._items: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}

    def get(self, key: tuple[Any, ...]) -> dict[str, Any] | None:
        with self._lock:
            hit = self._items.get(key)
            if hit is None:
                return None
            if time.monotonic() - hit[0] > self._ttl:
                self._items.pop(key, None)
                return None
            return json.loads(json.dumps(hit[1]))

    def put(self, key: tuple[Any, ...], payload: dict[str, Any]) -> None:
        with self._lock:
            self._items[key] = (time.monotonic(), json.loads(json.dumps(payload)))

    def invalidate(self) -> None:
        with self._lock:
            self._items.clear()


def _archive_ws_match(entry: dict[str, Any], workspace: str | None) -> bool:
    needle = (workspace or "").strip()
    if not needle:
        return True
    try:
        resolved = str(Path(needle).expanduser().resolve())
    except OSError:
        resolved = needle
    for key in ("workspace", "workspace_key", "repo_path"):
        val = str(entry.get(key) or "")
        if val and (val == needle or val == resolved or needle in val):
            return True
    return False


def _archive_origins(home_override: Path | str | None, current: str, all_origins: bool) -> list[str]:
    """Return target origin buckets (`all_origins` scans every bucket present on disk)."""
    if not all_origins:
        return [current]
    from .config import get_archive_dir, get_runs_dir
    from .origin import KNOWN_ORIGINS

    names: set[str] = {current}
    for root in (get_runs_dir(home_override, origin=None), get_archive_dir(home_override, origin=None)):
        if root.is_dir():
            for entry in root.iterdir():
                if entry.is_dir():
                    try:
                        names.add(normalize_origin(entry.name, strict=True))
                    except ValueError:
                        continue
    ordered = [o for o in KNOWN_ORIGINS if o in names]
    ordered.extend(sorted(names - set(ordered)))
    return ordered


def _truthy(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on")


def _archive_purgeable(
    home_override: Path | str | None,
    origin: str,
    workspace: str | None,
    purge_days: int,
) -> list[dict[str, Any]]:
    from .archive import _parse_iso_ts, list_archived

    rows: list[dict[str, Any]] = []
    for entry in list_archived(home_override=home_override, origin=origin):
        if entry.get("pinned") or not _archive_ws_match(entry, workspace):
            continue
        ts = _parse_iso_ts(entry.get("archived_at"))
        if ts is not None and (time.time() - ts) / 86400.0 >= purge_days:
            rows.append(entry)
    return rows


def _archive_scan_payload(
    home_override: Path | str | None,
    origins: list[str],
    workspace: str | None,
    include_repo: bool,
) -> dict[str, Any]:
    from .archive import list_archived, load_retention_config, scan_archive, scan_repo_artifacts

    purge_days = int(load_retention_config(home_override=home_override)["purge_after_archive_days"])
    candidates: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    purge: list[dict[str, Any]] = []
    repo_warnings: list[dict[str, Any]] = []
    repo_temp: list[dict[str, Any]] = []
    archived_count = 0
    for org in origins:
        scan = scan_archive(home_override=home_override, origin=org)
        candidates.extend({**i, "origin": org} for i in scan["eligible"] if _archive_ws_match(i, workspace))
        blocked.extend({**i, "origin": org} for i in scan["blocked"] if _archive_ws_match(i, workspace))
        purge.extend(
            {**i, "origin": org} for i in _archive_purgeable(home_override, org, workspace, purge_days)
        )
        archived_count += len(list_archived(home_override=home_override, origin=org))
        if include_repo and workspace:
            repo = scan_repo_artifacts(workspace, home_override=home_override, origin=org)
            repo_warnings.extend({**w, "origin": org} for w in repo.get("tracked_warnings") or [])
            repo_temp.extend({**w, "origin": org} for w in repo.get("temp_candidates") or [])
    summary = {
        "candidate_count": len(candidates),
        "reclaimable_bytes": sum(int(i.get("size_bytes") or 0) for i in candidates),
        "purge_candidate_count": len(purge),
        "purge_bytes": sum(int(i.get("archive_size_bytes") or 0) for i in purge),
        "blocked_count": len(blocked),
        "repo_warning_count": len(repo_warnings),
        "archived_count": archived_count,
        "origin": origins[0] if len(origins) == 1 else "all",
    }
    return {
        "archive_candidates": candidates,
        "blocked": blocked,
        "purge_candidates": purge,
        "repo_tracked_warnings": repo_warnings,
        "repo_temp_candidates": repo_temp,
        "summary": summary,
    }


def create_admin_app(
    *,
    home_override: Path | str | None = None,
    origin: str | None = None,
    csrf_token: str | None = None,
    sse_poll_interval: float = 1.0,
    max_sse_connections: int = _MAX_SSE_CONNECTIONS,
    max_request_body_bytes: int = _MAX_REQUEST_BODY_BYTES,
) -> Any:
    """Build the loopback-only Starlette ASGI app serving Monitor UI, REST API, and SSE."""
    try:
        from starlette.applications import Starlette
        from starlette.middleware import Middleware
        from starlette.middleware.base import BaseHTTPMiddleware
        from starlette.requests import Request
        from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
        from starlette.routing import Route
    except ImportError as exc:
        raise RuntimeError(
            "Starlette is not installed in this Python interpreter. "
            "Install admin dependencies (`pip install '.[admin]'`) or run via your project `.venv/bin/python`."
        ) from exc

    resolved_origin = resolve_origin(origin)
    expected_csrf = csrf_token if (csrf_token and str(csrf_token).strip()) else secrets.token_urlsafe(32)
    default_poll = max(0.05, min(10.0, float(sse_poll_interval)))
    body_limit = max(1024, int(max_request_body_bytes))
    broadcaster = _EventBroadcaster(max_connections=max_sse_connections)

    class LoopbackAndCsrfMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request: Request, call_next: Any) -> Response:
            host_hdr = request.headers.get("host")
            if not is_loopback_host(host_hdr):
                return JSONResponse(
                    {"error": "Forbidden: non-loopback Host header"},
                    status_code=403,
                )

            origin_hdr = request.headers.get("origin")
            if origin_hdr is not None and not is_loopback_origin(origin_hdr):
                return JSONResponse(
                    {"error": "Forbidden: non-loopback Origin header"},
                    status_code=403,
                )

            content_length_hdr = request.headers.get("content-length")
            if content_length_hdr is not None:
                try:
                    if int(content_length_hdr) > body_limit:
                        return JSONResponse(
                            {"error": f"Payload Too Large (max {body_limit} bytes)"},
                            status_code=413,
                        )
                except ValueError:
                    return JSONResponse({"error": "Invalid Content-Length header"}, status_code=400)

            if request.method.upper() in _WRITE_METHODS:
                provided_token = request.headers.get("x-csrf-token") or ""
                if not provided_token or not secrets.compare_digest(provided_token, expected_csrf):
                    return JSONResponse(
                        {"error": "Forbidden: invalid or missing X-CSRF-Token"},
                        status_code=403,
                    )
                raw_body = await request.body()
                if len(raw_body) > body_limit:
                    return JSONResponse(
                        {"error": f"Payload Too Large (max {body_limit} bytes)"},
                        status_code=413,
                    )

            response = await call_next(request)
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
            response.headers.setdefault("X-Frame-Options", "DENY")
            response.headers.setdefault("Referrer-Policy", "no-referrer")
            response.headers.setdefault("Content-Security-Policy", _ADMIN_CSP)
            if request.url.path.startswith("/api/"):
                response.headers.setdefault("Cache-Control", "no-store")
            return response

    def _resolve_request_origin(request: Request, *, body_origin: Any = None) -> str:
        raw_query = request.query_params.get("origin")
        if raw_query is not None and str(raw_query).strip():
            return normalize_origin(str(raw_query), strict=True)
        if body_origin is not None:
            if not isinstance(body_origin, str):
                raise ValueError(f"Invalid origin identifier: {body_origin!r}")
            if body_origin.strip():
                return normalize_origin(body_origin, strict=True)
        return resolved_origin

    def _aggregate_needs_input(
        runs: list[dict[str, Any]],
    ) -> tuple[int, list[dict[str, Any]]]:
        aggregated: list[dict[str, Any]] = []
        for r in runs:
            if not isinstance(r, dict):
                continue
            rid = str(r.get("run_id") or "")
            rname = str(r.get("run_name") or "")
            for item in r.get("needs_input_tasks") or []:
                if not isinstance(item, dict):
                    continue
                raw_opts = item.get("options")
                options = list(raw_opts) if isinstance(raw_opts, list) else []
                allow_free_text = (
                    bool(item.get("allow_free_text"))
                    if item.get("allow_free_text") is not None
                    else True
                )
                aggregated.append(
                    {
                        "run_id": rid,
                        "run_name": rname,
                        "task_id": str(item.get("task_id") or ""),
                        "question": str(item.get("question") or ""),
                        "asked_at": str(item.get("asked_at") or ""),
                        "context": str(item.get("context") or ""),
                        "options": options,
                        "allow_free_text": allow_free_text,
                        "role": item.get("role"),
                        "role_label": item.get("role_label"),
                        "worker": str(item.get("worker") or "-"),
                    }
                )
        return len(aggregated), aggregated

    def _collect_state_snapshot(
        *,
        req_origin: str,
        limit: int = 30,
        workspace_file: str | None = None,
        workspace_folders: list[str] | None = None,
        include_csrf: bool = False,
        focus_run_id: str | None = None,
    ) -> dict[str, Any]:
        runs = security.redact_deep(
            list_runs(limit=limit, home_override=home_override, origin=req_origin)
        )
        pause_state = security.redact_deep(security.get_writes_paused_state(home_override))
        active_locks = security.redact_deep(
            get_active_resource_locks(home_override=home_override, origin=req_origin)
        )
        needs_input_count, needs_input_tasks = _aggregate_needs_input(runs)
        snapshot: dict[str, Any] = {
            "origin": req_origin,
            "runtime_version": __version__,
            "runs": runs,
            "needs_input_count": needs_input_count,
            "needs_input_tasks": needs_input_tasks,
            "pause_writes": pause_state,
            "active_locks": active_locks,
            "resource_locks": active_locks,
        }
        if workspace_file is not None or workspace_folders is not None:
            ws_filter = resolve_workspace_filter(
                workspace_file=workspace_file,
                workspace_folders=workspace_folders,
                home_override=home_override,
                origin=req_origin,
            )
            snapshot["matched_project_keys"] = ws_filter["matched_project_keys"]
            snapshot["matched_paths"] = ws_filter["matched_paths"]
            snapshot["workspace_label"] = ws_filter["workspace_label"]
        if focus_run_id:
            try:
                snapshot["detail"] = security.redact_deep(
                    get_run_live_detail(
                        focus_run_id,
                        home_override=home_override,
                        origin=req_origin,
                    )
                )
            except FileNotFoundError:
                snapshot["detail"] = None
        if include_csrf:
            # Attach CSRF token AFTER redaction (csrf_token is a sensitive key name in security.py).
            snapshot["csrf_token"] = expected_csrf
        return snapshot

    def _collect_capsule_snapshot(
        *,
        req_origin: str,
        limit_param: str | None = None,
    ) -> dict[str, Any]:
        cfg = load_monitor_config(home_override=home_override)
        default_limit = int(cfg["capsule"]["hover"]["recent_runs_limit"])
        limit = _parse_int_param(limit_param, default_limit, minimum=1, maximum=5)
        scan_limit = max(50, int(cfg["view"]["history_limit"]), limit)

        all_runs = security.redact_deep(
            list_runs(limit=scan_limit, home_override=home_override, origin=req_origin)
        )
        pause_state = security.redact_deep(security.get_writes_paused_state(home_override))
        active_locks = security.redact_deep(
            get_active_resource_locks(home_override=home_override, origin=req_origin)
        )
        now = time.time()

        def _run_sort_rank(item: dict[str, Any]) -> int:
            st = str(item.get("status") or "")
            if st == "running":
                return 0
            if st == "needs_input":
                return 1
            if st in _ACTIVE_RUN_STATUSES:
                return 2
            return 3

        ordered_runs = sorted(all_runs, key=_run_sort_rank)
        active_runs = [r for r in ordered_runs if str(r.get("status") or "") in _ACTIVE_RUN_STATUSES]
        needs_input_count, needs_input_tasks = _aggregate_needs_input(ordered_runs)

        active_count = len(active_runs)
        running_tasks = 0
        queued_tasks = 0
        completed_tasks = 0
        failed_tasks = 0
        total_tasks = 0
        active_elapsed_values: list[float] = []

        for r in active_runs:
            tasks = r.get("active_tasks") or []
            for t in tasks:
                if not isinstance(t, dict):
                    continue
                t_status = str(t.get("status") or "")
                if t_status == "running":
                    running_tasks += 1
                elif t_status in ("pending", "queued"):
                    queued_tasks += 1
            completed_tasks += int(r.get("completed_count") or 0)
            failed_tasks += int(r.get("failed_count") or 0)
            total_tasks += int(r.get("task_count") or 0)
            active_elapsed_values.append(_compute_run_elapsed(r, now))

        elapsed_seconds = round(max(active_elapsed_values, default=0.0), 1)

        selected_runs = ordered_runs[:limit]
        capsule_runs: list[dict[str, Any]] = []
        for r in selected_runs:
            capsule_runs.append(
                {
                    "run_id": r["run_id"],
                    "run_name": r["run_name"],
                    "status": r["status"],
                    "completed_count": int(r.get("completed_count") or 0),
                    "task_count": int(r.get("task_count") or 0),
                    "failed_count": int(r.get("failed_count") or 0),
                    "elapsed_seconds": _compute_run_elapsed(r, now),
                    "active_tasks": list(r.get("active_tasks") or []),
                    "project_key": r.get("project_key"),
                    "project_label": r.get("project_label"),
                    "project_path": r.get("project_path"),
                    "created_at": r.get("created_at"),
                    "updated_at": r.get("updated_at"),
                }
            )

        has_unread_failure = failed_tasks > 0 or any(
            str(r.get("status") or "") in _FAILED_STATUSES or int(r.get("failed_count") or 0) > 0
            for r in selected_runs
        )

        ni_questions = {
            f"{item['run_id']}:{item['task_id']}": item["question"]
            for item in needs_input_tasks
            if item.get("run_id") and item.get("task_id")
        }

        agent_candidates: list[tuple[int, dict[str, Any]]] = []
        seen_agent_keys: set[str] = set()

        for r in active_runs:
            rid = str(r.get("run_id") or "")
            for t in r.get("active_tasks") or []:
                if not isinstance(t, dict):
                    continue
                st = str(t.get("status") or "")
                if st == "needs_input":
                    prio = 0
                elif st == "running":
                    prio = 1
                elif st in ("failed", "verify_failed"):
                    prio = 2
                elif st in ("pending", "queued"):
                    prio = 3
                elif st == "completed":
                    prio = 4
                else:
                    continue
                tid = str(t.get("task_id") or "")
                key = f"{rid}:{tid}"
                if not tid or key in seen_agent_keys:
                    continue
                seen_agent_keys.add(key)
                latest_title = t.get("latest_title")
                if st == "needs_input" and not (
                    isinstance(latest_title, str) and latest_title.strip()
                ):
                    q_snippet = security.redact_secrets(ni_questions.get(key, "").strip())[:120]
                    latest_title = q_snippet or None
                agent_candidates.append(
                    (
                        prio,
                        {
                            "key": key,
                            "run_id": rid,
                            "task_id": tid,
                            "role": t.get("role"),
                            "role_label": t.get("role_label"),
                            "worker": t.get("worker") or "-",
                            "status": st,
                            "latest_title": latest_title,
                        },
                    )
                )

        for item in needs_input_tasks:
            rid = str(item.get("run_id") or "")
            tid = str(item.get("task_id") or "")
            key = f"{rid}:{tid}"
            if not rid or not tid or key in seen_agent_keys:
                continue
            seen_agent_keys.add(key)
            q_snippet = security.redact_secrets(str(item.get("question") or "").strip())[:120]
            agent_candidates.append(
                (
                    0,
                    {
                        "key": key,
                        "run_id": rid,
                        "task_id": tid,
                        "role": item.get("role"),
                        "role_label": item.get("role_label"),
                        "worker": str(item.get("worker") or "-"),
                        "status": "needs_input",
                        "latest_title": q_snippet or None,
                    },
                )
            )

        if len(agent_candidates) < 12:
            store = RunStore(home_override=home_override, origin=req_origin)
            for r in selected_runs:
                if str(r.get("status") or "") in _ACTIVE_RUN_STATUSES:
                    continue
                if int(r.get("failed_count") or 0) <= 0 and str(r.get("status") or "") not in _FAILED_STATUSES:
                    continue
                rid = str(r.get("run_id") or "")
                try:
                    manifest = store.load_manifest(rid)
                except Exception:
                    continue
                route_map = {rt.task_id: rt for rt in manifest.routes}
                for task in manifest.plan.tasks:
                    res = manifest.results.get(task.id)
                    if res is None or res.status not in ("failed", "verify_failed"):
                        continue
                    key = f"{rid}:{task.id}"
                    if key in seen_agent_keys:
                        continue
                    seen_agent_keys.add(key)
                    rt = route_map.get(task.id)
                    role = (rt.role if rt else None) or task.role or None
                    role_label = (rt.role_label if rt else None) or None
                    raw_title = (res.error or res.response_summary or "").strip()
                    latest_title = security.redact_secrets(raw_title)[:120] if raw_title else None
                    agent_candidates.append(
                        (
                            2,
                            {
                                "key": key,
                                "run_id": rid,
                                "task_id": task.id,
                                "role": role,
                                "role_label": role_label,
                                "worker": res.worker or (rt.worker if rt else "-"),
                                "status": res.status,
                                "latest_title": latest_title,
                            },
                        )
                    )
                    if len(agent_candidates) >= 12:
                        break
                if len(agent_candidates) >= 12:
                    break

        agent_candidates.sort(key=lambda item: item[0])
        mini_office_agents = [item[1] for item in agent_candidates[:12]]

        return {
            "origin": req_origin,
            "active_count": active_count,
            "running_tasks": running_tasks,
            "queued_tasks": queued_tasks,
            "completed_tasks": completed_tasks,
            "failed_tasks": failed_tasks,
            "total_tasks": total_tasks,
            "needs_input_count": needs_input_count,
            "needs_input_tasks": needs_input_tasks,
            "elapsed_seconds": elapsed_seconds,
            "has_unread_failure": has_unread_failure,
            "pause_writes": pause_state,
            "active_locks": active_locks,
            "runs": capsule_runs,
            "mini_office_agents": mini_office_agents,
            "capsule_config": cfg["capsule"],
            "office_fps_mode": cfg["office"]["fps_mode"],
            "reduced_motion": cfg["appearance"]["reduced_motion"],
            "language": cfg["appearance"]["language"],
        }

    async def index(request: Request) -> Response:
        _ = request
        return HTMLResponse(load_monitor_html())

    async def api_state(request: Request) -> Response:
        try:
            req_origin = _resolve_request_origin(request)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        limit = _parse_int_param(request.query_params.get("limit"), 30, minimum=1, maximum=200)
        ws_file = request.query_params.get("workspace_file")
        raw_folders = request.query_params.getlist("workspace_folders")
        ws_folders: list[str] = []
        for item in raw_folders:
            for part in str(item).split(","):
                cleaned = part.strip()
                if cleaned:
                    ws_folders.append(cleaned)
        payload = _collect_state_snapshot(
            req_origin=req_origin,
            limit=limit,
            workspace_file=ws_file,
            workspace_folders=ws_folders,
            include_csrf=True,
        )
        return JSONResponse(payload)

    async def api_run_detail(request: Request) -> Response:
        try:
            req_origin = _resolve_request_origin(request)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        run_id = str(request.path_params["run_id"])
        try:
            security.validate_safe_id(run_id, label="run_id")
            detail = get_run_live_detail(
                run_id,
                home_override=home_override,
                origin=req_origin,
            )
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except FileNotFoundError:
            return JSONResponse({"error": f"Run not found: {run_id}"}, status_code=404)
        return JSONResponse(security.redact_deep(detail))

    async def api_task_diff(request: Request) -> Response:
        try:
            req_origin = _resolve_request_origin(request)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        run_id = str(request.path_params["run_id"])
        task_id = str(request.path_params["task_id"])
        try:
            security.validate_safe_id(run_id, label="run_id")
            security.validate_safe_id(task_id, label="task_id")
            store = RunStore(home_override=home_override, origin=req_origin)
            manifest_path = store.run_dir(run_id) / "manifest.json"
            tdir = store.task_dir(run_id, task_id)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        if not manifest_path.is_file() and not tdir.is_dir():
            return JSONResponse({"error": f"Run or task not found: {run_id}/{task_id}"}, status_code=404)
        artifacts = get_task_artifacts(
            run_id,
            task_id,
            home_override=home_override,
            origin=req_origin,
        )
        return JSONResponse(security.redact_deep(artifacts))

    async def api_run_handoff(request: Request) -> Response:
        try:
            req_origin = _resolve_request_origin(request)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        run_id = str(request.path_params["run_id"])
        try:
            security.validate_safe_id(run_id, label="run_id")
            prompt = build_handoff(
                run_id,
                home_override=home_override,
                origin=req_origin,
            )
            target = resolve_run_handoff_target(
                run_id,
                home_override=home_override,
                origin=req_origin,
            )
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except FileNotFoundError:
            return JSONResponse({"error": f"Run not found: {run_id}"}, status_code=404)
        payload = {
            "run_id": run_id,
            "handoff_prompt": security.redact_secrets(prompt),
            "target_workspace": target.get("target_workspace", ""),
            "target_project_label": target.get("target_project_label", ""),
            "target_project_id": target.get("target_project_id"),
        }
        return JSONResponse(security.redact_deep(payload))

    async def api_run_create_acceptance_session(request: Request) -> Response:
        raw_body = await request.body()
        body: dict[str, Any] = {}
        if raw_body and raw_body.strip():
            try:
                parsed = json.loads(raw_body)
            except Exception:
                return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
            if not isinstance(parsed, dict):
                return JSONResponse({"error": "JSON object body is required"}, status_code=400)
            body = parsed
        try:
            req_origin = _resolve_request_origin(request, body_origin=body.get("origin"))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        raw_prompt = body.get("prompt")
        if raw_prompt is not None and not isinstance(raw_prompt, str):
            return JSONResponse({"error": "Field 'prompt' must be a string"}, status_code=400)
        run_id = str(request.path_params["run_id"])
        try:
            security.validate_safe_id(run_id, label="run_id")
            result = create_manual_acceptance_conversation(
                run_id,
                home_override=home_override,
                origin=req_origin,
                handoff_prompt=raw_prompt,
            )
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except FileNotFoundError:
            return JSONResponse({"error": f"Run not found: {run_id}"}, status_code=404)
        return JSONResponse(security.redact_deep(result))

    async def api_external_sessions(request: Request) -> Response:
        try:
            req_origin = _resolve_request_origin(request)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        kwargs: dict[str, Any] = {
            "home_override": home_override,
            "origin": req_origin,
        }
        raw_age = request.query_params.get("max_age_seconds")
        if raw_age is not None and str(raw_age).strip():
            kwargs["max_age_seconds"] = _parse_int_param(raw_age, 1800, minimum=1, maximum=86400 * 7)
        payload = list_external_sessions(**kwargs)
        return JSONResponse(security.redact_deep(payload))

    async def api_pause(request: Request) -> Response:
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
        if not isinstance(body, dict) or not isinstance(body.get("paused"), bool):
            return JSONResponse({"error": "Field 'paused' (boolean) is required"}, status_code=400)
        reason = str(body.get("reason") or "")
        state = security.set_writes_paused(
            body["paused"],
            reason=reason,
            home_override=home_override,
        )
        broadcaster.notify()
        return JSONResponse({"ok": True, "pause_writes": state, **state})

    async def api_rollback(request: Request) -> Response:
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "JSON object body is required"}, status_code=400)
        try:
            req_origin = _resolve_request_origin(request, body_origin=body.get("origin"))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        raw_run_id = body.get("run_id")
        if not isinstance(raw_run_id, str) or not raw_run_id.strip():
            return JSONResponse({"error": "Field 'run_id' (non-empty string) is required"}, status_code=400)
        run_id = raw_run_id.strip()
        raw_task_id = body.get("task_id")
        raw_repo = body.get("repo")
        task_id = str(raw_task_id).strip() if raw_task_id not in (None, "") else None
        repo = str(raw_repo).strip() if raw_repo not in (None, "") else None
        try:
            security.validate_safe_id(run_id, label="run_id")
            if task_id is not None:
                security.validate_safe_id(task_id, label="task_id")
            report = DispatcherEngine(
                home_override=home_override,
                origin=req_origin,
            ).rollback_run(run_id, task_id=task_id, repo=repo)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except (FileNotFoundError, KeyError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)
        broadcaster.notify()
        return JSONResponse(security.redact_deep(report))

    async def api_kill_run(request: Request) -> Response:
        try:
            req_origin = _resolve_request_origin(request)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        run_id = str(request.path_params["run_id"])
        try:
            security.validate_safe_id(run_id, label="run_id")
            result = kill_run_process(
                run_id,
                home_override=home_override,
                origin=req_origin,
            )
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except FileNotFoundError:
            return JSONResponse({"error": f"Run not found: {run_id}"}, status_code=404)
        broadcaster.notify()
        return JSONResponse(security.redact_deep(result))

    async def api_reply_task(request: Request) -> Response:
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "JSON object body is required"}, status_code=400)
        try:
            req_origin = _resolve_request_origin(request, body_origin=body.get("origin"))
        except ValueError as exc:
            return JSONResponse({"error": security.redact_secrets(str(exc))}, status_code=400)

        run_id = str(request.path_params["run_id"])
        task_id = str(request.path_params["task_id"])
        try:
            security.validate_safe_id(run_id, label="run_id")
            security.validate_safe_id(task_id, label="task_id")
        except ValueError as exc:
            return JSONResponse({"error": security.redact_secrets(str(exc))}, status_code=400)

        raw_answer = body.get("answer")
        if raw_answer is not None and not isinstance(raw_answer, str):
            return JSONResponse({"error": "Field 'answer' must be a string"}, status_code=400)

        raw_option_id = body.get("option_id")
        if raw_option_id is not None:
            if isinstance(raw_option_id, bool) or not isinstance(raw_option_id, (str, int)):
                return JSONResponse({"error": "Field 'option_id' must be a string"}, status_code=400)
            option_id: str | None = str(raw_option_id)
        else:
            option_id = None

        try:
            result = DispatcherEngine(
                home_override=home_override,
                origin=req_origin,
            ).reply_task(
                run_id,
                task_id,
                answer=raw_answer,
                option_id=option_id,
                abort=bool(body.get("abort", False)),
                escalate=bool(body.get("escalate", False)),
                replied_by="web",
                detach=True,
            )
        except (FileNotFoundError, KeyError) as exc:
            return JSONResponse({"error": security.redact_secrets(str(exc))}, status_code=404)
        except PermissionError as exc:
            return JSONResponse({"error": security.redact_secrets(str(exc))}, status_code=409)
        except ValueError as exc:
            msg = str(exc)
            msg_lower = msg.lower()
            if (
                "not found in run" in msg_lower
                or "run not found" in msg_lower
                or "task not found" in msg_lower
            ):
                status_code = 404
            elif (
                "expected 'needs_input'" in msg_lower
                or "has no pending question" in msg_lower
                or "no tasks waiting in 'needs_input'" in msg_lower
                or "not in 'needs_input'" in msg_lower
                or "not in needs_input" in msg_lower
            ):
                status_code = 409
            else:
                status_code = 400
            return JSONResponse({"error": security.redact_secrets(msg)}, status_code=status_code)

        broadcaster.notify()
        return JSONResponse(security.redact_deep(result))

    async def api_monitor_config_get(request: Request) -> Response:
        _ = request
        return JSONResponse(load_monitor_config(home_override=home_override))

    async def api_monitor_config_patch(request: Request) -> Response:
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "JSON object body is required"}, status_code=400)
        updated = save_monitor_config(body, home_override=home_override)
        archive_summary_cache.invalidate()
        broadcaster.notify()
        return JSONResponse(updated)

    async def api_monitor_config_reset(request: Request) -> Response:
        _ = request
        defaults = reset_monitor_config(home_override=home_override)
        archive_summary_cache.invalidate()
        broadcaster.notify()
        return JSONResponse(defaults)

    async def api_monitor_capsule(request: Request) -> Response:
        try:
            req_origin = _resolve_request_origin(request)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        payload = _collect_capsule_snapshot(
            req_origin=req_origin,
            limit_param=request.query_params.get("limit"),
        )
        return JSONResponse(payload)

    async def api_monitor_overlay_diagnostics(request: Request) -> Response:
        _ = request
        diag = get_overlay_diagnostics(home_override=home_override)
        return JSONResponse(diag)

    async def api_monitor_overlay_authorize(request: Request) -> Response:
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "JSON object body is required"}, status_code=400)
        raw_host = body.get("host")
        if not isinstance(raw_host, str) or raw_host.strip() not in SUPPORTED_OVERLAY_HOSTS:
            return JSONResponse(
                {"error": f"Invalid or unsupported overlay host: {raw_host!r}"},
                status_code=400,
            )
        try:
            result = authorize_overlay_host(raw_host.strip(), home_override=home_override)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        broadcaster.notify()
        return JSONResponse(result)

    async def api_monitor_focus_get(request: Request) -> Response:
        try:
            req_origin = _resolve_request_origin(request)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        if str(request.query_params.get("consume") or "").strip().lower() in ("1", "true", "yes"):
            return JSONResponse(
                {"error": "Method Not Allowed: use POST /api/monitor/focus/consume to consume focus"},
                status_code=405,
            )
        focus = _read_monitor_focus(home_override, req_origin, consume=False)
        return JSONResponse({"origin": req_origin, "focus": focus})

    async def api_monitor_focus_consume(request: Request) -> Response:
        body: dict[str, Any] = {}
        try:
            raw = await request.body()
            if raw.strip():
                parsed = json.loads(raw.decode("utf-8"))
                if not isinstance(parsed, dict):
                    return JSONResponse({"error": "JSON object body is required"}, status_code=400)
                body = parsed
        except Exception:
            return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
        try:
            req_origin = _resolve_request_origin(request, body_origin=body.get("origin"))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        focus = _read_monitor_focus(home_override, req_origin, consume=True)
        return JSONResponse({"origin": req_origin, "focus": focus})

    async def api_monitor_focus_post(request: Request) -> Response:
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "JSON object body is required"}, status_code=400)
        try:
            req_origin = _resolve_request_origin(request, body_origin=body.get("origin"))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        raw_run_id = body.get("run_id")
        raw_task_id = body.get("task_id")
        raw_workspace = body.get("workspace")
        raw_conv_id = body.get("conversation_id")
        raw_proj_id = body.get("project_id")
        raw_proj_label = body.get("project_label")
        run_id = raw_run_id.strip() if isinstance(raw_run_id, str) and raw_run_id.strip() else None
        task_id = raw_task_id.strip() if isinstance(raw_task_id, str) and raw_task_id.strip() else None
        workspace = raw_workspace.strip() if isinstance(raw_workspace, str) and raw_workspace.strip() else None
        conversation_id = raw_conv_id.strip() if isinstance(raw_conv_id, str) and raw_conv_id.strip() else None
        project_id = raw_proj_id.strip() if isinstance(raw_proj_id, str) and raw_proj_id.strip() else None
        project_label = raw_proj_label.strip() if isinstance(raw_proj_label, str) and raw_proj_label.strip() else None
        raw_host_id = body.get("host_id")
        host_id = raw_host_id.strip() if isinstance(raw_host_id, str) and raw_host_id.strip() else None
        storage_key = "antigravity_desktop" if host_id == "antigravity_desktop" else None
        raw_tab = body.get("tab")
        tab_candidate = raw_tab.strip() if isinstance(raw_tab, str) else ""
        tab = tab_candidate if tab_candidate in _VALID_FOCUS_TABS else None
        open_settings = bool(body.get("open_settings", False))
        focus = _write_monitor_focus(
            home_override,
            req_origin,
            storage_key=storage_key,
            run_id=run_id,
            task_id=task_id,
            open_settings=open_settings,
            workspace=workspace,
            conversation_id=conversation_id,
            project_id=project_id,
            project_label=project_label,
            tab=tab,
        )
        broadcaster.notify()
        return JSONResponse({"ok": True, "focus": focus})

    async def api_events(request: Request) -> Response:
        try:
            req_origin = _resolve_request_origin(request)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        limit = _parse_int_param(request.query_params.get("limit"), 30, minimum=1, maximum=200)
        focus_run_id = (request.query_params.get("run_id") or "").strip() or None
        if focus_run_id is not None:
            try:
                security.validate_safe_id(focus_run_id, label="run_id")
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
        interval = _parse_float_param(
            request.query_params.get("interval"),
            default_poll,
            minimum=0.05,
            maximum=10.0,
        )
        once_flag = str(request.query_params.get("once") or "").strip().lower() in ("1", "true", "yes")
        max_events_raw = request.query_params.get("max_events")
        max_events: int | None = 1 if once_flag else None
        if max_events_raw is not None and str(max_events_raw).strip():
            max_events = _parse_int_param(max_events_raw, 1, minimum=1, maximum=1000)

        loop = asyncio.get_running_loop()
        wake_event = asyncio.Event()
        if not broadcaster.try_register(loop, wake_event):
            return JSONResponse(
                {"error": "Too many concurrent SSE connections"},
                status_code=429,
            )

        async def event_stream():
            emitted = 0
            last_digest: str | None = None
            last_config_digest = _config_digest(load_monitor_config(home_override=home_override))
            init_focus = _read_monitor_focus(home_override, req_origin, consume=False)
            last_focus_ts: float | None = init_focus["ts"] if init_focus is not None else None
            last_emit_ts = time.monotonic()
            try:
                while True:
                    sent_this_tick = False
                    snapshot = _collect_state_snapshot(
                        req_origin=req_origin,
                        limit=limit,
                        include_csrf=False,
                        focus_run_id=focus_run_id,
                    )
                    encoded = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)
                    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
                    now = time.monotonic()

                    if digest != last_digest:
                        last_digest = digest
                        last_emit_ts = now
                        sent_this_tick = True
                        emitted += 1
                        yield _format_sse_event("state", {**snapshot, "timestamp": time.time()})
                        if max_events is not None and emitted >= max_events:
                            break

                    cfg = load_monitor_config(home_override=home_override)
                    cfg_digest = _config_digest(cfg)
                    if cfg_digest != last_config_digest:
                        last_config_digest = cfg_digest
                        last_emit_ts = now
                        sent_this_tick = True
                        emitted += 1
                        yield _format_sse_event(
                            "config_updated",
                            {"config": cfg, "timestamp": time.time()},
                        )
                        if max_events is not None and emitted >= max_events:
                            break

                    cur_focus = _read_monitor_focus(home_override, req_origin, consume=False)
                    cur_focus_ts = cur_focus["ts"] if cur_focus is not None else None
                    if cur_focus is not None and cur_focus_ts != last_focus_ts:
                        last_focus_ts = cur_focus_ts
                        last_emit_ts = now
                        sent_this_tick = True
                        emitted += 1
                        yield _format_sse_event(
                            "focus",
                            {**cur_focus, "focus": cur_focus, "timestamp": time.time()},
                        )
                        if max_events is not None and emitted >= max_events:
                            break
                    elif cur_focus is None:
                        last_focus_ts = None

                    if not sent_this_tick and (now - last_emit_ts) >= 15.0:
                        last_emit_ts = now
                        yield ": keepalive\n\n"

                    if await request.is_disconnected():
                        break

                    wake_event.clear()
                    try:
                        await asyncio.wait_for(wake_event.wait(), timeout=interval)
                    except asyncio.TimeoutError:
                        pass
            except asyncio.CancelledError:
                return
            finally:
                broadcaster.unregister(loop, wake_event)

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-store",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    async def asset_mermaid_js(_request: Request) -> Response:
        js_code = load_mermaid_bundle()
        if not js_code:
            return Response("// mermaid bundle not built\n", media_type="application/javascript", status_code=404)
        return Response(
            js_code,
            media_type="application/javascript; charset=utf-8",
            headers={"Cache-Control": "public, max-age=3600"},
        )

    async def asset_katex_js(_request: Request) -> Response:
        js_code = load_katex_bundle()
        if not js_code:
            return Response("// katex bundle not built\n", media_type="application/javascript", status_code=404)
        return Response(
            js_code,
            media_type="application/javascript; charset=utf-8",
            headers={"Cache-Control": "public, max-age=3600"},
        )

    archive_summary_cache = _ArchiveSummaryCache()

    def _archive_changed() -> None:
        archive_summary_cache.invalidate()
        broadcaster.notify()

    def _archive_targets(request: Request, body: dict[str, Any] | None = None) -> list[str]:
        body = body or {}
        all_flag = _truthy(request.query_params.get("all_origins")) or _truthy(body.get("all_origins"))
        cur = _resolve_request_origin(request, body_origin=body.get("origin"))
        return _archive_origins(home_override, cur, all_flag)

    def _archive_error(exc: Exception) -> Response:
        if isinstance(exc, FileNotFoundError):
            return JSONResponse({"error": security.redact_secrets(str(exc))}, status_code=404)
        if isinstance(exc, FileExistsError):
            return JSONResponse({"error": security.redact_secrets(str(exc))}, status_code=409)
        return JSONResponse({"error": security.redact_secrets(str(exc))}, status_code=400)

    async def _archive_body(request: Request) -> dict[str, Any] | Response:
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "JSON object body is required"}, status_code=400)
        return body

    def _archive_params(request: Request) -> tuple[str | None, bool]:
        workspace = (request.query_params.get("workspace") or "").strip() or None
        include_repo = _truthy(request.query_params.get("include_repo"))
        return workspace, include_repo

    async def api_archive_summary(request: Request) -> Response:
        try:
            origins = _archive_targets(request)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        workspace, include_repo = _archive_params(request)
        key = (tuple(origins), workspace, include_repo)
        cached = archive_summary_cache.get(key)
        if cached is not None:
            return JSONResponse(cached)
        try:
            payload = _archive_scan_payload(home_override, origins, workspace, include_repo)["summary"]
        except ValueError as exc:
            return _archive_error(exc)
        payload = security.redact_deep(payload)
        archive_summary_cache.put(key, payload)
        return JSONResponse(payload)

    async def api_archive_scan(request: Request) -> Response:
        try:
            origins = _archive_targets(request)
            workspace, include_repo = _archive_params(request)
            payload = _archive_scan_payload(home_override, origins, workspace, include_repo)
        except ValueError as exc:
            return _archive_error(exc)
        return JSONResponse(security.redact_deep(payload))

    async def api_archive_list(request: Request) -> Response:
        from .archive import list_archived

        try:
            origins = _archive_targets(request)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        kind = (request.query_params.get("type") or "").strip() or None
        workspace = (request.query_params.get("workspace") or "").strip() or None
        q = (request.query_params.get("q") or "").strip().lower()
        pinned_raw = request.query_params.get("pinned")
        pinned_filter = _truthy(pinned_raw) if pinned_raw is not None and pinned_raw.strip() else None
        entries: list[dict[str, Any]] = []
        try:
            for org in origins:
                for e in list_archived(home_override=home_override, origin=org, kind=kind):
                    if not _archive_ws_match(e, workspace):
                        continue
                    if pinned_filter is not None and bool(e.get("pinned")) != pinned_filter:
                        continue
                    if q and q not in json.dumps(e, ensure_ascii=False, default=str).lower():
                        continue
                    entries.append({**e, "origin": org})
        except ValueError as exc:
            return _archive_error(exc)
        entries.sort(key=lambda e: str(e.get("archived_at") or ""), reverse=True)
        return JSONResponse(security.redact_deep({"entries": entries, "total": len(entries)}))

    def _archive_preview_dir(run_id: str, req_origin: str) -> tuple[Path, dict[str, Any]]:
        from .archive import extract_archive_preview, list_archived

        security.validate_safe_id(run_id, label="run_id")
        entry = next(
            (
                e
                for e in list_archived(home_override=home_override, origin=req_origin)
                if run_id in (str(e.get("item_id") or ""), str(e.get("id") or ""))
                and e.get("kind") in (None, "run")
            ),
            None,
        )
        if entry is None:
            raise FileNotFoundError(f"Archived run not found: {run_id}")
        prev = extract_archive_preview(
            str(entry.get("item_id") or run_id), home_override=home_override, origin=req_origin
        )
        base = Path(str(prev["preview_dir"]))
        arc_root = str(entry.get("arc_root_name") or "").strip()
        candidates = [base / arc_root] if arc_root else []
        candidates.append(base)
        candidates.extend(sorted(d for d in base.iterdir() if d.is_dir()))
        for cand in candidates:
            if (cand / "manifest.json").is_file():
                return cand, entry
        raise FileNotFoundError(f"Archived run manifest missing in preview: {run_id}")

    async def api_archive_preview(request: Request) -> Response:
        try:
            req_origin = _resolve_request_origin(request)
            run_dir, entry = _archive_preview_dir(str(request.path_params["run_id"]), req_origin)
            detail = get_run_detail_from_dir(
                run_dir,
                home_override=home_override,
                origin=req_origin,
                archived=True,
                archive_meta=entry,
            )
        except (ValueError, FileNotFoundError) as exc:
            return _archive_error(exc)
        return JSONResponse(security.redact_deep(detail))

    async def api_archive_task_diff(request: Request) -> Response:
        try:
            req_origin = _resolve_request_origin(request)
            task_id = str(request.path_params["task_id"])
            security.validate_safe_id(task_id, label="task_id")
            run_dir, _entry = _archive_preview_dir(str(request.path_params["run_id"]), req_origin)
            if not (run_dir / "tasks" / task_id).is_dir():
                raise FileNotFoundError(f"Task not found in archive: {task_id}")
            artifacts = get_task_artifacts_from_dir(run_dir, task_id)
        except (ValueError, FileNotFoundError) as exc:
            return _archive_error(exc)
        return JSONResponse(security.redact_deep(artifacts))

    async def api_archive_run(request: Request) -> Response:
        from .archive import archive_items, scan_archive

        body = await _archive_body(request)
        if isinstance(body, Response):
            return body
        kind = str(body.get("type") or "all").strip().lower()
        domains_map = {"run": ("runs",), "plan": ("plans",), "all": ("runs", "plans")}
        if kind not in domains_map:
            return JSONResponse({"error": f"Invalid type: {kind!r}"}, status_code=400)
        raw_ids = body.get("ids")
        if raw_ids is not None and not (
            isinstance(raw_ids, list) and all(isinstance(i, str) for i in raw_ids)
        ):
            return JSONResponse({"error": "ids must be a list of strings"}, status_code=400)
        workspace = body.get("workspace") if isinstance(body.get("workspace"), str) else None
        dry_run = bool(body.get("dry_run", False))
        results: dict[str, Any] = {}
        try:
            origins = _archive_targets(request, body)
            for org in origins:
                ids = list(raw_ids) if raw_ids else None
                if ids is None and workspace:
                    scan = scan_archive(home_override=home_override, origin=org, domains=domains_map[kind])
                    ids = [i["item_id"] for i in scan["eligible"] if _archive_ws_match(i, workspace)]
                results[org] = archive_items(
                    ids,
                    home_override=home_override,
                    origin=org,
                    domains=domains_map[kind],
                    apply=not dry_run,
                    operator_surface="monitor_ui",
                )
        except ValueError as exc:
            return _archive_error(exc)
        if not dry_run:
            _archive_changed()
        payload: dict[str, Any] = {"dry_run": dry_run, "origins": results}
        if len(results) == 1:
            payload = {**next(iter(results.values())), **payload}
        return JSONResponse(security.redact_deep(payload))

    async def api_archive_restore(request: Request) -> Response:
        from .archive import restore_item

        body = await _archive_body(request)
        if isinstance(body, Response):
            return body
        item_id = body.get("id")
        if not isinstance(item_id, str) or not item_id.strip():
            return JSONResponse({"error": "id is required"}, status_code=400)
        try:
            req_origin = _resolve_request_origin(request, body_origin=body.get("origin"))
            result = restore_item(
                item_id.strip(),
                home_override=home_override,
                origin=req_origin,
                operator_surface="monitor_ui",
            )
        except (ValueError, FileNotFoundError, FileExistsError, security.UnsafePathError) as exc:
            return _archive_error(exc)
        _archive_changed()
        return JSONResponse(security.redact_deep(result))

    async def api_archive_purge(request: Request) -> Response:
        from .archive import purge_items

        body = await _archive_body(request)
        if isinstance(body, Response):
            return body
        if body.get("confirm") is not True:
            return JSONResponse({"error": "confirm: true is required to purge"}, status_code=400)
        raw_ids = body.get("ids")
        if raw_ids is not None and not (
            isinstance(raw_ids, list) and all(isinstance(i, str) for i in raw_ids)
        ):
            return JSONResponse({"error": "ids must be a list of strings"}, status_code=400)
        results: dict[str, Any] = {}
        try:
            for org in _archive_targets(request, body):
                results[org] = purge_items(
                    list(raw_ids) if raw_ids is not None else None,
                    apply=True,
                    confirm=True,
                    home_override=home_override,
                    origin=org,
                    operator_surface="monitor_ui",
                )
        except ValueError as exc:
            return _archive_error(exc)
        _archive_changed()
        payload: dict[str, Any] = {"origins": results}
        if len(results) == 1:
            payload = {**next(iter(results.values())), **payload}
        return JSONResponse(security.redact_deep(payload))

    async def api_archive_pin(request: Request) -> Response:
        from .archive import set_pin

        body = await _archive_body(request)
        if isinstance(body, Response):
            return body
        item_id = body.get("id")
        if not isinstance(item_id, str) or not item_id.strip():
            return JSONResponse({"error": "id is required"}, status_code=400)
        pinned = body.get("pinned", True)
        if not isinstance(pinned, bool):
            return JSONResponse({"error": "pinned must be a boolean"}, status_code=400)
        try:
            req_origin = _resolve_request_origin(request, body_origin=body.get("origin"))
            result = set_pin(
                item_id.strip(),
                pinned,
                home_override=home_override,
                origin=req_origin,
                operator_surface="monitor_ui",
            )
        except (ValueError, FileNotFoundError, security.UnsafePathError) as exc:
            return _archive_error(exc)
        _archive_changed()
        return JSONResponse(security.redact_deep(result))

    routes = [
        Route("/", index, methods=["GET"]),
        Route("/assets/mermaid.js", asset_mermaid_js, methods=["GET"]),
        Route("/assets/katex.js", asset_katex_js, methods=["GET"]),
        Route("/api/state", api_state, methods=["GET"]),
        Route("/api/runs/{run_id}", api_run_detail, methods=["GET"]),
        Route("/api/runs/{run_id}/tasks/{task_id}/diff", api_task_diff, methods=["GET"]),
        Route("/api/runs/{run_id}/handoff", api_run_handoff, methods=["GET"]),
        Route("/api/runs/{run_id}/acceptance-session", api_run_create_acceptance_session, methods=["POST"]),
        Route("/api/external-sessions", api_external_sessions, methods=["GET"]),
        Route("/api/pause", api_pause, methods=["POST"]),
        Route("/api/rollback", api_rollback, methods=["POST"]),
        Route("/api/runs/{run_id}/kill", api_kill_run, methods=["POST"]),
        Route("/api/runs/{run_id}/tasks/{task_id}/reply", api_reply_task, methods=["POST"]),
        Route("/api/monitor/config", api_monitor_config_get, methods=["GET"]),
        Route("/api/monitor/config", api_monitor_config_patch, methods=["PATCH", "PUT"]),
        Route("/api/archive/summary", api_archive_summary, methods=["GET"]),
        Route("/api/archive/scan", api_archive_scan, methods=["GET"]),
        Route("/api/archive/list", api_archive_list, methods=["GET"]),
        Route("/api/archive/runs/{run_id}/preview", api_archive_preview, methods=["GET"]),
        Route("/api/archive/runs/{run_id}/tasks/{task_id}/diff", api_archive_task_diff, methods=["GET"]),
        Route("/api/archive/run", api_archive_run, methods=["POST"]),
        Route("/api/archive/restore", api_archive_restore, methods=["POST"]),
        Route("/api/archive/purge", api_archive_purge, methods=["POST"]),
        Route("/api/archive/pin", api_archive_pin, methods=["POST"]),
        Route("/api/monitor/config/reset", api_monitor_config_reset, methods=["POST"]),
        Route("/api/monitor/capsule", api_monitor_capsule, methods=["GET"]),
        Route("/api/monitor/overlay/diagnostics", api_monitor_overlay_diagnostics, methods=["GET"]),
        Route("/api/monitor/overlay/authorize", api_monitor_overlay_authorize, methods=["POST"]),
        Route("/api/monitor/focus", api_monitor_focus_get, methods=["GET"]),
        Route("/api/monitor/focus", api_monitor_focus_post, methods=["POST"]),
        Route("/api/monitor/focus/consume", api_monitor_focus_consume, methods=["POST"]),
        Route("/api/events", api_events, methods=["GET"]),
    ]

    app = Starlette(
        debug=False,
        routes=routes,
        middleware=[Middleware(LoopbackAndCsrfMiddleware)],
    )
    app.state.csrf_token = expected_csrf
    app.state.broadcaster = broadcaster
    return app


def _start_auto_archive_thread(
    *,
    home_override: Path | str | None = None,
    origin: str | None = None,
) -> threading.Thread:
    """Best-effort low-frequency auto-archive kick-off (cooldown enforced inside archive)."""

    def _worker() -> None:
        try:
            from .archive import maybe_run_auto_archive

            maybe_run_auto_archive(
                home_override=home_override,
                origin=origin,
                operator_surface="admin_startup",
            )
        except Exception:
            pass

    thread = threading.Thread(target=_worker, name="castrun-auto-archive", daemon=True)
    thread.start()
    return thread


def _open_browser_delayed(url: str, delay_seconds: float = 0.6) -> threading.Timer:
    timer = threading.Timer(delay_seconds, lambda: webbrowser.open(url))
    timer.daemon = True
    timer.start()
    return timer


def run_admin_server(
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    home_override: Path | str | None = None,
    origin: str | None = None,
    open_browser: bool = False,
    log_level: str = "warning",
) -> None:
    """Start the pure-local loopback Admin HTTP + SSE server via uvicorn."""
    if host != DEFAULT_HOST:
        raise ValueError(
            f"Admin server strictly requires loopback binding to {DEFAULT_HOST!r}; got {host!r}"
        )
    if not isinstance(port, int) or port < 1 or port > 65535:
        raise ValueError(f"Invalid port: {port!r}")

    try:
        import uvicorn
    except ImportError as exc:
        raise RuntimeError(
            "uvicorn is not installed in this Python interpreter. "
            "Install admin dependencies (`pip install '.[admin]'`) or run via your project `.venv/bin/python`."
        ) from exc

    app = create_admin_app(home_override=home_override, origin=origin)
    _start_auto_archive_thread(home_override=home_override, origin=origin)
    url = f"http://{DEFAULT_HOST}:{port}/"
    timer: threading.Timer | None = None
    if open_browser:
        timer = _open_browser_delayed(url)
    try:
        uvicorn.run(app, host=DEFAULT_HOST, port=port, log_level=log_level)
    finally:
        if timer is not None:
            timer.cancel()
