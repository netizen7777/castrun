import type {
  Direction,
  FurniturePlacement,
  GlassPartitionSpan,
  LoungeInteractionTag,
  LoungeSpot,
  OfficeCarpetKind,
  OfficeFloorKind,
  OfficeFurnitureAsset,
  OfficeLayoutMode,
  OfficeLayoutOptions,
  OfficeMap,
  OfficeRole,
  OfficeTaskInput,
  OfficeTile,
  OfficeZone,
  OfficeZoneSpan,
  SeatSlot,
  TileCoord,
} from './types.ts';
import {OFFICE_ROLES, resolveOfficeRole} from './types.ts';

export const TILE_SIZE = 16;
export const BASE_COLS = 46;
export const BASE_ROWS = 8;
export const MAX_EXTRA_SEATS = 6;

export const MIN_OFFICE_HEIGHT = 120;
export const DEFAULT_OFFICE_HEIGHT = 160;
export const OFFICE_HEIGHT_PRESETS = [
  {id: 'S', height: 160},
  {id: 'M', height: 288},
  {id: 'L', height: 420},
] as const;

export function maxOfficeDrawerHeight(viewportHeight?: number): number {
  const vh = viewportHeight ?? (typeof window !== 'undefined' ? window.innerHeight : 800);
  return Math.max(
    MIN_OFFICE_HEIGHT,
    Math.min(Math.max(MIN_OFFICE_HEIGHT, vh - 120), Math.max(420, Math.floor(vh * 0.65))),
  );
}

const AUTO_S_MAX_WIDTH = 640;
const AUTO_M_MAX_WIDTH = 1120;
const AUTO_HYSTERESIS_PX = 24;

/**
 * Pick S (160) / M (288) / L (420) height preset from container width, applying ±24px hysteresis
 * around breakpoints when `currentHeight` already matches a preset.
 */
export function autoHeightForWidth(widthCss: number, currentHeight?: number): number {
  const w = Number.isFinite(widthCss) ? widthCss : 0;
  if (currentHeight === 160) {
    if (w >= AUTO_M_MAX_WIDTH + AUTO_HYSTERESIS_PX) return 420;
    if (w >= AUTO_S_MAX_WIDTH + AUTO_HYSTERESIS_PX) return 288;
    return 160;
  }
  if (currentHeight === 288) {
    if (w < AUTO_S_MAX_WIDTH - AUTO_HYSTERESIS_PX) return 160;
    if (w >= AUTO_M_MAX_WIDTH + AUTO_HYSTERESIS_PX) return 420;
    return 288;
  }
  if (currentHeight === 420) {
    if (w < AUTO_S_MAX_WIDTH - AUTO_HYSTERESIS_PX) return 160;
    if (w < AUTO_M_MAX_WIDTH - AUTO_HYSTERESIS_PX) return 288;
    return 420;
  }
  if (w < AUTO_S_MAX_WIDTH) return 160;
  if (w < AUTO_M_MAX_WIDTH) return 288;
  return 420;
}

/**
 * Compute desired map columns to fill the available CSS viewport width at the given integer zoom.
 * Applies equally across S (1x), M (2x), and L (3x) presets without capping 1x drawers.
 */
export function targetColsForWidth(widthCss: number, zoomLevel: number, tileSize = TILE_SIZE): number {
  const tile = Math.max(1, tileSize);
  const z = Math.max(1, zoomLevel);
  const raw = Math.floor(widthCss / (tile * z));
  return Number.isFinite(raw) ? Math.max(0, raw) : 0;
}

const LEFT_LOUNGE_CORE = 6;
const LEFT_LOUNGE_BASE = 12;
const LEFT_WORK = 8;
const PLANNER = 6;
const RIGHT_WORK_BASE = 8;
const RIGHT_LOUNGE_CORE = 6;
const RIGHT_LOUNGE_BASE = 12;
const PAIR_WIDTH = 4;

const ZONE_FOR: Record<OfficeRole, OfficeZone> = {
  planner: 'arch',
  scout: 'arch',
  builder: 'dev',
  chief: 'dev',
  qa: 'qa',
  reviewer: 'review',
};

const WORK_ROLES: OfficeRole[] = ['planner', 'scout', 'builder', 'chief', 'qa', 'reviewer'];

interface Stamp {
  id: string;
  asset: OfficeFurnitureAsset;
  col: number;
  row: number;
  w: number;
  h: number;
  solid: boolean;
  zone: OfficeZone;
  seatId?: string;
  drawOffsetY?: number;
}

export function computeSeatOffsetY(facing: Direction, chairAsset: OfficeFurnitureAsset): number {
  if (facing === 'down') return 14;
  if (
    facing === 'up' &&
    (chairAsset === 'ERGO_CHAIR_BACK' ||
      chairAsset === 'ERGO_CHAIR_EXEC_BACK' ||
      chairAsset === 'CUSHIONED_CHAIR_BACK')
  ) {
    return -2;
  }
  if (facing === 'up' && chairAsset === 'WOODEN_CHAIR_BACK') return 0;
  return 0;
}

interface SpotSeed {
  col: number;
  row: number;
  side: 'left' | 'right';
  tag: LoungeInteractionTag;
  facing?: Direction;
}

type StatusBucket = 'running' | 'completed' | 'failed' | 'queued';

function statusBucket(status: string): StatusBucket {
  const s = (status || '').toLowerCase();
  if (s === 'running' || s === 'in_progress' || s === 'started' || s === 'active') return 'running';
  if (s === 'completed' || s === 'done' || s === 'succeeded' || s === 'success') return 'completed';
  if (
    s === 'failed' ||
    s === 'error' ||
    s === 'timeout' ||
    s === 'cancelled' ||
    s === 'canceled' ||
    s === 'aborted'
  ) {
    return 'failed';
  }
  return 'queued';
}

function hasBrowserLock(locks: readonly string[] | null | undefined): boolean {
  if (!locks || locks.length === 0) return false;
  return locks.some((lock) => lock.toLowerCase().includes('browser'));
}

function seatedCount(tasks: readonly OfficeTaskInput[]): number {
  let count = 0;
  for (const task of tasks) {
    const bucket = statusBucket(task.status);
    if (bucket === 'running' || bucket === 'failed') count += 1;
  }
  return count;
}

/**
 * Max same-layer width of one run. A dependency cycle drops every edge in that
 * run so the tasks are treated as independent.
 */
