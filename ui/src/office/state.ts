import {resolveBuiltinRoleLabel, t} from '../i18n/index.ts';
import {
  TILE_SIZE,
  assignSeat,
  buildOfficeMap,
  findPath,
  getLoungeSeatingPoseAt,
  isWalkable,
  planOfficeLayout,
} from './layout.ts';
import type {
  AmbientActivityKey,
  CharacterAction,
  Direction,
  DragDropTarget,
  FurniturePlacement,
  LoungeInteractionTag,
  LoungeSpot,
  OfficeExternalSession,
  OfficeFurnitureAsset,
  OfficeMap,
  OfficeRole,
  OfficeScope,
  OfficeTaskInput,
  OfficeTheme,
  PetKind,
  SeatSlot,
  SocialKind,
  TileCoord,
} from './types.ts';
import {OFFICE_ROLES, resolveOfficeRole} from './types.ts';

export type {AmbientActivityKey};

export type BubbleKind =
  | 'dots'
  | 'thinking'
  | 'tool'
  | 'reply'
  | 'done'
  | 'error'
  | 'needs_input'
  | 'handoff'
  | 'rescue'
  | 'lock'
  | 'heart'
  | 'social'
  | 'rps'
  | 'drag';

export interface AgentBubble {
  kind: BubbleKind;
  text: string;
  ttl: number;
  maxTtl: number;
}

export interface AgentEntity {
  key: string;
  runId: string;
  runName: string;
  projectLabel: string;
  taskId: string;
  role: OfficeRole;
  displayRole: OfficeRole;
  roleLabel: string;
  status: string;
  worker: string | null;
  model: string | null;
  readOnly: boolean;
  dependsOn: string[];
  resourceLocks: string[];
  fallbackFrom: string | null;
  elapsedSeconds: number | null;
  latestKind: string | null;
  latestTitle: string | null;
  isSelected: boolean;
  isCurrentRun: boolean;

  /** Foot-center world X in pixels. */
  x: number;
  /** Foot-center world Y in pixels. */
  y: number;
  tileCol: number;
  tileRow: number;
  facing: Direction;
  action: CharacterAction;
  /** Seat currently occupied (physically sitting at desk). */
  seatId: string | null;
  /** Dedicated workstation reserved for this task/role, even while roaming/resting. */
  assignedSeatId: string | null;
  loungeSpotIndex: number | null;
  path: TileCoord[];
  moveSpeed: number;

  animTime: number;
  frame: number;
  blinkTimer: number;
  isBlinking: boolean;
  carryingPaper: boolean;
  bubble: AgentBubble | null;

  scriptLock: 'none' | 'handoff' | 'rescue' | 'entrance' | 'lock_swap' | 'social' | 'drag';
  opacity: number;

  isResident: boolean;
  /** 0 is the permanent resident. Concurrent clones use 1, 2, 3, ... */
  variantIndex: number;
  source: 'dispatcher' | 'external' | 'idle';
  externalSession: OfficeExternalSession | null;
  ambientActivityKey: AmbientActivityKey | null;
  ambientActivityParams?: Record<string, string | number>;
  readonly ambientActivity: string | null;

  /** Per-agent autonomous decision countdown in seconds. */
  idleDecisionTimer: number;
  /** Partner key when currently in a social_pair interaction. */
  socialPartnerKey: string | null;
  /** Cooldown before this agent can start another social interaction. */
  socialCooldown: number;
  /** Visual vertical lift in world pixels while being dragged. */
  dragOffsetY: number;
}

export interface AgentDragState {
  agentKey: string;
  originX: number;
  originY: number;
  originTileCol: number;
  originTileRow: number;
  originSeatId: string | null;
  originLoungeSpotIndex: number | null;
  originAction: CharacterAction;
  wasRunning: boolean;
  dropTarget: DragDropTarget | null;
}

/** Temporary departing avatar used during fallback rescue so the old worker visibly walks away. */
export interface GhostAgent {
  id: string;
  role: OfficeRole;
  x: number;
  y: number;
  facing: Direction;
  path: TileCoord[];
  moveSpeed: number;
  animTime: number;
  frame: number;
  bubble: AgentBubble | null;
  ttl: number;
}

export interface PetEntity {
  id: PetKind;
  name: string;
  x: number;
  y: number;
  tileCol: number;
  tileRow: number;
  facing: Direction;
  state: 'walk' | 'sit';
  path: TileCoord[];
  stateTimer: number;
  animTime: number;
  frame: number;
  bubble: AgentBubble | null;
}

export type VisualEffectKind = 'matrix_spawn' | 'handoff_sparkle' | 'rescue_pulse';

export interface VisualEffect {
  id: string;
  kind: VisualEffectKind;
  x: number;
  y: number;
  col?: number;
  row?: number;
  seatId?: string;
  elapsed: number;
  duration: number;
  color?: string;
}

export type ScriptedEvent =
  | {
      id: string;
      kind: 'dag_handoff';
      fromKey: string;
      toKey: string;
      targetSeatId: string | null;
      meetCoord: TileCoord;
      phase: 'walk_to_target' | 'exchange' | 'retreat';
      timer: number;
    }
  | {
      id: string;
      kind: 'entrance';
      agentKey: string;
      mode: 'matrix' | 'walk_in';
      seatId: string | null;
      timer: number;
    }
  | {
      id: string;
      kind: 'rescue';
      agentKey: string;
      oldRole: OfficeRole;
      newRole: OfficeRole;
      seatId: string | null;
      timer: number;
    }
  | {
      id: string;
      kind: 'lock_swap';
      agentKey: string;
      seatId: string | null;
      timer: number;
    }
  | {
      id: string;
      kind: 'social_pair';
      socialKind: SocialKind;
      aKey: string;
      bKey: string;
      phase: 'approach' | 'interact';
      timer: number;
      step: number;
      stepTimer: number;
      rpsA?: '✊' | '✌️' | '🖐️';
      rpsB?: '✊' | '✌️' | '🖐️';
      isReviewChat?: boolean;
      chatReply?: string;
      keepBSeated?: boolean;
    };

export interface OfficeSummary {
  busy: number;
  queued: number;
  idle: number;
  failed: number;
  needsInput: number;
  total: number;
  hasAlert: boolean;
}

export type HitTestResult = AgentEntity | 'pet' | null;

export type DetailedHitTestResult =
  | {kind: 'agent'; agent: AgentEntity}
  | {kind: 'pet'; petId: PetKind}
  | {kind: 'desk_prop'; itemId: string; asset: OfficeFurnitureAsset; seatId?: string}
  | null;

export interface DeskPropBubble {
  itemId: string;
  text: string;
  alpha: number;
}

interface DeskPropBubbleState {
  text: string;
  ttl: number;
  maxTtl: number;
}

export interface SyncTasksOptions {
  resetAnimations: boolean;
  externalSessions?: OfficeExternalSession[];
  scope?: OfficeScope;
  origin?: string;
  currentProjectPaths?: string[];
}

export interface SyncExternalOptions {
  scope?: OfficeScope;
  origin?: string;
  currentProjectPaths?: string[];
}

interface TaskSnap {
  key: string;
  runId: string;
  taskId: string;
  status: string;
  role: OfficeRole;
  fallbackFrom: string | null;
  resourceLocks: string[];
  completedAt: number | null;
  seatId: string | null;
  waitingLock: boolean;
}

const MAX_DT = 0.1;
const WALK_SPEED = 42;
const FAST_WALK_SPEED = 62;
const RESCUE_RUN_SPEED = 84;
const PET_WALK_SPEED = 22;
const HANDOFF_RECENT_WINDOW_SEC = 3.0;
const HANDOFF_EXCHANGE_SEC = 1.2;
const MATRIX_SPAWN_SEC = 0.6;
const RESCUE_PULSE_SEC = 1.8;
const PET_HEART_SEC = 2.2;
const BLINK_DURATION_SEC = 0.14;
const ALERT_HIGHLIGHT_SEC = 2.0;
const DESK_PROP_BUBBLE_DURATION_SEC = 1.8;
const DESK_PROP_BUBBLE_FADE_SEC = 0.35;
const MAX_IDLE_AWAY = 2;
const STANDBY_ACTIVITY_KEY: AmbientActivityKey = 'standby';

export function formatAmbientActivity(
  key: AmbientActivityKey | null | undefined,
  params?: Record<string, string | number>,
): string | null {
  if (!key) return null;
  if (key === 'goto_chat' && params?.targetRole) {
    const target = resolveBuiltinRoleLabel(
      String(params.targetRole),
      typeof params.targetLabel === 'string' ? params.targetLabel : null,
    );
    return t(`office.activity.${key}`, {...params, target});
  }
  return t(`office.activity.${key}`, params);
}

function setAmbientActivity(
  agent: AgentEntity,
  key: AmbientActivityKey | null,
  params?: Record<string, string | number>,
): void {
  agent.ambientActivityKey = key;
  agent.ambientActivityParams = params;
}

function dropLoungeLabel(tag: LoungeInteractionTag): string {
  return t(`office.drop.${tag}`);
}

function isDeskLampAsset(asset: OfficeFurnitureAsset): boolean {
  return asset === 'DESK_LAMP_OFF' || asset === 'DESK_LAMP_ON';
}

function isInteractiveDeskProp(item: Pick<FurniturePlacement, 'asset' | 'seatId'>): boolean {
  if (
    isDeskLampAsset(item.asset) ||
    item.asset === 'DESK_DUCK' ||
    item.asset === 'DESK_LUCKY_CAT' ||
    item.asset === 'DESK_SUCCULENT' ||
    item.asset === 'DESK_CACTUS' ||
    item.asset === 'DESK_BOOKS'
  ) {
    return true;
  }
  return item.asset === 'COFFEE' && Boolean(item.seatId);
}

const READ_TOOL_RE =
  /\b(read|grep|view|search|list|find|glob|ls|cat|inspect|fetch|rg)\b|read_|list_|search_|grep|view_|\u67e5\u770b|\u8bfb\u53d6|\u641c\u7d22/i;

const WALK_FRAMES = [0, 1, 2, 1] as const;
const LEFT_LOUNGE_CORE = 6;
const FALLBACK_EXTERNAL_ROLES: readonly OfficeRole[] = ['builder', 'chief', 'scout', 'reviewer', 'qa'];

const LOUNGE_BUBBLE: Record<LoungeInteractionTag, string> = {
  coffee: '☕',
  book: '📖',
  sofa: 'Zzz',
  arcade: '🕹️',
  plant: '🌿',
  pool: '🎱',
  ps5: '🎮',
};

const RPS_CHOICES: readonly ('✊' | '✌️' | '🖐️')[] = ['✊', '✌️', '🖐️'];
const CHAT_LINE_KEYS: readonly (readonly [string, string])[] = [
  ['office.bubble.chat_1_a', 'office.bubble.chat_1_b'],
  ['office.bubble.chat_2_a', 'office.bubble.chat_2_b'],
  ['office.bubble.chat_3_a', 'office.bubble.chat_3_b'],
  ['office.bubble.chat_4_a', 'office.bubble.chat_4_b'],
];
const REVIEW_CHAT_LINE_KEYS: readonly (readonly [string, string])[] = [
  ['office.bubble.review_1_a', 'office.bubble.review_1_b'],
  ['office.bubble.review_2_a', 'office.bubble.review_2_b'],
];

const KEYWORD_RULES: readonly {re: RegExp; role: OfficeRole}[] = [
  {re: /test|qa|browser/i, role: 'qa'},
  {re: /review|diff/i, role: 'reviewer'},
  {re: /debug|fix/i, role: 'chief'},
  {re: /search|explore/i, role: 'scout'},
];

type StatusBucket = 'running' | 'needs_input' | 'completed' | 'failed' | 'queued';

interface RolePlan {
  primary: Map<OfficeRole, OfficeTaskInput>;
  variantByKey: Map<string, number>;
  residentByKey: Map<string, boolean>;
  ordered: OfficeTaskInput[];
}

interface LoungeAllocation {
  index: number;
  coord: TileCoord;
  spot: LoungeSpot;
}

interface MapShift {
  leftOrigin: number;
  leftDelta: number;
  rightOrigin: number;
  rightDelta: number;
}

function residentKey(role: OfficeRole): string {
  return `resident:${role}`;
}

function taskPriority(status: string): number {
  const bucket = classifyStatus(status);
  if (bucket === 'running') return 0;
  if (bucket === 'needs_input') return 1;
  if (bucket === 'failed') return 2;
  if (bucket === 'queued') return 3;
  return 4;
}

function activityKeyForTag(tag: LoungeInteractionTag): AmbientActivityKey {
  return tag;
}

function clientMatchesOrigin(client: string, origin: string | undefined): boolean {
  if (!origin) return false;
  const norm = (value: string) => value.toLowerCase().replace(/_ide$/, '').replace(/_cn$/, '');
  return norm(client) === norm(origin);
}

function pathsMatch(project: string, sessionPath: string): boolean {
  const left = project.replace(/\/+$/, '');
  const right = sessionPath.replace(/\/+$/, '');
  if (!left || !right) return false;
  return left === right || right.startsWith(`${left}/`) || left.startsWith(`${right}/`);
}

function keywordRole(session: OfficeExternalSession): OfficeRole | null {
  const text = `${session.title} ${session.latest_title} ${session.latest_kind}`;
  for (const rule of KEYWORD_RULES) {
    if (rule.re.test(text)) return rule.role;
  }
  return null;
}

function classifyStatus(status: string): StatusBucket {
  const s = (status || '').toLowerCase();
  if (s === 'running' || s === 'in_progress' || s === 'started' || s === 'active') {
    return 'running';
  }
  if (s === 'needs_input') {
    return 'needs_input';
  }
  if (s === 'completed' || s === 'done' || s === 'succeeded' || s === 'success') {
    return 'completed';
  }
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

function tileToWorld(col: number, row: number): {x: number; y: number} {
  return {
    x: (col + 0.5) * TILE_SIZE,
    y: (row + 1) * TILE_SIZE,
  };
}

const MOVING_AGENT_ACTIONS: ReadonlySet<CharacterAction> = new Set([
  'walk',
  'handoff_walk',
  'rescue_run',
]);

function isAgentStationaryForLoungeSeat(
  agent: Pick<AgentEntity, 'seatId' | 'action' | 'path'>,
): boolean {
  return (
    agent.seatId === null &&
    agent.action !== 'dragged' &&
    agent.action !== 'social_chat' &&
    agent.action !== 'social_rps' &&
    !MOVING_AGENT_ACTIONS.has(agent.action) &&
    agent.path.length === 0
  );
}

export function getAgentSeatedOffsetY(
  agent: Pick<AgentEntity, 'seatId' | 'action' | 'path' | 'tileCol' | 'tileRow'>,
  map: OfficeMap,
): number {
  if (
    agent.action === 'dragged' ||
    MOVING_AGENT_ACTIONS.has(agent.action) ||
    agent.path.length !== 0
  ) {
    return 0;
  }
  if (agent.seatId !== null) {
    const seat = map.seats.find((s) => s.id === agent.seatId);
    if (!seat) return 0;
    if (agent.tileCol !== seat.chairCoord.col || agent.tileRow !== seat.chairCoord.row) {
      return 0;
    }
    return seat.seatOffsetY ?? 0;
  }
  if (
    agent.action === 'wait_lock' &&
    agent.tileCol === map.waitBenchCoord.col &&
    agent.tileRow === map.waitBenchCoord.row
  ) {
    return -2;
  }
  if (!isAgentStationaryForLoungeSeat(agent)) return 0;
  const pose = getLoungeSeatingPoseAt(map, agent.tileCol, agent.tileRow);
  return pose?.seatOffsetY ?? 0;
}

export function getAgentSeatedOffsetX(
  agent: Pick<AgentEntity, 'seatId' | 'action' | 'path' | 'tileCol' | 'tileRow'>,
  map: OfficeMap,
): number {
  if (!isAgentStationaryForLoungeSeat(agent)) return 0;
  const pose = getLoungeSeatingPoseAt(map, agent.tileCol, agent.tileRow);
  return pose?.seatOffsetX ?? 0;
}

export function getAgentVisualX(
  agent: Pick<AgentEntity, 'x' | 'seatId' | 'action' | 'path' | 'tileCol' | 'tileRow'>,
  map: OfficeMap,
): number {
  return agent.x + getAgentSeatedOffsetX(agent, map);
}

export function getAgentVisualY(
  agent: Pick<AgentEntity, 'y' | 'seatId' | 'action' | 'path' | 'tileCol' | 'tileRow'>,
  map: OfficeMap,
): number {
  return agent.y + getAgentSeatedOffsetY(agent, map);
}

function worldToTile(x: number, y: number): TileCoord {
  return {
    col: Math.floor(x / TILE_SIZE),
    row: Math.floor((y - 1) / TILE_SIZE),
  };
}

function directionBetween(dx: number, dy: number, fallback: Direction): Direction {
  if (Math.abs(dx) < 0.01 && Math.abs(dy) < 0.01) return fallback;
  if (Math.abs(dx) >= Math.abs(dy)) {
    return dx >= 0 ? 'right' : 'left';
  }
  return dy >= 0 ? 'down' : 'up';
}

function formatToolShort(title: string | null): string {
  if (!title) return 'tool';
  const cleaned = title.trim().replace(/^\[[^\]]+\]\s*/, '');
  const firstToken = cleaned.split(/\s+/)[0] || cleaned;
  const base = firstToken.includes('/') ? firstToken.split('/').pop() || firstToken : firstToken;
  const label = base.length > 0 ? base : cleaned;
  return label.length > 10 ? `${label.slice(0, 9)}…` : label;
}

function formatReplyShort(title: string | null): string {
  if (!title) return t('office.bubble.replying');
  const trimmed = title.trim();
  if (!trimmed) return t('office.bubble.replying');
  return trimmed.length > 10 ? `${trimmed.slice(0, 9)}…` : trimmed;
}

function deriveWorkingBehavior(
  latestKind: string | null,
  latestTitle: string | null,
): {action: CharacterAction; bubble: AgentBubble} {
  const kind = (latestKind || '').toLowerCase();
  if (kind === 'thinking' || kind === 'reasoning' || kind === 'thought') {
    return {
      action: 'idle',
      bubble: {kind: 'thinking', text: t('office.bubble.thinking'), ttl: Infinity, maxTtl: Infinity},
    };
  }
  if (kind === 'tool' || kind === 'tool_call' || kind === 'tool_use') {
    const isRead = READ_TOOL_RE.test(latestTitle || '');
    return {
      action: isRead ? 'read' : 'type',
      bubble: {
        kind: 'tool',
        text: formatToolShort(latestTitle),
        ttl: Infinity,
        maxTtl: Infinity,
      },
    };
  }
  if (kind === 'reply' || kind === 'assistant' || kind === 'message' || kind === 'output') {
    return {
      action: 'type',
      bubble: {
        kind: 'reply',
        text: formatReplyShort(latestTitle),
        ttl: Infinity,
        maxTtl: Infinity,
      },
    };
  }
  if (latestTitle && READ_TOOL_RE.test(latestTitle)) {
    return {
      action: 'read',
      bubble: {
        kind: 'tool',
        text: formatToolShort(latestTitle),
        ttl: Infinity,
        maxTtl: Infinity,
      },
    };
  }
  return {
    action: 'type',
    bubble: {
      kind: 'dots',
      text: '...',
      ttl: Infinity,
      maxTtl: Infinity,
    },
  };
}

export class OfficeSimulation {
  map: OfficeMap;
  agents: Map<string, AgentEntity>;
  ghosts: GhostAgent[];
  /** gitcat, then claudio. `pet` stays the first one for older callers. */
  pets: PetEntity[];
  effects: VisualEffect[];
  animQueue: ScriptedEvent[];
  simTime: number;
  /** Seconds until the next ambient lounge stroll check. */
  ambientTimer: number;
  /** Active pointer drag state when user drags an agent around the studio. */
  dragState: AgentDragState | null;

  private prevSnapshot: Map<string, TaskSnap>;
  private rngState: number;
  private seq: number;
  private alertTimer: number;
  private socialDirectorTimer: number;
  private targetCols: number | null;
  private layoutTasks: OfficeTaskInput[];
  private externalSessions: OfficeExternalSession[];
  private officeScope: OfficeScope;
  private officeOrigin: string | undefined;
  private officePaths: string[];
  private stickyExternalRole: Map<string, OfficeRole>;
  private seatVacantLidClosed: Map<string, boolean>;
  private seatOccupiedSnap: Map<string, boolean>;
  private deskLampManual: Map<string, boolean>;
  private deskPropBubbles: Map<string, DeskPropBubbleState>;

