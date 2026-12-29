import {t} from './i18n/index.ts';
import type {
  MonitorConfig,
  MonitorConfigPatch,
  MonitorFocusDirective,
  OverlayAuthorizeResult,
  OverlayDiagnostics,
  OverlayHostId,
  RetentionConfig,
  RetentionPresetId,
  RetentionPresetValues,
} from './monitor-config.ts';

export type {
  MonitorConfig,
  MonitorConfigPatch,
  MonitorFocusDirective,
  OverlayAuthorizeResult,
  OverlayDiagnostics,
  OverlayHostId,
  RetentionConfig,
  RetentionPresetId,
  RetentionPresetValues,
} from './monitor-config.ts';

export type HandoffMode = 'new-session' | 'copy' | 'none';
export type DiffViewMode = 'unified' | 'split';
export type ScopeMode = 'workspace' | 'all';

declare const __CASTRUN_UI_VERSION__: string | undefined;

export interface VersionSnapshot {
  runtimeVersion: string;
  uiVersion: string;
  extensionVersion: string;
  surface: string;
}

export interface VersionEntry {
  key: 'runtime' | 'ui' | 'extension';
  label: string;
  version: string;
  normalized: string;
}

export interface VersionStatus {
  primaryVersion: string;
  hasMismatch: boolean;
  mismatchDetail: string;
  copyText: string;
  entries: VersionEntry[];
}

export function getUiVersion(): string {
  try {
    if (typeof __CASTRUN_UI_VERSION__ === 'string') {
      return __CASTRUN_UI_VERSION__.trim();
    }
  } catch {
    // Guard against ReferenceError in unbundled Node test environments
  }
  return '';
}

export function getExtensionVersion(doc?: Document | null): string {
  const targetDoc = doc === undefined ? (typeof document !== 'undefined' ? document : null) : doc;
  if (!targetDoc || typeof targetDoc.querySelector !== 'function') return '';
  const el = targetDoc.querySelector('script[data-extension-version]');
  const raw = el?.getAttribute?.('data-extension-version');
  return typeof raw === 'string' ? raw.trim() : '';
}

export function normalizeVersionForCompare(v: string): string {
  const cleaned = String(v ?? '').trim().replace(/^[vV]+/, '').trim().toLowerCase();
  if (!cleaned) return '';
  const match = cleaned.match(
    /^(\d+(?:\.\d+)*)(?:[-._]?(alpha|a|beta|b|rc|c|pre|preview|dev|post)[-._]?(\d+)?)?$/,
  );
  if (!match) return cleaned;
  const base = match[1];
  const rawTag = match[2];
  const rawNum = match[3];
  if (!rawTag) return base;
  let canonicalTag: string;
  if (rawTag === 'a' || rawTag === 'alpha') {
    canonicalTag = 'alpha';
  } else if (rawTag === 'b' || rawTag === 'beta') {
    canonicalTag = 'beta';
  } else if (rawTag === 'rc' || rawTag === 'c' || rawTag === 'pre' || rawTag === 'preview') {
    canonicalTag = 'rc';
  } else {
    canonicalTag = rawTag;
  }
  if (rawNum !== undefined && rawNum !== '') {
    return `${base}-${canonicalTag}.${parseInt(rawNum, 10)}`;
  }
  return `${base}-${canonicalTag}`;
}

