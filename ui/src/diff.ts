import type {DiffViewMode} from './bridge.ts';
import {esc, svgIcon} from './helpers.ts';
import {highlightCode, inferLangFromPath} from './highlight.ts';
import {t} from './i18n/index.ts';

export type DiffFileStatus = 'modified' | 'added' | 'deleted' | 'renamed' | 'binary';

export interface DiffLine {
  type: 'ctx' | 'add' | 'del';
  oldLine: number | null;
  newLine: number | null;
  content: string;
}

export interface DiffHunk {
  header: string;
  oldStart: number;
  newStart: number;
  lines: DiffLine[];
}

export interface DiffFile {
  oldPath: string;
  newPath: string;
  displayPath: string;
  status: DiffFileStatus;
  additions: number;
  deletions: number;
  hunks: DiffHunk[];
  rawPatch: string;
}

export interface SplitRow {
  left: DiffLine | null;
  right: DiffLine | null;
}

export const DIFF_HIGHLIGHT_LINE_LIMIT = 1500;

const HUNK_HEADER_RE = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/;
const DIFF_GIT_RE = /^diff --git "?a\/(.+?)"? "?b\/(.+?)"?$/;

function cleanDiffPath(raw: string): string {
  let trimmed = raw.split('\t')[0]?.trim() ?? '';
  if (trimmed.startsWith('"') && trimmed.endsWith('"') && trimmed.length >= 2) {
    trimmed = trimmed.slice(1, -1);
  }
  if (trimmed === '/dev/null') return '/dev/null';
  return trimmed.replace(/^[ab]\//, '');
}

function parseSingleDiffBlock(rawBlock: string): DiffFile | null {
  const lines = rawBlock.split('\n');
  if (lines.length > 0 && lines[lines.length - 1] === '') {
    lines.pop();
  }
  if (lines.length === 0) return null;

  let oldPath = '';
  let newPath = '';
  let status: DiffFileStatus = 'modified';
  let hasExplicitStatus = false;
  let additions = 0;
  let deletions = 0;
  const hunks: DiffHunk[] = [];
  let currentHunk: DiffHunk | null = null;
  let oldCursor = 0;
  let newCursor = 0;

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];

    if (i === 0 && line.startsWith('diff --git ')) {
      const m = DIFF_GIT_RE.exec(line);
      if (m) {
        oldPath = m[1];
        newPath = m[2];
      }
      continue;
    }

    const hunkMatch = HUNK_HEADER_RE.exec(line);
    if (hunkMatch) {
      const oldStart = Number.parseInt(hunkMatch[1], 10);
      const newStart = Number.parseInt(hunkMatch[2], 10);
      oldCursor = oldStart;
      newCursor = newStart;
      currentHunk = {
        header: line,
        oldStart,
        newStart,
        lines: [],
      };
      hunks.push(currentHunk);
      continue;
    }

    if (!currentHunk) {
      if (line.startsWith('new file mode ')) {
        status = 'added';
        hasExplicitStatus = true;
      } else if (line.startsWith('deleted file mode ')) {
        status = 'deleted';
        hasExplicitStatus = true;
      } else if (line.startsWith('rename from ')) {
        status = 'renamed';
        hasExplicitStatus = true;
        oldPath = cleanDiffPath(line.slice('rename from '.length));
      } else if (line.startsWith('rename to ')) {
        status = 'renamed';
        hasExplicitStatus = true;
        newPath = cleanDiffPath(line.slice('rename to '.length));
      } else if (line.startsWith('Binary files ') || line.startsWith('GIT binary patch')) {
        status = 'binary';
        hasExplicitStatus = true;
      } else if (line.startsWith('--- ')) {
        const parsed = cleanDiffPath(line.slice(4));
        oldPath = parsed;
        if (parsed === '/dev/null' && !hasExplicitStatus) {
          status = 'added';
        }
      } else if (line.startsWith('+++ ')) {
        const parsed = cleanDiffPath(line.slice(4));
        newPath = parsed;
        if (parsed === '/dev/null' && !hasExplicitStatus) {
          status = 'deleted';
        }
      }
      continue;
    }

    if (line.startsWith('\\')) {
      continue;
    }
    if (line.startsWith('+')) {
      currentHunk.lines.push({
        type: 'add',
        oldLine: null,
        newLine: newCursor++,
        content: line.slice(1),
      });
      additions++;
    } else if (line.startsWith('-')) {
      currentHunk.lines.push({
        type: 'del',
        oldLine: oldCursor++,
        newLine: null,
        content: line.slice(1),
      });
      deletions++;
    } else if (line.startsWith(' ') || line === '') {
      currentHunk.lines.push({
        type: 'ctx',
        oldLine: oldCursor++,
        newLine: newCursor++,
        content: line.startsWith(' ') ? line.slice(1) : '',
      });
    }
  }

  const displayPath =
    newPath && newPath !== '/dev/null'
      ? newPath
      : oldPath && oldPath !== '/dev/null'
        ? oldPath
        : 'patch';

  return {
    oldPath,
    newPath,
    displayPath,
    status,
    additions,
    deletions,
    hunks,
    rawPatch: rawBlock,
  };
}

