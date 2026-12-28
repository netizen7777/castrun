"""Data models and serialization helpers for castrun."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from .security import validate_safe_id


@dataclass
class RepoInfo:
    """Metadata for a resolved folder or Git repository inside a workspace."""

    name: str
    path: str
    is_git: bool = False
    branch: str | None = None
    head: str | None = None
    dirty: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RepoInfo:
        return cls(
            name=str(data["name"]),
            path=str(data["path"]),
            is_git=bool(data.get("is_git", False)),
            branch=data.get("branch"),
            head=data.get("head"),
            dirty=bool(data.get("dirty", False)),
        )


@dataclass
class WorkspaceInfo:
    """Resolved workspace definition (from .code-workspace, alias, or directory)."""

    alias: str
    workspace_file: str | None
    track: str | None
    repos: list[RepoInfo] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "alias": self.alias,
            "workspace_file": self.workspace_file,
            "track": self.track,
            "repos": [r.to_dict() for r in self.repos],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WorkspaceInfo:
        return cls(
            alias=str(data["alias"]),
            workspace_file=data.get("workspace_file"),
            track=data.get("track"),
            repos=[RepoInfo.from_dict(r) for r in data.get("repos", [])],
        )


@dataclass
class DevServerSpec:
    """Managed dev server specification attached to a task."""

    start_cmd: str
    ready_url: str
    ready_timeout_seconds: int = 45
    cwd: str | None = None
    env: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DevServerSpec:
        if not isinstance(data, dict):
            raise ValueError("dev_server must be a dict")
        start_cmd = str(data.get("start_cmd") or "").strip()
        ready_url = str(data.get("ready_url") or "").strip()
        if not start_cmd:
            raise ValueError("dev_server.start_cmd must be non-empty")
        if not ready_url:
            raise ValueError("dev_server.ready_url must be non-empty")
        raw_timeout = data.get("ready_timeout_seconds", 45)
        timeout = int(raw_timeout) if raw_timeout is not None else 45
        if timeout <= 0:
            raise ValueError("dev_server.ready_timeout_seconds must be positive")
        raw_cwd = data.get("cwd")
        cwd = str(raw_cwd).strip() if raw_cwd is not None else ""
        raw_env = data.get("env") or {}
        if not isinstance(raw_env, dict):
            raise ValueError("dev_server.env must be a dict")
        return cls(
            start_cmd=start_cmd,
            ready_url=ready_url,
            ready_timeout_seconds=timeout,
            cwd=cwd or None,
            env={str(k): str(v) for k, v in raw_env.items()},
        )


@dataclass
class QuestionOption:
    """Selectable option attached to a Worker ask prompt."""

    id: str
    label: str
    recommended: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> QuestionOption:
        return cls(
            id=str(data["id"]),
            label=str(data["label"]),
            recommended=bool(data.get("recommended", False)),
        )


@dataclass
class TaskQuestion:
    """Structured blocking question emitted by a Worker via castrun-ask."""

    ask_id: str
    round: int
    question: str
    context: str = ""
    options: list[QuestionOption] = field(default_factory=list)
    allow_free_text: bool = True
    asked_at: str = ""
    answer: str | None = None
    selected_option: str | None = None
    replied_at: str | None = None
    replied_by: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ask_id": self.ask_id,
            "round": self.round,
            "question": self.question,
            "context": self.context,
            "options": [o.to_dict() for o in self.options],
            "allow_free_text": self.allow_free_text,
            "asked_at": self.asked_at,
            "answer": self.answer,
            "selected_option": self.selected_option,
            "replied_at": self.replied_at,
            "replied_by": self.replied_by,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TaskQuestion:
        raw_round = data.get("round")
        round_num = int(raw_round) if raw_round is not None else 1
        raw_options = data.get("options") or []
        options = [
            o if isinstance(o, QuestionOption) else QuestionOption.from_dict(o)
            for o in raw_options
        ]
        raw_aft = data.get("allow_free_text")
        allow_free_text = True if raw_aft is None else bool(raw_aft)
        raw_answer = data.get("answer")
        raw_selected = data.get("selected_option")
        raw_replied_at = data.get("replied_at")
        raw_replied_by = data.get("replied_by")
        return cls(
            ask_id=str(data["ask_id"]),
            round=round_num,
            question=str(data["question"]),
            context=str(data.get("context") or ""),
            options=options,
            allow_free_text=allow_free_text,
            asked_at=str(data.get("asked_at") or ""),
            answer=str(raw_answer) if raw_answer is not None else None,
            selected_option=str(raw_selected) if raw_selected is not None else None,
            replied_at=str(raw_replied_at) if raw_replied_at is not None else None,
            replied_by=str(raw_replied_by) if raw_replied_by is not None else None,
        )


@dataclass
class TaskSpec:
    """Single executable task inside a dispatch plan."""

    id: str
    prompt: str
    workspace: str
    write_repos: list[str] = field(default_factory=list)
    read_repos: list[str] = field(default_factory=list)
    worker: str | None = None
    model: str | None = None
    profile: str | None = None
    track: str | None = None
    role: str | None = None
    isolation: str | None = None
    owned_paths: list[str] = field(default_factory=list)
    context_files: list[str] = field(default_factory=list)
    depends_on: list[str] = field(default_factory=list)
    verify_cmd: str | None = None
    verify_strict: bool = False
    rollback_on_verify_fail: bool = False
    timeout_seconds: int | None = None  # None -> config default_timeout_seconds
    max_turns: int | None = None
    read_only: bool = False
    resource_locks: list[str] = field(default_factory=list)
    allow_fallback: bool = True
    enable_mcp: bool = False
    bootstrap_strategy: str = "auto"
    context_window: str | None = None
    effort: str | None = None
    dev_server: DevServerSpec | None = None
    allow_ask: bool | None = None
    max_asks: int = 3

    def __post_init__(self) -> None:
        self.id = validate_safe_id(self.id, label="task_id")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TaskSpec:
        raw_ctx = data.get("context_window")
        ctx_window = str(raw_ctx).strip() if raw_ctx is not None else ""
        raw_effort = data.get("effort")
        effort = str(raw_effort).strip().lower() if raw_effort is not None else ""
        raw_role = data.get("role")
        role = str(raw_role).strip() if raw_role is not None else ""
        raw_dev_server = data.get("dev_server")
        if raw_dev_server is None:
            dev_server = None
        elif isinstance(raw_dev_server, DevServerSpec):
            dev_server = raw_dev_server
        elif isinstance(raw_dev_server, dict):
            dev_server = DevServerSpec.from_dict(raw_dev_server)
        else:
            raise ValueError("task.dev_server must be a dict, DevServerSpec, or None")
        raw_allow_ask = data.get("allow_ask")
        allow_ask = None if raw_allow_ask is None else bool(raw_allow_ask)
        raw_max_asks = data.get("max_asks")
        max_asks = 3 if raw_max_asks is None else max(0, int(raw_max_asks))
        return cls(
            id=str(data["id"]),
            prompt=str(data["prompt"]),
            workspace=str(data["workspace"]),
            write_repos=[str(x) for x in data.get("write_repos", [])],
            read_repos=[str(x) for x in data.get("read_repos", [])],
            worker=data.get("worker"),
            model=data.get("model"),
            profile=data.get("profile"),
            track=data.get("track"),
            role=role or None,
            isolation=data.get("isolation"),
            owned_paths=[str(x) for x in data.get("owned_paths", [])],
            context_files=[str(x) for x in data.get("context_files", [])],
            depends_on=[str(x) for x in data.get("depends_on", [])],
            verify_cmd=data.get("verify_cmd"),
            verify_strict=bool(data.get("verify_strict", False)),
            rollback_on_verify_fail=bool(data.get("rollback_on_verify_fail", False)),
            timeout_seconds=int(data["timeout_seconds"]) if data.get("timeout_seconds") else None,
            max_turns=int(data["max_turns"]) if data.get("max_turns") is not None else None,
            read_only=bool(data.get("read_only", False)),
            resource_locks=[str(x) for x in data.get("resource_locks", [])],
            allow_fallback=bool(data.get("allow_fallback", True)),
            enable_mcp=bool(data.get("enable_mcp", False)),
            bootstrap_strategy=str(data.get("bootstrap_strategy", "auto")),
            context_window=ctx_window or None,
            effort=effort or None,
            dev_server=dev_server,
            allow_ask=allow_ask,
            max_asks=max_asks,
        )


@dataclass
class PlanSpec:
    """Top-level dispatch plan describing tasks and dependencies."""

    run_name: str
    tasks: list[TaskSpec] = field(default_factory=list)
    notes: str | None = None
    shared_context: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_name": self.run_name,
            "tasks": [t.to_dict() for t in self.tasks],
            "notes": self.notes,
            "shared_context": self.shared_context,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PlanSpec:
        raw_shared = data.get("shared_context")
        shared_context = str(raw_shared).strip() if raw_shared is not None else ""
        return cls(
            run_name=str(data.get("run_name") or "dispatch-run"),
            tasks=[TaskSpec.from_dict(t) for t in data.get("tasks", [])],
            notes=data.get("notes"),
            shared_context=shared_context or None,
        )


@dataclass
class RouteDecision:
    """Resolved routing, workspace binding, and isolation strategy for a task."""

    task_id: str
    track: str
    worker: str
    model: str
    agy_pool: str | None
    isolation: str
    reason: str
    workspace_path: str
    primary_repo: str
    write_repos: list[str] = field(default_factory=list)
    read_repos: list[str] = field(default_factory=list)
    auto_upgraded_worktree: bool = False
    role: str | None = None
    role_label: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RouteDecision:
        return cls(
            task_id=str(data["task_id"]),
            track=str(data["track"]),
            worker=str(data["worker"]),
            model=str(data["model"]),
            agy_pool=data.get("agy_pool"),
            isolation=str(data["isolation"]),
            reason=str(data["reason"]),
            workspace_path=str(data["workspace_path"]),
            primary_repo=str(data["primary_repo"]),
            write_repos=[str(x) for x in data.get("write_repos", [])],
            read_repos=[str(x) for x in data.get("read_repos", [])],
            auto_upgraded_worktree=bool(data.get("auto_upgraded_worktree", False)),
            role=data.get("role"),
            role_label=data.get("role_label"),
        )


@dataclass
class QuotaBucket:
    """Single quota bucket (5h or weekly window)."""

    id: str
    window: str
    remaining_fraction: float
    reset_time: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> QuotaBucket:
        return cls(
            id=str(data["id"]),
            window=str(data["window"]),
            remaining_fraction=float(data.get("remaining_fraction", 0.0)),
            reset_time=data.get("reset_time"),
        )


@dataclass
class QuotaGroup:
    """Model pool group returned by Antigravity /usage."""

    name: str
    buckets: list[QuotaBucket] = field(default_factory=list)

    @property
    def min_remaining(self) -> float:
        if not self.buckets:
            return 0.0
        return min(b.remaining_fraction for b in self.buckets)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "buckets": [b.to_dict() for b in self.buckets],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> QuotaGroup:
        return cls(
            name=str(data["name"]),
            buckets=[QuotaBucket.from_dict(b) for b in data.get("buckets", [])],
        )


@dataclass
class QuotaSnapshot:
    """Combined quota snapshot across AGY pools, manual Cursor level, and cooldowns."""

    fetched_at: float | None = None
    agy_groups: list[QuotaGroup] = field(default_factory=list)
    agy_error: str | None = None
    cursor_level: str = "normal"
    cooldowns: dict[str, dict[str, Any]] = field(default_factory=dict)

    def get_agy_group(self, pool_name: str) -> QuotaGroup | None:
        target = pool_name.lower()
        for group in self.agy_groups:
            if group.name.lower() == target:
                return group
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "fetched_at": self.fetched_at,
            "agy_groups": [g.to_dict() for g in self.agy_groups],
            "agy_error": self.agy_error,
            "cursor_level": self.cursor_level,
            "cooldowns": self.cooldowns,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> QuotaSnapshot:
        return cls(
            fetched_at=data.get("fetched_at"),
            agy_groups=[QuotaGroup.from_dict(g) for g in data.get("agy_groups", [])],
            agy_error=data.get("agy_error"),
            cursor_level=str(data.get("cursor_level", "normal")),
            cooldowns=dict(data.get("cooldowns", {})),
        )


@dataclass
class TaskResult:
    """Execution outcome, audit report, and verification status for a task."""

    task_id: str
    status: str
    worker: str
    model: str
    session_id: str | None = None
    exit_code: int | None = None
    duration_seconds: float = 0.0
    response_summary: str = ""
    worktrees: dict[str, str] = field(default_factory=dict)
    base_heads: dict[str, str] = field(default_factory=dict)
    changed_files: dict[str, list[str]] = field(default_factory=dict)
    out_of_bounds_files: dict[str, list[str]] = field(default_factory=dict)
    read_repo_violations: dict[str, list[str]] = field(default_factory=dict)
    verify_exit_code: int | None = None
    verify_output: str = ""
    verify_error_kind: str | None = None
    rate_limited: bool = False
    fallback_from: str | None = None
    error: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    attempts: list[dict[str, Any]] = field(default_factory=list)
    touched_files: list[str] = field(default_factory=list)
    read_only_violation: bool = False
    checkpoints: dict[str, str] = field(default_factory=dict)
    rolled_back: bool = False
    pending_question: TaskQuestion | None = None
    ask_history: list[TaskQuestion] = field(default_factory=list)
    ask_count: int = 0
    effort: str | None = None
    step_report: dict[str, Any] | None = None
    report_diff_check: dict[str, list[str]] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TaskResult:
        raw_verify_error_kind = data.get("verify_error_kind")
        verify_error_kind = (
            str(raw_verify_error_kind).strip() if raw_verify_error_kind is not None else ""
        ) or None
        raw_pending = data.get("pending_question")
        if raw_pending is None:
            pending_question = None
        elif isinstance(raw_pending, TaskQuestion):
            pending_question = raw_pending
        elif isinstance(raw_pending, dict):
            pending_question = TaskQuestion.from_dict(raw_pending)
        else:
            pending_question = None
        raw_history = data.get("ask_history") or []
        ask_history = [
            item if isinstance(item, TaskQuestion) else TaskQuestion.from_dict(item)
            for item in raw_history
            if isinstance(item, (TaskQuestion, dict))
        ]
        raw_ask_count = data.get("ask_count")
        ask_count = max(0, int(raw_ask_count)) if raw_ask_count is not None else 0
        raw_effort = data.get("effort")
        effort = (str(raw_effort).strip().lower() if raw_effort is not None else "") or None
        raw_step_report = data.get("step_report")
        step_report = dict(raw_step_report) if isinstance(raw_step_report, dict) else None
        raw_diff_check = data.get("report_diff_check")
        report_diff_check = (
            {
                str(k): [str(x) for x in v]
                for k, v in raw_diff_check.items()
                if isinstance(v, list)
            }
            if isinstance(raw_diff_check, dict)
            else None
        )
        return cls(
            task_id=str(data["task_id"]),
            status=str(data["status"]),
            worker=str(data["worker"]),
            model=str(data["model"]),
            session_id=data.get("session_id"),
            exit_code=data.get("exit_code"),
            duration_seconds=float(data.get("duration_seconds", 0.0)),
            response_summary=str(data.get("response_summary", "")),
            worktrees=dict(data.get("worktrees", {})),
            base_heads=dict(data.get("base_heads", {})),
            changed_files=dict(data.get("changed_files", {})),
            out_of_bounds_files=dict(data.get("out_of_bounds_files", {})),
            read_repo_violations=dict(data.get("read_repo_violations", {})),
            verify_exit_code=data.get("verify_exit_code"),
            verify_output=str(data.get("verify_output", "")),
            verify_error_kind=verify_error_kind,
            rate_limited=bool(data.get("rate_limited", False)),
            fallback_from=data.get("fallback_from"),
            error=data.get("error"),
            usage=dict(data.get("usage", {})),
            attempts=list(data.get("attempts", [])),
            touched_files=[str(x) for x in (data.get("touched_files") or [])],
            read_only_violation=bool(data.get("read_only_violation", False)),
            checkpoints=dict(data.get("checkpoints") or {}),
            rolled_back=bool(data.get("rolled_back", False)),
            pending_question=pending_question,
            ask_history=ask_history,
            ask_count=ask_count,
            effort=effort,
            step_report=step_report,
            report_diff_check=report_diff_check,
        )


@dataclass
class RunManifest:
    """Persisted metadata and task summaries for an entire dispatch run."""

    run_id: str
    run_name: str
    status: str
    created_at: str
    updated_at: str
    plan: PlanSpec
    routes: list[RouteDecision] = field(default_factory=list)
    results: dict[str, TaskResult] = field(default_factory=dict)
    origin: str = ""
    mode: str = "run"
    scene: str | None = None
    round: int = 1
    track_override: bool = False
    after_guidance: str | None = None
    antigravity_project_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "run_name": self.run_name,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "plan": self.plan.to_dict(),
            "routes": [r.to_dict() for r in self.routes],
            "results": {k: v.to_dict() for k, v in self.results.items()},
            "origin": self.origin,
            "mode": self.mode,
            "scene": self.scene,
            "round": self.round,
            "track_override": self.track_override,
            "after_guidance": self.after_guidance,
            "antigravity_project_id": self.antigravity_project_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunManifest:
        raw_mode = data.get("mode")
        mode = str(raw_mode).strip() if raw_mode is not None and str(raw_mode).strip() else "run"
        raw_scene = data.get("scene")
        scene = str(raw_scene).strip() if raw_scene is not None and str(raw_scene).strip() else None
        raw_round = data.get("round")
        round_num = int(raw_round) if raw_round is not None else 1
        raw_after = data.get("after_guidance")
        after_guidance = str(raw_after) if raw_after is not None else None
        raw_agy_pid = data.get("antigravity_project_id")
        antigravity_project_id = (
            raw_agy_pid.strip()
            if isinstance(raw_agy_pid, str) and raw_agy_pid.strip()
            else None
        )
        return cls(
            run_id=str(data["run_id"]),
            run_name=str(data["run_name"]),
            status=str(data["status"]),
            created_at=str(data["created_at"]),
            updated_at=str(data["updated_at"]),
            plan=PlanSpec.from_dict(data["plan"]),
            routes=[RouteDecision.from_dict(r) for r in data.get("routes", [])],
            results={
                k: TaskResult.from_dict(v) for k, v in data.get("results", {}).items()
            },
            origin=str(data.get("origin") or ""),
            mode=mode,
            scene=scene,
            round=round_num,
            track_override=bool(data.get("track_override", False)),
            after_guidance=after_guidance,
            antigravity_project_id=antigravity_project_id,
        )
