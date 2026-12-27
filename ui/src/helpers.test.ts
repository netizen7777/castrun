import {describe, it} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import esbuild from 'esbuild';
import {initUiI18n, setUiLocale} from './i18n/index.ts';
import enMessages from './i18n/locales/en.json' with {type: 'json'};
import zhCnMessages from './i18n/locales/zh-CN.json' with {type: 'json'};
import {normalizeMonitorConfig} from './monitor-config.ts';
import {
  canRollbackRun,
  canRollbackTask,
  collectRollbackableTasks,
  formatRollbackBanner,
  handoffButtonLabel,
  hasWorkspaceContext,
  isLocalAdminLocation,
  mergeActiveResourceLocks,
  parseActiveResourceLocks,
  parseControlState,
  parsePauseWritesResult,
  parsePauseWritesState,
  parseReplyTaskResult,
  parseRollbackRunResult,
  parseTaskQuestion,
  parseWorkspaceContext,
  resolveVsCodeTheme,
  workspaceContextFromInput,
} from './bridge.ts';
import {createAdminHttpBridge} from './bridge-mcp.ts';
import {
  buildTaskMetaDescriptors,
  countChangedFiles,
  detectHost,
  doesRunMatchWorkspace,
  esc,
  filterRunsByScope,
  formatRoleBadgeLabel,
  formatStepPreview,
  isLogSectionExpanded,
  isTaskMetaItemExpanded,
  originLabel,
  renderDiffHtml,
  renderRoleBadgeHtml,
  renderTaskChipHtml,
  svgIcon,
  type IconName,
} from './helpers.ts';

initUiI18n('zh-CN');

describe('resolveVsCodeTheme', () => {
  it('maps vscode light and high-contrast-light class names to light', () => {
    assert.equal(resolveVsCodeTheme('vscode-light'), 'light');
    assert.equal(resolveVsCodeTheme('foo vscode-high-contrast-light bar'), 'light');
  });

  it('maps dark, high-contrast, and empty class names to dark', () => {
    assert.equal(resolveVsCodeTheme('vscode-dark'), 'dark');
    assert.equal(resolveVsCodeTheme('vscode-high-contrast'), 'dark');
    assert.equal(resolveVsCodeTheme(''), 'dark');
  });
});

describe('handoffButtonLabel', () => {
  it('returns the acceptance button label for each handoff mode', () => {
    assert.equal(handoffButtonLabel('new-session'), '新建验收会话');
    assert.equal(handoffButtonLabel('copy'), '复制验收指令');
    assert.equal(handoffButtonLabel('none'), null);
  });
});

describe('detectHost', () => {
  it('identifies Antigravity desktop and IDE case-insensitively with safe fallback', () => {
    assert.equal(
      detectHost('Mozilla/5.0 Antigravity/2.35.2 Chrome/152.0 Electron/44.9.1'),
      'antigravity',
    );
    assert.equal(
      detectHost('Mozilla/5.0 AntigravityIDE/1.107.0 Chrome/142.0 Electron/39.2.3'),
      'ide',
    );
    assert.equal(detectHost('antigravityide/1.0'), 'ide');
    assert.equal(detectHost(''), 'antigravity');
    assert.equal(detectHost(null), 'antigravity');
    assert.equal(detectHost(undefined), 'antigravity');
  });
});

describe('esc & formatStepPreview', () => {
  it('escapes HTML special characters', () => {
    assert.equal(esc('<script>"a"&b'), '&lt;script&gt;&quot;a&quot;&amp;b');
  });

  it('normalizes whitespace and truncates preview cleanly', () => {
    assert.equal(formatStepPreview('  line1\r\n  line2  '), 'line1 line2');
    assert.equal(formatStepPreview('abcdefghij', 6), 'abcde…');
    assert.equal(formatStepPreview(null), '');
  });
});

describe('renderDiffHtml', () => {
  it('distinguishes file headers (---/+++) from add/del lines and escapes XSS', () => {
    const patch = [
      'diff --git a/src/a.ts b/src/a.ts',
      'index 111..222 100644',
      '--- a/src/a.ts',
      '+++ b/src/a.ts',
      '@@ -1,3 +1,3 @@ export function x()',
      ' const keep = true;',
      '-const old = "<script>alert(1)</script>";',
      '+const next = "ok & safe";',
    ].join('\r\n');

    const html = renderDiffHtml(patch);
    assert.match(html, /class="diff-line diff-file"[^>]*>diff --git a\/src\/a\.ts b\/src\/a\.ts/);
    assert.match(html, /class="diff-line diff-file"[^>]*>--- a\/src\/a\.ts/);
    assert.match(html, /class="diff-line diff-file"[^>]*>\+\+\+ b\/src\/a\.ts/);
    assert.match(html, /class="diff-line diff-hunk"[^>]*>@@ -1,3 \+1,3 @@/);
    assert.match(html, /class="diff-line diff-ctx"[^>]*> const keep = true;/);
    assert.match(html, /class="diff-line diff-del"[^>]*>-const old = &quot;&lt;script&gt;alert\(1\)&lt;\/script&gt;&quot;;/);
    assert.match(html, /class="diff-line diff-add"[^>]*>\+const next = &quot;ok &amp; safe&quot;;/);
    assert.doesNotMatch(html, /<script>/);
    assert.doesNotMatch(html, /\r/);
  });
});

