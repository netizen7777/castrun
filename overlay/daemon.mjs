#!/usr/bin/env node
/**
 * Singleton lease-managed CastRun topbar capsule overlay daemon.
 *
 * Responsibilities:
 * - Singleton lock & owner lease tracking (`<home>/overlay-daemon.lock`), with
 *   10s grace period before unmounting DOM and exiting when all owners exit.
 * - Cross-platform 5-host CDP discovery (with negative port cache) & Shadow DOM
 *   capsule injection via `Runtime.addBinding('__castrunOverlayRpc')`.
 * - Loopback-only CSRF proxy to `castrun` Admin Server (no CORS relaxation).
 * - Atomic status reporting (`<home>/overlay-status.json`).
 */

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { execFileSync, spawn } from 'node:child_process';

import {
  CdpClient,
  PortProbeCache,
  fetchJsonLoopback,
  requestLoopback,
} from './cdp-client.mjs';
import {
  HOST_SPECS,
  SUPPORTED_HOST_IDS,
  buildPanelOpenPlan,
  classifyHostTarget,
  getHostDevToolsPortPaths,
  normalizePanelTab,
  openExternalUrl,
  readDevToolsActivePort,
} from './hosts.mjs';
import {
  REVEAL_HOOK_NAME,
  ROOT_ELEMENT_ID,
  RPC_BINDING_NAME,
  UNMOUNT_HOOK_NAME,
  UPDATE_HOOK_NAME,
  buildInjectScript,
} from './capsule-inject.mjs';
import {
  buildLocalHandoff,
  collectLocalCapsuleSnapshot,
  killLocalRun,
  readLocalCapsuleAckState,
  replyLocalTaskCli,
  writeLocalCapsuleAckState,
  writeLocalPauseWritesState,
} from './local-store.mjs';

const REPLY_RESULT_HOOK_NAME = '__castrunOverlayReplyResult';

const DEFAULT_ADMIN_PORT = 28891;
const DEFAULT_GRACE_MS = 10000;
const DEFAULT_SCAN_INTERVAL_MS = 5000;
const DEFAULT_POLL_INTERVAL_MS = 2000;
const DEFAULT_LEASE_INTERVAL_MS = 1000;
const DEFAULT_NEGATIVE_TTL_MS = 15000;

const WRITE_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

function hasEvalException(res) {
  return Boolean(res && typeof res === 'object' && res.exceptionDetails);
}

function isAdminUnavailableError(err) {
  if (!err || typeof err !== 'object') {
    return true;
  }
  const status = err.status;
  return typeof status !== 'number' || status === 0 || status >= 500;
}

function utcNowIso(nowMs = Date.now()) {
  return new Date(nowMs).toISOString().replace(/\.\d{3}Z$/, 'Z');
}

export function parseProcStatState(rawStat) {
  if (typeof rawStat !== 'string' || !rawStat) {
    return '';
  }
  const rparen = rawStat.lastIndexOf(')');
  if (rparen < 0) {
    return '';
  }
  const rest = rawStat.slice(rparen + 1).trimStart();
  return rest ? rest[0].toUpperCase() : '';
}

export function isPosixZombiePid(pid, options = {}) {
  if (!Number.isInteger(pid) || pid <= 0 || pid === process.pid) {
    return false;
  }
  const platform = options.platform || process.platform;
  if (platform === 'win32') {
    return false;
  }
  const readFileSyncFn =
    typeof options.readFileSync === 'function' ? options.readFileSync : fs.readFileSync;
  const execFileSyncFn =
    typeof options.execFileSync === 'function' ? options.execFileSync : execFileSync;

  if (platform === 'linux') {
    try {
      const raw = String(readFileSyncFn(`/proc/${pid}/stat`, 'utf8'));
      const state = parseProcStatState(raw);
      return state === 'Z' || state === 'X';
    } catch (_err) {
      return false;
    }
  }

  try {
    const out = String(
      execFileSyncFn('ps', ['-o', 'stat=', '-p', String(pid)], {
        encoding: 'utf8',
        timeout: 1500,
        stdio: ['ignore', 'pipe', 'ignore'],
      }) || '',
    )
      .trim()
      .toUpperCase();
    return out.startsWith('Z');
  } catch (_err) {
    return false;
  }
}

export function defaultIsPidAlive(pid, options = {}) {
  if (!Number.isInteger(pid) || pid <= 0) {
    return false;
  }
  const killFn = typeof options.killFn === 'function' ? options.killFn : process.kill;
  try {
    killFn(pid, 0);
  } catch (err) {
    return Boolean(err && err.code === 'EPERM');
  }
  if (options.killFn && options.killFn !== process.kill && typeof options.isZombiePid !== 'function') {
    return true;
  }
  const checkZombie =
    typeof options.isZombiePid === 'function' ? options.isZombiePid : isPosixZombiePid;
  return !checkZombie(pid);
}

/**
 * Filter out malformed, duplicate, or dead owner PIDs from a lock owners array.
 *
 * @param {any} owners
 * @param {(pid: number) => boolean} [isPidAliveFn]
 * @returns {Array<{ kind: string, pid: number, registered_at?: string }>}
 */
export function pruneDeadOwners(owners, isPidAliveFn = defaultIsPidAlive) {
  if (!Array.isArray(owners)) {
    return [];
  }
  const checkAlive = typeof isPidAliveFn === 'function' ? isPidAliveFn : defaultIsPidAlive;
  const pruned = [];
  const seen = new Set();

  for (const item of owners) {
    if (!item || typeof item !== 'object') continue;
    const kind = typeof item.kind === 'string' ? item.kind.trim() : '';
    const pid = item.pid;
    if (!kind || typeof pid !== 'number' || !Number.isInteger(pid) || pid <= 0) {
      continue;
    }
    let alive = false;
    try {
      alive = Boolean(checkAlive(pid));
    } catch (_err) {
      alive = false;
    }
    if (!alive) continue;

    const dedupeKey = `${kind}:${pid}`;
    if (seen.has(dedupeKey)) continue;
    seen.add(dedupeKey);

    const entry = { kind, pid };
    if (item.registered_at) {
      entry.registered_at = String(item.registered_at);
    }
    pruned.push(entry);
  }
  return pruned;
}

/**
 * Atomically write JSON via sibling temp file + rename.
 * @param {string} filePath
 * @param {any} data
 */
export function atomicWriteJson(filePath, data) {
  const dir = path.dirname(filePath);
  fs.mkdirSync(dir, { recursive: true });
  const base = path.basename(filePath);
  const tmpName = `.${base}.${process.pid}.${Date.now()}.${Math.random().toString(16).slice(2)}.tmp`;
  const tmpPath = path.join(dir, tmpName);
  const content = `${JSON.stringify(data, null, 2)}\n`;
  fs.writeFileSync(tmpPath, content, 'utf8');
  fs.renameSync(tmpPath, filePath);
}

