import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
import {EventEmitter} from 'node:events';
import {PassThrough} from 'node:stream';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {beforeEach, describe, it} from 'node:test';
import {fileURLToPath} from 'node:url';

import {
  type BridgeSpawnOptions,
  detectHostOrigin,
  expandHomePath,
  LineBuffer,
  PythonBridgeClient,
  resolvePythonCommand,
} from './bridgeClient.ts';
import {getExtLocale, setExtLocale} from './i18n/index.ts';
import {validateOpenFilePath} from './panel.ts';
import {formatStatusBarState} from './statusBar.ts';
import {RunsDirectoryWatcher} from './watcher.ts';

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const VENV_PYTHON = path.join(REPO_ROOT, '.venv', 'bin', 'python');

function resolveTestPython(): string {
  if (fs.existsSync(VENV_PYTHON)) return VENV_PYTHON;
  const winVenv = path.join(REPO_ROOT, '.venv', 'Scripts', 'python.exe');
  if (fs.existsSync(winVenv)) return winVenv;
  const candidates = process.platform === 'win32' ? ['python', 'python3'] : ['python3', 'python'];
  for (const candidate of candidates) {
    const res = spawnSync(candidate, ['--version'], {stdio: 'ignore'});
    if (!res.error && res.status === 0) return candidate;
  }
  return '';
}

class FakeProcess extends EventEmitter {
  stdin = new PassThrough();
  stdout = new PassThrough();
  stderr = new PassThrough();
  pid = 424242;
  exitCode: number | null = null;
  killed = false;

  constructor() {
    super();
    this.stdin.on('finish', () => {
      if (this.exitCode === null && !this.killed) this.finish(0, null);
    });
  }

  finish(code: number | null, signal: NodeJS.Signals | null): void {
    if (this.exitCode !== null || this.killed) return;
    this.exitCode = code;
    this.emit('exit', code, signal);
  }

  kill(signal?: NodeJS.Signals): boolean {
    if (this.exitCode !== null) return true;
    this.killed = true;
    const code = signal === 'SIGKILL' ? null : 0;
    this.exitCode = code;
    this.emit('exit', code, signal ?? null);
    return true;
  }
}

function spawnFake(onReady: (proc: FakeProcess) => void) {
  return () => {
    const proc = new FakeProcess();
    onReady(proc);
    return proc;
  };
}

function readRequestLines(proc: FakeProcess, count: number): Promise<Array<{id: number; method: string}>> {
  return new Promise((resolve, reject) => {
    let buffer = '';
    const collected: string[] = [];
    const timer = setTimeout(() => reject(new Error(`timed out waiting for ${count} bridge requests`)), 2000);
    const onData = (chunk: Buffer | string) => {
      buffer += chunk.toString();
      const lines = buffer.split('\n');
      buffer = lines.pop() ?? '';
      for (const line of lines) {
        if (line.trim()) collected.push(line);
      }
      if (collected.length < count) return;
      proc.stdin.off('data', onData);
      clearTimeout(timer);
      resolve(collected.slice(0, count).map((line) => JSON.parse(line) as {id: number; method: string}));
    };
    proc.stdin.on('data', onData);
  });
}

function writeRun(
  home: string,
  runId: string,
  runName: string,
  status: string,
  updatedAt: string,
  origin = 'antigravity',
): void {
  const dir = path.join(home, 'runs', origin, runId);
  fs.mkdirSync(dir, {recursive: true});
  const manifest = {
    run_id: runId,
    run_name: runName,
    status,
    created_at: '2026-11-26T00:00:00Z',
    updated_at: updatedAt,
    plan: {
      run_name: runName,
      tasks: [{id: 't1', prompt: 'watch the run', workspace: home}],
      notes: null,
    },
    routes: [],
    results: {},
  };
  fs.writeFileSync(path.join(dir, 'manifest.json'), JSON.stringify(manifest));
}