  constructor(initialSeats = 4, seed = 1337) {
    this.targetCols = null;
    this.layoutTasks = [];
    this.map = buildOfficeMap(initialSeats);
    this.agents = new Map();
    this.ghosts = [];
    this.effects = [];
    this.animQueue = [];
    this.prevSnapshot = new Map();
    this.simTime = 0;
    this.rngState = seed >>> 0 || 1;
    this.seq = 0;
    this.alertTimer = 0;
    this.socialDirectorTimer = 25 + this.nextRand() * 20;
    this.dragState = null;
    this.externalSessions = [];
    this.officeScope = 'run';
    this.officeOrigin = undefined;
    this.officePaths = [];
    this.stickyExternalRole = new Map();
    this.seatVacantLidClosed = new Map();
    this.seatOccupiedSnap = new Map();
    this.deskLampManual = new Map();
    this.deskPropBubbles = new Map();
    this.pets = [this.createPet('gitcat'), this.createPet('claudio')];
    this.ambientTimer = 4 + this.nextRand() * 4;
    this.ensureIdleResidents();
    this.warmStartIdleScene();
    this.syncSeatOccupancyState();
  }

  get pet(): PetEntity {
    return this.pets[0];
  }

  set pet(value: PetEntity) {
    this.pets[0] = value;
  }

  private nextRand(): number {
    this.rngState = (Math.imul(1664525, this.rngState) + 1013904223) >>> 0;
    return this.rngState / 0x100000000;
  }

  private nextId(prefix: string): string {
    this.seq += 1;
    return `${prefix}-${this.seq}`;
  }

  private nextBlinkInterval(): number {
    return 2.2 + this.nextRand() * 3.4;
  }

  private createPet(id: PetKind): PetEntity {
    const bounds = id === 'claudio' ? this.map.claudioBounds : this.map.gitcatBounds;
    const home = this.walkableInBounds(bounds) ?? {
      col: bounds.minCol,
      row: bounds.minRow,
    };
    const pos = tileToWorld(home.col, home.row);
    return {
      id,
      name: id,
      x: pos.x,
      y: pos.y,
      tileCol: home.col,
      tileRow: home.row,
      facing: 'down',
      state: 'sit',
      path: [],
      stateTimer: 2.0 + this.nextRand() * 2.5,
      animTime: 0,
      frame: 3,
      bubble: null,
    };
  }

  private walkableInBounds(bounds: {minCol: number; maxCol: number; minRow: number; maxRow: number}): TileCoord | null {
    for (let row = bounds.minRow; row <= bounds.maxRow; row++) {
      for (let col = bounds.minCol; col <= bounds.maxCol; col++) {
        if (isWalkable(this.map, col, row)) return {col, row};
      }
    }
    return null;
  }

  private getSeatById(seatId: string | null): SeatSlot | null {
    if (!seatId) return null;
    return this.map.seats.find((s) => s.id === seatId) ?? null;
  }

  private occupiedSeatIds(excludeKey?: string): Set<string> {
    const set = new Set<string>();
    for (const [k, agent] of this.agents) {
      if (k === excludeKey) continue;
      if (agent.seatId) set.add(agent.seatId);
    }
    return set;
  }

  private assignedSeatIds(excludeKey?: string): Set<string> {
    const set = new Set<string>();
    for (const [k, agent] of this.agents) {
      if (k === excludeKey) continue;
      if (agent.assignedSeatId) set.add(agent.assignedSeatId);
      else if (agent.seatId) set.add(agent.seatId);
    }
    return set;
  }

  private ensureAssignedSeat(agent: AgentEntity): SeatSlot | null {
    const existing = this.getSeatById(agent.assignedSeatId);
    if (existing) return existing;
    const seat = assignSeat(this.map, agent.role, this.assignedSeatIds(agent.key));
    agent.assignedSeatId = seat ? seat.id : null;
    return seat;
  }

  /** If a non-active agent is pretending to work at `seatId`, gently send them to the lounge. */
  private evictPretenderFromSeat(seatId: string, claimantKey: string): void {
    for (const other of this.agents.values()) {
      if (other.key === claimantKey || other.seatId !== seatId) continue;
      const bucket = classifyStatus(other.status);
      if (bucket === 'running' || bucket === 'needs_input' || bucket === 'failed') continue;
      if (other.source === 'external' && other.externalSession?.activity_state === 'active') continue;
      if (other.scriptLock === 'social') {
        this.interruptSocialFor(other.key);
      }
      other.seatId = null;
      if (other.scriptLock === 'none') {
        const spot = this.ensureAgentLoungeSpot(other);
        other.path = findPath(this.map, {col: other.tileCol, row: other.tileRow}, spot);
        other.moveSpeed = WALK_SPEED;
        other.action = other.path.length > 0 ? 'walk' : 'idle';
        other.idleDecisionTimer = 10 + this.nextRand() * 10;
      }
    }
  }

  private seatAgentAtDesk(agent: AgentEntity, seat: SeatSlot): void {
    agent.seatId = seat.id;
    agent.assignedSeatId = seat.id;
    agent.loungeSpotIndex = null;
    agent.path = [];
    this.placeOnTile(agent, seat.chairCoord);
    agent.facing = seat.facing;
    agent.action = 'pretend_work';
    agent.frame = 7;
    setAmbientActivity(agent, STANDBY_ACTIVITY_KEY);
    agent.bubble = null;
  }

  private placeAgentAtLounge(agent: AgentEntity, fallbackAction: 'idle' | 'rest'): void {
    const allocated = this.allocateLoungeSpot(agent.key);
    agent.seatId = null;
    agent.loungeSpotIndex = allocated.index;
    setAmbientActivity(agent, activityKeyForTag(allocated.spot.tag));
    agent.path = [];
    this.placeOnTile(agent, allocated.coord);
    agent.facing = allocated.spot.facing ?? 'down';
    agent.action =
      allocated.spot.tag === 'sofa' || allocated.spot.tag === 'ps5' ? 'rest' : fallbackAction;
    if (allocated.spot.seated) agent.frame = 7;
    agent.bubble = null;
  }

  private placeAtAssignedSeatOrLounge(
    agent: AgentEntity,
    fallbackAction: 'idle' | 'rest' = 'idle',
  ): boolean {
    const seat = this.ensureAssignedSeat(agent);
    if (seat && !this.occupiedSeatIds(agent.key).has(seat.id)) {
      this.seatAgentAtDesk(agent, seat);
      return true;
    }
    this.placeAgentAtLounge(agent, fallbackAction);
    return false;
  }

  private allocateLoungeSpot(excludeKey?: string): LoungeAllocation {
    const spots = this.map.loungeSpots;
    const used = new Set<number>();
    for (const [key, agent] of this.agents) {
      if (key === excludeKey) continue;
      if (agent.loungeSpotIndex !== null) used.add(agent.loungeSpotIndex);
    }
    const freeOn = (side: 'left' | 'right') =>
      spots
        .map((spot, index) => ({spot, index}))
        .filter((item) => item.spot.side === side && !used.has(item.index));
    const counts = this.loungeSideCounts(excludeKey);
    let side: 'left' | 'right';
    if (counts.left < counts.right) side = 'left';
    else if (counts.right < counts.left) side = 'right';
    else side = this.nextRand() < 0.5 ? 'left' : 'right';
    let pool = freeOn(side);
    if (pool.length === 0) {
      side = side === 'left' ? 'right' : 'left';
      pool = freeOn(side);
    }
    if (pool.length === 0) {
      const fallbackIdx = spots.length > 0 ? this.agents.size % spots.length : 0;
      const spot = spots[fallbackIdx] ?? {
        col: this.map.leftLoungeSpan.minCol,
        row: 5,
        side: 'left' as const,
        tag: 'coffee' as const,
      };
      return {index: fallbackIdx, coord: spot, spot};
    }
    const choice = pool[Math.floor(this.nextRand() * pool.length)];
    return {index: choice.index, coord: choice.spot, spot: choice.spot};
  }

  private loungeSideCounts(excludeKey?: string): {left: number; right: number} {
    let left = 0;
    let right = 0;
    for (const [key, agent] of this.agents) {
      if (key === excludeKey || agent.seatId) continue;
      const side = this.agentLoungeSide(agent);
      if (side === 'left') left += 1;
      else if (side === 'right') right += 1;
    }
    return {left, right};
  }

  private agentLoungeSide(agent: AgentEntity): 'left' | 'right' | null {
    if (agent.loungeSpotIndex !== null) {
      const spot = this.map.loungeSpots[agent.loungeSpotIndex];
      if (spot) return spot.side;
    }
    if (agent.tileCol >= this.map.leftLoungeSpan.minCol && agent.tileCol <= this.map.leftLoungeSpan.maxCol) {
      return 'left';
    }
    if (agent.tileCol >= this.map.rightLoungeSpan.minCol && agent.tileCol <= this.map.rightLoungeSpan.maxCol) {
      return 'right';
    }
    return null;
  }

  private findAdjacentMeetCoord(seatCoord: TileCoord): TileCoord {
    const candidates: TileCoord[] = [
      {col: seatCoord.col - 1, row: seatCoord.row},
      {col: seatCoord.col + 1, row: seatCoord.row},
      {col: seatCoord.col, row: seatCoord.row + 1},
      {col: seatCoord.col, row: seatCoord.row - 1},
    ];
    for (const c of candidates) {
      if (isWalkable(this.map, c.col, c.row)) {
        return c;
      }
    }
    return seatCoord;
  }

  /** Stretch or shrink the lounge to `targetCols` without moving workstations or clearing scripts. */
  setTargetCols(targetCols: number): void {
    const next = Number.isFinite(targetCols) ? Math.max(0, Math.floor(targetCols)) : 0;
    if (this.targetCols === next) return;
    this.targetCols = next;
    this.applyLayout(this.layoutTasks, true);
  }

  /**
   * True while someone is working, walking, playing a script, or being interacted with.
   * A sitting cat and idle blinks stay false so the renderer can drop to a slow frame rate.
   */
  hasActiveMotion(): boolean {
    if (this.dragState !== null) return true;
    if (this.effects.length > 0 || this.animQueue.length > 0 || this.ghosts.length > 0) return true;
    if (this.deskPropBubbles.size > 0) return true;
    if (this.pets.some((pet) => pet.bubble)) return true;
    for (const agent of this.agents.values()) {
      const bucket = classifyStatus(agent.status);
      if (bucket === 'running' || bucket === 'needs_input') return true;
      if (agent.source === 'external' && agent.externalSession?.activity_state === 'active') return true;
      if (agent.isSelected) return true;
      if (agent.scriptLock !== 'none') return true;
      if (agent.path.length > 0) return true;
      if (
        agent.action === 'walk' ||
        agent.action === 'dragged' ||
        agent.action === 'social_chat' ||
        agent.action === 'social_rps' ||
        agent.action === 'handoff_walk' ||
        agent.action === 'handoff_give' ||
        agent.action === 'rescue_run' ||
        agent.action === 'wait_lock' ||
        agent.action === 'needs_input'
      ) {
        return true;
      }
    }
    return false;
  }

  private applyLayout(tasks: readonly OfficeTaskInput[], preserveEntities: boolean): void {
    const nextMap = buildOfficeMap(planOfficeLayout(tasks, this.targetCols));
    if (preserveEntities && nextMap.layoutSignature === this.map.layoutSignature) return;
    const prev = this.map;
    this.map = nextMap;
    this.pruneDeskPropStateForMap(nextMap);
    if (!preserveEntities) {
      this.pets = [this.createPet('gitcat'), this.createPet('claudio')];
      return;
    }
    this.rehomeAfterRelayout(prev, nextMap);
  }

  private pruneDeskPropStateForMap(map: OfficeMap): void {
    const validIds = new Set(map.furniture.map((item) => item.id));
    for (const itemId of Array.from(this.deskLampManual.keys())) {
      if (!validIds.has(itemId)) this.deskLampManual.delete(itemId);
    }
    for (const itemId of Array.from(this.deskPropBubbles.keys())) {
      if (!validIds.has(itemId)) this.deskPropBubbles.delete(itemId);
    }
  }

  private mapShift(prev: OfficeMap, next: OfficeMap): MapShift {
    return {
      leftOrigin: prev.leftLoungeSpan.maxCol - (LEFT_LOUNGE_CORE - 1),
      leftDelta: next.centerFocusCol - prev.centerFocusCol,
      rightOrigin: prev.rightLoungeSpan.minCol,
      rightDelta: next.rightLoungeSpan.minCol - prev.rightLoungeSpan.minCol,
    };
  }

  private shiftCol(col: number, shift: MapShift): number {
    if (col >= shift.rightOrigin) return col + shift.rightDelta;
    if (col >= shift.leftOrigin) return col + shift.leftDelta;
    return col;
  }

  private placeOnTile(
    entity: {x: number; y: number; tileCol: number; tileRow: number},
    coord: TileCoord,
  ): void {
    const pos = tileToWorld(coord.col, coord.row);
    entity.x = pos.x;
    entity.y = pos.y;
    entity.tileCol = coord.col;
    entity.tileRow = coord.row;
  }

  private nearestWalkableTile(target: TileCoord): TileCoord {
    if (isWalkable(this.map, target.col, target.row)) return {col: target.col, row: target.row};
    let best: TileCoord = {
      col: Math.min(this.map.cols - 1, Math.max(0, this.map.zones.lounge.minCol)),
      row: 4,
    };
    let bestD = Infinity;
    for (let row = 0; row < this.map.rows; row++) {
      for (let col = 0; col < this.map.cols; col++) {
        if (!isWalkable(this.map, col, row)) continue;
        const dist = Math.abs(col - target.col) + Math.abs(row - target.row);
        if (dist < bestD) {
          bestD = dist;
          best = {col, row};
        }
      }
    }
    return best;
  }

  private nearestLoungeSpot(col: number, row: number): {index: number; coord: TileCoord} {
    const spots = this.map.loungeSpots;
    if (spots.length === 0) {
      return {
        index: 0,
        coord: {col: this.map.zones.lounge.minCol, row: 5},
      };
    }
    let bestIndex = 0;
    let bestD = Infinity;
    for (let i = 0; i < spots.length; i++) {
      const dist = Math.abs(spots[i].col - col) + Math.abs(spots[i].row - row);
      if (dist < bestD) {
        bestD = dist;
        bestIndex = i;
      }
    }
    return {index: bestIndex, coord: spots[bestIndex]};
  }

  private snapAgentToLounge(agent: AgentEntity): void {
    const nearest = this.nearestLoungeSpot(agent.tileCol, agent.tileRow);
    const spot = this.map.loungeSpots[nearest.index];
    agent.loungeSpotIndex = nearest.index;
    agent.path = [];
    this.placeOnTile(agent, nearest.coord);
    const facing = spot?.facing ?? 'down';
    const bucket = classifyStatus(agent.status);
    if (bucket === 'completed' || spot?.tag === 'sofa' || spot?.tag === 'ps5') {
      agent.action = 'rest';
      agent.facing = facing;
    } else if (bucket === 'queued' && agent.bubble?.kind !== 'lock') {
      agent.action = 'idle';
      agent.facing = facing;
    }
    if (spot?.seated) agent.frame = 7;
  }

  private rehomeAfterRelayout(prev: OfficeMap, next: OfficeMap): void {
    const shift = this.mapShift(prev, next);

    const shiftPath = (path: TileCoord[]): TileCoord[] =>
      path.map((step) => ({col: this.shiftCol(step.col, shift), row: step.row}));

    const shiftEntity = (entity: {x: number; tileCol: number}): void => {
      const nextCol = this.shiftCol(entity.tileCol, shift);
      const delta = nextCol - entity.tileCol;
      entity.tileCol = nextCol;
      entity.x += delta * TILE_SIZE;
    };

    for (const agent of this.agents.values()) {
      shiftEntity(agent);
      agent.path = shiftPath(agent.path);

      const tileBad = !isWalkable(next, agent.tileCol, agent.tileRow);
      const pathBad = this.pathBroken(agent.path, {col: agent.tileCol, row: agent.tileRow});
      const matchedSpot = next.loungeSpots.findIndex(
        (spot) => spot.col === agent.tileCol && spot.row === agent.tileRow,
      );
      if (matchedSpot >= 0) agent.loungeSpotIndex = matchedSpot;
      if (agent.scriptLock !== 'none') {
        if (tileBad) {
          const fixed = this.nearestWalkableTile({col: agent.tileCol, row: agent.tileRow});
          this.placeOnTile(agent, fixed);
        }
        if (pathBad) {
          const dest = agent.path.length > 0 ? agent.path[agent.path.length - 1] : null;
          agent.path = dest ? findPath(next, {col: agent.tileCol, row: agent.tileRow}, dest) : [];
        }
        continue;
      }

      const seat = this.getSeatById(agent.seatId);
      if (seat) {
        if (tileBad) {
          this.placeOnTile(agent, seat.chairCoord);
          agent.path = [];
          agent.facing = seat.facing;
        } else if (pathBad) {
          agent.path = findPath(next, {col: agent.tileCol, row: agent.tileRow}, seat.chairCoord);
        }
        continue;
      }

      if (tileBad || pathBad) this.snapAgentToLounge(agent);
    }

    for (const pet of this.pets) {
      shiftEntity(pet);
      pet.path = shiftPath(pet.path);
      const bounds = pet.id === 'claudio' ? next.claudioBounds : next.gitcatBounds;
      const inside =
        pet.tileCol >= bounds.minCol &&
        pet.tileCol <= bounds.maxCol &&
        pet.tileRow >= bounds.minRow &&
        pet.tileRow <= bounds.maxRow;
      const pathBad = this.pathBroken(pet.path, {col: pet.tileCol, row: pet.tileRow});
      if (!inside || !isWalkable(next, pet.tileCol, pet.tileRow) || pathBad) {
        const home = this.walkableInBounds(bounds) ?? this.nearestWalkableTile({
          col: bounds.minCol,
          row: bounds.minRow,
        });
        this.placeOnTile(pet, home);
        pet.path = [];
        pet.state = 'sit';
      }
    }

    for (const ghost of this.ghosts) {
      const ghostCol = worldToTile(ghost.x, ghost.y).col;
      const nextCol = this.shiftCol(ghostCol, shift);
      ghost.x += (nextCol - ghostCol) * TILE_SIZE;
      ghost.path = shiftPath(ghost.path);
      const ghostTile = worldToTile(ghost.x, ghost.y);
      if (!isWalkable(next, ghostTile.col, ghostTile.row)) {
        const spot = this.nearestLoungeSpot(ghostTile.col, ghostTile.row);
        const pos = tileToWorld(spot.coord.col, spot.coord.row);
        ghost.x = pos.x;
        ghost.y = pos.y;
        ghost.path = [];
      } else if (this.pathBroken(ghost.path, ghostTile)) {
        const dest = ghost.path[ghost.path.length - 1];
        ghost.path = dest ? findPath(next, ghostTile, dest) : [];
      }
    }

    for (const effect of this.effects) {
      const effectCol = effect.col ?? Math.floor(effect.x / TILE_SIZE);
      const nextCol = this.shiftCol(effectCol, shift);
      const delta = nextCol - effectCol;
      if (delta !== 0) {
        effect.x += delta * TILE_SIZE;
        if (effect.col != null) effect.col = nextCol;
      }
    }
    for (const event of this.animQueue) {
      if (event.kind === 'dag_handoff') {
        event.meetCoord = {
          col: this.shiftCol(event.meetCoord.col, shift),
          row: event.meetCoord.row,
        };
      }
    }
    if (this.dragState) {
      const nextOriginCol = this.shiftCol(this.dragState.originTileCol, shift);
      const delta = nextOriginCol - this.dragState.originTileCol;
      this.dragState.originTileCol = nextOriginCol;
      this.dragState.originX += delta * TILE_SIZE;
    }
  }

  private pathBroken(path: readonly TileCoord[], from: TileCoord): boolean {
    let prev = from;
    for (const step of path) {
      if (!isWalkable(this.map, step.col, step.row)) return true;
      if (Math.abs(step.col - prev.col) + Math.abs(step.row - prev.row) !== 1) return true;
      prev = step;
    }
    return false;
  }

