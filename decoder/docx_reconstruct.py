"""Pure-Python OOXML (.docx) reconstructor from decoded public PDF/Web text.

Produces a clean, valid editable Word document from the decoded text and page/font
geometry. Explicitly tagged in core metadata as a reconstruction from a public export,
distinct from byte-identical original recovery.
"""

from __future__ import annotations

from io import BytesIO
from typing import Optional, Sequence
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from .pdf_stream import DecodedPage

_CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>
</Types>
"""

_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>
</Relationships>
"""


def _core_xml(title: str, source_sha256: str) -> str:
    desc = (
        "Editable Word document reconstructed purely from a public Sans AI export by "
        "SansDecoder by SynergAI via non-OCR TrueType vector decoding "
        f"(public export SHA-256: {source_sha256}). "
        "This is a reconstructed editable copy, not a byte-identical original archive."
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f"<dc:title>{escape(title)}</dc:title>"
        "<dc:creator>SansDecoder by SynergAI</dc:creator>"
        f"<dc:description>{escape(desc)}</dc:description>"
        "</cp:coreProperties>\n"
    )


def build_reconstructed_docx(
    *,
    pages: Optional[Sequence[DecodedPage]] = None,
    plain_text: Optional[str] = None,
    title: str = "Reconstructed Document",
    source_sha256: str = "",
) -> bytes:
    """Create a valid editable .docx from decoded PDF pages or plain text."""
    body_parts = []
    width_twips = 12240  # 8.5 in default
    height_twips = 15840  # 11 in default

    if pages:
        width_twips = max(1440, int(round(pages[0].width_pt * 20)))
        height_twips = max(1440, int(round(pages[0].height_pt * 20)))
        for p_idx, page in enumerate(pages):
            if p_idx > 0:
                body_parts.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>')
            for line in page.lines:
                half_pts = max(12, int(round(line.size * 2)))
                body_parts.append(
                    "<w:p><w:r>"
                    f'<w:rPr><w:sz w:val="{half_pts}"/><w:szCs w:val="{half_pts}"/></w:rPr>'
                    f'<w:t xml:space="preserve">{escape(line.text)}</w:t>'
                    "</w:r></w:p>"
                )
    elif plain_text is not None:
        for line in plain_text.split("\n"):
            body_parts.append(
                "<w:p><w:r>"
                '<w:rPr><w:sz w:val="22"/><w:szCs w:val="22"/></w:rPr>'
                f'<w:t xml:space="preserve">{escape(line)}</w:t>'
                "</w:r></w:p>"
            )

    sect_pr = (
        "<w:sectPr>"
        f'<w:pgSz w:w="{width_twips}" w:h="{height_twips}"/>'
        '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440"/>'
        "</w:sectPr>"
    )
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>"
        + "".join(body_parts)
        + sect_pr
        + "</w:body></w:document>\n"
    )

    buf = BytesIO()
    members = {
        "[Content_Types].xml": _CONTENT_TYPES.encode("utf-8"),
        "_rels/.rels": _RELS.encode("utf-8"),
        "docProps/core.xml": _core_xml(title, source_sha256).encode("utf-8"),
        "word/document.xml": document_xml.encode("utf-8"),
    }
    with ZipFile(buf, "w") as zf:
        for name, data in members.items():
            info = ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            zf.writestr(info, data, compress_type=ZIP_DEFLATED)
    return buf.getvalue()
