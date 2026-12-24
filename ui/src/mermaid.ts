import type {Config} from 'dompurify';
import {getCopyText} from './clipboard.ts';
import {esc, svgIcon} from './helpers.ts';
import {t} from './i18n/index.ts';
import {getDomPurifier} from './markdown.ts';
import {hashString} from './reconcile.ts';

const MERMAID_CACHE_LIMIT = 100;

const MERMAID_SVG_PURIFY_CONFIG: Config = {
  USE_PROFILES: {svg: true, svgFilters: true},
  ADD_TAGS: ['style'],
  FORBID_TAGS: ['script', 'foreignObject', 'iframe', 'object', 'embed'],
};

const CONCRETE_COLOR_RE = /^(?:#[0-9a-f]{3,8}|rgba?\([^)]+\)|hsla?\([^)]+\))$/i;

const LIGHT_DEFAULTS = {
  bg: '#f4f1ea',
  surface: '#faf8f3',
  fg: '#24221f',
  fgBody: '#2e2b27',
  fgMuted: '#5e584f',
  accent: '#c86d51',
  line: '#d8d3c8',
  fill: '#ece8df',
  font: '-apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif',
};

const DARK_DEFAULTS = {
  bg: '#181818',
  surface: '#1f1f1f',
  fg: '#cccccc',
  fgBody: '#a6a6a6',
  fgMuted: '#808080',
  accent: '#0078d4',
  line: '#3a3a3a',
  fill: '#2a2a2a',
  font: '-apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif',
};

const svgCache = new Map<string, string>();
let initializedThemeSig: string | null = null;
let renderSeq = 0;
let renderQueue: Promise<void> = Promise.resolve();

interface MermaidApi {
  initialize(config: Record<string, unknown>): void;
  render(id: string, text: string): Promise<{svg: string}>;
}

let mermaidLoader: Promise<MermaidApi> | null = null;
let mermaidBundleSourceLoader: (() => Promise<string>) | null = null;

export function setMermaidBundleLoader(loader: (() => Promise<string>) | null): void {
  mermaidBundleSourceLoader = loader;
}

function readGlobalMermaidApi(): MermaidApi | null {
  const g = globalThis as Record<string, unknown>;
  const api = g.__castrunMermaidApi as MermaidApi | undefined;
  if (api && typeof api.initialize === 'function' && typeof api.render === 'function') {
    return api;
  }
  return null;
}

async function loadMermaidFromWebviewScript(): Promise<MermaidApi | null> {
  if (typeof document === 'undefined') return null;
  const hostScript = document.querySelector<HTMLScriptElement>('script[data-mermaid-uri]');
  const uri = hostScript?.getAttribute('data-mermaid-uri')?.trim();
  if (!uri) return null;
  const nonce = hostScript?.nonce || hostScript?.getAttribute('nonce') || '';
  await new Promise<void>((resolve, reject) => {
    const el = document.createElement('script');
    if (nonce) el.nonce = nonce;
    el.src = uri;
    el.onload = () => resolve();
    el.onerror = () => reject(new Error(`Failed to load mermaid script: ${uri}`));
    (document.head || document.documentElement).appendChild(el);
  });
  return readGlobalMermaidApi();
}

async function loadMermaidFromBundleLoader(): Promise<MermaidApi | null> {
  if (!mermaidBundleSourceLoader || typeof document === 'undefined') return null;
  const jsCode = await mermaidBundleSourceLoader();
  if (!jsCode || !jsCode.trim()) return null;
  const el = document.createElement('script');
  el.textContent = jsCode;
  (document.head || document.documentElement).appendChild(el);
  el.remove();
  return readGlobalMermaidApi();
}

async function loadMermaid(): Promise<MermaidApi> {
  const existing = readGlobalMermaidApi();
  if (existing) return existing;
  if (!mermaidLoader) {
    mermaidLoader = (async () => {
      const fromWebview = await loadMermaidFromWebviewScript();
      if (fromWebview) return fromWebview;
      const fromBundle = await loadMermaidFromBundleLoader();
      if (fromBundle) return fromBundle;
      const mod = await import('mermaid');
      const api = (mod.default ?? mod) as unknown as MermaidApi;
      if (!api || typeof api.render !== 'function') {
        throw new Error('Mermaid renderer bundle unavailable');
      }
      return api;
    })().catch((err) => {
      mermaidLoader = null;
      throw err;
    });
  }
  return mermaidLoader;
}

function getTargetDocument(doc?: Document): Document | undefined {
  if (doc) return doc;
  return typeof document !== 'undefined' ? document : undefined;
}

function resolveCssColor(
  targetDoc: Document | undefined,
  varName: string,
  fallback: string,
): string {
  const win = targetDoc?.defaultView ?? (typeof window !== 'undefined' ? window : undefined);
  const root = targetDoc?.documentElement;
  if (!win || !root || typeof win.getComputedStyle !== 'function') {
    return fallback;
  }

  try {
    const raw = win.getComputedStyle(root).getPropertyValue(varName).trim();
    if (!raw) return fallback;
    if (CONCRETE_COLOR_RE.test(raw)) return raw;

    if (targetDoc?.body && typeof targetDoc.createElement === 'function') {
      const probe = targetDoc.createElement('span');
      probe.style.display = 'none';
      probe.style.color = `var(${varName})`;
      targetDoc.body.appendChild(probe);
      try {
        const computed = win.getComputedStyle(probe).color?.trim() ?? '';
        if (computed && CONCRETE_COLOR_RE.test(computed)) {
          return computed;
        }
      } finally {
        probe.remove();
      }
    }
  } catch {
    // Fall back to safe theme defaults.
  }

  return fallback;
}

function resolveCssFont(targetDoc: Document | undefined, fallback: string): string {
  const win = targetDoc?.defaultView ?? (typeof window !== 'undefined' ? window : undefined);
  const root = targetDoc?.documentElement;
  if (!win || !root || typeof win.getComputedStyle !== 'function') {
    return fallback;
  }
  try {
    const raw = win.getComputedStyle(root).getPropertyValue('--ad-font').trim();
    return raw || fallback;
  } catch {
    return fallback;
  }
}

export function readMermaidThemeVars(doc?: Document): Record<string, string> {
  const targetDoc = getTargetDocument(doc);
  const isDark = targetDoc?.documentElement?.getAttribute('data-theme') === 'dark';
  const defaults = isDark ? DARK_DEFAULTS : LIGHT_DEFAULTS;

  const bg = resolveCssColor(targetDoc, '--ad-bg', defaults.bg);
  const surface = resolveCssColor(targetDoc, '--ad-surface', defaults.surface);
  const fg = resolveCssColor(targetDoc, '--ad-fg', defaults.fg);
  const fgBody = resolveCssColor(targetDoc, '--ad-fg-body', defaults.fgBody);
  const fgMuted = resolveCssColor(targetDoc, '--ad-fg-muted', defaults.fgMuted);
  const accent = resolveCssColor(targetDoc, '--ad-accent', defaults.accent);
  const line = resolveCssColor(targetDoc, '--ad-line', defaults.line);
  const fill = resolveCssColor(targetDoc, '--ad-fill', defaults.fill);
  const fontFamily = resolveCssFont(targetDoc, defaults.font);

  return {
    darkMode: isDark ? 'true' : 'false',
    background: bg,
    primaryColor: surface,
    primaryTextColor: fg,
    primaryBorderColor: accent,
    secondaryColor: fill,
    secondaryTextColor: fgBody,
    secondaryBorderColor: line,
    tertiaryColor: bg,
    tertiaryTextColor: fgMuted,
    tertiaryBorderColor: line,
    lineColor: fgMuted,
    textColor: fg,
    mainBkg: surface,
    nodeBorder: accent,
    clusterBkg: fill,
    clusterBorder: line,
    titleColor: fg,
    edgeLabelBackground: bg,
    actorBkg: surface,
    actorBorder: accent,
    actorTextColor: fg,
    actorLineColor: line,
    signalColor: fg,
    signalTextColor: fg,
    noteBkgColor: fill,
    noteTextColor: fgBody,
    noteBorderColor: line,
    fontFamily,
  };
}

export function getMermaidThemeSig(doc?: Document): string {
  const targetDoc = getTargetDocument(doc);
  const themeAttr = targetDoc?.documentElement?.getAttribute('data-theme') ?? '';
  const vars = readMermaidThemeVars(targetDoc);
  return hashString(`${themeAttr}|${JSON.stringify(vars)}`);
}

const MERMAID_DANGEROUS_CSS_RE =
  /(?:@import\b[^;]*;?|url\s*\([^)]*\)|expression\s*\([^)]*\)|behavior\s*:[^;]*;|-moz-binding\s*:[^;]*;|javascript\s*:)/gi;

