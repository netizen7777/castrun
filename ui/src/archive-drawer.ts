import type {
  ArchiveBlockedItem,
  ArchiveCandidate,
  ArchiveEntry,
  ArchivePurgeResult,
  ArchiveRepoWarning,
  ArchiveRunResult,
  ArchiveScanResult,
} from './bridge.ts';
import {esc} from './helpers.ts';
import {t} from './i18n/index.ts';

export type ArchiveDrawerTabId = 'candidates' | 'purge' | 'repo';

export const ARCHIVE_BLOCK_REASON_CODES = [
  'active_status',
  'uncleaned_worktree',
  'referenced_by_active_run',
  'pinned',
  'within_recent_quota',
  'git_tracked',
  'unsafe_path',
  'non_git_degraded',
] as const;

export type ArchiveBlockReasonCode = (typeof ARCHIVE_BLOCK_REASON_CODES)[number];

const KNOWN_BLOCK_REASON_SET = new Set<string>(ARCHIVE_BLOCK_REASON_CODES);
const VALID_DRAWER_TABS = new Set<string>(['candidates', 'purge', 'repo']);

export interface ArchivedOverviewEntry extends ArchiveEntry {
  title?: string;
  task_count?: number;
  task_status_counts?: Record<string, number>;
  tasks?: ReadonlyArray<{status?: string}>;
  related_plan_paths?: readonly string[];
  plan_paths?: readonly string[];
  days_until_purgeable?: number;
  raw_size_bytes?: number;
  compressed_size_bytes?: number;
}

export interface ArchivedOverviewCardOptions {
  busy?: boolean;
  purgeAfterArchiveDays?: number;
  nowMs?: number;
}

export interface PurgeConfirmModalOptions {
  count: number;
  totalBytes: number;
  labels?: readonly string[];
  doc?: Document;
}

export interface CreateArchiveDrawerOptions {
  initialScan?: ArchiveScanResult | null;
  initialArchivedList?: readonly ArchiveEntry[];
  onRefreshScan: () =>
    | Promise<ArchiveScanResult | null | void>
    | ArchiveScanResult
    | null
    | void;
  onArchiveSelected: (
    ids: string[],
  ) => Promise<ArchiveRunResult | void> | ArchiveRunResult | void;
  onPurgeSelected: (
    ids: string[],
  ) => Promise<ArchivePurgeResult | void> | ArchivePurgeResult | void;
  onTogglePin: (id: string, pinned: boolean) => Promise<unknown> | unknown;
  onDryRun?: (ids: string[]) => Promise<ArchiveRunResult | void> | ArchiveRunResult | void;
  onCopyPath?: (path: string) => Promise<unknown> | unknown;
  onOpenFile?: (path: string) => Promise<unknown> | unknown;
  onClose?: () => void;
  onNotice?: (message: string) => void;
  onError?: (message: string, err?: unknown) => void;
  doc?: Document;
}

export interface ArchiveDrawerController {
  readonly element: HTMLElement;
  open(initialTab?: ArchiveDrawerTabId | string): void;
  close(): void;
  isOpen(): boolean;
  getActiveTab(): ArchiveDrawerTabId;
  setScanResult(scan: ArchiveScanResult | null, archivedList?: readonly ArchiveEntry[]): void;
  setArchivedList(entries: readonly ArchiveEntry[]): void;
  refresh(): Promise<void>;
  destroy(): void;
}

type FeedbackTone = 'info' | 'ok' | 'error';

export function formatBytes(bytes: number): string {
  if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes <= 0) {
    return '0 B';
  }
  if (bytes < 1024) {
    return `${Math.round(bytes)} B`;
  }
  const kb = bytes / 1024;
  if (kb < 1024) {
    return `${kb.toFixed(1).replace(/\.0$/, '')} KB`;
  }
  const mb = kb / 1024;
  if (mb < 1024) {
    return `${mb.toFixed(1).replace(/\.0$/, '')} MB`;
  }
  const gb = mb / 1024;
  return `${gb.toFixed(2).replace(/\.?0+$/, '')} GB`;
}

export function resolveBlockReasonLabel(code: string): string {
  const normalized = typeof code === 'string' ? code.trim() : '';
  if (!normalized) return '';
  if (KNOWN_BLOCK_REASON_SET.has(normalized)) {
    const key = `archive.block_reason.${normalized}`;
    const translated = t(key);
    if (translated && translated !== key) {
      return translated;
    }
  }
  const fallbackKey = `archive.block_reason.${normalized}`;
  const fallbackTranslated = t(fallbackKey);
  if (fallbackTranslated && fallbackTranslated !== fallbackKey) {
    return fallbackTranslated;
  }
  return normalized;
}

function resolveKindLabel(kind: string | undefined): string {
  const normalized = (kind || '').trim().toLowerCase();
  if (normalized === 'run' || normalized === 'plan' || normalized === 'repo_temp') {
    const key = `archive.item.kind.${normalized}`;
    const translated = t(key);
    if (translated && translated !== key) return translated;
  }
  return kind || 'item';
}

function resolveCandidateId(item: {item_id?: string; id?: string}): string {
  const raw = (item.item_id || item.id || '').trim();
  return raw;
}

function resolveCandidateLabel(item: ArchiveCandidate): string {
  return (item.run_name || item.id || item.item_id || item.path || '').trim();
}

function resolveEntryLabel(entry: ArchivedOverviewEntry): string {
  return (entry.run_name || entry.title || entry.id || entry.item_id || '').trim();
}

function resolveBlockedReasons(
  item: ArchiveBlockedItem & {block_reason?: string},
): string[] {
  const reasons: string[] = [];
  if (Array.isArray(item.blocked_reasons)) {
    for (const r of item.blocked_reasons) {
      if (typeof r === 'string' && r.trim() && !reasons.includes(r.trim())) {
        reasons.push(r.trim());
      }
    }
  }
  if (typeof item.block_reason === 'string' && item.block_reason.trim()) {
    const single = item.block_reason.trim();
    if (!reasons.includes(single)) reasons.push(single);
  }
  return reasons;
}

