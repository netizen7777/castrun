# CastRun

在 Antigravity IDE、Cursor 或 VS Code 的编辑器区打开 CastRun 监控页签。底部状态栏常驻入口：有任务在跑时只点亮角标并显示数量，默认不抢占当前编辑焦点。

## 命令

- `CastRun: Open Monitor`：在当前编辑器组打开或聚焦监控页签。
- `CastRun: Open Monitor to the Side`：在旁边分屏打开监控页签。

## 配置

| 设置 | 默认 | 说明 |
| --- | --- | --- |
| `castrun.repoPath` | `~/.castrun/runtime/current` | 运行时或仓库路径，并注入子进程 `PYTHONPATH` |
| `castrun.pythonPath` | 空 | 为空时使用 `${repoPath}/.venv/bin/python`，否则 `python3` |
| `castrun.homeDir` | 空 | 覆盖 `~/.castrun` |
| `castrun.openFileColumn` | `beside` | Diff 文件在旁边分屏或当前组打开 |
| `castrun.autoOpenOnNewRun` | `false` | 为 `true` 时才在新任务出现时弹开页签 |

## 构建与打包

本仓库不提交前端与扩展构建产物，打包前先构建 UI 与扩展（`install.sh` 也会自动调用构建）：

```bash
pnpm --dir ui install && pnpm --dir ui run build
pnpm --dir ide-extension install && pnpm --dir ide-extension run build
bash ide-extension/scripts/install.sh --package-only
```

产物为 `ide-extension/castrun-ide-1.5.0.vsix`（随版本号同步）。需要安装时去掉 `--package-only`，或加上 `--target antigravity|cursor|code|codebuddy|all`（默认 `antigravity`）。
