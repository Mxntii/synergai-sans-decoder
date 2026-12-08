// Pure-JS PDF content stream parser and geometric text reconstructor.
// Exact zero-dependency port of decoder/pdf_stream.py:
// Discards invisible Tr == 3 decoys/notices, maps visible cipher GIDs via TrueType contour matching,
// decodes fallback WinAnsi Type1 fonts, and reconstructs multi-column lines & spaces geometrically.

import { PdfDocument } from './pdf-objects.mjs';
import { buildGlyphGeometry, loadDefaultAtlas, matchAgainstStyles, parseTrueType } from './ttf-contours.mjs';

const CP1252_EXTRA = {
  0x80: '\u20AC', 0x82: '\u201A', 0x83: '\u0192', 0x84: '\u201E', 0x85: '\u2026',
  0x86: '\u2020', 0x87: '\u2021', 0x88: '\u02C6', 0x89: '\u2030', 0x8A: '\u0160',
  0x8B: '\u2039', 0x8C: '\u0152', 0x8E: '\u017D', 0x91: '\u2018', 0x92: '\u2019',
  0x93: '\u201C', 0x94: '\u201D', 0x95: '\u2022', 0x96: '\u2013', 0x97: '\u2014',
  0x98: '\u02DC', 0x99: '\u2122', 0x9A: '\u0161', 0x9B: '\u203A', 0x9C: '\u0153',
  0x9E: '\u017E', 0x9F: '\u0178',
};

function decodeWinAnsiByte(code) {
  return CP1252_EXTRA[code] ?? String.fromCharCode(code);
}

function isWs(b) {
  return b === 0 || b === 9 || b === 10 || b === 12 || b === 13 || b === 32;
}

function isDelim(b) {
  return b === 40 || b === 41 || b === 60 || b === 62 || b === 91 || b === 93 || b === 123 || b === 125 || b === 47 || b === 37;
}

function tokenizePdfStream(stream) {
  const tokens = [];
  const n = stream.byteLength;
  let pos = 0;
  while (pos < n) {
    const c = stream[pos];
    if (isWs(c)) { pos++; continue; }
    if (c === 37) {
      while (pos < n && stream[pos] !== 10 && stream[pos] !== 13) pos++;
      continue;
    }
    if (c === 91) { tokens.push(['array_start', '[']); pos++; continue; }
    if (c === 93) { tokens.push(['array_end', ']']); pos++; continue; }
    if (c === 60 && stream[pos + 1] === 60) { tokens.push(['dict_start', '<<']); pos += 2; continue; }
    if (c === 62 && stream[pos + 1] === 62) { tokens.push(['dict_end', '>>']); pos += 2; continue; }
    if (c === 47) {
      pos++;
      let name = '';
      while (pos < n && !isWs(stream[pos]) && !isDelim(stream[pos])) name += String.fromCharCode(stream[pos++]);
      tokens.push(['name', name]);
      continue;
    }
    if (c === 60) {
      pos++;
      let hex = '';
      while (pos < n && stream[pos] !== 62) {
        const h = stream[pos++];
        if (!isWs(h)) hex += String.fromCharCode(h);
      }
      if (pos < n && stream[pos] === 62) pos++;
      if (hex.length & 1) hex += '0';
      const out = new Uint8Array(hex.length >> 1);
      for (let i = 0; i < out.length; i++) out[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16) || 0;
      tokens.push(['bytes', out]);
      continue;
    }
    if (c === 40) {
      pos++;
      const out = [];
      let depth = 1;
      while (pos < n && depth > 0) {
        const ch = stream[pos++];
        if (ch === 92 && pos < n) {
          const nxt = stream[pos++];
          if (nxt === 110) out.push(10);
          else if (nxt === 114) out.push(13);
          else if (nxt === 116) out.push(9);
          else if (nxt === 98) out.push(8);
          else if (nxt === 102) out.push(12);
          else if (nxt === 40 || nxt === 41 || nxt === 92) out.push(nxt);
          else if (nxt === 10 || nxt === 13) { if (nxt === 13 && pos < n && stream[pos] === 10) pos++; }
          else if (nxt >= 48 && nxt <= 55) {
            let oct = nxt - 48;
            for (let k = 0; k < 2 && pos < n && stream[pos] >= 48 && stream[pos] <= 55; k++) {
              oct = (oct << 3) | (stream[pos++] - 48);
            }
            out.push(oct & 0xff);
          } else out.push(nxt);
        } else if (ch === 40) { depth++; out.push(ch); }
        else if (ch === 41) { depth--; if (depth > 0) out.push(ch); }
        else out.push(ch);
      }
      tokens.push(['bytes', new Uint8Array(out)]);
      continue;
    }
    const start = pos;
    while (pos < n && !isWs(stream[pos]) && !isDelim(stream[pos])) pos++;
    if (pos === start) { pos++; continue; }
    let w = '';
    for (let k = start; k < pos; k++) w += String.fromCharCode(stream[k]);
    const b0 = stream[start];
    if ((b0 >= 48 && b0 <= 57) || b0 === 43 || b0 === 45 || b0 === 46) {
      const num = Number(w);
      if (!Number.isNaN(num)) { tokens.push(['num', num]); continue; }
    }
    tokens.push(['op', w]);
  }
  return tokens;
}

