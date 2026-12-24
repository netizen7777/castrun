import {getUiLocale, resolveBuiltinRoleLabel, t} from '../i18n/index.ts';
import {loadOfficeImages, type OfficeImageAtlas} from './assets.ts';
import {
  autoHeightForWidth,
  DEFAULT_OFFICE_HEIGHT,
  maxOfficeDrawerHeight,
  MIN_OFFICE_HEIGHT,
  OFFICE_HEIGHT_PRESETS,
  targetColsForWidth,
} from './layout.ts';
import {renderOfficeCanvas, screenToWorld, type OfficeViewState} from './renderer.ts';
import {formatAmbientActivity, OfficeSimulation, type AgentEntity, type OfficeSummary} from './state.ts';

export {autoHeightForWidth, targetColsForWidth};
import {
  WORKER_COLORS,
  type OfficeDock,
  type OfficeExternalSession,
  type OfficeRole,
  type OfficeScope,
  type OfficeTaskInput,
  type OfficeTheme,
} from './types.ts';

export type OfficeFpsMode = 'normal' | 'eco' | 'static';

export function resolveOfficeFrameIntervalMs(
  fpsMode: OfficeFpsMode,
  active: boolean,
  reducedMotion = false,
): number | null {
  if (reducedMotion || fpsMode === 'static') return null;
  if (fpsMode === 'eco') return active ? 1000 / 10 : 1000 / 2;
  return active ? 1000 / 30 : 1000 / 5;
}

export interface OfficeDrawerPrefs {
  open: boolean;
  dock: OfficeDock;
  height: number;
  heightAuto: boolean;
  scope: OfficeScope;
  showExternal: boolean;
}

export interface CreateOfficeDrawerOptions {
  open: boolean;
  dock: OfficeDock;
  height: number;
  heightAuto?: boolean;
  scope: OfficeScope;
  showExternal: boolean;
  theme: OfficeTheme;
  fpsMode?: OfficeFpsMode;
  reducedMotion?: boolean;
  onPrefsChange: (prefs: OfficeDrawerPrefs) => void;
  onSelectTask: (runId: string, taskId: string) => void;
  onCopyText?: (text: string) => void;
  onOpenFile?: (absPath: string) => void;
}

export interface OfficeDrawerUpdateOptions {
  resetAnimations?: boolean;
  externalSessions?: OfficeExternalSession[];
  origin?: string;
  currentProjectPaths?: string[];
}

export interface OfficeDrawerController {
  element: HTMLElement;
  update(tasks: OfficeTaskInput[], opts?: OfficeDrawerUpdateOptions): void;
  setTheme(theme: OfficeTheme): void;
  setFpsMode(mode: OfficeFpsMode, reducedMotion?: boolean): void;
  setPrefs(partial: Partial<OfficeDrawerPrefs>): void;
}

const MIN_HEIGHT = MIN_OFFICE_HEIGHT;
const COLLAPSE_HEIGHT = 70;
const MINI_HEIGHT = 30;
const DEFAULT_HEIGHT = DEFAULT_OFFICE_HEIGHT;
const CLICK_SLOP = 4;
const RESIZE_DEBOUNCE_MS = 100;
const HOVER_HOLD_MS = 600;
const HEIGHT_PRESETS = OFFICE_HEIGHT_PRESETS;

const FALLBACK_WORKER_COLOR = '#64748b';

function maxDrawerHeight(): number {
  return maxOfficeDrawerHeight();
}

function clampDrawerHeight(height: number): number {
  if (!Number.isFinite(height)) return DEFAULT_HEIGHT;
  return Math.max(MIN_HEIGHT, Math.min(maxDrawerHeight(), Math.round(height)));
}

function workerColor(worker: string | null): string {
  if (!worker) return FALLBACK_WORKER_COLOR;
  const key = worker.toLowerCase();
  if (WORKER_COLORS[key]) return WORKER_COLORS[key];
  for (const [name, color] of Object.entries(WORKER_COLORS)) {
    if (key.includes(name)) return color;
  }
  return FALLBACK_WORKER_COLOR;
}

function rolePersona(role: OfficeRole): {title: string; duty: string} {
  return {
    title: resolveBuiltinRoleLabel(role, null),
    duty: t(`office.role_duty.${role}`),
  };
}

function displayRoleLabel(agent: Pick<AgentEntity, 'role' | 'roleLabel'>): string {
  return resolveBuiltinRoleLabel(agent.role, agent.roleLabel);
}

function agentActivityText(agent: Pick<AgentEntity, 'ambientActivityKey' | 'ambientActivityParams'>): string | null {
  return formatAmbientActivity(agent.ambientActivityKey, agent.ambientActivityParams);
}

function isDispatcherTaskAgent(agent: AgentEntity): boolean {
  return agent.source === 'dispatcher' || Boolean(agent.taskId);
}