describe('isLogSectionExpanded & countChangedFiles & svgIcon', () => {
  it('expands stderr by default and collapses runner/prompt unless overridden', () => {
    const overrides = new Map<string, boolean>([
      ['stderr:stderr.log', false],
      ['runner', true],
    ]);
    assert.equal(isLogSectionExpanded('stderr:stderr.worker.log', new Map()), true);
    assert.equal(isLogSectionExpanded('stderr:stderr.log', overrides), false);
    assert.equal(isLogSectionExpanded('runner', new Map()), false);
    assert.equal(isLogSectionExpanded('runner', overrides), true);
    assert.equal(isLogSectionExpanded('prompt', new Map()), false);
  });

  it('counts changed files across repos', () => {
    assert.equal(countChangedFiles({a: ['1.ts', '2.ts'], b: ['3.ts']}), 3);
    assert.equal(countChangedFiles(null), 0);
  });

  it('renders inline svg icon with optional className', () => {
    const icon = svgIcon('refresh', 'spin');
    assert.match(icon, /^<svg\b[^>]*class="ad-icon spin"/);
    assert.match(icon, /<\/svg>$/);
  });

  it('renders newly added action and view-mode svg icons with non-empty paths', () => {
    const newIcons: IconName[] = ['copy', 'code', 'eye', 'columns', 'rows', 'external'];
    for (const name of newIcons) {
      const html = svgIcon(name);
      assert.match(html, /^<svg\b[^>]*viewBox="0 0 16 16"[^>]*>/);
      assert.doesNotMatch(html, /undefined/);
      assert.match(html, /<(path|rect|circle)\b/);
    }
  });
});

function readCssRuleBody(css: string, selector: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const re = new RegExp(`(^|\\n)${escaped}\\s*\\{([^}]*)\\}`);
  const match = re.exec(css);
  assert.ok(match, `Expected CSS rule for ${selector}`);
  return match[2];
}

describe('renderTaskChipHtml & task-chip layout CSS', () => {
  it('separates worker/model meta from duration, sets full tooltip, and escapes HTML', () => {
    const html = renderTaskChipHtml(
      {
        task_id: 'admin-app-loading-redesign',
        worker: 'antigravity',
        model: 'gemini-pro',
        elapsed_seconds: 292.03,
      },
      {
        active: true,
        statusHtml: '<span class="status-inline">completed</span>',
      },
    );

    assert.match(html, /class="task-chip active"/);
    assert.match(html, /data-task-id="admin-app-loading-redesign"/);
    assert.match(html, /title="admin-app-loading-redesign \(antigravity · gemini-pro · 292\.03s\)"/);
    assert.match(html, /<div class="task-chip-top">\s*<span class="task-chip-id">admin-app-loading-redesign<\/span>\s*<span class="status-inline">completed<\/span>\s*<\/div>/);
    assert.match(html, /<div class="task-chip-sub">\s*<span class="task-chip-meta">antigravity · gemini-pro<\/span>\s*<span class="task-chip-dur">292\.03s<\/span>\s*<\/div>/);

    const inactiveHtml = renderTaskChipHtml(
      {
        task_id: 't<1>',
        worker: 'codex',
        model: 'gpt-"5"',
        elapsed_seconds: null,
      },
      {
        active: false,
        statusHtml: '<span class="status-inline">pending</span>',
      },
    );
    assert.doesNotMatch(inactiveHtml, /class="task-chip active"/);
    assert.match(inactiveHtml, /class="task-chip"/);
    assert.match(inactiveHtml, /<span class="task-chip-id">t&lt;1&gt;<\/span>/);
    assert.match(inactiveHtml, /<span class="task-chip-meta">codex · gpt-&quot;5&quot;<\/span>/);
    assert.match(inactiveHtml, /<span class="task-chip-dur">-<\/span>/);
  });

  it('prevents task-chip overflow, wrap, duration truncation, and double border in styles.css', () => {
    const stylesPath = path.resolve(path.dirname(fileURLToPath(import.meta.url)), 'styles.css');
    const css = fs.readFileSync(stylesPath, 'utf8');

    const chipRule = readCssRuleBody(css, '.task-chip');
    assert.doesNotMatch(chipRule, /(^|[^-])height\s*:/);
    assert.match(chipRule, /min-height\s*:\s*44px/);
    assert.match(chipRule, /overflow\s*:\s*hidden/);

    const ideChipRule = readCssRuleBody(css, '[data-host="ide"] .task-chip');
    assert.doesNotMatch(ideChipRule, /(^|[^-])height\s*:/);
    assert.match(ideChipRule, /min-height\s*:\s*40px/);

    const activeChipRule = readCssRuleBody(css, '.task-chip.active');
    assert.match(activeChipRule, /border-color\s*:\s*var\(--ad-accent\)/);
    assert.doesNotMatch(activeChipRule, /box-shadow\s*:\s*inset 0 0 0 1px var\(--ad-accent\)/);

    const metaRule = readCssRuleBody(css, '.task-chip-meta');
    assert.match(metaRule, /white-space\s*:\s*nowrap/);
    assert.match(metaRule, /overflow\s*:\s*hidden/);
    assert.match(metaRule, /text-overflow\s*:\s*ellipsis/);
    assert.match(metaRule, /min-width\s*:\s*0/);

    const durRule = readCssRuleBody(css, '.task-chip-dur');
    assert.match(durRule, /flex-shrink\s*:\s*0/);

    const statusRule = readCssRuleBody(css, '.status-inline');
    assert.match(statusRule, /flex-shrink\s*:\s*0/);
  });
});

