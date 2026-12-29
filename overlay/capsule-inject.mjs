/**
 * Builds a self-contained, zero-dependency IIFE string for CDP injection into
 * Electron/IDE renderer windows. Mounts a Shadow DOM topbar capsule v2 with
 * three-tier progressive disclosure:
 * - Tier 0: sleek topbar pill with tabular-nums, 2px micro-progress bar, 20s doneLatch, and acked failure dot
 * - Tier 1: read-only 300px frosted 3-section summary card across active/needs_input/just_completed/alert/idle states
 * - Tier 2: click-stable 368px frosted popover with compact header, accordion inline reply (draft memory + replyTask RPC),
 *           368x112px Canvas miniature pixel-office stage (desks, lounge, gitcat, coffee machine, desk props), and deduplicated Run rows with hover inline actions
 */

import { CAPSULE_SPRITES } from './capsule-sprites.mjs';
import {
  CHAR_SPRITE_KEYS,
  MINI_OFFICE_HEIGHT,
  MINI_OFFICE_WIDTH,
  assignSpriteVariantKey,
  computeMiniOfficeStageModel,
  createMiniOfficeRenderer,
  inferAgentActivity,
} from './capsule-mini-office.mjs';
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
  computeFailureSignature,
  createCapsuleInteractionController,
  formatElapsed,
  mapTaskStatusBubble,
  normalizeOverlayLocale,
  normalizeRoleKey,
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
export const REPLY_RESULT_HOOK_NAME = '__castrunOverlayReplyResult';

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
  --cr-pill-bg: rgba(15, 23, 42, 0.06);
  --cr-pill-bg-hover: rgba(15, 23, 42, 0.12);
  --cr-pill-border: rgba(15, 23, 42, 0.14);
  --cr-fg: #1e293b;
  --cr-muted: #475569;
  --cr-popover-bg: rgba(255, 255, 255, 0.96);
  --cr-glass-bg: rgba(255, 255, 255, 0.86);
  --cr-popover-border: rgba(15, 23, 42, 0.14);
  --cr-surface: rgba(15, 23, 42, 0.045);
  --cr-surface-hover: rgba(15, 23, 42, 0.085);
  --cr-shadow: 0 14px 36px rgba(15, 23, 42, 0.16), 0 2px 8px rgba(15, 23, 42, 0.08);
  --cr-stage-bg: linear-gradient(180deg, rgba(241, 245, 249, 0.82) 0%, rgba(226, 232, 240, 0.72) 100%);
  --cr-floor: rgba(15, 23, 42, 0.16);
  --cr-track: rgba(15, 23, 42, 0.12);
  --cr-input-bg: rgba(255, 255, 255, 0.95);
  --cr-overflow-active-bg: rgba(219, 234, 254, 0.94);
  --cr-overflow-active-fg: #1d4ed8;
  --cr-overflow-active-border: rgba(59, 130, 246, 0.35);
  --cr-overflow-queued-bg: rgba(241, 245, 249, 0.94);
  --cr-overflow-queued-fg: #334155;
  --cr-overflow-queued-border: rgba(100, 116, 139, 0.35);
  --cr-overflow-done-bg: rgba(220, 252, 231, 0.94);
  --cr-overflow-done-fg: #15803d;
  --cr-overflow-done-border: rgba(34, 197, 94, 0.35);
}
:host([data-theme="dark"]) {
  --cr-bg: rgba(24, 24, 27, 0.94);
  --cr-pill-bg: rgba(255, 255, 255, 0.07);
  --cr-pill-bg-hover: rgba(255, 255, 255, 0.13);
  --cr-pill-border: rgba(255, 255, 255, 0.13);
  --cr-fg: #e2e8f0;
  --cr-muted: #94a3b8;
  --cr-popover-bg: rgba(24, 24, 27, 0.96);
  --cr-glass-bg: rgba(24, 24, 27, 0.84);
  --cr-popover-border: rgba(255, 255, 255, 0.12);
  --cr-surface: rgba(255, 255, 255, 0.05);
  --cr-surface-hover: rgba(255, 255, 255, 0.1);
  --cr-shadow: 0 16px 38px rgba(0, 0, 0, 0.52), 0 2px 8px rgba(0, 0, 0, 0.34);
  --cr-stage-bg: linear-gradient(180deg, rgba(30, 41, 59, 0.55) 0%, rgba(15, 23, 42, 0.72) 100%);
  --cr-floor: rgba(255, 255, 255, 0.16);
  --cr-track: rgba(255, 255, 255, 0.14);
  --cr-input-bg: rgba(9, 9, 11, 0.72);
  --cr-overflow-active-bg: rgba(30, 58, 138, 0.88);
  --cr-overflow-active-fg: #bfdbfe;
  --cr-overflow-active-border: rgba(96, 165, 250, 0.45);
  --cr-overflow-queued-bg: rgba(30, 41, 59, 0.88);
  --cr-overflow-queued-fg: #e2e8f0;
  --cr-overflow-queued-border: rgba(148, 163, 184, 0.4);
  --cr-overflow-done-bg: rgba(20, 83, 45, 0.88);
  --cr-overflow-done-fg: #bbf7d0;
  --cr-overflow-done-border: rgba(74, 222, 128, 0.45);
}
* {
  box-sizing: border-box;
  -webkit-app-region: no-drag;
  app-region: no-drag;
}

