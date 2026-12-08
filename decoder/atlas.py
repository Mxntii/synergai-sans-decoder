"""First-party vector-contour atlas and black-box public Web-export calibrator.

Calibrates Sans AI glyph contour signatures strictly from public Web HTML exports
of the 76-character calibration alphabet, without reading Sans AI's extension code
or template font binaries.
"""

from __future__ import annotations

import base64
import hashlib
import html as html_lib
import json
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from .ttf_contours import (
    GlyphGeometry,
    GlyphMatch,
    Point2D,
    geometry_from_points,
    match_glyphs_to_atlas,
    parse_truetype,
    sample_contours,
)

# The 76 printable characters covered by Sans AI 4.5.8 cipher fonts.
CALIBRATION_CHARS: Tuple[str, ...] = (
    "!", '"', "'", ",", "-", ".",
    "0", "1", "2", "3", "4", "5", "6", "7", "8", "9",
    ":", ";", "?",
    "A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K", "L", "M",
    "N", "O", "P", "Q", "R", "S", "T", "U", "V", "W", "X", "Y", "Z",
    "a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k", "l", "m",
    "n", "o", "p", "q", "r", "s", "t", "u", "v", "w", "x", "y", "z",
    "\u2014", "\u2018", "\u2019", "\u201C", "\u201D",
)

# Space-separated so Sans AI's perturb() inserts zero bidi reversals and zero ZW gaps.
CALIBRATION_TEXT: str = " ".join(CALIBRATION_CHARS)

DEFAULT_ATLAS_PATH = Path(__file__).resolve().with_name("atlas_regular.json")

_FONT_FACE_RE = re.compile(
    r"@font-face\s*\{([^}]*)\}",
    re.IGNORECASE | re.DOTALL,
)
_FAMILY_RE = re.compile(r"font-family\s*:\s*['\"]?([^;'\"\s}]+)['\"]?", re.IGNORECASE)
_DATA_URI_RE = re.compile(r"url\(\s*['\"]?data:[^;,]*;base64,([A-Za-z0-9+/=\s]+)['\"]?\s*\)", re.IGNORECASE)