function runConcurrency(tasks: readonly OfficeTaskInput[]): number {
  const count = tasks.length;
  if (count === 0) return 0;

  const indegree = new Map<string, number>();
  const children = new Map<string, string[]>();
  const idByTaskId = new Map<string, string>();
  const idByKey = new Map<string, string>();
  const ids: string[] = [];

  for (let i = 0; i < count; i++) {
    const id = String(i);
    ids.push(id);
    indegree.set(id, 0);
    children.set(id, []);
    const task = tasks[i];
    if (!idByTaskId.has(task.taskId)) idByTaskId.set(task.taskId, id);
    if (!idByKey.has(task.key)) idByKey.set(task.key, id);
  }

  for (let i = 0; i < count; i++) {
    const seen = new Set<string>();
    for (const dep of tasks[i].dependsOn ?? []) {
      const depId = idByTaskId.get(dep) ?? idByKey.get(dep);
      if (!depId || seen.has(depId)) continue;
      seen.add(depId);
      indegree.set(ids[i], (indegree.get(ids[i]) ?? 0) + 1);
      const kids = children.get(depId);
      if (kids) kids.push(ids[i]);
    }
  }

  let frontier = ids.filter((id) => (indegree.get(id) ?? 0) === 0);
  let processed = 0;
  let maxWidth = 0;
  let steps = 0;
  while (frontier.length > 0 && steps <= count) {
    steps += 1;
    maxWidth = Math.max(maxWidth, frontier.length);
    processed += frontier.length;
    const next: string[] = [];
    for (const id of frontier) {
      for (const child of children.get(id) ?? []) {
        const left = (indegree.get(child) ?? 0) - 1;
        indegree.set(child, left);
        if (left === 0) next.push(child);
      }
    }
    frontier = next;
  }

  if (processed !== count) return count;
  return maxWidth;
}

function dagConcurrency(tasks: readonly OfficeTaskInput[]): number {
  const groups = new Map<string, OfficeTaskInput[]>();
  for (const task of tasks) {
    const runId = task.runId || '';
    const list = groups.get(runId);
    if (list) list.push(task);
    else groups.set(runId, [task]);
  }
  let sum = 0;
  for (const group of groups.values()) sum += runConcurrency(group);
  return sum;
}

/** DAG layer width summed across runs, then raised to the number of occupied seats. */
export function computeTaskConcurrency(tasks: readonly OfficeTaskInput[]): number {
  return Math.max(dagConcurrency(tasks), seatedCount(tasks));
}

/**
 * One permanent desk per role, plus overflow clones so every task (including serial
 * queued/completed tasks of the same role) gets its own dedicated workstation up to MAX_EXTRA_SEATS.
 */
export function planOfficeLayout(
  tasks: readonly OfficeTaskInput[],
  targetCols?: number | null,
): OfficeLayoutOptions {
  const byRole = new Map<OfficeRole, number>();
  for (const role of OFFICE_ROLES) byRole.set(role, 0);
  let loungeCapacity = 0;
  let browserTasks = 0;
  for (const task of tasks) {
    const role = resolveOfficeRole(task);
    byRole.set(role, (byRole.get(role) ?? 0) + 1);
    const bucket = statusBucket(task.status);
    if (bucket === 'queued' || bucket === 'completed') loungeCapacity += 1;
    if (hasBrowserLock(task.resourceLocks)) browserTasks += 1;
  }
  let extraSeats = 0;
  for (const count of byRole.values()) {
    if (count > 1) extraSeats += count - 1;
  }
  extraSeats = Math.min(MAX_EXTRA_SEATS, extraSeats);
  const mode: OfficeLayoutMode = dagConcurrency(tasks) <= 1 ? 'serial' : 'parallel';
  const options: OfficeLayoutOptions = {
    mode,
    requiredSeats: 6 + extraSeats,
    extraSeats,
    hasBrowserLockContention: browserTasks >= 2,
    loungeCapacity,
  };
  if (targetCols != null && Number.isFinite(targetCols)) {
    options.targetCols = Math.max(0, Math.floor(targetCols));
  }
  return options;
}

function isSeating(asset: OfficeFurnitureAsset): boolean {
  return (
    asset.startsWith('ERGO_CHAIR_') ||
    asset.includes('CHAIR') ||
    asset === 'ARMCHAIR_BACK' ||
    asset === 'CUSHIONED_BENCH' ||
    asset === 'WOODEN_BENCH' ||
    asset.startsWith('SOFA_')
  );
}

function isTabletop(asset: OfficeFurnitureAsset): boolean {
  return (
    asset.startsWith('PC_') ||
    asset.startsWith('MONITOR_') ||
    asset.startsWith('MACBOOK_') ||
    (asset.startsWith('DESK_') && asset !== 'DESK_FRONT') ||
    asset === 'COFFEE' ||
    asset === 'COFFEE_MACHINE'
  );
}

function isSupport(asset: OfficeFurnitureAsset): boolean {
  return (
    asset === 'DESK_FRONT' ||
    asset === 'COFFEE_TABLE' ||
    asset === 'SLIM_COFFEE_TABLE' ||
    asset === 'SMALL_TABLE_FRONT' ||
    asset === 'TABLE_FRONT'
  );
}

function findSupportBottom(item: Stamp, items: readonly Stamp[]): number | null {
  for (const other of items) {
    if (other.id === item.id) continue;
    if (!isSupport(other.asset)) continue;
    if (
      item.col >= other.col &&
      item.col < other.col + other.w &&
      item.row >= other.row &&
      item.row < other.row + other.h
    ) {
      return (other.row + other.h) * TILE_SIZE;
    }
  }
  return null;
}

function annotate(items: Stamp[]): FurniturePlacement[] {
  return items.map((item) => {
    let sortY = (item.row + item.h) * TILE_SIZE;
    let subOrder = 1;
    if (
      (item.seatId &&
        (item.asset === 'ERGO_CHAIR_BACK' || item.asset === 'ERGO_CHAIR_EXEC_BACK')) ||
      item.asset === 'SOFA_BACK' ||
      item.asset === 'ARMCHAIR_BACK'
    ) {
      sortY = (item.row + item.h) * TILE_SIZE + (item.drawOffsetY ?? 0) + 1;
      subOrder = 4;
    } else if (isSeating(item.asset)) {
      sortY = (item.row + item.h) * TILE_SIZE + (item.drawOffsetY ?? 0) - 1;
      subOrder = 0;
    } else if (isTabletop(item.asset)) {
      const support = findSupportBottom(item, items);
      if (support !== null) {
        sortY = support;
        subOrder = 2;
      }
    }
    return {...item, sortY, subOrder};
  });
}

function solidAt(items: readonly Stamp[], col: number, row: number): boolean {
  for (const item of items) {
    if (!item.solid) continue;
    if (col >= item.col && col < item.col + item.w && row >= item.row && row < item.row + item.h) {
      return true;
    }
  }
  return false;
}

interface ResolvedLayout {
  mode: OfficeLayoutMode;
  overflow: number;
  targetCols: number | null;
}

function resolveOptions(input: number | OfficeLayoutOptions | undefined): ResolvedLayout {
  const raw: OfficeLayoutOptions = typeof input === 'number' ? {requiredSeats: input} : (input ?? {});
  const requested = Number.isFinite(raw.requiredSeats) ? Math.floor(raw.requiredSeats as number) : 6;
  const mode: OfficeLayoutMode =
    raw.mode ??
    ((Number.isFinite(raw.requiredSeats) ? Math.floor(raw.requiredSeats as number) : 1) <= 1 ? 'serial' : 'parallel');
  const overflow =
    raw.extraSeats != null && Number.isFinite(raw.extraSeats)
      ? Math.max(0, Math.floor(raw.extraSeats))
      : Math.max(0, requested - 6);
  const targetCols =
    raw.targetCols != null && Number.isFinite(raw.targetCols) ? Math.max(0, Math.floor(raw.targetCols)) : null;
  return {mode, overflow, targetCols};
}

