import test from 'node:test';
import assert from 'node:assert/strict';

import { CAPSULE_SPRITES } from '../capsule-sprites.mjs';
import {
  CHAR_SPRITE_KEYS,
  MINI_OFFICE_HEIGHT,
  MINI_OFFICE_WIDTH,
  assignSpriteVariantKey,
  computeMiniOfficeStageModel,
  createMiniOfficeRenderer,
  inferAgentActivity,
} from '../capsule-mini-office.mjs';

const LEGACY_ROLE_ALIASES = ['scout', 'planner', 'builder', 'qa', 'chief', 'reviewer'];
const VARIANT_KEYS = LEGACY_ROLE_ALIASES.flatMap((role) => [`${role}_0`, `${role}_1`, `${role}_2`]);
const PROP_KEYS = [
  'desk_front',
  'monitor_off',
  'monitor_on_1',
  'monitor_on_2',
  'monitor_on_3',
  'coffee_machine_1',
  'coffee_machine_2',
  'coffee_machine_3',
  'window_day',
  'window_night',
  'desk_lamp_off',
  'desk_lamp_on',
  'plant',
  'sofa_front',
];

function createMockCanvas({ dpr = 1 } = {}) {
  const ops = [];
  let fillStyle = '';
  let globalAlpha = 1;
  let font = '';
  let imageSmoothingEnabled = true;

  const ctx = {
    get fillStyle() { return fillStyle; },
    set fillStyle(val) { fillStyle = val; },
    get globalAlpha() { return globalAlpha; },
    set globalAlpha(val) { globalAlpha = val; },
    get font() { return font; },
    set font(val) { font = val; },
    get imageSmoothingEnabled() { return imageSmoothingEnabled; },
    set imageSmoothingEnabled(val) { imageSmoothingEnabled = val; },
    save() { ops.push({ op: 'save' }); },
    restore() { ops.push({ op: 'restore' }); },
    translate(x, y) { ops.push({ op: 'translate', x, y }); },
    scale(x, y) { ops.push({ op: 'scale', x, y }); },
    setTransform(a, b, c, d, e, f) { ops.push({ op: 'setTransform', a, b, c, d, e, f }); },
    clearRect(x, y, w, h) { ops.push({ op: 'clearRect', x, y, w, h }); },
    fillRect(x, y, w, h) { ops.push({ op: 'fillRect', x, y, w, h, fillStyle, globalAlpha }); },
    fillText(text, x, y) { ops.push({ op: 'fillText', text: String(text), x, y, fillStyle, font }); },
    measureText(text) { return { width: String(text).length * 5.5 }; },
    drawImage(img, ...args) { ops.push({ op: 'drawImage', key: img?.key || null, args }); },
  };

  const canvas = {
    width: MINI_OFFICE_WIDTH * dpr,
    height: MINI_OFFICE_HEIGHT * dpr,
    getContext(type) {
      return type === '2d' ? ctx : null;
    },
  };

  return { canvas, ctx, ops };
}

function createFakeSprites() {
  const sprites = {};
  for (const key of Object.keys(CAPSULE_SPRITES)) {
    sprites[key] = { key, complete: true, width: 48, height: 32 };
  }
  return sprites;
}

function createFakeRafHarness() {
  let nextId = 1;
  const callbacks = new Map();
  const canceledIds = [];
  let requestCalls = 0;

  const origRaf = globalThis.requestAnimationFrame;
  const origCancel = globalThis.cancelAnimationFrame;

  globalThis.requestAnimationFrame = (fn) => {
    requestCalls += 1;
    const id = nextId++;
    callbacks.set(id, fn);
    return id;
  };
  globalThis.cancelAnimationFrame = (id) => {
    canceledIds.push(id);
    callbacks.delete(id);
  };

  function flushNext(nowMs) {
    const first = callbacks.entries().next();
    if (first.done) return false;
    const [id, fn] = first.value;
    callbacks.delete(id);
    fn(nowMs);
    return true;
  }

  function restore() {
    globalThis.requestAnimationFrame = origRaf;
    globalThis.cancelAnimationFrame = origCancel;
  }

  return {
    flushNext,
    restore,
    get pendingCount() { return callbacks.size; },
    get requestCalls() { return requestCalls; },
    get canceledCount() { return canceledIds.length; },
  };
}