describe('workspaceContext parsing & scope filtering', () => {
  it('parses camelCase and snake_case workspace context payloads', () => {
    const fromIde = parseWorkspaceContext({
      workspaceFile: '/Users/demo/sample-ws.code-workspace',
      workspaceFolders: ['/Users/demo/fe', '/Users/demo/be'],
      label: 'sample-ws',
    });
    assert.deepEqual(fromIde, {
      workspaceFile: '/Users/demo/sample-ws.code-workspace',
      workspaceFolders: ['/Users/demo/fe', '/Users/demo/be'],
      label: 'sample-ws',
      matchedProjectKeys: [],
      matchedPaths: [],
    });
    assert.equal(hasWorkspaceContext(fromIde), true);

    const fromMcp = parseWorkspaceContext({
      workspace_file: null,
      workspace_folders: ['/Users/demo/fe'],
      workspace_label: 'fe',
      matched_project_keys: ['ws:sample-ws'],
      matched_paths: ['/Users/demo/fe'],
    });
    assert.deepEqual(fromMcp, {
      workspaceFile: null,
      workspaceFolders: ['/Users/demo/fe'],
      label: 'fe',
      matchedProjectKeys: ['ws:sample-ws'],
      matchedPaths: ['/Users/demo/fe'],
    });

    assert.equal(hasWorkspaceContext(parseWorkspaceContext({workspace_file: null, workspace_folders: []})), false);
  });

  it('builds workspace context from open_monitor toolInput.workspace', () => {
    const aliasCtx = workspaceContextFromInput('sample-ws');
    assert.equal(aliasCtx?.workspaceFile, 'sample-ws');
    assert.deepEqual(aliasCtx?.matchedProjectKeys, ['ws:sample-ws']);
    assert.equal(aliasCtx?.label, 'sample-ws');

    const fileCtx = workspaceContextFromInput('/tmp/ws/demo.code-workspace');
    assert.equal(fileCtx?.workspaceFile, '/tmp/ws/demo.code-workspace');
    assert.equal(fileCtx?.label, 'demo');

    const dirCtx = workspaceContextFromInput('/tmp/ws/repo');
    assert.deepEqual(dirCtx?.workspaceFolders, ['/tmp/ws/repo']);
    assert.equal(dirCtx?.label, 'repo');

    assert.equal(workspaceContextFromInput('  '), null);
  });

  it('matches runs by matchedProjectKeys, paths, and handles workspace/all/project filtering', () => {
    const ctx = parseWorkspaceContext({
      workspaceFile: '/ws/sample-ws.code-workspace',
      workspaceFolders: ['/ws/fe'],
      workspace_label: 'sample-ws',
      matched_project_keys: ['ws:sample-ws'],
      matched_paths: ['/ws/sample-ws.code-workspace', '/ws/fe'],
    });
    const runs = [
      {run_id: 'r1', project_key: 'ws:sample-ws', project_label: 'sample-ws', project_path: '/ws/sample-ws.code-workspace'},
      {run_id: 'r2', project_key: '/ws/fe/sub', project_label: 'sub', project_path: '/ws/fe/sub'},
      {run_id: 'r3', project_key: '/other/proj', project_label: 'other', project_path: '/other/proj'},
    ];

    assert.equal(doesRunMatchWorkspace(runs[0], ctx), true);
    assert.equal(doesRunMatchWorkspace(runs[1], ctx), true);
    assert.equal(doesRunMatchWorkspace(runs[2], ctx), false);

    const wsView = filterRunsByScope(runs, {workspaceContext: ctx, scopeMode: 'workspace'});
    assert.equal(wsView.hasWorkspace, true);
    assert.equal(wsView.workspaceCount, 2);
    assert.equal(wsView.totalCount, 3);
    assert.deepEqual(wsView.visibleRuns.map((r) => r.run_id), ['r1', 'r2']);

    const allView = filterRunsByScope(runs, {workspaceContext: ctx, scopeMode: 'all'});
    assert.deepEqual(allView.visibleRuns.map((r) => r.run_id), ['r1', 'r2', 'r3']);

    const projView = filterRunsByScope(runs, {
      workspaceContext: null,
      scopeMode: 'workspace',
      projectFilter: '/other/proj',
    });
    assert.equal(projView.hasWorkspace, false);
    assert.deepEqual(projView.visibleRuns.map((r) => r.run_id), ['r3']);
  });
});

describe('role badge rendering', () => {
  it('resolves role_label or built-in role fallback and renders badge in task chips', () => {
    assert.equal(formatRoleBadgeLabel('builder', null), '一线搬砖侠');
    assert.equal(formatRoleBadgeLabel('qa', '自定义测开'), '自定义测开');
    assert.equal(formatRoleBadgeLabel(null, null), null);

    const badge = renderRoleBadgeHtml('chief', null);
    assert.match(badge, /class="role-badge role-chief"/);
    assert.match(badge, />救火大队长<\/span>/);

    const chipHtml = renderTaskChipHtml(
      {
        task_id: 't1',
        worker: 'antigravity',
        model: 'gemini-pro',
        elapsed_seconds: 12.5,
        role: 'builder',
        role_label: '一线搬砖侠',
      },
      {
        active: false,
        statusHtml: '<span class="status-inline">completed</span>',
      },
    );
    assert.match(chipHtml, /class="role-badge role-builder"/);
    assert.match(chipHtml, />一线搬砖侠<\/span>/);
    assert.match(chipHtml, /title="t1 \(一线搬砖侠 · antigravity · gemini-pro · 12\.5s\)"/);
  });
});

describe('originLabel', () => {
  it('maps built-in client origins and passes custom origin names through', () => {
    assert.equal(originLabel('antigravity'), 'Antigravity');
    assert.equal(originLabel('cursor'), 'Cursor');
    assert.equal(originLabel('codebuddy'), 'CodeBuddy');
    assert.equal(originLabel('unknown'), '未识别客户端');
    assert.equal(originLabel('custom-brain'), 'custom-brain');
  });
});

