/**
 * Pure state machine, hover/confirm-lock controller, and anchor placement logic
 * for the CastRun topbar capsule overlay. Zero third-party or hard DOM dependencies.
 */

export const WORKER_COLORS = Object.freeze({
  antigravity: '#3b82f6',
  cursor: '#a855f7',
  codebuddy: '#22c55e',
  'gemini-cli': '#f97316',
});

export const VALID_SLOTS = Object.freeze([
  'active_count',
  'progress',
  'elapsed',
  'alert',
]);

export const CAPSULE_MESSAGES = Object.freeze({
  'zh-CN': Object.freeze({
    status_coding: '敲代码',
    status_queued: '排队',
    status_needs_input: '待回复',
    status_failed: '失败',
    status_idle: '摸鱼',
    active_count: '{count} 运行中',
    paused_short: '⏸ 暂停',
    paused_chip: '⏸ 已暂停',
    paused_label: '⏸ 写入已暂停',
    needs_input_short: '❓ {count} 待回复',
    failed_short: '⚠ {count} 失败',
    idle: '空闲',
    tooltip_paused: 'CastRun · 写入已暂停',
    tooltip_needs_input: 'CastRun · {count} 待回复',
    tooltip_failed: 'CastRun · {count} 失败',
    tooltip_idle: 'CastRun · 空闲',
    tooltip_label: 'CastRun · {label}',
    needs_input_section: '需要你拍板',
    reply_in_panel: '去回复 ↗',
    aria_capsule: 'CastRun 监控',
    aria_popover: 'CastRun 监控浮层',
    origin_title: '来源: {origin}',
    refresh_status: '刷新状态',
    resume_writes: '恢复写入',
    pause_writes: '暂停写入',
    open_settings: '打开设置',
    open_panel: '打开完整面板 ↗',
    no_recent_runs: '暂无最近运行记录',
    unnamed_run: '未命名运行',
    copy_handoff: '复制交接',
    copied: '已复制',
    cancel: '取消',
    confirm_kill: '确认终止?',
    kill_run: '终止 Run',
    task_fallback: '任务 {index}',
    agent_fallback: 'Agent {index}',
    role_scout: '代码摸底员',
    role_planner: '技术架构师',
    role_builder: '一线搬砖侠',
    role_qa: '找茬测开',
    role_chief: '救火大队长',
    role_reviewer: '终审主程',
    current_workspace: '当前',
    reply_placeholder: '输入自定义回复，回车发送（误关自动保留草稿）…',
    reply_send: '发送',
    reply_sending: '发送中…',
    reply_detail: '详情 ↗',
    reply_expand: '展开',
    reply_sent_ok: '已发送回复',
    reply_sent_err: '发送失败：{error}',
    open_diff: 'Diff',
    full_panel: '完整面板 ↗',
    just_completed_short: '✓ {completed}/{total}',
    just_completed_bubble: '刚完成 {name} ({completed}/{total}) · 点击查看或复制交接',
    idle_gitcat_hint: '空闲待命中 · 点一下摸摸猫',
    pet_thanks: '被摸得很开心 ♥',
    recommended_tag: '（推荐）',
    stage_more_active: '+{count} 活跃',
    stage_more_queued: '+{count} 排队',
    stage_more_done: '✓{count} 已完',
    coffee_brewing: '现磨咖啡冲泡中 ☕',
    slacker_startled: '{name} 吓了一跳，火速切回终端假装干活！',
    idle_office_hint: '办公室空闲中 · 可摸猫或点咖啡机',
    desk_lamp_on: '台灯已打开 💡',
    desk_lamp_off: '台灯已关闭',
    desk_duck_quack: '小黄鸭调试法：嘎嘎！',
    desk_lucky_cat_wave: '招财猫挥手保佑零 Bug',
    desk_prop_hint: '桌面小摆件 · 点一下互动',
    hover_footer_active: '点击展开小办公室与详情 · 双击打开完整面板',
    hover_footer_needs_input: '点击内联回复 · 双击打开完整面板',
    hover_footer_just_completed: '点击查看详情或复制交接 · 双击打开完整面板',
    hover_footer_alert: '点击查看异常并处理 · 双击打开完整面板',
    hover_footer_idle: '点击展开小办公室 · 双击打开完整面板',
    hover_more_needs_input: '还有 {count} 条待回复',
    hover_extra_runs: '+{count} Run',
    hover_just_completed_summary: '已完成 {completed}/{total} 项任务',
    hover_alert_failed_summary: '{count} 项任务执行失败，请及时处理',
    hover_alert_paused_summary: '全局写入已暂停，新写入操作将被拦截',
  }),
  en: Object.freeze({
    status_coding: 'Coding',
    status_queued: 'Queued',
    status_needs_input: 'Needs you',
    status_failed: 'Failed',
    status_idle: 'Idle',
    active_count: '{count} running',
    paused_short: '⏸ Paused',
    paused_chip: '⏸ Paused',
    paused_label: '⏸ Writes paused',
    needs_input_short: '❓ {count} needs you',
    failed_short: '⚠ {count} failed',
    idle: 'Idle',
    tooltip_paused: 'CastRun · Writes paused',
    tooltip_needs_input: 'CastRun · {count} needs you',
    tooltip_failed: 'CastRun · {count} failed',
    tooltip_idle: 'CastRun · Idle',
    tooltip_label: 'CastRun · {label}',
    needs_input_section: 'Needs you',
    reply_in_panel: 'Reply ↗',
    aria_capsule: 'CastRun Monitor',
    aria_popover: 'CastRun Monitor Popover',
    origin_title: 'Origin: {origin}',
    refresh_status: 'Refresh status',
    resume_writes: 'Resume writes',
    pause_writes: 'Pause writes',
    open_settings: 'Open settings',
    open_panel: 'Open Monitor ↗',
    no_recent_runs: 'No recent runs',
    unnamed_run: 'Unnamed Run',
    copy_handoff: 'Copy handoff',
    copied: 'Copied',
    cancel: 'Cancel',
    confirm_kill: 'Confirm kill?',
    kill_run: 'Kill Run',
    task_fallback: 'Task {index}',
    agent_fallback: 'Agent {index}',
    role_scout: 'Scout',
    role_planner: 'Architect',
    role_builder: 'Builder',
    role_qa: 'QA',
    role_chief: 'Chief',
    role_reviewer: 'Reviewer',
    current_workspace: 'Current',
    reply_placeholder: 'Type custom reply, Enter to send (draft saved)…',
    reply_send: 'Send',
    reply_sending: 'Sending…',
    reply_detail: 'Details ↗',
    reply_expand: 'Expand',
    reply_sent_ok: 'Reply sent',
    reply_sent_err: 'Failed: {error}',
    open_diff: 'Diff',
    full_panel: 'Full Panel ↗',
    just_completed_short: '✓ {completed}/{total}',
    just_completed_bubble: 'Finished {name} ({completed}/{total}) · Click to inspect or copy handoff',
    idle_gitcat_hint: 'Idle · Click to pet gitcat',
    pet_thanks: 'Purring happily ♥',
    recommended_tag: ' (Recommended)',
    stage_more_active: '+{count} active',
    stage_more_queued: '+{count} queued',
    stage_more_done: '✓{count} done',
    coffee_brewing: 'Brewing fresh coffee ☕',
    slacker_startled: '{name} jumped and pretended to code!',
    idle_office_hint: 'Office idle · Pet gitcat or tap coffee machine',
    desk_lamp_on: 'Desk lamp switched on',
    desk_lamp_off: 'Desk lamp switched off',
    desk_duck_quack: 'Rubber duck debug: Quack!',
    desk_lucky_cat_wave: 'Lucky cat waves for zero bugs',
    desk_prop_hint: 'Desk prop · Click to interact',
    hover_footer_active: 'Click for mini-office & details · Double-click for panel',
    hover_footer_needs_input: 'Click to reply inline · Double-click for panel',
    hover_footer_just_completed: 'Click to inspect or copy handoff · Double-click for panel',
    hover_footer_alert: 'Click to inspect & resolve · Double-click for panel',
    hover_footer_idle: 'Click to open mini-office · Double-click for panel',
    hover_more_needs_input: '+{count} more awaiting reply',
    hover_extra_runs: '+{count} Run',
    hover_just_completed_summary: 'Completed {completed}/{total} tasks',
    hover_alert_failed_summary: '{count} task(s) failed, needs attention',
    hover_alert_paused_summary: 'Writes are paused; new write operations are blocked',
  }),
});

export const BUILTIN_ROLE_ALIASES = Object.freeze({
  scout: Object.freeze(['代码摸底员', '摸底员', 'scout', 'codebase scout']),
  planner: Object.freeze(['技术架构师', '架构师', 'architect', 'planner']),
  builder: Object.freeze(['一线搬砖侠', '搬砖侠', 'builder']),
  qa: Object.freeze(['找茬测开', '测开', 'qa', 'qa engineer']),
  chief: Object.freeze(['救火大队长', '大队长', 'chief', 'chief engineer']),
  reviewer: Object.freeze(['终审主程', '主程', 'reviewer', 'code reviewer']),
});

export const DEFAULT_CAPSULE_CONFIG = Object.freeze({
  enabled: true,
  language: 'auto',
  idle_mode: 'icon',
  slots: ['active_count', 'progress', 'elapsed', 'alert'],
  position: 'auto',
  click_target: 'auto',
  hide_ide_statusbar_when_mounted: false,
  hover: Object.freeze({
    enabled: true,
    show_mini_office: true,
    show_quick_actions: true,
    recent_runs_limit: 3,
  }),
  fps_mode: 'normal',
  reduced_motion: 'system',
});

export function normalizeOverlayLocale(raw) {
  if (typeof raw !== 'string') {
    return null;
  }
  const cleaned = raw.trim().toLowerCase().replace(/_/g, '-');
  if (!cleaned) {
    return null;
  }
  if (cleaned.startsWith('zh')) {
    return 'zh-CN';
  }
  if (cleaned.startsWith('en')) {
    return 'en';
  }
  return null;
}

export function resolveOverlayLocale(configLang, hostLang) {
  const rawCfg = typeof configLang === 'string' ? configLang.trim() : '';
  if (rawCfg && rawCfg.toLowerCase() !== 'auto') {
    const explicit = normalizeOverlayLocale(rawCfg);
    if (explicit) {
      return explicit;
    }
  }
  const candidate =
    typeof hostLang === 'string' && hostLang.trim()
      ? hostLang
      : globalThis.navigator?.languages?.[0] || globalThis.navigator?.language || '';
  return normalizeOverlayLocale(candidate) === 'zh-CN' ? 'zh-CN' : 'en';
}

export function tCapsule(locale, key, params = {}) {
  const resolved = normalizeOverlayLocale(locale) === 'zh-CN' ? 'zh-CN' : 'en';
  const dict = CAPSULE_MESSAGES[resolved] || CAPSULE_MESSAGES.en;
  const template = Object.prototype.hasOwnProperty.call(dict, key)
    ? dict[key]
    : Object.prototype.hasOwnProperty.call(CAPSULE_MESSAGES.en, key)
      ? CAPSULE_MESSAGES.en[key]
      : key;
  const safeParams = params && typeof params === 'object' ? params : {};
  return String(template).replace(/\{(\w+)\}/g, (match, name) =>
    Object.prototype.hasOwnProperty.call(safeParams, name) ? String(safeParams[name]) : match
  );
}

