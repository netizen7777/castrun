/**
 * Zero-dependency Node ESM Chrome DevTools Protocol (CDP) client,
 * direct loopback HTTP JSON helper (proxy-bypassing), and negative port cache.
 */

import http from 'node:http';

const DEFAULT_LOOPBACK_HOST = '127.0.0.1';
const DEFAULT_HTTP_TIMEOUT_MS = 500;
const DEFAULT_NEGATIVE_TTL_MS = 15000;
const DEFAULT_CDP_COMMAND_TIMEOUT_MS = 5000;

function normalizePort(port) {
  const num = Number(port);
  if (!Number.isInteger(num) || num < 1 || num > 65535) {
    throw new RangeError(`Invalid loopback port: ${port}`);
  }
  return num;
}

function normalizePath(reqPath) {
  const raw = String(reqPath || '/');
  return raw.startsWith('/') ? raw : `/${raw}`;
}

/**
 * Send an HTTP request directly to 127.0.0.1:<port> via node:http (agent: false),
 * bypassing HTTP_PROXY / HTTPS_PROXY environment variables.
 *
 * @param {number} port
 * @param {string} reqPath
 * @param {{
 *   method?: string,
 *   headers?: Record<string, string>,
 *   body?: string | Buffer | Record<string, unknown> | null,
 *   timeoutMs?: number,
 *   host?: string,
 * }} [options]
 * @returns {Promise<{ status: number, headers: import('node:http').IncomingHttpHeaders, raw: string, data: any }>}
 */
export function requestLoopback(port, reqPath, options = {}) {
  const validPort = normalizePort(port);
  const validPath = normalizePath(reqPath);
  const {
    method = 'GET',
    headers = {},
    body = null,
    timeoutMs = DEFAULT_HTTP_TIMEOUT_MS,
    host = DEFAULT_LOOPBACK_HOST,
  } = options;

  let payload = null;
  const finalHeaders = {
    Accept: 'application/json',
    Connection: 'close',
    ...headers,
  };

  if (body !== null && body !== undefined) {
    if (typeof body === 'string' || Buffer.isBuffer(body)) {
      payload = body;
    } else {
      payload = JSON.stringify(body);
      if (!Object.keys(finalHeaders).some((k) => k.toLowerCase() === 'content-type')) {
        finalHeaders['Content-Type'] = 'application/json';
      }
    }
    const byteLen = Buffer.byteLength(payload);
    finalHeaders['Content-Length'] = String(byteLen);
  }

  return new Promise((resolve, reject) => {
    let settled = false;
    let timer = null;

    const finish = (err, value) => {
      if (settled) return;
      settled = true;
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
      if (err) {
        reject(err);
      } else {
        resolve(value);
      }
    };

    const req = http.request(
      {
        host,
        port: validPort,
        path: validPath,
        method: String(method).toUpperCase(),
        headers: finalHeaders,
        agent: false,
      },
      (res) => {
        const chunks = [];
        res.on('data', (chunk) => {
          chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
        });
        res.on('error', (err) => finish(err));
        res.on('end', () => {
          const raw = Buffer.concat(chunks).toString('utf8');
          const status = Number(res.statusCode || 0);
          let data = null;
          if (raw.trim()) {
            try {
              data = JSON.parse(raw);
            } catch (_err) {
              data = null;
            }
          }
          finish(null, { status, headers: res.headers, raw, data });
        });
      },
    );

    const effectiveTimeout = Number(timeoutMs);
    if (Number.isFinite(effectiveTimeout) && effectiveTimeout > 0) {
      timer = setTimeout(() => {
        const err = new Error(`Loopback request timed out after ${effectiveTimeout}ms (${validPath})`);
        err.code = 'ETIMEDOUT';
        req.destroy(err);
        finish(err);
      }, effectiveTimeout);
      if (typeof timer.unref === 'function') {
        timer.unref();
      }
    }

    req.on('error', (err) => finish(err));
    if (payload !== null) {
      req.write(payload);
    }
    req.end();
  });
}

/**
 * GET JSON directly from http://127.0.0.1:<port><path> without proxy interference.
 *
 * @param {number} port
 * @param {string} reqPath
 * @param {{ timeoutMs?: number, headers?: Record<string, string> }} [options]
 * @returns {Promise<any>}
 */
