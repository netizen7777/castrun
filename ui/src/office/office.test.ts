import {describe, it} from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import * as esbuild from 'esbuild';
import {parseHTML} from 'linkedom';
import {setUiLocale, t} from '../i18n/index.ts';
import {
  assignSeat,
  autoHeightForWidth,
  BASE_ROWS,
  buildOfficeMap,
  computeTaskConcurrency,
  DEFAULT_OFFICE_HEIGHT,
  findPath,
  getLoungeSeatingPoseAt,
  isWalkable,
  maxOfficeDrawerHeight,
  OFFICE_HEIGHT_PRESETS,
  targetColsForWidth,
  TILE_SIZE,
} from './layout.ts';
import {
  ARCHITECTURAL_PALETTES,
  bubbleColors,
  CARPET_FALLBACK,
  CARPET_RUG_PALETTES,
  computeEdgeFeatherParams,
  computeNeedsInputBubbleBobY,
  drawLiveClockHands,
  FLOOR_FALLBACK,
  FLOOR_WOOD_PALETTES,
  getCarpetRugPalette,
  getFloorWoodPalette,
  getFurnitureDrawOffsetX,
  getGlassPartitionBounds,
  getGlassPartitionPalette,
  getOfficeTransform,
  getThresholdTransitions,
  getWindowAdjacency,
  getWindowFramePalette,
  getWindowGlassRect,
  GLASS_PARTITION_PALETTES,
  hasFloorContactShadow,
  isDeskLampFlipped,
  isMoonWindow,
  isSideSeatingFlipped,
  panoramaHorizonY,
  parseCssColorToRgb,
  renderOfficeCanvas,
  resolveAgentSortY,
  resolveStageBackdropColor,
  resolveWoodFloorFamily,
  WINDOW_FRAME_PALETTES,
} from './renderer.ts';
import type {OfficeImageAtlas} from './assets.ts';
import {
  formatAmbientActivity,
  getAgentSeatedOffsetX,
  getAgentSeatedOffsetY,
  getAgentVisualX,
  getAgentVisualY,
  OfficeSimulation,
} from './state.ts';
import {
  OFFICE_ROLES,
  resolveOfficeRole,
  type OfficeExternalSession,
  type OfficeFurnitureAsset,
  type OfficeRole,
  type OfficeTaskInput,
  type TileCoord,
} from './types.ts';

setUiLocale('zh-CN', null);

function officeTask(
  overrides: Partial<OfficeTaskInput> & Pick<OfficeTaskInput, 'key' | 'taskId' | 'status'>,
): OfficeTaskInput {
  return {
    runId: 'run-1',
    runName: 'run',
    projectLabel: 'proj',
    worker: 'cursor',
    model: null,
    role: null,
    roleLabel: null,
    readOnly: false,
    dependsOn: [],
    resourceLocks: [],
    fallbackFrom: null,
    elapsedSeconds: null,
    latestKind: null,
    latestTitle: null,
    isSelected: false,
    isCurrentRun: true,
    ...overrides,
  };
}

function assertAdjacentPath(start: TileCoord, path: TileCoord[]): void {
  assert.ok(path.length > 0);
  let prev = start;
  for (const step of path) {
    assert.equal(Math.abs(step.col - prev.col) + Math.abs(step.row - prev.row), 1);
    prev = step;
  }
}

function externalSession(
  overrides: Partial<OfficeExternalSession> & Pick<OfficeExternalSession, 'session_id'>,
): OfficeExternalSession {
  return {
    client: 'cursor',
    client_label: 'Cursor',
    activity_state: 'active',
    age_seconds: 30,
    project_label: 'proj',
    project_path: '/work/proj',
    title: 'chat',
    latest_kind: 'tool',
    latest_title: 'write_file',
    model: null,
    source_path: '/tmp/session.jsonl',
    recent_messages: [],
    ...overrides,
  };
}

function resident(sim: OfficeSimulation, role: OfficeRole) {
  return Array.from(sim.agents.values()).find((agent) => agent.role === role && agent.isResident);
}

function loungeSide(sim: OfficeSimulation, col: number): 'left' | 'right' | 'work' {
  if (col <= sim.map.leftLoungeSpan.maxCol) return 'left';
  if (col >= sim.map.rightLoungeSpan.minCol) return 'right';
  return 'work';
}

describe('resolveOfficeRole', () => {
  it('returns an explicit legal role unchanged', () => {
    for (const role of OFFICE_ROLES) {
      assert.equal(resolveOfficeRole({role, readOnly: true, track: 'hard'}), role);
    }
  });

  it('falls back from readOnly, hard track, then builder when role is absent', () => {
    assert.equal(resolveOfficeRole({readOnly: true}), 'scout');
    assert.equal(resolveOfficeRole({role: null, readOnly: true, track: 'hard'}), 'scout');
    assert.equal(resolveOfficeRole({track: 'hard'}), 'chief');
    assert.equal(resolveOfficeRole({role: null, track: 'hard', readOnly: false}), 'chief');
    assert.equal(resolveOfficeRole({}), 'builder');
    assert.equal(resolveOfficeRole({role: 'intern', track: 'easy'}), 'builder');
  });
});

describe('computeTaskConcurrency', () => {
  it('counts a dependency chain as serial', () => {
    const tasks = [
      officeTask({key: 'a', taskId: 'A', status: 'pending'}),
      officeTask({key: 'b', taskId: 'B', status: 'pending', dependsOn: ['A']}),
      officeTask({key: 'c', taskId: 'C', status: 'pending', dependsOn: ['B']}),
    ];
    assert.equal(computeTaskConcurrency(tasks), 1);
  });

  it('counts a fork as the widest layer', () => {
    const tasks = [
      officeTask({key: 'a', taskId: 'A', status: 'pending'}),
      officeTask({key: 'b', taskId: 'B', status: 'pending', dependsOn: ['A']}),
      officeTask({key: 'c', taskId: 'C', status: 'pending', dependsOn: ['A']}),
    ];
    assert.equal(computeTaskConcurrency(tasks), 2);
  });

  it('treats a dependency cycle as independent tasks', () => {
    const tasks = [
      officeTask({key: 'a', taskId: 'A', status: 'pending', dependsOn: ['B']}),
      officeTask({key: 'b', taskId: 'B', status: 'pending', dependsOn: ['A']}),
      officeTask({key: 'c', taskId: 'C', status: 'pending', dependsOn: ['B']}),
    ];
    assert.equal(computeTaskConcurrency(tasks), 3);
  });

  it('sums layer width across runs and raises it to occupied seats', () => {
    const tasks = [
      officeTask({key: 'a', taskId: 'A', status: 'pending', runId: 'r1'}),
      officeTask({key: 'b', taskId: 'B', status: 'pending', runId: 'r1', dependsOn: ['A']}),
      officeTask({key: 'c', taskId: 'A', status: 'pending', runId: 'r2'}),
      officeTask({key: 'd', taskId: 'B', status: 'pending', runId: 'r2', dependsOn: ['A']}),
      officeTask({key: 'e', taskId: 'C', status: 'pending', runId: 'r2', dependsOn: ['A']}),
    ];
    assert.equal(computeTaskConcurrency(tasks), 3);

    const occupied = [
      officeTask({key: 'a', taskId: 'A', status: 'running'}),
      officeTask({key: 'b', taskId: 'B', status: 'failed', dependsOn: ['A']}),
    ];
    assert.equal(computeTaskConcurrency(occupied), 2);
  });
});

describe('office layout', () => {
  it('keeps a desk for every role and a path from the lounge to the builder chair', () => {
    const map = buildOfficeMap({mode: 'serial', requiredSeats: 6});
    assert.equal(map.rows, 8);
    assert.ok(map.seats.length >= OFFICE_ROLES.length);
    for (const role of OFFICE_ROLES) {
      const seat = map.seats.find((item) => item.rolePreference.length === 1 && item.rolePreference[0] === role);
      assert.ok(seat, role);
      assert.equal(isWalkable(map, seat.chairCoord.col, seat.chairCoord.row), true);
    }
    assert.ok(map.leftLoungeSpots.length > 0);
    assert.ok(map.rightLoungeSpots.length > 0);
    const startSpot = map.leftLoungeSpots[0];
    const builder = map.seats.find((seat) => seat.id === 'builder');
    assert.ok(builder);
    const path = findPath(map, startSpot, builder.chairCoord);
    assertAdjacentPath(startSpot, path);
    assert.deepEqual(path[path.length - 1], builder.chairCoord);
  });

  it('prefers the role desk, then an overflow seat, and returns null when every seat is taken', () => {
    const map = buildOfficeMap({extraSeats: 1});
    for (const role of OFFICE_ROLES) {
      const seat = assignSeat(map, role, []);
      assert.equal(seat?.id, role);
    }
    const overflow = assignSeat(map, 'builder', ['builder']);
    assert.equal(overflow?.id, 'overflow-1');
    assert.equal(assignSeat(map, 'builder', map.seats.map((seat) => seat.id)), null);
  });
});