function readJsonFileSafe(filePath) {
  try {
    const raw = fs.readFileSync(filePath, 'utf8');
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch (_err) {
    return {};
  }
}

/**
 * Parse overlay daemon CLI arguments.
 * Supported: --home <dir>, --port <admin_port>, --standalone, --grace-ms <ms>
 *
 * @param {string[]} argv
 */
export function parseCliArgs(argv = process.argv.slice(2)) {
  const result = {
    home: process.env.CASTRUN_HOME || path.join(os.homedir(), '.castrun'),
    port: DEFAULT_ADMIN_PORT,
    standalone: false,
    graceMs: DEFAULT_GRACE_MS,
  };

  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--home' && i + 1 < argv.length) {
      result.home = argv[++i];
    } else if (arg.startsWith('--home=')) {
      result.home = arg.slice('--home='.length);
    } else if (arg === '--port' && i + 1 < argv.length) {
      const parsed = Number.parseInt(argv[++i], 10);
      if (Number.isInteger(parsed) && parsed > 0 && parsed <= 65535) {
        result.port = parsed;
      }
    } else if (arg.startsWith('--port=')) {
      const parsed = Number.parseInt(arg.slice('--port='.length), 10);
      if (Number.isInteger(parsed) && parsed > 0 && parsed <= 65535) {
        result.port = parsed;
      }
    } else if (arg === '--standalone') {
      result.standalone = true;
    } else if (arg === '--grace-ms' && i + 1 < argv.length) {
      const parsed = Number.parseInt(argv[++i], 10);
      if (Number.isInteger(parsed) && parsed >= 0) {
        result.graceMs = parsed;
      }
    } else if (arg.startsWith('--grace-ms=')) {
      const parsed = Number.parseInt(arg.slice('--grace-ms='.length), 10);
      if (Number.isInteger(parsed) && parsed >= 0) {
        result.graceMs = parsed;
      }
    }
  }

  return result;
}

/**
 * Write text to the host OS clipboard using native CLI tools (no shell interpolation).
 *
 * @param {string} text
 * @param {string} [platform]
 * @param {{ spawnImpl?: typeof spawn }} [options]
 */
export function writeClipboard(text, platform = process.platform, options = {}) {
  const content = String(text ?? '');
  const spawnImpl = typeof options.spawnImpl === 'function' ? options.spawnImpl : spawn;

  const candidates =
    platform === 'darwin'
      ? [['pbcopy', []]]
      : platform === 'win32'
        ? [['clip', []]]
        : [
            ['wl-copy', []],
            ['xclip', ['-selection', 'clipboard']],
            ['xsel', ['--clipboard', '--input']],
          ];

  const tryOne = (idx) => {
    if (idx >= candidates.length) {
      return Promise.reject(new Error('No clipboard utility available'));
    }
    const [cmd, args] = candidates[idx];
    return new Promise((resolve, reject) => {
      let child;
      try {
        child = spawnImpl(cmd, args, {
          stdio: ['pipe', 'ignore', 'ignore'],
          shell: false,
        });
      } catch (err) {
        tryOne(idx + 1).then(resolve, reject);
        return;
      }

      let settled = false;
      child.once('error', () => {
        if (settled) return;
        settled = true;
        tryOne(idx + 1).then(resolve, reject);
      });
      child.once('exit', (code) => {
        if (settled) return;
        settled = true;
        if (code === 0) {
          resolve({ ok: true, command: cmd });
        } else {
          tryOne(idx + 1).then(resolve, reject);
        }
      });

      try {
        if (child.stdin) {
          child.stdin.end(content, 'utf8');
        }
      } catch (_err) {
        // ignore broken pipe; exit/error will handle fallback
      }
    });
  };

  return tryOne(0);
}

/**
 * Loopback-only HTTP client for CastRun Admin Server that manages CSRF tokens
 * (`GET /api/state?limit=1` -> `X-CSRF-Token`) and automatically retries once
 * after refreshing the token on HTTP 403.
 */
export class AdminLoopbackProxy {
  /**
   * @param {{
   *   port?: number,
   *   fetchImpl?: typeof fetch,
   *   timeoutMs?: number,
   * }} [options]
   */
  constructor(options = {}) {
    const p = Number(options.port);
    this.port = Number.isInteger(p) && p > 0 && p <= 65535 ? p : DEFAULT_ADMIN_PORT;
    this._fetchImpl = typeof options.fetchImpl === 'function' ? options.fetchImpl : null;
    const t = Number(options.timeoutMs);
    this.timeoutMs = Number.isFinite(t) && t > 0 ? t : 3000;
    this.csrfToken = null;
  }

  get baseUrl() {
    return `http://127.0.0.1:${this.port}`;
  }

  async _sendRaw(method, reqPath, { headers = {}, body = null } = {}) {
    const cleanPath = reqPath.startsWith('/') ? reqPath : `/${reqPath}`;
    if (this._fetchImpl) {
      const init = {
        method,
        headers: {
          Accept: 'application/json',
          ...headers,
        },
      };
      if (body !== null && body !== undefined) {
        init.body = typeof body === 'string' ? body : JSON.stringify(body);
        if (!Object.keys(init.headers).some((k) => k.toLowerCase() === 'content-type')) {
          init.headers['Content-Type'] = 'application/json';
        }
      }
      const res = await this._fetchImpl(`${this.baseUrl}${cleanPath}`, init);
      const status = Number(res.status || 0);
      let data = null;
      let raw = '';
      if (typeof res.text === 'function') {
        raw = await res.text();
        if (raw.trim()) {
          try {
            data = JSON.parse(raw);
          } catch (_err) {
            data = null;
          }
        }
      } else if (typeof res.json === 'function') {
        try {
          data = await res.json();
          raw = JSON.stringify(data);
        } catch (_err) {
          data = null;
        }
      }
      return { status, data, raw };
    }

    return requestLoopback(this.port, cleanPath, {
      method,
      headers,
      body,
      timeoutMs: this.timeoutMs,
    });
  }

  /**
   * Fetch and cache `csrf_token` from `GET /api/state?limit=1`.
   * @param {boolean} [force]
   * @returns {Promise<string>}
   */
  async fetchCsrfToken(force = false) {
    if (!force && this.csrfToken) {
      return this.csrfToken;
    }
    const res = await this._sendRaw('GET', '/api/state?limit=1');
    if (res.status < 200 || res.status >= 300) {
      const err = new Error(`Failed to fetch CSRF token: HTTP ${res.status}`);
      err.status = res.status;
      err.body = res.raw;
      throw err;
    }
    const token =
      res.data && typeof res.data.csrf_token === 'string' ? res.data.csrf_token.trim() : '';
    if (!token) {
      throw new Error('Admin Server /api/state response did not contain csrf_token');
    }
    this.csrfToken = token;
    return token;
  }

  /**
   * Send an API request to Admin Server, injecting `X-CSRF-Token` for write methods
   * and retrying once on HTTP 403 after refreshing the token.
   *
   * @param {string} method
   * @param {string} reqPath
   * @param {{ body?: any, headers?: Record<string, string> }} [options]
   */
  async request(method, reqPath, options = {}) {
    const upper = String(method || 'GET').toUpperCase();
    const isWrite = WRITE_METHODS.has(upper);
    const baseHeaders = { ...(options.headers || {}) };

    if (isWrite) {
      const token = await this.fetchCsrfToken(false);
      baseHeaders['X-CSRF-Token'] = token;
    }

    let res = await this._sendRaw(upper, reqPath, {
      headers: baseHeaders,
      body: options.body ?? null,
    });

    if (isWrite && res.status === 403) {
      const refreshedToken = await this.fetchCsrfToken(true);
      res = await this._sendRaw(upper, reqPath, {
        headers: {
          ...baseHeaders,
          'X-CSRF-Token': refreshedToken,
        },
        body: options.body ?? null,
      });
    }

    if (res.status < 200 || res.status >= 300) {
      const err = new Error(`Admin Server ${upper} ${reqPath} failed with HTTP ${res.status}`);
      err.status = res.status;
      err.body = res.data ?? res.raw;
      throw err;
    }

    return res.data;
  }

  getCapsuleSnapshot(origin) {
    const qs = origin ? `?origin=${encodeURIComponent(origin)}` : '';
    return this.request('GET', `/api/monitor/capsule${qs}`);
  }

  getConfig() {
    return this.request('GET', '/api/monitor/config');
  }

  setPauseWrites(paused, reason = '') {
    return this.request('POST', '/api/pause', {
      body: { paused: Boolean(paused), reason: String(reason || '') },
    });
  }

