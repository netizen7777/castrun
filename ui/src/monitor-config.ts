import {t} from './i18n/index.ts';

export type OverlayHostId =
  | 'antigravity_desktop'
  | 'antigravity_ide'
  | 'cursor'
  | 'codebuddy'
  | 'vscode';

export const SUPPORTED_OVERLAY_HOSTS: readonly OverlayHostId[] = [
  'antigravity_desktop',
  'antigravity_ide',
  'cursor',
  'codebuddy',
  'vscode',
] as const;

export const OVERLAY_HOST_LABELS: Record<OverlayHostId, string> = {
  antigravity_desktop: 'Antigravity Desktop',
  antigravity_ide: 'Antigravity IDE',
  cursor: 'Cursor',
  codebuddy: 'CodeBuddy',
  vscode: 'VS Code',
};

export type CapsuleSlot = 'active_count' | 'progress' | 'elapsed' | 'alert';
export type CapsuleIdleMode = 'icon' | 'label' | 'hidden';
export type CapsulePosition = 'auto' | 'before_usage' | 'after_usage';
export type CapsuleClickTarget = 'auto' | 'browser';

export interface CapsuleHoverConfig {
  enabled: boolean;
  show_mini_office: boolean;
  show_quick_actions: boolean;
  recent_runs_limit: number;
}

export interface CapsuleConfig {
  enabled: boolean;
  hosts: Record<OverlayHostId, boolean>;
  idle_mode: CapsuleIdleMode;
  slots: CapsuleSlot[];
  position: CapsulePosition;
  click_target: CapsuleClickTarget;
  hide_ide_statusbar_when_mounted: boolean;
  hover: CapsuleHoverConfig;
}

export type ViewScope = 'workspace' | 'all';
export type ViewTab = 'timeline' | 'diff' | 'logs';
export type ViewDiffMode = 'unified' | 'split';
export type OpenFileColumn = 'beside' | 'active';

export interface ViewConfig {
  default_scope: ViewScope;
  default_tab: ViewTab;
  hide_thinking: boolean;
  diff_view_mode: ViewDiffMode;
  auto_refresh: boolean;
  poll_interval_ms: number;
  history_limit: number;
  auto_open_on_new_run: boolean;
  open_file_column: OpenFileColumn;
}

export type OfficeDockMode = 'top' | 'bottom';
export type OfficeHeightMode = 'auto' | 'compact' | 'standard' | 'wide' | 'custom';
export type OfficeScopeMode = 'run' | 'global';
export type OfficeFpsMode = 'normal' | 'eco' | 'static';

export interface OfficeConfig {
  open: boolean;
  dock: OfficeDockMode;
  height_mode: OfficeHeightMode;
  height: number;
  scope: OfficeScopeMode;
  show_external: boolean;
  fps_mode: OfficeFpsMode;
}

export type AppearanceTheme = 'host' | 'light' | 'dark';
export type AppearanceDensity = 'compact' | 'standard' | 'comfortable';
export type AppearanceAccent = 'host' | 'indigo' | 'emerald' | 'amber' | 'rose';
export type AppearanceReducedMotion = 'system' | 'always' | 'never';
export type AppearanceLanguage = 'auto' | 'zh-CN' | 'en';

export interface AppearanceConfig {
  theme: AppearanceTheme;
  density: AppearanceDensity;
  accent: AppearanceAccent;
  reduced_motion: AppearanceReducedMotion;
  language: AppearanceLanguage;
}

export interface IntegrationsConfig {
  scan_external_sessions: boolean;
  external_max_age_seconds: number;
  notify_on_complete: boolean;
  notify_on_fail: boolean;
  notify_sound: boolean;
}

export interface ServiceConfig {
  admin_port: number;
  auto_patch_debug_port: boolean;
  authorized_hosts: OverlayHostId[];
}

export type RetentionPresetId = 'compact' | 'balanced' | 'relaxed';

export interface RetentionPresetValues {
  completed_run_days: number;
  failed_run_days: number;
  orphan_plan_days: number;
  repo_temp_days: number;
  repo_tracked_warn_days: number;
  keep_recent_per_workspace: number;
  purge_after_archive_days: number;
}

