/**
 * Cross-platform host discovery, DevToolsActivePort parsing, CDP target
 * classification, and click-to-open routing for the 5 supported Electron/IDE hosts.
 */

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawn } from 'node:child_process';

export const SUPPORTED_HOST_IDS = Object.freeze([
  'antigravity_desktop',
  'antigravity_ide',
  'cursor',
  'codebuddy',
  'vscode',
]);

const IDE_URI_AUTHORITY = 'netizen7777.castrun-ide';

function normalizePlatform(platform) {
  const raw = String(platform || process.platform).trim().toLowerCase();
  if (raw === 'darwin' || raw === 'macos' || raw === 'mac') return 'darwin';
  if (raw === 'win32' || raw === 'windows' || raw === 'nt') return 'win32';
  return 'linux';
}

function resolveHomeDir(plat, homeDir, env) {
  if (homeDir && String(homeDir).trim()) {
    return String(homeDir);
  }
  const envMap = env || process.env;
  if (plat === 'win32') {
    const userProfile = String(envMap.USERPROFILE || '').trim();
    if (userProfile) return userProfile;
  } else {
    const posixHome = String(envMap.HOME || '').trim();
    if (posixHome) return posixHome;
  }
  return os.homedir();
}

function buildPlatformCandidates(appNames, { platform, homeDir, env } = {}) {
  const plat = normalizePlatform(platform);
  const envMap = env || process.env;
  const home = resolveHomeDir(plat, homeDir, envMap);

  if (plat === 'darwin') {
    const base = path.posix.join(home, 'Library', 'Application Support');
    return appNames.map((name) => path.posix.join(base, name, 'DevToolsActivePort'));
  }

  if (plat === 'win32') {
    const rawAppData = String(envMap.APPDATA || '').trim();
    const base = rawAppData || path.win32.join(home, 'AppData', 'Roaming');
    return appNames.map((name) => path.win32.join(base, name, 'DevToolsActivePort'));
  }

  const rawXdg = String(envMap.XDG_CONFIG_HOME || '').trim();
  const base = rawXdg || path.posix.join(home, '.config');
  return appNames.map((name) => path.posix.join(base, name, 'DevToolsActivePort'));
}

function createHostSpec({ id, label, origin, scheme, appNames, argvDir, supportsIdeUri, isAntigravity }) {
  return Object.freeze({
    id,
    label,
    origin,
    scheme,
    appNames: Object.freeze([...appNames]),
    argvDir,
    supportsIdeUri: Boolean(supportsIdeUri),
    isAntigravity: Boolean(isAntigravity),
    devToolsActivePortCandidates: Object.freeze({
      darwin: Object.freeze(appNames.map((n) => `Library/Application Support/${n}/DevToolsActivePort`)),
      win32: Object.freeze(appNames.map((n) => `${n}\\DevToolsActivePort`)),
      linux: Object.freeze(appNames.map((n) => `${n}/DevToolsActivePort`)),
    }),
    getDevToolsActivePortPaths(options = {}) {
      return buildPlatformCandidates(appNames, options);
    },
  });
}

export const HOST_SPECS = Object.freeze({
  antigravity_desktop: createHostSpec({
    id: 'antigravity_desktop',
    label: 'Antigravity Desktop',
    origin: 'antigravity',
    scheme: 'antigravity',
    appNames: ['Antigravity'],
    argvDir: '.antigravity',
    supportsIdeUri: false,
    isAntigravity: true,
  }),
  antigravity_ide: createHostSpec({
    id: 'antigravity_ide',
    label: 'Antigravity IDE',
    origin: 'antigravity',
    scheme: 'antigravity-ide',
    appNames: ['Antigravity IDE'],
    argvDir: '.antigravity-ide',
    supportsIdeUri: true,
    isAntigravity: true,
  }),
  cursor: createHostSpec({
    id: 'cursor',
    label: 'Cursor',
    origin: 'cursor',
    scheme: 'cursor',
    appNames: ['Cursor'],
    argvDir: '.cursor',
    supportsIdeUri: true,
    isAntigravity: false,
  }),
  codebuddy: createHostSpec({
    id: 'codebuddy',
    label: 'CodeBuddy',
    origin: 'codebuddy',
    scheme: 'codebuddy',
    appNames: ['CodeBuddy CN', 'CodeBuddy'],
    argvDir: '.codebuddy',
    supportsIdeUri: true,
    isAntigravity: false,
  }),
  vscode: createHostSpec({
    id: 'vscode',
    label: 'VS Code',
    origin: 'vscode',
    scheme: 'vscode',
    appNames: ['Code'],
    argvDir: '.vscode',
    supportsIdeUri: true,
    isAntigravity: false,
  }),
});

