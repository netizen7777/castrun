# castrun CodeBuddy 插件

面向 CodeBuddy 主脑的 `castrun` 独立插件包，提供专属的 `castrun` Skill、固定 `--origin codebuddy` 隔离的 MCP Server 入口，以及一键初始化与安装脚本。

## 目录结构

```text
codebuddy-plugin/
  .codebuddy-plugin/
    plugin.json                  # CodeBuddy 插件清单
  .mcp.json                      # 接入 bin/mcp-server 的 MCP 服务配置
  bin/
    mcp-server                   # 启动 castrun.mcp_server --origin codebuddy
  skills/
    castrun/
      SKILL.md                   # CodeBuddy 主脑专用自调度指南
  scripts/
    install.sh                   # 一键初始化配置 + validate + add
  README.md
```

## 前置条件

1. 已部署 `castrun` 仓库并创建 `.venv`（如需使用 MCP 工具，需确保虚拟环境中已安装 `mcp`，如 `pip install -e '.[mcp]'`）。
2. 本机已安装 `codebuddy` CLI（支持 `codebuddy plugin validate` / `add` / `uninstall`）。
3. 本机已准备好基础全局配置 `~/.castrun/config.json`（工作区注册与模型映射；若尚未初始化可先执行 `castrun init`）。

## 安装与校验

### 一键初始化并安装

```bash
./codebuddy-plugin/scripts/install.sh
```

脚本会依次执行：
1. 调用 `castrun init --origin codebuddy` 生成 `~/.castrun/configs/codebuddy.json`（已有自定义配置默认跳过覆盖，传 `--force` 可重写）；
2. 调用 `codebuddy plugin validate ./codebuddy-plugin` 校验插件包；
3. 调用 `codebuddy plugin add ./codebuddy-plugin` 注册安装插件。

### 仅初始化与校验（不执行安装）

```bash
./codebuddy-plugin/scripts/install.sh --validate-only
```

或单独运行校验命令：

```bash
codebuddy plugin validate ./codebuddy-plugin
```

> 若未从仓库相对路径运行或已部署到其他目录，可在安装或运行环境设置 `CASTRUN_REPO=/path/to/castrun`。

## 配置与数据隔离路径

- **CodeBuddy 专属覆盖配置**：`~/.castrun/configs/codebuddy.json`
  - 默认 `default_track: "self"`、`ignore_track_rules: true`、`allowed_workers: ["codebuddy"]`，全赛道仅调度 `codebuddy` worker，且关闭 Antigravity 自动新开验收会话通知。
- **CodeBuddy 专属运行与计划目录**：
  - `~/.castrun/runs/codebuddy/`
  - `~/.castrun/plans/codebuddy/`
  - 与 `antigravity`、`cursor` 主脑的记录完全隔离，互不可见。

## 常用命令示例

```bash
# 1. 查看已注册工作区与历史记录
castrun workspaces --origin codebuddy
castrun list --origin codebuddy --limit 10

# 2. 预演任务路由表（必须先预演并由用户回复「开跑」）
castrun preview /tmp/feature-plan.json --origin codebuddy --refresh-quota

# 3. 后台派发并实时盯盘
castrun run /tmp/feature-plan.json --detach --origin codebuddy
castrun watch <run_id> --origin codebuddy
castrun status <run_id> --origin codebuddy

# 4. 验收 diff、边界审计与失败诊断
castrun inspect <run_id> --origin codebuddy

# 5. 原地返工或升级至 codebuddy strong 档位
castrun resume <run_id> <task_id> --prompt "修正意见..." --origin codebuddy
castrun resume <run_id> <task_id> --prompt "复杂问题攻关..." --escalate --origin codebuddy
```

## 卸载插件

```bash
codebuddy plugin uninstall castrun
```
