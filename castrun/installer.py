"""Pure-stdlib cross-platform installation and self-management engine for castrun."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import venv
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from . import __version__ as PACKAGE_VERSION
from . import platform_utils
from .config import get_home_dir, init_default_config
from .i18n import t
from .runtime_env import create_home_backup, find_live_run_pids

DEFAULT_REPO = "netizen7777/castrun"
DEFAULT_KEEP_RELEASES = 5
OPTIONAL_ALL_REQUIREMENTS: tuple[str, ...] = (
    "mcp>=1.0.0",
    "starlette>=0.37.0",
    "uvicorn>=0.29.0",
)
SUPPORTED_SKILL_CLIENTS: tuple[str, ...] = (
    "antigravity",
    "cursor",
    "claude",
    "codex",
    "codebuddy",
)
SUPPORTED_IDE_TARGETS: tuple[str, ...] = (
    "antigravity",
    "cursor",
    "code",
    "codebuddy",
)

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_SHA256SUM_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+)$")
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_VERSION_ASSIGN_RE = re.compile(r"""^__version__\s*=\s*['"]([^'"]+)['"]""", re.MULTILINE)
_RELEASE_TOP_FILES: tuple[str, ...] = (
    "pyproject.toml",
    "config.example.json",
    "LICENSE",
    "NOTICE",
    "THIRD_PARTY_NOTICES.md",
    "CHANGELOG.md",
    "RELEASE_METADATA.json",
)
_HTTP_TIMEOUT_SECONDS = 30


class InstallerError(RuntimeError):
    """Raised when installation, verification, upgrade, rollback, or uninstall fails."""


def get_install_home(home: Path | str | None = None) -> Path:
    """Return the resolved install home (`CASTRUN_HOME` or `~/.castrun`)."""
    return get_home_dir(home)


def get_bin_dir(bin_dir: Path | str | None = None) -> Path:
    """Return the resolved CLI bin directory for the current platform."""
    if bin_dir is not None and str(bin_dir).strip():
        return Path(bin_dir).expanduser().resolve()
    env_bin = os.environ.get("CASTRUN_BIN_DIR")
    if env_bin and env_bin.strip():
        return Path(env_bin).expanduser().resolve()
    if platform_utils.is_windows():
        local_appdata = os.environ.get("LOCALAPPDATA")
        base = Path(local_appdata).expanduser() if local_appdata else (Path.home() / "AppData" / "Local")
        return (base / "castrun" / "bin").resolve()
    return (Path.home() / ".local" / "bin").resolve()


def _resolve_keep_releases(keep_releases: int | None) -> int:
    raw: Any = keep_releases
    if raw is None:
        env_val = os.environ.get("CASTRUN_KEEP_RELEASES")
        raw = env_val if (env_val is not None and env_val.strip()) else DEFAULT_KEEP_RELEASES
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise InstallerError(t("installer.error.keep_releases_int", raw=repr(raw))) from exc
    if value < 1:
        raise InstallerError(t("installer.error.keep_releases_min", value=value))
    return value


def _is_github_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    return host in {"github.com", "api.github.com"} or host.endswith(".githubusercontent.com")


def _build_request(url: str, *, accept: str | None = None) -> urllib.request.Request:
    headers = {"User-Agent": f"castrun-installer/{PACKAGE_VERSION}"}
    if accept:
        headers["Accept"] = accept
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token and _is_github_url(url):
        headers["Authorization"] = f"Bearer {token}"
    return urllib.request.Request(url, headers=headers)


def parse_sha256sums(text: str) -> dict[str, str]:
    """Parse a SHA256SUMS.txt payload into a mapping of filename -> lowercase hex digest."""
    checksums: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = _SHA256SUM_LINE_RE.match(line)
        if not match:
            continue
        digest = match.group(1).lower()
        name = match.group(2).strip().replace("\\", "/")
        if name.startswith("./"):
            name = name[2:]
        if name:
            checksums[name] = digest
            base = name.rsplit("/", 1)[-1]
            checksums.setdefault(base, digest)
    return checksums


def verify_sha256(file_path: Path | str, expected_hex: str) -> str:
    """Verify SHA256 digest of *file_path*; raise InstallerError on mismatch or missing file."""
    path = Path(file_path)
    if not path.is_file():
        raise InstallerError(t("installer.error.verify_file_missing", path=path))
    expected = (expected_hex or "").strip().lower()
    if not _SHA256_RE.match(expected):
        raise InstallerError(t("installer.error.invalid_sha256_format", expected=repr(expected_hex)))

    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            hasher.update(chunk)
    actual = hasher.hexdigest().lower()
    if actual != expected:
        raise InstallerError(
            t("installer.error.sha256_mismatch", name=path.name, expected=expected, actual=actual)
        )
    return actual


def _extract_tag_from_redirect_url(final_url: str) -> str | None:
    parsed = urllib.parse.urlparse(final_url)
    marker = "/releases/tag/"
    if marker in parsed.path:
        tag = parsed.path.split(marker, 1)[1].strip("/").split("/", 1)[0]
        if tag:
            return urllib.parse.unquote(tag)
    return None


def _parse_latest_payload(body: bytes, final_url: str) -> str | None:
    from_url = _extract_tag_from_redirect_url(final_url)
    if from_url:
        return from_url
    text = body.decode("utf-8", errors="replace").strip()
    if not text:
        return None
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict):
            for key in ("tag_name", "tag", "version"):
                val = str(data.get(key) or "").strip()
                if val:
                    return val
        return None
    first_line = text.splitlines()[0].strip()
    if first_line and "<html" not in first_line.lower() and " " not in first_line:
        return first_line
    return None


def resolve_latest_tag(
    *,
    repo: str = DEFAULT_REPO,
    release_base_url: str | None = None,
) -> str:
    """Resolve the latest release tag via custom release base URL or GitHub releases."""
    base = (release_base_url or os.environ.get("CASTRUN_RELEASE_BASE_URL") or "").strip().rstrip("/")
    errors: list[str] = []

    if base:
        candidates = [
            f"{base}/releases/latest",
            f"{base}/latest.txt",
            f"{base}/latest.json",
        ]
        for url in candidates:
            try:
                req = _build_request(url, accept="application/json, text/plain;q=0.9, */*;q=0.8")
                with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT_SECONDS) as resp:
                    final_url = resp.geturl() or url
                    body = resp.read()
                tag = _parse_latest_payload(body, final_url)
                if tag:
                    return tag
            except Exception as exc:
                errors.append(f"{url}: {exc}")
        raise InstallerError(
            t("installer.error.resolve_latest_base", base=base, errors="; ".join(errors))
        )

    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    try:
        req = _build_request(api_url, accept="application/vnd.github+json")
        with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT_SECONDS) as resp:
            body = resp.read()
        data = json.loads(body.decode("utf-8"))
        tag = str(data.get("tag_name") or "").strip()
        if tag:
            return tag
        errors.append(f"{api_url}: missing tag_name")
    except Exception as exc:
        errors.append(f"{api_url}: {exc}")

    web_url = f"https://github.com/{repo}/releases/latest"
    try:
        req = _build_request(web_url)
        with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT_SECONDS) as resp:
            final_url = resp.geturl() or web_url
            body = resp.read()
        tag = _parse_latest_payload(body, final_url)
        if tag:
            return tag
        errors.append(f"{web_url}: unable to extract tag from {final_url}")
    except Exception as exc:
        errors.append(f"{web_url}: {exc}")

    raise InstallerError(
        t("installer.error.resolve_latest_repo", repo=repo, errors="; ".join(errors))
    )


def _download_file(url: str, dest_path: Path) -> None:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_name(f".{dest_path.name}.{os.getpid()}.part")
    try:
        req = _build_request(url)
        with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT_SECONDS) as resp, tmp_path.open("wb") as out:
            shutil.copyfileobj(resp, out, length=65536)
        os.replace(tmp_path, dest_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _download_text(url: str) -> str:
    req = _build_request(url)
    with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT_SECONDS) as resp:
        return resp.read().decode("utf-8")


def download_release_archive(
    version: str | None,
    dest_dir: Path | str,
    *,
    archive_ext: str | None = None,
    repo: str = DEFAULT_REPO,
    release_base_url: str | None = None,
    verify: bool = True,
) -> Path:
    """Download a release archive and optionally enforce SHA256SUMS.txt verification."""
    tag = (version or "").strip()
    if not tag or tag.lower() == "latest":
        tag = resolve_latest_tag(repo=repo, release_base_url=release_base_url)

    if archive_ext is not None:
        ext = archive_ext.strip()
        if not ext.startswith("."):
            ext = f".{ext}"
    else:
        ext = ".zip" if platform_utils.is_windows() else ".tar.gz"

    archive_name = f"castrun-{tag}{ext}"
    out_dir = Path(dest_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    archive_path = out_dir / archive_name

    base = (release_base_url or os.environ.get("CASTRUN_RELEASE_BASE_URL") or "").strip().rstrip("/")
    if base:
        if "{tag}" in base or "{version}" in base:
            prefixes = [base.replace("{tag}", tag).replace("{version}", tag).rstrip("/")]
        else:
            prefixes = [
                f"{base}/{tag}",
                f"{base}/releases/download/{tag}",
                base,
            ]
    else:
        prefixes = [f"https://github.com/{repo}/releases/download/{tag}"]

    matched_prefix: str | None = None
    last_error: Exception | None = None
    for prefix in prefixes:
        url = f"{prefix}/{archive_name}"
        try:
            _download_file(url, archive_path)
            matched_prefix = prefix
            break
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code == 404 and len(prefixes) > 1:
                continue
            raise InstallerError(
                t("installer.error.download_http_failed", url=url, code=exc.code)
            ) from exc
        except Exception as exc:
            last_error = exc
            if len(prefixes) > 1 and isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, FileNotFoundError):
                continue
            raise InstallerError(t("installer.error.download_failed", url=url, error=exc)) from exc

    if matched_prefix is None:
        raise InstallerError(
            t("installer.error.release_not_found", archive_name=archive_name, error=last_error)
        )

    if verify:
        sums_url = f"{matched_prefix}/SHA256SUMS.txt"
        try:
            sums_text = _download_text(sums_url)
        except Exception as exc:
            archive_path.unlink(missing_ok=True)
            raise InstallerError(
                t("installer.error.download_checksums_failed", url=sums_url, error=exc)
            ) from exc

        checksums = parse_sha256sums(sums_text)
        expected = checksums.get(archive_name)
        if not expected:
            archive_path.unlink(missing_ok=True)
            raise InstallerError(t("installer.error.checksum_missing", archive_name=archive_name))
        try:
            verify_sha256(archive_path, expected)
        except Exception:
            archive_path.unlink(missing_ok=True)
            raise

    return archive_path


def _validate_archive_member_path(raw_name: str, dest_root: Path) -> Path:
    if not raw_name or "\x00" in raw_name:
        raise InstallerError(t("installer.error.archive_invalid_path", name=repr(raw_name)))
    normalized = raw_name.replace("\\", "/")
    if normalized.startswith("/") or _DRIVE_PREFIX_RE.match(normalized):
        raise InstallerError(t("installer.error.archive_abs_path", name=repr(raw_name)))
    parts = [part for part in normalized.split("/") if part and part != "."]
    if any(part == ".." for part in parts):
        raise InstallerError(t("installer.error.archive_path_traversal", name=repr(raw_name)))
    if not parts:
        return dest_root
    target = (dest_root.joinpath(*parts)).resolve(strict=False)
    if target != dest_root and dest_root not in target.parents:
        raise InstallerError(t("installer.error.archive_member_escape", name=repr(raw_name)))
    return target


def _validate_link_target(link_name: str, link_path: Path, dest_root: Path, *, is_hardlink: bool) -> None:
    if not link_name or "\x00" in link_name:
        raise InstallerError(t("installer.error.archive_invalid_link", name=repr(link_name)))
    normalized = link_name.replace("\\", "/")
    if normalized.startswith("/") or _DRIVE_PREFIX_RE.match(normalized):
        raise InstallerError(t("installer.error.archive_abs_link", name=repr(link_name)))
    base = dest_root if is_hardlink else link_path.parent
    resolved = Path(os.path.normpath(str(base / normalized))).resolve(strict=False)
    if resolved != dest_root and dest_root not in resolved.parents:
        raise InstallerError(t("installer.error.archive_escape_link", name=repr(link_name)))


def _ensure_no_escaped_parent(target: Path, dest_root: Path) -> None:
    cur = target.parent
    while True:
        resolved = cur.resolve(strict=False)
        if resolved != dest_root and dest_root not in resolved.parents:
            raise InstallerError(t("installer.error.archive_parent_escape", target=target))
        if cur == dest_root or cur.parent == cur:
            break
        cur = cur.parent


def _extract_tar_safely(archive: Path, dest_root: Path) -> None:
    try:
        tf = tarfile.open(archive, mode="r:*")
    except (tarfile.TarError, OSError) as exc:
        raise InstallerError(t("installer.error.tar_open_failed", archive=archive, error=exc)) from exc

    with tf:
        members = tf.getmembers()
        validated: list[tuple[tarfile.TarInfo, Path]] = []
        for member in members:
            if member.isdev() or member.ischr() or member.isblk() or member.isfifo():
                raise InstallerError(t("installer.error.archive_special_file", name=repr(member.name)))
            target = _validate_archive_member_path(member.name, dest_root)
            if member.issym():
                _validate_link_target(member.linkname, target, dest_root, is_hardlink=False)
            elif member.islnk():
                _validate_link_target(member.linkname, target, dest_root, is_hardlink=True)
            elif not (member.isdir() or member.isfile()):
                raise InstallerError(t("installer.error.archive_unknown_type", name=repr(member.name)))
            validated.append((member, target))

        for member, target in validated:
            if target == dest_root:
                continue
            _ensure_no_escaped_parent(target, dest_root)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                extracted = tf.extractfile(member)
                if extracted is None:
                    raise InstallerError(t("installer.error.archive_read_member_failed", name=member.name))
                with extracted, target.open("wb") as out:
                    shutil.copyfileobj(extracted, out, length=65536)
                if not platform_utils.is_windows() and member.mode:
                    try:
                        os.chmod(target, member.mode & 0o777)
                    except OSError:
                        pass
            elif member.issym():
                target.parent.mkdir(parents=True, exist_ok=True)
                if os.path.lexists(target):
                    target.unlink()
                os.symlink(member.linkname, target)
            elif member.islnk():
                link_src = _validate_archive_member_path(member.linkname, dest_root)
                target.parent.mkdir(parents=True, exist_ok=True)
                if os.path.lexists(target):
                    target.unlink()
                if link_src.exists():
                    os.link(link_src, target)
                else:
                    raise InstallerError(
                        t("installer.error.archive_hardlink_missing", name=repr(member.linkname))
                    )


def _extract_zip_safely(archive: Path, dest_root: Path) -> None:
    try:
        zf = zipfile.ZipFile(archive, mode="r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise InstallerError(t("installer.error.zip_open_failed", archive=archive, error=exc)) from exc

    with zf:
        infos = zf.infolist()
        validated: list[tuple[zipfile.ZipInfo, Path, bool, int]] = []
        for info in infos:
            target = _validate_archive_member_path(info.filename, dest_root)
            unix_mode = (info.external_attr >> 16) & 0xFFFF
            is_symlink = stat.S_ISLNK(unix_mode)
            if is_symlink:
                link_target = zf.read(info).decode("utf-8", errors="surrogateescape")
                _validate_link_target(link_target, target, dest_root, is_hardlink=False)
            validated.append((info, target, is_symlink, unix_mode))

        for info, target, is_symlink, unix_mode in validated:
            if target == dest_root:
                continue
            _ensure_no_escaped_parent(target, dest_root)
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            elif is_symlink:
                link_target = zf.read(info).decode("utf-8", errors="surrogateescape")
                target.parent.mkdir(parents=True, exist_ok=True)
                if os.path.lexists(target):
                    target.unlink()
                os.symlink(link_target, target)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, target.open("wb") as out:
                    shutil.copyfileobj(src, out, length=65536)
                if not platform_utils.is_windows() and (unix_mode & 0o777):
                    try:
                        os.chmod(target, unix_mode & 0o777)
                    except OSError:
                        pass


def extract_release_archive(archive_path: Path | str, dest_dir: Path | str) -> Path:
    """Safely extract a .tar.gz/.tgz/.zip release archive and return its package root."""
    archive = Path(archive_path).expanduser().resolve()
    if not archive.is_file():
        raise InstallerError(t("installer.error.archive_missing", archive=archive))
    dest_root = Path(dest_dir).expanduser().resolve()
    dest_root.mkdir(parents=True, exist_ok=True)

    lower_name = archive.name.lower()
    if lower_name.endswith((".tar.gz", ".tgz", ".tar")):
        _extract_tar_safely(archive, dest_root)
    elif lower_name.endswith(".zip"):
        _extract_zip_safely(archive, dest_root)
    else:
        raise InstallerError(t("installer.error.archive_unsupported_format", name=archive.name))

    if (dest_root / "castrun" / "__init__.py").is_file():
        return dest_root

    top_entries = [
        entry
        for entry in sorted(dest_root.iterdir(), key=lambda p: p.name)
        if entry.name != "__MACOSX" and not entry.name.startswith("._")
    ]
    if len(top_entries) == 1 and top_entries[0].is_dir():
        nested = top_entries[0]
        if (nested / "castrun" / "__init__.py").is_file():
            return nested

    raise InstallerError(t("installer.error.archive_missing_init", dest_root=dest_root))


def _detect_source_version(source_dir: Path) -> str:
    meta_path = source_dir / "RELEASE_METADATA.json"
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(meta, dict):
                for key in ("version", "tag", "release_tag"):
                    val = str(meta.get(key) or "").strip()
                    if val:
                        return val
        except (OSError, json.JSONDecodeError):
            pass

    init_path = source_dir / "castrun" / "__init__.py"
    if init_path.is_file():
        try:
            match = _VERSION_ASSIGN_RE.search(init_path.read_text(encoding="utf-8"))
            if match:
                return match.group(1).strip()
        except OSError:
            pass
    return PACKAGE_VERSION


def _safe_release_token(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", raw.strip())
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-.")
    return (cleaned or "release")[:48]


def _has_existing_config(home_dir: Path) -> bool:
    if (home_dir / "config.json").is_file():
        return True
    configs_dir = home_dir / "configs"
    if configs_dir.is_dir():
        return any(path.is_file() for path in configs_dir.glob("*.json"))
    return False


def _ignore_pycache(_directory: str, names: list[str]) -> list[str]:
    return [name for name in names if name == "__pycache__" or name.endswith((".pyc", ".pyo"))]


def _copy_release_payload(source_dir: Path, release_dir: Path) -> int:
    shutil.copytree(
        source_dir / "castrun",
        release_dir / "castrun",
        ignore=_ignore_pycache,
    )
    for subdir in ("skills", "codebuddy-plugin"):
        src_sub = source_dir / subdir
        if src_sub.is_dir():
            shutil.copytree(src_sub, release_dir / subdir, ignore=_ignore_pycache)

    ide_src = source_dir / "ide-extension"
    if ide_src.is_dir():
        vsix_files = sorted(p for p in ide_src.glob("*.vsix") if p.is_file())
        if vsix_files:
            ide_dest = release_dir / "ide-extension"
            ide_dest.mkdir(parents=True, exist_ok=True)
            for vsix in vsix_files:
                shutil.copy2(vsix, ide_dest / vsix.name)

    for fname in _RELEASE_TOP_FILES:
        src_file = source_dir / fname
        if src_file.is_file():
            shutil.copy2(src_file, release_dir / fname)

    monitor = release_dir / "castrun" / "ui" / "monitor.html"
    return monitor.stat().st_size if monitor.is_file() else 0


def _ensure_venv_and_deps(
    venv_dir: Path,
    *,
    core_only: bool,
    pip_index: str | None,
) -> tuple[bool, str]:
    venv_py = platform_utils.venv_python_path(venv_dir)
    if core_only:
        if not venv_py.exists():
            venv_dir.parent.mkdir(parents=True, exist_ok=True)
            venv.create(venv_dir, with_pip=False)
        return False, "core-only"

    if not venv_py.exists():
        venv_dir.parent.mkdir(parents=True, exist_ok=True)
        try:
            venv.create(venv_dir, with_pip=True)
        except Exception:
            if venv_dir.exists():
                shutil.rmtree(venv_dir, ignore_errors=True)
            venv.create(venv_dir, with_pip=False)

    effective_index = (pip_index or os.environ.get("PIP_INDEX_URL") or "").strip() or None
    index_args = ["--index-url", effective_index] if effective_index else []

    pip_cmd = [str(venv_py), "-m", "pip", "install", "--upgrade", *index_args, *OPTIONAL_ALL_REQUIREMENTS]
    pip_err = ""
    try:
        res = subprocess.run(
            pip_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if res.returncode == 0:
            return True, "pip"
        pip_err = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
    except OSError as exc:
        pip_err = str(exc)

    uv_bin = shutil.which("uv")
    uv_err = t("installer.error.uv_not_installed")
    if uv_bin:
        uv_cmd = [uv_bin, "pip", "install", "--python", str(venv_py), *index_args, *OPTIONAL_ALL_REQUIREMENTS]
        try:
            res = subprocess.run(
                uv_cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            if res.returncode == 0:
                return True, "uv"
            uv_err = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
        except OSError as exc:
            uv_err = str(exc)

    raise InstallerError(
        t("installer.error.deps_install_failed", pip_err=pip_err, uv_err=uv_err)
    )


def _read_current_release_id(runtime_dir: Path) -> str | None:
    link = runtime_dir / "current"
    if not os.path.lexists(link):
        return None
    try:
        if link.is_symlink():
            raw_target = os.readlink(link)
            return Path(raw_target).name
    except OSError:
        pass
    if platform_utils.is_dir_link(link) or link.is_dir():
        try:
            return link.resolve().name
        except OSError:
            return None
    return None


def _load_release_record(path: Path) -> dict[str, Any]:
    meta_path = path / "release.json"
    meta: dict[str, Any] = {}
    if meta_path.is_file():
        try:
            loaded = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                meta = loaded
        except (OSError, json.JSONDecodeError):
            meta = {}

    created_at = str(meta.get("created_at") or "").strip()
    if not created_at:
        try:
            mtime = path.stat().st_mtime
            created_at = datetime.fromtimestamp(mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        except OSError:
            created_at = ""

    version = str(meta.get("version") or "").strip()
    if not version and path.name.startswith("v"):
        version = path.name

    return {
        "release_id": str(meta.get("release_id") or path.name),
        "dir_name": path.name,
        "version": version,
        "created_at": created_at,
        "installed_from": str(meta.get("installed_from") or meta.get("source_repo") or ""),
        "monitor_html_bytes": int(meta.get("monitor_html_bytes") or 0),
        "path": str(path.resolve()),
    }


def _release_sort_key(record: dict[str, Any]) -> tuple[str, str, int, str]:
    name = str(record["dir_name"])
    created = str(record.get("created_at") or "")
    parts = name.split("-")
    base_ts = f"{parts[0]}-{parts[1]}" if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit() else ""
    suffix = int(parts[-1]) if len(parts) >= 4 and parts[-1].isdigit() else 0
    return (created, base_ts, suffix, name)


def _ordered_releases(home_dir: Path) -> list[dict[str, Any]]:
    releases_dir = home_dir / "runtime" / "releases"
    if not releases_dir.is_dir():
        return []
    records: list[dict[str, Any]] = []
    for entry in releases_dir.iterdir():
        if not entry.is_dir() or platform_utils.is_dir_link(entry):
            continue
        records.append(_load_release_record(entry))
    records.sort(key=_release_sort_key)
    return records


def _prune_old_releases(home_dir: Path, keep_releases: int) -> list[str]:
    ordered = _ordered_releases(home_dir)
    if len(ordered) <= keep_releases:
        return []
    active = _read_current_release_id(home_dir / "runtime")
    survivors = {row["dir_name"] for row in ordered[-keep_releases:]}
    if active:
        survivors.add(active)

    pruned: list[str] = []
    releases_dir = home_dir / "runtime" / "releases"
    for row in ordered:
        name = row["dir_name"]
        if name not in survivors:
            shutil.rmtree(releases_dir / name)
            pruned.append(name)
    return pruned


def _write_unix_script(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")
    os.chmod(path, 0o755)


def _write_windows_cmd(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\r\n")


def _resolve_windows_base_python(home_dir: Path) -> str:
    runtime_root = (home_dir / "runtime").resolve()
    candidates = [
        getattr(sys, "_base_executable", "") or "",
        str(Path(sys.base_prefix) / "python.exe"),
        sys.executable,
    ]
    for raw in candidates:
        if not raw:
            continue
        p = Path(raw)
        try:
            resolved = p.resolve()
        except OSError:
            resolved = p
        try:
            if resolved.is_relative_to(runtime_root):
                continue
        except ValueError:
            pass
        return str(p)
    return "python"


def _assert_safe_windows_cmd_value(value: str, label: str) -> str:
    forbidden = set('%!"&|<>^\r\n\x00')
    if any(ch in forbidden for ch in value):
        raise ValueError(f"Unsafe character in {label} for Windows .cmd wrapper: {value!r}")
    return value


def _write_cli_entrypoint(home_dir: Path, bin_dir: Path) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    if platform_utils.is_windows():
        entry = bin_dir / "castrun.cmd"
        root = _assert_safe_windows_cmd_value(f"{home_dir}\\runtime\\current", "root")
        python_exe = _assert_safe_windows_cmd_value(f"{home_dir}\\runtime\\.venv\\Scripts\\python.exe", "python")
        base_python = _assert_safe_windows_cmd_value(_resolve_windows_base_python(home_dir), "base_python")
        script = (
            "@echo off\n"
            "setlocal\n"
            f'set "ROOT={root}"\n'
            f'set "PYTHON={python_exe}"\n'
            f'set "BASE_PYTHON={base_python}"\n'
            'set "CASTRUN_DEFER_UNLINK="\n'
            'set "CASTRUN_DEFER_MARKER="\n'
            'if /i "%~1"=="self" if /i "%~2"=="uninstall" (\n'
            '  if exist "%BASE_PYTHON%" (\n'
            '    set "PYTHON=%BASE_PYTHON%"\n'
            "  ) else (\n"
            '    set "PYTHON=python"\n'
            "  )\n"
            '  set "CASTRUN_DEFER_UNLINK=%~f0"\n'
            '  set "CASTRUN_DEFER_MARKER=%TEMP%\\castrun-self-rm-%RANDOM%-%RANDOM%.flag"\n'
            ")\n"
            'if not exist "%PYTHON%" set "PYTHON=python"\n'
            'set "PYTHONSAFEPATH=1"\n'
            'set "PYTHONUTF8=1"\n'
            'set "PYTHONIOENCODING=utf-8:replace"\n'
            'if defined PYTHONPATH (\n'
            '  set "PYTHONPATH=%ROOT%;%PYTHONPATH%"\n'
            ") else (\n"
            '  set "PYTHONPATH=%ROOT%"\n'
            ")\n"
            '"%PYTHON%" -m castrun.cli %*\n'
            'set "RC=%ERRORLEVEL%"\n'
            'if not defined CASTRUN_DEFER_MARKER exit /b %RC%\n'
            'if not exist "%CASTRUN_DEFER_MARKER%" exit /b %RC%\n'
            'del /f /q "%CASTRUN_DEFER_MARKER%" >nul 2>&1\n'
            '(goto) 2>nul & del /f /q "%~f0" >nul 2>&1 & cmd /c exit 0\n'
        )
        _write_windows_cmd(entry, script)
        return entry

    entry = bin_dir / "castrun"
    root = str(home_dir / "runtime" / "current")
    python_bin = str(platform_utils.venv_python_path(home_dir / "runtime" / ".venv"))
    if "\n" in root or "\r" in root or "\x00" in root or "\n" in python_bin or "\r" in python_bin or "\x00" in python_bin:
        raise ValueError("Control characters are not allowed in wrapper entrypoint paths")
    script = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        f"ROOT={shlex.quote(root)}\n"
        f"PYTHON={shlex.quote(python_bin)}\n"
        'if [[ ! -x "$PYTHON" ]]; then\n'
        '  PYTHON="$(command -v python3)"\n'
        "fi\n"
        "export PYTHONSAFEPATH=1\n"
        'export PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}"\n'
        'exec "$PYTHON" -m castrun.cli "$@"\n'
    )
    _write_unix_script(entry, script)
    return entry


def _write_agy_mcp_entrypoint(home_dir: Path, agy_plugin_dir: Path) -> Path:
    if platform_utils.is_windows():
        entry = agy_plugin_dir / "bin" / "mcp-server.cmd"
        root = _assert_safe_windows_cmd_value(f"{home_dir}\\runtime\\current", "root")
        python_exe = _assert_safe_windows_cmd_value(f"{home_dir}\\runtime\\.venv\\Scripts\\python.exe", "python")
        script = (
            "@echo off\n"
            "setlocal\n"
            f'if not defined CASTRUN_RUNTIME set "ROOT={root}"\n'
            'if defined CASTRUN_RUNTIME set "ROOT=%CASTRUN_RUNTIME%"\n'
            f'set "PYTHON={python_exe}"\n'
            'if not exist "%PYTHON%" set "PYTHON=python"\n'
            'set "PYTHONSAFEPATH=1"\n'
            'set "PYTHONUTF8=1"\n'
            'set "PYTHONIOENCODING=utf-8:replace"\n'
            'if defined PYTHONPATH (\n'
            '  set "PYTHONPATH=%ROOT%;%PYTHONPATH%"\n'
            ") else (\n"
            '  set "PYTHONPATH=%ROOT%"\n'
            ")\n"
            '"%PYTHON%" -m castrun.mcp_server %*\n'
            "exit /b %ERRORLEVEL%\n"
        )
        _write_windows_cmd(entry, script)
        return entry

    entry = agy_plugin_dir / "bin" / "mcp-server"
    root = str(home_dir / "runtime" / "current")
    python_bin = str(platform_utils.venv_python_path(home_dir / "runtime" / ".venv"))
    if "\n" in root or "\r" in root or "\x00" in root or "\n" in python_bin or "\r" in python_bin or "\x00" in python_bin:
        raise ValueError("Control characters are not allowed in wrapper entrypoint paths")
    script = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        f"DEFAULT_ROOT={shlex.quote(root)}\n"
        'ROOT="${CASTRUN_RUNTIME:-$DEFAULT_ROOT}"\n'
        f"PYTHON={shlex.quote(python_bin)}\n"
        'if [[ ! -x "$PYTHON" ]]; then\n'
        '  PYTHON="$(command -v python3)"\n'
        "fi\n"
        "export PYTHONSAFEPATH=1\n"
        'export PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}"\n'
        'exec "$PYTHON" -m castrun.mcp_server "$@"\n'
    )
    _write_unix_script(entry, script)
    return entry


def _ensure_windows_user_path(bin_dir: Path) -> bool:
    """Idempotently add *bin_dir* to HKCU\\Environment\\Path on Windows (skipped under pytest)."""
    if not platform_utils.is_windows():
        return False
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    try:
        import ctypes
        import winreg
    except ImportError:
        return False

    target = str(bin_dir)
    norm_target = target.rstrip("\\/").lower()
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        "Environment",
        0,
        winreg.KEY_READ | winreg.KEY_SET_VALUE,
    ) as key:
        try:
            current, reg_type = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            current, reg_type = "", winreg.REG_EXPAND_SZ

        entries = [item for item in str(current).split(";") if item.strip()]
        existing_norm = {item.strip().rstrip("\\/").lower() for item in entries}
        if norm_target in existing_norm:
            return False

        entries.append(target)
        new_value = ";".join(entries)
        winreg.SetValueEx(key, "Path", 0, reg_type, new_value)

    try:
        hwnd_broadcast = 0xFFFF
        wm_settingchange = 0x001A
        smto_abortifhung = 0x0002
        ctypes.windll.user32.SendMessageTimeoutW(
            hwnd_broadcast,
            wm_settingchange,
            0,
            "Environment",
            smto_abortifhung,
            5000,
            None,
        )
    except Exception:
        pass
    return True


def _resolve_agy_plugin_dir(
    agy_plugin_dir: Path | str | None,
    *,
    explicit_home: bool,
) -> Path | None:
    if agy_plugin_dir is not None and str(agy_plugin_dir).strip():
        return Path(agy_plugin_dir).expanduser().resolve()
    env_dir = os.environ.get("CASTRUN_AGY_PLUGIN_DIR")
    if env_dir and env_dir.strip():
        return Path(env_dir).expanduser().resolve()
    if explicit_home or os.environ.get("CASTRUN_HOME") or os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    return (Path.home() / ".gemini" / "config" / "plugins" / "castrun").resolve()


def install_from_directory(
    source_dir: Path | str,
    *,
    version: str | None = None,
    home: Path | str | None = None,
    bin_dir: Path | str | None = None,
    core_only: bool = False,
    pip_index: str | None = None,
    keep_releases: int | None = None,
    modify_path: bool = True,
    agy_plugin_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Install or upgrade an immutable runtime release from an extracted/local source directory."""
    src = Path(source_dir).expanduser().resolve()
    if not (src / "castrun" / "__init__.py").is_file():
        raise InstallerError(t("installer.error.invalid_source_dir", src=src))

    home_dir = get_install_home(home)
    bin_path = get_bin_dir(bin_dir)
    keep = _resolve_keep_releases(keep_releases)
    runtime_dir = home_dir / "runtime"
    releases_dir = runtime_dir / "releases"

    warnings: list[str] = []
    live_runs = find_live_run_pids(home_dir)
    if live_runs:
        warnings.append(t("installer.warning.live_runs", count=len(live_runs)))

    backup_dir: str | None = None
    if _has_existing_config(home_dir):
        backup_path = create_home_backup(home_dir, reason="upgrade")
        backup_dir = str(backup_path)

    resolved_version = (version or "").strip() or _detect_source_version(src)
    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%d-%H%M%S")
    token = _safe_release_token(resolved_version)
    releases_dir.mkdir(parents=True, exist_ok=True)
    prefix = f"{stamp}-{token}"
    max_suffix = 0
    for existing in releases_dir.iterdir():
        name = existing.name
        if name == prefix:
            max_suffix = max(max_suffix, 1)
        elif name.startswith(prefix + "-"):
            tail = name[len(prefix) + 1 :]
            if tail.isdigit():
                max_suffix = max(max_suffix, int(tail))
    if max_suffix == 0:
        release_id = prefix
        suffix = 2
    else:
        suffix = max_suffix + 1
        release_id = f"{prefix}-{suffix}"
        suffix += 1
    while (releases_dir / release_id).exists():
        release_id = f"{prefix}-{suffix}"
        suffix += 1

    release_dir = releases_dir / release_id
    release_dir.mkdir(parents=True, exist_ok=False)
    venv_dir = runtime_dir / ".venv"
    try:
        monitor_html_bytes = _copy_release_payload(src, release_dir)
        meta_payload = {
            "release_id": release_id,
            "version": resolved_version,
            "created_at": now.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "installed_from": str(src),
            "monitor_html_bytes": monitor_html_bytes,
        }
        (release_dir / "release.json").write_text(
            json.dumps(meta_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        deps_installed, deps_installer = _ensure_venv_and_deps(
            venv_dir,
            core_only=core_only,
            pip_index=pip_index,
        )
    except Exception:
        shutil.rmtree(release_dir, ignore_errors=True)
        raise

    current_link = runtime_dir / "current"
    link_target: Path = release_dir.resolve() if platform_utils.is_windows() else Path("releases") / release_id
    platform_utils.atomic_switch_dir_link(link_target, current_link)

    pruned = _prune_old_releases(home_dir, keep)
    entrypoint = _write_cli_entrypoint(home_dir, bin_path)

    path_updated = False
    if modify_path and platform_utils.is_windows():
        path_updated = _ensure_windows_user_path(bin_path)

    resolved_plugin_dir = _resolve_agy_plugin_dir(agy_plugin_dir, explicit_home=home is not None)
    agy_mcp_entrypoint: str | None = None
    if resolved_plugin_dir is not None and resolved_plugin_dir.is_dir():
        agy_mcp_entrypoint = str(_write_agy_mcp_entrypoint(home_dir, resolved_plugin_dir))

    return {
        "release_id": release_id,
        "version": resolved_version,
        "home_dir": str(home_dir),
        "runtime_dir": str(runtime_dir),
        "release_dir": str(release_dir),
        "current_link": str(current_link),
        "venv_dir": str(venv_dir),
        "entrypoint": str(entrypoint),
        "bin_dir": str(bin_path),
        "core_only": bool(core_only),
        "deps_installed": deps_installed,
        "deps_installer": deps_installer,
        "backup_dir": backup_dir,
        "pruned_releases": pruned,
        "live_runs": live_runs,
        "warnings": warnings,
        "path_updated": path_updated,
        "agy_mcp_entrypoint": agy_mcp_entrypoint,
        "monitor_html_bytes": monitor_html_bytes,
    }


def list_releases(home: Path | str | None = None) -> dict[str, Any]:
    """List installed immutable releases (newest first) and mark the active current release."""
    home_dir = get_install_home(home)
    active = _read_current_release_id(home_dir / "runtime")
    ordered = _ordered_releases(home_dir)
    items = []
    for row in reversed(ordered):
        dir_name = row["dir_name"]
        items.append(
            {
                "release_id": dir_name,
                "version": row["version"],
                "created_at": row["created_at"],
                "installed_from": row["installed_from"],
                "monitor_html_bytes": row["monitor_html_bytes"],
                "is_current": dir_name == active,
                "path": row["path"],
            }
        )
    return {
        "home_dir": str(home_dir),
        "current": active,
        "releases": items,
    }


def _resolve_rollback_target(
    ordered: list[dict[str, Any]],
    current_id: str,
    requested: str | None,
) -> dict[str, Any]:
    names = [row["dir_name"] for row in ordered]
    if requested is None or not str(requested).strip():
        if current_id not in names:
            raise InstallerError(
                t("installer.error.rollback_current_not_found", current_id=current_id)
            )
        idx = names.index(current_id)
        if idx == 0:
            raise InstallerError(t("installer.error.rollback_no_previous"))
        return ordered[idx - 1]

    req = str(requested).strip()
    for row in reversed(ordered):
        if row["dir_name"] == req or row["release_id"] == req:
            return row

    alt = req[1:] if req.startswith("v") else f"v{req}"
    for row in reversed(ordered):
        ver = str(row.get("version") or "").strip()
        if ver in {req, alt} or row["dir_name"].endswith(f"-{req}") or row["dir_name"].endswith(f"-{alt}"):
            return row

    raise InstallerError(t("installer.error.rollback_target_not_found", req=req))


def rollback_release(
    target_id: str | None = None,
    home: Path | str | None = None,
) -> dict[str, Any]:
    """Switch `runtime/current` back to the previous release or an explicit target release."""
    home_dir = get_install_home(home)
    runtime_dir = home_dir / "runtime"
    current_id = _read_current_release_id(runtime_dir)
    if not current_id:
        raise InstallerError(
            t("installer.error.rollback_no_active", path=runtime_dir / "current")
        )

    ordered = _ordered_releases(home_dir)
    if not ordered:
        raise InstallerError(
            t("installer.error.rollback_no_releases", path=runtime_dir / "releases")
        )

    target_row = _resolve_rollback_target(ordered, current_id, target_id)
    resolved_id = target_row["dir_name"]
    target_dir = runtime_dir / "releases" / resolved_id
    if not target_dir.is_dir():
        raise InstallerError(t("installer.error.rollback_dir_missing", path=target_dir))

    changed = resolved_id != current_id
    if changed:
        link_target: Path = target_dir.resolve() if platform_utils.is_windows() else Path("releases") / resolved_id
        platform_utils.atomic_switch_dir_link(link_target, runtime_dir / "current")

    return {
        "home_dir": str(home_dir),
        "previous": current_id,
        "current": resolved_id,
        "version": target_row["version"],
        "release_dir": str(target_dir.resolve()),
        "changed": changed,
    }


def _resolve_skill_source_dir(source_dir: Path | str | None, home: Path | str | None = None) -> Path:
    if source_dir is not None and str(source_dir).strip():
        cand = Path(source_dir).expanduser().resolve()
        for probe in (cand, cand / "skills" / "castrun", cand / "castrun"):
            if probe.is_dir() and (probe / "SKILL.md").is_file():
                return probe
        if cand.is_dir():
            return cand
        raise InstallerError(t("installer.error.skill_source_not_found", path=cand))

    install_home = get_install_home(home)
    pkg_root = Path(__file__).resolve().parent.parent
    for probe in (
        install_home / "runtime" / "current" / "skills" / "castrun",
        pkg_root / "skills" / "castrun",
    ):
        if probe.is_dir():
            return probe.resolve()
    raise InstallerError(t("installer.error.skill_default_source_not_found"))


def _parse_skill_clients(clients: Sequence[str] | str | None) -> list[str]:
    if clients is None:
        return list(SUPPORTED_SKILL_CLIENTS)
    if isinstance(clients, str):
        raw_items = clients.split(",")
    else:
        raw_items = list(clients)
    parsed: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        name = str(item).strip().lower()
        if not name:
            continue
        if name not in SUPPORTED_SKILL_CLIENTS:
            supported = ", ".join(SUPPORTED_SKILL_CLIENTS)
            raise InstallerError(
                t("installer.error.skill_unsupported_client", name=name, supported=supported)
            )
        if name not in seen:
            parsed.append(name)
            seen.add(name)
    if not parsed:
        raise InstallerError(t("installer.error.skill_clients_empty"))
    return parsed


def _next_backup_path(target: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    cand = target.with_name(f"{target.name}.bak.{stamp}")
    idx = 1
    while os.path.lexists(cand):
        cand = target.with_name(f"{target.name}.bak.{stamp}.{idx}")
        idx += 1
    return cand


def _link_or_copy_skill(canonical_dir: Path, target: Path) -> tuple[str, str | None]:
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        kind = platform_utils.create_dir_link(canonical_dir, target)
        return kind, None
    except OSError as exc:
        if platform_utils.is_windows():
            shutil.copytree(canonical_dir, target, ignore=_ignore_pycache)
            return "copy_fallback", t("installer.skill.copy_fallback", error=exc)
        raise InstallerError(
            t(
                "installer.error.skill_link_failed",
                target=target,
                canonical_dir=canonical_dir,
                error=exc,
            )
        ) from exc


def sync_skills(
    source_dir: Path | str | None = None,
    *,
    target_home: Path | str | None = None,
    clients: Sequence[str] | str | None = None,
    explicit_clients: bool = False,
    dry_run: bool = False,
    home: Path | str | None = None,
) -> dict[str, Any]:
    """Sync skills/castrun to `<target_home>/.agents/skills/castrun` and link clients."""
    src = _resolve_skill_source_dir(source_dir, home=home)
    user_home = Path(target_home).expanduser().resolve() if target_home is not None else Path.home().resolve()
    selected_clients = _parse_skill_clients(clients)
    canonical_dir = user_home / ".agents" / "skills" / "castrun"

    if not dry_run:
        canonical_dir.parent.mkdir(parents=True, exist_ok=True)
        if platform_utils.is_dir_link(canonical_dir):
            platform_utils.remove_dir_link(canonical_dir)
        elif canonical_dir.exists() and canonical_dir.resolve() != src.resolve():
            shutil.rmtree(canonical_dir)
        if not canonical_dir.exists():
            shutil.copytree(src, canonical_dir, ignore=_ignore_pycache)

    canonical_resolved = canonical_dir.resolve(strict=False)
    results: list[dict[str, Any]] = []

    for client in selected_clients:
        if client == "antigravity":
            plugin_dir = user_home / ".gemini" / "config" / "plugins" / "castrun"
            if not explicit_clients and not plugin_dir.is_dir():
                results.append(
                    {
                        "client": client,
                        "target": str(plugin_dir / "skills" / "castrun"),
                        "action": "skip",
                        "mode": None,
                        "backup_path": None,
                        "message": t("installer.skill.skip_agy_missing", plugin_dir=plugin_dir),
                    }
                )
                continue
            target = plugin_dir / "skills" / "castrun"
        elif client == "cursor":
            target = user_home / ".cursor" / "skills" / "castrun"
        elif client == "claude":
            target = user_home / ".claude" / "skills" / "castrun"
        elif client == "codex":
            target = user_home / ".codex" / "skills" / "castrun"
        else:
            target = user_home / ".codebuddy" / "skills" / "castrun"

        if target.parent.is_dir():
            resolved_via_parent = (target.parent.resolve(strict=False) / target.name)
            if resolved_via_parent == canonical_resolved:
                results.append(
                    {
                        "client": client,
                        "target": str(target),
                        "action": "ok",
                        "mode": "parent_link",
                        "backup_path": None,
                        "message": t("installer.skill.parent_link_ok"),
                    }
                )
                continue

        if platform_utils.is_dir_link(target):
            try:
                points_to = target.resolve(strict=False)
            except OSError:
                points_to = None
            if points_to == canonical_resolved:
                results.append(
                    {
                        "client": client,
                        "target": str(target),
                        "action": "ok",
                        "mode": "link",
                        "backup_path": None,
                        "message": t("installer.skill.link_up_to_date"),
                    }
                )
                continue
            if dry_run:
                results.append(
                    {
                        "client": client,
                        "target": str(target),
                        "action": "relink",
                        "mode": "dry_run",
                        "backup_path": None,
                        "message": t("installer.skill.relink_planned", canonical_dir=canonical_dir),
                    }
                )
                continue
            platform_utils.remove_dir_link(target)
            mode, note = _link_or_copy_skill(canonical_dir, target)
            results.append(
                {
                    "client": client,
                    "target": str(target),
                    "action": "relink",
                    "mode": mode,
                    "backup_path": None,
                    "message": note or t("installer.skill.relink_done", canonical_dir=canonical_dir),
                }
            )
            continue

        if os.path.lexists(target):
            backup = _next_backup_path(target)
            if dry_run:
                results.append(
                    {
                        "client": client,
                        "target": str(target),
                        "action": "backup_and_link",
                        "mode": "dry_run",
                        "backup_path": str(backup),
                        "message": t("installer.skill.backup_and_link_planned", backup=backup),
                    }
                )
                continue
            shutil.move(str(target), str(backup))
            mode, note = _link_or_copy_skill(canonical_dir, target)
            results.append(
                {
                    "client": client,
                    "target": str(target),
                    "action": "backup_and_link",
                    "mode": mode,
                    "backup_path": str(backup),
                    "message": note or t("installer.skill.backup_and_link_done", backup=backup),
                }
            )
            continue

        if dry_run:
            results.append(
                {
                    "client": client,
                    "target": str(target),
                    "action": "link",
                    "mode": "dry_run",
                    "backup_path": None,
                    "message": t("installer.skill.link_planned", canonical_dir=canonical_dir),
                }
            )
            continue

        mode, note = _link_or_copy_skill(canonical_dir, target)
        results.append(
            {
                "client": client,
                "target": str(target),
                "action": "link",
                "mode": mode,
                "backup_path": None,
                "message": note or t("installer.skill.link_done", canonical_dir=canonical_dir),
            }
        )

    return {
        "source_dir": str(src),
        "canonical_dir": str(canonical_dir),
        "target_home": str(user_home),
        "dry_run": bool(dry_run),
        "clients": results,
    }


def _find_vsix_file(
    *,
    release_dir: Path | str | None = None,
    vsix_path: Path | str | None = None,
    home: Path | str | None = None,
) -> Path:
    if vsix_path is not None and str(vsix_path).strip():
        explicit = Path(vsix_path).expanduser().resolve()
        if not explicit.is_file():
            raise InstallerError(t("installer.error.vsix_not_found_explicit", path=explicit))
        return explicit

    search_roots: list[Path] = []
    if release_dir is not None and str(release_dir).strip():
        search_roots.append(Path(release_dir).expanduser().resolve())
    else:
        current = get_install_home(home) / "runtime" / "current"
        if current.exists():
            search_roots.append(current.resolve())
        search_roots.append(Path(__file__).resolve().parent.parent)

    for root in search_roots:
        ext_dir = root / "ide-extension"
        if not ext_dir.is_dir():
            continue
        vsix_files = sorted(
            (p for p in ext_dir.glob("*.vsix") if p.is_file()),
            key=lambda p: (p.name, p.stat().st_mtime),
        )
        if vsix_files:
            return vsix_files[-1].resolve()

    searched = ", ".join(str(r / "ide-extension") for r in search_roots)
    raise InstallerError(t("installer.error.vsix_not_found", searched=searched))


def _is_executable_file(path: Path) -> bool:
    if not path.is_file():
        return False
    if platform_utils.is_windows():
        return True
    return os.access(path, os.X_OK)


def _cli_supports_install_extension(cli_path: str) -> bool:
    try:
        res = subprocess.run(
            [cli_path, "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=10,
        )
        combined = f"{res.stdout}\n{res.stderr}"
        return "--install-extension" in combined
    except (OSError, subprocess.SubprocessError):
        return False


def _resolve_ide_cli(ide_name: str) -> str | None:
    win = platform_utils.is_windows()
    local_appdata = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    program_files = Path(os.environ.get("ProgramFiles") or r"C:\Program Files")

    if ide_name == "antigravity":
        for cmd in ("antigravity-ide",):
            found = shutil.which(cmd)
            if found:
                return found
        candidates = (
            [
                local_appdata / "Programs" / "Antigravity IDE" / "bin" / "antigravity-ide.cmd",
                local_appdata / "Programs" / "Antigravity" / "bin" / "antigravity.cmd",
                program_files / "Antigravity IDE" / "bin" / "antigravity-ide.cmd",
                program_files / "Antigravity" / "bin" / "antigravity.cmd",
            ]
            if win
            else [
                Path("/Applications/Antigravity IDE.app/Contents/Resources/app/bin/antigravity-ide"),
                Path("/Applications/Antigravity.app/Contents/Resources/app/bin/antigravity"),
                Path("/usr/local/bin/antigravity-ide"),
                Path("/usr/bin/antigravity-ide"),
            ]
        )
        for cand in candidates:
            if _is_executable_file(cand):
                return str(cand)
        fallback = shutil.which("antigravity")
        if fallback and _cli_supports_install_extension(fallback):
            return fallback
        return None

    if ide_name == "cursor":
        found = shutil.which("cursor")
        if found:
            return found
        candidates = (
            [
                local_appdata / "Programs" / "cursor" / "resources" / "app" / "bin" / "cursor.cmd",
                local_appdata / "Programs" / "Cursor" / "resources" / "app" / "bin" / "cursor.cmd",
            ]
            if win
            else [
                Path("/Applications/Cursor.app/Contents/Resources/app/bin/cursor"),
            ]
        )
        for cand in candidates:
            if _is_executable_file(cand):
                return str(cand)
        return None

    if ide_name == "code":
        found = shutil.which("code")
        if found:
            return found
        candidates = (
            [
                local_appdata / "Programs" / "Microsoft VS Code" / "bin" / "code.cmd",
                program_files / "Microsoft VS Code" / "bin" / "code.cmd",
            ]
            if win
            else [
                Path("/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code"),
            ]
        )
        for cand in candidates:
            if _is_executable_file(cand):
                return str(cand)
        return None

    if ide_name == "codebuddy":
        found = shutil.which("codebuddy-ide")
        if found:
            return found
        candidates = (
            [
                local_appdata / "Programs" / "CodeBuddy CN" / "bin" / "code.cmd",
                local_appdata / "Programs" / "CodeBuddy CN" / "bin" / "codebuddy.cmd",
                local_appdata / "Programs" / "CodeBuddy" / "bin" / "codebuddy.cmd",
                local_appdata / "Programs" / "CodeBuddy IDE" / "bin" / "codebuddy.cmd",
            ]
            if win
            else [
                Path("/Applications/CodeBuddy CN.app/Contents/Resources/app/bin/code"),
                Path("/Applications/CodeBuddy CN.app/Contents/Resources/app/bin/codebuddy"),
                Path("/Applications/CodeBuddy.app/Contents/Resources/app/bin/codebuddy"),
                Path("/Applications/CodeBuddy.app/Contents/Resources/app/bin/code"),
                Path("/Applications/CodeBuddy IDE.app/Contents/Resources/app/bin/codebuddy"),
                Path("/Applications/CodeBuddy IDE.app/Contents/Resources/app/bin/code"),
            ]
        )
        for cand in candidates:
            if _is_executable_file(cand):
                return str(cand)
        fallback = shutil.which("codebuddy")
        if fallback and _cli_supports_install_extension(fallback):
            return fallback
        return None

    return None


def _read_vsix_extension_identity(vsix_path: Path) -> tuple[str, str]:
    """Read (publisher, name) from a .vsix archive, defaulting to the official CastRun extension ID."""
    default_identity = ("netizen7777", "castrun-ide")
    try:
        with zipfile.ZipFile(vsix_path, "r") as zf:
            raw = zf.read("extension/package.json")
        pkg = json.loads(raw.decode("utf-8"))
        if isinstance(pkg, dict):
            publisher = str(pkg.get("publisher") or "").strip()
            name = str(pkg.get("name") or "").strip()
            if publisher and name:
                return publisher, name
    except Exception:
        pass
    return default_identity


def _uninstall_legacy_duplicate_extensions(cli: str, expected_publisher: str, ext_name: str) -> list[str]:
    """Best-effort uninstall of older same-name extensions published under a different publisher ID."""
    expected_id = f"{expected_publisher}.{ext_name}".lower()
    suffix = f".{ext_name}".lower()
    try:
        res = subprocess.run(
            [cli, "--list-extensions"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if res.returncode != 0:
        return []

    removed: list[str] = []
    for raw_line in (res.stdout or "").splitlines():
        ext_id = raw_line.strip()
        if not ext_id:
            continue
        lower = ext_id.lower()
        if lower.endswith(suffix) and lower != expected_id:
            try:
                un = subprocess.run(
                    [cli, "--uninstall-extension", ext_id],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                    timeout=60,
                )
                if un.returncode == 0:
                    removed.append(ext_id)
            except (OSError, subprocess.SubprocessError):
                continue
    return removed


def install_ide_extension(
    target: str = "antigravity",
    *,
    release_dir: Path | str | None = None,
    vsix_path: Path | str | None = None,
    home: Path | str | None = None,
) -> dict[str, Any]:
    """Install the packaged .vsix extension into one or all detected IDEs."""
    norm_target = (target or "").strip().lower()
    if norm_target != "all" and norm_target not in SUPPORTED_IDE_TARGETS:
        supported = ", ".join((*SUPPORTED_IDE_TARGETS, "all"))
        raise InstallerError(
            t("installer.error.ide_unsupported_target", target=target, supported=supported)
        )

    vsix = _find_vsix_file(release_dir=release_dir, vsix_path=vsix_path, home=home)
    expected_publisher, ext_name = _read_vsix_extension_identity(vsix)
    targets = list(SUPPORTED_IDE_TARGETS) if norm_target == "all" else [norm_target]

    installed: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []

    for ide in targets:
        cli = _resolve_ide_cli(ide)
        if not cli:
            if norm_target == "all":
                skipped.append({"ide": ide, "reason": t("installer.ide.skipped_cli_missing")})
                continue
            raise InstallerError(t("installer.error.ide_cli_missing", ide=ide, vsix=vsix))

        removed_legacy = _uninstall_legacy_duplicate_extensions(cli, expected_publisher, ext_name)

        try:
            res = subprocess.run(
                [cli, "--install-extension", str(vsix), "--force"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=120,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise InstallerError(
                t("installer.error.ide_install_failed", ide=ide, cli=cli, detail=exc, vsix=vsix)
            ) from exc

        if res.returncode != 0:
            detail = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
            raise InstallerError(
                t("installer.error.ide_install_failed", ide=ide, cli=cli, detail=detail, vsix=vsix)
            )
        entry: dict[str, Any] = {"ide": ide, "cli": cli, "vsix": str(vsix)}
        if removed_legacy:
            entry["uninstalled_legacy"] = removed_legacy
        installed.append(entry)

    if norm_target == "all" and not installed:
        raise InstallerError(
            t(
                "installer.error.ide_no_cli_found",
                targets=", ".join(SUPPORTED_IDE_TARGETS),
                vsix=vsix,
            )
        )

    return {
        "target": norm_target,
        "vsix": str(vsix),
        "installed": installed,
        "skipped": skipped,
    }


def _rmtree_force(path: Path) -> None:
    def _clear_readonly(func: Any, target: str, _exc: Any) -> None:
        os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
        func(target)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_clear_readonly)
    else:
        shutil.rmtree(path, onerror=_clear_readonly)


def _safe_remove_runtime_tree(runtime_dir: Path) -> None:
    current = runtime_dir / "current"
    if platform_utils.is_dir_link(current):
        platform_utils.remove_dir_link(current)
    if runtime_dir.exists():
        _rmtree_force(runtime_dir)


def uninstall_runtime(
    *,
    home: Path | str | None = None,
    bin_dir: Path | str | None = None,
    purge: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Uninstall runtime & CLI entrypoints (preserving config/runs unless purge=True)."""
    home_dir = get_install_home(home)
    bin_path = get_bin_dir(bin_dir)
    runtime_dir = home_dir / "runtime"

    planned: list[Path] = []
    for entry_name in ("castrun", "castrun.cmd"):
        entry = bin_path / entry_name
        if os.path.lexists(entry):
            planned.append(entry)

    if purge:
        if home_dir.exists():
            planned.append(home_dir)
    else:
        if runtime_dir.exists() or os.path.lexists(runtime_dir):
            planned.append(runtime_dir)

    preserved: list[str] = []
    if not purge and home_dir.is_dir():
        for child in sorted(home_dir.iterdir(), key=lambda p: p.name):
            if child.name == "runtime":
                continue
            preserved.append(str(child))

    removed: list[str] = []
    if not dry_run:
        defer_unlink_raw = os.environ.get("CASTRUN_DEFER_UNLINK", "").strip()
        defer_marker_raw = os.environ.get("CASTRUN_DEFER_MARKER", "").strip()
        defer_unlink_norm = (
            os.path.normcase(os.path.abspath(defer_unlink_raw)) if defer_unlink_raw and defer_marker_raw else ""
        )
        # Remove runtime/home directories before CLI wrapper scripts so an active
        # Windows .cmd wrapper is only handled at the very end.
        ordered_targets = [p for p in planned if p in (runtime_dir, home_dir)] + [
            p for p in planned if p not in (runtime_dir, home_dir)
        ]
        for path in ordered_targets:
            if path == runtime_dir:
                _safe_remove_runtime_tree(runtime_dir)
                removed.append(str(path))
            elif path == home_dir:
                _safe_remove_runtime_tree(runtime_dir)
                if home_dir.exists():
                    _rmtree_force(home_dir)
                removed.append(str(path))
            elif os.path.lexists(path):
                if (
                    defer_unlink_norm
                    and os.path.normcase(os.path.abspath(str(path))) == defer_unlink_norm
                ):
                    marker_path = Path(defer_marker_raw)
                    marker_path.parent.mkdir(parents=True, exist_ok=True)
                    marker_path.write_text("1\n", encoding="utf-8")
                    removed.append(str(path))
                elif path.is_dir() and not platform_utils.is_dir_link(path):
                    _rmtree_force(path)
                    removed.append(str(path))
                else:
                    path.unlink()
                    removed.append(str(path))

    return {
        "home_dir": str(home_dir),
        "bin_dir": str(bin_path),
        "purge": bool(purge),
        "dry_run": bool(dry_run),
        "planned_removals": [str(p) for p in planned],
        "removed": removed,
        "preserved": preserved,
    }


def _has_readable_dev_tty() -> bool:
    if platform_utils.is_windows():
        return False
    try:
        with open("/dev/tty", "r", encoding="utf-8"):
            return True
    except OSError:
        return False


def is_interactive_session(
    *,
    non_interactive: bool = False,
    yes: bool = False,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Return True when interactive post-install prompts are allowed and a TTY is available."""
    if non_interactive or yes:
        return False
    current_env = os.environ if env is None else env
    ci_val = str(current_env.get("CI") or "").strip().lower()
    if ci_val and ci_val not in {"0", "false", "no"}:
        return False
    for key in ("GITHUB_ACTIONS", "GITLAB_CI", "JENKINS_URL", "BUILDKITE"):
        if str(current_env.get(key) or "").strip():
            return False

    stdin_tty = bool(getattr(sys.stdin, "isatty", lambda: False)())
    stdout_tty = bool(getattr(sys.stdout, "isatty", lambda: False)())
    if stdin_tty and stdout_tty:
        return True
    if stdout_tty and _has_readable_dev_tty():
        return True
    return False


def _default_prompt_yes_no(question: str, default: bool = False) -> bool:
    hint = "[Y/n]" if default else "[y/N]"
    prompt = f"{question} {hint} "
    answer: str | None = None
    if getattr(sys.stdin, "isatty", lambda: False)():
        try:
            answer = input(prompt)
        except EOFError:
            return default
    elif not platform_utils.is_windows():
        try:
            with open("/dev/tty", "r", encoding="utf-8") as tty_in:
                sys.stdout.write(prompt)
                sys.stdout.flush()
                answer = tty_in.readline()
        except OSError:
            return default
    if answer is None:
        return default
    text = answer.strip().lower()
    if not text:
        return default
    if text in {"y", "yes"}:
        return True
    if text in {"n", "no"}:
        return False
    return default


def install_release(
    *,
    source_dir: Path | str | None = None,
    archive_path: Path | str | None = None,
    version: str | None = None,
    repo: str = DEFAULT_REPO,
    release_base_url: str | None = None,
    home: Path | str | None = None,
    bin_dir: Path | str | None = None,
    core_only: bool = False,
    pip_index: str | None = None,
    keep_releases: int | None = None,
    modify_path: bool = True,
    agy_plugin_dir: Path | str | None = None,
    non_interactive: bool = False,
    yes: bool = False,
    run_init: bool = False,
    sync_skills_clients: str | Sequence[str] | bool | None = None,
    install_ide_target: str | None = None,
    target_home: Path | str | None = None,
    prompt_fn: Callable[[str, bool], bool] | None = None,
) -> dict[str, Any]:
    """End-to-end installer: resolve source -> install runtime -> run optional/interactive post-actions."""
    interactive = is_interactive_session(non_interactive=non_interactive, yes=yes)
    ask = _default_prompt_yes_no if prompt_fn is None else prompt_fn

    with tempfile.TemporaryDirectory(prefix="castrun-install-") as tmp_str:
        tmp_root = Path(tmp_str)
        resolved_version = (version or "").strip() or None
        if source_dir is not None and str(source_dir).strip():
            extracted_root = Path(source_dir).expanduser().resolve()
        elif archive_path is not None and str(archive_path).strip():
            extracted_root = extract_release_archive(archive_path, tmp_root / "extract")
        else:
            if not resolved_version or resolved_version.lower() == "latest":
                resolved_version = resolve_latest_tag(repo=repo, release_base_url=release_base_url)
            downloaded = download_release_archive(
                resolved_version,
                tmp_root / "download",
                repo=repo,
                release_base_url=release_base_url,
                verify=True,
            )
            extracted_root = extract_release_archive(downloaded, tmp_root / "extract")

        install_result = install_from_directory(
            extracted_root,
            version=resolved_version,
            home=home,
            bin_dir=bin_dir,
            core_only=core_only,
            pip_index=pip_index,
            keep_releases=keep_releases,
            modify_path=modify_path,
            agy_plugin_dir=agy_plugin_dir,
        )

    home_dir = Path(install_result["home_dir"])
    release_dir = Path(install_result["release_dir"])
    warnings = list(install_result.get("warnings") or [])
    post_actions: dict[str, Any] = {
        "init": None,
        "sync_skills": None,
        "install_ide": None,
    }

    do_init = bool(run_init)
    if not do_init and interactive and not (home_dir / "config.json").is_file():
        do_init = bool(ask(t("installer.prompt.init_config"), True))
    if do_init:
        cfg_path, created = init_default_config(force=False, home_override=home_dir)
        post_actions["init"] = {"config_path": str(cfg_path), "created": created}

    skills_source = release_dir / "skills" / "castrun"
    do_sync_skills = False
    explicit_clients = False
    clients_arg: str | Sequence[str] | None = None
    if isinstance(sync_skills_clients, bool):
        do_sync_skills = sync_skills_clients
    elif sync_skills_clients is not None:
        do_sync_skills = True
        clients_arg = sync_skills_clients
        explicit_clients = True
    elif interactive and skills_source.is_dir():
        do_sync_skills = bool(ask(t("installer.prompt.sync_skills"), True))

    if do_sync_skills:
        post_actions["sync_skills"] = sync_skills(
            source_dir=skills_source if skills_source.is_dir() else None,
            target_home=target_home,
            clients=clients_arg,
            explicit_clients=explicit_clients,
            home=home_dir,
        )

    ide_target: str | None = None
    if install_ide_target is not None and str(install_ide_target).strip():
        ide_target = str(install_ide_target).strip()
    elif interactive and (release_dir / "ide-extension").is_dir() and any((release_dir / "ide-extension").glob("*.vsix")):
        if ask(t("installer.prompt.install_ide"), False):
            ide_target = "all"

    if ide_target:
        if install_ide_target:
            post_actions["install_ide"] = install_ide_extension(
                target=ide_target,
                release_dir=release_dir,
                home=home_dir,
            )
        else:
            try:
                post_actions["install_ide"] = install_ide_extension(
                    target=ide_target,
                    release_dir=release_dir,
                    home=home_dir,
                )
            except InstallerError as exc:
                warnings.append(str(exc))
                post_actions["install_ide"] = {"error": str(exc)}

    return {
        **install_result,
        "interactive": interactive,
        "post_actions": post_actions,
        "warnings": warnings,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m castrun.installer",
        description=t("installer.argparse.description"),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_install = sub.add_parser("install", help=t("installer.argparse.install.help"))
    p_install.add_argument("--source", dest="source_dir", help=t("installer.argparse.install.source"))
    p_install.add_argument("--archive", dest="archive_path", help=t("installer.argparse.install.archive"))
    p_install.add_argument("--version", help=t("installer.argparse.install.version"))
    p_install.add_argument("--repo", default=DEFAULT_REPO, help=t("installer.argparse.install.repo"))
    p_install.add_argument("--release-base-url", help=t("installer.argparse.install.release_base_url"))
    p_install.add_argument("--home", help=t("installer.argparse.install.home"))
    p_install.add_argument("--bin-dir", help=t("installer.argparse.install.bin_dir"))
    p_install.add_argument("--target-home", help=t("installer.argparse.install.target_home"))
    p_install.add_argument("--core-only", action="store_true", help=t("installer.argparse.install.core_only"))
    p_install.add_argument("--pip-index", help=t("installer.argparse.install.pip_index"))
    p_install.add_argument("--keep-releases", type=int, help=t("installer.argparse.install.keep_releases"))
    p_install.add_argument("--no-modify-path", action="store_true", help=t("installer.argparse.install.no_modify_path"))
    p_install.add_argument("--agy-plugin-dir", help=t("installer.argparse.install.plugin_dir"))
    p_install.add_argument("--non-interactive", action="store_true", help=t("installer.argparse.install.non_interactive"))
    p_install.add_argument("--yes", "-y", action="store_true", help=t("installer.argparse.install.yes"))
    p_install.add_argument("--init", action="store_true", dest="run_init", help=t("installer.argparse.install.init"))
    p_install.add_argument(
        "--sync-skills",
        nargs="?",
        const="__ALL__",
        default=None,
        help=t("installer.argparse.install.sync_skills"),
    )
    p_install.add_argument("--install-ide", help=t("installer.argparse.install.install_ide"))
    p_install.add_argument("--json", action="store_true", dest="as_json", help=t("installer.argparse.install.json"))

    p_list = sub.add_parser("list", help=t("installer.argparse.list.help"))
    p_list.add_argument("--home", help=t("installer.argparse.list.home"))
    p_list.add_argument("--json", action="store_true", dest="as_json", help=t("installer.argparse.list.json"))

    p_rollback = sub.add_parser("rollback", help=t("installer.argparse.rollback.help"))
    p_rollback.add_argument("release_id", nargs="?", default=None, help=t("installer.argparse.rollback.release_id"))
    p_rollback.add_argument("--home", help=t("installer.argparse.rollback.home"))
    p_rollback.add_argument("--json", action="store_true", dest="as_json", help=t("installer.argparse.rollback.json"))

    p_sync = sub.add_parser("sync-skills", help=t("installer.argparse.sync_skills.help"))
    p_sync.add_argument("--source", dest="source_dir", help=t("installer.argparse.sync_skills.source"))
    p_sync.add_argument("--home", dest="target_home", help=t("installer.argparse.sync_skills.target_home"))
    p_sync.add_argument("--install-home", dest="install_home", help=t("installer.argparse.sync_skills.install_home"))
    p_sync.add_argument("--clients", help=t("installer.argparse.sync_skills.clients"))
    p_sync.add_argument("--dry-run", action="store_true", help=t("installer.argparse.sync_skills.dry_run"))
    p_sync.add_argument("--json", action="store_true", dest="as_json", help=t("installer.argparse.sync_skills.json"))

    p_ide = sub.add_parser("install-ide", help=t("installer.argparse.install_ide.help"))
    p_ide.add_argument("--target", default="antigravity", help=t("installer.argparse.install_ide.target"))
    p_ide.add_argument("--release-dir", help=t("installer.argparse.install_ide.release_dir"))
    p_ide.add_argument("--vsix", help=t("installer.argparse.install_ide.vsix"))
    p_ide.add_argument("--home", help=t("installer.argparse.install_ide.home"))
    p_ide.add_argument("--json", action="store_true", dest="as_json", help=t("installer.argparse.install_ide.json"))

    p_uninstall = sub.add_parser("uninstall", help=t("installer.argparse.uninstall.help"))
    p_uninstall.add_argument("--home", help=t("installer.argparse.uninstall.home"))
    p_uninstall.add_argument("--bin-dir", help=t("installer.argparse.uninstall.bin_dir"))
    p_uninstall.add_argument("--purge", action="store_true", help=t("installer.argparse.uninstall.purge"))
    p_uninstall.add_argument("--dry-run", action="store_true", help=t("installer.argparse.uninstall.dry_run"))
    p_uninstall.add_argument("--json", action="store_true", dest="as_json", help=t("installer.argparse.uninstall.json"))

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for `python -m castrun.installer`."""
    platform_utils.configure_stdio_utf8()
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        if args.command == "install":
            sync_arg: str | bool | None
            if args.sync_skills is None:
                sync_arg = None
            elif args.sync_skills == "__ALL__":
                sync_arg = True
            else:
                sync_arg = args.sync_skills

            result = install_release(
                source_dir=args.source_dir,
                archive_path=args.archive_path,
                version=args.version,
                repo=args.repo,
                release_base_url=args.release_base_url,
                home=args.home,
                bin_dir=args.bin_dir,
                core_only=args.core_only,
                pip_index=args.pip_index,
                keep_releases=args.keep_releases,
                modify_path=not args.no_modify_path,
                agy_plugin_dir=args.agy_plugin_dir,
                non_interactive=args.non_interactive,
                yes=args.yes,
                run_init=args.run_init,
                sync_skills_clients=sync_arg,
                install_ide_target=args.install_ide,
                target_home=args.target_home,
            )
            if args.as_json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(
                    t(
                        "installer.cli.installed_release",
                        release_id=result["release_id"],
                        version=result["version"],
                    )
                )
                print(t("installer.cli.entrypoint", entrypoint=result["entrypoint"]))
                for warn in result.get("warnings", []):
                    print(t("installer.cli.warning", warning=warn), file=sys.stderr)
            return 0

        if args.command == "list":
            result = list_releases(home=args.home)
            if args.as_json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                for row in result["releases"]:
                    mark = "*" if row["is_current"] else " "
                    print(f"{mark} {row['release_id']}")
            return 0

        if args.command == "rollback":
            result = rollback_release(target_id=args.release_id, home=args.home)
            if args.as_json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(
                    t(
                        "installer.cli.rolled_back",
                        previous=result["previous"],
                        current=result["current"],
                    )
                )
            return 0

        if args.command == "sync-skills":
            result = sync_skills(
                source_dir=args.source_dir,
                target_home=args.target_home,
                clients=args.clients,
                explicit_clients=args.clients is not None,
                dry_run=args.dry_run,
                home=args.install_home,
            )
            if args.as_json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                for row in result["clients"]:
                    print(f"[{row['action']}] {row['client']}: {row['target']} ({row['message']})")
            return 0

        if args.command == "install-ide":
            result = install_ide_extension(
                target=args.target,
                release_dir=args.release_dir,
                vsix_path=args.vsix,
                home=args.home,
            )
            if args.as_json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                for row in result["installed"]:
                    print(t("installer.cli.ide_installed", ide=row["ide"], vsix=row["vsix"]))
            return 0

        if args.command == "uninstall":
            result = uninstall_runtime(
                home=args.home,
                bin_dir=args.bin_dir,
                purge=args.purge,
                dry_run=args.dry_run,
            )
            if args.as_json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                prefix = "[dry-run] " if result["dry_run"] else ""
                for path in result["planned_removals"]:
                    print(t("installer.cli.removed_item", prefix=prefix, path=path))
            return 0
    except InstallerError as exc:
        print(t("cli.error.prefix", message=exc), file=sys.stderr)
        return 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