async function until(predicate: () => boolean, timeoutMs: number, label: string): Promise<void> {
  const started = Date.now();
  while (!predicate()) {
    if (Date.now() - started > timeoutMs) throw new Error(`timeout: ${label}`);
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
}

function isPidAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

describe('LineBuffer', () => {
  it('reassembles a JSON line split across chunks and a chunk that contains two lines', () => {
    const buffer = new LineBuffer();
    const split = '{"id":1,"ok":true,"data":{"n":1}}';
    const mid = Math.floor(split.length / 2);
    assert.deepEqual(buffer.push(split.slice(0, mid)), []);
    assert.deepEqual(buffer.push(`${split.slice(mid)}\n{"id":2,"ok":true,"data":{"n":2}}\n`), [
      '{"id":1,"ok":true,"data":{"n":1}}',
      '{"id":2,"ok":true,"data":{"n":2}}',
    ]);
  });
});

describe('PythonBridgeClient framing', () => {
  it('resolves a response that arrives in two stdout chunks', async () => {
    const client = new PythonBridgeClient({
      repoPath: REPO_ROOT,
      pythonPath: VENV_PYTHON,
      spawnImpl: spawnFake((proc) => {
        void readRequestLines(proc, 1).then((reqs) => {
          const body = JSON.stringify({id: reqs[0]?.id, ok: true, data: {active_count: 0}});
          const mid = Math.floor(body.length / 2);
          proc.stdout.write(body.slice(0, mid));
          proc.stdout.write(`${body.slice(mid)}\n`);
        });
      }),
    });
    try {
      const data = await client.request<{active_count: number}>('status_summary', {});
      assert.deepEqual(data, {active_count: 0});
    } finally {
      await client.dispose();
    }
  });

  it('decodes two JSON lines delivered in one stdout chunk', async () => {
    const client = new PythonBridgeClient({
      repoPath: REPO_ROOT,
      pythonPath: VENV_PYTHON,
      spawnImpl: spawnFake((proc) => {
        void readRequestLines(proc, 2).then((reqs) => {
          const lines = reqs.map((req) => JSON.stringify({id: req.id, ok: true, data: {method: req.method}}));
          proc.stdout.write(`${lines.join('\n')}\n`);
        });
      }),
    });
    try {
      const [summary, runs] = await Promise.all([
        client.request<{method: string}>('status_summary', {}),
        client.request<{method: string}>('app_list_runs', {limit: 30}),
      ]);
      assert.deepEqual(summary, {method: 'status_summary'});
      assert.deepEqual(runs, {method: 'app_list_runs'});
    } finally {
      await client.dispose();
    }
  });

  it('matches an out-of-order id=2 response to the second request', async () => {
    const client = new PythonBridgeClient({
      repoPath: REPO_ROOT,
      pythonPath: VENV_PYTHON,
      spawnImpl: spawnFake((proc) => {
        void readRequestLines(proc, 2).then((reqs) => {
          const first = reqs[0];
          const second = reqs[1];
          assert.ok(first && second);
          assert.notEqual(first.id, second.id);
          proc.stdout.write(`${JSON.stringify({id: second.id, ok: true, data: {n: 2}})}\n`);
          proc.stdout.write(`${JSON.stringify({id: first.id, ok: true, data: {n: 1}})}\n`);
        });
      }),
    });
    try {
      const [first, second] = await Promise.all([
        client.request<{n: number}>('status_summary', {}),
        client.request<{n: number}>('app_list_runs', {}),
      ]);
      assert.deepEqual(first, {n: 1});
      assert.deepEqual(second, {n: 2});
    } finally {
      await client.dispose();
    }
  });
});

describe('detectHostOrigin', () => {
  it('prefers configuredOrigin and normalizes case/whitespace', () => {
    assert.equal(detectHostOrigin('Cursor', 'cursor', '  CodeBuddy '), 'codebuddy');
    assert.equal(detectHostOrigin('Antigravity IDE', 'vscode', 'CURSOR'), 'cursor');
  });

  it('detects Antigravity, Cursor, CodeBuddy from appName/uriScheme and falls back to unknown', () => {
    assert.equal(detectHostOrigin('Antigravity IDE', 'antigravity'), 'antigravity');
    assert.equal(detectHostOrigin('Cursor', 'vscode'), 'cursor');
    assert.equal(detectHostOrigin('Visual Studio Code', 'cursor'), 'cursor');
    assert.equal(detectHostOrigin('CodeBuddy IDE', 'vscode'), 'codebuddy');
    assert.equal(detectHostOrigin('Tencent Editor', 'CodeBuddy'), 'codebuddy');
    assert.equal(detectHostOrigin('Visual Studio Code', 'vscode', '   '), 'unknown');
  });
});

describe('PythonBridgeClient origin propagation', () => {
  it('passes --origin and CASTRUN_ORIGIN when origin is non-empty', async () => {
    let capturedArgs: readonly string[] = [];
    let capturedEnv: NodeJS.ProcessEnv | undefined;
    const client = new PythonBridgeClient({
      repoPath: REPO_ROOT,
      pythonPath: VENV_PYTHON,
      origin: 'codebuddy',
      spawnImpl: (_cmd, args, options: BridgeSpawnOptions) => {
        capturedArgs = args;
        capturedEnv = options.env;
        const proc = new FakeProcess();
        void readRequestLines(proc, 1).then((reqs) => {
          proc.stdout.write(`${JSON.stringify({id: reqs[0]?.id, ok: true, data: {active_count: 0}})}\n`);
        });
        return proc;
      },
    });
    try {
      await client.request('status_summary', {});
      assert.ok(capturedArgs.includes('--origin'));
      const originFlagIdx = capturedArgs.indexOf('--origin');
      assert.equal(capturedArgs[originFlagIdx + 1], 'codebuddy');
      assert.equal(capturedEnv?.CASTRUN_ORIGIN, 'codebuddy');
    } finally {
      await client.dispose();
    }
  });

  it('omits --origin when origin is empty or whitespace', async () => {
    let capturedArgs: readonly string[] = [];
    const client = new PythonBridgeClient({
      repoPath: REPO_ROOT,
      pythonPath: VENV_PYTHON,
      origin: '  ',
      spawnImpl: (_cmd, args) => {
        capturedArgs = args;
        const proc = new FakeProcess();
        void readRequestLines(proc, 1).then((reqs) => {
          proc.stdout.write(`${JSON.stringify({id: reqs[0]?.id, ok: true, data: {active_count: 0}})}\n`);
        });
        return proc;
      },
    });
    try {
      await client.request('status_summary', {});
      assert.equal(capturedArgs.includes('--origin'), false);
    } finally {
      await client.dispose();
    }
  });
});

describe('PythonBridgeClient real ide_bridge', () => {
  it('reads status_summary and app_list_runs isolated by origin, then exits 0 on dispose', async () => {
    const pythonCmd = resolveTestPython();
    assert.ok(pythonCmd, 'expected repo .venv python or system python3/python to be available');
    const home = fs.mkdtempSync(path.join(os.tmpdir(), 'ad-ide-bridge-'));
    writeRun(home, 'run-ide-running', 'ide-running', 'running', '2026-11-26T00:00:02Z', 'antigravity');
    writeRun(home, 'run-ide-done', 'ide-done', 'completed', '2026-11-26T00:00:01Z', 'antigravity');
    writeRun(home, 'run-codebuddy-other', 'cb-other', 'running', '2026-11-26T00:00:03Z', 'codebuddy');
    const client = new PythonBridgeClient({
      repoPath: REPO_ROOT,
      pythonPath: pythonCmd,
      homeDir: home,
      origin: 'antigravity',
    });
    try {
      const summary = await client.request<{
        origin: string;
        active_count: number;
        total_runs: number;
        active_runs: Array<{run_id: string; run_name: string; status: string; completed_count: number; task_count: number}>;
        latest_run: {run_id: string} | null;
      }>('status_summary', {});
      assert.equal(summary.origin, 'antigravity');
      assert.equal(summary.active_count, 1);
      assert.equal(summary.total_runs, 2);
      assert.equal(summary.active_runs[0]?.run_id, 'run-ide-running');
      assert.equal(summary.active_runs[0]?.run_name, 'ide-running');
      assert.equal(summary.active_runs[0]?.status, 'running');
      assert.equal(summary.active_runs[0]?.completed_count, 0);
      assert.equal(summary.active_runs[0]?.task_count, 1);
      assert.equal(summary.latest_run?.run_id, 'run-ide-running');

      const listed = await client.request<{origin: string; runs: Array<{run_id: string}>}>('app_list_runs', {limit: 30});
      assert.equal(listed.origin, 'antigravity');
      assert.deepEqual(
        listed.runs.map((run) => run.run_id).sort(),
        ['run-ide-done', 'run-ide-running'],
      );

      const pid = client.pid;
      assert.equal(typeof pid, 'number');
      assert.ok(pid && pid > 0);
      const code = await client.dispose();
      assert.equal(code, 0);
      await until(() => !isPidAlive(pid), 2000, 'bridge process still alive');
    } finally {
      await client.dispose();
      fs.rmSync(home, {recursive: true, force: true});
    }
  });
});

describe('formatStatusBarState', () => {
  beforeEach(() => {
    setExtLocale('zh-CN');
  });

  it('formats idle, active, and error states', () => {
    const idle = formatStatusBarState({active_count: 0, latest_run: null});
    assert.equal(idle.text, '$(pulse) CastRun');
    assert.equal(idle.isActive, false);
    assert.equal(idle.tooltip, '暂无调度任务，点击打开监控面板');

    const idleNamed = formatStatusBarState({
      active_count: 0,
      latest_run: {run_name: 'demo-done', status: 'completed'},
    });
    assert.equal(idleNamed.text, '$(pulse) CastRun');
    assert.equal(idleNamed.isActive, false);
    assert.equal(idleNamed.tooltip, 'demo-done (completed)');

    const active = formatStatusBarState({
      active_count: 2,
      active_runs: [
        {run_name: 'alpha', status: 'running', completed_count: 1, task_count: 3},
        {run_name: 'beta', status: 'queued', completed_count: 0, task_count: 1},
      ],
    });
    assert.equal(active.text, '$(sync~spin) CastRun · 2');
    assert.equal(active.isActive, true);
    assert.equal(active.tooltip, 'alpha (running, 1/3)\nbeta (queued, 0/1)\n点击查看');

    const failed = formatStatusBarState({error: 'python missing'});
    assert.equal(failed.text, '$(warning) CastRun');
    assert.equal(failed.isActive, false);
    assert.match(failed.tooltip, /python missing/);
    assert.match(failed.tooltip, /castrun\.repoPath/);
    assert.match(failed.tooltip, /pythonPath/);
  });

  it('includes origin tag in tooltip when origin is provided', () => {
    const idle = formatStatusBarState({active_count: 0, latest_run: null, origin: 'codebuddy'});
    assert.equal(idle.tooltip, '[CodeBuddy] 暂无调度任务，点击打开监控面板');

    const idleNamed = formatStatusBarState({
      active_count: 0,
      origin: 'cursor',
      latest_run: {run_name: 'demo-done', status: 'completed'},
    });
    assert.equal(idleNamed.tooltip, '[Cursor] demo-done (completed)');

    const active = formatStatusBarState({
      origin: 'antigravity',
      active_count: 1,
      active_runs: [{run_name: 'alpha', status: 'running', completed_count: 1, task_count: 3}],
    });
    assert.equal(active.tooltip, '[Antigravity]\nalpha (running, 1/3)\n点击查看');

    const unknown = formatStatusBarState({active_count: 0, latest_run: null, origin: 'unknown'});
    assert.equal(unknown.tooltip, '[未识别客户端] 暂无调度任务，点击打开监控面板');
  });

  it('formats English states and unknown client tag without mutating global locale', () => {
    const idle = formatStatusBarState({active_count: 0, latest_run: null, origin: 'unknown'}, 'en');
    assert.equal(idle.tooltip, '[Unknown Client] No dispatch runs yet, click to open Monitor');
    assert.equal(getExtLocale(), 'zh-CN');

    const active = formatStatusBarState(
      {
        origin: 'unknown',
        active_count: 1,
        active_runs: [{run_name: 'alpha', status: 'running', completed_count: 1, task_count: 3}],
      },
      'en',
    );
    assert.equal(active.tooltip, '[Unknown Client]\nalpha (running, 1/3)\nClick to view');

    const failed = formatStatusBarState({error: 'python missing'}, 'en');
    assert.equal(failed.tooltip, 'python missing\nPlease check castrun.repoPath / pythonPath settings');
    assert.equal(getExtLocale(), 'zh-CN');
  });

  it('follows monitor_config_summary.language when explicit locale is omitted', () => {
    const enSummary = formatStatusBarState({
      origin: 'unknown',
      active_count: 0,
      latest_run: null,
      monitor_config_summary: {language: 'en'},
    });
    assert.equal(enSummary.tooltip, '[Unknown Client] No dispatch runs yet, click to open Monitor');
    assert.equal(getExtLocale(), 'zh-CN');

    setExtLocale('en');
    const zhSummary = formatStatusBarState({
      origin: 'unknown',
      active_count: 0,
      latest_run: null,
      monitor_config_summary: {language: 'zh-CN'},
    });
    assert.equal(zhSummary.tooltip, '[未识别客户端] 暂无调度任务，点击打开监控面板');
    assert.equal(getExtLocale(), 'en');

    const autoSummary = formatStatusBarState({
      origin: 'unknown',
      active_count: 0,
      latest_run: null,
      monitor_config_summary: {language: 'auto'},
    });
    assert.equal(autoSummary.tooltip, '[Unknown Client] No dispatch runs yet, click to open Monitor');
  });
});

describe('expandHomePath', () => {
  it('expands ~ and ~/... using homeDir override or os.homedir(), leaving absolute paths intact', () => {
    assert.equal(expandHomePath('~', '/custom/home'), '/custom/home');
    assert.equal(expandHomePath('  ~  ', '/custom/home'), '/custom/home');
    assert.equal(expandHomePath('~/foo/bar', '/custom/home'), path.join('/custom/home', 'foo/bar'));
    assert.equal(expandHomePath('~\\baz', '/custom/home'), path.join('/custom/home', 'baz'));
    assert.equal(expandHomePath('/abs/path', '/custom/home'), '/abs/path');
    assert.equal(expandHomePath('  /abs/path  ', '/custom/home'), '/abs/path');
    assert.equal(expandHomePath('~/.castrun/runtime/current'), path.join(os.homedir(), '.castrun/runtime/current'));
  });
});

describe('resolvePythonCommand', () => {
  it('prefers the repo venv when pythonPath is empty, otherwise the configured interpreter', () => {
    const repo = fs.mkdtempSync(path.join(os.tmpdir(), 'ad-ide-python-'));
    const venvPython = path.join(repo, '.venv', 'bin', 'python');
    fs.mkdirSync(path.dirname(venvPython), {recursive: true});
    fs.writeFileSync(venvPython, '');
    try {
      assert.equal(resolvePythonCommand(repo, ''), venvPython);
      assert.equal(resolvePythonCommand(repo, '  '), venvPython);
      assert.equal(resolvePythonCommand(repo, '/custom/bin/python'), '/custom/bin/python');
      assert.equal(resolvePythonCommand(repo, '~/custom/python'), path.join(os.homedir(), 'custom/python'));
      const bare = fs.mkdtempSync(path.join(os.tmpdir(), 'ad-ide-python-bare-'));
      assert.equal(resolvePythonCommand(bare, ''), 'python3');
      fs.rmSync(bare, {recursive: true, force: true});
    } finally {
      fs.rmSync(repo, {recursive: true, force: true});
    }
  });

  it('probes sibling <repoPath>/../.venv/bin/python for runtime/current snapshots', () => {
    const runtimeRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'ad-ide-runtime-'));
    const releaseDir = path.join(runtimeRoot, 'releases', '20261204-000000-abc');
    const currentLink = path.join(runtimeRoot, 'current');
    const runtimeVenvPython = path.join(runtimeRoot, '.venv', 'bin', 'python');
    fs.mkdirSync(releaseDir, {recursive: true});
    fs.symlinkSync(releaseDir, currentLink);
    fs.mkdirSync(path.dirname(runtimeVenvPython), {recursive: true});
    fs.writeFileSync(runtimeVenvPython, '');
    try {
      assert.equal(resolvePythonCommand(currentLink, ''), runtimeVenvPython);
    } finally {
      fs.rmSync(runtimeRoot, {recursive: true, force: true});
    }
  });

  it('probes Windows Scripts/python.exe candidates and falls back to python when platform is win32', () => {
    const repo = fs.mkdtempSync(path.join(os.tmpdir(), 'ad-ide-python-win-'));
    const repoWinPython = path.join(repo, '.venv', 'Scripts', 'python.exe');
    fs.mkdirSync(path.dirname(repoWinPython), {recursive: true});
    fs.writeFileSync(repoWinPython, '');

    const runtimeRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'ad-ide-runtime-win-'));
    const currentDir = path.join(runtimeRoot, 'runtime', 'current');
    const siblingWinPython = path.resolve(currentDir, '..', '.venv', 'Scripts', 'python.exe');
    fs.mkdirSync(currentDir, {recursive: true});
    fs.mkdirSync(path.dirname(siblingWinPython), {recursive: true});
    fs.writeFileSync(siblingWinPython, '');

    const bare = fs.mkdtempSync(path.join(os.tmpdir(), 'ad-ide-python-win-bare-'));

    try {
      assert.equal(resolvePythonCommand(repo, '', 'win32'), repoWinPython);
      assert.equal(resolvePythonCommand(currentDir, '', 'win32'), siblingWinPython);
      assert.equal(resolvePythonCommand(bare, '', 'win32'), 'python');
    } finally {
      fs.rmSync(repo, {recursive: true, force: true});
      fs.rmSync(runtimeRoot, {recursive: true, force: true});
      fs.rmSync(bare, {recursive: true, force: true});
    }
  });
});