export function computeVersionStatus(snapshot: VersionSnapshot): VersionStatus {
  const runtimeVersion = typeof snapshot.runtimeVersion === 'string' ? snapshot.runtimeVersion.trim() : '';
  const uiVersion = typeof snapshot.uiVersion === 'string' ? snapshot.uiVersion.trim() : '';
  const extensionVersion = typeof snapshot.extensionVersion === 'string' ? snapshot.extensionVersion.trim() : '';
  const surface = typeof snapshot.surface === 'string' ? snapshot.surface.trim() : '';

  const primaryVersion = runtimeVersion || uiVersion || '';
  const entries: VersionEntry[] = [
    {
      key: 'runtime',
      label: 'Runtime',
      version: runtimeVersion,
      normalized: normalizeVersionForCompare(runtimeVersion),
    },
    {
      key: 'ui',
      label: 'Monitor UI',
      version: uiVersion,
      normalized: normalizeVersionForCompare(uiVersion),
    },
    {
      key: 'extension',
      label: 'IDE Extension',
      version: extensionVersion,
      normalized: normalizeVersionForCompare(extensionVersion),
    },
  ];

  const nonEmptyEntries = entries.filter((entry) => entry.normalized !== '');
  const uniqueNormalized = new Set(nonEmptyEntries.map((entry) => entry.normalized));
  const hasMismatch = uniqueNormalized.size > 1;
  const mismatchDetail = hasMismatch
    ? nonEmptyEntries.map((entry) => `${entry.label} ${entry.version}`).join(' / ')
    : '';

  const lines = [
    'CastRun Versions',
    `Runtime: ${runtimeVersion || 'N/A'}`,
    `Monitor UI: ${uiVersion || 'N/A'}`,
    `IDE Extension: ${extensionVersion || 'N/A'}`,
    `Surface: ${surface || 'N/A'}`,
  ];
  if (hasMismatch && mismatchDetail) {
    lines.push(`Mismatch: ${mismatchDetail}`);
  }

  return {
    primaryVersion,
    hasMismatch,
    mismatchDetail,
    copyText: lines.join('\n'),
    entries,
  };
}

export interface HandoffOptions {
  isSameWorkspace?: boolean;
  allowHostFallback?: boolean;
  targetWorkspace?: string;
  targetProjectLabel?: string;
  hostProjectLabel?: string;
}

export interface HandoffResult {
  ok: boolean;
  message?: string;
  conversationId?: string;
  projectId?: string;
  targetProjectLabel?: string;
  reason?: string;
  workspaceMismatch?: boolean;
}

export interface WorkspaceContext {
  workspaceFile: string | null;
  workspaceFolders: string[];
  label: string | null;
  matchedProjectKeys: string[];
  matchedPaths: string[];
}

export type HostCommand =
  | {type: 'focusRun'; runId: string; taskId?: string}
  | {type: 'openSettings'; tab?: string}
  | {type: 'configUpdated'; config: MonitorConfig}
  | {type: 'refresh'}
  | {type: 'workspaceContext'; context: WorkspaceContext}
  | {type: 'hostLocale'; locale: string};

export interface HostAppCallbacks {
  onToolInput?: (args: Record<string, unknown>) => void;
  onToolResult?: (structuredContent: unknown) => void;
  onHostCommand?: (cmd: HostCommand) => void;
  onWorkspaceContext?: (context: WorkspaceContext) => void;
}

export interface PersistedViewState {
  selectedRunId?: string;
  selectedTaskId?: string;
  activeTab?: 'timeline' | 'diff' | 'logs';
  hideThinking?: boolean;
  autoRefresh?: boolean;
  diffViewMode?: DiffViewMode;
  scopeMode?: ScopeMode;
  projectFilter?: string;
  officeOpen?: boolean;
  officeDock?: 'top' | 'bottom';
  officeHeight?: number;
  officeHeightAuto?: boolean;
  officeScope?: 'run' | 'global';
  officeShowExternal?: boolean;
}

function cleanStringList(raw: unknown): string[] {
  if (!Array.isArray(raw)) return [];
  const out: string[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    if (typeof item !== 'string') continue;
    const trimmed = item.trim();
    if (!trimmed || seen.has(trimmed)) continue;
    seen.add(trimmed);
    out.push(trimmed);
  }
  return out;
}

function cleanNullableString(raw: unknown): string | null {
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim();
  return trimmed || null;
}