test('CAPSULE_SPRITES exports frozen 18 role variants, legacy 6 aliases, gitcat, and all furniture/props', () => {
  assert.equal(Object.isFrozen(CAPSULE_SPRITES), true);
  assert.equal(Object.isFrozen(CHAR_SPRITE_KEYS), true);
  assert.deepEqual([...CHAR_SPRITE_KEYS].sort(), [...VARIANT_KEYS].sort());

  const requiredKeys = [...LEGACY_ROLE_ALIASES, 'gitcat', ...VARIANT_KEYS, ...PROP_KEYS];
  for (const key of requiredKeys) {
    assert.ok(Object.prototype.hasOwnProperty.call(CAPSULE_SPRITES, key), `missing sprite key: ${key}`);
    assert.equal(typeof CAPSULE_SPRITES[key], 'string');
    assert.ok(CAPSULE_SPRITES[key].startsWith('data:image/png;base64,'), `${key} must be PNG data URI`);
    assert.ok(CAPSULE_SPRITES[key].length > 100, `${key} payload should be non-trivial`);
  }
  assert.equal(Object.keys(CAPSULE_SPRITES).length, requiredKeys.length);
  assert.equal(MINI_OFFICE_WIDTH, 364);
  assert.equal(MINI_OFFICE_HEIGHT, 76);
});

test('computeMiniOfficeStageModel trims 8 default builder tasks into 1 desk + 2 lounge reps with accurate overflow counts', () => {
  const agents = [
    { key: 'r1:t-run', runId: 'r1', taskId: 't-run', role: 'builder', roleLabel: 'Builder', worker: 'cursor', statusKey: 'running', latestTitle: 'Editing view' },
    { key: 'r1:t-q1', runId: 'r1', taskId: 't-q1', role: 'builder', roleLabel: 'Builder', worker: 'cursor', statusKey: 'queued' },
    { key: 'r1:t-q2', runId: 'r1', taskId: 't-q2', role: 'builder', roleLabel: 'Builder', worker: 'cursor', statusKey: 'queued' },
    { key: 'r1:t-q3', runId: 'r1', taskId: 't-q3', role: 'builder', roleLabel: 'Builder', worker: 'cursor', statusKey: 'queued' },
    { key: 'r1:t-q4', runId: 'r1', taskId: 't-q4', role: 'builder', roleLabel: 'Builder', worker: 'cursor', statusKey: 'queued' },
    { key: 'r1:t-q5', runId: 'r1', taskId: 't-q5', role: 'builder', roleLabel: 'Builder', worker: 'cursor', statusKey: 'queued' },
    { key: 'r1:t-d1', runId: 'r1', taskId: 't-d1', role: 'builder', roleLabel: 'Builder', worker: 'cursor', statusKey: 'completed' },
    { key: 'r1:t-d2', runId: 'r1', taskId: 't-d2', role: 'builder', roleLabel: 'Builder', worker: 'cursor', statusKey: 'completed' },
  ];

  const model = computeMiniOfficeStageModel(agents, {
    runningTasks: 1,
    queuedTasks: 5,
    completedTasks: 2,
  });

  assert.equal(model.isIdle, false);
  assert.equal(model.desks.length, 1);
  assert.equal(model.desks[0].taskId, 't-run');
  assert.equal(model.desks[0].clickableAction, 'open_panel');

  assert.equal(model.lounge.length, 2);
  assert.deepEqual(
    model.lounge.map((a) => a.statusKey).sort(),
    ['completed', 'queued']
  );
  assert.ok(model.lounge.every((a) => a.clickableAction === 'startle'));

  assert.equal(model.overflowActiveCount, 0);
  assert.equal(model.overflowQueuedCount, 4);
  assert.equal(model.overflowCompletedCount, 1);
  assert.equal(model.totalVisible, 3);
});

