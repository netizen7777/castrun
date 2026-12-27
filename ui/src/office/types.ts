export type OfficeRole = 'scout' | 'planner' | 'builder' | 'qa' | 'chief' | 'reviewer';

export type OfficeDock = 'top' | 'bottom';

export type OfficeScope = 'run' | 'global';

/** `serial` is a single focus desk; `parallel` is a shared double-row bench of seats. */
export type OfficeLayoutMode = 'serial' | 'parallel';

/**
 * Inputs for `buildOfficeMap`. The studio always keeps six role desks.
 * `requiredSeats` above 6, or `extraSeats`, adds right-side overflow clones.
 */
export interface OfficeLayoutOptions {
  mode?: OfficeLayoutMode;
  /** Total desks. The six role desks always exist; values above 6 add overflow seats. */
  requiredSeats?: number;
  /** Same-role clones beyond the six permanent desks. Wins over `requiredSeats` when set. */
  extraSeats?: number;
  /** Desired map width in tiles. The built map is at least `minRequiredCols`. */
  targetCols?: number;
  /** True when at least two tasks hold a browser lock. The QA bench is always on the map. */
  hasBrowserLockContention?: boolean;
  /** Queued + completed people the lounge must be able to hold without overlap. */
  loungeCapacity?: number;
}

export type OfficeZone = 'arch' | 'dev' | 'qa' | 'review' | 'lounge';

export type Direction = 'down' | 'up' | 'left' | 'right';

export type CharacterAction =
  | 'idle'
  | 'walk'
  | 'type'
  | 'read'
  | 'rest'
  | 'pretend_work'
  | 'dragged'
  | 'social_chat'
  | 'social_rps'
  | 'handoff_walk'
  | 'handoff_give'
  | 'rescue_run'
  | 'wait_lock'
  | 'needs_input'
  | 'error';

export type SocialKind = 'chat' | 'rps' | 'whiteboard' | 'coffee_toast';

export type DragDropTargetKind = 'agent' | 'seat' | 'lounge' | 'whiteboard' | 'pet' | 'floor';

export interface DragDropTarget {
  kind: DragDropTargetKind;
  coord: TileCoord;
  label: string;
  /** World-space highlight rectangle (pixels) rendered while dragging. */
  highlight: {x: number; y: number; w: number; h: number};
  agentKey?: string;
  seatId?: string;
  loungeSpotIndex?: number;
  loungeTag?: LoungeInteractionTag;
  petId?: PetKind;
}

export type OfficeTheme = 'light' | 'dark';

export type OfficeTile = 'wall' | 'floor' | 'carpet';

