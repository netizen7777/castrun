import {
  parseControlState,
  parsePauseWritesResult,
  parseReplyTaskResult,
  parseRollbackRunResult,
  parseWorkspaceContext,
  resolveVsCodeTheme,
  type ControlState,
  type HostAppCallbacks,
  type HostCommand,
  type MonitorConfig,
  type MonitorConfigPatch,
  type MonitorFocusDirective,
  type MonitorHostBridge,
  type OverlayAuthorizeResult,
  type OverlayDiagnostics,
  type OverlayHostId,
  type PauseWritesResult,
  type PersistedViewState,
  type ReplyTaskPayload,
  type ReplyTaskResult,
  type RollbackRunResult,
} from './bridge.ts';
import {t} from './i18n/index.ts';
import {
  normalizeMonitorConfig,
  parseMonitorFocusDirective,
  parseOverlayAuthorizeResult,
  parseOverlayDiagnostics,
} from './monitor-config.ts';

interface VsCodeApi {
  postMessage(message: unknown): void;
  getState(): unknown;
  setState(state: unknown): void;
}

declare function acquireVsCodeApi(): VsCodeApi;

interface PendingResult {
  ok: boolean;
  data?: unknown;
  message?: string;
  error?: string;
}

const RPC_TIMEOUT_MS = 15000;

export function parseVsCodeHostCommand(raw: unknown): HostCommand | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const cmd = raw as Record<string, unknown>;
  if (cmd.type === 'focusRun' && typeof cmd.runId === 'string' && cmd.runId.trim()) {
    const rawTaskId = typeof cmd.taskId === 'string' ? cmd.taskId : typeof cmd.task_id === 'string' ? cmd.task_id : '';
    const taskId = rawTaskId.trim();
    return taskId
      ? {type: 'focusRun', runId: cmd.runId.trim(), taskId}
      : {type: 'focusRun', runId: cmd.runId.trim()};
  }
  if (cmd.type === 'openSettings') {
    const tab = typeof cmd.tab === 'string' && cmd.tab.trim() ? cmd.tab.trim() : undefined;
    return tab ? {type: 'openSettings', tab} : {type: 'openSettings'};
  }
  if (cmd.type === 'configUpdated') {
    return {type: 'configUpdated', config: normalizeMonitorConfig(cmd.config)};
  }
  if (cmd.type === 'refresh') {
    return {type: 'refresh'};
  }
  if (cmd.type === 'workspaceContext') {
    const ctx = parseWorkspaceContext(cmd.context);
    return ctx ? {type: 'workspaceContext', context: ctx} : null;
  }
  if (cmd.type === 'hostLocale' && typeof cmd.locale === 'string' && cmd.locale.trim()) {
    return {type: 'hostLocale', locale: cmd.locale.trim()};
  }
  return null;
}