test('computeMiniOfficeStageModel eliminates duplicate spriteKeys on screen and stays stable across frames per taskId', () => {
  const agents = [
    { key: 'r1:t1', runId: 'r1', taskId: 't1', role: 'builder', roleLabel: 'Builder', statusKey: 'running' },
    { key: 'r1:t2', runId: 'r1', taskId: 't2', role: 'builder', roleLabel: 'Builder', statusKey: 'running' },
    { key: 'r1:t3', runId: 'r1', taskId: 't3', role: 'builder', roleLabel: 'Builder', statusKey: 'running' },
    { key: 'r1:t4', runId: 'r1', taskId: 't4', role: 'builder', roleLabel: 'Builder', statusKey: 'queued' },
    { key: 'r1:t5', runId: 'r1', taskId: 't5', role: 'builder', roleLabel: 'Builder', statusKey: 'completed' },
  ];

  const frame1 = computeMiniOfficeStageModel(agents, {});
  const frame2 = computeMiniOfficeStageModel(agents, {});

  const keys1 = frame1.actors.map((a) => a.spriteKey);
  assert.equal(new Set(keys1).size, keys1.length, 'on-screen spriteKeys must be unique');
  for (const spriteKey of keys1) {
    assert.ok(CHAR_SPRITE_KEYS.includes(spriteKey), `unexpected spriteKey: ${spriteKey}`);
  }

  // Same taskId retains identical spriteKey across frames
  const map1 = Object.fromEntries(frame1.actors.map((a) => [a.taskId, a.spriteKey]));
  const map2 = Object.fromEntries(frame2.actors.map((a) => [a.taskId, a.spriteKey]));
  assert.deepEqual(map1, map2);

  // Explicit role assignment prefers that role's 3 variants before falling back
  const used = new Set();
  const qaA = assignSpriteVariantKey({ taskId: 'qa-a', role: 'qa', hasExplicitRole: true }, used);
  const qaB = assignSpriteVariantKey({ taskId: 'qa-b', role: 'qa', hasExplicitRole: true }, used);
  const qaC = assignSpriteVariantKey({ taskId: 'qa-c', role: 'qa', hasExplicitRole: true }, used);
  const qaD = assignSpriteVariantKey({ taskId: 'qa-d', role: 'qa', hasExplicitRole: true }, used);
  assert.ok(qaA.startsWith('qa_'));
  assert.ok(qaB.startsWith('qa_'));
  assert.ok(qaC.startsWith('qa_'));
  assert.equal(used.size, 4, '4th QA agent must spill to unused non-QA variant to avoid cloning');
  assert.ok(!qaD.startsWith('qa_'));
});

test('computeMiniOfficeStageModel prioritizes needs_input > running > failed, caps desks at 3, and reports overflowActiveCount', () => {
  const agents = [
    { key: 'r1:fail-1', runId: 'r1', taskId: 'fail-1', role: 'qa', statusKey: 'failed' },
    { key: 'r1:run-1', runId: 'r1', taskId: 'run-1', role: 'builder', statusKey: 'running', latestTitle: 'Implementing feature' },
    { key: 'r1:ni-1', runId: 'r1', taskId: 'ni-1', role: 'planner', statusKey: 'needs_input' },
    { key: 'r1:run-2', runId: 'r1', taskId: 'run-2', role: 'scout', statusKey: 'running', latestTitle: 'Inspecting files' },
    { key: 'r1:fail-2', runId: 'r1', taskId: 'fail-2', role: 'chief', statusKey: 'failed' },
  ];

  const model = computeMiniOfficeStageModel(agents, {
    needsInputCount: 1,
    runningTasks: 2,
    failedTasks: 2,
  });

  assert.equal(model.desks.length, 3);
  assert.deepEqual(
    model.desks.map((d) => d.taskId),
    ['ni-1', 'run-1', 'run-2']
  );
  assert.equal(model.overflowActiveCount, 2);

  assert.equal(inferAgentActivity({ statusKey: 'running', latestTitle: 'Inspecting files' }), 'read');
  assert.equal(inferAgentActivity({ statusKey: 'running', latestTitle: 'Writing CSS patch' }), 'type');
  assert.equal(inferAgentActivity({ statusKey: 'needs_input' }), 'needs_input');
  assert.equal(inferAgentActivity({ statusKey: 'failed' }), 'failed');

  // Verify idle state when no desks, no lounge, no active/queued overflow
  const idleModel = computeMiniOfficeStageModel([], { completedTasks: 3 });
  assert.equal(idleModel.isIdle, true);
  assert.equal(idleModel.overflowCompletedCount, 3);
});