class _SnippetParser(HTMLParser):
    """Extract inline <style> sheets and visible text blocks from a public HTML export."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.styles: List[str] = []
        self.blocks: List[Tuple[str, bool, str]] = []  # (classes, aria_hidden, text)
        self._in_style = False
        self._style_chunks: List[str] = []
        self._div_stack: List[Tuple[str, bool, List[str]]] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "style":
            self._in_style = True
            self._style_chunks = []
        elif t in ("div", "span", "p", "article", "section"):
            classes = attr_map.get("class", "")
            aria_hidden = attr_map.get("aria-hidden", "").strip().lower() == "true"
            self._div_stack.append((classes, aria_hidden, []))
        elif t == "br" and self._div_stack:
            self._div_stack[-1][2].append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "style" and self._in_style:
            self._styles_append("".join(self._style_chunks))
            self._in_style = False
            self._style_chunks = []
        elif t in ("div", "span", "p", "article", "section") and self._div_stack:
            classes, aria_hidden, chunks = self._div_stack.pop()
            text = html_lib.unescape("".join(chunks))
            self.blocks.append((classes, aria_hidden, text))

    def _styles_append(self, css: str) -> None:
        self.styles.append(css)

    def handle_data(self, data: str) -> None:
        if self._in_style:
            self._style_chunks.append(data)
        elif self._div_stack:
            self._div_stack[-1][2].append(data)

    def handle_entityref(self, name: str) -> None:
        raw = f"&{name};"
        if self._in_style:
            self._style_chunks.append(raw)
        elif self._div_stack:
            self._div_stack[-1][2].append(raw)

    def handle_charref(self, name: str) -> None:
        raw = f"&#{name};"
        if self._in_style:
            self._style_chunks.append(raw)
        elif self._div_stack:
            self._div_stack[-1][2].append(raw)


def extract_web_snippet(html_text: str) -> Tuple[List[Tuple[str, bytes]], str]:
    """Extract embedded TrueType fonts [(family, ttf_bytes), ...] and the visible encoded text."""
    parser = _SnippetParser()
    parser.feed(html_text)
    parser.close()

    fonts: List[Tuple[str, bytes]] = []
    for css in parser.styles:
        for block_match in _FONT_FACE_RE.finditer(css):
            body = block_match.group(1)
            fam_match = _FAMILY_RE.search(body)
            uri_match = _DATA_URI_RE.search(body)
            if uri_match:
                family = fam_match.group(1) if fam_match else ""
                b64 = re.sub(r"\s+", "", uri_match.group(1))
                fonts.append((family, base64.b64decode(b64)))

    family_names = {fam for fam, _ in fonts if fam}
    # Prefer a non-aria-hidden element whose class matches an @font-face family.
    matched_texts: List[str] = []
    fallback_texts: List[str] = []
    for classes, aria_hidden, text in parser.blocks:
        if aria_hidden:
            continue
        class_set = set(classes.split())
        if family_names and (class_set & family_names):
            matched_texts.append(text)
        elif text:
            fallback_texts.append(text)

    if matched_texts:
        visible_text = "\n".join(matched_texts)
    elif fallback_texts:
        visible_text = "\n".join(fallback_texts)
    else:
        visible_text = ""

    return fonts, visible_text


def _denoise_point_clouds(clouds: Sequence[Sequence[Point2D]]) -> List[List[float]]:
    """Average N independently jittered contour point clouds around the base curve."""
    if not clouds:
        raise ValueError("No contour samples to denoise.")
    if len(clouds) == 1:
        return [[round(x, 1), round(y, 1)] for x, y in clouds[0]]

    base = clouds[0]
    denoised: List[List[float]] = []
    n = float(len(clouds))
    for bx, by in base:
        sx, sy = bx, by
        for other in clouds[1:]:
            best_sq = 1e18
            nx, ny = bx, by
            for ox, oy in other:
                dx = bx - ox
                dy = by - oy
                d2 = dx * dx + dy * dy
                if d2 < best_sq:
                    best_sq = d2
                    nx, ny = ox, oy
            sx += nx
            sy += ny
        denoised.append([round(sx / n, 1), round(sy / n, 1)])
    return denoised


def calibrate_from_public_htmls(
    html_payloads: Sequence[bytes],
    *,
    style_name: str = "regular",
    step: float = 8.0,
) -> Dict:
    """Build a first-party vector contour atlas purely from black-box public Web exports.

    Each payload must be a public Sans AI Web HTML export of CALIBRATION_TEXT.
    """
    if not html_payloads:
        raise ValueError("At least one public Web calibration export is required.")

    samples_by_char: Dict[str, List[Tuple[Point2D, ...]]] = {ch: [] for ch in CALIBRATION_CHARS}
    contours_by_char: Dict[str, List[int]] = {ch: [] for ch in CALIBRATION_CHARS}
    sample_hashes: List[str] = []

    for idx, raw_bytes in enumerate(html_payloads):
        sample_hashes.append(hashlib.sha256(raw_bytes).hexdigest())
        fonts, visible_text = extract_web_snippet(raw_bytes.decode("utf-8"))
        if not fonts:
            raise ValueError(f"Calibration export #{idx + 1} has no embedded TrueType font.")
        tt = parse_truetype(fonts[0][1])
        tokens = visible_text.split(" ")
        if len(tokens) != len(CALIBRATION_CHARS):
            raise ValueError(
                f"Calibration export #{idx + 1} has {len(tokens)} tokens, expected {len(CALIBRATION_CHARS)}."
            )
        for ch, tok in zip(CALIBRATION_CHARS, tokens):
            if len(tok) != 1:
                raise ValueError(
                    f"Calibration export #{idx + 1} token for {ch!r} has length {len(tok)} (expected 1)."
                )
            cp = ord(tok)
            if cp not in tt.cmap:
                raise ValueError(f"Calibration export #{idx + 1} codepoint U+{cp:04X} missing from cmap.")
            gid = tt.cmap[cp]
            contours = tt.contours_by_gid[gid]
            pts = sample_contours(contours, units_per_em=tt.units_per_em, step=step)
            if not pts:
                raise ValueError(f"Calibration export #{idx + 1} produced empty contours for {ch!r}.")
            samples_by_char[ch].append(pts)
            contours_by_char[ch].append(len(contours))

    glyph_entries: Dict[str, Dict] = {}
    for ch in CALIBRATION_CHARS:
        denoised = _denoise_point_clouds(samples_by_char[ch])
        contour_counts = contours_by_char[ch]
        if len(set(contour_counts)) != 1:
            raise ValueError(f"Inconsistent contour count for {ch!r}: {contour_counts}")
        glyph_entries[ch] = {
            "contours": contour_counts[0],
            "points": denoised,
        }

    return {
        "schema": 1,
        "calibration_method": "black-box public Web exports of space-separated 76-character alphabet",
        "calibration_text_sha256": hashlib.sha256(CALIBRATION_TEXT.encode("utf-8")).hexdigest(),
        "step_upm": step,
        "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "styles": {
            style_name: {
                "sample_count": len(sample_hashes),
                "calibration_export_sha256s": sample_hashes,
                "glyphs": glyph_entries,
            }
        },
    }


_ATLAS_CACHE: Dict[Path, Dict[str, Dict[str, GlyphGeometry]]] = {}


def load_atlas(path: Optional[Path] = None) -> Dict[str, Dict[str, GlyphGeometry]]:
    """Load a JSON vector contour atlas as {style_name: {char: GlyphGeometry}}."""
    atlas_path = (Path(path) if path is not None else DEFAULT_ATLAS_PATH).resolve()
    cached = _ATLAS_CACHE.get(atlas_path)
    if cached is not None:
        return cached
    data = json.loads(atlas_path.read_text(encoding="utf-8"))
    styles: Dict[str, Dict[str, GlyphGeometry]] = {}
    for style_name, style_body in data["styles"].items():
        glyphs: Dict[str, GlyphGeometry] = {}
        for ch, entry in style_body["glyphs"].items():
            pts = [(float(p[0]), float(p[1])) for p in entry["points"]]
            glyphs[ch] = geometry_from_points(pts, contour_count=int(entry.get("contours", 0)))
        styles[style_name] = glyphs
    _ATLAS_CACHE[atlas_path] = styles
    return styles


def match_against_styles(
    observed: Dict[int, GlyphGeometry],
    styles: Dict[str, Dict[str, GlyphGeometry]],
    *,
    max_chamfer: float = 6.5,
    min_margin: float = 2.5,
    min_ratio: float = 1.6,
) -> Tuple[str, Dict[int, GlyphMatch]]:
    """Evaluate all styles in the atlas and return the style with lowest mean Chamfer error."""
    best_style = ""
    best_matches: Dict[int, GlyphMatch] = {}
    best_score = float("inf")
    for style_name, glyph_atlas in styles.items():
        matches = match_glyphs_to_atlas(
            observed,
            glyph_atlas,
            max_chamfer=max_chamfer,
            min_margin=min_margin,
            min_ratio=min_ratio,
        )
        if not matches:
            continue
        mean_dist = sum(m.chamfer for m in matches.values()) / len(matches)
        if mean_dist < best_score:
            best_score = mean_dist
            best_style = style_name
            best_matches = matches
    return best_style, best_matches