function pathBasename(rawPath: string): string {
  const cleaned = rawPath.replace(/[\\/]+$/, '');
  if (!cleaned) return rawPath;
  const idx = Math.max(cleaned.lastIndexOf('/'), cleaned.lastIndexOf('\\'));
  return idx >= 0 ? cleaned.slice(idx + 1) : cleaned;
}

export function parseWorkspaceContext(raw: unknown): WorkspaceContext | null {
  if (!raw || typeof raw !== 'object') return null;
  const obj = raw as Record<string, unknown>;
  const workspaceFile = cleanNullableString(obj.workspaceFile ?? obj.workspace_file);
  const workspaceFolders = cleanStringList(obj.workspaceFolders ?? obj.workspace_folders);
  const label = cleanNullableString(obj.label ?? obj.workspace_label);
  const matchedProjectKeys = cleanStringList(obj.matchedProjectKeys ?? obj.matched_project_keys);
  const matchedPaths = cleanStringList(obj.matchedPaths ?? obj.matched_paths);
  return {
    workspaceFile,
    workspaceFolders,
    label,
    matchedProjectKeys,
    matchedPaths,
  };
}

export function workspaceContextFromInput(rawWorkspace: unknown): WorkspaceContext | null {
  const val = cleanNullableString(rawWorkspace);
  if (!val) return null;
  if (val.endsWith('.code-workspace')) {
    const base = pathBasename(val);
    const label = base.slice(0, -'.code-workspace'.length) || base;
    return {
      workspaceFile: val,
      workspaceFolders: [],
      label,
      matchedProjectKeys: [],
      matchedPaths: [],
    };
  }
  if (val.includes('/') || val.includes('\\') || val.startsWith('~') || val.startsWith('file://')) {
    return {
      workspaceFile: null,
      workspaceFolders: [val],
      label: pathBasename(val) || val,
      matchedProjectKeys: [],
      matchedPaths: [],
    };
  }
  return {
    workspaceFile: val,
    workspaceFolders: [],
    label: val,
    matchedProjectKeys: [`ws:${val}`],
    matchedPaths: [],
  };
}

export function hasWorkspaceContext(ctx: WorkspaceContext | null | undefined): boolean {
  if (!ctx) return false;
  return Boolean(
    ctx.workspaceFile
    || ctx.workspaceFolders.length > 0
    || ctx.matchedProjectKeys.length > 0
    || ctx.matchedPaths.length > 0,
  );
}

export interface PauseWritesState {
  paused: boolean;
  reason: string;
  updated_at: string | null;
}

export interface ActiveResourceLock {
  lock: string;
  run_id: string;
  run_name?: string;
  task_id: string;
  worker?: string;
  model?: string;
  started_at?: number | null;
}

export interface ControlState {
  supported: boolean;
  pause_writes: PauseWritesState;
  active_locks: ActiveResourceLock[];
  csrf_token?: string;
  runtimeVersion: string;
}

export interface PauseWritesResult {
  ok: boolean;
  pause_writes: PauseWritesState;
  message?: string;
}

export interface RollbackItemResult {
  task_id: string;
  repo: string;
  checkpoint_path?: string;
  restored: boolean;
  pre_rollback_checkpoint?: string | null;
  head_sha?: string | null;
  branch?: string | null;
  restored_stash?: boolean;
  restored_untracked_count?: number;
  error?: string | null;
}

export interface RollbackRunResult {
  run_id: string;
  task_id?: string | null;
  repo?: string | null;
  ok: boolean;
  rolled_back_count: number;
  results: RollbackItemResult[];
  errors: string[];
}

export interface QuestionOption {
  id: string;
  label: string;
  recommended?: boolean;
}

export interface TaskQuestion {
  ask_id: string;
  round: number;
  question: string;
  context?: string;
  options: QuestionOption[];
  allow_free_text: boolean;
  asked_at?: string;
  answer?: string | null;
  selected_option?: string | null;
  replied_at?: string | null;
  replied_by?: string | null;
}

