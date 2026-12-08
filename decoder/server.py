"""SansDecoder by SynergAI: Firecrawl-compatible local HTTP API server.

Provides a lightweight, zero-Docker, zero-AGPL HTTP service exposing Firecrawl-compatible
endpoints (`/v1/scrape`, `/v1/decode`, `/health`) backed by SansDecoder by SynergAI.
Can run standalone against direct HTTP URLs, post-process Firecrawl payloads, or proxy
to an upstream Firecrawl OSS/Cloud instance when FIRECRAWL_API_KEY / --upstream is configured.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional

from .atlas import DEFAULT_ATLAS_PATH
from .decode import PRODUCT_NAME, decode_html_bytes, decode_pdf_bytes, decode_social_text
from .firecrawl_wrapper import SansDecoderFirecrawlWrapper


class _PooledHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    request_queue_size = 64


def create_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8787,
    atlas_path: Path = DEFAULT_ATLAS_PATH,
    default_respect_tdm: bool = True,
    upstream_firecrawl_url: Optional[str] = None,
    firecrawl_api_key: Optional[str] = None,
) -> ThreadingHTTPServer:
    """Create a configured ThreadingHTTPServer for SansDecoder by SynergAI."""

    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, status: int, body: Dict[str, Any]) -> None:
            raw = (json.dumps(body, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 64 * 1024 * 1024:
                raise ValueError("Request body must be between 1 byte and 64 MiB.")
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "product": PRODUCT_NAME,
                        "default_respect_tdm": default_respect_tdm,
                        "upstream_firecrawl_configured": bool(upstream_firecrawl_url),
                        "endpoints": ["/health", "/v1/scrape", "/v1/crawl", "/v1/decode"],
                    },
                )
                return
            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            try:
                req = self._read_json()
            except Exception as exc:
                self._send_json(400, {"success": False, "error": f"Invalid JSON: {exc}"})
                return

            if self.path == "/v1/scrape":
                url = req.get("url")
                raw_html = req.get("rawHtml") or req.get("html")
                respect_tdm = bool(req.get("respectTdm", default_respect_tdm))
                use_upstream = bool(req.get("useFirecrawlApi", False)) and bool(upstream_firecrawl_url or firecrawl_api_key)
                decode_pdfs = bool(req.get("decodeLinkedPdfs", True))
                render_js = bool(req.get("renderJs", False))
                wait_ms = int(req.get("waitFor", 350))

                wrapper = SansDecoderFirecrawlWrapper(
                    atlas_path=atlas_path,
                    respect_tdm=respect_tdm,
                    api_key=req.get("firecrawlApiKey") or firecrawl_api_key,
                    api_base=upstream_firecrawl_url or "https://api.firecrawl.dev/v1",
                )
                try:
                    if raw_html is not None:
                        data = wrapper.process_firecrawl_document(req, decode_linked_pdfs=decode_pdfs)
                    elif url:
                        data = wrapper.scrape_url(
                            str(url),
                            use_firecrawl_api=use_upstream,
                            decode_linked_pdfs=decode_pdfs,
                            render_js=render_js,
                            wait_ms=wait_ms,
                        )
                    else:
                        self._send_json(400, {"success": False, "error": "Provide 'url' or 'rawHtml'."})
                        return
                    self._send_json(200, {"success": True, "data": data})
                except ValueError as exc:
                    self._send_json(400, {"success": False, "error": str(exc)})
                except Exception as exc:
                    self._send_json(500, {"success": False, "error": f"{type(exc).__name__}: {exc}"})
                return

            if self.path == "/v1/crawl":
                url = req.get("url")
                if not url:
                    self._send_json(400, {"success": False, "error": "Provide 'url'."})
                    return
                respect_tdm = bool(req.get("respectTdm", default_respect_tdm))
                use_upstream = bool(req.get("useFirecrawlApi", False)) and bool(upstream_firecrawl_url or firecrawl_api_key)
                decode_pdfs = bool(req.get("decodeLinkedPdfs", True))
                render_js = bool(req.get("renderJs", False))
                wait_ms = int(req.get("waitFor", 350))
                limit = int(req.get("limit", 10))
                max_depth = int(req.get("maxDepth", 2))

                wrapper = SansDecoderFirecrawlWrapper(
                    atlas_path=atlas_path,
                    respect_tdm=respect_tdm,
                    api_key=req.get("firecrawlApiKey") or firecrawl_api_key,
                    api_base=upstream_firecrawl_url or "https://api.firecrawl.dev/v1",
                )
                try:
                    crawl_res = wrapper.crawl_site(
                        str(url),
                        limit=limit,
                        max_depth=max_depth,
                        render_js=render_js,
                        wait_ms=wait_ms,
                        decode_linked_pdfs=decode_pdfs,
                        use_firecrawl_api=use_upstream,
                    )
                    self._send_json(200, {"success": True, **crawl_res})
                except ValueError as exc:
                    self._send_json(400, {"success": False, "error": str(exc)})
                except Exception as exc:
                    self._send_json(500, {"success": False, "error": f"{type(exc).__name__}: {exc}"})
                return

            if self.path == "/v1/decode":
                mode = str(req.get("mode", "auto"))
                b64 = req.get("contentBase64")
                text_in = req.get("text")
                try:
                    if b64 is not None:
                        raw = base64.b64decode(b64)
                        if mode == "auto":
                            mode = "pdf" if raw.startswith(b"%PDF-") else "web"
                        if mode == "pdf":
                            res = decode_pdf_bytes(raw, atlas_path=atlas_path)
                            res.pop("_page_objects", None)
                        elif mode == "web":
                            res = decode_html_bytes(raw, atlas_path=atlas_path)
                        else:
                            res = decode_social_text(raw.decode("utf-8"))
                    elif text_in is not None:
                        if mode == "web" or (mode == "auto" and "@font-face" in text_in):
                            res = decode_html_bytes(str(text_in).encode("utf-8"), atlas_path=atlas_path)
                        else:
                            res = decode_social_text(str(text_in))
                    else:
                        self._send_json(400, {"success": False, "error": "Provide 'contentBase64' or 'text'."})
                        return
                    self._send_json(200, {"success": True, "data": res})
                except Exception as exc:
                    self._send_json(500, {"success": False, "error": f"{type(exc).__name__}: {exc}"})
                return

            self._send_json(404, {"success": False, "error": "Not found"})

    return _PooledHTTPServer((host, port), Handler)


def main() -> int:
    parser = argparse.ArgumentParser(description=f"{PRODUCT_NAME} Firecrawl-compatible local HTTP API server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--atlas", type=Path, default=DEFAULT_ATLAS_PATH)
    parser.add_argument("--upstream-firecrawl", default=os.environ.get("FIRECRAWL_API_BASE"))
    parser.add_argument(
        "--default-override-tdm",
        action="store_true",
        help="Default respectTdm=False (for dedicated internal LMS / authorised security test servers only).",
    )
    args = parser.parse_args()

    srv = create_server(
        host=args.host,
        port=args.port,
        atlas_path=args.atlas,
        default_respect_tdm=not args.default_override_tdm,
        upstream_firecrawl_url=args.upstream_firecrawl,
        firecrawl_api_key=os.environ.get("FIRECRAWL_API_KEY"),
    )
    print(f"{PRODUCT_NAME} API listening on http://{args.host}:{args.port} (/health, /v1/scrape, /v1/crawl, /v1/decode)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
