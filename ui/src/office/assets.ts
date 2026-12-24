import type {OfficeCarpetKind, OfficeFloorKind, OfficeFurnitureAsset, OfficeRole, PetKind} from './types.ts';
import {OFFICE_ROLES} from './types.ts';

// esbuild loads these PNGs as data URLs. TypeScript 7 only honors
// `declare module '*.png'` in a file with no imports or exports, so each
// specifier is opted out of module resolution here.
// @ts-expect-error esbuild dataurl
import floor0 from './assets/floors/floor_0.png';
// @ts-expect-error esbuild dataurl
import floor1 from './assets/floors/floor_1.png';
// @ts-expect-error esbuild dataurl
import floor2 from './assets/floors/floor_2.png';
// @ts-expect-error esbuild dataurl
import floor3 from './assets/floors/floor_3.png';
// @ts-expect-error esbuild dataurl
import floor4 from './assets/floors/floor_4.png';
// @ts-expect-error esbuild dataurl
import floor5 from './assets/floors/floor_5.png';
// @ts-expect-error esbuild dataurl
import floor6 from './assets/floors/floor_6.png';
// @ts-expect-error esbuild dataurl
import floor7 from './assets/floors/floor_7.png';
// @ts-expect-error esbuild dataurl
import floor8 from './assets/floors/floor_8.png';
// @ts-expect-error esbuild dataurl
import wall0 from './assets/walls/wall_0.png';
// @ts-expect-error esbuild dataurl
import carpet0 from './assets/carpets/carpet_0.png';
// @ts-expect-error esbuild dataurl
import carpet1 from './assets/carpets/carpet_1.png';
// @ts-expect-error esbuild dataurl
import carpet2 from './assets/carpets/carpet_2.png';
// @ts-expect-error esbuild dataurl
import scout0 from './assets/characters/scout_0.png';
// @ts-expect-error esbuild dataurl
import scout1 from './assets/characters/scout_1.png';
// @ts-expect-error esbuild dataurl
import scout2 from './assets/characters/scout_2.png';
// @ts-expect-error esbuild dataurl
import planner0 from './assets/characters/planner_0.png';
// @ts-expect-error esbuild dataurl
import planner1 from './assets/characters/planner_1.png';
// @ts-expect-error esbuild dataurl
import planner2 from './assets/characters/planner_2.png';
// @ts-expect-error esbuild dataurl
import builder0 from './assets/characters/builder_0.png';
// @ts-expect-error esbuild dataurl
import builder1 from './assets/characters/builder_1.png';
// @ts-expect-error esbuild dataurl
import builder2 from './assets/characters/builder_2.png';
// @ts-expect-error esbuild dataurl
import qa0 from './assets/characters/qa_0.png';
// @ts-expect-error esbuild dataurl
import qa1 from './assets/characters/qa_1.png';
// @ts-expect-error esbuild dataurl
import qa2 from './assets/characters/qa_2.png';
// @ts-expect-error esbuild dataurl
import chief0 from './assets/characters/chief_0.png';
// @ts-expect-error esbuild dataurl
import chief1 from './assets/characters/chief_1.png';
// @ts-expect-error esbuild dataurl
import chief2 from './assets/characters/chief_2.png';
// @ts-expect-error esbuild dataurl
import reviewer0 from './assets/characters/reviewer_0.png';
// @ts-expect-error esbuild dataurl
import reviewer1 from './assets/characters/reviewer_1.png';
// @ts-expect-error esbuild dataurl
import reviewer2 from './assets/characters/reviewer_2.png';
// @ts-expect-error esbuild dataurl
import gitcatSheet from './assets/pets/gitcat/pet.png';
// @ts-expect-error esbuild dataurl
import claudioSheet from './assets/pets/claudio/pet.png';
// @ts-expect-error esbuild dataurl
import paperSprite from './assets/props/paper.png';
// @ts-expect-error esbuild dataurl
import deskFront from './assets/furniture/DESK/DESK_FRONT.png';
// @ts-expect-error esbuild dataurl
import chairFront from './assets/furniture/CUSHIONED_CHAIR/CUSHIONED_CHAIR_FRONT.png';
// @ts-expect-error esbuild dataurl
import chairBack from './assets/furniture/CUSHIONED_CHAIR/CUSHIONED_CHAIR_BACK.png';
// @ts-expect-error esbuild dataurl
import chairSide from './assets/furniture/CUSHIONED_CHAIR/CUSHIONED_CHAIR_SIDE.png';
// @ts-expect-error esbuild dataurl
import woodFront from './assets/furniture/WOODEN_CHAIR/WOODEN_CHAIR_FRONT.png';
// @ts-expect-error esbuild dataurl
import woodBack from './assets/furniture/WOODEN_CHAIR/WOODEN_CHAIR_BACK.png';
// @ts-expect-error esbuild dataurl
import woodSide from './assets/furniture/WOODEN_CHAIR/WOODEN_CHAIR_SIDE.png';
// @ts-expect-error esbuild dataurl
import bench from './assets/furniture/CUSHIONED_BENCH/CUSHIONED_BENCH.png';
// @ts-expect-error esbuild dataurl
import pcOff from './assets/furniture/PC/PC_FRONT_OFF.png';
// @ts-expect-error esbuild dataurl
import pcOn1 from './assets/furniture/PC/PC_FRONT_ON_1.png';
// @ts-expect-error esbuild dataurl
import pcOn2 from './assets/furniture/PC/PC_FRONT_ON_2.png';
// @ts-expect-error esbuild dataurl
import pcOn3 from './assets/furniture/PC/PC_FRONT_ON_3.png';
// @ts-expect-error esbuild dataurl
import pcBack from './assets/furniture/PC/PC_BACK.png';
// @ts-expect-error esbuild dataurl
import pcSide from './assets/furniture/PC/PC_SIDE.png';
// @ts-expect-error esbuild dataurl
import whiteboard from './assets/furniture/WHITEBOARD/WHITEBOARD.png';
// @ts-expect-error esbuild dataurl
import bookshelf from './assets/furniture/BOOKSHELF/BOOKSHELF.png';
// @ts-expect-error esbuild dataurl
import doubleBookshelf from './assets/furniture/DOUBLE_BOOKSHELF/DOUBLE_BOOKSHELF.png';
// @ts-expect-error esbuild dataurl
import sofaFront from './assets/furniture/SOFA/SOFA_FRONT.png';
// @ts-expect-error esbuild dataurl
import sofaBack from './assets/furniture/SOFA/SOFA_BACK.png';
// @ts-expect-error esbuild dataurl
import sofaSide from './assets/furniture/SOFA/SOFA_SIDE.png';
// @ts-expect-error esbuild dataurl
import coffee from './assets/furniture/COFFEE/COFFEE.png';
// @ts-expect-error esbuild dataurl
import coffeeTable from './assets/furniture/COFFEE_TABLE/COFFEE_TABLE.png';
// @ts-expect-error esbuild dataurl
import clock from './assets/furniture/CLOCK/CLOCK.png';
// @ts-expect-error esbuild dataurl
import plant from './assets/furniture/PLANT/PLANT.png';
// @ts-expect-error esbuild dataurl
import largePlant from './assets/furniture/LARGE_PLANT/LARGE_PLANT.png';
// @ts-expect-error esbuild dataurl
import cactus from './assets/furniture/CACTUS/CACTUS.png';
// @ts-expect-error esbuild dataurl
import bin from './assets/furniture/BIN/BIN.png';
// @ts-expect-error esbuild dataurl
import largePainting from './assets/furniture/LARGE_PAINTING/LARGE_PAINTING.png';
// @ts-expect-error esbuild dataurl
import smallPainting from './assets/furniture/SMALL_PAINTING/SMALL_PAINTING.png';
// @ts-expect-error esbuild dataurl
import smallPainting2 from './assets/furniture/SMALL_PAINTING_2/SMALL_PAINTING_2.png';
// @ts-expect-error esbuild dataurl
import hangingPlant from './assets/furniture/HANGING_PLANT/HANGING_PLANT.png';
// @ts-expect-error esbuild dataurl
import plant2 from './assets/furniture/PLANT_2/PLANT_2.png';
// @ts-expect-error esbuild dataurl
import pot from './assets/furniture/POT/POT.png';
// @ts-expect-error esbuild dataurl
import tableFront from './assets/furniture/TABLE_FRONT/TABLE_FRONT.png';
// @ts-expect-error esbuild dataurl
import smallTableFront from './assets/furniture/SMALL_TABLE/SMALL_TABLE_FRONT.png';
// @ts-expect-error esbuild dataurl
import woodenBench from './assets/furniture/WOODEN_BENCH/WOODEN_BENCH.png';
// @ts-expect-error esbuild dataurl
import windowDay from './assets/props/window_day.png';
// @ts-expect-error esbuild dataurl
import windowNight from './assets/props/window_night.png';
// @ts-expect-error esbuild dataurl
import coffeeMachine1 from './assets/props/coffee_machine_1.png';
// @ts-expect-error esbuild dataurl
import coffeeMachine2 from './assets/props/coffee_machine_2.png';
// @ts-expect-error esbuild dataurl
import coffeeMachine3 from './assets/props/coffee_machine_3.png';
// @ts-expect-error esbuild dataurl
import waterCooler from './assets/props/water_cooler.png';
// @ts-expect-error esbuild dataurl
import snackBar from './assets/props/snack_bar.png';
// @ts-expect-error esbuild dataurl
import arcade1 from './assets/props/arcade_1.png';
// @ts-expect-error esbuild dataurl
import arcade2 from './assets/props/arcade_2.png';
// @ts-expect-error esbuild dataurl
import catTree from './assets/props/cat_tree.png';
// @ts-expect-error esbuild dataurl
import serverRack1 from './assets/props/server_rack_1.png';
// @ts-expect-error esbuild dataurl
import serverRack2 from './assets/props/server_rack_2.png';
// @ts-expect-error esbuild dataurl
import serverRack3 from './assets/props/server_rack_3.png';
// @ts-expect-error esbuild dataurl
import stickyBoard from './assets/props/sticky_board.png';
// @ts-expect-error esbuild dataurl
import glassPartition from './assets/props/glass_partition.png';
// @ts-expect-error esbuild dataurl
import monitorFrontOff from './assets/props/monitor_front_off.png';
// @ts-expect-error esbuild dataurl
import monitorFrontOn1 from './assets/props/monitor_front_on_1.png';
// @ts-expect-error esbuild dataurl
import monitorFrontOn2 from './assets/props/monitor_front_on_2.png';
// @ts-expect-error esbuild dataurl
import monitorFrontOn3 from './assets/props/monitor_front_on_3.png';
// @ts-expect-error esbuild dataurl
import monitorBack from './assets/props/monitor_back.png';
// @ts-expect-error esbuild dataurl
import monitorPortraitFrontOff from './assets/props/monitor_portrait_front_off.png';
// @ts-expect-error esbuild dataurl
import monitorPortraitFrontOn1 from './assets/props/monitor_portrait_front_on_1.png';
// @ts-expect-error esbuild dataurl
import monitorPortraitFrontOn2 from './assets/props/monitor_portrait_front_on_2.png';
// @ts-expect-error esbuild dataurl
import monitorPortraitFrontOn3 from './assets/props/monitor_portrait_front_on_3.png';
// @ts-expect-error esbuild dataurl
import monitorPortraitBack from './assets/props/monitor_portrait_back.png';
// @ts-expect-error esbuild dataurl
import macbookSilverFrontOff from './assets/props/macbook_silver_front_off.png';
// @ts-expect-error esbuild dataurl
import macbookSilverFrontOn1 from './assets/props/macbook_silver_front_on_1.png';
// @ts-expect-error esbuild dataurl
import macbookSilverFrontOn2 from './assets/props/macbook_silver_front_on_2.png';
// @ts-expect-error esbuild dataurl
import macbookSilverBack from './assets/props/macbook_silver_back.png';
// @ts-expect-error esbuild dataurl
import macbookSilverBackLit from './assets/props/macbook_silver_back_lit.png';
// @ts-expect-error esbuild dataurl
import macbookSilverClosed from './assets/props/macbook_silver_closed.png';
// @ts-expect-error esbuild dataurl
import macbookGrayFrontOff from './assets/props/macbook_gray_front_off.png';
// @ts-expect-error esbuild dataurl
import macbookGrayFrontOn1 from './assets/props/macbook_gray_front_on_1.png';
// @ts-expect-error esbuild dataurl
import macbookGrayFrontOn2 from './assets/props/macbook_gray_front_on_2.png';
// @ts-expect-error esbuild dataurl
import macbookGrayBack from './assets/props/macbook_gray_back.png';
// @ts-expect-error esbuild dataurl
import macbookGrayBackLit from './assets/props/macbook_gray_back_lit.png';
// @ts-expect-error esbuild dataurl
import macbookGrayClosed from './assets/props/macbook_gray_closed.png';
// @ts-expect-error esbuild dataurl
import deskSucculent from './assets/props/desk_succulent.png';
// @ts-expect-error esbuild dataurl
import deskCactus from './assets/props/desk_cactus.png';
// @ts-expect-error esbuild dataurl
import deskDuck from './assets/props/desk_duck.png';
// @ts-expect-error esbuild dataurl
import deskLuckyCat from './assets/props/desk_lucky_cat.png';
// @ts-expect-error esbuild dataurl
import deskLampOff from './assets/props/desk_lamp_off.png';
// @ts-expect-error esbuild dataurl
import deskLampOn from './assets/props/desk_lamp_on.png';
// @ts-expect-error esbuild dataurl
import deskBooks from './assets/props/desk_books.png';
// @ts-expect-error esbuild dataurl
import ergoChairFront from './assets/props/ergo_chair_front.png';
// @ts-expect-error esbuild dataurl
import ergoChairBack from './assets/props/ergo_chair_back.png';
// @ts-expect-error esbuild dataurl
import ergoChairExecFront from './assets/props/ergo_chair_exec_front.png';
// @ts-expect-error esbuild dataurl
import ergoChairExecBack from './assets/props/ergo_chair_exec_back.png';
// @ts-expect-error esbuild dataurl
import poolTable from './assets/props/pool_table_4x2.png';
// @ts-expect-error esbuild dataurl
import cueRack from './assets/props/cue_rack.png';
// @ts-expect-error esbuild dataurl
import wallTvMeeting from './assets/props/wall_tv_meeting.png';
// @ts-expect-error esbuild dataurl
import wallTvPs5 from './assets/props/wall_tv_ps5.png';
// @ts-expect-error esbuild dataurl
import tvConsolePs5 from './assets/props/tv_console_ps5.png';
// @ts-expect-error esbuild dataurl
import armchairBack from './assets/props/armchair_back.png';
// @ts-expect-error esbuild dataurl
import slimCoffeeTable from './assets/props/slim_coffee_table.png';