export interface RetentionConfig extends RetentionPresetValues {
  auto_archive: boolean;
  repo_tracked_globs: string[];
  repo_temp_globs: string[];
}

export const RETENTION_PRESETS: Readonly<Record<RetentionPresetId, Readonly<RetentionPresetValues>>> = {
  compact: {
    completed_run_days: 7,
    failed_run_days: 3,
    orphan_plan_days: 7,
    repo_temp_days: 7,
    repo_tracked_warn_days: 14,
    keep_recent_per_workspace: 5,
    purge_after_archive_days: 30,
  },
  balanced: {
    completed_run_days: 14,
    failed_run_days: 7,
    orphan_plan_days: 14,
    repo_temp_days: 14,
    repo_tracked_warn_days: 30,
    keep_recent_per_workspace: 10,
    purge_after_archive_days: 60,
  },
  relaxed: {
    completed_run_days: 30,
    failed_run_days: 14,
    orphan_plan_days: 30,
    repo_temp_days: 30,
    repo_tracked_warn_days: 60,
    keep_recent_per_workspace: 20,
    purge_after_archive_days: 90,
  },
};

export interface MonitorConfig {
  schema_version: 1;
  capsule: CapsuleConfig;
  view: ViewConfig;
  office: OfficeConfig;
  appearance: AppearanceConfig;
  integrations: IntegrationsConfig;
  service: ServiceConfig;
  retention: RetentionConfig;
}

export interface MonitorConfigPatch {
  schema_version?: number;
  capsule?: Partial<Omit<CapsuleConfig, 'hosts' | 'hover'>> & {
    hosts?: Partial<Record<OverlayHostId, boolean>>;
    hover?: Partial<CapsuleHoverConfig>;
  };
  view?: Partial<ViewConfig>;
  office?: Partial<OfficeConfig>;
  appearance?: Partial<AppearanceConfig>;
  integrations?: Partial<IntegrationsConfig>;
  service?: Partial<ServiceConfig>;
  retention?: Partial<RetentionConfig>;
}

export type OverlayHostStatus = 'connected' | 'port_disabled' | 'stale_port' | 'not_installed';

export interface OverlayHostDiagnostic {
  host: OverlayHostId;
  label: string;
  origin: string;
  status: OverlayHostStatus;
  port: number | null;
  ws_path: string | null;
  port_file: string | null;
  argv_path: string;
  mounted: boolean;
  authorized: boolean;
  hint: string;
  hint_code?: string;
  hint_params?: Record<string, string>;
}

export interface OverlayDaemonOwner {
  kind: string;
  pid: number;
  registered_at?: string;
}

export interface OverlayDaemonDiagnostic {
  running: boolean;
  pid: number | null;
  standalone: boolean;
  owners: OverlayDaemonOwner[];
  mounted_hosts: OverlayHostId[];
  updated_at: string | null;
  lock_path: string;
  status_path: string;
}

export interface OverlayDiagnostics {
  capsule_enabled: boolean;
  admin_port: number;
  daemon: OverlayDaemonDiagnostic;
  hosts: OverlayHostDiagnostic[];
}

export interface OverlayAuthorizeResult {
  ok: boolean;
  host: OverlayHostId;
  argv_path?: string;
  patched?: boolean;
  already_configured?: boolean;
  requires_restart?: boolean;
  message?: string;
  message_code?: string;
  message_params?: Record<string, string>;
}

export interface MonitorFocusDirective {
  origin: string;
  run_id: string | null;
  task_id: string | null;
  open_settings: boolean;
  ts: number;
  tab?: ViewTab | null;
  workspace_context?: Record<string, unknown> | null;
  passive?: boolean;
}

