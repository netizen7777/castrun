import assert from 'node:assert/strict';
import {describe, it} from 'node:test';
import {
  assignSeat,
  buildOfficeMap,
  computeSeatOffsetY,
  findPath,
  getLoungeSeatingPoseAt,
  isWalkable,
  planOfficeLayout,
} from './layout.ts';
import {OfficeSimulation} from './state.ts';
import type {
  GlassPartitionSpan,
  OfficeFloorKind,
  OfficeFurnitureAsset,
  OfficeMap,
  OfficeRole,
  OfficeTaskInput,
  OfficeZoneSpan,
  TileCoord,
} from './types.ts';

const PERMANENT_ROLES: readonly OfficeRole[] = ['scout', 'reviewer', 'qa', 'planner', 'builder', 'chief'];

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

function spanWidth(span: OfficeZoneSpan): number {
  return span.maxCol - span.minCol + 1;
}

function assertNoSolidOverlap(map: OfficeMap): void {
  const solids = map.furniture.filter((item) => item.solid);
  for (let i = 0; i < solids.length; i++) {
    for (let j = i + 1; j < solids.length; j++) {
      const a = solids[i];
      const b = solids[j];
      const separated =
        a.col + a.w <= b.col || b.col + b.w <= a.col || a.row + a.h <= b.row || b.row + b.h <= a.row;
      assert.equal(separated, true, `${a.id} overlaps ${b.id}`);
    }
  }
}

function assertSpotSpacing(spots: TileCoord[]): void {
  for (let i = 0; i < spots.length; i++) {
    for (let j = i + 1; j < spots.length; j++) {
      assert.ok(
        Math.abs(spots[i].col - spots[j].col) >= 2,
        `lounge spots ${spots[i].col},${spots[i].row} and ${spots[j].col},${spots[j].row} are closer than 2 columns`,
      );
    }
  }
}

function assertAdjacentPath(start: TileCoord, path: TileCoord[]): void {
  assert.ok(path.length > 0);
  let prev = start;
  for (const step of path) {
    assert.equal(Math.abs(step.col - prev.col) + Math.abs(step.row - prev.row), 1);
    prev = step;
  }
}

function assertNoGlassCross(map: OfficeMap, start: TileCoord, path: TileCoord[]): void {
  let prev = start;
  for (const step of path) {
    if (prev.row === step.row) {
      const leftCol = Math.min(prev.col, step.col);
      const rightCol = Math.max(prev.col, step.col);
      for (const span of map.glassPartitions) {
        if (step.row < span.minRow || step.row > span.maxRow) continue;
        if (span.edge === 'left') {
          assert.ok(!(rightCol === span.col && leftCol === span.col - 1), `crossed left glass at row ${step.row}`);
        }
        if (span.edge === 'right') {
          assert.ok(!(leftCol === span.col && rightCol === span.col + 1), `crossed right glass at row ${step.row}`);
        }
      }
    }
    prev = step;
  }
}

function hasAssetIn(map: OfficeMap, asset: string, span: OfficeZoneSpan): boolean {
  return map.furniture.some(
    (item) => item.asset === asset && item.col >= span.minCol && item.col <= span.maxCol,
  );
}

function floorsIn(map: OfficeMap, span: OfficeZoneSpan): Set<OfficeFloorKind> {
  const found = new Set<OfficeFloorKind>();
  for (let row = 0; row < map.rows; row++) {
    for (let col = span.minCol; col <= span.maxCol; col++) found.add(map.floorGrid[row][col]);
  }
  return found;
}

function leftWorkSpan(map: OfficeMap): OfficeZoneSpan {
  return {minCol: map.leftLoungeSpan.maxCol + 1, maxCol: map.plannerOfficeSpan.minCol - 1};
}

function rightWorkSpan(map: OfficeMap): OfficeZoneSpan {
  return {minCol: map.plannerOfficeSpan.maxCol + 1, maxCol: map.rightLoungeSpan.minCol - 1};
}