  killRun(runId, origin) {
    const qs = origin ? `?origin=${encodeURIComponent(origin)}` : '';
    return this.request('POST', `/api/runs/${encodeURIComponent(runId)}/kill${qs}`);
  }

  getRunHandoff(runId, origin) {
    const qs = origin ? `?origin=${encodeURIComponent(origin)}` : '';
    return this.request('GET', `/api/runs/${encodeURIComponent(runId)}/handoff${qs}`);
  }

  replyTask({ runId, taskId, origin, answer = '', optionId = '' } = {}) {
    const cleanOptionId = typeof optionId === 'string' ? optionId.trim() : '';
    const cleanAnswer = typeof answer === 'string' ? answer.trim() : '';
    const body = {
      origin: origin || 'local',
      ...(cleanOptionId ? { option_id: cleanOptionId } : {}),
      ...(cleanAnswer ? { answer: cleanAnswer } : {}),
    };
    return this.request(
      'POST',
      `/api/runs/${encodeURIComponent(runId)}/tasks/${encodeURIComponent(taskId)}/reply`,
      { body },
    );
  }

  postFocus({
    hostId = null,
    origin,
    runId = null,
    taskId = null,
    tab = null,
    openSettings = false,
    workspace = null,
    conversationId = null,
    projectId = null,
    projectLabel = null,
  } = {}) {
    const validTab = normalizePanelTab(tab);
    return this.request('POST', '/api/monitor/focus', {
      body: {
        host_id: hostId || null,
        origin: origin || 'local',
        run_id: runId || null,
        task_id: taskId || null,
        ...(validTab ? { tab: validTab } : {}),
        open_settings: Boolean(openSettings),
        workspace: workspace || null,
        conversation_id: conversationId || null,
        project_id: projectId || null,
        project_label: projectLabel || null,
      },
    });
  }
}

/**
 * Main singleton overlay daemon coordinating lease checks, host CDP connections,
 * DOM injection, state broadcasts, and Runtime.addBinding RPC handling.
 */
export class OverlayDaemon {
  /**
   * @param {{
   *   homeDir: string,
   *   adminPort?: number,
   *   standalone?: boolean,
   *   graceMs?: number,
   *   scanIntervalMs?: number,
   *   pollIntervalMs?: number,
   *   leaseIntervalMs?: number,
   *   negativeTtlMs?: number,
   *   pid?: number,
   *   platform?: string,
   *   hostHomeDir?: string,
   *   env?: Record<string, string | undefined>,
   *   now?: () => number,
   *   isPidAlive?: (pid: number) => boolean,
   *   adminProxy?: AdminLoopbackProxy,
   *   fetchImpl?: typeof fetch,
   *   portProbeCache?: PortProbeCache,
   *   fetchTargetsFn?: (port: number) => Promise<any[]>,
   *   readPortFileFn?: (filePath: string) => { port: number, wsPath: string | null } | null,
   *   getHostPortPathsFn?: (hostId: string) => string[],
   *   createCdpClient?: () => CdpClient,
   *   openExternalUrlFn?: (urlOrUri: string, platform?: string) => Promise<any>,
   *   writeClipboardFn?: (text: string) => Promise<any>,
   *   onExit?: (code: number, reason: string) => void,
   * }} options
   */
  constructor(options = {}) {
    if (!options.homeDir) {
      throw new Error('OverlayDaemon requires homeDir');
    }
    this.homeDir = path.resolve(String(options.homeDir));
    this.lockPath = path.join(this.homeDir, 'overlay-daemon.lock');
    this.statusPath = path.join(this.homeDir, 'overlay-status.json');
    this.configPath = path.join(this.homeDir, 'monitor.json');
    this.focusPath = path.join(this.homeDir, 'state', 'monitor_focus.json');
    this.desktopContextPath = path.join(this.homeDir, 'state', 'antigravity_desktop_context.json');
    this._ackedFailureByOrigin = new Map();

    this.adminPort = Number.isInteger(Number(options.adminPort))
      ? Number(options.adminPort)
      : DEFAULT_ADMIN_PORT;
    this.standalone = Boolean(options.standalone);
    this.graceMs =
      Number.isFinite(Number(options.graceMs)) && Number(options.graceMs) >= 0
        ? Number(options.graceMs)
        : DEFAULT_GRACE_MS;

    this.scanIntervalMs = Number(options.scanIntervalMs) || DEFAULT_SCAN_INTERVAL_MS;
    this.pollIntervalMs = Number(options.pollIntervalMs) || DEFAULT_POLL_INTERVAL_MS;
    this.leaseIntervalMs = Number(options.leaseIntervalMs) || DEFAULT_LEASE_INTERVAL_MS;

    this.pid = Number.isInteger(Number(options.pid)) ? Number(options.pid) : process.pid;
    this.platform = options.platform || process.platform;
    this._hostHomeDir = options.hostHomeDir;
    this._env = options.env || process.env;
    this._now = typeof options.now === 'function' ? options.now : () => Date.now();
    this._isPidAlive =
      typeof options.isPidAlive === 'function' ? options.isPidAlive : defaultIsPidAlive;
    this._terminatePid =
      typeof options.terminatePid === 'function' ? options.terminatePid : undefined;

    this.adminProxy =
      options.adminProxy ||
      new AdminLoopbackProxy({
        port: this.adminPort,
        fetchImpl: options.fetchImpl,
      });

    this.portCache =
      options.portProbeCache ||
      new PortProbeCache({
        negativeTtlMs:
          Number.isFinite(Number(options.negativeTtlMs))
            ? Number(options.negativeTtlMs)
            : DEFAULT_NEGATIVE_TTL_MS,
        now: this._now,
      });

    this._fetchTargets =
      typeof options.fetchTargetsFn === 'function'
        ? options.fetchTargetsFn
        : (port) => fetchJsonLoopback(port, '/json/list', { timeoutMs: 500 });

    this._readPortFile =
      typeof options.readPortFileFn === 'function'
        ? options.readPortFileFn
        : readDevToolsActivePort;

    this._getHostPortPaths =
      typeof options.getHostPortPathsFn === 'function'
        ? options.getHostPortPathsFn
        : (hostId) =>
            getHostDevToolsPortPaths(hostId, {
              platform: this.platform,
              homeDir: this._hostHomeDir,
              env: this._env,
            });

    this._createCdpClient =
      typeof options.createCdpClient === 'function'
        ? options.createCdpClient
        : () => new CdpClient();

    this._openExternalUrl =
      typeof options.openExternalUrlFn === 'function'
        ? options.openExternalUrlFn
        : (url) => openExternalUrl(url, this.platform);

    this._writeClipboard =
      typeof options.writeClipboardFn === 'function'
        ? options.writeClipboardFn
        : (text) => writeClipboard(text, this.platform);

    this._replyLocalTaskCli =
      typeof options.replyLocalTaskCli === 'function'
        ? options.replyLocalTaskCli
        : replyLocalTaskCli;

    this._onExit =
      typeof options.onExit === 'function' ? options.onExit : null;
    this._keepAlive = Boolean(options.keepAlive);

    /** @type {Map<string, { key: string, hostId: string, origin: string, targetId: string, wsUrl: string, port: number, client: CdpClient }>} */
    this.sessions = new Map();
    /** @type {Record<string, any>} */
    this.hostStates = {};
    for (const hostId of SUPPORTED_HOST_IDS) {
      this.hostStates[hostId] = {
        host: hostId,
        origin: HOST_SPECS[hostId].origin,
        status: 'port_disabled',
        port: null,
        mounted: false,
        targets: 0,
      };
    }

    this.cachedConfig = null;
    this.snapshotsByOrigin = new Map();
    this._lastPushedLanguage = null;
    this._lastConfigLanguage = undefined;
    this._emptyOwnersSince = null;
    this._running = false;
    this._stopping = false;
    this._stopped = false;
    this._timers = [];
  }

