import {randomBytes} from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';

import type {PythonBridgeClient} from './bridgeClient.ts';
import {getExtLocale, t} from './i18n/index.ts';
import type {MonitorTab} from './uriHandler.ts';

type VsCodeApi = typeof import('vscode');
type WebviewPanel = import('vscode').WebviewPanel;

const VIEW_TYPE = 'castrun.monitor';
const CONFIG_MUTATING_RPC_METHODS = new Set([
  'app_update_monitor_config',
  'app_reset_monitor_config',
]);

// Keep exact DOM/SVG parity with ui/src/loading.ts#renderBootSplashHtml('')
// (pure static HTML + SVG, zero inline script/style/event attributes for strict CSP).
const BOOT_SPLASH_HTML = `<div id="castrun-boot-splash" class="castrun-boot-splash" role="status" aria-live="polite" aria-busy="true">
  <div class="cr-splash-card">
    <div class="cr-splash-mark"><svg class="cr-pixel-mark" width="52" height="52" viewBox="0 0 16 16" shape-rendering="crispEdges" role="img" aria-label="CastRun">
  <g class="cr-splash-frame">
    <rect x="1" y="0" width="14" height="16" fill="#1B263B"/>
    <rect x="0" y="1" width="16" height="14" fill="#1B263B"/>
    <rect x="1" y="0" width="14" height="1" fill="#364B6E"/>
    <rect x="0" y="1" width="1" height="14" fill="#364B6E"/>
    <rect x="1" y="0" width="3" height="1" fill="#4F6991"/>
    <rect x="0" y="1" width="2" height="1" fill="#4F6991"/>
    <rect x="0" y="2" width="1" height="2" fill="#4F6991"/>
    <rect x="1" y="1" width="14" height="14" fill="#101726"/>
    <rect x="1" y="1" width="1" height="1" fill="#4F6991"/>
    <rect x="14" y="14" width="1" height="1" fill="#1B263B"/>
    <rect x="2" y="3" width="1" height="1" fill="#23324D"/>
    <rect x="13" y="3" width="1" height="1" fill="#23324D"/>
  </g>
  <g class="cr-splash-core">
    <rect x="6" y="3" width="4" height="3" fill="#F59E0B"/>
    <rect x="7" y="5" width="3" height="1" fill="#D97706"/>
    <rect x="9" y="4" width="1" height="1" fill="#D97706"/>
    <rect x="9" y="5" width="1" height="1" fill="#9A3412"/>
    <rect x="6" y="3" width="3" height="1" fill="#FDE047"/>
    <rect x="6" y="4" width="2" height="1" fill="#FDE047"/>
    <rect x="7" y="3" width="1" height="2" fill="#FFFBEB"/>
  </g>
  <g class="cr-splash-bus">
    <rect x="3" y="7" width="10" height="1" fill="#64748B"/>
    <rect x="8" y="6" width="1" height="1" fill="#475569"/>
    <rect x="4" y="8" width="1" height="2" fill="#475569"/>
    <rect x="8" y="8" width="1" height="2" fill="#475569"/>
    <rect x="12" y="8" width="1" height="2" fill="#475569"/>
    <rect x="3" y="9" width="1" height="1" fill="#64748B"/>
    <rect x="7" y="9" width="1" height="1" fill="#64748B"/>
    <rect x="11" y="9" width="1" height="1" fill="#64748B"/>
    <rect x="3" y="7" width="1" height="2" fill="#CBD5E1"/>
    <rect x="7" y="8" width="1" height="1" fill="#CBD5E1"/>
    <rect x="11" y="7" width="1" height="2" fill="#CBD5E1"/>
    <rect x="7" y="6" width="1" height="2" fill="#F8FAFC"/>
  </g>
  <g class="cr-splash-node cr-splash-node-1">
    <rect x="3" y="10" width="2" height="2" fill="#38BDF8"/>
    <rect x="3" y="10" width="1" height="1" fill="#BAE6FD"/>
    <rect x="4" y="11" width="1" height="1" fill="#0284C7"/>
  </g>
  <g class="cr-splash-node cr-splash-node-2">
    <rect x="7" y="10" width="2" height="2" fill="#34D399"/>
    <rect x="7" y="10" width="1" height="1" fill="#A7F3D0"/>
    <rect x="8" y="11" width="1" height="1" fill="#059669"/>
  </g>
  <g class="cr-splash-node cr-splash-node-3">
    <rect x="11" y="10" width="2" height="2" fill="#A78BFA"/>
    <rect x="11" y="10" width="1" height="1" fill="#DDD6FE"/>
    <rect x="12" y="11" width="1" height="1" fill="#7C3AED"/>
  </g>
</svg></div>
    <div class="cr-splash-title">CastRun</div>
    <div class="cr-splash-stage" data-splash-stage></div>
    <div class="cr-splash-error" data-splash-error hidden>
      <div class="cr-splash-error-title" data-splash-error-title></div>
      <div class="cr-splash-error-msg" data-splash-error-msg></div>
      <button class="btn btn-primary cr-splash-retry-btn" type="button" data-splash-retry></button>
    </div>
  </div>
</div>`;

