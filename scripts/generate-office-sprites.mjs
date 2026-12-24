#!/usr/bin/env node
/**
 * Pixel office v2 sprites. Node built-ins only (fs, path, zlib).
 *
 * Character sheets are 128×96: 3 rows (down, up, right) × 8 frames of 16×32.
 * Layer order matches Pixel Agents slots.ts:
 * body -> whites -> iris -> lashes -> pants -> top -> full -> tie -> jacket
 * -> lanyard -> watch -> shoes -> hair -> beard -> shades -> hairshades -> hat.
 * props/paper.png is stacked last, the same way the wardrobe renderer fills
 * the read frames. <role>.png is a byte copy of <role>_0.png.
 *
 * Set PIXEL_AGENTS_SRC=/path/to/pixel-agents when regenerating assets; use --verify offline.
 */
import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';

const repoRoot = path.resolve(decodeURIComponent(new URL(import.meta.url).pathname), '..', '..');
const pixelAgentsSrc = process.env.PIXEL_AGENTS_SRC
  ? path.resolve(process.env.PIXEL_AGENTS_SRC)
  : '';
const publicAssets = pixelAgentsSrc ? path.join(pixelAgentsSrc, 'webview-ui/public/assets') : '';
const artRoot = pixelAgentsSrc ? path.join(pixelAgentsSrc, 'webview-ui/src/characters/art') : '';
const outRoot = path.join(repoRoot, 'ui/src/office/assets');

const SHEET_W = 128;
const SHEET_H = 96;
const ALPHA_MIN = 2;
const PNG_SIG = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);

const OUTLINE = [26, 16, 18];
const SOFT_OUTLINE = [63, 55, 64];
const DESK_SHADOW = [32, 22, 18, 68];

const ROLES = ['planner', 'scout', 'builder', 'qa', 'chief', 'reviewer'];

/** @type {{rel: string, width: number, height: number, group: string}[]} */
const MANIFEST = [];

function expectFile(rel, width, height, group) {
  MANIFEST.push({rel, width, height, group});
}

for (const role of ROLES) {
  for (let variant = 0; variant < 3; variant++) {
    expectFile(`characters/${role}_${variant}.png`, SHEET_W, SHEET_H, 'character');
  }
  expectFile(`characters/${role}.png`, SHEET_W, SHEET_H, 'alias');
}
for (let i = 0; i <= 8; i++) expectFile(`floors/floor_${i}.png`, 16, 16, 'floor');
for (let i = 0; i <= 2; i++) expectFile(`carpets/carpet_${i}.png`, 64, 64, 'carpet');
expectFile('pets/gitcat/pet.png', 96, 96, 'pet');
expectFile('pets/claudio/pet.png', 96, 96, 'pet');
for (const [rel, width, height] of [
  ['furniture/LARGE_PAINTING/LARGE_PAINTING.png', 32, 32],
  ['furniture/SMALL_PAINTING/SMALL_PAINTING.png', 16, 32],
  ['furniture/SMALL_PAINTING_2/SMALL_PAINTING_2.png', 16, 32],
  ['furniture/HANGING_PLANT/HANGING_PLANT.png', 16, 32],
  ['furniture/PLANT_2/PLANT_2.png', 16, 32],
  ['furniture/POT/POT.png', 16, 16],
  ['furniture/TABLE_FRONT/TABLE_FRONT.png', 48, 64],
  ['furniture/SMALL_TABLE/SMALL_TABLE_FRONT.png', 32, 32],
  ['furniture/WOODEN_BENCH/WOODEN_BENCH.png', 16, 16],
]) {
  expectFile(rel, width, height, 'furniture');
}
for (const [rel, width, height] of [
  ['props/window_day.png', 32, 32],
  ['props/window_night.png', 32, 32],
  ['props/coffee_machine_1.png', 16, 16],
  ['props/coffee_machine_2.png', 16, 16],
  ['props/coffee_machine_3.png', 16, 16],
  ['props/water_cooler.png', 16, 32],
  ['props/snack_bar.png', 32, 16],
  ['props/arcade_1.png', 16, 32],
  ['props/arcade_2.png', 16, 32],
  ['props/cat_tree.png', 16, 32],
  ['props/server_rack_1.png', 16, 32],
  ['props/server_rack_2.png', 16, 32],
  ['props/server_rack_3.png', 16, 32],
  ['props/sticky_board.png', 32, 16],
  ['props/glass_partition.png', 16, 16],
  ['props/monitor_front_off.png', 16, 32],
  ['props/monitor_front_on_1.png', 16, 32],
  ['props/monitor_front_on_2.png', 16, 32],
  ['props/monitor_front_on_3.png', 16, 32],
  ['props/monitor_back.png', 16, 32],
  ['props/monitor_portrait_front_off.png', 16, 32],
  ['props/monitor_portrait_front_on_1.png', 16, 32],
  ['props/monitor_portrait_front_on_2.png', 16, 32],
  ['props/monitor_portrait_front_on_3.png', 16, 32],
  ['props/monitor_portrait_back.png', 16, 32],
  ['props/macbook_silver_front_off.png', 16, 16],
  ['props/macbook_silver_front_on_1.png', 16, 16],
  ['props/macbook_silver_front_on_2.png', 16, 16],
  ['props/macbook_silver_back.png', 16, 16],
  ['props/macbook_silver_back_lit.png', 16, 16],
  ['props/macbook_silver_closed.png', 16, 16],
  ['props/macbook_gray_front_off.png', 16, 16],
  ['props/macbook_gray_front_on_1.png', 16, 16],
  ['props/macbook_gray_front_on_2.png', 16, 16],
  ['props/macbook_gray_back.png', 16, 16],
  ['props/macbook_gray_back_lit.png', 16, 16],
  ['props/macbook_gray_closed.png', 16, 16],
  ['props/desk_succulent.png', 16, 16],
  ['props/desk_cactus.png', 16, 16],
  ['props/desk_duck.png', 16, 16],
  ['props/desk_lucky_cat.png', 16, 16],
  ['props/desk_lamp_off.png', 16, 16],
  ['props/desk_lamp_on.png', 16, 16],
  ['props/desk_books.png', 16, 16],
  ['props/ergo_chair_front.png', 16, 32],
  ['props/ergo_chair_back.png', 16, 32],
  ['props/ergo_chair_exec_front.png', 16, 32],
  ['props/ergo_chair_exec_back.png', 16, 32],
]) {
  expectFile(rel, width, height, 'prop');
}

const COPIED = MANIFEST.filter((item) =>
  item.group === 'floor' || item.group === 'carpet' || item.group === 'pet' || item.group === 'furniture',
);

function colorize(h, s, b = 0) {
  return {colorize: {h, s, b}};
}
function palette(name) {
  return {palette: name};
}

/**
 * Six roles × three outfits. Variant 0 is the spec's primary look.
 * v1/v2 change body, hair, and cloth colorway inside the same job.
 */
const VARIANTS = {
  planner: [
    {
      body: 'flat',
      skin: palette('Pale'),
      eyes: 'plain',
      iris: colorize(210, 36),
      hair: 'slicked_back',
      hairLook: colorize(220, 8, -28),
      full: 'suit_and_tie',
      fullLook: colorize(222, 32, -10),
      tie: true,
      tieLook: colorize(220, 6, -42),
      shoes: 'boots',
      shoesLook: palette('Black'),
      watch: 'watch',
      watchLook: palette('Silver'),
      shades: 'glasses',
      shadesLook: palette('Tortoise'),
    },
    {
      body: 'bust',
      skin: palette('Tan'),
      eyes: 'lashes',
      iris: colorize(28, 42),
      hair: 'parted',
      hairLook: palette('Black'),
      top: 'turtleneck',
      topLook: colorize(210, 12, -18),
      jacket: 'blazer',
      jacketLook: palette('Original'),
      pants: 'jeans',
      pantsLook: palette('Navy'),
      shoes: 'boots',
      shoesLook: palette('Black'),
      watch: 'watch',
      watchLook: palette('Black'),
      shades: 'glasses',
      shadesLook: palette('Tortoise'),
    },
    {
      body: 'flat',
      skin: palette('Dark'),
      eyes: 'plain',
      iris: colorize(140, 28),
      hair: 'side_swept',
      hairLook: colorize(32, 38, -8),
      top: 'turtleneck',
      topLook: colorize(350, 38, 6),
      jacket: 'blazer',
      jacketLook: colorize(30, 34, 4),
      pants: 'jeans',
      pantsLook: palette('Original'),
      shoes: 'boots',
      shoesLook: palette('Black'),
      shades: 'glasses',
      shadesLook: palette('White'),
    },
  ],
  scout: [
    {
      body: 'flat',
      skin: palette('Tan'),
      eyes: 'plain',
      iris: colorize(190, 40),
      hair: 'short',
      hairLook: colorize(28, 40, -6),
      top: 'long_sleeved_shirt',
      topLook: palette('White'),
      jacket: 'long_coat',
      jacketLook: colorize(38, 36, -4),
      pants: 'jeans',
      pantsLook: palette('Navy'),
      shoes: 'boots',
      shoesLook: palette('Black'),
      lanyard: 'lanyard',
      lanyardLook: palette('Original'),
      hat: 'flap_cap',
      hatLook: colorize(36, 40, -6),
    },
    {
      body: 'bust',
      skin: palette('Pale'),
      eyes: 'lashes',
      iris: colorize(265, 34),
      hair: 'long_waves',
      hairLook: colorize(14, 52, 4),
      top: 'tshirt',
      topLook: palette('White'),
      jacket: 'open_shirt',
      jacketLook: colorize(175, 38, 2),
      pants: 'jeans',
      pantsLook: palette('Original'),
      shoes: 'sneakers',
      shoesLook: palette('White'),
      lanyard: 'lanyard',
      lanyardLook: palette('Original'),
      hat: 'plain_cap',
      hatLook: colorize(200, 28, -8),
    },
    {
      body: 'flat',
      skin: palette('Dark'),
      eyes: 'plain',
      iris: colorize(42, 32),
      hair: 'bob',
      hairLook: colorize(200, 16, -12),
      top: 'tshirt',
      topLook: colorize(175, 22, 8),
      jacket: 'long_coat',
      jacketLook: colorize(174, 46, -6),
      pants: 'jeans',
      pantsLook: palette('Navy'),
      shoes: 'boots',
      shoesLook: palette('Black'),
      lanyard: 'lanyard',
      lanyardLook: palette('Original'),
      hat: 'flap_cap',
      hatLook: colorize(174, 36, -10),
    },
  ],
  builder: [
    {
      body: 'flat',
      skin: palette('Tan'),
      eyes: 'plain',
      iris: colorize(120, 38),
      hair: 'mop',
      hairLook: palette('Original'),
      top: 'tshirt',
      topLook: palette('Original'),
      jacket: 'open_shirt',
      jacketLook: colorize(205, 16, 4),
      pants: 'jeans',
      pantsLook: palette('Original'),
      shoes: 'sneakers',
      shoesLook: palette('White'),
      lanyard: 'lanyard',
      lanyardLook: palette('Original'),
    },
    {
      body: 'bust',
      skin: palette('Pale'),
      eyes: 'lashes',
      iris: colorize(330, 36),
      hair: 'high_ponytail',
      hairLook: colorize(28, 48, 8),
      top: 'tshirt',
      topLook: colorize(206, 52, 4),
      jacket: 'open_shirt',
      jacketLook: colorize(88, 38, 2),
      pants: 'jeans',
      pantsLook: palette('Navy'),
      shoes: 'sneakers',
      shoesLook: palette('Black'),
      lanyard: 'lanyard',
      lanyardLook: palette('Original'),
    },
    {
      body: 'flat',
      skin: palette('Dark'),
      eyes: 'plain',
      iris: colorize(18, 46),
      hair: 'long_waves',
      hairLook: colorize(20, 8, -32),
      top: 'tshirt',
      topLook: colorize(132, 46, 2),
      jacket: 'open_shirt',
      jacketLook: colorize(8, 58, 2),
      pants: 'jeans',
      pantsLook: palette('Navy'),
      shoes: 'sneakers',
      shoesLook: palette('White'),
      lanyard: 'lanyard',
      lanyardLook: palette('Original'),
    },
  ],
  qa: [
    {
      body: 'bust',
      skin: palette('Pale'),
      eyes: 'lashes',
      iris: colorize(265, 38),
      hair: 'high_ponytail',
      hairLook: colorize(42, 58, 6),
      top: 'long_sleeved_shirt',
      topLook: palette('White'),
      jacket: 'vest',
      jacketLook: palette('Original'),
      pants: 'jeans',
      pantsLook: palette('Navy'),
      shoes: 'sneakers',
      shoesLook: palette('White'),
      shades: 'glasses',
      shadesLook: palette('Tortoise'),
      hat: 'badge_cap',
      hatLook: palette('Original'),
    },
    {
      body: 'flat',
      skin: palette('Tan'),
      eyes: 'plain',
      iris: colorize(200, 32),
      hair: 'short',
      hairLook: colorize(22, 28, -4),
      top: 'long_sleeved_shirt',
      topLook: colorize(210, 28, 6),
      pants: 'jeans',
      pantsLook: palette('Original'),
      shoes: 'sneakers',
      shoesLook: palette('Black'),
      shades: 'glasses',
      shadesLook: palette('Tortoise'),
      hat: 'plain_cap',
      hatLook: colorize(220, 18, -6),
    },
    {
      body: 'bust',
      skin: palette('Dark'),
      eyes: 'lashes',
      iris: colorize(145, 32),
      hair: 'bob',
      hairLook: colorize(275, 22, 4),
      top: 'long_sleeved_shirt',
      topLook: colorize(40, 16, 10),
      jacket: 'vest',
      jacketLook: colorize(164, 42, 2),
      pants: 'fitted_shorts',
      pantsLook: palette('Black'),
      shoes: 'boots',
      shoesLook: palette('Black'),
      shades: 'glasses',
      shadesLook: palette('White'),
      hat: 'badge_cap',
      hatLook: colorize(164, 30, -8),
    },
  ],
  chief: [
    {
      body: 'flat',
      skin: palette('Dark'),
      eyes: 'plain',
      iris: colorize(18, 48),
      hair: 'spiky',
      hairLook: colorize(21, 50, -8),
      top: 'tshirt',
      topLook: colorize(210, 8, -8),
      jacket: 'bomber',
      jacketLook: colorize(210, 14, -22),
      pants: 'jeans',
      pantsLook: palette('Navy'),
      shoes: 'boots',
      shoesLook: palette('Black'),
      beard: 'stubble',
      beardLook: palette('Black'),
      shades: 'shades',
      shadesLook: palette('Aviator'),
    },
    {
      body: 'flat',
      skin: palette('Tan'),
      eyes: 'plain',
      iris: colorize(355, 40),
      hair: 'short',
      hairLook: colorize(28, 46, 2),
      top: 'tshirt',
      topLook: colorize(0, 0, -10),
      jacket: 'bomber',
      jacketLook: palette('Original'),
      pants: 'jeans',
      pantsLook: palette('Original'),
      shoes: 'boots',
      shoesLook: palette('Black'),
      beard: 'stubble',
      beardLook: palette('Ginger'),
      hairshades: 'hairshades',
      hairshadesLook: palette('Aviator'),
    },
    {
      body: 'flat',
      skin: palette('Pale'),
      eyes: 'plain',
      iris: colorize(200, 22),
      hair: 'side_swept',
      hairLook: colorize(20, 6, -36),
      top: 'tshirt',
      topLook: colorize(220, 10, 8),
      jacket: 'bomber',
      jacketLook: colorize(230, 8, -36),
      pants: 'jeans',
      pantsLook: palette('Navy'),
      shoes: 'boots',
      shoesLook: palette('Black'),
      beard: 'stubble',
      beardLook: palette('Gray'),
      hairshades: 'hairshades',
      hairshadesLook: palette('Tortoise'),
    },
  ],
  reviewer: [
    {
      body: 'flat',
      skin: palette('Pale'),
      eyes: 'plain',
      iris: colorize(200, 26),
      hair: 'parted',
      hairLook: palette('Black'),
      full: 'business_suit',
      fullLook: colorize(230, 14, -16),
      shoes: 'boots',
      shoesLook: palette('Black'),
      beard: 'goatee',
      beardLook: palette('Gray'),
      shades: 'glasses',
      shadesLook: palette('Tortoise'),
    },
    {
      body: 'bust',
      skin: palette('Tan'),
      eyes: 'lashes',
      iris: colorize(32, 36),
      hair: 'bob',
      hairLook: colorize(24, 42, 4),
      top: 'long_sleeved_shirt',
      topLook: palette('White'),
      jacket: 'vest',
      jacketLook: colorize(222, 30, -4),
      pants: 'jeans',
      pantsLook: palette('Navy'),
      shoes: 'boots',
      shoesLook: palette('Black'),
      shades: 'glasses',
      shadesLook: palette('Tortoise'),
    },
    {
      body: 'flat',
      skin: palette('Dark'),
      eyes: 'plain',
      iris: colorize(150, 30),
      hair: 'side_swept',
      hairLook: palette('Original'),
      top: 'long_sleeved_shirt',
      topLook: colorize(200, 12, 8),
      jacket: 'vest',
      jacketLook: colorize(28, 40, 2),
      pants: 'jeans',
      pantsLook: palette('Original'),
      shoes: 'boots',
      shoesLook: palette('Black'),
      shades: 'glasses',
      shadesLook: palette('White'),
    },
  ],
};

