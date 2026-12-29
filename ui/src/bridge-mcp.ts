import {
  App,
  applyDocumentTheme,
  applyHostFonts,
  applyHostStyleVariables,
} from '@modelcontextprotocol/ext-apps';
import {z} from 'zod';
import {
  getUiVersion,
  isLocalAdminLocation,
  parseControlState,
  parsePauseWritesResult,
  parseReplyTaskResult,
  parseRollbackRunResult,
  parseWorkspaceContext,
  workspaceContextFromInput,
  type AdminStreamSnapshot,
  type ArchiveListOptions,
  type ArchiveListResult,
  type ArchivePinResult,
  type ArchivePurgePayload,
  type ArchivePurgeResult,
  type ArchiveQueryOptions,
  type ArchiveRestoreResult,
  type ArchiveRunPayload,
  type ArchiveRunResult,
  type ArchiveScanResult,
  type ArchiveSummary,
  type ControlState,
  type EventSubscriptionOptions,
  type HandoffMode,
  type HandoffOptions,
  type HandoffResult,
  type HostAppCallbacks,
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
import {detectHost} from './helpers.ts';
import {t} from './i18n/index.ts';
import {
  normalizeMonitorConfig,
  parseMonitorFocusDirective,
  parseOverlayAuthorizeResult,
  parseOverlayDiagnostics,
} from './monitor-config.ts';

const ToggleAuxRespSchema = z.object({isError: z.boolean().optional()}).passthrough();
const MCP_VIEW_STATE_KEY = 'castrun:monitor:view-state:v1';

function readLocalViewState(): PersistedViewState | undefined {
  try {
    const raw = typeof window !== 'undefined' ? window.localStorage?.getItem(MCP_VIEW_STATE_KEY) : null;
    if (!raw) return undefined;
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' ? (parsed as PersistedViewState) : undefined;
  } catch {
    return undefined;
  }
}

function writeLocalViewState(state: PersistedViewState): void {
  try {
    if (typeof window !== 'undefined') {
      window.localStorage?.setItem(MCP_VIEW_STATE_KEY, JSON.stringify(state));
    }
  } catch {
    // Ignore storage errors in sandboxed iframes
  }
}

async function copyTextInBrowser(text: string): Promise<{ok: boolean; message?: string}> {
  if (typeof navigator !== 'undefined' && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
    try {
      await navigator.clipboard.writeText(text);
      return {ok: true};
    } catch {
      // Fall through to execCommand fallback
    }
  }
  if (typeof document !== 'undefined' && document.body && typeof document.createElement === 'function') {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', 'true');
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    ta.style.pointerEvents = 'none';
    document.body.appendChild(ta);
    ta.select();
    try {
      const ok = typeof document.execCommand === 'function' && document.execCommand('copy');
      if (ok) return {ok: true};
    } catch {
      // Ignore execCommand failure
    } finally {
      ta.remove();
    }
  }
  return {ok: false, message: t('bridge.clipboard.browser_unsupported')};
}

interface AcceptanceSessionResponse {
  ok?: boolean;
  conversation_id?: unknown;
  project_id?: unknown;
  target_project_label?: unknown;
  target_project_id?: unknown;
  reason?: unknown;
  error?: unknown;
}

function localizeHandoffReason(reason: string | undefined, error: string | undefined): string {
  if (reason === 'project_id_unresolved' || reason === 'project_unresolved') {
    return t('bridge.mcp.handoff_reason_project_unresolved');
  }
  if (reason === 'ls_unreachable') {
    return t('bridge.mcp.handoff_reason_ls_unreachable');
  }
  return error?.trim() || reason?.trim() || t('bridge.mcp.handoff_reason_ls_unreachable');
}

export async function executeMcpHandoff(
  deps: {
    callServerTool: <T>(name: string, args: Record<string, unknown>) => Promise<T>;
    sendHostMessage: (prompt: string) => Promise<unknown>;
  },
  runId: string,
  handoffPrompt: string,
  options?: HandoffOptions,
): Promise<HandoffResult> {
  let backendReason: string | undefined;
  let backendError: string | undefined;
  let targetProjectLabel = options?.targetProjectLabel?.trim() || undefined;

  if (options?.allowHostFallback !== true) {
    try {
      const res = await deps.callServerTool<AcceptanceSessionResponse | null>(
        'app_create_acceptance_session',
        {run_id: runId, prompt: handoffPrompt},
      );
      const convId = typeof res?.conversation_id === 'string' ? res.conversation_id.trim() : '';
      const projId =
        typeof res?.project_id === 'string' && res.project_id.trim()
          ? res.project_id.trim()
          : typeof res?.target_project_id === 'string' && res.target_project_id.trim()
            ? res.target_project_id.trim()
            : undefined;
      const respLabel =
        typeof res?.target_project_label === 'string' && res.target_project_label.trim()
          ? res.target_project_label.trim()
          : undefined;
      if (respLabel) targetProjectLabel = respLabel;

      if (res?.ok === true && convId) {
        const project = targetProjectLabel || options?.targetWorkspace?.trim() || projId || runId;
        return {
          ok: true,
          conversationId: convId,
          ...(projId ? {projectId: projId} : {}),
          ...(targetProjectLabel ? {targetProjectLabel} : {}),
          message: t('bridge.mcp.handoff_started_in_project', {project, id: convId}),
        };
      }
      backendReason = typeof res?.reason === 'string' && res.reason.trim() ? res.reason.trim() : undefined;
      backendError = typeof res?.error === 'string' && res.error.trim() ? res.error.trim() : undefined;
    } catch (err) {
      backendReason = 'ls_unreachable';
      backendError = String(err);
    }
  }

  if (options?.isSameWorkspace === true || options?.allowHostFallback === true) {
    try {
      await deps.sendHostMessage(handoffPrompt);
      return {ok: true, message: t('bridge.mcp.handoff_started')};
    } catch (err) {
      return {ok: false, message: t('bridge.mcp.handoff_failed', {error: String(err)})};
    }
  }

  const target = targetProjectLabel || options?.targetWorkspace?.trim() || runId;
  const host = options?.hostProjectLabel?.trim() || '—';
  const reason = backendReason || 'ls_unreachable';
  return {
    ok: false,
    workspaceMismatch: true,
    reason,
    ...(targetProjectLabel ? {targetProjectLabel} : {}),
    message: t('bridge.mcp.handoff_workspace_mismatch', {
      target,
      host,
      reason: localizeHandoffReason(backendReason, backendError),
    }),
  };
}

export function extractOriginFromSearch(search: string | null | undefined): string | null {
  if (typeof search !== 'string' || !search.trim()) return null;
  try {
    const params = new URLSearchParams(search.startsWith('?') ? search.slice(1) : search);
    const val = params.get('origin')?.trim();
    return val || null;
  } catch {
    return null;
  }
}

export function withOriginParam(url: string, origin: string | null | undefined): string {
  const cleanOrigin = typeof origin === 'string' ? origin.trim() : '';
  if (!cleanOrigin) return url;
  const qIdx = url.indexOf('?');
  const basePath = qIdx >= 0 ? url.slice(0, qIdx) : url;
  const rawQuery = qIdx >= 0 ? url.slice(qIdx + 1) : '';
  const params = new URLSearchParams(rawQuery);
  if (!params.has('origin')) {
    params.set('origin', cleanOrigin);
  }
  const qs = params.toString();
  return qs ? `${basePath}?${qs}` : basePath;
}

export function createAdminHttpBridge(originOverride?: string | null): MonitorHostBridge {
  const hostKind = detectHost(typeof navigator !== 'undefined' ? navigator.userAgent : '');
  const originParam =
    originOverride !== undefined
      ? (originOverride ? originOverride.trim() || null : null)
      : extractOriginFromSearch(typeof window !== 'undefined' ? window.location?.search : '');
  let csrfToken: string | null = null;
  let themeBound = false;

  function syncBrowserTheme(): void {
    if (typeof document === 'undefined' || typeof window === 'undefined') return;
    if (typeof window.matchMedia !== 'function') {
      document.documentElement.dataset.theme = 'light';
      return;
    }
    const mql = window.matchMedia('(prefers-color-scheme: dark)');
    const apply = (dark: boolean) => {
      document.documentElement.dataset.theme = dark ? 'dark' : 'light';
    };
    apply(mql.matches);
    if (!themeBound) {
      themeBound = true;
      const listener = (ev: MediaQueryListEvent) => apply(ev.matches);
      if (typeof mql.addEventListener === 'function') {
        mql.addEventListener('change', listener);
      } else if (typeof mql.addListener === 'function') {
        mql.addListener(listener);
      }
    }
  }

  async function extractResponseError(resp: Response): Promise<string> {
    try {
      const data = (await resp.json()) as Record<string, unknown>;
      if (typeof data?.error === 'string' && data.error.trim()) return data.error.trim();
      if (typeof data?.message === 'string' && data.message.trim()) return data.message.trim();
    } catch {
      // Ignore non-JSON error body
    }
    return `HTTP ${resp.status}`;
  }

  async function apiGetJson<T>(url: string): Promise<T> {
    const targetUrl = withOriginParam(url, originParam);
    const resp = await fetch(targetUrl, {
      method: 'GET',
      credentials: 'same-origin',
      headers: {Accept: 'application/json'},
    });
    if (!resp.ok) {
      throw new Error(await extractResponseError(resp));
    }
    const data = (await resp.json()) as T;
    if (data && typeof data === 'object' && 'csrf_token' in data) {
      const token = (data as Record<string, unknown>).csrf_token;
      if (typeof token === 'string' && token.trim()) {
        csrfToken = token.trim();
      }
    }
    return data;
  }

  async function ensureCsrfToken(forceRefresh = false): Promise<string> {
    if (csrfToken && !forceRefresh) return csrfToken;
    const statePayload = await apiGetJson<Record<string, unknown>>('/api/state?limit=1');
    const token = typeof statePayload.csrf_token === 'string' ? statePayload.csrf_token.trim() : '';
    if (!token) {
      throw new Error(t('bridge.admin.csrf_missing'));
    }
    csrfToken = token;
    return token;
  }

  async function apiWriteJson<T>(
    method: 'POST' | 'PATCH',
    url: string,
    body: Record<string, unknown>,
  ): Promise<T> {
    const targetUrl = withOriginParam(url, originParam);
    let token = await ensureCsrfToken(false);
    let resp = await fetch(targetUrl, {
      method,
      credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
        'X-CSRF-Token': token,
      },
      body: JSON.stringify(body),
    });
    if (resp.status === 403) {
      token = await ensureCsrfToken(true);
      resp = await fetch(targetUrl, {
        method,
        credentials: 'same-origin',
        headers: {
          'Content-Type': 'application/json',
          Accept: 'application/json',
          'X-CSRF-Token': token,
        },
        body: JSON.stringify(body),
      });
    }
    if (!resp.ok) {
      throw new Error(await extractResponseError(resp));
    }
    return (await resp.json()) as T;
  }

  function apiPostJson<T>(url: string, body: Record<string, unknown>): Promise<T> {
    return apiWriteJson<T>('POST', url, body);
  }

  function apiPatchJson<T>(url: string, body: Record<string, unknown>): Promise<T> {
    return apiWriteJson<T>('PATCH', url, body);
  }

  function buildStateQueryUrl(args: Record<string, unknown>): string {
    const params = new URLSearchParams();
    if (typeof args.limit === 'number' && Number.isFinite(args.limit)) {
      params.set('limit', String(args.limit));
    }
    if (typeof args.workspace_file === 'string' && args.workspace_file.trim()) {
      params.set('workspace_file', args.workspace_file.trim());
    }
    if (Array.isArray(args.workspace_folders)) {
      for (const folder of args.workspace_folders) {
        if (typeof folder === 'string' && folder.trim()) {
          params.append('workspace_folders', folder.trim());
        }
      }
    }
    const qs = params.toString();
    return qs ? `/api/state?${qs}` : '/api/state';
  }

  function buildArchiveQueryUrl(basePath: string, opts?: ArchiveQueryOptions): string {
    const params = new URLSearchParams();
    if (opts?.workspace && opts.workspace.trim()) params.set('workspace', opts.workspace.trim());
    if (opts?.include_repo) params.set('include_repo', '1');
    if (opts?.all_origins) params.set('all_origins', '1');
    if (opts?.origin && opts.origin.trim()) params.set('origin', opts.origin.trim());
    const qs = params.toString();
    return qs ? `${basePath}?${qs}` : basePath;
  }

  function buildArchiveListUrl(opts?: ArchiveListOptions): string {
    const params = new URLSearchParams();
    if (opts?.type && opts.type.trim()) params.set('type', opts.type.trim());
    if (opts?.workspace && opts.workspace.trim()) params.set('workspace', opts.workspace.trim());
    if (opts?.q && opts.q.trim()) params.set('q', opts.q.trim());
    if (typeof opts?.pinned === 'boolean') params.set('pinned', opts.pinned ? '1' : '0');
    if (opts?.all_origins) params.set('all_origins', '1');
    if (opts?.origin && opts.origin.trim()) params.set('origin', opts.origin.trim());
    const qs = params.toString();
    return qs ? `/api/archive/list?${qs}` : '/api/archive/list';
  }

  return {
    hostKind,
    getHandoffMode(): HandoffMode {
      return 'copy';
    },
    async connect(_callbacks: HostAppCallbacks): Promise<void> {
      syncBrowserTheme();
      try {
        await ensureCsrfToken(false);
      } catch {
        // Non-fatal: refreshAll will retry /api/state and surface any error banner
      }
    },
    async callTool<T>(name: string, args: Record<string, unknown>): Promise<T> {
      if (name === 'app_list_runs') {
        return apiGetJson<T>(buildStateQueryUrl(args));
      }
      if (name === 'app_get_run_detail') {
        const runId = encodeURIComponent(String(args.run_id ?? ''));
        return apiGetJson<T>(`/api/runs/${runId}`);
      }
      if (name === 'app_get_task_diff') {
        const runId = encodeURIComponent(String(args.run_id ?? ''));
        const taskId = encodeURIComponent(String(args.task_id ?? ''));
        return apiGetJson<T>(`/api/runs/${runId}/tasks/${taskId}/diff`);
      }
      if (name === 'app_get_handoff') {
        const runId = encodeURIComponent(String(args.run_id ?? ''));
        return apiGetJson<T>(`/api/runs/${runId}/handoff`);
      }
      if (name === 'app_create_acceptance_session') {
        const runId = encodeURIComponent(String(args.run_id ?? ''));
        const body: Record<string, unknown> = {};
        if (typeof args.prompt === 'string') body.prompt = args.prompt;
        return apiPostJson<T>(`/api/runs/${runId}/acceptance-session`, body);
      }
      if (name === 'app_list_external_sessions') {
        const rawAge = args.max_age_seconds;
        const qs = typeof rawAge === 'number' && Number.isFinite(rawAge)
          ? `?max_age_seconds=${encodeURIComponent(String(rawAge))}`
          : '';
        return apiGetJson<T>(`/api/external-sessions${qs}`);
      }
      if (name === 'app_kill_run') {
        const runId = encodeURIComponent(String(args.run_id ?? ''));
        return apiPostJson<T>(`/api/runs/${runId}/kill`, {});
      }
      if (name === 'app_reply_task') {
        const runId = encodeURIComponent(String(args.run_id ?? ''));
        const taskId = encodeURIComponent(String(args.task_id ?? ''));
        const body: Record<string, unknown> = {};
        if (typeof args.answer === 'string') body.answer = args.answer;
        if (typeof args.option_id === 'string') body.option_id = args.option_id;
        if (args.abort !== undefined) body.abort = Boolean(args.abort);
        if (args.escalate !== undefined) body.escalate = Boolean(args.escalate);
        return apiPostJson<T>(`/api/runs/${runId}/tasks/${taskId}/reply`, body);
      }
      if (name === 'app_get_control_state') {
        return apiGetJson<T>('/api/state?limit=1');
      }
      if (name === 'app_set_pause_writes') {
        return apiPostJson<T>('/api/pause', {
          paused: Boolean(args.paused),
          reason: typeof args.reason === 'string' ? args.reason : '',
        });
      }
      if (name === 'app_rollback_run') {
        return apiPostJson<T>('/api/rollback', {
          run_id: String(args.run_id ?? ''),
          ...(typeof args.task_id === 'string' && args.task_id.trim() ? {task_id: args.task_id.trim()} : {}),
          ...(typeof args.repo === 'string' && args.repo.trim() ? {repo: args.repo.trim()} : {}),
        });
      }
      if (name === 'app_get_monitor_config') {
        return apiGetJson<T>('/api/monitor/config');
      }
      if (name === 'app_update_monitor_config') {
        const patch =
          args.patch && typeof args.patch === 'object' && !Array.isArray(args.patch)
            ? (args.patch as Record<string, unknown>)
            : args;
        return apiPatchJson<T>('/api/monitor/config', patch);
      }
      if (name === 'app_reset_monitor_config') {
        return apiPostJson<T>('/api/monitor/config/reset', {});
      }
      if (name === 'app_get_overlay_diagnostics') {
        return apiGetJson<T>('/api/monitor/overlay/diagnostics');
      }
      if (name === 'app_authorize_overlay_host') {
        return apiPostJson<T>('/api/monitor/overlay/authorize', {
          host: String(args.host ?? ''),
        });
      }
      if (name === 'app_consume_monitor_focus') {
        return apiPostJson<T>('/api/monitor/focus/consume', {});
      }
      throw new Error(`Unsupported local admin tool: ${name}`);
    },
    async getControlState(): Promise<ControlState> {
      const payload = await apiGetJson<Record<string, unknown>>('/api/state?limit=1');
      return parseControlState(payload, true);
    },
    async setPauseWrites(paused: boolean, reason = ''): Promise<PauseWritesResult> {
      const payload = await apiPostJson<Record<string, unknown>>('/api/pause', {
        paused: Boolean(paused),
        reason: String(reason || ''),
      });
      return parsePauseWritesResult(payload);
    },
    async rollbackRun(runId: string, taskId?: string, repo?: string): Promise<RollbackRunResult> {
      const payload = await apiPostJson<Record<string, unknown>>('/api/rollback', {
        run_id: runId,
        ...(taskId && taskId.trim() ? {task_id: taskId.trim()} : {}),
        ...(repo && repo.trim() ? {repo: repo.trim()} : {}),
      });
      return parseRollbackRunResult(payload);
    },
    async replyTask(
      runId: string,
      taskId: string,
      payload: ReplyTaskPayload,
    ): Promise<ReplyTaskResult> {
      const raw = await apiPostJson<Record<string, unknown>>(
        `/api/runs/${encodeURIComponent(runId)}/tasks/${encodeURIComponent(taskId)}/reply`,
        payload as unknown as Record<string, unknown>,
      );
      return parseReplyTaskResult(raw);
    },
    async getMonitorConfig(): Promise<MonitorConfig> {
      const payload = await apiGetJson<unknown>('/api/monitor/config');
      return normalizeMonitorConfig(payload);
    },
    async updateMonitorConfig(patch: MonitorConfigPatch): Promise<MonitorConfig> {
      const payload = await apiPatchJson<unknown>(
        '/api/monitor/config',
        patch as unknown as Record<string, unknown>,
      );
      return normalizeMonitorConfig(payload);
    },
    async resetMonitorConfig(): Promise<MonitorConfig> {
      const payload = await apiPostJson<unknown>('/api/monitor/config/reset', {});
      return normalizeMonitorConfig(payload);
    },
    async getOverlayDiagnostics(): Promise<OverlayDiagnostics> {
      const payload = await apiGetJson<unknown>('/api/monitor/overlay/diagnostics');
      return parseOverlayDiagnostics(payload);
    },
    async authorizeOverlayHost(host: OverlayHostId): Promise<OverlayAuthorizeResult> {
      const payload = await apiPostJson<unknown>('/api/monitor/overlay/authorize', {host});
      return parseOverlayAuthorizeResult(payload, host);
    },
    async consumeMonitorFocus(): Promise<MonitorFocusDirective | null> {
      const payload = await apiPostJson<unknown>('/api/monitor/focus/consume', {});
      return parseMonitorFocusDirective(payload);
    },
    async getArchiveSummary(opts?: ArchiveQueryOptions): Promise<ArchiveSummary> {
      return apiGetJson<ArchiveSummary>(buildArchiveQueryUrl('/api/archive/summary', opts));
    },
    async scanArchive(opts?: ArchiveQueryOptions): Promise<ArchiveScanResult> {
      return apiGetJson<ArchiveScanResult>(buildArchiveQueryUrl('/api/archive/scan', opts));
    },
    async listArchive(opts?: ArchiveListOptions): Promise<ArchiveListResult> {
      return apiGetJson<ArchiveListResult>(buildArchiveListUrl(opts));
    },
    async previewArchivedRun(runId: string, origin?: string): Promise<Record<string, unknown>> {
      const base = `/api/archive/runs/${encodeURIComponent(runId)}/preview`;
      const url = origin && origin.trim() ? `${base}?origin=${encodeURIComponent(origin.trim())}` : base;
      return apiGetJson<Record<string, unknown>>(url);
    },
    async getArchivedTaskDiff(
      runId: string,
      taskId: string,
      origin?: string,
    ): Promise<Record<string, unknown>> {
      const base = `/api/archive/runs/${encodeURIComponent(runId)}/tasks/${encodeURIComponent(taskId)}/diff`;
      const url = origin && origin.trim() ? `${base}?origin=${encodeURIComponent(origin.trim())}` : base;
      return apiGetJson<Record<string, unknown>>(url);
    },
    async runArchive(payload: ArchiveRunPayload): Promise<ArchiveRunResult> {
      return apiPostJson<ArchiveRunResult>(
        '/api/archive/run',
        payload as unknown as Record<string, unknown>,
      );
    },
    async restoreArchive(id: string, origin?: string): Promise<ArchiveRestoreResult> {
      const body: Record<string, unknown> = {id};
      if (origin && origin.trim()) body.origin = origin.trim();
      return apiPostJson<ArchiveRestoreResult>('/api/archive/restore', body);
    },
    async purgeArchive(payload: ArchivePurgePayload): Promise<ArchivePurgeResult> {
      return apiPostJson<ArchivePurgeResult>(
        '/api/archive/purge',
        payload as unknown as Record<string, unknown>,
      );
    },
    async setArchivePin(id: string, pinned: boolean, origin?: string): Promise<ArchivePinResult> {
      const body: Record<string, unknown> = {id, pinned: Boolean(pinned)};
      if (origin && origin.trim()) body.origin = origin.trim();
      return apiPostJson<ArchivePinResult>('/api/archive/pin', body);
    },
    async loadMermaidBundle(): Promise<string> {
      const res = await fetch('/assets/mermaid.js', {cache: 'force-cache'});
      if (!res.ok) {
        throw new Error(`HTTP ${res.status} loading /assets/mermaid.js`);
      }
      return await res.text();
    },
    async loadKatexBundle(): Promise<string> {
      const res = await fetch('/assets/katex.js', {cache: 'force-cache'});
      if (!res.ok) {
        throw new Error(`HTTP ${res.status} loading /assets/katex.js`);
      }
      return await res.text();
    },
    subscribeEvents(options: EventSubscriptionOptions): () => void {
      if (typeof EventSource === 'undefined') {
        return () => {};
      }
      const params = new URLSearchParams({limit: '30'});
      if (options.runId && options.runId.trim()) {
        params.set('run_id', options.runId.trim());
      }
      if (originParam) {
        params.set('origin', originParam);
      }
      const es = new EventSource(`/api/events?${params.toString()}`);
      const onStateEvent = (ev: Event) => {
        const msgEvent = ev as MessageEvent<string>;
        if (!msgEvent.data) return;
        try {
          const parsed = JSON.parse(msgEvent.data) as AdminStreamSnapshot;
          options.onState(parsed);
        } catch {
          // Ignore malformed event payload
        }
      };
      const onConfigUpdatedEvent = (ev: Event) => {
        const msgEvent = ev as MessageEvent<string>;
        if (!msgEvent.data) return;
        try {
          const parsed = JSON.parse(msgEvent.data) as Record<string, unknown>;
          const rawCfg = parsed && typeof parsed === 'object' && 'config' in parsed ? parsed.config : parsed;
          options.onConfigUpdated?.(normalizeMonitorConfig(rawCfg));
        } catch {
          // Ignore malformed event payload
        }
      };
      const onFocusEvent = (ev: Event) => {
        const msgEvent = ev as MessageEvent<string>;
        if (!msgEvent.data) return;
        try {
          const parsed = JSON.parse(msgEvent.data) as unknown;
          const focus = parseMonitorFocusDirective(parsed);
          if (focus) options.onFocus?.(focus);
        } catch {
          // Ignore malformed event payload
        }
      };
      es.addEventListener('state', onStateEvent);
      es.addEventListener('config_updated', onConfigUpdatedEvent);
      es.addEventListener('focus', onFocusEvent);
      es.onopen = () => {
        options.onOpen?.();
      };
      es.onerror = (err) => {
        options.onError?.(err);
      };
      return () => {
        es.removeEventListener('state', onStateEvent);
        es.removeEventListener('config_updated', onConfigUpdatedEvent);
        es.removeEventListener('focus', onFocusEvent);
        es.close();
      };
    },
    async openFile(absPath: string): Promise<{ok: boolean; message?: string}> {
      return {ok: false, message: t('bridge.admin.open_file_unsupported', {path: absPath})};
    },
    async copyText(text: string): Promise<{ok: boolean; message?: string}> {
      return copyTextInBrowser(text);
    },
    async performHandoff(
      _runId: string,
      handoffPrompt: string,
      _options?: HandoffOptions,
    ): Promise<HandoffResult> {
      const res = await copyTextInBrowser(handoffPrompt);
      if (res.ok) {
        return {ok: true, message: t('bridge.admin.handoff_copied')};
      }
      return res;
    },
    async openExternal(url: string): Promise<{ok: boolean; message?: string}> {
      if (!/^https?:\/\//i.test(url)) {
        return {ok: false, message: t('bridge.external.http_only', {url})};
      }
      if (typeof window !== 'undefined' && typeof window.open === 'function') {
        window.open(url, '_blank', 'noopener,noreferrer');
        return {ok: true};
      }
      return {ok: false, message: t('bridge.external.unsupported', {url})};
    },
    loadViewState: readLocalViewState,
    saveViewState: writeLocalViewState,
  };
}

