import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import vm from 'node:vm';

import {
  CAPSULE_MESSAGES,
  DEFAULT_CAPSULE_CONFIG,
  WORKER_COLORS,
  computeCapsuleViewModel,
  computeFailureSignature,
  createCapsuleInteractionController,
  createHoverController,
  mapTaskStatusBubble,
  normalizeOverlayLocale,
  normalizeRoleKey,
  resolveAnchorPlacement,
  resolveOverlayLocale,
} from '../capsule-state.mjs';
import { CAPSULE_SPRITES } from '../capsule-sprites.mjs';
import {
  buildLocalHandoff,
  clearLocalManifestCache,
  collectLocalCapsuleSnapshot,
} from '../local-store.mjs';
import {
  PORTAL_ELEMENT_ID,
  REPLY_RESULT_HOOK_NAME,
  REVEAL_HOOK_NAME,
  ROOT_ELEMENT_ID,
  RPC_BINDING_NAME,
  UNMOUNT_HOOK_NAME,
  UPDATE_HOOK_NAME,
  buildInjectScript,
} from '../capsule-inject.mjs';

function createFakeTimerHarness() {
  let now = 0;
  let nextId = 1;
  const tasks = new Map();

  function setTimer(fn, ms) {
    const id = nextId++;
    tasks.set(id, { id, fn, runAt: now + ms });
    return id;
  }

  function clearTimer(id) {
    tasks.delete(id);
  }

  function advanceBy(ms) {
    const target = now + ms;
    while (true) {
      let earliest = null;
      for (const task of tasks.values()) {
        if (task.runAt <= target && (!earliest || task.runAt < earliest.runAt)) {
          earliest = task;
        }
      }
      if (!earliest) {
        now = target;
        break;
      }
      now = earliest.runAt;
      tasks.delete(earliest.id);
      earliest.fn();
    }
  }

  return { setTimer, clearTimer, advanceBy, pendingCount: () => tasks.size };
}

function createMiniDom() {
  class MockNode {
    constructor(tagName) {
      this.tagName = String(tagName || 'DIV').toUpperCase();
      this.id = '';
      this.className = '';
      this.children = [];
      this.parentNode = null;
      this.attributes = new Map();
      this.listeners = new Map();
      this.style = {
        props: new Map(),
        setProperty(k, v) { this.props.set(k, v); },
        removeProperty(k) { this.props.delete(k); },
      };
      this._textContent = '';
      this.innerHTML = '';
      this.shadowRoot = null;
      this.disabled = false;
      this.title = '';
      this.value = '';
      this.type = '';
      this.placeholder = '';
    }
    focus() {}
    setSelectionRange() {}
    get parentElement() { return this.parentNode; }
    get firstChild() { return this.children[0] || null; }
    get nextSibling() {
      if (!this.parentNode) return null;
      const idx = this.parentNode.children.indexOf(this);
      return idx >= 0 && idx + 1 < this.parentNode.children.length ? this.parentNode.children[idx + 1] : null;
    }
    get textContent() { return this._textContent; }
    set textContent(val) {
      this._textContent = String(val ?? '');
      if (this._textContent === '') {
        for (const ch of this.children) ch.parentNode = null;
        this.children = [];
      }
    }
    get classList() {
      return {
        add: (...cls) => {
          const set = new Set(this.className.split(/\s+/).filter(Boolean));
          for (const c of cls) set.add(c);
          this.className = [...set].join(' ');
        },
        remove: (...cls) => {
          const set = new Set(this.className.split(/\s+/).filter(Boolean));
          for (const c of cls) set.delete(c);
          this.className = [...set].join(' ');
        },
        contains: (c) => this.className.split(/\s+/).includes(c),
      };
    }
    appendChild(child) {
      if (child.parentNode) child.parentNode.removeChild(child);
      child.parentNode = this;
      this.children.push(child);
      return child;
    }
    insertBefore(child, ref) {
      if (child.parentNode) child.parentNode.removeChild(child);
      child.parentNode = this;
      if (!ref) {
        this.children.push(child);
        return child;
      }
      const idx = this.children.indexOf(ref);
      if (idx === -1) {
        this.children.push(child);
      } else {
        this.children.splice(idx, 0, child);
      }
      return child;
    }
    removeChild(child) {
      const idx = this.children.indexOf(child);
      if (idx >= 0) {
        this.children.splice(idx, 1);
        child.parentNode = null;
      }
      return child;
    }
    setAttribute(k, v) { this.attributes.set(k, String(v)); }
    getAttribute(k) { return this.attributes.has(k) ? this.attributes.get(k) : null; }
    removeAttribute(k) { this.attributes.delete(k); }
    attachShadow() {
      this.shadowRoot = new MockNode('#shadow-root');
      return this.shadowRoot;
    }
    addEventListener(type, fn) {
      if (!this.listeners.has(type)) this.listeners.set(type, new Set());
      this.listeners.get(type).add(fn);
    }
    removeEventListener(type, fn) {
      this.listeners.get(type)?.delete(fn);
    }
    dispatch(type, ev = {}) {
      const eventObj = {
        button: 0,
        preventDefault() {},
        stopPropagation() {},
        composedPath() { return []; },
        ...ev,
      };
      for (const fn of [...(this.listeners.get(type) || [])]) {
        fn(eventObj);
      }
    }
    getBoundingClientRect() {
      return { left: 900, right: 1020, top: 4, bottom: 26, width: 120, height: 22 };
    }
  }

  const documentElement = new MockNode('html');
  const body = new MockNode('body');
  documentElement.appendChild(body);
  const selectors = new Map();
  const docListeners = new Map();

  const doc = {
    documentElement,
    body,
    createElement: (tag) => new MockNode(tag),
    querySelector: (sel) => selectors.get(sel) || null,
    getElementById: (id) => {
      const stack = [documentElement];
      while (stack.length) {
        const cur = stack.pop();
        if (cur.id === id) return cur;
        for (const ch of cur.children) stack.push(ch);
      }
      return null;
    },
    addEventListener: (type, fn) => {
      if (!docListeners.has(type)) docListeners.set(type, new Set());
      docListeners.get(type).add(fn);
    },
    removeEventListener: (type, fn) => {
      docListeners.get(type)?.delete(fn);
    },
    _registerSelector: (sel, el) => selectors.set(sel, el),
    _listenerCount: () => [...docListeners.values()].reduce((acc, s) => acc + s.size, 0),
  };

  const winListeners = new Map();
  const win = {
    innerWidth: 1280,
    innerHeight: 800,
    getComputedStyle: () => ({
      backgroundColor: 'rgb(24, 24, 27)',
      getPropertyValue: () => '',
    }),
    matchMedia: () => ({ matches: false }),
    addEventListener: (type, fn) => {
      if (!winListeners.has(type)) winListeners.set(type, new Set());
      winListeners.get(type).add(fn);
    },
    removeEventListener: (type, fn) => {
      winListeners.get(type)?.delete(fn);
    },
    _listenerCount: () => [...winListeners.values()].reduce((acc, s) => acc + s.size, 0),
  };

  return { MockNode, doc, win };
}

function attachDefaultTitlebar(doc, MockNode) {
  const titlebar = new MockNode('div');
  titlebar.className = 'titlebar-right';
  titlebar.getBoundingClientRect = () => ({ left: 860, right: 1260, top: 0, bottom: 35, width: 400, height: 35 });
  doc.body.appendChild(titlebar);
  doc._registerSelector('.titlebar-right', titlebar);
  return titlebar;
}

test('WORKER_COLORS exposes exact colors for 4 workers', () => {
  assert.deepEqual(WORKER_COLORS, {
    antigravity: '#3b82f6',
    cursor: '#a855f7',
    codebuddy: '#22c55e',
    'gemini-cli': '#f97316',
  });
});

test('computeCapsuleViewModel handles disabled, active slots, alert idle modes, and pure idle modes', () => {
  // 1. disabled -> hidden
  const disabledVm = computeCapsuleViewModel(
    { active_count: 2, completed_tasks: 1, total_tasks: 4, elapsed_seconds: 65 },
    { enabled: false, appearance: { language: 'zh-CN' } }
  );
  assert.equal(disabledVm.mode, 'hidden');
  assert.equal(disabledVm.visible, false);
  assert.equal(disabledVm.locale, 'zh-CN');

  // 2. active -> respects slot order
  const activeVm = computeCapsuleViewModel(
    {
      origin: 'cursor',
      active_count: 2,
      completed_tasks: 3,
      total_tasks: 5,
      elapsed_seconds: 125,
      pause_writes: { paused: true, reason: 'maintenance' },
      runs: [
        { run_id: 'run-1', run_name: 'Feature A', status: 'running', completed_count: 3, task_count: 5, elapsed_seconds: 125 },
        { run_id: 'run-2', run_name: 'Feature B', status: 'completed', completed_count: 2, task_count: 2, elapsed_seconds: 40 },
        { run_id: 'run-3', run_name: 'Feature C', status: 'completed', completed_count: 1, task_count: 1, elapsed_seconds: 15 },
        { run_id: 'run-4', run_name: 'Feature D', status: 'completed', completed_count: 1, task_count: 1, elapsed_seconds: 10 },
      ],
    },
    {
      enabled: true,
      language: 'zh-CN',
      slots: ['elapsed', 'progress', 'alert', 'active_count'],
      hover: { recent_runs_limit: 2 },
      fps_mode: 'eco',
      reduced_motion: 'always',
    }
  );
  assert.equal(activeVm.mode, 'active');
  assert.equal(activeVm.visible, true);
  assert.deepEqual(
    activeVm.segments.map((s) => s.key),
    ['elapsed', 'progress', 'alert', 'active_count']
  );
  assert.deepEqual(
    activeVm.segments.map((s) => s.text),
    ['2m05s', '3/5', '⏸ 暂停', '2 运行中']
  );
  assert.equal(activeVm.runs.length, 2);
  assert.equal(activeVm.activeRunId, 'run-1');
  assert.equal(activeVm.canCopyHandoff, true);
  assert.equal(activeVm.fpsMode, 'eco');
  assert.equal(activeVm.reducedMotion, 'always');

  // 3. idle with pause_writes alert across icon / label / hidden
  const pausedIcon = computeCapsuleViewModel(
    { active_count: 0, pause_writes: { paused: true } },
    { enabled: true, idle_mode: 'icon', language: 'zh-CN' }
  );
  assert.equal(pausedIcon.mode, 'icon');
  assert.equal(pausedIcon.collapsed, true);
  assert.equal(pausedIcon.badgeTone, 'warn');

  const pausedLabel = computeCapsuleViewModel(
    { active_count: 0, pause_writes: { paused: true } },
    { enabled: true, idle_mode: 'label', language: 'zh-CN' }
  );
  assert.equal(pausedLabel.mode, 'label');
  assert.equal(pausedLabel.label, '⏸ 写入已暂停');
  assert.equal(pausedLabel.badgeTone, 'warn');

  const pausedHidden = computeCapsuleViewModel(
    { active_count: 0, pause_writes: { paused: true } },
    { enabled: true, idle_mode: 'hidden', language: 'zh-CN' }
  );
  assert.equal(pausedHidden.mode, 'hidden');
  assert.equal(pausedHidden.visible, false);

  // 4. idle with unread failure alert across icon / label / hidden
  const failIcon = computeCapsuleViewModel(
    { active_count: 0, has_unread_failure: true, failed_tasks: 3 },
    { enabled: true, idle_mode: 'icon', language: 'zh-CN' }
  );
  assert.equal(failIcon.mode, 'icon');
  assert.equal(failIcon.badgeTone, 'bad');

  const failLabel = computeCapsuleViewModel(
    { active_count: 0, has_unread_failure: true, failed_tasks: 3 },
    { enabled: true, idle_mode: 'label', language: 'zh-CN' }
  );
  assert.equal(failLabel.mode, 'label');
  assert.equal(failLabel.label, '⚠ 3 失败');
  assert.equal(failLabel.badgeTone, 'bad');

  const failHidden = computeCapsuleViewModel(
    { active_count: 0, has_unread_failure: true, failed_tasks: 3 },
    { enabled: true, idle_mode: 'hidden', language: 'zh-CN' }
  );
  assert.equal(failHidden.mode, 'hidden');

  // 5. pure idle across icon / label / hidden
  const pureIcon = computeCapsuleViewModel(
    { active_count: 0 },
    { enabled: true, idle_mode: 'icon', language: 'zh-CN' }
  );
  assert.equal(pureIcon.mode, 'icon');
  assert.equal(pureIcon.collapsed, true);
  assert.equal(pureIcon.badgeTone, 'none');
  assert.equal(pureIcon.canCopyHandoff, false);
  assert.equal(pureIcon.activeRunId, null);

  const pureLabel = computeCapsuleViewModel(
    { active_count: 0 },
    { enabled: true, idle_mode: 'label', language: 'zh-CN' }
  );
  assert.equal(pureLabel.mode, 'label');
  assert.equal(pureLabel.label, 'CastRun');
  assert.equal(pureLabel.badgeTone, 'none');

  const pureHidden = computeCapsuleViewModel(
    { active_count: 0 },
    { enabled: true, idle_mode: 'hidden', language: 'zh-CN' }
  );
  assert.equal(pureHidden.mode, 'hidden');
  assert.equal(pureHidden.visible, false);
});

test('computeCapsuleViewModel caps miniAgents to 10 and maps worker colors and status bubbles', () => {
  const agents = [];
  const statuses = ['running', 'queued', 'failed', 'completed'];
  const workers = ['antigravity', 'cursor', 'codebuddy', 'gemini-cli'];
  for (let i = 0; i < 12; i += 1) {
    agents.push({
      key: `r1:t${i}`,
      run_id: 'r1',
      task_id: `t${i}`,
      role_label: `Role ${i}`,
      worker: workers[i % workers.length],
      status: statuses[i % statuses.length],
      latest_title: `Work item ${i}`,
    });
  }

  const vm = computeCapsuleViewModel(
    { active_count: 1, mini_office_agents: agents },
    { enabled: true, appearance: { language: 'zh-CN' } }
  );
  assert.equal(vm.miniAgents.length, 10);
  assert.equal(vm.miniAgents[0].workerColor, '#3b82f6');
  assert.equal(vm.miniAgents[0].statusBubble, '敲代码');
  assert.match(vm.miniAgents[0].tooltip, /Role 0.*敲代码.*Work item 0/);

  assert.equal(vm.miniAgents[1].workerColor, '#a855f7');
  assert.equal(vm.miniAgents[1].statusBubble, '排队');

  assert.equal(vm.miniAgents[2].workerColor, '#22c55e');
  assert.equal(vm.miniAgents[2].statusBubble, '失败');

  assert.equal(vm.miniAgents[3].workerColor, '#f97316');
  assert.equal(vm.miniAgents[3].statusBubble, '摸鱼');
});

test('createHoverController enforces 180ms open, 260ms close, popover cancel, and 4000ms kill confirm lock', () => {
  const timers = createFakeTimerHarness();
  const states = [];
  const ctrl = createHoverController({
    enterDelayMs: 180,
    leaveDelayMs: 260,
    confirmLockMs: 4000,
    setTimer: timers.setTimer,
    clearTimer: timers.clearTimer,
    onChange: (st) => states.push(st),
  });

  // Trigger enter cancels if left before 180ms
  ctrl.onTriggerEnter();
  timers.advanceBy(100);
  ctrl.onTriggerLeave();
  timers.advanceBy(200);
  assert.equal(ctrl.getState().open, false);

  // Trigger enter opens at exactly 180ms
  ctrl.onTriggerEnter();
  timers.advanceBy(179);
  assert.equal(ctrl.getState().open, false);
  timers.advanceBy(1);
  assert.equal(ctrl.getState().open, true);

  // Leaving trigger starts 260ms timer, entering popover cancels it
  ctrl.onTriggerLeave();
  timers.advanceBy(200);
  ctrl.onPopoverEnter();
  timers.advanceBy(200);
  assert.equal(ctrl.getState().open, true);

  // Arm kill confirmation: locks popover for 4000ms even if mouse leaves
  ctrl.armKillConfirm('run-kill-1');
  assert.deepEqual(ctrl.getState(), {
    open: true,
    confirmLocked: true,
    armedKillRunId: 'run-kill-1',
  });

  ctrl.onPopoverLeave();
  ctrl.onTriggerLeave();
  timers.advanceBy(1000);
  assert.equal(ctrl.getState().open, true);
  assert.equal(ctrl.getState().confirmLocked, true);

  // Reaches 3999ms still locked, 4000ms auto-disarms
  timers.advanceBy(2999);
  assert.equal(ctrl.getState().confirmLocked, true);
  timers.advanceBy(1);
  assert.deepEqual(ctrl.getState(), {
    open: true,
    confirmLocked: false,
    armedKillRunId: null,
  });

  // After unlock, leaving popover closes in 260ms
  ctrl.onPopoverLeave();
  timers.advanceBy(259);
  assert.equal(ctrl.getState().open, true);
  timers.advanceBy(1);
  assert.equal(ctrl.getState().open, false);

  // Close immediate clears armed lock
  ctrl.armKillConfirm('run-kill-2');
  assert.equal(ctrl.getState().confirmLocked, true);
  ctrl.closeImmediate();
  assert.deepEqual(ctrl.getState(), {
    open: false,
    confirmLocked: false,
    armedKillRunId: null,
  });
  assert.equal(timers.pendingCount(), 0);
  assert.ok(states.length >= 5);
});

test('resolveAnchorPlacement handles usage-monitor coexistence, titlebar containers, and unmounted_wait', () => {
  const usageParent = { id: 'titlebar-parent' };
  const usageNode = { id: 'usage-monitor-capsule-root', parentElement: usageParent };
  const docWithUsage = {
    querySelector: (sel) => (sel === '#usage-monitor-capsule-root' ? usageNode : null),
  };

  const autoPlace = resolveAnchorPlacement(docWithUsage, 'auto');
  assert.equal(autoPlace.strategy, 'relative_to_usage');
  assert.equal(autoPlace.relation, 'before');
  assert.equal(autoPlace.anchor, usageNode);
  assert.equal(autoPlace.container, usageParent);

  const beforePlace = resolveAnchorPlacement(docWithUsage, 'before_usage');
  assert.equal(beforePlace.relation, 'before');

  const afterPlace = resolveAnchorPlacement(docWithUsage, 'after_usage');
  assert.equal(afterPlace.strategy, 'relative_to_usage');
  assert.equal(afterPlace.relation, 'after');
  assert.equal(afterPlace.anchor, usageNode);

  // Titlebar container priority: .titlebar-right > .window-controls-container > [role="menubar"]
  const titlebarRight = { className: 'titlebar-right' };
  const docWithTitlebar = {
    querySelector: (sel) => (sel === '.titlebar-right' ? titlebarRight : null),
  };
  const titlebarPlace = resolveAnchorPlacement(docWithTitlebar, 'auto');
  assert.equal(titlebarPlace.strategy, 'titlebar_container');
  assert.equal(titlebarPlace.selector, '.titlebar-right');
  assert.equal(titlebarPlace.container, titlebarRight);
  assert.equal(titlebarPlace.fixed, false);

  const controlsParent = { className: 'titlebar' };
  const controlsEl = { className: 'window-controls-container', parentElement: controlsParent };
  const docWithControls = {
    querySelector: (sel) => (sel === '.window-controls-container' ? controlsEl : null),
  };
  const controlsPlace = resolveAnchorPlacement(docWithControls, 'auto');
  assert.equal(controlsPlace.strategy, 'titlebar_container');
  assert.equal(controlsPlace.relation, 'before');
  assert.equal(controlsPlace.container, controlsParent);

  // No valid titlebar -> unmounted_wait (no fixed fallback onto document.body)
  const bodyEl = { tagName: 'BODY' };
  const emptyDoc = { querySelector: () => null, body: bodyEl };
  const fallbackPlace = resolveAnchorPlacement(emptyDoc, 'auto');
  assert.equal(fallbackPlace.strategy, 'unmounted_wait');
  assert.equal(fallbackPlace.fixed, false);
  assert.equal(fallbackPlace.container, null);
  assert.equal(fallbackPlace.anchor, null);
});

test('buildInjectScript produces valid JS with Shadow DOM, hooks, coexistence, RPC, and clean unmount', () => {
  const script = buildInjectScript({
    origin: 'antigravity_desktop',
    snapshot: {
      origin: 'antigravity_desktop',
      active_count: 1,
      completed_tasks: 1,
      total_tasks: 3,
      elapsed_seconds: 42,
      runs: [
        {
          run_id: 'run-alpha',
          run_name: 'Alpha Run',
          status: 'running',
          completed_count: 1,
          task_count: 3,
          elapsed_seconds: 42,
        },
      ],
    },
  });

  // Syntax check via Function constructor
  assert.doesNotThrow(() => new Function(script));

  // Verify key markers & hooks exist in generated script
  assert.match(script, new RegExp(ROOT_ELEMENT_ID));
  assert.match(script, new RegExp(RPC_BINDING_NAME));
  assert.match(script, new RegExp(UPDATE_HOOK_NAME));
  assert.match(script, new RegExp(UNMOUNT_HOOK_NAME));
  assert.match(script, new RegExp(REPLY_RESULT_HOOK_NAME));
  assert.match(script, /attachShadow/);
  assert.match(script, /368px/);
  assert.match(script, /112px/);
  assert.match(script, /完整面板 ↗/);
  assert.match(script, /已复制/);
  assert.equal(script.includes('createPixelAgentSvg'), false, 'legacy 7x8 block sprite helper must be removed');
  assert.match(script, /data:image\/png;base64,/);

  // Execute inside a lightweight stub window/document to verify mount, update, RPC, and clean unmount
  const { MockNode, doc, win } = createMiniDom();
  const titlebar = new MockNode('div');
  const usageCapsule = new MockNode('div');
  usageCapsule.id = 'usage-monitor-capsule-root';
  titlebar.appendChild(usageCapsule);
  doc.body.appendChild(titlebar);
  doc._registerSelector('#usage-monitor-capsule-root', usageCapsule);

  const rpcCalls = [];
  win[RPC_BINDING_NAME] = (raw) => rpcCalls.push(JSON.parse(raw));

  const runner = new Function('window', 'document', script);
  runner(win, doc);

  const mountedHost = doc.getElementById(ROOT_ELEMENT_ID);
  const portalHost = doc.getElementById(PORTAL_ELEMENT_ID);
  assert.ok(mountedHost, 'capsule root should be mounted');
  assert.ok(mountedHost.shadowRoot, 'capsule should use Shadow DOM');
  assert.equal(titlebar.children[0], mountedHost, 'auto position should insert before usage-monitor');
  assert.equal(titlebar.children[1], usageCapsule);
  assert.equal(typeof win[UPDATE_HOOK_NAME], 'function');
  assert.equal(typeof win[UNMOUNT_HOOK_NAME], 'function');
  assert.equal(typeof win[REPLY_RESULT_HOOK_NAME], 'function');

  // Single left-click toggles Tier 2 popover; rapid second click (double-click <= 260ms) emits openPanel RPC
  const triggerBtn = mountedHost.shadowRoot.children.find((n) => n.className.includes('cr-capsule'));
  const popoverEl = portalHost.shadowRoot.children.find((n) => n.className.includes('cr-popover'));
  assert.ok(triggerBtn, 'capsule trigger button should exist');
  assert.ok(popoverEl, 'tier 2 popover should exist');
  triggerBtn.dispatch('click');
  assert.equal(popoverEl.classList.contains('is-open'), true, 'single click should open Tier 2 popover');
  assert.equal(rpcCalls.length, 0);
  triggerBtn.dispatch('click');
  assert.equal(popoverEl.classList.contains('is-open'), false, 'double click should close Tier 2 and open panel');
  assert.equal(rpcCalls.length, 1);
  assert.deepEqual(rpcCalls[0], { action: 'openPanel', origin: 'antigravity_desktop' });

  // Update with after_usage position -> moves after usage-monitor
  win[UPDATE_HOOK_NAME]({
    snapshot: { origin: 'antigravity_desktop', active_count: 0, pause_writes: { paused: true } },
    config: { enabled: true, idle_mode: 'label', position: 'after_usage' },
  });
  assert.equal(titlebar.children[0], usageCapsule);
  assert.equal(titlebar.children[1], mountedHost);

  // Clean unmount removes DOM node, global listeners, and window hooks
  win[UNMOUNT_HOOK_NAME]();
  assert.equal(doc.getElementById(ROOT_ELEMENT_ID), null);
  assert.equal(win[UPDATE_HOOK_NAME], undefined);
  assert.equal(win[UNMOUNT_HOOK_NAME], undefined);
  assert.equal(win[REPLY_RESULT_HOOK_NAME], undefined);
  assert.equal(doc._listenerCount(), 0);
  assert.equal(win._listenerCount(), 0);
});

test('CAPSULE_MESSAGES maintains symmetric keys and placeholders across zh-CN and en', () => {
  assert.equal(DEFAULT_CAPSULE_CONFIG.language, 'auto');
  const zhDict = CAPSULE_MESSAGES['zh-CN'];
  const enDict = CAPSULE_MESSAGES.en;
  assert.ok(zhDict && enDict);
  assert.equal(Object.isFrozen(CAPSULE_MESSAGES), true);
  assert.equal(Object.isFrozen(zhDict), true);
  assert.equal(Object.isFrozen(enDict), true);

  const zhKeys = Object.keys(zhDict).sort();
  const enKeys = Object.keys(enDict).sort();
  assert.deepEqual(zhKeys, enKeys);

  const extractPlaceholders = (text) => {
    const found = new Set();
    for (const m of String(text).matchAll(/\{(\w+)\}/g)) {
      found.add(m[1]);
    }
    return [...found].sort();
  };

  for (const key of zhKeys) {
    assert.deepEqual(
      extractPlaceholders(zhDict[key]),
      extractPlaceholders(enDict[key]),
      `placeholder mismatch for key: ${key}`
    );
  }
});

