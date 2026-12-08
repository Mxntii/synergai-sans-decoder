# Publication Lab and Sans AI 4.5.8

**Publication Lab integrated build 8b8d5fe.** All comparisons use the same owned inputs on the Lab Mac and Chrome for Testing 149.0.7827.55. The three independent Sans AI runs use the pinned release. Each input counts once in the paired score.

## Which output fits which job

- For an ordinary social post that keeps the author’s characters, Publication Lab returned the complete editor text on **124/124** cases. Sans AI returned it on 30 per run. Its copied social output changed character sequences on the other cases. The median Publication Lab post was 0.127× the bytes of its paired reference export.
- For a single post with a character budget, Publication Lab fit **113/124** custom limits and **112/124** Bluesky limits. Sans AI fit 65 to 66 and 78 to 83 per run, respectively. Both products can exceed a limit on long inputs. The Lab plain-text path preserves the full draft.
- For web delivery, the median Publication Lab visual HTML proof was **2.537×** the bytes of the paired Sans AI web clipboard output. Publication Lab embeds page images, while Sans AI supplies HTML for an existing web page. The HTML byte comparison measures these two deliverables in the forms each publisher provides.
- For document appearance, Publication Lab recorded lower mean ink-pixel error on **11/11** documents. PyMuPDF found nonempty text objects on 14 of 15 Sans AI PDF pages in the first repetition. That check measures text-layer presence only. Whether selecting that text yields the authored words, or exposes accessible reading order, remains unverified. Publication Lab’s public PDFs contained nonempty text objects on 0 pages and supplied separate reading companions.

## Output size

W/T/L counts cases where Publication Lab is smaller, tied or larger than the median of the three matching reference exports. The two product ranges give the smallest and largest observed output over the corpus. The ratio range uses the median reference export within each case.

| Export | Cases | W/T/L | Publication Lab | Sans AI, all runs | Median paired ratio | Paired ratio range |
|---|---:|---:|---:|---:|---:|---:|
| Social UTF-8 bytes | 124 | 94/30/0 | 1 to 5,735 | 2 to 46,904 | 0.127× | 0.086 to 1× |
| Social UTF-16 code units | 124 | 93/31/0 | 1 to 5,711 | 1 to 19,216 | 0.301× | 0.229 to 1× |
| Public HTML bytes | 124 | 0/0/124 | 55,743 to 1,838,843 | 32,175 to 86,325 | 2.537× | 1.708 to 21.319× |
| Public PDF bytes | 11 | 0/0/11 | 12,896 to 46,680 | 9,803 to 15,764 | 1.51× | 1.172 to 3.571× |

The companion files and optional cards are separate downloads. Their sizes are excluded from the public HTML and PDF rows. Publication Lab produced 138 PNG cards and 130 web proof pages. Card bytes summed per input ranged from 30,321 to 1,686,842. Private HTML sizes ranged from 741 to 6,757 bytes. The published PDF plus its private TXT ranged from 12,948 to 46,788 bytes.

## Social text, languages and budgets

The groups below count related examples once per case. Family counts show how many independently named subjects or format families the examples cover. Exact-text and limit ties mean both outputs had the same outcome, including cases where both exceeded the budget. Sizes favour fewer UTF-8 bytes. The custom limit is 280 or 300 grapheme clusters, as recorded per input. Bluesky requires both at most 300 grapheme clusters and at most 3,000 UTF-8 bytes.

| Input group | Cases | Families | Social bytes W/T/L | Exact text W/T/L | Custom limit W/T/L | Bluesky W/T/L | Web bytes W/T/L |
|---|---:|---:|---:|---:|---:|---:|---:|
| English prose | 52 | 26 | 52/0/0 | 52/0/0 | 45/7/0 | 26/26/0 | 0/0/52 |
| Language pairs | 24 | 12 | 5/19/0 | 5/19/0 | 0/24/0 | 0/24/0 | 0/0/24 |
| Unicode and formatting | 26 | 13 | 25/1/0 | 25/1/0 | 0/26/0 | 0/26/0 | 0/0/26 |
| Long text and layout | 7 | 3 | 6/1/0 | 6/1/0 | 0/7/0 | 0/7/0 | 0/0/7 |
| Budget boundaries | 15 | 5 | 6/9/0 | 6/9/0 | 4/11/0 | 5/10/0 | 0/0/15 |

Original English passages cover 26 genres and subjects. Language pairs include Arabic, Hebrew, Persian, Hindi in Devanagari, Bengali, Tamil, Thai, Chinese, Japanese, Korean, Greek and Russian. Separate mixed-direction cases combine Latin with Arabic or Hebrew and digits. These are logical-text comparisons. Visual ordering, shaping, screen-reader speech and human legibility require separate observations.

| Language family | Exact Lab / cases | Exact Sans AI / cases, run range |
|---|---:|---:|
| arabic | 2/2 | 2/2 |
| bengali | 2/2 | 2/2 |
| chinese | 2/2 | 2/2 |
| cyrillic | 2/2 | 0/2 |
| devanagari | 2/2 | 2/2 |
| greek | 2/2 | 0/2 |
| hebrew | 2/2 | 1/2 |
| japanese | 2/2 | 2/2 |
| korean | 2/2 | 2/2 |
| mixed-bidi | 2/2 | 0/2 |
| persian | 2/2 | 2/2 |
| tamil | 2/2 | 2/2 |
| thai | 2/2 | 2/2 |