const CAPSULE_SLOTS: readonly CapsuleSlot[] = ['active_count', 'progress', 'elapsed', 'alert'];
const IDLE_MODES: readonly CapsuleIdleMode[] = ['icon', 'label', 'hidden'];
const POSITIONS: readonly CapsulePosition[] = ['auto', 'before_usage', 'after_usage'];
const CLICK_TARGETS: readonly CapsuleClickTarget[] = ['auto', 'browser'];
const VIEW_SCOPES: readonly ViewScope[] = ['workspace', 'all'];
const VIEW_TABS: readonly ViewTab[] = ['timeline', 'diff', 'logs'];
const DIFF_MODES: readonly ViewDiffMode[] = ['unified', 'split'];
const OPEN_FILE_COLUMNS: readonly OpenFileColumn[] = ['beside', 'active'];
const OFFICE_DOCKS: readonly OfficeDockMode[] = ['top', 'bottom'];
const OFFICE_HEIGHT_MODES: readonly OfficeHeightMode[] = ['auto', 'compact', 'standard', 'wide', 'custom'];
const OFFICE_SCOPES: readonly OfficeScopeMode[] = ['run', 'global'];
const OFFICE_FPS_MODES: readonly OfficeFpsMode[] = ['normal', 'eco', 'static'];
const APPEARANCE_THEMES: readonly AppearanceTheme[] = ['host', 'light', 'dark'];
const APPEARANCE_DENSITIES: readonly AppearanceDensity[] = ['compact', 'standard', 'comfortable'];
const APPEARANCE_ACCENTS: readonly AppearanceAccent[] = ['host', 'indigo', 'emerald', 'amber', 'rose'];
const REDUCED_MOTION_MODES: readonly AppearanceReducedMotion[] = ['system', 'always', 'never'];
const APPEARANCE_LANGUAGES: readonly AppearanceLanguage[] = ['auto', 'zh-CN', 'en'];
const OVERLAY_HOST_STATUSES: readonly OverlayHostStatus[] = [
  'connected',
  'port_disabled',
  'stale_port',
  'not_installed',
];

export const DEFAULT_MONITOR_CONFIG: MonitorConfig = {
  schema_version: 1,
  capsule: {
    enabled: true,
    hosts: {
      antigravity_desktop: true,
      antigravity_ide: true,
      cursor: true,
      codebuddy: true,
      vscode: true,
    },
    idle_mode: 'icon',
    slots: ['active_count', 'progress', 'elapsed', 'alert'],
    position: 'auto',
    click_target: 'auto',
    hide_ide_statusbar_when_mounted: false,
    hover: {
      enabled: true,
      show_mini_office: true,
      show_quick_actions: true,
      recent_runs_limit: 3,
    },
  },
  view: {
    default_scope: 'workspace',
    default_tab: 'timeline',
    hide_thinking: false,
    diff_view_mode: 'unified',
    auto_refresh: true,
    poll_interval_ms: 3000,
    history_limit: 30,
    auto_open_on_new_run: false,
    open_file_column: 'beside',
  },
  office: {
    open: true,
    dock: 'top',
    height_mode: 'auto',
    height: 160,
    scope: 'run',
    show_external: true,
    fps_mode: 'normal',
  },
  appearance: {
    theme: 'host',
    density: 'standard',
    accent: 'host',
    reduced_motion: 'system',
    language: 'auto',
  },
  integrations: {
    scan_external_sessions: false,
    external_max_age_seconds: 1800,
    notify_on_complete: true,
    notify_on_fail: true,
    notify_sound: true,
  },
  service: {
    admin_port: 28891,
    auto_patch_debug_port: false,
    authorized_hosts: [],
  },
  retention: {
    auto_archive: false,
    ...RETENTION_PRESETS.compact,
    repo_tracked_globs: ['docs/plans/**', 'docs/context/**'],
    repo_temp_globs: ['.qa-artifacts/**', '**/*-briefs/**', '**/*.plan.json'],
  },
};

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function normBool(value: unknown, fallback: boolean): boolean {
  return typeof value === 'boolean' ? value : fallback;
}

function normEnum<T extends string>(value: unknown, allowed: readonly T[], fallback: T): T {
  return typeof value === 'string' && (allowed as readonly string[]).includes(value)
    ? (value as T)
    : fallback;
}

export function normalizeViewTab(value: unknown): ViewTab | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  return (VIEW_TABS as readonly string[]).includes(trimmed) ? (trimmed as ViewTab) : null;
}

function normInt(value: unknown, low: number, high: number, fallback: number): number {
  if (typeof value !== 'number' || !Number.isFinite(value) || !Number.isInteger(value)) {
    return fallback;
  }
  return Math.max(low, Math.min(high, value));
}