function resolveTaskBreakdown(entry: ArchivedOverviewEntry): {
  total: number;
  counts: Record<string, number>;
} | null {
  const counts: Record<string, number> = {};
  if (entry.task_status_counts && typeof entry.task_status_counts === 'object') {
    let sum = 0;
    for (const [status, val] of Object.entries(entry.task_status_counts)) {
      if (typeof val === 'number' && Number.isFinite(val) && val > 0) {
        counts[status] = Math.floor(val);
        sum += Math.floor(val);
      }
    }
    const total =
      typeof entry.task_count === 'number' && Number.isFinite(entry.task_count)
        ? Math.max(sum, Math.floor(entry.task_count))
        : sum;
    if (total > 0) return {total, counts};
  }
  if (Array.isArray(entry.tasks) && entry.tasks.length > 0) {
    for (const task of entry.tasks) {
      const st = (task?.status || 'unknown').trim() || 'unknown';
      counts[st] = (counts[st] || 0) + 1;
    }
    return {total: entry.tasks.length, counts};
  }
  if (typeof entry.task_count === 'number' && Number.isFinite(entry.task_count) && entry.task_count > 0) {
    return {total: Math.floor(entry.task_count), counts};
  }
  return null;
}

function computeDaysUntilPurgeable(
  entry: ArchivedOverviewEntry,
  options?: ArchivedOverviewCardOptions,
): number | null {
  if (typeof entry.days_until_purgeable === 'number' && Number.isFinite(entry.days_until_purgeable)) {
    return Math.max(0, Math.ceil(entry.days_until_purgeable));
  }
  if (
    typeof options?.purgeAfterArchiveDays === 'number' &&
    Number.isFinite(options.purgeAfterArchiveDays) &&
    entry.archived_at
  ) {
    const archivedTs = Date.parse(entry.archived_at);
    if (Number.isFinite(archivedTs)) {
      const nowMs = options.nowMs ?? Date.now();
      const elapsedDays = Math.max(0, (nowMs - archivedTs) / (24 * 60 * 60 * 1000));
      return Math.max(0, Math.ceil(options.purgeAfterArchiveDays - elapsedDays));
    }
  }
  return null;
}

function formatSavingsMeta(rawBytes: number | undefined, compressedBytes: number): string {
  const compressedText = formatBytes(compressedBytes);
  if (typeof rawBytes === 'number' && Number.isFinite(rawBytes) && rawBytes > 0) {
    const rawText = formatBytes(rawBytes);
    const savedPct = Math.max(0, Math.round(((rawBytes - compressedBytes) / rawBytes) * 100));
    return `${rawText} -> ${compressedText} (-${savedPct}%)`;
  }
  return compressedText;
}

export function renderArchivedOverviewCard(
  entry: ArchivedOverviewEntry,
  options?: ArchivedOverviewCardOptions,
): string {
  const busy = Boolean(options?.busy);
  const itemId = resolveCandidateId(entry);
  const title = resolveEntryLabel(entry);
  const kindLabel = resolveKindLabel(entry.kind);
  const workspace = (entry.workspace || entry.workspace_key || '').trim();
  const status = (entry.status || '').trim();
  const rawBytes = entry.original_size_bytes ?? entry.raw_size_bytes;
  const compressedBytes =
    typeof entry.archive_size_bytes === 'number'
      ? entry.archive_size_bytes
      : typeof entry.compressed_size_bytes === 'number'
        ? entry.compressed_size_bytes
        : 0;
  const sizeText = formatSavingsMeta(rawBytes, compressedBytes);
  const archivedAtText = entry.archived_at
    ? t('archive.item.archived_at', {time: entry.archived_at})
    : '';
  const taskBreakdown = resolveTaskBreakdown(entry);
  const planPaths = (
    Array.isArray(entry.related_plan_paths)
      ? entry.related_plan_paths
      : Array.isArray(entry.plan_paths)
        ? entry.plan_paths
        : []
  )
    .map((p) => (typeof p === 'string' ? p.trim() : ''))
    .filter(Boolean);
  const daysUntilPurgeable = computeDaysUntilPurgeable(entry, options);

  const taskSummaryHtml = taskBreakdown
    ? `<div class="archive-overview-tasks" data-task-count="${esc(taskBreakdown.total)}">
        <span class="archive-overview-meta-chip">${esc(taskBreakdown.total)} ${esc(t('settings.unit.items'))}</span>
        ${Object.entries(taskBreakdown.counts)
          .map(
            ([st, cnt]) =>
              `<span class="archive-overview-status-chip" data-task-status="${esc(st)}">${esc(st)}: ${esc(cnt)}</span>`,
          )
          .join('')}
      </div>`
    : '';

  const planPathsHtml =
    planPaths.length > 0
      ? `<ul class="archive-overview-plan-paths">
          ${planPaths.map((p) => `<li class="archive-overview-plan-path"><code>${esc(p)}</code></li>`).join('')}
        </ul>`
      : '';

  const purgeCountdownHtml =
    daysUntilPurgeable !== null
      ? `<span class="archive-overview-purge-days" data-days-until-purgeable="${esc(daysUntilPurgeable)}">${esc(
          `${daysUntilPurgeable} ${t('settings.unit.days')}`,
        )}</span>`
      : '';

  const pinLabel = entry.pinned ? t('archive.header.unpin') : t('archive.header.pin');

  return `
    <section class="archive-overview-card${entry.pinned ? ' is-pinned' : ''}" data-archive-item-id="${esc(itemId)}">
      <div class="archive-overview-card-banner">
        <span class="archive-overview-banner-title">${esc(t('archive.preview.banner_title'))}</span>
        <span class="archive-overview-banner-desc">${esc(t('archive.preview.banner_desc'))}</span>
      </div>
      <header class="archive-overview-card-header">
        <div class="archive-overview-card-heading">
          <span class="archive-kind-badge" data-kind="${esc(entry.kind)}">${esc(kindLabel)}</span>
          <h3 class="archive-overview-card-title">${esc(title)}</h3>
          ${
            entry.id && title !== entry.id
              ? `<code class="archive-overview-card-id">${esc(entry.id)}</code>`
              : ''
          }
        </div>
        <div class="archive-overview-card-badges">
          ${
            status
              ? `<span class="archive-status-badge" data-status="${esc(status)}">${esc(status)}</span>`
              : ''
          }
          ${
            entry.pinned
              ? `<span class="archive-pinned-badge">${esc(t('archive.header.pinned_badge'))}</span>`
              : ''
          }
        </div>
      </header>
      <div class="archive-overview-card-meta">
        ${workspace ? `<span class="archive-overview-workspace">${esc(workspace)}</span>` : ''}
        ${archivedAtText ? `<span class="archive-overview-archived-at">${esc(archivedAtText)}</span>` : ''}
        <span class="archive-overview-size">${esc(sizeText)}</span>
        ${purgeCountdownHtml}
      </div>
      ${taskSummaryHtml}
      ${planPathsHtml}
      <div class="archive-overview-card-actions">
        <button
          type="button"
          class="archive-action-btn"
          data-archive-action="preview"
          data-item-id="${esc(itemId)}"
          ${busy ? 'disabled' : ''}
        >${esc(t('archive.item.preview_btn'))}</button>
        <button
          type="button"
          class="archive-action-btn archive-action-primary"
          data-archive-action="restore"
          data-item-id="${esc(itemId)}"
          ${busy ? 'disabled' : ''}
        >${esc(t('archive.preview.restore_btn'))}</button>
        <button
          type="button"
          class="archive-action-btn"
          data-archive-action="toggle-pin"
          data-item-id="${esc(itemId)}"
          data-pinned="${entry.pinned ? 'true' : 'false'}"
          ${busy ? 'disabled' : ''}
        >${esc(pinLabel)}</button>
        <button
          type="button"
          class="archive-action-btn archive-action-danger"
          data-archive-action="purge"
          data-item-id="${esc(itemId)}"
          ${busy || entry.pinned ? 'disabled' : ''}
        >${esc(t('archive.preview.purge_btn'))}</button>
      </div>
    </section>
  `;
}