function sanitizeSvgStyleBlocks(svg: string): string {
  return svg.replace(/<style\b([^>]*)>([\s\S]*?)<\/style>/gi, (_full, attrs: string, css: string) => {
    const cleaned = String(css || '').replace(MERMAID_DANGEROUS_CSS_RE, '');
    return `<style${attrs}>${cleaned}</style>`;
  });
}

function stripMermaidThemeCssDirective(source: string): string {
  return source.replace(/"themeCSS"\s*:\s*"(?:\\.|[^"\\])*"/gi, '"themeCSS": ""');
}

function mountMermaidSvg(stage: HTMLElement, cleanSvg: string): void {
  if (typeof stage.attachShadow === 'function') {
    const root = stage.shadowRoot ?? stage.attachShadow({mode: 'open'});
    root.innerHTML =
      '<style>:host{display:block;width:100%}svg{max-width:100%;height:auto;display:block;margin:0 auto}</style>' +
      cleanSvg;
    stage.textContent = '';
    return;
  }
  stage.innerHTML = cleanSvg;
}

export function sanitizeMermaidSvg(svg: string, win?: unknown): string {
  if (!svg) return '';
  const purifier = getDomPurifier(win);
  if (!purifier) {
    return '';
  }
  const purified = String(purifier.sanitize(svg, MERMAID_SVG_PURIFY_CONFIG));
  return sanitizeSvgStyleBlocks(purified);
}

