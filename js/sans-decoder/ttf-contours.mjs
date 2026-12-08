// Pure-JS TrueType (sfnt) contour extractor, quadratic Bezier curve sampler,
// symmetric Chamfer/Hausdorff matcher, and rectangular Kuhn-Munkres (Hungarian) solver.
// Exact zero-dependency port of decoder/ttf_contours.py.

import ATLAS_DATA from './atlas-regular.mjs';

const ON_CURVE = 0x01;
const X_SHORT = 0x02;
const Y_SHORT = 0x04;
const REPEAT = 0x08;
const X_SAME = 0x10;
const Y_SAME = 0x20;

const ARG_1_AND_2_ARE_WORDS = 0x0001;
const ARGS_ARE_XY_VALUES = 0x0002;
const WE_HAVE_A_SCALE = 0x0008;
const MORE_COMPONENTS = 0x0020;
const WE_HAVE_AN_X_AND_Y_SCALE = 0x0040;
const WE_HAVE_A_TWO_BY_TWO = 0x0080;

function readTableDirectory(bytes) {
  if (bytes.byteLength < 12) throw new Error('Truncated sfnt header.');
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const sfntVersion = view.getUint32(0, false);
  const numTables = view.getUint16(4, false);
  if (sfntVersion !== 0x00010000 && sfntVersion !== 0x74727565) {
    throw new Error(`Unsupported sfnt signature: 0x${sfntVersion.toString(16).padStart(8, '0')}`);
  }
  if (12 + numTables * 16 > bytes.byteLength) throw new Error('Truncated sfnt table directory.');
  const tables = new Map();
  for (let i = 0; i < numTables; i++) {
    const off = 12 + i * 16;
    const tag = String.fromCharCode(bytes[off], bytes[off + 1], bytes[off + 2], bytes[off + 3]);
    const tableOff = view.getUint32(off + 8, false);
    const tableLen = view.getUint32(off + 12, false);
    if (tableOff + tableLen > bytes.byteLength) throw new Error(`Truncated sfnt table ${tag}.`);
    tables.set(tag, bytes.subarray(tableOff, tableOff + tableLen));
  }
  return tables;
}

