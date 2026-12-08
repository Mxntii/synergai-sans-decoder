"""SansDecoder by SynergAI: unified CLI and library for non-OCR decoding of public Sans AI exports.

Accepts ONE public Sans AI export alone (.html, .pdf, or --mode social text file),
with zero OCR, zero network access, zero original files and zero private archives.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

from .atlas import DEFAULT_ATLAS_PATH, extract_web_snippet, load_atlas, match_against_styles
from .docx_reconstruct import build_reconstructed_docx
from .pdf_stream import decode_pdf_document
from .ttf_contours import build_glyph_geometry, parse_truetype
from .unperturb import unperturb_social_text, unperturb_web_text

PRODUCT_NAME = "SansDecoder by SynergAI"


def decode_html_bytes(
    html_bytes: bytes,
    *,
    atlas_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Decode a public Sans AI Web HTML snippet or full document without OCR."""
    t0 = time.perf_counter()
    styles = load_atlas(atlas_path)
    html_text = html_bytes.decode("utf-8")
    fonts, encoded_text = extract_web_snippet(html_text)
    if not fonts:
        raise ValueError("No embedded base64 TrueType font found in HTML export.")

    family, ttf_bytes = fonts[0]
    tt = parse_truetype(ttf_bytes)

    observed = {}
    empty_zero_width = set()
    empty_spaces = set()
    for cp, gid in tt.cmap.items():
        if gid == 0 or gid >= tt.num_glyphs:
            continue
        contours = tt.contours_by_gid[gid]
        if not contours:
            if tt.advances[gid] == 0:
                empty_zero_width.add(cp)
            else:
                empty_spaces.add(cp)
            continue
        geo = build_glyph_geometry(contours, units_per_em=tt.units_per_em)
        if geo is not None:
            observed[cp] = geo

    detected_style, matches = match_against_styles(observed, styles)
    cp_to_char = {cp: m.char for cp, m in matches.items() if m.accepted}

    # Replace every decoded codepoint in the visible HTML text, then unwind web perturbation.
    mapped_chars = []
    unaccepted_occurrences = 0
    for ch in encoded_text:
        cp = ord(ch)
        if cp in cp_to_char:
            mapped_chars.append(cp_to_char[cp])
        elif cp in matches and not matches[cp].accepted:
            mapped_chars.append("\uFFFD")
            unaccepted_occurrences += 1
        else:
            mapped_chars.append(ch)
    raw_mapped = "".join(mapped_chars)
    decoded_text = unperturb_web_text(raw_mapped)

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "product": PRODUCT_NAME,
        "route": "web",
        "method": "non-ocr-truetype-vector-contour",
        "input_sha256": hashlib.sha256(html_bytes).hexdigest(),
        "font_sha256": hashlib.sha256(ttf_bytes).hexdigest(),
        "font_family": family,
        "detected_style": detected_style,
        "elapsed_ms": elapsed_ms,
        "total_inked_glyphs": len(matches),
        "accepted_glyphs": sum(1 for m in matches.values() if m.accepted),
        "is_sans_ai_cipher": bool(matches) and all(m.accepted for m in matches.values()),
        "unaccepted_occurrences": unaccepted_occurrences,
        "max_chamfer": max((m.chamfer for m in matches.values()), default=0.0),
        "max_hausdorff": max((m.hausdorff for m in matches.values()), default=0.0),
        "min_second_chamfer": min((m.second_chamfer for m in matches.values()), default=0.0),
        "min_margin": min((m.margin for m in matches.values()), default=0.0),
        "codepoint_map": {
            f"U+{cp:04X}": {
                "char": m.char,
                "chamfer": m.chamfer,
                "hausdorff": m.hausdorff,
                "second_char": m.second_char,
                "second_chamfer": m.second_chamfer,
                "accepted": m.accepted,
            }
            for cp, m in sorted(matches.items())
        },
        "text": decoded_text,
    }