  /**
   * Claim the singleton lock in `<home>/overlay-daemon.lock`.
   * Returns `{ acquired: false, existingPid }` if another live daemon owns the lock.
   */
  acquireLock() {
    const existing = readJsonFileSafe(this.lockPath);
    const existingPid =
      typeof existing.pid === 'number' && Number.isInteger(existing.pid) && existing.pid > 0
        ? existing.pid
        : null;

    if (existingPid !== null && existingPid !== this.pid && this._isPidAlive(existingPid)) {
      return { acquired: false, existingPid };
    }

    const liveOwners = pruneDeadOwners(existing.owners, this._isPidAlive);
    const effectiveStandalone = Boolean(this.standalone || existing.standalone);
    this.standalone = effectiveStandalone;

    const lockPayload = {
      pid: this.pid,
      admin_port: this.adminPort,
      standalone: effectiveStandalone,
      updated_at: utcNowIso(this._now()),
      owners: liveOwners,
    };
    atomicWriteJson(this.lockPath, lockPayload);
    return { acquired: true, owners: liveOwners, standalone: effectiveStandalone };
  }

  /**
   * Start periodic loops (host scanning, state polling, and lease watching).
   */
  async start() {
    if (this._running) return { started: true, alreadyRunning: true };

    const lockRes = this.acquireLock();
    if (!lockRes.acquired) {
      return { started: false, reason: 'already_running', existingPid: lockRes.existingPid };
    }

    this._running = true;
    this._stopping = false;
    this._stopped = false;

    await this.scanAndMountHosts();
    await this.pollAndPushState();
    this.writeStatus();

    const leaseTimer = setInterval(() => {
      void this.checkLease().catch(() => {});
    }, this.leaseIntervalMs);
    const scanTimer = setInterval(() => {
      void this.scanAndMountHosts().catch(() => {});
    }, this.scanIntervalMs);
    const pollTimer = setInterval(() => {
      void this.pollAndPushState().catch(() => {});
    }, this.pollIntervalMs);

    if (!this._keepAlive) {
      for (const t of [leaseTimer, scanTimer, pollTimer]) {
        if (typeof t.unref === 'function') t.unref();
      }
    }
    this._timers.push(leaseTimer, scanTimer, pollTimer);

    return { started: true };
  }

  /**
   * Inspect `<home>/overlay-daemon.lock`, prune dead owners, and trigger
   * graceful unmount + shutdown if owners stay empty beyond `graceMs`.
   */
  async checkLease() {
    if (this._stopping || this._stopped) {
      return { action: 'stopping' };
    }

    const lock = readJsonFileSafe(this.lockPath);
    const lockPid =
      typeof lock.pid === 'number' && Number.isInteger(lock.pid) && lock.pid > 0
        ? lock.pid
        : null;
    if (lockPid !== null && lockPid !== this.pid && this._isPidAlive(lockPid)) {
      await this.shutdown('superseded', { unmount: false, writeStatus: false });
      return { action: 'shutdown', reason: 'superseded', ownerPid: lockPid };
    }

    const effectiveStandalone = Boolean(this.standalone || lock.standalone);
    if (effectiveStandalone) {
      this.standalone = true;
      this._emptyOwnersSince = null;
      return { action: 'keep_alive', standalone: true };
    }

    const rawOwners = Array.isArray(lock.owners) ? lock.owners : [];
    const liveOwners = pruneDeadOwners(rawOwners, this._isPidAlive);

    if (
      liveOwners.length !== rawOwners.length &&
      fs.existsSync(this.lockPath) &&
      (lockPid === null || lockPid === this.pid)
    ) {
      atomicWriteJson(this.lockPath, {
        pid: this.pid,
        admin_port: Number(lock.admin_port) || this.adminPort,
        standalone: false,
        updated_at: utcNowIso(this._now()),
        owners: liveOwners,
      });
    }

    if (liveOwners.length > 0) {
      this._emptyOwnersSince = null;
      return { action: 'keep_alive', owners: liveOwners };
    }

    const now = this._now();
    if (this._emptyOwnersSince === null) {
      this._emptyOwnersSince = now;
      return { action: 'grace_started', remainingMs: this.graceMs };
    }

    const elapsed = now - this._emptyOwnersSince;
    if (elapsed < this.graceMs) {
      return { action: 'grace_waiting', remainingMs: this.graceMs - elapsed };
    }

    await this.shutdown('lease_expired');
    return { action: 'shutdown', reason: 'lease_expired' };
  }

  _resolveEffectiveLanguage(snapshot, cfg) {
    const rawLang =
      cfg?.appearance?.language ??
      cfg?.language ??
      snapshot?.language ??
      'auto';
    if (typeof rawLang === 'string' && rawLang.trim()) {
      return rawLang.trim();
    }
    return 'auto';
  }

  _enrichSnapshotWithLanguage(snapshot, cfg) {
    const base = snapshot && typeof snapshot === 'object' ? snapshot : {};
    return {
      ...base,
      language: this._resolveEffectiveLanguage(base, cfg),
    };
  }

  async _loadConfig() {
    try {
      const remoteCfg = await this.adminProxy.getConfig();
      if (remoteCfg && typeof remoteCfg === 'object') {
        this.cachedConfig = remoteCfg;
        return remoteCfg;
      }
    } catch (_err) {
      // fall back to local monitor.json when admin server is transiently unreachable
    }
    const localCfg = readJsonFileSafe(this.configPath);
    if (localCfg && typeof localCfg === 'object' && Object.keys(localCfg).length > 0) {
      this.cachedConfig = localCfg;
      return localCfg;
    }
    return (
      this.cachedConfig || {
        appearance: { language: 'auto' },
        capsule: { enabled: true, click_target: 'auto', hosts: {} },
      }
    );
  }

  async _fetchSnapshotForOrigin(origin, cfg = null) {
    try {
      const snap = await this.adminProxy.getCapsuleSnapshot(origin);
      if (snap && typeof snap === 'object') {
        this.snapshotsByOrigin.set(origin, snap);
        return snap;
      }
    } catch (_err) {
      // Admin Server may not be running (MCP-only / IDE-bridge mode): fall back to local disk
    }
    try {
      const localSnap = collectLocalCapsuleSnapshot({
        homeDir: this.homeDir,
        origin,
        config: cfg || this.cachedConfig,
        nowMs: this._now(),
        isPidAlive: this._isPidAlive,
      });
      this.snapshotsByOrigin.set(origin, localSnap);
      return localSnap;
    } catch (_localErr) {
      // use cached snapshot or minimal fallback
    }
    return this.snapshotsByOrigin.get(origin) || { origin };
  }