function matMul(m1, m2) {
  return [
    m1[0] * m2[0] + m1[1] * m2[2],
    m1[0] * m2[1] + m1[1] * m2[3],
    m1[2] * m2[0] + m1[3] * m2[2],
    m1[2] * m2[1] + m1[3] * m2[3],
    m1[4] * m2[0] + m1[5] * m2[2] + m2[4],
    m1[4] * m2[1] + m1[5] * m2[3] + m2[5],
  ];
}

function splitLineSegments(lineGlyphs, baselineH, angle) {
  if (!lineGlyphs.length) return [];
  const segments = [[lineGlyphs[0]]];
  for (let i = 1; i < lineGlyphs.length; i++) {
    const g = lineGlyphs[i];
    const prev = segments[segments.length - 1][segments[segments.length - 1].length - 1];
    const gap = g.s - (prev.s + prev.adv);
    const refAdv = Math.min(prev.adv, g.adv);
    if (refAdv > 0 && gap > Math.max(3.5 * refAdv, 22.0)) segments.push([g]);
    else segments[segments.length - 1].push(g);
  }
  const out = [];
  for (const seg of segments) {
    let text = '';
    let prevG = null;
    for (const g of seg) {
      if (prevG !== null) {
        const gap = g.s - (prevG.s + prevG.adv);
        const refAdv = Math.min(prevG.adv, g.adv);
        if (refAdv > 0 && gap > 0.32 * refAdv) text += ' ';
      }
      text += g.char;
      prevG = g;
    }
    if (text) {
      const first = seg[0];
      const last = seg[seg.length - 1];
      const sizes = seg.map((g) => g.size).sort((a, b) => a - b);
      const medSize = sizes[sizes.length >> 1];
      out.push({
        text,
        sMin: first.s,
        sMax: last.s + last.adv,
        h: baselineH,
        x: Math.round(first.x * 1000) / 1000,
        y: Math.round(first.y * 1000) / 1000,
        size: Math.round(medSize * 100) / 100,
        angleBucket: angle,
      });
    }
  }
  return out;
}

function findVerticalGutter(rows, minGutter = 14.0, minDualRows = 3) {
  if (rows.length < minDualRows) return null;
  const intervals = [];
  for (const row of rows) for (const seg of row) intervals.push([seg.sMin, seg.sMax]);
  if (intervals.length < 2 * minDualRows) return null;
  intervals.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const merged = [];
  for (const [lo, hi] of intervals) {
    if (!merged.length || lo > merged[merged.length - 1][1]) merged.push([lo, hi]);
    else merged[merged.length - 1][1] = Math.max(merged[merged.length - 1][1], hi);
  }
  if (merged.length < 2) return null;
  let bestSplit = null;
  let bestWidth = 0;
  for (let idx = 0; idx < merged.length - 1; idx++) {
    const gapWidth = merged[idx + 1][0] - merged[idx][1];
    if (gapWidth < minGutter) continue;
    const splitS = 0.5 * (merged[idx][1] + merged[idx + 1][0]);
    let dualRows = 0;
    for (const row of rows) {
      if (row.some((s) => s.sMax <= splitS) && row.some((s) => s.sMin >= splitS)) dualRows++;
    }
    if (dualRows >= minDualRows && gapWidth > bestWidth) {
      bestWidth = gapWidth;
      bestSplit = splitS;
    }
  }
  return bestSplit;
}