export interface OfficeImageAtlas {
  floors: Record<OfficeFloorKind, HTMLImageElement | null>;
  wall: HTMLImageElement | null;
  /** Alias of `carpets.carpet_0`. */
  carpet: HTMLImageElement | null;
  carpets: Record<OfficeCarpetKind, HTMLImageElement | null>;
  /** Variant 0 sheet for each role. */
  characters: Record<OfficeRole, HTMLImageElement | null>;
  characterVariants: Record<OfficeRole, readonly (HTMLImageElement | null)[]>;
  /** Alias of `pets.gitcat`. */
  pet: HTMLImageElement | null;
  pets: Record<PetKind, HTMLImageElement | null>;
  paper: HTMLImageElement | null;
  furniture: Record<OfficeFurnitureAsset, HTMLImageElement | null>;
  animatedProps: {
    coffeeMachine: readonly (HTMLImageElement | null)[];
    arcade: readonly (HTMLImageElement | null)[];
    serverRack: readonly (HTMLImageElement | null)[];
    glassPartition: HTMLImageElement | null;
  };
}

const FLOOR_SRC: Record<OfficeFloorKind, string> = {
  floor_0: floor0,
  floor_1: floor1,
  floor_2: floor2,
  floor_3: floor3,
  floor_4: floor4,
  floor_5: floor5,
  floor_6: floor6,
  floor_7: floor7,
  floor_8: floor8,
};