const OVERFLOW_DECOR_CYCLE: readonly OfficeFurnitureAsset[] = [
  'DESK_SUCCULENT',
  'DESK_LAMP_OFF',
  'DESK_DUCK',
  'DESK_LUCKY_CAT',
  'DESK_BOOKS',
  'COFFEE',
];

type DeskMonitorPos = 'left' | 'center' | 'right';
type DeskMonitorOrientation = 'landscape' | 'portrait';

interface OverflowScreenLayout {
  monitorPos: DeskMonitorPos;
  monitorOrientation: DeskMonitorOrientation;
  laptopSide?: 'left' | 'right';
}

const OVERFLOW_SCREEN_CYCLE: readonly OverflowScreenLayout[] = [
  {monitorPos: 'left', monitorOrientation: 'portrait'},
  {monitorPos: 'right', monitorOrientation: 'landscape'},
  {monitorPos: 'center', monitorOrientation: 'landscape', laptopSide: 'left'},
  {monitorPos: 'right', monitorOrientation: 'portrait'},
  {monitorPos: 'left', monitorOrientation: 'landscape'},
  {monitorPos: 'center', monitorOrientation: 'landscape', laptopSide: 'right'},
];

function addDesk(
  items: Stamp[],
  seats: SeatSlot[],
  spec: {
    id: string;
    col: number;
    row: number;
    chairRow: number;
    chairAsset: OfficeFurnitureAsset;
    facing: Direction;
    zone: OfficeZone;
    role: OfficeRole | null;
    laptopFinish: 'silver' | 'gray';
    monitorPos: DeskMonitorPos;
    monitorOrientation: DeskMonitorOrientation;
    laptopSide?: 'left' | 'right';
    decorAsset: OfficeFurnitureAsset;
  },
): void {
  const {
    id,
    col,
    row,
    chairRow,
    chairAsset,
    facing,
    zone,
    laptopFinish,
    monitorPos,
    monitorOrientation,
    laptopSide,
    decorAsset,
  } = spec;
  // Centered external monitors must always stay landscape; portrait monitors are side-mounted only.
  const effectiveOrientation: DeskMonitorOrientation =
    monitorPos === 'center' ? 'landscape' : monitorOrientation;
  const monitorAsset: OfficeFurnitureAsset =
    facing === 'down'
      ? effectiveOrientation === 'portrait'
        ? 'MONITOR_PORTRAIT_BACK'
        : 'MONITOR_BACK'
      : effectiveOrientation === 'portrait'
        ? 'MONITOR_PORTRAIT_FRONT_OFF'
        : 'MONITOR_FRONT_OFF';
  const laptopAsset: OfficeFurnitureAsset =
    facing === 'down'
      ? laptopFinish === 'gray'
        ? 'MACBOOK_GRAY_BACK'
        : 'MACBOOK_SILVER_BACK'
      : laptopFinish === 'gray'
        ? 'MACBOOK_GRAY_FRONT_OFF'
        : 'MACBOOK_SILVER_FRONT_OFF';
  let monitorCol: number;
  let laptopCol: number;
  let decorCol: number;
  if (monitorPos === 'center') {
    const resolvedLaptopSide = laptopSide ?? 'left';
    monitorCol = col + 1;
    laptopCol = resolvedLaptopSide === 'left' ? col : col + 2;
    decorCol = resolvedLaptopSide === 'left' ? col + 2 : col;
  } else if (monitorPos === 'left') {
    monitorCol = col;
    laptopCol = col + 1;
    decorCol = col + 2;
  } else {
    monitorCol = col + 2;
    laptopCol = col + 1;
    decorCol = col;
  }
  const seatOffsetY = computeSeatOffsetY(facing, chairAsset);
  items.push(
    {
      id: `${id}-desk`,
      asset: 'DESK_FRONT',
      col,
      row,
      w: 3,
      h: 2,
      solid: true,
      zone,
      seatId: id,
    },
    {
      id: `${id}-pc`,
      asset: monitorAsset,
      col: monitorCol,
      row,
      w: 1,
      h: 1,
      solid: false,
      zone,
      seatId: id,
    },
    {
      id: `${id}-laptop`,
      asset: laptopAsset,
      col: laptopCol,
      row,
      w: 1,
      h: 1,
      solid: false,
      zone,
      seatId: id,
    },
    {
      id: `${id}-decor`,
      asset: decorAsset,
      col: decorCol,
      row,
      w: 1,
      h: 1,
      solid: false,
      zone,
      seatId: id,
    },
    {
      id: `${id}-chair`,
      asset: chairAsset,
      col: col + 1,
      row: chairRow,
      w: 1,
      h: 1,
      solid: false,
      zone,
      seatId: id,
      drawOffsetY: seatOffsetY,
    },
  );
  seats.push({
    id,
    zone,
    rolePreference: spec.role ? [spec.role] : [...WORK_ROLES],
    chairCoord: {col: col + 1, row: chairRow},
    pcCoord: {col: col + 1, row},
    facing,
    seatOffsetY,
  });
}

function place(
  items: Stamp[],
  id: string,
  asset: OfficeFurnitureAsset,
  col: number,
  row: number,
  w: number,
  h: number,
  solid: boolean,
  zone: OfficeZone,
): void {
  items.push({id, asset, col, row, w, h, solid, zone});
}

function placeLeftCore(items: Stamp[], seeds: SpotSeed[], origin: number): void {
  // Wall: curated 4/6 panoramic windows framing the central pantry bookshelf
  place(items, 'left-window-a', 'WINDOW_DAY', origin, 0, 2, 2, true, 'lounge');
  place(items, 'left-shelf', 'BOOKSHELF', origin + 2, 0, 2, 1, true, 'lounge');
  place(items, 'left-window-b', 'WINDOW_DAY', origin + 4, 0, 2, 2, true, 'lounge');
  // Floor: coffee pantry bar with clean sightlines (no cramped rear chair, no empty pot)
  place(items, 'left-table', 'COFFEE_TABLE', origin, 2, 2, 2, true, 'lounge');
  place(items, 'left-machine', 'COFFEE_MACHINE', origin, 2, 1, 1, false, 'lounge');
  place(items, 'left-coffee', 'COFFEE', origin + 1, 2, 1, 1, false, 'lounge');
  place(items, 'left-cooler', 'WATER_COOLER', origin + 2, 2, 1, 2, true, 'lounge');
  place(items, 'left-snack', 'SNACK_BAR', origin + 3, 2, 2, 1, true, 'lounge');
  place(items, 'left-plant', 'PLANT', origin + 5, 2, 1, 2, true, 'lounge');
  place(items, 'left-bench', 'WOODEN_BENCH', origin + 1, 4, 1, 1, false, 'lounge');
  seeds.push(
    {col: origin + 1, row: 4, side: 'left', tag: 'coffee', facing: 'up'},
    {col: origin + 4, row: 4, side: 'left', tag: 'coffee', facing: 'up'},
  );
}