function parseCmap(table) {
  if (!table || table.byteLength < 4) return new Map();
  const view = new DataView(table.buffer, table.byteOffset, table.byteLength);
  const numSubtables = view.getUint16(2, false);
  const priorityMap = new Map([
    ['3:10:12', 0], ['0:4:12', 1], ['0:6:12', 2],
    ['3:1:4', 3], ['0:3:4', 4], ['0:0:4', 5],
    ['1:0:0', 6], ['1:0:6', 7],
  ]);
  const candidates = [];
  for (let i = 0; i < numSubtables; i++) {
    const pos = 4 + i * 8;
    if (pos + 8 > table.byteLength) break;
    const platformId = view.getUint16(pos, false);
    const encodingId = view.getUint16(pos + 2, false);
    const subOff = view.getUint32(pos + 4, false);
    if (subOff + 2 > table.byteLength) continue;
    const fmt = view.getUint16(subOff, false);
    const key = `${platformId}:${encodingId}:${fmt}`;
    const prio = priorityMap.has(key) ? priorityMap.get(key) : 10 + (fmt === 12 ? 0 : fmt === 4 ? 1 : 5);
    candidates.push([prio, subOff]);
  }
  candidates.sort((a, b) => a[0] - b[0] || a[1] - b[1]);

  for (const [, subOff] of candidates) {
    const fmt = view.getUint16(subOff, false);
    if (fmt === 12 && subOff + 16 <= table.byteLength) {
      const numGroups = view.getUint32(subOff + 12, false);
      const mapping = new Map();
      const base = subOff + 16;
      for (let g = 0; g < numGroups; g++) {
        const pos = base + g * 12;
        if (pos + 12 > table.byteLength) break;
        const startCp = view.getUint32(pos, false);
        const endCp = view.getUint32(pos + 4, false);
        const startGid = view.getUint32(pos + 8, false);
        for (let cp = startCp; cp <= endCp; cp++) {
          mapping.set(cp, startGid + (cp - startCp));
        }
      }
      if (mapping.size) return mapping;
    } else if (fmt === 4 && subOff + 14 <= table.byteLength) {
      const segCount = view.getUint16(subOff + 6, false) >> 1;
      const endOff = subOff + 14;
      const startOff = endOff + segCount * 2 + 2;
      const deltaOff = startOff + segCount * 2;
      const rangeOff = deltaOff + segCount * 2;
      if (rangeOff + segCount * 2 > table.byteLength) continue;
      const mapping = new Map();
      for (let seg = 0; seg < segCount; seg++) {
        const endCp = view.getUint16(endOff + seg * 2, false);
        const startCp = view.getUint16(startOff + seg * 2, false);
        const idDelta = view.getInt16(deltaOff + seg * 2, false);
        const roPos = rangeOff + seg * 2;
        const idRangeOffset = view.getUint16(roPos, false);
        if (startCp === 0xffff && endCp === 0xffff) continue;
        for (let cp = startCp; cp <= endCp; cp++) {
          let gid;
          if (idRangeOffset === 0) {
            gid = (cp + idDelta) & 0xffff;
          } else {
            const glyphIdxPos = roPos + idRangeOffset + (cp - startCp) * 2;
            if (glyphIdxPos + 2 > table.byteLength) continue;
            const rawGid = view.getUint16(glyphIdxPos, false);
            gid = rawGid !== 0 ? (rawGid + idDelta) & 0xffff : 0;
          }
          if (gid !== 0) mapping.set(cp, gid);
        }
      }
      if (mapping.size) return mapping;
    } else if (fmt === 6 && subOff + 10 <= table.byteLength) {
      const firstCode = view.getUint16(subOff + 6, false);
      const entryCount = view.getUint16(subOff + 8, false);
      const mapping = new Map();
      for (let i = 0; i < entryCount; i++) {
        const pos = subOff + 10 + i * 2;
        if (pos + 2 > table.byteLength) break;
        const gid = view.getUint16(pos, false);
        if (gid !== 0) mapping.set(firstCode + i, gid);
      }
      if (mapping.size) return mapping;
    } else if (fmt === 0 && subOff + 262 <= table.byteLength) {
      const mapping = new Map();
      for (let cp = 0; cp < 256; cp++) {
        const gid = table[subOff + 6 + cp];
        if (gid !== 0) mapping.set(cp, gid);
      }
      return mapping;
    }
  }
  return new Map();
}

function decodeSimpleGlyph(raw, numContours) {
  if (numContours <= 0 || raw.byteLength < 10 + numContours * 2 + 2) return [];
  const view = new DataView(raw.buffer, raw.byteOffset, raw.byteLength);
  const ends = new Uint16Array(numContours);
  for (let i = 0; i < numContours; i++) ends[i] = view.getUint16(10 + i * 2, false);
  const numPoints = ends[numContours - 1] + 1;
  let pos = 10 + numContours * 2;
  const instrLen = view.getUint16(pos, false);
  pos += 2 + instrLen;

  const flags = new Uint8Array(numPoints);
  let fi = 0;
  while (fi < numPoints) {
    if (pos >= raw.byteLength) throw new Error('Truncated glyph flags.');
    const flag = raw[pos++];
    flags[fi++] = flag;
    if (flag & REPEAT) {
      if (pos >= raw.byteLength) throw new Error('Truncated glyph repeat count.');
      const rep = raw[pos++];
      for (let r = 0; r < rep && fi < numPoints; r++) flags[fi++] = flag;
    }
  }

  const xs = new Int32Array(numPoints);
  let x = 0;
  for (let i = 0; i < numPoints; i++) {
    const flag = flags[i];
    if (flag & X_SHORT) {
      const dx = raw[pos++];
      x += (flag & X_SAME) ? dx : -dx;
    } else if (!(flag & X_SAME)) {
      x += view.getInt16(pos, false);
      pos += 2;
    }
    xs[i] = x;
  }

  const ys = new Int32Array(numPoints);
  let y = 0;
  for (let i = 0; i < numPoints; i++) {
    const flag = flags[i];
    if (flag & Y_SHORT) {
      const dy = raw[pos++];
      y += (flag & Y_SAME) ? dy : -dy;
    } else if (!(flag & Y_SAME)) {
      y += view.getInt16(pos, false);
      pos += 2;
    }
    ys[i] = y;
  }

  const contours = [];
  let start = 0;
  for (let c = 0; c < numContours; c++) {
    const end = ends[c];
    const pts = [];
    for (let i = start; i <= end; i++) {
      pts.push([xs[i], ys[i], Boolean(flags[i] & ON_CURVE)]);
    }
    contours.push(pts);
    start = end + 1;
  }
  return contours;
}

