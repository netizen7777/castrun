<#
.SYNOPSIS
CastRun cross-platform standalone installer (Windows PowerShell 5.1+ / PowerShell 7+)
CastRun 跨平台免编译安装脚本（Windows PowerShell 5.1+ / PowerShell 7+）

.DESCRIPTION
Detects Python >= 3.11 and installs CastRun from a local source directory, local archive,
or GitHub Release / mirror (with mandatory SHA256SUMS.txt + Get-FileHash -Algorithm SHA256
verification) via the built-in pure-stdlib installer engine.
探测本机 Python >= 3.11，支持从本地解压目录、本地压缩包或 GitHub Release / 镜像源
（强制 SHA256SUMS.txt + Get-FileHash -Algorithm SHA256 校验）调用内置纯标准库安装引擎完成安装。
#>

[CmdletBinding()]
param(
    [string]$Version = "",
    [string]$Archive = "",
    [string]$ReleaseBaseUrl = "",
    [string]$Repo = "",
    [switch]$CoreOnly,
    [string]$PipIndex = "",
    [string]$HomeDir = "",
    [string]$BinDir = "",
    [switch]$NonInteractive,
    [switch]$Yes,
    [switch]$Init,
    [string]$SyncSkills = $null,
    [string]$InstallIde = "",
    [switch]$NoModifyPath,
    [string]$Lang = "",
    [switch]$Help
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
} catch {
}