function placeRightCore(items: Stamp[], seeds: SpotSeed[], origin: number): void {
  // Wall: wall-mounted cue rack + 4-col panoramic window overlooking the billiard club
  place(items, 'right-cue-rack', 'CUE_RACK', origin + 1, 0, 1, 2, true, 'lounge');
  place(items, 'right-window-a', 'WINDOW_DAY', origin + 2, 0, 2, 2, true, 'lounge');
  place(items, 'right-window-b', 'WINDOW_DAY', origin + 4, 0, 2, 2, true, 'lounge');
  // Floor: 4x2 Chinese 8-ball pool table with full 4-sided cue clearance + centered spectator sofa.
  // CAT_TREE uses a 1-tile base footprint at row 2 (sprite rises cleanly against the blank wall col 0)
  // so (origin, row 3) remains an open walkway into the upper pool side and spectator sofa.
  place(items, 'right-cat', 'CAT_TREE', origin, 2, 1, 1, true, 'lounge');
  place(items, 'right-sofa', 'SOFA_FRONT', origin + 2, 2, 2, 1, false, 'lounge');
  place(items, 'right-arcade', 'ARCADE', origin + 5, 2, 1, 2, true, 'lounge');
  place(items, 'right-pool-table', 'POOL_TABLE', origin + 1, 4, 4, 2, true, 'lounge');
  seeds.push(
    {col: origin + 2, row: 2, side: 'right', tag: 'sofa', facing: 'down'},
    {col: origin + 1, row: 3, side: 'right', tag: 'pool', facing: 'down'},
    {col: origin + 3, row: 6, side: 'right', tag: 'pool', facing: 'up'},
    {col: origin + 5, row: 4, side: 'right', tag: 'arcade', facing: 'up'},
  );
}

function placeLeftModule(items: Stamp[], seeds: SpotSeed[], origin: number, dist: number): void {
  const zone: OfficeZone = 'lounge';
  if (dist === 0) {
    // Module directly adjacent to Left Core is always the Conference & Meeting Room
    place(items, `left-mod-${dist}-window`, 'WINDOW_DAY', origin, 0, 2, 2, true, zone);
    place(items, `left-mod-${dist}-tv`, 'WALL_TV_MEETING', origin + 2, 0, 2, 2, true, zone);
    place(items, `left-mod-${dist}-whiteboard`, 'WHITEBOARD', origin + 4, 0, 2, 2, true, zone);
    place(items, `left-mod-${dist}-table`, 'TABLE_FRONT', origin + 1, 2, 3, 4, true, zone);
    place(items, `left-mod-${dist}-coffee`, 'COFFEE', origin + 2, 3, 1, 1, false, zone);
    place(items, `left-mod-${dist}-books`, 'DESK_BOOKS', origin + 3, 3, 1, 1, false, zone);
    place(items, `left-mod-${dist}-chair-l1`, 'WOODEN_CHAIR_SIDE', origin, 3, 1, 1, false, zone);
    place(items, `left-mod-${dist}-chair-l2`, 'WOODEN_CHAIR_SIDE', origin, 4, 1, 1, false, zone);
    place(items, `left-mod-${dist}-chair-r1`, 'WOODEN_CHAIR_SIDE', origin + 4, 3, 1, 1, false, zone);
    place(items, `left-mod-${dist}-chair-r2`, 'WOODEN_CHAIR_SIDE', origin + 4, 4, 1, 1, false, zone);
    seeds.push(
      {col: origin, row: 4, side: 'left', tag: 'book', facing: 'right'},
      {col: origin + 4, row: 4, side: 'left', tag: 'book', facing: 'left'},
    );
    return;
  }
  // Ultra-wide extension modules (dist >= 1): Serene Reading Galleries
  place(items, `left-mod-${dist}-shelf`, 'DOUBLE_BOOKSHELF', origin, 0, 2, 2, true, zone);
  place(items, `left-mod-${dist}-window`, 'WINDOW_DAY', origin + 2, 0, 2, 2, true, zone);
  place(items, `left-mod-${dist}-painting`, 'SMALL_PAINTING', origin + 5, 0, 1, 2, true, zone);
  place(items, `left-mod-${dist}-plant`, 'LARGE_PLANT', origin, 2, 2, 3, true, zone);
  place(items, `left-mod-${dist}-chair`, 'WOODEN_CHAIR_SIDE', origin + 2, 4, 1, 1, false, zone);
  place(items, `left-mod-${dist}-table`, 'COFFEE_TABLE', origin + 3, 4, 2, 2, true, zone);
  place(items, `left-mod-${dist}-books`, 'DESK_BOOKS', origin + 3, 4, 1, 1, false, zone);
  place(items, `left-mod-${dist}-lamp`, 'DESK_LAMP_OFF', origin + 4, 4, 1, 1, false, zone);
  seeds.push({col: origin + 2, row: 4, side: 'left', tag: 'book', facing: 'right'});
}

function placeRightModule(items: Stamp[], seeds: SpotSeed[], origin: number, index: number): void {
  const zone: OfficeZone = 'lounge';
  if (index === 0) {
    // Wide module 0: PS5 Big-Screen TV & Cognac Sofa/Armchair Lounge (rows 6..7 open walkway behind)
    place(items, `right-mod-${index}-tv`, 'WALL_TV_PS5', origin, 0, 3, 2, true, zone);
    place(items, `right-mod-${index}-window`, 'WINDOW_DAY', origin + 3, 0, 2, 2, true, zone);
    place(items, `right-mod-${index}-painting`, 'SMALL_PAINTING_2', origin + 5, 0, 1, 2, true, zone);
    place(items, `right-mod-${index}-console`, 'TV_CONSOLE_PS5', origin, 2, 3, 1, true, zone);
    place(items, `right-mod-${index}-table`, 'SLIM_COFFEE_TABLE', origin, 3, 2, 1, true, zone);
    place(items, `right-mod-${index}-sofa`, 'SOFA_BACK', origin, 5, 2, 1, false, zone);
    place(items, `right-mod-${index}-armchair`, 'ARMCHAIR_BACK', origin + 2, 5, 1, 1, false, zone);
    place(items, `right-mod-${index}-plant`, 'LARGE_PLANT', origin + 4, 2, 2, 3, true, zone);
    seeds.push(
      {col: origin, row: 5, side: 'right', tag: 'ps5', facing: 'up'},
      {col: origin + 2, row: 5, side: 'right', tag: 'ps5', facing: 'up'},
    );
    return;
  }
  // Ultra-wide extension modules (index >= 1): Serene Reading Galleries
  place(items, `right-mod-${index}-shelf`, 'DOUBLE_BOOKSHELF', origin, 0, 2, 2, true, zone);
  place(items, `right-mod-${index}-window`, 'WINDOW_DAY', origin + 2, 0, 2, 2, true, zone);
  place(items, `right-mod-${index}-painting`, 'SMALL_PAINTING', origin + 5, 0, 1, 2, true, zone);
  place(items, `right-mod-${index}-chair`, 'WOODEN_CHAIR_SIDE', origin + 1, 4, 1, 1, false, zone);
  place(items, `right-mod-${index}-table`, 'SMALL_TABLE_FRONT', origin + 2, 4, 2, 2, true, zone);
  place(items, `right-mod-${index}-lamp`, 'DESK_LAMP_OFF', origin + 2, 4, 1, 1, false, zone);
  place(items, `right-mod-${index}-books`, 'DESK_BOOKS', origin + 3, 4, 1, 1, false, zone);
  place(items, `right-mod-${index}-plant`, 'PLANT_2', origin + 5, 2, 1, 2, true, zone);
  seeds.push({col: origin + 1, row: 4, side: 'right', tag: 'book', facing: 'right'});
}