  private computeBrowserWaitKeys(tasks: readonly OfficeTaskInput[]): Set<string> {
    const waitKeys = new Set<string>();
    const byGroup = new Map<string, OfficeTaskInput[]>();
    for (const task of tasks) {
      if (!hasBrowserLock(task.resourceLocks)) continue;
      const groupKey = task.runId || '__default__';
      const list = byGroup.get(groupKey);
      if (list) list.push(task);
      else byGroup.set(groupKey, [task]);
    }

    for (const group of byGroup.values()) {
      if (group.length < 2) continue;
      const hasRunning = group.some((t) => {
        const b = classifyStatus(t.status);
        return b === 'running' || b === 'needs_input';
      });
      for (const t of group) {
        const bucket = classifyStatus(t.status);
        if (bucket === 'queued' && (hasRunning || group.length >= 2)) {
          waitKeys.add(t.key);
        }
      }
    }
    return waitKeys;
  }

  syncTasks(tasks: OfficeTaskInput[], opts: SyncTasksOptions): void {
    this.layoutTasks = tasks.slice();
    this.captureExternalOpts(opts);

    if (opts.resetAnimations) {
      this.animQueue = [];
      this.effects = [];
      this.ghosts = [];
      this.dragState = null;
      this.alertTimer = 0;
      this.prevSnapshot.clear();
      this.agents.clear();
      this.seatVacantLidClosed.clear();
      this.seatOccupiedSnap.clear();
      this.deskLampManual.clear();
      this.deskPropBubbles.clear();
      this.applyLayout(tasks, false);
      this.placeAllTasksAtFinalState(tasks);
      this.ensureIdleResidents();
      this.applyExternalClaims();
      this.warmStartIdleScene();
      this.syncSeatOccupancyState();
      this.recordSnapshot(tasks, true);
      return;
    }

    this.applyLayout(tasks, true);
    const plan = this.planRoles(tasks);
    this.rekeyResidents(plan, tasks);
    const browserWaitKeys = this.computeBrowserWaitKeys(tasks);
    const keep = new Set<string>(tasks.map((task) => task.key));
    for (const role of OFFICE_ROLES) {
      if (!plan.primary.has(role)) keep.add(residentKey(role));
    }

    for (const key of Array.from(this.agents.keys())) {
      if (!keep.has(key)) {
        this.interruptSocialFor(key);
        if (this.dragState?.agentKey === key) this.dragState = null;
        this.agents.delete(key);
        this.animQueue = this.animQueue.filter((ev) => {
          if (ev.kind === 'dag_handoff') return ev.fromKey !== key && ev.toKey !== key;
          if (ev.kind === 'social_pair') return ev.aKey !== key && ev.bKey !== key;
          return ev.agentKey !== key;
        });
      }
    }

    // Index tasks for quick lookup (by key and by runId:taskId).
    const taskByKey = new Map<string, OfficeTaskInput>();
    const taskByRunTaskId = new Map<string, OfficeTaskInput>();
    for (const t of tasks) {
      taskByKey.set(t.key, t);
      taskByRunTaskId.set(`${t.runId}::${t.taskId}`, t);
    }

    // Track which tasks just became completed this sync so DAG handoff can detect them.
    const newlyCompletedKeys = new Set<string>();
    for (const task of tasks) {
      const prev = this.prevSnapshot.get(task.key);
      if (classifyStatus(task.status) === 'completed') {
        if (prev && classifyStatus(prev.status) !== 'completed') {
          newlyCompletedKeys.add(task.key);
        }
      }
    }

    // Detect DAG handoff pairs (A completed now or within 3s, B pending/queued -> running and dependsOn A).
    const handoffPairs: Array<{fromTask: OfficeTaskInput; toTask: OfficeTaskInput}> = [];
    const handoffFromKeys = new Set<string>();
    const handoffToKeys = new Set<string>();

    for (const taskB of tasks) {
      if (classifyStatus(taskB.status) !== 'running') continue;
      if (!taskB.dependsOn || taskB.dependsOn.length === 0) continue;
      const prevB = this.prevSnapshot.get(taskB.key);
      const wasQueuedOrAbsent = !prevB || classifyStatus(prevB.status) === 'queued';
      if (!wasQueuedOrAbsent) continue;

      for (const depId of taskB.dependsOn) {
        const candidateA =
          taskByRunTaskId.get(`${taskB.runId}::${depId}`) ?? taskByKey.get(depId);
        if (!candidateA || candidateA.key === taskB.key) continue;
        if (classifyStatus(candidateA.status) !== 'completed') continue;
        if (handoffFromKeys.has(candidateA.key)) continue;

        const prevA = this.prevSnapshot.get(candidateA.key);
        const justCompleted = newlyCompletedKeys.has(candidateA.key);
        const recentlyCompleted =
          prevA?.completedAt !== null &&
          prevA?.completedAt !== undefined &&
          this.simTime - prevA.completedAt <= HANDOFF_RECENT_WINDOW_SEC;

        if (justCompleted || recentlyCompleted) {
          handoffPairs.push({fromTask: candidateA, toTask: taskB});
          handoffFromKeys.add(candidateA.key);
          handoffToKeys.add(taskB.key);
          break;
        }
      }
    }

    // Release seat reservations only for completed tasks that are about to hand off (keeping physical x/y).
    // Queued/completed agents standing by at their desks keep their seatId until evicted by an active task.
    for (const task of tasks) {
      const existing = this.agents.get(task.key);
      if (!existing) continue;
      if (handoffFromKeys.has(task.key)) {
        existing.seatId = null;
      }
    }

    // Update or create each agent and enqueue scripts. Primaries take role desks before clones.
    for (const task of plan.ordered) {
      const prev = this.prevSnapshot.get(task.key);
      const prevBucket = prev ? classifyStatus(prev.status) : null;
      const nextBucket = classifyStatus(task.status);
      const role = resolveOfficeRole({role: task.role, readOnly: task.readOnly});
      const waitingLock = browserWaitKeys.has(task.key);

      let agent = this.agents.get(task.key);
      const isNewAgent = !agent;

      if (!agent) {
        agent = this.createAgentEntity(task, role);
        this.agents.set(task.key, agent);
      } else {
        this.refreshAgentMetadata(agent, task, role);
      }
      this.applySimulationIdentity(agent, task, plan);
      this.ensureAssignedSeat(agent);

      // Skip overwriting coordinates while user is actively dragging this agent.
      if (this.dragState?.agentKey === agent.key) {
        continue;
      }

      // 3. Fallback rescue detection (fallbackFrom changed from empty/other to a non-empty value).
      const prevFallback = prev?.fallbackFrom ?? null;
      const nextFallback = task.fallbackFrom ?? null;
      const rescueTriggered =
        nextFallback !== null &&
        nextFallback !== '' &&
        nextFallback !== prevFallback &&
        (prev !== undefined || nextBucket === 'running');

      if (rescueTriggered && nextBucket === 'running') {
        this.interruptSocialFor(agent.key);
        const oldRole = prev?.role ?? agent.displayRole;
        const rescueRole: OfficeRole = oldRole !== role ? role : 'chief';
        this.triggerRescueScript(agent, oldRole, rescueRole);
        continue;
      }

      // Skip normal repositioning if currently performing a handoff delivery.
      if (handoffFromKeys.has(task.key)) {
        this.interruptSocialFor(agent.key);
        // Will be configured immediately below in handoffPairs loop.
        continue;
      }
      if (agent.scriptLock === 'handoff') {
        continue;
      }

      if (nextBucket === 'running') {
        this.interruptSocialFor(agent.key);
        // Claim dedicated assigned seat (evicting any idle pretender if needed).
        let seat = this.getSeatById(agent.seatId) ?? this.getSeatById(agent.assignedSeatId);
        if (seat) {
          this.evictPretenderFromSeat(seat.id, agent.key);
        }
        if (!seat || this.occupiedSeatIds(agent.key).has(seat.id)) {
          seat = assignSeat(this.map, agent.role, this.occupiedSeatIds(agent.key));
        }
        agent.seatId = seat ? seat.id : null;
        if (seat) agent.assignedSeatId = seat.id;
        agent.loungeSpotIndex = null;

        const targetCoord = seat?.chairCoord ?? {col: this.map.zones.dev.minCol + 1, row: 4};
        const targetPos = tileToWorld(targetCoord.col, targetCoord.row);

        // 4. Resource lock swap: previously waiting on bench, now running.
        if (prev?.waitingLock && !handoffToKeys.has(task.key)) {
          agent.scriptLock = 'lock_swap';
          agent.moveSpeed = FAST_WALK_SPEED;
          agent.path = findPath(this.map, {col: agent.tileCol, row: agent.tileRow}, targetCoord);
          agent.action = agent.path.length > 0 ? 'walk' : deriveWorkingBehavior(task.latestKind, task.latestTitle).action;
          agent.bubble = {kind: 'handoff', text: t('office.bubble.lock_acquired'), ttl: 1.4, maxTtl: 1.4};
          this.animQueue.push({
            id: this.nextId('lockswap'),
            kind: 'lock_swap',
            agentKey: agent.key,
            seatId: agent.seatId,
            timer: 3.0,
          });
          continue;
        }

        // 1. Receiver side of DAG handoff: walk to seat and wait to receive.
        if (handoffToKeys.has(task.key)) {
          if (isNewAgent) {
            agent.x = targetPos.x;
            agent.y = targetPos.y;
            agent.tileCol = targetCoord.col;
            agent.tileRow = targetCoord.row;
            agent.facing = seat?.facing ?? 'up';
            agent.path = [];
          } else {
            agent.path = findPath(this.map, {col: agent.tileCol, row: agent.tileRow}, targetCoord);
            agent.moveSpeed = FAST_WALK_SPEED;
            if (agent.path.length > 0) {
              agent.action = 'walk';
            }
          }
          continue;
        }

        // 2. New task entrance (not triggered by handoff / rescue / lock_swap).
        const justStarted = prevBucket !== 'running';
        if (justStarted) {
          if (isNewAgent) {
            // Matrix digital rain spawn directly at seat.
            agent.x = targetPos.x;
            agent.y = targetPos.y;
            agent.tileCol = targetCoord.col;
            agent.tileRow = targetCoord.row;
            agent.facing = seat?.facing ?? 'up';
            agent.path = [];
            agent.opacity = 0.25;
            agent.scriptLock = 'entrance';
            const working = deriveWorkingBehavior(task.latestKind, task.latestTitle);
            agent.action = working.action;
            agent.bubble = working.bubble;
            this.effects.push({
              id: this.nextId('fx-matrix'),
              kind: 'matrix_spawn',
              x: targetPos.x,
              y: targetPos.y,
              col: targetCoord.col,
              row: targetCoord.row,
              seatId: agent.seatId ?? undefined,
              elapsed: 0,
              duration: MATRIX_SPAWN_SEC,
              color: '#22c55e',
            });
            this.animQueue.push({
              id: this.nextId('entrance'),
              kind: 'entrance',
              agentKey: agent.key,
              mode: 'matrix',
              seatId: agent.seatId,
              timer: MATRIX_SPAWN_SEC,
            });
          } else {
            // Walk briskly from lounge/current spot to desk.
            agent.path = findPath(this.map, {col: agent.tileCol, row: agent.tileRow}, targetCoord);
            agent.moveSpeed = FAST_WALK_SPEED;
            agent.scriptLock = 'entrance';
            if (agent.path.length > 0) {
              agent.action = 'walk';
              if (agent.bubble?.kind === 'needs_input') {
                agent.bubble = null;
              }
            } else {
              const working = deriveWorkingBehavior(task.latestKind, task.latestTitle);
              agent.action = working.action;
              agent.bubble = working.bubble;
              agent.scriptLock = 'none';
            }
            this.animQueue.push({
              id: this.nextId('entrance'),
              kind: 'entrance',
              agentKey: agent.key,
              mode: 'walk_in',
              seatId: agent.seatId,
              timer: 4.0,
            });
          }
          continue;
        }

        // Ongoing running task: update working animation if not mid-script.
        if (agent.scriptLock === 'none' && agent.path.length === 0) {
          const working = deriveWorkingBehavior(task.latestKind, task.latestTitle);
          agent.action = working.action;
          if (!agent.bubble || agent.bubble.ttl === Infinity) {
            agent.bubble = working.bubble;
          }
          if (seat) agent.facing = seat.facing;
        }
      } else if (nextBucket === 'needs_input') {
        this.interruptSocialFor(agent.key);
        this.animQueue = this.animQueue.filter(
          (ev) => ev.kind === 'dag_handoff' || ev.kind === 'social_pair' || ev.agentKey !== agent.key,
        );
        let seat = this.getSeatById(agent.seatId) ?? this.getSeatById(agent.assignedSeatId);
        if (seat) this.evictPretenderFromSeat(seat.id, agent.key);
        if (!seat || this.occupiedSeatIds(agent.key).has(seat.id)) {
          seat = assignSeat(this.map, agent.role, this.occupiedSeatIds(agent.key));
        }
        agent.seatId = seat ? seat.id : null;
        if (seat) agent.assignedSeatId = seat.id;
        agent.loungeSpotIndex = null;
        agent.scriptLock = 'none';
        agent.carryingPaper = false;
        agent.opacity = 1;
        agent.path = [];
        if (seat) {
          this.placeOnTile(agent, seat.chairCoord);
          agent.facing = seat.facing;
        }
        agent.action = 'needs_input';
        agent.bubble = {
          kind: 'needs_input',
          text: t('office.bubble.needs_input'),
          ttl: Infinity,
          maxTtl: Infinity,
        };
        if (prevBucket !== 'needs_input') {
          this.alertTimer = Math.max(this.alertTimer, ALERT_HIGHLIGHT_SEC);
        }
      } else if (nextBucket === 'failed') {
        this.interruptSocialFor(agent.key);
        let seat = this.getSeatById(agent.seatId) ?? this.getSeatById(agent.assignedSeatId);
        if (seat) this.evictPretenderFromSeat(seat.id, agent.key);
        if (!seat || this.occupiedSeatIds(agent.key).has(seat.id)) {
          seat = assignSeat(this.map, agent.role, this.occupiedSeatIds(agent.key));
        }
        agent.seatId = seat ? seat.id : null;
        if (seat) agent.assignedSeatId = seat.id;
        agent.loungeSpotIndex = null;
        agent.scriptLock = 'none';
        agent.carryingPaper = false;
        agent.path = [];
        if (seat && isNewAgent) {
          const pos = tileToWorld(seat.chairCoord.col, seat.chairCoord.row);
          agent.x = pos.x;
          agent.y = pos.y;
          agent.tileCol = seat.chairCoord.col;
          agent.tileRow = seat.chairCoord.row;
          agent.facing = seat.facing;
        }
        agent.action = 'error';
        agent.bubble = {kind: 'error', text: '!', ttl: Infinity, maxTtl: Infinity};
        if (prevBucket !== 'failed') {
          this.alertTimer = Math.max(this.alertTimer, ALERT_HIGHLIGHT_SEC);
        }
      } else if (nextBucket === 'queued') {
        agent.carryingPaper = false;
        if (waitingLock) {
          this.interruptSocialFor(agent.key);
          agent.seatId = null;
          agent.scriptLock = 'none';
          agent.loungeSpotIndex = null;
          const bench = this.map.waitBenchCoord;
          if (isNewAgent) {
            const pos = tileToWorld(bench.col, bench.row);
            agent.x = pos.x;
            agent.y = pos.y;
            agent.tileCol = bench.col;
            agent.tileRow = bench.row;
            agent.path = [];
            agent.facing = 'left';
            agent.action = 'wait_lock';
          } else if (agent.tileCol !== bench.col || agent.tileRow !== bench.row) {
            agent.path = findPath(this.map, {col: agent.tileCol, row: agent.tileRow}, bench);
            agent.moveSpeed = WALK_SPEED;
            agent.action = agent.path.length > 0 ? 'walk' : 'wait_lock';
          } else {
            agent.action = 'wait_lock';
            agent.facing = 'left';
          }
          agent.bubble = {kind: 'lock', text: t('office.bubble.wait_lock'), ttl: Infinity, maxTtl: Infinity};
        } else {
          if (agent.scriptLock === 'social' || agent.action === 'pretend_work' || agent.path.length > 0) {
            // Already freely socializing, standing by at desk, or strolling.
            continue;
          }
          if (prevBucket === 'queued' && !prev?.waitingLock && agent.loungeSpotIndex !== null) {
            // Currently taking a scheduled lounge break; will return to desk when timer expires.
            continue;
          }
          agent.scriptLock = 'none';
          const seat = this.ensureAssignedSeat(agent);
          if (seat && !this.occupiedSeatIds(agent.key).has(seat.id)) {
            if (isNewAgent || (agent.tileCol === seat.chairCoord.col && agent.tileRow === seat.chairCoord.row)) {
              this.seatAgentAtDesk(agent, seat);
              agent.idleDecisionTimer = 20 + this.nextRand() * 40;
            } else {
              agent.seatId = seat.id;
              agent.loungeSpotIndex = null;
              agent.path = findPath(this.map, {col: agent.tileCol, row: agent.tileRow}, seat.chairCoord);
              agent.moveSpeed = WALK_SPEED;
              agent.action = agent.path.length > 0 ? 'walk' : 'pretend_work';
              setAmbientActivity(agent, STANDBY_ACTIVITY_KEY);
              agent.bubble = null;
              agent.idleDecisionTimer = 30 + this.nextRand() * 30;
              if (agent.path.length === 0) {
                this.placeOnTile(agent, seat.chairCoord);
                agent.facing = seat.facing;
              }
            }
          } else {
            agent.seatId = null;
            const spot = this.ensureAgentLoungeSpot(agent);
            if (isNewAgent) {
              this.placeOnTile(agent, spot);
              agent.path = [];
              agent.facing = spot.facing ?? 'down';
              agent.action = spot.tag === 'sofa' || spot.tag === 'ps5' ? 'rest' : 'idle';
              if (spot.seated) agent.frame = 7;
              agent.bubble = null;
            } else if (
              prevBucket === 'running' ||
              prevBucket === 'needs_input' ||
              prevBucket === 'failed' ||
              prev?.waitingLock ||
              agent.tileCol !== spot.col ||
              agent.tileRow !== spot.row
            ) {
              agent.path = findPath(this.map, {col: agent.tileCol, row: agent.tileRow}, spot);
              agent.moveSpeed = WALK_SPEED;
              agent.action =
                agent.path.length > 0
                  ? 'walk'
                  : spot.tag === 'sofa' || spot.tag === 'ps5'
                    ? 'rest'
                    : 'idle';
              if (agent.path.length === 0) {
                agent.facing = spot.facing ?? 'down';
                if (spot.seated) agent.frame = 7;
              }
              agent.bubble = null;
            }
            agent.idleDecisionTimer = 10 + this.nextRand() * 10;
          }
        }
      } else {
        // completed (not handing off)
        agent.carryingPaper = false;
        if (
          prevBucket === 'completed' &&
          (agent.scriptLock === 'social' ||
            agent.action === 'pretend_work' ||
            agent.path.length > 0 ||
            agent.loungeSpotIndex !== null)
        ) {
          continue;
        }
        if (isNewAgent) {
          this.placeAtAssignedSeatOrLounge(agent, 'rest');
          agent.idleDecisionTimer = agent.seatId !== null ? 20 + this.nextRand() * 40 : 10 + this.nextRand() * 10;
        } else {
          const justDone = prevBucket !== 'completed';
          const seat = this.ensureAssignedSeat(agent);
          if (seat && !this.occupiedSeatIds(agent.key).has(seat.id)) {
            agent.seatId = seat.id;
            agent.loungeSpotIndex = null;
            setAmbientActivity(agent, STANDBY_ACTIVITY_KEY);
            agent.idleDecisionTimer = 30 + this.nextRand() * 30;
            if (agent.tileCol === seat.chairCoord.col && agent.tileRow === seat.chairCoord.row) {
              agent.path = [];
              agent.facing = seat.facing;
              agent.action = 'pretend_work';
            } else {
              agent.path = findPath(this.map, {col: agent.tileCol, row: agent.tileRow}, seat.chairCoord);
              agent.moveSpeed = WALK_SPEED;
              agent.action = agent.path.length > 0 ? 'walk' : 'pretend_work';
              if (agent.path.length === 0) {
                this.placeOnTile(agent, seat.chairCoord);
                agent.facing = seat.facing;
              }
            }
            agent.bubble = justDone ? {kind: 'done', text: '✓', ttl: 2.0, maxTtl: 2.0} : null;
          } else {
            agent.seatId = null;
            const spot = this.ensureAgentLoungeSpot(agent);
            agent.bubble = justDone ? {kind: 'done', text: '✓', ttl: 2.0, maxTtl: 2.0} : null;
            agent.idleDecisionTimer = 10 + this.nextRand() * 10;
            if (agent.tileCol !== spot.col || agent.tileRow !== spot.row) {
              agent.path = findPath(this.map, {col: agent.tileCol, row: agent.tileRow}, spot);
              agent.moveSpeed = WALK_SPEED;
              agent.action = agent.path.length > 0 ? 'walk' : 'rest';
              if (agent.path.length === 0) {
                agent.facing = spot.facing ?? 'down';
                if (spot.seated) agent.frame = 7;
              }
            } else {
              agent.action = 'rest';
              agent.facing = spot.facing ?? 'down';
              if (spot.seated) agent.frame = 7;
            }
          }
        }
      }
    }

    // Wire up detected DAG handoff scripts now that both A and B agents exist & seats are assigned.
    for (const pair of handoffPairs) {
      const agentA = this.agents.get(pair.fromTask.key);
      const agentB = this.agents.get(pair.toTask.key);
      if (!agentA || !agentB) continue;
      this.triggerDagHandoff(agentA, agentB);
    }

    this.ensureIdleResidents();
    this.applyExternalClaims();
    this.syncSeatOccupancyState();
    this.recordSnapshot(tasks, false);
  }

