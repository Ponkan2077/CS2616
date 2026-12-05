// Colours: disease colours come from the data (the colour set for each disease
// in the admin), shown on this map in a lighter shade (see lighten()). Everything
// else (marker outlines, farm boundary, intervention status, tile grid) is read
// from the CSS variables through window.RG (theme.js) and re-read on
// "themechange", when the markers, boundary and heat layer are rebuilt.
//
// How the map is organised
//   * The farm is split into REGIONS (a few dozen trees each). In the Markers
//     and Interventions views every region is one circle on the map; clicking
//     it zooms in to that region and shows its individual trees where they
//     really are. "All regions" (or the reset button) zooms back out.
//   * The Heatmap view is a grid of square TILES (about 3 m, see
//     farmmap/tiles.py), one tile for each tree. A tile is coloured by the
//     tree's disease, all diseases on one map. A tree with more than one
//     disease gets a tile split in two colours with an outline. Tiles near a
//     diseased tree (within the distance slider) get a lighter tint.
//   * Clicking any tree dot or tile opens a small snapshot of that tree with a
//     button to its full page.

// Shared canvas renderer for every circle marker on this map — draws all
// visible markers into one <canvas> instead of one DOM element per tree.
// `tolerance` widens the tap/click area around each dot (they are only a few
// pixels wide), more on touch screens where a fingertip is far bigger than a cursor.
const FARM_MAP_CANVAS = L.canvas({ padding: 0.5, tolerance: L.Browser.mobile ? 14 : 6 });

// Escapes text before it goes into popup HTML (owner/inspector names come
// from the database and shouldn't be trusted as markup).
function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, ch => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]
  ));
}

// ------------------------------------------------------------
// Colours on the map
// ------------------------------------------------------------
// Disease colours are pulled toward white by this much on the map, so dots,
// tiles and rings are easy on the eyes over streets and satellite photos.
const MAP_LIGHTEN = 0.3;
// The heatmap fills whole cells, so it uses a much bolder shade than the dots (easier to see in both themes).
const HEAT_LIGHTEN = 0.05;
const HEX_RE = /^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/;

function hexToRgb(hex) {
  let h = String(hex || '').trim();
  if (!HEX_RE.test(h)) return null;
  h = h.slice(1);
  if (h.length === 3) h = h.split('').map(ch => ch + ch).join('');
  return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
}

// [r, g, b] of a #hex colour in its lighter map shade, or null if it isn't a hex colour.
function lightRgb(hex, amount = MAP_LIGHTEN) {
  const rgb = hexToRgb(hex);
  return rgb ? rgb.map(v => Math.round(v + (255 - v) * amount)) : null;
}

// The same as a CSS colour string; anything that isn't a plain hex colour is returned unchanged.
function lighten(hex, amount = MAP_LIGHTEN) {
  const rgb = lightRgb(hex, amount);
  return rgb ? `rgb(${rgb.join(', ')})` : hex;
}

// ------------------------------------------------------------
// Which diseases a tree has
// ------------------------------------------------------------
// The server sends `diseases` (every disease on the tree: trunk and roots) and
// `disease_colors` (one colour each). A tree with two of them is "multi". The
// fallbacks keep an older payload (only `disease`/`is_healthy`) working.
const MULTI_FILTER = '__multi__';   // value of the "Multiple diseases" filter option

const diseaseList = t => (Array.isArray(t.diseases) ? t.diseases : (t.is_healthy ? [] : [t.disease]));
const isDiseased = t => diseaseList(t).length > 0;
const diseaseColorList = t => (
  Array.isArray(t.disease_colors) && t.disease_colors.length ? t.disease_colors : (t.is_healthy ? [] : [t.color])
);
// The colour a tree's dot is filled with: its first disease, or the healthy colour.
const treeColor = t => diseaseColorList(t)[0] || t.color;

// Does a tree pass the disease filter? A disease name matches any tree that has it
// (trunk or roots); a healthy class matches trees of that class with no disease at all.
function matchesDiseaseFilter(t, d) {
  if (!d) return true;
  if (d === MULTI_FILTER) return !!t.is_multi;
  if (diseaseList(t).includes(d)) return true;
  return !isDiseased(t) && t.disease === d;
}

// ------------------------------------------------------------
// The tile grid
// ------------------------------------------------------------
// Same maths as farmmap/tiles.py (tile_bounds / snap): the server decides which
// (row, col) tile each tree has; the page only turns a tile back into corners
// and a click position into a tile.
const EARTH_RADIUS_M = 6371008.8;
const RAD = Math.PI / 180;

function tileOf(lat, lng, grid) {
  const x = lng * RAD * EARTH_RADIUS_M * Math.cos(grid.ref_lat * RAD);
  const y = lat * RAD * EARTH_RADIUS_M;
  return [Math.floor(y / grid.size_m), Math.floor(x / grid.size_m)];
}

function tileCorners(r, c, grid) {
  const k = Math.cos(grid.ref_lat * RAD);
  const s = grid.size_m;
  return {
    south: (r * s / EARTH_RADIUS_M) / RAD,
    north: ((r + 1) * s / EARTH_RADIUS_M) / RAD,
    west: (c * s / (EARTH_RADIUS_M * k)) / RAD,
    east: ((c + 1) * s / (EARTH_RADIUS_M * k)) / RAD,
  };
}

// One number per (row, col), for Map/Set lookups. Rows and columns stay far below 1e7.
const tileKey = (r, c) => (r + 1e7) * 2e7 + (c + 1e7);

// The heat field. Every diseased tile spreads heat to the tiles around it: full strength
// on its own tile, fading to nothing `distM` metres away (centre to centre). A tile's heat
// is the sum from all the diseased trees near it, so the middle of a cluster is deeper than
// its edge. A tile takes the colour of the disease that adds the most heat to it.
//   - Each diseased tile gets `.v`: its heat from 0 to 1, relative to the hottest tile.
//   - Returns [{ r, c, rgb, a }]: the surrounding tiles that are not diseased themselves
//     (a = heat from 0 to 1). It is [] when `showNear` is false.
// A distance under one tile spreads nothing, so every diseased tile is at full heat.
function heatField(tiles, grid, distM, showNear) {
  const size = grid.size_m;
  const reach = Math.max(0, Math.floor(distM / size));
  const fade = distM + size;
  const sick = tiles.filter(t => t.on);
  const sickByKey = new Map(sick.map(t => [tileKey(t.r, t.c), t]));
  const cells = new Map();
  for (const t of sick) {
    const cols = t.colors.slice(0, 2);
    for (let dr = -reach; dr <= reach; dr++) {
      for (let dc = -reach; dc <= reach; dc++) {
        const d = Math.hypot(dr, dc) * size;
        if (d > distM && (dr || dc)) continue;
        const w = Math.max(0, 1 - d / fade);
        const key = tileKey(t.r + dr, t.c + dc);
        let cell = cells.get(key);
        if (!cell) { cell = { r: t.r + dr, c: t.c + dc, heat: 0, by: new Map() }; cells.set(key, cell); }
        cell.heat += w;
        for (const rgb of cols) {
          const id = rgb.join(',');
          const e = cell.by.get(id) || { rgb, w: 0 };
          e.w += w / cols.length;
          cell.by.set(id, e);
        }
      }
    }
  }
  let hottest = 0;
  cells.forEach(cell => { hottest = Math.max(hottest, cell.heat); });
  const near = [];
  cells.forEach((cell, key) => {
    const v = hottest ? cell.heat / hottest : 0;
    const own = sickByKey.get(key);
    if (own) { own.v = v; return; }
    if (!showNear) return;
    let best = null, most = -1;
    cell.by.forEach(e => { if (e.w > most) { most = e.w; best = e.rgb; } });
    near.push({ r: cell.r, c: cell.c, rgb: best, a: v });
  });
  return near;
}

