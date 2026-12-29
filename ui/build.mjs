import esbuild from 'esbuild';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, '..');
const uiPkg = JSON.parse(fs.readFileSync(path.resolve(__dirname, 'package.json'), 'utf8'));
const uiVersionDefine = {
  __CASTRUN_UI_VERSION__: JSON.stringify(typeof uiPkg?.version === 'string' ? uiPkg.version : ''),
};
const htmlOut = path.resolve(repoRoot, 'castrun/ui/monitor.html');
const mermaidOut = path.resolve(repoRoot, 'castrun/ui/mermaid.js');
const katexOut = path.resolve(repoRoot, 'castrun/ui/katex.js');
const mediaDir = path.resolve(repoRoot, 'ide-extension/media');
const jsOut = path.resolve(mediaDir, 'monitor.js');
const mediaMermaidOut = path.resolve(mediaDir, 'mermaid.js');
const mediaKatexOut = path.resolve(mediaDir, 'katex.js');
const cssOut = path.resolve(mediaDir, 'monitor.css');
const cssSrc = path.resolve(__dirname, 'src/styles.css');

// Keep exact DOM/SVG parity with ui/src/loading.ts#renderBootSplashHtml('')
// so the splash renders at first byte with zero JS and is adopted seamlessly on boot.
const BOOT_SPLASH_HTML = `<div id="castrun-boot-splash" class="castrun-boot-splash" role="status" aria-live="polite" aria-busy="true">
  <div class="cr-splash-card">
    <div class="cr-splash-mark"><svg class="cr-pixel-mark" width="52" height="52" viewBox="0 0 16 16" shape-rendering="crispEdges" role="img" aria-label="CastRun">
  <g class="cr-splash-frame">
    <rect x="1" y="0" width="14" height="16" fill="#1B263B"/>
    <rect x="0" y="1" width="16" height="14" fill="#1B263B"/>
    <rect x="1" y="0" width="14" height="1" fill="#364B6E"/>
    <rect x="0" y="1" width="1" height="14" fill="#364B6E"/>
    <rect x="1" y="0" width="3" height="1" fill="#4F6991"/>
    <rect x="0" y="1" width="2" height="1" fill="#4F6991"/>
    <rect x="0" y="2" width="1" height="2" fill="#4F6991"/>
    <rect x="1" y="1" width="14" height="14" fill="#101726"/>
    <rect x="1" y="1" width="1" height="1" fill="#4F6991"/>
    <rect x="14" y="14" width="1" height="1" fill="#1B263B"/>
    <rect x="2" y="3" width="1" height="1" fill="#23324D"/>
    <rect x="13" y="3" width="1" height="1" fill="#23324D"/>
  </g>
  <g class="cr-splash-core">
    <rect x="6" y="3" width="4" height="3" fill="#F59E0B"/>
    <rect x="7" y="5" width="3" height="1" fill="#D97706"/>
    <rect x="9" y="4" width="1" height="1" fill="#D97706"/>
    <rect x="9" y="5" width="1" height="1" fill="#9A3412"/>
    <rect x="6" y="3" width="3" height="1" fill="#FDE047"/>
    <rect x="6" y="4" width="2" height="1" fill="#FDE047"/>
    <rect x="7" y="3" width="1" height="2" fill="#FFFBEB"/>
  </g>
  <g class="cr-splash-bus">
    <rect x="3" y="7" width="10" height="1" fill="#64748B"/>
    <rect x="8" y="6" width="1" height="1" fill="#475569"/>
    <rect x="4" y="8" width="1" height="2" fill="#475569"/>
    <rect x="8" y="8" width="1" height="2" fill="#475569"/>
    <rect x="12" y="8" width="1" height="2" fill="#475569"/>
    <rect x="3" y="9" width="1" height="1" fill="#64748B"/>
    <rect x="7" y="9" width="1" height="1" fill="#64748B"/>
    <rect x="11" y="9" width="1" height="1" fill="#64748B"/>
    <rect x="3" y="7" width="1" height="2" fill="#CBD5E1"/>
    <rect x="7" y="8" width="1" height="1" fill="#CBD5E1"/>
    <rect x="11" y="7" width="1" height="2" fill="#CBD5E1"/>
    <rect x="7" y="6" width="1" height="2" fill="#F8FAFC"/>
  </g>
  <g class="cr-splash-node cr-splash-node-1">
    <rect x="3" y="10" width="2" height="2" fill="#38BDF8"/>
    <rect x="3" y="10" width="1" height="1" fill="#BAE6FD"/>
    <rect x="4" y="11" width="1" height="1" fill="#0284C7"/>
  </g>
  <g class="cr-splash-node cr-splash-node-2">
    <rect x="7" y="10" width="2" height="2" fill="#34D399"/>
    <rect x="7" y="10" width="1" height="1" fill="#A7F3D0"/>
    <rect x="8" y="11" width="1" height="1" fill="#059669"/>
  </g>
  <g class="cr-splash-node cr-splash-node-3">
    <rect x="11" y="10" width="2" height="2" fill="#A78BFA"/>
    <rect x="11" y="10" width="1" height="1" fill="#DDD6FE"/>
    <rect x="12" y="11" width="1" height="1" fill="#7C3AED"/>
  </g>
</svg></div>
    <div class="cr-splash-title">CastRun</div>
    <div class="cr-splash-stage" data-splash-stage></div>
    <div class="cr-splash-error" data-splash-error hidden>
      <div class="cr-splash-error-title" data-splash-error-title></div>
      <div class="cr-splash-error-msg" data-splash-error-msg></div>
      <button class="btn btn-primary cr-splash-retry-btn" type="button" data-splash-retry></button>
    </div>
  </div>
</div>`;

