import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { spawn } from 'node:child_process';
import { EventEmitter } from 'node:events';
import { fileURLToPath } from 'node:url';

import {
  CdpClient,
  PortProbeCache,
  fetchJsonLoopback,
} from '../cdp-client.mjs';
import {
  HOST_SPECS,
  SUPPORTED_HOST_IDS,
  buildPanelOpenPlan,
  classifyHostTarget,
  getHostDevToolsPortPaths,
  openExternalUrl,
  readDevToolsActivePort,
} from '../hosts.mjs';
import {
  AdminLoopbackProxy,
  OverlayDaemon,
  atomicWriteJson,
  defaultIsPidAlive,
  isPosixZombiePid,
  parseCliArgs,
  parseProcStatState,
  pruneDeadOwners,
} from '../daemon.mjs';
import {
  REVEAL_HOOK_NAME,
  RPC_BINDING_NAME,
  UNMOUNT_HOOK_NAME,
  UPDATE_HOOK_NAME,
} from '../capsule-inject.mjs';
import {
  buildLocalHandoff,
  clearLocalManifestCache,
  collectLocalCapsuleSnapshot,
  killLocalRun,
  readLocalCapsuleAckState,
  readLocalPauseWritesState,
  redactLocalSecrets,
  replyLocalTaskCli,
  writeLocalCapsuleAckState,
  writeLocalPauseWritesState,
} from '../local-store.mjs';

class FakeWebSocket {
  constructor(url, onSend) {
    this.url = url;
    this.readyState = 0;
    this.sent = [];
    this._onSend = onSend || null;
    this._listeners = new Map();
    queueMicrotask(() => {
      if (this.readyState === 0) {
        this.readyState = 1;
        this._dispatch('open', {});
      }
    });
  }

  addEventListener(event, fn) {
    let set = this._listeners.get(event);
    if (!set) {
      set = new Set();
      this._listeners.set(event, set);
    }
    set.add(fn);
  }

  removeEventListener(event, fn) {
    const set = this._listeners.get(event);
    if (set) set.delete(fn);
  }

  send(raw) {
    const parsed = JSON.parse(raw);
    this.sent.push(parsed);
    if (this._onSend) {
      this._onSend(parsed, this);
    }
  }

  emitServerMessage(obj) {
    this._dispatch('message', { data: JSON.stringify(obj) });
  }

  close() {
    if (this.readyState === 3) return;
    this.readyState = 3;
    this._dispatch('close', { code: 1000 });
  }

  _dispatch(event, payload) {
    const set = this._listeners.get(event);
    if (!set) return;
    for (const fn of [...set]) {
      fn(payload);
    }
  }
}

function makeTempDir(prefix = 'castrun-overlay-test-') {
  return fs.mkdtempSync(path.join(os.tmpdir(), prefix));
}

// ---------------------------------------------------------------------------
// 1. cdp-client.mjs tests
// ---------------------------------------------------------------------------

test('fetchJsonLoopback fetches JSON over 127.0.0.1 and handles HTTP errors and timeouts', async () => {
  const server = http.createServer((req, res) => {
    if (req.url === '/json/list') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify([{ id: 't1', type: 'page' }]));
      return;
    }
    if (req.url === '/fail') {
      res.writeHead(500, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ error: 'boom' }));
      return;
    }
    if (req.url === '/slow') {
      setTimeout(() => {
        if (!res.writableEnded) {
          res.writeHead(200, { 'Content-Type': 'application/json' });
          res.end('{}');
        }
      }, 400);
      return;
    }
    res.writeHead(404);
    res.end();
  });

  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address();

  try {
    const list = await fetchJsonLoopback(port, '/json/list', { timeoutMs: 1000 });
    assert.deepEqual(list, [{ id: 't1', type: 'page' }]);

    await assert.rejects(
      () => fetchJsonLoopback(port, '/fail', { timeoutMs: 1000 }),
      (err) => err.status === 500,
    );

    await assert.rejects(
      () => fetchJsonLoopback(port, '/slow', { timeoutMs: 40 }),
      (err) => err.code === 'ETIMEDOUT',
    );
  } finally {
    server.closeAllConnections?.();
    await new Promise((resolve) => server.close(resolve));
  }
});

test('PortProbeCache negatively caches failed ports until TTL expires', async () => {
  let now = 1000;
  const cache = new PortProbeCache({ negativeTtlMs: 15000, now: () => now });

  let probeCalls = 0;
  const failingProbe = async () => {
    probeCalls += 1;
    throw new Error('ECONNREFUSED');
  };

  const first = await cache.probe(9222, failingProbe);
  assert.equal(first.ok, false);
  assert.equal(first.cached, false);
  assert.equal(probeCalls, 1);
  assert.equal(cache.isDead(9222), true);

  // Within 15s TTL: must short-circuit without calling probeFn
  now += 14999;
  const second = await cache.probe(9222, failingProbe);
  assert.equal(second.ok, false);
  assert.equal(second.cached, true);
  assert.equal(probeCalls, 1);

  // At/after 15s TTL: re-probe is allowed and success clears negative cache
  now += 1;
  assert.equal(cache.isDead(9222), false);
  const third = await cache.probe(9222, async () => {
    probeCalls += 1;
    return [{ id: 'ok' }];
  });
  assert.equal(third.ok, true);
  assert.equal(third.cached, false);
  assert.deepEqual(third.value, [{ id: 'ok' }]);
  assert.equal(probeCalls, 2);
  assert.equal(cache.isDead(9222), false);
});

test('CdpClient sends commands, dispatches events, handles CDP errors and close cleanup', async () => {
  let socketRef = null;
  const client = new CdpClient({
    webSocketFactory: (url) => {
      socketRef = new FakeWebSocket(url, (msg, ws) => {
        if (msg.method === 'Runtime.evaluate' && msg.params.expression === 'THROW') {
          ws.emitServerMessage({ id: msg.id, error: { code: -32000, message: 'eval failed' } });
          return;
        }
        if (msg.method === 'Never.Responds') {
          return;
        }
        ws.emitServerMessage({ id: msg.id, result: { ok: true, method: msg.method } });
      });
      return socketRef;
    },
  });

  await client.connect('ws://127.0.0.1:9222/devtools/page/1');
  assert.equal(client.connected, true);

  const events = [];
  const off = client.on('Runtime.bindingCalled', (params) => events.push(params));

  await client.enableRuntime();
  await client.addBinding(RPC_BINDING_NAME);
  await client.addScriptOnNewDocument('window.__boot = 1;');
  const evalRes = await client.evaluate('1 + 1');
  assert.equal(evalRes.method, 'Runtime.evaluate');

  assert.deepEqual(
    socketRef.sent.map((m) => m.method),
    [
      'Runtime.enable',
      'Runtime.addBinding',
      'Page.addScriptToEvaluateOnNewDocument',
      'Runtime.evaluate',
    ],
  );

  await assert.rejects(() => client.evaluate('THROW'), /eval failed/);

  socketRef.emitServerMessage({
    method: 'Runtime.bindingCalled',
    params: { name: RPC_BINDING_NAME, payload: '{"action":"refresh"}' },
  });
  assert.equal(events.length, 1);
  assert.equal(events[0].name, RPC_BINDING_NAME);
  off();

  const hanging = client.send('Never.Responds', {});
  client.close();
  await assert.rejects(() => hanging, /closed/i);
  assert.equal(client.connected, false);
});

// ---------------------------------------------------------------------------
// 2. hosts.mjs tests
// ---------------------------------------------------------------------------

test('HOST_SPECS covers all 5 hosts with cross-platform DevToolsActivePort paths', () => {
  assert.deepEqual(SUPPORTED_HOST_IDS, [
    'antigravity_desktop',
    'antigravity_ide',
    'cursor',
    'codebuddy',
    'vscode',
  ]);

  assert.equal(HOST_SPECS.antigravity_desktop.origin, 'antigravity');
  assert.equal(HOST_SPECS.antigravity_ide.origin, 'antigravity');
  assert.equal(HOST_SPECS.cursor.scheme, 'cursor');
  assert.equal(HOST_SPECS.codebuddy.scheme, 'codebuddy');
  assert.equal(HOST_SPECS.vscode.scheme, 'vscode');

  assert.deepEqual(
    getHostDevToolsPortPaths('codebuddy', { platform: 'darwin', homeDir: '/Users/alice' }),
    [
      '/Users/alice/Library/Application Support/CodeBuddy CN/DevToolsActivePort',
      '/Users/alice/Library/Application Support/CodeBuddy/DevToolsActivePort',
    ],
  );
  assert.deepEqual(
    getHostDevToolsPortPaths('vscode', {
      platform: 'win32',
      homeDir: 'C:\\Users\\alice',
      env: { APPDATA: 'C:\\Users\\alice\\AppData\\Roaming' },
    }),
    ['C:\\Users\\alice\\AppData\\Roaming\\Code\\DevToolsActivePort'],
  );
  assert.deepEqual(
    getHostDevToolsPortPaths('cursor', {
      platform: 'linux',
      homeDir: '/home/alice',
      env: { XDG_CONFIG_HOME: '/home/alice/.cfg' },
    }),
    ['/home/alice/.cfg/Cursor/DevToolsActivePort'],
  );
});