function normFilteredList<T extends string>(
  value: unknown,
  allowed: readonly T[],
  fallback: readonly T[],
): T[] {
  if (!Array.isArray(value)) return [...fallback];
  const seen = new Set<string>();
  const out: T[] = [];
  for (const item of value) {
    if (typeof item === 'string' && (allowed as readonly string[]).includes(item) && !seen.has(item)) {
      seen.add(item);
      out.push(item as T);
    }
  }
  return out;
}

function normGlobList(value: unknown, fallback: readonly string[]): string[] {
  if (!Array.isArray(value)) return [...fallback];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of value) {
    if (typeof item === 'string') {
      const cleaned = item.trim();
      if (cleaned && !seen.has(cleaned)) {
        seen.add(cleaned);
        out.push(cleaned);
      }
    }
  }
  return out.length > 0 ? out : [...fallback];
}

function cloneMonitorConfig(cfg: MonitorConfig): MonitorConfig {
  return {
    schema_version: 1,
    capsule: {
      enabled: cfg.capsule.enabled,
      hosts: {
        antigravity_desktop: cfg.capsule.hosts.antigravity_desktop,
        antigravity_ide: cfg.capsule.hosts.antigravity_ide,
        cursor: cfg.capsule.hosts.cursor,
        codebuddy: cfg.capsule.hosts.codebuddy,
        vscode: cfg.capsule.hosts.vscode,
      },
      idle_mode: cfg.capsule.idle_mode,
      slots: [...cfg.capsule.slots],
      position: cfg.capsule.position,
      click_target: cfg.capsule.click_target,
      hide_ide_statusbar_when_mounted: cfg.capsule.hide_ide_statusbar_when_mounted,
      hover: {
        enabled: cfg.capsule.hover.enabled,
        show_mini_office: cfg.capsule.hover.show_mini_office,
        show_quick_actions: cfg.capsule.hover.show_quick_actions,
        recent_runs_limit: cfg.capsule.hover.recent_runs_limit,
      },
    },
    view: {...cfg.view},
    office: {...cfg.office},
    appearance: {...cfg.appearance},
    integrations: {...cfg.integrations},
    service: {
      admin_port: cfg.service.admin_port,
      auto_patch_debug_port: cfg.service.auto_patch_debug_port,
      authorized_hosts: [...cfg.service.authorized_hosts],
    },
    retention: {
      ...cfg.retention,
      repo_tracked_globs: [...cfg.retention.repo_tracked_globs],
      repo_temp_globs: [...cfg.retention.repo_temp_globs],
    },
  };
}

