// Pure-JS PDF object, xref, ObjStm, FlateDecode stream, font, and page-content extractor.
// Zero external dependencies; uses standard DecompressionStream('deflate') (Chrome & Node 20+).

const LATIN1 = new TextDecoder('latin1');

async function inflateStream(raw) {
  if (typeof DecompressionStream !== 'function') {
    throw new Error('DecompressionStream is unavailable in this runtime.');
  }
  // Try standard zlib ('deflate') first; fallback to raw deflate if headerless.
  for (const fmt of ['deflate', 'deflate-raw']) {
    try {
      const ds = new DecompressionStream(fmt);
      const writer = ds.writable.getWriter();
      const writePromise = writer.write(raw).then(() => writer.close()).catch(() => {});
      const reader = ds.readable.getReader();
      const chunks = [];
      let total = 0;
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        chunks.push(value);
        total += value.byteLength;
      }
      await writePromise;
      const out = new Uint8Array(total);
      let pos = 0;
      for (const c of chunks) { out.set(c, pos); pos += c.byteLength; }
      return out;
    } catch {
      // try next format
    }
  }
  throw new Error('Could not decompress FlateDecode stream.');
}

function unfilterPngPredictor(data, columns, colors = 1, bpc = 8) {
  const bpp = Math.max(1, Math.ceil((colors * bpc) / 8));
  const rowBytes = Math.ceil((columns * colors * bpc) / 8);
  const stride = rowBytes + 1;
  const rows = Math.floor(data.byteLength / stride);
  const out = new Uint8Array(rows * rowBytes);
  const prev = new Uint8Array(rowBytes);
  for (let r = 0; r < rows; r++) {
    const filter = data[r * stride];
    const srcOff = r * stride + 1;
    const dstOff = r * rowBytes;
    for (let i = 0; i < rowBytes; i++) {
      const x = data[srcOff + i];
      const a = i >= bpp ? out[dstOff + i - bpp] : 0;
      const b = prev[i];
      const c = i >= bpp ? prev[i - bpp] : 0;
      let val;
      if (filter === 0) val = x;
      else if (filter === 1) val = (x + a) & 0xff;
      else if (filter === 2) val = (x + b) & 0xff;
      else if (filter === 3) val = (x + ((a + b) >> 1)) & 0xff;
      else if (filter === 4) {
        const p = a + b - c;
        const pa = Math.abs(p - a), pb = Math.abs(p - b), pc = Math.abs(p - c);
        const pr = pa <= pb && pa <= pc ? a : pb <= pc ? b : c;
        val = (x + pr) & 0xff;
      } else {
        val = x;
      }
      out[dstOff + i] = val;
    }
    prev.set(out.subarray(dstOff, dstOff + rowBytes));
  }
  return out;
}

function isWs(b) {
  return b === 0 || b === 9 || b === 10 || b === 12 || b === 13 || b === 32;
}

function isDelim(b) {
  return b === 40 || b === 41 || b === 60 || b === 62 || b === 91 || b === 93 || b === 123 || b === 125 || b === 47 || b === 37;
}

class PdfParser {
  constructor(bytes, start = 0) {
    this.bytes = bytes;
    this.pos = start;
    this.len = bytes.byteLength;
  }

  skipWs() {
    const b = this.bytes;
    while (this.pos < this.len) {
      const c = b[this.pos];
      if (isWs(c)) { this.pos++; continue; }
      if (c === 37) { // % comment
        while (this.pos < this.len && b[this.pos] !== 10 && b[this.pos] !== 13) this.pos++;
        continue;
      }
      break;
    }
  }

  readWord() {
    this.skipWs();
    const start = this.pos;
    const b = this.bytes;
    while (this.pos < this.len && !isWs(b[this.pos]) && !isDelim(b[this.pos])) this.pos++;
    return LATIN1.decode(b.subarray(start, this.pos));
  }

