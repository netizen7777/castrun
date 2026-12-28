/**
 * Independent 364x76 miniature pixel-office stage model and lightweight Canvas 2D
 * simulation renderer for the CastRun topbar capsule popover.
 *
 * Zero external dependencies. Every exported function is self-contained (with safe
 * fallbacks for exported constants/functions) so `capsule-inject.mjs` can serialize
 * them via `.toString()` into the browser IIFE without hidden closure references.
 */

export const MINI_OFFICE_WIDTH = 364;
export const MINI_OFFICE_HEIGHT = 76;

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
  const WIDTH = typeof MINI_OFFICE_WIDTH === 'number' ? MINI_OFFICE_WIDTH : 364;
  const HEIGHT = typeof MINI_OFFICE_HEIGHT === 'number' ? MINI_OFFICE_HEIGHT : 76;

  const canvas = opts.canvas || null;
  const rawSprites = opts.sprites && typeof opts.sprites === 'object' ? opts.sprites : {};
  const getTheme = typeof opts.getTheme === 'function' ? opts.getTheme : () => 'dark';
  const getMotionMode = typeof opts.getMotionMode === 'function' ? opts.getMotionMode : () => 'normal';
  const onCaptionChange = typeof opts.onCaptionChange === 'function' ? opts.onCaptionChange : null;
  const onOpenTask = typeof opts.onOpenTask === 'function' ? opts.onOpenTask : null;
  const showCanvasOverflowBadges = opts.showCanvasOverflowBadges === true;
  const translate =
    typeof opts.t === 'function'
      ? opts.t
      : (key, params) => {
          const defaults = {
            stage_more_active: '+{count} active',
            stage_more_queued: '+{count} queued',
            stage_more_done: '✓{count} done',
            coffee_brewing: 'Brewing fresh coffee ☕',
            slacker_startled: '{name} jumped and pretended to code!',
            idle_office_hint: 'Office idle · Pet gitcat or tap coffee machine',
            pet_thanks: 'Purring happily ♥',
          };
          const tpl = Object.prototype.hasOwnProperty.call(defaults, key) ? defaults[key] : key;
          const p = params && typeof params === 'object' ? params : {};
          return String(tpl).replace(/\{(\w+)\}/g, (m, k) =>
            Object.prototype.hasOwnProperty.call(p, k) ? String(p[k]) : m
          );
        };

  // Fixed spatial anchors (integer coordinates for crisp 1:1 pixel art)
  const DESK_SLOTS = [
    { index: 0, deskX: 16, deskY: 34, charX: 24, charY: 22, monitorX: 42, monitorY: 31 },
    { index: 1, deskX: 84, deskY: 34, charX: 92, charY: 22, monitorX: 110, monitorY: 31 },
    { index: 2, deskX: 152, deskY: 34, charX: 160, charY: 22, monitorX: 178, monitorY: 31 },
  ];
  const PLANT_POS = { x: 214, y: 21 };
  const COFFEE_BOX = { x: 234, y: 24, w: 22, h: 30, machineX: 237, machineY: 25 };
  const SOFA_POS = { x: 274, y: 29 };
  const CAT_BOX = { x: 325, y: 36, w: 32, h: 30, cx: 341, cy: 60 };
  const LOUNGE_MIN_X = 248;
  const LOUNGE_MAX_X = 312;
  const LOUNGE_BASE_Y = 33;

  const ROLE_FALLBACK_COLORS = {
    scout: '#38bdf8',
    planner: '#a78bfa',
    builder: '#4ade80',
    qa: '#fbbf24',
    chief: '#f87171',
    reviewer: '#f472b6',
  };

  // Image cache (gracefully skipped in Node / headless test environments without global Image)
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
  let stageMeta = {};
  let hoveredRunId = null;
  let hoveredIsActiveRun = false;

  // Dynamic simulation states
  const loungeSimByKey = Object.create(null);
  const startledUntilByKey = Object.create(null);
  const prevStatusByKey = Object.create(null);
  let prevCompletedTotal = null;
  let catPetUntilMs = 0;
  let coffeeBrewUntilMs = 0;
  let particles = [];
  let particleSeq = 0;
  let lastSmokeSpawnMs = 0;
  let lastSteamSpawnMs = 0;
  let lastZzzSpawnMs = 0;

  function currentNowMs() {
    if (typeof globalThis.performance === 'object' && typeof globalThis.performance?.now === 'function') {
      return globalThis.performance.now();
    }
    return Date.now();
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

  // Eagerly kick off sprite decoding in browser environments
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

  function spawnParticle(p) {
    if (particles.length >= 48) {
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

  function ensureLoungeActorSim(actor, index) {
    const key = actor.key || `lounge-${index}`;
    let sim = loungeSimByKey[key];
    if (!sim) {
      const startX = index === 0 ? 264 : 294;
      sim = {
        x: startX,
        targetX: startX,
        facing: index === 0 ? 'right' : 'left',
        mode: 'idle', // 'idle' | 'walk' | 'sip'
        modeUntilMs: simTimeMs + 1400 + index * 700,
        bubble: null, // '☕' | '💬' | null
        bubbleUntilMs: 0,
        phaseSeed: (index + 1) * 137,
      };
      loungeSimByKey[key] = sim;
    }
    return sim;
  }

  function syncLoungeSims() {
    const activeKeys = new Set();
    const list = Array.isArray(stageModel.lounge) ? stageModel.lounge : [];
    for (let i = 0; i < list.length; i += 1) {
      const actor = list[i];
      const key = actor.key || `lounge-${i}`;
      activeKeys.add(key);
      ensureLoungeActorSim(actor, i);
    }
    for (const k of Object.keys(loungeSimByKey)) {
      if (!activeKeys.has(k)) {
        delete loungeSimByKey[k];
      }
    }
  }

  function updateSimulation(nowMs, dtMs) {
    simTimeMs = nowMs;
    const dtSec = Math.min(0.25, Math.max(0, dtMs / 1000));
    const motion = getMotionMode();
    const isStatic = motion === 'static';

    // Update lounge pacing / coffee attraction
    const loungeList = Array.isArray(stageModel.lounge) ? stageModel.lounge : [];
    const coffeeBrewing = nowMs < coffeeBrewUntilMs;

    for (let i = 0; i < loungeList.length; i += 1) {
      const actor = loungeList[i];
      const key = actor.key || `lounge-${i}`;
      const sim = ensureLoungeActorSim(actor, i);
      const isStartled = nowMs < (startledUntilByKey[key] || 0);

      if (isStartled) {
        sim.mode = 'startled';
        continue;
      }

      if (coffeeBrewing) {
        sim.targetX = i === 0 ? 250 : 262;
        sim.bubble = '☕';
        sim.bubbleUntilMs = coffeeBrewUntilMs;
      } else if (!isStatic && nowMs >= sim.modeUntilMs) {
        // Deterministic pseudo-random wandering inside lounge zone
        const tick = Math.floor(nowMs / 1000) + sim.phaseSeed + i * 31;
        const roll = Math.abs(Math.imul(tick, 2654435761) >>> 0) % 100;
        if (roll < 45) {
          sim.mode = 'walk';
          const span = LOUNGE_MAX_X - LOUNGE_MIN_X;
          const base = LOUNGE_MIN_X + (roll % Math.max(1, span));
          sim.targetX = Math.max(LOUNGE_MIN_X, Math.min(LOUNGE_MAX_X, base));
          sim.modeUntilMs = nowMs + 2200 + (roll % 1200);
        } else {
          sim.mode = roll < 75 ? 'sip' : 'idle';
          sim.targetX = sim.x;
          sim.modeUntilMs = nowMs + 1800 + (roll % 1600);
          if (roll > 62) {
            sim.bubble = roll % 2 === 0 ? '☕' : '💬';
            sim.bubbleUntilMs = nowMs + 1700;
          }
        }
      }

      if (!isStatic) {
        const dx = sim.targetX - sim.x;
        if (Math.abs(dx) > 1.2) {
          const speed = coffeeBrewing ? 26 : 16;
          const step = Math.sign(dx) * Math.min(Math.abs(dx), speed * dtSec);
          sim.x += step;
          sim.facing = dx >= 0 ? 'right' : 'left';
          sim.mode = 'walk';
        } else {
          sim.x = sim.targetX;
          if (sim.mode === 'walk') {
            sim.mode = coffeeBrewing ? 'sip' : 'idle';
          }
        }
      }

      if (sim.bubbleUntilMs > 0 && nowMs >= sim.bubbleUntilMs) {
        sim.bubble = null;
        sim.bubbleUntilMs = 0;
      }
    }

    // Ambient particles: failed smoke, coffee steam, idle cat Zzz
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
          y: COFFEE_BOX.machineY + 2,
          vx: ((particleSeq % 2) === 0 ? 3 : -2),
          vy: -12,
          maxLifeMs: 1050,
          color: '#f8fafc',
          size: 2,
        });
      }

      const catSleeping = Boolean(stageModel.isIdle) && nowMs >= catPetUntilMs;
      if (catSleeping && nowMs - lastZzzSpawnMs >= 1150) {
        lastZzzSpawnMs = nowMs;
        spawnParticle({
          kind: 'zzz',
          x: CAT_BOX.cx + 6,
          y: CAT_BOX.cy - 14,
          vx: 4,
          vy: -9,
          maxLifeMs: 1800,
          color: '#93c5fd',
          size: 2,
          text: particleSeq % 2 === 0 ? 'Z' : 'z',
        });
      }

      // Advance particles
      const nextParticles = [];
      for (let i = 0; i < particles.length; i += 1) {
        const p = particles[i];
        p.lifeMs += dtMs;
        if (p.lifeMs >= p.maxLifeMs) continue;
        p.x += p.vx * dtSec;
        p.y += p.vy * dtSec;
        if (p.kind === 'confetti') {
          p.vy += 22 * dtSec; // gentle gravity
        }
        nextParticles.push(p);
      }
      particles = nextParticles;
    }
  }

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
    // Tail pointer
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
    } else if (symbol === '☕') {
      // Tiny pixel coffee mug
      ctx.fillStyle = '#92400e';
      ctx.fillRect(bx + 3, by + 4, 4, 4);
      ctx.fillStyle = '#d97706';
      ctx.fillRect(bx + 7, by + 5, 1, 2);
      ctx.fillStyle = '#e2e8f0';
      ctx.fillRect(bx + 4, by + 2, 1, 1);
      ctx.fillRect(bx + 6, by + 2, 1, 1);
    } else {
      // Tiny pixel chat dots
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

    // Graceful pixel-block fallback (headless Node / unloaded sprite)
    const bodyColor =
      (actor && actor.workerColor) ||
      ROLE_FALLBACK_COLORS[baseRoleKey] ||
      '#60a5fa';
    // Head
    ctx.fillStyle = '#fde68a';
    ctx.fillRect(x + 4, y + 6, 8, 7);
    // Hair
    ctx.fillStyle = '#1e293b';
    ctx.fillRect(x + 4, y + 4, 8, 3);
    // Eyes
    ctx.fillStyle = '#0f172a';
    ctx.fillRect(x + 6, y + 9, 1, 1);
    ctx.fillRect(x + 9, y + 9, 1, 1);
    // Torso
    ctx.fillStyle = bodyColor;
    ctx.fillRect(x + 3, y + 13, 10, 9);
    // Arms subtle typing offset
    const armShift = col % 2 === 0 ? 0 : 1;
    ctx.fillStyle = '#fde68a';
    ctx.fillRect(x + 2, y + 15 + armShift, 2, 4);
    ctx.fillRect(x + 12, y + 16 - armShift, 2, 4);
    // Legs
    ctx.fillStyle = '#334155';
    ctx.fillRect(x + 4, y + 22, 3, 7);
    ctx.fillRect(x + 9, y + 22, 3, 7);
  }

  function drawDeskProp(ctx, slot, actor, nowMs, isDark, runHighlightMode) {
    const { deskX, deskY, charX, charY, monitorX, monitorY } = slot;
    const isOccupied = Boolean(actor);
    const isRunning = isOccupied && actor.statusKey === 'running';
    const isNeedsInput = isOccupied && actor.statusKey === 'needs_input';
    const isFailed = isOccupied && actor.statusKey === 'failed';

    // Subtle floor shadow under desk
    ctx.fillStyle = isDark ? 'rgba(2, 6, 23, 0.42)' : 'rgba(15, 23, 42, 0.14)';
    ctx.fillRect(deskX + 2, deskY + 29, 44, 4);

    // Highlight floor halo when hovering matching active Run
    if (runHighlightMode === 'active_match') {
      const accent = (actor && actor.workerColor) || '#3b82f6';
      ctx.fillStyle = isDark ? 'rgba(59, 130, 246, 0.24)' : 'rgba(59, 130, 246, 0.18)';
      ctx.fillRect(deskX - 2, deskY - 12, 52, 46);
      ctx.fillStyle = accent;
      ctx.fillRect(deskX - 2, deskY + 32, 52, 2);
    }

    // 1) Seated character behind desk (drawn before desk surface for 2.5D depth)
    if (isOccupied) {
      let row = 0; // Front-facing behind desk
      let col = 7; // Idle
      let bounceY = 0;
      const animTick = Math.floor(nowMs / 240);

      if (isNeedsInput) {
        col = 7;
        bounceY = -Math.round(Math.abs(Math.sin(nowMs / 210)) * 3);
      } else if (isFailed) {
        col = 7;
      } else if (isRunning) {
        if (actor.activity === 'read') {
          col = 5 + (Math.floor(nowMs / 460) % 2); // cols 5-6 holding doc
        } else {
          col = 3 + (animTick % 2); // cols 3-4 seated typing
        }
      }
      drawCharacterSprite(ctx, actor, charX, charY + bounceY, row, col, false);
    }

    // 2) Desk front (48x32)
    const deskImg = resolveImage('desk_front');
    if (deskImg) {
      safeDrawImage(ctx, deskImg, 0, 0, 48, 32, deskX, deskY, 48, 32);
    } else {
      ctx.fillStyle = isDark ? '#475569' : '#c09a6b';
      ctx.fillRect(deskX + 2, deskY + 11, 44, 10);
      ctx.fillStyle = isDark ? '#334155' : '#9c774c';
      ctx.fillRect(deskX + 4, deskY + 21, 4, 10);
      ctx.fillRect(deskX + 40, deskY + 21, 4, 10);
    }

    // 3) Monitor on desk right side (16x32): off when empty/failed, 3-frame cycle when active
    let monitorKey = 'monitor_off';
    if (isRunning) {
      const mFrame = (Math.floor(nowMs / 360) + slot.index) % 3;
      monitorKey = `monitor_on_${mFrame + 1}`;
    } else if (isNeedsInput) {
      monitorKey = Math.floor(nowMs / 500) % 2 === 0 ? 'monitor_on_1' : 'monitor_on_2';
    }
    const monitorImg = resolveImage(monitorKey);
    if (monitorImg) {
      safeDrawImage(ctx, monitorImg, 0, 0, 16, 32, monitorX, monitorY, 16, 32);
    } else {
      ctx.fillStyle = '#1e293b';
      ctx.fillRect(monitorX + 2, monitorY + 5, 12, 10);
      ctx.fillStyle = isRunning || isNeedsInput ? '#38bdf8' : '#0f172a';
      ctx.fillRect(monitorX + 3, monitorY + 6, 10, 7);
      ctx.fillStyle = '#475569';
      ctx.fillRect(monitorX + 6, monitorY + 15, 4, 3);
    }

    // Cool blue screen reflection on desk surface when monitor is active in dark theme
    if ((isRunning || isNeedsInput) && isDark) {
      ctx.fillStyle = 'rgba(56, 189, 248, 0.16)';
      ctx.fillRect(deskX + 18, deskY + 13, 24, 6);
    }

    // 4) Worker color LED light strip along front lip of desk
    const ledColor = isOccupied
      ? isFailed
        ? '#ef4444'
        : isNeedsInput
          ? '#f59e0b'
          : actor.workerColor || '#3b82f6'
      : isDark
        ? 'rgba(148, 163, 184, 0.18)'
        : 'rgba(100, 116, 139, 0.22)';
    ctx.fillStyle = ledColor;
    ctx.fillRect(deskX + 8, deskY + 25, 32, 2);
    if (isOccupied) {
      ctx.fillStyle = isDark ? 'rgba(255, 255, 255, 0.12)' : 'rgba(255, 255, 255, 0.35)';
      ctx.fillRect(deskX + 10, deskY + 25, 8, 1);
    }

    // 5) Desk lamp on first desk left corner
    if (slot.index === 0) {
      const lampOn = isDark || isOccupied;
      const lampImg = resolveImage(lampOn ? 'desk_lamp_on' : 'desk_lamp_off');
      if (lampOn && isDark) {
        ctx.fillStyle = 'rgba(251, 191, 36, 0.14)';
        ctx.fillRect(deskX - 2, deskY + 5, 20, 14);
      }
      if (lampImg) {
        safeDrawImage(ctx, lampImg, 0, 0, 16, 16, deskX + 1, deskY + 2, 14, 14);
      } else {
        ctx.fillStyle = lampOn ? '#fbbf24' : '#64748b';
        ctx.fillRect(deskX + 4, deskY + 6, 6, 4);
        ctx.fillStyle = '#475569';
        ctx.fillRect(deskX + 6, deskY + 10, 2, 5);
      }
    }

    // 6) Status pixel bubbles for needs_input (?) and failed (!)
    if (isNeedsInput) {
      const bob = Math.round(Math.sin(nowMs / 240) * 1.5);
      drawPixelBubble(ctx, charX + 8, 8 + bob, '#f59e0b', '#78350f', '?', '#ffffff');
    } else if (isFailed) {
      drawPixelBubble(ctx, charX + 8, 8, '#ef4444', '#7f1d1d', '!', '#ffffff');
    }

    // Dim non-matching desks slightly when hovering an active Run
    if (runHighlightMode === 'active_dim') {
      ctx.fillStyle = isDark ? 'rgba(9, 13, 24, 0.36)' : 'rgba(241, 245, 249, 0.36)';
      ctx.fillRect(deskX - 1, deskY - 12, 50, 45);
    } else if (runHighlightMode === 'history_mark') {
      // Gentle subtle corner pip without interrupting live desk
      ctx.fillStyle = '#94a3b8';
      ctx.fillRect(deskX + 42, deskY + 11, 3, 3);
    }
  }

  function drawLoungeArea(ctx, nowMs, isDark) {
    // Cozy lounge rug
    ctx.fillStyle = isDark ? 'rgba(51, 65, 85, 0.45)' : 'rgba(186, 200, 220, 0.42)';
    ctx.fillRect(222, 42, 134, 28);
    ctx.fillStyle = isDark ? 'rgba(71, 85, 105, 0.5)' : 'rgba(148, 163, 184, 0.35)';
    ctx.fillRect(224, 44, 130, 24);

    // Tall potted plant near zone divider
    const plantImg = resolveImage('plant');
    if (plantImg) {
      safeDrawImage(ctx, plantImg, 0, 0, 16, 32, PLANT_POS.x, PLANT_POS.y, 16, 32);
    } else {
      ctx.fillStyle = '#22c55e';
      ctx.fillRect(PLANT_POS.x + 3, PLANT_POS.y + 4, 10, 14);
      ctx.fillStyle = '#b45309';
      ctx.fillRect(PLANT_POS.x + 4, PLANT_POS.y + 18, 8, 10);
    }

    // Coffee bar cabinet + coffee machine (16x16)
    ctx.fillStyle = isDark ? '#334155' : '#b08968';
    ctx.fillRect(COFFEE_BOX.x, 39, 22, 15);
    ctx.fillStyle = isDark ? '#475569' : '#d4a373';
    ctx.fillRect(COFFEE_BOX.x, 39, 22, 3);

    const brewing = nowMs < coffeeBrewUntilMs;
    const cmFrame = brewing ? (Math.floor(nowMs / 200) % 3) + 1 : 1;
    const coffeeImg = resolveImage(`coffee_machine_${cmFrame}`);
    if (coffeeImg) {
      safeDrawImage(ctx, coffeeImg, 0, 0, 16, 16, COFFEE_BOX.machineX, COFFEE_BOX.machineY, 16, 16);
    } else {
      ctx.fillStyle = '#475569';
      ctx.fillRect(COFFEE_BOX.machineX + 2, COFFEE_BOX.machineY + 2, 12, 13);
      ctx.fillStyle = brewing ? '#f59e0b' : '#22c55e';
      ctx.fillRect(COFFEE_BOX.machineX + 10, COFFEE_BOX.machineY + 4, 2, 2);
    }

    // Sofa (32x16)
    const sofaImg = resolveImage('sofa_front');
    if (sofaImg) {
      safeDrawImage(ctx, sofaImg, 0, 0, 32, 16, SOFA_POS.x, SOFA_POS.y, 32, 16);
    } else {
      ctx.fillStyle = isDark ? '#4f46e5' : '#6366f1';
      ctx.fillRect(SOFA_POS.x, SOFA_POS.y + 2, 32, 14);
      ctx.fillStyle = isDark ? '#6366f1' : '#818cf8';
      ctx.fillRect(SOFA_POS.x + 3, SOFA_POS.y + 4, 26, 8);
    }

    // Lounge actors (up to 2)
    const loungeList = Array.isArray(stageModel.lounge) ? stageModel.lounge : [];
    for (let i = 0; i < loungeList.length; i += 1) {
      const actor = loungeList[i];
      const key = actor.key || `lounge-${i}`;
      const sim = ensureLoungeActorSim(actor, i);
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
        col = 3 + (Math.floor(nowMs / 110) % 2); // Frantic pretend-typing!
      } else if (sim.mode === 'walk') {
        row = 2; // Side view
        col = Math.floor(nowMs / 180) % 3; // Walk cols 0-2
        flipX = sim.facing === 'left';
      } else {
        row = 0;
        col = 7; // Standing idle
      }

      // Subtle floor shadow
      ctx.fillStyle = isDark ? 'rgba(2, 6, 23, 0.35)' : 'rgba(15, 23, 42, 0.14)';
      ctx.fillRect(Math.round(sim.x) + 3, LOUNGE_BASE_Y + 29, 10, 3);

      // Run highlight marker if hovering matching Run
      if (hoveredRunId && actor.runId === hoveredRunId) {
        ctx.fillStyle = hoveredIsActiveRun ? 'rgba(59, 130, 246, 0.28)' : 'rgba(148, 163, 184, 0.24)';
        ctx.fillRect(Math.round(sim.x) - 1, LOUNGE_BASE_Y + 2, 18, 30);
      }

      drawCharacterSprite(ctx, actor, sim.x, LOUNGE_BASE_Y + offsetY, row, col, flipX);

      // Bubbles
      if (isStartled) {
        drawPixelBubble(ctx, sim.x + 8, LOUNGE_BASE_Y - 10 + offsetY, '#ef4444', '#7f1d1d', '!', '#ffffff');
      } else if (sim.bubble) {
        const bg = isDark ? '#1e293b' : '#ffffff';
        const border = isDark ? '#475569' : '#94a3b8';
        drawPixelBubble(ctx, sim.x + 8, LOUNGE_BASE_Y - 9, bg, border, sim.bubble, isDark ? '#e2e8f0' : '#334155');
      }
    }

    // Resident gitcat cushion & pet sprite (96x96 sheet: row 0 down 6x16x32, row 2 side 3x32x32)
    ctx.fillStyle = isDark ? '#7c2d12' : '#fb923c';
    ctx.fillRect(CAT_BOX.cx - 12, CAT_BOX.cy - 4, 24, 9);
    ctx.fillStyle = isDark ? '#9a3412' : '#fdba74';
    ctx.fillRect(CAT_BOX.cx - 10, CAT_BOX.cy - 3, 20, 6);

    const isPetted = nowMs < catPetUntilMs;
    const isIdleOffice = Boolean(stageModel.isIdle);
    const catImg = resolveImage('gitcat');
    const purrBounce = isPetted ? -Math.round(Math.abs(Math.sin(nowMs / 130)) * 2.5) : 0;

    if (catImg) {
      let frame = 0;
      if (isPetted) {
        frame = Math.floor(nowMs / 150) % 4;
      } else if (!isIdleOffice) {
        // Occasional tail wag while office is busy
        const cycle = Math.floor(nowMs / 350) % 9;
        frame = cycle < 3 ? cycle : 0;
      } else {
        frame = 0;
      }
      const sx = frame * 16;
      const sy = 0; // Front/lounging row (16x32 per frame)
      safeDrawImage(ctx, catImg, sx, sy, 16, 32, CAT_BOX.cx - 8, CAT_BOX.cy - 26 + purrBounce, 16, 32);
    } else {
      ctx.fillStyle = '#1e293b';
      ctx.fillRect(CAT_BOX.cx - 5, CAT_BOX.cy - 9 + purrBounce, 10, 7);
      ctx.fillStyle = '#f472b6';
      ctx.fillRect(CAT_BOX.cx - 1, CAT_BOX.cy - 6 + purrBounce, 2, 1);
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
        // Crisp tiny pixel Z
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

    const theme = String(getTheme() || 'dark').toLowerCase();
    const isDark = theme !== 'light';

    if (typeof ctx.clearRect === 'function') {
      ctx.clearRect(0, 0, WIDTH, HEIGHT);
    }

    // 1) Top wall (~18px) + baseboard (2px)
    ctx.fillStyle = isDark ? '#1a2236' : '#eff3f8';
    ctx.fillRect(0, 0, WIDTH, 18);
    ctx.fillStyle = isDark ? '#25314d' : '#e2e8f0';
    ctx.fillRect(0, 0, WIDTH, 2);
    ctx.fillStyle = isDark ? '#0f172a' : '#cbb69d';
    ctx.fillRect(0, 18, WIDTH, 2);

    // Windows in top wall
    const winImg = resolveImage(isDark ? 'window_night' : 'window_day');
    const windowXs = [72, 250];
    for (let i = 0; i < windowXs.length; i += 1) {
      const wx = windowXs[i];
      if (winImg) {
        safeDrawImage(ctx, winImg, 0, 0, 32, 32, wx, 1, 16, 16);
      } else {
        ctx.fillStyle = isDark ? '#1e3a8a' : '#bae6fd';
        ctx.fillRect(wx, 2, 16, 14);
        ctx.fillStyle = isDark ? '#93c5fd' : '#ffffff';
        ctx.fillRect(wx + 7, 2, 2, 14);
        ctx.fillRect(wx, 8, 16, 2);
      }
    }

    // 2) Floor (~56px from y=20..76)
    ctx.fillStyle = isDark ? '#141b2d' : '#e3d5c1';
    ctx.fillRect(0, 20, WIDTH, HEIGHT - 20);

    // Wood plank horizontal stripes
    ctx.fillStyle = isDark ? 'rgba(255, 255, 255, 0.03)' : 'rgba(139, 108, 72, 0.1)';
    for (let fy = 26; fy < HEIGHT; fy += 8) {
      ctx.fillRect(0, fy, WIDTH, 1);
    }

    // Soft window light cast onto floor
    for (let i = 0; i < windowXs.length; i += 1) {
      const wx = windowXs[i];
      ctx.fillStyle = isDark ? 'rgba(96, 165, 250, 0.06)' : 'rgba(254, 249, 195, 0.28)';
      ctx.fillRect(wx - 4, 20, 24, 22);
    }

    // Subtle divider trim between work bay and lounge
    ctx.fillStyle = isDark ? 'rgba(148, 163, 184, 0.14)' : 'rgba(100, 116, 139, 0.18)';
    ctx.fillRect(212, 20, 1, HEIGHT - 20);

    // 3) Left 3 desks (fixed coordinates for zero layout jump between idle & active)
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
      drawDeskProp(ctx, DESK_SLOTS[i], actor, nowMs, isDark, highlightMode);
    }

    // 4) Right lounge area (plant, coffee machine, sofa, lounge actors, resident gitcat)
    drawLoungeArea(ctx, nowMs, isDark);

    // 5) Particles (and optional canvas overflow badges; disabled by default when DOM layer renders them)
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
    const minInterval = mode === 'eco' ? 125 : 33; // ~8fps for eco, ~30fps for normal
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

    // Detect newly completed tasks for green star / confetti celebration burst
    const nextActors = [
      ...(Array.isArray(nextModel.desks) ? nextModel.desks : []),
      ...(Array.isArray(nextModel.lounge) ? nextModel.lounge : []),
    ];
    let celebrated = false;
    for (let i = 0; i < nextActors.length; i += 1) {
      const a = nextActors[i];
      if (!a || !a.key) continue;
      const prevSt = prevStatusByKey[a.key];
      if (
        (prevSt === 'running' || prevSt === 'needs_input') &&
        a.statusKey === 'completed'
      ) {
        const sim = loungeSimByKey[a.key];
        spawnCelebrationBurst(sim ? sim.x + 8 : 276, LOUNGE_BASE_Y + 8);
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
      spawnCelebrationBurst(108, 30);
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
    stageMeta = nextMeta;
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

    // 1) Desk actors
    const desks = Array.isArray(stageModel.desks) ? stageModel.desks : [];
    for (let i = 0; i < desks.length; i += 1) {
      const actor = desks[i];
      const slot = DESK_SLOTS[actor.slotIndex] || DESK_SLOTS[i];
      if (!slot) continue;
      if (
        px >= slot.deskX &&
        px <= slot.deskX + 48 &&
        py >= slot.charY - 4 &&
        py <= slot.deskY + 32
      ) {
        return { kind: 'actor', actor };
      }
    }

    // 2) Lounge actors (use live sim x so moving actors hit accurately)
    const lounge = Array.isArray(stageModel.lounge) ? stageModel.lounge : [];
    for (let i = lounge.length - 1; i >= 0; i -= 1) {
      const actor = lounge[i];
      const sim = ensureLoungeActorSim(actor, i);
      if (
        px >= sim.x - 2 &&
        px <= sim.x + 18 &&
        py >= LOUNGE_BASE_Y - 2 &&
        py <= LOUNGE_BASE_Y + 34
      ) {
        return { kind: 'actor', actor };
      }
    }

    // 3) Resident gitcat
    if (
      px >= CAT_BOX.x &&
      px <= CAT_BOX.x + CAT_BOX.w &&
      py >= CAT_BOX.y &&
      py <= CAT_BOX.y + CAT_BOX.h
    ) {
      return { kind: 'cat' };
    }

    // 4) Coffee machine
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
    const now = currentNowMs();
    catPetUntilMs = now + 2400;
    for (let i = 0; i < 4; i += 1) {
      spawnParticle({
        kind: 'heart',
        x: CAT_BOX.cx - 4 + i * 3,
        y: CAT_BOX.cy - 16 - (i % 2) * 3,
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
    const now = currentNowMs();
    coffeeBrewUntilMs = now + 3200;
    for (let i = 0; i < 5; i += 1) {
      spawnParticle({
        kind: 'steam',
        x: COFFEE_BOX.machineX + 5 + (i % 3) * 2,
        y: COFFEE_BOX.machineY + 2 - i,
        vx: (i % 2 === 0 ? 3 : -2),
        vy: -13 - i,
        maxLifeMs: 1000 + i * 140,
        color: '#f8fafc',
        size: 2,
      });
    }
    const loungeList = Array.isArray(stageModel.lounge) ? stageModel.lounge : [];
    for (let i = 0; i < loungeList.length; i += 1) {
      const sim = ensureLoungeActorSim(loungeList[i], i);
      sim.targetX = i === 0 ? 250 : 262;
      sim.bubble = '☕';
      sim.bubbleUntilMs = coffeeBrewUntilMs;
    }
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
    const now = currentNowMs();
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
      renderFrame(currentNowMs());
    }
  }

  function handleClick(x, y) {
    const hit = hitTest(x, y);
    if (hit.kind === 'cat') {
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
    setHoveredRunId,
  };
}
