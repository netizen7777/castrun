import {
  canRollbackRun,
  canRollbackTask,
  collectRollbackableTasks,
  formatRollbackBanner,
  getExtensionVersion,
  getUiVersion,
  handoffButtonLabel,
  hasWorkspaceContext,
  mergeActiveResourceLocks,
  parseControlState,
  parseReplyTaskResult,
  parseTaskQuestion,
  parseWorkspaceContext,
  resolveVsCodeTheme,
  type ActiveResourceLock,
  type AdminStreamSnapshot,
  type ArchiveEntry,
  type ArchiveScanResult,
  type ArchiveSummary,
  type DiffViewMode,
  type HostCommand,
  type MonitorConfig,
  type MonitorConfigPatch,
  type MonitorFocusDirective,
  type MonitorHostBridge,
  type OverlayDiagnostics,
  type PauseWritesState,
  type ReplyTaskPayload,
  type ScopeMode,
  type TaskCheckpointLike,
  type TaskQuestion,
  type VersionSnapshot,
  type WorkspaceContext,
} from './bridge.ts';
import {
  createArchiveDrawer,
  formatBytes,
  openPurgeConfirmModal,
  renderArchivedOverviewCard,
  resolveBlockReasonLabel,
  type ArchiveDrawerController,
  type ArchiveDrawerTabId,
  type ArchivedOverviewEntry,
} from './archive-drawer.ts';
import {clearCopyStore, copyTextToClipboard, getCopyText, registerCopyText} from './clipboard.ts';
import {parseUnifiedDiff, renderDiffFileCard, type DiffFile} from './diff.ts';
import {
  buildTaskMetaDescriptors,
  computeEffectiveTotalTokens,
  countChangedFiles,
  doesRunMatchWorkspace,
  esc,
  filterRunsByScope,
  formatCostUsd,
  formatStepPreview,
  formatTokenCount,
  formatUsageCompactLabel,
  hasTaskTokenUsage,
  isLogSectionExpanded,
  isTaskMetaItemExpanded,
  isValidUsageNumber,
  originLabel,
  renderRoleBadgeHtml,
  renderTaskChipHtml,
  svgIcon,
  type IconName,
  type TaskMetaDescriptor,
} from './helpers.ts';
import {
  getUiLocale,
  resolveUiLocale,
  setUiLocale,
  t,
  type UiLocale,
} from './i18n/index.ts';
import {hydrateMathFormulas, setKatexBundleLoader} from './katex.ts';
import {
  createBootSplashController,
  renderPaneLoadingHtml,
  type BootSplashController,
} from './loading.ts';
import {renderLogHtml} from './logs.ts';
import {renderMarkdown, type MarkdownContext} from './markdown.ts';
import {getMermaidThemeSig, hydrateMermaidDiagrams, setMermaidBundleLoader} from './mermaid.ts';
import {
  DEFAULT_MONITOR_CONFIG,
  applyAppearanceToDocument,
  deepMergeMonitorConfig,
  mergeMonitorConfigPatches,
  normalizeMonitorConfig,
  normalizeViewTab,
  parseMonitorFocusDirective,
  resolveReducedMotion,
  type OfficeHeightMode,
  type ViewTab,
} from './monitor-config.ts';
import {hashString, reconcileKeyedList, type KeyedItem} from './reconcile.ts';
import {createSettingsDrawer, type SettingsDrawerController} from './settings.ts';
import {
  createOfficeDrawer,
  type OfficeDrawerController,
  type OfficeDrawerPrefs,
  type OfficeFpsMode,
} from './office/drawer.ts';
import type {OfficeDock, OfficeExternalSession, OfficeScope, OfficeTaskInput, OfficeTheme} from './office/types.ts';

interface TimelineItem {
  seq: number;
  source: string;
  kind: string;
  title: string;
  title_key?: string | null;
  title_params?: Record<string, unknown> | null;
  detail: string;
  timestamp?: string | null;
}

interface TaskDetail {
  task_id: string;
  status: string;
  worker: string;
  model: string;
  track: string;
  role?: string | null;
  role_label?: string | null;
  depends_on?: string[] | null;
  resource_locks?: string[] | null;
  read_only?: boolean | null;
  isolation: string;
  elapsed_seconds: number | null;
  session_id: string | null;
  fallback_from: string | null;
  changed_files: Record<string, string[]>;
  out_of_bounds_files: Record<string, string[]>;
  read_repo_violations: Record<string, string[]>;
  verify_cmd: string | null;
  verify_exit_code: number | null;
  verify_output: string;
  attempts: Array<Record<string, unknown>>;
  usage: Record<string, unknown>;
  error: string | null;
  response_summary: string;
  repo_roots: Record<string, string>;
  has_diff: boolean;
  checkpoints?: TaskCheckpointLike[];
  rolled_back?: boolean;
  pending_question?: unknown;
  ask_history?: unknown[];
  ask_count?: number;
  timeline: TimelineItem[];
}

interface ActiveTaskSummary {
  task_id: string;
  status: string;
  worker?: string | null;
  model?: string | null;
  role?: string | null;
  role_label?: string | null;
  read_only?: boolean | null;
  depends_on?: string[] | null;
  resource_locks?: string[] | null;
  fallback_from?: string | null;
  latest_kind?: string | null;
  latest_title?: string | null;
  latest_title_key?: string | null;
  latest_title_params?: Record<string, unknown> | null;
  elapsed_seconds?: number | null;
}

export interface UsageTotals {
  input_tokens?: number;
  cache_read_input_tokens?: number;
  cache_creation_input_tokens?: number;
  output_tokens?: number;
  thinking_tokens?: number;
  reasoning_tokens?: number;
  total_tokens?: number;
  total_cost_usd?: number;
  num_turns?: number;
}

export interface RunUsageWorkerBreakdown extends UsageTotals {
  worker: string;
  model: string;
  tasks: number;
}

export interface RunUsageSummary {
  has_usage: boolean;
  tasks_total: number;
  tasks_with_usage: number;
  tasks_unavailable?: number;
  totals: UsageTotals;
  by_worker?: RunUsageWorkerBreakdown[];
}

interface RunSummary {
  run_id: string;
  run_name: string;
  status: string;
  created_at: string;
  updated_at: string;
  runner_alive: boolean;
  task_count: number;
  completed_count: number;
  failed_count: number;
  needs_input_count?: number;
  needs_input_tasks?: Array<{task_id: string; question?: string; asked_at?: string}>;
  workers: string[];
  project_key?: string;
  project_label?: string;
  project_label_key?: string;
  project_path?: string;
  origin?: string;
  repos?: string[];
  active_tasks?: ActiveTaskSummary[];
  usage_summary?: RunUsageSummary | null;
  pinned?: boolean;
  has_uncleaned_worktree?: boolean;
}

interface RunDetail {
  run_id: string;
  run_name: string;
  status: string;
  runner_pid: number | null;
  runner_alive: boolean;
  needs_input_count?: number;
  notifications?: Record<string, unknown> | null;
  runner_log_tail?: string;
  project_key?: string;
  project_label?: string;
  project_label_key?: string;
  project_path?: string;
  repos?: string[];
  active_resource_locks?: string[];
  usage_summary?: RunUsageSummary | null;
  pinned?: boolean;
  has_uncleaned_worktree?: boolean;
  archived?: boolean;
  archive_meta?: ArchiveEntry | null;
  tasks: TaskDetail[];
}

interface TaskArtifacts {
  diff_patch: string;
  diff_truncated: boolean;
  stderr_logs: Record<string, string>;
  prompt: string;
  runner_log_tail: string;
}

interface ProjectGroup {
  key: string;
  label: string;
  path: string;
  runs: RunSummary[];
  hasActive: boolean;
  hasNeedsInput: boolean;
}

interface NeedsInputDraft {
  optionId: string;
  answer: string;
}

interface LogSectionItem {
  sectionKey: string;
  title: string;
  body: string;
  stat: string;
}

let bridge: MonitorHostBridge;

const WIDE_VIEWPORT_QUERY = '(min-width: 820px)';
const EXTERNAL_SESSIONS_POLL_MS = 6000;
const ARCHIVE_SUMMARY_POLL_MS = 15000;
const CONFIG_PATCH_DEBOUNCE_MS = 250;
const SELECT_RUN_LOADING_DELAY_MS = 200;
const GLOBAL_OTHER_RUN_VISIBLE_STATUSES = new Set([
  'running',
  'in_progress',
  'started',
  'active',
  'queued',
  'pending',
  'waiting',
  'needs_input',
  'failed',
  'error',
  'timeout',
  'verify_failed',
]);

export interface MonitorLocationParams {
  origin: string | null;
  runId: string | null;
  taskId: string | null;
  openSettings: boolean;
  tab?: ViewTab;
}

function firstNonEmptyParam(params: URLSearchParams, keys: readonly string[]): string | null {
  for (const key of keys) {
    const val = params.get(key)?.trim();
    if (val) return val;
  }
  return null;
}

export function parseMonitorLocationParams(
  search: string | null | undefined,
): MonitorLocationParams {
  if (typeof search !== 'string' || !search.trim()) {
    return {origin: null, runId: null, taskId: null, openSettings: false};
  }
  try {
    const params = new URLSearchParams(search.startsWith('?') ? search.slice(1) : search);
    const origin = firstNonEmptyParam(params, ['origin']);
    const runId = firstNonEmptyParam(params, ['run_id', 'runId', 'run']);
    const taskId = firstNonEmptyParam(params, ['task_id', 'taskId', 'task']);
    const tab = normalizeViewTab(firstNonEmptyParam(params, ['tab']));
    const rawSettingsKey = params.has('open_settings')
      ? 'open_settings'
      : params.has('openSettings')
        ? 'openSettings'
        : params.has('settings')
          ? 'settings'
          : null;
    let openSettings = false;
    if (rawSettingsKey !== null) {
      const rawVal = (params.get(rawSettingsKey) ?? '').trim().toLowerCase();
      openSettings = rawVal !== '0' && rawVal !== 'false' && rawVal !== 'no' && rawVal !== 'off';
    }
    return tab
      ? {origin, runId, taskId, openSettings, tab}
      : {origin, runId, taskId, openSettings};
  } catch {
    return {origin: null, runId: null, taskId: null, openSettings: false};
  }
}

export function isGlobalOtherRunTaskVisible(status: string | null | undefined): boolean {
  const normalized = (status ?? '').trim().toLowerCase();
  return GLOBAL_OTHER_RUN_VISIBLE_STATUSES.has(normalized);
}

export function shouldPollExternalSessionsState(opts: {
  autoRefresh: boolean;
  officeShowExternal: boolean;
  officeOpen: boolean;
}): boolean {
  return Boolean(opts.autoRefresh && opts.officeShowExternal && opts.officeOpen);
}

export function resolveOfficeProjectPaths(opts: {
  detailProjectPath?: string | null;
  selectedRunId?: string;
  runs: readonly {run_id: string; project_path?: string}[];
  workspaceContext?: WorkspaceContext | null;
}): string[] {
  const paths: string[] = [];
  const push = (value: string | null | undefined): void => {
    if (typeof value !== 'string') return;
    const trimmed = value.trim();
    if (!trimmed || paths.includes(trimmed)) return;
    paths.push(trimmed);
  };
  if (opts.detailProjectPath && opts.detailProjectPath.trim()) {
    push(opts.detailProjectPath);
  } else if (opts.selectedRunId) {
    const selectedRun = opts.runs.find((r) => r.run_id === opts.selectedRunId);
    push(selectedRun?.project_path);
  }
  for (const item of opts.workspaceContext?.matchedPaths ?? []) push(item);
  for (const item of opts.workspaceContext?.workspaceFolders ?? []) push(item);
  return paths;
}

export function resolveTimelineTitle(
  item: {
    title?: string | null;
    title_key?: string | null;
    title_params?: Record<string, unknown> | null;
  } | null | undefined,
): string {
  if (!item) return '';
  const rawKey = typeof item.title_key === 'string' ? item.title_key.trim() : '';
  if (rawKey) {
    const fullKey = `timeline.title.${rawKey}`;
    const translated = t(fullKey, item.title_params ?? undefined);
    if (translated && translated !== fullKey) {
      return translated;
    }
  }
  return item.title || '';
}

export function resolveProjectLabel(
  item: {project_label?: string | null; project_label_key?: string | null} | null | undefined,
): string {
  if (item?.project_label_key === 'unclassified_project') {
    return t('timeline.unclassified_project');
  }
  const raw = typeof item?.project_label === 'string' ? item.project_label.trim() : '';
  return raw || t('timeline.unclassified_project');
}

const state = {
  origin: '' as string,
  hostLocale: null as string | null,
  runs: [] as RunSummary[],
  selectedRunId: '' as string,
  detail: null as RunDetail | null,
  selectedTaskId: '' as string,
  activeTab: 'timeline' as 'timeline' | 'diff' | 'logs',
  artifacts: null as TaskArtifacts | null,
  artifactsKey: '' as string,
  autoRefresh: true,
  hideThinking: false,
  diffViewMode: 'unified' as DiffViewMode,
  workspaceContext: null as WorkspaceContext | null,
  scopeMode: 'workspace' as ScopeMode,
  projectFilter: '' as string,
  pendingFocusRunId: '' as string,
  pendingFocusTab: null as ViewTab | null,
  hasExplicitToolRunId: false,
  isWideViewport:
    typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia(WIDE_VIEWPORT_QUERY).matches
      : true,
  pollInFlight: false,
  actionInFlight: false,
  handoffInFlight: false,
  handoffMismatchRunId: null as string | null,
  artifactsInFlight: false,
  detailReqSeq: 0,
  bootReady: false,
  switchingRun: false,
  statusBanner: '' as string,
  statusBannerTone: 'info' as 'info' | 'ok' | 'bad' | 'warn',
  controlSupported: false,
  pauseWrites: {paused: false, reason: '', updated_at: null} as PauseWritesState,
  activeLocks: [] as ActiveResourceLock[],
  pauseActionInFlight: false,
  confirmRollbackTarget: '' as string,
  rollbackInFlight: false,
  sseSupported: false,
  sseConnected: false,
  officeOpen: true,
  officeDock: 'top' as OfficeDock,
  officeHeight: 160,
  officeHeightAuto: true,
  officeScope: 'run' as OfficeScope,
  officeShowExternal: true,
  officeFpsMode: 'normal' as OfficeFpsMode,
  monitorConfig: normalizeMonitorConfig(DEFAULT_MONITOR_CONFIG) as MonitorConfig,
  configLoaded: false,
  pollIntervalMs: DEFAULT_MONITOR_CONFIG.view.poll_interval_ms,
  historyLimit: DEFAULT_MONITOR_CONFIG.view.history_limit,
  lastAppliedFocusTs: 0,
  lastAppliedDesktopContextSig: '' as string,
  focusPollTimer: 0 as number,
  focusPollInFlight: false,
  pendingOpenSettings: false,
  pendingOpenSettingsTab: '' as string,
  externalSessions: [] as OfficeExternalSession[],
  externalSessionsInFlight: false,
  externalSessionsTimer: 0 as number,
  externalSessionsFetchedAt: 0 as number,
  pendingOfficeTaskId: '' as string,
  pollTimer: 0 as number,
  dropdownOpen: false,
  runUsageOpen: false,
  collapsedProjects: new Set<string>(),
  expandedSteps: new Set<string>(),
  taskMetaExpanded: new Map<string, boolean>(),
  logSections: new Map<string, boolean>(),
  rawModeKeys: new Set<string>(),
  mermaidRawKeys: new Set<string>(),
  collapsedDiffFiles: new Set<string>(),
  needsInputDrafts: new Map<string, NeedsInputDraft>(),
  needsInputSubmitting: new Set<string>(),
  needsInputAbortConfirmKey: '' as string,
  needsInputErrors: new Map<string, string>(),
  needsInputHistoryOpen: new Set<string>(),
  pendingFocusQuestionCard: false,
  activeTargetKey: '' as string,
  lastThemeSig: '' as string,
  sidebarMode: 'active' as 'active' | 'archived',
  archiveSummary: null as ArchiveSummary | null,
  archiveScan: null as ArchiveScanResult | null,
  archivedEntries: [] as ArchiveEntry[],
  archivedListLoaded: false,
  selectedArchivedId: null as string | null,
  archivedPreviewDetail: null as RunDetail | null,
  archivedPreviewLoading: false,
  archivedPreviewError: '' as string,
  archiveSummaryFetchedAt: 0 as number,
  archiveSummaryInFlight: false,
  archiveListInFlight: false,
  archiveActionInFlight: false,
  pinnedRunIds: new Set<string>(),
};

const dom = {
  mounted: false,
  lastStaticLocaleSig: '',
  lastControlBarHtml: '',
  lastBannerHtml: '',
  lastMobileOriginHtml: '',
  lastTriggerHtml: '',
  lastSidebarFilterHtml: '',
  lastSidebarHtml: '',
  lastArchivedPreviewBannerHtml: '',
  lastHeaderHtml: '',
  lastNeedsInputBannerHtml: '',
  lastTaskStripHtml: '',
  lastNeedsInputCardSig: '',
  lastTaskMetaSig: '',
  lastTabsHtml: '',
  lastTabKind: '',
  lastEmptyHtml: '',
  lastDiffPillsHtml: '',
  lastDiffFooterHtml: '',
  pickerWrap: null as HTMLElement | null,
  pickerTrigger: null as HTMLButtonElement | null,
  pickerMenu: null as HTMLElement | null,
  mobileOriginSlot: null as HTMLElement | null,
  controlBarSlot: null as HTMLElement | null,
  bannerSlot: null as HTMLElement | null,
  sidebarEl: null as HTMLElement | null,
  sidebarFilterSlot: null as HTMLElement | null,
  sidebarListEl: null as HTMLElement | null,
  mainPaneEl: null as HTMLElement | null,
  archivedPreviewBannerSlot: null as HTMLElement | null,
  runHeaderSlot: null as HTMLElement | null,
  needsInputBannerSlot: null as HTMLElement | null,
  taskStripSlot: null as HTMLElement | null,
  needsInputCardSlot: null as HTMLElement | null,
  taskMetaSlot: null as HTMLElement | null,
  tabsSlot: null as HTMLElement | null,
  tabContentEl: null as HTMLElement | null,
  tabEmptySlot: null as HTMLElement | null,
  tabListEl: null as HTMLElement | null,
  diffPillsSlot: null as HTMLElement | null,
  diffFooterSlot: null as HTMLElement | null,
  chkAutoSidebar: null as HTMLInputElement | null,
  chkAutoMobile: null as HTMLInputElement | null,
  langToggleBtn: null as HTMLButtonElement | null,
  langToggleBtnMobile: null as HTMLButtonElement | null,
};

let rootEl: HTMLElement | null = null;
let docCleanupFns: Array<() => void> = [];
let bootSplash: BootSplashController | null = null;
let bootSplashStageKey = '';
let officeMountRafId = 0;
let officeMountTimer = 0;
let selectRunLoadingTimer = 0;

const copyResetTimers = new WeakMap<HTMLElement, {timer: number; origHtml: string}>();
let themeObserver: MutationObserver | null = null;
let themeRafId = 0;
let officeDrawer: OfficeDrawerController | null = null;
let settingsDrawer: SettingsDrawerController | null = null;
let currentRuntimeVersion = '';

function resolveMonitorSurface(): string {
  if (typeof document !== 'undefined') {
    const surface = document.documentElement.dataset.surface?.trim();
    if (surface) return surface;
  }
  return bridge?.hostKind === 'ide' ? 'vscode-tab' : 'web';
}

function buildVersionSnapshot(runtimeVersion = currentRuntimeVersion): VersionSnapshot {
  return {
    runtimeVersion,
    uiVersion: getUiVersion(),
    extensionVersion: getExtensionVersion(),
    surface: resolveMonitorSurface(),
  };
}

function syncRuntimeVersion(runtimeVersion: string | undefined): void {
  const cleaned = typeof runtimeVersion === 'string' ? runtimeVersion.trim() : '';
  if (!cleaned || cleaned === currentRuntimeVersion) return;
  currentRuntimeVersion = cleaned;
  settingsDrawer?.setVersions(buildVersionSnapshot(currentRuntimeVersion));
}
let archiveDrawer: ArchiveDrawerController | null = null;
let officeAppliedRunId: string | null = null;
let unsubscribeEvents: (() => void) | null = null;
let subscribedRunId = '';
let lastHostTheme: 'light' | 'dark' | null = null;
let applyingThemeOverride = false;
let pendingConfigPatch: MonitorConfigPatch | null = null;
let configPatchTimer = 0;
let configPatchSeq = 0;

let cachedPatchRaw = '';
let cachedDiffFiles: DiffFile[] = [];

function getParsedDiffFiles(patch: string | undefined | null): DiffFile[] {
  const raw = patch ?? '';
  if (!raw) return [];
  if (raw === cachedPatchRaw) return cachedDiffFiles;
  cachedPatchRaw = raw;
  cachedDiffFiles = parseUnifiedDiff(raw);
  return cachedDiffFiles;
}

function buildDiffFileKeys(runId: string, taskId: string, files: readonly DiffFile[]): string[] {
  const seen = new Map<string, number>();
  return files.map((file) => {
    const count = (seen.get(file.displayPath) ?? 0) + 1;
    seen.set(file.displayPath, count);
    const base = `diff:${runId}:${taskId}:${file.displayPath}`;
    return count === 1 ? base : `${base}#${count}`;
  });
}

function resolveTaskDiffAbsPath(file: DiffFile, task: TaskDetail): string | undefined {
  if (file.status === 'deleted' || !file.displayPath || file.displayPath === 'patch') {
    return undefined;
  }
  if (file.displayPath.startsWith('/')) {
    return file.displayPath;
  }
  const repoRoots = task.repo_roots ?? {};
  const entries = Object.entries(repoRoots).filter(([, root]) => typeof root === 'string' && root.length > 0);
  if (entries.length === 0) return undefined;

  for (const [repoName, root] of entries) {
    const cleanRoot = root.replace(/\/+$/, '');
    if (file.displayPath.startsWith(`${repoName}/`)) {
      return `${cleanRoot}/${file.displayPath.slice(repoName.length + 1)}`;
    }
  }

  const changedFiles = task.changed_files ?? {};
  const matches = new Set<string>();
  for (const [repoName, files] of Object.entries(changedFiles)) {
    const root = repoRoots[repoName];
    if (!root || !Array.isArray(files)) continue;
    const cleanRoot = root.replace(/\/+$/, '');
    for (const rel of files) {
      if (rel === file.displayPath) {
        matches.add(`${cleanRoot}/${rel}`);
      }
    }
  }
  if (matches.size === 1) {
    return Array.from(matches)[0];
  }

  if (entries.length === 1) {
    const cleanRoot = entries[0][1].replace(/\/+$/, '');
    return `${cleanRoot}/${file.displayPath}`;
  }

  return undefined;
}

function setSelectedRunId(nextRunId: string): void {
  if (state.selectedRunId !== nextRunId) {
    state.selectedRunId = nextRunId;
    state.handoffMismatchRunId = null;
  }
}

function persistViewState(): void {
  bridge.saveViewState?.({
    selectedRunId: state.selectedRunId || undefined,
    selectedTaskId: state.selectedTaskId || undefined,
    projectFilter: state.projectFilter || undefined,
  });
}

function clampOfficeHeight(height: number): number {
  const vh = typeof window !== 'undefined' ? window.innerHeight : 800;
  const max = Math.max(
    120,
    Math.min(Math.max(120, vh - 120), Math.max(420, Math.floor(vh * 0.65))),
  );
  if (!Number.isFinite(height)) return 160;
  return Math.max(120, Math.min(max, Math.round(height)));
}

function readOfficeTheme(): OfficeTheme {
  return document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
}

function resolveCurrentHostTheme(): 'light' | 'dark' {
  if (typeof document !== 'undefined' && document.documentElement.dataset.surface === 'vscode-tab') {
    return resolveVsCodeTheme(document.body?.className ?? '');
  }
  if (lastHostTheme) return lastHostTheme;
  if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    try {
      return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
    } catch {
      // Ignore matchMedia errors
    }
  }
  return readOfficeTheme();
}

function officeHeightFromConfig(
  mode: OfficeHeightMode,
  rawHeight: number,
): {height: number; heightAuto: boolean} {
  if (mode === 'auto') return {height: clampOfficeHeight(rawHeight), heightAuto: true};
  if (mode === 'compact') return {height: 160, heightAuto: false};
  if (mode === 'standard') return {height: 288, heightAuto: false};
  if (mode === 'wide') return {height: 420, heightAuto: false};
  return {height: clampOfficeHeight(rawHeight), heightAuto: false};
}

function officeHeightModeFromPrefs(prefs: OfficeDrawerPrefs): OfficeHeightMode {
  if (prefs.heightAuto) return 'auto';
  if (prefs.height === 160) return 'compact';
  if (prefs.height === 288) return 'standard';
  if (prefs.height === 420) return 'wide';
  return 'custom';
}

function applyAppearanceFromConfig(cfg: MonitorConfig): void {
  if (typeof document === 'undefined') return;
  const hostTheme = resolveCurrentHostTheme();
  applyingThemeOverride = true;
  try {
    applyAppearanceToDocument(document, cfg.appearance, hostTheme);
  } finally {
    applyingThemeOverride = false;
  }
  const reduced = resolveReducedMotion(
    cfg.appearance.reduced_motion,
    typeof window !== 'undefined' ? window : null,
  );
  officeDrawer?.setTheme(readOfficeTheme());
  officeDrawer?.setFpsMode(cfg.office.fps_mode, reduced);
}

function scheduleConfigPatch(patch: MonitorConfigPatch): void {
  state.monitorConfig = deepMergeMonitorConfig(state.monitorConfig, patch);
  settingsDrawer?.setConfig(state.monitorConfig);
  if (typeof bridge?.updateMonitorConfig !== 'function') return;
  pendingConfigPatch = mergeMonitorConfigPatches(pendingConfigPatch, patch);
  if (configPatchTimer) {
    window.clearTimeout(configPatchTimer);
  }
  configPatchTimer = window.setTimeout(() => {
    configPatchTimer = 0;
    void flushConfigPatch();
  }, CONFIG_PATCH_DEBOUNCE_MS);
}

async function flushConfigPatch(): Promise<void> {
  if (!pendingConfigPatch || typeof bridge?.updateMonitorConfig !== 'function') return;
  const patch = pendingConfigPatch;
  pendingConfigPatch = null;
  const seq = ++configPatchSeq;
  try {
    const saved = await bridge.updateMonitorConfig(patch);
    if (seq === configPatchSeq && pendingConfigPatch === null) {
      applyMonitorConfig(saved);
    }
  } catch {
    // Keep local UI responsive if config persistence fails transiently
  }
}

async function refreshOverlayDiagnostics(): Promise<OverlayDiagnostics | null> {
  if (typeof bridge?.getOverlayDiagnostics !== 'function') return null;
  try {
    const diag = await bridge.getOverlayDiagnostics();
    settingsDrawer?.setDiagnostics(diag);
    return diag;
  } catch {
    return null;
  }
}

function openSettingsDrawer(tab?: string): void {
  mountShell();
  settingsDrawer?.open(tab);
  void refreshOverlayDiagnostics();
}

function invalidateDomCachesForLocaleChange(): void {
  dom.lastStaticLocaleSig = '';
  dom.lastControlBarHtml = '';
  dom.lastBannerHtml = '';
  dom.lastMobileOriginHtml = '';
  dom.lastTriggerHtml = '';
  dom.lastSidebarFilterHtml = '';
  dom.lastSidebarHtml = '';
  dom.lastArchivedPreviewBannerHtml = '';
  dom.lastHeaderHtml = '';
  dom.lastNeedsInputBannerHtml = '';
  dom.lastTaskStripHtml = '';
  dom.lastNeedsInputCardSig = '';
  dom.lastTaskMetaSig = '';
  dom.lastTabsHtml = '';
  dom.lastEmptyHtml = '';
  dom.lastDiffPillsHtml = '';
  dom.lastDiffFooterHtml = '';
  if (dom.lastTabKind === 'no-task') {
    dom.lastTabKind = '';
  }
}

function buildLangToggleState(): {label: string; title: string; ariaLabel: string; locale: UiLocale} {
  const locale = getUiLocale();
  const isAuto = state.monitorConfig.appearance.language === 'auto';
  const label = locale === 'zh-CN' ? t('app.toolbar.lang_short.zh_cn') : t('app.toolbar.lang_short.en');
  const title =
    locale === 'zh-CN'
      ? isAuto
        ? t('app.toolbar.lang_tooltip.zh_cn_auto')
        : t('app.toolbar.lang_tooltip.zh_cn_manual')
      : isAuto
        ? t('app.toolbar.lang_tooltip.en_auto')
        : t('app.toolbar.lang_tooltip.en_manual');
  return {
    label,
    title,
    ariaLabel: t('app.toolbar.lang_aria'),
    locale,
  };
}

function syncStaticShellI18n(): void {
  if (!dom.mounted || typeof document === 'undefined') return;
  const langState = buildLangToggleState();
  const sig = `${langState.locale}:${state.monitorConfig.appearance.language}`;
  if (sig === dom.lastStaticLocaleSig) return;
  dom.lastStaticLocaleSig = sig;

  const autoTitle = t('app.toolbar.auto_refresh_title');
  const autoLabel = t('app.toolbar.auto_refresh_label');
  for (const input of [dom.chkAutoMobile, dom.chkAutoSidebar]) {
    const labelEl = input?.closest('label');
    if (labelEl) {
      labelEl.setAttribute('title', autoTitle);
      const textEl = labelEl.querySelector('.switch-label');
      if (textEl) textEl.textContent = autoLabel;
    }
  }

  const refreshAria = t('app.toolbar.refresh_aria');
  for (const id of ['btn-refresh-mobile', 'btn-refresh-sidebar']) {
    const btn = document.getElementById(id);
    if (btn) {
      btn.setAttribute('aria-label', refreshAria);
      btn.setAttribute('title', refreshAria);
    }
  }

  const settingsAria = t('app.toolbar.settings_aria');
  const settingsTitle = t('app.toolbar.settings_title');
  for (const id of ['btn-settings-mobile', 'btn-settings-sidebar']) {
    const btn = document.getElementById(id);
    if (btn) {
      btn.setAttribute('aria-label', settingsAria);
      btn.setAttribute('title', settingsTitle);
    }
  }

  for (const btn of [dom.langToggleBtn, dom.langToggleBtnMobile]) {
    if (!btn) continue;
    btn.textContent = langState.label;
    btn.setAttribute('title', langState.title);
    btn.setAttribute('aria-label', langState.ariaLabel);
    btn.dataset.locale = langState.locale;
  }
}

function syncUiLocale(opts?: {
  rerender?: boolean;
  forceRerender?: boolean;
  fromDrawer?: boolean;
}): boolean {
  const next = resolveUiLocale(state.monitorConfig.appearance.language, state.hostLocale);
  const prev = getUiLocale();
  const changed = next !== prev;
  setUiLocale(next, typeof document !== 'undefined' ? document : null);
  if (changed && bootSplash && bootSplash.isVisible() && bootSplashStageKey) {
    bootSplash.setStage(t(bootSplashStageKey));
  }
  if (changed || opts?.forceRerender) {
    invalidateDomCachesForLocaleChange();
    if (opts?.rerender !== false && dom.mounted) {
      syncStaticShellI18n();
      render();
      if (state.dropdownOpen) renderPickerMenu();
      if (!opts?.fromDrawer) {
        settingsDrawer?.setConfig(state.monitorConfig);
      }
      archiveDrawer?.setArchivedList(state.archivedEntries);
    }
  }
  return changed;
}

function applyHostLocale(locale: string | null | undefined): void {
  const trimmed = typeof locale === 'string' ? locale.trim() : '';
  const nextHost = trimmed || null;
  if (state.hostLocale === nextHost) return;
  state.hostLocale = nextHost;
  syncUiLocale();
}

async function handleToggleLanguage(): Promise<void> {
  const current = getUiLocale();
  const next: UiLocale = current === 'zh-CN' ? 'en' : 'zh-CN';
  const patch: MonitorConfigPatch = {appearance: {language: next}};
  state.monitorConfig = deepMergeMonitorConfig(state.monitorConfig, patch);
  syncUiLocale({forceRerender: true});
  if (typeof bridge?.updateMonitorConfig !== 'function') return;
  if (configPatchTimer) {
    window.clearTimeout(configPatchTimer);
    configPatchTimer = 0;
  }
  const mergedPatch = mergeMonitorConfigPatches(pendingConfigPatch, patch);
  pendingConfigPatch = null;
  const seq = ++configPatchSeq;
  try {
    const saved = await bridge.updateMonitorConfig(mergedPatch);
    if (seq === configPatchSeq && pendingConfigPatch === null) {
      applyMonitorConfig(saved);
    }
  } catch {
    // Keep optimistic UI responsive if config persistence fails transiently
  }
}