function placeTail(items: Stamp[], origin: number, width: number, side: 'left' | 'right'): void {
  if (width <= 0) return;
  const zone: OfficeZone = 'lounge';
  const prefix = side === 'left' ? 'left-tail' : 'right-tail';
  if (width >= 2) {
    const winCol = origin + Math.floor((width - 2) / 2);
    place(items, `${prefix}-window`, 'WINDOW_DAY', winCol, 0, 2, 2, true, zone);
  }
  if (width >= 3) {
    const plantCol = side === 'left' ? origin : origin + width - 1;
    if (!solidAt(items, plantCol, 2) && !solidAt(items, plantCol, 3)) {
      place(items, `${prefix}-plant`, 'PLANT_2', plantCol, 2, 1, 2, true, zone);
    }
  }
}

const TAG_PRIORITY: Record<LoungeInteractionTag, number> = {
  coffee: 0,
  ps5: 1,
  pool: 2,
  book: 3,
  sofa: 4,
  arcade: 5,
  plant: 6,
};

export interface LoungeSeatingPose {
  item: FurniturePlacement;
  facing?: Direction;
  seatOffsetX: number;
  seatOffsetY: number;
  isSofa: boolean;
}

function hasFurnitureSupportOnSide(
  furniture: readonly Pick<FurniturePlacement, 'id' | 'asset' | 'col' | 'row' | 'w' | 'h'>[],
  item: Pick<FurniturePlacement, 'id' | 'col' | 'row' | 'w' | 'h'>,
  dir: -1 | 1,
): boolean {
  const checkCol = dir < 0 ? item.col - 1 : item.col + item.w;
  return furniture.some(
    (other) =>
      other.id !== item.id &&
      isSupport(other.asset) &&
      checkCol >= other.col &&
      checkCol < other.col + other.w &&
      item.row < other.row + other.h &&
      item.row + item.h > other.row,
  );
}

/**
 * Resolve seated pose (facing + visual X/Y offsets) for any non-workstation seating tile
 * (lounge sofa, wooden chair, cushioned chair, wooden/cushioned bench).
 */
export function getLoungeSeatingPoseAt(
  map: Pick<OfficeMap, 'furniture'>,
  col: number,
  row: number,
): LoungeSeatingPose | null {
  for (const item of map.furniture) {
    if (item.seatId || !isSeating(item.asset)) continue;
    if (col < item.col || col >= item.col + item.w || row < item.row || row >= item.row + item.h) {
      continue;
    }
    if (item.asset === 'SOFA_FRONT') {
      return {item, facing: 'down', seatOffsetX: 0, seatOffsetY: -3, isSofa: true};
    }
    if (item.asset === 'SOFA_BACK' || item.asset === 'ARMCHAIR_BACK') {
      return {item, facing: 'up', seatOffsetX: 0, seatOffsetY: -2, isSofa: true};
    }
    if (item.asset === 'SOFA_SIDE') {
      const facesLeft =
        hasFurnitureSupportOnSide(map.furniture, item, -1) &&
        !hasFurnitureSupportOnSide(map.furniture, item, 1);
      return {
        item,
        facing: facesLeft ? 'left' : 'right',
        seatOffsetX: facesLeft ? 2 : -2,
        seatOffsetY: -2,
        isSofa: true,
      };
    }
    if (item.asset === 'WOODEN_CHAIR_FRONT' || item.asset === 'CUSHIONED_CHAIR_FRONT') {
      return {item, facing: 'down', seatOffsetX: 0, seatOffsetY: -3, isSofa: false};
    }
    if (item.asset === 'WOODEN_CHAIR_BACK' || item.asset === 'CUSHIONED_CHAIR_BACK') {
      return {item, facing: 'up', seatOffsetX: 0, seatOffsetY: -2, isSofa: false};
    }
    if (item.asset === 'WOODEN_CHAIR_SIDE' || item.asset === 'CUSHIONED_CHAIR_SIDE') {
      const facesLeft =
        hasFurnitureSupportOnSide(map.furniture, item, -1) &&
        !hasFurnitureSupportOnSide(map.furniture, item, 1);
      return {
        item,
        facing: facesLeft ? 'left' : 'right',
        seatOffsetX: facesLeft ? 2 : -2,
        seatOffsetY: -3,
        isSofa: false,
      };
    }
    if (item.asset === 'WOODEN_BENCH' || item.asset === 'CUSHIONED_BENCH') {
      return {item, seatOffsetX: 0, seatOffsetY: -2, isSofa: false};
    }
  }
  return null;
}

function hasSupportOnSide(items: readonly Stamp[], item: Stamp, dir: -1 | 1): boolean {
  return hasFurnitureSupportOnSide(items, item, dir);
}

function resolveLoungeSeatingAt(
  items: readonly Stamp[],
  col: number,
  row: number,
): {facing?: Direction; seated: boolean; seatOffsetX?: number; seatOffsetY: number} | null {
  for (const item of items) {
    if (!isSeating(item.asset)) continue;
    if (col < item.col || col >= item.col + item.w || row < item.row || row >= item.row + item.h) {
      continue;
    }
    if (item.asset === 'SOFA_FRONT') return {facing: 'down', seated: true, seatOffsetY: -3};
    if (item.asset === 'SOFA_BACK' || item.asset === 'ARMCHAIR_BACK') {
      return {facing: 'up', seated: true, seatOffsetX: 0, seatOffsetY: -2};
    }
    if (item.asset === 'SOFA_SIDE') {
      const facesLeft = hasSupportOnSide(items, item, -1) && !hasSupportOnSide(items, item, 1);
      return {
        facing: facesLeft ? 'left' : 'right',
        seated: true,
        seatOffsetX: facesLeft ? 2 : -2,
        seatOffsetY: -2,
      };
    }
    if (item.asset === 'WOODEN_CHAIR_FRONT' || item.asset === 'CUSHIONED_CHAIR_FRONT') {
      return {facing: 'down', seated: true, seatOffsetY: -3};
    }
    if (item.asset === 'WOODEN_CHAIR_BACK' || item.asset === 'CUSHIONED_CHAIR_BACK') {
      return {facing: 'up', seated: true, seatOffsetY: -2};
    }
    if (item.asset === 'WOODEN_CHAIR_SIDE' || item.asset === 'CUSHIONED_CHAIR_SIDE') {
      const facesLeft = hasSupportOnSide(items, item, -1) && !hasSupportOnSide(items, item, 1);
      return {
        facing: facesLeft ? 'left' : 'right',
        seated: true,
        seatOffsetX: facesLeft ? 2 : -2,
        seatOffsetY: -3,
      };
    }
    if (item.asset === 'WOODEN_BENCH' || item.asset === 'CUSHIONED_BENCH') {
      return {seated: true, seatOffsetY: -2};
    }
  }
  return null;
}

