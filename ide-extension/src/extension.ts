import os from 'node:os';
import path from 'node:path';
import * as vscode from 'vscode';

import {detectHostOrigin, expandHomePath, PythonBridgeClient} from './bridgeClient.ts';
import {resolveExtLocale, setExtLocale} from './i18n/index.ts';
import {MonitorPanelController} from './panel.ts';
import {formatStatusBarState, StatusBarController, type StatusSummary} from './statusBar.ts';
import {parseMonitorUri, shouldHideStatusBarForOverlay} from './uriHandler.ts';
import {RunsDirectoryWatcher} from './watcher.ts';

const DEFAULT_REPO = '~/.castrun/runtime/current';

interface Settings {
  repoPath: string;
  pythonPath: string;
  homeDir: string;
  origin: string;
  openFileColumn: 'beside' | 'active';
  autoOpenOnNewRun: boolean;
}

let bridge: PythonBridgeClient | null = null;
let statusBar: StatusBarController | null = null;
let panel: MonitorPanelController | null = null;
let watcher: RunsDirectoryWatcher | null = null;
let effectiveOrigin = '';
let cachedOpenFileColumn: 'beside' | 'active' | null = null;
let refreshQueue: Promise<void> = Promise.resolve();
let sawBaseline = false;
const knownActive = new Set<string>();
let stopping: Promise<void> | null = null;

function readGlobalStringSetting(
  config: vscode.WorkspaceConfiguration,
  key: string,
  fallback: string,
): string {
  const inspected = config.inspect<string>(key);
  const globalVal = typeof inspected?.globalValue === 'string' ? inspected.globalValue.trim() : '';
  return globalVal || fallback;
}

function readSettings(): Settings {
  const config = vscode.workspace.getConfiguration('castrun');
  const column = config.get<string>('openFileColumn', 'beside');
  return {
    // Only trust application/global user settings for executable & runtime paths,
    // never workspace-controlled .vscode/settings.json values.
    repoPath: readGlobalStringSetting(config, 'repoPath', DEFAULT_REPO),
    pythonPath: readGlobalStringSetting(config, 'pythonPath', ''),
    homeDir: readGlobalStringSetting(config, 'homeDir', ''),
    origin: config.get<string>('origin', '') || '',
    openFileColumn: column === 'active' ? 'active' : 'beside',
    autoOpenOnNewRun: config.get<boolean>('autoOpenOnNewRun', false) === true,
  };
}

function resolveEffectiveOrigin(settings: Settings): string {
  return detectHostOrigin(vscode.env.appName, vscode.env.uriScheme, settings.origin);
}

function runsDirectory(homeDir: string, origin: string): string {
  const home = expandHomePath(homeDir) || path.join(os.homedir(), '.castrun');
  return path.join(home, 'runs', origin);
}

function replaceBridge(settings: Settings, origin: string): void {
  const previous = bridge;
  bridge = new PythonBridgeClient({
    repoPath: settings.repoPath,
    pythonPath: settings.pythonPath,
    homeDir: settings.homeDir,
    origin,
  });
  void previous?.dispose();
}

function replaceWatcher(homeDir: string, origin: string): void {
  watcher?.dispose();
  watcher = new RunsDirectoryWatcher({
    runsDir: runsDirectory(homeDir, origin),
    onChange: () => scheduleRefresh(),
  });
}

function scheduleRefresh(): void {
  refreshQueue = refreshQueue.then(() => refreshOnce()).catch(() => undefined);
}

function noteActive(ids: string[]): boolean {
  if (!sawBaseline) {
    sawBaseline = true;
    for (const id of ids) knownActive.add(id);
    return false;
  }
  let hasNew = false;
  for (const id of ids) {
    if (!knownActive.has(id)) hasNew = true;
  }
  knownActive.clear();
  for (const id of ids) knownActive.add(id);
  return hasNew;
}

function extractConfigLanguage(config: unknown): string | undefined {
  if (!config || typeof config !== 'object') return undefined;
  const appearance = (config as {appearance?: unknown}).appearance;
  if (!appearance || typeof appearance !== 'object') return undefined;
  const language = (appearance as {language?: unknown}).language;
  return typeof language === 'string' ? language : undefined;
}