function decodeGlyphRecursive(gid, glyf, offsets, cache, visiting) {
  if (cache.has(gid)) return cache.get(gid);
  if (visiting.has(gid) || gid < 0 || gid + 1 >= offsets.length) return [];
  const start = offsets[gid];
  const end = offsets[gid + 1];
  if (end <= start || end > glyf.byteLength) {
    cache.set(gid, []);
    return [];
  }
  const raw = glyf.subarray(start, end);
  if (raw.byteLength < 10) {
    cache.set(gid, []);
    return [];
  }
  const view = new DataView(raw.buffer, raw.byteOffset, raw.byteLength);
  const numContours = view.getInt16(0, false);
  if (numContours >= 0) {
    const result = decodeSimpleGlyph(raw, numContours);
    cache.set(gid, result);
    return result;
  }

  visiting.add(gid);
  const contours = [];
  let pos = 10;
  while (pos + 4 <= raw.byteLength) {
    const compFlags = view.getUint16(pos, false);
    const compGid = view.getUint16(pos + 2, false);
    pos += 4;
    let arg1, arg2;
    if (compFlags & ARG_1_AND_2_ARE_WORDS) {
      if (compFlags & ARGS_ARE_XY_VALUES) {
        arg1 = view.getInt16(pos, false);
        arg2 = view.getInt16(pos + 2, false);
      } else {
        arg1 = view.getUint16(pos, false);
        arg2 = view.getUint16(pos + 2, false);
      }
      pos += 4;
    } else {
      if (compFlags & ARGS_ARE_XY_VALUES) {
        arg1 = view.getInt8(pos);
        arg2 = view.getInt8(pos + 1);
      } else {
        arg1 = raw[pos];
        arg2 = raw[pos + 1];
      }
      pos += 2;
    }
    let a = 1, b = 0, c = 0, d = 1;
    if (compFlags & WE_HAVE_A_SCALE) {
      const s = view.getInt16(pos, false) / 16384;
      a = s; d = s; pos += 2;
    } else if (compFlags & WE_HAVE_AN_X_AND_Y_SCALE) {
      a = view.getInt16(pos, false) / 16384;
      d = view.getInt16(pos + 2, false) / 16384;
      pos += 4;
    } else if (compFlags & WE_HAVE_A_TWO_BY_TWO) {
      a = view.getInt16(pos, false) / 16384;
      b = view.getInt16(pos + 2, false) / 16384;
      c = view.getInt16(pos + 4, false) / 16384;
      d = view.getInt16(pos + 6, false) / 16384;
      pos += 8;
    }
    const tx = (compFlags & ARGS_ARE_XY_VALUES) ? arg1 : 0;
    const ty = (compFlags & ARGS_ARE_XY_VALUES) ? arg2 : 0;
    const subContours = decodeGlyphRecursive(compGid, glyf, offsets, cache, visiting);
    for (const sub of subContours) {
      contours.push(sub.map(([px, py, on]) => [a * px + c * py + tx, b * px + d * py + ty, on]));
    }
    if (!(compFlags & MORE_COMPONENTS)) break;
  }
  visiting.delete(gid);
  cache.set(gid, contours);
  return contours;
}