function mergeNormalized(raw: Record<string, unknown>, base: MonitorConfig): MonitorConfig {
  const capRaw = asRecord(raw.capsule);
  const hostsRaw = asRecord(capRaw.hosts);
  const hoverRaw = asRecord(capRaw.hover);
  const viewRaw = asRecord(raw.view);
  const officeRaw = asRecord(raw.office);
  const appRaw = asRecord(raw.appearance);
  const intRaw = asRecord(raw.integrations);
  const svcRaw = asRecord(raw.service);
  const retRaw = asRecord(raw.retention);

  return {
    schema_version: 1,
    capsule: {
      enabled: normBool(capRaw.enabled, base.capsule.enabled),
      hosts: {
        antigravity_desktop: normBool(hostsRaw.antigravity_desktop, base.capsule.hosts.antigravity_desktop),
        antigravity_ide: normBool(hostsRaw.antigravity_ide, base.capsule.hosts.antigravity_ide),
        cursor: normBool(hostsRaw.cursor, base.capsule.hosts.cursor),
        codebuddy: normBool(hostsRaw.codebuddy, base.capsule.hosts.codebuddy),
        vscode: normBool(hostsRaw.vscode, base.capsule.hosts.vscode),
      },
      idle_mode: normEnum(capRaw.idle_mode, IDLE_MODES, base.capsule.idle_mode),
      slots: normFilteredList(capRaw.slots, CAPSULE_SLOTS, base.capsule.slots),
      position: normEnum(capRaw.position, POSITIONS, base.capsule.position),
      click_target: normEnum(capRaw.click_target, CLICK_TARGETS, base.capsule.click_target),
      hide_ide_statusbar_when_mounted: normBool(
        capRaw.hide_ide_statusbar_when_mounted,
        base.capsule.hide_ide_statusbar_when_mounted,
      ),
      hover: {
        enabled: normBool(hoverRaw.enabled, base.capsule.hover.enabled),
        show_mini_office: normBool(hoverRaw.show_mini_office, base.capsule.hover.show_mini_office),
        show_quick_actions: normBool(hoverRaw.show_quick_actions, base.capsule.hover.show_quick_actions),
        recent_runs_limit: normInt(hoverRaw.recent_runs_limit, 1, 5, base.capsule.hover.recent_runs_limit),
      },
    },
    view: {
      default_scope: normEnum(viewRaw.default_scope, VIEW_SCOPES, base.view.default_scope),
      default_tab: normEnum(viewRaw.default_tab, VIEW_TABS, base.view.default_tab),
      hide_thinking: normBool(viewRaw.hide_thinking, base.view.hide_thinking),
      diff_view_mode: normEnum(viewRaw.diff_view_mode, DIFF_MODES, base.view.diff_view_mode),
      auto_refresh: normBool(viewRaw.auto_refresh, base.view.auto_refresh),
      poll_interval_ms: normInt(viewRaw.poll_interval_ms, 1000, 15000, base.view.poll_interval_ms),
      history_limit: normInt(viewRaw.history_limit, 10, 200, base.view.history_limit),
      auto_open_on_new_run: normBool(viewRaw.auto_open_on_new_run, base.view.auto_open_on_new_run),
      open_file_column: normEnum(viewRaw.open_file_column, OPEN_FILE_COLUMNS, base.view.open_file_column),
    },
    office: {
      open: normBool(officeRaw.open, base.office.open),
      dock: normEnum(officeRaw.dock, OFFICE_DOCKS, base.office.dock),
      height_mode: normEnum(officeRaw.height_mode, OFFICE_HEIGHT_MODES, base.office.height_mode),
      height: normInt(officeRaw.height, 120, 420, base.office.height),
      scope: normEnum(officeRaw.scope, OFFICE_SCOPES, base.office.scope),
      show_external: normBool(officeRaw.show_external, base.office.show_external),
      fps_mode: normEnum(officeRaw.fps_mode, OFFICE_FPS_MODES, base.office.fps_mode),
    },
    appearance: {
      theme: normEnum(appRaw.theme, APPEARANCE_THEMES, base.appearance.theme),
      density: normEnum(appRaw.density, APPEARANCE_DENSITIES, base.appearance.density),
      accent: normEnum(appRaw.accent, APPEARANCE_ACCENTS, base.appearance.accent),
      reduced_motion: normEnum(appRaw.reduced_motion, REDUCED_MOTION_MODES, base.appearance.reduced_motion),
      language: normEnum(appRaw.language, APPEARANCE_LANGUAGES, base.appearance.language),
    },
    integrations: {
      scan_external_sessions: normBool(
        intRaw.scan_external_sessions,
        base.integrations.scan_external_sessions,
      ),
      external_max_age_seconds: normInt(
        intRaw.external_max_age_seconds,
        300,
        86400,
        base.integrations.external_max_age_seconds,
      ),
      notify_on_complete: normBool(intRaw.notify_on_complete, base.integrations.notify_on_complete),
      notify_on_fail: normBool(intRaw.notify_on_fail, base.integrations.notify_on_fail),
      notify_sound: normBool(intRaw.notify_sound, base.integrations.notify_sound),
    },
    service: {
      admin_port: normInt(svcRaw.admin_port, 1024, 65535, base.service.admin_port),
      auto_patch_debug_port: normBool(svcRaw.auto_patch_debug_port, base.service.auto_patch_debug_port),
      authorized_hosts: normFilteredList(
        svcRaw.authorized_hosts,
        SUPPORTED_OVERLAY_HOSTS,
        base.service.authorized_hosts,
      ),
    },
    retention: {
      auto_archive: normBool(retRaw.auto_archive, base.retention.auto_archive),
      completed_run_days: normInt(retRaw.completed_run_days, 1, 365, base.retention.completed_run_days),
      failed_run_days: normInt(retRaw.failed_run_days, 1, 365, base.retention.failed_run_days),
      orphan_plan_days: normInt(retRaw.orphan_plan_days, 1, 365, base.retention.orphan_plan_days),
      repo_temp_days: normInt(retRaw.repo_temp_days, 1, 365, base.retention.repo_temp_days),
      repo_tracked_warn_days: normInt(
        retRaw.repo_tracked_warn_days,
        1,
        365,
        base.retention.repo_tracked_warn_days,
      ),
      keep_recent_per_workspace: normInt(
        retRaw.keep_recent_per_workspace,
        0,
        100,
        base.retention.keep_recent_per_workspace,
      ),
      purge_after_archive_days: normInt(
        retRaw.purge_after_archive_days,
        1,
        3650,
        base.retention.purge_after_archive_days,
      ),
      repo_tracked_globs: normGlobList(retRaw.repo_tracked_globs, base.retention.repo_tracked_globs),
      repo_temp_globs: normGlobList(retRaw.repo_temp_globs, base.retention.repo_temp_globs),
    },
  };
}