test('normalizeOverlayLocale, resolveOverlayLocale, and mapTaskStatusBubble support zh/en/auto', () => {
  assert.equal(normalizeOverlayLocale('zh'), 'zh-CN');
  assert.equal(normalizeOverlayLocale('zh-cn'), 'zh-CN');
  assert.equal(normalizeOverlayLocale('zh_CN'), 'zh-CN');
  assert.equal(normalizeOverlayLocale('zh-TW'), 'zh-CN');
  assert.equal(normalizeOverlayLocale('en'), 'en');
  assert.equal(normalizeOverlayLocale('en-US'), 'en');
  assert.equal(normalizeOverlayLocale('en_GB'), 'en');
  assert.equal(normalizeOverlayLocale('fr-FR'), null);
  assert.equal(normalizeOverlayLocale(''), null);
  assert.equal(normalizeOverlayLocale(null), null);

  assert.equal(resolveOverlayLocale('zh-CN', 'en-US'), 'zh-CN');
  assert.equal(resolveOverlayLocale('en', 'zh-CN'), 'en');
  assert.equal(resolveOverlayLocale('auto', 'zh-Hans-CN'), 'zh-CN');
  assert.equal(resolveOverlayLocale('auto', 'en-US'), 'en');
  assert.equal(resolveOverlayLocale('auto', 'ja-JP'), 'en');
  assert.equal(resolveOverlayLocale(undefined, 'zh_CN'), 'zh-CN');
  assert.equal(resolveOverlayLocale(undefined, 'fr-FR'), 'en');

  assert.equal(mapTaskStatusBubble('running').statusBubble, '敲代码');
  assert.equal(mapTaskStatusBubble('queued').statusBubble, '排队');
  assert.equal(mapTaskStatusBubble('failed').statusBubble, '失败');
  assert.equal(mapTaskStatusBubble('completed').statusBubble, '摸鱼');

  assert.equal(mapTaskStatusBubble('running', 'en').statusBubble, 'Coding');
  assert.equal(mapTaskStatusBubble('pending', 'en').statusBubble, 'Queued');
  assert.equal(mapTaskStatusBubble('verify_failed', 'en').statusBubble, 'Failed');
  assert.equal(mapTaskStatusBubble('idle', 'en').statusBubble, 'Idle');
});

test('computeCapsuleViewModel renders en/auto locales, precedence, and builtin role labels', () => {
  const snapshot = {
    origin: 'vscode',
    active_count: 2,
    completed_tasks: 1,
    total_tasks: 4,
    failed_tasks: 1,
    has_unread_failure: true,
    elapsed_seconds: 90,
    pause_writes: { paused: true },
    language: 'zh-CN',
    runs: [
      {
        run_id: 'r1',
        status: 'running',
        active_tasks: [
          { task_id: 't1', role: 'scout', role_label: '代码摸底员', worker: 'cursor', status: 'running' },
          { task_id: 't2', role: 'planner', worker: 'antigravity', status: 'queued' },
          { task_id: 't3', role: 'builder', role_label: '一线搬砖侠', worker: 'codebuddy', status: 'running' },
          { task_id: 't4', role: 'qa', worker: 'gemini-cli', status: 'failed' },
          { task_id: 't5', role: 'chief', worker: 'cursor', status: 'idle' },
          { task_id: 't6', role: 'reviewer', role_label: 'Custom Lead', worker: 'antigravity', status: 'running' },
        ],
      },
    ],
  };

  // config.appearance.language beats snapshot.language
  const enVm = computeCapsuleViewModel(snapshot, {
    enabled: true,
    appearance: { language: 'en' },
  });
  assert.equal(enVm.language, 'en');
  assert.equal(enVm.locale, 'en');
  assert.deepEqual(
    enVm.segments.map((s) => s.text),
    ['1/4', '1m30s', '⏸ Paused']
  );
  assert.equal(enVm.runs[0].activeTasks[0].roleLabel, 'Scout');
  assert.equal(enVm.runs[0].activeTasks[0].statusBubble, 'Coding');
  assert.equal(enVm.runs[0].activeTasks[1].roleLabel, 'Architect');
  assert.equal(enVm.runs[0].activeTasks[1].statusBubble, 'Queued');
  assert.equal(enVm.runs[0].activeTasks[2].roleLabel, 'Builder');
  assert.equal(enVm.runs[0].activeTasks[3].roleLabel, 'QA');
  assert.equal(enVm.runs[0].activeTasks[3].statusBubble, 'Failed');
  assert.equal(enVm.runs[0].activeTasks[4].roleLabel, 'Chief');
  assert.equal(enVm.runs[0].activeTasks[4].statusBubble, 'Idle');
  // Custom role_label is preserved untouched
  assert.equal(enVm.runs[0].activeTasks[5].roleLabel, 'Custom Lead');

  // auto with English hostLang
  const autoEnVm = computeCapsuleViewModel(
    { active_count: 0, pause_writes: { paused: true }, has_unread_failure: true, failed_tasks: 2 },
    { enabled: true, idle_mode: 'label', appearance: { language: 'auto' } },
    { hostLang: 'en-US' }
  );
  assert.equal(autoEnVm.language, 'auto');
  assert.equal(autoEnVm.locale, 'en');
  assert.equal(autoEnVm.label, '⏸ Writes paused · ⚠ 2 failed');

  // auto with Chinese hostLang
  const autoZhVm = computeCapsuleViewModel(
    { active_count: 0, pause_writes: { paused: true }, has_unread_failure: true, failed_tasks: 2 },
    { enabled: true, idle_mode: 'label', appearance: { language: 'auto' } },
    { hostLang: 'zh-CN' }
  );
  assert.equal(autoZhVm.language, 'auto');
  assert.equal(autoZhVm.locale, 'zh-CN');
  assert.equal(autoZhVm.label, '⏸ 写入已暂停 · ⚠ 2 失败');

  // snapshot.language fallback when config does not specify language
  const snapLangVm = computeCapsuleViewModel(
    { active_count: 1, language: 'en' },
    { enabled: true }
  );
  assert.equal(snapLangVm.language, 'en');
  assert.equal(snapLangVm.locale, 'en');
  assert.equal(snapLangVm.segments[0].text, '1 running');
});

test('buildInjectScript supports auto hostLang detection and hot language switching without reload', () => {
  const script = buildInjectScript({
    origin: 'cursor',
    snapshot: {
      origin: 'cursor',
      active_count: 1,
      completed_tasks: 1,
      total_tasks: 2,
      elapsed_seconds: 12,
      runs: [
        {
          run_id: 'run-hot',
          run_name: 'Hot Switch Run',
          status: 'running',
          completed_count: 1,
          task_count: 2,
          elapsed_seconds: 12,
          active_tasks: [
            { task_id: 't1', role: 'builder', role_label: '一线搬砖侠', worker: 'cursor', status: 'running' },
          ],
        },
      ],
    },
    config: { enabled: true, appearance: { language: 'auto' } },
  });

  const { MockNode, doc, win } = createMiniDom();
  attachDefaultTitlebar(doc, MockNode);
  win.navigator = { language: 'en-US' };
  const origSetTimeout = globalThis.setTimeout;
  const origClearTimeout = globalThis.clearTimeout;
  const timers = createFakeTimerHarness();
  globalThis.setTimeout = timers.setTimer;
  globalThis.clearTimeout = timers.clearTimer;

  const collectTexts = (node) => {
    const out = [];
    if (node._textContent) out.push(node._textContent);
    for (const ch of node.children || []) out.push(...collectTexts(ch));
    return out;
  };
  const findByClass = (root, cls) => {
    if (root.className && root.className.split(/\s+/).includes(cls)) return root;
    for (const ch of root.children || []) {
      const hit = findByClass(ch, cls);
      if (hit) return hit;
    }
    return null;
  };

  try {
    const runner = new Function('window', 'document', script);
    runner(win, doc);

    const host = doc.getElementById(ROOT_ELEMENT_ID);
    const portalHost = doc.getElementById(PORTAL_ELEMENT_ID);
    assert.ok(portalHost, 'floating popover/menu should mount inside dedicated body portal');
    assert.equal(portalHost.parentNode, doc.body);
    const triggerBtn = findByClass(host.shadowRoot, 'cr-capsule');
    const popoverEl = findByClass(portalHost.shadowRoot, 'cr-popover');
    const menuEl = findByClass(portalHost.shadowRoot, 'cr-context-menu');

    assert.equal(triggerBtn.getAttribute('aria-label'), 'CastRun Monitor');
    assert.ok(collectTexts(triggerBtn).includes('1/2'));

    // Click opens Tier 2 popover directly
    triggerBtn.dispatch('click');
    assert.ok(popoverEl.classList.contains('is-open'));
    let popTexts = collectTexts(popoverEl);
    assert.ok(popTexts.includes('Full Panel ↗'));
    assert.ok(popTexts.includes('Copy handoff'));
    assert.ok(popTexts.includes('Diff'));
    assert.ok(popTexts.includes('Kill Run'));

    // Arm 4s kill-confirm lock in English
    const killBtnEn = findByClass(popoverEl, 'is-danger');
    assert.ok(killBtnEn);
    killBtnEn.dispatch('click');
    popTexts = collectTexts(popoverEl);
    assert.ok(popTexts.includes('Cancel'));
    assert.ok(popTexts.includes('Confirm kill?'));

    // Hot-switch directly via __castrunOverlayUpdate(snapshot) with language: 'zh-CN'
    win[UPDATE_HOOK_NAME]({
      origin: 'cursor',
      language: 'zh-CN',
      active_count: 1,
      completed_tasks: 1,
      total_tasks: 2,
      elapsed_seconds: 15,
      runs: [
        {
          run_id: 'run-hot',
          run_name: 'Hot Switch Run',
          status: 'running',
          completed_count: 1,
          task_count: 2,
          elapsed_seconds: 15,
          active_tasks: [
            { task_id: 't1', role: 'builder', role_label: 'Builder', worker: 'cursor', status: 'running' },
          ],
        },
      ],
    });

    assert.equal(triggerBtn.getAttribute('aria-label'), 'CastRun 监控');
    assert.ok(collectTexts(triggerBtn).includes('1/2'));
    popTexts = collectTexts(popoverEl);
    assert.ok(popTexts.includes('完整面板 ↗'));
    assert.ok(popTexts.includes('复制交接'));
    assert.ok(popTexts.includes('Diff'));
    assert.ok(popTexts.includes('取消'));
    assert.ok(popTexts.includes('确认终止?'));

    // Open context menu in zh-CN, then hot-switch back to en
    triggerBtn.dispatch('contextmenu', { clientX: 800, clientY: 30 });
    assert.ok(menuEl.classList.contains('is-open'));
    assert.deepEqual(collectTexts(menuEl), ['刷新状态', '暂停写入', '打开设置', '打开完整面板 ↗']);

    win[UPDATE_HOOK_NAME]({
      snapshot: {
        origin: 'cursor',
        language: 'en',
        active_count: 1,
        runs: [{ run_id: 'run-hot', status: 'running' }],
      },
      config: { enabled: true, appearance: { language: 'en' } },
    });
    assert.deepEqual(collectTexts(menuEl), ['Refresh status', 'Pause writes', 'Open settings', 'Open Monitor ↗']);

    win[UNMOUNT_HOOK_NAME]();
  } finally {
    globalThis.setTimeout = origSetTimeout;
    globalThis.clearTimeout = origClearTimeout;
  }
});

test('buildInjectScript avoids innerHTML for Trusted Types CSP and mounts in Antigravity titlebar', async () => {
  const script = buildInjectScript({
    origin: 'antigravity',
    snapshot: {
      origin: 'antigravity',
      active_count: 0,
      language: 'zh-CN',
      mini_office_agents: [{ key: 'a1', worker: 'antigravity', status: 'idle', role: 'builder' }],
    },
    config: { enabled: true, idle_mode: 'icon', position: 'auto', appearance: { language: 'zh-CN' } },
  });

  // Must not use .innerHTML anywhere (breaks under Electron/VS Code Trusted Types CSP)
  assert.equal(script.includes('.innerHTML'), false, 'injected script must not assign innerHTML');
  // Must not attach a document.body MutationObserver (can freeze streaming React hosts)
  assert.equal(script.includes('MutationObserver'), false, 'injected script must not use MutationObserver');

  // Verify Antigravity Desktop [class*="@container/titlebar"] right-group placement & before/after
  const titleLeft = { id: 'title-left' };
  const rightGroup = { id: 'title-right-shrink', className: 'shrink-0', children: [] };
  const agTitlebar = {
    children: [titleLeft, rightGroup],
    querySelector: (sel) => (sel === ':scope > div.shrink-0' ? rightGroup : null),
  };
  const docAg = {
    querySelector: (sel) => (sel === '[class*="@container/titlebar"]' ? agTitlebar : null),
  };
  const agAuto = resolveAnchorPlacement(docAg, 'auto');
  assert.equal(agAuto.strategy, 'titlebar_container');
  assert.equal(agAuto.container, rightGroup);
  assert.equal(agAuto.relation, 'prepend');

  const agAfter = resolveAnchorPlacement(docAg, 'after_usage');
  assert.equal(agAfter.strategy, 'titlebar_container');
  assert.equal(agAfter.container, rightGroup);
  assert.equal(agAfter.relation, 'append');

  // Verify peer capsule detection for #ag-usage-monitor-capsule
  const peerParent = { tagName: 'DIV', id: 'right-group' };
  const agUsagePeer = { id: 'ag-usage-monitor-capsule', parentElement: peerParent };
  const docWithAgPeer = {
    querySelector: (sel) => (sel === '#ag-usage-monitor-capsule' ? agUsagePeer : null),
  };
  const peerPlace = resolveAnchorPlacement(docWithAgPeer, 'before_usage');
  assert.equal(peerPlace.strategy, 'relative_to_usage');
  assert.equal(peerPlace.anchor, agUsagePeer);
  assert.equal(peerPlace.relation, 'before');

  // Execute injected script in strict TrustedHTML DOM where innerHTML throws
  const { MockNode, doc, win } = createMiniDom();
  doc.createElementNS = (_ns, tag) => new MockNode(tag);
  const origCreate = doc.createElement;
  doc.createElement = (tag) => {
    const node = origCreate(tag);
    Object.defineProperty(node, 'innerHTML', {
      set() {
        throw new TypeError("This document requires 'TrustedHTML' assignment.");
      },
      get() {
        return '';
      },
    });
    return node;
  };
  const titlebar = origCreate('div');
  doc.body.appendChild(titlebar);
  doc._registerSelector('.titlebar-right', titlebar);

  const fn = new Function('window', 'document', script);
  fn(win, doc);

  const mounted = doc.getElementById(ROOT_ELEMENT_ID);
  assert.ok(mounted);
  const triggerBtn = mounted.shadowRoot.children[1];
  const logoSpan = triggerBtn.children[0];
  assert.equal(logoSpan.className, 'cr-logo');
  assert.equal(logoSpan.children[0].tagName, 'SVG');
  assert.equal(logoSpan.children[0].children.length, 3);

  // Verify revealHostPanel clicks existing CastRun tab inside aux-pane
  let tabClicked = false;
  const castRunTab = origCreate('button');
  castRunTab.textContent = 'CastRun';
  castRunTab.click = () => {
    tabClicked = true;
  };
  const auxPane = origCreate('div');
  auxPane.querySelectorAll = () => [castRunTab];
  doc._registerSelector('[data-testid="aux-pane"]', auxPane);

  const revealRes = await win[REVEAL_HOOK_NAME]({ openSettings: true });
  assert.deepEqual(revealRes, { ok: true, mode: 'aux_tab' });
  assert.equal(tabClicked, true);

  // Verify transparent rgba(0, 0, 0, 0) + light host class resolves to light theme (not dark)
  doc.body.className = 'vs';
  win.getComputedStyle = () => ({
    backgroundColor: 'rgba(0, 0, 0, 0)',
    getPropertyValue: () => '',
  });
  win[UPDATE_HOOK_NAME]({
    snapshot: { origin: 'codebuddy', active_count: 0, language: 'zh-CN' },
    config: { enabled: true, idle_mode: 'icon', position: 'auto', appearance: { language: 'zh-CN' } },
  });
  assert.equal(mounted.getAttribute('data-theme'), 'light');

  win[UNMOUNT_HOOK_NAME]();
});

test('capsule auto-reanchors from unmounted_wait to delayed Antigravity toolbar, drops outer border, and uses 16px SVG settings icon', () => {
  const script = buildInjectScript({
    origin: 'antigravity',
    snapshot: {
      origin: 'antigravity',
      active_count: 0,
      language: 'zh-CN',
    },
    config: { enabled: true, idle_mode: 'icon', position: 'auto', appearance: { language: 'zh-CN' } },
  });

  // 1. Subtle 1px pill border, tabular-nums, & 16px SVG icon button CSS
  assert.match(script, /\.cr-capsule\s*\{[^}]*border:\s*1px solid var\(--cr-pill-border\);/);
  assert.match(script, /font-variant-numeric:\s*tabular-nums;/);
  assert.match(script, /\.cr-icon-btn svg\s*\{[^}]*width:\s*16px;[^}]*height:\s*16px;/);

  // 2. resolveAnchorPlacement prioritizes visible @container/titlebar -> pane-titlebar-toolbar and skips hidden 0x0 containers
  const hiddenTitlebar = {
    id: 'hidden-titlebar',
    className: 'flex @container/titlebar',
    getBoundingClientRect: () => ({ left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 }),
  };
  const visibleLeft = {
    id: 'visible-left',
    getBoundingClientRect: () => ({ left: 12, top: 4, right: 240, bottom: 32, width: 228, height: 28 }),
  };
  const visibleToolbar = {
    id: 'visible-toolbar',
    getBoundingClientRect: () => ({ left: 880, top: 4, right: 1258, bottom: 32, width: 378, height: 28 }),
  };
  const visibleTitlebar = {
    id: 'visible-titlebar',
    className: 'flex @container/titlebar',
    children: [visibleLeft, visibleToolbar],
    getBoundingClientRect: () => ({ left: 0, top: 0, right: 1280, bottom: 36, width: 1280, height: 36 }),
    querySelector: (sel) => (sel.includes('pane-titlebar-toolbar') ? visibleToolbar : null),
  };
  const docWithHiddenAndVisible = {
    querySelectorAll: (sel) =>
      sel === '[class*="@container/titlebar"]' ? [hiddenTitlebar, visibleTitlebar] : [],
    querySelector: () => null,
  };
  const visiblePlace = resolveAnchorPlacement(docWithHiddenAndVisible, 'auto', {
    hostId: 'antigravity_desktop',
    win: { innerWidth: 1280, innerHeight: 800 },
  });
  assert.equal(visiblePlace.strategy, 'titlebar_container');
  assert.equal(visiblePlace.selector, '[class*="@container/titlebar"]');
  assert.equal(visiblePlace.container, visibleToolbar);

  // 3. Runtime auto-reanchor from unmounted_wait -> @container/titlebar toolbar -> before usage-monitor peer
  const { MockNode, doc, win } = createMiniDom();
  doc.createElementNS = (_ns, tag) => new MockNode(tag);
  const origSetTimeout = globalThis.setTimeout;
  const origClearTimeout = globalThis.clearTimeout;
  const timers = createFakeTimerHarness();
  globalThis.setTimeout = timers.setTimer;
  globalThis.clearTimeout = timers.clearTimer;

  const findByClass = (root, cls) => {
    if (root.className && root.className.split(/\s+/).includes(cls)) return root;
    for (const ch of root.children || []) {
      const hit = findByClass(ch, cls);
      if (hit) return hit;
    }
    return null;
  };

  try {
    const runner = new Function('window', 'document', script);
    runner(win, doc);

    // Initially stays unmounted_wait with zero DOM residue because React titlebar has not mounted yet
    assert.equal(doc.getElementById(ROOT_ELEMENT_ID), null);
    assert.equal(doc.getElementById(PORTAL_ELEMENT_ID), null);
    assert.equal(win.__castrunOverlayState?.mounted, false);
    assert.equal(win.__castrunOverlayState?.strategy, 'unmounted_wait');

    // Antigravity Desktop titlebar + toolbar renders lazily
    const titlebar = new MockNode('div');
    titlebar.className = 'flex @container/titlebar';
    titlebar.getBoundingClientRect = () => ({ left: 0, right: 1280, top: 0, bottom: 38, width: 1280, height: 38 });
    const leftGroup = new MockNode('div');
    leftGroup.getBoundingClientRect = () => ({ left: 12, right: 320, top: 4, bottom: 32, width: 308, height: 28 });
    const toolbar = new MockNode('div');
    toolbar.setAttribute('data-testid', 'pane-titlebar-toolbar');
    toolbar.getBoundingClientRect = () => ({ left: 880, right: 1260, top: 4, bottom: 32, width: 380, height: 28 });
    const existingBtn = new MockNode('button');
    toolbar.appendChild(existingBtn);
    titlebar.appendChild(leftGroup);
    titlebar.appendChild(toolbar);
    titlebar.querySelector = (sel) => (sel.includes('pane-titlebar-toolbar') ? toolbar : null);
    doc.body.appendChild(titlebar);
    doc._registerSelector('[class*="@container/titlebar"]', titlebar);

    // Fast reconcile tick (500ms) mounts smoothly into toolbar without needing a new snapshot push
    timers.advanceBy(500);
    const host = doc.getElementById(ROOT_ELEMENT_ID);
    assert.ok(host);
    assert.equal(host.parentNode, toolbar);
    assert.equal(host.style.position, '');
    assert.equal(toolbar.children[0], host);
    assert.equal(win.__castrunOverlayState?.mounted, true);

    // usage-monitor peer mounts later; idle reconcile tick (1500ms) re-anchors before it
    const usagePeer = new MockNode('div');
    usagePeer.id = 'ag-usage-monitor-capsule';
    usagePeer.getBoundingClientRect = () => ({ left: 1020, right: 1120, top: 6, bottom: 30, width: 100, height: 24 });
    toolbar.appendChild(usagePeer);
    doc._registerSelector('#ag-usage-monitor-capsule', usagePeer);

    timers.advanceBy(1500);
    assert.equal(host.parentNode, toolbar);
    assert.equal(host.nextSibling, usagePeer);

    // Click opens Tier 2 popover with 16x16 SVG icon buttons inside header
    const portalHost = doc.getElementById(PORTAL_ELEMENT_ID);
    assert.ok(portalHost, 'portal host should exist on document.body');
    assert.equal(portalHost.parentNode, doc.body, 'portal must stay on body even after trigger anchors into titlebar');
    assert.equal(portalHost.getAttribute('data-theme'), host.getAttribute('data-theme'));
    const triggerBtn = findByClass(host.shadowRoot, 'cr-capsule');
    const popoverEl = findByClass(portalHost.shadowRoot, 'cr-popover');
    triggerBtn.dispatch('click');
    assert.ok(popoverEl.classList.contains('is-open'));
    const settingsBtn = popoverEl.children[0].children[1].children.find(
      (n) => n.className && n.className.includes('cr-icon-btn') && n.getAttribute('data-action') === 'openSettings'
    );
    assert.ok(settingsBtn, 'settings icon button should exist');
    assert.equal(settingsBtn.textContent, '');
    assert.equal(settingsBtn.children.length, 1);
    assert.equal(settingsBtn.children[0].tagName, 'SVG');
    assert.equal(settingsBtn.children[0].getAttribute('width'), '16');
    assert.equal(settingsBtn.children[0].getAttribute('height'), '16');

    win[UNMOUNT_HOOK_NAME]();
    assert.equal(doc.getElementById(PORTAL_ELEMENT_ID), null, 'unmount must remove portal host too');
    assert.equal(timers.pendingCount(), 0, 'unmount must clear reconcile and hover timers');
  } finally {
    globalThis.setTimeout = origSetTimeout;
    globalThis.clearTimeout = origClearTimeout;
  }
});

