import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

/**
 * Генерирует тестовый WAV с ритмичными всплесками.
 *
 * Зачем: чтобы измерить рассинхрон, оба канала должны получить один и тот же
 * звук. Проигрываем этот файл через колонки во время записи: системный канал
 * получит его напрямую, микрофон — через воздух.
 *
 * Использование:
 *   node scripts/make-test-tone.mjs [файл] [секунды]
 */

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const outFile = process.argv[2] ? path.resolve(process.argv[2]) : path.join(root, 'recordings', 'test-tone.wav');
const seconds = Number(process.argv[3]) || 12;
const SAMPLE_RATE = 48000;

function wavHeader(dataBytes, sampleRate, channels, bits) {
  const byteRate = (sampleRate * channels * bits) / 8;
  const blockAlign = (channels * bits) / 8;
  const buf = Buffer.alloc(44);
  buf.write('RIFF', 0);
  buf.writeUInt32LE(36 + dataBytes, 4);
  buf.write('WAVE', 8);
  buf.write('fmt ', 12);
  buf.writeUInt32LE(16, 16);
  buf.writeUInt16LE(1, 20);
  buf.writeUInt16LE(channels, 22);
  buf.writeUInt32LE(sampleRate, 24);
  buf.writeUInt32LE(byteRate, 28);
  buf.writeUInt16LE(blockAlign, 32);
  buf.writeUInt16LE(bits, 34);
  buf.write('data', 36);
  buf.writeUInt32LE(dataBytes, 40);
  return buf;
}

const total = SAMPLE_RATE * seconds;
const samples = new Int16Array(total);

// Всплеск каждые 700 мс: короткий тон 880 Гц с плавным затуханием.
// Ритм нужен, чтобы кросс-корреляция нашла однозначный максимум.
const period = 0.7;
const burst = 0.15;
for (let t = 0.3; t < seconds; t += period) {
  const start = Math.round(t * SAMPLE_RATE);
  const length = Math.round(burst * SAMPLE_RATE);
  for (let i = 0; i < length; i += 1) {
    const idx = start + i;
    if (idx >= total) break;
    const envelope = Math.sin((Math.PI * i) / length) ** 2;
    const value = Math.sin((2 * Math.PI * 880 * i) / SAMPLE_RATE) * envelope * 0.5;
    samples[idx] = Math.round(value * 32767);
  }
}

fs.mkdirSync(path.dirname(outFile), { recursive: true });
const data = Buffer.from(samples.buffer, samples.byteOffset, samples.byteLength);
fs.writeFileSync(outFile, Buffer.concat([wavHeader(data.length, SAMPLE_RATE, 1, 16), data]));

console.log(`Записан ${outFile}`);
console.log(`Длительность ${seconds} с, всплески каждые ${period} с`);
