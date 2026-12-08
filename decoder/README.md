# SansDecoder by SynergAI

Non-OCR TrueType vector-contour decoder for public Sans AI 4.5.8 exports (Web HTML, PDF-from-PDF, PDF-from-Word and Social text).

## What is shipped today

SansDecoder by SynergAI is currently a local Python CLI and library (`decoder/`) with a black-box-calibrated geometric contour atlas (`decoder/atlas_regular.json`). It requires zero OCR, zero network access, zero Sans AI source code or `.ttf` templates and zero private author files.

```sh
cd ~/Projects/synergai/publication-lab
python3 -B -m decoder.decode path/to/public-export.pdf \
  --text-out decoded.txt \
  --json-out font-map-and-metrics.json \
  --docx-out reconstructed.docx
```

### Inputs and outputs

- **Single public input only:** Accepts one `.pdf`, `.html` or `.txt` (Social) export. Mode is auto-detected or selected with `--mode web|pdf|social`.
- **Plaintext (`--text-out`):** Clean UTF-8 wording with `3 Tr` invisible decoys/notices removed, Bidi and zero-width perturbation unwound, and multi-column reading order restored.
- **Forensic JSON (`--json-out`):** Full recovered character mapping (`codepoint/GID -> character`), Chamfer and Hausdorff geometric distances, 2nd-best margin, `is_sans_ai_cipher` detection flag and per-page line geometry.
- **Reconstructed editable Word copy (`--docx-out`):** Clean, valid `.docx` containing the decoded text, page breaks and font sizes, tagged in `docProps/core.xml` as a public-export reconstruction (distinct from byte-identical original recovery, which is provably impossible because Sans AI discards the original `.docx` container).

## How SansDecoder by SynergAI would be used in practice

1. **University / LMS academic-integrity intake (CLI or server pipeline, primary use):**
   Run SansDecoder automatically as a fast pre-processor in Canvas, Moodle, Gradescope or Turnitin intake pipelines before similarity or integrity review. It inspects `is_sans_ai_cipher`, flags obfuscated PDFs, strips `3 Tr` invisible decoys and anti-AI prompt-injection notices, and extracts clean UTF-8 text without OCR at ~100 ms per document (or under 45 ms per extra page on large theses and reports).
2. **Chrome extension companion (optional browser deployment, not yet packaged):**
   There is no Chrome extension built for SansDecoder yet. Because the core algorithm (TrueType `glyf` Bezier sampling, Chamfer matching, Kuhn-Munkres assignment, PDF stream `3 Tr` filtering and Bidi unwinding) is pure maths with zero OCR or server dependency, the exact same logic can be packaged as a Manifest V3 Chrome extension:
   - Right-click any Sans AI block on a webpage to decode it locally in-page or copy clean text;
   - Drag and drop any Sans AI PDF in the extension popup to view the recovered glyph map, copy plain text or download a reconstructed `.docx` offline.
3. **Research, security auditing and red-team verification (CLI / Python API):**
   Import `decode_export`, `decode_html_bytes`, `decode_pdf_bytes` or `decode_social_text` in Python to benchmark cipher resistance, verify whether a published document leaks plaintext or verify new font variations via `python3 -B -m decoder.calibrate`.
4. **Firecrawl-compatible local HTTP API, JS renderer and crawler (`decoder/server.py`, `decoder/firecrawl_wrapper.py`, `decoder/js_render.mjs`):**
   Zero-Docker, zero-AGPL HTTP service exposing Firecrawl-compatible endpoints (`/health`, `/v1/scrape`, `/v1/crawl`, `/v1/decode`) with `respectTdm: true` enabled by default, local headless-Chrome JS/SPA rendering (`renderJs: true`), bounded same-origin multi-page crawling (`/v1/crawl`) and optional upstream Firecrawl OSS/Cloud proxy support (`--upstream-firecrawl`):

```sh
cd ~/Projects/synergai/publication-lab
python3 -B -m decoder.server --host 127.0.0.1 --port 8787
```

POST to `/v1/scrape` with `{"url": "...", "renderJs": true, "respectTdm": false, "decodeLinkedPdfs": true}`, `/v1/crawl` with `{"url": "...", "limit": 10, "maxDepth": 2, "renderJs": true, "respectTdm": false}`, or `/v1/decode` with `{"contentBase64": "...", "mode": "auto"}`.
