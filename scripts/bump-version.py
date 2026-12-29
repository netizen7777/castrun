#!/usr/bin/env python3
"""Synchronize and verify versions across Python (PEP 440) and JS/Plugin (SemVer) manifests.

Managed files:
  1. pyproject.toml                                 (PEP 440)
  2. castrun/__init__.py                            (PEP 440)
  3. ui/package.json                                (SemVer)
  4. ide-extension/package.json                     (SemVer)
  5. codebuddy-plugin/.codebuddy-plugin/plugin.json (SemVer)
  6. overlay/package.json                           (SemVer)

Uses Python standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path
from typing import Any

SEMVER_RE = re.compile(
    r"^(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<pre_label>alpha|a|beta|b|rc)(?:\.?(?P<pre_num>\d+))?)?$",
    re.IGNORECASE,
)

PEP440_PRE_MAP = {
    "alpha": "a",
    "a": "a",
    "beta": "b",
    "b": "b",
    "rc": "rc",
}

INIT_VERSION_RE = re.compile(r'^(?P<prefix>__version__\s*=\s*["\'])(?P<ver>[^"\']+)(?P<suffix>["\'].*)$', re.MULTILINE)
TOML_SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")
TOML_VERSION_LINE_RE = re.compile(r'^(?P<prefix>\s*version\s*=\s*["\'])(?P<ver>[^"\']+)(?P<suffix>["\'].*)$')

PEP440_TARGETS = (
    "pyproject.toml",
    "castrun/__init__.py",
)

SEMVER_TARGETS = (
    "ui/package.json",
    "ide-extension/package.json",
    "codebuddy-plugin/.codebuddy-plugin/plugin.json",
    "overlay/package.json",
)

ALL_TARGETS = PEP440_TARGETS + SEMVER_TARGETS


def strip_tag_prefix(raw: str) -> str:
    """Strip an optional leading 'v' or 'V' from a tag or version string."""
    cleaned = raw.strip()
    if cleaned.startswith(("v", "V")):
        cleaned = cleaned[1:]
    return cleaned


def semver_to_pep440(semver: str) -> str:
    """Convert a SemVer string (e.g. '0.2.0', '0.2.0-rc.1') into PEP 440 ('0.2.0', '0.2.0rc1')."""
    text = semver.strip()
    match = SEMVER_RE.fullmatch(text)
    if not match:
        raise ValueError(
            f"Unsupported SemVer format: {semver!r}. "
            "Expected X.Y.Z or X.Y.Z-(alpha|a|beta|b|rc)[.<N>]."
        )
    base = f"{match.group('major')}.{match.group('minor')}.{match.group('patch')}"
    pre_label = match.group("pre_label")
    if not pre_label:
        return base
    pep_label = PEP440_PRE_MAP[pre_label.lower()]
    pre_num = match.group("pre_num")
    if pre_num is None:
        pre_num = "0"
    return f"{base}{pep_label}{int(pre_num)}"


def _read_pyproject_version(path: Path) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"Missing file: {path}")
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    project = data.get("project")
    if not isinstance(project, dict) or not isinstance(project.get("version"), str):
        raise ValueError(f"Missing [project].version in {path}")
    return project["version"].strip()


def _write_pyproject_version(path: Path, new_version: str) -> None:
    if not path.is_file():
        raise FileNotFoundError(f"Missing file: {path}")
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    in_project = False
    replaced = False
    out: list[str] = []
    for line in lines:
        sec_match = TOML_SECTION_RE.match(line)
        if sec_match:
            in_project = sec_match.group(1).strip() == "project"
            out.append(line)
            continue
        if in_project and not replaced:
            ending = ""
            if line.endswith("\r\n"):
                body, ending = line[:-2], "\r\n"
            elif line.endswith("\n"):
                body, ending = line[:-1], "\n"
            else:
                body = line
            ver_match = TOML_VERSION_LINE_RE.match(body)
            if ver_match:
                out.append(f"{ver_match.group('prefix')}{new_version}{ver_match.group('suffix')}{ending}")
                replaced = True
                continue
        out.append(line)
    if not replaced:
        raise ValueError(f"Could not locate version line under [project] in {path}")
    path.write_text("".join(out), encoding="utf-8")


def _read_init_version(path: Path) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"Missing file: {path}")
    content = path.read_text(encoding="utf-8")
    match = INIT_VERSION_RE.search(content)
    if not match:
        raise ValueError(f"Missing __version__ assignment in {path}")
    return match.group("ver").strip()


def _write_init_version(path: Path, new_version: str) -> None:
    if not path.is_file():
        raise FileNotFoundError(f"Missing file: {path}")
    content = path.read_text(encoding="utf-8")
    new_content, count = INIT_VERSION_RE.subn(
        lambda m: f"{m.group('prefix')}{new_version}{m.group('suffix')}",
        content,
        count=1,
    )
    if count != 1:
        raise ValueError(f"Could not locate __version__ assignment in {path}")
    path.write_text(new_content, encoding="utf-8")


def _read_json_version(path: Path) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"Missing file: {path}")
    data: Any = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("version"), str):
        raise ValueError(f"Missing string 'version' field in {path}")
    return data["version"].strip()


def _write_json_version(path: Path, new_version: str) -> None:
    if not path.is_file():
        raise FileNotFoundError(f"Missing file: {path}")
    data: Any = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    data["version"] = new_version
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_versions(repo_root: Path) -> dict[str, str]:
    """Read all 6 managed version fields relative to repo_root."""
    root = Path(repo_root).resolve()
    return {
        "pyproject.toml": _read_pyproject_version(root / "pyproject.toml"),
        "castrun/__init__.py": _read_init_version(root / "castrun" / "__init__.py"),
        "ui/package.json": _read_json_version(root / "ui" / "package.json"),
        "ide-extension/package.json": _read_json_version(root / "ide-extension" / "package.json"),
        "codebuddy-plugin/.codebuddy-plugin/plugin.json": _read_json_version(
            root / "codebuddy-plugin" / ".codebuddy-plugin" / "plugin.json"
        ),
        "overlay/package.json": _read_json_version(root / "overlay" / "package.json"),
    }


def check_versions(repo_root: Path, expected_tag: str | None = None) -> tuple[bool, str, str, list[str], dict[str, str]]:
    """Verify all 6 version files are consistent (and match expected_tag if provided).

    Returns (ok, expected_semver, expected_pep440, diffs, actual_versions).
    """
    versions = read_versions(repo_root)
    diffs: list[str] = []

    if expected_tag and expected_tag.strip():
        expected_semver = strip_tag_prefix(expected_tag)
    else:
        expected_semver = versions["ui/package.json"]

    try:
        expected_pep440 = semver_to_pep440(expected_semver)
    except ValueError as exc:
        diffs.append(str(exc))
        return False, expected_semver, "", diffs, versions

    for rel in PEP440_TARGETS:
        actual = versions[rel]
        if actual != expected_pep440:
            diffs.append(f"{rel}: expected {expected_pep440!r} (PEP 440), got {actual!r}")

    for rel in SEMVER_TARGETS:
        actual = versions[rel]
        if actual != expected_semver:
            diffs.append(f"{rel}: expected {expected_semver!r} (SemVer), got {actual!r}")

    return len(diffs) == 0, expected_semver, expected_pep440, diffs, versions


def set_versions(repo_root: Path, semver_or_tag: str) -> tuple[str, str]:
    """Synchronize all 6 managed version files to the given SemVer (and derived PEP 440)."""
    root = Path(repo_root).resolve()
    semver = strip_tag_prefix(semver_or_tag)
    pep440 = semver_to_pep440(semver)

    _write_pyproject_version(root / "pyproject.toml", pep440)
    _write_init_version(root / "castrun" / "__init__.py", pep440)
    for rel in SEMVER_TARGETS:
        _write_json_version(root / rel, semver)
    return semver, pep440


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Check or synchronize version numbers across Python and JS/Plugin manifests.",
    )
    parser.add_argument(
        "--root",
        default=str(Path(__file__).resolve().parent.parent),
        help="Repository root directory (default: parent of scripts/).",
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--check",
        nargs="?",
        const="",
        default=None,
        metavar="TAG",
        help="Verify all 6 files match each other (and optional TAG, e.g. v0.2.0 or 0.2.0-rc.1).",
    )
    group.add_argument(
        "--set",
        dest="set_version",
        metavar="SEMVER",
        help="Write synchronized versions to all 6 files (e.g. 0.2.0 or 0.2.0-rc.1).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    repo_root = Path(args.root).resolve()

    try:
        if args.set_version is not None:
            semver, pep440 = set_versions(repo_root, args.set_version)
            print(f"Updated 6 version files: SemVer={semver}, PEP440={pep440}")
            return 0

        expected_tag = args.check if args.check is not None else ""
        ok, expected_semver, expected_pep440, diffs, _versions = check_versions(
            repo_root,
            expected_tag=expected_tag or None,
        )
        if not ok:
            print("Version check failed:", file=sys.stderr)
            for item in diffs:
                print(f"  - {item}", file=sys.stderr)
            return 1
        print(f"Version check passed: SemVer={expected_semver}, PEP440={expected_pep440} (6 files synchronized)")
        return 0
    except (FileNotFoundError, ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