export function normalizeRoleKey(role) {
  const raw = typeof role === 'string' ? role.trim().toLowerCase() : '';
  if (!raw) {
    return 'builder';
  }
  if (Object.prototype.hasOwnProperty.call(BUILTIN_ROLE_ALIASES, raw)) {
    return raw;
  }
  for (const [key, aliases] of Object.entries(BUILTIN_ROLE_ALIASES)) {
    if (aliases.includes(raw)) {
      return key;
    }
  }
  if (raw.includes('scout') || raw.includes('\u6478\u5e95')) return 'scout';
  if (raw.includes('plan') || raw.includes('arch') || raw.includes('\u67b6\u6784')) return 'planner';
  if (raw.includes('qa') || raw.includes('test') || raw.includes('\u6d4b\u5f00')) return 'qa';
  if (raw.includes('chief') || raw.includes('\u6551\u706b') || raw.includes('\u5927\u961f\u957f')) return 'chief';
  if (raw.includes('review') || raw.includes('\u7ec8\u5ba1') || raw.includes('\u4e3b\u7a0b')) return 'reviewer';
  return 'builder';
}

export function computeFailureSignature(snapshot) {
  const snap = snapshot && typeof snapshot === 'object' ? snapshot : null;
  if (!snap) {
    return '';
  }
  const failedStatuses = new Set(['failed', 'verify_failed', 'error']);
  const rawRuns = Array.isArray(snap.runs) ? snap.runs : [];
  const parts = [];
  for (const r of rawRuns) {
    if (!r || typeof r !== 'object') continue;
    const status = String(r.status || '').trim().toLowerCase();
    const fc = Number.isFinite(Number(r.failed_count)) ? Math.max(0, Math.trunc(Number(r.failed_count))) : 0;
    if (failedStatuses.has(status) || fc > 0) {
      const runId = String(r.run_id || '').trim();
      const updatedAt = String(r.updated_at || '').trim();
      parts.push(`${runId}|${status}|${fc}|${updatedAt}`);
    }
  }
  if (parts.length > 0) {
    parts.sort();
    return parts.join(';');
  }
  const failedTasks = Number.isFinite(Number(snap.failed_tasks))
    ? Math.max(0, Math.trunc(Number(snap.failed_tasks)))
    : 0;
  if (failedTasks > 0 || Boolean(snap.has_unread_failure)) {
    const updatedAt = String(snap.updated_at || '').trim();
    return `global|failed|${failedTasks}|${updatedAt}`;
  }
  return '';
}

export function resolveOverlayRoleLabel(role, rawLabel, locale = 'zh-CN') {
  const rawRole = typeof role === 'string' ? role.trim() : '';
  const normRole = rawRole.toLowerCase();
  const trimmedLabel = typeof rawLabel === 'string' ? rawLabel.trim() : '';
  if (Object.prototype.hasOwnProperty.call(BUILTIN_ROLE_ALIASES, normRole)) {
    const aliases = BUILTIN_ROLE_ALIASES[normRole];
    if (!trimmedLabel || aliases.includes(trimmedLabel.toLowerCase())) {
      return tCapsule(locale, `role_${normRole}`);
    }
    return trimmedLabel;
  }
  return trimmedLabel || rawRole;
}

export const USAGE_MONITOR_SELECTOR = '#usage-monitor-capsule-root';
export const PEER_CAPSULE_SELECTORS = Object.freeze([
  '#ag-usage-monitor-capsule',
  '.wm-capsule-host',
  '[data-ag-overlay-host="1"]',
  '#usage-monitor-capsule-root',
]);
export const TITLEBAR_SELECTORS = Object.freeze([
  '.monaco-workbench .part.titlebar > .titlebar-container > .titlebar-right',
  '.part.titlebar .titlebar-right',
  '.titlebar-right',
  '[class*="@container/titlebar"]',
  '.part.titlebar .window-controls-container',
  '.window-controls-container',
]);

export function formatElapsed(seconds) {
  const numeric = Number(seconds);
  if (!Number.isFinite(numeric) || numeric <= 0) {
    return '0s';
  }
  const total = Math.floor(numeric);
  if (total < 60) {
    return `${total}s`;
  }
  if (total < 3600) {
    const mins = Math.floor(total / 60);
    const secs = total % 60;
    return `${mins}m${String(secs).padStart(2, '0')}s`;
  }
  const hours = Math.floor(total / 3600);
  const mins = Math.floor((total % 3600) / 60);
  return `${hours}h${String(mins).padStart(2, '0')}m`;
}

export function resolveWorkerColor(worker) {
  const raw = String(worker || '').trim().toLowerCase();
  if (!raw) {
    return '#64748b';
  }
  if (Object.prototype.hasOwnProperty.call(WORKER_COLORS, raw)) {
    return WORKER_COLORS[raw];
  }
  const normalized = raw.replace(/_/g, '-');
  if (Object.prototype.hasOwnProperty.call(WORKER_COLORS, normalized)) {
    return WORKER_COLORS[normalized];
  }
  if (normalized.includes('antigravity')) return WORKER_COLORS.antigravity;
  if (normalized.includes('cursor')) return WORKER_COLORS.cursor;
  if (normalized.includes('codebuddy')) return WORKER_COLORS.codebuddy;
  if (normalized.includes('gemini')) return WORKER_COLORS['gemini-cli'];
  return '#64748b';
}

export function mapTaskStatusBubble(status, locale = 'zh-CN') {
  const resolvedLocale = normalizeOverlayLocale(locale) === 'en' ? 'en' : 'zh-CN';
  const st = String(status || '').trim().toLowerCase();
  if (st === 'needs_input') {
    return { statusKey: 'needs_input', statusBubble: tCapsule(resolvedLocale, 'status_needs_input') };
  }
  if (st === 'running') {
    return { statusKey: 'running', statusBubble: tCapsule(resolvedLocale, 'status_coding') };
  }
  if (st === 'queued' || st === 'pending') {
    return { statusKey: 'queued', statusBubble: tCapsule(resolvedLocale, 'status_queued') };
  }
  if (st === 'failed' || st === 'verify_failed' || st === 'error') {
    return { statusKey: 'failed', statusBubble: tCapsule(resolvedLocale, 'status_failed') };
  }
  return { statusKey: 'idle', statusBubble: tCapsule(resolvedLocale, 'status_idle') };
}

