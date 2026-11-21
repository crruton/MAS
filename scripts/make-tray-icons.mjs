/**
 * Генерация иконок трея.
 *
 * Зачем скрипт, а не готовые файлы: PNG собирается из кода, поэтому иконку
 * можно перекрасить одной строкой. `nativeImage.createFromDataURL` не
 * декодирует SVG, поэтому рисуем пиксели и пакуем PNG вручную.
 *
 * Запуск: node scripts/make-tray-icons.mjs
 * Результат: assets/tray-idle.png, assets/tray-recording.png (16x16 RGBA).
 */

import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const OUT_DIR = path.join(ROOT, 'assets');
const SIZE = 16;

/** Таблица CRC32 для чанков PNG. */
const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n += 1) {
    let c = n;
    for (let k = 0; k < 8; k += 1) {
      c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    }
    table[n] = c >>> 0;
  }
  return table;
})();

function crc32(buffer) {
  let crc = 0xffffffff;
  for (const byte of buffer) {
    crc = CRC_TABLE[(crc ^ byte) & 0xff] ^ (crc >>> 8);
  }
  return (crc ^ 0xffffffff) >>> 0;
}

function chunk(type, data) {
  const length = Buffer.alloc(4);
  length.writeUInt32BE(data.length, 0);
  const typeAndData = Buffer.concat([Buffer.from(type, 'ascii'), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(typeAndData), 0);
  return Buffer.concat([length, typeAndData, crc]);
}

/**
 * Собирает PNG из массива пикселей RGBA.
 * Фильтр 0 (None) для каждой строки: иконка маленькая, сжатие не важно.
 */
function encodePng(width, height, rgba) {
  const signature = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);

  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr.writeUInt8(8, 8); // бит на канал
  ihdr.writeUInt8(6, 9); // RGBA
  ihdr.writeUInt8(0, 10); // сжатие
  ihdr.writeUInt8(0, 11); // фильтр
  ihdr.writeUInt8(0, 12); // без интерлейса

  const stride = width * 4;
  const raw = Buffer.alloc((stride + 1) * height);
  for (let y = 0; y < height; y += 1) {
    raw[y * (stride + 1)] = 0;
    rgba.copy(raw, y * (stride + 1) + 1, y * stride, (y + 1) * stride);
  }

  return Buffer.concat([
    signature,
    chunk('IHDR', ihdr),
    chunk('IDAT', zlib.deflateSync(raw, { level: 9 })),
    chunk('IEND', Buffer.alloc(0)),
  ]);
}

/**
 * Рисует круг с мягким краем.
 * @param {[number, number, number]} rgb цвет заливки
 */
function circle(rgb) {
  const rgba = Buffer.alloc(SIZE * SIZE * 4);
  const center = (SIZE - 1) / 2;
  const radius = SIZE / 2 - 1;

  for (let y = 0; y < SIZE; y += 1) {
    for (let x = 0; x < SIZE; x += 1) {
      const dx = x - center;
      const dy = y - center;
      const distance = Math.sqrt(dx * dx + dy * dy);
      // Сглаживание: альфа линейно падает на границе радиуса.
      const alpha = Math.max(0, Math.min(1, radius - distance + 0.5));
      const offset = (y * SIZE + x) * 4;
      rgba[offset] = rgb[0];
      rgba[offset + 1] = rgb[1];
      rgba[offset + 2] = rgb[2];
      rgba[offset + 3] = Math.round(alpha * 255);
    }
  }
  return rgba;
}

const icons = [
  { file: 'tray-idle.png', rgb: [16, 185, 129], note: 'ожидание' },
  { file: 'tray-recording.png', rgb: [248, 113, 113], note: 'идёт запись' },
];

fs.mkdirSync(OUT_DIR, { recursive: true });

for (const icon of icons) {
  const png = encodePng(SIZE, SIZE, circle(icon.rgb));
  const target = path.join(OUT_DIR, icon.file);
  fs.writeFileSync(target, png);
  console.log(`${icon.file} — ${png.length} байт (${icon.note})`);
}

console.log(`Готово: ${OUT_DIR}`);
