"""Pure-Python TrueType (sfnt) contour extractor, Bezier curve sampler and optimal glyph matcher.

Operates strictly on vector outline geometry from TrueType glyf/loca/cmap/hmtx tables.
No rasterisation, no OCR, no third-party font or numeric dependencies required.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

try:
    import numpy as _np  # type: ignore
except ImportError:
    _np = None

# TrueType simple-glyph flag bits.
_ON_CURVE = 0x01
_X_SHORT = 0x02
_Y_SHORT = 0x04
_REPEAT = 0x08
_X_SAME = 0x10
_Y_SAME = 0x20

# TrueType composite-glyph component flag bits.
_ARG_1_AND_2_ARE_WORDS = 0x0001
_ARGS_ARE_XY_VALUES = 0x0002
_WE_HAVE_A_SCALE = 0x0008
_MORE_COMPONENTS = 0x0020
_WE_HAVE_AN_X_AND_Y_SCALE = 0x0040
_WE_HAVE_A_TWO_BY_TWO = 0x0080

Point2D = Tuple[float, float]
ContourPoint = Tuple[float, float, bool]
BBox = Tuple[float, float, float, float]


@dataclass(frozen=True)
class ParsedTrueType:
    """Minimal structural representation of an embedded TrueType sfnt font."""

    units_per_em: int
    num_glyphs: int
    advances: Tuple[int, ...]
    cmap: Dict[int, int]  # Unicode codepoint -> GID
    contours_by_gid: Tuple[Tuple[Tuple[ContourPoint, ...], ...], ...]
    names: Dict[int, str]


@dataclass(frozen=True)
class GlyphGeometry:
    """Normalised 1000-UPM vector curve representation of a single glyph."""

    contour_count: int
    bbox: BBox
    coarse_points: Tuple[Point2D, ...]
    fine_points: Tuple[Point2D, ...]


@dataclass(frozen=True)
class GlyphMatch:
    """Recovered mapping and geometric separation metrics for one glyph."""

    char: str
    chamfer: float
    hausdorff: float
    second_char: str
    second_chamfer: float
    accepted: bool

    @property
    def margin(self) -> float:
        return self.second_chamfer - self.chamfer

    @property
    def ratio(self) -> float:
        return self.second_chamfer / max(self.chamfer, 0.05)


def _read_table_directory(data: bytes) -> Dict[str, bytes]:
    if len(data) < 12:
        raise ValueError("Truncated sfnt header.")
    sfnt_version, num_tables = struct.unpack_from(">IH", data, 0)
    if sfnt_version not in (0x00010000, 0x74727565):  # 1.0 or 'true'
        raise ValueError(f"Unsupported sfnt signature: 0x{sfnt_version:08x}")
    if 12 + num_tables * 16 > len(data):
        raise ValueError("Truncated sfnt table directory.")
    tables: Dict[str, bytes] = {}
    for index in range(num_tables):
        off = 12 + index * 16
        tag = data[off : off + 4].decode("latin1")
        _, table_offset, table_length = struct.unpack_from(">III", data, off + 4)
        if table_offset + table_length > len(data):
            raise ValueError(f"Truncated sfnt table {tag!r}.")
        tables[tag] = data[table_offset : table_offset + table_length]
    return tables


def _parse_cmap(table: bytes) -> Dict[int, int]:
    if len(table) < 4:
        return {}
    _, num_subtables = struct.unpack_from(">HH", table, 0)
    candidates: List[Tuple[int, int]] = []
    for index in range(num_subtables):
        pos = 4 + index * 8
        if pos + 8 > len(table):
            break
        platform_id, encoding_id, sub_offset = struct.unpack_from(">HHI", table, pos)
        if sub_offset + 2 > len(table):
            continue
        fmt = struct.unpack_from(">H", table, sub_offset)[0]
        priority = {
            (3, 10, 12): 0,
            (0, 4, 12): 1,
            (0, 6, 12): 2,
            (3, 1, 4): 3,
            (0, 3, 4): 4,
            (0, 0, 4): 5,
            (1, 0, 0): 6,
            (1, 0, 6): 7,
        }.get((platform_id, encoding_id, fmt), 10 + (0 if fmt == 12 else 1 if fmt == 4 else 5))
        candidates.append((priority, sub_offset))
    candidates.sort()

    for _, sub_offset in candidates:
        fmt = struct.unpack_from(">H", table, sub_offset)[0]
        if fmt == 12 and sub_offset + 16 <= len(table):
            num_groups = struct.unpack_from(">I", table, sub_offset + 12)[0]
            mapping: Dict[int, int] = {}
            base = sub_offset + 16
            for g in range(num_groups):
                pos = base + g * 12
                if pos + 12 > len(table):
                    break
                start_cp, end_cp, start_gid = struct.unpack_from(">III", table, pos)
                for cp in range(start_cp, end_cp + 1):
                    mapping[cp] = start_gid + (cp - start_cp)
            if mapping:
                return mapping
        elif fmt == 4 and sub_offset + 14 <= len(table):
            seg_count = struct.unpack_from(">H", table, sub_offset + 6)[0] // 2
            end_off = sub_offset + 14
            start_off = end_off + seg_count * 2 + 2
            delta_off = start_off + seg_count * 2
            range_off = delta_off + seg_count * 2
            if range_off + seg_count * 2 > len(table):
                continue
            mapping = {}
            for seg in range(seg_count):
                end_cp = struct.unpack_from(">H", table, end_off + seg * 2)[0]
                start_cp = struct.unpack_from(">H", table, start_off + seg * 2)[0]
                id_delta = struct.unpack_from(">h", table, delta_off + seg * 2)[0]
                ro_pos = range_off + seg * 2
                id_range_offset = struct.unpack_from(">H", table, ro_pos)[0]
                if start_cp == 0xFFFF and end_cp == 0xFFFF:
                    continue
                for cp in range(start_cp, end_cp + 1):
                    if id_range_offset == 0:
                        gid = (cp + id_delta) & 0xFFFF
                    else:
                        glyph_idx_pos = ro_pos + id_range_offset + (cp - start_cp) * 2
                        if glyph_idx_pos + 2 > len(table):
                            continue
                        raw_gid = struct.unpack_from(">H", table, glyph_idx_pos)[0]
                        gid = (raw_gid + id_delta) & 0xFFFF if raw_gid != 0 else 0
                    if gid != 0:
                        mapping[cp] = gid
            if mapping:
                return mapping
        elif fmt == 6 and sub_offset + 10 <= len(table):
            first_code, entry_count = struct.unpack_from(">HH", table, sub_offset + 6)
            mapping = {}
            for i in range(entry_count):
                pos = sub_offset + 10 + i * 2
                if pos + 2 > len(table):
                    break
                gid = struct.unpack_from(">H", table, pos)[0]
                if gid != 0:
                    mapping[first_code + i] = gid
            if mapping:
                return mapping
        elif fmt == 0 and sub_offset + 262 <= len(table):
            return {cp: table[sub_offset + 6 + cp] for cp in range(256) if table[sub_offset + 6 + cp] != 0}
    return {}


def _parse_name(table: bytes) -> Dict[int, str]:
    if len(table) < 6:
        return {}
    _, count, string_offset = struct.unpack_from(">HHH", table, 0)
    names: Dict[int, str] = {}
    for index in range(count):
        pos = 6 + index * 12
        if pos + 12 > len(table):
            break
        platform_id, encoding_id, _, name_id, length, offset = struct.unpack_from(">HHHHHH", table, pos)
        start = string_offset + offset
        raw = table[start : start + length]
        if len(raw) != length:
            continue
        if platform_id == 3 or (platform_id == 0):
            try:
                text = raw.decode("utf-16-be")
            except UnicodeDecodeError:
                continue
            names[name_id] = text
        elif platform_id == 1 and name_id not in names:
            names[name_id] = raw.decode("mac_roman", errors="replace")
    return names


def _decode_simple_glyph(raw: bytes, num_contours: int) -> Tuple[Tuple[ContourPoint, ...], ...]:
    if num_contours <= 0 or len(raw) < 10 + num_contours * 2 + 2:
        return ()
    ends = struct.unpack_from(f">{num_contours}H", raw, 10)
    num_points = ends[-1] + 1
    pos = 10 + num_contours * 2
    instr_len = struct.unpack_from(">H", raw, pos)[0]
    pos += 2 + instr_len

    flags: List[int] = []
    while len(flags) < num_points:
        if pos >= len(raw):
            raise ValueError("Truncated glyph flags.")
        flag = raw[pos]
        pos += 1
        flags.append(flag)
        if flag & _REPEAT:
            if pos >= len(raw):
                raise ValueError("Truncated glyph repeat count.")
            repeat = raw[pos]
            pos += 1
            flags.extend([flag] * repeat)
    if len(flags) != num_points:
        flags = flags[:num_points]

    xs: List[int] = []
    x = 0
    for flag in flags:
        if flag & _X_SHORT:
            dx = raw[pos]
            pos += 1
            x += dx if (flag & _X_SAME) else -dx
        elif not (flag & _X_SAME):
            dx = struct.unpack_from(">h", raw, pos)[0]
            pos += 2
            x += dx
        xs.append(x)

    ys: List[int] = []
    y = 0
    for flag in flags:
        if flag & _Y_SHORT:
            dy = raw[pos]
            pos += 1
            y += dy if (flag & _Y_SAME) else -dy
        elif not (flag & _Y_SAME):
            dy = struct.unpack_from(">h", raw, pos)[0]
            pos += 2
            y += dy
        ys.append(y)

    contours: List[Tuple[ContourPoint, ...]] = []
    start = 0
    for end in ends:
        pts = tuple((float(xs[i]), float(ys[i]), bool(flags[i] & _ON_CURVE)) for i in range(start, end + 1))
        contours.append(pts)
        start = end + 1
    return tuple(contours)


def _decode_glyph_recursive(
    gid: int,
    glyf: bytes,
    offsets: Sequence[int],
    cache: Dict[int, Tuple[Tuple[ContourPoint, ...], ...]],
    visiting: set,
) -> Tuple[Tuple[ContourPoint, ...], ...]:
    if gid in cache:
        return cache[gid]
    if gid in visiting or gid < 0 or gid + 1 >= len(offsets):
        return ()
    start, end = offsets[gid], offsets[gid + 1]
    if end <= start or end > len(glyf):
        cache[gid] = ()
        return ()
    raw = glyf[start:end]
    if len(raw) < 10:
        cache[gid] = ()
        return ()
    num_contours = struct.unpack_from(">h", raw, 0)[0]
    if num_contours >= 0:
        result = _decode_simple_glyph(raw, num_contours)
        cache[gid] = result
        return result

    # Composite glyph support.
    visiting.add(gid)
    contours: List[Tuple[ContourPoint, ...]] = []
    pos = 10
    while pos + 4 <= len(raw):
        comp_flags, comp_gid = struct.unpack_from(">HH", raw, pos)
        pos += 4
        if comp_flags & _ARG_1_AND_2_ARE_WORDS:
            fmt = ">hh" if (comp_flags & _ARGS_ARE_XY_VALUES) else ">HH"
            arg1, arg2 = struct.unpack_from(fmt, raw, pos)
            pos += 4
        else:
            fmt = ">bb" if (comp_flags & _ARGS_ARE_XY_VALUES) else ">BB"
            arg1, arg2 = struct.unpack_from(fmt, raw, pos)
            pos += 2
        a, b, c, d = 1.0, 0.0, 0.0, 1.0
        if comp_flags & _WE_HAVE_A_SCALE:
            s = struct.unpack_from(">h", raw, pos)[0] / 16384.0
            a, d = s, s
            pos += 2
        elif comp_flags & _WE_HAVE_AN_X_AND_Y_SCALE:
            sx, sy = struct.unpack_from(">hh", raw, pos)
            a, d = sx / 16384.0, sy / 16384.0
            pos += 4
        elif comp_flags & _WE_HAVE_A_TWO_BY_TWO:
            xx, xy, yx, yy = struct.unpack_from(">hhhh", raw, pos)
            a, b, c, d = xx / 16384.0, xy / 16384.0, yx / 16384.0, yy / 16384.0
            pos += 8
        tx, ty = (float(arg1), float(arg2)) if (comp_flags & _ARGS_ARE_XY_VALUES) else (0.0, 0.0)
        sub_contours = _decode_glyph_recursive(comp_gid, glyf, offsets, cache, visiting)
        for sub in sub_contours:
            contours.append(tuple((a * x + c * y + tx, b * x + d * y + ty, on) for x, y, on in sub))
        if not (comp_flags & _MORE_COMPONENTS):
            break
    visiting.discard(gid)
    result = tuple(contours)
    cache[gid] = result
    return result


def parse_truetype(data: bytes) -> ParsedTrueType:
    """Parse an embedded TrueType font directly from its raw sfnt bytes."""
    tables = _read_table_directory(data)
    for required in ("head", "maxp", "hhea", "hmtx", "loca", "glyf"):
        if required not in tables:
            raise ValueError(f"TrueType font is missing required table {required!r}.")

    head = tables["head"]
    maxp = tables["maxp"]
    hhea = tables["hhea"]
    hmtx = tables["hmtx"]
    loca = tables["loca"]
    glyf = tables["glyf"]

    if len(head) < 54 or len(maxp) < 6 or len(hhea) < 36:
        raise ValueError("Truncated TrueType header tables.")

    units_per_em = struct.unpack_from(">H", head, 18)[0]
    if units_per_em <= 0:
        raise ValueError("Invalid unitsPerEm in head table.")
    index_to_loc_format = struct.unpack_from(">h", head, 50)[0]
    num_glyphs = struct.unpack_from(">H", maxp, 4)[0]
    num_h_metrics = struct.unpack_from(">H", hhea, 34)[0]

    if index_to_loc_format == 0:
        if len(loca) < (num_glyphs + 1) * 2:
            raise ValueError("Truncated short loca table.")
        offsets = [struct.unpack_from(">H", loca, i * 2)[0] * 2 for i in range(num_glyphs + 1)]
    elif index_to_loc_format == 1:
        if len(loca) < (num_glyphs + 1) * 4:
            raise ValueError("Truncated long loca table.")
        offsets = [struct.unpack_from(">I", loca, i * 4)[0] for i in range(num_glyphs + 1)]
    else:
        raise ValueError(f"Unsupported indexToLocFormat: {index_to_loc_format}")

    advances: List[int] = []
    last_adv = 0
    for gid in range(num_glyphs):
        metric_idx = min(gid, max(num_h_metrics - 1, 0))
        pos = metric_idx * 4
        if pos + 2 <= len(hmtx):
            last_adv = struct.unpack_from(">H", hmtx, pos)[0]
        advances.append(last_adv)

    cache: Dict[int, Tuple[Tuple[ContourPoint, ...], ...]] = {}
    contours_by_gid = tuple(
        _decode_glyph_recursive(gid, glyf, offsets, cache, set()) for gid in range(num_glyphs)
    )
    cmap = _parse_cmap(tables["cmap"]) if "cmap" in tables else {}
    names = _parse_name(tables["name"]) if "name" in tables else {}

    return ParsedTrueType(
        units_per_em=units_per_em,
        num_glyphs=num_glyphs,
        advances=tuple(advances),
        cmap=cmap,
        contours_by_gid=contours_by_gid,
        names=names,
    )


def sample_contours(
    contours: Sequence[Sequence[ContourPoint]],
    units_per_em: int = 1000,
    step: float = 10.0,
) -> Tuple[Point2D, ...]:
    """Sample exact TrueType quadratic Bezier contours in 1000-UPM vector space."""
    scale = 1000.0 / float(units_per_em)
    points: List[Point2D] = []
    for raw_contour in contours:
        if not raw_contour:
            continue
        contour = [(x * scale, y * scale, on) for x, y, on in raw_contour]
        explicit: List[ContourPoint] = []
        n = len(contour)
        for i in range(n):
            p = contour[i]
            q = contour[(i + 1) % n]
            explicit.append(p)
            if (not p[2]) and (not q[2]):
                explicit.append(((p[0] + q[0]) * 0.5, (p[1] + q[1]) * 0.5, True))
        first_on = next((i for i, pt in enumerate(explicit) if pt[2]), -1)
        if first_on < 0:
            p0, p1 = explicit[-1], explicit[0]
            explicit = [((p0[0] + p1[0]) * 0.5, (p0[1] + p1[1]) * 0.5, True)] + explicit
            first_on = 0
        ring = explicit[first_on:] + explicit[:first_on]
        m = len(ring)
        i = 0
        while i < m:
            p0 = ring[i]
            p1 = ring[(i + 1) % m]
            if p1[2]:
                dx, dy = p1[0] - p0[0], p1[1] - p0[1]
                k = max(1, int(math.ceil(math.hypot(dx, dy) / step)))
                inv_k = 1.0 / k
                for s in range(k):
                    t = s * inv_k
                    points.append((p0[0] + dx * t, p0[1] + dy * t))
                i += 1
            else:
                p2 = ring[(i + 2) % m]
                approx_len = math.hypot(p1[0] - p0[0], p1[1] - p0[1]) + math.hypot(p2[0] - p1[0], p2[1] - p1[1])
                k = max(2, int(math.ceil(approx_len / step)))
                inv_k = 1.0 / k
                for s in range(k):
                    t = s * inv_k
                    u = 1.0 - t
                    uu, two_ut, tt = u * u, 2.0 * u * t, t * t
                    points.append(
                        (
                            uu * p0[0] + two_ut * p1[0] + tt * p2[0],
                            uu * p0[1] + two_ut * p1[1] + tt * p2[1],
                        )
                    )
                i += 2
    return tuple(points)


def build_glyph_geometry(
    contours: Sequence[Sequence[ContourPoint]],
    units_per_em: int = 1000,
    coarse_step: float = 40.0,
    fine_step: float = 12.0,
) -> Optional[GlyphGeometry]:
    """Compute bounding box, coarse points and fine points for one inked glyph."""
    fine = sample_contours(contours, units_per_em=units_per_em, step=fine_step)
    if not fine:
        return None
    coarse = sample_contours(contours, units_per_em=units_per_em, step=coarse_step)
    xs = [p[0] for p in fine]
    ys = [p[1] for p in fine]
    return GlyphGeometry(
        contour_count=len(contours),
        bbox=(min(xs), min(ys), max(xs), max(ys)),
        coarse_points=coarse,
        fine_points=fine,
    )


def geometry_from_points(points: Sequence[Point2D], contour_count: int = 0) -> GlyphGeometry:
    """Wrap stored atlas 2D contour points into a GlyphGeometry."""
    fine = tuple((float(x), float(y)) for x, y in points)
    if not fine:
        raise ValueError("Empty glyph point list.")
    stride = max(1, len(fine) // 36)
    coarse = fine[::stride]
    xs = [p[0] for p in fine]
    ys = [p[1] for p in fine]
    return GlyphGeometry(
        contour_count=contour_count,
        bbox=(min(xs), min(ys), max(xs), max(ys)),
        coarse_points=coarse,
        fine_points=fine,
    )


def _directed_distances(a: Sequence[Point2D], b: Sequence[Point2D]) -> Tuple[float, float]:
    """Return (mean_dist, max_dist) from every point in a to its nearest point in b."""
    total = 0.0
    worst = 0.0
    for ax, ay in a:
        best_sq = 1e18
        for bx, by in b:
            dx = ax - bx
            dy = ay - by
            d2 = dx * dx + dy * dy
            if d2 < best_sq:
                best_sq = d2
        d = math.sqrt(best_sq)
        total += d
        if d > worst:
            worst = d
    return total / len(a), worst


def _indexed_directed_distances(
    a: Sequence[Point2D],
    b: Sequence[Point2D],
    grid: Dict[Tuple[int, int], List[Point2D]],
    cell: float,
) -> Tuple[float, float]:
    """Fast exact nearest-point distance using a 2D spatial grid on b."""
    inv_cell = 1.0 / cell
    total = 0.0
    worst = 0.0
    for ax, ay in a:
        gx = int(math.floor(ax * inv_cell))
        gy = int(math.floor(ay * inv_cell))
        best_sq = 1e18
        # Check 3x3 neighbourhood first; guarantees exact answer if best_sq <= cell^2.
        for dx_cell in (-1, 0, 1):
            cx = gx + dx_cell
            for dy_cell in (-1, 0, 1):
                bucket = grid.get((cx, gy + dy_cell))
                if not bucket:
                    continue
                for bx, by in bucket:
                    dx = ax - bx
                    dy = ay - by
                    d2 = dx * dx + dy * dy
                    if d2 < best_sq:
                        best_sq = d2
        if best_sq > cell * cell:
            # Fallback to exact full scan for points farther than one cell.
            for bx, by in b:
                dx = ax - bx
                dy = ay - by
                d2 = dx * dx + dy * dy
                if d2 < best_sq:
                    best_sq = d2
        d = math.sqrt(best_sq)
        total += d
        if d > worst:
            worst = d
    return total / len(a), worst


def _build_grid(points: Sequence[Point2D], cell: float = 24.0) -> Dict[Tuple[int, int], List[Point2D]]:
    inv_cell = 1.0 / cell
    grid: Dict[Tuple[int, int], List[Point2D]] = {}
    for pt in points:
        key = (int(math.floor(pt[0] * inv_cell)), int(math.floor(pt[1] * inv_cell)))
        grid.setdefault(key, []).append(pt)
    return grid


def _np_chamfer_and_hausdorff(arr_a, arr_b) -> Tuple[float, float]:
    dx = arr_a[:, 0:1] - arr_b[:, 0:1].T
    dy = arr_a[:, 1:2] - arr_b[:, 1:2].T
    d2 = dx * dx + dy * dy
    min_ab = _np.sqrt(_np.min(d2, axis=1))
    min_ba = _np.sqrt(_np.min(d2, axis=0))
    return 0.5 * (float(min_ab.mean()) + float(min_ba.mean())), float(max(min_ab.max(), min_ba.max()))


def chamfer_and_hausdorff(
    a: Sequence[Point2D],
    b: Sequence[Point2D],
    grid_a: Optional[Dict[Tuple[int, int], List[Point2D]]] = None,
    grid_b: Optional[Dict[Tuple[int, int], List[Point2D]]] = None,
    cell: float = 36.0,
) -> Tuple[float, float]:
    """Exact symmetric Chamfer (mean nearest-point) and Hausdorff (max nearest-point) distances."""
    if not a or not b:
        return 1e6, 1e6
    if _np is not None:
        return _np_chamfer_and_hausdorff(_np.asarray(a, dtype=_np.float64), _np.asarray(b, dtype=_np.float64))
    if grid_b is not None:
        m_ab, h_ab = _indexed_directed_distances(a, b, grid_b, cell)
    else:
        m_ab, h_ab = _directed_distances(a, b)
    if grid_a is not None:
        m_ba, h_ba = _indexed_directed_distances(b, a, grid_a, cell)
    else:
        m_ba, h_ba = _directed_distances(b, a)
    return 0.5 * (m_ab + m_ba), max(h_ab, h_ba)


def _bbox_lower_bound(b1: BBox, b2: BBox) -> float:
    return max(
        abs(b1[0] - b2[0]),
        abs(b1[1] - b2[1]),
        abs(b1[2] - b2[2]),
        abs(b1[3] - b2[3]),
    )


def hungarian_rectangular(cost: Sequence[Sequence[float]]) -> List[int]:
    """Minimum-weight injective assignment for an R x C matrix with R <= C (1-indexed Kuhn-Munkres)."""
    n_rows = len(cost)
    if n_rows == 0:
        return []
    n_cols = len(cost[0])
    if n_rows > n_cols:
        raise ValueError("Hungarian rectangular solver requires rows <= cols.")
    u = [0.0] * (n_rows + 1)
    v = [0.0] * (n_cols + 1)
    p = [0] * (n_cols + 1)
    way = [0] * (n_cols + 1)

    for i in range(1, n_rows + 1):
        p[0] = i
        j0 = 0
        minv = [float("inf")] * (n_cols + 1)
        used = [False] * (n_cols + 1)
        row_i = cost[i - 1]
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = float("inf")
            j1 = 0
            row_i0 = cost[i0 - 1]
            u_i0 = u[i0]
            for j in range(1, n_cols + 1):
                if not used[j]:
                    cur = row_i0[j - 1] - u_i0 - v[j]
                    if cur < minv[j]:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta:
                        delta = minv[j]
                        j1 = j
            for j in range(n_cols + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break

    assignment = [-1] * n_rows
    for j in range(1, n_cols + 1):
        if p[j] > 0:
            assignment[p[j] - 1] = j - 1
    return assignment


def match_glyphs_to_atlas(
    observed: Dict[int, GlyphGeometry],
    atlas: Dict[str, GlyphGeometry],
    *,
    max_chamfer: float = 6.5,
    min_margin: float = 2.5,
    min_ratio: float = 1.6,
    top_k_fine: int = 5,
) -> Dict[int, GlyphMatch]:
    """Globally match observed glyph outlines (by key = codepoint or GID) to an atlas.

    Uses coarse-to-fine exact symmetric Chamfer distance on 2D quadratic Bezier contours
    followed by optimal injective bipartite matching (Hungarian algorithm).
    """
    keys = sorted(observed.keys())
    chars = sorted(atlas.keys())
    if not keys or not chars:
        return {}

    cell = 36.0
    use_np = _np is not None
    atlas_grids = {} if use_np else {ch: _build_grid(atlas[ch].fine_points, cell=cell) for ch in chars}
    ref_coarse_np = [_np.asarray(atlas[ch].coarse_points, dtype=_np.float64) for ch in chars] if use_np else []
    ref_fine_np = [_np.asarray(atlas[ch].fine_points, dtype=_np.float64) for ch in chars] if use_np else []
    obs_coarse_np = [_np.asarray(observed[k].coarse_points, dtype=_np.float64) for k in keys] if use_np else []
    obs_fine_np = [_np.asarray(observed[k].fine_points, dtype=_np.float64) for k in keys] if use_np else []

    n_obs = len(keys)
    n_ref = len(chars)
    cost_matrix: List[List[float]] = []
    fine_cache: List[Dict[int, Tuple[float, float]]] = []

    for row_idx, key in enumerate(keys):
        obs_geo = observed[key]
        obs_grid = None if use_np else _build_grid(obs_geo.fine_points, cell=cell)
        coarse_scores: List[Tuple[float, int]] = []
        row: List[float] = [0.0] * n_ref
        for j, ch in enumerate(chars):
            ref_geo = atlas[ch]
            bb_diff = _bbox_lower_bound(obs_geo.bbox, ref_geo.bbox)
            if bb_diff > 45.0:
                c_dist = 40.0 + bb_diff
            elif use_np:
                c_dist, _ = _np_chamfer_and_hausdorff(obs_coarse_np[row_idx], ref_coarse_np[j])
            else:
                c_dist, _ = chamfer_and_hausdorff(obs_geo.coarse_points, ref_geo.coarse_points)
            row[j] = c_dist
            coarse_scores.append((c_dist, j))
        coarse_scores.sort()

        fine_for_row: Dict[int, Tuple[float, float]] = {}
        for _, j in coarse_scores[: min(top_k_fine, n_ref)]:
            if use_np:
                ch_dist, h_dist = _np_chamfer_and_hausdorff(obs_fine_np[row_idx], ref_fine_np[j])
            else:
                ch = chars[j]
                ch_dist, h_dist = chamfer_and_hausdorff(
                    obs_geo.fine_points,
                    atlas[ch].fine_points,
                    grid_a=obs_grid,
                    grid_b=atlas_grids.get(ch),
                    cell=cell,
                )
            row[j] = ch_dist
            fine_for_row[j] = (ch_dist, h_dist)

        cost_matrix.append(row)
        fine_cache.append(fine_for_row)

    if n_obs <= n_ref:
        assigned_cols = hungarian_rectangular(cost_matrix)
    else:
        assigned_cols = [min(range(n_ref), key=lambda j, r=row: r[j]) for row in cost_matrix]

    results: Dict[int, GlyphMatch] = {}
    for row_idx, key in enumerate(keys):
        obs_geo = observed[key]
        obs_grid = None if use_np else _build_grid(obs_geo.fine_points, cell=cell)
        chosen_j = assigned_cols[row_idx]
        chosen_ch = chars[chosen_j]
        if chosen_j in fine_cache[row_idx]:
            best_chamfer, best_hausdorff = fine_cache[row_idx][chosen_j]
        elif use_np:
            best_chamfer, best_hausdorff = _np_chamfer_and_hausdorff(obs_fine_np[row_idx], ref_fine_np[chosen_j])
        else:
            best_chamfer, best_hausdorff = chamfer_and_hausdorff(
                obs_geo.fine_points,
                atlas[chosen_ch].fine_points,
                grid_a=obs_grid,
                grid_b=atlas_grids.get(chosen_ch),
                cell=cell,
            )

        alt_candidates = sorted(
            (cost_matrix[row_idx][j], j) for j in range(n_ref) if j != chosen_j
        )[:2]
        second_chamfer = 1e6
        second_ch = ""
        for _, alt_j in alt_candidates:
            if alt_j in fine_cache[row_idx]:
                d_alt = fine_cache[row_idx][alt_j][0]
            elif use_np:
                d_alt, _ = _np_chamfer_and_hausdorff(obs_fine_np[row_idx], ref_fine_np[alt_j])
            else:
                d_alt, _ = chamfer_and_hausdorff(
                    obs_geo.fine_points,
                    atlas[chars[alt_j]].fine_points,
                    grid_a=obs_grid,
                    grid_b=atlas_grids.get(chars[alt_j]),
                    cell=cell,
                )
            if d_alt < second_chamfer:
                second_chamfer = d_alt
                second_ch = chars[alt_j]

        margin = second_chamfer - best_chamfer
        ratio = second_chamfer / max(best_chamfer, 0.05)
        accepted = best_chamfer <= max_chamfer and margin >= min_margin and ratio >= min_ratio

        results[key] = GlyphMatch(
            char=chosen_ch,
            chamfer=round(best_chamfer, 3),
            hausdorff=round(best_hausdorff, 3),
            second_char=second_ch,
            second_chamfer=round(second_chamfer, 3),
            accepted=accepted,
        )
    return results