/**
 * Return resolved DevToolsActivePort candidate paths for a host on the given platform.
 *
 * @param {string} hostId
 * @param {{ platform?: string, homeDir?: string, env?: Record<string, string | undefined> }} [options]
 * @returns {string[]}
 */
export function getHostDevToolsPortPaths(hostId, options = {}) {
  const spec = HOST_SPECS[hostId];
  if (!spec) {
    throw new Error(`Unsupported hostId: ${hostId}`);
  }
  return spec.getDevToolsActivePortPaths(options);
}

/**
 * Read and parse Chromium/Electron `DevToolsActivePort` file.
 * Format:
 *   line 1: listening port (1..65535)
 *   line 2: optional WebSocket path (e.g. /devtools/browser/<uuid>)
 *
 * @param {string} filePath
 * @returns {{ port: number, wsPath: string | null } | null}
 */
export function readDevToolsActivePort(filePath) {
  if (!filePath || typeof filePath !== 'string') {
    return null;
  }
  let raw;
  try {
    raw = fs.readFileSync(filePath, 'utf8');
  } catch (_err) {
    return null;
  }

  const lines = raw
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
  if (lines.length === 0) {
    return null;
  }

  const portStr = lines[0];
  if (!/^\d+$/.test(portStr)) {
    return null;
  }
  const port = Number.parseInt(portStr, 10);
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    return null;
  }

  const wsPath = lines.length > 1 ? lines[1] : null;
  return { port, wsPath };
}

const EXCLUDED_URL_PREFIXES = [
  'devtools://',
  'chrome-devtools://',
  'vscode-webview://',
  'chrome-extension://',
  'chrome-untrusted://',
  'chrome:',
  'edge:',
  'electron:',
  'view-source:',
  'javascript:',
  'about:blank',
  'data:',
  'blob:',
];

const EXCLUDED_URL_FRAGMENTS = [
  '/webview/',
  '/webview-pre/',
  'webview.html',
  'webview-host',
  'fake.html',
  'serviceworker',
  'auxiliarywindow',
  'auxiliary-window',
  'file-preview',
  'file-viewer',
  'markdown-preview',
  'diff-viewer',
  'notification-center',
  'splash',
  'about.html',
];

function isInternalWebviewOrDevtoolsUrl(url) {
  const lower = String(url || '').trim().toLowerCase();
  if (!lower) return true;
  for (const prefix of EXCLUDED_URL_PREFIXES) {
    if (lower.startsWith(prefix)) {
      return true;
    }
  }
  for (const fragment of EXCLUDED_URL_FRAGMENTS) {
    if (lower.includes(fragment)) {
      return true;
    }
  }
  return false;
}

const LOOPBACK_HOSTNAMES = new Set([
  '127.0.0.1',
  'localhost',
  '::1',
  '[::1]',
]);

const IDE_WORKBENCH_PROTOCOLS = new Set([
  'vscode-file:',
  'vscode-app:',
  'file:',
]);

const ANTIGRAVITY_DESKTOP_LOCAL_PROTOCOLS = new Set([
  'file:',
  'app:',
  'antigravity:',
]);

const DISALLOWED_BUSINESS_EXTENSIONS = Object.freeze([
  '.json',
  '.md',
  '.txt',
  '.ts',
  '.js',
  '.py',
  '.pdf',
  '.png',
  '.jpg',
  '.svg',
  '.xml',
  '.yaml',
  '.yml',
  '.log',
]);