export function parseTrueType(bytes) {
  const tables = readTableDirectory(bytes);
  for (const req of ['head', 'maxp', 'hhea', 'hmtx', 'loca', 'glyf']) {
    if (!tables.has(req)) throw new Error(`TrueType font is missing required table ${req}.`);
  }
  const head = tables.get('head');
  const maxp = tables.get('maxp');
  const hhea = tables.get('hhea');
  const hmtx = tables.get('hmtx');
  const loca = tables.get('loca');
  const glyf = tables.get('glyf');
  if (head.byteLength < 54 || maxp.byteLength < 6 || hhea.byteLength < 36) {
    throw new Error('Truncated TrueType header tables.');
  }
  const headV = new DataView(head.buffer, head.byteOffset, head.byteLength);
  const maxpV = new DataView(maxp.buffer, maxp.byteOffset, maxp.byteLength);
  const hheaV = new DataView(hhea.buffer, hhea.byteOffset, hhea.byteLength);
  const hmtxV = new DataView(hmtx.buffer, hmtx.byteOffset, hmtx.byteLength);
  const locaV = new DataView(loca.buffer, loca.byteOffset, loca.byteLength);

  const unitsPerEm = headV.getUint16(18, false);
  if (unitsPerEm <= 0) throw new Error('Invalid unitsPerEm in head table.');
  const indexToLocFormat = headV.getInt16(50, false);
  const numGlyphs = maxpV.getUint16(4, false);
  const numHMetrics = hheaV.getUint16(34, false);

  const offsets = new Uint32Array(numGlyphs + 1);
  if (indexToLocFormat === 0) {
    if (loca.byteLength < (numGlyphs + 1) * 2) throw new Error('Truncated short loca table.');
    for (let i = 0; i <= numGlyphs; i++) offsets[i] = locaV.getUint16(i * 2, false) * 2;
  } else if (indexToLocFormat === 1) {
    if (loca.byteLength < (numGlyphs + 1) * 4) throw new Error('Truncated long loca table.');
    for (let i = 0; i <= numGlyphs; i++) offsets[i] = locaV.getUint32(i * 4, false);
  } else {
    throw new Error(`Unsupported indexToLocFormat: ${indexToLocFormat}`);
  }

  const advances = new Uint16Array(numGlyphs);
  let lastAdv = 0;
  for (let gid = 0; gid < numGlyphs; gid++) {
    const metricIdx = Math.min(gid, Math.max(numHMetrics - 1, 0));
    const pos = metricIdx * 4;
    if (pos + 2 <= hmtx.byteLength) lastAdv = hmtxV.getUint16(pos, false);
    advances[gid] = lastAdv;
  }

  const cache = new Map();
  const contoursByGid = new Array(numGlyphs);
  for (let gid = 0; gid < numGlyphs; gid++) {
    contoursByGid[gid] = decodeGlyphRecursive(gid, glyf, offsets, cache, new Set());
  }
  const cmap = tables.has('cmap') ? parseCmap(tables.get('cmap')) : new Map();
  return { unitsPerEm, numGlyphs, advances, cmap, contoursByGid };
}