const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    table[n] = c >>> 0;
  }
  return table;
})();

function crc32(buf) {
  let c = 0xffffffff;
  for (let i = 0; i < buf.length; i++) c = CRC_TABLE[(c ^ buf[i]) & 255] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function pngChunk(type, data) {
  const length = Buffer.alloc(4);
  length.writeUInt32BE(data.length);
  const typeBuf = Buffer.from(type);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(Buffer.concat([typeBuf, data])));
  return Buffer.concat([length, typeBuf, data, crc]);
}

function paeth(a, b, c) {
  const p = a + b - c;
  const pa = Math.abs(p - a);
  const pb = Math.abs(p - b);
  const pc = Math.abs(p - c);
  if (pa <= pb && pa <= pc) return a;
  if (pb <= pc) return b;
  return c;
}

function decodePng(filePath) {
  const buf = fs.readFileSync(filePath);
  if (!buf.subarray(0, 8).equals(PNG_SIG)) throw new Error(`not a PNG: ${filePath}`);
  let width = 0;
  let height = 0;
  let bitDepth = 0;
  let colorType = 0;
  let interlace = 0;
  const idat = [];
  let paletteBuf = null;
  let trns = null;
  let offset = 8;
  while (offset < buf.length) {
    const length = buf.readUInt32BE(offset);
    const type = buf.toString('ascii', offset + 4, offset + 8);
    const data = buf.subarray(offset + 8, offset + 8 + length);
    offset += 12 + length;
    if (type === 'IHDR') {
      width = data.readUInt32BE(0);
      height = data.readUInt32BE(4);
      bitDepth = data[8];
      colorType = data[9];
      interlace = data[12];
    } else if (type === 'PLTE') {
      paletteBuf = data;
    } else if (type === 'tRNS') {
      trns = data;
    } else if (type === 'IDAT') {
      idat.push(data);
    } else if (type === 'IEND') {
      break;
    }
  }
  if (interlace !== 0) throw new Error(`interlaced PNG not supported: ${filePath}`);
  if (![0, 2, 3, 4, 6].includes(colorType)) {
    throw new Error(`unsupported PNG color type ${colorType}: ${filePath}`);
  }
  const samples = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[colorType];
  const bpp = Math.max(1, Math.ceil((samples * bitDepth) / 8));
  const stride = Math.ceil((width * samples * bitDepth) / 8);
  const inflated = zlib.inflateSync(Buffer.concat(idat));
  const expected = height * (stride + 1);
  if (inflated.length < expected) throw new Error(`truncated PNG scanlines: ${filePath}`);
  const raw = Buffer.alloc(height * stride);
  for (let y = 0; y < height; y++) {
    const filter = inflated[y * (stride + 1)];
    const inRow = y * (stride + 1) + 1;
    const outRow = y * stride;
    const prev = y > 0 ? outRow - stride : -1;
    for (let x = 0; x < stride; x++) {
      const left = x >= bpp ? raw[outRow + x - bpp] : 0;
      const up = prev >= 0 ? raw[prev + x] : 0;
      const upLeft = prev >= 0 && x >= bpp ? raw[prev + x - bpp] : 0;
      const value = inflated[inRow + x];
      let next = value;
      if (filter === 1) next = value + left;
      else if (filter === 2) next = value + up;
      else if (filter === 3) next = value + Math.floor((left + up) / 2);
      else if (filter === 4) next = value + paeth(left, up, upLeft);
      else if (filter !== 0) throw new Error(`bad PNG filter ${filter}: ${filePath}`);
      raw[outRow + x] = next & 255;
    }
  }

  const rgba = new Uint8ClampedArray(width * height * 4);
  const readSample = (byteIndex, bitIndex) => {
    if (bitDepth === 8) return raw[byteIndex];
    if (bitDepth === 16) return raw[byteIndex];
    const shift = 8 - bitDepth - bitIndex;
    return (raw[byteIndex] >> shift) & ((1 << bitDepth) - 1);
  };
  for (let y = 0; y < height; y++) {
    let bit = 0;
    let byteIndex = y * stride;
    for (let x = 0; x < width; x++) {
      const o = (y * width + x) * 4;
      let r = 0;
      let g = 0;
      let b = 0;
      let a = 255;
      if (colorType === 6) {
        r = raw[byteIndex];
        g = raw[byteIndex + 1];
        b = raw[byteIndex + 2];
        a = raw[byteIndex + 3];
        byteIndex += 4;
      } else if (colorType === 2) {
        r = raw[byteIndex];
        g = raw[byteIndex + 1];
        b = raw[byteIndex + 2];
        if (trns && trns.length >= 6) {
          const tr = trns.readUInt16BE(0) >> 8;
          const tg = trns.readUInt16BE(2) >> 8;
          const tb = trns.readUInt16BE(4) >> 8;
          if (r === tr && g === tg && b === tb) a = 0;
        }
        byteIndex += 3;
      } else if (colorType === 0) {
        r = g = b = readSample(byteIndex, bit);
        if (bitDepth < 8) r = g = b = Math.round((r * 255) / ((1 << bitDepth) - 1));
        if (trns && trns.length >= 2 && r === (trns.readUInt16BE(0) >> (8 - Math.min(8, bitDepth)))) a = 0;
        bit += bitDepth;
        if (bit >= 8) {
          byteIndex += bit >> 3;
          bit &= 7;
        }
      } else if (colorType === 4) {
        r = g = b = raw[byteIndex];
        a = raw[byteIndex + 1];
        byteIndex += 2;
      } else {
        const index = readSample(byteIndex, bit);
        if (!paletteBuf || index * 3 + 2 >= paletteBuf.length) {
          throw new Error(`palette index out of range: ${filePath}`);
        }
        r = paletteBuf[index * 3];
        g = paletteBuf[index * 3 + 1];
        b = paletteBuf[index * 3 + 2];
        if (trns && index < trns.length) a = trns[index];
        bit += bitDepth;
        if (bit >= 8) {
          byteIndex += bit >> 3;
          bit &= 7;
        }
      }
      rgba[o] = r;
      rgba[o + 1] = g;
      rgba[o + 2] = b;
      rgba[o + 3] = a;
    }
  }
  return {width, height, data: rgba};
}

function encodePng(rgba, width, height) {
  const stride = width * 4;
  const raw = Buffer.alloc(height * (stride + 1));
  const pixels = Buffer.from(rgba.buffer, rgba.byteOffset, rgba.byteLength);
  for (let y = 0; y < height; y++) {
    raw[y * (stride + 1)] = 0;
    pixels.copy(raw, y * (stride + 1) + 1, y * stride, (y + 1) * stride);
  }
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = 8;
  ihdr[9] = 6;
  return Buffer.concat([
    PNG_SIG,
    pngChunk('IHDR', ihdr),
    pngChunk('IDAT', zlib.deflateSync(raw, {level: 9})),
    pngChunk('IEND', Buffer.alloc(0)),
  ]);
}