test('revealHostPanel locates Antigravity aux-pane-split, clicks side-panel-new-tab-button + Base UI portal item, and falls back to collapsed plugin sidebar link', async () => {
  const script = buildInjectScript({
    origin: 'antigravity',
    snapshot: { origin: 'antigravity', active_count: 0, language: 'zh-CN' },
    config: { enabled: true, idle_mode: 'icon', position: 'auto', appearance: { language: 'zh-CN' } },
  });

  // Case A: aux-pane-split -> right pane -> side-panel-new-tab-button -> [data-base-ui-portal] menuitem
  {
    const { MockNode, doc, win } = createMiniDom();
    const split = new MockNode('div');
    const mainCol = new MockNode('div');
    const sashWrap = new MockNode('div');
    const sash = new MockNode('div');
    sashWrap.appendChild(sash);
    sashWrap.contains = (n) => n === sash;
    const auxCol = new MockNode('div');
    auxCol.getBoundingClientRect = () => ({ left: 1026, top: 0, width: 774, height: 1067, right: 1800, bottom: 1067 });

    const newTabBtn = new MockNode('button');
    newTabBtn.setAttribute('data-testid', 'side-panel-new-tab-button');
    newTabBtn.setAttribute('aria-label', '新建标签页');
    newTabBtn.getBoundingClientRect = () => ({ left: 1235, top: 8, width: 24, height: 24, right: 1259, bottom: 32 });

    let menuOpened = false;
    let menuClicked = false;
    const portalItem = new MockNode('button');
    portalItem.textContent = 'CastRun';
    portalItem.getBoundingClientRect = () => ({ left: 1235, top: 36, width: 120, height: 28, right: 1355, bottom: 64 });
    portalItem.click = () => { menuClicked = true; };

    newTabBtn.click = () => { menuOpened = true; };

    auxCol.querySelector = (sel) => (sel === '[data-testid="side-panel-new-tab-button"]' ? newTabBtn : null);
    auxCol.querySelectorAll = () => [];
    split.appendChild(mainCol);
    split.appendChild(sashWrap);
    split.appendChild(auxCol);
    split.querySelector = (sel) => (sel.includes('side-panel-sash') ? sash : null);

    doc._registerSelector('[data-testid="aux-pane-split"]', split);
    doc.querySelectorAll = (sel) => {
      if (menuOpened && sel === '[data-base-ui-portal] button') return [portalItem];
      return [];
    };

    const runner = new Function('window', 'document', script);
    runner(win, doc);

    const res = await win[REVEAL_HOOK_NAME]({ openSettings: true });
    assert.deepEqual(res, { ok: true, mode: 'aux_menu' });
    assert.equal(menuOpened, true);
    assert.equal(menuClicked, true);
    win[UNMOUNT_HOOK_NAME]();
  }

  // Case B: aux pane unavailable -> falls back to collapsed (0x0) plugin-sidebar-mcp-app-item link
  {
    const { MockNode, doc, win } = createMiniDom();
    let linkClicked = false;
    const pluginLink = new MockNode('a');
    pluginLink.setAttribute('data-testid', 'plugin-sidebar-mcp-app-item');
    pluginLink.setAttribute('href', '/view/mcp-app%2Fcastrun_monitor%2Fopen_monitor');
    pluginLink.textContent = 'CastRun';
    pluginLink.getBoundingClientRect = () => ({ left: 0, top: 0, width: 0, height: 0, right: 0, bottom: 0 });
    pluginLink.click = () => { linkClicked = true; };

    doc.querySelectorAll = (sel) => {
      if (sel === '[data-testid="plugin-sidebar-mcp-app-item"]') return [pluginLink];
      return [];
    };

    const runner = new Function('window', 'document', script);
    runner(win, doc);

    const res = await win[REVEAL_HOOK_NAME]({ openSettings: true });
    assert.deepEqual(res, { ok: true, mode: 'global_nav' });
    assert.equal(linkClicked, true);
    win[UNMOUNT_HOOK_NAME]();
  }

  // Case C: empty aux pane toggled open -> shows new-tab-card-extensions (Plugins) -> plugins-submenu-mcp-app-item (CastRun)
  {
    const { MockNode, doc, win } = createMiniDom();
    let toggled = false;
    let pluginsClicked = false;
    let castRunClicked = false;

    const toggleBtn = new MockNode('button');
    toggleBtn.setAttribute('data-testid', 'toggle-aux-sidebar');
    toggleBtn.getBoundingClientRect = () => ({ left: 1764, top: 6, width: 28, height: 28, right: 1792, bottom: 34 });

    const split = new MockNode('div');
    const mainCol = new MockNode('div');
    const auxCol = new MockNode('div');
    auxCol.getBoundingClientRect = () => ({ left: 1026, top: 0, width: 774, height: 1067, right: 1800, bottom: 1067 });

    const pluginsBtn = new MockNode('button');
    pluginsBtn.setAttribute('data-testid', 'new-tab-card-extensions');
    pluginsBtn.textContent = 'Plugins';
    pluginsBtn.getBoundingClientRect = () => ({ left: 1126, top: 288, width: 576, height: 32, right: 1702, bottom: 320 });
    pluginsBtn.click = () => { pluginsClicked = true; };

    const castRunItem = new MockNode('div');
    castRunItem.setAttribute('role', 'menuitem');
    castRunItem.setAttribute('data-testid', 'plugins-submenu-mcp-app-item');
    castRunItem.textContent = 'CastRun';
    castRunItem.getBoundingClientRect = () => ({ left: 1132, top: 417, width: 188, height: 32, right: 1320, bottom: 449 });
    castRunItem.click = () => { castRunClicked = true; };

    auxCol.querySelector = (sel) => (sel.includes('new-tab-card-extensions') ? pluginsBtn : null);
    auxCol.querySelectorAll = () => [pluginsBtn];
    split.appendChild(mainCol);
    toggleBtn.click = () => {
      toggled = true;
      split.appendChild(auxCol);
    };

    doc._registerSelector('[data-testid="toggle-aux-sidebar"]', toggleBtn);
    doc._registerSelector('[data-testid="aux-pane-split"]', split);
    doc.querySelectorAll = (sel) => {
      if (pluginsClicked && sel === '[data-testid="plugins-submenu-mcp-app-item"]') return [castRunItem];
      return [];
    };

    const runner = new Function('window', 'document', script);
    runner(win, doc);

    const res = await win[REVEAL_HOOK_NAME]({ openSettings: true });
    assert.deepEqual(res, { ok: true, mode: 'aux_plugins_menu' });
    assert.equal(toggled, true);
    assert.equal(pluginsClicked, true);
    assert.equal(castRunClicked, true);
    win[UNMOUNT_HOOK_NAME]();
  }

  // Case D: aux pane has another tab -> click side-panel-new-tab-button -> new-tab-card-extensions -> plugins-submenu-mcp-app-item
  {
    const { MockNode, doc, win } = createMiniDom();
    let newTabClicked = false;
    let pluginsClicked = false;
    let castRunClicked = false;

    const split = new MockNode('div');
    const mainCol = new MockNode('div');
    const auxCol = new MockNode('div');
    auxCol.getBoundingClientRect = () => ({ left: 1026, top: 0, width: 774, height: 1067, right: 1800, bottom: 1067 });

    const newTabBtn = new MockNode('button');
    newTabBtn.setAttribute('data-testid', 'side-panel-new-tab-button');
    newTabBtn.setAttribute('aria-label', 'New Tab');
    newTabBtn.getBoundingClientRect = () => ({ left: 1235, top: 8, width: 24, height: 24, right: 1259, bottom: 32 });
    newTabBtn.click = () => { newTabClicked = true; };

    const pluginsBtn = new MockNode('button');
    pluginsBtn.setAttribute('data-testid', 'new-tab-card-extensions');
    pluginsBtn.textContent = 'Plugins';
    pluginsBtn.getBoundingClientRect = () => ({ left: 1126, top: 288, width: 576, height: 32, right: 1702, bottom: 320 });
    pluginsBtn.click = () => { pluginsClicked = true; };

    const castRunItem = new MockNode('div');
    castRunItem.setAttribute('role', 'menuitem');
    castRunItem.setAttribute('data-testid', 'plugins-submenu-mcp-app-item');
    castRunItem.textContent = 'CastRun';
    castRunItem.getBoundingClientRect = () => ({ left: 1132, top: 417, width: 188, height: 32, right: 1320, bottom: 449 });
    castRunItem.click = () => { castRunClicked = true; };

    auxCol.querySelector = (sel) => {
      if (sel === '[data-testid="new-tab-card-extensions"]') return newTabClicked ? pluginsBtn : null;
      if (sel.includes('side-panel-new-tab-button')) return newTabBtn;
      return null;
    };
    auxCol.querySelectorAll = () => (newTabClicked ? [newTabBtn, pluginsBtn] : [newTabBtn]);
    split.appendChild(mainCol);
    split.appendChild(auxCol);
    doc._registerSelector('[data-testid="aux-pane-split"]', split);
    doc.querySelectorAll = (sel) => {
      if (pluginsClicked && sel === '[data-testid="plugins-submenu-mcp-app-item"]') return [castRunItem];
      return [];
    };

    const runner = new Function('window', 'document', script);
    runner(win, doc);

    const res = await win[REVEAL_HOOK_NAME]({ openSettings: true });
    assert.deepEqual(res, { ok: true, mode: 'aux_new_tab_plugins_menu' });
    assert.equal(newTabClicked, true);
    assert.equal(pluginsClicked, true);
    assert.equal(castRunClicked, true);
    win[UNMOUNT_HOOK_NAME]();
  }

  // Case E: Antigravity Overview aux panel (aria-label="概览") with Radix/Base UI pointerdown-only "插件 >" menu trigger
  {
    const { MockNode, doc, win } = createMiniDom();
    let pointerDownTriggered = false;
    let castRunClicked = false;

    const overviewPane = new MockNode('div');
    overviewPane.setAttribute('aria-label', '概览');
    overviewPane.getBoundingClientRect = () => ({ left: 1080, top: 44, width: 320, height: 760, right: 1400, bottom: 804 });

    const pluginsBtn = new MockNode('button');
    pluginsBtn.setAttribute('aria-haspopup', 'menu');
    pluginsBtn.textContent = '插件 >';
    pluginsBtn.getBoundingClientRect = () => ({ left: 1100, top: 210, width: 280, height: 32, right: 1380, bottom: 242 });
    // Simulate Radix DropdownMenu.Trigger: ignores plain .click(), opens menu on pointerdown
    pluginsBtn.click = () => {};
    pluginsBtn.dispatchEvent = (ev) => {
      const fns = pluginsBtn.listeners.get(ev && ev.type) || [];
      for (const fn of fns) fn(ev);
      return true;
    };
    pluginsBtn.addEventListener('pointerdown', () => {
      pointerDownTriggered = true;
    });

    const castRunItem = new MockNode('div');
    castRunItem.setAttribute('role', 'menuitem');
    castRunItem.textContent = 'CastRun';
    castRunItem.getBoundingClientRect = () => ({ left: 960, top: 250, width: 140, height: 32, right: 1100, bottom: 282 });
    castRunItem.click = () => {
      castRunClicked = true;
    };

    overviewPane.querySelectorAll = (sel) => (sel.includes('aria-haspopup') ? [pluginsBtn] : []);
    doc._registerSelector('[data-testid="side-panel-new-tab-button"], [data-testid="new-tab-card-extensions"], [aria-label="Overview"], [aria-label="\\u6982\\u89c8"]', overviewPane);
    const origQuerySel = doc.querySelector.bind(doc);
    doc.querySelector = (sel) => {
      if (typeof sel === 'string' && sel.includes('[aria-label="Overview"]')) return overviewPane;
      return origQuerySel(sel);
    };
    doc.querySelectorAll = (sel) => {
      if (pointerDownTriggered && sel === '[role="menuitem"]') return [castRunItem];
      return [];
    };

    const runner = new Function('window', 'document', script);
    runner(win, doc);

    const res = await win[REVEAL_HOOK_NAME]({});
    assert.deepEqual(res, { ok: true, mode: 'aux_plugins_menu' });
    assert.equal(pointerDownTriggered, true);
    assert.equal(castRunClicked, true);
    win[UNMOUNT_HOOK_NAME]();
  }
});

test('buildInjectScript forwards Antigravity Desktop workspace hints (conversationId, projectId, projectLabel) on openPanel/openSettings RPC', () => {
  const script = buildInjectScript({
    origin: 'antigravity',
    snapshot: { origin: 'antigravity', active_count: 0, language: 'zh-CN' },
    config: { enabled: true, idle_mode: 'icon', position: 'auto', appearance: { language: 'zh-CN' } },
  });

  const { MockNode, doc, win } = createMiniDom();
  attachDefaultTitlebar(doc, MockNode);
  win.location = {
    pathname: '/c/9088f3c1-9efe-4c60-8a36-56b07241c935',
    search: '?project=13cc5cbc-b83d-4c04-a489-2e43a7756fae',
  };
  const crumb = new MockNode('a');
  crumb.setAttribute('data-testid', 'breadcrumb-segment');
  crumb.setAttribute('aria-label', 'Project: [castrun]demo-workspace');
  crumb.textContent = '[castrun]demo-workspace';
  doc._registerSelector('[data-testid="breadcrumb-segment"]', crumb);

  const rpcCalls = [];
  win[RPC_BINDING_NAME] = (raw) => rpcCalls.push(JSON.parse(raw));

  const runner = new Function('window', 'document', script);
  runner(win, doc);
  try {
    const host = doc.getElementById(ROOT_ELEMENT_ID);
    const triggerBtn = host.shadowRoot.children.find((n) => n.className.includes('cr-capsule'));
    // Double-click within 260ms triggers openPanel with workspace hints
    triggerBtn.dispatch('click');
    triggerBtn.dispatch('click');
    assert.equal(rpcCalls.length, 1);
    assert.deepEqual(rpcCalls[0], {
      action: 'openPanel',
      origin: 'antigravity',
      conversationId: '9088f3c1-9efe-4c60-8a36-56b07241c935',
      projectId: '13cc5cbc-b83d-4c04-a489-2e43a7756fae',
      projectLabel: '[castrun]demo-workspace',
    });
  } finally {
    win[UNMOUNT_HOOK_NAME]?.();
  }

  // When hostId === 'antigravity_desktop', initial mount automatically emits syncWorkspaceContext
  const desktopScript = buildInjectScript({
    origin: 'antigravity',
    hostId: 'antigravity_desktop',
    snapshot: { origin: 'antigravity', active_count: 0, language: 'zh-CN' },
    config: { enabled: true, idle_mode: 'icon', position: 'auto', appearance: { language: 'zh-CN' } },
  });
  const desktopRpc = [];
  win[RPC_BINDING_NAME] = (raw) => desktopRpc.push(JSON.parse(raw));
  new Function('window', 'document', desktopScript)(win, doc);
  try {
    assert.equal(desktopRpc[0].action, 'syncWorkspaceContext');
    assert.equal(desktopRpc[0].conversationId, '9088f3c1-9efe-4c60-8a36-56b07241c935');
    assert.equal(desktopRpc[0].projectLabel, '[castrun]demo-workspace');
  } finally {
    win[UNMOUNT_HOOK_NAME]?.();
  }
});

test('portal host keeps popover/menu on document.body outside titlebar, syncs theme, handles outside clicks, and cleans up on unmount', () => {
  const { MockNode, doc, win } = createMiniDom();
  const titlebar = new MockNode('div');
  titlebar.className = 'titlebar-right';
  doc.body.appendChild(titlebar);
  doc._registerSelector('.titlebar-right', titlebar);
  doc.body.className = 'vs';
  win.getComputedStyle = () => ({
    backgroundColor: 'rgb(255, 255, 255)',
    getPropertyValue: (name) => (name === '--vscode-titleBar-activeForeground' ? '#1f2937' : ''),
  });

  const docClickHandlers = [];
  const origAdd = doc.addEventListener;
  doc.addEventListener = (type, fn, cap) => {
    if (type === 'click') docClickHandlers.push(fn);
    return origAdd(type, fn, cap);
  };

  const script = buildInjectScript({
    origin: 'codebuddy',
    snapshot: { origin: 'codebuddy', active_count: 0, language: 'zh-CN' },
    config: { enabled: true, idle_mode: 'icon', position: 'auto', appearance: { language: 'zh-CN' } },
  });

  new Function('window', 'document', script)(win, doc);
  try {
    const host = doc.getElementById(ROOT_ELEMENT_ID);
    const portalHost = doc.getElementById(PORTAL_ELEMENT_ID);
    assert.equal(host.parentNode, titlebar, 'trigger host mounts in titlebar');
    assert.equal(portalHost.parentNode, doc.body, 'portal mounts directly under document.body');
    assert.equal(portalHost.getAttribute('data-portal'), 'true');
    assert.equal(portalHost.getAttribute('data-theme'), 'light');
    assert.equal(portalHost.style.props.get('--cr-fg'), '#1f2937');

    const triggerBtn = host.shadowRoot.children.find((n) => n.className.includes('cr-capsule'));
    const menuEl = portalHost.shadowRoot.children.find((n) => n.className.includes('cr-context-menu'));
    assert.ok(triggerBtn && menuEl);

    triggerBtn.dispatch('contextmenu', { clientX: 880, clientY: 16 });
    assert.ok(menuEl.classList.contains('is-open'));

    // Click inside portal must NOT close menu
    for (const fn of docClickHandlers) {
      fn({ composedPath: () => [menuEl, portalHost, doc.body] });
    }
    assert.ok(menuEl.classList.contains('is-open'), 'click inside portal should preserve open menu');

    // Click outside both host and portal closes menu
    for (const fn of docClickHandlers) {
      fn({ composedPath: () => [doc.body] });
    }
    assert.equal(menuEl.classList.contains('is-open'), false, 'outside click should close menu');
  } finally {
    win[UNMOUNT_HOOK_NAME]?.();
  }

  assert.equal(doc.getElementById(ROOT_ELEMENT_ID), null);
  assert.equal(doc.getElementById(PORTAL_ELEMENT_ID), null);
});

test('computeCapsuleViewModel enforces priority paused > needs_input > failed > running > idle and idle_mode visibility', () => {
  // 1. paused > needs_input > failed > running
  const pausedWins = computeCapsuleViewModel(
    {
      active_count: 1,
      failed_tasks: 2,
      has_unread_failure: true,
      pause_writes: { paused: true, reason: 'hold' },
      needs_input_count: 2,
      needs_input_tasks: [
        { run_id: 'r1', run_name: 'Run 1', task_id: 't1', question: 'Proceed?', asked_at: '2026-01-01T00:00:00Z' },
      ],
    },
    { enabled: true, language: 'zh-CN' }
  );
  assert.equal(pausedWins.tone, 'paused');
  assert.equal(pausedWins.badgeTone, 'warn');
  assert.equal(pausedWins.needsInputCount, 2);
  assert.equal(pausedWins.needsInputTasks.length, 1);

  // 2. needs_input > failed > running (and caps needsInputTasks to 3 + truncates first line)
  const longLine = 'A'.repeat(120);
  const needsInputWins = computeCapsuleViewModel(
    {
      active_count: 1,
      failed_tasks: 1,
      has_unread_failure: true,
      needs_input_count: 4,
      needs_input_tasks: [
        { run_id: 'r1', run_name: 'Run 1', task_id: 't1', question: '\n  First line question\nSecond line detail', asked_at: '2026-01-01T00:01:00Z' },
        { run_id: 'r1', run_name: 'Run 1', task_id: 't2', question: longLine, asked_at: '2026-01-01T00:02:00Z' },
        { run_id: 'r2', run_name: 'Run 2', task_id: 't3', question: 'Pick strategy?', asked_at: '2026-01-01T00:03:00Z' },
        { run_id: 'r2', run_name: 'Run 2', task_id: 't4', question: 'Fourth question', asked_at: '2026-01-01T00:04:00Z' },
      ],
    },
    { enabled: true, idle_mode: 'hidden', language: 'zh-CN' }
  );
  assert.equal(needsInputWins.tone, 'needs_input');
  assert.equal(needsInputWins.badgeTone, 'needs_input');
  assert.equal(needsInputWins.visible, true);
  assert.equal(needsInputWins.collapsed, false);
  assert.equal(needsInputWins.label, '❓4');
  assert.equal(needsInputWins.tooltip, 'CastRun · 4 待回复');
  assert.equal(needsInputWins.needsInputCount, 4);
  assert.equal(needsInputWins.needsInputTasks.length, 3);
  assert.equal(needsInputWins.needsInputTasks[0].question, 'First line question');
  assert.ok(needsInputWins.needsInputTasks[1].question.length <= 80);
  assert.ok(needsInputWins.needsInputTasks[1].question.endsWith('…'));

  // 2b. idle_mode 'alert' and 'hide' stay visible when needs_input > 0
  for (const idleMode of ['alert', 'hide', 'hidden']) {
    const vm = computeCapsuleViewModel(
      {
        active_count: 0,
        needs_input_count: 1,
        needs_input_tasks: [{ run_id: 'r1', run_name: 'R1', task_id: 't1', question: 'Confirm?' }],
      },
      { enabled: true, idle_mode: idleMode, language: 'en' }
    );
    assert.equal(vm.visible, true, `idle_mode=${idleMode} must stay visible for needs_input`);
    assert.equal(vm.tone, 'needs_input');
    assert.equal(vm.label, '❓1');
    assert.equal(vm.tooltip, 'CastRun · 1 needs you');
  }

  // 2c. Legacy snapshot fallback: derives needs_input from snapshot.runs
  const legacyVm = computeCapsuleViewModel(
    {
      active_count: 0,
      runs: [
        { run_id: 'r-legacy', run_name: 'Legacy Run', status: 'needs_input' },
        { run_id: 'r-count', run_name: 'Count Run', status: 'running', needs_input_count: 2 },
      ],
    },
    { enabled: true, idle_mode: 'hide', language: 'zh-CN' }
  );
  assert.equal(legacyVm.tone, 'needs_input');
  assert.equal(legacyVm.visible, true);
  assert.equal(legacyVm.needsInputCount, 3);
  assert.equal(legacyVm.label, '❓3');

  // 3. failed > running
  const failedWins = computeCapsuleViewModel(
    { active_count: 1, failed_tasks: 2, has_unread_failure: true },
    { enabled: true, language: 'zh-CN' }
  );
  assert.equal(failedWins.tone, 'failed');
  assert.equal(failedWins.badgeTone, 'bad');

  // 4. running > idle
  const runningWins = computeCapsuleViewModel(
    { active_count: 1 },
    { enabled: true, language: 'zh-CN' }
  );
  assert.equal(runningWins.tone, 'running');
  assert.equal(runningWins.badgeTone, 'active');

  // 5. idle
  const idleVm = computeCapsuleViewModel(
    { active_count: 0 },
    { enabled: true, language: 'zh-CN' }
  );
  assert.equal(idleVm.tone, 'idle');
  assert.equal(idleVm.badgeTone, 'none');
});

test('CAPSULE_MESSAGES and mapTaskStatusBubble support needs_input in zh-CN and en', () => {
  assert.equal(CAPSULE_MESSAGES['zh-CN'].status_needs_input, '待回复');
  assert.equal(CAPSULE_MESSAGES.en.status_needs_input, 'Needs you');
  assert.equal(CAPSULE_MESSAGES['zh-CN'].needs_input_short, '❓ {count} 待回复');
  assert.equal(CAPSULE_MESSAGES.en.needs_input_short, '❓ {count} needs you');
  assert.equal(CAPSULE_MESSAGES['zh-CN'].tooltip_needs_input, 'CastRun · {count} 待回复');
  assert.equal(CAPSULE_MESSAGES.en.tooltip_needs_input, 'CastRun · {count} needs you');
  assert.equal(CAPSULE_MESSAGES['zh-CN'].needs_input_section, '需要你拍板');
  assert.equal(CAPSULE_MESSAGES.en.needs_input_section, 'Needs you');
  assert.equal(CAPSULE_MESSAGES['zh-CN'].reply_in_panel, '去回复 ↗');
  assert.equal(CAPSULE_MESSAGES.en.reply_in_panel, 'Reply ↗');

  assert.deepEqual(mapTaskStatusBubble('needs_input', 'zh-CN'), {
    statusKey: 'needs_input',
    statusBubble: '待回复',
  });
  assert.deepEqual(mapTaskStatusBubble('needs_input', 'en'), {
    statusKey: 'needs_input',
    statusBubble: 'Needs you',
  });
});

test('collectLocalCapsuleSnapshot extracts needs_input_count and redacted needs_input_tasks without treating needs_input as failed or terminal', () => {
  const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), 'castrun-local-ni-'));
  try {
    clearLocalManifestCache();
    const runDir = path.join(tmpHome, 'runs', 'cursor', 'run-ni-1');
    fs.mkdirSync(path.join(runDir, 'tasks', 't-confirm'), { recursive: true });
    fs.mkdirSync(path.join(runDir, 'tasks', 't-live'), { recursive: true });

    const manifest = {
      run_id: 'run-ni-1',
      run_name: 'Deploy Flow',
      origin: 'cursor',
      status: 'needs_input',
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:02:00Z',
      plan: {
        tasks: [
          { id: 't-confirm', role: 'builder' },
          { id: 't-live', role: 'qa' },
        ],
      },
      routes: [
        { task_id: 't-confirm', worker: 'cursor', model: 'm1', role: 'builder' },
        { task_id: 't-live', worker: 'antigravity', model: 'm2', role: 'qa' },
      ],
      results: {
        't-confirm': {
          task_id: 't-confirm',
          status: 'needs_input',
          worker: 'cursor',
          pending_question: {
            question: 'Use token sk-abcdefghijklmnopqrstuvwxyz123456 for prod?',
            asked_at: '2026-01-01T00:01:30Z',
          },
        },
      },
    };
    fs.writeFileSync(path.join(runDir, 'manifest.json'), JSON.stringify(manifest), 'utf8');
    fs.writeFileSync(
      path.join(runDir, 'tasks', 't-live', 'status.json'),
      JSON.stringify({
        status: 'needs_input',
        worker: 'antigravity',
        pending_question: {
          question: 'Confirm migration with Bearer secret_token_1234567890?',
          asked_at: '2026-01-01T00:01:45Z',
        },
      }),
      'utf8'
    );

    const snap = collectLocalCapsuleSnapshot({
      homeDir: tmpHome,
      origin: 'cursor',
      nowMs: Date.parse('2026-01-01T00:03:00Z'),
    });

    assert.equal(snap.needs_input_count, 2);
    assert.equal(snap.needs_input_tasks.length, 2);
    assert.equal(snap.failed_tasks, 0);
    assert.equal(snap.has_unread_failure, false);

    assert.equal(snap.needs_input_tasks[0].run_id, 'run-ni-1');
    assert.equal(snap.needs_input_tasks[0].run_name, 'Deploy Flow');
    assert.equal(snap.needs_input_tasks[0].task_id, 't-confirm');
    assert.equal(snap.needs_input_tasks[0].asked_at, '2026-01-01T00:01:30Z');
    assert.equal(snap.needs_input_tasks[0].question.includes('sk-abcdefghijklmnopqrstuvwxyz123456'), false);
    assert.match(snap.needs_input_tasks[0].question, /\[REDACTED\]/);

    assert.equal(snap.needs_input_tasks[1].task_id, 't-live');
    assert.equal(snap.needs_input_tasks[1].asked_at, '2026-01-01T00:01:45Z');
    assert.equal(snap.needs_input_tasks[1].question.includes('secret_token_1234567890'), false);
    assert.match(snap.needs_input_tasks[1].question, /\[REDACTED\]/);

    // Verify needs_input is not treated as terminal in local handoff
    const handoff = buildLocalHandoff({ homeDir: tmpHome, origin: 'cursor', runId: 'run-ni-1' });
    assert.match(handoff.handoff_prompt, /Wait for completion/);
  } finally {
    clearLocalManifestCache();
    fs.rmSync(tmpHome, { recursive: true, force: true });
  }
});