/* Tier 0: Capsule Pill */
.cr-capsule {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  height: 24px;
  padding: 0 9px;
  border-radius: 999px;
  border: 1px solid var(--cr-pill-border);
  background: var(--cr-pill-bg);
  color: var(--cr-fg);
  font-size: 11px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  cursor: pointer;
  white-space: nowrap;
  outline: none;
  transition: background-color 120ms ease, color 120ms ease, border-color 120ms ease;
}
.cr-capsule:hover {
  background: var(--cr-pill-bg-hover);
}
.cr-capsule.is-icon {
  width: 28px;
  min-width: 28px;
  padding: 0;
  border-color: transparent;
  background: transparent;
}
.cr-capsule.is-icon:hover {
  background: var(--cr-pill-bg-hover);
}
.cr-capsule.tone-active {
  background: rgba(59, 130, 246, 0.14);
  border-color: rgba(59, 130, 246, 0.3);
}
.cr-capsule.tone-active:hover {
  background: rgba(59, 130, 246, 0.22);
}
.cr-capsule.tone-warn {
  background: rgba(245, 158, 11, 0.16);
  border-color: rgba(245, 158, 11, 0.34);
}
.cr-capsule.tone-warn:hover {
  background: rgba(245, 158, 11, 0.24);
}
.cr-capsule.tone-needs-input {
  background: rgba(245, 158, 11, 0.18);
  border-color: rgba(245, 158, 11, 0.42);
}
.cr-capsule.tone-needs-input:hover {
  background: rgba(245, 158, 11, 0.26);
}
.cr-capsule.tone-bad {
  background: rgba(239, 68, 68, 0.16);
  border-color: rgba(239, 68, 68, 0.34);
}
.cr-capsule.tone-bad:hover {
  background: rgba(239, 68, 68, 0.24);
}
.cr-capsule.tone-ok {
  background: rgba(34, 197, 94, 0.16);
  border-color: rgba(34, 197, 94, 0.36);
}
.cr-capsule.tone-ok:hover {
  background: rgba(34, 197, 94, 0.24);
}
.cr-progress-track {
  position: absolute;
  left: 7px;
  right: 7px;
  bottom: 1px;
  height: 2px;
  border-radius: 999px;
  background: var(--cr-track);
  overflow: hidden;
  pointer-events: none;
}
.cr-progress-fill {
  display: block;
  height: 100%;
  border-radius: 999px;
  background: #3b82f6;
  transition: width 220ms ease;
}
.cr-progress-fill.tone-needs-input { background: #f59e0b; }
.cr-progress-fill.tone-ok { background: #22c55e; }
.cr-progress-fill.tone-warn { background: #f59e0b; }
.cr-progress-fill.tone-bad { background: #ef4444; }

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
.cr-dot.tone-ok { background: #22c55e; animation: none; }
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
  font-variant-numeric: tabular-nums;
}
.cr-sep {
  opacity: 0.45;
}
.cr-seg-warn { color: #f59e0b; }
.cr-seg-needs-input { color: #f59e0b; font-weight: 600; font-variant-numeric: tabular-nums; }
.cr-seg-bad { color: #ef4444; }
.cr-seg-info { color: #38bdf8; }
.cr-seg-ok { color: #22c55e; font-weight: 600; font-variant-numeric: tabular-nums; }

/* Tier 1: Frosted 3-Section Read-Only Summary Card (300px) */
.cr-hover-bubble {
  position: fixed;
  width: 300px;
  max-width: calc(100vw - 16px);
  display: none;
  flex-direction: column;
  border-radius: 10px;
  border: 1px solid var(--cr-popover-border);
  background: var(--cr-popover-bg);
  color: var(--cr-fg);
  box-shadow: var(--cr-shadow);
  font-size: 11px;
  line-height: 1.35;
  overflow: hidden;
  pointer-events: none;
  transform-origin: top right;
  z-index: 2147483000;
}
.cr-hover-bubble.is-open {
  display: flex;
  animation: cr-pop-in 130ms cubic-bezier(0.22, 1, 0.36, 1) both;
}
.cr-hover-bubble[data-motion="static"].is-open {
  animation: none;
}
@media (prefers-reduced-motion: reduce) {
  .cr-hover-bubble.is-open {
    animation: none;
  }
}
.cr-hover-bubble.tone-needs-input {
  border-color: rgba(245, 158, 11, 0.45);
}
.cr-hover-bubble.tone-ok {
  border-color: rgba(34, 197, 94, 0.45);
}
.cr-hover-bubble.tone-failed {
  border-color: rgba(239, 68, 68, 0.45);
}
.cr-hover-bubble.tone-paused {
  border-color: rgba(245, 158, 11, 0.45);
}
.cr-hc-header {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 8px 10px 7px;
  border-bottom: 1px solid var(--cr-popover-border);
}
.cr-hc-head-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.cr-hc-head-left {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  flex: 1;
}
.cr-hc-badge-icon {
  flex-shrink: 0;
  font-size: 11px;
  line-height: 1;
}
.cr-hc-title {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--cr-fg);
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cr-hc-meta {
  flex-shrink: 0;
  font-size: 10px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  color: var(--cr-muted);
  white-space: nowrap;
}
.cr-hc-badges {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
}
.cr-hc-badge {
  display: inline-flex;
  align-items: center;
  height: 16px;
  padding: 0 5px;
  border-radius: 999px;
  font-size: 9.5px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  background: var(--cr-surface);
  color: var(--cr-muted);
  max-width: 110px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cr-hc-badge.is-lock {
  background: rgba(56, 189, 248, 0.15);
  color: #38bdf8;
}
.cr-hc-badge.is-warn {
  background: rgba(245, 158, 11, 0.16);
  color: #f59e0b;
}
.cr-hc-badge.is-info {
  background: rgba(59, 130, 246, 0.16);
  color: #60a5fa;
}
.cr-hc-badge.is-bad {
  background: rgba(239, 68, 68, 0.16);
  color: #ef4444;
}
.cr-hc-progress-track {
  width: 100%;
  height: 2.5px;
  border-radius: 999px;
  background: var(--cr-track);
  overflow: hidden;
}
.cr-hc-progress-fill {
  height: 100%;
  border-radius: 999px;
  background: #3b82f6;
  transition: width 220ms ease;
}
.cr-hc-progress-fill.tone-needs-input,
.cr-hc-progress-fill.tone-paused {
  background: #f59e0b;
}
.cr-hc-progress-fill.tone-ok {
  background: #22c55e;
}
.cr-hc-progress-fill.tone-failed {
  background: #ef4444;
}
.cr-hc-body {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 7px 10px;
}
.cr-hc-ni-box {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 6px 8px;
  border-radius: 7px;
  border: 1px solid rgba(245, 158, 11, 0.34);
  background: rgba(245, 158, 11, 0.1);
}
.cr-hc-ni-head {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  font-size: 10.5px;
  font-weight: 600;
  color: #f59e0b;
}
.cr-hc-ni-role {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cr-hc-ni-question {
  font-size: 11px;
  font-weight: 500;
  color: var(--cr-fg);
  line-height: 1.4;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  word-break: break-word;
}
.cr-hc-ni-extra {
  font-size: 10px;
  font-weight: 600;
  color: #f59e0b;
}
.cr-hc-agent-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.cr-hc-agent-row {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  font-size: 10.5px;
}
.cr-hc-agent-role {
  flex-shrink: 0;
  font-weight: 600;
  color: var(--cr-fg);
  max-width: 76px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cr-hc-agent-worker {
  flex-shrink: 0;
  font-size: 9.5px;
  padding: 0 4px;
  border-radius: 4px;
  background: var(--cr-surface);
  color: var(--cr-muted);
  white-space: nowrap;
}
.cr-hc-agent-detail {
  flex: 1;
  min-width: 0;
  color: var(--cr-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cr-hc-overflow-row {
  display: flex;
  align-items: center;
  gap: 4px;
  margin-top: 2px;
}
.cr-hc-summary-text {
  font-size: 11px;
  color: var(--cr-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cr-hc-done-box {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 6px 8px;
  border-radius: 7px;
  border: 1px solid rgba(34, 197, 94, 0.34);
  background: rgba(34, 197, 94, 0.1);
}
.cr-hc-done-title {
  font-size: 11px;
  font-weight: 600;
  color: #22c55e;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cr-hc-done-meta {
  font-size: 10.5px;
  font-variant-numeric: tabular-nums;
  color: var(--cr-muted);
}
.cr-hc-alert-box {
  padding: 6px 8px;
  border-radius: 7px;
  border: 1px solid rgba(239, 68, 68, 0.32);
  background: rgba(239, 68, 68, 0.1);
  font-size: 11px;
  color: var(--cr-fg);
  line-height: 1.38;
  word-break: break-word;
}
.cr-hc-alert-box.is-warn {
  border-color: rgba(245, 158, 11, 0.34);
  background: rgba(245, 158, 11, 0.1);
}
.cr-hc-run-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.cr-hc-run-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 4px 6px;
  border-radius: 6px;
  background: var(--cr-surface);
  min-width: 0;
}
.cr-hc-run-left {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  flex: 1;
}
.cr-hc-run-name {
  font-size: 10.5px;
  font-weight: 500;
  color: var(--cr-fg);
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cr-hc-run-meta {
  flex-shrink: 0;
  font-size: 10px;
  font-variant-numeric: tabular-nums;
  color: var(--cr-muted);
  white-space: nowrap;
}
.cr-hc-empty {
  padding: 4px 2px;
  font-size: 10.5px;
  color: var(--cr-muted);
  text-align: center;
}
.cr-hc-footer {
  padding: 5px 10px;
  border-top: 1px solid var(--cr-popover-border);
  font-size: 10px;
  color: var(--cr-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* Tier 2: Click-Stable Popover (368px) */
.cr-popover {
  position: fixed;
  width: 368px;
  max-width: calc(100vw - 16px);
  border-radius: 11px;
  border: 1px solid var(--cr-popover-border);
  background: var(--cr-popover-bg);
  color: var(--cr-fg);
  box-shadow: var(--cr-shadow);
  z-index: 2147483001;
  overflow: hidden;
  display: none;
  flex-direction: column;
  pointer-events: auto;
  transform-origin: top right;
}
@supports (backdrop-filter: blur(16px)) {
  .cr-hover-bubble,
  .cr-popover {
    background: var(--cr-glass-bg);
    backdrop-filter: blur(16px);
    -webkit-backdrop-filter: blur(16px);
  }
}
.cr-popover.is-open {
  display: flex;
  animation: cr-pop-in 150ms cubic-bezier(0.22, 1, 0.36, 1) both;
}
.cr-popover[data-motion="static"].is-open {
  animation: none;
}
@media (prefers-reduced-motion: reduce) {
  .cr-popover.is-open {
    animation: none;
  }
}

/* Header */
.cr-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 11px;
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
  max-width: 105px;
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
  gap: 3px;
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
.cr-icon-btn.is-warn {
  color: #f59e0b;
  background: rgba(245, 158, 11, 0.14);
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

/* Accordion Needs-Input Section */
.cr-needs-input-section {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 11px;
  background: rgba(245, 158, 11, 0.09);
  border-bottom: 1px solid rgba(245, 158, 11, 0.26);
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
.cr-ni-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 9px;
  border-radius: 7px;
  border: 1px solid rgba(245, 158, 11, 0.36);
  background: var(--cr-popover-bg);
}
.cr-ni-card-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.cr-ni-meta {
  font-size: 11px;
  font-weight: 600;
  color: var(--cr-fg);
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cr-ni-detail-btn {
  border: none;
  background: transparent;
  color: #f59e0b;
  font-size: 10px;
  font-weight: 600;
  cursor: pointer;
  padding: 1px 4px;
  border-radius: 4px;
  flex-shrink: 0;
}
.cr-ni-detail-btn:hover {
  background: rgba(245, 158, 11, 0.14);
}
.cr-ni-question {
  font-size: 12px;
  font-weight: 500;
  color: var(--cr-fg);
  line-height: 1.4;
  word-break: break-word;
}
.cr-ni-context {
  font-size: 11px;
  color: var(--cr-muted);
  line-height: 1.35;
  word-break: break-word;
}
.cr-ni-options {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.cr-ni-opt-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 8px;
  border-radius: 6px;
  border: 1px solid var(--cr-pill-border);
  background: var(--cr-surface);
  color: var(--cr-fg);
  font-size: 11px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 120ms ease, border-color 120ms ease;
}
.cr-ni-opt-btn:hover:not(:disabled) {
  background: var(--cr-surface-hover);
  border-color: rgba(245, 158, 11, 0.5);
}
.cr-ni-opt-btn.is-recommended {
  border-color: rgba(245, 158, 11, 0.6);
  background: rgba(245, 158, 11, 0.14);
  color: #f59e0b;
}
.cr-ni-opt-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
.cr-ni-form {
  display: flex;
  align-items: center;
  gap: 5px;
}
.cr-ni-input {
  flex: 1;
  min-width: 0;
  height: 26px;
  padding: 0 8px;
  border-radius: 6px;
  border: 1px solid var(--cr-pill-border);
  background: var(--cr-input-bg);
  color: var(--cr-fg);
  font-size: 11px;
  font-family: inherit;
  outline: none;
  user-select: text;
}
.cr-ni-input:focus {
  border-color: rgba(245, 158, 11, 0.65);
}
.cr-ni-input:disabled {
  opacity: 0.55;
}
.cr-ni-send-btn {
  height: 26px;
  padding: 0 9px;
  border-radius: 6px;
  border: 1px solid rgba(245, 158, 11, 0.55);
  background: rgba(245, 158, 11, 0.18);
  color: #f59e0b;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
  flex-shrink: 0;
}
.cr-ni-send-btn:hover:not(:disabled) {
  background: rgba(245, 158, 11, 0.28);
}
.cr-ni-send-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.cr-ni-feedback {
  font-size: 10px;
  line-height: 1.3;
}
.cr-ni-feedback.is-ok { color: #22c55e; }
.cr-ni-feedback.is-err { color: #ef4444; }
.cr-ni-collapsed {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  padding: 5px 8px;
  border-radius: 6px;
  border: 1px solid rgba(245, 158, 11, 0.25);
  background: var(--cr-popover-bg);
  color: var(--cr-fg);
  font-size: 11px;
  text-align: left;
  cursor: pointer;
}
.cr-ni-collapsed:hover {
  background: var(--cr-surface-hover);
  border-color: rgba(245, 158, 11, 0.5);
}
.cr-ni-collapsed-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--cr-muted);
}
.cr-ni-collapsed-role {
  font-weight: 600;
  color: var(--cr-fg);
  margin-right: 4px;
}
.cr-ni-expand-tag {
  font-size: 10px;
  font-weight: 600;
  color: #f59e0b;
  flex-shrink: 0;
}

/* 368x112px Miniature Pixel-Office Canvas Stage */
.cr-stage-wrap {
  display: flex;
  flex-direction: column;
  border-bottom: 1px solid var(--cr-popover-border);
  background: var(--cr-stage-bg);
}
.cr-stage {
  position: relative;
  width: 100%;
  height: 112px;
  min-height: 112px;
  max-height: 112px;
  padding: 0;
  overflow: hidden;
}
.cr-office-canvas {
  display: block;
  width: 100%;
  height: 112px;
  min-height: 112px;
  max-height: 112px;
  image-rendering: pixelated;
  image-rendering: crisp-edges;
  cursor: default;
}
.cr-stage-flash {
  position: absolute;
  inset: 0;
  pointer-events: none;
  background: rgba(96, 165, 250, 0.24);
  opacity: 0;
  transition: opacity 160ms ease;
  z-index: 3;
}
.cr-stage.is-flash .cr-stage-flash {
  opacity: 1;
}
.cr-stage-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 4px 10px 6px;
}
.cr-stage-overflow {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}
.cr-stage-overflow:empty {
  display: none;
}
.cr-stage-overflow-pill {
  display: inline-flex;
  align-items: center;
  height: 15px;
  padding: 0 5px;
  border-radius: 999px;
  font-size: 9px;
  font-weight: 600;
  line-height: 1;
  font-variant-numeric: tabular-nums;
  border: 1px solid transparent;
  white-space: nowrap;
}
.cr-stage-overflow-pill.is-active {
  background: var(--cr-overflow-active-bg);
  color: var(--cr-overflow-active-fg);
  border-color: var(--cr-overflow-active-border);
}
.cr-stage-overflow-pill.is-queued {
  background: var(--cr-overflow-queued-bg);
  color: var(--cr-overflow-queued-fg);
  border-color: var(--cr-overflow-queued-border);
}
.cr-stage-overflow-pill.is-done {
  background: var(--cr-overflow-done-bg);
  color: var(--cr-overflow-done-fg);
  border-color: var(--cr-overflow-done-border);
}
.cr-stage-hit-layer {
  position: absolute;
  inset: 0;
  pointer-events: none;
  z-index: 1;
}
.cr-stage-hotspot {
  position: absolute;
  border: none;
  padding: 0;
  margin: 0;
  background: transparent;
  pointer-events: none;
}
.cr-stage-caption {
  flex: 1;
  min-width: 0;
  font-size: 10px;
  color: var(--cr-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* Deduplicated Run List */
.cr-runs {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 8px 10px 9px;
  max-height: 230px;
  overflow-y: auto;
}
.cr-runs-empty {
  padding: 10px 4px;
  text-align: center;
  color: var(--cr-muted);
  font-size: 11px;
}
.cr-run-row-card {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 7px 8px;
  border-radius: 7px;
  background: var(--cr-surface);
  border: 1px solid transparent;
  transition: border-color 120ms ease, background-color 120ms ease;
}
.cr-run-row-card:hover,
.cr-run-row-card.is-armed {
  border-color: var(--cr-pill-border);
  background: var(--cr-surface-hover);
}
.cr-run-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  min-height: 20px;
}
.cr-run-main-btn {
  display: flex;
  align-items: center;
  gap: 5px;
  flex: 1;
  min-width: 0;
  border: none;
  background: transparent;
  color: inherit;
  padding: 0;
  text-align: left;
  cursor: pointer;
}
.cr-worker-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  flex-shrink: 0;
}
.cr-run-name-text {
  font-size: 12px;
  font-weight: 500;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cr-ws-badge {
  display: inline-flex;
  align-items: center;
  padding: 0 5px;
  height: 15px;
  border-radius: 999px;
  background: rgba(59, 130, 246, 0.16);
  color: #60a5fa;
  font-size: 9px;
  font-weight: 600;
  flex-shrink: 0;
}
.cr-run-right {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}
.cr-run-meta {
  font-size: 10px;
  color: var(--cr-muted);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.cr-run-actions {
  display: none;
  align-items: center;
  gap: 3px;
}
.cr-run-row-card:hover .cr-run-actions,
.cr-run-row-card.is-armed .cr-run-actions {
  display: inline-flex;
}
.cr-run-row-card:hover .cr-run-meta,
.cr-run-row-card.is-armed .cr-run-meta {
  display: none;
}
.cr-mini-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 20px;
  padding: 0 6px;
  border-radius: 5px;
  border: 1px solid var(--cr-pill-border);
  background: var(--cr-popover-bg);
  color: var(--cr-fg);
  font-size: 10px;
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
}
.cr-mini-btn:hover {
  background: var(--cr-surface-hover);
}
.cr-mini-btn.is-copied {
  border-color: rgba(34, 197, 94, 0.55);
  color: #22c55e;
}
.cr-mini-btn.is-danger {
  border-color: rgba(239, 68, 68, 0.45);
  color: #f87171;
}
.cr-mini-btn.is-danger-armed {
  background: #dc2626;
  border-color: #dc2626;
  color: #ffffff;
}
.cr-run-bar-track {
  width: 100%;
  height: 2.5px;
  border-radius: 999px;
  background: var(--cr-track);
  overflow: hidden;
}
.cr-run-bar-fill {
  height: 100%;
  border-radius: 999px;
  background: #3b82f6;
}
.cr-run-sub {
  font-size: 10px;
  color: var(--cr-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* Context Menu */
.cr-context-menu {
  position: fixed;
  min-width: 152px;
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
@keyframes cr-pop-in {
  0% { opacity: 0; transform: translateY(-4px) scale(0.97); }
  100% { opacity: 1; transform: translateY(0) scale(1); }
}
`;

export function isEligibleHostDocument(doc, win, hostId) {
  if (!doc || !win) {
    return false;
  }

  try {
    if (win.top !== undefined && win.top !== null && win !== win.top) {
      return false;
    }
    if (win.frameElement !== undefined && win.frameElement !== null) {
      return false;
    }
  } catch (_err) {
    return false;
  }

  if (typeof doc.contentType === 'string' && doc.contentType.trim()) {
    const ct = doc.contentType.trim().toLowerCase().split(';')[0].trim();
    if (ct !== 'text/html' && ct !== 'application/xhtml+xml') {
      return false;
    }
  }

  const body = doc.body;
  if (!body || typeof body !== 'object') {
    return false;
  }

  const isOwnNode = (el) => {
    if (!el || typeof el !== 'object') return false;
    if (
      el.id === 'castrun-topbar-capsule-root' ||
      el.id === 'castrun-topbar-capsule-portal'
    ) {
      return true;
    }
    if (typeof el.getAttribute === 'function') {
      try {
        if (el.getAttribute('data-castrun-overlay') === 'true') return true;
      } catch (_err) {
        // ignore
      }
    }
    return false;
  };

  if (body.children && typeof body.children.length === 'number') {
    const rawKids = Array.isArray(body.children) ? body.children : Array.from(body.children);
    const nonOverlayKids = rawKids.filter((ch) => ch && !isOwnNode(ch));
    const contentKids = nonOverlayKids.filter((ch) => {
      const tag = String(ch.tagName || '').toUpperCase();
      return tag !== 'SCRIPT' && tag !== 'STYLE' && tag !== 'LINK' && tag !== 'NOSCRIPT';
    });

    if (
      contentKids.length > 0 &&
      contentKids.every((ch) => String(ch.tagName || '').toUpperCase() === 'PRE')
    ) {
      return false;
    }

    if (contentKids.length === 0) {
      let hasRegisteredAnchor = false;
      const probeSelectors = [
        '.monaco-workbench',
        '.monaco-workbench .part.titlebar > .titlebar-container > .titlebar-right',
        '.part.titlebar .titlebar-right',
        '.titlebar-right',
        '[class*="@container/titlebar"]',
        '.part.titlebar .window-controls-container',
        '.window-controls-container',
        '#ag-usage-monitor-capsule',
        '.wm-capsule-host',
        '[data-ag-overlay-host="1"]',
        '#usage-monitor-capsule-root',
      ];
      for (const sel of probeSelectors) {
        if (typeof doc.querySelectorAll === 'function') {
          try {
            const list = doc.querySelectorAll(sel);
            if (list && list.length > 0) {
              hasRegisteredAnchor = true;
              break;
            }
          } catch (_err) {
            // ignore
          }
        }
        if (typeof doc.querySelector === 'function') {
          try {
            if (doc.querySelector(sel)) {
              hasRegisteredAnchor = true;
              break;
            }
          } catch (_err) {
            // ignore
          }
        }
      }
      if (!hasRegisteredAnchor) {
        return false;
      }
    }
  }

  const normHostId = typeof hostId === 'string' ? hostId.trim().toLowerCase() : '';
  const isIdeHost =
    normHostId === 'vscode' ||
    normHostId === 'cursor' ||
    normHostId === 'codebuddy' ||
    normHostId === 'antigravity_ide';

  if (isIdeHost) {
    const workbenches = [];
    if (typeof doc.querySelectorAll === 'function') {
      try {
        const nodes = doc.querySelectorAll('.monaco-workbench');
        if (nodes && nodes.length > 0) {
          for (const n of nodes) {
            if (n) workbenches.push(n);
          }
        }
      } catch (_err) {
        // ignore
      }
    }
    if (workbenches.length === 0 && typeof doc.querySelector === 'function') {
      try {
        const single = doc.querySelector('.monaco-workbench');
        if (single) workbenches.push(single);
      } catch (_err) {
        // ignore
      }
    }
    const isVisibleWorkbench = (wb) => {
      if (!wb || typeof wb !== 'object') return false;
      if (typeof wb.hasAttribute === 'function') {
        try {
          if (wb.hasAttribute('hidden')) return false;
        } catch (_err) {
          // ignore
        }
      } else if (typeof wb.getAttribute === 'function') {
        try {
          if (wb.getAttribute('hidden') !== null) return false;
        } catch (_err) {
          // ignore
        }
      }
      if (typeof win.getComputedStyle === 'function') {
        try {
          const cs = win.getComputedStyle(wb);
          if (cs && (cs.display === 'none' || cs.visibility === 'hidden')) {
            return false;
          }
        } catch (_err) {
          // ignore
        }
      }
      if (typeof wb.getBoundingClientRect === 'function') {
        try {
          const r = wb.getBoundingClientRect();
          if (
            r &&
            ((typeof r.width === 'number' && r.width <= 0) ||
              (typeof r.height === 'number' && r.height <= 0))
          ) {
            return false;
          }
        } catch (_err) {
          // ignore
        }
      }
      return true;
    };

    if (!workbenches.some(isVisibleWorkbench)) {
      return false;
    }
  }

  return true;
}

export function buildInjectScript(initialOptions = {}) {
  const safeInit = JSON.stringify({
    snapshot: initialOptions.snapshot || null,
    config: initialOptions.config || null,
    origin: initialOptions.origin || null,
    hostId: initialOptions.hostId || null,
    acknowledgedFailureSig:
      typeof initialOptions.acknowledgedFailureSig === 'string'
        ? initialOptions.acknowledgedFailureSig.trim()
        : '',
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
    `const CAPSULE_SPRITES = ${JSON.stringify(CAPSULE_SPRITES)};`,
    `const MINI_OFFICE_WIDTH = ${JSON.stringify(MINI_OFFICE_WIDTH)};`,
    `const MINI_OFFICE_HEIGHT = ${JSON.stringify(MINI_OFFICE_HEIGHT)};`,
    `const CHAR_SPRITE_KEYS = ${JSON.stringify(CHAR_SPRITE_KEYS)};`,
    formatElapsed.toString(),
    resolveWorkerColor.toString(),
    normalizeOverlayLocale.toString(),
    resolveOverlayLocale.toString(),
    tCapsule.toString(),
    normalizeRoleKey.toString(),
    computeFailureSignature.toString(),
    resolveOverlayRoleLabel.toString(),
    mapTaskStatusBubble.toString(),
    computeCapsuleViewModel.toString(),
    createCapsuleInteractionController.toString(),
    isEligibleHostDocument.toString(),
    resolveAnchorPlacement.toString(),
    assignSpriteVariantKey.toString(),
    inferAgentActivity.toString(),
    computeMiniOfficeStageModel.toString(),
    createMiniOfficeRenderer.toString(),
  ].join('\n');

  return `(() => {
  'use strict';
  const ROOT_ID = ${JSON.stringify(ROOT_ELEMENT_ID)};
  const PORTAL_ID = ${JSON.stringify(PORTAL_ELEMENT_ID)};
  const RPC_NAME = ${JSON.stringify(RPC_BINDING_NAME)};
  const UPDATE_NAME = ${JSON.stringify(UPDATE_HOOK_NAME)};
  const UNMOUNT_NAME = ${JSON.stringify(UNMOUNT_HOOK_NAME)};
  const REVEAL_NAME = ${JSON.stringify(REVEAL_HOOK_NAME)};
  const REPLY_RESULT_NAME = ${JSON.stringify(REPLY_RESULT_HOOK_NAME)};
  const INITIAL_OPTIONS = ${safeInit};
  const CSS_TEXT = ${JSON.stringify(STYLESHEET)};
  const HOVER_CARD_WIDTH = 300;
  const POPOVER_WIDTH = 368;
  const CONTEXT_MENU_WIDTH = 158;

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

  let currentSnapshot = INITIAL_OPTIONS.snapshot || { origin: INITIAL_OPTIONS.origin || 'local' };
  let currentConfig = INITIAL_OPTIONS.config || null;
  let doneLatch = null;
  let doneLatchTimer = null;
  let acknowledgedFailureSig =
    typeof INITIAL_OPTIONS.acknowledgedFailureSig === 'string'
      ? INITIAL_OPTIONS.acknowledgedFailureSig.trim()
      : '';
  let prevHadActiveRun = false;
  let lastActiveRunMeta = null;

  function buildRuntimeOpts() {
    return {
      hostLang: readHostLanguage(),
      nowMs: Date.now(),
      doneLatch,
      acknowledgedFailureSig,
      workspaceHint: readHostWorkspaceHint(),
    };
  }

  let currentVm = computeCapsuleViewModel(currentSnapshot, currentConfig, buildRuntimeOpts());
  if (currentVm.activeCount > 0) {
    prevHadActiveRun = true;
    const firstActive = currentVm.runs.find((r) => r.isActive) || currentVm.runs[0] || null;
    lastActiveRunMeta = firstActive
      ? {
          runId: firstActive.runId,
          runName: firstActive.runName,
          completedCount: firstActive.completedCount,
          totalCount: firstActive.taskCount,
        }
      : {
          runId: currentVm.activeRunId || '',
          runName: '',
          completedCount: currentVm.completedTasks,
          totalCount: currentVm.totalTasks,
        };
  }

  let currentPlacement = null;
  let unmountedWaitSinceMs = 0;
  let unmountedWaitElapsedMs = 0;
  let lastPayloadSignature = '';
  let contextMenuOpen = false;
  let lastMenuPos = { x: undefined, y: undefined };
  let copiedRunId = null;
  let copiedTimer = null;
  let reconcileTimer = null;
  let unmounted = false;
  let hasRendered = false;
  let revealInFlight = false;
  let lastWorkspaceHintSig = '';
  let routeSyncTimer = null;
  let origPushState = null;
  let origReplaceState = null;
  let lastTriggerClickAt = 0;
  let suppressPopoverRender = false;
  let currentHostTheme = 'dark';
  let miniOfficeCtrl = null;
  let stageWrapEl = null;
  let stageEl = null;
  let officeCanvasEl = null;
  let stageFooterEl = null;
  let stageOverflowEl = null;
  let stageHitLayerEl = null;
  let stageFlashEl = null;
  let stageCaptionEl = null;
  let defaultStageCaption = '';
  let hoverStageCaption = '';
  let lastHoverHitKey = '';
  let tempStageCaption = '';
  let tempCaptionTimer = null;
  let stageFlashTimer = null;
  let replySeq = 0;
  const pendingReplies = Object.create(null);
  const replyStateByKey = Object.create(null);
  const replyOkTimers = new Set();

  function t(key, params) {
    return tCapsule(currentVm.locale, key, params);
  }

  function clearDoneLatch() {
    if (doneLatchTimer !== null) {
      clearTimeout(doneLatchTimer);
      doneLatchTimer = null;
    }
    if (doneLatch !== null) {
      doneLatch = null;
      return true;
    }
    return false;
  }

  function acknowledgeAlerts() {
    let changed = clearDoneLatch();
    let newlyAckedSig = '';
    if (currentVm.failureSignature && acknowledgedFailureSig !== currentVm.failureSignature) {
      acknowledgedFailureSig = currentVm.failureSignature;
      newlyAckedSig = currentVm.failureSignature;
      changed = true;
    }
    if (newlyAckedSig) {
      callRpc({
        action: 'acknowledgeFailure',
        origin: currentVm.origin,
        failureSignature: newlyAckedSig,
      });
    }
    if (changed) {
      currentVm = computeCapsuleViewModel(currentSnapshot, currentConfig, buildRuntimeOpts());
      renderTrigger();
      renderHoverBubble();
    }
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

  const hoverBubbleEl = document.createElement('div');
  hoverBubbleEl.className = 'cr-hover-bubble';
  hoverBubbleEl.setAttribute('role', 'status');

  const popoverEl = document.createElement('div');
  popoverEl.className = 'cr-popover';
  popoverEl.setAttribute('role', 'dialog');
  popoverEl.setAttribute('aria-label', t('aria_popover'));

  const menuEl = document.createElement('div');
  menuEl.className = 'cr-context-menu';
  menuEl.setAttribute('role', 'menu');

  shadow.appendChild(triggerBtn);
  portalShadow.appendChild(hoverBubbleEl);
  portalShadow.appendChild(popoverEl);
  portalShadow.appendChild(menuEl);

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
    const prevTheme = currentHostTheme;
    currentHostTheme = theme;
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
    if (
      prevTheme !== theme &&
      miniOfficeCtrl &&
      typeof interactionCtrl !== 'undefined' &&
      interactionCtrl.getState().tier2Open
    ) {
      miniOfficeCtrl.renderFrame();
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

  function clearHostFixedStyle() {
    host.style.position = '';
    host.style.top = '';
    host.style.right = '';
    host.style.zIndex = '';
  }

  function describeIneligibleDocumentReason(doc, win, hostId) {
    if (!doc || !win) return 'missing_document';
    try {
      if (win.top !== undefined && win.top !== null && win !== win.top) return 'subframe';
      if (win.frameElement !== undefined && win.frameElement !== null) return 'subframe';
    } catch (_err) {
      return 'subframe';
    }
    if (typeof doc.contentType === 'string' && doc.contentType.trim()) {
      const ct = doc.contentType.trim().toLowerCase().split(';')[0].trim();
      if (ct !== 'text/html' && ct !== 'application/xhtml+xml') {
        return 'non_html_document';
      }
    }
    if (!doc.body) return 'missing_body';
    if (doc.body.children && typeof doc.body.children.length === 'number') {
      const rawKids = Array.isArray(doc.body.children) ? doc.body.children : Array.from(doc.body.children);
      const contentKids = rawKids.filter((ch) => {
        if (!ch || ch === host || ch === portalHost) return false;
        const tag = String(ch.tagName || '').toUpperCase();
        return tag !== 'SCRIPT' && tag !== 'STYLE' && tag !== 'LINK' && tag !== 'NOSCRIPT';
      });
      if (
        contentKids.length > 0 &&
        contentKids.every((ch) => String(ch.tagName || '').toUpperCase() === 'PRE')
      ) {
        return 'plain_file_view';
      }
    }
    const normHostId = typeof hostId === 'string' ? hostId.trim().toLowerCase() : '';
    if (
      normHostId === 'vscode' ||
      normHostId === 'cursor' ||
      normHostId === 'codebuddy' ||
      normHostId === 'antigravity_ide'
    ) {
      return 'missing_workbench';
    }
    return 'ineligible_document';
  }

  function detachForUnmountedWait(reason) {
    const cleanReason = String(reason || 'no_valid_titlebar');
    if (unmountedWaitSinceMs === 0) {
      unmountedWaitSinceMs = Date.now();
      unmountedWaitElapsedMs = 0;
    }
    hideContextMenu();
    if (typeof interactionCtrl !== 'undefined' && interactionCtrl) {
      interactionCtrl.closeTier2();
      if (interactionCtrl.getState().tier1Open) {
        interactionCtrl.onEscape();
      }
    }
    hoverBubbleEl.classList.remove('is-open');
    popoverEl.classList.remove('is-open');
    if (typeof stopMiniOffice === 'function') {
      stopMiniOffice();
    }
    clearHostFixedStyle();
    if (host.parentNode) {
      host.parentNode.removeChild(host);
    }
    if (portalHost.parentNode) {
      portalHost.parentNode.removeChild(portalHost);
    }
    window.__castrunOverlayState = {
      mounted: false,
      strategy: 'unmounted_wait',
      reason: cleanReason,
    };
    return false;
  }

  function mountHostElement(position) {
    if (!isEligibleHostDocument(document, window, INITIAL_OPTIONS.hostId)) {
      const reason = describeIneligibleDocumentReason(document, window, INITIAL_OPTIONS.hostId);
      currentPlacement = {
        strategy: 'unmounted_wait',
        relation: 'none',
        anchor: null,
        container: null,
        fixed: false,
        selector: null,
        reason,
      };
      return detachForUnmountedWait(reason);
    }

    const placement = resolveAnchorPlacement(document, position, {
      hostId: INITIAL_OPTIONS.hostId,
      win: window,
    });
    currentPlacement = placement;
    const targetContainer = placement && placement.container ? placement.container : null;
    if (!placement || placement.strategy === 'unmounted_wait' || !targetContainer) {
      return detachForUnmountedWait((placement && placement.reason) || 'no_valid_titlebar');
    }

    unmountedWaitSinceMs = 0;
    unmountedWaitElapsedMs = 0;
    clearHostFixedStyle();
    ensurePortalMounted();

    let moved = false;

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

    window.__castrunOverlayState = {
      mounted: true,
      strategy: placement.strategy,
      selector: placement.selector || null,
      reason: null,
    };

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
    const wasConnected = Boolean(
      host.parentNode && (host.isConnected === undefined || host.isConnected)
    );
    const moved = mountHostElement(currentVm.position);
    const nowConnected = Boolean(
      host.parentNode && (host.isConnected === undefined || host.isConnected)
    );
    if (nowConnected && (!hasRendered || !wasConnected)) {
      renderAll();
    } else if (moved && nowConnected) {
      detectHostTheme();
      const st = interactionCtrl.getState();
      if (st.tier2Open) {
        positionFloatingEl(popoverEl, POPOVER_WIDTH);
      } else if (st.tier1Open) {
        positionFloatingEl(hoverBubbleEl, HOVER_CARD_WIDTH);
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
    const isWaiting = !currentPlacement || currentPlacement.strategy === 'unmounted_wait';
    let delayMs = 1500;
    if (isWaiting) {
      const wallElapsed =
        unmountedWaitSinceMs > 0 ? Math.max(0, Date.now() - unmountedWaitSinceMs) : 0;
      const effectiveElapsed = Math.max(unmountedWaitElapsedMs, wallElapsed);
      delayMs = effectiveElapsed < 5000 ? 500 : 1500;
    } else {
      const hostConnected = Boolean(
        host.parentNode && (host.isConnected === undefined || host.isConnected)
      );
      const portalConnected = Boolean(
        portalHost.parentNode && (portalHost.isConnected === undefined || portalHost.isConnected)
      );
      delayMs = !hostConnected || !portalConnected ? 500 : 1500;
    }
    reconcileTimer = setTimeout(() => {
      reconcileTimer = null;
      if (isWaiting) {
        unmountedWaitElapsedMs += delayMs;
      }
      reconcilePlacement();
    }, delayMs);
    if (reconcileTimer && typeof reconcileTimer.unref === 'function') {
      reconcileTimer.unref();
    }
  }

  function positionFloatingEl(el, preferWidth, alignX, alignY) {
    const vw = window.innerWidth || 1280;
    const vh = window.innerHeight || 720;
    const maxW = Math.max(160, vw - 16);
    const elRect = el && typeof el.getBoundingClientRect === 'function'
      ? el.getBoundingClientRect()
      : null;
    const width = elRect && Number.isFinite(elRect.width) && elRect.width > 0
      ? Math.min(elRect.width, maxW)
      : Math.min(preferWidth, maxW);
    const measuredHeight = elRect && Number.isFinite(elRect.height) && elRect.height > 0
      ? elRect.height
      : 120;
    let left;
    let top;
    if (typeof alignX === 'number' && typeof alignY === 'number') {
      left = Math.min(Math.max(8, alignX), Math.max(8, vw - width - 8));
      top = Math.min(Math.max(8, alignY), Math.max(8, vh - measuredHeight - 8));
    } else {
      const rect = typeof triggerBtn.getBoundingClientRect === 'function'
        ? triggerBtn.getBoundingClientRect()
        : { right: vw - 16, bottom: 32, left: vw - 100 };
      left = Math.min(Math.max(8, rect.right - width), Math.max(8, vw - width - 8));
      top = Math.min(Math.max(8, rect.bottom + 6), Math.max(8, vh - measuredHeight - 8));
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

  function createPauseToggleSvg(isPaused) {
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
    if (isPaused) {
      svg.appendChild(createSvgEl('polygon', { points: '6 4 20 12 6 20 6 4' }));
    } else {
      svg.appendChild(createSvgEl('rect', { x: '6', y: '4', width: '4', height: '16' }));
      svg.appendChild(createSvgEl('rect', { x: '14', y: '4', width: '4', height: '16' }));
    }
    return svg;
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

  function hideContextMenu() {
    if (!contextMenuOpen) return;
    contextMenuOpen = false;
    menuEl.classList.remove('is-open');
  }

  function emitOpenPanel(extra = {}) {
    lastTriggerClickAt = 0;
    acknowledgeAlerts();
    interactionCtrl.closeTier2();
    hideContextMenu();
    callRpc({
      action: 'openPanel',
      origin: currentVm.origin,
      ...readHostWorkspaceHint(),
      ...extra,
    });
  }

  function renderContextMenu(x, y) {
    if (!host.parentNode || !currentPlacement || currentPlacement.strategy === 'unmounted_wait') {
      hideContextMenu();
      return;
    }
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
      {
        label: t('open_panel'),
        onClick: () => {
          emitOpenPanel();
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
    positionFloatingEl(menuEl, CONTEXT_MENU_WIDTH, x, y);
  }

  const interactionCtrl = createCapsuleInteractionController({
    hoverEnterDelayMs: 220,
    hoverLeaveDelayMs: 160,
    confirmLockMs: 4000,
    onAcknowledge: () => {
      acknowledgeAlerts();
    },
    onConfirmKill: (runId) => {
      callRpc({ action: 'killRun', runId, origin: currentVm.origin });
    },
    onChange: () => {
      if (suppressPopoverRender) return;
      renderHoverBubble();
      renderPopover();
    },
  });

  function submitInlineReply(item, optionId, answer) {
    const cleanOpt = typeof optionId === 'string' ? optionId.trim() : '';
    const cleanAns = typeof answer === 'string' ? answer.trim() : '';
    if (!cleanOpt && !cleanAns) return;
    if (replyStateByKey[item.key] && replyStateByKey[item.key].status === 'sending') return;

    const requestId = 'req_' + (++replySeq) + '_' + Date.now();
    pendingReplies[requestId] = {
      key: item.key,
      runId: item.run_id,
      taskId: item.task_id,
    };
    replyStateByKey[item.key] = { status: 'sending', requestId, error: null };
    renderPopover();

    callRpc({
      action: 'replyTask',
      requestId,
      origin: currentVm.origin,
      runId: item.run_id,
      taskId: item.task_id,
      optionId: cleanOpt,
      answer: cleanAns,
    });
  }

  function appendTriggerProgressBar(vm) {
    if (
      vm.progressRatio === null ||
      vm.progressRatio === undefined ||
      (vm.state !== 'active' && vm.state !== 'needs_input' && vm.state !== 'just_completed')
    ) {
      return;
    }
    const pct = Math.max(0, Math.min(100, Math.round(vm.progressRatio * 100)));
    const track = document.createElement('span');
    track.className = 'cr-progress-track';
    const fill = document.createElement('span');
    fill.className = 'cr-progress-fill';
    if (vm.state === 'needs_input') {
      fill.classList.add('tone-needs-input');
    } else if (vm.state === 'just_completed') {
      fill.classList.add('tone-ok');
    } else if (vm.badgeTone === 'warn') {
      fill.classList.add('tone-warn');
    } else if (vm.badgeTone === 'bad') {
      fill.classList.add('tone-bad');
    }
    fill.style.width = pct + '%';
    track.appendChild(fill);
    triggerBtn.appendChild(track);
  }

  function applyTriggerTitle(vm, fallbackText) {
    if (vm && vm.hover && vm.hover.enabled) {
      triggerBtn.title = '';
      if (typeof triggerBtn.removeAttribute === 'function') {
        triggerBtn.removeAttribute('title');
      }
      return;
    }
    triggerBtn.title = fallbackText || '';
  }

  function renderTrigger() {
    const vm = currentVm;
    if (!vm.visible || vm.mode === 'hidden') {
      host.style.display = 'none';
      portalHost.style.display = 'none';
      stopMiniOffice();
      interactionCtrl.closeTier2();
      hideContextMenu();
      hoverBubbleEl.classList.remove('is-open');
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
    if (vm.badgeTone === 'ok') triggerBtn.classList.add('tone-ok');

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
      appendTriggerProgressBar(vm);
      applyTriggerTitle(vm, vm.tooltip || t('tooltip_needs_input', { count: vm.needsInputCount }));
      return;
    }

    if (vm.mode === 'just_completed') {
      const dot = document.createElement('span');
      dot.className = 'cr-dot tone-ok';
      triggerBtn.appendChild(dot);

      const textEl = document.createElement('span');
      textEl.className = 'cr-seg-ok';
      textEl.textContent = vm.label;
      triggerBtn.appendChild(textEl);
      appendTriggerProgressBar(vm);
      applyTriggerTitle(vm, vm.tooltip || t('tooltip_label', { label: vm.label }));
      return;
    }

    if (vm.mode === 'icon') {
      triggerBtn.appendChild(createLogoSvg());
      if (vm.badgeTone === 'warn' || vm.badgeTone === 'bad') {
        const badge = document.createElement('span');
        badge.className = 'cr-badge tone-' + vm.badgeTone;
        triggerBtn.appendChild(badge);
      }
      applyTriggerTitle(
        vm,
        vm.isPaused
          ? t('tooltip_paused')
          : vm.hasUnreadFailure
            ? t('tooltip_failed', { count: vm.failureCount })
            : t('tooltip_idle')
      );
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
      appendTriggerProgressBar(vm);
      applyTriggerTitle(vm, t('tooltip_label', { label: vm.label }));
      return;
    }

    // mode === 'label'
    triggerBtn.appendChild(createLogoSvg());
    const textEl = document.createElement('span');
    textEl.textContent = vm.label || 'CastRun';
    if (vm.badgeTone === 'warn') textEl.className = 'cr-seg-warn';
    if (vm.badgeTone === 'bad') textEl.className = 'cr-seg-bad';
    triggerBtn.appendChild(textEl);
    applyTriggerTitle(vm, t('tooltip_label', { label: vm.label || t('idle') }));
  }

  function appendHoverRunRow(container, run) {
    const row = document.createElement('div');
    row.className = 'cr-hc-run-row';

    const left = document.createElement('div');
    left.className = 'cr-hc-run-left';

    const dot = document.createElement('span');
    dot.className = 'cr-worker-dot';
    dot.style.background = run.isNeedsInput
      ? '#f59e0b'
      : run.isActive
        ? '#3b82f6'
        : run.isFailed
          ? '#ef4444'
          : '#22c55e';
    left.appendChild(dot);

    const nameEl = document.createElement('span');
    nameEl.className = 'cr-hc-run-name';
    nameEl.textContent = run.runName || run.runId || t('unnamed_run');
    left.appendChild(nameEl);

    if (run.isCurrentWorkspace) {
      const ws = document.createElement('span');
      ws.className = 'cr-ws-badge';
      ws.textContent = t('current_workspace');
      left.appendChild(ws);
    }

    const metaEl = document.createElement('span');
    metaEl.className = 'cr-hc-run-meta';
    metaEl.textContent = run.completedCount + '/' + run.taskCount + ' · ' + run.elapsedText;

    row.appendChild(left);
    row.appendChild(metaEl);
    container.appendChild(row);
  }

  function renderHoverBubble() {
    const vm = currentVm;
    const iState = interactionCtrl.getState();
    const hb = vm.hoverBubble;
    if (!vm.visible || !vm.hover.enabled || !iState.tier1Open || iState.tier2Open || !hb || !hb.visible) {
      hoverBubbleEl.classList.remove('is-open');
      return;
    }
    if (!host.parentNode || !currentPlacement || currentPlacement.strategy === 'unmounted_wait') {
      hoverBubbleEl.classList.remove('is-open');
      return;
    }
    ensurePortalMounted();
    const motionMode = resolveMotionMode(vm);
    const toneClass = hb.tone ? 'tone-' + String(hb.tone).replace(/_/g, '-') : 'tone-idle';
    const modeName = hb.mode || 'idle';
    hoverBubbleEl.className = 'cr-hover-bubble is-open ' + toneClass + ' mode-' + modeName.replace(/_/g, '-');
    hoverBubbleEl.setAttribute('data-motion', motionMode);
    hoverBubbleEl.setAttribute('data-mode', modeName);
    hoverBubbleEl.textContent = '';

    // 1. Header
    const header = document.createElement('div');
    header.className = 'cr-hc-header';

    const headRow = document.createElement('div');
    headRow.className = 'cr-hc-head-row';

    const headLeft = document.createElement('div');
    headLeft.className = 'cr-hc-head-left';

    if (hb.badge) {
      const badgeIcon = document.createElement('span');
      badgeIcon.className = 'cr-hc-badge-icon';
      badgeIcon.textContent = hb.badge;
      headLeft.appendChild(badgeIcon);
    } else {
      const dot = document.createElement('span');
      dot.className = 'cr-dot';
      if (modeName === 'idle') {
        dot.style.background = '#64748b';
      } else if (hb.tone === 'needs_input') {
        dot.classList.add('tone-needs-input');
      } else if (hb.tone === 'paused') {
        dot.classList.add('tone-warn');
      } else if (hb.tone === 'failed') {
        dot.classList.add('tone-bad');
      } else if (hb.tone === 'ok') {
        dot.classList.add('tone-ok');
      }
      headLeft.appendChild(dot);
    }

    const titleEl = document.createElement('span');
    titleEl.className = 'cr-hc-title';
    titleEl.textContent = hb.title || 'CastRun';
    headLeft.appendChild(titleEl);

    if (hb.isCurrentWorkspace) {
      const wsBadge = document.createElement('span');
      wsBadge.className = 'cr-ws-badge';
      wsBadge.textContent = t('current_workspace');
      headLeft.appendChild(wsBadge);
    }

    headRow.appendChild(headLeft);

    if (hb.metaText) {
      const metaEl = document.createElement('span');
      metaEl.className = 'cr-hc-meta';
      metaEl.textContent = hb.metaText;
      headRow.appendChild(metaEl);
    }

    header.appendChild(headRow);

    if (Array.isArray(hb.badges) && hb.badges.length > 0) {
      const badgesWrap = document.createElement('div');
      badgesWrap.className = 'cr-hc-badges';
      for (const b of hb.badges) {
        const chip = document.createElement('span');
        chip.className = 'cr-hc-badge' + (b.tone && b.tone !== 'neutral' ? ' is-' + b.tone : '');
        chip.textContent = b.text;
        badgesWrap.appendChild(chip);
      }
      header.appendChild(badgesWrap);
    }

    if (hb.progressRatio !== null && hb.progressRatio !== undefined) {
      const pct = Math.max(0, Math.min(100, Math.round(hb.progressRatio * 100)));
      const track = document.createElement('div');
      track.className = 'cr-hc-progress-track';
      const fill = document.createElement('div');
      fill.className = 'cr-hc-progress-fill ' + toneClass;
      fill.style.width = pct + '%';
      track.appendChild(fill);
      header.appendChild(track);
    }

    hoverBubbleEl.appendChild(header);

    // 2. Body
    const body = document.createElement('div');
    body.className = 'cr-hc-body';

    if (modeName === 'needs_input' && hb.needsInput) {
      const niBox = document.createElement('div');
      niBox.className = 'cr-hc-ni-box';

      const niHead = document.createElement('div');
      niHead.className = 'cr-hc-ni-head';
      const niRole = document.createElement('span');
      niRole.className = 'cr-hc-ni-role';
      const showRunSuffix =
        hb.needsInput.runName && hb.needsInput.runName !== hb.title;
      const roleParts = [];
      if (hb.needsInput.roleLabel) roleParts.push(hb.needsInput.roleLabel);
      if (showRunSuffix) roleParts.push(hb.needsInput.runName);
      niRole.textContent = roleParts.join(' · ') || t('needs_input_section');
      niHead.appendChild(niRole);
      if (hb.needsInput.worker && hb.needsInput.worker !== 'unknown') {
        const wTag = document.createElement('span');
        wTag.className = 'cr-hc-agent-worker';
        wTag.textContent = hb.needsInput.worker;
        niHead.appendChild(wTag);
      }
      niBox.appendChild(niHead);

      const qEl = document.createElement('div');
      qEl.className = 'cr-hc-ni-question';
      qEl.textContent = hb.needsInput.question || hb.text || '';
      niBox.appendChild(qEl);

      if (hb.needsInput.extraCount > 0) {
        const extraEl = document.createElement('div');
        extraEl.className = 'cr-hc-ni-extra';
        extraEl.textContent = t('hover_more_needs_input', { count: hb.needsInput.extraCount });
        niBox.appendChild(extraEl);
      }

      body.appendChild(niBox);
    } else if (modeName === 'active') {
      if (Array.isArray(hb.agents) && hb.agents.length > 0) {
        const agentList = document.createElement('div');
        agentList.className = 'cr-hc-agent-list';
        for (const ag of hb.agents) {
          const row = document.createElement('div');
          row.className = 'cr-hc-agent-row';

          const dot = document.createElement('span');
          dot.className = 'cr-worker-dot';
          dot.style.background = ag.workerColor || '#64748b';
          row.appendChild(dot);

          const roleEl = document.createElement('span');
          roleEl.className = 'cr-hc-agent-role';
          roleEl.textContent = ag.roleLabel || '';
          row.appendChild(roleEl);

          if (ag.worker && ag.worker !== 'unknown') {
            const workerEl = document.createElement('span');
            workerEl.className = 'cr-hc-agent-worker';
            workerEl.textContent = ag.worker;
            row.appendChild(workerEl);
          }

          const detailEl = document.createElement('span');
          detailEl.className = 'cr-hc-agent-detail';
          detailEl.textContent = ag.latestTitle || ag.statusBubble || '';
          row.appendChild(detailEl);

          agentList.appendChild(row);
        }
        body.appendChild(agentList);
      } else if (hb.text) {
        const sumEl = document.createElement('div');
        sumEl.className = 'cr-hc-summary-text';
        sumEl.textContent = hb.text;
        body.appendChild(sumEl);
      }

      if (hb.overflowActiveCount > 0 || hb.overflowQueuedCount > 0) {
        const ovRow = document.createElement('div');
        ovRow.className = 'cr-hc-overflow-row';
        if (hb.overflowActiveCount > 0) {
          const pill = document.createElement('span');
          pill.className = 'cr-stage-overflow-pill is-active';
          pill.textContent = t('stage_more_active', { count: hb.overflowActiveCount });
          ovRow.appendChild(pill);
        }
        if (hb.overflowQueuedCount > 0) {
          const pill = document.createElement('span');
          pill.className = 'cr-stage-overflow-pill is-queued';
          pill.textContent = t('stage_more_queued', { count: hb.overflowQueuedCount });
          ovRow.appendChild(pill);
        }
        body.appendChild(ovRow);
      }
    } else if (modeName === 'just_completed') {
      const doneBox = document.createElement('div');
      doneBox.className = 'cr-hc-done-box';

      const doneTitle = document.createElement('div');
      doneTitle.className = 'cr-hc-done-title';
      doneTitle.textContent = '✓ ' + (hb.title || t('unnamed_run'));
      doneBox.appendChild(doneTitle);

      const doneMeta = document.createElement('div');
      doneMeta.className = 'cr-hc-done-meta';
      const summary = t('hover_just_completed_summary', {
        completed: hb.completedCount ?? 0,
        total: hb.totalCount ?? 0,
      });
      doneMeta.textContent = hb.elapsedText ? summary + ' · ' + hb.elapsedText : summary;
      doneBox.appendChild(doneMeta);

      body.appendChild(doneBox);
    } else if (modeName === 'alert') {
      const alertBox = document.createElement('div');
      alertBox.className = 'cr-hc-alert-box' + (hb.tone === 'paused' ? ' is-warn' : '');
      alertBox.textContent = hb.alertText || hb.text || '';
      body.appendChild(alertBox);

      if (Array.isArray(hb.recentRuns) && hb.recentRuns.length > 0) {
        const runList = document.createElement('div');
        runList.className = 'cr-hc-run-list';
        appendHoverRunRow(runList, hb.recentRuns[0]);
        body.appendChild(runList);
      }
    } else {
      // idle
      if (Array.isArray(hb.recentRuns) && hb.recentRuns.length > 0) {
        const runList = document.createElement('div');
        runList.className = 'cr-hc-run-list';
        for (const run of hb.recentRuns) {
          appendHoverRunRow(runList, run);
        }
        body.appendChild(runList);
      } else {
        const emptyEl = document.createElement('div');
        emptyEl.className = 'cr-hc-empty';
        emptyEl.textContent = t('no_recent_runs');
        body.appendChild(emptyEl);
      }
    }

    hoverBubbleEl.appendChild(body);

    // 3. Footer
    if (hb.footerHint) {
      const footer = document.createElement('div');
      footer.className = 'cr-hc-footer';
      footer.textContent = hb.footerHint;
      hoverBubbleEl.appendChild(footer);
    }

    positionFloatingEl(hoverBubbleEl, HOVER_CARD_WIDTH);
  }

  function formatActorCaption(actor) {
    if (!actor || typeof actor !== 'object') return '';
    const role = actor.roleLabel || actor.taskId || actor.role || '';
    const detail = actor.latestTitle || actor.statusBubble || '';
    const worker = actor.worker ? ' (' + actor.worker + ')' : '';
    if (role && detail) return role + ' · ' + detail + worker;
    return (role || detail) + worker;
  }

  function refreshStageCaption() {
    if (!stageCaptionEl) return;
    stageCaptionEl.textContent = tempStageCaption || hoverStageCaption || defaultStageCaption;
  }

  function clearTempStageCaption() {
    tempStageCaption = '';
    if (tempCaptionTimer !== null) {
      clearTimeout(tempCaptionTimer);
      tempCaptionTimer = null;
    }
  }

  function setTempStageCaption(text, durationMs) {
    tempStageCaption = String(text || '');
    refreshStageCaption();
    if (tempCaptionTimer !== null) {
      clearTimeout(tempCaptionTimer);
      tempCaptionTimer = null;
    }
    if (tempStageCaption) {
      const ms = Number.isFinite(Number(durationMs)) && Number(durationMs) > 0 ? Number(durationMs) : 2400;
      tempCaptionTimer = setTimeout(() => {
        tempCaptionTimer = null;
        tempStageCaption = '';
        if (!unmounted) {
          refreshStageCaption();
        }
      }, ms);
    }
  }

  function triggerStageFlash() {
    if (!stageEl) return;
    stageEl.classList.add('is-flash');
    if (stageFlashTimer !== null) {
      clearTimeout(stageFlashTimer);
    }
    stageFlashTimer = setTimeout(() => {
      stageFlashTimer = null;
      if (stageEl) {
        stageEl.classList.remove('is-flash');
      }
    }, 180);
  }

  function getCanvasLogicalPoint(ev) {
    if (!ev || !officeCanvasEl) return { x: NaN, y: NaN };
    if (typeof ev.officeX === 'number' && typeof ev.officeY === 'number') {
      return { x: ev.officeX, y: ev.officeY };
    }
    if (
      typeof officeCanvasEl.getBoundingClientRect === 'function' &&
      typeof ev.clientX === 'number' &&
      typeof ev.clientY === 'number'
    ) {
      const rect = officeCanvasEl.getBoundingClientRect();
      if (rect && rect.width > 0 && rect.height > 0) {
        return {
          x: ((ev.clientX - rect.left) / rect.width) * MINI_OFFICE_WIDTH,
          y: ((ev.clientY - rect.top) / rect.height) * MINI_OFFICE_HEIGHT,
        };
      }
    }
    if (typeof ev.offsetX === 'number' && typeof ev.offsetY === 'number') {
      return { x: ev.offsetX, y: ev.offsetY };
    }
    return { x: NaN, y: NaN };
  }

  function applyStageHoverHit(hit) {
    if (!officeCanvasEl) return;
    const hitKey =
      hit && hit.kind === 'actor' && hit.actor
        ? 'actor:' + String(hit.actor.key || hit.actor.taskId || '')
        : hit && hit.kind === 'desk_prop'
          ? 'desk_prop:' + String(hit.propId || '')
          : hit && hit.kind
            ? String(hit.kind)
            : '';
    if (hitKey && hitKey !== lastHoverHitKey && tempStageCaption) {
      clearTempStageCaption();
    }
    lastHoverHitKey = hitKey;
    if (hit && hit.kind === 'actor' && hit.actor) {
      officeCanvasEl.style.cursor = 'pointer';
      hoverStageCaption = formatActorCaption(hit.actor);
      refreshStageCaption();
    } else if (hit && hit.kind === 'desk_prop') {
      officeCanvasEl.style.cursor = 'pointer';
      hoverStageCaption = t('desk_prop_hint');
      refreshStageCaption();
    } else if (hit && hit.kind === 'cat') {
      officeCanvasEl.style.cursor = 'pointer';
      hoverStageCaption = t('idle_gitcat_hint');
      refreshStageCaption();
    } else if (hit && hit.kind === 'coffee') {
      officeCanvasEl.style.cursor = 'pointer';
      hoverStageCaption = t('coffee_brewing');
      refreshStageCaption();
    } else {
      officeCanvasEl.style.cursor = 'default';
      hoverStageCaption = '';
      refreshStageCaption();
    }
  }

  function onOfficeMouseMove(ev) {
    if (!miniOfficeCtrl) return;
    const pt = getCanvasLogicalPoint(ev);
    const hit = miniOfficeCtrl.hitTest(pt.x, pt.y);
    applyStageHoverHit(hit);
  }

  function onOfficeMouseLeave() {
    if (officeCanvasEl) {
      officeCanvasEl.style.cursor = 'default';
    }
    hoverStageCaption = '';
    lastHoverHitKey = '';
    refreshStageCaption();
  }

  function onOfficeClick(ev) {
    if (ev && typeof ev.stopPropagation === 'function') {
      ev.stopPropagation();
    }
    if (!miniOfficeCtrl) return;
    const pt = getCanvasLogicalPoint(ev);
    const hit = miniOfficeCtrl.handleClick(pt.x, pt.y);
    if (!stageEl || !hit) return;
    if (hit.kind === 'desk_prop') {
      stageEl.setAttribute('data-last-action', 'desk_prop');
      if (hit.propId) {
        stageEl.setAttribute('data-last-prop', String(hit.propId));
      }
    } else if (hit.kind === 'cat') {
      stageEl.setAttribute('data-last-action', 'pet_cat');
    } else if (hit.kind === 'coffee') {
      stageEl.setAttribute('data-last-action', 'brew_coffee');
    } else if (hit.kind === 'actor' && hit.actor && hit.actor.clickableAction === 'startle') {
      stageEl.setAttribute('data-last-action', 'startle');
    }
  }

  function ensureMiniOfficeStage() {
    if (stageWrapEl && miniOfficeCtrl) {
      return stageWrapEl;
    }

    stageWrapEl = document.createElement('div');
    stageWrapEl.className = 'cr-stage-wrap';

    stageEl = document.createElement('div');
    stageEl.className = 'cr-stage';
    stageEl.setAttribute('data-stage-mode', 'canvas-mini-office');

    officeCanvasEl = document.createElement('canvas');
    officeCanvasEl.className = 'cr-office-canvas';
    officeCanvasEl.width = MINI_OFFICE_WIDTH;
    officeCanvasEl.height = MINI_OFFICE_HEIGHT;
    officeCanvasEl.setAttribute('width', String(MINI_OFFICE_WIDTH));
    officeCanvasEl.setAttribute('height', String(MINI_OFFICE_HEIGHT));
    officeCanvasEl.setAttribute('aria-label', t('aria_popover'));
    officeCanvasEl.addEventListener('mousemove', onOfficeMouseMove);
    officeCanvasEl.addEventListener('mouseleave', onOfficeMouseLeave);
    officeCanvasEl.addEventListener('click', onOfficeClick);

    stageHitLayerEl = document.createElement('div');
    stageHitLayerEl.className = 'cr-stage-hit-layer';

    stageFlashEl = document.createElement('div');
    stageFlashEl.className = 'cr-stage-flash';

    stageFooterEl = document.createElement('div');
    stageFooterEl.className = 'cr-stage-footer';

    stageCaptionEl = document.createElement('div');
    stageCaptionEl.className = 'cr-stage-caption';

    stageOverflowEl = document.createElement('div');
    stageOverflowEl.className = 'cr-stage-overflow';

    stageEl.appendChild(officeCanvasEl);
    stageEl.appendChild(stageHitLayerEl);
    stageEl.appendChild(stageFlashEl);
    stageFooterEl.appendChild(stageCaptionEl);
    stageFooterEl.appendChild(stageOverflowEl);
    stageWrapEl.appendChild(stageEl);
    stageWrapEl.appendChild(stageFooterEl);

    miniOfficeCtrl = createMiniOfficeRenderer({
      canvas: officeCanvasEl,
      sprites: CAPSULE_SPRITES,
      getTheme: () => currentHostTheme,
      getMotionMode: () => resolveMotionMode(currentVm),
      t: (key, params) => t(key, params),
      onCaptionChange: (text, meta) => {
        const dur = meta && typeof meta.durationMs === 'number' ? meta.durationMs : 2400;
        setTempStageCaption(text, dur);
      },
      onOpenTask: (actor) => {
        triggerStageFlash();
        if (stageEl) {
          stageEl.setAttribute('data-last-action', 'open_panel');
        }
        emitOpenPanel({
          runId: actor && actor.runId ? actor.runId : null,
          taskId: actor && actor.taskId ? actor.taskId : null,
        });
      },
    });

    return stageWrapEl;
  }

  function syncMiniOfficeStage(vm, motionMode) {
    ensureMiniOfficeStage();

    const stageModel = computeMiniOfficeStageModel(vm.miniAgents, {
      runningTasks: vm.runningTasks,
      needsInputCount: vm.needsInputCount,
      failedTasks: vm.failedTasks,
      queuedTasks: vm.queuedTasks,
      completedTasks: vm.completedTasks,
    });

    stageWrapEl.setAttribute('data-motion', motionMode);
    stageEl.setAttribute('data-idle', stageModel.isIdle ? 'true' : 'false');
    stageEl.setAttribute('data-desk-count', String(stageModel.desks.length));
    stageEl.setAttribute('data-lounge-count', String(stageModel.lounge.length));
    stageEl.setAttribute('data-overflow-active', String(stageModel.overflowActiveCount));
    stageEl.setAttribute('data-overflow-queued', String(stageModel.overflowQueuedCount));
    stageEl.setAttribute('data-overflow-done', String(stageModel.overflowCompletedCount));

    // Update default caption without clobbering active hover or temporary easter-egg caption
    const primaryActor =
      stageModel.desks.find((a) => a.statusKey === 'running') ||
      stageModel.desks.find((a) => a.statusKey === 'needs_input') ||
      stageModel.desks[0] ||
      stageModel.lounge[0] ||
      null;
    defaultStageCaption = primaryActor ? formatActorCaption(primaryActor) : t('idle_office_hint');
    refreshStageCaption();

    // Update compact overflow badges in footer right slot (outside canvas)
    stageOverflowEl.textContent = '';
    if (stageModel.overflowActiveCount > 0) {
      const pill = document.createElement('span');
      pill.className = 'cr-stage-overflow-pill is-active';
      pill.textContent = t('stage_more_active', { count: stageModel.overflowActiveCount });
      stageOverflowEl.appendChild(pill);
    }
    if (stageModel.overflowQueuedCount > 0) {
      const pill = document.createElement('span');
      pill.className = 'cr-stage-overflow-pill is-queued';
      pill.textContent = t('stage_more_queued', { count: stageModel.overflowQueuedCount });
      stageOverflowEl.appendChild(pill);
    }
    if (stageModel.overflowCompletedCount > 0) {
      const pill = document.createElement('span');
      pill.className = 'cr-stage-overflow-pill is-done';
      pill.textContent = t('stage_more_done', { count: stageModel.overflowCompletedCount });
      stageOverflowEl.appendChild(pill);
    }
    const hasOverflow =
      stageModel.overflowActiveCount > 0 ||
      stageModel.overflowQueuedCount > 0 ||
      stageModel.overflowCompletedCount > 0;
    stageOverflowEl.style.display = hasOverflow ? 'flex' : 'none';

    miniOfficeCtrl.updateState(stageModel, {
      completedTasks: vm.completedTasks,
      justCompleted: Boolean(vm.justCompleted || vm.state === 'just_completed'),
    });

    const metrics =
      miniOfficeCtrl && typeof miniOfficeCtrl.getLayoutMetrics === 'function'
        ? miniOfficeCtrl.getLayoutMetrics()
        : null;

    const fallbackDesks = [
      { x: 16, y: 32, w: 48, h: 46 },
      { x: 80, y: 32, w: 48, h: 46 },
      { x: 144, y: 32, w: 48, h: 46 },
    ];
    const fallbackLounge = [
      { x: 272, y: 15, w: 16, h: 32 },
      { x: 220, y: 50, w: 16, h: 32 },
    ];
    const fallbackCoffee = { x: 224, y: 32, w: 32, h: 32 };
    const fallbackCat = { x: 334, y: 64, w: 28, h: 30 };
    const fallbackDeskProps = [
      { propId: 'desk-0-lamp', propKind: 'lamp', deskIndex: 0, x: 16, y: 39, w: 16, h: 16 },
      { propId: 'desk-1-duck', propKind: 'duck', deskIndex: 1, x: 112, y: 39, w: 16, h: 16 },
      { propId: 'desk-2-lucky-cat', propKind: 'lucky_cat', deskIndex: 2, x: 144, y: 39, w: 16, h: 16 },
    ];

    const deskRects = metrics && Array.isArray(metrics.desks) && metrics.desks.length > 0 ? metrics.desks : fallbackDesks;
    const loungeActorRects =
      metrics && Array.isArray(metrics.loungeActors) && metrics.loungeActors.length > 0
        ? metrics.loungeActors
        : null;
    const loungeAnchorRects =
      metrics && Array.isArray(metrics.loungeAnchors) && metrics.loungeAnchors.length > 0
        ? metrics.loungeAnchors
        : fallbackLounge;
    const coffeeRect = metrics && metrics.coffeeBox ? metrics.coffeeBox : fallbackCoffee;
    const catRect = metrics && metrics.catBox ? metrics.catBox : fallbackCat;
    const deskPropRects =
      metrics && Array.isArray(metrics.deskProps) && metrics.deskProps.length > 0
        ? metrics.deskProps
        : fallbackDeskProps;

    // Sync lightweight semantic interaction layer for MiniDOM & accessible testing
    stageHitLayerEl.textContent = '';
    for (let i = 0; i < stageModel.desks.length; i += 1) {
      const actor = stageModel.desks[i];
      const slotIdx = typeof actor.slotIndex === 'number' ? actor.slotIndex : i;
      const rect = deskRects[slotIdx] || deskRects[i] || fallbackDesks[i] || fallbackDesks[0];
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'cr-stage-hotspot cr-stage-actor';
      btn.setAttribute('data-slot-type', 'desk');
      btn.setAttribute('data-slot-index', String(slotIdx));
      btn.setAttribute('data-actor-key', String(actor.key || ''));
      btn.setAttribute('data-run-id', String(actor.runId || ''));
      btn.setAttribute('data-task-id', String(actor.taskId || ''));
      btn.setAttribute('data-status', String(actor.statusKey || ''));
      btn.setAttribute('data-role', String(actor.role || ''));
      btn.setAttribute('data-sprite-key', String(actor.spriteKey || ''));
      btn.setAttribute('data-action', 'open_panel');
      btn.style.left = Math.round(rect.x) + 'px';
      btn.style.top = Math.round(rect.y) + 'px';
      btn.style.width = Math.round(rect.w || 48) + 'px';
      btn.style.height = Math.round(rect.h || 46) + 'px';
      btn.addEventListener('mouseenter', () => applyStageHoverHit({ kind: 'actor', actor }));
      btn.addEventListener('mouseleave', onOfficeMouseLeave);
      btn.addEventListener('click', (ev) => {
        if (ev && typeof ev.stopPropagation === 'function') ev.stopPropagation();
        triggerStageFlash();
        stageEl.setAttribute('data-last-action', 'open_panel');
        emitOpenPanel({ runId: actor.runId, taskId: actor.taskId });
      });
      stageHitLayerEl.appendChild(btn);
    }

    for (let i = 0; i < stageModel.lounge.length; i += 1) {
      const actor = stageModel.lounge[i];
      const liveRect = loungeActorRects
        ? loungeActorRects.find((item) => item && item.key === actor.key) || loungeActorRects[i]
        : null;
      const rect = liveRect || loungeAnchorRects[i] || fallbackLounge[i] || fallbackLounge[0];
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'cr-stage-hotspot cr-stage-actor';
      btn.setAttribute('data-slot-type', 'lounge');
      btn.setAttribute('data-slot-index', String(actor.slotIndex ?? i));
      btn.setAttribute('data-actor-key', String(actor.key || ''));
      btn.setAttribute('data-run-id', String(actor.runId || ''));
      btn.setAttribute('data-task-id', String(actor.taskId || ''));
      btn.setAttribute('data-status', String(actor.statusKey || ''));
      btn.setAttribute('data-role', String(actor.role || ''));
      btn.setAttribute('data-sprite-key', String(actor.spriteKey || ''));
      btn.setAttribute('data-action', 'startle');
      btn.style.left = Math.round(rect.x) + 'px';
      btn.style.top = Math.round(rect.y) + 'px';
      btn.style.width = Math.round(rect.w || 16) + 'px';
      btn.style.height = Math.round(rect.h || 32) + 'px';
      btn.addEventListener('mouseenter', () => applyStageHoverHit({ kind: 'actor', actor }));
      btn.addEventListener('mouseleave', onOfficeMouseLeave);
      btn.addEventListener('click', (ev) => {
        if (ev && typeof ev.stopPropagation === 'function') ev.stopPropagation();
        stageEl.setAttribute('data-last-action', 'startle');
        if (miniOfficeCtrl) {
          miniOfficeCtrl.triggerStartle(actor.key);
        }
      });
      stageHitLayerEl.appendChild(btn);
    }

    for (let i = 0; i < deskPropRects.length; i += 1) {
      const prop = deskPropRects[i];
      const propBtn = document.createElement('button');
      propBtn.type = 'button';
      propBtn.className = 'cr-stage-hotspot cr-stage-desk-prop';
      propBtn.setAttribute('data-hotspot', 'desk_prop');
      propBtn.setAttribute('data-prop-id', String(prop.propId || ''));
      propBtn.setAttribute('data-prop-kind', String(prop.propKind || ''));
      propBtn.style.left = Math.round(prop.x) + 'px';
      propBtn.style.top = Math.round(prop.y) + 'px';
      propBtn.style.width = Math.round(prop.w || 16) + 'px';
      propBtn.style.height = Math.round(prop.h || 16) + 'px';
      propBtn.addEventListener('mouseenter', () =>
        applyStageHoverHit({ kind: 'desk_prop', propId: prop.propId, propKind: prop.propKind })
      );
      propBtn.addEventListener('mouseleave', onOfficeMouseLeave);
      propBtn.addEventListener('click', (ev) => {
        if (ev && typeof ev.stopPropagation === 'function') ev.stopPropagation();
        stageEl.setAttribute('data-last-action', 'desk_prop');
        if (prop.propId) {
          stageEl.setAttribute('data-last-prop', String(prop.propId));
        }
        if (miniOfficeCtrl && typeof miniOfficeCtrl.triggerDeskProp === 'function') {
          miniOfficeCtrl.triggerDeskProp(prop.propId);
        }
      });
      stageHitLayerEl.appendChild(propBtn);
    }

    const coffeeBtn = document.createElement('button');
    coffeeBtn.type = 'button';
    coffeeBtn.className = 'cr-stage-hotspot cr-stage-coffee';
    coffeeBtn.setAttribute('data-hotspot', 'coffee');
    coffeeBtn.style.left = Math.round(coffeeRect.x) + 'px';
    coffeeBtn.style.top = Math.round(coffeeRect.y) + 'px';
    coffeeBtn.style.width = Math.round(coffeeRect.w || 32) + 'px';
    coffeeBtn.style.height = Math.round(coffeeRect.h || 32) + 'px';
    coffeeBtn.addEventListener('mouseenter', () => applyStageHoverHit({ kind: 'coffee' }));
    coffeeBtn.addEventListener('mouseleave', onOfficeMouseLeave);
    coffeeBtn.addEventListener('click', (ev) => {
      if (ev && typeof ev.stopPropagation === 'function') ev.stopPropagation();
      stageEl.setAttribute('data-last-action', 'brew_coffee');
      if (miniOfficeCtrl) {
        miniOfficeCtrl.triggerBrewCoffee();
      }
    });
    stageHitLayerEl.appendChild(coffeeBtn);

    const catBtn = document.createElement('button');
    catBtn.type = 'button';
    catBtn.className = 'cr-stage-hotspot cr-stage-cat';
    catBtn.setAttribute('data-hotspot', 'cat');
    catBtn.style.left = Math.round(catRect.x) + 'px';
    catBtn.style.top = Math.round(catRect.y) + 'px';
    catBtn.style.width = Math.round(catRect.w || 28) + 'px';
    catBtn.style.height = Math.round(catRect.h || 30) + 'px';
    catBtn.addEventListener('mouseenter', () => applyStageHoverHit({ kind: 'cat' }));
    catBtn.addEventListener('mouseleave', onOfficeMouseLeave);
    catBtn.addEventListener('click', (ev) => {
      if (ev && typeof ev.stopPropagation === 'function') ev.stopPropagation();
      stageEl.setAttribute('data-last-action', 'pet_cat');
      if (miniOfficeCtrl) {
        miniOfficeCtrl.triggerPetCat();
      }
    });
    stageHitLayerEl.appendChild(catBtn);

    miniOfficeCtrl.start();
    stageEl.setAttribute('data-running', motionMode === 'static' ? 'static' : 'true');
  }

  function stopMiniOffice() {
    hoverStageCaption = '';
    lastHoverHitKey = '';
    if (miniOfficeCtrl) {
      miniOfficeCtrl.setHoveredRunId(null, false);
      miniOfficeCtrl.stop();
    }
    if (stageEl) {
      stageEl.setAttribute('data-running', 'false');
      stageEl.setAttribute('data-hovered-run-id', '');
      stageEl.setAttribute('data-hovered-run-active', 'false');
    }
  }

  function destroyMiniOffice() {
    if (tempCaptionTimer !== null) {
      clearTimeout(tempCaptionTimer);
      tempCaptionTimer = null;
    }
    if (stageFlashTimer !== null) {
      clearTimeout(stageFlashTimer);
      stageFlashTimer = null;
    }
    if (officeCanvasEl) {
      officeCanvasEl.removeEventListener('mousemove', onOfficeMouseMove);
      officeCanvasEl.removeEventListener('mouseleave', onOfficeMouseLeave);
      officeCanvasEl.removeEventListener('click', onOfficeClick);
    }
    if (miniOfficeCtrl) {
      miniOfficeCtrl.destroy();
      miniOfficeCtrl = null;
    }
    stageWrapEl = null;
    stageEl = null;
    officeCanvasEl = null;
    stageFooterEl = null;
    stageOverflowEl = null;
    stageHitLayerEl = null;
    stageFlashEl = null;
    stageCaptionEl = null;
    defaultStageCaption = '';
    hoverStageCaption = '';
    lastHoverHitKey = '';
    tempStageCaption = '';
  }

  function renderPopover() {
    const vm = currentVm;
    const iState = interactionCtrl.getState();
    if (
      !vm.visible ||
      !iState.tier2Open ||
      !host.parentNode ||
      !currentPlacement ||
      currentPlacement.strategy === 'unmounted_wait'
    ) {
      popoverEl.classList.remove('is-open');
      stopMiniOffice();
      return;
    }
    ensurePortalMounted();

    // Preserve active input focus/caret across polling re-renders
    let focusedDraftKey = null;
    let focusedSelStart = null;
    let focusedSelEnd = null;
    try {
      const ae = portalShadow.activeElement;
      if (ae && typeof ae.getAttribute === 'function' && ae.getAttribute('data-draft-key')) {
        focusedDraftKey = ae.getAttribute('data-draft-key');
        if (typeof ae.selectionStart === 'number') focusedSelStart = ae.selectionStart;
        if (typeof ae.selectionEnd === 'number') focusedSelEnd = ae.selectionEnd;
      }
    } catch (_err) {
      // ignore
    }

    const motionMode = resolveMotionMode(vm);
    popoverEl.setAttribute('data-motion', motionMode);
    if (stageWrapEl && stageWrapEl.parentNode) {
      stageWrapEl.parentNode.removeChild(stageWrapEl);
    }
    popoverEl.textContent = '';

    // 1. Compact Header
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

    const pauseBtn = document.createElement('button');
    pauseBtn.type = 'button';
    pauseBtn.className = 'cr-icon-btn' + (vm.isPaused ? ' is-warn' : '');
    pauseBtn.setAttribute('data-action', 'togglePause');
    pauseBtn.title = vm.isPaused ? t('resume_writes') : t('pause_writes');
    pauseBtn.setAttribute('aria-label', pauseBtn.title);
    pauseBtn.appendChild(createPauseToggleSvg(vm.isPaused));
    pauseBtn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      callRpc({ action: 'togglePause', paused: !vm.isPaused, origin: vm.origin });
    });

    const settingsBtn = document.createElement('button');
    settingsBtn.type = 'button';
    settingsBtn.className = 'cr-icon-btn';
    settingsBtn.setAttribute('data-action', 'openSettings');
    settingsBtn.title = t('open_settings');
    settingsBtn.setAttribute('aria-label', t('open_settings'));
    settingsBtn.appendChild(createSettingsIconSvg());
    settingsBtn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      interactionCtrl.closeTier2();
      callRpc({ action: 'openSettings', origin: vm.origin, ...readHostWorkspaceHint() });
    });

    const openPanelBtn = document.createElement('button');
    openPanelBtn.type = 'button';
    openPanelBtn.className = 'cr-link-btn';
    openPanelBtn.textContent = t('full_panel');
    openPanelBtn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      emitOpenPanel();
    });

    headerRight.appendChild(pauseBtn);
    headerRight.appendChild(settingsBtn);
    headerRight.appendChild(openPanelBtn);
    header.appendChild(headerLeft);
    header.appendChild(headerRight);
    popoverEl.appendChild(header);

    // 2. Accordion Needs-Input Inline Reply Section
    let restoreInputEl = null;
    if (Array.isArray(vm.needsInputTasks) && vm.needsInputTasks.length > 0) {
      const niKeys = vm.needsInputTasks.map((q) => q.key);
      suppressPopoverRender = true;
      interactionCtrl.reconcileQuestions(niKeys);
      suppressPopoverRender = false;
      const expandedKey = interactionCtrl.getState().expandedQuestionKey || niKeys[0];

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

      for (const item of vm.needsInputTasks) {
        if (item.key === expandedKey) {
          const rState = replyStateByKey[item.key] || null;
          const isSending = Boolean(rState && rState.status === 'sending');

          const card = document.createElement('div');
          card.className = 'cr-ni-card';
          card.setAttribute('data-question-key', item.key);

          const topRow = document.createElement('div');
          topRow.className = 'cr-ni-card-top';

          const metaEl = document.createElement('span');
          metaEl.className = 'cr-ni-meta';
          metaEl.textContent = (item.role_label || item.task_id || t('unnamed_run')) + ' · ' + (item.run_name || item.run_id || t('unnamed_run'));

          const detailBtn = document.createElement('button');
          detailBtn.type = 'button';
          detailBtn.className = 'cr-ni-detail-btn';
          detailBtn.textContent = t('reply_detail');
          detailBtn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            emitOpenPanel({
              runId: item.run_id || null,
              taskId: item.task_id || null,
            });
          });

          topRow.appendChild(metaEl);
          topRow.appendChild(detailBtn);
          card.appendChild(topRow);

          if (item.question) {
            const qEl = document.createElement('div');
            qEl.className = 'cr-ni-question';
            qEl.textContent = item.question;
            card.appendChild(qEl);
          }

          if (item.context) {
            const ctxEl = document.createElement('div');
            ctxEl.className = 'cr-ni-context';
            ctxEl.textContent = item.context;
            card.appendChild(ctxEl);
          }

          if (Array.isArray(item.options) && item.options.length > 0) {
            const optWrap = document.createElement('div');
            optWrap.className = 'cr-ni-options';
            for (const opt of item.options) {
              const optBtn = document.createElement('button');
              optBtn.type = 'button';
              optBtn.className = 'cr-ni-opt-btn' + (opt.recommended ? ' is-recommended' : '');
              optBtn.disabled = isSending;
              optBtn.textContent = opt.label + (opt.recommended ? t('recommended_tag') : '');
              optBtn.addEventListener('click', (ev) => {
                ev.stopPropagation();
                submitInlineReply(item, opt.id, '');
              });
              optWrap.appendChild(optBtn);
            }
            card.appendChild(optWrap);
          }

          if (item.allow_free_text !== false) {
            const formRow = document.createElement('div');
            formRow.className = 'cr-ni-form';

            const inputEl = document.createElement('input');
            inputEl.type = 'text';
            inputEl.className = 'cr-ni-input';
            inputEl.setAttribute('data-draft-key', item.key);
            inputEl.placeholder = t('reply_placeholder');
            inputEl.value = interactionCtrl.getDraft(item.key);
            inputEl.disabled = isSending;

            const sendBtn = document.createElement('button');
            sendBtn.type = 'button';
            sendBtn.className = 'cr-ni-send-btn';
            sendBtn.textContent = isSending ? t('reply_sending') : t('reply_send');
            sendBtn.disabled = isSending || !String(inputEl.value || '').trim();

            inputEl.addEventListener('input', () => {
              suppressPopoverRender = true;
              interactionCtrl.setDraft(item.key, inputEl.value);
              suppressPopoverRender = false;
              sendBtn.disabled = isSending || !String(inputEl.value || '').trim();
            });

            inputEl.addEventListener('keydown', (ev) => {
              if (ev && ev.key === 'Enter' && !ev.shiftKey) {
                ev.preventDefault();
                ev.stopPropagation();
                const val = String(inputEl.value || '').trim();
                if (val && !isSending) {
                  submitInlineReply(item, '', val);
                }
              }
            });

            sendBtn.addEventListener('click', (ev) => {
              ev.stopPropagation();
              const val = String(inputEl.value || '').trim();
              if (val && !isSending) {
                submitInlineReply(item, '', val);
              }
            });

            formRow.appendChild(inputEl);
            formRow.appendChild(sendBtn);
            card.appendChild(formRow);

            if (focusedDraftKey && focusedDraftKey === item.key) {
              restoreInputEl = inputEl;
            }
          }

          if (rState && rState.status === 'ok') {
            const fb = document.createElement('div');
            fb.className = 'cr-ni-feedback is-ok';
            fb.textContent = t('reply_sent_ok');
            card.appendChild(fb);
          } else if (rState && rState.status === 'error') {
            const fb = document.createElement('div');
            fb.className = 'cr-ni-feedback is-err';
            fb.textContent = t('reply_sent_err', { error: rState.error || 'error' });
            card.appendChild(fb);
          }

          niList.appendChild(card);
        } else {
          const rowBtn = document.createElement('button');
          rowBtn.type = 'button';
          rowBtn.className = 'cr-ni-collapsed';
          rowBtn.setAttribute('data-question-key', item.key);

          const textWrap = document.createElement('span');
          textWrap.className = 'cr-ni-collapsed-text';
          const roleSpan = document.createElement('span');
          roleSpan.className = 'cr-ni-collapsed-role';
          roleSpan.textContent = item.role_label || item.task_id || '';
          const qSpan = document.createElement('span');
          qSpan.textContent = item.question || item.run_name || '';
          textWrap.appendChild(roleSpan);
          textWrap.appendChild(qSpan);

          const expTag = document.createElement('span');
          expTag.className = 'cr-ni-expand-tag';
          expTag.textContent = t('reply_expand');

          rowBtn.appendChild(textWrap);
          rowBtn.appendChild(expTag);
          rowBtn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            interactionCtrl.setExpandedQuestion(item.key);
          });
          niList.appendChild(rowBtn);
        }
      }

      niSection.appendChild(niList);
      popoverEl.appendChild(niSection);
    }

    // 3. 368x112px Miniature Pixel-Office Canvas Stage (persisted across polling updates)
    if (vm.hover.showMiniOffice !== false) {
      const stageWrap = ensureMiniOfficeStage();
      popoverEl.appendChild(stageWrap);
      syncMiniOfficeStage(vm, motionMode);
    } else {
      stopMiniOffice();
    }

    // 4. Deduplicated Run List with Hover Inline Actions
    const runsBox = document.createElement('div');
    runsBox.className = 'cr-runs';
    if (vm.runs.length === 0) {
      const emptyEl = document.createElement('div');
      emptyEl.className = 'cr-runs-empty';
      emptyEl.textContent = t('no_recent_runs');
      runsBox.appendChild(emptyEl);
    } else {
      for (const run of vm.runs) {
        const isArmed = Boolean(iState.confirmLocked && iState.armedKillRunId === run.runId);
        const card = document.createElement('div');
        card.className = 'cr-run-row-card' + (isArmed ? ' is-armed' : '');
        card.setAttribute('data-run-id', run.runId);

        const isActiveRun = Boolean(run.isActive || run.isNeedsInput);
        card.addEventListener('mouseenter', () => {
          if (miniOfficeCtrl) {
            miniOfficeCtrl.setHoveredRunId(run.runId, isActiveRun);
          }
          if (stageEl) {
            stageEl.setAttribute('data-hovered-run-id', String(run.runId || ''));
            stageEl.setAttribute('data-hovered-run-active', isActiveRun ? 'true' : 'false');
          }
        });
        card.addEventListener('mouseleave', () => {
          if (miniOfficeCtrl) {
            miniOfficeCtrl.setHoveredRunId(null, false);
          }
          if (stageEl) {
            stageEl.setAttribute('data-hovered-run-id', '');
            stageEl.setAttribute('data-hovered-run-active', 'false');
          }
        });

        const topRow = document.createElement('div');
        topRow.className = 'cr-run-top';

        const mainBtn = document.createElement('button');
        mainBtn.type = 'button';
        mainBtn.className = 'cr-run-main-btn';
        mainBtn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          emitOpenPanel({ runId: run.runId });
        });

        const statusDot = document.createElement('span');
        statusDot.className = 'cr-worker-dot';
        const runColor = run.isNeedsInput
          ? '#f59e0b'
          : run.isActive
            ? '#3b82f6'
            : run.isFailed
              ? '#ef4444'
              : '#22c55e';
        statusDot.style.background = runColor;

        const nameText = document.createElement('span');
        nameText.className = 'cr-run-name-text';
        nameText.textContent = run.runName;

        mainBtn.appendChild(statusDot);
        mainBtn.appendChild(nameText);

        if (run.isCurrentWorkspace) {
          const wsBadge = document.createElement('span');
          wsBadge.className = 'cr-ws-badge';
          wsBadge.textContent = t('current_workspace');
          mainBtn.appendChild(wsBadge);
        }

        const rightWrap = document.createElement('div');
        rightWrap.className = 'cr-run-right';

        const meta = document.createElement('span');
        meta.className = 'cr-run-meta';
        meta.textContent = run.completedCount + '/' + run.taskCount + ' · ' + run.elapsedText;
        rightWrap.appendChild(meta);

        const actions = document.createElement('div');
        actions.className = 'cr-run-actions';

        const isCopied = copiedRunId === run.runId;
        const handoffBtn = document.createElement('button');
        handoffBtn.type = 'button';
        handoffBtn.className = 'cr-mini-btn cr-run-action-handoff' + (isCopied ? ' is-copied' : '');
        handoffBtn.textContent = isCopied ? t('copied') : t('copy_handoff');
        handoffBtn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          callRpc({ action: 'copyHandoff', runId: run.runId, origin: vm.origin });
          copiedRunId = run.runId;
          if (copiedTimer !== null) {
            clearTimeout(copiedTimer);
          }
          copiedTimer = setTimeout(() => {
            copiedTimer = null;
            copiedRunId = null;
            if (!unmounted) renderPopover();
          }, 1800);
          renderPopover();
        });
        actions.appendChild(handoffBtn);

        const diffBtn = document.createElement('button');
        diffBtn.type = 'button';
        diffBtn.className = 'cr-mini-btn cr-run-action-diff';
        diffBtn.textContent = t('open_diff');
        diffBtn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          emitOpenPanel({ runId: run.runId, tab: 'diff' });
        });
        actions.appendChild(diffBtn);

        if (run.isActive || run.isNeedsInput) {
          if (isArmed) {
            const cancelBtn = document.createElement('button');
            cancelBtn.type = 'button';
            cancelBtn.className = 'cr-mini-btn';
            cancelBtn.textContent = t('cancel');
            cancelBtn.addEventListener('click', (ev) => {
              ev.stopPropagation();
              interactionCtrl.cancelKill();
            });
            actions.appendChild(cancelBtn);
          }

          const killBtn = document.createElement('button');
          killBtn.type = 'button';
          killBtn.className = 'cr-mini-btn cr-run-action-kill ' + (isArmed ? 'is-danger-armed' : 'is-danger');
          killBtn.textContent = isArmed ? t('confirm_kill') : t('kill_run');
          killBtn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            if (isArmed) {
              interactionCtrl.confirmKill(run.runId);
            } else {
              interactionCtrl.armKill(run.runId);
            }
          });
          actions.appendChild(killBtn);
        }

        rightWrap.appendChild(actions);
        topRow.appendChild(mainBtn);
        topRow.appendChild(rightWrap);
        card.appendChild(topRow);

        // 2.5px progress bar
        const barTrack = document.createElement('div');
        barTrack.className = 'cr-run-bar-track';
        const barFill = document.createElement('div');
        barFill.className = 'cr-run-bar-fill';
        const ratio = run.taskCount > 0 ? Math.min(1, Math.max(0, run.completedCount / run.taskCount)) : run.isActive ? 0.12 : 1;
        barFill.style.width = Math.round(ratio * 100) + '%';
        barFill.style.background = runColor;
        barTrack.appendChild(barFill);
        card.appendChild(barTrack);

        // Concise subtitle
        const primaryTask = Array.isArray(run.activeTasks) && run.activeTasks.length > 0
          ? run.activeTasks.find((tk) => tk.statusKey === 'needs_input' || tk.statusKey === 'running') || run.activeTasks[0]
          : null;
        if (primaryTask) {
          const subEl = document.createElement('div');
          subEl.className = 'cr-run-sub';
          subEl.textContent = primaryTask.roleLabel + ' · ' + (primaryTask.latestTitle || primaryTask.statusBubble);
          card.appendChild(subEl);
        }

        runsBox.appendChild(card);
      }
    }
    popoverEl.appendChild(runsBox);

    popoverEl.classList.add('is-open');
    positionFloatingEl(popoverEl, POPOVER_WIDTH);

    if (restoreInputEl && typeof restoreInputEl.focus === 'function') {
      try {
        restoreInputEl.focus();
        if (focusedSelStart !== null && typeof restoreInputEl.setSelectionRange === 'function') {
          restoreInputEl.setSelectionRange(focusedSelStart, focusedSelEnd ?? focusedSelStart);
        }
      } catch (_err) {
        // ignore focus restore failure
      }
    }
  }

  function renderAll() {
    if (unmounted) return;
    triggerBtn.setAttribute('aria-label', t('aria_capsule'));
    popoverEl.setAttribute('aria-label', t('aria_popover'));
    detectHostTheme();
    renderTrigger();
    renderHoverBubble();
    renderPopover();
    if (contextMenuOpen) {
      renderContextMenu(lastMenuPos.x, lastMenuPos.y);
    }
    hasRendered = true;
  }

  // Event listeners
  const onTriggerEnter = () => {
    syncHostWorkspaceContextIfChanged(false);
    if (!currentVm.hover.enabled) return;
    hideContextMenu();
    interactionCtrl.onTriggerMouseEnter();
  };
  const onTriggerLeave = () => interactionCtrl.onTriggerMouseLeave();

  const onTriggerClick = (ev) => {
    if (ev && typeof ev.button === 'number' && ev.button !== 0) return;
    if (ev) ev.stopPropagation();
    hideContextMenu();
    const now = Date.now();
    if (lastTriggerClickAt > 0 && (now - lastTriggerClickAt) <= 260) {
      lastTriggerClickAt = 0;
      emitOpenPanel();
      return;
    }
    lastTriggerClickAt = now;
    interactionCtrl.onTriggerClick();
  };

  const onTriggerContextMenu = (ev) => {
    if (ev) {
      ev.preventDefault();
      ev.stopPropagation();
    }
    interactionCtrl.closeTier2();
    hoverBubbleEl.classList.remove('is-open');
    const x = ev && typeof ev.clientX === 'number' ? ev.clientX : undefined;
    const y = ev && typeof ev.clientY === 'number' ? ev.clientY : undefined;
    renderContextMenu(x, y);
  };

  const onGlobalClick = (ev) => {
    const path = ev && typeof ev.composedPath === 'function' ? ev.composedPath() : [];
    if (path.includes(host) || path.includes(portalHost)) return;
    lastTriggerClickAt = 0;
    hideContextMenu();
    interactionCtrl.onOutsideClick();
  };

  const onGlobalKeyDown = (ev) => {
    if (ev && ev.key === 'Escape') {
      lastTriggerClickAt = 0;
      hideContextMenu();
      interactionCtrl.onEscape();
    }
  };

  const onWindowResize = () => {
    const moved = mountHostElement(currentVm.position);
    if (moved) {
      detectHostTheme();
    }
    const st = interactionCtrl.getState();
    if (st.tier2Open) {
      positionFloatingEl(popoverEl, POPOVER_WIDTH);
    } else if (st.tier1Open) {
      positionFloatingEl(hoverBubbleEl, HOVER_CARD_WIDTH);
    }
    hideContextMenu();
  };

  triggerBtn.addEventListener('mouseenter', onTriggerEnter);
  triggerBtn.addEventListener('mouseleave', onTriggerLeave);
  triggerBtn.addEventListener('click', onTriggerClick);
  triggerBtn.addEventListener('contextmenu', onTriggerContextMenu);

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

  // Host panel reveal helpers (Antigravity Desktop aux pane)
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
        if (
          el.closest(
            '[data-testid="conversation-view"], [data-testid="breadcrumb-segment"], [data-testid="conversation-list-sidebar"], [data-testid="project-header"], [data-testid="background-task-row"], [data-testid="tool-group-collapsible"]'
          )
        ) {
          return false;
        }
      } catch (_err) {
        // ignore
      }
    }
    const testId =
      typeof el.getAttribute === 'function' ? String(el.getAttribute('data-testid') || '').trim() : '';
    if (
      testId === 'breadcrumb-segment' ||
      testId === 'project-header' ||
      testId === 'background-task-row' ||
      testId === 'tool-group-collapsible' ||
      testId === 'plugin-sidebar-more-button'
    ) {
      return false;
    }
    const href = typeof el.getAttribute === 'function' ? String(el.getAttribute('href') || '').trim().toLowerCase() : '';
    if (href && (href.includes('castrun_monitor') || /\\/castrun(?:[/?#]|$)/i.test(href))) {
      return true;
    }
    const text = String(el.textContent || '').trim();
    const aria = typeof el.getAttribute === 'function' ? String(el.getAttribute('aria-label') || '').trim() : '';
    const title = typeof el.getAttribute === 'function' ? String(el.getAttribute('title') || '').trim() : '';
    const excludeActionRe = /(?:\\u5173\\u95ed|\\u66f4\\u591a\\u9009\\u9879|\\u5bf9\\u8bdd\\uff1a|\\u9879\\u76ee\\uff1a|\\bclose\\b|\\bmore options\\b)/i;
    if (excludeActionRe.test(aria) || excludeActionRe.test(title)) {
      return false;
    }
    const norm = (s) => s.toLowerCase().replace(/\\s+/g, ' ').trim();
    const candidates = [text, aria, title].filter((s) => s && s.length <= 48);
    return candidates.some((c) => {
      const n = norm(c);
      return (
        n === 'castrun' ||
        n === 'castrun monitor' ||
        n === 'open castrun' ||
        n === 'castrun \\u76d1\\u63a7'
      );
    });
  }

  function findAuxPaneContainer() {
    if (typeof document.querySelector !== 'function') return null;

    // Antigravity 2.43+ uses explicit [data-side-panel-open] / [data-aux-pane-open] on the right aux pane.
    // When this marker exists in the DOM, trust it exclusively and wait until width >= 120 during the
    // 500ms slide-in transition instead of falling back into main conversation / overview nodes.
    let explicitSidePanel = null;
    try {
      explicitSidePanel = document.querySelector('[data-side-panel-open], [data-aux-pane-open]');
    } catch (_err) {
      explicitSidePanel = null;
    }
    if (explicitSidePanel) {
      let openPanel = null;
      try {
        openPanel = document.querySelector('[data-side-panel-open="true"], [data-aux-pane-open="true"]');
      } catch (_err) {
        openPanel = null;
      }
      if (!openPanel || !isElVisible(openPanel)) return null;
      const r = typeof openPanel.getBoundingClientRect === 'function' ? openPanel.getBoundingClientRect() : null;
      if (r && r.width < 120) return null;
      return openPanel;
    }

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
              '[data-side-panel-open="true"], [data-aux-pane-open="true"], [data-testid="side-panel-new-tab-button"], [data-testid="new-tab-card-extensions"]'
            );
          } catch (_err) {
            auxMarker = null;
          }
          if (auxMarker && isElVisible(auxMarker)) return ch;
        }
      }
      let splitSash = null;
      try {
        splitSash = split.querySelector(
          ':scope > [data-split-sash="true"], [data-testid="side-panel-sash"], [data-testid="aux-pane-sash"]'
        );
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
      sash = document.querySelector(
        '[data-testid="aux-pane-split"] > [data-split-sash="true"], [data-testid="aux-pane-sash"], [data-testid="side-panel-sash"]'
      );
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
        '[data-testid="side-panel-new-tab-button"], [data-testid="new-tab-card-extensions"], [data-side-panel-strip="true"], [aria-label="Overview"], [aria-label="\\u6982\\u89c8"]'
      );
    } catch (_err) {
      floatingMarker = null;
    }
    if (floatingMarker) {
      const markerTestId =
        typeof floatingMarker.getAttribute === 'function'
          ? String(floatingMarker.getAttribute('data-testid') || '')
          : '';
      if (
        markerTestId.startsWith('overview-panel-host') ||
        (typeof floatingMarker.closest === 'function' &&
          floatingMarker.closest(
            '[data-side-panel-open="false"], [data-aux-pane-open="false"], [data-testid^="overview-panel-host"]'
          ))
      ) {
        floatingMarker = null;
      }
    }
    if (floatingMarker && isElVisible(floatingMarker)) {
      const mr = typeof floatingMarker.getBoundingClientRect === 'function'
        ? floatingMarker.getBoundingClientRect()
        : null;
      if (mr && mr.width >= 120 && mr.height >= 120) {
        return floatingMarker;
      }
      let cur = floatingMarker.parentElement;
      while (cur && cur !== document.body && cur !== document.documentElement) {
        const r = typeof cur.getBoundingClientRect === 'function' ? cur.getBoundingClientRect() : null;
        if (r && r.width >= 120 && r.height >= 120) return cur;
        cur = cur.parentElement;
      }
    }
    return null;
  }

  function normalizeAuxButtonText(el) {
    if (!el) return '';
    const raw = String(el.textContent || '')
      .replace(/[>\\u203a\\u25b8\\u25b6]/g, ' ')
      .replace(/\\s+/g, ' ')
      .trim()
      .toLowerCase();
    if (raw) return raw;
    if (typeof el.getAttribute === 'function') {
      return String(el.getAttribute('aria-label') || el.getAttribute('title') || '')
        .replace(/\\s+/g, ' ')
        .trim()
        .toLowerCase();
    }
    return '';
  }

  function isPluginsTriggerButton(btn) {
    if (!btn || !isElVisible(btn)) return false;
    if (typeof btn.closest === 'function') {
      try {
        if (btn.closest('[data-testid="conversation-view"]')) return false;
      } catch (_err) {
        // ignore
      }
    }
    const text = normalizeAuxButtonText(btn);
    const hp = typeof btn.getAttribute === 'function' ? String(btn.getAttribute('aria-haspopup') || '') : '';
    return (
      (text === 'plugins' || text === 'extensions' || text === '\\u63d2\\u4ef6') &&
      (!hp || hp === 'menu' || hp === 'listbox' || hp === 'true')
    );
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
        const candidates = auxPane.querySelectorAll('button, [role="button"], [aria-haspopup="menu"], [aria-haspopup="listbox"]');
        for (const btn of candidates) {
          if (isPluginsTriggerButton(btn)) return btn;
        }
      } catch (_err) {
        // ignore
      }
    }
    if (typeof document.querySelectorAll === 'function') {
      try {
        const winW = typeof window.innerWidth === 'number' && window.innerWidth > 0 ? window.innerWidth : 0;
        const candidates = document.querySelectorAll('[aria-haspopup="menu"], [aria-haspopup="listbox"], button, [role="button"]');
        for (const btn of candidates) {
          if (!isPluginsTriggerButton(btn)) continue;
          if (winW > 0 && typeof btn.getBoundingClientRect === 'function') {
            const r = btn.getBoundingClientRect();
            if (r && r.left < winW * 0.4) continue;
          }
          return btn;
        }
      } catch (_err) {
        // ignore
      }
    }
    return null;
  }

  function findCastRunTabInAuxPane(auxPane) {
    if (!auxPane || typeof auxPane.querySelectorAll !== 'function') return null;
    let tabScope = auxPane;
    if (typeof auxPane.querySelector === 'function') {
      try {
        const strip = auxPane.querySelector('[data-side-panel-strip="true"]');
        if (strip) tabScope = strip;
      } catch (_err) {
        // ignore
      }
    }
    const paneRect = typeof auxPane.getBoundingClientRect === 'function'
      ? auxPane.getBoundingClientRect()
      : null;
    const nodes = tabScope.querySelectorAll('[role="tab"], button, [role="button"]');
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

  function dispatchPointerClickSequence(el) {
    if (!el || typeof el.dispatchEvent !== 'function') return;
    const rect = typeof el.getBoundingClientRect === 'function' ? el.getBoundingClientRect() : null;
    const cx = rect ? rect.left + rect.width / 2 : 0;
    const cy = rect ? rect.top + rect.height / 2 : 0;
    const baseOpts = {
      bubbles: true,
      cancelable: true,
      composed: true,
      button: 0,
      buttons: 1,
      clientX: cx,
      clientY: cy,
    };
    try {
      if (typeof PointerEvent === 'function') {
        el.dispatchEvent(new PointerEvent('pointerdown', Object.assign({}, baseOpts, { pointerId: 1, pointerType: 'mouse', isPrimary: true })));
      } else if (typeof Event === 'function') {
        el.dispatchEvent(new Event('pointerdown', { bubbles: true, cancelable: true }));
      }
    } catch (_err) {
      // ignore
    }
    try {
      if (typeof MouseEvent === 'function') {
        el.dispatchEvent(new MouseEvent('mousedown', baseOpts));
      } else if (typeof Event === 'function') {
        el.dispatchEvent(new Event('mousedown', { bubbles: true, cancelable: true }));
      }
    } catch (_err) {
      // ignore
    }
    try {
      if (typeof PointerEvent === 'function') {
        el.dispatchEvent(new PointerEvent('pointerup', Object.assign({}, baseOpts, { buttons: 0, pointerId: 1, pointerType: 'mouse', isPrimary: true })));
      } else if (typeof Event === 'function') {
        el.dispatchEvent(new Event('pointerup', { bubbles: true, cancelable: true }));
      }
    } catch (_err) {
      // ignore
    }
    try {
      if (typeof MouseEvent === 'function') {
        el.dispatchEvent(new MouseEvent('mouseup', Object.assign({}, baseOpts, { buttons: 0 })));
      } else if (typeof Event === 'function') {
        el.dispatchEvent(new Event('mouseup', { bubbles: true, cancelable: true }));
      }
    } catch (_err) {
      // ignore
    }
  }

  function clickMenuItemRobustly(menuItem) {
    if (!menuItem) return false;
    if (typeof menuItem.click === 'function') {
      menuItem.click();
    }
    if (menuItem.isConnected !== false && isElVisible(menuItem)) {
      dispatchPointerClickSequence(menuItem);
    }
    return true;
  }

  function isPopupTriggerExpanded(btn) {
    if (!btn) return false;
    const expanded =
      typeof btn.getAttribute === 'function'
        ? String(btn.getAttribute('aria-expanded') || '').toLowerCase()
        : '';
    const state =
      typeof btn.getAttribute === 'function'
        ? String(btn.getAttribute('data-state') || '').toLowerCase()
        : '';
    const hasPopupOpen =
      typeof btn.hasAttribute === 'function' && btn.hasAttribute('data-popup-open');
    return expanded === 'true' || state === 'open' || hasPopupOpen;
  }

  async function waitForCastRunMenuItem(attempts) {
    for (let i = 0; i < attempts; i += 1) {
      await sleepMs(50);
      const menuItem = findCastRunMenuItem();
      if (menuItem && typeof menuItem.click === 'function') {
        return menuItem;
      }
    }
    return null;
  }

  async function tryOpenCastRunViaPluginsButton(auxPane) {
    const pluginsBtn = findAuxPluginsButton(auxPane);
    if (!pluginsBtn) return false;

    // 1) Try standard click first (fast path & avoids toggling twice when click opens the menu)
    if (!isPopupTriggerExpanded(pluginsBtn) && typeof pluginsBtn.click === 'function') {
      pluginsBtn.click();
    }
    let menuItem = await waitForCastRunMenuItem(isPopupTriggerExpanded(pluginsBtn) ? 14 : 6);
    if (menuItem) {
      return clickMenuItemRobustly(menuItem);
    }

    // 2) Only try pointerdown/mousedown if the trigger is NOT already expanded
    //    (otherwise clicking again toggles an open Base UI popup closed!)
    if (!isPopupTriggerExpanded(pluginsBtn)) {
      dispatchPointerClickSequence(pluginsBtn);
      menuItem = await waitForCastRunMenuItem(isPopupTriggerExpanded(pluginsBtn) ? 14 : 6);
      if (menuItem) {
        return clickMenuItemRobustly(menuItem);
      }
    }

    // 3) Keyboard fallback only if still not expanded
    if (!isPopupTriggerExpanded(pluginsBtn)) {
      try {
        if (typeof pluginsBtn.focus === 'function') pluginsBtn.focus();
        if (typeof pluginsBtn.dispatchEvent === 'function' && typeof KeyboardEvent === 'function') {
          pluginsBtn.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
        }
      } catch (_err) {
        // ignore
      }
      menuItem = await waitForCastRunMenuItem(8);
      if (menuItem) {
        return clickMenuItemRobustly(menuItem);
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
          for (let i = 0; i < 16; i += 1) {
            await sleepMs(50);
            auxPane = findAuxPaneContainer();
            if (auxPane) break;
          }
          if (auxPane) {
            for (let i = 0; i < 12; i += 1) {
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
          for (let i = 0; i < 16; i += 1) {
            await sleepMs(50);
            const menuItem = findCastRunMenuItem();
            if (menuItem && typeof menuItem.click === 'function') {
              clickMenuItemRobustly(menuItem);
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
      } else if (hasAuxToggle) {
        if (await tryOpenCastRunViaPluginsButton(null)) {
          return { ok: true, mode: 'aux_plugins_menu' };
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

  window[REPLY_RESULT_NAME] = function onOverlayReplyResult(res) {
    if (unmounted || !res || typeof res !== 'object') return;
    const reqId = typeof res.requestId === 'string' ? res.requestId : '';
    let key = '';
    if (reqId && pendingReplies[reqId]) {
      key = pendingReplies[reqId].key;
      delete pendingReplies[reqId];
    } else if (res.runId || res.taskId) {
      key = String(res.runId || '') + ':' + String(res.taskId || '');
    }
    if (!key) return;

    if (res.ok) {
      suppressPopoverRender = true;
      interactionCtrl.clearDraft(key);
      suppressPopoverRender = false;
      replyStateByKey[key] = { status: 'ok', requestId: reqId, error: null };
      renderPopover();
      const timerId = setTimeout(() => {
        replyOkTimers.delete(timerId);
        if (replyStateByKey[key] && replyStateByKey[key].status === 'ok') {
          delete replyStateByKey[key];
          if (!unmounted) renderPopover();
        }
      }, 1600);
      replyOkTimers.add(timerId);
    } else {
      replyStateByKey[key] = {
        status: 'error',
        requestId: reqId,
        error: String(res.error || 'reply_failed'),
      };
      renderPopover();
    }
  };

  window[UPDATE_NAME] = function updateOverlay(payload) {
    if (unmounted || !payload || typeof payload !== 'object') return;
    if ('acknowledgedFailureSig' in payload && typeof payload.acknowledgedFailureSig === 'string') {
      const incomingAck = payload.acknowledgedFailureSig.trim();
      if (incomingAck) {
        acknowledgedFailureSig = incomingAck;
      }
    }
    if ('snapshot' in payload || 'config' in payload) {
      if (payload.snapshot && typeof payload.snapshot === 'object') {
        currentSnapshot = payload.snapshot;
      }
      if ('config' in payload) {
        currentConfig = payload.config;
      }
    } else if (!('acknowledgedFailureSig' in payload)) {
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
      a: acknowledgedFailureSig,
    });
    const hostConnected = Boolean(host.parentNode && (host.isConnected === undefined || host.isConnected));
    const portalConnected = Boolean(portalHost.parentNode && (portalHost.isConnected === undefined || portalHost.isConnected));
    if (nextSig === lastPayloadSignature && hostConnected && portalConnected && hasRendered) {
      if (mountHostElement(currentVm.position)) {
        detectHostTheme();
        const st = interactionCtrl.getState();
        if (st.tier2Open) {
          positionFloatingEl(popoverEl, POPOVER_WIDTH);
        } else if (st.tier1Open) {
          positionFloatingEl(hoverBubbleEl, HOVER_CARD_WIDTH);
        }
      }
      scheduleReconcile();
      return;
    }
    lastPayloadSignature = nextSig;

    // Evaluate preliminary VM to detect active -> all-completed transition for 20s doneLatch
    const prelimVm = computeCapsuleViewModel(currentSnapshot, currentConfig, buildRuntimeOpts());
    if (prelimVm.activeCount > 0) {
      clearDoneLatch();
      prevHadActiveRun = true;
      const activeRun = prelimVm.runs.find((r) => r.isActive) || prelimVm.runs[0] || null;
      lastActiveRunMeta = activeRun
        ? {
            runId: activeRun.runId,
            runName: activeRun.runName,
            completedCount: activeRun.completedCount,
            totalCount: activeRun.taskCount,
          }
        : {
            runId: prelimVm.activeRunId || '',
            runName: '',
            completedCount: prelimVm.completedTasks,
            totalCount: prelimVm.totalTasks,
          };
    } else if (
      prevHadActiveRun &&
      prelimVm.activeCount === 0 &&
      prelimVm.needsInputCount === 0 &&
      !prelimVm.isPaused &&
      !prelimVm.hasUnreadFailure
    ) {
      prevHadActiveRun = false;
      const matchedRun =
        (lastActiveRunMeta &&
          lastActiveRunMeta.runId &&
          prelimVm.runs.find((r) => r.runId === lastActiveRunMeta.runId)) ||
        prelimVm.runs[0] ||
        null;
      if (!matchedRun || !matchedRun.isFailed) {
        const completedCount = matchedRun
          ? matchedRun.completedCount
          : Math.max(prelimVm.completedTasks, lastActiveRunMeta ? lastActiveRunMeta.completedCount : 0);
        const totalCount = matchedRun
          ? Math.max(completedCount, matchedRun.taskCount)
          : Math.max(completedCount, prelimVm.totalTasks, lastActiveRunMeta ? lastActiveRunMeta.totalCount : 0);
        doneLatch = {
          runId: (matchedRun && matchedRun.runId) || (lastActiveRunMeta && lastActiveRunMeta.runId) || '',
          runName: (matchedRun && matchedRun.runName) || (lastActiveRunMeta && lastActiveRunMeta.runName) || '',
          completedCount,
          totalCount,
          expiresAtMs: Date.now() + 20000,
        };
        if (doneLatchTimer !== null) {
          clearTimeout(doneLatchTimer);
        }
        doneLatchTimer = setTimeout(() => {
          doneLatchTimer = null;
          doneLatch = null;
          if (!unmounted) {
            currentVm = computeCapsuleViewModel(currentSnapshot, currentConfig, buildRuntimeOpts());
            renderAll();
          }
        }, 20000);
      }
      lastActiveRunMeta = null;
    } else if (prelimVm.needsInputCount > 0 || prelimVm.hasUnreadFailure || prelimVm.isPaused) {
      clearDoneLatch();
    }

    currentVm = computeCapsuleViewModel(currentSnapshot, currentConfig, buildRuntimeOpts());

    const iState = interactionCtrl.getState();
    if (iState.armedKillRunId) {
      const stillActive = currentVm.runs.some(
        (r) => r.runId === iState.armedKillRunId && (r.isActive || r.isNeedsInput)
      );
      if (!stillActive) {
        interactionCtrl.cancelKill();
      }
    }

    mountHostElement(currentVm.position);
    scheduleReconcile();
    renderAll();
  };

  window[UNMOUNT_NAME] = function unmountOverlay() {
    if (unmounted) return;
    unmounted = true;

    destroyMiniOffice();
    interactionCtrl.destroy();
    clearDoneLatch();
    if (copiedTimer !== null) {
      clearTimeout(copiedTimer);
      copiedTimer = null;
    }
    for (const timerId of replyOkTimers) {
      clearTimeout(timerId);
    }
    replyOkTimers.clear();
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
    try {
      delete window[REPLY_RESULT_NAME];
    } catch (_err) {
      window[REPLY_RESULT_NAME] = undefined;
    }
    try {
      delete window.__castrunOverlayState;
    } catch (_err) {
      window.__castrunOverlayState = undefined;
    }
  };

  mountHostElement(currentVm.position);
  if (host.parentNode) {
    renderAll();
  }
  syncHostWorkspaceContextIfChanged(true);
  scheduleReconcile();
  return window.__castrunOverlayState;
})();`;
}