// ------------------------------------------------------------
// TileHeatLayer
// ------------------------------------------------------------
// Paints the tiles on one canvas that follows the map, as a matrix: square cells that
// touch, a hairline grid over them, and a depth of colour that follows the heat field.
// Each tile is { r, c, tree, on, multi, v, colors: [[r, g, b], ...] }:
//   on     the tree is diseased (and passes the disease filter): a strong tile in its
//          disease colour, deeper where more diseased trees are near (v, 0 to 1)
//   multi  more than one disease: split on the diagonal in two colours
//   other  a healthy tree (or one filtered out): a quiet neutral tile
// plus the "near" tiles from heatField(): the cells around diseased trees, tinted from
// pale to deep with their heat. Every tile is placed from its (row, col) with one linear
// mapping, so thousands of tiles stay cheap.
const TileHeatLayer = L.Layer.extend({
  options: { pane: 'heatPane', padding: 0.15 },

  initialize(grid, options) {
    this._grid = grid;
    this._tiles = [];
    this._byKey = new Map();
    this._near = [];
    this._neutral = [128, 128, 128];
    this._dark = true;
    L.setOptions(this, options);
  },

  setTiles(tiles) {
    this._tiles = tiles;
    this._byKey = new Map(tiles.map(t => [tileKey(t.r, t.c), t]));
    this._draw();
  },

  setNear(near) {
    this._near = near;
    this._draw();
  },

  // neutral: colour of healthy tiles ([r, g, b]); dark: the basemap under the tiles is a dark one.
  setPalette(neutral, dark) {
    this._neutral = neutral;
    this._dark = !!dark;
    this._draw();
  },

  // The tile under a map position, or undefined.
  tileAt(latlng) {
    const [r, c] = tileOf(latlng.lat, latlng.lng, this._grid);
    return this._byKey.get(tileKey(r, c));
  },

  onAdd(map) {
    this._map = map;
    this._canvas = L.DomUtil.create('canvas', 'rg-heat-canvas leaflet-zoom-animated');
    map.getPane(this.options.pane).appendChild(this._canvas);
    map.on('moveend resize', this._update, this);
    if (map.options.zoomAnimation && L.Browser.any3d) map.on('zoomanim', this._onZoomAnim, this);
    this._update();
  },

  onRemove(map) {
    L.DomUtil.remove(this._canvas);
    map.off('moveend resize', this._update, this);
    map.off('zoomanim', this._onZoomAnim, this);
  },

  // Sizes and positions the canvas to cover the view plus some padding (so a
  // small drag doesn't reveal blank edges), then redraws. Same approach as
  // Leaflet's own canvas renderer.
  _update() {
    const map = this._map;
    const pad = this.options.padding;
    const size = map.getSize();
    const min = map.containerPointToLayerPoint(size.multiplyBy(-pad)).round();
    const full = size.multiplyBy(1 + pad * 2).round();
    this._min = min;
    this._center = map.getCenter();
    this._zoom = map.getZoom();
    this._dpr = Math.min(window.devicePixelRatio || 1, 2);

    this._canvas.width = Math.round(full.x * this._dpr);
    this._canvas.height = Math.round(full.y * this._dpr);
    this._canvas.style.width = full.x + 'px';
    this._canvas.style.height = full.y + 'px';
    this._size = full;
    L.DomUtil.setPosition(this._canvas, min);
    this._draw();
  },

  // Keeps the canvas glued to the map during an animated zoom by scaling it
  // with the tiles; the real redraw happens on moveend.
  _onZoomAnim(e) {
    const map = this._map;
    const scale = map.getZoomScale(e.zoom, this._zoom);
    const viewHalf = map.getSize().multiplyBy(0.5 + this.options.padding);
    const currentCenterPoint = map.project(this._center, e.zoom);
    const topLeftOffset = viewHalf.multiplyBy(-scale).add(currentCenterPoint)
      .subtract(map._getNewPixelOrigin(e.center, e.zoom));
    L.DomUtil.setTransform(this._canvas, topLeftOffset, scale);
  },

  _draw() {
    if (!this._map || !this._canvas || !this._min) return;
    const map = this._map, g = this._grid;
    const ctx = this._canvas.getContext('2d');
    const w = this._size.x, h = this._size.y;
    ctx.setTransform(this._dpr, 0, 0, this._dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    // One linear mapping from (row, col) to canvas pixels, anchored on the tile
    // in the middle of the view. Over a farm the error is a small fraction of a pixel.
    const mid = map.getCenter();
    const [r0, c0] = tileOf(mid.lat, mid.lng, g);
    const a = tileCorners(r0, c0, g);
    const nw = map.latLngToLayerPoint([a.north, a.west]).subtract(this._min);
    const se = map.latLngToLayerPoint([a.south, a.east]).subtract(this._min);
    const tw = se.x - nw.x, th = se.y - nw.y;
    if (!(tw > 0) || !(th > 0)) return;

    const rgba = (rgb, alpha) => `rgba(${rgb[0]},${rgb[1]},${rgb[2]},${alpha})`;
    const cellAt = (r, c) => [nw.x + (c - c0) * tw, nw.y - (r - r0) * th];   // a higher row is further north, i.e. further up
    const inView = (x, y) => x + tw >= 0 && y + th >= 0 && x <= w && y <= h;
    const drawn = [];

    // 1. The cells around diseased trees, pale to deep with their heat.
    for (const n of this._near) {
      const [x, y] = cellAt(n.r, n.c);
      if (!inView(x, y)) continue;
      ctx.fillStyle = rgba(n.rgb, 0.12 + 0.62 * n.a);
      ctx.fillRect(x, y, tw, th);
      drawn.push([x, y]);
    }

    // 2. Healthy trees (and trees filtered out): quiet neutral cells.
    const sick = [];
    for (const t of this._tiles) {
      if (t.on) { sick.push(t); continue; }
      if (tw < 4) continue;                          // too small to be worth drawing
      const [x, y] = cellAt(t.r, t.c);
      if (!inView(x, y)) continue;
      ctx.fillStyle = rgba(this._neutral, this._dark ? 0.14 : 0.12);
      ctx.fillRect(x, y, tw, th);
      drawn.push([x, y]);
    }

    // 3. Diseased trees: strong, a little deeper where more diseased trees are near.
    for (const t of sick) {
      const [x, y] = cellAt(t.r, t.c);
      if (!inView(x, y)) continue;
      const alpha = 0.55 + 0.45 * (t.v == null ? 1 : t.v);
      if (t.multi && t.colors.length > 1) {
        // Two diseases: the first above the diagonal, the second below it.
        ctx.fillStyle = rgba(t.colors[0], alpha);
        ctx.fillRect(x, y, tw, th);
        ctx.fillStyle = rgba(t.colors[1], alpha);
        ctx.beginPath(); ctx.moveTo(x + tw, y); ctx.lineTo(x + tw, y + th); ctx.lineTo(x, y + th); ctx.closePath(); ctx.fill();
      } else {
        ctx.fillStyle = rgba(t.colors[0] || this._neutral, alpha);
        ctx.fillRect(x, y, tw, th);
      }
      drawn.push([x, y]);
    }

    // 4. One hairline grid over every cell, the same everywhere (none when cells are too small to show it).
    if (tw >= 8) {
      ctx.strokeStyle = this._dark ? 'rgba(0,0,0,0.6)' : 'rgba(35,40,38,0.38)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (const [x, y] of drawn) ctx.rect(Math.round(x) + 0.5, Math.round(y) + 0.5, Math.round(tw), Math.round(th));
      ctx.stroke();
    }
  },
});

// ------------------------------------------------------------
// Regions
// ------------------------------------------------------------
// The farm is cut into compact regions of roughly equal tree count by
// repeatedly halving the trees along the longer side of the area they cover
// (a k-d split). Regions never overlap, every tree belongs to exactly one,
// and they follow the planted area. A farm too small to need this (fewer than
// REGION_MIN_TREES trees) gets no regions and simply shows every tree.
const REGION_MIN_TREES = 140;
const REGION_TREES_EACH = 100;    // aim: about this many trees per region
const REGION_MAX_DEPTH = 5;       // at most 2^5 = 32 regions

// Convex hull of [[lat, lng], ...] (monotone chain), as [[lat, lng], ...].
function convexHull(points) {
  const pts = points.map(p => [p[1], p[0]]).sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const uniq = pts.filter((p, i) => !i || p[0] !== pts[i - 1][0] || p[1] !== pts[i - 1][1]);
  if (uniq.length < 3) return uniq.map(p => [p[1], p[0]]);
  const cross = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
  const lower = [];
  for (const p of uniq) {
    while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], p) <= 0) lower.pop();
    lower.push(p);
  }
  const upper = [];
  for (let i = uniq.length - 1; i >= 0; i--) {
    const p = uniq[i];
    while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], p) <= 0) upper.pop();
    upper.push(p);
  }
  lower.pop(); upper.pop();
  return lower.concat(upper).map(p => [p[1], p[0]]);
}

// Pushes every hull point away from the centre by `factor`, so the outline
// sits just outside the outermost trees instead of through them.
function expandHull(hull, center, factor) {
  return hull.map(p => [center[0] + (p[0] - center[0]) * factor, center[1] + (p[1] - center[1]) * factor]);
}

