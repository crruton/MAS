import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';

/**
 * Самопроверка анализатора рассинхрона на синтетических WAV.
 *
 * Генерируем два сигнала с известным сдвигом и проверяем, что анализатор
 * находит именно его. Это нужно, чтобы доверять результату на реальной записи.
 */

const SAMPLE_RATE = 48000;
const SECONDS = 6;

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

/**
 * Сигнал: тишина, затем серия «всплесков» в заданные моменты.
 * Всплеск — короткий шум с затуханием. Такой сигнал похож на речь по
 * огибающей и хорошо коррелирует.
 */
function makeSignal(events, shiftMs) {
  const total = SAMPLE_RATE * SECONDS;
  const samples = new Int16Array(total);
  for (const eventMs of events) {
    const start = Math.round(((eventMs + shiftMs) / 1000) * SAMPLE_RATE);
    const length = Math.round(0.12 * SAMPLE_RATE);
    for (let i = 0; i < length; i += 1) {
      const idx = start + i;
      if (idx < 0 || idx >= total) continue;
      const decay = Math.exp(-i / (0.03 * SAMPLE_RATE));
      const noise = (Math.random() * 2 - 1) * decay * 0.6;
      samples[idx] = Math.max(-32768, Math.min(32767, Math.round(noise * 32767)));
    }
  }
  return samples;
}

function writeWav(file, samples) {
  const data = Buffer.from(samples.buffer, samples.byteOffset, samples.byteLength);
  fs.writeFileSync(file, Buffer.concat([wavHeader(data.length, SAMPLE_RATE, 1, 16), data]));
}

const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'mas-sync-'));
const events = [500, 1200, 1900, 2600, 3300, 4000, 4700];
const KNOWN_SHIFT_MS = 250;

// mic отстаёт от system на KNOWN_SHIFT_MS.
writeWav(path.join(dir, 'test-mic.wav'), makeSignal(events, KNOWN_SHIFT_MS));
writeWav(path.join(dir, 'test-system.wav'), makeSignal(events, 0));

console.log(`Синтетика: известный сдвиг ${KNOWN_SHIFT_MS} мс, папка ${dir}`);
console.log('Запускаю анализатор...\n');

const { spawnSync } = await import('node:child_process');
const result = spawnSync(process.execPath, [path.join(import.meta.dirname, 'analyze-sync.mjs'), dir], {
  encoding: 'utf8',
});

process.stdout.write(result.stdout || '');
process.stderr.write(result.stderr || '');

const match = (result.stdout || '').match(/сдвиг: (-?\d+) мс/);
if (!match) {
  console.error('\nСАМОПРОВЕРКА ПРОВАЛЕНА: анализатор не выдал сдвиг');
  process.exit(1);
}

const found = Number(match[1]);
// mic отстаёт на KNOWN_SHIFT_MS, значит ожидаемый lag отрицательный.
const expected = -KNOWN_SHIFT_MS;
const error = Math.abs(found - expected);
console.log(`\nНайдено ${found} мс, ожидалось ${expected} мс, ошибка ${error} мс`);

if (error <= 20) {
  console.log('САМОПРОВЕРКА ПРОЙДЕНА');
  fs.rmSync(dir, { recursive: true, force: true });
  process.exit(0);
}

console.error('САМОПРОВЕРКА ПРОВАЛЕНА: ошибка больше 20 мс');
process.exit(1);