export function sampleContours(contours, unitsPerEm = 1000, step = 10.0) {
  const scale = 1000.0 / unitsPerEm;
  const pts = [];
  for (const rawContour of contours) {
    if (!rawContour.length) continue;
    const contour = rawContour.map(([x, y, on]) => [x * scale, y * scale, on]);
    const explicit = [];
    const n = contour.length;
    for (let i = 0; i < n; i++) {
      const p = contour[i];
      const q = contour[(i + 1) % n];
      explicit.push(p);
      if (!p[2] && !q[2]) explicit.push([(p[0] + q[0]) * 0.5, (p[1] + q[1]) * 0.5, true]);
    }
    let firstOn = explicit.findIndex((pt) => pt[2]);
    if (firstOn < 0) {
      const p0 = explicit[explicit.length - 1];
      const p1 = explicit[0];
      explicit.unshift([(p0[0] + p1[0]) * 0.5, (p0[1] + p1[1]) * 0.5, true]);
      firstOn = 0;
    }
    const ring = explicit.slice(firstOn).concat(explicit.slice(0, firstOn));
    const m = ring.length;
    let i = 0;
    while (i < m) {
      const p0 = ring[i];
      const p1 = ring[(i + 1) % m];
      if (p1[2]) {
        const dx = p1[0] - p0[0];
        const dy = p1[1] - p0[1];
        const k = Math.max(1, Math.ceil(Math.hypot(dx, dy) / step));
        const invK = 1 / k;
        for (let s = 0; s < k; s++) {
          const t = s * invK;
          pts.push(p0[0] + dx * t, p0[1] + dy * t);
        }
        i += 1;
      } else {
        const p2 = ring[(i + 2) % m];
        const approxLen = Math.hypot(p1[0] - p0[0], p1[1] - p0[1]) + Math.hypot(p2[0] - p1[0], p2[1] - p1[1]);
        const k = Math.max(2, Math.ceil(approxLen / step));
        const invK = 1 / k;
        for (let s = 0; s < k; s++) {
          const t = s * invK;
          const u = 1 - t;
          const uu = u * u;
          const twoUt = 2 * u * t;
          const tt = t * t;
          pts.push(
            uu * p0[0] + twoUt * p1[0] + tt * p2[0],
            uu * p0[1] + twoUt * p1[1] + tt * p2[1],
          );
        }
        i += 2;
      }
    }
  }
  return new Float64Array(pts);
}

function computeBbox(flat) {
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (let i = 0; i < flat.length; i += 2) {
    const x = flat[i], y = flat[i + 1];
    if (x < minX) minX = x;
    if (x > maxX) maxX = x;
    if (y < minY) minY = y;
    if (y > maxY) maxY = y;
  }
  return [minX, minY, maxX, maxY];
}

export function buildGlyphGeometry(contours, unitsPerEm = 1000, coarseStep = 40.0, fineStep = 12.0) {
  const fine = sampleContours(contours, unitsPerEm, fineStep);
  if (!fine.length) return null;
  const coarse = sampleContours(contours, unitsPerEm, coarseStep);
  return {
    contourCount: contours.length,
    bbox: computeBbox(fine),
    coarse,
    fine,
  };
}

export function geometryFromPoints(points, contourCount = 0) {
  const n = points.length;
  if (!n) throw new Error('Empty glyph point list.');
  const fine = new Float64Array(n * 2);
  for (let i = 0; i < n; i++) {
    fine[i * 2] = Number(points[i][0]);
    fine[i * 2 + 1] = Number(points[i][1]);
  }
  const stride = Math.max(1, Math.floor(n / 36));
  const coarseCount = Math.ceil(n / stride);
  const coarse = new Float64Array(coarseCount * 2);
  for (let i = 0, ci = 0; i < n; i += stride, ci++) {
    coarse[ci * 2] = fine[i * 2];
    coarse[ci * 2 + 1] = fine[i * 2 + 1];
  }
  return {
    contourCount,
    bbox: computeBbox(fine),
    coarse,
    fine,
  };
}

function directedDistances(a, b) {
  const na = a.length >> 1;
  const nb = b.length >> 1;
  let total = 0;
  let worst = 0;
  for (let i = 0; i < a.length; i += 2) {
    const ax = a[i], ay = a[i + 1];
    let bestSq = 1e18;
    for (let j = 0; j < b.length; j += 2) {
      const dx = ax - b[j];
      const dy = ay - b[j + 1];
      const d2 = dx * dx + dy * dy;
      if (d2 < bestSq) bestSq = d2;
    }
    const d = Math.sqrt(bestSq);
    total += d;
    if (d > worst) worst = d;
  }
  return [total / na, worst];
}