export interface WorkspaceContextInfo {
  workspaceFile: string | null;
  workspaceFolders: string[];
  label: string | null;
}

export type MonitorHostCommand =
  | {type: 'focusRun'; runId?: string; taskId?: string; tab?: MonitorTab}
  | {type: 'openSettings'}
  | {type: 'refresh'}
  | {type: 'hostLocale'; locale: string}
  | {type: 'workspaceContext'; context: WorkspaceContextInfo};

export function collectWorkspaceContext(workspace: VsCodeApi['workspace']): WorkspaceContextInfo {
  const rawWsFile = workspace.workspaceFile;
  const workspaceFile =
    rawWsFile && (!rawWsFile.scheme || rawWsFile.scheme === 'file')
      ? (rawWsFile.fsPath ?? null)
      : null;
  const workspaceFolders = (workspace.workspaceFolders ?? [])
    .map((folder) => (!folder.uri.scheme || folder.uri.scheme === 'file' ? folder.uri.fsPath : ''))
    .filter((folderPath): folderPath is string => Boolean(folderPath));

  let label: string | null = null;
  if (workspaceFile) {
    const base = path.basename(workspaceFile);
    label = base.endsWith('.code-workspace')
      ? (base.slice(0, -'.code-workspace'.length) || base)
      : base;
  } else if (workspaceFolders.length === 1) {
    label = path.basename(workspaceFolders[0]) || workspaceFolders[0];
  } else if (workspaceFolders.length > 1) {
    const first = path.basename(workspaceFolders[0]) || workspaceFolders[0];
    label = `${first} (+${workspaceFolders.length - 1})`;
  }

  return {workspaceFile, workspaceFolders, label};
}

export function validateOpenFilePath(absPath: string): {ok: boolean; message?: string; path?: string} {
  const resolved = path.resolve(absPath);
  try {
    const stat = fs.statSync(resolved);
    if (!stat.isFile()) {
      return {ok: false, message: t('panel.openFile.notAFile', {path: resolved})};
    }
    return {ok: true, path: resolved};
  } catch {
    return {
      ok: false,
      message: t('panel.openFile.notFound', {path: resolved}),
    };
  }
}

export interface MonitorPanelOptions {
  vscode: VsCodeApi;
  context: import('vscode').ExtensionContext;
  getBridge: () => PythonBridgeClient;
  getOpenFileColumn: () => 'beside' | 'active';
  onConfigPatched?: (config: unknown) => void;
}

export class MonitorPanelController {
  private panel: WebviewPanel | null = null;
  private webviewReady = false;
  private pendingCommands: MonitorHostCommand[] = [];
  private readonly vscode: VsCodeApi;

  private readonly options: MonitorPanelOptions;

  constructor(options: MonitorPanelOptions) {
    this.options = options;
    this.vscode = options.vscode;
    options.context.subscriptions.push(
      options.vscode.window.registerWebviewPanelSerializer(VIEW_TYPE, {
        deserializeWebviewPanel: async (panel) => {
          this.adopt(panel);
        },
      }),
    );
    if (typeof options.vscode.workspace.onDidChangeWorkspaceFolders === 'function') {
      options.context.subscriptions.push(
        options.vscode.workspace.onDidChangeWorkspaceFolders(() => {
          if (this.panel) this.postWorkspaceContext();
        }),
      );
    }
  }

