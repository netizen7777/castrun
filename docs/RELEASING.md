# CastRun Release Guide / 发版标准流程

本指南是 `castrun` 仓库发版的唯一真源。无论由人类维护者还是 AI 编程助手执行发版、打 Tag 或重发 Release，均须遵循以下流程与门禁。

---

## 1. 发版核心原则

1. **提交历史干净（Commit Hygiene）**：打 Tag 前先清理/合并调试 CI、修拼写、试错补丁产生的碎片 commit，保持 `main` 与发版历史语义清晰（Conventional Commits，简体中文描述）。
2. **中英双语发布说明（Curated Bilingual Release Notes）**：每个正式版本必须在 `CHANGELOG.md` 顶部编写面向用户的中英双语 `## [X.Y.Z] - YYYY-MM-DD` 章节，由 `.github/workflows/release.yml` 自动抽取为 GitHub Release 正文；**禁止**正式版裸退到 `--generate-notes` 直接倾倒原始 commit 列表。
3. **本地预检一次通过（Local-First Gate）**：推送与打 Tag 前必须在本地完成版本同步检查、Changelog 抽取校验（含 Windows `cp1252` 编码模拟）、YAML 校验与全量单测，避免远端多轮反复试错。
4. **Draft Release 跨 Job 传递产物**：`.github/workflows/release.yml` 使用 **Draft GitHub Release** 在 `build` → 三端 `smoke-test` → `publish` 之间传递产物，以绕开 GitHub Actions Artifact 500MB 存储配额上限；**严禁**改回 `actions/upload-artifact` / `actions/download-artifact`。

---

## 2. 标准发版步骤

假设要发布版本 `X.Y.Z`（例如 `0.2.0`，Tag 为 `v0.2.0`）：

### Step 1：整理提交历史
- 确认当前在 `main` 分支且无未提交杂项。
- 若近期存在连续的调试/试错提交（且尚未被他人拉取），先用 `git rebase -i` 或 `git reset --soft <base>` 压缩成少量语义完整的提交。

### Step 2：同步 6 处版本号
使用统一脚本同步 Python（PEP 440）与 JS/Plugin（SemVer）版本号：

```bash
python scripts/bump-version.py --set X.Y.Z
python scripts/bump-version.py --check vX.Y.Z
```

受管文件（共 6 处）：
1. `pyproject.toml`（PEP 440）
2. `castrun/__init__.py`（PEP 440）
3. `ui/package.json`（SemVer）
4. `ide-extension/package.json`（SemVer）
5. `codebuddy-plugin/.codebuddy-plugin/plugin.json`（SemVer）
6. `overlay/package.json`（SemVer）

### Step 3：在 `CHANGELOG.md` 编写中英双语发布说明
在 `CHANGELOG.md` 顶部（`# Changelog` 之后）新增 `## [X.Y.Z] - YYYY-MM-DD` 章节，按以下标准结构编写（标题须与 Tag 精确匹配；`scripts/extract-release-notes.py` 会抽取该 `##` 标题之下直到下一个 `##` 之间的全部正文）：