function orderRowsXyCut(rows) {
  if (!rows.length) return [];
  const emitRow = (row) => ({
    text: row.map((s) => s.text).join(' '),
    x: row[0].x,
    y: row[0].y,
    size: row[0].size,
    angle: row[0].angleBucket,
  });

  const splitS = findVerticalGutter(rows);
  if (splitS !== null) {
    const dualIndices = [];
    for (let i = 0; i < rows.length; i++) {
      if (rows[i].some((s) => s.sMax <= splitS) && rows[i].some((s) => s.sMin >= splitS)) dualIndices.push(i);
    }
    if (dualIndices.length) {
      const firstDual = dualIndices[0];
      const lastDual = dualIndices[dualIndices.length - 1];
      const gaps = [];
      for (let k = firstDual; k < lastDual; k++) {
        const g = rows[k][0].h - rows[k + 1][0].h;
        if (g > 0) gaps.push(g);
      }
      gaps.sort((a, b) => a - b);
      const medGap = gaps.length ? gaps[gaps.length >> 1] : 16.0;
      const spanSizes = [];
      for (let k = firstDual; k <= lastDual; k++) for (const s of rows[k]) spanSizes.push(s.size);
      spanSizes.sort((a, b) => a - b);
      const medSize = spanSizes[spanSizes.length >> 1];

      let bandStart = firstDual;
      while (bandStart > 0) {
        const prevRow = rows[bandStart - 1];
        const curRow = rows[bandStart];
        const vgap = prevRow[0].h - curRow[0].h;
        if (vgap > 1.7 * medGap || prevRow[0].size > 1.15 * medSize) break;
        bandStart--;
      }
      let bandEnd = lastDual + 1;
      while (bandEnd < rows.length) {
        const prevRow = rows[bandEnd - 1];
        const nextRow = rows[bandEnd];
        const vgap = prevRow[0].h - nextRow[0].h;
        if (vgap > 1.7 * medGap || nextRow[0].size < 0.92 * medSize) break;
        bandEnd++;
      }
      if (bandStart > 0 || bandEnd < rows.length) {
        return [
          ...orderRowsXyCut(rows.slice(0, bandStart)),
          ...orderRowsXyCut(rows.slice(bandStart, bandEnd)),
          ...orderRowsXyCut(rows.slice(bandEnd)),
        ];
      }
    }
    const leftRows = rows.map((r) => r.filter((s) => s.sMax <= splitS)).filter((r) => r.length);
    const rightRows = rows.map((r) => r.filter((s) => s.sMin >= splitS)).filter((r) => r.length);
    return [...orderRowsXyCut(leftRows), ...orderRowsXyCut(rightRows)];
  }

  const linesOut = [];
  let i = 0;
  while (i < rows.length) {
    let bandEnd = null;
    if (rows.length - i >= 3) {
      for (let j = rows.length; j > i + 2; j--) {
        if (findVerticalGutter(rows.slice(i, j)) !== null) {
          bandEnd = j;
          break;
        }
      }
    }
    if (bandEnd !== null) {
      linesOut.push(...orderRowsXyCut(rows.slice(i, bandEnd)));
      i = bandEnd;
    } else {
      linesOut.push(emitRow(rows[i]));
      i++;
    }
  }
  return linesOut;
}

