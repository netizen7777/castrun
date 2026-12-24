import createDOMPurify, {type Config, type DOMPurify} from 'dompurify';
import {
  Marked,
  type RendererObject,
  type Token,
  type TokenizerAndRendererExtension,
  type Tokens,
} from 'marked';
import {registerCopyText} from './clipboard.ts';
import {esc, svgIcon} from './helpers.ts';
import {highlightCode, normalizeLang} from './highlight.ts';
import {getUiLocale, t} from './i18n/index.ts';
import {getLoadedKatexApi, renderKatexMathMLSync} from './katex.ts';
import {hashString} from './reconcile.ts';

export interface MarkdownContext {
  repoRoots?: Record<string, string>;
  changedFiles?: Record<string, string[]>;
  streaming?: boolean;
}

const MARKDOWN_CACHE_LIMIT = 200;

const SVG_NS = 'http://www.w3.org/2000/svg';
const MATH_NS = 'http://www.w3.org/1998/Math/MathML';
const HTML_NS = 'http://www.w3.org/1999/xhtml';

const KNOWN_FILE_EXTS = new Set([
  'ts',
  'tsx',
  'mts',
  'cts',
  'js',
  'jsx',
  'mjs',
  'cjs',
  'py',
  'pyi',
  'json',
  'jsonl',
  'yaml',
  'yml',
  'toml',
  'md',
  'mdx',
  'txt',
  'log',
  'css',
  'scss',
  'less',
  'html',
  'htm',
  'vue',
  'svelte',
  'sh',
  'bash',
  'zsh',
  'go',
  'rs',
  'java',
  'kt',
  'c',
  'cc',
  'cpp',
  'h',
  'hpp',
  'cs',
  'rb',
  'php',
  'swift',
  'sql',
  'xml',
  'svg',
  'ini',
  'cfg',
  'conf',
  'env',
  'lock',
  'patch',
  'diff',
  'proto',
  'graphql',
  'prisma',
  'tf',
  'gradle',
  'cmake',
  'mk',
  'plist',
]);

const KNOWN_BASENAMES = new Set([
  'readme',
  'makefile',
  'dockerfile',
  'license',
  'gnumakefile',
]);

const MARKDOWN_PURIFY_CONFIG: Config = {
  USE_PROFILES: {html: true, mathMl: true},
  ADD_ATTR: [
    'data-open-file',
    'data-copy-id',
    'data-external-url',
    'data-mermaid-id',
    'data-mermaid-hash',
    'data-mermaid-streaming',
    'data-toggle-mermaid-src',
    'data-math-expr',
    'data-math-display',
    'data-math-rendered',
    'type',
    'target',
    'rel',
    'aria-label',
    'aria-pressed',
  ],
  FORBID_TAGS: ['script', 'style', 'iframe', 'object', 'embed', 'form'],
  FORBID_ATTR: ['style'],
};

interface CacheEntry {
  html: string;
  copyTexts: string[];
}

const markdownCache = new Map<string, CacheEntry>();

let configuredWindow: unknown = null;
let cachedPurifierWin: unknown = null;
let cachedPurifier: DOMPurify | null = null;
let renderNonceSeq = 0;

function inferElementNamespace(el: {
  nodeType?: number;
  nodeName?: string;
  parentNode?: unknown;
  namespaceURI?: string | null;
}): string {
  let cur: typeof el | null = el;
  while (cur && cur.nodeType === 1) {
    const tag = String(cur.nodeName ?? '').toLowerCase();
    if (tag === 'foreignobject') {
      return cur === el ? SVG_NS : HTML_NS;
    }
    if (tag === 'svg') return SVG_NS;
    if (tag === 'math') return MATH_NS;
    cur = (cur.parentNode as typeof el | null) ?? null;
  }
  return el.namespaceURI || HTML_NS;
}

/**
 * Adapt lightweight DOM windows (e.g. linkedom in Node tests) so real DOMPurify
 * can run with full HTML/MathML/SVG support. Real browser windows pass through
 * completely untouched.
 */