function pickSpots(
  items: readonly Stamp[],
  seeds: readonly SpotSeed[],
  side: 'left' | 'right',
  minCol: number,
  maxCol: number,
): LoungeSpot[] {
  const ordered = [...seeds]
    .filter((seed) => seed.side === side)
    .sort((a, b) => TAG_PRIORITY[a.tag] - TAG_PRIORITY[b.tag] || a.col - b.col || a.row - b.row);
  for (let col = minCol; col <= maxCol; col++) {
    for (const row of [7, 6, 5, 4]) {
      ordered.push({col, row, side, tag: 'plant'});
    }
  }
  const spots: LoungeSpot[] = [];
  const takenCols: number[] = [];
  const seen = new Set<string>();
  for (const seed of ordered) {
    const key = `${seed.col},${seed.row}`;
    if (seen.has(key)) continue;
    seen.add(key);
    if (seed.col < minCol || seed.col > maxCol || seed.row < 2 || seed.row >= BASE_ROWS) continue;
    if (solidAt(items, seed.col, seed.row)) continue;
    if (takenCols.some((col) => Math.abs(col - seed.col) < 2)) continue;
    const seating = resolveLoungeSeatingAt(items, seed.col, seed.row);
    const spot: LoungeSpot = {
      col: seed.col,
      row: seed.row,
      side,
      tag: seed.tag,
      facing: seating?.facing ?? seed.facing,
    };
    if (seating) {
      spot.seated = true;
      if (seating.seatOffsetX !== undefined) spot.seatOffsetX = seating.seatOffsetX;
      spot.seatOffsetY = seating.seatOffsetY;
    }
    spots.push(spot);
    takenCols.push(seed.col);
  }
  spots.sort((a, b) => a.col - b.col || a.row - b.row);
  return spots;
}

/**
 * Five-segment studio: left lounge, left work, planner glass office, right work, right lounge.
 * Extra `targetCols` split across the two lounges. Overflow desks grow the right work wing in 4-col pairs.
 */
