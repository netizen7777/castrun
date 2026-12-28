#!/usr/bin/env node
/**
 * Zero-dependency sprite baker for CastRun topbar capsule v2.
 * Reads character & gitcat PNG sprite sheets from ui/src/office/assets/ and
 * emits overlay/capsule-sprites.mjs with frozen base64 data URIs.
 *
 * Usage:
 *   node overlay/scripts/bake-capsule-sprites.mjs          # regenerate file
 *   node overlay/scripts/bake-capsule-sprites.mjs --check  # verify up-to-date
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const REPO_ROOT = path.resolve(__dirname, '../..');
const OUTPUT_PATH = path.resolve(REPO_ROOT, 'overlay/capsule-sprites.mjs');

const SPRITE_SOURCES = Object.freeze([
  // Backward-compatible base keys (v2 capsule)
  ['scout', 'ui/src/office/assets/characters/scout.png'],
  ['planner', 'ui/src/office/assets/characters/planner.png'],
  ['builder', 'ui/src/office/assets/characters/builder.png'],
  ['qa', 'ui/src/office/assets/characters/qa.png'],
  ['chief', 'ui/src/office/assets/characters/chief.png'],
  ['reviewer', 'ui/src/office/assets/characters/reviewer.png'],
  ['gitcat', 'ui/src/office/assets/pets/gitcat/pet.png'],

  // 6 roles × 3 character variants (18 skins)
  ['scout_0', 'ui/src/office/assets/characters/scout_0.png'],
  ['scout_1', 'ui/src/office/assets/characters/scout_1.png'],
  ['scout_2', 'ui/src/office/assets/characters/scout_2.png'],
  ['planner_0', 'ui/src/office/assets/characters/planner_0.png'],
  ['planner_1', 'ui/src/office/assets/characters/planner_1.png'],
  ['planner_2', 'ui/src/office/assets/characters/planner_2.png'],
  ['builder_0', 'ui/src/office/assets/characters/builder_0.png'],
  ['builder_1', 'ui/src/office/assets/characters/builder_1.png'],
  ['builder_2', 'ui/src/office/assets/characters/builder_2.png'],
  ['qa_0', 'ui/src/office/assets/characters/qa_0.png'],
  ['qa_1', 'ui/src/office/assets/characters/qa_1.png'],
  ['qa_2', 'ui/src/office/assets/characters/qa_2.png'],
  ['chief_0', 'ui/src/office/assets/characters/chief_0.png'],
  ['chief_1', 'ui/src/office/assets/characters/chief_1.png'],
  ['chief_2', 'ui/src/office/assets/characters/chief_2.png'],
  ['reviewer_0', 'ui/src/office/assets/characters/reviewer_0.png'],
  ['reviewer_1', 'ui/src/office/assets/characters/reviewer_1.png'],
  ['reviewer_2', 'ui/src/office/assets/characters/reviewer_2.png'],

  // Mini office props & furniture
  ['desk_front', 'ui/src/office/assets/furniture/DESK/DESK_FRONT.png'],
  ['monitor_off', 'ui/src/office/assets/props/monitor_front_off.png'],
  ['monitor_on_1', 'ui/src/office/assets/props/monitor_front_on_1.png'],
  ['monitor_on_2', 'ui/src/office/assets/props/monitor_front_on_2.png'],
  ['monitor_on_3', 'ui/src/office/assets/props/monitor_front_on_3.png'],
  ['coffee_machine_1', 'ui/src/office/assets/props/coffee_machine_1.png'],
  ['coffee_machine_2', 'ui/src/office/assets/props/coffee_machine_2.png'],
  ['coffee_machine_3', 'ui/src/office/assets/props/coffee_machine_3.png'],
  ['window_day', 'ui/src/office/assets/props/window_day.png'],
  ['window_night', 'ui/src/office/assets/props/window_night.png'],
  ['desk_lamp_off', 'ui/src/office/assets/props/desk_lamp_off.png'],
  ['desk_lamp_on', 'ui/src/office/assets/props/desk_lamp_on.png'],
  ['plant', 'ui/src/office/assets/furniture/PLANT/PLANT.png'],
  ['sofa_front', 'ui/src/office/assets/furniture/SOFA/SOFA_FRONT.png'],
  ['ergo_chair_back', 'ui/src/office/assets/props/ergo_chair_back.png'],
  ['ergo_chair_exec_back', 'ui/src/office/assets/props/ergo_chair_exec_back.png'],
  ['monitor_portrait_off', 'ui/src/office/assets/props/monitor_portrait_front_off.png'],
  ['monitor_portrait_on_1', 'ui/src/office/assets/props/monitor_portrait_front_on_1.png'],
  ['monitor_portrait_on_2', 'ui/src/office/assets/props/monitor_portrait_front_on_2.png'],
  ['monitor_portrait_on_3', 'ui/src/office/assets/props/monitor_portrait_front_on_3.png'],
  ['macbook_silver_closed', 'ui/src/office/assets/props/macbook_silver_closed.png'],
  ['macbook_silver_on_1', 'ui/src/office/assets/props/macbook_silver_front_on_1.png'],
  ['macbook_silver_on_2', 'ui/src/office/assets/props/macbook_silver_front_on_2.png'],
  ['macbook_gray_closed', 'ui/src/office/assets/props/macbook_gray_closed.png'],
  ['macbook_gray_on_1', 'ui/src/office/assets/props/macbook_gray_front_on_1.png'],
  ['macbook_gray_on_2', 'ui/src/office/assets/props/macbook_gray_front_on_2.png'],
  ['desk_duck', 'ui/src/office/assets/props/desk_duck.png'],
  ['desk_lucky_cat', 'ui/src/office/assets/props/desk_lucky_cat.png'],
  ['desk_succulent', 'ui/src/office/assets/props/desk_succulent.png'],
  ['desk_books', 'ui/src/office/assets/props/desk_books.png'],
  ['coffee_table', 'ui/src/office/assets/furniture/COFFEE_TABLE/COFFEE_TABLE.png'],
  ['coffee_cup', 'ui/src/office/assets/furniture/COFFEE/COFFEE.png'],
  ['cat_tree', 'ui/src/office/assets/props/cat_tree.png'],
  ['whiteboard', 'ui/src/office/assets/furniture/WHITEBOARD/WHITEBOARD.png'],
  ['clock', 'ui/src/office/assets/furniture/CLOCK/CLOCK.png'],
  ['small_painting', 'ui/src/office/assets/furniture/SMALL_PAINTING/SMALL_PAINTING.png'],
]);

export function buildCapsuleSpritesModule(repoRoot = REPO_ROOT) {
  const entries = [];
  for (const [key, relPath] of SPRITE_SOURCES) {
    const absPath = path.resolve(repoRoot, relPath);
    if (!fs.existsSync(absPath)) {
      throw new Error(`Missing sprite source: ${relPath}`);
    }
    const buf = fs.readFileSync(absPath);
    const dataUri = `data:image/png;base64,${buf.toString('base64')}`;
    entries.push(`  ${key}: ${JSON.stringify(dataUri)},`);
  }

  return [
    '// Auto-generated by overlay/scripts/bake-capsule-sprites.mjs. Do not edit manually.',
    'export const CAPSULE_SPRITES = Object.freeze({',
    ...entries,
    '});',
    '',
  ].join('\n');
}

function normalizeLineEndings(text) {
  return String(text).replace(/\r\n/g, '\n');
}

function main(argv = process.argv.slice(2)) {
  const checkMode = argv.includes('--check');
  const expected = buildCapsuleSpritesModule(REPO_ROOT);

  if (checkMode) {
    if (!fs.existsSync(OUTPUT_PATH)) {
      console.error('capsule-sprites.mjs is missing. Run: node overlay/scripts/bake-capsule-sprites.mjs');
      process.exit(1);
    }
    const actual = normalizeLineEndings(fs.readFileSync(OUTPUT_PATH, 'utf8'));
    if (actual !== expected) {
      console.error(
        'overlay/capsule-sprites.mjs is out of date with ui/src/office/assets/. ' +
          'Run: node overlay/scripts/bake-capsule-sprites.mjs'
      );
      process.exit(1);
    }
    console.log('capsule-sprites.mjs is up to date.');
    return;
  }

  fs.writeFileSync(OUTPUT_PATH, expected, 'utf8');
  console.log(`Baked ${SPRITE_SOURCES.length} sprites into overlay/capsule-sprites.mjs`);
}

if (process.argv[1] && path.resolve(process.argv[1]) === __filename) {
  main();
}
