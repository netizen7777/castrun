import {beforeEach, describe, it} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import vm from 'node:vm';
import {parseHTML} from 'linkedom';
import {clearCopyStore, getCopyText} from './clipboard.ts';
import {
  getLoadedKatexApi,
  hydrateMathFormulas,
  resetKatexLoaderForTest,
  setKatexBundleLoader,
} from './katex.ts';
import {
  clearMarkdownCache,
  configureSanitizer,
  preprocessStreamingMarkdown,
  renderMarkdown,
  resolveInlineFilePath,
} from './markdown.ts';
import {
  clearMermaidCache,
  getMermaidThemeSig,
  hydrateMermaidDiagrams,
  readMermaidThemeVars,
  sanitizeMermaidSvg,
} from './mermaid.ts';
import {hashString, reconcileKeyedList} from './reconcile.ts';

function createTestDom() {
  return parseHTML('<!doctype html><html><body></body></html>');
}

describe('markdown + mermaid + reconcile', () => {
  let dom: ReturnType<typeof createTestDom>;

  beforeEach(() => {
    dom = createTestDom();
    configureSanitizer(dom.window);
    clearMarkdownCache();
    clearMermaidCache();
    clearCopyStore();
    resetKatexLoaderForTest();
  });

  describe('GFM markdown rendering and code blocks', () => {
    it('renders headings, lists, task lists, tables, blockquotes, and highlighted code blocks', () => {
      const md = [
        '# Title H1',
        '## Title H2',
        '### Title H3',
        '',
        '- item one',
        '- [x] done task',
        '- [ ] open task',
        '',
        '1. first',
        '2. second',
        '',
        '> quoted text',
        '',
        '| Col A | Col B |',
        '| :--- | ---: |',
        '| 1 | 2 |',
        '',
        '```ts',
        'const count: number = 42;',
        '```',
        '',
        '```',
        'plain text block',
        '```',
      ].join('\n');

      const html = renderMarkdown(md);
      const container = dom.document.createElement('div');
      container.innerHTML = html;

      assert.equal(container.querySelector('h1')?.textContent, 'Title H1');
      assert.equal(container.querySelector('h2')?.textContent, 'Title H2');
      assert.equal(container.querySelector('h3')?.textContent, 'Title H3');
      assert.ok(container.querySelector('ul'));
      assert.ok(container.querySelector('ol'));
      assert.equal(container.querySelectorAll('input[type="checkbox"]').length, 2);
      assert.ok(container.querySelector('blockquote'));
      assert.ok(container.querySelector('.md-table-wrap table'));

      const codeBlocks = container.querySelectorAll('.ad-code-block');
      assert.equal(codeBlocks.length, 2);
      assert.equal(codeBlocks[0].querySelector('.ad-code-lang')?.textContent?.trim(), 'ts');
      assert.ok(codeBlocks[0].querySelector('code.hljs'));
      assert.match(codeBlocks[0].innerHTML, /<span class="hljs-keyword">const<\/span>/);

      const copyBtn = codeBlocks[0].querySelector('[data-copy-id]');
      assert.ok(copyBtn);
      const copyId = copyBtn.getAttribute('data-copy-id') ?? '';
      assert.equal(getCopyText(copyId), 'const count: number = 42;');

      assert.equal(codeBlocks[1].querySelector('.ad-code-lang')?.textContent?.trim(), 'text');

      // Re-rendering from cache after clearCopyStore must keep copyStore populated.
      clearCopyStore();
      assert.equal(getCopyText(copyId), undefined);
      const htmlAgain = renderMarkdown(md);
      assert.equal(htmlAgain, html);
      assert.equal(getCopyText(copyId), 'const count: number = 42;');
    });
  });

  describe('LaTeX delimiters and anti-false-positive rules', () => {
    it('outputs safe pending placeholders before KaTeX loads and hydrates all 4 LaTeX delimiters to native MathML', async () => {
      const md = [
        'Inline dollar: $a^2+b^2=c^2$',
        '',
        '$$E=mc^2$$',
        '',
        'Inline paren: \\(x + y = z\\)',
        '',
        '\\[\\int_0^1 x\\,dx = \\frac{1}{2}\\]',
      ].join('\n');

      assert.equal(getLoadedKatexApi(), null);
      const pendingHtml = renderMarkdown(md);
      const container = dom.document.createElement('div');
      container.innerHTML = pendingHtml;

      const pendingNodes = container.querySelectorAll('.ad-math-pending[data-math-expr]');
      assert.equal(pendingNodes.length, 4);
      assert.equal(container.querySelectorAll('math').length, 0);
      assert.equal(pendingNodes[0].getAttribute('data-math-display'), '0');
      assert.equal(pendingNodes[1].getAttribute('data-math-display'), '1');
      assert.equal(pendingNodes[2].getAttribute('data-math-display'), '0');
      assert.equal(pendingNodes[3].getAttribute('data-math-display'), '1');
      assert.equal(pendingNodes[1].querySelector('code')?.textContent, 'E=mc^2');

      await hydrateMathFormulas(container);

      assert.ok(getLoadedKatexApi());
      assert.equal(container.querySelectorAll('.ad-math-pending').length, 0);
      const renderedNodes = container.querySelectorAll('[data-math-rendered="1"]');
      assert.equal(renderedNodes.length, 4);

      const maths = container.querySelectorAll('math');
      assert.equal(maths.length, 4);
      assert.equal(maths[1].getAttribute('display'), 'block');
      assert.equal(maths[3].getAttribute('display'), 'block');

      // Once KaTeX is loaded, subsequent renderMarkdown calls must bypass the pending cache entry.
      const syncHtml = renderMarkdown(md);
      assert.notEqual(syncHtml, pendingHtml);
      assert.match(syncHtml, /<math[\s>]/);
      assert.doesNotMatch(syncHtml, /ad-math-pending/);
    });

    it('does not invoke the KaTeX bundle loader when content has no math formulas', async () => {
      let loaderCalls = 0;
      setKatexBundleLoader(async () => {
        loaderCalls++;
        return '';
      });

      const container = dom.document.createElement('div');
      container.innerHTML = renderMarkdown('Plain markdown without any formulas.\n\n- item 1\n- item 2');

      await hydrateMathFormulas(container);
      assert.equal(loaderCalls, 0);
      assert.equal(getLoadedKatexApi(), null);
    });

    it('does not misparse currency, shell variables, inline code, escaped dollars, or fenced code', () => {
      const md = [
        'Price is $5 and $10, or $100 到 $200 and single $50.',
        'Shell vars: $HOME and $PATH and awk \'$1\' \'$2\'.',
        'Inline code `$x$` and `$$y$$`.',
        'Escaped dollars \\$y\\$ should stay literal.',
        '',
        '```bash',
        'echo $$a+b$$ $HOME',
        '```',
      ].join('\n');

      const html = renderMarkdown(md);
      assert.doesNotMatch(html, /<math[\s>]/i);
      assert.doesNotMatch(html, /ad-math-pending|data-math-expr/);
      assert.match(html, /\$5 and \$10/);
      assert.match(html, /\$100 到 \$200/);
      assert.match(html, /\$HOME/);
      assert.match(html, /<code>\$x\$<\/code>/);
      assert.match(html, /\$y\$/);
    });
  });

  describe('streaming unclosed fence tolerance', () => {
    it('closes unclosed code fences cleanly when streaming', () => {
      const res = preprocessStreamingMarkdown('text\n```ts\nconst a = 1', true);
      assert.equal(res.unclosedMermaid, false);
      assert.match(res.text, /```\s*$/);

      const html = renderMarkdown('text\n```ts\nconst a = 1', {streaming: true});
      assert.match(html, /<p>text<\/p>/);
      assert.match(html, /class="ad-code-block"/);
      assert.match(html, /<span class="hljs-keyword">const<\/span>/);

      const tilde = preprocessStreamingMarkdown('intro\n~~~py\nx = 1', true);
      assert.equal(tilde.unclosedMermaid, false);
      assert.match(tilde.text, /~~~\s*$/);
    });

    it('marks only the trailing unclosed mermaid fence with data-mermaid-streaming="1"', () => {
      const single = preprocessStreamingMarkdown('```mermaid\ngraph TD\n  A-->B', true);
      assert.equal(single.unclosedMermaid, true);

      const htmlSingle = renderMarkdown('```mermaid\ngraph TD\n  A-->B', {streaming: true});
      assert.match(htmlSingle, /class="ad-mermaid-stage"[^>]*data-mermaid-streaming="1"/);

      const multi = [
        '```mermaid',
        'graph LR',
        '  X-->Y',
        '```',
        '',
        '```mermaid',
        'graph TD',
        '  A-->B',
      ].join('\n');
      const htmlMulti = renderMarkdown(multi, {streaming: true});
      const container = dom.document.createElement('div');
      container.innerHTML = htmlMulti;
      const stages = container.querySelectorAll('.ad-mermaid-stage');
      assert.equal(stages.length, 2);
      assert.equal(stages[0].getAttribute('data-mermaid-streaming'), null);
      assert.equal(stages[1].getAttribute('data-mermaid-streaming'), '1');
    });
  });

  describe('dual-policy XSS sanitization', () => {
    it('strips scripts, event handlers, style tags, inline styles, javascript: links, iframes, and raw svgs in Markdown', () => {
      const dirty = [
        'Hello',
        '',
        '<script>alert(1)</script>',
        '<img src="x" onerror="alert(1)">',
        '<style>body{display:none}</style>',
        '<div style="color:red">styled</div>',
        '',
        '[click](javascript:alert(1))',
        '<a href="javascript:alert(1)">raw-js</a>',
        '<iframe src="https://evil.example"></iframe>',
        '<svg onload="alert(1)"><circle r="5"/></svg>',
      ].join('\n');

      const html = renderMarkdown(dirty);
      assert.doesNotMatch(html, /<script/i);
      assert.doesNotMatch(html, /onerror\s*=/i);
      assert.doesNotMatch(html, /onload\s*=/i);
      assert.doesNotMatch(html, /<style/i);
      assert.doesNotMatch(html, /\sstyle\s*=/i);
      assert.doesNotMatch(html, /javascript:/i);
      assert.doesNotMatch(html, /<iframe/i);
      assert.doesNotMatch(html, /<svg/i);
      assert.match(html, /Hello/);
      assert.match(html, /styled/);
      assert.match(html, /click/);
      assert.match(html, /raw-js/);
    });

    it('preserves safe SVG styles and presentation attributes while stripping dangerous SVG nodes/handlers', () => {
      const dirtySvg =
        '<svg><style>.edge{fill:none}</style><path fill="red"/><foreignObject><div/></foreignObject><script>bad()</script><g onload="bad()"/></svg>';
      const clean = sanitizeMermaidSvg(dirtySvg, dom.window);

      assert.match(clean, /<style>\.edge\{fill:none\}<\/style>/);
      assert.match(clean, /fill="red"/);
      assert.doesNotMatch(clean, /<foreignobject/i);
      assert.doesNotMatch(clean, /<script/i);
      assert.doesNotMatch(clean, /onload\s*=/i);
    });
  });

  describe('file links, external links, and inline file path resolution', () => {
    it('converts file:// links to data-open-file buttons and http(s) links to data-external-url anchors', () => {
      const md = [
        'See [app.ts:10-20](file:///repo/ui/src/app.ts#L10-L20).',
        'Visit [docs](https://example.com).',
      ].join('\n');

      const html = renderMarkdown(md);
      const container = dom.document.createElement('div');
      container.innerHTML = html;

      const fileBtn = container.querySelector('button.md-file-link');
      assert.ok(fileBtn);
      assert.equal(fileBtn.getAttribute('type'), 'button');
      assert.equal(fileBtn.getAttribute('data-open-file'), '/repo/ui/src/app.ts');
      assert.equal(fileBtn.textContent?.trim(), 'app.ts:10-20');

      const extLink = container.querySelector('a[data-external-url]');
      assert.ok(extLink);
      assert.equal(extLink.getAttribute('href'), 'https://example.com');
      assert.equal(extLink.getAttribute('data-external-url'), 'https://example.com');
      assert.equal(extLink.getAttribute('target'), '_blank');
      assert.equal(extLink.getAttribute('rel'), 'noopener noreferrer');
      assert.equal(extLink.textContent, 'docs');
    });

    it('resolves matching inline code file paths to buttons and leaves unmatched tokens as plain code', () => {
      const ctx = {
        repoRoots: {main: '/repo'},
        changedFiles: {main: ['ui/src/app.ts']},
      };

      assert.deepEqual(resolveInlineFilePath('ui/src/app.ts:42', ctx), {
        absPath: '/repo/ui/src/app.ts',
        display: 'ui/src/app.ts:42',
      });
      assert.deepEqual(resolveInlineFilePath('/repo/ui/src/styles.css:10', ctx), {
        absPath: '/repo/ui/src/styles.css',
        display: '/repo/ui/src/styles.css:10',
      });
      assert.equal(resolveInlineFilePath('/etc/hosts', ctx), null);
      assert.equal(resolveInlineFilePath('not-a-file', ctx), null);
      assert.equal(resolveInlineFilePath('ui/src/app.ts:42', {}), null);

      const multiCtx = {
        repoRoots: {a: '/repo-a', b: '/repo-b'},
        changedFiles: {a: ['src/only-a.ts']},
      };
      assert.deepEqual(resolveInlineFilePath('src/only-a.ts', multiCtx), {
        absPath: '/repo-a/src/only-a.ts',
        display: 'src/only-a.ts',
      });
      assert.equal(resolveInlineFilePath('src/ambiguous.ts', multiCtx), null);

      const html = renderMarkdown('Edit `ui/src/app.ts:42` and keep `unknown-token` plain.', ctx);
      const container = dom.document.createElement('div');
      container.innerHTML = html;

      const inlineBtn = container.querySelector('button.md-inline-file');
      assert.ok(inlineBtn);
      assert.equal(inlineBtn.getAttribute('data-open-file'), '/repo/ui/src/app.ts');
      assert.equal(inlineBtn.textContent?.trim(), 'ui/src/app.ts:42');

      const plainCodes = Array.from(container.querySelectorAll('code')).map((el) => el.textContent);
      assert.ok(plainCodes.includes('unknown-token'));
    });
  });

  describe('mermaid theme helpers and streaming skip', () => {
    it('reads theme variables and changes signature when data-theme toggles', () => {
      const lightVars = readMermaidThemeVars(dom.document);
      const lightSig = getMermaidThemeSig(dom.document);
      assert.ok(lightVars.background);
      assert.ok(lightVars.primaryColor);
      assert.ok(lightVars.primaryBorderColor);

      dom.document.documentElement.setAttribute('data-theme', 'dark');
      const darkVars = readMermaidThemeVars(dom.document);
      const darkSig = getMermaidThemeSig(dom.document);
      assert.notEqual(darkSig, lightSig);
      assert.notEqual(darkVars.background, lightVars.background);
    });

    it('skips streaming mermaid stages during hydrateMermaidDiagrams', async () => {
      const container = dom.document.createElement('div');
      container.innerHTML = renderMarkdown('```mermaid\ngraph TD\n  A-->B', {streaming: true});
      const stage = container.querySelector('.ad-mermaid-stage');
      assert.ok(stage);
      const beforeHtml = stage.innerHTML;

      await hydrateMermaidDiagrams(container);
      assert.equal(stage.innerHTML, beforeHtml);
      assert.equal(stage.getAttribute('data-mermaid-rendered-theme'), null);
    });

    it('falls back to error banner and reveals source panel when mermaid rendering fails', async () => {
      const container = dom.document.createElement('div');
      container.innerHTML = renderMarkdown('```mermaid\ninvalid %%% diagram\n```');
      const card = container.querySelector('.ad-mermaid-card');
      const stage = container.querySelector('.ad-mermaid-stage');
      const sourcePanel = container.querySelector('.ad-mermaid-source');
      const toggleBtn = container.querySelector('[data-toggle-mermaid-src]');
      assert.ok(card && stage && sourcePanel && toggleBtn);
      assert.equal(sourcePanel.hasAttribute('hidden'), true);

      await hydrateMermaidDiagrams(container);
      assert.ok(stage.querySelector('.ad-mermaid-error'));
      assert.equal(sourcePanel.hasAttribute('hidden'), false);
      assert.equal(toggleBtn.getAttribute('aria-pressed'), 'true');
    });

    it('built mermaid.js omits elkjs/EPL-2.0 and renders flowchart, stateDiagram-v2, and layout: elk via dagre', async () => {
      const testDir = path.dirname(fileURLToPath(import.meta.url));
      const bundlePath = path.resolve(testDir, '../../castrun/ui/mermaid.js');
      if (!fs.existsSync(bundlePath)) {
        return;
      }
      const bundleCode = fs.readFileSync(bundlePath, 'utf8');
      assert.equal(/\belkjs\b/i.test(bundleCode), false, 'mermaid.js must not contain elkjs');
      assert.equal(/EPL-2\.0/i.test(bundleCode), false, 'mermaid.js must not contain EPL-2.0');

      const testDom = parseHTML('<!doctype html><html><body><div id="root"></div></body></html>');
      const win = testDom.window as unknown as Record<string, unknown>;
      const doc = testDom.document;
      const origCreateElementNS = doc.createElementNS.bind(doc);
      doc.createElementNS = ((ns: string, tag: string) => {
        const el = origCreateElementNS(ns, tag) as unknown as Record<string, unknown>;
        if (typeof el.getBBox !== 'function') {
          el.getBBox = () => ({x: 0, y: 0, width: 80, height: 24});
        }
        if (typeof el.getComputedTextLength !== 'function') {
          el.getComputedTextLength = () => 60;
        }
        return el;
      }) as typeof doc.createElementNS;

      class MockCSSStyleSheet {
        cssRules: Array<{cssText: string}> = [];
        insertRule(rule: string): number {
          this.cssRules.push({cssText: String(rule)});
          return this.cssRules.length - 1;
        }
        replaceSync(text: string): void {
          this.cssRules = text ? [{cssText: String(text)}] : [];
        }
      }

      const g = globalThis as Record<string, unknown>;
      const prevGlobals = new Map<string, unknown>();
      const setGlobal = (k: string, v: unknown) => {
        prevGlobals.set(k, g[k]);
        g[k] = v;
      };
      setGlobal('window', win);
      setGlobal('document', doc);
      setGlobal('DOMParser', win.DOMParser);
      setGlobal('Element', win.Element);
      setGlobal('HTMLElement', win.HTMLElement);
      setGlobal('SVGElement', win.SVGElement || win.Element);
      setGlobal('Node', win.Node);
      setGlobal('CSSStyleSheet', MockCSSStyleSheet);
      setGlobal(
        'getComputedStyle',
        typeof win.getComputedStyle === 'function'
          ? (win.getComputedStyle as (...a: unknown[]) => unknown).bind(win)
          : () => ({getPropertyValue: () => ''}),
      );
      setGlobal('__castrunMermaidApi', undefined);

      try {
        vm.runInThisContext(bundleCode, {filename: bundlePath});
        const api = g.__castrunMermaidApi as {
          initialize(cfg: Record<string, unknown>): void;
          render(id: string, text: string): Promise<{svg: string}>;
        };
        assert.ok(api && typeof api.render === 'function');
        api.initialize({
          startOnLoad: false,
          securityLevel: 'strict',
          layout: 'dagre',
          flowchart: {htmlLabels: false},
          state: {layout: 'dagre'},
        });

        const cases: Array<[string, string]> = [
          ['flowchart', 'flowchart TD\n  A[Start] --> B[End]'],
          ['state', 'stateDiagram-v2\n  [*] --> Idle\n  Idle --> Running\n  Running --> [*]'],
          ['elk_flow', '---\nconfig:\n  layout: elk\n---\nflowchart TD\n  A[Alpha] --> B[Beta]'],
          ['elk_state', '---\nconfig:\n  layout: elk\n---\nstateDiagram-v2\n  [*] --> Ready\n  Ready --> Done'],
        ];
        for (const [label, src] of cases) {
          const out = await api.render(`mmd_dagre_${label}`, src);
          assert.ok(
            typeof out?.svg === 'string' && out.svg.includes('<svg') && !out.svg.includes('Syntax error'),
            `Expected valid SVG for ${label}`,
          );
        }
      } finally {
        for (const [k, v] of prevGlobals.entries()) {
          if (v === undefined) {
            delete g[k];
          } else {
            g[k] = v;
          }
        }
      }
    });
  });

  describe('reconcileKeyedList and hashString', () => {
    it('produces deterministic 8-char FNV-1a hex hashes', () => {
      const h1 = hashString('hello');
      const h2 = hashString('hello');
      const h3 = hashString('world');
      assert.match(h1, /^[0-9a-f]{8}$/);
      assert.equal(h1, h2);
      assert.notEqual(h1, h3);
    });

    it('reuses unchanged DOM node instances (===), updates changed nodes, and preserves order on add/remove', () => {
      const container = dom.document.createElement('div');

      const firstChanged = reconcileKeyedList(container, [
        {key: 'a', hash: hashString('a-v1'), renderHtml: () => '<article class="item">a-v1</article>'},
        {key: 'b', hash: hashString('b-v1'), renderHtml: () => '<article class="item">b-v1</article>'},
      ]);
      assert.equal(container.children.length, 2);
      assert.equal(firstChanged.length, 2);

      const nodeA = container.children[0] as HTMLElement;
      const nodeB = container.children[1] as HTMLElement;
      assert.equal(nodeA.getAttribute('data-node-key'), 'a');
      assert.equal(nodeB.getAttribute('data-node-key'), 'b');

      // Second pass: 'a' unchanged, 'b' changed.
      const secondChanged = reconcileKeyedList(container, [
        {key: 'a', hash: hashString('a-v1'), renderHtml: () => '<article class="item">a-v1</article>'},
        {key: 'b', hash: hashString('b-v2'), renderHtml: () => '<article class="item">b-v2</article>'},
      ]);
      assert.equal(container.children.length, 2);
      assert.equal(container.children[0], nodeA, 'unchanged node must keep exact DOM instance');
      assert.notEqual(container.children[1], nodeB);
      assert.equal(container.children[1].textContent, 'b-v2');
      assert.deepEqual(secondChanged, [container.children[1]]);

      const nodeB2 = container.children[1] as HTMLElement;

      // Third pass: remove 'a', insert 'c' before unchanged 'b'.
      const thirdChanged = reconcileKeyedList(container, [
        {key: 'c', hash: hashString('c-v1'), renderHtml: () => '<article class="item">c-v1</article>'},
        {key: 'b', hash: hashString('b-v2'), renderHtml: () => '<article class="item">b-v2</article>'},
      ]);
      assert.equal(container.children.length, 2);
      assert.equal(container.children[0].getAttribute('data-node-key'), 'c');
      assert.equal(container.children[1], nodeB2, 'unchanged node must be reused even after reorder');
      assert.deepEqual(thirdChanged, [container.children[0]]);
    });
  });
});