const ANTIGRAVITY_EXCLUDED_ROUTE_TOKENS = Object.freeze([
  'preview',
  'viewer',
  'file-browser',
  'auxiliary',
  'popup',
  'settings',
]);

const ANTIGRAVITY_SUBWINDOW_TITLE_RE = /^(devtools|find|preview|file viewer)\b/i;

function decodeUrlPartSafe(raw) {
  const str = String(raw || '');
  try {
    return decodeURIComponent(str);
  } catch (_err) {
    return str;
  }
}

function hasDisallowedBusinessExtension(pathLike) {
  const cleaned = decodeUrlPartSafe(pathLike)
    .replace(/\\/g, '/')
    .replace(/\/+$/, '')
    .trim()
    .toLowerCase();
  if (!cleaned) return false;
  return DISALLOWED_BUSINESS_EXTENSIONS.some((ext) => cleaned.endsWith(ext));
}

function isLoopbackHostname(hostname) {
  return LOOPBACK_HOSTNAMES.has(String(hostname || '').trim().toLowerCase());
}

function isAntigravityDesktopTitle(title) {
  const clean = String(title || '').trim();
  if (!clean) return false;
  return /(?:^|[\s\-—–·|])antigravity$/i.test(clean);
}

function isMountableHostPageUrl(spec, url, title, options = {}) {
  let parsed;
  try {
    parsed = new URL(url);
  } catch (_err) {
    return false;
  }

  const protocol = parsed.protocol.toLowerCase();
  const normHost = decodeUrlPartSafe(parsed.hostname).toLowerCase();
  const normPath = decodeUrlPartSafe(parsed.pathname).replace(/\\/g, '/').toLowerCase();
  const normSearch = decodeUrlPartSafe(parsed.search).toLowerCase();
  const normHash = decodeUrlPartSafe(parsed.hash).toLowerCase();
  const cleanTitle = String(title || '').trim();

  if (spec.id === 'antigravity_desktop') {
    if (cleanTitle && ANTIGRAVITY_SUBWINDOW_TITLE_RE.test(cleanTitle)) {
      return false;
    }
    if (ANTIGRAVITY_DESKTOP_LOCAL_PROTOCOLS.has(protocol)) {
      if (hasDisallowedBusinessExtension(normPath) || hasDisallowedBusinessExtension(normHost)) {
        return false;
      }
      if (normHash) {
        const hashPath = normHash.replace(/^#/, '').split('?')[0];
        if (hasDisallowedBusinessExtension(hashPath)) {
          return false;
        }
      }
      const routeSurface = `${normHost}/${normPath}/${normSearch}/${normHash}`;
      for (const token of ANTIGRAVITY_EXCLUDED_ROUTE_TOKENS) {
        if (routeSurface.includes(token)) {
          return false;
        }
      }
      return true;
    }
    if (protocol === 'http:' || protocol === 'https:') {
      if (!isLoopbackHostname(parsed.hostname)) {
        return false;
      }
      const adminPort = Number(options.adminPort);
      if (
        Number.isInteger(adminPort) &&
        adminPort > 0 &&
        parsed.port &&
        Number(parsed.port) === adminPort
      ) {
        return false;
      }
      return isAntigravityDesktopTitle(title);
    }
    return false;
  }

  if (!IDE_WORKBENCH_PROTOCOLS.has(protocol)) {
    return false;
  }

  const ideRouteSurface = `${normHost}/${normPath}/${normSearch}/${normHash}`;
  if (
    ideRouteSurface.includes('auxiliarywindow') ||
    ideRouteSurface.includes('auxiliary-window') ||
    ideRouteSurface.includes('workbench-empty')
  ) {
    return false;
  }
  if (hasDisallowedBusinessExtension(normPath)) {
    return false;
  }

  return (
    normPath.includes('/workbench/workbench') ||
    /(?:^|\/)workbench\.html$/i.test(normPath)
  );
}

/**
 * Classify a CDP `/json/list` target entry and return normalized metadata if it
 * represents a mountable main host window page, otherwise null.
 *
 * @param {string} hostId
 * @param {Record<string, any>} target
 * @param {{ adminPort?: number }} [options]
 * @returns {{ hostId: string, origin: string, title: string, url: string, wsUrl: string, targetId: string } | null}
 */
export function classifyHostTarget(hostId, target, options = {}) {
  const spec = HOST_SPECS[hostId];
  if (!spec || !target || typeof target !== 'object') {
    return null;
  }
  if (target.type !== 'page') {
    return null;
  }

  const wsUrl = typeof target.webSocketDebuggerUrl === 'string' ? target.webSocketDebuggerUrl.trim() : '';
  if (!wsUrl) {
    return null;
  }

  const url = typeof target.url === 'string' ? target.url.trim() : '';
  if (!url || /^about:blank(?:[?#]|$)/i.test(url)) {
    return null;
  }
  if (isInternalWebviewOrDevtoolsUrl(url)) {
    return null;
  }

  // Exclude embedded iframe/webview or child popup pages with parentId or openerId
  if (target.parentId !== undefined && target.parentId !== null && String(target.parentId).trim() !== '') {
    return null;
  }
  if (target.openerId !== undefined && target.openerId !== null && String(target.openerId).trim() !== '') {
    return null;
  }

  const title = typeof target.title === 'string' ? target.title.trim() : '';
  if (/^devtools\b/i.test(title) && !url.toLowerCase().includes('workbench')) {
    return null;
  }

  if (!isMountableHostPageUrl(spec, url, title, options)) {
    return null;
  }

  return {
    hostId,
    origin: spec.origin,
    title,
    url,
    wsUrl,
    targetId: String(target.id || target.targetId || wsUrl),
  };
}

export const VALID_PANEL_TABS = Object.freeze(['timeline', 'diff', 'logs']);
const VALID_PANEL_TAB_SET = new Set(VALID_PANEL_TABS);

export function normalizePanelTab(raw) {
  const cleaned = typeof raw === 'string' ? raw.trim().toLowerCase() : '';
  return VALID_PANEL_TAB_SET.has(cleaned) ? cleaned : null;
}

function buildPanelQueryString({ origin, runId, taskId, openSettings, tab }) {
  const params = new URLSearchParams();
  if (origin && String(origin).trim()) {
    params.set('origin', String(origin).trim());
  }
  if (runId && String(runId).trim()) {
    params.set('run', String(runId).trim());
  }
  if (taskId && String(taskId).trim()) {
    params.set('task', String(taskId).trim());
  }
  const validTab = normalizePanelTab(tab);
  if (validTab) {
    params.set('tab', validTab);
  }
  if (openSettings) {
    params.set('settings', '1');
  }
  const qs = params.toString();
  return qs ? `?${qs}` : '';
}

/**
 * Build the panel-opening plan for a click on the topbar capsule or hover item.
 *
 * @param {{
 *   hostId?: string,
 *   origin?: string,
 *   clickTarget?: 'auto' | 'browser',
 *   adminPort?: number,
 *   runId?: string | null,
 *   taskId?: string | null,
 *   tab?: 'timeline' | 'diff' | 'logs' | null,
 *   openSettings?: boolean,
 * }} options
 */
export function buildPanelOpenPlan(options = {}) {
  const {
    hostId = '',
    origin,
    clickTarget = 'auto',
    adminPort = 28891,
    runId = null,
    taskId = null,
    tab = null,
    openSettings = false,
    portFile = '',
    schemeOverride = '',
  } = options;

  const spec = HOST_SPECS[hostId] || null;
  const resolvedOrigin =
    (origin && String(origin).trim()) || (spec ? spec.origin : 'local');
  const port = Number.isInteger(Number(adminPort)) && Number(adminPort) > 0
    ? Number(adminPort)
    : 28891;

  const qs = buildPanelQueryString({
    origin: resolvedOrigin,
    runId,
    taskId,
    tab,
    openSettings: Boolean(openSettings),
  });

  const browserUrl = `http://127.0.0.1:${port}/${qs}`;

  if (clickTarget === 'browser' || !spec) {
    return {
      strategy: 'browser',
      url: browserUrl,
    };
  }

  let effectiveScheme = (schemeOverride && String(schemeOverride).trim()) || spec.scheme;
  if (hostId === 'codebuddy' && !schemeOverride) {
    const pf = String(portFile || '');
    if (/CodeBuddy CN|WorkBuddy/i.test(pf)) {
      effectiveScheme = 'codebuddycn';
    }
  }

  if (spec.isAntigravity) {
    const plan = {
      strategy: 'focus_and_reveal',
      fallbackUrl: browserUrl,
    };
    if (spec.supportsIdeUri) {
      plan.uri = `${effectiveScheme}://${IDE_URI_AUTHORITY}/open${qs}`;
    }
    return plan;
  }

  return {
    strategy: 'ide_uri',
    uri: `${effectiveScheme}://${IDE_URI_AUTHORITY}/open${qs}`,
    fallbackUrl: browserUrl,
  };
}

const ALLOWED_EXTERNAL_SCHEMES = new Set([
  'http:',
  'https:',
  'antigravity:',
  'antigravity-ide:',
  'cursor:',
  'codebuddy:',
  'codebuddycn:',
  'vscode:',
]);

/**
 * Open an HTTP(S) URL or supported IDE URI via OS launcher using argv arrays
 * (shell: false, never shell-interpolated).
 *
 * @param {string} urlOrUri
 * @param {string} [platform]
 * @param {{ spawnImpl?: typeof spawn }} [options]
 * @returns {Promise<{ ok: boolean, command: string, args: string[] }>}
 */
export function openExternalUrl(urlOrUri, platform = process.platform, options = {}) {
  const target = typeof urlOrUri === 'string' ? urlOrUri.trim() : '';
  if (!target || /[\r\n\0]/.test(target)) {
    return Promise.reject(new Error(`Invalid external URL/URI: ${String(urlOrUri)}`));
  }

  let parsed;
  try {
    parsed = new URL(target);
  } catch (_err) {
    return Promise.reject(new Error(`Malformed external URL/URI: ${target}`));
  }

  if (!ALLOWED_EXTERNAL_SCHEMES.has(parsed.protocol.toLowerCase())) {
    return Promise.reject(new Error(`Disallowed URL/URI scheme: ${parsed.protocol}`));
  }

  const plat = normalizePlatform(platform);
  let command;
  let args;
  let spawnEnv;
  if (plat === 'darwin') {
    command = 'open';
    args = [target];
  } else if (plat === 'win32') {
    command = 'powershell.exe';
    args = [
      '-NoProfile',
      '-NonInteractive',
      '-Command',
      'Start-Process -FilePath $env:CASTRUN_OPEN_URL',
    ];
    spawnEnv = { ...process.env, CASTRUN_OPEN_URL: target };
  } else {
    command = 'xdg-open';
    args = [target];
  }

  const spawnImpl = typeof options.spawnImpl === 'function' ? options.spawnImpl : spawn;

  return new Promise((resolve, reject) => {
    let child;
    try {
      const spawnOpts = {
        stdio: 'ignore',
        detached: true,
        shell: false,
      };
      if (spawnEnv) {
        spawnOpts.env = spawnEnv;
      }
      child = spawnImpl(command, args, spawnOpts);
    } catch (err) {
      reject(err);
      return;
    }

    if (!child || typeof child.on !== 'function') {
      resolve({ ok: true, command, args });
      return;
    }

    let settled = false;
    const done = (err) => {
      if (settled) return;
      settled = true;
      if (err) {
        reject(err);
      } else {
        if (typeof child.unref === 'function') {
          child.unref();
        }
        resolve({ ok: true, command, args });
      }
    };

    child.once('error', (err) => done(err));
    child.once('spawn', () => done(null));

    // Support minimal test doubles that do not emit 'spawn'
    if (typeof child.unref === 'function' && child.pid !== undefined) {
      queueMicrotask(() => done(null));
    }
  });
}