test('buildInjectScript renders amber breathing dot, respects reduced_motion, avoids innerHTML, and routes Hover needs_input click to openPanel focus', () => {
  const snapshot = {
    origin: 'cursor',
    active_count: 0,
    needs_input_count: 2,
    needs_input_tasks: [
      {
        run_id: 'run-ni-focus',
        run_name: 'Refactor API',
        task_id: 't-arch',
        question: 'Choose Option A or Option B?\nMore context here',
        asked_at: '2026-01-01T00:00:00Z',
      },
      {
        run_id: 'run-ni-focus',
        run_name: 'Refactor API',
        task_id: 't-db',
        question: 'Run destructive migration?',
        asked_at: '2026-01-01T00:01:00Z',
      },
    ],
    runs: [
      { run_id: 'run-ni-focus', run_name: 'Refactor API', status: 'needs_input', completed_count: 1, task_count: 3 },
    ],
  };

  const script = buildInjectScript({
    origin: 'cursor',
    snapshot,
    config: { enabled: true, idle_mode: 'hidden', appearance: { language: 'zh-CN', reduced_motion: 'never' } },
  });

  assert.equal(script.includes('.innerHTML'), false, 'must keep zero innerHTML for Trusted Types CSP');

  const { MockNode, doc, win } = createMiniDom();
  attachDefaultTitlebar(doc, MockNode);
  doc.createElementNS = (_ns, tag) => new MockNode(tag);
  const origCreate = doc.createElement;
  doc.createElement = (tag) => {
    const node = origCreate(tag);
    Object.defineProperty(node, 'innerHTML', {
      set() {
        throw new TypeError("This document requires 'TrustedHTML' assignment.");
      },
      get() {
        return '';
      },
    });
    return node;
  };

  const origSetTimeout = globalThis.setTimeout;
  const origClearTimeout = globalThis.clearTimeout;
  const timers = createFakeTimerHarness();
  globalThis.setTimeout = timers.setTimer;
  globalThis.clearTimeout = timers.clearTimer;

  const rpcCalls = [];
  win[RPC_BINDING_NAME] = (raw) => rpcCalls.push(JSON.parse(raw));

  const collectTexts = (node) => {
    const out = [];
    if (node._textContent) out.push(node._textContent);
    for (const ch of node.children || []) out.push(...collectTexts(ch));
    return out;
  };
  const findAllByClass = (root, cls, acc = []) => {
    if (root.className && root.className.split(/\s+/).includes(cls)) acc.push(root);
    for (const ch of root.children || []) findAllByClass(ch, cls, acc);
    return acc;
  };

  try {
    new Function('window', 'document', script)(win, doc);

    const host = doc.getElementById(ROOT_ELEMENT_ID);
    const portalHost = doc.getElementById(PORTAL_ELEMENT_ID);
    const triggerBtn = findAllByClass(host.shadowRoot, 'cr-capsule')[0];
    const popoverEl = findAllByClass(portalHost.shadowRoot, 'cr-popover')[0];

    // Capsule trigger is visible even under idle_mode=hidden, with amber pulsing dot & short text
    assert.equal(host.style.display, 'inline-flex');
    assert.ok(triggerBtn.classList.contains('tone-needs-input'));
    assert.equal(triggerBtn.title, '', 'native title must be suppressed when hover card is enabled');
    assert.ok(collectTexts(triggerBtn).includes('❓2'));

    const dot = findAllByClass(triggerBtn, 'cr-dot')[0];
    assert.ok(dot, 'amber dot should exist');
    assert.ok(dot.classList.contains('tone-needs-input'));
    assert.ok(dot.classList.contains('is-pulsing'), 'dot should pulse when reduced_motion is not active');

    // Click opens Tier 2 popover with top accordion needs-input section
    triggerBtn.dispatch('click');
    assert.ok(popoverEl.classList.contains('is-open'));

    const niSection = findAllByClass(popoverEl, 'cr-needs-input-section')[0];
    assert.ok(niSection, 'needs-input summary section should render in popover');
    // Section is placed right after header (index 1 in popoverEl.children)
    assert.equal(popoverEl.children[1], niSection);
    const niTexts = collectTexts(niSection);
    assert.ok(niTexts.includes('需要你拍板'));
    assert.ok(niTexts.includes('Choose Option A or Option B?'));
    assert.ok(niTexts.includes('详情 ↗'));
    assert.ok(niTexts.includes('展开'));

    // Click '详情 ↗' button on first expanded needs-input card -> emits openPanel with runId + taskId
    const detailBtn = findAllByClass(niSection, 'cr-ni-detail-btn')[0];
    assert.ok(detailBtn, 'expanded needs-input card should have detail link button');
    detailBtn.dispatch('click');
    assert.equal(rpcCalls.length, 1);
    assert.deepEqual(rpcCalls[0], {
      action: 'openPanel',
      origin: 'cursor',
      runId: 'run-ni-focus',
      taskId: 't-arch',
    });

    // Update with reduced_motion: 'always' -> dot stops pulsing
    win[UPDATE_HOOK_NAME]({
      snapshot,
      config: { enabled: true, idle_mode: 'hidden', appearance: { language: 'en', reduced_motion: 'always' } },
    });
    const dotStatic = findAllByClass(triggerBtn, 'cr-dot')[0];
    assert.ok(dotStatic.classList.contains('tone-needs-input'));
    assert.equal(dotStatic.classList.contains('is-pulsing'), false, 'reduced_motion=always must disable pulse');
    assert.ok(collectTexts(triggerBtn).includes('❓2'));
    assert.equal(triggerBtn.title, '', 'native title stays suppressed when hover card is enabled');

    win[UNMOUNT_HOOK_NAME]();
  } finally {
    globalThis.setTimeout = origSetTimeout;
    globalThis.clearTimeout = origClearTimeout;
  }
});

test('CAPSULE_SPRITES contains all 61 frozen PNG data URIs', () => {
  assert.equal(Object.isFrozen(CAPSULE_SPRITES), true);
  const expectedKeys = [
    'scout', 'planner', 'builder', 'qa', 'chief', 'reviewer', 'gitcat',
    'scout_0', 'scout_1', 'scout_2',
    'planner_0', 'planner_1', 'planner_2',
    'builder_0', 'builder_1', 'builder_2',
    'qa_0', 'qa_1', 'qa_2',
    'chief_0', 'chief_1', 'chief_2',
    'reviewer_0', 'reviewer_1', 'reviewer_2',
    'desk_front', 'monitor_off', 'monitor_on_1', 'monitor_on_2', 'monitor_on_3',
    'coffee_machine_1', 'coffee_machine_2', 'coffee_machine_3',
    'window_day', 'window_night', 'desk_lamp_off', 'desk_lamp_on',
    'plant', 'sofa_front',
    'ergo_chair_back', 'ergo_chair_exec_back',
    'monitor_portrait_off', 'monitor_portrait_on_1', 'monitor_portrait_on_2', 'monitor_portrait_on_3',
    'macbook_silver_closed', 'macbook_silver_on_1', 'macbook_silver_on_2',
    'macbook_gray_closed', 'macbook_gray_on_1', 'macbook_gray_on_2',
    'desk_duck', 'desk_lucky_cat', 'desk_succulent', 'desk_books',
    'coffee_table', 'coffee_cup', 'cat_tree',
    'whiteboard', 'clock', 'small_painting',
  ];
  assert.deepEqual(Object.keys(CAPSULE_SPRITES), expectedKeys);
  for (const key of expectedKeys) {
    assert.equal(typeof CAPSULE_SPRITES[key], 'string');
    assert.ok(CAPSULE_SPRITES[key].startsWith('data:image/png;base64,'), `${key} must be PNG data URI`);
    assert.ok(CAPSULE_SPRITES[key].length > 100, `${key} payload should be non-trivial`);
  }
});

test('normalizeRoleKey maps builtin role keys, zh/en aliases, and defaults to builder', () => {
  assert.equal(normalizeRoleKey('scout'), 'scout');
  assert.equal(normalizeRoleKey('代码摸底员'), 'scout');
  assert.equal(normalizeRoleKey('Codebase Scout'), 'scout');
  assert.equal(normalizeRoleKey('planner'), 'planner');
  assert.equal(normalizeRoleKey('技术架构师'), 'planner');
  assert.equal(normalizeRoleKey('Architect'), 'planner');
  assert.equal(normalizeRoleKey('builder'), 'builder');
  assert.equal(normalizeRoleKey('一线搬砖侠'), 'builder');
  assert.equal(normalizeRoleKey('qa'), 'qa');
  assert.equal(normalizeRoleKey('找茬测开'), 'qa');
  assert.equal(normalizeRoleKey('QA Engineer'), 'qa');
  assert.equal(normalizeRoleKey('chief'), 'chief');
  assert.equal(normalizeRoleKey('救火大队长'), 'chief');
  assert.equal(normalizeRoleKey('reviewer'), 'reviewer');
  assert.equal(normalizeRoleKey('终审主程'), 'reviewer');
  assert.equal(normalizeRoleKey('Code Reviewer'), 'reviewer');
  assert.equal(normalizeRoleKey('unknown-role'), 'builder');
  assert.equal(normalizeRoleKey(''), 'builder');
  assert.equal(normalizeRoleKey(null), 'builder');
});

test('computeFailureSignature returns empty string when healthy and deterministic signature on failures', () => {
  assert.equal(computeFailureSignature({ active_count: 0, runs: [] }), '');
  assert.equal(
    computeFailureSignature({
      active_count: 1,
      runs: [{ run_id: 'r1', status: 'running', failed_count: 0, updated_at: '2026-12-28T00:00:00Z' }],
    }),
    ''
  );

  const sigA = computeFailureSignature({
    failed_tasks: 2,
    runs: [
      { run_id: 'r2', status: 'failed', failed_count: 1, updated_at: '2026-12-28T00:02:00Z' },
      { run_id: 'r1', status: 'verify_failed', failed_count: 1, updated_at: '2026-12-28T00:01:00Z' },
    ],
  });
  const sigB = computeFailureSignature({
    failed_tasks: 2,
    runs: [
      { run_id: 'r1', status: 'verify_failed', failed_count: 1, updated_at: '2026-12-28T00:01:00Z' },
      { run_id: 'r2', status: 'failed', failed_count: 1, updated_at: '2026-12-28T00:02:00Z' },
    ],
  });
  assert.ok(sigA.length > 0);
  assert.equal(sigA, sigB, 'signature must be deterministic regardless of run order');

  const sigChanged = computeFailureSignature({
    failed_tasks: 3,
    runs: [
      { run_id: 'r1', status: 'verify_failed', failed_count: 2, updated_at: '2026-12-28T00:03:00Z' },
      { run_id: 'r2', status: 'failed', failed_count: 1, updated_at: '2026-12-28T00:02:00Z' },
    ],
  });
  assert.notEqual(sigA, sigChanged);
});

test('computeCapsuleViewModel v2 supports compact running progress, needs_input co-display, 20s doneLatch, failure ack, idle-silent hoverBubble, and current workspace pinning', () => {
  // 1. Running state: compact progress + elapsed (omits verbose "N 运行中" when default slots apply) & progressRatio
  const runningVm = computeCapsuleViewModel(
    {
      active_count: 2,
      completed_tasks: 2,
      total_tasks: 4,
      elapsed_seconds: 85,
      mini_office_agents: [
        { key: 'r1:t1', run_id: 'r1', task_id: 't1', role: '架构师', worker: 'cursor', status: 'running', latest_title: 'Designing API' },
        { key: 'r1:t2', run_id: 'r1', task_id: 't2', role: 'qa', worker: 'antigravity', status: 'completed', latest_title: 'Tests green' },
        { key: 'r1:t3', run_id: 'r1', task_id: 't3', role: 'builder', worker: 'codebuddy', status: 'needs_input', latest_title: 'Waiting choice' },
      ],
    },
    { enabled: true, language: 'zh-CN' }
  );
  assert.equal(runningVm.label, '2/4 · 1m25s');
  assert.equal(runningVm.progressRatio, 0.5);
  assert.equal(runningVm.justCompleted, false);
  assert.ok(runningVm.hoverBubble);
  assert.equal(runningVm.hoverBubble.visible, true);
  assert.equal(runningVm.hoverBubble.tone, 'running');
  assert.equal(runningVm.hoverBubble.badge, '⌨');
  assert.equal(runningVm.hoverBubble.text, 'Designing API');

  // miniAgents include normalized role, badge, statusKey ('completed', 'needs_input')
  assert.equal(runningVm.miniAgents[0].role, 'planner');
  assert.equal(runningVm.miniAgents[0].badge, '⌨');
  assert.equal(runningVm.miniAgents[1].role, 'qa');
  assert.equal(runningVm.miniAgents[1].statusKey, 'completed');
  assert.equal(runningVm.miniAgents[1].badge, '✓');
  assert.equal(runningVm.miniAgents[2].role, 'builder');
  assert.equal(runningVm.miniAgents[2].statusKey, 'needs_input');
  assert.equal(runningVm.miniAgents[2].badge, '❓');

  // Running with totalTasks=0 -> indeterminate 0.12 progressRatio
  const indetVm = computeCapsuleViewModel(
    { active_count: 1, completed_tasks: 0, total_tasks: 0, elapsed_seconds: 10 },
    { enabled: true, language: 'en' }
  );
  assert.equal(indetVm.progressRatio, 0.12);

  // 2. needs_input co-display with progress & rich Tier 2 fields
  const niVm = computeCapsuleViewModel(
    {
      active_count: 1,
      completed_tasks: 2,
      total_tasks: 5,
      needs_input_count: 2,
      needs_input_tasks: [
        {
          run_id: 'r-ni',
          run_name: 'Auth Flow',
          task_id: 't-1',
          role: '技术架构师',
          role_label: '技术架构师',
          worker: 'cursor',
          question: 'Use JWT or Session?',
          context: 'Comparing stateless vs stateful auth',
          options: [
            { id: 'jwt', label: 'JWT', recommended: true },
            { id: 'sess', label: 'Session', recommended: false },
          ],
          allow_free_text: true,
          asked_at: '2026-12-28T10:00:00Z',
        },
      ],
    },
    { enabled: true, language: 'zh-CN' }
  );
  assert.equal(niVm.state, 'needs_input');
  assert.equal(niVm.label, '❓2 · 2/5');
  assert.equal(niVm.progressRatio, 0.4);
  assert.equal(niVm.needsInputTasks[0].key, 'r-ni:t-1');
  assert.equal(niVm.needsInputTasks[0].role, 'planner');
  assert.equal(niVm.needsInputTasks[0].role_label, '技术架构师');
  assert.equal(niVm.needsInputTasks[0].worker, 'cursor');
  assert.equal(niVm.needsInputTasks[0].context, 'Comparing stateless vs stateful auth');
  assert.equal(niVm.needsInputTasks[0].options.length, 2);
  assert.equal(niVm.needsInputTasks[0].options[0].recommended, true);
  assert.equal(niVm.needsInputTasks[0].allow_free_text, true);
  assert.ok(niVm.hoverBubble && niVm.hoverBubble.visible);
  assert.equal(niVm.hoverBubble.tone, 'needs_input');
  assert.equal(niVm.hoverBubble.badge, '❓');

  // needs_input with totalTasks=0 -> no progress suffix & null progressRatio
  const niNoTotalVm = computeCapsuleViewModel(
    { active_count: 0, needs_input_count: 1, needs_input_tasks: [{ run_id: 'r1', task_id: 't1', question: 'Confirm?' }] },
    { enabled: true, language: 'en' }
  );
  assert.equal(niNoTotalVm.label, '❓1');
  assert.equal(niNoTotalVm.progressRatio, null);

  // 3. 20s just_completed doneLatch
  const doneLatch = {
    runId: 'r-done',
    runName: 'Release v2',
    completedCount: 4,
    totalCount: 4,
    expiresAtMs: 120000,
  };
  const justDoneVm = computeCapsuleViewModel(
    { active_count: 0, runs: [{ run_id: 'r-done', run_name: 'Release v2', status: 'completed' }] },
    { enabled: true, idle_mode: 'icon', language: 'zh-CN' },
    { nowMs: 110000, doneLatch }
  );
  assert.equal(justDoneVm.state, 'just_completed');
  assert.equal(justDoneVm.tone, 'ok');
  assert.equal(justDoneVm.justCompleted, true);
  assert.equal(justDoneVm.label, '✓ 4/4');
  assert.equal(justDoneVm.progressRatio, 1);
  assert.equal(justDoneVm.visible, true);
  assert.ok(justDoneVm.hoverBubble && justDoneVm.hoverBubble.visible);
  assert.equal(justDoneVm.hoverBubble.tone, 'ok');
  assert.match(justDoneVm.hoverBubble.text, /Release v2/);

  // After 20s expires -> falls back to pure idle with structured idle hoverBubble
  const expiredVm = computeCapsuleViewModel(
    { active_count: 0, runs: [{ run_id: 'r-done', run_name: 'Release v2', status: 'completed', completed_count: 4, task_count: 4, elapsed_seconds: 42 }] },
    { enabled: true, idle_mode: 'icon', language: 'zh-CN' },
    { nowMs: 120000, doneLatch }
  );
  assert.equal(expiredVm.state, 'idle');
  assert.equal(expiredVm.justCompleted, false);
  assert.ok(expiredVm.hoverBubble && expiredVm.hoverBubble.visible);
  assert.equal(expiredVm.hoverBubble.mode, 'idle');
  assert.equal(expiredVm.hoverBubble.title, 'CastRun · 空闲');
  assert.equal(expiredVm.hoverBubble.recentRuns.length, 1);
  assert.equal(expiredVm.hoverBubble.recentRuns[0].runName, 'Release v2');

  // 4. Unread failure signature acknowledgement clears red dot
  const failSnap = {
    active_count: 0,
    has_unread_failure: true,
    failed_tasks: 1,
    runs: [{ run_id: 'r-fail', status: 'failed', failed_count: 1, updated_at: '2026-12-28T11:00:00Z' }],
  };
  const unackedVm = computeCapsuleViewModel(failSnap, { enabled: true, idle_mode: 'icon', language: 'zh-CN' });
  assert.equal(unackedVm.hasUnreadFailure, true);
  assert.equal(unackedVm.badgeTone, 'bad');
  assert.ok(unackedVm.failureSignature.length > 0);
  assert.ok(unackedVm.hoverBubble && unackedVm.hoverBubble.visible);
  assert.equal(unackedVm.hoverBubble.mode, 'alert');

  const ackedVm = computeCapsuleViewModel(
    failSnap,
    { enabled: true, idle_mode: 'icon', language: 'zh-CN' },
    { acknowledgedFailureSig: unackedVm.failureSignature }
  );
  assert.equal(ackedVm.hasUnreadFailure, false);
  assert.equal(ackedVm.state, 'idle');
  assert.equal(ackedVm.badgeTone, 'none');
  assert.ok(ackedVm.hoverBubble && ackedVm.hoverBubble.visible);
  assert.equal(ackedVm.hoverBubble.mode, 'idle');

  // 5. Current workspace pinning sorts matching project runs to top while preserving active-first & recency
  const pinnedVm = computeCapsuleViewModel(
    {
      active_count: 1,
      runs: [
        { run_id: 'other-active', run_name: 'Other Active', status: 'running', project_path: '/Users/demo/other', project_key: 'other', project_label: 'other' },
        { run_id: 'other-done', run_name: 'Other Done', status: 'completed', project_path: '/Users/demo/other', project_key: 'other', project_label: 'other' },
        { run_id: 'cur-done', run_name: 'Current Done', status: 'completed', project_path: '/Users/demo/sample-app', project_key: 'sample-app', project_label: 'sample-app' },
        { run_id: 'cur-active', run_name: 'Current Active', status: 'running', project_path: '/Users/demo/sample-app', project_key: 'sample-app', project_label: 'sample-app' },
      ],
    },
    { enabled: true, hover: { recent_runs_limit: 4 }, language: 'zh-CN' },
    { workspaceHint: { workspace: '/Users/demo/sample-app/', projectLabel: 'sample-app' } }
  );
  assert.deepEqual(
    pinnedVm.runs.map((r) => r.runId),
    ['cur-active', 'cur-done', 'other-active', 'other-done']
  );
  assert.equal(pinnedVm.runs[0].isCurrentWorkspace, true);
  assert.equal(pinnedVm.runs[1].isCurrentWorkspace, true);
  assert.equal(pinnedVm.runs[2].isCurrentWorkspace, false);
});

test('createCapsuleInteractionController manages 3-tier hover/click, drafts, accordion, and 4s kill lock', () => {
  const timers = createFakeTimerHarness();
  let ackCount = 0;
  const confirmedKills = [];
  const ctrl = createCapsuleInteractionController({
    setTimer: timers.setTimer,
    clearTimer: timers.clearTimer,
    onAcknowledge: () => { ackCount += 1; },
    onConfirmKill: (runId) => { confirmedKills.push(runId); },
  });

  // 1. Tier 1 hover enter (220ms) and leave (160ms)
  ctrl.onTriggerMouseEnter();
  timers.advanceBy(219);
  assert.equal(ctrl.getState().tier1Open, false);
  timers.advanceBy(1);
  assert.equal(ctrl.getState().tier1Open, true);

  ctrl.onTriggerMouseLeave();
  timers.advanceBy(159);
  assert.equal(ctrl.getState().tier1Open, true);
  timers.advanceBy(1);
  assert.equal(ctrl.getState().tier1Open, false);

  // 2. Click opens Tier 2, forces Tier 1 closed, triggers onAcknowledge
  ctrl.onTriggerMouseEnter();
  timers.advanceBy(220);
  assert.equal(ctrl.getState().tier1Open, true);

  ctrl.onTriggerClick();
  assert.equal(ctrl.getState().tier2Open, true);
  assert.equal(ctrl.getState().tier1Open, false);
  assert.equal(ackCount, 1);

  // Hovering while Tier 2 is open does not open Tier 1
  ctrl.onTriggerMouseEnter();
  timers.advanceBy(300);
  assert.equal(ctrl.getState().tier1Open, false);

  // 3. Accordion question management & draft persistence across accidental close
  ctrl.reconcileQuestions(['r1:t1', 'r1:t2']);
  assert.equal(ctrl.getState().expandedQuestionKey, 'r1:t1');
  ctrl.setExpandedQuestion('r1:t2');
  assert.equal(ctrl.getState().expandedQuestionKey, 'r1:t2');
  ctrl.reconcileQuestions(['r1:t2', 'r1:t3']);
  assert.equal(ctrl.getState().expandedQuestionKey, 'r1:t2');
  ctrl.reconcileQuestions(['r1:t3']);
  assert.equal(ctrl.getState().expandedQuestionKey, 'r1:t3');

  ctrl.setDraft('r1:t3', 'Use option A with rollback');
  assert.equal(ctrl.getDraft('r1:t3'), 'Use option A with rollback');

  // Outside click closes Tier 2 but preserves drafts
  ctrl.onOutsideClick();
  assert.equal(ctrl.getState().tier2Open, false);
  assert.equal(ctrl.getDraft('r1:t3'), 'Use option A with rollback');

  // Reopen Tier 2, draft still there; clearDraft removes it
  ctrl.onTriggerClick();
  assert.equal(ctrl.getState().tier2Open, true);
  assert.equal(ackCount, 2);
  assert.equal(ctrl.getDraft('r1:t3'), 'Use option A with rollback');
  ctrl.clearDraft('r1:t3');
  assert.equal(ctrl.getDraft('r1:t3'), '');

  // 4. 4s kill lock blocks outside click, Esc disarms first then closes on second Esc
  ctrl.armKill('run-danger');
  assert.equal(ctrl.getState().confirmLocked, true);
  assert.equal(ctrl.getState().armedKillRunId, 'run-danger');

  ctrl.onOutsideClick();
  assert.equal(ctrl.getState().tier2Open, true, 'outside click must not close while confirmLocked');

  ctrl.onEscape();
  assert.equal(ctrl.getState().confirmLocked, false, 'first Escape disarms kill lock');
  assert.equal(ctrl.getState().tier2Open, true, 'first Escape keeps Tier 2 open');

  ctrl.onEscape();
  assert.equal(ctrl.getState().tier2Open, false, 'second Escape closes Tier 2');

  // 5. Auto-unlock at 4000ms and confirmKill
  ctrl.onTriggerClick();
  ctrl.armKill('run-auto-expire');
  timers.advanceBy(3999);
  assert.equal(ctrl.getState().confirmLocked, true);
  timers.advanceBy(1);
  assert.equal(ctrl.getState().confirmLocked, false);
  assert.equal(ctrl.getState().armedKillRunId, null);

  ctrl.armKill('run-confirm');
  assert.equal(ctrl.confirmKill('wrong-id'), false);
  assert.equal(ctrl.confirmKill('run-confirm'), true);
  assert.deepEqual(confirmedKills, ['run-confirm']);
  assert.equal(ctrl.getState().confirmLocked, false);

  ctrl.destroy();
  assert.equal(timers.pendingCount(), 0);
});

