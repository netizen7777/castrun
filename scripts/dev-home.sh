#!/usr/bin/env bash
# Sync, inspect, or reset the dev home without modifying the prod home.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
PROD_HOME="${CASTRUN_PROD_HOME:-${HOME}/.castrun}"
DEV_HOME="${CASTRUN_DEV_HOME:-${HOME}/.castrun-dev}"

if [[ -x "${REPO_ROOT}/.venv/bin/python" ]]; then
  PY="${REPO_ROOT}/.venv/bin/python"
else
  PY="$(command -v python3)"
fi

usage() {
  cat <<EOF
Usage: scripts/dev-home.sh <sync|status|reset> [options]

  sync [--with-sample-runs N]   copy config.json and configs/*.json to the dev home
  status                        print prod and dev home summary
  reset --yes                   delete the dev home and recreate it empty
EOF
}

count_json() {
  local dir="$1"
  if [[ ! -d "$dir" ]]; then
    echo 0
    return
  fi
  find "$dir" -maxdepth 1 -type f -name '*.json' | wc -l | tr -d ' '
}

count_manifests() {
  local dir="$1"
  if [[ ! -d "$dir" ]]; then
    echo 0
    return
  fi
  find "$dir" -type f -name 'manifest.json' | wc -l | tr -d ' '
}

print_status() {
  local label="$1"
  local path="$2"
  local config="no"
  if [[ -f "${path}/config.json" ]]; then
    config="yes"
  fi
  echo "${label}: ${path} config=${config} configs=$(count_json "${path}/configs") runs=$(count_manifests "${path}/runs")"
}

sync_home() {
  local sample_runs="${1:-}"
  PROD_HOME="$PROD_HOME" DEV_HOME="$DEV_HOME" SAMPLE_RUNS="$sample_runs" "$PY" - <<'PY'
import os
import shutil
from pathlib import Path

prod = Path(os.environ["PROD_HOME"])
dev = Path(os.environ["DEV_HOME"])
raw_count = os.environ.get("SAMPLE_RUNS", "")
dev.mkdir(parents=True, exist_ok=True)

config = prod / "config.json"
if config.is_file():
    shutil.copy2(config, dev / "config.json")

configs = prod / "configs"
if configs.is_dir():
    target = dev / "configs"
    target.mkdir(parents=True, exist_ok=True)
    for path in sorted(configs.glob("*.json")):
        if path.is_file():
            shutil.copy2(path, target / path.name)

if not raw_count:
    raise SystemExit(0)
count = int(raw_count)
runs = prod / "runs"
if count <= 0 or not runs.is_dir():
    raise SystemExit(0)

manifests = [path for path in runs.rglob("manifest.json") if path.is_file()]
manifests.sort(key=lambda path: (path.stat().st_mtime, path.as_posix()), reverse=True)
copied = set()
taken = 0
for manifest in manifests:
    run_dir = manifest.parent
    if run_dir in copied:
        continue
    rel = run_dir.relative_to(prod)
    dest = dev / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(run_dir, dest)
    copied.add(run_dir)
    taken += 1
    if taken >= count:
        break
PY
  echo "synced ${PROD_HOME} -> ${DEV_HOME}"
}

reset_home() {
  if [[ "${1:-}" != "--yes" ]]; then
    echo "reset requires --yes" >&2
    exit 2
  fi
  if [[ -z "$DEV_HOME" || "$DEV_HOME" == "/" || "$DEV_HOME" == "$HOME" || "$DEV_HOME" == "$PROD_HOME" ]]; then
    echo "refusing to reset ${DEV_HOME}" >&2
    exit 2
  fi
  rm -rf -- "$DEV_HOME"
  mkdir -p "$DEV_HOME"
  echo "reset ${DEV_HOME}"
}

command_name="${1:-}"
if [[ -z "$command_name" ]]; then
  usage >&2
  exit 2
fi
shift

case "$command_name" in
  sync)
    sample=""
    while [[ $# -gt 0 ]]; do
      case "$1" in
        --with-sample-runs)
          if [[ $# -lt 2 || ! "$2" =~ ^[0-9]+$ ]]; then
            echo "sync --with-sample-runs requires an integer" >&2
            exit 2
          fi
          sample="$2"
          shift 2
          ;;
        *)
          echo "unknown arg: $1" >&2
          exit 2
          ;;
      esac
    done
    sync_home "$sample"
    ;;
  status)
    if [[ $# -gt 0 ]]; then
      echo "unknown arg: $1" >&2
      exit 2
    fi
    print_status prod "$PROD_HOME"
    print_status dev "$DEV_HOME"
    ;;
  reset)
    reset_home "${1:-}"
    ;;
  -h|--help)
    usage
    ;;
  *)
    echo "unknown command: $command_name" >&2
    exit 2
    ;;
esac