export function chamferAndHausdorff(a, b) {
  if (!a.length || !b.length) return [1e6, 1e6];
  const [mab, hab] = directedDistances(a, b);
  const [mba, hba] = directedDistances(b, a);
  return [0.5 * (mab + mba), Math.max(hab, hba)];
}

function bboxLowerBound(b1, b2) {
  return Math.max(
    Math.abs(b1[0] - b2[0]),
    Math.abs(b1[1] - b2[1]),
    Math.abs(b1[2] - b2[2]),
    Math.abs(b1[3] - b2[3]),
  );
}

export function hungarianRectangular(cost) {
  const nRows = cost.length;
  if (!nRows) return [];
  const nCols = cost[0].length;
  if (nRows > nCols) throw new Error('Hungarian rectangular solver requires rows <= cols.');
  const u = new Float64Array(nRows + 1);
  const v = new Float64Array(nCols + 1);
  const p = new Int32Array(nCols + 1);
  const way = new Int32Array(nCols + 1);

  for (let i = 1; i <= nRows; i++) {
    p[0] = i;
    let j0 = 0;
    const minv = new Float64Array(nCols + 1).fill(Infinity);
    const used = new Uint8Array(nCols + 1);
    while (true) {
      used[j0] = 1;
      const i0 = p[j0];
      let delta = Infinity;
      let j1 = 0;
      const rowI0 = cost[i0 - 1];
      const uI0 = u[i0];
      for (let j = 1; j <= nCols; j++) {
        if (!used[j]) {
          const cur = rowI0[j - 1] - uI0 - v[j];
          if (cur < minv[j]) {
            minv[j] = cur;
            way[j] = j0;
          }
          if (minv[j] < delta) {
            delta = minv[j];
            j1 = j;
          }
        }
      }
      for (let j = 0; j <= nCols; j++) {
        if (used[j]) {
          u[p[j]] += delta;
          v[j] -= delta;
        } else {
          minv[j] -= delta;
        }
      }
      j0 = j1;
      if (p[j0] === 0) break;
    }
    while (true) {
      const j1 = way[j0];
      p[j0] = p[j1];
      j0 = j1;
      if (j0 === 0) break;
    }
  }

  const assignment = new Int32Array(nRows).fill(-1);
  for (let j = 1; j <= nCols; j++) {
    if (p[j] > 0) assignment[p[j] - 1] = j - 1;
  }
  return Array.from(assignment);
}