  isVisible(): boolean {
    return Boolean(this.panel?.visible);
  }

  async openMonitor(beside: boolean, preserveFocus = false): Promise<void> {
    const vscode = this.vscode;
    if (this.panel) {
      const column = beside ? vscode.ViewColumn.Beside : this.panel.viewColumn;
      this.panel.reveal(column, preserveFocus);
      return;
    }
    const panel = vscode.window.createWebviewPanel(
      VIEW_TYPE,
      'CastRun',
      beside ? vscode.ViewColumn.Beside : vscode.ViewColumn.Active,
      {
        enableScripts: true,
        retainContextWhenHidden: true,
        localResourceRoots: [vscode.Uri.joinPath(this.options.context.extensionUri, 'media')],
      },
    );
    this.adopt(panel);
    if (preserveFocus) panel.reveal(panel.viewColumn, true);
  }

  postHostCommand(command: MonitorHostCommand): void {
    if (!this.panel || !this.webviewReady) {
      if (command.type === 'focusRun' || command.type === 'openSettings') {
        this.pendingCommands.push(command);
      }
      return;
    }
    this.panel.webview.postMessage({type: 'hostCommand', command});
  }

  postWorkspaceContext(): void {
    this.postHostCommand({
      type: 'workspaceContext',
      context: collectWorkspaceContext(this.vscode.workspace),
    });
  }

  detach(): void {
    this.panel = null;
    this.webviewReady = false;
    this.pendingCommands = [];
  }

  private adopt(panel: WebviewPanel): void {
    this.panel = panel;
    this.webviewReady = false;
    const media = this.vscode.Uri.joinPath(this.options.context.extensionUri, 'media');
    panel.iconPath = this.vscode.Uri.joinPath(media, 'icon.svg');
    panel.webview.options = {
      enableScripts: true,
      localResourceRoots: [media],
    };
    panel.webview.html = this.renderHtml(panel);
    const messages = panel.webview.onDidReceiveMessage((msg: unknown) => {
      void this.onMessage(panel, msg);
    });
    panel.onDidDispose(() => {
      messages.dispose();
      if (this.panel === panel) {
        this.panel = null;
        this.webviewReady = false;
        this.pendingCommands = [];
      }
    });
  }