describe('appearance.language normalization', () => {
  it('defaults to auto and accepts auto, zh-CN, and en only', () => {
    assert.equal(normalizeMonitorConfig({}).appearance.language, 'auto');
    assert.equal(normalizeMonitorConfig({appearance: {language: 'zh-CN'}}).appearance.language, 'zh-CN');
    assert.equal(normalizeMonitorConfig({appearance: {language: 'en'}}).appearance.language, 'en');
    assert.equal(normalizeMonitorConfig({appearance: {language: 'fr'}}).appearance.language, 'auto');
  });
});

describe('local admin detection & control state helpers', () => {
  it('detects loopback http admin_server URLs and rejects non-local/non-http origins', () => {
    assert.equal(isLocalAdminLocation({protocol: 'http:', hostname: '127.0.0.1'}), true);
    assert.equal(isLocalAdminLocation({protocol: 'http:', hostname: 'localhost'}), true);
    assert.equal(isLocalAdminLocation({protocol: 'http:', hostname: '::1'}), true);
    assert.equal(isLocalAdminLocation({protocol: 'http:', hostname: '[::1]'}), true);
    assert.equal(isLocalAdminLocation({protocol: 'https:', hostname: '127.0.0.1'}), false);
    assert.equal(isLocalAdminLocation({protocol: 'http:', hostname: 'example.com'}), false);
    assert.equal(isLocalAdminLocation({protocol: 'about:', hostname: ''}), false);
    assert.equal(isLocalAdminLocation({protocol: 'vscode-webview:', hostname: '127.0.0.1'}), false);
    assert.equal(isLocalAdminLocation(null), false);
  });

  it('parses pause_writes, active_locks/resource_locks, and csrf_token safely', () => {
    assert.deepEqual(parsePauseWritesState(null), {
      paused: false,
      reason: '',
      updated_at: null,
    });
    assert.deepEqual(
      parsePauseWritesState({
        paused: true,
        reason: '  急停维护  ',
        updated_at: '2026-12-17T10:00:00Z',
      }),
      {
        paused: true,
        reason: '急停维护',
        updated_at: '2026-12-17T10:00:00Z',
      },
    );

    const parsed = parseControlState({
      pause_writes: {paused: true, reason: 'manual', updated_at: null},
      resource_locks: [
        {lock: 'db-migration', run_id: 'r1', task_id: 't2', worker: 'antigravity'},
        {lock: '   ', run_id: 'r1', task_id: 't3'},
        null,
      ],
      csrf_token: 'tok-123',
    });
    assert.equal(parsed.supported, true);
    assert.equal(parsed.pause_writes.paused, true);
    assert.equal(parsed.pause_writes.reason, 'manual');
    assert.equal(parsed.csrf_token, 'tok-123');
    assert.deepEqual(parsed.active_locks, [
      {
        lock: 'db-migration',
        run_id: 'r1',
        run_name: undefined,
        task_id: 't2',
        worker: 'antigravity',
        model: undefined,
        started_at: null,
      },
    ]);

    assert.deepEqual(parseActiveResourceLocks('invalid'), []);

    const pauseRes = parsePauseWritesResult({
      ok: true,
      pause_writes: {paused: false, reason: '', updated_at: '2026-12-17T10:05:00Z'},
    });
    assert.equal(pauseRes.ok, true);
    assert.equal(pauseRes.pause_writes.paused, false);
    assert.equal(pauseRes.pause_writes.updated_at, '2026-12-17T10:05:00Z');
  });

  it('merges global active locks or falls back to run detail active_resource_locks', () => {
    const global = parseActiveResourceLocks([{lock: 'repo:fe', run_id: 'r1', task_id: 't1'}]);
    assert.equal(mergeActiveResourceLocks(global, {run_id: 'r2', active_resource_locks: ['other']}).length, 1);
    assert.equal(mergeActiveResourceLocks(global, null)[0].lock, 'repo:fe');

    const fallback = mergeActiveResourceLocks([], {
      run_id: 'r2',
      run_name: 'demo',
      active_resource_locks: ['  pnpm-build  ', ''],
    });
    assert.deepEqual(fallback, [
      {
        lock: 'pnpm-build',
        run_id: 'r2',
        run_name: 'demo',
        task_id: '',
      },
    ]);
  });
});

describe('checkpoint rollback helpers', () => {
  it('checks rollback eligibility for tasks and runs', () => {
    const ckptTask = {
      task_id: 't1',
      status: 'completed',
      checkpoints: [{repo: 'app', was_dirty: true}],
      rolled_back: false,
    };
    const alreadyRolledBack = {
      task_id: 't2',
      status: 'completed',
      checkpoints: [{repo: 'app', was_dirty: false}],
      rolled_back: true,
    };
    const runningTask = {
      task_id: 't3',
      status: 'running',
      checkpoints: [{repo: 'app', was_dirty: false}],
      rolled_back: false,
    };
    const noCkptTask = {
      task_id: 't4',
      status: 'completed',
      checkpoints: [],
      rolled_back: false,
    };

    assert.equal(canRollbackTask(ckptTask), true);
    assert.equal(canRollbackTask(alreadyRolledBack), false);
    assert.equal(canRollbackTask(runningTask), false);
    assert.equal(canRollbackTask(noCkptTask), false);
    assert.equal(canRollbackTask(null), false);

    assert.equal(
      canRollbackRun({run_id: 'r1', status: 'running', tasks: [ckptTask]}),
      false,
    );
    assert.equal(
      canRollbackRun({run_id: 'r1', status: 'completed_with_errors', tasks: [alreadyRolledBack, noCkptTask]}),
      false,
    );
    assert.equal(
      canRollbackRun({run_id: 'r1', status: 'failed', tasks: [ckptTask, alreadyRolledBack]}),
      true,
    );
    assert.deepEqual(
      collectRollbackableTasks({run_id: 'r1', status: 'completed', tasks: [ckptTask, alreadyRolledBack, noCkptTask]})
        .map((t) => t.task_id),
      ['t1'],
    );
  });

  it('parses rollback report and formats user-facing banner messages', () => {
    const okReport = parseRollbackRunResult({
      run_id: 'r1',
      ok: true,
      rolled_back_count: 1,
      results: [{task_id: 't1', repo: 'castrun', restored: true}],
      errors: [],
    });
    const okBanner = formatRollbackBanner(okReport);
    assert.equal(okBanner.tone, 'ok');
    assert.match(okBanner.message, /已回滚 1 个仓库快照/);
    assert.match(okBanner.message, /t1\/castrun/);
    assert.match(okBanner.message, /pre-rollback/);

    const errReport = parseRollbackRunResult({
      run_id: 'r1',
      ok: false,
      rolled_back_count: 0,
      results: [{task_id: 't1', repo: 'app', restored: false, error: 'sha mismatch'}],
      errors: ['t1/app: sha mismatch'],
    });
    const errBanner = formatRollbackBanner(errReport);
    assert.equal(errBanner.tone, 'bad');
    assert.match(errBanner.message, /回滚失败：t1\/app: sha mismatch/);
  });
});