$Script:Messages = @{
    "zh-CN" = @{
        "usage" = @"
用法: install.ps1 [选项]

CastRun 跨平台免编译安装脚本（Windows PowerShell 5.1+ / 7+）

选项:
  -Version <tag>            安装指定版本/tag（默认: latest；脚本同目录存在源码且未传本参数时直接本地安装）
  -Archive <file>           从本地发布压缩包 (.zip / .tar.gz) 离线安装
  -ReleaseBaseUrl <url>     自定义发布源镜像基地址（也可用环境变量 CASTRUN_RELEASE_BASE_URL）
  -Repo <owner/repo>        GitHub 仓库地址（默认: netizen7777/castrun）
  -CoreOnly                 仅核心纯标准库模式（不联网安装 MCP/Console 可选依赖）
  -PipIndex <url>           指定 pip / uv 镜像源 URL
  -HomeDir <dir>            指定安装主目录（默认: ~/.castrun）
  -BinDir <dir>             指定 CLI 入口目录（默认: %LOCALAPPDATA%\castrun\bin）
  -NonInteractive           禁用交互式引导提问
  -Yes                      静默确认并跳过交互式引导
  -Init                     安装后初始化默认 config.json
  -SyncSkills <csv>         安装后同步 castrun Skill（传入 "" 或 "all" 同步默认客户端，或传逗号分隔列表）
  -InstallIde <target>      安装 IDE 扩展（antigravity|cursor|code|codebuddy|all）
  -NoModifyPath             不自动写入用户 PATH 环境变量
  -Lang <zh-CN|en>          设置安装脚本界面语言（也可用环境变量 CASTRUN_LANG）
  -Help                     显示此帮助信息
"@
        "err.prefix"                 = "错误"
        "err.invalid_lang"           = "不支持的语言: {0}（可选: zh-CN、en）"
        "err.python_env_invalid"     = "CASTRUN_PYTHON 不可用或版本低于 3.11: {0}"
        "err.python_not_found"       = "未找到 Python >= 3.11。请先安装 Python 3.11+（例如: winget install Python.Python.3.12），或设置环境变量 CASTRUN_PYTHON。"
        "err.resolve_latest_mirror"  = "无法从发布源解析最新版本: {0}"
        "err.resolve_latest_repo"    = "无法解析最新版本（仓库: {0}），请检查网络或显式指定 -Version。"
        "err.extracted_root_missing" = "解包后未找到 castrun\__init__.py: {0}"
        "err.extract_tgz_failed"     = "解压 tar.gz 压缩包失败: {0}"
        "err.extract_tar_failed"     = "解压 tar 压缩包失败: {0}"
        "err.unsupported_archive"    = "不支持的压缩包格式: {0}"
        "err.archive_not_found"      = "指定的压缩包不存在: {0}"
        "err.download_archive_failed"= "下载发布包失败: {0}"
        "err.download_sums_failed"   = "下载校验文件失败: {0}/SHA256SUMS.txt ({1})"
        "err.sums_missing_entry"     = "SHA256SUMS.txt 缺少 {0} 的校验摘要"
        "err.sha_mismatch"           = "SHA256 校验失败 ({0}): 期望 {1}，实际 {2}"
        "progress.local_source"      = "检测到本地源码目录: {0}"
        "progress.local_archive"     = "正在从本地压缩包解压: {0}"
        "progress.resolving_latest"  = "正在解析最新版本..."
        "progress.downloading"       = "正在下载发布包: {0}"
        "progress.verifying_sha"     = "正在执行 SHA256 校验: {0}"
        "progress.sha_ok"            = "SHA256 校验通过: {0}"
        "progress.extracting"        = "正在解压发布包..."
        "progress.invoking_installer"= "正在启动 CastRun 安装引擎 (Python: {0})..."
        "summary.done"               = "CastRun 安装流程已完成。"
        "summary.failed"             = "CastRun 安装流程失败（退出码: {0}）。"
    }
    "en" = @{
        "usage" = @"
Usage: install.ps1 [options]

CastRun cross-platform standalone installer (Windows PowerShell 5.1+ / 7+)

Options:
  -Version <tag>            Install a specific version/tag (default: latest; installs from local source if present beside this script and omitted)
  -Archive <file>           Install offline from a local release archive (.zip / .tar.gz)
  -ReleaseBaseUrl <url>     Custom release mirror base URL (or set CASTRUN_RELEASE_BASE_URL)
  -Repo <owner/repo>        GitHub repository (default: netizen7777/castrun)
  -CoreOnly                 Core stdlib-only mode (skip optional MCP/Console dependencies)
  -PipIndex <url>           Custom pip / uv index URL
  -HomeDir <dir>            Install home directory (default: ~/.castrun)
  -BinDir <dir>             CLI entrypoint directory (default: %LOCALAPPDATA%\castrun\bin)
  -NonInteractive           Disable interactive onboarding prompts
  -Yes                      Assume yes and skip interactive prompts
  -Init                     Initialize default config.json after install
  -SyncSkills <csv>         Sync castrun Skill after install (pass "" or "all" for default clients, or a comma-separated list)
  -InstallIde <target>      Install IDE extension (antigravity|cursor|code|codebuddy|all)
  -NoModifyPath             Do not automatically add BinDir to user PATH
  -Lang <zh-CN|en>          Set installer UI language (or set CASTRUN_LANG)
  -Help                     Show this help message
"@
        "err.prefix"                 = "Error"
        "err.invalid_lang"           = "Unsupported language: {0} (expected: zh-CN, en)"
        "err.python_env_invalid"     = "CASTRUN_PYTHON is unavailable or older than 3.11: {0}"
        "err.python_not_found"       = "Python >= 3.11 not found. Install Python 3.11+ (e.g. winget install Python.Python.3.12), or set CASTRUN_PYTHON."
        "err.resolve_latest_mirror"  = "Failed to resolve latest version from mirror: {0}"
        "err.resolve_latest_repo"    = "Failed to resolve latest version (repo: {0}). Check your network or pass -Version explicitly."
        "err.extracted_root_missing" = "Could not find castrun\__init__.py after extraction: {0}"
        "err.extract_tgz_failed"     = "Failed to extract tar.gz archive: {0}"
        "err.extract_tar_failed"     = "Failed to extract tar archive: {0}"
        "err.unsupported_archive"    = "Unsupported archive format: {0}"
        "err.archive_not_found"      = "Archive not found: {0}"
        "err.download_archive_failed"= "Failed to download release archive: {0}"
        "err.download_sums_failed"   = "Failed to download checksum file: {0}/SHA256SUMS.txt ({1})"
        "err.sums_missing_entry"     = "SHA256SUMS.txt does not contain a checksum for {0}"
        "err.sha_mismatch"           = "SHA256 verification failed ({0}): expected {1}, got {2}"
        "progress.local_source"      = "Using local source directory: {0}"
        "progress.local_archive"     = "Extracting local archive: {0}"
        "progress.resolving_latest"  = "Resolving latest version..."
        "progress.downloading"       = "Downloading release archive: {0}"
        "progress.verifying_sha"     = "Verifying SHA256 checksum: {0}"
        "progress.sha_ok"            = "SHA256 checksum verified: {0}"
        "progress.extracting"        = "Extracting release archive..."
        "progress.invoking_installer"= "Starting CastRun installer engine (Python: {0})..."
        "summary.done"               = "CastRun installation completed."
        "summary.failed"             = "CastRun installation failed (exit code: {0})."
    }
}