function adaptWindowForDOMPurify(win: unknown): unknown {
  if (!win || typeof win !== 'object') return win;
  const w = win as Record<string, any>;
  const doc = w.document;
  if (!doc || typeof doc !== 'object') return win;

  const hasNativeSupport =
    Boolean(w.NodeFilter) &&
    Boolean(doc.implementation && typeof doc.implementation.createHTMLDocument === 'function') &&
    Boolean(
      w.Node?.prototype &&
        Object.getOwnPropertyDescriptor(w.Node.prototype, 'nodeType')?.get,
    );
  if (hasNativeSupport) {
    return win;
  }

  const OrigDOMParser = w.DOMParser;
  if (typeof OrigDOMParser !== 'function' || typeof doc.createNodeIterator !== 'function') {
    return win;
  }

  const origCreateNI = doc.createNodeIterator;
  const safeCreateNI = function (
    this: any,
    root: any,
    whatToShow?: number,
    filter?: unknown,
  ) {
    const targetDoc =
      this && typeof this.createTreeWalker === 'function'
        ? this
        : root?.ownerDocument || doc;
    return origCreateNI.call(targetDoc, root, whatToShow, filter);
  };

  const impl = {
    createHTMLDocument(title = '') {
      const sub = new OrigDOMParser().parseFromString(
        `<!doctype html><html><head><title>${String(title)}</title></head><body></body></html>`,
        'text/html',
      );
      sub.implementation = impl;
      sub.createNodeIterator = safeCreateNI;
      return sub;
    },
    createDocument(_ns: string | null, qualifiedName?: string) {
      const tag = qualifiedName || 'div';
      const sub = new OrigDOMParser().parseFromString(
        `<!doctype html><html><head></head><body><${tag}></${tag}></body></html>`,
        'text/html',
      );
      sub.implementation = impl;
      sub.createNodeIterator = safeCreateNI;
      return sub;
    },
  };

  doc.implementation = impl;
  doc.createNodeIterator = safeCreateNI;

  class WrappedDOMParser {
    parseFromString(str: string, type: string) {
      let payload = String(str ?? '');
      if (type === 'text/html' && !/<html[\s>]/i.test(payload) && !/<body[\s>]/i.test(payload)) {
        payload = `<!doctype html><html><head></head><body>${payload}</body></html>`;
      }
      const parsed = new OrigDOMParser().parseFromString(payload, type);
      parsed.implementation = impl;
      parsed.createNodeIterator = safeCreateNI;
      return parsed;
    }
  }

  const wrapProto = (
    proto: object,
    getters: Record<string, (this: any) => unknown>,
  ): object =>
    new Proxy(proto, {
      getOwnPropertyDescriptor(target, prop) {
        if (typeof prop === 'string' && prop in getters) {
          return {
            configurable: true,
            enumerable: true,
            get: getters[prop],
          };
        }
        return Reflect.getOwnPropertyDescriptor(target, prop);
      },
    });

  const WrappedElement = w.Element?.prototype
    ? {
        prototype: wrapProto(w.Element.prototype, {
          parentNode() {
            return this.parentNode;
          },
          namespaceURI() {
            return inferElementNamespace(this);
          },
        }),
      }
    : w.Element;

  const WrappedNode = w.Node?.prototype
    ? {
        prototype: wrapProto(w.Node.prototype, {
          nodeType() {
            return this.nodeType;
          },
          ownerDocument() {
            return this.ownerDocument;
          },
          parentNode() {
            return this.parentNode;
          },
        }),
      }
    : w.Node;

  return new Proxy(w, {
    get(target, prop) {
      if (prop === 'NodeFilter') {
        return {
          SHOW_ALL: -1,
          SHOW_ELEMENT: 1,
          SHOW_TEXT: 4,
          SHOW_CDATA_SECTION: 8,
          SHOW_PROCESSING_INSTRUCTION: 64,
          SHOW_COMMENT: 128,
        };
      }
      if (prop === 'DOMParser') return WrappedDOMParser;
      if (prop === 'Element') return WrappedElement;
      if (prop === 'Node') return WrappedNode;
      return Reflect.get(target, prop);
    },
  });
}