describe('OfficeSimulation', () => {
  it('places historical tasks without handoff or rescue scripts', () => {
    const sim = new OfficeSimulation();
    sim.syncTasks(
      [
        officeTask({key: 'done', taskId: 'A', status: 'completed', role: 'planner'}),
        officeTask({
          key: 'broke',
          taskId: 'B',
          status: 'failed',
          role: 'builder',
          fallbackFrom: 'codebuddy',
        }),
        officeTask({
          key: 'next',
          taskId: 'C',
          status: 'running',
          role: 'qa',
          dependsOn: ['A'],
        }),
      ],
      {resetAnimations: true},
    );

    assert.equal(sim.animQueue.some((ev) => ev.kind === 'dag_handoff' || ev.kind === 'rescue'), false);
    assert.equal(sim.effects.length, 0);
    assert.equal(sim.ghosts.length, 0);

    const done = sim.agents.get('done');
    assert.ok(done);
    assert.ok(done.assignedSeatId !== null);

    const broke = sim.agents.get('broke');
    assert.ok(broke);
    assert.equal(broke.action, 'error');
    const seat = sim.map.seats.find((item) => item.id === broke.seatId);
    assert.ok(seat);
    assert.equal(broke.tileCol, seat.chairCoord.col);
    assert.equal(broke.tileRow, seat.chairCoord.row);
  });

  it('plays a DAG handoff, then rests the giver and seats the receiver', () => {
    const sim = new OfficeSimulation();
    const giver = officeTask({key: 'a', taskId: 'A', status: 'running', role: 'planner'});
    const receiver = officeTask({
      key: 'b',
      taskId: 'B',
      status: 'pending',
      role: 'builder',
      dependsOn: ['A'],
    });
    sim.syncTasks([giver, receiver], {resetAnimations: false});
    sim.syncTasks(
      [
        {...giver, status: 'completed'},
        {...receiver, status: 'running'},
      ],
      {resetAnimations: false},
    );

    const agentA = sim.agents.get('a');
    const agentB = sim.agents.get('b');
    assert.ok(agentA);
    assert.ok(agentB);
    const openingAction = agentA.action;
    const openingPaper = agentA.carryingPaper;
    assert.equal(openingPaper, true);
    assert.ok(openingAction === 'handoff_walk' || openingAction === 'handoff_give');

    let settled = false;
    for (let step = 0; step < 400; step++) {
      sim.tick(0.1);
      const seat = sim.map.seats.find((item) => item.id === agentB.seatId);
      const giverResting =
        agentA.action === 'rest' &&
        agentA.carryingPaper === false &&
        sim.map.loungeSpots.some((spot) => spot.col === agentA.tileCol && spot.row === agentA.tileRow);
      const receiverWorking =
        seat !== undefined &&
        agentB.path.length === 0 &&
        agentB.tileCol === seat.chairCoord.col &&
        agentB.tileRow === seat.chairCoord.row &&
        (agentB.action === 'type' || agentB.action === 'read' || agentB.action === 'idle');
      if (giverResting && receiverWorking) {
        settled = true;
        break;
      }
    }
    assert.equal(settled, true);
  });

  it('starts a rescue run and pulse when fallbackFrom becomes codebuddy', () => {
    const sim = new OfficeSimulation();
    const task = officeTask({key: 'r', taskId: 'R', status: 'running', role: 'builder', fallbackFrom: null});
    sim.syncTasks([task], {resetAnimations: false});
    sim.syncTasks([{...task, fallbackFrom: 'codebuddy'}], {resetAnimations: false});

    const agent = sim.agents.get('r');
    assert.ok(agent);
    assert.equal(agent.action, 'rescue_run');
    assert.ok(sim.effects.some((effect) => effect.kind === 'rescue_pulse'));
  });

  it('sits the waiting qa on the lock bench', () => {
    const sim = new OfficeSimulation();
    sim.syncTasks(
      [
        officeTask({
          key: 'qa-run',
          taskId: 'Q1',
          status: 'running',
          role: 'qa',
          resourceLocks: ['browser'],
        }),
        officeTask({
          key: 'qa-wait',
          taskId: 'Q2',
          status: 'pending',
          role: 'qa',
          resourceLocks: ['browser'],
        }),
      ],
      {resetAnimations: false},
    );

    const waiter = sim.agents.get('qa-wait');
    assert.ok(waiter);
    assert.equal(waiter.action, 'wait_lock');
    assert.equal(waiter.tileCol, sim.map.waitBenchCoord.col);
    assert.equal(waiter.tileRow, sim.map.waitBenchCoord.row);
  });

  it('counts busy, queued, idle, and failed agents and shows a heart when the pet is poked', () => {
    const sim = new OfficeSimulation();
    sim.syncTasks(
      [
        officeTask({key: 'busy', taskId: '1', status: 'running', role: 'builder'}),
        officeTask({key: 'queued', taskId: '2', status: 'pending', role: 'planner'}),
        officeTask({key: 'idle', taskId: '3', status: 'completed', role: 'scout'}),
        officeTask({key: 'failed', taskId: '4', status: 'failed', role: 'reviewer'}),
      ],
      {resetAnimations: true},
    );

    const summary = sim.getSummary();
    assert.equal(summary.busy, 1);
    assert.equal(summary.queued, 1);
    assert.equal(summary.idle, 3);
    assert.equal(summary.failed, 1);
    assert.equal(summary.total, 6);

    sim.pokePet();
    assert.equal(sim.pet.bubble?.kind, 'heart');
    assert.equal(sim.pet.bubble?.text, '♥');
  });

  it('uses one serial focus seat for a chain and a parallel bench for a fork', () => {
    const serial = new OfficeSimulation();
    serial.syncTasks(
      [
        officeTask({key: 'a', taskId: 'A', status: 'running', role: 'planner'}),
        officeTask({key: 'b', taskId: 'B', status: 'pending', role: 'builder', dependsOn: ['A']}),
        officeTask({key: 'c', taskId: 'C', status: 'failed', role: 'qa', dependsOn: ['B']}),
      ],
      {resetAnimations: true},
    );
    assert.equal(serial.map.layoutMode, 'serial');
    assert.equal(serial.map.seats.length, 6);
    assert.equal(serial.map.seats.filter((seat) => seat.rolePreference.length === 1).length, 6);
    assert.ok(serial.map.leftLoungeSpots.length > 0);
    assert.ok(serial.map.rightLoungeSpots.length > 0);

    const parallel = new OfficeSimulation();
    parallel.syncTasks(
      [
        officeTask({key: 'root', taskId: 'A', status: 'completed', role: 'planner'}),
        officeTask({key: 'left', taskId: 'B', status: 'running', role: 'builder', dependsOn: ['A'], resourceLocks: ['browser']}),
        officeTask({key: 'right', taskId: 'C', status: 'running', role: 'qa', dependsOn: ['A'], resourceLocks: ['browser']}),
      ],
      {resetAnimations: true},
    );
    assert.equal(parallel.map.layoutMode, 'parallel');
    assert.ok(parallel.map.seats.length >= 6);
    assert.ok(parallel.map.furniture.some((item) => item.asset === 'CUSHIONED_BENCH'));
    assert.ok(parallel.map.leftLoungeSpots.length > 0);
    assert.ok(parallel.map.rightLoungeSpots.length > 0);
  });

  it('shifts both wings with the lounges and keeps an in-progress handoff', () => {
    const sim = new OfficeSimulation();
    const giver = officeTask({key: 'a', taskId: 'A', status: 'running', role: 'planner'});
    const receiver = officeTask({
      key: 'b',
      taskId: 'B',
      status: 'pending',
      role: 'builder',
      dependsOn: ['A'],
    });
    sim.syncTasks([giver, receiver], {resetAnimations: false});
    sim.syncTasks(
      [
        {...giver, status: 'completed'},
        {...receiver, status: 'running'},
      ],
      {resetAnimations: false},
    );

    const agentA = sim.agents.get('a');
    const agentB = sim.agents.get('b');
    assert.ok(agentA);
    assert.ok(agentB);
    const focusBefore = sim.map.centerFocusCol;
    const seatsBefore = sim.map.seats.map((seat) => ({
      id: seat.id,
      col: seat.chairCoord.col,
      row: seat.chairCoord.row,
    }));
    const pathBefore = agentA.path.map((step) => ({col: step.col, row: step.row}));
    const queueBefore = sim.animQueue.map((event) => event.kind);
    const actionBefore = agentA.action;
    const xBefore = agentA.x;
    const carryingBefore = agentA.carryingPaper;
    const targetCols = sim.map.cols + 30;
    sim.setTargetCols(targetCols);
    const delta = sim.map.centerFocusCol - focusBefore;

    assert.equal(sim.map.cols, Math.max(sim.map.minRequiredCols, targetCols));
    assert.ok(delta > 0);
    assert.deepEqual(
      sim.map.seats.map((seat) => ({id: seat.id, col: seat.chairCoord.col, row: seat.chairCoord.row})),
      seatsBefore.map((seat) => ({...seat, col: seat.col + delta})),
    );
    assert.deepEqual(
      agentA.path.map((step) => ({col: step.col, row: step.row})),
      pathBefore.map((step) => ({col: step.col + delta, row: step.row})),
    );
    assert.equal(agentA.action, actionBefore);
    assert.equal(agentA.x, xBefore + delta * TILE_SIZE);
    assert.equal(agentA.carryingPaper, carryingBefore);
    assert.deepEqual(sim.animQueue.map((event) => event.kind), queueBefore);

    let settled = false;
    for (let step = 0; step < 400; step++) {
      sim.tick(0.1);
      const seat = sim.map.seats.find((item) => item.id === agentB.seatId);
      const giverResting =
        agentA.action === 'rest' &&
        agentA.carryingPaper === false &&
        sim.map.loungeSpots.some((spot) => spot.col === agentA.tileCol && spot.row === agentA.tileRow);
      const receiverWorking =
        seat !== undefined &&
        agentB.path.length === 0 &&
        agentB.tileCol === seat.chairCoord.col &&
        agentB.tileRow === seat.chairCoord.row &&
        (agentB.action === 'type' || agentB.action === 'read' || agentB.action === 'idle');
      if (giverResting && receiverWorking) {
        settled = true;
        break;
      }
    }
    assert.equal(settled, true);
  });

  it('moves a lounge agent who fell outside the shrunk map onto the nearest spot', () => {
    const sim = new OfficeSimulation();
    sim.setTargetCols(140);
    const tasks = [officeTask({key: 'run', taskId: 'R', status: 'running', role: 'builder'})];
    for (let i = 0; i < 6; i++) {
      tasks.push(officeTask({key: `done-${i}`, taskId: `D${i}`, status: 'completed', role: 'scout'}));
    }
    sim.syncTasks(tasks, {resetAnimations: true});
    const parked = sim.agents.get('done-0');
    const runner = sim.agents.get('run');
    assert.ok(parked);
    assert.ok(runner);
    let farCol = sim.map.cols - 1;
    const farRow = 4;
    while (farCol > sim.map.zones.lounge.minCol && !isWalkable(sim.map, farCol, farRow)) farCol -= 1;
    assert.ok(farCol > sim.map.minRequiredCols);
    parked.tileCol = farCol;
    parked.tileRow = farRow;
    parked.x = (farCol + 0.5) * 16;
    parked.y = (farRow + 1) * 16;
    parked.path = [];
    parked.seatId = null;
    parked.scriptLock = 'none';
    const runnerSeat = runner.seatId;

    sim.setTargetCols(1);

    assert.ok(parked.tileCol < sim.map.cols);
    assert.equal(isWalkable(sim.map, parked.tileCol, parked.tileRow), true);
    assert.ok(sim.map.loungeSpots.some((spot) => spot.col === parked.tileCol && spot.row === parked.tileRow));
    assert.equal(runner.seatId, runnerSeat);
    const seat = sim.map.seats.find((item) => item.id === runnerSeat);
    assert.ok(seat);
    assert.equal(runner.tileCol, seat.chairCoord.col);
    assert.equal(runner.tileRow, seat.chairCoord.row);
  });

  it('reports motion for work, walks, effects, and scripts, and stays quiet while idle staff stand by at desks', () => {
    const sim = new OfficeSimulation();
    // Idle desk standby (pretend_work) + at most 1 quiet lounge resident lets renderer drop to 5fps.
    assert.equal(sim.hasActiveMotion(), false);

    sim.syncTasks([officeTask({key: 'done', taskId: 'A', status: 'completed', role: 'scout'})], {
      resetAnimations: true,
    });
    assert.equal(sim.hasActiveMotion(), false);

    sim.pet.state = 'walk';
    sim.pet.path = [{col: sim.pet.tileCol, row: sim.pet.tileRow}];
    assert.equal(sim.hasActiveMotion(), false);

    const standby = sim.agents.get('done');
    assert.ok(standby);
    standby.path = [{col: standby.tileCol, row: Math.min(sim.map.rows - 1, standby.tileRow + 1)}];
    assert.equal(sim.hasActiveMotion(), true);
    standby.path = [];

    standby.isSelected = true;
    assert.equal(sim.hasActiveMotion(), true);
    standby.isSelected = false;

    sim.pokePet();
    assert.equal(sim.hasActiveMotion(), true);
    sim.pet.bubble = null;
    assert.equal(sim.hasActiveMotion(), false);

    sim.effects.push({
      id: 'fx-test',
      kind: 'matrix_spawn',
      x: 0,
      y: 0,
      elapsed: 0,
      duration: 1,
    });
    assert.equal(sim.hasActiveMotion(), true);
    sim.effects = [];

    standby.scriptLock = 'handoff';
    standby.action = 'handoff_give';
    assert.equal(sim.hasActiveMotion(), true);

    sim.syncTasks([officeTask({key: 'busy', taskId: 'B', status: 'running', role: 'builder'})], {
      resetAnimations: true,
    });
    assert.equal(sim.hasActiveMotion(), true);

    const waiting = new OfficeSimulation();
    waiting.syncTasks(
      [
        officeTask({key: 'q1', taskId: 'Q1', status: 'pending', role: 'qa', resourceLocks: ['browser']}),
        officeTask({key: 'q2', taskId: 'Q2', status: 'pending', role: 'qa', resourceLocks: ['browser']}),
      ],
      {resetAnimations: true},
    );
    assert.equal(waiting.agents.get('q1')?.action, 'wait_lock');
    assert.equal(waiting.hasActiveMotion(), true);
  });

  it('seats idle residents at their dedicated desks on warm start with at most one in the lounge', () => {
    const sim = new OfficeSimulation();
    sim.syncTasks([], {resetAnimations: true});
    assert.equal(sim.agents.size, OFFICE_ROLES.length);
    assert.equal(sim.animQueue.some((ev) => ev.kind === 'social_pair'), false);
    assert.equal(sim.hasActiveMotion(), false);

    let seatedCount = 0;
    let loungeCount = 0;
    for (const role of OFFICE_ROLES) {
      const agent = resident(sim, role);
      assert.ok(agent);
      assert.equal(agent.key, `resident:${role}`);
      assert.equal(agent.isResident, true);
      assert.equal(agent.variantIndex, 0);
      assert.equal(agent.source, 'idle');
      assert.equal(agent.path.length, 0);
      assert.ok(agent.ambientActivity);
      if (agent.seatId !== null) {
        seatedCount += 1;
        assert.equal(agent.seatId, role);
        assert.equal(agent.action, 'pretend_work');
        assert.equal(agent.ambientActivity, '正在工位待命');
        assert.equal(agent.bubble, null);
        const seat = sim.map.seats.find((item) => item.id === role);
        assert.ok(seat);
        assert.equal(agent.tileCol, seat.chairCoord.col);
        assert.equal(agent.tileRow, seat.chairCoord.row);
        assert.ok(agent.idleDecisionTimer >= 20 && agent.idleDecisionTimer <= 60);
      } else {
        loungeCount += 1;
        assert.notEqual(agent.loungeSpotIndex, null);
        assert.ok(agent.idleDecisionTimer >= 10 && agent.idleDecisionTimer <= 20);
      }
    }
    assert.ok(seatedCount >= 5, `expected at least 5/6 idle residents at desks, got ${seatedCount}`);
    assert.ok(loungeCount <= 1, `expected at most 1 idle resident in lounge, got ${loungeCount}`);
  });

  it('seats the resident builder and puts concurrent clones on overflow desks', () => {
    const sim = new OfficeSimulation();
    const tasks = [0, 1, 2, 3].map((index) =>
      officeTask({key: `build-${index}`, taskId: `B${index}`, status: 'running', role: 'builder'}),
    );
    sim.syncTasks(tasks, {resetAnimations: true});

    const builders = Array.from(sim.agents.values())
      .filter((agent) => agent.role === 'builder')
      .sort((a, b) => a.variantIndex - b.variantIndex);
    assert.deepEqual(builders.map((agent) => agent.variantIndex), [0, 1, 2, 3]);
    assert.equal(builders[0].isResident, true);
    assert.equal(builders[0].key, 'build-0');
    assert.equal(builders[0].seatId, 'builder');
    assert.equal(builders[0].source, 'dispatcher');
    for (const clone of builders.slice(1)) {
      assert.equal(clone.isResident, false);
      assert.ok(clone.seatId?.startsWith('overflow-'));
    }

    sim.syncTasks([], {resetAnimations: false});
    assert.equal(sim.agents.size, OFFICE_ROLES.length);
    assert.equal(Array.from(sim.agents.values()).some((agent) => !agent.isResident), false);
    for (const role of OFFICE_ROLES) {
      const agent = resident(sim, role);
      assert.ok(agent);
      assert.equal(agent.variantIndex, 0);
      assert.equal(agent.source, 'idle');
    }
  });

  it('claims external sessions by priority, keyword, and sticky role', () => {
    const sim = new OfficeSimulation();
    sim.syncTasks([], {resetAnimations: true});
    sim.syncExternalSessions(
      [
        externalSession({
          session_id: 'cross',
          activity_state: 'active',
          age_seconds: 1,
          project_path: '/other/app',
          client: 'cursor',
          title: 'cross project',
        }),
        externalSession({
          session_id: 'recent-current',
          activity_state: 'recent',
          age_seconds: 1,
          project_path: '/work/app',
          client: 'cursor',
          title: 'recent current',
        }),
        externalSession({
          session_id: 'best',
          activity_state: 'active',
          age_seconds: 80,
          project_path: '/work/app',
          client: 'codebuddy_cn',
          title: 'current project',
          latest_kind: 'tool',
          latest_title: 'write_file',
        }),
      ],
      {scope: 'global', origin: 'cursor', currentProjectPaths: ['/work/app']},
    );

    const planner = resident(sim, 'planner');
    assert.ok(planner);
    assert.equal(planner.source, 'external');
    assert.equal(planner.externalSession?.session_id, 'best');
    assert.equal(planner.seatId, 'planner');
    assert.equal(planner.bubble?.kind, 'tool');
    const plannerSeat = sim.map.seats.find((seat) => seat.id === 'planner');
    assert.ok(plannerSeat);
    assert.equal(planner.tileCol, plannerSeat.chairCoord.col);
    assert.equal(planner.tileRow, plannerSeat.chairCoord.row);

    sim.syncExternalSessions(
      [
        externalSession({
          session_id: 'recent-only',
          activity_state: 'recent',
          age_seconds: 400,
          title: 'just chatted',
          latest_kind: 'message',
          latest_title: 'done',
        }),
      ],
      {scope: 'global'},
    );
    const recentPlanner = resident(sim, 'planner');
    assert.ok(recentPlanner);
    assert.equal(recentPlanner.source, 'external');
    assert.equal(recentPlanner.externalSession?.session_id, 'recent-only');
    assert.equal(recentPlanner.seatId, 'planner');
    assert.equal(recentPlanner.action, 'pretend_work');
    assert.equal(recentPlanner.ambientActivity, '正在工位待命');
    assert.equal(recentPlanner.bubble, null);
    assert.equal(recentPlanner.tileCol, plannerSeat.chairCoord.col);
    assert.equal(recentPlanner.tileRow, plannerSeat.chairCoord.row);

    sim.syncTasks([officeTask({key: 'plan', taskId: 'P', status: 'running', role: 'planner'})], {
      resetAnimations: true,
    });
    sim.syncExternalSessions(
      [
        externalSession({session_id: 'qa-1', age_seconds: 40, title: 'run the browser qa tests', latest_title: 'browser'}),
        externalSession({session_id: 'rev-1', age_seconds: 30, title: 'review the diff', latest_title: 'diff'}),
        externalSession({session_id: 'chief-1', age_seconds: 20, title: 'debug this fix', latest_title: 'fix'}),
        externalSession({session_id: 'scout-1', age_seconds: 10, title: 'search and explore the repo', latest_title: 'search'}),
        externalSession({session_id: 'plain', age_seconds: 5, title: 'hello there', latest_kind: 'message', latest_title: 'hello'}),
      ],
      {scope: 'global', origin: 'cursor'},
    );
    assert.equal(sim.agents.get('plan')?.source, 'dispatcher');
    assert.equal(sim.agents.get('plan')?.externalSession, null);
    assert.equal(resident(sim, 'qa')?.externalSession?.session_id, 'qa-1');
    assert.equal(resident(sim, 'reviewer')?.externalSession?.session_id, 'rev-1');
    assert.equal(resident(sim, 'chief')?.externalSession?.session_id, 'chief-1');
    assert.equal(resident(sim, 'scout')?.externalSession?.session_id, 'scout-1');
    assert.equal(resident(sim, 'builder')?.externalSession?.session_id, 'plain');

    sim.syncExternalSessions(
      [
        externalSession({session_id: 'qa-1', age_seconds: 40, title: 'run the browser qa tests'}),
        externalSession({session_id: 'chief-1', age_seconds: 90, title: 'debug this fix'}),
        externalSession({session_id: 'newer-fix', age_seconds: 1, title: 'debug another fix', latest_title: 'fix'}),
      ],
      {scope: 'global'},
    );
    assert.equal(resident(sim, 'chief')?.externalSession?.session_id, 'chief-1');
    assert.notEqual(resident(sim, 'chief')?.externalSession?.session_id, 'newer-fix');

    sim.syncTasks(
      [officeTask({key: 'broke', taskId: 'F', status: 'failed', role: 'builder'})],
      {resetAnimations: true},
    );
    sim.syncExternalSessions(
      [externalSession({session_id: 'steal', title: 'fix the builder', latest_title: 'fix'})],
      {scope: 'global'},
    );
    assert.equal(sim.agents.get('broke')?.source, 'dispatcher');
    assert.equal(sim.agents.get('broke')?.externalSession, null);
    assert.equal(sim.agents.get('broke')?.action, 'error');

    sim.syncExternalSessions([]);
    for (const agent of sim.agents.values()) {
      if (!agent.isResident) continue;
      assert.equal(agent.source === 'external', false);
      assert.equal(agent.externalSession, null);
    }
    assert.equal(sim.agents.get('broke')?.source, 'dispatcher');
  });

  it('filters run-scoped sessions by project path and keeps an empty-path origin session for the planner', () => {
    const sim = new OfficeSimulation();
    sim.syncTasks([], {resetAnimations: true});
    sim.syncExternalSessions(
      [
        externalSession({session_id: 'mine', project_path: '/work/app/pkg', age_seconds: 12, title: 'in project'}),
        externalSession({session_id: 'other', project_path: '/elsewhere', age_seconds: 1, title: 'nope'}),
        externalSession({
          session_id: 'host',
          project_path: '',
          client: 'cursor_ide',
          age_seconds: 4,
          activity_state: 'active',
          title: 'current host chat',
        }),
      ],
      {scope: 'run', origin: 'cursor', currentProjectPaths: ['/work/app']},
    );
    const bound = Array.from(sim.agents.values())
      .map((agent) => agent.externalSession?.session_id)
      .filter((id): id is string => Boolean(id));
    assert.equal(bound.includes('other'), false);
    assert.equal(resident(sim, 'planner')?.externalSession?.session_id, 'mine');
    assert.equal(bound.includes('host'), false);

    sim.syncExternalSessions(
      [
        externalSession({
          session_id: 'host',
          project_path: '',
          client: 'cursor_ide',
          age_seconds: 4,
          activity_state: 'active',
          title: 'current host chat',
        }),
      ],
      {scope: 'run', origin: 'cursor', currentProjectPaths: ['/work/app']},
    );
    assert.equal(resident(sim, 'planner')?.externalSession?.session_id, 'host');
    assert.equal(resident(sim, 'planner')?.seatId, 'planner');
    assert.equal(resident(sim, 'builder')?.externalSession ?? null, null);
  });

  it('caps away idle agents, auto-returns to desks, keeps deskside chat partner seated, and interrupts social cleanly', () => {
    const sim = new OfficeSimulation(6, 2026);
    const baseTasks = [
      officeTask({key: 't1', taskId: 'T1', status: 'completed', role: 'planner'}),
      officeTask({key: 't2', taskId: 'T2', status: 'completed', role: 'builder', dependsOn: ['T1']}),
      officeTask({key: 't3', taskId: 'T3', status: 'completed', role: 'qa', dependsOn: ['T2']}),
    ];
    sim.syncTasks(baseTasks, {resetAnimations: true});

    // Warm start: at least 5/6 at desks, at most 1 in lounge, no immediate social, quiet motion.
    const initialLounge = Array.from(sim.agents.values()).filter((a) => a.seatId === null);
    const initialSeated = Array.from(sim.agents.values()).filter((a) => a.seatId !== null);
    assert.ok(initialSeated.length >= 5);
    assert.ok(initialLounge.length <= 1);
    assert.equal(sim.animQueue.length, 0);
    assert.equal(sim.hasActiveMotion(), false);

    const initialLoungeKey = initialLounge[0]?.key ?? null;
    let initialLoungeReturnedToDesk = false;
    let sawDesksideSocial = false;
    let desksideBKey: string | null = null;
    let desksideBRecovered = false;
    let activeDesksideId: string | null = null;

    // Simulate 120s (1200 x 0.1s) verifying invariants on every tick.
    for (let step = 0; step < 1200; step++) {
      sim.tick(0.1);

      const awayCount = Array.from(sim.agents.values()).filter((a) => {
        if (a.action === 'wait_lock') return false;
        if (a.seatId === null) return true;
        if (a.path.length > 0) return true;
        const seat = sim.map.seats.find((s) => s.id === a.seatId);
        return !seat || a.tileCol !== seat.chairCoord.col || a.tileRow !== seat.chairCoord.row;
      }).length;
      assert.ok(awayCount <= 2, `awayCount exceeded cap at step ${step}: ${awayCount}`);

      const socials = sim.animQueue.filter(
        (ev): ev is Extract<(typeof sim.animQueue)[number], {kind: 'social_pair'}> => ev.kind === 'social_pair',
      );
      assert.ok(socials.length <= 1, `expected at most 1 active social_pair, got ${socials.length}`);

      if (initialLoungeKey) {
        const returned = sim.agents.get(initialLoungeKey);
        if (returned && returned.seatId !== null && returned.path.length === 0 && returned.action === 'pretend_work') {
          initialLoungeReturnedToDesk = true;
        }
      }

      if (socials.length === 1 && socials[0].keepBSeated) {
        const ev = socials[0];
        const b = sim.agents.get(ev.bKey);
        assert.ok(b);
        assert.ok(b.seatId !== null, 'deskside chat partner B must keep seatId');
        const seatB = sim.map.seats.find((s) => s.id === b.seatId);
        assert.ok(seatB);
        assert.equal(b.tileCol, seatB.chairCoord.col);
        assert.equal(b.tileRow, seatB.chairCoord.row);
        sawDesksideSocial = true;
        activeDesksideId = ev.id;
        desksideBKey = ev.bKey;
      } else if (activeDesksideId !== null && desksideBKey !== null) {
        const b = sim.agents.get(desksideBKey);
        const seatB = b?.seatId ? sim.map.seats.find((s) => s.id === b.seatId) : null;
        if (b && seatB && b.action === 'pretend_work' && b.facing === seatB.facing) {
          desksideBRecovered = true;
        }
        activeDesksideId = null;
      }
    }

    assert.equal(initialLoungeReturnedToDesk, true, 'initial lounge resident should return to their desk');

    // Keep ticking until an active social_pair occurs, then interrupt it by switching one participant to running.
    let activeSocial = sim.animQueue.find(
      (ev): ev is Extract<(typeof sim.animQueue)[number], {kind: 'social_pair'}> => ev.kind === 'social_pair',
    );
    for (let step = 0; step < 2400 && (!activeSocial || !sawDesksideSocial); step++) {
      sim.tick(0.1);
      const awayCount = Array.from(sim.agents.values()).filter((a) => {
        if (a.action === 'wait_lock') return false;
        if (a.seatId === null) return true;
        if (a.path.length > 0) return true;
        const seat = sim.map.seats.find((s) => s.id === a.seatId);
        return !seat || a.tileCol !== seat.chairCoord.col || a.tileRow !== seat.chairCoord.row;
      }).length;
      assert.ok(awayCount <= 2, `awayCount exceeded cap: ${awayCount}`);

      const socials = sim.animQueue.filter(
        (ev): ev is Extract<(typeof sim.animQueue)[number], {kind: 'social_pair'}> => ev.kind === 'social_pair',
      );
      assert.ok(socials.length <= 1);
      if (socials.length === 1 && socials[0].keepBSeated) {
        const b = sim.agents.get(socials[0].bKey);
        assert.ok(b?.seatId !== null);
        sawDesksideSocial = true;
        desksideBKey = socials[0].bKey;
        activeDesksideId = socials[0].id;
      } else if (activeDesksideId !== null && desksideBKey !== null) {
        const b = sim.agents.get(desksideBKey);
        const seatB = b?.seatId ? sim.map.seats.find((s) => s.id === b.seatId) : null;
        if (b && seatB && b.action === 'pretend_work' && b.facing === seatB.facing) {
          desksideBRecovered = true;
        }
        activeDesksideId = null;
      }
      activeSocial = socials[0];
    }

    assert.equal(sawDesksideSocial, true, 'expected at least one deskside chat keeping partner B seated');
    if (activeDesksideId === null && desksideBKey !== null) {
      assert.equal(desksideBRecovered, true, 'seated partner B should resume seat facing and pretend_work after chat');
    }
    assert.ok(activeSocial, 'expected an active social_pair to test interruption');
    const targetKey = sim.agents.get(activeSocial.aKey)?.taskId ? activeSocial.aKey : activeSocial.bKey;
    const otherKey = targetKey === activeSocial.aKey ? activeSocial.bKey : activeSocial.aKey;
    const targetAgent = sim.agents.get(targetKey);
    const otherWasSeated = sim.agents.get(otherKey)?.seatId ?? null;
    assert.ok(targetAgent);

    const nextTasks = [
      officeTask({key: 't1', taskId: 'T1', status: targetKey === 't1' ? 'running' : 'completed', role: 'planner'}),
      officeTask({key: 't2', taskId: 'T2', status: targetKey === 't2' ? 'running' : 'completed', role: 'builder', dependsOn: ['T1']}),
      officeTask({key: 't3', taskId: 'T3', status: targetKey === 't3' ? 'running' : 'completed', role: 'qa', dependsOn: ['T2']}),
    ];
    let runningKey = targetKey;
    if (!targetAgent.taskId) {
      runningKey = 'interrupt-run';
      nextTasks.push(officeTask({key: runningKey, taskId: 'T4', status: 'running', role: targetAgent.role}));
    }
    sim.syncTasks(nextTasks, {resetAnimations: false});
    assert.equal(sim.agents.get(runningKey)?.socialPartnerKey, null);
    assert.equal(sim.agents.get(otherKey)?.socialPartnerKey, null);
    assert.equal(sim.agents.get(otherKey)?.bubble?.text, '👋');
    if (otherWasSeated !== null) {
      assert.equal(sim.agents.get(otherKey)?.seatId, otherWasSeated);
      assert.equal(sim.agents.get(otherKey)?.action, 'pretend_work');
    }
  });

  it('supports dragging agents to zones (seat, lounge, pet, whiteboard, colleague, floor) and returns running agents to their desk', () => {
    const sim = new OfficeSimulation();
    sim.syncTasks(
      [
        officeTask({key: 'run-1', taskId: 'R1', status: 'running', role: 'builder'}),
        officeTask({key: 'idle-1', taskId: 'I1', status: 'completed', role: 'scout'}),
        officeTask({key: 'idle-2', taskId: 'I2', status: 'completed', role: 'qa'}),
      ],
      {resetAnimations: true},
    );
    // Move idle agents off desks so target seats and drop zones are unobstructed.
    sim.animQueue = [];
    let spotIdx = 0;
    for (const a of sim.agents.values()) {
      if (a.key !== 'run-1') {
        a.scriptLock = 'none';
        a.socialPartnerKey = null;
        a.path = [];
        a.seatId = null;
        a.action = 'idle';
        const spot = sim.map.loungeSpots[spotIdx % sim.map.loungeSpots.length];
        spotIdx += 1;
        a.loungeSpotIndex = spotIdx - 1 < sim.map.loungeSpots.length ? spotIdx - 1 : 0;
        a.tileCol = spot.col;
        a.tileRow = spot.row;
        a.x = (spot.col + 0.5) * TILE_SIZE;
        a.y = (spot.row + 1) * TILE_SIZE;
      }
    }

    // 1. Drag idle-1 to a free seat -> pretend_work
    const freeSeat = sim.map.seats.find((s) => s.id === 'reviewer');
    assert.ok(freeSeat);
    const seatWx = (freeSeat.chairCoord.col + 0.5) * TILE_SIZE;
    const seatWy = (freeSeat.chairCoord.row + 0.5) * TILE_SIZE;
    assert.equal(sim.startDragAgent('idle-1', seatWx, seatWy), true);
    assert.equal(sim.agents.get('idle-1')?.action, 'dragged');
    const seatDrop = sim.dropDragAgent(seatWx, seatWy);
    assert.equal(seatDrop?.kind, 'seat');
    assert.equal(sim.agents.get('idle-1')?.action, 'pretend_work');
    assert.equal(sim.agents.get('idle-1')?.seatId, freeSeat.id);

    // 2. Drag idle-1 onto an unoccupied lounge spot -> lounge activity
    const clearLoungeSpot =
      sim.map.loungeSpots.find((spot) => {
        const sx = (spot.col + 0.5) * TILE_SIZE;
        const sy = (spot.row + 0.5) * TILE_SIZE;
        const nearAgent = Array.from(sim.agents.values()).some(
          (a) => a.key !== 'idle-1' && Math.hypot(sx - a.x, sy - (a.y - 8)) <= 24,
        );
        const nearPet = sim.pets.some((p) => Math.hypot(sx - p.x, sy - (p.y - 6)) <= 26);
        return !nearAgent && !nearPet;
      }) ?? sim.map.loungeSpots[0];
    assert.ok(clearLoungeSpot);
    const cWx = (clearLoungeSpot.col + 0.5) * TILE_SIZE;
    const cWy = (clearLoungeSpot.row + 0.5) * TILE_SIZE;
    sim.startDragAgent('idle-1', cWx, cWy);
    const loungeDrop = sim.dropDragAgent(cWx, cWy);
    assert.equal(loungeDrop?.kind, 'lounge');
    assert.equal(sim.agents.get('idle-1')?.seatId, null);

    // 3. Drag idle-1 onto pet -> heart reaction
    const pet = sim.pets[0];
    sim.startDragAgent('idle-1', pet.x, pet.y - 6);
    const petDrop = sim.dropDragAgent(pet.x, pet.y - 6);
    assert.equal(petDrop?.kind, 'pet');
    assert.equal(pet.bubble?.kind, 'heart');

    // 4. Drag idle-1 onto whiteboard -> thinking at whiteboard
    const wb = sim.map.furniture.find((item) => item.asset === 'WHITEBOARD');
    assert.ok(wb);
    const wbWx = (wb.col + wb.w / 2) * TILE_SIZE;
    const wbWy = (wb.row + wb.h) * TILE_SIZE;
    sim.startDragAgent('idle-1', wbWx, wbWy);
    const wbDrop = sim.dropDragAgent(wbWx, wbWy);
    assert.equal(wbDrop?.kind, 'whiteboard');
    assert.equal(sim.agents.get('idle-1')?.ambientActivity, '正在白板前思考');

    // 5. Drag idle-1 onto open walkable floor -> floor fallback
    const floorCoord = {col: sim.map.zones.dev.minCol + 4, row: 4};
    const fWx = (floorCoord.col + 0.5) * TILE_SIZE;
    const fWy = (floorCoord.row + 0.5) * TILE_SIZE;
    sim.startDragAgent('idle-1', fWx, fWy);
    const floorDrop = sim.dropDragAgent(fWx, fWy);
    assert.equal(floorDrop?.kind, 'floor');
    assert.equal(sim.agents.get('idle-1')?.idleDecisionTimer, 1.0);

    // 6. Drag idle-1 onto idle-2 -> immediate social_pair
    const partner = sim.agents.get('idle-2')!;
    sim.startDragAgent('idle-1', partner.x, partner.y - 8);
    const socialDrop = sim.dropDragAgent(partner.x, partner.y - 8);
    assert.equal(socialDrop?.kind, 'agent');
    assert.equal(sim.agents.get('idle-1')?.socialPartnerKey, 'idle-2');

    // 7. Drag running agent -> returns to desk after drop
    const runner = sim.agents.get('run-1')!;
    const origSeatId = runner.seatId;
    assert.ok(origSeatId);
    sim.startDragAgent('run-1', runner.x + 32, runner.y);
    assert.equal(runner.action, 'dragged');
    sim.dropDragAgent(runner.x + 32, runner.y);
    assert.equal(runner.seatId, origSeatId);
    assert.equal(runner.dragOffsetY, 0);
  });

  it('drops agents in front of the specific whiteboard targeted on multi-whiteboard wide maps without drifting to another whiteboard', () => {
    const sim = new OfficeSimulation();
    sim.setTargetCols(46);
    sim.syncTasks(
      [officeTask({key: 'idle-wb', taskId: 'WB1', status: 'completed', role: 'scout'})],
      {resetAnimations: true},
    );
    const whiteboards = sim.map.furniture.filter((item) => item.asset === 'WHITEBOARD');
    assert.ok(whiteboards.length >= 2, 'wide map should contain both meeting and planner whiteboards');

    for (const wb of whiteboards) {
      const wbWx = (wb.col + wb.w / 2) * TILE_SIZE;
      const wbWy = (wb.row + wb.h) * TILE_SIZE;
      sim.startDragAgent('idle-wb', wbWx, wbWy);
      const drop = sim.dropDragAgent(wbWx, wbWy);
      assert.equal(drop?.kind, 'whiteboard');
      const agent = sim.agents.get('idle-wb')!;
      assert.ok(
        agent.tileCol >= wb.col && agent.tileCol < wb.col + wb.w,
        `dropping on ${wb.id} (cols ${wb.col}..${wb.col + wb.w - 1}) must land inside its column span, got col ${agent.tileCol}`,
      );
      assert.ok(agent.tileRow >= wb.row + wb.h, `agent must stand in front of ${wb.id}`);
      assert.equal(isWalkable(sim.map, agent.tileCol, agent.tileRow), true);
      assert.equal(agent.facing, 'up');
    }
  });

  it('maps container width to S / M / L heights with ±24px hysteresis', () => {
    assert.equal(autoHeightForWidth(500), 160);
    assert.equal(autoHeightForWidth(800), 288);
    assert.equal(autoHeightForWidth(1280), 420);
    // Hysteresis around 640px boundary
    assert.equal(autoHeightForWidth(650, 160), 160);
    assert.equal(autoHeightForWidth(664, 160), 288);
    assert.equal(autoHeightForWidth(630, 288), 288);
    assert.equal(autoHeightForWidth(615, 288), 160);
    // Hysteresis around 1120px boundary
    assert.equal(autoHeightForWidth(1130, 288), 288);
    assert.equal(autoHeightForWidth(1144, 288), 420);
    assert.equal(autoHeightForWidth(1110, 420), 420);
    assert.equal(autoHeightForWidth(1095, 420), 288);
  });

  it('defaults to S (160) and yields distinct 1x / 2x / 3x zoom levels across S / M / L presets', () => {
    assert.equal(DEFAULT_OFFICE_HEIGHT, 160);
    assert.deepEqual(
      OFFICE_HEIGHT_PRESETS.map((p) => ({id: p.id, height: p.height})),
      [
        {id: 'S', height: 160},
        {id: 'M', height: 288},
        {id: 'L', height: 420},
      ],
    );
    const chromeHeight = 32;
    const worldHeight = BASE_ROWS * TILE_SIZE;
    const zooms = OFFICE_HEIGHT_PRESETS.map((p) =>
      Math.max(1, Math.min(3, Math.floor((p.height - chromeHeight) / worldHeight))),
    );
    assert.deepEqual(zooms, [1, 2, 3]);

    // Medium viewport (600px) still allows full 420px L preset; short viewport reserves 120px below
    assert.equal(maxOfficeDrawerHeight(600), 420);
    assert.equal(maxOfficeDrawerHeight(540), 420);
    assert.equal(maxOfficeDrawerHeight(400), 280);
    assert.equal(maxOfficeDrawerHeight(900), Math.floor(900 * 0.65));
  });

  it('parses CSS backdrop colors and computes edge feathering only on visible studio borders', () => {
    assert.deepEqual(parseCssColorToRgb('#181818'), {r: 24, g: 24, b: 24});
    assert.deepEqual(parseCssColorToRgb('#fff'), {r: 255, g: 255, b: 255});
    assert.deepEqual(parseCssColorToRgb('rgb(244, 241, 234)'), {r: 244, g: 241, b: 234});
    assert.deepEqual(parseCssColorToRgb('rgba(30, 30, 30, 0.9)'), {r: 30, g: 30, b: 30});
    assert.equal(parseCssColorToRgb('transparent'), null);
    assert.equal(parseCssColorToRgb('rgba(0, 0, 0, 0)'), null);
    assert.equal(parseCssColorToRgb('#00000000'), null);

    assert.equal(resolveStageBackdropColor(null, 'dark').css, '#181818');
    assert.equal(resolveStageBackdropColor(null, 'light').css, '#f4f1ea');

    const map = buildOfficeMap({mode: 'serial', requiredSeats: 6});
    // Centered in wide viewport -> both left and right edges feathered, exact vertical fit -> no top/bottom feather
    const centeredTf = getOfficeTransform(1000, 128, map, 1, 0);
    const centered = computeEdgeFeatherParams(1000, 128, centeredTf);
    assert.ok(centered.left && centered.left.outW >= 24 && centered.left.outW <= 96);
    assert.ok(centered.right && centered.right.outW >= 24 && centered.right.outW <= 96);
    assert.equal(centered.top, null);
    assert.equal(centered.bottom, null);

    // Full-width viewport with only sub-half-tile rounding slack -> no left/right edge feather
    const fittedTf = getOfficeTransform(map.cols * TILE_SIZE + 6, 128, map, 1, 0);
    const fitted = computeEdgeFeatherParams(map.cols * TILE_SIZE + 6, 128, fittedTf);
    assert.equal(fitted.left, null);
    assert.equal(fitted.right, null);

    // S (1x) fills viewport width without the legacy 44-col cap
    assert.equal(targetColsForWidth(1680, 1), 105);
    assert.equal(targetColsForWidth(1680, 2), 52);
    assert.equal(targetColsForWidth(1680, 3), 35);

    // Horizontally overflowing at 3x zoom -> neither left nor right feathered, vertical margin feathered
    const overflowTf = getOfficeTransform(600, 410, map, 3, -100);
    const overflow = computeEdgeFeatherParams(600, 410, overflowTf);
    assert.equal(overflow.left, null);
    assert.equal(overflow.right, null);
    assert.ok(overflow.top && overflow.top.featherH >= 10 && overflow.top.featherH <= 18);
    assert.ok(overflow.bottom && overflow.bottom.featherH >= 10 && overflow.bottom.featherH <= 18);
  });

  it('patrols gitcat and claudio separately and keeps both pets on the shrunk map', () => {
    const sim = new OfficeSimulation();
    sim.syncTasks([], {resetAnimations: true});
    assert.equal(sim.pets.length, 2);
    assert.equal(sim.pet, sim.pets[0]);
    assert.equal(sim.pets[0].id, 'gitcat');
    assert.equal(sim.pets[1].id, 'claudio');
    assert.equal(sim.pets[0].name, 'gitcat');
    assert.equal(sim.pets[1].name, 'claudio');
    assert.equal(loungeSide(sim, sim.pets[0].tileCol), 'left');
    assert.equal(loungeSide(sim, sim.pets[1].tileCol), 'right');

    const gitcatHit = sim.hitTest(sim.pets[0].x, sim.pets[0].y - 8);
    const gitcatDetailed = sim.hitTestDetailed(sim.pets[0].x, sim.pets[0].y - 8);
    assert.equal(gitcatHit, 'pet');
    assert.deepEqual(gitcatDetailed, {kind: 'pet', petId: 'gitcat'});
    const planner = resident(sim, 'planner');
    assert.ok(planner);
    const agentHit = sim.hitTestDetailed(planner.x, planner.y - 8);
    assert.equal(agentHit?.kind, 'agent');
    if (agentHit?.kind === 'agent') assert.equal(agentHit.agent.key, planner.key);

    const bubbleOf = (id: 'gitcat' | 'claudio') => sim.pets.find((pet) => pet.id === id)?.bubble;
    sim.pokePet();
    assert.equal(bubbleOf('gitcat')?.kind, 'heart');
    assert.equal(bubbleOf('claudio') ?? null, null);
    sim.pokePet('claudio');
    assert.equal(bubbleOf('gitcat')?.kind, 'heart');
    assert.equal(bubbleOf('claudio')?.kind, 'heart');
    assert.equal(bubbleOf('claudio')?.text, '♥');

    sim.setTargetCols(120);
    sim.setTargetCols(1);
    for (const pet of sim.pets) {
      const bounds = pet.id === 'claudio' ? sim.map.claudioBounds : sim.map.gitcatBounds;
      assert.equal(isWalkable(sim.map, pet.tileCol, pet.tileRow), true);
      assert.ok(pet.tileCol >= bounds.minCol && pet.tileCol <= bounds.maxCol);
      assert.ok(pet.tileRow >= bounds.minRow && pet.tileRow <= bounds.maxRow);
    }
  });

  it('keeps the sticky planner across equal-tier age swaps and counts active external sessions as busy and recent as idle', () => {
    const sim = new OfficeSimulation();
    sim.syncTasks([], {resetAnimations: true});
    sim.syncExternalSessions(
      [
        externalSession({
          session_id: 'plan-a',
          activity_state: 'active',
          age_seconds: 10,
          project_path: '/work/app',
          client: 'cursor',
        }),
        externalSession({
          session_id: 'plan-b',
          activity_state: 'active',
          age_seconds: 40,
          project_path: '/work/app',
          client: 'cursor',
        }),
      ],
      {scope: 'global', origin: 'cursor', currentProjectPaths: ['/work/app']},
    );
    assert.equal(resident(sim, 'planner')?.externalSession?.session_id, 'plan-a');
    const firstSummary = sim.getSummary();
    assert.equal(firstSummary.busy, 2);
    assert.equal(firstSummary.idle, firstSummary.total - 2);

    // Even when plan-b becomes fresher within the same tier, plan-a keeps the planner desk.
    sim.syncExternalSessions(
      [
        externalSession({
          session_id: 'plan-a',
          activity_state: 'active',
          age_seconds: 90,
          project_path: '/work/app',
          client: 'cursor',
        }),
        externalSession({
          session_id: 'plan-b',
          activity_state: 'active',
          age_seconds: 1,
          project_path: '/work/app',
          client: 'cursor',
        }),
      ],
      {scope: 'global', origin: 'cursor', currentProjectPaths: ['/work/app']},
    );
    assert.equal(resident(sim, 'planner')?.externalSession?.session_id, 'plan-a');

    // When plan-a drops to recent, the active session takes over planner.
    sim.syncExternalSessions(
      [
        externalSession({
          session_id: 'plan-a',
          activity_state: 'recent',
          age_seconds: 10,
          project_path: '/work/app',
          client: 'cursor',
        }),
        externalSession({
          session_id: 'plan-b',
          activity_state: 'active',
          age_seconds: 5,
          project_path: '/work/app',
          client: 'cursor',
        }),
      ],
      {scope: 'global', origin: 'cursor', currentProjectPaths: ['/work/app']},
    );
    assert.equal(resident(sim, 'planner')?.externalSession?.session_id, 'plan-b');
    const recentHolder = [...sim.agents.values()].find((agent) => agent.externalSession?.session_id === 'plan-a');
    assert.equal(recentHolder?.source, 'external');
    assert.equal(recentHolder?.externalSession?.activity_state, 'recent');
    const lastSummary = sim.getSummary();
    assert.equal(lastSummary.busy, 1);
    assert.equal(lastSummary.queued, 0);
    assert.equal(lastSummary.failed, 0);
    assert.equal(lastSummary.idle, lastSummary.total - 1);
  });

  it('preserves runId, taskId, and isCurrentRun metadata on queued and completed tasks', () => {
    const sim = new OfficeSimulation();
    sim.syncTasks(
      [
        officeTask({key: 'q-curr', runId: 'run-a', taskId: 'Q1', status: 'pending', role: 'planner', isCurrentRun: true}),
        officeTask({key: 'd-other', runId: 'run-b', taskId: 'D1', status: 'completed', role: 'scout', isCurrentRun: false}),
      ],
      {resetAnimations: true},
    );
    const queued = sim.agents.get('q-curr');
    const done = sim.agents.get('d-other');
    assert.ok(queued);
    assert.ok(done);
    assert.equal(queued.runId, 'run-a');
    assert.equal(queued.taskId, 'Q1');
    assert.equal(queued.isCurrentRun, true);
    assert.equal(done.runId, 'run-b');
    assert.equal(done.taskId, 'D1');
    assert.equal(done.isCurrentRun, false);
  });

  it('marks only planner-window-a as the unique moon window in default and wide maps, with fallback when absent', () => {
    for (const map of [
      buildOfficeMap({mode: 'serial', requiredSeats: 6}),
      buildOfficeMap({mode: 'serial', requiredSeats: 6, targetCols: 60}),
    ]) {
      const windows = map.furniture.filter(
        (item) => item.asset === 'WINDOW_DAY' || item.asset === 'WINDOW_NIGHT',
      );
      assert.ok(windows.length >= 4);
      const moonWindows = windows.filter((item) => isMoonWindow(item, map));
      assert.equal(moonWindows.length, 1);
      assert.equal(moonWindows[0].id, 'planner-window-a');

      const nonWindows = map.furniture.filter(
        (item) => item.asset !== 'WINDOW_DAY' && item.asset !== 'WINDOW_NIGHT',
      );
      for (const item of nonWindows.slice(0, 10)) {
        assert.equal(isMoonWindow(item, map), false);
      }
    }

    // Fallback: when planner-window-a is absent, still picks exactly one window closest to centerFocusCol.
    const baseMap = buildOfficeMap({mode: 'serial', requiredSeats: 6, targetCols: 60});
    const withoutPlanner = {
      ...baseMap,
      furniture: baseMap.furniture.filter((item) => item.id !== 'planner-window-a'),
    };
    const fallbackWindows = withoutPlanner.furniture.filter(
      (item) => item.asset === 'WINDOW_DAY' || item.asset === 'WINDOW_NIGHT',
    );
    const fallbackMoons = fallbackWindows.filter((item) => isMoonWindow(item, withoutPlanner));
    assert.equal(fallbackMoons.length, 1);
  });

  it('produces deterministic, bounded, non-repeating panorama horizons progressing from left rural to right urban skyline', () => {
    for (const map of [
      buildOfficeMap({mode: 'serial', requiredSeats: 6}),
      buildOfficeMap({mode: 'serial', requiredSeats: 6, targetCols: 60}),
    ]) {
      const worldW = map.cols * map.tileSize;
      const values: number[] = [];
      for (let x = 0; x < worldW; x++) {
        const y1 = panoramaHorizonY(x, map);
        const y2 = panoramaHorizonY(x, map);
        assert.equal(y1, y2, `horizon must be deterministic at x=${x}`);
        assert.ok(y1 >= 14 && y1 <= 27, `horizon y=${y1} out of glass bounds [14..27] at x=${x}`);
        values.push(y1);
      }

      // Left rural hills (u <= 0.22) sit lower (larger avg Y) than the right urban skyline (u >= 0.78, smaller avg Y).
      const ruralSlice = values.slice(0, Math.max(1, Math.floor(worldW * 0.22)));
      const urbanSlice = values.slice(Math.min(worldW - 1, Math.floor(worldW * 0.78)));
      const avg = (arr: number[]) => arr.reduce((sum, n) => sum + n, 0) / Math.max(1, arr.length);
      const ruralAvg = avg(ruralSlice);
      const urbanAvg = avg(urbanSlice);
      assert.ok(
        urbanAvg < ruralAvg - 1.0,
        `expected right urban skyline (avg y=${urbanAvg.toFixed(2)}) to sit taller than left rural horizon (avg y=${ruralAvg.toFixed(2)})`,
      );

      // Moon sky clearance in planner-window-a upper-right pane (localX = 20..25, moon sits at y = 6..10).
      const plannerWin = map.furniture.find((item) => item.id === 'planner-window-a');
      assert.ok(plannerWin);
      for (let lx = 20; lx <= 25; lx++) {
        const h = panoramaHorizonY(plannerWin.col * map.tileSize + lx, map);
        assert.ok(h >= 16, `moon window right pane horizon y=${h} too high at lx=${lx}`);
      }
    }

    // Wide map windows do not repeat identical 32px profiles.
    const wideMap = buildOfficeMap({mode: 'serial', requiredSeats: 6, targetCols: 60});
    const windows = wideMap.furniture.filter(
      (item) => item.asset === 'WINDOW_DAY' || item.asset === 'WINDOW_NIGHT',
    );
    const profiles = new Set<string>();
    for (const win of windows) {
      const sig: number[] = [];
      for (let lx = 4; lx <= 27; lx++) {
        sig.push(panoramaHorizonY(win.col * wideMap.tileSize + lx, wideMap));
      }
      profiles.add(sig.join(','));
    }
    assert.equal(profiles.size, windows.length, 'each window should have a distinct world-space horizon slice');
  });

  it('computes seated visual Y and aligns hitTestDetailed while keeping moving/dragged agents at zero offset', () => {
    const sim = new OfficeSimulation();
    sim.syncTasks(
      [
        officeTask({key: 'qa-task', taskId: 'QA1', status: 'running', role: 'qa'}),
        officeTask({key: 'builder-task', taskId: 'B1', status: 'running', role: 'builder'}),
        officeTask({key: 'scout-task', taskId: 'S1', status: 'running', role: 'scout'}),
      ],
      {resetAnimations: true},
    );

    const qa = sim.agents.get('qa-task');
    const builder = sim.agents.get('builder-task');
    const scout = sim.agents.get('scout-task');
    assert.ok(qa && builder && scout);

    assert.equal(getAgentSeatedOffsetY(qa, sim.map), 14);
    assert.equal(getAgentVisualY(qa, sim.map), qa.y + 14);
    const hitQa = sim.hitTestDetailed(qa.x, qa.y + 15);
    assert.ok(hitQa && hitQa.kind === 'agent');
    assert.equal(hitQa.agent.key, 'qa-task');

    assert.equal(getAgentSeatedOffsetY(builder, sim.map), -2);
    assert.equal(getAgentVisualY(builder, sim.map), builder.y - 2);
    const hitBuilderTop = sim.hitTestDetailed(builder.x, builder.y - 29);
    assert.ok(hitBuilderTop && hitBuilderTop.kind === 'agent');
    assert.equal(hitBuilderTop.agent.key, 'builder-task');
    assert.equal(sim.hitTestDetailed(builder.x, builder.y + 4), null);

    assert.equal(getAgentSeatedOffsetY(scout, sim.map), -2);
    assert.equal(getAgentVisualY(scout, sim.map), scout.y - 2);

    // Moving back to seat (seatId already claimed, path non-empty or moving action) keeps offset 0.
    const origAction = qa.action;
    const origPath = qa.path;
    qa.path = [{col: qa.tileCol, row: qa.tileRow + 1}];
    assert.equal(getAgentSeatedOffsetY(qa, sim.map), 0);
    assert.equal(getAgentVisualY(qa, sim.map), qa.y);
    qa.path = [];
    for (const moving of ['walk', 'handoff_walk', 'rescue_run', 'dragged'] as const) {
      qa.action = moving;
      assert.equal(getAgentSeatedOffsetY(qa, sim.map), 0, `expected 0 offset during ${moving}`);
      assert.equal(getAgentVisualY(qa, sim.map), qa.y, `expected unshifted visualY during ${moving}`);
    }
    qa.action = origAction;
    qa.path = origPath;
  });

  it('never uses standing frame 1 during seated pretend_work (0..30s) or seated idle and rests on frame 7', () => {
    const sim = new OfficeSimulation(6, 42);
    const seatedPretender = Array.from(sim.agents.values()).find(
      (agent) => agent.seatId !== null && agent.action === 'pretend_work',
    );
    assert.ok(seatedPretender, 'expected a seated pretend_work resident');
    seatedPretender.animTime = 0;
    seatedPretender.idleDecisionTimer = 999;

    const seenFrames = new Set<number>();
    for (let i = 0; i < 300; i++) {
      // Keep other idle timers from pulling this agent into social events during the 30s sweep.
      seatedPretender.idleDecisionTimer = 999;
      seatedPretender.socialCooldown = 999;
      sim.tick(0.1);
      assert.equal(seatedPretender.action, 'pretend_work');
      assert.notEqual(
        seatedPretender.frame,
        1,
        `standing frame 1 must not appear during seated pretend_work at step ${i}`,
      );
      seenFrames.add(seatedPretender.frame);
    }
    assert.ok(seenFrames.has(7), 'expected seated idle pause frame 7 during pretend_work');
    assert.ok(
      seenFrames.has(3) || seenFrames.has(4) || seenFrames.has(5) || seenFrames.has(6),
      'expected occasional seated typing/reading frames during pretend_work',
    );

    // Seated idle (e.g. running task in thinking state) must also hold seated frame 7, never 1.
    sim.syncTasks(
      [
        officeTask({
          key: 'think-task',
          taskId: 'TH1',
          status: 'running',
          role: 'planner',
          latestKind: 'thinking',
          latestTitle: 'planning',
        }),
      ],
      {resetAnimations: true},
    );
    const thinker = sim.agents.get('think-task');
    assert.ok(thinker);
    assert.notEqual(thinker.seatId, null);
    assert.equal(thinker.action, 'idle');
    for (let i = 0; i < 20; i++) {
      sim.tick(0.1);
      assert.equal(thinker.frame, 7, 'seated idle must stay on seated frame 7');
    }
  });

  it('keeps vacant seat laptop lid state stable until occupied, then opens it (false)', () => {
    const sim = new OfficeSimulation(6, 1337);
    const targetSeat = sim.map.seats.find((seat) => seat.rolePreference.includes('builder')) ?? sim.map.seats[0];
    assert.ok(targetSeat);

    // Vacate the seat cleanly.
    for (const agent of sim.agents.values()) {
      if (agent.seatId === targetSeat.id) {
        agent.seatId = null;
        agent.assignedSeatId = null;
      }
    }
    sim.tick(0.1);

    const firstClosed = sim.isSeatLaptopClosed(targetSeat.id);
    for (let i = 0; i < 20; i++) {
      assert.equal(
        sim.isSeatLaptopClosed(targetSeat.id),
        firstClosed,
        'vacant lid state must remain stable across repeated queries',
      );
      sim.tick(0.05);
      // Ensure seat stays unoccupied during stability check.
      for (const agent of sim.agents.values()) {
        if (agent.seatId === targetSeat.id) agent.seatId = null;
      }
    }

    // Across multiple seeds, vacant seats produce both closed (true) and open (false) outcomes.
    const outcomes = new Set<boolean>();
    for (let seed = 1; seed <= 40 && outcomes.size < 2; seed++) {
      const probe = new OfficeSimulation(6, seed * 97);
      for (const agent of probe.agents.values()) {
        agent.seatId = null;
      }
      probe.tick(0.05);
      for (const seat of probe.map.seats) {
        outcomes.add(probe.isSeatLaptopClosed(seat.id));
      }
    }
    assert.ok(outcomes.has(true), 'expected some vacant seats to randomly close laptop lids');
    assert.ok(outcomes.has(false), 'expected some vacant seats to remain open');

    // Once an agent sits at the seat, laptop must be open (false).
    const seatRole = targetSeat.rolePreference[0] ?? 'builder';
    sim.syncTasks(
      [officeTask({key: 'sit-now', taskId: 'B-SIT', status: 'running', role: seatRole})],
      {resetAnimations: true},
    );
    const seated = sim.agents.get('sit-now');
    assert.ok(seated && seated.seatId);
    assert.equal(sim.isSeatLaptopClosed(seated.seatId), false);
  });

  it('controls desk lamp by theme, occupancy, and manual interactDeskProp toggles', () => {
    const sim = new OfficeSimulation(6, 77);
    const lamp = sim.map.furniture.find((item) => item.asset === 'DESK_LAMP_OFF');
    assert.ok(lamp && lamp.seatId, 'expected a workstation DESK_LAMP_OFF item');

    // Default behavior before manual override:
    assert.equal(sim.isDeskLampOn(lamp.id, false, 'dark'), false);
    assert.equal(sim.isDeskLampOn(lamp.id, true, 'dark'), true);
    assert.equal(sim.isDeskLampOn(lamp.id, false, 'light'), false);
    assert.equal(sim.isDeskLampOn(lamp.id, true, 'light'), false);

    // Manual toggle in light theme turns it on, then off.
    assert.equal(sim.interactDeskProp(lamp.id, 'light'), true);
    assert.equal(sim.isDeskLampOn(lamp.id, false, 'light'), true);
    assert.equal(sim.isDeskLampOn(lamp.id, true, 'light'), true);
    assert.equal(sim.interactDeskProp(lamp.id, 'light'), true);
    assert.equal(sim.isDeskLampOn(lamp.id, false, 'light'), false);

    // Manual toggle in dark theme while seat is occupied turns lamp off, then back on.
    const lampSeat = sim.map.seats.find((s) => s.id === lamp.seatId);
    assert.ok(lampSeat);
    const role = lampSeat.rolePreference[0] ?? 'builder';
    sim.syncTasks(
      [officeTask({key: 'lamp-user', taskId: 'L1', status: 'running', role})],
      {resetAnimations: true},
    );
    const lampUser = sim.agents.get('lamp-user');
    assert.ok(lampUser && lampUser.seatId === lamp.seatId);
    assert.equal(sim.isDeskLampOn(lamp.id, true, 'dark'), true);
    assert.equal(sim.interactDeskProp(lamp.id, 'dark'), true);
    assert.equal(sim.isDeskLampOn(lamp.id, true, 'dark'), false);
    assert.equal(sim.interactDeskProp(lamp.id, 'dark'), true);
    assert.equal(sim.isDeskLampOn(lamp.id, true, 'dark'), true);
  });

  it('prioritizes agents and pets over desk props in hitTestDetailed and expires desk prop bubbles', () => {
    const sim = new OfficeSimulation(6, 2026);
    const duck = sim.map.furniture.find((item) => item.id === 'qa-decor' && item.asset === 'DESK_DUCK');
    assert.ok(duck, 'expected qa-decor DESK_DUCK on the QA desk');

    const duckCx = (duck.col + 0.5) * TILE_SIZE;
    const duckCy = (duck.row + 0.5) * TILE_SIZE;

    // Direct click on qa-decor hits desk_prop when no agent/pet overlaps it.
    const propHit = sim.hitTestDetailed(duckCx, duckCy);
    assert.ok(propHit && propHit.kind === 'desk_prop');
    assert.equal(propHit.itemId, duck.id);
    assert.equal(propHit.asset, 'DESK_DUCK');

    // Triggering interactDeskProp spawns a timed bubble that fades and expires cleanly.
    assert.equal(sim.interactDeskProp(duck.id, 'light'), true);
    const initialBubbles = sim.getActiveDeskPropBubbles();
    assert.equal(initialBubbles.length, 1);
    assert.equal(initialBubbles[0].itemId, duck.id);
    assert.ok(initialBubbles[0].text === 'Quack!' || initialBubbles[0].text === '🐛?');
    assert.equal(initialBubbles[0].alpha, 1);

    // Advance into the fade window (~1.6s of 1.8s).
    for (let i = 0; i < 16; i++) sim.tick(0.1);
    const fading = sim.getActiveDeskPropBubbles();
    assert.equal(fading.length, 1);
    assert.ok(fading[0].alpha > 0 && fading[0].alpha < 1, `expected fading alpha, got ${fading[0].alpha}`);

    // Advance past expiration (another 0.4s -> 2.0s total).
    for (let i = 0; i < 4; i++) sim.tick(0.1);
    assert.equal(sim.getActiveDeskPropBubbles().length, 0);

    // Pet overlapping the duck takes priority over desk_prop.
    const pet = sim.pets[0];
    const origPetX = pet.x;
    const origPetY = pet.y;
    pet.x = duckCx;
    pet.y = duckCy + 6;
    const petHit = sim.hitTestDetailed(duckCx, duckCy);
    assert.ok(petHit && petHit.kind === 'pet');
    assert.equal(petHit.petId, pet.id);
    pet.x = origPetX;
    pet.y = origPetY;

    // Agent overlapping the duck takes priority over desk_prop.
    const agent = Array.from(sim.agents.values())[0];
    assert.ok(agent);
    const origSeatId = agent.seatId;
    const origX = agent.x;
    const origY = agent.y;
    agent.seatId = null;
    agent.x = duckCx;
    agent.y = duckCy + 10;
    const agentHit = sim.hitTestDetailed(duckCx, duckCy);
    assert.ok(agentHit && agentHit.kind === 'agent');
    assert.equal(agentHit.agent.key, agent.key);
    agent.seatId = origSeatId;
    agent.x = origX;
    agent.y = origY;
  });

  it('smoke-renders full office scene (dual displays, closed MacBook, lit desk lamp, active prop bubble) in light and dark themes', () => {
    // Pick a deterministic seed whose rendered simulation has both an occupied lit lamp seat and a vacant closed MacBook.
    let sim: OfficeSimulation | null = null;
    for (let seed = 1; seed <= 40; seed++) {
      const candidate = new OfficeSimulation(6, seed * 73);
      const candLamp = candidate.map.furniture.find((item) => item.asset === 'DESK_LAMP_OFF');
      if (!candLamp?.seatId) continue;
      const candLampSeat = candidate.map.seats.find((s) => s.id === candLamp.seatId);
      if (!candLampSeat) continue;
      const candRole = candLampSeat.rolePreference[0] ?? 'builder';
      candidate.syncTasks(
        [
          officeTask({
            key: 'active-dev',
            taskId: 'DEV1',
            status: 'running',
            role: candRole,
            latestKind: 'tool',
            latestTitle: 'edit_file',
          }),
        ],
        {resetAnimations: true},
      );
      for (const seat of candidate.map.seats) {
        if (seat.id === candLamp.seatId) continue;
        for (const agent of candidate.agents.values()) {
          if (agent.seatId === seat.id) {
            agent.seatId = null;
            agent.assignedSeatId = null;
          }
        }
      }
      candidate.tick(0.05);
      if (candidate.map.seats.some((s) => s.id !== candLamp.seatId && candidate.isSeatLaptopClosed(s.id))) {
        sim = candidate;
        break;
      }
    }
    assert.ok(sim, 'expected a simulation instance with both active lamp seat and a vacant closed MacBook');

    const duck = sim.map.furniture.find((item) => item.id === 'qa-decor');
    assert.ok(duck);

    // Trigger an active desk prop bubble on qa-decor.
    assert.equal(sim.interactDeskProp(duck.id, 'dark'), true);
    const activeBubble = sim.getActiveDeskPropBubbles()[0];
    assert.ok(activeBubble);

    const drawnAssets: string[] = [];
    const drawnTexts: string[] = [];
    const radialCalls: Array<{x: number; y: number; r: number}> = [];

    const makeMockImg = (tag: string, w = 16, h = 16) =>
      ({naturalWidth: w, naturalHeight: h, __tag: tag}) as unknown as HTMLImageElement;

    const furnitureImgs = {} as Record<OfficeFurnitureAsset, HTMLImageElement | null>;
    const trackedAssets: OfficeFurnitureAsset[] = [
      'DESK_FRONT',
      'MONITOR_FRONT_OFF',
      'MONITOR_FRONT_ON_1',
      'MONITOR_FRONT_ON_2',
      'MONITOR_FRONT_ON_3',
      'MONITOR_BACK',
      'MONITOR_PORTRAIT_FRONT_OFF',
      'MONITOR_PORTRAIT_FRONT_ON_1',
      'MONITOR_PORTRAIT_FRONT_ON_2',
      'MONITOR_PORTRAIT_FRONT_ON_3',
      'MONITOR_PORTRAIT_BACK',
      'MACBOOK_SILVER_FRONT_OFF',
      'MACBOOK_SILVER_FRONT_ON_1',
      'MACBOOK_SILVER_FRONT_ON_2',
      'MACBOOK_SILVER_BACK',
      'MACBOOK_SILVER_BACK_LIT',
      'MACBOOK_SILVER_CLOSED',
      'MACBOOK_GRAY_FRONT_OFF',
      'MACBOOK_GRAY_FRONT_ON_1',
      'MACBOOK_GRAY_FRONT_ON_2',
      'MACBOOK_GRAY_BACK',
      'MACBOOK_GRAY_BACK_LIT',
      'MACBOOK_GRAY_CLOSED',
      'DESK_LAMP_OFF',
      'DESK_LAMP_ON',
      'DESK_DUCK',
      'DESK_LUCKY_CAT',
      'DESK_SUCCULENT',
      'DESK_CACTUS',
      'DESK_BOOKS',
    ];
    for (const asset of trackedAssets) {
      furnitureImgs[asset] = makeMockImg(
        asset,
        asset === 'DESK_FRONT' ? 48 : 16,
        asset === 'DESK_FRONT' || asset.startsWith('MONITOR_') ? 32 : 16,
      );
    }

    const atlas: OfficeImageAtlas = {
      floors: {} as OfficeImageAtlas['floors'],
      wall: null,
      carpet: null,
      carpets: {} as OfficeImageAtlas['carpets'],
      characters: {} as OfficeImageAtlas['characters'],
      characterVariants: {} as OfficeImageAtlas['characterVariants'],
      pet: null,
      pets: {} as OfficeImageAtlas['pets'],
      paper: null,
      furniture: furnitureImgs,
      animatedProps: {
        coffeeMachine: [],
        arcade: [],
        serverRack: [],
        glassPartition: null,
      },
    };

    const mockGradient = () => ({addColorStop() {}});
    const mockCtx = {
      canvas: {width: 960, height: 320, parentElement: null},
      imageSmoothingEnabled: false,
      fillStyle: '',
      strokeStyle: '',
      lineWidth: 1,
      globalAlpha: 1,
      globalCompositeOperation: 'source-over',
      font: '',
      textAlign: 'left',
      textBaseline: 'alphabetic',
      save() {},
      restore() {},
      setTransform() {},
      translate() {},
      scale() {},
      fillRect() {},
      strokeRect() {},
      beginPath() {},
      arc() {},
      ellipse() {},
      moveTo() {},
      lineTo() {},
      closePath() {},
      fill() {},
      stroke() {},
      setLineDash() {},
      measureText(text: string) {
        return {width: text.length * 6};
      },
      fillText(text: string) {
        drawnTexts.push(text);
      },
      drawImage(img: unknown) {
        const tag = (img as {__tag?: string} | null)?.__tag;
        if (tag) drawnAssets.push(tag);
      },
      createLinearGradient() {
        return mockGradient();
      },
      createRadialGradient(x0: number, y0: number, _r0: number, _x1: number, _y1: number, r1: number) {
        radialCalls.push({x: x0, y: y0, r: r1});
        return mockGradient();
      },
    } as unknown as CanvasRenderingContext2D;

    for (const theme of ['light', 'dark'] as const) {
      drawnAssets.length = 0;
      drawnTexts.length = 0;
      radialCalls.length = 0;

      assert.doesNotThrow(() =>
        renderOfficeCanvas(mockCtx, sim, atlas, {
          zoom: 2,
          panX: 0,
          theme,
          width: 960,
          height: 320,
          dpr: 1,
        }),
      );

      assert.ok(
        drawnTexts.includes(activeBubble.text),
        `expected active desk prop bubble "${activeBubble.text}" to render in ${theme} theme`,
      );
      if (theme === 'dark') {
        assert.ok(
          drawnAssets.includes('DESK_LAMP_ON'),
          'expected occupied desk lamp to switch to DESK_LAMP_ON in dark theme',
        );
        assert.ok(
          radialCalls.some((c) => c.r === 18),
          'expected warm 18px radial glow for lit desk lamp in dark theme',
        );
      } else {
        assert.ok(
          drawnAssets.includes('DESK_LAMP_OFF'),
          'expected default desk lamp to render as DESK_LAMP_OFF in light theme',
        );
      }
      assert.ok(
        drawnAssets.some((a) => a.startsWith('MONITOR_')),
        `expected MONITOR_* asset to render in ${theme} theme`,
      );
      assert.ok(
        drawnAssets.some((a) => a.startsWith('MONITOR_PORTRAIT_FRONT_ON_')),
        `expected active portrait front monitor animation frame in ${theme} theme`,
      );
      assert.ok(
        drawnAssets.includes('MONITOR_PORTRAIT_BACK'),
        `expected portrait rear monitor to render in ${theme} theme`,
      );
      assert.ok(
        drawnAssets.includes('MONITOR_BACK'),
        `expected low-stand landscape rear monitor to render in ${theme} theme`,
      );
      assert.ok(
        drawnAssets.some((a) => a.endsWith('_CLOSED')),
        `expected closed MacBook asset to render in ${theme} theme`,
      );
      assert.ok(
        drawnAssets.some((a) => a.startsWith('MACBOOK_')),
        `expected MACBOOK_* asset to render in ${theme} theme`,
      );
    }
  });

  it('smoke-renders portrait front/back and low-stand landscape back monitors in both active and pretend_work states across themes', () => {
    const sim = new OfficeSimulation(6, 99);
    // planner (portrait front), qa (portrait back), chief (landscape back) -> active;
    // builder (portrait front), scout (landscape front), reviewer (landscape front) -> pretend_work.
    sim.syncTasks(
      [
        officeTask({key: 'act-planner', taskId: 'P1', status: 'running', role: 'planner'}),
        officeTask({key: 'act-qa', taskId: 'Q1', status: 'running', role: 'qa'}),
        officeTask({key: 'act-chief', taskId: 'C1', status: 'running', role: 'chief'}),
      ],
      {resetAnimations: true},
    );
    for (const role of ['builder', 'scout', 'reviewer'] as const) {
      const agent = resident(sim, role);
      const seat = sim.map.seats.find((s) => s.id === role);
      assert.ok(agent && seat);
      agent.seatId = seat.id;
      agent.assignedSeatId = seat.id;
      agent.path = [];
      agent.tileCol = seat.chairCoord.col;
      agent.tileRow = seat.chairCoord.row;
      agent.action = 'pretend_work';
    }

    const drawnAssets: string[] = [];
    const fillRects: Array<{x: number; y: number; w: number; h: number}> = [];
    const makeMockImg = (tag: string, w = 16, h = 16) =>
      ({naturalWidth: w, naturalHeight: h, __tag: tag}) as unknown as HTMLImageElement;

    const furnitureImgs = {} as Record<OfficeFurnitureAsset, HTMLImageElement | null>;
    const monitorAssets: OfficeFurnitureAsset[] = [
      'DESK_FRONT',
      'MONITOR_FRONT_OFF',
      'MONITOR_FRONT_ON_1',
      'MONITOR_FRONT_ON_2',
      'MONITOR_FRONT_ON_3',
      'MONITOR_BACK',
      'MONITOR_PORTRAIT_FRONT_OFF',
      'MONITOR_PORTRAIT_FRONT_ON_1',
      'MONITOR_PORTRAIT_FRONT_ON_2',
      'MONITOR_PORTRAIT_FRONT_ON_3',
      'MONITOR_PORTRAIT_BACK',
    ];
    for (const asset of monitorAssets) {
      furnitureImgs[asset] = makeMockImg(asset, asset === 'DESK_FRONT' ? 48 : 16, 32);
    }

    const atlas: OfficeImageAtlas = {
      floors: {} as OfficeImageAtlas['floors'],
      wall: null,
      carpet: null,
      carpets: {} as OfficeImageAtlas['carpets'],
      characters: {} as OfficeImageAtlas['characters'],
      characterVariants: {} as OfficeImageAtlas['characterVariants'],
      pet: null,
      pets: {} as OfficeImageAtlas['pets'],
      paper: null,
      furniture: furnitureImgs,
      animatedProps: {coffeeMachine: [], arcade: [], serverRack: [], glassPartition: null},
    };

    const mockGradient = () => ({addColorStop() {}});
    const mockCtx = {
      canvas: {width: 960, height: 320, parentElement: null},
      imageSmoothingEnabled: false,
      fillStyle: '',
      strokeStyle: '',
      lineWidth: 1,
      globalAlpha: 1,
      globalCompositeOperation: 'source-over',
      font: '',
      textAlign: 'left',
      textBaseline: 'alphabetic',
      save() {},
      restore() {},
      setTransform() {},
      translate() {},
      scale() {},
      fillRect(x: number, y: number, w: number, h: number) {
        fillRects.push({x, y, w, h});
      },
      strokeRect() {},
      beginPath() {},
      arc() {},
      ellipse() {},
      moveTo() {},
      lineTo() {},
      closePath() {},
      fill() {},
      stroke() {},
      setLineDash() {},
      measureText(text: string) {
        return {width: text.length * 6};
      },
      fillText() {},
      drawImage(img: unknown) {
        const tag = (img as {__tag?: string} | null)?.__tag;
        if (tag) drawnAssets.push(tag);
      },
      createLinearGradient() {
        return mockGradient();
      },
      createRadialGradient() {
        return mockGradient();
      },
    } as unknown as CanvasRenderingContext2D;

    const qaMon = sim.map.furniture.find((item) => item.id === 'qa-pc');
    const chiefMon = sim.map.furniture.find((item) => item.id === 'chief-pc');
    const builderMon = sim.map.furniture.find((item) => item.id === 'builder-pc');
    const scoutMon = sim.map.furniture.find((item) => item.id === 'scout-pc');
    assert.ok(qaMon && chiefMon && builderMon && scoutMon);

    for (const theme of ['light', 'dark'] as const) {
      drawnAssets.length = 0;
      fillRects.length = 0;
      assert.doesNotThrow(() =>
        renderOfficeCanvas(mockCtx, sim, atlas, {
          zoom: 2,
          panX: 0,
          theme,
          width: 960,
          height: 320,
          dpr: 1,
        }),
      );
      assert.ok(
        drawnAssets.some((a) => a.startsWith('MONITOR_PORTRAIT_FRONT_ON_')),
        `expected active portrait front frame (${theme})`,
      );
      assert.ok(
        drawnAssets.includes('MONITOR_PORTRAIT_FRONT_OFF'),
        `expected standby portrait front frame (${theme})`,
      );
      assert.ok(
        drawnAssets.includes('MONITOR_PORTRAIT_BACK'),
        `expected portrait back monitor (${theme})`,
      );
      assert.ok(
        drawnAssets.includes('MONITOR_BACK'),
        `expected landscape back monitor (${theme})`,
      );
      // Verify portrait screensaver glass rect (8x13 at drawX+4, drawY+3) and landscape screensaver rect (12x9 at drawX+2, drawY+5).
      assert.ok(
        fillRects.some(
          (r) => r.x === builderMon.col * 16 + 4 && r.y === builderMon.row * 16 + 3 && r.w === 8 && r.h === 13,
        ),
        `expected portrait screensaver glass rect (${theme})`,
      );
      assert.ok(
        fillRects.some(
          (r) => r.x === scoutMon.col * 16 + 2 && r.y === scoutMon.row * 16 + 5 && r.w === 12 && r.h === 9,
        ),
        `expected landscape screensaver glass rect (${theme})`,
      );
      // Verify rear screen-bleed rim coordinates for portrait back (drawY=row*16-2 => y+3, x+4, w=8)
      // and landscape back (drawY=row*16-2 => y+4, x+1, w=14).
      assert.ok(
        fillRects.some(
          (r) => r.x === qaMon.col * 16 + 4 && r.y === qaMon.row * 16 + 3 && r.w === 8 && r.h === 1,
        ),
        `expected portrait back top rim (${theme})`,
      );
      assert.ok(
        fillRects.some(
          (r) => r.x === chiefMon.col * 16 + 1 && r.y === chiefMon.row * 16 + 4 && r.w === 14 && r.h === 1,
        ),
        `expected landscape back top rim (${theme})`,
      );
      // Verify 4x4 worker color badges on active rear monitors align inside the rear housing (drawY=row*16-2).
      assert.ok(
        fillRects.some(
          (r) => r.x === qaMon.col * 16 + 8 && r.y === qaMon.row * 16 + 4 && r.w === 4 && r.h === 4,
        ),
        `expected portrait back worker badge (${theme})`,
      );
      assert.ok(
        fillRects.some(
          (r) => r.x === chiefMon.col * 16 + 11 && r.y === chiefMon.row * 16 + 5 && r.w === 4 && r.h === 4,
        ),
        `expected landscape back worker badge (${theme})`,
      );
    }

    // Also render qa & chief in pretend_work state in both light and dark themes.
    sim.syncTasks([], {resetAnimations: true});
    for (const role of ['qa', 'chief'] as const) {
      const agent = resident(sim, role);
      const seat = sim.map.seats.find((s) => s.id === role);
      assert.ok(agent && seat);
      agent.seatId = seat.id;
      agent.assignedSeatId = seat.id;
      agent.path = [];
      agent.tileCol = seat.chairCoord.col;
      agent.tileRow = seat.chairCoord.row;
      agent.action = 'pretend_work';
    }
    for (const theme of ['light', 'dark'] as const) {
      assert.doesNotThrow(() =>
        renderOfficeCanvas(mockCtx, sim, atlas, {
          zoom: 2,
          panX: 0,
          theme,
          width: 960,
          height: 320,
          dpr: 1,
        }),
      );
    }
  });

  it('places seated down-facing agent labels below the front desk edge, keeps up-facing labels near feet, and backs compact labels with contrast pills', () => {
    const sim = new OfficeSimulation(6, 123);
    sim.syncTasks(
      [
        officeTask({key: 'qa-run', taskId: 'QA1', status: 'running', role: 'qa'}),
        officeTask({key: 'chief-run', taskId: 'CH1', status: 'running', role: 'chief'}),
        officeTask({key: 'planner-run', taskId: 'PL1', status: 'running', role: 'planner'}),
      ],
      {resetAnimations: true},
    );

    const atlas: OfficeImageAtlas = {
      floors: {} as OfficeImageAtlas['floors'],
      wall: null,
      carpet: null,
      carpets: {} as OfficeImageAtlas['carpets'],
      characters: {} as OfficeImageAtlas['characters'],
      characterVariants: {} as OfficeImageAtlas['characterVariants'],
      pet: null,
      pets: {} as OfficeImageAtlas['pets'],
      paper: null,
      furniture: {} as OfficeImageAtlas['furniture'],
      animatedProps: {coffeeMachine: [], arcade: [], serverRack: [], glassPartition: null},
    };

    const textDraws: Array<{text: string; x: number; y: number; fillStyle: string}> = [];
    const rectDraws: Array<{x: number; y: number; w: number; h: number; fillStyle: string}> = [];
    const radialDraws: Array<{x: number; y: number; r: number}> = [];
    const mockGradient = () => ({addColorStop() {}});
    const mockCtx = {
      canvas: {width: 960, height: 320, parentElement: null},
      imageSmoothingEnabled: false,
      fillStyle: '',
      strokeStyle: '',
      lineWidth: 1,
      globalAlpha: 1,
      globalCompositeOperation: 'source-over',
      font: '',
      textAlign: 'left',
      textBaseline: 'alphabetic',
      save() {},
      restore() {},
      setTransform() {},
      translate() {},
      scale() {},
      fillRect(this: {fillStyle: string}, x: number, y: number, w: number, h: number) {
        rectDraws.push({x, y, w, h, fillStyle: String(this.fillStyle)});
      },
      strokeRect() {},
      beginPath() {},
      arc() {},
      ellipse() {},
      moveTo() {},
      lineTo() {},
      closePath() {},
      fill() {},
      stroke() {},
      setLineDash() {},
      measureText(text: string) {
        return {width: text.length * 6};
      },
      fillText(this: {fillStyle: string}, text: string, x: number, y: number) {
        textDraws.push({text, x, y, fillStyle: String(this.fillStyle)});
      },
      drawImage() {},
      createLinearGradient() {
        return mockGradient();
      },
      createRadialGradient(x0: number, y0: number, _r0: number, _x1: number, _y1: number, r1: number) {
        radialDraws.push({x: x0, y: y0, r: r1});
        return mockGradient();
      },
    } as unknown as CanvasRenderingContext2D;

    const width = 960;
    const height = 320;
    const zoom = 2;
    const tf = getOfficeTransform(width, height, sim.map, zoom, 0);
    const ts = sim.map.tileSize;
    const qa = sim.agents.get('qa-run')!;
    const chief = sim.agents.get('chief-run')!;
    const planner = sim.agents.get('planner-run')!;
    const qaDesk = sim.map.furniture.find((item) => item.id === 'qa-desk')!;
    const chiefDesk = sim.map.furniture.find((item) => item.id === 'chief-desk')!;
    const qaMon = sim.map.furniture.find((item) => item.id === 'qa-pc')!;
    const chiefMon = sim.map.furniture.find((item) => item.id === 'chief-pc')!;

    renderOfficeCanvas(mockCtx, sim, atlas, {zoom, panX: 0, theme: 'dark', width, height, dpr: 1});

    const qaLabel = textDraws.find((d) => d.text === 'QA1');
    const chiefLabel = textDraws.find((d) => d.text === 'CH1');
    const plannerLabel = textDraws.find((d) => d.text === 'PL1');
    assert.ok(qaLabel && chiefLabel && plannerLabel);

    // Down-facing seated agents render in the desk-leg nameplate area well below foot/monitor/MacBook area.
    const qaSyFoot = tf.offsetY + getAgentVisualY(qa, sim.map) * tf.zoom;
    const qaDeskPlateTop = tf.offsetY + ((qaDesk.row + qaDesk.h) * ts - 7) * tf.zoom;
    const chiefSyFoot = tf.offsetY + getAgentVisualY(chief, sim.map) * tf.zoom;
    const chiefDeskPlateTop = tf.offsetY + ((chiefDesk.row + chiefDesk.h) * ts - 7) * tf.zoom;
    assert.ok(qaLabel.y > qaSyFoot + 16, `qa label y=${qaLabel.y} should sit below syFoot=${qaSyFoot}`);
    assert.ok(qaLabel.y >= qaDeskPlateTop && qaLabel.y < height, `qa label y=${qaLabel.y} in desk nameplate zone`);
    assert.ok(chiefLabel.y > chiefSyFoot + 16, `chief label y=${chiefLabel.y} should sit below syFoot=${chiefSyFoot}`);
    assert.ok(
      chiefLabel.y >= chiefDeskPlateTop && chiefLabel.y < height,
      `chief label y=${chiefLabel.y} in desk nameplate zone`,
    );

    // Up-facing seated agent keeps label close to foot.
    const plannerSyFoot = tf.offsetY + getAgentVisualY(planner, sim.map) * tf.zoom;
    assert.ok(
      Math.abs(plannerLabel.y - (plannerSyFoot + 10)) <= 2,
      `up-facing planner label y=${plannerLabel.y} should stay near syFoot=${plannerSyFoot}`,
    );

    // Night monitor glow centers follow updated rear monitor coordinates.
    assert.ok(
      radialDraws.some(
        (g) => g.x === (qaMon.col + 0.5) * ts && g.y === qaMon.row * ts + 9 && g.r === 28,
      ),
      'expected portrait back night glow at row*16+9',
    );
    assert.ok(
      radialDraws.some(
        (g) => g.x === (chiefMon.col + 0.5) * ts && g.y === chiefMon.row * ts + 10 && g.r === 28,
      ),
      'expected landscape back night glow at row*16+10',
    );

    // Compact standby down-facing agents get contrast pill backdrop and stay clamped inside short S-height canvas.
    sim.syncTasks([], {resetAnimations: true});
    const idleQa = resident(sim, 'qa')!;
    const qaSeat = sim.map.seats.find((s) => s.id === 'qa')!;
    idleQa.seatId = qaSeat.id;
    idleQa.assignedSeatId = qaSeat.id;
    idleQa.path = [];
    idleQa.tileCol = qaSeat.chairCoord.col;
    idleQa.tileRow = qaSeat.chairCoord.row;
    idleQa.action = 'pretend_work';

    for (const theme of ['dark', 'light'] as const) {
      textDraws.length = 0;
      rectDraws.length = 0;
      const shortH = 128;
      renderOfficeCanvas(mockCtx, sim, atlas, {zoom: 1, panX: 0, theme, width: 640, height: shortH, dpr: 1});
      const compactQa = textDraws.find((d) => d.text === '测试');
      assert.ok(compactQa, `expected compact label for idle qa in ${theme}`);
      assert.ok(compactQa.y < shortH, `clamped compact label y=${compactQa.y} must remain inside canvas height=${shortH}`);
      const expectedBg = theme === 'dark' ? 'rgba(15, 23, 42, 0.56)' : 'rgba(255, 255, 255, 0.72)';
      assert.ok(
        rectDraws.some((r) => r.fillStyle === expectedBg && r.y + r.h <= shortH),
        `expected compact contrast backdrop (${expectedBg}) clamped within canvas in ${theme}`,
      );
    }
  });

  it('flips left-side desk lamps horizontally toward the desk center and shifts their night glow accordingly', () => {
    const sim = new OfficeSimulation(6, 55);
    const plannerLamp = sim.map.furniture.find((item) => item.id === 'planner-decor');
    const plannerDesk = sim.map.furniture.find((item) => item.id === 'planner-desk');
    assert.ok(plannerLamp && plannerDesk && plannerLamp.asset === 'DESK_LAMP_OFF');
    assert.equal(plannerLamp.col, plannerDesk.col, 'planner lamp sits on left slot');
    assert.equal(isDeskLampFlipped(plannerLamp, sim.map), true, 'left-side lamp must flip to face right');

    // A lamp on the right slot of the same desk should stay unflipped (default left-facing shade).
    const rightLamp = {...plannerLamp, id: 'synthetic-right-lamp', col: plannerDesk.col + 2};
    assert.equal(isDeskLampFlipped(rightLamp, sim.map), false, 'right-side lamp stays facing left');

    // A lamp on the left side of a SMALL_TABLE_FRONT flips; a lamp on the right side of a COFFEE_TABLE does not.
    const wideMap = buildOfficeMap({targetCols: 58});
    const smallTable = wideMap.furniture.find((item) => item.asset === 'SMALL_TABLE_FRONT');
    const coffeeTable = wideMap.furniture.find((item) => item.asset === 'COFFEE_TABLE');
    assert.ok(smallTable && coffeeTable);
    const smallTableLeftLamp = {
      ...plannerLamp,
      id: 'synthetic-small-table-left-lamp',
      col: smallTable.col,
      row: smallTable.row,
    };
    const coffeeTableRightLamp = {
      ...plannerLamp,
      id: 'synthetic-coffee-table-right-lamp',
      col: coffeeTable.col + coffeeTable.w - 1,
      row: coffeeTable.row,
    };
    assert.equal(
      isDeskLampFlipped(smallTableLeftLamp, wideMap),
      true,
      'left-side lamp on SMALL_TABLE_FRONT must flip',
    );
    assert.equal(
      isDeskLampFlipped(coffeeTableRightLamp, wideMap),
      false,
      'right-side lamp on COFFEE_TABLE stays unflipped',
    );

    // Verify rendering actually applies negative X scale for planner's left-side lamp and centers night glow at +10.
    sim.syncTasks(
      [officeTask({key: 'p-run', taskId: 'P1', status: 'running', role: 'planner'})],
      {resetAnimations: true},
    );
    const scaleCalls: Array<{sx: number; sy: number}> = [];
    const lampDraws: Array<{tag: string; flipped: boolean}> = [];
    const radialCalls: Array<{x: number; y: number; r: number}> = [];
    let currentScaleX = 1;
    const scaleStack: number[] = [];
    const makeMockImg = (tag: string, w = 16, h = 16) =>
      ({naturalWidth: w, naturalHeight: h, __tag: tag}) as unknown as HTMLImageElement;
    const furnitureImgs = {
      DESK_FRONT: makeMockImg('DESK_FRONT', 48, 32),
      DESK_LAMP_OFF: makeMockImg('DESK_LAMP_OFF', 16, 16),
      DESK_LAMP_ON: makeMockImg('DESK_LAMP_ON', 16, 16),
    } as unknown as Record<OfficeFurnitureAsset, HTMLImageElement | null>;
    const atlas: OfficeImageAtlas = {
      floors: {} as OfficeImageAtlas['floors'],
      wall: null,
      carpet: null,
      carpets: {} as OfficeImageAtlas['carpets'],
      characters: {} as OfficeImageAtlas['characters'],
      characterVariants: {} as OfficeImageAtlas['characterVariants'],
      pet: null,
      pets: {} as OfficeImageAtlas['pets'],
      paper: null,
      furniture: furnitureImgs,
      animatedProps: {coffeeMachine: [], arcade: [], serverRack: [], glassPartition: null},
    };
    const mockGradient = () => ({addColorStop() {}});
    const mockCtx = {
      canvas: {width: 960, height: 320, parentElement: null},
      imageSmoothingEnabled: false,
      fillStyle: '',
      strokeStyle: '',
      lineWidth: 1,
      globalAlpha: 1,
      globalCompositeOperation: 'source-over',
      font: '',
      textAlign: 'left',
      textBaseline: 'alphabetic',
      save() {
        scaleStack.push(currentScaleX);
      },
      restore() {
        currentScaleX = scaleStack.pop() ?? 1;
      },
      setTransform() {
        currentScaleX = 1;
      },
      translate() {},
      scale(sx: number, sy: number) {
        currentScaleX *= sx;
        scaleCalls.push({sx, sy});
      },
      fillRect() {},
      strokeRect() {},
      beginPath() {},
      arc() {},
      ellipse() {},
      moveTo() {},
      lineTo() {},
      closePath() {},
      fill() {},
      stroke() {},
      setLineDash() {},
      measureText(text: string) {
        return {width: text.length * 6};
      },
      fillText() {},
      drawImage(img: unknown) {
        const tag = (img as {__tag?: string} | null)?.__tag;
        if (tag === 'DESK_LAMP_ON' || tag === 'DESK_LAMP_OFF') {
          lampDraws.push({tag, flipped: currentScaleX < 0});
        }
      },
      createLinearGradient() {
        return mockGradient();
      },
      createRadialGradient(x0: number, y0: number, _r0: number, _x1: number, _y1: number, r1: number) {
        radialCalls.push({x: x0, y: y0, r: r1});
        return mockGradient();
      },
    } as unknown as CanvasRenderingContext2D;

    renderOfficeCanvas(mockCtx, sim, atlas, {
      zoom: 2,
      panX: 0,
      theme: 'dark',
      width: 960,
      height: 320,
      dpr: 1,
    });
    assert.ok(scaleCalls.some((c) => c.sx === -1 && c.sy === 1), 'expected horizontal flip scale(-1, 1)');
    assert.ok(
      lampDraws.some((d) => d.tag === 'DESK_LAMP_ON' && d.flipped),
      'expected planner left-side desk lamp to render flipped',
    );
    assert.ok(
      radialCalls.some((c) => c.r === 18 && c.x === plannerLamp.col * TILE_SIZE + 10),
      'expected flipped left-side lamp night glow centered at drawX + 10',
    );
  });

  it('aligns lounge sofas/chairs around tables with matching seated facing, pose, and side-seating flip', () => {
    const map = buildOfficeMap({targetCols: 60});
    const rightSofa = map.furniture.find((item) => item.id === 'right-sofa');
    const rightPool = map.furniture.find((item) => item.id === 'right-pool-table');
    const ps5Sofa = map.furniture.find((item) => item.id === 'right-mod-0-sofa');
    const ps5Armchair = map.furniture.find((item) => item.id === 'right-mod-0-armchair');
    assert.ok(rightSofa && rightPool && ps5Sofa && ps5Armchair);
    // Top spectator sofa faces down toward the 4x2 pool table below.
    assert.equal(rightSofa.asset, 'SOFA_FRONT');
    assert.equal(ps5Sofa.asset, 'SOFA_BACK');
    assert.equal(ps5Armchair.asset, 'ARMCHAIR_BACK');

    // Seating pose on spectator sofa matches SOFA_FRONT facing down; PS5 SOFA_BACK gets a guaranteed ps5 lounge spot.
    const spectatorPose = getLoungeSeatingPoseAt(map, rightSofa.col, rightSofa.row);
    assert.ok(spectatorPose, 'expected lounge seating pose on right-sofa');
    assert.equal(spectatorPose.facing, 'down');
    assert.equal(spectatorPose.isSofa, true);
    assert.equal(spectatorPose.seatOffsetY, -3);

    const ps5Spot = map.loungeSpots.find((s) => s.col === ps5Sofa.col && s.row === ps5Sofa.row);
    assert.ok(ps5Spot, 'expected ps5 lounge spot on right-mod-0-sofa');
    assert.equal(ps5Spot.facing, 'up');
    assert.equal(ps5Spot.seated, true);
    assert.equal(ps5Spot.seatOffsetY, -2);

    // Meeting room side chairs: left chairs face right (unflipped), right chairs face left (flipped).
    const leftModChairLeft = map.furniture.find((item) => item.id === 'left-mod-0-chair-l2');
    const leftModChairRight = map.furniture.find((item) => item.id === 'left-mod-0-chair-r2');
    assert.ok(leftModChairLeft && leftModChairLeft.asset === 'WOODEN_CHAIR_SIDE');
    assert.ok(leftModChairRight && leftModChairRight.asset === 'WOODEN_CHAIR_SIDE');
    assert.equal(isSideSeatingFlipped(leftModChairLeft, map), false);
    assert.equal(isSideSeatingFlipped(leftModChairRight, map), true);
    const leftModSpot = map.loungeSpots.find(
      (s) => s.col === leftModChairRight.col && s.row === leftModChairRight.row,
    );
    assert.ok(leftModSpot);
    assert.equal(leftModSpot.facing, 'left');
    assert.equal(leftModSpot.seated, true);
    assert.equal(leftModSpot.seatOffsetX, 2);
    assert.equal(leftModSpot.seatOffsetY, -3);

    // Seating an idle agent on the spectator sofa uses seated frame 7, -3px offset, and sorts in front of sofa.
    const sim = new OfficeSimulation(6, 77);
    sim.setTargetCols(60);
    const sofaItem = sim.map.furniture.find((f) => f.id === 'right-sofa')!;
    const agent = resident(sim, 'builder')!;
    agent.seatId = null;
    agent.loungeSpotIndex = null;
    agent.tileCol = sofaItem.col;
    agent.tileRow = sofaItem.row;
    agent.x = (sofaItem.col + 0.5) * TILE_SIZE;
    agent.y = (sofaItem.row + 1) * TILE_SIZE;
    agent.path = [];
    agent.facing = 'down';
    agent.action = 'idle';
    sim.tick(0.05);
    assert.equal(agent.facing, 'down');
    assert.equal(agent.frame, 7, 'idle agent seated on lounge sofa should use seated frame 7');
    assert.equal(getAgentSeatedOffsetY(agent, sim.map), -3, 'sofa seated offset should align agent onto cushion');
    const sofaVisualY = getAgentVisualY(agent, sim.map);
    assert.ok(sofaVisualY < sofaItem.sortY, 'raw visualY is above chair bottom');
    assert.ok(
      resolveAgentSortY(agent, sofaVisualY, sim.map) >= sofaItem.sortY,
      'seated lounge agent sortY must clamp to >= sofa sortY so agent renders in front of sofa',
    );

    // Verify meeting room right-side chair seated agent gets +2px X shift toward backrest and renders in front of chair.
    const sideChair = sim.map.furniture.find((item) => item.id === 'left-mod-0-chair-r2')!;
    const sideSpotIdx = sim.map.loungeSpots.findIndex((s) => s.col === sideChair.col && s.row === sideChair.row);
    assert.ok(sideSpotIdx >= 0);
    agent.loungeSpotIndex = sideSpotIdx;
    agent.tileCol = sideChair.col;
    agent.tileRow = sideChair.row;
    agent.x = (sideChair.col + 0.5) * TILE_SIZE;
    agent.y = (sideChair.row + 1) * TILE_SIZE;
    agent.facing = 'left';
    agent.action = 'read';
    assert.equal(getAgentSeatedOffsetX(agent, sim.map), 2);
    assert.equal(getAgentVisualX(agent, sim.map), agent.x + 2);
    assert.equal(getAgentSeatedOffsetY(agent, sim.map), -3);
    assert.ok(
      resolveAgentSortY(agent, getAgentVisualY(agent, sim.map), sim.map) >= sideChair.sortY,
      'side-chair seated agent must render in front of WOODEN_CHAIR_SIDE',
    );

    // Drag-and-drop directly onto the PS5 SOFA_BACK seats the agent facing up looking at the TV.
    const backSofa = sim.map.furniture.find((item) => item.id === 'right-mod-0-sofa')!;
    const dropX = (backSofa.col + 0.5) * TILE_SIZE;
    const dropY = (backSofa.row + 0.5) * TILE_SIZE;
    assert.equal(sim.startDragAgent(agent.key, agent.x, agent.y), true);
    const dropPreview = sim.updateDragAgent(dropX, dropY);
    assert.ok(dropPreview && dropPreview.kind === 'lounge');
    assert.equal(dropPreview.coord.col, backSofa.col);
    assert.equal(dropPreview.coord.row, backSofa.row);
    const dropped = sim.dropDragAgent(dropX, dropY);
    assert.ok(dropped && dropped.kind === 'lounge');
    assert.equal(agent.tileCol, backSofa.col);
    assert.equal(agent.tileRow, backSofa.row);
    assert.equal(agent.facing, 'up');
    assert.equal(agent.action, 'rest');
    assert.equal(agent.frame, 7);
    assert.equal(getAgentSeatedOffsetX(agent, sim.map), 0);
    assert.equal(getAgentSeatedOffsetY(agent, sim.map), -2);
  });

  it('uses distinct light/dark warm wood and woven rug palettes and renders herringbone, rugs, thresholds, baseboard, wall AO, contact shadows, and side extensions', () => {
    // 1. Verify light and dark palettes are independent and distinct across wood families and all 3 carpets.
    assert.equal(resolveWoodFloorFamily('floor_0'), 'oak');
    assert.equal(resolveWoodFloorFamily('floor_3'), 'honey');
    assert.equal(resolveWoodFloorFamily('floor_6'), 'honey');
    assert.equal(resolveWoodFloorFamily('floor_5'), 'walnut');
    assert.equal(resolveWoodFloorFamily('floor_7'), 'walnut');

    for (const family of ['oak', 'honey', 'walnut'] as const) {
      const lightPal = FLOOR_WOOD_PALETTES.light[family];
      const darkPal = FLOOR_WOOD_PALETTES.dark[family];
      assert.notEqual(lightPal.planks[0], darkPal.planks[0], `${family} light vs dark primary plank must differ`);
      assert.notEqual(lightPal.seam, darkPal.seam, `${family} light vs dark seam must differ`);
    }
    assert.equal(getFloorWoodPalette('floor_0', 'light'), FLOOR_WOOD_PALETTES.light.oak);
    assert.equal(getFloorWoodPalette('floor_5', 'dark'), FLOOR_WOOD_PALETTES.dark.walnut);

    for (const kind of ['carpet_0', 'carpet_1', 'carpet_2'] as const) {
      const lightRug = getCarpetRugPalette(kind, 'light');
      const darkRug = getCarpetRugPalette(kind, 'dark');
      assert.notEqual(lightRug.base, darkRug.base, `${kind} light vs dark base must differ`);
      assert.notEqual(lightRug.trimOuter, darkRug.trimOuter, `${kind} light vs dark trim must differ`);
      assert.equal(CARPET_FALLBACK[kind], CARPET_RUG_PALETTES.light[kind].base);
    }
    assert.equal(FLOOR_FALLBACK.floor_5[0], FLOOR_WOOD_PALETTES.light.walnut.planks[0]);

    // Grounded furniture gets contact shadows while wall-mounted / tabletop items do not.
    assert.equal(hasFloorContactShadow('DESK_FRONT'), true);
    assert.equal(hasFloorContactShadow('SOFA_FRONT'), true);
    assert.equal(hasFloorContactShadow('LARGE_PLANT'), true);
    assert.equal(hasFloorContactShadow('ARCADE'), true);
    assert.equal(hasFloorContactShadow('WHITEBOARD'), false);
    assert.equal(hasFloorContactShadow('PC_FRONT_OFF'), false);
    assert.equal(hasFloorContactShadow('COFFEE'), false);

    const sim = new OfficeSimulation(6, 42);
    // Wide width activates the PS5 TV lounge module so all 3 woven rugs (carpet_0, carpet_1, carpet_2) render.
    sim.setTargetCols(46);
    const transitions = getThresholdTransitions(sim.map);
    assert.equal(transitions.length, 4, 'expected 4 wing-boundary threshold strips');
    assert.deepEqual(
      transitions.map((t) => t.style),
      ['wood', 'brass', 'brass', 'wood'],
    );

    // Populate atlas with mock floor/carpet images to confirm procedural renderer overrides legacy greyscale PNGs.
    const drawnTags: string[] = [];
    const makeMockImg = (tag: string, w = 16, h = 16) =>
      ({naturalWidth: w, naturalHeight: h, __tag: tag}) as unknown as HTMLImageElement;
    const atlas: OfficeImageAtlas = {
      floors: {
        floor_0: makeMockImg('LEGACY_FLOOR_0'),
        floor_3: makeMockImg('LEGACY_FLOOR_3'),
        floor_5: makeMockImg('LEGACY_FLOOR_5'),
        floor_6: makeMockImg('LEGACY_FLOOR_6'),
      } as OfficeImageAtlas['floors'],
      wall: null,
      carpet: null,
      carpets: {
        carpet_0: makeMockImg('LEGACY_CARPET_0'),
        carpet_1: makeMockImg('LEGACY_CARPET_1'),
        carpet_2: makeMockImg('LEGACY_CARPET_2'),
      } as OfficeImageAtlas['carpets'],
      characters: {} as OfficeImageAtlas['characters'],
      characterVariants: {} as OfficeImageAtlas['characterVariants'],
      pet: null,
      pets: {} as OfficeImageAtlas['pets'],
      paper: null,
      furniture: {} as OfficeImageAtlas['furniture'],
      animatedProps: {coffeeMachine: [], arcade: [], serverRack: [], glassPartition: null},
    };

    const rects: Array<{x: number; y: number; w: number; h: number; fillStyle: string}> = [];
    const mockGradient = () => ({addColorStop() {}});
    const mockCtx = {
      canvas: {width: 960, height: 320, parentElement: null},
      imageSmoothingEnabled: false,
      fillStyle: '',
      strokeStyle: '',
      lineWidth: 1,
      globalAlpha: 1,
      globalCompositeOperation: 'source-over',
      font: '',
      textAlign: 'left',
      textBaseline: 'alphabetic',
      save() {},
      restore() {},
      setTransform() {},
      translate() {},
      scale() {},
      fillRect(this: {fillStyle: string}, x: number, y: number, w: number, h: number) {
        rects.push({x, y, w, h, fillStyle: String(this.fillStyle)});
      },
      strokeRect() {},
      beginPath() {},
      arc() {},
      ellipse() {},
      moveTo() {},
      lineTo() {},
      closePath() {},
      fill() {},
      stroke() {},
      setLineDash() {},
      measureText(text: string) {
        return {width: text.length * 6};
      },
      fillText() {},
      drawImage(img: unknown) {
        const tag = (img as {__tag?: string} | null)?.__tag;
        if (tag) drawnTags.push(tag);
      },
      createLinearGradient() {
        return mockGradient();
      },
      createRadialGradient() {
        return mockGradient();
      },
    } as unknown as CanvasRenderingContext2D;

    const ts = sim.map.tileSize;
    const worldW = sim.map.cols * ts;

    for (const theme of ['light', 'dark'] as const) {
      // A. Default viewport width
      rects.length = 0;
      drawnTags.length = 0;
      assert.doesNotThrow(() =>
        renderOfficeCanvas(mockCtx, sim, atlas, {
          zoom: 2,
          panX: 0,
          theme,
          width: 960,
          height: 320,
          dpr: 1,
        }),
      );
      assert.equal(
        drawnTags.some((t) => t.startsWith('LEGACY_FLOOR_') || t.startsWith('LEGACY_CARPET_')),
        false,
        `procedural wood/rug renderer should not draw legacy floor/carpet PNGs (${theme})`,
      );

      const arch = ARCHITECTURAL_PALETTES[theme];
      const oak = FLOOR_WOOD_PALETTES[theme].oak;
      const honey = FLOOR_WOOD_PALETTES[theme].honey;
      const walnut = FLOOR_WOOD_PALETTES[theme].walnut;

      // Oak & honey staggered wood planks drawn
      assert.ok(
        rects.some((r) => oak.planks.includes(r.fillStyle) && r.h === 3),
        `expected oak plank body rect (${theme})`,
      );
      assert.ok(
        rects.some((r) => honey.planks.includes(r.fillStyle) && r.h === 3),
        `expected honey plank body rect (${theme})`,
      );

      // Planner office walnut 4x4 herringbone subcells drawn inside plannerOfficeSpan
      const plannerMinX = sim.map.plannerOfficeSpan.minCol * ts;
      const plannerMaxX = (sim.map.plannerOfficeSpan.maxCol + 1) * ts;
      assert.ok(
        rects.some(
          (r) =>
            walnut.planks.includes(r.fillStyle) &&
            r.w === 4 &&
            r.h === 4 &&
            r.x >= plannerMinX &&
            r.x < plannerMaxX,
        ),
        `expected planner walnut herringbone subcells (${theme})`,
      );

      // All 3 woven area rugs drawn with trim, fringe, and bottom drop shadow
      for (const kind of ['carpet_0', 'carpet_1', 'carpet_2'] as const) {
        const rug = CARPET_RUG_PALETTES[theme][kind];
        assert.ok(
          rects.some((r) => r.fillStyle === rug.base),
          `expected ${kind} base fill (${theme})`,
        );
        assert.ok(
          rects.some((r) => r.fillStyle === rug.trimOuter),
          `expected ${kind} double-line outer trim (${theme})`,
        );
        assert.ok(
          rects.some((r) => r.fillStyle === rug.fringe && r.w === 1 && r.h === 1),
          `expected ${kind} 1px side fringe (${theme})`,
        );
        assert.ok(
          rects.some((r) => r.fillStyle === rug.shadow && r.h === 1),
          `expected ${kind} bottom contact shadow (${theme})`,
        );
      }

      // 2px warm wood baseboard at y = ts * 2 - 2 and 3px wall-base AO on row 2
      assert.ok(
        rects.some((r) => r.x === 0 && r.y === ts * 2 - 2 && r.w === worldW && r.h === 1 && r.fillStyle === arch.baseboardHighlight),
        `expected baseboard top highlight at y=${ts * 2 - 2} (${theme})`,
      );
      assert.ok(
        rects.some((r) => r.x === 0 && r.y === ts * 2 - 1 && r.w === worldW && r.h === 1 && r.fillStyle === arch.baseboardBody),
        `expected baseboard body at y=${ts * 2 - 1} (${theme})`,
      );
      for (let i = 0; i < 3; i++) {
        assert.ok(
          rects.some((r) => r.x === 0 && r.y === ts * 2 + i && r.w === worldW && r.h === 1 && r.fillStyle === arch.wallAoStops[i]),
          `expected row 2 wall AO stop #${i} (${theme})`,
        );
      }

      // 4 wing-boundary threshold strips (2 brass + 2 wood)
      const stripH = (sim.map.rows - 2) * ts;
      for (const tr of transitions) {
        const pal = tr.style === 'brass' ? arch.thresholdBrass : arch.thresholdWood;
        assert.ok(
          rects.some(
            (r) => r.x === tr.col * ts - 1 && r.y === ts * 2 && r.w === 1 && r.h === stripH && r.fillStyle === pal.main,
          ),
          `expected ${tr.style} threshold strip at col=${tr.col} (${theme})`,
        );
      }

      // Grounded furniture contact shadows drawn
      assert.ok(
        rects.some((r) => r.fillStyle === arch.contactShadowInner && r.h === 1),
        `expected grounded furniture inner contact shadow (${theme})`,
      );
      assert.ok(
        rects.some((r) => r.fillStyle === arch.contactShadowOuter && r.h === 1),
        `expected grounded furniture outer contact shadow (${theme})`,
      );

      // B. Ultra-wide viewport triggers drawSideExtensions (negative & right-overflow columns) without throwing
      rects.length = 0;
      const ultraWideW = worldW * 2 + 320;
      assert.doesNotThrow(() =>
        renderOfficeCanvas(mockCtx, sim, atlas, {
          zoom: 2,
          panX: 0,
          theme,
          width: ultraWideW,
          height: 320,
          dpr: 1,
        }),
      );
      assert.ok(
        rects.some((r) => r.x < 0 && honey.planks.includes(r.fillStyle)),
        `expected left side extension honey wood planks at x < 0 (${theme})`,
      );
      assert.ok(
        rects.some((r) => r.x >= worldW && honey.planks.includes(r.fillStyle)),
        `expected right side extension honey wood planks at x >= ${worldW} (${theme})`,
      );
      assert.ok(
        rects.some((r) => r.x < 0 && r.y === ts * 2 - 2 && r.fillStyle === arch.baseboardHighlight),
        `expected side extension baseboard continuity at x < 0 (${theme})`,
      );
    }
  });

  it('renders 2.5D seam-aligned charcoal-aluminum glass partitions in light/dark themes with zero overlap on planner-plant and planner-shelf', () => {
    // 1. Light & dark palettes are independent and distinct.
    const lightGlass = getGlassPartitionPalette('light');
    const darkGlass = getGlassPartitionPalette('dark');
    assert.equal(lightGlass, GLASS_PARTITION_PALETTES.light);
    assert.equal(darkGlass, GLASS_PARTITION_PALETTES.dark);
    assert.notEqual(lightGlass.frameMain, darkGlass.frameMain);
    assert.notEqual(lightGlass.glassBody, darkGlass.glassBody);
    assert.notEqual(lightGlass.floorShadow, darkGlass.floorShadow);

    // 2. Verify exact 4px seam-aligned bounds and zero furniture overlap across default & wide layouts.
    for (const targetCols of [undefined, 60]) {
      const map = buildOfficeMap(targetCols ? {targetCols} : {});
      const ts = map.tileSize;
      const leftSpan = map.glassPartitions.find((s) => s.edge === 'left');
      const rightSpan = map.glassPartitions.find((s) => s.edge === 'right');
      const plant = map.furniture.find((f) => f.id === 'planner-plant');
      const desk = map.furniture.find((f) => f.id === 'planner-desk');
      const whiteboard = map.furniture.find((f) => f.id === 'planner-whiteboard');
      const reviewerBin = map.furniture.find((f) => f.id === 'reviewer-bin');
      assert.ok(leftSpan && rightSpan && plant && desk && whiteboard && reviewerBin);

      const leftBounds = getGlassPartitionBounds(leftSpan, ts);
      const rightBounds = getGlassPartitionBounds(rightSpan, ts);

      // Left partition: seamX = span.col * ts, body occupies [seamX - 3, seamX] (4px wide).
      assert.equal(leftBounds.seamX, leftSpan.col * ts);
      assert.equal(leftBounds.width, 4);
      assert.equal(leftBounds.x, leftBounds.seamX - 3);
      assert.equal(leftBounds.rightX, leftBounds.seamX);
      assert.equal(leftBounds.topY, 20);
      assert.equal(leftBounds.bottomY, (leftSpan.maxRow + 1) * ts);

      // Right partition: seamX = (span.col + 1) * ts, body occupies [seamX, seamX + 3] (4px wide).
      assert.equal(rightBounds.seamX, (rightSpan.col + 1) * ts);
      assert.equal(rightBounds.width, 4);
      assert.equal(rightBounds.x, rightBounds.seamX);
      assert.equal(rightBounds.rightX, rightBounds.seamX + 3);
      assert.equal(rightBounds.topY, 20);
      assert.equal(rightBounds.bottomY, (rightSpan.maxRow + 1) * ts);

      // Furniture horizontal offsets: +2px for planner-plant, 0px for whiteboard / desk / bin.
      assert.equal(getFurnitureDrawOffsetX(plant), 2);
      assert.equal(getFurnitureDrawOffsetX(whiteboard), 0);
      assert.equal(getFurnitureDrawOffsetX(desk), 0);
      assert.equal(getFurnitureDrawOffsetX(reviewerBin), 0);

      // planner-plant shifted +2px: clear of left glass body & its 1px floor shadow, and does not encroach on desk art (+2px).
      const plantLeft = plant.col * ts + getFurnitureDrawOffsetX(plant);
      const plantRight = plantLeft + plant.w * ts - 1;
      const leftShadowX = leftBounds.x + leftBounds.width;
      const deskVisualLeft = desk.col * ts + 2;
      assert.ok(
        leftBounds.rightX < plantLeft && leftShadowX < plantLeft,
        `left glass [${leftBounds.x}..${leftBounds.rightX}] + shadow(${leftShadowX}) must stay clear of planner-plant(${plantLeft})`,
      );
      assert.ok(
        plantRight < deskVisualLeft,
        `shifted planner-plant right(${plantRight}) must not encroach on planner-desk visual start(${deskVisualLeft})`,
      );

      // reviewer-bin art ends at local x=12, staying strictly to the left of leftBounds.x.
      const binVisualRight = reviewerBin.col * ts + 12;
      assert.ok(
        binVisualRight < leftBounds.x,
        `reviewer-bin right(${binVisualRight}) must not overlap left glass(${leftBounds.x})`,
      );

      // planner-whiteboard stays strictly to the left of right glass [seamX, seamX + 3].
      const whiteboardRight = (whiteboard.col + whiteboard.w) * ts - 1 + getFurnitureDrawOffsetX(whiteboard);
      assert.ok(
        whiteboardRight < rightBounds.x,
        `planner-whiteboard right(${whiteboardRight}) must not overlap right glass(${rightBounds.x})`,
      );
    }

    // 3. Render in light & dark themes with a mock legacy glassPartition sprite and verify procedural 2.5D rendering.
    const sim = new OfficeSimulation(6, 99);
    const ts = sim.map.tileSize;
    const leftSpan = sim.map.glassPartitions.find((s) => s.edge === 'left')!;
    const rightSpan = sim.map.glassPartitions.find((s) => s.edge === 'right')!;
    const leftBounds = getGlassPartitionBounds(leftSpan, ts);
    const rightBounds = getGlassPartitionBounds(rightSpan, ts);
    const plant = sim.map.furniture.find((f) => f.id === 'planner-plant')!;
    const whiteboard = sim.map.furniture.find((f) => f.id === 'planner-whiteboard')!;

    const makeMockImg = (tag: string, w = 16, h = 16) =>
      ({naturalWidth: w, naturalHeight: h, __tag: tag}) as unknown as HTMLImageElement;
    const furnitureImgs = {
      PLANT_2: makeMockImg('PLANT_2', 16, 32),
      WHITEBOARD: makeMockImg('WHITEBOARD', 32, 32),
    } as unknown as Record<OfficeFurnitureAsset, HTMLImageElement | null>;
    const atlas: OfficeImageAtlas = {
      floors: {} as OfficeImageAtlas['floors'],
      wall: null,
      carpet: null,
      carpets: {} as OfficeImageAtlas['carpets'],
      characters: {} as OfficeImageAtlas['characters'],
      characterVariants: {} as OfficeImageAtlas['characterVariants'],
      pet: null,
      pets: {} as OfficeImageAtlas['pets'],
      paper: null,
      furniture: furnitureImgs,
      animatedProps: {
        coffeeMachine: [],
        arcade: [],
        serverRack: [],
        glassPartition: makeMockImg('LEGACY_GLASS_PARTITION', 16, 16),
      },
    };

    const rects: Array<{x: number; y: number; w: number; h: number; fillStyle: string}> = [];
    const imageDraws: Array<{tag: string; x: number; y: number}> = [];
    const mockGradient = () => ({addColorStop() {}});
    const mockCtx = {
      canvas: {width: 960, height: 320, parentElement: null},
      imageSmoothingEnabled: false,
      fillStyle: '',
      strokeStyle: '',
      lineWidth: 1,
      globalAlpha: 1,
      globalCompositeOperation: 'source-over',
      font: '',
      textAlign: 'left',
      textBaseline: 'alphabetic',
      save() {},
      restore() {},
      setTransform() {},
      translate() {},
      scale() {},
      fillRect(this: {fillStyle: string}, x: number, y: number, w: number, h: number) {
        rects.push({x, y, w, h, fillStyle: String(this.fillStyle)});
      },
      strokeRect() {},
      beginPath() {},
      arc() {},
      ellipse() {},
      moveTo() {},
      lineTo() {},
      closePath() {},
      fill() {},
      stroke() {},
      setLineDash() {},
      measureText(text: string) {
        return {width: text.length * 6};
      },
      fillText() {},
      drawImage(img: unknown, dx: number, dy: number) {
        const tag = (img as {__tag?: string} | null)?.__tag;
        if (tag) imageDraws.push({tag, x: dx, y: dy});
      },
      createLinearGradient() {
        return mockGradient();
      },
      createRadialGradient() {
        return mockGradient();
      },
    } as unknown as CanvasRenderingContext2D;

    for (const theme of ['light', 'dark'] as const) {
      rects.length = 0;
      imageDraws.length = 0;
      assert.doesNotThrow(() =>
        renderOfficeCanvas(mockCtx, sim, atlas, {
          zoom: 2,
          panX: 0,
          theme,
          width: 960,
          height: 320,
          dpr: 1,
        }),
      );

      // Must NOT draw legacy 16x16 glass_partition.png tile.
      assert.equal(
        imageDraws.some((d) => d.tag === 'LEGACY_GLASS_PARTITION'),
        false,
        `procedural glass renderer must not draw legacy glass_partition.png (${theme})`,
      );

      // planner-plant draws shifted +2px right; planner-whiteboard stays at unshifted col*ts.
      assert.ok(
        imageDraws.some((d) => d.tag === 'PLANT_2' && d.x === plant.col * ts + 2),
        `expected planner-plant drawn at col*16+2 (${theme})`,
      );
      assert.ok(
        imageDraws.some((d) => d.tag === 'WHITEBOARD' && d.x === whiteboard.col * ts),
        `expected planner-whiteboard drawn at col*16 (${theme})`,
      );

      const pal = getGlassPartitionPalette(theme);
      for (const bounds of [leftBounds, rightBounds]) {
        // Back-wall anchor cap above baseboard (y = 20).
        assert.ok(
          rects.some(
            (r) =>
              r.x === bounds.x &&
              r.y === bounds.topY &&
              r.w === bounds.width &&
              r.h === 1 &&
              r.fillStyle === pal.frameOuter,
          ),
          `expected wall-anchor cap at x=${bounds.x}, y=${bounds.topY} (${theme})`,
        );

        // Continuous translucent cool-cyan glass core inside rows 2..4.
        assert.ok(
          rects.some(
            (r) =>
              r.x === bounds.x + 1 &&
              r.y === 2 * ts &&
              r.w === 1 &&
              r.h === ts &&
              r.fillStyle === pal.glassBody,
          ),
          `expected translucent glass core at x=${bounds.x + 1} (${theme})`,
        );

        // Faint micro-clip at tile seam (row 3).
        assert.ok(
          rects.some(
            (r) =>
              r.x === bounds.x + 1 &&
              r.y === 3 * ts &&
              r.w === 2 &&
              r.h === 1 &&
              r.fillStyle === pal.jointClip,
          ),
          `expected faint micro-clip at seam row 3 (${theme})`,
        );

        // Front end-post base contact shadow at y = 95 (right above row 6..7 doorway y = 96).
        assert.ok(
          rects.some(
            (r) =>
              r.x === bounds.x &&
              r.y === bounds.bottomY - 1 &&
              r.w === bounds.width &&
              r.h === 1 &&
              r.fillStyle === pal.postBaseShadow,
          ),
          `expected end-post base contact shadow at y=${bounds.bottomY - 1} (${theme})`,
        );

        // Soft 1px ground shadow beside partition, never intruding past row 5 doorway line.
        assert.ok(
          rects.some(
            (r) =>
              r.x === bounds.x + bounds.width &&
              r.y === 2 * ts &&
              r.w === 1 &&
              r.h === ts &&
              r.fillStyle === pal.floorShadow,
          ),
          `expected 1px floor shadow at x=${bounds.x + bounds.width} (${theme})`,
        );
        assert.equal(
          rects.some(
            (r) =>
              r.x >= bounds.x &&
              r.x <= bounds.x + bounds.width &&
              r.y >= bounds.bottomY &&
              (r.fillStyle === pal.frameOuter ||
                r.fillStyle === pal.glassBody ||
                r.fillStyle === pal.postBaseShadow),
          ),
          false,
          `glass partition must not intrude into row 6..7 doorway y >= ${bounds.bottomY} (${theme})`,
        );
      }
    }
  });

  it('upgrades exterior windows to single-pane charcoal-aluminum panoramic glass and auto-merges adjacent windows', () => {
    // 1. Light & dark aluminum frame palettes share the charcoal-aluminum language with glass partitions.
    for (const theme of ['light', 'dark'] as const) {
      const winPal = getWindowFramePalette(theme);
      const glassPal = getGlassPartitionPalette(theme);
      assert.equal(winPal, WINDOW_FRAME_PALETTES[theme]);
      assert.equal(winPal.frameOuter, glassPal.frameOuter);
      assert.equal(winPal.frameInner, glassPal.frameMain);
    }
    assert.notEqual(WINDOW_FRAME_PALETTES.light.frameInner, WINDOW_FRAME_PALETTES.dark.frameInner);
    assert.notEqual(WINDOW_FRAME_PALETTES.light.sillTop, WINDOW_FRAME_PALETTES.dark.sillTop);

    // 2. Paired panoramic windows in planner office & right work wing (default layout) + standalone window check.
    const defaultMap = buildOfficeMap({mode: 'serial', requiredSeats: 6});
    const plannerWinA = defaultMap.furniture.find((item) => item.id === 'planner-window-a');
    const plannerWinB = defaultMap.furniture.find((item) => item.id === 'planner-window-b');
    const rightWinA = defaultMap.furniture.find((item) => item.id === 'right-work-window-a');
    const rightWinB = defaultMap.furniture.find((item) => item.id === 'right-work-window-b');
    const leftWorkWinA = defaultMap.furniture.find((item) => item.id === 'left-work-window-a');
    const whiteboard = defaultMap.furniture.find((item) => item.asset === 'WHITEBOARD');
    assert.ok(plannerWinA && plannerWinB && rightWinA && rightWinB && leftWorkWinA && whiteboard);

    assert.deepEqual(getWindowAdjacency(whiteboard, defaultMap), {left: false, right: false});
    assert.deepEqual(getWindowAdjacency(leftWorkWinA, defaultMap), {left: false, right: false});
    assert.deepEqual(getWindowGlassRect(leftWorkWinA, defaultMap), {x: 2, y: 2, w: 28, h: 27});

    assert.deepEqual(getWindowAdjacency(plannerWinA, defaultMap), {left: false, right: true});
    assert.deepEqual(getWindowGlassRect(plannerWinA, defaultMap), {x: 2, y: 2, w: 29, h: 27});
    assert.deepEqual(getWindowAdjacency(plannerWinB, defaultMap), {left: true, right: false});
    assert.deepEqual(getWindowGlassRect(plannerWinB, defaultMap), {x: 0, y: 2, w: 30, h: 27});

    assert.deepEqual(getWindowAdjacency(rightWinA, defaultMap), {left: false, right: true});
    assert.deepEqual(getWindowGlassRect(rightWinA, defaultMap), {x: 2, y: 2, w: 29, h: 27});

    assert.deepEqual(getWindowAdjacency(rightWinB, defaultMap), {left: true, right: false});
    assert.deepEqual(getWindowGlassRect(rightWinB, defaultMap), {x: 0, y: 2, w: 30, h: 27});

    // 3. Wide map (targetCols=60) fillWallGaps continuous windows + middle window in a 3-window run.
    const wideMap = buildOfficeMap({mode: 'serial', requiredSeats: 6, targetCols: 60});
    const wideWindows = wideMap.furniture.filter(
      (item) => item.asset === 'WINDOW_DAY' || item.asset === 'WINDOW_NIGHT',
    );
    const wideJoinedLeft = wideWindows.filter((w) => getWindowAdjacency(w, wideMap).right && !getWindowAdjacency(w, wideMap).left);
    const wideJoinedRight = wideWindows.filter((w) => getWindowAdjacency(w, wideMap).left && !getWindowAdjacency(w, wideMap).right);
    assert.ok(wideJoinedLeft.length >= 2, 'expected right-work and planner pairs plus wide joined window runs');
    assert.equal(wideJoinedLeft.length, wideJoinedRight.length, 'every joined window run must have matching left/right ends');
    for (const w of wideWindows) {
      const adj = getWindowAdjacency(w, wideMap);
      const rect = getWindowGlassRect(w, wideMap);
      assert.equal(rect.y, 2);
      assert.equal(rect.h, 27);
      assert.equal(rect.x, adj.left ? 0 : 2);
      assert.equal(rect.x + rect.w, adj.right ? 31 : 30);
    }

    // Synthetic 3-window run verifies middle window extends across x in [0, 30] (w=31, leaving x=31 seam).
    const middleMap = {
      ...defaultMap,
      furniture: [
        ...defaultMap.furniture.filter((f) => f.id !== 'right-work-window-a' && f.id !== 'right-work-window-b'),
        {...rightWinA, id: 'triple-0', col: 10},
        {...rightWinA, id: 'triple-1', col: 12},
        {...rightWinA, id: 'triple-2', col: 14},
      ],
    };
    const tripleMid = middleMap.furniture.find((f) => f.id === 'triple-1')!;
    assert.deepEqual(getWindowAdjacency(tripleMid, middleMap), {left: true, right: true});
    assert.deepEqual(getWindowGlassRect(tripleMid, middleMap), {x: 0, y: 2, w: 31, h: 27});

    // 4. Render full office canvas in both light & dark themes (default & wide) and inspect frame/glass/sunlight geometry.
    const sim = new OfficeSimulation(6, 123);
    const ts = sim.map.tileSize;
    const pWin = sim.map.furniture.find((item) => item.id === 'planner-window-a')!;
    const sWin = sim.map.furniture.find((item) => item.id === 'left-work-window-a')!;
    const rwA = sim.map.furniture.find((item) => item.id === 'right-work-window-a')!;
    const rwB = sim.map.furniture.find((item) => item.id === 'right-work-window-b')!;

    const atlas: OfficeImageAtlas = {
      floors: {} as OfficeImageAtlas['floors'],
      wall: null,
      carpet: null,
      carpets: {} as OfficeImageAtlas['carpets'],
      characters: {} as OfficeImageAtlas['characters'],
      characterVariants: {} as OfficeImageAtlas['characterVariants'],
      pet: null,
      pets: {} as OfficeImageAtlas['pets'],
      paper: null,
      furniture: {} as OfficeImageAtlas['furniture'],
      animatedProps: {coffeeMachine: [], arcade: [], serverRack: [], glassPartition: null},
    };

    const rects: Array<{x: number; y: number; w: number; h: number; fillStyle: string}> = [];
    const sunlightPolys: Array<{points: Array<{x: number; y: number}>; fillStyle: string}> = [];
    let currentPath: Array<{x: number; y: number}> = [];
    const mockGradient = () => ({addColorStop() {}});
    const mockCtx = {
      canvas: {width: 1120, height: 320, parentElement: null},
      imageSmoothingEnabled: false,
      fillStyle: '',
      strokeStyle: '',
      lineWidth: 1,
      globalAlpha: 1,
      globalCompositeOperation: 'source-over',
      font: '',
      textAlign: 'left',
      textBaseline: 'alphabetic',
      save() {},
      restore() {},
      setTransform() {},
      translate() {},
      scale() {},
      fillRect(this: {fillStyle: string}, x: number, y: number, w: number, h: number) {
        rects.push({x, y, w, h, fillStyle: String(this.fillStyle)});
      },
      strokeRect() {},
      beginPath() {
        currentPath = [];
      },
      arc() {},
      ellipse() {},
      moveTo(x: number, y: number) {
        currentPath.push({x, y});
      },
      lineTo(x: number, y: number) {
        currentPath.push({x, y});
      },
      closePath() {},
      fill(this: {fillStyle: string}) {
        if (String(this.fillStyle) === 'rgba(255, 245, 200, 0.30)' && currentPath.length >= 4) {
          sunlightPolys.push({points: [...currentPath], fillStyle: String(this.fillStyle)});
        }
      },
      stroke() {},
      setLineDash() {},
      measureText(text: string) {
        return {width: text.length * 6};
      },
      fillText() {},
      drawImage() {},
      createLinearGradient() {
        return mockGradient();
      },
      createRadialGradient() {
        return mockGradient();
      },
    } as unknown as CanvasRenderingContext2D;

    const legacyWoodColors = new Set(['#a8703a', '#663e20', '#d6a868', '#2a1810']);

    for (const theme of ['light', 'dark'] as const) {
      rects.length = 0;
      sunlightPolys.length = 0;
      sim.simTime = 3.5;
      assert.doesNotThrow(() =>
        renderOfficeCanvas(mockCtx, sim, atlas, {
          zoom: 2,
          panX: 0,
          theme,
          width: 1120,
          height: 320,
          dpr: 1,
        }),
      );

      const pal = getWindowFramePalette(theme);
      const pX = pWin.col * ts;
      const pY = pWin.row * ts;
      const sX = sWin.col * ts;
      const sY = sWin.row * ts;

      // Standalone left-work-window-a: single 28px-wide sky bands covering y=2..28 without any cross mullion.
      const standaloneRects = rects.filter(
        (r) => r.x >= sX && r.x < sX + 32 && r.y >= sY && r.y < sY + 32,
      );
      assert.ok(
        standaloneRects.some((r) => r.x === sX + 2 && r.y === sY + 2 && r.w === 28 && r.h === 5),
        `expected top 28px single-pane sky band on left-work-window-a (${theme})`,
      );
      assert.ok(
        standaloneRects.some((r) => r.x === sX + 2 && r.y === sY + 12 && r.w === 28 && r.h === 5),
        `expected middle sky band crossing former y=15..16 cross bar on left-work-window-a (${theme})`,
      );
      assert.equal(
        standaloneRects.some((r) => legacyWoodColors.has(r.fillStyle)),
        false,
        `legacy brown wood frame colors must not appear on left-work-window-a (${theme})`,
      );
      assert.equal(
        standaloneRects.some(
          (r) =>
            (r.x === sX + 15 && r.w === 2 && r.h >= 24) ||
            (r.y === sY + 15 && r.h === 2 && r.w >= 24),
        ),
        false,
        `4-pane cross mullion must not exist on left-work-window-a (${theme})`,
      );
      // Slim 2px aluminum frame, 1px top overhang shadow, 1px interior sill, and diagonal glass sheen.
      assert.ok(
        standaloneRects.some((r) => r.x === sX && r.y === sY && r.w === 32 && r.h === 1 && r.fillStyle === pal.frameOuter),
        `expected top outer aluminum frame (${theme})`,
      );
      assert.ok(
        standaloneRects.some((r) => r.x === sX + 2 && r.y === sY + 2 && r.w === 28 && r.h === 1 && r.fillStyle === pal.innerTopShadow),
        `expected 1px recessed inner top shadow (${theme})`,
      );
      assert.ok(
        standaloneRects.some((r) => r.x === sX + 2 && r.y === sY + 29 && r.w === 28 && r.h === 1 && r.fillStyle === pal.sillTop),
        `expected 1px slim interior sill at y=29 (${theme})`,
      );
      assert.ok(
        standaloneRects.some((r) => r.fillStyle === pal.glassSheenPrimary && r.w === 1 && r.h === 1),
        `expected diagonal glass sheen on left-work-window-a (${theme})`,
      );

      // Dark theme keeps the crescent moon in planner-window-a upper-right sky.
      const plannerRects = rects.filter(
        (r) => r.x >= pX && r.x < pX + 32 && r.y >= pY && r.y < pY + 32,
      );
      if (theme === 'dark') {
        assert.ok(
          plannerRects.some((r) => r.x === pX + 21 && r.y === pY + 7 && r.fillStyle === '#fffbeb'),
          'expected crescent moon pixel in planner-window-a in dark theme',
        );
      }

      // Paired right-work-window-a & right-work-window-b merge into a single 1px vertical seam at rwA + 31.
      const aX = rwA.col * ts;
      const bX = rwB.col * ts;
      assert.equal(aX + 32, bX);
      assert.ok(
        rects.some((r) => r.x === aX + 2 && r.y === 2 && r.w === 29 && r.h === 5),
        `expected right-work-window-a glass extended to x=30 (w=29) (${theme})`,
      );
      assert.ok(
        rects.some((r) => r.x === bX && r.y === 2 && r.w === 30 && r.h === 5),
        `expected right-work-window-b glass extended to x=0 (w=30) (${theme})`,
      );
      assert.ok(
        rects.some(
          (r) =>
            r.x === aX + 31 &&
            r.y === 2 &&
            r.w === 1 &&
            r.h === 27 &&
            r.fillStyle === pal.mullionSeam,
        ),
        `expected single 1px architectural seam between right-work-window-a/b (${theme})`,
      );
      // No double outer jamb at the shared boundary (bX has no frameOuter vertical jamb).
      assert.equal(
        rects.some((r) => r.x === bX && r.y === 0 && r.w === 1 && r.h === 32 && r.fillStyle === pal.frameOuter),
        false,
        `right-work-window-b must omit left outer vertical jamb when joined (${theme})`,
      );

      // Light theme merges adjacent right-work windows into one seamless sunlight trapezoid spanning both windows.
      if (theme === 'light') {
        const mergedSunlight = sunlightPolys.filter(
          (poly) => poly.points[0].x === aX + 2 && poly.points[1].x === bX + 32 - 2,
        );
        assert.equal(
          mergedSunlight.length,
          1,
          'expected paired right-work windows to emit one unified 60px-top sunlight shaft',
        );
        assert.equal(
          sunlightPolys.some((poly) => poly.points[0].x === bX + 2),
          false,
          'right-work-window-b should not emit a separate overlapping sunlight shaft',
        );
      }
    }

    // Wide map render also completes cleanly in both light & dark themes.
    sim.setTargetCols(60);
    for (const theme of ['light', 'dark'] as const) {
      assert.doesNotThrow(() =>
        renderOfficeCanvas(mockCtx, sim, atlas, {
          zoom: 2,
          panX: 0,
          theme,
          width: 1120,
          height: 320,
          dpr: 1,
        }),
      );
    }
  });

  it('repaints live local-time clock hands and renders CLOCK cleanly in light and dark themes', () => {
    const rects: Array<{x: number; y: number; w: number; h: number; fillStyle: string}> = [];
    const mockGradient = () => ({addColorStop() {}});
    const mockCtx = {
      canvas: {width: 960, height: 320, parentElement: null},
      imageSmoothingEnabled: false,
      fillStyle: '',
      strokeStyle: '',
      lineWidth: 1,
      globalAlpha: 1,
      globalCompositeOperation: 'source-over',
      font: '',
      textAlign: 'left',
      textBaseline: 'alphabetic',
      save() {},
      restore() {},
      setTransform() {},
      translate() {},
      scale() {},
      fillRect(this: {fillStyle: string}, x: number, y: number, w: number, h: number) {
        rects.push({x, y, w, h, fillStyle: String(this.fillStyle)});
      },
      strokeRect() {},
      beginPath() {},
      arc() {},
      ellipse() {},
      moveTo() {},
      lineTo() {},
      closePath() {},
      fill() {},
      stroke() {},
      setLineDash() {},
      measureText(text: string) {
        return {width: text.length * 6};
      },
      fillText() {},
      drawImage() {},
      createLinearGradient() {
        return mockGradient();
      },
      createRadialGradient() {
        return mockGradient();
      },
    } as unknown as CanvasRenderingContext2D;

    const noon = new Date(2026, 0, 1, 12, 0, 0);
    const threeThirty = new Date(2026, 0, 1, 15, 30, 0);

    drawLiveClockHands(mockCtx, 100, 0, noon);
    assert.ok(
      rects.some((r) => r.fillStyle === '#f8f5ee'),
      'expected circular dial background repaint',
    );
    assert.ok(
      rects.some((r) => r.x === 107 && r.y === 15 && r.fillStyle === '#dc2626'),
      'expected 1px center pivot pin at (drawX+7, drawY+15)',
    );
    const noonHands = rects.filter((r) => r.fillStyle === '#1e293b');
    assert.ok(noonHands.length > 0, 'expected hour/minute hand pixels at 12:00');
    assert.ok(
      noonHands.every((r) => r.y <= 15),
      'at 12:00 both hands must point upward (y <= 15)',
    );

    rects.length = 0;
    drawLiveClockHands(mockCtx, 100, 0, threeThirty);
    const threeThirtyHands = rects.filter((r) => r.fillStyle === '#1e293b');
    assert.ok(
      threeThirtyHands.some((r) => r.y > 15),
      'at 15:30 minute hand must extend downward (y > 15)',
    );
    assert.ok(
      threeThirtyHands.some((r) => r.x > 107),
      'at 15:30 hour hand must extend rightward (x > drawX+7)',
    );

    // Full renderOfficeCanvas executes live clock path cleanly in both light and dark themes.
    const sim = new OfficeSimulation(6, 12);
    const clockItem = sim.map.furniture.find((item) => item.asset === 'CLOCK');
    assert.ok(clockItem, 'expected wall CLOCK in office map');
    const atlas: OfficeImageAtlas = {
      floors: {} as OfficeImageAtlas['floors'],
      wall: null,
      carpet: null,
      carpets: {} as OfficeImageAtlas['carpets'],
      characters: {} as OfficeImageAtlas['characters'],
      characterVariants: {} as OfficeImageAtlas['characterVariants'],
      pet: null,
      pets: {} as OfficeImageAtlas['pets'],
      paper: null,
      furniture: {} as OfficeImageAtlas['furniture'],
      animatedProps: {coffeeMachine: [], arcade: [], serverRack: [], glassPartition: null},
    };
    for (const theme of ['light', 'dark'] as const) {
      rects.length = 0;
      assert.doesNotThrow(() =>
        renderOfficeCanvas(mockCtx, sim, atlas, {
          zoom: 2,
          panX: 0,
          theme,
          width: 960,
          height: 320,
          dpr: 1,
        }),
      );
      assert.ok(
        rects.some(
          (r) => r.x === clockItem.col * TILE_SIZE + 7 && r.y === clockItem.row * TILE_SIZE + 15 && r.fillStyle === '#dc2626',
        ),
        `expected live clock pivot rendered in ${theme} theme`,
      );
    }
  });
});