test('readDevToolsActivePort parses valid files and rejects invalid/missing ones', () => {
  const dir = makeTempDir();
  try {
    const validFile = path.join(dir, 'DevToolsActivePort');
    fs.writeFileSync(validFile, '9333\n/devtools/browser/abc-123\n', 'utf8');
    assert.deepEqual(readDevToolsActivePort(validFile), {
      port: 9333,
      wsPath: '/devtools/browser/abc-123',
    });

    const singleLine = path.join(dir, 'single');
    fs.writeFileSync(singleLine, '9222\n', 'utf8');
    assert.deepEqual(readDevToolsActivePort(singleLine), {
      port: 9222,
      wsPath: null,
    });

    const invalidPort = path.join(dir, 'bad');
    fs.writeFileSync(invalidPort, '99999\n/devtools/browser/x\n', 'utf8');
    assert.equal(readDevToolsActivePort(invalidPort), null);

    assert.equal(readDevToolsActivePort(path.join(dir, 'missing')), null);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('classifyHostTarget accepts main workbench pages and filters out devtools/webviews/workers', () => {
  const workbench = classifyHostTarget('cursor', {
    id: 'page-1',
    type: 'page',
    title: 'castrun — Cursor',
    url: 'vscode-file://vscode-app/Applications/Cursor.app/workbench.html',
    webSocketDebuggerUrl: 'ws://127.0.0.1:9222/devtools/page/page-1',
  });
  assert.deepEqual(workbench, {
    hostId: 'cursor',
    origin: 'cursor',
    title: 'castrun — Cursor',
    url: 'vscode-file://vscode-app/Applications/Cursor.app/workbench.html',
    wsUrl: 'ws://127.0.0.1:9222/devtools/page/page-1',
    targetId: 'page-1',
  });

  const antigravityMain = classifyHostTarget('antigravity_desktop', {
    id: 'ag-1',
    type: 'page',
    title: 'Antigravity',
    url: 'file:///Applications/Antigravity.app/Contents/Resources/app/index.html',
    webSocketDebuggerUrl: 'ws://127.0.0.1:9223/devtools/page/ag-1',
  });
  assert.equal(antigravityMain?.origin, 'antigravity');

  // Must exclude devtools, webviews, extensions, workers, embedded frames
  const rejectedTargets = [
    {
      id: 'dt',
      type: 'page',
      title: 'DevTools',
      url: 'devtools://devtools/bundled/inspector.html',
      webSocketDebuggerUrl: 'ws://127.0.0.1:9222/devtools/page/dt',
    },
    {
      id: 'wv1',
      type: 'page',
      title: 'Monitor',
      url: 'vscode-webview://12345/index.html',
      webSocketDebuggerUrl: 'ws://127.0.0.1:9222/devtools/page/wv1',
    },
    {
      id: 'wv2',
      type: 'page',
      title: 'Webview Frame',
      url: 'https://example.local/webview/index.html',
      webSocketDebuggerUrl: 'ws://127.0.0.1:9222/devtools/page/wv2',
    },
    {
      id: 'wk',
      type: 'service_worker',
      title: 'SW',
      url: 'vscode-file://vscode-app/sw.js',
      webSocketDebuggerUrl: 'ws://127.0.0.1:9222/devtools/page/wk',
    },
    {
      id: 'child',
      type: 'page',
      parentId: 'page-1',
      title: 'Embedded',
      url: 'http://127.0.0.1:28891/',
      webSocketDebuggerUrl: 'ws://127.0.0.1:9222/devtools/page/child',
    },
  ];
  for (const t of rejectedTargets) {
    assert.equal(classifyHostTarget('vscode', t), null);
  }
});

test('classifyHostTarget excludes embedded browser tabs in Antigravity Desktop and IDE hosts', () => {
  // Real Antigravity Desktop main window over loopback HTTP
  const agLoopbackMain = classifyHostTarget(
    'antigravity_desktop',
    {
      id: 'ag-loopback-1',
      type: 'page',
      title: 'Feature Debug - sample-app - Antigravity',
      url: 'http://127.0.0.1:54496/onboarding?login=true&project=demo-proj',
      webSocketDebuggerUrl: 'ws://127.0.0.1:54491/devtools/page/ag-loopback-1',
    },
    { adminPort: 28891 },
  );
  assert.equal(agLoopbackMain?.hostId, 'antigravity_desktop');
  assert.equal(agLoopbackMain?.targetId, 'ag-loopback-1');

  const agBareTitle = classifyHostTarget(
    'antigravity_desktop',
    {
      id: 'ag-loopback-2',
      type: 'page',
      title: 'Antigravity',
      url: 'http://localhost:54496/',
      webSocketDebuggerUrl: 'ws://127.0.0.1:54491/devtools/page/ag-loopback-2',
    },
    { adminPort: 28891 },
  );
  assert.equal(agBareTitle?.targetId, 'ag-loopback-2');

  // Embedded browser tabs inside Antigravity Desktop must be rejected
  const agRejectedBrowserTabs = [
    {
      id: 'ag-ext-web',
      type: 'page',
      title: 'Sample Dashboard',
      url: 'https://app.example.com/dashboard',
      webSocketDebuggerUrl: 'ws://127.0.0.1:54491/devtools/page/ag-ext-web',
    },
    {
      id: 'ag-ext-with-brand',
      type: 'page',
      title: 'Docs - Antigravity',
      url: 'https://docs.example.com/antigravity',
      webSocketDebuggerUrl: 'ws://127.0.0.1:54491/devtools/page/ag-ext-with-brand',
    },
    {
      id: 'ag-local-dev',
      type: 'page',
      title: 'Local Dev App',
      url: 'http://localhost:5173/dashboard',
      webSocketDebuggerUrl: 'ws://127.0.0.1:54491/devtools/page/ag-local-dev',
    },
    {
      id: 'ag-castrun-tab',
      type: 'page',
      title: 'CastRun',
      url: 'http://127.0.0.1:28891/',
      webSocketDebuggerUrl: 'ws://127.0.0.1:54491/devtools/page/ag-castrun-tab',
    },
    {
      id: 'ag-castrun-tab-brand-title',
      type: 'page',
      title: 'CastRun - Antigravity',
      url: 'http://127.0.0.1:28891/?origin=antigravity',
      webSocketDebuggerUrl: 'ws://127.0.0.1:54491/devtools/page/ag-castrun-tab-brand-title',
    },
  ];
  for (const t of agRejectedBrowserTabs) {
    assert.equal(classifyHostTarget('antigravity_desktop', t, { adminPort: 28891 }), null);
  }

  // VS Code-family hosts must reject http(s) embedded browser pages and only accept workbench URLs
  for (const ideHost of ['antigravity_ide', 'cursor', 'codebuddy', 'vscode']) {
    assert.equal(
      classifyHostTarget(ideHost, {
        id: 'ide-web-1',
        type: 'page',
        title: 'Example Web',
        url: 'https://app.example.com/dashboard',
        webSocketDebuggerUrl: 'ws://127.0.0.1:9229/devtools/page/ide-web-1',
      }),
      null,
    );
    assert.equal(
      classifyHostTarget(ideHost, {
        id: 'ide-local-1',
        type: 'page',
        title: 'Localhost Preview',
        url: 'http://127.0.0.1:3000/',
        webSocketDebuggerUrl: 'ws://127.0.0.1:9229/devtools/page/ide-local-1',
      }),
      null,
    );
    const ok = classifyHostTarget(ideHost, {
      id: 'ide-wb-1',
      type: 'page',
      title: 'sample-app',
      url: 'vscode-file://vscode-app/Applications/IDE.app/out/vs/code/electron-browser/workbench/workbench.html',
      webSocketDebuggerUrl: 'ws://127.0.0.1:9229/devtools/page/ide-wb-1',
    });
    assert.equal(ok?.targetId, 'ide-wb-1');
  }
});

test('buildPanelOpenPlan routes browser vs auto across all 5 hosts', () => {
  const browserPlan = buildPanelOpenPlan({
    hostId: 'cursor',
    origin: 'cursor',
    clickTarget: 'browser',
    adminPort: 28891,
    runId: 'run-1',
    taskId: 't-2',
    openSettings: true,
  });
  assert.deepEqual(browserPlan, {
    strategy: 'browser',
    url: 'http://127.0.0.1:28891/?origin=cursor&run=run-1&task=t-2&settings=1',
  });

  for (const [hostId, scheme] of [
    ['cursor', 'cursor'],
    ['codebuddy', 'codebuddy'],
    ['vscode', 'vscode'],
  ]) {
    const plan = buildPanelOpenPlan({
      hostId,
      clickTarget: 'auto',
      adminPort: 28891,
      runId: 'r9',
    });
    assert.equal(plan.strategy, 'ide_uri');
    assert.equal(plan.uri, `${scheme}://netizen7777.castrun-ide/open?origin=${scheme}&run=r9`);
    assert.equal(plan.fallbackUrl, `http://127.0.0.1:28891/?origin=${scheme}&run=r9`);
  }

  const cbCn = buildPanelOpenPlan({
    hostId: 'codebuddy',
    clickTarget: 'auto',
    adminPort: 28891,
    runId: 'r-cn',
    portFile: '/Users/alice/Library/Application Support/CodeBuddy CN/DevToolsActivePort',
  });
  assert.equal(cbCn.strategy, 'ide_uri');
  assert.equal(cbCn.uri, 'codebuddycn://netizen7777.castrun-ide/open?origin=codebuddy&run=r-cn');

  const agDesktop = buildPanelOpenPlan({
    hostId: 'antigravity_desktop',
    clickTarget: 'auto',
    adminPort: 28891,
    runId: 'r1',
  });
  assert.deepEqual(agDesktop, {
    strategy: 'focus_and_reveal',
    fallbackUrl: 'http://127.0.0.1:28891/?origin=antigravity&run=r1',
  });

  const agIde = buildPanelOpenPlan({
    hostId: 'antigravity_ide',
    clickTarget: 'auto',
    adminPort: 28891,
    openSettings: true,
  });
  assert.deepEqual(agIde, {
    strategy: 'focus_and_reveal',
    uri: 'antigravity-ide://netizen7777.castrun-ide/open?origin=antigravity&settings=1',
    fallbackUrl: 'http://127.0.0.1:28891/?origin=antigravity&settings=1',
  });
});

test('openExternalUrl uses argv arrays with shell:false and rejects unsafe schemes', async () => {
  const calls = [];
  const spawnMock = (cmd, args, opts) => {
    calls.push({ cmd, args, opts });
    const ee = new EventEmitter();
    ee.unref = () => {};
    queueMicrotask(() => ee.emit('spawn'));
    return ee;
  };

  await openExternalUrl('cursor://netizen7777.castrun-ide/open?origin=cursor', 'darwin', {
    spawnImpl: spawnMock,
  });
  await openExternalUrl('antigravity-ide://netizen7777.castrun-ide/open?origin=antigravity', 'darwin', {
    spawnImpl: spawnMock,
  });
  await openExternalUrl('http://127.0.0.1:28891/?origin=vscode', 'linux', {
    spawnImpl: spawnMock,
  });
  await openExternalUrl('http://127.0.0.1:28891/?origin=codebuddy', 'win32', {
    spawnImpl: spawnMock,
  });

  assert.equal(calls.length, 4);
  assert.equal(calls[0].cmd, 'open');
  assert.deepEqual(calls[0].args, ['cursor://netizen7777.castrun-ide/open?origin=cursor']);
  assert.equal(calls[0].opts.shell, false);

  assert.equal(calls[1].cmd, 'open');
  assert.deepEqual(calls[1].args, ['antigravity-ide://netizen7777.castrun-ide/open?origin=antigravity']);
  assert.equal(calls[1].opts.shell, false);

  assert.equal(calls[2].cmd, 'xdg-open');
  assert.deepEqual(calls[2].args, ['http://127.0.0.1:28891/?origin=vscode']);
  assert.equal(calls[2].opts.shell, false);

  assert.equal(calls[3].cmd, 'powershell.exe');
  assert.deepEqual(calls[3].args, [
    '-NoProfile',
    '-NonInteractive',
    '-Command',
    'Start-Process -FilePath $env:CASTRUN_OPEN_URL',
  ]);
  assert.equal(calls[3].opts.shell, false);
  assert.equal(calls[3].opts.env.CASTRUN_OPEN_URL, 'http://127.0.0.1:28891/?origin=codebuddy');

  await assert.rejects(() => openExternalUrl('javascript:alert(1)', 'darwin', { spawnImpl: spawnMock }));
  await assert.rejects(() => openExternalUrl('http://127.0.0.1/\nrm -rf /', 'darwin', { spawnImpl: spawnMock }));
});

// ---------------------------------------------------------------------------
// 3. daemon.mjs: AdminLoopbackProxy, pruneDeadOwners, CLI & OverlayDaemon
// ---------------------------------------------------------------------------

test('parseCliArgs and pruneDeadOwners handle flags and dead/duplicate PIDs', () => {
  const parsed = parseCliArgs([
    '--home', '/tmp/h',
    '--port', '29999',
    '--standalone',
    '--grace-ms', '2500',
  ]);
  assert.deepEqual(parsed, {
    home: '/tmp/h',
    port: 29999,
    standalone: true,
    graceMs: 2500,
  });

  const alive = new Set([101, 202]);
  const owners = pruneDeadOwners(
    [
      { kind: 'admin', pid: 101, registered_at: '2026-12-22T00:00:00Z' },
      { kind: 'admin', pid: 101, registered_at: '2026-12-22T00:00:01Z' },
      { kind: 'ide', pid: 999 },
      { kind: 'mcp', pid: 202 },
      { kind: '', pid: 101 },
      { kind: 'bad', pid: -5 },
    ],
    (pid) => alive.has(pid),
  );
  assert.deepEqual(owners, [
    { kind: 'admin', pid: 101, registered_at: '2026-12-22T00:00:00Z' },
    { kind: 'mcp', pid: 202 },
  ]);
});

test('AdminLoopbackProxy fetches CSRF token, attaches X-CSRF-Token, and retries once on 403', async () => {
  const calls = [];
  let activeToken = 'tok-v1';
  let pauseAttempts = 0;

  const fetchMock = async (url, init = {}) => {
    calls.push({ url, method: init.method || 'GET', headers: init.headers || {}, body: init.body });

    if (url.endsWith('/api/state?limit=1')) {
      return {
        status: 200,
        text: async () => JSON.stringify({ csrf_token: activeToken }),
      };
    }

    if (url.endsWith('/api/pause')) {
      pauseAttempts += 1;
      const provided = init.headers['X-CSRF-Token'];
      // Simulate server restart / token rotation on second call
      if (pauseAttempts === 2) {
        activeToken = 'tok-v2';
        return {
          status: 403,
          text: async () => JSON.stringify({ error: 'Forbidden: invalid or missing X-CSRF-Token' }),
        };
      }
      if (provided !== activeToken) {
        return {
          status: 403,
          text: async () => JSON.stringify({ error: 'Forbidden' }),
        };
      }
      return {
        status: 200,
        text: async () => JSON.stringify({ ok: true, paused: JSON.parse(init.body).paused }),
      };
    }

    return { status: 404, text: async () => '{"error":"not found"}' };
  };

  const proxy = new AdminLoopbackProxy({ port: 28891, fetchImpl: fetchMock });

  // First write: fetches tok-v1 then POST /api/pause
  const res1 = await proxy.setPauseWrites(true, 'manual');
  assert.equal(res1.ok, true);
  assert.equal(proxy.csrfToken, 'tok-v1');
  assert.equal(calls[0].url, 'http://127.0.0.1:28891/api/state?limit=1');
  assert.equal(calls[1].headers['X-CSRF-Token'], 'tok-v1');

  // Second write: receives 403 -> refreshes tok-v2 -> retries once and succeeds
  const res2 = await proxy.setPauseWrites(false);
  assert.equal(res2.ok, true);
  assert.equal(res2.paused, false);
  assert.equal(proxy.csrfToken, 'tok-v2');
  assert.equal(calls.filter((c) => c.url.endsWith('/api/state?limit=1')).length, 2);
  assert.equal(calls[calls.length - 1].headers['X-CSRF-Token'], 'tok-v2');
});

test('OverlayDaemon mounts hosts, handles all RPC actions, writes status, and unmounts/exits after owner grace period', async () => {
  const homeDir = makeTempDir();
  const hostFilesDir = makeTempDir('castrun-hosts-');
  let now = 1_700_000_000_000;

  try {
    const cursorPortFile = path.join(hostFilesDir, 'cursor-port');
    const agDesktopPortFile = path.join(hostFilesDir, 'ag-desktop-port');
    const deadVscodePortFile = path.join(hostFilesDir, 'vscode-port');
    fs.writeFileSync(cursorPortFile, '9222\n/devtools/browser/c1\n', 'utf8');
    fs.writeFileSync(agDesktopPortFile, '9223\n/devtools/browser/ag1\n', 'utf8');
    fs.writeFileSync(deadVscodePortFile, '9999\n/devtools/browser/dead\n', 'utf8');

    const alivePids = new Set([5001, 6001]); // 5001 = daemon, 6001 = owner
    atomicWriteJson(path.join(homeDir, 'overlay-daemon.lock'), {
      pid: null,
      admin_port: 28891,
      standalone: false,
      owners: [
        { kind: 'admin', pid: 6001, registered_at: '2026-12-22T00:00:00Z' },
        { kind: 'dead-ide', pid: 99999 },
      ],
    });

    const apiCalls = [];
    const fetchMock = async (url, init = {}) => {
      const method = init.method || 'GET';
      const body = init.body ? JSON.parse(init.body) : null;
      apiCalls.push({ method, url, headers: init.headers || {}, body });

      if (url.includes('/api/state?limit=1')) {
        return { status: 200, text: async () => JSON.stringify({ csrf_token: 'csrf-ok' }) };
      }
      if (url.includes('/api/monitor/config')) {
        return {
          status: 200,
          text: async () =>
            JSON.stringify({
              capsule: {
                enabled: true,
                click_target: 'auto',
                hosts: {
                  antigravity_desktop: true,
                  antigravity_ide: true,
                  cursor: true,
                  codebuddy: true,
                  vscode: true,
                },
              },
            }),
        };
      }
      if (url.includes('/api/monitor/capsule')) {
        const origin = new URL(url).searchParams.get('origin') || 'local';
        return {
          status: 200,
          text: async () =>
            JSON.stringify({
              origin,
              active_count: 1,
              runs: [{ run_id: 'run-42', status: 'running' }],
            }),
        };
      }
      if (url.includes('/api/pause')) {
        assert.equal(init.headers['X-CSRF-Token'], 'csrf-ok');
        return { status: 200, text: async () => JSON.stringify({ ok: true, paused: body.paused }) };
      }
      if (url.includes('/api/runs/run-42/kill')) {
        assert.equal(init.headers['X-CSRF-Token'], 'csrf-ok');
        return { status: 200, text: async () => JSON.stringify({ ok: true, killed: true }) };
      }
      if (url.includes('/api/runs/run-42/handoff')) {
        return {
          status: 200,
          text: async () => JSON.stringify({ run_id: 'run-42', handoff_prompt: 'HANDOFF-TEXT' }),
        };
      }
      if (url.includes('/api/monitor/focus')) {
        assert.equal(init.headers['X-CSRF-Token'], 'csrf-ok');
        return { status: 200, text: async () => JSON.stringify({ ok: true, focus: body }) };
      }
      return { status: 404, text: async () => '{}' };
    };

    const targetProbeCounts = new Map();
    const fetchTargetsFn = async (port) => {
      targetProbeCounts.set(port, (targetProbeCounts.get(port) || 0) + 1);
      if (port === 9222) {
        return [
          {
            id: 'cursor-main',
            type: 'page',
            title: 'castrun — Cursor',
            url: 'vscode-file://vscode-app/workbench.html',
            webSocketDebuggerUrl: 'ws://127.0.0.1:9222/devtools/page/cursor-main',
          },
          {
            id: 'cursor-dt',
            type: 'page',
            title: 'DevTools',
            url: 'devtools://devtools/bundled/inspector.html',
            webSocketDebuggerUrl: 'ws://127.0.0.1:9222/devtools/page/cursor-dt',
          },
        ];
      }
      if (port === 9223) {
        return [
          {
            id: 'ag-main',
            type: 'page',
            title: 'Antigravity',
            url: 'file:///Applications/Antigravity.app/index.html',
            webSocketDebuggerUrl: 'ws://127.0.0.1:9223/devtools/page/ag-main',
          },
        ];
      }
      throw new Error(`ECONNREFUSED ${port}`);
    };

    const socketsByUrl = new Map();
    const createCdpClient = () =>
      new CdpClient({
        webSocketFactory: (url) => {
          const ws = new FakeWebSocket(url, (msg, sock) => {
            sock.emitServerMessage({ id: msg.id, result: {} });
          });
          socketsByUrl.set(url, ws);
          return ws;
        },
      });

    const openedUrls = [];
    const openExternalUrlFn = async (url) => {
      openedUrls.push(url);
      if (url.startsWith('cursor://')) {
        throw new Error('protocol handler missing');
      }
      return { ok: true };
    };

    const clipboardWrites = [];
    const writeClipboardFn = async (text) => {
      clipboardWrites.push(text);
    };

    const exitCalls = [];
    const daemon = new OverlayDaemon({
      homeDir,
      adminPort: 28891,
      standalone: false,
      graceMs: 10000,
      pid: 5001,
      now: () => now,
      isPidAlive: (pid) => alivePids.has(pid),
      fetchImpl: fetchMock,
      fetchTargetsFn,
      getHostPortPathsFn: (hostId) => {
        if (hostId === 'cursor') return [cursorPortFile];
        if (hostId === 'antigravity_desktop') return [agDesktopPortFile];
        if (hostId === 'vscode') return [deadVscodePortFile];
        return [path.join(hostFilesDir, `${hostId}-missing`)];
      },
      createCdpClient,
      openExternalUrlFn,
      writeClipboardFn,
      onExit: (code, reason) => exitCalls.push({ code, reason }),
    });

    const lockRes = daemon.acquireLock();
    assert.equal(lockRes.acquired, true);
    assert.equal(lockRes.owners.length, 1);
    assert.equal(lockRes.owners[0].pid, 6001);

    await daemon.scanAndMountHosts();

    // Verify status file written atomically with expected schema
    const status = JSON.parse(fs.readFileSync(path.join(homeDir, 'overlay-status.json'), 'utf8'));
    assert.equal(status.pid, 5001);
    assert.equal(status.admin_port, 28891);
    assert.equal(typeof status.updated_at, 'string');
    assert.deepEqual(status.mounted_hosts, ['antigravity_desktop', 'cursor']);
    assert.equal(status.hosts.cursor.mounted, true);
    assert.equal(status.hosts.antigravity_desktop.mounted, true);
    assert.equal(status.hosts.vscode.status, 'stale_port');
    assert.equal(status.hosts.codebuddy.status, 'port_disabled');

    // Second scan immediately afterwards should NOT re-probe dead port 9999 due to negative cache
    await daemon.scanAndMountHosts();
    assert.equal(targetProbeCounts.get(9999), 1);

    // Verify Runtime.addBinding and inject script were sent to cursor page
    const cursorWs = socketsByUrl.get('ws://127.0.0.1:9222/devtools/page/cursor-main');
    const agWs = socketsByUrl.get('ws://127.0.0.1:9223/devtools/page/ag-main');
    assert.ok(cursorWs);
    assert.ok(agWs);
    assert.ok(cursorWs.sent.some((m) => m.method === 'Runtime.addBinding' && m.params.name === RPC_BINDING_NAME));
    assert.ok(cursorWs.sent.some((m) => m.method === 'Page.addScriptToEvaluateOnNewDocument'));
    assert.ok(cursorWs.sent.some((m) => m.method === 'Runtime.evaluate' && m.params.expression.includes('castrun-topbar-capsule-root')));

    // Test all RPC actions via Runtime.bindingCalled
    const cursorSession = daemon.sessions.get('cursor:cursor-main');
    const agSession = daemon.sessions.get('antigravity_desktop:ag-main');

    // refresh
    const refreshRes = await daemon.handleBindingCalled(cursorSession, {
      name: RPC_BINDING_NAME,
      payload: JSON.stringify({ action: 'refresh', origin: 'cursor' }),
    });
    assert.equal(refreshRes.handled, true);
    assert.ok(cursorWs.sent.some((m) => m.method === 'Runtime.evaluate' && m.params.expression.includes(UPDATE_HOOK_NAME)));

    // togglePause
    const pauseRes = await daemon.handleBindingCalled(cursorSession, {
      name: RPC_BINDING_NAME,
      payload: JSON.stringify({ action: 'togglePause', paused: true, origin: 'cursor' }),
    });
    assert.equal(pauseRes.handled, true);
    assert.equal(pauseRes.result.paused, true);

    // killRun
    const killRes = await daemon.handleBindingCalled(cursorSession, {
      name: RPC_BINDING_NAME,
      payload: JSON.stringify({ action: 'killRun', runId: 'run-42', origin: 'cursor' }),
    });
    assert.equal(killRes.handled, true);
    assert.equal(killRes.result.killed, true);

    // copyHandoff
    const copyRes = await daemon.handleBindingCalled(cursorSession, {
      name: RPC_BINDING_NAME,
      payload: JSON.stringify({ action: 'copyHandoff', runId: 'run-42', origin: 'cursor' }),
    });
    assert.equal(copyRes.handled, true);
    assert.deepEqual(clipboardWrites, ['HANDOFF-TEXT']);

    // openPanel on cursor: tries cursor:// URI and does not silently fall back to localhost browser
    const openCursorRes = await daemon.handleBindingCalled(cursorSession, {
      name: RPC_BINDING_NAME,
      payload: JSON.stringify({ action: 'openPanel', origin: 'cursor', runId: 'run-42', taskId: 't-1' }),
    });
    assert.equal(openCursorRes.handled, true);
    assert.equal(openCursorRes.outcome.usedFallback, false);
    assert.equal(
      openedUrls[openedUrls.length - 1],
      'cursor://netizen7777.castrun-ide/open?origin=cursor&run=run-42&task=t-1',
    );

    // openSettings on antigravity_desktop: posts focus and stays in-host without launching localhost browser
    const urlsBeforeAg = openedUrls.length;
    const openSettingsRes = await daemon.handleBindingCalled(agSession, {
      name: RPC_BINDING_NAME,
      payload: JSON.stringify({ action: 'openSettings', origin: 'antigravity' }),
    });
    assert.equal(openSettingsRes.handled, true);
    assert.ok(apiCalls.some((c) => c.url.includes('/api/monitor/focus') && c.body.open_settings === true));
    assert.equal(openSettingsRes.outcome.usedFallback, false);
    assert.equal(openedUrls.length, urlsBeforeAg);

    // Lease check while owner 6001 is alive -> keep_alive
    const leaseAlive = await daemon.checkLease();
    assert.equal(leaseAlive.action, 'keep_alive');

    // Owner 6001 exits -> starts 10s grace period
    alivePids.delete(6001);
    const leaseStart = await daemon.checkLease();
    assert.equal(leaseStart.action, 'grace_started');
    assert.equal(exitCalls.length, 0);

    // 9.5s later -> still waiting, no unmount yet
    now += 9500;
    const leaseWait = await daemon.checkLease();
    assert.equal(leaseWait.action, 'grace_waiting');
    assert.equal(exitCalls.length, 0);

    // Past 10s grace -> must call window.__castrunOverlayUnmount?.() on all targets, clean lock, and exit
    now += 600;
    const leaseDone = await daemon.checkLease();
    assert.equal(leaseDone.action, 'shutdown');
    assert.equal(exitCalls.length, 1);
    assert.deepEqual(exitCalls[0], { code: 0, reason: 'lease_expired' });

    assert.ok(
      cursorWs.sent.some(
        (m) => m.method === 'Runtime.evaluate' && m.params.expression === `window.${UNMOUNT_HOOK_NAME}?.()`,
      ),
    );
    assert.ok(
      agWs.sent.some(
        (m) => m.method === 'Runtime.evaluate' && m.params.expression === `window.${UNMOUNT_HOOK_NAME}?.()`,
      ),
    );
    assert.equal(fs.existsSync(path.join(homeDir, 'overlay-daemon.lock')), false);

    const finalStatus = JSON.parse(fs.readFileSync(path.join(homeDir, 'overlay-status.json'), 'utf8'));
    assert.deepEqual(finalStatus.mounted_hosts, []);
  } finally {
    fs.rmSync(homeDir, { recursive: true, force: true });
    fs.rmSync(hostFilesDir, { recursive: true, force: true });
  }
});

test('OverlayDaemon respects singleton lock conflict and standalone mode keeps daemon alive with 0 owners', async () => {
  const homeDir = makeTempDir();
  let now = 5000;
  try {
    atomicWriteJson(path.join(homeDir, 'overlay-daemon.lock'), {
      pid: 7777,
      admin_port: 28891,
      standalone: false,
      owners: [],
    });

    const contender = new OverlayDaemon({
      homeDir,
      pid: 8888,
      isPidAlive: (pid) => pid === 7777,
    });
    const res = await contender.start();
    assert.equal(res.started, false);
    assert.equal(res.reason, 'already_running');
    assert.equal(res.existingPid, 7777);

    // Standalone daemon with no owners must NOT shut down even past graceMs
    const exitCalls = [];
    const standaloneDaemon = new OverlayDaemon({
      homeDir,
      pid: 9001,
      standalone: true,
      graceMs: 1000,
      now: () => now,
      isPidAlive: (pid) => pid === 9001,
      onExit: (c, r) => exitCalls.push({ c, r }),
    });
    assert.equal(standaloneDaemon.acquireLock().acquired, true);
    const l1 = await standaloneDaemon.checkLease();
    assert.equal(l1.action, 'keep_alive');
    now += 60000;
    const l2 = await standaloneDaemon.checkLease();
    assert.equal(l2.action, 'keep_alive');
    assert.equal(exitCalls.length, 0);
  } finally {
    fs.rmSync(homeDir, { recursive: true, force: true });
  }
});

test('OverlayDaemon forwards language snapshot field and pushes updates when appearance.language changes', async () => {
  const homeDir = makeTempDir('castrun-lang-');
  const hostFilesDir = makeTempDir('castrun-lang-hosts-');
  try {
    const cursorPortFile = path.join(hostFilesDir, 'cursor-port');
    fs.writeFileSync(cursorPortFile, '9222\n/devtools/browser/lang\n', 'utf8');

    let remoteConfigAvailable = true;
    let currentLang = 'zh-CN';
    let capsuleSnapLang = undefined;

    const fetchMock = async (url) => {
      if (url.includes('/api/monitor/config')) {
        if (!remoteConfigAvailable) {
          throw new Error('admin unavailable');
        }
        return {
          status: 200,
          text: async () =>
            JSON.stringify({
              appearance: { language: currentLang },
              capsule: { enabled: true, hosts: { cursor: true } },
            }),
        };
      }
      if (url.includes('/api/monitor/capsule')) {
        const payload = { origin: 'cursor', active_count: 1, runs: [{ run_id: 'r1', status: 'running' }] };
        if (capsuleSnapLang !== undefined) {
          payload.language = capsuleSnapLang;
        }
        return { status: 200, text: async () => JSON.stringify(payload) };
      }
      return { status: 404, text: async () => '{}' };
    };

    const socketsByUrl = new Map();
    const daemon = new OverlayDaemon({
      homeDir,
      adminPort: 28891,
      fetchImpl: fetchMock,
      fetchTargetsFn: async () => [
        {
          id: 'cursor-main',
          type: 'page',
          title: 'castrun — Cursor',
          url: 'vscode-file://vscode-app/workbench.html',
          webSocketDebuggerUrl: 'ws://127.0.0.1:9222/devtools/page/cursor-main',
        },
      ],
      getHostPortPathsFn: (hostId) =>
        hostId === 'cursor' ? [cursorPortFile] : [path.join(hostFilesDir, `${hostId}-missing`)],
      createCdpClient: () =>
        new CdpClient({
          webSocketFactory: (url) => {
            const ws = new FakeWebSocket(url, (msg, sock) => {
              sock.emitServerMessage({ id: msg.id, result: {} });
            });
            socketsByUrl.set(url, ws);
            return ws;
          },
        }),
    });

    // 1. Initial mount injects snapshot containing language: "zh-CN"
    await daemon.scanAndMountHosts();
    const ws = socketsByUrl.get('ws://127.0.0.1:9222/devtools/page/cursor-main');
    assert.ok(ws);
    const injectEval = ws.sent.find(
      (m) => m.method === 'Runtime.evaluate' && m.params.expression.includes('INITIAL_OPTIONS')
    );
    assert.ok(injectEval);
    assert.match(injectEval.params.expression, /"language":"zh-CN"/);

    const isUpdateCall = (m) =>
      m.method === 'Runtime.evaluate' &&
      m.params.expression.startsWith(`window.${UPDATE_HOOK_NAME}?.(`);

    // 2. Changing remote config appearance.language triggers immediate push refresh on scan
    currentLang = 'en';
    await daemon.scanAndMountHosts();
    const updateEvals = ws.sent.filter(isUpdateCall);
    assert.equal(updateEvals.length, 1);
    assert.match(updateEvals[0].params.expression, /"language":"en"/);

    // 3. Fallback to local monitor.json when remote config is unreachable
    remoteConfigAvailable = false;
    atomicWriteJson(path.join(homeDir, 'monitor.json'), {
      appearance: { language: 'auto' },
      capsule: { enabled: true, hosts: { cursor: true } },
    });
    await daemon.pollAndPushState();
    const afterFallback = ws.sent.filter(isUpdateCall);
    assert.equal(afterFallback.length, 2);
    assert.match(afterFallback[1].params.expression, /"language":"auto"/);

    // 4. Snapshot language from /api/monitor/capsule is forwarded when config omits appearance.language
    remoteConfigAvailable = true;
    currentLang = undefined;
    capsuleSnapLang = 'zh-CN';
    await daemon.pollAndPushState();
    const afterSnapLang = ws.sent.filter(isUpdateCall);
    assert.equal(afterSnapLang.length, 3);
    assert.match(afterSnapLang[2].params.expression, /"language":"zh-CN"/);

    await daemon.shutdown('test_done');
  } finally {
    fs.rmSync(homeDir, { recursive: true, force: true });
    fs.rmSync(hostFilesDir, { recursive: true, force: true });
  }
});

test('OverlayDaemon reveals Antigravity Desktop aux pane in-host without launching external browser', async () => {
  const homeDir = makeTempDir('castrun-ag-reveal-home-');
  const openedUrls = [];
  const focusPosts = [];
  const evalCalls = [];

  try {
    const fakeSession = {
      hostId: 'antigravity_desktop',
      origin: 'antigravity',
      client: {
        connected: true,
        async evaluate(expr, opts) {
          evalCalls.push({ expr, opts });
          return { result: { value: { ok: true, mode: 'aux_tab' } } };
        },
      },
    };

    const daemon = new OverlayDaemon({
      homeDir,
      standalone: true,
      adminProxy: {
        async getMonitorConfig() {
          return { capsule: { enabled: true, click_target: 'auto' } };
        },
        async postFocus(payload) {
          focusPosts.push(payload);
          return { ok: true };
        },
      },
      openExternalUrlFn: async (url) => {
        openedUrls.push(url);
        return { ok: true };
      },
    });

    const res = await daemon.handleBindingCalled(fakeSession, {
      name: RPC_BINDING_NAME,
      payload: JSON.stringify({
        action: 'openSettings',
        origin: 'antigravity',
      }),
    });

    assert.equal(res.handled, true);
    assert.equal(focusPosts.length, 1);
    assert.equal(focusPosts[0].openSettings, true);
    assert.equal(evalCalls.length, 1);
    assert.match(evalCalls[0].expr, new RegExp(REVEAL_HOOK_NAME));
    assert.equal(evalCalls[0].opts.awaitPromise, true);
    assert.equal(res.outcome.opened, 'host_pane');
    assert.equal(res.outcome.usedFallback, false);
    assert.deepEqual(openedUrls, [], 'must not open external browser when host aux pane reveal succeeds');

    // When host reveal fails under click_target=auto, must NOT pop an external localhost browser
    fakeSession.client.evaluate = async () => ({ result: { value: { ok: false, reason: 'not_found' } } });
    const noFallbackRes = await daemon.handleBindingCalled(fakeSession, {
      name: RPC_BINDING_NAME,
      payload: JSON.stringify({
        action: 'openPanel',
        origin: 'antigravity',
      }),
    });
    assert.equal(noFallbackRes.outcome.usedFallback, false);
    assert.equal(noFallbackRes.outcome.opened, null);
    assert.deepEqual(openedUrls, [], 'must not launch external localhost browser under auto click_target');

    // When Admin Server is down (MCP-only Antigravity Desktop mode), fallback writes state/monitor_focus.json locally
    daemon.adminProxy.postFocus = async () => {
      throw new Error('ECONNREFUSED');
    };
    fakeSession.client.evaluate = async () => ({ result: { value: { ok: true, mode: 'aux_plugins_menu' } } });
    const offlineSettingsRes = await daemon.handleBindingCalled(fakeSession, {
      name: RPC_BINDING_NAME,
      payload: JSON.stringify({
        action: 'openSettings',
        origin: 'antigravity',
        conversationId: 'conv-sample-01',
        projectLabel: 'sample-app',
      }),
    });
    assert.equal(offlineSettingsRes.outcome.opened, 'host_pane');
    const focusFile = path.join(homeDir, 'state', 'monitor_focus.json');
    assert.equal(fs.existsSync(focusFile), true);
    const focusMap = JSON.parse(fs.readFileSync(focusFile, 'utf8'));
    assert.equal(focusMap.antigravity_desktop?.open_settings, true);
    assert.equal(focusMap.antigravity_desktop?.conversation_id, 'conv-sample-01');
    assert.equal(focusMap.antigravity, undefined, 'desktop focus must stay isolated from Antigravity IDE');
    const desktopCtxFile = path.join(homeDir, 'state', 'antigravity_desktop_context.json');
    assert.equal(fs.existsSync(desktopCtxFile), true);
    const desktopCtx = JSON.parse(fs.readFileSync(desktopCtxFile, 'utf8'));
    assert.equal(desktopCtx.conversation_id, 'conv-sample-01');
    assert.equal(desktopCtx.project_label, 'sample-app');

    // syncWorkspaceContext updates sticky desktop context file without overwriting monitor_focus
    const syncRes = await daemon.handleBindingCalled(fakeSession, {
      name: RPC_BINDING_NAME,
      payload: JSON.stringify({
        action: 'syncWorkspaceContext',
        origin: 'antigravity',
        conversationId: 'conv-castrun-02',
        projectLabel: '[castrun]demo-workspace',
      }),
    });
    assert.equal(syncRes.handled, true);
    assert.equal(syncRes.persisted, true);
    const desktopCtx2 = JSON.parse(fs.readFileSync(desktopCtxFile, 'utf8'));
    assert.equal(desktopCtx2.conversation_id, 'conv-castrun-02');
    assert.equal(desktopCtx2.project_label, '[castrun]demo-workspace');
  } finally {
    fs.rmSync(homeDir, { recursive: true, force: true });
  }
});

test('OverlayDaemon self-heals when injected capsule is unmounted externally or lost on page reload', async () => {
  const homeDir = makeTempDir('castrun-heal-home-');
  const hostFilesDir = makeTempDir('castrun-heal-hosts-');
  try {
    const cursorPortFile = path.join(hostFilesDir, 'cursor-port');
    fs.writeFileSync(cursorPortFile, '9222\n/devtools/browser/heal\n', 'utf8');

    let mountedInPage = false;
    let activeCount = 0;

    const fetchMock = async (url) => {
      if (url.includes('/api/monitor/config')) {
        return {
          status: 200,
          text: async () =>
            JSON.stringify({
              appearance: { language: 'zh-CN' },
              capsule: { enabled: true, hosts: { cursor: true } },
            }),
        };
      }
      if (url.includes('/api/monitor/capsule')) {
        return {
          status: 200,
          text: async () => JSON.stringify({ origin: 'cursor', active_count: activeCount, runs: [] }),
        };
      }
      return { status: 404, text: async () => '{}' };
    };

    const socketsByUrl = new Map();
    const daemon = new OverlayDaemon({
      homeDir,
      adminPort: 28891,
      fetchImpl: fetchMock,
      fetchTargetsFn: async () => [
        {
          id: 'cursor-main',
          type: 'page',
          title: 'castrun — Cursor',
          url: 'vscode-file://vscode-app/workbench.html',
          webSocketDebuggerUrl: 'ws://127.0.0.1:9222/devtools/page/cursor-main',
        },
      ],
      getHostPortPathsFn: (hostId) =>
        hostId === 'cursor' ? [cursorPortFile] : [path.join(hostFilesDir, `${hostId}-missing`)],
      createCdpClient: () =>
        new CdpClient({
          webSocketFactory: (url) => {
            const ws = new FakeWebSocket(url, (msg, sock) => {
              if (msg.method === 'Runtime.evaluate') {
                const expr = String(msg.params?.expression || '');
                if (expr.includes('INITIAL_OPTIONS')) {
                  mountedInPage = true;
                  sock.emitServerMessage({ id: msg.id, result: { result: { type: 'undefined' } } });
                  return;
                }
                if (expr.includes('getElementById') || expr.includes(`window[${JSON.stringify(UPDATE_HOOK_NAME)}]`)) {
                  sock.emitServerMessage({
                    id: msg.id,
                    result: {
                      result: {
                        type: 'object',
                        value: { alive: mountedInPage, mounted: mountedInPage },
                      },
                    },
                  });
                  return;
                }
                if (expr.includes('__castrunOverlayState?.mounted')) {
                  sock.emitServerMessage({
                    id: msg.id,
                    result: { result: { type: 'boolean', value: mountedInPage } },
                  });
                  return;
                }
                if (expr.startsWith(`window.${UPDATE_HOOK_NAME}?.(`)) {
                  sock.emitServerMessage({
                    id: msg.id,
                    result: { result: { type: 'boolean', value: mountedInPage } },
                  });
                  return;
                }
              }
              sock.emitServerMessage({ id: msg.id, result: {} });
            });
            socketsByUrl.set(url, ws);
            return ws;
          },
        }),
    });

    // 1. Initial mount enables Page domain and injects capsule
    await daemon.scanAndMountHosts();
    const ws = socketsByUrl.get('ws://127.0.0.1:9222/devtools/page/cursor-main');
    assert.ok(ws);
    assert.equal(mountedInPage, true);
    assert.ok(ws.sent.some((m) => m.method === 'Page.enable'));
    const countInjects = () =>
      ws.sent.filter((m) => m.method === 'Runtime.evaluate' && m.params.expression.includes('INITIAL_OPTIONS')).length;
    assert.equal(countInjects(), 1);

    // 2. Simulate external unmount / window reload wiping hook & DOM while WS stays open
    mountedInPage = false;
    await daemon.scanAndMountHosts();
    assert.equal(mountedInPage, true, 'scanAndMountHosts must detect missing capsule and re-inject');
    assert.equal(countInjects(), 2);

    // 3. Simulate loss right before a state push -> pollAndPushState must also self-heal
    mountedInPage = false;
    activeCount = 1;
    await daemon.pollAndPushState();
    assert.equal(mountedInPage, true, 'pollAndPushState must re-inject when update hook is missing');
    assert.equal(countInjects(), 3);

    await daemon.shutdown('test_done');
  } finally {
    fs.rmSync(homeDir, { recursive: true, force: true });
    fs.rmSync(hostFilesDir, { recursive: true, force: true });
  }
});

test('OverlayDaemon does not mark target mounted when inject Runtime.evaluate throws exceptionDetails', async () => {
  const homeDir = makeTempDir('castrun-exc-home-');
  const hostFilesDir = makeTempDir('castrun-exc-hosts-');
  try {
    const cursorPortFile = path.join(hostFilesDir, 'cursor-port');
    fs.writeFileSync(cursorPortFile, '9222\n/devtools/browser/exc\n', 'utf8');

    const daemon = new OverlayDaemon({
      homeDir,
      adminPort: 28891,
      fetchImpl: async () => ({ status: 404, text: async () => '{}' }),
      fetchTargetsFn: async () => [
        {
          id: 'cursor-err',
          type: 'page',
          title: 'castrun — Cursor',
          url: 'vscode-file://vscode-app/workbench.html',
          webSocketDebuggerUrl: 'ws://127.0.0.1:9222/devtools/page/cursor-err',
        },
      ],
      getHostPortPathsFn: (hostId) =>
        hostId === 'cursor' ? [cursorPortFile] : [path.join(hostFilesDir, `${hostId}-missing`)],
      createCdpClient: () =>
        new CdpClient({
          webSocketFactory: (url) =>
            new FakeWebSocket(url, (msg, sock) => {
              if (msg.method === 'Runtime.evaluate' && String(msg.params?.expression || '').includes('INITIAL_OPTIONS')) {
                sock.emitServerMessage({
                  id: msg.id,
                  result: {
                    result: { type: 'object', subtype: 'error' },
                    exceptionDetails: { text: 'Uncaught Error: boom' },
                  },
                });
                return;
              }
              sock.emitServerMessage({ id: msg.id, result: {} });
            }),
        }),
    });

    await daemon.scanAndMountHosts();
    assert.equal(daemon.sessions.size, 0);
    const status = JSON.parse(fs.readFileSync(path.join(homeDir, 'overlay-status.json'), 'utf8'));
    assert.equal(status.hosts.cursor.mounted, false);
    assert.equal(status.hosts.cursor.targets, 0);
  } finally {
    fs.rmSync(homeDir, { recursive: true, force: true });
    fs.rmSync(hostFilesDir, { recursive: true, force: true });
  }
});

test('collectLocalCapsuleSnapshot aggregates active runs, recent history, locks, mini agents, and pause state', () => {
  const homeDir = makeTempDir('castrun-local-snap-');
  clearLocalManifestCache();
  try {
    const runsRoot = path.join(homeDir, 'runs', 'antigravity');

    // 1. Active run with running task, event tail (with secret), and browser lock
    const activeRunDir = path.join(runsRoot, 'run-active');
    fs.mkdirSync(path.join(activeRunDir, 'tasks', 't1'), { recursive: true });
    fs.writeFileSync(path.join(activeRunDir, 'runner.pid'), '424242\n', 'utf8');
    fs.writeFileSync(
      path.join(activeRunDir, 'manifest.json'),
      JSON.stringify({
        run_id: 'run-active',
        run_name: 'feature-alpha',
        status: 'running',
        created_at: '2026-12-23T10:00:00Z',
        updated_at: '2026-12-23T10:01:00Z',
        origin: 'antigravity',
        plan: {
          run_name: 'feature-alpha',
          tasks: [
            { id: 't1', role: 'qa', resource_locks: ['browser'], depends_on: [] },
            { id: 't2', role: 'builder', resource_locks: [], depends_on: ['t1'] },
          ],
        },
        routes: [
          { task_id: 't1', worker: 'antigravity', model: 'm1', role: 'qa', role_label: 'QA' },
          { task_id: 't2', worker: 'cursor', model: 'm2', role: 'builder', role_label: 'Builder' },
        ],
        results: {},
      }),
      'utf8',
    );
    fs.writeFileSync(
      path.join(activeRunDir, 'tasks', 't1', 'status.json'),
      JSON.stringify({ status: 'running', worker: 'antigravity', model: 'm1', started_at: 1798020030 }),
      'utf8',
    );
    fs.writeFileSync(
      path.join(activeRunDir, 'tasks', 't1', 'events.jsonl'),
      `${JSON.stringify({ event: 'step_update', step_update: { step_type: 'tool', text_delta: 'auth Bearer supersecrettoken123456' } })}\n`,
      'utf8',
    );

    // 2. Older completed_with_errors run (populates failed mini agent)
    const failedRunDir = path.join(runsRoot, 'run-failed');
    fs.mkdirSync(failedRunDir, { recursive: true });
    fs.writeFileSync(
      path.join(failedRunDir, 'manifest.json'),
      JSON.stringify({
        run_id: 'run-failed',
        run_name: 'fix-beta',
        status: 'completed_with_errors',
        created_at: '2026-12-23T09:00:00Z',
        updated_at: '2026-12-23T09:05:00Z',
        origin: 'antigravity',
        plan: {
          run_name: 'fix-beta',
          tasks: [
            { id: 'f1', role: 'builder', depends_on: [] },
            { id: 'f2', role: 'reviewer', depends_on: [] },
          ],
        },
        routes: [
          { task_id: 'f1', worker: 'antigravity', model: 'm1', role: 'builder', role_label: 'Builder' },
          { task_id: 'f2', worker: 'codebuddy', model: 'm2', role: 'reviewer', role_label: 'Reviewer' },
        ],
        results: {
          f1: { task_id: 'f1', status: 'completed', worker: 'antigravity', model: 'm1', duration_seconds: 12 },
          f2: {
            task_id: 'f2',
            status: 'verify_failed',
            worker: 'codebuddy',
            model: 'm2',
            error: 'verify failed with sk-abcdefghijklmnopqrstuv',
          },
        },
      }),
      'utf8',
    );

    // 3. Pause state
    writeLocalPauseWritesState(homeDir, true, 'maintenance', Date.parse('2026-12-23T10:02:00Z'));

    const snap = collectLocalCapsuleSnapshot({
      homeDir,
      origin: 'antigravity',
      config: {
        capsule: { enabled: true, hover: { recent_runs_limit: 3 } },
        office: { fps_mode: 'eco' },
        appearance: { reduced_motion: 'never', language: 'en' },
      },
      nowMs: Date.parse('2026-12-23T10:02:00Z'),
      isPidAlive: (pid) => pid === 424242,
    });

    assert.equal(snap.origin, 'antigravity');
    assert.equal(snap.active_count, 1);
    assert.equal(snap.running_tasks, 1);
    assert.equal(snap.queued_tasks, 1);
    assert.equal(snap.total_tasks, 2);
    assert.equal(snap.elapsed_seconds, 120);
    assert.equal(snap.has_unread_failure, true);
    assert.equal(snap.pause_writes.paused, true);
    assert.equal(snap.pause_writes.reason, 'maintenance');
    assert.equal(snap.active_locks.length, 1);
    assert.equal(snap.active_locks[0].lock, 'browser');
    assert.equal(snap.runs.length, 2);
    assert.equal(snap.runs[0].run_id, 'run-active');
    assert.equal(snap.runs[1].run_id, 'run-failed');
    assert.equal(snap.runs[1].completed_count, 1);
    assert.equal(snap.runs[1].failed_count, 1);
    assert.equal(snap.runs[1].elapsed_seconds, 300);
    assert.equal(snap.office_fps_mode, 'eco');
    assert.equal(snap.reduced_motion, 'never');
    assert.equal(snap.language, 'en');

    // Mini agents ordered by priority: running (t1) -> verify_failed (f2) -> pending (t2)
    assert.equal(snap.mini_office_agents.length, 3);
    assert.equal(snap.mini_office_agents[0].task_id, 't1');
    assert.match(snap.mini_office_agents[0].latest_title, /\[REDACTED\]/);
    assert.doesNotMatch(snap.mini_office_agents[0].latest_title, /supersecrettoken/);
    assert.equal(snap.mini_office_agents[1].task_id, 'f2');
    assert.match(snap.mini_office_agents[1].latest_title, /\[REDACTED\]/);
    assert.equal(snap.mini_office_agents[2].task_id, 't2');

    // Corrupted pause_writes.json fails closed
    fs.writeFileSync(path.join(homeDir, 'state', 'pause_writes.json'), '{bad json', 'utf8');
    const corrupted = readLocalPauseWritesState(homeDir);
    assert.equal(corrupted.paused, true);
    assert.match(corrupted.reason, /Corrupted/);

    // Secret redaction helper covers query params and bearer tokens
    assert.equal(
      redactLocalSecrets('https://example.test?api_key=secret123&ok=1'),
      'https://example.test?api_key=[REDACTED]&ok=1',
    );
  } finally {
    clearLocalManifestCache();
    fs.rmSync(homeDir, { recursive: true, force: true });
  }
});

test('OverlayDaemon falls back to local disk for snapshots and quick actions when Admin Server is down', async () => {
  const homeDir = makeTempDir('castrun-offline-home-');
  const hostFilesDir = makeTempDir('castrun-offline-hosts-');
  clearLocalManifestCache();
  try {
    const portFile = path.join(hostFilesDir, 'antigravity-port');
    fs.writeFileSync(portFile, '52098\n/devtools/browser/offline\n', 'utf8');

    const runDir = path.join(homeDir, 'runs', 'antigravity', 'run-offline-1');
    fs.mkdirSync(runDir, { recursive: true });
    fs.writeFileSync(path.join(runDir, 'runner.pid'), '889900\n', 'utf8');
    fs.writeFileSync(
      path.join(runDir, 'manifest.json'),
      JSON.stringify({
        run_id: 'run-offline-1',
        run_name: 'offline-demo',
        status: 'running',
        created_at: '2026-12-23T11:00:00Z',
        updated_at: '2026-12-23T11:00:30Z',
        origin: 'antigravity',
        plan: {
          run_name: 'offline-demo',
          tasks: [{ id: 't1', role: 'builder', context_files: ['docs/spec.md'], depends_on: [] }],
        },
        routes: [{ task_id: 't1', worker: 'antigravity', model: 'm1', role: 'builder', role_label: 'Builder' }],
        results: {},
      }),
      'utf8',
    );
    fs.writeFileSync(
      path.join(homeDir, 'monitor.json'),
      JSON.stringify({
        capsule: { enabled: true, hover: { recent_runs_limit: 3 } },
        appearance: { language: 'zh-CN' },
      }),
      'utf8',
    );

    const evals = [];
    const clipboardWrites = [];
    const killedPids = [];

    const daemon = new OverlayDaemon({
      homeDir,
      adminPort: 28891,
      now: () => Date.parse('2026-12-23T11:01:00Z'),
      isPidAlive: (pid) => pid === 889900,
      terminatePid: (pid) => {
        killedPids.push(pid);
        return true;
      },
      fetchImpl: async () => {
        const err = new Error('connect ECONNREFUSED 127.0.0.1:28891');
        err.code = 'ECONNREFUSED';
        throw err;
      },
      fetchTargetsFn: async () => [
        {
          id: 'ag-offline-1',
          type: 'page',
          title: 'Antigravity',
          url: 'file:///Applications/Antigravity.app/Contents/Resources/app/index.html',
          webSocketDebuggerUrl: 'ws://127.0.0.1:52098/devtools/page/ag-offline-1',
        },
      ],
      getHostPortPathsFn: (hostId) =>
        hostId === 'antigravity_desktop'
          ? [portFile]
          : [path.join(hostFilesDir, `${hostId}-missing`)],
      writeClipboardFn: async (text) => {
        clipboardWrites.push(text);
        return { ok: true };
      },
      createCdpClient: () =>
        new CdpClient({
          webSocketFactory: (url) =>
            new FakeWebSocket(url, (msg, sock) => {
              if (msg.method === 'Runtime.evaluate') {
                evals.push(String(msg.params?.expression || ''));
              }
              sock.emitServerMessage({ id: msg.id, result: { result: { type: 'boolean', value: true } } });
            }),
        }),
    });

    await daemon.scanAndMountHosts();
    assert.equal(daemon.sessions.size, 1);

    // Initial injected snapshot should contain the local run instead of empty fallback
    const initialInject = evals.find((expr) => expr.includes('INITIAL_OPTIONS'));
    assert.ok(initialInject, 'expected initial inject expression');
    assert.match(initialInject, /"run_id":"run-offline-1"/);
    assert.match(initialInject, /"run_name":"offline-demo"/);
    assert.match(initialInject, /"active_count":1/);

    const session = [...daemon.sessions.values()][0];

    // togglePause falls back to writing state/pause_writes.json
    const pauseRes = await daemon.handleBindingCalled(session, {
      name: RPC_BINDING_NAME,
      payload: JSON.stringify({ action: 'togglePause', paused: true, reason: 'local-pause', origin: 'antigravity' }),
    });
    assert.equal(pauseRes.handled, true);
    assert.equal(pauseRes.result.fallback, 'local');
    assert.equal(readLocalPauseWritesState(homeDir).paused, true);

    // copyHandoff falls back to buildLocalHandoff
    const handoffRes = await daemon.handleBindingCalled(session, {
      name: RPC_BINDING_NAME,
      payload: JSON.stringify({ action: 'copyHandoff', runId: 'run-offline-1', origin: 'antigravity' }),
    });
    assert.equal(handoffRes.handled, true);
    assert.match(handoffRes.handoffPrompt, /run-offline-1/);
    assert.match(handoffRes.handoffPrompt, /docs\/spec\.md/);
    assert.equal(clipboardWrites.length, 1);
    assert.equal(clipboardWrites[0], handoffRes.handoffPrompt);

    // killRun falls back to killLocalRun, terminates PID, and updates manifest.json
    const killRes = await daemon.handleBindingCalled(session, {
      name: RPC_BINDING_NAME,
      payload: JSON.stringify({ action: 'killRun', runId: 'run-offline-1', origin: 'antigravity' }),
    });
    assert.equal(killRes.handled, true);
    assert.equal(killRes.result.killed, true);
    assert.equal(killRes.result.fallback, 'local');
    assert.deepEqual(killedPids, [889900]);

    const updatedManifest = JSON.parse(fs.readFileSync(path.join(runDir, 'manifest.json'), 'utf8'));
    assert.equal(updatedManifest.status, 'failed');
    assert.equal(updatedManifest.results.t1.status, 'failed');

    // Direct buildLocalHandoff on now-terminal run lists task result summary
    const terminalHandoff = buildLocalHandoff({
      homeDir,
      origin: 'antigravity',
      runId: 'run-offline-1',
    });
    assert.match(terminalHandoff.handoff_prompt, /status=failed/);
    assert.match(terminalHandoff.handoff_prompt, /castrun inspect run-offline-1 --origin antigravity/);

    // Direct killLocalRun on zombie active run archives without terminating
    const zombieDir = path.join(homeDir, 'runs', 'antigravity', 'run-zombie');
    fs.mkdirSync(zombieDir, { recursive: true });
    fs.writeFileSync(
      path.join(zombieDir, 'manifest.json'),
      JSON.stringify({
        run_id: 'run-zombie',
        run_name: 'zombie',
        status: 'running',
        plan: { tasks: [{ id: 'z1' }] },
        routes: [],
        results: {},
      }),
      'utf8',
    );
    const zombieRes = killLocalRun({
      homeDir,
      origin: 'antigravity',
      runId: 'run-zombie',
      isPidAlive: () => false,
    });
    assert.equal(zombieRes.killed, false);
    assert.equal(zombieRes.archived, true);
    assert.equal(zombieRes.status, 'failed');

    await daemon.shutdown('test_done');
  } finally {
    clearLocalManifestCache();
    fs.rmSync(homeDir, { recursive: true, force: true });
    fs.rmSync(hostFilesDir, { recursive: true, force: true });
  }
});

test('OverlayDaemon steps down without unmounting when superseded by another live daemon and remembers standalone promotion', async () => {
  const homeDir = makeTempDir();
  const lockPath = path.join(homeDir, 'overlay-daemon.lock');

  try {
    // Part 1: Superseded daemon exits without calling unmount hook or deleting new daemon lock
    const alivePids = new Set([5101, 5102, 6101]);
    atomicWriteJson(lockPath, {
      pid: null,
      admin_port: 28891,
      standalone: false,
      owners: [{ kind: 'mcp', pid: 6101 }],
    });

    const evals = [];
    let closed = false;
    const fakeClient = {
      connected: true,
      async evaluate(expr) {
        evals.push(expr);
        return { result: { value: true } };
      },
      close() {
        closed = true;
        this.connected = false;
      },
    };

    const exits = [];
    const daemon = new OverlayDaemon({
      homeDir,
      pid: 5101,
      isPidAlive: (pid) => alivePids.has(pid),
      onExit: (code, reason) => exits.push({ code, reason }),
    });
    assert.equal(daemon.acquireLock().acquired, true);
    daemon.sessions.set('cursor:t1', {
      key: 'cursor:t1',
      hostId: 'cursor',
      origin: 'cursor',
      targetId: 't1',
      wsUrl: 'ws://127.0.0.1:9222/devtools/page/t1',
      port: 9222,
      client: fakeClient,
    });

    // Another live daemon (5102) now owns the lock
    atomicWriteJson(lockPath, {
      pid: 5102,
      admin_port: 28891,
      standalone: true,
      owners: [],
    });

    const leaseRes = await daemon.checkLease();
    assert.equal(leaseRes.action, 'shutdown');
    assert.equal(leaseRes.reason, 'superseded');
    assert.equal(leaseRes.ownerPid, 5102);
    assert.equal(closed, true);
    assert.equal(evals.length, 0);
    assert.deepEqual(exits, [{ code: 0, reason: 'superseded' }]);
    assert.equal(JSON.parse(fs.readFileSync(lockPath, 'utf8')).pid, 5102);

    // Part 2: Standalone flag observed from lock is latched in memory
    const daemon2 = new OverlayDaemon({
      homeDir,
      pid: 5102,
      standalone: false,
      isPidAlive: (pid) => alivePids.has(pid),
    });
    const keep1 = await daemon2.checkLease();
    assert.equal(keep1.action, 'keep_alive');
    assert.equal(keep1.standalone, true);
    assert.equal(daemon2.standalone, true);

    fs.unlinkSync(lockPath);
    const keep2 = await daemon2.checkLease();
    assert.equal(keep2.action, 'keep_alive');
    assert.equal(keep2.standalone, true);
  } finally {
    fs.rmSync(homeDir, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// 4. Capsule v2: local-store snapshot alignment, replyLocalTaskCli, tab routing, replyTask RPC
// ---------------------------------------------------------------------------

test('collectLocalCapsuleSnapshot exposes redacted needs_input fields, project metadata, timestamps, and mini_office_agents priority', () => {
  const homeDir = makeTempDir();
  clearLocalManifestCache();
  try {
    const runDir = path.join(homeDir, 'runs', 'cursor', 'run-v2-1');
    fs.mkdirSync(path.join(runDir, 'tasks', 't-ask'), { recursive: true });
    fs.mkdirSync(path.join(runDir, 'tasks', 't-run'), { recursive: true });
    fs.mkdirSync(path.join(runDir, 'tasks', 't-fail'), { recursive: true });
    fs.mkdirSync(path.join(runDir, 'tasks', 't-pend'), { recursive: true });
    fs.mkdirSync(path.join(runDir, 'tasks', 't-done'), { recursive: true });

    fs.writeFileSync(
      path.join(runDir, 'manifest.json'),
      JSON.stringify({
        run_id: 'run-v2-1',
        run_name: 'capsule-v2-run',
        status: 'running',
        created_at: '2026-12-28T10:00:00Z',
        updated_at: '2026-12-28T10:01:00Z',
        plan: {
          tasks: [
            { id: 't-done', role: 'planner' },
            { id: 't-pend', role: 'reviewer' },
            { id: 't-fail', role: 'tester' },
            { id: 't-run', role: 'builder' },
            { id: 't-ask', role: 'architect' },
          ],
        },
        routes: [
          {
            task_id: 't-ask',
            worker: 'codex',
            model: 'm-ask',
            role: 'architect',
            role_label: '架构师',
            workspace_path: '/Users/demo/Projects/sample-app',
          },
          { task_id: 't-run', worker: 'claude', model: 'm-run', role: 'builder', role_label: '开发' },
          { task_id: 't-fail', worker: 'cursor', model: 'm-fail', role: 'tester', role_label: '测试' },
          { task_id: 't-pend', worker: 'codex', model: 'm-pend', role: 'reviewer', role_label: '评审' },
          { task_id: 't-done', worker: 'antigravity', model: 'm-done', role: 'planner', role_label: '规划' },
        ],
        results: {
          't-done': { status: 'completed', worker: 'antigravity', duration_seconds: 5 },
          't-fail': { status: 'failed', worker: 'cursor', error: 'unit test failed' },
        },
      }),
      'utf8',
    );

    fs.writeFileSync(
      path.join(runDir, 'tasks', 't-ask', 'status.json'),
      JSON.stringify({
        status: 'needs_input',
        worker: 'codex',
        pending_question: {
          question: 'Use token sk-secret1234567890abcdef?',
          asked_at: '2026-12-28T10:00:50Z',
          context: 'Bearer eyJhbGciOiJIUzI1NiJ9.abcdef123456 in header',
          options: [
            { id: 'opt-1', label: 'Yes with ghp_1234567890abcdefghij1234', recommended: true },
            { id: 'opt-2', label: 'No' },
          ],
          allow_free_text: false,
        },
      }),
      'utf8',
    );
    fs.writeFileSync(
      path.join(runDir, 'tasks', 't-run', 'status.json'),
      JSON.stringify({ status: 'running', worker: 'claude', started_at: 1_700_000_000 }),
      'utf8',
    );
    fs.writeFileSync(
      path.join(runDir, 'tasks', 't-pend', 'status.json'),
      JSON.stringify({ status: 'pending', worker: 'codex' }),
      'utf8',
    );

    const snap = collectLocalCapsuleSnapshot({
      homeDir,
      origin: 'cursor',
      nowMs: Date.parse('2026-12-28T10:02:00Z'),
    });

    assert.equal(snap.needs_input_count, 1);
    assert.equal(snap.needs_input_tasks.length, 1);
    const ni = snap.needs_input_tasks[0];
    assert.equal(ni.run_id, 'run-v2-1');
    assert.equal(ni.task_id, 't-ask');
    assert.ok(!ni.question.includes('sk-secret1234567890abcdef'));
    assert.ok(ni.question.includes('[REDACTED]'));
    assert.ok(!ni.context.includes('eyJhbGciOiJIUzI1NiJ9'));
    assert.ok(ni.context.includes('Bearer [REDACTED]'));
    assert.equal(ni.options.length, 2);
    assert.equal(ni.options[0].id, 'opt-1');
    assert.equal(ni.options[0].recommended, true);
    assert.ok(!ni.options[0].label.includes('ghp_1234567890abcdefghij1234'));
    assert.ok(ni.options[0].label.includes('[REDACTED]'));
    assert.equal(ni.options[1].recommended, false);
    assert.equal(ni.allow_free_text, false);
    assert.equal(ni.role, 'architect');
    assert.equal(ni.role_label, '架构师');
    assert.equal(ni.worker, 'codex');

    assert.equal(snap.runs.length, 1);
    assert.equal(snap.runs[0].project_key, '/Users/demo/Projects/sample-app');
    assert.equal(snap.runs[0].project_label, 'sample-app');
    assert.equal(snap.runs[0].project_path, '/Users/demo/Projects/sample-app');
    assert.equal(snap.runs[0].created_at, '2026-12-28T10:00:00Z');
    assert.equal(snap.runs[0].updated_at, '2026-12-28T10:01:00Z');

    assert.deepEqual(
      snap.mini_office_agents.map((a) => `${a.task_id}:${a.status}`),
      [
        't-ask:needs_input',
        't-run:running',
        't-fail:failed',
        't-pend:pending',
        't-done:completed',
      ],
    );
  } finally {
    clearLocalManifestCache();
    fs.rmSync(homeDir, { recursive: true, force: true });
  }
});

test('replyLocalTaskCli spawns castrun reply with shell:false argv array and handles success/errors', async () => {
  const calls = [];
  const spawnOk = (bin, argv, opts) => {
    calls.push({ bin, argv, opts });
    const child = new EventEmitter();
    child.stdout = new EventEmitter();
    child.stderr = new EventEmitter();
    child.kill = () => {};
    queueMicrotask(() => {
      child.stdout.emit('data', Buffer.from(JSON.stringify({ ok: true, resumed: true })));
      child.emit('close', 0);
    });
    return child;
  };

  const res = await replyLocalTaskCli({
    homeDir: '/Users/demo/.castrun',
    origin: 'cursor',
    runId: 'run-1',
    taskId: 't-1',
    optionId: 'opt-a',
    answer: 'extra note',
    castrunBin: '/usr/local/bin/castrun',
    spawnImpl: spawnOk,
  });

  assert.equal(res.ok, true);
  assert.equal(res.fallback, 'cli');
  assert.deepEqual(res.data, { ok: true, resumed: true });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].bin, '/usr/local/bin/castrun');
  assert.deepEqual(calls[0].argv, [
    'reply',
    'run-1',
    't-1',
    '--option',
    'opt-a',
    '--answer',
    'extra note',
    '--origin',
    'cursor',
    '--detach',
    '--json',
  ]);
  assert.equal(calls[0].opts.shell, false);
  assert.equal(calls[0].opts.env.CASTRUN_HOME, path.resolve('/Users/demo/.castrun'));
  assert.equal(calls[0].opts.env.PYTHONUTF8, '1');

  // Validation rejects empty optionId + answer without spawning
  const invalidRes = await replyLocalTaskCli({
    homeDir: '/Users/demo/.castrun',
    runId: 'run-1',
    taskId: 't-1',
    spawnImpl: () => {
      throw new Error('should not spawn');
    },
  });
  assert.equal(invalidRes.ok, false);
  assert.equal(invalidRes.fallback, 'cli');
  assert.ok(invalidRes.error);

  // Non-zero exit code returns ok: false
  const failRes = await replyLocalTaskCli({
    homeDir: '/Users/demo/.castrun',
    runId: 'run-1',
    taskId: 't-1',
    answer: 'yes',
    spawnImpl: () => {
      const child = new EventEmitter();
      child.stdout = new EventEmitter();
      child.stderr = new EventEmitter();
      child.kill = () => {};
      queueMicrotask(() => {
        child.stderr.emit('data', Buffer.from('task not waiting for input'));
        child.emit('close', 1);
      });
      return child;
    },
  });
  assert.equal(failRes.ok, false);
  assert.equal(failRes.fallback, 'cli');
  assert.match(failRes.error, /task not waiting for input/);
});

test('buildPanelOpenPlan appends allowlisted tab and ignores invalid tab values', () => {
  const diffBrowser = buildPanelOpenPlan({
    hostId: 'cursor',
    origin: 'cursor',
    clickTarget: 'browser',
    adminPort: 28891,
    runId: 'run-9',
    taskId: 't-2',
    tab: 'diff',
  });
  assert.equal(
    diffBrowser.url,
    'http://127.0.0.1:28891/?origin=cursor&run=run-9&task=t-2&tab=diff',
  );

  const logsIde = buildPanelOpenPlan({
    hostId: 'cursor',
    origin: 'cursor',
    clickTarget: 'auto',
    adminPort: 28891,
    runId: 'run-9',
    tab: 'logs',
  });
  assert.equal(
    logsIde.uri,
    'cursor://netizen7777.castrun-ide/open?origin=cursor&run=run-9&tab=logs',
  );
  assert.equal(
    logsIde.fallbackUrl,
    'http://127.0.0.1:28891/?origin=cursor&run=run-9&tab=logs',
  );

  const invalidTabPlan = buildPanelOpenPlan({
    hostId: 'cursor',
    origin: 'cursor',
    clickTarget: 'auto',
    adminPort: 28891,
    runId: 'run-9',
    tab: 'evil&x=1',
  });
  assert.equal(
    invalidTabPlan.uri,
    'cursor://netizen7777.castrun-ide/open?origin=cursor&run=run-9',
  );
  assert.ok(!invalidTabPlan.uri.includes('tab='));
  assert.ok(!invalidTabPlan.fallbackUrl.includes('tab='));
});

test('OverlayDaemon handles replyTask via Admin API (with CSRF retry) and CLI offline fallback, and forwards openPanel tab', async () => {
  const homeDir = makeTempDir();
  try {
    // Part 1: Admin API online with 403 CSRF retry + openPanel tab forwarding
    const apiCalls = [];
    let csrfToken = 'csrf-1';
    let replyAttempt = 0;

    const fetchMock = async (url, init = {}) => {
      const method = init.method || 'GET';
      const body = init.body ? JSON.parse(init.body) : null;
      apiCalls.push({ method, url, headers: init.headers || {}, body });

      if (url.includes('/api/state?limit=1')) {
        return { status: 200, text: async () => JSON.stringify({ csrf_token: csrfToken }) };
      }
      if (url.includes('/api/monitor/config')) {
        return { status: 200, text: async () => JSON.stringify({ capsule: { enabled: true, click_target: 'auto' } }) };
      }
      if (url.includes('/api/monitor/capsule')) {
        return { status: 200, text: async () => JSON.stringify({ origin: 'antigravity', active_count: 1, runs: [] }) };
      }
      if (url.includes('/api/runs/run-1/tasks/t-1/reply')) {
        replyAttempt += 1;
        if (replyAttempt === 1) {
          csrfToken = 'csrf-2';
          return { status: 403, text: async () => JSON.stringify({ error: 'stale csrf' }) };
        }
        assert.equal(init.headers['X-CSRF-Token'], 'csrf-2');
        return { status: 200, text: async () => JSON.stringify({ ok: true, resumed: true }) };
      }
      if (url.includes('/api/monitor/focus')) {
        return { status: 200, text: async () => JSON.stringify({ ok: true, focus: body }) };
      }
      return { status: 404, text: async () => '{}' };
    };

    const evals = [];
    const fakeSession = {
      key: 'antigravity_desktop:ag-1',
      hostId: 'antigravity_desktop',
      origin: 'antigravity',
      targetId: 'ag-1',
      wsUrl: 'ws://127.0.0.1:9223/devtools/page/ag-1',
      port: 9223,
      lastPushedJson: '',
      client: {
        connected: true,
        async evaluate(expr) {
          evals.push(expr);
          if (expr.includes(REVEAL_HOOK_NAME)) {
            return { result: { value: { ok: true, mode: 'host_pane' } } };
          }
          return { result: { value: true } };
        },
        close() {
          this.connected = false;
        },
      },
    };

    const daemon = new OverlayDaemon({
      homeDir,
      adminPort: 28891,
      fetchImpl: fetchMock,
      now: () => 1_700_000_000_000,
    });
    daemon.sessions.set(fakeSession.key, fakeSession);

    const replyRes = await daemon.handleBindingCalled(fakeSession, {
      name: RPC_BINDING_NAME,
      payload: JSON.stringify({
        action: 'replyTask',
        requestId: 'req-1',
        runId: 'run-1',
        taskId: 't-1',
        optionId: 'opt-1',
        answer: 'go ahead',
        origin: 'antigravity',
      }),
    });

    assert.equal(replyRes.handled, true);
    assert.equal(replyRes.ok, true);
    assert.equal(replyAttempt, 2);
    const replyCall = apiCalls.filter((c) => c.url.includes('/api/runs/run-1/tasks/t-1/reply'))[1];
    assert.deepEqual(replyCall.body, {
      origin: 'antigravity',
      option_id: 'opt-1',
      answer: 'go ahead',
    });

    const replyCallbackExpr = evals.find((e) => e.includes('__castrunOverlayReplyResult'));
    assert.ok(replyCallbackExpr, 'expected __castrunOverlayReplyResult callback');
    assert.match(replyCallbackExpr, /"requestId":"req-1"/);
    assert.match(replyCallbackExpr, /"ok":true/);
    assert.ok(
      evals.some((e) => e.includes(UPDATE_HOOK_NAME)),
      'expected immediate pollAndPushState refresh on reply success',
    );

    // openPanel with tab: 'diff' forwards tab to focus API, local focus file, and reveal hook
    const openRes = await daemon.handleBindingCalled(fakeSession, {
      name: RPC_BINDING_NAME,
      payload: JSON.stringify({
        action: 'openPanel',
        runId: 'run-1',
        taskId: 't-1',
        tab: 'diff',
        origin: 'antigravity',
      }),
    });
    assert.equal(openRes.handled, true);
    assert.equal(
      openRes.plan.fallbackUrl,
      'http://127.0.0.1:28891/?origin=antigravity&run=run-1&task=t-1&tab=diff',
    );
    const focusCall = apiCalls.find((c) => c.url.includes('/api/monitor/focus'));
    assert.equal(focusCall.body.tab, 'diff');
    const localFocus = JSON.parse(
      fs.readFileSync(path.join(homeDir, 'state', 'monitor_focus.json'), 'utf8'),
    );
    assert.equal(localFocus.antigravity_desktop.tab, 'diff');
    const revealExpr = evals.find((e) => e.includes(REVEAL_HOOK_NAME));
    assert.match(revealExpr, /"tab":"diff"/);

    // Part 2: Admin API offline -> CLI fallback with shell:false argv verification
    const cliCalls = [];
    const offlineEvals = [];
    const offlineSession = {
      ...fakeSession,
      lastPushedJson: '',
      client: {
        connected: true,
        async evaluate(expr) {
          offlineEvals.push(expr);
          return { result: { value: true } };
        },
        close() {
          this.connected = false;
        },
      },
    };

    const offlineDaemon = new OverlayDaemon({
      homeDir,
      adminPort: 28891,
      fetchImpl: async () => {
        const err = new Error('ECONNREFUSED');
        err.code = 'ECONNREFUSED';
        throw err;
      },
      replyLocalTaskCli: (opts) =>
        replyLocalTaskCli({
          ...opts,
          spawnImpl: (bin, argv, spawnOpts) => {
            cliCalls.push({ bin, argv, spawnOpts });
            const child = new EventEmitter();
            child.stdout = new EventEmitter();
            child.stderr = new EventEmitter();
            child.kill = () => {};
            queueMicrotask(() => {
              child.stdout.emit('data', Buffer.from(JSON.stringify({ ok: true, mode: 'cli' })));
              child.emit('close', 0);
            });
            return child;
          },
        }),
    });
    offlineDaemon.sessions.set(offlineSession.key, offlineSession);

    const offlineReply = await offlineDaemon.handleBindingCalled(offlineSession, {
      name: RPC_BINDING_NAME,
      payload: JSON.stringify({
        action: 'replyTask',
        requestId: 'req-offline',
        runId: 'run-2',
        taskId: 't-2',
        answer: 'approved offline',
        origin: 'antigravity',
      }),
    });

    assert.equal(offlineReply.handled, true);
    assert.equal(offlineReply.ok, true);
    assert.equal(offlineReply.result.fallback, 'cli');
    assert.equal(cliCalls.length, 1);
    assert.equal(cliCalls[0].spawnOpts.shell, false);
    assert.deepEqual(cliCalls[0].argv, [
      'reply',
      'run-2',
      't-2',
      '--answer',
      'approved offline',
      '--origin',
      'antigravity',
      '--detach',
      '--json',
    ]);

    const offlineCb = offlineEvals.find((e) => e.includes('__castrunOverlayReplyResult'));
    assert.ok(offlineCb, 'expected __castrunOverlayReplyResult callback on CLI fallback');
    assert.match(offlineCb, /"requestId":"req-offline"/);
    assert.match(offlineCb, /"ok":true/);
    assert.ok(
      offlineEvals.some((e) => e.includes(UPDATE_HOOK_NAME)),
      'expected immediate pollAndPushState refresh after CLI fallback reply',
    );
  } finally {
    clearLocalManifestCache();
    fs.rmSync(homeDir, { recursive: true, force: true });
  }
});

test('collectLocalCapsuleSnapshot merges streaming step_update and acp_update deltas cleanly', () => {
  const homeDir = fs.mkdtempSync(path.join(os.tmpdir(), 'castrun-local-stream-merge-'));
  try {
    clearLocalManifestCache();
    const runDir = path.join(homeDir, 'runs', 'antigravity', 'run-stream');
    fs.mkdirSync(path.join(runDir, 'tasks', 't-agy'), { recursive: true });
    fs.mkdirSync(path.join(runDir, 'tasks', 't-tool'), { recursive: true });
    fs.mkdirSync(path.join(runDir, 'tasks', 't-acp'), { recursive: true });

    fs.writeFileSync(
      path.join(runDir, 'manifest.json'),
      JSON.stringify({
        run_id: 'run-stream',
        status: 'running',
        created_at: '2026-12-28T15:00:00Z',
        runner_pid: 55555,
        plan: {
          name: 'stream-merge-test',
          tasks: [
            { id: 't-agy', role: 'builder' },
            { id: 't-tool', role: 'scout' },
            { id: 't-acp', role: 'reviewer' },
          ],
        },
        routes: [
          { task_id: 't-agy', worker: 'antigravity', role: 'builder' },
          { task_id: 't-tool', worker: 'antigravity', role: 'scout' },
          { task_id: 't-acp', worker: 'codex', role: 'reviewer' },
        ],
        results: {},
      }),
      'utf8',
    );

    for (const tid of ['t-agy', 't-tool', 't-acp']) {
      fs.writeFileSync(
        path.join(runDir, 'tasks', tid, 'status.json'),
        JSON.stringify({ status: 'running', started_at: '2026-12-28T15:00:05Z' }),
        'utf8',
      );
    }

    // 1) Antigravity fragmented agent_response deltas + cross-chunk secret + trailing DONE newline
    fs.writeFileSync(
      path.join(runDir, 'tasks', 't-agy', 'events.jsonl'),
      [
        JSON.stringify({ event: 'step_update', step_update: { conversation_id: 'c1', step_index: 5, state: 'DONE', step_type: 'tool', tool_name: 'write_file' } }),
        JSON.stringify({ event: 'step_update', step_update: { conversation_id: 'c1', step_index: 6, state: 'ACTIVE', step_type: 'agent_response', text_delta: 'Finished wiring ' } }),
        JSON.stringify({ event: 'step_update', step_update: { conversation_id: 'c1', step_index: 6, state: 'ACTIVE', step_type: 'agent_response', text_delta: 'auth header Bearer ' } }),
        JSON.stringify({ event: 'step_update', step_update: { conversation_id: 'c1', step_index: 6, state: 'ACTIVE', step_type: 'agent_response', text_delta: 'sk-abcdefghijklmnopqrstuv ' } }),
        JSON.stringify({ event: 'step_update', step_update: { conversation_id: 'c1', step_index: 6, state: 'ACTIVE', step_type: 'agent_response', text_delta: 'in `role_wir' } }),
        JSON.stringify({ event: 'step_update', step_update: { conversation_id: 'c1', step_index: 6, state: 'ACTIVE', step_type: 'agent_response', text_delta: 'ing.go`.' } }),
        JSON.stringify({ event: 'step_update', step_update: { conversation_id: 'c1', step_index: 6, state: 'DONE', step_type: 'agent_response', text_delta: '\n' } }),
      ].join('\n') + '\n',
      'utf8',
    );

    // 2) Antigravity tool step extracts tool_name instead of generic "step: tool"
    fs.writeFileSync(
      path.join(runDir, 'tasks', 't-tool', 'events.jsonl'),
      JSON.stringify({
        event: 'step_update',
        step_update: { conversation_id: 'c2', step_index: 2, state: 'ACTIVE', step_type: 'tool', tool_name: 'read_file' },
      }) + '\n',
      'utf8',
    );

    // 3) ACP streaming agent_message_chunk deltas merged into one sentence
    fs.writeFileSync(
      path.join(runDir, 'tasks', 't-acp', 'events.jsonl'),
      [
        JSON.stringify({ type: 'acp_update', update_type: 'agent_message_chunk', text: 'Checking ' }),
        JSON.stringify({ type: 'acp_update', update_type: 'agent_message_chunk', text: 'diff coverage ' }),
        JSON.stringify({ type: 'acp_update', update_type: 'agent_message_chunk', text: 'now.' }),
      ].join('\n') + '\n',
      'utf8',
    );

    const snap = collectLocalCapsuleSnapshot({
      homeDir,
      origin: 'antigravity',
      nowMs: Date.parse('2026-12-28T15:01:00Z'),
      isPidAlive: (pid) => pid === 55555,
    });

    const byTask = new Map(snap.mini_office_agents.map((a) => [a.task_id, a]));
    assert.match(byTask.get('t-agy').latest_title, /^reply: Finished wiring auth header/);
    assert.match(byTask.get('t-agy').latest_title, /`role_wiring\.go`\./);
    assert.match(byTask.get('t-agy').latest_title, /\[REDACTED\]/);
    assert.doesNotMatch(byTask.get('t-agy').latest_title, /sk-abcdefghijklmnopqrstuv/);

    assert.equal(byTask.get('t-tool').latest_title, 'tool: read_file');
    assert.equal(byTask.get('t-acp').latest_title, 'reply: Checking diff coverage now.');
  } finally {
    clearLocalManifestCache();
    fs.rmSync(homeDir, { recursive: true, force: true });
  }
});

test('classifyHostTarget rejects file viewers, popups with openerId, auxiliaryWindow, webviews, about:blank, and DevTools while allowing valid main windows', () => {
  // 1. Antigravity Desktop rejected targets: local .json, preview, file-viewer, openerId popup, about:blank, DevTools
  const agRejected = [
    {
      id: 'ag-json-file',
      type: 'page',
      title: 'plan.json - Antigravity',
      url: 'file:///Users/demo/sample-app/plan.json',
      webSocketDebuggerUrl: 'ws://127.0.0.1:9223/devtools/page/ag-json-file',
    },
    {
      id: 'ag-app-json',
      type: 'page',
      title: 'Antigravity',
      url: 'app://localhost/Users/demo/sample-app/plan.json',
      webSocketDebuggerUrl: 'ws://127.0.0.1:9223/devtools/page/ag-app-json',
    },
    {
      id: 'ag-preview-url',
      type: 'page',
      title: 'Antigravity',
      url: 'file:///Applications/Antigravity.app/Contents/Resources/app/preview.html',
      webSocketDebuggerUrl: 'ws://127.0.0.1:9223/devtools/page/ag-preview-url',
    },
    {
      id: 'ag-file-viewer-url',
      type: 'page',
      title: 'Antigravity',
      url: 'app://localhost/file-viewer/plan',
      webSocketDebuggerUrl: 'ws://127.0.0.1:9223/devtools/page/ag-file-viewer-url',
    },
    {
      id: 'ag-popup-opener',
      type: 'page',
      openerId: 'ag-main-1',
      title: 'Antigravity',
      url: 'file:///Applications/Antigravity.app/Contents/Resources/app/index.html',
      webSocketDebuggerUrl: 'ws://127.0.0.1:9223/devtools/page/ag-popup-opener',
    },
    {
      id: 'ag-blank',
      type: 'page',
      title: 'Antigravity',
      url: 'about:blank',
      webSocketDebuggerUrl: 'ws://127.0.0.1:9223/devtools/page/ag-blank',
    },
    {
      id: 'ag-devtools',
      type: 'page',
      title: 'DevTools',
      url: 'devtools://devtools/bundled/inspector.html',
      webSocketDebuggerUrl: 'ws://127.0.0.1:9223/devtools/page/ag-devtools',
    },
  ];
  for (const target of agRejected) {
    assert.equal(
      classifyHostTarget('antigravity_desktop', target, { adminPort: 28891 }),
      null,
      `expected antigravity_desktop to reject ${target.id}`,
    );
  }

  // 2. IDE rejected targets: auxiliaryWindow.html, vscode-webview://, about:blank, DevTools, openerId popup
  const ideRejected = [
    {
      id: 'ide-aux-win',
      type: 'page',
      title: 'Auxiliary Window',
      url: 'vscode-file://vscode-app/Applications/Cursor.app/out/vs/code/electron-browser/workbench/auxiliaryWindow.html',
      webSocketDebuggerUrl: 'ws://127.0.0.1:9222/devtools/page/ide-aux-win',
    },
    {
      id: 'ide-webview',
      type: 'page',
      title: 'Preview',
      url: 'vscode-webview://1a2b3c/index.html',
      webSocketDebuggerUrl: 'ws://127.0.0.1:9222/devtools/page/ide-webview',
    },
    {
      id: 'ide-blank',
      type: 'page',
      title: '',
      url: 'about:blank',
      webSocketDebuggerUrl: 'ws://127.0.0.1:9222/devtools/page/ide-blank',
    },
    {
      id: 'ide-devtools',
      type: 'page',
      title: 'DevTools',
      url: 'devtools://devtools/bundled/inspector.html',
      webSocketDebuggerUrl: 'ws://127.0.0.1:9222/devtools/page/ide-devtools',
    },
    {
      id: 'ide-opener-popup',
      type: 'page',
      openerId: 'ide-main-1',
      title: 'sample-app — Cursor',
      url: 'vscode-file://vscode-app/Applications/Cursor.app/out/vs/code/electron-browser/workbench/workbench.html',
      webSocketDebuggerUrl: 'ws://127.0.0.1:9222/devtools/page/ide-opener-popup',

    },
  ];
  for (const ideHost of ['vscode', 'cursor', 'codebuddy', 'antigravity_ide']) {
    for (const target of ideRejected) {
      assert.equal(
        classifyHostTarget(ideHost, target, { adminPort: 28891 }),
        null,
        `expected ${ideHost} to reject ${target.id}`,
      );
    }
  }

  // 3. Valid main windows remain allowed
  for (const ideHost of ['vscode', 'cursor', 'codebuddy', 'antigravity_ide']) {
    const okIde = classifyHostTarget(ideHost, {
      id: `${ideHost}-main`,
      type: 'page',
      title: 'sample-app',
      url: 'vscode-file://vscode-app/Applications/IDE.app/out/vs/code/electron-browser/workbench/workbench.html',
      webSocketDebuggerUrl: `ws://127.0.0.1:9222/devtools/page/${ideHost}-main`,
    });
    assert.equal(okIde?.hostId, ideHost);
    assert.equal(okIde?.targetId, `${ideHost}-main`);
  }

  const okAgFile = classifyHostTarget('antigravity_desktop', {
    id: 'ag-main-file',
    type: 'page',
    title: 'Antigravity',
    url: 'file:///Applications/Antigravity.app/Contents/Resources/app/index.html',
    webSocketDebuggerUrl: 'ws://127.0.0.1:9223/devtools/page/ag-main-file',
  });
  assert.equal(okAgFile?.hostId, 'antigravity_desktop');
  assert.equal(okAgFile?.targetId, 'ag-main-file');

  const okAgLoopback = classifyHostTarget(
    'antigravity_desktop',
    {
      id: 'ag-main-http',
      type: 'page',
      title: 'sample-app - Antigravity',
      url: 'http://127.0.0.1:54496/c/12345678?project=sample-app',
      webSocketDebuggerUrl: 'ws://127.0.0.1:54491/devtools/page/ag-main-http',
    },
    { adminPort: 28891 },
  );
  assert.equal(okAgLoopback?.hostId, 'antigravity_desktop');
  assert.equal(okAgLoopback?.targetId, 'ag-main-http');
});

test('OverlayDaemon _verifyOrHealSession and _refreshHostStateCount avoid re-inject loop in unmounted_wait', async () => {
  const homeDir = makeTempDir('castrun-wait-home-');
  const hostFilesDir = makeTempDir('castrun-wait-hosts-');
  try {
    const agPortFile = path.join(hostFilesDir, 'ag-port');
    fs.writeFileSync(agPortFile, '9223\n/devtools/browser/ag-wait\n', 'utf8');

    let hookAlive = false;
    let overlayMounted = false;

    const fetchMock = async (url) => {
      if (url.includes('/api/monitor/config')) {
        return {
          status: 200,
          text: async () =>
            JSON.stringify({
              appearance: { language: 'zh-CN' },
              capsule: { enabled: true, hosts: { antigravity_desktop: true } },
            }),
        };
      }
      if (url.includes('/api/monitor/capsule')) {
        return {
          status: 200,
          text: async () => JSON.stringify({ origin: 'antigravity', active_count: 0, runs: [] }),
        };
      }
      return { status: 404, text: async () => '{}' };
    };

    const socketsByUrl = new Map();
    const daemon = new OverlayDaemon({
      homeDir,
      adminPort: 28891,
      fetchImpl: fetchMock,
      fetchTargetsFn: async () => [
        {
          id: 'ag-main',
          type: 'page',
          title: 'sample-app - Antigravity',
          url: 'file:///Applications/Antigravity.app/Contents/Resources/app/index.html',
          webSocketDebuggerUrl: 'ws://127.0.0.1:9223/devtools/page/ag-main',
        },
      ],
      getHostPortPathsFn: (hostId) =>
        hostId === 'antigravity_desktop' ? [agPortFile] : [path.join(hostFilesDir, `${hostId}-missing`)],
      createCdpClient: () =>
        new CdpClient({
          webSocketFactory: (url) => {
            const ws = new FakeWebSocket(url, (msg, sock) => {
              if (msg.method === 'Runtime.evaluate') {
                const expr = String(msg.params?.expression || '');
                if (expr.includes('INITIAL_OPTIONS')) {
                  hookAlive = true;
                  overlayMounted = false;
                  sock.emitServerMessage({
                    id: msg.id,
                    result: {
                      result: {
                        type: 'object',
                        value: { mounted: false, strategy: 'unmounted_wait', reason: 'no_valid_titlebar' },
                      },
                    },
                  });
                  return;
                }
                if (expr.includes(`window[${JSON.stringify(UPDATE_HOOK_NAME)}]`)) {
                  sock.emitServerMessage({
                    id: msg.id,
                    result: {
                      result: {
                        type: 'object',
                        value: { alive: hookAlive, mounted: overlayMounted },
                      },
                    },
                  });
                  return;
                }
                if (expr.includes('__castrunOverlayState?.mounted')) {
                  sock.emitServerMessage({
                    id: msg.id,
                    result: { result: { type: 'boolean', value: overlayMounted } },
                  });
                  return;
                }
              }
              sock.emitServerMessage({ id: msg.id, result: {} });
            });
            socketsByUrl.set(url, ws);
            return ws;
          },
        }),
    });

    // 1. Initial inject enters unmounted_wait (hook alive, DOM not mounted)
    await daemon.scanAndMountHosts();
    const ws = socketsByUrl.get('ws://127.0.0.1:9223/devtools/page/ag-main');
    assert.ok(ws);
    const countInjects = () =>
      ws.sent.filter((m) => m.method === 'Runtime.evaluate' && m.params.expression.includes('INITIAL_OPTIONS')).length;
    assert.equal(countInjects(), 1);
    assert.equal(daemon.hostStates.antigravity_desktop.mounted, false);
    assert.equal(daemon.hostStates.antigravity_desktop.targets, 1);

    // 2. Repeated scans call _verifyOrHealSession -> hookAlive=true, mounted=false must NOT trigger re-inject loop
    await daemon.scanAndMountHosts();
    await daemon.scanAndMountHosts();
    assert.equal(countInjects(), 1, 'unmounted_wait with live update hook must never trigger re-inject loop');
    assert.equal(daemon.hostStates.antigravity_desktop.mounted, false);
    assert.equal(daemon.hostStates.antigravity_desktop.targets, 1);

    // _refreshHostStateCount preserves mounted=false and targets=1
    daemon._refreshHostStateCount('antigravity_desktop');
    assert.equal(daemon.hostStates.antigravity_desktop.mounted, false);
    assert.equal(daemon.hostStates.antigravity_desktop.targets, 1);

    // 3. Once the page mounts lazily into its titlebar, next scan updates mounted=true without re-injecting
    overlayMounted = true;
    await daemon.scanAndMountHosts();
    assert.equal(countInjects(), 1);
    assert.equal(daemon.hostStates.antigravity_desktop.mounted, true);
    assert.equal(daemon.hostStates.antigravity_desktop.targets, 1);

    await daemon.shutdown('test_done');
  } finally {
    fs.rmSync(homeDir, { recursive: true, force: true });
    fs.rmSync(hostFilesDir, { recursive: true, force: true });
  }
});

test('OverlayDaemon persists acknowledgeFailure per origin and broadcasts immediately across antigravity_desktop and antigravity_ide', async () => {
  const homeDir = makeTempDir('castrun-daemon-ack-');
  const hostFilesDir = makeTempDir('castrun-hosts-ack-');
  try {
    const desktopPortFile = path.join(hostFilesDir, 'Antigravity', 'DevToolsActivePort');
    const idePortFile = path.join(hostFilesDir, 'Antigravity IDE', 'DevToolsActivePort');
    fs.mkdirSync(path.dirname(desktopPortFile), { recursive: true });
    fs.mkdirSync(path.dirname(idePortFile), { recursive: true });
    fs.writeFileSync(desktopPortFile, '9231\n/devtools/browser/ag-desktop\n', 'utf-8');
    fs.writeFileSync(idePortFile, '9232\n/devtools/browser/ag-ide\n', 'utf-8');

    const failedSnapshot = {
      origin: 'antigravity',
      active_count: 0,
      failed_tasks: 0,
      has_unread_failure: true,
      runs: [
        {
          run_id: 'run-fail-99',
          run_name: 'Old Failed Run',
          status: 'failed',
          failed_count: 1,
          updated_at: '2026-12-29T07:00:00Z',
        },
      ],
      capsule_config: { enabled: true, hosts: { antigravity_desktop: true, antigravity_ide: true } },
    };

    const socketsByUrl = new Map();
    const fetchMock = async (url) => {
      if (url.includes('/api/monitor/config')) {
        return {
          status: 200,
          text: async () =>
            JSON.stringify({
              appearance: { language: 'zh-CN' },
              capsule: {
                enabled: true,
                click_target: 'auto',
                hosts: { antigravity_desktop: true, antigravity_ide: true },
              },
            }),
        };
      }
      if (url.includes('/api/monitor/capsule')) {
        return { status: 200, text: async () => JSON.stringify(failedSnapshot) };
      }
      return { status: 404, text: async () => '{}' };
    };
    const makeDaemon = () =>
      new OverlayDaemon({
        homeDir,
        standalone: true,
        adminPort: 28891,
        fetchImpl: fetchMock,
        getHostPortPathsFn: (hostId) => {
          if (hostId === 'antigravity_desktop') return [desktopPortFile];
          if (hostId === 'antigravity_ide') return [idePortFile];
          return [path.join(hostFilesDir, `${hostId}-missing`)];
        },
        fetchTargetsFn: async (port) => {
          if (port === 9231) {
            return [
              {
                id: 'ag-desktop-main',
                type: 'page',
                title: 'sample-app - Antigravity',
                url: 'file:///Applications/Antigravity.app/Contents/Resources/app/index.html',
                webSocketDebuggerUrl: 'ws://127.0.0.1:9231/devtools/page/ag-desktop-main',
              },
            ];
          }
          if (port === 9232) {
            return [
              {
                id: 'ag-ide-main',
                type: 'page',
                title: 'sample-app — Antigravity IDE',
                url: 'vscode-file://vscode-app/out/vs/code/electron-browser/workbench/workbench.html',
                webSocketDebuggerUrl: 'ws://127.0.0.1:9232/devtools/page/ag-ide-main',
              },
            ];
          }
          return [];
        },
        createCdpClient: () =>
          new CdpClient({
            webSocketFactory: (url) => {
              const ws = new FakeWebSocket(url, (msg, sock) => {
                if (msg.method === 'Runtime.evaluate') {
                  const expr = String(msg.params?.expression || '');
                  if (expr.includes('INITIAL_OPTIONS')) {
                    sock.emitServerMessage({
                      id: msg.id,
                      result: { result: { type: 'object', value: { mounted: true, strategy: 'titlebar_container' } } },
                    });
                    return;
                  }
                  sock.emitServerMessage({
                    id: msg.id,
                    result: { result: { type: 'boolean', value: true } },
                  });
                  return;
                }
                sock.emitServerMessage({ id: msg.id, result: {} });
              });
              socketsByUrl.set(url, ws);
              return ws;
            },
          }),
      });

    const daemon = makeDaemon();
    await daemon.scanAndMountHosts();

    const desktopWs = socketsByUrl.get('ws://127.0.0.1:9231/devtools/page/ag-desktop-main');
    const ideWs = socketsByUrl.get('ws://127.0.0.1:9232/devtools/page/ag-ide-main');
    assert.ok(desktopWs, 'antigravity_desktop session should connect');
    assert.ok(ideWs, 'antigravity_ide session should connect');

    const desktopSession = [...daemon.sessions.values()].find((s) => s.hostId === 'antigravity_desktop');
    assert.ok(desktopSession);

    const sig = 'run-fail-99|failed|1|2026-12-29T07:00:00Z';
    const ackRes = await daemon.handleBindingCalled(desktopSession, {
      name: RPC_BINDING_NAME,
      payload: JSON.stringify({
        action: 'acknowledgeFailure',
        origin: 'antigravity',
        failureSignature: sig,
      }),
    });
    assert.equal(ackRes.handled, true);
    assert.equal(ackRes.action, 'acknowledgeFailure');

    // 1. Persisted on disk per origin
    const ackState = readLocalCapsuleAckState(homeDir);
    assert.equal(ackState.antigravity?.failure_signature, sig);

    // 2. Broadcasted immediately to Antigravity IDE session
    const ideUpdates = ideWs.sent.filter(
      (m) => m.method === 'Runtime.evaluate' && String(m.params?.expression || '').includes(UPDATE_HOOK_NAME)
    );
    assert.ok(
      ideUpdates.some((m) => String(m.params.expression).includes(`"acknowledgedFailureSig":${JSON.stringify(sig)}`)),
      'antigravity_ide must immediately receive acknowledgedFailureSig update'
    );

    await daemon.shutdown('test_done');

    // 3. New daemon instance (simulating restart / newly attached window) injects with persisted acknowledgedFailureSig
    socketsByUrl.clear();
    const restartedDaemon = makeDaemon();
    await restartedDaemon.scanAndMountHosts();
    const restartedIdeWs = socketsByUrl.get('ws://127.0.0.1:9232/devtools/page/ag-ide-main');
    assert.ok(restartedIdeWs);
    const injectEval = restartedIdeWs.sent.find(
      (m) => m.method === 'Runtime.evaluate' && String(m.params?.expression || '').includes('INITIAL_OPTIONS')
    );
    assert.ok(injectEval);
    assert.ok(
      String(injectEval.params.expression).includes(`"acknowledgedFailureSig":${JSON.stringify(sig)}`),
      'restarted daemon must inject persisted acknowledgedFailureSig into newly mounted windows'
    );
    await restartedDaemon.shutdown('test_done');

    // Also verify writeLocalCapsuleAckState helper directly supports clearing
    writeLocalCapsuleAckState(homeDir, 'antigravity', '');
    assert.deepEqual(readLocalCapsuleAckState(homeDir), {});
  } finally {
    fs.rmSync(homeDir, { recursive: true, force: true });
    fs.rmSync(hostFilesDir, { recursive: true, force: true });
  }
});

test('defaultIsPidAlive and isPosixZombiePid reject POSIX zombie states on Linux and macOS', () => {
  assert.equal(parseProcStatState('1234 (node) Z 1 1 1'), 'Z');
  assert.equal(parseProcStatState('1234 (node (worker 1)) X 1 1 1'), 'X');
  assert.equal(parseProcStatState('1234 (node) S 1 1 1'), 'S');
  assert.equal(parseProcStatState('bad'), '');

  assert.equal(
    isPosixZombiePid(99999, {
      platform: 'linux',
      readFileSync: () => '99999 (node (overlay)) Z 1 99999 99999',
    }),
    true,
  );
  assert.equal(
    isPosixZombiePid(99999, {
      platform: 'linux',
      readFileSync: () => '99999 (node) S 1 99999 99999',
    }),
    false,
  );
  assert.equal(
    isPosixZombiePid(99999, {
      platform: 'darwin',
      execFileSync: () => 'Z+\n',
    }),
    true,
  );
  assert.equal(
    isPosixZombiePid(99999, {
      platform: 'darwin',
      execFileSync: () => 'Ss\n',
    }),
    false,
  );
  assert.equal(isPosixZombiePid(99999, { platform: 'win32' }), false);
  assert.equal(isPosixZombiePid(process.pid), false);

  assert.equal(defaultIsPidAlive(process.pid), true);
  assert.equal(
    defaultIsPidAlive(99999, {
      killFn: () => {},
      isZombiePid: () => true,
    }),
    false,
  );
  assert.equal(
    defaultIsPidAlive(99999, {
      killFn: () => {},
      isZombiePid: () => false,
    }),
    true,
  );
});

test('CLI daemon entry stays alive with zero CDP targets and shuts down cleanly on SIGTERM', async () => {
  const homeDir = makeTempDir('castrun-daemon-keepalive-');
  const fakeUserHome = makeTempDir('castrun-user-home-');
  const daemonScript = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../daemon.mjs');
  const statusPath = path.join(homeDir, 'overlay-status.json');
  const lockPath = path.join(homeDir, 'overlay-daemon.lock');

  const child = spawn(
    process.execPath,
    [daemonScript, '--home', homeDir, '--port', '29998', '--standalone'],
    {
      stdio: ['ignore', 'pipe', 'pipe'],
      env: {
        ...process.env,
        HOME: fakeUserHome,
        USERPROFILE: fakeUserHome,
        APPDATA: fakeUserHome,
        LOCALAPPDATA: fakeUserHome,
        XDG_CONFIG_HOME: fakeUserHome,
      },
    },
  );

  let stderrBuf = '';
  child.stderr.on('data', (chunk) => {
    stderrBuf += String(chunk);
  });

  try {
    const deadline = Date.now() + 5000;
    while (Date.now() < deadline) {
      if (child.exitCode !== null) {
        assert.fail(`daemon exited prematurely with code ${child.exitCode}: ${stderrBuf}`);
      }
      if (fs.existsSync(statusPath)) {
        break;
      }
      await new Promise((r) => setTimeout(r, 30));
    }
    assert.equal(fs.existsSync(statusPath), true, 'overlay-status.json should be written');

    // Keep waiting after initial scan with 0 targets — unref'd timers would have exited immediately here.
    await new Promise((r) => setTimeout(r, 400));
    assert.equal(child.exitCode, null, `daemon must stay alive with 0 targets: ${stderrBuf}`);
    assert.equal(defaultIsPidAlive(child.pid), true);

    const exitPromise = new Promise((resolve) => {
      child.once('exit', (code, signal) => resolve({ code, signal }));
    });
    child.kill('SIGTERM');
    const exitRes = await Promise.race([
      exitPromise,
      new Promise((_, reject) => setTimeout(() => reject(new Error('timeout waiting for SIGTERM exit')), 4000)),
    ]);
    assert.equal(exitRes.code, 0);
    assert.equal(fs.existsSync(lockPath), false, 'SIGTERM shutdown should clean lock file');
  } finally {
    if (child.exitCode === null) {
      try {
        child.kill('SIGKILL');
      } catch (_err) {
        // ignore
      }
    }
    fs.rmSync(homeDir, { recursive: true, force: true });
    fs.rmSync(fakeUserHome, { recursive: true, force: true });
  }
});