export interface ReplyTaskPayload {
  answer?: string;
  option_id?: string;
  abort?: boolean;
  escalate?: boolean;
}

export interface ReplyTaskResult {
  ok: boolean;
  run_id: string;
  task_id: string;
  action: string;
  status: string;
  runner_pid?: number | null;
  error?: string;
}

export interface AdminStreamSnapshot {
  origin?: string;
  runs?: unknown[];
  detail?: unknown;
  pause_writes?: unknown;
  active_locks?: unknown;
  resource_locks?: unknown;
  timestamp?: number;
}

export interface EventSubscriptionOptions {
  runId?: string;
  onState: (snapshot: AdminStreamSnapshot) => void;
  onConfigUpdated?: (config: MonitorConfig) => void;
  onFocus?: (focus: MonitorFocusDirective) => void;
  onOpen?: () => void;
  onError?: (err: unknown) => void;
}

export interface TaskCheckpointLike {
  repo: string;
  created_at?: string | null;
  was_dirty?: boolean;
}

export interface RollbackTaskCandidate {
  task_id: string;
  status: string;
  checkpoints?: TaskCheckpointLike[];
  rolled_back?: boolean;
}

export interface RollbackRunCandidate<T extends RollbackTaskCandidate = RollbackTaskCandidate> {
  run_id?: string;
  status: string;
  tasks: readonly T[];
}

const DEFAULT_PAUSE_WRITES_STATE: PauseWritesState = {
  paused: false,
  reason: '',
  updated_at: null,
};

function isActiveRunOrTaskStatus(status: string | undefined | null): boolean {
  return status === 'queued' || status === 'running' || status === 'pending';
}

export function isLocalAdminLocation(
  loc: {protocol?: string | null; hostname?: string | null} | null | undefined,
): boolean {
  if (!loc) return false;
  const proto = (loc.protocol || '').trim().toLowerCase();
  const host = (loc.hostname || '').trim().toLowerCase();
  if (proto !== 'http:') return false;
  return host === '127.0.0.1' || host === 'localhost' || host === '::1' || host === '[::1]';
}

export function parsePauseWritesState(raw: unknown): PauseWritesState {
  if (!raw || typeof raw !== 'object') {
    return {...DEFAULT_PAUSE_WRITES_STATE};
  }
  const obj = raw as Record<string, unknown>;
  const updatedAt = typeof obj.updated_at === 'string' && obj.updated_at.trim()
    ? obj.updated_at.trim()
    : null;
  return {
    paused: Boolean(obj.paused),
    reason: typeof obj.reason === 'string' ? obj.reason.trim() : '',
    updated_at: updatedAt,
  };
}

export function parseActiveResourceLocks(raw: unknown): ActiveResourceLock[] {
  if (!Array.isArray(raw)) return [];
  const out: ActiveResourceLock[] = [];
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    const obj = item as Record<string, unknown>;
    const lock = typeof obj.lock === 'string' ? obj.lock.trim() : '';
    const runId = typeof obj.run_id === 'string' ? obj.run_id.trim() : '';
    const taskId = typeof obj.task_id === 'string' ? obj.task_id.trim() : '';
    if (!lock) continue;
    out.push({
      lock,
      run_id: runId,
      run_name: typeof obj.run_name === 'string' ? obj.run_name : undefined,
      task_id: taskId,
      worker: typeof obj.worker === 'string' ? obj.worker : undefined,
      model: typeof obj.model === 'string' ? obj.model : undefined,
      started_at: typeof obj.started_at === 'number' ? obj.started_at : null,
    });
  }
  return out;
}

