/**
 * Independent 368x112 (23x7 tiles @ 16px) miniature pixel-studio stage model and
 * Canvas 2D renderer for the CastRun topbar capsule popover, aligned with the
 * main office renderer (`ui/src/office/renderer.ts`).
 *
 * Zero external dependencies. Every exported function is 100% self-contained
 * (all palettes, geometry tables, and helpers live inside the exported functions)
 * so `capsule-inject.mjs` can serialize them via `.toString()` into the browser IIFE
 * without hidden module-scope closure references.
 */

export const MINI_OFFICE_WIDTH = 368;
export const MINI_OFFICE_HEIGHT = 112;

export const CHAR_SPRITE_KEYS = Object.freeze([
  'scout_0',
  'scout_1',
  'scout_2',
  'planner_0',
  'planner_1',
  'planner_2',
  'builder_0',
  'builder_1',
  'builder_2',
  'qa_0',
  'qa_1',
  'qa_2',
  'chief_0',
  'chief_1',
  'chief_2',
  'reviewer_0',
  'reviewer_1',
  'reviewer_2',
]);

export function assignSpriteVariantKey(agent, usedKeys) {
  const pool =
    typeof CHAR_SPRITE_KEYS !== 'undefined' && Array.isArray(CHAR_SPRITE_KEYS) && CHAR_SPRITE_KEYS.length > 0
      ? CHAR_SPRITE_KEYS
      : [
          'scout_0', 'scout_1', 'scout_2',
          'planner_0', 'planner_1', 'planner_2',
          'builder_0', 'builder_1', 'builder_2',
          'qa_0', 'qa_1', 'qa_2',
          'chief_0', 'chief_1', 'chief_2',
          'reviewer_0', 'reviewer_1', 'reviewer_2',
        ];

  const a = agent && typeof agent === 'object' ? agent : {};
  const seed = String(
    a.taskId || a.task_id || a.key || a.roleLabel || a.role_label || a.role || 'agent'
  );

  // Deterministic 32-bit FNV-1a hash
  let hash = 0x811c9dc5;
  for (let i = 0; i < seed.length; i += 1) {
    hash ^= seed.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }

  const mapKnownRole = (raw) => {
    const s = typeof raw === 'string' ? raw.trim().toLowerCase() : '';
    if (!s) return null;
    if (s === 'scout' || s.includes('scout') || s.includes('\u6478\u5e95')) return 'scout';
    if (s === 'planner' || s.includes('plan') || s.includes('arch') || s.includes('\u67b6\u6784')) return 'planner';
    if (s === 'qa' || s.includes('qa') || s.includes('test') || s.includes('\u6d4b\u5f00')) return 'qa';
    if (s === 'chief' || s.includes('chief') || s.includes('\u6551\u706b') || s.includes('\u5927\u961f\u957f')) return 'chief';
    if (s === 'reviewer' || s.includes('review') || s.includes('\u7ec8\u5ba1') || s.includes('\u4e3b\u7a0b')) return 'reviewer';
    if (s === 'builder' || s.includes('builder') || s.includes('\u642c\u7816')) return 'builder';
    return null;
  };

  const rawRoleCandidate =
    typeof a.rawRole === 'string' && a.rawRole.trim()
      ? a.rawRole.trim()
      : typeof a.raw_role === 'string' && a.raw_role.trim()
        ? a.raw_role.trim()
        : typeof a.originalRole === 'string' && a.originalRole.trim()
          ? a.originalRole.trim()
          : '';

  const roleLabelStr = String(a.roleLabel || a.role_label || '').trim().toLowerCase();
  const isBuilderAliasLabel =
    roleLabelStr === 'builder' ||
    roleLabelStr === '\u4e00\u7ebf\u642c\u7816\u4fa0' ||
    roleLabelStr === '\u642c\u7816\u4fa0';

  let explicitRole = null;
  if (rawRoleCandidate) {
    explicitRole = mapKnownRole(rawRoleCandidate);
  } else {
    const mapped = mapKnownRole(a.role);
    if (mapped && mapped !== 'builder') {
      explicitRole = mapped;
    } else if (mapped === 'builder' && (a.hasExplicitRole === true || isBuilderAliasLabel)) {
      explicitRole = 'builder';
    }
  }

  const hasUsed = (k) => {
    if (!usedKeys) return false;
    if (typeof usedKeys.has === 'function') return usedKeys.has(k);
    if (Array.isArray(usedKeys)) return usedKeys.includes(k);
    return false;
  };

  const markUsed = (k) => {
    if (usedKeys && typeof usedKeys.add === 'function') {
      usedKeys.add(k);
    }
  };

  if (explicitRole) {
    const roleVariants = [`${explicitRole}_0`, `${explicitRole}_1`, `${explicitRole}_2`];
    const start = hash % roleVariants.length;
    for (let i = 0; i < roleVariants.length; i += 1) {
      const candidate = roleVariants[(start + i) % roleVariants.length];
      if (!hasUsed(candidate)) {
        markUsed(candidate);
        return candidate;
      }
    }
  }

  const poolStart = hash % pool.length;
  for (let i = 0; i < pool.length; i += 1) {
    const candidate = pool[(poolStart + i) % pool.length];
    if (!hasUsed(candidate)) {
      markUsed(candidate);
      return candidate;
    }
  }

  const fallback = pool[poolStart];
  markUsed(fallback);
  return fallback;
}

export function inferAgentActivity(agent) {
  const a = agent && typeof agent === 'object' ? agent : {};
  const st = String(a.statusKey || a.status || '').trim().toLowerCase();
  if (st === 'needs_input') return 'needs_input';
  if (st === 'failed' || st === 'verify_failed' || st === 'error') return 'failed';
  if (st === 'completed' || st === 'done' || st === 'succeeded') return 'completed';
  if (st === 'queued' || st === 'pending' || st === 'idle') return 'queued';

  const title = String(a.latestTitle || a.latest_title || '').trim();
  if (
    title &&
    /(read|scan|search|view|inspect|think|plan|review|analyz|audit|explor|grep|\u6478\u5e95|\u5ba1|\u8bfb|\u67e5\u9605|\u6392\u67e5|\u89c4\u5212|\u601d\u8003)/i.test(
      title
    )
  ) {
    return 'read';
  }
  return 'type';
}

export function computeMiniOfficeStageModel(miniAgents, counts) {
  const list = Array.isArray(miniAgents) ? miniAgents : [];
  const c = counts && typeof counts === 'object' ? counts : {};

  const toNonNegInt = (v) => {
    const n = Number(v);
    return Number.isFinite(n) && n > 0 ? Math.trunc(n) : 0;
  };

  const resolveStatus = (agent) => {
    const raw = String(agent?.statusKey || agent?.status || 'idle').trim().toLowerCase();
    if (raw === 'needs_input') return 'needs_input';
    if (raw === 'running') return 'running';
    if (raw === 'failed' || raw === 'verify_failed' || raw === 'error') return 'failed';
    if (raw === 'queued' || raw === 'pending') return 'queued';
    if (raw === 'completed' || raw === 'done' || raw === 'succeeded') return 'completed';
    return 'idle';
  };

  const assignKey =
    typeof assignSpriteVariantKey === 'function'
      ? assignSpriteVariantKey
      : (agent, used) => {
          const fallbackPool =
            typeof CHAR_SPRITE_KEYS !== 'undefined' && Array.isArray(CHAR_SPRITE_KEYS)
              ? CHAR_SPRITE_KEYS
              : ['builder_0', 'scout_0', 'planner_0', 'qa_0', 'chief_0', 'reviewer_0'];
          const k = fallbackPool.find((item) => !used.has(item)) || fallbackPool[0];
          used.add(k);
          return k;
        };

  const inferAct =
    typeof inferAgentActivity === 'function'
      ? inferAgentActivity
      : (agent) => {
          const s = resolveStatus(agent);
          if (s === 'needs_input' || s === 'failed' || s === 'completed' || s === 'queued') return s;
          return 'type';
        };

  const needsInputAgents = [];
  const runningAgents = [];
  const failedAgents = [];
  const queuedAgents = [];
  const completedAgents = [];

  for (let i = 0; i < list.length; i += 1) {
    const rawAgent = list[i];
    if (!rawAgent || typeof rawAgent !== 'object') continue;
    const st = resolveStatus(rawAgent);
    if (st === 'needs_input') {
      needsInputAgents.push(rawAgent);
    } else if (st === 'running') {
      runningAgents.push(rawAgent);
    } else if (st === 'failed') {
      failedAgents.push(rawAgent);
    } else if (st === 'queued') {
      queuedAgents.push(rawAgent);
    } else if (st === 'completed') {
      completedAgents.push(rawAgent);
    }
  }

  // Left work bay: max 3 desks, priority needs_input > running > failed
  const deskCandidates = [...needsInputAgents, ...runningAgents, ...failedAgents];
  const deskSelected = deskCandidates.slice(0, 3);

  // Right lounge corner: max 2 seats from queued + completed (1 each if both exist, else up to 2)
  const loungeSelected = [];
  if (queuedAgents.length > 0 && completedAgents.length > 0) {
    loungeSelected.push(queuedAgents[0]);
    loungeSelected.push(completedAgents[0]);
  } else if (queuedAgents.length > 0) {
    loungeSelected.push(...queuedAgents.slice(0, 2));
  } else if (completedAgents.length > 0) {
    loungeSelected.push(...completedAgents.slice(0, 2));
  }

  const usedSpriteKeys = new Set();

  const desks = deskSelected.map((agent, slotIndex) => {
    const st = resolveStatus(agent);
    const spriteKey = assignKey(agent, usedSpriteKeys);
    const activity = inferAct({ ...agent, statusKey: st });
    return {
      ...agent,
      key: String(agent.key || `${agent.runId || agent.run_id || ''}:${agent.taskId || agent.task_id || slotIndex}`),
      runId: agent.runId ?? (agent.run_id ? String(agent.run_id) : null),
      taskId: agent.taskId ?? (agent.task_id ? String(agent.task_id) : null),
      statusKey: st,
      slotType: 'desk',
      slotIndex,
      spriteKey,
      activity,
      clickableAction: 'open_panel',
    };
  });

  const lounge = loungeSelected.map((agent, slotIndex) => {
    const st = resolveStatus(agent);
    const spriteKey = assignKey(agent, usedSpriteKeys);
    const activity = inferAct({ ...agent, statusKey: st });
    return {
      ...agent,
      key: String(agent.key || `${agent.runId || agent.run_id || ''}:${agent.taskId || agent.task_id || `l${slotIndex}`}`),
      runId: agent.runId ?? (agent.run_id ? String(agent.run_id) : null),
      taskId: agent.taskId ?? (agent.task_id ? String(agent.task_id) : null),
      statusKey: st,
      slotType: 'lounge',
      slotIndex,
      spriteKey,
      activity,
      clickableAction: 'startle',
    };
  });

  const shownQueued = lounge.filter((a) => a.statusKey === 'queued').length;
  const shownCompleted = lounge.filter((a) => a.statusKey === 'completed').length;

  const countRunning = toNonNegInt(c.runningTasks ?? c.running_tasks);
  const countNeedsInput = toNonNegInt(c.needsInputCount ?? c.needs_input_count);
  const countFailed = toNonNegInt(c.failedTasks ?? c.failed_tasks);
  const countQueued = toNonNegInt(c.queuedTasks ?? c.queued_tasks);
  const countCompleted = toNonNegInt(c.completedTasks ?? c.completed_tasks);

  const totalActiveTasks = Math.max(deskCandidates.length, countRunning + countNeedsInput + countFailed);
  const overflowActiveCount = Math.max(0, totalActiveTasks - desks.length);
  const overflowQueuedCount = Math.max(0, Math.max(queuedAgents.length, countQueued) - shownQueued);
  const overflowCompletedCount = Math.max(
    0,
    Math.max(completedAgents.length, countCompleted) - shownCompleted
  );

  const actors = [...desks, ...lounge];
  const isIdle =
    desks.length === 0 &&
    lounge.length === 0 &&
    overflowActiveCount === 0 &&
    overflowQueuedCount === 0;

  return {
    desks,
    lounge,
    actors,
    overflowActiveCount,
    overflowQueuedCount,
    overflowCompletedCount,
    isIdle,
    hasActiveDesks: desks.length > 0,
    totalVisible: actors.length,
  };
}