describe('office app sync helpers', () => {
  let cachedHelpersPromise: Promise<{
    isGlobalOtherRunTaskVisible: (status: string | null | undefined) => boolean;
    resolveOfficeProjectPaths: (opts: {
      detailProjectPath?: string | null;
      selectedRunId?: string;
      runs: readonly {run_id: string; project_path?: string}[];
      workspaceContext?: ReturnType<typeof parseWorkspaceContext>;
    }) => string[];
    shouldPollExternalSessionsState: (opts: {
      autoRefresh: boolean;
      officeShowExternal: boolean;
      officeOpen: boolean;
    }) => boolean;
  }> | null = null;

  function loadAppPureHelpers() {
    if (!cachedHelpersPromise) {
      const srcDir = path.dirname(fileURLToPath(import.meta.url));
      cachedHelpersPromise = esbuild
        .build({
          stdin: {
            contents: `export {
              isGlobalOtherRunTaskVisible,
              resolveOfficeProjectPaths,
              shouldPollExternalSessionsState,
            } from './app.ts';`,
            resolveDir: srcDir,
            loader: 'ts',
          },
          bundle: true,
          write: false,
          format: 'esm',
          loader: {'.png': 'text'},
          treeShaking: true,
          logLevel: 'silent',
        })
        .then((built) => {
          const code = built.outputFiles[0].text;
          const url = `data:text/javascript;base64,${Buffer.from(code, 'utf8').toString('base64')}`;
          return import(url);
        });
    }
    return cachedHelpersPromise;
  }

  it('filters terminal statuses out of global other-run tasks while keeping active, queued, and failed tasks', async () => {
    const {isGlobalOtherRunTaskVisible} = await loadAppPureHelpers();
    for (const visible of [
      'running',
      'in_progress',
      'started',
      'active',
      'queued',
      'pending',
      'waiting',
      'failed',
      'error',
      'timeout',
      'RUNNING',
    ]) {
      assert.equal(isGlobalOtherRunTaskVisible(visible), true, `expected ${visible} to stay visible`);
    }
    for (const hidden of [
      'completed',
      'done',
      'succeeded',
      'success',
      'ok',
      'skipped',
      'cancelled',
      'canceled',
      'aborted',
      '',
      null,
      undefined,
    ]) {
      assert.equal(isGlobalOtherRunTaskVisible(hidden), false, `expected ${String(hidden)} to be filtered`);
    }
  });

  it('falls back to selected run project_path when run detail is not loaded yet', async () => {
    const {resolveOfficeProjectPaths} = await loadAppPureHelpers();
    const runs = [
      {run_id: 'r1', project_path: '/work/alpha'},
      {run_id: 'r2', project_path: '/work/beta'},
    ];
    const ws = parseWorkspaceContext({
      workspaceFolders: ['/work/beta', '/work/shared'],
      matched_paths: ['/work/matched'],
    });
    assert.deepEqual(
      resolveOfficeProjectPaths({
        detailProjectPath: null,
        selectedRunId: 'r2',
        runs,
        workspaceContext: ws,
      }),
      ['/work/beta', '/work/matched', '/work/shared'],
    );
    assert.deepEqual(
      resolveOfficeProjectPaths({
        detailProjectPath: '/work/detail-override',
        selectedRunId: 'r2',
        runs,
        workspaceContext: null,
      }),
      ['/work/detail-override'],
    );
  });

  it('gates external sessions polling on autoRefresh, officeShowExternal, and officeOpen', async () => {
    const {shouldPollExternalSessionsState} = await loadAppPureHelpers();
    assert.equal(
      shouldPollExternalSessionsState({autoRefresh: true, officeShowExternal: true, officeOpen: true}),
      true,
    );
    assert.equal(
      shouldPollExternalSessionsState({autoRefresh: false, officeShowExternal: true, officeOpen: true}),
      false,
    );
    assert.equal(
      shouldPollExternalSessionsState({autoRefresh: true, officeShowExternal: false, officeOpen: true}),
      false,
    );
    assert.equal(
      shouldPollExternalSessionsState({autoRefresh: true, officeShowExternal: true, officeOpen: false}),
      false,
    );
  });

  it('keeps cross-workspace focus, single-reset run sync, and independent external session refresh in app.ts', () => {
    const appPath = path.resolve(path.dirname(fileURLToPath(import.meta.url)), 'app.ts');
    const src = fs.readFileSync(appPath, 'utf8');
    assert.match(src, /function focusOfficeTask[\s\S]*?selectRun\(runId,\s*\{fromFocus:\s*true\}\)/);
    assert.match(src, /function focusOfficeTask[\s\S]*?selectTaskInCurrentRun\(taskId\)/);
    assert.match(src, /function selectTaskInCurrentRun[\s\S]*?state\.artifacts = null;[\s\S]*?state\.artifactsKey = '';/);
    assert.doesNotMatch(src, /pending:\$\{runId\}/);
    assert.match(src, /async function refreshExternalSessionsOnly\(/);
    assert.match(src, /EXTERNAL_SESSIONS_POLL_MS\s*=\s*6000/);
  });
});

describe('task meta descriptors & expansion helpers', () => {
  it('returns an empty list for tasks without metadata or alerts', () => {
    assert.deepEqual(buildTaskMetaDescriptors(null), []);
    assert.deepEqual(
      buildTaskMetaDescriptors({
        error: null,
        read_repo_violations: {},
        verify_exit_code: null,
        out_of_bounds_files: {},
        rolled_back: false,
        checkpoints: [],
        fallback_from: null,
      }),
      [],
    );
  });

  it('keeps normal-state items collapsed by default', () => {
    const items = buildTaskMetaDescriptors({
      verify_exit_code: 0,
      verify_cmd: 'pnpm test',
      checkpoints: [{repo: 'castrun', was_dirty: true}],
      fallback_from: 'codex/gpt-5',
    });

    assert.deepEqual(
      items.map((i) => ({key: i.key, tone: i.tone, defaultOpen: i.defaultOpen, label: i.label})),
      [
        {key: 'verify', tone: 'ok', defaultOpen: false, label: '验收通过'},
        {
          key: 'checkpoint',
          tone: 'info',
          defaultOpen: false,
          label: '快照: castrun (含未提交改动)',
        },
        {key: 'fallback', tone: 'warn', defaultOpen: false, label: '容灾切换'},
      ],
    );

    const rolledBack = buildTaskMetaDescriptors({
      rolled_back: true,
      checkpoints: [{repo: 'castrun', was_dirty: false}],
    });
    assert.deepEqual(
      rolledBack.map((i) => ({key: i.key, tone: i.tone, defaultOpen: i.defaultOpen, label: i.label})),
      [{key: 'checkpoint', tone: 'ok', defaultOpen: false, label: '已回滚'}],
    );
  });

  it('auto-expands alert items and orders them by severity priority', () => {
    const items = buildTaskMetaDescriptors({
      fallback_from: 'cursor/auto',
      checkpoints: [{repo: 'app', was_dirty: false}],
      out_of_bounds_files: {app: ['README.md']},
      verify_exit_code: 2,
      verify_cmd: 'pnpm run build',
      read_repo_violations: {readonly: ['src/a.ts']},
      error: 'boom',
    });

    assert.deepEqual(
      items.map((i) => ({key: i.key, tone: i.tone, defaultOpen: i.defaultOpen, label: i.label})),
      [
        {key: 'error', tone: 'err', defaultOpen: true, label: '错误'},
        {key: 'read_repo_violations', tone: 'err', defaultOpen: true, label: '只读仓库违规'},
        {key: 'verify', tone: 'err', defaultOpen: true, label: '验收失败 (exit=2)'},
        {key: 'out_of_bounds', tone: 'warn', defaultOpen: true, label: '越界改动'},
        {key: 'checkpoint', tone: 'info', defaultOpen: false, label: '快照: app'},
        {key: 'fallback', tone: 'warn', defaultOpen: false, label: '容灾切换'},
      ],
    );
  });

  it('supports independent multi-open overrides and forceOpen for rollback confirmation', () => {
    const ckpt = {key: 'checkpoint' as const, tone: 'info' as const, defaultOpen: false, label: '快照: app'};
    const verifyOk = {key: 'verify' as const, tone: 'ok' as const, defaultOpen: false, label: '验收通过'};
    const errItem = {key: 'error' as const, tone: 'err' as const, defaultOpen: true, label: '错误'};

    const overrides = new Map<string, boolean>([
      ['r1:t1:checkpoint', true],
      ['r1:t1:verify', true],
      ['r1:t1:error', false],
    ]);

    assert.equal(isTaskMetaItemExpanded(ckpt, new Map(), 'r1:t1:checkpoint'), false);
    assert.equal(isTaskMetaItemExpanded(errItem, new Map(), 'r1:t1:error'), true);
    assert.equal(isTaskMetaItemExpanded(ckpt, overrides, 'r1:t1:checkpoint'), true);
    assert.equal(isTaskMetaItemExpanded(verifyOk, overrides, 'r1:t1:verify'), true);
    assert.equal(isTaskMetaItemExpanded(errItem, overrides, 'r1:t1:error'), false);

    const collapsedOverrides = new Map<string, boolean>([['r1:t1:checkpoint', false]]);
    assert.equal(isTaskMetaItemExpanded(ckpt, collapsedOverrides, 'r1:t1:checkpoint', false), false);
    assert.equal(isTaskMetaItemExpanded(ckpt, collapsedOverrides, 'r1:t1:checkpoint', true), true);
  });

  it('mounts #task-meta-slot outside tabs with scroll constraint and copy-store ordering', () => {
    const uiSrcDir = path.dirname(fileURLToPath(import.meta.url));
    const appSrc = fs.readFileSync(path.resolve(uiSrcDir, 'app.ts'), 'utf8');
    const css = fs.readFileSync(path.resolve(uiSrcDir, 'styles.css'), 'utf8');

    assert.doesNotMatch(appSrc, /tab-alerts-slot/);
    assert.doesNotMatch(appSrc, /function renderAlerts\(/);
    assert.match(
      appSrc,
      /id="task-strip-slot"[\s\S]*?id="task-meta-slot"[\s\S]*?id="tabs-slot"/,
    );
    const renderBody = appSrc.slice(appSrc.indexOf('function render(): void'));
    const clearIdx = renderBody.indexOf('clearCopyStore()');
    const metaIdx = renderBody.indexOf('renderTaskMeta(det, selectedTask)');
    const tabIdx = renderBody.indexOf('renderTabContent(det, selectedTask, diffFiles)');
    assert.ok(clearIdx > 0 && metaIdx > clearIdx && tabIdx > metaIdx);

    const detailsRule = readCssRuleBody(css, '.task-meta-details');
    assert.match(detailsRule, /max-height\s*:\s*220px/);
    assert.match(detailsRule, /overflow-y\s*:\s*auto/);
  });
});

describe('helpers i18n localization (en)', () => {
  it('renders English origin labels, built-in roles, and task meta descriptors under en locale', () => {
    setUiLocale('en');
    try {
      assert.equal(originLabel('unknown'), 'Unknown Client');
      assert.equal(originLabel('cursor'), 'Cursor');

      assert.equal(formatRoleBadgeLabel('scout', null), 'Scout');
      assert.equal(formatRoleBadgeLabel('planner', '技术架构师'), 'Architect');
      assert.equal(formatRoleBadgeLabel('builder', '一线搬砖侠'), 'Builder');
      assert.equal(formatRoleBadgeLabel('qa', '找茬测开'), 'QA');
      assert.equal(formatRoleBadgeLabel('chief', null), 'Chief');
      assert.equal(formatRoleBadgeLabel('reviewer', '终审主程'), 'Reviewer');
      assert.equal(formatRoleBadgeLabel('qa', '自定义测开'), '自定义测开');

      const badge = renderRoleBadgeHtml('builder', '一线搬砖侠');
      assert.match(badge, /title="Role: Builder \(builder\)"/);
      assert.match(badge, />Builder<\/span>/);

      const chipHtml = renderTaskChipHtml(
        {
          task_id: 't-en',
          worker: 'antigravity',
          model: 'gemini-pro',
          elapsed_seconds: 8,
          role: 'planner',
          role_label: '技术架构师',
        },
        {
          active: false,
          statusHtml: '<span class="status-inline">running</span>',
        },
      );
      assert.match(chipHtml, />Architect<\/span>/);
      assert.match(chipHtml, /title="t-en \(Architect · antigravity · gemini-pro · 8s\)"/);

      const alertItems = buildTaskMetaDescriptors({
        error: 'boom',
        read_repo_violations: {readonly: ['a.ts']},
        verify_exit_code: 1,
        verify_cmd: '',
        out_of_bounds_files: {app: ['x.ts']},
        checkpoints: [
          {repo: 'app', was_dirty: true},
          {repo: 'docs', was_dirty: false},
        ],
        fallback_from: 'codex/gpt-5',
      });
      assert.deepEqual(
        alertItems.map((item) => ({key: item.key, label: item.label, title: item.title})),
        [
          {key: 'error', label: 'Error', title: 'boom'},
          {key: 'read_repo_violations', label: 'Read-only Repo Violation', title: undefined},
          {key: 'verify', label: 'Verification Failed (exit=1)', title: 'Verification exit=1'},
          {key: 'out_of_bounds', label: 'Out-of-bounds Edits', title: undefined},
          {
            key: 'checkpoint',
            label: 'Checkpoint: app (dirty), docs',
            title: 'Checkpoint snapshot: app (dirty), docs',
          },
          {key: 'fallback', label: 'Fallback', title: 'Model/Worker fallback from codex/gpt-5'},
        ],
      );

      const okItems = buildTaskMetaDescriptors({
        verify_exit_code: 0,
        verify_cmd: 'pnpm test',
        rolled_back: true,
      });
      assert.deepEqual(
        okItems.map((item) => ({key: item.key, label: item.label, title: item.title})),
        [
          {key: 'verify', label: 'Verification Passed', title: 'pnpm test (exit=0)'},
          {
            key: 'checkpoint',
            label: 'Rolled Back',
            title: 'Task rolled back to pre-run Checkpoint (pre-rollback snapshot preserved)',
          },
        ],
      );
    } finally {
      setUiLocale('zh-CN');
    }
  });
});

describe('needs_input bridge contracts & i18n symmetry', () => {
  it('parses TaskQuestion safely with defaults and option filtering', () => {
    assert.equal(parseTaskQuestion(null), null);
    assert.equal(parseTaskQuestion([]), null);
    assert.equal(parseTaskQuestion({ask_id: '  ', question: 'Q'}), null);
    assert.equal(parseTaskQuestion({ask_id: 'a1', question: '   '}), null);

    assert.deepEqual(
      parseTaskQuestion({
        ask_id: ' ask-1 ',
        round: 2,
        question: ' Which strategy should we use? ',
        context: ' Two schemas conflict. ',
        options: [
          {id: 'opt-a', label: 'Keep A', recommended: true},
          {id: 'opt-b', label: 'Keep B'},
          {id: '', label: 'Invalid'},
          null,
        ],
        allow_free_text: false,
        asked_at: ' 2026-12-27T06:00:00Z ',
        answer: 'Keep A',
        selected_option: ' opt-a ',
        replied_at: '2026-12-27T06:01:00Z',
        replied_by: 'web',
      }),
      {
        ask_id: 'ask-1',
        round: 2,
        question: 'Which strategy should we use?',
        context: 'Two schemas conflict.',
        options: [
          {id: 'opt-a', label: 'Keep A', recommended: true},
          {id: 'opt-b', label: 'Keep B', recommended: false},
        ],
        allow_free_text: false,
        asked_at: '2026-12-27T06:00:00Z',
        answer: 'Keep A',
        selected_option: 'opt-a',
        replied_at: '2026-12-27T06:01:00Z',
        replied_by: 'web',
      },
    );

    assert.deepEqual(
      parseTaskQuestion({ask_id: 'ask-2', question: 'Proceed?', round: 0}),
      {
        ask_id: 'ask-2',
        round: 1,
        question: 'Proceed?',
        options: [],
        allow_free_text: true,
        answer: null,
        selected_option: null,
        replied_at: null,
        replied_by: null,
      },
    );
  });

  it('parses ReplyTaskResult for ok, aborted, and error payloads', () => {
    assert.deepEqual(
      parseReplyTaskResult({
        ok: true,
        run_id: 'run-1',
        task_id: 'task-1',
        action: 'resumed',
        status: 'running',
        runner_pid: 4242,
      }),
      {
        ok: true,
        run_id: 'run-1',
        task_id: 'task-1',
        action: 'resumed',
        status: 'running',
        runner_pid: 4242,
      },
    );

    assert.deepEqual(
      parseReplyTaskResult({
        run_id: 'run-1',
        task_id: 'task-1',
        action: 'failed',
        status: 'needs_input',
        error: '  reply blocked  ',
      }),
      {
        ok: false,
        run_id: 'run-1',
        task_id: 'task-1',
        action: 'failed',
        status: 'needs_input',
        runner_pid: null,
        error: 'reply blocked',
      },
    );
  });

  it('sends POST /api/runs/<id>/tasks/<tid>/reply with CSRF token and refreshes on 403', async () => {
    const origFetch = globalThis.fetch;
    const calls: Array<{url: string; method: string; csrf: string | null; body: unknown}> = [];
    let replyAttempt = 0;

    globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      const method = init?.method ?? 'GET';
      const headers = new Headers(init?.headers);
      const csrf = headers.get('X-CSRF-Token');
      const body = typeof init?.body === 'string' ? JSON.parse(init.body) : null;
      calls.push({url, method, csrf, body});

      if (url.startsWith('/api/state')) {
        const token = replyAttempt === 0 ? 'csrf-1' : 'csrf-2';
        return new Response(JSON.stringify({csrf_token: token}), {
          status: 200,
          headers: {'Content-Type': 'application/json'},
        });
      }
      replyAttempt += 1;
      if (replyAttempt === 1) {
        return new Response(JSON.stringify({error: 'csrf expired'}), {
          status: 403,
          headers: {'Content-Type': 'application/json'},
        });
      }
      return new Response(
        JSON.stringify({
          ok: true,
          run_id: 'run/1',
          task_id: 'task 2',
          action: 'resumed',
          status: 'running',
          runner_pid: 9001,
        }),
        {status: 200, headers: {'Content-Type': 'application/json'}},
      );
    }) as typeof fetch;

    try {
      const bridge = createAdminHttpBridge('cursor');
      assert.equal(typeof bridge.replyTask, 'function');
      const result = await bridge.replyTask!('run/1', 'task 2', {
        option_id: 'opt-a',
        answer: 'Use option A',
      });
      assert.deepEqual(result, {
        ok: true,
        run_id: 'run/1',
        task_id: 'task 2',
        action: 'resumed',
        status: 'running',
        runner_pid: 9001,
      });
      assert.deepEqual(calls, [
        {url: '/api/state?limit=1&origin=cursor', method: 'GET', csrf: null, body: null},
        {
          url: '/api/runs/run%2F1/tasks/task%202/reply?origin=cursor',
          method: 'POST',
          csrf: 'csrf-1',
          body: {option_id: 'opt-a', answer: 'Use option A'},
        },
        {url: '/api/state?limit=1&origin=cursor', method: 'GET', csrf: null, body: null},
        {
          url: '/api/runs/run%2F1/tasks/task%202/reply?origin=cursor',
          method: 'POST',
          csrf: 'csrf-2',
          body: {option_id: 'opt-a', answer: 'Use option A'},
        },
      ]);
    } finally {
      globalThis.fetch = origFetch;
    }
  });

  it('keeps zh-CN.json and en.json symmetric with required needs_input keys and placeholders', () => {
    const enRecord = enMessages as Record<string, string>;
    const zhRecord = zhCnMessages as Record<string, string>;
    const enKeys = Object.keys(enRecord).sort();
    const zhKeys = Object.keys(zhRecord).sort();
    assert.deepEqual(zhKeys, enKeys);

    const requiredKeys = [
      'status.needs_input',
      'needs_input.badge',
      'needs_input.banner_title',
      'needs_input.banner_summary',
      'needs_input.card_title',
      'needs_input.round',
      'needs_input.recommended',
      'needs_input.placeholder',
      'needs_input.send_continue',
      'needs_input.sending',
      'needs_input.abort',
      'needs_input.abort_confirm',
      'needs_input.replied_ok',
      'needs_input.reply_failed',
      'needs_input.select_or_type',
      'needs_input.free_text_disabled',
      'needs_input.history_title',
      'office.bubble.needs_input',
      'office.status.needs_input',
    ];
    const extractVars = (text: string) =>
      [...text.matchAll(/\{\{\s*(\w+)\s*\}\}/g)].map((m) => m[1]).sort();

    for (const key of requiredKeys) {
      assert.ok(key in enRecord, `Missing en key: ${key}`);
      assert.ok(key in zhRecord, `Missing zh-CN key: ${key}`);
      assert.deepEqual(extractVars(zhRecord[key]), extractVars(enRecord[key]), `Placeholder mismatch for ${key}`);
    }
  });
});