export function parseControlState(raw: unknown, supported = true): ControlState {
  if (!raw || typeof raw !== 'object') {
    return {
      supported,
      pause_writes: {...DEFAULT_PAUSE_WRITES_STATE},
      active_locks: [],
      runtimeVersion: '',
    };
  }
  const obj = raw as Record<string, unknown>;
  const pauseRaw = obj.pause_writes && typeof obj.pause_writes === 'object' ? obj.pause_writes : obj;
  const locksRaw = obj.active_locks ?? obj.resource_locks;
  const csrfToken = typeof obj.csrf_token === 'string' && obj.csrf_token.trim()
    ? obj.csrf_token.trim()
    : undefined;
  const runtimeVersion = typeof obj.runtime_version === 'string' ? obj.runtime_version.trim() : '';
  return {
    supported,
    pause_writes: parsePauseWritesState(pauseRaw),
    active_locks: parseActiveResourceLocks(locksRaw),
    csrf_token: csrfToken,
    runtimeVersion,
  };
}

export function parsePauseWritesResult(raw: unknown): PauseWritesResult {
  const obj = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {};
  const pauseRaw = obj.pause_writes && typeof obj.pause_writes === 'object' ? obj.pause_writes : obj;
  const pauseState = parsePauseWritesState(pauseRaw);
  const ok = typeof obj.ok === 'boolean' ? obj.ok : true;
  const message = typeof obj.message === 'string' && obj.message.trim() ? obj.message.trim() : undefined;
  return {ok, pause_writes: pauseState, message};
}

export function parseRollbackRunResult(raw: unknown): RollbackRunResult {
  const obj = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {};
  const rawResults = Array.isArray(obj.results) ? obj.results : [];
  const results: RollbackItemResult[] = [];
  for (const item of rawResults) {
    if (!item || typeof item !== 'object') continue;
    const rec = item as Record<string, unknown>;
    results.push({
      task_id: typeof rec.task_id === 'string' ? rec.task_id : '',
      repo: typeof rec.repo === 'string' ? rec.repo : '',
      checkpoint_path: typeof rec.checkpoint_path === 'string' ? rec.checkpoint_path : undefined,
      restored: Boolean(rec.restored),
      pre_rollback_checkpoint: typeof rec.pre_rollback_checkpoint === 'string' ? rec.pre_rollback_checkpoint : null,
      head_sha: typeof rec.head_sha === 'string' ? rec.head_sha : null,
      branch: typeof rec.branch === 'string' ? rec.branch : null,
      restored_stash: Boolean(rec.restored_stash),
      restored_untracked_count: typeof rec.restored_untracked_count === 'number' ? rec.restored_untracked_count : 0,
      error: typeof rec.error === 'string' ? rec.error : null,
    });
  }
  const errors = Array.isArray(obj.errors)
    ? obj.errors.filter((e): e is string => typeof e === 'string' && e.trim().length > 0)
    : [];
  const rolledBackCount = typeof obj.rolled_back_count === 'number'
    ? obj.rolled_back_count
    : results.filter((r) => r.restored).length;
  return {
    run_id: typeof obj.run_id === 'string' ? obj.run_id : '',
    task_id: typeof obj.task_id === 'string' ? obj.task_id : null,
    repo: typeof obj.repo === 'string' ? obj.repo : null,
    ok: typeof obj.ok === 'boolean' ? obj.ok : rolledBackCount > 0 && errors.length === 0,
    rolled_back_count: rolledBackCount,
    results,
    errors,
  };
}

