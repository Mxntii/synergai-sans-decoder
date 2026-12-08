"""Unit and synthetic tests for the non-OCR TrueType vector-contour font decoder."""

from __future__ import annotations

import base64
import io
import json
import random
import struct
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from decoder.atlas import CALIBRATION_CHARS, CALIBRATION_TEXT, DEFAULT_ATLAS_PATH, extract_web_snippet, load_atlas
from decoder.decode import decode_social_text
from decoder.docx_reconstruct import build_reconstructed_docx
from decoder.firecrawl_wrapper import SansDecoderFirecrawlWrapper, decode_html_page_in_place
from decoder.pdf_stream import DecodedLine, DecodedPage, _reconstruct_lines, _tokenize_pdf_stream, PlacedGlyph
from decoder.ttf_contours import (
    build_glyph_geometry,
    chamfer_and_hausdorff,
    hungarian_rectangular,
    match_glyphs_to_atlas,
    parse_truetype,
)
from decoder.unperturb import (
    LRI,
    PDF,
    PDI,
    RLO,
    SOCIAL_HOMOGLYPH_TO_ASCII,
    unperturb_social_text,
    unperturb_web_text,
)


def _pad4(b: bytes) -> bytes:
    rem = len(b) % 4
    return b if rem == 0 else b + b"\x00" * (4 - rem)


def _encode_simple_glyph(contours):
    if not contours:
        return b""
    pts = [p for c in contours for p in c]
    xmin = min(p[0] for p in pts)
    xmax = max(p[0] for p in pts)
    ymin = min(p[1] for p in pts)
    ymax = max(p[1] for p in pts)
    header = struct.pack(">hhhhh", len(contours), xmin, ymin, xmax, ymax)
    end = -1
    ends = bytearray()
    for c in contours:
        end += len(c)
        ends += struct.pack(">H", end)
    instr = struct.pack(">H", 0)
    flags = bytearray()
    xs = bytearray()
    ys = bytearray()
    lx, ly = 0, 0
    for x, y, on in pts:
        flag = 1 if on else 0
        dx, dy = x - lx, y - ly
        lx, ly = x, y
        if dx == 0:
            flag |= 16
        elif abs(dx) < 256:
            flag |= 2 | (16 if dx > 0 else 0)
            xs.append(abs(dx))
        else:
            xs += struct.pack(">h", dx)
        if dy == 0:
            flag |= 32
        elif abs(dy) < 256:
            flag |= 4 | (32 if dy > 0 else 0)
            ys.append(abs(dy))
        else:
            ys += struct.pack(">h", dy)
        flags.append(flag)
    return _pad4(header + bytes(ends) + instr + bytes(flags) + bytes(xs) + bytes(ys))


def _build_minimal_ttf(glyph_contours, cmap_pairs, units_per_em=1000):
    """Assemble a valid minimal TrueType sfnt binary for testing."""
    glyf_chunks = []
    offsets = []
    pos = 0
    for contours in glyph_contours:
        offsets.append(pos)
        chunk = _encode_simple_glyph(contours)
        glyf_chunks.append(chunk)
        pos += len(chunk)
    offsets.append(pos)
    glyf = b"".join(glyf_chunks)
    loca = b"".join(struct.pack(">I", o) for o in offsets)
    num_glyphs = len(glyph_contours)

    head = bytearray(54)
    struct.pack_into(">I", head, 0, 0x00010000)
    struct.pack_into(">H", head, 18, units_per_em)
    struct.pack_into(">h", head, 50, 1)  # long loca

    maxp = bytearray(32)
    struct.pack_into(">IH", maxp, 0, 0x00010000, num_glyphs)

    hhea = bytearray(36)
    struct.pack_into(">I", hhea, 0, 0x00010000)
    struct.pack_into(">H", hhea, 34, num_glyphs)

    hmtx = b"".join(struct.pack(">Hh", 600, 0) for _ in range(num_glyphs))

    # Format 12 cmap
    groups = b"".join(struct.pack(">III", cp, cp, gid) for cp, gid in sorted(cmap_pairs))
    sub = struct.pack(">HHIII", 12, 0, 16 + len(groups), 0, len(cmap_pairs)) + groups
    cmap = struct.pack(">HH", 0, 1) + struct.pack(">HHI", 3, 10, 12) + sub

    tables = {
        "cmap": cmap,
        "glyf": glyf,
        "head": bytes(head),
        "hhea": bytes(hhea),
        "hmtx": hmtx,
        "loca": loca,
        "maxp": bytes(maxp),
    }
    tags = sorted(tables.keys())
    num_tables = len(tags)
    header = struct.pack(">IHHHH", 0x00010000, num_tables, 0, 0, 0)
    data_offset = 12 + num_tables * 16
    records = bytearray()
    body = bytearray()
    for tag in tags:
        raw = tables[tag]
        padded = _pad4(raw)
        records += tag.encode("latin1") + struct.pack(">III", 0, data_offset + len(body), len(raw))
        body += padded
    return header + bytes(records) + bytes(body)