  readLiteralString() {
    this.pos++; // skip '('
    const b = this.bytes;
    const out = [];
    let depth = 1;
    while (this.pos < this.len && depth > 0) {
      const c = b[this.pos++];
      if (c === 92 && this.pos < this.len) {
        const n = b[this.pos++];
        if (n === 110) out.push(10);
        else if (n === 114) out.push(13);
        else if (n === 116) out.push(9);
        else if (n === 98) out.push(8);
        else if (n === 102) out.push(12);
        else if (n === 40 || n === 41 || n === 92) out.push(n);
        else if (n === 10 || n === 13) { if (n === 13 && this.pos < this.len && b[this.pos] === 10) this.pos++; }
        else if (n >= 48 && n <= 55) {
          let oct = n - 48;
          for (let k = 0; k < 2 && this.pos < this.len && b[this.pos] >= 48 && b[this.pos] <= 55; k++) {
            oct = (oct << 3) | (b[this.pos++] - 48);
          }
          out.push(oct & 0xff);
        } else out.push(n);
      } else if (c === 40) { depth++; out.push(c); }
      else if (c === 41) { depth--; if (depth > 0) out.push(c); }
      else out.push(c);
    }
    return new Uint8Array(out);
  }

  readHexString() {
    this.pos++; // skip '<'
    const b = this.bytes;
    let hex = '';
    while (this.pos < this.len && b[this.pos] !== 62) {
      const c = b[this.pos++];
      if (!isWs(c)) hex += String.fromCharCode(c);
    }
    if (this.pos < this.len && b[this.pos] === 62) this.pos++;
    if (hex.length & 1) hex += '0';
    const out = new Uint8Array(hex.length >> 1);
    for (let i = 0; i < out.length; i++) out[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16) || 0;
    return out;
  }

  readName() {
    this.pos++; // skip '/'
    const b = this.bytes;
    let out = '';
    while (this.pos < this.len && !isWs(b[this.pos]) && !isDelim(b[this.pos])) {
      const c = b[this.pos++];
      if (c === 35 && this.pos + 1 < this.len) { // #XX hex escape
        const h = String.fromCharCode(b[this.pos], b[this.pos + 1]);
        const v = parseInt(h, 16);
        if (!Number.isNaN(v)) { out += String.fromCharCode(v); this.pos += 2; continue; }
      }
      out += String.fromCharCode(c);
    }
    return { __name: out };
  }

  readValue() {
    this.skipWs();
    if (this.pos >= this.len) return null;
    const b = this.bytes;
    const c = b[this.pos];
    if (c === 60 && b[this.pos + 1] === 60) {
      this.pos += 2;
      const dict = Object.create(null);
      while (this.pos < this.len) {
        this.skipWs();
        if (this.pos + 1 < this.len && b[this.pos] === 62 && b[this.pos + 1] === 62) {
          this.pos += 2;
          break;
        }
        if (b[this.pos] !== 47) { this.pos++; continue; }
        const key = this.readName().__name;
        dict[key] = this.readValue();
      }
      return dict;
    }
    if (c === 91) {
      this.pos++;
      const arr = [];
      while (this.pos < this.len) {
        this.skipWs();
        if (this.pos < this.len && b[this.pos] === 93) { this.pos++; break; }
        const val = this.readValue();
        if (val === null) break;
        arr.push(val);
      }
      return arr;
    }
    if (c === 47) return this.readName();
    if (c === 40) return this.readLiteralString();
    if (c === 60) return this.readHexString();

    const w = this.readWord();
    if (!w) return null;
    if (w === 'true') return true;
    if (w === 'false') return false;
    if (w === 'null') return null;
    const n = Number(w);
    if (!Number.isNaN(n)) {
      // Peek for indirect ref: "<objNum> <gen> R"
      if (Number.isInteger(n) && n >= 0) {
        const saved = this.pos;
        const w2 = this.readWord();
        if (w2 && /^\d+$/.test(w2)) {
          const w3 = this.readWord();
          if (w3 === 'R') return { __ref: n, gen: Number(w2) };
        }
        this.pos = saved;
      }
      return n;
    }
    return { __kw: w };
  }
}

function findAscii(bytes, needle, from = 0) {
  const nLen = needle.length;
  const max = bytes.byteLength - nLen;
  const codes = new Uint8Array(nLen);
  for (let i = 0; i < nLen; i++) codes[i] = needle.charCodeAt(i);
  outer: for (let i = from; i <= max; i++) {
    for (let j = 0; j < nLen; j++) {
      if (bytes[i + j] !== codes[j]) continue outer;
    }
    return i;
  }
  return -1;
}