export function parseTaskQuestion(raw: unknown): TaskQuestion | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const obj = raw as Record<string, unknown>;
  const askId = typeof obj.ask_id === 'string' ? obj.ask_id.trim() : '';
  const question = typeof obj.question === 'string' ? obj.question.trim() : '';
  if (!askId || !question) return null;
  const round =
    typeof obj.round === 'number' && Number.isFinite(obj.round) && obj.round >= 1
      ? Math.floor(obj.round)
      : 1;
  const context =
    typeof obj.context === 'string' && obj.context.trim() ? obj.context.trim() : undefined;
  const rawOptions = Array.isArray(obj.options) ? obj.options : [];
  const options: QuestionOption[] = [];
  for (const item of rawOptions) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) continue;
    const rec = item as Record<string, unknown>;
    const id = typeof rec.id === 'string' ? rec.id.trim() : '';
    const label = typeof rec.label === 'string' ? rec.label.trim() : '';
    if (!id || !label) continue;
    options.push({
      id,
      label,
      recommended: Boolean(rec.recommended),
    });
  }
  const allowFreeText = typeof obj.allow_free_text === 'boolean' ? obj.allow_free_text : true;
  const askedAt =
    typeof obj.asked_at === 'string' && obj.asked_at.trim() ? obj.asked_at.trim() : undefined;
  const answer = typeof obj.answer === 'string' ? obj.answer : null;
  const selectedOption =
    typeof obj.selected_option === 'string' && obj.selected_option.trim()
      ? obj.selected_option.trim()
      : null;
  const repliedAt =
    typeof obj.replied_at === 'string' && obj.replied_at.trim() ? obj.replied_at.trim() : null;
  const repliedBy =
    typeof obj.replied_by === 'string' && obj.replied_by.trim() ? obj.replied_by.trim() : null;
  return {
    ask_id: askId,
    round,
    question,
    ...(context ? {context} : {}),
    options,
    allow_free_text: allowFreeText,
    ...(askedAt ? {asked_at: askedAt} : {}),
    answer,
    selected_option: selectedOption,
    replied_at: repliedAt,
    replied_by: repliedBy,
  };
}

export function parseReplyTaskResult(raw: unknown): ReplyTaskResult {
  const obj = raw && typeof raw === 'object' && !Array.isArray(raw) ? (raw as Record<string, unknown>) : {};
  const error = typeof obj.error === 'string' && obj.error.trim() ? obj.error.trim() : undefined;
  const ok = typeof obj.ok === 'boolean' ? obj.ok : !error;
  const runnerPid =
    typeof obj.runner_pid === 'number' && Number.isFinite(obj.runner_pid) ? obj.runner_pid : null;
  return {
    ok,
    run_id: typeof obj.run_id === 'string' ? obj.run_id : '',
    task_id: typeof obj.task_id === 'string' ? obj.task_id : '',
    action: typeof obj.action === 'string' ? obj.action : '',
    status: typeof obj.status === 'string' ? obj.status : '',
    runner_pid: runnerPid,
    ...(error ? {error} : {}),
  };
}

export function canRollbackTask(task: RollbackTaskCandidate | null | undefined): boolean {
  if (!task || isActiveRunOrTaskStatus(task.status) || task.rolled_back) return false;
  return Array.isArray(task.checkpoints) && task.checkpoints.length > 0;
}

export function collectRollbackableTasks<T extends RollbackTaskCandidate>(
  detail: RollbackRunCandidate<T> | null | undefined,
): T[] {
  if (!detail || isActiveRunOrTaskStatus(detail.status) || !Array.isArray(detail.tasks)) {
    return [];
  }
  return detail.tasks.filter((task) => canRollbackTask(task));
}

export function canRollbackRun(detail: RollbackRunCandidate | null | undefined): boolean {
  return collectRollbackableTasks(detail).length > 0;
}

export function formatRollbackBanner(report: RollbackRunResult): {tone: 'ok' | 'bad'; message: string} {
  if (report.ok) {
    const targets = report.results
      .filter((r) => r.restored)
      .map((r) => (r.task_id && r.repo ? `${r.task_id}/${r.repo}` : r.repo || r.task_id))
      .filter(Boolean);
    const targetText =
      targets.length > 0
        ? t('bridge.rollback.targets_wrap', {
            targets: targets.join(t('bridge.rollback.target_separator')),
          })
        : '';
    return {
      tone: 'ok',
      message: t('bridge.rollback.ok', {
        count: report.rolled_back_count,
        targets: targetText,
      }),
    };
  }
  const errDetail =
    report.errors.length > 0
      ? report.errors.join(t('bridge.rollback.error_separator'))
      : t('bridge.rollback.error_fallback');
  if (report.rolled_back_count > 0) {
    return {
      tone: 'bad',
      message: t('bridge.rollback.partial', {
        count: report.rolled_back_count,
        detail: errDetail,
      }),
    };
  }
  return {
    tone: 'bad',
    message: t('bridge.rollback.failed', {detail: errDetail}),
  };
}

