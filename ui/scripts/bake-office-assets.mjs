/**
 * Copy a slim set of Pixel Agents scene PNGs and pre-bake six dispatcher
 * character sheets into ui/src/office/assets/. Pure Node (fs/path/zlib).
 *
 * Sheet layout matches Pixel Agents characterSheet: 128×96, 3 rows
 * (down, up, right) × 8 frames (walk×3, type×2, read×2, seated) of 16×32.
 * Layers stack in slots.ts LAYERS order. Reading frames keep props/paper;
 * reviewer also gets props/reading-glasses.
 *
 * Set PIXEL_AGENTS_SRC=/path/to/pixel-agents when regenerating from upstream.
 */
import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import {fileURLToPath} from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, '../..');
const pixelAgentsSrc = process.env.PIXEL_AGENTS_SRC
  ? path.resolve(process.env.PIXEL_AGENTS_SRC)
  : '';
const publicAssets = pixelAgentsSrc ? path.join(pixelAgentsSrc, 'webview-ui/public/assets') : '';
const artRoot = pixelAgentsSrc ? path.join(pixelAgentsSrc, 'webview-ui/src/characters/art') : '';
const outRoot = path.join(repoRoot, 'ui/src/office/assets');
const SHEET_W = 128;
const SHEET_H = 96;
const ALPHA_MIN = 2;
const MAX_BYTES = 200 * 1024;

const SCENE = [
  'floors/floor_0.png',
  'floors/floor_2.png',
  'walls/wall_0.png',
  'carpets/carpet_0.png',
  'furniture/DESK/DESK_FRONT.png',
  'furniture/CUSHIONED_CHAIR/CUSHIONED_CHAIR_FRONT.png',
  'furniture/CUSHIONED_CHAIR/CUSHIONED_CHAIR_BACK.png',
  'furniture/CUSHIONED_CHAIR/CUSHIONED_CHAIR_SIDE.png',
  'furniture/WOODEN_CHAIR/WOODEN_CHAIR_FRONT.png',
  'furniture/WOODEN_CHAIR/WOODEN_CHAIR_BACK.png',
  'furniture/WOODEN_CHAIR/WOODEN_CHAIR_SIDE.png',
  'furniture/CUSHIONED_BENCH/CUSHIONED_BENCH.png',
  'furniture/PC/PC_FRONT_OFF.png',
  'furniture/PC/PC_FRONT_ON_1.png',
  'furniture/PC/PC_FRONT_ON_2.png',
  'furniture/PC/PC_FRONT_ON_3.png',
  'furniture/PC/PC_BACK.png',
  'furniture/PC/PC_SIDE.png',
  'furniture/WHITEBOARD/WHITEBOARD.png',
  'furniture/BOOKSHELF/BOOKSHELF.png',
  'furniture/DOUBLE_BOOKSHELF/DOUBLE_BOOKSHELF.png',
  'furniture/SOFA/SOFA_FRONT.png',
  'furniture/SOFA/SOFA_BACK.png',
  'furniture/SOFA/SOFA_SIDE.png',
  'furniture/COFFEE/COFFEE.png',
  'furniture/COFFEE_TABLE/COFFEE_TABLE.png',
  'furniture/CLOCK/CLOCK.png',
  'furniture/PLANT/PLANT.png',
  'furniture/LARGE_PLANT/LARGE_PLANT.png',
  'furniture/CACTUS/CACTUS.png',
  'furniture/BIN/BIN.png',
  'pets/gitcat/pet.png',
];