  /**
   * Scan all 5 hosts, connect to newly discovered main window pages,
   * inject the topbar capsule, and clean up disappeared or disabled sessions.
   */
  async scanAndMountHosts() {
    if (this._stopping || this._stopped) return;

    const cfg = await this._loadConfig();
    const capsuleCfg = cfg && cfg.capsule && typeof cfg.capsule === 'object' ? cfg.capsule : {};
    const capsuleEnabled = capsuleCfg.enabled !== false;
    const hostSwitches =
      capsuleCfg.hosts && typeof capsuleCfg.hosts === 'object' ? capsuleCfg.hosts : {};

    if (!capsuleEnabled) {
      await this.unmountAll();
      for (const hostId of SUPPORTED_HOST_IDS) {
        this.hostStates[hostId] = {
          host: hostId,
          origin: HOST_SPECS[hostId].origin,
          status: 'disabled',
          port: null,
          mounted: false,
          targets: 0,
        };
      }
      this.writeStatus();
      return;
    }

    const activeKeys = new Set();

    for (const hostId of SUPPORTED_HOST_IDS) {
      const spec = HOST_SPECS[hostId];
      if (hostSwitches[hostId] === false) {
        await this._unmountHost(hostId);
        this.hostStates[hostId] = {
          host: hostId,
          origin: spec.origin,
          status: 'disabled',
          port: null,
          mounted: false,
          targets: 0,
        };
        continue;
      }

      const candidates = this._getHostPortPaths(hostId);
      let portInfo = null;
      let matchedPortFile = '';
      for (const cand of candidates) {
        const parsed = this._readPortFile(cand);
        if (parsed) {
          portInfo = parsed;
          matchedPortFile = cand;
          break;
        }
      }

      if (!portInfo) {
        await this._unmountHost(hostId);
        this.hostStates[hostId] = {
          host: hostId,
          origin: spec.origin,
          status: 'port_disabled',
          port: null,
          mounted: false,
          targets: 0,
        };
        continue;
      }

      const probeRes = await this.portCache.probe(portInfo.port, (p) => this._fetchTargets(p));
      if (!probeRes.ok || !Array.isArray(probeRes.value)) {
        await this._unmountHost(hostId);
        this.hostStates[hostId] = {
          host: hostId,
          origin: spec.origin,
          status: 'stale_port',
          port: portInfo.port,
          mounted: false,
          targets: 0,
        };
        continue;
      }

      const targets = [];
      const seenRawTargetIds = new Set();
      for (const rawTarget of probeRes.value) {
        if (rawTarget && typeof rawTarget === 'object') {
          const rawId = String(rawTarget.id || rawTarget.targetId || rawTarget.webSocketDebuggerUrl || '');
          if (rawId) {
            seenRawTargetIds.add(rawId);
          }
        }
        const classified = classifyHostTarget(hostId, rawTarget, {
          adminPort: this.adminPort,
        });
        if (classified) {
          targets.push(classified);
        }
      }

      for (const target of targets) {
        const key = `${hostId}:${target.targetId}`;
        activeKeys.add(key);
        const existingSession = this.sessions.get(key);
        if (!existingSession) {
          await this._attachTarget(key, target, portInfo.port, cfg, matchedPortFile);
        } else {
          await this._verifyOrHealSession(
            key,
            existingSession,
            target,
            portInfo.port,
            cfg,
            matchedPortFile,
          );
        }
      }

      // Close sessions belonging to this host that disappeared or are no longer mountable
      for (const [key, session] of [...this.sessions.entries()]) {
        if (session.hostId === hostId && !activeKeys.has(key)) {
          const stillOpen = seenRawTargetIds.has(session.targetId);
          await this._detachSession(key, stillOpen);
        }
      }

      const hostSessions = [...this.sessions.values()].filter((s) => s.hostId === hostId);
      this.hostStates[hostId] = {
        host: hostId,
        origin: spec.origin,
        status: 'connected',
        port: portInfo.port,
        mounted: hostSessions.some((s) => s.mounted !== false),
        targets: hostSessions.length,
      };
    }

    this.writeStatus();

    const rawCfgLang = cfg?.appearance?.language ?? cfg?.language;
    const nextConfigLanguage =
      typeof rawCfgLang === 'string' && rawCfgLang.trim() ? rawCfgLang.trim() : null;
    if (
      this.sessions.size > 0 &&
      this._lastConfigLanguage !== undefined &&
      nextConfigLanguage !== this._lastConfigLanguage
    ) {
      await this.pollAndPushState();
    }
    this._lastConfigLanguage = nextConfigLanguage;
  }

  _getAcknowledgedFailureSig(origin) {
    const originKey = (typeof origin === 'string' && origin.trim()) ? origin.trim().toLowerCase() : 'local';
    try {
      const disk = readLocalCapsuleAckState(this.homeDir);
      const diskSig = disk[originKey]?.failure_signature || '';
      if (diskSig) {
        this._ackedFailureByOrigin.set(originKey, diskSig);
        return diskSig;
      }
    } catch (_err) {
      // ignore disk read failure; fall back to in-memory cache
    }
    return this._ackedFailureByOrigin.get(originKey) || '';
  }

  _setAcknowledgedFailureSig(origin, failureSignature) {
    const originKey = (typeof origin === 'string' && origin.trim()) ? origin.trim().toLowerCase() : 'local';
    const sig = typeof failureSignature === 'string' ? failureSignature.trim() : '';
    if (!sig) return '';
    this._ackedFailureByOrigin.set(originKey, sig);
    try {
      writeLocalCapsuleAckState(this.homeDir, originKey, sig, this._now());
    } catch (_err) {
      // ignore disk write failure; in-memory state still syncs across live sessions
    }
    return sig;
  }

  async _attachTarget(key, target, port, cfg, portFile = '') {
    const client = this._createCdpClient();
    try {
      await client.connect(target.wsUrl);
      await client.enableRuntime();
      await client.addBinding(RPC_BINDING_NAME);

      const session = {
        key,
        hostId: target.hostId,
        origin: target.origin,
        targetId: target.targetId,
        wsUrl: target.wsUrl,
        port,
        portFile,
        lastPushedJson: '',
        client,
      };

      client.on('Runtime.bindingCalled', (params) => {
        void this.handleBindingCalled(session, params).catch(() => {});
      });
      client.on('close', () => {
        if (this.sessions.get(key) === session) {
          this.sessions.delete(key);
          this._refreshHostStateCount(session.hostId);
          this.writeStatus();
        }
      });

      const snapshot = this._enrichSnapshotWithLanguage(
        await this._fetchSnapshotForOrigin(target.origin, cfg),
        cfg,
      );
      this._lastPushedLanguage = snapshot.language;
      const acknowledgedFailureSig = this._getAcknowledgedFailureSig(target.origin);
      session.lastPushedJson = JSON.stringify({ snapshot, config: cfg, acknowledgedFailureSig });
      const injectScript = buildInjectScript({
        snapshot,
        config: cfg,
        origin: target.origin,
        hostId: target.hostId,
        acknowledgedFailureSig,
      });

      try {
        if (typeof client.enablePage === 'function') {
          await client.enablePage();
        }
        await client.addScriptOnNewDocument(injectScript);
      } catch (_err) {
        // Some targets may not have Page domain enabled; immediate evaluate still mounts
      }
      const evalRes = await client.evaluate(injectScript);
      if (hasEvalException(evalRes)) {
        throw new Error('Capsule inject evaluation threw an exception');
      }

      await this._syncSessionMountState(session, evalRes);
      this.sessions.set(key, session);
    } catch (_err) {
      try {
        client.close();
      } catch (_closeErr) {
        // ignore
      }
    }
  }

  async _reinjectSession(session, cfg, snapshotOverride = null) {
    if (!session || !session.client || !session.client.connected) {
      return false;
    }
    const snapshot =
      snapshotOverride ||
      this._enrichSnapshotWithLanguage(
        await this._fetchSnapshotForOrigin(session.origin, cfg),
        cfg,
      );
    this._lastPushedLanguage = snapshot.language;
    const acknowledgedFailureSig = this._getAcknowledgedFailureSig(session.origin);
    const payloadJson = JSON.stringify({ snapshot, config: cfg, acknowledgedFailureSig });
    const injectScript = buildInjectScript({
      snapshot,
      config: cfg,
      origin: session.origin,
      hostId: session.hostId,
      acknowledgedFailureSig,
    });
    try {
      await session.client.addBinding(RPC_BINDING_NAME);
    } catch (_err) {
      // ignore if binding already exists
    }
    try {
      if (typeof session.client.enablePage === 'function') {
        await session.client.enablePage();
      }
      await session.client.addScriptOnNewDocument(injectScript);
    } catch (_err) {
      // ignore if Page domain is unsupported
    }
    const evalRes = await session.client.evaluate(injectScript);
    if (hasEvalException(evalRes)) {
      return false;
    }
    session.lastPushedJson = payloadJson;
    await this._syncSessionMountState(session, evalRes);
    return true;
  }

