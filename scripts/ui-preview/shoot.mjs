/**
 * Снимки интерфейса MAS без Electron.
 *
 * Оконный интерфейс (`renderer/index.html`) открывается из файла, мост
 * `window.mas` подменяет `mock-mas.js`. PWA снимается с работающего sidecar,
 * если задан `--pwa http://127.0.0.1:8765/app/`.
 *
 *   node scripts/ui-preview/shoot.mjs --out shots
 *   node scripts/ui-preview/shoot.mjs --out shots --pwa http://127.0.0.1:8765/app/
 *
 * Нужен Playwright: `require('playwright')` должен находить пакет.
 */
import { createRequire } from 'node:module';
import { mkdirSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const require = createRequire(import.meta.url);
let playwright;
try {
  playwright = require('playwright');
} catch {
  playwright = require(path.join(process.env.NODE_PATH || '/usr/lib/node_modules', 'playwright'));
}

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, '..', '..');
const args = process.argv.slice(2);
const opt = (name, fallback) => {
  const index = args.indexOf(`--${name}`);
  return index >= 0 ? args[index + 1] : fallback;
};
const out = path.resolve(opt('out', path.join(root, 'shots')));
const pwa = opt('pwa', '');
const scale = Number(opt('scale', '1'));
mkdirSync(out, { recursive: true });

const mock = readFileSync(path.join(here, 'mock-mas.js'), 'utf8');
// Данные для экранов справки и QR: настоящие страницы и настоящий QR-код.
const helpDir = path.join(root, 'docs', 'user-guide');
const help = {};
for (const name of ['README.md', '02-recording.md']) help[name] = readFileSync(path.join(helpDir, name), 'utf8');
let qr = '';
try {
  qr = await require('qrcode').toDataURL('https://mas.example.ts.net/app/#token=mas_demo_preview_only', { margin: 2, width: 280 });
} catch {
  qr = '';
}
const extras = `window.__HELP__ = ${JSON.stringify(help)}; window.__QR__ = ${JSON.stringify(qr)};`;
const page = pathToFileURL(path.join(root, 'renderer', 'index.html')).href;

const shots = [
  { name: 'desktop-detail', state: 'detail', width: 1440, height: 900 },
  { name: 'desktop-empty', state: 'empty', width: 1440, height: 900 },
  { name: 'desktop-list', state: 'list', width: 1440, height: 900 },
  { name: 'desktop-processing', state: 'processing', width: 1440, height: 900 },
  { name: 'desktop-offline', state: 'offline', width: 1440, height: 900 },
  { name: 'desktop-settings', state: 'detail', width: 1440, height: 900, action: 'settings' },
  { name: 'desktop-recording', state: 'detail', width: 1440, height: 900, action: 'record' },
  { name: 'desktop-search', state: 'list', width: 1440, height: 900, action: 'search' },
  { name: 'desktop-narrow', state: 'detail', width: 960, height: 760 },
  { name: 'desktop-call', state: 'list', width: 1440, height: 900, select: 'e5f6a1b2c3d4' },
  { name: 'desktop-failed', state: 'list', width: 1440, height: 900, select: 'c3d4e5f6a1b2' },
  { name: 'desktop-integrations', state: 'detail', width: 1440, height: 900, action: 'integrations' },
  { name: 'desktop-delete', state: 'detail', width: 1440, height: 900, action: 'delete' },
  { name: 'desktop-live', state: 'detail', width: 1440, height: 900, action: 'record', live: true },
  { name: 'desktop-trash', state: 'detail', width: 1440, height: 900, action: 'trash' },
  { name: 'desktop-help', state: 'detail', width: 1440, height: 900, action: 'help' },
  { name: 'desktop-qr', state: 'detail', width: 1440, height: 900, action: 'qr' },
  { name: 'desktop-onboarding', state: 'empty', width: 1440, height: 900, onboarding: true },
];

const browser = await playwright.chromium.launch({
  args: ['--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream', '--autoplay-policy=no-user-gesture-required'],
});
const report = [];

for (const shot of shots) {
  const context = await browser.newContext({ viewport: { width: shot.width, height: shot.height }, deviceScaleFactor: scale });
  const tab = await context.newPage();
  const errors = [];
  tab.on('pageerror', (error) => errors.push(error.message));
  tab.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text());
  });
  await tab.addInitScript({ content: mock + extras + (shot.onboarding ? '' : "try { localStorage.setItem('mas.onboarded', '1'); } catch {}") });
  await tab.goto(`${page}?state=${shot.state}${shot.live ? '&live=1' : ''}`);
  await tab.waitForTimeout(500);
  const select = shot.select || (await tab.evaluate(() => window.__MAS_PREVIEW__?.select));
  if (select) {
    await tab.locator(`[data-id="${select}"]`).first().click().catch(() => {});
    await tab.waitForTimeout(300);
  }
  if (shot.action === 'settings') {
    await tab.locator('#settings-open').click();
    await tab.waitForTimeout(300);
  }
  if (shot.action === 'integrations') {
    await tab.locator('#integrations-open').click();
    await tab.waitForTimeout(300);
  }
  if (shot.action === 'delete') {
    await tab.locator('#delete').click();
    await tab.waitForTimeout(300);
  }
  if (shot.action === 'record') {
    await tab.locator('#start').click();
    await tab.waitForTimeout(shot.live ? 3000 : 1500);
  }
  if (shot.action === 'trash') {
    await tab.locator('#trash-open').click();
    await tab.waitForTimeout(300);
  }
  if (shot.action === 'help') {
    await tab.locator('#help-open').click();
    await tab.waitForTimeout(300);
  }
  if (shot.action === 'qr') {
    await tab.locator('#integrations-open').click();
    await tab.waitForTimeout(200);
    await tab.locator('#phone-url').fill('https://mas.example.ts.net');
    await tab.locator('#phone-pair').click();
    await tab.waitForTimeout(400);
  }
  if (shot.action === 'search') {
    await tab.locator('#search').fill('клиент');
    await tab.waitForTimeout(700);
  }
  const file = path.join(out, `${shot.name}.png`);
  await tab.screenshot({ path: file, fullPage: false });
  report.push({ shot: shot.name, file, errors });
  await context.close();
}

if (pwa) {
  for (const [name, width, height] of [
    ['pwa-iphone', 390, 844],
    ['pwa-desktop', 1280, 800],
  ]) {
    const context = await browser.newContext({ viewport: { width, height }, deviceScaleFactor: scale, hasTouch: width < 500 });
    const tab = await context.newPage();
    const errors = [];
    tab.on('pageerror', (error) => errors.push(error.message));
    await tab.goto(pwa);
    await tab.waitForTimeout(800);
    const file = path.join(out, `${name}.png`);
    await tab.screenshot({ path: file, fullPage: true });
    report.push({ shot: name, file, errors });
    await context.close();
  }
}

await browser.close();
console.log(JSON.stringify(report, null, 2));