  private placeAllTasksAtFinalState(tasks: readonly OfficeTaskInput[]): void {
    const browserWaitKeys = this.computeBrowserWaitKeys(tasks);
    const plan = this.planRoles(tasks);

    for (const task of plan.ordered) {
      const role = resolveOfficeRole({role: task.role, readOnly: task.readOnly});
      const agent = this.createAgentEntity(task, role);
      const bucket = classifyStatus(task.status);
      const reservedSeat = this.ensureAssignedSeat(agent);

      if (bucket === 'running') {
        const seat = reservedSeat ?? assignSeat(this.map, role, this.occupiedSeatIds());
        agent.seatId = seat ? seat.id : null;
        if (seat) agent.assignedSeatId = seat.id;
        const coord = seat?.chairCoord ?? {col: this.map.zones.dev.minCol + 1, row: 4};
        this.placeOnTile(agent, coord);
        agent.facing = seat?.facing ?? 'up';
        const working = deriveWorkingBehavior(task.latestKind, task.latestTitle);
        agent.action = working.action;
        agent.bubble = working.bubble;
      } else if (bucket === 'needs_input') {
        const seat = reservedSeat ?? assignSeat(this.map, role, this.occupiedSeatIds());
        agent.seatId = seat ? seat.id : null;
        if (seat) agent.assignedSeatId = seat.id;
        const coord = seat?.chairCoord ?? {col: this.map.zones.dev.minCol + 1, row: 4};
        this.placeOnTile(agent, coord);
        agent.facing = seat?.facing ?? 'down';
        agent.action = 'needs_input';
        agent.bubble = {
          kind: 'needs_input',
          text: t('office.bubble.needs_input'),
          ttl: Infinity,
          maxTtl: Infinity,
        };
      } else if (bucket === 'failed') {
        const seat = reservedSeat ?? assignSeat(this.map, role, this.occupiedSeatIds());
        agent.seatId = seat ? seat.id : null;
        if (seat) agent.assignedSeatId = seat.id;
        const coord = seat?.chairCoord ?? this.allocateLoungeSpot().coord;
        this.placeOnTile(agent, coord);
        agent.facing = seat?.facing ?? 'down';
        agent.action = 'error';
        agent.bubble = {kind: 'error', text: '!', ttl: Infinity, maxTtl: Infinity};
      } else if (bucket === 'queued') {
        if (browserWaitKeys.has(task.key)) {
          const bench = this.map.waitBenchCoord;
          this.placeOnTile(agent, bench);
          agent.facing = 'left';
          agent.action = 'wait_lock';
          agent.bubble = {kind: 'lock', text: t('office.bubble.wait_lock'), ttl: Infinity, maxTtl: Infinity};
        } else {
          this.placeAtAssignedSeatOrLounge(agent, 'idle');
        }
      } else {
        this.placeAtAssignedSeatOrLounge(agent, 'rest');
      }

      this.applySimulationIdentity(agent, task, plan);
      if (agent.loungeSpotIndex !== null) {
        const spot = this.map.loungeSpots[agent.loungeSpotIndex];
        if (spot) setAmbientActivity(agent, activityKeyForTag(spot.tag));
      }
      this.agents.set(agent.key, agent);
    }
  }

  private createAgentEntity(task: OfficeTaskInput, role: OfficeRole): AgentEntity {
    const fallbackCoord = this.map.loungeSpots[0] ?? {col: this.map.zones.lounge.minCol, row: 5};
    const pos = tileToWorld(fallbackCoord.col, fallbackCoord.row);
    let rawRoleLabel: string | null = task.roleLabel ?? null;
    const agent: AgentEntity = {
      key: task.key,
      runId: task.runId,
      runName: task.runName,
      projectLabel: task.projectLabel,
      taskId: task.taskId,
      role,
      displayRole: role,
      get roleLabel(): string {
        return resolveBuiltinRoleLabel(agent.role, rawRoleLabel);
      },
      set roleLabel(value: string) {
        rawRoleLabel = value || null;
      },
      status: task.status,
      worker: task.worker,
      model: task.model,
      readOnly: task.readOnly,
      dependsOn: [...task.dependsOn],
      resourceLocks: [...task.resourceLocks],
      fallbackFrom: task.fallbackFrom,
      elapsedSeconds: task.elapsedSeconds,
      latestKind: task.latestKind,
      latestTitle: task.latestTitle,
      isSelected: task.isSelected,
      isCurrentRun: task.isCurrentRun,
      x: pos.x,
      y: pos.y,
      tileCol: fallbackCoord.col,
      tileRow: fallbackCoord.row,
      facing: 'down',
      action: 'idle',
      seatId: null,
      assignedSeatId: null,
      loungeSpotIndex: null,
      path: [],
      moveSpeed: WALK_SPEED,
      animTime: this.nextRand() * 2,
      frame: 1,
      blinkTimer: this.nextBlinkInterval(),
      isBlinking: false,
      carryingPaper: false,
      bubble: null,
      scriptLock: 'none',
      opacity: 1,
      isResident: false,
      variantIndex: 0,
      source: 'idle',
      externalSession: null,
      ambientActivityKey: null,
      ambientActivityParams: undefined,
      get ambientActivity(): string | null {
        return formatAmbientActivity(agent.ambientActivityKey, agent.ambientActivityParams);
      },
      idleDecisionTimer: 20.0 + this.nextRand() * 40.0,
      socialPartnerKey: null,
      socialCooldown: 0,
      dragOffsetY: 0,
    };
    return agent;
  }

  private refreshAgentMetadata(
    agent: AgentEntity,
    task: OfficeTaskInput,
    role: OfficeRole,
  ): void {
    agent.runId = task.runId;
    agent.runName = task.runName;
    agent.projectLabel = task.projectLabel;
    agent.taskId = task.taskId;
    agent.role = role;
    if (agent.scriptLock !== 'rescue') {
      agent.displayRole = role;
    }
    agent.roleLabel = task.roleLabel || '';
    agent.status = task.status;
    agent.worker = task.worker;
    agent.model = task.model;
    agent.readOnly = task.readOnly;
    agent.dependsOn = [...task.dependsOn];
    agent.resourceLocks = [...task.resourceLocks];
    agent.fallbackFrom = task.fallbackFrom;
    agent.elapsedSeconds = task.elapsedSeconds;
    agent.latestKind = task.latestKind;
    agent.latestTitle = task.latestTitle;
    agent.isSelected = task.isSelected;
    agent.isCurrentRun = task.isCurrentRun;
  }

  private ensureAgentLoungeSpot(agent: AgentEntity): LoungeSpot {
    if (
      agent.loungeSpotIndex !== null &&
      agent.loungeSpotIndex >= 0 &&
      agent.loungeSpotIndex < this.map.loungeSpots.length
    ) {
      const spot = this.map.loungeSpots[agent.loungeSpotIndex];
      setAmbientActivity(agent, activityKeyForTag(spot.tag));
      return spot;
    }
    const allocated = this.allocateLoungeSpot(agent.key);
    agent.loungeSpotIndex = allocated.index;
    setAmbientActivity(agent, activityKeyForTag(allocated.spot.tag));
    return allocated.spot;
  }

  private triggerDagHandoff(agentA: AgentEntity, agentB: AgentEntity): void {
    const seatB = this.getSeatById(agentB.seatId);
    const targetSeatCoord = seatB?.chairCoord ?? {col: agentB.tileCol, row: agentB.tileRow};
    const meetCoord = this.findAdjacentMeetCoord(targetSeatCoord);

    agentA.seatId = null;
    agentA.loungeSpotIndex = null;
    agentA.scriptLock = 'handoff';
    agentA.carryingPaper = true;
    agentA.moveSpeed = FAST_WALK_SPEED;
    agentA.path = findPath(this.map, {col: agentA.tileCol, row: agentA.tileRow}, meetCoord);

    this.alertTimer = Math.max(this.alertTimer, ALERT_HIGHLIGHT_SEC);

    if (agentA.path.length === 0) {
      this.startHandoffExchange(agentA, agentB);
      this.animQueue.push({
        id: this.nextId('handoff'),
        kind: 'dag_handoff',
        fromKey: agentA.key,
        toKey: agentB.key,
        targetSeatId: agentB.seatId,
        meetCoord,
        phase: 'exchange',
        timer: HANDOFF_EXCHANGE_SEC,
      });
    } else {
      agentA.action = 'handoff_walk';
      agentA.bubble = {kind: 'handoff', text: t('office.bubble.handoff_walking'), ttl: 4.0, maxTtl: 4.0};
      this.animQueue.push({
        id: this.nextId('handoff'),
        kind: 'dag_handoff',
        fromKey: agentA.key,
        toKey: agentB.key,
        targetSeatId: agentB.seatId,
        meetCoord,
        phase: 'walk_to_target',
        timer: 6.0,
      });
    }
  }

  private startHandoffExchange(agentA: AgentEntity, agentB: AgentEntity): void {
    agentA.action = 'handoff_give';
    agentA.carryingPaper = true;
    agentA.facing = directionBetween(agentB.x - agentA.x, agentB.y - agentA.y, agentA.facing);
    agentA.bubble = {
      kind: 'handoff',
      text: t('office.bubble.handoff'),
      ttl: HANDOFF_EXCHANGE_SEC,
      maxTtl: HANDOFF_EXCHANGE_SEC,
    };

    agentB.facing = directionBetween(agentA.x - agentB.x, agentA.y - agentB.y, agentB.facing);
    agentB.bubble = {
      kind: 'handoff',
      text: t('office.bubble.handoff_ack'),
      ttl: HANDOFF_EXCHANGE_SEC,
      maxTtl: HANDOFF_EXCHANGE_SEC,
    };

    this.effects.push({
      id: this.nextId('fx-sparkle'),
      kind: 'handoff_sparkle',
      x: (agentA.x + agentB.x) / 2,
      y: (agentA.y + agentB.y) / 2 - 12,
      elapsed: 0,
      duration: HANDOFF_EXCHANGE_SEC,
      color: '#38bdf8',
    });
  }

  private triggerRescueScript(
    agent: AgentEntity,
    oldRole: OfficeRole,
    newRole: OfficeRole,
  ): void {
    let seat = this.getSeatById(agent.seatId);
    if (!seat) {
      seat = assignSeat(this.map, agent.role, this.occupiedSeatIds(agent.key));
      agent.seatId = seat ? seat.id : null;
    }
    const seatCoord = seat?.chairCoord ?? {col: agent.tileCol, row: agent.tileRow};
    const seatPos = tileToWorld(seatCoord.col, seatCoord.row);

    // Spawn departing ghost of the rate-limited original worker.
    const loungeTarget = this.map.loungeSpots[0] ?? {col: this.map.zones.lounge.minCol, row: 5};
    const ghostStart = {col: agent.tileCol, row: agent.tileRow};
    const ghostPath = findPath(this.map, ghostStart, loungeTarget);
    this.ghosts.push({
      id: this.nextId('ghost'),
      role: oldRole,
      x: agent.x,
      y: agent.y,
      facing: 'right',
      path: ghostPath,
      moveSpeed: WALK_SPEED * 1.1,
      animTime: 0,
      frame: 0,
      bubble: {kind: 'rescue', text: t('office.bubble.rate_limited'), ttl: 2.2, maxTtl: 2.2},
      ttl: 3.5,
    });

    // Bring rescue runner in along the corridor from the lounge/edge toward the seat.
    const spawnCol = Math.min(this.map.cols - 1, Math.max(0, this.map.zones.lounge.minCol));
    const spawnCoord: TileCoord = isWalkable(this.map, spawnCol, 4)
      ? {col: spawnCol, row: 4}
      : {col: Math.max(0, seatCoord.col - 3), row: 4};
    const spawnPos = tileToWorld(spawnCoord.col, spawnCoord.row);

    agent.displayRole = newRole;
    agent.x = spawnPos.x;
    agent.y = spawnPos.y;
    agent.tileCol = spawnCoord.col;
    agent.tileRow = spawnCoord.row;
    agent.path = findPath(this.map, spawnCoord, seatCoord);
    agent.moveSpeed = RESCUE_RUN_SPEED;
    agent.action = 'rescue_run';
    agent.scriptLock = 'rescue';
    agent.carryingPaper = false;
    agent.loungeSpotIndex = null;
    agent.bubble = {kind: 'rescue', text: t('office.bubble.rescue'), ttl: RESCUE_PULSE_SEC, maxTtl: RESCUE_PULSE_SEC};

    this.effects.push({
      id: this.nextId('fx-rescue'),
      kind: 'rescue_pulse',
      x: seatPos.x,
      y: seatPos.y,
      col: seatCoord.col,
      row: seatCoord.row,
      seatId: seat?.id,
      elapsed: 0,
      duration: RESCUE_PULSE_SEC,
      color: '#f97316',
    });

    this.alertTimer = Math.max(this.alertTimer, ALERT_HIGHLIGHT_SEC);

    this.animQueue.push({
      id: this.nextId('rescue'),
      kind: 'rescue',
      agentKey: agent.key,
      oldRole,
      newRole,
      seatId: agent.seatId,
      timer: RESCUE_PULSE_SEC,
    });
  }

  private recordSnapshot(tasks: readonly OfficeTaskInput[], isReset: boolean): void {
    const browserWaitKeys = this.computeBrowserWaitKeys(tasks);
    const nextSnap = new Map<string, TaskSnap>();
    for (const task of tasks) {
      const prev = this.prevSnapshot.get(task.key);
      const bucket = classifyStatus(task.status);
      let completedAt: number | null = null;
      if (!isReset && bucket === 'completed') {
        if (prev && classifyStatus(prev.status) !== 'completed') {
          completedAt = this.simTime;
        } else {
          completedAt = prev?.completedAt ?? null;
        }
      }
      const agent = this.agents.get(task.key);
      nextSnap.set(task.key, {
        key: task.key,
        runId: task.runId,
        taskId: task.taskId,
        status: task.status,
        role: resolveOfficeRole({role: task.role, readOnly: task.readOnly}),
        fallbackFrom: task.fallbackFrom,
        resourceLocks: [...task.resourceLocks],
        completedAt,
        seatId: agent?.seatId ?? null,
        waitingLock: browserWaitKeys.has(task.key),
      });
    }
    this.prevSnapshot = nextSnap;
  }

  tick(dtSec: number): void {
    const dt = Math.min(Math.max(dtSec, 0), MAX_DT);
    if (dt <= 0) return;

    this.simTime += dt;
    if (this.alertTimer > 0) {
      this.alertTimer = Math.max(0, this.alertTimer - dt);
    }
    this.tickIdleDecisions(dt);
    this.tickSocialDirector(dt);

    // 1. Advance agents movement, blink, bubble timers, and frame animations.
    for (const agent of this.agents.values()) {
      this.tickAgent(agent, dt);
    }

    // 2. Advance temporary departing rescue ghosts.
    this.tickGhosts(dt);

    // 3. Advance scripted events.
    this.tickScripts(dt);

    // 4. Advance pet patrol and heart bubble.
    for (const pet of this.pets) this.tickPet(pet, dt);

    // 5. Advance & prune visual effects.
    this.tickEffects(dt);

    // 6. Advance desk prop bubbles and synchronize seat occupancy snapshots.
    this.tickDeskPropBubbles(dt);
    this.syncSeatOccupancyState();
  }

  private tickAgent(agent: AgentEntity, dt: number): void {
    if (agent.socialCooldown > 0) {
      agent.socialCooldown = Math.max(0, agent.socialCooldown - dt);
    }

    // Movement along path.
    if (agent.path.length > 0 && agent.action !== 'dragged') {
      const reached = this.advanceAlongPath(agent, dt);
      if (reached && agent.scriptLock === 'none') {
        const bucket = classifyStatus(agent.status);
        if (bucket === 'running') {
          const seat = this.getSeatById(agent.seatId);
          if (seat) agent.facing = seat.facing;
          const working = deriveWorkingBehavior(agent.latestKind, agent.latestTitle);
          agent.action = working.action;
          if (!agent.bubble || agent.bubble.ttl === Infinity) {
            agent.bubble = working.bubble;
          }
        } else if (bucket === 'needs_input') {
          const seat = this.getSeatById(agent.seatId);
          if (seat) agent.facing = seat.facing;
          agent.action = 'needs_input';
          if (!agent.bubble || agent.bubble.ttl === Infinity) {
            agent.bubble = {
              kind: 'needs_input',
              text: t('office.bubble.needs_input'),
              ttl: Infinity,
              maxTtl: Infinity,
            };
          }
        } else if (bucket === 'queued' && agent.bubble?.kind === 'lock') {
          agent.action = 'wait_lock';
          agent.facing = 'left';
        } else if (agent.seatId) {
          const seat = this.getSeatById(agent.seatId);
          if (seat) agent.facing = seat.facing;
          agent.action = 'pretend_work';
          setAmbientActivity(agent, STANDBY_ACTIVITY_KEY);
        } else if (agent.loungeSpotIndex !== null) {
          const spot = this.map.loungeSpots[agent.loungeSpotIndex];
          agent.facing = spot?.facing ?? 'down';
          agent.action =
            bucket === 'completed' ||
            spot?.tag === 'sofa' ||
            spot?.tag === 'ps5' ||
            spot?.tag === 'coffee'
              ? 'rest'
              : 'read';
          if (spot?.seated && agent.action === 'rest') agent.frame = 7;
          if (spot) {
            setAmbientActivity(agent, activityKeyForTag(spot.tag));
            if (!agent.bubble) {
              agent.bubble = {kind: 'social', text: LOUNGE_BUBBLE[spot.tag], ttl: 2.2, maxTtl: 2.2};
            }
          }
        } else if (agent.ambientActivityKey === 'whiteboard') {
          agent.action = 'read';
          agent.facing = 'up';
        } else if (agent.ambientActivityKey === 'pet_cat') {
          agent.action = 'read';
          agent.facing = 'down';
        } else {
          const pose = getLoungeSeatingPoseAt(this.map, agent.tileCol, agent.tileRow);
          if (pose) {
            const isPs5Seat =
              pose.item.asset === 'SOFA_BACK' || pose.item.asset === 'ARMCHAIR_BACK';
            agent.facing = pose.facing ?? 'down';
            agent.action = pose.isSofa || bucket === 'completed' ? 'rest' : 'read';
            if (agent.action === 'rest') agent.frame = 7;
            if (!agent.bubble && pose.isSofa) {
              agent.bubble = {
                kind: 'social',
                text: isPs5Seat ? LOUNGE_BUBBLE.ps5 : LOUNGE_BUBBLE.sofa,
                ttl: 2.2,
                maxTtl: 2.2,
              };
            }
          } else {
            agent.action = bucket === 'completed' ? 'rest' : 'idle';
            agent.facing = 'down';
          }
        }
      }
    }

    // Bubble countdown.
    if (agent.bubble && Number.isFinite(agent.bubble.ttl)) {
      agent.bubble.ttl -= dt;
      if (agent.bubble.ttl <= 0) {
        if (classifyStatus(agent.status) === 'running' && agent.scriptLock === 'none') {
          const working = deriveWorkingBehavior(agent.latestKind, agent.latestTitle);
          agent.bubble = working.bubble;
        } else if (classifyStatus(agent.status) === 'needs_input') {
          agent.bubble = {
            kind: 'needs_input',
            text: t('office.bubble.needs_input'),
            ttl: Infinity,
            maxTtl: Infinity,
          };
        } else if (classifyStatus(agent.status) === 'failed') {
          agent.bubble = {kind: 'error', text: '!', ttl: Infinity, maxTtl: Infinity};
        } else {
          agent.bubble = null;
        }
      }
    }

    // Random blink timer.
    agent.blinkTimer -= dt;
    if (agent.isBlinking) {
      if (agent.blinkTimer <= 0) {
        agent.isBlinking = false;
        agent.blinkTimer = this.nextBlinkInterval();
      }
    } else if (agent.blinkTimer <= 0) {
      agent.isBlinking = true;
      agent.blinkTimer = BLINK_DURATION_SEC;
    }

    // Sprite frame selection.
    agent.animTime += dt;
    switch (agent.action) {
      case 'walk':
      case 'handoff_walk': {
        const idx = Math.floor(agent.animTime * 7) % WALK_FRAMES.length;
        agent.frame = WALK_FRAMES[idx];
        break;
      }
      case 'rescue_run': {
        const idx = Math.floor(agent.animTime * 11) % WALK_FRAMES.length;
        agent.frame = WALK_FRAMES[idx];
        break;
      }
      case 'dragged': {
        const idx = Math.floor(agent.animTime * 10) % WALK_FRAMES.length;
        agent.frame = WALK_FRAMES[idx];
        break;
      }
      case 'type': {
        agent.frame = Math.floor(agent.animTime * 5) % 2 === 0 ? 3 : 4;
        break;
      }
      case 'pretend_work': {
        const phase = Math.floor(agent.animTime * 0.6) % 12;
        if (phase === 4) agent.frame = 5;
        else if (phase === 5) agent.frame = 6;
        else if (phase === 10) agent.frame = 3;
        else if (phase === 11) agent.frame = 4;
        else agent.frame = 7;
        break;
      }
      case 'read':
      case 'handoff_give': {
        agent.frame = Math.floor(agent.animTime * 3.5) % 2 === 0 ? 5 : 6;
        break;
      }
      case 'social_chat': {
        agent.frame = Math.floor(agent.animTime * 3) % 2 === 0 ? 5 : 1;
        break;
      }
      case 'social_rps': {
        agent.frame = Math.floor(agent.animTime * 6) % 2 === 0 ? 6 : 3;
        break;
      }
      case 'rest':
      case 'wait_lock': {
        agent.frame = 7;
        break;
      }
      case 'needs_input': {
        agent.frame = agent.seatId !== null ? 7 : 1;
        break;
      }
      case 'error': {
        agent.frame = Math.floor(agent.animTime * 4) % 2 === 0 ? 1 : 3;
        break;
      }
      default: {
        const seatedAtLounge =
          isAgentStationaryForLoungeSeat(agent) &&
          getLoungeSeatingPoseAt(this.map, agent.tileCol, agent.tileRow) !== null;
        agent.frame = agent.seatId !== null || seatedAtLounge ? 7 : 1;
        break;
      }
    }
  }

