#!/usr/bin/env python3
"""Build release archives, wheel, VSIX, install scripts, and SHA256SUMS.txt.

Shared between local builds and GitHub Actions release workflows.
Uses Python standard library only (with optional python -m build / uv acceleration).
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import fnmatch
import hashlib
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path
from typing import Any

PLACEHOLDER_UI_MARKER = "CastRun UI not built"

EXCLUDED_DIR_NAMES = frozenset({
    "__pycache__",
    "node_modules",
    ".venv",
    ".git",
    ".pytest_cache",
})
EXCLUDED_FILE_NAMES = frozenset({".DS_Store"})
EXCLUDED_SUFFIXES = (".pyc", ".pyo")

EXECUTABLE_ARCHIVE_PATHS = frozenset({
    "install.sh",
    "codebuddy-plugin/bin/mcp-server",
    "codebuddy-plugin/scripts/install.sh",
})

REQUIRED_WHEEL_ENTRIES = (
    "castrun/ui/monitor.html",
    "castrun/agents.json",
    "castrun/rules/executor.md",
    "castrun/scenes/review.md",
)

ROOT_OPTIONAL_DOCS = (
    "config.example.json",
    "LICENSE",
    "NOTICE",
    "THIRD_PARTY_NOTICES.md",
    "CHANGELOG.md",
)


def _load_bump_version_module() -> Any:
    bump_path = Path(__file__).resolve().parent / "bump-version.py"
    spec = importlib.util.spec_from_file_location("_bump_version_mod", bump_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Failed to load {bump_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _is_excluded_name(name: str) -> bool:
    return (
        name in EXCLUDED_DIR_NAMES
        or name in EXCLUDED_FILE_NAMES
        or name.endswith(EXCLUDED_SUFFIXES)
    )


def _copytree_filtered(
    src: Path,
    dst: Path,
    *,
    extra_excluded_dir_names: frozenset[str] = frozenset(),
) -> None:
    def _ignore(directory: str, names: list[str]) -> list[str]:
        dir_path = Path(directory)
        return [
            name
            for name in names
            if _is_excluded_name(name)
            or (name in extra_excluded_dir_names and (dir_path / name).is_dir())
        ]

    shutil.copytree(src, dst, ignore=_ignore)


def _run_build_assets(repo_root: Path) -> None:
    pnpm = shutil.which("pnpm")
    if not pnpm:
        raise RuntimeError("--build-assets requires 'pnpm' in PATH.")

    subprocess.run(
        [pnpm, "--dir", str(repo_root / "ui"), "run", "build"],
        cwd=str(repo_root),
        check=True,
    )

    install_ide_script = repo_root / "ide-extension" / "scripts" / "install.sh"
    if not install_ide_script.is_file():
        raise FileNotFoundError(f"Missing IDE packaging script: {install_ide_script}")
    bash = shutil.which("bash")
    if not bash:
        raise RuntimeError("--build-assets requires 'bash' to run ide-extension/scripts/install.sh --package-only.")

    subprocess.run(
        [bash, str(install_ide_script), "--package-only"],
        cwd=str(repo_root),
        check=True,
    )


def _validate_built_assets(repo_root: Path, semver: str) -> tuple[Path, Path]:
    monitor_html = repo_root / "castrun" / "ui" / "monitor.html"
    if not monitor_html.is_file() or monitor_html.stat().st_size == 0:
        raise FileNotFoundError(
            f"Missing or empty monitor UI bundle: {monitor_html}. "
            "Run `pnpm --dir ui run build` or pass `--build-assets`."
        )
    sample = monitor_html.read_text(encoding="utf-8", errors="replace")[:4096]
    if PLACEHOLDER_UI_MARKER in sample:
        raise ValueError(f"monitor.html appears to be a placeholder page: {monitor_html}")

    vsix_name = f"castrun-ide-{semver}.vsix"
    vsix_path = repo_root / "ide-extension" / vsix_name
    if not vsix_path.is_file() or vsix_path.stat().st_size == 0:
        raise FileNotFoundError(
            f"Missing or empty VSIX package: {vsix_path}. "
            "Run `bash ide-extension/scripts/install.sh --package-only` or pass `--build-assets`."
        )
    if zipfile.is_zipfile(vsix_path):
        with zipfile.ZipFile(vsix_path) as zf:
            names = set(zf.namelist())
        has_license = "extension/LICENSE" in names or "extension/LICENSE.txt" in names
        missing_legal = [
            item
            for item, present in (
                ("extension/LICENSE(.txt)", has_license),
                ("extension/NOTICE", "extension/NOTICE" in names),
                ("extension/THIRD_PARTY_NOTICES.md", "extension/THIRD_PARTY_NOTICES.md" in names),
            )
            if not present
        ]
        if missing_legal:
            raise ValueError(
                f"VSIX package {vsix_path} is missing required legal notice file(s): {', '.join(missing_legal)}"
            )
    return monitor_html, vsix_path


def _stage_release_tree(
    repo_root: Path,
    stage_root: Path,
    *,
    tag: str,
    semver: str,
    pep440: str,
    vsix_path: Path,
    wheel_name: str,
) -> Path:
    bundle_dir = stage_root / f"castrun-{tag}"
    bundle_dir.mkdir(parents=True, exist_ok=True)

    # Required package directory
    pkg_src = repo_root / "castrun"
    if not pkg_src.is_dir():
        raise FileNotFoundError(f"Missing package directory: {pkg_src}")
    _copytree_filtered(pkg_src, bundle_dir / "castrun")

    # Skills directory
    skill_src = repo_root / "skills" / "castrun"
    if skill_src.is_dir():
        _copytree_filtered(skill_src, bundle_dir / "skills" / "castrun")

    # CodeBuddy plugin
    cb_src = repo_root / "codebuddy-plugin"
    if cb_src.is_dir():
        _copytree_filtered(cb_src, bundle_dir / "codebuddy-plugin")

    # Overlay runtime (exclude test directory)
    overlay_src = repo_root / "overlay"
    if overlay_src.is_dir():
        _copytree_filtered(
            overlay_src,
            bundle_dir / "overlay",
            extra_excluded_dir_names=frozenset({"test"}),
        )

    # IDE extension VSIX
    ide_dst = bundle_dir / "ide-extension"
    ide_dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(vsix_path, ide_dst / vsix_path.name)

    # Required root files
    for req_file in ("pyproject.toml", "install.sh", "install.ps1"):
        src = repo_root / req_file
        if not src.is_file():
            raise FileNotFoundError(f"Missing required root file: {src}")
        shutil.copy2(src, bundle_dir / req_file)

    # Optional/standard root docs & config example
    for opt_file in ROOT_OPTIONAL_DOCS:
        src = repo_root / opt_file
        if src.is_file():
            shutil.copy2(src, bundle_dir / opt_file)

    # Release metadata
    metadata = {
        "name": "castrun",
        "tag": tag,
        "version": semver,
        "pep440_version": pep440,
        "vsix": vsix_path.name,
        "wheel": wheel_name,
        "built_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    (bundle_dir / "RELEASE_METADATA.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return bundle_dir


def _is_executable_rel(rel_under_bundle: str, src_path: Path) -> bool:
    if rel_under_bundle in EXECUTABLE_ARCHIVE_PATHS:
        return True
    if rel_under_bundle.endswith(".sh"):
        return True
    try:
        return bool(src_path.stat().st_mode & stat.S_IXUSR)
    except OSError:
        return False


def _create_tar_gz(bundle_dir: Path, out_path: Path) -> None:
    prefix = bundle_dir.name
    entries = sorted(bundle_dir.rglob("*"), key=lambda p: p.relative_to(bundle_dir).as_posix())

    with tarfile.open(out_path, "w:gz") as tf:
        root_info = tf.gettarinfo(str(bundle_dir), arcname=prefix)
        root_info.mode = 0o755
        root_info.uid = 0
        root_info.gid = 0
        root_info.uname = ""
        root_info.gname = ""
        tf.addfile(root_info)

        for path in entries:
            rel = path.relative_to(bundle_dir).as_posix()
            arcname = f"{prefix}/{rel}"
            info = tf.gettarinfo(str(path), arcname=arcname)
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            if path.is_dir():
                info.mode = 0o755
                tf.addfile(info)
            elif path.is_file():
                info.mode = 0o755 if _is_executable_rel(rel, path) else 0o644
                with path.open("rb") as fh:
                    tf.addfile(info, fh)


def _create_zip(bundle_dir: Path, out_path: Path) -> None:
    prefix = bundle_dir.name
    entries = sorted(bundle_dir.rglob("*"), key=lambda p: p.relative_to(bundle_dir).as_posix())

    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in entries:
            if not path.is_file():
                continue
            rel = path.relative_to(bundle_dir).as_posix()
            arcname = f"{prefix}/{rel}"
            st = path.stat()
            zinfo = zipfile.ZipInfo(
                filename=arcname,
                date_time=dt.datetime.fromtimestamp(st.st_mtime).timetuple()[:6],
            )
            zinfo.compress_type = zipfile.ZIP_DEFLATED
            unix_mode = 0o100755 if _is_executable_rel(rel, path) else 0o100644
            zinfo.external_attr = unix_mode << 16
            zf.writestr(zinfo, path.read_bytes())


def _normalize_dist_name(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).strip("_")


def _record_hash(data: bytes) -> str:
    digest = hashlib.sha256(data).digest()
    encoded = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return f"sha256={encoded}"


def _build_metadata_text(pyproject: dict[str, Any], repo_root: Path, pep440: str) -> str:
    project = pyproject.get("project", {})
    name = str(project.get("name") or "castrun")
    lines = [
        "Metadata-Version: 2.1",
        f"Name: {name}",
        f"Version: {pep440}",
    ]
    description = project.get("description")
    if isinstance(description, str) and description.strip():
        lines.append(f"Summary: {description.strip()}")

    urls = project.get("urls")
    if isinstance(urls, dict):
        for label, url in urls.items():
            lines.append(f"Project-URL: {label}, {url}")

    authors = project.get("authors")
    if isinstance(authors, list) and authors:
        names = [a["name"] for a in authors if isinstance(a, dict) and a.get("name")]
        emails = [
            f'{a["name"]} <{a["email"]}>' if a.get("name") else a["email"]
            for a in authors
            if isinstance(a, dict) and a.get("email")
        ]
        if names and not emails:
            lines.append(f"Author: {', '.join(names)}")
        elif emails:
            lines.append(f"Author-email: {', '.join(emails)}")

    lic = project.get("license")
    if isinstance(lic, str) and lic.strip():
        lines.append(f"License: {lic.strip()}")
    elif isinstance(lic, dict) and lic.get("text"):
        lines.append(f"License: {str(lic['text']).strip()}")

    req_py = project.get("requires-python")
    if isinstance(req_py, str) and req_py.strip():
        lines.append(f"Requires-Python: {req_py.strip()}")

    for dep in project.get("dependencies") or []:
        lines.append(f"Requires-Dist: {dep}")

    opt_deps = project.get("optional-dependencies") or {}
    if isinstance(opt_deps, dict):
        for extra, deps in opt_deps.items():
            lines.append(f"Provides-Extra: {extra}")
            for dep in deps:
                lines.append(f'Requires-Dist: {dep}; extra == "{extra}"')

    readme_body = ""
    readme = project.get("readme")
    if isinstance(readme, str):
        readme_path = repo_root / readme
        if readme_path.is_file():
            ctype = "text/markdown" if readme_path.suffix.lower() == ".md" else "text/plain"
            lines.append(f"Description-Content-Type: {ctype}")
            readme_body = readme_path.read_text(encoding="utf-8")

    header = "\n".join(lines) + "\n"
    if readme_body:
        return header + "\n" + readme_body.rstrip("\n") + "\n"
    return header


def _build_entry_points_text(pyproject: dict[str, Any]) -> str:
    scripts = pyproject.get("project", {}).get("scripts") or {}
    if not isinstance(scripts, dict) or not scripts:
        return ""
    lines = ["[console_scripts]"]
    for cmd, target in sorted(scripts.items()):
        lines.append(f"{cmd} = {target}")
    return "\n".join(lines) + "\n"


def _collect_wheel_package_files(repo_root: Path, pyproject: dict[str, Any]) -> list[tuple[str, Path]]:
    pkg_dir = repo_root / "castrun"
    pkg_data = (
        pyproject.get("tool", {})
        .get("setuptools", {})
        .get("package-data", {})
        .get("castrun", [])
    )
    patterns = [str(p) for p in pkg_data] if isinstance(pkg_data, list) else []

    collected: list[tuple[str, Path]] = []
    for path in sorted(pkg_dir.rglob("*"), key=lambda p: p.relative_to(pkg_dir).as_posix()):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(pkg_dir).parts
        if any(_is_excluded_name(part) for part in rel_parts):
            continue
        rel_posix = path.relative_to(pkg_dir).as_posix()
        include = path.suffix == ".py" or any(fnmatch.fnmatch(rel_posix, pat) for pat in patterns)
        if include:
            collected.append((f"castrun/{rel_posix}", path))
    return collected


def _build_wheel_stdlib(repo_root: Path, wheel_out_path: Path, pep440: str) -> Path:
    pyproject_path = repo_root / "pyproject.toml"
    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    project = pyproject.get("project", {})
    raw_name = str(project.get("name") or "castrun")
    dist_name = _normalize_dist_name(raw_name)
    dist_info = f"{dist_name}-{pep440}.dist-info"

    pkg_files = _collect_wheel_package_files(repo_root, pyproject)
    metadata_bytes = _build_metadata_text(pyproject, repo_root, pep440).encode("utf-8")
    wheel_bytes = (
        "Wheel-Version: 1.0\n"
        "Generator: castrun-build-release\n"
        "Root-Is-Purelib: true\n"
        "Tag: py3-none-any\n"
    ).encode("utf-8")
    entry_points_bytes = _build_entry_points_text(pyproject).encode("utf-8")

    record_rows: list[str] = []

    with zipfile.ZipFile(wheel_out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        def _write_member(arcname: str, data: bytes) -> None:
            zinfo = zipfile.ZipInfo(filename=arcname, date_time=(2026, 1, 1, 0, 0, 0))
            zinfo.compress_type = zipfile.ZIP_DEFLATED
            zinfo.external_attr = 0o100644 << 16
            zf.writestr(zinfo, data)
            record_rows.append(f"{arcname},{_record_hash(data)},{len(data)}")

        for arcname, src_path in pkg_files:
            _write_member(arcname, src_path.read_bytes())

        for lic_name in project.get("license-files") or []:
            lic_path = repo_root / str(lic_name)
            if lic_path.is_file():
                _write_member(f"{dist_info}/licenses/{lic_path.name}", lic_path.read_bytes())

        _write_member(f"{dist_info}/METADATA", metadata_bytes)
        _write_member(f"{dist_info}/WHEEL", wheel_bytes)
        if entry_points_bytes:
            _write_member(f"{dist_info}/entry_points.txt", entry_points_bytes)

        record_arcname = f"{dist_info}/RECORD"
        record_rows.append(f"{record_arcname},,")
        record_bytes = ("\n".join(record_rows) + "\n").encode("utf-8")
        zinfo = zipfile.ZipInfo(filename=record_arcname, date_time=(2026, 1, 1, 0, 0, 0))
        zinfo.compress_type = zipfile.ZIP_DEFLATED
        zinfo.external_attr = 0o100644 << 16
        zf.writestr(zinfo, record_bytes)

    return wheel_out_path


def _try_build_wheel_external(repo_root: Path, wheel_tmp: Path) -> Path | None:
    # 1. Try `python -m build --wheel`
    if importlib.util.find_spec("build") is not None:
        cmd = [sys.executable, "-m", "build", "--wheel", "--outdir", str(wheel_tmp), str(repo_root)]
        if importlib.util.find_spec("setuptools") is not None:
            cmd.insert(4, "--no-isolation")
        proc = subprocess.run(cmd, cwd=str(repo_root), capture_output=True, text=True)
        if proc.returncode == 0:
            wheels = sorted(wheel_tmp.glob("*.whl"))
            if wheels:
                return wheels[0]

    # 2. Try `uv build --wheel`
    uv = shutil.which("uv")
    if uv:
        for old in wheel_tmp.glob("*.whl"):
            old.unlink()
        try:
            proc = subprocess.run(
                [uv, "build", "--wheel", "--offline", "--out-dir", str(wheel_tmp), str(repo_root)],
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                timeout=60,
            )
            if proc.returncode == 0:
                wheels = sorted(wheel_tmp.glob("*.whl"))
                if wheels:
                    return wheels[0]
        except (OSError, subprocess.TimeoutExpired):
            pass

    return None


def _build_and_verify_wheel(repo_root: Path, out_dir: Path, pep440: str) -> Path:
    expected_name = f"castrun-{pep440}-py3-none-any.whl"
    final_path = out_dir / expected_name

    with tempfile.TemporaryDirectory(prefix="ad-wheel-") as tmp_str:
        wheel_tmp = Path(tmp_str)
        built = _try_build_wheel_external(repo_root, wheel_tmp)
        if built is not None and built.is_file():
            shutil.copy2(built, final_path)
        else:
            _build_wheel_stdlib(repo_root, final_path, pep440)

    verify_wheel(final_path)
    return final_path


def verify_wheel(wheel_path: Path) -> None:
    """Strictly verify the generated wheel contains required runtime data and entry_points."""
    if not wheel_path.is_file() or wheel_path.stat().st_size == 0:
        raise RuntimeError(f"Wheel file missing or empty: {wheel_path}")

    with zipfile.ZipFile(wheel_path, "r") as zf:
        names = set(zf.namelist())
        for req in REQUIRED_WHEEL_ENTRIES:
            if req not in names:
                raise RuntimeError(f"Wheel verification failed: missing {req!r} in {wheel_path.name}")

        bad_entries = [n for n in names if "__pycache__" in n.split("/") or n.endswith(EXCLUDED_SUFFIXES)]
        if bad_entries:
            raise RuntimeError(f"Wheel verification failed: contains cache files {bad_entries[:5]}")

        monitor_bytes = zf.read("castrun/ui/monitor.html")
        if not monitor_bytes or PLACEHOLDER_UI_MARKER.encode("utf-8") in monitor_bytes[:4096]:
            raise RuntimeError("Wheel verification failed: castrun/ui/monitor.html is empty or placeholder")

        entry_points = [n for n in names if n.endswith(".dist-info/entry_points.txt")]
        if not entry_points:
            raise RuntimeError(f"Wheel verification failed: missing .dist-info/entry_points.txt in {wheel_path.name}")
        ep_text = zf.read(entry_points[0]).decode("utf-8", errors="replace")
        if "castrun" not in ep_text:
            raise RuntimeError("Wheel verification failed: entry_points.txt does not define castrun")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_sha256sums(out_dir: Path, artifact_paths: list[Path]) -> Path:
    sums_path = out_dir / "SHA256SUMS.txt"
    rows = []
    for path in sorted(artifact_paths, key=lambda p: p.name):
        rows.append(f"{_sha256_file(path)}  {path.name}")
    sums_path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return sums_path


def build_release(
    *,
    repo_root: Path,
    out_dir: Path,
    tag: str | None = None,
    build_assets: bool = False,
    skip_version_check: bool = False,
) -> dict[str, Any]:
    """Run the full release packaging pipeline and return a summary dict."""
    bump = _load_bump_version_module()
    root = Path(repo_root).resolve()
    target_out = Path(out_dir).resolve()

    if tag:
        clean_semver = bump.strip_tag_prefix(tag)
        normalized_tag = tag.strip() if tag.strip().startswith("v") else f"v{clean_semver}"
    else:
        versions = bump.read_versions(root)
        clean_semver = versions["ui/package.json"]
        normalized_tag = f"v{clean_semver}"

    pep440 = bump.semver_to_pep440(clean_semver)

    if not skip_version_check:
        ok, _exp_semver, _exp_pep440, diffs, _actual = bump.check_versions(root, expected_tag=normalized_tag)
        if not ok:
            raise RuntimeError("Version mismatch:\n" + "\n".join(f"  - {d}" for d in diffs))

    if build_assets:
        _run_build_assets(root)

    _monitor_html, vsix_path = _validate_built_assets(root, clean_semver)

    target_out.mkdir(parents=True, exist_ok=True)
    wheel_name = f"castrun-{pep440}-py3-none-any.whl"
    tar_path = target_out / f"castrun-{normalized_tag}.tar.gz"
    zip_path = target_out / f"castrun-{normalized_tag}.zip"
    vsix_out = target_out / vsix_path.name
    install_sh_out = target_out / "install.sh"
    install_ps1_out = target_out / "install.ps1"

    with tempfile.TemporaryDirectory(prefix="ad-release-stage-") as stage_str:
        stage_root = Path(stage_str)
        bundle_dir = _stage_release_tree(
            root,
            stage_root,
            tag=normalized_tag,
            semver=clean_semver,
            pep440=pep440,
            vsix_path=vsix_path,
            wheel_name=wheel_name,
        )
        _create_tar_gz(bundle_dir, tar_path)
        _create_zip(bundle_dir, zip_path)

    wheel_out = _build_and_verify_wheel(root, target_out, pep440)
    shutil.copy2(vsix_path, vsix_out)
    shutil.copy2(root / "install.sh", install_sh_out)
    try:
        os.chmod(install_sh_out, 0o755)
    except OSError:
        pass
    shutil.copy2(root / "install.ps1", install_ps1_out)

    asset_files = [tar_path, zip_path, wheel_out, vsix_out, install_sh_out, install_ps1_out]
    sums_path = _write_sha256sums(target_out, asset_files)

    return {
        "tag": normalized_tag,
        "version": clean_semver,
        "pep440_version": pep440,
        "out_dir": str(target_out),
        "artifacts": [p.name for p in sorted(asset_files + [sums_path], key=lambda p: p.name)],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build release archives, wheel, VSIX, install scripts, and SHA256SUMS.txt.",
    )
    parser.add_argument(
        "--out-dir",
        default=None,
        help="Output directory for release artifacts (default: <repo-root>/dist/release).",
    )
    parser.add_argument(
        "--tag",
        default=None,
        help="Release tag, e.g. v0.2.0 or v0.2.0-rc.1 (default: derived from package.json).",
    )
    parser.add_argument(
        "--repo-root",
        default=str(Path(__file__).resolve().parent.parent),
        help="Repository root directory (default: parent of scripts/).",
    )
    parser.add_argument(
        "--build-assets",
        action="store_true",
        help="Run pnpm UI build and IDE VSIX packaging before assembling release artifacts.",
    )
    parser.add_argument(
        "--skip-version-check",
        action="store_true",
        help="Skip cross-file version consistency check.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    repo_root = Path(args.repo_root).resolve()
    out_dir = Path(args.out_dir).resolve() if args.out_dir else (repo_root / "dist" / "release")

    try:
        summary = build_release(
            repo_root=repo_root,
            out_dir=out_dir,
            tag=args.tag,
            build_assets=args.build_assets,
            skip_version_check=args.skip_version_check,
        )
    except Exception as exc:
        print(f"Release build failed: {exc}", file=sys.stderr)
        return 1

    print(f"Release {summary['tag']} built in {summary['out_dir']}:")
    for name in summary["artifacts"]:
        print(f"  - {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