```markdown
## [X.Y.Z] - YYYY-MM-DD

> **One-line English summary of this release.**
>
> **本次版本的一句话中文定位总结。**

### Highlights / 核心亮点

- **Feature or Improvement Title / 亮点中文标题**
  Concise English description focused on user value.
  简洁中文说明，聚焦用户可感知价值（不要直接粘贴原始 commit 标题）。

### Breaking Changes / 破坏性变更（如无则省略本节）

- ...

### Quick Install / 快速安装

**macOS / Linux:**

```bash
curl -fsSL https://github.com/netizen7777/castrun/releases/download/vX.Y.Z/install.sh | bash
```

**Windows (PowerShell 5.1+ / 7+):**

```powershell
irm https://github.com/netizen7777/castrun/releases/download/vX.Y.Z/install.ps1 | iex
```

**Direct Python Wheel / 直接安装 `.whl`（已内含预构建监控 UI）：**

```bash
pip install "https://github.com/netizen7777/castrun/releases/download/vX.Y.Z/castrun-X.Y.Z-py3-none-any.whl[all]"
```

### Release Assets / 发布产物说明

| Artifact / 产物 | Purpose / 用途 |
| :--- | :--- |
| `install.sh` | One-line installer for macOS & Linux / macOS 与 Linux 一键安装脚本 |
| `install.ps1` | One-line installer for Windows PowerShell / Windows 一键安装脚本 |
| `castrun-vX.Y.Z.tar.gz` | Full offline bundle (CLI + prebuilt Monitor UI + Skills + VSIX) for macOS & Linux / 完整离线包（Unix） |
| `castrun-vX.Y.Z.zip` | Full offline bundle (CLI + prebuilt Monitor UI + Skills + VSIX) for Windows / 完整离线包（Windows） |
| `castrun-X.Y.Z-py3-none-any.whl` | Prebuilt Python wheel with bundled Monitor UI / 含监控 UI 的 Python Wheel 包 |
| `castrun-ide-X.Y.Z.vsix` | IDE extension for VS Code, Cursor, Antigravity & CodeBuddy / 编辑器扩展安装包 |
| `SHA256SUMS.txt` | SHA-256 checksums for all release artifacts / 全部发行产物 SHA-256 校验清单 |

### Requirements / 运行环境

- **Python**: `3.11+` (core CLI has zero third-party dependencies; `mcp` / `admin` extras are optional)
- **Platforms**: macOS, Linux, Windows (verified by automated smoke tests on Ubuntu, macOS, and Windows)
- **Docs / 文档**: [README (English)](https://github.com/netizen7777/castrun/blob/vX.Y.Z/README.md) · [简体中文文档](https://github.com/netizen7777/castrun/blob/vX.Y.Z/README.zh-CN.md)
```

### Step 4：本地预检门禁（全部绿灯后再推送）

```bash
# 1. 版本号 6 处一致性校验
python scripts/bump-version.py --check vX.Y.Z

# 2. 校验 Changelog 提取（含模拟 Windows cp1252 控制台输出）
python scripts/extract-release-notes.py --tag vX.Y.Z --changelog CHANGELOG.md
PYTHONIOENCODING=cp1252 python scripts/extract-release-notes.py --tag vX.Y.Z --changelog CHANGELOG.md >/dev/null

# 3. YAML 语法校验（若修改过 workflow 或 .github/release.yml）
ruby -ryaml -e 'YAML.load_file(".github/workflows/ci.yml"); YAML.load_file(".github/workflows/release.yml"); YAML.load_file(".github/workflows/macos-compat.yml"); YAML.load_file(".github/release.yml"); puts "YAML OK"'

# 4. Python 全量单测（含打包与流水线结构断言）
python -m pytest -q
PYTHONIOENCODING=cp1252 python -m pytest -q tests/test_packaging_and_release.py

# 5. 如修改了前端/扩展，运行 UI & IDE 检查
pnpm --dir ui run typecheck && pnpm --dir ui run test && pnpm --dir ui run build
pnpm --dir ide-extension run typecheck && pnpm --dir ide-extension run test && pnpm --dir ide-extension run build
```

若改动了打包脚本或安装器，建议在推送前额外验证离线产物构建（验证后删除临时目录）：

```bash
bash ide-extension/scripts/install.sh --package-only
python scripts/build-release.py --tag vX.Y.Z --out-dir /tmp/castrun-release-check
rm -rf /tmp/castrun-release-check
```

### Step 5：提交、推送并打 Tag

```bash
git add -A
git commit -m "chore(release): 发布 vX.Y.Z"
git push origin main
git tag vX.Y.Z
git push origin vX.Y.Z
```

