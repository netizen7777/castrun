import {resolveBuiltinRoleLabel, t} from '../i18n/index.ts';
import type {OfficeImageAtlas} from './assets.ts';
import {getAgentVisualX, getAgentVisualY} from './state.ts';
import type {
  AgentBubble,
  AgentEntity,
  DeskPropBubble,
  GhostAgent,
  OfficeSimulation,
  PetEntity,
  VisualEffect,
} from './state.ts';
import type {
  Direction,
  FurniturePlacement,
  GlassPartitionSpan,
  OfficeCarpetKind,
  OfficeExternalClient,
  OfficeFloorKind,
  OfficeFurnitureAsset,
  OfficeMap,
  OfficeRole,
  OfficeTheme,
  SeatSlot,
} from './types.ts';
import {WORKER_COLORS} from './types.ts';

export interface OfficeViewState {
  /** Integer pixel scale (1, 2, or 3). */
  zoom: number;
  /** Horizontal pan offset in CSS pixels. */
  panX: number;
  /** Optional vertical pan offset in CSS pixels. */
  panY?: number;
  theme: OfficeTheme;
  selectedKey?: string | null;
  hoveredKey?: string | null;
  /** Logical canvas CSS width (defaults to canvas.width / dpr). */
  width?: number;
  /** Logical canvas CSS height (defaults to canvas.height / dpr). */
  height?: number;
  /** Device pixel ratio (defaults to 1). */
  dpr?: number;
  /** Respect user reduced-motion preference when rendering dynamic overlays. */
  reducedMotion?: boolean;
}

export interface OfficeTransform {
  zoom: number;
  offsetX: number;
  offsetY: number;
  worldWidth: number;
  worldHeight: number;
  scaledWidth: number;
  scaledHeight: number;
}

const CHAR_FRAME_W = 16;
const CHAR_FRAME_H = 32;

const PC_ON_FRAMES: readonly OfficeFurnitureAsset[] = [
  'PC_FRONT_ON_1',
  'PC_FRONT_ON_2',
  'PC_FRONT_ON_3',
];

const MONITOR_ON_FRAMES: readonly OfficeFurnitureAsset[] = [
  'MONITOR_FRONT_ON_1',
  'MONITOR_FRONT_ON_2',
  'MONITOR_FRONT_ON_3',
];

const MONITOR_PORTRAIT_ON_FRAMES: readonly OfficeFurnitureAsset[] = [
  'MONITOR_PORTRAIT_FRONT_ON_1',
  'MONITOR_PORTRAIT_FRONT_ON_2',
  'MONITOR_PORTRAIT_FRONT_ON_3',
];

const MACBOOK_SILVER_ON_FRAMES: readonly OfficeFurnitureAsset[] = [
  'MACBOOK_SILVER_FRONT_ON_1',
  'MACBOOK_SILVER_FRONT_ON_2',
];

const MACBOOK_GRAY_ON_FRAMES: readonly OfficeFurnitureAsset[] = [
  'MACBOOK_GRAY_FRONT_ON_1',
  'MACBOOK_GRAY_FRONT_ON_2',
];

function isMacbookAsset(asset: OfficeFurnitureAsset): boolean {
  return asset.startsWith('MACBOOK_SILVER_') || asset.startsWith('MACBOOK_GRAY_');
}

function isDeskLampAsset(asset: OfficeFurnitureAsset): boolean {
  return asset === 'DESK_LAMP_OFF' || asset === 'DESK_LAMP_ON';
}

function isDeskDecorAsset(asset: OfficeFurnitureAsset): boolean {
  return (
    asset === 'DESK_SUCCULENT' ||
    asset === 'DESK_CACTUS' ||
    asset === 'DESK_DUCK' ||
    asset === 'DESK_LUCKY_CAT' ||
    asset === 'DESK_LAMP_OFF' ||
    asset === 'DESK_LAMP_ON' ||
    asset === 'DESK_BOOKS'
  );
}

const ROLE_FALLBACK_COLORS: Record<OfficeRole, string> = {
  scout: '#0ea5e9',
  planner: '#8b5cf6',
  builder: '#22c55e',
  qa: '#eab308',
  chief: '#f97316',
  reviewer: '#ec4899',
};

const DEFAULT_WORKER_COLOR = '#64748b';

const WALL_MOUNTED_ASSETS = new Set<OfficeFurnitureAsset>([
  'WHITEBOARD',
  'CLOCK',
  'LARGE_PAINTING',
  'SMALL_PAINTING',
  'SMALL_PAINTING_2',
  'HANGING_PLANT',
  'STICKY_BOARD',
  'WINDOW_DAY',
  'WINDOW_NIGHT',
  'CUE_RACK',
  'WALL_TV_MEETING',
  'WALL_TV_PS5',
]);

const SUPPORT_ASSETS = new Set<OfficeFurnitureAsset>([
  'DESK_FRONT',
  'COFFEE_TABLE',
  'SLIM_COFFEE_TABLE',
  'SMALL_TABLE_FRONT',
  'TABLE_FRONT',
]);

const FLOOR_CONTACT_SHADOW_ASSETS = new Set<OfficeFurnitureAsset>([
  'DESK_FRONT',
  'SOFA_FRONT',
  'SOFA_BACK',
  'SOFA_SIDE',
  'ARMCHAIR_BACK',
  'COFFEE_TABLE',
  'SLIM_COFFEE_TABLE',
  'SMALL_TABLE_FRONT',
  'TABLE_FRONT',
  'BOOKSHELF',
  'DOUBLE_BOOKSHELF',
  'PLANT',
  'LARGE_PLANT',
  'PLANT_2',
  'CACTUS',
  'POT',
  'WATER_COOLER',
  'SNACK_BAR',
  'ARCADE',
  'CAT_TREE',
  'SERVER_RACK',
  'BIN',
  'WOODEN_BENCH',
  'CUSHIONED_BENCH',
  'POOL_TABLE',
  'TV_CONSOLE_PS5',
]);

const NARROW_CONTACT_SHADOW_ASSETS = new Set<OfficeFurnitureAsset>([
  'PLANT',
  'LARGE_PLANT',
  'PLANT_2',
  'CACTUS',
  'POT',
  'WATER_COOLER',
  'BIN',
]);

export function hasFloorContactShadow(asset: OfficeFurnitureAsset): boolean {
  return FLOOR_CONTACT_SHADOW_ASSETS.has(asset);
}

export type WoodFloorFamily = 'oak' | 'honey' | 'walnut';

export interface WoodFloorPalette {
  readonly planks: readonly [string, string, string, string];
  readonly grain: string;
  readonly seam: string;
  readonly highlight: string;
}

export interface WovenCarpetPalette {
  readonly base: string;
  readonly weave: string;
  readonly weaveLight: string;
  readonly outerEdge: string;
  readonly trimOuter: string;
  readonly trimInner: string;
  readonly fringe: string;
  readonly shadow: string;
}

export interface StudioArchitecturalPalette {
  readonly baseboardHighlight: string;
  readonly baseboardBody: string;
  readonly wallAoStops: readonly [string, string, string];
  readonly thresholdBrass: {
    readonly main: string;
    readonly edge: string;
    readonly highlight: string;
  };
  readonly thresholdWood: {
    readonly main: string;
    readonly edge: string;
    readonly highlight: string;
  };
  readonly contactShadowInner: string;
  readonly contactShadowOuter: string;
}

export interface ThresholdTransition {
  readonly col: number;
  readonly style: 'wood' | 'brass';
}

export interface GlassPartitionPalette {
  readonly frameOuter: string;
  readonly frameMain: string;
  readonly frameHighlight: string;
  readonly hardwareCap: string;
  readonly jointClip: string;
  readonly glassBody: string;
  readonly glassDepth: string;
  readonly glassHighlight: string;
  readonly glassSheen: string;
  readonly floorShadow: string;
  readonly postBaseShadow: string;
}

export interface GlassPartitionBounds {
  readonly seamX: number;
  /** Inclusive left pixel column of the 4px glass wall body. */
  readonly x: number;
  /** Inclusive right pixel column of the 4px glass wall body (`x + width - 1`). */
  readonly rightX: number;
  /** Glass wall body width in pixels (4). */
  readonly width: number;
  /** Top Y of the wall-anchored back extension (above baseboard). */
  readonly topY: number;
  /** Bottom Y of the partition span (`(maxRow + 1) * tileSize`). */
  readonly bottomY: number;
}