Exactness compares character sequences after the browser textarea canonicalises CRLF and CR to LF. Publication Lab’s private HTML article matched 118/124 editor texts exactly and 124/124 after whitespace normalisation. The exact mismatches were tabular-spacing-a, tabular-spacing-b, hard-break-a, hard-break-b, line-endings-a, line-endings-b.  Its card alt files matched 124/124 after whitespace normalisation. Normalisation groups whitespace and trims its ends. This can conceal indentation and hard-break changes.

## Document measurements

The PDF inputs cover text, vector art, mixed page sizes, a register and a plate without text. Word adds an inline picture, table, explicit page break and accents. Each document receives one vote. Page errors are averaged within the document. PyMuPDF renders each source and output at 72 dpi on white. The Word control is a separate isolated LibreOffice export. Lower RGB mean absolute error (MAE, 0–255) means closer pixels. Ink uses the union of source and output pixels with any channel below 240.

| Document | Pages | Public PDF bytes, Lab / ref median | Whole-page MAE, Lab / ref median | Ink MAE, Lab / ref median |
|---|---:|---:|---:|---:|
| pdf-reading | 1 | 17,195 / 12,699 | 0.204 / 1.082 | 19.666 / 108.454 |
| pdf-legend | 1 | 19,479 / 12,719 | 0.348 / 11.904 | 3.63 / 142.021 |
| pdf-landscape | 1 | 14,975 / 9,915 | 0.369 / 25.754 | 1.965 / 167.947 |
| pdf-mixed-pages | 2 | 39,028 / 13,398 | 0.17 / 4.153 | 4.841 / 135.841 |
| pdf-atlas | 3 | 46,680 / 13,071 | 0.162 / 5.345 | 11.976 / 125.134 |
| pdf-inventory | 1 | 27,009 / 15,434 | 0.313 / 1.968 | 16.699 / 108.334 |
| docx-letter | 1 | 16,319 / 13,500 | 0.438 / 1.42 | 39.317 / 104.976 |
| docx-swatch | 1 | 12,896 / 11,003 | 0.357 / 2.762 | 17.024 / 132.032 |
| docx-register | 1 | 15,535 / 12,437 | 0.354 / 1.319 | 40.078 / 111.234 |
| docx-two-pages | 2 | 36,282 / 14,256 | 0.323 / 0.943 | 47.864 / 110.151 |
| docx-accents | 1 | 15,819 / 11,873 | 0.362 / 1.176 | 39.731 / 105.328 |

Page count and geometry within 0.5 pt matched the authored specification on 11/11 Publication Lab documents and 11 per Sans AI run. Of 9 authored colour rectangles across 5 documents, Publication Lab retained 95.349 to 100% of specified pixels. Sans AI retained 0%. The source controls measured 97.674 to 100%. Tolerance is 16 levels per RGB channel. 11/11 Publication Lab document companions matched all authored visible words in order after whitespace normalisation.

Publication Lab omitted the original working filename stem from both the public filename and PDF title on 11/11 cases. Sans AI omitted it on 0 per run. Keeping the source label can help a recipient identify a document. For the legend example, the measured filenames were publication-proof.pdf and pdf-legend - Sans AI.pdf. A neutral name can help when the source label is sensitive.

## Repetition, coverage and exclusions

All 124 text cases in 59 families and 11 documents in 8 families are identified by input SHA-256. The immutable input manifest digest is `ddbf3b135b2da47faba4af04384dac5f83ba08723aea558cefe174a1a592318d`. The reference archive digest is `89662efdfebd0ed4889c61c51642e30b80d86ea7fe0917b56d0b8494d3f81ab2`. The launcher verified 41 runtime files per repetition.

| Measure | Cases | Metric exclusions | W/T/L against reference median | Cases whose W/T/L changed between reference runs |
|---|---:|---:|---:|---:|
| Social byte size | 124 | 0 | 94/30/0 | 0 |
| Social UTF-16 length | 124 | 0 | 93/31/0 | 0 |
| Exact social sequence | 124 | 0 | 94/30/0 | 0 |
| Within custom budget | 124 | 0 | 49/75/0 | 10 |
| Within Bluesky budget | 124 | 0 | 31/93/0 | 20 |
| Public HTML byte size | 124 | 0 | 0/0/124 | 0 |
| Public PDF byte size | 11 | 0 | 0/0/11 | 0 |
| Page geometry | 11 | 0 | 0/11/0 | 0 |
| Whole-page MAE | 11 | 0 | 11/0/0 | 0 |
| Ink MAE | 11 | 0 | 11/0/0 | 0 |
| Neutral filename and title | 11 | 0 | 11/0/0 | 0 |
| Colour match by document | 5 | 6 | 5/0/0 | 0 |

The scored candidate recorded 0 failed cases and 0 retries. The reference adapter recorded 0 unavailable outputs across the three repetitions. Both adapters observed zero external HTTP requests from the tested browser pages. A preliminary unpaced candidate run missed five browser download events. The complete paced run supersedes that pilot.

Documents without authored colour regions are excluded from the colour comparison. No OCR, model interpretation, crawler extraction, accessibility compliance or independent visual reading test was run. The private-copy and card checks apply to Publication Lab. Reference social and web scores measure copied output, while candidate scores measure downloaded files. Runtime comparisons would mix these endpoints and browser pacing.

The raw measurements retain every repetition, case status and observed byte count. The paired JSON contains per-case results, per-group denominators and all three reference values for each scored metric. Related variants share a family. These descriptive results do not estimate performance on a population of users or documents.