export function buildOfficeMap(input: number | OfficeLayoutOptions = {}): OfficeMap {
  const options = resolveOptions(input);
  const overflowPairs = Math.ceil(options.overflow / 2);
  const rightWorkCols = RIGHT_WORK_BASE + overflowPairs * PAIR_WIDTH;
  const minRequiredCols = LEFT_LOUNGE_BASE + LEFT_WORK + PLANNER + rightWorkCols + RIGHT_LOUNGE_BASE;
  const cols = Math.max(minRequiredCols, options.targetCols ?? 0);
  const extra = cols - minRequiredCols;
  const extraLeft = Math.floor(extra / 2);
  const extraRight = extra - extraLeft;
  const leftLoungeCols = LEFT_LOUNGE_BASE + extraLeft;
  const rightLoungeCols = RIGHT_LOUNGE_BASE + extraRight;
  const leftWorkCol = leftLoungeCols;
  const plannerCol = leftWorkCol + LEFT_WORK;
  const rightWorkCol = plannerCol + PLANNER;
  const rightLoungeCol = rightWorkCol + rightWorkCols;
  const centerFocusCol = plannerCol + 3;

  const items: Stamp[] = [];
  const seats: SeatSlot[] = [];
  const seeds: SpotSeed[] = [];

  const leftCore = leftWorkCol - LEFT_LOUNGE_CORE;
  placeLeftCore(items, seeds, leftCore);
  let leftDist = 0;
  let leftCursor = leftCore - 6;
  while (leftCursor >= 0) {
    placeLeftModule(items, seeds, leftCursor, leftDist);
    leftDist += 1;
    leftCursor -= 6;
  }
  const leftTailWidth = leftCursor + 6;
  placeTail(items, 0, leftTailWidth, 'left');

  addDesk(items, seats, {
    id: 'scout',
    col: leftWorkCol,
    row: 2,
    chairRow: 4,
    chairAsset: 'ERGO_CHAIR_BACK',
    facing: 'up',
    zone: 'arch',
    role: 'scout',
    laptopFinish: 'silver',
    monitorPos: 'center',
    monitorOrientation: 'landscape',
    laptopSide: 'right',
    decorAsset: 'DESK_BOOKS',
  });
  addDesk(items, seats, {
    id: 'reviewer',
    col: leftWorkCol + 4,
    row: 2,
    chairRow: 4,
    chairAsset: 'ERGO_CHAIR_BACK',
    facing: 'up',
    zone: 'review',
    role: 'reviewer',
    laptopFinish: 'silver',
    monitorPos: 'right',
    monitorOrientation: 'landscape',
    decorAsset: 'DESK_CACTUS',
  });
  addDesk(items, seats, {
    id: 'qa',
    col: leftWorkCol + 1,
    row: 6,
    chairRow: 5,
    chairAsset: 'ERGO_CHAIR_FRONT',
    facing: 'down',
    zone: 'qa',
    role: 'qa',
    laptopFinish: 'silver',
    monitorPos: 'left',
    monitorOrientation: 'portrait',
    decorAsset: 'DESK_DUCK',
  });
  place(items, 'scout-shelf', 'DOUBLE_BOOKSHELF', leftWorkCol, 0, 2, 2, true, 'arch');
  place(items, 'left-work-window-a', 'WINDOW_DAY', leftWorkCol + 2, 0, 2, 2, true, 'arch');
  place(items, 'reviewer-shelf', 'BOOKSHELF', leftWorkCol + 4, 0, 2, 1, true, 'review');
  place(items, 'left-work-window-b', 'WINDOW_DAY', leftWorkCol + 6, 0, 2, 2, true, 'review');
  place(items, 'reviewer-bin', 'BIN', leftWorkCol + 7, 2, 1, 1, true, 'review');
  const waitBenchCoord: TileCoord = {col: leftWorkCol + 4, row: 6};
  place(items, 'qa-bench', 'CUSHIONED_BENCH', waitBenchCoord.col, waitBenchCoord.row, 1, 1, false, 'qa');

  addDesk(items, seats, {
    id: 'planner',
    col: plannerCol + 1,
    row: 2,
    chairRow: 4,
    chairAsset: 'ERGO_CHAIR_EXEC_BACK',
    facing: 'up',
    zone: 'arch',
    role: 'planner',
    laptopFinish: 'gray',
    monitorPos: 'right',
    monitorOrientation: 'portrait',
    decorAsset: 'DESK_LAMP_OFF',
  });
  place(items, 'planner-whiteboard', 'WHITEBOARD', plannerCol, 0, 2, 2, true, 'arch');
  place(items, 'planner-window-a', 'WINDOW_DAY', plannerCol + 2, 0, 2, 2, true, 'arch');
  place(items, 'planner-window-b', 'WINDOW_DAY', plannerCol + 4, 0, 2, 2, true, 'arch');
  place(items, 'planner-plant', 'PLANT_2', plannerCol, 2, 1, 2, true, 'arch');

  addDesk(items, seats, {
    id: 'builder',
    col: rightWorkCol + 1,
    row: 2,
    chairRow: 4,
    chairAsset: 'ERGO_CHAIR_BACK',
    facing: 'up',
    zone: 'dev',
    role: 'builder',
    laptopFinish: 'silver',
    monitorPos: 'left',
    monitorOrientation: 'portrait',
    decorAsset: 'COFFEE',
  });
  addDesk(items, seats, {
    id: 'chief',
    col: rightWorkCol + 4,
    row: 6,
    chairRow: 5,
    chairAsset: 'ERGO_CHAIR_EXEC_FRONT',
    facing: 'down',
    zone: 'dev',
    role: 'chief',
    laptopFinish: 'gray',
    monitorPos: 'center',
    monitorOrientation: 'landscape',
    laptopSide: 'left',
    decorAsset: 'DESK_LUCKY_CAT',
  });
  place(items, 'builder-sticky', 'STICKY_BOARD', rightWorkCol, 0, 2, 1, true, 'dev');
  place(items, 'right-work-window-a', 'WINDOW_DAY', rightWorkCol + 2, 0, 2, 2, true, 'dev');
  place(items, 'right-work-window-b', 'WINDOW_DAY', rightWorkCol + 4, 0, 2, 2, true, 'dev');
  place(items, 'chief-clock', 'CLOCK', rightWorkCol + 6, 0, 1, 2, true, 'dev');
  place(items, 'builder-bin', 'BIN', rightWorkCol + 4, 2, 1, 1, true, 'dev');
  place(items, 'chief-rack', 'SERVER_RACK', rightWorkCol + rightWorkCols - 1, 2, 1, 2, true, 'dev');
  place(items, 'chief-table', 'SMALL_TABLE_FRONT', rightWorkCol + 2, 6, 2, 2, true, 'dev');
  place(items, 'chief-table-books', 'DESK_BOOKS', rightWorkCol + 2, 6, 1, 1, false, 'dev');
  place(items, 'chief-table-coffee', 'COFFEE', rightWorkCol + 3, 6, 1, 1, false, 'dev');

  for (let pair = 0; pair < overflowPairs; pair++) {
    const pairCol = rightWorkCol + RIGHT_WORK_BASE + pair * PAIR_WIDTH;
    place(items, `overflow-window-${pair}`, 'WINDOW_DAY', pairCol + 1, 0, 2, 2, true, 'dev');
  }

  for (let i = 0; i < options.overflow; i++) {
    const pair = Math.floor(i / 2);
    const top = i % 2 === 0;
    const screenLayout = OVERFLOW_SCREEN_CYCLE[i % OVERFLOW_SCREEN_CYCLE.length];
    addDesk(items, seats, {
      id: `overflow-${i + 1}`,
      col: rightWorkCol + RIGHT_WORK_BASE + pair * PAIR_WIDTH,
      row: top ? 2 : 6,
      chairRow: top ? 4 : 5,
      chairAsset: top ? 'ERGO_CHAIR_BACK' : 'ERGO_CHAIR_FRONT',
      facing: top ? 'up' : 'down',
      zone: 'dev',
      role: null,
      laptopFinish: (i + 1) % 3 === 0 ? 'gray' : 'silver',
      monitorPos: screenLayout.monitorPos,
      monitorOrientation: screenLayout.monitorOrientation,
      laptopSide: screenLayout.laptopSide,
      decorAsset: OVERFLOW_DECOR_CYCLE[i % OVERFLOW_DECOR_CYCLE.length],
    });
  }

  placeRightCore(items, seeds, rightLoungeCol);
  let cursor = rightLoungeCol + RIGHT_LOUNGE_CORE;
  let moduleIndex = 0;
  const rightLoungeEnd = rightLoungeCol + rightLoungeCols;
  while (cursor + 6 <= rightLoungeEnd) {
    placeRightModule(items, seeds, cursor, moduleIndex);
    moduleIndex += 1;
    cursor += 6;
  }
  placeTail(items, cursor, rightLoungeEnd - cursor, 'right');

  const leftLoungeSpan: OfficeZoneSpan = {minCol: 0, maxCol: leftLoungeCols - 1};
  const rightLoungeSpan: OfficeZoneSpan = {minCol: rightLoungeCol, maxCol: cols - 1};
  const plannerOfficeSpan: OfficeZoneSpan = {minCol: plannerCol, maxCol: plannerCol + PLANNER - 1};
  const leftLoungeSpots = pickSpots(items, seeds, 'left', leftLoungeSpan.minCol, leftLoungeSpan.maxCol);
  const rightLoungeSpots = pickSpots(items, seeds, 'right', rightLoungeSpan.minCol, rightLoungeSpan.maxCol);
  const furniture = annotate(items);

  const rightModStart = rightLoungeCol + RIGHT_LOUNGE_CORE;
  const rightModuleEnd = rightModStart + Math.floor((rightLoungeEnd - rightModStart) / 6) * 6;

  const floorGrid: OfficeFloorKind[][] = [];
  const carpetGrid: (OfficeCarpetKind | null)[][] = [];
  const tiles: OfficeTile[][] = [];
  for (let row = 0; row < BASE_ROWS; row++) {
    const floors: OfficeFloorKind[] = [];
    const carpets: (OfficeCarpetKind | null)[] = [];
    const line: OfficeTile[] = [];
    for (let col = 0; col < cols; col++) {
      let floor: OfficeFloorKind;
      if (col < leftWorkCol) floor = 'floor_3';
      else if (col < plannerCol) floor = 'floor_0';
      else if (col < rightWorkCol) floor = 'floor_5';
      else if (col < rightLoungeCol) floor = 'floor_0';
      else floor = 'floor_6';

      let carpet: OfficeCarpetKind | null = null;
      if (row >= 3 && row <= 5 && col < leftWorkCol) {
        if (col >= leftCore) {
          const rel = col - leftCore;
          if (rel >= 0 && rel <= 4) carpet = 'carpet_0';
        } else if (col >= leftTailWidth) {
          const distFromCore = Math.floor((leftCore - 1 - col) / 6);
          const modOrigin = leftCore - (distFromCore + 1) * 6;
          const rel = col - modOrigin;
          if (distFromCore === 0) {
            if (rel >= 0 && rel <= 4) carpet = 'carpet_0';
          } else if (rel >= 2 && rel <= 4) {
            carpet = 'carpet_0';
          }
        }
      } else if (row >= 3 && row <= 5 && col >= plannerCol + 1 && col <= plannerCol + 4) {
        carpet = 'carpet_1';
      } else if (col >= rightModStart && col < rightModuleEnd) {
        const modIndex = Math.floor((col - rightModStart) / 6);
        const rel = (col - rightModStart) % 6;
        if (modIndex === 0) {
          if (row >= 3 && row <= 5 && rel >= 0 && rel <= 2) carpet = 'carpet_2';
        } else if (row >= 4 && row <= 5 && rel >= 1 && rel <= 3) {
          carpet = 'carpet_2';
        }
      }

      floors.push(floor);
      carpets.push(carpet);
      line.push(row <= 1 ? 'wall' : carpet ? 'carpet' : 'floor');
    }
    floorGrid.push(floors);
    carpetGrid.push(carpets);
    tiles.push(line);
  }

  const glassPartitions: GlassPartitionSpan[] = [
    {col: plannerCol, minRow: 2, maxRow: 5, edge: 'left'},
    {col: plannerCol + PLANNER - 1, minRow: 2, maxRow: 5, edge: 'right'},
  ];

  const seatSig = seats.map((seat) => `${seat.id}@${seat.chairCoord.col},${seat.chairCoord.row}`).join(';');
  const furnSig = furniture.map((item) => `${item.id}:${item.asset}@${item.col},${item.row}`).join(';');
  const layoutSignature = `${options.mode}|${cols}x${BASE_ROWS}|min${minRequiredCols}|focus${centerFocusCol}|${seatSig}|${furnSig}`;

  return {
    cols,
    rows: BASE_ROWS,
    tileSize: TILE_SIZE,
    tiles,
    furniture,
    seats,
    zones: {
      arch: plannerOfficeSpan,
      dev: {minCol: rightWorkCol, maxCol: rightWorkCol + rightWorkCols - 1},
      qa: {minCol: leftWorkCol, maxCol: leftWorkCol + 3},
      review: {minCol: leftWorkCol + 4, maxCol: leftWorkCol + LEFT_WORK - 1},
      lounge: leftLoungeSpan,
    },
    waitBenchCoord,
    loungeSpots: [...leftLoungeSpots, ...rightLoungeSpots],
    leftLoungeSpots,
    rightLoungeSpots,
    leftLoungeSpan,
    rightLoungeSpan,
    plannerOfficeSpan,
    glassPartitions,
    gitcatBounds: {
      minCol: leftCore,
      maxCol: leftCore + 2,
      minRow: 6,
      maxRow: 7,
    },
    claudioBounds: {
      minCol: rightLoungeCol,
      maxCol: rightLoungeCol + 1,
      minRow: 6,
      maxRow: 7,
    },
    floorGrid,
    carpetGrid,
    centerFocusCol,
    layoutMode: options.mode,
    minRequiredCols,
    layoutSignature,
  };
}

