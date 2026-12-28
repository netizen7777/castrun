import {spawn} from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

import {t} from './i18n/index.ts';

const BACKOFF_MS = [1000, 3000, 10000];
const DEFAULT_TIMEOUT_MS = 15000;
const DEFAULT_GRACE_MS = 2000;

export function detectHostOrigin(
  appName: string,
  uriScheme?: string,
  configuredOrigin?: string,
): string {
  const configured = configuredOrigin?.trim().toLowerCase() ?? '';
  if (configured) return configured;
  const fingerprint = `${appName || ''} ${uriScheme || ''}`.toLowerCase();
  if (fingerprint.includes('antigravity')) return 'antigravity';
  if (fingerprint.includes('cursor')) return 'cursor';
  if (fingerprint.includes('codebuddy') || fingerprint.includes('workbuddy')) return 'codebuddy';
  return 'unknown';
}

export function expandHomePath(inputPath: string, homeDir?: string): string {
  const trimmed = inputPath.trim();
  const baseHome = homeDir ?? os.homedir();
  if (trimmed === '~') return baseHome;
  if (trimmed.startsWith('~/') || trimmed.startsWith('~\\')) {
    return path.join(baseHome, trimmed.slice(2));
  }
  return trimmed;
}

export function resolvePythonCommand(
  repoPath: string,
  configuredPython?: string,
  platform: NodeJS.Platform = process.platform,
): string {
  const configured = expandHomePath(configuredPython ?? '');
  if (configured) return configured;
  const expandedRepo = expandHomePath(repoPath);
  const candidates =
    platform === 'win32'
      ? [
          path.join(expandedRepo, '.venv', 'Scripts', 'python.exe'),
          path.resolve(expandedRepo, '..', '.venv', 'Scripts', 'python.exe'),
          path.join(expandedRepo, '.venv', 'bin', 'python'),
          path.resolve(expandedRepo, '..', '.venv', 'bin', 'python'),
        ]
      : [
          path.join(expandedRepo, '.venv', 'bin', 'python'),
          path.resolve(expandedRepo, '..', '.venv', 'bin', 'python'),
        ];
  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) return candidate;
  }
  return platform === 'win32' ? 'python' : 'python3';
}

export class LineBuffer {
  private pending = '';

  push(chunk: string | Buffer): string[] {
    this.pending += typeof chunk === 'string' ? chunk : chunk.toString('utf8');
    const lines: string[] = [];
    let newline = this.pending.indexOf('\n');
    while (newline >= 0) {
      const line = this.pending.slice(0, newline);
      this.pending = this.pending.slice(newline + 1);
      if (line.trim()) lines.push(line);
      newline = this.pending.indexOf('\n');
    }
    return lines;
  }
}

interface PendingRequest {
  proc: BridgeProcess;
  resolve: (value: unknown) => void;
  reject: (reason: Error) => void;
  timer: NodeJS.Timeout;
}

interface BridgeReader {
  setEncoding?(encoding: BufferEncoding): void;
  on(event: string, listener: (...args: unknown[]) => void): void;
}

interface BridgeWriter {
  write(chunk: string | Uint8Array): unknown;
  end(): void;
  on(event: string, listener: (...args: unknown[]) => void): void;
}

export interface BridgeProcess {
  stdin: BridgeWriter | null;
  stdout: BridgeReader | null;
  stderr: BridgeReader | null;
  pid?: number;
  exitCode: number | null;
  killed: boolean;
  kill(signal?: NodeJS.Signals): boolean;
  on(event: 'exit' | 'error', listener: (...args: unknown[]) => void): void;
  once(event: 'exit', listener: (code: number | null, signal: NodeJS.Signals | null) => void): void;
}

export interface BridgeSpawnOptions {
  cwd: string;
  env: NodeJS.ProcessEnv;
  stdio: ['pipe', 'pipe', 'pipe'];
}

export type BridgeSpawnFn = (
  command: string,
  args: readonly string[],
  options: BridgeSpawnOptions,
) => BridgeProcess;

export interface PythonBridgeClientOptions {
  repoPath: string;
  pythonPath?: string;
  homeDir?: string;
  origin?: string;
  spawnImpl?: BridgeSpawnFn;
  requestTimeoutMs?: number;
  graceMs?: number;
}

function defaultSpawn(command: string, args: readonly string[], options: BridgeSpawnOptions): BridgeProcess {
  return spawn(command, [...args], options) as unknown as BridgeProcess;
}

function isAlive(proc: BridgeProcess | null): boolean {
  return Boolean(proc && proc.exitCode === null && !proc.killed);
}

