#!/usr/bin/env bash
set -euo pipefail

DEFAULT_REPO="netizen7777/castrun"

VERSION=""
ARCHIVE=""
RELEASE_BASE_URL="${CASTRUN_RELEASE_BASE_URL:-}"
REPO="${CASTRUN_REPO:-$DEFAULT_REPO}"
CORE_ONLY=0
PIP_INDEX=""
HOME_DIR=""
BIN_DIR=""
NON_INTERACTIVE=0
YES=0
RUN_INIT=0
SYNC_SKILLS_SET=0
SYNC_SKILLS_VAL=""
INSTALL_IDE=""
NO_MODIFY_PATH=0
AS_JSON=0
SHOW_HELP=0
LANG_EXPLICIT=0
INSTALL_LANG="en"

TMP_DIR=""

cleanup() {
  if [[ -n "${TMP_DIR:-}" && -d "$TMP_DIR" ]]; then
    rm -rf "$TMP_DIR"
  fi
}
trap cleanup EXIT INT TERM

trim_ws() {
  local s="$1"
  s="${s#"${s%%[![:space:]]*}"}"
  s="${s%"${s##*[![:space:]]}"}"
  printf '%s' "$s"
}

normalize_lang_strict() {
  local raw
  raw="$(trim_ws "${1:-}")"
  if [[ -z "$raw" ]]; then
    return 1
  fi
  local lower
  lower="$(printf '%s' "$raw" | LC_ALL=C tr '[:upper:]' '[:lower:]' | tr '_' '-')"
  case "$lower" in
    zh|zh-*)
      printf 'zh-CN'
      return 0
      ;;
    en|en-*)
      printf 'en'
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}

detect_lang() {
  local val=""
  local norm=""

  if [[ -n "${CASTRUN_LANG:-}" ]]; then
    val="$(trim_ws "${CASTRUN_LANG}")"
    if [[ -n "$val" ]]; then
      if norm="$(normalize_lang_strict "$val")"; then
        printf '%s' "$norm"
        return 0
      fi
    fi
  fi

  local var=""
  for var in LC_ALL LC_MESSAGES LANG; do
    val="${!var:-}"
    val="$(trim_ws "$val")"
    if [[ -n "$val" ]]; then
      if norm="$(normalize_lang_strict "$val")" && [[ "$norm" == "zh-CN" ]]; then
        printf 'zh-CN'
      else
        printf 'en'
      fi
      return 0
    fi
  done

  printf 'en'
}

prescan_lang() {
  local prev=""
  local arg=""
  local norm=""
  for arg in "$@"; do
    if [[ "$prev" == "--lang" ]]; then
      if norm="$(normalize_lang_strict "$arg")"; then
        INSTALL_LANG="$norm"
      fi
      prev=""
      continue
    fi
    case "$arg" in
      --lang)
        prev="--lang"
        ;;
      --lang=*)
        if norm="$(normalize_lang_strict "${arg#*=}")"; then
          INSTALL_LANG="$norm"
        fi
        ;;
    esac
  done
}