function applyMonitorConfig(
  next: MonitorConfig,
  opts?: {fromDrawer?: boolean; isInitial?: boolean},
): void {
  const prev = state.monitorConfig;
  const cfg = normalizeMonitorConfig(next);
  state.monitorConfig = cfg;

  syncUiLocale({rerender: false, fromDrawer: opts?.fromDrawer});

  if (!opts?.fromDrawer) {
    settingsDrawer?.setConfig(cfg);
  }

  applyAppearanceFromConfig(cfg);

  const {height: resolvedHeight, heightAuto: resolvedHeightAuto} = officeHeightFromConfig(
    cfg.office.height_mode,
    cfg.office.height,
  );
  const openChanged = cfg.office.open !== state.officeOpen;
  const scopeChanged = cfg.office.scope !== state.officeScope;
  const showExternalChanged = cfg.office.show_external !== state.officeShowExternal;
  state.officeOpen = cfg.office.open;
  state.officeDock = cfg.office.dock;
  state.officeHeight = resolvedHeight;
  state.officeHeightAuto = resolvedHeightAuto;
  state.officeScope = cfg.office.scope;
  state.officeShowExternal = cfg.office.show_external;
  state.officeFpsMode = cfg.office.fps_mode;

  officeDrawer?.setPrefs({
    open: state.officeOpen,
    dock: state.officeDock,
    height: state.officeHeight,
    heightAuto: state.officeHeightAuto,
    scope: state.officeScope,
    showExternal: state.officeShowExternal,
  });

  const historyLimitChanged = cfg.view.history_limit !== state.historyLimit;
  const pollIntervalChanged = cfg.view.poll_interval_ms !== state.pollIntervalMs;
  const autoRefreshChanged = cfg.view.auto_refresh !== state.autoRefresh;
  state.hideThinking = cfg.view.hide_thinking;
  state.diffViewMode = cfg.view.diff_view_mode;
  state.autoRefresh = cfg.view.auto_refresh;
  state.pollIntervalMs = cfg.view.poll_interval_ms;
  state.historyLimit = cfg.view.history_limit;

  if ((opts?.isInitial || cfg.view.default_scope !== prev.view.default_scope) && !state.pendingFocusRunId) {
    state.scopeMode = cfg.view.default_scope;
  }
  if (opts?.isInitial || cfg.view.default_tab !== prev.view.default_tab) {
    state.activeTab = state.pendingFocusTab ?? cfg.view.default_tab;
    if (dom.mounted && state.activeTab !== 'timeline' && state.selectedRunId && state.selectedTaskId) {
      void refreshTaskArtifactsIfNeeded(false);
    }
  }

  const externalSettingsChanged =
    cfg.integrations.scan_external_sessions !== prev.integrations.scan_external_sessions ||
    cfg.integrations.external_max_age_seconds !== prev.integrations.external_max_age_seconds;

  if (!state.officeShowExternal) {
    clearExternalSessionsTimer();
    if (showExternalChanged) {
      state.externalSessions = [];
      state.externalSessionsFetchedAt = 0;
    }
  } else if (!state.officeOpen) {
    clearExternalSessionsTimer();
  } else if (dom.mounted && officeDrawer && (openChanged || showExternalChanged || externalSettingsChanged)) {
    clearExternalSessionsTimer();
    void refreshExternalSessionsOnly(true);
  }

  if (dom.mounted) {
    ensureSelectedRunMatchesScope();
    render();
    if (state.dropdownOpen) renderPickerMenu();
    if (autoRefreshChanged || pollIntervalChanged) {
      ensureEventSubscription();
      scheduleNextPoll();
      scheduleExternalSessionsPoll();
    }
    if (historyLimitChanged && !opts?.isInitial) {
      void refreshAll(false, false);
    } else if (scopeChanged && officeDrawer) {
      syncOfficeFromState();
    }
  }
}

function applyFocusDirective(
  focus: MonitorFocusDirective | null,
  opts?: {deferRefresh?: boolean},
): void {
  if (!focus) return;
  if (focus.passive) {
    // Only backfill workspace when this iframe does not have one yet; keep per-conversation iframes stable.
    if (!hasWorkspaceContext(state.workspaceContext) && focus.workspace_context) {
      const wsCtx = parseWorkspaceContext(focus.workspace_context);
      if (wsCtx && hasWorkspaceContext(wsCtx)) {
        const nextSig = workspaceContextSig(wsCtx);
        if (nextSig && nextSig !== state.lastAppliedDesktopContextSig) {
          state.lastAppliedDesktopContextSig = nextSig;
          state.scopeMode = 'workspace';
          state.projectFilter = '';
          if (opts?.deferRefresh) {
            state.workspaceContext = wsCtx;
          } else {
            applyWorkspaceContext(wsCtx, {fromHost: true});
          }
        }
      }
    }
    return;
  }
  if (focus.ts > 0 && focus.ts <= state.lastAppliedFocusTs) return;
  if (focus.ts > 0) state.lastAppliedFocusTs = focus.ts;

  if (focus.origin) {
    state.origin = focus.origin;
  }
  if (focus.workspace_context) {
    const wsCtx = parseWorkspaceContext(focus.workspace_context);
    if (wsCtx && hasWorkspaceContext(wsCtx)) {
      const nextSig = workspaceContextSig(wsCtx);
      if (nextSig) {
        state.lastAppliedDesktopContextSig = nextSig;
      }
      if (!focus.run_id) {
        state.scopeMode = 'workspace';
        state.projectFilter = '';
      }
      if (opts?.deferRefresh) {
        state.workspaceContext = wsCtx;
      } else {
        applyWorkspaceContext(wsCtx, {fromHost: true});
      }
    }
  }
  const focusTab = normalizeViewTab(focus.tab);
  if (focusTab) {
    state.activeTab = focusTab;
    if (opts?.deferRefresh) {
      state.pendingFocusTab = focusTab;
    }
  }
  if (focus.run_id) {
    if (focus.task_id) {
      state.pendingOfficeTaskId = focus.task_id;
      state.selectedTaskId = focus.task_id;
    }
    if (opts?.deferRefresh) {
      setSelectedRunId(focus.run_id);
      state.pendingFocusRunId = focus.run_id;
      state.hasExplicitToolRunId = true;
    } else if (focus.run_id === state.selectedRunId && focus.task_id) {
      state.pendingOfficeTaskId = '';
      selectTaskInCurrentRun(focus.task_id);
    } else {
      selectRun(focus.run_id, {fromFocus: true});
    }
  } else if (focus.task_id) {
    if (opts?.deferRefresh) {
      state.selectedTaskId = focus.task_id;
    } else {
      selectTaskInCurrentRun(focus.task_id);
    }
  } else if (focusTab && !opts?.deferRefresh) {
    render();
    if (state.activeTab !== 'timeline' && state.selectedRunId && state.selectedTaskId) {
      void refreshTaskArtifactsIfNeeded(false);
    }
  }
  if (focus.open_settings) {
    if (opts?.deferRefresh) {
      state.pendingOpenSettings = true;
    } else {
      openSettingsDrawer();
    }
  }
}

function restoreViewState(): void {
  const saved = bridge.loadViewState?.();
  if (!saved) return;
  if (typeof saved.selectedRunId === 'string') setSelectedRunId(saved.selectedRunId);
  if (typeof saved.selectedTaskId === 'string') state.selectedTaskId = saved.selectedTaskId;
  if (typeof saved.projectFilter === 'string') {
    state.projectFilter = saved.projectFilter;
  }
}

function isActiveStatus(s: string): boolean {
  return s === 'queued' || s === 'running' || s === 'pending';
}

function isNeedsInputStatus(s: string): boolean {
  return s === 'needs_input';
}

function getRunNeedsInputCount(run: Pick<RunSummary, 'status' | 'needs_input_count' | 'needs_input_tasks'>): number {
  if (typeof run.needs_input_count === 'number' && Number.isFinite(run.needs_input_count) && run.needs_input_count > 0) {
    return Math.floor(run.needs_input_count);
  }
  if (Array.isArray(run.needs_input_tasks) && run.needs_input_tasks.length > 0) {
    return run.needs_input_tasks.length;
  }
  return isNeedsInputStatus(run.status) ? 1 : 0;
}

function statusTone(status: string): string {
  if (isNeedsInputStatus(status)) return 'is-needs-input';
  if (isActiveStatus(status)) return 'is-info';
  if (status === 'completed') return 'is-ok';
  if (status === 'failed' || status === 'verify_failed' || status === 'completed_with_errors') return 'is-bad';
  return '';
}

function statusMark(status: string): string {
  const tone = statusTone(status);
  const live = isActiveStatus(status) || isNeedsInputStatus(status) ? ' live' : '';
  const toneCls = tone ? ` ${tone}` : '';
  const label = isNeedsInputStatus(status) ? t('status.needs_input') : status;
  const inlineCls = isNeedsInputStatus(status) ? 'status-inline is-needs-input' : 'status-inline';
  return `<span class="${inlineCls}"><span class="status-dot${toneCls}${live}"></span><span class="status-text">${esc(label)}</span></span>`;
}

function parseTaskAskHistory(raw: unknown): TaskQuestion[] {
  if (!Array.isArray(raw)) return [];
  const items: TaskQuestion[] = [];
  for (const entry of raw) {
    const parsed = parseTaskQuestion(entry);
    if (parsed) items.push(parsed);
  }
  return items;
}

function needsInputDraftKey(runId: string, taskId: string, askId: string): string {
  return `${runId}:${taskId}:${askId}`;
}

function getNeedsInputDraft(key: string): NeedsInputDraft {
  return state.needsInputDrafts.get(key) ?? {optionId: '', answer: ''};
}

function updateNeedsInputDraft(key: string, patch: Partial<NeedsInputDraft>): NeedsInputDraft {
  const prev = getNeedsInputDraft(key);
  const next: NeedsInputDraft = {
    optionId: patch.optionId !== undefined ? patch.optionId : prev.optionId,
    answer: patch.answer !== undefined ? patch.answer : prev.answer,
  };
  state.needsInputDrafts.set(key, next);
  return next;
}

function formatClock(item: TimelineItem): string {
  const raw = item.timestamp || '';
  if (!raw) return item.source || '';
  const match = /T(\d{2}:\d{2})/.exec(raw);
  return match ? match[1] : raw;
}

function countLines(text: string): number {
  if (!text) return 0;
  return text.split(/\r?\n/).length;
}

function groupRunsByProject(runs: RunSummary[]): ProjectGroup[] {
  const map = new Map<string, ProjectGroup>();
  for (const r of runs) {
    const key = r.project_key || 'unknown';
    const label = resolveProjectLabel(r);
    const path = r.project_path || '';
    let group = map.get(key);
    if (!group) {
      group = {key, label, path, runs: [], hasActive: false, hasNeedsInput: false};
      map.set(key, group);
    }
    group.runs.push(r);
    if (isActiveStatus(r.status)) group.hasActive = true;
    if (getRunNeedsInputCount(r) > 0) group.hasNeedsInput = true;
  }
  return Array.from(map.values());
}

function formatRepoTag(repos: string[] | undefined, projectLabel: string): string {
  const cleaned = (repos || []).filter((r) => r && r !== projectLabel);
  if (cleaned.length === 0) return '';
  return cleaned.join(', ');
}

function workspaceContextSig(ctx: WorkspaceContext | null | undefined): string {
  if (!ctx) return '';
  return `${ctx.workspaceFile ?? ''}|${ctx.workspaceFolders.join(',')}`;
}

function getScopedView() {
  const res = filterRunsByScope(state.runs, {
    workspaceContext: state.workspaceContext,
    scopeMode: state.scopeMode,
    projectFilter: state.projectFilter,
  });
  const wsLabel = state.workspaceContext?.label || '';
  return {...res, wsLabel};
}

function mergeWorkspaceMetadata(raw: Record<string, unknown>): void {
  const matchedKeys = Array.isArray(raw.matched_project_keys)
    ? raw.matched_project_keys.filter((v): v is string => typeof v === 'string' && v.trim().length > 0)
    : [];
  const matchedPaths = Array.isArray(raw.matched_paths)
    ? raw.matched_paths.filter((v): v is string => typeof v === 'string' && v.trim().length > 0)
    : [];
  const wsLabel = typeof raw.workspace_label === 'string' && raw.workspace_label.trim()
    ? raw.workspace_label.trim()
    : null;

  if (!state.workspaceContext && matchedKeys.length === 0 && matchedPaths.length === 0) {
    return;
  }

  state.workspaceContext = {
    workspaceFile: state.workspaceContext?.workspaceFile ?? null,
    workspaceFolders: state.workspaceContext?.workspaceFolders ?? [],
    label: wsLabel ?? state.workspaceContext?.label ?? null,
    matchedProjectKeys: matchedKeys.length > 0
      ? matchedKeys
      : (state.workspaceContext?.matchedProjectKeys ?? []),
    matchedPaths: matchedPaths.length > 0
      ? matchedPaths
      : (state.workspaceContext?.matchedPaths ?? []),
  };
}

function ensureSelectedRunMatchesScope(): void {
  if (state.pendingFocusRunId) {
    const focused =
      state.runs.find((r) => r.run_id === state.pendingFocusRunId) ||
      (state.detail?.run_id === state.pendingFocusRunId ? state.detail : null);
    if (focused) {
      let prefsChanged = false;
      if (state.projectFilter && focused.project_key !== state.projectFilter) {
        state.projectFilter = '';
        prefsChanged = true;
      }
      if (hasWorkspaceContext(state.workspaceContext) && !doesRunMatchWorkspace(focused, state.workspaceContext)) {
        if (state.scopeMode !== 'all') {
          state.scopeMode = 'all';
          prefsChanged = true;
        }
      }
      if (prefsChanged) persistViewState();
      state.pendingFocusRunId = '';
    }
    return;
  }

  const scoped = getScopedView();
  if (scoped.hasWorkspace && state.scopeMode === 'workspace') {
    if (!state.selectedRunId || !scoped.visibleRuns.some((r) => r.run_id === state.selectedRunId)) {
      const nextId = scoped.visibleRuns[0]?.run_id ?? '';
      if (nextId !== state.selectedRunId) {
        setSelectedRunId(nextId);
        state.selectedTaskId = '';
        state.artifacts = null;
        state.artifactsKey = '';
      }
      if (!nextId) {
        state.detail = null;
      } else if (state.detail && state.detail.run_id !== nextId) {
        state.detail = null;
      }
    }
    return;
  }

  if (!state.selectedRunId && scoped.visibleRuns.length > 0) {
    setSelectedRunId(scoped.visibleRuns[0].run_id);
  }
}

function applyWorkspaceContext(ctx: WorkspaceContext, opts?: {fromHost?: boolean}): void {
  const prevSig = workspaceContextSig(state.workspaceContext);
  state.workspaceContext = hasWorkspaceContext(ctx) ? ctx : null;
  const nextSig = workspaceContextSig(state.workspaceContext);
  ensureSelectedRunMatchesScope();
  if (dom.mounted) {
    render();
    if (state.dropdownOpen) renderPickerMenu();
  }
  const needsDetailRefresh = Boolean(
    state.selectedRunId && (!state.detail || state.detail.run_id !== state.selectedRunId),
  );
  if (
    opts?.fromHost &&
    dom.mounted &&
    state.workspaceContext &&
    (prevSig !== nextSig || needsDetailRefresh)
  ) {
    void refreshAll(false, true);
  }
}

function applyOriginFallback(): void {
  if (state.origin && state.origin !== 'unknown') return;
  const notifOrigin =
    typeof state.detail?.notifications?.origin === 'string'
      ? state.detail.notifications.origin.trim()
      : '';
  if (notifOrigin && notifOrigin !== 'unknown') {
    state.origin = notifOrigin;
    return;
  }
  const runOrigin = typeof state.runs[0]?.origin === 'string' ? state.runs[0].origin.trim() : '';
  if (runOrigin && runOrigin !== 'unknown') {
    state.origin = runOrigin;
    return;
  }
  if (!state.origin) {
    state.origin = notifOrigin || runOrigin || '';
  }
}

function applyControlPayload(raw: unknown): boolean {
  if (!raw || typeof raw !== 'object') return false;
  const obj = raw as Record<string, unknown>;
  if (!('pause_writes' in obj) && !('active_locks' in obj) && !('resource_locks' in obj)) {
    if (typeof obj.runtime_version === 'string' && obj.runtime_version.trim()) {
      syncRuntimeVersion(obj.runtime_version);
    }
    return false;
  }
  const parsed = parseControlState(obj, true);
  state.controlSupported = true;
  state.pauseWrites = parsed.pause_writes;
  state.activeLocks = parsed.active_locks;
  syncRuntimeVersion(parsed.runtimeVersion);
  return true;
}

function applyStructuredPayload(sc: unknown): void {
  if (!sc || typeof sc !== 'object') return;
  const obj = sc as Record<string, unknown>;
  if (typeof obj.origin === 'string' && obj.origin.trim()) {
    state.origin = obj.origin.trim();
  }
  applyControlPayload(obj);
  if ('monitor_config' in obj && obj.monitor_config && typeof obj.monitor_config === 'object') {
    const isInitial = !state.configLoaded;
    state.configLoaded = true;
    applyMonitorConfig(normalizeMonitorConfig(obj.monitor_config), {isInitial});
  }
  const focus = 'focus' in obj && obj.focus ? parseMonitorFocusDirective(obj.focus) : null;
  if (focus) {
    if (focus.ts > 0) state.lastAppliedFocusTs = Math.max(state.lastAppliedFocusTs, focus.ts);
    if (focus.origin) state.origin = focus.origin;
    if (focus.run_id) {
      setSelectedRunId(focus.run_id);
      state.pendingFocusRunId = focus.run_id;
      state.hasExplicitToolRunId = true;
    }
    if (focus.task_id) {
      state.selectedTaskId = focus.task_id;
      state.pendingOfficeTaskId = focus.task_id;
    }
    const focusTab = normalizeViewTab(focus.tab);
    if (focusTab) {
      state.activeTab = focusTab;
      if (!dom.mounted) {
        state.pendingFocusTab = focusTab;
      }
    }
  }
  if ('workspace_context' in obj || 'workspaceContext' in obj) {
    const wsCtx = parseWorkspaceContext(obj.workspace_context ?? obj.workspaceContext);
    if (wsCtx) {
      state.workspaceContext = hasWorkspaceContext(wsCtx) ? wsCtx : null;
      const sig = workspaceContextSig(state.workspaceContext);
      if (sig) state.lastAppliedDesktopContextSig = sig;
    }
  }
  if (Array.isArray(obj.runs)) {
    state.runs = obj.runs as RunSummary[];
  }
  if (obj.detail && typeof obj.detail === 'object') {
    const det = obj.detail as RunDetail;
    state.detail = det;
    setSelectedRunId(det.run_id);
    if (det.tasks.length > 0 && !det.tasks.some((t) => t.task_id === state.selectedTaskId)) {
      state.selectedTaskId = det.tasks[0].task_id;
    }
  } else if (typeof obj.selected_run_id === 'string' && obj.selected_run_id) {
    setSelectedRunId(obj.selected_run_id);
  }
  applyOriginFallback();
  ensureSelectedRunMatchesScope();
  if (focus?.open_settings) {
    if (dom.mounted) {
      openSettingsDrawer();
    } else {
      state.pendingOpenSettings = true;
    }
  }
}

interface AppToolCallResult<T> {
  data: T | null;
  error: string | null;
}

interface ListRunsToolResponse {
  origin?: string;
  runs?: RunSummary[];
  matched_project_keys?: string[];
  matched_paths?: string[];
  workspace_label?: string | null;
  pause_writes?: unknown;
  active_locks?: unknown;
  resource_locks?: unknown;
}

async function callAppToolResult<T>(
  name: string,
  args: Record<string, unknown>,
  opts?: {suppressBanner?: boolean},
): Promise<AppToolCallResult<T>> {
  try {
    const data = await bridge.callTool<T>(name, args);
    return {data, error: null};
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    if (!opts?.suppressBanner) {
      state.statusBannerTone = 'bad';
      state.statusBanner = msg;
    }
    return {data: null, error: msg};
  }
}

async function callAppToolRaw<T>(name: string, args: Record<string, unknown>): Promise<T | null> {
  const res = await callAppToolResult<T>(name, args);
  return res.data;
}

function buildListRunsArgs(): Record<string, unknown> {
  const listArgs: Record<string, unknown> = {limit: state.historyLimit};
  if (state.workspaceContext?.workspaceFile) {
    listArgs.workspace_file = state.workspaceContext.workspaceFile;
  }
  if (state.workspaceContext && state.workspaceContext.workspaceFolders.length > 0) {
    listArgs.workspace_folders = state.workspaceContext.workspaceFolders;
  }
  return listArgs;
}

function applyListRunsPayload(listRes: ListRunsToolResponse): boolean {
  if (typeof listRes.origin === 'string' && listRes.origin.trim()) {
    state.origin = listRes.origin.trim();
  }
  const gotControlFromList = applyControlPayload(listRes);
  mergeWorkspaceMetadata(listRes as Record<string, unknown>);
  if (Array.isArray(listRes.runs)) {
    state.runs = listRes.runs;
  }
  applyOriginFallback();
  ensureSelectedRunMatchesScope();
  return gotControlFromList;
}

function applyRunDetailPayload(det: RunDetail): void {
  state.detail = det;
  applyOriginFallback();
  if (det.tasks.length > 0 && !det.tasks.some((t) => t.task_id === state.selectedTaskId)) {
    state.selectedTaskId = det.tasks[0].task_id;
  }
  if (state.pendingFocusRunId === det.run_id) {
    let prefsChanged = false;
    if (state.projectFilter && det.project_key !== state.projectFilter) {
      state.projectFilter = '';
      prefsChanged = true;
    }
    if (hasWorkspaceContext(state.workspaceContext) && !doesRunMatchWorkspace(det, state.workspaceContext)) {
      if (state.scopeMode !== 'all') {
        state.scopeMode = 'all';
        prefsChanged = true;
      }
    }
    if (prefsChanged) persistViewState();
    state.pendingFocusRunId = '';
  }
}

function clearSelectRunLoadingTimer(): void {
  if (selectRunLoadingTimer) {
    window.clearTimeout(selectRunLoadingTimer);
    selectRunLoadingTimer = 0;
  }
}

function cancelScheduledOfficeMount(): void {
  if (officeMountRafId && typeof window !== 'undefined' && typeof window.cancelAnimationFrame === 'function') {
    window.cancelAnimationFrame(officeMountRafId);
  }
  officeMountRafId = 0;
  if (officeMountTimer) {
    window.clearTimeout(officeMountTimer);
    officeMountTimer = 0;
  }
}

function isArchiveSummarySupported(): boolean {
  return typeof bridge?.getArchiveSummary === 'function';
}

function isArchiveListSupported(): boolean {
  return typeof bridge?.listArchive === 'function';
}

function isArchiveDrawerSupported(): boolean {
  return typeof bridge?.scanArchive === 'function';
}

function isArchivePinSupported(): boolean {
  return typeof bridge?.setArchivePin === 'function';
}

function isArchiveRunSupported(): boolean {
  return typeof bridge?.runArchive === 'function';
}

function isArchiveFeatureSupported(): boolean {
  return isArchiveSummarySupported() || isArchiveDrawerSupported() || isArchiveListSupported();
}

function archiveEntryKey(entry: Pick<ArchiveEntry, 'item_id' | 'id'>): string {
  return (entry.item_id || entry.id || '').trim();
}

function findSelectedArchivedEntry(): ArchiveEntry | null {
  if (!state.selectedArchivedId) return null;
  return (
    state.archivedEntries.find(
      (entry) =>
        archiveEntryKey(entry) === state.selectedArchivedId ||
        entry.id === state.selectedArchivedId,
    ) ?? null
  );
}

function isRunPinned(runId: string, run?: {pinned?: boolean} | null): boolean {
  if (!runId) return false;
  if (run?.pinned === true) return true;
  return state.pinnedRunIds.has(runId) || state.pinnedRunIds.has(`run:${runId}`);
}

function setRunPinnedState(idOrRunId: string, pinned: boolean): void {
  const clean = idOrRunId.trim();
  if (!clean) return;
  const bare = clean.startsWith('run:') ? clean.slice(4) : clean;
  if (pinned) {
    state.pinnedRunIds.add(clean);
    state.pinnedRunIds.add(bare);
    state.pinnedRunIds.add(`run:${bare}`);
  } else {
    state.pinnedRunIds.delete(clean);
    state.pinnedRunIds.delete(bare);
    state.pinnedRunIds.delete(`run:${bare}`);
  }
  for (const r of state.runs) {
    if (r.run_id === bare) r.pinned = pinned;
  }
  if (state.detail && state.detail.run_id === bare) {
    state.detail.pinned = pinned;
  }
  for (const entry of state.archivedEntries) {
    if (archiveEntryKey(entry) === clean || entry.id === bare) {
      entry.pinned = pinned;
    }
  }
}

function syncPinnedFromScan(scan: ArchiveScanResult | null): void {
  if (!scan) return;
  if (Array.isArray(scan.blocked)) {
    for (const item of scan.blocked) {
      const reasons = Array.isArray(item.blocked_reasons) ? item.blocked_reasons : [];
      if (reasons.includes('pinned')) {
        const key = (item.item_id || item.id || '').trim();
        if (key) {
          state.pinnedRunIds.add(key);
          if (item.id) state.pinnedRunIds.add(item.id);
        }
      }
    }
  }
}

function getActiveRunArchiveBlockReasons(det: RunDetail, runSummary?: RunSummary): string[] {
  const reasons: string[] = [];
  const push = (code: string): void => {
    if (code && !reasons.includes(code)) reasons.push(code);
  };
  if (
    isActiveStatus(det.status) ||
    isNeedsInputStatus(det.status) ||
    det.tasks.some((task) => isActiveStatus(task.status) || isNeedsInputStatus(task.status))
  ) {
    push('active_status');
  }
  if (det.has_uncleaned_worktree || runSummary?.has_uncleaned_worktree) {
    push('uncleaned_worktree');
  }
  if (isRunPinned(det.run_id, det) || isRunPinned(det.run_id, runSummary)) {
    push('pinned');
  }
  if (Array.isArray(state.archiveScan?.blocked)) {
    const matched = state.archiveScan.blocked.find(
      (item) => item.id === det.run_id || item.item_id === `run:${det.run_id}`,
    );
    if (matched && Array.isArray(matched.blocked_reasons)) {
      for (const code of matched.blocked_reasons) {
        if (code !== 'within_recent_quota') {
          push(code);
        }
      }
    }
  }
  return reasons;
}

function computeArchivedEntryDaysUntilPurge(entry: ArchiveEntry): number | null {
  if (entry.pinned) return null;
  const extended = entry as ArchivedOverviewEntry;
  if (
    typeof extended.days_until_purgeable === 'number' &&
    Number.isFinite(extended.days_until_purgeable)
  ) {
    return Math.max(0, Math.ceil(extended.days_until_purgeable));
  }
  const purgeDays = state.monitorConfig.retention?.purge_after_archive_days;
  if (typeof purgeDays === 'number' && Number.isFinite(purgeDays) && entry.archived_at) {
    const ts = Date.parse(entry.archived_at);
    if (Number.isFinite(ts)) {
      const elapsedDays = Math.max(0, (Date.now() - ts) / (24 * 60 * 60 * 1000));
      return Math.max(0, Math.ceil(purgeDays - elapsedDays));
    }
  }
  return null;
}

function formatArchivedShortDate(raw: string | undefined): string {
  if (!raw) return '';
  const trimmed = raw.trim();
  if (!trimmed) return '';
  const match = /^(\d{4}-\d{2}-\d{2})/.exec(trimmed);
  return match ? match[1] : trimmed;
}

async function refreshArchiveSummary(force = false): Promise<ArchiveSummary | null> {
  if (!isArchiveSummarySupported()) return null;
  if (state.archiveSummaryInFlight) return state.archiveSummary;
  if (
    !force &&
    state.archiveSummaryFetchedAt > 0 &&
    Date.now() - state.archiveSummaryFetchedAt < ARCHIVE_SUMMARY_POLL_MS
  ) {
    return state.archiveSummary;
  }
  state.archiveSummaryInFlight = true;
  try {
    const summary = await bridge.getArchiveSummary!({
      origin: state.origin || undefined,
    });
    state.archiveSummary = summary;
    state.archiveSummaryFetchedAt = Date.now();
    if (dom.mounted) {
      renderControlBar();
      const sidebarFilterHtml = buildSidebarFilterSlotHtml();
      if (dom.sidebarFilterSlot && sidebarFilterHtml !== dom.lastSidebarFilterHtml) {
        dom.sidebarFilterSlot.innerHTML = sidebarFilterHtml;
        dom.sidebarFilterSlot.hidden = sidebarFilterHtml === '';
        dom.lastSidebarFilterHtml = sidebarFilterHtml;
      }
    }
    return summary;
  } catch {
    state.archiveSummaryFetchedAt = Date.now();
    return null;
  } finally {
    state.archiveSummaryInFlight = false;
  }
}

async function refreshArchivedList(opts?: {type?: 'run' | 'plan' | 'repo_temp' | string}): Promise<ArchiveEntry[]> {
  if (!isArchiveListSupported()) return [];
  if (state.archiveListInFlight) return state.archivedEntries;
  state.archiveListInFlight = true;
  try {
    const res = await bridge.listArchive!({
      type: opts?.type ?? 'run',
      origin: state.origin || undefined,
    });
    const entries = Array.isArray(res?.entries) ? res.entries : [];
    state.archivedEntries = entries;
    state.archivedListLoaded = true;
    if (
      state.sidebarMode === 'archived' &&
      (!state.selectedArchivedId || !findSelectedArchivedEntry())
    ) {
      state.selectedArchivedId = entries[0] ? archiveEntryKey(entries[0]) : null;
      state.archivedPreviewDetail = null;
      state.archivedPreviewError = '';
      state.artifacts = null;
      state.artifactsKey = '';
    }
    archiveDrawer?.setArchivedList(entries);
    if (dom.mounted) render();
    return entries;
  } catch {
    return state.archivedEntries;
  } finally {
    state.archiveListInFlight = false;
  }
}

async function refreshArchiveScanAndList(): Promise<ArchiveScanResult | null> {
  if (!isArchiveDrawerSupported()) return null;
  const [scan, listRes] = await Promise.all([
    bridge.scanArchive!({include_repo: true, origin: state.origin || undefined}),
    isArchiveListSupported()
      ? bridge.listArchive!({origin: state.origin || undefined}).catch(() => null)
      : Promise.resolve(null),
  ]);
  state.archiveScan = scan;
  if (scan?.summary) {
    state.archiveSummary = scan.summary;
    state.archiveSummaryFetchedAt = Date.now();
  }
  syncPinnedFromScan(scan);
  const allEntries = Array.isArray(listRes?.entries) ? listRes.entries : state.archivedEntries;
  if (Array.isArray(listRes?.entries)) {
    state.archivedEntries = listRes.entries.filter((e) => !e.kind || e.kind === 'run');
    state.archivedListLoaded = true;
  }
  archiveDrawer?.setScanResult(scan, allEntries);
  if (dom.mounted) render();
  return scan;
}

async function refreshAfterArchiveMutation(): Promise<void> {
  await Promise.all([
    refreshAll(true, true),
    refreshArchiveSummary(true),
    isArchiveListSupported() ? refreshArchivedList({type: 'run'}) : Promise.resolve([]),
  ]);
}

function openArchiveDrawer(initialTab?: ArchiveDrawerTabId): void {
  if (!isArchiveDrawerSupported()) return;
  mountShell();
  const targetTab: ArchiveDrawerTabId =
    initialTab ??
    (state.archiveSummary &&
    state.archiveSummary.candidate_count === 0 &&
    state.archiveSummary.purge_candidate_count > 0
      ? 'purge'
      : 'candidates');
  archiveDrawer?.open(targetTab);
  void archiveDrawer?.refresh();
}

function setSidebarMode(mode: 'active' | 'archived'): void {
  if (mode === 'archived' && !isArchiveListSupported()) return;
  if (state.sidebarMode === mode) return;
  state.sidebarMode = mode;
  state.archivedPreviewDetail = null;
  state.archivedPreviewLoading = false;
  state.archivedPreviewError = '';
  state.artifacts = null;
  state.artifactsKey = '';
  if (mode === 'archived') {
    if (!state.selectedArchivedId && state.archivedEntries.length > 0) {
      state.selectedArchivedId = archiveEntryKey(state.archivedEntries[0]);
    }
    render();
    void refreshArchivedList({type: 'run'});
  } else {
    render();
  }
}

function selectArchivedEntry(entryKey: string): void {
  if (!entryKey) return;
  state.selectedArchivedId = entryKey;
  state.archivedPreviewDetail = null;
  state.archivedPreviewLoading = false;
  state.archivedPreviewError = '';
  state.selectedTaskId = '';
  state.artifacts = null;
  state.artifactsKey = '';
  render();
}

async function loadArchivedRunPreview(entry: ArchiveEntry): Promise<void> {
  if (typeof bridge?.previewArchivedRun !== 'function') return;
  const runId = (entry.id || entry.item_id || '').trim();
  if (!runId) return;
  state.archivedPreviewLoading = true;
  state.archivedPreviewError = '';
  render();
  try {
    const raw = await bridge.previewArchivedRun(runId, entry.origin || state.origin || undefined);
    const det = raw as unknown as RunDetail;
    if (!det || !det.run_id) {
      throw new Error('Invalid archived preview payload');
    }
    state.archivedPreviewDetail = det;
    state.selectedTaskId = det.tasks?.[0]?.task_id ?? '';
    state.artifacts = null;
    state.artifactsKey = '';
    if (state.activeTab !== 'timeline' && state.selectedTaskId) {
      void refreshTaskArtifactsIfNeeded(true);
    }
  } catch (err) {
    state.archivedPreviewDetail = null;
    state.archivedPreviewError = t('archive.preview.load_failed', {
      error: err instanceof Error ? err.message : String(err),
    });
  } finally {
    state.archivedPreviewLoading = false;
    render();
  }
}

function exitArchivedPreview(): void {
  state.archivedPreviewDetail = null;
  state.archivedPreviewLoading = false;
  state.archivedPreviewError = '';
  state.artifacts = null;
  state.artifactsKey = '';
  render();
}

