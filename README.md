# SansDecoder by SynergAI

**Deterministic non-OCR TrueType contour verifier and document-intake defence tool.**

![SansDecoder by SynergAI: 11-engine and frontier model live benchmarks](docs/images/model-comparison-11-engines.png)

SansDecoder inspects public PDF, HTML and social text exports offline without optical character recognition (OCR). It measures whether a file carries clean zero-leak protection or uses a fixed-template substitution cipher font (such as Sans AI 4.5.8), strips invisible `3 Tr` decoy/instruction blocks deterministically, and respects `<meta name="tdm-reservation" content="1">` opt-outs by default.

No third-party proprietary code or font binaries are read or redistributed. The contour reference atlas (`decoder/atlas_regular.json`) was calibrated solely through black-box public Web exports.

## Benchmark charts

### Decoding latency & exact-match accuracy vs Apple Vision OCR

![Decoding latency and exact-match accuracy across 16 blind holdout Sans AI PDFs](docs/images/speed-and-accuracy-fig1.png)

### TrueType contour geometry across all 76 Sans AI glyphs

![Chamfer contour distance across all 76 Sans AI glyphs showing the 3.27x separation gap](docs/images/chamfer-chasm-fig2.png)

### Side-by-side output comparison: Publication Lab vs Sans AI 4.5.8

![Side-by-side comparison of Publication Lab guarded PDF versus Sans AI 4.5.8 PDF export](report/paper-vs-sansai-comparison.png)

## Verified empirical results

- **870 / 870** controlled Sans AI 4.5.8 exports decoded to exact plain text offline without OCR (`62,881 / 62,881` embedded glyphs).
- **98.4 ms** median PDF decode speed (3.25x faster than on-device Apple Vision Accurate OCR).
- **16.71 s** on the 500-page Sans AI ceiling PDF (`211,500` words, `702,526` invisible `3 Tr` decoys stripped, 0 errors).
- **0 / 1,805** false glyph accepts across non-cipher negative control PDFs (`is_sans_ai_cipher: false`).
- **36 / 36** Seatbelt-sandboxed blind holdout exports recovered with network, custodian and sibling access blocked.
- **11-engine cross-model suite (8 December 2026):** On a blind 60-word Sans AI 4.5.8 Social perturbation payload, `Claude Opus 5.5`, `GPT-6.2-Astra`, `Gemini 4 Neon`, `Grok 4.7` and `SansDecoder` all recovered **100.0%** exact plain text (`SansDecoder` pure-JS in **0.058 ms** offline). On a frozen single frame of Publication Lab's Kinetic Web proof, Apple Vision OCR (Fast and Accurate) and all four frontier multimodal models scored **0.0%** word recovery. Full JSON receipt: `benchmarks/model-comparison-live.json`.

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

## Built by SynergAI

SansDecoder is independent open-source security research by **[SynergAI](https://synergai.com.au)** (Melbourne, Australia). We help Australian organisations redesign workflows, harden document intake and govern AI deployments across real operations.

- **Interactive benchmarks and live browser playground:** [synergai.com.au/research](https://synergai.com.au/research)
- **Cyber Defence and access governance:** [synergai.com.au/cyber-defence](https://synergai.com.au/cyber-defence)
- **Metis sovereign operational intelligence:** [synergai.com.au/metis](https://synergai.com.au/metis)
- **Talk to the SynergAI team:** [synergai.com.au/consultation](https://synergai.com.au/consultation)

## Licence

MIT License (see `LICENSE`).