const CARPET_SRC: Record<OfficeCarpetKind, string> = {
  carpet_0: carpet0,
  carpet_1: carpet1,
  carpet_2: carpet2,
};

const VARIANT_SRC: Record<OfficeRole, readonly [string, string, string]> = {
  scout: [scout0, scout1, scout2],
  planner: [planner0, planner1, planner2],
  builder: [builder0, builder1, builder2],
  qa: [qa0, qa1, qa2],
  chief: [chief0, chief1, chief2],
  reviewer: [reviewer0, reviewer1, reviewer2],
};

const PET_SRC: Record<PetKind, string> = {
  gitcat: gitcatSheet,
  claudio: claudioSheet,
};

const FURNITURE_SRC: Record<OfficeFurnitureAsset, string> = {
  DESK_FRONT: deskFront,
  CUSHIONED_CHAIR_FRONT: chairFront,
  CUSHIONED_CHAIR_BACK: chairBack,
  CUSHIONED_CHAIR_SIDE: chairSide,
  WOODEN_CHAIR_FRONT: woodFront,
  WOODEN_CHAIR_BACK: woodBack,
  WOODEN_CHAIR_SIDE: woodSide,
  CUSHIONED_BENCH: bench,
  PC_FRONT_OFF: pcOff,
  PC_FRONT_ON_1: pcOn1,
  PC_FRONT_ON_2: pcOn2,
  PC_FRONT_ON_3: pcOn3,
  PC_BACK: pcBack,
  PC_SIDE: pcSide,
  WHITEBOARD: whiteboard,
  BOOKSHELF: bookshelf,
  DOUBLE_BOOKSHELF: doubleBookshelf,
  SOFA_FRONT: sofaFront,
  SOFA_BACK: sofaBack,
  SOFA_SIDE: sofaSide,
  COFFEE: coffee,
  COFFEE_TABLE: coffeeTable,
  CLOCK: clock,
  PLANT: plant,
  LARGE_PLANT: largePlant,
  CACTUS: cactus,
  BIN: bin,
  LARGE_PAINTING: largePainting,
  SMALL_PAINTING: smallPainting,
  SMALL_PAINTING_2: smallPainting2,
  HANGING_PLANT: hangingPlant,
  PLANT_2: plant2,
  POT: pot,
  TABLE_FRONT: tableFront,
  SMALL_TABLE_FRONT: smallTableFront,
  WOODEN_BENCH: woodenBench,
  WINDOW_DAY: windowDay,
  WINDOW_NIGHT: windowNight,
  COFFEE_MACHINE: coffeeMachine1,
  WATER_COOLER: waterCooler,
  SNACK_BAR: snackBar,
  ARCADE: arcade1,
  CAT_TREE: catTree,
  SERVER_RACK: serverRack1,
  STICKY_BOARD: stickyBoard,
  MONITOR_FRONT_OFF: monitorFrontOff,
  MONITOR_FRONT_ON_1: monitorFrontOn1,
  MONITOR_FRONT_ON_2: monitorFrontOn2,
  MONITOR_FRONT_ON_3: monitorFrontOn3,
  MONITOR_BACK: monitorBack,
  MONITOR_PORTRAIT_FRONT_OFF: monitorPortraitFrontOff,
  MONITOR_PORTRAIT_FRONT_ON_1: monitorPortraitFrontOn1,
  MONITOR_PORTRAIT_FRONT_ON_2: monitorPortraitFrontOn2,
  MONITOR_PORTRAIT_FRONT_ON_3: monitorPortraitFrontOn3,
  MONITOR_PORTRAIT_BACK: monitorPortraitBack,
  MACBOOK_SILVER_FRONT_OFF: macbookSilverFrontOff,
  MACBOOK_SILVER_FRONT_ON_1: macbookSilverFrontOn1,
  MACBOOK_SILVER_FRONT_ON_2: macbookSilverFrontOn2,
  MACBOOK_SILVER_BACK: macbookSilverBack,
  MACBOOK_SILVER_BACK_LIT: macbookSilverBackLit,
  MACBOOK_SILVER_CLOSED: macbookSilverClosed,
  MACBOOK_GRAY_FRONT_OFF: macbookGrayFrontOff,
  MACBOOK_GRAY_FRONT_ON_1: macbookGrayFrontOn1,
  MACBOOK_GRAY_FRONT_ON_2: macbookGrayFrontOn2,
  MACBOOK_GRAY_BACK: macbookGrayBack,
  MACBOOK_GRAY_BACK_LIT: macbookGrayBackLit,
  MACBOOK_GRAY_CLOSED: macbookGrayClosed,
  DESK_SUCCULENT: deskSucculent,
  DESK_CACTUS: deskCactus,
  DESK_DUCK: deskDuck,
  DESK_LUCKY_CAT: deskLuckyCat,
  DESK_LAMP_OFF: deskLampOff,
  DESK_LAMP_ON: deskLampOn,
  DESK_BOOKS: deskBooks,
  ERGO_CHAIR_FRONT: ergoChairFront,
  ERGO_CHAIR_BACK: ergoChairBack,
  ERGO_CHAIR_EXEC_FRONT: ergoChairExecFront,
  ERGO_CHAIR_EXEC_BACK: ergoChairExecBack,
  POOL_TABLE: poolTable,
  CUE_RACK: cueRack,
  WALL_TV_MEETING: wallTvMeeting,
  WALL_TV_PS5: wallTvPs5,
  TV_CONSOLE_PS5: tvConsolePs5,
  ARMCHAIR_BACK: armchairBack,
  SLIM_COFFEE_TABLE: slimCoffeeTable,
};