describe('PythonBridgeClient tilde expansion', () => {
  it('expands ~/ in repoPath and homeDir for cwd, PYTHONPATH, and --home', async () => {
    let capturedArgs: readonly string[] = [];
    let capturedOptions: BridgeSpawnOptions | undefined;
    const client = new PythonBridgeClient({
      repoPath: '~/.castrun/runtime/current',
      pythonPath: '~/custom/bin/python',
      homeDir: '~/.castrun-dev',
      spawnImpl: (_cmd, args, options: BridgeSpawnOptions) => {
        capturedArgs = args;
        capturedOptions = options;
        const proc = new FakeProcess();
        void readRequestLines(proc, 1).then((reqs) => {
          proc.stdout.write(`${JSON.stringify({id: reqs[0]?.id, ok: true, data: {active_count: 0}})}\n`);
        });
        return proc;
      },
    });
    try {
      await client.request('status_summary', {});
      const expectedRepo = path.join(os.homedir(), '.castrun/runtime/current');
      const expectedHome = path.join(os.homedir(), '.castrun-dev');
      assert.equal(capturedOptions?.cwd, expectedRepo);
      assert.ok(capturedOptions?.env.PYTHONPATH?.startsWith(expectedRepo));
      const homeFlagIdx = capturedArgs.indexOf('--home');
      assert.ok(homeFlagIdx >= 0);
      assert.equal(capturedArgs[homeFlagIdx + 1], expectedHome);
    } finally {
      await client.dispose();
    }
  });
});