function reconstructLines(glyphs) {
  if (!glyphs.length) return [];
  const byAngle = new Map();
  for (const g of glyphs) {
    let arr = byAngle.get(g.angleBucket);
    if (!arr) { arr = []; byAngle.set(g.angleBucket, arr); }
    arr.push(g);
  }
  const angles = [...byAngle.keys()].sort((a, b) => (a === 0 ? -1 : b === 0 ? 1 : a - b));
  const allLines = [];
  for (const angle of angles) {
    const group = byAngle.get(angle);
    group.sort((a, b) => (b.h - a.h) || (a.s - b.s));
    const clusters = [];
    const clusterHs = [];
    const clusterSizes = [];
    for (const g of group) {
      let placed = false;
      for (let idx = clusters.length - 1; idx >= Math.max(0, clusters.length - 6); idx--) {
        const tol = Math.max(1.8, 0.35 * Math.min(g.size, clusterSizes[idx]));
        if (Math.abs(g.h - clusterHs[idx]) <= tol) {
          clusters[idx].push(g);
          clusterHs[idx] += (g.h - clusterHs[idx]) / clusters[idx].length;
          placed = true;
          break;
        }
      }
      if (!placed) {
        clusters.push([g]);
        clusterHs.push(g.h);
        clusterSizes.push(g.size);
      }
    }
    const order = clusters.map((_, i) => i).sort((a, b) => clusterHs[b] - clusterHs[a]);
    const rows = [];
    for (const idx of order) {
      const lg = clusters[idx].slice().sort((a, b) => a.s - b.s);
      const segs = splitLineSegments(lg, clusterHs[idx], angle);
      if (segs.length) rows.push(segs);
    }
    allLines.push(...orderRowsXyCut(rows));
  }
  return allLines;
}

