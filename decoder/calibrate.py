"""CLI to calibrate a first-party vector-contour atlas strictly from public Sans AI Web HTML exports."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from .atlas import CALIBRATION_TEXT, calibrate_from_public_htmls
from .ttf_contours import chamfer_and_hausdorff, geometry_from_points


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--style", default="regular", help="Style key inside the atlas JSON.")
    parser.add_argument("--step", type=float, default=8.0, help="Bezier curve sampling step in 1000-UPM units.")
    parser.add_argument("--out", type=Path, required=True, help="Output JSON atlas path.")
    parser.add_argument("html_files", nargs="+", type=Path, help="Public Sans AI Web HTML exports of CALIBRATION_TEXT.")
    args = parser.parse_args()

    payloads = [p.read_bytes() for p in args.html_files]
    atlas = calibrate_from_public_htmls(payloads, style_name=args.style, step=args.step)

    # Measure minimum pairwise Chamfer distance inside the newly calibrated atlas.
    glyphs = atlas["styles"][args.style]["glyphs"]
    geos = {ch: geometry_from_points(entry["points"], entry["contours"]) for ch, entry in glyphs.items()}
    chars = sorted(geos.keys())
    min_pair = (1e9, "", "")
    for i, c1 in enumerate(chars):
        for c2 in chars[i + 1 :]:
            d, _ = chamfer_and_hausdorff(geos[c1].fine_points, geos[c2].fine_points)
            if d < min_pair[0]:
                min_pair = (d, c1, c2)
    atlas["styles"][args.style]["min_pairwise_chamfer"] = round(min_pair[0], 3)
    atlas["styles"][args.style]["closest_pair"] = [min_pair[1], min_pair[2]]

    encoded = (json.dumps(atlas, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    args.out.write_bytes(encoded)
    print(
        json.dumps(
            {
                "atlas": str(args.out),
                "bytes": len(encoded),
                "sha256": hashlib.sha256(encoded).hexdigest(),
                "style": args.style,
                "glyph_count": len(chars),
                "samples": len(payloads),
                "min_pairwise_chamfer": round(min_pair[0], 3),
                "closest_pair": [min_pair[1], min_pair[2]],
                "calibration_text_sha256": hashlib.sha256(CALIBRATION_TEXT.encode("utf-8")).hexdigest(),
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
