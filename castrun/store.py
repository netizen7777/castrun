"""Persistent run state, logs, diffs, and manifests under ~/.castrun/runs/."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import atomic_write_json, get_runs_dir
from .models import PlanSpec, RouteDecision, RunManifest, TaskResult
from .origin import normalize_origin, resolve_origin
from .security import ensure_within_dir, validate_safe_id


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_run_id(run_name: str) -> str:
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", run_name.strip()).strip("-").lower()[:24]
    return f"{ts}-{slug}" if slug else ts


def _summarize_event_line(raw_line: str) -> str | None:
    try:
        obj = json.loads(raw_line)
    except Exception:
        return raw_line[:100]
    if not isinstance(obj, dict):
        return None

    # Antigravity format
    ev = obj.get("event")
    if ev == "init":
        init_obj = obj.get("init") or {}
        return f"init model={init_obj.get('model', '-')}"
    if ev == "step_update":
        su = obj.get("step_update") or {}
        st = su.get("step_type", "")
        delta = su.get("text_delta")
        if delta and delta.strip():
            return f"{st}: {delta.strip()[:80]}"
        if st:
            return f"step: {st}"
    if ev == "result":
        res = obj.get("result") or {}
        return f"result: {res.get('status', '')}"

    # Cursor / CodeBuddy format
    typ = obj.get("type")
    if typ == "system":
        sub = obj.get("subtype", "")
        if sub == "init":
            return f"init model={obj.get('model', '-')}"
        return f"system/{sub}" if sub else None
    if typ == "assistant":
        msg = obj.get("message") or {}
        for block in msg.get("content") or []:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "tool_use":
                return f"tool: {block.get('name', '?')}"
            if btype == "text" and str(block.get("text", "")).strip():
                return f"reply: {str(block.get('text', '')).strip().replace(chr(10), ' ')[:80]}"
            if btype == "thinking":
                return "thinking..."
    if typ == "tool_call":
        sub = obj.get("subtype", "")
        tc = obj.get("tool_call") or {}
        name = next(iter(tc.keys()), "tool") if isinstance(tc, dict) else "tool"
        return f"tool({sub}): {name}" if sub else f"tool: {name}"
    if typ == "acp_init":
        return f"init model={obj.get('model', '-')}"
    if typ == "acp_update":
        upd = obj.get("update") if isinstance(obj.get("update"), dict) else {}
        utype = str(obj.get("update_type") or upd.get("sessionUpdate") or upd.get("type") or "")
        text = obj.get("text")
        if not isinstance(text, str):
            content = upd.get("content")
            if isinstance(content, dict):
                text = str(content.get("text") or "")
            elif isinstance(content, str):
                text = content
            else:
                text = str(upd.get("text") or "")
        if utype == "agent_message_chunk" and text.strip():
            return f"reply: {text.strip().replace(chr(10), ' ')[:80]}"
        if utype == "agent_thought_chunk":
            return "thinking..."
        if utype in ("tool_call", "tool_call_update"):
            label = str(obj.get("title") or upd.get("title") or obj.get("kind") or upd.get("kind") or "tool")
            status = str(obj.get("status") or upd.get("status") or "")
            return f"tool({status}): {label}" if status else f"tool: {label}"
        if utype == "plan":
            return "plan updated"
        return None
    if typ == "permission_denied":
        label = str(obj.get("title") or obj.get("kind") or "tool")
        return f"permission_denied: {label}"
    if typ == "needs_input":
        raw_q = obj.get("question")
        if isinstance(raw_q, dict):
            q_text = str(raw_q.get("question") or "")
        else:
            q_text = str(raw_q or obj.get("text") or obj.get("message") or "")
        q_clean = q_text.strip().replace(chr(10), " ")[:80]
        return f"needs_input: {q_clean}" if q_clean else "needs_input"
    if typ == "user_reply":
        if obj.get("abort"):
            return "user_reply: [aborted]"
        ans_text = str(
            obj.get("answer")
            or obj.get("reply")
            or obj.get("selected_option")
            or obj.get("text")
            or ""
        )
        ans_clean = ans_text.strip().replace(chr(10), " ")[:80]
        return f"user_reply: {ans_clean}" if ans_clean else "user_reply"
    if typ == "result":
        return f"result: {obj.get('subtype', 'done')}"
    if typ == "error":
        return f"error: {str(obj.get('error') or obj.get('message') or '')[:80]}"
    return None


class RunStore:
    """File-backed store for dispatch runs and per-task artifacts."""

    def __init__(
        self,
        home_override: Path | str | None = None,
        origin: str | None = None,
    ) -> None:
        self.home_override = home_override
        self.origin = resolve_origin(origin)
        self.runs_root = get_runs_dir(home_override, origin=self.origin)

    def run_dir(self, run_id: str) -> Path:
        safe_run_id = validate_safe_id(run_id, label="run_id")
        return ensure_within_dir(self.runs_root, self.runs_root / safe_run_id, label="run_dir")

    def iter_run_dirs(self) -> list[Path]:
        """Return run directories containing manifest.json strictly within this origin bucket."""
        if not self.runs_root.is_dir():
            return []
        return sorted(
            d for d in self.runs_root.iterdir() if d.is_dir() and (d / "manifest.json").is_file()
        )

    def task_dir(self, run_id: str, task_id: str) -> Path:
        safe_task_id = validate_safe_id(task_id, label="task_id")
        tasks_root = self.run_dir(run_id) / "tasks"
        return ensure_within_dir(tasks_root, tasks_root / safe_task_id, label="task_dir")

    def init_run(
        self,
        run_id: str,
        plan: PlanSpec,
        routes: list[RouteDecision],
        status: str = "queued",
        origin: str = "",
        antigravity_project_id: str | None = None,
    ) -> RunManifest:
        from .ide_bridge import (
            _normalize_antigravity_path,
            _path_containment_prefix_len,
            is_valid_antigravity_project_id,
            resolve_antigravity_workspace_folders,
        )

        rdir = self.run_dir(run_id)
        rdir.mkdir(parents=True, exist_ok=True)
        now = utc_now_iso()
        effective_origin = normalize_origin(origin, strict=True) if (origin or "").strip() else self.origin

        effective_project_id: str | None = None
        if is_valid_antigravity_project_id(antigravity_project_id):
            effective_project_id = str(antigravity_project_id).strip()
        else:
            existing_manifest_path = rdir / "manifest.json"
            if existing_manifest_path.is_file():
                try:
                    existing_data = json.loads(existing_manifest_path.read_text(encoding="utf-8"))
                    existing_pid = existing_data.get("antigravity_project_id") if isinstance(existing_data, dict) else None
                    if is_valid_antigravity_project_id(existing_pid):
                        effective_project_id = str(existing_pid).strip()
                except Exception:
                    pass
            if effective_project_id is None and effective_origin == "antigravity":
                env_pid = os.environ.get("ANTIGRAVITY_PROJECT_ID")
                if is_valid_antigravity_project_id(env_pid):
                    candidate_pid = str(env_pid).strip()
                    run_workspace_paths: list[str] = []
                    for route in routes:
                        p = (route.workspace_path or "").strip()
                        if p and p not in run_workspace_paths:
                            run_workspace_paths.append(p)
                    for task in plan.tasks:
                        p = (task.workspace or "").strip()
                        if p and p not in run_workspace_paths:
                            run_workspace_paths.append(p)
                    allow_capture = True
                    if run_workspace_paths:
                        env_folders = resolve_antigravity_workspace_folders(project_id=candidate_pid)
                        if env_folders:
                            norm_run = [
                                p for p in (_normalize_antigravity_path(x) for x in run_workspace_paths) if p
                            ]
                            norm_env = [
                                p for p in (_normalize_antigravity_path(x) for x in env_folders) if p
                            ]
                            allow_capture = any(
                                _path_containment_prefix_len(rp, ep) > 0
                                for rp in norm_run
                                for ep in norm_env
                            )
                    if allow_capture:
                        effective_project_id = candidate_pid

        manifest = RunManifest(
            run_id=run_id,
            run_name=plan.run_name,
            status=status,
            created_at=now,
            updated_at=now,
            plan=plan,
            routes=routes,
            results={},
            origin=effective_origin,
            antigravity_project_id=effective_project_id,
        )
        atomic_write_json(rdir / "plan.json", plan.to_dict())
        atomic_write_json(rdir / "routes.json", [r.to_dict() for r in routes])
        self.save_manifest(manifest)
        return manifest

    def save_manifest(self, manifest: RunManifest) -> Path:
        manifest.updated_at = utc_now_iso()
        path = self.run_dir(manifest.run_id) / "manifest.json"
        atomic_write_json(path, manifest.to_dict())
        return path

    def load_manifest(self, run_id: str) -> RunManifest:
        path = self.run_dir(run_id) / "manifest.json"
        if not path.is_file():
            raise FileNotFoundError(f"Run '{run_id}' not found at {path}")
        data = json.loads(path.read_text(encoding="utf-8"))
        return RunManifest.from_dict(data)

    def save_task_status(self, run_id: str, task_id: str, payload: dict[str, Any]) -> Path:
        tdir = self.task_dir(run_id, task_id)
        tdir.mkdir(parents=True, exist_ok=True)
        path = tdir / "status.json"
        atomic_write_json(path, payload)
        return path

    def load_task_status(self, run_id: str, task_id: str) -> dict[str, Any] | None:
        path = self.task_dir(run_id, task_id) / "status.json"
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def clear_task_runtime_state(self, run_id: str, task_id: str) -> None:
        """Remove stale status.json and summary.json before a task is re-run."""
        tdir = self.task_dir(run_id, task_id)
        for name in ("status.json", "summary.json"):
            (tdir / name).unlink(missing_ok=True)

    def save_runner_pid(self, run_id: str, pid: int) -> Path:
        rdir = self.run_dir(run_id)
        rdir.mkdir(parents=True, exist_ok=True)
        path = rdir / "runner.pid"
        path.write_text(f"{pid}\n", encoding="utf-8")
        return path

    def load_runner_pid(self, run_id: str) -> int | None:
        path = self.run_dir(run_id) / "runner.pid"
        if not path.is_file():
            return None
        try:
            return int(path.read_text(encoding="utf-8").strip())
        except Exception:
            return None

    def save_notifications(self, run_id: str, payload: dict[str, Any]) -> Path:
        rdir = self.run_dir(run_id)
        rdir.mkdir(parents=True, exist_ok=True)
        path = rdir / "notifications.json"
        atomic_write_json(path, payload)
        return path

    def load_notifications(self, run_id: str) -> dict[str, Any] | None:
        path = self.run_dir(run_id) / "notifications.json"
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def read_runner_log_tail(self, run_id: str, max_lines: int = 20) -> str:
        path = self.run_dir(run_id) / "runner.log"
        if not path.is_file():
            return ""
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-max_lines:]).strip()

    def read_latest_event_snippet(self, run_id: str, task_id: str) -> str | None:
        """Read the latest human-readable event snippet from a running/finished task."""
        tdir = self.task_dir(run_id, task_id)
        if not tdir.is_dir():
            return None
        files = sorted(
            tdir.glob("events*.jsonl"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for ev_file in files:
            lines = ev_file.read_text(encoding="utf-8", errors="replace").splitlines()
            for raw in reversed(lines[-50:]):
                s = raw.strip()
                if not s:
                    continue
                snippet = _summarize_event_line(s)
                if snippet:
                    return snippet
        return None

    def save_task_summary(self, run_id: str, result: TaskResult) -> Path:
        tdir = self.task_dir(run_id, result.task_id)
        tdir.mkdir(parents=True, exist_ok=True)
        path = tdir / "summary.json"
        atomic_write_json(path, result.to_dict())
        return path

    def save_task_diff(self, run_id: str, task_id: str, diff_text: str) -> Path:
        tdir = self.task_dir(run_id, task_id)
        tdir.mkdir(parents=True, exist_ok=True)
        path = tdir / "diff.patch"
        path.write_text(diff_text, encoding="utf-8")
        return path

    def save_task_prompt(self, run_id: str, task_id: str, prompt_text: str) -> Path:
        tdir = self.task_dir(run_id, task_id)
        tdir.mkdir(parents=True, exist_ok=True)
        path = tdir / "prompt.md"
        path.write_text(prompt_text, encoding="utf-8")
        return path

    def save_pending_reply(self, run_id: str, task_id: str, payload: dict[str, Any]) -> Path:
        tdir = self.task_dir(run_id, task_id)
        tdir.mkdir(parents=True, exist_ok=True)
        path = tdir / "reply.json"
        atomic_write_json(path, payload)
        return path

    def load_pending_reply(self, run_id: str, task_id: str) -> dict[str, Any] | None:
        path = self.task_dir(run_id, task_id) / "reply.json"
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def clear_pending_reply(self, run_id: str, task_id: str) -> None:
        path = self.task_dir(run_id, task_id) / "reply.json"
        path.unlink(missing_ok=True)

    def append_task_event(
        self,
        run_id: str,
        task_id: str,
        event: dict[str, Any],
        filename: str = "events-ask.jsonl",
    ) -> Path:
        tdir = self.task_dir(run_id, task_id)
        tdir.mkdir(parents=True, exist_ok=True)
        clean_name = str(filename or "events-ask.jsonl").strip() or "events-ask.jsonl"
        path = ensure_within_dir(tdir, tdir / clean_name, label="event_file")
        line = json.dumps(event, ensure_ascii=False) + "\n"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line)
        return path
