"""Firecrawl-compatible wrapper for SansDecoder by SynergAI.

Provides a drop-in post-processor and optional Firecrawl client wrapper that inspects
Firecrawl scrape/crawl responses ({html, rawHtml, markdown, links, metadata}), detects
Sans AI 4.5.8 Web font embeds and linked Sans AI PDFs, and decodes them without OCR
into clean UTF-8 text / Markdown.

Ethical & operational governance:
- Detects `<meta name="tdm-reservation" content="1">` and Sans AI anti-AI notices.
- `respect_tdm=True` (default) refuses decoding when a TDM reservation opt-out is present,
  returning a structured audit record instead of decoded text.
- Set `respect_tdm=False` ONLY for authorized security evaluations, owned test fixtures
  or institutional academic-integrity pipelines.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import html as html_lib
import json
import os
import re
import shutil
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .atlas import DEFAULT_ATLAS_PATH, load_atlas, match_against_styles
from .decode import PRODUCT_NAME, decode_pdf_bytes
from .ttf_contours import build_glyph_geometry, parse_truetype
from .unperturb import unperturb_web_text

_META_TAG_RE = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
_META_NAME_TDM_RE = re.compile(r"""\bname\s*=\s*["']tdm-reservation["']""", re.IGNORECASE)
_META_CONTENT_ONE_RE = re.compile(r"""\bcontent\s*=\s*["']1["']""", re.IGNORECASE)


def _has_tdm_reservation(html_text: str) -> bool:
    for m in _META_TAG_RE.finditer(html_text):
        tag = m.group(0)
        if _META_NAME_TDM_RE.search(tag) and _META_CONTENT_ONE_RE.search(tag):
            return True
    return False


def _validate_http_url(url: str) -> str:
    parsed = urllib.parse.urlparse(str(url).strip())
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Unsupported or unsafe URL scheme (only http:// and https:// allowed): {url!r}")
    return parsed.geturl()
_SANS_AI_STYLE_RE = re.compile(
    r"<style[^>]*>(.*?@font-face[^<]*?SansAI[a-zA-Z0-9]+.*?)</style>",
    re.IGNORECASE | re.DOTALL,
)
_FONT_FACE_RE = re.compile(r"@font-face\s*\{([^}]*)\}", re.IGNORECASE | re.DOTALL)
_FAMILY_RE = re.compile(r"font-family\s*:\s*['\"]?(SansAI[a-zA-Z0-9]+)['\"]?", re.IGNORECASE)
_DATA_URI_RE = re.compile(r"url\(\s*['\"]?data:[^;,]*;base64,([A-Za-z0-9+/=\s]+)['\"]?\s*\)", re.IGNORECASE)
_SANS_AI_DIV_RE = re.compile(
    r'<div\b[^>]*class\s*=\s*["\'][^"\']*\b(SansAI[a-zA-Z0-9]+)\b[^"\']*["\'][^>]*>(.*?)</div>',
    re.IGNORECASE | re.DOTALL,
)
_ARIA_NOTICE_DIV_RE = re.compile(
    r'<div\b[^>]*aria-hidden\s*=\s*["\']true["\'][^>]*>.*?</div>',
    re.IGNORECASE | re.DOTALL,
)
_PDF_HREF_RE = re.compile(r'href\s*=\s*["\']([^"\'#?]+\.pdf(?:\?[^"\'#]*)?)["\']', re.IGNORECASE)
_ANY_HREF_RE = re.compile(r'<a\b[^>]*\bhref\s*=\s*["\']([^"\'#]+)["\']', re.IGNORECASE)
_TAG_STRIP_RE = re.compile(r"<[^>]+>")
_JS_RENDERER = Path(__file__).resolve().with_name("js_render.mjs")


def _find_node() -> str:
    for cand in (shutil.which("node"), "/opt/homebrew/bin/node", "/usr/local/bin/node"):
        if cand and Path(cand).is_file():
            return cand
    return "node"


def render_html_via_chrome(url: str, *, wait_ms: int = 350, timeout: int = 45) -> bytes:
    """Render a JS/SPA page locally using headless Chrome and return UTF-8 HTML bytes."""
    if not url.lower().startswith(("http://", "https://")):
        raise ValueError("Only http:// and https:// URLs are supported.")
    res = subprocess.run(
        [_find_node(), str(_JS_RENDERER), url, str(int(wait_ms))],
        capture_output=True,
        check=True,
        timeout=timeout,
    )
    return res.stdout


def _extract_all_sans_ai_fonts(html_text: str) -> Dict[str, bytes]:
    """Extract all inline base64 SansAI* TrueType fonts keyed by CSS font-family name."""
    import base64

    fonts: Dict[str, bytes] = {}
    for style_match in _SANS_AI_STYLE_RE.finditer(html_text):
        css = style_match.group(1)
        for face in _FONT_FACE_RE.finditer(css):
            body = face.group(1)
            fm = _FAMILY_RE.search(body)
            um = _DATA_URI_RE.search(body)
            if fm and um:
                b64 = re.sub(r"\s+", "", um.group(1))
                fonts[fm.group(1)] = base64.b64decode(b64)
    return fonts


def _decode_single_font_map(ttf_bytes: bytes, styles: Dict) -> Tuple[Dict[int, str], Dict[str, Any]]:
    tt = parse_truetype(ttf_bytes)
    observed = {}
    for cp, gid in tt.cmap.items():
        if gid == 0 or gid >= tt.num_glyphs:
            continue
        contours = tt.contours_by_gid[gid]
        if not contours:
            continue
        geo = build_glyph_geometry(contours, units_per_em=tt.units_per_em)
        if geo is not None:
            observed[cp] = geo
    style_name, matches = match_against_styles(observed, styles)
    cp_map = {cp: m.char for cp, m in matches.items() if m.accepted}
    stats = {
        "font_sha256": hashlib.sha256(ttf_bytes).hexdigest(),
        "detected_style": style_name,
        "total_inked_glyphs": len(matches),
        "accepted_glyphs": sum(1 for m in matches.values() if m.accepted),
        "max_chamfer": max((m.chamfer for m in matches.values()), default=0.0),
        "min_second_chamfer": min((m.second_chamfer for m in matches.values()), default=0.0),
    }
    return cp_map, stats


def decode_html_page_in_place(
    html_text: str,
    *,
    atlas_path: Optional[Path] = None,
    respect_tdm: bool = True,
) -> Dict[str, Any]:
    """Detect and decode every embedded Sans AI block inside an arbitrary webpage's HTML."""
    tdm_present = _has_tdm_reservation(html_text)
    fonts = _extract_all_sans_ai_fonts(html_text)
    if not fonts:
        return {
            "product": PRODUCT_NAME,
            "sans_ai_detected": False,
            "tdm_reservation_present": tdm_present,
            "blocked_by_tdm_policy": False,
            "blocks_decoded": 0,
            "decoded_blocks": [],
            "cleaned_html": html_text,
            "markdown_blocks": [],
        }

    if respect_tdm and tdm_present:
        return {
            "product": PRODUCT_NAME,
            "sans_ai_detected": True,
            "tdm_reservation_present": True,
            "blocked_by_tdm_policy": True,
            "blocks_decoded": 0,
            "decoded_blocks": [],
            "cleaned_html": html_text,
            "markdown_blocks": [],
        }

    styles = load_atlas(atlas_path)
    decoded_font_maps: Dict[str, Tuple[Dict[int, str], Dict[str, Any]]] = {}
    for family, ttf_bytes in fonts.items():
        decoded_font_maps[family] = _decode_single_font_map(ttf_bytes, styles)

    decoded_blocks: List[Dict[str, Any]] = []
    markdown_blocks: List[str] = []

    def _replace_div(match: re.Match) -> str:
        family = match.group(1)
        inner_raw = html_lib.unescape(_TAG_STRIP_RE.sub("", match.group(2)))
        if family not in decoded_font_maps:
            return match.group(0)
        cp_map, stats = decoded_font_maps[family]
        mapped = "".join(cp_map.get(ord(ch), ch) for ch in inner_raw)
        plain = unperturb_web_text(mapped)
        decoded_blocks.append({"font_family": family, "text": plain, **stats})
        markdown_blocks.append(plain)
        return f'<div data-sansdecoder-decoded="true">{html_lib.escape(plain)}</div>'

    cleaned = _SANS_AI_DIV_RE.sub(_replace_div, html_text)
    cleaned = _ARIA_NOTICE_DIV_RE.sub("", cleaned)

    return {
        "product": PRODUCT_NAME,
        "sans_ai_detected": True,
        "tdm_reservation_present": tdm_present,
        "blocked_by_tdm_policy": False,
        "blocks_decoded": len(decoded_blocks),
        "decoded_blocks": decoded_blocks,
        "cleaned_html": cleaned,
        "markdown_blocks": markdown_blocks,
    }


def _default_fetch_bytes(url: str, timeout: float = 20.0) -> bytes:
    safe_url = _validate_http_url(url)
    req = urllib.request.Request(safe_url, headers={"User-Agent": "SansDecoder-Firecrawl-Wrapper/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


class SansDecoderFirecrawlWrapper:
    """Wraps Firecrawl scrape responses (or a Firecrawl API endpoint) with non-OCR Sans AI decoding.

    Works in three modes:
    1. Pure post-processor: `process_firecrawl_document(doc)` on any Firecrawl JSON payload
       containing `rawHtml` / `html` / `metadata.sourceURL` (zero network needed when
       `fetch_pdf=None`, or resolves linked PDFs via a custom/HTTP fetcher).
    2. Local / self-hosted URL test mode (`scrape_url(url, use_firecrawl_api=False)`):
       fetches a local test server URL directly and decodes inline Web blocks + linked PDFs.
    3. Firecrawl API mode (`scrape_url(url, use_firecrawl_api=True, api_key=...)`):
       calls Firecrawl `/v1/scrape` requesting `formats: ["markdown", "rawHtml", "links"]`,
       then transparently decodes any Sans AI Web blocks and linked Sans AI PDFs.
    """

    def __init__(
        self,
        *,
        atlas_path: Optional[Path] = None,
        respect_tdm: bool = True,
        api_key: Optional[str] = None,
        api_base: str = "https://api.firecrawl.dev/v1",
        fetcher: Optional[Callable[[str], bytes]] = None,
    ) -> None:
        self.atlas_path = atlas_path or DEFAULT_ATLAS_PATH
        self.respect_tdm = respect_tdm
        self.api_key = api_key or os.environ.get("FIRECRAWL_API_KEY")
        self.api_base = api_base.rstrip("/")
        self.fetcher = fetcher or _default_fetch_bytes

    def process_firecrawl_document(
        self,
        doc: Dict[str, Any],
        *,
        decode_linked_pdfs: bool = True,
    ) -> Dict[str, Any]:
        """Post-process one Firecrawl scrape payload `{markdown, rawHtml, html, links, metadata}`."""
        raw_html = doc.get("rawHtml") or doc.get("html") or ""
        source_url = (doc.get("metadata") or {}).get("sourceURL") or doc.get("url") or ""

        web_report = decode_html_page_in_place(
            raw_html,
            atlas_path=self.atlas_path,
            respect_tdm=self.respect_tdm,
        )

        # Discover linked PDFs from Firecrawl `links` array or rawHtml `<a href="*.pdf">`.
        pdf_urls: List[str] = []
        seen = set()
        for link in doc.get("links") or []:
            if isinstance(link, str) and re.search(r"\.pdf(\?|$)", link, re.IGNORECASE):
                full = urllib.parse.urljoin(source_url, link) if source_url else link
                if full not in seen:
                    seen.add(full)
                    pdf_urls.append(full)
        for m in _PDF_HREF_RE.finditer(raw_html):
            full = urllib.parse.urljoin(source_url, m.group(1)) if source_url else m.group(1)
            if full not in seen:
                seen.add(full)
                pdf_urls.append(full)

        linked_pdfs: List[Dict[str, Any]] = []
        if decode_linked_pdfs and pdf_urls and not web_report["blocked_by_tdm_policy"]:
            for pdf_url in pdf_urls:
                try:
                    pdf_bytes = self.fetcher(pdf_url)
                    if not pdf_bytes.startswith(b"%PDF-"):
                        continue
                    has_tdm_pdf = b"<tdm:reservation>1</tdm:reservation>" in pdf_bytes
                    if self.respect_tdm and has_tdm_pdf:
                        linked_pdfs.append(
                            {
                                "url": pdf_url,
                                "sans_ai_detected": True,
                                "tdm_reservation_present": True,
                                "blocked_by_tdm_policy": True,
                                "text": "",
                            }
                        )
                        continue
                    res = decode_pdf_bytes(pdf_bytes, atlas_path=self.atlas_path)
                    res.pop("_page_objects", None)
                    linked_pdfs.append(
                        {
                            "url": pdf_url,
                            "sans_ai_detected": res["is_sans_ai_cipher"],
                            "tdm_reservation_present": has_tdm_pdf,
                            "blocked_by_tdm_policy": False,
                            "pages": res["page_count"],
                            "elapsed_ms": res["elapsed_ms"],
                            "glyphs_accepted": res["accepted_glyphs"],
                            "glyphs_total": res["total_inked_glyphs"],
                            "max_chamfer": res["max_chamfer"],
                            "min_second_chamfer": res["min_second_chamfer"],
                            "text": res["text"],
                        }
                    )
                except Exception as exc:
                    linked_pdfs.append({"url": pdf_url, "error": f"{type(exc).__name__}: {exc}"})

        # Assemble combined clean Markdown output.
        md_sections: List[str] = []
        if web_report["markdown_blocks"]:
            md_sections.extend(web_report["markdown_blocks"])
        elif doc.get("markdown"):
            md_sections.append(str(doc["markdown"]))
        for pdf_rec in linked_pdfs:
            if pdf_rec.get("text"):
                md_sections.append(f"## Linked PDF: {pdf_rec['url']}\n\n{pdf_rec['text']}")

        # Collect same-origin page links for multi-page /v1/crawl support
        page_links: List[str] = []
        seen_links = set()
        for m in _ANY_HREF_RE.finditer(raw_html):
            href = html_lib.unescape(m.group(1)).strip()
            if not href or href.lower().startswith(("javascript:", "mailto:", "tel:", "data:")):
                continue
            full = urllib.parse.urljoin(source_url, href) if source_url else href
            full = urllib.parse.urldefrag(full)[0]
            if full not in seen_links:
                seen_links.add(full)
                page_links.append(full)

        return {
            "product": PRODUCT_NAME,
            "wrapper": "firecrawl-adapter",
            "source_url": source_url,
            "respect_tdm": self.respect_tdm,
            "tdm_reservation_present": web_report["tdm_reservation_present"],
            "blocked_by_tdm_policy": web_report["blocked_by_tdm_policy"],
            "web_sans_ai_detected": web_report["sans_ai_detected"],
            "web_blocks_decoded": web_report["blocks_decoded"],
            "web_blocks": web_report["decoded_blocks"],
            "linked_pdfs": linked_pdfs,
            "links": page_links,
            "markdown": "\n\n".join(md_sections),
        }

    def scrape_url(
        self,
        url: str,
        *,
        use_firecrawl_api: bool = False,
        decode_linked_pdfs: bool = True,
        render_js: bool = False,
        wait_ms: int = 350,
    ) -> Dict[str, Any]:
        """Scrape a URL (via Firecrawl API, headless Chrome JS render, or direct HTTP) and decode Sans AI."""
        url = _validate_http_url(url)
        if use_firecrawl_api:
            if not self.api_key:
                raise ValueError("FIRECRAWL_API_KEY is required when use_firecrawl_api=True.")
            payload = json.dumps({"url": url, "formats": ["markdown", "rawHtml", "links"]}).encode("utf-8")
            req = urllib.request.Request(
                f"{self.api_base}/scrape",
                data=payload,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=60) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            firecrawl_doc = body.get("data", body)
            if "metadata" not in firecrawl_doc:
                firecrawl_doc["metadata"] = {"sourceURL": url}
            return self.process_firecrawl_document(firecrawl_doc, decode_linked_pdfs=decode_linked_pdfs)

        # Direct HTTP fetch or local headless-Chrome JS render for SPAs
        if render_js and not re.search(r"\.pdf(\?|$)", url, re.IGNORECASE):
            raw = render_html_via_chrome(url, wait_ms=wait_ms)
        else:
            raw = self.fetcher(url)
        if raw.startswith(b"%PDF-"):
            has_tdm_pdf = b"<tdm:reservation>1</tdm:reservation>" in raw
            if self.respect_tdm and has_tdm_pdf:
                return {
                    "product": PRODUCT_NAME,
                    "wrapper": "firecrawl-adapter",
                    "source_url": url,
                    "respect_tdm": True,
                    "tdm_reservation_present": True,
                    "blocked_by_tdm_policy": True,
                    "markdown": "",
                }
            res = decode_pdf_bytes(raw, atlas_path=self.atlas_path)
            res.pop("_page_objects", None)
            return {
                "product": PRODUCT_NAME,
                "wrapper": "firecrawl-adapter",
                "source_url": url,
                "respect_tdm": self.respect_tdm,
                "tdm_reservation_present": has_tdm_pdf,
                "blocked_by_tdm_policy": False,
                "pdf_result": res,
                "markdown": res["text"],
            }

        doc = {"rawHtml": raw.decode("utf-8", errors="replace"), "metadata": {"sourceURL": url}}
        out = self.process_firecrawl_document(doc, decode_linked_pdfs=decode_linked_pdfs)
        out["rendered_js"] = bool(render_js)
        return out

    def crawl_site(
        self,
        start_url: str,
        *,
        limit: int = 10,
        max_depth: int = 2,
        render_js: bool = False,
        wait_ms: int = 350,
        decode_linked_pdfs: bool = True,
        use_firecrawl_api: bool = False,
    ) -> Dict[str, Any]:
        """Bounded same-origin site crawler exposing a Firecrawl-compatible `/v1/crawl` payload."""
        start_url = _validate_http_url(start_url)
        parsed_root = urllib.parse.urlparse(start_url)
        root_origin = (parsed_root.scheme.lower(), parsed_root.netloc.lower())
        limit = max(1, min(100, int(limit)))
        max_depth = max(0, min(5, int(max_depth)))

        queue: collections.deque = collections.deque([(urllib.parse.urldefrag(start_url)[0], 0)])
        visited = set()
        pages: List[Dict[str, Any]] = []

        while queue and len(pages) < limit:
            cur_url, depth = queue.popleft()
            if cur_url in visited:
                continue
            visited.add(cur_url)
            try:
                page_res = self.scrape_url(
                    cur_url,
                    use_firecrawl_api=use_firecrawl_api,
                    decode_linked_pdfs=decode_linked_pdfs,
                    render_js=render_js,
                    wait_ms=wait_ms,
                )
            except Exception as exc:
                pages.append({"source_url": cur_url, "error": f"{type(exc).__name__}: {exc}"})
                continue

            pages.append(page_res)
            if depth < max_depth and not page_res.get("blocked_by_tdm_policy"):
                for nxt in page_res.get("links") or []:
                    if re.search(r"\.pdf(\?|$)", nxt, re.IGNORECASE):
                        continue
                    p = urllib.parse.urlparse(nxt)
                    if (p.scheme.lower(), p.netloc.lower()) == root_origin and nxt not in visited:
                        queue.append((nxt, depth + 1))

        return {
            "product": PRODUCT_NAME,
            "status": "completed",
            "total": len(pages),
            "completed": len(pages),
            "rendered_js": bool(render_js),
            "data": pages,
        }


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        description="SansDecoder by SynergAI Firecrawl wrapper: decode Sans AI Web embeds & linked PDFs."
    )
    parser.add_argument("target", help="URL (http://127.0.0.1:... or https://...) or local Firecrawl JSON file.")
    parser.add_argument("--firecrawl-api", action="store_true", help="Fetch via Firecrawl /v1/scrape API.")
    parser.add_argument(
        "--override-tdm-for-authorized-test",
        action="store_true",
        help="Decode even if tdm-reservation=1 is present (use only for authorized security tests / LMS).",
    )
    parser.add_argument("--atlas", type=Path, default=DEFAULT_ATLAS_PATH)
    parser.add_argument("--out", type=Path, help="Write JSON result to file.")
    args = parser.parse_args(argv)

    wrapper = SansDecoderFirecrawlWrapper(
        atlas_path=args.atlas,
        respect_tdm=not args.override_tdm_for_authorized_test,
    )
    target_path = Path(args.target)
    if target_path.exists() and target_path.is_file():
        doc = json.loads(target_path.read_text(encoding="utf-8"))
        out = wrapper.process_firecrawl_document(doc)
    else:
        out = wrapper.scrape_url(args.target, use_firecrawl_api=args.firecrawl_api)

    encoded = json.dumps(out, ensure_ascii=False, indent=2) + "\n"
    if args.out is not None:
        args.out.write_text(encoded, encoding="utf-8")
    else:
        print(encoded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
