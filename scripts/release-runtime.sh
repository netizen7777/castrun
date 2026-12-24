#!/usr/bin/env bash
# Immutable local release / rollback / bootstrap for castrun.
# Tests must point CASTRUN_HOME, BIN_DIR, and the plugin dir at a
# temporary directory. Do not run --bootstrap against a real $HOME from tests.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

HOME_DIR="${CASTRUN_HOME:-${HOME}/.castrun}"
BIN_DIR="${CASTRUN_BIN_DIR:-${HOME}/.local/bin}"
AGY_PLUGIN_DIR="${CASTRUN_AGY_PLUGIN_DIR:-${HOME}/.gemini/config/plugins/castrun}"
DEV_HOME="${CASTRUN_DEV_HOME:-${HOME}/.castrun-dev}"
KEEP_RELEASES="${CASTRUN_KEEP_RELEASES:-5}"

if [[ -x "${REPO_ROOT}/.venv/bin/python" ]]; then
  PY="${REPO_ROOT}/.venv/bin/python"
else
  PY="$(command -v python3)"
fi
export PYTHONPATH="${REPO_ROOT}${PYTHONPATH:+:$PYTHONPATH}"

usage() {
  cat <<EOF
Usage: scripts/release-runtime.sh [options]

  Default        test, build UI, back up config, publish an immutable release,
                 and atomically switch runtime/current
  --skip-tests   do not run .venv/bin/pytest
  --skip-ui      do not run pnpm --dir ui run build
  --list         list installed releases (* marks current)
  --rollback [id]
                 switch current to the previous release, or to id
  --bootstrap    ensure runtime/.venv, release if current is missing, write entrypoints
  --install-ide <antigravity|cursor|codebuddy|all>
                 delegate to ide-extension/scripts/install.sh
EOF
}

if ! [[ "$KEEP_RELEASES" =~ ^[0-9]+$ ]] || [[ "$KEEP_RELEASES" -lt 1 ]]; then
  echo "CASTRUN_KEEP_RELEASES must be a positive integer" >&2
  exit 2
fi