test('createMiniOfficeRenderer handles dark/light themes, idle office rendering, and hover run highlighting', () => {
  const { canvas, ops } = createMockCanvas();
  const sprites = createFakeSprites();
  let theme = 'dark';

  const renderer = createMiniOfficeRenderer({
    canvas,
    sprites,
    getTheme: () => theme,
    getMotionMode: () => 'static',
  });

  // 1. Pure idle office renders empty desks with monitor_off and gitcat
  renderer.updateState(computeMiniOfficeStageModel([], {}));
  const darkIdleOps = [...ops];
  assert.ok(darkIdleOps.some((o) => o.op === 'fillRect' && o.fillStyle === '#1a2236'), 'dark wall color');
  assert.ok(darkIdleOps.some((o) => o.op === 'drawImage' && o.key === 'window_night'), 'dark window sprite');
  assert.equal(darkIdleOps.filter((o) => o.op === 'drawImage' && o.key === 'monitor_off').length, 3, '3 idle monitors must be off');
  assert.ok(darkIdleOps.some((o) => o.op === 'drawImage' && o.key === 'gitcat'), 'gitcat must render when idle');

  // Switch to light theme
  ops.length = 0;
  theme = 'light';
  renderer.renderFrame(100);
  assert.ok(ops.some((o) => o.op === 'fillRect' && o.fillStyle === '#eff3f8'), 'light wall color');
  assert.ok(ops.some((o) => o.op === 'drawImage' && o.key === 'window_day'), 'light window sprite');

  // 2. Active desks + setHoveredRunId active vs inactive history run
  const activeStage = computeMiniOfficeStageModel([
    { key: 'r-active:t1', runId: 'r-active', taskId: 't1', role: 'scout', statusKey: 'running' },
    { key: 'r-other:t2', runId: 'r-other', taskId: 't2', role: 'qa', statusKey: 'running' },
  ], { runningTasks: 2 });
  theme = 'dark';
  renderer.updateState(activeStage);

  ops.length = 0;
  renderer.setHoveredRunId('r-active', true);
  assert.ok(
    ops.some((o) => o.op === 'fillRect' && o.fillStyle === 'rgba(59, 130, 246, 0.24)'),
    'hovering active run must draw highlight halo under matching desk'
  );
  assert.ok(
    ops.some((o) => o.op === 'fillRect' && o.fillStyle === 'rgba(9, 13, 24, 0.36)'),
    'hovering active run must gently dim non-matching desks'
  );

  // Inactive history run must NOT dim live desks
  ops.length = 0;
  renderer.setHoveredRunId('r-history', false);
  assert.equal(
    ops.some((o) => o.op === 'fillRect' && o.fillStyle === 'rgba(9, 13, 24, 0.36)'),
    false,
    'hovering inactive history run must not dim live desks'
  );
  assert.equal(
    ops.some((o) => o.op === 'fillRect' && o.fillStyle === 'rgba(59, 130, 246, 0.24)'),
    false,
    'hovering inactive history run must not draw active run halo'
  );

  // Inactive history run matching a visible actor uses subtle corner pip instead
  ops.length = 0;
  renderer.setHoveredRunId('r-active', false);
  assert.ok(
    ops.some((o) => o.op === 'fillRect' && o.fillStyle === '#94a3b8' && o.w === 3 && o.h === 3),
    'inactive history mark draws subtle corner pip without interrupting live scene'
  );

  // Default renderer does not duplicate DOM overflow badges on canvas bottom
  ops.length = 0;
  renderer.updateState(
    computeMiniOfficeStageModel([], { runningTasks: 5, queuedTasks: 4, completedTasks: 3 })
  );
  assert.equal(
    ops.some((o) => o.op === 'fillText'),
    false,
    'canvas must not draw duplicate overflow badges by default'
  );

  renderer.destroy();
});