function ConvertTo-NormalizedLang {
    param([string]$Raw)
    if ([string]::IsNullOrWhiteSpace($Raw)) {
        return $null
    }
    $cleaned = $Raw.Trim().ToLowerInvariant().Replace("_", "-")
    if ($cleaned -eq "zh" -or $cleaned.StartsWith("zh-")) {
        return "zh-CN"
    }
    if ($cleaned -eq "en" -or $cleaned.StartsWith("en-")) {
        return "en"
    }
    return $null
}

function Resolve-InstallerLang {
    param([string]$ExplicitLang)
    if (-not [string]::IsNullOrWhiteSpace($env:CASTRUN_LANG)) {
        $envNorm = ConvertTo-NormalizedLang -Raw $env:CASTRUN_LANG
        if ($envNorm) {
            return $envNorm
        }
    }
    $cultureName = ""
    try {
        $cultureName = [System.Globalization.CultureInfo]::CurrentUICulture.Name
    } catch {
        $cultureName = ""
    }
    if (-not [string]::IsNullOrWhiteSpace($cultureName)) {
        $cultureNorm = ConvertTo-NormalizedLang -Raw $cultureName
        if ($cultureNorm -eq "zh-CN") {
            return "zh-CN"
        }
    }
    return "en"
}

$Script:InstallLang = Resolve-InstallerLang -ExplicitLang ""
$Script:LangExplicit = $false

function Get-Msg {
    param(
        [string]$Key,
        [object[]]$FormatArgs = @()
    )
    $langKey = if ($Script:Messages.ContainsKey($Script:InstallLang)) { $Script:InstallLang } else { "en" }
    $table = $Script:Messages[$langKey]
    $template = if ($table.ContainsKey($Key)) { $table[$Key] } elseif ($Script:Messages["en"].ContainsKey($Key)) { $Script:Messages["en"][$Key] } else { $Key }
    if ($FormatArgs -and $FormatArgs.Count -gt 0) {
        return [string]::Format($template, $FormatArgs)
    }
    return [string]$template
}

if ($PSBoundParameters.ContainsKey("Lang") -and -not [string]::IsNullOrWhiteSpace($Lang)) {
    $normLang = ConvertTo-NormalizedLang -Raw $Lang
    if (-not $normLang) {
        [Console]::Error.WriteLine("{0}: {1}", (Get-Msg "err.prefix"), (Get-Msg "err.invalid_lang" @($Lang)))
        exit 2
    }
    $Script:InstallLang = $normLang
    $Script:LangExplicit = $true
}

function Show-Usage {
    Write-Host (Get-Msg "usage")
}

if ($Help) {
    Show-Usage
    exit 0
}