def _jitter_and_split_contour(contour, rng, jitter=2):
    """Simulate Sans AI varyContour: de Casteljau midpoint split + +-2 jitter + cyclic rotation."""
    out = []
    n = len(contour)
    for i in range(n):
        p0 = contour[i]
        p1 = contour[(i + 1) % n]
        out.append(p0)
        if p0[2] and p1[2] and rng.random() < 0.5:
            out.append(((p0[0] + p1[0]) // 2, (p0[1] + p1[1]) // 2, True))
    jittered = [
        (x + rng.randint(-jitter, jitter), y + rng.randint(-jitter, jitter), on)
        for x, y, on in out
    ]
    shift = rng.randrange(len(jittered))
    return jittered[shift:] + jittered[:shift]


class TestTrueTypeAndMatching(unittest.TestCase):
    def test_parse_and_match_perturbed_synthetic_glyphs(self):
        # Four distinct geometric shapes in 1000-UPM space.
        shapes = {
            "A": [[(100, 0, True), (300, 700, True), (500, 0, True), (420, 0, True), (300, 480, True), (180, 0, True)]],
            "O": [
                [(100, 100, True), (500, 100, True), (500, 600, True), (100, 600, True)],
                [(200, 200, True), (400, 200, True), (400, 500, True), (200, 500, True)],
            ],
            "L": [[(120, 0, True), (480, 0, True), (480, 90, True), (210, 90, True), (210, 700, True), (120, 700, True)]],
            "-": [[(140, 310, True), (460, 310, True), (460, 370, True), (140, 370, True)]],
        }
        atlas = {ch: build_glyph_geometry(contours, 1000) for ch, contours in shapes.items()}

        rng = random.Random(42)
        pua_codes = [0xE123, 0xE456, 0xE789, 0xEABC]
        chars = list(shapes.keys())
        rng.shuffle(chars)
        glyphs = [[], []]  # .notdef, space
        cmap_pairs = [(32, 1)]
        expected = {}
        for idx, (cp, ch) in enumerate(zip(pua_codes, chars), start=2):
            perturbed = [_jitter_and_split_contour(c, rng, jitter=2) for c in shapes[ch]]
            rng.shuffle(perturbed)
            glyphs.append(perturbed)
            cmap_pairs.append((cp, idx))
            expected[cp] = ch

        ttf_bytes = _build_minimal_ttf(glyphs, cmap_pairs)
        parsed = parse_truetype(ttf_bytes)
        self.assertEqual(parsed.units_per_em, 1000)
        self.assertEqual(parsed.num_glyphs, 6)

        observed = {}
        for cp, gid in parsed.cmap.items():
            geo = build_glyph_geometry(parsed.contours_by_gid[gid], parsed.units_per_em)
            if geo is not None:
                observed[cp] = geo

        matches = match_glyphs_to_atlas(observed, atlas)
        for cp, ch in expected.items():
            self.assertEqual(matches[cp].char, ch)
            self.assertTrue(matches[cp].accepted)
            self.assertLess(matches[cp].chamfer, 3.0)
            self.assertGreater(matches[cp].second_chamfer, 15.0)

    def test_negative_control_rejects_unrelated_glyph(self):
        atlas = {
            "A": build_glyph_geometry([[(100, 0, True), (300, 700, True), (500, 0, True)]], 1000),
            "B": build_glyph_geometry([[(100, 0, True), (100, 700, True), (450, 700, True), (450, 0, True)]], 1000),
        }
        # Completely unrelated tiny box far away at top-right.
        alien = build_glyph_geometry([[(700, 700, True), (900, 700, True), (900, 900, True), (700, 900, True)]], 1000)
        matches = match_glyphs_to_atlas({0xE001: alien}, atlas)
        self.assertFalse(matches[0xE001].accepted)

    def test_hungarian_rectangular(self):
        cost = [
            [10.0, 1.0, 9.0, 8.0],
            [2.0, 10.0, 9.0, 8.0],
            [9.0, 8.0, 7.0, 0.5],
        ]
        self.assertEqual(hungarian_rectangular(cost), [1, 0, 3])


class TestUnperturb(unittest.TestCase):
    def test_web_bidi_and_zw_preservation(self):
        # Simulates perturb("(abc) می‌دهیم 👩🏽‍🔬 café")
        perturbed = (
            "(" + "\u200C\u2060" + LRI + RLO + "c\u200Db\u034Fa" + PDF + PDI + "\u2063" + ")"
            + " می‌دهیم 👩🏽‍🔬 "
            + LRI + RLO + "é\u200Cf\u200Da\u2060c" + PDF + PDI
        )
        self.assertEqual(unperturb_web_text(perturbed), "(abc) می‌دهیم 👩🏽‍🔬 café")

    def test_preserves_decomposed_accents_and_emoji_keycaps(self):
        sample = "Zo\u0308e\u0301 1\uFE0F\u20E3"
        self.assertEqual(unperturb_web_text(sample), sample)

    def test_strips_zw_around_single_letter_brackets_with_cgj(self):
        # Regression: U+034F (CGJ, category Mn) after a single bracketed letter must not block stripping.
        self.assertEqual(unperturb_web_text("<\u200D\u2060\u200Db\u034F>"), "<b>")
        self.assertEqual(unperturb_web_text("(\u034FC\u2060\u2060\u2060)"), "(C)")

    def test_social_homoglyph_reversal_and_pure_cyrillic_preservation(self):
        latin_social = LRI + RLO + "\u0435\u200C\u0441\u200D\u0430" + PDF + PDI + " test"
        self.assertEqual(decode_social_text(latin_social)["text"], "ace test")
        russian = "После дождя тропа у реки снова открылась."
        self.assertEqual(unperturb_social_text(russian), russian)
        mixed = "После дождя. Номер \u0421YR-7SREVH (\u0435x\u0430mpl\u0435)."
        self.assertEqual(unperturb_social_text(mixed), "После дождя. Номер CYR-7SREVH (example).")


class TestPdfStreamAndDocx(unittest.TestCase):
    def test_tokenizer_hex_literal_and_array(self):
        stream = b"BT /F1 11 Tf 3 Tr 1 0 0 1 18 400 Tm <4142> Tj 0 Tr (Hi \\(ok\\)) Tj [<0001> -20 <0002>] TJ ET"
        toks = _tokenize_pdf_stream(stream)
        self.assertIn(("bytes", b"AB"), toks)
        self.assertIn(("bytes", b"Hi (ok)"), toks)
        self.assertIn(("op", "TJ"), toks)

    def test_line_reconstruction_from_shuffled_glyphs(self):
        # Shuffled glyphs for "Hi | 6" on line 1 (y=100) and "Ok" on line 2 (y=80).
        adv = 6.6
        glyphs = [
            PlacedGlyph("6", 10 + 5 * adv, 100, 10 + 5 * adv, 100, adv, 11.0, 0, "F1", True, True),
            PlacedGlyph("k", 10 + adv, 80, 10 + adv, 80, adv, 11.0, 0, "F1", True, True),
            PlacedGlyph("i", 10 + adv, 100, 10 + adv, 100, adv, 11.0, 0, "F1", True, True),
            PlacedGlyph("|", 10 + 3 * adv, 100, 10 + 3 * adv, 100, adv, 11.0, 0, "C1", False, True),
            PlacedGlyph("O", 10, 80, 10, 80, adv, 11.0, 0, "F1", True, True),
            PlacedGlyph("H", 10, 100, 10, 100, adv, 11.0, 0, "F1", True, True),
        ]
        lines = _reconstruct_lines(glyphs)
        self.assertEqual([ln.text for ln in lines], ["Hi | 6", "Ok"])

    def test_two_column_academic_layout_reads_columns_in_order(self):
        adv = 6.0
        glyphs = []
        # Full-width title at y=780
        for i, ch in enumerate("Title Banner"):
            if ch != " ":
                glyphs.append(PlacedGlyph(ch, 50 + i * adv, 780, 50 + i * adv, 780, adv, 12.0, 0, "F1", True, True))
        # Left column at x=50 and right column at x=320 across 4 lines
        left_lines = ["L1 alpha", "L2 beta", "L3 gamma", "L4 delta"]
        right_lines = ["R1 one", "R2 two", "R3 three", "R4 four"]
        for row_idx, (lt, rt) in enumerate(zip(left_lines, right_lines)):
            y = 740 - row_idx * 16
            for i, ch in enumerate(lt):
                if ch != " ":
                    glyphs.append(PlacedGlyph(ch, 50 + i * adv, y, 50 + i * adv, y, adv, 10.0, 0, "F1", True, True))
            for i, ch in enumerate(rt):
                if ch != " ":
                    glyphs.append(PlacedGlyph(ch, 320 + i * adv, y, 320 + i * adv, y, adv, 10.0, 0, "F1", True, True))
        # Full-width footer at y=620
        for i, ch in enumerate("Footer Note"):
            if ch != " ":
                glyphs.append(PlacedGlyph(ch, 50 + i * adv, 620, 50 + i * adv, 620, adv, 9.0, 0, "F1", True, True))
        lines = _reconstruct_lines(glyphs)
        self.assertEqual(
            [ln.text for ln in lines],
            ["Title Banner", "L1 alpha", "L2 beta", "L3 gamma", "L4 delta", "R1 one", "R2 two", "R3 three", "R4 four", "Footer Note"],
        )

    def test_docx_reconstruction_valid_ooxml(self):
        pages = [
            DecodedPage(1, 432.0, 576.0, (DecodedLine("Line one", 32.0, 500.0, 12.0, 0),), 8, 5, 0, 0),
            DecodedPage(2, 432.0, 576.0, (DecodedLine("Line two & more", 32.0, 500.0, 11.0, 0),), 15, 5, 0, 0),
        ]
        raw = build_reconstructed_docx(pages=pages, title="Sample", source_sha256="abc123")
        with ZipFile(io.BytesIO(raw)) as zf:
            names = set(zf.namelist())
            self.assertEqual(names, {"[Content_Types].xml", "_rels/.rels", "docProps/core.xml", "word/document.xml"})
            doc_xml = zf.read("word/document.xml").decode("utf-8")
            self.assertIn("Line one", doc_xml)
            self.assertIn("Line two &amp; more", doc_xml)
            self.assertIn('w:type="page"', doc_xml)
            core_xml = zf.read("docProps/core.xml").decode("utf-8")
            self.assertIn("not a byte-identical original archive", core_xml)


    def test_default_atlas_covers_all_76_calibration_chars(self):
        self.assertTrue(DEFAULT_ATLAS_PATH.exists())
        styles = load_atlas()
        self.assertIn("regular", styles)
        self.assertEqual(set(styles["regular"].keys()), set(CALIBRATION_CHARS))
        self.assertEqual(len(styles["regular"]), 76)

    def test_firecrawl_wrapper_respects_tdm_opt_out_by_default(self):
        fake_ttf = base64.b64encode(_build_minimal_ttf([[], []], [(32, 1)])).decode("ascii")
        html = (
            '<!doctype html><meta name="tdm-reservation" content="1">'
            f"<style>@font-face{{font-family:SansAITest1;src:url(data:font/ttf;base64,{fake_ttf});}}</style>"
            '<div class="SansAITest1">hello</div>'
        )
        blocked = decode_html_page_in_place(html, respect_tdm=True)
        self.assertTrue(blocked["sans_ai_detected"])
        self.assertTrue(blocked["tdm_reservation_present"])
        self.assertTrue(blocked["blocked_by_tdm_policy"])
        self.assertEqual(blocked["blocks_decoded"], 0)

        wrapper = SansDecoderFirecrawlWrapper(respect_tdm=True)
        res = wrapper.process_firecrawl_document({"rawHtml": html, "metadata": {"sourceURL": "https://example.invalid/"}})
        self.assertTrue(res["blocked_by_tdm_policy"])
        self.assertEqual(res["web_blocks_decoded"], 0)

    def test_http_api_server_health_decode_and_scrape(self):
        import threading
        import urllib.request
        from decoder.server import create_server

        srv = create_server(host="127.0.0.1", port=0, default_respect_tdm=True)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as resp:
                health = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(health["status"], "ok")
            self.assertEqual(health["product"], "SansDecoder by SynergAI")
            self.assertIn("/v1/scrape", health["endpoints"])

            # /v1/decode on Social text
            social_in = LRI + RLO + "\u0435\u200C\u0441\u200D\u0430" + PDF + PDI + " demo"
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/v1/decode",
                data=json.dumps({"text": social_in, "mode": "social"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                dec = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(dec["success"])
            self.assertEqual(dec["data"]["text"], "ace demo")

            # /v1/scrape with rawHtml respecting TDM by default, and overriding when explicitly requested
            fake_ttf = base64.b64encode(_build_minimal_ttf([[], []], [(32, 1)])).decode("ascii")
            html = (
                '<!doctype html><meta name="tdm-reservation" content="1">'
                f"<style>@font-face{{font-family:SansAITest1;src:url(data:font/ttf;base64,{fake_ttf});}}</style>"
                '<div class="SansAITest1">hello</div>'
            )
            req_blocked = urllib.request.Request(
                f"http://127.0.0.1:{port}/v1/scrape",
                data=json.dumps({"rawHtml": html, "metadata": {"sourceURL": "http://127.0.0.1/test"}}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_blocked, timeout=5) as resp:
                res_blocked = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(res_blocked["success"])
            self.assertTrue(res_blocked["data"]["blocked_by_tdm_policy"])
            self.assertEqual(res_blocked["data"]["web_blocks_decoded"], 0)

            req_override = urllib.request.Request(
                f"http://127.0.0.1:{port}/v1/scrape",
                data=json.dumps({
                    "rawHtml": html,
                    "respectTdm": False,
                    "metadata": {"sourceURL": "http://127.0.0.1/test"},
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_override, timeout=5) as resp:
                res_override = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(res_override["success"])
            self.assertFalse(res_override["data"]["blocked_by_tdm_policy"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_http_api_js_render_and_multipage_crawl(self):
        import http.server
        import threading
        import urllib.request
        from decoder.server import create_server

        fake_ttf = base64.b64encode(_build_minimal_ttf([[], []], [(32, 1)])).decode("ascii")
        # Root SPA page injects a Sans AI block AND link to /page2 dynamically via JS!
        spa_root = (
            "<!doctype html><html><head><meta charset='utf-8'></head><body><div id='app'>Loading</div>"
            "<script>"
            "const st=document.createElement('style');"
            f"st.textContent='@font-face{{font-family:SansAISpa1;src:url(data:font/ttf;base64,{fake_ttf});}}';"
            "document.head.appendChild(st);"
            "document.getElementById('app').innerHTML='<div class=\"SansAISpa1\">spa-ok</div><a href=\"/page2\">Next</a>';"
            "</script></body></html>"
        ).encode("utf-8")
        page2 = b"<!doctype html><html><body><p>Second crawled page</p></body></html>"

        class SpaHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                return

            def do_GET(self):
                body = page2 if self.path == "/page2" else spa_root
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), SpaHandler)
        site_port = site.server_address[1]
        threading.Thread(target=site.serve_forever, daemon=True).start()

        api = create_server(host="127.0.0.1", port=0, default_respect_tdm=False)
        api_port = api.server_address[1]
        threading.Thread(target=api.serve_forever, daemon=True).start()
        try:
            # 1. Static HTTP fetch misses JS-injected Sans AI block
            req_static = urllib.request.Request(
                f"http://127.0.0.1:{api_port}/v1/scrape",
                data=json.dumps({"url": f"http://127.0.0.1:{site_port}/", "renderJs": False}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_static, timeout=15) as resp:
                r_static = json.loads(resp.read().decode("utf-8"))
            self.assertFalse(r_static["data"]["web_sans_ai_detected"])

            # 2. renderJs=True executes SPA JS in headless Chrome and catches the injected block + dynamic link!
            req_js = urllib.request.Request(
                f"http://127.0.0.1:{api_port}/v1/scrape",
                data=json.dumps({"url": f"http://127.0.0.1:{site_port}/", "renderJs": True, "waitFor": 100}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_js, timeout=30) as resp:
                r_js = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(r_js["success"])
            self.assertTrue(r_js["data"]["rendered_js"])
            self.assertTrue(r_js["data"]["web_sans_ai_detected"])

            # 3. /v1/crawl with renderJs=True discovers root SPA + dynamically linked /page2
            req_crawl = urllib.request.Request(
                f"http://127.0.0.1:{api_port}/v1/crawl",
                data=json.dumps({"url": f"http://127.0.0.1:{site_port}/", "renderJs": True, "waitFor": 100, "limit": 5, "maxDepth": 1}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_crawl, timeout=45) as resp:
                r_crawl = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(r_crawl["success"])
            self.assertEqual(r_crawl["status"], "completed")
            self.assertEqual(r_crawl["total"], 2)
            urls = {p["source_url"] for p in r_crawl["data"]}
            self.assertIn(f"http://127.0.0.1:{site_port}/", urls)
            self.assertIn(f"http://127.0.0.1:{site_port}/page2", urls)
        finally:
            api.shutdown()
            api.server_close()
            site.shutdown()
            site.server_close()

    def test_security_regressions_ssrf_reversed_tdm_and_concurrency(self):
        import concurrent.futures
        import threading
        import urllib.error
        import urllib.request
        from decoder.server import create_server

        api = create_server(host="127.0.0.1", port=0, default_respect_tdm=True)
        port = api.server_address[1]
        threading.Thread(target=api.serve_forever, daemon=True).start()
        try:
            # 1. file:// SSRF blocked with HTTP 400 on /v1/scrape and /v1/crawl
            for ep in ("/v1/scrape", "/v1/crawl"):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}{ep}",
                    data=json.dumps({"url": "file:///etc/passwd", "respectTdm": False}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req, timeout=5)
                self.assertEqual(ctx.exception.code, 400)

            # 2. Reversed-attribute TDM meta tag still blocks decoding by default
            rev_html = (
                '<!doctype html><meta content="1" name="tdm-reservation">'
                '<style>@font-face{font-family:SansAITdm2;src:url(data:font/ttf;base64,AAAA);}</style>'
                '<div class="SansAITdm2">test</div>'
            )
            req_tdm = urllib.request.Request(
                f"http://127.0.0.1:{port}/v1/scrape",
                data=json.dumps({"rawHtml": rev_html}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_tdm, timeout=5) as resp:
                body = json.loads(resp.read().decode("utf-8"))["data"]
            self.assertTrue(body["tdm_reservation_present"])
            self.assertTrue(body["blocked_by_tdm_policy"])

            # 3. 20 concurrent requests succeed with zero connection resets
            def hit(i):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/v1/decode",
                    data=json.dumps({"text": f"ok-{i}", "mode": "social"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status == 200

            with concurrent.futures.ThreadPoolExecutor(max_workers=20) as ex:
                self.assertEqual(sum(ex.map(hit, range(20))), 20)
        finally:
            api.shutdown()
            api.server_close()


if __name__ == "__main__":
    unittest.main()
