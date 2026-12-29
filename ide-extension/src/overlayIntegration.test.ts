import assert from 'node:assert/strict';
import {beforeEach, describe, it} from 'node:test';

import type {PythonBridgeClient} from './bridgeClient.ts';
import {setExtLocale} from './i18n/index.ts';
import {MonitorPanelController} from './panel.ts';
import {StatusBarController} from './statusBar.ts';
import {parseMonitorUri, shouldHideStatusBarForOverlay} from './uriHandler.ts';

function createFakeStatusBarVsCode() {
  let showCalls = 0;
  let hideCalls = 0;
  let disposeCalls = 0;
  const item = {
    text: '',
    tooltip: '',
    command: '',
    backgroundColor: undefined as {id: string} | undefined,
    show() {
      showCalls += 1;
    },
    hide() {
      hideCalls += 1;
    },
    dispose() {
      disposeCalls += 1;
    },
  };
  class ThemeColor {
    id: string;
    constructor(id: string) {
      this.id = id;
    }
  }
  const vscode = {
    StatusBarAlignment: {Right: 2},
    ThemeColor,
    window: {
      createStatusBarItem: () => item,
    },
  } as unknown as typeof import('vscode');

  return {
    vscode,
    item,
    counts: () => ({showCalls, hideCalls, disposeCalls}),
  };
}

function createFakePanelVsCode(options?: {language?: string; extensionVersion?: string}) {
  let messageHandler: ((msg: unknown) => void) | null = null;
  let disposeHandler: (() => void) | null = null;
  const posted: Array<Record<string, unknown>> = [];
  const createdPanels: Array<{webview: {html: string}}> = [];

  const createPanel = () => {
    const webview = {
      cspSource: 'vscode-webview:',
      options: {},
      html: '',
      asWebviewUri: (uri: {path: string}) => uri,
      onDidReceiveMessage: (cb: (msg: unknown) => void) => {
        messageHandler = cb;
        return {dispose: () => { messageHandler = null; }};
      },
      postMessage: async (msg: Record<string, unknown>) => {
        posted.push(msg);
        return true;
      },
    };
    const panel = {
      visible: true,
      viewColumn: 1,
      iconPath: undefined,
      webview,
      reveal: () => undefined,
      onDidDispose: (cb: () => void) => {
        disposeHandler = cb;
        return {dispose: () => { disposeHandler = null; }};
      },
    };
    createdPanels.push(panel);
    return panel;
  };

  const context = {
    extensionUri: {scheme: 'file', path: '/ext', fsPath: '/ext'},
    ...(options?.extensionVersion !== undefined
      ? {extension: {packageJSON: {version: options.extensionVersion}}}
      : {}),
    subscriptions: [] as Array<{dispose: () => unknown}>,
  } as unknown as import('vscode').ExtensionContext;

  const vscode = {
    ViewColumn: {Active: 1, Beside: 2},
    ...(options?.language !== undefined ? {env: {language: options.language}} : {}),
    Uri: {
      joinPath: (base: {path: string}, ...parts: string[]) => ({
        scheme: 'file',
        path: [base.path, ...parts].join('/'),
        fsPath: [base.path, ...parts].join('/'),
        toString: () => [base.path, ...parts].join('/'),
      }),
    },
    workspace: {
      workspaceFile: undefined,
      workspaceFolders: [{uri: {scheme: 'file', fsPath: '/repo/demo'}}],
    },
    window: {
      registerWebviewPanelSerializer: () => ({dispose: () => undefined}),
      createWebviewPanel: () => createPanel(),
    },
  } as unknown as typeof import('vscode');

  return {
    vscode,
    context,
    posted,
    createdPanels,
    sendReady: () => messageHandler?.({type: 'ready'}),
    sendMessage: async (msg: Record<string, unknown>) => {
      messageHandler?.(msg);
      await new Promise((resolve) => setImmediate(resolve));
    },
    disposePanel: () => disposeHandler?.(),
  };
}