export function matchGlyphsToAtlas(
  observed,
  atlas,
  { maxChamfer = 6.5, minMargin = 2.5, minRatio = 1.6, topKFine = 5 } = {},
) {
  const keys = [...observed.keys()].sort((a, b) => a - b);
  const chars = [...atlas.keys()].sort();
  if (!keys.length || !chars.length) return new Map();

  const nObs = keys.length;
  const nRef = chars.length;
  const refGeos = chars.map((ch) => atlas.get(ch));
  const costMatrix = new Array(nObs);
  const fineCache = new Array(nObs);

  for (let rowIdx = 0; rowIdx < nObs; rowIdx++) {
    const obsGeo = observed.get(keys[rowIdx]);
    const row = new Float64Array(nRef);
    const coarseScores = new Array(nRef);
    for (let j = 0; j < nRef; j++) {
      const refGeo = refGeos[j];
      const bbDiff = bboxLowerBound(obsGeo.bbox, refGeo.bbox);
      const cDist = bbDiff > 45.0 ? 40.0 + bbDiff : chamferAndHausdorff(obsGeo.coarse, refGeo.coarse)[0];
      row[j] = cDist;
      coarseScores[j] = [cDist, j];
    }
    coarseScores.sort((a, b) => a[0] - b[0]);

    const fineForRow = new Map();
    const limit = Math.min(topKFine, nRef);
    for (let k = 0; k < limit; k++) {
      const j = coarseScores[k][1];
      const [chDist, hDist] = chamferAndHausdorff(obsGeo.fine, refGeos[j].fine);
      row[j] = chDist;
      fineForRow.set(j, [chDist, hDist]);
    }
    costMatrix[rowIdx] = row;
    fineCache[rowIdx] = fineForRow;
  }

  let assignedCols;
  if (nObs <= nRef) {
    assignedCols = hungarianRectangular(costMatrix);
  } else {
    assignedCols = costMatrix.map((row) => {
      let bestJ = 0, bestV = Infinity;
      for (let j = 0; j < nRef; j++) if (row[j] < bestV) { bestV = row[j]; bestJ = j; }
      return bestJ;
    });
  }

  const results = new Map();
  for (let rowIdx = 0; rowIdx < nObs; rowIdx++) {
    const key = keys[rowIdx];
    const obsGeo = observed.get(key);
    const chosenJ = assignedCols[rowIdx];
    const chosenCh = chars[chosenJ];
    const [bestChamfer, bestHausdorff] = fineCache[rowIdx].has(chosenJ)
      ? fineCache[rowIdx].get(chosenJ)
      : chamferAndHausdorff(obsGeo.fine, refGeos[chosenJ].fine);

    const alts = [];
    for (let j = 0; j < nRef; j++) {
      if (j !== chosenJ) alts.push([costMatrix[rowIdx][j], j]);
    }
    alts.sort((a, b) => a[0] - b[0]);
    let secondChamfer = 1e6;
    let secondCh = '';
    for (let k = 0; k < Math.min(2, alts.length); k++) {
      const altJ = alts[k][1];
      const dAlt = fineCache[rowIdx].has(altJ)
        ? fineCache[rowIdx].get(altJ)[0]
        : chamferAndHausdorff(obsGeo.fine, refGeos[altJ].fine)[0];
      if (dAlt < secondChamfer) {
        secondChamfer = dAlt;
        secondCh = chars[altJ];
      }
    }

    const margin = secondChamfer - bestChamfer;
    const ratio = secondChamfer / Math.max(bestChamfer, 0.05);
    const accepted = bestChamfer <= maxChamfer && margin >= minMargin && ratio >= minRatio;
    results.set(key, {
      char: chosenCh,
      chamfer: Math.round(bestChamfer * 1000) / 1000,
      hausdorff: Math.round(bestHausdorff * 1000) / 1000,
      secondChar: secondCh,
      secondChamfer: Math.round(secondChamfer * 1000) / 1000,
      margin: Math.round(margin * 1000) / 1000,
      accepted,
    });
  }
  return results;
}

let cachedStyles = null;

export function loadDefaultAtlas() {
  if (cachedStyles) return cachedStyles;
  const styles = new Map();
  for (const [styleName, styleBody] of Object.entries(ATLAS_DATA.styles)) {
    const glyphs = new Map();
    for (const [ch, entry] of Object.entries(styleBody.glyphs)) {
      glyphs.set(ch, geometryFromPoints(entry.points, Number(entry.contours || 0)));
    }
    styles.set(styleName, glyphs);
  }
  cachedStyles = styles;
  return styles;
}

export function matchAgainstStyles(observed, styles = loadDefaultAtlas(), opts = {}) {
  let bestStyle = '';
  let bestMatches = new Map();
  let bestScore = Infinity;
  for (const [styleName, glyphAtlas] of styles.entries()) {
    const matches = matchGlyphsToAtlas(observed, glyphAtlas, opts);
    if (!matches.size) continue;
    let sum = 0;
    for (const m of matches.values()) sum += m.chamfer;
    const meanDist = sum / matches.size;
    if (meanDist < bestScore) {
      bestScore = meanDist;
      bestStyle = styleName;
      bestMatches = matches;
    }
  }
  return [bestStyle, bestMatches];
}
