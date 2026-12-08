// SansDecoder by SynergAI (pure-JS browser & Node engine).
// Zero OCR, zero network access, zero chrome.* coupling so both the Chrome extension
// and standalone benchmark web pages can run the exact same decoder directly.

import { fromBase64 } from '../downloads.mjs';
import { createBenchmarkReceipt, nowMs } from '../telemetry.mjs';
import { decodePdfDocument } from './pdf-stream.mjs';
import { buildGlyphGeometry, loadDefaultAtlas, matchAgainstStyles, parseTrueType } from './ttf-contours.mjs';
import { unperturbSocialText, unperturbWebText } from './unperturb.mjs';

export const PRODUCT_NAME = 'SansDecoder by SynergAI';

const META_TAG_RE = /<meta\b[^>]*>/gi;
const META_NAME_TDM_RE = /\bname\s*=\s*["']tdm-reservation["']/i;
const META_CONTENT_ONE_RE = /\bcontent\s*=\s*["']1["']/i;
const FONT_FACE_RE = /@font-face\s*\{([^}]*)\}/gi;
const FAMILY_RE = /font-family\s*:\s*['"]?([^'";}]+)['"]?/i;
const DATA_TTF_RE = /url\(\s*['"]?data:font\/(?:ttf|truetype|opentype|sfnt);base64,([A-Za-z0-9+/=\s]+)['"]?\s*\)/i;
const STYLE_OR_SCRIPT_RE = /<(style|script)\b[^>]*>[\s\S]*?<\/\1>/gi;
const COMMENT_RE = /<!--[\s\S]*?-->/g;
const BLOCK_END_RE = /<\/(?:p|div|li|h[1-6]|tr|section|article|blockquote|pre)>/gi;
const BR_RE = /<br\s*\/?>/gi;
const TAG_RE = /<[^>]+>/g;
const DEC = new TextDecoder('utf-8');

export function detectTdmReservation(htmlText) {
  const s = String(htmlText || '');
  let m;
  META_TAG_RE.lastIndex = 0;
  while ((m = META_TAG_RE.exec(s)) !== null) {
    const tag = m[0];
    if (META_NAME_TDM_RE.test(tag) && META_CONTENT_ONE_RE.test(tag)) return true;
  }
  return false;
}

function decodeHtmlEntities(s) {
  return s
    .replace(/&#x([0-9a-f]+);/gi, (_, h) => String.fromCodePoint(parseInt(h, 16)))
    .replace(/&#(\d+);/g, (_, d) => String.fromCodePoint(parseInt(d, 10)))
    .replace(/&nbsp;/gi, ' ')
    .replace(/&lt;/gi, '<')
    .replace(/&gt;/gi, '>')
    .replace(/&quot;/gi, '"')
    .replace(/&#39;|&apos;/gi, "'")
    .replace(/&amp;/gi, '&');
}

const ELEMENT_TAG_RE = /<(\/?)(div|span|p|article|section|br)\b([^>]*)>/gi;

function extractAttr(attrs, name) {
  const re = new RegExp(`\\b${name}\\s*=\\s*(?:"([^"]*)"|'([^']*)'|([^\\s>]+))`, 'i');
  const m = re.exec(attrs);
  return m ? (m[1] ?? m[2] ?? m[3] ?? '') : '';
}

export function extractWebSnippet(htmlText) {
  const s = String(htmlText || '');
  const fonts = [];
  let m;
  FONT_FACE_RE.lastIndex = 0;
  while ((m = FONT_FACE_RE.exec(s)) !== null) {
    const block = m[1];
    const dm = DATA_TTF_RE.exec(block);
    if (!dm) continue;
    const fm = FAMILY_RE.exec(block);
    const family = fm ? fm[1].trim() : `sans-font-${fonts.length + 1}`;
    const b64 = dm[1].replace(/\s+/g, '');
    try {
      fonts.push({ family, bytes: fromBase64(b64) });
    } catch {
      // skip invalid base64 font block
    }
  }

  const familySet = new Set(fonts.map((f) => f.family).filter(Boolean));
  const clean = s.replace(COMMENT_RE, '').replace(STYLE_OR_SCRIPT_RE, '');

  // Structured container walk matching decoder/atlas.py (_SnippetParser):
  // skips aria-hidden="true" anti-AI notice divs and prefers elements referencing an @font-face family.
  const stack = [];
  const blocks = [];
  let lastIdx = 0;
  ELEMENT_TAG_RE.lastIndex = 0;
  while ((m = ELEMENT_TAG_RE.exec(clean)) !== null) {
    const chunk = clean.slice(lastIdx, m.index).replace(TAG_RE, '');
    if (chunk && stack.length) stack[stack.length - 1].chunks.push(chunk);
    lastIdx = ELEMENT_TAG_RE.lastIndex;

    const isClose = m[1] === '/';
    const tag = m[2].toLowerCase();
    const attrs = m[3] || '';
    if (tag === 'br') {
      if (stack.length) stack[stack.length - 1].chunks.push('\n');
      continue;
    }
    if (!isClose) {
      const cls = extractAttr(attrs, 'class');
      const styleAttr = extractAttr(attrs, 'style');
      const ariaHidden = extractAttr(attrs, 'aria-hidden').trim().toLowerCase() === 'true'
        || /clip\s*:\s*rect\(\s*0/i.test(styleAttr);
      stack.push({ classes: cls, styleAttr, ariaHidden, chunks: [] });
    } else if (stack.length) {
      const node = stack.pop();
      const text = decodeHtmlEntities(node.chunks.join(''));
      blocks.push({ classes: node.classes, styleAttr: node.styleAttr, ariaHidden: node.ariaHidden, text });
    }
  }

  const matched = [];
  const fallback = [];
  for (const b of blocks) {
    if (b.ariaHidden) continue;
    const clsTokens = b.classes.split(/\s+/).filter(Boolean);
    const matchesFamily = familySet.size > 0 && (
      clsTokens.some((c) => familySet.has(c)) ||
      [...familySet].some((fam) => b.styleAttr.includes(fam))
    );
    if (matchesFamily) matched.push(b.text);
    else if (b.text.trim()) fallback.push(b.text);
  }

  let visibleText = '';
  if (matched.length) {
    visibleText = matched.join('\n');
  } else if (fallback.length) {
    visibleText = fallback.join('\n');
  } else {
    visibleText = decodeHtmlEntities(
      clean.replace(BR_RE, '\n').replace(BLOCK_END_RE, '\n').replace(TAG_RE, ''),
    ).trim();
  }
  return { fonts, visibleText };
}

export function decodeHtmlText(htmlText, { respectTdm = true, styles = loadDefaultAtlas() } = {}) {
  const t0 = nowMs();
  const s = String(htmlText || '');
  const inputBytes = new TextEncoder().encode(s).byteLength;
  const tdmReserved = detectTdmReservation(s);
  if (respectTdm && tdmReserved) {
    const elapsedMs = nowMs() - t0;
    return {
      product: PRODUCT_NAME,
      route: 'web',
      method: 'non-ocr-truetype-vector-contour',
      tdm_reserved: true,
      blocked_by_tdm_policy: true,
      is_sans_ai_cipher: false,
      total_inked_glyphs: 0,
      accepted_glyphs: 0,
      elapsed_ms: Math.round(elapsedMs * 100) / 100,
      text: '',
      telemetry: createBenchmarkReceipt({
        operation: 'sansdecoder-web',
        engine: 'browser-js-sansdecoder',
        elapsedMs,
        inputBytes,
        outputBytes: 0,
        decoder: { isSansAiCipher: false, acceptedGlyphs: 0, totalInkedGlyphs: 0, decoysSkipped: 0, tdmBlocked: true },
      }),
    };
  }

  const { fonts, visibleText } = extractWebSnippet(s);
  if (!fonts.length) {
    const elapsedMs = nowMs() - t0;
    return {
      product: PRODUCT_NAME,
      route: 'web',
      method: 'non-ocr-truetype-vector-contour',
      tdm_reserved: tdmReserved,
      blocked_by_tdm_policy: false,
      is_sans_ai_cipher: false,
      total_inked_glyphs: 0,
      accepted_glyphs: 0,
      elapsed_ms: Math.round(elapsedMs * 100) / 100,
      text: visibleText,
      codepoint_map: {},
      telemetry: createBenchmarkReceipt({
        operation: 'sansdecoder-web',
        engine: 'browser-js-sansdecoder',
        elapsedMs,
        inputBytes,
        outputBytes: new TextEncoder().encode(visibleText).byteLength,
        decoder: { isSansAiCipher: false, acceptedGlyphs: 0, totalInkedGlyphs: 0, decoysSkipped: 0 },
      }),
    };
  }

  const { family, bytes: ttfBytes } = fonts[0];
  const tt = parseTrueType(ttfBytes);
  const observed = new Map();
  for (const [cp, gid] of tt.cmap.entries()) {
    if (gid === 0 || gid >= tt.numGlyphs) continue;
    const contours = tt.contoursByGid[gid];
    if (!contours || !contours.length) continue;
    const geo = buildGlyphGeometry(contours, tt.unitsPerEm);
    if (geo) observed.set(cp, geo);
  }

  const [detectedStyle, matches] = matchAgainstStyles(observed, styles);
  const cpToChar = new Map();
  let acceptedGlyphs = 0;
  let maxChamfer = 0;
  let maxHausdorff = 0;
  let minSecond = Infinity;
  let minMargin = Infinity;
  const codepointMap = {};

  for (const [cp, m] of [...matches.entries()].sort((a, b) => a[0] - b[0])) {
    if (m.accepted) {
      cpToChar.set(cp, m.char);
      acceptedGlyphs++;
    }
    if (m.chamfer > maxChamfer) maxChamfer = m.chamfer;
    if (m.hausdorff > maxHausdorff) maxHausdorff = m.hausdorff;
    if (m.secondChamfer < minSecond) minSecond = m.secondChamfer;
    if (m.margin < minMargin) minMargin = m.margin;
    codepointMap[`U+${cp.toString(16).toUpperCase().padStart(4, '0')}`] = {
      char: m.char,
      chamfer: m.chamfer,
      hausdorff: m.hausdorff,
      second_char: m.secondChar,
      second_chamfer: m.secondChamfer,
      accepted: m.accepted,
    };
  }

  let rawMapped = '';
  let unacceptedOccurrences = 0;
  for (const ch of visibleText) {
    const cp = ch.codePointAt(0);
    if (cpToChar.has(cp)) rawMapped += cpToChar.get(cp);
    else if (matches.has(cp)) { rawMapped += '\uFFFD'; unacceptedOccurrences++; }
    else rawMapped += ch;
  }
  const decodedText = unperturbWebText(rawMapped);
  const isCipher = matches.size > 0 && acceptedGlyphs === matches.size;
  const elapsedMs = nowMs() - t0;

  return {
    product: PRODUCT_NAME,
    route: 'web',
    method: 'non-ocr-truetype-vector-contour',
    tdm_reserved: tdmReserved,
    blocked_by_tdm_policy: false,
    font_family: family,
    detected_style: detectedStyle,
    elapsed_ms: Math.round(elapsedMs * 100) / 100,
    total_inked_glyphs: matches.size,
    accepted_glyphs: acceptedGlyphs,
    is_sans_ai_cipher: isCipher,
    unaccepted_occurrences: unacceptedOccurrences,
    max_chamfer: maxChamfer,
    max_hausdorff: maxHausdorff,
    min_second_chamfer: matches.size ? minSecond : 0,
    min_margin: matches.size ? minMargin : 0,
    codepoint_map: codepointMap,
    text: decodedText,
    telemetry: createBenchmarkReceipt({
      operation: 'sansdecoder-web',
      engine: 'browser-js-sansdecoder',
      elapsedMs,
      inputBytes,
      outputBytes: new TextEncoder().encode(decodedText).byteLength,
      decoder: {
        isSansAiCipher: isCipher,
        acceptedGlyphs,
        totalInkedGlyphs: matches.size,
        decoysSkipped: 0,
        maxChamfer,
        minMargin: matches.size ? minMargin : 0,
      },
    }),
  };
}

export function decodeHtmlBytes(htmlBytes, opts = {}) {
  return decodeHtmlText(DEC.decode(htmlBytes), opts);
}

export async function decodePdfBytes(pdfBytes, { styles = loadDefaultAtlas(), pageSeparator = '\n\n' } = {}) {
  const t0 = nowMs();
  const { pages, fontReports } = await decodePdfDocument(pdfBytes, styles);
  const fullText = pages.map((p) => p.text).filter(Boolean).join(pageSeparator);

  const fontVals = Object.values(fontReports);
  const totalInked = fontVals.reduce((s, f) => s + f.total_inked_glyphs, 0);
  const totalAccepted = fontVals.reduce((s, f) => s + f.accepted_glyphs, 0);
  const maxChamfer = fontVals.reduce((m, f) => Math.max(m, f.max_chamfer), 0);
  const maxHausdorff = fontVals.reduce((m, f) => Math.max(m, f.max_hausdorff), 0);
  const minSecond = fontVals.length ? fontVals.reduce((m, f) => Math.min(m, f.min_second_chamfer), Infinity) : 0;
  const minMargin = fontVals.length ? fontVals.reduce((m, f) => Math.min(m, f.min_margin), Infinity) : 0;
  const visibleGlyphs = pages.reduce((s, p) => s + p.visibleGlyphCount, 0);
  const invisibleSkipped = pages.reduce((s, p) => s + p.invisibleGlyphCount, 0);
  const fallbackGlyphs = pages.reduce((s, p) => s + p.fallbackGlyphCount, 0);
  const unacceptedOccurrences = pages.reduce((s, p) => s + p.unacceptedGlyphCount, 0);
  const isCipher = totalInked > 0 && totalAccepted === totalInked;
  const elapsedMs = nowMs() - t0;

  return {
    product: PRODUCT_NAME,
    route: 'pdf',
    method: 'non-ocr-truetype-vector-contour',
    elapsed_ms: Math.round(elapsedMs * 100) / 100,
    page_count: pages.length,
    total_inked_glyphs: totalInked,
    accepted_glyphs: totalAccepted,
    is_sans_ai_cipher: isCipher,
    visible_glyphs: visibleGlyphs,
    invisible_decoys_and_notice_skipped: invisibleSkipped,
    fallback_glyphs: fallbackGlyphs,
    unaccepted_glyph_occurrences: unacceptedOccurrences,
    max_chamfer: maxChamfer,
    max_hausdorff: maxHausdorff,
    min_second_chamfer: minSecond,
    min_margin: minMargin,
    fonts: fontReports,
    pages: pages.map((p) => ({
      page: p.page,
      width_pt: p.width_pt,
      height_pt: p.height_pt,
      text: p.text,
      lines: p.lines,
    })),
    text: fullText,
    telemetry: createBenchmarkReceipt({
      operation: 'sansdecoder-pdf',
      engine: 'browser-js-sansdecoder',
      elapsedMs,
      inputBytes: pdfBytes.byteLength,
      outputBytes: new TextEncoder().encode(fullText).byteLength,
      pages: pages.length,
      decoder: {
        isSansAiCipher: isCipher,
        acceptedGlyphs: totalAccepted,
        totalInkedGlyphs: totalInked,
        decoysSkipped: invisibleSkipped,
        maxChamfer,
        minMargin,
      },
    }),
  };
}

export function decodeSocialText(text, { undoHomoglyphs = true } = {}) {
  const t0 = nowMs();
  const s = String(text || '');
  const decoded = unperturbSocialText(s, { undoHomoglyphs });
  const elapsedMs = nowMs() - t0;
  return {
    product: PRODUCT_NAME,
    route: 'social',
    method: 'deterministic-bidi-zw-homoglyph-unwind',
    elapsed_ms: Math.round(elapsedMs * 100) / 100,
    changed: decoded !== s,
    is_sans_ai_cipher: decoded !== s,
    total_inked_glyphs: 0,
    accepted_glyphs: 0,
    text: decoded,
    telemetry: createBenchmarkReceipt({
      operation: 'sansdecoder-social',
      engine: 'browser-js-sansdecoder',
      elapsedMs,
      inputBytes: new TextEncoder().encode(s).byteLength,
      outputBytes: new TextEncoder().encode(decoded).byteLength,
      decoder: { isSansAiCipher: decoded !== s, acceptedGlyphs: 0, totalInkedGlyphs: 0, decoysSkipped: 0 },
    }),
  };
}

export async function decodeExport(bytes, { filename = '', mode = 'auto', respectTdm = true } = {}) {
  const lower = String(filename || '').toLowerCase();
  const isPdfMagic = bytes instanceof Uint8Array && bytes.byteLength >= 5 &&
    bytes[0] === 0x25 && bytes[1] === 0x50 && bytes[2] === 0x44 && bytes[3] === 0x46 && bytes[4] === 0x2d;
  let route = mode;
  if (route === 'auto') {
    if (isPdfMagic || lower.endsWith('.pdf')) route = 'pdf';
    else if (lower.endsWith('.html') || lower.endsWith('.htm')) route = 'web';
    else {
      const sample = DEC.decode(bytes.subarray(0, Math.min(bytes.byteLength, 2048)));
      route = /@font-face|<html|<style|<div|<p\b/i.test(sample) ? 'web' : 'social';
    }
  }
  if (route === 'pdf') return decodePdfBytes(bytes);
  if (route === 'web') return decodeHtmlBytes(bytes, { respectTdm });
  return decodeSocialText(DEC.decode(bytes));
}