export function createMcpBridge(): MonitorHostBridge {
  if (typeof window !== 'undefined' && isLocalAdminLocation(window.location)) {
    return createAdminHttpBridge();
  }

  const hostKind = detectHost(navigator.userAgent);
  const app = new App({name: 'CastRun Monitor', version: getUiVersion() || '0.0.0'}, {});

  async function callToolRaw<T>(name: string, args: Record<string, unknown>): Promise<T> {
    const res = await app.callServerTool({name, arguments: args});
    if (res.isError) {
      const txt = res.content?.map((c) => ('text' in c ? c.text : '')).join(' ') || 'Tool error';
      throw txt;
    }
    return (res.structuredContent ?? null) as T;
  }

  return {
    hostKind,
    getHandoffMode(): HandoffMode {
      const caps = app.getHostCapabilities();
      const canSendMessage = Boolean((caps as Record<string, unknown> | undefined)?.message);
      return canSendMessage ? 'new-session' : 'none';
    },
    async connect(callbacks: HostAppCallbacks): Promise<void> {
      app.ontoolinput = ({arguments: args}) => {
        if (args && typeof args === 'object') {
          const rec = args as Record<string, unknown>;
          callbacks.onToolInput?.(rec);
          if ('workspace' in rec) {
            const wsCtx = workspaceContextFromInput(rec.workspace);
            if (wsCtx) callbacks.onWorkspaceContext?.(wsCtx);
          }
        }
      };
      app.ontoolresult = (result) => {
        const sc = result.structuredContent;
        if (sc && typeof sc === 'object') {
          const obj = sc as Record<string, unknown>;
          if ('workspace_context' in obj || 'workspaceContext' in obj) {
            const wsCtx = parseWorkspaceContext(obj.workspace_context ?? obj.workspaceContext);
            if (wsCtx) callbacks.onWorkspaceContext?.(wsCtx);
          }
        }
        callbacks.onToolResult?.(sc);
      };
      app.onhostcontextchanged = (ctx) => {
        if (ctx.theme) applyDocumentTheme(ctx.theme);
        if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
        if (ctx.styles?.css?.fonts) applyHostFonts(ctx.styles.css.fonts);
        if (typeof ctx.locale === 'string' && ctx.locale.trim()) {
          callbacks.onHostCommand?.({type: 'hostLocale', locale: ctx.locale.trim()});
        }
      };
      await app.connect();
      const ctx = app.getHostContext();
      if (ctx?.theme) applyDocumentTheme(ctx.theme);
      if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
      if (ctx?.styles?.css?.fonts) applyHostFonts(ctx.styles.css.fonts);
      if (typeof ctx?.locale === 'string' && ctx.locale.trim()) {
        callbacks.onHostCommand?.({type: 'hostLocale', locale: ctx.locale.trim()});
      }
    },
    callTool: callToolRaw,
    async getControlState(): Promise<ControlState> {
      try {
        const raw = await callToolRaw<Record<string, unknown>>('app_get_control_state', {});
        return parseControlState(raw, true);
      } catch {
        return parseControlState(null, false);
      }
    },
    async setPauseWrites(paused: boolean, reason = ''): Promise<PauseWritesResult> {
      const raw = await callToolRaw<Record<string, unknown>>('app_set_pause_writes', {
        paused: Boolean(paused),
        reason: String(reason || ''),
      });
      return parsePauseWritesResult(raw);
    },
    async rollbackRun(runId: string, taskId?: string, repo?: string): Promise<RollbackRunResult> {
      const args: Record<string, unknown> = {run_id: runId};
      if (taskId && taskId.trim()) args.task_id = taskId.trim();
      if (repo && repo.trim()) args.repo = repo.trim();
      const raw = await callToolRaw<Record<string, unknown>>('app_rollback_run', args);
      return parseRollbackRunResult(raw);
    },
    async replyTask(
      runId: string,
      taskId: string,
      payload: ReplyTaskPayload,
    ): Promise<ReplyTaskResult> {
      const raw = await callToolRaw<Record<string, unknown>>('app_reply_task', {
        run_id: runId,
        task_id: taskId,
        ...payload,
      });
      return parseReplyTaskResult(raw);
    },
    async getMonitorConfig(): Promise<MonitorConfig> {
      const raw = await callToolRaw<unknown>('app_get_monitor_config', {});
      return normalizeMonitorConfig(raw);
    },
    async updateMonitorConfig(patch: MonitorConfigPatch): Promise<MonitorConfig> {
      const raw = await callToolRaw<unknown>('app_update_monitor_config', {patch});
      return normalizeMonitorConfig(raw);
    },
    async resetMonitorConfig(): Promise<MonitorConfig> {
      const raw = await callToolRaw<unknown>('app_reset_monitor_config', {});
      return normalizeMonitorConfig(raw);
    },
    async getOverlayDiagnostics(): Promise<OverlayDiagnostics> {
      const raw = await callToolRaw<unknown>('app_get_overlay_diagnostics', {});
      return parseOverlayDiagnostics(raw);
    },
    async authorizeOverlayHost(host: OverlayHostId): Promise<OverlayAuthorizeResult> {
      const raw = await callToolRaw<unknown>('app_authorize_overlay_host', {host});
      return parseOverlayAuthorizeResult(raw, host);
    },
    async consumeMonitorFocus(): Promise<MonitorFocusDirective | null> {
      const raw = await callToolRaw<unknown>('app_consume_monitor_focus', {});
      return parseMonitorFocusDirective(raw);
    },
    async loadMermaidBundle(): Promise<string> {
      const raw = await callToolRaw<{ok?: boolean; js?: string}>('app_load_mermaid_bundle', {});
      return typeof raw?.js === 'string' ? raw.js : '';
    },
    async loadKatexBundle(): Promise<string> {
      const raw = await callToolRaw<{ok?: boolean; js?: string}>('app_load_katex_bundle', {});
      return typeof raw?.js === 'string' ? raw.js : '';
    },
    async openFile(absPath: string): Promise<{ok: boolean; message?: string}> {
      const normalized = absPath.startsWith('/') ? absPath : `/${absPath}`;
      const uri = `file://${encodeURI(normalized)}`;
      try {
        const res = await app.request(
          {
            method: 'com.google.antigravity/toggle-aux-pane',
            params: {tabType: 'fileView', uri},
          } as never,
          ToggleAuxRespSchema,
        );
        if (res?.isError) {
          return {ok: false, message: t('bridge.mcp.open_file_aux_failed', {path: absPath})};
        }
        return {ok: true};
      } catch {
        return {ok: false, message: t('bridge.mcp.open_file_unsupported', {path: absPath})};
      }
    },
    async performHandoff(
      runId: string,
      handoffPrompt: string,
      options?: HandoffOptions,
    ): Promise<HandoffResult> {
      return executeMcpHandoff(
        {
          callServerTool: callToolRaw,
          sendHostMessage: (prompt) =>
            app.sendMessage({
              role: 'user',
              content: [{type: 'text', text: prompt}],
              _meta: {'com.google.antigravity/message': {target: 'new'}},
            } as never),
        },
        runId,
        handoffPrompt,
        options,
      );
    },
    async openExternal(url: string): Promise<{ok: boolean; message?: string}> {
      if (!/^https?:\/\//i.test(url)) {
        return {ok: false, message: t('bridge.external.http_only', {url})};
      }
      try {
        const caps = app.getHostCapabilities();
        if (caps?.openLinks) {
          const res = await app.openLink({url});
          if (res?.isError) {
            return {ok: false, message: t('bridge.external.host_rejected', {url})};
          }
          return {ok: true};
        }
        if (typeof window !== 'undefined' && typeof window.open === 'function') {
          window.open(url, '_blank', 'noopener,noreferrer');
          return {ok: true};
        }
        return {ok: false, message: t('bridge.external.unsupported', {url})};
      } catch (err) {
        return {ok: false, message: t('bridge.external.failed', {error: String(err)})};
      }
    },
    loadViewState: readLocalViewState,
    saveViewState: writeLocalViewState,
  };
}