describe('office i18n and ambientActivityKey state machine', () => {
  it('runs whiteboard and pet_cat arrival transitions under en locale and updates text live on locale switch', () => {
    try {
      setUiLocale('en', null);
      const sim = new OfficeSimulation(6, 99);
      sim.syncTasks(
        [
          officeTask({key: 'idle-wb', taskId: 'W1', status: 'completed', role: 'scout'}),
          officeTask({key: 'idle-pet', taskId: 'P1', status: 'completed', role: 'planner'}),
          officeTask({key: 'custom-role', taskId: 'C1', status: 'running', role: 'builder', roleLabel: 'Custom Squad'}),
        ],
        {resetAnimations: true},
      );

      const wbAgent = sim.agents.get('idle-wb')!;
      const petAgent = sim.agents.get('idle-pet')!;
      const customAgent = sim.agents.get('custom-role')!;

      assert.equal(wbAgent.roleLabel, 'Scout');
      assert.equal(petAgent.roleLabel, 'Architect');
      assert.equal(customAgent.roleLabel, 'Custom Squad');

      if (wbAgent.seatId !== null) {
        assert.equal(wbAgent.ambientActivityKey, 'standby');
        assert.equal(wbAgent.ambientActivity, 'Standing by at desk');
      }

      // 1. Arrival at whiteboard under 'en' must transition via ambientActivityKey === 'whiteboard'.
      wbAgent.seatId = null;
      wbAgent.loungeSpotIndex = null;
      wbAgent.scriptLock = 'none';
      wbAgent.ambientActivityKey = 'whiteboard';
      wbAgent.ambientActivityParams = undefined;
      wbAgent.action = 'walk';
      wbAgent.facing = 'down';
      wbAgent.path = [{col: wbAgent.tileCol, row: wbAgent.tileRow}];
      sim.tick(0.1);
      assert.equal(wbAgent.action, 'read');
      assert.equal(wbAgent.facing, 'up');
      assert.equal(wbAgent.ambientActivity, 'Brainstorming at whiteboard');

      // 2. Arrival at pet under 'en' must transition via ambientActivityKey === 'pet_cat'.
      petAgent.seatId = null;
      petAgent.loungeSpotIndex = null;
      petAgent.scriptLock = 'none';
      petAgent.ambientActivityKey = 'pet_cat';
      petAgent.ambientActivityParams = undefined;
      petAgent.action = 'walk';
      petAgent.facing = 'up';
      petAgent.path = [{col: petAgent.tileCol, row: petAgent.tileRow}];
      sim.tick(0.1);
      assert.equal(petAgent.action, 'read');
      assert.equal(petAgent.facing, 'down');
      assert.equal(petAgent.ambientActivity, 'Petting the cat');

      // 3. Drag-and-drop produces English drop hints and compact English bubbles.
      const wb = sim.map.furniture.find((item) => item.asset === 'WHITEBOARD')!;
      const wbWx = (wb.col + wb.w / 2) * TILE_SIZE;
      const wbWy = (wb.row + wb.h) * TILE_SIZE;
      sim.startDragAgent('idle-wb', wbWx, wbWy);
      const wbDrop = sim.dropDragAgent(wbWx, wbWy);
      assert.equal(wbDrop?.kind, 'whiteboard');
      assert.equal(wbDrop?.label, 'Sketch on whiteboard');
      assert.equal(wbAgent.ambientActivityKey, 'whiteboard');
      assert.equal(wbAgent.ambientActivity, 'Brainstorming at whiteboard');
      assert.equal(wbAgent.bubble?.text, '💡 Ideas');

      const pet = sim.pets[0];
      sim.startDragAgent('idle-pet', pet.x, pet.y - 6);
      const petDrop = sim.dropDragAgent(pet.x, pet.y - 6);
      assert.equal(petDrop?.kind, 'pet');
      assert.equal(petDrop?.label, `Pet ${pet.name}`);
      assert.equal(petAgent.ambientActivityKey, 'pet_cat');
      assert.equal(petAgent.ambientActivity, 'Petting the cat');
      assert.equal(petAgent.bubble?.text, '♥ Petting');

      // 4. Live locale switch to zh-CN updates ambientActivity and roleLabel immediately without rebuilding sim.
      assert.equal(
        formatAmbientActivity('goto_chat', {targetRole: 'builder', targetLabel: 'Builder'}),
        'Heading to chat with Builder',
      );
      setUiLocale('zh-CN', null);
      assert.equal(wbAgent.ambientActivity, '正在白板前思考');
      assert.equal(petAgent.ambientActivity, '正在撸猫');
      assert.equal(wbAgent.roleLabel, '代码摸底员');
      assert.equal(petAgent.roleLabel, '技术架构师');
      assert.equal(customAgent.roleLabel, 'Custom Squad');
      assert.equal(
        formatAmbientActivity('goto_chat', {targetRole: 'builder', targetLabel: 'Builder'}),
        '去找一线搬砖侠聊聊',
      );
    } finally {
      setUiLocale('zh-CN', null);
    }
  });

  it('switches office drawer chrome and canvas compact labels between en and zh-CN', async () => {
    const prevDocument = (globalThis as Record<string, unknown>).document;
    const prevWindow = (globalThis as Record<string, unknown>).window;
    const prevRAF = (globalThis as Record<string, unknown>).requestAnimationFrame;
    const prevCAF = (globalThis as Record<string, unknown>).cancelAnimationFrame;
    const dom = parseHTML('<!doctype html><html><body></body></html>');
    const doc = dom.document as unknown as Document;
    const win = dom.window as unknown as Window & typeof globalThis;

    const officeDir = path.dirname(fileURLToPath(import.meta.url));
    const built = await esbuild.build({
      stdin: {
        contents: `
          export {createOfficeDrawer} from './drawer.ts';
          export {setUiLocale} from '../i18n/index.ts';
        `,
        resolveDir: officeDir,
        loader: 'ts',
      },
      bundle: true,
      write: false,
      format: 'esm',
      loader: {'.png': 'text'},
      treeShaking: true,
      logLevel: 'silent',
    });
    const modUrl = `data:text/javascript;base64,${Buffer.from(built.outputFiles[0].text, 'utf8').toString('base64')}`;
    const drawerMod = (await import(modUrl)) as {
      createOfficeDrawer: typeof import('./drawer.ts').createOfficeDrawer;
      setUiLocale: typeof setUiLocale;
    };

    try {
      Object.defineProperty(globalThis, 'document', {value: doc, configurable: true, writable: true});
      Object.defineProperty(globalThis, 'window', {value: win, configurable: true, writable: true});
      Object.defineProperty(globalThis, 'requestAnimationFrame', {
        value: () => 0,
        configurable: true,
        writable: true,
      });
      Object.defineProperty(globalThis, 'cancelAnimationFrame', {
        value: () => undefined,
        configurable: true,
        writable: true,
      });

      drawerMod.setUiLocale('en', doc);
      const drawer = drawerMod.createOfficeDrawer({
        open: false,
        dock: 'top',
        height: 220,
        scope: 'run',
        showExternal: false,
        theme: 'dark',
        fpsMode: 'static',
        onPrefsChange: () => undefined,
        onSelectTask: () => undefined,
      });

      assert.equal(drawer.element.getAttribute('aria-label'), 'Pixel Office');
      const enText = drawer.element.textContent || '';
      assert.ok(enText.includes('Current Run'), `expected Current Run in drawer text: ${enText}`);
      assert.ok(enText.includes('Global'), `expected Global in drawer text: ${enText}`);
      assert.ok(enText.includes('External'), `expected External in drawer text: ${enText}`);
      assert.ok(enText.includes('Collapse'), `expected Collapse in drawer text: ${enText}`);
      assert.ok(enText.includes('Expand'), `expected Expand in drawer text: ${enText}`);
      assert.ok(enText.includes('Dock bottom'), `expected Dock bottom in drawer text: ${enText}`);
      assert.ok(enText.includes('0 busy · 0 queued · 6 idle'), `expected English summary in drawer text: ${enText}`);

      // Switch back to zh-CN and trigger update -> drawer immediately switches to Chinese.
      drawerMod.setUiLocale('zh-CN', doc);
      drawer.update([], {resetAnimations: true});
      assert.equal(drawer.element.getAttribute('aria-label'), '像素工作室');
      const zhText = drawer.element.textContent || '';
      assert.ok(zhText.includes('当前 Run'), `expected 当前 Run in drawer text: ${zhText}`);
      assert.ok(zhText.includes('全局在忙'), `expected 全局在忙 in drawer text: ${zhText}`);
      assert.ok(zhText.includes('外部会话'), `expected 外部会话 in drawer text: ${zhText}`);
      assert.ok(zhText.includes('收起'), `expected 收起 in drawer text: ${zhText}`);
      assert.ok(zhText.includes('展开'), `expected 展开 in drawer text: ${zhText}`);
      assert.ok(zhText.includes('贴底'), `expected 贴底 in drawer text: ${zhText}`);
      assert.ok(zhText.includes('0 忙碌 · 0 排队 · 6 休息'), `expected Chinese summary in drawer text: ${zhText}`);

      // Renderer compact labels switch cleanly between en and zh-CN.
      const sim = new OfficeSimulation(6, 7);
      sim.syncTasks([], {resetAnimations: true});
      const textDraws: string[] = [];
      const noop = () => undefined;
      const mockCtx = {
        save: noop,
        restore: noop,
        setTransform: noop,
        scale: noop,
        translate: noop,
        clearRect: noop,
        fillRect: noop,
        strokeRect: noop,
        beginPath: noop,
        closePath: noop,
        moveTo: noop,
        lineTo: noop,
        arc: noop,
        ellipse: noop,
        rect: noop,
        clip: noop,
        fill: noop,
        stroke: noop,
        drawImage: noop,
        createLinearGradient: () => ({addColorStop: noop}),
        createRadialGradient: () => ({addColorStop: noop}),
        measureText: (t: string) => ({width: t.length * 6}),
        fillText: (text: string) => {
          textDraws.push(text);
        },
        fillStyle: '',
        strokeStyle: '',
        font: '',
        textAlign: 'left',
        textBaseline: 'alphabetic',
        globalAlpha: 1,
        imageSmoothingEnabled: false,
      } as unknown as CanvasRenderingContext2D;
      const atlas: OfficeImageAtlas = {
        floors: {} as OfficeImageAtlas['floors'],
        wall: null,
        carpet: null,
        carpets: {} as OfficeImageAtlas['carpets'],
        characters: {} as OfficeImageAtlas['characters'],
        characterVariants: {} as OfficeImageAtlas['characterVariants'],
        pet: null,
        pets: {} as OfficeImageAtlas['pets'],
        paper: null,
        furniture: {} as OfficeImageAtlas['furniture'],
        animatedProps: {coffeeMachine: [], arcade: [], serverRack: [], glassPartition: null},
      };

      setUiLocale('en', doc);
      textDraws.length = 0;
      renderOfficeCanvas(mockCtx, sim, atlas, {zoom: 1, panX: 0, theme: 'dark', width: 640, height: 128, dpr: 1});
      assert.ok(textDraws.includes('QA'), `expected QA compact label in en, got ${JSON.stringify(textDraws)}`);
      assert.ok(textDraws.includes('Arch'), `expected Arch compact label in en, got ${JSON.stringify(textDraws)}`);

      setUiLocale('zh-CN', doc);
      textDraws.length = 0;
      renderOfficeCanvas(mockCtx, sim, atlas, {zoom: 1, panX: 0, theme: 'dark', width: 640, height: 128, dpr: 1});
      assert.ok(textDraws.includes('测试'), `expected 测试 compact label in zh-CN, got ${JSON.stringify(textDraws)}`);
      assert.ok(textDraws.includes('规划'), `expected 规划 compact label in zh-CN, got ${JSON.stringify(textDraws)}`);
    } finally {
      setUiLocale('zh-CN', null);
      if (prevDocument === undefined) delete (globalThis as Record<string, unknown>).document;
      else Object.defineProperty(globalThis, 'document', {value: prevDocument, configurable: true, writable: true});
      if (prevWindow === undefined) delete (globalThis as Record<string, unknown>).window;
      else Object.defineProperty(globalThis, 'window', {value: prevWindow, configurable: true, writable: true});
      if (prevRAF === undefined) delete (globalThis as Record<string, unknown>).requestAnimationFrame;
      else Object.defineProperty(globalThis, 'requestAnimationFrame', {value: prevRAF, configurable: true, writable: true});
      if (prevCAF === undefined) delete (globalThis as Record<string, unknown>).cancelAnimationFrame;
      else Object.defineProperty(globalThis, 'cancelAnimationFrame', {value: prevCAF, configurable: true, writable: true});
    }
  });
});