function Test-PythonCandidate {
    param(
        [string]$Executable,
        [string[]]$PrefixArgs = @()
    )
    if ([string]::IsNullOrWhiteSpace($Executable)) {
        return $null
    }
    $cmdInfo = Get-Command $Executable -ErrorAction SilentlyContinue
    if (-not $cmdInfo -and -not (Test-Path -LiteralPath $Executable)) {
        return $null
    }
    $resolvedExe = if (Test-Path -LiteralPath $Executable) { $Executable } else { $cmdInfo.Source }
    $probeCode = "import sys; print(sys.executable) if sys.version_info >= (3, 11) else sys.exit(1)"
    $allArgs = @()
    if ($PrefixArgs.Count -gt 0) {
        $allArgs += $PrefixArgs
    }
    $allArgs += @("-c", $probeCode)
    try {
        $output = & $resolvedExe @allArgs 2>$null
        if ($LASTEXITCODE -eq 0 -and $output) {
            $firstLine = ($output | Select-Object -First 1).ToString().Trim()
            if (-not [string]::IsNullOrWhiteSpace($firstLine)) {
                return $firstLine
            }
            return $resolvedExe
        }
    } catch {
    }
    return $null
}

function Resolve-Python311 {
    if (-not [string]::IsNullOrWhiteSpace($env:CASTRUN_PYTHON)) {
        $explicit = Test-PythonCandidate -Executable $env:CASTRUN_PYTHON
        if ($explicit) {
            return $explicit
        }
        throw (Get-Msg "err.python_env_invalid" @($env:CASTRUN_PYTHON))
    }

    foreach ($flag in @("-3.13", "-3.12", "-3.11", "-3")) {
        $found = Test-PythonCandidate -Executable "py" -PrefixArgs @($flag)
        if ($found) {
            return $found
        }
    }

    foreach ($cand in @("python", "python3")) {
        $found = Test-PythonCandidate -Executable $cand
        if ($found) {
            return $found
        }
    }

    throw (Get-Msg "err.python_not_found")
}

function Test-GitHubUrl {
    param([string]$Url)
    try {
        $uri = [Uri]$Url
        if ($uri.Scheme.ToLowerInvariant() -ne "https") {
            return $false
        }
        if (-not [string]::IsNullOrEmpty($uri.UserInfo)) {
            return $false
        }
        $h = $uri.Host.ToLowerInvariant()
        return ($h -eq "github.com" -or $h -eq "api.github.com")
    } catch {
        return $false
    }
}

function Assert-ValidReleaseTag {
    param([string]$TagValue)
    if ([string]::IsNullOrWhiteSpace($TagValue) -or $TagValue.Contains("..") -or ($TagValue -notmatch '^[A-Za-z0-9._-]+$')) {
        throw "Invalid release tag: $TagValue"
    }
}

function Get-RequestHeaders {
    param(
        [string]$Url,
        [string]$Accept = ""
    )
    $headers = @{
        "User-Agent" = "castrun-installer"
    }
    if (-not [string]::IsNullOrWhiteSpace($Accept)) {
        $headers["Accept"] = $Accept
    }
    if (-not [string]::IsNullOrWhiteSpace($env:GITHUB_TOKEN) -and (Test-GitHubUrl -Url $Url)) {
        $headers["Authorization"] = "Bearer $($env:GITHUB_TOKEN)"
    }
    return $headers
}

function Invoke-DownloadFile {
    param(
        [string]$Url,
        [string]$OutFile,
        [string]$Accept = ""
    )
    $headers = Get-RequestHeaders -Url $Url -Accept $Accept
    $params = @{
        Uri             = $Url
        OutFile         = $OutFile
        Headers         = $headers
        UseBasicParsing = $true
    }
    Invoke-WebRequest @params | Out-Null
}

function Get-TagFromUrl {
    param([string]$Url)
    if ([string]::IsNullOrWhiteSpace($Url)) {
        return $null
    }
    $marker = "/releases/tag/"
    $idx = $Url.IndexOf($marker, [StringComparison]::OrdinalIgnoreCase)
    if ($idx -lt 0) {
        return $null
    }
    $rest = $Url.Substring($idx + $marker.Length).Trim("/")
    $slashIdx = $rest.IndexOf("/")
    if ($slashIdx -ge 0) {
        $rest = $rest.Substring(0, $slashIdx)
    }
    $qIdx = $rest.IndexOf("?")
    if ($qIdx -ge 0) {
        $rest = $rest.Substring(0, $qIdx)
    }
    if (-not [string]::IsNullOrWhiteSpace($rest)) {
        return [Uri]::UnescapeDataString($rest)
    }
    return $null
}

