import {hasWorkspaceContext, type ScopeMode, type TaskCheckpointLike, type WorkspaceContext} from './bridge.ts';
import {resolveBuiltinRoleLabel, t} from './i18n/index.ts';

export type HostKind = 'antigravity' | 'ide';

export type IconName =
  | 'refresh'
  | 'chevron-right'
  | 'chevron-down'
  | 'check'
  | 'stop'
  | 'session'
  | 'file'
  | 'tool'
  | 'thinking'
  | 'alert'
  | 'copy'
  | 'code'
  | 'eye'
  | 'columns'
  | 'rows'
  | 'external'
  | 'settings'
  | 'usage';

const ICON_PATHS: Record<IconName, string> = {
  refresh:
    '<path d="M13.2 8a5.2 5.2 0 1 1-1.35-3.45"/><path d="M13.4 2.6v3.3h-3.3"/>',
  'chevron-right': '<path d="M6 4l4 4-4 4"/>',
  'chevron-down': '<path d="M4 6l4 4 4-4"/>',
  check: '<path d="M3.4 8.3l3 3.1 6.2-7"/>',
  stop: '<rect x="4.4" y="4.4" width="7.2" height="7.2" rx="1"/>',
  session: '<path d="M3 4.2h10v6.2H8.2L5.4 12.6V10.4H3z"/>',
  file: '<path d="M4.2 2.4h4.7L12 5.5v8.1H4.2z"/><path d="M8.8 2.6V5.6H12"/>',
  tool: '<path d="M10.5 3.1a2.2 2.2 0 0 0-2.9 2.9L3.6 10l2.4 2.4 4-4a2.2 2.2 0 0 0 2.9-2.9L11.2 7.2 8.8 4.8z"/>',
  thinking:
    '<path d="M8 2.8a3.3 3.3 0 0 0-2.2 5.8c.25.35.4.7.4 1.1V11h3.6v-1.3c0-.4.15-.75.4-1.1A3.3 3.3 0 0 0 8 2.8z"/><path d="M6.6 12.7h2.8"/>',
  alert: '<path d="M8 2.5 14.1 13.3H1.9z"/><path d="M8 6.5v3.1"/><path d="M8 11.7h.01"/>',
  copy: '<rect x="5.5" y="5.5" width="8" height="8" rx="1.4"/><path d="M10.5 5.5V3.9a1.4 1.4 0 0 0-1.4-1.4H3.9a1.4 1.4 0 0 0-1.4 1.4v5.2a1.4 1.4 0 0 0 1.4 1.4h1.6"/>',
  code: '<path d="M5.5 4.5 2.2 8l3.3 3.5"/><path d="M10.5 4.5 13.8 8l-3.3 3.5"/>',
  eye: '<path d="M1.8 8s2.3-4.2 6.2-4.2S14.2 8 14.2 8s-2.3 4.2-6.2 4.2S1.8 8 1.8 8z"/><circle cx="8" cy="8" r="1.8"/>',
  columns: '<rect x="2.2" y="3" width="11.6" height="10" rx="1.4"/><path d="M8 3v10"/>',
  rows: '<rect x="2.2" y="3" width="11.6" height="10" rx="1.4"/><path d="M2.2 6.5h11.6"/><path d="M2.2 10h11.6"/>',
  external:
    '<path d="M9.5 2.8h3.7v3.7"/><path d="M13.2 2.8 7.6 8.4"/><path d="M12.2 9.2v3a1.3 1.3 0 0 1-1.3 1.3H3.8a1.3 1.3 0 0 1-1.3-1.3V5.1a1.3 1.3 0 0 1 1.3-1.3h3"/>',
  settings:
    '<circle cx="8" cy="8" r="2.1"/><path d="M6.8 2.2h2.4l.4 1.4a4.6 4.6 0 0 1 1.2.7l1.4-.4 1.2 2.1-1 1a4.7 4.7 0 0 1 0 2l1 1-1.2 2.1-1.4-.4a4.6 4.6 0 0 1-1.2.7l-.4 1.4H6.8l-.4-1.4a4.6 4.6 0 0 1-1.2-.7l-1.4.4-1.2-2.1 1-1a4.7 4.7 0 0 1 0-2l-1-1 1.2-2.1 1.4.4a4.6 4.6 0 0 1 1.2-.7z"/>',
  usage:
    '<path d="M3 12.5V8.5"/><path d="M8 12.5V3.5"/><path d="M13 12.5V6.5"/><path d="M1.8 12.5h12.4"/>',
};