function setButtonDisabled(btn: HTMLButtonElement, disabled: boolean): void {
  btn.disabled = disabled;
  if (disabled) {
    btn.setAttribute('disabled', '');
  } else {
    btn.removeAttribute('disabled');
  }
}

function readCheckboxChecked(input: HTMLInputElement): boolean {
  if (typeof input.checked === 'boolean') return input.checked;
  return typeof input.hasAttribute === 'function' ? input.hasAttribute('checked') : false;
}

export function openPurgeConfirmModal(options: PurgeConfirmModalOptions): Promise<boolean> {
  const doc = options.doc ?? document;
  const count = Math.max(0, Math.floor(options.count));
  const sizeText = formatBytes(options.totalBytes);
  const rawLabels = Array.isArray(options.labels)
    ? options.labels.map((s) => String(s ?? '').trim()).filter(Boolean)
    : [];
  const maxSample = 8;
  const shownLabels = rawLabels.slice(0, maxSample);
  const hiddenCount = Math.max(0, rawLabels.length - shownLabels.length);

  return new Promise<boolean>((resolve) => {
    let settled = false;

    const backdrop = doc.createElement('div');
    backdrop.className = 'archive-purge-modal-backdrop';
    backdrop.setAttribute('role', 'dialog');
    backdrop.setAttribute('aria-modal', 'true');
    backdrop.setAttribute('aria-label', t('archive.purge_modal.title'));

    const samplesHtml =
      shownLabels.length > 0
        ? `<ul class="archive-purge-modal-samples">
            ${shownLabels.map((lbl) => `<li><code>${esc(lbl)}</code></li>`).join('')}
            ${hiddenCount > 0 ? `<li class="archive-purge-modal-more">+${esc(hiddenCount)}</li>` : ''}
          </ul>`
        : '';

    backdrop.innerHTML = `
      <div class="archive-purge-modal">
        <header class="archive-purge-modal-header">
          <h3 class="archive-purge-modal-title">${esc(t('archive.purge_modal.title'))}</h3>
          <button
            type="button"
            class="archive-purge-modal-close"
            data-purge-action="cancel"
            aria-label="${esc(t('common.close'))}"
          >✕</button>
        </header>
        <div class="archive-purge-modal-body">
          <p class="archive-purge-modal-desc">${esc(
            t('archive.purge_modal.desc', {count, size: sizeText}),
          )}</p>
          <div class="archive-purge-modal-summary">${esc(
            t('archive.purge_modal.count_summary', {count, size: sizeText}),
          )}</div>
          ${samplesHtml}
          <p class="archive-purge-modal-warning">${esc(
            t('archive.purge_modal.irreversible_warning'),
          )}</p>
          <label class="archive-purge-modal-confirm-row">
            <input type="checkbox" class="archive-purge-confirm-checkbox" data-purge-confirm-checkbox />
            <span>${esc(t('archive.purge_modal.confirm_checkbox'))}</span>
          </label>
        </div>
        <footer class="archive-purge-modal-footer">
          <button type="button" class="archive-btn" data-purge-action="cancel">${esc(
            t('common.cancel'),
          )}</button>
          <button type="button" class="archive-btn archive-btn-danger" data-purge-action="confirm" disabled>${esc(
            t('archive.purge_modal.confirm_btn'),
          )}</button>
        </footer>
      </div>
    `;

    const checkboxEl = backdrop.querySelector(
      '[data-purge-confirm-checkbox]',
    ) as HTMLInputElement;
    const confirmBtnEl = backdrop.querySelector(
      '[data-purge-action="confirm"]',
    ) as HTMLButtonElement;

    setButtonDisabled(confirmBtnEl, true);

    const cleanup = (result: boolean): void => {
      if (settled) return;
      settled = true;
      doc.removeEventListener('keydown', onKeyDown);
      backdrop.removeEventListener('click', onBackdropClick);
      checkboxEl.removeEventListener('change', onCheckboxChange);
      if (backdrop.parentNode) {
        backdrop.parentNode.removeChild(backdrop);
      }
      resolve(result);
    };

    const onCheckboxChange = (): void => {
      const checked = readCheckboxChecked(checkboxEl);
      setButtonDisabled(confirmBtnEl, !checked);
    };

    const onBackdropClick = (ev: Event): void => {
      const target = ev.target as HTMLElement | null;
      if (!target) return;
      if (target === backdrop) {
        cleanup(false);
        return;
      }
      const actionEl = target.closest?.('[data-purge-action]') as HTMLElement | null;
      if (!actionEl) return;
      const action = actionEl.getAttribute('data-purge-action');
      if (action === 'cancel') {
        cleanup(false);
        return;
      }
      if (action === 'confirm') {
        if (!readCheckboxChecked(checkboxEl) || confirmBtnEl.disabled || confirmBtnEl.hasAttribute('disabled')) {
          return;
        }
        cleanup(true);
      }
    };

    const onKeyDown = (ev: Event): void => {
      const key = (ev as KeyboardEvent).key;
      if (key === 'Escape') {
        ev.stopPropagation?.();
        cleanup(false);
      }
    };

    checkboxEl.addEventListener('change', onCheckboxChange);
    backdrop.addEventListener('click', onBackdropClick);
    doc.addEventListener('keydown', onKeyDown);

    doc.body.appendChild(backdrop);
  });
}