/** Draw order matches webview-ui/src/characters/slots.ts LAYERS. */
const ROLES = [
  {
    file: 'scout.png',
    body: 'flat',
    eyes: 'plain',
    skin: {palette: 'Pale'},
    iris: {colorize: {h: 205, s: 55}},
    hair: 'short',
    hairLook: {colorize: {h: 28, s: 48}},
    top: 'tshirt',
    topLook: {colorize: {h: 168, s: 52}},
    pants: 'jeans',
    pantsLook: {colorize: {h: 210, s: 42}},
    shoes: 'sneakers',
    shoesLook: {palette: 'White'},
    shades: 'glasses',
  },
  {
    file: 'planner.png',
    body: 'bust',
    eyes: 'lashes',
    skin: {palette: 'Tan'},
    iris: {colorize: {h: 25, s: 45}},
    hair: 'bob',
    hairLook: {colorize: {h: 32, s: 28}},
    full: 'suit_and_tie',
    fullLook: {colorize: {h: 222, s: 28}},
    tie: true,
    tieLook: {colorize: {h: 2, s: 72}},
    lanyard: 'lanyard',
    shoes: 'boots',
    shoesLook: {palette: 'Black'},
  },
  {
    file: 'builder.png',
    body: 'flat',
    eyes: 'plain',
    skin: {palette: 'Tan'},
    iris: {colorize: {h: 120, s: 40}},
    hair: 'spiky',
    hairLook: {colorize: {h: 18, s: 55}},
    top: 'tank_top',
    topLook: {colorize: {h: 12, s: 62}},
    jacket: 'bomber',
    jacketLook: {colorize: {h: 88, s: 38}},
    pants: 'shorts',
    pantsLook: {colorize: {h: 200, s: 18}},
    shoes: 'boots',
    shoesLook: {palette: 'Black'},
    hat: 'plain_cap',
    hatLook: {colorize: {h: 355, s: 58}},
  },
  {
    file: 'qa.png',
    body: 'bust',
    eyes: 'lashes',
    skin: {palette: 'Pale'},
    iris: {colorize: {h: 265, s: 35}},
    hair: 'high_ponytail',
    hairLook: {colorize: {h: 42, s: 62}},
    top: 'long_sleeved_shirt',
    topLook: {colorize: {h: 312, s: 48}},
    pants: 'fitted_shorts',
    pantsLook: {colorize: {h: 250, s: 22}},
    shoes: 'sneakers',
    shoesLook: {palette: 'White'},
    shades: 'shades',
  },
  {
    file: 'chief.png',
    body: 'flat',
    eyes: 'plain',
    skin: {palette: 'Dark'},
    iris: {colorize: {h: 18, s: 50}},
    hair: 'slicked_back',
    hairLook: {colorize: {h: 0, s: 0}},
    beard: 'goatee',
    beardLook: {colorize: {h: 0, s: 0}},
    top: 'long_sleeved_shirt',
    topLook: {colorize: {h: 210, s: 8}},
    jacket: 'blazer',
    jacketLook: {colorize: {h: 40, s: 46}},
    pants: 'jeans',
    pantsLook: {colorize: {h: 220, s: 16}},
    shoes: 'boots',
    shoesLook: {palette: 'Black'},
    watch: 'watch',
    hat: 'badge_cap',
    hatLook: {colorize: {h: 48, s: 55}},
  },
  {
    file: 'reviewer.png',
    body: 'flat',
    eyes: 'plain',
    skin: {palette: 'Pale'},
    iris: {colorize: {h: 200, s: 30}},
    hair: 'parted',
    hairLook: {colorize: {h: 0, s: 0}},
    full: 'business_suit',
    fullLook: {colorize: {h: 230, s: 12}},
    shoes: 'boots',
    shoesLook: {palette: 'Black'},
    readingGlasses: true,
  },
];

function hasBakedPng(dir) {
  if (!fs.existsSync(dir)) return false;
  const stack = [dir];
  while (stack.length) {
    const current = stack.pop();
    for (const entry of fs.readdirSync(current, {withFileTypes: true})) {
      const full = path.join(current, entry.name);
      if (entry.isDirectory()) stack.push(full);
      else if (entry.name.endsWith('.png')) return true;
    }
  }
  return false;
}