export function createVsCodeBridge(): MonitorHostBridge {
  const vscode = acquireVsCodeApi();
  document.documentElement.dataset.host = 'ide';
  document.documentElement.dataset.surface = 'vscode-tab';

  const pending = new Map<number, {resolve: (value: PendingResult) => void; timer: number}>();
  let nextId = 1;
  let callbacks: HostAppCallbacks = {};
  let themeObserver: MutationObserver | null = null;

  function syncTheme(): void {
    document.documentElement.dataset.theme = resolveVsCodeTheme(document.body?.className ?? '');
  }

  function ensureThemeSync(): void {
    syncTheme();
    if (themeObserver || !document.body) return;
    themeObserver = new MutationObserver(() => syncTheme());
    themeObserver.observe(document.body, {attributes: true, attributeFilter: ['class']});
  }

  function send(message: Record<string, unknown>): Promise<PendingResult> {
    const id = nextId++;
    return new Promise((resolve) => {
      const timer = window.setTimeout(() => {
        pending.delete(id);
        resolve({ok: false, error: t('bridge.vscode.rpc_timeout')});
      }, RPC_TIMEOUT_MS);
      pending.set(id, {resolve, timer});
      vscode.postMessage({...message, id});
    });
  }

  window.addEventListener('message', (event: MessageEvent) => {
    const msg = event.data as {
      type?: string;
      id?: number;
      ok?: boolean;
      data?: unknown;
      error?: string;
      message?: string;
      command?: {type?: string; runId?: string; context?: unknown};
    };
    if (!msg || typeof msg !== 'object') return;
    if ((msg.type === 'rpcResult' || msg.type === 'actionResult') && typeof msg.id === 'number') {
      const slot = pending.get(msg.id);
      if (!slot) return;
      window.clearTimeout(slot.timer);
      pending.delete(msg.id);
      slot.resolve({
        ok: Boolean(msg.ok),
        data: msg.data,
        error: typeof msg.error === 'string' ? msg.error : undefined,
        message: typeof msg.message === 'string' ? msg.message : undefined,
      });
      return;
    }
    if (msg.type === 'hostCommand' && msg.command) {
      const parsed = parseVsCodeHostCommand(msg.command);
      if (!parsed) return;
      if (parsed.type === 'workspaceContext') {
        callbacks.onWorkspaceContext?.(parsed.context);
      } else {
        callbacks.onHostCommand?.(parsed);
      }
    }
  });

  ensureThemeSync();

  async function callToolRpc<T>(name: string, args: Record<string, unknown>): Promise<T> {
    const res = await send({type: 'rpc', method: name, params: args});
    if (!res.ok) throw res.error || 'Tool error';
    return (res.data ?? null) as T;
  }

  return {
    hostKind: 'ide',
    getHandoffMode: () => 'copy',
    async connect(next: HostAppCallbacks): Promise<void> {
      callbacks = next;
      ensureThemeSync();
      vscode.postMessage({type: 'ready'});
    },
    callTool: callToolRpc,
    async getControlState(): Promise<ControlState> {
      try {
        const raw = await callToolRpc<Record<string, unknown>>('app_get_control_state', {});
        return parseControlState(raw, true);
      } catch {
        return parseControlState(null, false);
      }
    },
    async setPauseWrites(paused: boolean, reason = ''): Promise<PauseWritesResult> {
      const raw = await callToolRpc<Record<string, unknown>>('app_set_pause_writes', {
        paused: Boolean(paused),
        reason: String(reason || ''),
      });
      return parsePauseWritesResult(raw);
    },
    async rollbackRun(runId: string, taskId?: string, repo?: string): Promise<RollbackRunResult> {
      const args: Record<string, unknown> = {run_id: runId};
      if (taskId && taskId.trim()) args.task_id = taskId.trim();
      if (repo && repo.trim()) args.repo = repo.trim();
      const raw = await callToolRpc<Record<string, unknown>>('app_rollback_run', args);
      return parseRollbackRunResult(raw);
    },
    async replyTask(
      runId: string,
      taskId: string,
      payload: ReplyTaskPayload,
    ): Promise<ReplyTaskResult> {
      const raw = await callToolRpc<Record<string, unknown>>('app_reply_task', {
        run_id: runId,
        task_id: taskId,
        ...payload,
      });
      return parseReplyTaskResult(raw);
    },
    async getMonitorConfig(): Promise<MonitorConfig> {
      const raw = await callToolRpc<unknown>('app_get_monitor_config', {});
      return normalizeMonitorConfig(raw);
    },
    async updateMonitorConfig(patch: MonitorConfigPatch): Promise<MonitorConfig> {
      const raw = await callToolRpc<unknown>('app_update_monitor_config', {patch});
      return normalizeMonitorConfig(raw);
    },
    async resetMonitorConfig(): Promise<MonitorConfig> {
      const raw = await callToolRpc<unknown>('app_reset_monitor_config', {});
      return normalizeMonitorConfig(raw);
    },
    async getOverlayDiagnostics(): Promise<OverlayDiagnostics> {
      const raw = await callToolRpc<unknown>('app_get_overlay_diagnostics', {});
      return parseOverlayDiagnostics(raw);
    },
    async authorizeOverlayHost(host: OverlayHostId): Promise<OverlayAuthorizeResult> {
      const raw = await callToolRpc<unknown>('app_authorize_overlay_host', {host});
      return parseOverlayAuthorizeResult(raw, host);
    },
    async consumeMonitorFocus(): Promise<MonitorFocusDirective | null> {
      const raw = await callToolRpc<unknown>('app_consume_monitor_focus', {});
      return parseMonitorFocusDirective(raw);
    },
    async openFile(absPath: string): Promise<{ok: boolean; message?: string}> {
      const res = await send({type: 'openFile', path: absPath});
      return {ok: res.ok, message: res.message || (res.ok ? undefined : res.error)};
    },
    async performHandoff(runId: string, handoffPrompt: string): Promise<{ok: boolean; message?: string}> {
      const res = await send({type: 'copyHandoff', runId, text: handoffPrompt});
      return {ok: res.ok, message: res.message || (res.ok ? undefined : res.error)};
    },
    async copyText(text: string): Promise<{ok: boolean; message?: string}> {
      const res = await send({type: 'copyText', text});
      return {ok: res.ok, message: res.message || (res.ok ? undefined : res.error)};
    },
    async openExternal(url: string): Promise<{ok: boolean; message?: string}> {
      if (!/^https?:\/\//i.test(url)) {
        return {ok: false, message: t('bridge.external.http_only', {url})};
      }
      const res = await send({type: 'openExternal', url});
      return {ok: res.ok, message: res.message || (res.ok ? undefined : res.error)};
    },
    loadViewState(): PersistedViewState | undefined {
      const raw = vscode.getState();
      if (!raw || typeof raw !== 'object') return undefined;
      return raw as PersistedViewState;
    },
    saveViewState(state: PersistedViewState): void {
      vscode.setState(state);
    },
  };
}
