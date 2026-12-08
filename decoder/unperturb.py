"""Deterministic reversal of Sans AI Web and Social Unicode text perturbation.

Reverses:
1. LRI + RLO ... PDF + PDI bidi chunk reversals (U+2066 U+202E ... U+202C U+2069).
2. Injected zero-width gap characters (U+200C, U+200D, U+2060, U+2063, U+034F) strictly
   where Sans AI injects them (between adjacent simple script/ASCII characters), preserving
   legitimate Persian/Arabic ZWNJ and Emoji ZWJ sequences.
3. Optional Social homoglyph reversal (the 24 Cyrillic/Greek lookalikes used in Social mode).
"""

from __future__ import annotations

import re
import unicodedata
from typing import Dict

LRI = "\u2066"
RLO = "\u202E"
PDF = "\u202C"
PDI = "\u2069"

ZERO_WIDTH_SET = frozenset(("\u200C", "\u200D", "\u2060", "\u2063", "\u034F"))
ZERO_WIDTH_RE = re.compile("[\u200C\u200D\u2060\u2063\u034F]+")
BIDI_BLOCK_RE = re.compile(f"{LRI}{RLO}([^{PDF}{PDI}]*){PDF}{PDI}")

# Inverse of Sans AI 4.5.8 Social homoglyph table (core/constants.js).
SOCIAL_HOMOGLYPH_TO_ASCII: Dict[str, str] = {
    # lowercase Cyrillic -> ASCII Latin
    "\u0430": "a",  # 1072
    "\u0441": "c",  # 1089
    "\u0435": "e",  # 1077
    "\u0456": "i",  # 1110
    "\u0458": "j",  # 1112
    "\u043E": "o",  # 1086
    "\u0440": "p",  # 1088
    "\u0455": "s",  # 1109
    "\u0445": "x",  # 1093
    "\u0443": "y",  # 1091
    # uppercase Cyrillic -> ASCII Latin
    "\u0410": "A",  # 1040
    "\u0412": "B",  # 1042
    "\u0421": "C",  # 1057
    "\u0415": "E",  # 1045
    "\u041D": "H",  # 1053
    "\u0406": "I",  # 1030
    "\u0408": "J",  # 1032
    "\u041C": "M",  # 1052
    "\u041E": "O",  # 1054
    "\u0420": "P",  # 1056
    "\u0405": "S",  # 1029
    "\u0422": "T",  # 1058
    "\u0474": "V",  # 1140
    "\u0425": "X",  # 1061
}

# Unicode scripts matched by Sans AI's SIMPLE pattern:
# /^(?:[0-9]|[\p{Script=Latin}\p{Script=Cyrillic}\p{Script=Greek}\p{Script=Armenian}\p{Script=Cherokee}]|[!-/:-@[-`{-~])$/u
_SIMPLE_SCRIPTS = ("LATIN", "CYRILLIC", "GREEK", "ARMENIAN", "CHEROKEE")


def _is_simple_char(ch: str) -> bool:
    if len(ch) != 1:
        return False
    cp = ord(ch)
    if 0x21 <= cp <= 0x7E:
        # Covers ASCII digits, ASCII Latin letters, and [!-/:-@[-`{-~] punctuation.
        return True
    name = unicodedata.name(ch, "")
    if not name:
        return False
    return any(script in name for script in _SIMPLE_SCRIPTS) and unicodedata.category(ch)[0] in ("L", "N")


def _has_combining_follower(text: str, index: int) -> bool:
    """True when text[index] is followed by a combining mark or variation/enclosing selector."""
    nxt = index + 1
    if nxt >= len(text):
        return False
    ch = text[nxt]
    if ch in ZERO_WIDTH_SET:
        return False
    cat = unicodedata.category(ch)
    if cat in ("Mn", "Mc", "Me"):
        return True
    cp = ord(ch)
    return 0xFE00 <= cp <= 0xFE0F or cp == 0x20E3