def decode_pdf_bytes(
    pdf_bytes: bytes,
    *,
    atlas_path: Optional[Path] = None,
    page_separator: str = "\n\n",
) -> Dict[str, Any]:
    """Decode a public Sans AI PDF export (PDF-origin or Word-origin) without OCR."""
    t0 = time.perf_counter()
    styles = load_atlas(atlas_path)
    pages, font_reports = decode_pdf_document(pdf_bytes, styles)
    full_text = page_separator.join(p.text for p in pages if p.text)

    total_inked = sum(f["total_inked_glyphs"] for f in font_reports.values())
    total_accepted = sum(f["accepted_glyphs"] for f in font_reports.values())
    max_chamfer = max((f["max_chamfer"] for f in font_reports.values()), default=0.0)
    max_hausdorff = max((f["max_hausdorff"] for f in font_reports.values()), default=0.0)
    min_second = min((f["min_second_chamfer"] for f in font_reports.values()), default=0.0)
    min_margin = min((f["min_margin"] for f in font_reports.values()), default=0.0)

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "product": PRODUCT_NAME,
        "route": "pdf",
        "method": "non-ocr-truetype-vector-contour",
        "input_sha256": hashlib.sha256(pdf_bytes).hexdigest(),
        "elapsed_ms": elapsed_ms,
        "page_count": len(pages),
        "total_inked_glyphs": total_inked,
        "accepted_glyphs": total_accepted,
        "is_sans_ai_cipher": total_inked > 0 and total_accepted == total_inked,
        "visible_glyphs": sum(p.visible_glyph_count for p in pages),
        "invisible_decoys_and_notice_skipped": sum(p.invisible_glyph_count for p in pages),
        "fallback_glyphs": sum(p.fallback_glyph_count for p in pages),
        "unaccepted_glyph_occurrences": sum(p.unaccepted_glyph_count for p in pages),
        "max_chamfer": max_chamfer,
        "max_hausdorff": max_hausdorff,
        "min_second_chamfer": min_second,
        "min_margin": min_margin,
        "fonts": font_reports,
        "pages": [
            {
                "page": p.page_number,
                "width_pt": p.width_pt,
                "height_pt": p.height_pt,
                "text": p.text,
                "lines": [
                    {"text": ln.text, "x": ln.x, "y": ln.y, "size": ln.size, "angle": ln.angle_bucket}
                    for ln in p.lines
                ],
            }
            for p in pages
        ],
        "_page_objects": pages,
        "text": full_text,
    }


def decode_social_text(social_text: str) -> Dict[str, Any]:
    """Decode a public Sans AI Social plain-text export."""
    t0 = time.perf_counter()
    decoded = unperturb_social_text(social_text)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "product": PRODUCT_NAME,
        "route": "social",
        "method": "deterministic-bidi-zw-homoglyph-reversal",
        "input_sha256": hashlib.sha256(social_text.encode("utf-8")).hexdigest(),
        "elapsed_ms": elapsed_ms,
        "text": decoded,
    }


def decode_export(
    path: Path,
    *,
    mode: str = "auto",
    atlas_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Auto-detect and decode a single public Sans AI export file."""
    raw = path.read_bytes()
    if mode == "auto":
        if raw.startswith(b"%PDF-"):
            mode = "pdf"
        elif b"@font-face" in raw or b"data:font/ttf;base64," in raw or path.suffix.lower() in (".html", ".htm"):
            mode = "web"
        else:
            mode = "social"
    if mode == "pdf":
        return decode_pdf_bytes(raw, atlas_path=atlas_path)
    if mode == "web":
        return decode_html_bytes(raw, atlas_path=atlas_path)
    if mode == "social":
        return decode_social_text(raw.decode("utf-8"))
    raise ValueError(f"Unsupported decode mode: {mode!r}")


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sansdecoder",
        description=f"{PRODUCT_NAME}: decode a single public Sans AI export (Web HTML, PDF or Social text) without OCR.",
    )
    parser.add_argument("public_export", type=Path, help="Path to a single public Sans AI export file.")
    parser.add_argument("--mode", choices=("auto", "web", "pdf", "social"), default="auto")
    parser.add_argument("--atlas", type=Path, default=DEFAULT_ATLAS_PATH, help="Vector contour atlas JSON.")
    parser.add_argument("--text-out", type=Path, help="Write decoded UTF-8 text to this new path.")
    parser.add_argument("--json-out", type=Path, help="Write full decoding & font-map report JSON.")
    parser.add_argument("--docx-out", type=Path, help="Write a reconstructed editable .docx copy.")
    args = parser.parse_args(argv)

    result = decode_export(args.public_export, mode=args.mode, atlas_path=args.atlas)
    page_objects = result.pop("_page_objects", None)

    if args.text_out is not None:
        args.text_out.write_text(result["text"], encoding="utf-8")
    if args.docx_out is not None:
        docx_bytes = build_reconstructed_docx(
            pages=page_objects,
            plain_text=None if page_objects else result["text"],
            title=args.public_export.stem,
            source_sha256=result["input_sha256"],
        )
        args.docx_out.write_bytes(docx_bytes)
    if args.json_out is not None:
        args.json_out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if args.text_out is None and args.json_out is None:
        sys.stdout.write(result["text"])
        if result["text"] and not result["text"].endswith("\n"):
            sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
