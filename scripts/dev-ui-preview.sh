#!/usr/bin/env bash
# Build (unless --no-build) and serve the baked monitor page locally.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
PORT="${PORT:-18765}"
DEV_HOME="${CASTRUN_DEV_HOME:-${HOME}/.castrun-dev}"
NO_BUILD=0
CHECK_ONLY=0

if [[ -x "${REPO_ROOT}/.venv/bin/python" ]]; then
  PY="${REPO_ROOT}/.venv/bin/python"
else
  PY="$(command -v python3)"
fi

usage() {
  cat <<EOF
Usage: scripts/dev-ui-preview.sh [--no-build] [--check-only]

Serves castrun/ui/monitor.html on 127.0.0.1:\${PORT:-18765}.
--check-only prints the preview URLs and exits without listening.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-build)
      NO_BUILD=1
      shift
      ;;
    --check-only)
      CHECK_ONLY=1
      shift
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

if [[ "$NO_BUILD" -eq 0 ]]; then
  pnpm --dir "${REPO_ROOT}/ui" run build
fi

HTML="${REPO_ROOT}/castrun/ui/monitor.html"
if [[ ! -f "$HTML" ]]; then
  echo "monitor.html not found: ${HTML}" >&2
  exit 1
fi
if [[ ! -s "$HTML" ]]; then
  echo "monitor.html is empty: ${HTML}" >&2
  exit 1
fi

echo "preview: http://127.0.0.1:${PORT}/monitor.html"
echo "file: file://${HTML}"
echo "monitor: ${HTML}"
echo "home: ${DEV_HOME}"

if [[ "$CHECK_ONLY" -eq 1 ]]; then
  exit 0
fi

exec "$PY" - "$HTML" "$PORT" <<'PY'
import http.server
import sys
from pathlib import Path

html = Path(sys.argv[1]).resolve()
port = int(sys.argv[2])


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(html.parent), **kwargs)


server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
print(f"serving {html} on http://127.0.0.1:{port}/monitor.html", flush=True)
server.serve_forever()
PY