export function computeCapsuleViewModel(snapshot, config, options = {}) {
  const snap = snapshot && typeof snapshot === 'object' ? snapshot : {};
  const rawCfg = config && typeof config === 'object' ? config : null;
  const opts =
    typeof options === 'string'
      ? { hostLang: options }
      : options && typeof options === 'object'
        ? options
        : {};
  const capsuleRaw =
    rawCfg && rawCfg.capsule && typeof rawCfg.capsule === 'object'
      ? rawCfg.capsule
      : rawCfg || (snap.capsule_config && typeof snap.capsule_config === 'object' ? snap.capsule_config : {});
  const hoverRaw =
    capsuleRaw && capsuleRaw.hover && typeof capsuleRaw.hover === 'object'
      ? capsuleRaw.hover
      : {};

  const rawLanguage =
    rawCfg?.appearance?.language ??
    rawCfg?.language ??
    capsuleRaw?.language ??
    snap.language ??
    'auto';
  const rawLangStr = typeof rawLanguage === 'string' ? rawLanguage.trim() : '';
  const language =
    rawLangStr && rawLangStr.toLowerCase() !== 'auto'
      ? normalizeOverlayLocale(rawLangStr) || 'auto'
      : 'auto';
  const locale = resolveOverlayLocale(language, opts.hostLang);

  const enabled = capsuleRaw.enabled !== false;
  const rawIdleMode =
    typeof capsuleRaw.idle_mode === 'string' ? capsuleRaw.idle_mode.trim().toLowerCase() : '';
  const idleMode =
    rawIdleMode === 'icon' ||
    rawIdleMode === 'label' ||
    rawIdleMode === 'hidden' ||
    rawIdleMode === 'alert'
      ? rawIdleMode
      : rawIdleMode === 'hide'
        ? 'hidden'
        : 'icon';
  const position =
    capsuleRaw.position === 'auto' ||
    capsuleRaw.position === 'before_usage' ||
    capsuleRaw.position === 'after_usage'
      ? capsuleRaw.position
      : 'auto';

  const hasExplicitSlots = Array.isArray(capsuleRaw.slots);
  let slots;
  if (hasExplicitSlots) {
    const seen = new Set();
    slots = [];
    for (const item of capsuleRaw.slots) {
      if (typeof item === 'string' && VALID_SLOTS.includes(item) && !seen.has(item)) {
        seen.add(item);
        slots.push(item);
      }
    }
  } else {
    slots = [...DEFAULT_CAPSULE_CONFIG.slots];
  }

  const recentRunsRaw = Number(hoverRaw.recent_runs_limit);
  const recentRunsLimit = Number.isFinite(recentRunsRaw)
    ? Math.max(1, Math.min(5, Math.trunc(recentRunsRaw)))
    : DEFAULT_CAPSULE_CONFIG.hover.recent_runs_limit;

  const hover = {
    enabled: hoverRaw.enabled !== false,
    showMiniOffice: hoverRaw.show_mini_office !== false,
    showQuickActions: hoverRaw.show_quick_actions !== false,
    recentRunsLimit,
  };

  const rawFpsMode =
    (rawCfg && rawCfg.office && rawCfg.office.fps_mode) ||
    (rawCfg && rawCfg.fps_mode) ||
    capsuleRaw.fps_mode ||
    snap.office_fps_mode ||
    'normal';
  const fpsMode =
    rawFpsMode === 'normal' || rawFpsMode === 'eco' || rawFpsMode === 'static'
      ? rawFpsMode
      : 'normal';

  const rawReducedMotion =
    (rawCfg && rawCfg.appearance && rawCfg.appearance.reduced_motion) ||
    (rawCfg && rawCfg.reduced_motion) ||
    capsuleRaw.reduced_motion ||
    snap.reduced_motion ||
    'system';
  const reducedMotion =
    rawReducedMotion === 'system' ||
    rawReducedMotion === 'always' ||
    rawReducedMotion === 'never'
      ? rawReducedMotion
      : 'system';

  const origin = typeof snap.origin === 'string' && snap.origin.trim() ? snap.origin.trim() : 'local';
  const pauseWrites = snap.pause_writes && typeof snap.pause_writes === 'object' ? snap.pause_writes : {};
  const isPaused = Boolean(pauseWrites.paused);
  const pauseReason = typeof pauseWrites.reason === 'string' ? pauseWrites.reason : '';
  const activeLocks = Array.isArray(snap.active_locks)
    ? snap.active_locks
    : Array.isArray(snap.resource_locks)
      ? snap.resource_locks
      : [];

  const rawRuns = Array.isArray(snap.runs) ? snap.runs : [];
  const activeStatuses = new Set(['running', 'queued', 'pending']);
  const failedStatuses = new Set(['failed', 'verify_failed', 'error']);

  const activeCount =
    typeof snap.active_count === 'number' && Number.isFinite(snap.active_count)
      ? Math.max(0, Math.trunc(snap.active_count))
      : rawRuns.filter((r) => r && activeStatuses.has(String(r.status || ''))).length;

  const completedTasks = Number.isFinite(Number(snap.completed_tasks))
    ? Math.max(0, Math.trunc(Number(snap.completed_tasks)))
    : 0;
  const totalTasks = Number.isFinite(Number(snap.total_tasks))
    ? Math.max(0, Math.trunc(Number(snap.total_tasks)))
    : 0;
  const failedTasks = Number.isFinite(Number(snap.failed_tasks))
    ? Math.max(0, Math.trunc(Number(snap.failed_tasks)))
    : 0;
  const runningTasks = Number.isFinite(Number(snap.running_tasks))
    ? Math.max(0, Math.trunc(Number(snap.running_tasks)))
    : 0;
  const queuedTasks = Number.isFinite(Number(snap.queued_tasks))
    ? Math.max(0, Math.trunc(Number(snap.queued_tasks)))
    : 0;
  const elapsedSeconds = Number.isFinite(Number(snap.elapsed_seconds))
    ? Math.max(0, Number(snap.elapsed_seconds))
    : 0;

  const _normalizeRole = (roleVal) => {
    if (typeof normalizeRoleKey === 'function') {
      return normalizeRoleKey(roleVal);
    }
    const raw = typeof roleVal === 'string' ? roleVal.trim().toLowerCase() : '';
    if (!raw) return 'builder';
    if (Object.prototype.hasOwnProperty.call(BUILTIN_ROLE_ALIASES, raw)) return raw;
    for (const [key, aliases] of Object.entries(BUILTIN_ROLE_ALIASES)) {
      if (aliases.includes(raw)) return key;
    }
    if (raw.includes('scout') || raw.includes('\u6478\u5e95')) return 'scout';
    if (raw.includes('plan') || raw.includes('arch') || raw.includes('\u67b6\u6784')) return 'planner';
    if (raw.includes('qa') || raw.includes('test') || raw.includes('\u6d4b\u5f00')) return 'qa';
    if (raw.includes('chief') || raw.includes('\u6551\u706b') || raw.includes('\u5927\u961f\u957f')) return 'chief';
    if (raw.includes('review') || raw.includes('\u7ec8\u5ba1') || raw.includes('\u4e3b\u7a0b')) return 'reviewer';
    return 'builder';
  };

  const _computeFailSig = (targetSnap) => {
    if (typeof computeFailureSignature === 'function') {
      return computeFailureSignature(targetSnap);
    }
    const parts = [];
    for (const r of rawRuns) {
      if (!r || typeof r !== 'object') continue;
      const st = String(r.status || '').trim().toLowerCase();
      const fc = Number.isFinite(Number(r.failed_count)) ? Math.max(0, Math.trunc(Number(r.failed_count))) : 0;
      if (failedStatuses.has(st) || fc > 0) {
        parts.push(`${String(r.run_id || '').trim()}|${st}|${fc}|${String(r.updated_at || '').trim()}`);
      }
    }
    if (parts.length > 0) {
      parts.sort();
      return parts.join(';');
    }
    if (failedTasks > 0 || Boolean(targetSnap.has_unread_failure)) {
      return `global|failed|${failedTasks}|${String(targetSnap.updated_at || '').trim()}`;
    }
    return '';
  };

  let runFailedSum = 0;
  let activeRunFailedSum = 0;
  for (const r of rawRuns) {
    if (!r || typeof r !== 'object') continue;
    const st = String(r.status || '').trim().toLowerCase();
    const fc = Number(r.failed_count || 0);
    if (Number.isFinite(fc) && fc > 0) {
      const countInt = Math.trunc(fc);
      runFailedSum += countInt;
      if (activeStatuses.has(st) || st === 'needs_input') {
        activeRunFailedSum += countInt;
      }
    } else if (failedStatuses.has(st)) {
      runFailedSum += 1;
    }
  }

  const failureSignature = _computeFailSig(snap);
  const ackedFailureSig =
    typeof opts.acknowledgedFailureSig === 'string' ? opts.acknowledgedFailureSig.trim() : '';
  const rawHasFailure = Boolean(snap.has_unread_failure) || failedTasks > 0;
  const hasUnreadFailure =
    rawHasFailure && (!ackedFailureSig || !failureSignature || ackedFailureSig !== failureSignature);
  const failureCount =
    failedTasks > 0
      ? failedTasks
      : runFailedSum > 0
        ? runFailedSum
        : hasUnreadFailure
          ? 1
          : 0;
  const activeFailedCount = failedTasks > 0 ? failedTasks : activeRunFailedSum;
  const activeHasUnreadFailure = hasUnreadFailure && activeFailedCount > 0;

  function summarizeQuestionLine(raw, maxLen = 80) {
    if (typeof raw !== 'string') return '';
    const firstLine =
      raw
        .split(/\r?\n/)
        .map((line) => line.trim())
        .find(Boolean) || '';
    if (!firstLine) return '';
    if (firstLine.length <= maxLen) return firstLine;
    return `${firstLine.slice(0, maxLen - 1).trimEnd()}…`;
  }

  function summarizeQuestionPreview(raw, maxLen = 160) {
    if (typeof raw !== 'string') return '';
    const cleaned = raw
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean)
      .join(' ');
    if (!cleaned) return '';
    if (cleaned.length <= maxLen) return cleaned;
    return `${cleaned.slice(0, maxLen - 1).trimEnd()}…`;
  }

  const normalizeOptions = (rawOpts) => {
    if (!Array.isArray(rawOpts)) return [];
    const out = [];
    for (const o of rawOpts) {
      if (!o || typeof o !== 'object') continue;
      const id = String(o.id ?? '').trim();
      const optLabel = String(o.label ?? id).trim();
      if (!id && !optLabel) continue;
      out.push({
        id: id || optLabel,
        label: optLabel || id,
        recommended: Boolean(o.recommended),
      });
    }
    return out;
  };

  const hasExplicitNeedsInputTasks = Array.isArray(snap.needs_input_tasks);
  const collectedNeedsInputTasks = [];
  const seenNeedsInputKeys = new Set();
  const questionPreviewByKey = new Map();
  const pushNeedsInputTask = (entry) => {
    if (!entry || typeof entry !== 'object') return;
    const runId = String(entry.run_id || '').trim();
    const runName = String(entry.run_name || runId || tCapsule(locale, 'unnamed_run')).trim();
    const taskId = String(entry.task_id || '').trim();
    const key = `${runId}:${taskId}`;
    if (seenNeedsInputKeys.has(key)) return;
    seenNeedsInputKeys.add(key);
    const normRole = _normalizeRole(entry.role || entry.role_label);
    const resolvedRoleLabel =
      resolveOverlayRoleLabel(normRole, entry.role_label, locale) ||
      tCapsule(locale, `role_${normRole}`);
    const previewText = summarizeQuestionPreview(entry.question || '', 160);
    if (previewText) {
      questionPreviewByKey.set(key, previewText);
    }
    collectedNeedsInputTasks.push({
      key,
      run_id: runId,
      run_name: runName,
      task_id: taskId,
      role: normRole,
      role_label: resolvedRoleLabel,
      worker: String(entry.worker || '').trim() || 'unknown',
      question: summarizeQuestionLine(entry.question || ''),
      context: typeof entry.context === 'string' ? entry.context.trim() : '',
      options: normalizeOptions(entry.options),
      allow_free_text: entry.allow_free_text !== false,
      asked_at: typeof entry.asked_at === 'string' ? entry.asked_at : '',
    });
  };

  if (hasExplicitNeedsInputTasks) {
    for (const item of snap.needs_input_tasks) {
      pushNeedsInputTask(item);
    }
  }

  let fallbackRunNeedsInputCount = 0;
  if (!hasExplicitNeedsInputTasks || collectedNeedsInputTasks.length === 0) {
    for (const r of rawRuns) {
      if (!r || typeof r !== 'object') continue;
      const rId = String(r.run_id || '');
      const rName = String(r.run_name || rId || tCapsule(locale, 'unnamed_run'));
      let matchedInRun = 0;
      if (Array.isArray(r.needs_input_tasks) && r.needs_input_tasks.length > 0) {
        for (const item of r.needs_input_tasks) {
          if (!item || typeof item !== 'object') continue;
          pushNeedsInputTask({
            run_id: item.run_id || rId,
            run_name: item.run_name || rName,
            task_id: item.task_id,
            role: item.role,
            role_label: item.role_label,
            worker: item.worker,
            question: item.question,
            context: item.context,
            options: item.options,
            allow_free_text: item.allow_free_text,
            asked_at: item.asked_at,
          });
          matchedInRun += 1;
        }
      }
      if (matchedInRun === 0 && Array.isArray(r.active_tasks)) {
        for (const t of r.active_tasks) {
          if (!t || typeof t !== 'object') continue;
          if (String(t.status || '').trim().toLowerCase() !== 'needs_input') continue;
          const pq =
            t.pending_question && typeof t.pending_question === 'object'
              ? t.pending_question
              : null;
          pushNeedsInputTask({
            run_id: rId,
            run_name: rName,
            task_id: t.task_id,
            role: t.role,
            role_label: t.role_label,
            worker: t.worker,
            question: (pq && pq.question) || t.question || t.latest_title || '',
            context: (pq && pq.context) || '',
            options: (pq && pq.options) || [],
            allow_free_text: pq && pq.allow_free_text !== undefined ? pq.allow_free_text : true,
            asked_at: (pq && pq.asked_at) || '',
          });
          matchedInRun += 1;
        }
      }
      const rNic = Number(r.needs_input_count || 0);
      const rStatusIsNeedsInput = String(r.status || '').trim().toLowerCase() === 'needs_input';
      if (matchedInRun > 0) {
        fallbackRunNeedsInputCount += Math.max(
          matchedInRun,
          Number.isFinite(rNic) ? Math.trunc(rNic) : 0
        );
      } else if (Number.isFinite(rNic) && rNic > 0) {
        fallbackRunNeedsInputCount += Math.trunc(rNic);
        if (rId) {
          pushNeedsInputTask({
            run_id: rId,
            run_name: rName,
            task_id: '',
            question: '',
            asked_at: '',
          });
        }
      } else if (rStatusIsNeedsInput) {
        fallbackRunNeedsInputCount += 1;
        if (rId) {
          pushNeedsInputTask({
            run_id: rId,
            run_name: rName,
            task_id: '',
            question: '',
            asked_at: '',
          });
        }
      }
    }
  }

  const explicitNeedsInputCount =
    typeof snap.needs_input_count === 'number' && Number.isFinite(snap.needs_input_count)
      ? Math.max(0, Math.trunc(snap.needs_input_count))
      : null;
  const needsInputCount =
    explicitNeedsInputCount !== null
      ? Math.max(explicitNeedsInputCount, collectedNeedsInputTasks.length)
      : Math.max(fallbackRunNeedsInputCount, collectedNeedsInputTasks.length);
  const needsInputTasks = collectedNeedsInputTasks.slice(0, 3);

  const normalizePath = (p) => {
    if (typeof p !== 'string') return '';
    return p.trim().replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
  };
  const extractBasename = (p) => {
    const norm = normalizePath(p);
    if (!norm) return '';
    const idx = norm.lastIndexOf('/');
    return idx >= 0 ? norm.slice(idx + 1) : norm;
  };
  const normalizeToken = (v) => (typeof v === 'string' ? v.trim().toLowerCase() : '');

  const wsHint =
    opts.workspaceHint && typeof opts.workspaceHint === 'object' ? opts.workspaceHint : null;
  const hintPath = wsHint ? normalizePath(wsHint.workspace || wsHint.projectPath || '') : '';
  const hintBase = hintPath ? extractBasename(hintPath) : '';
  const hintId = wsHint ? normalizeToken(wsHint.projectId || wsHint.projectKey || '') : '';
  const hintLabel = wsHint ? normalizeToken(wsHint.projectLabel || '') : '';

  const matchesWorkspaceHint = (item) => {
    if (!wsHint || (!hintPath && !hintId && !hintLabel)) return false;
    const runPath = normalizePath(item.project_path || '');
    const runBase = runPath ? extractBasename(runPath) : '';
    const runKey = normalizeToken(item.project_key || '');
    const runLabel = normalizeToken(item.project_label || '');
    if (hintPath && runPath && hintPath === runPath) return true;
    if (hintId && (hintId === runKey || hintId === runLabel)) return true;
    if (hintLabel && (hintLabel === runLabel || hintLabel === runKey || (runBase && hintLabel === runBase))) {
      return true;
    }
    if (hintBase && (hintBase === runBase || hintBase === runKey || hintBase === runLabel)) {
      return true;
    }
    return false;
  };

  const mappedRunsWithOrder = rawRuns.map((r, idx) => {
    const item = r && typeof r === 'object' ? r : {};
    const status = String(item.status || 'unknown');
    const rawTasks = Array.isArray(item.active_tasks) ? item.active_tasks : [];
    const activeTasks = rawTasks.map((t, tIdx) => {
      const task = t && typeof t === 'object' ? t : {};
      const mapped = mapTaskStatusBubble(task.status, locale);
      const worker = String(task.worker || 'unknown');
      const roleLabel =
        resolveOverlayRoleLabel(task.role, task.role_label, locale) ||
        String(task.task_id || worker || tCapsule(locale, 'task_fallback', { index: tIdx + 1 }));
      return {
        taskId: String(task.task_id || ''),
        role: _normalizeRole(task.role || task.role_label),
        roleLabel,
        worker,
        workerColor: resolveWorkerColor(worker),
        status: String(task.status || 'idle'),
        statusKey: mapped.statusKey,
        statusBubble: mapped.statusBubble,
        latestTitle: typeof task.latest_title === 'string' ? task.latest_title : '',
      };
    });
    const runElapsed = Number.isFinite(Number(item.elapsed_seconds))
      ? Math.max(0, Number(item.elapsed_seconds))
      : 0;
    const failedCount = Number.isFinite(Number(item.failed_count))
      ? Math.max(0, Math.trunc(Number(item.failed_count)))
      : 0;
    const runNeedsInputCount = Number.isFinite(Number(item.needs_input_count))
      ? Math.max(0, Math.trunc(Number(item.needs_input_count)))
      : Array.isArray(item.needs_input_tasks)
        ? item.needs_input_tasks.length
        : status === 'needs_input'
          ? 1
          : 0;
    const isActive = activeStatuses.has(status);
    const isNeedsInput = status === 'needs_input' || runNeedsInputCount > 0;
    const isCurrentWorkspace = matchesWorkspaceHint(item);
    return {
      order: idx,
      run: {
        runId: String(item.run_id || ''),
        runName: String(item.run_name || item.run_id || tCapsule(locale, 'unnamed_run')),
        status,
        isActive,
        isNeedsInput,
        isFailed: failedStatuses.has(status) || failedCount > 0,
        completedCount: Number.isFinite(Number(item.completed_count))
          ? Math.max(0, Math.trunc(Number(item.completed_count)))
          : 0,
        taskCount: Number.isFinite(Number(item.task_count))
          ? Math.max(0, Math.trunc(Number(item.task_count)))
          : 0,
        failedCount,
        needsInputCount: runNeedsInputCount,
        elapsedSeconds: runElapsed,
        elapsedText: formatElapsed(runElapsed),
        projectPath: typeof item.project_path === 'string' ? item.project_path : '',
        projectKey: typeof item.project_key === 'string' ? item.project_key : '',
        projectLabel: typeof item.project_label === 'string' ? item.project_label : '',
        isCurrentWorkspace,
        activeTasks,
      },
    };
  });

  if (wsHint && (hintPath || hintId || hintLabel)) {
    mappedRunsWithOrder.sort((a, b) => {
      if (a.run.isCurrentWorkspace !== b.run.isCurrentWorkspace) {
        return a.run.isCurrentWorkspace ? -1 : 1;
      }
      const aActive = a.run.isActive || a.run.isNeedsInput;
      const bActive = b.run.isActive || b.run.isNeedsInput;
      if (aActive !== bActive) {
        return aActive ? -1 : 1;
      }
      return a.order - b.order;
    });
  }

  const allRuns = mappedRunsWithOrder.map((entry) => entry.run);
  const runs = allRuns.slice(0, recentRunsLimit);

  const activeRunEntry =
    rawRuns.find((r) => r && activeStatuses.has(String(r.status || '')) && r.run_id) || null;
  const activeRunId = activeRunEntry ? String(activeRunEntry.run_id) : null;
  const latestRunId = runs.length > 0 && runs[0].runId ? runs[0].runId : null;
  const handoffRunId = activeRunId || latestRunId;
  const canCopyHandoff = Boolean(handoffRunId);

  let rawAgents = Array.isArray(snap.mini_office_agents) ? snap.mini_office_agents : null;
  if (!rawAgents) {
    rawAgents = [];
    for (const r of rawRuns) {
      if (!r || !Array.isArray(r.active_tasks)) continue;
      for (const t of r.active_tasks) {
        if (!t || typeof t !== 'object') continue;
        rawAgents.push({
          key: `${r.run_id || ''}:${t.task_id || ''}`,
          run_id: r.run_id,
          task_id: t.task_id,
          role: t.role,
          role_label: t.role_label,
          worker: t.worker,
          status: t.status,
          latest_title: t.latest_title,
        });
      }
    }
  }

  const resolveAgentBadge = (statusKey) => {
    if (statusKey === 'needs_input') return '❓';
    if (statusKey === 'running') return '⌨';
    if (statusKey === 'failed') return '⚠';
    if (statusKey === 'completed') return '✓';
    return '…';
  };

  const miniAgents = rawAgents.slice(0, 10).map((agent, idx) => {
    const a = agent && typeof agent === 'object' ? agent : {};
    const worker = String(a.worker || 'unknown');
    const workerColor = resolveWorkerColor(worker);
    const normRole = _normalizeRole(a.role || a.role_label);
    const roleLabel =
      resolveOverlayRoleLabel(a.role, a.role_label, locale) ||
      String(a.task_id || worker || tCapsule(locale, 'agent_fallback', { index: idx + 1 }));
    const rawSt = String(a.status || 'idle').trim().toLowerCase();
    const mapped = mapTaskStatusBubble(a.status, locale);
    const statusKey =
      rawSt === 'completed' || rawSt === 'done' || rawSt === 'succeeded'
        ? 'completed'
        : mapped.statusKey;
    const badge = resolveAgentBadge(statusKey);
    const latestTitle = typeof a.latest_title === 'string' ? a.latest_title.trim() : '';
    const tooltip = `${roleLabel} (${worker}) · ${mapped.statusBubble}${latestTitle ? ` — ${latestTitle}` : ''}`;
    return {
      key: String(a.key || `${a.run_id || ''}:${a.task_id || idx}`),
      runId: a.run_id ? String(a.run_id) : null,
      taskId: a.task_id ? String(a.task_id) : null,
      role: normRole,
      worker,
      workerColor,
      roleLabel,
      status: String(a.status || 'idle'),
      statusKey,
      statusBubble: mapped.statusBubble,
      badge,
      latestTitle,
      tooltip,
    };
  });

  const nowMs = Number.isFinite(Number(opts.nowMs)) ? Number(opts.nowMs) : Date.now();
  const doneLatch = opts.doneLatch && typeof opts.doneLatch === 'object' ? opts.doneLatch : null;
  const isDoneLatchActive = Boolean(
    activeCount === 0 &&
      needsInputCount === 0 &&
      !isPaused &&
      !hasUnreadFailure &&
      doneLatch &&
      Number.isFinite(Number(doneLatch.expiresAtMs)) &&
      nowMs < Number(doneLatch.expiresAtMs)
  );

  // Strict aggregation priority: paused > needs_input > failed > running > just_completed > idle
  // When active runs exist, only failures belonging to active runs color/badge the active capsule.
  const showFailureInActive = activeCount > 0 && activeHasUnreadFailure;
  const showFailureAlert = activeCount > 0 ? showFailureInActive : hasUnreadFailure;

  let tone = 'idle';
  if (isPaused) {
    tone = 'paused';
  } else if (needsInputCount > 0) {
    tone = 'needs_input';
  } else if (showFailureAlert) {
    tone = 'failed';
  } else if (activeCount > 0) {
    tone = 'running';
  } else if (isDoneLatchActive) {
    tone = 'ok';
  } else {
    tone = 'idle';
  }

  let mode = 'hidden';
  let state = 'hidden';
  let visible = false;
  let collapsed = false;
  let badgeTone = 'none';
  let label = '';
  let tooltip = '';
  let progressRatio = null;
  let justCompleted = false;
  const segments = [];

  if (!enabled) {
    mode = 'hidden';
    state = 'hidden';
    visible = false;
  } else if (!isPaused && needsInputCount > 0) {
    // needs_input stays visible even under idle_mode 'alert' or 'hide'/'hidden'
    mode = 'needs_input';
    state = 'needs_input';
    visible = true;
    collapsed = false;
    badgeTone = 'needs_input';
    if (totalTasks > 0) {
      label = `❓${needsInputCount} · ${completedTasks}/${totalTasks}`;
      progressRatio = Math.min(1, Math.max(0, completedTasks / totalTasks));
    } else {
      label = `❓${needsInputCount}`;
      progressRatio = null;
    }
    tooltip = tCapsule(locale, 'tooltip_needs_input', { count: needsInputCount });
    segments.push({ key: 'needs_input', text: label, tone: 'needs_input' });
  } else if (activeCount > 0) {
    mode = 'active';
    state = 'active';
    visible = true;
    collapsed = false;
    badgeTone = isPaused ? 'warn' : showFailureInActive ? 'bad' : 'active';
    progressRatio = totalTasks > 0 ? Math.min(1, Math.max(0, completedTasks / totalTasks)) : 0.12;
    const omitVerboseActiveCount = !hasExplicitSlots && (totalTasks > 0 || completedTasks > 0);

    for (const slot of slots) {
      if (slot === 'active_count') {
        if (!omitVerboseActiveCount) {
          segments.push({
            key: 'active_count',
            text: tCapsule(locale, 'active_count', { count: activeCount }),
            tone: 'active',
          });
        }
      } else if (slot === 'progress') {
        if (totalTasks > 0 || completedTasks > 0) {
          segments.push({ key: 'progress', text: `${completedTasks}/${totalTasks}`, tone: 'neutral' });
        }
      } else if (slot === 'elapsed') {
        segments.push({ key: 'elapsed', text: formatElapsed(elapsedSeconds), tone: 'neutral' });
      } else if (slot === 'alert') {
        if (isPaused) {
          segments.push({ key: 'alert', text: tCapsule(locale, 'paused_short'), tone: 'warn' });
        } else if (showFailureInActive) {
          segments.push({
            key: 'alert',
            text: tCapsule(locale, 'failed_short', { count: activeFailedCount }),
            tone: 'bad',
          });
        } else if (activeLocks.length > 0) {
          segments.push({ key: 'alert', text: `🔒 ${activeLocks.length}`, tone: 'info' });
        }
      }
    }
    label = segments.length > 0 ? segments.map((s) => s.text).join(' · ') : 'CastRun';
    tooltip = tCapsule(locale, 'tooltip_label', { label });
  } else if (isPaused || hasUnreadFailure) {
    state = 'alert';
    const alertBadge = isPaused ? 'warn' : 'bad';
    if (idleMode === 'hidden') {
      mode = 'hidden';
      visible = false;
      badgeTone = 'none';
      label = '';
      tooltip = '';
    } else if (idleMode === 'icon') {
      mode = 'icon';
      visible = true;
      collapsed = true;
      badgeTone = alertBadge;
      label = '';
      tooltip = isPaused
        ? tCapsule(locale, 'tooltip_paused')
        : tCapsule(locale, 'tooltip_failed', { count: failureCount });
    } else {
      mode = 'label';
      visible = true;
      collapsed = false;
      badgeTone = alertBadge;
      if (isPaused && hasUnreadFailure) {
        label = `${tCapsule(locale, 'paused_label')} · ${tCapsule(locale, 'failed_short', { count: failureCount })}`;
      } else if (isPaused) {
        label = tCapsule(locale, 'paused_label');
      } else {
        label = tCapsule(locale, 'failed_short', { count: failureCount });
      }
      tooltip = tCapsule(locale, 'tooltip_label', { label });
      segments.push({ key: 'alert', text: label, tone: alertBadge });
    }
  } else if (isDoneLatchActive) {
    state = 'just_completed';
    mode = 'just_completed';
    visible = true;
    collapsed = false;
    badgeTone = 'ok';
    justCompleted = true;
    progressRatio = 1;
    const doneCompleted = Math.max(0, Math.trunc(Number(doneLatch.completedCount || 0)));
    const doneTotal = Math.max(doneCompleted, Math.trunc(Number(doneLatch.totalCount || 0)));
    label = tCapsule(locale, 'just_completed_short', {
      completed: doneCompleted,
      total: doneTotal,
    });
    tooltip = tCapsule(locale, 'tooltip_label', { label });
    segments.push({ key: 'just_completed', text: label, tone: 'ok' });
  } else {
    state = 'idle';
    if (idleMode === 'hidden' || idleMode === 'alert') {
      mode = 'hidden';
      visible = false;
      badgeTone = 'none';
      label = '';
      tooltip = '';
    } else if (idleMode === 'icon') {
      mode = 'icon';
      visible = true;
      collapsed = true;
      badgeTone = 'none';
      label = '';
      tooltip = tCapsule(locale, 'tooltip_idle');
    } else {
      mode = 'label';
      visible = true;
      collapsed = false;
      badgeTone = 'none';
      label = 'CastRun';
      tooltip = tCapsule(locale, 'tooltip_label', { label });
      segments.push({ key: 'label', text: 'CastRun', tone: 'neutral' });
    }
  }

  let hoverBubble = null;
  if (hover.enabled && state !== 'hidden') {
    const toHoverRun = (r) => ({
      runId: r.runId,
      runName: r.runName,
      status: r.status,
      isFailed: Boolean(r.isFailed),
      isActive: Boolean(r.isActive),
      isNeedsInput: Boolean(r.isNeedsInput),
      isCurrentWorkspace: Boolean(r.isCurrentWorkspace),
      completedCount: r.completedCount,
      taskCount: r.taskCount,
      failedCount: r.failedCount,
      elapsedText: r.elapsedText,
    });

    const primaryActiveRun =
      allRuns.find((r) => r.isNeedsInput || r.isActive) || allRuns[0] || null;
    const activeRunTotal = Math.max(
      activeCount,
      allRuns.filter((r) => r.isActive || r.isNeedsInput).length
    );
    const extraActiveRunCount = Math.max(0, activeRunTotal - 1);

    const buildBaseBadges = ({
      includeExtraRuns = false,
      includeActiveFail = false,
      activeFailCount = 0,
    } = {}) => {
      const list = [];
      if (origin) {
        list.push({ key: 'origin', text: origin, tone: 'neutral' });
      }
      if (activeLocks.length > 0) {
        list.push({ key: 'locks', text: `🔒 ${activeLocks.length}`, tone: 'lock' });
      }
      if (isPaused) {
        list.push({ key: 'paused', text: tCapsule(locale, 'paused_chip'), tone: 'warn' });
      }
      if (includeActiveFail && activeFailCount > 0 && !isPaused) {
        list.push({
          key: 'failed',
          text: tCapsule(locale, 'failed_short', { count: activeFailCount }),
          tone: 'bad',
        });
      }
      if (includeExtraRuns && extraActiveRunCount > 0) {
        list.push({
          key: 'extra_runs',
          text: tCapsule(locale, 'hover_extra_runs', { count: extraActiveRunCount }),
          tone: 'info',
        });
      }
      return list;
    };

    if (state === 'just_completed' && doneLatch) {
      const doneCompleted = Math.max(0, Math.trunc(Number(doneLatch.completedCount || 0)));
      const doneTotal = Math.max(doneCompleted, Math.trunc(Number(doneLatch.totalCount || 0)));
      const matchedDoneRun =
        (doneLatch.runId && allRuns.find((r) => r.runId === String(doneLatch.runId))) ||
        allRuns[0] ||
        null;
      const doneTitle = String(
        doneLatch.runName || doneLatch.runId || tCapsule(locale, 'unnamed_run')
      );
      const doneElapsed = matchedDoneRun && matchedDoneRun.elapsedText ? matchedDoneRun.elapsedText : '';
      const metaText = doneElapsed
        ? `${doneCompleted}/${doneTotal} · ${doneElapsed}`
        : `${doneCompleted}/${doneTotal}`;
      hoverBubble = {
        visible: true,
        mode: 'just_completed',
        tone: 'ok',
        badge: '✓',
        roleLabel: '',
        title: doneTitle,
        subtitle: metaText,
        metaText,
        isCurrentWorkspace: Boolean(matchedDoneRun && matchedDoneRun.isCurrentWorkspace),
        progressRatio: 1,
        badges: buildBaseBadges(),
        text: tCapsule(locale, 'just_completed_bubble', {
          name: doneTitle,
          completed: doneCompleted,
          total: doneTotal,
        }),
        completedCount: doneCompleted,
        totalCount: doneTotal,
        elapsedText: doneElapsed,
        needsInput: null,
        agents: [],
        overflowActiveCount: 0,
        overflowQueuedCount: 0,
        recentRuns: [],
        alertText: '',
        footerHint: tCapsule(locale, 'hover_footer_just_completed'),
      };
    } else if (state === 'needs_input') {
      const firstNi = needsInputTasks[0] || null;
      const niQuestion =
        (firstNi && (questionPreviewByKey.get(firstNi.key) || firstNi.question)) ||
        tCapsule(locale, 'needs_input_short', { count: needsInputCount });
      const niRun =
        (firstNi && firstNi.run_id && allRuns.find((r) => r.runId === firstNi.run_id)) ||
        primaryActiveRun;
      const title =
        (firstNi && firstNi.run_name) ||
        (niRun && niRun.runName) ||
        tCapsule(locale, 'needs_input_section');
      const metaText =
        totalTasks > 0
          ? elapsedSeconds > 0
            ? `${completedTasks}/${totalTasks} · ${formatElapsed(elapsedSeconds)}`
            : `${completedTasks}/${totalTasks}`
          : tCapsule(locale, 'needs_input_short', { count: needsInputCount });
      hoverBubble = {
        visible: true,
        mode: 'needs_input',
        tone: 'needs_input',
        badge: '❓',
        roleLabel: firstNi ? firstNi.role_label : '',
        title,
        subtitle: metaText,
        metaText,
        isCurrentWorkspace: Boolean(niRun && niRun.isCurrentWorkspace),
        progressRatio,
        badges: buildBaseBadges({ includeExtraRuns: true }),
        text: niQuestion,
        needsInput: {
          count: needsInputCount,
          extraCount: Math.max(0, needsInputCount - 1),
          roleLabel: firstNi ? firstNi.role_label : '',
          runName: firstNi ? firstNi.run_name : '',
          worker: firstNi ? firstNi.worker : '',
          question: niQuestion,
        },
        agents: [],
        overflowActiveCount: 0,
        overflowQueuedCount: 0,
        recentRuns: [],
        alertText: '',
        footerHint: tCapsule(locale, 'hover_footer_needs_input'),
      };
    } else if (state === 'active') {
      const activeRunIdSet = new Set(
        allRuns
          .filter((r) => (r.isActive || r.isNeedsInput) && r.runId)
          .map((r) => r.runId)
      );
      const scopedMiniAgents =
        activeRunIdSet.size > 0
          ? miniAgents.filter((a) => !a.runId || activeRunIdSet.has(a.runId))
          : miniAgents;
      const primaryAgent =
        scopedMiniAgents.find((a) => a.statusKey === 'running') ||
        scopedMiniAgents.find((a) => a.statusKey === 'needs_input') ||
        scopedMiniAgents[0] ||
        null;
      const priorityRank = (statusKey) => {
        if (statusKey === 'needs_input') return 0;
        if (statusKey === 'running') return 1;
        if (statusKey === 'failed') return 2;
        return 9;
      };
      const prioritizedAgents = scopedMiniAgents
        .filter((a) => a.statusKey === 'needs_input' || a.statusKey === 'running' || a.statusKey === 'failed')
        .sort((a, b) => priorityRank(a.statusKey) - priorityRank(b.statusKey));
      const shownAgents = prioritizedAgents.slice(0, 3).map((a) => ({
        key: a.key,
        roleLabel: a.roleLabel,
        worker: a.worker,
        workerColor: a.workerColor,
        statusKey: a.statusKey,
        statusBubble: a.statusBubble,
        latestTitle: a.latestTitle,
      }));
      const totalActiveAgents = Math.max(
        prioritizedAgents.length,
        runningTasks + needsInputCount
      );
      const overflowActiveCount = Math.max(0, totalActiveAgents - shownAgents.length);
      const queuedFromAgents = scopedMiniAgents.filter((a) => a.statusKey === 'queued').length;
      const overflowQueuedCount = Math.max(queuedTasks, queuedFromAgents);
      const title =
        (primaryActiveRun && primaryActiveRun.runName) ||
        tCapsule(locale, 'active_count', { count: activeCount });
      const metaText =
        totalTasks > 0 || completedTasks > 0
          ? `${completedTasks}/${totalTasks} · ${formatElapsed(elapsedSeconds)}`
          : `${tCapsule(locale, 'active_count', { count: activeCount })} · ${formatElapsed(elapsedSeconds)}`;
      const primaryActiveHasFailure = primaryActiveRun
        ? Boolean(
            activeHasUnreadFailure &&
              (primaryActiveRun.failedCount > 0 || primaryActiveRun.isFailed)
          )
        : showFailureInActive;
      const primaryActiveFailCount = primaryActiveHasFailure
        ? primaryActiveRun
          ? primaryActiveRun.failedCount > 0
            ? primaryActiveRun.failedCount
            : 1
          : activeFailedCount
        : 0;
      const activeHoverTone = isPaused
        ? 'paused'
        : primaryActiveHasFailure
          ? 'failed'
          : 'running';
      hoverBubble = {
        visible: true,
        mode: 'active',
        tone: activeHoverTone,
        badge: isPaused ? '⏸' : primaryActiveHasFailure ? '⚠' : '⌨',
        roleLabel: primaryAgent ? primaryAgent.roleLabel : '',
        title,
        subtitle: metaText,
        metaText,
        isCurrentWorkspace: Boolean(primaryActiveRun && primaryActiveRun.isCurrentWorkspace),
        progressRatio,
        badges: buildBaseBadges({
          includeExtraRuns: true,
          includeActiveFail: primaryActiveHasFailure,
          activeFailCount: primaryActiveFailCount,
        }),
        text:
          (primaryAgent && (primaryAgent.latestTitle || primaryAgent.statusBubble)) ||
          label,
        needsInput: null,
        agents: shownAgents,
        overflowActiveCount,
        overflowQueuedCount,
        recentRuns: [],
        alertText: '',
        footerHint: tCapsule(locale, 'hover_footer_active'),
      };
    } else if (state === 'alert') {
      const failedRun = allRuns.find((r) => r.isFailed) || null;
      const title = isPaused
        ? tCapsule(locale, 'tooltip_paused')
        : tCapsule(locale, 'tooltip_failed', { count: failureCount });
      const metaText =
        isPaused && hasUnreadFailure
          ? tCapsule(locale, 'failed_short', { count: failureCount })
          : isPaused
            ? tCapsule(locale, 'paused_short')
            : tCapsule(locale, 'failed_short', { count: failureCount });
      const alertText = isPaused
        ? pauseReason || tCapsule(locale, 'hover_alert_paused_summary')
        : tCapsule(locale, 'hover_alert_failed_summary', { count: failureCount });
      hoverBubble = {
        visible: true,
        mode: 'alert',
        tone: isPaused ? 'paused' : 'failed',
        badge: isPaused ? '⏸' : '⚠',
        roleLabel: '',
        title,
        subtitle: metaText,
        metaText,
        isCurrentWorkspace: Boolean(failedRun && failedRun.isCurrentWorkspace),
        progressRatio: null,
        badges: buildBaseBadges(),
        text: isPaused
          ? pauseReason || tCapsule(locale, 'paused_label')
          : tCapsule(locale, 'failed_short', { count: failureCount }),
        needsInput: null,
        agents: [],
        overflowActiveCount: 0,
        overflowQueuedCount: 0,
        recentRuns: failedRun ? [toHoverRun(failedRun)] : [],
        alertText,
        footerHint: tCapsule(locale, 'hover_footer_alert'),
      };
    } else if (state === 'idle') {
      const idleRuns = allRuns.slice(0, 2).map(toHoverRun);
      const title = tCapsule(locale, 'tooltip_idle');
      const metaText = tCapsule(locale, 'idle');
      hoverBubble = {
        visible: true,
        mode: 'idle',
        tone: 'idle',
        badge: '',
        roleLabel: '',
        title,
        subtitle: metaText,
        metaText,
        isCurrentWorkspace: false,
        progressRatio: null,
        badges: buildBaseBadges(),
        text: idleRuns.length > 0 ? idleRuns[0].runName : tCapsule(locale, 'no_recent_runs'),
        needsInput: null,
        agents: [],
        overflowActiveCount: 0,
        overflowQueuedCount: 0,
        recentRuns: idleRuns,
        alertText: '',
        footerHint: tCapsule(locale, 'hover_footer_idle'),
      };
    }
  }

  return {
    origin,
    language,
    locale,
    tone,
    mode,
    state,
    visible,
    collapsed,
    badgeTone,
    label,
    tooltip,
    segments,
    progressRatio,
    justCompleted,
    hoverBubble,
    failureSignature,
    activeCount,
    runningTasks,
    queuedTasks,
    completedTasks,
    failedTasks,
    totalTasks,
    needsInputCount,
    needsInputTasks,
    elapsedSeconds,
    elapsedText: formatElapsed(elapsedSeconds),
    isPaused,
    pauseReason,
    hasUnreadFailure,
    failureCount,
    activeFailedCount,
    activeHasUnreadFailure,
    lockCount: activeLocks.length,
    activeRunId,
    latestRunId,
    handoffRunId,
    canCopyHandoff,
    miniAgents,
    runs,
    hover,
    position,
    reducedMotion,
    fpsMode,
  };
}

