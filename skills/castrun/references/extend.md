# 自定义场景、工具接入与偏好配置（`extend`）

当需要定制 `cast` 评审场景、接入新的本地 CLI / ACP 工具或调整默认偏好时读取本指南。

## 1. 覆写或新增场景（`~/.castrun/scenes/<id>.md`）

内置场景位于 `castrun/scenes/`（`plan`、`check`、`review`、`ask`、`scout`）。在 `~/.castrun/scenes/<id>.md` 放置同名或新 `<id>.md` 即可覆写或新增场景。

### 文件格式

```markdown
---
no: 6
name: 安全审计
say: 对当前仓库或改动做只读安全风险排查
gist: 识别越权、注入、密钥泄漏等高危点
when: 上线前或涉及鉴权/数据边界改动时
access: read
effort: high
max_rounds: 2
prefer: claude cursor
models: claude=opus cursor=auto
diff: true
task: 仅基于真实代码与 diff 指出可验证的安全问题，附 path:line
after: 拿到审计意见后，主控必须逐条回源码核实复现路径，再决定是否修复，不要未验证直接改代码。
---
首轮提示词正文（写给外援模型的角色、原则与输出结构）...

=== 再来一轮 ===
续聊（--resume）时追加的提示词引导...
```

要点：
- `access` 在 `cast` 引擎中**必须为 `read`**（非 `read` 会在执行前被拒绝）；
- `=== 再来一轮 ===` 为可选分隔符：之前为首轮提示词，之后用于 `cast <scene> ... --resume <run_id>` 多轮追问；
- `diff: true` 会默认采集未提交改动（或配合 `--diff [BASE]`）；
- `after` 会在输出末尾作为「主控核实指引」提醒主控复核。

## 2. 接入自定义 Agent（`~/.castrun/agents.json`）

仓库内置注册表定义了主流 CLI 与 ACP 工具（`antigravity`、`cursor`、`claude`、`codex`、`codebuddy`、`gemini-cli`、`grok`、`opencode`、`hermes`、`pi`、`dsh`、`qwen` 等）。在 `~/.castrun/agents.json` 中可覆写已有工具字段或新增自定义 Agent（与内置表浅合并）：

```jsonc
{
  "my-acp-agent": {
    "name": "My Custom Agent",
    "transport": "acp",
    "command": ["my-agent", "--acp"],
    "binary": "my-agent",
    "login": "my-agent login",
    "default_tracks": ["default"],
    "strip_env": ["INTERNAL_SESSION_VAR"],
    "extra_paths": ["~/.local/share/my-agent/bin"]
  }
}
```

- `transport` 支持 `"acp"`（标准 ACP stdio 协议）、`"cli"`（内置适配器）或 `"plugin"`（用户本地自定义 `BaseRunner` 插件）；
- 若需要接入自定义非 ACP 工具，可在 `~/.castrun/runners/<id>.py` 放置继承 `BaseRunner` 的适配器，或在 `~/.castrun/agents.json` 中通过 `"runner": "path/to/adapter.py[:ClassName]"` 显式指定；
- `default_tracks` 控制默认允许参与的赛道（`default` / `hard` / `planner` 或自定义赛道名）。

## 3. 工具探测与场景偏好命令行

### 探测本地可用 Agent

```bash
castrun discover           # 仅列出本机已安装的 Agent、传输协议、赛道与冷却状态
castrun discover --all     # 列出全部注册表工具（含未安装及登录方式）
castrun discover --json    # 结构化 JSON 输出
```

### 持久化调整场景偏好（写入 `~/.castrun/cast-prefs.json`）

```bash
# 设置指定场景的首选顺序、按 worker 指定模型、以及默认思考档位（low / medium / high）
castrun cast set plan --prefer cursor,antigravity --model cursor:auto --effort high

# 重置单个场景或全部场景的自定义偏好
castrun cast reset plan
castrun cast reset
```

## 4. 多席会诊预设（`cast_panels`）与内置视角（Lens）

在 `~/.castrun/config.json` 中可通过 `cast_panels` 为 `--panel`（自动模式）配置固定席位预设；查找优先级为 `"<track>:<scene>"` → `"<track>"` → `"<scene>"` → `"default"`：

```json
{
  "cast_panels": {
    "default:review": ["antigravity:gemini-pro#skeptic", "cursor#invariant"],
    "restricted": "lenses",
    "plan": "antigravity#pragmatic,claude#challenger",
    "default": ["antigravity", "cursor"]
  }
}
```

- 取值支持 `"lenses"`（单主力双视角盲跑）、逗号分隔的席位串或席位数组（2–4 席，语法 `worker[:model][#lens]`）；未配置时自动按三层阶梯（跨模型家族 → 同工具跨配额池 → 跨渠道 → 单模型双视角）组盘。
- 4 个内置只读视角（Lens）：
  - `skeptic`（悲观漏洞与回归猎手）：主动构造反例、极端输入、并发竞态与未覆盖分支。
  - `invariant`（架构边界与不变量审计）：核查跨模块契约、状态一致性、只读/权限边界与调用链约束。
  - `pragmatic`（最小改动务实派）：优先复用现有基础设施，收敛最小变更面与低风险可验证路径。
  - `challenger`（隐藏假设挑战者）：质疑隐含前提与隐性耦合，给出结构不同的替代方案取舍。
- 场景默认双视角配对：`review` / `blast-radius` 为 `skeptic + invariant`；`plan` / `check` 为 `pragmatic + challenger`；其余场景为 `pragmatic + skeptic`。

## 5. 本地执行规则扩展（`~/.castrun/rules/executor.local.md`）

如需在内置 Worker 执行纪律之外追加个人或团队本地规则（不提交到 Git 仓库），可创建 `~/.castrun/rules/executor.local.md`。加载内置执行规则时，若该文件存在且非空，会自动追加到规则末尾；缺失或仅含空白时不会影响默认规则。