async function handleTogglePinItem(
  itemId: string,
  nextPinned: boolean,
  origin?: string,
): Promise<void> {
  if (!isArchivePinSupported() || state.archiveActionInFlight || !itemId) return;
  state.archiveActionInFlight = true;
  render();
  try {
    await bridge.setArchivePin!(itemId, nextPinned, origin || state.origin || undefined);
    setRunPinnedState(itemId, nextPinned);
    state.statusBannerTone = 'ok';
    state.statusBanner = nextPinned
      ? t('archive.drawer.pin_success', {id: itemId})
      : t('archive.drawer.unpin_success', {id: itemId});
    await refreshArchiveSummary(true);
    if (state.sidebarMode === 'archived' && isArchiveListSupported()) {
      await refreshArchivedList({type: 'run'});
    }
  } catch (err) {
    state.statusBannerTone = 'bad';
    state.statusBanner = t('archive.drawer.action_failed', {
      error: err instanceof Error ? err.message : String(err),
    });
  } finally {
    state.archiveActionInFlight = false;
    render();
  }
}

async function handleArchiveActiveRun(runId: string): Promise<void> {
  if (!isArchiveRunSupported() || state.archiveActionInFlight || !runId) return;
  state.archiveActionInFlight = true;
  render();
  try {
    const itemId = runId.startsWith('run:') ? runId : `run:${runId}`;
    const res = await bridge.runArchive!({
      ids: [itemId],
      dry_run: false,
      origin: state.origin || undefined,
    });
    const archivedCount = Array.isArray(res?.archived) ? res.archived.length : 1;
    state.statusBannerTone = 'ok';
    state.statusBanner = t('archive.drawer.archive_success', {count: archivedCount});
    if (state.selectedRunId === runId) {
      setSelectedRunId('');
      state.detail = null;
      state.selectedTaskId = '';
      state.artifacts = null;
      state.artifactsKey = '';
    }
    await refreshAfterArchiveMutation();
  } catch (err) {
    state.statusBannerTone = 'bad';
    state.statusBanner = t('archive.drawer.action_failed', {
      error: err instanceof Error ? err.message : String(err),
    });
  } finally {
    state.archiveActionInFlight = false;
    render();
  }
}

async function handleRestoreArchivedEntry(entry: ArchiveEntry): Promise<void> {
  if (typeof bridge?.restoreArchive !== 'function' || state.archiveActionInFlight) return;
  const itemId = archiveEntryKey(entry);
  if (!itemId) return;
  state.archiveActionInFlight = true;
  render();
  try {
    await bridge.restoreArchive(itemId, entry.origin || state.origin || undefined);
    state.statusBannerTone = 'ok';
    state.statusBanner = t('archive.drawer.restore_success', {id: entry.id || itemId});
    state.archivedPreviewDetail = null;
    state.archivedPreviewError = '';
    state.selectedArchivedId = null;
    state.sidebarMode = 'active';
    const restoredRunId = (entry.id || '').trim();
    if (restoredRunId) {
      setSelectedRunId(restoredRunId);
      state.pendingFocusRunId = restoredRunId;
    }
    await refreshAfterArchiveMutation();
  } catch (err) {
    state.statusBannerTone = 'bad';
    state.statusBanner = t('archive.drawer.action_failed', {
      error: err instanceof Error ? err.message : String(err),
    });
  } finally {
    state.archiveActionInFlight = false;
    render();
  }
}

async function handlePurgeArchivedEntry(entry: ArchiveEntry): Promise<void> {
  if (typeof bridge?.purgeArchive !== 'function' || state.archiveActionInFlight || entry.pinned) return;
  const itemId = archiveEntryKey(entry);
  if (!itemId) return;
  const confirmed = await openPurgeConfirmModal({
    count: 1,
    totalBytes: entry.archive_size_bytes || 0,
    labels: [entry.run_name || entry.id || itemId],
  });
  if (!confirmed) return;
  state.archiveActionInFlight = true;
  render();
  try {
    const res = await bridge.purgeArchive({
      ids: [itemId],
      confirm: true,
      origin: entry.origin || state.origin || undefined,
    });
    const count = Array.isArray(res?.purged) ? res.purged.length : 1;
    state.statusBannerTone = 'ok';
    state.statusBanner = t('archive.drawer.purge_success', {count});
    state.archivedPreviewDetail = null;
    state.archivedPreviewError = '';
    state.selectedArchivedId = null;
    await refreshAfterArchiveMutation();
  } catch (err) {
    state.statusBannerTone = 'bad';
    state.statusBanner = t('archive.drawer.action_failed', {
      error: err instanceof Error ? err.message : String(err),
    });
  } finally {
    state.archiveActionInFlight = false;
    render();
  }
}

async function refreshTaskArtifactsIfNeeded(forceArtifacts = false): Promise<void> {
  const isArchivedPreview =
    state.sidebarMode === 'archived' && Boolean(state.archivedPreviewDetail);
  const activeRunId = isArchivedPreview
    ? state.archivedPreviewDetail!.run_id
    : state.selectedRunId;
  if ((state.activeTab !== 'diff' && state.activeTab !== 'logs') || !activeRunId || !state.selectedTaskId) {
    return;
  }
  const key = `${isArchivedPreview ? 'archived:' : ''}${activeRunId}:${state.selectedTaskId}`;
  const isBusy = !isArchivedPreview && Boolean(state.detail && isActiveStatus(state.detail.status));
  if (!forceArtifacts && state.artifactsKey === key && !isBusy) {
    return;
  }
  if (state.artifactsInFlight) return;
  state.artifactsInFlight = true;
  const reqRunId = activeRunId;
  const reqTaskId = state.selectedTaskId;
  try {
    let art: TaskArtifacts | null = null;
    if (isArchivedPreview) {
      if (typeof bridge?.getArchivedTaskDiff === 'function') {
        const entry = findSelectedArchivedEntry();
        const raw = await bridge.getArchivedTaskDiff(
          reqRunId,
          reqTaskId,
          entry?.origin || state.origin || undefined,
        );
        art = raw as unknown as TaskArtifacts;
      }
    } else {
      art = await callAppToolRaw<TaskArtifacts>('app_get_task_diff', {
        run_id: reqRunId,
        task_id: reqTaskId,
      });
    }
    const stillMatches = isArchivedPreview
      ? state.sidebarMode === 'archived' &&
        state.archivedPreviewDetail?.run_id === reqRunId &&
        state.selectedTaskId === reqTaskId
      : state.sidebarMode === 'active' &&
        state.selectedRunId === reqRunId &&
        state.selectedTaskId === reqTaskId;
    if (art && stillMatches) {
      state.artifacts = art;
      state.artifactsKey = key;
      render();
    }
  } finally {
    state.artifactsInFlight = false;
  }
}

function applyAdminSnapshot(snapshot: AdminStreamSnapshot): void {
  if (!snapshot || typeof snapshot !== 'object') return;
  if (typeof snapshot.origin === 'string' && snapshot.origin.trim()) {
    state.origin = snapshot.origin.trim();
  }
  applyControlPayload(snapshot);
  if (Array.isArray(snapshot.runs)) {
    state.runs = snapshot.runs as RunSummary[];
  }
  if (snapshot.detail && typeof snapshot.detail === 'object') {
    const det = snapshot.detail as RunDetail;
    if (!state.selectedRunId || det.run_id === state.selectedRunId) {
      state.detail = det;
      if (state.switchingRun && det.run_id === state.selectedRunId) {
        clearSelectRunLoadingTimer();
        state.switchingRun = false;
      }
      if (det.tasks.length > 0 && !det.tasks.some((t) => t.task_id === state.selectedTaskId)) {
        state.selectedTaskId = det.tasks[0].task_id;
      }
    }
  }
  applyOriginFallback();
  ensureSelectedRunMatchesScope();
  render();
  if (state.dropdownOpen) renderPickerMenu();
  if (state.activeTab !== 'timeline' && state.selectedRunId && state.selectedTaskId) {
    const key = `${state.selectedRunId}:${state.selectedTaskId}`;
    if (state.artifactsKey !== key || (state.detail && isActiveStatus(state.detail.status))) {
      void refreshTaskArtifactsIfNeeded(false);
    }
  }
}

function closeEventSubscription(): void {
  if (unsubscribeEvents) {
    unsubscribeEvents();
    unsubscribeEvents = null;
  }
  subscribedRunId = '';
  state.sseConnected = false;
}

function ensureEventSubscription(): void {
  if (typeof bridge.subscribeEvents !== 'function' || !state.autoRefresh) {
    closeEventSubscription();
    return;
  }
  const targetRunId = state.selectedRunId || '';
  if (unsubscribeEvents && subscribedRunId === targetRunId) {
    return;
  }
  closeEventSubscription();
  subscribedRunId = targetRunId;
  unsubscribeEvents = bridge.subscribeEvents({
    runId: targetRunId || undefined,
    onOpen: () => {
      state.sseConnected = true;
      renderControlBar();
      scheduleNextPoll();
      scheduleExternalSessionsPoll();
    },
    onState: (snapshot) => {
      state.sseConnected = true;
      applyAdminSnapshot(snapshot);
      scheduleNextPoll();
      scheduleExternalSessionsPoll();
    },
    onConfigUpdated: (cfg) => {
      state.configLoaded = true;
      applyMonitorConfig(cfg);
    },
    onFocus: (focus) => {
      applyFocusDirective(focus);
    },
    onError: () => {
      if (state.sseConnected) {
        state.sseConnected = false;
        renderControlBar();
      }
      scheduleNextPoll();
      scheduleExternalSessionsPoll();
    },
  });
}

async function refreshAll(forceArtifacts = false, isUserAction = false): Promise<void> {
  if (!isUserAction && state.pollInFlight) return;
  if (isUserAction) {
    state.actionInFlight = true;
  } else {
    state.pollInFlight = true;
  }

  const reqSeq = ++state.detailReqSeq;

  try {
    const listRes = await callAppToolRaw<ListRunsToolResponse>('app_list_runs', buildListRunsArgs());
    let gotControlFromList = false;
    if (listRes) {
      gotControlFromList = applyListRunsPayload(listRes);
    }

    if (!gotControlFromList && typeof bridge.getControlState === 'function') {
      try {
        const ctrl = await bridge.getControlState();
        if (reqSeq !== state.detailReqSeq) return;
        state.controlSupported = ctrl.supported;
        if (ctrl.supported) {
          state.pauseWrites = ctrl.pause_writes;
          state.activeLocks = ctrl.active_locks;
        }
        syncRuntimeVersion(ctrl.runtimeVersion);
      } catch {
        // Degrade smoothly if host does not support control state
      }
    }

    const activeRunId = state.selectedRunId;
    if (activeRunId) {
      const det = await callAppToolRaw<RunDetail>('app_get_run_detail', {run_id: activeRunId});
      if (reqSeq !== state.detailReqSeq || activeRunId !== state.selectedRunId) return;
      if (det && det.run_id) {
        applyRunDetailPayload(det);
      }
    } else {
      state.detail = null;
    }

    clearSelectRunLoadingTimer();
    state.switchingRun = false;

    if ((state.activeTab === 'diff' || state.activeTab === 'logs') && state.selectedRunId && state.selectedTaskId) {
      const key = `${state.selectedRunId}:${state.selectedTaskId}`;
      if (forceArtifacts || state.artifactsKey !== key || (state.detail && isActiveStatus(state.detail.status))) {
        const art = await callAppToolRaw<TaskArtifacts>('app_get_task_diff', {
          run_id: state.selectedRunId,
          task_id: state.selectedTaskId,
        });
        if (reqSeq !== state.detailReqSeq) return;
        if (art) {
          state.artifacts = art;
          state.artifactsKey = key;
        }
      }
    }

    render();
    if (state.dropdownOpen) renderPickerMenu();
    ensureEventSubscription();
    scheduleNextPoll();
    if (isArchiveSummarySupported()) {
      void refreshArchiveSummary(false);
    }
    if (officeDrawer && state.officeShowExternal && state.officeOpen) {
      void refreshExternalSessionsOnly(false);
    } else if (!state.officeShowExternal || !state.officeOpen) {
      clearExternalSessionsTimer();
    }
  } finally {
    if (reqSeq === state.detailReqSeq && state.switchingRun) {
      clearSelectRunLoadingTimer();
      state.switchingRun = false;
      if (dom.mounted) render();
    }
    if (isUserAction) {
      state.actionInFlight = false;
    } else {
      state.pollInFlight = false;
    }
  }
}

function clearExternalSessionsTimer(): void {
  if (state.externalSessionsTimer) {
    window.clearTimeout(state.externalSessionsTimer);
    state.externalSessionsTimer = 0;
  }
}

function shouldPollExternalSessions(): boolean {
  return shouldPollExternalSessionsState({
    autoRefresh: state.autoRefresh,
    officeShowExternal: state.officeShowExternal,
    officeOpen: state.officeOpen,
  });
}

function scheduleExternalSessionsPoll(opts?: {reset?: boolean}): void {
  if (!shouldPollExternalSessions()) {
    clearExternalSessionsTimer();
    return;
  }
  if (!opts?.reset && (state.externalSessionsTimer || state.externalSessionsInFlight)) {
    return;
  }
  clearExternalSessionsTimer();
  state.externalSessionsTimer = window.setTimeout(() => {
    state.externalSessionsTimer = 0;
    void refreshExternalSessionsOnly(true);
  }, EXTERNAL_SESSIONS_POLL_MS);
}

async function refreshExternalSessionsOnly(force = false): Promise<void> {
  if (!state.officeShowExternal || !state.officeOpen) {
    clearExternalSessionsTimer();
    return;
  }
  if (state.externalSessionsInFlight) return;
  if (
    !force &&
    state.externalSessionsFetchedAt > 0 &&
    Date.now() - state.externalSessionsFetchedAt < EXTERNAL_SESSIONS_POLL_MS
  ) {
    scheduleExternalSessionsPoll();
    return;
  }
  state.externalSessionsInFlight = true;
  try {
    const ext = await bridge.callTool<{sessions?: OfficeExternalSession[]}>('app_list_external_sessions', {
      max_age_seconds: state.monitorConfig.integrations.external_max_age_seconds,
    });
    if (!state.officeShowExternal) {
      state.externalSessions = [];
      return;
    }
    state.externalSessions = Array.isArray(ext?.sessions) ? ext.sessions : [];
    state.externalSessionsFetchedAt = Date.now();
    syncOfficeFromState();
  } catch {
    state.externalSessionsFetchedAt = Date.now();
  } finally {
    state.externalSessionsInFlight = false;
    scheduleExternalSessionsPoll({reset: true});
  }
}

function isMonitorViewportVisible(): boolean {
  if (typeof document === 'undefined') return true;
  if (document.hidden || document.visibilityState === 'hidden') return false;
  const isJsdom = typeof navigator !== 'undefined' && /jsdom/i.test(navigator.userAgent || '');
  if (!isJsdom && typeof document.documentElement?.getBoundingClientRect === 'function') {
    const rect = document.documentElement.getBoundingClientRect();
    if (rect && rect.width === 0 && rect.height === 0) {
      return false;
    }
  }
  return true;
}

async function pollMonitorFocus(): Promise<void> {
  if (state.focusPollInFlight || typeof bridge.consumeMonitorFocus !== 'function') return;
  if (!isMonitorViewportVisible()) return;
  state.focusPollInFlight = true;
  try {
    const focus = await bridge.consumeMonitorFocus();
    if (focus) {
      applyFocusDirective(focus);
    }
  } catch {
    // Ignore transient focus polling errors
  } finally {
    state.focusPollInFlight = false;
  }
}

function scheduleFocusPoll(): void {
  if (state.focusPollTimer) {
    window.clearTimeout(state.focusPollTimer);
    state.focusPollTimer = 0;
  }
  if (state.sseConnected || typeof bridge.consumeMonitorFocus !== 'function') return;
  state.focusPollTimer = window.setTimeout(() => {
    state.focusPollTimer = 0;
    void pollMonitorFocus().finally(() => {
      scheduleFocusPoll();
    });
  }, 1000);
}

function scheduleNextPoll(): void {
  if (state.pollTimer) {
    window.clearTimeout(state.pollTimer);
    state.pollTimer = 0;
  }
  state.focusPollInFlight = false;
  scheduleFocusPoll();
  if (!state.autoRefresh || state.sseConnected) return;
  const busy = Boolean(state.detail && isActiveStatus(state.detail.status)) || state.runs.some((r) => isActiveStatus(r.status));
  const baseMs = Math.max(1000, Math.min(15000, state.pollIntervalMs));
  const delay = busy ? baseMs : Math.min(15000, baseMs * 2);
  state.pollTimer = window.setTimeout(() => {
    void pollMonitorFocus();
    void refreshAll(false, false);
  }, delay);
}

async function openFileInPane(absPath: string): Promise<void> {
  const res = await bridge.openFile(absPath);
  if (!res.ok) {
    state.statusBanner = res.message || t('app.banner.open_file_failed', {path: absPath});
    render();
  }
}

async function handleCopyButtonClick(copyBtn: HTMLElement): Promise<void> {
  const copyId = copyBtn.dataset.copyId;
  if (!copyId) return;
  const text = getCopyText(copyId);
  if (text === undefined) {
    state.statusBanner = t('app.banner.copy_expired');
    render();
    return;
  }
  const res = await copyTextToClipboard(text, bridge);
  if (!res.ok) {
    state.statusBanner = res.message || t('clipboard.unsupported');
    render();
    return;
  }
  const existing = copyResetTimers.get(copyBtn);
  const origHtml = existing ? existing.origHtml : copyBtn.innerHTML;
  if (existing) {
    window.clearTimeout(existing.timer);
  }
  copyBtn.classList.add('is-copied');
  copyBtn.innerHTML = `${svgIcon('check')}<span>${esc(t('app.action.copied'))}</span>`;
  const timer = window.setTimeout(() => {
    copyBtn.classList.remove('is-copied');
    copyBtn.innerHTML = origHtml;
    copyResetTimers.delete(copyBtn);
  }, 1500);
  copyResetTimers.set(copyBtn, {timer, origHtml});
}

function getMermaidStateKey(card: Element, mermaidId: string): string {
  const keyedNode = card.closest<HTMLElement>('[data-node-key]');
  const prefix = keyedNode?.dataset.nodeKey || state.activeTargetKey || 'global';
  return `${prefix}:${mermaidId}`;
}

function applyMermaidRawState(card: Element, showSource: boolean): void {
  const stage = card.querySelector<HTMLElement>('.ad-mermaid-stage');
  const sourcePanel = card.querySelector<HTMLElement>('.ad-mermaid-source');
  const toggleBtn = card.querySelector<HTMLElement>('[data-toggle-mermaid-src]');
  if (!sourcePanel || !toggleBtn) return;

  if (showSource) {
    sourcePanel.hidden = false;
    if (stage && !stage.querySelector('.ad-mermaid-error')) {
      stage.hidden = true;
    }
    toggleBtn.setAttribute('aria-pressed', 'true');
    toggleBtn.classList.add('active');
    toggleBtn.textContent = t('app.action.mermaid_diagram');
  } else {
    sourcePanel.hidden = true;
    if (stage) {
      stage.hidden = false;
    }
    toggleBtn.setAttribute('aria-pressed', 'false');
    toggleBtn.classList.remove('active');
    toggleBtn.textContent = t('app.action.mermaid_source');
  }
}

function syncAndHydrateNode(node: HTMLElement): void {
  const cards = node.querySelectorAll<HTMLElement>('.ad-mermaid-card');
  for (const card of cards) {
    const toggleBtn = card.querySelector<HTMLElement>('[data-toggle-mermaid-src]');
    const mermaidId = toggleBtn?.dataset.toggleMermaidSrc;
    if (mermaidId) {
      const key = getMermaidStateKey(card, mermaidId);
      if (state.mermaidRawKeys.has(key)) {
        applyMermaidRawState(card, true);
      }
    }
  }
  void hydrateMermaidDiagrams(node);
  void hydrateMathFormulas(node);
}

function setupThemeObserver(): void {
  if (themeObserver || typeof MutationObserver === 'undefined') return;
  state.lastThemeSig = getMermaidThemeSig(document);
  if (document.documentElement.dataset.theme === 'dark' || document.documentElement.dataset.theme === 'light') {
    lastHostTheme = document.documentElement.dataset.theme;
  }
  themeObserver = new MutationObserver(() => {
    if (!applyingThemeOverride) {
      const observedTheme = document.documentElement.dataset.theme;
      if (observedTheme === 'light' || observedTheme === 'dark') {
        if (state.monitorConfig.appearance.theme === 'host') {
          lastHostTheme = observedTheme;
        } else if (observedTheme !== state.monitorConfig.appearance.theme) {
          lastHostTheme = observedTheme;
          applyAppearanceFromConfig(state.monitorConfig);
        }
      }
    }
    if (themeRafId) return;
    themeRafId = window.requestAnimationFrame(() => {
      themeRafId = 0;
      const nextSig = getMermaidThemeSig(document);
      if (nextSig === state.lastThemeSig) return;
      state.lastThemeSig = nextSig;
      officeDrawer?.setTheme(readOfficeTheme());
      if (!dom.tabContentEl) return;
      const renderedStages = dom.tabContentEl.querySelectorAll<HTMLElement>(
        '.ad-mermaid-stage[data-mermaid-rendered-theme]',
      );
      for (const stage of renderedStages) {
        stage.removeAttribute('data-mermaid-rendered-theme');
      }
      void hydrateMermaidDiagrams(dom.tabContentEl);
    });
  });
  themeObserver.observe(document.documentElement, {
    attributes: true,
    attributeFilter: ['data-theme', 'style', 'class'],
  });
  if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    try {
      const reducedMql = window.matchMedia('(prefers-reduced-motion: reduce)');
      const onReducedChange = () => {
        if (state.monitorConfig.appearance.reduced_motion === 'system') {
          applyAppearanceFromConfig(state.monitorConfig);
        }
      };
      if (typeof reducedMql.addEventListener === 'function') {
        reducedMql.addEventListener('change', onReducedChange);
      } else if (typeof reducedMql.addListener === 'function') {
        reducedMql.addListener(onReducedChange);
      }
    } catch {
      // Ignore matchMedia errors
    }
  }
}

async function handleCreateAcceptanceSession(opts?: {allowHostFallback?: boolean}): Promise<void> {
  if (!state.selectedRunId || state.handoffInFlight) return;
  const runId = state.selectedRunId;
  state.handoffInFlight = true;
  render();
  try {
    const payload = await callAppToolRaw<{
      handoff_prompt?: string;
      target_workspace?: string;
      target_project_label?: string;
      target_project_id?: string;
    }>('app_get_handoff', {
      run_id: runId,
    });
    const promptText = payload?.handoff_prompt;
    if (!promptText) return;
    const det = state.detail?.run_id === runId ? state.detail : null;
    const isSameWorkspace = Boolean(
      hasWorkspaceContext(state.workspaceContext) &&
      det &&
      doesRunMatchWorkspace(det, state.workspaceContext),
    );
    const hostProjectLabel = state.workspaceContext?.label || '';
    const targetProjectLabel = payload.target_project_label || det?.project_label || '';
    const result = await bridge.performHandoff(runId, promptText, {
      isSameWorkspace,
      allowHostFallback: Boolean(opts?.allowHostFallback),
      targetWorkspace: payload.target_workspace,
      targetProjectLabel,
      hostProjectLabel,
    });
    if (result.ok) {
      state.statusBannerTone = 'ok';
      state.handoffMismatchRunId = null;
      if (result.message) {
        state.statusBanner = result.message;
      } else if (bridge.getHandoffMode() === 'copy') {
        state.statusBanner = t('app.banner.handoff_copied');
      }
    } else if (result.workspaceMismatch) {
      state.statusBannerTone = 'warn';
      if (state.selectedRunId === runId) {
        state.handoffMismatchRunId = runId;
      }
      const copyRes = await copyTextToClipboard(promptText, bridge);
      if (copyRes.ok) {
        const target =
          result.targetProjectLabel || targetProjectLabel || payload.target_workspace || runId;
        const host = hostProjectLabel || '—';
        state.statusBanner = t('app.banner.handoff_mismatch_copied', {target, host});
      } else if (result.message) {
        state.statusBanner = result.message;
      }
    } else {
      state.statusBannerTone = 'bad';
      if (result.message) {
        state.statusBanner = result.message;
      }
    }
  } catch (err) {
    state.statusBannerTone = 'bad';
    state.statusBanner = err instanceof Error ? err.message : String(err);
  } finally {
    state.handoffInFlight = false;
    render();
  }
}

async function handleKillRun(): Promise<void> {
  if (!state.selectedRunId) return;
  await callAppToolRaw('app_kill_run', {run_id: state.selectedRunId});
  await refreshAll(true, true);
}

async function handleTogglePauseWrites(): Promise<void> {
  if (!bridge.setPauseWrites || state.pauseActionInFlight) return;
  const nextPaused = !state.pauseWrites.paused;
  const reason = nextPaused ? t('app.banner.pause_reason_console') : '';
  state.pauseActionInFlight = true;
  renderControlBar();
  try {
    const res = await bridge.setPauseWrites(nextPaused, reason);
    state.controlSupported = true;
    state.pauseWrites = res.pause_writes;
    state.statusBannerTone = res.pause_writes.paused ? 'warn' : 'ok';
    state.statusBanner = res.pause_writes.paused
      ? t('app.banner.pause_enabled')
      : t('app.banner.pause_disabled');
  } catch (err) {
    state.statusBannerTone = 'bad';
    state.statusBanner = t('app.banner.pause_failed', {error: String(err)});
  } finally {
    state.pauseActionInFlight = false;
    render();
  }
}

async function handleConfirmRollback(scope: 'run' | 'task'): Promise<void> {
  if (!bridge.rollbackRun || state.rollbackInFlight || !state.selectedRunId) return;
  const taskId = scope === 'task' ? state.selectedTaskId || undefined : undefined;
  state.rollbackInFlight = true;
  render();
  try {
    const report = await bridge.rollbackRun(state.selectedRunId, taskId);
    const banner = formatRollbackBanner(report);
    state.statusBannerTone = banner.tone;
    state.statusBanner = banner.message;
    state.confirmRollbackTarget = '';
    await refreshAll(true, true);
  } catch (err) {
    state.statusBannerTone = 'bad';
    state.statusBanner = t('app.banner.rollback_failed', {error: String(err)});
    state.confirmRollbackTarget = '';
  } finally {
    state.rollbackInFlight = false;
    render();
  }
}

function selectRun(runId: string, opts?: {fromFocus?: boolean}): void {
  if (!runId) return;
  state.sidebarMode = 'active';
  state.archivedPreviewDetail = null;
  state.archivedPreviewLoading = false;
  state.archivedPreviewError = '';
  const target = state.runs.find((r) => r.run_id === runId);
  if (target?.project_key) state.collapsedProjects.delete(target.project_key);
  if (opts?.fromFocus) {
    if (state.projectFilter && (!target || target.project_key !== state.projectFilter)) {
      state.projectFilter = '';
    }
    if (target && hasWorkspaceContext(state.workspaceContext) && !doesRunMatchWorkspace(target, state.workspaceContext)) {
      state.scopeMode = 'all';
      state.pendingFocusRunId = '';
    } else if (!target) {
      state.pendingFocusRunId = runId;
    } else {
      state.pendingFocusRunId = '';
    }
  } else {
    state.pendingFocusRunId = '';
  }
  const officeTaskId = state.pendingOfficeTaskId;
  state.pendingOfficeTaskId = '';
  const needsDetailSwitch = state.detail?.run_id !== runId;
  clearSelectRunLoadingTimer();
  state.switchingRun = false;
  setSelectedRunId(runId);
  state.selectedTaskId = officeTaskId;
  state.confirmRollbackTarget = '';
  state.artifacts = null;
  state.artifactsKey = '';
  state.dropdownOpen = false;
  state.runUsageOpen = false;
  syncPickerMenuVisibility();
  persistViewState();
  if (needsDetailSwitch && dom.mounted) {
    const targetRunId = runId;
    selectRunLoadingTimer = window.setTimeout(() => {
      selectRunLoadingTimer = 0;
      if (typeof document === 'undefined' || !dom.mounted) return;
      if (state.selectedRunId === targetRunId && state.detail?.run_id !== targetRunId) {
        state.switchingRun = true;
        render();
      }
    }, SELECT_RUN_LOADING_DELAY_MS);
  }
  render();
  ensureEventSubscription();
  void refreshAll(true, true);
}

function setScopeMode(mode: ScopeMode): void {
  state.pendingFocusRunId = '';
  state.hasExplicitToolRunId = false;
  state.confirmRollbackTarget = '';
  state.scopeMode = mode;
  const scoped = getScopedView();
  if (mode === 'workspace' && scoped.hasWorkspace) {
    if (!scoped.visibleRuns.some((r) => r.run_id === state.selectedRunId)) {
      setSelectedRunId(scoped.visibleRuns[0]?.run_id ?? '');
      state.selectedTaskId = '';
      state.artifacts = null;
      state.artifactsKey = '';
      if (!state.selectedRunId) state.detail = null;
    }
  } else if (mode === 'all' && !state.selectedRunId && scoped.visibleRuns.length > 0) {
    setSelectedRunId(scoped.visibleRuns[0].run_id);
    state.selectedTaskId = '';
    state.artifacts = null;
    state.artifactsKey = '';
  }
  persistViewState();
  scheduleConfigPatch({view: {default_scope: mode}});
  render();
  ensureEventSubscription();
  if (state.dropdownOpen) renderPickerMenu();
  if (state.selectedRunId && state.detail?.run_id !== state.selectedRunId) {
    void refreshAll(true, true);
  }
}

function setProjectFilter(projectKey: string): void {
  state.projectFilter = projectKey;
  state.confirmRollbackTarget = '';
  const scoped = getScopedView();
  state.projectFilter = scoped.effectiveProjectFilter;
  if (scoped.visibleRuns.length > 0 && !scoped.visibleRuns.some((r) => r.run_id === state.selectedRunId)) {
    setSelectedRunId(scoped.visibleRuns[0].run_id);
    state.selectedTaskId = '';
    state.artifacts = null;
    state.artifactsKey = '';
  }
  persistViewState();
  render();
  ensureEventSubscription();
  if (state.dropdownOpen) renderPickerMenu();
  if (state.selectedRunId && state.detail?.run_id !== state.selectedRunId) {
    void refreshAll(true, true);
  }
}

function syncPickerMenuVisibility(): void {
  if (!dom.pickerMenu || !dom.pickerTrigger) return;
  dom.pickerTrigger.setAttribute('aria-expanded', state.dropdownOpen ? 'true' : 'false');
  dom.pickerMenu.hidden = !state.dropdownOpen;
}

function syncAutoSwitches(): void {
  if (dom.chkAutoSidebar && dom.chkAutoSidebar.checked !== state.autoRefresh) {
    dom.chkAutoSidebar.checked = state.autoRefresh;
  }
  if (dom.chkAutoMobile && dom.chkAutoMobile.checked !== state.autoRefresh) {
    dom.chkAutoMobile.checked = state.autoRefresh;
  }
}

function syncSidebarLive(): void {
  const el = document.getElementById('sidebar-live');
  if (!el) return;
  const active = state.runs.some((r) => isActiveStatus(r.status));
  el.hidden = !active;
}

function bindAutoSwitch(input: HTMLInputElement | null): void {
  input?.addEventListener('change', () => {
    state.autoRefresh = Boolean(input.checked);
    persistViewState();
    scheduleConfigPatch({view: {auto_refresh: state.autoRefresh}});
    syncAutoSwitches();
    ensureEventSubscription();
    scheduleNextPoll();
    scheduleExternalSessionsPoll();
  });
}

function buildScopeFilterHtml(): string {
  const scoped = getScopedView();
  if (scoped.hasWorkspace) {
    const titleAttr = scoped.wsLabel
      ? ` title="${esc(t('app.scope.current_workspace_title', {label: scoped.wsLabel}))}"`
      : '';
    return `
      <div class="scope-filter-bar"${titleAttr}>
        <div class="seg-control scope-seg" role="group" aria-label="${esc(t('app.scope.aria_filter'))}">
          <button class="seg-btn${state.scopeMode === 'workspace' ? ' active' : ''}" type="button" data-scope-mode="workspace" aria-pressed="${state.scopeMode === 'workspace' ? 'true' : 'false'}">${esc(t('app.scope.current_workspace', {count: scoped.workspaceCount}))}</button>
          <button class="seg-btn${state.scopeMode === 'all' ? ' active' : ''}" type="button" data-scope-mode="all" aria-pressed="${state.scopeMode === 'all' ? 'true' : 'false'}">${esc(t('app.scope.all', {count: scoped.totalCount}))}</button>
        </div>
        ${scoped.wsLabel ? `<span class="scope-ws-label">${esc(scoped.wsLabel)}</span>` : ''}
      </div>`;
  }

  const projects = groupRunsByProject(state.runs);
  if (projects.length === 0) return '';
  const optionsHtml = [
    `<option value=""${scoped.effectiveProjectFilter === '' ? ' selected' : ''}>${esc(t('app.scope.all_projects', {count: scoped.totalCount}))}</option>`,
    ...projects.map(
      (p) =>
        `<option value="${esc(p.key)}"${scoped.effectiveProjectFilter === p.key ? ' selected' : ''}>${esc(p.label)} (${p.runs.length})</option>`,
    ),
  ].join('');
  return `
    <div class="scope-filter-bar">
      <select class="scope-project-select" data-project-filter aria-label="${esc(t('app.scope.aria_project_select'))}">
        ${optionsHtml}
      </select>
    </div>`;
}