/** Sprite ids baked under `ui/src/office/assets/furniture/`. */
export type OfficeFurnitureAsset =
  | 'DESK_FRONT'
  | 'CUSHIONED_CHAIR_FRONT'
  | 'CUSHIONED_CHAIR_BACK'
  | 'CUSHIONED_CHAIR_SIDE'
  | 'WOODEN_CHAIR_FRONT'
  | 'WOODEN_CHAIR_BACK'
  | 'WOODEN_CHAIR_SIDE'
  | 'CUSHIONED_BENCH'
  | 'PC_FRONT_OFF'
  | 'PC_FRONT_ON_1'
  | 'PC_FRONT_ON_2'
  | 'PC_FRONT_ON_3'
  | 'PC_BACK'
  | 'PC_SIDE'
  | 'WHITEBOARD'
  | 'BOOKSHELF'
  | 'DOUBLE_BOOKSHELF'
  | 'SOFA_FRONT'
  | 'SOFA_BACK'
  | 'SOFA_SIDE'
  | 'COFFEE'
  | 'COFFEE_TABLE'
  | 'CLOCK'
  | 'PLANT'
  | 'LARGE_PLANT'
  | 'CACTUS'
  | 'BIN'
  | 'LARGE_PAINTING'
  | 'SMALL_PAINTING'
  | 'SMALL_PAINTING_2'
  | 'HANGING_PLANT'
  | 'PLANT_2'
  | 'POT'
  | 'TABLE_FRONT'
  | 'SMALL_TABLE_FRONT'
  | 'WOODEN_BENCH'
  | 'WINDOW_DAY'
  | 'WINDOW_NIGHT'
  | 'COFFEE_MACHINE'
  | 'WATER_COOLER'
  | 'SNACK_BAR'
  | 'ARCADE'
  | 'CAT_TREE'
  | 'SERVER_RACK'
  | 'STICKY_BOARD'
  | 'MONITOR_FRONT_OFF'
  | 'MONITOR_FRONT_ON_1'
  | 'MONITOR_FRONT_ON_2'
  | 'MONITOR_FRONT_ON_3'
  | 'MONITOR_BACK'
  | 'MONITOR_PORTRAIT_FRONT_OFF'
  | 'MONITOR_PORTRAIT_FRONT_ON_1'
  | 'MONITOR_PORTRAIT_FRONT_ON_2'
  | 'MONITOR_PORTRAIT_FRONT_ON_3'
  | 'MONITOR_PORTRAIT_BACK'
  | 'MACBOOK_SILVER_FRONT_OFF'
  | 'MACBOOK_SILVER_FRONT_ON_1'
  | 'MACBOOK_SILVER_FRONT_ON_2'
  | 'MACBOOK_SILVER_BACK'
  | 'MACBOOK_SILVER_BACK_LIT'
  | 'MACBOOK_SILVER_CLOSED'
  | 'MACBOOK_GRAY_FRONT_OFF'
  | 'MACBOOK_GRAY_FRONT_ON_1'
  | 'MACBOOK_GRAY_FRONT_ON_2'
  | 'MACBOOK_GRAY_BACK'
  | 'MACBOOK_GRAY_BACK_LIT'
  | 'MACBOOK_GRAY_CLOSED'
  | 'DESK_SUCCULENT'
  | 'DESK_CACTUS'
  | 'DESK_DUCK'
  | 'DESK_LUCKY_CAT'
  | 'DESK_LAMP_OFF'
  | 'DESK_LAMP_ON'
  | 'DESK_BOOKS'
  | 'ERGO_CHAIR_FRONT'
  | 'ERGO_CHAIR_BACK'
  | 'ERGO_CHAIR_EXEC_FRONT'
  | 'ERGO_CHAIR_EXEC_BACK'
  | 'POOL_TABLE'
  | 'CUE_RACK'
  | 'WALL_TV_MEETING'
  | 'WALL_TV_PS5'
  | 'TV_CONSOLE_PS5'
  | 'ARMCHAIR_BACK'
  | 'SLIM_COFFEE_TABLE';

export type OfficeFloorKind =
  | 'floor_0'
  | 'floor_1'
  | 'floor_2'
  | 'floor_3'
  | 'floor_4'
  | 'floor_5'
  | 'floor_6'
  | 'floor_7'
  | 'floor_8';

export type OfficeCarpetKind = 'carpet_0' | 'carpet_1' | 'carpet_2';

export type PetKind = 'gitcat' | 'claudio';

export type LoungeInteractionTag = 'coffee' | 'book' | 'sofa' | 'arcade' | 'plant' | 'pool' | 'ps5';

export type AmbientActivityKey =
  | 'standby'
  | LoungeInteractionTag
  | 'whiteboard'
  | 'pet_cat'
  | 'goto_whiteboard'
  | 'goto_coffee_toast'
  | 'goto_chat'
  | 'social_rps'
  | 'social_coffee_toast'
  | 'social_whiteboard'
  | 'social_review'
  | 'social_chat'
  | 'pretend_work'
  | 'roam';

export const OFFICE_ROLES: readonly OfficeRole[] = [
  'scout',
  'planner',
  'builder',
  'qa',
  'chief',
  'reviewer',
];

export const WORKER_COLORS: Record<string, string> = {
  antigravity: '#3b82f6',
  cursor: '#a855f7',
  codebuddy: '#22c55e',
  'gemini-cli': '#f97316',
};

export interface OfficeRoleHint {
  role?: string | null;
  readOnly?: boolean | null;
  track?: string | null;
}

/** Normalized view of one running or historical task, for both run and global scope. */
export interface OfficeTaskInput {
  key: string;
  runId: string;
  runName: string;
  projectLabel: string;
  taskId: string;
  status: string;
  worker: string | null;
  model: string | null;
  role: string | null;
  roleLabel: string | null;
  readOnly: boolean;
  dependsOn: string[];
  resourceLocks: string[];
  fallbackFrom: string | null;
  elapsedSeconds: number | null;
  latestKind: string | null;
  latestTitle: string | null;
  isSelected: boolean;
  isCurrentRun: boolean;
}