  private advanceAlongPath(
    mover: {x: number; y: number; tileCol?: number; tileRow?: number; facing: Direction; path: TileCoord[]; moveSpeed: number},
    dt: number,
  ): boolean {
    let remaining = mover.moveSpeed * dt;
    while (mover.path.length > 0 && remaining > 0) {
      const next = mover.path[0];
      const target = tileToWorld(next.col, next.row);
      const dx = target.x - mover.x;
      const dy = target.y - mover.y;
      const dist = Math.hypot(dx, dy);
      if (dist <= remaining) {
        mover.x = target.x;
        mover.y = target.y;
        mover.facing = directionBetween(dx, dy, mover.facing);
        if (typeof mover.tileCol === 'number') mover.tileCol = next.col;
        if (typeof mover.tileRow === 'number') mover.tileRow = next.row;
        mover.path.shift();
        remaining -= dist;
      } else {
        const ratio = remaining / dist;
        mover.x += dx * ratio;
        mover.y += dy * ratio;
        mover.facing = directionBetween(dx, dy, mover.facing);
        const tile = worldToTile(mover.x, mover.y);
        if (typeof mover.tileCol === 'number') mover.tileCol = tile.col;
        if (typeof mover.tileRow === 'number') mover.tileRow = tile.row;
        remaining = 0;
      }
    }
    return mover.path.length === 0;
  }

  private tickGhosts(dt: number): void {
    const alive: GhostAgent[] = [];
    for (const ghost of this.ghosts) {
      ghost.ttl -= dt;
      ghost.animTime += dt;
      if (ghost.bubble && Number.isFinite(ghost.bubble.ttl)) {
        ghost.bubble.ttl -= dt;
        if (ghost.bubble.ttl <= 0) ghost.bubble = null;
      }
      const arrived = this.advanceAlongPath(ghost, dt);
      const idx = Math.floor(ghost.animTime * 7) % WALK_FRAMES.length;
      ghost.frame = arrived ? 1 : WALK_FRAMES[idx];
      if (!arrived && ghost.ttl > 0) {
        alive.push(ghost);
      }
    }
    this.ghosts = alive;
  }

  private tickScripts(dt: number): void {
    const remaining: ScriptedEvent[] = [];

    for (const ev of this.animQueue) {
      if (ev.kind === 'dag_handoff') {
        const agentA = this.agents.get(ev.fromKey);
        const agentB = this.agents.get(ev.toKey);
        if (!agentA) continue;

        if (ev.phase === 'walk_to_target') {
          ev.timer -= dt;
          const bStillWalking = Boolean(agentB && agentB.path.length > 0);
          const nearEnough =
            !agentB ||
            !bStillWalking ||
            Math.hypot(agentA.x - agentB.x, agentA.y - agentB.y) <= 28;
          if (ev.timer <= 0 || (agentA.path.length === 0 && (nearEnough || ev.timer <= 0.8))) {
            if (agentB) {
              this.startHandoffExchange(agentA, agentB);
            } else {
              agentA.action = 'handoff_give';
              agentA.bubble = {
                kind: 'handoff',
                text: t('office.bubble.handoff'),
                ttl: HANDOFF_EXCHANGE_SEC,
                maxTtl: HANDOFF_EXCHANGE_SEC,
              };
            }
            ev.phase = 'exchange';
            ev.timer = HANDOFF_EXCHANGE_SEC;
          } else if (agentA.path.length === 0 && agentB) {
            agentA.action = 'idle';
            agentA.facing = directionBetween(agentB.x - agentA.x, agentB.y - agentA.y, agentA.facing);
          }
          remaining.push(ev);
        } else if (ev.phase === 'exchange') {
          ev.timer -= dt;
          if (ev.timer <= 0) {
            // A drops paper and walks to lounge to rest.
            agentA.carryingPaper = false;
            agentA.scriptLock = 'none';
            const loungeSpot = this.ensureAgentLoungeSpot(agentA);
            agentA.path = findPath(
              this.map,
              {col: agentA.tileCol, row: agentA.tileRow},
              loungeSpot,
            );
            agentA.moveSpeed = WALK_SPEED;
            agentA.action = agentA.path.length > 0 ? 'walk' : 'rest';
            agentA.bubble = {kind: 'done', text: '✓', ttl: 1.6, maxTtl: 1.6};
            agentA.idleDecisionTimer = 10 + this.nextRand() * 10;

            // B settles down at seat and starts working.
            if (agentB && classifyStatus(agentB.status) === 'running') {
              const seatB = this.getSeatById(agentB.seatId ?? ev.targetSeatId);
              if (seatB && agentB.path.length === 0) {
                agentB.facing = seatB.facing;
                const working = deriveWorkingBehavior(agentB.latestKind, agentB.latestTitle);
                agentB.action = working.action;
                agentB.bubble = working.bubble;
              }
            }
            ev.phase = 'retreat';
          } else {
            remaining.push(ev);
          }
        }
        // 'retreat' finishes immediately once retreat path is assigned.
      } else if (ev.kind === 'entrance') {
        const agent = this.agents.get(ev.agentKey);
        if (!agent) continue;
        ev.timer -= dt;
        if (ev.mode === 'matrix') {
          const progress = Math.min(1, 1 - ev.timer / MATRIX_SPAWN_SEC);
          agent.opacity = 0.25 + 0.75 * progress;
          if (ev.timer <= 0) {
            agent.opacity = 1;
            agent.scriptLock = 'none';
          } else {
            remaining.push(ev);
          }
        } else {
          if (agent.path.length === 0 || ev.timer <= 0) {
            agent.scriptLock = 'none';
            const seat = this.getSeatById(agent.seatId ?? ev.seatId);
            if (seat) agent.facing = seat.facing;
            if (classifyStatus(agent.status) === 'running') {
              const working = deriveWorkingBehavior(agent.latestKind, agent.latestTitle);
              agent.action = working.action;
              agent.bubble = working.bubble;
            }
          } else {
            remaining.push(ev);
          }
        }
      } else if (ev.kind === 'rescue') {
        const agent = this.agents.get(ev.agentKey);
        if (!agent) continue;
        ev.timer -= dt;
        if (agent.path.length === 0) {
          agent.scriptLock = 'none';
          const seat = this.getSeatById(agent.seatId ?? ev.seatId);
          if (seat) agent.facing = seat.facing;
          if (classifyStatus(agent.status) === 'running') {
            const working = deriveWorkingBehavior(agent.latestKind, agent.latestTitle);
            agent.action = working.action;
            if (ev.timer <= 0) {
              agent.bubble = working.bubble;
            }
          }
        } else if (ev.timer > -3.0) {
          remaining.push(ev);
        } else {
          agent.scriptLock = 'none';
        }
      } else if (ev.kind === 'lock_swap') {
        const agent = this.agents.get(ev.agentKey);
        if (!agent) continue;
        ev.timer -= dt;
        if (agent.path.length === 0 || ev.timer <= 0) {
          agent.scriptLock = 'none';
          const seat = this.getSeatById(agent.seatId ?? ev.seatId);
          if (seat) agent.facing = seat.facing;
          if (classifyStatus(agent.status) === 'running') {
            const working = deriveWorkingBehavior(agent.latestKind, agent.latestTitle);
            agent.action = working.action;
            agent.bubble = working.bubble;
          }
        } else {
          remaining.push(ev);
        }
      } else if (ev.kind === 'social_pair') {
        const agentA = this.agents.get(ev.aKey);
        const agentB = this.agents.get(ev.bKey);
        if (!agentA || !agentB) {
          if (agentA) this.releaseSocialAgent(agentA, false);
          if (agentB) this.releaseSocialAgent(agentB, false);
          continue;
        }
        ev.timer -= dt;
        if (ev.timer <= 0) {
          this.releaseSocialAgent(agentA, false);
          this.releaseSocialAgent(agentB, false);
          continue;
        }
        if (ev.phase === 'approach') {
          if (agentA.path.length === 0 && agentB.path.length === 0) {
            ev.phase = 'interact';
            ev.step = 0;
            ev.stepTimer = 0;
            this.beginSocialInteract(ev, agentA, agentB);
          }
          remaining.push(ev);
        } else {
          ev.stepTimer -= dt;
          if (ev.stepTimer <= 0) {
            const cont = this.advanceSocialStep(ev, agentA, agentB);
            if (!cont) {
              this.releaseSocialAgent(agentA, false);
              this.releaseSocialAgent(agentB, false);
              continue;
            }
          }
          remaining.push(ev);
        }
      }
    }

    this.animQueue = remaining;
  }

  private tickPet(pet: PetEntity, dt: number): void {
    pet.animTime += dt;

    if (pet.bubble && Number.isFinite(pet.bubble.ttl)) {
      pet.bubble.ttl -= dt;
      if (pet.bubble.ttl <= 0) {
        pet.bubble = null;
      }
    }

    if (pet.state === 'walk') {
      const arrived = this.advanceAlongPath(
        {
          get x() {
            return pet.x;
          },
          set x(v: number) {
            pet.x = v;
          },
          get y() {
            return pet.y;
          },
          set y(v: number) {
            pet.y = v;
          },
          get tileCol() {
            return pet.tileCol;
          },
          set tileCol(v: number) {
            pet.tileCol = v;
          },
          get tileRow() {
            return pet.tileRow;
          },
          set tileRow(v: number) {
            pet.tileRow = v;
          },
          get facing() {
            return pet.facing;
          },
          set facing(v: Direction) {
            pet.facing = v;
          },
          path: pet.path,
          moveSpeed: PET_WALK_SPEED,
        },
        dt,
      );
      pet.frame = Math.floor(pet.animTime * 5) % 3;
      if (arrived) {
        pet.state = 'sit';
        pet.stateTimer = 2.4 + this.nextRand() * 3.0;
        if (pet.facing === 'left' || pet.facing === 'right') {
          pet.facing = 'down';
        }
      }
    } else {
      pet.stateTimer -= dt;
      pet.frame = 3 + (Math.floor(pet.animTime * 2.5) % 3);
      if (pet.stateTimer <= 0) {
        const target = this.pickPetPatrolTarget(pet);
        const path = findPath(this.map, {col: pet.tileCol, row: pet.tileRow}, target);
        if (path.length > 0) {
          pet.path = path;
          pet.state = 'walk';
        } else {
          pet.stateTimer = 2.0;
        }
      }
    }
  }

  private pickPetPatrolTarget(pet: PetEntity): TileCoord {
    const bounds = pet.id === 'claudio' ? this.map.claudioBounds : this.map.gitcatBounds;
    for (let attempt = 0; attempt < 8; attempt++) {
      const col = bounds.minCol + Math.floor(this.nextRand() * (bounds.maxCol - bounds.minCol + 1));
      const row = bounds.minRow + Math.floor(this.nextRand() * (bounds.maxRow - bounds.minRow + 1));
      if ((col !== pet.tileCol || row !== pet.tileRow) && isWalkable(this.map, col, row)) {
        return {col, row};
      }
    }
    return this.walkableInBounds(bounds) ?? {col: bounds.minCol, row: bounds.minRow};
  }

  private tickEffects(dt: number): void {
    const alive: VisualEffect[] = [];
    for (const fx of this.effects) {
      fx.elapsed += dt;
      if (fx.elapsed < fx.duration) {
        alive.push(fx);
      }
    }
    this.effects = alive;
  }

  private tickDeskPropBubbles(dt: number): void {
    for (const [itemId, bubble] of Array.from(this.deskPropBubbles.entries())) {
      bubble.ttl -= dt;
      if (bubble.ttl <= 0) {
        this.deskPropBubbles.delete(itemId);
      }
    }
  }

  private computeCurrentSeatOccupancy(): Set<string> {
    const occupied = new Set<string>();
    for (const agent of this.agents.values()) {
      if (
        agent.seatId !== null &&
        agent.action !== 'dragged' &&
        !MOVING_AGENT_ACTIONS.has(agent.action) &&
        agent.path.length === 0
      ) {
        occupied.add(agent.seatId);
      }
    }
    return occupied;
  }

  private clearManualLampForSeat(seatId: string): void {
    for (const item of this.map.furniture) {
      if (item.seatId === seatId && isDeskLampAsset(item.asset)) {
        this.deskLampManual.delete(item.id);
      }
    }
  }

  private syncSeatOccupancyState(): void {
    const occupiedNow = this.computeCurrentSeatOccupancy();
    const validSeatIds = new Set(this.map.seats.map((seat) => seat.id));

    for (const seatId of Array.from(this.seatOccupiedSnap.keys())) {
      if (!validSeatIds.has(seatId)) {
        this.seatOccupiedSnap.delete(seatId);
        this.seatVacantLidClosed.delete(seatId);
      }
    }

    for (const seat of this.map.seats) {
      const seatId = seat.id;
      const isOccupied = occupiedNow.has(seatId);
      const wasOccupied = this.seatOccupiedSnap.get(seatId);

      if (isOccupied) {
        this.seatVacantLidClosed.set(seatId, false);
      } else if (wasOccupied === undefined || wasOccupied === true) {
        this.seatVacantLidClosed.set(seatId, this.nextRand() < 0.5);
      }

      if (wasOccupied !== undefined && wasOccupied !== isOccupied) {
        this.clearManualLampForSeat(seatId);
      }

      this.seatOccupiedSnap.set(seatId, isOccupied);
    }
  }

  isSeatLaptopClosed(seatId: string): boolean {
    this.syncSeatOccupancyState();
    return this.seatVacantLidClosed.get(seatId) ?? false;
  }

  isDeskLampOn(itemId: string, seatOccupied: boolean, theme: OfficeTheme): boolean {
    const manual = this.deskLampManual.get(itemId);
    if (manual !== undefined) return manual;
    return theme === 'dark' ? seatOccupied : false;
  }

  getActiveDeskPropBubbles(): ReadonlyArray<DeskPropBubble> {
    const out: DeskPropBubble[] = [];
    for (const [itemId, bubble] of this.deskPropBubbles) {
      if (bubble.ttl <= 0) continue;
      const alpha =
        bubble.ttl < DESK_PROP_BUBBLE_FADE_SEC
          ? Math.max(0, Math.min(1, bubble.ttl / DESK_PROP_BUBBLE_FADE_SEC))
          : 1;
      out.push({itemId, text: bubble.text, alpha});
    }
    return out;
  }

  interactDeskProp(itemId: string, theme: OfficeTheme = 'light'): boolean {
    const item = this.map.furniture.find((entry) => entry.id === itemId);
    if (!item || !isInteractiveDeskProp(item)) return false;

    if (isDeskLampAsset(item.asset)) {
      this.syncSeatOccupancyState();
      const seatOccupied = item.seatId ? (this.seatOccupiedSnap.get(item.seatId) ?? false) : false;
      const currentlyOn = this.isDeskLampOn(item.id, seatOccupied, theme);
      this.deskLampManual.set(item.id, !currentlyOn);
      return true;
    }

    let text: string;
    switch (item.asset) {
      case 'DESK_DUCK':
        text = this.nextRand() < 0.5 ? 'Quack!' : '🐛?';
        break;
      case 'DESK_LUCKY_CAT':
        text = this.nextRand() < 0.5 ? '✨' : t('office.bubble.lucky_cat');
        break;
      case 'DESK_SUCCULENT':
      case 'DESK_CACTUS':
        text = '🌱';
        break;
      case 'DESK_BOOKS':
        text = '📚';
        break;
      case 'COFFEE':
        text = '☕';
        break;
      default:
        return false;
    }

    this.deskPropBubbles.set(item.id, {
      text,
      ttl: DESK_PROP_BUBBLE_DURATION_SEC,
      maxTtl: DESK_PROP_BUBBLE_DURATION_SEC,
    });
    return true;
  }

  pokePet(petId: PetKind = 'gitcat'): void {
    const pet = this.pets.find((item) => item.id === petId) ?? this.pets[0];
    pet.bubble = {
      kind: 'heart',
      text: '♥',
      ttl: PET_HEART_SEC,
      maxTtl: PET_HEART_SEC,
    };
    pet.state = 'sit';
    pet.path = [];
    pet.facing = 'down';
    pet.stateTimer = Math.max(pet.stateTimer, PET_HEART_SEC);
  }

  hitTest(worldX: number, worldY: number): HitTestResult {
    const detailed = this.hitTestDetailed(worldX, worldY);
    if (!detailed || detailed.kind === 'desk_prop') return null;
    if (detailed.kind === 'pet') return 'pet';
    return detailed.agent;
  }