fs.mkdirSync(path.dirname(htmlOut), {recursive: true});
fs.mkdirSync(mediaDir, {recursive: true});

/**
 * Keep the 4.7 MB mermaid bundle out of the main monitor.html / monitor.js entrypoints.
 * ui/src/mermaid.ts loads mermaid.js on demand only when a rendered markdown block contains
 * a mermaid diagram, and falls back to globalThis.__castrunMermaidApi.
 */
const mermaidLazyStubPlugin = {
  name: 'castrun-mermaid-lazy-stub',
  setup(build) {
    build.onResolve({filter: /^mermaid$/}, () => ({
      path: 'mermaid',
      namespace: 'castrun-mermaid-stub',
    }));
    build.onLoad({filter: /.*/, namespace: 'castrun-mermaid-stub'}, () => ({
      contents: 'export default globalThis.__castrunMermaidApi || null;',
      loader: 'js',
    }));
  },
};

/**
 * Keep the ~589 KB katex bundle out of the main monitor.html / monitor.js entrypoints.
 * ui/src/katex.ts loads katex.js on demand only when a rendered markdown block contains
 * math expressions, and falls back to globalThis.__castrunKatexApi.
 */
const katexLazyStubPlugin = {
  name: 'castrun-katex-lazy-stub',
  setup(build) {
    build.onResolve({filter: /^katex$/}, () => ({
      path: 'katex',
      namespace: 'castrun-katex-stub',
    }));
    build.onLoad({filter: /.*/, namespace: 'castrun-katex-stub'}, () => ({
      contents: 'export default globalThis.__castrunKatexApi || null;',
      loader: 'js',
    }));
  },
};

/**
 * Exclude elkjs (EPL-2.0 OR GPL-3.0-or-later) from the bundled offline Mermaid build.
 * Mermaid v12 defaults `layout` / `state.layout` to `"elk"`, so instead of stubbing `elkjs`
 * with a throwing class, we redirect Mermaid's internal `./elk-*.mjs` layout chunk to the
 * sibling `./dagre-*.mjs` chunk (identical `render` signature) and hard-fail on any direct
 * `elkjs` import. Diagrams requesting `layout: elk` then fall back seamlessly to `dagre`.
 */
const mermaidElkToDagrePlugin = {
  name: 'castrun-mermaid-elk-to-dagre',
  setup(build) {
    build.onResolve({filter: /^\.\/elk-[^/\\]+\.mjs$/}, (args) => {
      if (!args.resolveDir) {
        return {errors: [{text: `Cannot resolve dagre fallback for ${args.path}: missing resolveDir`}]};
      }
      const dagreChunks = fs
        .readdirSync(args.resolveDir)
        .filter((name) => /^dagre-[^/\\]+\.mjs$/.test(name))
        .sort();
      if (dagreChunks.length !== 1) {
        return {
          errors: [
            {
              text: `Expected exactly 1 sibling dagre-*.mjs in ${args.resolveDir}, found ${dagreChunks.length}: ${dagreChunks.join(', ')}`,
            },
          ],
        };
      }
      return {path: path.join(args.resolveDir, dagreChunks[0])};
    });

    build.onResolve({filter: /^elkjs(?:\/.*)?$/}, (args) => ({
      errors: [
        {
          text: `Forbidden import of "${args.path}" from "${args.importer || 'unknown'}": elkjs (EPL-2.0/GPL-3.0) must not be bundled.`,
        },
      ],
    }));
  },
};

