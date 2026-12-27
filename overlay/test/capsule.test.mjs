import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

import {
  CAPSULE_MESSAGES,
  DEFAULT_CAPSULE_CONFIG,
  WORKER_COLORS,
  computeCapsuleViewModel,
  createHoverController,
  mapTaskStatusBubble,
  normalizeOverlayLocale,
  resolveAnchorPlacement,
  resolveOverlayLocale,
} from '../capsule-state.mjs';
import {
  buildLocalHandoff,
  clearLocalManifestCache,
  collectLocalCapsuleSnapshot,
} from '../local-store.mjs';
import {
  PORTAL_ELEMENT_ID,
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
    }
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

test('resolveAnchorPlacement handles usage-monitor coexistence, titlebar containers, and fixed fallback', () => {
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

  // Fallback fixed placement
  const bodyEl = { tagName: 'BODY' };
  const emptyDoc = { querySelector: () => null, body: bodyEl };
  const fallbackPlace = resolveAnchorPlacement(emptyDoc, 'auto');
  assert.equal(fallbackPlace.strategy, 'fixed_fallback');
  assert.equal(fallbackPlace.fixed, true);
  assert.equal(fallbackPlace.container, bodyEl);
  assert.equal(fallbackPlace.style.position, 'fixed');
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
  assert.match(script, /attachShadow/);
  assert.match(script, /360px/);
  assert.match(script, /38px/);
  assert.match(script, /打开完整面板/);
  assert.match(script, /已复制/);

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
  assert.ok(mountedHost, 'capsule root should be mounted');
  assert.ok(mountedHost.shadowRoot, 'capsule should use Shadow DOM');
  assert.equal(titlebar.children[0], mountedHost, 'auto position should insert before usage-monitor');
  assert.equal(titlebar.children[1], usageCapsule);
  assert.equal(typeof win[UPDATE_HOOK_NAME], 'function');
  assert.equal(typeof win[UNMOUNT_HOOK_NAME], 'function');

  // Trigger left-click -> emits openPanel RPC
  const triggerBtn = mountedHost.shadowRoot.children.find((n) => n.className.includes('cr-capsule'));
  assert.ok(triggerBtn, 'capsule trigger button should exist');
  triggerBtn.dispatch('click');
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
    ['2 running', '1/4', '1m30s', '⏸ Paused']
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

  const { doc, win } = createMiniDom();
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
    assert.ok(collectTexts(triggerBtn).includes('1 running'));

    // Open hover popover after 180ms
    triggerBtn.dispatch('mouseenter');
    timers.advanceBy(180);
    assert.ok(popoverEl.classList.contains('is-open'));
    let popTexts = collectTexts(popoverEl);
    assert.ok(popTexts.includes('Open Monitor ↗'));
    assert.ok(popTexts.includes('Coding'));
    assert.ok(popTexts.includes('Builder · Coding'));
    assert.ok(popTexts.includes('Pause writes'));
    assert.ok(popTexts.includes('Copy handoff'));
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
    assert.ok(collectTexts(triggerBtn).includes('1 运行中'));
    popTexts = collectTexts(popoverEl);
    assert.ok(popTexts.includes('打开完整面板 ↗'));
    assert.ok(popTexts.includes('敲代码'));
    assert.ok(popTexts.includes('一线搬砖侠 · 敲代码'));
    assert.ok(popTexts.includes('暂停写入'));
    assert.ok(popTexts.includes('复制交接'));
    assert.ok(popTexts.includes('取消'));
    assert.ok(popTexts.includes('确认终止?'));

    // Open context menu in zh-CN, then hot-switch back to en
    triggerBtn.dispatch('contextmenu', { clientX: 800, clientY: 30 });
    assert.ok(menuEl.classList.contains('is-open'));
    assert.deepEqual(collectTexts(menuEl), ['刷新状态', '暂停写入', '打开设置']);

    win[UPDATE_HOOK_NAME]({
      snapshot: {
        origin: 'cursor',
        language: 'en',
        active_count: 1,
        runs: [{ run_id: 'run-hot', status: 'running' }],
      },
      config: { enabled: true, appearance: { language: 'en' } },
    });
    assert.deepEqual(collectTexts(menuEl), ['Refresh status', 'Pause writes', 'Open settings']);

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

test('capsule auto-reanchors from fixed_fallback to delayed Antigravity toolbar, drops outer border, and uses 16px SVG settings icon', () => {
  const script = buildInjectScript({
    origin: 'antigravity',
    snapshot: {
      origin: 'antigravity',
      active_count: 0,
      language: 'zh-CN',
    },
    config: { enabled: true, idle_mode: 'icon', position: 'auto', appearance: { language: 'zh-CN' } },
  });

  // 1. Borderless capsule trigger CSS & 16px SVG icon button CSS
  assert.match(script, /\.cr-capsule\s*\{[^}]*border:\s*none;/);
  assert.equal(/\.cr-capsule\.tone-(?:active|warn|bad)\s*\{[^}]*border-color:/.test(script), false);
  assert.match(script, /\.cr-icon-btn svg\s*\{[^}]*width:\s*16px;[^}]*height:\s*16px;/);

  // 2. resolveAnchorPlacement prioritizes visible pane-titlebar-toolbar and skips hidden 0x0 containers
  const hiddenToolbar = {
    id: 'hidden-toolbar',
    getBoundingClientRect: () => ({ width: 0, height: 0 }),
  };
  const visibleToolbar = {
    id: 'visible-toolbar',
    getBoundingClientRect: () => ({ width: 378, height: 28 }),
  };
  const docWithHiddenAndVisible = {
    querySelectorAll: (sel) =>
      sel === '[data-testid="pane-titlebar-toolbar"]' ? [hiddenToolbar, visibleToolbar] : [],
    querySelector: () => null,
  };
  const visiblePlace = resolveAnchorPlacement(docWithHiddenAndVisible, 'auto');
  assert.equal(visiblePlace.strategy, 'titlebar_container');
  assert.equal(visiblePlace.selector, '[data-testid="pane-titlebar-toolbar"]');
  assert.equal(visiblePlace.container, visibleToolbar);

  // 3. Runtime auto-reanchor from fixed_fallback -> pane-titlebar-toolbar -> before usage-monitor peer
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

    const host = doc.getElementById(ROOT_ELEMENT_ID);
    assert.ok(host);
    // Initially falls back to body fixed placement because React titlebar has not mounted yet
    assert.equal(host.parentNode, doc.body);
    assert.equal(host.style.position, 'fixed');

    // Antigravity Desktop toolbar renders lazily
    const toolbar = new MockNode('div');
    toolbar.setAttribute('data-testid', 'pane-titlebar-toolbar');
    const existingBtn = new MockNode('button');
    toolbar.appendChild(existingBtn);
    doc.body.appendChild(toolbar);
    doc._registerSelector('[data-testid="pane-titlebar-toolbar"]', toolbar);

    // Fast reconcile tick (350ms) re-anchors into toolbar without needing a new snapshot push
    timers.advanceBy(350);
    assert.equal(host.parentNode, toolbar);
    assert.equal(host.style.position, '');
    assert.equal(toolbar.children[0], host);

    // usage-monitor peer mounts later; idle reconcile tick (1500ms) re-anchors before it
    const usagePeer = new MockNode('div');
    usagePeer.id = 'ag-usage-monitor-capsule';
    toolbar.appendChild(usagePeer);
    doc._registerSelector('#ag-usage-monitor-capsule', usagePeer);

    timers.advanceBy(1500);
    assert.equal(host.parentNode, toolbar);
    assert.equal(host.nextSibling, usagePeer);

    // Hover popover renders a 16x16 SVG gear icon inside .cr-icon-btn (no tiny '⚙' glyph)
    const portalHost = doc.getElementById(PORTAL_ELEMENT_ID);
    assert.ok(portalHost, 'portal host should exist on document.body');
    assert.equal(portalHost.parentNode, doc.body, 'portal must stay on body even after trigger anchors into titlebar');
    assert.equal(portalHost.getAttribute('data-theme'), host.getAttribute('data-theme'));
    const triggerBtn = findByClass(host.shadowRoot, 'cr-capsule');
    const popoverEl = findByClass(portalHost.shadowRoot, 'cr-popover');
    triggerBtn.dispatch('mouseenter');
    timers.advanceBy(180);
    assert.ok(popoverEl.classList.contains('is-open'));
    const settingsBtn = findByClass(popoverEl, 'cr-icon-btn');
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
});

test('buildInjectScript forwards Antigravity Desktop workspace hints (conversationId, projectId, projectLabel) on openPanel/openSettings RPC', () => {
  const script = buildInjectScript({
    origin: 'antigravity',
    snapshot: { origin: 'antigravity', active_count: 0, language: 'zh-CN' },
    config: { enabled: true, idle_mode: 'icon', position: 'auto', appearance: { language: 'zh-CN' } },
  });

  const { MockNode, doc, win } = createMiniDom();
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
  assert.equal(needsInputWins.label, '❓ 4 待回复');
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
    assert.equal(vm.label, '❓ 1 needs you');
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
  assert.equal(legacyVm.label, '❓ 3 待回复');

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
    assert.equal(triggerBtn.title, 'CastRun · 2 待回复');
    assert.ok(collectTexts(triggerBtn).includes('❓ 2 待回复'));

    const dot = findAllByClass(triggerBtn, 'cr-dot')[0];
    assert.ok(dot, 'amber dot should exist');
    assert.ok(dot.classList.contains('tone-needs-input'));
    assert.ok(dot.classList.contains('is-pulsing'), 'dot should pulse when reduced_motion is not active');

    // Hover opens popover with top needs-input summary section
    triggerBtn.dispatch('mouseenter');
    timers.advanceBy(180);
    assert.ok(popoverEl.classList.contains('is-open'));

    const niSection = findAllByClass(popoverEl, 'cr-needs-input-section')[0];
    assert.ok(niSection, 'needs-input summary section should render in popover');
    // Section is placed right after header (index 1 in popoverEl.children)
    assert.equal(popoverEl.children[1], niSection);
    const niTexts = collectTexts(niSection);
    assert.ok(niTexts.includes('需要你拍板'));
    assert.ok(niTexts.includes('Choose Option A or Option B?'));
    assert.ok(niTexts.includes('去回复 ↗'));

    // Click first needs-input item -> emits openPanel with runId + taskId
    const items = findAllByClass(niSection, 'cr-needs-input-item');
    assert.equal(items.length, 2);
    items[0].dispatch('click');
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
    assert.ok(collectTexts(triggerBtn).includes('❓ 2 needs you'));
    assert.equal(triggerBtn.title, 'CastRun · 2 needs you');

    win[UNMOUNT_HOOK_NAME]();
  } finally {
    globalThis.setTimeout = origSetTimeout;
    globalThis.clearTimeout = origClearTimeout;
  }
});
