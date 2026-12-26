"""Pure stdlib cross-platform repository toolchain prober."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

from . import platform_utils
from .runtime_env import augment_toolchain_path

_SUBPACKAGE_CONTAINERS: tuple[str, ...] = ("packages", "apps", "services", "libs")
_SKIP_DIRS: frozenset[str] = frozenset(
    {".git", "node_modules", ".venv", "venv", "dist", "build", "__pycache__"}
)
_PYTHON_MARKERS: tuple[str, ...] = (
    "pyproject.toml",
    "requirements.txt",
    "pytest.ini",
    "setup.py",
)
_NODE_MARKER = "package.json"
_GO_MARKER = "go.mod"
_RUST_MARKER = "Cargo.toml"
_MAX_SCRIPTS_IN_SUMMARY = 8
_TRUNCATION_SUFFIX = "\n... (truncated)"


def _is_file_safe(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _is_dir_safe(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def _venv_python_rel_candidates() -> tuple[Path, ...]:
    if platform_utils.is_windows():
        return (
            Path("Scripts") / "python.exe",
            Path("bin") / "python",
            Path("bin") / "python3",
        )
    return (
        Path("bin") / "python",
        Path("bin") / "python3",
        Path("Scripts") / "python.exe",
    )


def _find_venv_in_dir(base_dir: Path) -> tuple[str, Path, Path] | None:
    """Return ``(rel_posix_python, venv_dir, py_abs_path)`` if *base_dir* has a local venv."""
    for venv_name in (".venv", "venv"):
        venv_dir = base_dir / venv_name
        if not _is_dir_safe(venv_dir):
            continue
        for rel_py in _venv_python_rel_candidates():
            py_path = venv_dir / rel_py
            if _is_file_safe(py_path):
                return (Path(venv_name) / rel_py).as_posix(), venv_dir, py_path
    return None


def _venv_has_executable(venv_dir: Path, name: str) -> bool:
    if platform_utils.is_windows():
        candidates = (
            venv_dir / "Scripts" / f"{name}.exe",
            venv_dir / "Scripts" / name,
            venv_dir / "bin" / name,
        )
    else:
        candidates = (
            venv_dir / "bin" / name,
            venv_dir / "Scripts" / f"{name}.exe",
            venv_dir / "Scripts" / name,
        )
    return any(_is_file_safe(cand) for cand in candidates)


def _detect_node_package_manager(
    pkg_dir: Path,
    repo_root: Path,
    pkg_json_data: dict[str, Any] | None,
) -> str:
    if isinstance(pkg_json_data, dict):
        raw_pm = pkg_json_data.get("packageManager")
        if isinstance(raw_pm, str):
            lowered = raw_pm.strip().lower()
            for pm in ("pnpm", "yarn", "npm"):
                if lowered == pm or lowered.startswith(f"{pm}@"):
                    return pm

    search_dirs = [pkg_dir]
    if pkg_dir != repo_root:
        search_dirs.append(repo_root)

    for directory in search_dirs:
        if _is_file_safe(directory / "pnpm-lock.yaml") or _is_file_safe(directory / "pnpm-workspace.yaml"):
            return "pnpm"
        if _is_file_safe(directory / "yarn.lock"):
            return "yarn"
        if _is_file_safe(directory / "package-lock.json"):
            return "npm"
    return "npm"


def _probe_python(
    pkg_dir: Path,
    *,
    is_root: bool,
    root_venv: tuple[str, Path, Path] | None,
    path_python: str | None,
    path_pytest_available: bool,
) -> dict[str, Any] | None:
    if not any(_is_file_safe(pkg_dir / marker) for marker in _PYTHON_MARKERS):
        return None

    local_venv = root_venv if is_root else _find_venv_in_dir(pkg_dir)
    if local_venv is not None:
        has_venv = True
        venv_python: str | None = local_venv[0]
        recommended_python: str | None = local_venv[0]
        pytest_available = _venv_has_executable(local_venv[1], "pytest")
    else:
        has_venv = False
        venv_python = None
        if root_venv is not None:
            try:
                recommended_python = Path(os.path.relpath(root_venv[2], pkg_dir)).as_posix()
            except ValueError:
                recommended_python = root_venv[2].as_posix()
            pytest_available = _venv_has_executable(root_venv[1], "pytest")
        else:
            recommended_python = path_python
            pytest_available = path_pytest_available

    tests_dir = pkg_dir / "tests"
    tests_has_init: bool | None = (
        _is_file_safe(tests_dir / "__init__.py") if _is_dir_safe(tests_dir) else None
    )

    return {
        "has_venv": has_venv,
        "venv_python": venv_python,
        "recommended_python": recommended_python,
        "pytest_available": pytest_available,
        "tests_has_init": tests_has_init,
    }


def _probe_node(pkg_dir: Path, repo_root: Path) -> dict[str, Any] | None:
    pkg_json = pkg_dir / _NODE_MARKER
    if not _is_file_safe(pkg_json):
        return None

    data: dict[str, Any] | None = None
    try:
        parsed = json.loads(pkg_json.read_text(encoding="utf-8", errors="replace"))
        if isinstance(parsed, dict):
            data = parsed
    except (OSError, ValueError):
        data = None

    scripts: list[str] = []
    if isinstance(data, dict) and isinstance(data.get("scripts"), dict):
        for key in data["scripts"]:
            if isinstance(key, str) and key.strip():
                scripts.append(key)

    return {
        "package_manager": _detect_node_package_manager(pkg_dir, repo_root, data),
        "scripts": scripts,
    }


def _probe_directory(
    pkg_dir: Path,
    rel_path: str,
    *,
    repo_root: Path,
    root_venv: tuple[str, Path, Path] | None,
    path_python: str | None,
    path_pytest_available: bool,
    go_available: bool,
    rust_available: bool,
) -> dict[str, Any] | None:
    is_root = rel_path == "."
    python_info = _probe_python(
        pkg_dir,
        is_root=is_root,
        root_venv=root_venv,
        path_python=path_python,
        path_pytest_available=path_pytest_available,
    )
    node_info = _probe_node(pkg_dir, repo_root)
    go_info = {"available": go_available} if _is_file_safe(pkg_dir / _GO_MARKER) else None
    rust_info = {"available": rust_available} if _is_file_safe(pkg_dir / _RUST_MARKER) else None

    if python_info is None and node_info is None and go_info is None and rust_info is None:
        return None

    return {
        "path": rel_path,
        "python": python_info,
        "node": node_info,
        "go": go_info,
        "rust": rust_info,
    }


def probe_repo_toolchains(
    repo_root: Path | str,
    *,
    max_subpackages: int = 24,
    search_path: str | None = None,
) -> dict[str, Any]:
    """Probe a repository root and top-level monorepo subpackages for real toolchains."""
    root = Path(repo_root).expanduser()
    try:
        repo_name = root.name or root.resolve().name
    except OSError:
        repo_name = root.name or str(root)

    if not _is_dir_safe(root):
        return {
            "repo_root": str(root),
            "repo_name": repo_name,
            "packages": [],
        }

    augmented = (
        augment_toolchain_path(os.environ.get("PATH"), home=os.environ.get("HOME") or None)
        if search_path is None
        else search_path
    )
    if shutil.which("python3", path=augmented):
        path_python: str | None = "python3"
    elif shutil.which("python", path=augmented):
        path_python = "python"
    else:
        path_python = None

    path_pytest_available = shutil.which("pytest", path=augmented) is not None
    go_available = shutil.which("go", path=augmented) is not None
    rust_available = shutil.which("cargo", path=augmented) is not None
    root_venv = _find_venv_in_dir(root)

    packages: list[dict[str, Any]] = []

    root_entry = _probe_directory(
        root,
        ".",
        repo_root=root,
        root_venv=root_venv,
        path_python=path_python,
        path_pytest_available=path_pytest_available,
        go_available=go_available,
        rust_available=rust_available,
    )
    if root_entry is not None:
        packages.append(root_entry)

    subpackage_limit = max(0, int(max_subpackages))
    subpackage_count = 0

    for container in _SUBPACKAGE_CONTAINERS:
        if subpackage_count >= subpackage_limit:
            break
        container_dir = root / container
        if not _is_dir_safe(container_dir):
            continue
        try:
            children = sorted(container_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            continue

        for child in children:
            if subpackage_count >= subpackage_limit:
                break
            if child.name in _SKIP_DIRS or not _is_dir_safe(child):
                continue
            rel_path = f"{container}/{child.name}"
            entry = _probe_directory(
                child,
                rel_path,
                repo_root=root,
                root_venv=root_venv,
                path_python=path_python,
                path_pytest_available=path_pytest_available,
                go_available=go_available,
                rust_available=rust_available,
            )
            if entry is not None:
                packages.append(entry)
                subpackage_count += 1

    return {
        "repo_root": str(root),
        "repo_name": repo_name,
        "packages": packages,
    }


def _format_package_line(pkg: dict[str, Any]) -> str:
    parts: list[str] = []

    py = pkg.get("python")
    if isinstance(py, dict):
        py_bits: list[str] = []
        if py.get("has_venv") and py.get("venv_python"):
            py_bits.append(f"venv=`{py['venv_python']}`")
        else:
            rec = py.get("recommended_python")
            py_bits.append(f"no venv, python=`{rec}`" if rec else "no venv, python=none")
        py_bits.append("pytest=yes" if py.get("pytest_available") else "pytest=no")
        tests_init = py.get("tests_has_init")
        if tests_init is True:
            py_bits.append("tests/__init__.py=yes")
        elif tests_init is False:
            py_bits.append("tests/__init__.py=no")
        parts.append(f"Python({', '.join(py_bits)})")

    node = pkg.get("node")
    if isinstance(node, dict):
        pm = str(node.get("package_manager") or "npm")
        scripts = [str(s) for s in (node.get("scripts") or []) if str(s).strip()]
        if scripts:
            shown = ", ".join(scripts[:_MAX_SCRIPTS_IN_SUMMARY])
            extra = len(scripts) - _MAX_SCRIPTS_IN_SUMMARY
            scripts_str = f"{shown} (+{extra})" if extra > 0 else shown
        else:
            scripts_str = "none"
        parts.append(f"Node({pm}; scripts: {scripts_str})")

    go = pkg.get("go")
    if isinstance(go, dict):
        parts.append("Go(available)" if go.get("available") else "Go(missing)")

    rust = pkg.get("rust")
    if isinstance(rust, dict):
        parts.append("Rust(available)" if rust.get("available") else "Rust(missing)")

    detail = " | ".join(parts) if parts else "-"
    return f"- `{pkg.get('path', '.')}`: {detail}"


def format_toolchain_facts_markdown(
    probes: list[dict[str, Any]],
    *,
    max_chars: int = 2000,
) -> str:
    """Format probed repository toolchains into a compact Markdown summary."""
    if not probes or max_chars <= 0:
        return ""

    lines: list[str] = []
    for probe in probes:
        if not isinstance(probe, dict):
            continue
        pkgs = [p for p in (probe.get("packages") or []) if isinstance(p, dict)]
        if not pkgs:
            continue
        repo_name = str(probe.get("repo_name") or "").strip() or "repo"
        repo_root = str(probe.get("repo_root") or "").strip()
        header = f"### `{repo_name}` (`{repo_root}`)" if repo_root else f"### `{repo_name}`"
        if lines:
            lines.append("")
        lines.append(header)
        for pkg in pkgs:
            lines.append(_format_package_line(pkg))

    if not lines:
        return ""

    full_text = "\n".join(lines)
    if len(full_text) <= max_chars:
        return full_text

    suffix = _TRUNCATION_SUFFIX
    if max_chars <= len(suffix):
        return suffix.lstrip("\n")[:max_chars]

    budget = max_chars - len(suffix)
    kept: list[str] = []
    used = 0
    for line in lines:
        sep = 1 if kept else 0
        if used + sep + len(line) <= budget:
            kept.append(line)
            used += sep + len(line)
        else:
            if not kept:
                kept.append(line[:budget].rstrip())
            break

    return "\n".join(kept).rstrip() + suffix
