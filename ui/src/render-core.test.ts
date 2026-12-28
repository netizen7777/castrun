import {describe, it} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import esbuild from 'esbuild';
import {highlightCode, inferLangFromPath, normalizeLang} from './highlight.ts';
import {clearCopyStore, copyTextToClipboard, getCopyText, registerCopyText} from './clipboard.ts';
import {formatRollbackBanner, handoffButtonLabel, parseRollbackRunResult, type HandoffMode, type HandoffOptions, type HandoffResult, type HostAppCallbacks, type HostCommand, type MonitorConfig, type MonitorConfigPatch, type MonitorHostBridge, type ReplyTaskPayload, type ReplyTaskResult} from './bridge.ts';
import {parseVsCodeHostCommand} from './bridge-vscode.ts';
import {createAdminHttpBridge} from './bridge-mcp.ts';
import {DEFAULT_MONITOR_CONFIG, deepMergeMonitorConfig, normalizeMonitorConfig} from './monitor-config.ts';
import {
  buildTaskMetaDescriptors,
  formatCostUsd,
  formatTokenCount,
  formatUsageCompactLabel,
  hasTaskTokenUsage,
  renderTaskChipHtml,
  svgIcon,
} from './helpers.ts';
import {initUiI18n, setUiLocale} from './i18n/index.ts';
import {renderLogHtml} from './logs.ts';
import {parseHTML} from 'linkedom';
import {
  BOOT_SPLASH_ID,
  createBootSplashController,
  renderBootSplashHtml,
  renderCastRunPixelMarkSvg,
  renderPaneLoadingHtml,
} from './loading.ts';
import {configureSanitizer, renderMarkdown} from './markdown.ts';
import {hydrateMermaidDiagrams} from './mermaid.ts';
import {
  DIFF_HIGHLIGHT_LINE_LIMIT,
  buildSplitRows,
  parseUnifiedDiff,
  renderDiffFileCard,
  renderDiffFiles,
  type DiffFile,
  type DiffLine,
} from './diff.ts';

initUiI18n('zh-CN');

const COPY_UNSUPPORTED = '当前环境不支持自动复制，请手动划词复制';

describe('highlightCode', () => {
  it('highlights ts and py keywords and escapes script tags', () => {
    const ts = highlightCode('const value = 1;', 'ts');
    assert.equal(ts.language, 'typescript');
    assert.match(ts.html, /<span class="hljs-keyword">const<\/span>/);

    const py = highlightCode('def run():\n    return 1', 'py');
    assert.equal(py.language, 'python');
    assert.match(py.html, /<span class="hljs-keyword">def<\/span>/);
    assert.match(py.html, /<span class="hljs-keyword">return<\/span>/);

    const xss = highlightCode('const s = "<script>alert(1)</script>";', 'tsx');
    assert.equal(xss.language, 'typescript');
    assert.match(xss.html, /&lt;script&gt;/);
    assert.doesNotMatch(xss.html, /<script>/);
  });

  it('falls back to escaped plaintext for an unknown language', () => {
    const unknown = highlightCode('<b>hi & you</b>', 'not-a-lang');
    assert.equal(unknown.language, 'plaintext');
    assert.equal(unknown.html, '&lt;b&gt;hi &amp; you&lt;/b&gt;');
    assert.doesNotMatch(unknown.html, /hljs-/);
    assert.equal(normalizeLang(null), 'plaintext');
    assert.equal(normalizeLang('yml'), 'yaml');
    assert.equal(normalizeLang('zsh'), 'bash');
  });

  it('infers typescript from a .ts path', () => {
    assert.equal(inferLangFromPath('ui/src/app.ts'), 'typescript');
  });
});

describe('clipboard', () => {
  it('stores, reads, and clears registered copy text', () => {
    const id = registerCopyText('payload');
    assert.equal(typeof id, 'string');
    assert.equal(getCopyText(id), 'payload');
    clearCopyStore();
    assert.equal(getCopyText(id), undefined);
  });

  it('prefers bridge.copyText and reports failure when clipboard is unavailable', async () => {
    let seen = '';
    const ok = await copyTextToClipboard('via-bridge', {
      async copyText(text) {
        seen = text;
        return {ok: true, message: 'copied'};
      },
    });
    assert.equal(seen, 'via-bridge');
    assert.deepEqual(ok, {ok: true, message: 'copied'});

    const denied = await copyTextToClipboard('x', {
      async copyText() {
        return {ok: false, message: 'denied'};
      },
    });
    assert.deepEqual(denied, {ok: false, message: COPY_UNSUPPORTED});

    const thrown = await copyTextToClipboard('x', {
      async copyText() {
        throw new Error('boom');
      },
    });
    assert.deepEqual(thrown, {ok: false, message: COPY_UNSUPPORTED});

    const missing = await copyTextToClipboard('y');
    assert.deepEqual(missing, {ok: false, message: COPY_UNSUPPORTED});
  });
});