export function normalizeMonitorConfig(raw: unknown, base?: MonitorConfig): MonitorConfig {
  const normalizedBase = base
    ? mergeNormalized(asRecord(base), cloneMonitorConfig(DEFAULT_MONITOR_CONFIG))
    : cloneMonitorConfig(DEFAULT_MONITOR_CONFIG);
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    return normalizedBase;
  }
  return mergeNormalized(raw as Record<string, unknown>, normalizedBase);
}

export function deepMergeMonitorConfig(
  base: MonitorConfig,
  patch: MonitorConfigPatch | null | undefined,
): MonitorConfig {
  if (!patch || typeof patch !== 'object') {
    return normalizeMonitorConfig(base);
  }
  return normalizeMonitorConfig(patch, base);
}

export function mergeMonitorConfigPatches(
  a: MonitorConfigPatch | null | undefined,
  b: MonitorConfigPatch | null | undefined,
): MonitorConfigPatch {
  if (!a) return b ? structuredCloneSafe(b) : {};
  if (!b) return structuredCloneSafe(a);
  const out: MonitorConfigPatch = structuredCloneSafe(a);
  if (b.schema_version !== undefined) out.schema_version = b.schema_version;
  if (b.capsule) {
    out.capsule = {
      ...(out.capsule ?? {}),
      ...b.capsule,
      ...(out.capsule?.hosts || b.capsule.hosts
        ? {hosts: {...(out.capsule?.hosts ?? {}), ...(b.capsule.hosts ?? {})}}
        : {}),
      ...(out.capsule?.hover || b.capsule.hover
        ? {hover: {...(out.capsule?.hover ?? {}), ...(b.capsule.hover ?? {})}}
        : {}),
    };
  }
  if (b.view) out.view = {...(out.view ?? {}), ...b.view};
  if (b.office) out.office = {...(out.office ?? {}), ...b.office};
  if (b.appearance) out.appearance = {...(out.appearance ?? {}), ...b.appearance};
  if (b.integrations) out.integrations = {...(out.integrations ?? {}), ...b.integrations};
  if (b.service) out.service = {...(out.service ?? {}), ...b.service};
  if (b.retention) out.retention = {...(out.retention ?? {}), ...b.retention};
  return out;
}

function structuredCloneSafe<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

export function resolveReducedMotion(
  mode: AppearanceReducedMotion,
  win?: {matchMedia?: (query: string) => {matches: boolean}} | null,
): boolean {
  if (mode === 'always') return true;
  if (mode === 'never') return false;
  const target = win ?? (typeof window !== 'undefined' ? window : null);
  if (target && typeof target.matchMedia === 'function') {
    try {
      return Boolean(target.matchMedia('(prefers-reduced-motion: reduce)').matches);
    } catch {
      return false;
    }
  }
  return false;
}

export function applyAppearanceToDocument(
  doc: Document | null | undefined,
  appearance: AppearanceConfig,
  hostTheme?: 'light' | 'dark' | null,
): void {
  const root = doc?.documentElement;
  if (!root) return;

  if (appearance.theme === 'light' || appearance.theme === 'dark') {
    root.dataset.theme = appearance.theme;
  } else if (hostTheme === 'light' || hostTheme === 'dark') {
    root.dataset.theme = hostTheme;
  }

  root.dataset.density = appearance.density;
  root.dataset.accent = appearance.accent;

  const win = doc?.defaultView ?? (typeof window !== 'undefined' ? window : null);
  const reduced = resolveReducedMotion(appearance.reduced_motion, win);
  root.dataset.reducedMotion = reduced ? 'true' : 'false';
}