export async function decodePdfDocument(pdfBytes, styles = loadDefaultAtlas()) {
  const doc = new PdfDocument(pdfBytes);
  await doc.init();
  const pages = await doc.getPages();
  const fontCache = new Map();
  const fontReports = {};
  const decodedPages = [];

  for (let pageIdx = 0; pageIdx < pages.length; pageIdx++) {
    const page = pages[pageIdx];
    const pageFonts = await doc.getPageFonts(page.resources);
    const resFonts = new Map();

    for (const [resName, fMeta] of pageFonts.entries()) {
      const cacheKey = fMeta.xref >= 0 ? `xref:${fMeta.xref}` : `inline:${pageIdx}:${resName}`;
      if (!fontCache.has(cacheKey)) {
        if (fMeta.fontFile2 && (fMeta.subtype === 'Type0' || fMeta.subtype === 'TrueType' || fMeta.subtype === 'CIDFontType2')) {
          try {
            const tt = parseTrueType(fMeta.fontFile2);
            const observed = new Map();
            const advEm = new Map();
            for (let gid = 1; gid < tt.numGlyphs; gid++) {
              advEm.set(gid, tt.advances[gid] / tt.unitsPerEm);
              const geo = buildGlyphGeometry(tt.contoursByGid[gid], tt.unitsPerEm);
              if (geo) observed.set(gid, geo);
            }
            const [styleName, matches] = matchAgainstStyles(observed, styles);
            const gidMap = new Map();
            const acceptedMap = new Map();
            let acceptedCount = 0;
            let maxChamfer = 0;
            let maxHausdorff = 0;
            let minSecond = Infinity;
            let minMargin = Infinity;
            const gidReport = {};
            for (const [gid, m] of [...matches.entries()].sort((a, b) => a[0] - b[0])) {
              gidMap.set(gid, m.char);
              acceptedMap.set(gid, m.accepted);
              if (m.accepted) acceptedCount++;
              if (m.chamfer > maxChamfer) maxChamfer = m.chamfer;
              if (m.hausdorff > maxHausdorff) maxHausdorff = m.hausdorff;
              if (m.secondChamfer < minSecond) minSecond = m.secondChamfer;
              if (m.margin < minMargin) minMargin = m.margin;
              gidReport[String(gid)] = {
                char: m.char,
                chamfer: m.chamfer,
                hausdorff: m.hausdorff,
                second_char: m.secondChar,
                second_chamfer: m.secondChamfer,
                accepted: m.accepted,
              };
            }
            fontCache.set(cacheKey, {
              kind: 'cipher',
              baseFont: fMeta.baseFont,
              encoding: fMeta.encoding,
              style: styleName,
              gidMap,
              acceptedMap,
              advEm,
            });
            fontReports[`xref:${fMeta.xref}:${fMeta.baseFont}`] = {
              xref: fMeta.xref,
              basefont: fMeta.baseFont,
              encoding: fMeta.encoding,
              detected_style: styleName,
              total_inked_glyphs: matches.size,
              accepted_glyphs: acceptedCount,
              max_chamfer: maxChamfer,
              max_hausdorff: maxHausdorff,
              min_second_chamfer: matches.size ? minSecond : 0,
              min_margin: matches.size ? minMargin : 0,
              gid_map: gidReport,
            };
          } catch {
            fontCache.set(cacheKey, { kind: 'fallback', baseFont: fMeta.baseFont, encoding: fMeta.encoding, advEmDefault: 0.6 });
          }
        } else {
          fontCache.set(cacheKey, { kind: 'fallback', baseFont: fMeta.baseFont, encoding: fMeta.encoding, advEmDefault: 0.6 });
        }
      }
      resFonts.set(resName, fontCache.get(cacheKey));
    }

    const streamBytes = await doc.getPageContentBytes(page.dict);
    const tokens = tokenizePdfStream(streamBytes);

    let ctm = [1, 0, 0, 1, 0, 0];
    const ctmStack = [];
    let tm = [1, 0, 0, 1, 0, 0];
    let tlm = [1, 0, 0, 1, 0, 0];
    let tl = 0;
    let tr = 0;
    let curFontName = '';
    let curFontSize = 0;
    let inText = false;

    const operands = [];
    let inArray = false;
    let arrayItems = [];
    const placedGlyphs = [];
    let invisibleCount = 0;
    let fallbackCount = 0;
    let unacceptedCount = 0;

    const emitString = (raw) => {
      const fontInfo = resFonts.get(curFontName);
      if (!fontInfo) return;
      const isIdH = fontInfo.kind === 'cipher' && fontInfo.encoding === 'Identity-H';
      if (tr === 3) {
        invisibleCount += isIdH ? (raw.byteLength >> 1) : raw.byteLength;
        return;
      }
      const codes = [];
      if (isIdH) {
        for (let k = 0; k + 1 < raw.byteLength; k += 2) codes.push((raw[k] << 8) | raw[k + 1]);
      } else {
        for (let k = 0; k < raw.byteLength; k++) codes.push(raw[k]);
      }

      const isIdCtm = ctm[0] === 1 && ctm[1] === 0 && ctm[2] === 0 && ctm[3] === 1 && ctm[4] === 0 && ctm[5] === 0;
      const m = isIdCtm ? tm : matMul(tm, ctm);
      const [a, b, c, d, tx, ty] = m;
      let ux, uy, vx, vy, hscale, vscale, angleBucket;
      if (b === 0 && c === 0 && a > 0 && d > 0) {
        ux = 1; uy = 0; vx = 0; vy = 1;
        hscale = a; vscale = d; angleBucket = 0;
      } else {
        vscale = Math.hypot(c, d);
        hscale = Math.hypot(a, b);
        if (vscale <= 1e-9 || hscale <= 1e-9) return;
        ux = d / vscale; uy = -c / vscale;
        vx = c / vscale; vy = d / vscale;
        const deg = (Math.atan2(uy, ux) * 180) / Math.PI;
        angleBucket = ((Math.round(deg / 5) * 5) % 360 + 360) % 360;
        if (angleBucket > 180) angleBucket -= 360;
      }
      const effSize = curFontSize * vscale;
      const baseS = tx * ux + ty * uy;
      let cursorS = baseS;
      const baselineH = tx * vx + ty * vy;
      const isCipherFont = fontInfo.kind === 'cipher';

      for (const code of codes) {
        let ch, localAdv, adv, accepted, isCipher;
        if (isCipherFont) {
          ch = fontInfo.gidMap.get(code);
          localAdv = (fontInfo.advEm.get(code) ?? 0.6) * curFontSize;
          adv = localAdv * hscale;
          if (ch === undefined) {
            cursorS += adv;
            tm = [tm[0], tm[1], tm[2], tm[3], tm[4] + localAdv * tm[0], tm[5] + localAdv * tm[1]];
            continue;
          }
          accepted = Boolean(fontInfo.acceptedMap.get(code));
          if (!accepted) { unacceptedCount++; ch = '\uFFFD'; }
          isCipher = true;
        } else {
          ch = decodeWinAnsiByte(code);
          localAdv = fontInfo.advEmDefault * curFontSize;
          adv = localAdv * hscale;
          accepted = true;
          isCipher = false;
          if (ch.trim()) fallbackCount++;
          else {
            cursorS += adv;
            tm = [tm[0], tm[1], tm[2], tm[3], tm[4] + localAdv * tm[0], tm[5] + localAdv * tm[1]];
            continue;
          }
        }
        const ds = cursorS - baseS;
        placedGlyphs.push({
          char: ch,
          x: tx + ux * ds,
          y: ty + uy * ds,
          s: cursorS,
          h: baselineH,
          adv,
          size: effSize,
          angleBucket,
          sourceFont: curFontName,
          isCipher,
          accepted,
        });
        cursorS += adv;
        tm = [tm[0], tm[1], tm[2], tm[3], tm[4] + localAdv * tm[0], tm[5] + localAdv * tm[1]];
      }
    };

    for (const [kind, val] of tokens) {
      if (kind === 'array_start') { inArray = true; arrayItems = []; continue; }
      if (kind === 'array_end') { inArray = false; operands.push(['array', arrayItems]); arrayItems = []; continue; }
      if (inArray) { arrayItems.push([kind, val]); continue; }
      if (kind !== 'op') { operands.push([kind, val]); continue; }

      if (val === 'q') ctmStack.push(ctm);
      else if (val === 'Q') { if (ctmStack.length) ctm = ctmStack.pop(); }
      else if (val === 'cm' && operands.length >= 6) {
        const nums = operands.slice(-6).map((x) => Number(x[1]));
        ctm = matMul(nums, ctm);
      } else if (val === 'BT') {
        inText = true; tm = [1, 0, 0, 1, 0, 0]; tlm = tm;
      } else if (val === 'ET') {
        inText = false;
      } else if (val === 'Tf' && operands.length >= 2) {
        curFontName = String(operands[operands.length - 2][1]);
        curFontSize = Number(operands[operands.length - 1][1]);
      } else if (val === 'Tr' && operands.length) {
        tr = Math.trunc(Number(operands[operands.length - 1][1]));
      } else if (val === 'TL' && operands.length) {
        tl = Number(operands[operands.length - 1][1]);
      } else if (val === 'Tm' && operands.length >= 6) {
        tm = operands.slice(-6).map((x) => Number(x[1]));
        tlm = tm;
      } else if ((val === 'Td' || val === 'TD') && operands.length >= 2) {
        const dx = Number(operands[operands.length - 2][1]);
        const dy = Number(operands[operands.length - 1][1]);
        if (val === 'TD') tl = -dy;
        tlm = matMul([1, 0, 0, 1, dx, dy], tlm);
        tm = tlm;
      } else if (val === 'T*') {
        tlm = matMul([1, 0, 0, 1, 0, -tl], tlm);
        tm = tlm;
      } else if (val === 'Tj' && inText && operands.length && operands[operands.length - 1][0] === 'bytes') {
        emitString(operands[operands.length - 1][1]);
      } else if (val === "'" && inText && operands.length && operands[operands.length - 1][0] === 'bytes') {
        tlm = matMul([1, 0, 0, 1, 0, -tl], tlm); tm = tlm;
        emitString(operands[operands.length - 1][1]);
      } else if (val === '"' && inText && operands.length >= 3 && operands[operands.length - 1][0] === 'bytes') {
        tlm = matMul([1, 0, 0, 1, 0, -tl], tlm); tm = tlm;
        emitString(operands[operands.length - 1][1]);
      } else if (val === 'TJ' && inText && operands.length && operands[operands.length - 1][0] === 'array') {
        for (const [ik, iv] of operands[operands.length - 1][1]) {
          if (ik === 'bytes') emitString(iv);
          else if (ik === 'num') {
            const shift = -(Number(iv) / 1000.0) * curFontSize;
            tm = matMul([1, 0, 0, 1, shift, 0], tm);
          }
        }
      }
      operands.length = 0;
    }

    const lines = reconstructLines(placedGlyphs);
    const mb = Array.isArray(page.mediaBox) && page.mediaBox.length >= 4 ? page.mediaBox.map(Number) : [0, 0, 612, 792];
    decodedPages.push({
      page: pageIdx + 1,
      width_pt: Math.round(Math.abs(mb[2] - mb[0]) * 100) / 100,
      height_pt: Math.round(Math.abs(mb[3] - mb[1]) * 100) / 100,
      lines,
      text: lines.map((l) => l.text).join('\n'),
      visibleGlyphCount: placedGlyphs.length,
      invisibleGlyphCount: invisibleCount,
      fallbackGlyphCount: fallbackCount,
      unacceptedGlyphCount: unacceptedCount,
    });
  }

  return { pages: decodedPages, fontReports };
}