describe('renderLogHtml', () => {
  it('escapes markdown and scripts, then marks levels, timestamps, and paths', () => {
    const html = renderLogHtml(
      [
        '# 标题 **bold** [x](a)',
        '<script>alert(1)</script>',
        '2026-11-26T22:54:00Z ERROR failed /Users/demo/Projects/castrun/ui/src/app.ts',
        'WARN disk',
        'INFO ready /Users/demo/Projects/castrun/README',
        'FATAL Traceback Exception /tmp/notes.ts',
      ].join('\n'),
      {repo: '/Users/demo/Projects/castrun'},
    );

    assert.match(html, /# 标题 \*\*bold\*\* \[x\]\(a\)/);
    assert.match(html, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
    assert.doesNotMatch(html, /<h1|<strong|<em\b|<a\b|<script|<code|<li\b|<p\b/);
    assert.match(html, /class="log-ts"[^>]*>2026-11-26T22:54:00Z</);
    assert.match(html, /class="log-level-err"[^>]*>ERROR</);
    assert.match(html, /class="log-level-warn"[^>]*>WARN</);
    assert.match(html, /class="log-level-info"[^>]*>INFO</);
    assert.match(html, /class="log-level-err"[^>]*>FATAL</);
    assert.match(html, /class="log-level-err"[^>]*>Traceback</);
    assert.match(html, /class="log-level-err"[^>]*>Exception</);
    assert.match(
      html,
      /<button class="log-path-link" type="button" data-open-file="\/Users\/demo\/Projects\/castrun\/ui\/src\/app\.ts">/,
    );
    assert.match(
      html,
      /<button class="log-path-link" type="button" data-open-file="\/Users\/demo\/Projects\/castrun\/README">/,
    );
    assert.match(html, /<button class="log-path-link" type="button" data-open-file="\/tmp\/notes\.ts">/);
    assert.match(html, /class="log-line"/);
  });
});

describe('diff', () => {
  const patch = [
    'diff --git a/src/a.ts b/src/a.ts',
    'index 111..222 100644',
    '--- a/src/a.ts',
    '+++ b/src/a.ts',
    '@@ -10,4 +10,5 @@',
    ' keep',
    '-old',
    '+new',
    '+extra',
    ' tail',
    '\\ No newline at end of file',
    'diff --git a/src/new.py b/src/new.py',
    'new file mode 100644',
    'index 0000000..abc',
    '--- /dev/null',
    '+++ b/src/new.py',
    '@@ -0,0 +1,2 @@',
    '+line1',
    '+line2',
    'diff --git a/src/old.js b/src/old.js',
    'deleted file mode 100644',
    'index abc..0000000',
    '--- a/src/old.js',
    '+++ /dev/null',
    '@@ -1,2 +0,0 @@',
    '-gone1',
    '-gone2',
    'diff --git a/old/name.ts b/new/name.ts',
    'similarity index 90%',
    'rename from old/name.ts',
    'rename to new/name.ts',
    '--- a/old/name.ts',
    '+++ b/new/name.ts',
    '@@ -1,2 +1,2 @@',
    ' keep',
    '-old',
    '+new',
    'diff --git a/bin.dat b/bin.dat',
    'index 111..222 100644',
    'Binary files a/bin.dat and b/bin.dat differ',
  ].join('\n');

  it('parses multi-file unified diffs including status, counts, and line numbers', () => {
    const files = parseUnifiedDiff(patch);
    assert.equal(files.length, 5);

    const modified = files[0];
    assert.equal(modified.status, 'modified');
    assert.equal(modified.oldPath, 'src/a.ts');
    assert.equal(modified.newPath, 'src/a.ts');
    assert.equal(modified.displayPath, 'src/a.ts');
    assert.equal(modified.additions, 2);
    assert.equal(modified.deletions, 1);
    assert.equal(modified.hunks.length, 1);
    assert.equal(modified.hunks[0].oldStart, 10);
    assert.equal(modified.hunks[0].newStart, 10);
    assert.deepEqual(
      modified.hunks[0].lines.map((line) => [line.type, line.oldLine, line.newLine, line.content]),
      [
        ['ctx', 10, 10, 'keep'],
        ['del', 11, null, 'old'],
        ['add', null, 11, 'new'],
        ['add', null, 12, 'extra'],
        ['ctx', 12, 13, 'tail'],
      ],
    );

    assert.equal(files[1].status, 'added');
    assert.equal(files[1].displayPath, 'src/new.py');
    assert.equal(files[1].additions, 2);
    assert.equal(files[1].deletions, 0);
    assert.equal(files[1].hunks[0].lines[0].newLine, 1);
    assert.equal(files[1].hunks[0].lines[0].oldLine, null);

    assert.equal(files[2].status, 'deleted');
    assert.equal(files[2].displayPath, 'src/old.js');
    assert.equal(files[2].additions, 0);
    assert.equal(files[2].deletions, 2);
    assert.equal(files[2].hunks[0].lines[1].oldLine, 2);
    assert.equal(files[2].hunks[0].lines[1].newLine, null);

    assert.equal(files[3].status, 'renamed');
    assert.equal(files[3].oldPath, 'old/name.ts');
    assert.equal(files[3].newPath, 'new/name.ts');
    assert.equal(files[3].displayPath, 'new/name.ts');
    assert.equal(files[3].additions, 1);
    assert.equal(files[3].deletions, 1);

    assert.equal(files[4].status, 'binary');
    assert.equal(files[4].displayPath, 'bin.dat');
    assert.equal(files[4].additions, 0);
    assert.equal(files[4].deletions, 0);
    assert.deepEqual(files[4].hunks, []);
  });

  it('falls back to a single file when the patch has no diff --git header', () => {
    const files = parseUnifiedDiff(['@@ -2,2 +2,3 @@', ' ctx', '-old', '+new', '+added'].join('\n'));
    assert.equal(files.length, 1);
    assert.equal(files[0].additions, 2);
    assert.equal(files[0].deletions, 1);
    assert.deepEqual(
      files[0].hunks[0].lines.map((line) => [line.type, line.oldLine, line.newLine, line.content]),
      [
        ['ctx', 2, 2, 'ctx'],
        ['del', 3, null, 'old'],
        ['add', null, 3, 'new'],
        ['add', null, 4, 'added'],
      ],
    );
  });

  it('pairs 3 deletions with 5 additions and leaves the extra adds empty on the left', () => {
    const lines: DiffLine[] = [
      {type: 'del', oldLine: 1, newLine: null, content: 'd1'},
      {type: 'del', oldLine: 2, newLine: null, content: 'd2'},
      {type: 'del', oldLine: 3, newLine: null, content: 'd3'},
      {type: 'add', oldLine: null, newLine: 1, content: 'a1'},
      {type: 'add', oldLine: null, newLine: 2, content: 'a2'},
      {type: 'add', oldLine: null, newLine: 3, content: 'a3'},
      {type: 'add', oldLine: null, newLine: 4, content: 'a4'},
      {type: 'add', oldLine: null, newLine: 5, content: 'a5'},
    ];
    const rows = buildSplitRows(lines);
    assert.equal(rows.length, 5);
    for (let i = 0; i < 3; i++) {
      assert.equal(rows[i].left, lines[i]);
      assert.equal(rows[i].right, lines[3 + i]);
    }
    assert.equal(rows[3].left, null);
    assert.equal(rows[3].right, lines[6]);
    assert.equal(rows[4].left, null);
    assert.equal(rows[4].right, lines[7]);
  });

  it('skips highlight.js past the line limit and still highlights smaller files', () => {
    assert.equal(DIFF_HIGHLIGHT_LINE_LIMIT, 1500);
    const lines: DiffLine[] = [];
    for (let i = 0; i < DIFF_HIGHLIGHT_LINE_LIMIT + 1; i++) {
      lines.push({type: 'add', oldLine: null, newLine: i + 1, content: 'const value = 1;'});
    }
    const big: DiffFile = {
      oldPath: '/dev/null',
      newPath: 'ui/src/app.ts',
      displayPath: 'ui/src/app.ts',
      status: 'added',
      additions: lines.length,
      deletions: 0,
      hunks: [{header: '@@ -0,0 +1,1501 @@', oldStart: 0, newStart: 1, lines}],
      rawPatch: '',
    };
    const html = renderDiffFileCard(big, {mode: 'unified', collapsed: false, fileKey: 'big'});
    assert.match(html, /大文件已跳过语法高亮/);
    assert.doesNotMatch(html, /<span class="hljs-/);
    assert.match(html, /aria-hidden="true"/);
    assert.match(html, />const value = 1;</);

    const small = renderDiffFileCard(
      {
        ...big,
        additions: 1,
        hunks: [{header: '@@ -0,0 +1 @@', oldStart: 0, newStart: 1, lines: [lines[0]]}],
      },
      {mode: 'unified', collapsed: false, fileKey: 'small'},
    );
    assert.match(small, /<span class="hljs-keyword">const<\/span>/);
    assert.doesNotMatch(small, /大文件已跳过语法高亮/);
    assert.match(small, /class="diff-table-unified"/);

    const split = renderDiffFileCard(
      {
        ...big,
        additions: 2,
        deletions: 1,
        status: 'modified',
        hunks: [
          {
            header: '@@ -1 +1,2 @@',
            oldStart: 1,
            newStart: 1,
            lines: [
              {type: 'del', oldLine: 1, newLine: null, content: 'const before = 1;'},
              {type: 'add', oldLine: null, newLine: 1, content: 'const after = 1;'},
              {type: 'add', oldLine: null, newLine: 2, content: 'const extra = 1;'},
            ],
          },
        ],
      },
      {mode: 'split', collapsed: false, fileKey: 'split'},
    );
    assert.match(split, /class="diff-table-split"/);
    assert.match(split, /class="diff-code diff-empty"/);
  });

  it('renders one card per file and marks collapsed keys', () => {
    const files = parseUnifiedDiff(patch);
    const collapsedKey = `diff:run-1:task-1:${files[0].displayPath}`;
    const html = renderDiffFiles(files, {
      mode: 'unified',
      collapsedKeys: new Set([collapsedKey]),
      runId: 'run-1',
      taskId: 'task-1',
      repoRoots: {repo: '/repo'},
    });
    const cards = html.split('<section class="diff-card"').slice(1);
    assert.match(cards[0], /data-file-key="diff:run-1:task-1:src\/a\.ts"/);
    assert.doesNotMatch(cards[0], /diff-table-unified/);
    assert.match(cards[1], /data-file-key="diff:run-1:task-1:src\/new\.py"/);
    assert.match(cards[1], /diff-table-unified/);
    assert.match(cards[1], /data-open-file="\/repo\/src\/new\.py"/);
  });
});

describe('monitor settings integration helpers & styles', () => {
  let cachedExportsPromise: Promise<{
    parseMonitorLocationParams: (search: string | null | undefined) => {
      origin: string | null;
      runId: string | null;
      taskId: string | null;
      openSettings: boolean;
      tab?: 'timeline' | 'diff' | 'logs';
    };
    mountMonitorApp: (hostBridge: MonitorHostBridge) => Promise<void>;
    resolveTimelineTitle: (item: {
      title?: string | null;
      title_key?: string | null;
      title_params?: Record<string, unknown> | null;
    }) => string;
    resolveProjectLabel: (item: {
      project_label?: string | null;
      project_label_key?: string | null;
    }) => string;
    initUiI18n: (locale?: 'zh-CN' | 'en') => 'zh-CN' | 'en';
    getUiLocale: () => 'zh-CN' | 'en';
    setUiLocale: (locale: 'zh-CN' | 'en', doc?: Document | null) => 'zh-CN' | 'en';
    resolveOfficeFrameIntervalMs: (
      fpsMode: 'normal' | 'eco' | 'static',
      active: boolean,
      reducedMotion?: boolean,
    ) => number | null;
  }> | null = null;

  function loadIntegrationExports() {
    if (!cachedExportsPromise) {
      const srcDir = path.dirname(fileURLToPath(import.meta.url));
      cachedExportsPromise = esbuild
        .build({
          stdin: {
            contents: `
              export {
                parseMonitorLocationParams,
                mountMonitorApp,
                resolveTimelineTitle,
                resolveProjectLabel,
              } from './app.ts';
              export {initUiI18n, getUiLocale, setUiLocale} from './i18n/index.ts';
              export {resolveOfficeFrameIntervalMs} from './office/drawer.ts';
            `,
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
    return cachedExportsPromise;
  }

  it('renders settings gear icon via svgIcon', () => {
    const html = svgIcon('settings');
    assert.match(html, /^<svg\b[^>]*class="ad-icon"[^>]*viewBox="0 0 16 16"/);
    assert.match(html, /<circle\b/);
    assert.match(html, /<path\b/);
    assert.doesNotMatch(html, /undefined/);
  });

  it('parses monitor URL location parameters across snake_case and camelCase variants', async () => {
    const {parseMonitorLocationParams} = await loadIntegrationExports();

    assert.deepEqual(parseMonitorLocationParams(''), {
      origin: null,
      runId: null,
      taskId: null,
      openSettings: false,
    });
    assert.deepEqual(parseMonitorLocationParams(null), {
      origin: null,
      runId: null,
      taskId: null,
      openSettings: false,
    });
    assert.deepEqual(
      parseMonitorLocationParams('?origin=cursor&run_id=run-42&task_id=t-01&open_settings=1'),
      {
        origin: 'cursor',
        runId: 'run-42',
        taskId: 't-01',
        openSettings: true,
      },
    );
    assert.deepEqual(
      parseMonitorLocationParams('?origin=antigravity&runId=run-99&taskId=t-08&openSettings=true'),
      {
        origin: 'antigravity',
        runId: 'run-99',
        taskId: 't-08',
        openSettings: true,
      },
    );
    assert.deepEqual(
      parseMonitorLocationParams('?origin=cursor&run=run-77&task=t-03&settings=1'),
      {
        origin: 'cursor',
        runId: 'run-77',
        taskId: 't-03',
        openSettings: true,
      },
    );
    assert.deepEqual(
      parseMonitorLocationParams('?origin=vscode&run_id=&run=run-88&task_id=&task=t-04&settings=1'),
      {
        origin: 'vscode',
        runId: 'run-88',
        taskId: 't-04',
        openSettings: true,
      },
    );
    assert.deepEqual(parseMonitorLocationParams('?settings=1'), {
      origin: null,
      runId: null,
      taskId: null,
      openSettings: true,
    });
    assert.deepEqual(parseMonitorLocationParams('?open_settings=0'), {
      origin: null,
      runId: null,
      taskId: null,
      openSettings: false,
    });
    assert.deepEqual(parseMonitorLocationParams('?openSettings=false'), {
      origin: null,
      runId: null,
      taskId: null,
      openSettings: false,
    });
    assert.deepEqual(parseMonitorLocationParams('?run=r1&tab=diff'), {
      origin: null,
      runId: 'r1',
      taskId: null,
      openSettings: false,
      tab: 'diff',
    });
    assert.deepEqual(parseMonitorLocationParams('?run=r1&tab=timeline'), {
      origin: null,
      runId: 'r1',
      taskId: null,
      openSettings: false,
      tab: 'timeline',
    });
    assert.deepEqual(parseMonitorLocationParams('?run=r1&tab=logs'), {
      origin: null,
      runId: 'r1',
      taskId: null,
      openSettings: false,
      tab: 'logs',
    });
    const invalidTab = parseMonitorLocationParams('?run=r1&tab=invalid');
    assert.equal('tab' in invalidTab, false);
    assert.deepEqual(invalidTab, {
      origin: null,
      runId: 'r1',
      taskId: null,
      openSettings: false,
    });
  });

  it('activates diff tab and loads task diff from URL param, consumeMonitorFocus, and focusRun host command', async () => {
    const {mountMonitorApp} = await loadIntegrationExports();

    const dom = parseHTML('<!doctype html><html lang="zh-CN"><body><div id="root"></div></body></html>');
    const win = dom.window as unknown as Record<string, unknown>;
    win.matchMedia = () => ({
      matches: true,
      media: '',
      addEventListener() {},
      removeEventListener() {},
    });
    win.requestAnimationFrame = () => 0;
    win.cancelAnimationFrame = () => {};
    win.setTimeout = setTimeout;
    win.clearTimeout = clearTimeout;
    win.innerHeight = 900;
    win.innerWidth = 1280;
    win.location = {protocol: 'http:', hostname: '127.0.0.1', search: '?run=run-1&tab=diff'};

    const origCreateElement = dom.document.createElement.bind(dom.document);
    dom.document.createElement = ((tag: string, ...rest: unknown[]) => {
      const el = (origCreateElement as (t: string, ...r: unknown[]) => HTMLElement)(tag, ...rest);
      if (tag.toLowerCase() === 'canvas') {
        (el as unknown as {getContext?: () => null}).getContext = () => null;
      }
      return el;
    }) as typeof dom.document.createElement;

    const savedGlobals = {
      window: (globalThis as Record<string, unknown>).window,
      document: (globalThis as Record<string, unknown>).document,
      requestAnimationFrame: (globalThis as Record<string, unknown>).requestAnimationFrame,
      cancelAnimationFrame: (globalThis as Record<string, unknown>).cancelAnimationFrame,
      MutationObserver: (globalThis as Record<string, unknown>).MutationObserver,
      ResizeObserver: (globalThis as Record<string, unknown>).ResizeObserver,
    };

    (globalThis as Record<string, unknown>).window = win;
    (globalThis as Record<string, unknown>).document = dom.document;
    (globalThis as Record<string, unknown>).requestAnimationFrame = () => 0;
    (globalThis as Record<string, unknown>).cancelAnimationFrame = () => {};
    (globalThis as Record<string, unknown>).MutationObserver = undefined;
    (globalThis as Record<string, unknown>).ResizeObserver = undefined;

    try {
      const diffCalls: Array<{run_id: string; task_id: string}> = [];
      let hostCallbacks: HostAppCallbacks = {};
      const mockRuns = [
        {
          run_id: 'run-1',
          run_name: 'Run 1',
          status: 'completed',
          created_at: '2026-12-28T10:00:00Z',
          updated_at: '2026-12-28T10:05:00Z',
          runner_alive: false,
          task_count: 1,
          completed_count: 1,
          failed_count: 0,
          workers: ['claude'],
          project_key: 'proj-1',
          project_label: 'Proj 1',
          project_path: '/tmp/proj-1',
        },
        {
          run_id: 'run-2',
          run_name: 'Run 2',
          status: 'completed',
          created_at: '2026-12-28T11:00:00Z',
          updated_at: '2026-12-28T11:05:00Z',
          runner_alive: false,
          task_count: 1,
          completed_count: 1,
          failed_count: 0,
          workers: ['codex'],
          project_key: 'proj-1',
          project_label: 'Proj 1',
          project_path: '/tmp/proj-1',
        },
      ];
      const mockDetails: Record<string, unknown> = {
        'run-1': {
          run_id: 'run-1',
          run_name: 'Run 1',
          status: 'completed',
          runner_pid: null,
          runner_alive: false,
          project_key: 'proj-1',
          project_label: 'Proj 1',
          project_path: '/tmp/proj-1',
          tasks: [
            {
              task_id: 't-1',
              status: 'completed',
              worker: 'claude',
              model: 'sonnet',
              track: 'code',
              isolation: 'worktree',
              elapsed_seconds: 5,
              session_id: null,
              fallback_from: null,
              changed_files: {repo: ['a.ts']},
              out_of_bounds_files: {},
              read_repo_violations: {},
              verify_cmd: null,
              verify_exit_code: 0,
              verify_output: '',
              attempts: [],
              usage: {},
              error: null,
              response_summary: '',
              repo_roots: {repo: '/tmp/proj-1'},
              has_diff: true,
              timeline: [],
            },
          ],
        },
        'run-2': {
          run_id: 'run-2',
          run_name: 'Run 2',
          status: 'completed',
          runner_pid: null,
          runner_alive: false,
          project_key: 'proj-1',
          project_label: 'Proj 1',
          project_path: '/tmp/proj-1',
          tasks: [
            {
              task_id: 't-2',
              status: 'completed',
              worker: 'codex',
              model: 'gpt-5',
              track: 'code',
              isolation: 'worktree',
              elapsed_seconds: 6,
              session_id: null,
              fallback_from: null,
              changed_files: {repo: ['b.ts']},
              out_of_bounds_files: {},
              read_repo_violations: {},
              verify_cmd: null,
              verify_exit_code: 0,
              verify_output: '',
              attempts: [],
              usage: {},
              error: null,
              response_summary: '',
              repo_roots: {repo: '/tmp/proj-1'},
              has_diff: true,
              timeline: [],
            },
          ],
        },
      };

      const mockBridge: MonitorHostBridge = {
        hostKind: 'ide',
        getHandoffMode: () => 'copy',
        async connect(callbacks) {
          hostCallbacks = callbacks;
        },
        async callTool<T>(name: string, args: Record<string, unknown>): Promise<T> {
          if (name === 'app_list_runs') return {runs: mockRuns} as T;
          if (name === 'app_get_run_detail') return mockDetails[String(args.run_id)] as T;
          if (name === 'app_get_task_diff') {
            diffCalls.push({run_id: String(args.run_id), task_id: String(args.task_id)});
            return {
              diff_patch: 'diff --git a/a.ts b/a.ts\n--- a/a.ts\n+++ b/a.ts\n@@ -1 +1 @@\n-old\n+new\n',
              diff_truncated: false,
              stderr_logs: {stderr: 'sample log line'},
              prompt: 'prompt',
              runner_log_tail: 'runner log',
            } as T;
          }
          return {} as T;
        },
        async getMonitorConfig() {
          return normalizeMonitorConfig(
            deepMergeMonitorConfig(DEFAULT_MONITOR_CONFIG, {
              view: {auto_refresh: false, default_tab: 'timeline'},
              office: {open: false, show_external: false, fps_mode: 'static'},
            }),
          );
        },
        async consumeMonitorFocus() {
          return null;
        },
        async openFile() {
          return {ok: true};
        },
        async performHandoff() {
          return {ok: true};
        },
      };

      await mountMonitorApp(mockBridge);

      // URL param ?run=run-1&tab=diff must override default_tab='timeline' and load diff
      assert.equal(
        dom.document.querySelector('.tab-btn.active')?.getAttribute('data-tab'),
        'diff',
      );
      assert.deepEqual(diffCalls, [{run_id: 'run-1', task_id: 't-1'}]);

      // focusRun with tab='logs' on same run/task switches tab to logs
      hostCallbacks.onHostCommand?.({
        type: 'focusRun',
        runId: 'run-1',
        taskId: 't-1',
        tab: 'logs',
      } as HostCommand);
      await new Promise((r) => setTimeout(r, 20));
      assert.equal(
        dom.document.querySelector('.tab-btn.active')?.getAttribute('data-tab'),
        'logs',
      );

      // focusRun with tab='diff' on another run switches run, tab='diff', and fetches run-2 diff
      hostCallbacks.onHostCommand?.({
        type: 'focusRun',
        runId: 'run-2',
        taskId: 't-2',
        tab: 'diff',
      } as HostCommand);
      await new Promise((r) => setTimeout(r, 30));
      assert.equal(
        dom.document.querySelector('.tab-btn.active')?.getAttribute('data-tab'),
        'diff',
      );
      assert.deepEqual(diffCalls[diffCalls.length - 1], {run_id: 'run-2', task_id: 't-2'});

      // focusRun without runId switches tab cleanly (mounted)
      hostCallbacks.onHostCommand?.({
        type: 'focusRun',
        tab: 'logs',
      } as unknown as HostCommand);
      await new Promise((r) => setTimeout(r, 20));
      assert.equal(
        dom.document.querySelector('.tab-btn.active')?.getAttribute('data-tab'),
        'logs',
      );

      // Re-mount with URL ?run=run-2; send focusRun without runId before mount (tab='timeline'),
      // ensuring run-2 is preserved, then after mount send focusRun without runId (tab='diff')
      // and confirm artifacts load for run-2/t-2.
      win.location = {protocol: 'http:', hostname: '127.0.0.1', search: '?run=run-2'};
      diffCalls.length = 0;
      const tabOnlyBridge: MonitorHostBridge = {
        ...mockBridge,
        async connect(callbacks) {
          hostCallbacks = callbacks;
          callbacks.onHostCommand?.({
            type: 'focusRun',
            tab: 'timeline',
          } as unknown as HostCommand);
        },
        async getMonitorConfig() {
          return normalizeMonitorConfig(
            deepMergeMonitorConfig(DEFAULT_MONITOR_CONFIG, {
              view: {auto_refresh: false, default_tab: 'logs'},
              office: {open: false, show_external: false, fps_mode: 'static'},
            }),
          );
        },
      };
      await mountMonitorApp(tabOnlyBridge);
      assert.equal(
        dom.document.querySelector('.tab-btn.active')?.getAttribute('data-tab'),
        'timeline',
      );
      assert.equal(diffCalls.length, 0);

      hostCallbacks.onHostCommand?.({
        type: 'focusRun',
        tab: 'diff',
      } as unknown as HostCommand);
      await new Promise((r) => setTimeout(r, 30));
      assert.equal(
        dom.document.querySelector('.tab-btn.active')?.getAttribute('data-tab'),
        'diff',
      );
      assert.deepEqual(diffCalls, [{run_id: 'run-2', task_id: 't-2'}]);
    } finally {
      (globalThis as Record<string, unknown>).window = savedGlobals.window;
      (globalThis as Record<string, unknown>).document = savedGlobals.document;
      (globalThis as Record<string, unknown>).requestAnimationFrame = savedGlobals.requestAnimationFrame;
      (globalThis as Record<string, unknown>).cancelAnimationFrame = savedGlobals.cancelAnimationFrame;
      (globalThis as Record<string, unknown>).MutationObserver = savedGlobals.MutationObserver;
      (globalThis as Record<string, unknown>).ResizeObserver = savedGlobals.ResizeObserver;
    }
  });

  it('resolves office frame intervals for normal, eco, static, and reducedMotion modes', async () => {
    const {resolveOfficeFrameIntervalMs} = await loadIntegrationExports();

    assert.equal(resolveOfficeFrameIntervalMs('normal', true, false), 1000 / 30);
    assert.equal(resolveOfficeFrameIntervalMs('normal', false, false), 1000 / 5);
    assert.equal(resolveOfficeFrameIntervalMs('eco', true, false), 1000 / 10);
    assert.equal(resolveOfficeFrameIntervalMs('eco', false, false), 1000 / 2);
    assert.equal(resolveOfficeFrameIntervalMs('static', true, false), null);
    assert.equal(resolveOfficeFrameIntervalMs('static', false, false), null);
    assert.equal(resolveOfficeFrameIntervalMs('normal', true, true), null);
    assert.equal(resolveOfficeFrameIntervalMs('eco', true, true), null);
  });

  it('defines appearance density/accent/reduced-motion tokens and settings drawer styles in styles.css', () => {
    const srcDir = path.dirname(fileURLToPath(import.meta.url));
    const css = fs.readFileSync(path.resolve(srcDir, 'styles.css'), 'utf8');
    const appSrc = fs.readFileSync(path.resolve(srcDir, 'app.ts'), 'utf8');

    assert.match(css, /\[data-density="compact"\]/);
    assert.match(css, /\[data-density="comfortable"\]/);
    for (const accent of ['indigo', 'emerald', 'amber', 'rose']) {
      assert.match(css, new RegExp(`\\[data-accent="${accent}"\\]`));
    }
    assert.match(css, /\[data-reduced-motion="true"\]/);
    assert.match(css, /animation-duration:\s*0\.01ms\s*!important/);

    for (const cls of [
      '.settings-drawer-backdrop',
      '.settings-drawer',
      '.settings-nav',
      '.settings-host-card',
    ]) {
      assert.ok(css.includes(cls), `styles.css should define ${cls}`);
    }
    assert.match(css, /@media\s*\(max-width:\s*720px\)[\s\S]*?\.settings-drawer\s*\{[\s\S]*?width:\s*100%/);

    assert.match(css, /\.lang-toggle-btn\s*\{/);
    assert.match(appSrc, /id="lang-toggle-btn"/);
    assert.match(appSrc, /data-action="toggle-lang"/);
    assert.match(appSrc, /id="btn-settings-mobile"/);
    assert.match(appSrc, /id="btn-settings-sidebar"/);
    assert.match(
      appSrc,
      /function applyStructuredPayload\([\s\S]*?if \(focus\.task_id\)\s*\{[\s\S]*?state\.selectedTaskId = focus\.task_id;[\s\S]*?state\.pendingOfficeTaskId = focus\.task_id;/,
    );
  });

  it('supports top-bar quick language toggle, configUpdated/hostLocale hot-switch with state preservation, and structured localization', async () => {
    const exports = await loadIntegrationExports();
    const {mountMonitorApp, initUiI18n, getUiLocale, resolveTimelineTitle, resolveProjectLabel} = exports;

    // Install lightweight linkedom DOM globals for mounting Monitor app
    const dom = parseHTML('<!doctype html><html lang="zh-CN"><body><div id="root"></div></body></html>');
    const win = dom.window as unknown as Record<string, unknown>;
    win.matchMedia = () => ({
      matches: true,
      media: '',
      addEventListener() {},
      removeEventListener() {},
    });
    win.requestAnimationFrame = () => 0;
    win.cancelAnimationFrame = () => {};
    win.setTimeout = setTimeout;
    win.clearTimeout = clearTimeout;
    win.innerHeight = 900;
    win.innerWidth = 1280;
    win.location = {protocol: 'https:', hostname: 'localhost', search: ''};

    const origCreateElement = dom.document.createElement.bind(dom.document);
    dom.document.createElement = ((tag: string, ...rest: unknown[]) => {
      const el = (origCreateElement as (t: string, ...r: unknown[]) => HTMLElement)(tag, ...rest);
      if (tag.toLowerCase() === 'canvas') {
        (el as unknown as {getContext?: () => null}).getContext = () => null;
      }
      return el;
    }) as typeof dom.document.createElement;

    const savedGlobals = {
      window: (globalThis as Record<string, unknown>).window,
      document: (globalThis as Record<string, unknown>).document,
      requestAnimationFrame: (globalThis as Record<string, unknown>).requestAnimationFrame,
      cancelAnimationFrame: (globalThis as Record<string, unknown>).cancelAnimationFrame,
      MutationObserver: (globalThis as Record<string, unknown>).MutationObserver,
      ResizeObserver: (globalThis as Record<string, unknown>).ResizeObserver,
    };

    (globalThis as Record<string, unknown>).window = win;
    (globalThis as Record<string, unknown>).document = dom.document;
    (globalThis as Record<string, unknown>).requestAnimationFrame = () => 0;
    (globalThis as Record<string, unknown>).cancelAnimationFrame = () => {};
    (globalThis as Record<string, unknown>).MutationObserver = undefined;
    (globalThis as Record<string, unknown>).ResizeObserver = undefined;

    try {
      initUiI18n('zh-CN');
      let currentConfig: MonitorConfig = normalizeMonitorConfig(
        deepMergeMonitorConfig(DEFAULT_MONITOR_CONFIG, {
          appearance: {language: 'auto'},
          view: {auto_refresh: false, default_tab: 'timeline'},
          office: {open: false, show_external: false, fps_mode: 'static'},
        }),
      );
      const recordedPatches: MonitorConfigPatch[] = [];
      let hostCallbacks: HostAppCallbacks = {};

      const mockRuns = [
        {
          run_id: 'run-alpha',
          run_name: 'Alpha Run',
          status: 'completed',
          created_at: '2026-12-22T10:00:00Z',
          updated_at: '2026-12-22T10:05:00Z',
          runner_alive: false,
          task_count: 2,
          completed_count: 2,
          failed_count: 0,
          workers: ['claude'],
          project_key: 'proj-alpha',
          project_label: '未分类项目',
          project_label_key: 'unclassified_project',
          project_path: '/tmp/alpha',
        },
        {
          run_id: 'run-beta',
          run_name: 'Beta Run',
          status: 'completed',
          created_at: '2026-12-22T11:00:00Z',
          updated_at: '2026-12-22T11:05:00Z',
          runner_alive: false,
          task_count: 2,
          completed_count: 2,
          failed_count: 0,
          workers: ['codex'],
          project_key: 'proj-beta',
          project_label: 'Custom Workspace',
          project_path: '/tmp/beta',
        },
      ];

      const mockDetails: Record<string, unknown> = {
        'run-alpha': {
          run_id: 'run-alpha',
          run_name: 'Alpha Run',
          status: 'completed',
          runner_pid: null,
          runner_alive: false,
          project_key: 'proj-alpha',
          project_label: '未分类项目',
          project_label_key: 'unclassified_project',
          project_path: '/tmp/alpha',
          tasks: [
            {
              task_id: 'task-1',
              status: 'completed',
              worker: 'claude',
              model: 'sonnet',
              track: 'code',
              role: 'scout',
              role_label: '代码摸底员',
              isolation: 'worktree',
              elapsed_seconds: 12,
              session_id: null,
              fallback_from: null,
              changed_files: {repo: ['src/index.ts']},
              out_of_bounds_files: {},
              read_repo_violations: {},
              verify_cmd: null,
              verify_exit_code: 0,
              verify_output: '',
              attempts: [],
              usage: {},
              error: null,
              response_summary: '',
              repo_roots: {repo: '/tmp/alpha'},
              has_diff: true,
              timeline: [
                {
                  seq: 1,
                  source: 'events.jsonl',
                  kind: 'init',
                  title: '会话启动 (sonnet)',
                  title_key: 'session_start',
                  title_params: {model: 'sonnet'},
                  detail: '',
                },
                {
                  seq: 2,
                  source: 'events.jsonl',
                  kind: 'tool',
                  title: '调用 read_file',
                  title_key: 'call_tool',
                  title_params: {name: 'read_file'},
                  detail: 'src/index.ts',
                },
              ],
            },
            {
              task_id: 'task-2',
              status: 'completed',
              worker: 'codex',
              model: 'gpt-5',
              track: 'code',
              role: 'builder',
              role_label: 'My Custom Builder',
              isolation: 'worktree',
              elapsed_seconds: 8,
              session_id: null,
              fallback_from: null,
              changed_files: {},
              out_of_bounds_files: {},
              read_repo_violations: {},
              verify_cmd: null,
              verify_exit_code: null,
              verify_output: '',
              attempts: [],
              usage: {},
              error: null,
              response_summary: '',
              repo_roots: {repo: '/tmp/alpha'},
              has_diff: false,
              timeline: [
                {
                  seq: 1,
                  source: 'events.jsonl',
                  kind: 'reply',
                  title: 'Fallback Raw Title',
                  detail: 'Done',
                },
              ],
            },
          ],
        },
        'run-beta': {
          run_id: 'run-beta',
          run_name: 'Beta Run',
          status: 'completed',
          runner_pid: null,
          runner_alive: false,
          project_key: 'proj-beta',
          project_label: 'Custom Workspace',
          project_path: '/tmp/beta',
          tasks: [
            {
              task_id: 'beta-t1',
              status: 'completed',
              worker: 'codex',
              model: 'gpt-5',
              track: 'code',
              role: 'reviewer',
              role_label: '终审主程',
              isolation: 'worktree',
              elapsed_seconds: 5,
              session_id: null,
              fallback_from: null,
              changed_files: {repo: ['src/beta.ts']},
              out_of_bounds_files: {},
              read_repo_violations: {},
              verify_cmd: null,
              verify_exit_code: null,
              verify_output: '',
              attempts: [],
              usage: {},
              error: null,
              response_summary: '',
              repo_roots: {repo: '/tmp/beta'},
              has_diff: true,
              timeline: [
                {
                  seq: 1,
                  source: 'events.jsonl',
                  kind: 'tool',
                  title: '工具: pytest',
                  title_key: 'tool',
                  title_params: {name: 'pytest'},
                  detail: 'ok',
                },
              ],
            },
            {
              task_id: 'beta-t2',
              status: 'completed',
              worker: 'claude',
              model: 'sonnet',
              track: 'code',
              role: 'qa',
              role_label: 'Special QA Lead',
              isolation: 'worktree',
              elapsed_seconds: 9,
              session_id: null,
              fallback_from: null,
              changed_files: {repo: ['src/beta.test.ts']},
              out_of_bounds_files: {},
              read_repo_violations: {},
              verify_cmd: null,
              verify_exit_code: null,
              verify_output: '',
              attempts: [],
              usage: {},
              error: null,
              response_summary: '',
              repo_roots: {repo: '/tmp/beta'},
              has_diff: true,
              timeline: [
                {
                  seq: 1,
                  source: 'events.jsonl',
                  kind: 'tool',
                  title: '工具: vitest',
                  title_key: 'tool',
                  title_params: {name: 'vitest'},
                  detail: 'passed',
                },
              ],
            },
          ],
        },
      };

      const mockBridge: MonitorHostBridge = {
        hostKind: 'ide',
        getHandoffMode: () => 'copy',
        async connect(callbacks) {
          hostCallbacks = callbacks;
          // Deliver initial hostLocale as zh-CN so auto mode resolves to zh-CN
          callbacks.onHostCommand?.({type: 'hostLocale', locale: 'zh-CN'});
        },
        async callTool<T>(name: string, args: Record<string, unknown>): Promise<T> {
          if (name === 'app_list_runs') {
            return {runs: mockRuns} as T;
          }
          if (name === 'app_get_run_detail') {
            return mockDetails[String(args.run_id)] as T;
          }
          if (name === 'app_get_task_diff') {
            return {
              diff_patch: '',
              diff_truncated: false,
              stderr_logs: {},
              prompt: 'Task prompt body',
              runner_log_tail: 'line 1\nline 2',
            } as T;
          }
          return {} as T;
        },
        async getMonitorConfig() {
          return currentConfig;
        },
        async updateMonitorConfig(patch) {
          recordedPatches.push(patch);
          currentConfig = normalizeMonitorConfig(deepMergeMonitorConfig(currentConfig, patch));
          return currentConfig;
        },
        async openFile() {
          return {ok: true};
        },
        async performHandoff() {
          return {ok: true};
        },
      };

      await mountMonitorApp(mockBridge);

      // 1. Initial state in zh-CN (auto via hostLocale='zh-CN')
      assert.equal(getUiLocale(), 'zh-CN');
      assert.equal(dom.document.documentElement.getAttribute('lang'), 'zh-CN');

      const langBtn = dom.document.getElementById('lang-toggle-btn') as HTMLButtonElement | null;
      assert.ok(langBtn, 'top-bar #lang-toggle-btn should be mounted');
      assert.equal(langBtn.textContent, '中');
      assert.match(langBtn.getAttribute('title') || '', /简体中文（跟随系统）/);

      // Structured localization in zh-CN: unclassified_project, title_key, builtin & custom roles
      const sidebarTextZh = dom.document.getElementById('run-sidebar-list')?.textContent || '';
      assert.match(sidebarTextZh, /未分类项目/);
      const tabContentZh = dom.document.getElementById('tab-content')?.textContent || '';
      assert.match(tabContentZh, /会话启动 \(sonnet\)/);
      assert.match(tabContentZh, /调用 read_file/);
      const taskStripZh = dom.document.getElementById('task-strip-slot')?.textContent || '';
      assert.match(taskStripZh, /代码摸底员/);
      assert.match(taskStripZh, /My Custom Builder/);

      // 2. Click top-bar quick toggle -> optimistic switch to en + immediate PATCH call
      langBtn.click();
      await Promise.resolve();
      await Promise.resolve();

      assert.equal(getUiLocale(), 'en');
      assert.equal(dom.document.documentElement.getAttribute('lang'), 'en');
      assert.equal(langBtn.textContent, 'EN');
      assert.match(langBtn.getAttribute('title') || '', /Language: English · Click to switch/);
      assert.equal(recordedPatches.length, 1);
      assert.deepEqual(recordedPatches[0], {appearance: {language: 'en'}});

      // Structured localization switched live to English
      const sidebarTextEn = dom.document.getElementById('run-sidebar-list')?.textContent || '';
      assert.match(sidebarTextEn, /Unclassified project/);
      const tabContentEn = dom.document.getElementById('tab-content')?.textContent || '';
      assert.match(tabContentEn, /Session started \(sonnet\)/);
      assert.match(tabContentEn, /Call read_file/);
      const taskStripEn = dom.document.getElementById('task-strip-slot')?.textContent || '';
      assert.match(taskStripEn, /Scout/);
      assert.match(taskStripEn, /My Custom Builder/);

      // Helper fallback check when title_key or project_label_key is absent
      assert.equal(
        resolveTimelineTitle({title: 'Fallback Raw Title'}),
        'Fallback Raw Title',
      );
      assert.equal(
        resolveProjectLabel({project_label: 'My Repo'}),
        'My Repo',
      );

      // 3. Select second run ('run-beta'), second task ('beta-t2'), and switch to 'logs' tab
      const betaRunEl = dom.document.querySelector('[data-run-id="run-beta"]') as HTMLElement | null;
      assert.ok(betaRunEl, 'beta run item should exist');
      betaRunEl.click();
      await new Promise((r) => setTimeout(r, 0));

      const betaTask2El = dom.document.querySelector('[data-task-id="beta-t2"]') as HTMLElement | null;
      assert.ok(betaTask2El, 'beta-t2 chip should exist');
      betaTask2El.click();
      await new Promise((r) => setTimeout(r, 0));

      const logsTabBtn = dom.document.querySelector('[data-tab="logs"]') as HTMLElement | null;
      assert.ok(logsTabBtn, 'logs tab button should exist');
      logsTabBtn.click();
      await new Promise((r) => setTimeout(r, 0));

      assert.equal(
        dom.document.querySelector('[data-run-id="run-beta"]')?.classList.contains('active'),
        true,
      );
      assert.equal(
        dom.document.querySelector('[data-task-id="beta-t2"]')?.classList.contains('active'),
        true,
      );
      assert.equal(
        dom.document.querySelector('[data-tab="logs"]')?.classList.contains('active'),
        true,
      );
      assert.match(dom.document.getElementById('tab-content')?.textContent || '', /Dispatch Prompt/);

      // 4. Hot-switch via configUpdated (en -> zh-CN) must preserve selectedRunId, selectedTaskId, activeTab
      hostCallbacks.onHostCommand?.({
        type: 'configUpdated',
        config: normalizeMonitorConfig(
          deepMergeMonitorConfig(currentConfig, {appearance: {language: 'zh-CN'}}),
        ),
      });
      assert.equal(getUiLocale(), 'zh-CN');
      assert.equal(langBtn.textContent, '中');
      assert.equal(
        dom.document.querySelector('[data-run-id="run-beta"]')?.classList.contains('active'),
        true,
        'selectedRunId should be preserved after configUpdated hot-switch',
      );
      assert.equal(
        dom.document.querySelector('[data-task-id="beta-t2"]')?.classList.contains('active'),
        true,
        'selectedTaskId should be preserved after configUpdated hot-switch',
      );
      assert.equal(
        dom.document.querySelector('[data-tab="logs"]')?.classList.contains('active'),
        true,
        'activeTab should be preserved after configUpdated hot-switch',
      );
      assert.match(dom.document.getElementById('tab-content')?.textContent || '', /派发 Prompt/);
      // Builtin role 'reviewer' on beta-t1 switches to '终审主程', custom role 'Special QA Lead' stays verbatim
      const betaStripZh = dom.document.getElementById('task-strip-slot')?.textContent || '';
      assert.match(betaStripZh, /终审主程/);
      assert.match(betaStripZh, /Special QA Lead/);

      // 5. Switch back to Auto mode, then send hostLocale='en-US' -> hot-switches to en & preserves selection
      hostCallbacks.onHostCommand?.({
        type: 'configUpdated',
        config: normalizeMonitorConfig(
          deepMergeMonitorConfig(currentConfig, {appearance: {language: 'auto'}}),
        ),
      });
      assert.equal(getUiLocale(), 'zh-CN');
      assert.match(langBtn.getAttribute('title') || '', /跟随系统/);

      hostCallbacks.onHostCommand?.({type: 'hostLocale', locale: 'en-US'});
      assert.equal(getUiLocale(), 'en');
      assert.equal(langBtn.textContent, 'EN');
      assert.match(langBtn.getAttribute('title') || '', /English \(Auto\)/);
      assert.equal(
        dom.document.querySelector('[data-run-id="run-beta"]')?.classList.contains('active'),
        true,
        'selectedRunId should be preserved after hostLocale hot-switch',
      );
      assert.equal(
        dom.document.querySelector('[data-task-id="beta-t2"]')?.classList.contains('active'),
        true,
        'selectedTaskId should be preserved after hostLocale hot-switch',
      );
      assert.equal(
        dom.document.querySelector('[data-tab="logs"]')?.classList.contains('active'),
        true,
        'activeTab should be preserved after hostLocale hot-switch',
      );
      assert.match(dom.document.getElementById('tab-content')?.textContent || '', /Dispatch Prompt/);
      const betaStripEn = dom.document.getElementById('task-strip-slot')?.textContent || '';
      assert.match(betaStripEn, /Reviewer/);
      assert.match(betaStripEn, /Special QA Lead/);
    } finally {
      (globalThis as Record<string, unknown>).window = savedGlobals.window;
      (globalThis as Record<string, unknown>).document = savedGlobals.document;
      (globalThis as Record<string, unknown>).requestAnimationFrame = savedGlobals.requestAnimationFrame;
      (globalThis as Record<string, unknown>).cancelAnimationFrame = savedGlobals.cancelAnimationFrame;
      (globalThis as Record<string, unknown>).MutationObserver = savedGlobals.MutationObserver;
      (globalThis as Record<string, unknown>).ResizeObserver = savedGlobals.ResizeObserver;
      exports.setUiLocale('zh-CN', null);
    }
  });
});

describe('bridge hostLocale & i18n messages', () => {
  it('parses hostLocale HostCommand and localizes bridge messages with zero bare Chinese in app/bridge sources', async () => {
    assert.deepEqual(parseVsCodeHostCommand({type: 'hostLocale', locale: 'en-US'}), {
      type: 'hostLocale',
      locale: 'en-US',
    });
    assert.equal(parseVsCodeHostCommand({type: 'hostLocale', locale: '   '}), null);
    assert.equal(parseVsCodeHostCommand({type: 'hostLocale'}), null);

    setUiLocale('en', null);
    try {
      const httpBridge = createAdminHttpBridge();
      const openRes = await httpBridge.openFile('/tmp/demo.ts');
      assert.equal(openRes.ok, false);
      assert.match(openRes.message || '', /Standalone browser mode cannot jump to local editor/);
      const extRes = await httpBridge.openExternal?.('ftp://example.com');
      assert.equal(extRes?.ok, false);
      assert.match(extRes?.message || '', /Only http\/https external links are supported/);

      setUiLocale('zh-CN', null);
      const openResZh = await httpBridge.openFile('/tmp/demo.ts');
      assert.match(openResZh.message || '', /独立浏览器模式不支持直接跳转本地编辑器/);
      const extResZh = await httpBridge.openExternal?.('ftp://example.com');
      assert.match(extResZh?.message || '', /仅支持打开 http\/https 外部链接/);
    } finally {
      setUiLocale('zh-CN', null);
    }

    const srcDir = path.dirname(fileURLToPath(import.meta.url));
    for (const rel of ['app.ts', 'loading.ts', 'bridge-mcp.ts', 'bridge-vscode.ts']) {
      const content = fs.readFileSync(path.resolve(srcDir, rel), 'utf8');
      assert.doesNotMatch(
        content,
        /[\u4e00-\u9fff]/,
        `${rel} should not contain any remaining bare Chinese strings`,
      );
    }
  });
});

describe('boot splash, deferred detail, retry, run-switch loading & deferred office mount', () => {
  let cachedBootAppPromise: Promise<{
    mountMonitorApp: (hostBridge: MonitorHostBridge) => Promise<void>;
    initUiI18n: (locale?: 'zh-CN' | 'en') => 'zh-CN' | 'en';
    setUiLocale: (locale: 'zh-CN' | 'en', doc?: Document | null) => 'zh-CN' | 'en';
  }> | null = null;

  function loadBootAppExports() {
    if (!cachedBootAppPromise) {
      const srcDir = path.dirname(fileURLToPath(import.meta.url));
      cachedBootAppPromise = esbuild
        .build({
          stdin: {
            contents: `
              export {mountMonitorApp} from './app.ts';
              export {initUiI18n, setUiLocale} from './i18n/index.ts';
            `,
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
    return cachedBootAppPromise;
  }

  function installMockDom(html: string) {
    const dom = parseHTML(html);
    const win = dom.window as unknown as Record<string, unknown>;
    const rafQueue: Array<{id: number; cb: () => void}> = [];
    let nextRafId = 1;

    const requestAnimationFrameMock = (cb: () => void): number => {
      const id = nextRafId++;
      rafQueue.push({id, cb});
      return id;
    };
    const cancelAnimationFrameMock = (id: number): void => {
      const idx = rafQueue.findIndex((item) => item.id === id);
      if (idx >= 0) rafQueue.splice(idx, 1);
    };
    const flushRaf = (): void => {
      const pending = rafQueue.splice(0, rafQueue.length);
      for (const item of pending) {
        item.cb();
      }
    };

    win.matchMedia = () => ({
      matches: true,
      media: '',
      addEventListener() {},
      removeEventListener() {},
    });
    win.requestAnimationFrame = requestAnimationFrameMock;
    win.cancelAnimationFrame = cancelAnimationFrameMock;
    win.setTimeout = setTimeout;
    win.clearTimeout = clearTimeout;
    win.innerHeight = 900;
    win.innerWidth = 1280;
    win.location = {protocol: 'https:', hostname: 'localhost', search: ''};

    const origCreateElement = dom.document.createElement.bind(dom.document);
    dom.document.createElement = ((tag: string, ...rest: unknown[]) => {
      const el = (origCreateElement as (t: string, ...r: unknown[]) => HTMLElement)(tag, ...rest);
      if (tag.toLowerCase() === 'canvas') {
        (el as unknown as {getContext?: () => null}).getContext = () => null;
      }
      return el;
    }) as typeof dom.document.createElement;

    const savedGlobals = {
      window: (globalThis as Record<string, unknown>).window,
      document: (globalThis as Record<string, unknown>).document,
      requestAnimationFrame: (globalThis as Record<string, unknown>).requestAnimationFrame,
      cancelAnimationFrame: (globalThis as Record<string, unknown>).cancelAnimationFrame,
      MutationObserver: (globalThis as Record<string, unknown>).MutationObserver,
      ResizeObserver: (globalThis as Record<string, unknown>).ResizeObserver,
    };

    (globalThis as Record<string, unknown>).window = win;
    (globalThis as Record<string, unknown>).document = dom.document;
    (globalThis as Record<string, unknown>).requestAnimationFrame = requestAnimationFrameMock;
    (globalThis as Record<string, unknown>).cancelAnimationFrame = cancelAnimationFrameMock;
    (globalThis as Record<string, unknown>).MutationObserver = undefined;
    (globalThis as Record<string, unknown>).ResizeObserver = undefined;

    return {
      dom,
      rafQueue,
      flushRaf,
      restore() {
        (globalThis as Record<string, unknown>).window = savedGlobals.window;
        (globalThis as Record<string, unknown>).document = savedGlobals.document;
        (globalThis as Record<string, unknown>).requestAnimationFrame = savedGlobals.requestAnimationFrame;
        (globalThis as Record<string, unknown>).cancelAnimationFrame = savedGlobals.cancelAnimationFrame;
        (globalThis as Record<string, unknown>).MutationObserver = savedGlobals.MutationObserver;
        (globalThis as Record<string, unknown>).ResizeObserver = savedGlobals.ResizeObserver;
      },
    };
  }

  function makeSampleRun(runId: string, runName: string) {
    return {
      run_id: runId,
      run_name: runName,
      status: 'completed',
      created_at: '2026-12-23T01:00:00Z',
      updated_at: '2026-12-23T01:05:00Z',
      runner_alive: false,
      task_count: 1,
      completed_count: 1,
      failed_count: 0,
      workers: ['claude'],
      project_key: 'proj-castrun',
      project_label: 'castrun',
      project_path: '/tmp/castrun',
    };
  }

  function makeSampleDetail(runId: string, runName: string, replyText: string) {
    return {
      run_id: runId,
      run_name: runName,
      status: 'completed',
      runner_pid: null,
      runner_alive: false,
      project_key: 'proj-castrun',
      project_label: 'castrun',
      project_path: '/tmp/castrun',
      tasks: [
        {
          task_id: `${runId}-t1`,
          status: 'completed',
          worker: 'claude',
          model: 'sonnet',
          track: 'code',
          role: 'builder',
          role_label: 'Builder',
          isolation: 'worktree',
          elapsed_seconds: 5,
          session_id: null,
          fallback_from: null,
          changed_files: {},
          out_of_bounds_files: {},
          read_repo_violations: {},
          verify_cmd: null,
          verify_exit_code: 0,
          verify_output: '',
          attempts: [],
          usage: {},
          error: null,
          response_summary: replyText,
          repo_roots: {repo: '/tmp/castrun'},
          has_diff: false,
          timeline: [
            {
              seq: 1,
              source: 'events.jsonl',
              kind: 'reply',
              title: 'Reply',
              detail: replyText,
            },
          ],
        },
      ],
    };
  }

  it('renders crisp pixel mark SVG groups, pane loading snippet, and defines splash CSS tokens', () => {
    const svg = renderCastRunPixelMarkSvg(48);
    assert.match(svg, /viewBox="0 0 16 16"/);
    assert.match(svg, /shape-rendering="crispEdges"/);
    assert.match(svg, /class="cr-splash-core"/);
    assert.match(svg, /class="cr-splash-bus"/);
    assert.match(svg, /class="cr-splash-node cr-splash-node-1"/);
    assert.match(svg, /class="cr-splash-node cr-splash-node-2"/);
    assert.match(svg, /class="cr-splash-node cr-splash-node-3"/);

    const paneHtml = renderPaneLoadingHtml('Loading run details…');
    assert.match(paneHtml, /class="pane-loading-state"/);
    assert.match(paneHtml, /class="cr-pixel-mark"/);
    assert.match(paneHtml, /Loading run details…/);

    const srcDir = path.dirname(fileURLToPath(import.meta.url));
    const css = fs.readFileSync(path.resolve(srcDir, 'styles.css'), 'utf8');
    for (const token of [
      '.castrun-boot-splash',
      '.castrun-boot-splash.is-leaving',
      '.cr-splash-core',
      '.cr-splash-node-1',
      '.cr-splash-node-2',
      '.cr-splash-node-3',
      '.cr-splash-error',
      '.pane-loading-state',
      'prefers-reduced-motion: reduce',
    ]) {
      assert.ok(css.includes(token), `styles.css should define ${token}`);
    }

    const dom = parseHTML(`<!doctype html><html><body><div id="root">${renderBootSplashHtml('Init')}</div></body></html>`);
    const root = dom.document.getElementById('root')!;
    const preEl = dom.document.getElementById(BOOT_SPLASH_ID)!;
    const ctrl = createBootSplashController(root, 'Connecting…');
    assert.equal(ctrl.element, preEl, 'controller must adopt pre-rendered #castrun-boot-splash without recreating it');
    assert.equal(ctrl.isVisible(), true);
    assert.equal(preEl.querySelector('[data-splash-stage]')?.textContent, 'Connecting…');
    ctrl.destroy();
    assert.equal(dom.document.getElementById(BOOT_SPLASH_ID), null);
    assert.equal(ctrl.isVisible(), false);
  });

  it('adopts pre-rendered splash, handles detail_deferred without calling app_list_runs, dismisses splash, and defers Office mount to next rAF', async () => {
    const exports = await loadBootAppExports();
    const env = installMockDom(
      `<!doctype html><html lang="zh-CN"><body><div id="root">${renderBootSplashHtml('Pre-rendered')}</div></body></html>`,
    );
    try {
      exports.initUiI18n('zh-CN');
      const preSplashEl = env.dom.document.getElementById(BOOT_SPLASH_ID);
      assert.ok(preSplashEl, 'pre-rendered splash should exist before mount');

      const toolCalls: Array<{name: string; args: Record<string, unknown>}> = [];
      let shellMountedDuringConnect = false;
      let officeMountedDuringConnect = false;
      const run1 = makeSampleRun('run-def-1', 'Deferred Run');
      const detail1 = makeSampleDetail('run-def-1', 'Deferred Run', 'Deferred detail loaded ok');
      const cfg = normalizeMonitorConfig(
        deepMergeMonitorConfig(DEFAULT_MONITOR_CONFIG, {
          view: {auto_refresh: false, default_tab: 'timeline'},
          office: {open: true, show_external: false, fps_mode: 'static'},
        }),
      );

      const mockBridge: MonitorHostBridge = {
        hostKind: 'antigravity',
        getHandoffMode: () => 'new-session',
        async connect(callbacks) {
          shellMountedDuringConnect = Boolean(env.dom.document.querySelector('.app-shell'));
          officeMountedDuringConnect = Boolean(env.dom.document.querySelector('.office-drawer'));
          assert.equal(
            env.dom.document.getElementById(BOOT_SPLASH_ID),
            preSplashEl,
            'boot must keep the pre-rendered #castrun-boot-splash DOM node intact during connect',
          );
          callbacks.onToolResult?.({
            origin: 'antigravity',
            runs: [run1],
            selected_run_id: 'run-def-1',
            detail: null,
            detail_deferred: true,
            monitor_config: cfg,
          });
        },
        async callTool<T>(name: string, args: Record<string, unknown>): Promise<T> {
          toolCalls.push({name, args});
          if (name === 'app_get_run_detail') {
            return detail1 as T;
          }
          throw new Error(`Unexpected tool call: ${name}`);
        },
        async openFile() {
          return {ok: true};
        },
        async performHandoff() {
          return {ok: true};
        },
      };

      await exports.mountMonitorApp(mockBridge);

      // Connect ran before shell/office mount
      assert.equal(shellMountedDuringConnect, false, 'mountShell must not run before bridge.connect()');
      assert.equal(officeMountedDuringConnect, false, 'Office must not mount before bridge.connect()');

      // Only app_get_run_detail was called; app_list_runs was NOT called
      assert.deepEqual(
        toolCalls.map((c) => c.name),
        ['app_get_run_detail'],
        'detail_deferred payload should only fetch app_get_run_detail without re-calling app_list_runs',
      );
      assert.equal(toolCalls[0].args.run_id, 'run-def-1');

      // Main content is rendered and splash is leaving (same node, not recreated)
      assert.match(env.dom.document.getElementById('tab-content')?.textContent || '', /Deferred detail loaded ok/);
      assert.equal(env.dom.document.getElementById(BOOT_SPLASH_ID), preSplashEl);
      assert.equal(preSplashEl.classList.contains('is-leaving'), true);

      // Office drawer is still deferred before next animation frame
      assert.equal(
        env.dom.document.querySelector('.office-drawer'),
        null,
        'Office drawer should be deferred until after initial paint + dismiss',
      );
      assert.ok(env.rafQueue.length > 0, 'Office mount should be scheduled on requestAnimationFrame');

      // Flush next rAF -> Office drawer mounts now
      env.flushRaf();
      assert.ok(
        env.dom.document.querySelector('.office-drawer'),
        'Office drawer should mount on the next animation frame after dismiss',
      );

      // Fallback leave timer removes #castrun-boot-splash even without CSS transitionend
      await new Promise((r) => setTimeout(r, 260));
      assert.equal(env.dom.document.getElementById(BOOT_SPLASH_ID), null);
    } finally {
      env.restore();
      exports.setUiLocale('zh-CN', null);
    }
  });

  it('shows in-place splash error state on boot failure and recovers when clicking retry', async () => {
    const exports = await loadBootAppExports();
    const env = installMockDom('<!doctype html><html lang="zh-CN"><body><div id="root"></div></body></html>');
    try {
      exports.initUiI18n('zh-CN');
      let listAttempts = 0;
      const run1 = makeSampleRun('run-retry-1', 'Recovered Run');
      const detail1 = makeSampleDetail('run-retry-1', 'Recovered Run', 'Recovered after retry');
      const cfg = normalizeMonitorConfig(
        deepMergeMonitorConfig(DEFAULT_MONITOR_CONFIG, {
          view: {auto_refresh: false, default_tab: 'timeline'},
          office: {open: false, show_external: false, fps_mode: 'static'},
        }),
      );

      const mockBridge: MonitorHostBridge = {
        hostKind: 'ide',
        getHandoffMode: () => 'copy',
        async connect() {},
        async getMonitorConfig() {
          return cfg;
        },
        async callTool<T>(name: string, args: Record<string, unknown>): Promise<T> {
          if (name === 'app_list_runs') {
            listAttempts += 1;
            if (listAttempts === 1) {
              throw new Error('backend unreachable');
            }
            return {runs: [run1]} as T;
          }
          if (name === 'app_get_run_detail' && args.run_id === 'run-retry-1') {
            return detail1 as T;
          }
          return {} as T;
        },
        async openFile() {
          return {ok: true};
        },
        async performHandoff() {
          return {ok: true};
        },
      };

      await exports.mountMonitorApp(mockBridge);

      const splashEl = env.dom.document.getElementById(BOOT_SPLASH_ID);
      assert.ok(splashEl, 'boot splash should remain visible on initial error');
      assert.equal(splashEl.classList.contains('is-error'), true);
      assert.match(splashEl.textContent || '', /backend unreachable/);
      assert.equal(env.dom.document.querySelector('.app-shell'), null, 'main shell should not mount while boot failed');

      const retryBtn = splashEl.querySelector<HTMLButtonElement>('[data-splash-retry]');
      assert.ok(retryBtn, 'retry button should be present');
      retryBtn.click();

      // Wait for async retry attempt to settle
      for (let i = 0; i < 20; i++) {
        if (env.dom.document.querySelector('.app-shell')) break;
        await new Promise((r) => setTimeout(r, 10));
      }

      assert.equal(listAttempts, 2);
      assert.equal(splashEl.classList.contains('is-error'), false);
      assert.equal(splashEl.classList.contains('is-leaving'), true);
      assert.match(env.dom.document.getElementById('tab-content')?.textContent || '', /Recovered after retry/);
    } finally {
      env.restore();
      exports.setUiLocale('zh-CN', null);
    }
  });

  it('shows pane loading state only when switching run exceeds 200ms and avoids flicker on fast switches', async () => {
    const exports = await loadBootAppExports();
    const env = installMockDom('<!doctype html><html lang="zh-CN"><body><div id="root"></div></body></html>');
    try {
      exports.initUiI18n('zh-CN');
      const runs = [
        makeSampleRun('run-1', 'Run One'),
        makeSampleRun('run-2', 'Run Two Fast'),
        makeSampleRun('run-3', 'Run Three Slow'),
      ];
      const details: Record<string, ReturnType<typeof makeSampleDetail>> = {
        'run-1': makeSampleDetail('run-1', 'Run One', 'Body One'),
        'run-2': makeSampleDetail('run-2', 'Run Two Fast', 'Body Two Fast'),
        'run-3': makeSampleDetail('run-3', 'Run Three Slow', 'Body Three Slow'),
      };
      const cfg = normalizeMonitorConfig(
        deepMergeMonitorConfig(DEFAULT_MONITOR_CONFIG, {
          view: {auto_refresh: false, default_tab: 'timeline'},
          office: {open: false, show_external: false, fps_mode: 'static'},
        }),
      );

      const slowGate: {resolve: (() => void) | null} = {resolve: null};
      const mockBridge: MonitorHostBridge = {
        hostKind: 'ide',
        getHandoffMode: () => 'copy',
        async connect() {},
        async getMonitorConfig() {
          return cfg;
        },
        async callTool<T>(name: string, args: Record<string, unknown>): Promise<T> {
          if (name === 'app_list_runs') {
            return {runs} as T;
          }
          if (name === 'app_get_run_detail') {
            const id = String(args.run_id);
            if (id === 'run-2') {
              await new Promise((r) => setTimeout(r, 25));
              return details['run-2'] as T;
            }
            if (id === 'run-3') {
              await new Promise<void>((resolve) => {
                slowGate.resolve = resolve;
              });
              return details['run-3'] as T;
            }
            return details[id] as T;
          }
          return {} as T;
        },
        async openFile() {
          return {ok: true};
        },
        async performHandoff() {
          return {ok: true};
        },
      };

      await exports.mountMonitorApp(mockBridge);
      assert.match(env.dom.document.getElementById('tab-content')?.textContent || '', /Body One/);

      // 1. Fast switch (< 200ms): pane loading state must never appear
      let sawPaneLoadingDuringFastSwitch = false;
      const run2El = env.dom.document.querySelector('[data-run-id="run-2"]') as HTMLElement | null;
      assert.ok(run2El);
      run2El.click();
      for (let i = 0; i < 8; i++) {
        if (env.dom.document.querySelector('.pane-loading-state')) {
          sawPaneLoadingDuringFastSwitch = true;
        }
        await new Promise((r) => setTimeout(r, 10));
      }
      assert.equal(sawPaneLoadingDuringFastSwitch, false, 'fast run switch must not flash pane loading state');
      assert.match(env.dom.document.getElementById('tab-content')?.textContent || '', /Body Two Fast/);

      // 2. Slow switch (> 200ms): no loading immediately, appears after 200ms, clears on response
      const run3El = env.dom.document.querySelector('[data-run-id="run-3"]') as HTMLElement | null;
      assert.ok(run3El);
      run3El.click();
      await new Promise((r) => setTimeout(r, 60));
      assert.equal(
        env.dom.document.querySelector('.pane-loading-state'),
        null,
        'pane loading should not appear before 200ms threshold',
      );

      await new Promise((r) => setTimeout(r, 180));
      const loadingEl = env.dom.document.querySelector('.pane-loading-state');
      assert.ok(loadingEl, 'pane loading should appear after 200ms threshold');
      assert.ok(loadingEl.querySelector('.cr-pixel-mark'), 'pane loading should render mini pixel mark');

      assert.ok(slowGate.resolve, 'slow detail promise should be pending');
      slowGate.resolve();
      for (let i = 0; i < 20; i++) {
        if (!env.dom.document.querySelector('.pane-loading-state') &&
            (env.dom.document.getElementById('tab-content')?.textContent || '').includes('Body Three Slow')) {
          break;
        }
        await new Promise((r) => setTimeout(r, 10));
      }
      assert.equal(env.dom.document.querySelector('.pane-loading-state'), null);
      assert.match(env.dom.document.getElementById('tab-content')?.textContent || '', /Body Three Slow/);
    } finally {
      env.restore();
      exports.setUiLocale('zh-CN', null);
    }
  });
});

describe('submodules i18n (en/zh-CN)', () => {
  it('switches clipboard, diff, markdown, and bridge chrome text cleanly across locales', async () => {
    const localeCmd: HostCommand = {type: 'hostLocale', locale: 'en'};
    assert.equal(localeCmd.type, 'hostLocale');

    const prevLocale = setUiLocale('en', null);
    assert.equal(prevLocale, 'en');
    try {
      const clipRes = await copyTextToClipboard('hello');
      assert.equal(clipRes.ok, false);
      assert.equal(
        clipRes.message,
        'Automatic copy is unavailable in this environment; please select and copy manually.',
      );

      assert.equal(handoffButtonLabel('new-session'), 'New Acceptance Session');
      assert.equal(handoffButtonLabel('copy'), 'Copy Handoff Prompt');
      assert.equal(handoffButtonLabel('none'), null);

      const okBanner = formatRollbackBanner(
        parseRollbackRunResult({
          run_id: 'r1',
          ok: true,
          rolled_back_count: 2,
          results: [
            {task_id: 't1', repo: 'a', restored: true},
            {task_id: 't2', repo: 'b', restored: true},
          ],
          errors: [],
        }),
      );
      assert.equal(okBanner.tone, 'ok');
      assert.equal(
        okBanner.message,
        'Rolled back 2 repo snapshot(s) (t1/a, t2/b). Pre-rollback snapshot preserved.',
      );

      const failBanner = formatRollbackBanner(
        parseRollbackRunResult({
          run_id: 'r1',
          ok: false,
          rolled_back_count: 0,
          results: [],
          errors: [],
        }),
      );
      assert.equal(failBanner.tone, 'bad');
      assert.equal(failBanner.message, 'Rollback failed: No recoverable Checkpoint found');

      const binaryDiff = renderDiffFileCard(
        {
          oldPath: 'a.bin',
          newPath: 'a.bin',
          displayPath: 'a.bin',
          status: 'binary',
          additions: 0,
          deletions: 0,
          hunks: [],
          rawPatch: '',
        },
        {mode: 'unified', collapsed: false, absPath: '/repo/a.bin', fileKey: 'bin'},
      );
      assert.match(binaryDiff, /Binary file changed/);
      assert.match(binaryDiff, />Open</);

      const dom = parseHTML('<!doctype html><html><body></body></html>');
      configureSanitizer(dom.window);
      const md = '```ts\nconst x = 1;\n```\n\n```mermaid\ngraph TD\n  A-->B\n```';
      const enHtml = renderMarkdown(md);
      assert.match(enHtml, /aria-label="Copy code">Copy</);
      assert.match(enHtml, />Source</);
      assert.match(enHtml, /Rendering diagram…/);

      const errContainer = dom.document.createElement('div');
      errContainer.innerHTML = renderMarkdown('```mermaid\ninvalid %%% diagram\n```');
      await hydrateMermaidDiagrams(errContainer);
      assert.match(errContainer.innerHTML, /Mermaid render failed:/);

      setUiLocale('zh-CN', null);
      const zhHtml = renderMarkdown(md);
      assert.match(zhHtml, /aria-label="复制代码">复制</);
      assert.match(zhHtml, />源码</);
      assert.match(zhHtml, /正在渲染图表…/);
    } finally {
      setUiLocale('zh-CN', null);
    }
  });
});

describe('task & run token usage UI', () => {
  let cachedUsageAppPromise: Promise<{
    mountMonitorApp: (hostBridge: MonitorHostBridge) => Promise<void>;
    initUiI18n: (locale?: 'zh-CN' | 'en') => 'zh-CN' | 'en';
    setUiLocale: (locale: 'zh-CN' | 'en', doc?: Document | null) => 'zh-CN' | 'en';
  }> | null = null;

  function loadUsageAppExports() {
    if (!cachedUsageAppPromise) {
      const srcDir = path.dirname(fileURLToPath(import.meta.url));
      cachedUsageAppPromise = esbuild
        .build({
          stdin: {
            contents: `
              export {mountMonitorApp} from './app.ts';
              export {initUiI18n, setUiLocale} from './i18n/index.ts';
            `,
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
    return cachedUsageAppPromise;
  }

  it('formats token counts, USD costs, compact labels, meta pills, and task chips cleanly', () => {
    assert.equal(formatTokenCount(0), '0');
    assert.equal(formatTokenCount(950), '950');
    assert.equal(formatTokenCount(12400), '12.4k');
    assert.equal(formatTokenCount(124500), '124.5k');
    assert.equal(formatTokenCount(1_350_000), '1.35M');
    assert.equal(formatTokenCount(null), '');
    assert.equal(formatTokenCount(Number.NaN), '');

    assert.equal(formatCostUsd(0), '$0.00');
    assert.equal(formatCostUsd(0.18), '$0.18');
    assert.equal(formatCostUsd(0.0042), '$0.0042');
    assert.equal(formatCostUsd(null), '');
    assert.equal(formatCostUsd(-1), '');

    assert.equal(hasTaskTokenUsage(null), false);
    assert.equal(hasTaskTokenUsage({}), false);
    assert.equal(hasTaskTokenUsage({acp_unavailable: true}), false);
    assert.equal(hasTaskTokenUsage({input_tokens: true as unknown as number}), false);
    assert.equal(hasTaskTokenUsage({input_tokens: 1000, output_tokens: 200}), true);

    assert.equal(
      formatUsageCompactLabel({total_tokens: 124500, total_cost_usd: 0.18}),
      '124.5k tok · $0.18',
    );
    assert.equal(
      formatUsageCompactLabel({input_tokens: 10000, output_tokens: 2400}),
      '12.4k tok',
    );
    assert.equal(formatUsageCompactLabel({acp_unavailable: true}), '');

    setUiLocale('zh-CN', null);
    const withUsageDesc = buildTaskMetaDescriptors({
      worker: 'claude',
      usage: {total_tokens: 124500, total_cost_usd: 0.18},
    });
    assert.deepEqual(
      withUsageDesc.map((d) => ({key: d.key, tone: d.tone, defaultOpen: d.defaultOpen, label: d.label})),
      [{key: 'usage', tone: 'info', defaultOpen: false, label: '124.5k tok · $0.18'}],
    );

    const unavailableDesc = buildTaskMetaDescriptors({
      worker: 'codebuddy',
      usage: {acp_unavailable: true},
    });
    assert.deepEqual(
      unavailableDesc.map((d) => ({key: d.key, tone: d.tone, defaultOpen: d.defaultOpen, label: d.label})),
      [{key: 'usage', tone: 'muted', defaultOpen: false, label: '用量 N/A'}],
    );

    setUiLocale('en', null);
    try {
      const enUnavailableDesc = buildTaskMetaDescriptors({
        worker: 'codebuddy',
        usage: {acp_unavailable: true},
      });
      assert.equal(enUnavailableDesc[0]?.label, 'Usage N/A');
    } finally {
      setUiLocale('zh-CN', null);
    }

    const chipWithUsage = renderTaskChipHtml(
      {
        task_id: 't-usage',
        worker: 'claude',
        model: 'sonnet',
        elapsed_seconds: 15,
        usage: {total_tokens: 124000, total_cost_usd: 0.18},
      },
      {active: true, statusHtml: '<span class="status-inline">completed</span>'},
    );
    assert.match(chipWithUsage, /<span class="task-chip-usage">124k<\/span>/);
    assert.match(chipWithUsage, /title="t-usage \(claude · sonnet · 124k tok · \$0\.18 · 15s\)"/);

    const chipWithoutUsage = renderTaskChipHtml(
      {
        task_id: 't-empty',
        worker: 'codebuddy',
        model: 'glm',
        elapsed_seconds: 9,
        usage: {acp_unavailable: true},
      },
      {active: false, statusHtml: '<span class="status-inline">completed</span>'},
    );
    assert.doesNotMatch(chipWithoutUsage, /task-chip-usage/);
  });

  it('renders task usage detail card, acp_unavailable state, multi-round attempts, and run header summary popover', async () => {
    const exports = await loadUsageAppExports();
    const dom = parseHTML('<!doctype html><html lang="zh-CN"><body><div id="root"></div></body></html>');
    const win = dom.window as unknown as Record<string, unknown>;
    win.matchMedia = () => ({
      matches: true,
      media: '',
      addEventListener() {},
      removeEventListener() {},
    });
    win.requestAnimationFrame = () => 0;
    win.cancelAnimationFrame = () => {};
    win.setTimeout = setTimeout;
    win.clearTimeout = clearTimeout;
    win.innerHeight = 900;
    win.innerWidth = 1280;
    win.location = {protocol: 'https:', hostname: 'localhost', search: ''};

    const origCreateElement = dom.document.createElement.bind(dom.document);
    dom.document.createElement = ((tag: string, ...rest: unknown[]) => {
      const el = (origCreateElement as (t: string, ...r: unknown[]) => HTMLElement)(tag, ...rest);
      if (tag.toLowerCase() === 'canvas') {
        (el as unknown as {getContext?: () => null}).getContext = () => null;
      }
      return el;
    }) as typeof dom.document.createElement;

    const savedGlobals = {
      window: (globalThis as Record<string, unknown>).window,
      document: (globalThis as Record<string, unknown>).document,
      requestAnimationFrame: (globalThis as Record<string, unknown>).requestAnimationFrame,
      cancelAnimationFrame: (globalThis as Record<string, unknown>).cancelAnimationFrame,
      MutationObserver: (globalThis as Record<string, unknown>).MutationObserver,
      ResizeObserver: (globalThis as Record<string, unknown>).ResizeObserver,
    };

    (globalThis as Record<string, unknown>).window = win;
    (globalThis as Record<string, unknown>).document = dom.document;
    (globalThis as Record<string, unknown>).requestAnimationFrame = () => 0;
    (globalThis as Record<string, unknown>).cancelAnimationFrame = () => {};
    (globalThis as Record<string, unknown>).MutationObserver = undefined;
    (globalThis as Record<string, unknown>).ResizeObserver = undefined;

    try {
      exports.initUiI18n('zh-CN');
      const cfg = normalizeMonitorConfig(
        deepMergeMonitorConfig(DEFAULT_MONITOR_CONFIG, {
          appearance: {language: 'zh-CN'},
          view: {auto_refresh: false, default_tab: 'timeline'},
          office: {open: false, show_external: false, fps_mode: 'static'},
        }),
      );

      const runUsageSummary = {
        has_usage: true,
        tasks_total: 4,
        tasks_with_usage: 3,
        tasks_unavailable: 1,
        totals: {
          input_tokens: 180000,
          cache_read_input_tokens: 90000,
          cache_creation_input_tokens: 12000,
          output_tokens: 24400,
          thinking_tokens: 6000,
          reasoning_tokens: 0,
          total_tokens: 312400,
          total_cost_usd: 0.45,
          num_turns: 11,
        },
        by_worker: [
          {
            worker: 'claude',
            model: 'sonnet',
            tasks: 2,
            input_tokens: 120000,
            cache_read_input_tokens: 80000,
            cache_creation_input_tokens: 12000,
            output_tokens: 16000,
            thinking_tokens: 6000,
            reasoning_tokens: 0,
            total_tokens: 234000,
            total_cost_usd: 0.35,
          },
          {
            worker: 'codex',
            model: 'gpt-5',
            tasks: 1,
            input_tokens: 60000,
            cache_read_input_tokens: 10000,
            cache_creation_input_tokens: 0,
            output_tokens: 8400,
            thinking_tokens: 0,
            reasoning_tokens: 0,
            total_tokens: 78400,
            total_cost_usd: 0.1,
          },
          {
            worker: 'codebuddy',
            model: 'glm-4.7',
            tasks: 1,
            input_tokens: 0,
            cache_read_input_tokens: 0,
            cache_creation_input_tokens: 0,
            output_tokens: 0,
            thinking_tokens: 0,
            reasoning_tokens: 0,
            total_tokens: 0,
            total_cost_usd: 0,
          },
        ],
      };

      const mockRun = {
        run_id: 'run-usage-1',
        run_name: 'Usage Telemetry Run',
        status: 'completed',
        created_at: '2026-12-26T00:00:00Z',
        updated_at: '2026-12-26T00:05:00Z',
        runner_alive: false,
        task_count: 2,
        completed_count: 2,
        failed_count: 0,
        workers: ['claude', 'codebuddy'],
        project_key: 'demo-proj',
        project_label: 'Demo Project',
        project_path: '/tmp/demo-proj',
        usage_summary: {
          has_usage: true,
          tasks_with_usage: 3,
          tasks_total: 4,
          totals: runUsageSummary.totals,
        },
      };

      const mockDetail = {
        run_id: 'run-usage-1',
        run_name: 'Usage Telemetry Run',
        status: 'completed',
        runner_pid: null,
        runner_alive: false,
        project_key: 'demo-proj',
        project_label: 'Demo Project',
        project_path: '/tmp/demo-proj',
        usage_summary: runUsageSummary,
        tasks: [
          {
            task_id: 't-rich-usage',
            status: 'completed',
            worker: 'claude',
            model: 'sonnet',
            track: 'code',
            isolation: 'worktree',
            elapsed_seconds: 34.5,
            session_id: 'sess-1',
            fallback_from: null,
            changed_files: {},
            out_of_bounds_files: {},
            read_repo_violations: {},
            verify_cmd: null,
            verify_exit_code: null,
            verify_output: '',
            attempts: [
              {
                worker: 'claude',
                model: 'sonnet',
                duration_seconds: 12.2,
                ok: false,
                retry_reason: 'transient_network',
                usage: {input_tokens: 20000, output_tokens: 2500, total_tokens: 22500, total_cost_usd: 0.04},
              },
              {
                worker: 'claude',
                model: 'sonnet',
                duration_seconds: 22.3,
                ok: true,
                resumed: true,
                usage: {input_tokens: 80000, output_tokens: 22000, total_tokens: 102000, total_cost_usd: 0.14},
              },
            ],
            usage: {
              input_tokens: 100000,
              cache_read_input_tokens: 45000,
              cache_creation_input_tokens: 6000,
              output_tokens: 24500,
              thinking_tokens: 3200,
              reasoning_tokens: 800,
              total_tokens: 124500,
              total_cost_usd: 0.18,
              num_turns: 6,
              usage_source: 'codebuddy_session_jsonl',
            },
            error: null,
            response_summary: 'Done',
            repo_roots: {repo: '/tmp/demo-proj'},
            has_diff: false,
            timeline: [],
          },
          {
            task_id: 't-acp-na',
            status: 'completed',
            worker: 'codebuddy',
            model: 'glm-4.7',
            track: 'code',
            isolation: 'worktree',
            elapsed_seconds: 18,
            session_id: 'sess-2',
            fallback_from: null,
            changed_files: {},
            out_of_bounds_files: {},
            read_repo_violations: {},
            verify_cmd: null,
            verify_exit_code: null,
            verify_output: '',
            attempts: [],
            usage: {acp_unavailable: true},
            error: null,
            response_summary: 'Done without usage',
            repo_roots: {repo: '/tmp/demo-proj'},
            has_diff: false,
            timeline: [],
          },
        ],
      };

      const mockBridge: MonitorHostBridge = {
        hostKind: 'ide',
        getHandoffMode: () => 'copy',
        async connect() {},
        async getMonitorConfig() {
          return cfg;
        },
        async callTool<T>(name: string, args: Record<string, unknown>): Promise<T> {
          if (name === 'app_list_runs') {
            return {runs: [mockRun]} as T;
          }
          if (name === 'app_get_run_detail' && args.run_id === 'run-usage-1') {
            return mockDetail as T;
          }
          return {} as T;
        },
        async openFile() {
          return {ok: true};
        },
        async performHandoff() {
          return {ok: true};
        },
      };

      await exports.mountMonitorApp(mockBridge);

      // 1. Run header token summary badge & worker:model breakdown popover
      const metaGroup = dom.document.querySelector('.run-header-meta-group');
      assert.ok(metaGroup, 'run-header-meta-group should exist');
      const runBadgeBtn = metaGroup.querySelector<HTMLButtonElement>('[data-toggle-run-usage]');
      assert.ok(runBadgeBtn, 'run-usage-badge button should render in run-header-meta-group');
      assert.equal(runBadgeBtn.getAttribute('aria-expanded'), 'false');
      assert.match(runBadgeBtn.textContent || '', /312\.4k tok · \$0\.45 · 3\/4/);

      runBadgeBtn.click();
      const wrapAfterOpen = dom.document.querySelector('.run-usage-wrap');
      assert.ok(wrapAfterOpen, 'run-usage-wrap should exist');
      assert.equal(wrapAfterOpen.classList.contains('is-open'), true, 'clicking run usage badge should open popover');
      const popover = wrapAfterOpen.querySelector('.run-usage-popover');
      assert.ok(popover, 'run-usage-popover should exist');
      const popoverText = popover.textContent || '';
      assert.match(popoverText, /覆盖 3\/4 任务/);
      assert.match(popoverText, /1 项不可用/);
      assert.match(popoverText, /claude:sonnet/);
      assert.match(popoverText, /234k tok · \$0\.35/);
      assert.match(popoverText, /codex:gpt-5/);
      assert.match(popoverText, /78\.4k tok · \$0\.10/);
      assert.match(popoverText, /codebuddy:glm-4\.7/);
      assert.match(popoverText, /用量 N\/A/);

      // 2. Task chips: compact token shown for t-rich-usage, omitted for t-acp-na
      const chipRich = dom.document.querySelector('[data-task-id="t-rich-usage"]');
      const chipNa = dom.document.querySelector('[data-task-id="t-acp-na"]');
      assert.ok(chipRich, 't-rich-usage chip should exist');
      assert.ok(chipRich.querySelector('.task-chip-usage'));
      assert.equal(chipRich.querySelector('.task-chip-usage')?.textContent, '124.5k');
      assert.equal(chipNa?.querySelector('.task-chip-usage'), null);

      // 3. Task 1 usage pill collapsed by default, expands into full detail + attempts table
      const usagePill1 = dom.document.querySelector<HTMLButtonElement>('[data-task-meta-key="usage"]');
      assert.ok(usagePill1, 'usage pill should render for task with usage');
      assert.equal(usagePill1.getAttribute('aria-expanded'), 'false');
      assert.match(usagePill1.textContent || '', /124\.5k tok · \$0\.18/);
      assert.equal(dom.document.querySelector('[data-task-meta-card="usage"]'), null);

      usagePill1.click();
      const usageCard1 = dom.document.querySelector('[data-task-meta-card="usage"]');
      assert.ok(usageCard1, 'clicking usage pill should expand usage detail card');
      assert.equal(usageCard1.getAttribute('data-usage-state'), 'available');
      for (const metricKey of [
        'input',
        'cache_read',
        'cache_write',
        'output',
        'thinking',
        'reasoning',
        'total',
        'cost',
        'turns',
        'source',
      ]) {
        assert.ok(
          usageCard1.querySelector(`[data-usage-metric="${metricKey}"]`),
          `usage card should render metric ${metricKey}`,
        );
      }
      const card1Text = usageCard1.textContent || '';
      assert.match(card1Text, /100k/);
      assert.match(card1Text, /45k/);
      assert.match(card1Text, /6k/);
      assert.match(card1Text, /24\.5k/);
      assert.match(card1Text, /3\.2k/);
      assert.match(card1Text, /800/);
      assert.match(card1Text, /124\.5k/);
      assert.match(card1Text, /\$0\.18/);
      assert.match(card1Text, /codebuddy_session_jsonl/);

      const attemptRows = usageCard1.querySelectorAll('.usage-attempts-table tbody tr');
      assert.equal(attemptRows.length, 2, 'multi-round attempts table should render 2 rows');
      assert.match(attemptRows[0].textContent || '', /22\.5k tok · \$0\.04/);
      assert.match(attemptRows[0].textContent || '', /重试/);
      assert.match(attemptRows[0].textContent || '', /失败/);
      assert.match(attemptRows[1].textContent || '', /102k tok · \$0\.14/);
      assert.match(attemptRows[1].textContent || '', /续跑/);

      // 4. Switch to Task 2 (acp_unavailable): muted pill collapsed by default, expands into acp_unavailable card
      (chipNa as HTMLElement).click();
      const usagePill2 = dom.document.querySelector<HTMLButtonElement>('[data-task-meta-key="usage"]');
      assert.ok(usagePill2, 'usage pill should render for acp_unavailable task');
      assert.equal(usagePill2.classList.contains('is-muted'), true);
      assert.equal(usagePill2.getAttribute('aria-expanded'), 'false');
      assert.match(usagePill2.textContent || '', /用量 N\/A/);

      usagePill2.click();
      const usageCard2 = dom.document.querySelector('[data-task-meta-card="usage"]');
      assert.ok(usageCard2, 'clicking acp_unavailable usage pill should expand muted card');
      assert.equal(usageCard2.classList.contains('is-muted'), true);
      assert.equal(usageCard2.getAttribute('data-usage-state'), 'acp_unavailable');
      assert.match(usageCard2.textContent || '', /ACP 运行器未返回 Token 用量/);
    } finally {
      (globalThis as Record<string, unknown>).window = savedGlobals.window;
      (globalThis as Record<string, unknown>).document = savedGlobals.document;
      (globalThis as Record<string, unknown>).requestAnimationFrame = savedGlobals.requestAnimationFrame;
      (globalThis as Record<string, unknown>).cancelAnimationFrame = savedGlobals.cancelAnimationFrame;
      (globalThis as Record<string, unknown>).MutationObserver = savedGlobals.MutationObserver;
      (globalThis as Record<string, unknown>).ResizeObserver = savedGlobals.ResizeObserver;
      exports.setUiLocale('zh-CN', null);
    }
  });
});

describe('needs_input monitor banner and interactive card', () => {
  let cachedAppPromise: Promise<{
    mountMonitorApp: (hostBridge: MonitorHostBridge) => Promise<void>;
    initUiI18n: (locale?: 'zh-CN' | 'en') => 'zh-CN' | 'en';
    setUiLocale: (locale: 'zh-CN' | 'en', doc?: Document | null) => 'zh-CN' | 'en';
  }> | null = null;

  function loadNeedsInputAppExports() {
    if (!cachedAppPromise) {
      const srcDir = path.dirname(fileURLToPath(import.meta.url));
      cachedAppPromise = esbuild
        .build({
          stdin: {
            contents: `
              export {mountMonitorApp} from './app.ts';
              export {initUiI18n, setUiLocale} from './i18n/index.ts';
            `,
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
    return cachedAppPromise;
  }

  function setupLinkedomEnv() {
    const dom = parseHTML('<!doctype html><html lang="zh-CN"><body><div id="root"></div></body></html>');
    const win = dom.window as unknown as Record<string, unknown>;
    win.matchMedia = () => ({
      matches: true,
      media: '',
      addEventListener() {},
      removeEventListener() {},
    });
    win.requestAnimationFrame = () => 0;
    win.cancelAnimationFrame = () => {};
    const realSetTimeout = globalThis.setTimeout;
    const realClearTimeout = globalThis.clearTimeout;
    const timers = new Set<ReturnType<typeof setTimeout>>();
    win.setTimeout = ((fn: (...args: unknown[]) => void, ms?: number, ...args: unknown[]) => {
      const id = realSetTimeout(() => {
        timers.delete(id);
        fn(...args);
      }, ms);
      timers.add(id);
      return id;
    }) as typeof setTimeout;
    win.clearTimeout = ((id?: ReturnType<typeof setTimeout>) => {
      if (id !== undefined) {
        timers.delete(id);
        realClearTimeout(id);
      }
    }) as typeof clearTimeout;
    win.innerHeight = 900;
    win.innerWidth = 1280;
    win.location = {protocol: 'https:', hostname: 'localhost', search: ''};

    const origCreateElement = dom.document.createElement.bind(dom.document);
    dom.document.createElement = ((tag: string, ...rest: unknown[]) => {
      const el = (origCreateElement as (t: string, ...r: unknown[]) => HTMLElement)(tag, ...rest);
      if (tag.toLowerCase() === 'canvas') {
        (el as unknown as {getContext?: () => null}).getContext = () => null;
      }
      return el;
    }) as typeof dom.document.createElement;

    const savedGlobals = {
      window: (globalThis as Record<string, unknown>).window,
      document: (globalThis as Record<string, unknown>).document,
      requestAnimationFrame: (globalThis as Record<string, unknown>).requestAnimationFrame,
      cancelAnimationFrame: (globalThis as Record<string, unknown>).cancelAnimationFrame,
      MutationObserver: (globalThis as Record<string, unknown>).MutationObserver,
      ResizeObserver: (globalThis as Record<string, unknown>).ResizeObserver,
    };

    (globalThis as Record<string, unknown>).window = win;
    (globalThis as Record<string, unknown>).document = dom.document;
    (globalThis as Record<string, unknown>).requestAnimationFrame = () => 0;
    (globalThis as Record<string, unknown>).cancelAnimationFrame = () => {};
    (globalThis as Record<string, unknown>).MutationObserver = undefined;
    (globalThis as Record<string, unknown>).ResizeObserver = undefined;

    return {
      dom,
      restore() {
        for (const id of timers) realClearTimeout(id);
        timers.clear();
        (globalThis as Record<string, unknown>).window = savedGlobals.window;
        (globalThis as Record<string, unknown>).document = savedGlobals.document;
        (globalThis as Record<string, unknown>).requestAnimationFrame = savedGlobals.requestAnimationFrame;
        (globalThis as Record<string, unknown>).cancelAnimationFrame = savedGlobals.cancelAnimationFrame;
        (globalThis as Record<string, unknown>).MutationObserver = savedGlobals.MutationObserver;
        (globalThis as Record<string, unknown>).ResizeObserver = savedGlobals.ResizeObserver;
      },
    };
  }

  it('defines light/dark amber theme variables and interactive question card styles in styles.css and avoids bare Chinese in app.ts', () => {
    const srcDir = path.dirname(fileURLToPath(import.meta.url));
    const css = fs.readFileSync(path.resolve(srcDir, 'styles.css'), 'utf8');
    const appSrc = fs.readFileSync(path.resolve(srcDir, 'app.ts'), 'utf8');

    assert.match(css, /--ad-amber:\s*#b45309/);
    assert.match(css, /:root\[data-theme="dark"\][\s\S]*?--ad-amber:\s*#fbbf24/);
    for (const selector of [
      '.status-inline.is-needs-input',
      '.needs-input-banner',
      '.needs-input-card',
      '.needs-input-option.is-selected',
      '.needs-input-rec-badge',
      '.needs-input-textarea',
      '.needs-input-send-btn',
    ]) {
      assert.ok(css.includes(selector), `styles.css should define ${selector}`);
    }
    assert.doesNotMatch(appSrc, /[\u4e00-\u9fff]/, 'app.ts must not contain bare Chinese characters');
  });

  it('renders banner + interactive question card, preserves drafts across re-renders, escapes XSS, and dispatches replyTask for send and abort', async () => {
    const exports = await loadNeedsInputAppExports();
    const env = setupLinkedomEnv();
    const {dom} = env;

    try {
      exports.initUiI18n('zh-CN');
      const cfg = normalizeMonitorConfig(
        deepMergeMonitorConfig(DEFAULT_MONITOR_CONFIG, {
          appearance: {language: 'zh-CN'},
          view: {auto_refresh: false, default_tab: 'timeline'},
          office: {open: false, show_external: false, fps_mode: 'static'},
        }),
      );

      let hostCallbacks: HostAppCallbacks = {};
      const replyCalls: Array<{runId: string; taskId: string; payload: ReplyTaskPayload}> = [];
      let nextReplyBehavior: 'ok' | 'fail' = 'ok';
      let detailFetchCount = 0;

      const makeDetail = (t2Status: 'needs_input' | 'running' | 'failed') => ({
        run_id: 'run-ask-1',
        run_name: 'Interactive Ask Run',
        status: t2Status === 'needs_input' ? 'needs_input' : t2Status,
        runner_pid: null,
        runner_alive: false,
        needs_input_count: t2Status === 'needs_input' ? 2 : 1,
        project_key: 'demo-proj',
        project_label: 'Demo Project',
        project_path: '/tmp/demo-proj',
        tasks: [
          {
            task_id: 't-normal',
            status: 'completed',
            worker: 'claude',
            model: 'sonnet',
            track: 'code',
            isolation: 'worktree',
            elapsed_seconds: 10,
            session_id: null,
            fallback_from: null,
            changed_files: {},
            out_of_bounds_files: {},
            read_repo_violations: {},
            verify_cmd: null,
            verify_exit_code: null,
            verify_output: '',
            attempts: [],
            usage: {},
            error: null,
            response_summary: 'done',
            repo_roots: {repo: '/tmp/demo-proj'},
            has_diff: false,
            timeline: [],
          },
          {
            task_id: 't-ask-1',
            status: t2Status,
            worker: 'codex',
            model: 'gpt-5',
            track: 'code',
            isolation: 'worktree',
            elapsed_seconds: 22,
            session_id: 'sess-ask-1',
            fallback_from: null,
            changed_files: {},
            out_of_bounds_files: {},
            read_repo_violations: {},
            verify_cmd: null,
            verify_exit_code: null,
            verify_output: '',
            attempts: [],
            usage: {},
            error: null,
            response_summary: '',
            repo_roots: {repo: '/tmp/demo-proj'},
            has_diff: false,
            pending_question:
              t2Status === 'needs_input'
                ? {
                    ask_id: 'ask-001',
                    round: 2,
                    question: 'Should we enable <script>alert(1)</script> cache?',
                    context: 'Context with <img src=x onerror=alert(2)> detail',
                    options: [
                      {id: 'A', label: 'Use Redis <b>cluster</b>', recommended: true},
                      {id: 'B', label: 'In-memory LRU'},
                    ],
                    allow_free_text: true,
                    asked_at: '2026-12-27T12:00:00Z',
                  }
                : null,
            ask_history: [
              {
                ask_id: 'ask-000',
                round: 1,
                question: 'Initial schema choice?',
                options: [{id: 'A', label: 'Postgres'}],
                allow_free_text: true,
                selected_option: 'A',
                answer: 'Keep indexes tight',
              },
            ],
            timeline: [],
          },
          {
            task_id: 't-ask-strict',
            status: 'needs_input',
            worker: 'claude',
            model: 'sonnet',
            track: 'code',
            isolation: 'worktree',
            elapsed_seconds: 5,
            session_id: 'sess-ask-2',
            fallback_from: null,
            changed_files: {},
            out_of_bounds_files: {},
            read_repo_violations: {},
            verify_cmd: null,
            verify_exit_code: null,
            verify_output: '',
            attempts: [],
            usage: {},
            error: null,
            response_summary: '',
            repo_roots: {repo: '/tmp/demo-proj'},
            has_diff: false,
            pending_question: {
              ask_id: 'ask-002',
              round: 1,
              question: 'Pick deployment target',
              options: [
                {id: 'staging', label: 'Staging', recommended: true},
                {id: 'prod', label: 'Production'},
              ],
              allow_free_text: false,
            },
            ask_history: [],
            timeline: [],
          },
        ],
      });

      let currentT2Status: 'needs_input' | 'running' | 'failed' = 'needs_input';

      const mockBridge: MonitorHostBridge = {
        hostKind: 'antigravity',
        getHandoffMode: () => 'copy',
        async connect(cbs) {
          hostCallbacks = cbs;
        },
        async getMonitorConfig() {
          return cfg;
        },
        async callTool<T>(name: string, args: Record<string, unknown>): Promise<T> {
          if (name === 'app_list_runs') {
            return {
              runs: [
                {
                  run_id: 'run-ask-1',
                  run_name: 'Interactive Ask Run',
                  status: currentT2Status === 'needs_input' ? 'needs_input' : currentT2Status,
                  created_at: '2026-12-27T12:00:00Z',
                  updated_at: '2026-12-27T12:05:00Z',
                  runner_alive: false,
                  task_count: 3,
                  completed_count: 1,
                  failed_count: 0,
                  needs_input_count: currentT2Status === 'needs_input' ? 2 : 1,
                  workers: ['claude', 'codex'],
                  project_key: 'demo-proj',
                  project_label: 'Demo Project',
                  project_path: '/tmp/demo-proj',
                },
              ],
            } as T;
          }
          if (name === 'app_get_run_detail' && args.run_id === 'run-ask-1') {
            detailFetchCount += 1;
            return makeDetail(currentT2Status) as T;
          }
          return {} as T;
        },
        async replyTask(runId: string, taskId: string, payload: ReplyTaskPayload): Promise<ReplyTaskResult> {
          replyCalls.push({runId, taskId, payload});
          if (nextReplyBehavior === 'fail') {
            return {
              ok: false,
              run_id: runId,
              task_id: taskId,
              action: 'reply',
              status: 'needs_input',
              error: 'Writes are currently paused',
            };
          }
          if (taskId === 't-ask-1') {
            currentT2Status = payload.abort ? 'failed' : 'running';
          }
          return {
            ok: true,
            run_id: runId,
            task_id: taskId,
            action: payload.abort ? 'abort' : 'reply',
            status: payload.abort ? 'failed' : 'running',
          };
        },
        async openFile() {
          return {ok: true};
        },
        async performHandoff() {
          return {ok: true};
        },
      };

      await exports.mountMonitorApp(mockBridge);

      // 1. Sidebar & run header needs_input badge + pinned banner
      const sidebarItem = dom.document.querySelector('.run-item[data-run-id="run-ask-1"]');
      assert.ok(sidebarItem?.classList.contains('is-needs-input'));
      assert.match(sidebarItem?.textContent || '', /待决策/);

      const banner = dom.document.querySelector('.needs-input-banner');
      assert.ok(banner, 'pinned needs-input banner should render in run header');
      assert.match(banner.textContent || '', /2 个任务等待你的决策/);
      const bannerTaskBtns = banner.querySelectorAll<HTMLButtonElement>('[data-focus-needs-input-task]');
      assert.equal(bannerTaskBtns.length, 2);

      // Initially t-normal is selected so no pending question card yet; clicking banner button focuses t-ask-1
      assert.equal(dom.document.querySelector('.needs-input-card'), null);
      bannerTaskBtns[0].click();

      const card = dom.document.querySelector('.needs-input-card');
      assert.ok(card, 'needs-input interactive card should render for t-ask-1');
      assert.match(card.textContent || '', /第 2 轮/);

      // 2. XSS escaping check in question, context, and option label
      assert.equal(card.querySelector('script'), null, 'script tag in question must be escaped');
      assert.equal(card.querySelector('img'), null, 'img tag in context must be escaped');
      assert.equal(card.querySelector('b'), null, 'html tag in option label must be escaped');
      assert.match(card.innerHTML, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
      assert.match(card.innerHTML, /&lt;img src=x onerror=alert\(2\)&gt;/);

      // Recommended badge present on option A only
      const optA = card.querySelector<HTMLButtonElement>('[data-needs-input-option="A"]');
      const optB = card.querySelector<HTMLButtonElement>('[data-needs-input-option="B"]');
      assert.ok(optA && optB);
      assert.ok(optA.querySelector('.needs-input-rec-badge'));
      assert.equal(optB.querySelector('.needs-input-rec-badge'), null);

      // 3. Select option A, type free text, verify draft survives re-render (host configUpdated + task switch round-trip)
      optA.click();
      const optAAfterSelect = dom.document.querySelector<HTMLButtonElement>('[data-needs-input-option="A"]');
      assert.equal(optAAfterSelect?.classList.contains('is-selected'), true);
      assert.equal(optAAfterSelect?.getAttribute('aria-pressed'), 'true');

      const textarea = dom.document.querySelector<HTMLTextAreaElement>('textarea[data-needs-input-answer]');
      assert.ok(textarea);
      textarea.value = 'Use Redis with 10m TTL';
      textarea.dispatchEvent(new dom.window.Event('input', {bubbles: true}));

      // Trigger re-render via host configUpdated (e.g. polling/locale/config sync)
      hostCallbacks.onHostCommand?.({type: 'configUpdated', config: cfg});
      assert.equal(
        dom.document.querySelector<HTMLTextAreaElement>('textarea[data-needs-input-answer]')?.value,
        'Use Redis with 10m TTL',
      );
      assert.equal(
        dom.document.querySelector<HTMLButtonElement>('[data-needs-input-option="A"]')?.classList.contains('is-selected'),
        true,
      );

      // Switch to t-ask-strict and verify allow_free_text === false disables textarea and blocks empty submit
      const strictBannerBtn = dom.document.querySelector<HTMLButtonElement>(
        '[data-focus-needs-input-task="t-ask-strict"]',
      );
      strictBannerBtn?.click();
      const strictTextarea = dom.document.querySelector<HTMLTextAreaElement>('textarea[data-needs-input-answer]');
      assert.equal(strictTextarea?.disabled, true);
      assert.match(dom.document.querySelector('.needs-input-free-disabled')?.textContent || '', /仅允许选择上方选项/);
      dom.document.querySelector<HTMLButtonElement>('[data-needs-input-send]')?.click();
      assert.equal(replyCalls.length, 0, 'empty submit on strict options must not call replyTask');
      assert.match(dom.document.querySelector('.needs-input-error')?.textContent || '', /请选择一个选项/);

      // Switch back to t-ask-1 and confirm draft + selection are still preserved
      dom.document.querySelector<HTMLButtonElement>('[data-focus-needs-input-task="t-ask-1"]')?.click();
      assert.equal(
        dom.document.querySelector<HTMLTextAreaElement>('textarea[data-needs-input-answer]')?.value,
        'Use Redis with 10m TTL',
      );
      assert.equal(
        dom.document.querySelector<HTMLButtonElement>('[data-needs-input-option="A"]')?.classList.contains('is-selected'),
        true,
      );

      // 4. Failure preserves user draft & selection and renders error
      nextReplyBehavior = 'fail';
      dom.document.querySelector<HTMLButtonElement>('[data-needs-input-send]')?.click();
      await new Promise((r) => setTimeout(r, 10));
      assert.equal(replyCalls.length, 1);
      assert.deepEqual(replyCalls[0], {
        runId: 'run-ask-1',
        taskId: 't-ask-1',
        payload: {option_id: 'A', answer: 'Use Redis with 10m TTL'},
      });
      assert.match(dom.document.querySelector('.needs-input-error')?.textContent || '', /Writes are currently paused/);
      assert.equal(
        dom.document.querySelector<HTMLTextAreaElement>('textarea[data-needs-input-answer]')?.value,
        'Use Redis with 10m TTL',
      );

      // 5. Success dispatches replyTask with option_id + answer and refreshes run detail
      nextReplyBehavior = 'ok';
      const fetchesBeforeSend = detailFetchCount;
      dom.document.querySelector<HTMLButtonElement>('[data-needs-input-send]')?.click();
      await new Promise((r) => setTimeout(r, 20));
      assert.equal(replyCalls.length, 2);
      assert.deepEqual(replyCalls[1], {
        runId: 'run-ask-1',
        taskId: 't-ask-1',
        payload: {option_id: 'A', answer: 'Use Redis with 10m TTL'},
      });
      assert.ok(detailFetchCount > fetchesBeforeSend, 'successful reply should refresh run detail');
      assert.equal(dom.document.querySelector('.needs-input-card'), null, 'resolved task should hide pending question card');
      assert.match(dom.document.querySelector('.status-banner')?.textContent || '', /已回复/);

      // 6. Abort flow on t-ask-strict: arm -> confirm -> calls replyTask with {abort: true}
      dom.document.querySelector<HTMLButtonElement>('[data-focus-needs-input-task="t-ask-strict"]')?.click();
      const abortArm = dom.document.querySelector<HTMLButtonElement>('[data-needs-input-abort-arm]');
      assert.ok(abortArm);
      abortArm.click();
      assert.equal(replyCalls.length, 2, 'first click on abort must only arm confirmation');
      const abortConfirm = dom.document.querySelector<HTMLButtonElement>('[data-needs-input-abort-confirm]');
      assert.ok(abortConfirm);
      abortConfirm.click();
      await new Promise((r) => setTimeout(r, 20));
      assert.equal(replyCalls.length, 3);
      assert.deepEqual(replyCalls[2], {
        runId: 'run-ask-1',
        taskId: 't-ask-strict',
        payload: {abort: true},
      });
    } finally {
      env.restore();
      exports.setUiLocale('zh-CN', null);
    }
  });

  it('guards cross-workspace handoff with in-flight lock, warn banner + copy fallback, explicit override button, and resets on run switch', async () => {
    const exports = await loadNeedsInputAppExports();
    const env = setupLinkedomEnv();
    const {dom} = env;

    try {
      exports.initUiI18n('zh-CN');
      const cfg = normalizeMonitorConfig(
        deepMergeMonitorConfig(DEFAULT_MONITOR_CONFIG, {
          appearance: {language: 'zh-CN'},
          view: {auto_refresh: false, default_tab: 'timeline', default_scope: 'all'},
          office: {open: false, show_external: false, fps_mode: 'static'},
        }),
      );

      let hostCallbacks: HostAppCallbacks = {};
      let handoffMode: HandoffMode = 'new-session';
      let handoffCallCount = 0;
      let getHandoffCallCount = 0;
      const handoffCalls: Array<{runId: string; prompt: string; options?: HandoffOptions}> = [];
      const copiedTexts: string[] = [];
      let copyShouldSucceed = true;
      const deferredHandoff: {resolve: ((res: HandoffResult) => void) | null} = {resolve: null};
      let nextHandoffImpl: () => Promise<HandoffResult> = async () => ({
        ok: true,
        conversationId: 'conv-1',
        message: '已在项目「target-app」中新建验收会话（conv-1）。',
      });

      const runs = [
        {
          run_id: 'run-other',
          run_name: 'Other Workspace Run',
          status: 'completed',
          created_at: '2026-12-28T10:00:00Z',
          updated_at: '2026-12-28T10:05:00Z',
          runner_alive: false,
          task_count: 1,
          completed_count: 1,
          failed_count: 0,
          workers: ['codex'],
          project_key: 'proj-target',
          project_label: 'target-app',
          project_path: '/Users/demo/target-app',
        },
        {
          run_id: 'run-host',
          run_name: 'Host Workspace Run',
          status: 'completed',
          created_at: '2026-12-28T09:00:00Z',
          updated_at: '2026-12-28T09:05:00Z',
          runner_alive: false,
          task_count: 1,
          completed_count: 1,
          failed_count: 0,
          workers: ['claude'],
          project_key: 'proj-host',
          project_label: 'host-app',
          project_path: '/Users/demo/host-app',
        },
      ];

      const makeDetail = (runId: string, projectKey: string, projectLabel: string, projectPath: string) => ({
        run_id: runId,
        run_name: runId === 'run-other' ? 'Other Workspace Run' : 'Host Workspace Run',
        status: 'completed',
        runner_pid: null,
        runner_alive: false,
        project_key: projectKey,
        project_label: projectLabel,
        project_path: projectPath,
        tasks: [
          {
            task_id: 't-1',
            status: 'completed',
            worker: 'codex',
            model: 'gpt-5',
            track: 'code',
            isolation: 'worktree',
            elapsed_seconds: 3,
            session_id: null,
            fallback_from: null,
            changed_files: {},
            out_of_bounds_files: {},
            read_repo_violations: {},
            verify_cmd: null,
            verify_exit_code: 0,
            verify_output: '',
            attempts: [],
            usage: {},
            error: null,
            response_summary: 'done',
            repo_roots: {},
            has_diff: false,
            timeline: [],
          },
        ],
      });

      const details: Record<string, ReturnType<typeof makeDetail>> = {
        'run-other': makeDetail('run-other', 'proj-target', 'target-app', '/Users/demo/target-app'),
        'run-host': makeDetail('run-host', 'proj-host', 'host-app', '/Users/demo/host-app'),
      };

      const mockBridge: MonitorHostBridge = {
        hostKind: 'antigravity',
        getHandoffMode: () => handoffMode,
        async connect(callbacks) {
          hostCallbacks = callbacks;
          callbacks.onWorkspaceContext?.({
            workspaceFile: null,
            workspaceFolders: ['/Users/demo/host-app'],
            label: 'host-app',
            matchedProjectKeys: ['proj-host'],
            matchedPaths: ['/Users/demo/host-app'],
          });
        },
        async getMonitorConfig() {
          return cfg;
        },
        async callTool<T>(name: string, args: Record<string, unknown>): Promise<T> {
          if (name === 'app_list_runs') return {runs} as T;
          if (name === 'app_get_run_detail') return details[String(args.run_id)] as T;
          if (name === 'app_get_handoff') {
            getHandoffCallCount += 1;
            const rid = String(args.run_id);
            return {
              handoff_prompt: `accept ${rid}`,
              target_workspace: rid === 'run-other' ? '/Users/demo/target-app' : '/Users/demo/host-app',
              target_project_label: rid === 'run-other' ? 'target-app' : 'host-app',
              target_project_id: rid === 'run-other' ? 'pid-target' : 'pid-host',
            } as T;
          }
          return {} as T;
        },
        async openFile() {
          return {ok: true};
        },
        async copyText(text: string) {
          copiedTexts.push(text);
          return copyShouldSucceed ? {ok: true} : {ok: false, message: 'denied'};
        },
        async performHandoff(runId: string, prompt: string, options?: HandoffOptions) {
          handoffCallCount += 1;
          handoffCalls.push({runId, prompt, options});
          return nextHandoffImpl();
        },
      };

      await exports.mountMonitorApp(mockBridge);

      // 1. In-flight lock & cross-workspace mismatch (with copy fallback)
      nextHandoffImpl = () =>
        new Promise<HandoffResult>((resolve) => {
          deferredHandoff.resolve = resolve;
        });

      const acceptBtn = dom.document.querySelector<HTMLButtonElement>('#btn-accept');
      assert.ok(acceptBtn, 'accept button should be rendered for completed run');
      acceptBtn.click();
      await new Promise((r) => setTimeout(r, 5));

      const creatingBtn = dom.document.querySelector<HTMLButtonElement>('#btn-accept');
      assert.equal(creatingBtn?.disabled, true, 'accept button must be disabled while handoff is in flight');
      assert.match(creatingBtn?.textContent || '', /创建中/);

      // Rapid duplicate click while in flight must be ignored
      creatingBtn?.click();
      await new Promise((r) => setTimeout(r, 5));
      assert.equal(getHandoffCallCount, 1);
      assert.equal(handoffCallCount, 1);
      assert.deepEqual(handoffCalls[0], {
        runId: 'run-other',
        prompt: 'accept run-other',
        options: {
          isSameWorkspace: false,
          allowHostFallback: false,
          targetWorkspace: '/Users/demo/target-app',
          targetProjectLabel: 'target-app',
          hostProjectLabel: 'host-app',
        },
      });

      deferredHandoff.resolve?.({
        ok: false,
        workspaceMismatch: true,
        reason: 'ls_unreachable',
        targetProjectLabel: 'target-app',
        message: '无法在目标项目「target-app」直建验收会话（本地服务不可达）；已拦截当前工作区「host-app」误建。',
      });
      await new Promise((r) => setTimeout(r, 15));

      assert.equal(dom.document.querySelector<HTMLButtonElement>('#btn-accept')?.disabled, false);
      const warnBanner = dom.document.querySelector('.status-banner');
      assert.ok(warnBanner?.classList.contains('meta-warn'));
      assert.match(warnBanner?.textContent || '', /target-app/);
      assert.match(warnBanner?.textContent || '', /host-app/);
      assert.match(warnBanner?.textContent || '', /复制/);
      assert.deepEqual(copiedTexts, ['accept run-other']);

      const forceBtn = dom.document.querySelector<HTMLButtonElement>('[data-handoff-force-current]');
      assert.ok(forceBtn, 'secondary force-current button should appear in new-session mode on mismatch');
      assert.match(forceBtn.textContent || '', /仍在当前工作区发起/);

      // 2. Switching run resets handoffMismatchRunId (even when switching back)
      dom.document.querySelector<HTMLElement>('.run-item[data-run-id="run-host"]')?.click();
      await new Promise((r) => setTimeout(r, 15));
      assert.equal(dom.document.querySelector('[data-handoff-force-current]'), null);

      // Verify same-workspace flag is true on run-host
      nextHandoffImpl = async () => ({
        ok: true,
        conversationId: 'conv-host',
        message: '已在项目「host-app」中新建验收会话（conv-host）。',
      });
      dom.document.querySelector<HTMLButtonElement>('#btn-accept')?.click();
      await new Promise((r) => setTimeout(r, 15));
      assert.equal(handoffCalls[1].options?.isSameWorkspace, true);
      assert.equal(handoffCalls[1].options?.allowHostFallback, false);
      const okBanner = dom.document.querySelector('.status-banner');
      assert.ok(okBanner?.classList.contains('meta-ok'));
      assert.match(okBanner?.textContent || '', /host-app/);
      assert.match(okBanner?.textContent || '', /conv-host/);

      // Switch back to run-other -> mismatch button must stay cleared
      dom.document.querySelector<HTMLElement>('.run-item[data-run-id="run-other"]')?.click();
      await new Promise((r) => setTimeout(r, 15));
      assert.equal(dom.document.querySelector('[data-handoff-force-current]'), null);

      // 3. Mismatch with failed clipboard copy falls back to result.message
      copyShouldSucceed = false;
      nextHandoffImpl = async () => ({
        ok: false,
        workspaceMismatch: true,
        reason: 'project_id_unresolved',
        targetProjectLabel: 'target-app',
        message: '原始拦截提示 target-app vs host-app',
      });
      dom.document.querySelector<HTMLButtonElement>('#btn-accept')?.click();
      await new Promise((r) => setTimeout(r, 15));
      assert.match(dom.document.querySelector('.status-banner')?.textContent || '', /原始拦截提示/);
      const forceBtn2 = dom.document.querySelector<HTMLButtonElement>('[data-handoff-force-current]');
      assert.ok(forceBtn2);

      // 4. Explicit secondary confirmation calls performHandoff with allowHostFallback: true and clears button
      nextHandoffImpl = async () => ({
        ok: true,
        message: '已发起新的验收会话。',
      });
      forceBtn2.click();
      await new Promise((r) => setTimeout(r, 15));
      assert.equal(handoffCalls[3].options?.allowHostFallback, true);
      assert.equal(handoffCalls[3].options?.isSameWorkspace, false);
      assert.equal(dom.document.querySelector('[data-handoff-force-current]'), null);
      assert.ok(dom.document.querySelector('.status-banner')?.classList.contains('meta-ok'));

      // 5. Non-mismatch failure sets meta-err banner and does NOT show force-current button
      nextHandoffImpl = async () => ({
        ok: false,
        message: '宿主拒绝发起',
      });
      dom.document.querySelector<HTMLButtonElement>('#btn-accept')?.click();
      await new Promise((r) => setTimeout(r, 15));
      assert.ok(dom.document.querySelector('.status-banner')?.classList.contains('meta-err'));
      assert.match(dom.document.querySelector('.status-banner')?.textContent || '', /宿主拒绝发起/);
      assert.equal(dom.document.querySelector('[data-handoff-force-current]'), null);

      // 6. Copy mode defaults to app.banner.handoff_copied when message is absent and never shows force-current
      handoffMode = 'copy';
      nextHandoffImpl = async () => ({ok: true});
      hostCallbacks.onHostCommand?.({type: 'configUpdated', config: cfg});
      dom.document.querySelector<HTMLButtonElement>('#btn-accept')?.click();
      await new Promise((r) => setTimeout(r, 15));
      assert.ok(dom.document.querySelector('.status-banner')?.classList.contains('meta-ok'));
      assert.match(dom.document.querySelector('.status-banner')?.textContent || '', /已复制验收指令/);
      assert.equal(dom.document.querySelector('[data-handoff-force-current]'), null);

      // Copy mode mismatch also hides force-current button
      nextHandoffImpl = async () => ({
        ok: false,
        workspaceMismatch: true,
        message: 'mismatch in copy mode',
      });
      dom.document.querySelector<HTMLButtonElement>('#btn-accept')?.click();
      await new Promise((r) => setTimeout(r, 15));
      assert.equal(dom.document.querySelector('[data-handoff-force-current]'), null);
    } finally {
      env.restore();
      exports.setUiLocale('zh-CN', null);
    }
  });

  it('falls back to browser clipboard API on workspaceMismatch when bridge.copyText is absent', async () => {
    const exports = await loadNeedsInputAppExports();
    const env = setupLinkedomEnv();
    const {dom} = env;
    const savedNavDesc = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
    const browserCopied: string[] = [];

    Object.defineProperty(globalThis, 'navigator', {
      configurable: true,
      writable: true,
      value: {
        clipboard: {
          async writeText(text: string) {
            browserCopied.push(text);
          },
        },
      },
    });

    try {
      exports.initUiI18n('zh-CN');
      const cfg = normalizeMonitorConfig(
        deepMergeMonitorConfig(DEFAULT_MONITOR_CONFIG, {
          appearance: {language: 'zh-CN'},
          view: {auto_refresh: false, default_tab: 'timeline', default_scope: 'all'},
          office: {open: false, show_external: false, fps_mode: 'static'},
        }),
      );

      const mockBridge: MonitorHostBridge = {
        hostKind: 'antigravity',
        getHandoffMode: () => 'new-session',
        async connect(callbacks) {
          callbacks.onWorkspaceContext?.({
            workspaceFile: null,
            workspaceFolders: ['/Users/demo/host-app'],
            label: 'host-app',
            matchedProjectKeys: ['proj-host'],
            matchedPaths: ['/Users/demo/host-app'],
          });
        },
        async getMonitorConfig() {
          return cfg;
        },
        async callTool<T>(name: string, args: Record<string, unknown>): Promise<T> {
          if (name === 'app_list_runs') {
            return {
              runs: [
                {
                  run_id: 'run-other',
                  run_name: 'Other Workspace Run',
                  status: 'completed',
                  created_at: '2026-12-28T10:00:00Z',
                  updated_at: '2026-12-28T10:05:00Z',
                  runner_alive: false,
                  task_count: 1,
                  completed_count: 1,
                  failed_count: 0,
                  workers: ['codex'],
                  project_key: 'proj-target',
                  project_label: 'target-app',
                  project_path: '/Users/demo/target-app',
                },
              ],
            } as T;
          }
          if (name === 'app_get_run_detail' && args.run_id === 'run-other') {
            return {
              run_id: 'run-other',
              run_name: 'Other Workspace Run',
              status: 'completed',
              runner_pid: null,
              runner_alive: false,
              project_key: 'proj-target',
              project_label: 'target-app',
              project_path: '/Users/demo/target-app',
              tasks: [
                {
                  task_id: 't-1',
                  status: 'completed',
                  worker: 'codex',
                  model: 'gpt-5',
                  track: 'code',
                  isolation: 'worktree',
                  elapsed_seconds: 3,
                  session_id: null,
                  fallback_from: null,
                  changed_files: {},
                  out_of_bounds_files: {},
                  read_repo_violations: {},
                  verify_cmd: null,
                  verify_exit_code: 0,
                  verify_output: '',
                  attempts: [],
                  usage: {},
                  error: null,
                  response_summary: 'done',
                  repo_roots: {},
                  has_diff: false,
                  timeline: [],
                },
              ],
            } as T;
          }
          if (name === 'app_get_handoff') {
            return {
              handoff_prompt: 'accept run-other via browser clipboard',
              target_workspace: '/Users/demo/target-app',
              target_project_label: 'target-app',
              target_project_id: 'pid-target',
            } as T;
          }
          return {} as T;
        },
        async openFile() {
          return {ok: true};
        },
        async performHandoff() {
          return {
            ok: false,
            workspaceMismatch: true,
            reason: 'ls_unreachable',
            targetProjectLabel: 'target-app',
            message: '原始拦截提示',
          };
        },
      };

      await exports.mountMonitorApp(mockBridge);
      const acceptBtn = dom.document.querySelector<HTMLButtonElement>('#btn-accept');
      assert.ok(acceptBtn);
      acceptBtn.click();
      await new Promise((r) => setTimeout(r, 15));

      assert.deepEqual(browserCopied, ['accept run-other via browser clipboard']);
      const warnBanner = dom.document.querySelector('.status-banner');
      assert.ok(warnBanner?.classList.contains('meta-warn'));
      assert.match(warnBanner?.textContent || '', /target-app/);
      assert.match(warnBanner?.textContent || '', /host-app/);
      assert.match(warnBanner?.textContent || '', /复制/);
      assert.ok(dom.document.querySelector('[data-handoff-force-current]'));
    } finally {
      if (savedNavDesc) {
        Object.defineProperty(globalThis, 'navigator', savedNavDesc);
      } else {
        delete (globalThis as Record<string, unknown>).navigator;
      }
      env.restore();
      exports.setUiLocale('zh-CN', null);
    }
  });
});