test('Topbar Capsule v2 Tier 0: 2px micro-progress bar, 20s doneLatch transition, and failure badge acknowledgement', () => {
  const script = buildInjectScript({
    origin: 'cursor',
    snapshot: {
      origin: 'cursor',
      active_count: 1,
      completed_tasks: 2,
      total_tasks: 4,
      elapsed_seconds: 30,
      runs: [
        {
          run_id: 'run-v2-prog',
          run_name: 'Build Feature',
          status: 'running',
          completed_count: 2,
          task_count: 4,
          elapsed_seconds: 30,
        },
      ],
    },
    config: { enabled: true, idle_mode: 'icon', appearance: { language: 'zh-CN' } },
  });

  const { MockNode, doc, win } = createMiniDom();
  attachDefaultTitlebar(doc, MockNode);
  doc.createElementNS = (_ns, tag) => new MockNode(tag);
  const origSetTimeout = globalThis.setTimeout;
  const origClearTimeout = globalThis.clearTimeout;
  const origDateNow = Date.now;
  let fakeNow = 100000;
  const timers = createFakeTimerHarness();
  globalThis.setTimeout = (fn, ms) => timers.setTimer(fn, ms);
  globalThis.clearTimeout = timers.clearTimer;
  Date.now = () => fakeNow;
  const advance = (ms) => {
    fakeNow += ms;
    timers.advanceBy(ms);
  };

  const findAllByClass = (root, cls, acc = []) => {
    if (root.className && root.className.split(/\s+/).includes(cls)) acc.push(root);
    for (const ch of root.children || []) findAllByClass(ch, cls, acc);
    return acc;
  };
  const collectTexts = (node) => {
    const out = [];
    if (node._textContent) out.push(node._textContent);
    for (const ch of node.children || []) out.push(...collectTexts(ch));
    return out;
  };

  try {
    new Function('window', 'document', script)(win, doc);

    const host = doc.getElementById(ROOT_ELEMENT_ID);
    const triggerBtn = findAllByClass(host.shadowRoot, 'cr-capsule')[0];

    // Running state shows 2px bottom progress track & 50% fill
    let fill = findAllByClass(triggerBtn, 'cr-progress-fill')[0];
    assert.ok(fill, 'running pill should render .cr-progress-fill');
    assert.equal(fill.style.width, '50%');

    // Transition from active -> all completed starts 20s doneLatch (✓ 4/4, 100% emerald bar)
    win[UPDATE_HOOK_NAME]({
      snapshot: {
        origin: 'cursor',
        active_count: 0,
        completed_tasks: 4,
        total_tasks: 4,
        runs: [
          {
            run_id: 'run-v2-prog',
            run_name: 'Build Feature',
            status: 'completed',
            completed_count: 4,
            task_count: 4,
            elapsed_seconds: 50,
          },
        ],
      },
      config: { enabled: true, idle_mode: 'icon', appearance: { language: 'zh-CN' } },
    });

    assert.ok(triggerBtn.classList.contains('tone-ok'), 'just_completed should apply tone-ok');
    assert.ok(collectTexts(triggerBtn).includes('✓ 4/4'));
    fill = findAllByClass(triggerBtn, 'cr-progress-fill')[0];
    assert.ok(fill);
    assert.equal(fill.style.width, '100%');

    // After 20s, doneLatch expires and pill collapses to pure idle icon
    advance(20000);
    assert.ok(triggerBtn.classList.contains('is-icon'));
    assert.equal(findAllByClass(triggerBtn, 'cr-progress-fill').length, 0);

    // Unread failure shows red badge; opening Tier 2 acknowledges failureSignature and clears red dot
    win[UPDATE_HOOK_NAME]({
      snapshot: {
        origin: 'cursor',
        active_count: 0,
        failed_tasks: 1,
        has_unread_failure: true,
        runs: [
          {
            run_id: 'run-fail-1',
            run_name: 'Broken Build',
            status: 'failed',
            failed_count: 1,
            updated_at: '2026-12-28T12:00:00Z',
          },
        ],
      },
      config: { enabled: true, idle_mode: 'icon', appearance: { language: 'zh-CN' } },
    });
    assert.ok(triggerBtn.classList.contains('tone-bad'));
    assert.equal(findAllByClass(triggerBtn, 'cr-badge').length, 1);

    // Click to open Tier 2 -> immediately acknowledges failure signature
    triggerBtn.dispatch('click');
    assert.equal(triggerBtn.classList.contains('tone-bad'), false);
    assert.equal(findAllByClass(triggerBtn, 'cr-badge').length, 0);

    win[UNMOUNT_HOOK_NAME]();
  } finally {
    globalThis.setTimeout = origSetTimeout;
    globalThis.clearTimeout = origClearTimeout;
    Date.now = origDateNow;
  }
});

test('Topbar Capsule v2 Tier 1: hover summary card shows on idle and active after 220ms, and hides when Tier 2 opens', () => {
  const script = buildInjectScript({
    origin: 'cursor',
    snapshot: { origin: 'cursor', active_count: 0, runs: [] },
    config: { enabled: true, idle_mode: 'icon', appearance: { language: 'zh-CN' } },
  });

  const { MockNode, doc, win } = createMiniDom();
  attachDefaultTitlebar(doc, MockNode);
  doc.createElementNS = (_ns, tag) => new MockNode(tag);
  const origSetTimeout = globalThis.setTimeout;
  const origClearTimeout = globalThis.clearTimeout;
  const timers = createFakeTimerHarness();
  globalThis.setTimeout = timers.setTimer;
  globalThis.clearTimeout = timers.clearTimer;

  const findByClass = (root, cls) => {
    if (root.className && root.className.split(/\s+/).includes(cls)) return root;
    for (const ch of root.children || []) {
      const hit = findByClass(ch, cls);
      if (hit) return hit;
    }
    return null;
  };
  const collectTexts = (node) => {
    const out = [];
    if (node._textContent) out.push(node._textContent);
    for (const ch of node.children || []) out.push(...collectTexts(ch));
    return out;
  };

  try {
    new Function('window', 'document', script)(win, doc);

    const host = doc.getElementById(ROOT_ELEMENT_ID);
    const portalHost = doc.getElementById(PORTAL_ELEMENT_ID);
    const triggerBtn = findByClass(host.shadowRoot, 'cr-capsule');
    const hoverBubble = findByClass(portalHost.shadowRoot, 'cr-hover-bubble');
    const popoverEl = findByClass(portalHost.shadowRoot, 'cr-popover');
    assert.ok(hoverBubble, 'portal should contain .cr-hover-bubble element');

    // Pure idle: hovering 220ms opens structured idle summary card with empty-runs state
    triggerBtn.dispatch('mouseenter');
    timers.advanceBy(219);
    assert.equal(hoverBubble.classList.contains('is-open'), false);
    timers.advanceBy(1);
    assert.equal(hoverBubble.classList.contains('is-open'), true, 'idle state should show Tier 1 summary card');
    assert.equal(hoverBubble.getAttribute('data-mode'), 'idle');
    const idleText = collectTexts(hoverBubble).join(' ');
    assert.ok(idleText.includes('CastRun · 空闲'));
    assert.ok(idleText.includes('暂无最近运行记录'));
    triggerBtn.dispatch('mouseleave');
    timers.advanceBy(200);
    assert.equal(hoverBubble.classList.contains('is-open'), false);

    // Active run: hovering 220ms opens 3-section Tier 1 summary card
    win[UPDATE_HOOK_NAME]({
      snapshot: {
        origin: 'cursor',
        active_count: 1,
        completed_tasks: 1,
        total_tasks: 3,
        elapsed_seconds: 20,
        mini_office_agents: [
          { key: 'r1:t1', run_id: 'r1', task_id: 't1', role: 'builder', worker: 'cursor', status: 'running', latest_title: 'Implementing Tier 1 bubble' },
        ],
        runs: [{ run_id: 'r1', run_name: 'Overlay v2', status: 'running', completed_count: 1, task_count: 3 }],
      },
      config: { enabled: true, idle_mode: 'icon', appearance: { language: 'zh-CN' } },
    });

    triggerBtn.dispatch('mouseenter');
    timers.advanceBy(219);
    assert.equal(hoverBubble.classList.contains('is-open'), false);
    timers.advanceBy(1);
    assert.equal(hoverBubble.classList.contains('is-open'), true);
    assert.equal(hoverBubble.getAttribute('data-mode'), 'active');
    const activeText = collectTexts(hoverBubble).join(' ');
    assert.ok(activeText.includes('Overlay v2'));
    assert.ok(activeText.includes('Implementing Tier 1 bubble'));

    // Clicking trigger opens Tier 2 and immediately hides Tier 1 summary card
    triggerBtn.dispatch('click');
    assert.equal(popoverEl.classList.contains('is-open'), true);
    assert.equal(hoverBubble.classList.contains('is-open'), false);

    win[UNMOUNT_HOOK_NAME]();
  } finally {
    globalThis.setTimeout = origSetTimeout;
    globalThis.clearTimeout = origClearTimeout;
  }
});

test('Topbar Capsule v2 Tier 2: click stability, accordion inline reply, draft persistence, replyTask RPC & __castrunOverlayReplyResult', () => {
  const snapshot = {
    origin: 'cursor',
    active_count: 1,
    completed_tasks: 1,
    total_tasks: 3,
    needs_input_count: 2,
    needs_input_tasks: [
      {
        run_id: 'run-q',
        run_name: 'Auth Refactor',
        task_id: 't-auth',
        role: 'planner',
        role_label: '技术架构师',
        worker: 'cursor',
        question: 'Choose token storage strategy?',
        context: 'Cookie vs LocalStorage tradeoff',
        options: [
          { id: 'opt_cookie', label: 'HttpOnly Cookie', recommended: true },
          { id: 'opt_ls', label: 'LocalStorage', recommended: false },
        ],
        allow_free_text: true,
        asked_at: '2026-12-28T10:00:00Z',
      },
      {
        run_id: 'run-q',
        run_name: 'Auth Refactor',
        task_id: 't-migrate',
        role: 'builder',
        role_label: '一线搬砖侠',
        worker: 'codebuddy',
        question: 'Apply DB index now?',
        options: [],
        allow_free_text: true,
        asked_at: '2026-12-28T10:01:00Z',
      },
    ],
    runs: [
      { run_id: 'run-q', run_name: 'Auth Refactor', status: 'needs_input', completed_count: 1, task_count: 3 },
    ],
  };

  const script = buildInjectScript({
    origin: 'cursor',
    snapshot,
    config: { enabled: true, appearance: { language: 'zh-CN' } },
  });

  const { MockNode, doc, win } = createMiniDom();
  attachDefaultTitlebar(doc, MockNode);
  doc.createElementNS = (_ns, tag) => new MockNode(tag);
  const docHandlers = { click: [], keydown: [] };
  const origAdd = doc.addEventListener;
  doc.addEventListener = (type, fn, cap) => {
    if (docHandlers[type]) docHandlers[type].push(fn);
    return origAdd(type, fn, cap);
  };

  const rpcCalls = [];
  win[RPC_BINDING_NAME] = (raw) => rpcCalls.push(JSON.parse(raw));

  const findAllByClass = (root, cls, acc = []) => {
    if (root.className && root.className.split(/\s+/).includes(cls)) acc.push(root);
    for (const ch of root.children || []) findAllByClass(ch, cls, acc);
    return acc;
  };
  const collectTexts = (node) => {
    const out = [];
    if (node._textContent) out.push(node._textContent);
    for (const ch of node.children || []) out.push(...collectTexts(ch));
    return out;
  };

  try {
    new Function('window', 'document', script)(win, doc);

    const host = doc.getElementById(ROOT_ELEMENT_ID);
    const portalHost = doc.getElementById(PORTAL_ELEMENT_ID);
    const triggerBtn = findAllByClass(host.shadowRoot, 'cr-capsule')[0];
    const popoverEl = findAllByClass(portalHost.shadowRoot, 'cr-popover')[0];

    // Open Tier 2 via click; mouseleave must NEVER close Tier 2
    triggerBtn.dispatch('click');
    assert.equal(popoverEl.classList.contains('is-open'), true);
    popoverEl.dispatch('mouseleave');
    triggerBtn.dispatch('mouseleave');
    assert.equal(popoverEl.classList.contains('is-open'), true, 'Tier 2 must stay open on mouseleave');

    // First question is expanded by default, second is collapsed
    assert.equal(findAllByClass(popoverEl, 'cr-ni-card').length, 1);
    assert.equal(findAllByClass(popoverEl, 'cr-ni-collapsed').length, 1);
    const optBtns = findAllByClass(popoverEl, 'cr-ni-opt-btn');
    assert.equal(optBtns.length, 2);
    assert.ok(optBtns[0].classList.contains('is-recommended'));

    // Type draft into free-text input, close via Escape, reopen, and verify draft persists
    let inputEl = findAllByClass(popoverEl, 'cr-ni-input')[0];
    assert.ok(inputEl);
    inputEl.value = 'Use HttpOnly Cookie with SameSite=Lax';
    inputEl.dispatch('input');

    for (const fn of docHandlers.keydown) fn({ key: 'Escape' });
    assert.equal(popoverEl.classList.contains('is-open'), false, 'Escape should close Tier 2');

    // Reopen after snapshot polling update -> draft must survive!
    win[UPDATE_HOOK_NAME]({
      snapshot: { ...snapshot, elapsed_seconds: 99 },
      config: { enabled: true, appearance: { language: 'zh-CN' } },
    });
    triggerBtn.dispatch('click');
    assert.equal(popoverEl.classList.contains('is-open'), true);
    inputEl = findAllByClass(popoverEl, 'cr-ni-input')[0];
    assert.equal(inputEl.value, 'Use HttpOnly Cookie with SameSite=Lax');

    // Submit via Enter key -> emits replyTask RPC with requestId & disables input
    inputEl.dispatch('keydown', { key: 'Enter', shiftKey: false });
    assert.equal(rpcCalls.length, 1);
    assert.equal(rpcCalls[0].action, 'replyTask');
    assert.equal(rpcCalls[0].runId, 'run-q');
    assert.equal(rpcCalls[0].taskId, 't-auth');
    assert.equal(rpcCalls[0].answer, 'Use HttpOnly Cookie with SameSite=Lax');
    assert.ok(rpcCalls[0].requestId, 'replyTask RPC must include requestId');

    // Failed reply result keeps draft and displays inline error
    win[REPLY_RESULT_HOOK_NAME]({
      requestId: rpcCalls[0].requestId,
      ok: false,
      runId: 'run-q',
      taskId: 't-auth',
      error: 'task already answered',
    });
    inputEl = findAllByClass(popoverEl, 'cr-ni-input')[0];
    assert.equal(inputEl.value, 'Use HttpOnly Cookie with SameSite=Lax', 'failed reply must preserve draft');
    assert.ok(collectTexts(popoverEl).join(' ').includes('task already answered'));

    // Click recommended option -> emits replyTask with optionId and empty answer, then ok:true clears draft
    const recBtn = findAllByClass(popoverEl, 'is-recommended')[0];
    recBtn.dispatch('click');
    assert.equal(rpcCalls.length, 2);
    assert.equal(rpcCalls[1].action, 'replyTask');
    assert.equal(rpcCalls[1].optionId, 'opt_cookie');
    assert.equal(rpcCalls[1].answer, '');

    win[REPLY_RESULT_HOOK_NAME]({
      requestId: rpcCalls[1].requestId,
      ok: true,
      runId: 'run-q',
      taskId: 't-auth',
      error: null,
    });
    inputEl = findAllByClass(popoverEl, 'cr-ni-input')[0];
    assert.equal(inputEl.value, '', 'successful reply must clear draft');
    assert.ok(collectTexts(popoverEl).join(' ').includes('已发送回复'));

    // Expand second collapsed question
    const collapsedRow = findAllByClass(popoverEl, 'cr-ni-collapsed')[0];
    collapsedRow.dispatch('click');
    assert.ok(collectTexts(popoverEl).join(' ').includes('Apply DB index now?'));

    win[UNMOUNT_HOOK_NAME]();
  } finally {
    // cleanup
  }
});

test('Topbar Capsule v2 Stage & Deduplicated Run List: 368x112 canvas mini-office, footer overflow badges, desk_prop & hotspots, run hover link, stop on close, Diff/Handoff/Kill-lock', () => {
  const script = buildInjectScript({
    origin: 'cursor',
    snapshot: {
      origin: 'cursor',
      active_count: 4,
      running_tasks: 4,
      queued_tasks: 3,
      completed_tasks: 2,
      total_tasks: 9,
      elapsed_seconds: 65,
      mini_office_agents: [
        {
          key: 'r-cur:t-1',
          run_id: 'r-cur',
          task_id: 't-1',
          role: 'scout',
          worker: 'antigravity',
          status: 'running',
          latest_title: 'Scanning overlay modules',
        },
        {
          key: 'r-cur:t-2',
          run_id: 'r-cur',
          task_id: 't-2',
          role: 'builder',
          worker: 'cursor',
          status: 'running',
          latest_title: 'Updating stage renderer',
        },
        {
          key: 'r-cur:t-3',
          run_id: 'r-cur',
          task_id: 't-3',
          role: 'qa',
          worker: 'codebuddy',
          status: 'running',
          latest_title: 'Running smoke checks',
        },
        {
          key: 'r-cur:t-4',
          run_id: 'r-cur',
          task_id: 't-4',
          role: 'chief',
          worker: 'gemini-cli',
          status: 'running',
          latest_title: 'Checking overflow queue',
        },
        {
          key: 'r-cur:t-q1',
          run_id: 'r-cur',
          task_id: 't-q1',
          role: 'builder',
          worker: 'cursor',
          status: 'queued',
          latest_title: 'Waiting in lounge',
        },
        {
          key: 'r-cur:t-d1',
          run_id: 'r-cur',
          task_id: 't-d1',
          role: 'reviewer',
          worker: 'antigravity',
          status: 'completed',
          latest_title: 'Done sipping coffee',
        },
      ],
      runs: [
        {
          run_id: 'r-cur',
          run_name: 'Overlay v2',
          status: 'running',
          completed_count: 2,
          task_count: 9,
          elapsed_seconds: 65,
          project_path: '/Users/demo/sample-app',
          project_key: 'sample-app',
          project_label: 'sample-app',
          active_tasks: [
            { task_id: 't-1', role: 'scout', worker: 'antigravity', status: 'running', latest_title: 'Scanning overlay modules' },
          ],
        },
        {
          run_id: 'r-hist',
          run_name: 'Previous Run',
          status: 'completed',
          completed_count: 3,
          task_count: 3,
          elapsed_seconds: 40,
          project_path: '/Users/demo/other-app',
          project_key: 'other-app',
          project_label: 'other-app',
        },
      ],
    },
    config: { enabled: true, appearance: { language: 'zh-CN' } },
  });

  const { MockNode, doc, win } = createMiniDom();
  doc.createElementNS = (_ns, tag) => new MockNode(tag);
  const canvasDrawCalls = [];
  const origCreateElement = doc.createElement;
  doc.createElement = (tag) => {
    const node = origCreateElement(tag);
    if (String(tag).toLowerCase() === 'canvas') {
      const fakeCtx = {
        imageSmoothingEnabled: true,
        fillStyle: '',
        strokeStyle: '',
        globalAlpha: 1,
        font: '',
        textAlign: '',
        textBaseline: '',
        lineWidth: 1,
        save() {},
        restore() {},
        scale() {},
        translate() {},
        clearRect(...args) { canvasDrawCalls.push(['clearRect', ...args]); },
        fillRect(...args) { canvasDrawCalls.push(['fillRect', ...args]); },
        strokeRect() {},
        beginPath() {},
        closePath() {},
        moveTo() {},
        lineTo() {},
        arc() {},
        ellipse() {},
        roundRect() {},
        fill() {},
        stroke() {},
        fillText() {},
        measureText: (t) => ({ width: String(t || '').length * 6 }),
        drawImage() {},
        createLinearGradient: () => ({ addColorStop() {} }),
        createRadialGradient: () => ({ addColorStop() {} }),
      };
      node.getContext = (kind) => (kind === '2d' ? fakeCtx : null);
    }
    return node;
  };
  const crumb = new MockNode('a');
  crumb.setAttribute('data-testid', 'breadcrumb-segment');
  crumb.textContent = 'sample-app';
  doc._registerSelector('[data-testid="breadcrumb-segment"]', crumb);
  attachDefaultTitlebar(doc, MockNode);

  const origSetTimeout = globalThis.setTimeout;
  const origClearTimeout = globalThis.clearTimeout;
  const origDateNow = Date.now;
  const origRaf = globalThis.requestAnimationFrame;
  const origCancelRaf = globalThis.cancelAnimationFrame;
  const timers = createFakeTimerHarness();
  let fakeNow = 10000;
  let nextRafId = 1;
  const rafQueue = new Map();
  globalThis.setTimeout = timers.setTimer;
  globalThis.clearTimeout = timers.clearTimer;
  Date.now = () => fakeNow;
  const advance = (ms) => {
    fakeNow += ms;
    timers.advanceBy(ms);
  };
  globalThis.requestAnimationFrame = (fn) => {
    const id = nextRafId++;
    rafQueue.set(id, fn);
    return id;
  };
  globalThis.cancelAnimationFrame = (id) => {
    rafQueue.delete(id);
  };

  const rpcCalls = [];
  win[RPC_BINDING_NAME] = (raw) => rpcCalls.push(JSON.parse(raw));

  const findAllByClass = (root, cls, acc = []) => {
    if (root.className && root.className.split(/\s+/).includes(cls)) acc.push(root);
    for (const ch of root.children || []) findAllByClass(ch, cls, acc);
    return acc;
  };
  const collectTexts = (node) => {
    const out = [];
    if (node._textContent) out.push(node._textContent);
    for (const ch of node.children || []) out.push(...collectTexts(ch));
    return out;
  };

  try {
    new Function('window', 'document', script)(win, doc);

    const host = doc.getElementById(ROOT_ELEMENT_ID);
    const portalHost = doc.getElementById(PORTAL_ELEMENT_ID);
    const triggerBtn = findAllByClass(host.shadowRoot, 'cr-capsule')[0];
    const popoverEl = findAllByClass(portalHost.shadowRoot, 'cr-popover')[0];

    triggerBtn.dispatch('click');
    assert.ok(popoverEl.classList.contains('is-open'));

    // Old bottom action bar, task chips, and legacy round-badge sprite DOM must NOT exist
    assert.equal(findAllByClass(popoverEl, 'cr-actions').length, 0, 'old bottom action bar must be removed');
    assert.equal(findAllByClass(popoverEl, 'cr-task-chips').length, 0, 'duplicate task chips must be removed');
    assert.equal(findAllByClass(popoverEl, 'cr-char-sprite').length, 0, 'legacy DOM sprite must be removed');
    assert.equal(findAllByClass(popoverEl, 'cr-actor-glow').length, 0, 'legacy blurred round badge glow must be removed');
    assert.equal(findAllByClass(popoverEl, 'cr-gitcat-btn').length, 0, 'legacy DOM gitcat button must be removed');

    // New 368x112 Canvas miniature pixel-office stage is mounted and running
    const stageEl = findAllByClass(popoverEl, 'cr-stage')[0];
    const stageFooterEl = findAllByClass(popoverEl, 'cr-stage-footer')[0];
    const stageOverflowEl = findAllByClass(popoverEl, 'cr-stage-overflow')[0];
    const canvasEl = findAllByClass(popoverEl, 'cr-office-canvas')[0];
    assert.ok(stageEl && stageFooterEl && stageOverflowEl && canvasEl, 'canvas mini-office stage and footer must exist');
    assert.equal(stageEl.getAttribute('data-stage-mode'), 'canvas-mini-office');
    assert.equal(canvasEl.width, 368);
    assert.equal(canvasEl.height, 112);
    assert.equal(stageEl.getAttribute('data-running'), 'true');
    assert.equal(rafQueue.size, 1, 'opening popover should start canvas rAF loop');
    assert.ok(canvasDrawCalls.length > 0, 'full injected script must render 368x112 canvas without missing closures');

    // Pure canvas guarantee: .cr-stage-overflow lives inside .cr-stage-footer and NOT inside .cr-stage
    assert.equal(findAllByClass(stageEl, 'cr-stage-overflow').length, 0, '.cr-stage must not contain .cr-stage-overflow');
    assert.equal(findAllByClass(stageFooterEl, 'cr-stage-overflow').length, 1, '.cr-stage-footer must contain .cr-stage-overflow');
    assert.equal(findAllByClass(stageFooterEl, 'cr-stage-caption').length, 1, '.cr-stage-footer must contain .cr-stage-caption');
    assert.equal(stageOverflowEl.style.display, 'flex');

    // Overflow badges accurately reflect trimmed tasks (4 running -> 3 desks +1, 3 queued -> 1 rep +2, 2 done -> 1 rep +1)
    assert.equal(stageEl.getAttribute('data-desk-count'), '3');
    assert.equal(stageEl.getAttribute('data-lounge-count'), '2');
    assert.equal(stageEl.getAttribute('data-overflow-active'), '1');
    assert.equal(stageEl.getAttribute('data-overflow-queued'), '2');
    assert.equal(stageEl.getAttribute('data-overflow-done'), '1');
    const overflowTexts = findAllByClass(stageFooterEl, 'cr-stage-overflow-pill').map((n) => n.textContent);
    assert.deepEqual(overflowTexts, ['+1 活跃', '+2 排队', '✓1 已完']);

    // Hovering desk actor updates caption and coordinates match 368x112 grid
    const captionEl = findAllByClass(stageFooterEl, 'cr-stage-caption')[0];
    const hotspots = findAllByClass(popoverEl, 'cr-stage-actor');
    const deskActorBtn = hotspots.find((b) => b.getAttribute('data-slot-type') === 'desk');
    assert.ok(deskActorBtn && captionEl);
    assert.equal(deskActorBtn.style.left, '16px');
    assert.equal(deskActorBtn.style.top, '32px');
    deskActorBtn.dispatch('mouseenter');
    assert.ok(captionEl.textContent.includes('Scanning overlay modules'));
    assert.ok(captionEl.textContent.includes('antigravity'));
    deskActorBtn.dispatch('mouseleave');

    // Desk prop hotspots and direct canvas coordinate click trigger desk_prop easter eggs
    const deskPropHotspots = findAllByClass(popoverEl, 'cr-stage-desk-prop');
    assert.equal(deskPropHotspots.length, 3, 'three desk props should have synced hotspots');
    const lampHotspot = deskPropHotspots.find((b) => b.getAttribute('data-prop-kind') === 'lamp');
    const duckHotspot = deskPropHotspots.find((b) => b.getAttribute('data-prop-kind') === 'duck');
    assert.ok(lampHotspot && duckHotspot);
    assert.equal(lampHotspot.style.left, '16px');
    assert.equal(lampHotspot.style.top, '39px');
    lampHotspot.dispatch('mouseenter');
    assert.equal(canvasEl.style.cursor, 'pointer');
    assert.ok(captionEl.textContent.includes('桌面小摆件'));
    lampHotspot.dispatch('click');
    assert.equal(stageEl.getAttribute('data-last-action'), 'desk_prop');
    assert.equal(stageEl.getAttribute('data-last-prop'), 'desk-0-lamp');
    assert.ok(captionEl.textContent.includes('台灯'));
    // Direct click on duck coordinates (112..128, 39..55) through canvas event handler
    canvasEl.dispatch('mousemove', { officeX: 118, officeY: 45 });
    assert.equal(canvasEl.style.cursor, 'pointer');
    assert.ok(captionEl.textContent.includes('桌面小摆件'));
    canvasEl.dispatch('click', { officeX: 118, officeY: 45 });
    assert.equal(stageEl.getAttribute('data-last-action'), 'desk_prop');
    assert.equal(stageEl.getAttribute('data-last-prop'), 'desk-1-duck');
    assert.ok(captionEl.textContent.includes('小黄鸭'));
    canvasEl.dispatch('mouseleave');

    // Hovering then clicking lounge slacker actor does NOT open panel and shows startle caption above hover caption
    const loungeActorBtn = hotspots.find((b) => b.getAttribute('data-slot-type') === 'lounge');
    assert.ok(loungeActorBtn);
    loungeActorBtn.dispatch('mouseenter');
    assert.ok(captionEl.textContent.includes('Waiting in lounge'));
    loungeActorBtn.dispatch('click');
    assert.equal(rpcCalls.length, 0, 'clicking lounge slacker must not emit openPanel');
    assert.equal(stageEl.getAttribute('data-last-action'), 'startle');
    assert.ok(captionEl.textContent.includes('吓了一跳'), 'startle feedback must override active hover caption');

    // Hovering then clicking cat & coffee machine shows easter-egg captions without being masked by hover hint
    const catHotspot = findAllByClass(popoverEl, 'cr-stage-cat')[0];
    const coffeeHotspot = findAllByClass(popoverEl, 'cr-stage-coffee')[0];
    assert.ok(catHotspot && coffeeHotspot);
    catHotspot.dispatch('mouseenter');
    assert.ok(captionEl.textContent.includes('摸摸猫'), 'moving to another hotspot replaces prior temp caption');
    catHotspot.dispatch('click');
    assert.equal(stageEl.getAttribute('data-last-action'), 'pet_cat');
    assert.ok(captionEl.textContent.includes('♥'), 'pet feedback must override hover hint while cursor stays on cat');
    coffeeHotspot.dispatch('mouseenter');
    coffeeHotspot.dispatch('click');
    assert.equal(stageEl.getAttribute('data-last-action'), 'brew_coffee');
    assert.ok(captionEl.textContent.includes('咖啡'));
    coffeeHotspot.dispatch('mouseleave');

    // Hovering Run cards links active vs inactive history run to stage
    const runCards = findAllByClass(popoverEl, 'cr-run-row-card');
    const activeCard = runCards.find((c) => c.getAttribute('data-run-id') === 'r-cur');
    const histCard = runCards.find((c) => c.getAttribute('data-run-id') === 'r-hist');
    assert.ok(activeCard && histCard);
    activeCard.dispatch('mouseenter');
    assert.equal(stageEl.getAttribute('data-hovered-run-id'), 'r-cur');
    assert.equal(stageEl.getAttribute('data-hovered-run-active'), 'true');
    histCard.dispatch('mouseenter');
    assert.equal(stageEl.getAttribute('data-hovered-run-id'), 'r-hist');
    assert.equal(stageEl.getAttribute('data-hovered-run-active'), 'false');
    histCard.dispatch('mouseleave');
    assert.equal(stageEl.getAttribute('data-hovered-run-id'), '');
    assert.equal(stageEl.getAttribute('data-hovered-run-active'), 'false');

    // Run row shows current workspace badge & inline Handoff / 4s Kill actions
    const wsBadge = findAllByClass(popoverEl, 'cr-ws-badge')[0];
    assert.ok(wsBadge);
    assert.equal(wsBadge.textContent, '当前');

    const handoffBtn = findAllByClass(popoverEl, 'cr-run-action-handoff')[0];
    assert.ok(handoffBtn);
    handoffBtn.dispatch('click');
    assert.deepEqual(rpcCalls[0], { action: 'copyHandoff', runId: 'r-cur', origin: 'cursor' });
    assert.ok(collectTexts(popoverEl).includes('已复制'));

    // Arm & confirm 4s kill lock inline
    const killBtn = findAllByClass(popoverEl, 'cr-run-action-kill')[0];
    killBtn.dispatch('click');
    const armedBtn = findAllByClass(popoverEl, 'is-danger-armed')[0];
    assert.ok(armedBtn);
    assert.equal(armedBtn.textContent, '确认终止?');
    armedBtn.dispatch('click');
    assert.deepEqual(rpcCalls[1], { action: 'killRun', runId: 'r-cur', origin: 'cursor' });

    // Closing popover stops animation frame loop immediately
    advance(300);
    triggerBtn.dispatch('click');
    assert.equal(popoverEl.classList.contains('is-open'), false);
    assert.equal(stageEl.getAttribute('data-running'), 'false');
    assert.equal(rafQueue.size, 0, 'closing popover must cancel canvas rAF loop');

    // Reopen popover, click desk actor -> emits openPanel RPC with runId/taskId/projectLabel and stops rAF
    advance(300);
    triggerBtn.dispatch('click');
    assert.equal(popoverEl.classList.contains('is-open'), true);
    assert.equal(rafQueue.size, 1);
    const deskActorBtn2 = findAllByClass(popoverEl, 'cr-stage-actor').find((b) => b.getAttribute('data-slot-type') === 'desk');
    deskActorBtn2.dispatch('click');
    assert.equal(stageEl.getAttribute('data-last-action'), 'open_panel');
    assert.deepEqual(rpcCalls[2], {
      action: 'openPanel',
      origin: 'cursor',
      runId: 'r-cur',
      taskId: 't-1',
      projectLabel: 'sample-app',
    });
    assert.equal(rafQueue.size, 0, 'openPanel from desk hotspot must close popover and stop rAF');

    // Reopen popover, click Diff button -> emits openPanel with tab: 'diff'
    advance(300);
    triggerBtn.dispatch('click');
    const diffBtn = findAllByClass(popoverEl, 'cr-run-action-diff')[0];
    diffBtn.dispatch('click');
    assert.equal(rpcCalls[3].action, 'openPanel');
    assert.equal(rpcCalls[3].runId, 'r-cur');
    assert.equal(rpcCalls[3].tab, 'diff');
    assert.equal(rpcCalls[3].projectLabel, 'sample-app');

    // Reopen popover, then update to zero-overflow snapshot -> hides .cr-stage-overflow so caption takes full width
    advance(300);
    triggerBtn.dispatch('click');
    assert.equal(popoverEl.classList.contains('is-open'), true);
    win[UPDATE_HOOK_NAME]({
      snapshot: {
        origin: 'cursor',
        active_count: 1,
        running_tasks: 1,
        queued_tasks: 0,
        completed_tasks: 0,
        total_tasks: 1,
        elapsed_seconds: 70,
        mini_office_agents: [
          {
            key: 'r-cur:t-1',
            run_id: 'r-cur',
            task_id: 't-1',
            role: 'scout',
            worker: 'antigravity',
            status: 'running',
            latest_title: 'Single active task',
          },
        ],
        runs: [
          {
            run_id: 'r-cur',
            run_name: 'Overlay v2',
            status: 'running',
            completed_count: 0,
            task_count: 1,
            elapsed_seconds: 70,
          },
        ],
      },
      config: { enabled: true, appearance: { language: 'en' } },
    });
    const updatedOverflowEl = findAllByClass(popoverEl, 'cr-stage-overflow')[0];
    assert.ok(updatedOverflowEl);
    assert.equal(updatedOverflowEl.children.length, 0);
    assert.equal(updatedOverflowEl.style.display, 'none', 'empty overflow container must hide');
    // Verify English desk_prop copy after hot locale switch
    const updatedCanvasEl = findAllByClass(popoverEl, 'cr-office-canvas')[0];
    const updatedCaptionEl = findAllByClass(popoverEl, 'cr-stage-caption')[0];
    updatedCanvasEl.dispatch('click', { officeX: 150, officeY: 45 });
    assert.equal(stageEl.getAttribute('data-last-action'), 'desk_prop');
    assert.equal(stageEl.getAttribute('data-last-prop'), 'desk-2-lucky-cat');
    assert.ok(updatedCaptionEl.textContent.includes('Lucky cat'));

    win[UNMOUNT_HOOK_NAME]();
    assert.equal(rafQueue.size, 0);
  } finally {
    globalThis.setTimeout = origSetTimeout;
    globalThis.clearTimeout = origClearTimeout;
    Date.now = origDateNow;
    globalThis.requestAnimationFrame = origRaf;
    globalThis.cancelAnimationFrame = origCancelRaf;
  }
});