function solidAtMap(map: OfficeMap, col: number, row: number): boolean {
  for (const item of map.furniture) {
    if (!item.solid) continue;
    if (col >= item.col && col < item.col + item.w && row >= item.row && row < item.row + item.h) {
      return true;
    }
  }
  return false;
}

export function isWalkable(map: OfficeMap, col: number, row: number): boolean {
  if (col < 0 || row < 0 || row >= map.rows || col >= map.cols) return false;
  const tile = map.tiles[row]?.[col];
  if (tile !== 'floor' && tile !== 'carpet') return false;
  return !solidAtMap(map, col, row);
}

/** Horizontal step across a glass seam on the closed rows. Tiles themselves stay walkable. */
function blockedByGlass(map: OfficeMap, from: TileCoord, to: TileCoord): boolean {
  if (from.row !== to.row) return false;
  const leftCol = Math.min(from.col, to.col);
  const rightCol = Math.max(from.col, to.col);
  if (rightCol !== leftCol + 1) return false;
  for (const span of map.glassPartitions) {
    if (from.row < span.minRow || from.row > span.maxRow) continue;
    if (span.edge === 'left' && rightCol === span.col && leftCol === span.col - 1) return true;
    if (span.edge === 'right' && leftCol === span.col && rightCol === span.col + 1) return true;
  }
  return false;
}

function keyOf(col: number, row: number): string {
  return `${col},${row}`;
}

function parseKey(key: string): TileCoord {
  const split = key.indexOf(',');
  return {col: Number(key.slice(0, split)), row: Number(key.slice(split + 1))};
}

function manhattan(a: TileCoord, b: TileCoord): number {
  return Math.abs(a.col - b.col) + Math.abs(a.row - b.row);
}

function nearestWalkable(map: OfficeMap, target: TileCoord): TileCoord | null {
  if (isWalkable(map, target.col, target.row)) return {col: target.col, row: target.row};
  let best: TileCoord | null = null;
  let bestD = Infinity;
  for (let row = 0; row < map.rows; row++) {
    for (let col = 0; col < map.cols; col++) {
      if (!isWalkable(map, col, row)) continue;
      const dist = Math.abs(col - target.col) + Math.abs(row - target.row);
      if (dist < bestD) {
        bestD = dist;
        best = {col, row};
      }
    }
  }
  return best;
}

const DIRS: TileCoord[] = [
  {col: 0, row: -1},
  {col: 0, row: 1},
  {col: -1, row: 0},
  {col: 1, row: 0},
];

function reconstruct(parent: Map<string, string>, endKey: string, startKey: string): TileCoord[] {
  const path: TileCoord[] = [];
  let cursor = endKey;
  while (cursor !== startKey) {
    path.push(parseKey(cursor));
    const prev = parent.get(cursor);
    if (!prev) return [];
    cursor = prev;
  }
  path.reverse();
  return path;
}

/** 4-direction BFS. Glass seams on rows 2..5 are not crossed. Unreachable targets fall back to the closest reachable tile. */
export function findPath(map: OfficeMap, from: TileCoord, to: TileCoord): TileCoord[] {
  const start = nearestWalkable(map, from);
  if (!start) return [];
  const startKey = keyOf(start.col, start.row);
  const goalWalkable = isWalkable(map, to.col, to.row);
  const goalKey = goalWalkable ? keyOf(to.col, to.row) : '';

  const parent = new Map<string, string>();
  const seen = new Set<string>([startKey]);
  const queue: TileCoord[] = [start];
  let best = start;
  let bestScore = manhattan(start, to);

  for (let head = 0; head < queue.length; head++) {
    const current = queue[head];
    const currentKey = keyOf(current.col, current.row);
    if (goalWalkable && currentKey === goalKey) {
      return reconstruct(parent, goalKey, startKey);
    }
    const score = manhattan(current, to);
    if (score < bestScore) {
      bestScore = score;
      best = current;
    }
    for (const dir of DIRS) {
      const next = {col: current.col + dir.col, row: current.row + dir.row};
      const nextKey = keyOf(next.col, next.row);
      if (seen.has(nextKey) || !isWalkable(map, next.col, next.row)) continue;
      if (blockedByGlass(map, current, next)) continue;
      seen.add(nextKey);
      parent.set(nextKey, currentKey);
      queue.push(next);
    }
  }

  if (keyOf(best.col, best.row) === startKey) return [];
  return reconstruct(parent, keyOf(best.col, best.row), startKey);
}

function asOccupied(occupiedSeatIds: ReadonlySet<string> | readonly string[]): Set<string> {
  return occupiedSeatIds instanceof Set ? occupiedSeatIds : new Set(occupiedSeatIds);
}

/** Prefer the seat reserved for this role, then an overflow desk, then any free seat. */
export function assignSeat(
  map: OfficeMap,
  role: OfficeRole,
  occupiedSeatIds: ReadonlySet<string> | readonly string[],
): SeatSlot | null {
  const taken = asOccupied(occupiedSeatIds);
  const free = map.seats.filter((seat) => !taken.has(seat.id));
  const exact = free.find((seat) => seat.rolePreference.length === 1 && seat.rolePreference[0] === role);
  if (exact) return exact;
  const overflow = free.find((seat) => seat.rolePreference.length !== 1 && seat.rolePreference.includes(role));
  if (overflow) return overflow;
  const zone = ZONE_FOR[role];
  const inZone = free.filter((seat) => seat.zone === zone);
  return inZone[0] ?? free[0] ?? null;
}