export function parseUnifiedDiff(patch: string): DiffFile[] {
  if (!patch || !patch.trim()) return [];
  const normalized = patch.replace(/\r\n/g, '\n').replace(/\r/g, '\n');
  const allLines = normalized.split('\n');

  const blocks: string[][] = [];
  let current: string[] = [];
  let sawDiffGit = false;

  for (const line of allLines) {
    if (line.startsWith('diff --git ')) {
      sawDiffGit = true;
      if (current.length > 0) {
        blocks.push(current);
      }
      current = [line];
    } else if (sawDiffGit || current.length > 0 || line.trim() !== '') {
      current.push(line);
    }
  }
  if (current.length > 0) {
    blocks.push(current);
  }

  const files: DiffFile[] = [];
  for (const blockLines of blocks) {
    const parsed = parseSingleDiffBlock(blockLines.join('\n'));
    if (parsed) {
      files.push(parsed);
    }
  }
  return files;
}

export function buildSplitRows(lines: DiffLine[]): SplitRow[] {
  const rows: SplitRow[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (line.type === 'ctx') {
      rows.push({left: line, right: line});
      i++;
      continue;
    }

    const dels: DiffLine[] = [];
    while (i < lines.length && lines[i].type === 'del') {
      dels.push(lines[i]);
      i++;
    }
    const adds: DiffLine[] = [];
    while (i < lines.length && lines[i].type === 'add') {
      adds.push(lines[i]);
      i++;
    }

    const pairCount = Math.max(dels.length, adds.length);
    for (let k = 0; k < pairCount; k++) {
      rows.push({
        left: dels[k] ?? null,
        right: adds[k] ?? null,
      });
    }
  }
  return rows;
}

function statusBadgeLabel(status: DiffFileStatus): string {
  switch (status) {
    case 'added':
      return 'A';
    case 'deleted':
      return 'D';
    case 'renamed':
      return 'R';
    case 'binary':
      return 'BIN';
    default:
      return 'M';
  }
}

function resolveDiffAbsPath(file: DiffFile, repoRoots?: Record<string, string>): string | undefined {
  if (file.status === 'deleted' || !file.displayPath || file.displayPath === 'patch') {
    return undefined;
  }
  if (file.displayPath.startsWith('/')) {
    return file.displayPath;
  }
  if (!repoRoots) return undefined;
  const entries = Object.entries(repoRoots).filter(([, root]) => typeof root === 'string' && root.length > 0);
  if (entries.length === 0) return undefined;

  for (const [repoName, root] of entries) {
    const cleanRoot = root.replace(/\/+$/, '');
    if (file.displayPath.startsWith(`${repoName}/`)) {
      return `${cleanRoot}/${file.displayPath.slice(repoName.length + 1)}`;
    }
  }

  if (entries.length === 1) {
    const cleanRoot = entries[0][1].replace(/\/+$/, '');
    return `${cleanRoot}/${file.displayPath}`;
  }

  return undefined;
}