  async _syncSessionMountState(session, evalRes = null) {
    if (!session) return;
    const directVal = evalRes && evalRes.result ? evalRes.result.value : undefined;
    if (directVal && typeof directVal === 'object' && typeof directVal.mounted === 'boolean') {
      session.mounted = directVal.mounted;
      return;
    }
    if (!session.client || !session.client.connected) {
      return;
    }
    try {
      const stateRes = await session.client.evaluate('window.__castrunOverlayState?.mounted');
      if (hasEvalException(stateRes)) {
        return;
      }
      const val = stateRes && stateRes.result ? stateRes.result.value : undefined;
      if (typeof val === 'boolean') {
        session.mounted = val;
      } else if (val && typeof val === 'object' && typeof val.mounted === 'boolean') {
        session.mounted = val.mounted;
      }
    } catch (_err) {
      // ignore transient state probe failure
    }
  }

  async _verifyOrHealSession(key, session, target, port, cfg, portFile = '') {
    if (!session || !session.client || !session.client.connected) {
      await this._detachSession(key, false);
      await this._attachTarget(key, target, port, cfg, portFile);
      return;
    }

    const probeExpr = `({ alive: typeof window[${JSON.stringify(UPDATE_HOOK_NAME)}] === 'function', mounted: window.__castrunOverlayState?.mounted })`;
    try {
      const probeRes = await session.client.evaluate(probeExpr);
      const val = probeRes && probeRes.result ? probeRes.result.value : undefined;
      const isMissing =
        hasEvalException(probeRes) ||
        val === false ||
        Boolean(val && typeof val === 'object' && val.alive === false);
      if (!isMissing) {
        if (val && typeof val === 'object' && typeof val.mounted === 'boolean') {
          session.mounted = val.mounted;
        }
        return;
      }
      const healed = await this._reinjectSession(session, cfg);
      if (!healed) {
        await this._detachSession(key, false);
        await this._attachTarget(key, target, port, cfg, portFile);
      }
    } catch (_err) {
      await this._detachSession(key, false);
      await this._attachTarget(key, target, port, cfg, portFile);
    }
  }

  async _detachSession(key, callUnmount = true) {
    const session = this.sessions.get(key);
    if (!session) return;
    this.sessions.delete(key);

    if (callUnmount && session.client && session.client.connected) {
      try {
        await session.client.evaluate(`window.${UNMOUNT_HOOK_NAME}?.()`);
      } catch (_err) {
        // ignore unmount errors on dead targets
      }
    }
    try {
      session.client.close();
    } catch (_err) {
      // ignore
    }
  }

  async _unmountHost(hostId) {
    const keys = [...this.sessions.entries()]
      .filter(([, s]) => s.hostId === hostId)
      .map(([k]) => k);
    for (const key of keys) {
      await this._detachSession(key, true);
    }
  }

  _refreshHostStateCount(hostId) {
    const hostSessions = [...this.sessions.values()].filter((s) => s.hostId === hostId);
    if (this.hostStates[hostId]) {
      this.hostStates[hostId].mounted = hostSessions.some((s) => s.mounted !== false);
      this.hostStates[hostId].targets = hostSessions.length;
    }
  }

  /**
   * Poll Admin Server for snapshots/config and push updates to all mounted sessions.
   */
  async pollAndPushState(targetOrigin = null, options = {}) {
    if (this._stopping || this._stopped || this.sessions.size === 0) return;
    const force = Boolean(options && options.force);

    const cfg = await this._loadConfig();
    const origins = new Set();
    for (const session of this.sessions.values()) {
      if (!targetOrigin || session.origin === targetOrigin) {
        origins.add(session.origin);
      }
    }

    for (const origin of origins) {
      const snapshot = this._enrichSnapshotWithLanguage(
        await this._fetchSnapshotForOrigin(origin, cfg),
        cfg,
      );
      this._lastPushedLanguage = snapshot.language;
      const acknowledgedFailureSig = this._getAcknowledgedFailureSig(origin);
      const payloadJson = JSON.stringify({ snapshot, config: cfg, acknowledgedFailureSig });
      const expr = `window.${UPDATE_HOOK_NAME}?.(${payloadJson}) === true || typeof window.${UPDATE_HOOK_NAME} === 'function'`;
      for (const session of [...this.sessions.values()]) {
        if (session.origin !== origin) continue;
        if (!session.client || !session.client.connected) continue;
        if (!force && session.lastPushedJson === payloadJson) continue;
        try {
          const evalRes = await session.client.evaluate(expr);
          const isMissing =
            hasEvalException(evalRes) ||
            (evalRes && evalRes.result && evalRes.result.value === false);
          if (isMissing) {
            await this._reinjectSession(session, cfg, snapshot);
          } else {
            session.lastPushedJson = payloadJson;
          }
        } catch (_err) {
          // ignore transient evaluate failures; next scan will reconcile
        }
      }
    }
  }