describe('parseMonitorUri', () => {
  it('parses /open with run, task, and truthy settings flags', () => {
    assert.deepEqual(parseMonitorUri({path: '/open', query: 'run=r1&task=t2&settings=1'}), {
      action: 'open',
      runId: 'r1',
      taskId: 't2',
      openSettings: true,
    });
    assert.deepEqual(parseMonitorUri({path: 'OPEN/', query: '?run= r2 &settings=TRUE'}), {
      action: 'open',
      runId: 'r2',
      openSettings: true,
    });
    assert.deepEqual(parseMonitorUri({path: '//open//', query: 'settings=yes'}), {
      action: 'open',
      openSettings: true,
    });
  });

  it('treats missing or non-truthy settings as false and ignores empty ids', () => {
    assert.deepEqual(parseMonitorUri({path: '/open', query: 'run=%20%20&task=&settings=0'}), {
      action: 'open',
      openSettings: false,
    });
    assert.deepEqual(parseMonitorUri({path: '/open'}), {
      action: 'open',
      openSettings: false,
    });
  });

  it('returns null for paths other than /open', () => {
    assert.equal(parseMonitorUri({path: '/status', query: 'run=r1'}), null);
    assert.equal(parseMonitorUri({path: '/open/extra', query: 'run=r1'}), null);
    assert.equal(parseMonitorUri({path: ''}), null);
  });

  it('parses allowlisted tab values and omits invalid or empty tab values', () => {
    assert.deepEqual(parseMonitorUri({path: '/open', query: 'run=r1&tab=diff'}), {
      action: 'open',
      runId: 'r1',
      tab: 'diff',
      openSettings: false,
    });
    assert.deepEqual(parseMonitorUri({path: '/open', query: 'run=r1&tab=%20TIMELINE%20'}), {
      action: 'open',
      runId: 'r1',
      tab: 'timeline',
      openSettings: false,
    });
    assert.deepEqual(parseMonitorUri({path: '/open', query: 'tab=Logs'}), {
      action: 'open',
      tab: 'logs',
      openSettings: false,
    });

    const invalid = parseMonitorUri({path: '/open', query: 'run=r1&tab=unknown'});
    assert.deepEqual(invalid, {
      action: 'open',
      runId: 'r1',
      openSettings: false,
    });
    assert.equal('tab' in invalid!, false);

    const empty = parseMonitorUri({path: '/open', query: 'run=r1&tab=%20%20'});
    assert.deepEqual(empty, {
      action: 'open',
      runId: 'r1',
      openSettings: false,
    });
    assert.equal('tab' in empty!, false);
  });
});

describe('shouldHideStatusBarForOverlay', () => {
  it('returns false when hideWhenMounted is false or mountedHosts is empty', () => {
    assert.equal(
      shouldHideStatusBarForOverlay({
        hideWhenMounted: false,
        origin: 'antigravity',
        mountedHosts: ['antigravity_desktop'],
      }),
      false,
    );
    assert.equal(
      shouldHideStatusBarForOverlay({
        hideWhenMounted: true,
        origin: 'cursor',
        mountedHosts: [],
      }),
      false,
    );
  });

  it('maps each IDE origin to its matching overlay host ids', () => {
    assert.equal(
      shouldHideStatusBarForOverlay({
        hideWhenMounted: true,
        origin: 'antigravity',
        mountedHosts: ['antigravity_desktop'],
      }),
      true,
    );
    assert.equal(
      shouldHideStatusBarForOverlay({
        hideWhenMounted: true,
        origin: 'antigravity',
        mountedHosts: ['antigravity_ide'],
      }),
      true,
    );
    assert.equal(
      shouldHideStatusBarForOverlay({
        hideWhenMounted: true,
        origin: 'antigravity',
        mountedHosts: ['cursor'],
      }),
      false,
    );
    assert.equal(
      shouldHideStatusBarForOverlay({
        hideWhenMounted: true,
        origin: 'cursor',
        mountedHosts: ['CURSOR'],
      }),
      true,
    );
    assert.equal(
      shouldHideStatusBarForOverlay({
        hideWhenMounted: true,
        origin: 'codebuddy',
        mountedHosts: ['codebuddy'],
      }),
      true,
    );
    assert.equal(
      shouldHideStatusBarForOverlay({
        hideWhenMounted: true,
        origin: 'vscode',
        mountedHosts: ['vscode'],
      }),
      true,
    );
    assert.equal(
      shouldHideStatusBarForOverlay({
        hideWhenMounted: true,
        origin: 'unknown',
        mountedHosts: ['vscode'],
      }),
      true,
    );
    assert.equal(
      shouldHideStatusBarForOverlay({
        hideWhenMounted: true,
        origin: 'other',
        mountedHosts: ['vscode'],
      }),
      false,
    );
  });
});