export async function fetchJsonLoopback(port, reqPath, options = {}) {
  const { timeoutMs = DEFAULT_HTTP_TIMEOUT_MS, headers = {} } = options;
  const res = await requestLoopback(port, reqPath, {
    method: 'GET',
    timeoutMs,
    headers,
  });

  if (res.status < 200 || res.status >= 300) {
    const err = new Error(`HTTP ${res.status} from 127.0.0.1:${port}${normalizePath(reqPath)}`);
    err.status = res.status;
    err.body = res.raw;
    throw err;
  }

  if (res.data === null && res.raw.trim() !== 'null') {
    const err = new Error(`Invalid JSON from 127.0.0.1:${port}${normalizePath(reqPath)}`);
    err.body = res.raw;
    throw err;
  }

  return res.data;
}

/**
 * Negative cache for unreachable / stale CDP ports so periodic scans do not
 * stall repeatedly on dead ports.
 */
export class PortProbeCache {
  /**
   * @param {{ negativeTtlMs?: number, now?: () => number }} [options]
   */
  constructor(options = {}) {
    const ttl = Number(options.negativeTtlMs);
    this.negativeTtlMs = Number.isFinite(ttl) && ttl >= 0 ? ttl : DEFAULT_NEGATIVE_TTL_MS;
    this._now = typeof options.now === 'function' ? options.now : () => Date.now();
    this._deadPorts = new Map();
  }

  /**
   * Returns true if `port` is currently within its negative-cache window.
   * Expired entries are lazily evicted.
   * @param {number|string} port
   */
  isDead(port) {
    const key = Number(port);
    const entry = this._deadPorts.get(key);
    if (!entry) return false;
    if (this._now() >= entry.expiresAt) {
      this._deadPorts.delete(key);
      return false;
    }
    return true;
  }

  isBlocked(port) {
    return this.isDead(port);
  }

  markDead(port, reason = '') {
    const key = Number(port);
    const ts = this._now();
    this._deadPorts.set(key, {
      failedAt: ts,
      expiresAt: ts + this.negativeTtlMs,
      reason: String(reason || ''),
    });
  }

  markFailure(port, reason = '') {
    this.markDead(port, reason);
  }

  markAlive(port) {
    this._deadPorts.delete(Number(port));
  }

  clear(port) {
    if (port === undefined) {
      this._deadPorts.clear();
    } else {
      this._deadPorts.delete(Number(port));
    }
  }

  getEntry(port) {
    const key = Number(port);
    if (!this.isDead(key)) return null;
    return this._deadPorts.get(key) || null;
  }

  /**
   * Execute `probeFn(port)` unless `port` is negatively cached.
   * Marks dead on error or nullish result; marks alive on truthy result.
   *
   * @template T
   * @param {number} port
   * @param {(port: number) => Promise<T>} probeFn
   * @returns {Promise<{ ok: boolean, cached: boolean, value: T | null, error?: Error }>}
   */
  async probe(port, probeFn) {
    const key = Number(port);
    if (this.isDead(key)) {
      return { ok: false, cached: true, value: null };
    }
    try {
      const value = await probeFn(key);
      if (value === null || value === undefined) {
        this.markDead(key, 'empty probe result');
        return { ok: false, cached: false, value: null };
      }
      this.markAlive(key);
      return { ok: true, cached: false, value };
    } catch (err) {
      this.markDead(key, err && err.message ? err.message : String(err));
      return { ok: false, cached: false, value: null, error: err };
    }
  }
}

function attachWsListener(ws, event, handler) {
  if (typeof ws.addEventListener === 'function') {
    ws.addEventListener(event, handler);
    return () => {
      if (typeof ws.removeEventListener === 'function') {
        ws.removeEventListener(event, handler);
      }
    };
  }
  if (typeof ws.on === 'function') {
    ws.on(event, handler);
    return () => {
      if (typeof ws.off === 'function') {
        ws.off(event, handler);
      } else if (typeof ws.removeListener === 'function') {
        ws.removeListener(event, handler);
      }
    };
  }
  throw new TypeError('WebSocket implementation must support addEventListener or on');
}

function extractMessageText(eventOrData) {
  const payload =
    eventOrData && typeof eventOrData === 'object' && 'data' in eventOrData
      ? eventOrData.data
      : eventOrData;
  if (typeof payload === 'string') {
    return payload;
  }
  if (Buffer.isBuffer(payload)) {
    return payload.toString('utf8');
  }
  if (payload instanceof ArrayBuffer) {
    return Buffer.from(payload).toString('utf8');
  }
  if (ArrayBuffer.isView(payload)) {
    return Buffer.from(payload.buffer, payload.byteOffset, payload.byteLength).toString('utf8');
  }
  return String(payload ?? '');
}