test('computeCapsuleViewModel Tier 1 hoverBubble covers all 5 states with structured fields and respects hover.enabled', () => {
  // 0. hover.enabled = false or disabled capsule -> hoverBubble: null
  const disabledHoverVm = computeCapsuleViewModel(
    { active_count: 1, completed_tasks: 1, total_tasks: 2, elapsed_seconds: 15 },
    { enabled: true, hover: { enabled: false }, language: 'zh-CN' }
  );
  assert.equal(disabledHoverVm.hoverBubble, null);

  const hiddenCapsuleVm = computeCapsuleViewModel(
    { active_count: 0 },
    { enabled: false, language: 'zh-CN' }
  );
  assert.equal(hiddenCapsuleVm.hoverBubble, null);

  // 1. active: primary run, progress/elapsed, max 3 prioritized agents (needs_input > running > failed), overflow, locks & +N Run badges
  const activeVm = computeCapsuleViewModel(
    {
      origin: 'antigravity_desktop',
      active_count: 3,
      running_tasks: 5,
      queued_tasks: 2,
      completed_tasks: 2,
      total_tasks: 6,
      elapsed_seconds: 85,
      active_locks: [{ resource: 'db-schema' }, { resource: 'api-contract' }],
      mini_office_agents: [
        { key: 'r1:t1', run_id: 'r1', task_id: 't1', role: 'qa', worker: 'gemini-cli', status: 'failed', latest_title: 'E2E assertion failed' },
        { key: 'r1:t2', run_id: 'r1', task_id: 't2', role: 'builder', worker: 'codebuddy', status: 'running', latest_title: 'Refactoring parser' },
        { key: 'r1:t3', run_id: 'r1', task_id: 't3', role: 'scout', worker: 'cursor', status: 'running', latest_title: 'Scanning endpoints' },
        { key: 'r1:t4', run_id: 'r1', task_id: 't4', role: 'planner', worker: 'antigravity', status: 'running', latest_title: 'Drafting spec' },
        { key: 'r1:t5', run_id: 'r1', task_id: 't5', role: 'reviewer', worker: 'cursor', status: 'queued', latest_title: 'Waiting review' },
      ],
      runs: [
        {
          run_id: 'r1',
          run_name: 'Hover Card Refactor',
          status: 'running',
          completed_count: 2,
          task_count: 6,
          elapsed_seconds: 85,
          project_path: '/Users/demo/sample-app',
          project_label: 'sample-app',
        },
        { run_id: 'r2', run_name: 'Background Sync', status: 'running', completed_count: 1, task_count: 2, elapsed_seconds: 30 },
        { run_id: 'r3', run_name: 'Docs Lint', status: 'running', completed_count: 0, task_count: 1, elapsed_seconds: 10 },
      ],
    },
    { enabled: true, language: 'zh-CN' },
    { workspaceHint: { workspace: '/Users/demo/sample-app', projectLabel: 'sample-app' } }
  );
  const ahb = activeVm.hoverBubble;
  assert.ok(ahb && ahb.visible);
  assert.equal(ahb.mode, 'active');
  assert.equal(ahb.title, 'Hover Card Refactor');
  assert.equal(ahb.metaText, '2/6 · 1m25s');
  assert.equal(ahb.isCurrentWorkspace, true);
  assert.equal(ahb.progressRatio, 2 / 6);
  assert.equal(ahb.agents.length, 3);
  assert.deepEqual(
    ahb.agents.map((a) => a.statusKey),
    ['running', 'running', 'running']
  );
  assert.equal(ahb.overflowActiveCount, 2);
  assert.equal(ahb.overflowQueuedCount, 2);
  assert.ok(ahb.badges.some((b) => b.key === 'locks' && b.text === '🔒 2'));
  assert.ok(ahb.badges.some((b) => b.key === 'extra_runs' && b.text === '+2 Run'));
  assert.ok(ahb.footerHint.length > 0);

  // 2. needs_input: preserves long readable question up to 160 chars & extraCount
  const longQuestion =
    'Should we migrate the session store to Redis Cluster with automatic failover enabled, or keep the existing single-node PostgreSQL backing table for this release?';
  const niVm = computeCapsuleViewModel(
    {
      origin: 'cursor',
      active_count: 1,
      completed_tasks: 1,
      total_tasks: 4,
      elapsed_seconds: 50,
      needs_input_count: 3,
      needs_input_tasks: [
        {
          run_id: 'r-ni',
          run_name: 'Session Migration',
          task_id: 't-1',
          role: 'planner',
          worker: 'cursor',
          question: longQuestion,
        },
      ],
      runs: [{ run_id: 'r-ni', run_name: 'Session Migration', status: 'needs_input', completed_count: 1, task_count: 4 }],
    },
    { enabled: true, language: 'en' }
  );
  assert.equal(niVm.hoverBubble.mode, 'needs_input');
  assert.equal(niVm.hoverBubble.needsInput.count, 3);
  assert.equal(niVm.hoverBubble.needsInput.extraCount, 2);
  assert.equal(niVm.hoverBubble.needsInput.roleLabel, 'Architect');
  assert.ok(
    niVm.hoverBubble.needsInput.question.length > 80 && niVm.hoverBubble.needsInput.question.length <= 160,
    'needs_input hover question should preserve readable 2-line length up to 160 chars'
  );

  // 3. just_completed
  const doneVm = computeCapsuleViewModel(
    {
      origin: 'cursor',
      active_count: 0,
      runs: [{ run_id: 'r-done', run_name: 'Release Prep', status: 'completed', completed_count: 4, task_count: 4, elapsed_seconds: 42 }],
    },
    { enabled: true, language: 'zh-CN' },
    {
      nowMs: 10000,
      doneLatch: { runId: 'r-done', runName: 'Release Prep', completedCount: 4, totalCount: 4, expiresAtMs: 25000 },
    }
  );
  assert.equal(doneVm.hoverBubble.mode, 'just_completed');
  assert.equal(doneVm.hoverBubble.title, 'Release Prep');
  assert.equal(doneVm.hoverBubble.metaText, '4/4 · 42s');
  assert.equal(doneVm.hoverBubble.progressRatio, 1);

  // 4. alert (paused & failed with recent failed run)
  const pausedAlertVm = computeCapsuleViewModel(
    {
      origin: 'local',
      active_count: 0,
      pause_writes: { paused: true, reason: 'Deploy freeze window' },
      runs: [{ run_id: 'r-f', run_name: 'Hotfix', status: 'failed', completed_count: 1, task_count: 2, failed_count: 1, elapsed_seconds: 18 }],
    },
    { enabled: true, language: 'zh-CN' }
  );
  assert.equal(pausedAlertVm.hoverBubble.mode, 'alert');
  assert.equal(pausedAlertVm.hoverBubble.tone, 'paused');
  assert.equal(pausedAlertVm.hoverBubble.alertText, 'Deploy freeze window');
  assert.equal(pausedAlertVm.hoverBubble.recentRuns.length, 1);
  assert.equal(pausedAlertVm.hoverBubble.recentRuns[0].runId, 'r-f');

  const failAlertVm = computeCapsuleViewModel(
    {
      origin: 'local',
      active_count: 0,
      has_unread_failure: true,
      failed_tasks: 2,
      runs: [{ run_id: 'r-f2', run_name: 'CI Pipeline', status: 'failed', completed_count: 1, task_count: 3, failed_count: 2, elapsed_seconds: 35 }],
    },
    { enabled: true, language: 'en' }
  );
  assert.equal(failAlertVm.hoverBubble.mode, 'alert');
  assert.equal(failAlertVm.hoverBubble.tone, 'failed');
  assert.match(failAlertVm.hoverBubble.alertText, /2 task/);
  assert.equal(failAlertVm.hoverBubble.recentRuns.length, 1);

  // 5. idle: up to 2 recent runs & empty runs
  const idleWithRunsVm = computeCapsuleViewModel(
    {
      origin: 'local',
      active_count: 0,
      runs: [
        { run_id: 'r-1', run_name: 'Run One', status: 'completed', completed_count: 3, task_count: 3, elapsed_seconds: 25 },
        { run_id: 'r-2', run_name: 'Run Two', status: 'completed', completed_count: 2, task_count: 2, elapsed_seconds: 15 },
        { run_id: 'r-3', run_name: 'Run Three', status: 'completed', completed_count: 1, task_count: 1, elapsed_seconds: 10 },
      ],
    },
    { enabled: true, language: 'zh-CN' }
  );
  assert.equal(idleWithRunsVm.hoverBubble.mode, 'idle');
  assert.equal(idleWithRunsVm.hoverBubble.recentRuns.length, 2);
  assert.deepEqual(idleWithRunsVm.hoverBubble.recentRuns.map((r) => r.runId), ['r-1', 'r-2']);

  const idleEmptyVm = computeCapsuleViewModel(
    { origin: 'local', active_count: 0, runs: [] },
    { enabled: true, language: 'en' }
  );
  assert.equal(idleEmptyVm.hoverBubble.mode, 'idle');
  assert.equal(idleEmptyVm.hoverBubble.recentRuns.length, 0);
  assert.equal(idleEmptyVm.hoverBubble.text, 'No recent runs');
});

test('Topbar Capsule Tier 1: positionFloatingEl right-aligns with measured width, clamps left/bottom, suppresses native title, and enforces pointer-events: none', () => {
  const script = buildInjectScript({
    origin: 'cursor',
    snapshot: {
      origin: 'cursor',
      active_count: 1,
      running_tasks: 2,
      queued_tasks: 1,
      completed_tasks: 1,
      total_tasks: 4,
      elapsed_seconds: 40,
      active_locks: [{ resource: 'lock-a' }],
      mini_office_agents: [
        { key: 'r1:t1', run_id: 'r1', task_id: 't1', role: 'builder', worker: 'cursor', status: 'running', latest_title: 'Building hover card' },
      ],
      runs: [{ run_id: 'r1', run_name: 'Tier 1 Polish', status: 'running', completed_count: 1, task_count: 4, elapsed_seconds: 40 }],
    },
    config: { enabled: true, hover: { enabled: true }, appearance: { language: 'zh-CN' } },
  });

  // Verify read-only CSS contract & zero innerHTML
  assert.match(script, /\.cr-hover-bubble\s*\{[^}]*width:\s*300px;[^}]*pointer-events:\s*none;/);

  const { MockNode, doc, win } = createMiniDom();
  attachDefaultTitlebar(doc, MockNode);
  doc.createElementNS = (_ns, tag) => new MockNode(tag);
  const origSetTimeout = globalThis.setTimeout;
  const origClearTimeout = globalThis.clearTimeout;
  const timers = createFakeTimerHarness();
  globalThis.setTimeout = timers.setTimer;
  globalThis.clearTimeout = timers.clearTimer;

  const findByClass = (root, cls) => {
    if (root.className && root.className.split(/\s+/).includes(cls)) return root;
    for (const ch of root.children || []) {
      const hit = findByClass(ch, cls);
      if (hit) return hit;
    }
    return null;
  };
  const collectTexts = (node) => {
    const out = [];
    if (node._textContent) out.push(node._textContent);
    for (const ch of node.children || []) out.push(...collectTexts(ch));
    return out;
  };

  try {
    new Function('window', 'document', script)(win, doc);

    const host = doc.getElementById(ROOT_ELEMENT_ID);
    const portalHost = doc.getElementById(PORTAL_ELEMENT_ID);
    const triggerBtn = findByClass(host.shadowRoot, 'cr-capsule');
    const hoverBubble = findByClass(portalHost.shadowRoot, 'cr-hover-bubble');
    const popoverEl = findByClass(portalHost.shadowRoot, 'cr-popover');

    // 1. Native title suppressed when hover.enabled = true
    assert.equal(triggerBtn.title, '');
    assert.equal(triggerBtn.getAttribute('title'), null);

    // 2. Measured width (280px) right-aligns strictly to triggerBtn.right (1020) -> left = 1020 - 280 = 740px
    triggerBtn.getBoundingClientRect = () => ({ left: 900, right: 1020, top: 4, bottom: 26, width: 120, height: 22 });
    hoverBubble.getBoundingClientRect = () => ({ left: 0, right: 280, top: 0, bottom: 150, width: 280, height: 150 });

    triggerBtn.dispatch('mouseenter');
    timers.advanceBy(220);
    assert.equal(hoverBubble.classList.contains('is-open'), true);
    assert.equal(hoverBubble.style.left, '740px');
    assert.equal(hoverBubble.style.top, '32px');

    // 3. Left edge clamping: capsule near left (right = 150) with 280px card clamps left to 8px
    triggerBtn.getBoundingClientRect = () => ({ left: 30, right: 150, top: 4, bottom: 26, width: 120, height: 22 });
    win[UPDATE_HOOK_NAME]({
      snapshot: {
        origin: 'cursor',
        active_count: 1,
        completed_tasks: 2,
        total_tasks: 4,
        elapsed_seconds: 45,
        runs: [{ run_id: 'r1', run_name: 'Tier 1 Polish', status: 'running', completed_count: 2, task_count: 4, elapsed_seconds: 45 }],
      },
      config: { enabled: true, hover: { enabled: true }, appearance: { language: 'zh-CN' } },
    });
    assert.equal(hoverBubble.style.left, '8px');

    // 4. Bottom overflow clamping: capsule near bottom (bottom = 720, vh = 800, card height = 180) -> top = 800 - 180 - 8 = 612px
    triggerBtn.getBoundingClientRect = () => ({ left: 900, right: 1020, top: 698, bottom: 720, width: 120, height: 22 });
    hoverBubble.getBoundingClientRect = () => ({ left: 0, right: 300, top: 0, bottom: 180, width: 300, height: 180 });
    win[UPDATE_HOOK_NAME]({
      snapshot: {
        origin: 'cursor',
        active_count: 1,
        completed_tasks: 3,
        total_tasks: 4,
        elapsed_seconds: 50,
        runs: [{ run_id: 'r1', run_name: 'Tier 1 Polish', status: 'running', completed_count: 3, task_count: 4, elapsed_seconds: 50 }],
      },
      config: { enabled: true, hover: { enabled: true }, appearance: { language: 'zh-CN' } },
    });
    assert.equal(hoverBubble.style.left, '720px');
    assert.equal(hoverBubble.style.top, '612px');

    // 5. Fallback width when elRect.width === 0 (uses HOVER_CARD_WIDTH = 300)
    hoverBubble.getBoundingClientRect = () => ({ left: 0, right: 0, top: 0, bottom: 0, width: 0, height: 0 });
    triggerBtn.getBoundingClientRect = () => ({ left: 900, right: 1020, top: 4, bottom: 26, width: 120, height: 22 });
    win[UPDATE_HOOK_NAME]({
      snapshot: {
        origin: 'cursor',
        active_count: 1,
        completed_tasks: 3,
        total_tasks: 4,
        elapsed_seconds: 55,
        runs: [{ run_id: 'r1', run_name: 'Tier 1 Polish', status: 'running', completed_count: 3, task_count: 4, elapsed_seconds: 55 }],
      },
      config: { enabled: true, hover: { enabled: true }, appearance: { language: 'zh-CN' } },
    });
    assert.equal(hoverBubble.style.left, '720px');
    assert.equal(hoverBubble.style.top, '32px');

    // 6. Verify needs_input & alert & idle DOM rendering in hover card
    win[UPDATE_HOOK_NAME]({
      snapshot: {
        origin: 'cursor',
        active_count: 1,
        completed_tasks: 1,
        total_tasks: 3,
        needs_input_count: 2,
        needs_input_tasks: [
          { run_id: 'r-q', run_name: 'Auth Flow', task_id: 't-1', role: 'planner', worker: 'cursor', question: 'Keep OAuth2 PKCE flow?' },
        ],
        runs: [{ run_id: 'r-q', run_name: 'Auth Flow', status: 'needs_input', completed_count: 1, task_count: 3 }],
      },
      config: { enabled: true, hover: { enabled: true }, appearance: { language: 'zh-CN' } },
    });
    assert.equal(hoverBubble.getAttribute('data-mode'), 'needs_input');
    const niDomText = collectTexts(hoverBubble).join(' ');
    assert.ok(niDomText.includes('Keep OAuth2 PKCE flow?'));
    assert.ok(niDomText.includes('还有 1 条待回复'));

    // 7. Click opens Tier 2 and hides Tier 1 immediately
    triggerBtn.dispatch('click');
    assert.equal(popoverEl.classList.contains('is-open'), true);
    assert.equal(hoverBubble.classList.contains('is-open'), false);

    // 8. hover.enabled = false restores fallback native triggerBtn.title
    win[UPDATE_HOOK_NAME]({
      snapshot: {
        origin: 'cursor',
        active_count: 1,
        completed_tasks: 1,
        total_tasks: 3,
        elapsed_seconds: 60,
        runs: [{ run_id: 'r1', run_name: 'Tier 1 Polish', status: 'running', completed_count: 1, task_count: 3 }],
      },
      config: { enabled: true, hover: { enabled: false }, appearance: { language: 'zh-CN' } },
    });
    assert.match(triggerBtn.title, /CastRun · /);

    win[UNMOUNT_HOOK_NAME]();
  } finally {
    globalThis.setTimeout = origSetTimeout;
    globalThis.clearTimeout = origClearTimeout;
  }
});

