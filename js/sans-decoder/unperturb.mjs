// Deterministic reversal of Sans AI Web and Social Unicode text perturbation.
// Exact JS port of decoder/unperturb.py:
// 1. Unwinds LRI+RLO ... PDF+PDI bidi blocks (U+2066 U+202E ... U+202C U+2069).
// 2. Strips injected zero-width gaps strictly between adjacent simple script/ASCII chars
//    (never touching legitimate Persian/Arabic ZWNJ or Emoji ZWJ sequences).
// 3. Reverses Social Cyrillic homoglyphs using per-word script context.

const ZERO_WIDTH_SET = new Set(['\u200C', '\u200D', '\u2060', '\u2063', '\u034F']);
const ZERO_WIDTH_RE = /[\u200C\u200D\u2060\u2063\u034F]+/g;
const BIDI_BLOCK_RE = /\u2066\u202E([^\u202C\u2069]*)\u202C\u2069/g;

export const SOCIAL_HOMOGLYPH_TO_ASCII = {
  '\u0430': 'a', '\u0441': 'c', '\u0435': 'e', '\u0456': 'i', '\u0458': 'j',
  '\u043E': 'o', '\u0440': 'p', '\u0455': 's', '\u0445': 'x', '\u0443': 'y',
  '\u0410': 'A', '\u0412': 'B', '\u0421': 'C', '\u0415': 'E', '\u041D': 'H',
  '\u0406': 'I', '\u0408': 'J', '\u041C': 'M', '\u041E': 'O', '\u0420': 'P',
  '\u0405': 'S', '\u0422': 'T', '\u0474': 'V', '\u0425': 'X',
};

const SIMPLE_CHAR_RE = /^(?:[\x21-\x7E]|[\p{Script=Latin}\p{Script=Cyrillic}\p{Script=Greek}\p{Script=Armenian}\p{Script=Cherokee}])$/u;
const COMBINING_RE = /^(?:[\p{Mn}\p{Mc}\p{Me}\uFE00-\uFE0F\u20E3])$/u;
const LATIN_RE = /\p{Script=Latin}/u;
const CYRILLIC_RE = /\p{Script=Cyrillic}/u;
const WORD_TOKEN_RE = /[\p{L}\p{N}]+/gu;

function isSimpleChar(ch) {
  return Boolean(ch) && SIMPLE_CHAR_RE.test(ch);
}

function hasCombiningFollower(chars, index) {
  const nxt = index + 1;
  if (nxt >= chars.length) return false;
  const ch = chars[nxt];
  if (ZERO_WIDTH_SET.has(ch)) return false;
  return COMBINING_RE.test(ch);
}

export function unperturbWebText(text) {
  const unwound = String(text || '').replace(BIDI_BLOCK_RE, (_m, inner) => {
    const cleaned = inner.replace(ZERO_WIDTH_RE, '');
    return [...cleaned].reverse().join('');
  });
  const chars = [...unwound];
  const out = [];
  let i = 0;
  while (i < chars.length) {
    if (ZERO_WIDTH_SET.has(chars[i])) {
      let j = i;
      while (j < chars.length && ZERO_WIDTH_SET.has(chars[j])) j++;
      const leftIdx = i - 1;
      const rightIdx = j;
      if (
        leftIdx >= 0 &&
        rightIdx < chars.length &&
        isSimpleChar(chars[leftIdx]) &&
        isSimpleChar(chars[rightIdx]) &&
        !hasCombiningFollower(chars, rightIdx)
      ) {
        i = j;
        continue;
      }
      for (let k = i; k < j; k++) out.push(chars[k]);
      i = j;
    } else {
      out.push(chars[i]);
      i++;
    }
  }
  return out.join('');
}

export function unperturbSocialText(text, { undoHomoglyphs = true } = {}) {
  const unwound = unperturbWebText(text);
  if (!undoHomoglyphs) return unwound;

  const matches = [...unwound.matchAll(WORD_TOKEN_RE)];
  const kinds = matches.map((m) => {
    const word = m[0];
    let hasNativeCyrillic = false;
    let hasLatin = false;
    for (const ch of word) {
      if (!Object.hasOwn(SOCIAL_HOMOGLYPH_TO_ASCII, ch) && CYRILLIC_RE.test(ch)) hasNativeCyrillic = true;
      if (LATIN_RE.test(ch)) hasLatin = true;
    }
    if (hasNativeCyrillic && !hasLatin) return 'cyrillic';
    if (hasLatin) return 'latin';
    return 'ambiguous';
  });

  const resolved = kinds.slice();
  for (let idx = 0; idx < kinds.length; idx++) {
    if (kinds[idx] !== 'ambiguous') continue;
    let chosen = 'latin';
    for (let dist = 1; dist < kinds.length; dist++) {
      const left = idx - dist;
      const right = idx + dist;
      const lk = left >= 0 && kinds[left] !== 'ambiguous' ? kinds[left] : null;
      const rk = right < kinds.length && kinds[right] !== 'ambiguous' ? kinds[right] : null;
      if (lk || rk) {
        if ((lk === 'cyrillic' && rk !== 'latin') || (rk === 'cyrillic' && lk !== 'latin')) {
          chosen = 'cyrillic';
        } else {
          chosen = 'latin';
        }
        break;
      }
    }
    resolved[idx] = chosen;
  }

  const out = [];
  let pos = 0;
  for (let i = 0; i < matches.length; i++) {
    const m = matches[i];
    out.push(unwound.slice(pos, m.index));
    const word = m[0];
    if (resolved[i] === 'cyrillic') {
      out.push(word);
    } else {
      let mapped = '';
      for (const ch of word) mapped += SOCIAL_HOMOGLYPH_TO_ASCII[ch] ?? ch;
      out.push(mapped);
    }
    pos = m.index + word.length;
  }
  out.push(unwound.slice(pos));
  return out.join('');
}