export function mergeActiveResourceLocks(
  globalLocks: readonly ActiveResourceLock[],
  detail?: {run_id: string; run_name?: string; active_resource_locks?: readonly string[]} | null,
): ActiveResourceLock[] {
  if (globalLocks.length > 0) {
    return [...globalLocks];
  }
  const fallbackNames = Array.isArray(detail?.active_resource_locks) ? detail.active_resource_locks : [];
  return fallbackNames
    .map((name) => (typeof name === 'string' ? name.trim() : ''))
    .filter(Boolean)
    .map((lock) => ({
      lock,
      run_id: detail?.run_id || '',
      run_name: detail?.run_name,
      task_id: '',
    }));
}

export interface ArchiveSummary {
  candidate_count: number;
  reclaimable_bytes: number;
  purge_candidate_count: number;
  purge_bytes: number;
  blocked_count: number;
  repo_warning_count: number;
  archived_count: number;
  origin: string;
}

export interface ArchiveCandidate {
  item_id: string;
  id: string;
  kind: 'run' | 'plan' | 'repo_temp' | string;
  origin: string;
  path?: string;
  run_name?: string;
  status?: string;
  workspace?: string;
  updated_ts?: number;
  updated_at?: string;
  age_days?: number;
  threshold_days?: number;
  expired?: boolean;
  size_bytes: number;
  referencing_run_ids?: string[];
  blocked_reasons?: string[];
  eligible?: boolean;
}

export interface ArchiveBlockedItem extends ArchiveCandidate {
  blocked_reasons: string[];
}

export interface ArchiveEntry {
  item_id: string;
  id: string;
  kind: 'run' | 'plan' | 'repo_temp' | string;
  origin: string;
  archived_at: string;
  archive_path?: string;
  arc_root_name?: string;
  original_path?: string;
  workspace?: string;
  workspace_key?: string;
  repo_path?: string;
  run_name?: string;
  status?: string;
  original_size_bytes?: number;
  archive_size_bytes: number;
  pinned: boolean;
}

export interface ArchiveRepoWarning {
  path: string;
  rel_path?: string;
  repo_path?: string;
  origin?: string;
  age_days?: number;
  threshold_days?: number;
  size_bytes?: number;
  reason?: string;
  blocked_reasons?: string[];
}

export interface ArchiveScanResult {
  archive_candidates: ArchiveCandidate[];
  blocked: ArchiveBlockedItem[];
  purge_candidates: ArchiveEntry[];
  repo_tracked_warnings: ArchiveRepoWarning[];
  repo_temp_candidates?: ArchiveCandidate[];
  summary: ArchiveSummary;
}

export interface ArchiveQueryOptions {
  workspace?: string;
  include_repo?: boolean;
  all_origins?: boolean;
  origin?: string;
}

export interface ArchiveListOptions {
  type?: 'run' | 'plan' | 'repo_temp' | string;
  workspace?: string;
  q?: string;
  pinned?: boolean;
  all_origins?: boolean;
  origin?: string;
}

export interface ArchiveListResult {
  entries: ArchiveEntry[];
  total: number;
}

export interface ArchiveRunPayload {
  ids?: string[];
  dry_run?: boolean;
  origin?: string;
  all_origins?: boolean;
  type?: 'run' | 'plan' | 'all';
  workspace?: string;
}

export interface ArchiveRunResult {
  dry_run: boolean;
  archived?: ArchiveEntry[];
  skipped?: Array<Record<string, unknown>>;
  errors?: string[];
  origins?: Record<string, unknown>;
}