# POSIX / Bash 3.2 compatible message table (no bash 4+ associative arrays).
t() {
  local key="$1"
  case "$INSTALL_LANG" in
    zh-CN)
      case "$key" in
        err.prefix) printf '%s' '错误' ;;
        err.missing_value) printf '%s' '参数 %s 缺少取值。' ;;
        err.unknown_option) printf '%s' '未知参数: %s' ;;
        err.invalid_lang) printf '%s' '不支持的语言: %s（可选: zh-CN、en）' ;;
        err.python_env_missing) printf '%s' 'CASTRUN_PYTHON 指向的解释器不存在或不可执行: %s' ;;
        err.python_env_old) printf '%s' 'CASTRUN_PYTHON 版本低于 3.11: %s' ;;
        err.python_not_found) printf '%s' '未找到 Python >= 3.11。请先安装 Python 3.11+（例如 macOS: brew install python@3.12；Linux: apt/dnf 安装 python3.12），或设置 CASTRUN_PYTHON。' ;;
        err.no_downloader) printf '%s' '未找到 curl 或 wget，无法在线下载发布包。' ;;
        err.resolve_latest_mirror) printf '%s' '无法从发布源解析最新版本: %s' ;;
        err.resolve_latest_repo) printf '%s' '无法解析最新版本（仓库: %s），请检查网络或显式指定 --version。' ;;
        err.no_sha_tool) printf '%s' '系统缺少 sha256sum 或 shasum，无法执行强制 SHA256 校验。' ;;
        err.extracted_root_missing) printf '%s' '解包后未找到 castrun/__init__.py: %s' ;;
        err.unsupported_archive) printf '%s' '不支持的压缩包格式: %s' ;;
        err.archive_not_found) printf '%s' '指定的压缩包不存在: %s' ;;
        err.download_archive_failed) printf '%s' '下载发布包失败: %s' ;;
        err.download_sums_failed) printf '%s' '下载校验文件失败: %s/SHA256SUMS.txt' ;;
        err.sums_missing_entry) printf '%s' 'SHA256SUMS.txt 缺少 %s 的校验摘要' ;;
        err.sha_mismatch) printf '%s' 'SHA256 校验失败 (%s): 期望 %s，实际 %s' ;;
        progress.local_source) printf '%s' '检测到本地源码目录: %s' ;;
        progress.local_archive) printf '%s' '正在从本地压缩包解压: %s' ;;
        progress.resolving_latest) printf '%s' '正在解析最新版本...' ;;
        progress.downloading) printf '%s' '正在下载发布包: %s' ;;
        progress.verifying_sha) printf '%s' '正在执行 SHA256 校验: %s' ;;
        progress.sha_ok) printf '%s' 'SHA256 校验通过: %s' ;;
        progress.extracting) printf '%s' '正在解压发布包...' ;;
        progress.invoking_installer) printf '%s' '正在启动 CastRun 安装引擎 (Python: %s)...' ;;
        summary.done) printf '%s' 'CastRun 安装流程已完成。' ;;
        summary.failed) printf '%s' 'CastRun 安装流程失败（退出码: %s）。' ;;
        *) printf '%s' "$key" ;;
      esac
      ;;
    *)
      case "$key" in
        err.prefix) printf '%s' 'Error' ;;
        err.missing_value) printf '%s' 'Option %s requires a value.' ;;
        err.unknown_option) printf '%s' 'Unknown option: %s' ;;
        err.invalid_lang) printf '%s' 'Unsupported language: %s (expected: zh-CN, en)' ;;
        err.python_env_missing) printf '%s' 'CASTRUN_PYTHON points to a missing or non-executable interpreter: %s' ;;
        err.python_env_old) printf '%s' 'CASTRUN_PYTHON is older than 3.11: %s' ;;
        err.python_not_found) printf '%s' 'Python >= 3.11 not found. Install Python 3.11+ (e.g. macOS: brew install python@3.12; Linux: install python3.12 via apt/dnf), or set CASTRUN_PYTHON.' ;;
        err.no_downloader) printf '%s' 'Neither curl nor wget was found; cannot download release archives.' ;;
        err.resolve_latest_mirror) printf '%s' 'Failed to resolve latest version from mirror: %s' ;;
        err.resolve_latest_repo) printf '%s' 'Failed to resolve latest version (repo: %s). Check your network or pass --version explicitly.' ;;
        err.no_sha_tool) printf '%s' 'Neither sha256sum nor shasum was found; cannot perform mandatory SHA256 verification.' ;;
        err.extracted_root_missing) printf '%s' 'Could not find castrun/__init__.py after extraction: %s' ;;
        err.unsupported_archive) printf '%s' 'Unsupported archive format: %s' ;;
        err.archive_not_found) printf '%s' 'Archive not found: %s' ;;
        err.download_archive_failed) printf '%s' 'Failed to download release archive: %s' ;;
        err.download_sums_failed) printf '%s' 'Failed to download checksum file: %s/SHA256SUMS.txt' ;;
        err.sums_missing_entry) printf '%s' 'SHA256SUMS.txt does not contain a checksum for %s' ;;
        err.sha_mismatch) printf '%s' 'SHA256 verification failed (%s): expected %s, got %s' ;;
        progress.local_source) printf '%s' 'Using local source directory: %s' ;;
        progress.local_archive) printf '%s' 'Extracting local archive: %s' ;;
        progress.resolving_latest) printf '%s' 'Resolving latest version...' ;;
        progress.downloading) printf '%s' 'Downloading release archive: %s' ;;
        progress.verifying_sha) printf '%s' 'Verifying SHA256 checksum: %s' ;;
        progress.sha_ok) printf '%s' 'SHA256 checksum verified: %s' ;;
        progress.extracting) printf '%s' 'Extracting release archive...' ;;
        progress.invoking_installer) printf '%s' 'Starting CastRun installer engine (Python: %s)...' ;;
        summary.done) printf '%s' 'CastRun installation completed.' ;;
        summary.failed) printf '%s' 'CastRun installation failed (exit code: %s).' ;;
        *) printf '%s' "$key" ;;
      esac
      ;;
  esac
}