function findLastAscii(bytes, needle) {
  const nLen = needle.length;
  const codes = new Uint8Array(nLen);
  for (let i = 0; i < nLen; i++) codes[i] = needle.charCodeAt(i);
  outer: for (let i = bytes.byteLength - nLen; i >= 0; i--) {
    for (let j = 0; j < nLen; j++) {
      if (bytes[i + j] !== codes[j]) continue outer;
    }
    return i;
  }
  return -1;
}

function readBigEndianUint(buf, off, width) {
  let v = 0;
  for (let i = 0; i < width; i++) v = v * 256 + buf[off + i];
  return v;
}

export class PdfDocument {
  constructor(bytes) {
    this.bytes = bytes;
    this.xref = new Map(); // objNum -> { kind: 'offset', offset } | { kind: 'objstm', stmObj, idx }
    this.cache = new Map();
    this.objStmCache = new Map();
    this.trailer = null;
  }

  async init() {
    const startXrefPos = findLastAscii(this.bytes, 'startxref');
    if (startXrefPos < 0) throw new Error('Could not find startxref in PDF.');
    const p = new PdfParser(this.bytes, startXrefPos + 9);
    const xrefOffset = Number(p.readWord());
    if (!Number.isInteger(xrefOffset) || xrefOffset < 0 || xrefOffset >= this.bytes.byteLength) {
      throw new Error('Invalid startxref offset.');
    }
    await this._loadXrefChain(xrefOffset, new Set());
    if (!this.trailer) throw new Error('Missing PDF trailer.');
    if (this.trailer.Encrypt) throw new Error('Encrypted PDF is not supported.');
  }

  async _loadXrefChain(offset, seen) {
    if (seen.has(offset)) return;
    seen.add(offset);
    const p = new PdfParser(this.bytes, offset);
    p.skipWs();
    const head = LATIN1.decode(this.bytes.subarray(p.pos, p.pos + 4));
    if (head === 'xref') {
      p.pos += 4;
      while (p.pos < this.bytes.byteLength) {
        const w = p.readWord();
        if (!w || w === 'trailer') break;
        const firstObj = Number(w);
        const count = Number(p.readWord());
        if (!Number.isInteger(firstObj) || !Number.isInteger(count)) break;
        for (let i = 0; i < count; i++) {
          const off = Number(p.readWord());
          p.readWord(); // gen
          const state = p.readWord();
          const objNum = firstObj + i;
          if (state === 'n' && !this.xref.has(objNum)) {
            this.xref.set(objNum, { kind: 'offset', offset: off });
          }
        }
      }
      const tr = p.readValue();
      if (tr && typeof tr === 'object') {
        if (!this.trailer) this.trailer = tr;
        if (Number.isInteger(tr.XRefStm)) await this._loadXrefChain(tr.XRefStm, seen);
        if (Number.isInteger(tr.Prev)) await this._loadXrefChain(tr.Prev, seen);
      }
    } else {
      // Cross-reference stream (PDF 1.5+)
      const obj = await this._parseIndirectAt(offset);
      if (!obj || !obj.dict || !obj.stream) throw new Error('Invalid XRef stream.');
      const tr = obj.dict;
      if (!this.trailer) this.trailer = tr;
      const wArr = tr.W;
      if (!Array.isArray(wArr) || wArr.length < 3) throw new Error('Invalid XRef /W array.');
      const [w0, w1, w2] = wArr.map(Number);
      const entryLen = w0 + w1 + w2;
      const size = Number(tr.Size || 0);
      const indexArr = Array.isArray(tr.Index) ? tr.Index.map(Number) : [0, size];
      let pos = 0;
      const buf = obj.stream;
      for (let s = 0; s < indexArr.length; s += 2) {
        const firstObj = indexArr[s];
        const count = indexArr[s + 1];
        for (let i = 0; i < count; i++) {
          if (pos + entryLen > buf.byteLength) break;
          const type = w0 === 0 ? 1 : readBigEndianUint(buf, pos, w0);
          const f2 = w1 === 0 ? 0 : readBigEndianUint(buf, pos + w0, w1);
          const f3 = w2 === 0 ? 0 : readBigEndianUint(buf, pos + w0 + w1, w2);
          pos += entryLen;
          const objNum = firstObj + i;
          if (this.xref.has(objNum)) continue;
          if (type === 1) this.xref.set(objNum, { kind: 'offset', offset: f2 });
          else if (type === 2) this.xref.set(objNum, { kind: 'objstm', stmObj: f2, idx: f3 });
        }
      }
      if (Number.isInteger(tr.Prev)) await this._loadXrefChain(tr.Prev, seen);
    }
  }