function readStageSource(stage: HTMLElement): string {
  const card = stage.closest('.ad-mermaid-card');
  const codeEl = card?.querySelector('.ad-mermaid-source code');
  if (codeEl && typeof codeEl.textContent === 'string' && codeEl.textContent.trim()) {
    return codeEl.textContent;
  }
  const copyId = card?.querySelector('[data-copy-id]')?.getAttribute('data-copy-id') ?? '';
  if (copyId) {
    return getCopyText(copyId) ?? '';
  }
  return '';
}

function showMermaidError(stage: HTMLElement, err: unknown): void {
  const rawMessage = err instanceof Error ? err.message : String(err ?? t('mermaid.error_unknown'));
  const summary = rawMessage.replace(/\s+/g, ' ').trim().slice(0, 240) || t('mermaid.error_parse');
  stage.innerHTML = `<div class="ad-mermaid-error">${svgIcon('alert')}<span>${esc(t('mermaid.error_render', {summary}))}</span></div>`;

  const card = stage.closest('.ad-mermaid-card');
  const sourcePanel = card?.querySelector('.ad-mermaid-source');
  if (sourcePanel) {
    sourcePanel.removeAttribute('hidden');
  }
  const toggleBtn = card?.querySelector('[data-toggle-mermaid-src]');
  if (toggleBtn) {
    toggleBtn.setAttribute('aria-pressed', 'true');
  }
}

function setCachedSvg(key: string, svg: string): void {
  if (svgCache.has(key)) {
    svgCache.delete(key);
  } else if (svgCache.size >= MERMAID_CACHE_LIMIT) {
    const oldest = svgCache.keys().next().value;
    if (oldest !== undefined) {
      svgCache.delete(oldest);
    }
  }
  svgCache.set(key, svg);
}

export async function hydrateMermaidDiagrams(container: HTMLElement): Promise<void> {
  const stages = Array.from(
    container.querySelectorAll<HTMLElement>(
      '.ad-mermaid-stage:not([data-mermaid-streaming="1"])',
    ),
  );
  if (stages.length === 0) return;

  const task = async () => {
    const doc = container.ownerDocument ?? getTargetDocument();
    const themeSig = getMermaidThemeSig(doc);
    let mermaidApi: MermaidApi | null = null;

    for (const stage of stages) {
      if (stage.getAttribute('data-mermaid-streaming') === '1') {
        continue;
      }
      if (stage.getAttribute('data-mermaid-rendered-theme') === themeSig) {
        continue;
      }

      const source = readStageSource(stage);
      if (!source.trim()) continue;

      const sourceHash = stage.getAttribute('data-mermaid-hash') || hashString(source);
      const cacheKey = `${themeSig}:${sourceHash}`;
      const cachedSvg = svgCache.get(cacheKey);
      if (cachedSvg) {
        setCachedSvg(cacheKey, cachedSvg);
        mountMermaidSvg(stage, cachedSvg);
        stage.setAttribute('data-mermaid-rendered-theme', themeSig);
        continue;
      }

      const baseId = (stage.getAttribute('data-mermaid-id') || `mmd-${sourceHash}`).replace(
        /[^A-Za-z0-9_-]/g,
        '',
      );
      const renderId = `${baseId}_${++renderSeq}`;

      try {
        if (!mermaidApi) {
          mermaidApi = await loadMermaid();
        }
        if (initializedThemeSig !== themeSig) {
          const themeVariables = readMermaidThemeVars(doc);
          mermaidApi.initialize({
            startOnLoad: false,
            securityLevel: 'strict',
            layout: 'dagre',
            flowchart: {htmlLabels: false},
            state: {layout: 'dagre'},
            theme: 'base',
            themeCSS: '',
            themeVariables: {
              ...themeVariables,
              darkMode: themeVariables.darkMode === 'true',
            },
          });
          initializedThemeSig = themeSig;
        }

        const safeSource = stripMermaidThemeCssDirective(source);
        const rendered = await mermaidApi.render(renderId, safeSource);
        const cleanSvg = sanitizeMermaidSvg(rendered.svg, doc?.defaultView ?? undefined);
        if (!cleanSvg) {
          throw new Error(t('mermaid.error_empty_svg'));
        }
        setCachedSvg(cacheKey, cleanSvg);
        mountMermaidSvg(stage, cleanSvg);
        stage.setAttribute('data-mermaid-rendered-theme', themeSig);
      } catch (err) {
        showMermaidError(stage, err);
      } finally {
        const orphan = doc?.getElementById?.(`d${renderId}`);
        if (orphan && orphan.parentNode) {
          orphan.parentNode.removeChild(orphan);
        }
      }
    }
  };

  renderQueue = renderQueue.then(task, task);
  await renderQueue;
}

export function clearMermaidCache(): void {
  svgCache.clear();
  initializedThemeSig = null;
}