export interface ArchiveRestoreResult {
  ok?: boolean;
  item_id: string;
  id?: string;
  kind?: string;
  origin?: string;
  restored_path?: string;
}

export interface ArchivePurgePayload {
  ids?: string[];
  confirm: true;
  origin?: string;
  all_origins?: boolean;
}

export interface ArchivePurgeResult {
  purged?: Array<Record<string, unknown>>;
  skipped?: Array<Record<string, unknown>>;
  errors?: string[];
  origins?: Record<string, unknown>;
}

export interface ArchivePinResult {
  item_id: string;
  pinned: boolean;
  changed?: boolean;
  origin?: string;
}

export interface MonitorHostBridge {
  readonly hostKind: 'antigravity' | 'ide';
  getHandoffMode(): HandoffMode;
  connect(callbacks: HostAppCallbacks): Promise<void>;
  callTool<T>(name: string, args: Record<string, unknown>): Promise<T>;
  openFile(absPath: string): Promise<{ok: boolean; message?: string}>;
  performHandoff(
    runId: string,
    handoffPrompt: string,
    options?: HandoffOptions,
  ): Promise<HandoffResult>;
  copyText?(text: string): Promise<{ok: boolean; message?: string}>;
  openExternal?(url: string): Promise<{ok: boolean; message?: string}>;
  loadViewState?(): PersistedViewState | undefined;
  saveViewState?(state: PersistedViewState): void;
  getControlState?(): Promise<ControlState>;
  setPauseWrites?(paused: boolean, reason?: string): Promise<PauseWritesResult>;
  rollbackRun?(runId: string, taskId?: string, repo?: string): Promise<RollbackRunResult>;
  replyTask?(runId: string, taskId: string, payload: ReplyTaskPayload): Promise<ReplyTaskResult>;
  getMonitorConfig?(): Promise<MonitorConfig>;
  updateMonitorConfig?(patch: MonitorConfigPatch): Promise<MonitorConfig>;
  resetMonitorConfig?(): Promise<MonitorConfig>;
  getOverlayDiagnostics?(): Promise<OverlayDiagnostics>;
  authorizeOverlayHost?(host: OverlayHostId): Promise<OverlayAuthorizeResult>;
  consumeMonitorFocus?(): Promise<MonitorFocusDirective | null>;
  getArchiveSummary?(opts?: ArchiveQueryOptions): Promise<ArchiveSummary>;
  scanArchive?(opts?: ArchiveQueryOptions): Promise<ArchiveScanResult>;
  listArchive?(opts?: ArchiveListOptions): Promise<ArchiveListResult>;
  previewArchivedRun?(runId: string, origin?: string): Promise<Record<string, unknown>>;
  getArchivedTaskDiff?(runId: string, taskId: string, origin?: string): Promise<Record<string, unknown>>;
  runArchive?(payload: ArchiveRunPayload): Promise<ArchiveRunResult>;
  restoreArchive?(id: string, origin?: string): Promise<ArchiveRestoreResult>;
  purgeArchive?(payload: ArchivePurgePayload): Promise<ArchivePurgeResult>;
  setArchivePin?(id: string, pinned: boolean, origin?: string): Promise<ArchivePinResult>;
  loadMermaidBundle?(): Promise<string>;
  loadKatexBundle?(): Promise<string>;
  subscribeEvents?(options: EventSubscriptionOptions): () => void;
}

export function resolveVsCodeTheme(classListOrText: string): 'light' | 'dark' {
  const classes = classListOrText.split(/\s+/);
  if (classes.includes('vscode-light') || classes.includes('vscode-high-contrast-light')) {
    return 'light';
  }
  return 'dark';
}

export function handoffButtonLabel(mode: HandoffMode): string | null {
  if (mode === 'new-session') return t('bridge.handoff.new_session');
  if (mode === 'copy') return t('bridge.handoff.copy');
  return null;
}