export function createMiniOfficeRenderer(options = {}) {
  const opts = options && typeof options === 'object' ? options : {};
  const TILE = 16;
  const COLS = 23;
  const ROWS = 7;
  const WIDTH = typeof MINI_OFFICE_WIDTH === 'number' ? MINI_OFFICE_WIDTH : COLS * TILE;
  const HEIGHT = typeof MINI_OFFICE_HEIGHT === 'number' ? MINI_OFFICE_HEIGHT : ROWS * TILE;

  const canvas = opts.canvas || null;
  const rawSprites = opts.sprites && typeof opts.sprites === 'object' ? opts.sprites : {};
  const getTheme = typeof opts.getTheme === 'function' ? opts.getTheme : () => 'dark';
  const getMotionMode = typeof opts.getMotionMode === 'function' ? opts.getMotionMode : () => 'normal';
  const onCaptionChange = typeof opts.onCaptionChange === 'function' ? opts.onCaptionChange : null;
  const onOpenTask = typeof opts.onOpenTask === 'function' ? opts.onOpenTask : null;
  const showCanvasOverflowBadges = opts.showCanvasOverflowBadges === true;

  const DEFAULT_MESSAGES = {
    stage_more_active: '+{count} active',
    stage_more_queued: '+{count} queued',
    stage_more_done: '\u2713{count} done',
    coffee_brewing: 'Brewing fresh coffee \u2615',
    slacker_startled: '{name} jumped and pretended to code!',
    idle_office_hint: 'Office idle \u00b7 Pet gitcat or tap coffee machine',
    pet_thanks: 'Purring happily \u2665',
    desk_lamp_on: 'Desk lamp switched on',
    desk_lamp_off: 'Desk lamp switched off',
    desk_duck_quack: 'Rubber duck debug: Quack!',
    desk_lucky_cat_wave: 'Lucky cat waves for zero bugs',
  };

  const translate = (key, params) => {
    const p = params && typeof params === 'object' ? params : {};
    if (typeof opts.t === 'function') {
      const custom = opts.t(key, p);
      if (typeof custom === 'string' && custom.length > 0 && custom !== key) {
        return custom;
      }
      if (!Object.prototype.hasOwnProperty.call(DEFAULT_MESSAGES, key)) {
        return String(custom ?? key);
      }
    }
    const tpl = Object.prototype.hasOwnProperty.call(DEFAULT_MESSAGES, key)
      ? DEFAULT_MESSAGES[key]
      : key;
    return String(tpl).replace(/\{(\w+)\}/g, (m, k) =>
      Object.prototype.hasOwnProperty.call(p, k) ? String(p[k]) : m
    );
  };

  // --- Palettes aligned 1:1 with main office renderer (ui/src/office/renderer.ts) ---
  const FLOOR_WOOD_PALETTES = {
    light: {
      oak: {
        planks: ['#e6cfa9', '#e1c8a0', '#dcc198', '#d7bb90'],
        grain: '#cfb183',
        seam: '#c7a77b',
        highlight: '#eedbb9',
      },
      honey: {
        planks: ['#e9d3ad', '#e4cca4', '#dfc59b', '#dabf93'],
        grain: '#d2b484',
        seam: '#c9a87b',
        highlight: '#f1dfbe',
      },
    },
    dark: {
      oak: {
        planks: ['#6c5640', '#66513c', '#5f4b37', '#594633'],
        grain: '#52402e',
        seam: '#483728',
        highlight: '#765f48',
      },
      honey: {
        planks: ['#725a43', '#6b543e', '#644e39', '#5e4935'],
        grain: '#564330',
        seam: '#4c3929',
        highlight: '#7c634b',
      },
    },
  };

  const CARPET_RUG_PALETTES = {
    light: {
      base: '#d8c3a5',
      weave: '#ccb595',
      weaveLight: '#e2cfaf',
      outerEdge: '#a88f6e',
      trimOuter: '#f0e3ce',
      trimInner: '#8f7554',
      fringe: '#ebd9be',
      shadow: 'rgba(68, 42, 22, 0.22)',
    },
    dark: {
      base: '#7d6b55',
      weave: '#71604c',
      weaveLight: '#89765f',
      outerEdge: '#574938',
      trimOuter: '#b39f84',
      trimInner: '#5c4d3b',
      fringe: '#9e8b72',
      shadow: 'rgba(10, 6, 4, 0.36)',
    },
  };

  const GLASS_PARTITION_PALETTES = {
    light: {
      frameOuter: '#1c2026',
      frameMain: '#2d333b',
      frameHighlight: '#545d68',
      hardwareCap: '#3d444d',
      jointClip: 'rgba(45, 51, 59, 0.42)',
      glassBody: 'rgba(147, 213, 236, 0.34)',
      glassDepth: 'rgba(100, 174, 206, 0.46)',
      glassHighlight: 'rgba(240, 250, 255, 0.72)',
      glassSheen: 'rgba(224, 244, 254, 0.36)',
      floorShadow: 'rgba(38, 28, 18, 0.14)',
      postBaseShadow: 'rgba(30, 22, 14, 0.28)',
    },
    dark: {
      frameOuter: '#0b0d11',
      frameMain: '#191e26',
      frameHighlight: '#3b4454',
      hardwareCap: '#272e3a',
      jointClip: 'rgba(71, 85, 105, 0.48)',
      glassBody: 'rgba(94, 182, 224, 0.26)',
      glassDepth: 'rgba(56, 134, 178, 0.38)',
      glassHighlight: 'rgba(186, 230, 253, 0.50)',
      glassSheen: 'rgba(147, 213, 245, 0.24)',
      floorShadow: 'rgba(4, 8, 16, 0.32)',
      postBaseShadow: 'rgba(4, 8, 16, 0.50)',
    },
  };

  const ARCHITECTURAL_PALETTES = {
    light: {
      wallUpper: '#eee5d8',
      wallLower: '#e3d7c6',
      wallSpeckLight: '#f6efe6',
      wallSpeckDark: '#dfd2bf',
      crownTop: '#b89a78',
      crownBottom: '#d5c6b3',
      railTop: '#f5eee3',
      railBottom: '#d5c6b3',
      baseboardHighlight: '#c99e6e',
      baseboardBody: '#8b5e3c',
      wallAoStops: [
        'rgba(62, 38, 18, 0.16)',
        'rgba(62, 38, 18, 0.09)',
        'rgba(62, 38, 18, 0.04)',
      ],
      thresholdWood: {
        main: '#9e744c',
        edge: '#735032',
        highlight: '#b58a5f',
      },
      contactShadowInner: 'rgba(56, 36, 18, 0.20)',
      contactShadowOuter: 'rgba(56, 36, 18, 0.09)',
    },
    dark: {
      wallUpper: '#352c25',
      wallLower: '#2c241e',
      wallSpeckLight: '#3d332b',
      wallSpeckDark: '#261f1a',
      crownTop: '#382c24',
      crownBottom: '#241e1b',
      railTop: '#493e38',
      railBottom: '#241e1b',
      baseboardHighlight: '#6e523a',
      baseboardBody: '#3d2a1c',
      wallAoStops: [
        'rgba(10, 6, 3, 0.34)',
        'rgba(10, 6, 3, 0.20)',
        'rgba(10, 6, 3, 0.09)',
      ],
      thresholdWood: {
        main: '#523b28',
        edge: '#332316',
        highlight: '#664a33',
      },
      contactShadowInner: 'rgba(8, 5, 3, 0.34)',
      contactShadowOuter: 'rgba(8, 5, 3, 0.16)',
    },
  };

  const WINDOW_FRAME_PALETTES = {
    light: {
      frameOuter: '#1c2026',
      frameInner: '#2d333b',
      mullionSeam: '#262c34',
      innerTopShadow: 'rgba(15, 23, 42, 0.22)',
      sillTop: '#4a535e',
      glassSheenPrimary: 'rgba(255, 255, 255, 0.18)',
      glassSheenSoft: 'rgba(255, 255, 255, 0.08)',
    },
    dark: {
      frameOuter: '#0b0d11',
      frameInner: '#191e26',
      mullionSeam: '#141922',
      innerTopShadow: 'rgba(2, 6, 16, 0.42)',
      sillTop: '#2d3544',
      glassSheenPrimary: 'rgba(186, 230, 253, 0.12)',
      glassSheenSoft: 'rgba(186, 230, 253, 0.05)',
    },
  };

  const DAY_CITY_PALETTE = [
    { body: '#6883a0', edge: '#7f9bb8', pane: '#97b4cf' },
    { body: '#55708e', edge: '#6b87a6', pane: '#83a0be' },
    { body: '#465e7a', edge: '#5a7391', pane: '#718ca8' },
  ];

  const NIGHT_CITY_PALETTE = [
    { body: '#142240', edge: '#20345c' },
    { body: '#0f1a33', edge: '#192a4d' },
    { body: '#0a1326', edge: '#142240' },
  ];

  const DAY_CLOUD_SHAPES = [
    [
      [2, 0, false], [3, 0, false], [4, 0, false], [5, 0, false], [6, 0, false],
      [1, 1, false], [2, 1, false], [3, 1, false], [4, 1, false], [5, 1, false], [6, 1, false], [7, 1, false],
      [0, 2, true], [1, 2, true], [2, 2, true], [3, 2, true], [4, 2, true], [5, 2, true], [6, 2, true], [7, 2, true], [8, 2, true],
    ],
    [
      [2, 0, false], [3, 0, false], [4, 0, false], [5, 0, false], [6, 0, false], [7, 0, false], [8, 0, false],
      [0, 1, true], [1, 1, true], [2, 1, true], [3, 1, true], [4, 1, true], [5, 1, true], [6, 1, true], [7, 1, true], [8, 1, true], [9, 1, true], [10, 1, true],
    ],
    [
      [1, 0, false], [2, 0, false], [3, 0, false], [6, 0, false], [7, 0, false], [8, 0, false],
      [0, 1, false], [1, 1, false], [2, 1, false], [3, 1, false], [4, 1, false], [5, 1, false], [6, 1, false], [7, 1, false], [8, 1, false], [9, 1, false],
      [1, 2, true], [2, 2, true], [3, 2, true], [4, 2, true], [5, 2, true], [6, 2, true], [7, 2, true], [8, 2, true],
    ],
  ];

  const ROLE_FALLBACK_COLORS = {
    scout: '#38bdf8',
    planner: '#a78bfa',
    builder: '#4ade80',
    qa: '#fbbf24',
    chief: '#f87171',
    reviewer: '#f472b6',
  };

  // --- Spatial grid layout (23 cols x 7 rows, 16px integer grid) ---
  // Panoramic windows in wall rows 0..1 (32x32 1:1 native scale; cols 16..19 merge into a 64px wide window)
  const PANORAMIC_WINDOWS = [
    { id: 'win-work-0', col: 2, row: 0, w: 2, h: 2, adjLeft: false, adjRight: false, isMoon: false, urban: 0.92 },
    { id: 'win-work-1', col: 8, row: 0, w: 2, h: 2, adjLeft: false, adjRight: false, isMoon: true, urban: 0.88 },
    { id: 'win-lounge-0', col: 16, row: 0, w: 2, h: 2, adjLeft: false, adjRight: true, isMoon: false, urban: 0.62 },
    { id: 'win-lounge-1', col: 18, row: 0, w: 2, h: 2, adjLeft: true, adjRight: false, isMoon: false, urban: 0.38 },
  ];

  const GLASS_PARTITION_X = 13 * TILE; // col 13 left seam x = 208 (4px wide -> 208..211)
  const CARPET_BOUNDS = { minCol: 14, maxCol: 21, minRow: 3, maxRow: 5 };

  // 3 facing-up workstations along left bay (cols 0..12), leaving rows 5..6 (32px) as open wood corridor
  const DESK_SLOTS = [
    {
      index: 0,
      col: 1,
      row: 2,
      deskX: 1 * TILE, // 16
      deskY: 2 * TILE, // 32
      chairCol: 2,
      chairRow: 4,
      chairX: 2 * TILE, // 32
      chairY: 5 * TILE - 32 - 2, // 46 (seatOffsetY = -2)
      chairKey: 'ergo_chair_back',
      charX: 2 * TILE, // 32
      charY: 5 * TILE - 2 - 32 + 2, // 48
      monitorCol: 3,
      monitorX: 3 * TILE, // 48
      monitorY: 2 * TILE, // 32
      monitorOrientation: 'landscape',
      laptopCol: 2,
      laptopX: 2 * TILE, // 32
      laptopY: 2 * TILE + 7, // 39
      laptopFinish: 'silver',
      propId: 'desk-0-lamp',
      propKind: 'lamp',
      propCol: 1,
      propX: 1 * TILE, // 16
      propY: 2 * TILE + 7, // 39
      propFlipX: true, // Left-side desk lamp flips horizontally so shade points inward
    },
    {
      index: 1,
      col: 5,
      row: 2,
      deskX: 5 * TILE, // 80
      deskY: 2 * TILE, // 32
      chairCol: 6,
      chairRow: 4,
      chairX: 6 * TILE, // 96
      chairY: 5 * TILE - 32 - 2, // 46
      chairKey: 'ergo_chair_exec_back',
      charX: 6 * TILE, // 96
      charY: 5 * TILE - 2 - 32 + 2, // 48
      monitorCol: 5,
      monitorX: 5 * TILE, // 80
      monitorY: 2 * TILE, // 32
      monitorOrientation: 'portrait',
      laptopCol: 6,
      laptopX: 6 * TILE, // 96
      laptopY: 2 * TILE + 7, // 39
      laptopFinish: 'gray',
      propId: 'desk-1-duck',
      propKind: 'duck',
      propCol: 7,
      propX: 7 * TILE, // 112
      propY: 2 * TILE + 7, // 39
      propFlipX: false,
    },
    {
      index: 2,
      col: 9,
      row: 2,
      deskX: 9 * TILE, // 144
      deskY: 2 * TILE, // 32
      chairCol: 10,
      chairRow: 4,
      chairX: 10 * TILE, // 160
      chairY: 5 * TILE - 32 - 2, // 46
      chairKey: 'ergo_chair_back',
      charX: 10 * TILE, // 160
      charY: 5 * TILE - 2 - 32 + 2, // 48
      monitorCol: 11,
      monitorX: 11 * TILE, // 176
      monitorY: 2 * TILE, // 32
      monitorOrientation: 'landscape',
      laptopCol: 10,
      laptopX: 10 * TILE, // 160
      laptopY: 2 * TILE + 7, // 39
      laptopFinish: 'silver',
      propId: 'desk-2-lucky-cat',
      propKind: 'lucky_cat',
      propCol: 9,
      propX: 9 * TILE, // 144
      propY: 2 * TILE + 7, // 39
      propFlipX: false,
    },
  ];

  const DESK_PROPS = DESK_SLOTS.map((s) => ({
    propId: s.propId,
    propKind: s.propKind,
    deskIndex: s.index,
    col: s.propCol,
    row: s.row,
    x: s.propX,
    y: s.propY,
    w: 16,
    h: 16,
  }));

  // Right 10-col lounge furniture (cols 13..22)
  const COFFEE_TABLE_POS = { col: 14, row: 2, x: 14 * TILE, y: 2 * TILE, w: 32, h: 32 };
  const COFFEE_BOX = {
    x: 14 * TILE, // 224
    y: 2 * TILE, // 32
    w: 32,
    h: 32,
    machineX: 14 * TILE, // 224
    machineY: 2 * TILE + 3, // 35 (tabletop inset 3)
    cupX: 15 * TILE, // 240
    cupY: 2 * TILE + 3, // 35
  };
  const SOFA_POS = { col: 17, row: 2, x: 17 * TILE, y: 2 * TILE, w: 32, h: 16 };
  const PLANT_POS = { col: 20, row: 2, x: 20 * TILE, y: 2 * TILE, w: 16, h: 32 };
  const CAT_TREE_POS = { col: 22, row: 2, x: 22 * TILE, y: 3 * TILE - 32, w: 16, h: 32 }; // 16x16 footprint at row 2 -> y = 16..47

  // Named exclusive lounge anchors (anti-overlap engine, MIN_LOUNGE_SEPARATION = 20px)
  const MIN_LOUNGE_SEPARATION = 20;
  const LOUNGE_MIN_X = 218;
  const LOUNGE_MAX_X = 330;
  const LOUNGE_WALK_Y = 50; // row 4 standing y (foot at y = 80)

  const LOUNGE_ANCHORS = [
    {
      id: 'sofa_left',
      col: 17,
      row: 2,
      x: 17 * TILE, // 272
      y: 3 * TILE - 3 - 32 + 2, // 15 (SOFA_FRONT at row 2, seatOffsetY = -3 -> foot 45)
      facing: 'down',
      seated: true,
      seatOffsetY: -3,
    },
    {
      id: 'coffee_left',
      col: 14,
      row: 4,
      x: 14 * TILE - 4, // 220 (24px clear of coffee_right=244, 8px clear of glass partition)
      y: LOUNGE_WALK_Y, // 50
      facing: 'up',
      seated: false,
      seatOffsetY: 0,
    },
    {
      id: 'sofa_right',
      col: 18,
      row: 2,
      x: 18 * TILE, // 288
      y: 3 * TILE - 3 - 32 + 2, // 15
      facing: 'down',
      seated: true,
      seatOffsetY: -3,
    },
    {
      id: 'coffee_right',
      col: 15,
      row: 4,
      x: 15 * TILE + 4, // 244 (>= 20px from coffee_left=220 and >= 20px from sofa_left=272)
      y: LOUNGE_WALK_Y, // 50
      facing: 'up',
      seated: false,
      seatOffsetY: 0,
    },
    {
      id: 'plant_chill',
      col: 20,
      row: 4,
      x: 20 * TILE, // 320 (>= 32px from sofa_right=288)
      y: LOUNGE_WALK_Y, // 50
      facing: 'down',
      seated: false,
      seatOffsetY: 0,
    },
  ];

  const LOUNGE_ANCHOR_BY_ID = Object.create(null);
  for (let i = 0; i < LOUNGE_ANCHORS.length; i += 1) {
    LOUNGE_ANCHOR_BY_ID[LOUNGE_ANCHORS[i].id] = LOUNGE_ANCHORS[i];
  }

  // Resident gitcat home cushion near cat_tree at carpet edge (cols 21..22, row 5)
  const CAT_HOME = { cx: 348, cy: 92, w: 28, h: 30 };

  // --- Runtime caches & simulation state ---
  const imageCache = Object.create(null);
  const loadedFlags = Object.create(null);
  let destroyed = false;
  let running = false;
  let rafId = null;
  let lastFrameMs = 0;
  let lastRenderMs = 0;
  let simTimeMs = 0;

  let stageModel = {
    desks: [],
    lounge: [],
    actors: [],
    overflowActiveCount: 0,
    overflowQueuedCount: 0,
    overflowCompletedCount: 0,
    isIdle: true,
    hasActiveDesks: false,
    totalVisible: 0,
  };
  let hoveredRunId = null;
  let hoveredIsActiveRun = false;

  const loungeSimByKey = Object.create(null);
  const startledUntilByKey = Object.create(null);
  const prevStatusByKey = Object.create(null);
  let prevCompletedTotal = null;
  let catPetUntilMs = 0;
  let coffeeBrewUntilMs = 0;
  let lampManualOverride = null; // null = auto (theme/occupied), boolean = user manual toggle
  const propFeedbackById = Object.create(null); // propId -> { untilMs, kind, variant }

  const catSim = {
    x: CAT_HOME.cx,
    y: CAT_HOME.cy,
    targetX: CAT_HOME.cx,
    targetY: CAT_HOME.cy,
    facing: 'down', // 'down' | 'left' | 'right'
    mode: 'sleep', // 'sleep' | 'walk_out' | 'stretch' | 'walk_home'
    nextActionMs: 7600,
  };

  let particles = [];
  let particleSeq = 0;
  let lastSmokeSpawnMs = 0;
  let lastSteamSpawnMs = 0;
  let lastZzzSpawnMs = 0;

  function hashInt(n) {
    let x = (Math.trunc(n) ^ 0x9e3779b9) >>> 0;
    x = Math.imul(x ^ (x >>> 16), 0x85ebca6b) >>> 0;
    x = Math.imul(x ^ (x >>> 13), 0xc2b2ae35) >>> 0;
    return (x ^ (x >>> 16)) >>> 0;
  }

  function posMod(n, m) {
    return ((n % m) + m) % m;
  }

  function currentNowMs() {
    if (typeof globalThis.performance === 'object' && typeof globalThis.performance?.now === 'function') {
      return globalThis.performance.now();
    }
    return Date.now();
  }

  function effectiveNowMs() {
    const realNow = currentNowMs();
    if (lastRenderMs > 0 && Math.abs(lastRenderMs - realNow) > 500) {
      return lastRenderMs;
    }
    return realNow;
  }

  function resolveImage(key) {
    if (!key) return null;
    if (loadedFlags[key] === true && imageCache[key]) {
      return imageCache[key];
    }
    if (loadedFlags[key] === 'loading' || loadedFlags[key] === 'error') {
      return null;
    }
    const src = rawSprites[key];
    if (!src) return null;
    if (typeof src === 'object' && src !== null && (src.complete || src.width > 0)) {
      imageCache[key] = src;
      loadedFlags[key] = true;
      return src;
    }
    if (typeof src !== 'string' || typeof globalThis.Image !== 'function') {
      loadedFlags[key] = 'error';
      return null;
    }
    try {
      const img = new globalThis.Image();
      loadedFlags[key] = 'loading';
      imageCache[key] = img;
      img.onload = () => {
        loadedFlags[key] = true;
        if (!destroyed) {
          renderFrame(currentNowMs());
        }
      };
      img.onerror = () => {
        loadedFlags[key] = 'error';
      };
      img.src = src;
      if (img.complete && img.naturalWidth > 0) {
        loadedFlags[key] = true;
        return img;
      }
    } catch (_err) {
      loadedFlags[key] = 'error';
    }
    return null;
  }

  if (typeof globalThis.Image === 'function') {
    for (const k of Object.keys(rawSprites)) {
      resolveImage(k);
    }
  }

  function getContext() {
    if (!canvas || typeof canvas.getContext !== 'function') return null;
    try {
      return canvas.getContext('2d');
    } catch (_err) {
      return null;
    }
  }

  function ensureCanvasBackingStore(ctx) {
    if (!canvas) return 1;
    const rawDpr =
      typeof globalThis.devicePixelRatio === 'number' &&
      Number.isFinite(globalThis.devicePixelRatio) &&
      globalThis.devicePixelRatio > 0
        ? globalThis.devicePixelRatio
        : 1;
    const dpr = Math.min(3, Math.max(1, rawDpr));
    const targetW = Math.round(WIDTH * dpr);
    const targetH = Math.round(HEIGHT * dpr);
    if (canvas.width !== targetW) canvas.width = targetW;
    if (canvas.height !== targetH) canvas.height = targetH;
    if (ctx && typeof ctx.setTransform === 'function') {
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }
    if (ctx) {
      ctx.imageSmoothingEnabled = false;
    }
    return dpr;
  }

  function isDeskLampOn(isSeatOccupied, isDark) {
    if (typeof lampManualOverride === 'boolean') {
      return lampManualOverride;
    }
    return Boolean(isDark || isSeatOccupied);
  }

  function getCurrentCatBox() {
    const cx = Math.round(catSim.x);
    const cy = Math.round(catSim.y);
    return {
      x: cx - 14,
      y: cy - 28,
      w: CAT_HOME.w,
      h: CAT_HOME.h,
      cx,
      cy,
      homeX: CAT_HOME.cx,
      homeY: CAT_HOME.cy,
    };
  }

  function spawnParticle(p) {
    if (particles.length >= 56) {
      particles.shift();
    }
    particleSeq += 1;
    particles.push({
      id: particleSeq,
      kind: p.kind || 'dot',
      x: p.x,
      y: p.y,
      vx: p.vx || 0,
      vy: p.vy || -12,
      lifeMs: 0,
      maxLifeMs: p.maxLifeMs || 1200,
      color: p.color || '#ffffff',
      size: p.size || 2,
      text: p.text || '',
    });
  }

  function spawnCelebrationBurst(cx, cy) {
    const colors = ['#4ade80', '#34d399', '#facc15', '#38bdf8', '#f472b6'];
    for (let i = 0; i < 10; i += 1) {
      const angle = (-Math.PI * 0.85) + (i / 9) * (Math.PI * 0.7);
      const speed = 14 + ((i * 7) % 12);
      spawnParticle({
        kind: i % 3 === 0 ? 'star' : 'confetti',
        x: cx + ((i % 3) - 1) * 3,
        y: cy,
        vx: Math.cos(angle) * speed,
        vy: Math.sin(angle) * speed - 8,
        maxLifeMs: 950 + (i % 4) * 180,
        color: colors[i % colors.length],
        size: i % 2 === 0 ? 2 : 1.5,
      });
    }
  }

  // --- Exclusive Named-Anchor Lounge Simulation (Anti-Overlap Engine) ---
  function getOtherLoungeSim(selfKey) {
    for (const k of Object.keys(loungeSimByKey)) {
      if (k !== selfKey && loungeSimByKey[k]) {
        return loungeSimByKey[k];
      }
    }
    return null;
  }

  function pickInitialAnchor(selfKey, index) {
    const other = getOtherLoungeSim(selfKey);
    const preferredOrder =
      index === 0
        ? ['sofa_left', 'coffee_left', 'sofa_right', 'plant_chill', 'coffee_right']
        : ['coffee_left', 'sofa_left', 'plant_chill', 'sofa_right', 'coffee_right'];

    for (let i = 0; i < preferredOrder.length; i += 1) {
      const cand = LOUNGE_ANCHOR_BY_ID[preferredOrder[i]];
      if (!cand) continue;
      if (!other) return cand;
      if (cand.id === other.anchorId || cand.id === other.targetAnchorId) continue;
      if (Math.abs(cand.x - other.x) < MIN_LOUNGE_SEPARATION) continue;
      if (Math.abs(cand.x - other.targetX) < MIN_LOUNGE_SEPARATION) continue;
      return cand;
    }
    return index === 0 ? LOUNGE_ANCHOR_BY_ID.coffee_left : LOUNGE_ANCHOR_BY_ID.plant_chill;
  }

  function ensureLoungeActorSim(actor, index) {
    const key = actor.key || `lounge-${index}`;
    let sim = loungeSimByKey[key];
    if (!sim) {
      const anchor = pickInitialAnchor(key, index);
      sim = {
        key,
        anchorId: anchor.id,
        targetAnchorId: anchor.id,
        x: anchor.x,
        y: anchor.y,
        targetX: anchor.x,
        targetY: anchor.y,
        facing: anchor.facing,
        seated: anchor.seated,
        mode: 'idle', // 'idle' | 'walk' | 'sip' | 'startled'
        modeUntilMs: simTimeMs + 1800 + index * 900,
        bubble: null,
        bubbleUntilMs: 0,
        phaseSeed: (index + 1) * 137 + (hashInt(key.length * 31 + index) % 97),
      };
      loungeSimByKey[key] = sim;
    }
    return sim;
  }

  function enforceLoungeSeparation(loungeList) {
    if (!Array.isArray(loungeList) || loungeList.length < 2) return;
    const k0 = loungeList[0].key || 'lounge-0';
    const k1 = loungeList[1].key || 'lounge-1';
    const s0 = loungeSimByKey[k0];
    const s1 = loungeSimByKey[k1];
    if (!s0 || !s1) return;

    // Never share the same anchor ID
    if (s0.anchorId === s1.anchorId || s0.targetAnchorId === s1.targetAnchorId) {
      const leftFirst = s0.x <= s1.x;
      const leftSim = leftFirst ? s0 : s1;
      const rightSim = leftFirst ? s1 : s0;
      const fallbackLeft = LOUNGE_ANCHOR_BY_ID.coffee_left;
      const fallbackRight =
        Math.abs(LOUNGE_ANCHOR_BY_ID.sofa_left.x - leftSim.x) >= MIN_LOUNGE_SEPARATION
          ? LOUNGE_ANCHOR_BY_ID.sofa_left
          : LOUNGE_ANCHOR_BY_ID.plant_chill;
      if (rightSim.targetAnchorId === leftSim.targetAnchorId || rightSim.anchorId === leftSim.anchorId) {
        if (Math.abs(fallbackRight.x - leftSim.x) >= MIN_LOUNGE_SEPARATION) {
          rightSim.anchorId = fallbackRight.id;
          rightSim.targetAnchorId = fallbackRight.id;
          rightSim.targetX = fallbackRight.x;
          rightSim.targetY = fallbackRight.y;
          rightSim.x = Math.max(rightSim.x, leftSim.x + MIN_LOUNGE_SEPARATION);
        } else {
          leftSim.anchorId = fallbackLeft.id;
          leftSim.targetAnchorId = fallbackLeft.id;
          leftSim.targetX = fallbackLeft.x;
          leftSim.targetY = fallbackLeft.y;
          leftSim.x = Math.min(leftSim.x, rightSim.x - MIN_LOUNGE_SEPARATION);
        }
      }
    }

    const leftFirst = s0.x < s1.x || (s0.x === s1.x && s0.targetX <= s1.targetX);
    const left = leftFirst ? s0 : s1;
    const right = leftFirst ? s1 : s0;
    const gap = right.x - left.x;
    if (gap < MIN_LOUNGE_SEPARATION) {
      const deficit = MIN_LOUNGE_SEPARATION - gap;
      left.x -= deficit * 0.5;
      right.x += deficit * 0.5;
      if (left.x < LOUNGE_MIN_X) {
        left.x = LOUNGE_MIN_X;
        right.x = Math.max(right.x, left.x + MIN_LOUNGE_SEPARATION);
      }
      if (right.x > LOUNGE_MAX_X) {
        right.x = LOUNGE_MAX_X;
        left.x = Math.min(left.x, right.x - MIN_LOUNGE_SEPARATION);
      }
    }
  }

  function syncLoungeSims() {
    const activeKeys = new Set();
    const list = Array.isArray(stageModel.lounge) ? stageModel.lounge : [];
    for (let i = 0; i < list.length; i += 1) {
      const actor = list[i];
      const key = actor.key || `lounge-${i}`;
      activeKeys.add(key);
    }
    for (const k of Object.keys(loungeSimByKey)) {
      if (!activeKeys.has(k)) {
        delete loungeSimByKey[k];
      }
    }
    for (let i = 0; i < list.length; i += 1) {
      ensureLoungeActorSim(list[i], i);
    }
    enforceLoungeSeparation(list);
  }

  function assignBrewCoffeeAnchors(isStatic) {
    const loungeList = Array.isArray(stageModel.lounge) ? stageModel.lounge : [];
    if (loungeList.length === 0) return;

    const sims = loungeList.map((actor, idx) => ensureLoungeActorSim(actor, idx));
    const ordered = sims.slice().sort((a, b) => a.x - b.x);

    for (let i = 0; i < ordered.length; i += 1) {
      const sim = ordered[i];
      const target = i === 0 ? LOUNGE_ANCHOR_BY_ID.coffee_left : LOUNGE_ANCHOR_BY_ID.coffee_right;
      sim.targetAnchorId = target.id;
      sim.targetX = target.x;
      sim.targetY = target.y;
      sim.bubble = '\u2615';
      sim.bubbleUntilMs = coffeeBrewUntilMs;
      if (isStatic) {
        sim.anchorId = target.id;
        sim.x = target.x;
        sim.y = target.y;
        sim.facing = target.facing;
        sim.seated = false;
        sim.mode = 'sip';
      } else {
        sim.seated = false;
      }
    }
    enforceLoungeSeparation(loungeList);
  }

  function pickNextLoungeAnchor(sim, other, roll) {
    const candidates = [];
    for (let i = 0; i < LOUNGE_ANCHORS.length; i += 1) {
      const cand = LOUNGE_ANCHORS[i];
      if (other) {
        if (cand.id === other.anchorId || cand.id === other.targetAnchorId) continue;
        if (Math.abs(cand.x - other.x) < MIN_LOUNGE_SEPARATION) continue;
        if (Math.abs(cand.x - other.targetX) < MIN_LOUNGE_SEPARATION) continue;
        // Preserve left/right topological order so walking trajectories never cross
        if (sim.x <= other.x) {
          const boundRight = Math.min(other.x, other.targetX) - MIN_LOUNGE_SEPARATION;
          if (cand.x > boundRight) continue;
        } else {
          const boundLeft = Math.max(other.x, other.targetX) + MIN_LOUNGE_SEPARATION;
          if (cand.x < boundLeft) continue;
        }
      }
      candidates.push(cand);
    }
    if (candidates.length === 0) {
      return LOUNGE_ANCHOR_BY_ID[sim.anchorId] || LOUNGE_ANCHORS[0];
    }
    return candidates[roll % candidates.length];
  }

  function stepLoungeActorPosition(sim, dtSec, speed) {
    const targetAnchor = LOUNGE_ANCHOR_BY_ID[sim.targetAnchorId] || LOUNGE_ANCHOR_BY_ID[sim.anchorId];
    const dx = sim.targetX - sim.x;
    const dy = sim.targetY - sim.y;

    if (Math.abs(dx) <= 0.8 && Math.abs(dy) <= 0.8) {
      sim.x = sim.targetX;
      sim.y = sim.targetY;
      sim.anchorId = sim.targetAnchorId;
      if (targetAnchor) {
        sim.facing = targetAnchor.facing;
        sim.seated = Boolean(targetAnchor.seated);
      }
      return false; // arrived
    }

    sim.seated = false;
    let budget = speed * dtSec;

    // Step off elevated sofa down to floor walkway before moving horizontally
    if (Math.abs(dx) > 1 && sim.y < LOUNGE_WALK_Y) {
      const stepDown = Math.min(budget, LOUNGE_WALK_Y - sim.y);
      sim.y += stepDown;
      sim.facing = 'down';
      budget -= stepDown;
    }

    // Horizontal movement along lounge floor
    if (budget > 0 && Math.abs(sim.targetX - sim.x) > 0.5) {
      const remX = sim.targetX - sim.x;
      const stepX = Math.sign(remX) * Math.min(Math.abs(remX), budget);
      sim.x += stepX;
      sim.facing = remX >= 0 ? 'right' : 'left';
      budget -= Math.abs(stepX);
    }

    // Step vertically onto target anchor (e.g. sitting onto sofa) once X is aligned
    if (budget > 0 && Math.abs(sim.targetX - sim.x) <= 0.8 && Math.abs(sim.targetY - sim.y) > 0.5) {
      const remY = sim.targetY - sim.y;
      const stepY = Math.sign(remY) * Math.min(Math.abs(remY), budget);
      sim.y += stepY;
      sim.facing = remY < 0 ? 'up' : 'down';
    }

    if (Math.abs(sim.targetX - sim.x) <= 0.8 && Math.abs(sim.targetY - sim.y) <= 0.8) {
      sim.x = sim.targetX;
      sim.y = sim.targetY;
      sim.anchorId = sim.targetAnchorId;
      if (targetAnchor) {
        sim.facing = targetAnchor.facing;
        sim.seated = Boolean(targetAnchor.seated);
      }
      return false;
    }
    return true; // still walking
  }

  function updateCatSimulation(nowMs, dtSec, isStatic) {
    if (isStatic) {
      catSim.x = CAT_HOME.cx;
      catSim.y = CAT_HOME.cy;
      catSim.facing = 'down';
      catSim.mode = 'sleep';
      return;
    }

    if (nowMs < catPetUntilMs) {
      return;
    }

    if (catSim.mode === 'sleep') {
      if (nowMs >= catSim.nextActionMs) {
        const roll = hashInt(Math.floor(nowMs / 500) + 71) % 100;
        const targetX = 252 + (roll % 56); // Front corridor row 5..6 (x = 252..307)
        catSim.mode = 'walk_out';
        catSim.targetX = targetX;
        catSim.targetY = 96;
        catSim.facing = 'left';
      }
    } else if (catSim.mode === 'walk_out') {
      const dx = catSim.targetX - catSim.x;
      const dy = catSim.targetY - catSim.y;
      const dist = Math.hypot(dx, dy);
      const step = 18 * dtSec;
      if (dist <= Math.max(0.8, step)) {
        catSim.x = catSim.targetX;
        catSim.y = catSim.targetY;
        catSim.mode = 'stretch';
        catSim.facing = 'down';
        catSim.nextActionMs = nowMs + 1500;
      } else {
        catSim.x += (dx / dist) * step;
        catSim.y += (dy / dist) * step;
        catSim.facing = dx <= 0 ? 'left' : 'right';
      }
    } else if (catSim.mode === 'stretch') {
      if (nowMs >= catSim.nextActionMs) {
        catSim.mode = 'walk_home';
        catSim.targetX = CAT_HOME.cx;
        catSim.targetY = CAT_HOME.cy;
        catSim.facing = 'right';
      }
    } else if (catSim.mode === 'walk_home') {
      const dx = CAT_HOME.cx - catSim.x;
      const dy = CAT_HOME.cy - catSim.y;
      const dist = Math.hypot(dx, dy);
      const step = 18 * dtSec;
      if (dist <= Math.max(0.8, step)) {
        catSim.x = CAT_HOME.cx;
        catSim.y = CAT_HOME.cy;
        catSim.facing = 'down';
        catSim.mode = 'sleep';
        catSim.nextActionMs = nowMs + 8500 + (hashInt(Math.floor(nowMs)) % 4500);
      } else {
        catSim.x += (dx / dist) * step;
        catSim.y += (dy / dist) * step;
        catSim.facing = dx >= 0 ? 'right' : 'left';
      }
    }
  }

  function updateSimulation(nowMs, dtMs) {
    simTimeMs = nowMs;
    const dtSec = Math.min(0.25, Math.max(0, dtMs / 1000));
    const motion = getMotionMode();
    const isStatic = motion === 'static';

    const loungeList = Array.isArray(stageModel.lounge) ? stageModel.lounge : [];
    const coffeeBrewing = nowMs < coffeeBrewUntilMs;

    if (coffeeBrewing) {
      assignBrewCoffeeAnchors(isStatic);
    }

    for (let i = 0; i < loungeList.length; i += 1) {
      const actor = loungeList[i];
      const key = actor.key || `lounge-${i}`;
      const sim = ensureLoungeActorSim(actor, i);
      const other = getOtherLoungeSim(key);
      const isStartled = nowMs < (startledUntilByKey[key] || 0);

      if (isStartled) {
        sim.mode = 'startled';
        continue;
      }

      if (!coffeeBrewing && !isStatic && nowMs >= sim.modeUntilMs) {
        const tick = Math.floor(nowMs / 900) + sim.phaseSeed + i * 37;
        const roll = hashInt(tick) % 100;
        if (roll < 48) {
          const nextAnchor = pickNextLoungeAnchor(sim, other, roll);
          sim.targetAnchorId = nextAnchor.id;
          sim.targetX = nextAnchor.x;
          sim.targetY = nextAnchor.y;
          sim.modeUntilMs = nowMs + 2600 + (roll % 1400);
        } else {
          sim.mode = roll < 76 ? 'sip' : 'idle';
          sim.modeUntilMs = nowMs + 2000 + (roll % 1600);
          if (roll > 62) {
            sim.bubble = sim.anchorId.startsWith('coffee') || roll % 2 === 0 ? '\u2615' : '\ud83d\udcac';
            sim.bubbleUntilMs = nowMs + 1700;
          }
        }
      }

      if (!isStatic) {
        const moving = stepLoungeActorPosition(sim, dtSec, coffeeBrewing ? 44 : 22);
        sim.mode = moving ? 'walk' : coffeeBrewing ? 'sip' : sim.mode === 'walk' ? 'idle' : sim.mode;
      }

      if (sim.bubbleUntilMs > 0 && nowMs >= sim.bubbleUntilMs) {
        sim.bubble = null;
        sim.bubbleUntilMs = 0;
      }
    }

    enforceLoungeSeparation(loungeList);
    updateCatSimulation(nowMs, dtSec, isStatic);

    // Ambient particles: failed screen smoke, coffee steam, sleeping cat Zzz
    if (!isStatic) {
      const desks = Array.isArray(stageModel.desks) ? stageModel.desks : [];
      if (nowMs - lastSmokeSpawnMs >= 420) {
        let spawnedSmoke = false;
        for (let i = 0; i < desks.length; i += 1) {
          const actor = desks[i];
          if (actor && actor.statusKey === 'failed') {
            const slot = DESK_SLOTS[actor.slotIndex] || DESK_SLOTS[i];
            if (slot) {
              spawnParticle({
                kind: 'smoke',
                x: slot.monitorX + 7 + ((particleSeq % 3) - 1) * 2,
                y: slot.monitorY + 4,
                vx: ((particleSeq % 3) - 1) * 3,
                vy: -10,
                maxLifeMs: 1300,
                color: '#94a3b8',
                size: 3,
              });
              spawnedSmoke = true;
            }
          }
        }
        if (spawnedSmoke) lastSmokeSpawnMs = nowMs;
      }

      if (coffeeBrewing && nowMs - lastSteamSpawnMs >= 220) {
        lastSteamSpawnMs = nowMs;
        spawnParticle({
          kind: 'steam',
          x: COFFEE_BOX.machineX + 7 + ((particleSeq % 3) - 1) * 2,
          y: COFFEE_BOX.machineY + 1,
          vx: particleSeq % 2 === 0 ? 3 : -2,
          vy: -12,
          maxLifeMs: 1050,
          color: '#f8fafc',
          size: 2,
        });
      }

      const catSleeping = Boolean(stageModel.isIdle) && nowMs >= catPetUntilMs && catSim.mode === 'sleep';
      if (catSleeping && nowMs - lastZzzSpawnMs >= 1150) {
        lastZzzSpawnMs = nowMs;
        spawnParticle({
          kind: 'zzz',
          x: Math.round(catSim.x) + 6,
          y: Math.round(catSim.y) - 22,
          vx: 4,
          vy: -9,
          maxLifeMs: 1800,
          color: '#93c5fd',
          size: 2,
          text: particleSeq % 2 === 0 ? 'Z' : 'z',
        });
      }

      const nextParticles = [];
      for (let i = 0; i < particles.length; i += 1) {
        const p = particles[i];
        p.lifeMs += dtMs;
        if (p.lifeMs >= p.maxLifeMs) continue;
        p.x += p.vx * dtSec;
        p.y += p.vy * dtSec;
        if (p.kind === 'confetti') {
          p.vy += 22 * dtSec;
        }
        nextParticles.push(p);
      }
      particles = nextParticles;
    }
  }

  // --- Low-level pixel drawing primitives ---
  function safeDrawImage(ctx, img, sx, sy, sw, sh, dx, dy, dw, dh) {
    if (!ctx || typeof ctx.drawImage !== 'function' || !img) return false;
    try {
      if (arguments.length === 6) {
        ctx.drawImage(img, sx, sy, sw, sh);
      } else {
        ctx.drawImage(img, sx, sy, sw, sh, dx, dy, dw, dh);
      }
      return true;
    } catch (_err) {
      return false;
    }
  }

  function drawSprite1x(ctx, key, dx, dy, w, h, flipX) {
    const img = resolveImage(key);
    if (!img) return false;
    const x = Math.round(dx);
    const y = Math.round(dy);
    if (flipX && typeof ctx.save === 'function' && typeof ctx.translate === 'function' && typeof ctx.scale === 'function') {
      ctx.save();
      ctx.translate(x + w, y);
      ctx.scale(-1, 1);
      safeDrawImage(ctx, img, 0, 0, w, h, 0, 0, w, h);
      if (typeof ctx.restore === 'function') ctx.restore();
      return true;
    }
    return safeDrawImage(ctx, img, 0, 0, w, h, x, y, w, h);
  }

  function drawContactShadow(ctx, drawX, drawY, drawW, drawH, themeKey, narrow) {
    const arch = ARCHITECTURAL_PALETTES[themeKey];
    const footY = Math.round(drawY + drawH);
    const inset = narrow ? 3 : 1;
    const innerW = Math.max(4, drawW - inset * 2);
    const innerX = Math.round(drawX + Math.floor((drawW - innerW) / 2));

    ctx.fillStyle = arch.contactShadowInner;
    ctx.fillRect(innerX, footY - 1, innerW, 1);

    const outerW = Math.max(2, innerW - 2);
    const outerX = innerX + Math.floor((innerW - outerW) / 2);
    ctx.fillStyle = arch.contactShadowOuter;
    ctx.fillRect(outerX, footY, outerW, 1);
  }

  function tryPaintRadialGlow(ctx, cx, cy, radius, stops) {
    if (
      !ctx ||
      typeof ctx.createRadialGradient !== 'function' ||
      typeof ctx.beginPath !== 'function' ||
      typeof ctx.arc !== 'function' ||
      typeof ctx.fill !== 'function'
    ) {
      return;
    }
    try {
      const grad = ctx.createRadialGradient(cx, cy, 1.5, cx, cy, radius);
      if (!grad || typeof grad.addColorStop !== 'function') return;
      for (let i = 0; i < stops.length; i += 1) {
        grad.addColorStop(stops[i][0], stops[i][1]);
      }
      if (typeof ctx.save === 'function') ctx.save();
      ctx.fillStyle = grad;
      ctx.beginPath();
      ctx.arc(cx, cy, radius, 0, Math.PI * 2);
      ctx.fill();
      if (typeof ctx.restore === 'function') ctx.restore();
    } catch (_err) {
      // Gracefully skip radial glow in non-standard / mock canvas environments
    }
  }

  // --- Architectural background: plaster wall, panoramic windows, warm wood floor, carpet, glass partition ---
  function drawWallPlasterAndTrim(ctx, themeKey) {
    const arch = ARCHITECTURAL_PALETTES[themeKey];
    const wallH = TILE * 2; // 32px (rows 0..1)

    // Upper plaster body (y = 0..20) & lower wainscoting panel (y = 23..29)
    ctx.fillStyle = arch.wallUpper;
    ctx.fillRect(0, 0, WIDTH, 21);
    ctx.fillStyle = arch.wallLower;
    ctx.fillRect(0, 23, WIDTH, wallH - 23);

    // Subtle deterministic plaster grain flecks
    for (let col = 0; col < COLS; col += 1) {
      const h = hashInt(col * 173 + 29);
      const sx = col * TILE + 3 + (h % 10);
      const sy = 4 + ((h >>> 4) % 14);
      ctx.fillStyle = (h & 1) === 0 ? arch.wallSpeckLight : arch.wallSpeckDark;
      ctx.fillRect(sx, sy, 2, 1);
      if ((h & 2) !== 0) {
        ctx.fillStyle = arch.wallSpeckDark;
        ctx.fillRect(col * TILE + 2 + ((h >>> 8) % 11), 25 + ((h >>> 12) % 3), 1, 1);
      }
    }

    // Architectural crown trim (y = 0..1)
    ctx.fillStyle = arch.crownTop;
    ctx.fillRect(0, 0, WIDTH, 1);
    ctx.fillStyle = arch.crownBottom;
    ctx.fillRect(0, 1, WIDTH, 1);

    // Mid-Century chair-rail / wainscoting line (y = 21..22)
    ctx.fillStyle = arch.railTop;
    ctx.fillRect(0, 21, WIDTH, 1);
    ctx.fillStyle = arch.railBottom;
    ctx.fillRect(0, 22, WIDTH, 1);

    // 2px warm wooden baseboard at y = 30..31
    ctx.fillStyle = arch.baseboardHighlight;
    ctx.fillRect(0, wallH - 2, WIDTH, 1);
    ctx.fillStyle = arch.baseboardBody;
    ctx.fillRect(0, wallH - 1, WIDTH, 1);
  }

  function drawWallAoShadow(ctx, themeKey) {
    const arch = ARCHITECTURAL_PALETTES[themeKey];
    const seamY = TILE * 2; // y = 32
    for (let i = 0; i < arch.wallAoStops.length; i += 1) {
      ctx.fillStyle = arch.wallAoStops[i];
      ctx.fillRect(0, seamY + i, WIDTH, 1);
    }
  }

  function sampleCityColumn(relX) {
    const blockW = 24;
    const blockIdx = Math.floor(relX / blockW);
    const inBlock = posMod(relX, blockW);
    const bSeed = hashInt(blockIdx * 7919 + 104729);

    let slotIdx = 0;
    let slotStart = 0;
    let slotWidth = blockW;

    if ((bSeed & 3) === 0) {
      const s1 = 10 + ((bSeed >>> 2) % 5);
      if (inBlock < s1) {
        slotIdx = 0;
        slotStart = 0;
        slotWidth = s1;
      } else {
        slotIdx = 1;
        slotStart = s1;
        slotWidth = blockW - s1;
      }
    } else {
      const s1 = 6 + ((bSeed >>> 2) % 4);
      const s2 = s1 + 6 + ((bSeed >>> 6) % 4);
      if (inBlock < s1) {
        slotIdx = 0;
        slotStart = 0;
        slotWidth = s1;
      } else if (inBlock < s2) {
        slotIdx = 1;
        slotStart = s1;
        slotWidth = s2 - s1;
      } else {
        slotIdx = 2;
        slotStart = s2;
        slotWidth = blockW - s2;
      }
    }

    const localInBldg = inBlock - slotStart;
    const bldgHash = hashInt(blockIdx * 3571 + slotIdx * 977 + 17);
    let baseY = 14 + (bldgHash % 8);
    if (relX >= 0 && relX <= 14) {
      baseY = Math.max(baseY, 17 + (bldgHash % 4));
    }

    let topY = baseY;
    let isSpire = false;
    const roofKind = (bldgHash >>> 8) % 3;
    if (roofKind === 0 && slotWidth >= 6 && baseY >= 15) {
      if (localInBldg >= 2 && localInBldg <= slotWidth - 3) {
        topY = baseY - 1;
      }
    } else if (roofKind === 1 && slotWidth >= 5 && baseY >= 16) {
      if (localInBldg === Math.floor(slotWidth / 2)) {
        topY = baseY - (relX >= 0 && relX <= 14 ? 1 : 2);
        isSpire = true;
      }
    }

    return {
      topY: Math.max(14, Math.min(26, topY)),
      baseY: Math.max(14, Math.min(26, baseY)),
      shade: bldgHash % 3,
      isEdge: localInBldg === 0 || localInBldg === slotWidth - 1,
      isSpire,
      localInBldg,
      bldgHash,
    };
  }

  function sampleRuralColumn(relX) {
    const ridgeFloat =
      21.8 +
      Math.sin(relX * 0.031 + 0.7) * 2.0 +
      Math.sin(relX * 0.073 - 1.4) * 1.1 +
      Math.sin(relX * 0.014 + 2.2) * 0.8;
    const ridgeY = Math.max(19, Math.min(25, Math.round(ridgeFloat)));

    const treeFloat = 24.1 + Math.sin(relX * 0.055 + 2.1) * 1.1 + Math.cos(relX * 0.19 - 0.5) * 0.7;
    const treeCell = Math.floor(relX / 5);
    const treeHash = hashInt(treeCell * 1237 + 43);
    const inTree = posMod(relX, 5);
    let treeBump = 0;
    if (treeHash % 3 === 0 && (inTree === 1 || inTree === 2 || inTree === 3)) {
      treeBump = inTree === 2 ? 2 : 1;
    } else if (treeHash % 5 === 1 && inTree === 2) {
      treeBump = 1;
    }
    const treeY = Math.max(21, Math.min(26, Math.round(treeFloat) - treeBump));

    return { ridgeY, treeY };
  }

  function cityHeightAtUrban(cityTopY, urban) {
    const ramp = urban >= 0.85 ? 0 : (0.85 - urban) / 0.85;
    return Math.round(cityTopY + ramp * 9);
  }

  function isInsideGlass(lx, ly, glass) {
    return lx >= glass.x && lx < glass.x + glass.w && ly >= glass.y && ly < glass.y + glass.h;
  }

  function isInsideMoonZone(lx, ly) {
    return lx >= 19 && lx <= 27 && ly >= 4 && ly <= 12;
  }

  function drawPanoramicWindow(ctx, winSpec, themeKey, nowMs) {
    const isDark = themeKey === 'dark';
    const drawX = winSpec.col * TILE;
    const drawY = winSpec.row * TILE;
    const fullW = winSpec.w * TILE; // 32
    const fullH = winSpec.h * TILE; // 32
    const leftInset = winSpec.adjLeft ? 0 : 2;
    const rightInset = winSpec.adjRight ? 1 : 2;
    const glass = {
      x: leftInset,
      y: 2,
      w: Math.max(1, fullW - leftInset - rightInset),
      h: fullH - 5, // 27 (y = 2..28)
    };
    const centerPx = 9 * TILE; // Align moon sky clearance with col 8..9 window
    const moonWin = isDark && Boolean(winSpec.isMoon);

    // 1. 5-band sky gradient
    const bands = isDark
      ? [
          [2, 5, '#060c1d'],
          [7, 5, '#0b1633'],
          [12, 5, '#112248'],
          [17, 5, '#172e5c'],
          [22, 7, '#1f3b6e'],
        ]
      : [
          [2, 5, '#4aa4e6'],
          [7, 5, '#6ec0f0'],
          [12, 5, '#93d4f5'],
          [17, 5, '#bae4f9'],
          [22, 7, '#d8f0fc'],
        ];
    const glassBottom = glass.y + glass.h;
    for (let i = 0; i < bands.length; i += 1) {
      const [yStart, h, color] = bands[i];
      const top = Math.max(glass.y, yStart);
      const bottom = Math.min(glassBottom, yStart + h);
      if (bottom > top) {
        ctx.fillStyle = color;
        ctx.fillRect(drawX + glass.x, drawY + top, glass.w, bottom - top);
      }
    }

    // 2. Day clouds OR night stars & crescent moon
    if (!isDark) {
      const relStart = drawX + glass.x - centerPx;
      const relEnd = relStart + glass.w;
      const cellW = 36;
      const cMin = Math.floor((relStart - 12) / cellW);
      const cMax = Math.floor((relEnd + 12) / cellW);
      for (let cell = cMin; cell <= cMax; cell += 1) {
        const ch = hashInt(cell * 131 + 19);
        if (ch % 4 === 0) continue;
        const cloudRelX = cell * cellW + 3 + ((ch >>> 4) % 18);
        const cloudY = 5 + ((ch >>> 10) % 5);
        const shape = DAY_CLOUD_SHAPES[(ch >>> 16) % DAY_CLOUD_SHAPES.length];
        for (let s = 0; s < shape.length; s += 1) {
          const [dx, dy, isShade] = shape[s];
          const worldX = centerPx + cloudRelX + dx;
          const lx = worldX - drawX;
          const ly = cloudY + dy;
          if (!isInsideGlass(lx, ly, glass) || ly >= 14) continue;
          ctx.fillStyle = isShade ? '#cfe9fa' : '#f8fcff';
          ctx.fillRect(drawX + lx, drawY + ly, 1, 1);
        }
      }
    } else {
      if (moonWin) {
        const haloPixels = [
          [20, 5, 'rgba(224, 242, 254, 0.14)'], [21, 5, 'rgba(224, 242, 254, 0.22)'], [22, 5, 'rgba(224, 242, 254, 0.24)'],
          [23, 5, 'rgba(224, 242, 254, 0.20)'], [24, 5, 'rgba(224, 242, 254, 0.14)'],
          [19, 6, 'rgba(224, 242, 254, 0.14)'], [20, 6, 'rgba(254, 249, 195, 0.24)'], [25, 6, 'rgba(224, 242, 254, 0.12)'],
          [19, 7, 'rgba(224, 242, 254, 0.18)'], [20, 7, 'rgba(254, 249, 195, 0.26)'], [25, 7, 'rgba(224, 242, 254, 0.14)'],
          [19, 8, 'rgba(224, 242, 254, 0.18)'], [20, 8, 'rgba(254, 249, 195, 0.26)'], [26, 8, 'rgba(224, 242, 254, 0.12)'],
          [19, 9, 'rgba(224, 242, 254, 0.14)'], [20, 9, 'rgba(254, 249, 195, 0.24)'], [26, 9, 'rgba(224, 242, 254, 0.14)'],
          [20, 10, 'rgba(224, 242, 254, 0.18)'], [25, 10, 'rgba(254, 249, 195, 0.22)'], [26, 10, 'rgba(224, 242, 254, 0.12)'],
          [21, 11, 'rgba(224, 242, 254, 0.20)'], [22, 11, 'rgba(224, 242, 254, 0.24)'], [23, 11, 'rgba(224, 242, 254, 0.22)'],
        ];
        for (let i = 0; i < haloPixels.length; i += 1) {
          const [lx, ly, color] = haloPixels[i];
          if (!isInsideGlass(lx, ly, glass)) continue;
          ctx.fillStyle = color;
          ctx.fillRect(drawX + lx, drawY + ly, 1, 1);
        }
        const crescentPixels = [
          [22, 6, '#fef9c3'], [23, 6, '#fde68a'],
          [21, 7, '#fffbeb'], [22, 7, '#fef9c3'],
          [21, 8, '#fffbeb'], [22, 8, '#fef9c3'],
          [21, 9, '#fef9c3'], [22, 9, '#fffbeb'], [23, 9, '#fef9c3'], [25, 9, '#fde68a'],
          [22, 10, '#fde68a'], [23, 10, '#fef9c3'], [24, 10, '#fde68a'],
        ];
        for (let i = 0; i < crescentPixels.length; i += 1) {
          const [lx, ly, color] = crescentPixels[i];
          if (!isInsideGlass(lx, ly, glass)) continue;
          ctx.fillStyle = color;
          ctx.fillRect(drawX + lx, drawY + ly, 1, 1);
        }
      }

      // Sparse twinkling stars in upper night sky
      const seed = hashInt(winSpec.col * 257 + 41);
      for (let attempt = 0; attempt < 4; attempt += 1) {
        const sh = hashInt(seed + attempt * 137 + 11);
        const lx = glass.x + ((sh >>> 3) % glass.w);
        const ly = glass.y + 1 + ((sh >>> 8) % 10);
        if (!isInsideGlass(lx, ly, glass)) continue;
        if (moonWin && isInsideMoonZone(lx, ly)) continue;
        const twinkle = 0.5 + 0.5 * Math.sin((nowMs / 1000) * 0.8 + ((sh >>> 14) % 6));
        if (twinkle < 0.2) continue;
        ctx.fillStyle = attempt % 2 === 0 ? '#e0f2fe' : '#fef9c3';
        ctx.fillRect(drawX + lx, drawY + ly, 1, 1);
      }
    }

    // 3. Column-by-column skyline & distant ridge silhouette
    const lxEnd = glass.x + glass.w;
    const lyEnd = glass.y + glass.h;
    const urban = winSpec.urban;
    for (let lx = glass.x; lx < lxEnd; lx += 1) {
      const worldX = drawX + lx;
      const relX = worldX - centerPx;
      const rural = sampleRuralColumn(relX);
      const city = sampleCityColumn(relX);
      const cityDrawTop = cityHeightAtUrban(city.topY, urban);
      const cityDrawBase = cityHeightAtUrban(city.baseY, urban);
      const horizonY = Math.max(14, Math.min(27, Math.min(rural.ridgeY, rural.treeY, cityDrawTop)));

      for (let ly = horizonY; ly < lyEnd; ly += 1) {
        let color = null;
        if (urban < 0.85 && ly >= rural.ridgeY) {
          color = isDark ? '#101d3b' : ly === rural.ridgeY ? '#85b0be' : '#6c98a8';
        }
        if (cityDrawTop < lyEnd && ly >= cityDrawTop) {
          if (isDark) {
            const pal = NIGHT_CITY_PALETTE[city.shade];
            color = ly === cityDrawTop || (city.isEdge && !city.isSpire) ? pal.edge : pal.body;
            if (
              !city.isSpire &&
              !city.isEdge &&
              ly >= cityDrawBase + 2 &&
              ly <= lyEnd - 2 &&
              (ly - cityDrawBase) % 2 === 0 &&
              city.localInBldg % 2 === 1
            ) {
              const winHash = hashInt(worldX * 97 + ly * 31 + city.bldgHash);
              if (winHash % 100 < 24) {
                const warmPick = winHash % 3;
                color = warmPick === 0 ? '#fde047' : warmPick === 1 ? '#fbbf24' : '#fef08a';
              }
            }
          } else {
            const pal = DAY_CITY_PALETTE[city.shade];
            color = ly === cityDrawTop || (city.isEdge && !city.isSpire) ? pal.edge : pal.body;
            if (
              !city.isSpire &&
              !city.isEdge &&
              ly >= cityDrawBase + 2 &&
              ly <= lyEnd - 2 &&
              (ly - cityDrawBase) % 2 === 0 &&
              city.localInBldg % 2 === 1
            ) {
              const winHash = hashInt(worldX * 97 + ly * 31 + city.bldgHash);
              if (winHash % 100 < 42) {
                color = pal.pane;
              }
            }
          }
        }
        if (urban <= 0.45 && ly >= rural.treeY) {
          if (isDark) {
            color = ly === rural.treeY ? '#0e1d36' : '#091224';
          } else {
            color = ly === rural.treeY ? '#5f8f78' : ly === rural.treeY + 1 ? '#4a7763' : '#3a6251';
          }
        }
        if (color) {
          ctx.fillStyle = color;
          ctx.fillRect(drawX + lx, drawY + ly, 1, 1);
        }
      }
    }

    // 4. Diagonal glass sheen reflection
    const framePal = WINDOW_FRAME_PALETTES[themeKey];
    const startY = glass.y + 1;
    const endY = glass.y + glass.h - 1;
    const maxX = glass.x + glass.w;
    for (let ly = startY; ly < endY; ly += 1) {
      const dy = ly - startY;
      const primaryX = glass.x + 12 - Math.floor(dy * 0.55);
      for (let dx = 0; dx < 2; dx += 1) {
        const lx = primaryX + dx;
        if (lx < glass.x + 1 || lx >= maxX - 1) continue;
        if (moonWin && isInsideMoonZone(lx, ly)) continue;
        ctx.fillStyle = framePal.glassSheenPrimary;
        ctx.fillRect(drawX + lx, drawY + ly, 1, 1);
      }
      const softX = primaryX + 4;
      if (softX >= glass.x + 1 && softX < maxX - 1 && (!moonWin || !isInsideMoonZone(softX, ly))) {
        ctx.fillStyle = framePal.glassSheenSoft;
        ctx.fillRect(drawX + softX, drawY + ly, 1, 1);
      }
    }

    // 5. Slim charcoal aluminum window frame (seamless 1px mullion when adjacent)
    const leftOuter = winSpec.adjLeft ? 0 : 1;
    const rightOuter = winSpec.adjRight ? 0 : 1;
    const innerSpanX = leftOuter;
    const innerSpanW = Math.max(1, fullW - leftOuter - rightOuter);

    ctx.fillStyle = framePal.frameOuter;
    ctx.fillRect(drawX, drawY, fullW, 1);
    ctx.fillStyle = framePal.frameInner;
    ctx.fillRect(drawX + innerSpanX, drawY + 1, innerSpanW, 1);

    const sillLeft = winSpec.adjLeft ? 0 : 2;
    const sillRight = winSpec.adjRight ? fullW : fullW - 2;
    ctx.fillStyle = framePal.sillTop;
    ctx.fillRect(drawX + sillLeft, drawY + fullH - 3, Math.max(1, sillRight - sillLeft), 1);
    ctx.fillStyle = framePal.frameInner;
    ctx.fillRect(drawX + innerSpanX, drawY + fullH - 2, innerSpanW, 1);
    ctx.fillStyle = framePal.frameOuter;
    ctx.fillRect(drawX, drawY + fullH - 1, fullW, 1);

    if (!winSpec.adjLeft) {
      ctx.fillStyle = framePal.frameOuter;
      ctx.fillRect(drawX, drawY, 1, fullH);
      ctx.fillStyle = framePal.frameInner;
      ctx.fillRect(drawX + 1, drawY + 1, 1, fullH - 2);
    }
    if (!winSpec.adjRight) {
      ctx.fillStyle = framePal.frameOuter;
      ctx.fillRect(drawX + fullW - 1, drawY, 1, fullH);
      ctx.fillStyle = framePal.frameInner;
      ctx.fillRect(drawX + fullW - 2, drawY + 1, 1, fullH - 2);
    } else {
      ctx.fillStyle = framePal.mullionSeam;
      ctx.fillRect(drawX + fullW - 1, drawY + glass.y, 1, glass.h);
    }

    ctx.fillStyle = framePal.innerTopShadow;
    ctx.fillRect(drawX + glass.x, drawY + glass.y, glass.w, 1);
  }

  function drawWallProps(ctx, themeKey, nowMs) {
    const isDark = themeKey === 'dark';

    // Whiteboard at col 0..1, row 0..1 (32x32)
    if (!drawSprite1x(ctx, 'whiteboard', 0, 0, 32, 32, false)) {
      ctx.fillStyle = isDark ? '#475569' : '#94a3b8';
      ctx.fillRect(2, 4, 28, 22);
      ctx.fillStyle = '#f8fafc';
      ctx.fillRect(4, 6, 24, 18);
    }

    // 4 panoramic windows (2 in work bay, 2 merged into 64px wide window in lounge)
    for (let i = 0; i < PANORAMIC_WINDOWS.length; i += 1) {
      drawPanoramicWindow(ctx, PANORAMIC_WINDOWS[i], themeKey, nowMs);
    }

    // Wall clock at col 12, row 0..1 (16x32)
    const clockX = 12 * TILE; // 192
    if (!drawSprite1x(ctx, 'clock', clockX, 0, 16, 32, false)) {
      ctx.fillStyle = '#475569';
      ctx.fillRect(clockX + 3, 10, 10, 10);
      ctx.fillStyle = '#f8f5ee';
      ctx.fillRect(clockX + 4, 11, 8, 8);
    } else {
      // Crisp pixel clock pivot & hands
      ctx.fillStyle = '#1e293b';
      ctx.fillRect(clockX + 7, 13, 1, 3);
      ctx.fillRect(clockX + 7, 15, 3, 1);
      ctx.fillStyle = '#dc2626';
      ctx.fillRect(clockX + 7, 15, 1, 1);
    }

    // Small painting at col 21, row 0..1 (16x32)
    const paintingX = 21 * TILE; // 336
    if (!drawSprite1x(ctx, 'small_painting', paintingX, 0, 16, 32, false)) {
      ctx.fillStyle = '#78350f';
      ctx.fillRect(paintingX + 2, 7, 12, 14);
      ctx.fillStyle = '#d97706';
      ctx.fillRect(paintingX + 4, 9, 8, 10);
    }
  }

  function drawWoodPlankTile(ctx, col, row, palette) {
    const tileX = col * TILE;
    const tileY = row * TILE;
    const plankH = 4;

    for (let localY = 0; localY < TILE; localY += plankH) {
      const wy = tileY + localY;
      const h = Math.min(plankH, TILE - localY);
      const bodyH = Math.max(1, h - 1);
      const plankRow = Math.floor(wy / plankH);
      const span = 26 + (hashInt(plankRow * 53 + 7) % 7);
      const phase = hashInt(plankRow * 131 + 29) % span;

      let cursor = 0;
      while (cursor < TILE) {
        const wx = tileX + cursor;
        const shifted = wx + phase;
        const plankIdx = Math.floor(shifted / span);
        const inPlank = posMod(shifted, span);
        const segW = Math.min(TILE - cursor, span - inPlank);

        const plankHash = hashInt(plankRow * 7919 + plankIdx * 104729 + 17);
        const shadeIdx = plankHash & 3;
        ctx.fillStyle = palette.planks[shadeIdx];
        ctx.fillRect(wx, wy, segW, bodyH);

        if (bodyH >= 2) {
          const grainY = wy + ((plankHash >>> 4) % 2);
          const grainOffset = 3 + ((plankHash >>> 8) % Math.max(1, span - 10));
          const grainLen = 4 + ((plankHash >>> 12) % 4);
          const gStart = Math.max(inPlank, grainOffset);
          const gEnd = Math.min(inPlank + segW, grainOffset + grainLen);
          if (gEnd > gStart) {
            ctx.fillStyle = (plankHash & 8) === 0 ? palette.grain : palette.highlight;
            ctx.fillRect(wx + (gStart - inPlank), grainY, gEnd - gStart, 1);
          }

          const secondOffset = 14 + ((plankHash >>> 16) % Math.max(1, span - 18));
          const secondLen = 3 + ((plankHash >>> 20) % 3);
          const sStart = Math.max(inPlank, secondOffset);
          const sEnd = Math.min(inPlank + segW, secondOffset + secondLen);
          if (sEnd > sStart) {
            ctx.fillStyle = palette.grain;
            ctx.fillRect(wx + (sStart - inPlank), wy + Math.min(bodyH - 1, 2), sEnd - sStart, 1);
          }
        }

        if (inPlank === 0) {
          ctx.fillStyle = palette.seam;
          ctx.fillRect(wx, wy, 1, bodyH);
        }

        cursor += segW;
      }

      if (h >= 2) {
        ctx.fillStyle = palette.seam;
        ctx.fillRect(tileX, wy + h - 1, TILE, 1);
      }
    }
  }

  function drawWoodFloors(ctx, themeKey) {
    const wood = FLOOR_WOOD_PALETTES[themeKey];
    for (let row = 2; row < ROWS; row += 1) {
      for (let col = 0; col < COLS; col += 1) {
        const pal = col < 13 ? wood.oak : wood.honey;
        drawWoodPlankTile(ctx, col, row, pal);
      }
    }

    // Warm wooden threshold strip along col 13 boundary under glass partition
    const strip = ARCHITECTURAL_PALETTES[themeKey].thresholdWood;
    const topY = 2 * TILE;
    const stripH = (ROWS - 2) * TILE;
    const tx = GLASS_PARTITION_X - 1;
    ctx.fillStyle = strip.main;
    ctx.fillRect(tx, topY, 1, stripH);
    ctx.fillStyle = strip.edge;
    ctx.fillRect(tx + 1, topY, 1, stripH);
    ctx.fillStyle = strip.highlight;
    for (let py = topY + 4; py < topY + stripH - 2; py += 8) {
      ctx.fillRect(tx, py, 1, 2);
    }
  }

  function drawWovenCarpet(ctx, themeKey) {
    const palette = CARPET_RUG_PALETTES[themeKey];
    const { minCol, maxCol, minRow, maxRow } = CARPET_BOUNDS;

    for (let row = minRow; row <= maxRow; row += 1) {
      for (let col = minCol; col <= maxCol; col += 1) {
        const hasTop = row > minRow;
        const hasRight = col < maxCol;
        const hasBottom = row < maxRow;
        const hasLeft = col > minCol;

        const x = col * TILE;
        const y = row * TILE;
        const left = hasLeft ? x : x + 1;
        const right = hasRight ? x + TILE : x + TILE - 1;
        const top = hasTop ? y : y + 1;
        const bottom = hasBottom ? y + TILE : y + TILE - 1;
        const bodyW = right - left;
        const bodyH = bottom - top;
        if (bodyW <= 0 || bodyH <= 0) continue;

        ctx.fillStyle = palette.base;
        ctx.fillRect(left, top, bodyW, bodyH);

        const texLeft = hasLeft ? left : left + 1;
        const texRight = hasRight ? right : right - 1;
        const texTop = hasTop ? top : top + 1;
        const texBottom = hasBottom ? bottom : bottom - 1;
        for (let py = texTop; py < texBottom; py += 2) {
          const rowShift = ((py >> 1) & 1) === 0 ? 0 : 1;
          for (let px = texLeft + rowShift; px < texRight; px += 2) {
            ctx.fillStyle = ((px + py) & 2) === 0 ? palette.weave : palette.weaveLight;
            ctx.fillRect(px, py, 1, 1);
          }
        }

        ctx.fillStyle = palette.outerEdge;
        if (!hasTop) ctx.fillRect(left, top, bodyW, 1);
        if (!hasBottom) ctx.fillRect(left, bottom - 1, bodyW, 1);
        if (!hasLeft) ctx.fillRect(left, top, 1, bodyH);
        if (!hasRight) ctx.fillRect(right - 1, top, 1, bodyH);

        const outerInset = 2;
        const innerInset = 3;
        const oLeft = hasLeft ? x : left + outerInset;
        const oRight = hasRight ? x + TILE : right - outerInset;
        const oTop = hasTop ? y : top + outerInset;
        const oBottom = hasBottom ? y + TILE : bottom - outerInset;

        ctx.fillStyle = palette.trimOuter;
        if (!hasTop && oRight > oLeft) ctx.fillRect(oLeft, top + outerInset, oRight - oLeft, 1);
        if (!hasBottom && oRight > oLeft) ctx.fillRect(oLeft, bottom - 1 - outerInset, oRight - oLeft, 1);
        if (!hasLeft && oBottom > oTop) ctx.fillRect(left + outerInset, oTop, 1, oBottom - oTop);
        if (!hasRight && oBottom > oTop) ctx.fillRect(right - 1 - outerInset, oTop, 1, oBottom - oTop);

        const iLeft = hasLeft ? x : left + innerInset;
        const iRight = hasRight ? x + TILE : right - innerInset;
        const iTop = hasTop ? y : top + innerInset;
        const iBottom = hasBottom ? y + TILE : bottom - innerInset;

        ctx.fillStyle = palette.trimInner;
        if (!hasTop && iRight > iLeft) ctx.fillRect(iLeft, top + innerInset, iRight - iLeft, 1);
        if (!hasBottom && iRight > iLeft) ctx.fillRect(iLeft, bottom - 1 - innerInset, iRight - iLeft, 1);
        if (!hasLeft && iBottom > iTop) ctx.fillRect(left + innerInset, iTop, 1, iBottom - iTop);
        if (!hasRight && iBottom > iTop) ctx.fillRect(right - 1 - innerInset, iTop, 1, iBottom - iTop);

        ctx.fillStyle = palette.trimOuter;
        if (!hasTop && !hasLeft) ctx.fillRect(left + innerInset + 1, top + innerInset + 1, 1, 1);
        if (!hasTop && !hasRight) ctx.fillRect(right - innerInset - 2, top + innerInset + 1, 1, 1);
        if (!hasBottom && !hasLeft) ctx.fillRect(left + innerInset + 1, bottom - innerInset - 2, 1, 1);
        if (!hasBottom && !hasRight) ctx.fillRect(right - innerInset - 2, bottom - innerInset - 2, 1, 1);

        ctx.fillStyle = palette.fringe;
        if (!hasLeft) {
          const startY = hasTop ? y : top + 1;
          const endY = hasBottom ? y + TILE : bottom - 1;
          for (let fy = startY; fy < endY; fy += 2) {
            ctx.fillRect(x, fy, 1, 1);
          }
        }
        if (!hasRight) {
          const startY = hasTop ? y : top + 1;
          const endY = hasBottom ? y + TILE : bottom - 1;
          for (let fy = startY; fy < endY; fy += 2) {
            ctx.fillRect(x + TILE - 1, fy, 1, 1);
          }
        }

        if (!hasBottom) {
          ctx.fillStyle = palette.shadow;
          ctx.fillRect(left, y + TILE - 1, bodyW, 1);
        }
      }
    }
  }

  function drawGlassPartition(ctx, themeKey) {
    const pal = GLASS_PARTITION_PALETTES[themeKey];
    const x = GLASS_PARTITION_X; // 208
    const w = 4;
    const minRow = 2;
    const maxRow = ROWS - 1; // 6

    for (let row = minRow; row <= maxRow; row += 1) {
      const y = row * TILE;

      // 1. Wall-anchored upper extension across row 1 (y = 20..31)
      if (row === minRow) {
        const wy = y - 12; // 20
        const wallH = y - wy;
        ctx.fillStyle = pal.frameOuter;
        ctx.fillRect(x, wy, w, 1);
        ctx.fillStyle = pal.hardwareCap;
        ctx.fillRect(x, wy + 1, w, 1);
        ctx.fillStyle = pal.frameHighlight;
        ctx.fillRect(x + 1, wy + 1, 2, 1);
        ctx.fillStyle = pal.frameMain;
        ctx.fillRect(x, wy + 2, w, 1);

        const glassWallTop = wy + 3;
        const glassWallH = y - glassWallTop;
        ctx.fillStyle = pal.frameMain;
        ctx.fillRect(x, glassWallTop, 1, glassWallH);
        ctx.fillStyle = pal.frameOuter;
        ctx.fillRect(x + 3, glassWallTop, 1, glassWallH);
        ctx.fillStyle = pal.glassBody;
        ctx.fillRect(x + 1, glassWallTop, 1, glassWallH);
        ctx.fillStyle = pal.glassDepth;
        ctx.fillRect(x + 2, glassWallTop, 1, glassWallH);
        ctx.fillStyle = pal.glassHighlight;
        ctx.fillRect(x + 1, glassWallTop + 2, 1, 2);
        ctx.fillStyle = pal.glassSheen;
        ctx.fillRect(x + 2, glassWallTop + 4, 1, 2);
        ctx.fillStyle = pal.hardwareCap;
        ctx.fillRect(x, y - 2, 1, 2);
        ctx.fillRect(x + 3, y - 2, 1, 2);
      }

      // Soft 1px ground cast shadow on the +x lounge side
      ctx.fillStyle = pal.floorShadow;
      ctx.fillRect(x + w, y, 1, TILE);

      // 2. Front-end closing aluminum post + base plate on bottom row (row 6)
      if (row === maxRow) {
        const leadGlassH = 3;
        ctx.fillStyle = pal.frameMain;
        ctx.fillRect(x, y, 1, leadGlassH);
        ctx.fillStyle = pal.frameOuter;
        ctx.fillRect(x + 3, y, 1, leadGlassH);
        ctx.fillStyle = pal.glassBody;
        ctx.fillRect(x + 1, y, 1, leadGlassH);
        ctx.fillStyle = pal.glassDepth;
        ctx.fillRect(x + 2, y, 1, leadGlassH);
        ctx.fillStyle = pal.jointClip;
        ctx.fillRect(x + 1, y, 2, 1);
        ctx.fillStyle = pal.frameHighlight;
        ctx.fillRect(x, y, 1, 1);
        ctx.fillStyle = pal.hardwareCap;
        ctx.fillRect(x + 3, y, 1, 1);

        const postTopY = y + leadGlassH;
        const basePlateTopY = y + TILE - 3;
        const postShaftTopY = postTopY + 2;
        const postShaftH = Math.max(0, basePlateTopY - postShaftTopY);

        ctx.fillStyle = pal.frameOuter;
        ctx.fillRect(x, postTopY, w, 1);
        ctx.fillStyle = pal.hardwareCap;
        ctx.fillRect(x, postTopY + 1, w, 1);
        ctx.fillStyle = pal.frameHighlight;
        ctx.fillRect(x + 1, postTopY + 1, 2, 1);

        if (postShaftH > 0) {
          ctx.fillStyle = pal.frameOuter;
          ctx.fillRect(x, postShaftTopY, 1, postShaftH);
          ctx.fillStyle = pal.frameHighlight;
          ctx.fillRect(x + 1, postShaftTopY, 1, postShaftH);
          ctx.fillStyle = pal.frameMain;
          ctx.fillRect(x + 2, postShaftTopY, 1, postShaftH);
          ctx.fillStyle = pal.frameOuter;
          ctx.fillRect(x + 3, postShaftTopY, 1, postShaftH);
        }

        ctx.fillStyle = pal.hardwareCap;
        ctx.fillRect(x, basePlateTopY, w, 1);
        ctx.fillStyle = pal.frameHighlight;
        ctx.fillRect(x + 1, basePlateTopY, 2, 1);
        ctx.fillStyle = pal.frameOuter;
        ctx.fillRect(x, basePlateTopY + 1, w, 1);
        ctx.fillStyle = pal.postBaseShadow;
        ctx.fillRect(x, basePlateTopY + 2, w, 1);
        continue;
      }

      // 3. Continuous translucent glass elevation across interior floor rows
      ctx.fillStyle = pal.frameMain;
      ctx.fillRect(x, y, 1, TILE);
      ctx.fillStyle = pal.frameOuter;
      ctx.fillRect(x + 3, y, 1, TILE);
      ctx.fillStyle = pal.frameHighlight;
      ctx.fillRect(x, y + 4, 1, 3);

      ctx.fillStyle = pal.glassBody;
      ctx.fillRect(x + 1, y, 1, TILE);
      ctx.fillStyle = pal.glassDepth;
      ctx.fillRect(x + 2, y, 1, TILE);

      const hiOffset = (row - minRow) % 2 === 0 ? 3 : 5;
      ctx.fillStyle = pal.glassHighlight;
      ctx.fillRect(x + 1, y + hiOffset, 1, 3);
      ctx.fillStyle = pal.glassSheen;
      ctx.fillRect(x + 2, y + hiOffset + 2, 1, 2);
      ctx.fillStyle = pal.glassSheen;
      ctx.fillRect(x + 1, y + 11, 1, 3);

      if (row > minRow) {
        ctx.fillStyle = pal.jointClip;
        ctx.fillRect(x + 1, y, 2, 1);
        ctx.fillStyle = pal.frameHighlight;
        ctx.fillRect(x, y, 1, 1);
        ctx.fillStyle = pal.hardwareCap;
        ctx.fillRect(x + 3, y, 1, 1);
      }
    }
  }

  // --- Pixel bubbles, characters & 2.5D workstations ---
  function drawPixelBubble(ctx, x, y, bg, border, symbol, fg) {
    const bw = 11;
    const bh = 10;
    const bx = Math.round(x - bw / 2);
    const by = Math.round(y);
    ctx.fillStyle = border;
    ctx.fillRect(bx - 1, by, bw + 2, bh);
    ctx.fillRect(bx, by - 1, bw, bh + 2);
    ctx.fillStyle = bg;
    ctx.fillRect(bx, by, bw, bh);
    ctx.fillStyle = border;
    ctx.fillRect(bx + 4, by + bh + 1, 3, 2);
    ctx.fillStyle = bg;
    ctx.fillRect(bx + 5, by + bh, 1, 2);

    ctx.fillStyle = fg || '#ffffff';
    if (symbol === '?') {
      ctx.fillRect(bx + 4, by + 2, 3, 1);
      ctx.fillRect(bx + 6, by + 3, 1, 2);
      ctx.fillRect(bx + 5, by + 5, 1, 1);
      ctx.fillRect(bx + 5, by + 7, 1, 1);
    } else if (symbol === '!') {
      ctx.fillRect(bx + 5, by + 2, 1, 4);
      ctx.fillRect(bx + 5, by + 7, 1, 1);
    } else if (symbol === '\u2615') {
      ctx.fillStyle = '#92400e';
      ctx.fillRect(bx + 3, by + 4, 4, 4);
      ctx.fillStyle = '#d97706';
      ctx.fillRect(bx + 7, by + 5, 1, 2);
      ctx.fillStyle = '#e2e8f0';
      ctx.fillRect(bx + 4, by + 2, 1, 1);
      ctx.fillRect(bx + 6, by + 2, 1, 1);
    } else if (symbol === 'duck') {
      // Crisp pixel music note / quack chirp
      ctx.fillStyle = '#d97706';
      ctx.fillRect(bx + 5, by + 2, 3, 1);
      ctx.fillRect(bx + 5, by + 3, 1, 4);
      ctx.fillRect(bx + 7, by + 3, 1, 3);
      ctx.fillRect(bx + 3, by + 6, 2, 2);
      ctx.fillRect(bx + 6, by + 5, 2, 2);
    } else if (symbol === 'sparkle') {
      // Golden pixel lucky sparkle
      ctx.fillStyle = '#eab308';
      ctx.fillRect(bx + 5, by + 2, 1, 6);
      ctx.fillRect(bx + 2, by + 5, 7, 1);
      ctx.fillStyle = '#fde047';
      ctx.fillRect(bx + 4, by + 4, 3, 3);
    } else {
      ctx.fillRect(bx + 3, by + 5, 1, 1);
      ctx.fillRect(bx + 5, by + 5, 1, 1);
      ctx.fillRect(bx + 7, by + 5, 1, 1);
    }
  }

  function drawCharacterSprite(ctx, actor, dx, dy, row, col, flipX) {
    const x = Math.round(dx);
    const y = Math.round(dy);
    const spriteKey = actor && actor.spriteKey ? actor.spriteKey : null;
    const baseRoleKey = actor && actor.role ? actor.role : 'builder';
    const img = resolveImage(spriteKey) || resolveImage(baseRoleKey);

    if (img) {
      const sx = Math.max(0, Math.min(7, col)) * 16;
      const sy = Math.max(0, Math.min(2, row)) * 32;
      if (flipX && typeof ctx.save === 'function' && typeof ctx.translate === 'function' && typeof ctx.scale === 'function') {
        ctx.save();
        ctx.translate(x + 16, y);
        ctx.scale(-1, 1);
        safeDrawImage(ctx, img, sx, sy, 16, 32, 0, 0, 16, 32);
        if (typeof ctx.restore === 'function') ctx.restore();
      } else {
        safeDrawImage(ctx, img, sx, sy, 16, 32, x, y, 16, 32);
      }
      return;
    }

    const bodyColor =
      (actor && actor.workerColor) ||
      ROLE_FALLBACK_COLORS[baseRoleKey] ||
      '#60a5fa';
    ctx.fillStyle = '#fde68a';
    ctx.fillRect(x + 4, y + 6, 8, 7);
    ctx.fillStyle = '#1e293b';
    ctx.fillRect(x + 4, y + 4, 8, 3);
    if (row !== 1) {
      ctx.fillStyle = '#0f172a';
      ctx.fillRect(x + 6, y + 9, 1, 1);
      ctx.fillRect(x + 9, y + 9, 1, 1);
    }
    ctx.fillStyle = bodyColor;
    ctx.fillRect(x + 3, y + 13, 10, 9);
    const armShift = col % 2 === 0 ? 0 : 1;
    ctx.fillStyle = '#fde68a';
    ctx.fillRect(x + 2, y + 15 + armShift, 2, 4);
    ctx.fillRect(x + 12, y + 16 - armShift, 2, 4);
    ctx.fillStyle = '#334155';
    ctx.fillRect(x + 4, y + 22, 3, 7);
    ctx.fillRect(x + 9, y + 22, 3, 7);
  }

  function drawWorkstation(ctx, slot, actor, nowMs, themeKey, runHighlightMode) {
    const isDark = themeKey === 'dark';
    const isOccupied = Boolean(actor);
    const isRunning = isOccupied && actor.statusKey === 'running';
    const isNeedsInput = isOccupied && actor.statusKey === 'needs_input';
    const isFailed = isOccupied && actor.statusKey === 'failed';

    // Subtle Run hover highlight under chair & desk when hovering a matching active Run
    if (runHighlightMode === 'active_match') {
      const accent = (actor && actor.workerColor) || '#3b82f6';
      ctx.fillStyle = isDark ? 'rgba(59, 130, 246, 0.24)' : 'rgba(59, 130, 246, 0.18)';
      ctx.fillRect(slot.deskX - 1, slot.deskY + 2, 50, 46);
      ctx.fillStyle = accent;
      ctx.fillRect(slot.chairX + 2, slot.chairY + 31, 12, 2);
    }

    // 1) Soft desk contact shadow
    drawContactShadow(ctx, slot.deskX, slot.deskY, 48, 32, themeKey, false);

    // 2) Desk front (48x32 at 1:1 native pixel grid)
    if (!drawSprite1x(ctx, 'desk_front', slot.deskX, slot.deskY, 48, 32, false)) {
      ctx.fillStyle = '#9c774c';
      ctx.fillRect(slot.deskX + 2, slot.deskY + 11, 44, 10);
      ctx.fillStyle = '#735032';
      ctx.fillRect(slot.deskX + 4, slot.deskY + 21, 4, 10);
      ctx.fillRect(slot.deskX + 40, slot.deskY + 21, 4, 10);
    }

    // 3a) Desktop external monitor (landscape or portrait, off when empty/failed, 3-frame on when active)
    const isPortrait = slot.monitorOrientation === 'portrait';
    const monPrefix = isPortrait ? 'monitor_portrait' : 'monitor';
    let monitorKey = `${monPrefix}_off`;
    if (isRunning) {
      const mFrame = (Math.floor(nowMs / 340) + slot.index) % 3;
      monitorKey = `${monPrefix}_on_${mFrame + 1}`;
    } else if (isNeedsInput) {
      monitorKey = Math.floor(nowMs / 480) % 2 === 0 ? `${monPrefix}_on_1` : `${monPrefix}_on_2`;
    }
    if (!drawSprite1x(ctx, monitorKey, slot.monitorX, slot.monitorY, 16, 32, false)) {
      ctx.fillStyle = '#1e293b';
      ctx.fillRect(slot.monitorX + 2, slot.monitorY + 4, 12, 11);
      ctx.fillStyle = isRunning || isNeedsInput ? '#38bdf8' : '#0f172a';
      ctx.fillRect(slot.monitorX + 3, slot.monitorY + 5, 10, 8);
    }

    // Tiny restrained 2x2 worker brand pixel badge on upper corner of active monitor
    if ((isRunning || isNeedsInput) && actor && actor.workerColor) {
      const bx = isPortrait ? slot.monitorX + 10 : slot.monitorX + 12;
      const by = isPortrait ? slot.monitorY + 3 : slot.monitorY + 4;
      ctx.fillStyle = 'rgba(15, 23, 42, 0.85)';
      ctx.fillRect(bx - 1, by - 1, 4, 4);
      ctx.fillStyle = actor.workerColor;
      ctx.fillRect(bx, by, 2, 2);
    }

    // 3b) Center MacBook (closed when empty, *_on_1/2 when occupied)
    const macPrefix = slot.laptopFinish === 'gray' ? 'macbook_gray' : 'macbook_silver';
    let macKey = `${macPrefix}_closed`;
    if (isOccupied) {
      const lFrame = isFailed ? 1 : ((Math.floor(nowMs / 420) + slot.index) % 2) + 1;
      macKey = `${macPrefix}_on_${lFrame}`;
    }
    if (!drawSprite1x(ctx, macKey, slot.laptopX, slot.laptopY, 16, 16, false)) {
      ctx.fillStyle = isOccupied ? '#cbd5e1' : '#94a3b8';
      ctx.fillRect(slot.laptopX + 2, slot.laptopY + 6, 12, 7);
    }

    // 3c) Interactive desktop small prop (lamp / rubber duck / lucky cat)
    const propFeedback = propFeedbackById[slot.propId];
    const isPropAnimating = Boolean(propFeedback && nowMs < propFeedback.untilMs);
    const propHopY = isPropAnimating ? -Math.round(Math.abs(Math.sin(nowMs / 110)) * 2) : 0;

    if (slot.propKind === 'lamp') {
      const lampOn = isDeskLampOn(isOccupied, isDark);
      const lampKey = lampOn ? 'desk_lamp_on' : 'desk_lamp_off';
      if (!drawSprite1x(ctx, lampKey, slot.propX, slot.propY, 16, 16, slot.propFlipX)) {
        ctx.fillStyle = lampOn ? '#fbbf24' : '#64748b';
        ctx.fillRect(slot.propX + 5, slot.propY + 4, 6, 4);
      }
      // Ultra-soft radial glow ONLY when createRadialGradient is supported (no hard rectangular yellow box!)
      if (lampOn && isDark) {
        tryPaintRadialGlow(ctx, slot.propX + 10, slot.propY + 7, 16, [
          [0, 'rgba(253, 224, 150, 0.26)'],
          [0.55, 'rgba(251, 191, 36, 0.10)'],
          [1, 'rgba(0, 0, 0, 0)'],
        ]);
      }
    } else if (slot.propKind === 'duck') {
      if (!drawSprite1x(ctx, 'desk_duck', slot.propX, slot.propY + propHopY, 16, 16, false)) {
        ctx.fillStyle = '#facc15';
        ctx.fillRect(slot.propX + 4, slot.propY + 7 + propHopY, 8, 6);
      }
    } else if (slot.propKind === 'lucky_cat') {
      if (!drawSprite1x(ctx, 'desk_lucky_cat', slot.propX, slot.propY + propHopY, 16, 16, false)) {
        ctx.fillStyle = '#fef3c7';
        ctx.fillRect(slot.propX + 4, slot.propY + 6 + propHopY, 8, 7);
      }
    }

    // 4) Seated character facing UP (row = 1), drawn ONLY when occupied by a real task
    if (isOccupied) {
      const row = 1; // Facing up toward desk & screens
      let col = 7;
      let bounceY = 0;
      const animTick = Math.floor(nowMs / 240);

      if (isNeedsInput) {
        col = 3;
        bounceY = -Math.round(Math.abs(Math.sin(nowMs / 210)) * 2.5);
      } else if (isFailed) {
        col = 7;
      } else if (isRunning) {
        if (actor.activity === 'read') {
          col = 5 + (Math.floor(nowMs / 460) % 2); // cols 5-6 reading doc
        } else {
          col = 3 + (animTick % 2); // cols 3-4 seated typing
        }
      }

      // Soft floor shadow under seated feet
      ctx.fillStyle = isDark ? 'rgba(8, 5, 3, 0.30)' : 'rgba(56, 36, 18, 0.16)';
      ctx.fillRect(slot.charX + 3, slot.charY + 28, 10, 2);

      drawCharacterSprite(ctx, actor, slot.charX, slot.charY + bounceY, row, col, false);

      // Tiny held paper icon beside hand when reading while facing up
      if (isRunning && actor.activity === 'read') {
        const docBob = animTick % 2 === 0 ? 0 : -1;
        ctx.fillStyle = '#334155';
        ctx.fillRect(slot.charX + 11, slot.charY + 14 + docBob, 5, 6);
        ctx.fillStyle = '#f8fafc';
        ctx.fillRect(slot.charX + 12, slot.charY + 15 + docBob, 3, 4);
      }
    }

    // 5) Chair backrest foreground (`ergo_chair_back` / `ergo_chair_exec_back`, seatOffsetY = -2)
    // Drawn strictly AFTER character sprite for authentic 2.5D occlusion!
    drawContactShadow(ctx, slot.chairX, slot.chairY, 16, 32, themeKey, true);
    if (!drawSprite1x(ctx, slot.chairKey, slot.chairX, slot.chairY, 16, 32, false)) {
      ctx.fillStyle = isDark ? '#1e293b' : '#334155';
      ctx.fillRect(slot.chairX + 3, slot.chairY + 10, 10, 14);
      ctx.fillStyle = '#0f172a';
      ctx.fillRect(slot.chairX + 7, slot.chairY + 24, 2, 6);
    }

    // 6) Status pixel bubbles & desktop prop interaction bubble
    if (isNeedsInput) {
      const bob = Math.round(Math.sin(nowMs / 240) * 1.5);
      drawPixelBubble(ctx, slot.charX + 8, slot.charY - 11 + bob, '#f59e0b', '#78350f', '?', '#ffffff');
    } else if (isFailed) {
      drawPixelBubble(ctx, slot.charX + 8, slot.charY - 11, '#ef4444', '#7f1d1d', '!', '#ffffff');
    }

    if (isPropAnimating && slot.propKind !== 'lamp') {
      const sym = slot.propKind === 'duck' ? 'duck' : 'sparkle';
      drawPixelBubble(ctx, slot.propX + 8, slot.propY - 11 + propHopY, '#ffffff', '#1e293b', sym, '#0f172a');
    }

    // Hover dimming for non-matching desks ONLY when hovering an active Run
    if (runHighlightMode === 'active_dim') {
      ctx.fillStyle = isDark ? 'rgba(9, 13, 24, 0.36)' : 'rgba(241, 245, 249, 0.36)';
      ctx.fillRect(slot.deskX - 1, slot.deskY, 50, 48);
    } else if (runHighlightMode === 'history_mark') {
      ctx.fillStyle = '#94a3b8';
      ctx.fillRect(slot.deskX + 43, slot.deskY + 12, 3, 3);
    }
  }

  function drawLoungeArea(ctx, nowMs, themeKey) {
    const isDark = themeKey === 'dark';

    // 1) Fixed background lounge furniture (all 1:1 native pixel sprites)
    // Coffee table (32x32 at col 14..15, row 2..3) + 3-frame coffee machine + coffee cup
    drawContactShadow(ctx, COFFEE_TABLE_POS.x, COFFEE_TABLE_POS.y, 32, 32, themeKey, false);
    if (!drawSprite1x(ctx, 'coffee_table', COFFEE_TABLE_POS.x, COFFEE_TABLE_POS.y, 32, 32, false)) {
      ctx.fillStyle = isDark ? '#5c4033' : '#b08968';
      ctx.fillRect(COFFEE_TABLE_POS.x + 2, COFFEE_TABLE_POS.y + 8, 28, 22);
    }

    const brewing = nowMs < coffeeBrewUntilMs;
    const cmFrame = brewing
      ? (Math.floor(nowMs / 180) % 3) + 1
      : (Math.floor(nowMs / 650) % 3) + 1;
    if (!drawSprite1x(ctx, `coffee_machine_${cmFrame}`, COFFEE_BOX.machineX, COFFEE_BOX.machineY, 16, 16, false)) {
      ctx.fillStyle = '#475569';
      ctx.fillRect(COFFEE_BOX.machineX + 2, COFFEE_BOX.machineY + 2, 12, 13);
    }
    if (!drawSprite1x(ctx, 'coffee_cup', COFFEE_BOX.cupX, COFFEE_BOX.cupY, 16, 16, false)) {
      ctx.fillStyle = '#f8fafc';
      ctx.fillRect(COFFEE_BOX.cupX + 5, COFFEE_BOX.cupY + 8, 6, 5);
    }

    // Sofa front (32x16 at col 17..18, row 2) - drawn BEFORE sofa_left/sofa_right seated actors
    drawContactShadow(ctx, SOFA_POS.x, SOFA_POS.y, 32, 16, themeKey, false);
    if (!drawSprite1x(ctx, 'sofa_front', SOFA_POS.x, SOFA_POS.y, 32, 16, false)) {
      ctx.fillStyle = isDark ? '#7c2d12' : '#c2410c';
      ctx.fillRect(SOFA_POS.x, SOFA_POS.y + 2, 32, 14);
    }

    // Potted plant (16x32 at col 20, row 2..3)
    drawContactShadow(ctx, PLANT_POS.x, PLANT_POS.y, 16, 32, themeKey, true);
    if (!drawSprite1x(ctx, 'plant', PLANT_POS.x, PLANT_POS.y, 16, 32, false)) {
      ctx.fillStyle = '#22c55e';
      ctx.fillRect(PLANT_POS.x + 3, PLANT_POS.y + 4, 10, 14);
      ctx.fillStyle = '#b45309';
      ctx.fillRect(PLANT_POS.x + 4, PLANT_POS.y + 18, 8, 10);
    }

    // Cat tree (16x32 rising against wall from col 22, row 2)
    drawContactShadow(ctx, CAT_TREE_POS.x, CAT_TREE_POS.y, 16, 32, themeKey, true);
    if (!drawSprite1x(ctx, 'cat_tree', CAT_TREE_POS.x, CAT_TREE_POS.y, 16, 32, false)) {
      ctx.fillStyle = isDark ? '#78614a' : '#d6c2a8';
      ctx.fillRect(CAT_TREE_POS.x + 3, CAT_TREE_POS.y + 4, 10, 26);
    }

    // Cat cushion pad at home corner (cols 21..22, row 5)
    ctx.fillStyle = isDark ? '#7c2d12' : '#ea580c';
    ctx.fillRect(CAT_HOME.cx - 11, CAT_HOME.cy - 6, 22, 8);
    ctx.fillStyle = isDark ? '#9a3412' : '#fb923c';
    ctx.fillRect(CAT_HOME.cx - 9, CAT_HOME.cy - 5, 18, 5);

    // 2) Lounge actors sorted back-to-front by foot Y so seated sofa actors render cleanly over sofa_front
    const loungeList = Array.isArray(stageModel.lounge) ? stageModel.lounge : [];
    const renderEntries = [];
    for (let i = 0; i < loungeList.length; i += 1) {
      const actor = loungeList[i];
      const sim = ensureLoungeActorSim(actor, i);
      renderEntries.push({ actor, sim });
    }
    renderEntries.sort((a, b) => a.sim.y - b.sim.y);

    for (let i = 0; i < renderEntries.length; i += 1) {
      const { actor, sim } = renderEntries[i];
      const key = actor.key || `lounge-${i}`;
      const startledUntil = startledUntilByKey[key] || 0;
      const isStartled = nowMs < startledUntil;

      let row = 0;
      let col = 7;
      let flipX = false;
      let offsetY = 0;

      if (isStartled) {
        const elapsedStartle = 2500 - (startledUntil - nowMs);
        if (elapsedStartle < 380) {
          offsetY = -Math.round(Math.sin((elapsedStartle / 380) * Math.PI) * 5);
        }
        row = 0;
        col = 3 + (Math.floor(nowMs / 110) % 2); // Frantic pretend-typing
      } else if (sim.mode === 'walk') {
        if (sim.facing === 'up') {
          row = 1;
          col = Math.floor(nowMs / 180) % 3;
        } else if (sim.facing === 'down') {
          row = 0;
          col = Math.floor(nowMs / 180) % 3;
        } else {
          row = 2;
          col = Math.floor(nowMs / 180) % 3;
          flipX = sim.facing === 'left';
        }
      } else if (sim.seated) {
        // Seated on sofa_left / sofa_right facing down (row = 0, full front face visible)
        row = 0;
        col = 7;
      } else if (sim.facing === 'up') {
        // Standing at coffee_left / coffee_right facing the coffee bar
        row = 1;
        col = sim.mode === 'sip' ? 5 + (Math.floor(nowMs / 500) % 2) : 7;
      } else {
        row = 0;
        col = 7;
      }

      const drawX = Math.round(sim.x);
      const drawY = Math.round(sim.y);

      if (!sim.seated) {
        ctx.fillStyle = isDark ? 'rgba(8, 5, 3, 0.30)' : 'rgba(56, 36, 18, 0.16)';
        ctx.fillRect(drawX + 3, drawY + 29, 10, 2);
      }

      if (hoveredRunId && actor.runId === hoveredRunId) {
        if (hoveredIsActiveRun) {
          ctx.fillStyle = 'rgba(59, 130, 246, 0.24)';
          ctx.fillRect(drawX - 1, drawY + 2, 18, 30);
        } else {
          ctx.fillStyle = '#94a3b8';
          ctx.fillRect(drawX + 13, drawY + 3, 3, 3);
        }
      }

      drawCharacterSprite(ctx, actor, drawX, drawY + offsetY, row, col, flipX);

      const bubbleY = Math.max(2, drawY - 10 + offsetY);
      if (isStartled) {
        drawPixelBubble(ctx, drawX + 8, bubbleY, '#ef4444', '#7f1d1d', '!', '#ffffff');
      } else if (sim.bubble) {
        const bg = isDark ? '#1e293b' : '#ffffff';
        const border = isDark ? '#475569' : '#94a3b8';
        drawPixelBubble(ctx, drawX + 8, bubbleY, bg, border, sim.bubble, isDark ? '#e2e8f0' : '#334155');
      }
    }

    // 3) Resident gitcat (naps on cushion in idle/sleep, occasionally strolls along front corridor)
    const isPetted = nowMs < catPetUntilMs;
    const isIdleOffice = Boolean(stageModel.isIdle);
    const catImg = resolveImage('gitcat');
    const purrBounce = isPetted ? -Math.round(Math.abs(Math.sin(nowMs / 130)) * 2.5) : 0;
    const catCx = Math.round(catSim.x);
    const catCy = Math.round(catSim.y);

    ctx.fillStyle = isDark ? 'rgba(8, 5, 3, 0.28)' : 'rgba(56, 36, 18, 0.16)';
    ctx.fillRect(catCx - 5, catCy - 2, 10, 2);

    if (catImg) {
      if (catSim.facing === 'left' || catSim.facing === 'right') {
        // Row 2 of pet.png has three 32x32 side-walking frames
        const frame = Math.floor(nowMs / 180) % 3;
        const sx = frame * 32;
        const sy = 64;
        if (
          catSim.facing === 'left' &&
          typeof ctx.save === 'function' &&
          typeof ctx.translate === 'function' &&
          typeof ctx.scale === 'function'
        ) {
          ctx.save();
          ctx.translate(catCx + 16, catCy - 30 + purrBounce);
          ctx.scale(-1, 1);
          safeDrawImage(ctx, catImg, sx, sy, 32, 32, 0, 0, 32, 32);
          if (typeof ctx.restore === 'function') ctx.restore();
        } else {
          safeDrawImage(ctx, catImg, sx, sy, 32, 32, catCx - 16, catCy - 30 + purrBounce, 32, 32);
        }
      } else {
        let frame = 0;
        if (isPetted) {
          frame = Math.floor(nowMs / 150) % 4;
        } else if (catSim.mode === 'stretch') {
          frame = 2 + (Math.floor(nowMs / 250) % 3);
        } else if (!isIdleOffice) {
          const cycle = Math.floor(nowMs / 350) % 9;
          frame = cycle < 3 ? cycle : 0;
        }
        const sx = Math.max(0, Math.min(5, frame)) * 16;
        safeDrawImage(ctx, catImg, sx, 0, 16, 32, catCx - 8, catCy - 28 + purrBounce, 16, 32);
      }
    } else {
      ctx.fillStyle = '#1e293b';
      ctx.fillRect(catCx - 5, catCy - 9 + purrBounce, 10, 7);
      ctx.fillStyle = '#f472b6';
      ctx.fillRect(catCx - 1, catCy - 6 + purrBounce, 2, 1);
    }
  }

  function drawParticles(ctx) {
    for (let i = 0; i < particles.length; i += 1) {
      const p = particles[i];
      const progress = Math.min(1, Math.max(0, p.lifeMs / Math.max(1, p.maxLifeMs)));
      const alpha = Math.max(0, 1 - progress);
      const px = Math.round(p.x);
      const py = Math.round(p.y);

      if (typeof ctx.save === 'function') ctx.save();
      ctx.globalAlpha = alpha;

      if (p.kind === 'heart') {
        ctx.fillStyle = p.color || '#f472b6';
        ctx.fillRect(px, py, 2, 2);
        ctx.fillRect(px + 3, py, 2, 2);
        ctx.fillRect(px, py + 1, 5, 2);
        ctx.fillRect(px + 1, py + 3, 3, 1);
        ctx.fillRect(px + 2, py + 4, 1, 1);
      } else if (p.kind === 'star') {
        ctx.fillStyle = p.color || '#4ade80';
        ctx.fillRect(px, py - 1, 1, 3);
        ctx.fillRect(px - 1, py, 3, 1);
      } else if (p.kind === 'zzz') {
        ctx.fillStyle = p.color || '#93c5fd';
        ctx.fillRect(px, py, 3, 1);
        ctx.fillRect(px + 1, py + 1, 1, 1);
        ctx.fillRect(px, py + 2, 3, 1);
      } else {
        ctx.fillStyle = p.color || '#cbd5e1';
        const s = Math.max(1, Math.round(p.size));
        ctx.fillRect(px, py, s, s);
      }

      if (typeof ctx.restore === 'function') ctx.restore();
    }
  }

  function drawOverflowBadges(ctx, isDark) {
    if (typeof ctx.fillText !== 'function') return;
    const drawPill = (text, x, alignRight, bg, fg) => {
      ctx.font = '600 9px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';
      const measured = typeof ctx.measureText === 'function' ? ctx.measureText(text).width : text.length * 5.5;
      const pw = Math.ceil(measured) + 8;
      const ph = 12;
      const px = alignRight ? Math.round(x - pw) : Math.round(x);
      const py = HEIGHT - ph - 2;
      ctx.fillStyle = bg;
      ctx.fillRect(px, py, pw, ph);
      ctx.fillStyle = fg;
      ctx.fillText(text, px + 4, py + 9);
      return pw;
    };

    if (stageModel.overflowActiveCount > 0) {
      const label = translate('stage_more_active', { count: stageModel.overflowActiveCount });
      drawPill(
        label,
        6,
        false,
        isDark ? 'rgba(30, 58, 138, 0.82)' : 'rgba(219, 234, 254, 0.92)',
        isDark ? '#93c5fd' : '#1d4ed8'
      );
    }

    let rightCursor = WIDTH - 6;
    if (stageModel.overflowCompletedCount > 0) {
      const doneLabel = translate('stage_more_done', { count: stageModel.overflowCompletedCount });
      const w = drawPill(
        doneLabel,
        rightCursor,
        true,
        isDark ? 'rgba(20, 83, 45, 0.82)' : 'rgba(220, 252, 231, 0.92)',
        isDark ? '#86efac' : '#15803d'
      );
      rightCursor -= w + 4;
    }
    if (stageModel.overflowQueuedCount > 0) {
      const queuedLabel = translate('stage_more_queued', { count: stageModel.overflowQueuedCount });
      drawPill(
        queuedLabel,
        rightCursor,
        true,
        isDark ? 'rgba(51, 65, 85, 0.86)' : 'rgba(226, 232, 240, 0.92)',
        isDark ? '#cbd5e1' : '#334155'
      );
    }
  }

  function renderFrame(nowMs = currentNowMs()) {
    if (destroyed) return;
    const ctx = getContext();
    if (!ctx) return;

    const dtMs = lastRenderMs > 0 ? Math.max(0, nowMs - lastRenderMs) : 0;
    lastRenderMs = nowMs;
    updateSimulation(nowMs, dtMs);
    ensureCanvasBackingStore(ctx);

    const rawTheme = String(getTheme() || 'dark').toLowerCase();
    const themeKey = rawTheme === 'light' ? 'light' : 'dark';
    const isDark = themeKey === 'dark';

    if (typeof ctx.clearRect === 'function') {
      ctx.clearRect(0, 0, WIDTH, HEIGHT);
    }

    // 1) Architectural wall plaster, crown trim, wainscoting & baseboard (rows 0..1)
    drawWallPlasterAndTrim(ctx, themeKey);

    // 2) Warm staggered wood plank floors (rows 2..6) + woven lounge area rug (cols 14..21, rows 3..5)
    drawWoodFloors(ctx, themeKey);
    drawWovenCarpet(ctx, themeKey);

    // 3) 3-step ambient occlusion shadow at wall base + wall-mounted panoramic windows & props
    drawWallAoShadow(ctx, themeKey);
    drawWallProps(ctx, themeKey, nowMs);

    // 4) Glass partition separating work bay and lounge at col 13 left edge (x = 208)
    drawGlassPartition(ctx, themeKey);

    // 5) Left 3 facing-up workstations with strict 2.5D Z-order
    const desks = Array.isArray(stageModel.desks) ? stageModel.desks : [];
    const deskBySlot = [null, null, null];
    for (let i = 0; i < desks.length; i += 1) {
      const d = desks[i];
      const idx = typeof d.slotIndex === 'number' && d.slotIndex >= 0 && d.slotIndex < 3 ? d.slotIndex : i;
      if (idx < 3) deskBySlot[idx] = d;
    }

    for (let i = 0; i < DESK_SLOTS.length; i += 1) {
      const actor = deskBySlot[i];
      let highlightMode = 'none';
      if (hoveredRunId) {
        if (hoveredIsActiveRun) {
          highlightMode = actor && actor.runId === hoveredRunId ? 'active_match' : 'active_dim';
        } else if (actor && actor.runId === hoveredRunId) {
          highlightMode = 'history_mark';
        }
      }
      drawWorkstation(ctx, DESK_SLOTS[i], actor, nowMs, themeKey, highlightMode);
    }

    // 6) Right lounge furniture, exclusive-anchor slackers, and resident gitcat
    drawLoungeArea(ctx, nowMs, themeKey);

    // 7) Ambient & interaction pixel particles
    drawParticles(ctx);
    if (showCanvasOverflowBadges) {
      drawOverflowBadges(ctx, isDark);
    }
  }

  function tick(nowMs) {
    if (!running || destroyed) {
      rafId = null;
      return;
    }
    const mode = getMotionMode();
    if (mode === 'static') {
      running = false;
      rafId = null;
      renderFrame(nowMs);
      return;
    }
    const minInterval = mode === 'eco' ? 125 : 33;
    if (lastFrameMs === 0 || nowMs - lastFrameMs >= minInterval) {
      lastFrameMs = nowMs;
      renderFrame(nowMs);
    }
    if (typeof globalThis.requestAnimationFrame === 'function') {
      rafId = globalThis.requestAnimationFrame(tick);
    } else {
      running = false;
      rafId = null;
    }
  }

  function start() {
    if (destroyed) return;
    const mode = getMotionMode();
    if (mode === 'static') {
      stop();
      renderFrame(currentNowMs());
      return;
    }
    if (running) return;
    running = true;
    lastFrameMs = 0;
    if (typeof globalThis.requestAnimationFrame === 'function') {
      rafId = globalThis.requestAnimationFrame(tick);
    } else {
      running = false;
      renderFrame(currentNowMs());
    }
  }

  function stop() {
    running = false;
    if (rafId !== null && typeof globalThis.cancelAnimationFrame === 'function') {
      globalThis.cancelAnimationFrame(rafId);
    }
    rafId = null;
  }

  function updateState(nextStageModel, meta = {}) {
    if (destroyed) return;
    const nextModel =
      nextStageModel && typeof nextStageModel === 'object'
        ? nextStageModel
        : {
            desks: [],
            lounge: [],
            actors: [],
            overflowActiveCount: 0,
            overflowQueuedCount: 0,
            overflowCompletedCount: 0,
            isIdle: true,
            hasActiveDesks: false,
            totalVisible: 0,
          };
    const nextMeta = meta && typeof meta === 'object' ? meta : {};

    const nextActors = [
      ...(Array.isArray(nextModel.desks) ? nextModel.desks : []),
      ...(Array.isArray(nextModel.lounge) ? nextModel.lounge : []),
    ];
    let celebrated = false;
    for (let i = 0; i < nextActors.length; i += 1) {
      const a = nextActors[i];
      if (!a || !a.key) continue;
      const prevSt = prevStatusByKey[a.key];
      if ((prevSt === 'running' || prevSt === 'needs_input') && a.statusKey === 'completed') {
        const sim = loungeSimByKey[a.key];
        spawnCelebrationBurst(sim ? sim.x + 8 : 276, sim ? sim.y + 8 : 42);
        celebrated = true;
      }
    }

    const nextCompletedTotal = Number.isFinite(Number(nextMeta.completedTasks))
      ? Math.max(0, Math.trunc(Number(nextMeta.completedTasks)))
      : null;
    if (
      !celebrated &&
      (nextMeta.justCompleted === true ||
        (prevCompletedTotal !== null &&
          nextCompletedTotal !== null &&
          nextCompletedTotal > prevCompletedTotal))
    ) {
      spawnCelebrationBurst(104, 40);
    }
    if (nextCompletedTotal !== null) {
      prevCompletedTotal = nextCompletedTotal;
    }

    for (const k of Object.keys(prevStatusByKey)) {
      delete prevStatusByKey[k];
    }
    for (let i = 0; i < nextActors.length; i += 1) {
      const a = nextActors[i];
      if (a && a.key) {
        prevStatusByKey[a.key] = a.statusKey;
      }
    }

    stageModel = nextModel;
    syncLoungeSims();

    if (getMotionMode() === 'static') {
      stop();
      renderFrame(currentNowMs());
    } else if (!running) {
      renderFrame(currentNowMs());
    }
  }

  function hitTest(x, y) {
    const px = Number(x);
    const py = Number(y);
    if (!Number.isFinite(px) || !Number.isFinite(py)) {
      return { kind: null };
    }

    // 1) Interactive desktop props (16x16 corner cells, non-overlapping with center seated actors)
    for (let i = 0; i < DESK_PROPS.length; i += 1) {
      const prop = DESK_PROPS[i];
      if (
        px >= prop.x &&
        px < prop.x + prop.w &&
        py >= prop.y &&
        py < prop.y + prop.h
      ) {
        return {
          kind: 'desk_prop',
          propId: prop.propId,
          propKind: prop.propKind,
        };
      }
    }

    // 2) Occupied workstation actors
    const desks = Array.isArray(stageModel.desks) ? stageModel.desks : [];
    for (let i = 0; i < desks.length; i += 1) {
      const actor = desks[i];
      const slot = DESK_SLOTS[actor.slotIndex] || DESK_SLOTS[i];
      if (!slot) continue;
      if (
        px >= slot.deskX &&
        px <= slot.deskX + 48 &&
        py >= slot.deskY &&
        py <= slot.chairY + 32
      ) {
        return { kind: 'actor', actor };
      }
    }

    // 3) Lounge actors (tested back-to-front in reverse draw order using live x/y)
    const lounge = Array.isArray(stageModel.lounge) ? stageModel.lounge : [];
    for (let i = lounge.length - 1; i >= 0; i -= 1) {
      const actor = lounge[i];
      const sim = ensureLoungeActorSim(actor, i);
      if (
        px >= sim.x - 2 &&
        px <= sim.x + 18 &&
        py >= sim.y - 2 &&
        py <= sim.y + 32
      ) {
        return { kind: 'actor', actor };
      }
    }

    // 4) Resident gitcat (live bounding box + home cushion corner)
    const curCat = getCurrentCatBox();
    if (
      (px >= curCat.x && px <= curCat.x + curCat.w && py >= curCat.y && py <= curCat.y + curCat.h) ||
      (px >= CAT_HOME.cx - 14 &&
        px <= CAT_HOME.cx + 14 &&
        py >= CAT_HOME.cy - 28 &&
        py <= CAT_HOME.cy + 4)
    ) {
      return { kind: 'cat' };
    }

    // 5) Coffee bar & espresso machine
    if (
      px >= COFFEE_BOX.x &&
      px <= COFFEE_BOX.x + COFFEE_BOX.w &&
      py >= COFFEE_BOX.y &&
      py <= COFFEE_BOX.y + COFFEE_BOX.h
    ) {
      return { kind: 'coffee' };
    }

    return { kind: null };
  }

  function triggerPetCat() {
    if (destroyed) return;
    const now = effectiveNowMs();
    catPetUntilMs = now + 2400;
    const cx = Math.round(catSim.x);
    const cy = Math.round(catSim.y);
    for (let i = 0; i < 4; i += 1) {
      spawnParticle({
        kind: 'heart',
        x: cx - 4 + i * 3,
        y: cy - 20 - (i % 2) * 3,
        vx: (i - 1.5) * 4,
        vy: -14 - i * 2,
        maxLifeMs: 1100 + i * 160,
        color: i % 2 === 0 ? '#f472b6' : '#fb7185',
        size: 2,
      });
    }
    if (onCaptionChange) {
      onCaptionChange(translate('pet_thanks'), { kind: 'cat', durationMs: 2400 });
    }
    if (getMotionMode() === 'static' || !running) {
      renderFrame(now);
    }
  }

  function triggerBrewCoffee() {
    if (destroyed) return;
    const now = effectiveNowMs();
    coffeeBrewUntilMs = now + 3600;
    for (let i = 0; i < 5; i += 1) {
      spawnParticle({
        kind: 'steam',
        x: COFFEE_BOX.machineX + 5 + (i % 3) * 2,
        y: COFFEE_BOX.machineY + 1 - i,
        vx: i % 2 === 0 ? 3 : -2,
        vy: -13 - i,
        maxLifeMs: 1000 + i * 140,
        color: '#f8fafc',
        size: 2,
      });
    }
    assignBrewCoffeeAnchors(getMotionMode() === 'static');
    if (onCaptionChange) {
      onCaptionChange(translate('coffee_brewing'), { kind: 'coffee', durationMs: 3200 });
    }
    if (getMotionMode() === 'static' || !running) {
      renderFrame(now);
    }
  }

  function triggerStartle(actorKey) {
    if (destroyed || !actorKey) return;
    const key = String(actorKey);
    const now = effectiveNowMs();
    startledUntilByKey[key] = now + 2500;

    const loungeList = Array.isArray(stageModel.lounge) ? stageModel.lounge : [];
    const actor = loungeList.find((a) => a && a.key === key) || null;
    if (actor && onCaptionChange) {
      const name = actor.roleLabel || actor.taskId || actor.role || 'Agent';
      onCaptionChange(translate('slacker_startled', { name }), {
        kind: 'startle',
        actorKey: key,
        durationMs: 2500,
      });
    }
    if (getMotionMode() === 'static' || !running) {
      renderFrame(now);
    }
  }

  function triggerDeskProp(propId) {
    if (destroyed || !propId) return null;
    const id = String(propId);
    const prop = DESK_PROPS.find((p) => p.propId === id) || null;
    if (!prop) return null;

    const now = effectiveNowMs();
    const rawTheme = String(getTheme() || 'dark').toLowerCase();
    const isDark = rawTheme !== 'light';
    const desks = Array.isArray(stageModel.desks) ? stageModel.desks : [];
    const deskOccupied = desks.some((d, idx) => (typeof d.slotIndex === 'number' ? d.slotIndex : idx) === prop.deskIndex);

    if (prop.propKind === 'lamp') {
      const currentlyOn = isDeskLampOn(deskOccupied, isDark);
      lampManualOverride = !currentlyOn;
      propFeedbackById[id] = { untilMs: now + 1200, kind: 'lamp' };
      if (onCaptionChange) {
        onCaptionChange(translate(lampManualOverride ? 'desk_lamp_on' : 'desk_lamp_off'), {
          kind: 'desk_prop',
          propId: id,
          propKind: 'lamp',
          lampOn: lampManualOverride,
          durationMs: 2000,
        });
      }
    } else if (prop.propKind === 'duck') {
      propFeedbackById[id] = { untilMs: now + 1800, kind: 'duck' };
      for (let i = 0; i < 3; i += 1) {
        spawnParticle({
          kind: 'star',
          x: prop.x + 5 + i * 3,
          y: prop.y + 2,
          vx: (i - 1) * 5,
          vy: -12 - i * 2,
          maxLifeMs: 900 + i * 140,
          color: '#facc15',
          size: 2,
        });
      }
      if (onCaptionChange) {
        onCaptionChange(translate('desk_duck_quack'), {
          kind: 'desk_prop',
          propId: id,
          propKind: 'duck',
          durationMs: 2000,
        });
      }
    } else if (prop.propKind === 'lucky_cat') {
      propFeedbackById[id] = { untilMs: now + 1800, kind: 'lucky_cat' };
      for (let i = 0; i < 4; i += 1) {
        spawnParticle({
          kind: 'star',
          x: prop.x + 4 + i * 3,
          y: prop.y + 2 - (i % 2) * 2,
          vx: (i - 1.5) * 5,
          vy: -13 - i * 2,
          maxLifeMs: 950 + i * 140,
          color: i % 2 === 0 ? '#fde047' : '#fbbf24',
          size: 2,
        });
      }
      if (onCaptionChange) {
        onCaptionChange(translate('desk_lucky_cat_wave'), {
          kind: 'desk_prop',
          propId: id,
          propKind: 'lucky_cat',
          durationMs: 2000,
        });
      }
    }

    if (getMotionMode() === 'static' || !running) {
      renderFrame(now);
    }
    return { kind: 'desk_prop', propId: prop.propId, propKind: prop.propKind };
  }

  function getLayoutMetrics() {
    const loungeList = Array.isArray(stageModel.lounge) ? stageModel.lounge : [];
    const loungeActors = loungeList.map((actor, i) => {
      const sim = ensureLoungeActorSim(actor, i);
      return {
        key: actor.key,
        anchorId: sim.anchorId,
        targetAnchorId: sim.targetAnchorId,
        x: Math.round(sim.x),
        y: Math.round(sim.y),
        w: 16,
        h: 32,
        seated: Boolean(sim.seated),
      };
    });

    return {
      width: WIDTH,
      height: HEIGHT,
      desks: DESK_SLOTS.map((s) => ({
        index: s.index,
        col: s.col,
        row: s.row,
        x: s.deskX,
        y: s.deskY,
        w: 48,
        h: 46,
        deskX: s.deskX,
        deskY: s.deskY,
        chairCol: s.chairCol,
        chairRow: s.chairRow,
        chairX: s.chairX,
        chairY: s.chairY,
        charX: s.charX,
        charY: s.charY,
      })),
      loungeAnchors: LOUNGE_ANCHORS.map((a) => ({
        id: a.id,
        col: a.col,
        row: a.row,
        x: a.x,
        y: a.y,
        w: 16,
        h: 32,
        facing: a.facing,
        seated: a.seated,
        seatOffsetY: a.seatOffsetY,
      })),
      loungeActors,
      coffeeBox: {
        x: COFFEE_BOX.x,
        y: COFFEE_BOX.y,
        w: COFFEE_BOX.w,
        h: COFFEE_BOX.h,
        machineX: COFFEE_BOX.machineX,
        machineY: COFFEE_BOX.machineY,
      },
      catBox: getCurrentCatBox(),
      deskProps: DESK_PROPS.map((p) => ({
        propId: p.propId,
        propKind: p.propKind,
        deskIndex: p.deskIndex,
        col: p.col,
        row: p.row,
        x: p.x,
        y: p.y,
        w: p.w,
        h: p.h,
      })),
    };
  }

  function setHoveredRunId(runId, isActiveRun = false) {
    if (destroyed) return;
    const nextRunId = runId ? String(runId) : null;
    const nextActive = Boolean(isActiveRun);
    if (hoveredRunId === nextRunId && hoveredIsActiveRun === nextActive) {
      return;
    }
    hoveredRunId = nextRunId;
    hoveredIsActiveRun = nextActive;
    if (getMotionMode() === 'static' || !running) {
      renderFrame(effectiveNowMs());
    }
  }

  function handleClick(x, y) {
    const hit = hitTest(x, y);
    if (hit.kind === 'desk_prop' && hit.propId) {
      triggerDeskProp(hit.propId);
    } else if (hit.kind === 'cat') {
      triggerPetCat();
    } else if (hit.kind === 'coffee') {
      triggerBrewCoffee();
    } else if (hit.kind === 'actor' && hit.actor) {
      if (hit.actor.clickableAction === 'startle') {
        triggerStartle(hit.actor.key);
      } else if (onOpenTask) {
        onOpenTask(hit.actor);
      }
    }
    return hit;
  }

  function destroy() {
    stop();
    destroyed = true;
    particles = [];
    for (const k of Object.keys(loungeSimByKey)) delete loungeSimByKey[k];
    for (const k of Object.keys(startledUntilByKey)) delete startledUntilByKey[k];
    for (const k of Object.keys(prevStatusByKey)) delete prevStatusByKey[k];
    for (const k of Object.keys(propFeedbackById)) delete propFeedbackById[k];
  }

  return {
    updateState,
    start,
    stop,
    destroy,
    renderFrame,
    hitTest,
    handleClick,
    triggerPetCat,
    triggerBrewCoffee,
    triggerStartle,
    triggerDeskProp,
    getLayoutMetrics,
    setHoveredRunId,
  };
}
