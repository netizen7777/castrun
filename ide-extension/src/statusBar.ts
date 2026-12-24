import {
  type ExtLocale,
  getExtLocale,
  normalizeExtLocale,
  setExtLocale,
  t,
} from './i18n/index.ts';

type VsCodeApi = typeof import('vscode');

export interface StatusRunSummary {
  run_id?: string;
  run_name: string;
  status: string;
  completed_count: number;
  task_count: number;
}

export interface MonitorConfigSummary {
  hide_ide_statusbar_when_mounted?: boolean;
  auto_open_on_new_run?: boolean;
  open_file_column?: 'beside' | 'active' | string;
  capsule_enabled?: boolean;
  language?: 'auto' | 'zh-CN' | 'en' | string;
}

export interface StatusSummary {
  origin?: string;
  active_count: number;
  total_runs?: number;
  active_runs?: StatusRunSummary[];
  latest_run?: {run_name?: string; status?: string} | null;
  monitor_config_summary?: MonitorConfigSummary;
  overlay_mounted_hosts?: string[];
}

function withLocale<T>(locale: ExtLocale, fn: () => T): T {
  const prev = getExtLocale();
  if (prev === locale) return fn();
  setExtLocale(locale);
  try {
    return fn();
  } finally {
    setExtLocale(prev);
  }
}

function resolveStatusBarLocale(
  summary: StatusSummary | {error: string},
  explicitLocale?: ExtLocale,
): ExtLocale {
  if (explicitLocale) {
    return normalizeExtLocale(explicitLocale) ?? getExtLocale();
  }
  if (!('error' in summary)) {
    const cfgLang = summary.monitor_config_summary?.language;
    if (typeof cfgLang === 'string' && cfgLang.trim().toLowerCase() !== 'auto') {
      const normalized = normalizeExtLocale(cfgLang);
      if (normalized) return normalized;
    }
  }
  return getExtLocale();
}

function formatOriginTag(origin?: string): string {
  const normalized = origin?.trim().toLowerCase() ?? '';
  if (!normalized) return '';
  if (normalized === 'antigravity') return '[Antigravity]';
  if (normalized === 'cursor') return '[Cursor]';
  if (normalized === 'codebuddy') return '[CodeBuddy]';
  if (normalized === 'unknown') return t('statusBar.origin.unknown');
  return `[${origin!.trim()}]`;
}

export interface StatusBarModel {
  text: string;
  tooltip: string;
  isActive: boolean;
}

export function formatStatusBarState(
  summary: StatusSummary | {error: string},
  locale?: ExtLocale,
): StatusBarModel {
  const targetLocale = resolveStatusBarLocale(summary, locale);
  return withLocale(targetLocale, () => {
    if ('error' in summary) {
      return {
        text: '$(warning) CastRun',
        tooltip: t('statusBar.error.checkSettings', {error: summary.error}),
        isActive: false,
      };
    }
    const originTag = formatOriginTag(summary.origin);
    if (summary.active_count > 0) {
      const lines = (summary.active_runs ?? []).map((run) =>
        t('statusBar.active.runLine', {
          runName: run.run_name,
          status: run.status,
          completedCount: run.completed_count,
          taskCount: run.task_count,
        }),
      );
      if (originTag) lines.unshift(originTag);
      lines.push(t('statusBar.active.clickToView'));
      return {
        text: `$(sync~spin) CastRun · ${summary.active_count}`,
        tooltip: lines.join('\n'),
        isActive: true,
      };
    }
    const latest = summary.latest_run;
    const baseTooltip = latest?.run_name
      ? t('statusBar.idle.latest', {
          runName: latest.run_name,
          status: latest.status ?? '',
        })
      : t('statusBar.idle.empty');
    const tooltip = originTag ? `${originTag} ${baseTooltip}` : baseTooltip;
    return {
      text: '$(pulse) CastRun',
      tooltip,
      isActive: false,
    };
  });
}

export class StatusBarController {
  private item: import('vscode').StatusBarItem | null = null;
  private disposed = false;
  private hiddenByOverlay = false;

  private readonly vscode: VsCodeApi;

  constructor(vscode: VsCodeApi) {
    this.vscode = vscode;
  }

  private ensureItem(): import('vscode').StatusBarItem {
    if (!this.item) {
      this.item = this.vscode.window.createStatusBarItem(this.vscode.StatusBarAlignment.Right, 100);
      this.item.command = 'castrun.openMonitor';
      this.item.text = '$(pulse) CastRun';
      this.item.tooltip = t('statusBar.idle.empty');
    }
    return this.item;
  }

  show(): void {
    if (this.disposed) return;
    const item = this.ensureItem();
    if (!this.hiddenByOverlay) item.show();
  }

  hide(): void {
    if (this.disposed) return;
    this.item?.hide();
  }

  setHiddenByOverlay(hidden: boolean): void {
    if (this.disposed) return;
    const next = Boolean(hidden);
    if (this.hiddenByOverlay === next) return;
    this.hiddenByOverlay = next;
    if (next) {
      this.hide();
    } else {
      this.show();
    }
  }

  apply(state: StatusBarModel): void {
    if (this.disposed) return;
    const item = this.ensureItem();
    item.text = state.text;
    item.tooltip = state.tooltip;
    item.backgroundColor = state.isActive
      ? new this.vscode.ThemeColor('statusBarItem.warningBackground')
      : undefined;
    if (!this.hiddenByOverlay) item.show();
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.item?.dispose();
    this.item = null;
  }
}
