# Third-Party Notices

This repository is licensed under the Apache License, Version 2.0 (see `LICENSE`).
The following third-party components and assets are bundled or referenced during local builds and release packaging.

---

## 1. Bundled Pixel Office Assets (`ui/src/office/assets/`)

### Pixel Agents

- **Source**: https://github.com/pixel-agents-hq/pixel-agents
- **License**: MIT License
- **Scope**: Selected floor tiles (`floors/`), wall tiles (`walls/`), carpets (`carpets/`), furniture sprites (`furniture/`), pet sprites (`pets/`), and `props/paper.png` under `ui/src/office/assets/`.

```text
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
```

### JIK-A-4 Metro City Character Pack

- **Author**: JIK-A-4
- **Work**: Metro City free top-down character pack
- **Source**: https://jik-a-4.itch.io/metrocity-free-topdown-character-pack
- **License**: CC0 1.0 Universal (Public Domain Dedication)
- **Scope**: Character sprite sheets under `ui/src/office/assets/characters/` are composites based on wardrobe layers derived from this pack.

---

## 2. Build-Time & Bundled Frontend / Extension Dependencies

Pre-built frontend and extension bundles (`castrun/ui/monitor.html`, `castrun/ui/mermaid.js`, `castrun/ui/katex.js`, `ide-extension/media/monitor.js`, `ide-extension/media/mermaid.js`, `ide-extension/media/katex.js`, `ide-extension/dist/extension.js`) are **not** committed to this source repository and are generated locally when running `pnpm --dir ui run build` or `pnpm --dir ide-extension run build` (and packaged into release artifacts and `.vsix`).

> **Note on `elkjs` exclusion**: Although `mermaid` declares `elkjs` (`EPL-2.0 OR GPL-3.0-or-later`) as a transitive dependency in `ui/pnpm-lock.yaml`, `ui/build.mjs` redirects Mermaid's internal `./elk-*.mjs` layout chunk to `./dagre-*.mjs`, blocks any `elkjs` import, and verifies via esbuild metafile and output scan that zero bytes of `elkjs` or `EPL-2.0` are included in `mermaid.js` or any redistributed release artifact. Diagrams requesting `layout: elk` fall back seamlessly to `dagre`.

### Direct & Bundled Runtime Dependencies