export interface TileCoord {
  col: number;
  row: number;
}

export interface FurniturePlacement {
  id: string;
  asset: OfficeFurnitureAsset;
  col: number;
  row: number;
  w: number;
  h: number;
  /** Wall-aligned or bulky props. Chairs, benches and sofas stay walkable. */
  solid: boolean;
  zone: OfficeZone;
  seatId?: string;
  /** Visual vertical offset (pixels) for workstation chairs only; lounge seating leaves this undefined. */
  drawOffsetY?: number;
  /** Precomputed painter Y (pixels) so renderers can skip per-frame table scans. */
  sortY: number;
  /** Tie-break for the same sortY: seating 0, body 1, tabletop prop 2, front chair back 4. */
  subOrder: number;
}

export interface SeatSlot {
  id: string;
  zone: OfficeZone;
  rolePreference: OfficeRole[];
  chairCoord: TileCoord;
  pcCoord: TileCoord | null;
  facing: Direction;
  /** Visual vertical offset (pixels) applied when an agent is seated at this chair. */
  seatOffsetY?: number;
}

export interface OfficeZoneSpan {
  minCol: number;
  maxCol: number;
}

export interface PetPatrolBounds {
  minCol: number;
  maxCol: number;
  minRow: number;
  maxRow: number;
}

export interface LoungeSpot extends TileCoord {
  side: 'left' | 'right';
  tag: LoungeInteractionTag;
  facing?: Direction;
  /** True when this spot sits on lounge seating (sofa, wooden chair, or bench). */
  seated?: boolean;
  /** Visual horizontal offset (pixels) applied when an agent is seated at this lounge spot. */
  seatOffsetX?: number;
  /** Visual vertical offset (pixels) applied when an agent is seated at this lounge spot. */
  seatOffsetY?: number;
}

/** Vertical glass edge. `col` is the planner-office side of the seam. */
export interface GlassPartitionSpan {
  col: number;
  minRow: number;
  maxRow: number;
  edge: 'left' | 'right';
}

export type OfficeExternalClient =
  | 'antigravity'
  | 'antigravity_ide'
  | 'cursor'
  | 'cursor_ide'
  | 'codebuddy_cn';

export interface OfficeExternalMessage {
  role: string;
  kind: string;
  summary: string;
  timestamp?: string | null;
}

export interface OfficeExternalSession {
  session_id: string;
  client: OfficeExternalClient;
  client_label: string;
  activity_state: 'active' | 'recent';
  age_seconds: number;
  project_label: string;
  project_path: string;
  title: string;
  latest_kind: string;
  latest_title: string;
  model: string | null;
  source_path: string;
  recent_messages: OfficeExternalMessage[];
}

export interface OfficeMap {
  cols: number;
  rows: number;
  tileSize: number;
  tiles: OfficeTile[][];
  furniture: FurniturePlacement[];
  seats: SeatSlot[];
  zones: Record<OfficeZone, OfficeZoneSpan>;
  waitBenchCoord: TileCoord;
  loungeSpots: LoungeSpot[];
  leftLoungeSpots: LoungeSpot[];
  rightLoungeSpots: LoungeSpot[];
  leftLoungeSpan: OfficeZoneSpan;
  rightLoungeSpan: OfficeZoneSpan;
  plannerOfficeSpan: OfficeZoneSpan;
  glassPartitions: GlassPartitionSpan[];
  gitcatBounds: PetPatrolBounds;
  claudioBounds: PetPatrolBounds;
  floorGrid: OfficeFloorKind[][];
  carpetGrid: (OfficeCarpetKind | null)[][];
  /** Tile column the camera should center on (planner office). */
  centerFocusCol: number;
  layoutMode: OfficeLayoutMode;
  /** Width required by the five studio segments, before `targetCols` stretches the lounges. */
  minRequiredCols: number;
  /** Changes when mode, seats, or lounge furniture change. Stable across identical builds. */
  layoutSignature: string;
}

const ROLE_SET = new Set<string>(OFFICE_ROLES);

export function resolveOfficeRole(input: OfficeRoleHint): OfficeRole {
  const role = input.role ?? '';
  if (ROLE_SET.has(role)) return role as OfficeRole;
  if (input.readOnly) return 'scout';
  if (input.track === 'hard') return 'chief';
  return 'builder';
}
