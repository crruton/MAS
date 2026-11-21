/**
 * Собирает иконку приложения MAS в стиле серии MAI: белая «М» на зелёном.
 *
 * `nativeImage.createFromDataURL` не декодирует SVG, поэтому знак рисуется в
 * скрытом offscreen-окне Chromium и снимается как PNG.
 *
 * Результат:
 * - `assets/icon.png` — 256×256, иконка окна в режиме разработки;
 * - `assets/icon.ico` — все размеры, которые просит Windows.
 *
 * Почему ICO нужен многократным. Windows берёт из ICO разный размер для разных
 * мест: 16 — панель задач и заголовок окна, 24 — панель задач при 125 %,
 * 32 — рабочий стол, 48 — проводник, 256 — крупные значки. Если в файле только
 * 256, Windows масштабирует его сама и получает мыло. Проверено: ICO с одним
 * размером 256 давал размытую иконку в панели задач.
 *
 * Запуск: npm.cmd run icon
 */
const { app, BrowserWindow } = require('electron');
const fs = require('node:fs');
const path = require('node:path');

const PNG_SIZE = 256;
const ICO_SIZES = [16, 24, 32, 48, 64, 128, 256];

function svgFor(size) {
  return `
<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 256 256">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#12b981"/>
      <stop offset="1" stop-color="#0a8f5f"/>
    </linearGradient>
  </defs>
  <rect x="0" y="0" width="256" height="256" rx="58" fill="url(#g)"/>
  <text x="128" y="128" text-anchor="middle" dominant-baseline="central"
        font-family="Segoe UI, Arial, sans-serif" font-weight="800" font-size="150"
        fill="#ffffff">M</text>
</svg>`;
}

/**
 * Собирает ICO из готовых PNG. Формат: заголовок 6 байт, затем по 16 байт на
 * каждый размер, затем сами PNG подряд. Каждый PNG внутри ICO — отдельный
 * кадр, поэтому Windows не масштабирует картинку.
 */
function writeIco(frames) {
  const header = Buffer.alloc(6);
  header.writeUInt16LE(0, 0); // reserved
  header.writeUInt16LE(1, 2); // type: 1 = icon
  header.writeUInt16LE(frames.length, 4);

  const entries = [];
  let offset = 6 + frames.length * 16;
  for (const { size, png } of frames) {
    const entry = Buffer.alloc(16);
    // 256 в ICO записывается как 0: поле однобайтовое.
    entry.writeUInt8(size >= 256 ? 0 : size, 0);
    entry.writeUInt8(size >= 256 ? 0 : size, 1);
    entry.writeUInt8(0, 2); // палитра не нужна
    entry.writeUInt8(0, 3); // reserved
    entry.writeUInt16LE(1, 4); // planes
    entry.writeUInt16LE(32, 6); // бит на пиксель
    entry.writeUInt32LE(png.length, 8);
    entry.writeUInt32LE(offset, 12);
    entries.push(entry);
    offset += png.length;
  }

  return Buffer.concat([header, ...entries, ...frames.map((f) => f.png)]);
}

/**
 * Рисует знак в offscreen-окне 256×256 и возвращает nativeImage.
 *
 * Рисуем всегда в 256 и уменьшаем через `resize`. Причина: offscreen-окно
 * размером меньше 32 px не загружает data URL и падает с `ERR_FAILED (-2)`.
 * Проверено на 16 и 24 px. Уменьшение из 256 даёт ровные края.
 */
async function renderBase() {
  const win = new BrowserWindow({
    width: PNG_SIZE,
    height: PNG_SIZE,
    show: false,
    frame: false,
    transparent: true,
    webPreferences: { offscreen: true },
  });

  const html = `<!doctype html><html><body style="margin:0;background:transparent">${svgFor(PNG_SIZE)}</body></html>`;
  await win.loadURL(`data:text/html;charset=utf-8,${encodeURIComponent(html)}`);
  // Даём Chromium время отрисовать градиент и текст.
  await new Promise((resolve) => setTimeout(resolve, 400));

  const image = await win.webContents.capturePage({
    x: 0,
    y: 0,
    width: PNG_SIZE,
    height: PNG_SIZE,
  });
  win.destroy();
  return image;
}

app.whenReady().then(async () => {
  const outDir = path.join(__dirname, '..', 'assets');
  fs.mkdirSync(outDir, { recursive: true });

  const base = await renderBase();

  const frames = ICO_SIZES.map((size) => ({
    size,
    png: (size === PNG_SIZE ? base : base.resize({ width: size, height: size, quality: 'best' })).toPNG(),
  }));

  // PNG для окна: 256, как и раньше.
  const png256 = frames.find((f) => f.size === PNG_SIZE).png;
  fs.writeFileSync(path.join(outDir, 'icon.png'), png256);
  fs.writeFileSync(path.join(outDir, 'icon.ico'), writeIco(frames));

  console.log('icon.png:', png256.length, 'байт, 256x256');
  console.log(
    'icon.ico:',
    fs.statSync(path.join(outDir, 'icon.ico')).size,
    'байт, размеры:',
    ICO_SIZES.join(', '),
  );
  app.exit(0);
});
