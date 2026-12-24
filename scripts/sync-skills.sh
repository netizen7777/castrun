#!/usr/bin/env bash
# Sync skills/castrun to <home>/.agents/skills/castrun and link client skill dirs.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
SOURCE_DIR="${REPO_ROOT}/skills/castrun"

DEFAULT_CLIENTS="antigravity,cursor,claude,codex,codebuddy"
TARGET_HOME="${HOME}"
CLIENTS_RAW="${DEFAULT_CLIENTS}"
CLIENTS_EXPLICIT=0
DRY_RUN=0

usage() {
  cat <<EOF
Usage: scripts/sync-skills.sh [options]

Options:
  --home <dir>       Target home directory (default: \$HOME)
  --clients <csv>    Comma-separated clients (default: ${DEFAULT_CLIENTS})
  --dry-run          Show planned operations without modifying the filesystem
  -h, --help         Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --home)
      if [[ $# -lt 2 || -z "${2:-}" ]]; then
        echo "错误: --home 需要目录参数" >&2
        exit 2
      fi
      TARGET_HOME="$2"
      shift 2
      ;;
    --home=*)
      TARGET_HOME="${1#*=}"
      if [[ -z "$TARGET_HOME" ]]; then
        echo "错误: --home 不能为空" >&2
        exit 2
      fi
      shift
      ;;
    --clients)
      if [[ $# -lt 2 || -z "${2:-}" ]]; then
        echo "错误: --clients 需要逗号分隔列表" >&2
        exit 2
      fi
      CLIENTS_RAW="$2"
      CLIENTS_EXPLICIT=1
      shift 2
      ;;
    --clients=*)
      CLIENTS_RAW="${1#*=}"
      if [[ -z "$CLIENTS_RAW" ]]; then
        echo "错误: --clients 不能为空" >&2
        exit 2
      fi
      CLIENTS_EXPLICIT=1
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "错误: 未知参数 $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ ! -d "$SOURCE_DIR" ]]; then
  echo "错误: 未找到真源目录 ${SOURCE_DIR}" >&2
  exit 1
fi

TARGET_HOME="${TARGET_HOME%/}"
if [[ -z "$TARGET_HOME" ]]; then
  TARGET_HOME="/"
fi
if [[ -d "$TARGET_HOME" ]]; then
  TARGET_HOME="$(cd "$TARGET_HOME" && pwd)"
fi

CANONICAL_DIR="${TARGET_HOME}/.agents/skills/castrun"

parse_clients() {
  local csv="$1"
  local item
  IFS=',' read -r -a raw_items <<< "$csv"
  CLIENTS=()
  for item in "${raw_items[@]}"; do
    item="${item//[[:space:]]/}"
    [[ -z "$item" ]] && continue
    case "$item" in
      antigravity|cursor|claude|codex|codebuddy)
        CLIENTS+=("$item")
        ;;
      *)
        echo "错误: 不支持的客户端 '${item}'（支持: antigravity, cursor, claude, codex, codebuddy）" >&2
        exit 2
        ;;
    esac
  done
  if [[ ${#CLIENTS[@]} -eq 0 ]]; then
    echo "错误: --clients 未包含有效客户端" >&2
    exit 2
  fi
}

parse_clients "$CLIENTS_RAW"

sync_canonical() {
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[dry-run] sync ${SOURCE_DIR} -> ${CANONICAL_DIR}"
    return 0
  fi

  mkdir -p "$(dirname "$CANONICAL_DIR")"
  if [[ -L "$CANONICAL_DIR" ]]; then
    rm -f "$CANONICAL_DIR"
  fi
  if command -v rsync >/dev/null 2>&1; then
    mkdir -p "$CANONICAL_DIR"
    rsync -a --delete "${SOURCE_DIR}/" "${CANONICAL_DIR}/"
  else
    rm -rf -- "$CANONICAL_DIR"
    cp -R "$SOURCE_DIR" "$CANONICAL_DIR"
  fi
  echo "[sync] ${SOURCE_DIR} -> ${CANONICAL_DIR}"
}

link_client() {
  local client="$1"
  local target="$2"
  local parent_dir
  parent_dir="$(dirname "$target")"

  if [[ -d "$parent_dir" ]]; then
    local real_parent canonical_parent real_canonical_parent
    real_parent="$(cd "$parent_dir" && pwd -P)"
    canonical_parent="$(dirname "$CANONICAL_DIR")"
    if [[ -d "$canonical_parent" ]]; then
      real_canonical_parent="$(cd "$canonical_parent" && pwd -P)"
    elif [[ -d "$TARGET_HOME" ]]; then
      real_canonical_parent="$(cd "$TARGET_HOME" && pwd -P)/.agents/skills"
    else
      real_canonical_parent="$canonical_parent"
    fi
    if [[ "${real_parent}/$(basename "$target")" == "${real_canonical_parent}/$(basename "$CANONICAL_DIR")" ]]; then
      echo "[ok] ${client}: ${target} already resolves to ${CANONICAL_DIR} via parent symlink"
      return 0
    fi
  fi

  if [[ -L "$target" ]]; then
    local current_link
    current_link="$(readlink "$target")"
    if [[ "$current_link" == "$CANONICAL_DIR" ]]; then
      echo "[ok] ${client}: ${target} -> ${CANONICAL_DIR}"
      return 0
    fi
    if [[ "$DRY_RUN" -eq 1 ]]; then
      echo "[dry-run] relink ${client}: ${target} -> ${CANONICAL_DIR} (was ${current_link})"
      return 0
    fi
    rm -f "$target"
    ln -s "$CANONICAL_DIR" "$target"
    echo "[relink] ${client}: ${target} -> ${CANONICAL_DIR}"
    return 0
  fi

  if [[ -e "$target" ]]; then
    local ts bak idx
    ts="$(date +%Y%m%d%H%M%S)"
    bak="${target}.bak.${ts}"
    idx=1
    while [[ -e "$bak" || -L "$bak" ]]; do
      bak="${target}.bak.${ts}.${idx}"
      idx=$((idx + 1))
    done
    if [[ "$DRY_RUN" -eq 1 ]]; then
      echo "[dry-run] backup ${client}: ${target} -> ${bak}"
      echo "[dry-run] link ${client}: ${target} -> ${CANONICAL_DIR}"
      return 0
    fi
    mv "$target" "$bak"
    mkdir -p "$parent_dir"
    ln -s "$CANONICAL_DIR" "$target"
    echo "[backup] ${client}: ${target} -> ${bak}"
    echo "[link] ${client}: ${target} -> ${CANONICAL_DIR}"
    return 0
  fi

  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[dry-run] link ${client}: ${target} -> ${CANONICAL_DIR}"
    return 0
  fi
  mkdir -p "$parent_dir"
  ln -s "$CANONICAL_DIR" "$target"
  echo "[link] ${client}: ${target} -> ${CANONICAL_DIR}"
}

sync_canonical

for client in "${CLIENTS[@]}"; do
  case "$client" in
    antigravity)
      plugin_dir="${TARGET_HOME}/.gemini/config/plugins/castrun"
      if [[ "$CLIENTS_EXPLICIT" -eq 0 && ! -d "$plugin_dir" ]]; then
        echo "[skip] antigravity: ${plugin_dir} 不存在（传入 --clients antigravity 可显式创建）"
        continue
      fi
      link_client "$client" "${plugin_dir}/skills/castrun"
      ;;
    cursor)
      link_client "$client" "${TARGET_HOME}/.cursor/skills/castrun"
      ;;
    claude)
      link_client "$client" "${TARGET_HOME}/.claude/skills/castrun"
      ;;
    codex)
      link_client "$client" "${TARGET_HOME}/.codex/skills/castrun"
      ;;
    codebuddy)
      link_client "$client" "${TARGET_HOME}/.codebuddy/skills/castrun"
      ;;
  esac
done