export const GLASS_PARTITION_PALETTES: Record<OfficeTheme, GlassPartitionPalette> = {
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

export function getGlassPartitionPalette(theme: OfficeTheme): GlassPartitionPalette {
  return GLASS_PARTITION_PALETTES[theme];
}

/**
 * Exact 4px-wide seam-aligned pixel bounds for a planner office glass partition:
 * - left partition (`seamX = span.col * tileSize`): body occupies `[seamX - 3, seamX]`
 * - right partition (`seamX = (span.col + 1) * tileSize`): body occupies `[seamX, seamX + 3]`
 */
export function getGlassPartitionBounds(
  span: GlassPartitionSpan,
  tileSize: number,
): GlassPartitionBounds {
  const seamX = span.edge === 'left' ? span.col * tileSize : (span.col + 1) * tileSize;
  const width = 4;
  const x = span.edge === 'left' ? seamX - 3 : seamX;
  return {
    seamX,
    x,
    rightX: x + width - 1,
    width,
    topY: Math.max(0, span.minRow * tileSize - 12),
    bottomY: (span.maxRow + 1) * tileSize,
  };
}

/**
 * Horizontal visual draw offset for furniture items that need breathing room from seam partitions.
 * `planner-plant` shifts +2px right to leave a crisp gap from the left glass wall without encroaching on the desk.
 */
export function getFurnitureDrawOffsetX(item: Pick<FurniturePlacement, 'id'>): number {
  if (item.id === 'planner-plant') return 2;
  return 0;
}

export const FLOOR_WOOD_PALETTES: Record<OfficeTheme, Record<WoodFloorFamily, WoodFloorPalette>> = {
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
    walnut: {
      planks: ['#8c6040', '#825738', '#794f32', '#70482c'],
      grain: '#684228',
      seam: '#5b3922',
      highlight: '#9a6c4a',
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
    walnut: {
      planks: ['#4b3526', '#442f21', '#3d291d', '#362419'],
      grain: '#301f15',
      seam: '#261810',
      highlight: '#563e2c',
    },
  },
};

export const CARPET_RUG_PALETTES: Record<OfficeTheme, Record<OfficeCarpetKind, WovenCarpetPalette>> = {
  light: {
    carpet_0: {
      base: '#d8c3a5',
      weave: '#ccb595',
      weaveLight: '#e2cfaf',
      outerEdge: '#a88f6e',
      trimOuter: '#f0e3ce',
      trimInner: '#8f7554',
      fringe: '#ebd9be',
      shadow: 'rgba(68, 42, 22, 0.22)',
    },
    carpet_1: {
      base: '#85343c',
      weave: '#772c34',
      weaveLight: '#943e47',
      outerEdge: '#5e2127',
      trimOuter: '#dfc07a',
      trimInner: '#a6833e',
      fringe: '#e5cb92',
      shadow: 'rgba(54, 24, 18, 0.24)',
    },
    carpet_2: {
      base: '#6d8479',
      weave: '#60776c',
      weaveLight: '#7b9287',
      outerEdge: '#4c6157',
      trimOuter: '#dce3db',
      trimInner: '#4f635a',
      fringe: '#d2dbd3',
      shadow: 'rgba(54, 42, 28, 0.22)',
    },
  },
  dark: {
    carpet_0: {
      base: '#7d6b55',
      weave: '#71604c',
      weaveLight: '#89765f',
      outerEdge: '#574938',
      trimOuter: '#b39f84',
      trimInner: '#5c4d3b',
      fringe: '#9e8b72',
      shadow: 'rgba(10, 6, 4, 0.36)',
    },
    carpet_1: {
      base: '#582229',
      weave: '#4c1c22',
      weaveLight: '#652931',
      outerEdge: '#3a1419',
      trimOuter: '#b3924f',
      trimInner: '#735828',
      fringe: '#a38448',
      shadow: 'rgba(10, 5, 4, 0.38)',
    },
    carpet_2: {
      base: '#3e5049',
      weave: '#35453f',
      weaveLight: '#485c54',
      outerEdge: '#283631',
      trimOuter: '#8ba097',
      trimInner: '#2d3c36',
      fringe: '#7d9289',
      shadow: 'rgba(8, 6, 4, 0.36)',
    },
  },
};

export const ARCHITECTURAL_PALETTES: Record<OfficeTheme, StudioArchitecturalPalette> = {
  light: {
    baseboardHighlight: '#c99e6e',
    baseboardBody: '#8b5e3c',
    wallAoStops: [
      'rgba(62, 38, 18, 0.16)',
      'rgba(62, 38, 18, 0.09)',
      'rgba(62, 38, 18, 0.04)',
    ],
    thresholdBrass: {
      main: '#c9a252',
      edge: '#8f6b29',
      highlight: '#e5c87e',
    },
    thresholdWood: {
      main: '#9e744c',
      edge: '#735032',
      highlight: '#b58a5f',
    },
    contactShadowInner: 'rgba(56, 36, 18, 0.20)',
    contactShadowOuter: 'rgba(56, 36, 18, 0.09)',
  },
  dark: {
    baseboardHighlight: '#6e523a',
    baseboardBody: '#3d2a1c',
    wallAoStops: [
      'rgba(10, 6, 3, 0.34)',
      'rgba(10, 6, 3, 0.20)',
      'rgba(10, 6, 3, 0.09)',
    ],
    thresholdBrass: {
      main: '#8a6d33',
      edge: '#57421b',
      highlight: '#b08e48',
    },
    thresholdWood: {
      main: '#523b28',
      edge: '#332316',
      highlight: '#664a33',
    },
    contactShadowInner: 'rgba(8, 5, 3, 0.34)',
    contactShadowOuter: 'rgba(8, 5, 3, 0.16)',
  },
};

export function resolveWoodFloorFamily(kind: OfficeFloorKind): WoodFloorFamily {
  if (kind === 'floor_5' || kind === 'floor_7') return 'walnut';
  if (kind === 'floor_3' || kind === 'floor_4' || kind === 'floor_6' || kind === 'floor_8') {
    return 'honey';
  }
  return 'oak';
}

export function getFloorWoodPalette(kind: OfficeFloorKind, theme: OfficeTheme): WoodFloorPalette {
  return FLOOR_WOOD_PALETTES[theme][resolveWoodFloorFamily(kind)];
}

export function getCarpetRugPalette(kind: OfficeCarpetKind, theme: OfficeTheme): WovenCarpetPalette {
  return CARPET_RUG_PALETTES[theme][kind];
}

export function getThresholdTransitions(map: OfficeMap): ThresholdTransition[] {
  const candidates: ThresholdTransition[] = [
    {col: map.leftLoungeSpan.maxCol + 1, style: 'wood'},
    {col: map.plannerOfficeSpan.minCol, style: 'brass'},
    {col: map.plannerOfficeSpan.maxCol + 1, style: 'brass'},
    {col: map.rightLoungeSpan.minCol, style: 'wood'},
  ];
  const seen = new Set<number>();
  const transitions: ThresholdTransition[] = [];
  for (const item of candidates) {
    if (item.col <= 0 || item.col >= map.cols || seen.has(item.col)) continue;
    seen.add(item.col);
    transitions.push(item);
  }
  return transitions;
}

/** Warm wood fallback swatches aligned with the light-theme procedural floor palettes. */
export const FLOOR_FALLBACK: Record<OfficeFloorKind, readonly [string, string]> = {
  floor_0: ['#e6cfa9', '#dcc198'],
  floor_1: ['#e1c8a0', '#d7bb90'],
  floor_2: ['#e6cfa9', '#d7bb90'],
  floor_3: ['#e9d3ad', '#dfc59b'],
  floor_4: ['#e9d3ad', '#dabf93'],
  floor_5: ['#8c6040', '#794f32'],
  floor_6: ['#e4cca4', '#dabf93'],
  floor_7: ['#825738', '#70482c'],
  floor_8: ['#e9d3ad', '#e4cca4'],
};

export const CARPET_FALLBACK: Record<OfficeCarpetKind, string> = {
  carpet_0: '#d8c3a5',
  carpet_1: '#85343c',
  carpet_2: '#6d8479',
};

const CLIENT_ACCENTS: Record<OfficeExternalClient, string> = {
  antigravity: '#3b82f6',
  antigravity_ide: '#3b82f6',
  cursor: '#a855f7',
  cursor_ide: '#a855f7',
  codebuddy_cn: '#22c55e',
};

function compactRoleLabel(role: OfficeRole): string {
  return t(`office.role_compact.${role}`);
}

export function getOfficeTransform(
  canvasCssWidth: number,
  canvasCssHeight: number,
  map: OfficeMap,
  zoom: number,
  panX: number,
  panY = 0,
): OfficeTransform {
  const z = Math.max(1, Math.min(4, Math.round(zoom || 1)));
  const worldWidth = map.cols * map.tileSize;
  const worldHeight = map.rows * map.tileSize;
  const scaledWidth = worldWidth * z;
  const scaledHeight = worldHeight * z;
  const baseOffsetX =
    scaledWidth < canvasCssWidth ? Math.floor((canvasCssWidth - scaledWidth) / 2) : 0;
  const baseOffsetY = Math.floor((canvasCssHeight - scaledHeight) / 2);
  return {
    zoom: z,
    offsetX: baseOffsetX + Math.round(panX || 0),
    offsetY: baseOffsetY + Math.round(panY || 0),
    worldWidth,
    worldHeight,
    scaledWidth,
    scaledHeight,
  };
}

export function screenToWorld(
  cssX: number,
  cssY: number,
  canvasCssWidth: number,
  canvasCssHeight: number,
  map: OfficeMap,
  view: Pick<OfficeViewState, 'zoom' | 'panX' | 'panY'>,
): {x: number; y: number} {
  const tf = getOfficeTransform(
    canvasCssWidth,
    canvasCssHeight,
    map,
    view.zoom,
    view.panX,
    view.panY ?? 0,
  );
  return {
    x: (cssX - tf.offsetX) / tf.zoom,
    y: (cssY - tf.offsetY) / tf.zoom,
  };
}

function hashString(input: string): number {
  let h = 2166136261;
  for (let i = 0; i < input.length; i++) {
    h ^= input.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

function hashInt(n: number): number {
  let x = (Math.trunc(n) ^ 0x9e3779b9) >>> 0;
  x = Math.imul(x ^ (x >>> 16), 0x85ebca6b) >>> 0;
  x = Math.imul(x ^ (x >>> 13), 0xc2b2ae35) >>> 0;
  return (x ^ (x >>> 16)) >>> 0;
}

function isWindowAsset(asset: OfficeFurnitureAsset): boolean {
  return asset === 'WINDOW_DAY' || asset === 'WINDOW_NIGHT';
}

export interface WindowAdjacency {
  readonly left: boolean;
  readonly right: boolean;
}

export interface WindowGlassRect {
  readonly x: number;
  readonly y: number;
  readonly w: number;
  readonly h: number;
}

export interface WindowFramePalette {
  readonly frameOuter: string;
  readonly frameInner: string;
  readonly mullionSeam: string;
  readonly innerTopShadow: string;
  readonly sillTop: string;
  readonly glassSheenPrimary: string;
  readonly glassSheenSoft: string;
}

export const WINDOW_FRAME_PALETTES: Record<OfficeTheme, WindowFramePalette> = {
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

export function getWindowFramePalette(theme: OfficeTheme): WindowFramePalette {
  return WINDOW_FRAME_PALETTES[theme];
}

export function getWindowAdjacency(item: FurniturePlacement, map: OfficeMap): WindowAdjacency {
  if (!isWindowAsset(item.asset)) {
    return {left: false, right: false};
  }
  let left = false;
  let right = false;
  for (const other of map.furniture) {
    if (other.id === item.id && other.col === item.col && other.row === item.row) continue;
    if (!isWindowAsset(other.asset)) continue;
    if (other.row !== item.row) continue;
    if (other.col + other.w === item.col) left = true;
    if (other.col === item.col + item.w) right = true;
    if (left && right) break;
  }
  return {left, right};
}

/**
 * Local glass rect inside a window item:
 * - standalone window: x in [2, 29], y in [2, 28] (28x27)
 * - left-adjacent window: glass extends left to x = 0
 * - right-adjacent window: glass extends right to x = 30 (leaving x = 31 for the 1px vertical seam)
 */
export function getWindowGlassRect(item: FurniturePlacement, map: OfficeMap): WindowGlassRect {
  const fullW = item.w * map.tileSize;
  const fullH = item.h * map.tileSize;
  const adj = getWindowAdjacency(item, map);
  const leftInset = adj.left ? 0 : 2;
  const rightInset = adj.right ? 1 : 2;
  return {
    x: leftInset,
    y: 2,
    w: Math.max(1, fullW - leftInset - rightInset),
    h: Math.max(1, fullH - 5),
  };
}

function isInsideGlassRect(localX: number, localY: number, glass: WindowGlassRect): boolean {
  return (
    localX >= glass.x &&
    localX < glass.x + glass.w &&
    localY >= glass.y &&
    localY < glass.y + glass.h
  );
}

function isInsideMoonZone(localX: number, localY: number): boolean {
  return localX >= 19 && localX <= 27 && localY >= 4 && localY <= 12;
}

export function isMoonWindow(item: FurniturePlacement, map: OfficeMap): boolean {
  if (!isWindowAsset(item.asset)) return false;
  const windows = map.furniture.filter((f) => isWindowAsset(f.asset));
  if (windows.length === 0) return false;
  const plannerWin = windows.find((w) => w.id === 'planner-window');
  if (plannerWin) return item.id === 'planner-window';
  let best = windows[0];
  let bestDist = Math.abs(best.col + best.w / 2 - map.centerFocusCol);
  for (let i = 1; i < windows.length; i++) {
    const w = windows[i];
    const dist = Math.abs(w.col + w.w / 2 - map.centerFocusCol);
    if (
      dist < bestDist ||
      (dist === bestDist && (w.col < best.col || (w.col === best.col && w.id < best.id)))
    ) {
      best = w;
      bestDist = dist;
    }
  }
  return item.id === best.id && item.col === best.col && item.row === best.row;
}

function panoramaUrbanFactor(worldPxX: number, map: OfficeMap): number {
  const totalW = Math.max(1, map.cols * map.tileSize);
  const u = worldPxX / totalW;
  if (u <= 0.22) return 0;
  if (u >= 0.78) return 1;
  const t = (u - 0.22) / (0.78 - 0.22);
  return t * t * (3 - 2 * t);
}

interface CityColumnSample {
  topY: number;
  baseY: number;
  shade: 0 | 1 | 2;
  isEdge: boolean;
  isSpire: boolean;
  localInBldg: number;
  slotWidth: number;
  bldgHash: number;
}

function sampleCityColumn(relX: number): CityColumnSample {
  const blockW = 24;
  const blockIdx = Math.floor(relX / blockW);
  const inBlock = ((relX % blockW) + blockW) % blockW;
  const bSeed = hashInt(blockIdx * 7919 + 104729);

  let slotIdx = 0;
  let slotStart = 0;
  let slotWidth = blockW;

  if ((bSeed & 3) === 0) {
    const s1 = 10 + ((bSeed >>> 2) % 5); // 10..14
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
    const s1 = 6 + ((bSeed >>> 2) % 4); // 6..9
    const s2 = s1 + 6 + ((bSeed >>> 6) % 4); // 12..18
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
  let baseY = 14 + (bldgHash % 8); // 14..21

  // Keep sky open beneath the crescent moon in the planner window's upper-right pane (relX ~ 0..14).
  if (relX >= 0 && relX <= 14) {
    baseY = Math.max(baseY, 17 + (bldgHash % 4)); // 17..20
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

  const shade = (bldgHash % 3) as 0 | 1 | 2;
  const isEdge = localInBldg === 0 || localInBldg === slotWidth - 1;
  return {
    topY: Math.max(14, Math.min(26, topY)),
    baseY: Math.max(14, Math.min(26, baseY)),
    shade,
    isEdge,
    isSpire,
    localInBldg,
    slotWidth,
    bldgHash,
  };
}

interface RuralColumnSample {
  ridgeY: number;
  treeY: number;
  cottageTopY: number | null;
  cottageHash: number;
}

function sampleRuralColumn(relX: number): RuralColumnSample {
  const ridgeFloat =
    21.8 +
    Math.sin(relX * 0.031 + 0.7) * 2.0 +
    Math.sin(relX * 0.073 - 1.4) * 1.1 +
    Math.sin(relX * 0.014 + 2.2) * 0.8;
  const ridgeY = Math.max(19, Math.min(25, Math.round(ridgeFloat)));

  const treeFloat =
    24.1 +
    Math.sin(relX * 0.055 + 2.1) * 1.1 +
    Math.cos(relX * 0.19 - 0.5) * 0.7;
  const treeCell = Math.floor(relX / 5);
  const treeHash = hashInt(treeCell * 1237 + 43);
  const inTree = ((relX % 5) + 5) % 5;
  let treeBump = 0;
  if ((treeHash % 3) === 0 && (inTree === 1 || inTree === 2 || inTree === 3)) {
    treeBump = inTree === 2 ? 2 : 1;
  } else if ((treeHash % 5) === 1 && inTree === 2) {
    treeBump = 1;
  }
  const treeY = Math.max(21, Math.min(26, Math.round(treeFloat) - treeBump));

  // Occasional low distant cottage/house silhouette in rural stretches.
  const cottageCell = Math.floor(relX / 22);
  const cottageHash = hashInt(cottageCell * 4093 + 89);
  const inCottageCell = ((relX % 22) + 22) % 22;
  let cottageTopY: number | null = null;
  if ((cottageHash % 3) === 0) {
    const cStart = 4 + ((cottageHash >>> 4) % 10);
    const cW = 5;
    if (inCottageCell >= cStart && inCottageCell < cStart + cW) {
      const dx = inCottageCell - cStart;
      const baseRoof = 23 + ((cottageHash >>> 8) % 2); // 23..24
      // Pitched roof center peak
      cottageTopY = dx === 2 ? baseRoof - 1 : baseRoof;
    }
  }

  return {ridgeY, treeY, cottageTopY, cottageHash};
}

function cityHeightAtUrban(cityTopY: number, urban: number): number {
  const ramp = urban >= 0.85 ? 0 : (0.85 - urban) / 0.85;
  return Math.round(cityTopY + ramp * 12);
}

export function panoramaHorizonY(worldPxX: number, map: OfficeMap): number {
  const wx = Math.floor(worldPxX);
  const relX = wx - map.centerFocusCol * map.tileSize;
  const urban = panoramaUrbanFactor(wx, map);
  const rural = sampleRuralColumn(relX);
  const ruralTop = Math.min(
    rural.ridgeY,
    rural.treeY,
    rural.cottageTopY ?? 27,
  );

  if (urban <= 0.05) {
    return Math.max(14, Math.min(27, ruralTop));
  }

  const city = sampleCityColumn(relX);
  if (urban >= 0.85) {
    return Math.max(14, Math.min(27, city.topY));
  }

  // Smoothly lower building height into the lounge foothills across the transition strip.
  const loweredCityY = cityHeightAtUrban(city.topY, urban);
  return Math.max(14, Math.min(27, Math.min(ruralTop, loweredCityY)));
}

const DAY_CITY_PALETTE: readonly {readonly body: string; readonly edge: string; readonly pane: string}[] = [
  {body: '#6883a0', edge: '#7f9bb8', pane: '#97b4cf'},
  {body: '#55708e', edge: '#6b87a6', pane: '#83a0be'},
  {body: '#465e7a', edge: '#5a7391', pane: '#718ca8'},
];

const NIGHT_CITY_PALETTE: readonly {readonly body: string; readonly edge: string}[] = [
  {body: '#142240', edge: '#20345c'},
  {body: '#0f1a33', edge: '#192a4d'},
  {body: '#0a1326', edge: '#142240'},
];

const DAY_CLOUD_SHAPES: readonly (readonly (readonly [number, number, boolean])[])[] = [
  // Fluffy cumulus (9x3)
  [
    [2, 0, false], [3, 0, false], [4, 0, false], [5, 0, false], [6, 0, false],
    [1, 1, false], [2, 1, false], [3, 1, false], [4, 1, false], [5, 1, false], [6, 1, false], [7, 1, false],
    [0, 2, true], [1, 2, true], [2, 2, true], [3, 2, true], [4, 2, true], [5, 2, true], [6, 2, true], [7, 2, true], [8, 2, true],
  ],
  // Wispy elongated cloud (11x2)
  [
    [2, 0, false], [3, 0, false], [4, 0, false], [5, 0, false], [6, 0, false], [7, 0, false], [8, 0, false],
    [0, 1, true], [1, 1, true], [2, 1, true], [3, 1, true], [4, 1, true], [5, 1, true], [6, 1, true], [7, 1, true], [8, 1, true], [9, 1, true], [10, 1, true],
  ],
  // Twin-puff cloud (10x3)
  [
    [1, 0, false], [2, 0, false], [3, 0, false], [6, 0, false], [7, 0, false], [8, 0, false],
    [0, 1, false], [1, 1, false], [2, 1, false], [3, 1, false], [4, 1, false], [5, 1, false], [6, 1, false], [7, 1, false], [8, 1, false], [9, 1, false],
    [1, 2, true], [2, 2, true], [3, 2, true], [4, 2, true], [5, 2, true], [6, 2, true], [7, 2, true], [8, 2, true],
  ],
];

function drawWindowSkyBand(
  ctx: CanvasRenderingContext2D,
  drawX: number,
  drawY: number,
  glass: WindowGlassRect,
  theme: OfficeTheme,
): void {
  const bands: readonly (readonly [number, number, string])[] =
    theme === 'dark'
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
  for (const [yStart, h, color] of bands) {
    const top = Math.max(glass.y, yStart);
    const bottom = Math.min(glassBottom, yStart + h);
    if (bottom <= top) continue;
    ctx.fillStyle = color;
    ctx.fillRect(drawX + glass.x, drawY + top, glass.w, bottom - top);
  }
}

function drawDayClouds(
  ctx: CanvasRenderingContext2D,
  winWorldX: number,
  drawX: number,
  drawY: number,
  glass: WindowGlassRect,
  map: OfficeMap,
): void {
  const centerPx = map.centerFocusCol * map.tileSize;
  const relStart = winWorldX + glass.x - centerPx;
  const relEnd = relStart + glass.w;
  const cellW = 40;
  const cMin = Math.floor((relStart - 12) / cellW);
  const cMax = Math.floor((relEnd + 12) / cellW);

  for (let cell = cMin; cell <= cMax; cell++) {
    const ch = hashInt(cell * 131 + 19);
    if ((ch % 4) === 0) continue;
    const cloudRelX = cell * cellW + 3 + ((ch >>> 4) % 22);
    const cloudY = 5 + ((ch >>> 10) % 5); // 5..9
    const shape = DAY_CLOUD_SHAPES[(ch >>> 16) % DAY_CLOUD_SHAPES.length];

    for (const [dx, dy, isShade] of shape) {
      const worldX = centerPx + cloudRelX + dx;
      const lx = worldX - winWorldX;
      const ly = cloudY + dy;
      if (!isInsideGlassRect(lx, ly, glass)) continue;
      if (ly >= panoramaHorizonY(worldX, map) - 1) continue;
      ctx.fillStyle = isShade ? '#cfe9fa' : '#f8fcff';
      ctx.fillRect(drawX + lx, drawY + ly, 1, 1);
    }
  }
}

function drawMoonInWindow(
  ctx: CanvasRenderingContext2D,
  drawX: number,
  drawY: number,
  glass: WindowGlassRect,
): void {
  // Subtle halo in the upper-right sky area [19..26, 5..11]
  const haloPixels: readonly (readonly [number, number, string])[] = [
    [20, 5, 'rgba(224, 242, 254, 0.14)'], [21, 5, 'rgba(224, 242, 254, 0.22)'], [22, 5, 'rgba(224, 242, 254, 0.24)'],
    [23, 5, 'rgba(224, 242, 254, 0.20)'], [24, 5, 'rgba(224, 242, 254, 0.14)'],
    [19, 6, 'rgba(224, 242, 254, 0.14)'], [20, 6, 'rgba(254, 249, 195, 0.24)'], [25, 6, 'rgba(224, 242, 254, 0.12)'],
    [19, 7, 'rgba(224, 242, 254, 0.18)'], [20, 7, 'rgba(254, 249, 195, 0.26)'], [25, 7, 'rgba(224, 242, 254, 0.14)'],
    [19, 8, 'rgba(224, 242, 254, 0.18)'], [20, 8, 'rgba(254, 249, 195, 0.26)'], [26, 8, 'rgba(224, 242, 254, 0.12)'],
    [19, 9, 'rgba(224, 242, 254, 0.14)'], [20, 9, 'rgba(254, 249, 195, 0.24)'], [26, 9, 'rgba(224, 242, 254, 0.14)'],
    [20, 10, 'rgba(224, 242, 254, 0.18)'], [25, 10, 'rgba(254, 249, 195, 0.22)'], [26, 10, 'rgba(224, 242, 254, 0.12)'],
    [21, 11, 'rgba(224, 242, 254, 0.20)'], [22, 11, 'rgba(224, 242, 254, 0.24)'], [23, 11, 'rgba(224, 242, 254, 0.22)'],
    [24, 11, 'rgba(224, 242, 254, 0.18)'], [25, 11, 'rgba(224, 242, 254, 0.12)'],
  ];
  for (const [lx, ly, color] of haloPixels) {
    if (!isInsideGlassRect(lx, ly, glass)) continue;
    ctx.fillStyle = color;
    ctx.fillRect(drawX + lx, drawY + ly, 1, 1);
  }

  // Crisp 5x5 pixel crescent moon at localX 21..25, localY 6..10
  const crescentPixels: readonly (readonly [number, number, string])[] = [
    [22, 6, '#fef9c3'], [23, 6, '#fde68a'],
    [21, 7, '#fffbeb'], [22, 7, '#fef9c3'],
    [21, 8, '#fffbeb'], [22, 8, '#fef9c3'],
    [21, 9, '#fef9c3'], [22, 9, '#fffbeb'], [23, 9, '#fef9c3'], [25, 9, '#fde68a'],
    [22, 10, '#fde68a'], [23, 10, '#fef9c3'], [24, 10, '#fde68a'],
  ];
  for (const [lx, ly, color] of crescentPixels) {
    if (!isInsideGlassRect(lx, ly, glass)) continue;
    ctx.fillStyle = color;
    ctx.fillRect(drawX + lx, drawY + ly, 1, 1);
  }
}

function drawWindowGlassSheen(
  ctx: CanvasRenderingContext2D,
  drawX: number,
  drawY: number,
  glass: WindowGlassRect,
  theme: OfficeTheme,
  avoidMoon: boolean,
): void {
  const pal = getWindowFramePalette(theme);
  const startY = glass.y + 1;
  const endY = glass.y + glass.h - 1;
  const maxX = glass.x + glass.w;

  // Restrained modern diagonal glass reflection across the single pane:
  // primary 2px diagonal highlight band + secondary 1px faint companion band.
  for (let ly = startY; ly < endY; ly++) {
    const dy = ly - startY;
    const primaryX = glass.x + 12 - Math.floor(dy * 0.55);
    for (let dx = 0; dx < 2; dx++) {
      const lx = primaryX + dx;
      if (lx < glass.x + 1 || lx >= maxX - 1) continue;
      if (avoidMoon && isInsideMoonZone(lx, ly)) continue;
      ctx.fillStyle = pal.glassSheenPrimary;
      ctx.fillRect(drawX + lx, drawY + ly, 1, 1);
    }

    const softX = primaryX + 4;
    if (softX >= glass.x + 1 && softX < maxX - 1 && (!avoidMoon || !isInsideMoonZone(softX, ly))) {
      ctx.fillStyle = pal.glassSheenSoft;
      ctx.fillRect(drawX + softX, drawY + ly, 1, 1);
    }
  }
}

function drawWindowFrame(
  ctx: CanvasRenderingContext2D,
  drawX: number,
  drawY: number,
  fullW: number,
  fullH: number,
  glass: WindowGlassRect,
  adj: WindowAdjacency,
  theme: OfficeTheme,
): void {
  const pal = getWindowFramePalette(theme);
  const leftOuter = adj.left ? 0 : 1;
  const rightOuter = adj.right ? 0 : 1;
  const innerSpanX = leftOuter;
  const innerSpanW = Math.max(1, fullW - leftOuter - rightOuter);

  // Top 2px slim charcoal aluminum header (y=0 outer, y=1 inner)
  ctx.fillStyle = pal.frameOuter;
  ctx.fillRect(drawX, drawY, fullW, 1);
  ctx.fillStyle = pal.frameInner;
  ctx.fillRect(drawX + innerSpanX, drawY + 1, innerSpanW, 1);

  // Bottom 1px slim interior sill (y=fullH-3, i.e. y=29) + 2px aluminum footer (y=30..31)
  const sillLeft = adj.left ? 0 : 2;
  const sillRight = adj.right ? fullW : fullW - 2;
  ctx.fillStyle = pal.sillTop;
  ctx.fillRect(drawX + sillLeft, drawY + fullH - 3, Math.max(1, sillRight - sillLeft), 1);
  ctx.fillStyle = pal.frameInner;
  ctx.fillRect(drawX + innerSpanX, drawY + fullH - 2, innerSpanW, 1);
  ctx.fillStyle = pal.frameOuter;
  ctx.fillRect(drawX, drawY + fullH - 1, fullW, 1);

  // Left outer 2px aluminum jamb (omitted when joined with a left neighbor)
  if (!adj.left) {
    ctx.fillStyle = pal.frameOuter;
    ctx.fillRect(drawX, drawY, 1, fullH);
    ctx.fillStyle = pal.frameInner;
    ctx.fillRect(drawX + 1, drawY + 1, 1, fullH - 2);
  }

  // Right outer 2px aluminum jamb, OR 1px architectural vertical seam when joined on the right
  if (!adj.right) {
    ctx.fillStyle = pal.frameOuter;
    ctx.fillRect(drawX + fullW - 1, drawY, 1, fullH);
    ctx.fillStyle = pal.frameInner;
    ctx.fillRect(drawX + fullW - 2, drawY + 1, 1, fullH - 2);
  } else {
    ctx.fillStyle = pal.mullionSeam;
    ctx.fillRect(drawX + fullW - 1, drawY + glass.y, 1, glass.h);
  }

  // 1px recessed inner-top overhang shadow across the top edge of the glass
  ctx.fillStyle = pal.innerTopShadow;
  ctx.fillRect(drawX + glass.x, drawY + glass.y, glass.w, 1);
}

function drawPanoramicWindow(
  ctx: CanvasRenderingContext2D,
  item: FurniturePlacement,
  map: OfficeMap,
  theme: OfficeTheme,
): void {
  const ts = map.tileSize;
  const drawX = item.col * ts;
  const drawY = item.row * ts;
  const fullW = item.w * ts;
  const fullH = item.h * ts;
  const winWorldX = item.col * ts;
  const centerPx = map.centerFocusCol * ts;
  const dark = theme === 'dark';
  const adj = getWindowAdjacency(item, map);
  const glass = getWindowGlassRect(item, map);
  const moonWin = dark && isMoonWindow(item, map);

  // 1. Sky gradient across the full single-pane glass area
  drawWindowSkyBand(ctx, drawX, drawY, glass, theme);

  // 2. Static sky details: day world-space clouds OR unique night crescent moon
  if (!dark) {
    drawDayClouds(ctx, winWorldX, drawX, drawY, glass, map);
  } else if (moonWin) {
    drawMoonInWindow(ctx, drawX, drawY, glass);
  }

  // 3. Column-by-column unified-horizon panorama across the full single glass pane
  const lxEnd = glass.x + glass.w;
  const lyEnd = glass.y + glass.h;
  for (let lx = glass.x; lx < lxEnd; lx++) {
    const worldX = winWorldX + lx;
    const relX = worldX - centerPx;
    const urban = panoramaUrbanFactor(worldX, map);
    const rural = sampleRuralColumn(relX);
    const city = sampleCityColumn(relX);
    const horizonY = panoramaHorizonY(worldX, map);
    const cityDrawTop = cityHeightAtUrban(city.topY, urban);
    const cityDrawBase = cityHeightAtUrban(city.baseY, urban);
    const hasCityHere = urban > 0.05 && cityDrawTop < lyEnd;

    for (let ly = glass.y; ly < lyEnd; ly++) {
      if (ly < horizonY) continue;

      let color: string | null = null;

      // Distant hill layer behind transition/rural scenes
      if (urban < 0.85 && ly >= rural.ridgeY) {
        color = dark ? '#101d3b' : ly === rural.ridgeY ? '#85b0be' : '#6c98a8';
      }

      // Urban / transitional town building silhouette
      if (hasCityHere && ly >= cityDrawTop) {
        if (dark) {
          const pal = NIGHT_CITY_PALETTE[city.shade];
          color = ly === cityDrawTop || (city.isEdge && !city.isSpire) ? pal.edge : pal.body;
          // Static sparse warm yellow lit windows inside building facade
          if (
            !city.isSpire &&
            !city.isEdge &&
            ly >= cityDrawBase + 2 &&
            ly <= lyEnd - 2 &&
            ((ly - cityDrawBase) % 2 === 0) &&
            ((city.localInBldg % 2) === 1)
          ) {
            const winHash = hashInt(worldX * 97 + ly * 31 + city.bldgHash);
            if ((winHash % 100) < 22) {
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
            ((ly - cityDrawBase) % 2 === 0) &&
            ((city.localInBldg % 2) === 1)
          ) {
            const winHash = hashInt(worldX * 97 + ly * 31 + city.bldgHash);
            if ((winHash % 100) < 42) {
              color = pal.pane;
            }
          }
        }
      }

      // Foreground rural cottage & tree silhouettes in lounge zones
      if (urban <= 0.45) {
        if (rural.cottageTopY !== null && ly >= rural.cottageTopY) {
          if (dark) {
            color = ly === rural.cottageTopY ? '#1a2744' : '#0c1529';
            if (ly === rural.cottageTopY + 2 && ((rural.cottageHash + worldX) % 3 === 0)) {
              color = '#fbbf24';
            }
          } else {
            color = ly === rural.cottageTopY ? '#8b5e4b' : '#b7a99a';
          }
        }
        if (ly >= rural.treeY) {
          if (dark) {
            color = ly === rural.treeY ? '#0e1d36' : '#091224';
          } else {
            color = ly === rural.treeY ? '#5f8f78' : ly === rural.treeY + 1 ? '#4a7763' : '#3a6251';
          }
        }
      }

      if (color) {
        ctx.fillStyle = color;
        ctx.fillRect(drawX + lx, drawY + ly, 1, 1);
      }
    }
  }

  // 4. Restrained diagonal single-pane glass reflection
  drawWindowGlassSheen(ctx, drawX, drawY, glass, theme, moonWin);

  // 5. Slim charcoal aluminum window frame (auto-merges adjacent horizontal windows into a 1px seam)
  drawWindowFrame(ctx, drawX, drawY, fullW, fullH, glass, adj, theme);
}

function workerColorOf(worker: string | null): string {
  if (!worker) return DEFAULT_WORKER_COLOR;
  const key = worker.toLowerCase();
  if (WORKER_COLORS[key]) return WORKER_COLORS[key];
  for (const [k, color] of Object.entries(WORKER_COLORS)) {
    if (key.includes(k)) return color;
  }
  return DEFAULT_WORKER_COLOR;
}

function isRunningStatus(status: string): boolean {
  const s = (status || '').toLowerCase();
  return s === 'running' || s === 'in_progress' || s === 'started' || s === 'active';
}

function isNeedsInputStatus(status: string): boolean {
  return (status || '').toLowerCase() === 'needs_input';
}

function isWallMounted(item: FurniturePlacement): boolean {
  return WALL_MOUNTED_ASSETS.has(item.asset);
}

function seatMonitorActive(agent: AgentEntity | null): boolean {
  if (!agent) return false;
  if (isRunningStatus(agent.status) || isNeedsInputStatus(agent.status)) return true;
  return agent.source === 'external' && agent.externalSession?.activity_state === 'active';
}

function seatMonitorPretend(agent: AgentEntity | null): boolean {
  return Boolean(agent && agent.action === 'pretend_work');
}

function isDispatcherTaskAgent(agent: AgentEntity): boolean {
  return agent.source === 'dispatcher' || Boolean(agent.runId && agent.taskId);
}

function hasMixedRuns(agents: Iterable<AgentEntity>): boolean {
  let sawCurrent = false;
  let sawOther = false;
  for (const agent of agents) {
    if (!isDispatcherTaskAgent(agent)) continue;
    if (agent.isCurrentRun) sawCurrent = true;
    else sawOther = true;
    if (sawCurrent && sawOther) return true;
  }
  return false;
}

function agentAccent(agent: AgentEntity): string {
  if (agent.source === 'external' && agent.externalSession) {
    return CLIENT_ACCENTS[agent.externalSession.client] ?? workerColorOf(agent.worker);
  }
  return workerColorOf(agent.worker);
}

function carpetAutotileMask(map: OfficeMap, row: number, col: number, kind: OfficeCarpetKind): number {
  let mask = 0;
  if (map.carpetGrid[row - 1]?.[col] === kind) mask |= 1;
  if (map.carpetGrid[row]?.[col + 1] === kind) mask |= 2;
  if (map.carpetGrid[row + 1]?.[col] === kind) mask |= 4;
  if (map.carpetGrid[row]?.[col - 1] === kind) mask |= 8;
  return mask;
}

function findSupport(item: FurniturePlacement, map: OfficeMap): FurniturePlacement | null {
  for (const other of map.furniture) {
    if (other.id === item.id || !SUPPORT_ASSETS.has(other.asset)) continue;
    if (
      item.col >= other.col &&
      item.col < other.col + other.w &&
      item.row >= other.row &&
      item.row < other.row + other.h
    ) {
      return other;
    }
  }
  return null;
}

/**
 * Default desk lamp art faces left (shade on the left, base on the right), which points
 * inward when placed on the right side of a desk. Flip horizontally when placed on the left
 * half of its supporting desk so the lamp shade always points toward the center of the desk.
 */
export function isDeskLampFlipped(item: FurniturePlacement, map: OfficeMap): boolean {
  if (!isDeskLampAsset(item.asset)) return false;
  const support = findSupport(item, map);
  if (!support) return false;
  return item.col + item.w / 2 < support.col + support.w / 2;
}

/**
 * Side-facing lounge seating sprites (`SOFA_SIDE`, `WOODEN_CHAIR_SIDE`, `CUSHIONED_CHAIR_SIDE`)
 * face right by default (backrest on the left). Flip horizontally when placed to the right of
 * a table so the seat faces inward toward the table.
 */
export function isSideSeatingFlipped(item: FurniturePlacement, map: OfficeMap): boolean {
  if (
    item.asset !== 'SOFA_SIDE' &&
    item.asset !== 'WOODEN_CHAIR_SIDE' &&
    item.asset !== 'CUSHIONED_CHAIR_SIDE'
  ) {
    return false;
  }
  const hasAdjacentSupport = (col: number): boolean =>
    map.furniture.some(
      (other) =>
        other.id !== item.id &&
        SUPPORT_ASSETS.has(other.asset) &&
        col >= other.col &&
        col < other.col + other.w &&
        item.row < other.row + other.h &&
        item.row + item.h > other.row,
    );
  return hasAdjacentSupport(item.col - 1) && !hasAdjacentSupport(item.col + item.w);
}

function paintRadial(
  ctx: CanvasRenderingContext2D,
  cx: number,
  cy: number,
  radius: number,
  stops: readonly (readonly [number, string])[],
): void {
  const grad = ctx.createRadialGradient(cx, cy, 2, cx, cy, radius);
  for (const [offset, color] of stops) grad.addColorStop(offset, color);
  ctx.fillStyle = grad;
  ctx.beginPath();
  ctx.arc(cx, cy, radius, 0, Math.PI * 2);
  ctx.fill();
}

function paintEllipticalRadial(
  ctx: CanvasRenderingContext2D,
  cx: number,
  cy: number,
  rx: number,
  ry: number,
  stops: readonly (readonly [number, string])[],
): void {
  const radius = Math.max(2, rx);
  const scaleY = ry / radius;
  ctx.save();
  ctx.translate(cx, cy);
  ctx.scale(1, scaleY);
  const grad = ctx.createRadialGradient(0, 0, 2, 0, 0, radius);
  for (const [offset, color] of stops) grad.addColorStop(offset, color);
  ctx.fillStyle = grad;
  ctx.beginPath();
  ctx.arc(0, 0, radius, 0, Math.PI * 2);
  ctx.fill();
  ctx.restore();
}

/** Bounded measureText cache. Keyed by font + text; oldest entry drops at the cap. */
const TEXT_MEASURE_LIMIT = 256;
const textMeasureCache = new Map<string, number>();

function measureTextWidth(ctx: CanvasRenderingContext2D, font: string, text: string): number {
  const key = `${font}\0${text}`;
  const cached = textMeasureCache.get(key);
  if (cached !== undefined) {
    textMeasureCache.delete(key);
    textMeasureCache.set(key, cached);
    return cached;
  }
  const width = Math.ceil(ctx.measureText(text).width);
  textMeasureCache.set(key, width);
  if (textMeasureCache.size > TEXT_MEASURE_LIMIT) {
    const oldest = textMeasureCache.keys().next().value;
    if (oldest !== undefined) textMeasureCache.delete(oldest);
  }
  return width;
}

interface CachedCanvas {
  key: string;
  canvas: HTMLCanvasElement;
}

let staticBackdrop: CachedCanvas | null = null;
let staticNightGlows: CachedCanvas | null = null;
let pcGlowSprite: HTMLCanvasElement | null = null;

function backdropCacheKey(map: OfficeMap, theme: OfficeTheme): string {
  return `${map.layoutSignature}|${map.cols}x${map.rows}x${map.tileSize}|${theme}`;
}

function ensureStaticBackdrop(
  map: OfficeMap,
  atlas: OfficeImageAtlas,
  theme: OfficeTheme,
): HTMLCanvasElement | null {
  if (typeof document === 'undefined') return null;
  const key = backdropCacheKey(map, theme);
  if (staticBackdrop?.key === key) return staticBackdrop.canvas;
  const canvas = document.createElement('canvas');
  canvas.width = Math.max(1, map.cols * map.tileSize);
  canvas.height = Math.max(1, map.rows * map.tileSize);
  const off = canvas.getContext('2d');
  if (!off) return null;
  off.imageSmoothingEnabled = false;
  drawFloorsCarpetsWalls(off, map, atlas, theme);
  staticBackdrop = {key, canvas};
  return canvas;
}

function getPcGlowSprite(): HTMLCanvasElement | null {
  if (typeof document === 'undefined') return null;
  if (pcGlowSprite) return pcGlowSprite;
  const canvas = document.createElement('canvas');
  canvas.width = 56;
  canvas.height = 56;
  const off = canvas.getContext('2d');
  if (!off) return null;
  const grad = off.createRadialGradient(28, 28, 2, 28, 28, 28);
  grad.addColorStop(0, 'rgba(125, 211, 252, 0.24)');
  grad.addColorStop(0.55, 'rgba(253, 224, 150, 0.10)');
  grad.addColorStop(1, 'rgba(0, 0, 0, 0)');
  off.fillStyle = grad;
  off.beginPath();
  off.arc(28, 28, 28, 0, Math.PI * 2);
  off.fill();
  pcGlowSprite = canvas;
  return canvas;
}

function ensureStaticNightGlows(map: OfficeMap): HTMLCanvasElement | null {
  if (typeof document === 'undefined') return null;
  const key = `${map.layoutSignature}|${map.cols}x${map.rows}x${map.tileSize}`;
  if (staticNightGlows?.key === key) return staticNightGlows.canvas;
  const ts = map.tileSize;
  const canvas = document.createElement('canvas');
  canvas.width = Math.max(1, map.cols * ts);
  canvas.height = Math.max(1, map.rows * ts);
  const off = canvas.getContext('2d');
  if (!off) return null;
  off.globalCompositeOperation = 'lighter';

  const wb = map.furniture.find((item) => item.asset === 'WHITEBOARD');
  if (wb) {
    const cx = (wb.col + wb.w / 2) * ts;
    const cy = (wb.row + wb.h / 2) * ts + 6;
    const grad = off.createRadialGradient(cx, cy, 3, cx, cy, 34);
    grad.addColorStop(0, 'rgba(254, 243, 199, 0.18)');
    grad.addColorStop(1, 'rgba(0, 0, 0, 0)');
    off.fillStyle = grad;
    off.beginPath();
    off.arc(cx, cy, 34, 0, Math.PI * 2);
    off.fill();
  }

  const planner = map.plannerOfficeSpan;
  if (planner && planner.maxCol >= planner.minCol) {
    const cx = ((planner.minCol + planner.maxCol + 1) / 2) * ts;
    const cy = 2.8 * ts;
    const radius = ((planner.maxCol - planner.minCol + 1) * ts) / 2 + 18;
    paintRadial(off, cx, cy, radius, [
      [0, 'rgba(251, 191, 36, 0.20)'],
      [0.55, 'rgba(245, 158, 11, 0.08)'],
      [1, 'rgba(0, 0, 0, 0)'],
    ]);
  }

  for (const item of map.furniture) {
    const cx = (item.col + item.w / 2) * ts;
    const cy = (item.row + item.h / 2) * ts;
    if (item.asset === 'POOL_TABLE') {
      // Warm vintage green-shade billiard pendant glow centered over the 4x2 pool table.
      paintEllipticalRadial(off, cx, cy, 46, 28, [
        [0, 'rgba(255, 214, 132, 0.34)'],
        [0.55, 'rgba(245, 184, 88, 0.14)'],
        [1, 'rgba(0, 0, 0, 0)'],
      ]);
    } else if (item.asset === 'WALL_TV_PS5') {
      // Cool-blue PS5 big-screen TV ambient wash.
      paintEllipticalRadial(off, cx, (item.row + item.h) * ts + 4, 38, 24, [
        [0, 'rgba(110, 195, 255, 0.26)'],
        [0.55, 'rgba(56, 189, 248, 0.11)'],
        [1, 'rgba(0, 0, 0, 0)'],
      ]);
    } else if (item.asset === 'TV_CONSOLE_PS5') {
      // Subtle PlayStation blue LED glow around the upright PS5 console.
      paintRadial(off, (item.col + item.w) * ts - 10, cy, 20, [
        [0, 'rgba(110, 195, 255, 0.20)'],
        [0.55, 'rgba(56, 189, 248, 0.08)'],
        [1, 'rgba(0, 0, 0, 0)'],
      ]);
    } else if (item.asset === 'WALL_TV_MEETING') {
      // Soft cool conference TV screen glow.
      paintEllipticalRadial(off, cx, (item.row + item.h) * ts + 2, 28, 20, [
        [0, 'rgba(150, 205, 255, 0.20)'],
        [0.55, 'rgba(125, 185, 245, 0.08)'],
        [1, 'rgba(0, 0, 0, 0)'],
      ]);
    } else if (item.asset === 'COFFEE_MACHINE') {
      // Warm coffee bar pantry glow.
      paintRadial(off, cx, cy + 4, 32, [
        [0, 'rgba(255, 196, 118, 0.20)'],
        [0.55, 'rgba(245, 168, 86, 0.08)'],
        [1, 'rgba(0, 0, 0, 0)'],
      ]);
    } else if (item.asset === 'ARCADE') {
      paintRadial(off, cx, cy, 30, [
        [0, 'rgba(168, 85, 247, 0.18)'],
        [0.5, 'rgba(34, 211, 238, 0.10)'],
        [1, 'rgba(0, 0, 0, 0)'],
      ]);
    } else if (item.asset === 'SOFA_FRONT') {
      paintRadial(off, cx, cy + 2, 28, [
        [0, 'rgba(251, 191, 36, 0.18)'],
        [0.6, 'rgba(245, 158, 11, 0.07)'],
        [1, 'rgba(0, 0, 0, 0)'],
      ]);
    } else if (item.asset === 'SERVER_RACK') {
      paintRadial(off, cx, cy, 32, [
        [0, 'rgba(52, 211, 153, 0.22)'],
        [0.55, 'rgba(34, 211, 238, 0.10)'],
        [1, 'rgba(0, 0, 0, 0)'],
      ]);
    } else if (item.asset === 'WINDOW_DAY' || item.asset === 'WINDOW_NIGHT') {
      const winX = (item.col + item.w / 2) * ts;
      const winY = (item.row + item.h + 1.3) * ts;
      if (isMoonWindow(item, map)) {
        paintRadial(off, winX, winY, 34, [
          [0, 'rgba(186, 230, 253, 0.22)'],
          [0.55, 'rgba(125, 211, 252, 0.08)'],
          [1, 'rgba(0, 0, 0, 0)'],
        ]);
      } else {
        paintRadial(off, winX, winY, 22, [
          [0, 'rgba(148, 197, 253, 0.06)'],
          [1, 'rgba(0, 0, 0, 0)'],
        ]);
      }
    }
  }

  staticNightGlows = {key, canvas};
  return canvas;
}

type StatusBucket = 'running' | 'needs_input' | 'completed' | 'failed' | 'queued';

function agentStatusBucket(status: string): StatusBucket {
  const s = (status || '').toLowerCase();
  if (s === 'running' || s === 'in_progress' || s === 'started' || s === 'active') return 'running';
  if (s === 'needs_input') return 'needs_input';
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

function isScriptSpotlight(agent: AgentEntity): boolean {
  return (
    agent.scriptLock === 'handoff' ||
    agent.scriptLock === 'rescue' ||
    agent.action === 'handoff_walk' ||
    agent.action === 'handoff_give' ||
    agent.action === 'rescue_run' ||
    agent.action === 'wait_lock'
  );
}

/** Full bubble + nameplate. Lounge queued/completed stay compact until hover, select, or active social/drag. */
function agentShowsFullChrome(agent: AgentEntity, isSelected: boolean, isHovered: boolean): boolean {
  if (isSelected || isHovered) return true;
  if (agent.action === 'needs_input' || agent.bubble?.kind === 'needs_input') return true;
  if (agent.source === 'external' && agent.externalSession?.activity_state === 'active') return true;
  if (agent.action === 'dragged' || agent.action === 'social_chat' || agent.action === 'social_rps') return true;
  if (
    agent.bubble &&
    (agent.bubble.kind === 'social' ||
      agent.bubble.kind === 'rps' ||
      agent.bubble.kind === 'drag' ||
      agent.bubble.kind === 'heart')
  ) {
    return true;
  }
  const bucket = agentStatusBucket(agent.status);
  if (bucket === 'running' || bucket === 'needs_input' || bucket === 'failed') return true;
  return isScriptSpotlight(agent);
}

function posMod(n: number, m: number): number {
  return ((n % m) + m) % m;
}

/**
 * Deterministic world-space staggered horizontal wood planks (4px plank height).
 * Works seamlessly for negative/out-of-bounds columns used by `drawSideExtensions`.
 */
function drawWoodPlankTile(
  ctx: CanvasRenderingContext2D,
  col: number,
  row: number,
  ts: number,
  palette: WoodFloorPalette,
): void {
  const tileX = col * ts;
  const tileY = row * ts;
  const plankH = 4;

  for (let localY = 0; localY < ts; localY += plankH) {
    const wy = tileY + localY;
    const h = Math.min(plankH, ts - localY);
    const bodyH = Math.max(1, h - 1);
    const plankRow = Math.floor(wy / plankH);
    const span = 26 + (hashInt(plankRow * 53 + 7) % 7); // 26..32px breaks 16px tile periodicity
    const phase = hashInt(plankRow * 131 + 29) % span;

    let cursor = 0;
    while (cursor < ts) {
      const wx = tileX + cursor;
      const shifted = wx + phase;
      const plankIdx = Math.floor(shifted / span);
      const inPlank = posMod(shifted, span);
      const segW = Math.min(ts - cursor, span - inPlank);

      const plankHash = hashInt(plankRow * 7919 + plankIdx * 104729 + 17);
      const shadeIdx = plankHash & 3;
      ctx.fillStyle = palette.planks[shadeIdx];
      ctx.fillRect(wx, wy, segW, bodyH);

      // Subtle deterministic wood grain streaks inside the plank body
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

      // 1px vertical plank end-joint seam when a plank starts inside this tile
      if (inPlank === 0) {
        ctx.fillStyle = palette.seam;
        ctx.fillRect(wx, wy, 1, bodyH);
      }

      cursor += segW;
    }

    // 1px soft horizontal plank seam at bottom of each 4px plank strip
    if (h >= 2) {
      ctx.fillStyle = palette.seam;
      ctx.fillRect(tileX, wy + h - 1, ts, 1);
    }
  }
}

/**
 * Deterministic pixel-level 4x8 dark walnut herringbone parquet for the planner office.
 * Uses a 4-class diagonal tiling on 4x4 subcells: (gx + gy) mod 4 -> 0/1 horizontal 8x4, 2/3 vertical 4x8.
 */
function drawHerringboneTile(
  ctx: CanvasRenderingContext2D,
  col: number,
  row: number,
  ts: number,
  palette: WoodFloorPalette,
): void {
  const tileX = col * ts;
  const tileY = row * ts;
  const unit = 4;

  for (let ly = 0; ly < ts; ly += unit) {
    const wy = tileY + ly;
    const gy = Math.floor(wy / unit);
    const cellH = Math.min(unit, ts - ly);
    for (let lx = 0; lx < ts; lx += unit) {
      const wx = tileX + lx;
      const gx = Math.floor(wx / unit);
      const cellW = Math.min(unit, ts - lx);
      const d = posMod(gx + gy, 4);

      if (d === 0 || d === 1) {
        // Horizontal 8x4 walnut plank (left half d=0, right half d=1)
        const boardGx = d === 0 ? gx : gx - 1;
        const h = hashInt(boardGx * 3571 + gy * 977 + 31);
        const shadeIdx = h & 1; // lighter half of walnut range catches light across grain
        ctx.fillStyle = palette.planks[shadeIdx];
        ctx.fillRect(wx, wy, cellW, cellH);

        // Subtle horizontal grain streak
        if (cellW >= 3 && cellH >= 3) {
          ctx.fillStyle = d === 0 ? palette.highlight : palette.grain;
          ctx.fillRect(wx + (d === 0 ? 1 : 0), wy + 1, Math.min(2, cellW - 1), 1);
        }

        // Bottom horizontal seam on all horizontal planks; right vertical end-seam on right half
        ctx.fillStyle = palette.seam;
        ctx.fillRect(wx, wy + cellH - 1, cellW, 1);
        if (d === 1) {
          ctx.fillRect(wx + cellW - 1, wy, 1, cellH);
        }
      } else {
        // Vertical 4x8 walnut plank (top half d=2, bottom half d=3)
        const boardGy = d === 2 ? gy : gy - 1;
        const h = hashInt(gx * 3571 + boardGy * 977 + 73);
        const shadeIdx = 2 + (h & 1); // deeper half of walnut range for natural herringbone sheen contrast
        ctx.fillStyle = palette.planks[shadeIdx];
        ctx.fillRect(wx, wy, cellW, cellH);

        // Subtle vertical grain streak
        if (cellW >= 3 && cellH >= 3) {
          ctx.fillStyle = d === 2 ? palette.planks[1] : palette.grain;
          ctx.fillRect(wx + 1, wy + (d === 2 ? 1 : 0), 1, Math.min(2, cellH - 1));
        }

        // Right vertical seam on all vertical planks; bottom horizontal end-seam on bottom half
        ctx.fillStyle = palette.seam;
        ctx.fillRect(wx + cellW - 1, wy, 1, cellH);
        if (d === 3) {
          ctx.fillRect(wx, wy + cellH - 1, cellW, 1);
        }
      }
    }
  }
}

function drawFloorTile(
  ctx: CanvasRenderingContext2D,
  col: number,
  row: number,
  ts: number,
  kind: OfficeFloorKind,
  theme: OfficeTheme,
): void {
  const family = resolveWoodFloorFamily(kind);
  const palette = FLOOR_WOOD_PALETTES[theme][family];
  if (family === 'walnut') {
    drawHerringboneTile(ctx, col, row, ts, palette);
  } else {
    drawWoodPlankTile(ctx, col, row, ts, palette);
  }
}

/**
 * Woven area rug tile driven by autotile connectivity mask:
 * pixel weave texture, double-line inner decorative frame, 1px spaced side fringes, and 1px bottom drop shadow.
 */
function drawWovenCarpetTile(
  ctx: CanvasRenderingContext2D,
  col: number,
  row: number,
  ts: number,
  kind: OfficeCarpetKind,
  mask: number,
  theme: OfficeTheme,
): void {
  const palette = CARPET_RUG_PALETTES[theme][kind];
  const x = col * ts;
  const y = row * ts;
  const hasTop = (mask & 1) !== 0;
  const hasRight = (mask & 2) !== 0;
  const hasBottom = (mask & 4) !== 0;
  const hasLeft = (mask & 8) !== 0;

  // Leave 1px margin along outer edges so fringes and bottom drop shadow sit cleanly over the wood planks.
  const left = hasLeft ? x : x + 1;
  const right = hasRight ? x + ts : x + ts - 1;
  const top = hasTop ? y : y + 1;
  const bottom = hasBottom ? y + ts : y + ts - 1;
  const bodyW = right - left;
  const bodyH = bottom - top;
  if (bodyW <= 0 || bodyH <= 0) return;

  // 1. Base woven body
  ctx.fillStyle = palette.base;
  ctx.fillRect(left, top, bodyW, bodyH);

  // 2. Subtle pixel weave texture (2px checkerboard micro-stitching)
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

  // 3. 1px outer hem along exposed rug boundaries
  ctx.fillStyle = palette.outerEdge;
  if (!hasTop) ctx.fillRect(left, top, bodyW, 1);
  if (!hasBottom) ctx.fillRect(left, bottom - 1, bodyW, 1);
  if (!hasLeft) ctx.fillRect(left, top, 1, bodyH);
  if (!hasRight) ctx.fillRect(right - 1, top, 1, bodyH);

  // 4. Double-line decorative inner border (inset 2px and 3px from rug body edge)
  const outerInset = 2;
  const innerInset = 3;
  const oLeft = hasLeft ? x : left + outerInset;
  const oRight = hasRight ? x + ts : right - outerInset;
  const oTop = hasTop ? y : top + outerInset;
  const oBottom = hasBottom ? y + ts : bottom - outerInset;

  ctx.fillStyle = palette.trimOuter;
  if (!hasTop && oRight > oLeft) ctx.fillRect(oLeft, top + outerInset, oRight - oLeft, 1);
  if (!hasBottom && oRight > oLeft) ctx.fillRect(oLeft, bottom - 1 - outerInset, oRight - oLeft, 1);
  if (!hasLeft && oBottom > oTop) ctx.fillRect(left + outerInset, oTop, 1, oBottom - oTop);
  if (!hasRight && oBottom > oTop) ctx.fillRect(right - 1 - outerInset, oTop, 1, oBottom - oTop);

  const iLeft = hasLeft ? x : left + innerInset;
  const iRight = hasRight ? x + ts : right - innerInset;
  const iTop = hasTop ? y : top + innerInset;
  const iBottom = hasBottom ? y + ts : bottom - innerInset;

  ctx.fillStyle = palette.trimInner;
  if (!hasTop && iRight > iLeft) ctx.fillRect(iLeft, top + innerInset, iRight - iLeft, 1);
  if (!hasBottom && iRight > iLeft) ctx.fillRect(iLeft, bottom - 1 - innerInset, iRight - iLeft, 1);
  if (!hasLeft && iBottom > iTop) ctx.fillRect(left + innerInset, iTop, 1, iBottom - iTop);
  if (!hasRight && iBottom > iTop) ctx.fillRect(right - 1 - innerInset, iTop, 1, iBottom - iTop);

  // Subtle corner motif pixel when two exposed edges meet
  ctx.fillStyle = palette.trimOuter;
  if (!hasTop && !hasLeft) ctx.fillRect(left + innerInset + 1, top + innerInset + 1, 1, 1);
  if (!hasTop && !hasRight) ctx.fillRect(right - innerInset - 2, top + innerInset + 1, 1, 1);
  if (!hasBottom && !hasLeft) ctx.fillRect(left + innerInset + 1, bottom - innerInset - 2, 1, 1);
  if (!hasBottom && !hasRight) ctx.fillRect(right - innerInset - 2, bottom - innerInset - 2, 1, 1);

  // 5. 1px spaced pixel fringe along left & right outer edges
  ctx.fillStyle = palette.fringe;
  if (!hasLeft) {
    const startY = hasTop ? y : top + 1;
    const endY = hasBottom ? y + ts : bottom - 1;
    for (let fy = startY; fy < endY; fy += 2) {
      ctx.fillRect(x, fy, 1, 1);
    }
  }
  if (!hasRight) {
    const startY = hasTop ? y : top + 1;
    const endY = hasBottom ? y + ts : bottom - 1;
    for (let fy = startY; fy < endY; fy += 2) {
      ctx.fillRect(x + ts - 1, fy, 1, 1);
    }
  }

  // 6. Soft 1px contact drop shadow along bottom exposed edge
  if (!hasBottom) {
    ctx.fillStyle = palette.shadow;
    ctx.fillRect(left, y + ts - 1, bodyW, 1);
  }
}

function drawWallBaseboardAndAo(
  ctx: CanvasRenderingContext2D,
  startX: number,
  width: number,
  ts: number,
  theme: OfficeTheme,
): void {
  if (width <= 0) return;
  const arch = ARCHITECTURAL_PALETTES[theme];
  const seamY = ts * 2;

  // 2px warm wooden baseboard at y = ts * 2 - 2 (1px top highlight + 1px warm wood body)
  ctx.fillStyle = arch.baseboardHighlight;
  ctx.fillRect(startX, seamY - 2, width, 1);
  ctx.fillStyle = arch.baseboardBody;
  ctx.fillRect(startX, seamY - 1, width, 1);

  // 3px stepped ambient occlusion shadow along top of row 2
  for (let i = 0; i < arch.wallAoStops.length; i++) {
    ctx.fillStyle = arch.wallAoStops[i];
    ctx.fillRect(startX, seamY + i, width, 1);
  }
}

function drawThresholdStrips(
  ctx: CanvasRenderingContext2D,
  map: OfficeMap,
  theme: OfficeTheme,
): void {
  const ts = map.tileSize;
  const arch = ARCHITECTURAL_PALETTES[theme];
  const topY = ts * 2;
  const stripH = Math.max(0, (map.rows - 2) * ts);
  if (stripH <= 0) return;

  for (const transition of getThresholdTransitions(map)) {
    const x = transition.col * ts - 1;
    const strip = transition.style === 'brass' ? arch.thresholdBrass : arch.thresholdWood;
    ctx.fillStyle = strip.main;
    ctx.fillRect(x, topY, 1, stripH);
    ctx.fillStyle = strip.edge;
    ctx.fillRect(x + 1, topY, 1, stripH);
    // Subtle 1px highlight flecks along the threshold for tactile metallic/wood finish
    ctx.fillStyle = strip.highlight;
    for (let py = topY + 4; py < topY + stripH - 2; py += 8) {
      ctx.fillRect(x, py, 1, 2);
    }
  }
}

function drawFurnitureContactShadow(
  ctx: CanvasRenderingContext2D,
  item: FurniturePlacement,
  drawX: number,
  drawY: number,
  drawW: number,
  drawH: number,
  theme: OfficeTheme,
): void {
  if (!hasFloorContactShadow(item.asset)) return;
  const arch = ARCHITECTURAL_PALETTES[theme];
  const footY = drawY + drawH;
  const narrow = NARROW_CONTACT_SHADOW_ASSETS.has(item.asset);
  const inset = narrow ? 3 : 1;
  const innerW = Math.max(4, drawW - inset * 2);
  const innerX = drawX + Math.floor((drawW - innerW) / 2);

  // 1px tight contact line at furniture base
  ctx.fillStyle = arch.contactShadowInner;
  ctx.fillRect(innerX, footY - 1, innerW, 1);

  // 1px softer outer falloff directly beneath base
  const outerW = Math.max(2, innerW - 2);
  const outerX = innerX + Math.floor((innerW - outerW) / 2);
  ctx.fillStyle = arch.contactShadowOuter;
  ctx.fillRect(outerX, footY, outerW, 1);
}

function drawWallPlasterAndTrim(
  ctx: CanvasRenderingContext2D,
  startX: number,
  width: number,
  ts: number,
  theme: OfficeTheme,
): void {
  if (width <= 0) return;
  const wallH = ts * 2;
  const dark = theme === 'dark';

  // Soften wall_0.png with a warm cream plaster overlay in light mode or warm charcoal wash in dark mode.
  ctx.fillStyle = dark ? 'rgba(28, 22, 18, 0.56)' : 'rgba(255, 241, 218, 0.22)';
  ctx.fillRect(startX, 0, width, wallH);

  // Subtle architectural crown trim (y = 0..1).
  ctx.fillStyle = dark ? '#382c24' : '#b89a78';
  ctx.fillRect(startX, 0, width, 1);
  ctx.fillStyle = dark ? '#241e1b' : '#d5c6b3';
  ctx.fillRect(startX, 1, width, 1);

  // Mid-Century chair-rail / wainscoting line (y = 21..22).
  if (wallH > 22) {
    ctx.fillStyle = dark ? '#493e38' : '#f5eee3';
    ctx.fillRect(startX, 21, width, 1);
    ctx.fillStyle = dark ? '#241e1b' : '#d5c6b3';
    ctx.fillRect(startX, 22, width, 1);
  }
}

function drawArchitecturalEndCapPillars(
  ctx: CanvasRenderingContext2D,
  map: OfficeMap,
  theme: OfficeTheme,
): void {
  const ts = map.tileSize;
  const worldW = map.cols * ts;
  const worldH = map.rows * ts;
  if (worldW < 10 || worldH <= 0) return;
  const dark = theme === 'dark';

  const pillarMain = dark ? '#291c13' : '#6b472c';
  const pillarHi = dark ? '#3f2c1f' : '#946845';
  const pillarOut = dark ? '#140d09' : '#382314';
  const shadowStops = dark
    ? ['rgba(20, 12, 6, 0.27)', 'rgba(20, 12, 6, 0.16)', 'rgba(20, 12, 6, 0.07)']
    : ['rgba(20, 12, 6, 0.15)', 'rgba(20, 12, 6, 0.09)', 'rgba(20, 12, 6, 0.04)'];

  // Left 4px architectural timber end-cap column (x = 0..3) + inner 1px outline (x = 4)
  ctx.fillStyle = pillarMain;
  ctx.fillRect(0, 0, 4, worldH);
  ctx.fillStyle = pillarHi;
  ctx.fillRect(3, 0, 1, worldH);
  ctx.fillStyle = pillarOut;
  ctx.fillRect(4, 0, 1, worldH);

  // Right 4px architectural timber end-cap column (x = worldW - 4..worldW - 1) + inner 1px outline (x = worldW - 5)
  ctx.fillStyle = pillarMain;
  ctx.fillRect(worldW - 4, 0, 4, worldH);
  ctx.fillStyle = pillarHi;
  ctx.fillRect(worldW - 4, 0, 1, worldH);
  ctx.fillStyle = pillarOut;
  ctx.fillRect(worldW - 5, 0, 1, worldH);

  // 3px subtle inner edge vignette shadow flanking both columns
  for (let i = 0; i < shadowStops.length; i++) {
    ctx.fillStyle = shadowStops[i];
    ctx.fillRect(5 + i, 0, 1, worldH);
    ctx.fillRect(worldW - 6 - i, 0, 1, worldH);
  }
}

function drawFloorsCarpetsWalls(
  ctx: CanvasRenderingContext2D,
  map: OfficeMap,
  atlas: OfficeImageAtlas,
  theme: OfficeTheme,
): void {
  const ts = map.tileSize;

  // 1. Wall across rows 0..1 (16x32 autotile slices from wall_0.png) + Mid-Century plaster & trim
  for (let col = 0; col < map.cols; col++) {
    const x = col * ts;
    if (atlas.wall) {
      let sx = 32;
      let sy = 64;
      if (col === 0) {
        sx = 32;
        sy = 0;
      } else if (col === map.cols - 1) {
        sx = 0;
        sy = 64;
      }
      ctx.drawImage(atlas.wall, sx, sy, 16, 32, x, 0, ts, ts * 2);
    } else {
      ctx.fillStyle = theme === 'dark' ? '#334155' : '#cbd5e1';
      ctx.fillRect(x, 0, ts, 6);
      ctx.fillStyle = theme === 'dark' ? '#475569' : '#f1f5f9';
      ctx.fillRect(x, 6, ts, ts * 2 - 8);
      ctx.fillStyle = theme === 'dark' ? '#1e293b' : '#94a3b8';
      ctx.fillRect(x, ts * 2 - 2, ts, 2);
    }
  }
  drawWallPlasterAndTrim(ctx, 0, map.cols * ts, ts, theme);

  // 2. Deterministic warm wood floors (rows >= 2) from the per-cell material grid.
  for (let row = 2; row < map.rows; row++) {
    for (let col = 0; col < map.cols; col++) {
      const tile = map.tiles[row]?.[col];
      if (!tile || tile === 'wall') continue;
      const kind = map.floorGrid[row]?.[col] ?? 'floor_0';
      drawFloorTile(ctx, col, row, ts, kind, theme);
    }
  }

  // 3. Woven area rugs rendered in a dedicated pass so fringes & bottom drop shadows sit over wood planks.
  for (let row = 2; row < map.rows; row++) {
    for (let col = 0; col < map.cols; col++) {
      const carpetKind = map.carpetGrid[row]?.[col];
      if (!carpetKind) continue;
      const mask = carpetAutotileMask(map, row, col, carpetKind);
      drawWovenCarpetTile(ctx, col, row, ts, carpetKind, mask, theme);
    }
  }

  // 4. Wing-boundary threshold strips (matte brass flanking planner office, warm dark wood at lounges).
  drawThresholdStrips(ctx, map, theme);

  // 5. Warm wood baseboard along wall bottom (y = ts * 2 - 2) + 3px wall-base AO shadow on row 2.
  drawWallBaseboardAndAo(ctx, 0, map.cols * ts, ts, theme);

  // 6. Wall-mounted props, including theme-swapped windows.
  for (const item of map.furniture) {
    if (!isWallMounted(item)) continue;
    drawFurnitureItem(ctx, item, map, atlas, null, 0, theme);
  }

  // 7. Elevated brass transom bar & doorplate above planner whiteboard & panoramic window.
  drawPlannerDoorplate(ctx, map, theme);

  if (theme === 'light') {
    for (const item of map.furniture) {
      if (!isWindowAsset(item.asset)) continue;
      drawWindowSunlight(ctx, item, map);
    }
  }
}

function drawPlannerDoorplate(
  ctx: CanvasRenderingContext2D,
  map: OfficeMap,
  theme: OfficeTheme,
): void {
  const span = map.plannerOfficeSpan;
  if (!span || span.maxCol < span.minCol) return;
  const ts = map.tileSize;
  const x = span.minCol * ts;
  const w = (span.maxCol - span.minCol + 1) * ts;
  const dark = theme === 'dark';

  // Brass transom beam across top wall (y = 2..4), elevated above windows & whiteboard.
  ctx.fillStyle = dark ? '#7a5b22' : '#b5893a';
  ctx.fillRect(x, 2, w, 3);

  // Centered framed brass doorplate (y = 1..5).
  const plateW = Math.min(24, Math.max(12, w - 4));
  const plateX = Math.round(x + (w - plateW) / 2);
  ctx.fillStyle = '#5c3f14';
  ctx.fillRect(plateX, 1, plateW, 5);
  ctx.fillStyle = dark ? '#b58b3c' : '#d9b45c';
  ctx.fillRect(plateX + 1, 2, plateW - 2, 3);
  ctx.fillStyle = dark ? '#fef3c7' : '#fff6d6';
  ctx.fillRect(plateX + 4, 3, Math.max(2, plateW - 8), 1);
}

function drawWindowSunlight(
  ctx: CanvasRenderingContext2D,
  item: FurniturePlacement,
  map: OfficeMap,
): void {
  // For horizontally joined windows, draw a single seamless sunlight shaft from the leftmost window.
  if (getWindowAdjacency(item, map).left) return;
  const ts = map.tileSize;
  let endCol = item.col + item.w;
  while (true) {
    const next = map.furniture.find(
      (other) =>
        isWindowAsset(other.asset) &&
        other.row === item.row &&
        other.col === endCol,
    );
    if (!next) break;
    endCol = next.col + next.w;
  }
  const x = item.col * ts;
  const w = (endCol - item.col) * ts;
  const top = (item.row + item.h) * ts;
  const band1Y = Math.round(3.4 * ts);
  const band2Y = Math.round(5.0 * ts);
  const bottom = Math.min(map.rows * ts, Math.round(6.2 * ts));
  if (bottom <= top) return;

  // Band 1: bright near-sill warm bounce
  ctx.fillStyle = 'rgba(255, 245, 200, 0.30)';
  ctx.beginPath();
  ctx.moveTo(x + 2, top);
  ctx.lineTo(x + w - 2, top);
  ctx.lineTo(x + w + 8, band1Y);
  ctx.lineTo(x + 6, band1Y);
  ctx.closePath();
  ctx.fill();

  // Band 2: mid golden diagonal beam
  ctx.fillStyle = 'rgba(255, 238, 185, 0.19)';
  ctx.beginPath();
  ctx.moveTo(x + 6, band1Y);
  ctx.lineTo(x + w + 8, band1Y);
  ctx.lineTo(x + w + 16, band2Y);
  ctx.lineTo(x + 12, band2Y);
  ctx.closePath();
  ctx.fill();

  // Band 3: soft far feathered tail
  ctx.fillStyle = 'rgba(255, 234, 175, 0.09)';
  ctx.beginPath();
  ctx.moveTo(x + 12, band2Y);
  ctx.lineTo(x + w + 16, band2Y);
  ctx.lineTo(x + w + 22, bottom);
  ctx.lineTo(x + 16, bottom);
  ctx.closePath();
  ctx.fill();

  // Subtle diagonal mullion shadow stripes every tileSize pixels across joined multi-bay windows.
  ctx.save();
  ctx.strokeStyle = 'rgba(125, 92, 48, 0.12)';
  ctx.lineWidth = 1;
  for (let mx = x + ts; mx < x + w - 2; mx += ts) {
    ctx.beginPath();
    ctx.moveTo(mx + 0.5, top);
    ctx.lineTo(mx + 16.5, bottom);
    ctx.stroke();
  }
  ctx.restore();
}

function drawPixelLine(
  ctx: CanvasRenderingContext2D,
  x0: number,
  y0: number,
  x1: number,
  y1: number,
  color: string,
): void {
  let ix0 = Math.round(x0);
  let iy0 = Math.round(y0);
  const ix1 = Math.round(x1);
  const iy1 = Math.round(y1);
  const dx = Math.abs(ix1 - ix0);
  const dy = Math.abs(iy1 - iy0);
  const sx = ix0 < ix1 ? 1 : -1;
  const sy = iy0 < iy1 ? 1 : -1;
  let err = dx - dy;
  ctx.fillStyle = color;
  while (true) {
    ctx.fillRect(ix0, iy0, 1, 1);
    if (ix0 === ix1 && iy0 === iy1) break;
    const e2 = err * 2;
    if (e2 > -dy) {
      err -= dy;
      ix0 += sx;
    }
    if (e2 < dx) {
      err += dx;
      iy0 += sy;
    }
  }
}

/**
 * Repaints the circular white dial of the wall `CLOCK` sprite and draws live local-time
 * synchronized hour & minute hands with subtle cardinal ticks and a center pivot pin.
 */
export function drawLiveClockHands(
  ctx: CanvasRenderingContext2D,
  drawX: number,
  drawY: number,
  now: Date = new Date(),
): void {
  const cx = drawX + 7.5;
  const cy = drawY + 15.5;

  // Clear static baked hands inside the circular dial (inner radius ~3.4px -> r^2 <= 11.5).
  ctx.fillStyle = '#f8f5ee';
  for (let ly = 13; ly <= 18; ly++) {
    for (let lx = 4; lx <= 11; lx++) {
      const dx = lx - 7.5;
      const dy = ly - 15.5;
      if (dx * dx + dy * dy <= 11.5) {
        ctx.fillRect(drawX + lx, drawY + ly, 1, 1);
      }
    }
  }

  // Subtle 12/3/6/9 dial ticks
  ctx.fillStyle = '#a8a29e';
  ctx.fillRect(drawX + 7, drawY + 12, 2, 1);
  ctx.fillRect(drawX + 11, drawY + 15, 1, 1);
  ctx.fillRect(drawX + 4, drawY + 15, 1, 1);
  ctx.fillRect(drawX + 7, drawY + 18, 1, 1);

  const hours = now.getHours();
  const minutes = now.getMinutes();
  const seconds = now.getSeconds();
  const hourAngle = (((hours % 12) + minutes / 60) * 30 - 90) * (Math.PI / 180);
  const minuteAngle = ((minutes + seconds / 60) * 6 - 90) * (Math.PI / 180);

  // Minute hand (length 3.4px)
  const mx = Math.round(cx + Math.cos(minuteAngle) * 3.4);
  const my = Math.round(cy + Math.sin(minuteAngle) * 3.4);
  drawPixelLine(ctx, drawX + 7, drawY + 15, mx, my, '#1e293b');

  // Hour hand (length 2.3px)
  const hx = Math.round(cx + Math.cos(hourAngle) * 2.3);
  const hy = Math.round(cy + Math.sin(hourAngle) * 2.3);
  drawPixelLine(ctx, drawX + 7, drawY + 15, hx, hy, '#1e293b');

  // 1px center red/brass pivot pin
  ctx.fillStyle = '#dc2626';
  ctx.fillRect(drawX + 7, drawY + 15, 1, 1);
}

function tabletopDrawY(
  item: FurniturePlacement,
  map: OfficeMap,
  atlas: OfficeImageAtlas,
  ts: number,
  propH: number,
): number {
  const support = findSupport(item, map);
  if (!support) {
    return item.asset === 'COFFEE' ? item.row * ts + 8 : (item.row + item.h) * ts - propH;
  }
  const supportImg = atlas.furniture[support.asset];
  const supportH = supportImg ? supportImg.naturalHeight || support.h * ts : support.h * ts;
  const supportTop = (support.row + support.h) * ts - supportH;
  if (support.asset === 'TABLE_FRONT') {
    const rowDelta = Math.max(0, item.row - support.row);
    return supportTop + rowDelta * ts + 6;
  }
  const inset =
    support.asset === 'COFFEE_TABLE' || support.asset === 'SLIM_COFFEE_TABLE' ? 3 : 7;
  return supportTop + inset;
}

function drawFurnitureItem(
  ctx: CanvasRenderingContext2D,
  item: FurniturePlacement,
  map: OfficeMap,
  atlas: OfficeImageAtlas,
  activeSeatAgent: AgentEntity | null,
  simTime: number,
  theme: OfficeTheme,
  sim: OfficeSimulation | null = null,
): void {
  if (isWindowAsset(item.asset)) {
    drawPanoramicWindow(ctx, item, map, theme);
    return;
  }

  const ts = map.tileSize;
  let asset: OfficeFurnitureAsset = item.asset;
  const isPcFront = item.asset === 'PC_FRONT_OFF' || item.asset.startsWith('PC_FRONT_ON');
  const isPcBack = item.asset === 'PC_BACK';
  const isMonitorLandscapeFront =
    item.asset === 'MONITOR_FRONT_OFF' || item.asset.startsWith('MONITOR_FRONT_ON');
  const isMonitorLandscapeBack = item.asset === 'MONITOR_BACK';
  const isMonitorPortraitFront =
    item.asset === 'MONITOR_PORTRAIT_FRONT_OFF' || item.asset.startsWith('MONITOR_PORTRAIT_FRONT_ON');
  const isMonitorPortraitBack = item.asset === 'MONITOR_PORTRAIT_BACK';
  const isPc = isPcFront || isPcBack;
  const isMonitor =
    isMonitorLandscapeFront ||
    isMonitorLandscapeBack ||
    isMonitorPortraitFront ||
    isMonitorPortraitBack;
  const isMainDisplay = isPc || isMonitor;
  const isDisplayActive = isMainDisplay && seatMonitorActive(activeSeatAgent);
  const isDisplayPretend = isMainDisplay && !isDisplayActive && seatMonitorPretend(activeSeatAgent);

  const isMacbook = isMacbookAsset(item.asset);
  const isMacGray = item.asset.startsWith('MACBOOK_GRAY_');
  const isMacBack =
    item.asset === 'MACBOOK_SILVER_BACK' ||
    item.asset === 'MACBOOK_SILVER_BACK_LIT' ||
    item.asset === 'MACBOOK_GRAY_BACK' ||
    item.asset === 'MACBOOK_GRAY_BACK_LIT';
  const isMacFront = isMacbook && !isMacBack && !item.asset.endsWith('_CLOSED');
  const isMacActive = isMacbook && seatMonitorActive(activeSeatAgent);
  const isMacPretend = isMacbook && !isMacActive && seatMonitorPretend(activeSeatAgent);
  const isMacClosed =
    isMacbook && !activeSeatAgent && Boolean(item.seatId && sim?.isSeatLaptopClosed(item.seatId));

  if (isPcFront && isDisplayActive) {
    const phase = hashString(item.id) % PC_ON_FRAMES.length;
    const frameIdx = (Math.floor(simTime * 4) + phase) % PC_ON_FRAMES.length;
    asset = PC_ON_FRAMES[frameIdx];
  } else if (isMonitorLandscapeFront && isDisplayActive) {
    const phase = hashString(item.id) % MONITOR_ON_FRAMES.length;
    const frameIdx = (Math.floor(simTime * 4) + phase) % MONITOR_ON_FRAMES.length;
    asset = MONITOR_ON_FRAMES[frameIdx];
  } else if (isMonitorPortraitFront && isDisplayActive) {
    const phase = hashString(item.id) % MONITOR_PORTRAIT_ON_FRAMES.length;
    const frameIdx = (Math.floor(simTime * 4) + phase) % MONITOR_PORTRAIT_ON_FRAMES.length;
    asset = MONITOR_PORTRAIT_ON_FRAMES[frameIdx];
  } else if (isMacbook) {
    if (isMacActive) {
      if (isMacFront) {
        const frames = isMacGray ? MACBOOK_GRAY_ON_FRAMES : MACBOOK_SILVER_ON_FRAMES;
        const phase = (hashString(item.id) + 1) % frames.length;
        const frameIdx = (Math.floor(simTime * 3 + 0.5) + phase) % frames.length;
        asset = frames[frameIdx];
      } else if (isMacBack) {
        asset = isMacGray ? 'MACBOOK_GRAY_BACK_LIT' : 'MACBOOK_SILVER_BACK_LIT';
      }
    } else if (isMacPretend) {
      if (isMacFront) {
        asset = isMacGray ? 'MACBOOK_GRAY_FRONT_OFF' : 'MACBOOK_SILVER_FRONT_OFF';
      } else if (isMacBack) {
        asset = isMacGray ? 'MACBOOK_GRAY_BACK' : 'MACBOOK_SILVER_BACK';
      }
    } else if (isMacClosed) {
      asset = isMacGray ? 'MACBOOK_GRAY_CLOSED' : 'MACBOOK_SILVER_CLOSED';
    }
  } else if (isDeskLampAsset(item.asset)) {
    const lampOn = sim
      ? sim.isDeskLampOn(item.id, Boolean(activeSeatAgent), theme)
      : item.asset === 'DESK_LAMP_ON';
    asset = lampOn ? 'DESK_LAMP_ON' : 'DESK_LAMP_OFF';
  }

  let img = atlas.furniture[asset];
  if (item.asset === 'COFFEE_MACHINE') {
    const idx = Math.floor(simTime * 2) % 3;
    img = atlas.animatedProps.coffeeMachine[idx] ?? atlas.furniture.COFFEE_MACHINE;
  } else if (item.asset === 'SERVER_RACK') {
    const idx = Math.floor(simTime * 2.5) % 3;
    img = atlas.animatedProps.serverRack[idx] ?? atlas.furniture.SERVER_RACK;
  } else if (item.asset === 'ARCADE') {
    const idx = Math.floor(simTime * 2) % 2;
    img = atlas.animatedProps.arcade[idx] ?? atlas.furniture.ARCADE;
  }
  const drawX = item.col * ts + getFurnitureDrawOffsetX(item);
  const drawW = img ? img.naturalWidth || item.w * ts : item.w * ts;
  const drawH = img ? img.naturalHeight || item.h * ts : item.h * ts;

  let drawY: number;
  if (item.asset === 'MONITOR_BACK' || item.asset === 'MONITOR_PORTRAIT_BACK') {
    drawY = item.row * ts - 2;
  } else if (item.asset === 'TV_CONSOLE_PS5') {
    drawY = item.row * ts - 4;
  } else if (item.asset === 'SLIM_COFFEE_TABLE') {
    drawY = item.row * ts + 6;
  } else if (item.asset.startsWith('PC_') || item.asset.startsWith('MONITOR_')) {
    drawY = item.row * ts;
  } else if (
    isMacbook ||
    isDeskDecorAsset(item.asset) ||
    item.asset === 'COFFEE' ||
    item.asset === 'COFFEE_MACHINE'
  ) {
    drawY = tabletopDrawY(item, map, atlas, ts, drawH);
  } else {
    drawY = (item.row + item.h) * ts - drawH;
  }
  drawY += item.drawOffsetY ?? 0;

  if (!isWallMounted(item)) {
    drawFurnitureContactShadow(ctx, item, drawX, drawY, drawW, drawH, theme);
  }

  const flipHorizontal = isDeskLampFlipped(item, map) || isSideSeatingFlipped(item, map);
  if (img) {
    if (flipHorizontal) {
      ctx.save();
      ctx.translate(drawX + drawW, drawY);
      ctx.scale(-1, 1);
      ctx.drawImage(img, 0, 0, drawW, drawH);
      ctx.restore();
    } else {
      ctx.drawImage(img, drawX, drawY, drawW, drawH);
    }
  } else {
    ctx.fillStyle = isDisplayActive || isMacActive ? '#38bdf8' : '#78716c';
    ctx.fillRect(drawX + 1, drawY + 1, item.w * ts - 2, item.h * ts - 2);
  }

  if (item.asset === 'CLOCK') {
    drawLiveClockHands(ctx, drawX, drawY, new Date());
  }

  // Standby dim screensaver overlay inside PC_FRONT_OFF glass area (x=3..12, y=5..9).
  if (isPcFront && isDisplayPretend) {
    const sx = drawX + 3;
    const sy = drawY + 5;
    ctx.fillStyle = 'rgba(30, 58, 95, 0.55)';
    ctx.fillRect(sx, sy, 10, 5);

    const phase = (hashString(item.id) % 100) / 100;
    const breath = 0.5 + 0.5 * Math.sin(simTime * Math.PI * 1.2 + phase * Math.PI * 2);
    // Faint static dim standby line
    ctx.fillStyle = `rgba(148, 197, 253, ${(0.18 + 0.14 * breath).toFixed(2)})`;
    ctx.fillRect(sx + 1, sy + 1, 4, 1);

    // Slow drifting 2px pale cyan standby cursor (~0.5Hz)
    const driftWave = Math.abs((((simTime * 0.5 + phase) % 2) + 2) % 2 - 1);
    const cursorOffset = Math.round(driftWave * 6); // 0..6 inside 10px glass (leaves 1px margin)
    ctx.fillStyle = `rgba(125, 211, 252, ${(0.32 + 0.42 * breath).toFixed(2)})`;
    ctx.fillRect(sx + 1 + cursorOffset, sy + 3, 2, 1);
  }

  // Standby dim screensaver overlay inside MONITOR_FRONT_OFF glass area (x=2..13, y=5..13).
  if (isMonitorLandscapeFront && isDisplayPretend) {
    const sx = drawX + 2;
    const sy = drawY + 5;
    ctx.fillStyle = 'rgba(30, 58, 95, 0.48)';
    ctx.fillRect(sx, sy, 12, 9);

    const phase = (hashString(item.id) % 100) / 100;
    const breath = 0.5 + 0.5 * Math.sin(simTime * Math.PI * 1.2 + phase * Math.PI * 2);
    // Faint dim standby status lines
    ctx.fillStyle = `rgba(148, 197, 253, ${(0.16 + 0.14 * breath).toFixed(2)})`;
    ctx.fillRect(sx + 1, sy + 2, 5, 1);
    ctx.fillRect(sx + 1, sy + 4, 3, 1);

    // Slow drifting 2px pale cyan standby cursor inside 12px glass
    const driftWave = Math.abs((((simTime * 0.45 + phase) % 2) + 2) % 2 - 1);
    const cursorOffset = Math.round(driftWave * 8); // 0..8 inside 12px glass (leaves 1px margin)
    ctx.fillStyle = `rgba(125, 211, 252, ${(0.30 + 0.42 * breath).toFixed(2)})`;
    ctx.fillRect(sx + 1 + cursorOffset, sy + 6, 2, 1);
  }

  // Standby dim screensaver overlay inside MONITOR_PORTRAIT_FRONT_OFF glass area (x=4..11, y=3..15).
  if (isMonitorPortraitFront && isDisplayPretend) {
    const sx = drawX + 4;
    const sy = drawY + 3;
    ctx.fillStyle = 'rgba(30, 58, 95, 0.48)';
    ctx.fillRect(sx, sy, 8, 13);

    const phase = (hashString(item.id) % 100) / 100;
    const breath = 0.5 + 0.5 * Math.sin(simTime * Math.PI * 1.2 + phase * Math.PI * 2);
    // Faint dim portrait standby status lines
    ctx.fillStyle = `rgba(148, 197, 253, ${(0.16 + 0.14 * breath).toFixed(2)})`;
    ctx.fillRect(sx + 1, sy + 2, 4, 1);
    ctx.fillRect(sx + 1, sy + 4, 5, 1);
    ctx.fillRect(sx + 1, sy + 6, 3, 1);

    // Slow drifting 2px pale cyan standby cursor inside 8px glass
    const driftWave = Math.abs((((simTime * 0.45 + phase) % 2) + 2) % 2 - 1);
    const cursorOffset = Math.round(driftWave * 4); // 0..4 inside 8px glass (leaves 1px margin)
    ctx.fillStyle = `rgba(125, 211, 252, ${(0.30 + 0.42 * breath).toFixed(2)})`;
    ctx.fillRect(sx + 1 + cursorOffset, sy + 10, 2, 1);
  }

  // Subtle dim screensaver pixel dot inside MacBook front glass area (x=3..12, y=2..7).
  if (isMacFront && isMacPretend) {
    const sx = drawX + 3;
    const sy = drawY + 2;
    ctx.fillStyle = 'rgba(30, 58, 95, 0.36)';
    ctx.fillRect(sx, sy, 10, 6);

    const phase = ((hashString(item.id) + 37) % 100) / 100;
    const breath = 0.5 + 0.5 * Math.sin(simTime * Math.PI * 1.1 + phase * Math.PI * 2);
    const driftWave = Math.abs((((simTime * 0.4 + phase) % 2) + 2) % 2 - 1);
    const dotX = Math.round(driftWave * 6); // 0..6 inside 10px glass
    ctx.fillStyle = `rgba(148, 197, 253, ${(0.22 + 0.28 * breath).toFixed(2)})`;
    ctx.fillRect(sx + 1 + dotX, sy + 3, 2, 1);
  }

  // Subtle top screen-bleed rim on rear-facing monitors when active or standby.
  if (isDisplayActive || isDisplayPretend) {
    const rimStyle = isDisplayActive ? 'rgba(125, 211, 252, 0.72)' : 'rgba(148, 163, 184, 0.20)';
    if (isMonitorLandscapeBack) {
      ctx.fillStyle = rimStyle;
      ctx.fillRect(drawX + 1, drawY + 6, 14, 1);
    } else if (isMonitorPortraitBack) {
      ctx.fillStyle = rimStyle;
      ctx.fillRect(drawX + 4, drawY + 5, 8, 1);
    } else if (isPcBack) {
      ctx.fillStyle = rimStyle;
      ctx.fillRect(drawX + 2, drawY + 1, Math.max(4, ts - 4), 1);
    }
  }

  // Draw 4x4 worker color badge on upper-right of the main display only when actively working.
  if (isMainDisplay && activeSeatAgent && isDisplayActive) {
    const badgeColor = agentAccent(activeSeatAgent);
    let bx = drawX + ts - 5;
    let by = drawY + 2;
    if (isMonitorPortraitFront) {
      bx = drawX + 10;
      by = drawY + 3;
    } else if (isMonitorPortraitBack) {
      bx = drawX + 8;
      by = drawY + 6;
    } else if (isMonitorLandscapeFront) {
      bx = drawX + ts - 5;
      by = drawY + 4;
    } else if (isMonitorLandscapeBack) {
      bx = drawX + ts - 5;
      by = drawY + 7;
    }
    ctx.fillStyle = 'rgba(15, 23, 42, 0.85)';
    ctx.fillRect(bx - 1, by - 1, 6, 6);
    ctx.fillStyle = badgeColor;
    ctx.fillRect(bx, by, 4, 4);
  }
}

function directionRow(facing: Direction): {row: number; flipX: boolean} {
  if (facing === 'down') return {row: 0, flipX: false};
  if (facing === 'up') return {row: 1, flipX: false};
  if (facing === 'right') return {row: 2, flipX: false};
  return {row: 2, flipX: true};
}

function isLoungeSeatingAsset(asset: OfficeFurnitureAsset): boolean {
  return (
    asset.startsWith('SOFA_') ||
    asset === 'ARMCHAIR_BACK' ||
    asset.startsWith('WOODEN_CHAIR_') ||
    asset.startsWith('CUSHIONED_CHAIR_') ||
    asset === 'WOODEN_BENCH' ||
    asset === 'CUSHIONED_BENCH'
  );
}

/**
 * Painter Y for an agent. When seated on front/side lounge furniture (sofa, wooden chair, bench)
 * with a negative visual Y offset, clamp sortY up to the seat's sortY so the agent (subOrder 3)
 * renders in front of the seat (subOrder 0). For back-facing high-back seating (`SOFA_BACK`,
 * `ARMCHAIR_BACK`, subOrder 4), keep sortY <= seat.sortY so the backrest renders cleanly in front
 * of the seated character (matching `ERGO_CHAIR_BACK`).
 */
export function resolveAgentSortY(
  agent: Pick<AgentEntity, 'seatId' | 'action' | 'path' | 'tileCol' | 'tileRow'>,
  visualY: number,
  map: OfficeMap,
): number {
  if (
    agent.seatId !== null ||
    agent.action === 'dragged' ||
    agent.action === 'walk' ||
    agent.action === 'handoff_walk' ||
    agent.action === 'rescue_run' ||
    agent.path.length !== 0
  ) {
    return visualY;
  }
  let sortY = visualY;
  for (const item of map.furniture) {
    if (item.seatId || !isLoungeSeatingAsset(item.asset)) continue;
    if (
      agent.tileCol >= item.col &&
      agent.tileCol < item.col + item.w &&
      agent.tileRow >= item.row &&
      agent.tileRow < item.row + item.h
    ) {
      if (item.asset === 'SOFA_BACK' || item.asset === 'ARMCHAIR_BACK') {
        if (item.sortY < sortY) sortY = item.sortY;
      } else if (item.sortY > sortY) {
        sortY = item.sortY;
      }
    }
  }
  return sortY;
}
function drawSelectionRing(
  ctx: CanvasRenderingContext2D,
  agent: AgentEntity,
  visualX: number,
  visualY: number,
  isSelected: boolean,
  isHovered: boolean,
  simTime: number,
  theme: OfficeTheme,
  isCurrentRunHighlight = false,
): void {
  if (!isSelected && !isHovered && !isCurrentRunHighlight) return;
  const cx = Math.round(visualX);
  const cy = Math.round(visualY) - 2;
  const pulse = isSelected ? 0.85 + 0.15 * Math.sin(simTime * 5) : 0.6;
  const accent = agentAccent(agent);

  ctx.save();
  ctx.beginPath();
  ctx.ellipse(cx, cy, isSelected ? 9 : 8, isSelected ? 4.5 : 4, 0, 0, Math.PI * 2);
  if (isSelected) {
    ctx.fillStyle = theme === 'dark' ? 'rgba(255,255,255,0.16)' : 'rgba(255,255,255,0.45)';
    ctx.fill();
    ctx.lineWidth = 1.5;
    ctx.strokeStyle = theme === 'dark' ? '#f8fafc' : accent;
    ctx.globalAlpha = pulse;
    ctx.stroke();

    // Outer subtle halo
    ctx.beginPath();
    ctx.ellipse(cx, cy, 11, 5.5, 0, 0, Math.PI * 2);
    ctx.lineWidth = 1;
    ctx.strokeStyle = accent;
    ctx.globalAlpha = 0.45 * pulse;
    ctx.stroke();
  } else if (isHovered) {
    ctx.lineWidth = 1;
    ctx.strokeStyle = theme === 'dark' ? 'rgba(248,250,252,0.65)' : 'rgba(15,23,42,0.45)';
    ctx.stroke();
  } else {
    ctx.lineWidth = 1;
    ctx.strokeStyle = accent;
    ctx.globalAlpha = theme === 'dark' ? 0.55 : 0.48;
    ctx.stroke();
  }
  ctx.restore();
}

function drawCharacterSprite(
  ctx: CanvasRenderingContext2D,
  role: OfficeRole,
  x: number,
  y: number,
  facing: Direction,
  frame: number,
  opacity: number,
  isBlinking: boolean,
  carryingPaper: boolean,
  atlas: OfficeImageAtlas,
  simTime: number,
  variantIndex = 0,
  dragOffsetY = 0,
): void {
  const sheet =
    atlas.characterVariants[role]?.[Math.abs(variantIndex) % 3] ?? atlas.characters[role];
  const {row, flipX} = directionRow(facing);
  const clampedFrame = Math.max(0, Math.min(7, Math.floor(frame)));
  const drawX = Math.round(x - CHAR_FRAME_W / 2);
  const drawY = Math.round(y - CHAR_FRAME_H + 2 - dragOffsetY);

  ctx.save();
  ctx.globalAlpha = opacity;

  // Soft ground shadow (shrinks when lifted during drag)
  const shadowRx = dragOffsetY > 0 ? 4.2 : 6;
  const shadowRy = dragOffsetY > 0 ? 1.8 : 2.5;
  ctx.fillStyle = dragOffsetY > 0 ? 'rgba(15, 23, 42, 0.16)' : 'rgba(15, 23, 42, 0.22)';
  ctx.beginPath();
  ctx.ellipse(Math.round(x), Math.round(y) - 1, shadowRx, shadowRy, 0, 0, Math.PI * 2);
  ctx.fill();

  if (sheet) {
    const sx = clampedFrame * CHAR_FRAME_W;
    const sy = row * CHAR_FRAME_H;
    if (flipX) {
      ctx.save();
      ctx.translate(drawX + CHAR_FRAME_W, drawY);
      ctx.scale(-1, 1);
      ctx.drawImage(
        sheet,
        sx,
        sy,
        CHAR_FRAME_W,
        CHAR_FRAME_H,
        0,
        0,
        CHAR_FRAME_W,
        CHAR_FRAME_H,
      );
      if (isBlinking && facing !== 'up') {
        drawBlinkOverlay(ctx, facing, 0, 0);
      }
      ctx.restore();
    } else {
      ctx.drawImage(
        sheet,
        sx,
        sy,
        CHAR_FRAME_W,
        CHAR_FRAME_H,
        drawX,
        drawY,
        CHAR_FRAME_W,
        CHAR_FRAME_H,
      );
      if (isBlinking && facing !== 'up') {
        drawBlinkOverlay(ctx, facing, drawX, drawY);
      }
    }
  } else {
    // Flat-color pixel fallback if sprite failed to decode.
    ctx.fillStyle = ROLE_FALLBACK_COLORS[role] || '#3b82f6';
    ctx.fillRect(drawX + 3, drawY + 12, 10, 14);
    ctx.fillStyle = '#fde68a';
    ctx.fillRect(drawX + 4, drawY + 5, 8, 7);
  }

  // Overlay paper.png in character's hands during handoff walk/give.
  if (carryingPaper) {
    drawCarriedPaper(ctx, drawX, drawY, facing, atlas, simTime);
  }

  ctx.restore();
}

function drawBlinkOverlay(
  ctx: CanvasRenderingContext2D,
  facing: Direction,
  originX: number,
  originY: number,
): void {
  ctx.fillStyle = 'rgba(196, 138, 102, 0.85)';
  if (facing === 'down') {
    ctx.fillRect(originX + 5, originY + 14, 2, 1);
    ctx.fillRect(originX + 9, originY + 14, 2, 1);
  } else {
    // Side view (drawn in unflipped right-facing coordinates).
    ctx.fillRect(originX + 10, originY + 14, 2, 1);
  }
}

function drawCarriedPaper(
  ctx: CanvasRenderingContext2D,
  drawX: number,
  drawY: number,
  facing: Direction,
  atlas: OfficeImageAtlas,
  simTime: number,
): void {
  const bob = Math.floor(simTime * 8) % 2 === 0 ? 0 : -1;
  const paper = atlas.paper;
  if (paper && facing !== 'up') {
    const paperCol = Math.floor(simTime * 4) % 2 === 0 ? 5 : 6;
    const sx = paperCol * CHAR_FRAME_W;
    if (facing === 'down') {
      ctx.drawImage(
        paper,
        sx,
        0,
        CHAR_FRAME_W,
        CHAR_FRAME_H,
        drawX,
        drawY + bob,
        CHAR_FRAME_W,
        CHAR_FRAME_H,
      );
      return;
    }
    const sy = 2 * CHAR_FRAME_H;
    if (facing === 'left') {
      ctx.save();
      ctx.translate(drawX + CHAR_FRAME_W, drawY + bob);
      ctx.scale(-1, 1);
      ctx.drawImage(
        paper,
        sx,
        sy,
        CHAR_FRAME_W,
        CHAR_FRAME_H,
        0,
        0,
        CHAR_FRAME_W,
        CHAR_FRAME_H,
      );
      ctx.restore();
      return;
    }
    ctx.drawImage(
      paper,
      sx,
      sy,
      CHAR_FRAME_W,
      CHAR_FRAME_H,
      drawX,
      drawY + bob,
      CHAR_FRAME_W,
      CHAR_FRAME_H,
    );
    return;
  }

  // Facing up or missing sprite: draw crisp mini document icon beside hand.
  const px = drawX + 10;
  const py = drawY + 17 + bob;
  ctx.fillStyle = '#334155';
  ctx.fillRect(px, py, 6, 7);
  ctx.fillStyle = '#ffffff';
  ctx.fillRect(px + 1, py + 1, 4, 5);
  ctx.fillStyle = '#94a3b8';
  ctx.fillRect(px + 2, py + 2, 2, 1);
  ctx.fillRect(px + 2, py + 4, 2, 1);
}

function drawPetSprite(
  ctx: CanvasRenderingContext2D,
  pet: PetEntity,
  atlas: OfficeImageAtlas,
): void {
  const sheet = atlas.pets[pet.id] ?? (pet.id === 'gitcat' ? atlas.pet : null);
  const cx = Math.round(pet.x);
  const cy = Math.round(pet.y);

  // Soft shadow
  ctx.fillStyle = 'rgba(15, 23, 42, 0.2)';
  ctx.beginPath();
  ctx.ellipse(cx, cy - 1, 6, 2.2, 0, 0, Math.PI * 2);
  ctx.fill();

  if (!sheet) {
    ctx.fillStyle = pet.id === 'claudio' ? '#9a3412' : '#1e293b';
    ctx.fillRect(cx - 5, cy - 10, 10, 8);
    ctx.fillStyle = '#f472b6';
    ctx.fillRect(cx - 1, cy - 6, 2, 1);
    return;
  }

  if (pet.facing === 'down' || pet.facing === 'up') {
    const row = pet.facing === 'down' ? 0 : 1;
    const frame = Math.max(0, Math.min(5, Math.floor(pet.frame)));
    const sx = frame * 16;
    const sy = row * 32;
    ctx.drawImage(sheet, sx, sy, 16, 32, cx - 8, cy - 28, 16, 32);
  } else {
    // Row 2 has three 32x32 side-view frames.
    const frame = Math.max(0, Math.min(2, Math.floor(pet.frame) % 3));
    const sx = frame * 32;
    const sy = 64;
    if (pet.facing === 'left') {
      ctx.save();
      ctx.translate(cx + 16, cy - 30);
      ctx.scale(-1, 1);
      ctx.drawImage(sheet, sx, sy, 32, 32, 0, 0, 32, 32);
      ctx.restore();
    } else {
      ctx.drawImage(sheet, sx, sy, 32, 32, cx - 16, cy - 30, 32, 32);
    }
  }
}

function drawEffectsLayer(
  ctx: CanvasRenderingContext2D,
  effects: readonly VisualEffect[],
  map: OfficeMap,
): void {
  const ts = map.tileSize;
  for (const fx of effects) {
    const t = Math.max(0, Math.min(1, fx.elapsed / Math.max(0.001, fx.duration)));
    const fade = 1 - t;

    if (fx.kind === 'matrix_spawn') {
      const baseX = Math.round(fx.x - 9);
      const baseY = Math.round(fx.y - 26);
      ctx.save();
      for (let i = 0; i < 6; i++) {
        const colX = baseX + i * 3;
        const speedOffset = ((i * 7) % 11) + t * 24;
        const headY = baseY + (speedOffset % 26);
        ctx.fillStyle = `rgba(34, 197, 94, ${(0.85 * fade).toFixed(2)})`;
        ctx.fillRect(colX, Math.round(headY), 2, 4);
        ctx.fillStyle = `rgba(134, 239, 172, ${(0.95 * fade).toFixed(2)})`;
        ctx.fillRect(colX, Math.round(headY) + 3, 2, 2);
        ctx.fillStyle = `rgba(22, 163, 74, ${(0.4 * fade).toFixed(2)})`;
        ctx.fillRect(colX, Math.max(baseY, Math.round(headY) - 6), 2, 6);
      }
      ctx.restore();
    } else if (fx.kind === 'handoff_sparkle') {
      const cx = Math.round(fx.x);
      const cy = Math.round(fx.y);
      ctx.save();
      for (let i = 0; i < 8; i++) {
        const angle = (Math.PI * 2 * i) / 8 + t * 1.4;
        const radius = 3 + t * 13;
        const px = Math.round(cx + Math.cos(angle) * radius);
        const py = Math.round(cy + Math.sin(angle) * radius * 0.75);
        ctx.fillStyle =
          i % 2 === 0
            ? `rgba(250, 204, 21, ${(0.95 * fade).toFixed(2)})`
            : `rgba(56, 189, 248, ${(0.95 * fade).toFixed(2)})`;
        ctx.fillRect(px, py, 2, 2);
        if (i % 2 === 0) {
          ctx.fillRect(px - 1, py, 4, 1);
          ctx.fillRect(px, py - 1, 1, 4);
        }
      }
      ctx.restore();
    } else if (fx.kind === 'rescue_pulse') {
      const pulse = 0.5 + 0.5 * Math.sin(fx.elapsed * 14);
      const alpha = (0.35 + 0.55 * pulse) * fade;
      const boxW = ts * 2 + 4;
      const boxH = ts * 2 + 2;
      const bx = Math.round(fx.x - boxW / 2);
      const by = Math.round(fx.y - boxH + 3);
      ctx.save();
      ctx.fillStyle = `rgba(249, 115, 22, ${(alpha * 0.25).toFixed(2)})`;
      ctx.fillRect(bx, by, boxW, boxH);
      ctx.strokeStyle = `rgba(249, 115, 22, ${alpha.toFixed(2)})`;
      ctx.lineWidth = 2;
      ctx.strokeRect(bx + 0.5, by + 0.5, boxW - 1, boxH - 1);
      // Corner highlight pixels
      ctx.fillStyle = `rgba(253, 186, 116, ${Math.min(1, alpha + 0.2).toFixed(2)})`;
      ctx.fillRect(bx - 1, by - 1, 3, 3);
      ctx.fillRect(bx + boxW - 2, by - 1, 3, 3);
      ctx.fillRect(bx - 1, by + boxH - 2, 3, 3);
      ctx.fillRect(bx + boxW - 2, by + boxH - 2, 3, 3);
      ctx.restore();
    }
  }
}

function drawNightLightingLayer(
  ctx: CanvasRenderingContext2D,
  sim: OfficeSimulation,
  atlas: OfficeImageAtlas,
  seatAgentMap: Map<string, AgentEntity>,
): void {
  const map = sim.map;
  const ts = map.tileSize;
  const worldW = map.cols * ts;
  const worldH = map.rows * ts;

  // Low-opacity deep blue night veil. Static glows are cached; active displays & desk lamps are dynamic.
  ctx.save();
  ctx.fillStyle = 'rgba(10, 16, 32, 0.28)';
  ctx.fillRect(0, 0, worldW, worldH);

  ctx.globalCompositeOperation = 'lighter';
  const glows = ensureStaticNightGlows(map);
  if (glows) ctx.drawImage(glows, 0, 0);

  const sprite = getPcGlowSprite();
  for (const item of map.furniture) {
    const isDisplay = item.asset.startsWith('PC_') || item.asset.startsWith('MONITOR_');
    if (isDisplay && item.seatId) {
      const agent = seatAgentMap.get(item.seatId) ?? null;
      const active = seatMonitorActive(agent);
      const pretend = !active && seatMonitorPretend(agent);
      if (!active && !pretend) continue;
      const cx = (item.col + 0.5) * ts;
      let cy: number;
      if (item.asset === 'MONITOR_BACK') {
        cy = item.row * ts + 10;
      } else if (item.asset === 'MONITOR_PORTRAIT_BACK') {
        cy = item.row * ts + 9;
      } else if (item.asset === 'PC_BACK') {
        cy = item.row * ts + 4;
      } else if (item.asset.startsWith('PC_')) {
        cy = item.row * ts + 14;
      } else {
        cy = item.row * ts + 12;
      }
      if (sprite) {
        if (active) {
          ctx.drawImage(sprite, cx - 28, cy - 28);
        } else {
          ctx.save();
          ctx.globalAlpha = 0.22;
          ctx.drawImage(sprite, cx - 28, cy - 28);
          ctx.restore();
        }
      } else {
        ctx.save();
        if (!active) ctx.globalAlpha = 0.22;
        paintRadial(ctx, cx, cy, 28, [
          [0, 'rgba(125, 211, 252, 0.24)'],
          [0.55, 'rgba(253, 224, 150, 0.10)'],
          [1, 'rgba(0, 0, 0, 0)'],
        ]);
        ctx.restore();
      }
      continue;
    }

    if (isDeskLampAsset(item.asset)) {
      const seatOccupied = Boolean(item.seatId && seatAgentMap.has(item.seatId));
      if (!sim.isDeskLampOn(item.id, seatOccupied, 'dark')) continue;
      const img = atlas.furniture.DESK_LAMP_ON ?? atlas.furniture[item.asset];
      const drawW = img ? img.naturalWidth || item.w * ts : item.w * ts;
      const drawH = img ? img.naturalHeight || item.h * ts : item.h * ts;
      const drawX = item.col * ts;
      const drawY = tabletopDrawY(item, map, atlas, ts, drawH) + (item.drawOffsetY ?? 0);
      const glowOffsetX = isDeskLampFlipped(item, map) ? drawW - 6 : 6;
      paintRadial(ctx, drawX + glowOffsetX, drawY + 7, 18, [
        [0, 'rgba(253, 224, 150, 0.30)'],
        [0.55, 'rgba(251, 191, 36, 0.12)'],
        [1, 'rgba(0, 0, 0, 0)'],
      ]);
    }
  }

  ctx.restore();
}

export function bubbleColors(
  kind: AgentBubble['kind'],
  theme: OfficeTheme,
): {bg: string; border: string; fg: string} {
  const dark = theme === 'dark';
  switch (kind) {
    case 'error':
      return {bg: '#ef4444', border: '#991b1b', fg: '#ffffff'};
    case 'needs_input':
      return {
        bg: dark ? '#92400e' : '#fde68a',
        border: dark ? '#fbbf24' : '#d97706',
        fg: dark ? '#fffbeb' : '#78350f',
      };
    case 'rescue':
      return {bg: dark ? '#7c2d12' : '#ffedd5', border: '#f97316', fg: dark ? '#fed7aa' : '#9a3412'};
    case 'handoff':
      return {bg: dark ? '#0c4a6e' : '#e0f2fe', border: '#0ea5e9', fg: dark ? '#bae6fd' : '#075985'};
    case 'lock':
      return {bg: dark ? '#713f12' : '#fef9c3', border: '#eab308', fg: dark ? '#fef08a' : '#854d0e'};
    case 'done':
      return {bg: dark ? '#14532d' : '#dcfce7', border: '#22c55e', fg: dark ? '#bbf7d0' : '#166534'};
    case 'heart':
      return {bg: dark ? '#831843' : '#fce7f3', border: '#ec4899', fg: dark ? '#fbcfe8' : '#be185d'};
    case 'thinking':
      return {bg: dark ? '#312e81' : '#eef2ff', border: '#818cf8', fg: dark ? '#e0e7ff' : '#3730a3'};
    case 'social':
      return {bg: dark ? '#134e4a' : '#f0fdfa', border: '#14b8a6', fg: dark ? '#ccfbf1' : '#115e59'};
    case 'rps':
      return {bg: dark ? '#78350f' : '#fffbeb', border: '#f59e0b', fg: dark ? '#fef3c7' : '#92400e'};
    case 'drag':
      return {bg: dark ? '#4c1d95' : '#f5f3ff', border: '#a78bfa', fg: dark ? '#ede9fe' : '#5b21b6'};
    default:
      return dark
        ? {bg: 'rgba(15, 23, 42, 0.92)', border: '#475569', fg: '#f1f5f9'}
        : {bg: 'rgba(255, 255, 255, 0.94)', border: '#64748b', fg: '#0f172a'};
  }
}

export function computeNeedsInputBubbleBobY(
  simTime: number,
  zoom: number,
  reducedMotion: boolean,
): number {
  if (reducedMotion) return 0;
  const amplitude = Math.max(1.5, Math.min(3, zoom * 1.25));
  return Math.round(Math.sin(simTime * 5) * amplitude);
}

function isReducedMotionActive(view: Pick<OfficeViewState, 'reducedMotion'>): boolean {
  if (typeof view.reducedMotion === 'boolean') return view.reducedMotion;
  if (typeof document !== 'undefined') {
    const attr = document.documentElement?.dataset?.reducedMotion;
    if (attr === 'true') return true;
    if (attr === 'false') return false;
  }
  if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    return Boolean(window.matchMedia('(prefers-reduced-motion: reduce)')?.matches);
  }
  return false;
}

function drawPixelBubble(
  ctx: CanvasRenderingContext2D,
  screenX: number,
  screenY: number,
  bubble: AgentBubble,
  theme: OfficeTheme,
  zoom: number,
): void {
  const fontSize = zoom >= 2 ? 10 : 9;
  const font = `600 ${fontSize}px ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "PingFang SC", sans-serif`;
  ctx.save();
  ctx.font = font;
  const text = bubble.text;
  const textWidth = measureTextWidth(ctx, font, text);
  const padX = 5;
  const boxW = Math.max(18, textWidth + padX * 2);
  const boxH = fontSize + 7;
  const bx = Math.round(screenX - boxW / 2);
  const by = Math.round(screenY - boxH - 4);
  const palette = bubbleColors(bubble.kind, theme);

  // Fade slightly during final 0.25s of finite bubbles.
  if (Number.isFinite(bubble.ttl) && bubble.ttl < 0.25) {
    ctx.globalAlpha = Math.max(0.15, bubble.ttl / 0.25);
  }

  // Pixel-cornered box (cut 1px corners).
  ctx.fillStyle = palette.border;
  ctx.fillRect(bx + 1, by, boxW - 2, boxH);
  ctx.fillRect(bx, by + 1, boxW, boxH - 2);

  ctx.fillStyle = palette.bg;
  ctx.fillRect(bx + 1, by + 1, boxW - 2, boxH - 2);

  // Tail triangle
  const tx = Math.round(screenX);
  const ty = by + boxH;
  ctx.fillStyle = palette.border;
  ctx.fillRect(tx - 3, ty, 6, 2);
  ctx.fillRect(tx - 1, ty + 2, 2, 2);
  ctx.fillStyle = palette.bg;
  ctx.fillRect(tx - 2, ty - 1, 4, 2);

  // Text
  ctx.fillStyle = palette.fg;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(text, Math.round(screenX), Math.round(by + boxH / 2 + 0.5));
  ctx.restore();
}

function drawDeskPropBubble(
  ctx: CanvasRenderingContext2D,
  screenX: number,
  screenY: number,
  bubble: DeskPropBubble,
  zoom: number,
): void {
  const alpha = Math.max(0, Math.min(1, bubble.alpha));
  if (alpha <= 0) return;

  const fontSize = zoom >= 2 ? 9 : 8;
  const font = `600 ${fontSize}px ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "PingFang SC", sans-serif`;
  ctx.save();
  ctx.globalAlpha = alpha;
  ctx.font = font;
  const textWidth = measureTextWidth(ctx, font, bubble.text);
  const padX = 4;
  const boxW = Math.max(16, textWidth + padX * 2);
  const boxH = fontSize + 5;
  const bx = Math.round(screenX - boxW / 2);
  const by = Math.round(screenY - boxH - 4);

  const border = '#1e293b';
  const bg = 'rgba(255, 255, 255, 0.96)';
  const fg = '#0f172a';

  // Compact pixel-rounded white box with 1px dark border
  ctx.fillStyle = border;
  ctx.fillRect(bx + 1, by, boxW - 2, boxH);
  ctx.fillRect(bx, by + 1, boxW, boxH - 2);

  ctx.fillStyle = bg;
  ctx.fillRect(bx + 1, by + 1, boxW - 2, boxH - 2);

  // Small bottom pointer triangle
  const tx = Math.round(screenX);
  const ty = by + boxH;
  ctx.fillStyle = border;
  ctx.fillRect(tx - 2, ty, 4, 1);
  ctx.fillRect(tx - 1, ty + 1, 2, 2);
  ctx.fillStyle = bg;
  ctx.fillRect(tx - 1, ty - 1, 2, 2);

  // Text
  ctx.fillStyle = fg;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(bubble.text, Math.round(screenX), Math.round(by + boxH / 2 + 0.5));
  ctx.restore();
}

function shortAgentLabel(agent: AgentEntity): string {
  const raw = agent.taskId || resolveBuiltinRoleLabel(agent.displayRole, agent.roleLabel);
  return raw.length > 10 ? `${raw.slice(0, 9)}…` : raw;
}

function agentNameText(agent: AgentEntity, compact: boolean): string {
  if (compact && agent.source === 'idle' && !agent.taskId) {
    return compactRoleLabel(agent.displayRole);
  }
  const base = shortAgentLabel(agent);
  if (!compact && agent.source === 'external' && agent.externalSession) {
    return `[${agent.externalSession.client_label}] ${base}`;
  }
  return base;
}

function agentLabelHeight(zoom: number, compact: boolean): number {
  const fontSize = zoom >= 2 ? 10 : 9;
  if (compact) {
    const compactSize = Math.max(8, fontSize - 1);
    return compactSize + 2;
  }
  return fontSize + 5;
}

function resolveAgentLabelScreenY(
  agent: AgentEntity,
  visualY: number,
  map: OfficeMap,
  tf: OfficeTransform,
  cssH: number,
  compact: boolean,
  seatById: Map<string, SeatSlot>,
  furnitureById: Map<string, FurniturePlacement>,
): number {
  const syFoot = tf.offsetY + visualY * tf.zoom;
  if (agent.seatId === null || agent.action === 'dragged' || agent.path.length > 0) {
    return syFoot;
  }
  const seat = seatById.get(agent.seatId);
  if (
    !seat ||
    seat.facing !== 'down' ||
    agent.tileCol !== seat.chairCoord.col ||
    agent.tileRow !== seat.chairCoord.row
  ) {
    return syFoot;
  }
  const desk = furnitureById.get(`${seat.id}-desk`);
  const deskRow = desk ? desk.row : seat.chairCoord.row + 1;
  const deskH = desk ? desk.h : 2;
  const worldY = (deskRow + deskH) * map.tileSize - 7;
  const rawScreenY = tf.offsetY + worldY * tf.zoom;
  const labelH = agentLabelHeight(tf.zoom, compact);
  return Math.min(rawScreenY, Math.max(0, cssH - labelH - 2));
}

function drawAgentLabel(
  ctx: CanvasRenderingContext2D,
  screenX: number,
  screenY: number,
  agent: AgentEntity,
  isSelected: boolean,
  theme: OfficeTheme,
  zoom: number,
  compact: boolean,
  mixedRuns = false,
): void {
  const fontSize = zoom >= 2 ? 10 : 9;
  const label = agentNameText(agent, compact);
  const isTask = isDispatcherTaskAgent(agent);
  const isDimmedOtherRun = mixedRuns && isTask && !agent.isCurrentRun && !isSelected;
  const isCurrentRunAccent = mixedRuns && isTask && agent.isCurrentRun;
  ctx.save();
  if (isDimmedOtherRun) ctx.globalAlpha = 0.68;
  if (compact) {
    const compactSize = Math.max(8, fontSize - 1);
    const font = `500 ${compactSize}px ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "PingFang SC", sans-serif`;
    ctx.font = font;
    const textW = measureTextWidth(ctx, font, label);
    const padX = 3;
    const padY = 1;
    const boxW = textW + padX * 2;
    const boxH = compactSize + padY * 2;
    const bx = Math.round(screenX - boxW / 2);
    const by = Math.round(screenY + 2);
    ctx.fillStyle = theme === 'dark' ? 'rgba(15, 23, 42, 0.56)' : 'rgba(255, 255, 255, 0.72)';
    ctx.fillRect(bx, by, boxW, boxH);
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillStyle = isCurrentRunAccent
      ? theme === 'dark'
        ? 'rgba(226, 232, 240, 0.94)'
        : 'rgba(15, 23, 42, 0.92)'
      : theme === 'dark'
        ? 'rgba(226, 232, 240, 0.86)'
        : 'rgba(30, 41, 59, 0.82)';
    ctx.fillText(label, Math.round(screenX), Math.round(by + boxH / 2 + 0.5));
    ctx.restore();
    return;
  }
  const font = `500 ${fontSize}px ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "PingFang SC", sans-serif`;
  ctx.font = font;
  const textW = measureTextWidth(ctx, font, label);
  const dotSize = 5;
  const padX = 4;
  const boxW = padX + dotSize + 3 + textW + padX;
  const boxH = fontSize + 5;
  const bx = Math.round(screenX - boxW / 2);
  const by = Math.round(screenY + 2);
  const dark = theme === 'dark';

  ctx.fillStyle = isSelected
    ? dark
      ? 'rgba(30, 58, 138, 0.92)'
      : 'rgba(219, 234, 254, 0.95)'
    : dark
      ? 'rgba(15, 23, 42, 0.78)'
      : 'rgba(255, 255, 255, 0.84)';
  ctx.fillRect(bx, by, boxW, boxH);

  const accent = agentAccent(agent);
  ctx.strokeStyle =
    isSelected || isCurrentRunAccent
      ? accent
      : dark
        ? 'rgba(100, 116, 139, 0.55)'
        : 'rgba(148, 163, 184, 0.65)';
  ctx.lineWidth = 1;
  ctx.strokeRect(bx + 0.5, by + 0.5, boxW - 1, boxH - 1);

  ctx.fillStyle = accent;
  ctx.fillRect(bx + padX, Math.round(by + (boxH - dotSize) / 2), dotSize, dotSize);

  ctx.fillStyle = dark ? '#e2e8f0' : '#1e293b';
  ctx.textAlign = 'left';
  ctx.textBaseline = 'middle';
  ctx.fillText(label, bx + padX + dotSize + 3, Math.round(by + boxH / 2 + 0.5));
  ctx.restore();
}

function drawGlassSegment(
  ctx: CanvasRenderingContext2D,
  span: GlassPartitionSpan,
  row: number,
  map: OfficeMap,
  theme: OfficeTheme,
): void {
  const ts = map.tileSize;
  const bounds = getGlassPartitionBounds(span, ts);
  const pal = getGlassPartitionPalette(theme);
  const x = bounds.x;
  const y = row * ts;
  const w = bounds.width;

  // 1. Back-wall anchor section extending above the baseboard (y = 20..31 for minRow = 2, ts = 16).
  if (row === span.minRow) {
    const wy = bounds.topY;
    const wallH = y - wy;
    if (wallH > 0) {
      // Top aluminum wall-anchor cap
      ctx.fillStyle = pal.frameOuter;
      ctx.fillRect(x, wy, w, 1);
      if (wallH >= 2) {
        ctx.fillStyle = pal.hardwareCap;
        ctx.fillRect(x, wy + 1, w, 1);
        ctx.fillStyle = pal.frameHighlight;
        ctx.fillRect(x + 1, wy + 1, 2, 1);
      }
      if (wallH >= 3) {
        ctx.fillStyle = pal.frameMain;
        ctx.fillRect(x, wy + 2, w, 1);
      }

      // Upper glass pane bridging wall anchor down to the baseboard
      const glassWallTop = wy + 3;
      const glassWallH = y - glassWallTop;
      if (glassWallH > 0) {
        ctx.fillStyle = pal.frameMain;
        ctx.fillRect(x, glassWallTop, 1, glassWallH);
        ctx.fillStyle = pal.frameOuter;
        ctx.fillRect(x + 3, glassWallTop, 1, glassWallH);

        ctx.fillStyle = pal.glassBody;
        ctx.fillRect(x + 1, glassWallTop, 1, glassWallH);
        ctx.fillStyle = pal.glassDepth;
        ctx.fillRect(x + 2, glassWallTop, 1, glassWallH);

        if (glassWallH >= 5) {
          ctx.fillStyle = pal.glassHighlight;
          ctx.fillRect(x + 1, glassWallTop + 2, 1, 2);
          ctx.fillStyle = pal.glassSheen;
          ctx.fillRect(x + 2, glassWallTop + 4, 1, 2);
        }

        // Baseboard-level wall anchor cleat
        if (glassWallH >= 2) {
          ctx.fillStyle = pal.hardwareCap;
          ctx.fillRect(x, y - 2, 1, 2);
          ctx.fillRect(x + 3, y - 2, 1, 2);
        }
      }
    }
  }

  // Soft 1px ground cast shadow along the +x side (stays clear of planner-plant and planner-shelf).
  ctx.fillStyle = pal.floorShadow;
  ctx.fillRect(x + w, y, 1, ts);

  // 2. Front-end closing aluminum post + base plate on the bottom row (row === maxRow, ending at y = 96).
  if (row === span.maxRow) {
    const leadGlassH = Math.min(3, ts);
    if (leadGlassH > 0) {
      ctx.fillStyle = pal.frameMain;
      ctx.fillRect(x, y, 1, leadGlassH);
      ctx.fillStyle = pal.frameOuter;
      ctx.fillRect(x + 3, y, 1, leadGlassH);
      ctx.fillStyle = pal.glassBody;
      ctx.fillRect(x + 1, y, 1, leadGlassH);
      ctx.fillStyle = pal.glassDepth;
      ctx.fillRect(x + 2, y, 1, leadGlassH);
      if (row > span.minRow) {
        ctx.fillStyle = pal.jointClip;
        ctx.fillRect(x + 1, y, 2, 1);
        ctx.fillStyle = pal.frameHighlight;
        ctx.fillRect(x, y, 1, 1);
        ctx.fillStyle = pal.hardwareCap;
        ctx.fillRect(x + 3, y, 1, 1);
      }
    }

    const postTopY = y + leadGlassH;
    const basePlateTopY = y + ts - 3;
    const postShaftTopY = postTopY + 2;
    const postShaftH = Math.max(0, basePlateTopY - postShaftTopY);

    // 2px 2.5D top cap of the end post
    if (postTopY < y + ts) {
      ctx.fillStyle = pal.frameOuter;
      ctx.fillRect(x, postTopY, w, 1);
    }
    if (postTopY + 1 < y + ts) {
      ctx.fillStyle = pal.hardwareCap;
      ctx.fillRect(x, postTopY + 1, w, 1);
      ctx.fillStyle = pal.frameHighlight;
      ctx.fillRect(x + 1, postTopY + 1, 2, 1);
    }

    // Vertical aluminum post shaft with specular edge bevel for clear vertical height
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

    // 2px metallic base mounting plate + 1px tight contact shadow at the floor line
    if (basePlateTopY >= y) {
      ctx.fillStyle = pal.hardwareCap;
      ctx.fillRect(x, basePlateTopY, w, 1);
      ctx.fillStyle = pal.frameHighlight;
      ctx.fillRect(x + 1, basePlateTopY, 2, 1);
      ctx.fillStyle = pal.frameOuter;
      ctx.fillRect(x, basePlateTopY + 1, w, 1);
      ctx.fillStyle = pal.postBaseShadow;
      ctx.fillRect(x, basePlateTopY + 2, w, 1);
    }
    return;
  }

  // 3. Continuous translucent cool-cyan glass elevation across interior rows (no chunky horizontal bars).
  ctx.fillStyle = pal.frameMain;
  ctx.fillRect(x, y, 1, ts);
  ctx.fillStyle = pal.frameOuter;
  ctx.fillRect(x + 3, y, 1, ts);

  // Subtle brushed aluminum edge highlight accent
  if (ts >= 8) {
    ctx.fillStyle = pal.frameHighlight;
    ctx.fillRect(x, y + 4, 1, 3);
  }

  // Translucent 2-layer glass core
  ctx.fillStyle = pal.glassBody;
  ctx.fillRect(x + 1, y, 1, ts);
  ctx.fillStyle = pal.glassDepth;
  ctx.fillRect(x + 2, y, 1, ts);

  // Delicate staggered specular highlights along the glass pane
  const hiOffset = (row - span.minRow) % 2 === 0 ? 3 : 5;
  if (hiOffset + 4 < ts) {
    ctx.fillStyle = pal.glassHighlight;
    ctx.fillRect(x + 1, y + hiOffset, 1, 3);
    ctx.fillStyle = pal.glassSheen;
    ctx.fillRect(x + 2, y + hiOffset + 2, 1, 2);
  }
  if (ts >= 14) {
    ctx.fillStyle = pal.glassSheen;
    ctx.fillRect(x + 1, y + 11, 1, 3);
  }

  // Very faint 1px micro-clip at tile seam (row > minRow) preserving continuous glass feel
  if (row > span.minRow) {
    ctx.fillStyle = pal.jointClip;
    ctx.fillRect(x + 1, y, 2, 1);
    ctx.fillStyle = pal.frameHighlight;
    ctx.fillRect(x, y, 1, 1);
    ctx.fillStyle = pal.hardwareCap;
    ctx.fillRect(x + 3, y, 1, 1);
  }
}

function drawNightWindowAmbient(
  ctx: CanvasRenderingContext2D,
  map: OfficeMap,
  simTime: number,
): void {
  const ts = map.tileSize;
  ctx.save();
  for (const item of map.furniture) {
    if (!isWindowAsset(item.asset)) continue;
    const baseX = item.col * ts;
    const baseY = item.row * ts;
    const seed = hashString(item.id);
    const moonWin = isMoonWindow(item, map);
    const glass = getWindowGlassRect(item, map);
    const glassBottom = glass.y + glass.h;

    // 1. Sparse slow-twinkling stars strictly inside the single glass pane above the horizon.
    const starTarget = 2 + (seed % 3); // 2..4 stars per window
    const usedStars = new Set<number>();
    let placedStars = 0;
    const upperSkyH = Math.max(1, Math.min(glass.h, 14));
    for (let attempt = 0; attempt < 24 && placedStars < starTarget; attempt++) {
      const h = hashInt(seed + attempt * 137 + 11);
      const lx = glass.x + ((h >>> 3) % glass.w);
      const ly = glass.y + ((h >>> 8) % (attempt < 16 ? upperSkyH : glass.h));
      const coordKey = lx * 32 + ly;
      if (usedStars.has(coordKey)) continue;
      if (!isInsideGlassRect(lx, ly, glass)) continue;
      if (moonWin && isInsideMoonZone(lx, ly)) continue;
      const worldX = baseX + lx;
      if (ly >= panoramaHorizonY(worldX, map) - 1) continue;

      usedStars.add(coordKey);
      const phase = ((h >>> 14) % 628) / 100;
      const twinkle = 0.5 + 0.5 * Math.sin(simTime * 0.7 + phase);
      placedStars += 1;
      if (twinkle < 0.16) continue;
      const alpha = (0.28 + 0.62 * twinkle).toFixed(2);
      ctx.fillStyle =
        (h & 1) === 0
          ? `rgba(224, 242, 254, ${alpha})`
          : `rgba(255, 251, 235, ${alpha})`;
      ctx.fillRect(baseX + lx, baseY + ly, 1, 1);
    }

    // 2. Ultra-slow distant building window light toggles (1..2 per window, 8..16s cycle).
    const lightTarget = 1 + ((seed >>> 3) % 2); // 1..2 lights per window
    const usedLights = new Set<number>();
    let placedLights = 0;
    const lowerStart = Math.max(glass.y, 15);
    const lowerH = Math.max(1, glassBottom - 1 - lowerStart);
    for (let attempt = 0; attempt < 28 && placedLights < lightTarget; attempt++) {
      const h = hashInt(seed + attempt * 211 + 59);
      const lx = glass.x + 1 + ((h >>> 3) % Math.max(1, glass.w - 2));
      const ly = lowerStart + ((h >>> 8) % lowerH);
      const coordKey = lx * 32 + ly;
      if (usedLights.has(coordKey)) continue;
      if (!isInsideGlassRect(lx, ly, glass) || ly > glassBottom - 2) continue;
      const worldX = baseX + lx;
      if (panoramaUrbanFactor(worldX, map) < 0.35) continue;
      const horizonY = panoramaHorizonY(worldX, map);
      if (ly <= horizonY + 1) continue;

      usedLights.add(coordKey);
      placedLights += 1;
      const period = 8 + ((h >>> 14) % 9); // 8..16 seconds
      const offset = (((h >>> 20) % 100) / 100) * period;
      const cycle = ((simTime + offset) % period) / period;
      const wave = 0.5 + 0.5 * Math.sin(cycle * Math.PI * 2);
      if (wave > 0.52) {
        const alpha = Math.min(0.92, (wave - 0.52) * 1.9).toFixed(2);
        ctx.fillStyle = `rgba(253, 224, 71, ${alpha})`;
        ctx.fillRect(baseX + lx, baseY + ly, 1, 1);
      } else {
        const alpha = Math.min(0.75, (0.52 - wave) * 1.5).toFixed(2);
        ctx.fillStyle = `rgba(10, 18, 36, ${alpha})`;
        ctx.fillRect(baseX + lx, baseY + ly, 1, 1);
      }
    }
  }
  ctx.restore();
}

export interface RgbColor {
  r: number;
  g: number;
  b: number;
}

export interface StageBackdrop {
  css: string;
  rgb: RgbColor;
}

export interface SideFeatherSpec {
  edge: number;
  outW: number;
  inW: number;
}

export interface VerticalFeatherSpec {
  edge: number;
  featherH: number;
}

export interface EdgeFeatherParams {
  left: SideFeatherSpec | null;
  right: SideFeatherSpec | null;
  top: VerticalFeatherSpec | null;
  bottom: VerticalFeatherSpec | null;
}

const DARK_BACKDROP_FALLBACK: StageBackdrop = {
  css: '#181818',
  rgb: {r: 24, g: 24, b: 24},
};

const LIGHT_BACKDROP_FALLBACK: StageBackdrop = {
  css: '#f4f1ea',
  rgb: {r: 244, g: 241, b: 234},
};

function clampByte(n: number): number {
  return Math.max(0, Math.min(255, Math.round(n)));
}

export function parseCssColorToRgb(color: string | null | undefined): RgbColor | null {
  if (!color) return null;
  const raw = color.trim().toLowerCase();
  if (!raw || raw === 'transparent' || raw === 'none') return null;

  if (raw.startsWith('#')) {
    const hex = raw.slice(1);
    if (hex.length === 3 || hex.length === 4) {
      if (hex.length === 4 && parseInt(hex[3] + hex[3], 16) === 0) return null;
      const r = parseInt(hex[0] + hex[0], 16);
      const g = parseInt(hex[1] + hex[1], 16);
      const b = parseInt(hex[2] + hex[2], 16);
      if (Number.isNaN(r) || Number.isNaN(g) || Number.isNaN(b)) return null;
      return {r, g, b};
    }
    if (hex.length === 6 || hex.length === 8) {
      if (hex.length === 8 && parseInt(hex.slice(6, 8), 16) === 0) return null;
      const r = parseInt(hex.slice(0, 2), 16);
      const g = parseInt(hex.slice(2, 4), 16);
      const b = parseInt(hex.slice(4, 6), 16);
      if (Number.isNaN(r) || Number.isNaN(g) || Number.isNaN(b)) return null;
      return {r, g, b};
    }
    return null;
  }

  const fnMatch = /^rgba?\(\s*([^)]+)\s*\)$/.exec(raw);
  if (!fnMatch) return null;
  const body = fnMatch[1];
  const slashParts = body.split('/');
  const rgbPart = slashParts[0].trim();
  const channels = rgbPart.includes(',')
    ? rgbPart.split(',').map((s) => s.trim())
    : rgbPart.split(/\s+/);
  if (channels.length < 3) return null;

  let alpha = 1;
  if (slashParts.length === 2) {
    alpha = parseFloat(slashParts[1].trim());
  } else if (channels.length >= 4) {
    alpha = parseFloat(channels[3]);
  }
  if (!Number.isFinite(alpha) || alpha <= 0) return null;

  const r = parseFloat(channels[0]);
  const g = parseFloat(channels[1]);
  const b = parseFloat(channels[2]);
  if (!Number.isFinite(r) || !Number.isFinite(g) || !Number.isFinite(b)) return null;
  return {r: clampByte(r), g: clampByte(g), b: clampByte(b)};
}

function rgbaOf(rgb: RgbColor, alpha: number): string {
  return `rgba(${rgb.r}, ${rgb.g}, ${rgb.b}, ${alpha})`;
}

export function resolveStageBackdropColor(
  ctx: Pick<CanvasRenderingContext2D, 'canvas'> | null | undefined,
  theme: OfficeTheme,
): StageBackdrop {
  if (typeof window !== 'undefined' && typeof window.getComputedStyle === 'function') {
    let el: HTMLElement | null = ctx?.canvas?.parentElement ?? null;
    for (let depth = 0; el && depth < 5; depth++) {
      const bg = window.getComputedStyle(el).backgroundColor;
      const parsed = parseCssColorToRgb(bg);
      if (parsed) return {css: bg, rgb: parsed};
      el = el.parentElement;
    }
  }
  return theme === 'dark' ? DARK_BACKDROP_FALLBACK : LIGHT_BACKDROP_FALLBACK;
}

export function computeEdgeFeatherParams(
  cssW: number,
  cssH: number,
  tf: OfficeTransform,
): EdgeFeatherParams {
  const leftEdge = tf.offsetX;
  const rightEdge = tf.offsetX + tf.scaledWidth;
  const topEdge = tf.offsetY;
  const bottomEdge = tf.offsetY + tf.scaledHeight;

  const sideGapThreshold = 8 * tf.zoom;
  const inW = Math.min(28 * tf.zoom, Math.max(16, Math.floor(tf.scaledWidth * 0.07)));
  const left: SideFeatherSpec | null =
    leftEdge > sideGapThreshold
      ? {
          edge: leftEdge,
          outW: Math.min(Math.max(24, Math.floor(leftEdge * 0.72)), 96),
          inW,
        }
      : null;

  const rightGap = cssW - rightEdge;
  const right: SideFeatherSpec | null =
    rightGap > sideGapThreshold
      ? {
          edge: rightEdge,
          outW: Math.min(Math.max(24, Math.floor(rightGap * 0.72)), 96),
          inW,
        }
      : null;

  const vFeatherH = Math.min(18, Math.max(10, Math.floor(tf.scaledHeight * 0.06)));
  const top: VerticalFeatherSpec | null = topEdge > 1 ? {edge: topEdge, featherH: vFeatherH} : null;
  const bottom: VerticalFeatherSpec | null =
    bottomEdge < cssH - 1 ? {edge: bottomEdge, featherH: vFeatherH} : null;

  return {left, right, top, bottom};
}

function drawExtensionColumn(
  ctx: CanvasRenderingContext2D,
  map: OfficeMap,
  atlas: OfficeImageAtlas,
  theme: OfficeTheme,
  col: number,
  srcCol: number,
): void {
  const ts = map.tileSize;
  const x = col * ts;
  if (atlas.wall) {
    ctx.drawImage(atlas.wall, 32, 64, 16, 32, x, 0, ts, ts * 2);
  } else {
    ctx.fillStyle = theme === 'dark' ? '#334155' : '#cbd5e1';
    ctx.fillRect(x, 0, ts, 6);
    ctx.fillStyle = theme === 'dark' ? '#475569' : '#f1f5f9';
    ctx.fillRect(x, 6, ts, ts * 2 - 8);
    ctx.fillStyle = theme === 'dark' ? '#1e293b' : '#94a3b8';
    ctx.fillRect(x, ts * 2 - 2, ts, 2);
  }
  drawWallPlasterAndTrim(ctx, x, ts, ts, theme);

  for (let row = 2; row < map.rows; row++) {
    const kind = map.floorGrid[row]?.[srcCol] ?? 'floor_0';
    drawFloorTile(ctx, col, row, ts, kind, theme);
  }

  for (let row = 2; row < map.rows; row++) {
    const carpetKind = map.carpetGrid[row]?.[srcCol];
    if (!carpetKind) continue;
    let mask = 2 | 8;
    if (map.carpetGrid[row - 1]?.[srcCol] === carpetKind) mask |= 1;
    if (map.carpetGrid[row + 1]?.[srcCol] === carpetKind) mask |= 4;
    drawWovenCarpetTile(ctx, col, row, ts, carpetKind, mask, theme);
  }

  drawWallBaseboardAndAo(ctx, x, ts, ts, theme);
}

function drawSideExtensions(
  ctx: CanvasRenderingContext2D,
  map: OfficeMap,
  atlas: OfficeImageAtlas,
  theme: OfficeTheme,
  cssW: number,
  tf: OfficeTransform,
): {leftCols: number; rightCols: number} {
  const ts = map.tileSize;
  const tileCssW = ts * tf.zoom;
  const leftEdge = tf.offsetX;
  const rightEdge = tf.offsetX + tf.scaledWidth;

  const sideGapThreshold = 8 * tf.zoom;

  let leftCols = 0;
  if (leftEdge > sideGapThreshold) {
    leftCols = Math.ceil(leftEdge / tileCssW);
    for (let col = -leftCols; col < 0; col++) {
      drawExtensionColumn(ctx, map, atlas, theme, col, 0);
    }
  }

  let rightCols = 0;
  if (cssW - rightEdge > sideGapThreshold) {
    rightCols = Math.ceil((cssW - rightEdge) / tileCssW);
    const edgeSrc = Math.max(0, map.cols - 1);
    for (let col = map.cols; col < map.cols + rightCols; col++) {
      drawExtensionColumn(ctx, map, atlas, theme, col, edgeSrc);
    }
  }

  return {leftCols, rightCols};
}

function drawEdgeFeathering(
  ctx: CanvasRenderingContext2D,
  cssW: number,
  cssH: number,
  tf: OfficeTransform,
  backdrop: StageBackdrop,
): void {
  const params = computeEdgeFeatherParams(cssW, cssH, tf);
  const {rgb, css} = backdrop;

  ctx.save();

  if (params.left) {
    const {edge, outW, inW} = params.left;
    const x0 = edge - outW;
    const x1 = edge + inW;
    if (x0 > 0) {
      ctx.fillStyle = css;
      ctx.fillRect(0, 0, x0, cssH);
    }
    const grad = ctx.createLinearGradient(x0, 0, x1, 0);
    grad.addColorStop(0, rgbaOf(rgb, 1));
    grad.addColorStop(0.35, rgbaOf(rgb, 0.88));
    grad.addColorStop(0.62, rgbaOf(rgb, 0.48));
    grad.addColorStop(0.84, rgbaOf(rgb, 0.14));
    grad.addColorStop(1, rgbaOf(rgb, 0));
    ctx.fillStyle = grad;
    ctx.fillRect(x0, 0, x1 - x0, cssH);
  }

  if (params.right) {
    const {edge, outW, inW} = params.right;
    const x0 = edge + outW;
    const x1 = edge - inW;
    if (x0 < cssW) {
      ctx.fillStyle = css;
      ctx.fillRect(x0, 0, cssW - x0, cssH);
    }
    const grad = ctx.createLinearGradient(x0, 0, x1, 0);
    grad.addColorStop(0, rgbaOf(rgb, 1));
    grad.addColorStop(0.35, rgbaOf(rgb, 0.88));
    grad.addColorStop(0.62, rgbaOf(rgb, 0.48));
    grad.addColorStop(0.84, rgbaOf(rgb, 0.14));
    grad.addColorStop(1, rgbaOf(rgb, 0));
    ctx.fillStyle = grad;
    ctx.fillRect(x1, 0, x0 - x1, cssH);
  }

  if (params.top) {
    const {edge, featherH} = params.top;
    const grad = ctx.createLinearGradient(0, edge, 0, edge + featherH);
    grad.addColorStop(0, rgbaOf(rgb, 0.92));
    grad.addColorStop(0.38, rgbaOf(rgb, 0.45));
    grad.addColorStop(0.75, rgbaOf(rgb, 0.12));
    grad.addColorStop(1, rgbaOf(rgb, 0));
    ctx.fillStyle = grad;
    ctx.fillRect(0, edge, cssW, featherH);
  }

  if (params.bottom) {
    const {edge, featherH} = params.bottom;
    const grad = ctx.createLinearGradient(0, edge, 0, edge - featherH);
    grad.addColorStop(0, rgbaOf(rgb, 0.92));
    grad.addColorStop(0.38, rgbaOf(rgb, 0.45));
    grad.addColorStop(0.75, rgbaOf(rgb, 0.12));
    grad.addColorStop(1, rgbaOf(rgb, 0));
    ctx.fillStyle = grad;
    ctx.fillRect(0, edge - featherH, cssW, featherH);
  }

  ctx.restore();
}

export function renderOfficeCanvas(
  ctx: CanvasRenderingContext2D,
  sim: OfficeSimulation,
  atlas: OfficeImageAtlas,
  view: OfficeViewState,
): void {
  const dpr = view.dpr ?? 1;
  const cssW = view.width ?? ctx.canvas.width / dpr;
  const cssH = view.height ?? ctx.canvas.height / dpr;
  const tf = getOfficeTransform(
    cssW,
    cssH,
    sim.map,
    view.zoom,
    view.panX,
    view.panY ?? 0,
  );

  ctx.save();
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.imageSmoothingEnabled = false;

  // Stage backdrop aligned with host background color
  const stageBackdrop = resolveStageBackdropColor(ctx, view.theme);
  ctx.fillStyle = stageBackdrop.css;
  ctx.fillRect(0, 0, cssW, cssH);

  // Build seatId -> occupant lookup for active PC animation & worker badges.
  const mixedRuns = hasMixedRuns(sim.agents.values());
  const seatAgentMap = new Map<string, AgentEntity>();
  for (const agent of sim.agents.values()) {
    if (agent.seatId) {
      seatAgentMap.set(agent.seatId, agent);
    }
  }

  // World-space pixel rendering
  ctx.save();
  ctx.translate(tf.offsetX, tf.offsetY);
  ctx.scale(tf.zoom, tf.zoom);
  ctx.imageSmoothingEnabled = false;

  // Clean architectural extension in left/right margins (walls + floors only)
  const extCols = drawSideExtensions(ctx, sim.map, atlas, view.theme, cssW, tf);

  // Layer 1: cached walls, zone trim, floors, carpets, and wall-mounted props.
  const backdrop = ensureStaticBackdrop(sim.map, atlas, view.theme);
  if (backdrop) ctx.drawImage(backdrop, 0, 0);
  else drawFloorsCarpetsWalls(ctx, sim.map, atlas, view.theme);

  // Live wall clock overlay so hands stay synchronized with local time even when backdrop is cached.
  const now = new Date();
  for (const item of sim.map.furniture) {
    if (item.asset !== 'CLOCK') continue;
    const clockImg = atlas.furniture.CLOCK;
    const clockH = clockImg ? clockImg.naturalHeight || item.h * sim.map.tileSize : item.h * sim.map.tileSize;
    const clockX = item.col * sim.map.tileSize + getFurnitureDrawOffsetX(item);
    const clockY = (item.row + item.h) * sim.map.tileSize - clockH + (item.drawOffsetY ?? 0);
    drawLiveClockHands(ctx, clockX, clockY, now);
  }

  // Drag drop-zone floor highlight
  const dropTarget = sim.dragState?.dropTarget ?? null;
  if (dropTarget) {
    const hl = dropTarget.highlight;
    ctx.save();
    ctx.fillStyle = view.theme === 'dark' ? 'rgba(56, 189, 248, 0.16)' : 'rgba(14, 165, 233, 0.14)';
    ctx.fillRect(hl.x, hl.y, hl.w, hl.h);
    ctx.strokeStyle = view.theme === 'dark' ? 'rgba(125, 211, 252, 0.85)' : 'rgba(2, 132, 199, 0.8)';
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 2]);
    ctx.strokeRect(hl.x + 0.5, hl.y + 0.5, Math.max(1, hl.w - 1), Math.max(1, hl.h - 1));
    ctx.restore();
  }

  // Layer 2 (+ Layer 3 selection ring & carried paper): Z-order sorted drawables
  interface Drawable {
    sortY: number;
    subOrder: number;
    draw: () => void;
  }

  const drawables: Drawable[] = [];

  for (const item of sim.map.furniture) {
    if (isWallMounted(item)) continue;
    const activeSeatAgent = item.seatId ? seatAgentMap.get(item.seatId) ?? null : null;
    drawables.push({
      sortY: item.sortY,
      subOrder: item.subOrder,
      draw: () =>
        drawFurnitureItem(ctx, item, sim.map, atlas, activeSeatAgent, sim.simTime, view.theme, sim),
    });
  }

  const ts = sim.map.tileSize;
  for (const span of sim.map.glassPartitions) {
    for (let row = span.minRow; row <= span.maxRow; row++) {
      const glassRow = row;
      drawables.push({
        sortY: (glassRow + 1) * ts,
        subOrder: 2,
        draw: () => drawGlassSegment(ctx, span, glassRow, sim.map, view.theme),
      });
    }
  }

  for (const agent of sim.agents.values()) {
    const isSelected = agent.isSelected || (view.selectedKey != null && agent.key === view.selectedKey);
    const isHovered = view.hoveredKey != null && agent.key === view.hoveredKey;
    const isDragged = sim.dragState?.agentKey === agent.key;
    const isTask = isDispatcherTaskAgent(agent);
    const isCurrentRunHighlight = mixedRuns && isTask && agent.isCurrentRun;
    const drawOpacity =
      mixedRuns && isTask && !agent.isCurrentRun && !isSelected && !isHovered && !isDragged
        ? agent.opacity * 0.62
        : agent.opacity;
    const visualX = getAgentVisualX(agent, sim.map);
    const visualY = getAgentVisualY(agent, sim.map);
    const agentSortY = isDragged ? Number.MAX_SAFE_INTEGER : resolveAgentSortY(agent, visualY, sim.map);
    drawables.push({
      sortY: agentSortY,
      subOrder: 3,
      draw: () => {
        drawSelectionRing(
          ctx,
          agent,
          visualX,
          visualY,
          isSelected,
          isHovered || isDragged,
          sim.simTime,
          view.theme,
          isCurrentRunHighlight,
        );
        drawCharacterSprite(
          ctx,
          agent.displayRole,
          visualX,
          visualY,
          agent.facing,
          agent.frame,
          drawOpacity,
          agent.isBlinking,
          agent.carryingPaper,
          atlas,
          sim.simTime,
          agent.variantIndex,
          agent.dragOffsetY,
        );
      },
    });
  }

  for (const ghost of sim.ghosts) {
    drawables.push({
      sortY: ghost.y,
      subOrder: 3,
      draw: () => {
        drawCharacterSprite(
          ctx,
          ghost.role,
          ghost.x,
          ghost.y,
          ghost.facing,
          ghost.frame,
          0.75,
          false,
          false,
          atlas,
          sim.simTime,
        );
      },
    });
  }

  for (const pet of sim.pets) {
    drawables.push({
      sortY: pet.y,
      subOrder: 3,
      draw: () => drawPetSprite(ctx, pet, atlas),
    });
  }

  drawables.sort((a, b) => (a.sortY !== b.sortY ? a.sortY - b.sortY : a.subOrder - b.subOrder));
  for (const item of drawables) {
    item.draw();
  }

  // Layer 4: Visual effects (matrix spawn, handoff sparkles, rescue pulse)
  drawEffectsLayer(ctx, sim.effects, sim.map);

  // Layer 5: Day/night lighting layer (dark theme veil + warm/screen glows)
  if (view.theme === 'dark') {
    drawNightLightingLayer(ctx, sim, atlas, seatAgentMap);
    if (extCols.leftCols > 0 || extCols.rightCols > 0) {
      const worldW = sim.map.cols * ts;
      const worldH = sim.map.rows * ts;
      ctx.fillStyle = 'rgba(10, 16, 32, 0.28)';
      if (extCols.leftCols > 0) {
        ctx.fillRect(-extCols.leftCols * ts, 0, extCols.leftCols * ts, worldH);
      }
      if (extCols.rightCols > 0) {
        ctx.fillRect(worldW, 0, extCols.rightCols * ts, worldH);
      }
    }
    drawNightWindowAmbient(ctx, sim.map, sim.simTime);
  }

  // Architectural timber end-cap columns enclosing the studio left & right edges.
  drawArchitecturalEndCapPillars(ctx, sim.map, view.theme);

  ctx.restore();

  // Soft edge feathering blending studio margins seamlessly into stage backdrop
  drawEdgeFeathering(ctx, cssW, cssH, tf, stageBackdrop);

  // Layer 6: Crisp screen-space UI overlays (desk prop bubbles, drag hint, status bubbles & name labels)
  const furnitureById = new Map<string, FurniturePlacement>();
  for (const item of sim.map.furniture) furnitureById.set(item.id, item);
  const seatById = new Map<string, SeatSlot>();
  for (const seat of sim.map.seats) seatById.set(seat.id, seat);

  const deskPropBubbles = sim.getActiveDeskPropBubbles();
  if (deskPropBubbles.length > 0) {
    for (const bubble of deskPropBubbles) {
      const item = furnitureById.get(bubble.itemId);
      if (!item) continue;
      const img = atlas.furniture[item.asset];
      const drawH = img ? img.naturalHeight || item.h * ts : item.h * ts;
      const worldX = (item.col + item.w / 2) * ts;
      const worldTopY = tabletopDrawY(item, sim.map, atlas, ts, drawH) + (item.drawOffsetY ?? 0);
      const sx = tf.offsetX + worldX * tf.zoom;
      const sy = tf.offsetY + (worldTopY + 1) * tf.zoom;
      drawDeskPropBubble(ctx, sx, sy, bubble, tf.zoom);
    }
  }

  if (dropTarget) {
    const hx = tf.offsetX + (dropTarget.highlight.x + dropTarget.highlight.w / 2) * tf.zoom;
    const hy = tf.offsetY + dropTarget.highlight.y * tf.zoom;
    drawPixelBubble(
      ctx,
      hx,
      Math.max(24, hy),
      {kind: 'drag', text: dropTarget.label, ttl: Infinity, maxTtl: Infinity},
      view.theme,
      tf.zoom,
    );
  }

  const reducedMotion = isReducedMotionActive(view);
  const agentsByY = Array.from(sim.agents.values())
    .map((agent) => ({
      agent,
      visualX: getAgentVisualX(agent, sim.map),
      visualY: getAgentVisualY(agent, sim.map),
    }))
    .sort((a, b) => a.visualY - b.visualY);
  for (const {agent, visualX, visualY} of agentsByY) {
    const sx = tf.offsetX + visualX * tf.zoom;
    const syHead = tf.offsetY + (visualY - 26 - agent.dragOffsetY) * tf.zoom;
    const isSelected =
      agent.isSelected || (view.selectedKey != null && agent.key === view.selectedKey);
    const isHovered = view.hoveredKey != null && agent.key === view.hoveredKey;
    const isNeedsInputBubble =
      agent.action === 'needs_input' || agent.bubble?.kind === 'needs_input';
    const fullChrome = agentShowsFullChrome(agent, isSelected, isHovered);
    const syLabel = resolveAgentLabelScreenY(
      agent,
      visualY,
      sim.map,
      tf,
      cssH,
      !fullChrome,
      seatById,
      furnitureById,
    );

    drawAgentLabel(
      ctx,
      sx,
      syLabel,
      agent,
      isSelected || isHovered,
      view.theme,
      tf.zoom,
      !fullChrome,
      mixedRuns,
    );
    const bubbleToDraw: AgentBubble | null =
      agent.bubble ??
      (agent.action === 'needs_input'
        ? {
            kind: 'needs_input',
            text: t('office.bubble.needs_input'),
            ttl: Infinity,
            maxTtl: Infinity,
          }
        : null);
    if (fullChrome && bubbleToDraw) {
      const bobY = isNeedsInputBubble
        ? computeNeedsInputBubbleBobY(sim.simTime, tf.zoom, reducedMotion)
        : 0;
      drawPixelBubble(ctx, sx, syHead + bobY, bubbleToDraw, view.theme, tf.zoom);
    }
  }

  for (const ghost of sim.ghosts) {
    if (!ghost.bubble) continue;
    const sx = tf.offsetX + ghost.x * tf.zoom;
    const syHead = tf.offsetY + (ghost.y - 26) * tf.zoom;
    drawPixelBubble(ctx, sx, syHead, ghost.bubble, view.theme, tf.zoom);
  }

  for (const pet of sim.pets) {
    if (!pet.bubble) continue;
    const sx = tf.offsetX + pet.x * tf.zoom;
    const syHead = tf.offsetY + (pet.y - 20) * tf.zoom;
    drawPixelBubble(ctx, sx, syHead, pet.bubble, view.theme, tf.zoom);
  }

  ctx.restore();
}