  async _decodeStreamBytes(dict, raw) {
    let data = raw;
    let filters = dict.Filter;
    let parms = dict.DecodeParms;
    if (filters && !Array.isArray(filters)) filters = [filters];
    if (parms && !Array.isArray(parms)) parms = [parms];
    if (!filters) return data;
    for (let i = 0; i < filters.length; i++) {
      const f = filters[i]?.__name;
      const pm = parms ? await this.resolve(parms[i]) : null;
      if (f === 'FlateDecode' || f === 'Fl') {
        data = await inflateStream(data);
        const predictor = Number(pm?.Predictor || 1);
        if (predictor >= 10) {
          const cols = Number(pm?.Columns || 1);
          const colors = Number(pm?.Colors || 1);
          const bpc = Number(pm?.BitsPerComponent || 8);
          data = unfilterPngPredictor(data, cols, colors, bpc);
        }
      } else if (f === 'ASCIIHexDecode') {
        const hex = LATIN1.decode(data).replace(/[^0-9a-fA-F]/g, '');
        const padded = (hex.length & 1) ? hex + '0' : hex;
        const out = new Uint8Array(padded.length >> 1);
        for (let j = 0; j < out.length; j++) out[j] = parseInt(padded.slice(j * 2, j * 2 + 2), 16) || 0;
        data = out;
      }
    }
    return data;
  }

  async _parseIndirectAt(offset) {
    const p = new PdfParser(this.bytes, offset);
    const objNum = Number(p.readWord());
    p.readWord(); // gen
    const kw = p.readWord();
    if (kw !== 'obj') return null;
    const val = p.readValue();
    p.skipWs();
    if (
      val && typeof val === 'object' && !Array.isArray(val) && !(val instanceof Uint8Array) && !val.__name && !val.__ref &&
      LATIN1.decode(this.bytes.subarray(p.pos, p.pos + 6)) === 'stream'
    ) {
      let sPos = p.pos + 6;
      if (this.bytes[sPos] === 13 && this.bytes[sPos + 1] === 10) sPos += 2;
      else if (this.bytes[sPos] === 10 || this.bytes[sPos] === 13) sPos += 1;
      let len = await this.resolve(val.Length);
      let raw;
      if (Number.isInteger(len) && len >= 0 && sPos + len <= this.bytes.byteLength) {
        raw = this.bytes.subarray(sPos, sPos + len);
      } else {
        const endPos = findAscii(this.bytes, 'endstream', sPos);
        let e = endPos >= 0 ? endPos : this.bytes.byteLength;
        if (e > sPos && this.bytes[e - 1] === 10) e--;
        if (e > sPos && this.bytes[e - 1] === 13) e--;
        raw = this.bytes.subarray(sPos, e);
      }
      const stream = await this._decodeStreamBytes(val, raw);
      return { __streamObj: true, objNum, dict: val, stream };
    }
    return val;
  }

  async getObject(objNum) {
    if (this.cache.has(objNum)) return this.cache.get(objNum);
    const entry = this.xref.get(objNum);
    if (!entry) return null;
    let val = null;
    if (entry.kind === 'offset') {
      val = await this._parseIndirectAt(entry.offset);
    } else if (entry.kind === 'objstm') {
      let parsed = this.objStmCache.get(entry.stmObj);
      if (!parsed) {
        const stm = await this.getObject(entry.stmObj);
        if (!stm || !stm.__streamObj) return null;
        const n = Number(stm.dict.N || 0);
        const first = Number(stm.dict.First || 0);
        const hp = new PdfParser(stm.stream, 0);
        const pairs = [];
        for (let i = 0; i < n; i++) {
          const num = Number(hp.readWord());
          const relOff = Number(hp.readWord());
          pairs.push([num, relOff]);
        }
        parsed = { stream: stm.stream, first, pairs };
        this.objStmCache.set(entry.stmObj, parsed);
      }
      const pair = parsed.pairs[entry.idx];
      if (pair) {
        const vp = new PdfParser(parsed.stream, parsed.first + pair[1]);
        val = vp.readValue();
      }
    }
    this.cache.set(objNum, val);
    return val;
  }