| Package | License | Notes |
| :--- | :--- | :--- |
| `@modelcontextprotocol/ext-apps` | MIT | MCP Apps UI SDK |
| `@modelcontextprotocol/sdk` | MIT | Model Context Protocol TypeScript SDK (transitive via `ext-apps`) |
| `i18next` | MIT | Internationalization runtime (`ui` & `ide-extension`) |
| `marked` | MIT | Markdown parser |
| `katex` | MIT | Math typesetting (`katex.js`) |
| `mermaid` | MIT | Diagram rendering (`mermaid.js`, without `elkjs`) |
| `dompurify` | `MPL-2.0 OR Apache-2.0` | HTML/SVG sanitization (redistributed under the Apache-2.0 option) |
| `highlight.js` | BSD-3-Clause | Syntax highlighting |
| `zod` | MIT | Schema validation |
| `zod-to-json-schema` | ISC | JSON Schema conversion (transitive via `@modelcontextprotocol/sdk`) |
| `@braintree/sanitize-url` | MIT | URL sanitization (transitive via `mermaid`) |
| `@iconify/utils` | MIT | Icon SVG utilities (transitive via `mermaid`) |
| `@mermaid-js/parser` | MIT | Mermaid diagram parsers (transitive via `mermaid`) |
| `@upsetjs/venn.js` | MIT | Venn diagram layout (transitive via `mermaid`) |
| `chevrotain` & `@chevrotain/*` | Apache-2.0 | Parser toolkit (`cst-dts-gen`, `gast`, `regexp-to-ast`, `utils`; transitive via `mermaid`) |
| `cytoscape`, `cytoscape-cose-bilkent`, `cytoscape-fcose`, `cose-base`, `layout-base` | MIT | Graph layout engines (transitive via `mermaid`) |
| `d3` & `d3-*` (`d3-array`, `d3-axis`, `d3-brush`, `d3-chord`, `d3-color`, `d3-contour`, `d3-delaunay`, `d3-dispatch`, `d3-drag`, `d3-dsv`, `d3-fetch`, `d3-force`, `d3-format`, `d3-geo`, `d3-hierarchy`, `d3-interpolate`, `d3-path`, `d3-polygon`, `d3-quadtree`, `d3-random`, `d3-scale`, `d3-scale-chromatic`, `d3-selection`, `d3-shape`, `d3-time`, `d3-time-format`, `d3-timer`, `d3-transition`, `d3-zoom`), `internmap` | ISC | Data visualization utilities (transitive via `mermaid`) |
| `d3-ease`, `d3-sankey`, legacy `d3-array`/`d3-path`/`d3-shape` | BSD-3-Clause | D3 easing & Sankey layout (transitive via `mermaid`) |
| `dagre-d3-es` | MIT | Dagre graph layout (transitive via `mermaid`) |
| `dayjs` | MIT | Date/time formatting (transitive via `mermaid`) |
| `es-toolkit` | MIT | Utility functions (transitive via `mermaid`; includes Lodash-derived NOTICE below) |
| `khroma` | MIT | CSS color utilities (`package.json` omits `license` field; repository `license` file is MIT, Copyright (c) Fabio Spampinato) |
| `lodash-es` | MIT | Utility functions (transitive via `mermaid`) |
| `roughjs` | MIT | Sketchy SVG rendering (transitive via `mermaid`) |
| `stylis` | MIT | CSS preprocessor (transitive via `mermaid`) |
| `ts-dedent` | MIT | String dedent utility (transitive via `mermaid`) |

### Optional Python Runtime Extras (Not Bundled in Source Tree)

| Package | License | Notes |
| :--- | :--- | :--- |
| `mcp` *(optional Python extra)* | MIT | Model Context Protocol Python SDK |
| `starlette` / `uvicorn` *(optional Python extra)* | BSD-3-Clause | Local loopback Admin HTTP/SSE console |

### Preserved Upstream Notices

Because minified frontend bundles strip inline license comments, the following copyright and license notices apply to redistributed pre-built UI/VSIX artifacts:

- **i18next**: Copyright (c) 2025 i18next (MIT License)
- **marked**: Copyright (c) 2018+, MarkedJS; Copyright (c) 2011-2018, Christopher Jeffrey (MIT License)
- **KaTeX**: Copyright (c) 2013-2020 Khan Academy and other contributors (MIT License)
- **Mermaid**: Copyright (c) 2014-2026 Knut Sveidqvist and contributors (MIT License)
- **highlight.js**: Copyright (c) 2006, Ivan Sagalaev (BSD-3-Clause License)
- **DOMPurify**: Copyright (c) 2025 Mario Heiderich (Apache-2.0 / MPL-2.0 Dual License)
- **Zod**: Copyright (c) 2020 Colin McDonnell (MIT License)
- **D3 & d3-sankey**: Copyright (c) 2010-2025 Mike Bostock (ISC / BSD-3-Clause License)
- **es-toolkit** (derived in part from Lodash): Copyright (c) Viva Republica, Inc.; Lodash Copyright OpenJS Foundation and other contributors, based on Underscore.js Copyright Jeremy Ashkenas, DocumentCloud and Investigative Reporters & Editors (MIT License)
- **khroma**: Copyright (c) Fabio Spampinato (MIT License)
- **Chevrotain**: Copyright (c) SAP SE / Chevrotain contributors (Apache-2.0 License)

All MIT, ISC, BSD-3-Clause, and Apache-2.0 packages are provided "AS IS", without warranty of any kind, express or implied, including but not limited to the warranties of merchantability, fitness for a particular purpose, and noninfringement.