/**
 * Lightweight Chrome DevTools Protocol client built on native globalThis.WebSocket.
 */
export class CdpClient {
  /**
   * @param {{
   *   webSocketFactory?: (wsUrl: string) => WebSocket,
   *   commandTimeoutMs?: number,
   * }} [options]
   */
  constructor(options = {}) {
    this._wsFactory =
      typeof options.webSocketFactory === 'function'
        ? options.webSocketFactory
        : (url) => {
            if (typeof globalThis.WebSocket !== 'function') {
              throw new Error('globalThis.WebSocket is not available in this Node runtime');
            }
            return new globalThis.WebSocket(url);
          };
    const timeout = Number(options.commandTimeoutMs);
    this._commandTimeoutMs =
      Number.isFinite(timeout) && timeout > 0 ? timeout : DEFAULT_CDP_COMMAND_TIMEOUT_MS;

    this._ws = null;
    this._wsUrl = null;
    this._connected = false;
    this._nextId = 1;
    this._pending = new Map();
    this._listeners = new Map();
    this._detachWsListeners = [];
  }

  get connected() {
    return this._connected;
  }

  get wsUrl() {
    return this._wsUrl;
  }

  /**
   * Connect to a CDP WebSocket debugger URL.
   * @param {string} wsUrl
   * @param {{ timeoutMs?: number }} [options]
   */
  connect(wsUrl, options = {}) {
    if (!wsUrl || typeof wsUrl !== 'string') {
      return Promise.reject(new TypeError('wsUrl must be a non-empty string'));
    }
    if (this._ws) {
      this.close();
    }

    const timeoutMs =
      Number.isFinite(Number(options.timeoutMs)) && Number(options.timeoutMs) > 0
        ? Number(options.timeoutMs)
        : this._commandTimeoutMs;

    return new Promise((resolve, reject) => {
      let ws;
      try {
        ws = this._wsFactory(wsUrl);
      } catch (err) {
        reject(err);
        return;
      }

      this._ws = ws;
      this._wsUrl = wsUrl;
      let opened = false;
      let settled = false;
      let openTimer = null;

      const clearOpenTimer = () => {
        if (openTimer !== null) {
          clearTimeout(openTimer);
          openTimer = null;
        }
      };

      const onOpen = () => {
        opened = true;
        this._connected = true;
        clearOpenTimer();
        if (!settled) {
          settled = true;
          resolve(this);
        }
        this._emit('open', { wsUrl });
      };

      const onMessage = (event) => {
        const text = extractMessageText(event);
        if (!text) return;
        let msg;
        try {
          msg = JSON.parse(text);
        } catch (_err) {
          return;
        }
        if (!msg || typeof msg !== 'object') return;

        if (typeof msg.id === 'number') {
          const entry = this._pending.get(msg.id);
          if (!entry) return;
          this._pending.delete(msg.id);
          if (entry.timer !== null) {
            clearTimeout(entry.timer);
          }
          if (msg.error) {
            const err = new Error(
              `CDP error (${msg.error.code ?? 'unknown'}): ${msg.error.message || 'Unknown error'}`,
            );
            err.code = msg.error.code;
            err.data = msg.error.data;
            entry.reject(err);
          } else {
            entry.resolve(msg.result ?? {});
          }
          return;
        }

        if (typeof msg.method === 'string') {
          this._emit(msg.method, msg.params ?? {});
          this._emit('*', { method: msg.method, params: msg.params ?? {} });
        }
      };

      const onError = (event) => {
        const rawErr = event && event.error instanceof Error ? event.error : null;
        const message =
          (rawErr && rawErr.message) ||
          (event && typeof event.message === 'string' && event.message) ||
          `CDP WebSocket error (${wsUrl})`;
        const err = rawErr || new Error(message);

        if (!opened && !settled) {
          settled = true;
          clearOpenTimer();
          this._cleanupSocket(err);
          reject(err);
          return;
        }
        this._emit('error', err);
      };

      const onClose = (event) => {
        clearOpenTimer();
        const reason = new Error(`CDP WebSocket closed (${wsUrl})`);
        if (!opened && !settled) {
          settled = true;
          this._cleanupSocket(reason);
          reject(reason);
          return;
        }
        this._cleanupSocket(reason);
        this._emit('close', event ?? {});
      };

      this._detachWsListeners = [
        attachWsListener(ws, 'open', onOpen),
        attachWsListener(ws, 'message', onMessage),
        attachWsListener(ws, 'error', onError),
        attachWsListener(ws, 'close', onClose),
      ];

      if (ws.readyState === 1) {
        onOpen();
        return;
      }

      openTimer = setTimeout(() => {
        if (!opened && !settled) {
          settled = true;
          const err = new Error(`CDP WebSocket connect timed out after ${timeoutMs}ms (${wsUrl})`);
          err.code = 'ETIMEDOUT';
          this._cleanupSocket(err);
          try {
            if (typeof ws.close === 'function') ws.close();
          } catch (_closeErr) {
            // ignore
          }
          reject(err);
        }
      }, timeoutMs);
      if (typeof openTimer.unref === 'function') {
        openTimer.unref();
      }
    });
  }