const mcpResult = await esbuild.build({
  entryPoints: [path.resolve(__dirname, 'src/entry-mcp.ts')],
  bundle: true,
  minify: true,
  format: 'iife',
  target: ['es2020'],
  write: false,
  define: {...uiVersionDefine},
  loader: {'.png': 'dataurl'},
  plugins: [mermaidLazyStubPlugin, katexLazyStubPlugin],
});

const jsCode = mcpResult.outputFiles[0].text;
const rawCssCode = fs.readFileSync(cssSrc, 'utf8');
const cssCode = esbuild.transformSync(rawCssCode, {loader: 'css', minify: true}).code;

const MONITOR_HTML_CSP =
  "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'";

const html = `<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta http-equiv="Content-Security-Policy" content="${MONITOR_HTML_CSP}" />
  <meta name="color-scheme" content="light dark" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>CastRun Monitor</title>
  <style>${cssCode}</style>
</head>
<body>
  <div id="root">${BOOT_SPLASH_HTML}</div>
  <script>${jsCode}</script>
</body>
</html>
`;

fs.writeFileSync(htmlOut, html, 'utf8');
const bytes = Buffer.byteLength(html, 'utf8');
if (bytes === 0 || bytes > 9 * 1024 * 1024) {
  throw new Error(`Unexpected monitor.html size: ${bytes} bytes`);
}

await esbuild.build({
  entryPoints: [path.resolve(__dirname, 'src/entry-vscode.ts')],
  bundle: true,
  minify: true,
  format: 'iife',
  target: ['es2020'],
  outfile: jsOut,
  define: {...uiVersionDefine},
  loader: {'.png': 'dataurl'},
  plugins: [mermaidLazyStubPlugin, katexLazyStubPlugin],
});

const mermaidBuild = await esbuild.build({
  stdin: {
    contents: "import mermaid from 'mermaid'; globalThis.__castrunMermaidApi = mermaid;",
    resolveDir: __dirname,
    sourcefile: 'mermaid-lazy-entry.js',
  },
  bundle: true,
  minify: true,
  metafile: true,
  format: 'iife',
  target: ['es2020'],
  outfile: mermaidOut,
  plugins: [mermaidElkToDagrePlugin],
});

const bundledInputs = Object.keys(mermaidBuild.metafile?.inputs || {});
const leakedElk = bundledInputs.filter(
  (p) => /(?:^|[\\/])elkjs(?:[\\/]|@)/.test(p) || /(?:^|[\\/])elk-[^/\\]+\.mjs$/.test(p),
);
if (leakedElk.length > 0) {
  throw new Error(`elkjs/elk chunk must not be bundled into mermaid.js; found: ${leakedElk.join(', ')}`);
}
const mermaidBundleText = fs.readFileSync(mermaidOut, 'utf8');
if (/\belkjs\b|EPL-2\.0/i.test(mermaidBundleText)) {
  throw new Error('Built mermaid.js unexpectedly references elkjs or EPL-2.0');
}

await esbuild.build({
  stdin: {
    contents: "import katex from 'katex'; globalThis.__castrunKatexApi = katex;",
    resolveDir: __dirname,
    sourcefile: 'katex-lazy-entry.js',
  },
  bundle: true,
  minify: true,
  format: 'iife',
  target: ['es2020'],
  outfile: katexOut,
});

fs.copyFileSync(mermaidOut, mediaMermaidOut);
fs.copyFileSync(katexOut, mediaKatexOut);
fs.copyFileSync(cssSrc, cssOut);

for (const filePath of [jsOut, cssOut, mermaidOut, mediaMermaidOut, katexOut, mediaKatexOut]) {
  const size = fs.statSync(filePath).size;
  if (size <= 0) throw new Error(`Unexpected empty build output: ${filePath}`);
}

console.log(`Built ${htmlOut} (${(bytes / 1024).toFixed(1)} KB)`);
console.log(`Built ${jsOut} (${(fs.statSync(jsOut).size / 1024).toFixed(1)} KB)`);
console.log(`Built ${mermaidOut} (${(fs.statSync(mermaidOut).size / 1024).toFixed(1)} KB)`);
console.log(`Built ${katexOut} (${(fs.statSync(katexOut).size / 1024).toFixed(1)} KB)`);
console.log(`Built ${cssOut} (${(fs.statSync(cssOut).size / 1024).toFixed(1)} KB)`);
