export type MonitorTab = 'timeline' | 'diff' | 'logs';

export interface ParsedMonitorUri {
  action: 'open';
  runId?: string;
  taskId?: string;
  tab?: MonitorTab;
  openSettings: boolean;
}

export interface MonitorUriLike {
  path?: string;
  query?: string;
}

export interface StatusBarOverlayCheck {
  hideWhenMounted: boolean;
  origin?: string;
  mountedHosts?: readonly string[];
}

const TRUTHY_FLAGS = new Set(['1', 'true', 'yes']);
const VALID_TABS = new Set<MonitorTab>(['timeline', 'diff', 'logs']);

function normalizePath(rawPath: string | undefined): string {
  const trimmed = (rawPath ?? '').trim().toLowerCase();
  const stripped = trimmed.replace(/^\/+|\/+$/g, '');
  return stripped;
}

function resolveExpectedOverlayHosts(origin: string | undefined): readonly string[] {
  const normalized = (origin ?? '').trim().toLowerCase();
  if (normalized === 'antigravity') return ['antigravity_desktop', 'antigravity_ide'];
  if (normalized === 'cursor') return ['cursor'];
  if (normalized === 'codebuddy') return ['codebuddy'];
  if (normalized === 'vscode' || normalized === 'unknown') return ['vscode'];
  return [];
}

export function parseMonitorUri(uri: MonitorUriLike): ParsedMonitorUri | null {
  if (!uri || typeof uri !== 'object') return null;
  if (normalizePath(uri.path) !== 'open') return null;

  const rawQuery = (uri.query ?? '').replace(/^\?/, '');
  const params = new URLSearchParams(rawQuery);
  const runId = (params.get('run') ?? '').trim();
  const taskId = (params.get('task') ?? '').trim();
  const tabVal = (params.get('tab') ?? '').trim().toLowerCase();
  const settingsRaw = (params.get('settings') ?? '').trim().toLowerCase();

  const parsed: ParsedMonitorUri = {
    action: 'open',
    openSettings: TRUTHY_FLAGS.has(settingsRaw),
  };
  if (runId) parsed.runId = runId;
  if (taskId) parsed.taskId = taskId;
  if (VALID_TABS.has(tabVal as MonitorTab)) parsed.tab = tabVal as MonitorTab;
  return parsed;
}

export function shouldHideStatusBarForOverlay(input: StatusBarOverlayCheck): boolean {
  if (!input || input.hideWhenMounted !== true) return false;
  const mountedHosts = input.mountedHosts;
  if (!Array.isArray(mountedHosts) || mountedHosts.length === 0) return false;
  const expected = resolveExpectedOverlayHosts(input.origin);
  if (expected.length === 0) return false;
  const mountedSet = new Set(
    mountedHosts
      .filter((host): host is string => typeof host === 'string')
      .map((host) => host.trim().toLowerCase()),
  );
  return expected.some((host) => mountedSet.has(host));
}