function buildScopeEmptyHtml(compact: boolean): string {
  const scoped = getScopedView();
  const originPill = renderOriginPillHtml(state.origin);
  if (scoped.hasWorkspace && state.scopeMode === 'workspace' && scoped.workspaceCount === 0) {
    const actionBtn =
      scoped.totalCount > 0
        ? `<button class="btn${compact ? '' : ' btn-primary'} scope-view-all-btn" type="button" data-scope-mode="all">${esc(t('app.scope.view_all', {count: scoped.totalCount}))}</button>`
        : '';
    if (compact) {
      const compactText = scoped.wsLabel
        ? t('app.scope.empty_compact_named', {name: scoped.wsLabel})
        : t('app.scope.empty_compact');
      return `
        <div class="empty-state compact scope-empty">
          <div class="scope-empty-text">${esc(compactText)}</div>
          ${actionBtn}
        </div>`;
    }
    const emptyTitle = scoped.wsLabel
      ? t('app.scope.empty_title_named', {name: scoped.wsLabel})
      : t('app.scope.empty_title');
    return `
      <div class="empty-state scope-empty-main">
        <div class="scope-empty-title">${esc(emptyTitle)}</div>
        ${originPill ? `<div class="empty-origin-note">${originPill}<span>${esc(t('app.origin.note'))}</span></div>` : ''}
        <div class="scope-empty-sub">${
          scoped.totalCount > 0
            ? esc(t('app.scope.empty_other_workspaces', {count: scoped.totalCount}))
            : t('app.scope.empty_run_hint_html')
        }</div>
        ${actionBtn}
      </div>`;
  }
  return compact ? `<div class="empty-state compact">${esc(t('app.scope.empty_records'))}</div>` : '';
}

function renderPickerMenu(): void {
  if (!dom.pickerMenu) return;
  const scoped = getScopedView();
  const filterHtml = buildScopeFilterHtml();
  const groups = groupRunsByProject(scoped.visibleRuns);
  if (groups.length === 0) {
    const emptyBody =
      scoped.hasWorkspace && state.scopeMode === 'workspace' && scoped.workspaceCount === 0
        ? buildScopeEmptyHtml(true)
        : `<div class="picker-empty">${esc(t('app.scope.empty_picker'))}</div>`;
    dom.pickerMenu.innerHTML = `${filterHtml}${emptyBody}`;
    return;
  }

  const groupsHtml = groups
    .map((g) => {
      const optionsHtml = g.runs
        .map((r) => {
          const selected = r.run_id === state.selectedRunId;
          const repoTag = formatRepoTag(r.repos, g.label);
          const needsInputCount = getRunNeedsInputCount(r);
          const needsBadge =
            needsInputCount > 0
              ? `<span class="needs-input-count-badge" title="${esc(t('needs_input.banner_summary', {count: needsInputCount}))}">${esc(t('needs_input.badge'))} ${needsInputCount}</span>`
              : '';
          return `
            <button
              class="picker-option ${selected ? 'selected' : ''}${needsInputCount > 0 ? ' is-needs-input' : ''}"
              type="button"
              role="option"
              aria-selected="${selected ? 'true' : 'false'}"
              data-pick-run="${esc(r.run_id)}"
            >
              <div class="picker-option-main">
                <span class="picker-option-name">${esc(r.run_name)}</span>
                ${repoTag ? `<span class="picker-option-repo">${esc(repoTag)}</span>` : ''}
              </div>
              <div class="picker-option-right">
                ${needsBadge}
                ${statusMark(r.status)}
                <span class="picker-option-count">${r.completed_count}/${r.task_count}</span>
                <span class="picker-check">${selected ? svgIcon('check') : ''}</span>
              </div>
            </button>`;
        })
        .join('');

      const groupDot = g.hasNeedsInput
        ? '<span class="status-dot is-needs-input live"></span>'
        : g.hasActive
          ? '<span class="status-dot is-info live"></span>'
          : '';
      return `
        <div class="picker-group">
          <div class="picker-group-header" title="${esc(g.path)}">
            <span class="picker-group-name">${groupDot}${esc(g.label)}</span>
            <span class="picker-group-count">${g.runs.length}</span>
          </div>
          ${optionsHtml}
        </div>`;
    })
    .join('');

  dom.pickerMenu.innerHTML = `${filterHtml}${groupsHtml}`;
}

function buildTriggerHtml(): string {
  const scoped = getScopedView();
  const current =
    scoped.visibleRuns.find((r) => r.run_id === state.selectedRunId) ||
    state.runs.find((r) => r.run_id === state.selectedRunId) ||
    scoped.visibleRuns[0] ||
    null;
  if (!current) {
    const emptyText =
      scoped.hasWorkspace && state.scopeMode === 'workspace' && scoped.workspaceCount === 0
        ? scoped.wsLabel
          ? t('app.scope.empty_compact_named', {name: scoped.wsLabel})
          : t('app.scope.empty_compact')
        : t('app.scope.no_runs');
    return `<span class="picker-trigger-text">${esc(emptyText)}</span><span class="picker-caret">${svgIcon('chevron-down')}</span>`;
  }
  const projLabel = resolveProjectLabel(current);
  return `
    <span class="picker-trigger-left">
      <span class="project-pill">${esc(projLabel)}</span>
      <span class="picker-trigger-name">${esc(current.run_name)}</span>
    </span>
    <span class="picker-trigger-right">
      ${statusMark(current.status)}
      <span class="picker-caret">${svgIcon('chevron-down')}</span>
    </span>`;
}

function buildSidebarFilterSlotHtml(): string {
  const showSegment = isArchiveListSupported();
  const archivedCount = state.archivedListLoaded
    ? state.archivedEntries.length
    : (state.archiveSummary?.archived_count ?? state.archivedEntries.length);
  const archivedLabel =
    archivedCount > 0
      ? `${t('archive.sidebar.tab.archived')} (${archivedCount})`
      : t('archive.sidebar.tab.archived');
  const segmentHtml = showSegment
    ? `
      <div class="archive-segment-tabs seg-control" role="tablist" aria-label="${esc(t('archive.drawer.nav_aria'))}">
        <button
          class="seg-btn${state.sidebarMode === 'active' ? ' active' : ''}"
          type="button"
          role="tab"
          data-sidebar-mode="active"
          aria-selected="${state.sidebarMode === 'active' ? 'true' : 'false'}"
        >${esc(t('archive.sidebar.tab.active'))}</button>
        <button
          class="seg-btn${state.sidebarMode === 'archived' ? ' active' : ''}"
          type="button"
          role="tab"
          data-sidebar-mode="archived"
          aria-selected="${state.sidebarMode === 'archived' ? 'true' : 'false'}"
        >${esc(archivedLabel)}</button>
      </div>`
    : '';
  const scopeHtml = state.sidebarMode === 'active' ? buildScopeFilterHtml() : '';
  return `${segmentHtml}${scopeHtml}`;
}

function buildArchivedSidebarHtml(): string {
  if (state.archivedEntries.length === 0) {
    return `<div class="empty-state compact">${esc(t('archive.sidebar.archived_empty'))}</div>`;
  }
  return state.archivedEntries
    .map((entry) => {
      const key = archiveEntryKey(entry);
      const selected = key === state.selectedArchivedId;
      const title = (entry.run_name || entry.id || key).trim();
      const sizeText = formatBytes(entry.archive_size_bytes);
      const shortDate = formatArchivedShortDate(entry.archived_at);
      const daysUntilPurge = computeArchivedEntryDaysUntilPurge(entry);
      const pinHtml = entry.pinned
        ? `<span class="pin-badge" title="${esc(t('archive.header.pinned_badge'))}">${extraSvgIcon('pin')}</span>`
        : '';
      const purgeMetaHtml =
        daysUntilPurge !== null
          ? `<span class="archived-item-purge-days">${esc(`${daysUntilPurge} ${t('settings.unit.days')}`)}</span>`
          : '';
      return `
        <div class="run-item archived-run-item${selected ? ' active' : ''}${entry.pinned ? ' is-pinned' : ''}" data-archived-id="${esc(key)}">
          <div class="run-item-title-row">
            <span class="run-item-title">${esc(title)}</span>
            ${pinHtml}
          </div>
          <div class="run-item-meta archived-item-meta">
            <span class="run-item-status-group">
              ${entry.status ? statusMark(entry.status) : ''}
              <span class="archived-item-size">${esc(sizeText)}</span>
            </span>
            <span class="archived-item-right">
              ${shortDate ? `<span class="archived-item-date">${esc(shortDate)}</span>` : ''}
              ${purgeMetaHtml}
            </span>
          </div>
        </div>`;
    })
    .join('');
}

function buildSidebarHtml(): string {
  if (state.sidebarMode === 'archived') {
    return buildArchivedSidebarHtml();
  }
  const scoped = getScopedView();
  const groups = groupRunsByProject(scoped.visibleRuns);
  if (groups.length === 0) {
    return buildScopeEmptyHtml(true);
  }
  return groups
    .map((g) => {
      const collapsed = state.collapsedProjects.has(g.key);
      const itemsHtml = collapsed
        ? ''
        : g.runs
            .map((r) => {
              const repoTag = formatRepoTag(r.repos, g.label);
              const needsInputCount = getRunNeedsInputCount(r);
              const pinned = isRunPinned(r.run_id, r);
              const pinBadge = pinned
                ? `<span class="pin-badge" title="${esc(t('archive.header.pinned_badge'))}">${extraSvgIcon('pin')}</span>`
                : '';
              const needsBadge =
                needsInputCount > 0
                  ? `<span class="needs-input-count-badge" title="${esc(t('needs_input.banner_summary', {count: needsInputCount}))}">${esc(t('needs_input.badge'))} ${needsInputCount}</span>`
                  : '';
              return `
                <div class="run-item ${r.run_id === state.selectedRunId ? 'active' : ''}${needsInputCount > 0 ? ' is-needs-input' : ''}" data-run-id="${esc(r.run_id)}">
                  <div class="run-item-title-row">
                    <span class="run-item-title">${esc(r.run_name)}</span>
                    ${pinBadge}
                  </div>
                  ${repoTag ? `<div class="run-item-repo">${esc(repoTag)}</div>` : ''}
                  <div class="run-item-meta">
                    <span class="run-item-status-group">${statusMark(r.status)}${needsBadge}</span>
                    <span>${r.completed_count}/${r.task_count}</span>
                  </div>
                </div>`;
            })
            .join('');

      const groupDot = g.hasNeedsInput
        ? '<span class="status-dot is-needs-input live"></span>'
        : g.hasActive
          ? '<span class="status-dot is-info live"></span>'
          : '';
      return `
        <div class="project-group ${collapsed ? 'collapsed' : ''}">
          <button
            class="project-group-header"
            type="button"
            data-toggle-project="${esc(g.key)}"
            title="${esc(g.path)}"
            aria-expanded="${collapsed ? 'false' : 'true'}"
          >
            <span class="project-group-left">
              <span class="project-chevron">${svgIcon(collapsed ? 'chevron-right' : 'chevron-down')}</span>
              ${groupDot}
              <span class="project-group-name">${esc(g.label)}</span>
            </span>
            <span class="project-group-count">${g.runs.length}</span>
          </button>
          ${collapsed ? '' : `<div class="project-group-items">${itemsHtml}</div>`}
        </div>`;
    })
    .join('');
}

function extraSvgIcon(name: 'lock' | 'shield' | 'rollback' | 'pin' | 'archive' | 'restore'): string {
  const paths: Record<'lock' | 'shield' | 'rollback' | 'pin' | 'archive' | 'restore', string> = {
    lock: '<rect x="3.4" y="7.2" width="9.2" height="6.4" rx="1.4"/><path d="M5.2 7.2V5.3a2.8 2.8 0 0 1 5.6 0v1.9"/>',
    shield: '<path d="M8 2.2 13 4.3v3.5c0 3-2 5.2-5 6.1-3-.9-5-3.1-5-6.1V4.3z"/><path d="M6.3 6.2v3.6M9.7 6.2v3.6"/>',
    rollback: '<path d="M3.2 6.5H10a3.4 3.4 0 1 1 0 6.8H6.2"/><path d="M5.8 3.8 3 6.5l2.8 2.7"/>',
    pin: '<path d="M9.8 2.6 13.4 6.2 11.7 7.9l-.6-.6-2.5 2.5.4 1.6-1.2 1.2-2.2-2.2-2.8 2.8 2.8-2.8-2.2-2.2 1.2-1.2 1.6.4 2.5-2.5-.6-.6z"/>',
    archive: '<rect x="2.2" y="3" width="11.6" height="3" rx="0.9"/><path d="M3.4 6v6.2c0 .6.5 1.1 1.1 1.1h7c.6 0 1.1-.5 1.1-1.1V6"/><path d="M6.3 8.8h3.4"/>',
    restore: '<path d="M3.2 8a4.8 4.8 0 1 0 1.4-3.4L3 6.2"/><path d="M3 3.2v3h3"/>',
  };
  return `<svg class="ad-icon" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths[name]}</svg>`;
}

function buildArchivePillHtml(): string {
  if (!isArchiveDrawerSupported() && !isArchiveSummarySupported()) return '';
  const summary = state.archiveSummary;
  const pendingCount = (summary?.candidate_count ?? 0) + (summary?.purge_candidate_count ?? 0);
  const pendingBytes = (summary?.reclaimable_bytes ?? 0) + (summary?.purge_bytes ?? 0);
  const canOpen = isArchiveDrawerSupported();
  if (pendingCount > 0) {
    const sizeText = formatBytes(pendingBytes);
    const label = `${t('archive.topbar.badge', {count: pendingCount})} · ${sizeText}`;
    const title = t('archive.topbar.badge_title', {count: pendingCount, size: sizeText});
    return `<button class="archive-pill-badge has-backlog" type="button" id="btn-open-archive-drawer" ${canOpen ? '' : 'disabled'} title="${esc(title)}" aria-label="${esc(title)}">${extraSvgIcon('archive')}<span>${esc(label)}</span></button>`;
  }
  const cleanTitle = t('archive.header.open_drawer_title');
  return `<button class="archive-pill-badge is-clean" type="button" id="btn-open-archive-drawer" ${canOpen ? '' : 'disabled'} title="${esc(cleanTitle)}" aria-label="${esc(t('archive.header.open_drawer_btn'))}">${extraSvgIcon('archive')}<span>${esc(t('archive.header.open_drawer_btn'))}</span></button>`;
}

function buildControlBarHtml(): string {
  const mergedLocks = mergeActiveResourceLocks(state.activeLocks, state.detail);
  const archivePillHtml = buildArchivePillHtml();
  const showBar = state.controlSupported || state.sseSupported || mergedLocks.length > 0 || archivePillHtml !== '';
  if (!showBar) return '';

  const sseHtml = state.sseSupported
    ? `<span class="sse-pill ${state.sseConnected ? 'is-live' : 'is-reconnecting'}" title="${esc(
        state.sseConnected ? t('app.control.sse_live_title') : t('app.control.sse_reconnecting_title'),
      )}"><span class="status-dot ${state.sseConnected ? 'is-ok live' : 'is-warn'}"></span><span>${esc(
        state.sseConnected ? t('app.control.sse_live') : t('app.control.sse_reconnecting'),
      )}</span></span>`
    : '';

  let locksHtml = '';
  if (mergedLocks.length === 0) {
    locksHtml = `<span class="lock-pill is-idle" title="${esc(t('app.control.locks_idle_title'))}">${extraSvgIcon('lock')}<span>${esc(t('app.control.locks_idle'))}</span></span>`;
  } else {
    const tooltip = mergedLocks
      .map((lk) => {
        const owner = lk.task_id ? `${lk.run_id}/${lk.task_id}` : lk.run_id;
        return owner ? `${lk.lock} (${owner})` : lk.lock;
      })
      .join('\n');
    const tags = mergedLocks
      .slice(0, 3)
      .map((lk) => {
        const tagLabel = lk.task_id ? `${lk.lock} · ${lk.task_id}` : lk.lock;
        return `<span class="lock-tag" title="${esc(tooltip)}">${esc(tagLabel)}</span>`;
      })
      .join('');
    const moreTag = mergedLocks.length > 3 ? `<span class="lock-tag is-more">+${mergedLocks.length - 3}</span>` : '';
    locksHtml = `<span class="locks-group" title="${esc(tooltip)}"><span class="lock-pill is-busy">${extraSvgIcon('lock')}<span>${esc(t('app.control.locks_busy', {count: mergedLocks.length}))}</span></span>${tags}${moreTag}</span>`;
  }

  const pauseReasonHtml =
    state.pauseWrites.paused && state.pauseWrites.reason
      ? `<span class="pause-reason-pill" title="${esc(state.pauseWrites.reason)}">${esc(state.pauseWrites.reason)}</span>`
      : '';

  const pauseTitle = state.pauseWrites.paused
    ? t('app.control.pause_active_title', {
        reason: state.pauseWrites.reason
          ? t('app.control.pause_active_reason_wrap', {reason: state.pauseWrites.reason})
          : '',
      })
    : t('app.control.pause_idle_title');

  const pauseBtnHtml = state.controlSupported
    ? `<button class="btn pause-toggle-btn${state.pauseWrites.paused ? ' is-paused' : ''}" type="button" id="btn-pause-writes" aria-pressed="${
        state.pauseWrites.paused ? 'true' : 'false'
      }" ${state.pauseActionInFlight ? 'disabled' : ''} title="${esc(pauseTitle)}">${
        state.pauseWrites.paused ? svgIcon('alert') : extraSvgIcon('shield')
      }<span>${esc(
        state.pauseActionInFlight
          ? t('app.control.pause_switching')
          : state.pauseWrites.paused
            ? t('app.control.pause_active')
            : t('app.control.pause_btn'),
      )}</span></button>`
    : '';

  return `
    <div class="control-bar-inner${state.pauseWrites.paused ? ' is-paused' : ''}">
      <div class="control-bar-left">
        ${sseHtml}
        ${locksHtml}
      </div>
      <div class="control-bar-right">
        ${archivePillHtml}
        ${pauseReasonHtml}
        ${pauseBtnHtml}
      </div>
    </div>`;
}

function renderControlBar(): void {
  if (!dom.controlBarSlot) return;
  const html = buildControlBarHtml();
  if (html !== dom.lastControlBarHtml) {
    dom.controlBarSlot.innerHTML = html;
    dom.controlBarSlot.hidden = html === '';
    dom.lastControlBarHtml = html;
  }
}

function taskMetaIconHtml(item: TaskMetaDescriptor): string {
  if (item.key === 'usage') return svgIcon('usage');
  if (item.tone === 'err' || item.tone === 'warn') return svgIcon('alert');
  if (item.tone === 'ok') return svgIcon('check');
  return '<span class="status-dot is-info"></span>';
}

function formatExactTokenNumber(n: number): string {
  return Math.round(n).toLocaleString('en-US');
}

function renderUsageAttemptsTableHtml(
  attempts: readonly Record<string, unknown>[] | null | undefined,
  fallbackWorker: string,
): string {
  if (!Array.isArray(attempts) || attempts.length === 0) return '';
  const showTable =
    attempts.length > 1 ||
    attempts.some((a) => Boolean(a.resumed) || Boolean(a.retry_reason) || a.ok === false);
  if (!showTable) return '';

  const rowsHtml = attempts
    .map((attempt, idx) => {
      const worker = typeof attempt.worker === 'string' && attempt.worker.trim() ? attempt.worker.trim() : '-';
      const model = typeof attempt.model === 'string' && attempt.model.trim() ? attempt.model.trim() : '';
      const workerModel = model ? `${worker} · ${model}` : worker;
      const dur = isValidUsageNumber(attempt.duration_seconds)
        ? `${Number(attempt.duration_seconds.toFixed(1))}s`
        : '-';
      const attemptUsage =
        attempt.usage && typeof attempt.usage === 'object'
          ? (attempt.usage as Record<string, unknown>)
          : null;
      let tokLabel = '-';
      if (hasTaskTokenUsage(attemptUsage)) {
        tokLabel = formatUsageCompactLabel(attemptUsage, {worker: worker !== '-' ? worker : fallbackWorker}) || '-';
      } else if (attemptUsage && Boolean(attemptUsage.acp_unavailable)) {
        tokLabel = t('helpers.meta.usage_na');
      }

      const tags: string[] = [];
      if (attempt.resumed) {
        tags.push(`<span class="usage-attempt-tag is-info">${esc(t('app.meta.usage.attempt_resumed'))}</span>`);
      }
      if (attempt.retry_reason) {
        tags.push(`<span class="usage-attempt-tag is-warn">${esc(t('app.meta.usage.attempt_retry'))}</span>`);
      }
      if (attempt.ok === false) {
        tags.push(`<span class="usage-attempt-tag is-err">${esc(t('app.meta.usage.attempt_failed'))}</span>`);
      }
      const rowCls = attempt.ok === false ? ' class="is-failed"' : '';

      return `
        <tr${rowCls}>
          <td class="usage-attempt-idx">${idx + 1}${tags.length ? ` ${tags.join('')}` : ''}</td>
          <td class="usage-attempt-worker">${esc(workerModel)}</td>
          <td class="usage-attempt-dur">${esc(dur)}</td>
          <td class="usage-attempt-tok">${esc(tokLabel)}</td>
        </tr>`;
    })
    .join('');

  return `
    <div class="usage-attempts">
      <div class="usage-attempts-title">${esc(t('app.meta.usage.attempts_title', {count: attempts.length}))}</div>
      <div class="usage-attempts-table-wrap">
        <table class="usage-attempts-table">
          <thead>
            <tr>
              <th>${esc(t('app.meta.usage.attempt_col_index'))}</th>
              <th>${esc(t('app.meta.usage.attempt_col_worker'))}</th>
              <th>${esc(t('app.meta.usage.attempt_col_duration'))}</th>
              <th>${esc(t('app.meta.usage.attempt_col_tokens'))}</th>
            </tr>
          </thead>
          <tbody>${rowsHtml}</tbody>
        </table>
      </div>
    </div>`;
}

function renderTaskUsageMetaCard(task: TaskDetail): string {
  const usage = task.usage && typeof task.usage === 'object' ? task.usage : {};
  const attemptsHtml = renderUsageAttemptsTableHtml(task.attempts, task.worker);

  if (!hasTaskTokenUsage(usage) && Boolean(usage.acp_unavailable)) {
    return `
      <div class="task-meta-card is-muted" data-task-meta-card="usage" data-usage-state="acp_unavailable">
        <div class="task-meta-card-head">
          <span class="task-meta-card-title">${svgIcon('usage')}<span>${esc(t('app.meta.usage_title'))}</span></span>
          <span class="usage-na-chip">${esc(t('helpers.meta.usage_na'))}</span>
        </div>
        <div class="task-meta-card-body">
          <div class="usage-unavailable-note">${esc(t('app.meta.usage_acp_unavailable_body'))}</div>
          ${attemptsHtml}
        </div>
      </div>`;
  }

  interface UsageMetricEntry {
    key: string;
    label: string;
    value: string;
    title?: string;
    cls?: string;
  }

  const metrics: UsageMetricEntry[] = [];
  const pushTokenMetric = (key: string, labelKey: string, raw: unknown, cls?: string): void => {
    if (!isValidUsageNumber(raw)) return;
    metrics.push({
      key,
      label: t(labelKey),
      value: formatTokenCount(raw),
      title: formatExactTokenNumber(raw),
      cls,
    });
  };

  pushTokenMetric('input', 'app.meta.usage.input', usage.input_tokens);
  pushTokenMetric('cache_read', 'app.meta.usage.cache_read', usage.cache_read_input_tokens);
  pushTokenMetric('cache_write', 'app.meta.usage.cache_write', usage.cache_creation_input_tokens);
  pushTokenMetric('output', 'app.meta.usage.output', usage.output_tokens);
  pushTokenMetric('thinking', 'app.meta.usage.thinking', usage.thinking_tokens);
  pushTokenMetric('reasoning', 'app.meta.usage.reasoning', usage.reasoning_tokens);

  const effectiveTotal = computeEffectiveTotalTokens(usage, task.worker);
  if (effectiveTotal !== null) {
    metrics.push({
      key: 'total',
      label: t('app.meta.usage.total'),
      value: formatTokenCount(effectiveTotal),
      title: formatExactTokenNumber(effectiveTotal),
      cls: 'is-total',
    });
  }

  if (isValidUsageNumber(usage.total_cost_usd)) {
    metrics.push({
      key: 'cost',
      label: t('app.meta.usage.cost'),
      value: formatCostUsd(usage.total_cost_usd),
      title: `$${usage.total_cost_usd}`,
    });
  }

  if (isValidUsageNumber(usage.num_turns)) {
    metrics.push({
      key: 'turns',
      label: t('app.meta.usage.turns'),
      value: String(Math.round(usage.num_turns)),
    });
  }

  if (typeof usage.usage_source === 'string' && usage.usage_source.trim()) {
    const src = usage.usage_source.trim();
    metrics.push({
      key: 'source',
      label: t('app.meta.usage.source'),
      value: src,
      title: src,
      cls: 'is-source',
    });
  }

  const metricsHtml = metrics
    .map((m) => {
      const titleAttr = m.title ? ` title="${esc(m.title)}"` : '';
      const extraCls = m.cls ? ` ${m.cls}` : '';
      return `
        <div class="usage-metric-item${extraCls}" data-usage-metric="${esc(m.key)}"${titleAttr}>
          <span class="usage-metric-label">${esc(m.label)}</span>
          <span class="usage-metric-value">${esc(m.value)}</span>
        </div>`;
    })
    .join('');

  return `
    <div class="task-meta-card is-info" data-task-meta-card="usage" data-usage-state="available">
      <div class="task-meta-card-head">
        <span class="task-meta-card-title">${svgIcon('usage')}<span>${esc(t('app.meta.usage_title'))}</span></span>
      </div>
      <div class="task-meta-card-body">
        <div class="usage-metrics-grid">${metricsHtml}</div>
        ${attemptsHtml}
      </div>
    </div>`;
}

function renderTaskMetaCard(
  det: RunDetail,
  task: TaskDetail,
  item: TaskMetaDescriptor,
  opts: {showTaskRollbackBtn: boolean; rollbackArmed: boolean; taskTargetKey: string},
): string {
  if (item.key === 'checkpoint') {
    if (task.rolled_back) {
      return `
        <div class="task-meta-card is-ok" data-task-meta-card="checkpoint">
          <div class="task-meta-card-head">
            <span class="task-meta-card-title">${svgIcon('check')}<span>${esc(t('app.meta.checkpoint_rolled_back_title'))}</span></span>
          </div>
          <div class="task-meta-card-body">${esc(t('app.meta.checkpoint_rolled_back_body'))}</div>
        </div>`;
    }
    const dirtySuffix = t('helpers.meta.checkpoint_dirty_suffix');
    const repoSummary = (task.checkpoints || [])
      .map((c) => `${c.repo}${c.was_dirty ? dirtySuffix : ''}`)
      .join(t('helpers.meta.list_separator'));
    let actionHtml = '';
    if (opts.showTaskRollbackBtn) {
      if (opts.rollbackArmed) {
        actionHtml = `
          <span class="rollback-confirm-group">
            <button class="btn btn-danger" type="button" data-rollback-confirm="task" ${state.rollbackInFlight ? 'disabled' : ''}>${extraSvgIcon('rollback')}<span>${esc(state.rollbackInFlight ? t('app.header.rollback_running') : t('app.meta.rollback_task_confirm'))}</span></button>
            <button class="btn" type="button" data-rollback-cancel ${state.rollbackInFlight ? 'disabled' : ''}>${esc(t('common.cancel'))}</button>
          </span>`;
      } else {
        actionHtml = `<button class="btn btn-warn" type="button" data-rollback-arm="${esc(opts.taskTargetKey)}" ${state.rollbackInFlight ? 'disabled' : ''}>${extraSvgIcon('rollback')}<span>${esc(t('app.meta.rollback_task_btn'))}</span></button>`;
      }
    }
    return `
      <div class="task-meta-card is-info" data-task-meta-card="checkpoint">
        <div class="task-meta-card-head">
          <span class="task-meta-card-title"><span class="status-dot is-info"></span><span>${esc(t('app.meta.checkpoint_title'))}</span></span>
          ${actionHtml ? `<div class="task-meta-card-actions">${actionHtml}</div>` : ''}
        </div>
        <div class="task-meta-card-body">${t('app.meta.checkpoint_body_html', {repos: esc(repoSummary)})}</div>
      </div>`;
  }

  if (item.key === 'verify') {
    const ok = task.verify_exit_code === 0;
    const cmd = task.verify_cmd || '';
    const out = task.verify_output || '';
    const copyCmdBtn = cmd
      ? `<button class="card-act-btn" type="button" data-copy-id="${esc(registerCopyText(cmd))}" aria-label="${esc(t('app.action.copy_cmd_aria'))}">${svgIcon('copy')}<span>${esc(t('app.action.copy_cmd'))}</span></button>`
      : '';
    const copyOutBtn = out
      ? `<button class="card-act-btn" type="button" data-copy-id="${esc(registerCopyText(out))}" aria-label="${esc(t('app.action.copy_output_aria'))}">${svgIcon('copy')}<span>${esc(t('app.action.copy_output'))}</span></button>`
      : '';
    return `
      <div class="task-meta-card is-${ok ? 'ok' : 'err'}" data-task-meta-card="verify">
        <div class="task-meta-card-head">
          <span class="task-meta-card-title">${svgIcon(ok ? 'check' : 'alert')}<span>${esc(t('app.meta.verify_title', {code: task.verify_exit_code}))}</span></span>
          ${copyCmdBtn || copyOutBtn ? `<div class="task-meta-card-actions">${copyCmdBtn}${copyOutBtn}</div>` : ''}
        </div>
        <div class="task-meta-card-body">
          ${cmd ? `<div class="task-meta-cmd"><code>${esc(cmd)}</code></div>` : ''}
          ${out ? `<pre class="code-block">${esc(out)}</pre>` : ''}
        </div>
      </div>`;
  }

  if (item.key === 'error') {
    const errText = task.error || '';
    const copyBtn = errText
      ? `<button class="card-act-btn" type="button" data-copy-id="${esc(registerCopyText(errText))}" aria-label="${esc(t('app.action.copy_error_aria'))}">${svgIcon('copy')}<span>${esc(t('app.action.copy'))}</span></button>`
      : '';
    return `
      <div class="task-meta-card is-err" data-task-meta-card="error">
        <div class="task-meta-card-head">
          <span class="task-meta-card-title">${svgIcon('alert')}<span>${esc(t('app.meta.error_title'))}</span></span>
          ${copyBtn ? `<div class="task-meta-card-actions">${copyBtn}</div>` : ''}
        </div>
        <div class="task-meta-card-body"><div class="task-meta-text">${esc(errText)}</div></div>
      </div>`;
  }

  if (item.key === 'read_repo_violations') {
    return `
      <div class="task-meta-card is-err" data-task-meta-card="read_repo_violations">
        <div class="task-meta-card-head">
          <span class="task-meta-card-title">${svgIcon('alert')}<span>${esc(t('app.meta.read_repo_violations_title'))}</span></span>
        </div>
        <div class="task-meta-card-body"><code>${esc(JSON.stringify(task.read_repo_violations))}</code></div>
      </div>`;
  }

  if (item.key === 'out_of_bounds') {
    return `
      <div class="task-meta-card is-warn" data-task-meta-card="out_of_bounds">
        <div class="task-meta-card-head">
          <span class="task-meta-card-title">${svgIcon('alert')}<span>${esc(t('app.meta.out_of_bounds_title'))}</span></span>
        </div>
        <div class="task-meta-card-body"><code>${esc(JSON.stringify(task.out_of_bounds_files))}</code></div>
      </div>`;
  }

  if (item.key === 'usage') {
    return renderTaskUsageMetaCard(task);
  }

  // fallback
  return `
    <div class="task-meta-card is-warn" data-task-meta-card="fallback">
      <div class="task-meta-card-head">
        <span class="task-meta-card-title">${svgIcon('alert')}<span>${esc(t('app.meta.fallback_title'))}</span></span>
      </div>
      <div class="task-meta-card-body">${t('app.meta.fallback_body_html', {from: esc(task.fallback_from)})}</div>
    </div>`;
}