export function detectHost(userAgent: string | undefined | null): HostKind {
  if (userAgent && /AntigravityIDE\//i.test(userAgent)) return 'ide';
  return 'antigravity';
}

export function originLabel(origin: string): string {
  if (origin === 'antigravity') return 'Antigravity';
  if (origin === 'cursor') return 'Cursor';
  if (origin === 'codebuddy') return 'CodeBuddy';
  if (origin === 'unknown') return t('helpers.origin.unknown');
  return origin;
}

export function esc(v: unknown): string {
  return String(v ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

export function formatStepPreview(detail: string | undefined | null, maxLen = 96): string {
  if (detail == null) return '';
  const collapsed = detail.replace(/\s+/g, ' ').trim();
  if (collapsed.length <= maxLen) return collapsed;
  return collapsed.slice(0, Math.max(0, maxLen - 1)) + '…';
}

function diffLineClass(line: string): string {
  if (
    line.startsWith('diff --git ') ||
    line.startsWith('index ') ||
    line.startsWith('--- ') ||
    line.startsWith('+++ ')
  ) {
    return 'diff-file';
  }
  if (line.startsWith('@@ ')) return 'diff-hunk';
  if (line.startsWith('+')) return 'diff-add';
  if (line.startsWith('-')) return 'diff-del';
  return 'diff-ctx';
}

export function renderDiffHtml(patch: string | undefined | null): string {
  if (!patch) return '';
  const normalized = patch.replace(/\r\n/g, '\n').replace(/\r/g, '\n');
  const body = normalized
    .split('\n')
    .map((line) => `<span class="diff-line ${diffLineClass(line)}">${esc(line)}</span>`)
    .join('');
  return `<div class="diff-view">${body}</div>`;
}

export function isLogSectionExpanded(
  sectionKey: string,
  overrides: ReadonlyMap<string, boolean>,
  storageKey = sectionKey,
): boolean {
  if (overrides.has(storageKey)) return Boolean(overrides.get(storageKey));
  return sectionKey.startsWith('stderr:');
}

const TOKEN_COUNTER_KEYS = [
  'input_tokens',
  'output_tokens',
  'cache_read_input_tokens',
  'cache_creation_input_tokens',
  'thinking_tokens',
  'reasoning_tokens',
  'total_tokens',
] as const;

export function isValidUsageNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

export function formatTokenCount(n: number | null | undefined): string {
  if (!isValidUsageNumber(n)) return '';
  const sign = n < 0 ? '-' : '';
  const abs = Math.abs(n);
  if (abs < 1000) return `${sign}${Math.round(abs)}`;
  if (abs < 999_950) {
    const val = (abs / 1000).toFixed(1).replace(/\.0$/, '');
    return `${sign}${val}k`;
  }
  if (abs < 999_995_000) {
    const val = (abs / 1_000_000).toFixed(2).replace(/\.?0+$/, '');
    return `${sign}${val}M`;
  }
  const val = (abs / 1_000_000_000).toFixed(2).replace(/\.?0+$/, '');
  return `${sign}${val}B`;
}

export function formatCostUsd(n: number | null | undefined): string {
  if (!isValidUsageNumber(n) || n < 0) return '';
  if (n === 0) return '$0.00';
  if (n < 0.0001) return '<$0.0001';
  if (n < 0.01) {
    return `$${n.toFixed(4).replace(/0+$/, '').replace(/\.$/, '')}`;
  }
  return `$${n.toFixed(2)}`;
}

export function hasTaskTokenUsage(usage: Record<string, unknown> | null | undefined): boolean {
  if (!usage || typeof usage !== 'object') return false;
  return TOKEN_COUNTER_KEYS.some((key) => isValidUsageNumber(usage[key]));
}

export function computeEffectiveTotalTokens(
  usage: Record<string, unknown> | null | undefined,
  worker?: string | null,
): number | null {
  if (!usage || typeof usage !== 'object' || !hasTaskTokenUsage(usage)) return null;
  if (isValidUsageNumber(usage.total_tokens)) return usage.total_tokens;

  const inp = isValidUsageNumber(usage.input_tokens) ? usage.input_tokens : 0;
  const out = isValidUsageNumber(usage.output_tokens) ? usage.output_tokens : 0;
  const cacheRead = isValidUsageNumber(usage.cache_read_input_tokens)
    ? usage.cache_read_input_tokens
    : 0;
  const cacheWrite = isValidUsageNumber(usage.cache_creation_input_tokens)
    ? usage.cache_creation_input_tokens
    : 0;
  const thinking = isValidUsageNumber(usage.thinking_tokens) ? usage.thinking_tokens : 0;
  const reasoning = isValidUsageNumber(usage.reasoning_tokens) ? usage.reasoning_tokens : 0;

  if ((worker || '').trim().toLowerCase() === 'codex' && cacheRead <= inp) {
    return inp + out;
  }
  return inp + cacheRead + cacheWrite + out + thinking + reasoning;
}

export function formatUsageCompactLabel(
  usage: Record<string, unknown> | null | undefined,
  opts?: {worker?: string | null; includeCost?: boolean; includeUnit?: boolean},
): string {
  if (!usage || typeof usage !== 'object' || !hasTaskTokenUsage(usage)) return '';
  const total = computeEffectiveTotalTokens(usage, opts?.worker);
  if (total === null) return '';
  const tokText = formatTokenCount(total);
  if (!tokText) return '';
  const includeUnit = opts?.includeUnit ?? true;
  const base = includeUnit ? `${tokText} tok` : tokText;
  const includeCost = opts?.includeCost ?? true;
  if (includeCost && isValidUsageNumber(usage.total_cost_usd) && usage.total_cost_usd > 0) {
    return `${base} · ${formatCostUsd(usage.total_cost_usd)}`;
  }
  return base;
}

export type TaskMetaItemKey =
  | 'checkpoint'
  | 'verify'
  | 'error'
  | 'read_repo_violations'
  | 'out_of_bounds'
  | 'fallback'
  | 'usage';

export type TaskMetaTone = 'info' | 'ok' | 'warn' | 'err' | 'muted';

export interface TaskMetaDescriptor {
  key: TaskMetaItemKey;
  tone: TaskMetaTone;
  defaultOpen: boolean;
  label: string;
  title?: string;
}

export interface TaskMetaCandidate {
  error?: string | null;
  read_repo_violations?: Record<string, unknown> | null;
  verify_exit_code?: number | null;
  verify_cmd?: string | null;
  out_of_bounds_files?: Record<string, unknown> | null;
  rolled_back?: boolean;
  checkpoints?: readonly TaskCheckpointLike[] | null;
  fallback_from?: string | null;
  usage?: Record<string, unknown> | null;
  worker?: string | null;
}

export function buildTaskMetaDescriptors(
  task: TaskMetaCandidate | null | undefined,
): TaskMetaDescriptor[] {
  if (!task) return [];
  const items: TaskMetaDescriptor[] = [];

  if (task.error) {
    items.push({
      key: 'error',
      tone: 'err',
      defaultOpen: true,
      label: t('helpers.meta.error'),
      title: task.error,
    });
  }

  if (Object.keys(task.read_repo_violations || {}).length > 0) {
    items.push({
      key: 'read_repo_violations',
      tone: 'err',
      defaultOpen: true,
      label: t('helpers.meta.read_repo_violations'),
    });
  }

  if (task.verify_exit_code !== null && task.verify_exit_code !== undefined) {
    const ok = task.verify_exit_code === 0;
    const cmd = (task.verify_cmd || '').trim();
    items.push({
      key: 'verify',
      tone: ok ? 'ok' : 'err',
      defaultOpen: !ok,
      label: ok
        ? t('helpers.meta.verify_passed')
        : t('helpers.meta.verify_failed', {code: task.verify_exit_code}),
      title: cmd
        ? t('helpers.meta.verify_cmd_title', {cmd, code: task.verify_exit_code})
        : t('helpers.meta.verify_exit_title', {code: task.verify_exit_code}),
    });
  }

  if (Object.keys(task.out_of_bounds_files || {}).length > 0) {
    items.push({
      key: 'out_of_bounds',
      tone: 'warn',
      defaultOpen: true,
      label: t('helpers.meta.out_of_bounds'),
    });
  }

  if (task.rolled_back) {
    items.push({
      key: 'checkpoint',
      tone: 'ok',
      defaultOpen: false,
      label: t('helpers.meta.rolled_back'),
      title: t('helpers.meta.rolled_back_title'),
    });
  } else if (Array.isArray(task.checkpoints) && task.checkpoints.length > 0) {
    const dirtySuffix = t('helpers.meta.checkpoint_dirty_suffix');
    const repoSummary = task.checkpoints
      .map((c) => `${c.repo}${c.was_dirty ? dirtySuffix : ''}`)
      .join(t('helpers.meta.list_separator'));
    items.push({
      key: 'checkpoint',
      tone: 'info',
      defaultOpen: false,
      label: t('helpers.meta.checkpoint_label', {repos: repoSummary}),
      title: t('helpers.meta.checkpoint_title', {repos: repoSummary}),
    });
  }

  if (task.fallback_from) {
    items.push({
      key: 'fallback',
      tone: 'warn',
      defaultOpen: false,
      label: t('helpers.meta.fallback'),
      title: t('helpers.meta.fallback_title', {from: task.fallback_from}),
    });
  }

  if (hasTaskTokenUsage(task.usage)) {
    const compact = formatUsageCompactLabel(task.usage, {worker: task.worker});
    if (compact) {
      items.push({
        key: 'usage',
        tone: 'info',
        defaultOpen: false,
        label: compact,
        title: t('helpers.meta.usage_title', {summary: compact}),
      });
    }
  } else if (task.usage && Boolean(task.usage.acp_unavailable)) {
    items.push({
      key: 'usage',
      tone: 'muted',
      defaultOpen: false,
      label: t('helpers.meta.usage_na'),
      title: t('helpers.meta.usage_acp_unavailable_title'),
    });
  }

  return items;
}

export function isTaskMetaItemExpanded(
  item: Pick<TaskMetaDescriptor, 'defaultOpen'>,
  overrides: ReadonlyMap<string, boolean>,
  storageKey: string,
  forceOpen = false,
): boolean {
  if (forceOpen) return true;
  if (overrides.has(storageKey)) return Boolean(overrides.get(storageKey));
  return item.defaultOpen;
}

export function countChangedFiles(changedFiles: Record<string, string[]> | undefined | null): number {
  if (!changedFiles) return 0;
  let total = 0;
  for (const files of Object.values(changedFiles)) {
    if (Array.isArray(files)) total += files.length;
  }
  return total;
}

export function svgIcon(name: IconName, className?: string): string {
  const cls = className ? `ad-icon ${className}` : 'ad-icon';
  return `<svg class="${cls}" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICON_PATHS[name]}</svg>`;
}

const KNOWN_ROLE_CLASSES = new Set(['scout', 'planner', 'builder', 'qa', 'chief', 'reviewer']);

export function formatRoleBadgeLabel(role?: string | null, roleLabel?: string | null): string | null {
  const resolved = resolveBuiltinRoleLabel(role, roleLabel);
  return resolved || null;
}

export function renderRoleBadgeHtml(role?: string | null, roleLabel?: string | null): string {
  const label = formatRoleBadgeLabel(role, roleLabel);
  if (!label) return '';
  const rawRole = typeof role === 'string' ? role.trim().toLowerCase() : '';
  const roleCls = KNOWN_ROLE_CLASSES.has(rawRole) ? `role-${rawRole}` : 'role-custom';
  const title = rawRole
    ? t('helpers.role.title_with_id', {label, role: rawRole})
    : t('helpers.role.title', {label});
  return `<span class="role-badge ${roleCls}" title="${esc(title)}">${esc(label)}</span>`;
}

export interface TaskChipSummary {
  task_id: string;
  worker: string;
  model: string;
  elapsed_seconds: number | null;
  role?: string | null;
  role_label?: string | null;
  usage?: Record<string, unknown> | null;
}

/** Render a single task chip with separated meta and duration to avoid wrap/truncation. */
export function renderTaskChipHtml(
  task: TaskChipSummary,
  options: {active: boolean; statusHtml: string},
): string {
  const dur = task.elapsed_seconds != null ? `${task.elapsed_seconds}s` : '-';
  const meta = `${task.worker} · ${task.model}`;
  const roleBadgeHtml = renderRoleBadgeHtml(task.role, task.role_label);
  const roleLabel = formatRoleBadgeLabel(task.role, task.role_label);
  const chipUsage = formatUsageCompactLabel(task.usage, {
    worker: task.worker,
    includeCost: false,
    includeUnit: false,
  });
  const fullUsage = formatUsageCompactLabel(task.usage, {worker: task.worker});
  const usageHtml = chipUsage ? `<span class="task-chip-usage">${esc(chipUsage)}</span>` : '';
  const titleParts: string[] = [];
  if (roleLabel) titleParts.push(roleLabel);
  titleParts.push(meta);
  if (fullUsage) titleParts.push(fullUsage);
  titleParts.push(dur);
  const fullTitle = `${task.task_id} (${titleParts.join(' · ')})`;
  return `
        <div class="task-chip${options.active ? ' active' : ''}" data-task-id="${esc(task.task_id)}" title="${esc(fullTitle)}">
          <div class="task-chip-top">
            <span class="task-chip-id">${esc(task.task_id)}</span>
            ${options.statusHtml}
          </div>
          <div class="task-chip-sub">
            ${roleBadgeHtml}<span class="task-chip-meta">${esc(meta)}</span>
            ${usageHtml}<span class="task-chip-dur">${esc(dur)}</span>
          </div>
        </div>`;
}

export interface ScopedRunCandidate {
  run_id: string;
  project_key?: string;
  project_label?: string;
  project_path?: string;
}

export function normalizeFsPath(raw: string | null | undefined): string {
  if (typeof raw !== 'string') return '';
  let val = raw.trim();
  if (!val) return '';
  if (val.length > 1) val = val.replace(/[\\/]+$/, '');
  return val;
}

function pathMatches(candidate: string, target: string): boolean {
  if (!candidate || !target) return false;
  if (candidate === target) return true;
  if (target.endsWith('.code-workspace') || candidate.endsWith('.code-workspace')) {
    return false;
  }
  const targetPrefix = target.endsWith('/') ? target : `${target}/`;
  const candPrefix = candidate.endsWith('/') ? candidate : `${candidate}/`;
  return candidate.startsWith(targetPrefix) || target.startsWith(candPrefix);
}

export function doesRunMatchWorkspace(
  run: Pick<ScopedRunCandidate, 'project_key' | 'project_path' | 'project_label'> | null | undefined,
  ctx: WorkspaceContext | null | undefined,
): boolean {
  if (!run || !hasWorkspaceContext(ctx) || !ctx) return false;

  const runKey = (run.project_key || '').trim();
  if (runKey && ctx.matchedProjectKeys.includes(runKey)) {
    return true;
  }

  const runPath = normalizeFsPath(run.project_path);
  const candidateTargets = [
    ...ctx.matchedPaths,
    ctx.workspaceFile ?? '',
    ...ctx.workspaceFolders,
  ]
    .map((p) => normalizeFsPath(p))
    .filter(Boolean);

  if (runPath && candidateTargets.some((t) => pathMatches(runPath, t))) {
    return true;
  }

  if (runKey && (runKey.startsWith('/') || runKey.includes('\\'))) {
    const normKeyPath = normalizeFsPath(runKey);
    if (candidateTargets.some((t) => pathMatches(normKeyPath, t))) {
      return true;
    }
  }

  if (ctx.workspaceFile && !ctx.workspaceFile.includes('/') && !ctx.workspaceFile.includes('\\')) {
    if (runKey === `ws:${ctx.workspaceFile}` || run.project_label === ctx.workspaceFile) {
      return true;
    }
  }

  return false;
}

export function filterRunsByScope<T extends ScopedRunCandidate>(
  runs: readonly T[],
  opts: {
    workspaceContext: WorkspaceContext | null | undefined;
    scopeMode: ScopeMode;
    projectFilter?: string;
  },
): {
  visibleRuns: T[];
  workspaceCount: number;
  totalCount: number;
  hasWorkspace: boolean;
  effectiveProjectFilter: string;
} {
  const hasWorkspace = hasWorkspaceContext(opts.workspaceContext);
  const totalCount = runs.length;

  if (hasWorkspace) {
    const workspaceRuns = runs.filter((r) => doesRunMatchWorkspace(r, opts.workspaceContext));
    const workspaceCount = workspaceRuns.length;
    const visibleRuns = opts.scopeMode === 'workspace' ? workspaceRuns : [...runs];
    return {
      visibleRuns,
      workspaceCount,
      totalCount,
      hasWorkspace: true,
      effectiveProjectFilter: '',
    };
  }

  const requestedFilter = (opts.projectFilter || '').trim();
  const hasMatchingProject =
    requestedFilter.length > 0 &&
    runs.some((r) => (r.project_key || 'unknown') === requestedFilter);
  const effectiveProjectFilter = hasMatchingProject ? requestedFilter : '';
  const visibleRuns = effectiveProjectFilter
    ? runs.filter((r) => (r.project_key || 'unknown') === effectiveProjectFilter)
    : [...runs];

  return {
    visibleRuns,
    workspaceCount: 0,
    totalCount,
    hasWorkspace: false,
    effectiveProjectFilter,
  };
}