describe('StatusBarController overlay visibility', () => {
  beforeEach(() => {
    setExtLocale('zh-CN');
  });

  it('uses localized default tooltip when initialized', () => {
    const fakeZh = createFakeStatusBarVsCode();
    new StatusBarController(fakeZh.vscode).show();
    assert.equal(fakeZh.item.tooltip, '暂无调度任务，点击打开监控面板');

    setExtLocale('en');
    const fakeEn = createFakeStatusBarVsCode();
    new StatusBarController(fakeEn.vscode).show();
    assert.equal(fakeEn.item.tooltip, 'No dispatch runs yet, click to open Monitor');
  });

  it('hides on overlay mount, keeps updating text/tooltip while hidden, and restores when unmounted', () => {
    const fake = createFakeStatusBarVsCode();
    const controller = new StatusBarController(fake.vscode);

    controller.show();
    assert.equal(fake.counts().showCalls, 1);
    assert.equal(fake.counts().hideCalls, 0);

    controller.setHiddenByOverlay(true);
    assert.equal(fake.counts().hideCalls, 1);

    controller.apply({text: '$(sync~spin) CastRun · 2', tooltip: '2 active', isActive: true});
    assert.equal(fake.item.text, '$(sync~spin) CastRun · 2');
    assert.equal(fake.item.tooltip, '2 active');
    assert.equal(fake.item.backgroundColor?.id, 'statusBarItem.warningBackground');
    assert.equal(fake.counts().showCalls, 1);

    controller.show();
    assert.equal(fake.counts().showCalls, 1);

    controller.setHiddenByOverlay(false);
    assert.equal(fake.counts().showCalls, 2);

    controller.hide();
    assert.equal(fake.counts().hideCalls, 2);

    controller.dispose();
    assert.equal(fake.counts().disposeCalls, 1);
  });
});

