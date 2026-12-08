// Shared benchmark-ready telemetry schema for Publication Lab & SansDecoder by SynergAI.
// Portable standard ES module (zero chrome.* dependency) so web benchmark pages can reuse it directly.

export const TELEMETRY_SCHEMA = 'synergai.publication-lab.benchmark.v1';

export function nowMs() {
  return typeof performance !== 'undefined' && typeof performance.now === 'function'
    ? performance.now()
    : Date.now();
}

export function roundMs(ms) {
  return Math.round(Number(ms || 0) * 100) / 100;
}

export function createBenchmarkReceipt({
  operation,
  engine,
  elapsedMs,
  inputBytes = 0,
  outputBytes = 0,
  pages = 0,
  leakAudit = null,
  decoder = null,
  warnings = [],
  meta = {},
}) {
  const receipt = {
    schema: TELEMETRY_SCHEMA,
    product: 'SynergAI Publication Lab',
    operation,
    engine,
    elapsedMs: roundMs(elapsedMs),
    inputBytes: Number(inputBytes || 0),
    outputBytes: Number(outputBytes || 0),
    pages: Number(pages || 0),
    warnings: Array.isArray(warnings) ? [...warnings] : [],
  };
  if (leakAudit) receipt.leakAudit = { ...leakAudit };
  if (decoder) receipt.decoder = { ...decoder };
  if (meta && Object.keys(meta).length) receipt.meta = { ...meta };
  return receipt;
}

export function formatReceiptSummary(receipt) {
  if (!receipt) return '';
  const parts = [`${receipt.elapsedMs.toFixed(1)} ms`, receipt.engine];
  if (receipt.pages > 0) parts.push(`${receipt.pages} ${receipt.pages === 1 ? 'page' : 'pages'}`);
  if (receipt.leakAudit) {
    parts.push(
      `${receipt.leakAudit.textChars ?? 0} text chars · ${receipt.leakAudit.fonts ?? 0} fonts · ${receipt.leakAudit.metadataFields ?? 0} metadata leaks`,
    );
  }
  if (receipt.decoder) {
    const d = receipt.decoder;
    if (d.tdmBlocked) {
      parts.push('TDM opt-out respected');
    } else if (d.isSansAiCipher && d.totalInkedGlyphs > 0) {
      parts.push(`Sans AI cipher (${d.acceptedGlyphs}/${d.totalInkedGlyphs} glyphs, ${d.decoysSkipped} decoys skipped)`);
    } else if (d.isSansAiCipher) {
      parts.push('Perturbed text unwound');
    } else {
      parts.push('No Sans AI cipher detected');
    }
  }
  return parts.join(' · ');
}