let cached: Promise<OfficeImageAtlas> | null = null;

function decodeDataUrl(src: string): Promise<HTMLImageElement | null> {
  if (typeof Image === 'undefined') return Promise.resolve(null);
  return new Promise((resolve) => {
    try {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = () => resolve(null);
      img.src = src;
    } catch {
      resolve(null);
    }
  });
}

async function decodeRecord<K extends string>(src: Record<K, string>): Promise<Record<K, HTMLImageElement | null>> {
  const out = {} as Record<K, HTMLImageElement | null>;
  await Promise.all((Object.keys(src) as K[]).map(async (key) => {
    out[key] = await decodeDataUrl(src[key]);
  }));
  return out;
}

async function buildAtlas(): Promise<OfficeImageAtlas> {
  const [floors, carpets, pets, furniture, wall, paper, coffeeFrames, arcadeFrames, rackFrames, glass] =
    await Promise.all([
      decodeRecord(FLOOR_SRC),
      decodeRecord(CARPET_SRC),
      decodeRecord(PET_SRC),
      decodeRecord(FURNITURE_SRC),
      decodeDataUrl(wall0),
      decodeDataUrl(paperSprite),
      Promise.all([coffeeMachine1, coffeeMachine2, coffeeMachine3].map((src) => decodeDataUrl(src))),
      Promise.all([arcade1, arcade2].map((src) => decodeDataUrl(src))),
      Promise.all([serverRack1, serverRack2, serverRack3].map((src) => decodeDataUrl(src))),
      decodeDataUrl(glassPartition),
    ]);

  const characters = {} as Record<OfficeRole, HTMLImageElement | null>;
  const characterVariants = {} as Record<OfficeRole, readonly (HTMLImageElement | null)[]>;
  await Promise.all(OFFICE_ROLES.map(async (role) => {
    const frames = await Promise.all(VARIANT_SRC[role].map((src) => decodeDataUrl(src)));
    characterVariants[role] = frames;
    characters[role] = frames[0] ?? null;
  }));

  return {
    floors,
    wall,
    carpet: carpets.carpet_0,
    carpets,
    characters,
    characterVariants,
    pet: pets.gitcat,
    pets,
    paper,
    furniture,
    animatedProps: {
      coffeeMachine: coffeeFrames,
      arcade: arcadeFrames,
      serverRack: rackFrames,
      glassPartition: glass,
    },
  };
}

/** Decode inlined PNGs once. A failed image becomes null so the renderer can draw a flat color. */
export function loadOfficeImages(): Promise<OfficeImageAtlas> {
  if (!cached) cached = buildAtlas();
  return cached;
}