test('createMiniOfficeRenderer hitTest and easter-egg methods trigger expected captions, particles, and callbacks', () => {
  const { canvas, ops } = createMockCanvas();
  const sprites = createFakeSprites();
  const captions = [];
  const openedTasks = [];

  const stageModel = computeMiniOfficeStageModel([
    { key: 'r1:t-desk', runId: 'r1', taskId: 't-desk', role: 'scout', roleLabel: 'Scout', statusKey: 'running' },
    { key: 'r1:t-lounge', runId: 'r1', taskId: 't-lounge', role: 'builder', roleLabel: 'Slacker Sam', statusKey: 'completed' },
  ], { runningTasks: 1, completedTasks: 1 });

  const renderer = createMiniOfficeRenderer({
    canvas,
    sprites,
    getTheme: () => 'dark',
    getMotionMode: () => 'static',
    onCaptionChange: (text, meta) => captions.push({ text, meta }),
    onOpenTask: (actor) => openedTasks.push(actor),
    t: (key, params = {}) => {
      if (key === 'pet_thanks') return 'Purring happily ♥';
      if (key === 'coffee_brewing') return 'Brewing fresh coffee ☕';
      if (key === 'slacker_startled') return `${params.name} jumped!`;
      return key;
    },
  });

  renderer.updateState(stageModel);

  // Hit testing coordinates
  assert.equal(renderer.hitTest(32, 42).kind, 'actor');
  assert.equal(renderer.hitTest(32, 42).actor.taskId, 't-desk');
  assert.equal(renderer.hitTest(270, 45).kind, 'actor');
  assert.equal(renderer.hitTest(270, 45).actor.taskId, 't-lounge');
  assert.equal(renderer.hitTest(244, 34).kind, 'coffee');
  assert.equal(renderer.hitTest(340, 48).kind, 'cat');
  assert.equal(renderer.hitTest(10, 10).kind, null);

  // 1. Pet cat -> caption + heart particles rendered
  ops.length = 0;
  renderer.triggerPetCat();
  assert.equal(captions.at(-1).text, 'Purring happily ♥');
  assert.equal(captions.at(-1).meta.kind, 'cat');
  assert.ok(
    ops.some((o) => o.op === 'fillRect' && (o.fillStyle === '#f472b6' || o.fillStyle === '#fb7185')),
    'petting cat must spawn pink heart particles'
  );

  // 2. Brew coffee -> caption + steam particles + lounge bubble
  ops.length = 0;
  renderer.triggerBrewCoffee();
  assert.equal(captions.at(-1).text, 'Brewing fresh coffee ☕');
  assert.equal(captions.at(-1).meta.kind, 'coffee');
  assert.ok(
    ops.some((o) => o.op === 'fillRect' && o.fillStyle === '#f8fafc' && o.w === 2 && o.h === 2),
    'brewing coffee must spawn steam particles'
  );

  // 3. Startle lounge slacker -> caption + startled bubble without invoking onOpenTask
  ops.length = 0;
  renderer.triggerStartle('r1:t-lounge');
  assert.equal(captions.at(-1).text, 'Slacker Sam jumped!');
  assert.equal(captions.at(-1).meta.kind, 'startle');
  assert.equal(openedTasks.length, 0);

  // 4. handleClick routing
  renderer.handleClick(32, 42);
  assert.equal(openedTasks.length, 1);
  assert.equal(openedTasks[0].taskId, 't-desk');

  renderer.handleClick(270, 45);
  assert.equal(openedTasks.length, 1, 'clicking lounge slacker must not open panel');
  assert.equal(captions.at(-1).meta.kind, 'startle');

  renderer.destroy();
});

test('createMiniOfficeRenderer respects static (no rAF), eco throttling, and cleans up on stop/destroy', () => {
  const raf = createFakeRafHarness();
  try {
    const { canvas, ops } = createMockCanvas();
    const sprites = createFakeSprites();
    let mode = 'static';

    const renderer = createMiniOfficeRenderer({
      canvas,
      sprites,
      getTheme: () => 'dark',
      getMotionMode: () => mode,
    });

    const stage = computeMiniOfficeStageModel([
      { key: 'r1:t1', runId: 'r1', taskId: 't1', role: 'builder', statusKey: 'running' },
    ], { runningTasks: 1 });

    // static mode must never schedule requestAnimationFrame
    renderer.updateState(stage);
    renderer.start();
    assert.equal(raf.requestCalls, 0);
    assert.equal(raf.pendingCount, 0);

    // eco mode throttles renderFrame calls (~125ms interval)
    mode = 'eco';
    renderer.start();
    assert.equal(raf.pendingCount, 1);

    ops.length = 0;
    raf.flushNext(1000);
    const firstRenderOps = ops.length;
    assert.ok(firstRenderOps > 0, 'first eco tick renders frame');

    ops.length = 0;
    raf.flushNext(1050); // +50ms < 125ms -> throttled
    assert.equal(ops.length, 0, 'eco mode must skip frame within 125ms');

    ops.length = 0;
    raf.flushNext(1130); // +130ms >= 125ms -> renders
    assert.ok(ops.length > 0, 'eco mode renders once >= 125ms elapsed');

    // stop() cancels pending rAF
    renderer.stop();
    assert.equal(raf.pendingCount, 0);
    assert.ok(raf.canceledCount >= 1);

    // Restart and verify destroy() also cancels rAF and prevents updates
    renderer.start();
    assert.equal(raf.pendingCount, 1);
    renderer.destroy();
    assert.equal(raf.pendingCount, 0);

    ops.length = 0;
    renderer.updateState(stage);
    renderer.triggerPetCat();
    assert.equal(ops.length, 0, 'destroyed renderer must not draw');
  } finally {
    raf.restore();
  }
});