log_info() {
  local key="$1"
  shift
  if [[ "$AS_JSON" -eq 0 ]]; then
    local fmt
    fmt="$(t "$key")"
    # shellcheck disable=SC2059
    printf "${fmt}\n" "$@" >&2
  fi
}

err_exit() {
  local code="$1"
  local key="$2"
  shift 2
  local fmt
  fmt="$(t "$key")"
  local msg
  # shellcheck disable=SC2059
  msg="$(printf "$fmt" "$@")"
  printf '%s: %s\n' "$(t err.prefix)" "$msg" >&2
  exit "$code"
}

die() {
  local key="$1"
  shift
  err_exit 1 "$key" "$@"
}

usage() {
  if [[ "$INSTALL_LANG" == "zh-CN" ]]; then
    cat <<'EOF'
用法: install.sh [选项]

CastRun 跨平台免编译安装脚本（macOS / Linux）

选项:
  --version <tag>            安装指定版本/tag（默认: latest；脚本同目录存在源码且未传本参数时直接本地安装）
  --archive <file>           从本地发布压缩包 (.tar.gz / .zip) 离线安装
  --release-base-url <url>   自定义发布源镜像基地址（也可用环境变量 CASTRUN_RELEASE_BASE_URL）
  --repo <owner/repo>        GitHub 仓库地址（默认: netizen7777/castrun）
  --core-only                仅核心纯标准库模式（不联网安装 MCP/Console 可选依赖）
  --pip-index <url>          指定 pip / uv 镜像源 URL
  --home <dir>               指定安装主目录（默认: ~/.castrun）
  --bin-dir <dir>            指定 CLI 入口安装目录（默认: ~/.local/bin）
  --non-interactive          禁用交互式引导提问
  --yes, -y                  静默确认并跳过交互式引导
  --init                     安装后初始化默认 config.json
  --sync-skills [csv]        安装后同步 castrun Skill（可选逗号分隔客户端列表）
  --install-ide <target>     安装 IDE 扩展（antigravity|cursor|code|codebuddy|all）
  --no-modify-path           跳过修改 PATH（主要兼容跨平台参数）
  --lang <zh-CN|en>          设置安装脚本界面语言（也可用环境变量 CASTRUN_LANG）
  --json                     以 JSON 输出安装结果
  -h, --help                 显示此帮助信息
EOF
  else
    cat <<'EOF'
Usage: install.sh [options]

CastRun cross-platform standalone installer (macOS / Linux)

Options:
  --version <tag>            Install a specific version/tag (default: latest; installs from local source if present beside this script and omitted)
  --archive <file>           Install offline from a local release archive (.tar.gz / .zip)
  --release-base-url <url>   Custom release mirror base URL (or set CASTRUN_RELEASE_BASE_URL)
  --repo <owner/repo>        GitHub repository (default: netizen7777/castrun)
  --core-only                Core stdlib-only mode (skip optional MCP/Console dependencies)
  --pip-index <url>          Custom pip / uv index URL
  --home <dir>               Install home directory (default: ~/.castrun)
  --bin-dir <dir>            CLI entrypoint directory (default: ~/.local/bin)
  --non-interactive          Disable interactive onboarding prompts
  --yes, -y                  Assume yes and skip interactive prompts
  --init                     Initialize default config.json after install
  --sync-skills [csv]        Sync castrun Skill after install (optional comma-separated client list)
  --install-ide <target>     Install IDE extension (antigravity|cursor|code|codebuddy|all)
  --no-modify-path           Skip modifying PATH (for cross-platform compatibility)
  --lang <zh-CN|en>          Set installer UI language (or set CASTRUN_LANG)
  --json                     Output installation result as JSON
  -h, --help                 Show this help message
EOF
  fi
}

