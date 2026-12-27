/**
 * Builds a self-contained, zero-dependency IIFE string for CDP injection into
 * Electron/IDE renderer windows. Mounts a Shadow DOM topbar capsule, 360px
 * hover popover (with 38px mini pixel office bar and 4s kill-confirm lock),
 * context menu, host theme detection, and clean update/unmount hooks.
 */

import {
  BUILTIN_ROLE_ALIASES,
  CAPSULE_MESSAGES,
  DEFAULT_CAPSULE_CONFIG,
  PEER_CAPSULE_SELECTORS,
  TITLEBAR_SELECTORS,
  USAGE_MONITOR_SELECTOR,
  VALID_SLOTS,
  WORKER_COLORS,
  computeCapsuleViewModel,
  createHoverController,
  formatElapsed,
  mapTaskStatusBubble,
  normalizeOverlayLocale,
  resolveAnchorPlacement,
  resolveOverlayLocale,
  resolveOverlayRoleLabel,
  resolveWorkerColor,
  tCapsule,
} from './capsule-state.mjs';

export const ROOT_ELEMENT_ID = 'castrun-topbar-capsule-root';
export const PORTAL_ELEMENT_ID = 'castrun-topbar-capsule-portal';
export const RPC_BINDING_NAME = '__castrunOverlayRpc';
export const UPDATE_HOOK_NAME = '__castrunOverlayUpdate';
export const UNMOUNT_HOOK_NAME = '__castrunOverlayUnmount';
export const REVEAL_HOOK_NAME = '__castrunOverlayRevealPanel';

const STYLESHEET = `
:host {
  all: initial;
  display: inline-flex;
  align-items: center;
  flex-shrink: 0;
  position: relative;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", sans-serif;
  font-size: 12px;
  line-height: 1.3;
  color: var(--cr-fg, #e2e8f0);
  -webkit-app-region: no-drag;
  app-region: no-drag;
  user-select: none;
  box-sizing: border-box;
  margin: 0 4px;
  vertical-align: middle;
}
:host([data-portal="true"]) {
  position: fixed;
  top: 0;
  left: 0;
  width: 0;
  height: 0;
  margin: 0;
  padding: 0;
  overflow: visible;
  pointer-events: none;
  z-index: 2147483647;
}
:host([data-theme="light"]) {
  --cr-bg: rgba(255, 255, 255, 0.94);
  --cr-pill-bg: rgba(15, 23, 42, 0.08);
  --cr-pill-bg-hover: rgba(15, 23, 42, 0.14);
  --cr-pill-border: rgba(15, 23, 42, 0.24);
  --cr-fg: #1e293b;
  --cr-muted: #475569;
  --cr-popover-bg: #ffffff;
  --cr-popover-border: rgba(15, 23, 42, 0.16);
  --cr-surface: rgba(15, 23, 42, 0.05);
  --cr-surface-hover: rgba(15, 23, 42, 0.09);
  --cr-shadow: 0 12px 30px rgba(15, 23, 42, 0.16), 0 2px 8px rgba(15, 23, 42, 0.08);
  --cr-floor: rgba(15, 23, 42, 0.12);
}
:host([data-theme="dark"]) {
  --cr-bg: rgba(24, 24, 27, 0.92);
  --cr-pill-bg: rgba(255, 255, 255, 0.08);
  --cr-pill-bg-hover: rgba(255, 255, 255, 0.14);
  --cr-pill-border: rgba(255, 255, 255, 0.14);
  --cr-fg: #e2e8f0;
  --cr-muted: #94a3b8;
  --cr-popover-bg: #18181b;
  --cr-popover-border: rgba(255, 255, 255, 0.12);
  --cr-surface: rgba(255, 255, 255, 0.05);
  --cr-surface-hover: rgba(255, 255, 255, 0.1);
  --cr-shadow: 0 14px 34px rgba(0, 0, 0, 0.48), 0 2px 8px rgba(0, 0, 0, 0.32);
  --cr-floor: rgba(255, 255, 255, 0.14);
}
* {
  box-sizing: border-box;
  -webkit-app-region: no-drag;
  app-region: no-drag;
}
.cr-capsule {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  height: 24px;
  padding: 0 8px;
  border-radius: 999px;
  border: none;
  background: var(--cr-pill-bg);
  color: var(--cr-fg);
  font-size: 11px;
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  outline: none;
  transition: background-color 120ms ease, color 120ms ease;
}
.cr-capsule:hover {
  background: var(--cr-pill-bg-hover);
}
.cr-capsule.is-icon {
  width: 28px;
  min-width: 28px;
  padding: 0;
  background: transparent;
}
.cr-capsule.is-icon:hover {
  background: var(--cr-pill-bg-hover);
}
.cr-capsule.tone-active {
  background: rgba(59, 130, 246, 0.14);
}
.cr-capsule.tone-active:hover {
  background: rgba(59, 130, 246, 0.22);
}
.cr-capsule.tone-warn {
  background: rgba(245, 158, 11, 0.16);
}
.cr-capsule.tone-warn:hover {
  background: rgba(245, 158, 11, 0.24);
}
.cr-capsule.tone-needs-input {
  background: rgba(245, 158, 11, 0.18);
}
.cr-capsule.tone-needs-input:hover {
  background: rgba(245, 158, 11, 0.26);
}
.cr-capsule.tone-bad {
  background: rgba(239, 68, 68, 0.16);
}
.cr-capsule.tone-bad:hover {
  background: rgba(239, 68, 68, 0.24);
}
.cr-logo {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 15px;
  height: 15px;
  flex-shrink: 0;
}
.cr-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #3b82f6;
  flex-shrink: 0;
}
.cr-dot.is-pulsing {
  animation: cr-pulse 1.8s ease-in-out infinite;
}
.cr-dot.tone-warn { background: #f59e0b; animation: none; }
.cr-dot.tone-needs-input { background: #f59e0b; }
.cr-dot.tone-needs-input.is-pulsing { animation: cr-pulse 1.5s ease-in-out infinite; }
.cr-dot.tone-bad { background: #ef4444; animation: none; }
.cr-badge {
  position: absolute;
  top: 2px;
  right: 2px;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  border: 1.5px solid var(--cr-popover-bg);
  pointer-events: none;
}
.cr-badge.tone-warn { background: #f59e0b; }
.cr-badge.tone-needs-input { background: #f59e0b; }
.cr-badge.tone-needs-input.is-pulsing { animation: cr-pulse 1.5s ease-in-out infinite; }
.cr-badge.tone-bad { background: #ef4444; }
.cr-segments {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.cr-sep {
  opacity: 0.45;
}
.cr-seg-warn { color: #f59e0b; }
.cr-seg-needs-input { color: #f59e0b; font-weight: 600; }
.cr-seg-bad { color: #ef4444; }
.cr-seg-info { color: #38bdf8; }

.cr-popover {
  position: fixed;
  width: 360px;
  max-width: calc(100vw - 16px);
  border-radius: 10px;
  border: 1px solid var(--cr-popover-border);
  background: var(--cr-popover-bg);
  color: var(--cr-fg);
  box-shadow: var(--cr-shadow);
  z-index: 2147483001;
  overflow: hidden;
  display: none;
  flex-direction: column;
  pointer-events: auto;
}
.cr-popover.is-open {
  display: flex;
}
.cr-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 9px 11px;
  border-bottom: 1px solid var(--cr-popover-border);
}
.cr-header-left {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.cr-title {
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.01em;
}
.cr-chip {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 1px 6px;
  border-radius: 999px;
  font-size: 10px;
  font-weight: 500;
  background: var(--cr-surface);
  color: var(--cr-muted);
  max-width: 110px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cr-chip.is-warn {
  background: rgba(245, 158, 11, 0.16);
  color: #f59e0b;
}
.cr-chip.is-lock {
  background: rgba(56, 189, 248, 0.15);
  color: #38bdf8;
}
.cr-header-right {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}
.cr-icon-btn,
.cr-link-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  height: 26px;
  border-radius: 6px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--cr-muted);
  font-size: 11px;
  cursor: pointer;
  padding: 0 6px;
  transition: background-color 120ms ease, color 120ms ease;
}
.cr-icon-btn {
  width: 26px;
  min-width: 26px;
  padding: 0;
}
.cr-icon-btn svg {
  width: 16px;
  height: 16px;
  display: block;
  flex-shrink: 0;
}
.cr-icon-btn:hover,
.cr-link-btn:hover {
  background: var(--cr-surface-hover);
  color: var(--cr-fg);
}
.cr-link-btn {
  color: #60a5fa;
  font-weight: 500;
}

.cr-mini-office {
  position: relative;
  height: 38px;
  min-height: 38px;
  max-height: 38px;
  display: flex;
  align-items: flex-end;
  gap: 6px;
  padding: 4px 10px 5px;
  background: var(--cr-surface);
  border-bottom: 1px solid var(--cr-popover-border);
  overflow-x: auto;
  overflow-y: hidden;
}
.cr-mini-office::after {
  content: "";
  position: absolute;
  left: 8px;
  right: 8px;
  bottom: 4px;
  height: 1px;
  background: var(--cr-floor);
  pointer-events: none;
}
.cr-agent {
  position: relative;
  z-index: 1;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 28px;
  padding: 2px 6px 2px 4px;
  border-radius: 6px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--cr-fg);
  cursor: pointer;
  flex-shrink: 0;
}
.cr-agent:hover {
  background: var(--cr-surface-hover);
  border-color: var(--cr-pill-border);
}
.cr-agent.is-empty {
  cursor: default;
  opacity: 0.78;
}
.cr-agent.is-empty:hover {
  background: transparent;
  border-color: transparent;
}
.cr-pixel-sprite {
  width: 14px;
  height: 16px;
  image-rendering: pixelated;
  flex-shrink: 0;
}
.cr-mini-office[data-motion="normal"] .cr-agent[data-status="running"] .cr-pixel-sprite {
  animation: cr-bob 0.65s steps(2, end) infinite;
}
.cr-mini-office[data-motion="eco"] .cr-agent[data-status="running"] .cr-pixel-sprite {
  animation: cr-bob 1.8s steps(2, end) infinite;
}
.cr-mini-office[data-motion="static"] .cr-pixel-sprite {
  animation: none !important;
}
.cr-bubble {
  font-size: 10px;
  line-height: 1;
  padding: 2px 4px;
  border-radius: 4px;
  background: var(--cr-popover-bg);
  border: 1px solid var(--cr-pill-border);
  color: var(--cr-muted);
  white-space: nowrap;
}
.cr-agent[data-status="running"] .cr-bubble { color: #60a5fa; border-color: rgba(59, 130, 246, 0.35); }
.cr-agent[data-status="needs_input"] .cr-bubble { color: #f59e0b; border-color: rgba(245, 158, 11, 0.5); }
.cr-agent[data-status="failed"] .cr-bubble { color: #f87171; border-color: rgba(239, 68, 68, 0.45); }
.cr-agent[data-status="queued"] .cr-bubble { color: #fbbf24; border-color: rgba(245, 158, 11, 0.35); }

.cr-needs-input-section {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 11px;
  background: rgba(245, 158, 11, 0.1);
  border-bottom: 1px solid rgba(245, 158, 11, 0.28);
}
.cr-needs-input-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.cr-needs-input-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  font-weight: 600;
  color: #f59e0b;
}
.cr-needs-input-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 18px;
  height: 16px;
  padding: 0 5px;
  border-radius: 999px;
  background: rgba(245, 158, 11, 0.2);
  color: #f59e0b;
  font-size: 10px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.cr-needs-input-list {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.cr-needs-input-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  width: 100%;
  padding: 6px 8px;
  border-radius: 6px;
  border: 1px solid rgba(245, 158, 11, 0.32);
  background: var(--cr-popover-bg);
  color: var(--cr-fg);
  text-align: left;
  cursor: pointer;
  transition: background-color 120ms ease, border-color 120ms ease;
}
.cr-needs-input-item:hover {
  background: var(--cr-surface-hover);
  border-color: rgba(245, 158, 11, 0.6);
}
.cr-needs-input-item-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.cr-needs-input-item-label {
  font-size: 11px;
  font-weight: 600;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cr-needs-input-cta {
  font-size: 10px;
  font-weight: 600;
  color: #f59e0b;
  flex-shrink: 0;
}
.cr-needs-input-question {
  font-size: 11px;
  color: var(--cr-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.cr-runs {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 9px 11px;
  max-height: 220px;
  overflow-y: auto;
}
.cr-runs-empty {
  padding: 10px 4px;
  text-align: center;
  color: var(--cr-muted);
  font-size: 11px;
}
.cr-run-card {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 7px 8px;
  border-radius: 7px;
  background: var(--cr-surface);
  border: 1px solid transparent;
}
.cr-run-card:hover {
  border-color: var(--cr-pill-border);
}
.cr-run-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  border: none;
  background: transparent;
  color: inherit;
  padding: 0;
  width: 100%;
  text-align: left;
  cursor: pointer;
}
.cr-run-name {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  font-weight: 500;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cr-run-meta {
  font-size: 10px;
  color: var(--cr-muted);
  flex-shrink: 0;
  font-variant-numeric: tabular-nums;
}
.cr-task-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.cr-task-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 6px;
  border-radius: 5px;
  border: 1px solid var(--cr-pill-border);
  background: var(--cr-popover-bg);
  color: var(--cr-fg);
  font-size: 10px;
  cursor: pointer;
  max-width: 100%;
}
.cr-task-chip:hover {
  background: var(--cr-surface-hover);
}
.cr-worker-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  flex-shrink: 0;
}

.cr-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 8px 11px;
  border-top: 1px solid var(--cr-popover-border);
  background: var(--cr-surface);
}
.cr-actions-group {
  display: flex;
  align-items: center;
  gap: 6px;
}
.cr-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  height: 26px;
  padding: 0 8px;
  border-radius: 6px;
  border: 1px solid var(--cr-pill-border);
  background: var(--cr-popover-bg);
  color: var(--cr-fg);
  font-size: 11px;
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
}
.cr-btn:hover:not(:disabled) {
  background: var(--cr-surface-hover);
}
.cr-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.cr-btn.is-warn {
  border-color: rgba(245, 158, 11, 0.55);
  color: #f59e0b;
}
.cr-btn.is-danger {
  border-color: rgba(239, 68, 68, 0.5);
  color: #f87171;
}
.cr-btn.is-danger-armed {
  background: #dc2626;
  border-color: #dc2626;
  color: #ffffff;
}
.cr-btn.is-copied {
  border-color: rgba(34, 197, 94, 0.55);
  color: #22c55e;
}

.cr-context-menu {
  position: fixed;
  min-width: 148px;
  padding: 4px;
  border-radius: 8px;
  border: 1px solid var(--cr-popover-border);
  background: var(--cr-popover-bg);
  color: var(--cr-fg);
  box-shadow: var(--cr-shadow);
  z-index: 2147483002;
  display: none;
  flex-direction: column;
  gap: 2px;
  pointer-events: auto;
}
.cr-context-menu.is-open {
  display: flex;
}
.cr-menu-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  padding: 6px 8px;
  border: none;
  border-radius: 5px;
  background: transparent;
  color: var(--cr-fg);
  font-size: 11px;
  text-align: left;
  cursor: pointer;
}
.cr-menu-item:hover {
  background: var(--cr-surface-hover);
}

@keyframes cr-pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.4; }
}
@keyframes cr-bob {
  0% { transform: translateY(0); }
  50% { transform: translateY(-2px); }
  100% { transform: translateY(0); }
}
`;

