#!/usr/bin/env python3
"""Open-source hygiene & privacy guard for local Git hooks and manual audits.

Repository-safe design:
- Contains ONLY generic checks (non-placeholder absolute home paths, forbidden branch names).
- Optional private blocklist and email allowlist live OUTSIDE Git under
  `~/.config/castrun-oss-guard/` (overridable via `CASTRUN_OSS_GUARD_DIR`):
    - `deny.txt`: one case-insensitive literal per line (or `re:<pattern>` for regex)
    - `allowed-emails.txt`: allowed git author/committer emails for pushes
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parents[1]
ZERO_SHA = "0" * 40

ALLOWED_PLACEHOLDER_USERS = frozenset(
    {
        "alice",
        "bob",
        "demo",
        "dev",
        "example",
        "runner",
        "test",
        "tester",
        "user",
        "username",
        "yourname",
        "your-user",
        "you",
    }
)

HOME_PATH_RE = re.compile(
    r"(?:/Users/|/home/|C:\\\\Users\\\\|C:\\Users\\)([A-Za-z0-9._-]+)"
)

FORBIDDEN_REF_PARTS = ("private", "backup")

TEXT_SUFFIXES = {
    ".py",
    ".md",
    ".json",
    ".jsonc",
    ".sh",
    ".ps1",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".vue",
    ".html",
    ".css",
    ".yml",
    ".yaml",
    ".toml",
    ".txt",
}


def _guard_dir() -> Path:
    override = os.environ.get("CASTRUN_OSS_GUARD_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "castrun-oss-guard"


def _load_deny_rules() -> list[tuple[str, re.Pattern[str]]]:
    deny_env = os.environ.get("CASTRUN_OSS_GUARD_DENY", "").strip()
    deny_path = Path(deny_env).expanduser() if deny_env else (_guard_dir() / "deny.txt")
    if not deny_path.is_file():
        return []

    rules: list[tuple[str, re.Pattern[str]]] = []
    for raw in deny_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("re:"):
            expr = line[3:].strip()
            if expr:
                rules.append((line, re.compile(expr, re.IGNORECASE)))
        else:
            rules.append((line, re.compile(re.escape(line), re.IGNORECASE)))
    return rules


def _load_allowed_emails() -> set[str]:
    allow_path = _guard_dir() / "allowed-emails.txt"
    if not allow_path.is_file():
        return set()
    emails: set[str] = set()
    for raw in allow_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        emails.add(line.lower())
    return emails


def _scan_line(
    location: str,
    line: str,
    deny_rules: list[tuple[str, re.Pattern[str]]],
) -> list[str]:
    if "oss-hygiene: ignore" in line:
        return []
    hits: list[str] = []
    for m in HOME_PATH_RE.finditer(line):
        user = m.group(1)
        if user.lower() not in ALLOWED_PLACEHOLDER_USERS:
            hits.append(f"{location}: non-placeholder home path [{m.group(0)}]")
    for label, rx in deny_rules:
        if rx.search(line):
            hits.append(f"{location}: matched local deny rule [{label}]")
    return hits


def _scan_unified_diff(
    diff_text: str,
    deny_rules: list[tuple[str, re.Pattern[str]]],
) -> list[str]:
    findings: list[str] = []
    current_file = "<unknown>"
    current_line = 0
    hunk_re = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")

    for raw_line in diff_text.splitlines():
        if raw_line.startswith("+++ b/"):
            current_file = raw_line[6:]
            continue
        if raw_line.startswith("+++ /dev/null"):
            current_file = "/dev/null"
            continue
        hunk_match = hunk_re.match(raw_line)
        if hunk_match:
            current_line = int(hunk_match.group(1))
            continue
        if raw_line.startswith("+") and not raw_line.startswith("+++"):
            added = raw_line[1:]
            findings.extend(
                _scan_line(f"{current_file}:{current_line}", added, deny_rules)
            )
            current_line += 1
        elif not raw_line.startswith("-"):
            current_line += 1
    return findings


def _run_git(args: list[str]) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def check_staged(deny_rules: list[tuple[str, re.Pattern[str]]]) -> list[str]:
    diff = _run_git(["diff", "--cached", "--unified=0", "--no-color"])
    return _scan_unified_diff(diff, deny_rules)


def check_all(deny_rules: list[tuple[str, re.Pattern[str]]]) -> list[str]:
    findings: list[str] = []
    tracked = _run_git(["ls-files", "-co", "--exclude-standard"]).splitlines()
    for rel in tracked:
        if not rel.strip():
            continue
        path = REPO_ROOT / rel
        if not path.is_file():
            continue
        if any(part in {".git", "node_modules", "__pycache__", "dist"} for part in path.parts):
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES and path.name not in {
            "README",
            "LICENSE",
            "Makefile",
        }:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), 1):
            findings.extend(_scan_line(f"{rel}:{lineno}", line, deny_rules))
    return findings


def _check_commit_range(
    rev_spec: str,
    deny_rules: list[tuple[str, re.Pattern[str]]],
    allowed_emails: set[str],
) -> list[str]:
    findings: list[str] = []
    commits = [
        c.strip()
        for c in _run_git(["rev-list", rev_spec]).splitlines()
        if c.strip()
    ]
    for sha in commits:
        findings.extend(_check_single_commit(sha, deny_rules, allowed_emails))
    return findings


def check_push(
    deny_rules: list[tuple[str, re.Pattern[str]]],
    allowed_emails: set[str],
) -> list[str]:
    findings: list[str] = []
    stdin_lines = [line.strip() for line in sys.stdin.read().splitlines() if line.strip()]
    if not stdin_lines:
        return findings

    for line in stdin_lines:
        parts = line.split()
        if len(parts) < 4:
            continue
        local_ref, local_sha, remote_ref, remote_sha = parts[:4]
        if local_sha == ZERO_SHA:
            # Tag or branch deletion on remote
            continue

        ref_lower = f"{local_ref} {remote_ref}".lower()
        for bad in FORBIDDEN_REF_PARTS:
            if bad in ref_lower:
                findings.append(
                    f"ref '{local_ref}' -> '{remote_ref}': pushing '{bad}' branch/ref is blocked"
                )

        if remote_sha == ZERO_SHA:
            # New branch or tag: check commits not already on any remote tracking ref
            try:
                commits = [
                    c.strip()
                    for c in _run_git(["rev-list", local_sha, "--not", "--remotes"]).splitlines()
                    if c.strip()
                ]
            except RuntimeError:
                commits = [local_sha]
            for sha in commits:
                findings.extend(_check_single_commit(sha, deny_rules, allowed_emails))
        else:
            findings.extend(
                _check_commit_range(f"{remote_sha}..{local_sha}", deny_rules, allowed_emails)
            )
    return findings


def _check_single_commit(
    sha: str,
    deny_rules: list[tuple[str, re.Pattern[str]]],
    allowed_emails: set[str],
) -> list[str]:
    findings: list[str] = []
    meta = _run_git(["show", "-s", "--format=%ae%n%ce%n%B", sha])
    lines = meta.splitlines()
    author_email = (lines[0] if len(lines) > 0 else "").strip().lower()
    committer_email = (lines[1] if len(lines) > 1 else "").strip().lower()
    body_lines = lines[2:] if len(lines) > 2 else []

    if allowed_emails:
        if author_email and author_email not in allowed_emails:
            findings.append(
                f"commit {sha[:8]}: author email '{author_email}' is not in allowed-emails.txt"
            )
        if committer_email and committer_email not in allowed_emails:
            findings.append(
                f"commit {sha[:8]}: committer email '{committer_email}' is not in allowed-emails.txt"
            )

    for idx, msg_line in enumerate(body_lines, 1):
        findings.extend(_scan_line(f"commit {sha[:8]} message:{idx}", msg_line, deny_rules))

    diff = _run_git(["show", "--format=", "--unified=0", "--no-color", sha])
    findings.extend(_scan_unified_diff(diff, deny_rules))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check repository for OSS hygiene & privacy leaks.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--staged", action="store_true", help="Scan staged diff (for pre-commit).")
    group.add_argument("--push", action="store_true", help="Scan commits being pushed (for pre-push).")
    group.add_argument("--all", action="store_true", help="Scan all tracked & unignored text files.")
    args = parser.parse_args(argv)

    deny_rules = _load_deny_rules()
    allowed_emails = _load_allowed_emails()

    if args.staged:
        findings = check_staged(deny_rules)
    elif args.push:
        findings = check_push(deny_rules, allowed_emails)
    else:
        findings = check_all(deny_rules)

    if findings:
        print("[oss-hygiene] BLOCKED: potential privacy/hygiene issue(s) detected:", file=sys.stderr)
        for item in findings[:50]:
            print(f"  - {item}", file=sys.stderr)
        if len(findings) > 50:
            print(f"  ... and {len(findings) - 50} more.", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