describe('needs_input office status, amber bubble, and click-to-focus', () => {
  it('keeps needs_input tasks seated at their desk with permanent needs_input bubble and active summary', () => {
    const sim = new OfficeSimulation(6, 2026);
    const task = officeTask({
      key: 'run-ni::T1',
      runId: 'run-ni',
      taskId: 'T1',
      status: 'needs_input',
      role: 'builder',
      worker: 'antigravity',
    });

    sim.syncTasks([task], {resetAnimations: true});

    const agent = sim.agents.get('run-ni::T1');
    assert.ok(agent);
    assert.equal(agent.action, 'needs_input');
    assert.equal(agent.source, 'dispatcher');
    assert.equal(agent.seatId, 'builder');
    assert.equal(agent.loungeSpotIndex, null);
    assert.equal(agent.bubble?.kind, 'needs_input');
    assert.equal(agent.bubble?.ttl, Infinity);
    assert.equal(agent.bubble?.text, t('office.bubble.needs_input'));

    const builderSeat = sim.map.seats.find((seat) => seat.id === 'builder');
    assert.ok(builderSeat);
    assert.equal(agent.tileCol, builderSeat.chairCoord.col);
    assert.equal(agent.tileRow, builderSeat.chairCoord.row);
    assert.equal(sim.hasActiveMotion(), true);

    const summary = sim.getSummary();
    assert.equal(summary.busy, 1);
    assert.equal(summary.needsInput, 1);
    assert.equal(summary.failed, 0);
    assert.equal(summary.idle, summary.total - 1);
    assert.equal(summary.hasAlert, true);

    // Remains seated at desk across long idle ticks and resists external session takeover.
    sim.syncExternalSessions(
      [externalSession({session_id: 'ext-steal', activity_state: 'active', title: 'external work'})],
      {scope: 'global'},
    );
    for (let i = 0; i < 600; i++) {
      sim.tick(0.1);
    }
    assert.equal(agent.source, 'dispatcher');
    assert.equal(agent.externalSession, null);
    assert.equal(agent.action, 'needs_input');
    assert.equal(agent.seatId, 'builder');
    assert.equal(agent.loungeSpotIndex, null);
    assert.equal(agent.tileCol, builderSeat.chairCoord.col);
    assert.equal(agent.tileRow, builderSeat.chairCoord.row);
    assert.equal(agent.bubble?.kind, 'needs_input');
    assert.equal(agent.bubble?.ttl, Infinity);
  });

  it('transitions cleanly between running, needs_input, running, and completed', () => {
    const sim = new OfficeSimulation(6, 77);
    const base = officeTask({
      key: 'run-2::T2',
      runId: 'run-2',
      taskId: 'T2',
      status: 'running',
      role: 'planner',
      latestKind: 'tool',
      latestTitle: 'edit_file',
    });

    sim.syncTasks([base], {resetAnimations: false});
    const agent = sim.agents.get('run-2::T2');
    assert.ok(agent);
    assert.equal(agent.seatId, 'planner');

    // running -> needs_input
    sim.syncTasks([{...base, status: 'needs_input'}], {resetAnimations: false});
    assert.equal(agent.action, 'needs_input');
    assert.equal(agent.bubble?.kind, 'needs_input');
    assert.equal(agent.bubble?.ttl, Infinity);
    assert.equal(agent.seatId, 'planner');
    assert.equal(sim.getSummary().needsInput, 1);

    // needs_input -> running
    sim.syncTasks(
      [{...base, status: 'running', latestKind: 'tool', latestTitle: 'write_file'}],
      {resetAnimations: false},
    );
    assert.notEqual(agent.action, 'needs_input');
    assert.equal(agent.action, 'type');
    assert.equal(agent.bubble?.kind, 'tool');
    assert.equal(agent.seatId, 'planner');
    assert.equal(sim.getSummary().needsInput, 0);

    // running -> needs_input -> completed
    sim.syncTasks([{...base, status: 'needs_input'}], {resetAnimations: false});
    assert.equal(agent.action, 'needs_input');
    assert.equal(agent.bubble?.kind, 'needs_input');

    sim.syncTasks([{...base, status: 'completed'}], {resetAnimations: false});
    assert.notEqual(agent.action, 'needs_input');
    assert.equal(agent.bubble?.kind, 'done');
    assert.equal(agent.bubble?.text, '✓');
    assert.equal(sim.getSummary().needsInput, 0);
    assert.equal(sim.getSummary().busy, 0);
  });

  it('renders high-contrast amber needs_input bubble with sine bobbing that stops under reducedMotion', () => {
    const light = bubbleColors('needs_input', 'light');
    const dark = bubbleColors('needs_input', 'dark');
    assert.notEqual(light.bg, dark.bg);
    assert.notEqual(light.fg, light.bg);
    assert.notEqual(dark.fg, dark.bg);
    assert.equal(light.border, '#d97706');
    assert.equal(dark.border, '#fbbf24');

    const peakTime = Math.PI / 10; // sin(5 * t) === 1
    assert.ok(computeNeedsInputBubbleBobY(peakTime, 2, false) > 0);
    assert.equal(computeNeedsInputBubbleBobY(peakTime, 2, true), 0);

    const sim = new OfficeSimulation(6, 88);
    sim.syncTasks(
      [
        officeTask({
          key: 'run-r::T3',
          runId: 'run-r',
          taskId: 'T3',
          status: 'needs_input',
          role: 'qa',
          isSelected: false,
        }),
      ],
      {resetAnimations: true},
    );
    const expectedText = t('office.bubble.needs_input');
    const atlas: OfficeImageAtlas = {
      floors: {} as OfficeImageAtlas['floors'],
      wall: null,
      carpet: null,
      carpets: {} as OfficeImageAtlas['carpets'],
      characters: {} as OfficeImageAtlas['characters'],
      characterVariants: {} as OfficeImageAtlas['characterVariants'],
      pet: null,
      pets: {} as OfficeImageAtlas['pets'],
      paper: null,
      furniture: {} as OfficeImageAtlas['furniture'],
      animatedProps: {coffeeMachine: [], arcade: [], serverRack: [], glassPartition: null},
    };

    const drawAndCaptureBubble = (
      simTime: number,
      theme: 'light' | 'dark',
      reducedMotion?: boolean,
    ) => {
      sim.simTime = simTime;
      const calls: Array<{text: string; x: number; y: number; fillStyle: string}> = [];
      const noop = () => undefined;
      const mockCtx = {
        canvas: {width: 800, height: 256, parentElement: null},
        save: noop,
        restore: noop,
        setTransform: noop,
        scale: noop,
        translate: noop,
        clearRect: noop,
        fillRect: noop,
        strokeRect: noop,
        beginPath: noop,
        closePath: noop,
        moveTo: noop,
        lineTo: noop,
        arc: noop,
        ellipse: noop,
        rect: noop,
        clip: noop,
        fill: noop,
        stroke: noop,
        setLineDash: noop,
        drawImage: noop,
        createLinearGradient: () => ({addColorStop: noop}),
        createRadialGradient: () => ({addColorStop: noop}),
        measureText: (txt: string) => ({width: txt.length * 6}),
        fillText(this: {fillStyle: string}, text: string, x: number, y: number) {
          calls.push({text, x, y, fillStyle: String(this.fillStyle)});
        },
        fillStyle: '',
        strokeStyle: '',
        lineWidth: 1,
        font: '',
        textAlign: 'left',
        textBaseline: 'alphabetic',
        globalAlpha: 1,
        globalCompositeOperation: 'source-over',
        imageSmoothingEnabled: false,
      } as unknown as CanvasRenderingContext2D;

      renderOfficeCanvas(mockCtx, sim, atlas, {
        zoom: 2,
        panX: 0,
        theme,
        width: 800,
        height: 256,
        dpr: 1,
        reducedMotion,
      });
      return calls.find((call) => call.text === expectedText) ?? null;
    };

    const atZero = drawAndCaptureBubble(0, 'light', false);
    const atPeak = drawAndCaptureBubble(peakTime, 'light', false);
    const atPeakDark = drawAndCaptureBubble(peakTime, 'dark', false);
    assert.ok(atZero, 'needs_input bubble should always render even when unselected/unhovered');
    assert.ok(atPeak);
    assert.ok(atPeakDark);
    assert.equal(atZero.fillStyle, light.fg);
    assert.equal(atPeakDark.fillStyle, dark.fg);
    assert.notEqual(atPeak.y, atZero.y, 'bubble should bob vertically when reducedMotion is false');

    const atZeroReduced = drawAndCaptureBubble(0, 'light', true);
    const atPeakReduced = drawAndCaptureBubble(peakTime, 'light', true);
    assert.ok(atZeroReduced && atPeakReduced);
    assert.equal(
      atPeakReduced.y,
      atZeroReduced.y,
      'bubble must stay stationary when reducedMotion is true',
    );

    // Also respects document.documentElement.dataset.reducedMotion when view.reducedMotion is omitted.
    const prevDocument = (globalThis as Record<string, unknown>).document;
    const dom = parseHTML('<!doctype html><html data-reduced-motion="true"><body></body></html>');
    try {
      Object.defineProperty(globalThis, 'document', {
        value: dom.document,
        configurable: true,
        writable: true,
      });
      const domZero = drawAndCaptureBubble(0, 'dark', undefined);
      const domPeak = drawAndCaptureBubble(peakTime, 'dark', undefined);
      assert.ok(domZero && domPeak);
      assert.equal(
        domPeak.y,
        domZero.y,
        'bubble must stay stationary when documentElement.dataset.reducedMotion is true',
      );
    } finally {
      if (prevDocument === undefined) delete (globalThis as Record<string, unknown>).document;
      else Object.defineProperty(globalThis, 'document', {value: prevDocument, configurable: true, writable: true});
    }
  });

  it('hits a needs_input character and invokes onSelectTask(runId, taskId) on click', async () => {
    const sim = new OfficeSimulation(6, 55);
    const task = officeTask({
      key: 'run-focus::T9',
      runId: 'run-focus',
      taskId: 'T9',
      status: 'needs_input',
      role: 'chief',
    });
    sim.syncTasks([task], {resetAnimations: true});
    const agent = sim.agents.get('run-focus::T9');
    assert.ok(agent);
    const vx = getAgentVisualX(agent, sim.map);
    const vy = getAgentVisualY(agent, sim.map);
    const directHit = sim.hitTestDetailed(vx, vy - 12);
    assert.ok(directHit && directHit.kind === 'agent');
    assert.equal(directHit.agent.runId, 'run-focus');
    assert.equal(directHit.agent.taskId, 'T9');

    // End-to-end pointer click through createOfficeDrawer triggers onSelectTask(runId, taskId).
    const prevDocument = (globalThis as Record<string, unknown>).document;
    const prevWindow = (globalThis as Record<string, unknown>).window;
    const prevRAF = (globalThis as Record<string, unknown>).requestAnimationFrame;
    const prevCAF = (globalThis as Record<string, unknown>).cancelAnimationFrame;
    const dom = parseHTML('<!doctype html><html><body></body></html>');
    const doc = dom.document as unknown as Document;
    const win = dom.window as unknown as Window & typeof globalThis;

    const officeDir = path.dirname(fileURLToPath(import.meta.url));
    const built = await esbuild.build({
      stdin: {
        contents: `
          export {createOfficeDrawer} from './drawer.ts';
        `,
        resolveDir: officeDir,
        loader: 'ts',
      },
      bundle: true,
      write: false,
      format: 'esm',
      loader: {'.png': 'text'},
      treeShaking: true,
      logLevel: 'silent',
    });
    const modUrl = `data:text/javascript;base64,${Buffer.from(built.outputFiles[0].text, 'utf8').toString('base64')}`;
    const drawerMod = (await import(modUrl)) as {
      createOfficeDrawer: typeof import('./drawer.ts').createOfficeDrawer;
    };

    try {
      Object.defineProperty(globalThis, 'document', {value: doc, configurable: true, writable: true});
      Object.defineProperty(globalThis, 'window', {value: win, configurable: true, writable: true});
      Object.defineProperty(globalThis, 'requestAnimationFrame', {
        value: (cb: FrameRequestCallback) => {
          cb(0);
          return 0;
        },
        configurable: true,
        writable: true,
      });
      Object.defineProperty(globalThis, 'cancelAnimationFrame', {
        value: () => undefined,
        configurable: true,
        writable: true,
      });

      const selected: Array<{runId: string; taskId: string}> = [];
      const drawer = drawerMod.createOfficeDrawer({
        open: true,
        dock: 'top',
        height: 220,
        scope: 'run',
        showExternal: false,
        theme: 'dark',
        fpsMode: 'static',
        onPrefsChange: () => undefined,
        onSelectTask: (runId, taskId) => {
          selected.push({runId, taskId});
        },
      });
      doc.body.appendChild(drawer.element);

      const wrap = drawer.element.querySelector('.office-canvas-wrap') as HTMLElement & {
        setPointerCapture?: (id: number) => void;
      };
      const canvas = drawer.element.querySelector('canvas') as HTMLCanvasElement;
      assert.ok(wrap && canvas);

      const rect = {
        left: 0,
        top: 0,
        width: 960,
        height: 200,
        right: 960,
        bottom: 200,
        x: 0,
        y: 0,
        toJSON: () => ({}),
      } as DOMRect;
      drawer.element.getBoundingClientRect = () => rect;
      wrap.getBoundingClientRect = () => rect;
      canvas.getBoundingClientRect = () => rect;
      wrap.setPointerCapture = () => undefined;

      // Sync task and re-open to run layoutCanvas with mocked dimensions.
      drawer.update([task], {resetAnimations: true});
      drawer.setPrefs({open: false});
      drawer.setPrefs({open: true});

      // Compute the exact screen coordinate of the chief seat in the laid-out map.
      const layoutSim = new OfficeSimulation(6, 55);
      layoutSim.syncTasks([task], {resetAnimations: true});
      const zoom = Math.max(1, Math.min(3, Math.floor(rect.height / (layoutSim.map.rows * 16))));
      layoutSim.setTargetCols(targetColsForWidth(rect.width, zoom, layoutSim.map.tileSize));
      const layoutAgent = layoutSim.agents.get('run-focus::T9')!;
      const tf = getOfficeTransform(rect.width, rect.height, layoutSim.map, zoom, 0, 0);
      const clickX = tf.offsetX + getAgentVisualX(layoutAgent, layoutSim.map) * tf.zoom;
      const clickY = tf.offsetY + (getAgentVisualY(layoutAgent, layoutSim.map) - 12) * tf.zoom;

      const makePointerEvent = (type: string) => {
        const ev = new win.Event(type, {bubbles: true, cancelable: true}) as unknown as PointerEvent;
        Object.defineProperties(ev, {
          button: {value: 0},
          pointerId: {value: 1},
          clientX: {value: clickX},
          clientY: {value: clickY},
        });
        return ev;
      };

      wrap.dispatchEvent(makePointerEvent('pointerdown'));
      wrap.dispatchEvent(makePointerEvent('pointerup'));

      assert.deepEqual(selected, [{runId: 'run-focus', taskId: 'T9'}]);
      drawer.setPrefs({open: false});
      await new Promise((resolve) => setTimeout(resolve, 0));
    } finally {
      if (prevDocument === undefined) delete (globalThis as Record<string, unknown>).document;
      else Object.defineProperty(globalThis, 'document', {value: prevDocument, configurable: true, writable: true});
      if (prevWindow === undefined) delete (globalThis as Record<string, unknown>).window;
      else Object.defineProperty(globalThis, 'window', {value: prevWindow, configurable: true, writable: true});
      if (prevRAF === undefined) delete (globalThis as Record<string, unknown>).requestAnimationFrame;
      else Object.defineProperty(globalThis, 'requestAnimationFrame', {value: prevRAF, configurable: true, writable: true});
      if (prevCAF === undefined) delete (globalThis as Record<string, unknown>).cancelAnimationFrame;
      else Object.defineProperty(globalThis, 'cancelAnimationFrame', {value: prevCAF, configurable: true, writable: true});
    }
  });
});