function buildRegions(trees) {
  const n = trees.length;
  if (n < REGION_MIN_TREES) return [];
  const depth = Math.min(REGION_MAX_DEPTH, Math.max(1, Math.round(Math.log2(n / REGION_TREES_EACH))));
  const kx = Math.cos(trees[0].lat * Math.PI / 180);
  const cells = [];

  (function split(list, d) {
    if (d === 0 || list.length < 2) { cells.push(list); return; }
    let minLat = Infinity, maxLat = -Infinity, minLng = Infinity, maxLng = -Infinity;
    list.forEach(t => {
      if (t.lat < minLat) minLat = t.lat;
      if (t.lat > maxLat) maxLat = t.lat;
      if (t.lng < minLng) minLng = t.lng;
      if (t.lng > maxLng) maxLng = t.lng;
    });
    const key = (maxLng - minLng) * kx > (maxLat - minLat) ? 'lng' : 'lat';
    const sorted = list.slice().sort((a, b) => a[key] - b[key]);
    const mid = sorted.length >> 1;
    split(sorted.slice(0, mid), d - 1);
    split(sorted.slice(mid), d - 1);
  })(trees, depth);

  return cells.map((list, i) => {
    const lat = list.reduce((s, t) => s + t.lat, 0) / list.length;
    const lng = list.reduce((s, t) => s + t.lng, 0) / list.length;
    const pts = list.map(t => [t.lat, t.lng]);
    let hull = convexHull(pts);
    const bounds = L.latLngBounds(pts);
    if (hull.length < 3) {
      // A line of trees: fall back to the box around them, padded a little.
      const b = bounds.pad(0.2);
      hull = [[b.getSouth(), b.getWest()], [b.getSouth(), b.getEast()], [b.getNorth(), b.getEast()], [b.getNorth(), b.getWest()]];
    } else {
      hull = expandHull(hull, [lat, lng], 1.08);
    }
    return {
      id: i,
      name: `Region ${i + 1}`,
      trees: list,
      center: [lat, lng],
      bounds: L.latLngBounds(hull),
      hull,
    };
  });
}

// ------------------------------------------------------------
// Markers, popups, region circles
// ------------------------------------------------------------
const LOADING_POPUP_HTML = '<div class="tp-disease tp-loading">Loading…</div>';
const POPUP_ERROR_HTML = '<div class="tp-note todo">Failed to load details. Try again.</div>';

// Full detail for a tree is fetched only when its dot is clicked, then kept.
const treeDetailCache = {};
let treePopup = null;
let treePopupTreeId = '';

// One shared popup for every dot on the map: a quick snapshot of the tree,
// with a button to its full page.
function openTreePopup(map, tree, latlng, popupInsets) {
  if (!treePopup) {
    treePopup = L.popup({
      maxWidth: 270, className: 'rg-popup',
      autoPanPaddingTopLeft: popupInsets.topLeft, autoPanPaddingBottomRight: popupInsets.bottomRight,
    });
  }
  treePopupTreeId = tree.tree_id;
  const show = html => { if (treePopupTreeId === tree.tree_id && map.hasLayer(treePopup)) treePopup.setContent(html); };

  if (treeDetailCache[tree.tree_id]) {
    treePopup.setLatLng(latlng).setContent(buildPopupHtml(treeDetailCache[tree.tree_id])).openOn(map);
    return;
  }
  treePopup.setLatLng(latlng).setContent(LOADING_POPUP_HTML).openOn(map);
  fetch(`/map/marker/${encodeURIComponent(tree.tree_id)}/`)
    .then(res => { if (!res.ok) throw new Error('fetch failed'); return res.json(); })
    .then(detail => {
      // The dot's own data (severity score, ...) plus the full detail from the server.
      treeDetailCache[tree.tree_id] = Object.assign({}, tree, detail);
      show(buildPopupHtml(treeDetailCache[tree.tree_id]));
    })
    .catch(() => show(POPUP_ERROR_HTML));
}

// Builds one canvas-rendered circle marker for a tree.
// Healthy trees are drawn small and soft, diseased ones larger and solid, so on
// a farm that is mostly healthy the sick trees are what the eye lands on.
// Disease colours are shown in their lighter map shade (see lighten()).
function buildTreeCircleMarker(tree) {
  const healthy = !isDiseased(tree);
  const marker = L.circleMarker([tree.lat, tree.lng], {
    renderer: FARM_MAP_CANVAS,
    radius: healthy ? 4.5 : 7,
    weight: healthy ? 1.25 : 2,
    color: RG.tokens().mapRing,   // dark border so markers stay visible against both basemaps
    opacity: healthy ? 0.7 : 1,
    fillColor: lighten(treeColor(tree)) || RG.tokens().secondary,
    fillOpacity: healthy ? 0.6 : 0.95,
  });
  marker.tree = tree;
  return marker;
}

// The extra indicator for a tree with more than one disease: a ring around its
// dot in the colour of the second disease (the dot is the first). Not clickable;
// the dot inside it is.
function buildMultiRing(tree) {
  const colors = diseaseColorList(tree);
  return L.circleMarker([tree.lat, tree.lng], {
    renderer: FARM_MAP_CANVAS, interactive: false,
    radius: 12, weight: 3.5, opacity: 0.95, fill: false,
    color: lighten(colors[1] || colors[0]),
  });
}

// Intervention status colours: needs action = the danger colour, treated = the
// primary teal (green is reserved for healthy trees).
function interventionColor(hasIntervention) {
  const t = RG.tokens();
  return hasIntervention ? t.primary : t.danger;
}

// Builds one canvas-rendered circle marker colored by intervention status
// instead of disease -- used only in Interventions mode, and only for
// diseased trees (healthy trees have nothing to intervene on).
function buildInterventionCircleMarker(tree) {
  const marker = L.circleMarker([tree.lat, tree.lng], {
    renderer: FARM_MAP_CANVAS,
    radius: 6,
    weight: 2,
    color: RG.tokens().mapRing,
    opacity: 1,
    fillColor: interventionColor(tree.has_intervention),
    fillOpacity: 0.92,
  });
  marker.tree = tree;
  return marker;
}

// Builds the popup HTML from a full tree detail payload fetched on demand.
function buildPopupHtml(tree) {
  const confidence = Math.max(0, Math.min(100, Number(tree.confidence) || 0));
  const color = lighten(treeColor(tree)) || RG.tokens().secondary;
  const score = Number(tree.severity_score);
  const severity = tree.severity_label
    ? (score > 0 ? `${tree.severity_label} (${Math.round(score)}/100)` : tree.severity_label)
    : '';
  const rows = [
    ['Confidence', `${confidence}%`],
    severity ? ['Severity', severity] : null,
    ['Scanned', tree.date_scanned],
    ['Managed by', tree.farm_owner],
    tree.inspector ? ['Last inspected by', tree.inspector] : null,
  ].filter(Boolean);

  let note = '';
  if (tree.latest_intervention) {
    const more = tree.intervention_count > 1 ? `, ${tree.intervention_count} actions in total` : '';
    note = `<div class="tp-note ok"><i class="bi bi-check-circle-fill"></i> ${esc(tree.latest_intervention)} (${esc(tree.latest_intervention_date)}${more})</div>`;
  } else if (isDiseased(tree)) {
    note = '<div class="tp-note todo">No intervention logged yet</div>';
  }

  return `
    <div class="tp-head"><span class="tp-dot" style="--c:${esc(color)};"></span>${esc(tree.tree_id)}</div>
    <div class="tp-disease">${esc(diseaseList(tree).length ? diseaseList(tree).join(' + ') : tree.disease)}</div>${tree.is_multi ? '<div class="tp-note todo">More than one disease on this tree</div>' : ''}
    <div class="tp-meter" aria-hidden="true"><i style="width:${confidence}%;--c:${esc(color)};"></i></div>
    <dl class="tp-grid">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('')}</dl>
    ${note}
    <a class="tp-link" href="/inventory/${encodeURIComponent(tree.tree_id)}/"><i class="bi bi-eye" aria-hidden="true"></i> View full information</a>
  `;
}

// The smallest a region circle may get: its ring plus a three-digit count.
const REGION_MIN_PX = 38;

// How far in the map may zoom (tiles are stretched past their last real level).
const MAX_MAP_ZOOM = 21;

function clusterSizing(count, donut, maxPx) {
  // The marker-view donut needs a thicker ring and a bigger centre than the
  // Interventions ring, so its slices and its number both stay readable.
  const s = donut ? [62, 50, 40] : [58, 46, 36];
  let size;
  if (count >= 250) size = { sizeClass: 'cluster-lg', px: s[0] };
  else if (count >= 40) size = { sizeClass: 'cluster-md', px: s[1] };
  else size = { sizeClass: 'cluster-sm', px: s[2] };
  // Regions packed close together at the current zoom get smaller circles so
  // they don't sit on top of each other.
  if (maxPx && size.px > maxPx) {
    const px = Math.max(maxPx, REGION_MIN_PX);
    size = { sizeClass: px >= 46 ? 'cluster-md' : 'cluster-sm', px };
  }
  return size;
}

// Region circle for the marker view: a ring with one slice per disease inside
// (diseased first, largest first; healthy last and muted), around a plain
// centre showing the tree count. It shows the mix of trees in the region
// rather than one dominant colour. Every disease present gets at least
// CLUSTER_MIN_SLICE of the ring, so a few sick trees in a mostly healthy
// region are still visible. "Healthy" means any class flagged is_healthy
// (trunk "Healthy", "Healthy Roots", ...), not one literal name.
const CLUSTER_MIN_SLICE = 0.12;