  /**
   * Handle `Runtime.bindingCalled` events emitted from an injected capsule.
   */
  async handleBindingCalled(session, params) {
    if (!params || params.name !== RPC_BINDING_NAME) {
      return { handled: false };
    }

    let message;
    try {
      message = JSON.parse(String(params.payload || ''));
    } catch (_err) {
      return { handled: false, error: 'invalid_json' };
    }
    if (!message || typeof message !== 'object') {
      return { handled: false, error: 'invalid_payload' };
    }

    const action = String(message.action || '').trim();
    const origin =
      (typeof message.origin === 'string' && message.origin.trim()) ||
      (session && session.origin) ||
      'local';

    if (action === 'refresh') {
      await this.pollAndPushState(origin, { force: true });
      return { handled: true, action };
    }

    if (action === 'acknowledgeFailure') {
      const failureSignature =
        typeof message.failureSignature === 'string' ? message.failureSignature.trim() : '';
      if (!failureSignature) {
        return { handled: false, error: 'missing_failure_signature' };
      }
      this._setAcknowledgedFailureSig(origin, failureSignature);
      await this.pollAndPushState(origin);
      return { handled: true, action, origin, failureSignature };
    }

    if (action === 'togglePause') {
      const paused = Boolean(message.paused);
      const reason = typeof message.reason === 'string' ? message.reason : '';
      let result;
      try {
        result = await this.adminProxy.setPauseWrites(paused, reason);
      } catch (err) {
        if (!isAdminUnavailableError(err)) {
          throw err;
        }
        const state = writeLocalPauseWritesState(this.homeDir, paused, reason, this._now());
        result = { ok: true, pause_writes: state, ...state, fallback: 'local' };
      }
      await this.pollAndPushState(origin);
      return { handled: true, action, result };
    }

    if (action === 'killRun') {
      const runId = typeof message.runId === 'string' ? message.runId.trim() : '';
      if (!runId) {
        return { handled: false, error: 'missing_run_id' };
      }
      let result;
      try {
        result = await this.adminProxy.killRun(runId, origin);
      } catch (err) {
        if (!isAdminUnavailableError(err)) {
          throw err;
        }
        result = {
          ...killLocalRun({
            homeDir: this.homeDir,
            origin,
            runId,
            platform: this.platform,
            nowMs: this._now(),
            isPidAlive: this._isPidAlive,
            terminatePid: this._terminatePid,
          }),
          fallback: 'local',
        };
      }
      await this.pollAndPushState(origin);
      return { handled: true, action, result };
    }

    if (action === 'copyHandoff') {
      const runId = typeof message.runId === 'string' ? message.runId.trim() : '';
      if (!runId) {
        return { handled: false, error: 'missing_run_id' };
      }
      let res;
      try {
        res = await this.adminProxy.getRunHandoff(runId, origin);
      } catch (err) {
        if (!isAdminUnavailableError(err)) {
          throw err;
        }
        res = buildLocalHandoff({
          homeDir: this.homeDir,
          origin,
          runId,
        });
      }
      const promptText =
        res && typeof res.handoff_prompt === 'string' ? res.handoff_prompt : '';
      if (promptText) {
        try {
          await this._writeClipboard(promptText);
        } catch (_err) {
          // clipboard tool unavailable; still return prompt result
        }
      }
      return { handled: true, action, handoffPrompt: promptText };
    }

    if (action === 'syncWorkspaceContext') {
      const hostId = session ? session.hostId : '';
      const workspace = typeof message.workspace === 'string' && message.workspace.trim()
        ? message.workspace.trim()
        : null;
      const conversationId = typeof message.conversationId === 'string' && message.conversationId.trim()
        ? message.conversationId.trim()
        : null;
      const projectId = typeof message.projectId === 'string' && message.projectId.trim()
        ? message.projectId.trim()
        : null;
      const projectLabel = typeof message.projectLabel === 'string' && message.projectLabel.trim()
        ? message.projectLabel.trim()
        : null;
      let persisted = false;
      if (hostId === 'antigravity_desktop' || (!hostId && origin === 'antigravity')) {
        persisted = this._writeDesktopContextLocal({
          origin,
          workspace,
          conversationId,
          projectId,
          projectLabel,
        });
      }
      return { handled: true, action, persisted };
    }

    if (action === 'replyTask') {
      const requestId =
        typeof message.requestId === 'string' && message.requestId.trim()
          ? message.requestId.trim()
          : '';
      const runId = typeof message.runId === 'string' ? message.runId.trim() : '';
      const taskId = typeof message.taskId === 'string' ? message.taskId.trim() : '';
      const optionId = typeof message.optionId === 'string' ? message.optionId.trim() : '';
      const answer = typeof message.answer === 'string' ? message.answer.trim() : '';

      const emitReplyResult = async (ok, error = null) => {
        if (!session || !session.client || !session.client.connected) return;
        const payload = {
          requestId,
          ok: Boolean(ok),
          runId,
          taskId,
          error: ok ? null : String(error || 'reply_failed'),
        };
        try {
          await session.client.evaluate(
            `window.${REPLY_RESULT_HOOK_NAME}?.(${JSON.stringify(payload)})`,
          );
        } catch (_evalErr) {
          // ignore transient evaluate failure
        }
      };

      if (!runId || !taskId || (!optionId && !answer)) {
        const errCode = !runId
          ? 'missing_run_id'
          : !taskId
            ? 'missing_task_id'
            : 'missing_answer_or_option';
        await emitReplyResult(false, errCode);
        return { handled: false, action, ok: false, error: errCode };
      }

      let ok = false;
      let result = null;
      let error = null;
      try {
        result = await this.adminProxy.replyTask({
          runId,
          taskId,
          origin,
          answer,
          optionId,
        });
        ok = true;
      } catch (err) {
        if (isAdminUnavailableError(err)) {
          result = await this._replyLocalTaskCli({
            homeDir: this.homeDir,
            origin,
            runId,
            taskId,
            answer,
            optionId,
          });
          ok = Boolean(result && result.ok);
          if (!ok) {
            error = (result && result.error) || 'CLI reply failed';
          }
        } else {
          ok = false;
          error =
            (err && err.body && typeof err.body === 'object' && err.body.error) ||
            (err instanceof Error ? err.message : String(err));
        }
      }

      await emitReplyResult(ok, error);
      if (ok) {
        await this.pollAndPushState(origin, { force: true });
      }
      return { handled: true, action, ok, result, error: ok ? null : error };
    }

    if (action === 'openPanel' || action === 'openSettings') {
      const openSettings = action === 'openSettings' || Boolean(message.openSettings);
      const cfg = this.cachedConfig || (await this._loadConfig());
      const clickTarget =
        (cfg && cfg.capsule && cfg.capsule.click_target) || 'auto';
      const hostId = session ? session.hostId : '';
      const runId = typeof message.runId === 'string' && message.runId.trim()
        ? message.runId.trim()
        : null;
      const taskId = typeof message.taskId === 'string' && message.taskId.trim()
        ? message.taskId.trim()
        : null;
      const tab = normalizePanelTab(message.tab);
      const workspace = typeof message.workspace === 'string' && message.workspace.trim()
        ? message.workspace.trim()
        : null;
      const conversationId = typeof message.conversationId === 'string' && message.conversationId.trim()
        ? message.conversationId.trim()
        : null;
      const projectId = typeof message.projectId === 'string' && message.projectId.trim()
        ? message.projectId.trim()
        : null;
      const projectLabel = typeof message.projectLabel === 'string' && message.projectLabel.trim()
        ? message.projectLabel.trim()
        : null;

      const plan = buildPanelOpenPlan({
        hostId,
        origin,
        clickTarget,
        adminPort: this.adminPort,
        runId,
        taskId,
        tab,
        openSettings,
        portFile: session ? session.portFile : '',
      });

      const outcome = await this._executeOpenPlan(plan, {
        hostId,
        origin,
        runId,
        taskId,
        tab,
        openSettings,
        workspace,
        conversationId,
        projectId,
        projectLabel,
        session,
      });
      return { handled: true, action, plan, outcome };
    }

    return { handled: false, error: `unknown_action:${action}` };
  }

  async _tryRevealInHostSession(session, payload) {
    const candidates = [];
    if (session) candidates.push(session);
    for (const s of this.sessions.values()) {
      if (s !== session && s.hostId === 'antigravity_desktop') {
        candidates.push(s);
      }
    }
    const expr = `window[${JSON.stringify(REVEAL_HOOK_NAME)}]?.(${JSON.stringify(payload)})`;
    for (const candidate of candidates) {
      if (!candidate || !candidate.client || !candidate.client.connected) continue;
      try {
        const res = await candidate.client.evaluate(expr, {
          awaitPromise: true,
          returnByValue: true,
        });
        const val = res && res.result ? res.result.value : null;
        if (val && val.ok === true) {
          return { ok: true, mode: String(val.mode || 'host_pane') };
        }
      } catch (_err) {
        // try next session or fallback
      }
    }
    return { ok: false };
  }

  _writeDesktopContextLocal({
    origin = 'antigravity',
    workspace = null,
    conversationId = null,
    projectId = null,
    projectLabel = null,
  } = {}) {
    if (!workspace && !conversationId && !projectId && !projectLabel) {
      return false;
    }
    const nowSec = this._now() / 1000;
    const entry = {
      host_id: 'antigravity_desktop',
      origin: (typeof origin === 'string' && origin.trim()) ? origin.trim() : 'antigravity',
      workspace: workspace || null,
      conversation_id: conversationId || null,
      project_id: projectId || null,
      project_label: projectLabel || null,
      ts: nowSec,
    };
    try {
      atomicWriteJson(this.desktopContextPath, entry);
      return true;
    } catch (_err) {
      return false;
    }
  }

