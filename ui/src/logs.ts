import {esc} from './helpers.ts';

const LEADING_TS_RE =
  /^(\s*\[?)(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?|\d{2}:\d{2}:\d{2}(?:[.,]\d+)?)(\]?)(?=\s|$)/;

const TOKEN_RE =
  /(?<![A-Za-z0-9_<:/])(\/[A-Za-z0-9._-]+(?:\/[A-Za-z0-9._-]+)+)|\b(ERROR|FATAL|Traceback|Exception|WARNING|WARN|INFO)\b/g;

const KNOWN_PATH_EXTS = new Set([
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
]);

const KNOWN_BASENAMES = new Set(['readme', 'makefile', 'dockerfile', 'license']);

function normalizeRoots(repoRoots?: Record<string, string>): string[] {
  if (!repoRoots) return [];
  const roots: string[] = [];
  for (const root of Object.values(repoRoots)) {
    if (typeof root === 'string' && root.startsWith('/')) {
      const trimmed = root.replace(/\/+$/, '');
      if (trimmed) roots.push(trimmed);
    }
  }
  return roots;
}

function splitTrailingPunctuation(rawPath: string): {cleanPath: string; trailing: string} {
  let end = rawPath.length;
  while (end > 1 && /[.,;:!?'"`)\]]/.test(rawPath[end - 1])) {
    end--;
  }
  return {
    cleanPath: rawPath.slice(0, end),
    trailing: rawPath.slice(end),
  };
}

function isClickableAbsPath(candidate: string, roots: readonly string[]): boolean {
  for (const root of roots) {
    if (candidate.startsWith(`${root}/`) && candidate.length > root.length + 1) {
      return true;
    }
  }
  const base = candidate.split('/').pop() ?? '';
  if (!base) return false;
  const lowerBase = base.toLowerCase();
  if (KNOWN_BASENAMES.has(lowerBase)) return true;
  const dotIdx = lowerBase.lastIndexOf('.');
  if (dotIdx <= 0 || dotIdx === lowerBase.length - 1) return false;
  return KNOWN_PATH_EXTS.has(lowerBase.slice(dotIdx + 1));
}

function levelClassName(level: string): string {
  if (level === 'WARN' || level === 'WARNING') return 'log-level-warn';
  if (level === 'INFO') return 'log-level-info';
  return 'log-level-err';
}

function renderLogLine(rawLine: string, roots: readonly string[]): string {
  if (!rawLine) return '';
  let out = '';
  let rest = rawLine;

  const tsMatch = LEADING_TS_RE.exec(rawLine);
  if (tsMatch) {
    const [full, open, ts, close] = tsMatch;
    out += `${esc(open)}<span class="log-ts">${esc(ts)}</span>${esc(close)}`;
    rest = rawLine.slice(full.length);
  }

  TOKEN_RE.lastIndex = 0;
  let cursor = 0;
  let match: RegExpExecArray | null;
  while ((match = TOKEN_RE.exec(rest)) !== null) {
    const start = match.index;
    if (start > cursor) {
      out += esc(rest.slice(cursor, start));
    }
    const [fullToken, pathToken, levelToken] = match;
    if (pathToken) {
      const {cleanPath, trailing} = splitTrailingPunctuation(pathToken);
      if (isClickableAbsPath(cleanPath, roots)) {
        out += `<button class="log-path-link" type="button" data-open-file="${esc(cleanPath)}">${esc(cleanPath)}</button>${esc(trailing)}`;
      } else {
        out += esc(fullToken);
      }
    } else if (levelToken) {
      out += `<span class="${levelClassName(levelToken)}">${esc(levelToken)}</span>`;
    } else {
      out += esc(fullToken);
    }
    cursor = start + fullToken.length;
  }

  if (cursor < rest.length) {
    out += esc(rest.slice(cursor));
  }

  return out;
}

export function renderLogHtml(text: string, repoRoots?: Record<string, string>): string {
  if (!text) return '';
  const roots = normalizeRoots(repoRoots);
  const normalized = text.replace(/\r\n/g, '\n').replace(/\r/g, '\n');
  const linesHtml = normalized
    .split('\n')
    .map((line) => `<div class="log-line">${renderLogLine(line, roots)}</div>`)
    .join('\n');
  return `<div class="log-view">${linesHtml}</div>`;
}