export function createCapsuleInteractionController(options = {}) {
  const {
    hoverEnterDelayMs = 220,
    hoverLeaveDelayMs = 160,
    confirmLockMs = 4000,
    setTimer = (fn, ms) => globalThis.setTimeout(fn, ms),
    clearTimer = (id) => globalThis.clearTimeout(id),
    onChange = null,
    onAcknowledge = null,
    onConfirmKill = null,
  } = options;

  let tier1Open = false;
  let tier2Open = false;
  let confirmLocked = false;
  let armedKillRunId = null;
  let expandedQuestionKey = null;
  const drafts = Object.create(null);

  let enterTimer = null;
  let leaveTimer = null;
  let confirmTimer = null;

  function getState() {
    return {
      tier1Open,
      tier2Open,
      confirmLocked,
      armedKillRunId,
      expandedQuestionKey,
      drafts: { ...drafts },
    };
  }

  function emit() {
    if (typeof onChange === 'function') {
      onChange(getState());
    }
  }

  function clearEnter() {
    if (enterTimer !== null) {
      clearTimer(enterTimer);
      enterTimer = null;
    }
  }

  function clearLeave() {
    if (leaveTimer !== null) {
      clearTimer(leaveTimer);
      leaveTimer = null;
    }
  }

  function clearConfirm() {
    if (confirmTimer !== null) {
      clearTimer(confirmTimer);
      confirmTimer = null;
    }
  }

  function onTriggerMouseEnter() {
    if (tier2Open) {
      return;
    }
    clearLeave();
    if (tier1Open || enterTimer !== null) {
      return;
    }
    enterTimer = setTimer(() => {
      enterTimer = null;
      if (!tier2Open && !tier1Open) {
        tier1Open = true;
        emit();
      }
    }, hoverEnterDelayMs);
  }

  function onTriggerMouseLeave() {
    clearEnter();
    if (!tier1Open) {
      return;
    }
    clearLeave();
    leaveTimer = setTimer(() => {
      leaveTimer = null;
      if (tier1Open) {
        tier1Open = false;
        emit();
      }
    }, hoverLeaveDelayMs);
  }

  function closeTier2() {
    clearEnter();
    clearLeave();
    clearConfirm();
    const changed = tier2Open || confirmLocked || armedKillRunId !== null;
    tier2Open = false;
    confirmLocked = false;
    armedKillRunId = null;
    if (changed) {
      emit();
    }
  }

  function onTriggerClick() {
    clearEnter();
    clearLeave();
    tier1Open = false;
    if (tier2Open) {
      clearConfirm();
      tier2Open = false;
      confirmLocked = false;
      armedKillRunId = null;
      emit();
      return;
    }
    tier2Open = true;
    if (typeof onAcknowledge === 'function') {
      onAcknowledge();
    }
    emit();
  }

  function cancelKill() {
    clearConfirm();
    if (confirmLocked || armedKillRunId !== null) {
      confirmLocked = false;
      armedKillRunId = null;
      emit();
    }
  }

  function armKill(runId) {
    if (!runId) {
      return;
    }
    clearConfirm();
    confirmLocked = true;
    armedKillRunId = String(runId);
    confirmTimer = setTimer(() => {
      confirmTimer = null;
      confirmLocked = false;
      armedKillRunId = null;
      emit();
    }, confirmLockMs);
    emit();
  }

  function confirmKill(runId) {
    const targetId = runId !== undefined && runId !== null ? String(runId) : armedKillRunId;
    if (!confirmLocked || !armedKillRunId || !targetId || armedKillRunId !== targetId) {
      return false;
    }
    clearConfirm();
    confirmLocked = false;
    armedKillRunId = null;
    emit();
    if (typeof onConfirmKill === 'function') {
      onConfirmKill(targetId);
    }
    return true;
  }

  function onEscape() {
    if (confirmLocked) {
      cancelKill();
      return;
    }
    if (tier2Open) {
      closeTier2();
      return;
    }
    if (tier1Open) {
      clearEnter();
      clearLeave();
      tier1Open = false;
      emit();
    }
  }

  function onOutsideClick() {
    if (confirmLocked) {
      return;
    }
    if (tier2Open) {
      closeTier2();
      return;
    }
    if (tier1Open) {
      clearEnter();
      clearLeave();
      tier1Open = false;
      emit();
    }
  }

  function setExpandedQuestion(key) {
    const next = key ? String(key) : null;
    if (expandedQuestionKey !== next) {
      expandedQuestionKey = next;
      emit();
    }
  }

  function reconcileQuestions(keys) {
    const list = Array.isArray(keys) ? keys.map((k) => String(k)).filter(Boolean) : [];
    const next =
      expandedQuestionKey && list.includes(expandedQuestionKey)
        ? expandedQuestionKey
        : list.length > 0
          ? list[0]
          : null;
    if (expandedQuestionKey !== next) {
      expandedQuestionKey = next;
      emit();
    }
  }

  function setDraft(key, text) {
    const k = String(key || '').trim();
    if (!k) return;
    const val = text === undefined || text === null ? '' : String(text);
    if (!val) {
      if (Object.prototype.hasOwnProperty.call(drafts, k)) {
        delete drafts[k];
        emit();
      }
      return;
    }
    if (drafts[k] !== val) {
      drafts[k] = val;
      emit();
    }
  }

  function getDraft(key) {
    const k = String(key || '').trim();
    return k && Object.prototype.hasOwnProperty.call(drafts, k) ? drafts[k] : '';
  }

  function clearDraft(key) {
    const k = String(key || '').trim();
    if (k && Object.prototype.hasOwnProperty.call(drafts, k)) {
      delete drafts[k];
      emit();
    }
  }

  function destroy() {
    clearEnter();
    clearLeave();
    clearConfirm();
    tier1Open = false;
    tier2Open = false;
    confirmLocked = false;
    armedKillRunId = null;
    expandedQuestionKey = null;
    for (const k of Object.keys(drafts)) {
      delete drafts[k];
    }
  }

  return {
    getState,
    onTriggerMouseEnter,
    onTriggerMouseLeave,
    onTriggerClick,
    closeTier2,
    onEscape,
    onOutsideClick,
    setExpandedQuestion,
    reconcileQuestions,
    setDraft,
    getDraft,
    clearDraft,
    armKill,
    cancelKill,
    confirmKill,
    destroy,
  };
}