function renderTaskMeta(det: RunDetail, task: TaskDetail | null): void {
  if (!dom.taskMetaSlot) return;
  if (!task) {
    if (!dom.taskMetaSlot.hidden || dom.lastTaskMetaSig !== '') {
      dom.taskMetaSlot.hidden = true;
      dom.taskMetaSlot.innerHTML = '';
      dom.lastTaskMetaSig = '';
    }
    return;
  }

  const descriptors = buildTaskMetaDescriptors(task);
  if (descriptors.length === 0) {
    if (!dom.taskMetaSlot.hidden || dom.lastTaskMetaSig !== '') {
      dom.taskMetaSlot.hidden = true;
      dom.taskMetaSlot.innerHTML = '';
      dom.lastTaskMetaSig = '';
    }
    return;
  }

  const rollbackableTasks = collectRollbackableTasks(det);
  const showTaskRollbackBtn =
    state.controlSupported &&
    typeof bridge.rollbackRun === 'function' &&
    canRollbackTask(task) &&
    rollbackableTasks.length > 1;
  const taskTargetKey = `task:${det.run_id}:${task.task_id}`;
  const rollbackArmed = showTaskRollbackBtn && state.confirmRollbackTarget === taskTargetKey;

  const entries = descriptors.map((item) => {
    const fullKey = `${det.run_id}:${task.task_id}:${item.key}`;
    const forceOpen = item.key === 'checkpoint' && !task.rolled_back && rollbackArmed;
    const open = isTaskMetaItemExpanded(item, state.taskMetaExpanded, fullKey, forceOpen);
    return {item, fullKey, open};
  });

  const sig = hashString(
    JSON.stringify({
      l: getUiLocale(),
      r: det.run_id,
      t: task.task_id,
      items: entries.map((e) => [e.item.key, e.item.tone, e.item.label, e.item.title ?? '', e.open]),
      err: task.error ?? '',
      vc: task.verify_cmd ?? '',
      ve: task.verify_exit_code,
      vo: task.verify_output ?? '',
      rrv: task.read_repo_violations,
      oob: task.out_of_bounds_files,
      fb: task.fallback_from ?? '',
      rb: task.rolled_back ?? false,
      ck: task.checkpoints ?? [],
      us: task.usage ?? {},
      at: task.attempts ?? [],
      srb: showTaskRollbackBtn,
      ra: rollbackArmed,
      rif: state.rollbackInFlight,
    }),
  );

  if (sig === dom.lastTaskMetaSig && !dom.taskMetaSlot.hidden) {
    return;
  }

  const prevDetailsScroll =
    dom.taskMetaSlot.querySelector<HTMLElement>('.task-meta-details')?.scrollTop ?? 0;

  const pillsHtml = entries
    .map(({item, fullKey, open}) => {
      const titleAttr = item.title ? ` title="${esc(item.title)}"` : '';
      return `
        <button
          class="task-meta-pill is-${item.tone}${open ? ' is-open' : ''}"
          type="button"
          data-toggle-task-meta="${esc(fullKey)}"
          data-task-meta-key="${esc(item.key)}"
          aria-expanded="${open ? 'true' : 'false'}"${titleAttr}
        >
          <span class="task-meta-pill-icon">${taskMetaIconHtml(item)}</span>
          <span class="task-meta-pill-label">${esc(item.label)}</span>
          ${svgIcon(open ? 'chevron-down' : 'chevron-right', 'task-meta-pill-chevron')}
        </button>`;
    })
    .join('');

  const openEntries = entries.filter((e) => e.open);
  const detailsHtml =
    openEntries.length > 0
      ? `<div class="task-meta-details">${openEntries
          .map((e) =>
            renderTaskMetaCard(det, task, e.item, {
              showTaskRollbackBtn,
              rollbackArmed,
              taskTargetKey,
            }),
          )
          .join('')}</div>`
      : '';

  dom.taskMetaSlot.innerHTML = `<div class="task-meta-bar">${pillsHtml}</div>${detailsHtml}`;
  dom.taskMetaSlot.hidden = false;
  dom.lastTaskMetaSig = sig;

  const nextDetails = dom.taskMetaSlot.querySelector<HTMLElement>('.task-meta-details');
  if (nextDetails) nextDetails.scrollTop = prevDetailsScroll;
}

function renderTimelineItem(
  item: TimelineItem,
  task: TaskDetail,
  opts: {open: boolean; isRaw: boolean; streaming: boolean; stepKey: string; rawKey: string},
): string {
  const time = formatClock(item);
  const titleText = resolveTimelineTitle(item);
  const mdCtx: MarkdownContext = {
    repoRoots: task.repo_roots,
    changedFiles: task.changed_files,
    streaming: opts.streaming,
  };

  if (item.kind === 'thinking' || item.kind === 'tool') {
    const icon: IconName = item.kind === 'thinking' ? 'thinking' : 'tool';
    const preview = opts.open ? '' : `<span class="tl-step-preview">${esc(formatStepPreview(item.detail))}</span>`;
    let body = '';
    if (opts.open && item.detail) {
      const copyId = registerCopyText(item.detail);
      if (item.kind === 'thinking') {
        const inner = opts.isRaw
          ? `<pre class="tl-step-raw">${esc(item.detail)}</pre>`
          : `<div class="md-body md-thinking">${renderMarkdown(item.detail, mdCtx)}</div>`;
        body = `
          <div class="tl-step-body tl-step-thinking">
            <div class="tl-step-toolbar">
              <button class="card-act-btn${opts.isRaw ? ' active' : ''}" type="button" data-toggle-raw="${esc(opts.rawKey)}" aria-pressed="${opts.isRaw ? 'true' : 'false'}" title="${esc(opts.isRaw ? t('app.action.raw_to_rendered_title') : t('app.action.raw_to_source_title'))}">${svgIcon(opts.isRaw ? 'eye' : 'code')}<span>${esc(t('app.action.raw'))}</span></button>
              <button class="card-act-btn" type="button" data-copy-id="${esc(copyId)}" aria-label="${esc(t('app.action.copy_thinking_aria'))}">${svgIcon('copy')}<span>${esc(t('app.action.copy'))}</span></button>
            </div>
            ${inner}
          </div>`;
      } else {
        body = `
          <div class="tl-step-body tl-step-tool">
            <div class="tl-step-toolbar">
              <button class="card-act-btn" type="button" data-copy-id="${esc(copyId)}" aria-label="${esc(t('app.action.copy_tool_aria'))}">${svgIcon('copy')}<span>${esc(t('app.action.copy'))}</span></button>
            </div>
            <pre class="tl-step-raw">${esc(item.detail)}</pre>
          </div>`;
      }
    }
    return `
      <div class="tl-step${opts.open ? ' is-open' : ''}">
        <button class="tl-step-head" type="button" data-toggle-step="${esc(opts.stepKey)}" aria-expanded="${opts.open ? 'true' : 'false'}">
          ${svgIcon(opts.open ? 'chevron-down' : 'chevron-right')}
          ${svgIcon(icon)}
          <span class="tl-step-title">${esc(titleText)}</span>
          ${preview}
          <span class="tl-step-time">${esc(time)}</span>
        </button>
        ${body}
      </div>`;
  }

  if (item.kind === 'init' || item.kind === 'system') {
    return `
      <div class="tl-inline">
        <span class="tl-inline-title">${esc(titleText)}</span>
        <span class="tl-inline-time">${esc(time)}</span>
      </div>`;
  }

  if (item.kind === 'error') {
    const copyBtn = item.detail
      ? `<button class="card-act-btn" type="button" data-copy-id="${esc(registerCopyText(item.detail))}" aria-label="${esc(t('app.action.copy_error_aria'))}">${svgIcon('copy')}<span>${esc(t('app.action.copy'))}</span></button>`
      : '';
    return `
      <div class="tl-card kind-error">
        <div class="tl-card-head">
          <span class="tl-card-title">${svgIcon('alert')}<span>${esc(titleText)}</span></span>
          <div class="tl-card-actions">
            ${copyBtn}
            <span class="tl-card-time">${esc(time)}</span>
          </div>
        </div>
        ${item.detail ? `<div class="tl-card-body">${esc(item.detail)}</div>` : ''}
      </div>`;
  }

  const hasDetail = Boolean(item.detail);
  const copyBtn = hasDetail
    ? `<button class="card-act-btn" type="button" data-copy-id="${esc(registerCopyText(item.detail))}" aria-label="${esc(t('app.action.copy_content_aria'))}">${svgIcon('copy')}<span>${esc(t('app.action.copy'))}</span></button>`
    : '';
  const rawBtn = hasDetail
    ? `<button class="card-act-btn${opts.isRaw ? ' active' : ''}" type="button" data-toggle-raw="${esc(opts.rawKey)}" aria-pressed="${opts.isRaw ? 'true' : 'false'}" title="${esc(opts.isRaw ? t('app.action.raw_to_rendered_title') : t('app.action.raw_to_source_title'))}">${svgIcon(opts.isRaw ? 'eye' : 'code')}<span>${esc(t('app.action.raw'))}</span></button>`
    : '';
  const bodyHtml = hasDetail
    ? opts.isRaw
      ? `<pre class="code-block tl-raw-pre">${esc(item.detail)}</pre>`
      : `<div class="md-body">${renderMarkdown(item.detail, mdCtx)}</div>`
    : '';

  return `
    <div class="tl-card kind-${esc(item.kind)}">
      <div class="tl-card-head">
        <span class="tl-card-title">${esc(titleText)}</span>
        <div class="tl-card-actions">
          ${rawBtn}
          ${copyBtn}
          <span class="tl-card-time">${esc(time)}</span>
        </div>
      </div>
      ${bodyHtml}
    </div>`;
}

function renderLogSection(
  task: TaskDetail,
  sec: LogSectionItem,
  opts: {fullKey: string; open: boolean; rawKey: string; isRaw: boolean},
): string {
  const isPrompt = sec.sectionKey === 'prompt';
  const copyId = registerCopyText(sec.body);
  const rawBtn = isPrompt
    ? `<button class="card-act-btn${opts.isRaw ? ' active' : ''}" type="button" data-toggle-raw="${esc(opts.rawKey)}" aria-pressed="${opts.isRaw ? 'true' : 'false'}" title="${esc(opts.isRaw ? t('app.action.raw_to_rendered_title') : t('app.action.raw_to_source_title'))}">${svgIcon(opts.isRaw ? 'eye' : 'code')}<span>${esc(t('app.action.raw'))}</span></button>`
    : '';
  const copyBtn = `<button class="card-act-btn" type="button" data-copy-id="${esc(copyId)}" aria-label="${esc(t('app.action.copy_item_aria', {title: sec.title}))}">${svgIcon('copy')}<span>${esc(t('app.action.copy'))}</span></button>`;

  let bodyHtml = '';
  if (opts.open) {
    if (isPrompt) {
      bodyHtml = opts.isRaw
        ? `<pre class="code-block log-raw-pre">${esc(sec.body)}</pre>`
        : `<div class="log-md-body md-body">${renderMarkdown(sec.body, {
            repoRoots: task.repo_roots,
            changedFiles: task.changed_files,
          })}</div>`;
    } else {
      bodyHtml = renderLogHtml(sec.body, task.repo_roots);
    }
  }

  return `
    <section class="log-section${opts.open ? ' is-open' : ''}">
      <div class="log-section-head" role="button" tabindex="0" aria-expanded="${opts.open ? 'true' : 'false'}" data-toggle-log="${esc(opts.fullKey)}" data-log-section="${esc(sec.sectionKey)}">
        ${svgIcon(opts.open ? 'chevron-down' : 'chevron-right')}
        <span class="log-section-title">${esc(sec.title)}</span>
        <span class="log-section-stat">${esc(sec.stat)}</span>
        <div class="log-section-actions">
          ${rawBtn}
          ${copyBtn}
        </div>
      </div>
      ${bodyHtml}
    </section>`;
}

function renderOriginPillHtml(origin: string): string {
  const clean = origin.trim();
  if (!clean || clean === 'unknown') return '';
  return `<span class="origin-pill" title="${esc(t('app.origin.note'))}">${esc(originLabel(clean))}</span>`;
}

function acceptanceMeta(det: RunDetail): string {
  const notif = det.notifications;
  if (!notif) return '';
  const origin = typeof notif.origin === 'string' ? notif.origin : '';
  const convId = typeof notif.auto_conversation_id === 'string' ? notif.auto_conversation_id : '';
  const err = typeof notif.auto_conversation_error === 'string' ? notif.auto_conversation_error : '';
  const parts: string[] = [];
  if (origin) parts.push(t('app.header.origin_prefix', {origin: originLabel(origin)}));
  if (convId) parts.push(t('app.header.acceptance_session', {id: convId}));
  if (err) parts.push(t('app.header.acceptance_failed', {error: err}));
  return parts.length ? ` · ${parts.join(' · ')}` : '';
}

function renderRunUsageBadgeHtml(det: RunDetail, runSummary?: RunSummary): string {
  const summary = det.usage_summary ?? runSummary?.usage_summary ?? null;
  if (!summary) return '';

  const hasUsage = Boolean(summary.has_usage);
  const tasksTotal = isValidUsageNumber(summary.tasks_total) ? summary.tasks_total : det.tasks.length;
  const tasksWithUsage = isValidUsageNumber(summary.tasks_with_usage) ? summary.tasks_with_usage : 0;
  const tasksUnavailable = isValidUsageNumber(summary.tasks_unavailable) ? summary.tasks_unavailable : 0;
  if (!hasUsage && tasksUnavailable <= 0) return '';

  const totals = summary.totals || {};
  let badgeText = '';
  if (hasUsage) {
    const parts: string[] = [];
    if (isValidUsageNumber(totals.total_tokens)) {
      parts.push(`${formatTokenCount(totals.total_tokens)} tok`);
    }
    if (isValidUsageNumber(totals.total_cost_usd) && totals.total_cost_usd > 0) {
      parts.push(formatCostUsd(totals.total_cost_usd));
    }
    if (tasksTotal > 0) {
      parts.push(`${tasksWithUsage}/${tasksTotal}`);
    }
    badgeText = parts.join(' · ');
  } else {
    badgeText = t('app.header.usage_na_badge', {withUsage: tasksWithUsage, total: tasksTotal});
  }
  if (!badgeText) return '';

  const byWorker = Array.isArray(summary.by_worker) ? summary.by_worker : [];
  const tooltipLines: string[] = [
    t('app.header.usage_badge_title', {withUsage: tasksWithUsage, total: tasksTotal}),
  ];
  for (const row of byWorker) {
    const label = row.model ? `${row.worker || '-'}:${row.model}` : row.worker || '-';
    const rowParts: string[] = [];
    if (isValidUsageNumber(row.total_tokens) && row.total_tokens > 0) {
      rowParts.push(`${formatTokenCount(row.total_tokens)} tok`);
    }
    if (isValidUsageNumber(row.total_cost_usd) && row.total_cost_usd > 0) {
      rowParts.push(formatCostUsd(row.total_cost_usd));
    }
    const stat = rowParts.length > 0 ? rowParts.join(' · ') : t('helpers.meta.usage_na');
    tooltipLines.push(`${label} (×${row.tasks}): ${stat}`);
  }
  const tooltipText = tooltipLines.join('\n');

  const totalMetrics: Array<{key: string; label: string; value: string; title?: string}> = [];
  if (hasUsage) {
    const addTotal = (key: string, labelKey: string, val: unknown, requirePositive = false): void => {
      if (!isValidUsageNumber(val)) return;
      if (requirePositive && val <= 0) return;
      totalMetrics.push({
        key,
        label: t(labelKey),
        value: formatTokenCount(val),
        title: formatExactTokenNumber(val),
      });
    };
    addTotal('input', 'app.meta.usage.input', totals.input_tokens);
    addTotal('cache_read', 'app.meta.usage.cache_read', totals.cache_read_input_tokens, true);
    addTotal('cache_write', 'app.meta.usage.cache_write', totals.cache_creation_input_tokens, true);
    addTotal('output', 'app.meta.usage.output', totals.output_tokens);
    addTotal('thinking', 'app.meta.usage.thinking', totals.thinking_tokens, true);
    addTotal('reasoning', 'app.meta.usage.reasoning', totals.reasoning_tokens, true);
    addTotal('total', 'app.meta.usage.total', totals.total_tokens);
    if (isValidUsageNumber(totals.total_cost_usd) && totals.total_cost_usd > 0) {
      totalMetrics.push({
        key: 'cost',
        label: t('app.meta.usage.cost'),
        value: formatCostUsd(totals.total_cost_usd),
      });
    }
    if (isValidUsageNumber(totals.num_turns) && totals.num_turns > 0) {
      totalMetrics.push({
        key: 'turns',
        label: t('app.meta.usage.turns'),
        value: String(Math.round(totals.num_turns)),
      });
    }
  }

  const totalsHtml = totalMetrics.length
    ? `<div class="run-usage-totals">${totalMetrics
        .map(
          (m) =>
            `<div class="run-usage-total-cell" data-run-usage-metric="${esc(m.key)}"${m.title ? ` title="${esc(m.title)}"` : ''}><span class="run-usage-total-label">${esc(m.label)}</span><span class="run-usage-total-val">${esc(m.value)}</span></div>`,
        )
        .join('')}</div>`
    : '';

  const workerRowsHtml = byWorker.length
    ? `
      <div class="run-usage-section-title">${esc(t('app.header.usage_by_worker_title'))}</div>
      <div class="run-usage-worker-list">
        ${byWorker
          .map((row) => {
            const label = row.model ? `${row.worker || '-'}:${row.model}` : row.worker || '-';
            const hasRowTokens = isValidUsageNumber(row.total_tokens) && row.total_tokens > 0;
            const tokStr = hasRowTokens
              ? `${formatTokenCount(row.total_tokens)} tok`
              : t('helpers.meta.usage_na');
            const costStr =
              isValidUsageNumber(row.total_cost_usd) && row.total_cost_usd > 0
                ? formatCostUsd(row.total_cost_usd)
                : '';
            const statStr = costStr ? `${tokStr} · ${costStr}` : tokStr;
            return `
              <div class="run-usage-worker-row" data-worker-model="${esc(label)}">
                <span class="run-usage-worker-id">
                  <span class="run-usage-worker-name">${esc(label)}</span>
                  <span class="run-usage-worker-count">×${row.tasks}</span>
                </span>
                <span class="run-usage-worker-stat">${esc(statStr)}</span>
              </div>`;
          })
          .join('')}
      </div>`
    : '';

  const unavailableTag =
    tasksUnavailable > 0
      ? `<span class="run-usage-na-tag">${esc(t('app.header.usage_unavailable_count', {count: tasksUnavailable}))}</span>`
      : '';

  return `
    <div class="run-usage-wrap${state.runUsageOpen ? ' is-open' : ''}${hasUsage ? '' : ' is-muted'}">
      <button
        class="run-usage-badge${hasUsage ? '' : ' is-muted'}"
        type="button"
        data-toggle-run-usage
        aria-expanded="${state.runUsageOpen ? 'true' : 'false'}"
        aria-haspopup="dialog"
        title="${esc(tooltipText)}"
      >
        ${svgIcon('usage')}
        <span class="run-usage-badge-text">${esc(badgeText)}</span>
      </button>
      <div class="run-usage-popover" role="region" aria-label="${esc(t('app.header.usage_popover_aria'))}">
        <div class="run-usage-popover-head">
          <span class="run-usage-popover-title">${esc(t('app.header.usage_popover_title'))}</span>
          <span class="run-usage-popover-badges">
            <span class="run-usage-coverage-tag">${esc(t('app.header.usage_coverage', {withUsage: tasksWithUsage, total: tasksTotal}))}</span>
            ${unavailableTag}
          </span>
        </div>
        ${totalsHtml}
        ${workerRowsHtml}
      </div>
    </div>`;
}

function buildArchivedPreviewBannerHtml(entry: ArchiveEntry): string {
  const itemId = archiveEntryKey(entry);
  const canRestore = typeof bridge?.restoreArchive === 'function';
  return `
    <div class="archived-preview-banner" role="region" aria-label="${esc(t('archive.preview.banner_title'))}">
      <div class="archived-preview-banner-main">
        <span class="archived-preview-banner-icon">${extraSvgIcon('archive')}</span>
        <span class="archived-preview-banner-title">${esc(t('archive.preview.banner_title'))}</span>
        <span class="archived-preview-banner-desc">${esc(t('archive.preview.banner_desc'))}</span>
      </div>
      <div class="archived-preview-banner-actions">
        ${
          canRestore
            ? `<button class="btn btn-primary" type="button" data-archive-preview-action="restore" data-item-id="${esc(itemId)}" ${state.archiveActionInFlight ? 'disabled' : ''}>${extraSvgIcon('restore')}<span>${esc(t('archive.preview.restore_btn'))}</span></button>`
            : ''
        }
        <button class="btn" type="button" data-archive-preview-action="back">${esc(t('common.close'))}</button>
      </div>
    </div>`;
}

function buildRunHeaderHtml(
  det: RunDetail,
  selectedTask: TaskDetail | null,
  opts?: {readOnlyPreview?: boolean},
): string {
  const readOnlyPreview = Boolean(opts?.readOnlyPreview || det.archived);
  const handoffLabel = handoffButtonLabel(bridge.getHandoffMode());
  const canKill = !readOnlyPreview && isActiveStatus(det.status);
  const killLabel = det.runner_alive ? t('app.header.kill_stop') : t('app.header.kill_mark_failed');
  const runSummary = state.runs.find((r) => r.run_id === det.run_id);
  const projLabel =
    det.project_label_key === 'unclassified_project'
      ? t('timeline.unclassified_project')
      : det.project_label ||
        (runSummary?.project_label_key === 'unclassified_project'
          ? t('timeline.unclassified_project')
          : runSummary?.project_label || '');
  const originPillHtml = renderOriginPillHtml(state.origin);
  const roleBadgeHtml = renderRoleBadgeHtml(selectedTask?.role, selectedTask?.role_label);
  const runUsageBadgeHtml = renderRunUsageBadgeHtml(det, runSummary);

  const showRollback =
    !readOnlyPreview &&
    state.controlSupported &&
    typeof bridge.rollbackRun === 'function' &&
    canRollbackRun(det);
  let rollbackBtn = '';
  if (showRollback) {
    const runTargetKey = `run:${det.run_id}`;
    if (state.confirmRollbackTarget === runTargetKey) {
      rollbackBtn = `
        <span class="rollback-confirm-group">
          <button class="btn btn-danger" type="button" data-rollback-confirm="run" ${state.rollbackInFlight ? 'disabled' : ''}>${extraSvgIcon('rollback')}<span>${esc(state.rollbackInFlight ? t('app.header.rollback_running') : t('app.header.rollback_confirm'))}</span></button>
          <button class="btn" type="button" data-rollback-cancel ${state.rollbackInFlight ? 'disabled' : ''}>${esc(t('common.cancel'))}</button>
        </span>`;
    } else {
      rollbackBtn = `<button class="btn btn-warn" type="button" id="btn-rollback-run" data-rollback-arm="${esc(runTargetKey)}" ${state.rollbackInFlight ? 'disabled' : ''} title="${esc(t('app.header.rollback_title'))}">${extraSvgIcon('rollback')}<span>${esc(t('app.header.rollback_btn'))}</span></button>`;
    }
  }

  const acceptBtn =
    !readOnlyPreview && handoffLabel && !isActiveStatus(det.status)
      ? `<button class="btn btn-primary" type="button" id="btn-accept"${state.handoffInFlight ? ' disabled' : ''}>${svgIcon('session')}<span>${esc(state.handoffInFlight ? t('app.header.handoff_creating') : handoffLabel)}</span></button>`
      : '';
  const forceCurrentBtn =
    !readOnlyPreview &&
    !isActiveStatus(det.status) &&
    state.handoffMismatchRunId === det.run_id &&
    bridge.getHandoffMode() === 'new-session'
      ? `<button class="btn btn-warn" type="button" data-handoff-force-current${state.handoffInFlight ? ' disabled' : ''}>${svgIcon('session')}<span>${esc(t('app.header.handoff_force_current_workspace'))}</span></button>`
      : '';
  const killBtn = canKill
    ? `<button class="btn btn-danger" type="button" id="btn-kill">${svgIcon('stop')}<span>${esc(killLabel)}</span></button>`
    : '';

  let pinBtn = '';
  let archiveBtn = '';
  if (!readOnlyPreview) {
    const pinned = isRunPinned(det.run_id, det) || isRunPinned(det.run_id, runSummary);
    if (isArchivePinSupported()) {
      const pinLabel = pinned ? t('archive.header.unpin') : t('archive.header.pin');
      pinBtn = `<button class="btn header-pin-btn${pinned ? ' is-pinned' : ''}" type="button" id="btn-pin-run" data-pin-run-id="${esc(det.run_id)}" data-pinned="${pinned ? 'true' : 'false'}" ${state.archiveActionInFlight ? 'disabled' : ''} title="${esc(pinLabel)}">${extraSvgIcon('pin')}<span>${esc(pinLabel)}</span></button>`;
    }
    if (isArchiveRunSupported()) {
      const blockReasons = getActiveRunArchiveBlockReasons(det, runSummary);
      const isBlocked = blockReasons.length > 0;
      const blockTooltip = isBlocked
        ? blockReasons.map((code) => resolveBlockReasonLabel(code)).filter(Boolean).join('; ')
        : t('archive.header.archive_btn');
      archiveBtn = `<button class="btn header-archive-btn" type="button" id="btn-archive-run" data-archive-run-id="${esc(det.run_id)}" ${state.archiveActionInFlight || isBlocked ? 'disabled' : ''} title="${esc(blockTooltip)}">${extraSvgIcon('archive')}<span>${esc(t('archive.header.archive_btn'))}</span></button>`;
    }
  }

  const needsInputCount = det.tasks.filter((task) => isNeedsInputStatus(task.status)).length;
  const headerNeedsBadge =
    needsInputCount > 0
      ? `<span class="needs-input-count-badge is-header" title="${esc(t('needs_input.banner_summary', {count: needsInputCount}))}">${esc(t('needs_input.badge'))} ${needsInputCount}</span>`
      : '';

  return `
    <div class="run-header${needsInputCount > 0 || isNeedsInputStatus(det.status) ? ' has-needs-input' : ''}">
      <div class="run-header-identity">
        ${originPillHtml}
        ${projLabel ? `<span class="project-pill">${esc(projLabel)}</span>` : ''}
        <span class="run-name">${esc(det.run_name)}</span>
        ${statusMark(det.status)}
        ${headerNeedsBadge}
      </div>
      <div class="run-header-meta-group">
        ${roleBadgeHtml}
        ${runUsageBadgeHtml}
        <div class="run-header-meta">${esc(det.run_id)}${esc(acceptanceMeta(det))}</div>
      </div>
      <div class="run-header-actions">
        ${pinBtn}
        ${archiveBtn}
        ${rollbackBtn}
        ${killBtn}
        ${forceCurrentBtn}
        ${acceptBtn}
      </div>
    </div>`;
}

function buildNeedsInputBannerHtml(det: RunDetail, selectedTask: TaskDetail | null): string {
  const waitingTasks = det.tasks.filter((task) => isNeedsInputStatus(task.status));
  if (waitingTasks.length === 0) return '';
  const buttonsHtml = waitingTasks
    .map((task) => {
      const pq = parseTaskQuestion(task.pending_question);
      const isCurrent = task.task_id === selectedTask?.task_id;
      const roundTag = pq ? `<span class="needs-input-banner-round">${esc(t('needs_input.round', {round: pq.round}))}</span>` : '';
      const tip = pq ? `${task.task_id}: ${pq.question}` : task.task_id;
      return `
        <button
          class="needs-input-banner-task-btn${isCurrent ? ' is-current' : ''}"
          type="button"
          data-focus-needs-input-task="${esc(task.task_id)}"
          aria-pressed="${isCurrent ? 'true' : 'false'}"
          title="${esc(tip)}"
        >
          <span class="status-dot is-needs-input live"></span>
          <span class="needs-input-banner-task-id">${esc(task.task_id)}</span>
          ${roundTag}
        </button>`;
    })
    .join('');

  return `
    <div class="needs-input-banner" role="region" aria-label="${esc(t('needs_input.banner_title'))}">
      <div class="needs-input-banner-main">
        <span class="needs-input-banner-icon">${svgIcon('alert')}</span>
        <span class="needs-input-banner-badge">${esc(t('needs_input.badge'))}</span>
        <span class="needs-input-banner-title">${esc(t('needs_input.banner_title'))}</span>
        <span class="needs-input-banner-summary">${esc(t('needs_input.banner_summary', {count: waitingTasks.length}))}</span>
      </div>
      <div class="needs-input-banner-tasks">${buttonsHtml}</div>
    </div>`;
}

function renderAskHistoryHtml(runId: string, taskId: string, history: readonly TaskQuestion[]): string {
  if (history.length === 0) return '';
  const historyKey = `${runId}:${taskId}`;
  const isOpen = state.needsInputHistoryOpen.has(historyKey);
  const itemsHtml = isOpen
    ? `<div class="needs-input-history-list">${history
        .map((item) => {
          const optLabel =
            item.selected_option
              ? item.options.find((o) => o.id === item.selected_option)?.label || item.selected_option
              : '';
          const replyParts: string[] = [];
          if (optLabel) replyParts.push(optLabel);
          if (item.answer && item.answer.trim()) replyParts.push(item.answer.trim());
          const replyText = replyParts.join(' · ');
          return `
            <div class="needs-input-history-item" data-ask-id="${esc(item.ask_id)}">
              <div class="needs-input-history-item-head">
                <span class="needs-input-round-badge">${esc(t('needs_input.round', {round: item.round}))}</span>
                <span class="needs-input-history-q">${esc(item.question)}</span>
              </div>
              ${replyText ? `<div class="needs-input-history-a">${esc(replyText)}</div>` : ''}
            </div>`;
        })
        .join('')}</div>`
    : '';
  return `
    <div class="needs-input-history${isOpen ? ' is-open' : ''}">
      <button
        class="needs-input-history-toggle"
        type="button"
        data-toggle-needs-input-history="${esc(historyKey)}"
        aria-expanded="${isOpen ? 'true' : 'false'}"
      >
        ${svgIcon(isOpen ? 'chevron-down' : 'chevron-right')}
        <span>${esc(t('needs_input.history_title'))} (${history.length})</span>
      </button>
      ${itemsHtml}
    </div>`;
}

function renderNeedsInputCard(det: RunDetail, task: TaskDetail | null): void {
  if (!dom.needsInputCardSlot) return;
  if (!task) {
    if (!dom.needsInputCardSlot.hidden || dom.lastNeedsInputCardSig !== '') {
      dom.needsInputCardSlot.hidden = true;
      dom.needsInputCardSlot.innerHTML = '';
      dom.lastNeedsInputCardSig = '';
    }
    return;
  }

  const pendingQuestion = isNeedsInputStatus(task.status) ? parseTaskQuestion(task.pending_question) : null;
  const askHistory = parseTaskAskHistory(task.ask_history);
  if (!pendingQuestion && askHistory.length === 0) {
    if (!dom.needsInputCardSlot.hidden || dom.lastNeedsInputCardSig !== '') {
      dom.needsInputCardSlot.hidden = true;
      dom.needsInputCardSlot.innerHTML = '';
      dom.lastNeedsInputCardSig = '';
    }
    return;
  }

  const historyKey = `${det.run_id}:${task.task_id}`;
  const historyOpen = state.needsInputHistoryOpen.has(historyKey);

  if (!pendingQuestion) {
    const historyOnlySig = hashString(
      JSON.stringify({
        l: getUiLocale(),
        mode: 'history-only',
        r: det.run_id,
        t: task.task_id,
        ho: historyOpen,
        h: askHistory,
      }),
    );
    if (historyOnlySig !== dom.lastNeedsInputCardSig || dom.needsInputCardSlot.hidden) {
      dom.needsInputCardSlot.innerHTML = `<div class="needs-input-history-card">${renderAskHistoryHtml(det.run_id, task.task_id, askHistory)}</div>`;
      dom.needsInputCardSlot.hidden = false;
      dom.lastNeedsInputCardSig = historyOnlySig;
    }
    return;
  }

  const draftKey = needsInputDraftKey(det.run_id, task.task_id, pendingQuestion.ask_id);
  const draft = getNeedsInputDraft(draftKey);
  const isSubmitting = state.needsInputSubmitting.has(draftKey);
  const abortArmed = state.needsInputAbortConfirmKey === draftKey;
  const errorMsg = state.needsInputErrors.get(draftKey) || '';

  const sig = hashString(
    JSON.stringify({
      l: getUiLocale(),
      mode: 'pending',
      r: det.run_id,
      t: task.task_id,
      q: pendingQuestion,
      opt: draft.optionId,
      sub: isSubmitting,
      arm: abortArmed,
      err: errorMsg,
      ho: historyOpen,
      h: askHistory,
    }),
  );

  if (sig !== dom.lastNeedsInputCardSig || dom.needsInputCardSlot.hidden) {
    const activeEl = typeof document !== 'undefined' ? (document.activeElement as HTMLElement | null) : null;
    const prevTextarea =
      activeEl &&
      activeEl.tagName === 'TEXTAREA' &&
      activeEl.dataset.needsInputAnswer === draftKey
        ? (activeEl as HTMLTextAreaElement)
        : null;
    const prevSelStart = prevTextarea?.selectionStart ?? null;
    const prevSelEnd = prevTextarea?.selectionEnd ?? null;

    const optionsHtml =
      pendingQuestion.options.length > 0
        ? `<div class="needs-input-options" role="group" aria-label="${esc(t('needs_input.card_title'))}">${pendingQuestion.options
            .map((opt) => {
              const selected = draft.optionId === opt.id;
              const recBadge = opt.recommended
                ? `<span class="needs-input-rec-badge">${esc(t('needs_input.recommended'))}</span>`
                : '';
              return `
                <button
                  class="needs-input-option${selected ? ' is-selected' : ''}${opt.recommended ? ' is-recommended' : ''}"
                  type="button"
                  data-needs-input-option="${esc(opt.id)}"
                  data-draft-key="${esc(draftKey)}"
                  aria-pressed="${selected ? 'true' : 'false'}"
                  ${isSubmitting ? 'disabled' : ''}
                >
                  <span class="needs-input-option-main">
                    <span class="needs-input-option-id">${esc(opt.id)}</span>
                    <span class="needs-input-option-label">${esc(opt.label)}</span>
                  </span>
                  ${recBadge}
                </button>`;
            })
            .join('')}</div>`
        : '';

    const freeTextDisabled = pendingQuestion.allow_free_text === false && pendingQuestion.options.length > 0;
    const inputAreaHtml = freeTextDisabled
      ? `
        <div class="needs-input-input-wrap is-disabled">
          <textarea
            class="needs-input-textarea"
            data-needs-input-answer="${esc(draftKey)}"
            rows="2"
            placeholder="${esc(t('needs_input.free_text_disabled'))}"
            disabled
          ></textarea>
          <div class="needs-input-free-disabled">${esc(t('needs_input.free_text_disabled'))}</div>
        </div>`
      : `
        <div class="needs-input-input-wrap">
          <textarea
            class="needs-input-textarea"
            data-needs-input-answer="${esc(draftKey)}"
            rows="2"
            placeholder="${esc(t('needs_input.placeholder'))}"
            ${isSubmitting ? 'disabled' : ''}
          >${esc(draft.answer)}</textarea>
        </div>`;

    const errorHtml = errorMsg
      ? `<div class="needs-input-error" role="alert">${svgIcon('alert')}<span>${esc(errorMsg)}</span></div>`
      : '';

    const abortHtml = abortArmed
      ? `
        <span class="needs-input-abort-confirm-group">
          <button
            class="btn btn-danger needs-input-abort-confirm-btn"
            type="button"
            data-needs-input-abort-confirm="${esc(draftKey)}"
            ${isSubmitting ? 'disabled' : ''}
          >${svgIcon('stop')}<span>${esc(isSubmitting ? t('needs_input.sending') : t('needs_input.abort_confirm'))}</span></button>
          <button
            class="btn needs-input-abort-cancel-btn"
            type="button"
            data-needs-input-abort-cancel
            ${isSubmitting ? 'disabled' : ''}
          >${esc(t('common.cancel'))}</button>
        </span>`
      : `
        <button
          class="btn btn-danger needs-input-abort-btn"
          type="button"
          data-needs-input-abort-arm="${esc(draftKey)}"
          ${isSubmitting ? 'disabled' : ''}
        >${svgIcon('stop')}<span>${esc(t('needs_input.abort'))}</span></button>`;

    const historyHtml = renderAskHistoryHtml(det.run_id, task.task_id, askHistory);

    dom.needsInputCardSlot.innerHTML = `
      <section
        class="needs-input-card"
        data-needs-input-card="${esc(draftKey)}"
        data-run-id="${esc(det.run_id)}"
        data-task-id="${esc(task.task_id)}"
        data-ask-id="${esc(pendingQuestion.ask_id)}"
        aria-label="${esc(t('needs_input.card_title'))}"
      >
        <div class="needs-input-card-head">
          <span class="needs-input-card-title-group">
            <span class="status-dot is-needs-input live"></span>
            <span class="needs-input-card-badge">${esc(t('needs_input.badge'))}</span>
            <span class="needs-input-card-title">${esc(t('needs_input.card_title'))}</span>
          </span>
          <span class="needs-input-round-badge">${esc(t('needs_input.round', {round: pendingQuestion.round}))}</span>
        </div>
        <div class="needs-input-question">${esc(pendingQuestion.question)}</div>
        ${pendingQuestion.context ? `<div class="needs-input-context">${esc(pendingQuestion.context)}</div>` : ''}
        ${optionsHtml}
        ${inputAreaHtml}
        ${errorHtml}
        <div class="needs-input-actions">
          <button
            class="btn needs-input-send-btn"
            type="button"
            data-needs-input-send="${esc(draftKey)}"
            ${isSubmitting ? 'disabled' : ''}
          >${svgIcon('check')}<span>${esc(isSubmitting ? t('needs_input.sending') : t('needs_input.send_continue'))}</span></button>
          <div class="needs-input-actions-secondary">${abortHtml}</div>
        </div>
        ${historyHtml}
      </section>`;
    dom.needsInputCardSlot.hidden = false;
    dom.lastNeedsInputCardSig = sig;

    const nextTextarea = dom.needsInputCardSlot.querySelector<HTMLTextAreaElement>(
      `textarea[data-needs-input-answer="${draftKey}"]`,
    );
    if (nextTextarea && !freeTextDisabled) {
      nextTextarea.value = draft.answer;
      if (prevTextarea) {
        nextTextarea.focus?.();
        if (prevSelStart !== null && prevSelEnd !== null && typeof nextTextarea.setSelectionRange === 'function') {
          try {
            nextTextarea.setSelectionRange(prevSelStart, prevSelEnd);
          } catch {
            // Ignore selection errors in non-browser DOMs
          }
        }
      }
    }
  } else {
    // Keep textarea value synced with draft when returning from external changes without rebuilding DOM
    const textarea = dom.needsInputCardSlot.querySelector<HTMLTextAreaElement>(
      `textarea[data-needs-input-answer="${draftKey}"]`,
    );
    if (textarea && !textarea.disabled && document.activeElement !== textarea && textarea.value !== draft.answer) {
      textarea.value = draft.answer;
    }
  }

  if (state.pendingFocusQuestionCard) {
    state.pendingFocusQuestionCard = false;
    const cardEl = dom.needsInputCardSlot.querySelector<HTMLElement>('.needs-input-card');
    if (cardEl && typeof cardEl.scrollIntoView === 'function') {
      try {
        cardEl.scrollIntoView({behavior: 'smooth', block: 'nearest'});
      } catch {
        // Ignore scrollIntoView errors in lightweight DOMs
      }
    }
    const focusTarget =
      dom.needsInputCardSlot.querySelector<HTMLElement>('textarea[data-needs-input-answer]:not([disabled])') ||
      dom.needsInputCardSlot.querySelector<HTMLElement>('.needs-input-option:not([disabled])');
    focusTarget?.focus?.();
  }
}