function collectCandidates(scan: ArchiveScanResult | null): ArchiveCandidate[] {
  if (!scan) return [];
  const out: ArchiveCandidate[] = [];
  const seen = new Set<string>();
  const sources = [
    ...(Array.isArray(scan.archive_candidates) ? scan.archive_candidates : []),
    ...(Array.isArray(scan.repo_temp_candidates) ? scan.repo_temp_candidates : []),
  ];
  for (const item of sources) {
    if (!item) continue;
    const id = resolveCandidateId(item);
    if (!id || seen.has(id)) continue;
    seen.add(id);
    out.push(item);
  }
  return out;
}

export function createArchiveDrawer(
  options: CreateArchiveDrawerOptions,
): ArchiveDrawerController {
  const doc = options.doc ?? document;

  let scanResult: ArchiveScanResult | null = options.initialScan ?? null;
  let archivedList: ArchiveEntry[] = Array.isArray(options.initialArchivedList)
    ? [...options.initialArchivedList]
    : [];
  let activeTab: ArchiveDrawerTabId = 'candidates';
  let opened = false;
  let busy = false;
  let modalOpen = false;
  let showAllArchivedInPurge = false;

  let selectedCandidateIds = new Set<string>();
  let selectedPurgeIds = new Set<string>();

  let feedbackTone: FeedbackTone = 'info';
  let feedbackText = '';

  const backdrop = doc.createElement('div');
  backdrop.className = 'archive-drawer-backdrop';
  backdrop.hidden = true;
  backdrop.setAttribute('aria-hidden', 'true');
  backdrop.setAttribute('role', 'dialog');
  backdrop.setAttribute('aria-modal', 'true');
  backdrop.setAttribute('aria-label', t('archive.drawer.title'));

  backdrop.innerHTML = `
    <aside class="archive-drawer">
      <header class="archive-drawer-header">
        <h2 class="archive-drawer-title">${esc(t('archive.drawer.title'))}</h2>
        <div class="archive-drawer-header-actions">
          <button type="button" class="archive-drawer-refresh-btn" data-archive-drawer-action="refresh">${esc(
            t('archive.drawer.refresh'),
          )}</button>
          <button
            type="button"
            class="archive-drawer-close-btn"
            data-archive-drawer-action="close"
            aria-label="${esc(t('archive.drawer.close_aria'))}"
          >✕</button>
        </div>
      </header>
      <nav class="archive-drawer-nav" role="tablist" aria-label="${esc(
        t('archive.drawer.nav_aria'),
      )}"></nav>
      <div class="archive-drawer-feedback" hidden></div>
      <div class="archive-drawer-body"></div>
    </aside>
  `;

  const titleEl = backdrop.querySelector('.archive-drawer-title') as HTMLElement;
  const refreshBtnEl = backdrop.querySelector(
    '[data-archive-drawer-action="refresh"]',
  ) as HTMLButtonElement;
  const closeBtnEl = backdrop.querySelector(
    '[data-archive-drawer-action="close"]',
  ) as HTMLButtonElement;
  const navEl = backdrop.querySelector('.archive-drawer-nav') as HTMLElement;
  const feedbackEl = backdrop.querySelector('.archive-drawer-feedback') as HTMLElement;
  const bodyEl = backdrop.querySelector('.archive-drawer-body') as HTMLElement;

  function getCandidates(): ArchiveCandidate[] {
    return collectCandidates(scanResult);
  }

  function getBlockedItems(): Array<ArchiveBlockedItem & {block_reason?: string}> {
    return Array.isArray(scanResult?.blocked)
      ? (scanResult.blocked as Array<ArchiveBlockedItem & {block_reason?: string}>)
      : [];
  }

  function getPurgeItems(): ArchiveEntry[] {
    const rawSource = showAllArchivedInPurge
      ? archivedList.length > 0
        ? archivedList
        : (scanResult?.purge_candidates ?? [])
      : (scanResult?.purge_candidates ?? []);
    const out: ArchiveEntry[] = [];
    const seen = new Set<string>();
    for (const item of rawSource) {
      if (!item || item.pinned) continue;
      const id = resolveCandidateId(item);
      if (!id || seen.has(id)) continue;
      seen.add(id);
      out.push(item);
    }
    return out;
  }

  function getRepoWarnings(): ArchiveRepoWarning[] {
    return Array.isArray(scanResult?.repo_tracked_warnings)
      ? scanResult.repo_tracked_warnings
      : [];
  }

  function resetCandidateSelectionToDefault(): void {
    const candidates = getCandidates();
    selectedCandidateIds = new Set(
      candidates
        .filter((item) => item.eligible !== false)
        .map((item) => resolveCandidateId(item))
        .filter(Boolean),
    );
  }

  function syncPurgeSelection(): void {
    const validIds = new Set(getPurgeItems().map((item) => resolveCandidateId(item)).filter(Boolean));
    selectedPurgeIds = new Set([...selectedPurgeIds].filter((id) => validIds.has(id)));
  }

  function showFeedback(tone: FeedbackTone, text: string): void {
    feedbackTone = tone;
    feedbackText = text;
    if (!text) {
      feedbackEl.hidden = true;
      feedbackEl.textContent = '';
      feedbackEl.dataset.tone = 'info';
      return;
    }
    feedbackEl.hidden = false;
    feedbackEl.dataset.tone = tone;
    feedbackEl.textContent = text;
  }

  function renderChrome(): void {
    const title = t('archive.drawer.title');
    backdrop.setAttribute('aria-label', title);
    titleEl.textContent = title;
    refreshBtnEl.textContent = t('archive.drawer.refresh');
    setButtonDisabled(refreshBtnEl, busy);
    closeBtnEl.setAttribute('aria-label', t('archive.drawer.close_aria'));
    navEl.setAttribute('aria-label', t('archive.drawer.nav_aria'));
  }

  function renderNav(): void {
    const candidatesCount = getCandidates().length;
    const purgeCount = getPurgeItems().length;
    const repoCount = getRepoWarnings().length;
    const tabs: Array<{id: ArchiveDrawerTabId; label: string}> = [
      {id: 'candidates', label: t('archive.drawer.tab.candidates', {count: candidatesCount})},
      {id: 'purge', label: t('archive.drawer.tab.archived', {count: purgeCount})},
      {id: 'repo', label: t('archive.drawer.tab.repo_hygiene', {count: repoCount})},
    ];
    navEl.innerHTML = tabs
      .map((tab) => {
        const isActive = tab.id === activeTab;
        return `<button
          type="button"
          role="tab"
          class="archive-drawer-tab${isActive ? ' active' : ''}"
          data-archive-tab="${esc(tab.id)}"
          aria-selected="${isActive ? 'true' : 'false'}"
        >${esc(tab.label)}</button>`;
      })
      .join('');
  }

  function renderCandidatesTab(): string {
    const candidates = getCandidates();
    const blocked = getBlockedItems();
    const selectedItems = candidates.filter((c) => selectedCandidateIds.has(resolveCandidateId(c)));
    const selectedCount = selectedItems.length;
    const selectedBytes = selectedItems.reduce(
      (sum, item) => sum + (typeof item.size_bytes === 'number' && Number.isFinite(item.size_bytes) ? item.size_bytes : 0),
      0,
    );
    const allChecked = candidates.length > 0 && selectedCount === candidates.length;

    const listHtml =
      candidates.length === 0
        ? `<div class="archive-drawer-empty">${esc(t('archive.drawer.empty_candidates'))}</div>`
        : `<ul class="archive-drawer-list">
            ${candidates
              .map((item) => {
                const itemId = resolveCandidateId(item);
                const checked = selectedCandidateIds.has(itemId);
                const label = resolveCandidateLabel(item);
                const kindLabel = resolveKindLabel(item.kind);
                const ageText =
                  typeof item.age_days === 'number' && Number.isFinite(item.age_days)
                    ? t('archive.item.age_days', {days: Math.floor(item.age_days)})
                    : '';
                const sizeText = formatBytes(item.size_bytes);
                return `
                  <li class="archive-drawer-item" data-candidate-id="${esc(itemId)}">
                    <label class="archive-drawer-item-check">
                      <input
                        type="checkbox"
                        data-archive-candidate-check="${esc(itemId)}"
                        ${checked ? 'checked' : ''}
                        ${busy ? 'disabled' : ''}
                      />
                      <span class="archive-drawer-item-main">
                        <span class="archive-drawer-item-head">
                          <span class="archive-kind-badge" data-kind="${esc(item.kind)}">${esc(kindLabel)}</span>
                          <span class="archive-drawer-item-title">${esc(label)}</span>
                          ${
                            item.status
                              ? `<span class="archive-status-badge">${esc(item.status)}</span>`
                              : ''
                          }
                        </span>
                        <span class="archive-drawer-item-meta">
                          ${item.workspace ? `<span>${esc(item.workspace)}</span>` : ''}
                          ${ageText ? `<span>${esc(ageText)}</span>` : ''}
                          <span class="archive-drawer-item-size">${esc(sizeText)}</span>
                        </span>
                      </span>
                    </label>
                    <button
                      type="button"
                      class="archive-drawer-item-btn"
                      data-archive-drawer-action="pin-exempt"
                      data-item-id="${esc(itemId)}"
                      ${busy ? 'disabled' : ''}
                    >${esc(t('archive.header.pin'))}</button>
                  </li>`;
              })
              .join('')}
          </ul>`;

    const blockedHtml =
      blocked.length > 0
        ? `<details class="archive-blocked-details" data-blocked-section>
            <summary class="archive-blocked-summary">${esc(
              t('archive.drawer.blocked_section', {count: blocked.length}),
            )}</summary>
            <ul class="archive-blocked-list">
              ${blocked
                .map((item) => {
                  const itemId = resolveCandidateId(item);
                  const label = resolveCandidateLabel(item);
                  const reasons = resolveBlockedReasons(item);
                  const reasonBadges = reasons
                    .map(
                      (code) =>
                        `<span class="archive-block-reason-badge" data-block-reason="${esc(code)}">${esc(
                          resolveBlockReasonLabel(code),
                        )}</span>`,
                    )
                    .join('');
                  return `
                    <li class="archive-blocked-item" data-blocked-id="${esc(itemId)}">
                      <span class="archive-blocked-item-title">${esc(label)}</span>
                      <span class="archive-blocked-item-reasons">${reasonBadges}</span>
                    </li>`;
                })
                .join('')}
            </ul>
          </details>`
        : '';

    const dryRunBtnHtml = options.onDryRun
      ? `<button
          type="button"
          class="archive-btn"
          data-archive-drawer-action="dry-run"
          ${busy || selectedCount === 0 ? 'disabled' : ''}
        >${esc(t('archive.drawer.dry_run_btn'))}</button>`
      : '';

    return `
      <div class="archive-drawer-panel" data-archive-panel="candidates">
        <div class="archive-drawer-summary-bar">
          <label class="archive-drawer-select-all">
            <input
              type="checkbox"
              data-archive-select-all="candidates"
              ${allChecked ? 'checked' : ''}
              ${busy || candidates.length === 0 ? 'disabled' : ''}
            />
            <span>${esc(t('archive.drawer.select_all'))}</span>
          </label>
          <span class="archive-drawer-selection-stats" data-selected-count="${esc(selectedCount)}" data-selected-bytes="${esc(selectedBytes)}">
            ${esc(t('archive.drawer.selected_count', {count: selectedCount}))} · ${esc(formatBytes(selectedBytes))}
          </span>
          <div class="archive-drawer-summary-actions">
            ${dryRunBtnHtml}
            <button
              type="button"
              class="archive-btn archive-btn-primary"
              data-archive-drawer-action="archive-selected"
              ${busy || selectedCount === 0 ? 'disabled' : ''}
            >${esc(t('archive.drawer.archive_selected_btn'))}</button>
          </div>
        </div>
        ${listHtml}
        ${blockedHtml}
      </div>
    `;
  }

  function renderPurgeTab(): string {
    const items = getPurgeItems();
    const selectedItems = items.filter((item) => selectedPurgeIds.has(resolveCandidateId(item)));
    const selectedCount = selectedItems.length;
    const selectedBytes = selectedItems.reduce(
      (sum, item) =>
        sum +
        (typeof item.archive_size_bytes === 'number' && Number.isFinite(item.archive_size_bytes)
          ? item.archive_size_bytes
          : 0),
      0,
    );
    const allChecked = items.length > 0 && selectedCount === items.length;
    const showAllLabel = `${t('archive.sidebar.filter_all')} · ${t('archive.overview.archived')}`;

    const listHtml =
      items.length === 0
        ? `<div class="archive-drawer-empty">${esc(t('archive.drawer.empty_archived'))}</div>`
        : `<ul class="archive-drawer-list">
            ${items
              .map((item) => {
                const itemId = resolveCandidateId(item);
                const checked = selectedPurgeIds.has(itemId);
                const label = resolveEntryLabel(item);
                const kindLabel = resolveKindLabel(item.kind);
                const archivedText = item.archived_at
                  ? t('archive.item.archived_at', {time: item.archived_at})
                  : '';
                const sizeText = formatBytes(item.archive_size_bytes);
                return `
                  <li class="archive-drawer-item" data-purge-id="${esc(itemId)}">
                    <label class="archive-drawer-item-check">
                      <input
                        type="checkbox"
                        data-archive-purge-check="${esc(itemId)}"
                        ${checked ? 'checked' : ''}
                        ${busy ? 'disabled' : ''}
                      />
                      <span class="archive-drawer-item-main">
                        <span class="archive-drawer-item-head">
                          <span class="archive-kind-badge" data-kind="${esc(item.kind)}">${esc(kindLabel)}</span>
                          <span class="archive-drawer-item-title">${esc(label)}</span>
                        </span>
                        <span class="archive-drawer-item-meta">
                          ${item.workspace ? `<span>${esc(item.workspace)}</span>` : ''}
                          ${archivedText ? `<span>${esc(archivedText)}</span>` : ''}
                          <span class="archive-drawer-item-size">${esc(sizeText)}</span>
                        </span>
                      </span>
                    </label>
                  </li>`;
              })
              .join('')}
          </ul>`;

    return `
      <div class="archive-drawer-panel" data-archive-panel="purge">
        <div class="archive-drawer-summary-bar">
          <label class="archive-drawer-select-all">
            <input
              type="checkbox"
              data-archive-select-all="purge"
              ${allChecked ? 'checked' : ''}
              ${busy || items.length === 0 ? 'disabled' : ''}
            />
            <span>${esc(t('archive.drawer.select_all'))}</span>
          </label>
          <label class="archive-drawer-show-all-toggle">
            <input
              type="checkbox"
              data-archive-purge-show-all
              ${showAllArchivedInPurge ? 'checked' : ''}
              ${busy ? 'disabled' : ''}
            />
            <span>${esc(showAllLabel)}</span>
          </label>
          <span class="archive-drawer-selection-stats" data-purge-selected-count="${esc(selectedCount)}" data-purge-selected-bytes="${esc(selectedBytes)}">
            ${esc(t('archive.drawer.selected_count', {count: selectedCount}))} · ${esc(formatBytes(selectedBytes))}
          </span>
          <button
            type="button"
            class="archive-btn archive-btn-danger"
            data-archive-drawer-action="purge-selected"
            ${busy || selectedCount === 0 ? 'disabled' : ''}
          >${esc(t('archive.drawer.purge_selected_btn'))}</button>
        </div>
        ${listHtml}
      </div>
    `;
  }

  function renderRepoTab(): string {
    const warnings = getRepoWarnings();
    const listHtml =
      warnings.length === 0
        ? `<div class="archive-drawer-empty">${esc(t('archive.drawer.empty_repo_hygiene'))}</div>`
        : `<ul class="archive-drawer-list archive-repo-warning-list">
            ${warnings
              .map((w) => {
                const displayPath = (w.rel_path || w.path || '').trim();
                const fullPath = (w.path || w.rel_path || '').trim();
                const workspace = (w.repo_path || '').trim();
                const updatedText =
                  typeof (w as {updated_at?: string}).updated_at === 'string' &&
                  (w as {updated_at?: string}).updated_at
                    ? (w as {updated_at?: string}).updated_at!
                    : typeof w.age_days === 'number' && Number.isFinite(w.age_days)
                      ? t('archive.item.age_days', {days: Math.floor(w.age_days)})
                      : '';
                const sizeText =
                  typeof w.size_bytes === 'number' && Number.isFinite(w.size_bytes)
                    ? formatBytes(w.size_bytes)
                    : '';
                return `
                  <li class="archive-drawer-item archive-repo-warning-item" data-repo-warning-path="${esc(fullPath)}">
                    <div class="archive-drawer-item-main">
                      <code class="archive-repo-warning-path">${esc(displayPath)}</code>
                      <span class="archive-drawer-item-meta">
                        ${workspace ? `<span class="archive-repo-warning-workspace">${esc(workspace)}</span>` : ''}
                        ${updatedText ? `<span class="archive-repo-warning-mtime">${esc(updatedText)}</span>` : ''}
                        ${sizeText ? `<span class="archive-drawer-item-size">${esc(sizeText)}</span>` : ''}
                      </span>
                    </div>
                    <div class="archive-repo-warning-actions">
                      <button
                        type="button"
                        class="archive-drawer-item-btn"
                        data-archive-drawer-action="copy-path"
                        data-path="${esc(fullPath)}"
                      >${esc(t('app.action.copy'))}</button>
                      <button
                        type="button"
                        class="archive-drawer-item-btn"
                        data-archive-drawer-action="open-file"
                        data-path="${esc(fullPath)}"
                      >${esc(t('diff.open_file'))}</button>
                    </div>
                  </li>`;
              })
              .join('')}
          </ul>`;

    return `
      <div class="archive-drawer-panel" data-archive-panel="repo">
        <div class="archive-repo-readonly-banner" role="note">
          ${esc(t('archive.drawer.repo_tracked_readonly_note'))}
        </div>
        ${listHtml}
      </div>
    `;
  }

  function renderPanel(): void {
    if (activeTab === 'candidates') {
      bodyEl.innerHTML = renderCandidatesTab();
    } else if (activeTab === 'purge') {
      bodyEl.innerHTML = renderPurgeTab();
    } else {
      bodyEl.innerHTML = renderRepoTab();
    }
  }

  function renderAll(): void {
    renderChrome();
    renderNav();
    renderPanel();
  }

  async function runRefresh(): Promise<void> {
    if (busy) return;
    busy = true;
    renderAll();
    try {
      const next = await options.onRefreshScan();
      if (next) {
        scanResult = next;
        resetCandidateSelectionToDefault();
        syncPurgeSelection();
      }
    } catch (err) {
      const msg = t('archive.drawer.action_failed', {
        error: err instanceof Error ? err.message : String(err),
      });
      showFeedback('error', msg);
      options.onError?.(msg, err);
    } finally {
      busy = false;
      renderAll();
    }
  }

  async function handleArchiveSelected(): Promise<void> {
    const ids = [...selectedCandidateIds];
    if (busy || ids.length === 0) return;
    busy = true;
    renderAll();
    try {
      const res = await options.onArchiveSelected(ids);
      const count = Array.isArray(res?.archived) ? res.archived.length : ids.length;
      const msg = t('archive.drawer.archive_success', {count});
      showFeedback('ok', msg);
      options.onNotice?.(msg);
      const refreshed = await options.onRefreshScan();
      if (refreshed) {
        scanResult = refreshed;
        resetCandidateSelectionToDefault();
        syncPurgeSelection();
      }
    } catch (err) {
      const msg = t('archive.drawer.action_failed', {
        error: err instanceof Error ? err.message : String(err),
      });
      showFeedback('error', msg);
      options.onError?.(msg, err);
    } finally {
      busy = false;
      renderAll();
    }
  }

  async function handleDryRun(): Promise<void> {
    const ids = [...selectedCandidateIds];
    if (!options.onDryRun || busy || ids.length === 0) return;
    busy = true;
    renderAll();
    try {
      const res = await options.onDryRun(ids);
      const count = Array.isArray(res?.archived) ? res.archived.length : ids.length;
      const msg = t('archive.drawer.dry_run_result', {count});
      showFeedback('info', msg);
      options.onNotice?.(msg);
    } catch (err) {
      const msg = t('archive.drawer.action_failed', {
        error: err instanceof Error ? err.message : String(err),
      });
      showFeedback('error', msg);
      options.onError?.(msg, err);
    } finally {
      busy = false;
      renderAll();
    }
  }

  async function handlePinExempt(itemId: string): Promise<void> {
    if (busy || !itemId) return;
    busy = true;
    renderAll();
    try {
      await options.onTogglePin(itemId, true);
      selectedCandidateIds.delete(itemId);
      const msg = t('archive.drawer.pin_success', {id: itemId});
      showFeedback('ok', msg);
      options.onNotice?.(msg);
    } catch (err) {
      const msg = t('archive.drawer.action_failed', {
        error: err instanceof Error ? err.message : String(err),
      });
      showFeedback('error', msg);
      options.onError?.(msg, err);
    } finally {
      busy = false;
      renderAll();
    }
  }

  async function handlePurgeSelected(): Promise<void> {
    const items = getPurgeItems().filter((item) => selectedPurgeIds.has(resolveCandidateId(item)));
    const ids = items.map((item) => resolveCandidateId(item)).filter(Boolean);
    if (busy || ids.length === 0) return;
    const totalBytes = items.reduce(
      (sum, item) =>
        sum +
        (typeof item.archive_size_bytes === 'number' && Number.isFinite(item.archive_size_bytes)
          ? item.archive_size_bytes
          : 0),
      0,
    );
    const labels = items.map((item) => resolveEntryLabel(item)).filter(Boolean);

    modalOpen = true;
    let confirmed = false;
    try {
      confirmed = await openPurgeConfirmModal({
        count: ids.length,
        totalBytes,
        labels,
        doc,
      });
    } finally {
      modalOpen = false;
    }
    if (!confirmed) return;

    busy = true;
    renderAll();
    try {
      const res = await options.onPurgeSelected(ids);
      const count = Array.isArray(res?.purged) ? res.purged.length : ids.length;
      selectedPurgeIds.clear();
      const msg = t('archive.drawer.purge_success', {count});
      showFeedback('ok', msg);
      options.onNotice?.(msg);
      const refreshed = await options.onRefreshScan();
      if (refreshed) {
        scanResult = refreshed;
        resetCandidateSelectionToDefault();
        syncPurgeSelection();
      }
    } catch (err) {
      const msg = t('archive.drawer.action_failed', {
        error: err instanceof Error ? err.message : String(err),
      });
      showFeedback('error', msg);
      options.onError?.(msg, err);
    } finally {
      busy = false;
      renderAll();
    }
  }

  function close(): void {
    if (!opened) return;
    opened = false;
    backdrop.hidden = true;
    backdrop.setAttribute('aria-hidden', 'true');
    options.onClose?.();
  }

  function open(initialTab?: ArchiveDrawerTabId | string): void {
    if (typeof initialTab === 'string' && VALID_DRAWER_TABS.has(initialTab)) {
      activeTab = initialTab as ArchiveDrawerTabId;
    }
    opened = true;
    backdrop.hidden = false;
    backdrop.setAttribute('aria-hidden', 'false');
    renderAll();
  }

  function onClick(ev: Event): void {
    const target = ev.target as HTMLElement | null;
    if (!target) return;
    if (target === backdrop) {
      if (!modalOpen) close();
      return;
    }
    const tabBtn = target.closest?.('[data-archive-tab]') as HTMLElement | null;
    if (tabBtn) {
      const nextTab = tabBtn.getAttribute('data-archive-tab');
      if (nextTab && VALID_DRAWER_TABS.has(nextTab)) {
        activeTab = nextTab as ArchiveDrawerTabId;
        renderNav();
        renderPanel();
      }
      return;
    }
    const actionBtn = target.closest?.('[data-archive-drawer-action]') as HTMLElement | null;
    if (!actionBtn) return;
    const action = actionBtn.getAttribute('data-archive-drawer-action');
    if (action === 'close') {
      close();
      return;
    }
    if (action === 'refresh') {
      void runRefresh();
      return;
    }
    if (action === 'archive-selected') {
      void handleArchiveSelected();
      return;
    }
    if (action === 'dry-run') {
      void handleDryRun();
      return;
    }
    if (action === 'pin-exempt') {
      const itemId = actionBtn.getAttribute('data-item-id') || '';
      void handlePinExempt(itemId);
      return;
    }
    if (action === 'purge-selected') {
      void handlePurgeSelected();
      return;
    }
    if (action === 'copy-path') {
      const path = actionBtn.getAttribute('data-path') || '';
      if (path && options.onCopyPath) {
        void Promise.resolve(options.onCopyPath(path)).catch((err) => {
          const msg = t('archive.drawer.action_failed', {
            error: err instanceof Error ? err.message : String(err),
          });
          showFeedback('error', msg);
          options.onError?.(msg, err);
        });
      }
      return;
    }
    if (action === 'open-file') {
      const path = actionBtn.getAttribute('data-path') || '';
      if (path && options.onOpenFile) {
        void Promise.resolve(options.onOpenFile(path)).catch((err) => {
          const msg = t('archive.drawer.action_failed', {
            error: err instanceof Error ? err.message : String(err),
          });
          showFeedback('error', msg);
          options.onError?.(msg, err);
        });
      }
    }
  }

  function onChange(ev: Event): void {
    const target = ev.target as HTMLInputElement | null;
    if (!target || target.tagName.toLowerCase() !== 'input') return;

    const candId = target.getAttribute('data-archive-candidate-check');
    if (candId !== null) {
      if (readCheckboxChecked(target)) {
        selectedCandidateIds.add(candId);
      } else {
        selectedCandidateIds.delete(candId);
      }
      renderPanel();
      return;
    }

    const purgeId = target.getAttribute('data-archive-purge-check');
    if (purgeId !== null) {
      if (readCheckboxChecked(target)) {
        selectedPurgeIds.add(purgeId);
      } else {
        selectedPurgeIds.delete(purgeId);
      }
      renderPanel();
      return;
    }

    const selectAllScope = target.getAttribute('data-archive-select-all');
    if (selectAllScope === 'candidates') {
      const checked = readCheckboxChecked(target);
      if (checked) {
        selectedCandidateIds = new Set(
          getCandidates().map((item) => resolveCandidateId(item)).filter(Boolean),
        );
      } else {
        selectedCandidateIds.clear();
      }
      renderPanel();
      return;
    }
    if (selectAllScope === 'purge') {
      const checked = readCheckboxChecked(target);
      if (checked) {
        selectedPurgeIds = new Set(
          getPurgeItems().map((item) => resolveCandidateId(item)).filter(Boolean),
        );
      } else {
        selectedPurgeIds.clear();
      }
      renderPanel();
      return;
    }

    if (target.hasAttribute('data-archive-purge-show-all')) {
      showAllArchivedInPurge = readCheckboxChecked(target);
      syncPurgeSelection();
      renderNav();
      renderPanel();
    }
  }

  function onKeyDown(ev: Event): void {
    if (!opened || modalOpen) return;
    if ((ev as KeyboardEvent).key === 'Escape') {
      close();
    }
  }

  backdrop.addEventListener('click', onClick);
  backdrop.addEventListener('change', onChange);
  doc.addEventListener('keydown', onKeyDown);

  if (scanResult) {
    resetCandidateSelectionToDefault();
  }
  renderAll();

  return {
    element: backdrop,
    open,
    close,
    isOpen: () => opened,
    getActiveTab: () => activeTab,
    setScanResult(scan: ArchiveScanResult | null, nextArchivedList?: readonly ArchiveEntry[]): void {
      scanResult = scan;
      if (Array.isArray(nextArchivedList)) {
        archivedList = [...nextArchivedList];
      }
      resetCandidateSelectionToDefault();
      syncPurgeSelection();
      renderAll();
    },
    setArchivedList(entries: readonly ArchiveEntry[]): void {
      archivedList = [...entries];
      syncPurgeSelection();
      renderAll();
    },
    refresh: runRefresh,
    destroy(): void {
      backdrop.removeEventListener('click', onClick);
      backdrop.removeEventListener('change', onChange);
      doc.removeEventListener('keydown', onKeyDown);
      if (backdrop.parentNode) {
        backdrop.parentNode.removeChild(backdrop);
      }
    },
  };
}
