"""SansDecoder by SynergAI: non-OCR TrueType vector-contour font decoder for public Sans AI exports."""

from .decode import PRODUCT_NAME, decode_export, decode_html_bytes, decode_pdf_bytes, decode_social_text

__all__ = [
    "PRODUCT_NAME",
    "decode_export",
    "decode_html_bytes",
    "decode_pdf_bytes",
    "decode_social_text",
]

