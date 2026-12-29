import {computeVersionStatus, type VersionSnapshot} from './bridge.ts';
import {esc} from './helpers.ts';
import {t} from './i18n/index.ts';
import {
  DEFAULT_MONITOR_CONFIG,
  OVERLAY_HOST_LABELS,
  RETENTION_PRESETS,
  SUPPORTED_OVERLAY_HOSTS,
  deepMergeMonitorConfig,
  mergeMonitorConfigPatches,
  normalizeMonitorConfig,
  type CapsuleClickTarget,
  type CapsuleIdleMode,
  type CapsulePosition,
  type MonitorConfig,
  type MonitorConfigPatch,
  type OfficeDockMode,
  type OfficeFpsMode,
  type OfficeHeightMode,
  type OfficeScopeMode,
  type OpenFileColumn,
  type OverlayAuthorizeResult,
  type OverlayDiagnostics,
  type OverlayHostDiagnostic,
  type OverlayHostId,
  type RetentionConfig,
  type RetentionPresetId,
  type ViewDiffMode,
  type ViewScope,
  type ViewTab,
  type AppearanceAccent,
  type AppearanceDensity,
  type AppearanceLanguage,
  type AppearanceReducedMotion,
  type AppearanceTheme,
} from './monitor-config.ts';

export type SettingsTabId =
  | 'capsule'
  | 'view'
  | 'office'
  | 'appearance'
  | 'integrations'
  | 'retention'
  | 'service';

export interface SettingsTabMeta {
  readonly id: SettingsTabId;
  readonly labelKey: string;
  readonly descriptionKey: string;
  readonly label: string;
  readonly description: string;
}

function defineSettingsTab(
  id: SettingsTabId,
  labelKey: string,
  descriptionKey: string,
): SettingsTabMeta {
  return {
    id,
    labelKey,
    descriptionKey,
    get label() {
      return t(labelKey);
    },
    get description() {
      return t(descriptionKey);
    },
  };
}

export const SETTINGS_TABS: readonly SettingsTabMeta[] = [
  defineSettingsTab('capsule', 'settings.tab.capsule.label', 'settings.tab.capsule.desc'),
  defineSettingsTab('view', 'settings.tab.view.label', 'settings.tab.view.desc'),
  defineSettingsTab('office', 'settings.tab.office.label', 'settings.tab.office.desc'),
  defineSettingsTab('appearance', 'settings.tab.appearance.label', 'settings.tab.appearance.desc'),
  defineSettingsTab('integrations', 'settings.tab.integrations.label', 'settings.tab.integrations.desc'),
  defineSettingsTab('retention', 'settings.tab.retention.label', 'settings.tab.retention.desc'),
  defineSettingsTab('service', 'settings.tab.service.label', 'settings.tab.service.desc'),
] as const;

const RETENTION_PRESET_IDS: readonly RetentionPresetId[] = ['compact', 'balanced', 'relaxed'];

const VALID_TAB_IDS = new Set<string>(SETTINGS_TABS.map((tab) => tab.id));

export interface CreateSettingsDrawerOptions {
  initialConfig?: MonitorConfig;
  initialDiagnostics?: OverlayDiagnostics | null;
  initialVersions?: VersionSnapshot;
  debounceMs?: number;
  onPatch: (
    patch: MonitorConfigPatch,
    nextConfig: MonitorConfig,
  ) => Promise<MonitorConfig | void> | MonitorConfig | void;
  onReset?: () => Promise<MonitorConfig | void> | MonitorConfig | void;
  onAuthorizeHost?: (
    host: OverlayHostId,
  ) => Promise<OverlayAuthorizeResult | void> | OverlayAuthorizeResult | void;
  onRefreshDiagnostics?: () => Promise<OverlayDiagnostics | null | void> | OverlayDiagnostics | null | void;
  onCopyVersions?: (text: string) => Promise<{ok: boolean; message?: string} | void> | void;
  onOptimisticChange?: (nextConfig: MonitorConfig) => void;
  onClose?: () => void;
  onError?: (message: string, err?: unknown) => void;
  onNotice?: (message: string) => void;
  doc?: Document;
}

export interface SettingsDrawerController {
  readonly element: HTMLElement;
  open(initialTab?: SettingsTabId | string): void;
  close(): void;
  isOpen(): boolean;
  getActiveTab(): SettingsTabId;
  setConfig(cfg: MonitorConfig): void;
  setDiagnostics(diag: OverlayDiagnostics | null): void;
  setVersions(versions: VersionSnapshot): void;
  destroy(): void;
}

type SaveStatusTone = 'idle' | 'saving' | 'saved' | 'error';
type FeedbackTone = 'info' | 'ok' | 'error';

function formatHostStatusBadge(diag: OverlayHostDiagnostic): {tone: string; text: string} {
  if (diag.status === 'connected') {
    return diag.mounted
      ? {tone: 'ok', text: t('settings.service.host_status.mounted')}
      : {tone: 'info', text: t('settings.service.host_status.connected_waiting')};
  }
  if (diag.status === 'port_disabled') {
    return {tone: 'warn', text: t('settings.service.host_status.port_disabled')};
  }
  if (diag.status === 'stale_port') {
    return {tone: 'bad', text: t('settings.service.host_status.stale_port')};
  }
  return {tone: 'muted', text: t('settings.service.host_status.not_installed')};
}

function resolveHostHint(diag: OverlayHostDiagnostic): string {
  const code = typeof diag.hint_code === 'string' ? diag.hint_code.trim() : '';
  if (code) {
    const key = `settings.overlay.hint.${code}`;
    const translated = t(key, diag.hint_params);
    if (translated && translated !== key) {
      return translated;
    }
  }
  return diag.hint;
}

function resolveAuthorizeMessage(
  host: OverlayHostId,
  res: OverlayAuthorizeResult | void,
): string {
  const code = typeof res?.message_code === 'string' ? res.message_code.trim() : '';
  if (code) {
    const key = `settings.overlay.authorize.${code}`;
    const params: Record<string, string> = {
      host: OVERLAY_HOST_LABELS[host] ?? host,
      key: 'remote-debugging-port',
      argv_path: res?.argv_path || 'argv.json',
      ...(res?.message_params ?? {}),
    };
    const translated = t(key, params);
    if (translated && translated !== key) {
      return translated;
    }
  }
  return (
    res?.message ||
    t('settings.service.authorize_success_fallback', {host: OVERLAY_HOST_LABELS[host]})
  );
}

function buildFallbackHosts(cfg: MonitorConfig): OverlayHostDiagnostic[] {
  const authorizedSet = new Set<OverlayHostId>(cfg.service.authorized_hosts);
  return SUPPORTED_OVERLAY_HOSTS.map((host) => ({
    host,
    label: OVERLAY_HOST_LABELS[host],
    origin: host.startsWith('antigravity') ? 'antigravity' : host,
    status: 'port_disabled',
    port: null,
    ws_path: null,
    port_file: null,
    argv_path: '',
    mounted: false,
    authorized: authorizedSet.has(host),
    hint: authorizedSet.has(host)
      ? t('settings.service.fallback_hint.authorized')
      : t('settings.service.fallback_hint.unauthorized'),
  }));
}

function parseIntField(rawValue: string, low: number, high: number, fallback: number): number {
  const num = Number.parseInt(rawValue, 10);
  if (!Number.isFinite(num)) return fallback;
  return Math.max(low, Math.min(high, num));
}

function parseGlobTextarea(rawValue: string): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const part of rawValue.split(/[\n,]+/)) {
    const cleaned = part.trim();
    if (cleaned && !seen.has(cleaned)) {
      seen.add(cleaned);
      out.push(cleaned);
    }
  }
  return out;
}

function detectRetentionPreset(ret: RetentionConfig): RetentionPresetId | null {
  for (const id of RETENTION_PRESET_IDS) {
    const p = RETENTION_PRESETS[id];
    if (
      ret.completed_run_days === p.completed_run_days &&
      ret.failed_run_days === p.failed_run_days &&
      ret.orphan_plan_days === p.orphan_plan_days &&
      ret.repo_temp_days === p.repo_temp_days &&
      ret.repo_tracked_warn_days === p.repo_tracked_warn_days &&
      ret.keep_recent_per_workspace === p.keep_recent_per_workspace &&
      ret.purge_after_archive_days === p.purge_after_archive_days
    ) {
      return id;
    }
  }
  return null;
}