require_value() {
  local opt="$1"
  local remaining="$2"
  if [[ "$remaining" -lt 2 ]]; then
    err_exit 2 err.missing_value "$opt"
  fi
}

set_lang_option() {
  local raw="$1"
  local norm=""
  if ! norm="$(normalize_lang_strict "$raw")"; then
    err_exit 2 err.invalid_lang "$raw"
  fi
  INSTALL_LANG="$norm"
  LANG_EXPLICIT=1
}

INSTALL_LANG="$(detect_lang)"
prescan_lang "$@"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --version)
      require_value "$1" "$#"
      VERSION="$2"
      shift 2
      ;;
    --version=*)
      VERSION="${1#*=}"
      shift
      ;;
    --archive)
      require_value "$1" "$#"
      ARCHIVE="$2"
      shift 2
      ;;
    --archive=*)
      ARCHIVE="${1#*=}"
      shift
      ;;
    --release-base-url)
      require_value "$1" "$#"
      RELEASE_BASE_URL="$2"
      shift 2
      ;;
    --release-base-url=*)
      RELEASE_BASE_URL="${1#*=}"
      shift
      ;;
    --repo)
      require_value "$1" "$#"
      REPO="$2"
      shift 2
      ;;
    --repo=*)
      REPO="${1#*=}"
      shift
      ;;
    --core-only)
      CORE_ONLY=1
      shift
      ;;
    --pip-index)
      require_value "$1" "$#"
      PIP_INDEX="$2"
      shift 2
      ;;
    --pip-index=*)
      PIP_INDEX="${1#*=}"
      shift
      ;;
    --home)
      require_value "$1" "$#"
      HOME_DIR="$2"
      shift 2
      ;;
    --home=*)
      HOME_DIR="${1#*=}"
      shift
      ;;
    --bin-dir)
      require_value "$1" "$#"
      BIN_DIR="$2"
      shift 2
      ;;
    --bin-dir=*)
      BIN_DIR="${1#*=}"
      shift
      ;;
    --non-interactive)
      NON_INTERACTIVE=1
      shift
      ;;
    --yes|-y)
      YES=1
      shift
      ;;
    --init)
      RUN_INIT=1
      shift
      ;;
    --sync-skills)
      SYNC_SKILLS_SET=1
      if [[ $# -ge 2 && "${2:-}" != -* ]]; then
        SYNC_SKILLS_VAL="$2"
        shift 2
      else
        SYNC_SKILLS_VAL=""
        shift
      fi
      ;;
    --sync-skills=*)
      SYNC_SKILLS_SET=1
      SYNC_SKILLS_VAL="${1#*=}"
      shift
      ;;
    --install-ide)
      require_value "$1" "$#"
      INSTALL_IDE="$2"
      shift 2
      ;;
    --install-ide=*)
      INSTALL_IDE="${1#*=}"
      shift
      ;;
    --no-modify-path)
      NO_MODIFY_PATH=1
      shift
      ;;
    --lang)
      require_value "$1" "$#"
      set_lang_option "$2"
      shift 2
      ;;
    --lang=*)
      set_lang_option "${1#*=}"
      shift
      ;;
    --json)
      AS_JSON=1
      shift
      ;;
    -h|--help)
      SHOW_HELP=1
      shift
      ;;
    *)
      printf '%s: %s\n' "$(t err.prefix)" "$(printf "$(t err.unknown_option)" "$1")" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ "$SHOW_HELP" -eq 1 ]]; then
  usage
  exit 0
fi

check_python_ge_311() {
  local py="$1"
  "$py" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1
}

detect_python() {
  if [[ -n "${CASTRUN_PYTHON:-}" ]]; then
    local explicit="$CASTRUN_PYTHON"
    local resolved=""
    if [[ -x "$explicit" ]]; then
      resolved="$explicit"
    elif command -v "$explicit" >/dev/null 2>&1; then
      resolved="$(command -v "$explicit")"
    else
      die err.python_env_missing "$explicit"
    fi
    if check_python_ge_311 "$resolved"; then
      printf '%s\n' "$resolved"
      return 0
    fi
    die err.python_env_old "$resolved"
  fi

  local cand=""
  local found=""
  for cand in python3.13 python3.12 python3.11 python3; do
    if found="$(command -v "$cand" 2>/dev/null)"; then
      if check_python_ge_311 "$found"; then
        printf '%s\n' "$found"
        return 0
      fi
    fi
  done

  die err.python_not_found
}