function diseaseDonut(trees, maxPx) {
  const count = trees.length;
  const groups = new Map();
  trees.forEach(t => {
    // A tree with two diseases counts under its first one here; the map marks it separately.
    const name = diseaseList(t)[0] || t.disease;
    let g = groups.get(name);
    if (!g) {
      // Only a plain hex colour is allowed into the inline style below.
      const raw = treeColor(t) || '';
      g = { n: 0, healthy: !isDiseased(t), color: HEX_RE.test(raw) ? lighten(raw) : RG.tokens().textMuted };
      groups.set(name, g);
    }
    g.n += 1;
  });

  const slices = Array.from(groups.values())
    .sort((a, b) => (a.healthy - b.healthy) || (b.n - a.n))
    .map(g => ({ ...g, w: g.healthy ? g.n / count : Math.max(g.n / count, CLUSTER_MIN_SLICE) }));
  const total = slices.reduce((sum, g) => sum + g.w, 0);
  const gap = slices.length > 1 ? 0.8 : 0;   // thin separator between slices, in % of the ring
  let at = 0;
  const stops = slices.map(g => {
    const from = at / total * 100;
    at += g.w;
    const to = at / total * 100;
    const end = Math.max(from, to - gap);
    const fill = g.healthy ? `color-mix(in srgb, ${g.color} 30%, var(--card-bg))` : g.color;
    return `${fill} ${from}% ${end}%, var(--card-bg) ${end}% ${to}%`;
  });

  const diseased = trees.filter(isDiseased).length;
  const multi = trees.filter(t => t.is_multi).length;
  const { sizeClass, px } = clusterSizing(count, true, maxPx);
  return {
    px,
    html: `<div class="cluster-bubble cluster-ring cluster-donut ${sizeClass}" style="background:conic-gradient(${stops.join(', ')});"><span>${count}</span></div>`,
    summary: `${count} tree${count === 1 ? '' : 's'}, ${diseased} diseased${multi ? `, ${multi} with more than one disease` : ''}`,
  };
}

// Region circle for Interventions mode: the number is how many diseased
// trees are inside, and the ring around it is split into the share that
// already has an action logged (treated colour) and the share that still
// needs one (danger colour). A fully red ring means nothing has been done
// there yet; a fully teal ring means the region is all dealt with.
function interventionRing(trees, maxPx) {
  const count = trees.length;
  const todo = trees.filter(t => !t.has_intervention).length;
  const donePct = Math.round((count - todo) / count * 100);
  const ring = `conic-gradient(${interventionColor(true)} 0 ${donePct}%, ${interventionColor(false)} ${donePct}% 100%)`;
  const { sizeClass, px } = clusterSizing(count, false, maxPx);
  return {
    px,
    html: `<div class="cluster-bubble cluster-ring ${sizeClass}" style="background:${ring};"><span>${count}</span></div>`,
    summary: `${todo} need action, ${count - todo} done`,
  };
}

// The pin for one region: its circle, with the region's name underneath when
// the regions are far enough apart on screen for the names to fit. Packed
// closer than that, the name appears on hover/focus instead of on top of the
// circle below.
function regionPin(region, trees, view, layout) {
  const maxPx = layout && layout.maxPx;
  const { px, html, summary } = view === 'interventions' ? interventionRing(trees, maxPx) : diseaseDonut(trees, maxPx);
  const showTag = !layout || layout.showTag;
  const W = 92, H = showTag ? px + 24 : px;
  return {
    summary,
    icon: L.divIcon({
      html: `<div class="region-pin${showTag ? '' : ' tag-on-hover'}"><div class="region-bubble" style="width:${px}px;height:${px}px;">${html}</div><span class="region-tag">${esc(region.name)}</span></div>`,
      className: 'region-marker',
      iconSize: [W, H],
      iconAnchor: [W / 2, px / 2],
    }),
  };
}

