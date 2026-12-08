// Minimal headless-Chrome DOM renderer for SansDecoder by SynergAI (`renderJs: true`).
// Renders dynamic JavaScript/SPA pages locally without Docker or AGPL dependencies.
import {execFileSync} from 'node:child_process';
import {existsSync} from 'node:fs';
import {dirname, resolve} from 'node:path';
import {fileURLToPath, pathToFileURL} from 'node:url';

const __dirname = dirname(fileURLToPath(import.meta.url));
const repoRoot = resolve(__dirname, '..');

async function loadChromium() {
  const envPath = process.env.SANSDECODER_PLAYWRIGHT || process.env.PUBLICATION_LAB_PLAYWRIGHT;
  if (envPath && existsSync(envPath)) {
    const pw = await import(pathToFileURL(envPath).href);
    return pw.chromium;
  }
  try {
    const pw = await import('playwright');
    return pw.chromium;
  } catch {
    const mod = await import('../tests/chrome-session.mjs');
    const tools = await mod.browserTools();
    return tools.chromium;
  }
}

function findChrome(chromium) {
  const envChrome = process.env.SANSDECODER_CHROME || process.env.PUBLICATION_LAB_CHROME;
  if (envChrome && existsSync(envChrome)) {
    return envChrome;
  }
  try {
    const bundled = chromium.executablePath?.();
    if (bundled && existsSync(bundled)) return bundled;
  } catch {}
  try {
    const out = execFileSync(
      'python3',
      ['-B', '-c', 'import sys; sys.path.insert(0,"host"); from launch import testing_chrome; print(testing_chrome())'],
      {cwd: repoRoot, encoding: 'utf8'},
    ).trim();
    if (out && existsSync(out)) return out;
  } catch {}
  const macChrome = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
  if (existsSync(macChrome)) return macChrome;
  return undefined;
}

const [urlArg, waitArg] = process.argv.slice(2);
if (!urlArg || !/^https?:\/\//i.test(urlArg)) {
  process.stderr.write('Usage: node js_render.mjs <http(s)://url> [waitMs]\n');
  process.exit(2);
}
const waitMs = Math.max(0, Math.min(10000, Number(waitArg || 350)));

const chromium = await loadChromium();
const executablePath = findChrome(chromium);
const browser = await chromium.launch({...(executablePath ? {executablePath} : {}), headless: true});
try {
  const page = await browser.newPage({viewport: {width: 1280, height: 900}});
  await page.goto(urlArg, {waitUntil: 'networkidle', timeout: 30000});
  if (waitMs > 0) await page.waitForTimeout(waitMs);
  const html = await page.content();
  process.stdout.write(html);
} finally {
  await browser.close();
}
