#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
CANDIDATE_REPO="$(cd "${PLUGIN_DIR}/.." && pwd)"

if [[ -n "${CASTRUN_REPO:-}" ]]; then
  REPO_ROOT="${CASTRUN_REPO}"
elif [[ -d "${CANDIDATE_REPO}/castrun" ]]; then
  REPO_ROOT="${CANDIDATE_REPO}"
else
  echo "Error: could not locate castrun repository root. Set CASTRUN_REPO=/path/to/castrun." >&2
  exit 1
fi

FORCE_INIT=0
VALIDATE_ONLY=0

usage() {
  cat <<'EOF'
Usage: install.sh [options]

Initialize CodeBuddy origin config, validate the plugin package, and install it via `codebuddy plugin add`.

Options:
  --force          Overwrite ~/.castrun/configs/codebuddy.json if it already exists
  --validate-only  Initialize config and run `codebuddy plugin validate` without calling `codebuddy plugin add`
  -h, --help       Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --force)
      FORCE_INIT=1
      shift
      ;;
    --validate-only)
      VALIDATE_ONLY=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Error: unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if command -v castrun >/dev/null 2>&1; then
  DISPATCH_CMD=(castrun)
elif [[ -x "${REPO_ROOT}/.venv/bin/python" ]]; then
  export PYTHONPATH="${REPO_ROOT}${PYTHONPATH:+:$PYTHONPATH}"
  DISPATCH_CMD=("${REPO_ROOT}/.venv/bin/python" -m castrun.cli)
elif command -v python3 >/dev/null 2>&1; then
  export PYTHONPATH="${REPO_ROOT}${PYTHONPATH:+:$PYTHONPATH}"
  DISPATCH_CMD=(python3 -m castrun.cli)
else
  echo "Error: neither castrun nor python3 was found." >&2
  exit 1
fi

INIT_ARGS=(init --origin codebuddy)
if [[ "${FORCE_INIT}" -eq 1 ]]; then
  INIT_ARGS+=(--force)
fi

echo "[1/3] Initializing CodeBuddy origin config..."
"${DISPATCH_CMD[@]}" "${INIT_ARGS[@]}"

if ! command -v codebuddy >/dev/null 2>&1; then
  echo "Error: codebuddy CLI not found in PATH." >&2
  exit 1
fi

echo "[2/3] Validating plugin package: ${PLUGIN_DIR}"
codebuddy plugin validate "${PLUGIN_DIR}"

if [[ "${VALIDATE_ONLY}" -eq 1 ]]; then
  echo "[3/3] --validate-only enabled; skipping 'codebuddy plugin add'."
  exit 0
fi

echo "[3/3] Installing plugin into CodeBuddy: ${PLUGIN_DIR}"
codebuddy plugin add "${PLUGIN_DIR}"