  hitTestDetailed(worldX: number, worldY: number): DetailedHitTestResult {
    type Candidate = {y: number; hit: Exclude<DetailedHitTestResult, null>};
    const hits: Candidate[] = [];

    for (const agent of this.agents.values()) {
      const visualX = getAgentVisualX(agent, this.map);
      const visualY = getAgentVisualY(agent, this.map);
      if (
        worldX >= visualX - 10 &&
        worldX <= visualX + 10 &&
        worldY >= visualY - 28 &&
        worldY <= visualY + 4
      ) {
        hits.push({y: visualY, hit: {kind: 'agent', agent}});
      }
    }

    for (const pet of this.pets) {
      if (
        worldX >= pet.x - 12 &&
        worldX <= pet.x + 12 &&
        worldY >= pet.y - 20 &&
        worldY <= pet.y + 4
      ) {
        hits.push({y: pet.y, hit: {kind: 'pet', petId: pet.id}});
      }
    }

    if (hits.length > 0) {
      hits.sort((a, b) => b.y - a.y);
      return hits[0].hit;
    }

    const ts = this.map.tileSize;
    for (const item of this.map.furniture) {
      if (!isInteractiveDeskProp(item)) continue;
      const x0 = item.col * ts;
      const y0 = item.row * ts;
      const w = item.w * ts;
      const h = item.h * ts;
      if (worldX >= x0 && worldX <= x0 + w && worldY >= y0 && worldY <= y0 + h) {
        return {
          kind: 'desk_prop',
          itemId: item.id,
          asset: item.asset,
          seatId: item.seatId,
        };
      }
    }

    return null;
  }

  getSummary(): OfficeSummary {
    let busy = 0;
    let queued = 0;
    let idle = 0;
    let failed = 0;
    let needsInput = 0;
    for (const agent of this.agents.values()) {
      if (agent.source === 'external' && agent.externalSession?.activity_state === 'active') {
        busy += 1;
        continue;
      }
      const bucket = classifyStatus(agent.status);
      if (agent.key.startsWith('resident:') && bucket !== 'failed' && bucket !== 'needs_input') {
        idle += 1;
        continue;
      }
      if (bucket === 'running') {
        busy += 1;
      } else if (bucket === 'needs_input') {
        busy += 1;
        needsInput += 1;
      } else if (bucket === 'queued') {
        queued += 1;
      } else if (bucket === 'failed') {
        failed += 1;
      } else {
        idle += 1;
      }
    }
    return {
      busy,
      queued,
      idle,
      failed,
      needsInput,
      total: this.agents.size,
      hasAlert: this.alertTimer > 0 || needsInput > 0,
    };
  }

  syncExternalSessions(sessions: OfficeExternalSession[], opts?: SyncExternalOptions): void {
    this.externalSessions = sessions.slice();
    if (opts?.scope !== undefined) this.officeScope = opts.scope;
    if (opts?.origin !== undefined) this.officeOrigin = opts.origin;
    if (opts?.currentProjectPaths !== undefined) this.officePaths = opts.currentProjectPaths.slice();
    this.applyExternalClaims();
    this.syncSeatOccupancyState();
  }

  private captureExternalOpts(opts: SyncTasksOptions): void {
    if (opts.externalSessions !== undefined) this.externalSessions = opts.externalSessions.slice();
    if (opts.scope !== undefined) this.officeScope = opts.scope;
    if (opts.origin !== undefined) this.officeOrigin = opts.origin;
    if (opts.currentProjectPaths !== undefined) this.officePaths = opts.currentProjectPaths.slice();
  }

  private planRoles(tasks: readonly OfficeTaskInput[]): RolePlan {
    const grouped = new Map<OfficeRole, {task: OfficeTaskInput; index: number}[]>();
    tasks.forEach((task, index) => {
      const role = resolveOfficeRole(task);
      const list = grouped.get(role) ?? [];
      list.push({task, index});
      grouped.set(role, list);
    });
    const primary = new Map<OfficeRole, OfficeTaskInput>();
    const variantByKey = new Map<string, number>();
    const residentByKey = new Map<string, boolean>();
    const ordered: OfficeTaskInput[] = [];
    const clones: OfficeTaskInput[] = [];
    for (const [role, list] of grouped) {
      list.sort((a, b) => taskPriority(a.task.status) - taskPriority(b.task.status) || a.index - b.index);
      const [head, ...rest] = list;
      primary.set(role, head.task);
      variantByKey.set(head.task.key, 0);
      residentByKey.set(head.task.key, true);
      ordered.push(head.task);
      rest.forEach((item, index) => {
        variantByKey.set(item.task.key, index + 1);
        residentByKey.set(item.task.key, false);
        clones.push(item.task);
      });
    }
    ordered.push(...clones);
    return {primary, variantByKey, residentByKey, ordered};
  }

  private applySimulationIdentity(agent: AgentEntity, task: OfficeTaskInput, plan: RolePlan): void {
    agent.isResident = plan.residentByKey.get(task.key) ?? false;
    agent.variantIndex = plan.variantByKey.get(task.key) ?? 0;
    const bucket = classifyStatus(task.status);
    agent.source =
      bucket === 'running' || bucket === 'needs_input' || bucket === 'failed' ? 'dispatcher' : 'idle';
    agent.externalSession = null;
    if (bucket === 'running' || bucket === 'needs_input' || bucket === 'failed') {
      setAmbientActivity(agent, null);
    }
  }

  private rekeyAgent(oldKey: string, nextKey: string): void {
    if (oldKey === nextKey) return;
    const agent = this.agents.get(oldKey);
    if (!agent) return;
    this.agents.delete(oldKey);
    agent.key = nextKey;
    this.agents.set(nextKey, agent);
    if (this.dragState?.agentKey === oldKey) this.dragState.agentKey = nextKey;
    for (const other of this.agents.values()) {
      if (other.socialPartnerKey === oldKey) other.socialPartnerKey = nextKey;
    }
    for (const event of this.animQueue) {
      if (event.kind === 'dag_handoff') {
        if (event.fromKey === oldKey) event.fromKey = nextKey;
        if (event.toKey === oldKey) event.toKey = nextKey;
      } else if (event.kind === 'social_pair') {
        if (event.aKey === oldKey) event.aKey = nextKey;
        if (event.bKey === oldKey) event.bKey = nextKey;
      } else if (event.agentKey === oldKey) {
        event.agentKey = nextKey;
      }
    }
  }

  private rekeyResidents(plan: RolePlan, tasks: readonly OfficeTaskInput[]): void {
    const taskKeys = new Set(tasks.map((task) => task.key));
    for (const role of OFFICE_ROLES) {
      const primary = plan.primary.get(role);
      const bareKey = residentKey(role);
      if (primary) {
        if (this.agents.has(bareKey) && bareKey !== primary.key) {
          if (this.agents.has(primary.key)) this.agents.delete(bareKey);
          else this.rekeyAgent(bareKey, primary.key);
        }
        continue;
      }
      const bare = this.agents.get(bareKey);
      if (bare) {
        if (bare.status !== 'idle') this.demoteToIdleResident(bare, role);
        else {
          bare.isResident = true;
          bare.variantIndex = 0;
        }
        continue;
      }
      const leftover = Array.from(this.agents.values()).find(
        (agent) => agent.role === role && agent.isResident && !taskKeys.has(agent.key),
      );
      if (!leftover) continue;
      this.rekeyAgent(leftover.key, bareKey);
      this.demoteToIdleResident(this.agents.get(bareKey)!, role);
    }
  }

  private demoteToIdleResident(agent: AgentEntity, role: OfficeRole): void {
    agent.isResident = true;
    agent.variantIndex = 0;
    agent.role = role;
    if (agent.scriptLock !== 'rescue') agent.displayRole = role;
    agent.roleLabel = '';
    agent.status = 'idle';
    agent.source = 'idle';
    agent.externalSession = null;
    agent.taskId = '';
    agent.runId = '';
    agent.runName = '';
    agent.projectLabel = '';
    agent.worker = null;
    agent.model = null;
    agent.readOnly = false;
    agent.dependsOn = [];
    agent.resourceLocks = [];
    agent.fallbackFrom = null;
    agent.elapsedSeconds = null;
    agent.latestKind = null;
    agent.latestTitle = null;
    agent.isSelected = false;
    agent.isCurrentRun = false;
    agent.carryingPaper = false;
    if (agent.scriptLock !== 'none') return;
    const assigned = this.getSeatById(agent.assignedSeatId);
    if (!assigned || (assigned.rolePreference.length === 1 && assigned.rolePreference[0] !== role)) {
      agent.assignedSeatId = null;
    }
    this.placeAtAssignedSeatOrLounge(agent, 'idle');
    agent.idleDecisionTimer = agent.seatId !== null ? 20 + this.nextRand() * 40 : 10 + this.nextRand() * 10;
  }

  private ensureIdleResidents(): void {
    for (const role of OFFICE_ROLES) {
      const present = Array.from(this.agents.values()).some((agent) => agent.role === role && agent.isResident);
      if (present) continue;
      const agent = this.createIdleResident(role);
      this.agents.set(agent.key, agent);
    }
  }

  private createIdleResident(role: OfficeRole): AgentEntity {
    const agent = this.createAgentEntity(
      {
        key: residentKey(role),
        runId: '',
        runName: '',
        projectLabel: '',
        taskId: '',
        status: 'idle',
        worker: null,
        model: null,
        role,
        roleLabel: null,
        readOnly: false,
        dependsOn: [],
        resourceLocks: [],
        fallbackFrom: null,
        elapsedSeconds: null,
        latestKind: null,
        latestTitle: null,
        isSelected: false,
        isCurrentRun: false,
      },
      role,
    );
    agent.isResident = true;
    agent.variantIndex = 0;
    agent.source = 'idle';
    agent.status = 'idle';
    this.placeAtAssignedSeatOrLounge(agent, 'idle');
    agent.idleDecisionTimer = agent.seatId !== null ? 20 + this.nextRand() * 40 : 10 + this.nextRand() * 10;
    return agent;
  }

  private residentAgent(role: OfficeRole): AgentEntity | undefined {
    for (const agent of this.agents.values()) {
      if (agent.role === role && agent.isResident) return agent;
    }
    return undefined;
  }

  private isCurrentProject(session: OfficeExternalSession): boolean {
    const projectPath = session.project_path.trim();
    if (!projectPath) return false;
    return this.officePaths.some((project) => pathsMatch(project, projectPath));
  }

  private isPlannerOnly(session: OfficeExternalSession): boolean {
    return this.officeScope === 'run' && !session.project_path.trim() && clientMatchesOrigin(session.client, this.officeOrigin);
  }

  private visibleExternalSessions(): OfficeExternalSession[] {
    if (this.officeScope === 'global') return this.externalSessions.slice();
    return this.externalSessions.filter((session) => {
      if (!session.project_path.trim()) return clientMatchesOrigin(session.client, this.officeOrigin);
      return this.isCurrentProject(session);
    });
  }

  private sessionTier(session: OfficeExternalSession): [number, number, number] {
    return [
      session.activity_state === 'active' ? 0 : 1,
      this.isCurrentProject(session) ? 0 : 1,
      clientMatchesOrigin(session.client, this.officeOrigin) ? 0 : 1,
    ];
  }

  private compareSessionTier(a: OfficeExternalSession, b: OfficeExternalSession): number {
    const left = this.sessionTier(a);
    const right = this.sessionTier(b);
    for (let i = 0; i < left.length; i++) {
      if (left[i] !== right[i]) return left[i] - right[i];
    }
    return 0;
  }

  private compareSessions(a: OfficeExternalSession, b: OfficeExternalSession): number {
    const tierDiff = this.compareSessionTier(a, b);
    if (tierDiff !== 0) return tierDiff;
    return a.age_seconds - b.age_seconds;
  }

  private applyExternalClaims(): void {
    const sessions = this.visibleExternalSessions();
    const liveIds = new Set(sessions.map((session) => session.session_id));
    for (const id of Array.from(this.stickyExternalRole.keys())) {
      if (!liveIds.has(id)) this.stickyExternalRole.delete(id);
    }

    const busy = new Set<OfficeRole>();
    for (const agent of this.agents.values()) {
      if (!agent.isResident) continue;
      const bucket = classifyStatus(agent.status);
      if (bucket === 'running' || bucket === 'needs_input' || bucket === 'failed') busy.add(agent.role);
    }

    const assigned = new Map<OfficeRole, OfficeExternalSession>();
    const taken = new Set<string>();
    const free = (role: OfficeRole) => !busy.has(role) && !assigned.has(role);
    const ranked = [...sessions].sort((a, b) => this.compareSessions(a, b));

    if (free('planner') && ranked.length > 0) {
      const best = ranked[0];
      const stickyPlanner = ranked.find(
        (session) =>
          this.stickyExternalRole.get(session.session_id) === 'planner' &&
          this.compareSessionTier(session, best) === 0,
      );
      const chosen = stickyPlanner ?? best;
      assigned.set('planner', chosen);
      taken.add(chosen.session_id);
      this.stickyExternalRole.set(chosen.session_id, 'planner');
    }

    const remaining = sessions
      .filter((session) => !taken.has(session.session_id))
      .sort((a, b) => {
        if (a.activity_state !== b.activity_state) return a.activity_state === 'active' ? -1 : 1;
        return a.age_seconds - b.age_seconds;
      });

    for (const session of remaining) {
      if (taken.has(session.session_id) || this.isPlannerOnly(session)) continue;
      const sticky = this.stickyExternalRole.get(session.session_id);
      if (!sticky || !free(sticky)) continue;
      assigned.set(sticky, session);
      taken.add(session.session_id);
    }

    for (const session of remaining) {
      if (taken.has(session.session_id) || this.isPlannerOnly(session)) continue;
      const hinted = keywordRole(session);
      let role: OfficeRole | null = hinted && free(hinted) ? hinted : null;
      if (!role) {
        for (const candidate of FALLBACK_EXTERNAL_ROLES) {
          if (free(candidate)) {
            role = candidate;
            break;
          }
        }
      }
      if (!role) break;
      assigned.set(role, session);
      taken.add(session.session_id);
      this.stickyExternalRole.set(session.session_id, role);
    }

    for (const role of OFFICE_ROLES) {
      const agent = this.residentAgent(role);
      if (!agent) continue;
      if (busy.has(role)) {
        agent.externalSession = null;
        if (agent.source !== 'dispatcher') agent.source = 'dispatcher';
        continue;
      }
      const session = assigned.get(role);
      if (session) this.bindExternal(agent, session);
      else if (agent.source === 'external') this.clearExternal(agent);
    }
  }

  private bindExternal(agent: AgentEntity, session: OfficeExternalSession): void {
    const prevSource = agent.source;
    const prevSession = agent.externalSession;
    agent.source = 'external';
    agent.externalSession = session;
    agent.isResident = true;
    agent.variantIndex = 0;
    if (agent.scriptLock === 'social') {
      this.interruptSocialFor(agent.key);
    }
    if (agent.scriptLock !== 'none') return;
    if (session.activity_state === 'active') {
      const seat = this.seatForRole(agent.role);
      if (seat) {
        this.evictPretenderFromSeat(seat.id, agent.key);
        agent.assignedSeatId = seat.id;
      }
      agent.seatId = seat?.id ?? null;
      agent.loungeSpotIndex = null;
      setAmbientActivity(agent, null);
      agent.path = [];
      if (seat) {
        this.placeOnTile(agent, seat.chairCoord);
        agent.facing = seat.facing;
      }
      const working = deriveWorkingBehavior(session.latest_kind, session.latest_title);
      agent.action = working.action;
      agent.bubble = working.bubble;
      return;
    }
    const sameRecent =
      prevSource === 'external' &&
      prevSession?.session_id === session.session_id &&
      prevSession.activity_state === 'recent';
    if (sameRecent && (agent.seatId !== null || agent.loungeSpotIndex !== null || agent.path.length > 0)) {
      return;
    }
    this.placeAtAssignedSeatOrLounge(agent, 'idle');
    agent.idleDecisionTimer = agent.seatId !== null ? 20 + this.nextRand() * 40 : 10 + this.nextRand() * 10;
  }

  private clearExternal(agent: AgentEntity): void {
    agent.externalSession = null;
    agent.source = 'idle';
    if (agent.scriptLock !== 'none') return;
    const bucket = classifyStatus(agent.status);
    if (bucket === 'running' || bucket === 'needs_input' || bucket === 'failed') {
      agent.source = 'dispatcher';
      return;
    }
    if (bucket === 'queued' && (agent.action === 'wait_lock' || agent.bubble?.kind === 'lock')) {
      return;
    }
    this.placeAtAssignedSeatOrLounge(agent, bucket === 'completed' ? 'rest' : 'idle');
    agent.idleDecisionTimer = agent.seatId !== null ? 20 + this.nextRand() * 40 : 10 + this.nextRand() * 10;
  }

  private seatForRole(role: OfficeRole): SeatSlot | null {
    return (
      this.map.seats.find((seat) => seat.rolePreference.length === 1 && seat.rolePreference[0] === role) ??
      assignSeat(this.map, role, this.occupiedSeatIds())
    );
  }

  private isAgentFreeForAmbient(agent: AgentEntity): boolean {
    if (this.dragState?.agentKey === agent.key) return false;
    if (agent.scriptLock !== 'none' || agent.path.length > 0) return false;
    if (
      agent.action === 'wait_lock' ||
      agent.action === 'needs_input' ||
      agent.action === 'walk' ||
      agent.action === 'handoff_walk' ||
      agent.action === 'rescue_run' ||
      agent.action === 'dragged'
    ) {
      return false;
    }
    if (agent.source === 'external' && agent.externalSession?.activity_state === 'active') return false;
    const bucket = classifyStatus(agent.status);
    return bucket !== 'running' && bucket !== 'needs_input' && bucket !== 'failed';
  }

  private isIdleStatusAgent(agent: AgentEntity): boolean {
    if (agent.source === 'external' && agent.externalSession?.activity_state === 'active') return false;
    const bucket = classifyStatus(agent.status);
    if (bucket === 'running' || bucket === 'needs_input' || bucket === 'failed') return false;
    if (agent.action === 'wait_lock' || agent.bubble?.kind === 'lock') return false;
    return true;
  }

  private isIdleAgentAtDesk(agent: AgentEntity): boolean {
    if (!agent.seatId || agent.path.length > 0) return false;
    const seat = this.getSeatById(agent.seatId);
    if (!seat) return false;
    return agent.tileCol === seat.chairCoord.col && agent.tileRow === seat.chairCoord.row;
  }

  private countIdleAwayAgents(): number {
    let away = 0;
    for (const agent of this.agents.values()) {
      if (!this.isIdleStatusAgent(agent)) continue;
      if (
        agent.scriptLock === 'handoff' ||
        agent.scriptLock === 'rescue' ||
        agent.scriptLock === 'entrance' ||
        agent.scriptLock === 'lock_swap'
      ) {
        continue;
      }
      if (!this.isIdleAgentAtDesk(agent)) {
        away += 1;
      }
    }
    return away;
  }

  /**
   * Warm-start idle/historical scenes: seat all idle staff at their dedicated desks by default,
   * placing at most 1 person in the lounge, with staggered decision timers.
   */
  private warmStartIdleScene(): void {
    this.socialDirectorTimer = 25 + this.nextRand() * 20;
    const free = Array.from(this.agents.values()).filter((agent) => this.isAgentFreeForAmbient(agent));
    if (free.length === 0) return;

    // 1. Seat every free agent at their dedicated desk when available; overflow falls back to lounge.
    for (const agent of free) {
      const seat = this.ensureAssignedSeat(agent);
      if (seat && !this.occupiedSeatIds(agent.key).has(seat.id)) {
        this.seatAgentAtDesk(agent, seat);
      } else {
        const allocated = this.allocateLoungeSpot(agent.key);
        agent.seatId = null;
        agent.loungeSpotIndex = allocated.index;
        agent.path = [];
        this.placeOnTile(agent, allocated.coord);
        agent.facing = allocated.spot.facing ?? 'down';
        agent.action =
          allocated.spot.tag === 'sofa' ||
          allocated.spot.tag === 'ps5' ||
          allocated.spot.tag === 'coffee'
            ? 'rest'
            : 'read';
        if (allocated.spot.seated && agent.action === 'rest') agent.frame = 7;
        setAmbientActivity(agent, activityKeyForTag(allocated.spot.tag));
        agent.bubble = null;
      }
    }

    // 2. Place at most 1 free agent at a lounge spot if nobody overflowed there yet.
    const seated = free.filter((agent) => agent.seatId !== null);
    const alreadyInLounge = free.length - seated.length;
    if (alreadyInLounge === 0 && seated.length >= 2) {
      const loungePick = seated[Math.floor(this.nextRand() * seated.length)];
      loungePick.seatId = null;
      const allocated = this.allocateLoungeSpot(loungePick.key);
      loungePick.loungeSpotIndex = allocated.index;
      loungePick.path = [];
      this.placeOnTile(loungePick, allocated.coord);
      loungePick.facing = allocated.spot.facing ?? 'down';
      loungePick.action =
        allocated.spot.tag === 'sofa' ||
        allocated.spot.tag === 'ps5' ||
        allocated.spot.tag === 'coffee'
          ? 'rest'
          : 'read';
      if (allocated.spot.seated && loungePick.action === 'rest') loungePick.frame = 7;
      setAmbientActivity(loungePick, activityKeyForTag(allocated.spot.tag));
      loungePick.bubble = null;
    }

    // 3. Stagger idle decision timers: 20..60s at desk, 10..20s in lounge.
    for (const agent of free) {
      agent.idleDecisionTimer =
        agent.seatId !== null ? 20 + this.nextRand() * 40 : 10 + this.nextRand() * 10;
    }
  }