function hexToRgb(hex) {
  const n = Number.parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function rgbHex(r, g, b) {
  return '#' + [r, g, b].map((v) => v.toString(16).padStart(2, '0')).join('');
}

function luminance(r, g, b) {
  return (0.299 * r + 0.587 * g + 0.114 * b) / 255;
}

function hslToRgb(h, s, l) {
  if (s === 0) {
    const v = Math.round(l * 255);
    return [v, v, v];
  }
  const q = l < 0.5 ? l * (1 + s) : l + s - l * s;
  const p = 2 * l - q;
  const f = (t) => {
    t = (t + 1) % 1;
    if (t < 1 / 6) return p + (q - p) * 6 * t;
    if (t < 1 / 2) return q;
    if (t < 2 / 3) return p + (q - p) * (2 / 3 - t) * 6;
    return p;
  };
  return [Math.round(f(h + 1 / 3) * 255), Math.round(f(h) * 255), Math.round(f(h - 1 / 3) * 255)];
}

function tintPixels(src, look, swaps) {
  if (!look) return src;
  const cv = look.colorize
    ? {h: look.colorize.h, s: look.colorize.s, b: look.colorize.b ?? 0, c: look.colorize.c ?? 0, colorize: true}
    : {h: 0, s: 0, b: 0, c: 0, colorize: false};
  const shifts = cv.colorize || cv.h || cv.s || cv.b || cv.c;
  const out = new Uint8ClampedArray(src.length);
  const factor = (100 + cv.c) / 100;
  for (let i = 0; i < src.length; i += 4) {
    if (src[i + 3] < ALPHA_MIN) continue;
    let r0 = src[i];
    let g0 = src[i + 1];
    let b0 = src[i + 2];
    if (swaps) {
      const to = swaps[rgbHex(r0, g0, b0)];
      if (to) [r0, g0, b0] = hexToRgb(to);
    }
    if (!shifts) {
      out[i] = r0;
      out[i + 1] = g0;
      out[i + 2] = b0;
      out[i + 3] = src[i + 3];
      continue;
    }
    let h;
    let s;
    let l;
    if (cv.colorize) {
      h = cv.h / 360;
      s = cv.s / 100;
      l = luminance(r0, g0, b0);
    } else {
      h = 0;
      s = 0;
      l = luminance(r0, g0, b0);
    }
    if (cv.c !== 0) l = 0.5 + (l - 0.5) * factor;
    l = Math.max(0, Math.min(1, l + cv.b / 200));
    const [r, g, b] = hslToRgb(h, s, l);
    out[i] = r;
    out[i + 1] = g;
    out[i + 2] = b;
    out[i + 3] = src[i + 3];
  }
  return out;
}

function over(dst, src) {
  for (let i = 0; i < src.length; i += 4) {
    const a = src[i + 3];
    if (a < ALPHA_MIN) continue;
    if (a === 255) {
      dst[i] = src[i];
      dst[i + 1] = src[i + 1];
      dst[i + 2] = src[i + 2];
      dst[i + 3] = 255;
      continue;
    }
    const srcA = a / 255;
    const dstA = dst[i + 3] / 255;
    const outA = srcA + dstA * (1 - srcA);
    for (let c = 0; c < 3; c++) {
      dst[i + c] = outA === 0 ? 0 : Math.round((src[i + c] * srcA + dst[i + c] * dstA * (1 - srcA)) / outA);
    }
    dst[i + 3] = Math.round(outA * 255);
  }
}

const decodedSheets = new Map();

function loadSheet(rel) {
  const cached = decodedSheets.get(rel);
  if (cached) return cached;
  const filePath = path.join(artRoot, rel);
  if (!fs.existsSync(filePath)) throw new Error(`missing character art: ${rel}`);
  const image = decodePng(filePath);
  if (image.width !== SHEET_W || image.height !== SHEET_H) {
    throw new Error(`${rel} is ${image.width}×${image.height}, expected ${SHEET_W}×${SHEET_H}`);
  }
  decodedSheets.set(rel, image.data);
  return image.data;
}

function paletteSwaps(wardrobe, piece, id, name) {
  const part = wardrobe.parts?.[piece]?.find((item) => item.id === id);
  const swaps = part?.swaps?.[name];
  if (!swaps) throw new Error(`no ${name} palette for ${piece}/${id}`);
  const out = {};
  for (const [from, to] of Object.entries(swaps)) out[from.toLowerCase()] = to.toLowerCase();
  return out;
}

function roleLayers(role) {
  const layers = [];
  const add = (rel, piece, id, look) => layers.push([rel, piece, id, look ?? null]);
  add(`body/${role.body}.png`, 'body', role.body, role.skin);
  add(`eyes/${role.eyes}/whites.png`, null, null, null);
  add(`eyes/${role.eyes}/iris.both.png`, null, null, role.iris);
  const lashes = `eyes/${role.eyes}/lashes.png`;
  if (fs.existsSync(path.join(artRoot, lashes))) add(lashes, null, null, null);
  if (role.pants) add(`pants/${role.pants}.png`, 'pants', role.pants, role.pantsLook);
  if (role.top) add(`top/${role.top}.png`, 'top', role.top, role.topLook);
  if (role.full) {
    add(`full/${role.full}.png`, 'full', role.full, role.fullLook);
    if (role.tie) add(`tie/${role.full}.png`, 'tie', role.full, role.tieLook);
  }
  if (role.jacket) add(`jacket/${role.jacket}.png`, 'jacket', role.jacket, role.jacketLook);
  if (role.lanyard) add(`lanyard/${role.lanyard}.png`, 'lanyard', role.lanyard, role.lanyardLook);
  if (role.watch) add(`watch/${role.watch}.png`, 'watch', role.watch, role.watchLook);
  if (role.shoes) add(`shoes/${role.shoes}.png`, 'shoes', role.shoes, role.shoesLook);
  if (role.hair) add(`hair/${role.hair}.png`, 'hair', role.hair, role.hairLook);
  if (role.beard) add(`beard/${role.beard}.png`, 'beard', role.beard, role.beardLook);
  if (role.shades) add(`shades/${role.shades}.png`, 'shades', role.shades, role.shadesLook);
  if (role.hairshades) add(`hairshades/${role.hairshades}.png`, 'hairshades', role.hairshades, role.hairshadesLook);
  if (role.hat) add(`hat/${role.hat}.png`, 'hat', role.hat, role.hatLook);
  return layers;
}

function bakeVariant(wardrobe, role, paper) {
  const sheet = new Uint8ClampedArray(SHEET_W * SHEET_H * 4);
  for (const [rel, piece, id, look] of roleLayers(role)) {
    const swaps = look?.palette ? paletteSwaps(wardrobe, piece, id, look.palette) : null;
    over(sheet, tintPixels(loadSheet(rel), look, swaps));
  }
  over(sheet, paper);
  return sheet;
}

function pixelDigest(data) {
  return crc32(Buffer.from(data.buffer, data.byteOffset, data.byteLength)).toString(16);
}

function blank(width, height) {
  return {width, height, data: new Uint8ClampedArray(width * height * 4)};
}

function put(img, x, y, r, g, b, a = 255) {
  if (x < 0 || y < 0 || x >= img.width || y >= img.height) {
    throw new Error(`pixel ${x},${y} outside ${img.width}×${img.height}`);
  }
  const i = (y * img.width + x) * 4;
  img.data[i] = r;
  img.data[i + 1] = g;
  img.data[i + 2] = b;
  img.data[i + 3] = a;
}

function rect(img, x, y, w, h, color) {
  const r = color[0];
  const g = color[1];
  const b = color[2];
  const a = color.length > 3 ? color[3] : 255;
  for (let yy = y; yy < y + h; yy++) {
    for (let xx = x; xx < x + w; xx++) put(img, xx, yy, r, g, b, a);
  }
}

function outlinedRect(img, x, y, w, h, fill, edge = OUTLINE) {
  rect(img, x, y, w, h, edge);
  if (w > 2 && h > 2) rect(img, x + 1, y + 1, w - 2, h - 2, fill);
}

function mix(a, b, t) {
  return [
    Math.round(a[0] + (b[0] - a[0]) * t),
    Math.round(a[1] + (b[1] - a[1]) * t),
    Math.round(a[2] + (b[2] - a[2]) * t),
  ];
}

function drawWindow(night) {
  const img = blank(32, 32);
  const outline = night ? [8, 10, 16] : [42, 24, 16];
  const frame = night ? [28, 36, 54] : [168, 112, 58];
  const frameHi = night ? [78, 92, 120] : [214, 168, 104];
  const frameDk = night ? [14, 18, 30] : [102, 62, 32];
  const skyTop = night ? [10, 16, 40] : [92, 176, 228];
  const skyBot = night ? [6, 10, 26] : [176, 220, 242];
  rect(img, 0, 0, 32, 32, outline);
  rect(img, 1, 1, 30, 30, frameDk);
  rect(img, 2, 2, 28, 28, frame);
  const panes = [
    [4, 4, 11, 11],
    [17, 4, 11, 11],
    [4, 17, 11, 11],
    [17, 17, 11, 11],
  ];
  for (const [x, y, w, h] of panes) {
    for (let row = 0; row < h; row++) rect(img, x, y + row, w, 1, mix(skyTop, skyBot, row / (h - 1)));
  }
  for (let i = 3; i <= 28; i++) {
    const onMullion = i >= 15 && i <= 16;
    if (!onMullion) {
      put(img, 3, i, ...frameHi);
      put(img, i, 3, ...frameHi);
      put(img, 28, i, ...frameDk);
      put(img, i, 28, ...frameDk);
    }
  }
  if (!night) {
    cloud(img, 5, 5);
    cloud(img, 19, 6);
    skyline(img, 4, 26, 11, false);
    skyline(img, 17, 26, 11, false);
  } else {
    for (const [x, y] of [
      [6, 6],
      [10, 8],
      [8, 11],
      [19, 6],
      [26, 10],
      [6, 20],
      [12, 19],
      [21, 19],
      [25, 22],
    ]) {
      put(img, x, y, 255, 244, 200);
    }
    crescent(img, 23, 8, 3);
    skyline(img, 4, 26, 11, true);
    skyline(img, 17, 26, 11, true);
  }
  return img;
}

function cloud(img, x, y) {
  const hi = [248, 252, 255];
  const lo = [206, 224, 234];
  for (const [dx, dy] of [
    [1, 0],
    [2, 0],
    [3, 0],
    [0, 1],
    [1, 1],
    [2, 1],
    [3, 1],
    [4, 1],
    [1, 2],
    [2, 2],
    [3, 2],
  ]) {
    put(img, x + dx, y + dy, ...(dy === 2 ? lo : hi));
  }
}

function skyline(img, x, base, width, night) {
  const fill = night ? [20, 28, 46] : [112, 128, 142];
  const edge = night ? [8, 12, 22] : [58, 70, 84];
  const lit = [242, 198, 110];
  const heights = [5, 7, 3, 6, 4, 7, 3, 5];
  let cx = x;
  for (let i = 0; i < heights.length && cx < x + width; i++) {
    const bw = Math.min(2, x + width - cx);
    const bh = heights[i];
    const top = base - bh + 1;
    rect(img, cx, top, bw, bh, fill);
    rect(img, cx, top, bw, 1, edge);
    if (night && bh >= 4) put(img, cx + bw - 1, top + 2, ...lit);
    cx += bw;
  }
}

function crescent(img, cx, cy, r) {
  const col = [244, 228, 164];
  for (let y = -r; y <= r; y++) {
    for (let x = -r; x <= r; x++) {
      const disk = x * x + y * y <= r * r;
      const cut = (x - 2) * (x - 2) + (y - 1) * (y - 1) <= (r - 1) * (r - 1);
      if (disk && !cut) put(img, cx + x, cy + y, ...col);
    }
  }
}

function coffeeMachine(frame) {
  const img = blank(16, 16);
  const body = [62, 50, 48];
  const hi = [188, 180, 170];
  const dk = [28, 22, 22];
  const red = [176, 52, 40];
  const cup = [236, 232, 224];
  const brew = [96, 54, 32];
  outlinedRect(img, 2, 4, 12, 8, body);
  rect(img, 3, 5, 10, 1, hi);
  rect(img, 4, 7, 7, 3, dk);
  rect(img, 5, 8, 4, 1, red);
  put(img, 12, 6, ...red);
  rect(img, 6, 10, 2, 2, OUTLINE);
  outlinedRect(img, 4, 12, 7, 4, cup);
  rect(img, 6, 13, 3, 2, brew);
  const steam = [232, 236, 242];
  const puffs = [
    [[7, 1], [6, 2], [8, 2], [7, 3]],
    [[8, 0], [7, 1], [6, 2], [9, 2], [8, 3]],
    [[6, 0], [8, 1], [7, 2], [9, 3], [5, 3]],
  ];
  for (const [x, y] of puffs[frame]) put(img, x, y, ...steam);
  return img;
}

function waterCooler() {
  const img = blank(16, 32);
  const white = [236, 240, 244];
  const shade = [168, 180, 190];
  const blue = [42, 132, 206];
  const blueHi = [156, 216, 246];
  const blueDk = [18, 78, 146];
  const red = [196, 48, 44];
  const cold = [36, 92, 196];
  outlinedRect(img, 4, 1, 8, 11, blue);
  rect(img, 5, 3, 2, 6, blueHi);
  rect(img, 5, 9, 6, 2, blueDk);
  outlinedRect(img, 5, 0, 6, 2, white);
  outlinedRect(img, 2, 12, 12, 15, white);
  rect(img, 3, 13, 10, 1, shade);
  outlinedRect(img, 3, 17, 4, 3, red);
  outlinedRect(img, 9, 17, 4, 3, cold);
  outlinedRect(img, 3, 22, 10, 3, shade);
  outlinedRect(img, 1, 27, 14, 5, white);
  rect(img, 2, 28, 12, 1, shade);
  return img;
}

function snackBar() {
  const img = blank(32, 16);
  const wood = [154, 98, 52];
  const woodHi = [198, 146, 86];
  const woodDk = [92, 54, 30];
  outlinedRect(img, 0, 7, 32, 9, wood);
  rect(img, 1, 8, 30, 1, woodHi);
  rect(img, 1, 14, 30, 1, woodDk);
  jar(img, 2, 2, [206, 62, 54], [120, 28, 24]);
  jar(img, 8, 3, [62, 150, 78], [28, 84, 40]);
  jar(img, 14, 2, [228, 176, 48], [128, 90, 18]);
  mug(img, 21, 3, [236, 236, 232]);
  mug(img, 26, 4, [64, 112, 176]);
  return img;
}

function jar(img, x, y, fill, edge) {
  outlinedRect(img, x, y, 5, 6, fill, edge);
  rect(img, x + 1, y, 3, 1, [72, 48, 32]);
  put(img, x + 2, y + 2, 255, 255, 255, 180);
}

function mug(img, x, y, fill) {
  outlinedRect(img, x, y, 4, 4, fill);
  put(img, x + 4, y + 1, ...OUTLINE);
  put(img, x + 4, y + 2, ...OUTLINE);
  rect(img, x + 1, y + 2, 2, 1, [96, 56, 36]);
}

function arcade(frame) {
  const img = blank(16, 32);
  const cab = [36, 28, 62];
  const cabHi = [78, 62, 116];
  const marquee = frame === 0 ? [214, 46, 62] : [232, 148, 42];
  const screen = [8, 12, 22];
  const deck = [24, 20, 36];
  outlinedRect(img, 1, 0, 14, 32, cab);
  rect(img, 2, 1, 12, 1, cabHi);
  outlinedRect(img, 2, 2, 12, 5, marquee);
  rect(img, 4, 4, 3, 1, [255, 226, 140]);
  rect(img, 9, 4, 3, 1, [255, 226, 140]);
  outlinedRect(img, 3, 8, 10, 11, screen);
  const glow = frame === 0 ? [64, 228, 196] : [244, 210, 72];
  const alt = frame === 0 ? [236, 84, 148] : [86, 164, 255];
  for (let y = 10; y <= 16; y++) {
    for (let x = 5; x <= 10; x++) {
      if ((x + y + frame) % 3 === 0) put(img, x, y, ...glow);
      else if ((x * 2 + y + frame) % 5 === 0) put(img, x, y, ...alt);
    }
  }
  outlinedRect(img, 2, 20, 12, 7, deck);
  put(img, 5, 22, 220, 48, 48);
  put(img, 7, 22, 48, 196, 82);
  put(img, 10, 22, 240, 196, 56);
  rect(img, 6, 24, 1, 2, OUTLINE);
  put(img, 6, 24, 200, 56, 56);
  rect(img, 2, 28, 12, 3, [18, 14, 28]);
  return img;
}

function catTree() {
  const img = blank(16, 32);
  const beige = [214, 186, 142];
  const hi = [236, 220, 190];
  const post = [168, 132, 90];
  const sisal = [120, 90, 58];
  outlinedRect(img, 3, 2, 10, 5, beige);
  rect(img, 4, 3, 8, 1, hi);
  put(img, 8, 1, ...OUTLINE);
  put(img, 8, 0, 186, 56, 52);
  outlinedRect(img, 6, 6, 4, 21, post);
  for (let y = 8; y <= 24; y += 2) rect(img, 7, y, 2, 1, sisal);
  outlinedRect(img, 1, 14, 14, 4, beige);
  rect(img, 2, 15, 12, 1, hi);
  outlinedRect(img, 1, 26, 14, 6, beige);
  rect(img, 2, 27, 12, 1, hi);
  return img;
}

function serverRack(frame) {
  const img = blank(16, 32);
  const body = [20, 26, 32];
  const bay = [12, 16, 20];
  const hi = [64, 78, 90];
  const leds = [
    [[61, 220, 106], [62, 200, 224], [240, 180, 41]],
    [[62, 200, 224], [240, 180, 41], [61, 220, 106]],
    [[240, 180, 41], [61, 220, 106], [62, 200, 224]],
  ][frame];
  outlinedRect(img, 1, 0, 14, 32, body);
  rect(img, 2, 1, 12, 1, hi);
  for (let i = 0; i < 6; i++) {
    const y = 3 + i * 4;
    outlinedRect(img, 3, y, 10, 3, bay);
    put(img, 4, y + 1, ...leds[i % 3]);
    put(img, 6, y + 1, ...leds[(i + 1) % 3]);
    put(img, 8, y + 1, ...leds[(i + 2) % 3]);
    put(img, 11, y + 1, 36, 44, 40);
  }
  for (let x = 4; x <= 11; x += 2) put(img, x, 29, ...hi);
  return img;
}

function stickyBoard() {
  const img = blank(32, 16);
  const cork = [176, 122, 72];
  const grid = [132, 86, 48];
  outlinedRect(img, 0, 0, 32, 16, cork);
  for (let x = 8; x < 31; x += 8) {
    for (let y = 1; y < 15; y++) put(img, x, y, ...grid);
  }
  for (let y of [5, 10]) {
    for (let x = 1; x < 31; x++) put(img, x, y, ...grid);
  }
  note(img, 1, 1, [242, 210, 72], [128, 96, 24], 6, 4);
  note(img, 9, 1, [236, 112, 146], [132, 42, 70], 6, 4);
  note(img, 17, 1, [112, 196, 96], [36, 96, 40], 6, 4);
  note(img, 24, 1, [112, 170, 232], [36, 72, 128], 6, 4);
  note(img, 3, 8, [236, 156, 72], [132, 72, 20], 7, 6);
  note(img, 12, 9, [196, 140, 216], [96, 48, 112], 6, 5);
  note(img, 20, 8, [244, 236, 210], [120, 100, 64], 8, 6);
  return img;
}

function note(img, x, y, fill, edge, w, h) {
  outlinedRect(img, x, y, w, h, fill, edge);
  put(img, x + 1, y, 250, 250, 246);
}

function glassPartition() {
  const img = blank(16, 16);
  const glass = [146, 214, 228, 95];
  const streak = [255, 255, 255, 180];
  const streakSoft = [255, 255, 255, 110];
  const metal = [198, 206, 214];
  const metalDk = [72, 82, 96];
  const metalHi = [236, 242, 248];
  rect(img, 0, 0, 16, 16, glass);
  for (let i = 3; i <= 12; i++) {
    put(img, i, i, ...streak);
    put(img, i + 1, i, ...streakSoft);
  }
  rect(img, 0, 0, 16, 1, metalDk);
  rect(img, 0, 15, 16, 1, metalDk);
  rect(img, 0, 0, 1, 16, metalDk);
  rect(img, 15, 0, 1, 16, metalDk);
  rect(img, 1, 1, 14, 1, metal);
  rect(img, 1, 14, 14, 1, metal);
  rect(img, 1, 1, 1, 14, metal);
  rect(img, 14, 1, 1, 14, metal);
  for (const [x, y] of [[1, 1], [14, 1], [1, 14], [14, 14]]) put(img, x, y, ...metalHi);
  return img;
}

function drawMonitorFront(frame) {
  const img = blank(16, 32);
  const bezel = [34, 38, 46];
  const bezelHi = [78, 86, 98];
  const silver = [194, 202, 212];
  const silverHi = [232, 238, 244];
  const silverDk = [128, 136, 150];
  // Outer slim display housing (x=0..15, y=3..15)
  outlinedRect(img, 0, 3, 16, 13, bezel, SOFT_OUTLINE);
  rect(img, 1, 4, 14, 1, bezelHi);
  // Subtle rounded corners by clearing outer 1px
  put(img, 0, 3, 0, 0, 0, 0);
  put(img, 15, 3, 0, 0, 0, 0);
  put(img, 0, 15, 0, 0, 0, 0);
  put(img, 15, 15, 0, 0, 0, 0);
  put(img, 1, 4, ...SOFT_OUTLINE);
  put(img, 14, 4, ...SOFT_OUTLINE);
  put(img, 1, 14, ...SOFT_OUTLINE);
  put(img, 14, 14, ...SOFT_OUTLINE);
  // Webcam lens centered on top bezel (y=4)
  put(img, 7, 4, 68, 76, 88);
  put(img, 8, 4, 48, 56, 68);
  // Slim aluminum neck (x=7..8, y=16..17), thin base (x=4..11, y=18), contact shadow (x=3..12, y=19)
  put(img, 7, 16, ...silverDk);
  put(img, 8, 16, ...silverDk);
  put(img, 7, 17, ...silverHi);
  put(img, 8, 17, ...silver);
  rect(img, 4, 18, 8, 1, silverHi);
  put(img, 4, 18, ...SOFT_OUTLINE);
  put(img, 5, 18, ...silver);
  put(img, 10, 18, ...silverDk);
  put(img, 11, 18, ...SOFT_OUTLINE);
  rect(img, 3, 19, 10, 1, DESK_SHADOW);
  // Screen face strictly x=2..13, y=5..13 (12x9)
  if (frame === 0) {
    rect(img, 2, 5, 12, 9, [18, 22, 32]);
    for (let i = 0; i < 6; i++) {
      put(img, 3 + i, 11 - i, 28, 36, 50);
      if (4 + i <= 13) put(img, 4 + i, 11 - i, 24, 30, 42);
    }
    rect(img, 2, 13, 12, 1, [14, 17, 24]);
  } else {
    rect(img, 2, 5, 12, 9, [14, 20, 34]);
    // Window chrome + sidebar
    rect(img, 2, 5, 12, 1, [34, 44, 62]);
    put(img, 3, 5, 232, 98, 92);
    put(img, 5, 5, 242, 192, 68);
    rect(img, 2, 6, 2, 7, [22, 30, 48]);
    rect(img, 2, 13, 12, 1, [26, 62, 102]);
    if (frame === 1) {
      rect(img, 5, 7, 5, 1, [112, 204, 248]);
      rect(img, 5, 8, 7, 1, [132, 224, 146]);
      rect(img, 6, 9, 4, 1, [244, 188, 92]);
      rect(img, 5, 10, 6, 1, [196, 142, 246]);
      rect(img, 6, 11, 5, 1, [112, 204, 248]);
      put(img, 12, 11, 255, 255, 255);
      rect(img, 5, 12, 3, 1, [120, 140, 168]);
    } else if (frame === 2) {
      rect(img, 5, 7, 8, 1, [64, 176, 106]);
      rect(img, 5, 8, 6, 1, [232, 96, 102]);
      rect(img, 5, 9, 7, 1, [64, 176, 106]);
      rect(img, 5, 10, 4, 1, [242, 212, 102]);
      rect(img, 6, 11, 6, 1, [110, 212, 236]);
      put(img, 11, 10, 255, 255, 255);
      rect(img, 5, 12, 5, 1, [212, 138, 238]);
    } else {
      // Split editor + mini bar chart
      rect(img, 5, 7, 4, 1, [244, 188, 92]);
      rect(img, 5, 8, 3, 1, [112, 204, 248]);
      rect(img, 5, 9, 4, 1, [132, 224, 146]);
      rect(img, 5, 10, 2, 1, [232, 124, 152]);
      rect(img, 9, 6, 1, 7, [38, 48, 68]);
      rect(img, 10, 10, 1, 2, [92, 218, 172]);
      rect(img, 11, 8, 1, 4, [112, 184, 252]);
      rect(img, 12, 9, 1, 3, [248, 198, 92]);
      rect(img, 5, 12, 3, 1, [188, 214, 240]);
    }
  }
  return img;
}

function drawMonitorBack() {
  const img = blank(16, 32);
  const silver = [202, 208, 218];
  const silverHi = [232, 238, 244];
  const silverMid = [182, 190, 202];
  const silverLo = [154, 162, 174];
  const silverDk = [122, 130, 144];
  const vent = [132, 140, 152];
  const vesaDk = [118, 126, 140];
  const vesaHi = [166, 174, 186];
  // Full-size aluminum backplate x=0..15, y=6..18 (16x13, matching drawMonitorFront)
  outlinedRect(img, 0, 6, 16, 13, silver, SOFT_OUTLINE);
  rect(img, 2, 7, 12, 1, silverHi);
  rect(img, 1, 15, 14, 1, silverMid);
  rect(img, 1, 16, 14, 2, silverLo);
  rect(img, 14, 8, 1, 7, silverMid);
  put(img, 14, 15, ...silverLo);
  // Soft rounded corners
  put(img, 0, 6, 0, 0, 0, 0);
  put(img, 15, 6, 0, 0, 0, 0);
  put(img, 0, 18, 0, 0, 0, 0);
  put(img, 15, 18, 0, 0, 0, 0);
  put(img, 1, 7, ...SOFT_OUTLINE);
  put(img, 14, 7, ...SOFT_OUTLINE);
  put(img, 1, 17, ...SOFT_OUTLINE);
  put(img, 14, 17, ...SOFT_OUTLINE);
  // Subtle top vent slot (x=4..11, y=7)
  rect(img, 4, 7, 8, 1, vent);
  // Centered dual-tone VESA mount block (x=6..9, y=10..13)
  rect(img, 6, 10, 4, 4, vesaDk);
  rect(img, 7, 10, 2, 3, vesaHi);
  put(img, 7, 11, 150, 158, 170);
  put(img, 7, 12, 150, 158, 170);
  put(img, 6, 13, 98, 106, 120);
  put(img, 9, 13, 98, 106, 120);
  rect(img, 6, 14, 4, 1, silverLo);
  // Slim single-column stand neck (x=7..8, y=19..20)
  put(img, 7, 19, ...silverDk);
  put(img, 8, 19, ...silverDk);
  put(img, 7, 20, ...silverHi);
  put(img, 8, 20, ...silverLo);
  // Thin base (x=4..11, y=21) + 1px contact shadow (x=3..12, y=22)
  rect(img, 4, 21, 8, 1, silverHi);
  put(img, 4, 21, ...SOFT_OUTLINE);
  put(img, 10, 21, ...silver);
  put(img, 11, 21, ...SOFT_OUTLINE);
  rect(img, 3, 22, 10, 1, DESK_SHADOW);
  return img;
}

function drawMonitorPortraitFront(frame) {
  const img = blank(16, 32);
  const bezel = [34, 38, 46];
  const silver = [194, 202, 212];
  const silverHi = [232, 238, 244];
  const silverDk = [128, 136, 150];
  // Slim vertical display housing (x=3..12, y=2..16, 10x15)
  outlinedRect(img, 3, 2, 10, 15, bezel, SOFT_OUTLINE);
  put(img, 3, 2, 0, 0, 0, 0);
  put(img, 12, 2, 0, 0, 0, 0);
  put(img, 3, 16, 0, 0, 0, 0);
  put(img, 12, 16, 0, 0, 0, 0);
  // Webcam lens centered on top bezel (y=2)
  put(img, 7, 2, 68, 76, 88);
  put(img, 8, 2, 48, 56, 68);
  // Slim neck (x=7..8, y=17..18), thin base (x=5..10, y=18), contact shadow (x=4..11, y=19)
  put(img, 7, 17, ...silverDk);
  put(img, 8, 17, ...silverDk);
  rect(img, 5, 18, 6, 1, silverHi);
  put(img, 5, 18, ...SOFT_OUTLINE);
  put(img, 7, 18, ...silver);
  put(img, 8, 18, ...silverDk);
  put(img, 10, 18, ...SOFT_OUTLINE);
  rect(img, 4, 19, 8, 1, DESK_SHADOW);
  // Screen glass strictly x=4..11, y=3..15 (8x13)
  if (frame === 0) {
    rect(img, 4, 3, 8, 13, [18, 22, 32]);
    for (let i = 0; i < 6; i++) {
      put(img, 5 + i, 12 - i, 28, 36, 50);
      if (5 + i <= 10) put(img, 5 + i, 11 - i, 24, 30, 42);
    }
    rect(img, 4, 15, 8, 1, [14, 17, 24]);
  } else {
    rect(img, 4, 3, 8, 13, [14, 20, 34]);
    // Top title bar + scrollbar track
    rect(img, 4, 3, 8, 1, [34, 44, 62]);
    put(img, 4, 3, 232, 98, 92);
    put(img, 6, 3, 242, 192, 68);
    rect(img, 11, 4, 1, 11, [24, 34, 52]);
    if (frame === 1) {
      // Portrait IDE code view
      rect(img, 4, 15, 8, 1, [26, 62, 102]);
      rect(img, 11, 5, 1, 3, [86, 112, 148]);
      rect(img, 4, 5, 4, 1, [112, 204, 248]);
      rect(img, 5, 6, 5, 1, [132, 224, 146]);
      rect(img, 5, 7, 3, 1, [244, 188, 92]);
      rect(img, 4, 8, 5, 1, [196, 142, 246]);
      rect(img, 5, 9, 4, 1, [112, 204, 248]);
      rect(img, 5, 10, 2, 1, [232, 124, 152]);
      put(img, 8, 10, 255, 255, 255);
      rect(img, 4, 11, 4, 1, [132, 224, 146]);
      rect(img, 5, 12, 5, 1, [120, 140, 168]);
      rect(img, 4, 13, 3, 1, [244, 188, 92]);
    } else if (frame === 2) {
      // Log terminal stream
      rect(img, 4, 15, 8, 1, [28, 78, 56]);
      rect(img, 11, 8, 1, 4, [72, 178, 124]);
      put(img, 4, 5, 92, 218, 146);
      rect(img, 6, 5, 4, 1, [188, 214, 240]);
      put(img, 4, 6, 92, 218, 146);
      rect(img, 6, 6, 3, 1, [132, 224, 146]);
      put(img, 4, 7, 248, 198, 92);
      rect(img, 6, 7, 4, 1, [242, 212, 102]);
      put(img, 4, 8, 92, 218, 146);
      rect(img, 6, 8, 5, 1, [110, 212, 236]);
      put(img, 4, 9, 232, 96, 102);
      rect(img, 6, 9, 4, 1, [232, 124, 152]);
      put(img, 4, 10, 92, 218, 146);
      rect(img, 6, 10, 3, 1, [188, 214, 240]);
      put(img, 4, 11, 112, 204, 248);
      rect(img, 6, 11, 4, 1, [112, 204, 248]);
      put(img, 4, 12, 92, 218, 146);
      rect(img, 6, 12, 2, 1, [132, 224, 146]);
      put(img, 4, 13, 112, 204, 248);
      put(img, 6, 13, 255, 255, 255);
    } else {
      // Diff / structure tree
      rect(img, 4, 15, 8, 1, [64, 48, 98]);
      rect(img, 11, 11, 1, 3, [196, 142, 246]);
      rect(img, 4, 4, 1, 11, [38, 48, 68]);
      put(img, 4, 5, 64, 176, 106);
      rect(img, 6, 5, 4, 1, [132, 224, 146]);
      put(img, 4, 6, 64, 176, 106);
      rect(img, 6, 6, 5, 1, [132, 224, 146]);
      put(img, 4, 7, 232, 96, 102);
      rect(img, 6, 7, 3, 1, [232, 96, 102]);
      rect(img, 5, 8, 4, 1, [120, 140, 168]);
      put(img, 4, 9, 242, 192, 68);
      rect(img, 6, 9, 4, 1, [244, 188, 92]);
      rect(img, 5, 10, 5, 1, [112, 204, 248]);
      put(img, 4, 11, 64, 176, 106);
      rect(img, 6, 11, 3, 1, [132, 224, 146]);
      put(img, 10, 11, 255, 255, 255);
      put(img, 4, 12, 232, 96, 102);
      rect(img, 6, 12, 4, 1, [232, 96, 102]);
      rect(img, 5, 13, 4, 1, [212, 138, 238]);
    }
  }
  return img;
}

function drawMonitorPortraitBack() {
  const img = blank(16, 32);
  const silver = [202, 208, 218];
  const silverHi = [232, 238, 244];
  const silverMid = [182, 190, 202];
  const silverLo = [154, 162, 174];
  const vent = [132, 140, 152];
  const vesaDk = [118, 126, 140];
  const vesaHi = [166, 174, 186];
  // Full-size vertical aluminum backplate x=3..12, y=5..19 (10x15, matching drawMonitorPortraitFront)
  outlinedRect(img, 3, 5, 10, 15, silver, SOFT_OUTLINE);
  rect(img, 4, 6, 8, 2, silverHi);
  rect(img, 4, 16, 8, 1, silverMid);
  rect(img, 4, 17, 8, 2, silverLo);
  rect(img, 11, 8, 1, 5, silverMid);
  rect(img, 11, 13, 1, 4, silverLo);
  // Soft rounded corners
  put(img, 3, 5, 0, 0, 0, 0);
  put(img, 12, 5, 0, 0, 0, 0);
  put(img, 3, 19, 0, 0, 0, 0);
  put(img, 12, 19, 0, 0, 0, 0);
  put(img, 4, 6, ...SOFT_OUTLINE);
  put(img, 11, 6, ...SOFT_OUTLINE);
  put(img, 4, 18, ...SOFT_OUTLINE);
  put(img, 11, 18, ...SOFT_OUTLINE);
  // Subtle top vent slot (x=6..9, y=6)
  rect(img, 6, 6, 4, 1, vent);
  // Centered dual-tone VESA mount block (x=6..9, y=10..13)
  rect(img, 6, 10, 4, 4, vesaDk);
  rect(img, 7, 10, 2, 3, vesaHi);
  put(img, 7, 11, 150, 158, 170);
  put(img, 7, 12, 150, 158, 170);
  put(img, 6, 13, 98, 106, 120);
  put(img, 9, 13, 98, 106, 120);
  rect(img, 6, 14, 4, 1, silverLo);
  // Slim single-column stand neck (x=7..8, y=20)
  put(img, 7, 20, ...silverHi);
  put(img, 8, 20, ...silverLo);
  // Thin base (x=5..10, y=21) + 1px contact shadow (x=4..11, y=22)
  rect(img, 5, 21, 6, 1, silverHi);
  put(img, 5, 21, ...SOFT_OUTLINE);
  put(img, 9, 21, ...silver);
  put(img, 10, 21, ...SOFT_OUTLINE);
  rect(img, 4, 22, 8, 1, DESK_SHADOW);
  return img;
}

const MACBOOK_PALETTES = {
  silver: {
    hi: [232, 238, 244],
    mid: [184, 192, 204],
    lo: [128, 136, 150],
    logoMatte: [132, 140, 154],
    logoLit: [255, 255, 255],
    logoGlow: [212, 232, 255],
    lidRim: [252, 254, 255],
  },
  gray: {
    hi: [142, 148, 160],
    mid: [94, 100, 112],
    lo: [58, 64, 74],
    logoMatte: [66, 70, 80],
    logoLit: [242, 248, 255],
    logoGlow: [152, 178, 214],
    lidRim: [198, 210, 228],
  },
};

function drawMacbookFront(variant, frame) {
  const pal = MACBOOK_PALETTES[variant];
  const img = blank(16, 16);
  // Open display lid (x=2..13, y=1..8)
  outlinedRect(img, 2, 1, 12, 8, [26, 28, 36], SOFT_OUTLINE);
  rect(img, 2, 1, 12, 1, SOFT_OUTLINE);
  put(img, 2, 1, 0, 0, 0, 0);
  put(img, 13, 1, 0, 0, 0, 0);
  put(img, 3, 1, ...SOFT_OUTLINE);
  put(img, 12, 1, ...SOFT_OUTLINE);
  // Screen face strictly x=3..12, y=2..7 (10x6)
  if (frame === 0) {
    rect(img, 3, 2, 10, 6, [16, 20, 28]);
    put(img, 4, 6, 28, 34, 46);
    put(img, 5, 5, 28, 34, 46);
    put(img, 6, 4, 28, 34, 46);
    put(img, 7, 3, 24, 30, 42);
  } else {
    rect(img, 3, 2, 10, 6, [14, 24, 40]);
    rect(img, 3, 2, 10, 1, [34, 48, 72]);
    if (frame === 1) {
      rect(img, 4, 3, 5, 1, [110, 212, 248]);
      rect(img, 4, 4, 7, 1, [132, 228, 146]);
      rect(img, 5, 5, 4, 1, [248, 192, 92]);
      rect(img, 4, 6, 6, 1, [196, 148, 248]);
      put(img, 11, 6, 255, 255, 255);
      rect(img, 3, 7, 10, 1, [28, 68, 114]);
    } else {
      rect(img, 4, 3, 7, 1, [72, 196, 122]);
      rect(img, 4, 4, 4, 1, [242, 108, 114]);
      rect(img, 5, 5, 6, 1, [246, 212, 96]);
      rect(img, 4, 6, 5, 1, [118, 216, 242]);
      put(img, 10, 5, 255, 255, 255);
      rect(img, 3, 7, 10, 1, [54, 46, 98]);
    }
  }
  // Hinge bar (y=8) + aluminum keyboard deck (y=9..13)
  rect(img, 2, 8, 12, 1, [36, 38, 46]);
  put(img, 2, 8, ...SOFT_OUTLINE);
  put(img, 13, 8, ...SOFT_OUTLINE);
  outlinedRect(img, 1, 9, 14, 5, pal.mid, SOFT_OUTLINE);
  rect(img, 2, 9, 12, 1, frame === 0 ? pal.lo : pal.hi);
  // Chiclet keyboard rows
  for (let x = 3; x <= 12; x++) {
    if (x % 2 === 1) {
      put(img, x, 9, 44, 48, 56);
      put(img, x, 10, 38, 42, 50);
    } else {
      put(img, x, 10, 46, 50, 58);
      put(img, x, 11, 38, 42, 50);
    }
  }
  rect(img, 4, 11, 8, 1, [42, 46, 54]);
  // Centered Force Touch trackpad (y=12)
  rect(img, 6, 12, 4, 1, pal.lo);
  rect(img, 2, 12, 3, 1, pal.hi);
  rect(img, 11, 12, 3, 1, pal.hi);
  // Subtle rounded bottom corners + 1px contact shadow (y=14)
  put(img, 1, 13, 0, 0, 0, 0);
  put(img, 14, 13, 0, 0, 0, 0);
  put(img, 2, 13, ...SOFT_OUTLINE);
  put(img, 13, 13, ...SOFT_OUTLINE);
  rect(img, 2, 14, 12, 1, DESK_SHADOW);
  return img;
}

function drawMacbookBack(variant, lit) {
  const pal = MACBOOK_PALETTES[variant];
  const img = blank(16, 16);
  const topHi = lit ? (variant === 'silver' ? [244, 250, 255] : [176, 194, 218]) : pal.hi;
  const rimEdge = variant === 'silver' ? [204, 232, 255] : [146, 180, 218];
  const glow = variant === 'silver' ? [196, 224, 252] : [144, 174, 212];
  // Widescreen aluminum lid x=1..14, y=4..13 (14x10, matching front MacBook 14px width)
  outlinedRect(img, 1, 4, 14, 10, pal.mid, SOFT_OUTLINE);
  rect(img, 2, 5, 12, 1, topHi);
  rect(img, 2, 6, 12, 2, mix(pal.hi, pal.mid, 0.35));
  rect(img, 2, 8, 12, 3, pal.mid);
  rect(img, 2, 11, 12, 1, pal.lo);
  rect(img, 2, 12, 12, 1, [42, 38, 46]);
  rect(img, 2, 13, 12, 1, pal.lo);
  // Top rounded corners
  put(img, 1, 4, 0, 0, 0, 0);
  put(img, 14, 4, 0, 0, 0, 0);
  put(img, 2, 4, ...SOFT_OUTLINE);
  put(img, 13, 4, ...SOFT_OUTLINE);
  if (lit) {
    // Soft backlit top edge reflection
    put(img, 3, 4, ...rimEdge);
    rect(img, 4, 4, 8, 1, topHi);
    put(img, 12, 4, ...rimEdge);
    // Subtle cool-blue halo around centered 2x2 emblem
    put(img, 6, 7, ...glow);
    put(img, 9, 7, ...glow);
    put(img, 6, 8, ...glow);
    put(img, 9, 8, ...glow);
    put(img, 7, 6, ...glow);
    put(img, 8, 6, ...glow);
  }
  const logoCol = lit ? pal.logoLit : pal.logoMatte;
  rect(img, 7, 7, 2, 2, logoCol);
  rect(img, 2, 14, 12, 1, DESK_SHADOW);
  return img;
}

function drawMacbookClosed(variant) {
  const pal = MACBOOK_PALETTES[variant];
  const img = blank(16, 16);
  // Flat closed aluminum lid resting low x=1..14, y=7..13 (14x7, matching open 14px width)
  outlinedRect(img, 1, 7, 14, 7, pal.mid, SOFT_OUTLINE);
  rect(img, 2, 8, 12, 1, pal.hi);
  rect(img, 2, 9, 12, 1, mix(pal.hi, pal.mid, 0.35));
  rect(img, 2, 10, 12, 2, pal.mid);
  rect(img, 2, 12, 12, 1, pal.lo);
  // Thumb notch centered on front lip
  rect(img, 6, 12, 4, 1, [42, 46, 54]);
  // Soft corner rounding
  put(img, 1, 7, 0, 0, 0, 0);
  put(img, 14, 7, 0, 0, 0, 0);
  put(img, 2, 7, ...SOFT_OUTLINE);
  put(img, 13, 7, ...SOFT_OUTLINE);
  put(img, 1, 13, 0, 0, 0, 0);
  put(img, 14, 13, 0, 0, 0, 0);
  put(img, 2, 13, ...SOFT_OUTLINE);
  put(img, 13, 13, ...SOFT_OUTLINE);
  // Subtle imprint on lid top
  rect(img, 7, 10, 2, 1, pal.logoMatte);
  rect(img, 2, 14, 12, 1, DESK_SHADOW);
  return img;
}

function deskSucculent() {
  const img = blank(16, 16);
  const pot = [188, 104, 68];
  const potHi = [220, 142, 100];
  const potDk = [134, 66, 44];
  const soil = [78, 54, 42];
  const leafDk = [56, 106, 74];
  const leaf = [92, 162, 110];
  const leafHi = [160, 220, 158];
  const tip = [212, 128, 142];
  // Miniature rosette succulent (x=4..11, y=5..13)
  put(img, 7, 5, ...SOFT_OUTLINE);
  put(img, 8, 5, ...SOFT_OUTLINE);
  put(img, 6, 6, ...SOFT_OUTLINE);
  put(img, 7, 6, ...tip);
  put(img, 8, 6, ...leafHi);
  put(img, 9, 6, ...SOFT_OUTLINE);
  put(img, 5, 7, ...SOFT_OUTLINE);
  put(img, 6, 7, ...leaf);
  put(img, 7, 7, ...leafHi);
  put(img, 8, 7, ...leafHi);
  put(img, 9, 7, ...leaf);
  put(img, 10, 7, ...SOFT_OUTLINE);
  put(img, 4, 8, ...SOFT_OUTLINE);
  put(img, 5, 8, ...tip);
  put(img, 6, 8, ...leafDk);
  put(img, 7, 8, ...leaf);
  put(img, 8, 8, ...leaf);
  put(img, 9, 8, ...leafDk);
  put(img, 10, 8, ...tip);
  put(img, 11, 8, ...SOFT_OUTLINE);
  // Mini terracotta pot (y=9..13)
  put(img, 4, 9, ...SOFT_OUTLINE);
  put(img, 5, 9, ...potHi);
  put(img, 6, 9, ...potHi);
  put(img, 7, 9, ...soil);
  put(img, 8, 9, ...soil);
  put(img, 9, 9, ...potHi);
  put(img, 10, 9, ...pot);
  put(img, 11, 9, ...SOFT_OUTLINE);
  put(img, 4, 10, ...SOFT_OUTLINE);
  put(img, 5, 10, ...potHi);
  rect(img, 6, 10, 4, 1, pot);
  put(img, 10, 10, ...potDk);
  put(img, 11, 10, ...SOFT_OUTLINE);
  for (const y of [11, 12]) {
    put(img, 5, y, ...SOFT_OUTLINE);
    put(img, 6, y, ...potHi);
    put(img, 7, y, ...pot);
    put(img, 8, y, ...pot);
    put(img, 9, y, ...potDk);
    put(img, 10, y, ...SOFT_OUTLINE);
  }
  rect(img, 6, 13, 4, 1, SOFT_OUTLINE);
  rect(img, 5, 14, 6, 1, DESK_SHADOW);
  return img;
}

function deskCactus() {
  const img = blank(16, 16);
  const pot = [188, 104, 68];
  const potHi = [220, 142, 100];
  const potDk = [134, 66, 44];
  const green = [68, 150, 84];
  const greenHi = [118, 200, 114];
  const greenDk = [42, 98, 54];
  const flower = [238, 108, 138];
  const pollen = [252, 220, 98];
  // Small pink blossom on top (x=4..11, y=4..13)
  put(img, 6, 4, ...SOFT_OUTLINE);
  put(img, 7, 4, ...flower);
  put(img, 8, 4, ...pollen);
  put(img, 9, 4, ...SOFT_OUTLINE);
  // Cactus body + side bud
  put(img, 6, 5, ...SOFT_OUTLINE);
  put(img, 7, 5, ...greenHi);
  put(img, 8, 5, ...green);
  put(img, 9, 5, ...SOFT_OUTLINE);
  put(img, 6, 6, ...SOFT_OUTLINE);
  put(img, 7, 6, ...greenHi);
  put(img, 8, 6, ...greenDk);
  put(img, 9, 6, ...SOFT_OUTLINE);
  put(img, 10, 6, ...SOFT_OUTLINE);
  put(img, 11, 6, ...SOFT_OUTLINE);
  put(img, 6, 7, ...SOFT_OUTLINE);
  put(img, 7, 7, ...green);
  put(img, 8, 7, 232, 236, 208);
  put(img, 9, 7, ...greenDk);
  put(img, 10, 7, ...greenHi);
  put(img, 11, 7, ...SOFT_OUTLINE);
  put(img, 6, 8, ...SOFT_OUTLINE);
  put(img, 7, 8, ...greenHi);
  put(img, 8, 8, ...green);
  put(img, 9, 8, ...greenDk);
  put(img, 10, 8, ...SOFT_OUTLINE);
  put(img, 6, 9, ...SOFT_OUTLINE);
  put(img, 7, 9, ...green);
  put(img, 8, 9, ...greenDk);
  put(img, 9, 9, ...SOFT_OUTLINE);
  // Mini terracotta pot (y=10..13)
  put(img, 4, 10, ...SOFT_OUTLINE);
  put(img, 5, 10, ...potHi);
  rect(img, 6, 10, 4, 1, pot);
  put(img, 10, 10, ...potDk);
  put(img, 11, 10, ...SOFT_OUTLINE);
  for (const y of [11, 12]) {
    put(img, 5, y, ...SOFT_OUTLINE);
    put(img, 6, y, ...potHi);
    put(img, 7, y, ...pot);
    put(img, 8, y, ...pot);
    put(img, 9, y, ...potDk);
    put(img, 10, y, ...SOFT_OUTLINE);
  }
  rect(img, 6, 13, 4, 1, SOFT_OUTLINE);
  rect(img, 5, 14, 6, 1, DESK_SHADOW);
  return img;
}

function deskDuck() {
  const img = blank(16, 16);
  const yBase = [246, 204, 52];
  const yHi = [255, 240, 130];
  const yDk = [206, 152, 28];
  const bill = [236, 112, 34];
  const billHi = [250, 164, 72];
  // Miniature rubber duck (x=3..11, y=6..13)
  rect(img, 6, 6, 3, 1, SOFT_OUTLINE);
  put(img, 5, 7, ...SOFT_OUTLINE);
  put(img, 6, 7, ...yHi);
  put(img, 7, 7, ...yHi);
  put(img, 8, 7, ...yBase);
  put(img, 9, 7, ...SOFT_OUTLINE);
  // 2px orange bill + 1px eye
  put(img, 3, 8, ...billHi);
  put(img, 4, 8, ...bill);
  put(img, 5, 8, ...SOFT_OUTLINE);
  put(img, 6, 8, ...SOFT_OUTLINE);
  put(img, 7, 8, ...yBase);
  put(img, 8, 8, ...yBase);
  put(img, 9, 8, ...SOFT_OUTLINE);
  put(img, 5, 9, ...SOFT_OUTLINE);
  put(img, 6, 9, ...yBase);
  put(img, 7, 9, ...yBase);
  put(img, 8, 9, ...yBase);
  put(img, 9, 9, ...SOFT_OUTLINE);
  put(img, 10, 9, ...SOFT_OUTLINE);
  // Plump body + wing highlight + tail
  put(img, 5, 10, ...SOFT_OUTLINE);
  put(img, 6, 10, ...yBase);
  put(img, 7, 10, ...yHi);
  put(img, 8, 10, ...yHi);
  put(img, 9, 10, ...yBase);
  put(img, 10, 10, ...yHi);
  put(img, 11, 10, ...SOFT_OUTLINE);
  put(img, 5, 11, ...SOFT_OUTLINE);
  put(img, 6, 11, ...yBase);
  put(img, 7, 11, ...yDk);
  put(img, 8, 11, ...yDk);
  put(img, 9, 11, ...yBase);
  put(img, 10, 11, ...yDk);
  put(img, 11, 11, ...SOFT_OUTLINE);
  put(img, 5, 12, ...SOFT_OUTLINE);
  rect(img, 6, 12, 4, 1, yDk);
  put(img, 10, 12, ...SOFT_OUTLINE);
  rect(img, 6, 13, 4, 1, SOFT_OUTLINE);
  rect(img, 4, 14, 7, 1, DESK_SHADOW);
  return img;
}

function deskLuckyCat() {
  const img = blank(16, 16);
  const white = [244, 240, 234];
  const shade = [196, 190, 184];
  const red = [208, 54, 52];
  const gold = [244, 198, 58];
  const goldHi = [255, 234, 134];
  const pink = [238, 148, 156];
  const nose = [176, 94, 94];
  // Miniature maneki-neko (x=4..11, y=5..13)
  put(img, 5, 5, ...SOFT_OUTLINE);
  put(img, 6, 5, ...pink);
  put(img, 9, 5, ...pink);
  put(img, 10, 5, ...SOFT_OUTLINE);
  // Head
  put(img, 4, 6, ...SOFT_OUTLINE);
  rect(img, 5, 6, 6, 1, white);
  put(img, 11, 6, ...SOFT_OUTLINE);
  // Raised left paw + eyes
  put(img, 4, 7, ...pink);
  put(img, 5, 7, ...white);
  put(img, 6, 7, ...SOFT_OUTLINE);
  put(img, 7, 7, ...white);
  put(img, 8, 7, ...white);
  put(img, 9, 7, ...SOFT_OUTLINE);
  put(img, 10, 7, ...white);
  put(img, 11, 7, ...SOFT_OUTLINE);
  // Cheeks + nose
  put(img, 4, 8, ...white);
  put(img, 5, 8, ...pink);
  put(img, 6, 8, ...white);
  put(img, 7, 8, ...nose);
  put(img, 8, 8, ...nose);
  put(img, 9, 8, ...white);
  put(img, 10, 8, ...pink);
  put(img, 11, 8, ...SOFT_OUTLINE);
  // Red collar + gold bell
  put(img, 4, 9, ...SOFT_OUTLINE);
  rect(img, 5, 9, 6, 1, red);
  put(img, 7, 9, ...gold);
  put(img, 8, 9, ...goldHi);
  put(img, 11, 9, ...SOFT_OUTLINE);
  // Body + koban coin
  put(img, 4, 10, ...SOFT_OUTLINE);
  put(img, 5, 10, ...white);
  put(img, 6, 10, ...white);
  put(img, 7, 10, ...goldHi);
  put(img, 8, 10, ...gold);
  put(img, 9, 10, ...white);
  put(img, 10, 10, ...shade);
  put(img, 11, 10, ...SOFT_OUTLINE);
  put(img, 4, 11, ...SOFT_OUTLINE);
  put(img, 5, 11, ...white);
  put(img, 6, 11, ...white);
  put(img, 7, 11, ...gold);
  put(img, 8, 11, ...gold);
  put(img, 9, 11, ...white);
  put(img, 10, 11, ...shade);
  put(img, 11, 11, ...SOFT_OUTLINE);
  put(img, 4, 12, ...SOFT_OUTLINE);
  rect(img, 5, 12, 4, 1, white);
  rect(img, 9, 12, 2, 1, shade);
  put(img, 11, 12, ...SOFT_OUTLINE);
  rect(img, 5, 13, 6, 1, SOFT_OUTLINE);
  rect(img, 4, 14, 8, 1, DESK_SHADOW);
  return img;
}

function deskLamp(on) {
  const img = blank(16, 16);
  const metal = [178, 186, 198];
  const shade = [64, 72, 84];
  const shadeHi = [110, 120, 136];
  // Warm glow cone under shade when on (kept inside x=3..11, y=6..12)
  if (on) {
    rect(img, 4, 6, 4, 2, [255, 236, 150, 95]);
    rect(img, 3, 8, 6, 2, [255, 236, 150, 70]);
    rect(img, 3, 10, 6, 3, [255, 232, 140, 45]);
  }
  // Slender base (x=6..11, y=12..13)
  rect(img, 6, 12, 6, 1, metal);
  put(img, 6, 12, ...SOFT_OUTLINE);
  put(img, 11, 12, ...SOFT_OUTLINE);
  rect(img, 6, 13, 6, 1, SOFT_OUTLINE);
  // Thin articulated arm
  for (const [x, y] of [[10, 11], [11, 10], [11, 9], [11, 8], [10, 7], [9, 6], [8, 5]]) {
    put(img, x, y, ...SOFT_OUTLINE);
    put(img, x - 1, y, ...metal);
  }
  // Compact lamp shade (x=3..8, y=3..5)
  rect(img, 4, 3, 4, 1, SOFT_OUTLINE);
  put(img, 3, 4, ...SOFT_OUTLINE);
  put(img, 4, 4, ...shade);
  put(img, 5, 4, ...shadeHi);
  put(img, 6, 4, ...shadeHi);
  put(img, 7, 4, ...shade);
  put(img, 8, 4, ...SOFT_OUTLINE);
  put(img, 3, 5, ...SOFT_OUTLINE);
  put(img, 8, 5, ...SOFT_OUTLINE);
  if (on) {
    rect(img, 4, 5, 4, 1, [252, 204, 88]);
    put(img, 5, 5, 255, 248, 192);
    put(img, 6, 5, 255, 250, 212);
  } else {
    rect(img, 4, 5, 4, 1, [48, 52, 62]);
    put(img, 5, 5, 114, 120, 130);
  }
  rect(img, 6, 14, 6, 1, DESK_SHADOW);
  return img;
}

function deskBooks() {
  const img = blank(16, 16);
  const pages = [242, 234, 214];
  const red = [196, 72, 72];
  const yellow = [218, 164, 60];
  const teal = [58, 148, 150];
  const tealDk = [40, 108, 112];
  const cup = [92, 128, 166];
  const cupHi = [136, 172, 210];
  // Stack of 3 mini books (x=3..8, y=8..13)
  put(img, 3, 8, ...SOFT_OUTLINE);
  rect(img, 4, 8, 3, 1, red);
  put(img, 7, 8, ...SOFT_OUTLINE);
  put(img, 3, 9, ...SOFT_OUTLINE);
  rect(img, 4, 9, 3, 1, pages);
  put(img, 7, 9, ...SOFT_OUTLINE);
  put(img, 3, 10, ...SOFT_OUTLINE);
  rect(img, 4, 10, 4, 1, yellow);
  put(img, 8, 10, ...SOFT_OUTLINE);
  put(img, 3, 11, ...SOFT_OUTLINE);
  rect(img, 4, 11, 4, 1, teal);
  put(img, 8, 11, ...SOFT_OUTLINE);
  put(img, 3, 12, ...SOFT_OUTLINE);
  rect(img, 4, 12, 3, 1, pages);
  put(img, 7, 12, ...tealDk);
  put(img, 8, 12, ...SOFT_OUTLINE);
  rect(img, 3, 13, 6, 1, SOFT_OUTLINE);
  // Slim pen cup (x=9..12, y=6..13)
  put(img, 11, 6, 248, 214, 78);
  put(img, 10, 7, 238, 104, 118);
  put(img, 11, 7, 248, 214, 78);
  put(img, 10, 8, 238, 104, 118);
  put(img, 11, 8, 248, 214, 78);
  put(img, 12, 8, ...SOFT_OUTLINE);
  put(img, 9, 9, ...SOFT_OUTLINE);
  put(img, 10, 9, ...cupHi);
  put(img, 11, 9, ...cup);
  put(img, 12, 9, ...SOFT_OUTLINE);
  for (const y of [10, 11, 12]) {
    put(img, 9, y, ...SOFT_OUTLINE);
    put(img, 10, y, ...cupHi);
    put(img, 11, y, ...cup);
    put(img, 12, y, ...SOFT_OUTLINE);
  }
  rect(img, 9, 13, 4, 1, SOFT_OUTLINE);
  rect(img, 3, 14, 10, 1, DESK_SHADOW);
  return img;
}

function drawErgoChairBase(img) {
  const stem = [142, 150, 164];
  const stemHi = [204, 212, 224];
  const frameDk = [44, 48, 56];
  const wheel = [38, 40, 48];
  // Chrome gas-lift cylinder (y=25..27)
  outlinedRect(img, 6, 25, 4, 3, stem, SOFT_OUTLINE);
  put(img, 7, 25, ...stemHi);
  put(img, 7, 26, ...stemHi);
  // Five-star splayed legs + casters resting at y=28..31
  rect(img, 2, 28, 12, 2, frameDk);
  rect(img, 3, 28, 10, 1, [74, 80, 92]);
  put(img, 2, 28, 0, 0, 0, 0);
  put(img, 13, 28, 0, 0, 0, 0);
  // Clear underside gaps between spokes
  put(img, 4, 29, 0, 0, 0, 0);
  put(img, 11, 29, 0, 0, 0, 0);
  // Symmetrical casters / wheels (y=29..31)
  for (const [wx, wy] of [[2, 29], [5, 30], [9, 30], [12, 29]]) {
    put(img, wx, wy, ...wheel);
    put(img, wx + 1, wy, ...wheel);
    put(img, wx, wy + 1, ...SOFT_OUTLINE);
    put(img, wx + 1, wy + 1, ...SOFT_OUTLINE);
  }
  put(img, 7, 29, ...frameDk);
  put(img, 8, 29, ...frameDk);
  put(img, 7, 30, ...SOFT_OUTLINE);
  put(img, 8, 30, ...SOFT_OUTLINE);
}

function drawErgoHeadrest(img, isBack) {
  const mesh = [48, 54, 64];
  const meshHi = [84, 92, 106];
  const silver = [178, 186, 198];
  const silverHi = [226, 234, 242];
  if (isBack) {
    // Bracket snug against backrest (y=8..9) + compact headrest (x=4..11, y=6..8)
    outlinedRect(img, 6, 8, 4, 2, silver, SOFT_OUTLINE);
    rect(img, 7, 8, 1, 1, silverHi);
    outlinedRect(img, 4, 6, 8, 3, [56, 62, 72], SOFT_OUTLINE);
    rect(img, 5, 7, 6, 1, silver);
    put(img, 4, 6, 0, 0, 0, 0);
    put(img, 11, 6, 0, 0, 0, 0);
    put(img, 5, 6, ...SOFT_OUTLINE);
    put(img, 10, 6, ...SOFT_OUTLINE);
  } else {
    // Low front headrest (x=4..11, y=7..9) + snug bracket (y=9..10) so it never pokes above character heads
    outlinedRect(img, 6, 9, 4, 2, silver, SOFT_OUTLINE);
    rect(img, 7, 9, 1, 1, silverHi);
    outlinedRect(img, 4, 7, 8, 3, mesh, SOFT_OUTLINE);
    rect(img, 5, 8, 6, 1, meshHi);
    put(img, 4, 7, 0, 0, 0, 0);
    put(img, 11, 7, 0, 0, 0, 0);
    put(img, 5, 7, ...SOFT_OUTLINE);
    put(img, 10, 7, ...SOFT_OUTLINE);
  }
}

function drawErgoChair(facing, exec) {
  const img = blank(16, 32);
  const meshDk = [42, 46, 54];
  const mesh = [52, 58, 68];
  const meshHi = [84, 92, 106];
  const frame = [66, 72, 84];
  const silver = [158, 166, 180];
  const isBack = facing === 'back';

  // Base + wheels (y=25..31)
  drawErgoChairBase(img);

  if (isBack) {
    // High ergonomic backrest (x=3..12, y=7..20)
    outlinedRect(img, 3, 7, 10, 14, mesh, SOFT_OUTLINE);
    rect(img, 4, 8, 8, 1, meshHi);
    for (let y = 9; y <= 19; y++) {
      for (let x = 4; x <= 11; x++) {
        if ((x + y) % 2 === 0) put(img, x, y, ...meshDk);
      }
    }
    put(img, 3, 7, 0, 0, 0, 0);
    put(img, 12, 7, 0, 0, 0, 0);
    put(img, 4, 7, ...SOFT_OUTLINE);
    put(img, 11, 7, ...SOFT_OUTLINE);
    // Exoskeleton Y-spine frame + adjustable lumbar support
    rect(img, 6, 10, 4, 10, frame);
    rect(img, 7, 10, 2, 10, silver);
    put(img, 5, 10, ...frame);
    put(img, 10, 10, ...frame);
    put(img, 4, 9, ...frame);
    put(img, 11, 9, ...frame);
    outlinedRect(img, 4, 15, 8, 3, frame, SOFT_OUTLINE);
    rect(img, 5, 16, 6, 1, silver);
  } else {
    // Softly widened front backrest (x=2..13, y=9..20) visible outside character shoulders
    outlinedRect(img, 2, 9, 12, 12, mesh, SOFT_OUTLINE);
    rect(img, 3, 10, 10, 1, meshHi);
    for (let y = 11; y <= 19; y++) {
      for (let x = 3; x <= 12; x++) {
        if ((x + y) % 2 === 0) put(img, x, y, ...meshDk);
      }
    }
    put(img, 2, 9, 0, 0, 0, 0);
    put(img, 13, 9, 0, 0, 0, 0);
    put(img, 3, 9, ...SOFT_OUTLINE);
    put(img, 12, 9, ...SOFT_OUTLINE);
    // Subtle front lumbar curve highlight
    rect(img, 4, 15, 8, 2, frame);
    rect(img, 5, 15, 6, 1, meshHi);
  }

  // Padded armrests (left x=1..3, right x=12..14)
  outlinedRect(img, 1, 16, 3, 6, frame, SOFT_OUTLINE);
  outlinedRect(img, 12, 16, 3, 6, frame, SOFT_OUTLINE);
  rect(img, 2, 17, 1, 1, meshHi);
  rect(img, 13, 17, 1, 1, meshHi);

  // Contoured seat cushion (y=20..24)
  outlinedRect(img, 2, 20, 12, 5, isBack ? frame : mesh, SOFT_OUTLINE);
  rect(img, 3, 21, 10, 1, isBack ? mesh : meshHi);
  rect(img, 3, 23, 10, 1, meshDk);

  if (exec) drawErgoHeadrest(img, isBack);
  return img;
}

function proceduralProps() {
  return [
    ['props/window_day.png', drawWindow(false)],
    ['props/window_night.png', drawWindow(true)],
    ['props/coffee_machine_1.png', coffeeMachine(0)],
    ['props/coffee_machine_2.png', coffeeMachine(1)],
    ['props/coffee_machine_3.png', coffeeMachine(2)],
    ['props/water_cooler.png', waterCooler()],
    ['props/snack_bar.png', snackBar()],
    ['props/arcade_1.png', arcade(0)],
    ['props/arcade_2.png', arcade(1)],
    ['props/cat_tree.png', catTree()],
    ['props/server_rack_1.png', serverRack(0)],
    ['props/server_rack_2.png', serverRack(1)],
    ['props/server_rack_3.png', serverRack(2)],
    ['props/sticky_board.png', stickyBoard()],
    ['props/glass_partition.png', glassPartition()],
    ['props/monitor_front_off.png', drawMonitorFront(0)],
    ['props/monitor_front_on_1.png', drawMonitorFront(1)],
    ['props/monitor_front_on_2.png', drawMonitorFront(2)],
    ['props/monitor_front_on_3.png', drawMonitorFront(3)],
    ['props/monitor_back.png', drawMonitorBack()],
    ['props/monitor_portrait_front_off.png', drawMonitorPortraitFront(0)],
    ['props/monitor_portrait_front_on_1.png', drawMonitorPortraitFront(1)],
    ['props/monitor_portrait_front_on_2.png', drawMonitorPortraitFront(2)],
    ['props/monitor_portrait_front_on_3.png', drawMonitorPortraitFront(3)],
    ['props/monitor_portrait_back.png', drawMonitorPortraitBack()],
    ['props/macbook_silver_front_off.png', drawMacbookFront('silver', 0)],
    ['props/macbook_silver_front_on_1.png', drawMacbookFront('silver', 1)],
    ['props/macbook_silver_front_on_2.png', drawMacbookFront('silver', 2)],
    ['props/macbook_silver_back.png', drawMacbookBack('silver', false)],
    ['props/macbook_silver_back_lit.png', drawMacbookBack('silver', true)],
    ['props/macbook_silver_closed.png', drawMacbookClosed('silver')],
    ['props/macbook_gray_front_off.png', drawMacbookFront('gray', 0)],
    ['props/macbook_gray_front_on_1.png', drawMacbookFront('gray', 1)],
    ['props/macbook_gray_front_on_2.png', drawMacbookFront('gray', 2)],
    ['props/macbook_gray_back.png', drawMacbookBack('gray', false)],
    ['props/macbook_gray_back_lit.png', drawMacbookBack('gray', true)],
    ['props/macbook_gray_closed.png', drawMacbookClosed('gray')],
    ['props/desk_succulent.png', deskSucculent()],
    ['props/desk_cactus.png', deskCactus()],
    ['props/desk_duck.png', deskDuck()],
    ['props/desk_lucky_cat.png', deskLuckyCat()],
    ['props/desk_lamp_off.png', deskLamp(false)],
    ['props/desk_lamp_on.png', deskLamp(true)],
    ['props/desk_books.png', deskBooks()],
    ['props/ergo_chair_front.png', drawErgoChair('front', false)],
    ['props/ergo_chair_back.png', drawErgoChair('back', false)],
    ['props/ergo_chair_exec_front.png', drawErgoChair('front', true)],
    ['props/ergo_chair_exec_back.png', drawErgoChair('back', true)],
  ];
}

function writePng(rel, image) {
  const item = MANIFEST.find((entry) => entry.rel === rel);
  if (!item) throw new Error(`unlisted output ${rel}`);
  if (image.width !== item.width || image.height !== item.height) {
    throw new Error(`${rel} drew ${image.width}×${image.height}, expected ${item.width}×${item.height}`);
  }
  const dest = path.join(outRoot, rel);
  fs.mkdirSync(path.dirname(dest), {recursive: true});
  fs.writeFileSync(dest, encodePng(image.data, image.width, image.height));
}

function copySources() {
  for (const item of COPIED) {
    const from = path.join(publicAssets, item.rel);
    if (!fs.existsSync(from)) throw new Error(`missing scene asset: ${item.rel}`);
    const image = decodePng(from);
    if (image.width !== item.width || image.height !== item.height) {
      throw new Error(`${item.rel} is ${image.width}×${image.height}, expected ${item.width}×${item.height}`);
    }
    const dest = path.join(outRoot, item.rel);
    fs.mkdirSync(path.dirname(dest), {recursive: true});
    fs.copyFileSync(from, dest);
  }
}

function writeCharacters(wardrobe) {
  const paper = loadSheet('props/paper.png');
  const digests = new Set();
  const charactersDir = path.join(outRoot, 'characters');
  fs.mkdirSync(charactersDir, {recursive: true});
  for (const role of ROLES) {
    const variants = VARIANTS[role];
    if (variants.length !== 3) throw new Error(`${role} needs 3 variants`);
    const encoded = variants.map((spec) => {
      const sheet = bakeVariant(wardrobe, spec, paper);
      const digest = pixelDigest(sheet);
      if (digests.has(digest)) throw new Error(`${role} variant collides with another sheet`);
      digests.add(digest);
      if (opaqueCount(sheet) === 0) throw new Error(`${role} sheet has no opaque pixels`);
      return encodePng(sheet, SHEET_W, SHEET_H);
    });
    for (let i = 0; i < encoded.length; i++) {
      fs.writeFileSync(path.join(charactersDir, `${role}_${i}.png`), encoded[i]);
    }
    fs.writeFileSync(path.join(charactersDir, `${role}.png`), encoded[0]);
  }
}

function writeLicense() {
  const text = `# Office Asset Licenses

These PNGs are bundled so the Monitor UI and IDE Webview can render offline.

## Pixel Agents

- **Author**: Pablo De Lucca
- **License**: MIT License
- **Source**: https://github.com/pixel-agents-hq/pixel-agents
- **Scope**: Floors \`floor_0\`–\`floor_8\`, carpets \`carpet_0\`–\`carpet_2\`, walls \`wall_0\`, pets \`gitcat\` and \`claudio\`, \`props/paper.png\`, and furniture sprites under \`furniture/\`.

\`\`\`text
MIT License

Copyright (c) 2026 Pablo De Lucca

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
\`\`\`

## JIK-A-4 Metro City

- **Author**: JIK-A-4
- **Work**: Metro City free top-down character pack
- **License**: CC0 1.0 Universal
- **Source**: https://jik-a-4.itch.io/metrocity-free-topdown-character-pack
- **Scope**: Pixel Agents wardrobe art is based on this pack. CC0 waives copyright to the extent allowed by law.

The character sheets in \`characters/\` are composites of those wardrobe layers for the dispatcher roles \`scout\`, \`planner\`, \`builder\`, \`qa\`, \`chief\`, and \`reviewer\`. Each role has a primary sheet \`<role>_0.png\` (also copied to \`<role>.png\`) and two clone variants \`<role>_1.png\` and \`<role>_2.png\`.

## Original Procedural Props

These PNGs under \`props/\` are original pixel art drawn for this project (licensed under Apache-2.0, same as the repository): \`window_day\`, \`window_night\`, \`coffee_machine_1\`–\`coffee_machine_3\`, \`water_cooler\`, \`snack_bar\`, \`arcade_1\`, \`arcade_2\`, \`cat_tree\`, \`server_rack_1\`–\`server_rack_3\`, \`sticky_board\`, \`glass_partition\`, \`monitor_front_off\`, \`monitor_front_on_1\`–\`monitor_front_on_3\`, \`monitor_back\`, \`monitor_portrait_front_off\`, \`monitor_portrait_front_on_1\`–\`monitor_portrait_front_on_3\`, \`monitor_portrait_back\`, \`macbook_silver_front_off\`, \`macbook_silver_front_on_1\`–\`macbook_silver_front_on_2\`, \`macbook_silver_back\`, \`macbook_silver_back_lit\`, \`macbook_silver_closed\`, \`macbook_gray_front_off\`, \`macbook_gray_front_on_1\`–\`macbook_gray_front_on_2\`, \`macbook_gray_back\`, \`macbook_gray_back_lit\`, \`macbook_gray_closed\`, \`desk_succulent\`, \`desk_cactus\`, \`desk_duck\`, \`desk_lucky_cat\`, \`desk_lamp_off\`, \`desk_lamp_on\`, \`desk_books\`, \`ergo_chair_front\`, \`ergo_chair_back\`, \`ergo_chair_exec_front\`, \`ergo_chair_exec_back\`, \`armchair_back\`, \`cue_rack\`, \`pool_table_4x2\`, \`slim_coffee_table\`, \`tv_console_ps5\`, \`wall_tv_meeting\`, and \`wall_tv_ps5\`.
`;
  fs.writeFileSync(path.join(outRoot, 'ASSET-LICENSE.md'), text, 'utf8');
}

function opaqueCount(data) {
  let count = 0;
  for (let i = 3; i < data.length; i += 4) if (data[i] >= ALPHA_MIN) count++;
  return count;
}

function buffersEqual(a, b) {
  return a.length === b.length && a.equals(b);
}

function checkGlass(filePath) {
  const image = decodePng(filePath);
  let semi = 0;
  let solid = 0;
  for (let i = 3; i < image.data.length; i += 4) {
    const alpha = image.data[i];
    if (alpha >= 250) solid++;
    else if (alpha >= 80 && alpha <= 110) semi++;
  }
  if (semi === 0 || solid === 0) {
    return `${filePath} needs a solid metal frame and glass pixels with alpha about 95`;
  }
  return null;
}

function framesDiffer(relA, relB) {
  const a = fs.readFileSync(path.join(outRoot, relA));
  const b = fs.readFileSync(path.join(outRoot, relB));
  return !buffersEqual(a, b);
}

function verifyAll() {
  const problems = [];
  for (const item of MANIFEST) {
    const filePath = path.join(outRoot, item.rel);
    if (!fs.existsSync(filePath)) {
      problems.push(`missing ${item.rel}`);
      continue;
    }
    const buf = fs.readFileSync(filePath);
    if (!buf.subarray(0, 8).equals(PNG_SIG)) {
      problems.push(`${item.rel} is not a PNG`);
      continue;
    }
    let image;
    try {
      image = decodePng(filePath);
    } catch (error) {
      problems.push(`${item.rel} ${error.message}`);
      continue;
    }
    if (image.width !== item.width || image.height !== item.height) {
      problems.push(`${item.rel} is ${image.width}×${image.height}, expected ${item.width}×${item.height}`);
    }
    if (opaqueCount(image.data) === 0) problems.push(`${item.rel} has no opaque pixels`);
  }
  for (const role of ROLES) {
    const alias = path.join(outRoot, `characters/${role}.png`);
    const primary = path.join(outRoot, `characters/${role}_0.png`);
    if (fs.existsSync(alias) && fs.existsSync(primary) && !buffersEqual(fs.readFileSync(alias), fs.readFileSync(primary))) {
      problems.push(`characters/${role}.png is not a copy of characters/${role}_0.png`);
    }
  }
  const glassIssue = checkGlass(path.join(outRoot, 'props/glass_partition.png'));
  if (glassIssue && fs.existsSync(path.join(outRoot, 'props/glass_partition.png'))) problems.push(glassIssue);
  for (const [a, b] of [
    ['props/coffee_machine_1.png', 'props/coffee_machine_2.png'],
    ['props/coffee_machine_2.png', 'props/coffee_machine_3.png'],
    ['props/arcade_1.png', 'props/arcade_2.png'],
    ['props/server_rack_1.png', 'props/server_rack_2.png'],
    ['props/server_rack_2.png', 'props/server_rack_3.png'],
    ['props/monitor_front_on_1.png', 'props/monitor_front_on_2.png'],
    ['props/monitor_front_on_2.png', 'props/monitor_front_on_3.png'],
    ['props/monitor_front_on_1.png', 'props/monitor_front_on_3.png'],
    ['props/monitor_portrait_front_on_1.png', 'props/monitor_portrait_front_on_2.png'],
    ['props/monitor_portrait_front_on_2.png', 'props/monitor_portrait_front_on_3.png'],
    ['props/monitor_portrait_front_on_1.png', 'props/monitor_portrait_front_on_3.png'],
    ['props/monitor_portrait_front_off.png', 'props/monitor_portrait_front_on_1.png'],
    ['props/macbook_silver_front_on_1.png', 'props/macbook_silver_front_on_2.png'],
    ['props/macbook_gray_front_on_1.png', 'props/macbook_gray_front_on_2.png'],
    ['props/macbook_silver_back.png', 'props/macbook_silver_back_lit.png'],
    ['props/macbook_gray_back.png', 'props/macbook_gray_back_lit.png'],
    ['props/desk_lamp_off.png', 'props/desk_lamp_on.png'],
  ]) {
    if (fs.existsSync(path.join(outRoot, a)) && fs.existsSync(path.join(outRoot, b)) && !framesDiffer(a, b)) {
      problems.push(`${a} and ${b} are identical`);
    }
  }
  return problems;
}

function countLine(prefix) {
  const groups = ['character', 'floor', 'carpet', 'pet', 'furniture', 'prop'];
  const counts = groups.map((group) => `${MANIFEST.filter((item) => item.group === group).length} ${group === 'furniture' ? 'furniture sprites' : group === 'character' ? 'character variants' : group + 's'}`);
  return `${prefix} ${counts.join(', ')}`;
}

function generate() {
  if (!publicAssets || !artRoot || !fs.existsSync(publicAssets) || !fs.existsSync(artRoot)) {
    throw new Error('Missing pixel source: set PIXEL_AGENTS_SRC=/path/to/pixel-agents (or run with --verify)');
  }
  copySources();
  const wardrobe = JSON.parse(fs.readFileSync(path.join(artRoot, 'wardrobe.json'), 'utf8'));
  writeCharacters(wardrobe);
  for (const [rel, image] of proceduralProps()) writePng(rel, image);
  writeLicense();
  const problems = verifyAll();
  if (problems.length) {
    throw new Error(problems.join('\n'));
  }
}

function generatePropsOnly() {
  for (const [rel, image] of proceduralProps()) writePng(rel, image);
  writeLicense();
  const problems = verifyAll();
  if (problems.length) {
    throw new Error(problems.join('\n'));
  }
}

function main() {
  const verifyOnly = process.argv.includes('--verify');
  const propsOnly = process.argv.includes('--props-only');
  if (verifyOnly) {
    const problems = verifyAll();
    if (problems.length) {
      for (const problem of problems) console.error(problem);
      console.error(countLine('verify failed'));
      process.exitCode = 1;
      return;
    }
    console.log(countLine('verified'));
    return;
  }
  if (propsOnly) {
    generatePropsOnly();
    console.log(countLine('generated props'));
    return;
  }
  generate();
  console.log(countLine('generated'));
}

main();