function summaryText(summary: OfficeSummary): string {
  const parts = [
    t('office.drawer.summary_busy', {count: summary.busy}),
    t('office.drawer.summary_queued', {count: summary.queued}),
    t('office.drawer.summary_idle', {count: summary.idle}),
  ];
  if (summary.failed > 0) parts.push(t('office.drawer.summary_failed', {count: summary.failed}));
  return parts.join(' · ');
}

function truncateText(text: string, max = 120): string {
  const clean = text.replace(/\s+/g, ' ').trim();
  if (clean.length <= max) return clean;
  return `${clean.slice(0, max - 1)}…`;
}

function externalStatusLine(session: OfficeExternalSession): string {
  if (session.activity_state === 'active') {
    const age = Math.max(0, Math.round(session.age_seconds));
    return t('office.drawer.external_active', {age});
  }
  const minutes = Math.max(1, Math.round(session.age_seconds / 60));
  return t('office.drawer.external_recent', {minutes});
}

function formatElapsed(seconds: number | null): string {
  if (seconds == null || !Number.isFinite(seconds)) return '—';
  const total = Math.max(0, Math.round(seconds));
  const minutes = Math.floor(total / 60);
  const rest = total % 60;
  if (minutes <= 0) return `${rest}s`;
  return `${minutes}m ${String(rest).padStart(2, '0')}s`;
}

function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  className?: string,
  text?: string,
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