py_releases() {
  "$PY" - "$HOME_DIR" "$@" <<'PY'
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

home = Path(sys.argv[1])
cmd = sys.argv[2]
rest = sys.argv[3:]
runtime = home / "runtime"
releases = runtime / "releases"


def release_rows():
    items = []
    if not releases.is_dir():
        return items
    for path in releases.iterdir():
        if not path.is_dir() or path.is_symlink():
            continue
        created = ""
        meta_path = path / "release.json"
        if meta_path.is_file():
            try:
                created = str(json.loads(meta_path.read_text(encoding="utf-8")).get("created_at") or "")
            except (OSError, json.JSONDecodeError):
                created = ""
        parts = path.name.split("-")
        base_ts = f"{parts[0]}-{parts[1]}" if len(parts) >= 2 else path.name
        suffix = int(parts[-1]) if len(parts) >= 4 and parts[-1].isdigit() else 0
        items.append((base_ts, suffix, created, path.name))
    items.sort()
    return items


def current_id():
    link = runtime / "current"
    if not link.is_symlink():
        return ""
    return Path(os.readlink(link)).name


if cmd == "live":
    from castrun.runtime_env import find_live_run_pids

    found = find_live_run_pids(home)
    if not found:
        raise SystemExit(0)
    print("=" * 64)
    print("WARNING: live runs are still active. Release continues; running processes are left untouched.")
    for row in found:
        print(f"  run_id={row.get('run_id')} origin={row.get('origin')} pid={row.get('pid')}")
    print("=" * 64)
elif cmd == "backup":
    from castrun.runtime_env import create_home_backup

    print(create_home_backup(home, reason="release"))
elif cmd == "next-id":
    ts, sha = rest
    prefix = f"{ts}-{sha}"
    max_suffix = 0
    if releases.is_dir():
        for path in releases.iterdir():
            name = path.name
            if name == prefix:
                max_suffix = max(max_suffix, 1)
            elif name.startswith(prefix + "-"):
                tail = name[len(prefix) + 1 :]
                if tail.isdigit():
                    max_suffix = max(max_suffix, int(tail))
    if max_suffix == 0:
        candidate = prefix
        suffix = 2
    else:
        suffix = max_suffix + 1
        candidate = f"{prefix}-{suffix}"
        suffix += 1
    while (releases / candidate).exists():
        candidate = f"{prefix}-{suffix}"
        suffix += 1
    print(candidate)
elif cmd == "snapshot":
    release_id, git_sha, dirty, source = rest
    dest = releases / release_id
    dest.mkdir(parents=True, exist_ok=False)
    repo = Path(source)

    def ignore(directory, names):
        return [name for name in names if name == "__pycache__" or name.endswith(".pyc")]

    shutil.copytree(repo / "castrun", dest / "castrun", ignore=ignore)
    if (repo / "overlay").is_dir():
        def ignore_overlay(directory, names):
            base = ignore(directory, names)
            return base + [n for n in names if n in ("test", "node_modules")]

        shutil.copytree(repo / "overlay", dest / "overlay", ignore=ignore_overlay)
    shutil.copy2(repo / "pyproject.toml", dest / "pyproject.toml")
    monitor = dest / "castrun" / "ui" / "monitor.html"
    payload = {
        "release_id": release_id,
        "git_sha": git_sha,
        "dirty": dirty == "true",
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "source_repo": str(repo.resolve()),
        "monitor_html_bytes": monitor.stat().st_size if monitor.is_file() else 0,
    }
    (dest / "release.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
elif cmd == "prune":
    keep = int(rest[0])
    if keep < 1:
        raise SystemExit("keep must be >= 1")
    ordered = release_rows()
    survivors = {row[-1] for row in ordered[-keep:]}
    active = current_id()
    if active:
        survivors.add(active)
    for row in ordered:
        name = row[-1]
        if name not in survivors:
            shutil.rmtree(releases / name)
elif cmd == "list":
    active = current_id()
    names = [row[-1] for row in release_rows()]
    for name in reversed(names):
        mark = "*" if name == active else " "
        print(f"{mark} {name}")
elif cmd == "previous":
    current = rest[0]
    names = [row[-1] for row in release_rows()]
    if current not in names:
        raise SystemExit(2)
    index = names.index(current)
    if index == 0:
        raise SystemExit(3)
    print(names[index - 1])
else:
    raise SystemExit(f"unknown helper command: {cmd}")
PY
}

has_prod_config() {
  if [[ -f "${HOME_DIR}/config.json" ]]; then
    return 0
  fi
  if [[ ! -d "${HOME_DIR}/configs" ]]; then
    return 1
  fi
  local match
  match="$(find "${HOME_DIR}/configs" -maxdepth 1 -type f -name '*.json' -print -quit || true)"
  if [[ -n "$match" ]]; then
    return 0
  fi
  return 1
}

atomic_switch() {
  local release_id="$1"
  local runtime="${HOME_DIR}/runtime"
  local tmp="${runtime}/.current.$$"
  mkdir -p "$runtime"
  rm -f "$tmp"
  ln -s "releases/${release_id}" "$tmp"
  if [[ "$(uname -s)" == "Darwin" ]]; then
    mv -hf "$tmp" "${runtime}/current"
  else
    mv -Tf "$tmp" "${runtime}/current"
  fi
}

do_release() {
  py_releases live >&2
  if [[ "$SKIP_TESTS" -eq 0 ]]; then
    if [[ ! -x "${REPO_ROOT}/.venv/bin/pytest" ]]; then
      echo "missing ${REPO_ROOT}/.venv/bin/pytest" >&2
      exit 1
    fi
    (cd "$REPO_ROOT" && "${REPO_ROOT}/.venv/bin/pytest")
  fi
  if [[ "$SKIP_UI" -eq 0 ]]; then
    pnpm --dir "${REPO_ROOT}/ui" run build
  fi
  if has_prod_config; then
    py_releases backup
  fi

  local ts sha release_id git_sha dirty
  ts="$(date +%Y%m%d-%H%M%S)"
  sha="$(git -C "$REPO_ROOT" rev-parse --short HEAD 2>/dev/null || echo nogit)"
  git_sha="$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || echo nogit)"
  if [[ -n "$(git -C "$REPO_ROOT" status --porcelain 2>/dev/null || true)" ]]; then
    dirty=true
  else
    dirty=false
  fi
  release_id="$(py_releases next-id "$ts" "$sha")"
  py_releases snapshot "$release_id" "$git_sha" "$dirty" "$REPO_ROOT"
  atomic_switch "$release_id"
  py_releases prune "$KEEP_RELEASES"
  echo "released ${release_id}"
}

write_executable() {
  local path="$1"
  mkdir -p "$(dirname "$path")"
  cat > "$path"
  chmod +x "$path"
}

ensure_runtime_venv() {
  local venv="${HOME_DIR}/runtime/.venv"
  local src="${REPO_ROOT}/.venv/bin/python"
  if [[ -x "${venv}/bin/python" ]]; then
    return 0
  fi
  mkdir -p "${HOME_DIR}/runtime"
  if [[ -x "$src" ]]; then
    "$src" -m venv "$venv"
  else
    python3 -m venv "$venv"
  fi
  if [[ ! -x "$src" ]]; then
    return 0
  fi
  "$src" - "${venv}/bin/python" <<'PY'
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

dest_python = Path(sys.argv[1])
dest_site = Path(
    subprocess.check_output(
        [str(dest_python), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
        text=True,
    ).strip()
)
source_site = Path(sysconfig.get_paths()["purelib"])
skip_prefixes = (
    "pip",
    "setuptools",
    "pkg_resources",
    "_distutils_hack",
    "distutils",
    "easy_install",
    "__editable__",
    "castrun",
    "castrun",
)
for item in source_site.iterdir():
    if item.name.startswith(skip_prefixes) or item.name == "__pycache__":
        continue
    target = dest_site / item.name
    if target.exists() or target.is_symlink():
        continue
    if item.is_dir():
        shutil.copytree(item, target, symlinks=True)
    else:
        shutil.copy2(item, target)
PY
}

write_entrypoints() {
  mkdir -p "$BIN_DIR"
  write_executable "${BIN_DIR}/castrun" <<EOF
#!/usr/bin/env bash
set -euo pipefail
ROOT="${HOME_DIR}/runtime/current"
PYTHON="${HOME_DIR}/runtime/.venv/bin/python"
if [[ ! -x "\$PYTHON" ]]; then
  PYTHON="\$(command -v python3)"
fi
export PYTHONSAFEPATH=1
export PYTHONPATH="\$ROOT\${PYTHONPATH:+:\$PYTHONPATH}"
exec "\$PYTHON" -m castrun.cli "\$@"
EOF
  write_executable "${BIN_DIR}/castrun-dev" <<EOF
#!/usr/bin/env bash
set -euo pipefail
ROOT="${REPO_ROOT}"
PYTHON="${REPO_ROOT}/.venv/bin/python"
if [[ ! -x "\$PYTHON" ]]; then
  PYTHON="\$(command -v python3)"
fi
CASTRUN_DEV_HOME="\${CASTRUN_DEV_HOME:-${DEV_HOME}}"
export CASTRUN_HOME="\${CASTRUN_HOME:-\$CASTRUN_DEV_HOME}"
export PYTHONSAFEPATH=1
export PYTHONPATH="\$ROOT\${PYTHONPATH:+:\$PYTHONPATH}"
exec "\$PYTHON" -m castrun.cli "\$@"
EOF
  if [[ -d "$AGY_PLUGIN_DIR" ]]; then
    write_executable "${AGY_PLUGIN_DIR}/bin/mcp-server" <<EOF
#!/usr/bin/env bash
set -euo pipefail
ROOT="\${CASTRUN_RUNTIME:-${HOME_DIR}/runtime/current}"
PYTHON="${HOME_DIR}/runtime/.venv/bin/python"
if [[ ! -x "\$PYTHON" ]]; then
  PYTHON="\$(command -v python3)"
fi
export PYTHONSAFEPATH=1
export PYTHONPATH="\$ROOT\${PYTHONPATH:+:\$PYTHONPATH}"
HAS_ORIGIN=0
for arg in "\$@"; do
  if [[ "\$arg" == "--origin" || "\$arg" == --origin=* ]]; then
    HAS_ORIGIN=1
    break
  fi
done
if [[ "\$HAS_ORIGIN" -eq 0 ]]; then
  exec "\$PYTHON" -m castrun.mcp_server --origin antigravity "\$@"
fi
exec "\$PYTHON" -m castrun.mcp_server "\$@"
EOF
  fi
}

bootstrap() {
  mkdir -p "${HOME_DIR}/runtime"
  ensure_runtime_venv
  if [[ ! -L "${HOME_DIR}/runtime/current" ]]; then
    do_release
  fi
  write_entrypoints
}

install_ide() {
  local target="$1"
  local installer="${REPO_ROOT}/ide-extension/scripts/install.sh"
  case "$target" in
    antigravity|cursor|codebuddy)
      "$installer" --target "$target"
      ;;
    all)
      local name
      for name in antigravity cursor codebuddy; do
        "$installer" --target "$name"
      done
      ;;
    *)
      echo "unknown ide target: $target" >&2
      exit 2
      ;;
  esac
}