describe('PythonBridgeClient release symlink recycling', () => {
  const linkType: fs.symlink.Type = process.platform === 'win32' ? 'junction' : 'dir';

  function switchSymlink(linkPath: string, targetPath: string): void {
    fs.rmSync(linkPath, {recursive: true, force: true});
    fs.symlinkSync(targetPath, linkPath, linkType);
  }

  it('recycles the child process without backoff when repoPath symlink switches to a new release', async () => {
    const runtimeRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'ad-ide-release-switch-'));
    const relA = path.join(runtimeRoot, 'releases', '20261228-153512-old');
    const relB = path.join(runtimeRoot, 'releases', '20261228-171509-new');
    const currentLink = path.join(runtimeRoot, 'current');
    fs.mkdirSync(relA, {recursive: true});
    fs.mkdirSync(relB, {recursive: true});
    fs.symlinkSync(relA, currentLink, linkType);

    const spawned: FakeProcess[] = [];
    const client = new PythonBridgeClient({
      repoPath: currentLink,
      pythonPath: VENV_PYTHON,
      spawnImpl: () => {
        const proc = new FakeProcess();
        const generation = spawned.length + 1;
        proc.pid = 50000 + generation;
        spawned.push(proc);
        proc.stdin.on('data', (chunk: Buffer | string) => {
          for (const line of chunk.toString().split('\n')) {
            if (!line.trim()) continue;
            const req = JSON.parse(line) as {id: number};
            proc.stdout.write(`${JSON.stringify({id: req.id, ok: true, data: {generation}})}\n`);
          }
        });
        return proc;
      },
    });

    try {
      const r1 = await client.request<{generation: number}>('status_summary', {});
      const r2 = await client.request<{generation: number}>('status_summary', {});
      assert.equal(r1.generation, 1);
      assert.equal(r2.generation, 1);
      assert.equal(spawned.length, 1);

      switchSymlink(currentLink, relB);
      const startedAt = Date.now();
      const r3 = await client.request<{generation: number}>('app_update_monitor_config', {
        patch: {retention: {auto_archive: true}},
      });
      const elapsedMs = Date.now() - startedAt;

      assert.equal(r3.generation, 2);
      assert.equal(spawned.length, 2);
      await until(() => spawned[0]?.exitCode === 0, 1000, 'retiring bridge did not exit cleanly');
      assert.ok(elapsedMs < 500, `expected immediate recycle without backoff, took ${elapsedMs}ms`);
    } finally {
      await client.dispose();
      fs.rmSync(runtimeRoot, {recursive: true, force: true});
    }
  });

  it('lets an in-flight request on the retiring bridge resolve while routing the next request to the new release', async () => {
    const runtimeRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'ad-ide-release-inflight-'));
    const relA = path.join(runtimeRoot, 'releases', '20261228-153512-old');
    const relB = path.join(runtimeRoot, 'releases', '20261228-171509-new');
    const currentLink = path.join(runtimeRoot, 'current');
    fs.mkdirSync(relA, {recursive: true});
    fs.mkdirSync(relB, {recursive: true});
    fs.symlinkSync(relA, currentLink, linkType);

    class DeferredExitFakeProcess extends FakeProcess {
      deferExitOnFinish = false;
      constructor(deferExitOnFinish: boolean) {
        super();
        this.deferExitOnFinish = deferExitOnFinish;
      }
    }

    const spawned: DeferredExitFakeProcess[] = [];
    let releaseFirstReply: (() => void) | null = null;
    const client = new PythonBridgeClient({
      repoPath: currentLink,
      pythonPath: VENV_PYTHON,
      spawnImpl: () => {
        const generation = spawned.length + 1;
        const proc = new DeferredExitFakeProcess(generation === 1);
        if (generation === 1) {
          proc.stdin.removeAllListeners('finish');
        }
        proc.pid = 60000 + generation;
        spawned.push(proc);
        proc.stdin.on('data', (chunk: Buffer | string) => {
          for (const line of chunk.toString().split('\n')) {
            if (!line.trim()) continue;
            const req = JSON.parse(line) as {id: number};
            if (generation === 1) {
              releaseFirstReply = () => {
                proc.stdout.write(`${JSON.stringify({id: req.id, ok: true, data: {generation: 1}})}\n`);
                proc.finish(0, null);
              };
            } else {
              proc.stdout.write(`${JSON.stringify({id: req.id, ok: true, data: {generation: 2}})}\n`);
            }
          }
        });
        return proc;
      },
    });

    try {
      const pendingOld = client.request<{generation: number}>('status_summary', {});
      await until(() => releaseFirstReply !== null, 1000, 'first request did not reach proc 1');

      switchSymlink(currentLink, relB);
      const nextNew = client.request<{generation: number}>('app_get_monitor_config', {});
      const resNew = await nextNew;
      assert.equal(resNew.generation, 2);
      assert.equal(spawned.length, 2);

      releaseFirstReply!();
      const resOld = await pendingOld;
      assert.equal(resOld.generation, 1);
      assert.equal(spawned[0]?.exitCode, 0);
    } finally {
      await client.dispose();
      fs.rmSync(runtimeRoot, {recursive: true, force: true});
    }
  });
});