export function configureSanitizer(win: unknown): void {
  configuredWindow = win ?? null;
  cachedPurifierWin = null;
  cachedPurifier = null;
}

export function getDomPurifier(win?: unknown): DOMPurify | null {
  const targetWin =
    win ?? configuredWindow ?? (typeof window !== 'undefined' ? window : null);
  if (!targetWin) return null;

  if (targetWin === cachedPurifierWin && cachedPurifier) {
    return cachedPurifier;
  }

  const adapted = adaptWindowForDOMPurify(targetWin);
  const purifier = createDOMPurify(adapted as Parameters<typeof createDOMPurify>[0]);
  if (!purifier || !purifier.isSupported) {
    return null;
  }

  if (win === undefined || targetWin === configuredWindow) {
    cachedPurifierWin = targetWin;
    cachedPurifier = purifier;
  }
  return purifier;
}

export function preprocessStreamingMarkdown(
  src: string,
  streaming: boolean,
): {text: string; unclosedMermaid: boolean} {
  const normalized = (src ?? '').replace(/\r\n/g, '\n').replace(/\r/g, '\n');
  if (!streaming || !normalized) {
    return {text: normalized, unclosedMermaid: false};
  }

  const lines = normalized.split('\n');
  let openFence: {char: '`' | '~'; len: number; lang: string} | null = null;

  for (const line of lines) {
    if (!openFence) {
      const openMatch = /^[ ]{0,3}(`{3,}|~{3,})([^\n]*)$/.exec(line);
      if (openMatch) {
        const marker = openMatch[1];
        const info = openMatch[2] ?? '';
        const char = marker[0] as '`' | '~';
        if (char === '`' && info.includes('`')) {
          continue;
        }
        const lang = info.trim().split(/\s+/)[0]?.toLowerCase() ?? '';
        openFence = {char, len: marker.length, lang};
      }
    } else {
      const closeMatch = /^[ ]{0,3}(`{3,}|~{3,})[ \t]*$/.exec(line);
      if (closeMatch) {
        const marker = closeMatch[1];
        if (marker[0] === openFence.char && marker.length >= openFence.len) {
          openFence = null;
        }
      }
    }
  }

  if (!openFence) {
    return {text: normalized, unclosedMermaid: false};
  }

  const closer = openFence.char.repeat(openFence.len);
  const suffix = normalized.endsWith('\n') ? closer : `\n${closer}`;
  return {
    text: normalized + suffix,
    unclosedMermaid: openFence.lang === 'mermaid',
  };
}

function normalizeRoots(repoRoots?: Record<string, string>): Array<[string, string]> {
  if (!repoRoots) return [];
  const result: Array<[string, string]> = [];
  for (const [name, root] of Object.entries(repoRoots)) {
    if (typeof root === 'string' && root.startsWith('/')) {
      const trimmed = root.replace(/\/+$/, '');
      if (trimmed) result.push([name, trimmed]);
    }
  }
  return result;
}

function isLikelySourceFilePath(cleanPath: string): boolean {
  if (!cleanPath || cleanPath.endsWith('/')) return false;
  const base = cleanPath.split('/').pop() ?? '';
  if (!base) return false;
  const lowerBase = base.toLowerCase();
  if (KNOWN_BASENAMES.has(lowerBase)) return true;
  const dotIdx = lowerBase.lastIndexOf('.');
  if (dotIdx <= 0 || dotIdx === lowerBase.length - 1) return false;
  return KNOWN_FILE_EXTS.has(lowerBase.slice(dotIdx + 1));
}

export function resolveInlineFilePath(
  rawToken: string,
  ctx: MarkdownContext,
): {absPath: string; display: string} | null {
  const display = (rawToken ?? '').trim();
  if (
    !display ||
    display.length > 320 ||
    /\s/.test(display) ||
    /[<>'"`*|?]/.test(display) ||
    display.includes('://') ||
    display.startsWith('-') ||
    display.startsWith('$')
  ) {
    return null;
  }

  const withoutAnchor = display
    .replace(/#L\d+(?:-L?\d+)?$/i, '')
    .replace(/:\d+(?::\d+)?(?:-\d+(?::\d+)?)?$/, '');

  const normalized = withoutAnchor.replace(/\\/g, '/').replace(/^\.\//, '');
  if (!normalized || normalized.split('/').includes('..')) {
    return null;
  }

  if (!isLikelySourceFilePath(normalized)) {
    return null;
  }

  const roots = normalizeRoots(ctx.repoRoots);
  if (roots.length === 0) {
    return null;
  }

  if (normalized.startsWith('/')) {
    for (const [, root] of roots) {
      if (normalized.startsWith(`${root}/`) && normalized.length > root.length + 1) {
        return {absPath: normalized, display};
      }
    }
    return null;
  }

  const rootMap = new Map<string, string>(roots);
  const changedFiles = ctx.changedFiles;
  if (changedFiles) {
    const exactCandidates = new Set<string>();
    const basenameCandidates = new Set<string>();
    const hasSlash = normalized.includes('/');

    for (const [repoName, files] of Object.entries(changedFiles)) {
      const root = rootMap.get(repoName);
      if (!root || !Array.isArray(files)) continue;
      for (const rel of files) {
        const cleanRel = String(rel ?? '').replace(/\\/g, '/').replace(/^\.\//, '');
        if (!cleanRel) continue;
        if (cleanRel === normalized) {
          exactCandidates.add(`${root}/${cleanRel}`);
        } else if (!hasSlash && cleanRel.endsWith(`/${normalized}`)) {
          basenameCandidates.add(`${root}/${cleanRel}`);
        }
      }
    }

    if (exactCandidates.size === 1) {
      return {absPath: Array.from(exactCandidates)[0], display};
    }
    if (exactCandidates.size > 1) {
      return null;
    }
    if (!hasSlash && basenameCandidates.size === 1) {
      return {absPath: Array.from(basenameCandidates)[0], display};
    }
    if (!hasSlash && basenameCandidates.size > 1) {
      return null;
    }
  }

  if (roots.length === 1 && normalized.includes('/')) {
    return {absPath: `${roots[0][1]}/${normalized}`, display};
  }

  return null;
}

function isEscapedAt(src: string, index: number): boolean {
  let backslashes = 0;
  for (let i = index - 1; i >= 0 && src[i] === '\\'; i--) {
    backslashes++;
  }
  return backslashes % 2 === 1;
}

function findInlineDollarClose(src: string): number {
  if (src.length < 3 || src[0] !== '$' || src[1] === '$') return -1;
  if (/\s/.test(src[1])) return -1;

  for (let i = 1; i < src.length; i++) {
    const ch = src[i];
    if (ch === '\n' || ch === '\r') return -1;
    if (ch === '$' && !isEscapedAt(src, i)) {
      if (i === 1) return -1;
      const prev = src[i - 1];
      const next = src[i + 1];
      if (/\s/.test(prev)) return -1;
      if (next !== undefined && (/[0-9]/.test(next) || next === '$')) return -1;
      return i;
    }
  }
  return -1;
}

const mathBlockExtension: TokenizerAndRendererExtension = {
  name: 'mathBlock',
  level: 'block',
  start(src: string) {
    const match = /^[ ]{0,3}(\$\$|\\\[)/m.exec(src);
    return match ? match.index : undefined;
  },
  tokenizer(src: string) {
    const dollarMatch = /^[ ]{0,3}\$\$(?:\r?\n)?([\s\S]+?)(?:\r?\n)?[ ]{0,3}\$\$[ \t]*(?:\n|$)/.exec(
      src,
    );
    if (dollarMatch) {
      const text = dollarMatch[1].trim();
      if (text) {
        return {
          type: 'mathBlock',
          raw: dollarMatch[0],
          text,
        };
      }
    }

    const bracketMatch = /^[ ]{0,3}\\\[([\s\S]+?)\\\][ \t]*(?:\n|$)/.exec(src);
    if (bracketMatch) {
      const text = bracketMatch[1].trim();
      if (text) {
        return {
          type: 'mathBlock',
          raw: bracketMatch[0],
          text,
        };
      }
    }
    return undefined;
  },
  renderer(token: Tokens.Generic) {
    const expr = String(token.text ?? '');
    const rendered = renderKatexMathMLSync(expr, true);
    if (rendered) {
      return `<div class="md-math-block" data-math-rendered="1">${rendered}</div>\n`;
    }
    return `<div class="md-math-block ad-math-pending" data-math-expr="${esc(expr)}" data-math-display="1"><code>${esc(expr)}</code></div>\n`;
  },
};

const mathInlineExtension: TokenizerAndRendererExtension = {
  name: 'mathInline',
  level: 'inline',
  start(src: string) {
    for (let i = 0; i < src.length; i++) {
      const ch = src[i];
      if (ch === '$' && !isEscapedAt(src, i)) {
        return i;
      }
      if (ch === '\\' && (src[i + 1] === '(' || src[i + 1] === '[') && !isEscapedAt(src, i)) {
        return i;
      }
    }
    return undefined;
  },
  tokenizer(src: string) {
    if (src.startsWith('$$')) {
      const match = /^\$\$([\s\S]+?)\$\$/.exec(src);
      if (match && !match[1].includes('\n\n') && match[1].trim()) {
        return {
          type: 'mathInline',
          raw: match[0],
          text: match[1].trim(),
          displayMode: true,
        };
      }
      return undefined;
    }

    if (src.startsWith('\\[')) {
      const match = /^\\\[([\s\S]+?)\\\]/.exec(src);
      if (match && !match[1].includes('\n\n') && match[1].trim()) {
        return {
          type: 'mathInline',
          raw: match[0],
          text: match[1].trim(),
          displayMode: true,
        };
      }
      return undefined;
    }

    if (src.startsWith('\\(')) {
      const match = /^\\\(([\s\S]+?)\\\)/.exec(src);
      if (match && !match[1].includes('\n\n') && match[1].trim()) {
        return {
          type: 'mathInline',
          raw: match[0],
          text: match[1].trim(),
          displayMode: false,
        };
      }
      return undefined;
    }

    if (src[0] === '$') {
      const closeIdx = findInlineDollarClose(src);
      if (closeIdx > 1) {
        const inner = src.slice(1, closeIdx);
        if (inner.trim()) {
          return {
            type: 'mathInline',
            raw: src.slice(0, closeIdx + 1),
            text: inner,
            displayMode: false,
          };
        }
      }
    }

    return undefined;
  },
  renderer(token: Tokens.Generic) {
    const expr = String(token.text ?? '');
    const displayMode = Boolean(token.displayMode);
    const cls = displayMode ? 'md-math-display' : 'md-math-inline';
    const rendered = renderKatexMathMLSync(expr, displayMode);
    if (rendered) {
      return `<span class="${cls}" data-math-rendered="1">${rendered}</span>`;
    }
    return `<span class="${cls} ad-math-pending" data-math-expr="${esc(expr)}" data-math-display="${displayMode ? '1' : '0'}"><code>${esc(expr)}</code></span>`;
  },
};

function decodeFileUrlToPath(href: string): string {
  const withoutScheme = href.replace(/^file:\/\/(?:localhost)?/i, '');
  const withoutFragment = withoutScheme.split(/[?#]/)[0] ?? '';
  try {
    return decodeURIComponent(withoutFragment);
  } catch {
    return withoutFragment;
  }
}

function countMermaidCodeTokens(tokens: readonly Token[]): number {
  let count = 0;
  for (const token of tokens) {
    if (token.type === 'code') {
      const rawLang = (token.lang ?? '').trim().split(/\s+/)[0]?.toLowerCase() ?? '';
      if (rawLang === 'mermaid') count++;
    }
    if ('tokens' in token && Array.isArray(token.tokens)) {
      count += countMermaidCodeTokens(token.tokens);
    }
    if (token.type === 'list' && Array.isArray(token.items)) {
      for (const item of token.items) {
        if (Array.isArray(item.tokens)) {
          count += countMermaidCodeTokens(item.tokens);
        }
      }
    }
  }
  return count;
}

function buildCacheKey(src: string, ctx: MarkdownContext): string {
  const rootsEntries = Object.entries(ctx.repoRoots ?? {}).sort(([a], [b]) => a.localeCompare(b));
  const changedEntries = Object.entries(ctx.changedFiles ?? {})
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([k, v]) => [k, [...v].sort()]);
  const ctxSig = hashString(
    JSON.stringify({
      l: getUiLocale(),
      s: Boolean(ctx.streaming),
      k: Boolean(getLoadedKatexApi()),
      r: rootsEntries,
      c: changedEntries,
    }),
  );
  return `${ctxSig}:${src.length}:${hashString(src)}:${src}`;
}

export function renderMarkdown(src: string, ctx: MarkdownContext = {}): string {
  if (!src) return '';

  const cacheKey = buildCacheKey(src, ctx);
  const cached = markdownCache.get(cacheKey);
  if (cached) {
    // Promote LRU entry and ensure copyStore stays populated if it was cleared.
    markdownCache.delete(cacheKey);
    markdownCache.set(cacheKey, cached);
    for (const copyText of cached.copyTexts) {
      registerCopyText(copyText);
    }
    return cached.html;
  }

  const streaming = Boolean(ctx.streaming);
  const {text, unclosedMermaid} = preprocessStreamingMarkdown(src, streaming);

  const iconNonce = `adicon_${++renderNonceSeq}_${hashString(cacheKey)}`;
  const fileIconPlaceholder = `<span class="ad-icon-ph">${iconNonce}:file</span>`;
  const copyTexts: string[] = [];

  let totalMermaidBlocks = 0;
  let mermaidIndex = 0;

  const renderer: RendererObject = {
    code({text: codeText, lang}: Tokens.Code) {
      const rawLang = (lang ?? '').trim().split(/\s+/)[0]?.toLowerCase() ?? '';
      const copyId = registerCopyText(codeText);
      copyTexts.push(codeText);

      if (rawLang === 'mermaid') {
        mermaidIndex++;
        const isStreamingThis = unclosedMermaid && mermaidIndex === totalMermaidBlocks;
        const sourceHash = hashString(codeText);
        const mermaidId = `mmd-${sourceHash}-${mermaidIndex}`;
        const streamingAttr = isStreamingThis ? ' data-mermaid-streaming="1"' : '';
        const statusText = isStreamingThis
          ? t('markdown.mermaid_streaming')
          : t('markdown.mermaid_rendering');

        return (
          `<div class="ad-mermaid-card">` +
          `<div class="ad-mermaid-head">` +
          `<span class="ad-mermaid-label">Mermaid</span>` +
          `<div class="ad-mermaid-actions">` +
          `<button class="ad-mermaid-toggle" type="button" data-toggle-mermaid-src="${esc(mermaidId)}" aria-pressed="false">${esc(t('markdown.mermaid_source'))}</button>` +
          `<button class="ad-code-copy" type="button" data-copy-id="${esc(copyId)}" aria-label="${esc(t('markdown.copy_mermaid_aria'))}">${esc(t('markdown.copy'))}</button>` +
          `</div>` +
          `</div>` +
          `<div class="ad-mermaid-stage" data-mermaid-id="${esc(mermaidId)}" data-mermaid-hash="${esc(sourceHash)}"${streamingAttr}>` +
          `<span class="ad-mermaid-status">${esc(statusText)}</span>` +
          `</div>` +
          `<div class="ad-mermaid-source" hidden>` +
          `<pre class="ad-code-pre"><code class="hljs language-plaintext">${esc(codeText)}</code></pre>` +
          `</div>` +
          `</div>\n`
        );
      }

      const {html: highlighted, language} = highlightCode(codeText, rawLang || undefined);
      const displayLang = rawLang || (normalizeLang(lang) === 'plaintext' ? 'text' : normalizeLang(lang));

      return (
        `<div class="ad-code-block">` +
        `<div class="ad-code-head">` +
        `<span class="ad-code-lang">${esc(displayLang)}</span>` +
        `<button class="ad-code-copy" type="button" data-copy-id="${esc(copyId)}" aria-label="${esc(t('markdown.copy_code_aria'))}">${esc(t('markdown.copy'))}</button>` +
        `</div>` +
        `<pre class="ad-code-pre"><code class="hljs language-${esc(language)}">${highlighted}</code></pre>` +
        `</div>\n`
      );
    },

    table(token: Tokens.Table) {
      const headerCells = token.header
        .map((cell) => {
          const cls = cell.align ? ` class="md-align-${cell.align}"` : '';
          return `<th${cls}>${this.parser.parseInline(cell.tokens)}</th>`;
        })
        .join('');

      const bodyRows = token.rows
        .map((row) => {
          const cells = row
            .map((cell) => {
              const cls = cell.align ? ` class="md-align-${cell.align}"` : '';
              return `<td${cls}>${this.parser.parseInline(cell.tokens)}</td>`;
            })
            .join('');
          return `<tr>${cells}</tr>`;
        })
        .join('');

      const tbody = bodyRows ? `<tbody>${bodyRows}</tbody>` : '';
      return `<div class="md-table-wrap"><table><thead><tr>${headerCells}</tr></thead>${tbody}</table></div>\n`;
    },

    link({href, title, text: linkText, tokens}: Tokens.Link) {
      const rawHref = (href ?? '').trim();
      const labelHtml =
        tokens && tokens.length > 0 ? this.parser.parseInline(tokens) : esc(linkText);
      const titleAttr = title ? ` title="${esc(title)}"` : '';

      if (/^file:\/\//i.test(rawHref)) {
        const absPath = decodeFileUrlToPath(rawHref);
        if (absPath) {
          return `<button class="md-file-link" type="button" data-open-file="${esc(absPath)}"${titleAttr}>${fileIconPlaceholder}${labelHtml}</button>`;
        }
      }

      if (/^https?:\/\//i.test(rawHref)) {
        return `<a href="${esc(rawHref)}" data-external-url="${esc(rawHref)}" target="_blank" rel="noopener noreferrer"${titleAttr}>${labelHtml}</a>`;
      }

      if (rawHref.startsWith('#')) {
        return `<a href="${esc(rawHref)}"${titleAttr}>${labelHtml}</a>`;
      }

      return `<span>${labelHtml}</span>`;
    },

    codespan({text: codeText}: Tokens.Codespan) {
      const resolved = resolveInlineFilePath(codeText, ctx);
      if (resolved) {
        return `<button class="md-inline-file" type="button" data-open-file="${esc(resolved.absPath)}">${fileIconPlaceholder}${esc(resolved.display)}</button>`;
      }
      return `<code>${esc(codeText)}</code>`;
    },
  };

  const markedInstance = new Marked({
    gfm: true,
    breaks: false,
    renderer,
    extensions: [mathBlockExtension, mathInlineExtension],
  });

  const tokens = markedInstance.lexer(text);
  totalMermaidBlocks = unclosedMermaid ? countMermaidCodeTokens(tokens) : 0;
  const rawHtml = markedInstance.parser(tokens);

  const purifier = getDomPurifier();
  if (!purifier) {
    return `<pre>${esc(src)}</pre>`;
  }

  let cleanHtml = String(purifier.sanitize(rawHtml, MARKDOWN_PURIFY_CONFIG));
  if (cleanHtml.includes(fileIconPlaceholder)) {
    cleanHtml = cleanHtml.split(fileIconPlaceholder).join(svgIcon('file'));
  }

  if (markdownCache.size >= MARKDOWN_CACHE_LIMIT) {
    const oldestKey = markdownCache.keys().next().value;
    if (oldestKey !== undefined) {
      markdownCache.delete(oldestKey);
    }
  }
  markdownCache.set(cacheKey, {html: cleanHtml, copyTexts});

  return cleanHtml;
}

export function clearMarkdownCache(): void {
  markdownCache.clear();
}