rollback() {
  local requested="${1:-}"
  local runtime="${HOME_DIR}/runtime"
  local link="${runtime}/current"
  if [[ ! -L "$link" ]]; then
    echo "rollback: no current release" >&2
    exit 1
  fi
  local old_id target_id status
  old_id="$(basename "$(readlink "$link")")"
  if [[ -n "$requested" ]]; then
    target_id="$requested"
  else
    set +e
    target_id="$(py_releases previous "$old_id")"
    status=$?
    set -e
    if [[ "$status" -ne 0 || -z "$target_id" ]]; then
      echo "rollback: no previous release" >&2
      exit 1
    fi
  fi
  if [[ ! -d "${runtime}/releases/${target_id}" ]]; then
    echo "rollback: release not found: ${target_id}" >&2
    exit 1
  fi
  atomic_switch "$target_id"
  echo "rollback: ${old_id} -> ${target_id}"
}

SKIP_TESTS=0
SKIP_UI=0
DO_LIST=0
DO_ROLLBACK=0
ROLLBACK_ID=""
DO_BOOTSTRAP=0
INSTALL_IDE=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --skip-tests)
      SKIP_TESTS=1
      shift
      ;;
    --skip-ui)
      SKIP_UI=1
      shift
      ;;
    --list)
      DO_LIST=1
      shift
      ;;
    --bootstrap)
      DO_BOOTSTRAP=1
      shift
      ;;
    --rollback)
      DO_ROLLBACK=1
      if [[ $# -ge 2 && "$2" != --* ]]; then
        ROLLBACK_ID="$2"
        shift 2
      else
        shift
      fi
      ;;
    --install-ide)
      if [[ $# -lt 2 || "$2" == --* ]]; then
        echo "missing value for --install-ide" >&2
        exit 2
      fi
      INSTALL_IDE="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "unknown arg: $1" >&2
      exit 2
      ;;
  esac
done

if [[ "$DO_LIST" -eq 1 ]]; then
  py_releases list
  exit 0
fi
if [[ "$DO_ROLLBACK" -eq 1 ]]; then
  rollback "$ROLLBACK_ID"
  exit 0
fi
if [[ "$DO_BOOTSTRAP" -eq 1 ]]; then
  bootstrap
fi
if [[ -n "$INSTALL_IDE" ]]; then
  install_ide "$INSTALL_IDE"
fi
if [[ "$DO_BOOTSTRAP" -eq 0 && -z "$INSTALL_IDE" ]]; then
  do_release
fi