describe('PythonBridgeClient timeout localization', () => {
  it('formats timeout errors using the active extension locale', async () => {
    for (const [locale, expected] of [
      ['zh-CN', '请求超时'],
      ['en', 'Request timed out'],
    ] as const) {
      setExtLocale(locale);
      const client = new PythonBridgeClient({
        repoPath: REPO_ROOT,
        pythonPath: VENV_PYTHON,
        requestTimeoutMs: 25,
        spawnImpl: () => new FakeProcess(),
      });
      try {
        await assert.rejects(() => client.request('status_summary', {}), {message: expected});
      } finally {
        await client.dispose();
      }
    }
    setExtLocale('zh-CN');
  });
});

describe('validateOpenFilePath', () => {
  beforeEach(() => {
    setExtLocale('zh-CN');
  });

  it('returns a friendly message for a missing file and does not throw', () => {
    const missing = path.join(os.tmpdir(), 'ad-ide-missing', 'gone.py');
    const result = validateOpenFilePath(missing);
    assert.equal(result.ok, false);
    assert.equal(result.message, `文件不存在（可能位于已清理的 worktree 中）: ${path.resolve(missing)}`);

    setExtLocale('en');
    const enResult = validateOpenFilePath(missing);
    assert.equal(enResult.ok, false);
    assert.equal(
      enResult.message,
      `File does not exist (it may have been in a cleaned-up worktree): ${path.resolve(missing)}`,
    );
  });

  it('accepts an existing file', () => {
    const file = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'ad-ide-file-')), 'keep.py');
    fs.writeFileSync(file, 'print(1)\n');
    try {
      assert.deepEqual(validateOpenFilePath(file), {ok: true, path: path.resolve(file)});
    } finally {
      fs.rmSync(path.dirname(file), {recursive: true, force: true});
    }
  });
});

describe('RunsDirectoryWatcher', () => {
  it('tolerates a missing runs directory, then debounces a file write and dispose stops it', async () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'ad-ide-watch-'));
    const runsDir = path.join(root, 'runs');
    let calls = 0;
    const watcher = new RunsDirectoryWatcher({
      runsDir,
      onChange: () => {
        calls += 1;
      },
      debounceMs: 40,
      probeMs: 30,
      activeRefreshMs: 60_000,
      idleRefreshMs: 60_000,
    });
    try {
      assert.equal(calls, 0);
      fs.mkdirSync(runsDir);
      await new Promise((resolve) => setTimeout(resolve, 80));
      const beforeWrite = calls;
      fs.writeFileSync(path.join(runsDir, 'marker.txt'), 'x');
      await until(() => calls > beforeWrite, 2000, 'watcher did not observe the file write');
      watcher.dispose();
      const frozen = calls;
      fs.writeFileSync(path.join(runsDir, 'marker.txt'), 'y');
      await new Promise((resolve) => setTimeout(resolve, 150));
      assert.equal(calls, frozen);
    } finally {
      watcher.dispose();
      fs.rmSync(root, {recursive: true, force: true});
    }
  });
});
