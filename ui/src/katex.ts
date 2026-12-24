import type {Config} from 'dompurify';
import {esc} from './helpers.ts';
import {getDomPurifier} from './markdown.ts';

export interface KatexApi {
  renderToString(
    expr: string,
    options?: {
      displayMode?: boolean;
      output?: 'html' | 'mathml' | 'htmlAndMathml';
      throwOnError?: boolean;
      strict?: boolean | string;
    },
  ): string;
}

const KATEX_MATHML_PURIFY_CONFIG: Config = {
  USE_PROFILES: {html: true, mathMl: true},
  FORBID_TAGS: ['script', 'style', 'iframe', 'object', 'embed', 'form'],
  FORBID_ATTR: ['style'],
};

let loadedKatexApi: KatexApi | null = null;
let katexLoader: Promise<KatexApi> | null = null;
let katexBundleSourceLoader: (() => Promise<string>) | null = null;

export function setKatexBundleLoader(loader: (() => Promise<string>) | null): void {
  katexBundleSourceLoader = loader;
}

function readGlobalKatexApi(): KatexApi | null {
  const g = globalThis as Record<string, unknown>;
  const api = g.__castrunKatexApi as KatexApi | undefined;
  if (api && typeof api.renderToString === 'function') {
    return api;
  }
  return null;
}

export function getLoadedKatexApi(): KatexApi | null {
  if (loadedKatexApi) return loadedKatexApi;
  const fromGlobal = readGlobalKatexApi();
  if (fromGlobal) {
    loadedKatexApi = fromGlobal;
    return fromGlobal;
  }
  return null;
}

async function loadKatexFromWebviewScript(): Promise<KatexApi | null> {
  if (typeof document === 'undefined') return null;
  const hostScript = document.querySelector<HTMLScriptElement>('script[data-katex-uri]');
  const uri = hostScript?.getAttribute('data-katex-uri')?.trim();
  if (!uri) return null;
  const nonce = hostScript?.nonce || hostScript?.getAttribute('nonce') || '';
  await new Promise<void>((resolve, reject) => {
    const el = document.createElement('script');
    if (nonce) el.nonce = nonce;
    el.src = uri;
    el.onload = () => resolve();
    el.onerror = () => reject(new Error(`Failed to load katex script: ${uri}`));
    (document.head || document.documentElement).appendChild(el);
  });
  return readGlobalKatexApi();
}

async function loadKatexFromBundleLoader(): Promise<KatexApi | null> {
  if (!katexBundleSourceLoader || typeof document === 'undefined') return null;
  const jsCode = await katexBundleSourceLoader();
  if (!jsCode || !jsCode.trim()) return null;
  const el = document.createElement('script');
  el.textContent = jsCode;
  (document.head || document.documentElement).appendChild(el);
  el.remove();
  return readGlobalKatexApi();
}

export async function loadKatex(): Promise<KatexApi> {
  const existing = getLoadedKatexApi();
  if (existing) return existing;
  if (!katexLoader) {
    katexLoader = (async () => {
      const fromWebview = await loadKatexFromWebviewScript();
      if (fromWebview) {
        loadedKatexApi = fromWebview;
        return fromWebview;
      }
      const fromBundle = await loadKatexFromBundleLoader();
      if (fromBundle) {
        loadedKatexApi = fromBundle;
        return fromBundle;
      }
      const mod = await import('katex');
      const api = (mod.default ?? mod) as unknown as KatexApi;
      if (!api || typeof api.renderToString !== 'function') {
        throw new Error('KaTeX renderer bundle unavailable');
      }
      loadedKatexApi = api;
      return api;
    })().catch((err) => {
      katexLoader = null;
      throw err;
    });
  }
  return katexLoader;
}

export function renderKatexMathMLSync(expr: string, displayMode: boolean): string | null {
  const api = getLoadedKatexApi();
  if (!api) return null;
  try {
    return api.renderToString(expr, {
      displayMode,
      output: 'mathml',
      throwOnError: false,
      strict: 'ignore',
    });
  } catch {
    return `<code>${esc(expr)}</code>`;
  }
}

export async function hydrateMathFormulas(container: HTMLElement): Promise<void> {
  const pending = Array.from(
    container.querySelectorAll<HTMLElement>('[data-math-expr]:not([data-math-rendered="1"])'),
  );
  if (pending.length === 0) return;

  const katexApi = await loadKatex();
  const doc = container.ownerDocument ?? (typeof document !== 'undefined' ? document : undefined);
  const purifier = getDomPurifier(doc?.defaultView ?? undefined);

  for (const el of pending) {
    if (el.getAttribute('data-math-rendered') === '1') {
      continue;
    }
    const expr = el.getAttribute('data-math-expr') ?? '';
    const displayMode = el.getAttribute('data-math-display') === '1';
    try {
      const rawHtml = katexApi.renderToString(expr, {
        displayMode,
        output: 'mathml',
        throwOnError: false,
        strict: 'ignore',
      });
      const cleanHtml = purifier
        ? String(purifier.sanitize(rawHtml, KATEX_MATHML_PURIFY_CONFIG))
        : '';
      el.innerHTML = cleanHtml || `<code>${esc(expr)}</code>`;
    } catch {
      el.innerHTML = `<code>${esc(expr)}</code>`;
    }
    el.classList.remove('ad-math-pending');
    el.setAttribute('data-math-rendered', '1');
  }
}

export function resetKatexLoaderForTest(): void {
  loadedKatexApi = null;
  katexLoader = null;
  katexBundleSourceLoader = null;
  delete (globalThis as Record<string, unknown>).__castrunKatexApi;
}