  _writeMonitorFocusLocal({
    hostId = '',
    origin,
    runId = null,
    taskId = null,
    tab = null,
    openSettings = false,
    workspace = null,
    conversationId = null,
    projectId = null,
    projectLabel = null,
  } = {}) {
    const originKey = (typeof origin === 'string' && origin.trim()) ? origin.trim() : 'local';
    const isDesktop = hostId === 'antigravity_desktop';
    const storageKey = isDesktop ? 'antigravity_desktop' : originKey;
    const nowSec = this._now() / 1000;
    const ttlSec = 60;
    const existing = readJsonFileSafe(this.focusPath);
    const cleaned = {};
    for (const [k, v] of Object.entries(existing)) {
      if (v && typeof v === 'object' && typeof v.ts === 'number' && Number.isFinite(v.ts) && (nowSec - v.ts) <= ttlSec) {
        cleaned[k] = v;
      }
    }
    const validTab = normalizePanelTab(tab);
    const entry = {
      origin: originKey,
      ...(hostId ? { host_id: hostId } : {}),
      run_id: runId || null,
      task_id: taskId || null,
      ...(validTab ? { tab: validTab } : {}),
      open_settings: Boolean(openSettings),
      workspace: workspace || null,
      conversation_id: conversationId || null,
      project_id: projectId || null,
      project_label: projectLabel || null,
      ts: nowSec,
    };
    cleaned[storageKey] = entry;
    try {
      atomicWriteJson(this.focusPath, cleaned);
      return true;
    } catch (_err) {
      return false;
    }
  }

  async _executeOpenPlan(
    plan,
    {
      hostId = '',
      origin,
      runId,
      taskId,
      tab = null,
      openSettings,
      workspace = null,
      conversationId = null,
      projectId = null,
      projectLabel = null,
      session = null,
    },
  ) {
    if (plan.strategy === 'browser') {
      await this._openExternalUrl(plan.url);
      return { opened: plan.url, usedFallback: false };
    }

    if (plan.strategy === 'ide_uri') {
      try {
        await this._openExternalUrl(plan.uri);
        return { opened: plan.uri, usedFallback: false };
      } catch (err) {
        return {
          opened: null,
          usedFallback: false,
          error: err instanceof Error ? err.message : String(err),
        };
      }
    }

    // focus_and_reveal (Antigravity Desktop / IDE): never silently pop an external localhost browser
    const effectiveHostId = hostId || (session ? session.hostId : '');
    const isDesktop = effectiveHostId === 'antigravity_desktop';
    const validTab = normalizePanelTab(tab);
    const focusPayload = {
      hostId: effectiveHostId,
      origin,
      runId,
      taskId,
      ...(validTab ? { tab: validTab } : {}),
      openSettings,
      workspace,
      conversationId,
      projectId,
      projectLabel,
    };
    if (isDesktop) {
      this._writeDesktopContextLocal(focusPayload);
      this._writeMonitorFocusLocal(focusPayload);
      try {
        await this.adminProxy.postFocus(focusPayload);
      } catch (_err) {
        // Admin Server may not be running (MCP-only Antigravity Desktop mode)
      }
    } else {
      let postedViaApi = false;
      try {
        await this.adminProxy.postFocus(focusPayload);
        postedViaApi = true;
      } catch (_err) {
        // Admin Server may not be running
      }
      if (!postedViaApi) {
        this._writeMonitorFocusLocal(focusPayload);
      }
    }

    if (plan.uri) {
      try {
        await this._openExternalUrl(plan.uri);
        return { opened: plan.uri, usedFallback: false, focused: true };
      } catch (err) {
        return {
          opened: null,
          usedFallback: false,
          focused: true,
          error: err instanceof Error ? err.message : String(err),
        };
      }
    }

    const revealed = await this._tryRevealInHostSession(session, {
      origin,
      runId,
      taskId,
      ...(validTab ? { tab: validTab } : {}),
      openSettings: Boolean(openSettings),
    });
    if (revealed.ok) {
      return {
        opened: 'host_pane',
        mode: revealed.mode,
        usedFallback: false,
        focused: true,
      };
    }

    return {
      opened: null,
      usedFallback: false,
      focused: true,
      reason: 'host_pane_not_found',
    };
  }

  /**
   * Atomically persist `<home>/overlay-status.json`.
   */
  writeStatus() {
    const mountedSet = new Set();
    for (const session of this.sessions.values()) {
      if (session.mounted !== false) {
        mountedSet.add(session.hostId);
      }
    }
    const mountedHosts = SUPPORTED_HOST_IDS.filter((id) => mountedSet.has(id));
    for (const hostId of SUPPORTED_HOST_IDS) {
      if (this.hostStates[hostId]) {
        const hostSessions = [...this.sessions.values()].filter((s) => s.hostId === hostId);
        this.hostStates[hostId].mounted = hostSessions.some((s) => s.mounted !== false);
        this.hostStates[hostId].targets = hostSessions.length;
      }
    }

    const payload = {
      pid: this.pid,
      admin_port: this.adminPort,
      updated_at: utcNowIso(this._now()),
      mounted_hosts: mountedHosts,
      hosts: { ...this.hostStates },
    };
    atomicWriteJson(this.statusPath, payload);
    return payload;
  }

  /**
   * Unmount injected capsule DOM across all connected targets and close CDP sockets.
   */
  async unmountAll() {
    const keys = [...this.sessions.keys()];
    for (const key of keys) {
      await this._detachSession(key, true);
    }
  }

  /**
   * Gracefully stop timers, unmount all targets, clean up status/lock, and invoke exit callback.
   *
   * @param {string} [reason]
   * @param {{ unmount?: boolean, writeStatus?: boolean }} [options]
   */
  async shutdown(reason = 'shutdown', options = {}) {
    if (this._stopping || this._stopped) return;
    this._stopping = true;
    this._running = false;
    const shouldUnmount = options.unmount !== false;
    const shouldWriteStatus = options.writeStatus !== false;

    for (const timer of this._timers) {
      clearInterval(timer);
    }
    this._timers = [];

    if (shouldUnmount) {
      await this.unmountAll();
    } else {
      const keys = [...this.sessions.keys()];
      for (const key of keys) {
        await this._detachSession(key, false);
      }
    }

    if (shouldWriteStatus) {
      for (const hostId of SUPPORTED_HOST_IDS) {
        if (this.hostStates[hostId]) {
          this.hostStates[hostId].mounted = false;
          this.hostStates[hostId].targets = 0;
        }
      }
      this.writeStatus();
    }

    const lock = readJsonFileSafe(this.lockPath);
    if (lock && lock.pid === this.pid) {
      try {
        fs.unlinkSync(this.lockPath);
      } catch (_err) {
        // ignore
      }
    }

    this._stopped = true;
    this._stopping = false;

    if (this._onExit) {
      this._onExit(0, reason);
    }
  }
}

function isDirectEntry() {
  if (!process.argv[1]) return false;
  try {
    const entryPath = fs.realpathSync(path.resolve(process.argv[1]));
    const modulePath = fs.realpathSync(fileURLToPath(import.meta.url));
    return pathToFileURL(entryPath).href === pathToFileURL(modulePath).href;
  } catch (_err) {
    return import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href;
  }
}

if (isDirectEntry()) {
  const cli = parseCliArgs(process.argv.slice(2));
  const daemon = new OverlayDaemon({
    homeDir: cli.home,
    adminPort: cli.port,
    standalone: cli.standalone,
    graceMs: cli.graceMs,
    keepAlive: true,
    onExit: (code) => {
      process.exit(code);
    },
  });

  const handleSignal = () => {
    void daemon.shutdown('signal');
  };
  process.on('SIGINT', handleSignal);
  process.on('SIGTERM', handleSignal);

  daemon
    .start()
    .then((res) => {
      if (!res.started) {
        process.exit(0);
      }
    })
    .catch((err) => {
      process.stderr.write(`[castrun-overlay] fatal: ${err && err.stack ? err.stack : String(err)}\n`);
      process.exit(1);
    });
}