async function submitTaskReply(
  runId: string,
  taskId: string,
  draftKey: string,
  payload: ReplyTaskPayload,
): Promise<void> {
  if (state.needsInputSubmitting.has(draftKey)) return;
  state.needsInputSubmitting.add(draftKey);
  state.needsInputErrors.delete(draftKey);
  render();

  try {
    let result;
    if (typeof bridge.replyTask === 'function') {
      result = await bridge.replyTask(runId, taskId, payload);
    } else {
      const raw = await bridge.callTool<unknown>('app_reply_task', {
        run_id: runId,
        task_id: taskId,
        ...(payload.option_id !== undefined ? {option_id: payload.option_id} : {}),
        ...(payload.answer !== undefined ? {answer: payload.answer} : {}),
        ...(payload.abort !== undefined ? {abort: payload.abort} : {}),
        ...(payload.escalate !== undefined ? {escalate: payload.escalate} : {}),
      });
      result = parseReplyTaskResult(raw);
    }

    if (!result || result.ok === false) {
      const errText = result?.error || 'unknown error';
      state.needsInputErrors.set(draftKey, t('needs_input.reply_failed', {error: errText}));
      return;
    }

    state.needsInputDrafts.delete(draftKey);
    state.needsInputErrors.delete(draftKey);
    if (state.needsInputAbortConfirmKey === draftKey) {
      state.needsInputAbortConfirmKey = '';
    }
    state.statusBannerTone = 'ok';
    state.statusBanner = t('needs_input.replied_ok');
    await refreshAll(true, true);
  } catch (err) {
    const errText = err instanceof Error ? err.message : String(err);
    state.needsInputErrors.set(draftKey, t('needs_input.reply_failed', {error: errText}));
  } finally {
    state.needsInputSubmitting.delete(draftKey);
    render();
  }
}

async function handleSendNeedsInputReply(draftKey: string): Promise<void> {
  const det = state.detail;
  if (!det) return;
  const selectedTask = det.tasks.find((task) => task.task_id === state.selectedTaskId) ?? det.tasks[0] ?? null;
  if (!selectedTask || !isNeedsInputStatus(selectedTask.status)) return;
  const pendingQuestion = parseTaskQuestion(selectedTask.pending_question);
  if (!pendingQuestion) return;
  const expectedKey = needsInputDraftKey(det.run_id, selectedTask.task_id, pendingQuestion.ask_id);
  if (expectedKey !== draftKey) return;

  const draft = getNeedsInputDraft(draftKey);
  const freeTextDisabled = pendingQuestion.allow_free_text === false && pendingQuestion.options.length > 0;
  const selectedOptionId = draft.optionId.trim();
  const trimmedAnswer = freeTextDisabled ? '' : draft.answer.trim();

  if (!selectedOptionId && !trimmedAnswer) {
    state.needsInputErrors.set(draftKey, t('needs_input.select_or_type'));
    render();
    return;
  }

  const payload: ReplyTaskPayload = {};
  if (selectedOptionId) payload.option_id = selectedOptionId;
  if (trimmedAnswer) payload.answer = trimmedAnswer;

  await submitTaskReply(det.run_id, selectedTask.task_id, draftKey, payload);
}

async function handleAbortNeedsInputTask(draftKey: string): Promise<void> {
  const det = state.detail;
  if (!det) return;
  const selectedTask = det.tasks.find((task) => task.task_id === state.selectedTaskId) ?? det.tasks[0] ?? null;
  if (!selectedTask || !isNeedsInputStatus(selectedTask.status)) return;
  const pendingQuestion = parseTaskQuestion(selectedTask.pending_question);
  if (!pendingQuestion) return;
  const expectedKey = needsInputDraftKey(det.run_id, selectedTask.task_id, pendingQuestion.ask_id);
  if (expectedKey !== draftKey) return;

  await submitTaskReply(det.run_id, selectedTask.task_id, draftKey, {abort: true});
}

function buildTaskStripHtml(det: RunDetail, selectedTask: TaskDetail | null): string {
  const taskChips = det.tasks
    .map((t) =>
      renderTaskChipHtml(t, {
        active: t.task_id === selectedTask?.task_id,
        statusHtml: statusMark(t.status),
      }),
    )
    .join('');
  return `<div class="task-strip">${taskChips}</div>`;
}

function buildTabsHtml(det: RunDetail, selectedTask: TaskDetail | null, diffFiles: readonly DiffFile[]): string {
  const timelineCount = selectedTask?.timeline.length ?? 0;
  const changedCount = countChangedFiles(selectedTask?.changed_files);

  let rightControls = '';
  if (state.activeTab === 'timeline') {
    const hideThinkLabel = t('app.tabs.hide_thinking');
    rightControls = `
      <label class="switch-control" title="${esc(hideThinkLabel)}">
        <input type="checkbox" id="chk-hide-think" ${state.hideThinking ? 'checked' : ''}/>
        <span class="switch-ui" aria-hidden="true"></span>
        <span class="switch-label">${esc(hideThinkLabel)}</span>
      </label>`;
  } else if (state.activeTab === 'diff' && selectedTask) {
    const parts: string[] = [];
    if (diffFiles.length > 1) {
      const fileKeys = buildDiffFileKeys(det.run_id, selectedTask.task_id, diffFiles);
      const allCollapsed = fileKeys.every((k) => state.collapsedDiffFiles.has(k));
      parts.push(
        `<button class="card-act-btn" type="button" data-diff-collapse-all="${allCollapsed ? 'expand' : 'collapse'}">${esc(allCollapsed ? t('app.tabs.diff_expand_all') : t('app.tabs.diff_collapse_all'))}</button>`,
      );
    }
    if (state.isWideViewport) {
      parts.push(`
        <div class="seg-control diff-mode-seg" role="group" aria-label="${esc(t('app.tabs.diff_mode_aria'))}">
          <button class="seg-btn${state.diffViewMode === 'unified' ? ' active' : ''}" type="button" data-diff-mode="unified" aria-pressed="${state.diffViewMode === 'unified' ? 'true' : 'false'}">${svgIcon('rows')}<span>Unified</span></button>
          <button class="seg-btn${state.diffViewMode === 'split' ? ' active' : ''}" type="button" data-diff-mode="split" aria-pressed="${state.diffViewMode === 'split' ? 'true' : 'false'}">${svgIcon('columns')}<span>Split</span></button>
        </div>`);
    }
    if (parts.length > 0) {
      rightControls = `<div class="tab-toolbar">${parts.join('')}</div>`;
    }
  }

  return `
    <div class="tabs">
      <div class="tab-buttons">
        <button class="tab-btn ${state.activeTab === 'timeline' ? 'active' : ''}" type="button" data-tab="timeline">${esc(t('app.tabs.timeline', {count: timelineCount}))}</button>
        <button class="tab-btn ${state.activeTab === 'diff' ? 'active' : ''}" type="button" data-tab="diff">${esc(t('app.tabs.diff', {count: changedCount}))}</button>
        <button class="tab-btn ${state.activeTab === 'logs' ? 'active' : ''}" type="button" data-tab="logs">${esc(t('app.tabs.logs'))}</button>
      </div>
      ${rightControls}
    </div>`;
}

function resetTabContentDom(): void {
  if (dom.tabContentEl) {
    dom.tabContentEl.innerHTML = '';
    dom.tabContentEl.scrollTop = 0;
  }
  dom.lastTabKind = '';
  dom.lastEmptyHtml = '';
  dom.lastDiffPillsHtml = '';
  dom.lastDiffFooterHtml = '';
  dom.tabEmptySlot = null;
  dom.tabListEl = null;
  dom.diffPillsSlot = null;
  dom.diffFooterSlot = null;
}

function ensureTabSkeleton(kind: 'timeline' | 'diff' | 'logs'): void {
  if (!dom.tabContentEl || dom.lastTabKind === kind) return;
  dom.tabContentEl.scrollTop = 0;
  if (kind === 'timeline') {
    dom.tabContentEl.innerHTML = '<div class="tab-empty-slot"></div><div class="timeline-list"></div>';
    dom.tabListEl = dom.tabContentEl.querySelector('.timeline-list');
    dom.diffPillsSlot = null;
    dom.diffFooterSlot = null;
  } else if (kind === 'diff') {
    dom.tabContentEl.innerHTML =
      '<div class="diff-pills-slot"></div><div class="tab-empty-slot"></div><div class="diff-file-list"></div><div class="diff-footer-slot"></div>';
    dom.diffPillsSlot = dom.tabContentEl.querySelector('.diff-pills-slot');
    dom.tabListEl = dom.tabContentEl.querySelector('.diff-file-list');
    dom.diffFooterSlot = dom.tabContentEl.querySelector('.diff-footer-slot');
  } else {
    dom.tabContentEl.innerHTML = '<div class="tab-empty-slot"></div><div class="log-list"></div>';
    dom.tabListEl = dom.tabContentEl.querySelector('.log-list');
    dom.diffPillsSlot = null;
    dom.diffFooterSlot = null;
  }
  dom.tabEmptySlot = dom.tabContentEl.querySelector('.tab-empty-slot');
  dom.lastEmptyHtml = '';
  dom.lastDiffPillsHtml = '';
  dom.lastDiffFooterHtml = '';
  dom.lastTabKind = kind;
}

function renderTabContent(det: RunDetail, selectedTask: TaskDetail | null, diffFiles: readonly DiffFile[]): void {
  if (!dom.tabContentEl) return;

  if (!selectedTask) {
    if (dom.lastTabKind !== 'no-task') {
      dom.tabContentEl.innerHTML = `<div class="empty-state">${esc(t('app.tab_content.no_tasks'))}</div>`;
      dom.lastTabKind = 'no-task';
    }
    return;
  }

  ensureTabSkeleton(state.activeTab);

  const locale = getUiLocale();
  const repoSig = hashString(
    JSON.stringify({
      r: selectedTask.repo_roots ?? {},
      c: selectedTask.changed_files ?? {},
    }),
  );

  if (state.activeTab === 'timeline') {
    const filtered = state.hideThinking
      ? selectedTask.timeline.filter((item) => item.kind !== 'thinking')
      : selectedTask.timeline;
    const taskActive = isActiveStatus(selectedTask.status);
    const lastSeq = selectedTask.timeline.length > 0 ? selectedTask.timeline[selectedTask.timeline.length - 1].seq : null;

    if (filtered.length === 0) {
      const emptyHtml = `<div class="empty-state">${esc(taskActive ? t('app.tab_content.timeline_waiting') : t('app.tab_content.timeline_empty'))}</div>`;
      if (dom.tabEmptySlot && emptyHtml !== dom.lastEmptyHtml) {
        dom.tabEmptySlot.innerHTML = emptyHtml;
        dom.lastEmptyHtml = emptyHtml;
      }
      if (dom.tabListEl) {
        dom.tabListEl.hidden = true;
        reconcileKeyedList(dom.tabListEl, []);
      }
      return;
    }

    if (dom.tabEmptySlot && dom.lastEmptyHtml !== '') {
      dom.tabEmptySlot.innerHTML = '';
      dom.lastEmptyHtml = '';
    }
    if (dom.tabListEl) {
      dom.tabListEl.hidden = false;
      const items: KeyedItem[] = filtered.map((item) => {
        const key = `tl:${det.run_id}:${selectedTask.task_id}:${item.seq}`;
        const stepKey = `${det.run_id}:${selectedTask.task_id}:${item.seq}`;
        const rawKey = `${det.run_id}:${selectedTask.task_id}:tl:${item.seq}`;
        const open = item.kind === 'thinking' || item.kind === 'tool' ? state.expandedSteps.has(stepKey) : false;
        const isRaw = state.rawModeKeys.has(rawKey);
        const streaming =
          taskActive && item.seq === lastSeq && (item.kind === 'reply' || item.kind === 'thinking');
        const resolvedTitle = resolveTimelineTitle(item);
        const hash = hashString(
          JSON.stringify([locale, item.kind, resolvedTitle, item.detail, item.timestamp ?? '', item.source, open, isRaw, streaming, repoSig]),
        );
        return {
          key,
          hash,
          renderHtml: () => renderTimelineItem(item, selectedTask, {open, isRaw, streaming, stepKey, rawKey}),
        };
      });
      const changed = reconcileKeyedList(dom.tabListEl, items);
      for (const node of changed) {
        syncAndHydrateNode(node);
      }
    }
    return;
  }

  if (state.activeTab === 'diff') {
    const filePills: string[] = [];
    for (const [repoName, files] of Object.entries(selectedTask.changed_files || {})) {
      const root = selectedTask.repo_roots?.[repoName];
      for (const rel of files) {
        const abs = root ? `${root.replace(/\/$/, '')}/${rel}` : '';
        filePills.push(
          `<button class="file-pill" type="button" data-open-file="${esc(abs)}">${svgIcon('file')}<span class="file-pill-path">${esc(repoName)}/${esc(rel)}</span></button>`,
        );
      }
    }
    const pillsHtml = filePills.length ? `<div class="file-list">${filePills.join('')}</div>` : '';
    if (dom.diffPillsSlot && pillsHtml !== dom.lastDiffPillsHtml) {
      dom.diffPillsSlot.innerHTML = pillsHtml;
      dom.lastDiffPillsHtml = pillsHtml;
    }

    const effectiveMode: DiffViewMode = state.isWideViewport ? state.diffViewMode : 'unified';
    if (diffFiles.length === 0) {
      const emptyHtml = `<div class="empty-state">${esc(t('app.tab_content.diff_empty'))}</div>`;
      if (dom.tabEmptySlot && emptyHtml !== dom.lastEmptyHtml) {
        dom.tabEmptySlot.innerHTML = emptyHtml;
        dom.lastEmptyHtml = emptyHtml;
      }
      if (dom.tabListEl) {
        dom.tabListEl.hidden = true;
        reconcileKeyedList(dom.tabListEl, []);
      }
    } else {
      if (dom.tabEmptySlot && dom.lastEmptyHtml !== '') {
        dom.tabEmptySlot.innerHTML = '';
        dom.lastEmptyHtml = '';
      }
      if (dom.tabListEl) {
        dom.tabListEl.hidden = false;
        const fileKeys = buildDiffFileKeys(det.run_id, selectedTask.task_id, diffFiles);
        const items: KeyedItem[] = diffFiles.map((file, idx) => {
          const fileKey = fileKeys[idx];
          const collapsed = state.collapsedDiffFiles.has(fileKey);
          const absPath = resolveTaskDiffAbsPath(file, selectedTask);
          const hash = hashString(
            JSON.stringify([locale, file.rawPatch, file.status, file.oldPath, file.newPath, effectiveMode, collapsed, absPath ?? '']),
          );
          return {
            key: fileKey,
            hash,
            renderHtml: () =>
              renderDiffFileCard(file, {
                mode: effectiveMode,
                collapsed,
                absPath,
                fileKey,
              }),
          };
        });
        reconcileKeyedList(dom.tabListEl, items);
      }
    }

    const truncatedHtml = state.artifacts?.diff_truncated
      ? `<div class="diff-truncated">${svgIcon('alert')}<span>${esc(t('app.tab_content.diff_truncated'))}</span></div>`
      : '';
    if (dom.diffFooterSlot && truncatedHtml !== dom.lastDiffFooterHtml) {
      dom.diffFooterSlot.innerHTML = truncatedHtml;
      dom.lastDiffFooterHtml = truncatedHtml;
    }
    return;
  }

  // Tab 3: logs & prompt
  const sections: LogSectionItem[] = [];
  for (const [name, body] of Object.entries(state.artifacts?.stderr_logs || {})) {
    sections.push({
      sectionKey: `stderr:${name}`,
      title: name,
      body,
      stat: t('app.tab_content.logs_lines', {count: countLines(body)}),
    });
  }
  if (state.artifacts?.runner_log_tail) {
    const body = state.artifacts.runner_log_tail;
    sections.push({
      sectionKey: 'runner',
      title: 'runner.log',
      body,
      stat: t('app.tab_content.logs_lines', {count: countLines(body)}),
    });
  }
  if (state.artifacts?.prompt) {
    const body = state.artifacts.prompt;
    sections.push({
      sectionKey: 'prompt',
      title: t('app.tab_content.logs_prompt_title'),
      body,
      stat: t('app.tab_content.logs_chars', {count: body.length}),
    });
  }

  if (sections.length === 0) {
    const emptyHtml = `<div class="empty-state">${esc(t('app.tab_content.logs_empty'))}</div>`;
    if (dom.tabEmptySlot && emptyHtml !== dom.lastEmptyHtml) {
      dom.tabEmptySlot.innerHTML = emptyHtml;
      dom.lastEmptyHtml = emptyHtml;
    }
    if (dom.tabListEl) {
      dom.tabListEl.hidden = true;
      reconcileKeyedList(dom.tabListEl, []);
    }
    return;
  }

  if (dom.tabEmptySlot && dom.lastEmptyHtml !== '') {
    dom.tabEmptySlot.innerHTML = '';
    dom.lastEmptyHtml = '';
  }
  if (dom.tabListEl) {
    dom.tabListEl.hidden = false;
    const items: KeyedItem[] = sections.map((sec) => {
      const key = `log:${det.run_id}:${selectedTask.task_id}:${sec.sectionKey}`;
      const fullKey = `${det.run_id}:${selectedTask.task_id}:${sec.sectionKey}`;
      const open = isLogSectionExpanded(sec.sectionKey, state.logSections, fullKey);
      const rawKey = `${det.run_id}:${selectedTask.task_id}:prompt`;
      const isRaw = sec.sectionKey === 'prompt' ? state.rawModeKeys.has(rawKey) : false;
      const hash = hashString(
        JSON.stringify([locale, sec.sectionKey, sec.title, sec.stat, sec.body, open, isRaw, repoSig]),
      );
      return {
        key,
        hash,
        renderHtml: () => renderLogSection(selectedTask, sec, {fullKey, open, rawKey, isRaw}),
      };
    });
    const changed = reconcileKeyedList(dom.tabListEl, items);
    for (const node of changed) {
      syncAndHydrateNode(node);
    }
  }
}

function asStringList(raw: unknown): string[] {
  if (!Array.isArray(raw)) return [];
  return raw.filter((item): item is string => typeof item === 'string');
}

function detailTaskToOffice(run: RunDetail, task: TaskDetail): OfficeTaskInput {
  const latest = task.timeline.length > 0 ? task.timeline[task.timeline.length - 1] : null;
  const projectLabel =
    run.project_label_key === 'unclassified_project'
      ? t('timeline.unclassified_project')
      : run.project_label || run.run_name;
  return {
    key: `${run.run_id}:${task.task_id}`,
    runId: run.run_id,
    runName: run.run_name,
    projectLabel,
    taskId: task.task_id,
    status: task.status,
    worker: task.worker || null,
    model: task.model || null,
    role: task.role ?? null,
    roleLabel: task.role_label ?? null,
    readOnly: Boolean(task.read_only),
    dependsOn: asStringList(task.depends_on),
    resourceLocks: asStringList(task.resource_locks),
    fallbackFrom: task.fallback_from ?? null,
    elapsedSeconds: task.elapsed_seconds,
    latestKind: latest?.kind ?? null,
    latestTitle: latest ? resolveTimelineTitle(latest) : null,
    isSelected: task.task_id === state.selectedTaskId,
    isCurrentRun: true,
  };
}

function activeTaskToOffice(run: RunSummary, task: ActiveTaskSummary, isCurrent: boolean): OfficeTaskInput {
  const projectLabel =
    run.project_label_key === 'unclassified_project'
      ? t('timeline.unclassified_project')
      : run.project_label || run.run_name;
  const latestTitle =
    task.latest_title_key || task.latest_title
      ? resolveTimelineTitle({
          title: task.latest_title,
          title_key: task.latest_title_key,
          title_params: task.latest_title_params,
        })
      : null;
  return {
    key: `${run.run_id}:${task.task_id}`,
    runId: run.run_id,
    runName: run.run_name,
    projectLabel,
    taskId: task.task_id,
    status: task.status,
    worker: task.worker ?? null,
    model: task.model ?? null,
    role: task.role ?? null,
    roleLabel: task.role_label ?? null,
    readOnly: Boolean(task.read_only),
    dependsOn: asStringList(task.depends_on),
    resourceLocks: asStringList(task.resource_locks),
    fallbackFrom: task.fallback_from ?? null,
    elapsedSeconds: task.elapsed_seconds ?? null,
    latestKind: task.latest_kind ?? null,
    latestTitle,
    isSelected: isCurrent && task.task_id === state.selectedTaskId,
    isCurrentRun: isCurrent,
  };
}

function collectOfficeTasks(det: RunDetail | null): OfficeTaskInput[] {
  const currentId = state.selectedRunId;
  const tasks: OfficeTaskInput[] = [];
  if (det) {
    for (const task of det.tasks) tasks.push(detailTaskToOffice(det, task));
  } else if (currentId) {
    const run = state.runs.find((item) => item.run_id === currentId);
    if (run) {
      for (const task of run.active_tasks ?? []) tasks.push(activeTaskToOffice(run, task, true));
    }
  }
  if (state.officeScope === 'global') {
    for (const run of state.runs) {
      if (run.run_id === currentId) continue;
      for (const task of run.active_tasks ?? []) {
        if (!isGlobalOtherRunTaskVisible(task.status)) continue;
        tasks.push(activeTaskToOffice(run, task, false));
      }
    }
  }
  return tasks;
}

function currentOfficeProjectPaths(det: RunDetail | null): string[] {
  return resolveOfficeProjectPaths({
    detailProjectPath: det?.project_path,
    selectedRunId: state.selectedRunId,
    runs: state.runs,
    workspaceContext: state.workspaceContext,
  });
}

function syncOfficeFromState(): void {
  if (!officeDrawer) return;
  const runId = state.selectedRunId;
  const det = state.detail && state.detail.run_id === runId ? state.detail : null;
  const tasks = collectOfficeTasks(det);
  const externalSessions = state.officeShowExternal ? state.externalSessions : [];
  const origin = state.origin;
  const currentProjectPaths = currentOfficeProjectPaths(det);
  const reset = officeAppliedRunId !== runId;
  if (reset) officeAppliedRunId = runId;
  officeDrawer.update(tasks, {resetAnimations: reset, externalSessions, origin, currentProjectPaths});
}

function applyOfficePrefs(prefs: OfficeDrawerPrefs): void {
  const openChanged = prefs.open !== state.officeOpen;
  const scopeChanged = prefs.scope !== state.officeScope;
  const showExternalChanged = prefs.showExternal !== state.officeShowExternal;
  state.officeOpen = prefs.open;
  state.officeDock = prefs.dock;
  state.officeHeight = prefs.height;
  state.officeHeightAuto = prefs.heightAuto;
  state.officeScope = prefs.scope;
  state.officeShowExternal = prefs.showExternal;
  persistViewState();
  scheduleConfigPatch({
    office: {
      open: prefs.open,
      dock: prefs.dock,
      height_mode: officeHeightModeFromPrefs(prefs),
      height: prefs.height,
      scope: prefs.scope,
      show_external: prefs.showExternal,
    },
  });
  if (!state.officeShowExternal) {
    clearExternalSessionsTimer();
    if (showExternalChanged) {
      state.externalSessions = [];
      state.externalSessionsFetchedAt = 0;
      syncOfficeFromState();
    } else if (scopeChanged) {
      syncOfficeFromState();
    }
    return;
  }
  if (!state.officeOpen) {
    clearExternalSessionsTimer();
    if (scopeChanged) syncOfficeFromState();
    return;
  }
  if (scopeChanged) syncOfficeFromState();
  const expandedWithExternal = openChanged && state.officeOpen && state.officeShowExternal;
  const enabledExternal = showExternalChanged && state.officeShowExternal;
  if (expandedWithExternal || enabledExternal) {
    clearExternalSessionsTimer();
    void refreshExternalSessionsOnly(true);
  } else {
    scheduleExternalSessionsPoll();
  }
}

function selectTaskInCurrentRun(taskId: string): void {
  state.selectedTaskId = taskId;
  state.confirmRollbackTarget = '';
  state.artifacts = null;
  state.artifactsKey = '';
  if (state.sidebarMode === 'archived' && state.archivedPreviewDetail) {
    render();
    if (state.activeTab !== 'timeline') void refreshTaskArtifactsIfNeeded(true);
    return;
  }
  persistViewState();
  if (state.activeTab !== 'timeline') void refreshAll(true, true);
  else render();
}

function focusOfficeTask(runId: string, taskId: string): void {
  if (!runId || runId === state.selectedRunId) {
    if (taskId) {
      selectTaskInCurrentRun(taskId);
    } else {
      persistViewState();
      render();
    }
    return;
  }
  const target = state.runs.find((r) => r.run_id === runId);
  if (state.projectFilter && (!target || target.project_key !== state.projectFilter)) {
    state.projectFilter = '';
  }
  state.pendingOfficeTaskId = taskId;
  selectRun(runId, {fromFocus: true});
}

function ensureOfficeDrawerMounted(): void {
  if (officeDrawer || !dom.mounted || !rootEl) return;
  const shell = rootEl.querySelector('.app-shell');
  if (!shell) return;
  const reduced = resolveReducedMotion(
    state.monitorConfig.appearance.reduced_motion,
    typeof window !== 'undefined' ? window : null,
  );
  officeDrawer = createOfficeDrawer({
    open: state.officeOpen,
    dock: state.officeDock,
    height: state.officeHeight,
    heightAuto: state.officeHeightAuto,
    scope: state.officeScope,
    showExternal: state.officeShowExternal,
    theme: readOfficeTheme(),
    fpsMode: state.officeFpsMode,
    reducedMotion: reduced,
    onPrefsChange: (prefs) => applyOfficePrefs(prefs),
    onSelectTask: (runId, taskId) => focusOfficeTask(runId, taskId),
    onCopyText: (text) => void copyTextToClipboard(text, bridge),
    onOpenFile: (absPath) => void openFileInPane(absPath),
  });
  shell.appendChild(officeDrawer.element);
  syncOfficeFromState();
}

function scheduleOfficeMountAfterPaint(): void {
  if (officeDrawer) return;
  cancelScheduledOfficeMount();
  const mountNow = () => {
    officeMountRafId = 0;
    officeMountTimer = 0;
    if (typeof document === 'undefined' || !dom.mounted) return;
    ensureOfficeDrawerMounted();
    if (state.officeShowExternal && state.officeOpen) {
      void refreshExternalSessionsOnly(false);
    }
  };
  if (typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function') {
    const id = window.requestAnimationFrame(() => {
      if (officeMountTimer) {
        window.clearTimeout(officeMountTimer);
        officeMountTimer = 0;
      }
      mountNow();
    });
    if (id) {
      officeMountRafId = id;
      return;
    }
  }
  officeMountTimer = window.setTimeout(mountNow, 0);
}

