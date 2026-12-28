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
  'ergo_chair_back',
  'ergo_chair_exec_back',
  'monitor_portrait_off',
  'monitor_portrait_on_1',
  'monitor_portrait_on_2',
  'monitor_portrait_on_3',
  'macbook_silver_closed',
  'macbook_silver_on_1',
  'macbook_silver_on_2',
  'macbook_gray_closed',
  'macbook_gray_on_1',
  'macbook_gray_on_2',
  'desk_duck',
  'desk_lucky_cat',
  'desk_succulent',
  'desk_books',
  'coffee_table',
  'coffee_cup',
  'cat_tree',
  'whiteboard',
  'clock',
  'small_painting',
];

function createMockCanvas({ dpr = 1, withRadialGradient = false } = {}) {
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

  if (withRadialGradient) {
    ctx.createRadialGradient = (x0, y0, r0, x1, y1, r1) => {
      const stops = [];
      return {
        kind: 'radialGradient',
        x0, y0, r0, x1, y1, r1,
        stops,
        addColorStop(offset, color) { stops.push([offset, color]); },
      };
    };
    ctx.beginPath = () => ops.push({ op: 'beginPath' });
    ctx.arc = (x, y, r, s, e) => ops.push({ op: 'arc', x, y, r, s, e });
    ctx.fill = () => ops.push({ op: 'fill', fillStyle });
  }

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

test('CAPSULE_SPRITES exports frozen 18 role variants, legacy 6 aliases, gitcat, and all furniture/props at 368x112', () => {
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
  assert.equal(MINI_OFFICE_WIDTH, 368);
  assert.equal(MINI_OFFICE_HEIGHT, 112);
});

test('createMiniOfficeRenderer is 100% self-contained when serialized via .toString() into an isolated scope', () => {
  const isolatedFactory = new Function(
    'MINI_OFFICE_WIDTH',
    'MINI_OFFICE_HEIGHT',
    `"use strict"; return (${createMiniOfficeRenderer.toString()});`
  )(MINI_OFFICE_WIDTH, MINI_OFFICE_HEIGHT);

  const { canvas, ops } = createMockCanvas();
  const sprites = createFakeSprites();
  const renderer = isolatedFactory({
    canvas,
    sprites,
    getTheme: () => 'dark',
    getMotionMode: () => 'static',
  });

  renderer.updateState(computeMiniOfficeStageModel([], {}));
  assert.ok(ops.length > 50, 'isolated serialized renderer must render full studio scene without closure errors');
  assert.equal(renderer.getLayoutMetrics().width, 368);
  assert.equal(renderer.getLayoutMetrics().height, 112);
  renderer.destroy();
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

  const map1 = Object.fromEntries(frame1.actors.map((a) => [a.taskId, a.spriteKey]));
  const map2 = Object.fromEntries(frame2.actors.map((a) => [a.taskId, a.spriteKey]));
  assert.deepEqual(map1, map2);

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

  const idleModel = computeMiniOfficeStageModel([], { completedTasks: 3 });
  assert.equal(idleModel.isIdle, true);
  assert.equal(idleModel.overflowCompletedCount, 3);
});

test('createMiniOfficeRenderer renders warm wood studio palettes, panoramic windows, glass partition, 2.5D chair occlusion, and bans legacy glowing boxes', () => {
  const { canvas, ops } = createMockCanvas();
  const sprites = createFakeSprites();
  let theme = 'dark';

  const renderer = createMiniOfficeRenderer({
    canvas,
    sprites,
    getTheme: () => theme,
    getMotionMode: () => 'static',
  });

  // 1. Pure idle office: warm dark oak floor, procedural panoramic windows, glass partition, closed laptops, no fake workers
  renderer.updateState(computeMiniOfficeStageModel([], {}));
  const darkIdleOps = [...ops];

  assert.ok(
    darkIdleOps.some((o) => o.op === 'fillRect' && o.fillStyle === '#6c5640'),
    'dark theme must render main-panel dark oak wood plank color (#6c5640)'
  );
  assert.ok(
    darkIdleOps.some((o) => o.op === 'fillRect' && o.fillStyle === '#060c1d' && o.y === 2),
    'dark theme must render procedural night sky panoramic windows'
  );
  assert.ok(
    darkIdleOps.some((o) => o.op === 'fillRect' && o.fillStyle === 'rgba(94, 182, 224, 0.26)' && o.x === 209),
    'glass partition must render at col 13 left seam (x=208..211)'
  );
  assert.ok(
    darkIdleOps.some((o) => o.op === 'fillRect' && o.fillStyle === '#7d6b55'),
    'dark theme must render woven lounge carpet (#7d6b55)'
  );
  assert.ok(
    darkIdleOps.some((o) => o.op === 'drawImage' && o.key === 'coffee_table'),
    'lounge must render pixel coffee_table sprite instead of flat grey rect'
  );
  assert.equal(
    darkIdleOps.filter((o) => o.op === 'drawImage' && o.key === 'monitor_off').length,
    2,
    '2 landscape monitors off when idle'
  );
  assert.equal(
    darkIdleOps.filter((o) => o.op === 'drawImage' && o.key === 'monitor_portrait_off').length,
    1,
    '1 portrait monitor off when idle'
  );
  assert.equal(
    darkIdleOps.filter(
      (o) => o.op === 'drawImage' && (o.key === 'macbook_silver_closed' || o.key === 'macbook_gray_closed')
    ).length,
    3,
    '3 MacBooks must be closed when idle'
  );
  assert.equal(
    darkIdleOps.some((o) => o.op === 'drawImage' && CHAR_SPRITE_KEYS.includes(o.key)),
    false,
    'idle office must never fabricate fake employee characters'
  );
  assert.ok(darkIdleOps.some((o) => o.op === 'drawImage' && o.key === 'gitcat'), 'gitcat must render when idle');

  // Aesthetic bans: no legacy cold-blue wall, no rectangular lamp yellow box, no rectangular monitor blue box
  assert.equal(
    darkIdleOps.some((o) => o.op === 'fillRect' && (o.fillStyle === '#1a2236' || o.fillStyle === '#141b2d')),
    false,
    'must not render legacy cold-blue wall (#1a2236) or floor (#141b2d)'
  );
  assert.equal(
    darkIdleOps.some((o) => o.op === 'fillRect' && o.fillStyle === 'rgba(251, 191, 36, 0.14)'),
    false,
    'must not render rectangular desk lamp yellow glow box'
  );

  // Switch to light theme: warm light oak wood (#e6cfa9) & day sky panoramic windows
  ops.length = 0;
  theme = 'light';
  renderer.renderFrame(100);
  assert.ok(
    ops.some((o) => o.op === 'fillRect' && o.fillStyle === '#e6cfa9'),
    'light theme must render main-panel light oak wood plank color (#e6cfa9)'
  );
  assert.ok(
    ops.some((o) => o.op === 'fillRect' && o.fillStyle === '#4aa4e6' && o.y === 2),
    'light theme must render procedural day sky panoramic windows'
  );
  assert.ok(
    ops.some((o) => o.op === 'fillRect' && o.fillStyle === 'rgba(147, 213, 236, 0.34)' && o.x === 209),
    'light theme must render glass partition'
  );

  // 2. Occupied facing-up desks: verify 2.5D Z-order (desk_front -> character facing up row=1 -> ergo_chair_back)
  const activeStage = computeMiniOfficeStageModel(
    [
      { key: 'r-active:t1', runId: 'r-active', taskId: 't1', role: 'scout', statusKey: 'running' },
      { key: 'r-other:t2', runId: 'r-other', taskId: 't2', role: 'qa', statusKey: 'running' },
    ],
    { runningTasks: 2 }
  );
  theme = 'dark';
  ops.length = 0;
  renderer.updateState(activeStage);

  assert.equal(
    ops.some((o) => o.op === 'fillRect' && o.fillStyle === 'rgba(56, 189, 248, 0.16)'),
    false,
    'active dark desk must not draw rectangular blue monitor reflection block'
  );
  assert.equal(
    ops.some((o) => o.op === 'fillRect' && o.fillStyle === 'rgba(251, 191, 36, 0.14)'),
    false,
    'active dark desk must not draw rectangular yellow lamp block'
  );

  const desk0ActorKey = activeStage.desks[0].spriteKey;
  const desk1ActorKey = activeStage.desks[1].spriteKey;
  const firstDeskIdx = ops.findIndex((o) => o.op === 'drawImage' && o.key === 'desk_front');
  const char0Idx = ops.findIndex((o) => o.op === 'drawImage' && o.key === desk0ActorKey);
  const chair0Idx = ops.findIndex((o) => o.op === 'drawImage' && o.key === 'ergo_chair_back');
  const char1Idx = ops.findIndex((o) => o.op === 'drawImage' && o.key === desk1ActorKey);
  const chair1Idx = ops.findIndex((o) => o.op === 'drawImage' && o.key === 'ergo_chair_exec_back');

  assert.ok(firstDeskIdx >= 0 && char0Idx > firstDeskIdx, 'desk_front must render before seated character');
  assert.ok(chair0Idx > char0Idx, 'ergo_chair_back must render AFTER seated character for 2.5D occlusion');
  assert.ok(chair1Idx > char1Idx, 'ergo_chair_exec_back must render AFTER desk 1 seated character');
  // Facing-up row = 1 -> sy = 1 * 32 = 32
  assert.equal(ops[char0Idx].args[1], 32, 'seated workstation character must use facing-up sprite row (sy=32)');

  // 3. Run hover: active run highlights matching & dims non-matching; inactive history run NEVER dims live desks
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

test('lounge named-anchor engine prevents actor overlap (>= 20px separation) across init, multi-frame walking, and triggerBrewCoffee', () => {
  const { canvas } = createMockCanvas();
  const sprites = createFakeSprites();

  const renderer = createMiniOfficeRenderer({
    canvas,
    sprites,
    getTheme: () => 'dark',
    getMotionMode: () => 'normal',
  });

  const stage = computeMiniOfficeStageModel(
    [
      { key: 'r1:q1', runId: 'r1', taskId: 'q1', role: 'scout', statusKey: 'queued' },
      { key: 'r1:d1', runId: 'r1', taskId: 'd1', role: 'reviewer', statusKey: 'completed' },
    ],
    { queuedTasks: 1, completedTasks: 1 }
  );

  renderer.updateState(stage);

  function assertNoLoungeOverlap(contextLabel) {
    const metrics = renderer.getLayoutMetrics();
    assert.equal(metrics.loungeActors.length, 2, `${contextLabel}: expected 2 lounge actors`);
    const [a0, a1] = metrics.loungeActors;
    assert.notEqual(a0.anchorId, a1.anchorId, `${contextLabel}: actors must not share anchorId (${a0.anchorId})`);
    assert.notEqual(
      a0.targetAnchorId,
      a1.targetAnchorId,
      `${contextLabel}: actors must not share targetAnchorId (${a0.targetAnchorId})`
    );
    const dx = Math.abs(a0.x - a1.x);
    assert.ok(dx >= 20, `${contextLabel}: horizontal separation ${dx}px must be >= 20px (x0=${a0.x}, x1=${a1.x})`);
  }

  // 1. Initialization assigns distinct anchors (sofa_left + coffee_left) with >= 20px horizontal distance
  assertNoLoungeOverlap('init');
  const initAnchors = renderer.getLayoutMetrics().loungeActors.map((a) => a.anchorId).sort();
  assert.deepEqual(initAnchors, ['coffee_left', 'sofa_left']);

  // 2. Simulate 360 frames (36 seconds of wandering across named anchors)
  let simMs = 1000;
  renderer.renderFrame(simMs);
  for (let step = 1; step <= 360; step += 1) {
    simMs += 100;
    renderer.renderFrame(simMs);
    assertNoLoungeOverlap(`walk-frame-${step}`);
  }

  // 3. Trigger coffee brewing and simulate approach + sipping frames
  renderer.triggerBrewCoffee();
  for (let step = 1; step <= 60; step += 1) {
    simMs += 50;
    renderer.renderFrame(simMs);
    assertNoLoungeOverlap(`coffee-frame-${step}`);
  }

  const afterCoffee = renderer.getLayoutMetrics().loungeActors.map((a) => a.anchorId).sort();
  assert.deepEqual(afterCoffee, ['coffee_left', 'coffee_right']);

  renderer.destroy();
});

test('hitTest, handleClick, triggerDeskProp, and getLayoutMetrics cover actors, cat, coffee, and 3 desktop props', () => {
  const { canvas, ops } = createMockCanvas({ withRadialGradient: true });
  const sprites = createFakeSprites();
  const captions = [];
  const openedTasks = [];

  const stageModel = computeMiniOfficeStageModel(
    [
      { key: 'r1:t-desk', runId: 'r1', taskId: 't-desk', role: 'scout', roleLabel: 'Scout', statusKey: 'running' },
      { key: 'r1:t-lounge', runId: 'r1', taskId: 't-lounge', role: 'builder', roleLabel: 'Slacker Sam', statusKey: 'completed' },
    ],
    { runningTasks: 1, completedTasks: 1 }
  );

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

  // Validate layout metrics contract
  const metrics = renderer.getLayoutMetrics();
  assert.equal(metrics.width, 368);
  assert.equal(metrics.height, 112);
  assert.equal(metrics.desks.length, 3);
  assert.equal(metrics.loungeAnchors.length, 5);
  assert.deepEqual(
    metrics.deskProps.map((p) => `${p.propId}:${p.propKind}`),
    ['desk-0-lamp:lamp', 'desk-1-duck:duck', 'desk-2-lucky-cat:lucky_cat']
  );

  // Hit testing: 3 desk props, desk actor, lounge actor (seated on sofa_left), coffee bar, and gitcat
  assert.deepEqual(renderer.hitTest(22, 45), {
    kind: 'desk_prop',
    propId: 'desk-0-lamp',
    propKind: 'lamp',
  });
  assert.deepEqual(renderer.hitTest(118, 45), {
    kind: 'desk_prop',
    propId: 'desk-1-duck',
    propKind: 'duck',
  });
  assert.deepEqual(renderer.hitTest(150, 45), {
    kind: 'desk_prop',
    propId: 'desk-2-lucky-cat',
    propKind: 'lucky_cat',
  });

  const deskHit = renderer.hitTest(40, 58);
  assert.equal(deskHit.kind, 'actor');
  assert.equal(deskHit.actor.taskId, 't-desk');

  const loungeActorMetric = metrics.loungeActors[0];
  const loungeHit = renderer.hitTest(loungeActorMetric.x + 8, loungeActorMetric.y + 16);
  assert.equal(loungeHit.kind, 'actor');
  assert.equal(loungeHit.actor.taskId, 't-lounge');

  assert.equal(renderer.hitTest(metrics.coffeeBox.x + 12, metrics.coffeeBox.y + 12).kind, 'coffee');
  assert.equal(renderer.hitTest(metrics.catBox.cx, metrics.catBox.cy - 10).kind, 'cat');
  assert.equal(renderer.hitTest(4, 4).kind, null);

  // 1. Desk 0 lamp toggle: initially on in dark theme (draws desk_lamp_on + radial gradient), clicking toggles off -> on
  assert.ok(ops.some((o) => o.op === 'drawImage' && o.key === 'desk_lamp_on'));
  assert.ok(ops.some((o) => o.op === 'arc'), 'radial gradient glow drawn when createRadialGradient is supported');

  ops.length = 0;
  renderer.handleClick(22, 45);
  assert.equal(captions.at(-1).meta.kind, 'desk_prop');
  assert.equal(captions.at(-1).meta.propId, 'desk-0-lamp');
  assert.equal(captions.at(-1).meta.lampOn, false);
  assert.ok(ops.some((o) => o.op === 'drawImage' && o.key === 'desk_lamp_off'));

  ops.length = 0;
  renderer.triggerDeskProp('desk-0-lamp');
  assert.equal(captions.at(-1).meta.lampOn, true);
  assert.ok(ops.some((o) => o.op === 'drawImage' && o.key === 'desk_lamp_on'));

  // 2. Desk 1 rubber duck & Desk 2 lucky cat easter eggs
  ops.length = 0;
  renderer.handleClick(118, 45);
  assert.equal(captions.at(-1).meta.propId, 'desk-1-duck');
  assert.equal(captions.at(-1).meta.propKind, 'duck');
  assert.ok(captions.at(-1).text.length > 0);

  ops.length = 0;
  renderer.handleClick(150, 45);
  assert.equal(captions.at(-1).meta.propId, 'desk-2-lucky-cat');
  assert.equal(captions.at(-1).meta.propKind, 'lucky_cat');
  assert.ok(captions.at(-1).text.length > 0);

  // 3. Pet cat -> caption + heart particles rendered
  ops.length = 0;
  renderer.handleClick(metrics.catBox.cx, metrics.catBox.cy - 10);
  assert.equal(captions.at(-1).text, 'Purring happily ♥');
  assert.equal(captions.at(-1).meta.kind, 'cat');
  assert.ok(
    ops.some((o) => o.op === 'fillRect' && (o.fillStyle === '#f472b6' || o.fillStyle === '#fb7185')),
    'petting cat must spawn pink heart particles'
  );

  // 4. Brew coffee -> caption + steam particles + lounge actor moves to coffee bar
  ops.length = 0;
  renderer.handleClick(metrics.coffeeBox.x + 12, metrics.coffeeBox.y + 12);
  assert.equal(captions.at(-1).text, 'Brewing fresh coffee ☕');
  assert.equal(captions.at(-1).meta.kind, 'coffee');
  assert.ok(
    ops.some((o) => o.op === 'fillRect' && o.fillStyle === '#f8fafc' && o.w === 2 && o.h === 2),
    'brewing coffee must spawn steam particles'
  );

  // 5. Startle lounge slacker -> caption + startled bubble without invoking onOpenTask
  const movedLoungeMetric = renderer.getLayoutMetrics().loungeActors[0];
  ops.length = 0;
  renderer.handleClick(movedLoungeMetric.x + 8, movedLoungeMetric.y + 16);
  assert.equal(captions.at(-1).text, 'Slacker Sam jumped!');
  assert.equal(captions.at(-1).meta.kind, 'startle');
  assert.equal(openedTasks.length, 0, 'clicking lounge slacker must not open panel');

  // 6. Click desk workstation actor -> invokes onOpenTask
  renderer.handleClick(40, 58);
  assert.equal(openedTasks.length, 1);
  assert.equal(openedTasks[0].taskId, 't-desk');

  renderer.destroy();
});

test('createMiniOfficeRenderer respects static (no rAF), eco throttling, gitcat corridor stroll, and cleans up on stop/destroy', () => {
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

    const stage = computeMiniOfficeStageModel(
      [{ key: 'r1:t1', runId: 'r1', taskId: 't1', role: 'builder', statusKey: 'running' }],
      { runningTasks: 1 }
    );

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
    assert.ok(ops.length > 0, 'first eco tick renders frame');

    ops.length = 0;
    raf.flushNext(1050);
    assert.equal(ops.length, 0, 'eco mode must skip frame within 125ms');

    ops.length = 0;
    raf.flushNext(1130);
    assert.ok(ops.length > 0, 'eco mode renders once >= 125ms elapsed');

    // Non-static mode allows gitcat to stroll out along front corridor and return home
    mode = 'normal';
    const homeX = renderer.getLayoutMetrics().catBox.homeX;
    renderer.renderFrame(8000);
    renderer.renderFrame(8500);
    assert.ok(renderer.getLayoutMetrics().catBox.cx < homeX, 'gitcat strolls out into front corridor');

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
    renderer.triggerDeskProp('desk-0-lamp');
    assert.equal(ops.length, 0, 'destroyed renderer must not draw');
  } finally {
    raf.restore();
  }
});