  private renderHtml(panel: WebviewPanel): string {
    const webview = panel.webview;
    const media = this.vscode.Uri.joinPath(this.options.context.extensionUri, 'media');
    const cssUri = webview.asWebviewUri(this.vscode.Uri.joinPath(media, 'monitor.css'));
    const jsUri = webview.asWebviewUri(this.vscode.Uri.joinPath(media, 'monitor.js'));
    const mermaidUri = webview.asWebviewUri(this.vscode.Uri.joinPath(media, 'mermaid.js'));
    const katexUri = webview.asWebviewUri(this.vscode.Uri.joinPath(media, 'katex.js'));
    const nonce = randomBytes(16).toString('hex');
    const rawExtVersion = (
      this.options.context.extension?.packageJSON as {version?: unknown} | undefined
    )?.version;
    const extVersion = typeof rawExtVersion === 'string' ? rawExtVersion.trim() : '';
    const safeVersion = extVersion
      .replace(/&/g, '&amp;')
      .replace(/"/g, '&quot;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;');
    const csp = `default-src 'none'; style-src ${webview.cspSource} 'unsafe-inline'; script-src 'nonce-${nonce}'; img-src ${webview.cspSource} data:;`;
    return `<!DOCTYPE html>
<html lang="${getExtLocale()}">
<head>
  <meta charset="utf-8" />
  <meta name="color-scheme" content="light dark" />
  <meta http-equiv="Content-Security-Policy" content="${csp}" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>CastRun</title>
  <link rel="stylesheet" href="${cssUri}" />
</head>
<body>
  <div id="root">${BOOT_SPLASH_HTML}</div>
  <script defer nonce="${nonce}" data-mermaid-uri="${mermaidUri}" data-katex-uri="${katexUri}" data-extension-version="${safeVersion}" src="${jsUri}"></script>
</body>
</html>`;
  }

  private async onMessage(panel: WebviewPanel, raw: unknown): Promise<void> {
    if (!raw || typeof raw !== 'object') return;
    const msg = raw as {
      type?: string;
      id?: number;
      method?: string;
      params?: Record<string, unknown>;
      path?: string;
      text?: string;
      url?: string;
    };
    try {
      if (msg.type === 'ready') {
        if (this.panel !== panel) return;
        this.webviewReady = true;
        this.postHostCommand({type: 'hostLocale', locale: this.vscode.env?.language || ''});
        this.postWorkspaceContext();
        this.postHostCommand({type: 'refresh'});
        const queued = this.pendingCommands.splice(0);
        for (const command of queued) {
          this.postHostCommand(command);
        }
        return;
      }
      if (msg.type === 'rpc' && typeof msg.id === 'number') {
        const method = String(msg.method ?? '');
        const data = await this.options.getBridge().request(method, msg.params ?? {});
        if (CONFIG_MUTATING_RPC_METHODS.has(method)) {
          this.options.onConfigPatched?.(data);
        }
        await panel.webview.postMessage({type: 'rpcResult', id: msg.id, ok: true, data});
        return;
      }
      if (msg.type === 'openFile' && typeof msg.id === 'number') {
        await this.openFile(panel, msg.id, String(msg.path ?? ''));
        return;
      }
      if (msg.type === 'copyHandoff' && typeof msg.id === 'number') {
        const copyMessage = t('panel.copyHandoff.copied');
        await this.vscode.env.clipboard.writeText(String(msg.text ?? ''));
        void this.vscode.window.showInformationMessage(copyMessage);
        await panel.webview.postMessage({type: 'actionResult', id: msg.id, ok: true, message: copyMessage});
        return;
      }
      if (msg.type === 'copyText' && typeof msg.id === 'number') {
        await this.vscode.env.clipboard.writeText(String(msg.text ?? ''));
        await panel.webview.postMessage({type: 'actionResult', id: msg.id, ok: true});
        return;
      }
      if (msg.type === 'openExternal' && typeof msg.id === 'number') {
        const url = String(msg.url ?? '').trim();
        if (!/^https?:\/\//i.test(url)) {
          await panel.webview.postMessage({
            type: 'actionResult',
            id: msg.id,
            ok: false,
            message: t('panel.openExternal.unsupportedProtocol', {url}),
          });
          return;
        }
        const opened = await this.vscode.env.openExternal(this.vscode.Uri.parse(url));
        await panel.webview.postMessage({
          type: 'actionResult',
          id: msg.id,
          ok: Boolean(opened),
          message: opened ? undefined : t('panel.openExternal.failed', {url}),
        });
      }
    } catch (err) {
      if (typeof msg.id !== 'number') return;
      const message = err instanceof Error ? err.message : String(err);
      if (msg.type === 'rpc') {
        await panel.webview.postMessage({type: 'rpcResult', id: msg.id, ok: false, error: message});
        return;
      }
      await panel.webview.postMessage({type: 'actionResult', id: msg.id, ok: false, message});
    }
  }

  private async openFile(panel: WebviewPanel, id: number, filePath: string): Promise<void> {
    const checked = validateOpenFilePath(filePath);
    if (!checked.ok || !checked.path) {
      await panel.webview.postMessage({
        type: 'actionResult',
        id,
        ok: false,
        message: checked.message,
      });
      return;
    }
    const column = this.options.getOpenFileColumn() === 'active'
      ? this.vscode.ViewColumn.Active
      : this.vscode.ViewColumn.Beside;
    const document = await this.vscode.workspace.openTextDocument(this.vscode.Uri.file(checked.path));
    await this.vscode.window.showTextDocument(document, {
      viewColumn: column,
      preview: true,
      preserveFocus: false,
    });
    await panel.webview.postMessage({type: 'actionResult', id, ok: true});
  }
}