def unperturb_web_text(text: str) -> str:
    """Reverse Web perturbation (bidi LRI+RLO chunks and injected zero-width gaps)."""
    # Step 1: Unwind every LRI+RLO ... PDF+PDI block. Inside each block, every non-ZW
    # character was a single isSwappable codepoint written in reverse order with ZW gaps.
    def _unwind_block(match: re.Match) -> str:
        inner = match.group(1)
        cleaned = ZERO_WIDTH_RE.sub("", inner)
        return cleaned[::-1]

    unwound = BIDI_BLOCK_RE.sub(_unwind_block, text)

    # Step 2: Strip runs of ZERO_WIDTH_SET characters that sit directly between two
    # standalone simple characters (never touching Persian/Arabic ZWNJ or Emoji ZWJ).
    out = []
    n = len(unwound)
    i = 0
    while i < n:
        if unwound[i] in ZERO_WIDTH_SET:
            j = i
            while j < n and unwound[j] in ZERO_WIDTH_SET:
                j += 1
            left_idx = i - 1
            right_idx = j
            if (
                left_idx >= 0
                and right_idx < n
                and _is_simple_char(unwound[left_idx])
                and _is_simple_char(unwound[right_idx])
                and not _has_combining_follower(unwound, right_idx)
            ):
                i = j
                continue
            out.append(unwound[i:j])
            i = j
        else:
            out.append(unwound[i])
            i += 1
    return "".join(out)


_WORD_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)


def _is_cyrillic_non_homoglyph(ch: str) -> bool:
    return ch not in SOCIAL_HOMOGLYPH_TO_ASCII and "CYRILLIC" in unicodedata.name(ch, "")


def _is_latin_letter(ch: str) -> bool:
    return "LATIN" in unicodedata.name(ch, "")


def unperturb_social_text(text: str, *, undo_homoglyphs: bool = True) -> str:
    """Reverse Social perturbation (bidi chunks, zero-width gaps and Cyrillic homoglyphs).

    Uses per-word script detection with sentence context for 100%-ambiguous words
    (such as single-letter Cyrillic prepositions 'у', 'о', 'с' vs English 'a', 'I').
    """
    unwound = unperturb_web_text(text)
    if not undo_homoglyphs:
        return unwound

    matches = list(_WORD_TOKEN_RE.finditer(unwound))
    # Classify each word: 'cyrillic', 'latin', or 'ambiguous'.
    kinds = []
    for m in matches:
        word = m.group(0)
        has_native_cyrillic = any(_is_cyrillic_non_homoglyph(ch) for ch in word)
        has_latin = any(_is_latin_letter(ch) for ch in word)
        if has_native_cyrillic and not has_latin:
            kinds.append("cyrillic")
        elif has_latin:
            kinds.append("latin")
        else:
            kinds.append("ambiguous")

    # Resolve ambiguous words from nearest resolved neighbour word (default latin).
    resolved = list(kinds)
    for idx, kind in enumerate(kinds):
        if kind != "ambiguous":
            continue
        chosen = "latin"
        for dist in range(1, len(kinds)):
            left = idx - dist
            right = idx + dist
            left_k = kinds[left] if left >= 0 and kinds[left] != "ambiguous" else None
            right_k = kinds[right] if right < len(kinds) and kinds[right] != "ambiguous" else None
            if left_k or right_k:
                if left_k == "cyrillic" and right_k != "latin":
                    chosen = "cyrillic"
                elif right_k == "cyrillic" and left_k != "latin":
                    chosen = "cyrillic"
                else:
                    chosen = "latin"
                break
        resolved[idx] = chosen

    out = []
    pos = 0
    for m, kind in zip(matches, resolved):
        out.append(unwound[pos : m.start()])
        word = m.group(0)
        if kind == "cyrillic":
            out.append(word)
        else:
            out.append("".join(SOCIAL_HOMOGLYPH_TO_ASCII.get(ch, ch) for ch in word))
        pos = m.end()
    out.append(unwound[pos:])
    return "".join(out)