function readCheckboxChecked(
  target: HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement,
): boolean {
  const input = target as HTMLInputElement;
  if (typeof input.checked === 'boolean') return input.checked;
  return typeof input.hasAttribute === 'function' ? input.hasAttribute('checked') : false;
}

function renderToggleRow(opts: {
  path: string;
  label: string;
  desc?: string;
  checked: boolean;
  disabled?: boolean;
}): string {
  return `
    <label class="settings-row settings-row-toggle${opts.disabled ? ' is-disabled' : ''}">
      <span class="settings-row-text">
        <span class="settings-row-label">${esc(opts.label)}</span>
        ${opts.desc ? `<span class="settings-row-desc">${esc(opts.desc)}</span>` : ''}
      </span>
      <input
        type="checkbox"
        class="settings-checkbox"
        data-setting-path="${esc(opts.path)}"
        ${opts.checked ? 'checked' : ''}
        ${opts.disabled ? 'disabled' : ''}
      />
    </label>`;
}

function renderSelectRow(opts: {
  path: string;
  label: string;
  desc?: string;
  value: string;
  options: readonly {value: string; label: string}[];
  disabled?: boolean;
}): string {
  const optionsHtml = opts.options
    .map(
      (o) =>
        `<option value="${esc(o.value)}"${o.value === opts.value ? ' selected' : ''}>${esc(o.label)}</option>`,
    )
    .join('');
  return `
    <label class="settings-row settings-row-select${opts.disabled ? ' is-disabled' : ''}">
      <span class="settings-row-text">
        <span class="settings-row-label">${esc(opts.label)}</span>
        ${opts.desc ? `<span class="settings-row-desc">${esc(opts.desc)}</span>` : ''}
      </span>
      <select
        class="settings-select"
        data-setting-path="${esc(opts.path)}"
        ${opts.disabled ? 'disabled' : ''}
      >${optionsHtml}</select>
    </label>`;
}

function renderNumberRow(opts: {
  path: string;
  label: string;
  desc?: string;
  value: number;
  min: number;
  max: number;
  step?: number;
  unit?: string;
  disabled?: boolean;
}): string {
  return `
    <label class="settings-row settings-row-number${opts.disabled ? ' is-disabled' : ''}">
      <span class="settings-row-text">
        <span class="settings-row-label">${esc(opts.label)}</span>
        ${opts.desc ? `<span class="settings-row-desc">${esc(opts.desc)}</span>` : ''}
      </span>
      <span class="settings-number-wrap">
        <input
          type="number"
          class="settings-number"
          data-setting-path="${esc(opts.path)}"
          value="${esc(opts.value)}"
          min="${esc(opts.min)}"
          max="${esc(opts.max)}"
          step="${esc(opts.step ?? 1)}"
          ${opts.disabled ? 'disabled' : ''}
        />
        ${opts.unit ? `<span class="settings-number-unit">${esc(opts.unit)}</span>` : ''}
      </span>
    </label>`;
}

function renderTextareaRow(opts: {
  path: string;
  label: string;
  desc?: string;
  value: string;
  placeholder?: string;
  rows?: number;
  disabled?: boolean;
}): string {
  return `
    <label class="settings-row settings-row-textarea${opts.disabled ? ' is-disabled' : ''}">
      <span class="settings-row-text">
        <span class="settings-row-label">${esc(opts.label)}</span>
        ${opts.desc ? `<span class="settings-row-desc">${esc(opts.desc)}</span>` : ''}
      </span>
      <textarea
        class="settings-textarea"
        data-setting-path="${esc(opts.path)}"
        rows="${esc(opts.rows ?? 3)}"
        ${opts.placeholder ? `placeholder="${esc(opts.placeholder)}"` : ''}
        ${opts.disabled ? 'disabled' : ''}
      >${esc(opts.value)}</textarea>
    </label>`;
}

function normalizeVersionSnapshot(snapshot?: VersionSnapshot | null): VersionSnapshot {
  return {
    runtimeVersion: typeof snapshot?.runtimeVersion === 'string' ? snapshot.runtimeVersion.trim() : '',
    uiVersion: typeof snapshot?.uiVersion === 'string' ? snapshot.uiVersion.trim() : '',
    extensionVersion: typeof snapshot?.extensionVersion === 'string' ? snapshot.extensionVersion.trim() : '',
    surface: typeof snapshot?.surface === 'string' ? snapshot.surface.trim() : '',
  };
}