// ------------------------------------------------------------
// Page
// ------------------------------------------------------------
document.addEventListener('DOMContentLoaded', () => {
  const { markers: allMarkers, bounds, boundaryPolygon, farmId, farmName, farmOwner } = FARM_MAP_DATA;
  const $ = (id) => document.getElementById(id);
  const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  const leafletBounds = [
    [bounds.min_lat, bounds.min_lng],
    [bounds.max_lat, bounds.max_lng],
  ];

  // Trees whose position falls outside the farm's frame have a GPS reading
  // that looked invalid (the locked-map message counts them as "not
  // counted"); they can't be drawn, so they are left out of the regions, the
  // dots and the heat numbers too.
  const markers = allMarkers.filter(t =>
    t.lat >= bounds.min_lat && t.lat <= bounds.max_lat && t.lng >= bounds.min_lng && t.lng <= bounds.max_lng
  );

  const map = L.map('map-container', {
    // On touch screens one finger scrolls the PAGE instead of dragging the
    // map (a tall map otherwise traps scrolling); two fingers pan/zoom the
    // map. Mouse users are unaffected.
    dragging: !L.Browser.mobile,
    maxBounds: leafletBounds,
    maxBoundsViscosity: 0.8,
    preferCanvas: true,
    // Quarter-step zoom so the first view can fit the farm snugly. With
    // whole zoom levels only, a farm could end up filling as little as half
    // of the map. (Zoom buttons and the mouse wheel still move one whole
    // level at a time.)
    zoomSnap: 0.25,
    // The street tiles stop at zoom 19 and the aerial ones at 18, but a region
    // is only a few dozen metres across: allow zooming past that (the tiles
    // are stretched, see maxNativeZoom below) so a region can fill the view.
    maxZoom: MAX_MAP_ZOOM,
  });

  // On wide screens the legend/heatmap panel floats over the right edge of
  // the map (CSS drops it below the map under 768px, where this is 0). Fit
  // the farm into the part of the map the panel does NOT cover, so the
  // default view never hides part of the farm under it.
  const PANEL_INSET_PX = 304;  // 280px panel + 12px margin + breathing room
  const panelInset = () => (window.matchMedia('(min-width: 768px)').matches ? PANEL_INSET_PX : 0);

  // Never open (or reset) tighter than this, so the first view of the farm
  // still shows the whole planted area with room around it.
  const MAX_FIT_ZOOM = 18.25;

  // On a phone the map buttons sit down the right edge, so keep the farm clear of them.
  const fitInset = () => panelInset() || 56;

  // The view reaches `inset` px past the farm's east edge. Widen the pan
  // limit by the same amount; otherwise maxBounds would pull the farm back to
  // the middle, under the panel. Needs the zoom the fit ended on.
  function widenMaxBounds() {
    const z = map.getZoom();
    const east = map.unproject(
      map.project([bounds.min_lat, bounds.max_lng], z).add([fitInset(), 0]), z
    ).lng;
    map.setMaxBounds([[bounds.min_lat, bounds.min_lng], [bounds.max_lat, east]]);
  }

  function fitFarm(animate) {
    const animated = !!animate && !reduceMotion;
    if (animated) map.once('moveend', widenMaxBounds);
    map.fitBounds(leafletBounds, {
      paddingBottomRight: [fitInset(), 0], maxZoom: MAX_FIT_ZOOM, animate: animated,
    });
    if (!animated) widenMaxBounds();
  }
  fitFarm();
  // getBoundsZoom needs the container's real pixel size, which isn't
  // reliably available the instant the map is created — invalidate size
  // first, then refit and compute the min zoom, with a sane fallback if
  // invalid.
  setTimeout(() => {
    map.invalidateSize();
    fitFarm();
    const boundsZoom = map.getBoundsZoom(leafletBounds);
    map.setMinZoom(Number.isFinite(boundsZoom) ? Math.max(boundsZoom - 1, 1) : 12);
  }, 150);

  // The heatmap sits under the farm boundary and the tree dots, and never
  // intercepts clicks.
  map.createPane('heatPane');
  map.getPane('heatPane').style.zIndex = 350;
  map.getPane('heatPane').style.pointerEvents = 'none';

  // Scale control — shows a ruler segment labeled with its real-world
  // distance in meters/km, so users can gauge how far apart trees are.
  L.control.scale({ metric: true, imperial: false, position: 'bottomleft' }).addTo(map);

  // Farm boundary — a convex hull around the farm's actual trees, so the
  // shape follows the planted area instead of an arbitrary circle. Dashed
  // like a survey line so it reads as an outline, not a data layer.
  // Drawn on the SAME canvas renderer as the tree dots: two separate
  // canvases stack, and only the top one receives mouse events, so with the
  // polygon on its own canvas underneath the dots' canvas its popup/hover
  // never fired. On one renderer Leaflet hit-tests both, and the dot
  // (drawn later) still wins where they overlap.
  // Which view is showing: 'markers', 'heatmap' or 'interventions'.
  let activeView = 'markers';
  // Heatmap background: 'streets' (muted OpenStreetMap) or 'satellite'.
  let heatBase = 'streets';

  // True while the basemap under the layers is a dark one: the dark-theme
  // streets in heatmap mode, or the satellite photo.
  function onDarkBasemap() {
    return activeView === 'heatmap' && (heatBase === 'satellite' || RG.theme() !== 'light');
  }

  // The boundary has to read against whichever basemap is under it, so its
  // colour is a token for light tiles or a token for dark tiles.
  let boundaryLayer = null;
  function boundaryStyle() {
    const t = RG.tokens();
    const c = onDarkBasemap() ? t.mapBoundaryOnDark : t.mapBoundary;
    return { color: c, weight: 2.5, dashArray: '8 6', fillColor: c, fillOpacity: 0.05 };
  }
  if (boundaryPolygon && boundaryPolygon.length >= 3) {
    boundaryLayer = L.polygon(boundaryPolygon, { renderer: FARM_MAP_CANVAS, ...boundaryStyle() })
      .bindPopup(`<b>${esc(farmId)}</b><br>${esc(farmName)}<br><i>${esc(farmOwner)}</i>`, { className: 'rg-popup' })
      .addTo(map);

    // Farm name sits just above the top edge of the border. (It used to be
    // centered on the farm, right on top of the markers and the heatmap.)
    const lats = boundaryPolygon.map(p => p[0]);
    const lngs = boundaryPolygon.map(p => p[1]);
    L.marker([Math.max(...lats), (Math.min(...lngs) + Math.max(...lngs)) / 2], {
      icon: L.divIcon({ className: '', iconSize: [0, 0] }),
      interactive: false, keyboard: false,
    }).bindTooltip(farmName || farmId, {
      permanent: true, direction: 'top', offset: [0, -2], className: 'farm-boundary-label',
    }).addTo(map);
  }

  const colorBasemap = RG.baseTileLayer({ maxZoom: MAX_MAP_ZOOM });
  // Heatmap mode shows the same OpenStreetMap streets, muted by a CSS filter
  // (.rg-heat-tiles in style.css, a dark version in the dark theme) so the heat
  // colours stand out. It used CARTO tiles before; those now require an API
  // key and were showing an "API KEY REQUIRED" watermark across the map.
  // Same tile URLs as colorBasemap, so switching views reuses cached tiles.
  const heatBasemap = RG.baseTileLayer({ maxZoom: MAX_MAP_ZOOM, className: 'rg-heat-tiles' });
  // Optional aerial photo behind the heatmap, like the field maps it is styled
  // after. Esri's imagery stops at zoom 18 in many rural areas, so zoom 19 is
  // stretched from 18 rather than showing "not available" tiles.
  const satelliteBasemap = L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}', {
    attribution: 'Tiles © Esri — Source: Esri, Maxar, Earthstar Geographics', maxZoom: MAX_MAP_ZOOM, maxNativeZoom: 18,
  });
  // .map-heat paints the themed surface behind the tiles (while they load, or
  // if they can't be reached) and is what the heat view's dark/light look keys on.
  function syncBasemap() {
    const heat = activeView === 'heatmap';
    map.getContainer().classList.toggle('map-heat', heat);
    const want = !heat ? colorBasemap : (heatBase === 'satellite' ? satelliteBasemap : heatBasemap);
    [colorBasemap, heatBasemap, satelliteBasemap].forEach(layer => {
      if (layer !== want && map.hasLayer(layer)) map.removeLayer(layer);
    });
    if (!map.hasLayer(want)) want.addTo(map);
  }
  colorBasemap.addTo(map);

  // ------------------------------------------------------------
  // Elements
  // ------------------------------------------------------------
  const searchInput = $('map-search');
  const filterSelect = $('map-filter');
  const resetBtn = $('map-reset');
  const regionSelect = $('map-region-select');
  const markersBtn = $('view-markers-btn');
  const heatmapBtn = $('view-heatmap-btn');
  const interventionsBtn = $('view-interventions-btn');
  const panels = {
    markers: $('panel-markers'),
    heatmap: $('panel-heatmap'),
    interventions: $('panel-interventions'),
  };
  const viewButtons = { markers: markersBtn, heatmap: heatmapBtn, interventions: interventionsBtn };
  const allDiseasesOption = filterSelect ? filterSelect.querySelector('option[value=""]') : null;
  // Whatever's actually in the filter dropdown (server-rendered from the
  // live DiseaseClass catalog), minus "All Diseases" and every healthy
  // class -- a heatmap of healthy trees has no meaningful severity
  // gradient. Healthy names come from the markers (is_healthy) plus the
  // options' data-healthy flag, which also covers a healthy class that has
  // no trees on this farm yet.
  const healthyNames = new Set(markers.filter(t => !isDiseased(t)).map(t => t.disease));
  if (filterSelect) {
    Array.from(filterSelect.options).forEach(o => { if (o.dataset.healthy) healthyNames.add(o.value); });
  }
  const diseaseOptions = filterSelect
    ? Array.from(filterSelect.options).map(o => o.value).filter(v => v && v !== MULTI_FILTER && !healthyNames.has(v))
    : [];

  // ------------------------------------------------------------
  // Map tools under the zoom buttons: fit the whole farm, and expand the map
  // to fill the screen. Expanded, one finger moves the map (on a phone the
  // normal map only moves with two, so the page can still scroll).
  // ------------------------------------------------------------
  const stage = document.querySelector('.map-stage');
  const MapTools = L.Control.extend({
    options: { position: 'topleft' },
    onAdd() {
      const bar = L.DomUtil.create('div', 'leaflet-bar rg-map-tools');
      const button = (icon, label, onClick) => {
        const b = L.DomUtil.create('button', 'rg-map-btn', bar);
        b.type = 'button';
        b.title = label;
        b.setAttribute('aria-label', label);
        b.innerHTML = `<i class="bi ${icon}" aria-hidden="true"></i>`;
        L.DomEvent.disableClickPropagation(b);
        L.DomEvent.on(b, 'click', onClick);
        return b;
      };
      button('bi-bullseye', 'Fit the whole farm', () => showAllRegions());
      this._expand = button('bi-arrows-fullscreen', 'Expand the map', () => setExpanded(!stage.classList.contains('is-expanded')));
      return bar;
    },
  });
  // Wide screens: the buttons sit top-left because the legend floats top-right.
  // On a phone the legend is below the map, so they move to the top-right and
  // leave the farm's western edge uncovered.
  const toolsOnRight = panelInset() === 0;
  if (toolsOnRight) { map.zoomControl.setPosition('topright'); }
  const mapTools = new MapTools({ position: toolsOnRight ? 'topright' : 'topleft' }).addTo(map);

  function setExpanded(on) {
    stage.classList.toggle('is-expanded', on);
    document.body.classList.toggle('map-expanded', on);
    const btn = mapTools._expand;
    btn.querySelector('i').className = 'bi ' + (on ? 'bi-fullscreen-exit' : 'bi-arrows-fullscreen');
    const label = on ? 'Close the expanded map' : 'Expand the map';
    btn.title = label; btn.setAttribute('aria-label', label);
    if (L.Browser.mobile) { on ? map.dragging.enable() : map.dragging.disable(); }
    map.invalidateSize();
    if (on) btn.focus({ preventScroll: true });
  }
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && stage.classList.contains('is-expanded')) setExpanded(false);
  });

  // ------------------------------------------------------------
  // Panels and the "nothing matches" message
  // ------------------------------------------------------------
  function showPanel(name) {
    Object.entries(panels).forEach(([key, el]) => { if (el) el.hidden = key !== name; });
    Object.entries(viewButtons).forEach(([key, btn]) => {
      if (!btn) return;
      btn.classList.toggle('active', key === name);
      btn.setAttribute('aria-pressed', key === name ? 'true' : 'false');
    });
  }

  Object.values(panels).forEach(panel => {
    const head = panel && panel.querySelector('.map-panel-head');
    if (!head) return;
    head.addEventListener('click', () => {
      const collapsed = panel.classList.toggle('is-collapsed');
      head.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
    });
  });

  // On a phone the legend sits under the map and is long, so it starts
  // collapsed (its header shows the disease colours); the heatmap and
  // interventions panels hold controls and stay open.
  if (panels.markers && window.matchMedia('(max-width: 767.98px)').matches) {
    panels.markers.classList.add('is-collapsed');
    const head = panels.markers.querySelector('.map-panel-head');
    if (head) head.setAttribute('aria-expanded', 'false');
  }

  const emptyBox = $('map-empty');
  function showEmpty(title, body) {
    $('map-empty-title').textContent = title;
    $('map-empty-body').textContent = body || '';
    emptyBox.hidden = false;
  }
  function hideEmpty() { emptyBox.hidden = true; }

  // ------------------------------------------------------------
  // Regions: pins, outlines, zooming in and out
  // ------------------------------------------------------------
  const regions = buildRegions(markers);
  const regionOfTree = new Map();
  regions.forEach(r => r.trees.forEach(t => regionOfTree.set(t, r)));

  let focusedRegion = null;   // the region zoomed into, or null for the whole farm
  let hoverRegion = null;

  const regionPins = L.layerGroup();      // the region circles
  const treeDots = L.featureGroup();      // individual trees (the focused region, or all of a small farm)
  const outlines = L.layerGroup();        // every region's outline
  const outlineOf = new Map();
  regions.forEach(r => {
    const poly = L.polygon(r.hull, { renderer: FARM_MAP_CANVAS, interactive: false, ...outlineStyle(r) });
    outlineOf.set(r, poly);
    outlines.addLayer(poly);
  });

  // Where the popup may open without sliding under the legend panel, the map
  // buttons or the region card.
  const popupInsets = {
    get topLeft() { return L.point(toolsOnRight ? 16 : 64, 72); },
    get bottomRight() { return L.point(fitInset() + 8, 16); },
  };
  const onDotClick = e => {
    if (e.layer && e.layer.tree) openTreePopup(map, e.layer.tree, e.layer.getLatLng(), popupInsets);
  };
  treeDots.on('click', onDotClick);

  function outlineStyle(region) {
    const t = RG.tokens();
    if (focusedRegion === region) {
      return { color: t.mapBoundary, weight: 3, opacity: 1, dashArray: null, fillColor: t.mapBoundary, fillOpacity: 0.07 };
    }
    if (hoverRegion === region) {
      return { color: t.mapBoundary, weight: 2.5, opacity: 0.95, dashArray: '6 5', fillColor: t.mapBoundary, fillOpacity: 0.1 };
    }
    return {
      color: t.mapRing, weight: 1.5, opacity: focusedRegion ? 0.28 : 0.55, dashArray: '5 6',
      fillColor: t.mapRing, fillOpacity: 0.03,
    };
  }
  function restyleOutlines() {
    outlineOf.forEach((poly, region) => poly.setStyle(outlineStyle(region)));
  }

  // Takes the tree layers (region circles, dots, outlines) off the map.
  function clearTreeLayers() {
    [regionPins, treeDots, outlines].forEach(g => { if (map.hasLayer(g)) map.removeLayer(g); });
    regionPins.clearLayers();
    treeDots.clearLayers();
  }

  // Healthy dots go in first so diseased ones are drawn on top of them.
  const healthyFirst = list => list.slice().sort((a, b) => isDiseased(a) - isDiseased(b));

  // Adds one tree's dot to a group; a tree with more than one disease gets its
  // ring first so the dot sits on top of it (Markers view only).
  function addTreeDot(group, build, tree) {
    if (activeView === 'markers' && tree.is_multi) group.addLayer(buildMultiRing(tree));
    group.addLayer(build(tree));
  }

  // Past the last real tile level a region's trees are spread far apart, so
  // the dots grow a little with the zoom to stay easy to see and to click.
  function scaleDots() {
    const k = Math.min(1.9, Math.max(1, 1 + (map.getZoom() - 19) * 0.6));
    treeDots.eachLayer(m => {
      if (m.baseRadius === undefined) m.baseRadius = m.options.radius;
      const r = m.baseRadius * k;
      if (m.options.radius !== r) m.setRadius(r);
    });
  }

  // How big the region circles can be, and whether their names fit beneath
  // them, at the current zoom: it depends on how close together the regions
  // are on screen. Zooming in gives them room, so the layout is re-checked
  // after every zoom (see the zoomend handler below).
  const REGION_TAG_ROOM = 30;   // the name tag: 24px tall plus a gap
  function regionLayout() {
    const pts = regions.map(r => map.latLngToContainerPoint(r.center));
    let nearest = Infinity;
    for (let i = 0; i < pts.length; i++) {
      for (let j = i + 1; j < pts.length; j++) nearest = Math.min(nearest, pts[i].distanceTo(pts[j]));
    }
    if (!Number.isFinite(nearest)) nearest = 400;
    const maxPx = Math.max(REGION_MIN_PX, Math.floor(nearest - 8));
    return { maxPx, showTag: nearest >= 62 + REGION_TAG_ROOM };
  }
  let regionLayoutKey = '';
  let lastSubset = null;

  // Draws the Markers or Interventions view for `subset` (the trees that pass
  // the search and filters): one circle per region, or -- zoomed into a region,
  // or on a farm too small to need regions -- the individual trees.
  function renderTreeLayers(subset) {
    clearTreeLayers();
    const iv = activeView === 'interventions';
    const build = iv ? buildInterventionCircleMarker : buildTreeCircleMarker;
    const keep = new Set(subset);
    lastSubset = subset;

    if (!regions.length) {
      healthyFirst(subset).forEach(t => addTreeDot(treeDots, build, t));
      treeDots.addTo(map);
      scaleDots();
      return;
    }

    restyleOutlines();
    outlines.addTo(map);

    if (focusedRegion) {
      healthyFirst(focusedRegion.trees.filter(t => keep.has(t))).forEach(t => addTreeDot(treeDots, build, t));
      treeDots.addTo(map);
      scaleDots();
      return;
    }

    const layout = regionLayout();
    regionLayoutKey = `${layout.maxPx}|${layout.showTag}`;
    regions.forEach(region => {
      const inRegion = region.trees.filter(t => keep.has(t));
      if (!inRegion.length) return;
      const { icon, summary } = regionPin(region, inRegion, activeView, layout);
      const pin = L.marker(region.center, {
        icon, keyboard: true, riseOnHover: true,
        title: `${region.name}: ${summary}. Click to zoom in.`,
      });
      pin.on('click', () => focusRegion(region));
      pin.on('mouseover', () => { hoverRegion = region; restyleOutlines(); });
      pin.on('mouseout', () => { hoverRegion = null; restyleOutlines(); });
      regionPins.addLayer(pin);
    });
    regionPins.addTo(map);
  }

  // Zooming in or out changes how much room the region circles have, and how
  // big the dots look; redo both when it does (only when something changed).
  map.on('zoomend', () => {
    if (activeView === 'heatmap') return;
    if (focusedRegion || !regions.length) { scaleDots(); return; }
    if (!lastSubset) return;
    const layout = regionLayout();
    if (`${layout.maxPx}|${layout.showTag}` !== regionLayoutKey) renderTreeLayers(lastSubset);
  });

  // The card shown while zoomed into a region: its name, size, a tiny map of
  // where it sits on the farm, and the way back out.
  const regionBar = $('region-bar');
  function farmLocatorSvg(region) {
    const poly = boundaryPolygon && boundaryPolygon.length >= 3 ? boundaryPolygon : [
      [bounds.min_lat, bounds.min_lng], [bounds.min_lat, bounds.max_lng],
      [bounds.max_lat, bounds.max_lng], [bounds.max_lat, bounds.min_lng],
    ];
    const kx = Math.cos(poly[0][0] * Math.PI / 180);
    const xy = ([lat, lng]) => [lng * kx, -lat];
    const all = poly.map(xy);
    const minX = Math.min(...all.map(p => p[0])), maxX = Math.max(...all.map(p => p[0]));
    const minY = Math.min(...all.map(p => p[1])), maxY = Math.max(...all.map(p => p[1]));
    const size = 100, pad = 6;
    const scale = (size - pad * 2) / Math.max(maxX - minX, maxY - minY, 1e-9);
    const offX = (size - (maxX - minX) * scale) / 2, offY = (size - (maxY - minY) * scale) / 2;
    const pts = latlngs => latlngs.map(ll => {
      const [x, y] = xy(ll);
      return `${((x - minX) * scale + offX).toFixed(1)},${((y - minY) * scale + offY).toFixed(1)}`;
    }).join(' ');
    return `<svg viewBox="0 0 ${size} ${size}" aria-hidden="true" focusable="false"><polygon class="loc-farm" points="${pts(poly)}"/><polygon class="loc-region" points="${pts(region.hull)}"/></svg>`;
  }

  function syncRegionUi() {
    if (regionSelect) regionSelect.value = focusedRegion ? String(focusedRegion.id) : '';
    if (!regionBar) return;
    regionBar.hidden = !focusedRegion;
    if (!focusedRegion) return;
    const diseased = focusedRegion.trees.filter(isDiseased).length;
    $('region-bar-name').textContent = focusedRegion.name;
    $('region-bar-meta').textContent = `${focusedRegion.trees.length} trees · ${diseased} diseased`;
    $('region-locator').innerHTML = farmLocatorSvg(focusedRegion);
  }

  // Zoom into one region: its trees appear where they really are on the farm,
  // inside the region's outline.
  function focusRegion(region, after) {
    focusedRegion = region;
    hoverRegion = null;
    map.closePopup();
    hideEmpty();
    syncRegionUi();
    if (activeView === 'markers') applyMarkerFilters({ zoomToMatch: false });
    else if (activeView === 'interventions') applyInterventionFilters({ zoomToMatch: false });

    map.flyToBounds(region.bounds, {
      paddingTopLeft: [toolsOnRight ? 16 : 64, 72],
      paddingBottomRight: [fitInset(), 28],
      maxZoom: MAX_MAP_ZOOM, duration: 0.8, animate: !reduceMotion,
    });
    if (after) {
      let done = false;
      const run = () => { if (done) return; done = true; after(); };
      map.once('moveend', run);
      setTimeout(run, reduceMotion ? 50 : 1100);   // moveend doesn't fire if the view didn't change
    }
  }

  // Back out to the whole farm: every region as a circle again.
  function showAllRegions() {
    map.closePopup();
    if (focusedRegion) {
      focusedRegion = null;
      hideEmpty();
      syncRegionUi();
      if (activeView === 'markers') applyMarkerFilters({ zoomToMatch: false });
      else if (activeView === 'interventions') applyInterventionFilters({ zoomToMatch: false });
      else restyleOutlines();
    }
    fitFarm(true);
  }

  if (regionSelect && regions.length) {
    regionSelect.hidden = false;
    regions.forEach(r => {
      const o = document.createElement('option');
      o.value = String(r.id);
      o.textContent = `${r.name} · ${r.trees.length} trees`;
      regionSelect.appendChild(o);
    });
    regionSelect.addEventListener('change', () => {
      if (regionSelect.value === '') showAllRegions();
      else focusRegion(regions[Number(regionSelect.value)]);
    });
  }
  const backBtn = $('region-back');
  if (backBtn) backBtn.addEventListener('click', showAllRegions);

  // ------------------------------------------------------------
  // Marker view
  // ------------------------------------------------------------
  const legendRows = Array.from(document.querySelectorAll('#panel-markers .legend-row[data-disease]'));
  function syncLegendPressed() {
    const d = filterSelect ? filterSelect.value : '';
    legendRows.forEach(row => row.setAttribute('aria-pressed', row.dataset.disease === d ? 'true' : 'false'));
  }
  // Legend rows double as filters: click to show only that disease, click
  // again to clear.
  legendRows.forEach(row => row.addEventListener('click', () => {
    if (!filterSelect) return;
    filterSelect.value = filterSelect.value === row.dataset.disease ? '' : row.dataset.disease;
    filterSelect.dispatchEvent(new Event('change'));
  }));

  function currentSubset() {
    const q = (searchInput && searchInput.value ? searchInput.value : '').trim().toLowerCase();
    const d = filterSelect ? filterSelect.value : '';
    return markers.filter(t => matchesDiseaseFilter(t, d) && (!q || t.tree_id.toLowerCase().includes(q)));
  }

  // Same search+filter logic as currentSubset(), further limited to
  // diseased trees only -- Interventions mode has nothing meaningful to
  // show for a healthy tree. The status filter ('todo' / 'done' / '') is
  // applied on top, so the counts in the panel always describe the trees
  // before it, and the legend rows can show both numbers while one is picked.
  let ivStatus = '';
  function interventionBase() {
    return currentSubset().filter(isDiseased);
  }
  function interventionSubset() {
    const base = interventionBase();
    if (ivStatus === 'todo') return base.filter(t => !t.has_intervention);
    if (ivStatus === 'done') return base.filter(t => t.has_intervention);
    return base;
  }

  const ivRows = Array.from(document.querySelectorAll('#panel-interventions .legend-row[data-status]'));
  function syncIvPressed() {
    ivRows.forEach(row => row.setAttribute('aria-pressed', row.dataset.status === ivStatus ? 'true' : 'false'));
  }
  // Same idea as the disease legend: tap a status to show only those trees,
  // tap it again to show all of them.
  ivRows.forEach(row => row.addEventListener('click', () => {
    ivStatus = ivStatus === row.dataset.status ? '' : row.dataset.status;
    applyInterventionFilters();
  }));

  function reportEmptySubset(subset) {
    if (!subset.length) {
      const q = (searchInput && searchInput.value ? searchInput.value : '').trim();
      showEmpty('No trees match', q ? `Nothing matches "${q}". Check the tree ID or clear the search.` : 'Try a different disease filter.');
      return;
    }
    // Zoomed into a region where nothing passes the filter, though other regions have matches.
    const inSubset = focusedRegion ? new Set(subset) : null;
    if (focusedRegion && !focusedRegion.trees.some(t => inSubset.has(t))) {
      showEmpty('Nothing here matches', `No trees in ${focusedRegion.name} match. Choose "All regions" to see where they are.`);
      return;
    }
    hideEmpty();
  }

  // If the search box narrows things down to exactly one tree, zoom straight
  // to it and open its snapshot -- the tree could be inside a region circle,
  // so this keeps search feeling instant.
  function zoomToSingleMatch(subset) {
    const q = (searchInput && searchInput.value ? searchInput.value : '').trim();
    if (!q || subset.length !== 1) return;
    const tree = subset[0];
    const region = regionOfTree.get(tree);
    const open = () => openTreePopup(map, tree, [tree.lat, tree.lng], popupInsets);
    if (region && focusedRegion !== region) { focusRegion(region, open); return; }
    if (region) { open(); return; }
    map.flyTo([tree.lat, tree.lng], 19, { animate: !reduceMotion });
    map.once('moveend', open);
  }

  function applyMarkerFilters(opts) {
    if (activeView !== 'markers') return;
    const subset = currentSubset();
    renderTreeLayers(subset);
    reportEmptySubset(subset);
    syncLegendPressed();
    if (!opts || opts.zoomToMatch !== false) zoomToSingleMatch(subset);
  }

  // Same shape as applyMarkerFilters(), but for Interventions mode: draws the
  // trees from interventionSubset() with the red/teal intervention-status
  // dots and region rings.
  function applyInterventionFilters(opts) {
    if (activeView !== 'interventions') return;
    const base = interventionBase();
    const subset = interventionSubset();
    renderTreeLayers(subset);
    fillInterventionSummary(base);
    syncIvPressed();
    if (!subset.length && base.length && ivStatus === 'todo') {
      showEmpty('All caught up', 'Every diseased tree shown has an action logged.');
    } else if (!subset.length && base.length && ivStatus === 'done') {
      showEmpty('No actions logged yet', 'None of the diseased trees shown have an action logged.');
    } else {
      reportEmptySubset(subset);
    }
    if (!opts || opts.zoomToMatch !== false) zoomToSingleMatch(subset);
  }

  // Progress numbers in the Interventions panel. Counts the diseased trees
  // that match the search and disease filter (before the status filter), so
  // the numbers stay put while a status is picked and a disease filter or
  // search narrows both the map and the panel.
  function fillInterventionSummary(subset) {
    const done = subset.filter(t => t.has_intervention).length;
    $('iv-total').textContent = subset.length;
    $('iv-done').textContent = done;
    $('iv-count-done').textContent = done;
    $('iv-count-todo').textContent = subset.length - done;
    $('iv-bar').style.width = (subset.length ? Math.round(done / subset.length * 100) : 0) + '%';
  }

  // ------------------------------------------------------------
  // Heatmap view: one tile per tree, all diseases on one map
  // ------------------------------------------------------------
  const tileGrid = FARM_MAP_DATA.tileGrid;
  const heatLegend = $('heat-legend');
  const riskSwitch = $('heat-risk');
  let heatLayer = null;
  let heatTiles = [];

  // How far (metres) a diseased tree's heat reaches. A placeholder from settings until the
  // expert gives the real distance (FARM_HEAT_DISTANCE_M); there is no control for it on the page.
  const heatDistanceM = Number(FARM_MAP_DATA.heatDistanceM) || 0;
  const showAtRisk = () => !riskSwitch || riskSwitch.checked;
  const heatNear = () => heatField(heatTiles, tileGrid, heatDistanceM, showAtRisk());

  // Healthy classes make no sense on a disease heatmap, so they are left out of
  // the filter list while it shows (and a healthy pick is cleared on the way in).
  function syncFilterOptions(forHeatmap) {
    if (!filterSelect) return;
    Array.from(filterSelect.options).forEach(o => {
      const healthy = !!o.dataset.healthy;
      o.hidden = forHeatmap && healthy;
      o.disabled = forHeatmap && healthy;
    });
    if (forHeatmap && healthyNames.has(filterSelect.value)) filterSelect.value = '';
  }

  const neutralRgb = () => RG.toRgb(RG.tokens().textMuted);
  const paintPalette = () => { if (heatLayer) heatLayer.setPalette(neutralRgb(), onDarkBasemap()); };

  // One tile for every tree the server gave a (row, col): coloured when the tree is
  // diseased and passes the disease filter, a faint neutral tile otherwise.
  function buildHeatTiles() {
    const f = filterSelect ? filterSelect.value : '';
    const fallback = neutralRgb();
    heatTiles = markers
      .filter(t => Number.isFinite(t.tr) && Number.isFinite(t.tc))
      .map(t => {
        const on = isDiseased(t) && matchesDiseaseFilter(t, f);
        const colors = diseaseColorList(t).map(c => lightRgb(c, HEAT_LIGHTEN) || fallback);
        return { r: t.tr, c: t.tc, tree: t, on, multi: on && !!t.is_multi, colors: colors.length ? colors : [fallback] };
      });
  }

  // Legend rows: one per disease with its tree count, plus "Multiple diseases".
  // Like the Markers legend they double as the disease filter.
  function buildHeatLegend() {
    if (!heatLegend) return;
    const counts = {};
    let multi = 0;
    markers.forEach(t => {
      diseaseList(t).forEach(n => { counts[n] = (counts[n] || 0) + 1; });
      if (t.is_multi) multi += 1;
    });
    const rows = diseaseOptions.map(d => {
      const color = lighten((FARM_MAP_DATA.diseaseColors || {})[d], HEAT_LIGHTEN) || 'var(--text-faint)';
      return `<li${counts[d] ? '' : ' class="is-empty"'}><button type="button" class="legend-row" data-disease="${esc(d)}" aria-pressed="false">
        <span class="legend-dot" style="background:${esc(color)};"></span><span class="legend-name">${esc(d)}</span><span class="legend-count">${counts[d] || 0}</span></button></li>`;
    });
    rows.push(`<li${multi ? '' : ' class="is-empty"'}><button type="button" class="legend-row" data-disease="${MULTI_FILTER}" aria-pressed="false">
      <span class="legend-multi-tile" aria-hidden="true"></span><span class="legend-name">Multiple diseases</span><span class="legend-count">${multi}</span></button></li>`);
    // Healthy trees are drawn too (a quiet grey cell) but are not a filter, so this row is information only.
    const healthy = markers.filter(t => !isDiseased(t)).length;
    rows.push(`<li${healthy ? '' : ' class="is-empty"'}><div class="legend-row legend-row-static">
      <span class="legend-healthy-tile" aria-hidden="true"></span><span class="legend-name">Healthy</span><span class="legend-count">${healthy}</span></div></li>`);
    heatLegend.innerHTML = rows.join('');
    heatLegend.querySelectorAll('button.legend-row').forEach(row => row.addEventListener('click', () => {
      if (!filterSelect) return;
      filterSelect.value = filterSelect.value === row.dataset.disease ? '' : row.dataset.disease;
      filterSelect.dispatchEvent(new Event('change'));
    }));
  }

  function syncHeatLegendPressed() {
    const d = filterSelect ? filterSelect.value : '';
    if (!heatLegend) return;
    heatLegend.querySelectorAll('button.legend-row').forEach(row => row.setAttribute('aria-pressed', row.dataset.disease === d ? 'true' : 'false'));
  }

  function updateHeatStats() {
    $('heat-stat-count').textContent = heatTiles.length;
    $('heat-stat-diseased').textContent = heatTiles.filter(t => t.on).length;
    $('heat-stat-multi').textContent = heatTiles.filter(t => t.multi).length;
  }

  function clearHeatLayer() {
    if (heatLayer && map.hasLayer(heatLayer)) map.removeLayer(heatLayer);
    heatLayer = null;
    map.getContainer().classList.remove('rg-tile-hover');
  }

  function drawHeat() {
    clearHeatLayer();
    hideEmpty();
    buildHeatTiles();
    heatLayer = new TileHeatLayer(tileGrid);
    const near = heatNear();                  // also sets each diseased tile's heat (.v)
    heatLayer.setPalette(neutralRgb(), onDarkBasemap());
    heatLayer.setTiles(heatTiles);
    heatLayer.setNear(near);
    heatLayer.addTo(map);
    syncHeatLegendPressed();
    updateHeatStats();

    if (!heatTiles.length) {
      showEmpty('No tiles to show', 'None of this farm\'s trees could be placed on the tile grid.');
    } else if (!heatTiles.some(t => t.on)) {
      const f = filterSelect ? filterSelect.value : '';
      showEmpty(f ? 'No trees match' : 'No diseased trees', f ? 'Pick another disease or clear the filter.' : 'Every tree on this farm looks healthy.');
    }
  }

  // Switching the at-risk cells on or off needs no rebuild of the tiles, only their neighbours.
  if (riskSwitch) riskSwitch.addEventListener('change', () => {
    if (heatLayer) heatLayer.setNear(heatNear());
  });
  buildHeatLegend();

  // Streets / Satellite switch for the heatmap background.
  const baseButtons = Array.from(document.querySelectorAll('#panel-heatmap [data-base]'));
  baseButtons.forEach(btn => btn.addEventListener('click', () => {
    heatBase = btn.dataset.base;
    baseButtons.forEach(b => {
      const on = b === btn;
      b.classList.toggle('active', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    syncBasemap();
    restyleBoundary();
    paintPalette();
  }));

  // Click a tile: the same quick look as clicking a dot. The pointer turns into a
  // hand over a tile that has a tree.
  map.on('click', e => {
    if (activeView !== 'heatmap' || !heatLayer) return;
    const tile = heatLayer.tileAt(e.latlng);
    if (!tile) return;
    const box = tileCorners(tile.r, tile.c, tileGrid);
    openTreePopup(map, tile.tree, [(box.south + box.north) / 2, (box.west + box.east) / 2], popupInsets);
  });
  map.on('mousemove', e => {
    if (activeView !== 'heatmap' || !heatLayer) return;
    map.getContainer().classList.toggle('rg-tile-hover', !!heatLayer.tileAt(e.latlng));
  });

  // ------------------------------------------------------------
  // View switching
  // ------------------------------------------------------------
  function showMarkers() {
    activeView = 'markers';
    map.closePopup();
    clearHeatLayer();
    hideEmpty();
    syncBasemap();
    restyleBoundary();
    syncFilterOptions(false);
    if (allDiseasesOption) allDiseasesOption.hidden = false;
    if (searchInput) { searchInput.disabled = false; searchInput.placeholder = 'Search tree ID'; }
    showPanel('markers');
    applyMarkerFilters({ zoomToMatch: false });
  }

  function showHeatmap() {
    activeView = 'heatmap';
    map.closePopup();
    // Heatmap mode draws tiles, never the region circles or dots.
    clearTreeLayers();
    syncBasemap();
    restyleBoundary();
    syncFilterOptions(true);
    if (allDiseasesOption) allDiseasesOption.hidden = false;
    if (searchInput) { searchInput.disabled = true; searchInput.placeholder = 'Search (markers only)'; }
    showPanel('heatmap');
    drawHeat();
  }

  function showInterventions() {
    activeView = 'interventions';
    map.closePopup();
    clearHeatLayer();
    hideEmpty();
    syncBasemap();
    restyleBoundary();
    syncFilterOptions(false);
    if (allDiseasesOption) allDiseasesOption.hidden = false;
    if (searchInput) { searchInput.disabled = false; searchInput.placeholder = 'Search tree ID'; }
    showPanel('interventions');
    applyInterventionFilters({ zoomToMatch: false });
  }

  if (markersBtn) markersBtn.addEventListener('click', showMarkers);
  if (heatmapBtn) heatmapBtn.addEventListener('click', showHeatmap);
  if (interventionsBtn) interventionsBtn.addEventListener('click', showInterventions);

  if (filterSelect) filterSelect.addEventListener('change', () => {
    if (activeView === 'heatmap') drawHeat();
    else if (activeView === 'interventions') applyInterventionFilters();
    else applyMarkerFilters();
  });

  // Debounced so rebuilding the layers doesn't fire on every single
  // keystroke while typing a tree ID.
  let searchDebounce = null;
  if (searchInput) searchInput.addEventListener('input', () => {
    if (activeView === 'heatmap') return;
    clearTimeout(searchDebounce);
    searchDebounce = setTimeout(() => {
      if (activeView === 'interventions') applyInterventionFilters();
      else applyMarkerFilters();
    }, 180);
  });

  if (resetBtn) resetBtn.addEventListener('click', () => {
    if (searchInput) searchInput.value = '';
    if (filterSelect) filterSelect.value = '';
    ivStatus = '';
    focusedRegion = null;
    hoverRegion = null;
    syncRegionUi();
    if (activeView === 'heatmap') { drawHeat(); restyleOutlines(); }
    else if (activeView === 'interventions') applyInterventionFilters({ zoomToMatch: false });
    else applyMarkerFilters({ zoomToMatch: false });
    fitFarm(true);
  });

  // ------------------------------------------------------------
  // Theme switch: re-read every colour that comes from the CSS variables.
  // Region circles, dots and the heat layer are rebuilt (their colours were
  // fixed when they were drawn), and the boundary, outlines and ring are
  // restyled. The heatmap tiles follow the theme through CSS alone.
  // ------------------------------------------------------------
  function restyleBoundary() {
    if (!boundaryLayer) return;
    boundaryLayer.setStyle(boundaryStyle());
    // The border's own popup (farm name) swallows clicks inside the farm, so in
    // the heatmap view it is switched off and a click reaches the tile under it.
    // Canvas layers read this option at click time.
    boundaryLayer.options.interactive = activeView !== 'heatmap';
  }

  RG.onThemeChange(() => {
    if (activeView === 'heatmap') {
      paintPalette();
    } else if (activeView === 'interventions') {
      applyInterventionFilters({ zoomToMatch: false });
    } else {
      applyMarkerFilters({ zoomToMatch: false });
    }
    restyleBoundary();
    restyleOutlines();
  });

  // ------------------------------------------------------------
  // Initial view: "All Diseases" selected, every region as a circle.
  // ------------------------------------------------------------
  showPanel('markers');
  applyMarkerFilters({ zoomToMatch: false });
});