function normStringRecord(value: unknown): Record<string, string> | undefined {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined;
  const out: Record<string, string> = {};
  let hasEntry = false;
  for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
    if (typeof v === 'string') {
      out[k] = v;
      hasEntry = true;
    }
  }
  return hasEntry ? out : undefined;
}

export function parseOverlayDiagnostics(raw: unknown): OverlayDiagnostics {
  const obj = asRecord(raw);
  const daemonRaw = asRecord(obj.daemon);
  const rawOwners = Array.isArray(daemonRaw.owners) ? daemonRaw.owners : [];
  const owners: OverlayDaemonOwner[] = [];
  for (const item of rawOwners) {
    const rec = asRecord(item);
    const kind = typeof rec.kind === 'string' ? rec.kind.trim() : '';
    const pid = typeof rec.pid === 'number' && Number.isInteger(rec.pid) ? rec.pid : 0;
    if (!kind || pid <= 0) continue;
    owners.push({
      kind,
      pid,
      ...(typeof rec.registered_at === 'string' && rec.registered_at.trim()
        ? {registered_at: rec.registered_at.trim()}
        : {}),
    });
  }

  const mountedHosts = normFilteredList(daemonRaw.mounted_hosts, SUPPORTED_OVERLAY_HOSTS, []);
  const rawHosts = Array.isArray(obj.hosts) ? obj.hosts : [];
  const hostsById = new Map<OverlayHostId, OverlayHostDiagnostic>();
  for (const item of rawHosts) {
    const rec = asRecord(item);
    const host = normEnum(rec.host, SUPPORTED_OVERLAY_HOSTS, '' as OverlayHostId);
    if (!host) continue;
    const hintCode = typeof rec.hint_code === 'string' && rec.hint_code.trim() ? rec.hint_code.trim() : undefined;
    const hintParams = normStringRecord(rec.hint_params);
    hostsById.set(host, {
      host,
      label: typeof rec.label === 'string' && rec.label.trim() ? rec.label.trim() : OVERLAY_HOST_LABELS[host],
      origin: typeof rec.origin === 'string' && rec.origin.trim() ? rec.origin.trim() : host,
      status: normEnum(rec.status, OVERLAY_HOST_STATUSES, 'not_installed'),
      port: typeof rec.port === 'number' && Number.isInteger(rec.port) ? rec.port : null,
      ws_path: typeof rec.ws_path === 'string' && rec.ws_path.trim() ? rec.ws_path.trim() : null,
      port_file: typeof rec.port_file === 'string' && rec.port_file.trim() ? rec.port_file.trim() : null,
      argv_path: typeof rec.argv_path === 'string' ? rec.argv_path : '',
      mounted: Boolean(rec.mounted),
      authorized: Boolean(rec.authorized),
      hint: typeof rec.hint === 'string' ? rec.hint : '',
      ...(hintCode ? {hint_code: hintCode} : {}),
      ...(hintParams ? {hint_params: hintParams} : {}),
    });
  }

  const hosts: OverlayHostDiagnostic[] = SUPPORTED_OVERLAY_HOSTS.map((host) => {
    const found = hostsById.get(host);
    if (found) return found;
    return {
      host,
      label: OVERLAY_HOST_LABELS[host],
      origin: host.startsWith('antigravity') ? 'antigravity' : host,
      status: 'not_installed',
      port: null,
      ws_path: null,
      port_file: null,
      argv_path: '',
      mounted: mountedHosts.includes(host),
      authorized: false,
      hint: t('overlay.hint.not_installed'),
      hint_code: 'not_installed',
    };
  });

  return {
    capsule_enabled: normBool(obj.capsule_enabled, true),
    admin_port: normInt(obj.admin_port, 1024, 65535, DEFAULT_MONITOR_CONFIG.service.admin_port),
    daemon: {
      running: Boolean(daemonRaw.running),
      pid: typeof daemonRaw.pid === 'number' && Number.isInteger(daemonRaw.pid) ? daemonRaw.pid : null,
      standalone: Boolean(daemonRaw.standalone),
      owners,
      mounted_hosts: mountedHosts,
      updated_at: typeof daemonRaw.updated_at === 'string' && daemonRaw.updated_at.trim()
        ? daemonRaw.updated_at.trim()
        : null,
      lock_path: typeof daemonRaw.lock_path === 'string' ? daemonRaw.lock_path : '',
      status_path: typeof daemonRaw.status_path === 'string' ? daemonRaw.status_path : '',
    },
    hosts,
  };
}