function mountShell(): void {
  if (dom.mounted) return;
  rootEl = document.getElementById('root');
  if (!rootEl) return;
  const existingSplash = rootEl.querySelector<HTMLElement>('#castrun-boot-splash');
  const shellWrapper = document.createElement('div');
  shellWrapper.className = 'app-shell';
  shellWrapper.innerHTML = `
      <div class="global-control-bar" id="global-control-bar" hidden></div>
      <div class="mobile-toolbar">
        <div class="run-picker" id="run-picker">
          <button
            class="run-picker-trigger"
            type="button"
            id="run-picker-trigger"
            aria-haspopup="listbox"
            aria-expanded="false"
          ></button>
          <div class="run-picker-menu" id="run-picker-menu" role="listbox" hidden></div>
        </div>
        <div class="mobile-origin-slot" id="mobile-origin-slot" hidden></div>
        <label class="switch-control" title="${esc(t('app.toolbar.auto_refresh_title'))}">
          <input type="checkbox" id="chk-auto-mobile" ${state.autoRefresh ? 'checked' : ''} />
          <span class="switch-ui" aria-hidden="true"></span>
          <span class="switch-label">${esc(t('app.toolbar.auto_refresh_label'))}</span>
        </label>
        <button class="icon-btn" type="button" id="btn-refresh-mobile" aria-label="${esc(t('app.toolbar.refresh_aria'))}">${svgIcon('refresh')}</button>
        <button class="icon-btn lang-toggle-btn" type="button" id="lang-toggle-btn-mobile" data-action="toggle-lang"></button>
        <button class="icon-btn" type="button" id="btn-settings-mobile" aria-label="${esc(t('app.toolbar.settings_aria'))}" title="${esc(t('app.toolbar.settings_title'))}">${svgIcon('settings')}</button>
      </div>
      <div id="status-banner-slot"></div>
      <div class="layout-body">
        <aside class="run-sidebar" id="run-sidebar">
          <div class="sidebar-header">
            <div class="sidebar-brand">
              <span class="sidebar-title">CastRun</span>
              <span class="status-dot is-info live" id="sidebar-live" hidden></span>
            </div>
            <div class="sidebar-actions">
              <label class="switch-control" title="${esc(t('app.toolbar.auto_refresh_title'))}">
                <input type="checkbox" id="chk-auto-sidebar" ${state.autoRefresh ? 'checked' : ''} />
                <span class="switch-ui" aria-hidden="true"></span>
                <span class="switch-label">${esc(t('app.toolbar.auto_refresh_label'))}</span>
              </label>
              <button class="icon-btn" type="button" id="btn-refresh-sidebar" aria-label="${esc(t('app.toolbar.refresh_aria'))}">${svgIcon('refresh')}</button>
              <button class="icon-btn lang-toggle-btn" type="button" id="lang-toggle-btn" data-action="toggle-lang"></button>
              <button class="icon-btn" type="button" id="btn-settings-sidebar" aria-label="${esc(t('app.toolbar.settings_aria'))}" title="${esc(t('app.toolbar.settings_title'))}">${svgIcon('settings')}</button>
            </div>
          </div>
          <div class="sidebar-filter-slot" id="sidebar-filter-slot"></div>
          <div class="sidebar-list" id="run-sidebar-list"></div>
        </aside>
        <section class="main-pane" id="main-pane">
          <div class="archived-preview-banner-slot" id="archived-preview-banner-slot" hidden></div>
          <div class="run-header-slot" id="run-header-slot" hidden></div>
          <div class="needs-input-banner-slot" id="needs-input-banner-slot" hidden></div>
          <div class="task-strip-slot" id="task-strip-slot" hidden></div>
          <div class="needs-input-card-slot" id="needs-input-card-slot" hidden></div>
          <div class="task-meta-slot" id="task-meta-slot" hidden></div>
          <div class="tabs-slot" id="tabs-slot" hidden></div>
          <div class="tab-content" id="tab-content"></div>
        </section>
      </div>`;
  for (const child of Array.from(rootEl.children)) {
    if (child !== existingSplash) {
      child.remove();
    }
  }
  if (existingSplash) {
    rootEl.insertBefore(shellWrapper, existingSplash);
  } else {
    rootEl.appendChild(shellWrapper);
  }

  dom.pickerWrap = document.getElementById('run-picker');
  dom.pickerTrigger = document.getElementById('run-picker-trigger') as HTMLButtonElement | null;
  dom.pickerMenu = document.getElementById('run-picker-menu');
  dom.mobileOriginSlot = document.getElementById('mobile-origin-slot');
  dom.controlBarSlot = document.getElementById('global-control-bar');
  dom.bannerSlot = document.getElementById('status-banner-slot');
  dom.sidebarEl = document.getElementById('run-sidebar');
  dom.sidebarFilterSlot = document.getElementById('sidebar-filter-slot');
  dom.sidebarListEl = document.getElementById('run-sidebar-list');
  dom.mainPaneEl = document.getElementById('main-pane');
  dom.archivedPreviewBannerSlot = document.getElementById('archived-preview-banner-slot');
  dom.runHeaderSlot = document.getElementById('run-header-slot');
  dom.needsInputBannerSlot = document.getElementById('needs-input-banner-slot');
  dom.taskStripSlot = document.getElementById('task-strip-slot');
  dom.needsInputCardSlot = document.getElementById('needs-input-card-slot');
  dom.taskMetaSlot = document.getElementById('task-meta-slot');
  dom.tabsSlot = document.getElementById('tabs-slot');
  dom.tabContentEl = document.getElementById('tab-content');
  dom.chkAutoSidebar = document.getElementById('chk-auto-sidebar') as HTMLInputElement | null;
  dom.chkAutoMobile = document.getElementById('chk-auto-mobile') as HTMLInputElement | null;
  dom.langToggleBtn = document.getElementById('lang-toggle-btn') as HTMLButtonElement | null;
  dom.langToggleBtnMobile = document.getElementById('lang-toggle-btn-mobile') as HTMLButtonElement | null;

  if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    const mql = window.matchMedia(WIDE_VIEWPORT_QUERY);
    state.isWideViewport = mql.matches;
    const onViewportChange = (ev: MediaQueryListEvent | MediaQueryList) => {
      const nextWide = Boolean(ev.matches);
      if (state.isWideViewport !== nextWide) {
        state.isWideViewport = nextWide;
        render();
      }
    };
    if (typeof mql.addEventListener === 'function') {
      mql.addEventListener('change', onViewportChange);
    } else if (typeof mql.addListener === 'function') {
      mql.addListener(onViewportChange);
    }
  }

  const shell = rootEl.querySelector('.app-shell');
  if (shell) {
    settingsDrawer = createSettingsDrawer({
      initialConfig: state.monitorConfig,
      initialVersions: buildVersionSnapshot(),
      onCopyVersions: async (text) => {
        if (typeof bridge?.copyText === 'function') {
          return await bridge.copyText(text);
        }
        return await copyTextToClipboard(text);
      },
      onOptimisticChange: (next) => {
        applyMonitorConfig(next, {fromDrawer: true});
      },
      onPatch: async (patch, nextConfig) => {
        if (typeof bridge?.updateMonitorConfig === 'function') {
          const saved = await bridge.updateMonitorConfig(patch);
          applyMonitorConfig(saved, {fromDrawer: true});
          return saved;
        }
        applyMonitorConfig(nextConfig, {fromDrawer: true});
        return nextConfig;
      },
      onReset: async () => {
        if (typeof bridge?.resetMonitorConfig === 'function') {
          const resetCfg = await bridge.resetMonitorConfig();
          applyMonitorConfig(resetCfg, {fromDrawer: true});
          return resetCfg;
        }
        const def = normalizeMonitorConfig(DEFAULT_MONITOR_CONFIG);
        applyMonitorConfig(def, {fromDrawer: true});
        return def;
      },
      onAuthorizeHost: async (host) => {
        if (typeof bridge?.authorizeOverlayHost === 'function') {
          return await bridge.authorizeOverlayHost(host);
        }
        throw new Error(t('app.authorize.unsupported'));
      },
      onRefreshDiagnostics: async () => {
        return await refreshOverlayDiagnostics();
      },
    });
    shell.appendChild(settingsDrawer.element);

    if (isArchiveDrawerSupported()) {
      archiveDrawer = createArchiveDrawer({
        initialScan: state.archiveScan,
        initialArchivedList: state.archivedEntries,
        onRefreshScan: async () => {
          return await refreshArchiveScanAndList();
        },
        onArchiveSelected: async (ids) => {
          if (typeof bridge?.runArchive !== 'function') return;
          const res = await bridge.runArchive({
            ids,
            dry_run: false,
            origin: state.origin || undefined,
          });
          await refreshAfterArchiveMutation();
          return res;
        },
        onPurgeSelected: async (ids) => {
          if (typeof bridge?.purgeArchive !== 'function') return;
          const res = await bridge.purgeArchive({
            ids,
            confirm: true,
            origin: state.origin || undefined,
          });
          await refreshAfterArchiveMutation();
          return res;
        },
        onTogglePin: async (id, pinned) => {
          if (typeof bridge?.setArchivePin !== 'function') return;
          const res = await bridge.setArchivePin(id, pinned, state.origin || undefined);
          setRunPinnedState(id, pinned);
          await refreshArchiveSummary(true);
          if (isArchiveListSupported()) {
            await refreshArchivedList({type: 'run'});
          }
          render();
          return res;
        },
        onDryRun:
          typeof bridge?.runArchive === 'function'
            ? async (ids) => {
                return await bridge.runArchive!({
                  ids,
                  dry_run: true,
                  origin: state.origin || undefined,
                });
              }
            : undefined,
        onCopyPath: async (path) => {
          await copyTextToClipboard(path, bridge);
        },
        onOpenFile: async (path) => {
          await openFileInPane(path);
        },
      });
      shell.appendChild(archiveDrawer.element);
    }
  }

  setupThemeObserver();

  dom.pickerTrigger?.addEventListener('click', (e) => {
    e.stopPropagation();
    state.dropdownOpen = !state.dropdownOpen;
    if (state.dropdownOpen) renderPickerMenu();
    syncPickerMenuVisibility();
  });

  dom.pickerMenu?.addEventListener('click', (e) => {
    const scopeBtn = (e.target as HTMLElement).closest<HTMLElement>('[data-scope-mode]');
    if (scopeBtn?.dataset.scopeMode) {
      e.stopPropagation();
      setScopeMode(scopeBtn.dataset.scopeMode === 'all' ? 'all' : 'workspace');
      return;
    }
    const target = (e.target as HTMLElement).closest<HTMLElement>('[data-pick-run]');
    if (!target) return;
    const runId = target.dataset.pickRun;
    if (runId) selectRun(runId);
  });

  dom.pickerMenu?.addEventListener('change', (e) => {
    const select = (e.target as HTMLElement).closest<HTMLSelectElement>('[data-project-filter]');
    if (select) {
      setProjectFilter(select.value);
    }
  });

  const onDocPointerDown = (e: Event) => {
    const targetNode = e.target as Node | null;
    if (state.dropdownOpen && dom.pickerWrap && targetNode && !dom.pickerWrap.contains(targetNode)) {
      state.dropdownOpen = false;
      syncPickerMenuVisibility();
    }
    if (state.runUsageOpen) {
      const wrap = dom.runHeaderSlot?.querySelector('.run-usage-wrap');
      if (!wrap || (targetNode && !wrap.contains(targetNode))) {
        state.runUsageOpen = false;
        render();
      }
    }
  };
  document.addEventListener('pointerdown', onDocPointerDown);
  docCleanupFns.push(() => document.removeEventListener('pointerdown', onDocPointerDown));

  const onDocKeyDown = (e: KeyboardEvent) => {
    if (e.key === 'Escape') {
      if (state.dropdownOpen) {
        state.dropdownOpen = false;
        syncPickerMenuVisibility();
      }
      if (state.runUsageOpen) {
        state.runUsageOpen = false;
        render();
      }
    }
  };
  document.addEventListener('keydown', onDocKeyDown);
  docCleanupFns.push(() => document.removeEventListener('keydown', onDocKeyDown));

  for (const id of ['btn-refresh-mobile', 'btn-refresh-sidebar']) {
    document.getElementById(id)?.addEventListener('click', () => {
      if (state.officeShowExternal && state.officeOpen) {
        void refreshExternalSessionsOnly(true);
      }
      void refreshAll(true, true);
    });
  }
  for (const btn of [dom.langToggleBtn, dom.langToggleBtnMobile]) {
    btn?.addEventListener('click', () => {
      void handleToggleLanguage();
    });
  }
  for (const id of ['btn-settings-mobile', 'btn-settings-sidebar']) {
    document.getElementById(id)?.addEventListener('click', () => {
      openSettingsDrawer();
    });
  }
  bindAutoSwitch(dom.chkAutoMobile);
  bindAutoSwitch(dom.chkAutoSidebar);

  dom.controlBarSlot?.addEventListener('click', (e) => {
    const archiveBtn = (e.target as HTMLElement).closest<HTMLElement>('#btn-open-archive-drawer');
    if (archiveBtn) {
      openArchiveDrawer();
      return;
    }
    const pauseBtn = (e.target as HTMLElement).closest<HTMLElement>('#btn-pause-writes');
    if (pauseBtn) {
      void handleTogglePauseWrites();
    }
  });

  dom.bannerSlot?.addEventListener('click', (e) => {
    const dismissBtn = (e.target as HTMLElement).closest<HTMLElement>('[data-dismiss-banner]');
    if (dismissBtn) {
      state.statusBanner = '';
      state.statusBannerTone = 'info';
      render();
    }
  });

  dom.sidebarEl?.addEventListener('click', (e) => {
    const sidebarModeBtn = (e.target as HTMLElement).closest<HTMLElement>('[data-sidebar-mode]');
    if (sidebarModeBtn?.dataset.sidebarMode) {
      setSidebarMode(sidebarModeBtn.dataset.sidebarMode === 'archived' ? 'archived' : 'active');
      return;
    }
    const archivedEl = (e.target as HTMLElement).closest<HTMLElement>('[data-archived-id]');
    if (archivedEl?.dataset.archivedId) {
      selectArchivedEntry(archivedEl.dataset.archivedId);
      return;
    }
    const scopeBtn = (e.target as HTMLElement).closest<HTMLElement>('[data-scope-mode]');
    if (scopeBtn?.dataset.scopeMode) {
      setScopeMode(scopeBtn.dataset.scopeMode === 'all' ? 'all' : 'workspace');
      return;
    }
    const toggleBtn = (e.target as HTMLElement).closest<HTMLElement>('[data-toggle-project]');
    if (toggleBtn) {
      const key = toggleBtn.dataset.toggleProject;
      if (key) {
        if (state.collapsedProjects.has(key)) state.collapsedProjects.delete(key);
        else state.collapsedProjects.add(key);
        render();
      }
      return;
    }
    const runEl = (e.target as HTMLElement).closest<HTMLElement>('[data-run-id]');
    if (runEl?.dataset.runId) selectRun(runEl.dataset.runId);
  });

  dom.sidebarEl?.addEventListener('change', (e) => {
    const select = (e.target as HTMLElement).closest<HTMLSelectElement>('[data-project-filter]');
    if (select) {
      setProjectFilter(select.value);
    }
  });

  dom.mainPaneEl?.addEventListener('click', (e) => {
    const targetEl = e.target as HTMLElement;

    const scopeBtn = targetEl.closest<HTMLElement>('[data-scope-mode]');
    if (scopeBtn?.dataset.scopeMode) {
      setScopeMode(scopeBtn.dataset.scopeMode === 'all' ? 'all' : 'workspace');
      return;
    }

    if (targetEl.closest('[data-toggle-run-usage]')) {
      e.stopPropagation();
      state.runUsageOpen = !state.runUsageOpen;
      render();
      return;
    }

    const externalLink = targetEl.closest<HTMLAnchorElement>('a[data-external-url]');
    if (externalLink?.dataset.externalUrl) {
      const url = externalLink.dataset.externalUrl;
      if (bridge.openExternal) {
        e.preventDefault();
        void bridge.openExternal(url).then((res) => {
          if (!res.ok && res.message) {
            state.statusBanner = res.message;
            render();
          }
        });
      }
      return;
    }

    const copyBtn = targetEl.closest<HTMLElement>('[data-copy-id]');
    if (copyBtn?.dataset.copyId) {
      e.stopPropagation();
      void handleCopyButtonClick(copyBtn);
      return;
    }

    const rawBtn = targetEl.closest<HTMLElement>('[data-toggle-raw]');
    if (rawBtn?.dataset.toggleRaw) {
      e.stopPropagation();
      const key = rawBtn.dataset.toggleRaw;
      if (state.rawModeKeys.has(key)) state.rawModeKeys.delete(key);
      else state.rawModeKeys.add(key);
      render();
      return;
    }

    const mermaidToggle = targetEl.closest<HTMLElement>('[data-toggle-mermaid-src]');
    if (mermaidToggle?.dataset.toggleMermaidSrc) {
      e.stopPropagation();
      const card = mermaidToggle.closest('.ad-mermaid-card');
      const sourcePanel = card?.querySelector<HTMLElement>('.ad-mermaid-source');
      if (card && sourcePanel) {
        const mermaidId = mermaidToggle.dataset.toggleMermaidSrc;
        const key = getMermaidStateKey(card, mermaidId);
        const nextShowSource = Boolean(sourcePanel.hidden);
        if (nextShowSource) state.mermaidRawKeys.add(key);
        else state.mermaidRawKeys.delete(key);
        applyMermaidRawState(card, nextShowSource);
        if (!nextShowSource) {
          void hydrateMermaidDiagrams(card as HTMLElement);
        }
      }
      return;
    }

    const diffModeBtn = targetEl.closest<HTMLElement>('[data-diff-mode]');
    if (diffModeBtn?.dataset.diffMode) {
      const nextMode = diffModeBtn.dataset.diffMode === 'split' ? 'split' : 'unified';
      if (state.diffViewMode !== nextMode) {
        state.diffViewMode = nextMode;
        persistViewState();
        scheduleConfigPatch({view: {diff_view_mode: nextMode}});
        render();
      }
      return;
    }

    const collapseAllBtn = targetEl.closest<HTMLElement>('[data-diff-collapse-all]');
    const currentDetail =
      state.sidebarMode === 'archived' ? state.archivedPreviewDetail : state.detail;
    if (collapseAllBtn?.dataset.diffCollapseAll && currentDetail) {
      const selectedTask =
        currentDetail.tasks.find((t) => t.task_id === state.selectedTaskId) ?? currentDetail.tasks[0] ?? null;
      if (selectedTask) {
        const diffFiles = getParsedDiffFiles(state.artifacts?.diff_patch);
        const fileKeys = buildDiffFileKeys(currentDetail.run_id, selectedTask.task_id, diffFiles);
        if (collapseAllBtn.dataset.diffCollapseAll === 'collapse') {
          for (const k of fileKeys) state.collapsedDiffFiles.add(k);
        } else {
          for (const k of fileKeys) state.collapsedDiffFiles.delete(k);
        }
        render();
      }
      return;
    }

    const diffFileBtn = targetEl.closest<HTMLElement>('[data-toggle-diff-file]');
    if (diffFileBtn?.dataset.toggleDiffFile) {
      const fileKey = diffFileBtn.dataset.toggleDiffFile;
      if (state.collapsedDiffFiles.has(fileKey)) state.collapsedDiffFiles.delete(fileKey);
      else state.collapsedDiffFiles.add(fileKey);
      render();
      return;
    }

    const pinRunBtn = targetEl.closest<HTMLElement>('#btn-pin-run');
    if (pinRunBtn?.dataset.pinRunId) {
      const runId = pinRunBtn.dataset.pinRunId;
      const currentlyPinned = pinRunBtn.dataset.pinned === 'true';
      void handleTogglePinItem(`run:${runId}`, !currentlyPinned, state.origin || undefined);
      return;
    }
    const archiveRunBtn = targetEl.closest<HTMLElement>('#btn-archive-run');
    if (archiveRunBtn?.dataset.archiveRunId && !archiveRunBtn.hasAttribute('disabled')) {
      void handleArchiveActiveRun(archiveRunBtn.dataset.archiveRunId);
      return;
    }
    const archivePreviewActionBtn = targetEl.closest<HTMLElement>('[data-archive-preview-action]');
    if (archivePreviewActionBtn?.dataset.archivePreviewAction) {
      const action = archivePreviewActionBtn.dataset.archivePreviewAction;
      if (action === 'back') {
        exitArchivedPreview();
        return;
      }
      if (action === 'restore') {
        const entry = findSelectedArchivedEntry();
        if (entry) void handleRestoreArchivedEntry(entry);
        return;
      }
    }
    const archiveCardActionBtn = targetEl.closest<HTMLElement>('[data-archive-action]');
    if (archiveCardActionBtn?.dataset.archiveAction) {
      const action = archiveCardActionBtn.dataset.archiveAction;
      const entry = findSelectedArchivedEntry();
      if (!entry) return;
      if (action === 'preview') {
        void loadArchivedRunPreview(entry);
      } else if (action === 'restore') {
        void handleRestoreArchivedEntry(entry);
      } else if (action === 'toggle-pin') {
        void handleTogglePinItem(archiveEntryKey(entry), !entry.pinned, entry.origin);
      } else if (action === 'purge') {
        void handlePurgeArchivedEntry(entry);
      }
      return;
    }

    if (targetEl.closest('#btn-accept')) {
      void handleCreateAcceptanceSession();
      return;
    }
    if (targetEl.closest('[data-handoff-force-current]')) {
      void handleCreateAcceptanceSession({allowHostFallback: true});
      return;
    }
    if (targetEl.closest('#btn-kill')) {
      void handleKillRun();
      return;
    }
    const rollbackArmBtn = targetEl.closest<HTMLElement>('[data-rollback-arm]');
    if (rollbackArmBtn?.dataset.rollbackArm) {
      state.confirmRollbackTarget = rollbackArmBtn.dataset.rollbackArm;
      render();
      return;
    }
    if (targetEl.closest('[data-rollback-cancel]')) {
      state.confirmRollbackTarget = '';
      render();
      return;
    }
    const rollbackConfirmBtn = targetEl.closest<HTMLElement>('[data-rollback-confirm]');
    if (rollbackConfirmBtn?.dataset.rollbackConfirm) {
      const scope = rollbackConfirmBtn.dataset.rollbackConfirm === 'task' ? 'task' : 'run';
      void handleConfirmRollback(scope);
      return;
    }
    const taskMetaBtn = targetEl.closest<HTMLElement>('[data-toggle-task-meta]');
    if (taskMetaBtn?.dataset.toggleTaskMeta && currentDetail) {
      const fullKey = taskMetaBtn.dataset.toggleTaskMeta;
      const itemKey = taskMetaBtn.dataset.taskMetaKey;
      const selectedTask =
        currentDetail.tasks.find((t) => t.task_id === state.selectedTaskId) ?? currentDetail.tasks[0] ?? null;
      if (selectedTask && itemKey) {
        const descriptor = buildTaskMetaDescriptors(selectedTask).find((d) => d.key === itemKey);
        if (descriptor) {
          const forceOpen =
            descriptor.key === 'checkpoint' &&
            !selectedTask.rolled_back &&
            state.confirmRollbackTarget === `task:${currentDetail.run_id}:${selectedTask.task_id}`;
          const open = isTaskMetaItemExpanded(descriptor, state.taskMetaExpanded, fullKey, forceOpen);
          if (forceOpen && open) {
            state.confirmRollbackTarget = '';
          }
          state.taskMetaExpanded.set(fullKey, !open);
          render();
        }
      }
      return;
    }
    const stepEl = targetEl.closest<HTMLElement>('[data-toggle-step]');
    if (stepEl?.dataset.toggleStep) {
      const key = stepEl.dataset.toggleStep;
      if (state.expandedSteps.has(key)) state.expandedSteps.delete(key);
      else state.expandedSteps.add(key);
      render();
      return;
    }
    const logEl = targetEl.closest<HTMLElement>('[data-toggle-log]');
    if (logEl?.dataset.toggleLog) {
      const fullKey = logEl.dataset.toggleLog;
      const sectionKey = logEl.dataset.logSection || fullKey;
      const open = isLogSectionExpanded(sectionKey, state.logSections, fullKey);
      state.logSections.set(fullKey, !open);
      render();
      return;
    }
    const focusNeedsBtn = targetEl.closest<HTMLElement>('[data-focus-needs-input-task]');
    if (focusNeedsBtn?.dataset.focusNeedsInputTask) {
      const targetTaskId = focusNeedsBtn.dataset.focusNeedsInputTask;
      state.pendingFocusQuestionCard = true;
      selectTaskInCurrentRun(targetTaskId);
      return;
    }

    const optBtn = targetEl.closest<HTMLElement>('[data-needs-input-option]');
    if (optBtn?.dataset.needsInputOption && optBtn.dataset.draftKey) {
      const draftKey = optBtn.dataset.draftKey;
      const optionId = optBtn.dataset.needsInputOption;
      if (!state.needsInputSubmitting.has(draftKey)) {
        const current = getNeedsInputDraft(draftKey);
        updateNeedsInputDraft(draftKey, {
          optionId: current.optionId === optionId ? '' : optionId,
        });
        state.needsInputErrors.delete(draftKey);
        render();
      }
      return;
    }

    const sendBtn = targetEl.closest<HTMLElement>('[data-needs-input-send]');
    if (sendBtn?.dataset.needsInputSend) {
      void handleSendNeedsInputReply(sendBtn.dataset.needsInputSend);
      return;
    }

    const abortArmBtn = targetEl.closest<HTMLElement>('[data-needs-input-abort-arm]');
    if (abortArmBtn?.dataset.needsInputAbortArm) {
      state.needsInputAbortConfirmKey = abortArmBtn.dataset.needsInputAbortArm;
      render();
      return;
    }

    if (targetEl.closest('[data-needs-input-abort-cancel]')) {
      state.needsInputAbortConfirmKey = '';
      render();
      return;
    }

    const abortConfirmBtn = targetEl.closest<HTMLElement>('[data-needs-input-abort-confirm]');
    if (abortConfirmBtn?.dataset.needsInputAbortConfirm) {
      void handleAbortNeedsInputTask(abortConfirmBtn.dataset.needsInputAbortConfirm);
      return;
    }

    const historyToggleBtn = targetEl.closest<HTMLElement>('[data-toggle-needs-input-history]');
    if (historyToggleBtn?.dataset.toggleNeedsInputHistory) {
      const key = historyToggleBtn.dataset.toggleNeedsInputHistory;
      if (state.needsInputHistoryOpen.has(key)) state.needsInputHistoryOpen.delete(key);
      else state.needsInputHistoryOpen.add(key);
      render();
      return;
    }

    const taskEl = targetEl.closest<HTMLElement>('[data-task-id]');
    if (taskEl?.dataset.taskId) {
      selectTaskInCurrentRun(taskEl.dataset.taskId);
      return;
    }
    const tabEl = targetEl.closest<HTMLElement>('[data-tab]');
    if (tabEl?.dataset.tab) {
      state.activeTab = (tabEl.dataset.tab as 'timeline' | 'diff' | 'logs') || 'timeline';
      if (state.sidebarMode === 'archived' && state.archivedPreviewDetail) {
        render();
        if (state.activeTab !== 'timeline') void refreshTaskArtifactsIfNeeded(true);
        return;
      }
      persistViewState();
      if (state.activeTab !== 'timeline') void refreshAll(true, true);
      else render();
      return;
    }
    const openEl = targetEl.closest<HTMLElement>('[data-open-file]');
    if (openEl?.dataset.openFile) void openFileInPane(openEl.dataset.openFile);
  });

  dom.mainPaneEl?.addEventListener('input', (e) => {
    const targetEl = e.target as HTMLElement | null;
    if (targetEl && targetEl.tagName === 'TEXTAREA' && targetEl.dataset.needsInputAnswer) {
      const textarea = targetEl as HTMLTextAreaElement;
      const draftKey = textarea.dataset.needsInputAnswer!;
      updateNeedsInputDraft(draftKey, {answer: textarea.value});
      if (state.needsInputErrors.has(draftKey)) {
        state.needsInputErrors.delete(draftKey);
        render();
      }
    }
  });

  dom.mainPaneEl?.addEventListener('keydown', (e) => {
    const targetEl = e.target as HTMLElement;
    if (
      targetEl.tagName === 'TEXTAREA' &&
      targetEl.dataset.needsInputAnswer &&
      e.key === 'Enter' &&
      (e.metaKey || e.ctrlKey)
    ) {
      e.preventDefault();
      void handleSendNeedsInputReply(targetEl.dataset.needsInputAnswer);
      return;
    }
    if (e.key !== 'Enter' && e.key !== ' ') return;
    if (targetEl.matches('[data-toggle-log]')) {
      e.preventDefault();
      const fullKey = targetEl.dataset.toggleLog;
      if (!fullKey) return;
      const sectionKey = targetEl.dataset.logSection || fullKey;
      const open = isLogSectionExpanded(sectionKey, state.logSections, fullKey);
      state.logSections.set(fullKey, !open);
      render();
    }
  });

  dom.mainPaneEl?.addEventListener('change', (e) => {
    const input = e.target as HTMLInputElement;
    if (input.id === 'chk-hide-think') {
      state.hideThinking = input.checked;
      persistViewState();
      scheduleConfigPatch({view: {hide_thinking: state.hideThinking}});
      render();
    }
  });

  dom.mounted = true;
  syncStaticShellI18n();
}