function tryResolveRealRepoPath(repoPath: string): string | null {
  const expanded = expandHomePath(repoPath);
  if (!expanded) return null;
  try {
    return fs.realpathSync(expanded);
  } catch {
    return null;
  }
}

export class PythonBridgeClient {
  private readonly pending = new Map<number, PendingRequest>();
  private readonly intentionalStops = new WeakSet<BridgeProcess>();
  private readonly retiringStops = new Set<Promise<number | null>>();
  private child: BridgeProcess | null = null;
  private spawnedRealRepoPath: string | null = null;
  private starting: Promise<BridgeProcess> | null = null;
  private nextId = 0;
  private backoffIndex = 0;
  private nextStartAt = 0;
  private lastStderr = '';
  private disposed = false;
  private disposePromise: Promise<number | null> | null = null;

  private readonly options: PythonBridgeClientOptions;

  constructor(options: PythonBridgeClientOptions) {
    this.options = options;
  }

  get pid(): number | undefined {
    const pid = this.child?.pid;
    return typeof pid === 'number' && pid > 0 ? pid : undefined;
  }

  request<T = unknown>(method: string, params: Record<string, unknown> = {}): Promise<T> {
    return this.ensureProcess().then((proc) => this.send<T>(proc, method, params));
  }

  dispose(): Promise<number | null> {
    if (this.disposePromise) return this.disposePromise;
    this.disposed = true;
    const proc = this.child;
    this.child = null;
    this.spawnedRealRepoPath = null;
    const activeStop = proc ? this.stopProcess(proc) : Promise.resolve(null);
    const pendingRetires = [...this.retiringStops];
    this.disposePromise = Promise.all([activeStop, ...pendingRetires]).then(([code]) => code);
    return this.disposePromise;
  }

  private stopProcess(proc: BridgeProcess): Promise<number | null> {
    this.intentionalStops.add(proc);
    if (!isAlive(proc)) {
      return Promise.resolve(proc.exitCode ?? null);
    }
    const stopPromise = new Promise<number | null>((resolve) => {
      let settled = false;
      const finish = (code: number | null) => {
        if (settled) return;
        settled = true;
        clearTimeout(termTimer);
        clearTimeout(killTimer);
        resolve(code);
      };
      proc.once('exit', (code) => finish(code));
      try {
        proc.stdin?.end();
      } catch {
        // The pipe may already be closed.
      }
      const grace = this.options.graceMs ?? DEFAULT_GRACE_MS;
      const termTimer = setTimeout(() => {
        try {
          if (process.platform === 'win32') {
            proc.kill();
          } else {
            proc.kill('SIGTERM');
          }
        } catch {
          // Already gone.
        }
      }, grace);
      const killTimer = setTimeout(() => {
        try {
          if (process.platform === 'win32') {
            proc.kill();
          } else {
            proc.kill('SIGKILL');
          }
        } catch {
          // Already gone.
        }
        finish(proc.exitCode);
      }, grace + 1000);
      termTimer.unref?.();
      killTimer.unref?.();
    });
    this.retiringStops.add(stopPromise);
    void stopPromise.finally(() => {
      this.retiringStops.delete(stopPromise);
    });
    return stopPromise;
  }

  private ensureProcess(): Promise<BridgeProcess> {
    if (this.disposed) return Promise.reject(new Error('bridge disposed'));
    if (this.starting) return this.starting;
    const current = this.child;
    if (current && isAlive(current)) {
      const currentRealRepo = tryResolveRealRepoPath(this.options.repoPath);
      if (
        this.spawnedRealRepoPath === null
        || currentRealRepo === null
        || currentRealRepo === this.spawnedRealRepoPath
      ) {
        return Promise.resolve(current);
      }
      this.child = null;
      this.spawnedRealRepoPath = null;
      this.backoffIndex = 0;
      this.nextStartAt = 0;
      void this.stopProcess(current);
    }
    const tracked = this.startProcess().finally(() => {
      if (this.starting === tracked) this.starting = null;
    });
    this.starting = tracked;
    return tracked;
  }