export function createOfficeDrawer(options: CreateOfficeDrawerOptions): OfficeDrawerController {
  const sim = new OfficeSimulation();
  let open = options.open;
  let dock: OfficeDock = options.dock;
  let height = clampDrawerHeight(options.height);
  let heightAuto = options.heightAuto === true;
  let autoPresetHeight: number | undefined;
  let scope: OfficeScope = options.scope;
  let showExternal = options.showExternal;
  let theme: OfficeTheme = options.theme;
  let fpsMode: OfficeFpsMode = options.fpsMode ?? 'normal';
  let reducedMotion = Boolean(options.reducedMotion);
  let atlas: OfficeImageAtlas | null = null;
  let panX = 0;
  let hasUserPanned = false;
  let zoom = 1;
  let cssW = 1;
  let cssH = 1;
  let rafId = 0;
  let lastFrame = 0;
  let chromeSig = '';
  let disposed = false;
  let hoveredKey: string | null = null;
  let popoverAgentKey: string | null = null;
  let popoverKind: 'external' | 'idle' | null = null;
  let popoverSessionId: string | null = null;
  let hoverHoldUntil = 0;
  let resizeTimer = 0;
  let drag: {pointerId: number; startY: number; startH: number; collapsed: boolean} | null = null;

  const root = el('section', 'office-drawer');
  root.setAttribute('aria-label', t('office.drawer.aria_label'));

  const resizer = el('div', 'office-resizer');
  resizer.setAttribute('role', 'separator');
  resizer.setAttribute('aria-orientation', 'horizontal');
  resizer.setAttribute('aria-label', t('office.drawer.aria_resizer'));

  const mini = el('div', 'office-mini-bar');
  const pixel = el('span', 'office-pixel-mark');
  pixel.setAttribute('aria-hidden', 'true');
  const miniSummary = el('span', 'office-summary');
  const miniDots = el('span', 'office-dots');
  const miniSpacer = el('span', 'office-spacer');
  const miniScopeBtn = el('button', 'office-btn', t('office.drawer.btn_scope_global'));
  miniScopeBtn.type = 'button';
  const miniDockBtn = el('button', 'office-btn');
  miniDockBtn.type = 'button';
  const expandBtn = el('button', 'office-btn', t('office.drawer.btn_expand'));
  expandBtn.type = 'button';
  mini.append(pixel, miniSummary, miniDots, miniSpacer, miniScopeBtn, miniDockBtn, expandBtn);

  const stage = el('div', 'office-stage');
  const toolbar = el('div', 'office-toolbar');
  const seg = el('div', 'office-seg');
  seg.setAttribute('role', 'group');
  seg.setAttribute('aria-label', t('office.drawer.aria_scope'));
  const runBtn = el('button', 'office-btn', t('office.drawer.btn_scope_run'));
  runBtn.type = 'button';
  const globalBtn = el('button', 'office-btn', t('office.drawer.btn_scope_global'));
  globalBtn.type = 'button';
  seg.append(runBtn, globalBtn);
  const externalBtn = el('button', 'office-btn', t('office.drawer.btn_external'));
  externalBtn.type = 'button';
  externalBtn.title = t('office.drawer.btn_external_title');
  const toolSummary = el('span', 'office-summary');
  const toolDots = el('span', 'office-dots');
  const toolSpacer = el('span', 'office-spacer');
  const presetBtns = HEIGHT_PRESETS.map((preset) => {
    const btn = el('button', 'office-btn', preset.id);
    btn.type = 'button';
    btn.title = `${preset.height}px`;
    btn.dataset.height = String(preset.height);
    return btn;
  });
  const presetWrap = el('span', 'office-actions');
  presetWrap.append(...presetBtns);
  const toolDockBtn = el('button', 'office-btn');
  toolDockBtn.type = 'button';
  const collapseBtn = el('button', 'office-btn', t('office.drawer.btn_collapse'));
  collapseBtn.type = 'button';
  toolbar.append(seg, externalBtn, toolSummary, toolDots, toolSpacer, presetWrap, toolDockBtn, collapseBtn);

  const wrap = el('div', 'office-canvas-wrap');
  const canvas = document.createElement('canvas');
  canvas.setAttribute('aria-label', t('office.drawer.aria_canvas'));
  const tooltip = el('div', 'office-tooltip');
  tooltip.hidden = true;
  const popover = el('div', 'office-session-popover');
  popover.hidden = true;
  popover.setAttribute('role', 'dialog');
  popover.setAttribute('aria-label', t('office.drawer.aria_popover'));
  wrap.append(canvas, tooltip, popover);
  stage.append(toolbar, wrap);
  root.append(resizer, mini, stage);

  const ctx = canvas.getContext('2d');

  function prefs(): OfficeDrawerPrefs {
    return {open, dock, height, heightAuto, scope, showExternal};
  }

  function emit(): void {
    options.onPrefsChange(prefs());
  }

  function applyBox(): void {
    root.dataset.dock = dock;
    root.dataset.open = open ? 'true' : 'false';
    root.style.height = open ? `${height}px` : `${MINI_HEIGHT}px`;
    resizer.setAttribute('aria-valuemin', String(MIN_HEIGHT));
    resizer.setAttribute('aria-valuemax', String(maxDrawerHeight()));
    resizer.setAttribute('aria-valuenow', String(height));
  }

  function runningColors(): string[] {
    const colors: string[] = [];
    for (const agent of sim.agents.values()) {
      const status = (agent.status || '').toLowerCase();
      const running = status === 'running' || status === 'in_progress' || status === 'started' || status === 'active';
      const externalActive = agent.source === 'external' && agent.externalSession?.activity_state === 'active';
      if (!running && !externalActive) continue;
      colors.push(workerColor(agent.worker || (externalActive ? agent.externalSession?.client ?? null : null)));
      if (colors.length >= 8) break;
    }
    return colors;
  }

  function paintDots(host: HTMLElement, colors: string[], alert: boolean, hasFailed: boolean): void {
    host.classList.toggle('is-alert', alert);
    host.classList.toggle('is-failed', hasFailed);
    host.replaceChildren();
    if (colors.length === 0) {
      const pip = el('i', 'office-dot');
      pip.style.background = alert || hasFailed ? 'var(--ad-bad)' : 'var(--ad-fg-faint)';
      host.append(pip);
      return;
    }
    for (const color of colors) {
      const pip = el('i', 'office-dot');
      pip.style.background = color;
      host.append(pip);
    }
    if (hasFailed) {
      const pip = el('i', 'office-dot is-failed');
      pip.style.background = 'var(--ad-bad)';
      host.append(pip);
    }
  }

  function syncStaticChromeLabels(): void {
    root.setAttribute('aria-label', t('office.drawer.aria_label'));
    resizer.setAttribute('aria-label', t('office.drawer.aria_resizer'));
    expandBtn.textContent = t('office.drawer.btn_expand');
    seg.setAttribute('aria-label', t('office.drawer.aria_scope'));
    runBtn.textContent = t('office.drawer.btn_scope_run');
    globalBtn.textContent = t('office.drawer.btn_scope_global');
    externalBtn.textContent = t('office.drawer.btn_external');
    externalBtn.title = t('office.drawer.btn_external_title');
    collapseBtn.textContent = t('office.drawer.btn_collapse');
    canvas.setAttribute('aria-label', t('office.drawer.aria_canvas'));
    popover.setAttribute('aria-label', t('office.drawer.aria_popover'));
  }

  function paintChrome(): void {
    const locale = getUiLocale();
    const summary = sim.getSummary();
    const colors = runningColors();
    const text = summaryText(summary);
    const hasFailed = summary.failed > 0;
    const sig = [
      locale,
      text,
      colors.join(','),
      summary.hasAlert ? '1' : '0',
      hasFailed ? '1' : '0',
      open ? '1' : '0',
      dock,
      String(height),
      scope,
      showExternal ? '1' : '0',
    ].join('|');
    if (sig === chromeSig) return;
    chromeSig = sig;
    syncStaticChromeLabels();
    miniSummary.textContent = text;
    toolSummary.textContent = text;
    miniSummary.classList.toggle('has-failed', hasFailed);
    toolSummary.classList.toggle('has-failed', hasFailed);
    paintDots(miniDots, colors, summary.hasAlert, hasFailed);
    paintDots(toolDots, colors, summary.hasAlert, hasFailed);
    const globalOn = scope === 'global';
    miniScopeBtn.textContent = globalOn ? t('office.drawer.btn_scope_global') : t('office.drawer.btn_scope_run');
    miniScopeBtn.title = globalOn
      ? t('office.drawer.btn_scope_to_run_title')
      : t('office.drawer.btn_scope_to_global_title');
    miniScopeBtn.setAttribute('aria-pressed', globalOn ? 'true' : 'false');
    runBtn.setAttribute('aria-pressed', globalOn ? 'false' : 'true');
    globalBtn.setAttribute('aria-pressed', globalOn ? 'true' : 'false');
    externalBtn.setAttribute('aria-pressed', showExternal ? 'true' : 'false');
    const dockLabel = dock === 'top' ? t('office.drawer.btn_dock_bottom') : t('office.drawer.btn_dock_top');
    miniDockBtn.textContent = dockLabel;
    toolDockBtn.textContent = dockLabel;
    miniDockBtn.title = dock === 'top' ? t('office.drawer.btn_dock_bottom_title') : t('office.drawer.btn_dock_top_title');
    toolDockBtn.title = miniDockBtn.title;
    for (const btn of presetBtns) {
      btn.classList.toggle('is-active', Number(btn.dataset.height) === height);
    }
    applyBox();
  }

  function viewState(): OfficeViewState {
    const dpr = window.devicePixelRatio || 1;
    return {
      zoom,
      panX,
      panY: 0,
      theme,
      hoveredKey,
      width: cssW,
      height: cssH,
      dpr,
    };
  }

  function mapOverflows(): boolean {
    return sim.map.cols * sim.map.tileSize * zoom > cssW + 0.5;
  }

  function targetColsFor(widthCss: number, zoomLevel: number): number {
    return targetColsForWidth(widthCss, zoomLevel, sim.map.tileSize);
  }

  function syncPanAffordance(): void {
    wrap.style.cursor = mapOverflows() ? '' : 'default';
  }

  function motionActive(): boolean {
    if (hoveredKey) return true;
    if (drag) return true;
    if (sim.dragState !== null) return true;
    if (wrap.classList.contains('is-panning')) return true;
    if (performance.now() < hoverHoldUntil) return true;
    return sim.hasActiveMotion();
  }

  function clampPan(): void {
    const scaled = sim.map.cols * sim.map.tileSize * zoom;
    if (scaled <= cssW) {
      panX = 0;
      return;
    }
    panX = Math.max(cssW - scaled, Math.min(0, panX));
  }

  function layoutCanvas(): void {
    if (!open) return;
    const rootRect = root.getBoundingClientRect();
    const containerW = Math.floor(rootRect.width || wrap.getBoundingClientRect().width);
    if (heightAuto && containerW > 1) {
      const presetH = autoHeightForWidth(containerW, autoPresetHeight);
      autoPresetHeight = presetH;
      const targetH = clampDrawerHeight(presetH);
      if (targetH !== height) {
        height = targetH;
        chromeSig = '';
        applyBox();
        paintChrome();
      }
    }
    const rect = wrap.getBoundingClientRect();
    const nextW = Math.max(1, Math.floor(rect.width));
    const nextH = Math.max(1, Math.round(rect.height));
    cssW = nextW;
    cssH = nextH;
    const rows = Math.max(1, sim.map.rows);
    zoom = Math.max(1, Math.min(3, Math.floor(nextH / (rows * 16))));
    sim.setTargetCols(targetColsFor(nextW, zoom));
    if (mapOverflows() && !hasUserPanned) {
      panX = Math.round(cssW / 2 - sim.map.centerFocusCol * sim.map.tileSize * zoom);
    }
    clampPan();
    syncPanAffordance();
    const dpr = window.devicePixelRatio || 1;
    const bufW = Math.max(1, Math.floor(nextW * dpr));
    const bufH = Math.max(1, Math.floor(nextH * dpr));
    if (canvas.width !== bufW) canvas.width = bufW;
    if (canvas.height !== bufH) canvas.height = bufH;
    drawFrame();
  }

  function scheduleLayout(): void {
    if (resizeTimer) window.clearTimeout(resizeTimer);
    resizeTimer = window.setTimeout(() => {
      resizeTimer = 0;
      layoutCanvas();
    }, RESIZE_DEBOUNCE_MS);
  }

  function drawFrame(): void {
    if (!ctx || !atlas || !open) return;
    renderOfficeCanvas(ctx, sim, atlas, viewState());
  }

  function stopLoop(): void {
    if (rafId) {
      cancelAnimationFrame(rafId);
      rafId = 0;
    }
    lastFrame = 0;
  }

  function frame(now: number): void {
    if (disposed || !open || document.hidden) {
      stopLoop();
      return;
    }
    const frameMs = resolveOfficeFrameIntervalMs(fpsMode, motionActive(), reducedMotion);
    if (frameMs === null) {
      stopLoop();
      return;
    }
    rafId = requestAnimationFrame(frame);
    if (lastFrame && now - lastFrame < frameMs) return;
    const elapsed = lastFrame ? Math.min(0.3, (now - lastFrame) / 1000) : 1 / 30;
    lastFrame = now;
    let remaining = elapsed;
    while (remaining > 0) {
      const step = Math.min(0.1, remaining);
      sim.tick(step);
      remaining -= step;
    }
    paintChrome();
    drawFrame();
  }

  function startLoop(): void {
    if (disposed || rafId || !open || document.hidden) return;
    if (resolveOfficeFrameIntervalMs(fpsMode, true, reducedMotion) === null) return;
    lastFrame = 0;
    rafId = requestAnimationFrame(frame);
  }

  function setOpen(next: boolean): void {
    if (open === next) return;
    open = next;
    chromeSig = '';
    applyBox();
    if (open) {
      hasUserPanned = false;
      startLoop();
      requestAnimationFrame(layoutCanvas);
    } else {
      stopLoop();
      hideTooltip();
      closePopover();
    }
  }

  function hideTooltip(): void {
    tooltip.hidden = true;
    tooltip.replaceChildren();
  }

  function placeNearPointer(node: HTMLElement, clientX: number, clientY: number, gap: number): void {
    const rect = wrap.getBoundingClientRect();
    const tipW = node.offsetWidth || 220;
    const tipH = node.offsetHeight || 72;
    let left = clientX - rect.left + gap;
    let top = clientY - rect.top + gap;
    if (left + tipW > rect.width - 4) left = Math.max(4, clientX - rect.left - tipW - 8);
    if (top + tipH > rect.height - 4) top = Math.max(4, clientY - rect.top - tipH - 8);
    node.style.left = `${Math.round(left)}px`;
    node.style.top = `${Math.round(top)}px`;
  }

  function showAgentTooltip(agent: AgentEntity, clientX: number, clientY: number): void {
    tooltip.replaceChildren();
    const roleText = displayRoleLabel(agent);
    const activityText = agentActivityText(agent);
    if (agent.source === 'external' && agent.externalSession) {
      const session = agent.externalSession;
      tooltip.append(
        el('div', 'office-tooltip-title', `[${session.client_label}] ${roleText}`),
        el('div', 'office-tooltip-line', session.project_label || '—'),
        el('div', 'office-tooltip-line', session.title || '—'),
        el('div', 'office-tooltip-line', externalStatusLine(session)),
      );
    } else if (isDispatcherTaskAgent(agent)) {
      const title = el(
        'div',
        'office-tooltip-title',
        agent.isCurrentRun ? roleText : t('office.drawer.other_run_prefix', {role: roleText}),
      );
      const idLine = el('div', 'office-tooltip-line', agent.taskId || '—');
      const who = el('div', 'office-tooltip-line', `${agent.worker || '—'} · ${agent.model || '—'}`);
      const project = el('div', 'office-tooltip-line', agent.projectLabel || agent.runName || '—');
      const elapsed = el(
        'div',
        'office-tooltip-line',
        t('office.drawer.tooltip_elapsed', {elapsed: formatElapsed(agent.elapsedSeconds)}),
      );
      const step = el('div', 'office-tooltip-line', agent.latestTitle || activityText || '—');
      tooltip.append(title, idLine, who, project, elapsed, step);
    } else {
      const persona = rolePersona(agent.role);
      tooltip.append(
        el('div', 'office-tooltip-title', persona.title || roleText),
        el('div', 'office-tooltip-line', persona.duty || roleText || '—'),
        el('div', 'office-tooltip-line', activityText || t('office.drawer.resting')),
      );
    }
    tooltip.hidden = false;
    placeNearPointer(tooltip, clientX, clientY, 12);
  }

  function closePopover(): void {
    popoverAgentKey = null;
    popoverKind = null;
    popoverSessionId = null;
    popover.hidden = true;
    popover.replaceChildren();
  }

  function popoverCloseButton(): HTMLButtonElement {
    const closeBtn = el('button', 'office-popover-close', '×');
    closeBtn.type = 'button';
    closeBtn.setAttribute('aria-label', t('common.close'));
    closeBtn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      closePopover();
    });
    return closeBtn;
  }

  function openExternalPopover(agent: AgentEntity, clientX: number, clientY: number): void {
    const session = agent.externalSession;
    if (!session) {
      closePopover();
      return;
    }
    popoverAgentKey = agent.key;
    popoverKind = 'external';
    popoverSessionId = session.session_id;
    popover.replaceChildren();
    const head = el('div', 'office-popover-head');
    const badge = el('span', 'office-client-badge', session.client_label || session.client);
    badge.dataset.client = session.client;
    head.append(badge, el('span', 'office-popover-role', displayRoleLabel(agent)), popoverCloseButton());
    const path = el('div', 'office-popover-path', session.project_path || session.project_label || '—');
    const title = el('div', 'office-popover-title', session.title || '—');
    const list = el('ul', 'office-popover-messages');
    const messages = session.recent_messages.slice(-5);
    if (messages.length === 0) {
      list.append(el('li', 'office-popover-msg', t('office.drawer.empty_messages')));
    } else {
      for (const message of messages) {
        const item = el('li', 'office-popover-msg');
        item.append(
          el('span', 'office-popover-msg-role', message.role || message.kind || '—'),
          el('span', 'office-popover-msg-text', truncateText(message.summary || '')),
        );
        list.append(item);
      }
    }
    const actions = el('div', 'office-popover-actions');
    const copyBtn = el('button', 'office-btn', t('office.drawer.btn_copy_session'));
    copyBtn.type = 'button';
    copyBtn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      options.onCopyText?.(session.session_id);
    });
    const openBtn = el('button', 'office-btn', t('office.drawer.btn_open_log'));
    openBtn.type = 'button';
    openBtn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      if (session.source_path) options.onOpenFile?.(session.source_path);
    });
    actions.append(copyBtn, openBtn);
    popover.append(head, path, title, list, actions);
    popover.hidden = false;
    placeNearPointer(popover, clientX, clientY, 12);
    hideTooltip();
  }

  function openIdlePopover(agent: AgentEntity, clientX: number, clientY: number): void {
    const persona = rolePersona(agent.role);
    const activityText = agentActivityText(agent);
    popoverAgentKey = agent.key;
    popoverKind = 'idle';
    popoverSessionId = null;
    popover.replaceChildren();
    const head = el('div', 'office-popover-head');
    head.append(
      el('span', 'office-popover-role', persona.title || displayRoleLabel(agent)),
      popoverCloseButton(),
    );
    popover.append(
      head,
      el('div', 'office-popover-persona', persona.duty || t('office.drawer.resting')),
      el('div', 'office-popover-activity', activityText || t('office.drawer.resting')),
    );
    popover.hidden = false;
    placeNearPointer(popover, clientX, clientY, 12);
    hideTooltip();
  }

  function hitAt(clientX: number, clientY: number) {
    const rect = canvas.getBoundingClientRect();
    const world = screenToWorld(
      clientX - rect.left,
      clientY - rect.top,
      cssW,
      cssH,
      sim.map,
      viewState(),
    );
    return sim.hitTestDetailed(world.x, world.y);
  }

  function setHoveredKey(next: string | null): void {
    if (hoveredKey === next) return;
    hoveredKey = next;
    hoverHoldUntil = performance.now() + HOVER_HOLD_MS;
    drawFrame();
  }

  function clientToWorld(clientX: number, clientY: number): {x: number; y: number} {
    const rect = canvas.getBoundingClientRect();
    return screenToWorld(
      clientX - rect.left,
      clientY - rect.top,
      cssW,
      cssH,
      sim.map,
      viewState(),
    );
  }

  function onCanvasPointerDown(ev: PointerEvent): void {
    if (ev.button !== 0) return;
    if ((ev.target as HTMLElement | null)?.closest('.office-session-popover')) return;
    const downHit = hitAt(ev.clientX, ev.clientY);
    const dragAgentKey = downHit?.kind === 'agent' ? downHit.agent.key : null;
    const canPan = !dragAgentKey && mapOverflows();
    wrap.setPointerCapture(ev.pointerId);
    if (canPan) wrap.classList.add('is-panning');
    const startX = ev.clientX;
    const startY = ev.clientY;
    const originPan = panX;
    let moved = 0;
    let agentDragging = false;

    const move = (e: PointerEvent): void => {
      if (e.pointerId !== ev.pointerId) return;
      const dx = e.clientX - startX;
      const dy = e.clientY - startY;
      moved = Math.max(moved, Math.hypot(dx, dy));
      if (dragAgentKey) {
        if (!agentDragging && moved >= CLICK_SLOP) {
          const w = clientToWorld(e.clientX, e.clientY);
          if (sim.startDragAgent(dragAgentKey, w.x, w.y)) {
            agentDragging = true;
            wrap.style.cursor = 'grabbing';
            closePopover();
            hideTooltip();
            setHoveredKey(null);
          }
        }
        if (agentDragging) {
          const w = clientToWorld(e.clientX, e.clientY);
          sim.updateDragAgent(w.x, w.y);
          drawFrame();
        }
        return;
      }
      if (!canPan) return;
      if (Math.hypot(dx, dy) >= CLICK_SLOP) hasUserPanned = true;
      panX = originPan + dx;
      clampPan();
      setHoveredKey(null);
      drawFrame();
      hideTooltip();
    };
    const up = (e: PointerEvent): void => {
      if (e.pointerId !== ev.pointerId) return;
      wrap.removeEventListener('pointermove', move);
      wrap.removeEventListener('pointerup', up);
      wrap.removeEventListener('pointercancel', up);
      wrap.classList.remove('is-panning');
      if (agentDragging) {
        if (e.type === 'pointercancel') {
          sim.cancelDragAgent();
        } else {
          const w = clientToWorld(e.clientX, e.clientY);
          sim.dropDragAgent(w.x, w.y);
        }
        syncPanAffordance();
        drawFrame();
        return;
      }
      if (moved < CLICK_SLOP) {
        const hit = hitAt(e.clientX, e.clientY);
        if (!hit) closePopover();
        else if (hit.kind === 'pet') sim.pokePet(hit.petId);
        else if (hit.kind === 'desk_prop') {
          sim.interactDeskProp(hit.itemId, viewState().theme);
        } else if (hit.agent.source === 'external') openExternalPopover(hit.agent, e.clientX, e.clientY);
        else if (isDispatcherTaskAgent(hit.agent)) {
          closePopover();
          options.onSelectTask(hit.agent.runId, hit.agent.taskId);
        } else if (hit.agent.source === 'idle') openIdlePopover(hit.agent, e.clientX, e.clientY);
        else closePopover();
        drawFrame();
      }
    };
    wrap.addEventListener('pointermove', move);
    wrap.addEventListener('pointerup', up);
    wrap.addEventListener('pointercancel', up);
  }

  function onCanvasPointerMove(ev: PointerEvent): void {
    if (wrap.classList.contains('is-panning') || sim.dragState !== null) return;
    if ((ev.target as HTMLElement | null)?.closest('.office-session-popover')) {
      setHoveredKey(null);
      hideTooltip();
      return;
    }
    const hit = hitAt(ev.clientX, ev.clientY);
    if (!hit || hit.kind === 'pet') {
      setHoveredKey(null);
      hideTooltip();
      syncPanAffordance();
      return;
    }
    if (hit.kind === 'desk_prop') {
      setHoveredKey(null);
      hideTooltip();
      wrap.style.cursor = 'pointer';
      return;
    }
    wrap.style.cursor = 'grab';
    setHoveredKey(hit.agent.key);
    showAgentTooltip(hit.agent, ev.clientX, ev.clientY);
  }

  function onCanvasPointerLeave(): void {
    setHoveredKey(null);
    hideTooltip();
  }

  function onWheel(ev: WheelEvent): void {
    if ((ev.target as HTMLElement | null)?.closest('.office-session-popover')) return;
    if (!mapOverflows()) return;
    ev.preventDefault();
    hasUserPanned = true;
    const delta = Math.abs(ev.deltaX) > Math.abs(ev.deltaY) ? ev.deltaX : ev.deltaY;
    panX -= delta;
    clampPan();
    drawFrame();
  }

  function onResizeDown(ev: PointerEvent): void {
    if (ev.button !== 0 || !open) return;
    ev.preventDefault();
    resizer.setPointerCapture(ev.pointerId);
    resizer.classList.add('is-active');
    drag = {pointerId: ev.pointerId, startY: ev.clientY, startH: height, collapsed: false};
  }

  function onResizeMove(ev: PointerEvent): void {
    if (!drag || ev.pointerId !== drag.pointerId) return;
    const dy = ev.clientY - drag.startY;
    const raw = drag.startH + (dock === 'top' ? dy : -dy);
    if (raw < COLLAPSE_HEIGHT) {
      drag.collapsed = true;
      setOpen(false);
      paintChrome();
      return;
    }
    drag.collapsed = false;
    if (!open) setOpen(true);
    height = Math.round(Math.min(maxDrawerHeight(), raw));
    chromeSig = '';
    applyBox();
    paintChrome();
  }

  function onResizeUp(ev: PointerEvent): void {
    if (!drag || ev.pointerId !== drag.pointerId) return;
    const collapsed = drag.collapsed;
    const startH = drag.startH;
    const raw = startH + (dock === 'top' ? ev.clientY - drag.startY : drag.startY - ev.clientY);
    drag = null;
    resizer.classList.remove('is-active');
    if (collapsed || raw < COLLAPSE_HEIGHT) {
      height = clampDrawerHeight(startH);
      setOpen(false);
    } else {
      height = clampDrawerHeight(raw);
      heightAuto = false;
      autoPresetHeight = undefined;
      if (!open) setOpen(true);
    }
    chromeSig = '';
    paintChrome();
    if (open) requestAnimationFrame(layoutCanvas);
    emit();
  }

  resizer.addEventListener('dblclick', () => {
    heightAuto = true;
    autoPresetHeight = undefined;
    const w = Math.floor(root.getBoundingClientRect().width || cssW);
    if (w > 1) {
      const presetH = autoHeightForWidth(w);
      autoPresetHeight = presetH;
      height = clampDrawerHeight(presetH);
    }
    chromeSig = '';
    paintChrome();
    if (open) requestAnimationFrame(layoutCanvas);
    emit();
  });

  miniScopeBtn.addEventListener('click', () => {
    scope = scope === 'global' ? 'run' : 'global';
    chromeSig = '';
    paintChrome();
    emit();
  });
  runBtn.addEventListener('click', () => {
    if (scope === 'run') return;
    scope = 'run';
    chromeSig = '';
    paintChrome();
    emit();
  });
  globalBtn.addEventListener('click', () => {
    if (scope === 'global') return;
    scope = 'global';
    chromeSig = '';
    paintChrome();
    emit();
  });
  externalBtn.addEventListener('click', () => {
    showExternal = !showExternal;
    if (!showExternal) {
      sim.syncExternalSessions([]);
      closePopover();
    }
    chromeSig = '';
    paintChrome();
    drawFrame();
    emit();
  });
  const toggleDock = (): void => {
    dock = dock === 'top' ? 'bottom' : 'top';
    chromeSig = '';
    paintChrome();
    emit();
  };
  miniDockBtn.addEventListener('click', toggleDock);
  toolDockBtn.addEventListener('click', toggleDock);
  expandBtn.addEventListener('click', () => {
    setOpen(true);
    paintChrome();
    emit();
  });
  collapseBtn.addEventListener('click', () => {
    setOpen(false);
    paintChrome();
    emit();
  });
  for (const btn of presetBtns) {
    btn.addEventListener('click', () => {
      height = clampDrawerHeight(Number(btn.dataset.height));
      heightAuto = false;
      autoPresetHeight = undefined;
      hasUserPanned = false;
      chromeSig = '';
      paintChrome();
      requestAnimationFrame(layoutCanvas);
      emit();
    });
  }

  wrap.addEventListener('pointerdown', onCanvasPointerDown);
  wrap.addEventListener('pointermove', onCanvasPointerMove);
  wrap.addEventListener('pointerleave', onCanvasPointerLeave);
  wrap.addEventListener('wheel', onWheel, {passive: false});
  resizer.addEventListener('pointerdown', onResizeDown);
  resizer.addEventListener('pointermove', onResizeMove);
  resizer.addEventListener('pointerup', onResizeUp);
  resizer.addEventListener('pointercancel', onResizeUp);

  const onVisibility = (): void => {
    if (document.hidden || !open) stopLoop();
    else startLoop();
  };
  document.addEventListener('visibilitychange', onVisibility);
  const onKeyDown = (ev: KeyboardEvent): void => {
    if (ev.key !== 'Escape' || popover.hidden) return;
    closePopover();
  };
  document.addEventListener('keydown', onKeyDown);

  let resizeObserver: ResizeObserver | null = null;
  if (typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(() => scheduleLayout());
    resizeObserver.observe(wrap);
  } else {
    window.addEventListener('resize', scheduleLayout);
  }

  void loadOfficeImages().then((loaded) => {
    if (disposed) return;
    atlas = loaded;
    layoutCanvas();
    drawFrame();
  });

  applyBox();
  paintChrome();
  if (open) startLoop();

  return {
    element: root,
    update(tasks, opts) {
      const prevCols = sim.map.cols;
      const prevRows = sim.map.rows;
      sim.syncTasks(tasks, {
        resetAnimations: Boolean(opts?.resetAnimations),
        externalSessions: opts?.externalSessions,
        scope,
        origin: opts?.origin,
        currentProjectPaths: opts?.currentProjectPaths,
      });
      if (popoverAgentKey) {
        const agent = sim.agents.get(popoverAgentKey);
        const sessionMismatch = popoverKind === 'external' && agent?.externalSession?.session_id !== popoverSessionId;
        if (!agent || agent.source !== popoverKind || sessionMismatch) closePopover();
      }
      chromeSig = '';
      paintChrome();
      if (sim.map.cols !== prevCols || sim.map.rows !== prevRows) {
        clampPan();
        syncPanAffordance();
      }
      if (open) drawFrame();
      if (open && !document.hidden) startLoop();
    },
    setTheme(next) {
      if (theme === next) return;
      theme = next;
      drawFrame();
    },
    setFpsMode(mode, nextReducedMotion) {
      fpsMode = mode;
      if (typeof nextReducedMotion === 'boolean') {
        reducedMotion = nextReducedMotion;
      }
      if (resolveOfficeFrameIntervalMs(fpsMode, true, reducedMotion) === null) {
        stopLoop();
        if (open) drawFrame();
      } else if (open && !document.hidden) {
        startLoop();
      }
    },
    setPrefs(partial) {
      if (!partial) return;
      let layoutNeeded = false;
      if (partial.dock === 'top' || partial.dock === 'bottom') {
        dock = partial.dock;
      }
      if (typeof partial.heightAuto === 'boolean') {
        if (heightAuto !== partial.heightAuto) {
          heightAuto = partial.heightAuto;
          autoPresetHeight = undefined;
          layoutNeeded = true;
        }
      }
      if (typeof partial.height === 'number') {
        const clamped = clampDrawerHeight(partial.height);
        if (height !== clamped) {
          height = clamped;
          layoutNeeded = true;
        }
      }
      if (partial.scope === 'run' || partial.scope === 'global') {
        scope = partial.scope;
      }
      if (typeof partial.showExternal === 'boolean') {
        showExternal = partial.showExternal;
        if (!showExternal) {
          sim.syncExternalSessions([]);
          closePopover();
        }
      }
      if (typeof partial.open === 'boolean') {
        setOpen(partial.open);
      }
      chromeSig = '';
      applyBox();
      paintChrome();
      if (open) {
        if (layoutNeeded) {
          requestAnimationFrame(layoutCanvas);
        } else {
          drawFrame();
        }
      }
    },
  };
}