function Parse-LatestPayload {
    param([string]$Content)
    if ([string]::IsNullOrWhiteSpace($Content)) {
        return $null
    }
    $trimmed = $Content.Trim()
    if ($trimmed.StartsWith("{")) {
        try {
            $obj = $trimmed | ConvertFrom-Json
            foreach ($prop in @("tag_name", "tag", "version")) {
                if ($obj.PSObject.Properties[$prop]) {
                    $val = [string]$obj.$prop
                    if (-not [string]::IsNullOrWhiteSpace($val)) {
                        return $val.Trim()
                    }
                }
            }
        } catch {
        }
        return $null
    }
    $firstLine = ($trimmed -split "`r?`n")[0].Trim()
    if ($firstLine -and ($firstLine.ToLowerInvariant() -notlike "*<html*") -and (-not $firstLine.Contains(" "))) {
        return $firstLine
    }
    return $null
}

function Resolve-LatestTag {
    param(
        [string]$EffectiveRepo,
        [string]$EffectiveBaseUrl
    )
    $base = $EffectiveBaseUrl.Trim().TrimEnd("/")
    if (-not [string]::IsNullOrWhiteSpace($base)) {
        foreach ($url in @("$base/releases/latest", "$base/latest.txt", "$base/latest.json")) {
            try {
                $headers = Get-RequestHeaders -Url $url -Accept "application/json, text/plain;q=0.9, */*;q=0.8"
                $resp = Invoke-WebRequest -Uri $url -Headers $headers -UseBasicParsing
                $finalUrl = $null
                if ($resp.BaseResponse -and $resp.BaseResponse.ResponseUri) {
                    $finalUrl = $resp.BaseResponse.ResponseUri.AbsoluteUri
                }
                $tag = Get-TagFromUrl -Url $finalUrl
                if ($tag) { return $tag }
                $tag = Parse-LatestPayload -Content $resp.Content
                if ($tag) { return $tag }
            } catch {
            }
        }
        throw (Get-Msg "err.resolve_latest_mirror" @($base))
    }

    $apiUrl = "https://api.github.com/repos/$EffectiveRepo/releases/latest"
    try {
        $headers = Get-RequestHeaders -Url $apiUrl -Accept "application/vnd.github+json"
        $resp = Invoke-WebRequest -Uri $apiUrl -Headers $headers -UseBasicParsing
        $tag = Parse-LatestPayload -Content $resp.Content
        if ($tag) { return $tag }
    } catch {
    }

    $webUrl = "https://github.com/$EffectiveRepo/releases/latest"
    try {
        $headers = Get-RequestHeaders -Url $webUrl
        $resp = Invoke-WebRequest -Uri $webUrl -Headers $headers -UseBasicParsing
        $finalUrl = $null
        if ($resp.BaseResponse -and $resp.BaseResponse.ResponseUri) {
            $finalUrl = $resp.BaseResponse.ResponseUri.AbsoluteUri
        }
        $tag = Get-TagFromUrl -Url $finalUrl
        if ($tag) { return $tag }
    } catch {
    }

    throw (Get-Msg "err.resolve_latest_repo" @($EffectiveRepo))
}