describe('MonitorPanelController cold-start command queue', () => {
  beforeEach(() => {
    setExtLocale('zh-CN');
  });

  it('queues focusRun and openSettings until ready, then flushes after hostLocale, workspaceContext and refresh', async () => {
    const fake = createFakePanelVsCode({language: 'en-US'});
    const controller = new MonitorPanelController({
      vscode: fake.vscode,
      context: fake.context,
      getBridge: () => {
        throw new Error('not needed');
      },
      getOpenFileColumn: () => 'beside',
    });

    await controller.openMonitor(false);
    controller.postHostCommand({type: 'refresh'});
    controller.postHostCommand({type: 'focusRun', runId: 'run-1', taskId: 't-2'});
    controller.postHostCommand({type: 'openSettings'});
    assert.equal(fake.posted.length, 0);

    fake.sendReady();
    assert.deepEqual(
      fake.posted.map((msg) => (msg.command as {type: string}).type),
      ['hostLocale', 'workspaceContext', 'refresh', 'focusRun', 'openSettings'],
    );
    assert.deepEqual(fake.posted[0]?.command, {
      type: 'hostLocale',
      locale: 'en-US',
    });
    assert.deepEqual(fake.posted[3]?.command, {
      type: 'focusRun',
      runId: 'run-1',
      taskId: 't-2',
    });

    controller.postHostCommand({type: 'focusRun', runId: 'run-2'});
    assert.equal(fake.posted.length, 6);
    assert.deepEqual(fake.posted[5]?.command, {type: 'focusRun', runId: 'run-2'});
  });

  it('preserves allowlisted tab on focusRun when queued before ready and flushed after ready', async () => {
    const fake = createFakePanelVsCode({language: 'zh-CN'});
    const controller = new MonitorPanelController({
      vscode: fake.vscode,
      context: fake.context,
      getBridge: () => {
        throw new Error('not needed');
      },
      getOpenFileColumn: () => 'beside',
    });

    await controller.openMonitor(false);
    controller.postHostCommand({type: 'focusRun', runId: 'run-1', tab: 'diff'});
    controller.postHostCommand({type: 'focusRun', tab: 'logs'});
    assert.equal(fake.posted.length, 0);

    fake.sendReady();
    assert.deepEqual(
      fake.posted.map((msg) => (msg.command as {type: string}).type),
      ['hostLocale', 'workspaceContext', 'refresh', 'focusRun', 'focusRun'],
    );
    assert.deepEqual(fake.posted[3]?.command, {
      type: 'focusRun',
      runId: 'run-1',
      tab: 'diff',
    });
    assert.deepEqual(fake.posted[4]?.command, {
      type: 'focusRun',
      tab: 'logs',
    });
  });

  it('sends empty hostLocale when vscode.env.language is absent and sets <html lang> dynamically', async () => {
    setExtLocale('en');
    const fake = createFakePanelVsCode();
    const controller = new MonitorPanelController({
      vscode: fake.vscode,
      context: fake.context,
      getBridge: () => {
        throw new Error('not needed');
      },
      getOpenFileColumn: () => 'beside',
    });

    await controller.openMonitor(false);
    assert.match(fake.createdPanels[0]?.webview.html ?? '', /<html lang="en">/);
    fake.sendReady();
    assert.deepEqual(fake.posted[0]?.command, {type: 'hostLocale', locale: ''});

    fake.disposePanel();
    setExtLocale('zh-CN');
    await controller.openMonitor(false);
    assert.match(fake.createdPanels[1]?.webview.html ?? '', /<html lang="zh-CN">/);
  });

  it('invokes onConfigPatched only after config-mutating RPC succeeds', async () => {
    const fake = createFakePanelVsCode({language: 'zh-CN'});
    const patched: unknown[] = [];
    const fakeBridge = {
      request: async (method: string) => {
        if (method === 'app_update_monitor_config') {
          return {appearance: {language: 'en'}};
        }
        if (method === 'app_reset_monitor_config') {
          return {appearance: {language: 'auto'}};
        }
        return {runs: []};
      },
    } as unknown as PythonBridgeClient;

    const controller = new MonitorPanelController({
      vscode: fake.vscode,
      context: fake.context,
      getBridge: () => fakeBridge,
      getOpenFileColumn: () => 'beside',
      onConfigPatched: (cfg) => patched.push(cfg),
    });

    await controller.openMonitor(false);
    await fake.sendMessage({type: 'rpc', id: 1, method: 'app_list_runs', params: {}});
    assert.equal(patched.length, 0);

    await fake.sendMessage({
      type: 'rpc',
      id: 2,
      method: 'app_update_monitor_config',
      params: {patch: {appearance: {language: 'en'}}},
    });
    await fake.sendMessage({type: 'rpc', id: 3, method: 'app_reset_monitor_config', params: {}});
    assert.deepEqual(patched, [
      {appearance: {language: 'en'}},
      {appearance: {language: 'auto'}},
    ]);
  });

  it('clears pending commands and ready state on dispose and detach', async () => {
    const fake = createFakePanelVsCode({language: 'zh-CN'});
    const controller = new MonitorPanelController({
      vscode: fake.vscode,
      context: fake.context,
      getBridge: () => {
        throw new Error('not needed');
      },
      getOpenFileColumn: () => 'beside',
    });

    await controller.openMonitor(false);
    controller.postHostCommand({type: 'focusRun', runId: 'stale-run'});
    fake.disposePanel();

    await controller.openMonitor(false);
    fake.sendReady();
    assert.deepEqual(
      fake.posted.map((msg) => (msg.command as {type: string}).type),
      ['hostLocale', 'workspaceContext', 'refresh'],
    );

    controller.detach();
    controller.postHostCommand({type: 'openSettings'});
    assert.equal(fake.posted.length, 3);
  });

  it('renders data-katex-uri and zero-JS #castrun-boot-splash pixel mark without violating strict CSP', async () => {
    const fake = createFakePanelVsCode({language: 'zh-CN'});
    const controller = new MonitorPanelController({
      vscode: fake.vscode,
      context: fake.context,
      getBridge: () => {
        throw new Error('not needed');
      },
      getOpenFileColumn: () => 'beside',
    });

    await controller.openMonitor(false);
    const html = fake.createdPanels[0]?.webview.html ?? '';

    const cspMatch = html.match(/http-equiv="Content-Security-Policy" content="([^"]+)"/);
    assert.ok(cspMatch, 'CSP meta tag must exist');
    const csp = cspMatch[1];
    const nonceMatch = csp.match(/script-src 'nonce-([0-9a-f]+)'/);
    assert.ok(nonceMatch, 'CSP script-src must enforce a hex nonce');
    const nonce = nonceMatch[1];
    assert.doesNotMatch(csp, /'unsafe-eval'|script-src[^;]*'unsafe-inline'/);

    const scriptTags = [...html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)];
    assert.equal(scriptTags.length, 1, 'must contain exactly one script tag');
    const [, scriptAttrs, scriptBody] = scriptTags[0];
    assert.equal(scriptBody.trim(), '', 'must not contain inline script body');
    assert.match(scriptAttrs, new RegExp(`nonce="${nonce}"`));
    assert.match(scriptAttrs, /data-mermaid-uri="\/ext\/media\/mermaid\.js"/);
    assert.match(scriptAttrs, /data-katex-uri="\/ext\/media\/katex\.js"/);
    assert.match(scriptAttrs, /src="\/ext\/media\/monitor\.js"/);

    assert.match(html, /<div id="root"><div id="castrun-boot-splash" class="castrun-boot-splash"/);
    assert.match(html, /class="cr-pixel-mark"/);
    assert.match(html, /class="cr-splash-frame"/);
    assert.match(html, /class="cr-splash-core"/);
    assert.match(html, /class="cr-splash-bus"/);
    assert.match(html, /class="cr-splash-node cr-splash-node-1"/);
    assert.match(html, /class="cr-splash-node cr-splash-node-2"/);
    assert.match(html, /class="cr-splash-node cr-splash-node-3"/);
    assert.match(html, /data-splash-stage/);
    assert.match(html, /data-splash-error/);
    assert.match(html, /data-splash-retry/);
    assert.doesNotMatch(html, /\son[a-z]+=/i, 'must not contain inline event handlers');
    assert.doesNotMatch(html, /\sstyle=/i, 'must not contain inline style attributes');
  });

  it('injects escaped data-extension-version on script tag under strict CSP', async () => {
    const fake = createFakePanelVsCode({language: 'zh-CN', extensionVersion: '0.6.1'});
    const controller = new MonitorPanelController({
      vscode: fake.vscode,
      context: fake.context,
      getBridge: () => {
        throw new Error('not needed');
      },
      getOpenFileColumn: () => 'beside',
    });

    await controller.openMonitor(false);
    const html = fake.createdPanels[0]?.webview.html ?? '';
    const scriptTags = [...html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)];
    assert.equal(scriptTags.length, 1);
    const [, scriptAttrs, scriptBody] = scriptTags[0];
    assert.equal(scriptBody.trim(), '');
    assert.match(scriptAttrs, /data-extension-version="0\.6\.1"/);
    assert.doesNotMatch(html, /\son[a-z]+=/i);

    const fakeEscaped = createFakePanelVsCode({
      language: 'en',
      extensionVersion: '0.6.1-"<dev>&1',
    });
    const controllerEscaped = new MonitorPanelController({
      vscode: fakeEscaped.vscode,
      context: fakeEscaped.context,
      getBridge: () => {
        throw new Error('not needed');
      },
      getOpenFileColumn: () => 'beside',
    });
    await controllerEscaped.openMonitor(false);
    const escapedHtml = fakeEscaped.createdPanels[0]?.webview.html ?? '';
    assert.match(
      escapedHtml,
      /data-extension-version="0\.6\.1-&quot;&lt;dev&gt;&amp;1"/,
    );

    const fakeMissing = createFakePanelVsCode({language: 'en'});
    const controllerMissing = new MonitorPanelController({
      vscode: fakeMissing.vscode,
      context: fakeMissing.context,
      getBridge: () => {
        throw new Error('not needed');
      },
      getOpenFileColumn: () => 'beside',
    });
    await controllerMissing.openMonitor(false);
    const missingHtml = fakeMissing.createdPanels[0]?.webview.html ?? '';
    assert.match(missingHtml, /data-extension-version=""/);
  });
});
