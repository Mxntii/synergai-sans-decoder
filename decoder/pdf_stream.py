"""Standards-compliant PDF content stream parser and geometric text reconstructor.

Parses PDF text operators (BT/ET, q/Q, cm, Tf, Tr, Tm, Td, TD, T*, TL, Tj, TJ, ', "),
discards invisible text (Tr == 3: AI prompt-injection notices and overlaid decoy glyphs),
maps visible cipher GIDs using the recovered TrueType vector mapping and decodes fallback
WinAnsi Type1 fonts (Courier), then reconstructs reading order, lines and word spacing
purely from page-space glyph coordinates. Zero OCR.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import pymupdf

from .atlas import match_against_styles
from .ttf_contours import GlyphGeometry, build_glyph_geometry, parse_truetype


@dataclass(frozen=True)
class PlacedGlyph:
    """One visible decoded glyph positioned on a PDF page."""

    char: str
    x: float
    y: float
    s: float  # coordinate along reading direction
    h: float  # coordinate perpendicular to reading direction (higher = further up page)
    adv: float  # horizontal page-space advance width
    size: float
    angle_bucket: int  # rounded to 5 degrees
    source_font: str
    is_cipher: bool
    accepted: bool


@dataclass(frozen=True)
class DecodedLine:
    """One reconstructed line of text with layout metadata."""

    text: str
    x: float
    y: float
    size: float
    angle_bucket: int


@dataclass(frozen=True)
class DecodedPage:
    """Decoded text and layout geometry for one PDF page."""

    page_number: int
    width_pt: float
    height_pt: float
    lines: Tuple[DecodedLine, ...]
    visible_glyph_count: int
    invisible_glyph_count: int
    fallback_glyph_count: int
    unaccepted_glyph_count: int

    @property
    def text(self) -> str:
        return "\n".join(line.text for line in self.lines)


_PDF_TOKEN_RE = re.compile(
    rb"""
    %[^\r\n]*                                   # comment
    | (?P<dict><<|>>)                           # dict delimiters
    | (?P<arr>\[|\])                            # array delimiters
    | /(?P<name>[^\s()<>[\]{}/%]+)              # name
    | <(?P<hex>[0-9A-Fa-f\s]*)>                 # hex string
    | (?P<lit>\()                               # literal string start
    | (?P<word>[^\s()<>[\]{}/%]+)               # number or operator
    """,
    re.VERBOSE,
)
_HEX_WS_RE = re.compile(rb"\s+")


def _scan_literal_string(stream: bytes, start: int) -> Tuple[bytes, int]:
    """Scan a PDF balanced-parentheses literal string starting right after '('."""
    n = len(stream)
    j = start
    depth = 1
    out = bytearray()
    while j < n and depth > 0:
        ch = stream[j]
        if ch == 92 and j + 1 < n:  # backslash
            nxt = stream[j + 1]
            if nxt == 110:
                out.append(10)
                j += 2
            elif nxt == 114:
                out.append(13)
                j += 2
            elif nxt == 116:
                out.append(9)
                j += 2
            elif nxt == 98:
                out.append(8)
                j += 2
            elif nxt == 102:
                out.append(12)
                j += 2
            elif nxt in (40, 41, 92):
                out.append(nxt)
                j += 2
            elif nxt in (10, 13):
                j += 2
                if nxt == 13 and j < n and stream[j] == 10:
                    j += 1
            elif 48 <= nxt <= 55:
                oct_digits = bytes([nxt])
                j += 2
                for _ in range(2):
                    if j < n and 48 <= stream[j] <= 55:
                        oct_digits += bytes([stream[j]])
                        j += 1
                    else:
                        break
                out.append(int(oct_digits, 8) & 0xFF)
            else:
                out.append(nxt)
                j += 2
        elif ch == 40:
            depth += 1
            out.append(ch)
            j += 1
        elif ch == 41:
            depth -= 1
            if depth > 0:
                out.append(ch)
            j += 1
        else:
            out.append(ch)
            j += 1
    return bytes(out), j


def _tokenize_pdf_stream(stream: bytes) -> List[Tuple[str, object]]:
    """Fast C-regex PDF content stream tokeniser supporting hex, literal, array and dict tokens."""
    tokens: List[Tuple[str, object]] = []
    pos = 0
    n = len(stream)
    match_search = _PDF_TOKEN_RE.search
    fromhex = bytes.fromhex
    append = tokens.append

    while pos < n:
        m = match_search(stream, pos)
        if m is None:
            break
        pos = m.end()
        group = m.lastgroup
        if group is None:
            continue  # comment
        if group == "word":
            raw_w = m.group(0)
            b0 = raw_w[0]
            if (48 <= b0 <= 57) or b0 in (43, 45, 46):
                try:
                    append(("num", float(raw_w)))
                    continue
                except ValueError:
                    pass
            append(("op", raw_w.decode("latin1")))
        elif group == "hex":
            hx = m.group("hex")
            if b" " in hx or b"\n" in hx or b"\r" in hx or b"\t" in hx:
                hx = _HEX_WS_RE.sub(b"", hx)
            if len(hx) & 1:
                hx += b"0"
            try:
                append(("bytes", fromhex(hx.decode("ascii"))))
            except ValueError:
                append(("bytes", b""))
        elif group == "name":
            append(("name", m.group("name").decode("latin1")))
        elif group == "arr":
            if m.group(0) == b"[":
                append(("array_start", "["))
            else:
                append(("array_end", "]"))
        elif group == "lit":
            raw_s, pos = _scan_literal_string(stream, pos)
            append(("bytes", raw_s))
        elif group == "dict":
            if m.group(0) == b"<<":
                append(("dict_start", "<<"))
            else:
                append(("dict_end", ">>"))
    return tokens


def _mat_mul(m1: Tuple[float, ...], m2: Tuple[float, ...]) -> Tuple[float, float, float, float, float, float]:
    """Multiply two 2D PDF affine matrices [a, b, c, d, e, f] (row-vector convention: m1 * m2)."""
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + b1 * c2,
        a1 * b2 + b1 * d2,
        c1 * a2 + d1 * c2,
        c1 * b2 + d1 * d2,
        e1 * a2 + f1 * c2 + e2,
        e1 * b2 + f1 * d2 + f2,
    )


@dataclass(frozen=True)
class _LineSegment:
    """One contiguous horizontal text segment on a baseline."""

    text: str
    s_min: float
    s_max: float
    h: float
    x: float
    y: float
    size: float
    angle_bucket: int


def _split_line_segments(line_glyphs: Sequence[PlacedGlyph], baseline_h: float, angle: int) -> List[_LineSegment]:
    """Split a sorted horizontal line into segments separated by column-sized gaps."""
    if not line_glyphs:
        return []
    segments: List[List[PlacedGlyph]] = [[line_glyphs[0]]]
    for g in line_glyphs[1:]:
        prev = segments[-1][-1]
        gap = g.s - (prev.s + prev.adv)
        ref_adv = min(prev.adv, g.adv)
        if ref_adv > 0 and gap > max(3.5 * ref_adv, 22.0):
            segments.append([g])
        else:
            segments[-1].append(g)

    out: List[_LineSegment] = []
    for seg in segments:
        parts: List[str] = []
        prev_g: Optional[PlacedGlyph] = None
        for g in seg:
            if prev_g is not None:
                gap = g.s - (prev_g.s + prev_g.adv)
                ref_adv = min(prev_g.adv, g.adv)
                if ref_adv > 0 and gap > 0.32 * ref_adv:
                    parts.append(" ")
            parts.append(g.char)
            prev_g = g
        text = "".join(parts)
        if text:
            first = seg[0]
            last = seg[-1]
            med_size = sorted(g.size for g in seg)[len(seg) // 2]
            out.append(
                _LineSegment(
                    text=text,
                    s_min=first.s,
                    s_max=last.s + last.adv,
                    h=baseline_h,
                    x=round(first.x, 3),
                    y=round(first.y, 3),
                    size=round(med_size, 2),
                    angle_bucket=angle,
                )
            )
    return out


def _find_vertical_gutter(rows: Sequence[Sequence[_LineSegment]], min_gutter: float = 14.0, min_dual_rows: int = 3) -> Optional[float]:
    """Find an x-coordinate splitting multi-line rows cleanly into left and right columns."""
    if len(rows) < min_dual_rows:
        return None
    # Collect all segment horizontal intervals across these rows.
    intervals = sorted((seg.s_min, seg.s_max) for row in rows for seg in row)
    if len(intervals) < 2 * min_dual_rows:
        return None
    # Merge overlapping intervals to locate unobstructed vertical whitespace gaps.
    merged: List[Tuple[float, float]] = []
    for lo, hi in intervals:
        if not merged or lo > merged[-1][1]:
            merged.append((lo, hi))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
    if len(merged) < 2:
        return None

    best_split: Optional[float] = None
    best_width = 0.0
    for idx in range(len(merged) - 1):
        gap_left = merged[idx][1]
        gap_right = merged[idx + 1][0]
        gap_width = gap_right - gap_left
        if gap_width < min_gutter:
            continue
        split_s = 0.5 * (gap_left + gap_right)
        dual_rows = sum(
            1
            for row in rows
            if any(seg.s_max <= split_s for seg in row) and any(seg.s_min >= split_s for seg in row)
        )
        if dual_rows >= min_dual_rows and gap_width > best_width:
            best_width = gap_width
            best_split = split_s
    return best_split


def _order_rows_xy_cut(rows: Sequence[Sequence[_LineSegment]]) -> List[DecodedLine]:
    """Recursively order baseline rows, reading multi-line column bands column-by-column."""
    if not rows:
        return []

    def _emit_single_row(row: Sequence[_LineSegment]) -> DecodedLine:
        merged_text = " ".join(seg.text for seg in row)
        first = row[0]
        return DecodedLine(
            text=merged_text,
            x=first.x,
            y=first.y,
            size=first.size,
            angle_bucket=first.angle_bucket,
        )

    # Check if the block admits a clean vertical gutter.
    split_s = _find_vertical_gutter(rows)
    if split_s is not None:
        # Identify rows that actually have content on BOTH sides of the gutter.
        dual_indices = [
            idx
            for idx, row in enumerate(rows)
            if any(seg.s_max <= split_s for seg in row) and any(seg.s_min >= split_s for seg in row)
        ]
        if dual_indices:
            first_dual, last_dual = dual_indices[0], dual_indices[-1]
            # Estimate typical vertical line spacing & font size inside the dual-column span.
            span_hs = [rows[k][0].h for k in range(first_dual, last_dual + 1)]
            gaps = [span_hs[k] - span_hs[k + 1] for k in range(len(span_hs) - 1) if span_hs[k] > span_hs[k + 1]]
            med_gap = sorted(gaps)[len(gaps) // 2] if gaps else 16.0
            span_sizes = [seg.size for k in range(first_dual, last_dual + 1) for seg in rows[k]]
            med_size = sorted(span_sizes)[len(span_sizes) // 2]

            # Separate leading headers (above first dual row with larger font or larger vertical gap).
            band_start = first_dual
            while band_start > 0:
                prev_row = rows[band_start - 1]
                cur_row = rows[band_start]
                vgap = prev_row[0].h - cur_row[0].h
                if vgap > 1.7 * med_gap or prev_row[0].size > 1.15 * med_size:
                    break
                band_start -= 1

            # Separate trailing footers (below last dual row with smaller font or larger vertical gap).
            band_end = last_dual + 1
            while band_end < len(rows):
                prev_row = rows[band_end - 1]
                next_row = rows[band_end]
                vgap = prev_row[0].h - next_row[0].h
                if vgap > 1.7 * med_gap or next_row[0].size < 0.92 * med_size:
                    break
                band_end += 1

            if band_start > 0 or band_end < len(rows):
                before = _order_rows_xy_cut(rows[:band_start])
                middle = _order_rows_xy_cut(rows[band_start:band_end])
                after = _order_rows_xy_cut(rows[band_end:])
                return before + middle + after

        left_rows = [[seg for seg in row if seg.s_max <= split_s] for row in rows]
        right_rows = [[seg for seg in row if seg.s_min >= split_s] for row in rows]
        left_rows = [r for r in left_rows if r]
        right_rows = [r for r in right_rows if r]
        return _order_rows_xy_cut(left_rows) + _order_rows_xy_cut(right_rows)

    # Otherwise, detect contiguous vertical sub-bands that admit a vertical gutter
    # (e.g. a wide full-width title above a 2-column body above a wide full-width footer).
    n = len(rows)
    i = 0
    lines_out: List[DecodedLine] = []
    while i < n:
        band_end = None
        if n - i >= 3:
            for j in range(n, i + 2, -1):
                if _find_vertical_gutter(rows[i:j]) is not None:
                    band_end = j
                    break
        if band_end is not None:
            lines_out.extend(_order_rows_xy_cut(rows[i:band_end]))
            i = band_end
        else:
            lines_out.append(_emit_single_row(rows[i]))
            i += 1
    return lines_out


def _reconstruct_lines(glyphs: Sequence[PlacedGlyph]) -> Tuple[DecodedLine, ...]:
    """Cluster placed glyphs into ordered lines, handling multi-column bands and exact spaces."""
    if not glyphs:
        return ()

    # Group by orientation bucket (e.g. horizontal 0 deg, vertical 90/-90 deg).
    by_angle: Dict[int, List[PlacedGlyph]] = {}
    for g in glyphs:
        by_angle.setdefault(g.angle_bucket, []).append(g)

    all_lines: List[DecodedLine] = []
    # Process horizontal (0 deg) first, then any rotated runs in deterministic order.
    for angle in sorted(by_angle.keys(), key=lambda a: (0 if a == 0 else 1, a)):
        group = by_angle[angle]
        # Sort top-to-bottom (descending h), then left-to-right (ascending s).
        group.sort(key=lambda g: (-g.h, g.s))

        clusters: List[List[PlacedGlyph]] = []
        cluster_hs: List[float] = []
        cluster_sizes: List[float] = []

        for g in group:
            placed = False
            for idx in range(len(clusters) - 1, max(-1, len(clusters) - 6), -1):
                tol = max(1.8, 0.35 * min(g.size, cluster_sizes[idx]))
                if abs(g.h - cluster_hs[idx]) <= tol:
                    clusters[idx].append(g)
                    n_c = len(clusters[idx])
                    cluster_hs[idx] = cluster_hs[idx] + (g.h - cluster_hs[idx]) / n_c
                    placed = True
                    break
            if not placed:
                clusters.append([g])
                cluster_hs.append(g.h)
                cluster_sizes.append(g.size)

        order = sorted(range(len(clusters)), key=lambda idx: -cluster_hs[idx])
        rows: List[List[_LineSegment]] = []
        for idx in order:
            line_glyphs = sorted(clusters[idx], key=lambda g: g.s)
            segs = _split_line_segments(line_glyphs, cluster_hs[idx], angle)
            if segs:
                rows.append(segs)
        all_lines.extend(_order_rows_xy_cut(rows))
    return tuple(all_lines)


def decode_pdf_document(
    pdf_bytes: bytes,
    styles: Dict[str, Dict[str, GlyphGeometry]],
) -> Tuple[List[DecodedPage], Dict[str, Dict]]:
    """Decode all pages and embedded cipher fonts from a public Sans AI PDF export."""
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        if doc.is_encrypted:
            raise ValueError("Encrypted PDF is not supported.")

        # Cache decoded embedded TrueType fonts by PDF xref so multi-page PDFs decode once.
        font_cache: Dict[int, Dict] = {}
        font_reports: Dict[str, Dict] = {}
        decoded_pages: List[DecodedPage] = []

        for page_idx, page in enumerate(doc, 1):
            # Map page resource name -> font descriptor dict.
            res_fonts: Dict[str, Dict] = {}
            for font_tuple in page.get_fonts(full=True):
                fxref, ext, ftype, basefont, res_name, encoding = font_tuple[:6]
                if fxref not in font_cache:
                    fname, fext, _, content = doc.extract_font(fxref)
                    if content and ftype in ("Type0", "TrueType", "CIDFontType2"):
                        tt = parse_truetype(content)
                        observed: Dict[int, GlyphGeometry] = {}
                        adv_em: Dict[int, float] = {}
                        for gid in range(1, tt.num_glyphs):
                            adv_em[gid] = tt.advances[gid] / float(tt.units_per_em)
                            geo = build_glyph_geometry(tt.contours_by_gid[gid], units_per_em=tt.units_per_em)
                            if geo is not None:
                                observed[gid] = geo
                        style_name, matches = match_against_styles(observed, styles)
                        gid_map = {gid: m.char for gid, m in matches.items()}
                        accepted_map = {gid: m.accepted for gid, m in matches.items()}
                        font_cache[fxref] = {
                            "kind": "cipher",
                            "basefont": basefont,
                            "encoding": encoding,
                            "style": style_name,
                            "gid_map": gid_map,
                            "accepted_map": accepted_map,
                            "adv_em": adv_em,
                            "matches": matches,
                            "num_glyphs": tt.num_glyphs,
                        }
                        font_reports[f"xref:{fxref}:{basefont}"] = {
                            "xref": fxref,
                            "basefont": basefont,
                            "encoding": encoding,
                            "detected_style": style_name,
                            "total_inked_glyphs": len(matches),
                            "accepted_glyphs": sum(1 for m in matches.values() if m.accepted),
                            "max_chamfer": max((m.chamfer for m in matches.values()), default=0.0),
                            "max_hausdorff": max((m.hausdorff for m in matches.values()), default=0.0),
                            "min_second_chamfer": min((m.second_chamfer for m in matches.values()), default=0.0),
                            "min_margin": min((m.margin for m in matches.values()), default=0.0),
                            "gid_map": {
                                str(gid): {
                                    "char": m.char,
                                    "chamfer": m.chamfer,
                                    "hausdorff": m.hausdorff,
                                    "second_char": m.second_char,
                                    "second_chamfer": m.second_chamfer,
                                    "accepted": m.accepted,
                                }
                                for gid, m in sorted(matches.items())
                            },
                        }
                    else:
                        font_cache[fxref] = {
                            "kind": "fallback",
                            "basefont": basefont,
                            "encoding": encoding,
                            "adv_em_default": 0.6,
                        }
                res_fonts[res_name] = font_cache[fxref]

            stream = page.read_contents()
            tokens = _tokenize_pdf_stream(stream)

            # Graphics & text state interpreter.
            ctm: Tuple[float, ...] = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
            ctm_stack: List[Tuple[float, ...]] = []
            tm: Tuple[float, ...] = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
            tlm: Tuple[float, ...] = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
            tl = 0.0
            tr = 0
            cur_font_name = ""
            cur_font_size = 0.0
            in_text = False

            operands: List[Tuple[str, object]] = []
            in_array = False
            array_items: List[Tuple[str, object]] = []

            placed_glyphs: List[PlacedGlyph] = []
            invisible_count = 0
            fallback_count = 0
            unaccepted_count = 0

            _IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

            def _emit_string(raw: bytes) -> None:
                nonlocal tm, invisible_count, fallback_count, unaccepted_count
                font_info = res_fonts.get(cur_font_name)
                if font_info is None:
                    return
                is_id_h = font_info["kind"] == "cipher" and font_info["encoding"] == "Identity-H"
                if tr == 3:
                    invisible_count += (len(raw) >> 1) if is_id_h else len(raw)
                    return

                if is_id_h:
                    if len(raw) == 2:
                        codes = ((raw[0] << 8) | raw[1],)
                    else:
                        codes = tuple((raw[k] << 8) | raw[k + 1] for k in range(0, len(raw) - 1, 2))
                else:
                    codes = raw

                m = tm if ctm == _IDENTITY else _mat_mul(tm, ctm)
                a, b, c, d, tx, ty = m
                if b == 0.0 and c == 0.0 and a > 0.0 and d > 0.0:
                    ux, uy, vx, vy = 1.0, 0.0, 0.0, 1.0
                    hscale, vscale = a, d
                    angle_bucket = 0
                else:
                    vscale = math.hypot(c, d)
                    hscale = math.hypot(a, b)
                    if vscale <= 1e-9 or hscale <= 1e-9:
                        return
                    ux, uy = d / vscale, -c / vscale
                    vx, vy = c / vscale, d / vscale
                    angle_deg = math.degrees(math.atan2(uy, ux))
                    angle_bucket = int(round(angle_deg / 5.0) * 5) % 360
                    if angle_bucket > 180:
                        angle_bucket -= 360
                eff_size = cur_font_size * vscale
                base_s = tx * ux + ty * uy
                cursor_s = base_s
                baseline_h = tx * vx + ty * vy

                is_cipher_font = font_info["kind"] == "cipher"
                if is_cipher_font:
                    gid_map = font_info["gid_map"]
                    acc_map = font_info["accepted_map"]
                    adv_map = font_info["adv_em"]
                else:
                    fb_adv_em = font_info["adv_em_default"]

                for code in codes:
                    if is_cipher_font:
                        ch = gid_map.get(code)
                        local_adv = adv_map.get(code, 0.6) * cur_font_size
                        adv = local_adv * hscale
                        if ch is None:
                            cursor_s += adv
                            tm = (tm[0], tm[1], tm[2], tm[3], tm[4] + local_adv * tm[0], tm[5] + local_adv * tm[1])
                            continue
                        accepted = acc_map.get(code, False)
                        if not accepted:
                            unaccepted_count += 1
                            ch = "\uFFFD"
                        is_cipher = True
                    else:
                        ch = bytes([code]).decode("cp1252", errors="replace")
                        local_adv = fb_adv_em * cur_font_size
                        adv = local_adv * hscale
                        accepted = True
                        is_cipher = False
                        if ch.strip():
                            fallback_count += 1
                        else:
                            cursor_s += adv
                            tm = (tm[0], tm[1], tm[2], tm[3], tm[4] + local_adv * tm[0], tm[5] + local_adv * tm[1])
                            continue

                    ds = cursor_s - base_s
                    placed_glyphs.append(
                        PlacedGlyph(
                            char=ch,
                            x=tx + ux * ds,
                            y=ty + uy * ds,
                            s=cursor_s,
                            h=baseline_h,
                            adv=adv,
                            size=eff_size,
                            angle_bucket=angle_bucket,
                            source_font=cur_font_name,
                            is_cipher=is_cipher,
                            accepted=accepted,
                        )
                    )
                    cursor_s += adv
                    tm = (tm[0], tm[1], tm[2], tm[3], tm[4] + local_adv * tm[0], tm[5] + local_adv * tm[1])

            for kind, val in tokens:
                if kind == "array_start":
                    in_array = True
                    array_items = []
                    continue
                if kind == "array_end":
                    in_array = False
                    operands.append(("array", array_items))
                    array_items = []
                    continue
                if in_array:
                    array_items.append((kind, val))
                    continue
                if kind != "op":
                    operands.append((kind, val))
                    continue

                op = str(val)
                if op == "q":
                    ctm_stack.append(ctm)
                elif op == "Q":
                    if ctm_stack:
                        ctm = ctm_stack.pop()
                elif op == "cm" and len(operands) >= 6:
                    nums = tuple(float(x[1]) for x in operands[-6:])
                    ctm = _mat_mul(nums, ctm)
                elif op == "BT":
                    in_text = True
                    tm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
                    tlm = tm
                elif op == "ET":
                    in_text = False
                elif op == "Tf" and len(operands) >= 2:
                    cur_font_name = str(operands[-2][1])
                    cur_font_size = float(operands[-1][1])
                elif op == "Tr" and operands:
                    tr = int(float(operands[-1][1]))
                elif op == "TL" and operands:
                    tl = float(operands[-1][1])
                elif op == "Tm" and len(operands) >= 6:
                    tm = tuple(float(x[1]) for x in operands[-6:])
                    tlm = tm
                elif op in ("Td", "TD") and len(operands) >= 2:
                    dx, dy = float(operands[-2][1]), float(operands[-1][1])
                    if op == "TD":
                        tl = -dy
                    tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, dx, dy), tlm)
                    tm = tlm
                elif op == "T*":
                    tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -tl), tlm)
                    tm = tlm
                elif op == "Tj" and in_text and operands and operands[-1][0] == "bytes":
                    _emit_string(operands[-1][1])  # type: ignore[arg-type]
                elif op == "'" and in_text and operands and operands[-1][0] == "bytes":
                    tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -tl), tlm)
                    tm = tlm
                    _emit_string(operands[-1][1])  # type: ignore[arg-type]
                elif op == '"' and in_text and len(operands) >= 3 and operands[-1][0] == "bytes":
                    tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -tl), tlm)
                    tm = tlm
                    _emit_string(operands[-1][1])  # type: ignore[arg-type]
                elif op == "TJ" and in_text and operands and operands[-1][0] == "array":
                    for item_kind, item_val in operands[-1][1]:  # type: ignore[union-attr]
                        if item_kind == "bytes":
                            _emit_string(item_val)
                        elif item_kind == "num":
                            # Positive TJ adjustment moves left; negative moves right.
                            shift = -(float(item_val) / 1000.0) * cur_font_size
                            tm = _mat_mul((1.0, 0.0, 0.0, 1.0, shift, 0.0), tm)
                operands.clear()

            lines = _reconstruct_lines(placed_glyphs)
            decoded_pages.append(
                DecodedPage(
                    page_number=page_idx,
                    width_pt=round(float(page.rect.width), 2),
                    height_pt=round(float(page.rect.height), 2),
                    lines=lines,
                    visible_glyph_count=len(placed_glyphs),
                    invisible_glyph_count=invisible_count,
                    fallback_glyph_count=fallback_count,
                    unaccepted_glyph_count=unaccepted_count,
                )
            )
        return decoded_pages, font_reports
    finally:
        doc.close()