test('Antigravity Desktop main titlebar + right plan.json file viewer coexistence mounts only in top main titlebar', () => {
  const { MockNode, doc, win } = createMiniDom();
  doc.createElementNS = (_ns, tag) => new MockNode(tag);

  // Build right-side plan.json file preview pane with sash, narrow @container/titlebar, and pane-titlebar-toolbar
  const splitRoot = new MockNode('div');
  splitRoot.setAttribute('data-testid', 'aux-pane-split');
  const mainArea = new MockNode('div');
  const sash = new MockNode('div');
  sash.setAttribute('data-testid', 'side-panel-sash');
  sash.getBoundingClientRect = () => ({ left: 820, right: 824, top: 38, bottom: 800, width: 4, height: 762 });

  const previewPane = new MockNode('div');
  previewPane.setAttribute('data-testid', 'file-viewer');
  previewPane.getBoundingClientRect = () => ({ left: 824, right: 1280, top: 38, bottom: 800, width: 456, height: 762 });

  const previewTitlebar = new MockNode('div');
  previewTitlebar.className = 'flex items-center @container/titlebar';
  previewTitlebar.getBoundingClientRect = () => ({ left: 824, right: 1280, top: 38, bottom: 72, width: 456, height: 34 });
  const previewTitleLeft = new MockNode('div');
  previewTitleLeft.textContent = 'plan.json';
  previewTitleLeft.getBoundingClientRect = () => ({ left: 832, right: 980, top: 42, bottom: 68, width: 148, height: 26 });
  const previewToolbar = new MockNode('div');
  previewToolbar.setAttribute('data-testid', 'pane-titlebar-toolbar');
  previewToolbar.getBoundingClientRect = () => ({ left: 1120, right: 1272, top: 42, bottom: 68, width: 152, height: 26 });
  previewTitlebar.appendChild(previewTitleLeft);
  previewTitlebar.appendChild(previewToolbar);
  previewTitlebar.querySelector = (sel) => (sel.includes('pane-titlebar-toolbar') ? previewToolbar : null);
  previewPane.appendChild(previewTitlebar);

  splitRoot.appendChild(mainArea);
  splitRoot.appendChild(sash);
  splitRoot.appendChild(previewPane);

  // Build top main window titlebar (full width, top=0)
  const mainTitlebar = new MockNode('div');
  mainTitlebar.className = 'flex items-center @container/titlebar';
  mainTitlebar.getBoundingClientRect = () => ({ left: 0, right: 1280, top: 0, bottom: 38, width: 1280, height: 38 });
  const mainTitleLeft = new MockNode('div');
  mainTitleLeft.textContent = 'sample-app - Antigravity';
  mainTitleLeft.getBoundingClientRect = () => ({ left: 16, right: 320, top: 6, bottom: 32, width: 304, height: 26 });
  const mainToolbar = new MockNode('div');
  mainToolbar.setAttribute('data-testid', 'pane-titlebar-toolbar');
  mainToolbar.getBoundingClientRect = () => ({ left: 960, right: 1268, top: 6, bottom: 32, width: 308, height: 26 });
  mainTitlebar.appendChild(mainTitleLeft);
  mainTitlebar.appendChild(mainToolbar);
  mainTitlebar.querySelector = (sel) => (sel.includes('pane-titlebar-toolbar') ? mainToolbar : null);

  doc.body.appendChild(splitRoot);
  doc.body.appendChild(mainTitlebar);

  // Return previewTitlebar BEFORE mainTitlebar to verify guard + scoring never pick the preview pane
  doc.querySelectorAll = (sel) => {
    if (sel === '[class*="@container/titlebar"]') return [previewTitlebar, mainTitlebar];
    if (sel === '[data-testid="side-panel-sash"]') return [sash];
    if (sel === '[data-testid="aux-pane-split"]') return [splitRoot];
    return [];
  };
  doc.querySelector = (sel) => {
    const list = doc.querySelectorAll(sel);
    return list[0] || null;
  };

  const placement = resolveAnchorPlacement(doc, 'auto', {
    hostId: 'antigravity_desktop',
    win,
  });
  assert.equal(placement.strategy, 'titlebar_container');
  assert.equal(placement.container, mainToolbar);
  assert.notEqual(placement.container, previewToolbar);

  const script = buildInjectScript({
    origin: 'antigravity',
    hostId: 'antigravity_desktop',
    snapshot: { origin: 'antigravity', active_count: 1, completed_tasks: 1, total_tasks: 2 },
    config: { enabled: true, appearance: { language: 'zh-CN' } },
  });
  new Function('window', 'document', script)(win, doc);
  try {
    const host = doc.getElementById(ROOT_ELEMENT_ID);
    assert.ok(host, 'capsule should mount into top main titlebar');
    assert.equal(host.parentNode, mainToolbar);
    assert.equal(previewToolbar.children.length, 0, 'right plan.json preview toolbar must stay untouched');
    assert.equal(win.__castrunOverlayState?.mounted, true);
  } finally {
    win[UNMOUNT_HOOK_NAME]?.();
  }
});

test('only right file viewer / aux pane / no main titlebar returns unmounted_wait and leaves zero DOM residue', () => {
  const { MockNode, doc, win } = createMiniDom();
  doc.createElementNS = (_ns, tag) => new MockNode(tag);

  // Case A: only a right-side plan.json preview pane exists (no top main titlebar)
  const previewPane = new MockNode('div');
  previewPane.setAttribute('data-testid', 'file-preview');
  const previewTitlebar = new MockNode('div');
  previewTitlebar.className = 'flex @container/titlebar';
  previewTitlebar.getBoundingClientRect = () => ({ left: 820, right: 1280, top: 4, bottom: 38, width: 460, height: 34 });
  const previewToolbar = new MockNode('div');
  previewToolbar.setAttribute('data-testid', 'pane-titlebar-toolbar');
  previewToolbar.getBoundingClientRect = () => ({ left: 1120, right: 1272, top: 6, bottom: 32, width: 152, height: 26 });
  previewTitlebar.appendChild(previewToolbar);
  previewTitlebar.querySelector = (sel) => (sel.includes('pane-titlebar-toolbar') ? previewToolbar : null);
  previewPane.appendChild(previewTitlebar);
  doc.body.appendChild(previewPane);

  let mainTitlebar = null;
  let mainToolbar = null;
  doc.querySelectorAll = (sel) => {
    if (sel === '[class*="@container/titlebar"]') {
      return mainTitlebar ? [previewTitlebar, mainTitlebar] : [previewTitlebar];
    }
    return [];
  };
  doc.querySelector = (sel) => doc.querySelectorAll(sel)[0] || null;

  const placement = resolveAnchorPlacement(doc, 'auto', {
    hostId: 'antigravity_desktop',
    win,
  });
  assert.equal(placement.strategy, 'unmounted_wait');
  assert.equal(placement.container, null);
  assert.equal(placement.fixed, false);

  const script = buildInjectScript({
    origin: 'antigravity',
    hostId: 'antigravity_desktop',
    snapshot: { origin: 'antigravity', active_count: 0 },
    config: { enabled: true, appearance: { language: 'zh-CN' } },
  });
  new Function('window', 'document', script)(win, doc);
  try {
    assert.equal(doc.getElementById(ROOT_ELEMENT_ID), null, 'host must not remain in DOM');
    assert.equal(doc.getElementById(PORTAL_ELEMENT_ID), null, 'portalHost must not remain in DOM');
    assert.equal(win.__castrunOverlayState?.mounted, false);
    assert.equal(win.__castrunOverlayState?.strategy, 'unmounted_wait');

    // Case B: mount into main titlebar first, then remove main titlebar -> next update actively detaches host & portalHost
    mainTitlebar = new MockNode('div');
    mainTitlebar.className = 'flex @container/titlebar';
    mainTitlebar.getBoundingClientRect = () => ({ left: 0, right: 1280, top: 0, bottom: 38, width: 1280, height: 38 });
    const leftGroup = new MockNode('div');
    mainToolbar = new MockNode('div');
    mainToolbar.setAttribute('data-testid', 'pane-titlebar-toolbar');
    mainToolbar.getBoundingClientRect = () => ({ left: 960, right: 1268, top: 6, bottom: 32, width: 308, height: 26 });
    mainTitlebar.appendChild(leftGroup);
    mainTitlebar.appendChild(mainToolbar);
    mainTitlebar.querySelector = (sel) => (sel.includes('pane-titlebar-toolbar') ? mainToolbar : null);
    doc.body.appendChild(mainTitlebar);

    win[UPDATE_HOOK_NAME]({
      snapshot: { origin: 'antigravity', active_count: 1 },
      config: { enabled: true, appearance: { language: 'zh-CN' } },
    });
    assert.ok(doc.getElementById(ROOT_ELEMENT_ID));
    assert.ok(doc.getElementById(PORTAL_ELEMENT_ID));
    assert.equal(win.__castrunOverlayState?.mounted, true);

    // Main titlebar disappears, leaving only preview pane
    doc.body.removeChild(mainTitlebar);
    mainTitlebar = null;
    win[UPDATE_HOOK_NAME]({
      snapshot: { origin: 'antigravity', active_count: 2 },
      config: { enabled: true, appearance: { language: 'zh-CN' } },
    });
    assert.equal(doc.getElementById(ROOT_ELEMENT_ID), null, 'host must be detached when main titlebar vanishes');
    assert.equal(doc.getElementById(PORTAL_ELEMENT_ID), null, 'portalHost must be detached when main titlebar vanishes');
    assert.equal(win.__castrunOverlayState?.mounted, false);
    assert.equal(win.__castrunOverlayState?.strategy, 'unmounted_wait');
  } finally {
    win[UNMOUNT_HOOK_NAME]?.();
  }
});

test('delayed main titlebar rendering transitions smoothly from unmounted_wait to mounted via reconcile', () => {
  const { MockNode, doc, win } = createMiniDom();
  doc.createElementNS = (_ns, tag) => new MockNode(tag);
  const origSetTimeout = globalThis.setTimeout;
  const origClearTimeout = globalThis.clearTimeout;
  const timers = createFakeTimerHarness();
  globalThis.setTimeout = timers.setTimer;
  globalThis.clearTimeout = timers.clearTimer;

  const script = buildInjectScript({
    origin: 'antigravity',
    hostId: 'antigravity_desktop',
    snapshot: { origin: 'antigravity', active_count: 1, completed_tasks: 1, total_tasks: 3 },
    config: { enabled: true, appearance: { language: 'zh-CN' } },
  });

  try {
    new Function('window', 'document', script)(win, doc);
    assert.equal(doc.getElementById(ROOT_ELEMENT_ID), null);
    assert.equal(doc.getElementById(PORTAL_ELEMENT_ID), null);
    assert.equal(win.__castrunOverlayState?.mounted, false);
    assert.equal(win.__castrunOverlayState?.strategy, 'unmounted_wait');

    // Main titlebar renders lazily
    const titlebar = new MockNode('div');
    titlebar.className = 'flex @container/titlebar';
    titlebar.getBoundingClientRect = () => ({ left: 0, right: 1280, top: 0, bottom: 38, width: 1280, height: 38 });
    const leftGroup = new MockNode('div');
    const toolbar = new MockNode('div');
    toolbar.setAttribute('data-testid', 'pane-titlebar-toolbar');
    toolbar.getBoundingClientRect = () => ({ left: 920, right: 1268, top: 6, bottom: 32, width: 348, height: 26 });
    titlebar.appendChild(leftGroup);
    titlebar.appendChild(toolbar);
    titlebar.querySelector = (sel) => (sel.includes('pane-titlebar-toolbar') ? toolbar : null);
    doc.body.appendChild(titlebar);
    doc._registerSelector('[class*="@container/titlebar"]', titlebar);

    timers.advanceBy(500);
    const host = doc.getElementById(ROOT_ELEMENT_ID);
    const portalHost = doc.getElementById(PORTAL_ELEMENT_ID);
    assert.ok(host, 'host should mount after reconcile finds main titlebar');
    assert.ok(portalHost, 'portalHost should mount after reconcile finds main titlebar');
    assert.equal(host.parentNode, toolbar);
    assert.equal(win.__castrunOverlayState?.mounted, true);
    assert.equal(win.__castrunOverlayState?.strategy, 'titlebar_container');
    assert.equal(host.style.display, 'inline-flex', 'reconcile mount must run renderAll()');
    const triggerBtn = host.shadowRoot.children.find((n) => n.tagName === 'BUTTON');
    assert.ok(triggerBtn, 'trigger button must exist in shadow root');
    assert.ok(
      triggerBtn.children.length > 0,
      'delayed reconcile mount must populate trigger button content instead of leaving an empty pill'
    );

    win[UNMOUNT_HOOK_NAME]?.();
  } finally {
    globalThis.setTimeout = origSetTimeout;
    globalThis.clearTimeout = origClearTimeout;
  }
});

test('delayed reconcile mount in idle icon mode renders logo SVG and is-icon class without needing a new update push', () => {
  const { MockNode, doc, win } = createMiniDom();
  doc.createElementNS = (_ns, tag) => new MockNode(tag);
  const origSetTimeout = globalThis.setTimeout;
  const origClearTimeout = globalThis.clearTimeout;
  const timers = createFakeTimerHarness();
  globalThis.setTimeout = timers.setTimer;
  globalThis.clearTimeout = timers.clearTimer;

  const script = buildInjectScript({
    origin: 'antigravity',
    hostId: 'antigravity_desktop',
    snapshot: { origin: 'antigravity', active_count: 0, runs: [] },
    config: { capsule: { enabled: true, idle_mode: 'icon' }, appearance: { language: 'zh-CN' } },
  });

  try {
    new Function('window', 'document', script)(win, doc);
    assert.equal(win.__castrunOverlayState?.mounted, false);

    // usage-monitor peer renders lazily in top main titlebar
    const bar = new MockNode('div');
    bar.className = 'agy-layout-vars flex items-center justify-end shrink-0';
    bar.getBoundingClientRect = () => ({ left: 820, right: 1268, top: 6, bottom: 32, width: 448, height: 26 });
    const usagePeer = new MockNode('div');
    usagePeer.id = 'ag-usage-monitor-capsule';
    usagePeer.getBoundingClientRect = () => ({ left: 1120, right: 1220, top: 6, bottom: 32, width: 100, height: 26 });
    bar.appendChild(usagePeer);
    doc.body.appendChild(bar);
    doc._registerSelector('#ag-usage-monitor-capsule', usagePeer);

    timers.advanceBy(500);
    const host = doc.getElementById(ROOT_ELEMENT_ID);
    assert.ok(host, 'host should mount next to usage-monitor peer on reconcile');
    assert.equal(host.style.display, 'inline-flex');
    const triggerBtn = host.shadowRoot.children.find((n) => n.tagName === 'BUTTON');
    assert.ok(triggerBtn, 'trigger button must exist');
    assert.ok(
      String(triggerBtn.className || '').includes('is-icon'),
      'idle icon mode must apply is-icon class after delayed reconcile mount'
    );
    assert.ok(
      triggerBtn.children.length > 0,
      'idle icon mode must render logo SVG inside trigger button after delayed reconcile mount'
    );

    win[UNMOUNT_HOOK_NAME]?.();
  } finally {
    globalThis.setTimeout = origSetTimeout;
    globalThis.clearTimeout = origClearTimeout;
  }
});

test('revealHostPanel ignores Overview overlay, recognizes data-side-panel-open, and does not toggle-close an expanded slow Base UI plugins menu', async () => {
  const script = buildInjectScript({
    origin: 'antigravity',
    hostId: 'antigravity_desktop',
    snapshot: { origin: 'antigravity', active_count: 0, language: 'zh-CN' },
    config: { enabled: true, idle_mode: 'icon', position: 'auto', appearance: { language: 'zh-CN' } },
  });

  const { MockNode, doc, win } = createMiniDom();
  let toggled = false;
  let pluginsMenuOpen = false;
  let pluginsClickCount = 0;
  let menuItemReady = false;
  let castRunClicked = false;

  // Overview floating overlay (must NOT be misidentified as the right aux sidebar!)
  const overviewOverlay = new MockNode('div');
  overviewOverlay.setAttribute('data-testid', 'overview-panel-host-sibling');
  overviewOverlay.setAttribute('aria-label', '概览');
  overviewOverlay.getBoundingClientRect = () => ({ left: 1468, top: 52, width: 320, height: 250, right: 1788, bottom: 302 });

  const toggleBtn = new MockNode('button');
  toggleBtn.setAttribute('data-testid', 'toggle-aux-sidebar');
  toggleBtn.getBoundingClientRect = () => ({ left: 1764, top: 6, width: 28, height: 28, right: 1792, bottom: 34 });

  const sidePanelOpenEl = new MockNode('div');
  sidePanelOpenEl.setAttribute('data-side-panel-open', 'false');
  sidePanelOpenEl.getBoundingClientRect = () => ({ left: 1050, top: 0, width: 750, height: 1067, right: 1800, bottom: 1067 });

  const pluginsBtn = new MockNode('button');
  pluginsBtn.setAttribute('data-testid', 'new-tab-card-extensions');
  pluginsBtn.setAttribute('aria-haspopup', 'menu');
  pluginsBtn.setAttribute('aria-expanded', 'false');
  pluginsBtn.textContent = '插件';
  pluginsBtn.getBoundingClientRect = () => ({ left: 1137, top: 288, width: 576, height: 32, right: 1713, bottom: 320 });

  // Simulate Base UI toggle behavior where clicking again closes the popup,
  // and the CastRun MCP app menu item loads lazily (~350ms after opening).
  const togglePluginsPopup = () => {
    pluginsClickCount += 1;
    pluginsMenuOpen = !pluginsMenuOpen;
    pluginsBtn.setAttribute('aria-expanded', pluginsMenuOpen ? 'true' : 'false');
    if (pluginsMenuOpen) {
      pluginsBtn.setAttribute('data-popup-open', '');
      setTimeout(() => {
        if (pluginsMenuOpen) menuItemReady = true;
      }, 350);
    } else {
      pluginsBtn.removeAttribute('data-popup-open');
      menuItemReady = false;
    }
  };
  pluginsBtn.click = togglePluginsPopup;
  pluginsBtn.dispatchEvent = (ev) => {
    if (ev && (ev.type === 'pointerdown' || (ev.type === 'keydown' && ev.key === 'Enter'))) {
      togglePluginsPopup();
    }
  };

  const castRunItem = new MockNode('div');
  castRunItem.setAttribute('role', 'menuitem');
  castRunItem.setAttribute('data-testid', 'plugins-submenu-mcp-app-item');
  castRunItem.textContent = 'CastRun';
  castRunItem.getBoundingClientRect = () => ({ left: 1143, top: 417, width: 188, height: 32, right: 1331, bottom: 449 });
  castRunItem.click = () => { castRunClicked = true; };

  sidePanelOpenEl.querySelector = (sel) => (toggled && sel.includes('new-tab-card-extensions') ? pluginsBtn : null);
  sidePanelOpenEl.querySelectorAll = () => (toggled ? [pluginsBtn] : []);

  toggleBtn.click = () => {
    toggled = true;
    sidePanelOpenEl.setAttribute('data-side-panel-open', 'true');
  };

  const origQuerySelector = doc.querySelector.bind(doc);
  doc.querySelector = (sel) => {
    if (sel === '[data-side-panel-open], [data-aux-pane-open]') return sidePanelOpenEl;
    if (sel === '[data-side-panel-open="true"], [data-aux-pane-open="true"]') return toggled ? sidePanelOpenEl : null;
    if (sel === '[data-side-panel-open="true"]') return toggled ? sidePanelOpenEl : null;
    if (sel === '[data-testid="toggle-aux-sidebar"]') return toggleBtn;
    if (sel.includes('概览')) return overviewOverlay;
    return origQuerySelector(sel);
  };
  doc.querySelectorAll = (sel) => {
    if (pluginsMenuOpen && menuItemReady && sel === '[data-testid="plugins-submenu-mcp-app-item"]') {
      return [castRunItem];
    }
    return [];
  };

  const runner = new Function('window', 'document', script);
  runner(win, doc);

  const res = await win[REVEAL_HOOK_NAME]({ origin: 'antigravity' });
  assert.deepEqual(res, { ok: true, mode: 'aux_plugins_menu' });
  assert.equal(toggled, true, 'must toggle right aux sidebar even when Overview overlay is visible');
  assert.equal(pluginsClickCount, 1, 'must NOT click expanded Base UI plugins button a second time');
  assert.equal(castRunClicked, true, 'must click CastRun menu item once it finishes loading');
  win[UNMOUNT_HOOK_NAME]();
});

test('resolveAnchorPlacement keeps main titlebar mounted when left and right sidebars narrow it below 50% vw while still rejecting right aux pane bars', () => {
  const { MockNode, doc, win } = createMiniDom();
  win.innerWidth = 1800;
  win.innerHeight = 1067;

  const sidebarSplit = new MockNode('div');
  sidebarSplit.setAttribute('data-testid', 'sidebar-split');
  const leftNav = new MockNode('div');
  const leftSash = new MockNode('div');
  leftSash.setAttribute('data-split-sash', 'true');
  leftSash.getBoundingClientRect = () => ({ left: 269, right: 270, top: 0, bottom: 1067, width: 1, height: 1067 });

  const split = new MockNode('div');
  split.setAttribute('data-testid', 'aux-pane-split');

  // Main conversation column narrowed to 779px (43.3% of 1800px) when 270px left + 750px right sidebars are open
  const mainCol = new MockNode('div');
  const mainTitlebar = new MockNode('div');
  mainTitlebar.className = 'flex w-full min-w-0 items-center justify-between @container/titlebar';
  mainTitlebar.getBoundingClientRect = () => ({ left: 270, right: 1049, top: 0, bottom: 40, width: 779, height: 40 });
  const mainToolbar = new MockNode('div');
  mainToolbar.setAttribute('data-testid', 'pane-titlebar-toolbar');
  mainToolbar.getBoundingClientRect = () => ({ left: 707, right: 1049, top: 6, bottom: 34, width: 342, height: 28 });
  const usagePeer = new MockNode('div');
  usagePeer.id = 'ag-usage-monitor-capsule';
  usagePeer.getBoundingClientRect = () => ({ left: 707, right: 844, top: 6, bottom: 34, width: 137, height: 28 });
  mainToolbar.appendChild(usagePeer);
  mainTitlebar.appendChild(mainToolbar);
  mainCol.appendChild(mainTitlebar);

  const sash = new MockNode('div');
  sash.setAttribute('data-split-sash', 'true');
  sash.getBoundingClientRect = () => ({ left: 1049, right: 1050, top: 0, bottom: 1067, width: 1, height: 1067 });

  // Right aux sidebar (750px wide) containing a decoy titlebar
  const rightPane = new MockNode('div');
  rightPane.setAttribute('data-side-panel-open', 'true');
  const rightTitlebar = new MockNode('div');
  rightTitlebar.className = 'flex @container/titlebar';
  rightTitlebar.getBoundingClientRect = () => ({ left: 1050, right: 1800, top: 0, bottom: 40, width: 750, height: 40 });
  rightPane.appendChild(rightTitlebar);

  split.appendChild(mainCol);
  split.appendChild(sash);
  split.appendChild(rightPane);
  sidebarSplit.appendChild(leftNav);
  sidebarSplit.appendChild(leftSash);
  sidebarSplit.appendChild(split);
  doc.body.appendChild(sidebarSplit);

  doc.querySelectorAll = (sel) => {
    if (sel === '#ag-usage-monitor-capsule') return [usagePeer];
    if (sel === '[data-testid="aux-pane-split"] > [data-split-sash="true"]') return [sash];
    if (sel === '[data-split-sash="true"]') return [leftSash, sash];
    if (sel === '[data-testid="aux-pane-split"]') return [split];
    if (sel === '[class*="@container/titlebar"]') return [rightTitlebar, mainTitlebar];
    return [];
  };
  doc.querySelector = (sel) => doc.querySelectorAll(sel)[0] || null;

  const placement = resolveAnchorPlacement(doc, 'auto', {
    hostId: 'antigravity_desktop',
    win,
  });
  assert.equal(placement.strategy, 'relative_to_usage');
  assert.equal(placement.container, mainToolbar);
  assert.equal(placement.anchor, usagePeer);

  // Without usagePeer, must still pick mainTitlebar and ignore rightTitlebar
  doc.querySelectorAll = (sel) => {
    if (sel === '[data-testid="aux-pane-split"] > [data-split-sash="true"]') return [sash];
    if (sel === '[data-split-sash="true"]') return [leftSash, sash];
    if (sel === '[data-testid="aux-pane-split"]') return [split];
    if (sel === '[class*="@container/titlebar"]') return [rightTitlebar, mainTitlebar];
    return [];
  };
  const barPlacement = resolveAnchorPlacement(doc, 'auto', {
    hostId: 'antigravity_desktop',
    win,
  });
  assert.equal(barPlacement.strategy, 'titlebar_container');
  assert.notEqual(barPlacement.container, rightTitlebar);
});