export function createHoverController(options = {}) {
  const {
    enterDelayMs = 180,
    leaveDelayMs = 260,
    confirmLockMs = 4000,
    setTimer = (fn, ms) => globalThis.setTimeout(fn, ms),
    clearTimer = (id) => globalThis.clearTimeout(id),
    onChange = null,
  } = options;

  let open = false;
  let confirmLocked = false;
  let armedKillRunId = null;
  let enterTimer = null;
  let leaveTimer = null;
  let confirmTimer = null;

  function getState() {
    return { open, confirmLocked, armedKillRunId };
  }

  function emit() {
    if (typeof onChange === 'function') {
      onChange(getState());
    }
  }

  function clearEnter() {
    if (enterTimer !== null) {
      clearTimer(enterTimer);
      enterTimer = null;
    }
  }

  function clearLeave() {
    if (leaveTimer !== null) {
      clearTimer(leaveTimer);
      leaveTimer = null;
    }
  }

  function clearConfirm() {
    if (confirmTimer !== null) {
      clearTimer(confirmTimer);
      confirmTimer = null;
    }
  }

  function scheduleLeave() {
    if (!open || confirmLocked) {
      return;
    }
    clearLeave();
    leaveTimer = setTimer(() => {
      leaveTimer = null;
      if (confirmLocked) {
        return;
      }
      if (open) {
        open = false;
        emit();
      }
    }, leaveDelayMs);
  }

  function onTriggerEnter() {
    clearLeave();
    if (open || enterTimer !== null) {
      return;
    }
    enterTimer = setTimer(() => {
      enterTimer = null;
      if (!open) {
        open = true;
        emit();
      }
    }, enterDelayMs);
  }

  function onPopoverEnter() {
    clearLeave();
  }

  function onTriggerLeave() {
    clearEnter();
    scheduleLeave();
  }

  function onPopoverLeave() {
    scheduleLeave();
  }

  function armKillConfirm(runId) {
    if (!runId) {
      return;
    }
    clearEnter();
    clearLeave();
    clearConfirm();
    open = true;
    armedKillRunId = String(runId);
    confirmLocked = true;
    confirmTimer = setTimer(() => {
      confirmTimer = null;
      armedKillRunId = null;
      confirmLocked = false;
      emit();
    }, confirmLockMs);
    emit();
  }

  function disarmKillConfirm() {
    clearConfirm();
    if (armedKillRunId !== null || confirmLocked) {
      armedKillRunId = null;
      confirmLocked = false;
      emit();
    }
  }

  function closeImmediate() {
    clearEnter();
    clearLeave();
    clearConfirm();
    const changed = open || confirmLocked || armedKillRunId !== null;
    open = false;
    confirmLocked = false;
    armedKillRunId = null;
    if (changed) {
      emit();
    }
  }

  function dispose() {
    clearEnter();
    clearLeave();
    clearConfirm();
    open = false;
    confirmLocked = false;
    armedKillRunId = null;
  }

  return {
    getState,
    onTriggerEnter,
    onPopoverEnter,
    onTriggerLeave,
    onPopoverLeave,
    armKillConfirm,
    disarmKillConfirm,
    closeImmediate,
    dispose,
  };
}

