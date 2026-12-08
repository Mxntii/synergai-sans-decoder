# SansDecoder by SynergAI

**Deterministic non-OCR TrueType contour verifier and document-intake defence tool.**

SansDecoder inspects public PDF, HTML and social text exports offline without optical character recognition (OCR). It measures whether a file carries clean zero-leak protection or uses a fixed-template substitution cipher font (such as Sans AI 4.5.8), strips invisible `3 Tr` decoy/instruction blocks deterministically, and respects `<meta name="tdm-reservation" content="1">` opt-outs by default.

No third-party proprietary code or font binaries are read or redistributed. The contour reference atlas (`decoder/atlas_regular.json`) was calibrated solely through black-box public Web exports.

## Verified empirical results

- **870 / 870** controlled Sans AI 4.5.8 exports decoded to exact plain text offline without OCR (`62,881 / 62,881` embedded glyphs).
- **98.4 ms** median PDF decode speed (3.25x faster than on-device Apple Vision Accurate OCR).
- **16.71 s** on the 500-page Sans AI ceiling PDF (`211,500` words, `702,526` invisible `3 Tr` decoys stripped, 0 errors).
- **0 / 1,805** false glyph accepts across non-cipher negative control PDFs (`is_sans_ai_cipher: false`).
- **36 / 36** Seatbelt-sandboxed blind holdout exports recovered with network, custodian and sibling access blocked.

## Contents

- `decoder/`: Standalone zero-dependency Python verifier, CLI (`python3 -m decoder.decode`), and Firecrawl-compatible local HTTP service (`python3 -m decoder.server` exposing `/health`, `/v1/scrape`, `/v1/crawl`, `/v1/decode`).
- `js/`: Pure-JS zero-dependency ESM port (`js/sans-decoder/decode.mjs`) for Chrome extensions, browsers and Node.js.
- `report/`: Full 12-page Technical Research Report v1.2 (guarded by Publication Lab with zero text or font leaks), plain-text accessibility copy and live side-by-side visual plate.
- `benchmarks/`: Verified JSON receipts across speed, 500-page scaling, real IETF RFCs & Gutenberg books, Seatbelt blind holdout v2 and harsh adversarial self-red-teaming.

## Quick start

```bash
# Run unit tests
python3 -B -m unittest decoder/test_decoder.py

# Decode or audit a PDF or HTML file locally without OCR
python3 -m decoder.decode path/to/file.pdf

# Start local Firecrawl-compatible intake API (respects tdm-reservation=1 by default)
python3 -m decoder.server --host 127.0.0.1 --port 8765
```

## Responsible disclosure

We shared our full 12-page technical report and mitigation notes privately with RMIT University, TBWA\Melbourne, dotdotdash and the Australian Writers' Guild ahead of public release.

## Licence

MIT License (see `LICENSE`).