  /**
   * Send a CDP command and await its result.
   * @param {string} method
   * @param {Record<string, any>} [params]
   * @param {{ timeoutMs?: number }} [options]
   */
  send(method, params = {}, options = {}) {
    if (!this._connected || !this._ws) {
      return Promise.reject(new Error(`CDP client is not connected (method: ${method})`));
    }
    const id = this._nextId++;
    const timeoutMs =
      Number.isFinite(Number(options.timeoutMs)) && Number(options.timeoutMs) > 0
        ? Number(options.timeoutMs)
        : this._commandTimeoutMs;

    return new Promise((resolve, reject) => {
      let timer = null;
      if (timeoutMs > 0) {
        timer = setTimeout(() => {
          this._pending.delete(id);
          const err = new Error(`CDP command timed out after ${timeoutMs}ms: ${method}`);
          err.code = 'ETIMEDOUT';
          reject(err);
        }, timeoutMs);
        if (typeof timer.unref === 'function') {
          timer.unref();
        }
      }

      this._pending.set(id, { resolve, reject, timer, method });

      try {
        this._ws.send(JSON.stringify({ id, method, params }));
      } catch (err) {
        this._pending.delete(id);
        if (timer !== null) clearTimeout(timer);
        reject(err);
      }
    });
  }

  /**
   * Subscribe to a CDP event (e.g. 'Runtime.bindingCalled', 'close', '*').
   * Returns an unsubscribe function.
   * @param {string} event
   * @param {(payload: any) => void} fn
   */
  on(event, fn) {
    if (typeof fn !== 'function') {
      throw new TypeError('Event listener must be a function');
    }
    let set = this._listeners.get(event);
    if (!set) {
      set = new Set();
      this._listeners.set(event, set);
    }
    set.add(fn);
    return () => this.off(event, fn);
  }

  off(event, fn) {
    const set = this._listeners.get(event);
    if (!set) return;
    set.delete(fn);
    if (set.size === 0) {
      this._listeners.delete(event);
    }
  }

  close() {
    const ws = this._ws;
    const reason = new Error('CDP client closed');
    this._cleanupSocket(reason);
    if (ws && typeof ws.close === 'function') {
      try {
        ws.close();
      } catch (_err) {
        // ignore close errors
      }
    }
  }

  enableRuntime() {
    return this.send('Runtime.enable', {});
  }

  enablePage() {
    return this.send('Page.enable', {});
  }

  addBinding(name) {
    return this.send('Runtime.addBinding', { name: String(name) });
  }

  evaluate(expr, options = {}) {
    const {
      awaitPromise = false,
      returnByValue = true,
    } = options;
    return this.send('Runtime.evaluate', {
      expression: String(expr),
      awaitPromise: Boolean(awaitPromise),
      returnByValue: Boolean(returnByValue),
    });
  }

  addScriptOnNewDocument(src) {
    return this.send('Page.addScriptToEvaluateOnNewDocument', {
      source: String(src),
    });
  }

  _cleanupSocket(rejectReason) {
    this._connected = false;
    for (const detach of this._detachWsListeners) {
      try {
        detach();
      } catch (_err) {
        // ignore
      }
    }
    this._detachWsListeners = [];
    this._ws = null;

    if (this._pending.size > 0) {
      const entries = [...this._pending.values()];
      this._pending.clear();
      for (const entry of entries) {
        if (entry.timer !== null) {
          clearTimeout(entry.timer);
        }
        entry.reject(rejectReason || new Error('CDP connection closed'));
      }
    }
  }

  _emit(event, payload) {
    const set = this._listeners.get(event);
    if (!set || set.size === 0) return;
    for (const fn of [...set]) {
      try {
        fn(payload);
      } catch (_err) {
        // keep other listeners running
      }
    }
  }
}