export function createSettingsDrawer(options: CreateSettingsDrawerOptions): SettingsDrawerController {
  const doc = options.doc ?? document;
  const debounceMs = Math.max(0, options.debounceMs ?? 200);

  let committedConfig: MonitorConfig = normalizeMonitorConfig(
    options.initialConfig ?? DEFAULT_MONITOR_CONFIG,
  );
  let currentConfig: MonitorConfig = normalizeMonitorConfig(committedConfig);
  let diagnostics: OverlayDiagnostics | null = options.initialDiagnostics ?? null;
  let versionSnapshot: VersionSnapshot = normalizeVersionSnapshot(options.initialVersions);
  let activeTab: SettingsTabId = 'capsule';
  let opened = false;
  let pendingPatch: MonitorConfigPatch | null = null;
  let debounceTimer: ReturnType<typeof setTimeout> | null = null;
  let versionCopyTimer: ReturnType<typeof setTimeout> | null = null;
  let versionCopied = false;
  let saveSeq = 0;

  let saveStatusTone: SaveStatusTone = 'idle';
  let saveStatusKey = 'settings.save_status.idle';
  let feedbackTone: FeedbackTone = 'info';
  let feedbackText = '';

  let confirmAuthorizeHost: OverlayHostId | null = null;
  let authorizingHost: OverlayHostId | null = null;
  let refreshingDiagnostics = false;
  let confirmResetOpen = false;
  let resetInFlight = false;

  const backdrop = doc.createElement('div');
  backdrop.className = 'settings-drawer-backdrop';
  backdrop.hidden = true;
  backdrop.setAttribute('aria-hidden', 'true');
  backdrop.setAttribute('role', 'dialog');
  backdrop.setAttribute('aria-modal', 'true');
  backdrop.setAttribute('aria-label', t('settings.drawer.title'));

  backdrop.innerHTML = `
    <aside class="settings-drawer">
      <header class="settings-header">
        <div class="settings-header-title">
          <h2 class="settings-title">${esc(t('settings.drawer.title'))}</h2>
          <span class="settings-save-status" data-tone="idle">${esc(t('settings.save_status.idle'))}</span>
        </div>
        <button type="button" class="settings-close-btn" data-action="close" aria-label="${esc(t('settings.drawer.close_aria'))}">✕</button>
      </header>
      <div class="settings-body">
        <nav class="settings-nav" role="tablist" aria-label="${esc(t('settings.drawer.nav_aria'))}"></nav>
        <div class="settings-version-footer" data-version-footer hidden></div>
        <div class="settings-content">
          <div class="settings-feedback" hidden></div>
          <div class="settings-panel-host"></div>
        </div>
      </div>
    </aside>
  `;

  const titleEl = backdrop.querySelector('.settings-title') as HTMLElement;
  const closeBtnEl = backdrop.querySelector('.settings-close-btn') as HTMLElement;
  const saveStatusEl = backdrop.querySelector('.settings-save-status') as HTMLElement;
  const navEl = backdrop.querySelector('.settings-nav') as HTMLElement;
  const versionFooterEl = backdrop.querySelector('[data-version-footer]') as HTMLElement;
  const feedbackEl = backdrop.querySelector('.settings-feedback') as HTMLElement;
  const panelHostEl = backdrop.querySelector('.settings-panel-host') as HTMLElement;

  function renderChrome(): void {
    const title = t('settings.drawer.title');
    backdrop.setAttribute('aria-label', title);
    titleEl.textContent = title;
    closeBtnEl.setAttribute('aria-label', t('settings.drawer.close_aria'));
    navEl.setAttribute('aria-label', t('settings.drawer.nav_aria'));
  }

  function renderSaveStatus(): void {
    saveStatusEl.dataset.tone = saveStatusTone;
    saveStatusEl.textContent = t(saveStatusKey);
  }

  function setSaveStatus(tone: SaveStatusTone, key: string): void {
    saveStatusTone = tone;
    saveStatusKey = key;
    renderSaveStatus();
  }

  function renderFeedback(): void {
    if (!feedbackText) {
      feedbackEl.hidden = true;
      feedbackEl.textContent = '';
      feedbackEl.dataset.tone = 'info';
      return;
    }
    feedbackEl.hidden = false;
    feedbackEl.dataset.tone = feedbackTone;
    feedbackEl.textContent = feedbackText;
  }

  function showFeedback(tone: FeedbackTone, text: string): void {
    feedbackTone = tone;
    feedbackText = text;
    renderFeedback();
  }

  function renderNav(): void {
    navEl.innerHTML = SETTINGS_TABS.map((tab) => {
      const isActive = tab.id === activeTab;
      return `<button
        type="button"
        role="tab"
        class="settings-nav-item${isActive ? ' active' : ''}"
        data-tab="${esc(tab.id)}"
        aria-selected="${isActive ? 'true' : 'false'}"
      >${esc(tab.label)}</button>`;
    }).join('');
  }

  function renderVersionFooter(): void {
    const status = computeVersionStatus(versionSnapshot);
    if (!status.primaryVersion && !status.hasMismatch) {
      versionFooterEl.hidden = true;
      versionFooterEl.innerHTML = '';
      return;
    }
    versionFooterEl.hidden = false;
    const labelHtml = status.primaryVersion
      ? `<span class="settings-version-footer-label">${esc(
          t('settings.version.footer_label', {version: status.primaryVersion}),
        )}</span>`
      : '';
    const mismatchTitle = t('settings.version.footer_mismatch_title');
    const dotHtml = status.hasMismatch
      ? `<button
          type="button"
          class="settings-version-mismatch-dot"
          data-action="open-version-details"
          title="${esc(mismatchTitle)}"
          aria-label="${esc(mismatchTitle)}"
        ></button>`
      : '';
    versionFooterEl.innerHTML = `${labelHtml}${dotHtml}`;
  }

  function renderCapsuleTab(cfg: MonitorConfig): string {
    const cap = cfg.capsule;
    const hostSwitches = SUPPORTED_OVERLAY_HOSTS.map((host) =>
      renderToggleRow({
        path: `capsule.hosts.${host}`,
        label: OVERLAY_HOST_LABELS[host],
        checked: cap.hosts[host],
        disabled: !cap.enabled,
      }),
    ).join('');

    return `
      <section class="settings-section">
        <h3 class="settings-section-title">${esc(t('settings.capsule.section.basic'))}</h3>
        ${renderToggleRow({
          path: 'capsule.enabled',
          label: t('settings.capsule.enabled.label'),
          desc: t('settings.capsule.enabled.desc'),
          checked: cap.enabled,
        })}
        <div class="settings-subgrid">${hostSwitches}</div>
      </section>
      <section class="settings-section">
        <h3 class="settings-section-title">${esc(t('settings.capsule.section.behavior'))}</h3>
        ${renderSelectRow({
          path: 'capsule.idle_mode',
          label: t('settings.capsule.idle_mode.label'),
          desc: t('settings.capsule.idle_mode.desc'),
          value: cap.idle_mode,
          disabled: !cap.enabled,
          options: [
            {value: 'icon', label: t('settings.capsule.idle_mode.option.icon')},
            {value: 'label', label: t('settings.capsule.idle_mode.option.label')},
            {value: 'hidden', label: t('settings.capsule.idle_mode.option.hidden')},
          ],
        })}
        ${renderSelectRow({
          path: 'capsule.position',
          label: t('settings.capsule.position.label'),
          desc: t('settings.capsule.position.desc'),
          value: cap.position,
          disabled: !cap.enabled,
          options: [
            {value: 'auto', label: t('settings.capsule.position.option.auto')},
            {value: 'before_usage', label: t('settings.capsule.position.option.before_usage')},
            {value: 'after_usage', label: t('settings.capsule.position.option.after_usage')},
          ],
        })}
        ${renderSelectRow({
          path: 'capsule.click_target',
          label: t('settings.capsule.click_target.label'),
          desc: t('settings.capsule.click_target.desc'),
          value: cap.click_target,
          disabled: !cap.enabled,
          options: [
            {value: 'auto', label: t('settings.capsule.click_target.option.auto')},
            {value: 'browser', label: t('settings.capsule.click_target.option.browser')},
          ],
        })}
        ${renderToggleRow({
          path: 'capsule.hide_ide_statusbar_when_mounted',
          label: t('settings.capsule.hide_statusbar.label'),
          desc: t('settings.capsule.hide_statusbar.desc'),
          checked: cap.hide_ide_statusbar_when_mounted,
          disabled: !cap.enabled,
        })}
      </section>
      <section class="settings-section">
        <h3 class="settings-section-title">${esc(t('settings.capsule.section.hover'))}</h3>
        ${renderToggleRow({
          path: 'capsule.hover.enabled',
          label: t('settings.capsule.hover_enabled.label'),
          desc: t('settings.capsule.hover_enabled.desc'),
          checked: cap.hover.enabled,
          disabled: !cap.enabled,
        })}
        ${renderToggleRow({
          path: 'capsule.hover.show_mini_office',
          label: t('settings.capsule.hover_mini_office.label'),
          desc: t('settings.capsule.hover_mini_office.desc'),
          checked: cap.hover.show_mini_office,
          disabled: !cap.enabled,
        })}
        ${renderNumberRow({
          path: 'capsule.hover.recent_runs_limit',
          label: t('settings.capsule.hover_recent_limit.label'),
          desc: t('settings.capsule.hover_recent_limit.desc'),
          value: cap.hover.recent_runs_limit,
          min: 1,
          max: 5,
          step: 1,
          unit: t('settings.unit.items'),
          disabled: !cap.enabled,
        })}
      </section>
    `;
  }

  function renderViewTab(cfg: MonitorConfig): string {
    const v = cfg.view;
    return `
      <section class="settings-section">
        <h3 class="settings-section-title">${esc(t('settings.view.section.default'))}</h3>
        ${renderSelectRow({
          path: 'view.default_scope',
          label: t('settings.view.default_scope.label'),
          desc: t('settings.view.default_scope.desc'),
          value: v.default_scope,
          options: [
            {value: 'workspace', label: t('settings.view.default_scope.option.workspace')},
            {value: 'all', label: t('settings.view.default_scope.option.all')},
          ],
        })}
        ${renderSelectRow({
          path: 'view.default_tab',
          label: t('settings.view.default_tab.label'),
          value: v.default_tab,
          options: [
            {value: 'timeline', label: t('settings.view.default_tab.option.timeline')},
            {value: 'diff', label: t('settings.view.default_tab.option.diff')},
            {value: 'logs', label: t('settings.view.default_tab.option.logs')},
          ],
        })}
        ${renderToggleRow({
          path: 'view.hide_thinking',
          label: t('settings.view.hide_thinking.label'),
          desc: t('settings.view.hide_thinking.desc'),
          checked: v.hide_thinking,
        })}
        ${renderSelectRow({
          path: 'view.diff_view_mode',
          label: t('settings.view.diff_view_mode.label'),
          value: v.diff_view_mode,
          options: [
            {value: 'unified', label: t('settings.view.diff_view_mode.option.unified')},
            {value: 'split', label: t('settings.view.diff_view_mode.option.split')},
          ],
        })}
      </section>
      <section class="settings-section">
        <h3 class="settings-section-title">${esc(t('settings.view.section.refresh'))}</h3>
        ${renderToggleRow({
          path: 'view.auto_refresh',
          label: t('settings.view.auto_refresh.label'),
          checked: v.auto_refresh,
        })}
        ${renderNumberRow({
          path: 'view.poll_interval_ms',
          label: t('settings.view.poll_interval.label'),
          desc: t('settings.view.poll_interval.desc'),
          value: v.poll_interval_ms,
          min: 1000,
          max: 15000,
          step: 500,
          unit: 'ms',
        })}
        ${renderNumberRow({
          path: 'view.history_limit',
          label: t('settings.view.history_limit.label'),
          desc: t('settings.view.history_limit.desc'),
          value: v.history_limit,
          min: 10,
          max: 200,
          step: 5,
          unit: t('settings.unit.items'),
        })}
      </section>
      <section class="settings-section">
        <h3 class="settings-section-title">${esc(t('settings.view.section.ide'))}</h3>
        ${renderToggleRow({
          path: 'view.auto_open_on_new_run',
          label: t('settings.view.auto_open_on_new_run.label'),
          desc: t('settings.view.auto_open_on_new_run.desc'),
          checked: v.auto_open_on_new_run,
        })}
        ${renderSelectRow({
          path: 'view.open_file_column',
          label: t('settings.view.open_file_column.label'),
          value: v.open_file_column,
          options: [
            {value: 'beside', label: t('settings.view.open_file_column.option.beside')},
            {value: 'active', label: t('settings.view.open_file_column.option.active')},
          ],
        })}
      </section>
    `;
  }

  function renderOfficeTab(cfg: MonitorConfig): string {
    const o = cfg.office;
    return `
      <section class="settings-section">
        <h3 class="settings-section-title">${esc(t('settings.office.section.drawer'))}</h3>
        ${renderToggleRow({
          path: 'office.open',
          label: t('settings.office.open.label'),
          checked: o.open,
        })}
        ${renderSelectRow({
          path: 'office.dock',
          label: t('settings.office.dock.label'),
          value: o.dock,
          options: [
            {value: 'top', label: t('settings.office.dock.option.top')},
            {value: 'bottom', label: t('settings.office.dock.option.bottom')},
          ],
        })}
        ${renderSelectRow({
          path: 'office.height_mode',
          label: t('settings.office.height_mode.label'),
          value: o.height_mode,
          options: [
            {value: 'auto', label: t('settings.office.height_mode.option.auto')},
            {value: 'compact', label: t('settings.office.height_mode.option.compact')},
            {value: 'standard', label: t('settings.office.height_mode.option.standard')},
            {value: 'wide', label: t('settings.office.height_mode.option.wide')},
            {value: 'custom', label: t('settings.office.height_mode.option.custom')},
          ],
        })}
        ${renderNumberRow({
          path: 'office.height',
          label: t('settings.office.height.label'),
          desc: t('settings.office.height.desc'),
          value: o.height,
          min: 120,
          max: 420,
          step: 10,
          unit: 'px',
        })}
        ${renderSelectRow({
          path: 'office.scope',
          label: t('settings.office.scope.label'),
          value: o.scope,
          options: [
            {value: 'run', label: t('settings.office.scope.option.run')},
            {value: 'global', label: t('settings.office.scope.option.global')},
          ],
        })}
        ${renderToggleRow({
          path: 'office.show_external',
          label: t('settings.office.show_external.label'),
          checked: o.show_external,
        })}
        ${renderSelectRow({
          path: 'office.fps_mode',
          label: t('settings.office.fps_mode.label'),
          desc: t('settings.office.fps_mode.desc'),
          value: o.fps_mode,
          options: [
            {value: 'normal', label: t('settings.office.fps_mode.option.normal')},
            {value: 'eco', label: t('settings.office.fps_mode.option.eco')},
            {value: 'static', label: t('settings.office.fps_mode.option.static')},
          ],
        })}
      </section>
    `;
  }

  function renderAppearanceTab(cfg: MonitorConfig): string {
    const a = cfg.appearance;
    return `
      <section class="settings-section">
        <h3 class="settings-section-title">${esc(t('settings.appearance.section.visual'))}</h3>
        ${renderSelectRow({
          path: 'appearance.theme',
          label: t('settings.appearance.theme.label'),
          desc: t('settings.appearance.theme.desc'),
          value: a.theme,
          options: [
            {value: 'host', label: t('settings.appearance.theme.option.host')},
            {value: 'light', label: t('settings.appearance.theme.option.light')},
            {value: 'dark', label: t('settings.appearance.theme.option.dark')},
          ],
        })}
        ${renderSelectRow({
          path: 'appearance.language',
          label: t('settings.appearance.language.label'),
          desc: t('settings.appearance.language.desc'),
          value: a.language,
          options: [
            {value: 'auto', label: t('settings.appearance.language.option.auto')},
            {value: 'zh-CN', label: t('settings.appearance.language.option.zh_cn')},
            {value: 'en', label: t('settings.appearance.language.option.en')},
          ],
        })}
        ${renderSelectRow({
          path: 'appearance.density',
          label: t('settings.appearance.density.label'),
          desc: t('settings.appearance.density.desc'),
          value: a.density,
          options: [
            {value: 'compact', label: t('settings.appearance.density.option.compact')},
            {value: 'standard', label: t('settings.appearance.density.option.standard')},
            {value: 'comfortable', label: t('settings.appearance.density.option.comfortable')},
          ],
        })}
        ${renderSelectRow({
          path: 'appearance.accent',
          label: t('settings.appearance.accent.label'),
          value: a.accent,
          options: [
            {value: 'host', label: t('settings.appearance.accent.option.host')},
            {value: 'indigo', label: t('settings.appearance.accent.option.indigo')},
            {value: 'emerald', label: t('settings.appearance.accent.option.emerald')},
            {value: 'amber', label: t('settings.appearance.accent.option.amber')},
            {value: 'rose', label: t('settings.appearance.accent.option.rose')},
          ],
        })}
        ${renderSelectRow({
          path: 'appearance.reduced_motion',
          label: t('settings.appearance.reduced_motion.label'),
          desc: t('settings.appearance.reduced_motion.desc'),
          value: a.reduced_motion,
          options: [
            {value: 'system', label: t('settings.appearance.reduced_motion.option.system')},
            {value: 'always', label: t('settings.appearance.reduced_motion.option.always')},
            {value: 'never', label: t('settings.appearance.reduced_motion.option.never')},
          ],
        })}
      </section>
    `;
  }

  function renderIntegrationsTab(cfg: MonitorConfig): string {
    const i = cfg.integrations;
    return `
      <section class="settings-section">
        <h3 class="settings-section-title">${esc(t('settings.integrations.section.external'))}</h3>
        ${renderToggleRow({
          path: 'integrations.scan_external_sessions',
          label: t('settings.integrations.scan_external.label'),
          desc: t('settings.integrations.scan_external.desc'),
          checked: i.scan_external_sessions,
        })}
        ${renderNumberRow({
          path: 'integrations.external_max_age_seconds',
          label: t('settings.integrations.external_max_age.label'),
          desc: t('settings.integrations.external_max_age.desc'),
          value: i.external_max_age_seconds,
          min: 300,
          max: 86400,
          step: 60,
          unit: t('settings.unit.seconds'),
        })}
      </section>
      <section class="settings-section">
        <h3 class="settings-section-title">${esc(t('settings.integrations.section.notifications'))}</h3>
        ${renderToggleRow({
          path: 'integrations.notify_on_complete',
          label: t('settings.integrations.notify_complete.label'),
          checked: i.notify_on_complete,
        })}
        ${renderToggleRow({
          path: 'integrations.notify_on_fail',
          label: t('settings.integrations.notify_fail.label'),
          checked: i.notify_on_fail,
        })}
        ${renderToggleRow({
          path: 'integrations.notify_sound',
          label: t('settings.integrations.notify_sound.label'),
          checked: i.notify_sound,
        })}
      </section>
    `;
  }

  function renderRetentionTab(cfg: MonitorConfig): string {
    const r = cfg.retention;
    const activePreset = detectRetentionPreset(r);
    const presetsHtml = RETENTION_PRESET_IDS.map((presetId) => {
      const isSelected = activePreset === presetId;
      return `<button
        type="button"
        class="settings-preset-btn${isSelected ? ' active' : ''}"
        data-action="apply-retention-preset"
        data-preset="${esc(presetId)}"
        aria-pressed="${isSelected ? 'true' : 'false'}"
      >
        <span class="settings-preset-name">${esc(t(`settings.retention.preset.${presetId}.label`))}</span>
        <span class="settings-preset-desc">${esc(t(`settings.retention.preset.${presetId}.desc`))}</span>
      </button>`;
    }).join('');

    return `
      <section class="settings-section">
        <h3 class="settings-section-title">${esc(t('settings.retention.section.policy'))}</h3>
        ${renderToggleRow({
          path: 'retention.auto_archive',
          label: t('settings.retention.auto_archive.label'),
          desc: t('settings.retention.auto_archive.desc'),
          checked: r.auto_archive,
        })}
        <div class="settings-retention-note">${esc(t('settings.retention.purge_manual_note'))}</div>
      </section>
      <section class="settings-section">
        <h3 class="settings-section-title">${esc(t('settings.retention.section.presets'))}</h3>
        <div class="settings-preset-group">${presetsHtml}</div>
      </section>
      <section class="settings-section">
        <h3 class="settings-section-title">${esc(t('settings.retention.section.thresholds'))}</h3>
        ${renderNumberRow({
          path: 'retention.completed_run_days',
          label: t('settings.retention.completed_run_days.label'),
          desc: t('settings.retention.completed_run_days.desc'),
          value: r.completed_run_days,
          min: 1,
          max: 365,
          step: 1,
          unit: t('settings.unit.days'),
        })}
        ${renderNumberRow({
          path: 'retention.failed_run_days',
          label: t('settings.retention.failed_run_days.label'),
          desc: t('settings.retention.failed_run_days.desc'),
          value: r.failed_run_days,
          min: 1,
          max: 365,
          step: 1,
          unit: t('settings.unit.days'),
        })}
        ${renderNumberRow({
          path: 'retention.orphan_plan_days',
          label: t('settings.retention.orphan_plan_days.label'),
          desc: t('settings.retention.orphan_plan_days.desc'),
          value: r.orphan_plan_days,
          min: 1,
          max: 365,
          step: 1,
          unit: t('settings.unit.days'),
        })}
        ${renderNumberRow({
          path: 'retention.repo_temp_days',
          label: t('settings.retention.repo_temp_days.label'),
          desc: t('settings.retention.repo_temp_days.desc'),
          value: r.repo_temp_days,
          min: 1,
          max: 365,
          step: 1,
          unit: t('settings.unit.days'),
        })}
        ${renderNumberRow({
          path: 'retention.repo_tracked_warn_days',
          label: t('settings.retention.repo_tracked_warn_days.label'),
          desc: t('settings.retention.repo_tracked_warn_days.desc'),
          value: r.repo_tracked_warn_days,
          min: 1,
          max: 365,
          step: 1,
          unit: t('settings.unit.days'),
        })}
        ${renderNumberRow({
          path: 'retention.keep_recent_per_workspace',
          label: t('settings.retention.keep_recent_per_workspace.label'),
          desc: t('settings.retention.keep_recent_per_workspace.desc'),
          value: r.keep_recent_per_workspace,
          min: 0,
          max: 100,
          step: 1,
          unit: t('settings.unit.items'),
        })}
        ${renderNumberRow({
          path: 'retention.purge_after_archive_days',
          label: t('settings.retention.purge_after_archive_days.label'),
          desc: t('settings.retention.purge_after_archive_days.desc'),
          value: r.purge_after_archive_days,
          min: 1,
          max: 3650,
          step: 1,
          unit: t('settings.unit.days'),
        })}
      </section>
      <section class="settings-section">
        <h3 class="settings-section-title">${esc(t('settings.retention.section.globs'))}</h3>
        ${renderTextareaRow({
          path: 'retention.repo_tracked_globs',
          label: t('settings.retention.repo_tracked_globs.label'),
          desc: t('settings.retention.repo_tracked_globs.desc'),
          value: r.repo_tracked_globs.join('\n'),
          placeholder: 'docs/plans/**\ndocs/context/**',
          rows: 3,
        })}
        ${renderTextareaRow({
          path: 'retention.repo_temp_globs',
          label: t('settings.retention.repo_temp_globs.label'),
          desc: t('settings.retention.repo_temp_globs.desc'),
          value: r.repo_temp_globs.join('\n'),
          placeholder: '.qa-artifacts/**\n**/*-briefs/**\n**/*.plan.json',
          rows: 3,
        })}
      </section>
    `;
  }

  function renderVersionSection(): string {
    const status = computeVersionStatus(versionSnapshot);
    const unavailable = t('settings.service.version.unavailable');
    const rows: Array<{key: 'runtime' | 'ui' | 'extension'; label: string; value: string}> = [
      {
        key: 'runtime',
        label: t('settings.service.version.runtime'),
        value: versionSnapshot.runtimeVersion || unavailable,
      },
      {
        key: 'ui',
        label: t('settings.service.version.ui'),
        value: versionSnapshot.uiVersion || unavailable,
      },
      {
        key: 'extension',
        label: t('settings.service.version.extension'),
        value: versionSnapshot.extensionVersion || unavailable,
      },
    ];
    const rowsHtml = rows
      .map(
        (row) => `
          <div class="settings-version-row" data-version-row="${esc(row.key)}">
            <span class="settings-version-key">${esc(row.label)}</span>
            <span class="settings-version-value">${esc(row.value)}</span>
          </div>`,
      )
      .join('');
    const mismatchBannerHtml = status.hasMismatch
      ? `<div class="settings-version-mismatch-banner" role="status">${esc(
          t('settings.service.version.mismatch_warn', {detail: status.mismatchDetail}),
        )}</div>`
      : '';
    const copyLabel = versionCopied
      ? t('settings.service.version.copied_btn')
      : t('settings.service.version.copy_btn');
    return `
      <section class="settings-section settings-version-section" data-version-section>
        <div class="settings-section-head">
          <h3 class="settings-section-title">${esc(t('settings.service.section.version'))}</h3>
          <button
            type="button"
            class="settings-action-btn"
            data-action="copy-versions"
          >${esc(copyLabel)}</button>
        </div>
        ${mismatchBannerHtml}
        <div class="settings-version-grid">${rowsHtml}</div>
      </section>`;
  }

  function renderServiceTab(cfg: MonitorConfig): string {
    const svc = cfg.service;
    const hosts = diagnostics?.hosts?.length ? diagnostics.hosts : buildFallbackHosts(cfg);
    const daemonRunning = Boolean(diagnostics?.daemon?.running);
    const daemonPid = diagnostics?.daemon?.pid;
    const daemonSummary = diagnostics
      ? daemonRunning
        ? t('settings.service.daemon.running', {
            pid: daemonPid ?? '-',
            count: diagnostics.daemon.mounted_hosts.length,
          })
        : t('settings.service.daemon.stopped')
      : t('settings.service.daemon.unloaded');

    const hostCardsHtml = hosts
      .map((hostDiag) => {
        const badge = formatHostStatusBadge(hostDiag);
        const isConfirming = confirmAuthorizeHost === hostDiag.host;
        const isAuthorizing = authorizingHost === hostDiag.host;
        const canAuthorize = hostDiag.status === 'port_disabled' || !hostDiag.authorized;
        const authorizeBtnLabel = hostDiag.authorized
          ? t('settings.service.host.recheck_authorize')
          : t('settings.service.host.authorize_btn');
        const portText = hostDiag.port ? `CDP :${hostDiag.port}` : '';
        const resolvedHint = resolveHostHint(hostDiag);
        return `
          <div class="settings-host-card" data-host="${esc(hostDiag.host)}" data-status="${esc(hostDiag.status)}">
            <div class="settings-host-card-head">
              <div class="settings-host-title-wrap">
                <span class="settings-host-name">${esc(hostDiag.label)}</span>
                <span class="settings-host-status" data-tone="${esc(badge.tone)}">${esc(badge.text)}</span>
                ${portText ? `<span class="settings-host-port">${esc(portText)}</span>` : ''}
                ${hostDiag.authorized ? `<span class="settings-host-auth-tag">${esc(t('settings.service.host.authorized_tag'))}</span>` : ''}
              </div>
              ${
                canAuthorize
                  ? `<button
                      type="button"
                      class="settings-action-btn"
                      data-action="request-authorize"
                      data-host="${esc(hostDiag.host)}"
                      ${isAuthorizing ? 'disabled' : ''}
                    >${esc(isAuthorizing ? t('settings.service.host.authorizing') : authorizeBtnLabel)}</button>`
                  : ''
              }
            </div>
            <div class="settings-host-hint">${esc(resolvedHint)}</div>
            ${
              hostDiag.argv_path
                ? `<div class="settings-host-path">${esc(t('settings.service.host.config_file_label'))}<code>${esc(hostDiag.argv_path)}</code></div>`
                : ''
            }
            ${
              isConfirming
                ? `<div class="settings-confirm-box" data-confirm-host="${esc(hostDiag.host)}">
                    <div class="settings-confirm-text">
                      ${t('settings.service.host.authorize_confirm_html', {host: esc(hostDiag.label)})}
                    </div>
                    <div class="settings-confirm-actions">
                      <button
                        type="button"
                        class="settings-action-btn primary"
                        data-action="confirm-authorize"
                        data-host="${esc(hostDiag.host)}"
                        ${isAuthorizing ? 'disabled' : ''}
                      >${esc(isAuthorizing ? t('settings.service.host.confirm_writing') : t('settings.service.host.confirm_write_btn'))}</button>
                      <button
                        type="button"
                        class="settings-action-btn"
                        data-action="cancel-authorize"
                        ${isAuthorizing ? 'disabled' : ''}
                      >${esc(t('common.cancel'))}</button>
                    </div>
                  </div>`
                : ''
            }
          </div>`;
      })
      .join('');

    return `
      <section class="settings-section">
        <h3 class="settings-section-title">${esc(t('settings.service.section.local'))}</h3>
        ${renderNumberRow({
          path: 'service.admin_port',
          label: t('settings.service.admin_port.label'),
          desc: t('settings.service.admin_port.desc'),
          value: svc.admin_port,
          min: 1024,
          max: 65535,
          step: 1,
        })}
        ${renderToggleRow({
          path: 'service.auto_patch_debug_port',
          label: t('settings.service.auto_patch.label'),
          desc: t('settings.service.auto_patch.desc'),
          checked: svc.auto_patch_debug_port,
        })}
      </section>
      ${renderVersionSection()}
      <section class="settings-section">
        <div class="settings-section-head">
          <div>
            <h3 class="settings-section-title">${esc(t('settings.service.section.hosts'))}</h3>
            <div class="settings-daemon-summary">${esc(daemonSummary)}</div>
          </div>
          <button
            type="button"
            class="settings-action-btn"
            data-action="refresh-diagnostics"
            ${refreshingDiagnostics ? 'disabled' : ''}
          >${esc(refreshingDiagnostics ? t('settings.service.refreshing_btn') : t('settings.service.refresh_btn'))}</button>
        </div>
        <div class="settings-host-list">${hostCardsHtml}</div>
      </section>
      <section class="settings-section settings-danger-zone">
        <h3 class="settings-section-title">${esc(t('settings.service.section.reset'))}</h3>
        <p class="settings-row-desc">${esc(t('settings.service.reset.desc'))}</p>
        ${
          confirmResetOpen
            ? `<div class="settings-reset-confirm">
                <div class="settings-confirm-text">${esc(t('settings.service.reset.confirm_text'))}</div>
                <div class="settings-confirm-actions">
                  <button
                    type="button"
                    class="settings-action-btn danger"
                    data-action="confirm-reset"
                    ${resetInFlight ? 'disabled' : ''}
                  >${esc(resetInFlight ? t('settings.service.reset.resetting_btn') : t('settings.service.reset.confirm_btn'))}</button>
                  <button
                    type="button"
                    class="settings-action-btn"
                    data-action="cancel-reset"
                    ${resetInFlight ? 'disabled' : ''}
                  >${esc(t('common.cancel'))}</button>
                </div>
              </div>`
            : `<button type="button" class="settings-action-btn danger" data-action="request-reset">${esc(t('settings.service.reset.request_btn'))}</button>`
        }
      </section>
    `;
  }

  function renderActivePanel(): void {
    const tabMeta = SETTINGS_TABS.find((tab) => tab.id === activeTab) ?? SETTINGS_TABS[0];
    let bodyHtml = '';
    if (activeTab === 'capsule') bodyHtml = renderCapsuleTab(currentConfig);
    else if (activeTab === 'view') bodyHtml = renderViewTab(currentConfig);
    else if (activeTab === 'office') bodyHtml = renderOfficeTab(currentConfig);
    else if (activeTab === 'appearance') bodyHtml = renderAppearanceTab(currentConfig);
    else if (activeTab === 'integrations') bodyHtml = renderIntegrationsTab(currentConfig);
    else if (activeTab === 'retention') bodyHtml = renderRetentionTab(currentConfig);
    else bodyHtml = renderServiceTab(currentConfig);

    panelHostEl.innerHTML = `
      <div class="settings-panel" data-panel="${esc(activeTab)}" role="tabpanel">
        <div class="settings-panel-intro">${esc(tabMeta.description)}</div>
        ${bodyHtml}
      </div>`;
  }

  function renderAll(): void {
    renderChrome();
    renderSaveStatus();
    renderNav();
    renderVersionFooter();
    renderFeedback();
    renderActivePanel();
  }

  function buildPatchFromField(
    path: string,
    target: HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement,
  ): MonitorConfigPatch | null {
    const parts = path.split('.');
    if (parts.length < 2) return null;

    if (parts[0] === 'capsule') {
      if (parts[1] === 'enabled') return {capsule: {enabled: readCheckboxChecked(target)}};
      if (parts[1] === 'hide_ide_statusbar_when_mounted') {
        return {capsule: {hide_ide_statusbar_when_mounted: readCheckboxChecked(target)}};
      }
      if (parts[1] === 'idle_mode') return {capsule: {idle_mode: target.value as CapsuleIdleMode}};
      if (parts[1] === 'position') return {capsule: {position: target.value as CapsulePosition}};
      if (parts[1] === 'click_target') return {capsule: {click_target: target.value as CapsuleClickTarget}};
      if (parts[1] === 'hosts' && parts[2] && SUPPORTED_OVERLAY_HOSTS.includes(parts[2] as OverlayHostId)) {
        const host = parts[2] as OverlayHostId;
        return {capsule: {hosts: {[host]: readCheckboxChecked(target)}}};
      }
      if (parts[1] === 'hover') {
        if (parts[2] === 'enabled') {
          return {capsule: {hover: {enabled: readCheckboxChecked(target)}}};
        }
        if (parts[2] === 'show_mini_office') {
          return {capsule: {hover: {show_mini_office: readCheckboxChecked(target)}}};
        }
        if (parts[2] === 'show_quick_actions') {
          return {capsule: {hover: {show_quick_actions: readCheckboxChecked(target)}}};
        }
        if (parts[2] === 'recent_runs_limit') {
          const val = parseIntField(target.value, 1, 5, currentConfig.capsule.hover.recent_runs_limit);
          return {capsule: {hover: {recent_runs_limit: val}}};
        }
      }
      return null;
    }

    if (parts[0] === 'view') {
      if (parts[1] === 'default_scope') return {view: {default_scope: target.value as ViewScope}};
      if (parts[1] === 'default_tab') return {view: {default_tab: target.value as ViewTab}};
      if (parts[1] === 'hide_thinking') return {view: {hide_thinking: readCheckboxChecked(target)}};
      if (parts[1] === 'diff_view_mode') return {view: {diff_view_mode: target.value as ViewDiffMode}};
      if (parts[1] === 'auto_refresh') return {view: {auto_refresh: readCheckboxChecked(target)}};
      if (parts[1] === 'poll_interval_ms') {
        return {view: {poll_interval_ms: parseIntField(target.value, 1000, 15000, currentConfig.view.poll_interval_ms)}};
      }
      if (parts[1] === 'history_limit') {
        return {view: {history_limit: parseIntField(target.value, 10, 200, currentConfig.view.history_limit)}};
      }
      if (parts[1] === 'auto_open_on_new_run') {
        return {view: {auto_open_on_new_run: readCheckboxChecked(target)}};
      }
      if (parts[1] === 'open_file_column') return {view: {open_file_column: target.value as OpenFileColumn}};
      return null;
    }

    if (parts[0] === 'office') {
      if (parts[1] === 'open') return {office: {open: readCheckboxChecked(target)}};
      if (parts[1] === 'dock') return {office: {dock: target.value as OfficeDockMode}};
      if (parts[1] === 'height_mode') return {office: {height_mode: target.value as OfficeHeightMode}};
      if (parts[1] === 'height') {
        return {office: {height: parseIntField(target.value, 120, 420, currentConfig.office.height)}};
      }
      if (parts[1] === 'scope') return {office: {scope: target.value as OfficeScopeMode}};
      if (parts[1] === 'show_external') return {office: {show_external: readCheckboxChecked(target)}};
      if (parts[1] === 'fps_mode') return {office: {fps_mode: target.value as OfficeFpsMode}};
      return null;
    }

    if (parts[0] === 'appearance') {
      if (parts[1] === 'theme') return {appearance: {theme: target.value as AppearanceTheme}};
      if (parts[1] === 'language') return {appearance: {language: target.value as AppearanceLanguage}};
      if (parts[1] === 'density') return {appearance: {density: target.value as AppearanceDensity}};
      if (parts[1] === 'accent') return {appearance: {accent: target.value as AppearanceAccent}};
      if (parts[1] === 'reduced_motion') {
        return {appearance: {reduced_motion: target.value as AppearanceReducedMotion}};
      }
      return null;
    }

    if (parts[0] === 'integrations') {
      if (parts[1] === 'scan_external_sessions') {
        return {integrations: {scan_external_sessions: readCheckboxChecked(target)}};
      }
      if (parts[1] === 'external_max_age_seconds') {
        return {
          integrations: {
            external_max_age_seconds: parseIntField(
              target.value,
              300,
              86400,
              currentConfig.integrations.external_max_age_seconds,
            ),
          },
        };
      }
      if (parts[1] === 'notify_on_complete') {
        return {integrations: {notify_on_complete: readCheckboxChecked(target)}};
      }
      if (parts[1] === 'notify_on_fail') {
        return {integrations: {notify_on_fail: readCheckboxChecked(target)}};
      }
      if (parts[1] === 'notify_sound') {
        return {integrations: {notify_sound: readCheckboxChecked(target)}};
      }
      return null;
    }

    if (parts[0] === 'service') {
      if (parts[1] === 'admin_port') {
        return {service: {admin_port: parseIntField(target.value, 1024, 65535, currentConfig.service.admin_port)}};
      }
      if (parts[1] === 'auto_patch_debug_port') {
        return {service: {auto_patch_debug_port: readCheckboxChecked(target)}};
      }
      return null;
    }

    if (parts[0] === 'retention') {
      if (parts[1] === 'auto_archive') {
        return {retention: {auto_archive: readCheckboxChecked(target)}};
      }
      if (parts[1] === 'completed_run_days') {
        return {
          retention: {
            completed_run_days: parseIntField(target.value, 1, 365, currentConfig.retention.completed_run_days),
          },
        };
      }
      if (parts[1] === 'failed_run_days') {
        return {
          retention: {
            failed_run_days: parseIntField(target.value, 1, 365, currentConfig.retention.failed_run_days),
          },
        };
      }
      if (parts[1] === 'orphan_plan_days') {
        return {
          retention: {
            orphan_plan_days: parseIntField(target.value, 1, 365, currentConfig.retention.orphan_plan_days),
          },
        };
      }
      if (parts[1] === 'repo_temp_days') {
        return {
          retention: {
            repo_temp_days: parseIntField(target.value, 1, 365, currentConfig.retention.repo_temp_days),
          },
        };
      }
      if (parts[1] === 'repo_tracked_warn_days') {
        return {
          retention: {
            repo_tracked_warn_days: parseIntField(
              target.value,
              1,
              365,
              currentConfig.retention.repo_tracked_warn_days,
            ),
          },
        };
      }
      if (parts[1] === 'keep_recent_per_workspace') {
        return {
          retention: {
            keep_recent_per_workspace: parseIntField(
              target.value,
              0,
              100,
              currentConfig.retention.keep_recent_per_workspace,
            ),
          },
        };
      }
      if (parts[1] === 'purge_after_archive_days') {
        return {
          retention: {
            purge_after_archive_days: parseIntField(
              target.value,
              1,
              3650,
              currentConfig.retention.purge_after_archive_days,
            ),
          },
        };
      }
      if (parts[1] === 'repo_tracked_globs') {
        const globs = parseGlobTextarea(target.value);
        return {
          retention: {
            repo_tracked_globs: globs.length > 0 ? globs : [...DEFAULT_MONITOR_CONFIG.retention.repo_tracked_globs],
          },
        };
      }
      if (parts[1] === 'repo_temp_globs') {
        const globs = parseGlobTextarea(target.value);
        return {
          retention: {
            repo_temp_globs: globs.length > 0 ? globs : [...DEFAULT_MONITOR_CONFIG.retention.repo_temp_globs],
          },
        };
      }
      return null;
    }

    return null;
  }

  async function flushPendingPatch(): Promise<void> {
    if (!pendingPatch) return;
    const patchToSend = pendingPatch;
    pendingPatch = null;
    const rollbackSnapshot = committedConfig;
    const optimisticSnapshot = currentConfig;
    const seq = ++saveSeq;
    setSaveStatus('saving', 'settings.save_status.saving');

    try {
      const returned = await options.onPatch(patchToSend, optimisticSnapshot);
      const resolved = returned ? normalizeMonitorConfig(returned) : optimisticSnapshot;
      committedConfig = resolved;
      if (seq === saveSeq && pendingPatch === null) {
        currentConfig = resolved;
        setSaveStatus('saved', 'settings.save_status.saved');
        renderAll();
      }
    } catch (err) {
      const message =
        err instanceof Error ? err.message : String(err || t('settings.feedback.save_failed_default'));
      if (seq === saveSeq && pendingPatch === null) {
        currentConfig = normalizeMonitorConfig(rollbackSnapshot);
        options.onOptimisticChange?.(currentConfig);
        renderAll();
      }
      setSaveStatus('error', 'settings.save_status.error');
      showFeedback('error', t('settings.feedback.save_failed', {message}));
      options.onError?.(message, err);
    }
  }

  function schedulePatch(patch: MonitorConfigPatch, rerender = true): void {
    const nextConfig = deepMergeMonitorConfig(currentConfig, patch);
    currentConfig = nextConfig;
    pendingPatch = mergeMonitorConfigPatches(pendingPatch, patch);
    if (feedbackTone === 'error') {
      showFeedback('info', '');
    }
    setSaveStatus('saving', 'settings.save_status.pending');
    options.onOptimisticChange?.(currentConfig);
    if (rerender) {
      renderAll();
    }
    if (debounceTimer !== null) {
      clearTimeout(debounceTimer);
    }
    debounceTimer = setTimeout(() => {
      debounceTimer = null;
      void flushPendingPatch();
    }, debounceMs);
  }

  async function runCopyVersions(): Promise<void> {
    const status = computeVersionStatus(versionSnapshot);
    let copied = false;
    try {
      if (options.onCopyVersions) {
        const res = await options.onCopyVersions(status.copyText);
        if (res && typeof res === 'object' && 'ok' in res) {
          copied = Boolean(res.ok);
          if (!copied && res.message) {
            showFeedback('error', res.message);
          }
        } else {
          copied = true;
        }
      } else {
        const clipboard = doc.defaultView?.navigator?.clipboard ?? globalThis.navigator?.clipboard;
        if (clipboard && typeof clipboard.writeText === 'function') {
          await clipboard.writeText(status.copyText);
          copied = true;
        }
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      showFeedback('error', msg);
      options.onError?.(msg, err);
      return;
    }

    if (!copied) return;
    versionCopied = true;
    if (activeTab === 'service') {
      renderActivePanel();
    }
    if (versionCopyTimer !== null) {
      clearTimeout(versionCopyTimer);
    }
    versionCopyTimer = setTimeout(() => {
      versionCopyTimer = null;
      versionCopied = false;
      if (activeTab === 'service') {
        renderActivePanel();
      }
    }, 1500);
  }

  async function runRefreshDiagnostics(): Promise<void> {
    if (!options.onRefreshDiagnostics || refreshingDiagnostics) return;
    refreshingDiagnostics = true;
    renderActivePanel();
    try {
      const next = await options.onRefreshDiagnostics();
      if (next) {
        diagnostics = next;
      }
    } catch (err) {
      const msg =
        err instanceof Error
          ? err.message
          : String(err || t('settings.feedback.refresh_failed_default'));
      showFeedback('error', t('settings.feedback.refresh_failed', {message: msg}));
      options.onError?.(msg, err);
    } finally {
      refreshingDiagnostics = false;
      renderActivePanel();
    }
  }

  async function runAuthorizeHost(host: OverlayHostId): Promise<void> {
    if (!options.onAuthorizeHost || authorizingHost) return;
    authorizingHost = host;
    renderActivePanel();
    try {
      const res = await options.onAuthorizeHost(host);
      confirmAuthorizeHost = null;
      const msg = resolveAuthorizeMessage(host, res);
      showFeedback('ok', msg);
      options.onNotice?.(msg);
      if (!currentConfig.service.authorized_hosts.includes(host)) {
        const nextHosts: OverlayHostId[] = [...currentConfig.service.authorized_hosts, host];
        committedConfig = deepMergeMonitorConfig(committedConfig, {
          service: {authorized_hosts: nextHosts},
        });
        currentConfig = deepMergeMonitorConfig(currentConfig, {
          service: {authorized_hosts: nextHosts},
        });
      }
      if (options.onRefreshDiagnostics) {
        const refreshed = await options.onRefreshDiagnostics();
        if (refreshed) diagnostics = refreshed;
      }
    } catch (err) {
      const msg =
        err instanceof Error
          ? err.message
          : String(err || t('settings.feedback.authorize_failed_default'));
      showFeedback('error', t('settings.feedback.authorize_failed', {message: msg}));
      options.onError?.(msg, err);
    } finally {
      authorizingHost = null;
      renderActivePanel();
    }
  }

  async function runResetAll(): Promise<void> {
    if (resetInFlight) return;
    if (debounceTimer !== null) {
      clearTimeout(debounceTimer);
      debounceTimer = null;
    }
    pendingPatch = null;
    saveSeq++;
    resetInFlight = true;
    renderActivePanel();

    try {
      const returned = options.onReset
        ? await options.onReset()
        : await options.onPatch(DEFAULT_MONITOR_CONFIG, normalizeMonitorConfig(DEFAULT_MONITOR_CONFIG));
      const nextCfg = returned ? normalizeMonitorConfig(returned) : normalizeMonitorConfig(DEFAULT_MONITOR_CONFIG);
      committedConfig = nextCfg;
      currentConfig = nextCfg;
      confirmResetOpen = false;
      options.onOptimisticChange?.(currentConfig);
      setSaveStatus('saved', 'settings.save_status.reset_saved');
      const msg = t('settings.feedback.reset_success');
      showFeedback('ok', msg);
      options.onNotice?.(msg);
    } catch (err) {
      const msg =
        err instanceof Error
          ? err.message
          : String(err || t('settings.feedback.reset_failed_default'));
      setSaveStatus('error', 'settings.save_status.reset_error');
      showFeedback('error', t('settings.feedback.reset_failed', {message: msg}));
      options.onError?.(msg, err);
    } finally {
      resetInFlight = false;
      renderAll();
    }
  }

  function handleBackdropClick(ev: Event): void {
    const target = ev.target as HTMLElement | null;
    if (!target) return;

    if (target === backdrop) {
      close();
      return;
    }

    const tabBtn = target.closest?.('[data-tab]') as HTMLElement | null;
    if (tabBtn) {
      const nextTab = tabBtn.getAttribute('data-tab') || '';
      if (VALID_TAB_IDS.has(nextTab) && nextTab !== activeTab) {
        activeTab = nextTab as SettingsTabId;
        confirmAuthorizeHost = null;
        confirmResetOpen = false;
        renderNav();
        renderActivePanel();
      }
      return;
    }

    const actionEl = target.closest?.('[data-action]') as HTMLElement | null;
    if (!actionEl) return;
    const action = actionEl.getAttribute('data-action');

    if (action === 'close') {
      close();
      return;
    }
    if (action === 'open-version-details') {
      if (activeTab !== 'service') {
        activeTab = 'service';
        confirmAuthorizeHost = null;
        confirmResetOpen = false;
        renderNav();
        renderActivePanel();
      }
      return;
    }
    if (action === 'copy-versions') {
      void runCopyVersions();
      return;
    }
    if (action === 'apply-retention-preset') {
      const preset = actionEl.getAttribute('data-preset') as RetentionPresetId | null;
      if (preset && RETENTION_PRESET_IDS.includes(preset)) {
        schedulePatch({retention: {...RETENTION_PRESETS[preset]}}, true);
      }
      return;
    }
    if (action === 'refresh-diagnostics') {
      void runRefreshDiagnostics();
      return;
    }
    if (action === 'request-authorize') {
      const host = actionEl.getAttribute('data-host') as OverlayHostId | null;
      if (host && SUPPORTED_OVERLAY_HOSTS.includes(host)) {
        confirmAuthorizeHost = host;
        renderActivePanel();
      }
      return;
    }
    if (action === 'cancel-authorize') {
      confirmAuthorizeHost = null;
      renderActivePanel();
      return;
    }
    if (action === 'confirm-authorize') {
      const host = actionEl.getAttribute('data-host') as OverlayHostId | null;
      if (host && SUPPORTED_OVERLAY_HOSTS.includes(host)) {
        void runAuthorizeHost(host);
      }
      return;
    }
    if (action === 'request-reset') {
      confirmResetOpen = true;
      renderActivePanel();
      return;
    }
    if (action === 'cancel-reset') {
      confirmResetOpen = false;
      renderActivePanel();
      return;
    }
    if (action === 'confirm-reset') {
      void runResetAll();
    }
  }

  function handleFormChange(ev: Event): void {
    const target = ev.target as HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement | null;
    if (!target || typeof target.getAttribute !== 'function') return;

    const settingPath = target.getAttribute('data-setting-path');
    if (!settingPath) return;

    const patch = buildPatchFromField(settingPath, target);
    if (!patch) return;

    const needsStructuralRerender =
      settingPath === 'capsule.enabled' ||
      settingPath === 'appearance.language' ||
      settingPath.startsWith('retention.');
    schedulePatch(patch, needsStructuralRerender);
  }

  function handleKeyDown(ev: Event): void {
    if (!opened) return;
    const keyEvent = ev as KeyboardEvent;
    if (keyEvent.key === 'Escape') {
      close();
    }
  }

  backdrop.addEventListener('click', handleBackdropClick);
  backdrop.addEventListener('change', handleFormChange);
  doc.addEventListener('keydown', handleKeyDown);

  renderAll();

  function open(initialTab?: SettingsTabId | string): void {
    if (typeof initialTab === 'string' && VALID_TAB_IDS.has(initialTab)) {
      activeTab = initialTab as SettingsTabId;
    }
    opened = true;
    backdrop.hidden = false;
    backdrop.setAttribute('aria-hidden', 'false');
    backdrop.classList.add('open');
    renderAll();
  }

  function close(): void {
    if (!opened) return;
    opened = false;
    confirmAuthorizeHost = null;
    confirmResetOpen = false;
    backdrop.hidden = true;
    backdrop.setAttribute('aria-hidden', 'true');
    backdrop.classList.remove('open');
    options.onClose?.();
  }

  return {
    element: backdrop,
    open,
    close,
    isOpen(): boolean {
      return opened;
    },
    getActiveTab(): SettingsTabId {
      return activeTab;
    },
    setConfig(cfg: MonitorConfig): void {
      const normalized = normalizeMonitorConfig(cfg);
      committedConfig = normalized;
      if (pendingPatch === null) {
        currentConfig = normalized;
        renderAll();
      }
    },
    setDiagnostics(diag: OverlayDiagnostics | null): void {
      diagnostics = diag;
      if (activeTab === 'service') {
        renderActivePanel();
      }
    },
    setVersions(versions: VersionSnapshot): void {
      versionSnapshot = normalizeVersionSnapshot(versions);
      renderVersionFooter();
      if (activeTab === 'service') {
        renderActivePanel();
      }
    },
    destroy(): void {
      if (debounceTimer !== null) {
        clearTimeout(debounceTimer);
        debounceTimer = null;
      }
      if (versionCopyTimer !== null) {
        clearTimeout(versionCopyTimer);
        versionCopyTimer = null;
      }
      backdrop.removeEventListener('click', handleBackdropClick);
      backdrop.removeEventListener('change', handleFormChange);
      doc.removeEventListener('keydown', handleKeyDown);
      backdrop.remove();
    },
  };
}