async function refreshOnce(): Promise<void> {
  const current = bridge;
  const bar = statusBar;
  if (!current || !bar) return;
  try {
    const summary = await current.request<StatusSummary>('status_summary', {limit: 30});
    if (bridge !== current) return;
    const cfgSummary = summary.monitor_config_summary;
    setExtLocale(resolveExtLocale(cfgSummary?.language, vscode.env.language));
    if (cfgSummary?.open_file_column === 'active' || cfgSummary?.open_file_column === 'beside') {
      cachedOpenFileColumn = cfgSummary.open_file_column;
    } else {
      cachedOpenFileColumn = null;
    }
    const view = formatStatusBarState(summary);
    bar.apply(view);
    bar.setHiddenByOverlay(
      shouldHideStatusBarForOverlay({
        hideWhenMounted: cfgSummary?.hide_ide_statusbar_when_mounted === true,
        origin: effectiveOrigin,
        mountedHosts: summary.overlay_mounted_hosts,
      }),
    );
    watcher?.setActive(view.isActive);
    const ids = (summary.active_runs ?? [])
      .map((run) => run.run_id ?? '')
      .filter((id) => id.length > 0);
    const autoOpenOnNewRun = typeof cfgSummary?.auto_open_on_new_run === 'boolean'
      ? cfgSummary.auto_open_on_new_run
      : readSettings().autoOpenOnNewRun;
    if (noteActive(ids) && autoOpenOnNewRun) {
      await panel?.openMonitor(false);
    }
    if (panel?.isVisible()) panel.postHostCommand({type: 'refresh'});
  } catch (err) {
    if (bridge !== current) return;
    const message = err instanceof Error ? err.message : String(err);
    bar.apply(formatStatusBarState({error: message}));
    watcher?.setActive(false);
  }
}

export function activate(context: vscode.ExtensionContext): void {
  stopping = null;
  setExtLocale(resolveExtLocale('auto', vscode.env.language));
  const settings = readSettings();
  effectiveOrigin = resolveEffectiveOrigin(settings);
  try {
    panel = new MonitorPanelController({
      vscode,
      context,
      getBridge: () => {
        if (!bridge) throw new Error('bridge disposed');
        return bridge;
      },
      getOpenFileColumn: () => cachedOpenFileColumn ?? readSettings().openFileColumn,
      onConfigPatched: (config) => {
        const lang = extractConfigLanguage(config);
        if (lang !== undefined) {
          setExtLocale(resolveExtLocale(lang, vscode.env.language));
        }
        scheduleRefresh();
      },
    });
    replaceBridge(settings, effectiveOrigin);
    statusBar = new StatusBarController(vscode);
    replaceWatcher(settings.homeDir, effectiveOrigin);

    context.subscriptions.push(
      vscode.commands.registerCommand('castrun.openMonitor', () => panel?.openMonitor(false)),
      vscode.commands.registerCommand('castrun.openMonitorBeside', () => panel?.openMonitor(true)),
      vscode.commands.registerCommand('castrun.openSettings', async () => {
        await panel?.openMonitor(false);
        panel?.postHostCommand({type: 'openSettings'});
      }),
      vscode.window.registerUriHandler({
        handleUri: async (uri) => {
          const parsed = parseMonitorUri(uri);
          if (!parsed) return;
          await panel?.openMonitor(false);
          if (parsed.runId || parsed.tab) {
            panel?.postHostCommand({
              type: 'focusRun',
              ...(parsed.runId ? {runId: parsed.runId} : {}),
              ...(parsed.taskId ? {taskId: parsed.taskId} : {}),
              ...(parsed.tab ? {tab: parsed.tab} : {}),
            });
          }
          if (parsed.openSettings) {
            panel?.postHostCommand({type: 'openSettings'});
          }
        },
      }),
      vscode.workspace.onDidChangeConfiguration((event) => {
        const homeChanged = event.affectsConfiguration('castrun.homeDir');
        const originChanged = event.affectsConfiguration('castrun.origin');
        const bridgeChanged = event.affectsConfiguration('castrun.repoPath')
          || event.affectsConfiguration('castrun.pythonPath')
          || homeChanged
          || originChanged;
        if (!bridgeChanged) return;
        const next = readSettings();
        effectiveOrigin = resolveEffectiveOrigin(next);
        replaceBridge(next, effectiveOrigin);
        if (homeChanged || originChanged) replaceWatcher(next.homeDir, effectiveOrigin);
        scheduleRefresh();
      }),
      {dispose: () => { void deactivate(); }},
    );

    statusBar.show();
    scheduleRefresh();
  } catch (err) {
    void deactivate();
    throw err;
  }
}

export function deactivate(): Promise<void> {
  if (!stopping) stopping = stopAll();
  return stopping;
}

async function stopAll(): Promise<void> {
  watcher?.dispose();
  watcher = null;
  statusBar?.dispose();
  statusBar = null;
  panel?.detach();
  panel = null;
  cachedOpenFileColumn = null;
  const current = bridge;
  bridge = null;
  await current?.dispose();
}