export function parseOverlayAuthorizeResult(raw: unknown, fallbackHost?: OverlayHostId): OverlayAuthorizeResult {
  const rec = asRecord(raw);
  const host = normEnum(
    rec.host,
    SUPPORTED_OVERLAY_HOSTS,
    fallbackHost ?? SUPPORTED_OVERLAY_HOSTS[0],
  );
  const messageCode =
    typeof rec.message_code === 'string' && rec.message_code.trim() ? rec.message_code.trim() : undefined;
  const messageParams = normStringRecord(rec.message_params);
  return {
    ok: typeof rec.ok === 'boolean' ? rec.ok : true,
    host,
    argv_path: typeof rec.argv_path === 'string' ? rec.argv_path : undefined,
    patched: typeof rec.patched === 'boolean' ? rec.patched : undefined,
    already_configured: typeof rec.already_configured === 'boolean' ? rec.already_configured : undefined,
    requires_restart: typeof rec.requires_restart === 'boolean' ? rec.requires_restart : undefined,
    message: typeof rec.message === 'string' && rec.message.trim() ? rec.message.trim() : undefined,
    ...(messageCode ? {message_code: messageCode} : {}),
    ...(messageParams ? {message_params: messageParams} : {}),
  };
}

export function parseMonitorFocusDirective(raw: unknown): MonitorFocusDirective | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const obj = raw as Record<string, unknown>;
  const target = obj.focus && typeof obj.focus === 'object' && !Array.isArray(obj.focus)
    ? (obj.focus as Record<string, unknown>)
    : obj;

  if (obj.focus === null) {
    const desktopWs =
      obj.desktop_workspace_context &&
      typeof obj.desktop_workspace_context === 'object' &&
      !Array.isArray(obj.desktop_workspace_context)
        ? (obj.desktop_workspace_context as Record<string, unknown>)
        : null;
    if (!desktopWs) return null;
    const origin =
      typeof obj.origin === 'string' && obj.origin.trim() ? obj.origin.trim() : 'antigravity';
    const ts =
      typeof obj.desktop_context_ts === 'number' && Number.isFinite(obj.desktop_context_ts)
        ? obj.desktop_context_ts
        : 0;
    return {
      origin,
      run_id: null,
      task_id: null,
      open_settings: false,
      ts,
      workspace_context: desktopWs,
      passive: true,
    };
  }

  const hasFields =
    'run_id' in target ||
    'task_id' in target ||
    'tab' in target ||
    'open_settings' in target ||
    'workspace_context' in target ||
    'ts' in target;
  if (!hasFields) return null;

  const runId = typeof target.run_id === 'string' && target.run_id.trim() ? target.run_id.trim() : null;
  const taskId = typeof target.task_id === 'string' && target.task_id.trim() ? target.task_id.trim() : null;
  const tab = normalizeViewTab(target.tab);
  const openSettings = Boolean(target.open_settings);
  const ts = typeof target.ts === 'number' && Number.isFinite(target.ts) ? target.ts : 0;
  const wsCtx =
    target.workspace_context && typeof target.workspace_context === 'object' && !Array.isArray(target.workspace_context)
      ? (target.workspace_context as Record<string, unknown>)
      : null;
  const origin =
    typeof target.origin === 'string' && target.origin.trim()
      ? target.origin.trim()
      : typeof obj.origin === 'string' && obj.origin.trim()
        ? obj.origin.trim()
        : '';

  if (!runId && !taskId && !tab && !openSettings && !wsCtx && ts === 0) return null;

  const result: MonitorFocusDirective = {
    origin,
    run_id: runId,
    task_id: taskId,
    open_settings: openSettings,
    ts,
  };
  if (tab) {
    result.tab = tab;
  }
  if (wsCtx) {
    result.workspace_context = wsCtx;
  }
  return result;
}
