"""Quota probing (Antigravity /usage), cooldown tracking, and worker routing."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .config import atomic_write_json, get_quota_state_path
from .i18n import t
from .models import QuotaBucket, QuotaGroup, QuotaSnapshot, RouteDecision, TaskSpec

POOL_GEMINI = "Gemini Models"
POOL_CLAUDE_GPT = "Claude and GPT models"


def classify_agy_pool(model_id: str) -> str:
    """Classify an Antigravity model ID into its quota pool name."""
    lower = (model_id or "").lower()
    if lower.startswith("claude-") or lower.startswith("gpt-"):
        return POOL_CLAUDE_GPT
    return POOL_GEMINI


def parse_agy_usage_json(raw_output: str) -> list[QuotaGroup]:
    """Parse JSON stdout from `agy --output-format json --print=/usage`."""
    payload = json.loads(raw_output)
    command = payload.get("command") or {}
    data = command.get("data") or {}
    raw_groups = data.get("groups") or []
    groups: list[QuotaGroup] = []
    for g in raw_groups:
        buckets: list[QuotaBucket] = []
        for b in g.get("buckets") or []:
            buckets.append(
                QuotaBucket(
                    id=str(b.get("id", "")),
                    window=str(b.get("window", "")),
                    remaining_fraction=float(b.get("remaining_fraction", 0.0)),
                    reset_time=b.get("reset_time"),
                )
            )
        groups.append(QuotaGroup(name=str(g.get("name", "")), buckets=buckets))
    return groups


_PROXY_KEYS = ("ALL_PROXY", "all_proxy", "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")
_AUTH_MARKERS = (
    "Enter the authorization code",
    "triggering interactive OAuth",
    "You are not logged into Antigravity",
)
_NO_PROXY_HOSTS = ("localhost", "127.0.0.1")


def _scutil_field(text: str, key: str) -> str:
    match = re.search(rf"^\s*{re.escape(key)}\s*:\s*(.*?)\s*$", text, re.M)
    return match.group(1).strip() if match else ""


def parse_scutil_proxy(text: str) -> tuple[dict[str, str], str | None]:
    """Turn `scutil --proxy` output into proxy env vars.

    Returns (env_updates, note). note is set when only a PAC URL is configured.
    """
    updates: dict[str, str] = {}
    if _scutil_field(text, "HTTPEnable") == "1":
        host = _scutil_field(text, "HTTPProxy")
        port = _scutil_field(text, "HTTPPort")
        if host and port:
            updates["HTTP_PROXY"] = f"http://{host}:{port}"
            updates["http_proxy"] = updates["HTTP_PROXY"]
    if _scutil_field(text, "HTTPSEnable") == "1":
        host = _scutil_field(text, "HTTPSProxy")
        port = _scutil_field(text, "HTTPSPort")
        if host and port:
            updates["HTTPS_PROXY"] = f"http://{host}:{port}"
            updates["https_proxy"] = updates["HTTPS_PROXY"]
    if _scutil_field(text, "SOCKSEnable") == "1":
        host = _scutil_field(text, "SOCKSProxy")
        port = _scutil_field(text, "SOCKSPort")
        if host and port:
            updates["ALL_PROXY"] = f"socks5://{host}:{port}"
            updates["all_proxy"] = updates["ALL_PROXY"]
    note = None
    if not updates and _scutil_field(text, "ProxyAutoConfigEnable") == "1":
        pac = _scutil_field(text, "ProxyAutoConfigURLString")
        note = t(
            "quota.proxy.pac_note",
            pac=pac or t("quota.proxy.pac_missing_url"),
        )
    return updates, note


def _merge_no_proxy(env: dict[str, str]) -> None:
    current = env.get("NO_PROXY") or env.get("no_proxy") or ""
    parts = [p.strip() for p in current.split(",") if p.strip()]
    for host in _NO_PROXY_HOSTS:
        if host not in parts:
            parts.append(host)
    joined = ",".join(parts)
    env["NO_PROXY"] = joined
    env["no_proxy"] = joined


def resolve_proxy_env(base: dict[str, str] | None = None) -> tuple[dict[str, str], str | None]:
    """Copy the environment and fill proxy vars from the shell or macOS system proxy."""
    env = dict(base if base is not None else os.environ)
    if any((env.get(key) or "").strip() for key in _PROXY_KEYS):
        _merge_no_proxy(env)
        return env, None
    if sys.platform != "darwin":
        _merge_no_proxy(env)
        return env, None
    try:
        proc = subprocess.run(
            ["scutil", "--proxy"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        _merge_no_proxy(env)
        return env, None
    updates, note = parse_scutil_proxy(proc.stdout or "")
    env.update(updates)
    _merge_no_proxy(env)
    return env, note


def _read_stream(stream: Any, sink: list[str]) -> None:
    try:
        for line in stream:
            sink.append(line)
    except Exception:
        return


def _run_agy_usage(env: dict[str, str], timeout: int) -> tuple[int, str, str, bool]:
    """Run `agy /usage` and stop it if it falls into interactive login."""
    proc = subprocess.Popen(
        ["agy", "--output-format", "json", "--print=/usage"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    out_chunks: list[str] = []
    err_chunks: list[str] = []
    threads = [
        threading.Thread(target=_read_stream, args=(proc.stdout, out_chunks), daemon=True),
        threading.Thread(target=_read_stream, args=(proc.stderr, err_chunks), daemon=True),
    ]
    for thread in threads:
        thread.start()
    deadline = time.time() + timeout
    auth_stopped = False
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        blob = "".join(out_chunks + err_chunks)
        if any(marker in blob for marker in _AUTH_MARKERS):
            auth_stopped = True
            proc.kill()
            break
        time.sleep(0.2)
    else:
        proc.kill()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    for thread in threads:
        thread.join(timeout=1)
    return proc.returncode if proc.returncode is not None else -1, "".join(out_chunks), "".join(err_chunks), auth_stopped


def fetch_agy_usage(timeout: int = 20) -> tuple[list[QuotaGroup], str | None]:
    """Probe Antigravity quota without opening an interactive login."""
    env, proxy_note = resolve_proxy_env()
    env["AGY_CLI_NONINTERACTIVE_HEADLESS"] = "1"
    try:
        code, stdout, stderr, auth_stopped = _run_agy_usage(env, timeout)
    except FileNotFoundError:
        return [], t("quota.agy.cli_not_found")
    except OSError as exc:
        return [], str(exc)

    if auth_stopped:
        message = t("quota.agy.not_logged_in")
        if proxy_note:
            message = t("quota.agy.note_join", message=message, note=proxy_note)
        return [], message

    if code != 0:
        err = (stderr or stdout or "").strip()
        if proxy_note:
            err = t("quota.agy.note_join", message=err, note=proxy_note) if err else proxy_note
        if code == -1:
            msg = t("quota.agy.timeout", timeout=timeout)
            return [], t("quota.agy.note_join", message=msg, note=proxy_note) if proxy_note else msg
        return [], t("quota.agy.exited", code=code, err=err[:300])

    try:
        groups = parse_agy_usage_json(stdout)
        return groups, None
    except Exception as exc:
        return [], t("quota.agy.parse_error", exc=exc)


def run_agy_login(code: str | None = None) -> int:
    """Log in to the agy CLI. A terminal paste or --code supplies the web token."""
    env, proxy_note = resolve_proxy_env()
    env.pop("AGY_CLI_NONINTERACTIVE_HEADLESS", None)
    if proxy_note:
        print(proxy_note, file=sys.stderr)
    if not sys.stdin.isatty() and not code:
        print(
            t("quota.login.tty_required"),
            file=sys.stderr,
        )
        return 2
    if sys.stdin.isatty() and not code:
        proc = subprocess.run(
            ["agy", "--output-format", "json", "--print=/usage"],
            env=env,
            check=False,
        )
        return proc.returncode

    proc = subprocess.Popen(
        ["agy", "--output-format", "json", "--print=/usage"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.stdin is not None
    assert proc.stdout is not None
    sent = False
    collected: list[str] = []
    deadline = time.time() + 120
    while time.time() < deadline:
        if proc.poll() is not None and not sent:
            break
        line = proc.stdout.readline()
        if line:
            collected.append(line)
            sys.stderr.write(line)
            if (not sent) and "Enter the authorization code" in "".join(collected):
                proc.stdin.write(code + "\n")
                proc.stdin.flush()
                sent = True
        elif proc.poll() is not None:
            break
        else:
            time.sleep(0.1)
    if not sent:
        proc.kill()
        print(t("quota.login.no_auth_prompt"), file=sys.stderr)
        return 1
    try:
        proc.wait(timeout=60)
    except subprocess.TimeoutExpired:
        proc.kill()
        return 1
    return proc.returncode if proc.returncode is not None else 1


def load_quota_state(home_override: Path | str | None = None) -> QuotaSnapshot:
    """Load persisted QuotaSnapshot from state/quota.json."""
    state_path = get_quota_state_path(home_override)
    if not state_path.is_file():
        return QuotaSnapshot()
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return QuotaSnapshot.from_dict(data)
    except Exception:
        return QuotaSnapshot()


def save_quota_state(
    snapshot: QuotaSnapshot,
    home_override: Path | str | None = None,
) -> Path:
    """Persist QuotaSnapshot atomically to state/quota.json."""
    state_path = get_quota_state_path(home_override)
    atomic_write_json(state_path, snapshot.to_dict())
    return state_path


def _prune_expired_cooldowns(snapshot: QuotaSnapshot, now: float | None = None) -> None:
    ts = now if now is not None else time.time()
    active: dict[str, dict[str, Any]] = {}
    for key, info in snapshot.cooldowns.items():
        until = float(info.get("until", 0.0))
        if until > ts:
            active[key] = info
    snapshot.cooldowns = active


def get_quota_snapshot(
    config: dict[str, Any],
    force_refresh: bool = False,
    home_override: Path | str | None = None,
    fetch: bool = True,
) -> QuotaSnapshot:
    """Return a QuotaSnapshot, refreshing AGY usage if cache expired or requested."""
    snapshot = load_quota_state(home_override)
    now = time.time()
    _prune_expired_cooldowns(snapshot, now=now)
    if not fetch:
        return snapshot

    ttl = int(config.get("quota_policy", {}).get("agy_cache_ttl_seconds", 180))
    cache_fresh = (
        snapshot.fetched_at is not None
        and (now - snapshot.fetched_at) < ttl
        and len(snapshot.agy_groups) > 0
    )

    if force_refresh or not cache_fresh:
        groups, err = fetch_agy_usage()
        snapshot.fetched_at = now
        if groups:
            snapshot.agy_groups = groups
            snapshot.agy_error = None
        else:
            snapshot.agy_error = err
        save_quota_state(snapshot, home_override=home_override)

    return snapshot


def set_manual_quota(
    worker: str,
    level: str,
    home_override: Path | str | None = None,
) -> QuotaSnapshot:
    """Set manual quota level (e.g. cursor: normal | low | exhausted)."""
    if worker != "cursor":
        raise ValueError("Manual quota level is currently only supported for 'cursor'")
    if level not in ("normal", "low", "exhausted"):
        raise ValueError("Level must be one of: normal, low, exhausted")
    snapshot = load_quota_state(home_override)
    _prune_expired_cooldowns(snapshot)
    snapshot.cursor_level = level
    save_quota_state(snapshot, home_override=home_override)
    return snapshot


def record_cooldown(
    worker: str,
    pool: str | None,
    minutes: int,
    reason: str,
    home_override: Path | str | None = None,
) -> QuotaSnapshot:
    """Put a worker (or specific AGY pool) into cooldown for N minutes."""
    snapshot = load_quota_state(home_override)
    now = time.time()
    _prune_expired_cooldowns(snapshot, now=now)
    key = f"{worker}:{pool}" if pool else worker
    snapshot.cooldowns[key] = {
        "worker": worker,
        "pool": pool,
        "until": now + max(1, minutes) * 60,
        "reason": reason,
    }
    save_quota_state(snapshot, home_override=home_override)
    return snapshot


def clear_quota_state(home_override: Path | str | None = None) -> QuotaSnapshot:
    """Reset manual cursor level and active cooldowns (preserving last AGY sample)."""
    snapshot = load_quota_state(home_override)
    snapshot.cursor_level = "normal"
    snapshot.cooldowns = {}
    save_quota_state(snapshot, home_override=home_override)
    return snapshot


def is_in_cooldown(
    snapshot: QuotaSnapshot,
    worker: str,
    pool: str | None = None,
    now: float | None = None,
) -> bool:
    """Check whether a worker or specific worker:pool is currently in cooldown."""
    ts = now if now is not None else time.time()
    keys = [worker]
    if pool:
        keys.append(f"{worker}:{pool}")
    for key in keys:
        entry = snapshot.cooldowns.get(key)
        if entry and float(entry.get("until", 0.0)) > ts:
            return True
    return False


def resolve_model_for_worker(
    worker: str,
    profile: str,
    explicit_model: str | None,
    config: dict[str, Any],
) -> str:
    """Resolve concrete model ID for a worker given optional explicit model or profile."""
    return resolve_model_chain(worker, profile, explicit_model, config)[0]


def resolve_model_chain(
    worker: str,
    profile: str,
    explicit_model: str | None,
    config: dict[str, Any],
) -> list[str]:
    """Return ordered model candidates (primary first). Config values may be a string or a list."""
    if explicit_model:
        return [explicit_model]
    worker_models = config.get("models", {}).get(worker, {})
    raw: Any = None
    for key in (profile, "fast", "balanced"):
        if key in worker_models:
            raw = worker_models[key]
            break
    if raw is None and worker_models:
        raw = next(iter(worker_models.values()))
    if raw is None:
        return ["default"]
    chain = [str(m) for m in raw] if isinstance(raw, (list, tuple)) else [str(raw)]
    chain = [m for m in chain if m]
    return chain or ["default"]


def is_model_in_cooldown(
    snapshot: QuotaSnapshot,
    worker: str,
    model: str,
    now: float | None = None,
) -> bool:
    """Check model-level cooldown (key `worker:model`)."""
    ts = now if now is not None else time.time()
    entry = snapshot.cooldowns.get(f"{worker}:{model}")
    return bool(entry and float(entry.get("until", 0.0)) > ts)


def is_worker_binary_available(worker: str) -> bool:
    """Check binary availability for legacy builtin workers and registry-defined tools."""
    if worker == "gemini-cli":
        return shutil.which("gemini") is not None
    if worker in ("antigravity", "cursor", "codebuddy"):
        return True
    from .registry import is_agent_installed, load_agents_registry

    if worker in load_agents_registry():
        return is_agent_installed(worker)
    return True


def _worker_is_available(worker: str, available_workers: set[str] | None) -> bool:
    if available_workers is not None:
        return worker in available_workers
    return is_worker_binary_available(worker)


def _find_alt_agy_model(profile: str, exclude_pool: str, config: dict[str, Any]) -> str | None:
    """First Antigravity model id whose quota pool differs from `exclude_pool`."""
    seen: set[str] = set()
    for p in (profile, "fast", "balanced", "strong"):
        if p in seen:
            continue
        seen.add(p)
        for candidate in resolve_model_chain("antigravity", p, None, config):
            if classify_agy_pool(candidate) != exclude_pool:
                return candidate
    return None


def _agy_pool_ready(
    quota: QuotaSnapshot,
    pool: str | None,
    threshold: float,
) -> QuotaGroup | None:
    """Return the AGY group when it exists, is not cooling down, and meets `threshold`."""
    if not pool:
        return None
    if is_in_cooldown(quota, "antigravity", pool):
        return None
    group = quota.get_agy_group(pool)
    if group is None or group.min_remaining < threshold:
        return None
    return group


def _parse_allowed_workers(config: dict[str, Any]) -> list[str] | None:
    """Parse non-empty string list `allowed_workers` from config, or None if unset."""
    raw = config.get("allowed_workers")
    if not isinstance(raw, (list, tuple)):
        return None
    allowed: list[str] = []
    for item in raw:
        if isinstance(item, str):
            val = item.strip()
            if val and val not in allowed:
                allowed.append(val)
    return allowed or None


def choose_route(
    task: TaskSpec,
    track_name: str,
    track_reason: str,
    quota: QuotaSnapshot,
    config: dict[str, Any],
    workspace_path: str,
    primary_repo: str,
    write_repos: list[str],
    read_repos: list[str],
    isolation: str,
    auto_upgraded_worktree: bool = False,
    available_workers: set[str] | None = None,
) -> RouteDecision:
    """Choose the best worker and model for a task based on track, profile, and quota."""
    tracks = config.get("tracks", {})
    track_cfg = tracks.get(track_name, tracks.get(config.get("default_track", "default"), {}))
    profile = task.profile or str(track_cfg.get("default_profile", "fast"))
    quota_policy = config.get("quota_policy", {})
    low_threshold = float(quota_policy.get("agy_low_threshold", 0.15))
    exhausted_threshold = float(quota_policy.get("agy_exhausted_threshold", 0.05))
    prefer_alt = bool(quota_policy.get("agy_prefer_alt_pool_before_fallback", False))

    def _decide(worker: str, model: str, agy_pool: str | None, reason: str) -> RouteDecision:
        return RouteDecision(
            task_id=task.id,
            track=track_name,
            worker=worker,
            model=model,
            agy_pool=agy_pool,
            isolation=isolation,
            reason=reason,
            workspace_path=workspace_path,
            primary_repo=primary_repo,
            write_repos=write_repos,
            read_repos=read_repos,
            auto_upgraded_worktree=auto_upgraded_worktree,
        )

    def _model(worker: str) -> str:
        return resolve_model_for_worker(worker, profile, task.model, config)

    allowed = _parse_allowed_workers(config)

    # 1. Explicit worker wins
    if task.worker:
        worker = task.worker
        if allowed is not None and worker not in allowed:
            raise ValueError(f"Worker '{worker}' is not permitted by allowed_workers={allowed}")
        model = _model(worker)
        agy_pool = classify_agy_pool(model) if worker == "antigravity" else None
        extra = ""
        if worker == "antigravity" and agy_pool:
            grp = quota.get_agy_group(agy_pool)
            if grp:
                extra = t(
                    "quota.route.agy_remaining",
                    pool=agy_pool,
                    pct=f"{grp.min_remaining:.0%}",
                )
        return _decide(
            worker,
            model,
            agy_pool,
            t(
                "quota.route.explicit_worker",
                track_reason=track_reason,
                worker=worker,
                extra=extra,
            ),
        )

    preferred = [str(w) for w in track_cfg.get("preferred_workers", ["antigravity", "cursor"])]
    if allowed is not None:
        allowed_set = set(allowed)
        preferred = [w for w in preferred if w in allowed_set]
        if not preferred:
            preferred = [allowed[0]]

    # 2. Single preferred worker without pool routing (non-antigravity)
    if len(preferred) == 1 and preferred[0] != "antigravity":
        only_worker = preferred[0]
        label = "CodeBuddy" if only_worker == "codebuddy" else only_worker
        return _decide(
            only_worker,
            _model(only_worker),
            None,
            t(
                "quota.route.track_default",
                track_reason=track_reason,
                track=track_name,
                label=label,
            ),
        )

    agy_model = _model("antigravity")
    agy_pool = classify_agy_pool(agy_model)
    alt_model = _find_alt_agy_model(profile, agy_pool, config)
    alt_pool = classify_agy_pool(alt_model) if alt_model else None

    def _take_agy(model: str, pool: str, group: QuotaGroup, reason: str) -> RouteDecision:
        return _decide(
            "antigravity",
            model,
            pool,
            t(
                "quota.route.join_pct",
                track_reason=track_reason,
                reason=reason,
                pct=f"{group.min_remaining:.0%}",
            ),
        )

    # 3. Healthy pools, in preferred_workers order. Cursor "low" waits for round 2.
    for worker in preferred:
        if worker == "gemini-cli":
            if _worker_is_available("gemini-cli", available_workers) and not is_in_cooldown(quota, "gemini-cli"):
                return _decide(
                    "gemini-cli",
                    _model("gemini-cli"),
                    None,
                    t("quota.route.gemini_available", track_reason=track_reason),
                )
        elif worker == "antigravity":
            primary_group = _agy_pool_ready(quota, agy_pool, low_threshold)
            if primary_group is not None:
                return _take_agy(
                    agy_model,
                    agy_pool,
                    primary_group,
                    t("quota.route.agy_healthy", pool=agy_pool),
                )
            if prefer_alt and alt_model and alt_pool:
                alt_group = _agy_pool_ready(quota, alt_pool, low_threshold)
                if alt_group is not None:
                    return _take_agy(
                        alt_model,
                        alt_pool,
                        alt_group,
                        t("quota.route.agy_cross_pool", pool=agy_pool, alt_pool=alt_pool),
                    )
        elif worker == "cursor":
            if quota.cursor_level == "normal" and not is_in_cooldown(quota, "cursor"):
                return _decide(
                    "cursor",
                    _model("cursor"),
                    None,
                    t("quota.route.priority_cursor", track_reason=track_reason),
                )
        elif worker == "codebuddy":
            if not is_in_cooldown(quota, "codebuddy"):
                return _decide(
                    "codebuddy",
                    _model("codebuddy"),
                    None,
                    t("quota.route.priority_codebuddy", track_reason=track_reason),
                )

    # 4. Degraded remaining pools, same preferred_workers order.
    for worker in preferred:
        if worker == "antigravity":
            for model, pool in ((agy_model, agy_pool), (alt_model, alt_pool)):
                if not model or not pool:
                    continue
                group = _agy_pool_ready(quota, pool, exhausted_threshold)
                if group is not None:
                    return _take_agy(
                        model,
                        pool,
                        group,
                        t("quota.route.agy_above_exhausted", pool=pool),
                    )
        elif worker == "cursor":
            if quota.cursor_level == "low" and not is_in_cooldown(quota, "cursor"):
                return _decide(
                    "cursor",
                    _model("cursor"),
                    None,
                    t("quota.route.cursor_low_degraded", track_reason=track_reason),
                )
        elif worker in ("gemini-cli", "codebuddy"):
            if _worker_is_available(worker, available_workers) and not is_in_cooldown(quota, worker):
                label = "Gemini CLI" if worker == "gemini-cli" else "CodeBuddy"
                return _decide(
                    worker,
                    _model(worker),
                    None,
                    t("quota.route.degraded_worker", track_reason=track_reason, label=label),
                )

    # 5. First installed preferred worker, then CodeBuddy. Never an absent gemini binary.
    for worker in preferred:
        if not _worker_is_available(worker, available_workers):
            continue
        if worker == "antigravity":
            return _decide(
                "antigravity",
                agy_model,
                agy_pool,
                t("quota.route.fallback_degraded", track_reason=track_reason, label="Antigravity"),
            )
        if worker == "cursor":
            return _decide(
                "cursor",
                _model("cursor"),
                None,
                t("quota.route.fallback_degraded", track_reason=track_reason, label="Cursor"),
            )
        if worker == "gemini-cli":
            return _decide(
                "gemini-cli",
                _model("gemini-cli"),
                None,
                t("quota.route.fallback_degraded", track_reason=track_reason, label="Gemini CLI"),
            )
        if worker == "codebuddy":
            return _decide(
                "codebuddy",
                _model("codebuddy"),
                None,
                t("quota.route.fallback_degraded", track_reason=track_reason, label="CodeBuddy"),
            )
        return _decide(
            worker,
            _model(worker),
            None,
            t("quota.route.fallback_degraded", track_reason=track_reason, label=worker),
        )

    fallback_worker = "codebuddy" if (allowed is None or "codebuddy" in allowed) else allowed[0]
    if fallback_worker == "antigravity":
        return _decide(
            "antigravity",
            agy_model,
            agy_pool,
            t("quota.route.fallback", track_reason=track_reason, label="Antigravity"),
        )
    label = "CodeBuddy" if fallback_worker == "codebuddy" else fallback_worker
    return _decide(
        fallback_worker,
        _model(fallback_worker),
        None,
        t("quota.route.fallback", track_reason=track_reason, label=label),
    )


def pick_fallback_route(
    track_name: str,
    profile: str,
    tried: set[tuple[str, str | None]],
    quota: QuotaSnapshot,
    config: dict[str, Any],
    available_workers: set[str] | None = None,
) -> tuple[str, str, str | None] | None:
    """Next `(worker, model, agy_pool)` in preferred_workers order, or None when exhausted."""
    allowed = _parse_allowed_workers(config)
    track_cfg = config.get("tracks", {}).get(track_name, {})
    preferred = [str(w) for w in track_cfg.get("preferred_workers", [])]
    if allowed is not None:
        allowed_set = set(allowed)
        preferred = [w for w in preferred if w in allowed_set]
    exhausted_threshold = float(config.get("quota_policy", {}).get("agy_exhausted_threshold", 0.05))

    for worker in preferred:
        if worker == "gemini-cli":
            if (
                ("gemini-cli", None) not in tried
                and _worker_is_available("gemini-cli", available_workers)
                and not is_in_cooldown(quota, "gemini-cli")
            ):
                return ("gemini-cli", resolve_model_for_worker("gemini-cli", profile, None, config), None)
        elif worker == "antigravity":
            primary_model = resolve_model_for_worker("antigravity", profile, None, config)
            primary_pool = classify_agy_pool(primary_model)
            candidates: list[tuple[str, str]] = [(primary_model, primary_pool)]
            alt_model = _find_alt_agy_model(profile, primary_pool, config)
            if alt_model:
                candidates.append((alt_model, classify_agy_pool(alt_model)))
            for model, pool in candidates:
                if ("antigravity", pool) in tried or is_in_cooldown(quota, "antigravity", pool):
                    continue
                group = quota.get_agy_group(pool)
                if group is None or group.min_remaining >= exhausted_threshold:
                    return ("antigravity", model, pool)
        elif worker == "cursor":
            if (
                ("cursor", None) not in tried
                and quota.cursor_level != "exhausted"
                and not is_in_cooldown(quota, "cursor")
            ):
                return ("cursor", resolve_model_for_worker("cursor", profile, None, config), None)
        elif worker == "codebuddy":
            if ("codebuddy", None) not in tried and not is_in_cooldown(quota, "codebuddy"):
                return ("codebuddy", resolve_model_for_worker("codebuddy", profile, None, config), None)
    return None