  private async startProcess(): Promise<BridgeProcess> {
    const waitMs = this.nextStartAt - Date.now();
    if (waitMs > 0) await delay(waitMs);
    if (this.disposed) throw new Error('bridge disposed');

    const expandedRepo = expandHomePath(this.options.repoPath);
    const realRepo = tryResolveRealRepoPath(expandedRepo);
    const python = resolvePythonCommand(expandedRepo, this.options.pythonPath);
    const args = ['-m', 'castrun.ide_bridge'];
    const home = expandHomePath(this.options.homeDir ?? '');
    if (home) args.push('--home', home);
    const origin = this.options.origin?.trim();
    if (origin) args.push('--origin', origin);
    const prev = process.env.PYTHONPATH;
    const env: NodeJS.ProcessEnv = {
      ...process.env,
      PYTHONPATH: prev ? `${expandedRepo}${path.delimiter}${prev}` : expandedRepo,
      ...(origin ? {CASTRUN_ORIGIN: origin} : {}),
    };
    const proc = (this.options.spawnImpl ?? defaultSpawn)(python, args, {
      cwd: expandedRepo,
      env,
      stdio: ['pipe', 'pipe', 'pipe'],
    });
    if (!proc.stdin || !proc.stdout) throw new Error('bridge stdio is not piped');
    this.child = proc;
    this.spawnedRealRepoPath = realRepo;
    this.wire(proc);
    return proc;
  }

  private wire(proc: BridgeProcess): void {
    const lines = new LineBuffer();
    proc.stdout?.setEncoding?.('utf8');
    proc.stdout?.on('data', (chunk) => {
      if (typeof chunk !== 'string' && !Buffer.isBuffer(chunk)) return;
      for (const line of lines.push(chunk)) this.handleLine(line);
    });
    proc.stdout?.on?.('error', () => {});
    proc.stdin?.on?.('error', () => {});
    proc.stderr?.on('data', (chunk) => {
      const text = String(chunk).trim();
      if (text) this.lastStderr = text.slice(-500);
    });

    let counted = false;
    const fail = (err: Error) => {
      if (this.child === proc) {
        this.child = null;
        this.spawnedRealRepoPath = null;
      }
      this.rejectForProcess(proc, err);
      if (!this.disposed && !this.intentionalStops.has(proc) && !counted) {
        counted = true;
        this.bumpBackoff();
      }
    };
    proc.on('error', (err) => {
      const error = err instanceof Error ? err : new Error(String(err));
      this.lastStderr = error.message;
      fail(error);
    });
    proc.on('exit', (code, signal) => {
      const exitCode = typeof code === 'number' ? code : null;
      const exitSignal = typeof signal === 'string' ? signal : null;
      const reason = this.lastStderr || `bridge exited (${exitCode ?? exitSignal ?? 'unknown'})`;
      fail(new Error(reason));
    });
  }

  private send<T>(proc: BridgeProcess, method: string, params: Record<string, unknown>): Promise<T> {
    const input = proc.stdin;
    if (!isAlive(proc) || !input) return Promise.reject(new Error('bridge is not running'));
    const id = ++this.nextId;
    const line = `${JSON.stringify({id, method, params})}\n`;
    return new Promise<T>((resolve, reject) => {
      // Keep the timeout timer ref'd while an RPC is in flight so Node event loops
      // waiting on this promise (e.g. Node 22 node:test with FakeProcess) do not
      // exit prematurely; clearTimeout always runs on reply, exit, or dispose.
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(t('bridgeClient.error.timeout')));
      }, this.options.requestTimeoutMs ?? DEFAULT_TIMEOUT_MS);
      this.pending.set(id, {
        proc,
        resolve: (value) => resolve(value as T),
        reject,
        timer,
      });
      try {
        input.write(line);
      } catch (err) {
        clearTimeout(timer);
        this.pending.delete(id);
        reject(err instanceof Error ? err : new Error(String(err)));
      }
    });
  }

  private handleLine(line: string): void {
    let message: {id?: unknown; ok?: unknown; data?: unknown; error?: unknown};
    try {
      message = JSON.parse(line) as typeof message;
    } catch {
      return;
    }
    if (!message || typeof message !== 'object' || typeof message.id !== 'number') return;
    const slot = this.pending.get(message.id);
    if (!slot) return;
    clearTimeout(slot.timer);
    this.pending.delete(message.id);
    this.backoffIndex = 0;
    if (message.ok === true) {
      slot.resolve(message.data);
      return;
    }
    const reason = typeof message.error === 'string' && message.error ? message.error : 'bridge error';
    slot.reject(new Error(reason));
  }

  private rejectForProcess(proc: BridgeProcess, err: Error): void {
    for (const [id, slot] of this.pending) {
      if (slot.proc !== proc) continue;
      clearTimeout(slot.timer);
      this.pending.delete(id);
      slot.reject(err);
    }
  }

  private bumpBackoff(): void {
    const delayMs = BACKOFF_MS[Math.min(this.backoffIndex, BACKOFF_MS.length - 1)] ?? 10000;
    this.backoffIndex = Math.min(this.backoffIndex + 1, BACKOFF_MS.length);
    this.nextStartAt = Date.now() + delayMs;
  }
}

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, ms);
    timer.unref?.();
  });
}