  /** Per-agent autonomous scheduler: desk-first standby with bounded brief lounge breaks. */
  private tickIdleDecisions(dt: number): void {
    for (const agent of this.agents.values()) {
      if (!this.isAgentFreeForAmbient(agent)) continue;
      agent.idleDecisionTimer -= dt;
      if (agent.idleDecisionTimer > 0) continue;
      this.performIdleDecision(agent);
    }
  }

  private performIdleDecision(agent: AgentEntity): void {
    const atDesk = this.isIdleAgentAtDesk(agent);

    if (!atDesk) {
      const roll = this.nextRand();
      // >= 80%: return to dedicated workstation and stand by.
      if (roll < 0.8) {
        const seat = this.ensureAssignedSeat(agent);
        if (seat && !this.occupiedSeatIds(agent.key).has(seat.id)) {
          const path = findPath(this.map, {col: agent.tileCol, row: agent.tileRow}, seat.chairCoord);
          agent.seatId = seat.id;
          agent.loungeSpotIndex = null;
          setAmbientActivity(agent, STANDBY_ACTIVITY_KEY);
          agent.idleDecisionTimer = 30 + this.nextRand() * 30;
          if (path.length > 0) {
            agent.path = path;
            agent.moveSpeed = WALK_SPEED;
            agent.action = 'walk';
          } else {
            this.placeOnTile(agent, seat.chairCoord);
            agent.facing = seat.facing;
            agent.action = 'pretend_work';
          }
          return;
        }
      }

      // <= 20% (or seat unavailable): hop to a nearby lounge/pet spot briefly (10..18s).
      agent.idleDecisionTimer = 10 + this.nextRand() * 8;
      const dest = this.pickAmbientDestination(agent);
      if (!dest) return;
      const path = findPath(this.map, {col: agent.tileCol, row: agent.tileRow}, dest.coord);
      if (path.length === 0) return;
      agent.seatId = null;
      agent.loungeSpotIndex = dest.spotIndex;
      agent.path = path;
      agent.moveSpeed = WALK_SPEED;
      agent.action = 'walk';
      setAmbientActivity(agent, dest.activityKey);
      return;
    }

    // Already seated at desk: reset long desk dwell timer (30..60s).
    agent.idleDecisionTimer = 30 + this.nextRand() * 30;
    if (this.countIdleAwayAgents() >= MAX_IDLE_AWAY) {
      agent.action = 'pretend_work';
      setAmbientActivity(agent, STANDBY_ACTIVITY_KEY);
      return;
    }

    // ~30% chance to step away briefly to lounge / whiteboard / pet (rest 10..20s on arrival).
    if (this.nextRand() < 0.3) {
      if (this.nextRand() < 0.2) {
        const wbCoord = this.findWhiteboardSpot();
        if (wbCoord && (wbCoord.col !== agent.tileCol || wbCoord.row !== agent.tileRow)) {
          const path = findPath(this.map, {col: agent.tileCol, row: agent.tileRow}, wbCoord);
          if (path.length > 0) {
            agent.seatId = null;
            agent.loungeSpotIndex = null;
            agent.path = path;
            agent.moveSpeed = WALK_SPEED;
            agent.action = 'walk';
            setAmbientActivity(agent, 'whiteboard');
            agent.idleDecisionTimer = 10 + this.nextRand() * 10;
            return;
          }
        }
      }

      const dest = this.pickAmbientDestination(agent);
      if (dest) {
        const path = findPath(this.map, {col: agent.tileCol, row: agent.tileRow}, dest.coord);
        if (path.length > 0) {
          agent.seatId = null;
          agent.loungeSpotIndex = dest.spotIndex;
          agent.path = path;
          agent.moveSpeed = WALK_SPEED;
          agent.action = 'walk';
          setAmbientActivity(agent, dest.activityKey);
          agent.idleDecisionTimer = 10 + this.nextRand() * 10;
          return;
        }
      }
    }

    agent.action = 'pretend_work';
    setAmbientActivity(agent, STANDBY_ACTIVITY_KEY);
  }

  private findWhiteboardSpotFor(wb: FurniturePlacement): TileCoord | null {
    for (let row = wb.row + wb.h; row < this.map.rows; row++) {
      for (let col = wb.col; col < wb.col + wb.w; col++) {
        if (isWalkable(this.map, col, row)) {
          return {col, row};
        }
      }
    }
    return null;
  }

  private findWhiteboardSpot(near?: TileCoord): TileCoord | null {
    const spots: TileCoord[] = [];
    for (const item of this.map.furniture) {
      if (item.asset !== 'WHITEBOARD') continue;
      const spot = this.findWhiteboardSpotFor(item);
      if (spot) spots.push(spot);
    }
    if (spots.length === 0) return null;
    if (near) {
      let best = spots[0];
      let bestDist = Math.abs(best.col - near.col) + Math.abs(best.row - near.row);
      for (let i = 1; i < spots.length; i++) {
        const d = Math.abs(spots[i].col - near.col) + Math.abs(spots[i].row - near.row);
        if (d < bestDist) {
          bestDist = d;
          best = spots[i];
        }
      }
      return best;
    }
    return spots[Math.floor(this.nextRand() * spots.length)];
  }

  private hasDependencyLink(a: AgentEntity, b: AgentEntity): boolean {
    if (!a.taskId || !b.taskId) return false;
    return (
      a.dependsOn.includes(b.taskId) ||
      a.dependsOn.includes(b.key) ||
      b.dependsOn.includes(a.taskId) ||
      b.dependsOn.includes(a.key)
    );
  }

  private pickSocialPair(candidates: readonly AgentEntity[]): [AgentEntity, AgentEntity, boolean] | null {
    if (candidates.length < 2) return null;
    // Prefer pairs with a historical dependsOn relationship for review chat.
    for (let i = 0; i < candidates.length; i++) {
      for (let j = i + 1; j < candidates.length; j++) {
        if (this.hasDependencyLink(candidates[i], candidates[j])) {
          return [candidates[i], candidates[j], true];
        }
      }
    }
    // Otherwise pick the closest pair.
    let best: [AgentEntity, AgentEntity] | null = null;
    let bestDist = Infinity;
    for (let i = 0; i < candidates.length; i++) {
      for (let j = i + 1; j < candidates.length; j++) {
        const d = Math.hypot(candidates[i].x - candidates[j].x, candidates[i].y - candidates[j].y);
        if (d < bestDist) {
          bestDist = d;
          best = [candidates[i], candidates[j]];
        }
      }
    }
    return best ? [best[0], best[1], false] : null;
  }

  private pickDesksideChatPair(
    awayCandidates: readonly AgentEntity[],
    seatedCandidates: readonly AgentEntity[],
  ): [AgentEntity, AgentEntity, boolean] | null {
    if (seatedCandidates.length === 0) return null;
    if (awayCandidates.length > 0) {
      for (const a of awayCandidates) {
        for (const b of seatedCandidates) {
          if (this.hasDependencyLink(a, b)) return [a, b, true];
        }
      }
      let best: [AgentEntity, AgentEntity] | null = null;
      let bestDist = Infinity;
      for (const a of awayCandidates) {
        for (const b of seatedCandidates) {
          const d = Math.hypot(a.x - b.x, a.y - b.y);
          if (d < bestDist) {
            bestDist = d;
            best = [a, b];
          }
        }
      }
      return best ? [best[0], best[1], false] : null;
    }
    if (seatedCandidates.length < 2 || this.countIdleAwayAgents() >= MAX_IDLE_AWAY) {
      return null;
    }
    return this.pickSocialPair(seatedCandidates);
  }

  /** Social Director: low-frequency interactions that never yank two seated coworkers out to the lounge. */
  private tickSocialDirector(dt: number): void {
    this.socialDirectorTimer -= dt;
    if (this.socialDirectorTimer > 0) return;
    this.socialDirectorTimer = 25 + this.nextRand() * 20;

    const activeSocials = this.animQueue.filter((ev) => ev.kind === 'social_pair').length;
    if (activeSocials >= 1) return;

    const candidates = Array.from(this.agents.values()).filter(
      (agent) =>
        this.isAgentFreeForAmbient(agent) &&
        agent.socialPartnerKey === null &&
        agent.socialCooldown <= 0,
    );
    if (candidates.length < 2) return;

    const awayCandidates = candidates.filter((agent) => !this.isIdleAgentAtDesk(agent));
    const seatedCandidates = candidates.filter((agent) => this.isIdleAgentAtDesk(agent));

    if (awayCandidates.length >= 2) {
      const pair = this.pickSocialPair(awayCandidates);
      if (!pair) return;
      const [a, b, isReview] = pair;
      const roll = this.nextRand();
      const kind: SocialKind = isReview
        ? 'chat'
        : roll < 0.5
          ? 'chat'
          : roll < 0.8
            ? 'coffee_toast'
            : 'rps';
      this.launchSocialPair(a, b, kind, false, isReview, false);
      return;
    }

    // Low probability deskside chat: visitor walks over while seated colleague B keeps their seatId.
    if (this.nextRand() >= 0.45) return;
    const deskPair = this.pickDesksideChatPair(awayCandidates, seatedCandidates);
    if (!deskPair) return;
    const [a, b, isReview] = deskPair;
    const meetCoord = this.findAdjacentMeetCoord({col: b.tileCol, row: b.tileRow});
    if (meetCoord.col === b.tileCol && meetCoord.row === b.tileRow) return;
    this.launchSocialPair(a, b, 'chat', false, isReview, true);
  }

  private findSocialAnchorPair(socialKind: SocialKind): [TileCoord, TileCoord] | null {
    let anchor: TileCoord | null = null;
    if (socialKind === 'whiteboard') {
      anchor = this.findWhiteboardSpot();
    } else if (socialKind === 'coffee_toast') {
      const coffee = this.map.loungeSpots.find((s) => s.tag === 'coffee');
      if (coffee) anchor = {col: coffee.col, row: coffee.row};
    }
    if (!anchor) return null;
    const adj = this.findAdjacentMeetCoord(anchor);
    if (adj.col === anchor.col && adj.row === anchor.row) return null;
    return [anchor, adj];
  }

  private launchSocialPair(
    agentA: AgentEntity,
    agentB: AgentEntity,
    socialKind: SocialKind,
    immediate: boolean,
    isReviewChat = false,
    keepBSeated = false,
  ): void {
    let effectiveKind: SocialKind = keepBSeated && !immediate ? 'chat' : socialKind;
    const anchorPair = !immediate && !keepBSeated ? this.findSocialAnchorPair(effectiveKind) : null;
    if (!immediate && (effectiveKind === 'whiteboard' || effectiveKind === 'coffee_toast') && !anchorPair) {
      effectiveKind = 'chat';
    }
    const meetCoord = this.findAdjacentMeetCoord({col: agentB.tileCol, row: agentB.tileRow});
    agentA.seatId = null;
    agentA.loungeSpotIndex = null;
    agentA.scriptLock = 'social';
    agentA.socialPartnerKey = agentB.key;

    if (!keepBSeated) {
      agentB.seatId = null;
    }
    agentB.scriptLock = 'social';
    agentB.socialPartnerKey = agentA.key;
    agentB.path = [];

    const ev: Extract<ScriptedEvent, {kind: 'social_pair'}> = {
      id: this.nextId('social'),
      kind: 'social_pair',
      socialKind: effectiveKind,
      aKey: agentA.key,
      bKey: agentB.key,
      phase: immediate ? 'interact' : 'approach',
      timer: 9.0,
      step: 0,
      stepTimer: 0,
      isReviewChat,
      keepBSeated,
    };

    if (immediate) {
      this.beginSocialInteract(ev, agentA, agentB);
    } else if (anchorPair) {
      const [spotA, spotB] = anchorPair;
      const pathA = findPath(this.map, {col: agentA.tileCol, row: agentA.tileRow}, spotA);
      const pathB = findPath(this.map, {col: agentB.tileCol, row: agentB.tileRow}, spotB);
      const aAt = agentA.tileCol === spotA.col && agentA.tileRow === spotA.row;
      const bAt = agentB.tileCol === spotB.col && agentB.tileRow === spotB.row;
      if ((aAt || pathA.length > 0) && (bAt || pathB.length > 0)) {
        agentB.loungeSpotIndex = null;
        if (pathA.length > 0) {
          agentA.path = pathA;
          agentA.moveSpeed = WALK_SPEED;
          agentA.action = 'walk';
        }
        if (pathB.length > 0) {
          agentB.path = pathB;
          agentB.moveSpeed = WALK_SPEED;
          agentB.action = 'walk';
        }
        const actKey: AmbientActivityKey =
          effectiveKind === 'whiteboard' ? 'goto_whiteboard' : 'goto_coffee_toast';
        setAmbientActivity(agentA, actKey);
        setAmbientActivity(agentB, actKey);
        if (agentA.path.length === 0 && agentB.path.length === 0) {
          ev.phase = 'interact';
          this.beginSocialInteract(ev, agentA, agentB);
        }
      } else {
        ev.socialKind = 'chat';
        const path = findPath(this.map, {col: agentA.tileCol, row: agentA.tileRow}, meetCoord);
        if (path.length === 0) {
          ev.phase = 'interact';
          this.beginSocialInteract(ev, agentA, agentB);
        } else {
          agentA.path = path;
          agentA.moveSpeed = WALK_SPEED;
          agentA.action = 'walk';
          setAmbientActivity(agentA, 'goto_chat', {
            targetRole: agentB.role,
            targetLabel: agentB.roleLabel,
          });
          agentB.facing = directionBetween(agentA.x - agentB.x, agentA.y - agentB.y, agentB.facing);
          agentB.action = 'idle';
        }
      }
    } else {
      const path = findPath(this.map, {col: agentA.tileCol, row: agentA.tileRow}, meetCoord);
      if (path.length === 0) {
        ev.phase = 'interact';
        this.beginSocialInteract(ev, agentA, agentB);
      } else {
        agentA.path = path;
        agentA.moveSpeed = WALK_SPEED;
        agentA.action = 'walk';
        setAmbientActivity(agentA, 'goto_chat', {
          targetRole: agentB.role,
          targetLabel: agentB.roleLabel,
        });
        if (!keepBSeated) {
          agentB.facing = directionBetween(agentA.x - agentB.x, agentA.y - agentB.y, agentB.facing);
          agentB.action = 'idle';
        }
      }
    }
    this.animQueue.push(ev);
  }

  private beginSocialInteract(
    ev: Extract<ScriptedEvent, {kind: 'social_pair'}>,
    agentA: AgentEntity,
    agentB: AgentEntity,
  ): void {
    agentA.path = [];
    agentB.path = [];
    agentA.facing = directionBetween(agentB.x - agentA.x, agentB.y - agentA.y, 'right');
    agentB.facing = directionBetween(agentA.x - agentB.x, agentA.y - agentB.y, 'left');
    if (ev.socialKind === 'rps') {
      agentA.action = 'social_rps';
      agentB.action = 'social_rps';
      setAmbientActivity(agentA, 'social_rps');
      setAmbientActivity(agentB, 'social_rps');
      agentA.bubble = {kind: 'rps', text: t('office.bubble.rps_start'), ttl: 1.5, maxTtl: 1.5};
      agentB.bubble = {kind: 'rps', text: t('office.bubble.rps_reply'), ttl: 1.5, maxTtl: 1.5};
      ev.rpsA = RPS_CHOICES[Math.floor(this.nextRand() * RPS_CHOICES.length)];
      ev.rpsB = RPS_CHOICES[Math.floor(this.nextRand() * RPS_CHOICES.length)];
      ev.step = 1;
      ev.stepTimer = 1.5;
      return;
    }
    agentA.action = 'social_chat';
    agentB.action = 'social_chat';
    if (ev.socialKind === 'coffee_toast') {
      setAmbientActivity(agentA, 'social_coffee_toast');
      setAmbientActivity(agentB, 'social_coffee_toast');
      agentA.bubble = {kind: 'social', text: t('office.bubble.coffee_toast'), ttl: 2.0, maxTtl: 2.0};
      agentB.bubble = {kind: 'social', text: t('office.bubble.coffee_fuel'), ttl: 2.0, maxTtl: 2.0};
      ev.step = 2;
      ev.stepTimer = 2.2;
      return;
    }
    if (ev.socialKind === 'whiteboard') {
      setAmbientActivity(agentA, 'social_whiteboard');
      setAmbientActivity(agentB, 'social_whiteboard');
      agentA.bubble = {kind: 'social', text: t('office.bubble.whiteboard_look'), ttl: 2.0, maxTtl: 2.0};
      agentB.bubble = null;
      ev.step = 1;
      ev.stepTimer = 1.8;
      return;
    }
    const lineKeys = ev.isReviewChat ? REVIEW_CHAT_LINE_KEYS : CHAT_LINE_KEYS;
    const pairLine = lineKeys[Math.floor(this.nextRand() * lineKeys.length)];
    const actKey: AmbientActivityKey = ev.isReviewChat ? 'social_review' : 'social_chat';
    setAmbientActivity(agentA, actKey);
    setAmbientActivity(agentB, actKey);
    agentA.bubble = {kind: 'social', text: t(pairLine[0]), ttl: 2.0, maxTtl: 2.0};
    agentB.bubble = null;
    ev.chatReply = pairLine[1];
    ev.step = 1;
    ev.stepTimer = 1.8;
  }

  private advanceSocialStep(
    ev: Extract<ScriptedEvent, {kind: 'social_pair'}>,
    agentA: AgentEntity,
    agentB: AgentEntity,
  ): boolean {
    if (ev.socialKind === 'rps') {
      if (ev.step === 1) {
        const a = ev.rpsA ?? '✊';
        const b = ev.rpsB ?? '✌️';
        agentA.bubble = {kind: 'rps', text: a, ttl: 1.6, maxTtl: 1.6};
        agentB.bubble = {kind: 'rps', text: b, ttl: 1.6, maxTtl: 1.6};
        ev.step = 2;
        ev.stepTimer = 1.6;
        return true;
      }
      if (ev.step === 2) {
        const a = ev.rpsA ?? '✊';
        const b = ev.rpsB ?? '✌️';
        if (a === b) {
          agentA.bubble = {kind: 'rps', text: t('office.bubble.rps_draw_a'), ttl: 1.6, maxTtl: 1.6};
          agentB.bubble = {kind: 'rps', text: t('office.bubble.rps_draw_b'), ttl: 1.6, maxTtl: 1.6};
        } else {
          const aWins =
            (a === '✊' && b === '✌️') || (a === '✌️' && b === '🖐️') || (a === '🖐️' && b === '✊');
          agentA.bubble = {
            kind: 'rps',
            text: aWins ? t('office.bubble.rps_win') : t('office.bubble.rps_lose'),
            ttl: 1.6,
            maxTtl: 1.6,
          };
          agentB.bubble = {
            kind: 'rps',
            text: aWins ? t('office.bubble.rps_lose') : t('office.bubble.rps_win'),
            ttl: 1.6,
            maxTtl: 1.6,
          };
        }
        ev.step = 3;
        ev.stepTimer = 1.6;
        return true;
      }
      return false;
    }
    if (ev.socialKind === 'whiteboard' && ev.step === 1) {
      agentA.bubble = null;
      agentB.bubble = {kind: 'social', text: t('office.bubble.whiteboard_got_it'), ttl: 2.0, maxTtl: 2.0};
      ev.step = 2;
      ev.stepTimer = 2.0;
      return true;
    }
    if (ev.socialKind === 'chat' && ev.step === 1) {
      const lineKeys = ev.isReviewChat ? REVIEW_CHAT_LINE_KEYS : CHAT_LINE_KEYS;
      const replyKey = ev.chatReply ?? lineKeys[0][1];
      agentA.bubble = null;
      agentB.bubble = {kind: 'social', text: t(replyKey), ttl: 2.0, maxTtl: 2.0};
      ev.step = 2;
      ev.stepTimer = 2.0;
      return true;
    }
    return false;
  }