test('revealHostPanel waits for sliding side panel width and never clicks breadcrumb or close buttons containing Castrun', async () => {
  const script = buildInjectScript({
    origin: 'antigravity',
    hostId: 'antigravity_desktop',
    snapshot: { origin: 'antigravity', active_count: 0, language: 'zh-CN' },
    config: { enabled: true, idle_mode: 'icon', position: 'auto', appearance: { language: 'zh-CN' } },
  });

  const { MockNode, doc, win } = createMiniDom();
  let toggled = false;
  let panelWidth = 0;
  let breadcrumbClicked = false;
  let closeCastRunClicked = false;
  let pluginsOpened = false;
  let castRunMenuClicked = false;

  const breadcrumb = new MockNode('span');
  breadcrumb.setAttribute('data-testid', 'breadcrumb-segment');
  breadcrumb.setAttribute('role', 'button');
  breadcrumb.setAttribute('aria-label', '对话：Antigravity Desktop Castrun 胶囊不见了');
  breadcrumb.textContent = 'Antigravity Desktop Castrun 胶囊不见了';
  breadcrumb.getBoundingClientRect = () => ({ left: 473, top: 6, width: 265, height: 28, right: 738, bottom: 34 });
  breadcrumb.click = () => { breadcrumbClicked = true; };

  const closeCastRunBtn = new MockNode('button');
  closeCastRunBtn.setAttribute('aria-label', '关闭“CastRun”');
  closeCastRunBtn.getBoundingClientRect = () => ({ left: 1120, top: 10, width: 19, height: 19, right: 1139, bottom: 29 });
  closeCastRunBtn.click = () => { closeCastRunClicked = true; };

  const toggleBtn = new MockNode('button');
  toggleBtn.setAttribute('data-testid', 'toggle-aux-sidebar');
  toggleBtn.getBoundingClientRect = () => ({ left: 1764, top: 6, width: 28, height: 28, right: 1792, bottom: 34 });

  const sidePanelEl = new MockNode('div');
  sidePanelEl.setAttribute('data-side-panel-open', 'false');
  sidePanelEl.getBoundingClientRect = () => ({ left: 1050, top: 0, width: panelWidth, height: 1067, right: 1050 + panelWidth, bottom: 1067 });

  const sideStrip = new MockNode('div');
  sideStrip.setAttribute('data-side-panel-strip', 'true');
  sideStrip.querySelectorAll = () => [closeCastRunBtn];

  const pluginsBtn = new MockNode('button');
  pluginsBtn.setAttribute('data-testid', 'new-tab-card-extensions');
  pluginsBtn.setAttribute('aria-haspopup', 'menu');
  pluginsBtn.setAttribute('aria-expanded', 'false');
  pluginsBtn.textContent = '插件';
  pluginsBtn.getBoundingClientRect = () => ({ left: 1139, top: 288, width: 576, height: 32, right: 1715, bottom: 320 });
  pluginsBtn.click = () => {
    pluginsOpened = true;
    pluginsBtn.setAttribute('aria-expanded', 'true');
    pluginsBtn.setAttribute('data-popup-open', '');
  };

  const castRunMenuItem = new MockNode('div');
  castRunMenuItem.setAttribute('role', 'menuitem');
  castRunMenuItem.setAttribute('data-testid', 'plugins-submenu-mcp-app-item');
  castRunMenuItem.textContent = 'CastRun';
  castRunMenuItem.getBoundingClientRect = () => ({ left: 1143, top: 417, width: 188, height: 32, right: 1331, bottom: 449 });
  castRunMenuItem.click = () => { castRunMenuClicked = true; };

  sidePanelEl.querySelector = (sel) => {
    if (sel === '[data-side-panel-strip="true"]') return sideStrip;
    if (sel.includes('new-tab-card-extensions')) return panelWidth >= 120 ? pluginsBtn : null;
    return null;
  };
  sidePanelEl.querySelectorAll = () => [breadcrumb, closeCastRunBtn, pluginsBtn];

  toggleBtn.click = () => {
    toggled = true;
    sidePanelEl.setAttribute('data-side-panel-open', 'true');
    // Simulate 500ms slide-in starting at width=0 for the first 100ms
    setTimeout(() => {
      panelWidth = 750;
    }, 100);
  };

  const origQuerySelector = doc.querySelector.bind(doc);
  doc.querySelector = (sel) => {
    if (sel === '[data-side-panel-open], [data-aux-pane-open]') return sidePanelEl;
    if (sel === '[data-side-panel-open="true"], [data-aux-pane-open="true"]') return toggled ? sidePanelEl : null;
    if (sel === '[data-testid="toggle-aux-sidebar"]') return toggleBtn;
    return origQuerySelector(sel);
  };
  doc.querySelectorAll = (sel) => {
    if (pluginsOpened && sel === '[data-testid="plugins-submenu-mcp-app-item"]') return [castRunMenuItem];
    return [];
  };

  const runner = new Function('window', 'document', script);
  runner(win, doc);

  const res = await win[REVEAL_HOOK_NAME]({ origin: 'antigravity' });
  assert.deepEqual(res, { ok: true, mode: 'aux_plugins_menu' });
  assert.equal(breadcrumbClicked, false, 'must never click conversation breadcrumb containing Castrun');
  assert.equal(closeCastRunClicked, false, 'must never click close button for CastRun tab');
  assert.equal(castRunMenuClicked, true, 'must open CastRun from plugins menu after side panel slides in');
  win[UNMOUNT_HOOK_NAME]();
});

test('nested iframe and non-HTML document guards reject mounting with zero DOM residue', () => {
  const script = buildInjectScript({
    origin: 'antigravity',
    hostId: 'antigravity_desktop',
    snapshot: { origin: 'antigravity', active_count: 0 },
    config: { enabled: true, appearance: { language: 'zh-CN' } },
  });

  // 1. Subframe guard: window !== window.top
  {
    const { MockNode, doc, win } = createMiniDom();
    attachDefaultTitlebar(doc, MockNode);
    win.top = {};
    new Function('window', 'document', script)(win, doc);
    try {
      assert.equal(doc.getElementById(ROOT_ELEMENT_ID), null);
      assert.equal(doc.getElementById(PORTAL_ELEMENT_ID), null);
      assert.equal(win.__castrunOverlayState?.mounted, false);
      assert.equal(win.__castrunOverlayState?.strategy, 'unmounted_wait');
      assert.equal(win.__castrunOverlayState?.reason, 'subframe');
    } finally {
      win[UNMOUNT_HOOK_NAME]?.();
    }
  }

  // 2. Non-HTML document guard: contentType === 'application/json'
  {
    const { MockNode, doc, win } = createMiniDom();
    attachDefaultTitlebar(doc, MockNode);
    doc.contentType = 'application/json';
    new Function('window', 'document', script)(win, doc);
    try {
      assert.equal(doc.getElementById(ROOT_ELEMENT_ID), null);
      assert.equal(doc.getElementById(PORTAL_ELEMENT_ID), null);
      assert.equal(win.__castrunOverlayState?.mounted, false);
      assert.equal(win.__castrunOverlayState?.strategy, 'unmounted_wait');
      assert.equal(win.__castrunOverlayState?.reason, 'non_html_document');
    } finally {
      win[UNMOUNT_HOOK_NAME]?.();
    }
  }

  // 3. Plain-file <pre> viewer guard
  {
    const { MockNode, doc, win } = createMiniDom();
    const pre = new MockNode('pre');
    pre.textContent = '{"name":"sample-app"}';
    doc.body.appendChild(pre);
    new Function('window', 'document', script)(win, doc);
    try {
      assert.equal(doc.getElementById(ROOT_ELEMENT_ID), null);
      assert.equal(doc.getElementById(PORTAL_ELEMENT_ID), null);
      assert.equal(win.__castrunOverlayState?.mounted, false);
      assert.equal(win.__castrunOverlayState?.reason, 'plain_file_view');
    } finally {
      win[UNMOUNT_HOOK_NAME]?.();
    }
  }
});

test('peer capsule blacklist guard refuses peers inside auxiliarybar, sidebar, or non-top regions', () => {
  const { MockNode, doc, win } = createMiniDom();

  // 1. Peer inside .part.auxiliarybar
  const auxBar = new MockNode('div');
  auxBar.className = 'part auxiliarybar';
  const auxParent = new MockNode('div');
  auxParent.getBoundingClientRect = () => ({ left: 960, right: 1260, top: 6, bottom: 30, width: 300, height: 24 });
  const peerInAux = new MockNode('div');
  peerInAux.id = 'ag-usage-monitor-capsule';
  peerInAux.getBoundingClientRect = () => ({ left: 1000, right: 1100, top: 6, bottom: 30, width: 100, height: 24 });
  auxParent.appendChild(peerInAux);
  auxBar.appendChild(auxParent);
  doc.body.appendChild(auxBar);

  // 2. Peer inside .part.sidebar
  const sideBar = new MockNode('div');
  sideBar.className = 'part sidebar';
  const sideParent = new MockNode('div');
  sideParent.getBoundingClientRect = () => ({ left: 10, right: 260, top: 6, bottom: 30, width: 250, height: 24 });
  const peerInSide = new MockNode('div');
  peerInSide.id = 'usage-monitor-capsule-root';
  peerInSide.getBoundingClientRect = () => ({ left: 40, right: 140, top: 6, bottom: 30, width: 100, height: 24 });
  sideParent.appendChild(peerInSide);
  sideBar.appendChild(sideParent);
  doc.body.appendChild(sideBar);

  // 3. Peer outside topbar geometry (top = 180)
  const lowerWrap = new MockNode('div');
  lowerWrap.getBoundingClientRect = () => ({ left: 800, right: 1200, top: 176, bottom: 208, width: 400, height: 32 });
  const peerLower = new MockNode('div');
  peerLower.className = 'wm-capsule-host';
  peerLower.getBoundingClientRect = () => ({ left: 900, right: 1020, top: 180, bottom: 204, width: 120, height: 24 });
  lowerWrap.appendChild(peerLower);
  doc.body.appendChild(lowerWrap);

  doc.querySelectorAll = (sel) => {
    if (sel === '#ag-usage-monitor-capsule') return [peerInAux];
    if (sel === '#usage-monitor-capsule-root') return [peerInSide];
    if (sel === '.wm-capsule-host') return [peerLower];
    return [];
  };
  doc.querySelector = (sel) => doc.querySelectorAll(sel)[0] || null;

  const rejected = resolveAnchorPlacement(doc, 'auto', { hostId: 'antigravity_desktop', win });
  assert.equal(rejected.strategy, 'unmounted_wait');
  assert.equal(rejected.container, null);
});

test('vm.runInNewContext executes buildInjectScript({ hostId: antigravity_desktop }) with zero ReferenceError across preview-only and main-titlebar states', () => {
  const { MockNode, doc, win } = createMiniDom();
  doc.createElementNS = (_ns, tag) => new MockNode(tag);
  const timers = createFakeTimerHarness();

  // Right-side plan.json preview pane only at startup
  const previewPane = new MockNode('div');
  previewPane.setAttribute('data-testid', 'file-viewer');
  const previewTitlebar = new MockNode('div');
  previewTitlebar.className = 'flex @container/titlebar';
  previewTitlebar.getBoundingClientRect = () => ({ left: 840, right: 1280, top: 40, bottom: 74, width: 440, height: 34 });
  const previewToolbar = new MockNode('div');
  previewToolbar.setAttribute('data-testid', 'pane-titlebar-toolbar');
  previewToolbar.getBoundingClientRect = () => ({ left: 1120, right: 1272, top: 44, bottom: 70, width: 152, height: 26 });
  previewTitlebar.appendChild(previewToolbar);
  previewTitlebar.querySelector = (sel) => (sel.includes('pane-titlebar-toolbar') ? previewToolbar : null);
  previewPane.appendChild(previewTitlebar);
  doc.body.appendChild(previewPane);

  let mainTitlebar = null;
  let mainToolbar = null;
  doc.querySelectorAll = (sel) => {
    if (sel === '[class*="@container/titlebar"]') {
      return mainTitlebar ? [previewTitlebar, mainTitlebar] : [previewTitlebar];
    }
    return [];
  };
  doc.querySelector = (sel) => doc.querySelectorAll(sel)[0] || null;

  const script = buildInjectScript({
    hostId: 'antigravity_desktop',
    origin: 'antigravity',
    snapshot: { origin: 'antigravity', active_count: 1, completed_tasks: 1, total_tasks: 2 },
    config: { enabled: true, appearance: { language: 'zh-CN' } },
  });

  const sandbox = {
    window: win,
    document: doc,
    navigator: { language: 'zh-CN', languages: ['zh-CN'] },
    setTimeout: timers.setTimer,
    clearTimeout: timers.clearTimer,
    URLSearchParams,
    console,
  };
  sandbox.globalThis = sandbox;
  sandbox.self = sandbox;
  win.top = win;
  win.navigator = sandbox.navigator;

  const initialState = vm.runInNewContext(script, sandbox);
  assert.equal(initialState.mounted, false);
  assert.equal(initialState.strategy, 'unmounted_wait');
  assert.equal(doc.getElementById(ROOT_ELEMENT_ID), null);
  assert.equal(doc.getElementById(PORTAL_ELEMENT_ID), null);
  assert.equal(typeof win[UPDATE_HOOK_NAME], 'function');

  // Now mount top main titlebar and trigger reconcile inside the isolated VM context
  mainTitlebar = new MockNode('div');
  mainTitlebar.className = 'flex @container/titlebar';
  mainTitlebar.getBoundingClientRect = () => ({ left: 0, right: 1280, top: 0, bottom: 38, width: 1280, height: 38 });
  const mainLeft = new MockNode('div');
  mainToolbar = new MockNode('div');
  mainToolbar.setAttribute('data-testid', 'pane-titlebar-toolbar');
  mainToolbar.getBoundingClientRect = () => ({ left: 940, right: 1268, top: 6, bottom: 32, width: 328, height: 26 });
  mainTitlebar.appendChild(mainLeft);
  mainTitlebar.appendChild(mainToolbar);
  mainTitlebar.querySelector = (sel) => (sel.includes('pane-titlebar-toolbar') ? mainToolbar : null);
  doc.body.appendChild(mainTitlebar);

  timers.advanceBy(500);
  const host = doc.getElementById(ROOT_ELEMENT_ID);
  assert.ok(host, 'host should mount into main toolbar inside VM context');
  assert.equal(host.parentNode, mainToolbar);
  assert.equal(previewToolbar.children.length, 0);
  assert.equal(win.__castrunOverlayState?.mounted, true);

  win[UNMOUNT_HOOK_NAME]();
  assert.equal(doc.getElementById(ROOT_ELEMENT_ID), null);
  assert.equal(doc.getElementById(PORTAL_ELEMENT_ID), null);
});

test('active capsule and hover card do not attribute historical finished failures to a healthy active run', () => {
  const snapshot = {
    origin: 'antigravity',
    active_count: 1,
    running_tasks: 2,
    queued_tasks: 2,
    completed_tasks: 0,
    failed_tasks: 0,
    total_tasks: 4,
    elapsed_seconds: 78,
    has_unread_failure: true,
    runs: [
      {
        run_id: 'run-healthy-active',
        run_name: 'sample-active-feature',
        status: 'running',
        completed_count: 0,
        task_count: 4,
        failed_count: 0,
        elapsed_seconds: 78,
        updated_at: '2026-12-29T08:00:00Z',
        active_tasks: [
          { task_id: 't1', role: 'builder', worker: 'antigravity', status: 'running', latest_title: 'tool: read_file' },
          { task_id: 't2', role: 'reviewer', worker: 'antigravity', status: 'running', latest_title: 'reviewing' },
        ],
      },
      {
        run_id: 'run-old-failed',
        run_name: 'old-broken-run',
        status: 'failed',
        completed_count: 1,
        task_count: 2,
        failed_count: 1,
        elapsed_seconds: 40,
        updated_at: '2026-12-29T07:30:00Z',
        active_tasks: [],
      },
    ],
    mini_office_agents: [
      { key: 'run-healthy-active:t1', run_id: 'run-healthy-active', task_id: 't1', role: 'builder', worker: 'antigravity', status: 'running', latest_title: 'tool: read_file' },
      { key: 'run-healthy-active:t2', run_id: 'run-healthy-active', task_id: 't2', role: 'reviewer', worker: 'antigravity', status: 'running', latest_title: 'reviewing' },
      { key: 'run-old-failed:t-err', run_id: 'run-old-failed', task_id: 't-err', role: 'qa', worker: 'antigravity', status: 'failed', latest_title: 'old error' },
    ],
  };

  const vmActive = computeCapsuleViewModel(snapshot, {
    enabled: true,
    language: 'zh-CN',
    slots: ['active_count', 'progress', 'elapsed', 'alert'],
  });
  assert.equal(vmActive.state, 'active');
  assert.equal(vmActive.tone, 'running');
  assert.equal(vmActive.badgeTone, 'active');
  assert.equal(vmActive.activeFailedCount, 0);
  assert.equal(vmActive.activeHasUnreadFailure, false);
  assert.equal(vmActive.hasUnreadFailure, true);
  assert.ok(!vmActive.segments.some((s) => s.tone === 'bad'), 'active pill must not render historical failure badge');
  assert.equal(vmActive.hoverBubble.mode, 'active');
  assert.equal(vmActive.hoverBubble.tone, 'running');
  assert.equal(vmActive.hoverBubble.badge, '⌨');
  assert.equal(vmActive.hoverBubble.title, 'sample-active-feature');
  assert.ok(
    !vmActive.hoverBubble.badges.some((b) => b.key === 'failed'),
    'hover card for healthy active run must not display historical failure badge'
  );
  assert.deepEqual(
    vmActive.hoverBubble.agents.map((a) => a.key),
    ['run-healthy-active:t1', 'run-healthy-active:t2'],
    'hover card agents must exclude finished historical failed run tasks'
  );

  // When the active run itself fails a task, both pill and hover card highlight the active run failure
  const activeWithOwnFailure = computeCapsuleViewModel(
    {
      ...snapshot,
      failed_tasks: 1,
      runs: [
        { ...snapshot.runs[0], failed_count: 1 },
        snapshot.runs[1],
      ],
    },
    { enabled: true, language: 'zh-CN', slots: ['active_count', 'progress', 'elapsed', 'alert'] }
  );
  assert.equal(activeWithOwnFailure.tone, 'failed');
  assert.equal(activeWithOwnFailure.badgeTone, 'bad');
  assert.equal(activeWithOwnFailure.activeFailedCount, 1);
  assert.ok(activeWithOwnFailure.segments.some((s) => s.tone === 'bad' && s.text.includes('1')));
  assert.equal(activeWithOwnFailure.hoverBubble.tone, 'failed');
  assert.equal(activeWithOwnFailure.hoverBubble.badge, '⚠');
  assert.ok(activeWithOwnFailure.hoverBubble.badges.some((b) => b.key === 'failed' && b.text.includes('1')));

  // When two runs are active and only the secondary active run has a failure, primary hover card stays healthy
  const multiActiveVm = computeCapsuleViewModel(
    {
      ...snapshot,
      active_count: 2,
      failed_tasks: 1,
      runs: [
        snapshot.runs[0],
        {
          run_id: 'run-second-active',
          run_name: 'secondary-active-run',
          status: 'running',
          completed_count: 0,
          task_count: 2,
          failed_count: 1,
          elapsed_seconds: 15,
          updated_at: '2026-12-29T08:01:00Z',
          active_tasks: [],
        },
      ],
    },
    { enabled: true, language: 'zh-CN', slots: ['active_count', 'progress', 'elapsed', 'alert'] }
  );
  assert.equal(multiActiveVm.tone, 'failed');
  assert.equal(multiActiveVm.hoverBubble.title, 'sample-active-feature');
  assert.equal(multiActiveVm.hoverBubble.tone, 'running');
  assert.equal(multiActiveVm.hoverBubble.badge, '⌨');
  assert.ok(!multiActiveVm.hoverBubble.badges.some((b) => b.key === 'failed'));

  // Once active runs finish and historical failure is still unacked, alert state shows the failed historical run
  const idleAlertVm = computeCapsuleViewModel(
    {
      ...snapshot,
      active_count: 0,
      running_tasks: 0,
      queued_tasks: 0,
      runs: [
        { ...snapshot.runs[0], status: 'completed', completed_count: 4 },
        snapshot.runs[1],
      ],
    },
    { enabled: true, language: 'zh-CN' }
  );
  assert.equal(idleAlertVm.state, 'alert');
  assert.equal(idleAlertVm.tone, 'failed');
  assert.equal(idleAlertVm.hoverBubble.mode, 'alert');
  assert.equal(idleAlertVm.hoverBubble.recentRuns[0].runId, 'run-old-failed');
});

test('capsule emits acknowledgeFailure RPC on click and syncs cross-window acknowledgement via update payload & initialOptions', () => {
  const failedSnapshot = {
    origin: 'antigravity',
    active_count: 0,
    failed_tasks: 0,
    has_unread_failure: true,
    runs: [
      {
        run_id: 'run-fail-sync',
        run_name: 'Broken Pipeline',
        status: 'failed',
        failed_count: 1,
        updated_at: '2026-12-29T08:00:00Z',
      },
    ],
  };
  const cfg = { enabled: true, idle_mode: 'label', appearance: { language: 'zh-CN' } };

  const runInDom = (script, dom) => {
    const fn = new Function('window', 'document', script);
    fn(dom.win, dom.doc);
  };

  const attachAntigravityDesktopTitlebar = (doc, MockNode) => {
    const titlebar = new MockNode('div');
    titlebar.className = 'flex @container/titlebar';
    titlebar.getBoundingClientRect = () => ({ left: 0, right: 1280, top: 0, bottom: 38, width: 1280, height: 38 });
    const toolbar = new MockNode('div');
    toolbar.setAttribute('data-testid', 'pane-titlebar-toolbar');
    toolbar.getBoundingClientRect = () => ({ left: 940, right: 1268, top: 6, bottom: 32, width: 328, height: 26 });
    titlebar.appendChild(toolbar);
    titlebar.querySelector = (sel) => (sel.includes('pane-titlebar-toolbar') ? toolbar : null);
    doc.body.appendChild(titlebar);
    doc.querySelectorAll = (sel) => (sel === '[class*="@container/titlebar"]' ? [titlebar] : []);
    doc.querySelector = (sel) => doc.querySelectorAll(sel)[0] || null;
  };

  // Window 1 (Antigravity Desktop): click acknowledges failure and emits RPC
  const rpcCalls = [];
  const dom1 = createMiniDom();
  attachAntigravityDesktopTitlebar(dom1.doc, dom1.MockNode);
  dom1.doc.createElementNS = (_ns, tag) => new dom1.MockNode(tag);
  dom1.win[RPC_BINDING_NAME] = (raw) => rpcCalls.push(JSON.parse(raw));
  runInDom(
    buildInjectScript({ hostId: 'antigravity_desktop', origin: 'antigravity', snapshot: failedSnapshot, config: cfg }),
    dom1
  );
  const host1 = dom1.doc.getElementById(ROOT_ELEMENT_ID);
  const trigger1 = host1.shadowRoot.children.find((el) => el.tagName === 'BUTTON');
  assert.ok(trigger1.classList.contains('tone-bad'));

  trigger1.dispatch('click');
  assert.equal(trigger1.classList.contains('tone-bad'), false);
  const ackRpc = rpcCalls.find((m) => m.action === 'acknowledgeFailure');
  assert.ok(ackRpc, 'clicking capsule must emit acknowledgeFailure RPC');
  assert.equal(ackRpc.origin, 'antigravity');
  assert.ok(ackRpc.failureSignature.includes('run-fail-sync'));

  const attachIdeWorkbenchTitlebar = (doc, MockNode) => {
    const wb = new MockNode('div');
    wb.className = 'monaco-workbench';
    const partTitlebar = new MockNode('div');
    partTitlebar.className = 'part titlebar';
    partTitlebar.getBoundingClientRect = () => ({ left: 0, right: 1280, top: 0, bottom: 35, width: 1280, height: 35 });
    const titlebarContainer = new MockNode('div');
    titlebarContainer.className = 'titlebar-container';
    const titlebar = new MockNode('div');
    titlebar.className = 'titlebar-right';
    titlebar.getBoundingClientRect = () => ({ left: 860, right: 1260, top: 0, bottom: 35, width: 400, height: 35 });
    titlebarContainer.appendChild(titlebar);
    partTitlebar.appendChild(titlebarContainer);
    wb.appendChild(partTitlebar);
    doc.body.appendChild(wb);
    doc._registerSelector('.monaco-workbench', wb);
    doc._registerSelector('.monaco-workbench .part.titlebar > .titlebar-container > .titlebar-right', titlebar);
    doc._registerSelector('.titlebar-right', titlebar);
  };

  // Window 2 (Antigravity IDE): initially shows red failure badge, then clears immediately when daemon broadcasts acknowledgedFailureSig with identical snapshot
  const dom2 = createMiniDom();
  attachIdeWorkbenchTitlebar(dom2.doc, dom2.MockNode);
  dom2.doc.createElementNS = (_ns, tag) => new dom2.MockNode(tag);
  runInDom(
    buildInjectScript({ hostId: 'antigravity_ide', origin: 'antigravity', snapshot: failedSnapshot, config: cfg }),
    dom2
  );
  const host2 = dom2.doc.getElementById(ROOT_ELEMENT_ID);
  const trigger2 = host2.shadowRoot.children.find((el) => el.tagName === 'BUTTON');
  assert.ok(trigger2.classList.contains('tone-bad'));

  dom2.win[UPDATE_HOOK_NAME]({
    snapshot: failedSnapshot,
    config: cfg,
    acknowledgedFailureSig: ackRpc.failureSignature,
  });
  assert.equal(trigger2.classList.contains('tone-bad'), false, 'peer window must clear failure badge on synced ack');

  // Window 3 (reloaded / newly mounted): initialOptions.acknowledgedFailureSig prevents stale failure re-appearing
  const dom3 = createMiniDom();
  attachIdeWorkbenchTitlebar(dom3.doc, dom3.MockNode);
  dom3.doc.createElementNS = (_ns, tag) => new dom3.MockNode(tag);
  runInDom(
    buildInjectScript({
      hostId: 'antigravity_ide',
      origin: 'antigravity',
      snapshot: failedSnapshot,
      config: cfg,
      acknowledgedFailureSig: ackRpc.failureSignature,
    }),
    dom3
  );
  const host3 = dom3.doc.getElementById(ROOT_ELEMENT_ID);
  const trigger3 = host3.shadowRoot.children.find((el) => el.tagName === 'BUTTON');
  assert.equal(trigger3.classList.contains('tone-bad'), false);

  dom1.win[UNMOUNT_HOOK_NAME]();
  dom2.win[UNMOUNT_HOOK_NAME]();
  dom3.win[UNMOUNT_HOOK_NAME]();
});