推送 `vX.Y.Z` 后会自动触发 `.github/workflows/release.yml`：
1. `build`：校验版本一致 → 构建 UI & VSIX → 跑全量单测 → 生成 7 项发行产物 → 抽取 `CHANGELOG.md` 对应章节 → 创建 **Draft Release**（标题 `CastRun vX.Y.Z`）并上传资产；
2. `smoke-test`：在 `ubuntu-latest` / `windows-latest` 双端通过 GitHub API 下载 Draft 资产，验证 `SHA256SUMS.txt`、离线包安装/双版本回滚/自卸载以及纯净 venv Wheel 安装；
3. `publish`：双端冒烟全绿后自动执行 `PATCH draft=false` 正式转正发布，并异步触发 `.github/workflows/macos-compat.yml`（`macos-15`）补跑 macOS 发行包冒烟，避免 GitHub 免费 macOS runner 公共池排队超时阻断发版。

> 需要提前演练且不公开发版时，可在 GitHub Actions 手动触发 `Release` workflow 并保留默认 `dry_run: true`，跑完后 `cleanup-dry-run` 会自动删除临时草稿。

### Step 6：远端验收
确认以下 3 项全部通过：
1. `CI` workflow（`main`）：Ubuntu/Windows 全量测试、Version Sync、UI & IDE Checks 绿灯；
2. `Release` workflow（`vX.Y.Z`）：`build`、Ubuntu/Windows `smoke-test`、`publish` 全部绿灯（转正后 `.github/workflows/macos-compat.yml` 异步补跑 macOS 冒烟）；
3. GitHub Release 页面（`https://github.com/netizen7777/castrun/releases/tag/vX.Y.Z`）：
   - 标题为 `CastRun vX.Y.Z`（正式版带 `Latest`，预发布带 `Pre-release`）；
   - 正文正确渲染中英双语发布说明；
   - 7 项上传资产（加 2 份源码归档共 9 项 Assets）全部齐备。

---

## 3. 同版本重发 / 撤回操作顺序（防竞态）

仅限刚发布、尚无外部用户依赖该版本时使用，**严格按以下顺序执行**：

1. **先删除 GitHub 上的旧 Release**（Web 页面 Delete 或 `gh release delete vX.Y.Z --yes`）；
2. 在本地修正代码、合并整理提交，并跑完 Step 4 本地预检；
3. 删除本地与远端旧 Tag：`git tag -d vX.Y.Z && git push origin :refs/tags/vX.Y.Z`；
4. 推送更新后的 `main`（如压缩过历史使用 `git push --force-with-lease origin main`）；
5. 在最终目标提交上重新打 Tag 并推送：`git tag vX.Y.Z && git push origin vX.Y.Z`；
6. 等待 CI 与 Release 双绿并核验新页面。

---

## 4. 跨平台与流水线避坑备忘

- **Windows `cp1252` 编码**：所有可能向 stdout/stderr 打印中文的 CLI、安装器或发布脚本必须配置 UTF-8（如 `reconfigure(encoding="utf-8", errors="replace")`、`PYTHONUTF8=1`），调用子进程的测试须显式传 `encoding="utf-8"`。
- **Windows `self uninstall` 自删除**：卸载时由 `castrun.cmd` 切换到基座 Python 并使用延迟自删标记（`CASTRUN_DEFER_UNLINK` / `CASTRUN_DEFER_MARKER`），避免锁死运行中的 `runtime\.venv\Scripts\python.exe` 或报 `The batch file cannot be found.`。
- **VSIX 打包**：`ide-extension/scripts/install.sh` 须使用支持 `--skip-license` 的 `@vscode/vsce`，切勿回退至已废弃的 `vsce@2.x`。
- **Workflow 结构断言**：修改 `.github/workflows/ci.yml`、`.github/workflows/release.yml`、`.github/workflows/macos-compat.yml` 或 `.github/release.yml` 后，必须同步核对并运行 `tests/test_packaging_and_release.py`。
- **Notes 文件路径**：`extract-release-notes.py` 输出文件应放在 `dist/release-notes.md`，**不得**放入 `dist/release/` 目录，避免混入 `dist/release/*` 资产上传破坏 `SHA256SUMS.txt` 校验。