describe('studio v2 layout', () => {
  it('builds six role desks around a centered 6-column planner office', () => {
    const map = buildOfficeMap();
    assert.equal(map.rows, 8);
    assert.equal(map.tileSize, 16);
    assert.ok(map.cols >= 46);
    assert.ok(map.minRequiredCols >= 46);
    assert.equal(map.cols, map.minRequiredCols);
    assert.equal(map.seats.length, 6);
    assert.equal(spanWidth(map.plannerOfficeSpan), 6);
    assert.equal(spanWidth(leftWorkSpan(map)), 8);
    assert.ok(spanWidth(rightWorkSpan(map)) >= 8);
    assert.equal(map.plannerOfficeSpan.minCol, map.leftLoungeSpan.maxCol + 1 + 8);
    assert.equal(map.rightLoungeSpan.minCol, map.plannerOfficeSpan.maxCol + 1 + spanWidth(rightWorkSpan(map)));
    assert.equal(map.centerFocusCol, map.plannerOfficeSpan.minCol + 3);
    for (const role of PERMANENT_ROLES) {
      const matches = map.seats.filter((seat) => seat.rolePreference.length === 1 && seat.rolePreference[0] === role);
      assert.equal(matches.length, 1, role);
      assert.equal(assignSeat(map, role, [])?.id, matches[0].id);
    }
    assert.equal(map.tiles[0][0], 'wall');
    assert.equal(map.tiles[1][0], 'wall');
    assert.equal(map.floorGrid.length, map.rows);
    assert.equal(map.floorGrid[0].length, map.cols);
    assert.equal(map.carpetGrid.length, map.rows);
  });

  it('splits extra width across the two lounges and keeps the planner office in focus', () => {
    const wide = buildOfficeMap({targetCols: 60});
    const left = spanWidth(wide.leftLoungeSpan);
    const right = spanWidth(wide.rightLoungeSpan);
    assert.equal(wide.cols, 60);
    assert.ok(Math.abs(left - right) <= 1);
    assert.equal(spanWidth(leftWorkSpan(wide)), 8);
    assert.equal(spanWidth(rightWorkSpan(wide)), 8);
    assert.equal(wide.centerFocusCol, wide.plannerOfficeSpan.minCol + 3);
    assert.ok(wide.centerFocusCol >= wide.plannerOfficeSpan.minCol);
    assert.ok(wide.centerFocusCol <= wide.plannerOfficeSpan.maxCol);

    const odd = buildOfficeMap({targetCols: 35});
    assert.ok(Math.abs(spanWidth(odd.leftLoungeSpan) - spanWidth(odd.rightLoungeSpan)) <= 1);
    assert.equal(odd.centerFocusCol, odd.plannerOfficeSpan.minCol + 3);

    const narrow = buildOfficeMap({targetCols: 10});
    assert.equal(narrow.cols, narrow.minRequiredCols);
    assert.ok(narrow.cols >= 46);
  });

  it('keeps glass closed on rows 2..5 and routes through the row 6–7 doorway', () => {
    const map = buildOfficeMap();
    assert.equal(map.glassPartitions.length, 2);
    const left = map.glassPartitions.find((span) => span.edge === 'left') as GlassPartitionSpan;
    const right = map.glassPartitions.find((span) => span.edge === 'right') as GlassPartitionSpan;
    assert.deepEqual(
      {col: left.col, minRow: left.minRow, maxRow: left.maxRow},
      {col: map.plannerOfficeSpan.minCol, minRow: 2, maxRow: 5},
    );
    assert.deepEqual(
      {col: right.col, minRow: right.minRow, maxRow: right.maxRow},
      {col: map.plannerOfficeSpan.maxCol, minRow: 2, maxRow: 5},
    );
    for (const span of map.glassPartitions) {
      const outside = span.edge === 'left' ? span.col - 1 : span.col + 1;
      for (const row of [6, 7]) {
        assert.equal(isWalkable(map, span.col, row), true, `inside ${span.edge} row ${row}`);
        assert.equal(isWalkable(map, outside, row), true, `outside ${span.edge} row ${row}`);
      }
    }

    const planner = map.seats.find((seat) => seat.rolePreference[0] === 'planner');
    assert.ok(planner);
    assert.ok(map.leftLoungeSpots.length > 0);
    assert.ok(map.rightLoungeSpots.length > 0);
    for (const spot of [map.leftLoungeSpots[0], map.rightLoungeSpots[0]]) {
      const path = findPath(map, planner.chairCoord, spot);
      assertAdjacentPath(planner.chairCoord, path);
      assert.deepEqual(path[path.length - 1], {col: spot.col, row: spot.row});
      assert.ok(path.some((step) => step.row === 6 || step.row === 7));
      assertNoGlassCross(map, planner.chairCoord, path);
      for (const step of path) assert.equal(isWalkable(map, step.col, step.row), true);
    }
  });

  it('gives each wing its own furniture, floor, and carpet', () => {
    const map = buildOfficeMap();
    const planner = map.plannerOfficeSpan;
    const leftWork = leftWorkSpan(map);
    const rightWork = rightWorkSpan(map);
    for (const asset of [
      'WHITEBOARD',
      'WINDOW_DAY',
      'PLANT_2',
      'DESK_FRONT',
      'MONITOR_PORTRAIT_FRONT_OFF',
      'MACBOOK_GRAY_FRONT_OFF',
      'DESK_LAMP_OFF',
    ] as const) {
      assert.equal(hasAssetIn(map, asset, planner), true, asset);
    }
    assert.equal(hasAssetIn(map, 'LARGE_PAINTING', planner), false);
    assert.equal(hasAssetIn(map, 'DOUBLE_BOOKSHELF', planner), false);
    const plannerFloors = floorsIn(map, planner);
    assert.deepEqual([...plannerFloors], ['floor_5']);
    assert.ok(map.carpetGrid.some((row, rowIndex) => row.some((cell, col) => (
      cell === 'carpet_1' && col >= planner.minCol && col <= planner.maxCol && rowIndex >= 0
    ))));

    assert.equal(hasAssetIn(map, 'CUSHIONED_BENCH', leftWork), true);
    assert.equal(hasAssetIn(map, 'DOUBLE_BOOKSHELF', leftWork), true);
    assert.equal(hasAssetIn(map, 'BOOKSHELF', leftWork), true);
    assert.equal(hasAssetIn(map, 'CACTUS', leftWork), false);
    assert.equal(hasAssetIn(map, 'STICKY_BOARD', rightWork), true);
    assert.equal(hasAssetIn(map, 'COFFEE', rightWork), true);
    assert.equal(hasAssetIn(map, 'SMALL_TABLE_FRONT', rightWork), true);
    assert.equal(hasAssetIn(map, 'LARGE_PLANT', rightWork), false);
    assert.equal(hasAssetIn(map, 'CLOCK', rightWork), true);
    assert.equal(hasAssetIn(map, 'SERVER_RACK', rightWork), true);

    for (const asset of ['COFFEE_MACHINE', 'WATER_COOLER', 'SNACK_BAR'] as const) {
      assert.equal(hasAssetIn(map, asset, map.leftLoungeSpan), true, asset);
    }
    for (const asset of ['SOFA_FRONT', 'ARCADE', 'CAT_TREE', 'POOL_TABLE', 'CUE_RACK'] as const) {
      assert.equal(hasAssetIn(map, asset, map.rightLoungeSpan), true, asset);
    }
    assert.ok(map.carpetGrid.some((row) => row.slice(map.leftLoungeSpan.minCol, map.leftLoungeSpan.maxCol + 1).includes('carpet_0')));
    // Core 6-col pool club keeps honey wood open around the 4x2 pool table; permanent PS5 module carries carpet_2 by default.
    const rightCoreEnd = map.rightLoungeSpan.minCol + 6;
    assert.equal(
      map.carpetGrid.some((row) => row.slice(map.rightLoungeSpan.minCol, rightCoreEnd).includes('carpet_2')),
      false,
    );
    assert.ok(
      map.carpetGrid.some((row) => row.slice(rightCoreEnd, map.rightLoungeSpan.maxCol + 1).includes('carpet_2')),
    );
    for (const asset of ['WALL_TV_MEETING', 'WHITEBOARD', 'TABLE_FRONT'] as const) {
      assert.equal(hasAssetIn(map, asset, map.leftLoungeSpan), true, `default meeting room ${asset}`);
    }
    for (const asset of ['WALL_TV_PS5', 'TV_CONSOLE_PS5', 'SOFA_BACK', 'ARMCHAIR_BACK'] as const) {
      assert.equal(hasAssetIn(map, asset, map.rightLoungeSpan), true, `default PS5 lounge ${asset}`);
    }
    const leftFloors = floorsIn(map, map.leftLoungeSpan);
    const rightFloors = floorsIn(map, map.rightLoungeSpan);
    const leftWorkFloors = floorsIn(map, leftWork);
    const rightWorkFloors = floorsIn(map, rightWork);
    assert.deepEqual([...leftFloors], ['floor_3']);
    assert.deepEqual([...leftWorkFloors], ['floor_0']);
    assert.deepEqual([...rightWorkFloors], ['floor_0']);
    assert.deepEqual([...rightFloors], ['floor_6']);
    for (let row = 0; row < map.rows; row++) {
      for (let col = 0; col < map.cols; col++) {
        assert.notEqual(map.floorGrid[row][col], 'floor_7', `unexpected floor_7 at ${col},${row}`);
      }
    }
    assert.ok(map.furniture.some((item) => item.asset === 'WINDOW_DAY'));
  });

  it('bounds area rugs inside each wing and extension module with wood walkways and edges', () => {
    for (const targetCols of [undefined, 46, 60]) {
      const map = buildOfficeMap(targetCols ? {targetCols} : {});
      const label = targetCols ? `targetCols=${targetCols}` : 'default';
      const planner = map.plannerOfficeSpan;
      const leftCore = map.leftLoungeSpan.maxCol - 5;
      const leftTailWidth = leftCore % 6;
      const rightCore = map.rightLoungeSpan.minCol;
      const rightModStart = rightCore + 6;
      const rightModuleEnd =
        rightModStart + Math.floor((map.rightLoungeSpan.maxCol + 1 - rightModStart) / 6) * 6;

      // No checkerboard floor_7 anywhere and no carpet on right outer column (or left tail when present).
      for (let row = 0; row < map.rows; row++) {
        if (leftTailWidth > 0) {
          assert.equal(map.carpetGrid[row][0], null, `${label} col=0 row=${row}`);
        }
        assert.equal(map.carpetGrid[row][map.cols - 1], null, `${label} col=last row=${row}`);
        if (row >= 2) {
          if (leftTailWidth > 0) {
            assert.equal(map.tiles[row][0], 'floor', `${label} col=0 tile row=${row}`);
          }
          assert.equal(map.tiles[row][map.cols - 1], 'floor', `${label} col=last tile row=${row}`);
        }
        for (let col = 0; col < map.cols; col++) {
          assert.notEqual(map.floorGrid[row][col], 'floor_7', `${label} floor_7 at ${col},${row}`);
        }
      }

      // Left lounge: row 2 and rows 6..7 stay pure wood; core and meeting room (+0..+4), reading galleries (+2..+4).
      for (let col = map.leftLoungeSpan.minCol; col <= map.leftLoungeSpan.maxCol; col++) {
        for (const row of [2, 6, 7]) {
          assert.equal(map.carpetGrid[row][col], null, `${label} left bare ${col},${row}`);
          assert.equal(map.tiles[row][col], 'floor', `${label} left tile bare ${col},${row}`);
        }
        let expectedRug = false;
        if (col >= leftCore) {
          const rel = col - leftCore;
          expectedRug = rel >= 0 && rel <= 4;
        } else if (col >= leftTailWidth) {
          const distFromCore = Math.floor((leftCore - 1 - col) / 6);
          const modOrigin = leftCore - (distFromCore + 1) * 6;
          const rel = col - modOrigin;
          expectedRug = distFromCore === 0 ? rel >= 0 && rel <= 4 : rel >= 2 && rel <= 4;
        }
        for (const row of [3, 4, 5]) {
          assert.equal(
            map.carpetGrid[row][col],
            expectedRug ? 'carpet_0' : null,
            `${label} left ${col},${row}`,
          );
        }
      }

      // Planner office: inner 4x3 rug on rows 3..5; glass walls and rows 6..7 entrance stay pure wood.
      for (let col = planner.minCol; col <= planner.maxCol; col++) {
        for (const row of [2, 6, 7]) {
          assert.equal(map.carpetGrid[row][col], null, `${label} planner bare ${col},${row}`);
        }
        const expectedRug = col >= planner.minCol + 1 && col <= planner.maxCol - 1;
        for (const row of [3, 4, 5]) {
          assert.equal(
            map.carpetGrid[row][col],
            expectedRug ? 'carpet_1' : null,
            `${label} planner ${col},${row}`,
          );
        }
      }

      // Right lounge: core pool club stays bare honey wood; PS5 module (index 0) carries carpet_2 on rows 3..5, rel 0..2;
      // reading galleries (index >= 1) carry carpet_2 on rows 4..5, rel 1..3; rows 2, 6, 7 stay bare wood.
      for (let col = map.rightLoungeSpan.minCol; col <= map.rightLoungeSpan.maxCol; col++) {
        for (const row of [2, 6, 7]) {
          assert.equal(map.carpetGrid[row][col], null, `${label} right bare ${col},${row}`);
          assert.equal(map.tiles[row][col], 'floor', `${label} right tile bare ${col},${row}`);
        }
        for (const row of [3, 4, 5]) {
          let expectedRug = false;
          if (col >= rightModStart && col < rightModuleEnd) {
            const modIndex = Math.floor((col - rightModStart) / 6);
            const rel = (col - rightModStart) % 6;
            if (modIndex === 0) expectedRug = rel >= 0 && rel <= 2;
            else expectedRug = row >= 4 && row <= 5 && rel >= 1 && rel <= 3;
          }
          assert.equal(
            map.carpetGrid[row][col],
            expectedRug ? 'carpet_2' : null,
            `${label} right ${col},${row}`,
          );
        }
      }
    }
  });

  it('spaces lounge spots, keeps pets inside their lounge, and avoids solid overlaps', () => {
    const map = buildOfficeMap({targetCols: 60});
    assert.ok(map.leftLoungeSpots.length >= 2);
    assert.ok(map.rightLoungeSpots.length >= 2);
    assertSpotSpacing(map.leftLoungeSpots);
    assertSpotSpacing(map.rightLoungeSpots);
    assert.equal(map.loungeSpots.length, map.leftLoungeSpots.length + map.rightLoungeSpots.length);
    for (const spot of map.leftLoungeSpots) {
      assert.equal(spot.side, 'left');
      assert.equal(isWalkable(map, spot.col, spot.row), true);
      assert.ok(spot.col >= map.leftLoungeSpan.minCol && spot.col <= map.leftLoungeSpan.maxCol);
    }
    for (const spot of map.rightLoungeSpots) {
      assert.equal(spot.side, 'right');
      assert.equal(isWalkable(map, spot.col, spot.row), true);
      assert.ok(spot.col >= map.rightLoungeSpan.minCol && spot.col <= map.rightLoungeSpan.maxCol);
    }
    assert.ok(map.gitcatBounds.minCol >= map.leftLoungeSpan.minCol);
    assert.ok(map.gitcatBounds.maxCol <= map.leftLoungeSpan.maxCol);
    assert.ok(map.gitcatBounds.minCol <= map.gitcatBounds.maxCol);
    assert.ok(map.claudioBounds.minCol >= map.rightLoungeSpan.minCol);
    assert.ok(map.claudioBounds.maxCol <= map.rightLoungeSpan.maxCol);
    assert.ok(map.claudioBounds.minCol <= map.claudioBounds.maxCol);
    assertNoSolidOverlap(map);
    for (let row = 0; row < map.rows; row++) {
      for (let col = 0; col < map.cols; col++) {
        if (row <= 1) assert.equal(map.tiles[row][col], 'wall');
        else if (map.carpetGrid[row][col]) assert.equal(map.tiles[row][col], 'carpet');
        else assert.equal(map.tiles[row][col], 'floor');
      }
    }
  });

  it('appends overflow desks in 4-column pairs on the right and keeps every seat reachable', () => {
    const map = buildOfficeMap({requiredSeats: 9});
    assert.equal(map.seats.length, 9);
    assert.equal(spanWidth(rightWorkSpan(map)), 16);
    const overflow = map.seats.filter((seat) => seat.rolePreference.length !== 1);
    assert.equal(overflow.length, 3);
    const overflowOrigin = map.plannerOfficeSpan.maxCol + 1 + 8;
    for (const seat of overflow) assert.ok(seat.chairCoord.col >= overflowOrigin);
    const columns = [...new Set(overflow.map((seat) => seat.chairCoord.col))].sort((a, b) => a - b);
    assert.equal(columns.length, 2);
    assert.equal(columns[1] - columns[0], 4);
    assertNoSolidOverlap(map);

    for (const seat of map.seats) {
      assert.equal(isWalkable(map, seat.chairCoord.col, seat.chairCoord.row), true, seat.id);
      const path = findPath(map, map.waitBenchCoord, seat.chairCoord);
      assertAdjacentPath(map.waitBenchCoord, path);
      assert.deepEqual(path[path.length - 1], seat.chairCoord);
      assertNoGlassCross(map, map.waitBenchCoord, path);
    }

    const resident = assignSeat(map, 'builder', []);
    assert.ok(resident);
    assert.deepEqual(resident.rolePreference, ['builder']);
    const clone = assignSeat(map, 'builder', [resident.id]);
    assert.ok(clone);
    assert.notEqual(clone.rolePreference.length, 1);
    assert.ok(clone.chairCoord.col > resident.chairCoord.col);
  });

  it('counts all same-role tasks (including serial queued/completed) as overflow clones up to MAX_EXTRA_SEATS', () => {
    const idle = planOfficeLayout([]);
    assert.equal(idle.requiredSeats, 6);
    assert.equal(idle.extraSeats, 0);

    const distinct = planOfficeLayout([
      officeTask({key: 'a', taskId: 'A', status: 'running', role: 'builder'}),
      officeTask({key: 'b', taskId: 'B', status: 'running', role: 'qa'}),
    ]);
    assert.equal(distinct.extraSeats, 0);
    assert.equal(distinct.requiredSeats, 6);

    const clones = planOfficeLayout([
      officeTask({key: 'a', taskId: 'A', status: 'running', role: 'builder'}),
      officeTask({key: 'b', taskId: 'B', status: 'running', role: 'builder'}),
      officeTask({key: 'c', taskId: 'C', status: 'failed', role: 'builder'}),
      officeTask({key: 'd', taskId: 'D', status: 'failed', role: 'qa'}),
      officeTask({key: 'e', taskId: 'E', status: 'running', role: 'qa'}),
      officeTask({key: 'f', taskId: 'F', status: 'queued', role: 'builder'}),
    ]);
    assert.equal(clones.extraSeats, 4);
    assert.equal(clones.requiredSeats, 10);
    assert.equal(buildOfficeMap(clones).seats.length, 10);

    const serialSameRole = planOfficeLayout([
      officeTask({key: 's1', taskId: 'S1', status: 'running', role: 'builder'}),
      officeTask({key: 's2', taskId: 'S2', status: 'queued', role: 'builder', dependsOn: ['S1']}),
      officeTask({key: 's3', taskId: 'S3', status: 'queued', role: 'builder', dependsOn: ['S2']}),
    ]);
    assert.equal(serialSameRole.mode, 'serial');
    assert.equal(serialSameRole.extraSeats, 2);
    assert.equal(serialSameRole.requiredSeats, 8);
  });

  it('equips every desk with dual screens, role-specific decor, and ergonomic chairs while preserving lounge seating', () => {
    const map = buildOfficeMap({extraSeats: 6});

    const expectedSix: Record<
      string,
      {
        chair: OfficeFurnitureAsset;
        monitor: OfficeFurnitureAsset;
        monitorOffset: 0 | 1 | 2;
        laptop: OfficeFurnitureAsset;
        laptopOffset: 0 | 1 | 2;
        decor: OfficeFurnitureAsset;
        decorOffset: 0 | 1 | 2;
      }
    > = {
      planner: {
        chair: 'ERGO_CHAIR_EXEC_BACK',
        monitor: 'MONITOR_PORTRAIT_FRONT_OFF',
        monitorOffset: 2,
        laptop: 'MACBOOK_GRAY_FRONT_OFF',
        laptopOffset: 1,
        decor: 'DESK_LAMP_OFF',
        decorOffset: 0,
      },
      builder: {
        chair: 'ERGO_CHAIR_BACK',
        monitor: 'MONITOR_PORTRAIT_FRONT_OFF',
        monitorOffset: 0,
        laptop: 'MACBOOK_SILVER_FRONT_OFF',
        laptopOffset: 1,
        decor: 'COFFEE',
        decorOffset: 2,
      },
      scout: {
        chair: 'ERGO_CHAIR_BACK',
        monitor: 'MONITOR_FRONT_OFF',
        monitorOffset: 1,
        laptop: 'MACBOOK_SILVER_FRONT_OFF',
        laptopOffset: 2,
        decor: 'DESK_BOOKS',
        decorOffset: 0,
      },
      reviewer: {
        chair: 'ERGO_CHAIR_BACK',
        monitor: 'MONITOR_FRONT_OFF',
        monitorOffset: 2,
        laptop: 'MACBOOK_SILVER_FRONT_OFF',
        laptopOffset: 1,
        decor: 'DESK_CACTUS',
        decorOffset: 0,
      },
      qa: {
        chair: 'ERGO_CHAIR_FRONT',
        monitor: 'MONITOR_PORTRAIT_BACK',
        monitorOffset: 0,
        laptop: 'MACBOOK_SILVER_BACK',
        laptopOffset: 1,
        decor: 'DESK_DUCK',
        decorOffset: 2,
      },
      chief: {
        chair: 'ERGO_CHAIR_EXEC_FRONT',
        monitor: 'MONITOR_BACK',
        monitorOffset: 1,
        laptop: 'MACBOOK_GRAY_BACK',
        laptopOffset: 0,
        decor: 'DESK_LUCKY_CAT',
        decorOffset: 2,
      },
    };

    for (const [seatId, spec] of Object.entries(expectedSix)) {
      const desk = map.furniture.find((item) => item.id === `${seatId}-desk`);
      const chair = map.furniture.find((item) => item.id === `${seatId}-chair`);
      const monitor = map.furniture.find((item) => item.id === `${seatId}-pc`);
      const laptop = map.furniture.find((item) => item.id === `${seatId}-laptop`);
      const decor = map.furniture.find((item) => item.id === `${seatId}-decor`);
      assert.ok(desk && chair && monitor && laptop && decor, `missing items for ${seatId}`);
      assert.equal(chair.asset, spec.chair, `${seatId} chair`);
      assert.equal(monitor.asset, spec.monitor, `${seatId} monitor`);
      assert.equal(monitor.col, desk.col + spec.monitorOffset, `${seatId} monitor col`);
      assert.equal(laptop.asset, spec.laptop, `${seatId} laptop`);
      assert.equal(laptop.col, desk.col + spec.laptopOffset, `${seatId} laptop col`);
      assert.equal(decor.asset, spec.decor, `${seatId} decor`);
      assert.equal(decor.col, desk.col + spec.decorOffset, `${seatId} decor col`);
      assert.equal(monitor.sortY, desk.sortY);
      assert.equal(monitor.subOrder, 2);
      assert.equal(laptop.sortY, desk.sortY);
      assert.equal(laptop.subOrder, 2);
      assert.equal(decor.sortY, desk.sortY);
      assert.equal(decor.subOrder, 2);
    }

    const overflowCycle: OfficeFurnitureAsset[] = [
      'DESK_SUCCULENT',
      'DESK_LAMP_OFF',
      'DESK_DUCK',
      'DESK_LUCKY_CAT',
      'DESK_BOOKS',
      'COFFEE',
    ];
    const overflowLayoutCycle: readonly {
      monitorOffset: 0 | 1 | 2;
      laptopOffset: 0 | 1 | 2;
      decorOffset: 0 | 1 | 2;
      portrait: boolean;
    }[] = [
      {monitorOffset: 0, laptopOffset: 1, decorOffset: 2, portrait: true},
      {monitorOffset: 2, laptopOffset: 1, decorOffset: 0, portrait: false},
      {monitorOffset: 1, laptopOffset: 0, decorOffset: 2, portrait: false},
      {monitorOffset: 2, laptopOffset: 1, decorOffset: 0, portrait: true},
      {monitorOffset: 0, laptopOffset: 1, decorOffset: 2, portrait: false},
      {monitorOffset: 1, laptopOffset: 2, decorOffset: 0, portrait: false},
    ];
    for (let i = 0; i < 6; i++) {
      const seatId = `overflow-${i + 1}`;
      const top = i % 2 === 0;
      const isGray = (i + 1) % 3 === 0;
      const expectedPos = overflowLayoutCycle[i];
      const desk = map.furniture.find((item) => item.id === `${seatId}-desk`);
      const chair = map.furniture.find((item) => item.id === `${seatId}-chair`);
      const monitor = map.furniture.find((item) => item.id === `${seatId}-pc`);
      const laptop = map.furniture.find((item) => item.id === `${seatId}-laptop`);
      const decor = map.furniture.find((item) => item.id === `${seatId}-decor`);
      assert.ok(desk && chair && monitor && laptop && decor, `missing overflow items for ${seatId}`);
      assert.equal(chair.asset, top ? 'ERGO_CHAIR_BACK' : 'ERGO_CHAIR_FRONT', `${seatId} chair`);
      const expectedMonitor: OfficeFurnitureAsset = top
        ? expectedPos.portrait
          ? 'MONITOR_PORTRAIT_FRONT_OFF'
          : 'MONITOR_FRONT_OFF'
        : expectedPos.portrait
          ? 'MONITOR_PORTRAIT_BACK'
          : 'MONITOR_BACK';
      assert.equal(monitor.asset, expectedMonitor, `${seatId} monitor`);
      assert.equal(monitor.col, desk.col + expectedPos.monitorOffset, `${seatId} monitor col`);
      const expectedLaptop: OfficeFurnitureAsset = top
        ? isGray
          ? 'MACBOOK_GRAY_FRONT_OFF'
          : 'MACBOOK_SILVER_FRONT_OFF'
        : isGray
          ? 'MACBOOK_GRAY_BACK'
          : 'MACBOOK_SILVER_BACK';
      assert.equal(laptop.asset, expectedLaptop, `${seatId} laptop`);
      assert.equal(laptop.col, desk.col + expectedPos.laptopOffset, `${seatId} laptop col`);
      assert.equal(decor.asset, overflowCycle[i], `${seatId} decor`);
      assert.equal(decor.col, desk.col + expectedPos.decorOffset, `${seatId} decor col`);
    }

    // Global workstation layout invariants across all permanent + overflow seats.
    let portraitCount = 0;
    let landscapeCount = 0;
    for (const seat of map.seats) {
      const desk = map.furniture.find((item) => item.id === `${seat.id}-desk`);
      const monitor = map.furniture.find((item) => item.id === `${seat.id}-pc`);
      const laptop = map.furniture.find((item) => item.id === `${seat.id}-laptop`);
      assert.ok(desk && monitor && laptop, `missing desk triad for ${seat.id}`);
      if (monitor.asset.startsWith('MONITOR_PORTRAIT_')) portraitCount += 1;
      else if (monitor.asset.startsWith('MONITOR_')) landscapeCount += 1;
      if (monitor.col === desk.col + 1) {
        assert.equal(
          monitor.asset.startsWith('MONITOR_PORTRAIT_'),
          false,
          `${seat.id} centered monitor must never be portrait`,
        );
      } else {
        assert.equal(
          laptop.col,
          desk.col + 1,
          `${seat.id} side-mounted monitor must place MacBook in the center`,
        );
      }
    }
    assert.ok(portraitCount > 0, 'expected at least one portrait external monitor');
    assert.ok(landscapeCount > 0, 'expected at least one landscape external monitor');

    // Lounge seating must stay non-ergo (check compact seating and wide lounge chairs).
    const compactLoungeSeating = map.furniture.filter(
      (item) =>
        item.zone === 'lounge' &&
        (item.asset.includes('CHAIR') || item.asset.includes('BENCH') || item.asset.startsWith('SOFA_')),
    );
    assert.ok(compactLoungeSeating.length > 0);
    for (const seat of compactLoungeSeating) {
      assert.equal(seat.asset.startsWith('ERGO_CHAIR_'), false, `lounge seating ${seat.id} unchanged`);
    }
    const wideMap = buildOfficeMap({extraSeats: 6, targetCols: 58});
    const loungeChairs = wideMap.furniture.filter(
      (item) => item.zone === 'lounge' && item.asset.includes('CHAIR'),
    );
    assert.ok(loungeChairs.length > 0);
    for (const chair of loungeChairs) {
      assert.equal(chair.asset.startsWith('ERGO_CHAIR_'), false, `lounge chair ${chair.id} unchanged`);
    }
  });

  it('assigns seatOffsetY/drawOffsetY and foreground/background chair sortY without shifting lounge or BFS coords', () => {
    assert.equal(computeSeatOffsetY('down', 'ERGO_CHAIR_FRONT'), 14);
    assert.equal(computeSeatOffsetY('down', 'ERGO_CHAIR_EXEC_FRONT'), 14);
    assert.equal(computeSeatOffsetY('down', 'CUSHIONED_CHAIR_FRONT'), 14);
    assert.equal(computeSeatOffsetY('up', 'ERGO_CHAIR_BACK'), -2);
    assert.equal(computeSeatOffsetY('up', 'ERGO_CHAIR_EXEC_BACK'), -2);
    assert.equal(computeSeatOffsetY('up', 'CUSHIONED_CHAIR_BACK'), -2);
    assert.equal(computeSeatOffsetY('up', 'WOODEN_CHAIR_BACK'), 0);

    const map = buildOfficeMap({extraSeats: 4});
    const expectedOffset: Record<string, number> = {
      qa: 14,
      chief: 14,
      reviewer: -2,
      planner: -2,
      builder: -2,
      scout: -2,
      'overflow-1': -2,
      'overflow-2': 14,
      'overflow-3': -2,
      'overflow-4': 14,
    };

    for (const seat of map.seats) {
      assert.equal(seat.seatOffsetY, expectedOffset[seat.id], `seatOffsetY for ${seat.id}`);
      const chair = map.furniture.find((item) => item.id === `${seat.id}-chair`);
      const desk = map.furniture.find((item) => item.id === `${seat.id}-desk`);
      const pc = map.furniture.find((item) => item.id === `${seat.id}-pc`);
      const laptop = map.furniture.find((item) => item.id === `${seat.id}-laptop`);
      const decor = map.furniture.find((item) => item.id === `${seat.id}-decor`);
      assert.ok(chair && desk && pc && laptop && decor, `missing furniture for ${seat.id}`);
      assert.equal(chair.drawOffsetY, expectedOffset[seat.id], `chair drawOffsetY for ${seat.id}`);
      assert.equal(desk.drawOffsetY, undefined, `desk drawOffsetY must stay undefined for ${seat.id}`);
      assert.equal(pc.drawOffsetY, undefined, `pc drawOffsetY must stay undefined for ${seat.id}`);
      assert.equal(laptop.drawOffsetY, undefined, `laptop drawOffsetY must stay undefined for ${seat.id}`);
      assert.equal(decor.drawOffsetY, undefined, `decor drawOffsetY must stay undefined for ${seat.id}`);

      const visualY = (seat.chairCoord.row + 1) * map.tileSize + (seat.seatOffsetY ?? 0);
      if (seat.facing === 'down') {
        assert.equal(seat.chairCoord.row, 5, `${seat.id} chairCoord.row unchanged`);
        assert.equal(chair.sortY, 109, `${seat.id} down chair sortY`);
        assert.equal(chair.subOrder, 0, `${seat.id} down chair subOrder`);
        assert.ok(chair.sortY < visualY, `${seat.id} down chair behind seated agent`);
        assert.ok(chair.sortY < desk.sortY && desk.sortY === 128, `${seat.id} chair behind desk`);
        assert.ok(chair.sortY < pc.sortY && pc.sortY === 128, `${seat.id} chair behind monitor`);
      } else {
        assert.equal(seat.chairCoord.row, 4, `${seat.id} chairCoord.row unchanged`);
        assert.equal(chair.sortY, 79, `${seat.id} up ergo chair foreground sortY`);
        assert.equal(chair.subOrder, 4, `${seat.id} up ergo chair foreground subOrder`);
        assert.ok(chair.sortY > visualY, `${seat.id} up ergo chair occludes seated agent legs`);
      }

      assert.equal(isWalkable(map, seat.chairCoord.col, seat.chairCoord.row), true, seat.id);
      const path = findPath(map, map.waitBenchCoord, seat.chairCoord);
      assertAdjacentPath(map.waitBenchCoord, path);
      assert.deepEqual(path[path.length - 1], seat.chairCoord);
    }

    const loungeSeating = map.furniture.filter(
      (item) =>
        item.zone === 'lounge' &&
        (item.asset.includes('CHAIR') ||
          item.asset === 'CUSHIONED_BENCH' ||
          item.asset === 'WOODEN_BENCH' ||
          item.asset.startsWith('SOFA_')),
    );
    assert.ok(loungeSeating.length > 0);
    for (const item of loungeSeating) {
      assert.equal(item.drawOffsetY, undefined, `lounge seating ${item.id} must not set drawOffsetY`);
      const isForegroundBack = item.asset === 'SOFA_BACK' || item.asset === 'ARMCHAIR_BACK';
      assert.equal(
        item.sortY,
        (item.row + item.h) * map.tileSize + (isForegroundBack ? 1 : -1),
        `lounge seating ${item.id} sortY`,
      );
      assert.equal(item.subOrder, isForegroundBack ? 4 : 0, `lounge seating ${item.id} subOrder`);
    }
  });

  it('uses seated frame 7 for standby/seated idle, locks vacant laptop lid without flicker, and handles desk prop easter eggs', () => {
    const sim = new OfficeSimulation(6, 42);
    sim.syncTasks(
      [
        officeTask({key: 'p-idle', taskId: 'P1', status: 'queued', role: 'planner'}),
        officeTask({key: 'q-run', taskId: 'Q1', status: 'running', role: 'qa'}),
      ],
      {resetAnimations: true},
    );

    const planner = sim.agents.get('p-idle');
    assert.ok(planner);
    // Ensure planner sits at desk in pretend_work (neutral phase -> frame 7).
    const plannerSeat = sim.map.seats.find((s) => s.id === 'planner');
    assert.ok(plannerSeat);
    planner.seatId = plannerSeat.id;
    planner.path = [];
    planner.tileCol = plannerSeat.chairCoord.col;
    planner.tileRow = plannerSeat.chairCoord.row;
    planner.action = 'pretend_work';
    planner.animTime = 0;
    sim.tick(0.05);
    assert.equal(planner.frame, 7, 'pretend_work neutral phase should render seated frame 7');

    // Seated idle also renders frame 7; standing idle renders frame 1.
    planner.action = 'idle';
    sim.tick(0.05);
    assert.equal(planner.frame, 7, 'seated idle should render seated frame 7');

    // Occupied seat never has closed laptop.
    assert.equal(sim.isSeatLaptopClosed('planner'), false);

    // Vacating seat locks laptop lid state without flickering across ticks.
    planner.seatId = null;
    planner.action = 'idle';
    sim.tick(0.05);
    assert.equal(planner.frame, 1, 'unseated idle should render standing frame 1');
    const lockedAfterLeave = sim.isSeatLaptopClosed('planner');
    for (let i = 0; i < 10; i++) {
      sim.tick(0.1);
      assert.equal(sim.isSeatLaptopClosed('planner'), lockedAfterLeave, 'vacant lid must stay locked without flicker');
    }

    // Returning to seat clears closed lid back to false.
    planner.seatId = plannerSeat.id;
    sim.tick(0.05);
    assert.equal(sim.isSeatLaptopClosed('planner'), false, 'returning to seat opens laptop');

    // Lamp defaults: dark follows seatOccupied, light is off.
    const lampItem = sim.map.furniture.find((item) => item.id === 'planner-decor');
    assert.ok(lampItem && lampItem.asset === 'DESK_LAMP_OFF');
    assert.equal(sim.isDeskLampOn(lampItem.id, true, 'dark'), true);
    assert.equal(sim.isDeskLampOn(lampItem.id, false, 'dark'), false);
    assert.equal(sim.isDeskLampOn(lampItem.id, true, 'light'), false);

    // Clicking lamp toggles manual override; occupancy change clears manual override back to auto.
    assert.equal(sim.interactDeskProp(lampItem.id, 'light'), true);
    assert.equal(sim.isDeskLampOn(lampItem.id, true, 'light'), true);
    assert.equal(sim.interactDeskProp(lampItem.id, 'light'), true);
    assert.equal(sim.isDeskLampOn(lampItem.id, true, 'light'), false);
    assert.equal(sim.interactDeskProp(lampItem.id, 'light'), true);
    assert.equal(sim.isDeskLampOn(lampItem.id, true, 'light'), true);
    planner.seatId = null;
    sim.tick(0.05);
    assert.equal(sim.isDeskLampOn(lampItem.id, false, 'light'), false, 'occupancy change resets manual lamp');

    // Desk prop hit testing and priority (agent/pet strictly win over desk props).
    const duck = sim.map.furniture.find((item) => item.id === 'qa-decor');
    assert.ok(duck && duck.asset === 'DESK_DUCK');
    const duckHit = sim.hitTestDetailed(duck.col * sim.map.tileSize + 8, duck.row * sim.map.tileSize + 8);
    assert.ok(duckHit && duckHit.kind === 'desk_prop');
    assert.equal(duckHit.itemId, duck.id);
    assert.equal(duckHit.asset, 'DESK_DUCK');
    assert.equal(duckHit.seatId, 'qa');

    // Lounge coffee (without seatId) must not be hit as desk_prop.
    const loungeCoffee = sim.map.furniture.find((item) => item.asset === 'COFFEE' && !item.seatId);
    assert.ok(loungeCoffee);
    const loungeCoffeeHit = sim.hitTestDetailed(
      loungeCoffee.col * sim.map.tileSize + 8,
      loungeCoffee.row * sim.map.tileSize + 8,
    );
    assert.notEqual(loungeCoffeeHit?.kind, 'desk_prop');

    // Triggering duck bubble creates 1.8s bubble, drives hasActiveMotion, fades over last 0.35s, then expires.
    const qaAgent = sim.agents.get('q-run');
    assert.ok(qaAgent);
    qaAgent.status = 'completed';
    assert.equal(sim.interactDeskProp(duck.id, 'light'), true);
    assert.equal(sim.hasActiveMotion(), true);
    const initialBubbles = sim.getActiveDeskPropBubbles();
    assert.equal(initialBubbles.length, 1);
    assert.equal(initialBubbles[0].itemId, duck.id);
    assert.ok(initialBubbles[0].text === 'Quack!' || initialBubbles[0].text === '🐛?');
    assert.equal(initialBubbles[0].alpha, 1);

    // Advance 1.6s -> 0.2s remaining (< 0.35s fade window).
    for (let i = 0; i < 16; i++) sim.tick(0.1);
    const fading = sim.getActiveDeskPropBubbles();
    assert.equal(fading.length, 1);
    assert.ok(fading[0].alpha > 0 && fading[0].alpha < 1, `expected linear fade alpha, got ${fading[0].alpha}`);

    // Advance another 0.3s -> expired.
    for (let i = 0; i < 3; i++) sim.tick(0.1);
    assert.equal(sim.getActiveDeskPropBubbles().length, 0);
  });

  it('places a 4x2 Chinese 8-ball pool table and cue rack with 4-sided cue clearance at 34, 46, and 58 cols', () => {
    for (const targetCols of [34, 46, 58]) {
      const map = buildOfficeMap({targetCols});
      const span = map.rightLoungeSpan;
      const pool = map.furniture.find(
        (item) => item.asset === 'POOL_TABLE' && item.col >= span.minCol && item.col <= span.maxCol,
      );
      const cueRack = map.furniture.find(
        (item) => item.asset === 'CUE_RACK' && item.col >= span.minCol && item.col <= span.maxCol,
      );
      assert.ok(pool, `expected POOL_TABLE in rightLoungeSpan at ${targetCols} cols`);
      assert.ok(cueRack, `expected CUE_RACK in rightLoungeSpan at ${targetCols} cols`);
      assert.equal(pool.w, 4, `POOL_TABLE width at ${targetCols} cols`);
      assert.equal(pool.h, 2, `POOL_TABLE height at ${targetCols} cols`);
      assert.equal(pool.solid, true);

      // All 4 surrounding sides must have walkable cue clearance tiles.
      for (let col = pool.col; col < pool.col + pool.w; col++) {
        assert.equal(
          isWalkable(map, col, pool.row - 1),
          true,
          `top cue clearance at (${col},${pool.row - 1}) cols=${targetCols}`,
        );
        assert.equal(
          isWalkable(map, col, pool.row + pool.h),
          true,
          `bottom cue clearance at (${col},${pool.row + pool.h}) cols=${targetCols}`,
        );
      }
      for (let row = pool.row; row < pool.row + pool.h; row++) {
        assert.equal(
          isWalkable(map, pool.col - 1, row),
          true,
          `left cue clearance at (${pool.col - 1},${row}) cols=${targetCols}`,
        );
        assert.equal(
          isWalkable(map, pool.col + pool.w, row),
          true,
          `right cue clearance at (${pool.col + pool.w},${row}) cols=${targetCols}`,
        );
      }
    }
  });

  it('places PS5 TV lounge with facing seating and 100% walkable back walkway at 46 and 58 cols', () => {
    for (const targetCols of [46, 58]) {
      const map = buildOfficeMap({targetCols});
      const span = map.rightLoungeSpan;
      for (const asset of [
        'WALL_TV_PS5',
        'TV_CONSOLE_PS5',
        'SLIM_COFFEE_TABLE',
        'SOFA_BACK',
        'ARMCHAIR_BACK',
      ] as const) {
        assert.equal(hasAssetIn(map, asset, span), true, `expected ${asset} at ${targetCols} cols`);
      }

      const sofa = map.furniture.find((item) => item.asset === 'SOFA_BACK');
      const armchair = map.furniture.find((item) => item.asset === 'ARMCHAIR_BACK');
      assert.ok(sofa && armchair);
      assert.equal(sofa.solid, false);
      assert.equal(armchair.solid, false);

      for (let col = sofa.col; col < sofa.col + sofa.w; col++) {
        assert.equal(isWalkable(map, col, sofa.row), true, `sofa walkable at ${col},${sofa.row}`);
        const pose = getLoungeSeatingPoseAt(map, col, sofa.row);
        assert.ok(pose && pose.facing === 'up' && pose.isSofa, `SOFA_BACK pose facing up at ${col}`);
      }
      assert.equal(isWalkable(map, armchair.col, armchair.row), true);
      const armPose = getLoungeSeatingPoseAt(map, armchair.col, armchair.row);
      assert.ok(armPose && armPose.facing === 'up' && armPose.isSofa, 'ARMCHAIR_BACK pose facing up');

      // Rows 6..7 behind the PS5 seating remain 100% walkable across the entire PS5 module.
      const modStart = span.minCol + 6;
      for (let col = modStart; col < modStart + 6; col++) {
        for (const row of [6, 7]) {
          assert.equal(
            isWalkable(map, col, row),
            true,
            `back walkway blocked at (${col},${row}) cols=${targetCols}`,
          );
        }
      }
    }
  });

  it('places meeting room TV, whiteboard, and paired side chairs in left lounge at 46 and 58 cols', () => {
    for (const targetCols of [46, 58]) {
      const map = buildOfficeMap({targetCols});
      const span = map.leftLoungeSpan;
      assert.equal(hasAssetIn(map, 'WALL_TV_MEETING', span), true, `WALL_TV_MEETING cols=${targetCols}`);
      assert.equal(hasAssetIn(map, 'WHITEBOARD', span), true, `WHITEBOARD cols=${targetCols}`);
      const table = map.furniture.find(
        (item) => item.asset === 'TABLE_FRONT' && item.col >= span.minCol && item.col <= span.maxCol,
      );
      assert.ok(table, `TABLE_FRONT cols=${targetCols}`);
      const sideChairs = map.furniture.filter(
        (item) =>
          item.asset === 'WOODEN_CHAIR_SIDE' &&
          item.col >= span.minCol &&
          item.col <= span.maxCol &&
          item.row >= table.row &&
          item.row < table.row + table.h,
      );
      const leftChairs = sideChairs.filter((item) => item.col === table.col - 1);
      const rightChairs = sideChairs.filter((item) => item.col === table.col + table.w);
      assert.ok(leftChairs.length >= 2, `paired left chairs cols=${targetCols}`);
      assert.ok(rightChairs.length >= 2, `paired right chairs cols=${targetCols}`);
    }
  });

  it('enforces zero mechanical cloning and zero empty pots at 58 and 64 cols', () => {
    for (const targetCols of [58, 64]) {
      const map = buildOfficeMap({targetCols});
      const count = (asset: OfficeFurnitureAsset) =>
        map.furniture.filter((item) => item.asset === asset).length;
      assert.equal(count('POOL_TABLE'), 1, `POOL_TABLE count at ${targetCols}`);
      assert.equal(count('ARCADE'), 1, `ARCADE count at ${targetCols}`);
      assert.equal(count('TV_CONSOLE_PS5'), 1, `TV_CONSOLE_PS5 count at ${targetCols}`);
      assert.equal(count('COFFEE_MACHINE'), 1, `COFFEE_MACHINE count at ${targetCols}`);
      assert.equal(count('POT'), 0, `POT count at ${targetCols}`);
    }
  });

  it('always keeps meeting room and PS5 lounge even at narrow targetCols or full overflow seats', () => {
    for (const opts of [{}, {targetCols: 20}, {extraSeats: 6}, {extraSeats: 6, targetCols: 30}]) {
      const map = buildOfficeMap(opts);
      for (const asset of ['WALL_TV_MEETING', 'WHITEBOARD', 'TABLE_FRONT'] as const) {
        assert.equal(hasAssetIn(map, asset, map.leftLoungeSpan), true, `${JSON.stringify(opts)} left ${asset}`);
      }
      for (const asset of ['WALL_TV_PS5', 'TV_CONSOLE_PS5', 'SOFA_BACK', 'ARMCHAIR_BACK'] as const) {
        assert.equal(hasAssetIn(map, asset, map.rightLoungeSpan), true, `${JSON.stringify(opts)} right ${asset}`);
      }
      assertNoSolidOverlap(map);
    }
  });

  it('has zero solid overlaps across every width from 46 to 76 inclusive', () => {
    for (let targetCols = 46; targetCols <= 76; targetCols++) {
      const map = buildOfficeMap({targetCols});
      assert.equal(map.cols, targetCols, `expected cols=${targetCols}`);
      assertNoSolidOverlap(map);
    }
  });
});