function walkBytes(dir) {
  let total = 0;
  const stack = [dir];
  while (stack.length) {
    const current = stack.pop();
    for (const entry of fs.readdirSync(current, {withFileTypes: true})) {
      const full = path.join(current, entry.name);
      if (entry.isDirectory()) stack.push(full);
      else total += fs.statSync(full).size;
    }
  }
  return total;
}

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
  const sig = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);
  if (!buf.subarray(0, 8).equals(sig)) throw new Error(`not a PNG: ${filePath}`);
  let width = 0;
  let height = 0;
  let bitDepth = 0;
  let colorType = 0;
  let interlace = 0;
  const idat = [];
  let palette = null;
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
      palette = data;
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
  if (inflated.length < expected) {
    throw new Error(`truncated PNG scanlines: ${filePath}`);
  }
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
        if (trns && trns.length >= 6 && r === trns.readUInt16BE(0) && g === trns.readUInt16BE(2) && b === trns.readUInt16BE(4)) {
          a = 0;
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
        if (!palette || index * 3 + 2 >= palette.length) {
          throw new Error(`palette index out of range: ${filePath}`);
        }
        r = palette[index * 3];
        g = palette[index * 3 + 1];
        b = palette[index * 3 + 2];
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
  const signature = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);
  return Buffer.concat([
    signature,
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

function applyLook(src, look, swaps) {
  if (!look) return src;
  const swap = look.palette ? swaps : null;
  if (look.palette && !swap) throw new Error(`missing palette ${look.palette}`);
  const out = new Uint8ClampedArray(src);
  for (let i = 0; i < out.length; i += 4) {
    if (out[i + 3] < ALPHA_MIN) {
      out[i] = out[i + 1] = out[i + 2] = out[i + 3] = 0;
      continue;
    }
    let r = out[i];
    let g = out[i + 1];
    let b = out[i + 2];
    if (swap) {
      const to = swap[rgbHex(r, g, b)];
      if (to) [r, g, b] = hexToRgb(to);
    }
    if (look.colorize) {
      [r, g, b] = hslToRgb(look.colorize.h / 360, look.colorize.s / 100, luminance(r, g, b));
    }
    out[i] = r;
    out[i + 1] = g;
    out[i + 2] = b;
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
      dst[i + c] = outA === 0 ? 0 : (src[i + c] * srcA + dst[i + c] * dstA * (1 - srcA)) / outA;
    }
    dst[i + 3] = Math.round(outA * 255);
  }
}

function loadSheet(rel) {
  const filePath = path.join(artRoot, rel);
  if (!fs.existsSync(filePath)) throw new Error(`missing character art: ${rel}`);
  const image = decodePng(filePath);
  if (image.width !== SHEET_W || image.height !== SHEET_H) {
    throw new Error(`${rel} is ${image.width}×${image.height}, expected ${SHEET_W}×${SHEET_H}`);
  }
  return image.data;
}

function paletteSwaps(wardrobe, piece, id, name) {
  if (!name) return null;
  const part = wardrobe.parts?.[piece]?.find((item) => item.id === id);
  const swaps = part?.swaps?.[name];
  if (!swaps) throw new Error(`no ${name} palette for ${piece}/${id}`);
  return swaps;
}

function roleLayers(role) {
  const layers = [
    [`body/${role.body}.png`, 'body', role.body, role.skin],
    [`eyes/${role.eyes}/whites.png`, null, null, null],
    [`eyes/${role.eyes}/iris.both.png`, null, null, role.iris],
  ];
  const lashes = `eyes/${role.eyes}/lashes.png`;
  if (fs.existsSync(path.join(artRoot, lashes))) layers.push([lashes, null, null, null]);
  if (role.pants) layers.push([`pants/${role.pants}.png`, 'pants', role.pants, role.pantsLook]);
  if (role.top) layers.push([`top/${role.top}.png`, 'top', role.top, role.topLook]);
  if (role.full) {
    layers.push([`full/${role.full}.png`, 'full', role.full, role.fullLook]);
    if (role.tie) layers.push([`tie/${role.full}.png`, 'tie', role.full, role.tieLook]);
  }
  if (role.jacket) layers.push([`jacket/${role.jacket}.png`, 'jacket', role.jacket, role.jacketLook]);
  if (role.lanyard) layers.push([`lanyard/${role.lanyard}.png`, null, null, null]);
  if (role.watch) layers.push([`watch/${role.watch}.png`, null, null, null]);
  if (role.shoes) layers.push([`shoes/${role.shoes}.png`, 'shoes', role.shoes, role.shoesLook]);
  if (role.hair) layers.push([`hair/${role.hair}.png`, 'hair', role.hair, role.hairLook]);
  if (role.beard) layers.push([`beard/${role.beard}.png`, 'beard', role.beard, role.beardLook]);
  if (role.shades) layers.push([`shades/${role.shades}.png`, null, null, null]);
  if (role.hat) layers.push([`hat/${role.hat}.png`, 'hat', role.hat, role.hatLook]);
  return layers;
}

function bakeRole(wardrobe, role) {
  const sheet = new Uint8ClampedArray(SHEET_W * SHEET_H * 4);
  for (const [rel, piece, id, look] of roleLayers(role)) {
    const swaps = look?.palette ? paletteSwaps(wardrobe, piece, id, look.palette) : null;
    over(sheet, applyLook(loadSheet(rel), look, swaps));
  }
  over(sheet, loadSheet('props/paper.png'));
  if (role.readingGlasses) over(sheet, loadSheet('props/reading-glasses.png'));
  return encodePng(sheet, SHEET_W, SHEET_H);
}

function copyScene() {
  for (const rel of SCENE) {
    const from = path.join(publicAssets, rel);
    if (!fs.existsSync(from)) throw new Error(`missing scene asset: ${rel}`);
    const dest = path.join(outRoot, rel);
    fs.mkdirSync(path.dirname(dest), {recursive: true});
    fs.copyFileSync(from, dest);
  }
  const paperFrom = path.join(artRoot, 'props/paper.png');
  if (!fs.existsSync(paperFrom)) throw new Error('missing character art: props/paper.png');
  const paperDest = path.join(outRoot, 'props/paper.png');
  fs.mkdirSync(path.dirname(paperDest), {recursive: true});
  fs.copyFileSync(paperFrom, paperDest);
}

function writeLicense() {
  const text = `# Office Asset Licenses

These PNGs are bundled so the Monitor UI and IDE Webview can render offline.

## Pixel Agents

- **Author**: Pablo De Lucca
- **License**: MIT License
- **Source**: https://github.com/pixel-agents-hq/pixel-agents
- **Scope**: Floors, carpets, walls, pets, \`props/paper.png\`, and furniture sprites under \`furniture/\`.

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

The character sheets in \`characters/\` are composites of those wardrobe layers for the dispatcher roles scout, planner, builder, qa, chief, and reviewer.
`;
  fs.writeFileSync(path.join(outRoot, 'ASSET-LICENSE.md'), text, 'utf8');
}

function main() {
  const sourceReady = Boolean(publicAssets && artRoot) && fs.existsSync(publicAssets) && fs.existsSync(artRoot);
  if (!sourceReady) {
    if (hasBakedPng(outRoot)) {
      console.log('PIXEL_AGENTS_SRC not set or missing; existing baked assets left in place.');
      return;
    }
    console.error(`Set PIXEL_AGENTS_SRC=/path/to/pixel-agents to regenerate assets into ${outRoot}`);
    process.exitCode = 1;
    return;
  }

  fs.rmSync(outRoot, {recursive: true, force: true});
  fs.mkdirSync(outRoot, {recursive: true});
  copyScene();

  const wardrobe = JSON.parse(fs.readFileSync(path.join(artRoot, 'wardrobe.json'), 'utf8'));
  const charactersDir = path.join(outRoot, 'characters');
  fs.mkdirSync(charactersDir, {recursive: true});
  for (const role of ROLES) {
    fs.writeFileSync(path.join(charactersDir, role.file), bakeRole(wardrobe, role));
  }
  writeLicense();

  const bytes = walkBytes(outRoot);
  console.log(`Baked office assets: ${bytes} bytes (${(bytes / 1024).toFixed(1)} KB)`);
  if (bytes >= MAX_BYTES) {
    console.error(`Asset directory is ${bytes} bytes, expected < ${MAX_BYTES}`);
    process.exitCode = 1;
  }
}

main();