export function buildInjectScript(initialOptions = {}) {
  const safeInit = JSON.stringify({
    snapshot: initialOptions.snapshot || null,
    config: initialOptions.config || null,
    origin: initialOptions.origin || null,
    hostId: initialOptions.hostId || null,
  });

  const sharedRuntime = [
    `const WORKER_COLORS = ${JSON.stringify(WORKER_COLORS)};`,
    `const VALID_SLOTS = ${JSON.stringify(VALID_SLOTS)};`,
    `const CAPSULE_MESSAGES = ${JSON.stringify(CAPSULE_MESSAGES)};`,
    `const BUILTIN_ROLE_ALIASES = ${JSON.stringify(BUILTIN_ROLE_ALIASES)};`,
    `const DEFAULT_CAPSULE_CONFIG = ${JSON.stringify(DEFAULT_CAPSULE_CONFIG)};`,
    `const USAGE_MONITOR_SELECTOR = ${JSON.stringify(USAGE_MONITOR_SELECTOR)};`,
    `const PEER_CAPSULE_SELECTORS = ${JSON.stringify(PEER_CAPSULE_SELECTORS)};`,
    `const TITLEBAR_SELECTORS = ${JSON.stringify(TITLEBAR_SELECTORS)};`,
    formatElapsed.toString(),
    resolveWorkerColor.toString(),
    normalizeOverlayLocale.toString(),
    resolveOverlayLocale.toString(),
    tCapsule.toString(),
    resolveOverlayRoleLabel.toString(),
    mapTaskStatusBubble.toString(),
    computeCapsuleViewModel.toString(),
    createHoverController.toString(),
    resolveAnchorPlacement.toString(),
  ].join('\n');

  return `(() => {
  'use strict';
  const ROOT_ID = ${JSON.stringify(ROOT_ELEMENT_ID)};
  const PORTAL_ID = ${JSON.stringify(PORTAL_ELEMENT_ID)};
  const RPC_NAME = ${JSON.stringify(RPC_BINDING_NAME)};
  const UPDATE_NAME = ${JSON.stringify(UPDATE_HOOK_NAME)};
  const UNMOUNT_NAME = ${JSON.stringify(UNMOUNT_HOOK_NAME)};
  const REVEAL_NAME = ${JSON.stringify(REVEAL_HOOK_NAME)};
  const INITIAL_OPTIONS = ${safeInit};
  const CSS_TEXT = ${JSON.stringify(STYLESHEET)};

  ${sharedRuntime}

  if (typeof window === 'undefined' || typeof document === 'undefined') {
    return;
  }

  if (typeof window[UNMOUNT_NAME] === 'function') {
    try {
      window[UNMOUNT_NAME]();
    } catch (_err) {
      // ignore previous unmount errors
    }
  }

  const existing = document.getElementById ? document.getElementById(ROOT_ID) : null;
  if (existing && existing.parentNode) {
    existing.parentNode.removeChild(existing);
  }
  const existingPortal = document.getElementById ? document.getElementById(PORTAL_ID) : null;
  if (existingPortal && existingPortal.parentNode) {
    existingPortal.parentNode.removeChild(existingPortal);
  }

  function readHostLanguage() {
    const nav = typeof window.navigator === 'object' && window.navigator
      ? window.navigator
      : globalThis.navigator;
    if (!nav) return '';
    if (Array.isArray(nav.languages) && nav.languages.length > 0 && nav.languages[0]) {
      return String(nav.languages[0]);
    }
    return typeof nav.language === 'string' ? nav.language : '';
  }

  let currentSnapshot = INITIAL_OPTIONS.snapshot || { origin: INITIAL_OPTIONS.origin || 'local' };
  let currentConfig = INITIAL_OPTIONS.config || null;
  let currentVm = computeCapsuleViewModel(currentSnapshot, currentConfig, {
    hostLang: readHostLanguage(),
  });
  let currentPlacement = null;
  let lastPayloadSignature = '';
  let contextMenuOpen = false;
  let lastMenuPos = { x: undefined, y: undefined };
  let copiedFeedback = false;
  let copiedTimer = null;
  let reconcileTimer = null;
  let unmounted = false;
  let revealInFlight = false;
  let lastWorkspaceHintSig = '';
  let routeSyncTimer = null;
  let origPushState = null;
  let origReplaceState = null;

  function t(key, params) {
    return tCapsule(currentVm.locale, key, params);
  }

  const host = document.createElement('div');
  host.id = ROOT_ID;
  host.setAttribute('data-castrun-overlay', 'true');
  host.style.webkitAppRegion = 'no-drag';

  const shadow = host.attachShadow({ mode: 'open' });
  const styleEl = document.createElement('style');
  styleEl.textContent = CSS_TEXT;
  shadow.appendChild(styleEl);

  const portalHost = document.createElement('div');
  portalHost.id = PORTAL_ID;
  portalHost.setAttribute('data-castrun-overlay', 'true');
  portalHost.setAttribute('data-portal', 'true');
  portalHost.style.position = 'fixed';
  portalHost.style.top = '0';
  portalHost.style.left = '0';
  portalHost.style.width = '0';
  portalHost.style.height = '0';
  portalHost.style.overflow = 'visible';
  portalHost.style.pointerEvents = 'none';
  portalHost.style.zIndex = '2147483647';
  portalHost.style.webkitAppRegion = 'no-drag';

  const portalShadow = portalHost.attachShadow({ mode: 'open' });
  const portalStyleEl = document.createElement('style');
  portalStyleEl.textContent = CSS_TEXT;
  portalShadow.appendChild(portalStyleEl);

  const triggerBtn = document.createElement('button');
  triggerBtn.type = 'button';
  triggerBtn.className = 'cr-capsule';
  triggerBtn.setAttribute('aria-label', t('aria_capsule'));

  const popoverEl = document.createElement('div');
  popoverEl.className = 'cr-popover';
  popoverEl.setAttribute('role', 'dialog');
  popoverEl.setAttribute('aria-label', t('aria_popover'));

  const menuEl = document.createElement('div');
  menuEl.className = 'cr-context-menu';
  menuEl.setAttribute('role', 'menu');

  shadow.appendChild(triggerBtn);
  portalShadow.appendChild(popoverEl);
  portalShadow.appendChild(menuEl);

  function readHostWorkspaceHint() {
    const hint = {};
    try {
      const loc = typeof window.location === 'object' && window.location ? window.location : null;
      if (loc) {
        const pathname = String(loc.pathname || '');
        const convMatch = pathname.match(/\\/c\\/([0-9a-fA-F-]{8,})/);
        if (convMatch && convMatch[1]) {
          hint.conversationId = convMatch[1];
        }
        if (typeof URLSearchParams === 'function' && loc.search) {
          const proj = new URLSearchParams(loc.search).get('project');
          if (proj && proj.trim()) {
            hint.projectId = proj.trim();
          }
        }
      }
      if (typeof document.querySelector === 'function') {
        const crumb = document.querySelector('[data-testid="breadcrumb-segment"]');
        if (crumb) {
          const aria = typeof crumb.getAttribute === 'function'
            ? String(crumb.getAttribute('aria-label') || '').trim()
            : '';
          const text = String(crumb.textContent || '').trim();
          let label = '';
          if (aria) {
            label = aria.replace(/^(?:Project|Workspace|\\u9879\\u76ee|\\u5de5\\u4f5c\\u533a)\\s*[:\\uff1a]\\s*/i, '').trim();
          }
          if (!label && text) {
            label = text;
          }
          if (label) {
            hint.projectLabel = label;
          }
        }
      }
    } catch (_err) {
      // ignore host workspace hint inspection errors
    }
    return hint;
  }

  function callRpc(payload) {
    const fn = window[RPC_NAME];
    if (typeof fn !== 'function') {
      return false;
    }
    try {
      fn(JSON.stringify(payload));
      return true;
    } catch (_err) {
      return false;
    }
  }

  function parseColorLuminance(colorStr) {
    if (!colorStr || typeof colorStr !== 'string') return null;
    const str = colorStr.trim().toLowerCase();
    if (!str || str === 'transparent' || str === 'none') return null;
    const rgbMatch = str.match(
      /^rgba?\\(\\s*(\\d+(?:\\.\\d+)?)\\s*[,\\s]\\s*(\\d+(?:\\.\\d+)?)\\s*[,\\s]\\s*(\\d+(?:\\.\\d+)?)(?:\\s*[,\\/]\\s*(\\d*(?:\\.\\d+)?)(%)?)?/i
    );
    if (rgbMatch) {
      if (rgbMatch[4] !== undefined && rgbMatch[4] !== '') {
        let alpha = Number(rgbMatch[4]);
        if (rgbMatch[5] === '%') alpha /= 100;
        if (Number.isFinite(alpha) && alpha <= 0.05) return null;
      }
      const r = Number(rgbMatch[1]) / 255;
      const g = Number(rgbMatch[2]) / 255;
      const b = Number(rgbMatch[3]) / 255;
      return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    }
    const hexMatch = str.match(/^#([0-9a-f]{3}|[0-9a-f]{4}|[0-9a-f]{6}|[0-9a-f]{8})$/i);
    if (hexMatch) {
      let hex = hexMatch[1];
      if (hex.length === 3 || hex.length === 4) {
        if (hex.length === 4 && parseInt(hex[3] + hex[3], 16) <= 13) return null;
        hex = hex[0] + hex[0] + hex[1] + hex[1] + hex[2] + hex[2];
      } else if (hex.length === 8) {
        if (parseInt(hex.slice(6, 8), 16) <= 13) return null;
        hex = hex.slice(0, 6);
      }
      const r = parseInt(hex.slice(0, 2), 16) / 255;
      const g = parseInt(hex.slice(2, 4), 16) / 255;
      const b = parseInt(hex.slice(4, 6), 16) / 255;
      return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    }
    return null;
  }

  function detectExplicitThemeKind(elements) {
    const lightTokens = new Set(['light', 'vs', 'vs-light', 'vscode-light', 'hc-light', 'vscode-high-contrast-light']);
    const darkTokens = new Set(['dark', 'vs-dark', 'vscode-dark', 'hc-black', 'vscode-high-contrast']);
    for (const el of elements) {
      if (!el) continue;
      if (typeof el.getAttribute === 'function') {
        const vk = String(el.getAttribute('data-vscode-theme-kind') || '').trim().toLowerCase();
        if (vk) {
          if (vk.includes('light')) return 'light';
          if (vk.includes('dark') || vk.includes('high-contrast')) return 'dark';
        }
        const dt = String(el.getAttribute('data-theme') || el.getAttribute('data-color-mode') || '').trim().toLowerCase();
        if (dt === 'light' || dt.endsWith('-light')) return 'light';
        if (dt === 'dark' || dt.endsWith('-dark')) return 'dark';
      }
      if (typeof el.className === 'string' && el.className.trim()) {
        const tokens = el.className.trim().toLowerCase().split(/\\s+/);
        for (const tok of tokens) {
          if (lightTokens.has(tok)) return 'light';
          if (darkTokens.has(tok)) return 'dark';
        }
      }
    }
    return null;
  }

  function detectHostTheme() {
    let theme = 'dark';
    let hostFg = '';
    try {
      const docEl = document.documentElement;
      const body = document.body;
      const wb = typeof document.querySelector === 'function'
        ? document.querySelector('.monaco-workbench')
        : null;
      const parentEl = host.parentElement || null;
      const getCs = (el) => {
        if (!el || typeof window.getComputedStyle !== 'function') return null;
        try {
          return window.getComputedStyle(el);
        } catch (_err) {
          return null;
        }
      };
      const rootStyle = getCs(docEl);
      const bodyStyle = getCs(body);
      const wbStyle = getCs(wb);
      const parentStyle = getCs(parentEl);

      const readVar = (name) => {
        for (const cs of [wbStyle, bodyStyle, rootStyle]) {
          const val = cs && typeof cs.getPropertyValue === 'function'
            ? String(cs.getPropertyValue(name) || '').trim()
            : '';
          if (val) return val;
        }
        return '';
      };

      const explicitTheme = detectExplicitThemeKind([body, wb, docEl]);
      if (explicitTheme) {
        theme = explicitTheme;
      } else {
        const bgCandidates = [
          readVar('--vscode-titleBar-activeBackground'),
          readVar('--background'),
          readVar('--vscode-editor-background'),
          parentStyle && parentStyle.backgroundColor,
          wbStyle && wbStyle.backgroundColor,
          bodyStyle && bodyStyle.backgroundColor,
          rootStyle && rootStyle.backgroundColor,
        ];
        let detectedFromColor = false;
        for (const candidate of bgCandidates) {
          const lum = parseColorLuminance(candidate);
          if (lum !== null) {
            theme = lum > 0.5 ? 'light' : 'dark';
            detectedFromColor = true;
            break;
          }
        }
        if (!detectedFromColor && typeof window.matchMedia === 'function') {
          theme = window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
        }
      }

      hostFg =
        readVar('--vscode-titleBar-activeForeground') ||
        readVar('--foreground') ||
        readVar('--vscode-editor-foreground') ||
        '';
    } catch (_err) {
      theme = 'dark';
    }
    host.setAttribute('data-theme', theme);
    portalHost.setAttribute('data-theme', theme);
    const trimmedFg = hostFg ? hostFg.trim() : '';
    const fgLum = parseColorLuminance(trimmedFg);
    const fgMatchesPolarity =
      trimmedFg &&
      (fgLum === null || (theme === 'light' ? fgLum < 0.55 : fgLum > 0.45));
    if (fgMatchesPolarity) {
      host.style.setProperty('--cr-fg', trimmedFg);
      portalHost.style.setProperty('--cr-fg', trimmedFg);
    } else {
      host.style.removeProperty('--cr-fg');
      portalHost.style.removeProperty('--cr-fg');
    }
  }

  function resolveMotionMode(vm) {
    if (vm.fpsMode === 'static' || vm.reducedMotion === 'always') {
      return 'static';
    }
    if (vm.reducedMotion === 'system' && typeof window.matchMedia === 'function') {
      try {
        if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
          return 'static';
        }
      } catch (_err) {
        // ignore
      }
    }
    return vm.fpsMode === 'eco' ? 'eco' : 'normal';
  }

  function ensurePortalMounted() {
    const portalParent = document.body || document.documentElement;
    if (!portalParent) {
      return false;
    }
    if (portalHost.parentNode !== portalParent) {
      portalParent.appendChild(portalHost);
      return true;
    }
    return false;
  }

  function mountHostElement(position) {
    ensurePortalMounted();
    const prevPlacement = currentPlacement;
    const placement = resolveAnchorPlacement(document, position);
    currentPlacement = placement;
    const targetContainer = placement.container;
    if (!targetContainer) {
      return false;
    }

    const prevFixed = Boolean(prevPlacement && prevPlacement.fixed);
    if (placement.fixed && placement.style) {
      host.style.position = placement.style.position;
      host.style.top = placement.style.top;
      host.style.right = placement.style.right;
      host.style.zIndex = placement.style.zIndex;
    } else {
      host.style.position = '';
      host.style.top = '';
      host.style.right = '';
      host.style.zIndex = '';
    }

    let moved = prevFixed !== Boolean(placement.fixed);

    if (placement.strategy === 'relative_to_usage' && placement.anchor) {
      const desiredRef = placement.relation === 'after' ? placement.anchor.nextSibling || null : placement.anchor;
      if (host.parentNode !== targetContainer || host.nextSibling !== desiredRef) {
        targetContainer.insertBefore(host, desiredRef);
        moved = true;
      }
    } else if (placement.strategy === 'titlebar_container') {
      if (placement.relation === 'before' && placement.anchor) {
        if (host.parentNode !== targetContainer || host.nextSibling !== placement.anchor) {
          targetContainer.insertBefore(host, placement.anchor);
          moved = true;
        }
      } else if (placement.relation === 'append') {
        if (host.parentNode !== targetContainer || host.nextSibling !== null) {
          targetContainer.appendChild(host);
          moved = true;
        }
      } else {
        if (host.parentNode !== targetContainer || targetContainer.firstChild !== host) {
          targetContainer.insertBefore(host, targetContainer.firstChild || null);
          moved = true;
        }
      }
    } else {
      if (host.parentNode !== targetContainer || host.nextSibling !== null) {
        targetContainer.appendChild(host);
        moved = true;
      }
    }

    return moved;
  }

  function syncHostWorkspaceContextIfChanged(force = false) {
    if (unmounted) return;
    if (INITIAL_OPTIONS.hostId !== 'antigravity_desktop') {
      return;
    }
    const hint = readHostWorkspaceHint();
    const sig = [hint.conversationId || '', hint.projectId || '', hint.projectLabel || ''].join('|');
    if (!sig.replace(/\\|/g, '')) return;
    if (!force && sig === lastWorkspaceHintSig) return;
    lastWorkspaceHintSig = sig;
    callRpc({
      action: 'syncWorkspaceContext',
      origin: currentVm.origin,
      ...hint,
    });
  }

  function scheduleImmediateWorkspaceSync() {
    if (unmounted || INITIAL_OPTIONS.hostId !== 'antigravity_desktop') return;
    syncHostWorkspaceContextIfChanged(false);
    if (routeSyncTimer !== null) {
      clearTimeout(routeSyncTimer);
    }
    routeSyncTimer = setTimeout(() => {
      routeSyncTimer = null;
      syncHostWorkspaceContextIfChanged(false);
    }, 120);
    if (routeSyncTimer && typeof routeSyncTimer.unref === 'function') {
      routeSyncTimer.unref();
    }
  }

  function reconcilePlacement() {
    if (unmounted) return;
    const moved = mountHostElement(currentVm.position);
    if (moved) {
      detectHostTheme();
      if (hoverCtrl.getState().open) {
        positionFloatingEl(popoverEl, 360);
      }
    }
    syncHostWorkspaceContextIfChanged(false);
    scheduleReconcile();
  }

  function scheduleReconcile() {
    if (unmounted) return;
    if (reconcileTimer !== null) {
      clearTimeout(reconcileTimer);
      reconcileTimer = null;
    }
    const hostConnected = Boolean(host.parentNode && (host.isConnected === undefined || host.isConnected));
    const portalConnected = Boolean(portalHost.parentNode && (portalHost.isConnected === undefined || portalHost.isConnected));
    const needsFastRetry = !hostConnected || !portalConnected || !currentPlacement || currentPlacement.strategy === 'fixed_fallback';
    const delayMs = needsFastRetry ? 350 : 1500;
    reconcileTimer = setTimeout(() => {
      reconcileTimer = null;
      reconcilePlacement();
    }, delayMs);
    if (reconcileTimer && typeof reconcileTimer.unref === 'function') {
      reconcileTimer.unref();
    }
  }

  function positionFloatingEl(el, preferWidth, alignX, alignY) {
    const vw = window.innerWidth || 1280;
    const vh = window.innerHeight || 720;
    const width = Math.min(preferWidth, Math.max(160, vw - 16));
    let left;
    let top;
    if (typeof alignX === 'number' && typeof alignY === 'number') {
      left = Math.min(Math.max(8, alignX), Math.max(8, vw - width - 8));
      top = Math.min(Math.max(8, alignY), Math.max(8, vh - 140));
    } else {
      const rect = typeof triggerBtn.getBoundingClientRect === 'function'
        ? triggerBtn.getBoundingClientRect()
        : { right: vw - 16, bottom: 32, left: vw - 100 };
      left = Math.min(Math.max(8, rect.right - width), Math.max(8, vw - width - 8));
      top = Math.min(Math.max(8, rect.bottom + 6), Math.max(8, vh - 120));
    }
    el.style.left = Math.round(left) + 'px';
    el.style.top = Math.round(top) + 'px';
  }

  const SVG_NS = 'http://www.w3.org/2000/svg';

  function createSvgEl(tag, attrs) {
    const el = typeof document.createElementNS === 'function'
      ? document.createElementNS(SVG_NS, tag)
      : document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        el.setAttribute(k, String(v));
      }
    }
    return el;
  }

  function createLogoSvg() {
    const span = document.createElement('span');
    span.className = 'cr-logo';
    const svg = createSvgEl('svg', {
      width: '15',
      height: '15',
      viewBox: '0 0 16 16',
      fill: 'none',
      'aria-hidden': 'true',
    });
    svg.appendChild(createSvgEl('rect', {
      x: '1.75',
      y: '1.75',
      width: '12.5',
      height: '12.5',
      rx: '3.5',
      stroke: 'currentColor',
      'stroke-width': '1.65',
    }));
    svg.appendChild(createSvgEl('rect', {
      x: '4.6',
      y: '4.6',
      width: '2.8',
      height: '6.8',
      rx: '0.9',
      fill: 'currentColor',
    }));
    svg.appendChild(createSvgEl('rect', {
      x: '8.7',
      y: '4.6',
      width: '2.8',
      height: '4.1',
      rx: '0.9',
      fill: '#3b82f6',
    }));
    span.appendChild(svg);
    return span;
  }

  function createSettingsIconSvg() {
    const svg = createSvgEl('svg', {
      width: '16',
      height: '16',
      viewBox: '0 0 24 24',
      fill: 'none',
      stroke: 'currentColor',
      'stroke-width': '2',
      'stroke-linecap': 'round',
      'stroke-linejoin': 'round',
      'aria-hidden': 'true',
    });
    svg.appendChild(createSvgEl('path', {
      d: 'M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z',
    }));
    svg.appendChild(createSvgEl('circle', {
      cx: '12',
      cy: '12',
      r: '3',
    }));
    return svg;
  }

  function createPixelAgentSvg(color) {
    const wrapper = document.createElement('span');
    wrapper.className = 'cr-pixel-sprite';
    const svg = createSvgEl('svg', {
      width: '14',
      height: '16',
      viewBox: '0 0 7 8',
      'shape-rendering': 'crispEdges',
      'aria-hidden': 'true',
    });
    svg.appendChild(createSvgEl('rect', { x: '2', y: '0', width: '3', height: '2', fill: color }));
    svg.appendChild(createSvgEl('rect', { x: '1', y: '2', width: '5', height: '3', fill: color }));
    svg.appendChild(createSvgEl('rect', { x: '2', y: '2', width: '1', height: '1', fill: '#ffffff' }));
    svg.appendChild(createSvgEl('rect', { x: '4', y: '2', width: '1', height: '1', fill: '#ffffff' }));
    svg.appendChild(createSvgEl('rect', { x: '2', y: '5', width: '1', height: '2', fill: color }));
    svg.appendChild(createSvgEl('rect', { x: '4', y: '5', width: '1', height: '2', fill: color }));
    wrapper.appendChild(svg);
    return wrapper;
  }

  function hideContextMenu() {
    if (!contextMenuOpen) return;
    contextMenuOpen = false;
    menuEl.classList.remove('is-open');
  }

  function renderContextMenu(x, y) {
    ensurePortalMounted();
    lastMenuPos = { x, y };
    menuEl.textContent = '';
    const items = [
      {
        label: t('refresh_status'),
        onClick: () => {
          hideContextMenu();
          callRpc({ action: 'refresh', origin: currentVm.origin });
        },
      },
      {
        label: currentVm.isPaused ? t('resume_writes') : t('pause_writes'),
        onClick: () => {
          hideContextMenu();
          callRpc({ action: 'togglePause', paused: !currentVm.isPaused, origin: currentVm.origin });
        },
      },
      {
        label: t('open_settings'),
        onClick: () => {
          hideContextMenu();
          callRpc({ action: 'openSettings', origin: currentVm.origin, ...readHostWorkspaceHint() });
        },
      },
    ];

    for (const item of items) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'cr-menu-item';
      btn.textContent = item.label;
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        item.onClick();
      });
      menuEl.appendChild(btn);
    }

    contextMenuOpen = true;
    menuEl.classList.add('is-open');
    positionFloatingEl(menuEl, 156, x, y);
  }

  const hoverCtrl = createHoverController({
    enterDelayMs: 180,
    leaveDelayMs: 260,
    confirmLockMs: 4000,
    onChange: () => {
      renderPopover();
    },
  });

  function renderTrigger() {
    const vm = currentVm;
    if (!vm.visible || vm.mode === 'hidden') {
      host.style.display = 'none';
      portalHost.style.display = 'none';
      hoverCtrl.closeImmediate();
      hideContextMenu();
      return;
    }
    host.style.display = 'inline-flex';
    portalHost.style.display = 'block';

    const motionMode = resolveMotionMode(vm);
    triggerBtn.className = 'cr-capsule';
    if (vm.mode === 'icon') {
      triggerBtn.classList.add('is-icon');
    }
    if (vm.badgeTone === 'active') triggerBtn.classList.add('tone-active');
    if (vm.badgeTone === 'warn') triggerBtn.classList.add('tone-warn');
    if (vm.badgeTone === 'needs_input') triggerBtn.classList.add('tone-needs-input');
    if (vm.badgeTone === 'bad') triggerBtn.classList.add('tone-bad');

    triggerBtn.textContent = '';

    if (vm.mode === 'needs_input') {
      const dot = document.createElement('span');
      dot.className = 'cr-dot tone-needs-input';
      if (motionMode !== 'static') {
        dot.classList.add('is-pulsing');
      }
      triggerBtn.appendChild(dot);

      const textEl = document.createElement('span');
      textEl.className = 'cr-seg-needs-input';
      textEl.textContent = vm.label || t('needs_input_short', { count: vm.needsInputCount });
      triggerBtn.appendChild(textEl);
      triggerBtn.title = vm.tooltip || t('tooltip_needs_input', { count: vm.needsInputCount });
      return;
    }

    if (vm.mode === 'icon') {
      triggerBtn.appendChild(createLogoSvg());
      if (vm.badgeTone === 'warn' || vm.badgeTone === 'bad') {
        const badge = document.createElement('span');
        badge.className = 'cr-badge tone-' + vm.badgeTone;
        triggerBtn.appendChild(badge);
      }
      triggerBtn.title = vm.isPaused
        ? t('tooltip_paused')
        : vm.hasUnreadFailure
          ? t('tooltip_failed', { count: vm.failureCount })
          : t('tooltip_idle');
      return;
    }

    if (vm.mode === 'active') {
      const dot = document.createElement('span');
      dot.className = 'cr-dot';
      if (vm.badgeTone === 'warn') {
        dot.classList.add('tone-warn');
      } else if (vm.badgeTone === 'bad') {
        dot.classList.add('tone-bad');
      } else if (motionMode !== 'static') {
        dot.classList.add('is-pulsing');
      }
      triggerBtn.appendChild(dot);

      const segWrap = document.createElement('span');
      segWrap.className = 'cr-segments';
      vm.segments.forEach((seg, idx) => {
        if (idx > 0) {
          const sep = document.createElement('span');
          sep.className = 'cr-sep';
          sep.textContent = '·';
          segWrap.appendChild(sep);
        }
        const el = document.createElement('span');
        if (seg.tone === 'warn') el.className = 'cr-seg-warn';
        if (seg.tone === 'bad') el.className = 'cr-seg-bad';
        if (seg.tone === 'info') el.className = 'cr-seg-info';
        el.textContent = seg.text;
        segWrap.appendChild(el);
      });
      if (vm.segments.length === 0) {
        const fallback = document.createElement('span');
        fallback.textContent = 'CastRun';
        segWrap.appendChild(fallback);
      }
      triggerBtn.appendChild(segWrap);
      triggerBtn.title = t('tooltip_label', { label: vm.label });
      return;
    }

    // mode === 'label'
    triggerBtn.appendChild(createLogoSvg());
    const textEl = document.createElement('span');
    textEl.textContent = vm.label || 'CastRun';
    if (vm.badgeTone === 'warn') textEl.className = 'cr-seg-warn';
    if (vm.badgeTone === 'bad') textEl.className = 'cr-seg-bad';
    triggerBtn.appendChild(textEl);
    triggerBtn.title = t('tooltip_label', { label: vm.label || t('idle') });
  }

  function renderPopover() {
    const vm = currentVm;
    const hState = hoverCtrl.getState();
    if (!vm.visible || !vm.hover.enabled || !hState.open) {
      popoverEl.classList.remove('is-open');
      return;
    }
    ensurePortalMounted();

    popoverEl.textContent = '';

    // 1. Header
    const header = document.createElement('div');
    header.className = 'cr-header';

    const headerLeft = document.createElement('div');
    headerLeft.className = 'cr-header-left';

    const title = document.createElement('span');
    title.className = 'cr-title';
    title.textContent = 'CastRun';
    headerLeft.appendChild(title);

    const originChip = document.createElement('span');
    originChip.className = 'cr-chip';
    originChip.textContent = vm.origin;
    originChip.title = t('origin_title', { origin: vm.origin });
    headerLeft.appendChild(originChip);

    if (vm.lockCount > 0) {
      const lockChip = document.createElement('span');
      lockChip.className = 'cr-chip is-lock';
      lockChip.textContent = '🔒 ' + vm.lockCount;
      headerLeft.appendChild(lockChip);
    }

    if (vm.isPaused) {
      const pauseChip = document.createElement('span');
      pauseChip.className = 'cr-chip is-warn';
      pauseChip.textContent = t('paused_chip');
      headerLeft.appendChild(pauseChip);
    }

    const headerRight = document.createElement('div');
    headerRight.className = 'cr-header-right';

    const settingsBtn = document.createElement('button');
    settingsBtn.type = 'button';
    settingsBtn.className = 'cr-icon-btn';
    settingsBtn.title = t('open_settings');
    settingsBtn.setAttribute('aria-label', t('open_settings'));
    settingsBtn.appendChild(createSettingsIconSvg());
    settingsBtn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      hoverCtrl.closeImmediate();
      callRpc({ action: 'openSettings', origin: vm.origin, ...readHostWorkspaceHint() });
    });

    const openPanelBtn = document.createElement('button');
    openPanelBtn.type = 'button';
    openPanelBtn.className = 'cr-link-btn';
    openPanelBtn.textContent = t('open_panel');
    openPanelBtn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      hoverCtrl.closeImmediate();
      callRpc({ action: 'openPanel', origin: vm.origin, ...readHostWorkspaceHint() });
    });

    headerRight.appendChild(settingsBtn);
    headerRight.appendChild(openPanelBtn);
    header.appendChild(headerLeft);
    header.appendChild(headerRight);
    popoverEl.appendChild(header);

    // 1.5. Needs-Input Summary Section
    if (Array.isArray(vm.needsInputTasks) && vm.needsInputTasks.length > 0) {
      const motionMode = resolveMotionMode(vm);
      const niSection = document.createElement('div');
      niSection.className = 'cr-needs-input-section';

      const niHeader = document.createElement('div');
      niHeader.className = 'cr-needs-input-header';

      const niTitleWrap = document.createElement('span');
      niTitleWrap.className = 'cr-needs-input-title';
      const niDot = document.createElement('span');
      niDot.className = 'cr-dot tone-needs-input';
      if (motionMode !== 'static') {
        niDot.classList.add('is-pulsing');
      }
      const niTitleText = document.createElement('span');
      niTitleText.textContent = t('needs_input_section');
      niTitleWrap.appendChild(niDot);
      niTitleWrap.appendChild(niTitleText);

      const niCount = document.createElement('span');
      niCount.className = 'cr-needs-input-count';
      niCount.textContent = String(vm.needsInputCount || vm.needsInputTasks.length);

      niHeader.appendChild(niTitleWrap);
      niHeader.appendChild(niCount);
      niSection.appendChild(niHeader);

      const niList = document.createElement('div');
      niList.className = 'cr-needs-input-list';
      for (const item of vm.needsInputTasks.slice(0, 3)) {
        const itemBtn = document.createElement('button');
        itemBtn.type = 'button';
        itemBtn.className = 'cr-needs-input-item';
        if (item.run_id) itemBtn.setAttribute('data-run-id', item.run_id);
        if (item.task_id) itemBtn.setAttribute('data-task-id', item.task_id);

        const topRow = document.createElement('div');
        topRow.className = 'cr-needs-input-item-top';

        const labelEl = document.createElement('span');
        labelEl.className = 'cr-needs-input-item-label';
        const taskName = item.task_id || item.run_name || t('unnamed_run');
        labelEl.textContent =
          item.run_name && item.task_id && item.run_name !== item.task_id
            ? item.task_id + ' · ' + item.run_name
            : taskName;

        const ctaEl = document.createElement('span');
        ctaEl.className = 'cr-needs-input-cta';
        ctaEl.textContent = t('reply_in_panel');

        topRow.appendChild(labelEl);
        topRow.appendChild(ctaEl);
        itemBtn.appendChild(topRow);

        if (item.question) {
          const qEl = document.createElement('div');
          qEl.className = 'cr-needs-input-question';
          qEl.textContent = item.question;
          itemBtn.appendChild(qEl);
        }

        itemBtn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          hoverCtrl.closeImmediate();
          callRpc({
            action: 'openPanel',
            origin: vm.origin,
            runId: item.run_id || null,
            taskId: item.task_id || null,
            ...readHostWorkspaceHint(),
          });
        });
        niList.appendChild(itemBtn);
      }
      niSection.appendChild(niList);
      popoverEl.appendChild(niSection);
    }

    // 2. 38px Mini Pixel Office Bar
    if (vm.hover.showMiniOffice) {
      const miniBar = document.createElement('div');
      miniBar.className = 'cr-mini-office';
      miniBar.setAttribute('data-motion', resolveMotionMode(vm));

      if (vm.miniAgents.length > 0) {
        for (const agent of vm.miniAgents) {
          const itemBtn = document.createElement('button');
          itemBtn.type = 'button';
          itemBtn.className = 'cr-agent';
          itemBtn.setAttribute('data-status', agent.statusKey);
          itemBtn.title = agent.tooltip;
          itemBtn.appendChild(createPixelAgentSvg(agent.workerColor));

          const bubble = document.createElement('span');
          bubble.className = 'cr-bubble';
          bubble.textContent = agent.statusBubble;
          itemBtn.appendChild(bubble);

          itemBtn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            hoverCtrl.closeImmediate();
            callRpc({
              action: 'openPanel',
              origin: vm.origin,
              runId: agent.runId,
              taskId: agent.taskId,
            });
          });
          miniBar.appendChild(itemBtn);
        }
      } else {
        const idleEl = document.createElement('div');
        idleEl.className = 'cr-agent is-empty';
        idleEl.setAttribute('data-status', 'idle');
        idleEl.appendChild(createPixelAgentSvg('#64748b'));
        const idleBubble = document.createElement('span');
        idleBubble.className = 'cr-bubble';
        idleBubble.textContent = t('status_idle');
        idleEl.appendChild(idleBubble);
        miniBar.appendChild(idleEl);
      }
      popoverEl.appendChild(miniBar);
    }

    // 3. Run / Task List
    const runsBox = document.createElement('div');
    runsBox.className = 'cr-runs';
    if (vm.runs.length === 0) {
      const emptyEl = document.createElement('div');
      emptyEl.className = 'cr-runs-empty';
      emptyEl.textContent = t('no_recent_runs');
      runsBox.appendChild(emptyEl);
    } else {
      for (const run of vm.runs) {
        const card = document.createElement('div');
        card.className = 'cr-run-card';

        const rowBtn = document.createElement('button');
        rowBtn.type = 'button';
        rowBtn.className = 'cr-run-row';
        rowBtn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          hoverCtrl.closeImmediate();
          callRpc({ action: 'openPanel', origin: vm.origin, runId: run.runId });
        });

        const nameWrap = document.createElement('span');
        nameWrap.className = 'cr-run-name';
        const statusDot = document.createElement('span');
        statusDot.className = 'cr-worker-dot';
        statusDot.style.background = run.isNeedsInput
          ? '#f59e0b'
          : run.isActive
            ? '#3b82f6'
            : run.isFailed
              ? '#ef4444'
              : '#22c55e';
        const nameText = document.createElement('span');
        nameText.textContent = run.runName;
        nameWrap.appendChild(statusDot);
        nameWrap.appendChild(nameText);

        const meta = document.createElement('span');
        meta.className = 'cr-run-meta';
        meta.textContent = run.completedCount + '/' + run.taskCount + ' · ' + run.elapsedText;

        rowBtn.appendChild(nameWrap);
        rowBtn.appendChild(meta);
        card.appendChild(rowBtn);

        if (run.activeTasks.length > 0) {
          const chips = document.createElement('div');
          chips.className = 'cr-task-chips';
          for (const task of run.activeTasks.slice(0, 3)) {
            const chipBtn = document.createElement('button');
            chipBtn.type = 'button';
            chipBtn.className = 'cr-task-chip';
            chipBtn.title = task.latestTitle || task.roleLabel;
            const wDot = document.createElement('span');
            wDot.className = 'cr-worker-dot';
            wDot.style.background = task.workerColor;
            const tLabel = document.createElement('span');
            tLabel.textContent = task.roleLabel + ' · ' + task.statusBubble;
            chipBtn.appendChild(wDot);
            chipBtn.appendChild(tLabel);
            chipBtn.addEventListener('click', (ev) => {
              ev.stopPropagation();
              hoverCtrl.closeImmediate();
              callRpc({
                action: 'openPanel',
                origin: vm.origin,
                runId: run.runId,
                taskId: task.taskId,
              });
            });
            chips.appendChild(chipBtn);
          }
          card.appendChild(chips);
        }

        runsBox.appendChild(card);
      }
    }
    popoverEl.appendChild(runsBox);

    // 4. Quick Actions
    if (vm.hover.showQuickActions) {
      const actionsBar = document.createElement('div');
      actionsBar.className = 'cr-actions';

      const leftGroup = document.createElement('div');
      leftGroup.className = 'cr-actions-group';

      const pauseBtn = document.createElement('button');
      pauseBtn.type = 'button';
      pauseBtn.className = 'cr-btn' + (vm.isPaused ? ' is-warn' : '');
      pauseBtn.textContent = vm.isPaused ? t('resume_writes') : t('pause_writes');
      pauseBtn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        callRpc({ action: 'togglePause', paused: !vm.isPaused, origin: vm.origin });
      });

      const copyBtn = document.createElement('button');
      copyBtn.type = 'button';
      copyBtn.className = 'cr-btn' + (copiedFeedback ? ' is-copied' : '');
      copyBtn.disabled = !vm.canCopyHandoff;
      copyBtn.textContent = copiedFeedback ? t('copied') : t('copy_handoff');
      copyBtn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        if (!vm.canCopyHandoff || !vm.handoffRunId) return;
        callRpc({ action: 'copyHandoff', runId: vm.handoffRunId, origin: vm.origin });
        copiedFeedback = true;
        if (copiedTimer !== null) {
          clearTimeout(copiedTimer);
        }
        copiedTimer = setTimeout(() => {
          copiedTimer = null;
          copiedFeedback = false;
          if (!unmounted) renderPopover();
        }, 1800);
        renderPopover();
      });

      leftGroup.appendChild(pauseBtn);
      leftGroup.appendChild(copyBtn);

      const rightGroup = document.createElement('div');
      rightGroup.className = 'cr-actions-group';

      const isArmed = Boolean(hState.confirmLocked && hState.armedKillRunId && hState.armedKillRunId === vm.activeRunId);
      if (isArmed) {
        const cancelBtn = document.createElement('button');
        cancelBtn.type = 'button';
        cancelBtn.className = 'cr-btn';
        cancelBtn.textContent = t('cancel');
        cancelBtn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          hoverCtrl.disarmKillConfirm();
        });
        rightGroup.appendChild(cancelBtn);
      }

      const killBtn = document.createElement('button');
      killBtn.type = 'button';
      killBtn.className = 'cr-btn ' + (isArmed ? 'is-danger-armed' : 'is-danger');
      killBtn.disabled = !vm.activeRunId;
      killBtn.textContent = isArmed ? t('confirm_kill') : t('kill_run');
      killBtn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        if (!vm.activeRunId) return;
        const st = hoverCtrl.getState();
        if (st.confirmLocked && st.armedKillRunId === vm.activeRunId) {
          hoverCtrl.disarmKillConfirm();
          callRpc({ action: 'killRun', runId: vm.activeRunId, origin: vm.origin });
        } else {
          hoverCtrl.armKillConfirm(vm.activeRunId);
        }
      });
      rightGroup.appendChild(killBtn);

      actionsBar.appendChild(leftGroup);
      actionsBar.appendChild(rightGroup);
      popoverEl.appendChild(actionsBar);
    }

    popoverEl.classList.add('is-open');
    positionFloatingEl(popoverEl, 360);
  }

  function renderAll() {
    if (unmounted) return;
    triggerBtn.setAttribute('aria-label', t('aria_capsule'));
    popoverEl.setAttribute('aria-label', t('aria_popover'));
    detectHostTheme();
    renderTrigger();
    renderPopover();
    if (contextMenuOpen) {
      renderContextMenu(lastMenuPos.x, lastMenuPos.y);
    }
  }

  // Event listeners
  const onTriggerEnter = () => {
    syncHostWorkspaceContextIfChanged(false);
    if (!currentVm.hover.enabled) return;
    hideContextMenu();
    hoverCtrl.onTriggerEnter();
  };
  const onTriggerLeave = () => hoverCtrl.onTriggerLeave();
  const onPopoverEnter = () => hoverCtrl.onPopoverEnter();
  const onPopoverLeave = () => hoverCtrl.onPopoverLeave();

  const onTriggerClick = (ev) => {
    if (ev && typeof ev.button === 'number' && ev.button !== 0) return;
    if (ev) ev.stopPropagation();
    hideContextMenu();
    hoverCtrl.closeImmediate();
    callRpc({ action: 'openPanel', origin: currentVm.origin, ...readHostWorkspaceHint() });
  };

  const onTriggerContextMenu = (ev) => {
    if (ev) {
      ev.preventDefault();
      ev.stopPropagation();
    }
    hoverCtrl.closeImmediate();
    const x = ev && typeof ev.clientX === 'number' ? ev.clientX : undefined;
    const y = ev && typeof ev.clientY === 'number' ? ev.clientY : undefined;
    renderContextMenu(x, y);
  };

  const onGlobalClick = (ev) => {
    const path = ev && typeof ev.composedPath === 'function' ? ev.composedPath() : [];
    if (path.includes(host) || path.includes(portalHost)) return;
    hideContextMenu();
    if (!hoverCtrl.getState().confirmLocked) {
      hoverCtrl.closeImmediate();
    }
  };

  const onGlobalKeyDown = (ev) => {
    if (ev && ev.key === 'Escape') {
      hideContextMenu();
      hoverCtrl.closeImmediate();
    }
  };

  const onWindowResize = () => {
    const moved = mountHostElement(currentVm.position);
    if (moved) {
      detectHostTheme();
    }
    if (hoverCtrl.getState().open) {
      positionFloatingEl(popoverEl, 360);
    }
    hideContextMenu();
  };

  triggerBtn.addEventListener('mouseenter', onTriggerEnter);
  triggerBtn.addEventListener('mouseleave', onTriggerLeave);
  triggerBtn.addEventListener('click', onTriggerClick);
  triggerBtn.addEventListener('contextmenu', onTriggerContextMenu);
  popoverEl.addEventListener('mouseenter', onPopoverEnter);
  popoverEl.addEventListener('mouseleave', onPopoverLeave);

  if (typeof document.addEventListener === 'function') {
    document.addEventListener('click', onGlobalClick, true);
    document.addEventListener('keydown', onGlobalKeyDown, true);
  }
  const onWindowPopState = () => {
    scheduleImmediateWorkspaceSync();
  };

  if (typeof window.addEventListener === 'function') {
    window.addEventListener('resize', onWindowResize);
    if (INITIAL_OPTIONS.hostId === 'antigravity_desktop') {
      window.addEventListener('popstate', onWindowPopState);
      if (window.history && typeof window.history.pushState === 'function') {
        origPushState = window.history.pushState;
        window.history.pushState = function patchedPushState() {
          const ret = origPushState.apply(this, arguments);
          scheduleImmediateWorkspaceSync();
          return ret;
        };
      }
      if (window.history && typeof window.history.replaceState === 'function') {
        origReplaceState = window.history.replaceState;
        window.history.replaceState = function patchedReplaceState() {
          const ret = origReplaceState.apply(this, arguments);
          scheduleImmediateWorkspaceSync();
          return ret;
        };
      }
    }
  }

  // Avoid full-document DOM observers to prevent main-thread storms on streaming React hosts.

  function sleepMs(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  function isOwnOverlayEl(el) {
    if (!el) return false;
    if (el === host || el.id === ROOT_ID || el === portalHost || el.id === PORTAL_ID) return true;
    if (typeof host.contains === 'function' && host.contains(el)) return true;
    if (typeof portalHost.contains === 'function' && portalHost.contains(el)) return true;
    if (typeof el.closest === 'function') {
      try {
        if (el.closest('#' + ROOT_ID) || el.closest('#' + PORTAL_ID)) return true;
      } catch (_err) {
        // ignore
      }
    }
    return false;
  }

  function isElVisible(el) {
    if (!el || isOwnOverlayEl(el)) return false;
    if (typeof el.hasAttribute === 'function' && el.hasAttribute('hidden')) return false;
    if (typeof window.getComputedStyle === 'function') {
      try {
        const cs = window.getComputedStyle(el);
        if (cs && (cs.display === 'none' || cs.visibility === 'hidden' || cs.opacity === '0')) {
          return false;
        }
      } catch (_err) {
        // ignore
      }
    }
    if (typeof el.getBoundingClientRect === 'function') {
      const r = el.getBoundingClientRect();
      if (r && (r.width <= 0 || r.height <= 0)) return false;
    }
    return true;
  }

  function matchesCastRunEntry(el) {
    if (!el || isOwnOverlayEl(el)) return false;
    if (typeof el.closest === 'function') {
      try {
        if (el.closest('[data-testid="conversation-view"]')) return false;
      } catch (_err) {
        // ignore
      }
    }
    const href = typeof el.getAttribute === 'function' ? String(el.getAttribute('href') || '').trim().toLowerCase() : '';
    if (href && (href.includes('castrun_monitor') || /castrun/i.test(href))) {
      return true;
    }
    const text = String(el.textContent || '').trim();
    const aria = typeof el.getAttribute === 'function' ? String(el.getAttribute('aria-label') || '').trim() : '';
    const title = typeof el.getAttribute === 'function' ? String(el.getAttribute('title') || '').trim() : '';
    const norm = (s) => s.toLowerCase().replace(/\\s+/g, ' ').trim();
    const candidates = [text, aria, title].filter((s) => s && s.length <= 48);
    return candidates.some((c) => {
      const n = norm(c);
      return (
        n === 'castrun' ||
        n === 'castrun monitor' ||
        n === 'open castrun' ||
        /\\bcastrun\\b/i.test(n)
      );
    });
  }

  function findAuxPaneContainer() {
    if (typeof document.querySelector !== 'function') return null;
    const directSelectors = [
      '[data-testid="aux-pane"]',
      '[data-testid="aux-sidebar"]',
      'aside[data-side="right"]',
    ];
    for (const sel of directSelectors) {
      let el = null;
      try {
        el = document.querySelector(sel);
      } catch (_err) {
        el = null;
      }
      if (el && isElVisible(el)) return el;
    }

    let split = null;
    try {
      split = document.querySelector('[data-testid="aux-pane-split"]');
    } catch (_err) {
      split = null;
    }
    if (split && split.children) {
      const splitKids = Array.from(split.children);
      for (const ch of splitKids) {
        if (!isElVisible(ch)) continue;
        if (typeof ch.querySelector === 'function') {
          let auxMarker = null;
          try {
            auxMarker = ch.querySelector(
              '[data-testid="side-panel-new-tab-button"], [data-testid="new-tab-card-extensions"]'
            );
          } catch (_err) {
            auxMarker = null;
          }
          if (auxMarker && isElVisible(auxMarker)) return ch;
        }
      }
      let splitSash = null;
      try {
        splitSash = split.querySelector('[data-testid="side-panel-sash"], [data-testid="aux-pane-sash"]');
      } catch (_err) {
        splitSash = null;
      }
      if (splitSash) {
        const sashIdx = splitKids.findIndex((ch) => ch === splitSash || (typeof ch.contains === 'function' && ch.contains(splitSash)));
        if (sashIdx >= 0) {
          for (let i = sashIdx + 1; i < splitKids.length; i += 1) {
            const ch = splitKids[i];
            if (!isElVisible(ch)) continue;
            const r = typeof ch.getBoundingClientRect === 'function' ? ch.getBoundingClientRect() : null;
            if (!r || r.width >= 120) return ch;
          }
        }
      }
    }

    let sash = null;
    try {
      sash = document.querySelector('[data-testid="aux-pane-sash"], [data-testid="side-panel-sash"]');
    } catch (_err) {
      sash = null;
    }
    if (sash) {
      const sashRect = typeof sash.getBoundingClientRect === 'function'
        ? sash.getBoundingClientRect()
        : null;
      let cur = sash.nextElementSibling;
      while (cur) {
        if (isElVisible(cur)) {
          const r = typeof cur.getBoundingClientRect === 'function' ? cur.getBoundingClientRect() : null;
          if (!r || r.width >= 120) return cur;
        }
        cur = cur.nextElementSibling;
      }
      const parent = sash.parentElement;
      if (parent && parent.children && sashRect) {
        for (const ch of Array.from(parent.children)) {
          if (ch === sash || !isElVisible(ch)) continue;
          const r = typeof ch.getBoundingClientRect === 'function' ? ch.getBoundingClientRect() : null;
          if (r && r.width >= 120 && r.left >= sashRect.left - 8) return ch;
        }
      }
    }

    let floatingMarker = null;
    try {
      floatingMarker = document.querySelector(
        '[data-testid="side-panel-new-tab-button"], [data-testid="new-tab-card-extensions"]'
      );
    } catch (_err) {
      floatingMarker = null;
    }
    if (floatingMarker && isElVisible(floatingMarker)) {
      let cur = floatingMarker.parentElement;
      while (cur && cur !== document.body && cur !== document.documentElement) {
        const r = typeof cur.getBoundingClientRect === 'function' ? cur.getBoundingClientRect() : null;
        if (r && r.width >= 120 && r.height >= 120) return cur;
        cur = cur.parentElement;
      }
    }
    return null;
  }

  function findAuxPluginsButton(auxPane) {
    const roots = auxPane ? [auxPane, document] : [document];
    for (const root of roots) {
      if (!root || typeof root.querySelector !== 'function') continue;
      try {
        const btn = root.querySelector('[data-testid="new-tab-card-extensions"]');
        if (btn && isElVisible(btn)) return btn;
      } catch (_err) {
        // ignore
      }
    }
    if (auxPane && typeof auxPane.querySelectorAll === 'function') {
      try {
        const candidates = auxPane.querySelectorAll('button, [role="button"]');
        for (const btn of candidates) {
          if (!isElVisible(btn)) continue;
          const text = String(btn.textContent || '').trim().toLowerCase();
          const hp = typeof btn.getAttribute === 'function' ? btn.getAttribute('aria-haspopup') : '';
          if ((text === 'plugins' || text === 'extensions' || text === '\u63d2\u4ef6') && (!hp || hp === 'menu' || hp === 'listbox')) {
            return btn;
          }
        }
      } catch (_err) {
        // ignore
      }
    }
    return null;
  }

  function findCastRunTabInAuxPane(auxPane) {
    if (!auxPane || typeof auxPane.querySelectorAll !== 'function') return null;
    const paneRect = typeof auxPane.getBoundingClientRect === 'function'
      ? auxPane.getBoundingClientRect()
      : null;
    const nodes = auxPane.querySelectorAll('[role="tab"], button, [role="button"]');
    for (const el of nodes) {
      if (!isElVisible(el) || !matchesCastRunEntry(el)) continue;
      if (paneRect && typeof el.getBoundingClientRect === 'function') {
        const r = el.getBoundingClientRect();
        if (r && r.height > 64) continue;
        if (r && paneRect.height > 120 && r.top > paneRect.top + 110) continue;
      }
      return el;
    }
    return null;
  }

  function hasPlusIconSignature(btn) {
    if (!btn || typeof btn.querySelector !== 'function') return false;
    try {
      if (btn.querySelector('.lucide-plus, [data-lucide="plus"]')) return true;
      const svg = btn.querySelector('svg');
      if (svg) {
        const cls = String(svg.getAttribute && svg.getAttribute('class') || '');
        if (/\\b(?:plus|add)\\b/i.test(cls)) return true;
        const paths = typeof svg.querySelectorAll === 'function' ? svg.querySelectorAll('path, line') : [];
        if (paths.length === 2) {
          const dAll = Array.from(paths)
            .map((p) => String((p.getAttribute && p.getAttribute('d')) || ''))
            .join(' ');
          if (/(?:M5 12h14|M12 5v14|M4 12h16|M12 4v16)/i.test(dAll)) return true;
        }
      }
    } catch (_err) {
      // ignore
    }
    return false;
  }

  function findAuxAddTabButton(auxPane) {
    if (!auxPane) return null;
    if (typeof auxPane.querySelector === 'function') {
      try {
        const directBtn = auxPane.querySelector('[data-testid="side-panel-new-tab-button"]');
        if (directBtn && isElVisible(directBtn)) return directBtn;
      } catch (_err) {
        // ignore
      }
    }
    if (typeof auxPane.querySelectorAll !== 'function') return null;
    const paneRect = typeof auxPane.getBoundingClientRect === 'function'
      ? auxPane.getBoundingClientRect()
      : null;
    const addLabelRe = /\\b(?:add|new|open|plus|tab|pane|view|plugin|app)\\b|\\u6dfb\\u52a0|\\u65b0\\u5efa|\\u6807\\u7b7e\\u9875|\\u6253\\u5f00|\\u63d2\\u4ef6/i;
    const excludeLabelRe = /\\b(?:close|hide|collapse|toggle|maximize|minimize|pin|unpin|more|settings|refresh|reload|share|split|customize)\\b|\\u5173\\u95ed|\\u9690\\u85cf|\\u6536\\u8d77|\\u6700\\u5927\\u5316|\\u8bbe\\u7f6e|\\u5237\\u65b0|\\u81ea\\u5b9a\\u4e49/i;
    const buttons = auxPane.querySelectorAll('button, [role="button"]');
    let menuFallback = null;
    let iconFallback = null;
    for (const btn of buttons) {
      if (!isElVisible(btn)) continue;
      if (paneRect && typeof btn.getBoundingClientRect === 'function') {
        const r = btn.getBoundingClientRect();
        if (r && paneRect.height > 120 && r.top > paneRect.top + 96) continue;
        if (r && (r.width > 64 || r.height > 48)) continue;
      }
      const text = String(btn.textContent || '').trim();
      const aria = typeof btn.getAttribute === 'function' ? String(btn.getAttribute('aria-label') || '') : '';
      const title = typeof btn.getAttribute === 'function' ? String(btn.getAttribute('title') || '') : '';
      const testId = typeof btn.getAttribute === 'function' ? String(btn.getAttribute('data-testid') || '') : '';
      const combined = (aria + ' ' + title + ' ' + testId).trim();
      if (excludeLabelRe.test(combined)) continue;
      if (text === '+' || text.toLowerCase() === 'add' || addLabelRe.test(combined) || hasPlusIconSignature(btn)) {
        return btn;
      }
      if (!menuFallback && typeof btn.getAttribute === 'function') {
        const hp = btn.getAttribute('aria-haspopup');
        if (hp === 'menu' || hp === 'listbox') {
          menuFallback = btn;
        }
      }
      if (!iconFallback && !text && typeof btn.getAttribute === 'function' && btn.getAttribute('data-state') === 'closed') {
        iconFallback = btn;
      }
    }
    return menuFallback || iconFallback;
  }

  function findCastRunMenuItem() {
    if (typeof document.querySelectorAll !== 'function') return null;
    const menuSelectors = [
      '[data-testid="plugins-submenu-mcp-app-item"]',
      '[data-testid="plugins-submenu-item"]',
      '[role="menuitem"]',
      '[role="option"]',
      '[role="menu"] button',
      '[role="listbox"] [role="option"]',
      '[role="listbox"] button',
      '[data-base-ui-portal] [role="menuitem"]',
      '[data-base-ui-portal] [role="option"]',
      '[data-base-ui-portal] button',
      '[data-base-ui-portal] a',
      '[data-radix-popper-content-wrapper] [role="menuitem"]',
      '[data-radix-popper-content-wrapper] button',
      '[data-radix-popper-content-wrapper] [role="option"]',
      '[data-floating-ui-portal] [role="menuitem"]',
      '[data-floating-ui-portal] button',
    ];
    for (const sel of menuSelectors) {
      let items = [];
      try {
        items = document.querySelectorAll(sel);
      } catch (_err) {
        items = [];
      }
      for (const item of items) {
        if (isElVisible(item) && matchesCastRunEntry(item)) {
          return item;
        }
      }
    }
    return null;
  }

  async function tryOpenCastRunViaPluginsButton(auxPane) {
    const pluginsBtn = findAuxPluginsButton(auxPane);
    if (!pluginsBtn || typeof pluginsBtn.click !== 'function') return false;
    pluginsBtn.click();
    for (let i = 0; i < 10; i += 1) {
      await sleepMs(50);
      const menuItem = findCastRunMenuItem();
      if (menuItem && typeof menuItem.click === 'function') {
        menuItem.click();
        return true;
      }
    }
    if (typeof document.dispatchEvent === 'function' && typeof KeyboardEvent === 'function') {
      try {
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
      } catch (_err) {
        // ignore
      }
    }
    return false;
  }

  function findCastRunGlobalNavItem() {
    if (typeof document.querySelectorAll !== 'function') return null;
    let hiddenPluginFallback = null;
    try {
      const pluginItems = document.querySelectorAll('[data-testid="plugin-sidebar-mcp-app-item"]');
      for (const item of pluginItems) {
        if (!matchesCastRunEntry(item)) continue;
        if (isElVisible(item)) return item;
        if (!hiddenPluginFallback) hiddenPluginFallback = item;
      }
    } catch (_err) {
      // ignore
    }
    const navs = document.querySelectorAll('nav, [role="navigation"]');
    for (const nav of navs) {
      if (!isElVisible(nav) || typeof nav.querySelectorAll !== 'function') continue;
      const items = nav.querySelectorAll('a, button, [role="button"], [role="menuitem"]');
      for (const item of items) {
        if (isElVisible(item) && matchesCastRunEntry(item)) {
          return item;
        }
      }
    }
    return hiddenPluginFallback;
  }

  window[REVEAL_NAME] = async function revealHostPanel() {
    if (unmounted) return { ok: false, reason: 'unmounted' };
    if (revealInFlight) return { ok: true, mode: 'in_flight' };
    revealInFlight = true;
    try {
      let auxPane = findAuxPaneContainer();
      let hasAuxToggle = false;
      if (auxPane) {
        const existingTab = findCastRunTabInAuxPane(auxPane);
        if (existingTab) {
          if (typeof existingTab.click === 'function') existingTab.click();
          return { ok: true, mode: 'aux_tab' };
        }
      } else if (typeof document.querySelector === 'function') {
        const toggleBtn = document.querySelector('[data-testid="toggle-aux-sidebar"]');
        if (toggleBtn && isElVisible(toggleBtn) && typeof toggleBtn.click === 'function') {
          hasAuxToggle = true;
          toggleBtn.click();
          for (let i = 0; i < 12; i += 1) {
            await sleepMs(50);
            auxPane = findAuxPaneContainer();
            if (auxPane) break;
          }
          if (auxPane) {
            for (let i = 0; i < 8; i += 1) {
              const tabAfterToggle = findCastRunTabInAuxPane(auxPane);
              if (tabAfterToggle) {
                if (typeof tabAfterToggle.click === 'function') tabAfterToggle.click();
                return { ok: true, mode: 'aux_toggle_tab' };
              }
              if (findAuxPluginsButton(auxPane) || findAuxAddTabButton(auxPane)) {
                break;
              }
              await sleepMs(50);
            }
          }
        }
      }

      if (auxPane) {
        if (await tryOpenCastRunViaPluginsButton(auxPane)) {
          return { ok: true, mode: 'aux_plugins_menu' };
        }
        const addBtn = findAuxAddTabButton(auxPane);
        if (addBtn && typeof addBtn.click === 'function') {
          addBtn.click();
          for (let i = 0; i < 12; i += 1) {
            await sleepMs(50);
            const menuItem = findCastRunMenuItem();
            if (menuItem && typeof menuItem.click === 'function') {
              menuItem.click();
              return { ok: true, mode: 'aux_menu' };
            }
            if (findAuxPluginsButton(auxPane)) {
              if (await tryOpenCastRunViaPluginsButton(auxPane)) {
                return { ok: true, mode: 'aux_new_tab_plugins_menu' };
              }
              break;
            }
          }
          if (typeof document.dispatchEvent === 'function' && typeof KeyboardEvent === 'function') {
            try {
              document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
            } catch (_err) {
              // ignore
            }
          }
        }
      }

      if (!hasAuxToggle) {
        const globalNav = findCastRunGlobalNavItem();
        if (globalNav && typeof globalNav.click === 'function') {
          globalNav.click();
          return { ok: true, mode: 'global_nav' };
        }
      }

      return { ok: false, reason: 'not_found' };
    } catch (err) {
      return { ok: false, reason: String(err && err.message ? err.message : err) };
    } finally {
      revealInFlight = false;
    }
  };

  window[UPDATE_NAME] = function updateOverlay(payload) {
    if (unmounted || !payload || typeof payload !== 'object') return;
    if ('snapshot' in payload || 'config' in payload) {
      if (payload.snapshot && typeof payload.snapshot === 'object') {
        currentSnapshot = payload.snapshot;
      }
      if ('config' in payload) {
        currentConfig = payload.config;
      }
    } else {
      currentSnapshot = payload;
      if ('language' in payload && currentConfig && typeof currentConfig === 'object') {
        if (
          currentConfig.appearance &&
          typeof currentConfig.appearance === 'object' &&
          'language' in currentConfig.appearance
        ) {
          currentConfig = {
            ...currentConfig,
            appearance: {
              ...currentConfig.appearance,
              language: payload.language,
            },
          };
        } else if ('language' in currentConfig) {
          currentConfig = {
            ...currentConfig,
            language: payload.language,
          };
        }
      }
    }
    const nextSig = JSON.stringify({
      s: currentSnapshot,
      c: currentConfig,
      h: readHostLanguage(),
    });
    const hostConnected = Boolean(host.parentNode && (host.isConnected === undefined || host.isConnected));
    const portalConnected = Boolean(portalHost.parentNode && (portalHost.isConnected === undefined || portalHost.isConnected));
    if (nextSig === lastPayloadSignature && hostConnected && portalConnected) {
      if (mountHostElement(currentVm.position)) {
        detectHostTheme();
        if (hoverCtrl.getState().open) {
          positionFloatingEl(popoverEl, 360);
        }
      }
      scheduleReconcile();
      return;
    }
    lastPayloadSignature = nextSig;

    currentVm = computeCapsuleViewModel(currentSnapshot, currentConfig, {
      hostLang: readHostLanguage(),
    });

    const hState = hoverCtrl.getState();
    if (hState.armedKillRunId && hState.armedKillRunId !== currentVm.activeRunId) {
      hoverCtrl.disarmKillConfirm();
    }

    mountHostElement(currentVm.position);
    scheduleReconcile();

    renderAll();
  };

  window[UNMOUNT_NAME] = function unmountOverlay() {
    if (unmounted) return;
    unmounted = true;

    hoverCtrl.dispose();
    if (copiedTimer !== null) {
      clearTimeout(copiedTimer);
      copiedTimer = null;
    }
    if (reconcileTimer !== null) {
      clearTimeout(reconcileTimer);
      reconcileTimer = null;
    }
    if (routeSyncTimer !== null) {
      clearTimeout(routeSyncTimer);
      routeSyncTimer = null;
    }

    triggerBtn.removeEventListener('mouseenter', onTriggerEnter);
    triggerBtn.removeEventListener('mouseleave', onTriggerLeave);
    triggerBtn.removeEventListener('click', onTriggerClick);
    triggerBtn.removeEventListener('contextmenu', onTriggerContextMenu);
    popoverEl.removeEventListener('mouseenter', onPopoverEnter);
    popoverEl.removeEventListener('mouseleave', onPopoverLeave);

    if (typeof document.removeEventListener === 'function') {
      document.removeEventListener('click', onGlobalClick, true);
      document.removeEventListener('keydown', onGlobalKeyDown, true);
    }
    if (typeof window.removeEventListener === 'function') {
      window.removeEventListener('resize', onWindowResize);
      window.removeEventListener('popstate', onWindowPopState);
    }
    if (origPushState && window.history) {
      window.history.pushState = origPushState;
      origPushState = null;
    }
    if (origReplaceState && window.history) {
      window.history.replaceState = origReplaceState;
      origReplaceState = null;
    }

    if (host.parentNode) {
      host.parentNode.removeChild(host);
    }
    if (portalHost.parentNode) {
      portalHost.parentNode.removeChild(portalHost);
    }

    try {
      delete window[UPDATE_NAME];
    } catch (_err) {
      window[UPDATE_NAME] = undefined;
    }
    try {
      delete window[UNMOUNT_NAME];
    } catch (_err) {
      window[UNMOUNT_NAME] = undefined;
    }
    try {
      delete window[REVEAL_NAME];
    } catch (_err) {
      window[REVEAL_NAME] = undefined;
    }
  };

  mountHostElement(currentVm.position);
  renderAll();
  syncHostWorkspaceContextIfChanged(true);
  scheduleReconcile();
})();`;
}
