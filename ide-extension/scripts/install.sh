#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
EXT="$ROOT/ide-extension"
TARGET="antigravity"
PACKAGE_ONLY=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --package-only)
      PACKAGE_ONLY=1
      shift
      ;;
    --target)
      if [[ $# -lt 2 ]]; then
        echo "missing value for --target" >&2
        exit 2
      fi
      TARGET="$2"
      shift 2
      ;;
    *)
      echo "unknown arg: $1" >&2
      exit 2
      ;;
  esac
done

pnpm --dir "$ROOT/ui" run build
node "$EXT/scripts/build-ext.mjs"

EXT_VERSION="$(node -e 'const pkg = require(process.argv[1]); process.stdout.write(String(pkg.version || "").trim());' "$EXT/package.json")"
if [[ -z "$EXT_VERSION" ]]; then
  echo "failed to read version from $EXT/package.json" >&2
  exit 1
fi
VSIX="$EXT/castrun-ide-${EXT_VERSION}.vsix"
if command -v vsce >/dev/null 2>&1; then
  VSCE=(vsce)
else
  VSCE=(npx --yes @vscode/vsce)
fi

# Bundle root legal notices into the packaged VSIX and clean up temporary copies on exit
STAGED_LEGAL_FILES=(LICENSE NOTICE THIRD_PARTY_NOTICES.md)
cleanup_legal_files() {
  for fname in "${STAGED_LEGAL_FILES[@]}"; do
    rm -f "$EXT/$fname"
  done
}
trap cleanup_legal_files EXIT

for fname in "${STAGED_LEGAL_FILES[@]}"; do
  if [[ ! -f "$ROOT/$fname" ]]; then
    echo "missing required legal notice file: $ROOT/$fname" >&2
    exit 1
  fi
  cp "$ROOT/$fname" "$EXT/$fname"
done

(
  cd "$EXT"
  "${VSCE[@]}" package --no-dependencies --allow-missing-repository
)

if [[ ! -f "$VSIX" ]]; then
  echo "vsix was not created: $VSIX" >&2
  exit 1
fi
echo "Packaged $VSIX"

if [[ "$PACKAGE_ONLY" == 1 ]]; then
  exit 0
fi

resolve_codebuddy_cli() {
  local candidate=""
  if candidate="$(command -v codebuddy-ide 2>/dev/null || true)" && [[ -n "$candidate" && -x "$candidate" ]]; then
    echo "$candidate"
    return 0
  fi
  for candidate in \
    "/Applications/CodeBuddy CN.app/Contents/Resources/app/bin/code" \
    "/Applications/WorkBuddy Code CN.app/Contents/Resources/app/bin/code" \
    "/Applications/CodeBuddy CN.app/Contents/Resources/app/bin/codebuddy" \
    "/Applications/CodeBuddy.app/Contents/Resources/app/bin/codebuddy" \
    "/Applications/CodeBuddy.app/Contents/Resources/app/bin/code" \
    "/Applications/CodeBuddy IDE.app/Contents/Resources/app/bin/codebuddy" \
    "/Applications/CodeBuddy IDE.app/Contents/Resources/app/bin/code"
  do
    if [[ -x "$candidate" ]]; then
      echo "$candidate"
      return 0
    fi
  done
  if candidate="$(command -v codebuddy 2>/dev/null || true)" && [[ -n "$candidate" && -x "$candidate" ]]; then
    if "$candidate" --help </dev/null 2>&1 | grep -q -- '--install-extension'; then
      echo "$candidate"
      return 0
    fi
  fi
  return 1
}

case "$TARGET" in
  antigravity)
    CLI="/Applications/Antigravity IDE.app/Contents/Resources/app/bin/antigravity-ide"
    ;;
  cursor)
    CLI="$(command -v cursor || true)"
    ;;
  code)
    CLI="$(command -v code || true)"
    ;;
  codebuddy)
    CLI="$(resolve_codebuddy_cli || true)"
    if [[ -z "$CLI" || ! -x "$CLI" ]]; then
      echo "未找到可用的 CodeBuddy IDE CLI（已探测 codebuddy-ide、/Applications/CodeBuddy.app/.../bin/codebuddy、/Applications/CodeBuddy IDE.app/.../bin/codebuddy 及支持 --install-extension 的 codebuddy）。" >&2
      echo "请手动在 CodeBuddy IDE 中通过「Install from VSIX」安装以下文件：" >&2
      echo "  $VSIX" >&2
      exit 1
    fi
    ;;
  *)
    echo "unknown target: $TARGET" >&2
    exit 2
    ;;
esac

if [[ -z "$CLI" || ! -x "$CLI" ]]; then
  echo "IDE CLI not found for target $TARGET" >&2
  exit 1
fi

EXT_META="$(node -e 'const pkg = require(process.argv[1]); process.stdout.write(`${String(pkg.publisher || "").trim()}.${String(pkg.name || "").trim()}`);' "$EXT/package.json")"
EXT_NAME="$(node -e 'const pkg = require(process.argv[1]); process.stdout.write(String(pkg.name || "").trim());' "$EXT/package.json")"
if [[ -n "$EXT_META" && -n "$EXT_NAME" ]]; then
  EXT_META_LOWER="$(printf '%s' "$EXT_META" | tr '[:upper:]' '[:lower:]')"
  EXT_SUFFIX_LOWER=".$(printf '%s' "$EXT_NAME" | tr '[:upper:]' '[:lower:]')"
  while IFS= read -r installed_id; do
    clean_id="$(printf '%s' "$installed_id" | tr -d '\r' | xargs)"
    [[ -z "$clean_id" ]] && continue
    clean_lower="$(printf '%s' "$clean_id" | tr '[:upper:]' '[:lower:]')"
    if [[ "$clean_lower" == *"$EXT_SUFFIX_LOWER" && "$clean_lower" != "$EXT_META_LOWER" ]]; then
      echo "Removing legacy duplicate extension: $clean_id"
      "$CLI" --uninstall-extension "$clean_id" >/dev/null 2>&1 || true
    fi
  done < <("$CLI" --list-extensions 2>/dev/null || true)
fi

"$CLI" --install-extension "$VSIX" --force