function Find-ExpectedSha256 {
    param(
        [string]$SumsPath,
        [string]$ArchiveName
    )
    $lines = Get-Content -LiteralPath $SumsPath -Encoding UTF8
    foreach ($raw in $lines) {
        $line = $raw.Trim()
        if ([string]::IsNullOrWhiteSpace($line) -or $line.StartsWith("#")) {
            continue
        }
        if ($line -match '^([0-9a-fA-F]{64})\s+\*?(.+)$') {
            $digest = $Matches[1].ToLowerInvariant()
            $name = $Matches[2].Trim().Replace("\", "/")
            if ($name.StartsWith("./")) {
                $name = $name.Substring(2)
            }
            $base = $name.Split("/")[-1]
            if ($name -eq $ArchiveName -or $base -eq $ArchiveName) {
                return $digest
            }
        }
    }
    return $null
}

function Locate-ExtractedRoot {
    param([string]$ExtractDir)
    if (Test-Path -LiteralPath (Join-Path $ExtractDir "castrun\__init__.py")) {
        return $ExtractDir
    }
    $children = @(Get-ChildItem -LiteralPath $ExtractDir | Where-Object { $_.Name -ne "__MACOSX" -and -not $_.Name.StartsWith("._") })
    if ($children.Count -eq 1 -and $children[0].PSIsContainer) {
        $nested = $children[0].FullName
        if (Test-Path -LiteralPath (Join-Path $nested "castrun\__init__.py")) {
            return $nested
        }
    }
    throw (Get-Msg "err.extracted_root_missing" @($ExtractDir))
}

function Expand-ReleaseArchive {
    param(
        [string]$ArchivePath,
        [string]$ExtractDir
    )
    New-Item -ItemType Directory -Path $ExtractDir -Force | Out-Null
    $lower = $ArchivePath.ToLowerInvariant()
    if ($lower.EndsWith(".zip")) {
        Expand-Archive -LiteralPath $ArchivePath -DestinationPath $ExtractDir -Force
    } elseif ($lower.EndsWith(".tar.gz") -or $lower.EndsWith(".tgz")) {
        & tar -xzf $ArchivePath -C $ExtractDir
        if ($LASTEXITCODE -ne 0) {
            throw (Get-Msg "err.extract_tgz_failed" @($ArchivePath))
        }
    } elseif ($lower.EndsWith(".tar")) {
        & tar -xf $ArchivePath -C $ExtractDir
        if ($LASTEXITCODE -ne 0) {
            throw (Get-Msg "err.extract_tar_failed" @($ArchivePath))
        }
    } else {
        throw (Get-Msg "err.unsupported_archive" @($ArchivePath))
    }
}

$EffectiveRepo = if (-not [string]::IsNullOrWhiteSpace($Repo)) {
    $Repo
} elseif (-not [string]::IsNullOrWhiteSpace($env:CASTRUN_REPO)) {
    $env:CASTRUN_REPO
} else {
    "netizen7777/castrun"
}

$EffectiveBaseUrl = if (-not [string]::IsNullOrWhiteSpace($ReleaseBaseUrl)) {
    $ReleaseBaseUrl
} elseif (-not [string]::IsNullOrWhiteSpace($env:CASTRUN_RELEASE_BASE_URL)) {
    $env:CASTRUN_RELEASE_BASE_URL
} else {
    ""
}

$TmpDir = $null
$OldPythonSafePath = $env:PYTHONSAFEPATH
$OldPythonPath = $env:PYTHONPATH
$OldPythonUtf8 = $env:PYTHONUTF8
$OldPythonIoEncoding = $env:PYTHONIOENCODING
$OldCastRunLang = $env:CASTRUN_LANG

try {
    $PythonExe = Resolve-Python311

    $SrcRoot = $null
    $ResolvedVersion = $Version.Trim()
    $HasLocalSource = (
        -not [string]::IsNullOrWhiteSpace($PSScriptRoot) -and
        (Test-Path -LiteralPath (Join-Path $PSScriptRoot "castrun\__init__.py"))
    )

    if ([string]::IsNullOrWhiteSpace($Archive) -and [string]::IsNullOrWhiteSpace($ResolvedVersion) -and $HasLocalSource) {
        $SrcRoot = $PSScriptRoot
        [Console]::Error.WriteLine((Get-Msg "progress.local_source" @($SrcRoot)))
    } elseif (-not [string]::IsNullOrWhiteSpace($Archive)) {
        if (-not (Test-Path -LiteralPath $Archive)) {
            throw (Get-Msg "err.archive_not_found" @($Archive))
        }
        [Console]::Error.WriteLine((Get-Msg "progress.local_archive" @($Archive)))
        $TmpDir = Join-Path ([IO.Path]::GetTempPath()) ("castrun-install-" + [Guid]::NewGuid().ToString("N"))
        $ExtractDir = Join-Path $TmpDir "extract"
        Expand-ReleaseArchive -ArchivePath $Archive -ExtractDir $ExtractDir
        $SrcRoot = Locate-ExtractedRoot -ExtractDir $ExtractDir
    } else {
        $TmpDir = Join-Path ([IO.Path]::GetTempPath()) ("castrun-install-" + [Guid]::NewGuid().ToString("N"))
        New-Item -ItemType Directory -Path $TmpDir -Force | Out-Null

        $Tag = $ResolvedVersion
        if ([string]::IsNullOrWhiteSpace($Tag) -or $Tag.ToLowerInvariant() -eq "latest") {
            [Console]::Error.WriteLine((Get-Msg "progress.resolving_latest"))
            $Tag = Resolve-LatestTag -EffectiveRepo $EffectiveRepo -EffectiveBaseUrl $EffectiveBaseUrl
        }
        Assert-ValidReleaseTag -TagValue $Tag
        $ResolvedVersion = $Tag

        $ArchiveName = "castrun-$Tag.zip"
        $ArchivePath = Join-Path $TmpDir $ArchiveName
        $SumsPath = Join-Path $TmpDir "SHA256SUMS.txt"

        [Console]::Error.WriteLine((Get-Msg "progress.downloading" @($ArchiveName)))

        $base = $EffectiveBaseUrl.Trim().TrimEnd("/")
        $prefixes = @()
        if (-not [string]::IsNullOrWhiteSpace($base)) {
            if ($base.Contains("{tag}") -or $base.Contains("{version}")) {
                $prefixes += $base.Replace("{tag}", $Tag).Replace("{version}", $Tag).TrimEnd("/")
            } else {
                $prefixes += @("$base/$Tag", "$base/releases/download/$Tag", $base)
            }
        } else {
            $prefixes += "https://github.com/$EffectiveRepo/releases/download/$Tag"
        }

        $MatchedPrefix = $null
        foreach ($prefix in $prefixes) {
            try {
                Invoke-DownloadFile -Url "$prefix/$ArchiveName" -OutFile $ArchivePath
                $MatchedPrefix = $prefix
                break
            } catch {
            }
        }
        if (-not $MatchedPrefix) {
            throw (Get-Msg "err.download_archive_failed" @($ArchiveName))
        }

        try {
            Invoke-DownloadFile -Url "$MatchedPrefix/SHA256SUMS.txt" -OutFile $SumsPath
        } catch {
            throw (Get-Msg "err.download_sums_failed" @($MatchedPrefix, $_.Exception.Message))
        }

        [Console]::Error.WriteLine((Get-Msg "progress.verifying_sha" @($ArchiveName)))

        $ExpectedSha = Find-ExpectedSha256 -SumsPath $SumsPath -ArchiveName $ArchiveName
        if ([string]::IsNullOrWhiteSpace($ExpectedSha)) {
            throw (Get-Msg "err.sums_missing_entry" @($ArchiveName))
        }

        $ActualSha = (Get-FileHash -LiteralPath $ArchivePath -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($ActualSha -ne $ExpectedSha) {
            throw (Get-Msg "err.sha_mismatch" @($ArchiveName, $ExpectedSha, $ActualSha))
        }

        [Console]::Error.WriteLine((Get-Msg "progress.sha_ok" @($ArchiveName)))
        [Console]::Error.WriteLine((Get-Msg "progress.extracting"))

        $ExtractDir = Join-Path $TmpDir "extract"
        Expand-ReleaseArchive -ArchivePath $ArchivePath -ExtractDir $ExtractDir
        $SrcRoot = Locate-ExtractedRoot -ExtractDir $ExtractDir
    }

    $InstallerArgs = @("install", "--source", $SrcRoot)
    if (-not [string]::IsNullOrWhiteSpace($ResolvedVersion)) {
        $InstallerArgs += @("--version", $ResolvedVersion)
    }
    if (-not [string]::IsNullOrWhiteSpace($EffectiveRepo)) {
        $InstallerArgs += @("--repo", $EffectiveRepo)
    }
    if (-not [string]::IsNullOrWhiteSpace($EffectiveBaseUrl)) {
        $InstallerArgs += @("--release-base-url", $EffectiveBaseUrl)
    }
    if (-not [string]::IsNullOrWhiteSpace($HomeDir)) {
        $InstallerArgs += @("--home", $HomeDir)
    }
    if (-not [string]::IsNullOrWhiteSpace($BinDir)) {
        $InstallerArgs += @("--bin-dir", $BinDir)
    }
    if ($CoreOnly) {
        $InstallerArgs += "--core-only"
    }
    if (-not [string]::IsNullOrWhiteSpace($PipIndex)) {
        $InstallerArgs += @("--pip-index", $PipIndex)
    }
    if ($NonInteractive) {
        $InstallerArgs += "--non-interactive"
    }
    if ($Yes) {
        $InstallerArgs += "--yes"
    }
    if ($Init) {
        $InstallerArgs += "--init"
    }
    if ($PSBoundParameters.ContainsKey("SyncSkills")) {
        if ([string]::IsNullOrWhiteSpace($SyncSkills) -or $SyncSkills.Trim().ToLowerInvariant() -eq "all") {
            $InstallerArgs += "--sync-skills"
        } else {
            $InstallerArgs += @("--sync-skills", $SyncSkills)
        }
    }
    if (-not [string]::IsNullOrWhiteSpace($InstallIde)) {
        $InstallerArgs += @("--install-ide", $InstallIde)
    }
    if ($NoModifyPath) {
        $InstallerArgs += "--no-modify-path"
    }

    $env:PYTHONSAFEPATH = "1"
    $env:PYTHONUTF8 = "1"
    $env:PYTHONIOENCODING = "utf-8:replace"
    if ($Script:LangExplicit) {
        $env:CASTRUN_LANG = $Script:InstallLang
    }
    if ([string]::IsNullOrWhiteSpace($OldPythonPath)) {
        $env:PYTHONPATH = $SrcRoot
    } else {
        $env:PYTHONPATH = "$SrcRoot;$OldPythonPath"
    }

    [Console]::Error.WriteLine((Get-Msg "progress.invoking_installer" @($PythonExe)))

    & $PythonExe -m castrun.installer @InstallerArgs
    $exitCode = $LASTEXITCODE
    if ($exitCode -eq 0) {
        [Console]::Error.WriteLine((Get-Msg "summary.done"))
    } else {
        [Console]::Error.WriteLine((Get-Msg "summary.failed" @($exitCode)))
    }
    exit $exitCode
} finally {
    if ($null -eq $OldPythonSafePath) {
        Remove-Item Env:PYTHONSAFEPATH -ErrorAction SilentlyContinue
    } else {
        $env:PYTHONSAFEPATH = $OldPythonSafePath
    }
    if ($null -eq $OldPythonPath) {
        Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
    } else {
        $env:PYTHONPATH = $OldPythonPath
    }
    if ($null -eq $OldPythonUtf8) {
        Remove-Item Env:PYTHONUTF8 -ErrorAction SilentlyContinue
    } else {
        $env:PYTHONUTF8 = $OldPythonUtf8
    }
    if ($null -eq $OldPythonIoEncoding) {
        Remove-Item Env:PYTHONIOENCODING -ErrorAction SilentlyContinue
    } else {
        $env:PYTHONIOENCODING = $OldPythonIoEncoding
    }
    if ($null -eq $OldCastRunLang) {
        Remove-Item Env:CASTRUN_LANG -ErrorAction SilentlyContinue
    } else {
        $env:CASTRUN_LANG = $OldCastRunLang
    }
    if ($TmpDir -and (Test-Path -LiteralPath $TmpDir)) {
        Remove-Item -LiteralPath $TmpDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