function render(): void {
  mountShell();
  syncStaticShellI18n();
  syncAutoSwitches();
  syncSidebarLive();
  renderControlBar();

  const bannerToneClass =
    state.statusBannerTone === 'ok'
      ? ' meta-ok'
      : state.statusBannerTone === 'bad'
        ? ' meta-err'
        : state.statusBannerTone === 'warn'
          ? ' meta-warn'
          : '';
  const bannerHtml = state.statusBanner
    ? `<div class="meta-banner status-banner${bannerToneClass}"><span class="status-banner-text">${esc(state.statusBanner)}</span><button class="status-banner-close" type="button" data-dismiss-banner aria-label="${esc(t('app.banner.close_aria'))}">×</button></div>`
    : '';
  if (dom.bannerSlot && bannerHtml !== dom.lastBannerHtml) {
    dom.bannerSlot.innerHTML = bannerHtml;
    dom.lastBannerHtml = bannerHtml;
  }

  const mobileOriginHtml = renderOriginPillHtml(state.origin);
  if (dom.mobileOriginSlot && mobileOriginHtml !== dom.lastMobileOriginHtml) {
    dom.mobileOriginSlot.innerHTML = mobileOriginHtml;
    dom.mobileOriginSlot.hidden = mobileOriginHtml === '';
    dom.lastMobileOriginHtml = mobileOriginHtml;
  }

  const triggerHtml = buildTriggerHtml();
  if (dom.pickerTrigger && triggerHtml !== dom.lastTriggerHtml) {
    dom.pickerTrigger.innerHTML = triggerHtml;
    dom.lastTriggerHtml = triggerHtml;
  }

  syncPickerMenuVisibility();

  const sidebarFilterHtml = buildSidebarFilterSlotHtml();
  if (dom.sidebarFilterSlot && sidebarFilterHtml !== dom.lastSidebarFilterHtml) {
    dom.sidebarFilterSlot.innerHTML = sidebarFilterHtml;
    dom.sidebarFilterSlot.hidden = sidebarFilterHtml === '';
    dom.lastSidebarFilterHtml = sidebarFilterHtml;
  }

  const sidebarHtml = buildSidebarHtml();
  if (dom.sidebarListEl && sidebarHtml !== dom.lastSidebarHtml) {
    const prevScroll = dom.sidebarListEl.scrollTop;
    dom.sidebarListEl.innerHTML = sidebarHtml;
    dom.sidebarListEl.scrollTop = prevScroll;
    dom.lastSidebarHtml = sidebarHtml;
  }

  const hideArchivedPreviewBanner = (): void => {
    if (dom.archivedPreviewBannerSlot && dom.lastArchivedPreviewBannerHtml !== '') {
      dom.archivedPreviewBannerSlot.innerHTML = '';
      dom.archivedPreviewBannerSlot.hidden = true;
      dom.lastArchivedPreviewBannerHtml = '';
    } else if (dom.archivedPreviewBannerSlot) {
      dom.archivedPreviewBannerSlot.hidden = true;
    }
  };

  if (state.sidebarMode === 'archived') {
    const selectedEntry = findSelectedArchivedEntry();
    if (!selectedEntry) {
      hideArchivedPreviewBanner();
      if (dom.runHeaderSlot) dom.runHeaderSlot.hidden = true;
      if (dom.needsInputBannerSlot) {
        dom.needsInputBannerSlot.hidden = true;
        dom.needsInputBannerSlot.innerHTML = '';
      }
      dom.lastNeedsInputBannerHtml = '';
      if (dom.taskStripSlot) dom.taskStripSlot.hidden = true;
      if (dom.needsInputCardSlot) {
        dom.needsInputCardSlot.hidden = true;
        dom.needsInputCardSlot.innerHTML = '';
      }
      dom.lastNeedsInputCardSig = '';
      if (dom.taskMetaSlot) {
        dom.taskMetaSlot.hidden = true;
        dom.taskMetaSlot.innerHTML = '';
      }
      dom.lastTaskMetaSig = '';
      if (dom.tabsSlot) dom.tabsSlot.hidden = true;
      const emptyHtml = `<div class="empty-state scope-empty-main">${esc(t('archive.sidebar.archived_empty'))}</div>`;
      const emptyKind = `archived-empty:${hashString(emptyHtml)}`;
      if (dom.tabContentEl && dom.lastTabKind !== emptyKind) {
        resetTabContentDom();
        dom.tabContentEl.innerHTML = emptyHtml;
        dom.lastTabKind = emptyKind;
      }
      syncOfficeFromState();
      return;
    }

    if (state.archivedPreviewLoading) {
      hideArchivedPreviewBanner();
      if (dom.runHeaderSlot) dom.runHeaderSlot.hidden = true;
      if (dom.needsInputBannerSlot) {
        dom.needsInputBannerSlot.hidden = true;
        dom.needsInputBannerSlot.innerHTML = '';
      }
      dom.lastNeedsInputBannerHtml = '';
      if (dom.taskStripSlot) dom.taskStripSlot.hidden = true;
      if (dom.needsInputCardSlot) {
        dom.needsInputCardSlot.hidden = true;
        dom.needsInputCardSlot.innerHTML = '';
      }
      dom.lastNeedsInputCardSig = '';
      if (dom.taskMetaSlot) {
        dom.taskMetaSlot.hidden = true;
        dom.taskMetaSlot.innerHTML = '';
      }
      dom.lastTaskMetaSig = '';
      if (dom.tabsSlot) dom.tabsSlot.hidden = true;
      const loadingLabel = t('archive.preview.loading');
      const loadingKind = `archived-loading:${hashString(loadingLabel)}`;
      if (dom.tabContentEl && dom.lastTabKind !== loadingKind) {
        resetTabContentDom();
        dom.tabContentEl.innerHTML = renderPaneLoadingHtml(loadingLabel);
        dom.lastTabKind = loadingKind;
      }
      syncOfficeFromState();
      return;
    }

    if (!state.archivedPreviewDetail) {
      hideArchivedPreviewBanner();
      if (dom.runHeaderSlot) dom.runHeaderSlot.hidden = true;
      if (dom.needsInputBannerSlot) {
        dom.needsInputBannerSlot.hidden = true;
        dom.needsInputBannerSlot.innerHTML = '';
      }
      dom.lastNeedsInputBannerHtml = '';
      if (dom.taskStripSlot) dom.taskStripSlot.hidden = true;
      if (dom.needsInputCardSlot) {
        dom.needsInputCardSlot.hidden = true;
        dom.needsInputCardSlot.innerHTML = '';
      }
      dom.lastNeedsInputCardSig = '';
      if (dom.taskMetaSlot) {
        dom.taskMetaSlot.hidden = true;
        dom.taskMetaSlot.innerHTML = '';
      }
      dom.lastTaskMetaSig = '';
      if (dom.tabsSlot) dom.tabsSlot.hidden = true;
      const errorHtml = state.archivedPreviewError
        ? `<div class="meta-banner meta-err archived-preview-error">${esc(state.archivedPreviewError)}</div>`
        : '';
      const overviewHtml = `<div class="archived-overview-wrap">${errorHtml}${renderArchivedOverviewCard(
        selectedEntry as ArchivedOverviewEntry,
        {
          busy: state.archiveActionInFlight,
          purgeAfterArchiveDays: state.monitorConfig.retention?.purge_after_archive_days,
        },
      )}</div>`;
      const overviewKind = `archived-overview:${hashString(overviewHtml)}`;
      if (dom.tabContentEl && dom.lastTabKind !== overviewKind) {
        resetTabContentDom();
        dom.tabContentEl.innerHTML = overviewHtml;
        dom.lastTabKind = overviewKind;
      }
      syncOfficeFromState();
      return;
    }

    // Archived run in read-only temporary preview mode:
    const previewBannerHtml = buildArchivedPreviewBannerHtml(selectedEntry);
    if (dom.archivedPreviewBannerSlot) {
      dom.archivedPreviewBannerSlot.hidden = false;
      if (previewBannerHtml !== dom.lastArchivedPreviewBannerHtml) {
        dom.archivedPreviewBannerSlot.innerHTML = previewBannerHtml;
        dom.lastArchivedPreviewBannerHtml = previewBannerHtml;
      }
    }
    const previewDet = state.archivedPreviewDetail;
    const selectedTask =
      previewDet.tasks.find((t) => t.task_id === state.selectedTaskId) ?? previewDet.tasks[0] ?? null;
    const targetKey = selectedTask
      ? `archived:${previewDet.run_id}:${selectedTask.task_id}`
      : `archived:${previewDet.run_id}:none`;
    if (targetKey !== state.activeTargetKey) {
      state.activeTargetKey = targetKey;
      clearCopyStore();
      resetTabContentDom();
      dom.lastTaskMetaSig = '';
    }
    const diffFiles = state.activeTab === 'diff' ? getParsedDiffFiles(state.artifacts?.diff_patch) : [];

    if (dom.runHeaderSlot) {
      dom.runHeaderSlot.hidden = false;
      const headerHtml = buildRunHeaderHtml(previewDet, selectedTask, {readOnlyPreview: true});
      if (headerHtml !== dom.lastHeaderHtml) {
        dom.runHeaderSlot.innerHTML = headerHtml;
        dom.lastHeaderHtml = headerHtml;
      }
    }
    if (dom.needsInputBannerSlot) {
      dom.needsInputBannerSlot.hidden = true;
      dom.needsInputBannerSlot.innerHTML = '';
      dom.lastNeedsInputBannerHtml = '';
    }
    if (dom.taskStripSlot) {
      dom.taskStripSlot.hidden = false;
      const stripHtml = buildTaskStripHtml(previewDet, selectedTask);
      if (stripHtml !== dom.lastTaskStripHtml) {
        const prevStripScroll = dom.taskStripSlot.querySelector<HTMLElement>('.task-strip')?.scrollLeft ?? 0;
        dom.taskStripSlot.innerHTML = stripHtml;
        const nextStrip = dom.taskStripSlot.querySelector<HTMLElement>('.task-strip');
        if (nextStrip) nextStrip.scrollLeft = prevStripScroll;
        dom.lastTaskStripHtml = stripHtml;
      }
    }
    if (dom.needsInputCardSlot) {
      dom.needsInputCardSlot.hidden = true;
      dom.needsInputCardSlot.innerHTML = '';
      dom.lastNeedsInputCardSig = '';
    }
    renderTaskMeta(previewDet, selectedTask);
    if (dom.tabsSlot) {
      dom.tabsSlot.hidden = false;
      const tabsHtml = buildTabsHtml(previewDet, selectedTask, diffFiles);
      if (tabsHtml !== dom.lastTabsHtml) {
        dom.tabsSlot.innerHTML = tabsHtml;
        dom.lastTabsHtml = tabsHtml;
      }
    }
    renderTabContent(previewDet, selectedTask, diffFiles);
    syncOfficeFromState();
    return;
  }

  hideArchivedPreviewBanner();

  if (state.switchingRun && state.selectedRunId && state.detail?.run_id !== state.selectedRunId) {
    if (dom.runHeaderSlot) dom.runHeaderSlot.hidden = true;
    if (dom.needsInputBannerSlot) {
      dom.needsInputBannerSlot.hidden = true;
      dom.needsInputBannerSlot.innerHTML = '';
    }
    dom.lastNeedsInputBannerHtml = '';
    if (dom.taskStripSlot) dom.taskStripSlot.hidden = true;
    if (dom.needsInputCardSlot) {
      dom.needsInputCardSlot.hidden = true;
      dom.needsInputCardSlot.innerHTML = '';
    }
    dom.lastNeedsInputCardSig = '';
    if (dom.taskMetaSlot) {
      dom.taskMetaSlot.hidden = true;
      dom.taskMetaSlot.innerHTML = '';
    }
    dom.lastTaskMetaSig = '';
    if (dom.tabsSlot) dom.tabsSlot.hidden = true;
    const loadingLabel = t('loading.stage_detail');
    const loadingKind = `pane-loading:${hashString(loadingLabel)}`;
    if (dom.tabContentEl && dom.lastTabKind !== loadingKind) {
      resetTabContentDom();
      dom.tabContentEl.innerHTML = renderPaneLoadingHtml(loadingLabel);
      dom.lastTabKind = loadingKind;
    }
    syncOfficeFromState();
    return;
  }

  const det = state.detail;
  if (!det) {
    if (dom.runHeaderSlot) dom.runHeaderSlot.hidden = true;
    if (dom.needsInputBannerSlot) {
      dom.needsInputBannerSlot.hidden = true;
      dom.needsInputBannerSlot.innerHTML = '';
    }
    dom.lastNeedsInputBannerHtml = '';
    if (dom.taskStripSlot) dom.taskStripSlot.hidden = true;
    if (dom.needsInputCardSlot) {
      dom.needsInputCardSlot.hidden = true;
      dom.needsInputCardSlot.innerHTML = '';
    }
    dom.lastNeedsInputCardSig = '';
    if (dom.taskMetaSlot) {
      dom.taskMetaSlot.hidden = true;
      dom.taskMetaSlot.innerHTML = '';
    }
    dom.lastTaskMetaSig = '';
    if (dom.tabsSlot) dom.tabsSlot.hidden = true;
    if (state.activeTargetKey !== '') {
      state.activeTargetKey = '';
      clearCopyStore();
    }
    const emptyScopeHtml = buildScopeEmptyHtml(false);
    const originPill = renderOriginPillHtml(state.origin);
    const defaultEmptyHtml = `
      <div class="empty-state scope-empty-main">
        <div>${t('app.scope.empty_default_html')}</div>
        ${originPill ? `<div class="empty-origin-note">${originPill}<span>${esc(t('app.origin.note'))}</span></div>` : ''}
      </div>`;
    const emptyHtml = emptyScopeHtml || defaultEmptyHtml;
    const emptyKind = emptyScopeHtml ? `no-detail-scope:${hashString(emptyHtml)}` : `no-detail:${hashString(emptyHtml)}`;
    if (dom.tabContentEl && dom.lastTabKind !== emptyKind) {
      resetTabContentDom();
      dom.tabContentEl.innerHTML = emptyHtml;
      dom.lastTabKind = emptyKind;
    }
    syncOfficeFromState();
    return;
  }

  const selectedTask = det.tasks.find((t) => t.task_id === state.selectedTaskId) ?? det.tasks[0] ?? null;
  const targetKey = selectedTask ? `${det.run_id}:${selectedTask.task_id}` : `${det.run_id}:none`;
  if (targetKey !== state.activeTargetKey) {
    state.activeTargetKey = targetKey;
    clearCopyStore();
    resetTabContentDom();
    dom.lastTaskMetaSig = '';
  }

  const diffFiles = state.activeTab === 'diff' ? getParsedDiffFiles(state.artifacts?.diff_patch) : [];

  if (dom.runHeaderSlot) {
    dom.runHeaderSlot.hidden = false;
    const headerHtml = buildRunHeaderHtml(det, selectedTask);
    if (headerHtml !== dom.lastHeaderHtml) {
      dom.runHeaderSlot.innerHTML = headerHtml;
      dom.lastHeaderHtml = headerHtml;
    }
  }

  if (dom.needsInputBannerSlot) {
    const needsBannerHtml = buildNeedsInputBannerHtml(det, selectedTask);
    if (needsBannerHtml !== dom.lastNeedsInputBannerHtml) {
      dom.needsInputBannerSlot.innerHTML = needsBannerHtml;
      dom.needsInputBannerSlot.hidden = needsBannerHtml === '';
      dom.lastNeedsInputBannerHtml = needsBannerHtml;
    }
  }

  if (dom.taskStripSlot) {
    dom.taskStripSlot.hidden = false;
    const stripHtml = buildTaskStripHtml(det, selectedTask);
    if (stripHtml !== dom.lastTaskStripHtml) {
      const prevStripScroll = dom.taskStripSlot.querySelector<HTMLElement>('.task-strip')?.scrollLeft ?? 0;
      dom.taskStripSlot.innerHTML = stripHtml;
      const nextStrip = dom.taskStripSlot.querySelector<HTMLElement>('.task-strip');
      if (nextStrip) nextStrip.scrollLeft = prevStripScroll;
      dom.lastTaskStripHtml = stripHtml;
    }
  }

  renderNeedsInputCard(det, selectedTask);
  renderTaskMeta(det, selectedTask);

  if (dom.tabsSlot) {
    dom.tabsSlot.hidden = false;
    const tabsHtml = buildTabsHtml(det, selectedTask, diffFiles);
    if (tabsHtml !== dom.lastTabsHtml) {
      dom.tabsSlot.innerHTML = tabsHtml;
      dom.lastTabsHtml = tabsHtml;
    }
  }

  renderTabContent(det, selectedTask, diffFiles);
  syncOfficeFromState();
}

async function boot(): Promise<void> {
  state.sseSupported = typeof bridge.subscribeEvents === 'function';
  restoreViewState();

  const locParams = parseMonitorLocationParams(
    typeof window !== 'undefined' ? window.location?.search : '',
  );
  if (locParams.origin) {
    state.origin = locParams.origin;
  }
  if (locParams.runId) {
    setSelectedRunId(locParams.runId);
    state.pendingFocusRunId = locParams.runId;
    state.hasExplicitToolRunId = true;
  }
  if (locParams.taskId) {
    state.selectedTaskId = locParams.taskId;
    state.pendingOfficeTaskId = locParams.taskId;
  }
  if (locParams.tab) {
    state.activeTab = locParams.tab;
    state.pendingFocusTab = locParams.tab;
  }
  if (locParams.openSettings) {
    state.pendingOpenSettings = true;
  }

  setMermaidBundleLoader(
    typeof bridge.loadMermaidBundle === 'function' ? () => bridge.loadMermaidBundle!() : null,
  );
  setKatexBundleLoader(
    typeof bridge.loadKatexBundle === 'function' ? () => bridge.loadKatexBundle!() : null,
  );

  const root = typeof document !== 'undefined' ? document.getElementById('root') : null;
  if (root) {
    bootSplashStageKey = 'loading.stage_connecting';
    bootSplash = createBootSplashController(root, t(bootSplashStageKey));
  }

  let connected = false;
  let connectInProgress = false;
  let receivedInitialToolResult = false;
  let initialDetailDeferred = false;
  let focusListenersAttached = false;
  let deferredToolDetailInFlight = false;

  const setBootStage = (key: string): void => {
    bootSplashStageKey = key;
    bootSplash?.setStage(t(key));
  };

  const attachFocusListenersOnce = (): void => {
    if (focusListenersAttached || typeof bridge.consumeMonitorFocus !== 'function') return;
    focusListenersAttached = true;
    const onFocusCheck = (): void => {
      if (!isMonitorViewportVisible()) return;
      void pollMonitorFocus();
    };
    if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
      window.addEventListener('focus', onFocusCheck);
      docCleanupFns.push(() => window.removeEventListener('focus', onFocusCheck));
    }
    if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
      document.addEventListener('visibilitychange', onFocusCheck);
      docCleanupFns.push(() => document.removeEventListener('visibilitychange', onFocusCheck));
    }
    if (
      typeof ResizeObserver === 'function' &&
      typeof document !== 'undefined' &&
      document.documentElement
    ) {
      let wasHidden = !isMonitorViewportVisible();
      let visDebounceTimer = 0;
      const visObserver = new ResizeObserver(() => {
        const nowVisible = isMonitorViewportVisible();
        if (wasHidden && nowVisible) {
          if (visDebounceTimer) window.clearTimeout(visDebounceTimer);
          visDebounceTimer = window.setTimeout(() => {
            visDebounceTimer = 0;
            if (isMonitorViewportVisible()) {
              void pollMonitorFocus();
            }
          }, 80);
        }
        wasHidden = !nowVisible;
      });
      visObserver.observe(document.documentElement);
      docCleanupFns.push(() => {
        if (visDebounceTimer) window.clearTimeout(visDebounceTimer);
        visObserver.disconnect();
      });
    }
  };

  const finishInitialBoot = (): void => {
    state.bootReady = true;
    bootSplashStageKey = '';
    if (state.pendingFocusTab) {
      state.activeTab = state.pendingFocusTab;
      state.pendingFocusTab = null;
    }
    render();
    if (
      state.activeTab !== 'timeline' &&
      state.selectedRunId &&
      state.selectedTaskId &&
      state.artifactsKey !== `${state.selectedRunId}:${state.selectedTaskId}`
    ) {
      void refreshTaskArtifactsIfNeeded(false);
    }
    if (state.dropdownOpen) renderPickerMenu();
    if (state.pendingOpenSettings) {
      const tab = state.pendingOpenSettingsTab || undefined;
      state.pendingOpenSettings = false;
      state.pendingOpenSettingsTab = '';
      openSettingsDrawer(tab);
    }
    bootSplash?.dismiss();
    ensureEventSubscription();
    scheduleNextPoll();
    scheduleOfficeMountAfterPaint();
    if (isArchiveSummarySupported()) {
      void refreshArchiveSummary(false);
    }
  };

  const showBootError = (err: unknown): void => {
    const msg = err instanceof Error ? err.message : String(err || t('loading.error_title'));
    if (bootSplash) {
      bootSplashStageKey = '';
      bootSplash.setError(msg, () => {
        void runInitialBootAttempt();
      });
    } else {
      state.statusBannerTone = 'bad';
      state.statusBanner = msg;
      finishInitialBoot();
    }
  };

  const fetchDeferredDetailOnly = async (
    runId: string,
    opts?: {suppressBanner?: boolean},
  ): Promise<AppToolCallResult<RunDetail>> => {
    const reqSeq = ++state.detailReqSeq;
    const detRes = await callAppToolResult<RunDetail>(
      'app_get_run_detail',
      {run_id: runId},
      opts,
    );
    if (reqSeq !== state.detailReqSeq || runId !== state.selectedRunId) {
      return detRes;
    }
    if (detRes.data && detRes.data.run_id) {
      applyRunDetailPayload(detRes.data);
      if (
        (state.activeTab === 'diff' || state.activeTab === 'logs') &&
        state.selectedRunId &&
        state.selectedTaskId
      ) {
        const key = `${state.selectedRunId}:${state.selectedTaskId}`;
        const art = await callAppToolRaw<TaskArtifacts>('app_get_task_diff', {
          run_id: state.selectedRunId,
          task_id: state.selectedTaskId,
        });
        if (reqSeq === state.detailReqSeq && art) {
          state.artifacts = art;
          state.artifactsKey = key;
        }
      }
    }
    return detRes;
  };

  const isDeferredToolPayload = (sc: unknown): boolean => {
    if (!sc || typeof sc !== 'object') return false;
    const obj = sc as Record<string, unknown>;
    const hasDetailObj = Boolean(obj.detail && typeof obj.detail === 'object');
    if (hasDetailObj) return false;
    if (obj.detail_deferred === true) return true;
    return (
      Array.isArray(obj.runs) &&
      typeof obj.selected_run_id === 'string' &&
      obj.selected_run_id.trim().length > 0
    );
  };

  const callbacks = {
    onToolInput: (args: Record<string, unknown>) => {
      if (typeof args.run_id === 'string' && args.run_id) {
        setSelectedRunId(args.run_id);
        state.pendingFocusRunId = args.run_id;
        state.hasExplicitToolRunId = true;
        persistViewState();
      }
    },
    onToolResult: (structuredContent: unknown) => {
      const deferred = isDeferredToolPayload(structuredContent);
      receivedInitialToolResult = true;
      initialDetailDeferred = deferred;
      applyStructuredPayload(structuredContent);
      persistViewState();

      if (!state.bootReady) {
        if (connectInProgress) {
          return;
        }
        if (deferred && state.selectedRunId && !deferredToolDetailInFlight) {
          deferredToolDetailInFlight = true;
          setBootStage('loading.stage_detail');
          void fetchDeferredDetailOnly(state.selectedRunId, {suppressBanner: true})
            .then((res) => {
              if (!res.data && state.runs.length === 0 && !state.detail && res.error) {
                showBootError(res.error);
                return;
              }
              if (res.error) {
                state.statusBannerTone = 'bad';
                state.statusBanner = res.error;
              }
              finishInitialBoot();
            })
            .finally(() => {
              deferredToolDetailInFlight = false;
            });
          return;
        }
        if (!deferred) {
          finishInitialBoot();
        }
        return;
      }

      if (deferred && state.selectedRunId) {
        render();
        if (state.dropdownOpen) renderPickerMenu();
        void fetchDeferredDetailOnly(state.selectedRunId).then(() => {
          render();
          if (state.dropdownOpen) renderPickerMenu();
          ensureEventSubscription();
          scheduleNextPoll();
          scheduleExternalSessionsPoll();
        });
        return;
      }

      render();
      if (state.dropdownOpen) renderPickerMenu();
      ensureEventSubscription();
      scheduleNextPoll();
      scheduleExternalSessionsPoll();
    },
    onWorkspaceContext: (ctx: WorkspaceContext) => {
      applyWorkspaceContext(ctx, {fromHost: true});
    },
    onHostCommand: (cmd: HostCommand) => {
      if (cmd.type === 'focusRun') {
        const focusTab = normalizeViewTab((cmd as {tab?: unknown}).tab);
        const runId = typeof cmd.runId === 'string' ? cmd.runId.trim() : '';
        if (focusTab) {
          state.activeTab = focusTab;
          if (!dom.mounted) {
            state.pendingFocusTab = focusTab;
          }
        }
        if (cmd.taskId) {
          state.pendingOfficeTaskId = cmd.taskId;
        }
        if (!dom.mounted) {
          if (runId) {
            setSelectedRunId(runId);
            state.pendingFocusRunId = runId;
            state.hasExplicitToolRunId = true;
          }
          if (cmd.taskId) state.selectedTaskId = cmd.taskId;
          return;
        }
        if (runId) {
          if (runId === state.selectedRunId && cmd.taskId) {
            state.pendingOfficeTaskId = '';
            selectTaskInCurrentRun(cmd.taskId);
          } else {
            selectRun(runId, {fromFocus: true});
          }
        } else if (focusTab) {
          render();
          if (state.activeTab !== 'timeline' && state.selectedRunId && state.selectedTaskId) {
            void refreshTaskArtifactsIfNeeded(false);
          }
        }
      } else if (cmd.type === 'openSettings') {
        if (!dom.mounted) {
          state.pendingOpenSettings = true;
          state.pendingOpenSettingsTab = cmd.tab || '';
        } else {
          openSettingsDrawer(cmd.tab);
        }
      } else if (cmd.type === 'configUpdated') {
        state.configLoaded = true;
        applyMonitorConfig(cmd.config);
      } else if (cmd.type === 'workspaceContext') {
        applyWorkspaceContext(cmd.context, {fromHost: true});
      } else if (cmd.type === 'hostLocale') {
        applyHostLocale(cmd.locale);
      } else if (dom.mounted) {
        void refreshAll(true, true);
      }
    },
  };

  const runInitialBootAttempt = async (): Promise<void> => {
    try {
      state.statusBanner = '';
      state.statusBannerTone = 'info';

      if (!connected) {
        setBootStage('loading.stage_connecting');
        connectInProgress = true;
        try {
          await bridge.connect(callbacks);
          connected = true;
        } finally {
          connectInProgress = false;
        }
      }

      setBootStage('loading.stage_fetching');

      const needsConfigFetch = !state.configLoaded && typeof bridge.getMonitorConfig === 'function';
      const hasFocusConsume = typeof bridge.consumeMonitorFocus === 'function';
      const needsControlFetch = !state.controlSupported && typeof bridge.getControlState === 'function';

      if (receivedInitialToolResult && initialDetailDeferred) {
        const initialTargetRunId = state.selectedRunId;
        if (initialTargetRunId) {
          setBootStage('loading.stage_detail');
        }
        const [fetchedCfg, consumedFocus, detailRes, ctrlState] = await Promise.all([
          needsConfigFetch ? bridge.getMonitorConfig!().catch(() => null) : Promise.resolve(null),
          hasFocusConsume ? bridge.consumeMonitorFocus!().catch(() => null) : Promise.resolve(null),
          initialTargetRunId
            ? fetchDeferredDetailOnly(initialTargetRunId, {suppressBanner: true})
            : Promise.resolve<AppToolCallResult<RunDetail>>({data: null, error: null}),
          needsControlFetch ? bridge.getControlState!().catch(() => null) : Promise.resolve(null),
        ]);

        if (ctrlState) {
          state.controlSupported = ctrlState.supported;
          if (ctrlState.supported) {
            state.pauseWrites = ctrlState.pause_writes;
            state.activeLocks = ctrlState.active_locks;
          }
          syncRuntimeVersion(ctrlState.runtimeVersion);
        }
        if (fetchedCfg) {
          state.configLoaded = true;
          applyMonitorConfig(fetchedCfg, {isInitial: true});
        } else if (!state.configLoaded) {
          applyMonitorConfig(state.monitorConfig, {isInitial: true});
        }
        if (consumedFocus) {
          applyFocusDirective(consumedFocus, {deferRefresh: true});
        }
        attachFocusListenersOnce();

        let finalDetailError = detailRes.error;
        if (state.selectedRunId && state.detail?.run_id !== state.selectedRunId) {
          setBootStage('loading.stage_detail');
          const nextRes = await fetchDeferredDetailOnly(state.selectedRunId, {suppressBanner: true});
          finalDetailError = nextRes.error;
        }

        if (!state.detail && state.runs.length === 0 && finalDetailError) {
          showBootError(finalDetailError);
          return;
        }
        if (finalDetailError && !state.detail) {
          state.statusBannerTone = 'bad';
          state.statusBanner = finalDetailError;
        }

        finishInitialBoot();
        return;
      }

      if (receivedInitialToolResult && !initialDetailDeferred) {
        const [fetchedCfg, consumedFocus, ctrlState] = await Promise.all([
          needsConfigFetch ? bridge.getMonitorConfig!().catch(() => null) : Promise.resolve(null),
          hasFocusConsume ? bridge.consumeMonitorFocus!().catch(() => null) : Promise.resolve(null),
          needsControlFetch ? bridge.getControlState!().catch(() => null) : Promise.resolve(null),
        ]);

        if (ctrlState) {
          state.controlSupported = ctrlState.supported;
          if (ctrlState.supported) {
            state.pauseWrites = ctrlState.pause_writes;
            state.activeLocks = ctrlState.active_locks;
          }
          syncRuntimeVersion(ctrlState.runtimeVersion);
        }
        if (fetchedCfg) {
          state.configLoaded = true;
          applyMonitorConfig(fetchedCfg, {isInitial: true});
        } else if (!state.configLoaded) {
          applyMonitorConfig(state.monitorConfig, {isInitial: true});
        }
        if (consumedFocus) {
          applyFocusDirective(consumedFocus, {deferRefresh: true});
        }
        attachFocusListenersOnce();

        if (consumedFocus && state.selectedRunId && state.detail?.run_id !== state.selectedRunId) {
          setBootStage('loading.stage_detail');
          const detRes = await fetchDeferredDetailOnly(state.selectedRunId, {suppressBanner: true});
          if (!detRes.data && state.runs.length === 0 && !state.detail && detRes.error) {
            showBootError(detRes.error);
            return;
          }
          if (detRes.error && !state.detail) {
            state.statusBannerTone = 'bad';
            state.statusBanner = detRes.error;
          }
        }

        finishInitialBoot();
        return;
      }

      // Standard boot path (VS Code Webview / standalone web admin / no initial tool result):
      // Fetch config, pending focus directive, and runs list in parallel.
      const initialHistoryLimit = state.historyLimit;
      const initialWsSig = workspaceContextSig(state.workspaceContext);
      const [fetchedCfg, consumedFocus, prefetchedList] = await Promise.all([
        needsConfigFetch ? bridge.getMonitorConfig!().catch(() => null) : Promise.resolve(null),
        hasFocusConsume ? bridge.consumeMonitorFocus!().catch(() => null) : Promise.resolve(null),
        callAppToolResult<ListRunsToolResponse>('app_list_runs', buildListRunsArgs(), {
          suppressBanner: true,
        }),
      ]);

      if (fetchedCfg) {
        state.configLoaded = true;
        applyMonitorConfig(fetchedCfg, {isInitial: true});
      } else if (!state.configLoaded) {
        applyMonitorConfig(state.monitorConfig, {isInitial: true});
      }
      if (consumedFocus) {
        applyFocusDirective(consumedFocus, {deferRefresh: true});
      }
      attachFocusListenersOnce();

      const needRelist =
        state.historyLimit !== initialHistoryLimit ||
        workspaceContextSig(state.workspaceContext) !== initialWsSig;

      const listResResult = needRelist
        ? await callAppToolResult<ListRunsToolResponse>('app_list_runs', buildListRunsArgs(), {
            suppressBanner: true,
          })
        : prefetchedList;

      if (!listResResult.data && listResResult.error && state.runs.length === 0 && !state.detail) {
        showBootError(listResResult.error);
        return;
      }

      let gotControlFromList = false;
      if (listResResult.data) {
        gotControlFromList = applyListRunsPayload(listResResult.data);
      }

      const activeRunId = state.selectedRunId;
      const shouldFetchCtrl = !gotControlFromList && typeof bridge.getControlState === 'function';
      if (activeRunId) {
        setBootStage('loading.stage_detail');
      }

      const [detRes, ctrlState] = await Promise.all([
        activeRunId
          ? fetchDeferredDetailOnly(activeRunId, {suppressBanner: true})
          : Promise.resolve<AppToolCallResult<RunDetail>>({data: null, error: null}),
        shouldFetchCtrl ? bridge.getControlState!().catch(() => null) : Promise.resolve(null),
      ]);

      if (ctrlState) {
        state.controlSupported = ctrlState.supported;
        if (ctrlState.supported) {
          state.pauseWrites = ctrlState.pause_writes;
          state.activeLocks = ctrlState.active_locks;
        }
        syncRuntimeVersion(ctrlState.runtimeVersion);
      }

      if (!activeRunId) {
        state.detail = null;
      } else if (!detRes.data && detRes.error) {
        if (state.runs.length === 0 && !state.detail) {
          showBootError(detRes.error);
          return;
        }
        state.statusBannerTone = 'bad';
        state.statusBanner = detRes.error;
      }

      finishInitialBoot();
    } catch (err) {
      if (state.runs.length === 0 && !state.detail) {
        showBootError(err);
        return;
      }
      state.statusBannerTone = 'bad';
      state.statusBanner = err instanceof Error ? err.message : String(err);
      finishInitialBoot();
    }
  };

  await runInitialBootAttempt();
}

function resetMonitorRuntimeForRemount(): void {
  closeEventSubscription();
  if (state.pollTimer) {
    window.clearTimeout(state.pollTimer);
    state.pollTimer = 0;
  }
  if (state.focusPollTimer) {
    window.clearTimeout(state.focusPollTimer);
    state.focusPollTimer = 0;
  }
  state.focusPollInFlight = false;
  clearExternalSessionsTimer();
  clearSelectRunLoadingTimer();
  cancelScheduledOfficeMount();
  bootSplash?.destroy();
  bootSplash = null;
  bootSplashStageKey = '';
  if (configPatchTimer) {
    window.clearTimeout(configPatchTimer);
    configPatchTimer = 0;
  }
  pendingConfigPatch = null;
  if (themeObserver) {
    themeObserver.disconnect();
    themeObserver = null;
  }
  if (themeRafId && typeof window !== 'undefined' && typeof window.cancelAnimationFrame === 'function') {
    window.cancelAnimationFrame(themeRafId);
    themeRafId = 0;
  }
  for (const fn of docCleanupFns) {
    try {
      fn();
    } catch {
      // Ignore cleanup errors on detached documents
    }
  }
  docCleanupFns = [];
  settingsDrawer?.destroy();
  settingsDrawer = null;
  archiveDrawer?.destroy();
  archiveDrawer = null;
  officeDrawer = null;
  officeAppliedRunId = null;

  state.origin = '';
  state.hostLocale = null;
  state.runs = [];
  setSelectedRunId('');
  state.detail = null;
  state.selectedTaskId = '';
  state.activeTab = 'timeline';
  state.artifacts = null;
  state.artifactsKey = '';
  state.autoRefresh = true;
  state.hideThinking = false;
  state.diffViewMode = 'unified';
  state.workspaceContext = null;
  state.scopeMode = 'workspace';
  state.projectFilter = '';
  state.pendingFocusRunId = '';
  state.pendingFocusTab = null;
  state.hasExplicitToolRunId = false;
  state.pollInFlight = false;
  state.actionInFlight = false;
  state.handoffInFlight = false;
  state.handoffMismatchRunId = null;
  state.artifactsInFlight = false;
  state.detailReqSeq = 0;
  state.bootReady = false;
  state.switchingRun = false;
  state.statusBanner = '';
  state.statusBannerTone = 'info';
  state.controlSupported = false;
  state.pauseWrites = {paused: false, reason: '', updated_at: null};
  state.activeLocks = [];
  state.pauseActionInFlight = false;
  state.confirmRollbackTarget = '';
  state.rollbackInFlight = false;
  state.sseSupported = false;
  state.sseConnected = false;
  state.officeOpen = true;
  state.officeDock = 'top';
  state.officeHeight = 160;
  state.officeHeightAuto = true;
  state.officeScope = 'run';
  state.officeShowExternal = true;
  state.officeFpsMode = 'normal';
  state.monitorConfig = normalizeMonitorConfig(DEFAULT_MONITOR_CONFIG);
  state.configLoaded = false;
  state.pollIntervalMs = DEFAULT_MONITOR_CONFIG.view.poll_interval_ms;
  state.historyLimit = DEFAULT_MONITOR_CONFIG.view.history_limit;
  state.lastAppliedFocusTs = 0;
  state.lastAppliedDesktopContextSig = '';
  state.pendingOpenSettings = false;
  state.pendingOpenSettingsTab = '';
  state.externalSessions = [];
  state.externalSessionsInFlight = false;
  state.externalSessionsFetchedAt = 0;
  state.pendingOfficeTaskId = '';
  state.dropdownOpen = false;
  state.runUsageOpen = false;
  state.collapsedProjects.clear();
  state.expandedSteps.clear();
  state.taskMetaExpanded.clear();
  state.logSections.clear();
  state.rawModeKeys.clear();
  state.mermaidRawKeys.clear();
  state.collapsedDiffFiles.clear();
  state.needsInputDrafts.clear();
  state.needsInputSubmitting.clear();
  state.needsInputAbortConfirmKey = '';
  state.needsInputErrors.clear();
  state.needsInputHistoryOpen.clear();
  state.pendingFocusQuestionCard = false;
  state.activeTargetKey = '';
  state.lastThemeSig = '';
  state.sidebarMode = 'active';
  state.archiveSummary = null;
  state.archiveScan = null;
  state.archivedEntries = [];
  state.archivedListLoaded = false;
  state.selectedArchivedId = null;
  state.archivedPreviewDetail = null;
  state.archivedPreviewLoading = false;
  state.archivedPreviewError = '';
  state.archiveSummaryFetchedAt = 0;
  state.archiveSummaryInFlight = false;
  state.archiveListInFlight = false;
  state.archiveActionInFlight = false;
  state.pinnedRunIds.clear();

  dom.mounted = false;
  invalidateDomCachesForLocaleChange();
  dom.lastTabKind = '';
  dom.pickerWrap = null;
  dom.pickerTrigger = null;
  dom.pickerMenu = null;
  dom.mobileOriginSlot = null;
  dom.controlBarSlot = null;
  dom.bannerSlot = null;
  dom.sidebarEl = null;
  dom.sidebarFilterSlot = null;
  dom.sidebarListEl = null;
  dom.mainPaneEl = null;
  dom.archivedPreviewBannerSlot = null;
  dom.runHeaderSlot = null;
  dom.needsInputBannerSlot = null;
  dom.taskStripSlot = null;
  dom.needsInputCardSlot = null;
  dom.taskMetaSlot = null;
  dom.tabsSlot = null;
  dom.tabContentEl = null;
  dom.tabEmptySlot = null;
  dom.tabListEl = null;
  dom.diffPillsSlot = null;
  dom.diffFooterSlot = null;
  dom.chkAutoSidebar = null;
  dom.chkAutoMobile = null;
  dom.langToggleBtn = null;
  dom.langToggleBtnMobile = null;
  rootEl = null;
}

export async function mountMonitorApp(hostBridge: MonitorHostBridge): Promise<void> {
  if (dom.mounted || bootSplash) {
    resetMonitorRuntimeForRemount();
  }
  bridge = hostBridge;
  document.documentElement.dataset.host = bridge.hostKind;
  await boot();
}