is_github_url() {
  local url="$1"
  [[ "$url" == https://* ]] || return 1
  local rest="${url#https://}"
  local authority="${rest%%/*}"
  authority="${authority%%\?*}"
  authority="${authority%%#*}"
  # Reject userinfo (@) or empty host
  [[ -n "$authority" && "$authority" != *@* ]] || return 1
  local host="${authority%%:*}"
  local host_lc
  host_lc="$(printf '%s' "$host" | tr '[:upper:]' '[:lower:]')"
  case "$host_lc" in
    github.com|api.github.com)
      return 0
      ;;
    *.githubusercontent.com)
      [[ "$host_lc" != *.githubusercontent.com.* && "$host_lc" != */* ]] && return 0
      return 1
      ;;
    *)
      return 1
      ;;
  esac
}

is_github_api_host() {
  local url="$1"
  [[ "$url" == https://* ]] || return 1
  local rest="${url#https://}"
  local authority="${rest%%/*}"
  [[ -n "$authority" && "$authority" != *@* ]] || return 1
  local host="${authority%%:*}"
  local host_lc
  host_lc="$(printf '%s' "$host" | tr '[:upper:]' '[:lower:]')"
  [[ "$host_lc" == "api.github.com" || "$host_lc" == "github.com" ]]
}

validate_release_tag() {
  local tag="$1"
  if [[ -z "$tag" || "$tag" == *".."* || ! "$tag" =~ ^[A-Za-z0-9._-]+$ ]]; then
    echo "Error: invalid release tag: ${tag}" >&2
    exit 1
  fi
}

http_download() {
  local url="$1"
  local dest="$2"
  local accept="${3:-}"
  if command -v curl >/dev/null 2>&1; then
    local -a curl_args=(-fsSL --connect-timeout 15 --max-time 300 -o "$dest")
    if [[ -n "$accept" ]]; then
      curl_args+=(-H "Accept: $accept")
    fi
    if [[ -n "${GITHUB_TOKEN:-}" ]] && is_github_api_host "$url"; then
      # Pass Authorization via stdin config so token never appears in process argv (ps)
      # and curl strips credentials on cross-host redirects by default.
      printf 'header = "Authorization: Bearer %s"\n' "$GITHUB_TOKEN" | curl "${curl_args[@]}" --config - "$url"
      return $?
    fi
    curl "${curl_args[@]}" "$url"
    return $?
  elif command -v wget >/dev/null 2>&1; then
    local -a wget_args=(-q -O "$dest")
    if [[ -n "$accept" ]]; then
      wget_args+=(--header="Accept: $accept")
    fi
    # Only attach GITHUB_TOKEN on direct api.github.com requests without cross-host redirect leakage
    if [[ -n "${GITHUB_TOKEN:-}" && "$url" == https://api.github.com/* ]]; then
      wget_args+=(--max-redirect=0 --header="Authorization: Bearer ${GITHUB_TOKEN}")
    fi
    wget "${wget_args[@]}" "$url"
    return $?
  else
    die err.no_downloader
  fi
}

http_effective_url() {
  local url="$1"
  if command -v curl >/dev/null 2>&1; then
    local -a curl_args=(-fsSL -o /dev/null -w '%{url_effective}')
    if [[ -n "${GITHUB_TOKEN:-}" ]] && is_github_api_host "$url"; then
      printf 'header = "Authorization: Bearer %s"\n' "$GITHUB_TOKEN" | curl "${curl_args[@]}" --config - "$url" 2>/dev/null || true
      return 0
    fi
    curl "${curl_args[@]}" "$url" 2>/dev/null || true
  fi
}

extract_tag_from_url() {
  local url="$1"
  case "$url" in
    */releases/tag/*)
      local rest="${url#*/releases/tag/}"
      rest="${rest%%/*}"
      rest="${rest%%\?*}"
      printf '%s\n' "$rest"
      ;;
  esac
}

parse_tag_from_file() {
  local py="$1"
  local file_path="$2"
  "$py" - "$file_path" <<'PY'
import json
import sys
from pathlib import Path

text = Path(sys.argv[1]).read_text(encoding="utf-8", errors="replace").strip()
if not text:
    raise SystemExit(1)
if text.startswith("{"):
    try:
        data = json.loads(text)
    except Exception:
        raise SystemExit(1)
    if isinstance(data, dict):
        for key in ("tag_name", "tag", "version"):
            val = str(data.get(key) or "").strip()
            if val:
                print(val)
                raise SystemExit(0)
    raise SystemExit(1)
first = text.splitlines()[0].strip()
if first and "<html" not in first.lower() and " " not in first:
    print(first)
    raise SystemExit(0)
raise SystemExit(1)
PY
}

resolve_latest_tag() {
  local py="$1"
  local base="${RELEASE_BASE_URL%/}"
  local probe_file="$TMP_DIR/latest.probe"
  local tag=""

  if [[ -n "$base" ]]; then
    local eff=""
    eff="$(http_effective_url "${base}/releases/latest")"
    tag="$(extract_tag_from_url "$eff")"
    if [[ -n "$tag" ]]; then
      printf '%s\n' "$tag"
      return 0
    fi
    local cand_url=""
    for cand_url in "${base}/releases/latest" "${base}/latest.txt" "${base}/latest.json"; do
      if http_download "$cand_url" "$probe_file" "application/json, text/plain;q=0.9, */*;q=0.8" 2>/dev/null; then
        if tag="$(parse_tag_from_file "$py" "$probe_file" 2>/dev/null)" && [[ -n "$tag" ]]; then
          printf '%s\n' "$tag"
          return 0
        fi
      fi
    done
    die err.resolve_latest_mirror "$base"
  fi

  local api_url="https://api.github.com/repos/${REPO}/releases/latest"
  if http_download "$api_url" "$probe_file" "application/vnd.github+json" 2>/dev/null; then
    if tag="$(parse_tag_from_file "$py" "$probe_file" 2>/dev/null)" && [[ -n "$tag" ]]; then
      printf '%s\n' "$tag"
      return 0
    fi
  fi

  local eff=""
  eff="$(http_effective_url "https://github.com/${REPO}/releases/latest")"
  tag="$(extract_tag_from_url "$eff")"
  if [[ -n "$tag" ]]; then
    printf '%s\n' "$tag"
    return 0
  fi

  die err.resolve_latest_repo "$REPO"
}

compute_sha256() {
  local file_path="$1"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$file_path" | awk '{print tolower($1)}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$file_path" | awk '{print tolower($1)}'
  else
    die err.no_sha_tool
  fi
}

lookup_expected_sha256() {
  local sums_file="$1"
  local target_name="$2"
  awk -v target="$target_name" '
    {
      sub(/\r$/, "", $0)
      if ($0 ~ /^[[:space:]]*$/ || $0 ~ /^[[:space:]]*#/) next
      hash = tolower($1)
      if (hash !~ /^[0-9a-f]{64}$/) next
      sub(/^[0-9a-fA-F]{64}[[:space:]]+\*?/, "", $0)
      name = $0
      gsub(/\\/, "/", name)
      sub(/^\.\//, "", name)
      base = name
      sub(/^.*\//, "", base)
      if (name == target || base == target) {
        print hash
        exit 0
      }
    }
  ' "$sums_file"
}

locate_extracted_root() {
  local extract_dir="$1"
  if [[ -f "$extract_dir/castrun/__init__.py" ]]; then
    printf '%s\n' "$extract_dir"
    return 0
  fi
  local -a entries=()
  local item=""
  for item in "$extract_dir"/*; do
    [[ -e "$item" ]] || continue
    local bname
    bname="$(basename "$item")"
    if [[ "$bname" == "__MACOSX" || "$bname" == ._* ]]; then
      continue
    fi
    entries+=("$item")
  done
  if [[ "${#entries[@]}" -eq 1 && -d "${entries[0]}" && -f "${entries[0]}/castrun/__init__.py" ]]; then
    printf '%s\n' "${entries[0]}"
    return 0
  fi
  die err.extracted_root_missing "$extract_dir"
}

extract_archive_to_dir() {
  local py="$1"
  local archive_file="$2"
  local extract_dir="$3"
  mkdir -p "$extract_dir"
  case "$archive_file" in
    *.tar.gz|*.tgz)
      tar -xzf "$archive_file" -C "$extract_dir"
      ;;
    *.tar)
      tar -xf "$archive_file" -C "$extract_dir"
      ;;
    *.zip)
      if command -v unzip >/dev/null 2>&1; then
        unzip -q "$archive_file" -d "$extract_dir"
      else
        "$py" -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])' "$archive_file" "$extract_dir"
      fi
      ;;
    *)
      die err.unsupported_archive "$archive_file"
      ;;
  esac
}

PYTHON_BIN="$(detect_python)"

SCRIPT_DIR=""
if [[ -n "${BASH_SOURCE[0]:-}" && -f "${BASH_SOURCE[0]}" ]]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

SRC_ROOT=""
RESOLVED_VERSION="$VERSION"

if [[ -z "$ARCHIVE" && -z "$VERSION" && -n "$SCRIPT_DIR" && -f "$SCRIPT_DIR/castrun/__init__.py" ]]; then
  SRC_ROOT="$SCRIPT_DIR"
  log_info progress.local_source "$SRC_ROOT"
elif [[ -n "$ARCHIVE" ]]; then
  [[ -f "$ARCHIVE" ]] || die err.archive_not_found "$ARCHIVE"
  log_info progress.local_archive "$ARCHIVE"
  TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/castrun-install.XXXXXX")"
  EXTRACT_DIR="$TMP_DIR/extract"
  extract_archive_to_dir "$PYTHON_BIN" "$ARCHIVE" "$EXTRACT_DIR"
  SRC_ROOT="$(locate_extracted_root "$EXTRACT_DIR")"
else
  TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/castrun-install.XXXXXX")"
  TAG="$VERSION"
  if [[ -z "$TAG" || "$TAG" == "latest" || "$TAG" == "LATEST" ]]; then
    log_info progress.resolving_latest
    TAG="$(resolve_latest_tag "$PYTHON_BIN")"
  fi
  validate_release_tag "$TAG"
  RESOLVED_VERSION="$TAG"

  ARCHIVE_NAME="castrun-${TAG}.tar.gz"
  ARCHIVE_FILE="$TMP_DIR/$ARCHIVE_NAME"
  SUMS_FILE="$TMP_DIR/SHA256SUMS.txt"

  log_info progress.downloading "$ARCHIVE_NAME"

  base="${RELEASE_BASE_URL%/}"
  declare -a prefixes=()
  if [[ -n "$base" ]]; then
    if [[ "$base" == *"{tag}"* || "$base" == *"{version}"* ]]; then
      p="${base//\{tag\}/$TAG}"
      p="${p//\{version\}/$TAG}"
      prefixes+=("${p%/}")
    else
      prefixes+=("${base}/${TAG}" "${base}/releases/download/${TAG}" "${base}")
    fi
  else
    prefixes+=("https://github.com/${REPO}/releases/download/${TAG}")
  fi

  MATCHED_PREFIX=""
  for prefix in "${prefixes[@]}"; do
    if http_download "${prefix}/${ARCHIVE_NAME}" "$ARCHIVE_FILE" 2>/dev/null; then
      MATCHED_PREFIX="$prefix"
      break
    fi
  done
  [[ -n "$MATCHED_PREFIX" ]] || die err.download_archive_failed "$ARCHIVE_NAME"

  if ! http_download "${MATCHED_PREFIX}/SHA256SUMS.txt" "$SUMS_FILE" 2>/dev/null; then
    die err.download_sums_failed "$MATCHED_PREFIX"
  fi

  log_info progress.verifying_sha "$ARCHIVE_NAME"

  EXPECTED_SHA="$(lookup_expected_sha256 "$SUMS_FILE" "$ARCHIVE_NAME")"
  [[ -n "$EXPECTED_SHA" ]] || die err.sums_missing_entry "$ARCHIVE_NAME"

  ACTUAL_SHA="$(compute_sha256 "$ARCHIVE_FILE")"
  if [[ "$ACTUAL_SHA" != "$EXPECTED_SHA" ]]; then
    die err.sha_mismatch "$ARCHIVE_NAME" "$EXPECTED_SHA" "$ACTUAL_SHA"
  fi

  log_info progress.sha_ok "$ARCHIVE_NAME"
  log_info progress.extracting

  EXTRACT_DIR="$TMP_DIR/extract"
  extract_archive_to_dir "$PYTHON_BIN" "$ARCHIVE_FILE" "$EXTRACT_DIR"
  SRC_ROOT="$(locate_extracted_root "$EXTRACT_DIR")"
fi

INSTALLER_ARGS=(install --source "$SRC_ROOT")
if [[ -n "$RESOLVED_VERSION" ]]; then
  INSTALLER_ARGS+=(--version "$RESOLVED_VERSION")
fi
if [[ -n "$REPO" ]]; then
  INSTALLER_ARGS+=(--repo "$REPO")
fi
if [[ -n "$RELEASE_BASE_URL" ]]; then
  INSTALLER_ARGS+=(--release-base-url "$RELEASE_BASE_URL")
fi
if [[ -n "$HOME_DIR" ]]; then
  INSTALLER_ARGS+=(--home "$HOME_DIR")
fi
if [[ -n "$BIN_DIR" ]]; then
  INSTALLER_ARGS+=(--bin-dir "$BIN_DIR")
fi
if [[ "$CORE_ONLY" -eq 1 ]]; then
  INSTALLER_ARGS+=(--core-only)
fi
if [[ -n "$PIP_INDEX" ]]; then
  INSTALLER_ARGS+=(--pip-index "$PIP_INDEX")
fi
if [[ "$NON_INTERACTIVE" -eq 1 ]]; then
  INSTALLER_ARGS+=(--non-interactive)
fi
if [[ "$YES" -eq 1 ]]; then
  INSTALLER_ARGS+=(--yes)
fi
if [[ "$RUN_INIT" -eq 1 ]]; then
  INSTALLER_ARGS+=(--init)
fi
if [[ "$SYNC_SKILLS_SET" -eq 1 ]]; then
  if [[ -n "$SYNC_SKILLS_VAL" ]]; then
    INSTALLER_ARGS+=(--sync-skills "$SYNC_SKILLS_VAL")
  else
    INSTALLER_ARGS+=(--sync-skills)
  fi
fi
if [[ -n "$INSTALL_IDE" ]]; then
  INSTALLER_ARGS+=(--install-ide "$INSTALL_IDE")
fi
if [[ "$NO_MODIFY_PATH" -eq 1 ]]; then
  INSTALLER_ARGS+=(--no-modify-path)
fi
if [[ "$AS_JSON" -eq 1 ]]; then
  INSTALLER_ARGS+=(--json)
fi

log_info progress.invoking_installer "$PYTHON_BIN"

rc=0
if [[ "$LANG_EXPLICIT" -eq 1 ]]; then
  if [[ "$NON_INTERACTIVE" -eq 0 && "$YES" -eq 0 && ! -t 0 && -t 1 && -r /dev/tty ]]; then
    CASTRUN_LANG="$INSTALL_LANG" PYTHONSAFEPATH=1 PYTHONPATH="$SRC_ROOT${PYTHONPATH:+:$PYTHONPATH}" \
      "$PYTHON_BIN" -m castrun.installer "${INSTALLER_ARGS[@]}" </dev/tty || rc=$?
  else
    CASTRUN_LANG="$INSTALL_LANG" PYTHONSAFEPATH=1 PYTHONPATH="$SRC_ROOT${PYTHONPATH:+:$PYTHONPATH}" \
      "$PYTHON_BIN" -m castrun.installer "${INSTALLER_ARGS[@]}" || rc=$?
  fi
else
  if [[ "$NON_INTERACTIVE" -eq 0 && "$YES" -eq 0 && ! -t 0 && -t 1 && -r /dev/tty ]]; then
    PYTHONSAFEPATH=1 PYTHONPATH="$SRC_ROOT${PYTHONPATH:+:$PYTHONPATH}" \
      "$PYTHON_BIN" -m castrun.installer "${INSTALLER_ARGS[@]}" </dev/tty || rc=$?
  else
    PYTHONSAFEPATH=1 PYTHONPATH="$SRC_ROOT${PYTHONPATH:+:$PYTHONPATH}" \
      "$PYTHON_BIN" -m castrun.installer "${INSTALLER_ARGS[@]}" || rc=$?
  fi
fi

if [[ "$rc" -eq 0 ]]; then
  log_info summary.done
else
  log_info summary.failed "$rc"
fi

exit "$rc"