  async resolve(val) {
    let cur = val;
    let guard = 0;
    while (cur && typeof cur === 'object' && typeof cur.__ref === 'number' && guard++ < 16) {
      cur = await this.getObject(cur.__ref);
    }
    return cur;
  }

  async getPages() {
    const root = await this.resolve(this.trailer.Root);
    if (!root || !root.Pages) return [];
    const pagesRoot = await this.resolve(root.Pages);
    const out = [];
    const walk = async (node, inhMediaBox, inhResources) => {
      if (!node || typeof node !== 'object') return;
      const typeName = node.Type?.__name;
      const mediaBox = node.MediaBox ? await this.resolve(node.MediaBox) : inhMediaBox;
      const resources = node.Resources ? await this.resolve(node.Resources) : inhResources;
      if (typeName === 'Pages' && Array.isArray(node.Kids)) {
        for (const kidRef of node.Kids) {
          const kid = await this.resolve(kidRef);
          await walk(kid, mediaBox, resources);
        }
      } else if (typeName === 'Page') {
        out.push({ dict: node, mediaBox: mediaBox || [0, 0, 612, 792], resources: resources || {} });
      }
    };
    await walk(pagesRoot, null, null);
    return out;
  }

  async getPageContentBytes(pageDict) {
    const contents = await this.resolve(pageDict.Contents);
    if (!contents) return new Uint8Array(0);
    if (contents.__streamObj) return contents.stream;
    if (Array.isArray(contents)) {
      const parts = [];
      let total = 0;
      for (const ref of contents) {
        const s = await this.resolve(ref);
        if (s && s.__streamObj && s.stream) {
          parts.push(s.stream);
          total += s.stream.byteLength + 1;
        }
      }
      const joined = new Uint8Array(total);
      let pos = 0;
      for (const p of parts) {
        joined.set(p, pos);
        pos += p.byteLength;
        joined[pos++] = 10;
      }
      return joined;
    }
    return new Uint8Array(0);
  }

  async getPageFonts(resources) {
    const fontMap = new Map(); // resName -> { xref, subtype, baseFont, encoding, fontFile2Bytes }
    const fontDict = await this.resolve(resources?.Font);
    if (!fontDict || typeof fontDict !== 'object') return fontMap;

    for (const [resName, refOrDict] of Object.entries(fontDict)) {
      const xref = typeof refOrDict?.__ref === 'number' ? refOrDict.__ref : -1;
      const fDict = await this.resolve(refOrDict);
      if (!fDict || typeof fDict !== 'object') continue;
      const subtype = fDict.Subtype?.__name || '';
      const baseFont = fDict.BaseFont?.__name || '';
      const encObj = await this.resolve(fDict.Encoding);
      const encoding = encObj?.__name || (typeof encObj === 'object' ? encObj?.BaseEncoding?.__name || '' : '');

      let fontFile2 = null;
      let descriptor = await this.resolve(fDict.FontDescriptor);
      if (!descriptor && Array.isArray(fDict.DescendantFonts) && fDict.DescendantFonts.length) {
        const descFont = await this.resolve(fDict.DescendantFonts[0]);
        if (descFont && typeof descFont === 'object') {
          descriptor = await this.resolve(descFont.FontDescriptor);
        }
      }
      if (descriptor && typeof descriptor === 'object' && descriptor.FontFile2) {
        const ff2 = await this.resolve(descriptor.FontFile2);
        if (ff2 && ff2.__streamObj && ff2.stream) fontFile2 = ff2.stream;
      }
      fontMap.set(resName, { xref, subtype, baseFont, encoding, fontFile2 });
    }
    return fontMap;
  }
}