  private releaseSocialAgent(agent: AgentEntity, wavedGoodbye: boolean): void {
    if (agent.scriptLock === 'social') agent.scriptLock = 'none';
    agent.socialPartnerKey = null;
    agent.socialCooldown = 25 + this.nextRand() * 15;
    const seatedSeat = agent.seatId ? this.getSeatById(agent.seatId) : null;
    if (seatedSeat) {
      agent.facing = seatedSeat.facing;
      if (agent.action === 'social_chat' || agent.action === 'social_rps' || agent.action === 'idle') {
        agent.action = 'pretend_work';
        setAmbientActivity(agent, STANDBY_ACTIVITY_KEY);
      }
      agent.idleDecisionTimer = 30 + this.nextRand() * 30;
    } else {
      if (agent.action === 'social_chat' || agent.action === 'social_rps') {
        agent.action = 'idle';
      }
      agent.idleDecisionTimer = 4.0 + this.nextRand() * 6.0;
    }
    if (wavedGoodbye) {
      agent.bubble = {kind: 'social', text: '👋', ttl: 1.2, maxTtl: 1.2};
    }
  }

  private interruptSocialFor(agentKey: string): void {
    const nextQueue: ScriptedEvent[] = [];
    for (const ev of this.animQueue) {
      if (ev.kind === 'social_pair' && (ev.aKey === agentKey || ev.bKey === agentKey)) {
        const otherKey = ev.aKey === agentKey ? ev.bKey : ev.aKey;
        const self = this.agents.get(agentKey);
        const other = this.agents.get(otherKey);
        if (self) this.releaseSocialAgent(self, false);
        if (other) this.releaseSocialAgent(other, true);
        continue;
      }
      nextQueue.push(ev);
    }
    this.animQueue = nextQueue;
  }

  /** Resolve the semantic zone/entity under world coordinates during drag-and-drop. */
  resolveDropTarget(worldX: number, worldY: number, excludeAgentKey?: string): DragDropTarget {
    const ts = this.map.tileSize;

    // 1. Nearby idle/free colleague -> trigger social pair
    let bestAgent: AgentEntity | null = null;
    let bestAgentDist = 20;
    for (const other of this.agents.values()) {
      if (other.key === excludeAgentKey) continue;
      if (!this.isAgentFreeForAmbient(other)) continue;
      const d = Math.hypot(worldX - other.x, worldY - (other.y - 8));
      if (d <= bestAgentDist) {
        bestAgentDist = d;
        bestAgent = other;
      }
    }
    if (bestAgent) {
      return {
        kind: 'agent',
        agentKey: bestAgent.key,
        coord: {col: bestAgent.tileCol, row: bestAgent.tileRow},
        label: t('office.drop.agent', {target: resolveBuiltinRoleLabel(bestAgent.role, bestAgent.roleLabel)}),
        highlight: {
          x: bestAgent.tileCol * ts - 4,
          y: bestAgent.tileRow * ts - 8,
          w: ts + 8,
          h: ts + 12,
        },
      };
    }

    // 2. Nearby pet -> pet interaction
    for (const pet of this.pets) {
      const d = Math.hypot(worldX - pet.x, worldY - (pet.y - 6));
      if (d <= 24) {
        return {
          kind: 'pet',
          petId: pet.id,
          coord: {col: pet.tileCol, row: pet.tileRow},
          label: t('office.drop.pet', {name: pet.name}),
          highlight: {
            x: pet.tileCol * ts - 4,
            y: pet.tileRow * ts - 4,
            w: ts + 8,
            h: ts + 8,
          },
        };
      }
    }

    // 3. Whiteboard -> draw/think (always anchor directly in front of the targeted whiteboard)
    for (const wb of this.map.furniture) {
      if (wb.asset !== 'WHITEBOARD') continue;
      const wbCx = (wb.col + wb.w / 2) * ts;
      const wbCy = (wb.row + wb.h) * ts;
      if (Math.hypot(worldX - wbCx, worldY - wbCy) <= 28) {
        const directSpot = {col: wb.col, row: Math.min(this.map.rows - 1, wb.row + wb.h)};
        const spot = this.findWhiteboardSpotFor(wb) ?? this.nearestWalkableTile(directSpot);
        return {
          kind: 'whiteboard',
          coord: spot,
          label: t('office.drop.whiteboard'),
          highlight: {x: wb.col * ts, y: wb.row * ts, w: wb.w * ts, h: (wb.h + 1) * ts},
        };
      }
    }

    // 4. Unoccupied seat/desk -> sit and pretend_work
    const occupied = this.occupiedSeatIds(excludeAgentKey);
    for (const seat of this.map.seats) {
      if (occupied.has(seat.id)) continue;
      const cx = (seat.chairCoord.col + 0.5) * ts;
      const cy = (seat.chairCoord.row + 0.5) * ts;
      const px = seat.pcCoord ? (seat.pcCoord.col + 0.5) * ts : cx;
      const py = seat.pcCoord ? (seat.pcCoord.row + 0.5) * ts : cy;
      if (Math.hypot(worldX - cx, worldY - cy) <= 22 || Math.hypot(worldX - px, worldY - py) <= 22) {
        return {
          kind: 'seat',
          seatId: seat.id,
          coord: seat.chairCoord,
          label: t('office.drop.seat'),
          highlight: {
            x: (seat.chairCoord.col - 1) * ts,
            y: Math.min(seat.chairCoord.row, seat.pcCoord?.row ?? seat.chairCoord.row) * ts,
            w: 3 * ts,
            h: 2 * ts,
          },
        };
      }
    }

    // 5a. Direct drop on any lounge sofa, armchair, wooden chair, or bench tile (including 2nd sofa seat)
    const hoveredTile = worldToTile(worldX, worldY);
    const directSeating = getLoungeSeatingPoseAt(this.map, hoveredTile.col, hoveredTile.row);
    if (directSeating && directSeating.item.zone === 'lounge') {
      const matchedIdx = this.map.loungeSpots.findIndex(
        (s) => s.col === hoveredTile.col && s.row === hoveredTile.row,
      );
      const isPs5Seat =
        directSeating.item.asset === 'SOFA_BACK' || directSeating.item.asset === 'ARMCHAIR_BACK';
      const tag: LoungeInteractionTag =
        matchedIdx >= 0
          ? this.map.loungeSpots[matchedIdx].tag
          : isPs5Seat
            ? 'ps5'
            : directSeating.isSofa
              ? 'sofa'
              : 'book';
      return {
        kind: 'lounge',
        loungeSpotIndex: matchedIdx >= 0 ? matchedIdx : undefined,
        loungeTag: tag,
        coord: {col: hoveredTile.col, row: hoveredTile.row},
        label: isPs5Seat
          ? dropLoungeLabel('ps5')
          : directSeating.isSofa
            ? dropLoungeLabel('sofa')
            : t('office.drop.seat_rest'),
        highlight: {
          x: hoveredTile.col * ts - 2,
          y: hoveredTile.row * ts - 2,
          w: ts + 4,
          h: ts + 4,
        },
      };
    }

    // 5b. Lounge spot -> coffee / book / sofa / arcade / plant
    let bestSpotIdx = -1;
    let bestSpotDist = 32;
    for (let i = 0; i < this.map.loungeSpots.length; i++) {
      const spot = this.map.loungeSpots[i];
      const sx = (spot.col + 0.5) * ts;
      const sy = (spot.row + 0.5) * ts;
      const d = Math.hypot(worldX - sx, worldY - sy);
      if (d <= bestSpotDist) {
        bestSpotDist = d;
        bestSpotIdx = i;
      }
    }
    if (bestSpotIdx >= 0) {
      const spot = this.map.loungeSpots[bestSpotIdx];
      return {
        kind: 'lounge',
        loungeSpotIndex: bestSpotIdx,
        loungeTag: spot.tag,
        coord: {col: spot.col, row: spot.row},
        label: dropLoungeLabel(spot.tag),
        highlight: {x: spot.col * ts - 4, y: spot.row * ts - 4, w: ts + 8, h: ts + 8},
      };
    }

    // 6. Walkable floor fallback
    const rawTile = worldToTile(worldX, worldY);
    const floorTile = this.nearestWalkableTile({
      col: Math.max(0, Math.min(this.map.cols - 1, rawTile.col)),
      row: Math.max(2, Math.min(this.map.rows - 1, rawTile.row)),
    });
    return {
      kind: 'floor',
      coord: floorTile,
      label: t('office.drop.floor'),
      highlight: {x: floorTile.col * ts, y: floorTile.row * ts, w: ts, h: ts},
    };
  }

  startDragAgent(agentKey: string, worldX: number, worldY: number): boolean {
    const agent = this.agents.get(agentKey);
    if (!agent) return false;
    if (this.dragState) this.cancelDragAgent();
    this.interruptSocialFor(agentKey);
    const bucket = classifyStatus(agent.status);
    const wasRunning =
      bucket === 'running' ||
      bucket === 'needs_input' ||
      (agent.source === 'external' && agent.externalSession?.activity_state === 'active');

    this.dragState = {
      agentKey,
      originX: agent.x,
      originY: agent.y,
      originTileCol: agent.tileCol,
      originTileRow: agent.tileRow,
      originSeatId: agent.seatId,
      originLoungeSpotIndex: agent.loungeSpotIndex,
      originAction: agent.action,
      wasRunning,
      dropTarget: null,
    };

    agent.seatId = null;
    agent.loungeSpotIndex = null;
    agent.path = [];
    agent.scriptLock = 'drag';
    agent.action = 'dragged';
    agent.dragOffsetY = 8;
    agent.bubble = {
      kind: 'drag',
      text: wasRunning ? t('office.bubble.drag_busy') : '😮',
      ttl: Infinity,
      maxTtl: Infinity,
    };
    this.updateDragAgent(worldX, worldY);
    this.syncSeatOccupancyState();
    return true;
  }

  updateDragAgent(worldX: number, worldY: number): DragDropTarget | null {
    if (!this.dragState) return null;
    const agent = this.agents.get(this.dragState.agentKey);
    if (!agent) {
      this.dragState = null;
      return null;
    }
    const maxX = this.map.cols * this.map.tileSize - 6;
    const maxY = this.map.rows * this.map.tileSize - 2;
    const clampedX = Math.max(6, Math.min(maxX, worldX));
    const clampedY = Math.max(this.map.tileSize * 2 + 4, Math.min(maxY, worldY));
    agent.x = clampedX;
    agent.y = Math.min(maxY, clampedY + 8);
    const tile = worldToTile(agent.x, agent.y);
    agent.tileCol = Math.max(0, Math.min(this.map.cols - 1, tile.col));
    agent.tileRow = Math.max(2, Math.min(this.map.rows - 1, tile.row));
    const target = this.dragState.wasRunning
      ? null
      : this.resolveDropTarget(clampedX, clampedY, agent.key);
    this.dragState.dropTarget = target;
    return target;
  }

  dropDragAgent(worldX: number, worldY: number): DragDropTarget | null {
    if (!this.dragState) return null;
    const drag = this.dragState;
    const agent = this.agents.get(drag.agentKey);
    this.updateDragAgent(worldX, worldY);
    const target = drag.dropTarget;
    this.dragState = null;
    if (!agent) return null;

    agent.dragOffsetY = 0;
    agent.scriptLock = 'none';

    if (drag.wasRunning) {
      const safe = this.nearestWalkableTile({col: agent.tileCol, row: agent.tileRow});
      this.placeOnTile(agent, safe);
      const seat = this.getSeatById(drag.originSeatId ?? agent.assignedSeatId);
      agent.seatId = seat ? seat.id : null;
      if (seat) {
        agent.path = findPath(this.map, safe, seat.chairCoord);
        agent.moveSpeed = FAST_WALK_SPEED;
        agent.action =
          agent.path.length > 0
            ? 'walk'
            : classifyStatus(agent.status) === 'needs_input'
              ? 'needs_input'
              : deriveWorkingBehavior(agent.latestKind, agent.latestTitle).action;
        if (agent.path.length === 0) agent.facing = seat.facing;
      }
      agent.bubble = {kind: 'drag', text: t('office.bubble.back_to_work'), ttl: 1.4, maxTtl: 1.4};
      this.syncSeatOccupancyState();
      return null;
    }

    const maxX = this.map.cols * this.map.tileSize - 6;
    const maxY = this.map.rows * this.map.tileSize - 2;
    const dropX = Math.max(6, Math.min(maxX, worldX));
    const dropY = Math.max(this.map.tileSize * 2 + 4, Math.min(maxY, worldY));
    const resolved = target ?? this.resolveDropTarget(dropX, dropY, agent.key);
    agent.idleDecisionTimer = 10.0 + this.nextRand() * 10.0;

    if (resolved.kind === 'agent' && resolved.agentKey) {
      const partner = this.agents.get(resolved.agentKey);
      if (partner && this.isAgentFreeForAmbient(partner)) {
        const adj = this.findAdjacentMeetCoord({col: partner.tileCol, row: partner.tileRow});
        this.placeOnTile(agent, adj);
        const kind: SocialKind = this.nextRand() < 0.5 ? 'rps' : 'chat';
        this.launchSocialPair(
          agent,
          partner,
          kind,
          true,
          this.hasDependencyLink(agent, partner),
          partner.seatId !== null,
        );
        this.syncSeatOccupancyState();
        return resolved;
      }
    }

    if (resolved.kind === 'pet' && resolved.petId) {
      const safe = this.nearestWalkableTile(resolved.coord);
      this.placeOnTile(agent, safe);
      agent.facing = 'down';
      agent.action = 'read';
      setAmbientActivity(agent, 'pet_cat');
      agent.bubble = {kind: 'heart', text: t('office.bubble.pet_cat'), ttl: 2.2, maxTtl: 2.2};
      this.pokePet(resolved.petId);
      this.syncSeatOccupancyState();
      return resolved;
    }

    if (resolved.kind === 'whiteboard') {
      const safe = this.nearestWalkableTile(resolved.coord);
      this.placeOnTile(agent, safe);
      agent.facing = 'up';
      agent.action = 'read';
      setAmbientActivity(agent, 'whiteboard');
      agent.bubble = {kind: 'social', text: t('office.bubble.whiteboard_think'), ttl: 2.5, maxTtl: 2.5};
      this.syncSeatOccupancyState();
      return resolved;
    }

    if (resolved.kind === 'seat' && resolved.seatId) {
      const seat = this.getSeatById(resolved.seatId);
      if (seat && !this.occupiedSeatIds(agent.key).has(seat.id)) {
        this.placeOnTile(agent, seat.chairCoord);
        agent.seatId = seat.id;
        agent.loungeSpotIndex = null;
        agent.facing = seat.facing;
        agent.action = 'pretend_work';
        agent.frame = 7;
        setAmbientActivity(agent, 'pretend_work');
        agent.bubble = {kind: 'social', text: t('office.bubble.pretend_work'), ttl: 2.2, maxTtl: 2.2};
        agent.idleDecisionTimer = 30.0 + this.nextRand() * 30.0;
        this.syncSeatOccupancyState();
        return resolved;
      }
    }

    if (resolved.kind === 'lounge') {
      const spot =
        resolved.loungeSpotIndex != null ? this.map.loungeSpots[resolved.loungeSpotIndex] : null;
      const coord = spot ? {col: spot.col, row: spot.row} : resolved.coord;
      const pose = getLoungeSeatingPoseAt(this.map, coord.col, coord.row);
      if (spot || pose) {
        const isPs5Seat =
          pose?.item.asset === 'SOFA_BACK' || pose?.item.asset === 'ARMCHAIR_BACK';
        const tag: LoungeInteractionTag =
          spot?.tag ??
          resolved.loungeTag ??
          (isPs5Seat ? 'ps5' : pose?.isSofa ? 'sofa' : 'book');
        this.placeOnTile(agent, coord);
        agent.loungeSpotIndex = resolved.loungeSpotIndex ?? null;
        agent.seatId = null;
        agent.facing = pose?.facing ?? spot?.facing ?? 'down';
        agent.action =
          pose?.isSofa || tag === 'sofa' || tag === 'ps5' || tag === 'coffee' ? 'rest' : 'read';
        if ((pose || spot?.seated) && agent.action === 'rest') agent.frame = 7;
        setAmbientActivity(agent, activityKeyForTag(tag));
        agent.bubble = {kind: 'social', text: LOUNGE_BUBBLE[tag], ttl: 2.4, maxTtl: 2.4};
        this.syncSeatOccupancyState();
        return resolved;
      }
    }

    // Floor fallback: land cleanly and trigger autonomous roam quickly.
    const safe = this.nearestWalkableTile(resolved.coord);
    this.placeOnTile(agent, safe);
    agent.facing = 'down';
    agent.action = 'idle';
    setAmbientActivity(agent, 'roam');
    agent.bubble = {kind: 'social', text: '👀', ttl: 1.2, maxTtl: 1.2};
    agent.idleDecisionTimer = 1.0;
    this.syncSeatOccupancyState();
    return resolved;
  }

  cancelDragAgent(): void {
    if (!this.dragState) return;
    const drag = this.dragState;
    const agent = this.agents.get(drag.agentKey);
    this.dragState = null;
    if (!agent) return;
    agent.x = drag.originX;
    agent.y = drag.originY;
    agent.tileCol = drag.originTileCol;
    agent.tileRow = drag.originTileRow;
    agent.seatId = drag.originSeatId;
    agent.loungeSpotIndex = drag.originLoungeSpotIndex;
    agent.action = drag.originAction;
    agent.dragOffsetY = 0;
    agent.scriptLock = 'none';
    agent.bubble =
      classifyStatus(agent.status) === 'needs_input'
        ? {
            kind: 'needs_input',
            text: t('office.bubble.needs_input'),
            ttl: Infinity,
            maxTtl: Infinity,
          }
        : null;
    this.syncSeatOccupancyState();
  }

  private pickAmbientDestination(
    agent: AgentEntity,
  ): {coord: TileCoord; spotIndex: number | null; activityKey: AmbientActivityKey} | null {
    const options: {coord: TileCoord; spotIndex: number | null; activityKey: AmbientActivityKey}[] = [];
    const side = this.agentLoungeSide(agent);
    this.map.loungeSpots.forEach((spot, index) => {
      if (spot.col === agent.tileCol && spot.row === agent.tileRow) return;
      options.push({
        coord: spot,
        spotIndex: index,
        activityKey: activityKeyForTag(spot.tag),
      });
      if ((spot.tag === 'sofa' || spot.tag === 'ps5') && side && spot.side !== side) {
        options.push({coord: spot, spotIndex: index, activityKey: activityKeyForTag(spot.tag)});
      }
    });
    // Also include extra lounge sofa & armchair tiles (e.g., 2nd seat of 2-tile sofas and PS5 armchair)
    // so autonomous idle agents can lounge on every sofa/armchair, not just primary spaced loungeSpots.
    for (const item of this.map.furniture) {
      if (
        item.zone !== 'lounge' ||
        (!item.asset.startsWith('SOFA_') && item.asset !== 'ARMCHAIR_BACK')
      ) {
        continue;
      }
      const isPs5Seat = item.asset === 'SOFA_BACK' || item.asset === 'ARMCHAIR_BACK';
      for (let r = item.row; r < item.row + item.h; r++) {
        for (let c = item.col; c < item.col + item.w; c++) {
          if (c === agent.tileCol && r === agent.tileRow) continue;
          const alreadyListed = options.some((opt) => opt.coord.col === c && opt.coord.row === r);
          if (alreadyListed) continue;
          const occupiedByOther = Array.from(this.agents.values()).some(
            (other) => other.key !== agent.key && other.tileCol === c && other.tileRow === r,
          );
          if (occupiedByOther) continue;
          options.push({
            coord: {col: c, row: r},
            spotIndex: null,
            activityKey: isPs5Seat ? 'ps5' : 'sofa',
          });
        }
      }
    }
    for (const pet of this.pets) {
      if ((pet.tileCol === agent.tileCol && pet.tileRow === agent.tileRow) || !isWalkable(this.map, pet.tileCol, pet.tileRow)) {
        continue;
      }
      options.push({
        coord: {col: pet.tileCol, row: pet.tileRow},
        spotIndex: null,
        activityKey: 'pet_cat',
      });
    }
    if (options.length === 0) return null;
    return options[Math.floor(this.nextRand() * options.length)];
  }
}