export function renderDiffFileCard(
  file: DiffFile,
  opts: {mode: DiffViewMode; collapsed: boolean; absPath?: string; fileKey: string},
): string {
  const totalLines = file.hunks.reduce((sum, h) => sum + h.lines.length, 0);
  const skipHighlight = totalLines > DIFF_HIGHLIGHT_LINE_LIMIT;
  const lang = skipHighlight
    ? 'plaintext'
    : inferLangFromPath(file.newPath && file.newPath !== '/dev/null' ? file.newPath : file.displayPath);

  const renderCode = (content: string): string => {
    if (skipHighlight || lang === 'plaintext' || !content) {
      return esc(content);
    }
    return highlightCode(content, lang).html;
  };

  const pathLabel =
    file.status === 'renamed' && file.oldPath && file.oldPath !== file.newPath
      ? `${esc(file.oldPath)} → ${esc(file.newPath)}`
      : esc(file.displayPath);

  const largeNotice = skipHighlight
    ? `<span class="diff-large-hint">${esc(t('diff.large_file_hint'))}</span>`
    : '';
  const openBtn =
    opts.absPath && file.status !== 'deleted'
      ? `<button class="diff-open-btn" type="button" data-open-file="${esc(opts.absPath)}">${svgIcon('file')}<span>${esc(t('diff.open_file'))}</span></button>`
      : '';

  let bodyHtml = '';
  if (!opts.collapsed) {
    if (file.status === 'binary' && file.hunks.length === 0) {
      bodyHtml = `<div class="diff-binary-notice">${esc(t('diff.binary_changed'))}</div>`;
    } else if (file.hunks.length === 0) {
      bodyHtml = `<div class="diff-empty-notice">${esc(t('diff.no_text_changes'))}</div>`;
    } else if (opts.mode === 'split') {
      const tbody = file.hunks
        .map((hunk) => {
          const rowsHtml = buildSplitRows(hunk.lines)
            .map((row) => {
              const leftHtml = row.left
                ? `<td class="diff-num diff-side-${row.left.type}" aria-hidden="true">${row.left.oldLine ?? ''}</td>` +
                  `<td class="diff-sign diff-side-${row.left.type}" aria-hidden="true">${row.left.type === 'del' ? '-' : ' '}</td>` +
                  `<td class="diff-code diff-side-${row.left.type}">${renderCode(row.left.content)}</td>`
                : '<td class="diff-num diff-empty" aria-hidden="true"></td>' +
                  '<td class="diff-sign diff-empty" aria-hidden="true"></td>' +
                  '<td class="diff-code diff-empty"></td>';

              const rightHtml = row.right
                ? `<td class="diff-num diff-side-${row.right.type}" aria-hidden="true">${row.right.newLine ?? ''}</td>` +
                  `<td class="diff-sign diff-side-${row.right.type}" aria-hidden="true">${row.right.type === 'add' ? '+' : ' '}</td>` +
                  `<td class="diff-code diff-side-${row.right.type}">${renderCode(row.right.content)}</td>`
                : '<td class="diff-num diff-empty" aria-hidden="true"></td>' +
                  '<td class="diff-sign diff-empty" aria-hidden="true"></td>' +
                  '<td class="diff-code diff-empty"></td>';

              return `<tr class="diff-row">${leftHtml}${rightHtml}</tr>`;
            })
            .join('');
          return `<tr class="diff-hunk-row"><td class="diff-hunk-cell" colspan="6">${esc(hunk.header)}</td></tr>${rowsHtml}`;
        })
        .join('');
      bodyHtml = `<div class="diff-table-wrap"><table class="diff-table-split"><tbody>${tbody}</tbody></table></div>`;
    } else {
      const tbody = file.hunks
        .map((hunk) => {
          const rowsHtml = hunk.lines
            .map((line) => {
              const sign = line.type === 'add' ? '+' : line.type === 'del' ? '-' : ' ';
              return (
                `<tr class="diff-row diff-row-${line.type}">` +
                `<td class="diff-num" aria-hidden="true">${line.oldLine ?? ''}</td>` +
                `<td class="diff-num" aria-hidden="true">${line.newLine ?? ''}</td>` +
                `<td class="diff-sign" aria-hidden="true">${sign}</td>` +
                `<td class="diff-code">${renderCode(line.content)}</td>` +
                `</tr>`
              );
            })
            .join('');
          return `<tr class="diff-hunk-row"><td class="diff-hunk-cell" colspan="4">${esc(hunk.header)}</td></tr>${rowsHtml}`;
        })
        .join('');
      bodyHtml = `<div class="diff-table-wrap"><table class="diff-table-unified"><tbody>${tbody}</tbody></table></div>`;
    }
  }

  return (
    `<section class="diff-card" data-file-key="${esc(opts.fileKey)}"${opts.collapsed ? ' data-collapsed="1"' : ''}>` +
    `<div class="diff-card-head">` +
    `<button class="diff-card-toggle" type="button" data-toggle-diff-file="${esc(opts.fileKey)}" aria-expanded="${opts.collapsed ? 'false' : 'true'}">` +
    `${svgIcon(opts.collapsed ? 'chevron-right' : 'chevron-down')}` +
    `<span class="diff-status diff-status-${esc(file.status)}">${statusBadgeLabel(file.status)}</span>` +
    `<span class="diff-card-path">${pathLabel}</span>` +
    `</button>` +
    `<div class="diff-card-actions">` +
    `${largeNotice}` +
    `<span class="diff-stat"><span class="diff-stat-add">+${file.additions}</span><span class="diff-stat-del">-${file.deletions}</span></span>` +
    `${openBtn}` +
    `</div>` +
    `</div>` +
    `${bodyHtml}` +
    `</section>`
  );
}

export function renderDiffFiles(
  files: DiffFile[],
  opts: {
    mode: DiffViewMode;
    collapsedKeys: ReadonlySet<string>;
    runId: string;
    taskId: string;
    repoRoots?: Record<string, string>;
  },
): string {
  if (files.length === 0) return '';
  const cards = files
    .map((file) => {
      const fileKey = `diff:${opts.runId}:${opts.taskId}:${file.displayPath}`;
      const collapsed = opts.collapsedKeys.has(fileKey);
      const absPath = resolveDiffAbsPath(file, opts.repoRoots);
      return renderDiffFileCard(file, {
        mode: opts.mode,
        collapsed,
        absPath,
        fileKey,
      });
    })
    .join('');
  return `<div class="diff-file-list">${cards}</div>`;
}
