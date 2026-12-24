import type {HLJSApi, LanguageFn} from 'highlight.js';
import hljsCore from 'highlight.js/lib/core';
import bash from 'highlight.js/lib/languages/bash';
import c from 'highlight.js/lib/languages/c';
import cpp from 'highlight.js/lib/languages/cpp';
import css from 'highlight.js/lib/languages/css';
import diff from 'highlight.js/lib/languages/diff';
import dockerfile from 'highlight.js/lib/languages/dockerfile';
import go from 'highlight.js/lib/languages/go';
import ini from 'highlight.js/lib/languages/ini';
import java from 'highlight.js/lib/languages/java';
import javascript from 'highlight.js/lib/languages/javascript';
import json from 'highlight.js/lib/languages/json';
import markdown from 'highlight.js/lib/languages/markdown';
import plaintext from 'highlight.js/lib/languages/plaintext';
import python from 'highlight.js/lib/languages/python';
import rust from 'highlight.js/lib/languages/rust';
import shell from 'highlight.js/lib/languages/shell';
import sql from 'highlight.js/lib/languages/sql';
import typescript from 'highlight.js/lib/languages/typescript';
import xml from 'highlight.js/lib/languages/xml';
import yaml from 'highlight.js/lib/languages/yaml';
import {esc} from './helpers.ts';

const hljs: HLJSApi = hljsCore;

const LANGUAGES: ReadonlyArray<[string, LanguageFn]> = [
  ['typescript', typescript],
  ['javascript', javascript],
  ['python', python],
  ['bash', bash],
  ['shell', shell],
  ['json', json],
  ['yaml', yaml],
  ['css', css],
  ['xml', xml],
  ['markdown', markdown],
  ['sql', sql],
  ['go', go],
  ['rust', rust],
  ['java', java],
  ['cpp', cpp],
  ['c', c],
  ['diff', diff],
  ['ini', ini],
  ['dockerfile', dockerfile],
  ['plaintext', plaintext],
];

const REGISTERED_LANGS = new Set<string>();
for (const [name, grammar] of LANGUAGES) {
  hljs.registerLanguage(name, grammar);
  REGISTERED_LANGS.add(name);
}

const LANG_ALIASES: Record<string, string> = {
  ts: 'typescript',
  tsx: 'typescript',
  mts: 'typescript',
  cts: 'typescript',
  js: 'javascript',
  jsx: 'javascript',
  mjs: 'javascript',
  cjs: 'javascript',
  node: 'javascript',
  py: 'python',
  pyi: 'python',
  python3: 'python',
  sh: 'bash',
  zsh: 'bash',
  ksh: 'bash',
  console: 'shell',
  shellsession: 'shell',
  jsonc: 'json',
  json5: 'json',
  jsonl: 'json',
  yml: 'yaml',
  scss: 'css',
  less: 'css',
  html: 'xml',
  htm: 'xml',
  xhtml: 'xml',
  svg: 'xml',
  vue: 'xml',
  svelte: 'xml',
  md: 'markdown',
  mdx: 'markdown',
  mkd: 'markdown',
  postgres: 'sql',
  postgresql: 'sql',
  mysql: 'sql',
  sqlite: 'sql',
  golang: 'go',
  rs: 'rust',
  cc: 'cpp',
  cxx: 'cpp',
  'c++': 'cpp',
  hpp: 'cpp',
  hh: 'cpp',
  hxx: 'cpp',
  h: 'c',
  patch: 'diff',
  udiff: 'diff',
  toml: 'ini',
  conf: 'ini',
  cfg: 'ini',
  properties: 'ini',
  env: 'ini',
  docker: 'dockerfile',
  txt: 'plaintext',
  text: 'plaintext',
  plain: 'plaintext',
  none: 'plaintext',
  raw: 'plaintext',
};

export function normalizeLang(lang: string | undefined | null): string {
  if (!lang) return 'plaintext';
  const token = lang.trim().split(/\s+/)[0]?.toLowerCase().replace(/^\./, '') ?? '';
  if (!token) return 'plaintext';
  const mapped = LANG_ALIASES[token] ?? token;
  return REGISTERED_LANGS.has(mapped) ? mapped : 'plaintext';
}

export function inferLangFromPath(filePath: string): string {
  if (!filePath) return 'plaintext';
  const cleaned = filePath
    .replace(/\\/g, '/')
    .split(/[?#]/)[0]
    .replace(/:\d+(?::\d+)?$/, '')
    .trim();
  const base = cleaned.split('/').pop()?.toLowerCase() ?? '';
  if (!base) return 'plaintext';

  if (base === 'dockerfile' || base.startsWith('dockerfile.')) return 'dockerfile';
  if (base === 'makefile' || base === 'gnumakefile' || base === '.bashrc' || base === '.zshrc' || base === '.profile') {
    return 'bash';
  }
  if (base === '.env' || base.startsWith('.env.')) return 'ini';

  const dotIdx = base.lastIndexOf('.');
  if (dotIdx < 0 || dotIdx === base.length - 1) return 'plaintext';
  const ext = base.slice(dotIdx + 1);
  return normalizeLang(ext);
}

export function highlightCode(code: string, langHint?: string | null): {html: string; language: string} {
  const language = normalizeLang(langHint);
  if (language === 'plaintext') {
    return {html: esc(code), language: 'plaintext'};
  }
  if (!code) {
    return {html: '', language};
  }
  try {
    const res = hljs.highlight(code, {language, ignoreIllegals: true});
    return {html: res.value, language};
  } catch {
    return {html: esc(code), language: 'plaintext'};
  }
}