export function resolveAnchorPlacement(doc, position = 'auto', options = {}) {
  const pos =
    position === 'before_usage' || position === 'after_usage' || position === 'auto'
      ? position
      : 'auto';
  const opts = options && typeof options === 'object' ? options : {};
  const rawHostId = typeof opts.hostId === 'string' ? opts.hostId.trim().toLowerCase() : '';
  const win =
    (opts.win && typeof opts.win === 'object' ? opts.win : null) ||
    (doc && doc.defaultView && typeof doc.defaultView === 'object' ? doc.defaultView : null);
  const vw =
    win && typeof win.innerWidth === 'number' && Number.isFinite(win.innerWidth) && win.innerWidth > 0
      ? win.innerWidth
      : 0;

  const isIdeHost =
    rawHostId === 'vscode' ||
    rawHostId === 'cursor' ||
    rawHostId === 'codebuddy' ||
    rawHostId === 'antigravity_ide';
  const isAgDesktopHost = rawHostId === 'antigravity_desktop';

  const FORBIDDEN_ANCESTOR_SELECTOR = [
    '[data-testid="aux-pane"]',
    '[data-testid="side-panel"]',
    '[data-testid="right-sidebar"]',
    '[data-side-panel-open]',
    '[data-aux-pane-open]',
    '[data-side-panel-strip]',
    '[data-side-panel-body]',
    '.part.auxiliarybar',
    '.part.sidebar',
    '.part.panel',
    '.part.editor',
    '.part.statusbar',
    '.editor-group-container',
    '.editor-actions',
    '[data-testid*="file-viewer"]',
    '[data-testid*="file-preview"]',
    '[data-testid*="file-browser"]',
    '[role="dialog"]',
    '[role="tabpanel"]',
    '[data-radix-popper-content-wrapper]',
    '[data-base-ui-portal]',
  ].join(', ');

  const IDE_TITLEBAR_SELECTORS = [
    '.monaco-workbench .part.titlebar > .titlebar-container > .titlebar-right',
    '.part.titlebar .titlebar-right',
    '.part.titlebar .window-controls-container',
  ];
  const AG_DESKTOP_TITLEBAR_SELECTORS = ['[class*="@container/titlebar"]'];
  const COMPAT_TITLEBAR_SELECTORS = [
    '.monaco-workbench .part.titlebar > .titlebar-container > .titlebar-right',
    '.part.titlebar .titlebar-right',
    '.titlebar-right',
    '[class*="@container/titlebar"]',
    '.part.titlebar .window-controls-container',
    '.window-controls-container',
  ];

  const readAttr = (node, name) => {
    if (!node || typeof node !== 'object') return null;
    if (typeof node.getAttribute === 'function') {
      try {
        const val = node.getAttribute(name);
        if (val !== null && val !== undefined) return String(val);
      } catch (_err) {
        // ignore
      }
    }
    if (node.attributes && typeof node.attributes.get === 'function') {
      const val = node.attributes.get(name);
      if (val !== null && val !== undefined) return String(val);
    }
    if (name === 'role' && typeof node.role === 'string') {
      return node.role;
    }
    if (name.startsWith('data-') && node.dataset && typeof node.dataset === 'object') {
      const camel = name.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
      if (node.dataset[camel] !== undefined && node.dataset[camel] !== null) {
        return String(node.dataset[camel]);
      }
    }
    if (
      Object.prototype.hasOwnProperty.call(node, name) &&
      node[name] !== undefined &&
      node[name] !== null
    ) {
      return String(node[name]);
    }
    return null;
  };

  const hasAttr = (node, name) => {
    if (!node || typeof node !== 'object') return false;
    if (typeof node.hasAttribute === 'function') {
      try {
        if (node.hasAttribute(name)) return true;
      } catch (_err) {
        // ignore
      }
    }
    return readAttr(node, name) !== null;
  };

  const readClassString = (node) => {
    if (!node || typeof node !== 'object') return '';
    if (typeof node.className === 'string') return node.className;
    const attrCls = readAttr(node, 'class');
    return typeof attrCls === 'string' ? attrCls : '';
  };

  const readClassSet = (node) => {
    const cls = readClassString(node).trim();
    if (!cls) return null;
    return new Set(cls.split(/\s+/).filter(Boolean));
  };

  const isOwnOrOverlayNode = (el) => {
    if (!el || typeof el !== 'object') return false;
    if (el.id === 'castrun-topbar-capsule-root' || el.id === 'castrun-topbar-capsule-portal') {
      return true;
    }
    if (readAttr(el, 'data-castrun-overlay') === 'true') {
      return true;
    }
    return false;
  };

  const getRect = (el) => {
    if (!el || typeof el.getBoundingClientRect !== 'function') {
      return null;
    }
    try {
      const rect = el.getBoundingClientRect();
      return rect && typeof rect === 'object' ? rect : null;
    } catch (_err) {
      return null;
    }
  };

  const isCandidateVisible = (el) => {
    if (!el) return false;
    if (hasAttr(el, 'hidden')) return false;
    const rect = getRect(el);
    if (rect) {
      const hasW = typeof rect.width === 'number' && Number.isFinite(rect.width);
      const hasH = typeof rect.height === 'number' && Number.isFinite(rect.height);
      if ((hasW && rect.width <= 0) || (hasH && rect.height <= 0)) {
        return false;
      }
    }
    return true;
  };

  const passesTopbarGeometry = (el) => {
    if (!isCandidateVisible(el)) return false;
    const rect = getRect(el);
    if (!rect) {
      return true;
    }
    const hasNonZeroBox =
      (typeof rect.width === 'number' && Number.isFinite(rect.width) && rect.width > 0) ||
      (typeof rect.height === 'number' && Number.isFinite(rect.height) && rect.height > 0);
    if (!hasNonZeroBox) {
      return false;
    }
    if (typeof rect.top === 'number' && Number.isFinite(rect.top)) {
      if (rect.top < -4 || rect.top > 48) {
        return false;
      }
    }
    if (typeof rect.height === 'number' && Number.isFinite(rect.height)) {
      if (rect.height < 16 || rect.height > 68) {
        return false;
      }
    }
    if (vw > 0) {
      if (typeof rect.left === 'number' && Number.isFinite(rect.left) && rect.left < -8) {
        return false;
      }
      if (typeof rect.right === 'number' && Number.isFinite(rect.right) && rect.right > vw + 8) {
        return false;
      }
    }
    return true;
  };

  const matchesSingleForbiddenNode = (node) => {
    if (!node || typeof node !== 'object') return false;
    const testId = String(readAttr(node, 'data-testid') || '').trim().toLowerCase();
    if (testId) {
      if (
        testId === 'aux-pane' ||
        testId === 'side-panel' ||
        testId === 'right-sidebar' ||
        testId.includes('file-viewer') ||
        testId.includes('file-preview') ||
        testId.includes('file-browser')
      ) {
        return true;
      }
    }
    const role = String(readAttr(node, 'role') || '').trim().toLowerCase();
    if (role === 'dialog' || role === 'tabpanel') {
      return true;
    }
    if (
      hasAttr(node, 'data-side-panel-open') ||
      hasAttr(node, 'data-aux-pane-open') ||
      hasAttr(node, 'data-side-panel-strip') ||
      hasAttr(node, 'data-side-panel-body') ||
      hasAttr(node, 'data-radix-popper-content-wrapper') ||
      hasAttr(node, 'data-base-ui-portal')
    ) {
      return true;
    }
    const classes = readClassSet(node);
    if (classes) {
      if (classes.has('editor-group-container') || classes.has('editor-actions')) {
        return true;
      }
      if (
        classes.has('part') &&
        (classes.has('auxiliarybar') ||
          classes.has('sidebar') ||
          classes.has('panel') ||
          classes.has('editor') ||
          classes.has('statusbar'))
      ) {
        return true;
      }
    }
    return false;
  };

  const hasForbiddenAncestor = (el) => {
    if (!el || typeof el !== 'object') return true;
    if (typeof el.closest === 'function') {
      try {
        if (el.closest(FORBIDDEN_ANCESTOR_SELECTOR)) {
          return true;
        }
      } catch (_err) {
        // fall through to manual ancestor walk
      }
    }
    let cur = el;
    let depth = 0;
    while (cur && depth < 64) {
      if (matchesSingleForbiddenNode(cur)) {
        return true;
      }
      cur = cur.parentElement || cur.parentNode || null;
      depth += 1;
    }
    return false;
  };

  const queryAllRaw = (selector) => {
    if (!doc) return [];
    const results = [];
    const seen = new Set();
    if (typeof doc.querySelectorAll === 'function') {
      try {
        const nodes = doc.querySelectorAll(selector);
        if (nodes && nodes.length > 0) {
          for (const node of nodes) {
            if (node && !seen.has(node)) {
              seen.add(node);
              results.push(node);
            }
          }
        }
      } catch (_err) {
        // fall through
      }
    }
    if (results.length === 0 && typeof doc.querySelector === 'function') {
      try {
        const single = doc.querySelector(selector);
        if (single && !seen.has(single)) {
          seen.add(single);
          results.push(single);
        }
      } catch (_err) {
        // ignore
      }
    }
    return results;
  };

  const isDescendantOrSelf = (target, root) => {
    if (!target || !root) return false;
    if (target === root) return true;
    if (typeof root.contains === 'function') {
      try {
        if (root.contains(target)) return true;
      } catch (_err) {
        // fall through
      }
    }
    let cur = target.parentElement || target.parentNode || null;
    let depth = 0;
    while (cur && depth < 64) {
      if (cur === root) return true;
      cur = cur.parentElement || cur.parentNode || null;
      depth += 1;
    }
    return false;
  };

  const sashEntries = [];
  for (const sashSel of [
    '[data-testid="aux-pane-split"] > [data-split-sash="true"]',
    '[data-testid="side-panel-sash"]',
    '[data-testid="aux-pane-sash"]',
  ]) {
    for (const sashNode of queryAllRaw(sashSel)) {
      if (!sashNode || hasAttr(sashNode, 'hidden')) continue;
      const sRect = getRect(sashNode);
      if (sRect) {
        const sHasW = typeof sRect.width === 'number' && Number.isFinite(sRect.width);
        const sHasH = typeof sRect.height === 'number' && Number.isFinite(sRect.height);
        if (sHasH && sRect.height <= 0 && (!sHasW || sRect.width <= 0)) {
          continue;
        }
      }
      const sashParent = sashNode.parentElement || sashNode.parentNode || null;
      const auxPanes = [];
      if (sashParent && sashParent.children) {
        const kids = Array.isArray(sashParent.children)
          ? sashParent.children
          : Array.from(sashParent.children);
        const idx = kids.findIndex((ch) => isDescendantOrSelf(sashNode, ch));
        if (idx >= 0) {
          for (let i = idx + 1; i < kids.length; i += 1) {
            if (kids[i]) auxPanes.push(kids[i]);
          }
        }
      }
      let nextSib = sashNode.nextElementSibling || null;
      while (nextSib) {
        if (!auxPanes.includes(nextSib)) auxPanes.push(nextSib);
        nextSib = nextSib.nextElementSibling || null;
      }
      sashEntries.push({
        node: sashNode,
        rect: sRect,
        parent: sashParent,
        auxPanes,
      });
    }
  }

  const splitRoots = queryAllRaw('[data-testid="aux-pane-split"]');

  const isExcludedBySash = (el) => {
    if (sashEntries.length === 0 || !el) return false;
    const rect = getRect(el);
    for (const entry of sashEntries) {
      for (const pane of entry.auxPanes) {
        if (isDescendantOrSelf(el, pane)) {
          return true;
        }
      }
      const sashLeft =
        entry.rect && typeof entry.rect.left === 'number' && Number.isFinite(entry.rect.left)
          ? entry.rect.left
          : null;
      if (sashLeft !== null && rect && typeof rect.left === 'number' && Number.isFinite(rect.left)) {
        if (rect.left >= sashLeft - 4) {
          if (typeof rect.top === 'number' && Number.isFinite(rect.top) && rect.top > 44) {
            return true;
          }
          if (entry.parent && isDescendantOrSelf(el, entry.parent)) {
            return true;
          }
          for (const splitRoot of splitRoots) {
            if (isDescendantOrSelf(el, splitRoot)) {
              return true;
            }
          }
        }
      }
    }
    return false;
  };

  const isContainerTitlebarNode = (node) => {
    const cls = readClassString(node);
    return cls.includes('@container/titlebar');
  };

  const isMonacoTitlebarNode = (node) => {
    const classes = readClassSet(node);
    return Boolean(classes && classes.has('part') && classes.has('titlebar'));
  };

  const findTitlebarRoot = (el) => {
    let cur = el;
    let depth = 0;
    while (cur && depth < 32) {
      if (isContainerTitlebarNode(cur) || isMonacoTitlebarNode(cur)) {
        return cur;
      }
      cur = cur.parentElement || cur.parentNode || null;
      depth += 1;
    }
    return null;
  };

  const passesContainerTitlebarWidth = (el, matchedAsContainerTitlebar = false) => {
    let barNode = matchedAsContainerTitlebar ? el : null;
    if (!barNode) {
      let cur = el;
      let depth = 0;
      while (cur && depth < 32) {
        if (isContainerTitlebarNode(cur)) {
          barNode = cur;
          break;
        }
        cur = cur.parentElement || cur.parentNode || null;
        depth += 1;
      }
    }
    if (!barNode) return true;
    if (!passesTopbarGeometry(barNode)) return false;
    if (vw > 0) {
      const barRect = getRect(barNode);
      if (barRect && typeof barRect.width === 'number' && Number.isFinite(barRect.width)) {
        if (barRect.width < 240) {
          return false;
        }
        // When both left navigation sidebar and right aux sidebar are open in Antigravity Desktop
        // (e.g. 270px left + 750px right in an 1800px window), the main conversation titlebar can
        // legitimately narrow below 50% of viewport width (~43%) while remaining on the left/center.
        // Still reject narrow right-hand auxiliary/preview bars positioned in the right half.
        if (barRect.width < vw * 0.5) {
          const barLeft =
            typeof barRect.left === 'number' && Number.isFinite(barRect.left) ? barRect.left : 0;
          if (barLeft >= vw * 0.45) {
            return false;
          }
        }
      }
    }
    return true;
  };

  const scoreCandidate = (el, selectorIndex, matchedAsContainerTitlebar = false) => {
    const barRoot = matchedAsContainerTitlebar ? el : findTitlebarRoot(el);
    const elRect = getRect(el);
    const barRect = barRoot ? getRect(barRoot) : null;
    const parent = el.parentElement || el.parentNode || null;
    const parentTag = parent ? String(parent.tagName || '').toUpperCase() : '';
    const parentRect =
      !barRect && parent && parentTag !== 'BODY' && parentTag !== 'HTML' ? getRect(parent) : null;
    const refRect = barRect || parentRect || elRect;

    const top =
      refRect && typeof refRect.top === 'number' && Number.isFinite(refRect.top)
        ? refRect.top
        : elRect && typeof elRect.top === 'number' && Number.isFinite(elRect.top)
          ? elRect.top
          : 0;
    const barW =
      refRect && typeof refRect.width === 'number' && Number.isFinite(refRect.width)
        ? refRect.width
        : 0;
    const elW =
      elRect && typeof elRect.width === 'number' && Number.isFinite(elRect.width)
        ? elRect.width
        : 0;
    return {
      top,
      width: Math.max(barW, elW),
      selectorIndex,
    };
  };

  const compareCandidateScores = (a, b) => {
    if (a.score.top !== b.score.top) {
      return a.score.top - b.score.top;
    }
    if (a.score.width !== b.score.width) {
      return b.score.width - a.score.width;
    }
    return a.score.selectorIndex - b.score.selectorIndex;
  };

  const isUsablePeerCapsule = (el) => {
    if (!el || isOwnOrOverlayNode(el)) return false;
    const parent = el.parentElement || el.parentNode || null;
    if (!parent) return false;
    const parentTag = String(parent.tagName || '').toUpperCase();
    // Ignore floating portals attached directly to body/html; only anchor next to in-flow bar peers.
    if (parentTag === 'BODY' || parentTag === 'HTML') return false;
    if (hasForbiddenAncestor(el) || isExcludedBySash(el) || isExcludedBySash(parent)) {
      return false;
    }
    if (!passesTopbarGeometry(el) || !passesTopbarGeometry(parent)) {
      return false;
    }
    if (!passesContainerTitlebarWidth(el, false)) {
      return false;
    }
    return true;
  };

  const peerSelectors =
    typeof PEER_CAPSULE_SELECTORS !== 'undefined' && Array.isArray(PEER_CAPSULE_SELECTORS)
      ? PEER_CAPSULE_SELECTORS
      : [
          '#ag-usage-monitor-capsule',
          '.wm-capsule-host',
          '[data-ag-overlay-host="1"]',
          '#usage-monitor-capsule-root',
        ];

  const peerCandidates = [];
  for (let i = 0; i < peerSelectors.length; i += 1) {
    const selector = peerSelectors[i];
    for (const peerEl of queryAllRaw(selector)) {
      if (!isUsablePeerCapsule(peerEl)) continue;
      peerCandidates.push({
        el: peerEl,
        selector,
        score: scoreCandidate(peerEl, i, false),
      });
    }
  }

  if (peerCandidates.length > 0) {
    peerCandidates.sort(compareCandidateScores);
    const bestPeer = peerCandidates[0];
    const container = bestPeer.el.parentElement || bestPeer.el.parentNode || null;
    if (container) {
      return {
        strategy: 'relative_to_usage',
        relation: pos === 'after_usage' ? 'after' : 'before',
        anchor: bestPeer.el,
        container,
        fixed: false,
        selector: bestPeer.selector,
      };
    }
  }

  const activeTitlebarSelectors = isIdeHost
    ? IDE_TITLEBAR_SELECTORS
    : isAgDesktopHost
      ? AG_DESKTOP_TITLEBAR_SELECTORS
      : COMPAT_TITLEBAR_SELECTORS;

  const titlebarCandidates = [];
  for (let i = 0; i < activeTitlebarSelectors.length; i += 1) {
    const selector = activeTitlebarSelectors[i];
    const isContainerSel = selector === '[class*="@container/titlebar"]';
    const isControlsSel = selector.endsWith('.window-controls-container');

    for (const el of queryAllRaw(selector)) {
      if (!el || isOwnOrOverlayNode(el)) continue;
      if (hasForbiddenAncestor(el) || isExcludedBySash(el)) continue;
      if (!passesTopbarGeometry(el)) continue;
      if (!passesContainerTitlebarWidth(el, isContainerSel)) continue;
      if (isControlsSel) {
        const parent = el.parentElement || el.parentNode || null;
        if (!parent || hasForbiddenAncestor(parent) || isExcludedBySash(parent)) continue;
        if (!passesTopbarGeometry(parent)) continue;
      }
      titlebarCandidates.push({
        el,
        selector,
        isContainerSel,
        isControlsSel,
        score: scoreCandidate(el, i, isContainerSel),
      });
    }
  }

  if (titlebarCandidates.length > 0) {
    titlebarCandidates.sort(compareCandidateScores);
    const chosen = titlebarCandidates[0];
    const el = chosen.el;
    const selector = chosen.selector;

    if (chosen.isContainerSel) {
      let targetContainer = el;
      let explicitRight = null;
      if (typeof el.querySelector === 'function') {
        const innerSelectors = [
          ':scope > [data-testid="pane-titlebar-toolbar"]',
          ':scope > div.shrink-0',
          '[data-testid="pane-titlebar-toolbar"]',
        ];
        for (const innerSel of innerSelectors) {
          let candidateRight = null;
          try {
            candidateRight = el.querySelector(innerSel);
          } catch (_err) {
            candidateRight = null;
          }
          if (
            candidateRight &&
            !isOwnOrOverlayNode(candidateRight) &&
            !hasForbiddenAncestor(candidateRight) &&
            !isExcludedBySash(candidateRight) &&
            passesTopbarGeometry(candidateRight)
          ) {
            explicitRight = candidateRight;
            break;
          }
        }
      }
      const rawChildren = Array.isArray(el.children)
        ? el.children
        : Array.from(el.children || []);
      const children = rawChildren.filter(
        (ch) =>
          ch &&
          !isOwnOrOverlayNode(ch) &&
          !hasForbiddenAncestor(ch) &&
          !isExcludedBySash(ch) &&
          isCandidateVisible(ch)
      );
      const firstChild = children[0] || null;
      const fallbackRight =
        children.length > 1 && passesTopbarGeometry(children[children.length - 1])
          ? children[children.length - 1]
          : null;
      const rightGroup = explicitRight || fallbackRight;
      if (rightGroup && rightGroup !== firstChild) {
        targetContainer = rightGroup;
      }
      return {
        strategy: 'titlebar_container',
        relation: pos === 'after_usage' ? 'append' : 'prepend',
        anchor: targetContainer,
        container: targetContainer,
        fixed: false,
        selector,
      };
    }

    if (chosen.isControlsSel) {
      const parent = el.parentElement || el.parentNode || null;
      if (parent) {
        return {
          strategy: 'titlebar_container',
          relation: 'before',
          anchor: el,
          container: parent,
          fixed: false,
          selector,
        };
      }
    }

    return {
      strategy: 'titlebar_container',
      relation: pos === 'after_usage' ? 'append' : 'prepend',
      anchor: el,
      container: el,
      fixed: false,
      selector,
    };
  }

  return {
    strategy: 'unmounted_wait',
    relation: 'none',
    anchor: null,
    container: null,
    fixed: false,
    selector: null,
    reason: 'no_valid_titlebar',
  };
}
