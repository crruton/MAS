import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

/**
 * Измеряет рассинхрон между каналами mic и system.
 *
 * Метод: кросс-корреляция огибающих громкости. Огибающая считается окнами по
 * 10 мс, затем ищется сдвиг, при котором корреляция максимальна. Сдвиг в окнах
 * умножается на 10 мс — это и есть рассинхрон.
 *
 * Почему огибающая, а не сами сэмплы: каналы пишут разные источники, форма
 * волны у них не совпадает. Совпадает момент, когда звук стал громче.
 *
 * Использование:
 *   node scripts/analyze-sync.mjs [папка]
 */

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const dir = process.argv[2] ? path.resolve(process.argv[2]) : path.join(root, 'recordings');

const WINDOW_MS = 10;
const MAX_LAG_MS = 2000;

function readWav(file) {
  const buf = fs.readFileSync(file);
  if (buf.toString('ascii', 0, 4) !== 'RIFF' || buf.toString('ascii', 8, 12) !== 'WAVE') {
    throw new Error(`${path.basename(file)}: не WAV`);
  }
  let offset = 12;
  let fmt = null;
  let data = null;
  while (offset + 8 <= buf.length) {
    const id = buf.toString('ascii', offset, offset + 4);
    const size = buf.readUInt32LE(offset + 4);
    const body = offset + 8;
    if (id === 'fmt ') {
      fmt = {
        format: buf.readUInt16LE(body),
        channels: buf.readUInt16LE(body + 2),
        sampleRate: buf.readUInt32LE(body + 4),
        bits: buf.readUInt16LE(body + 14),
      };
    } else if (id === 'data') {
      data = buf.subarray(body, Math.min(body + size, buf.length));
    }
    offset = body + size + (size % 2);
  }
  if (!fmt || !data) throw new Error(`${path.basename(file)}: нет fmt или data`);
  if (fmt.format !== 1 || fmt.bits !== 16) {
    throw new Error(`${path.basename(file)}: ожидался PCM 16 бит, получено format=${fmt.format} bits=${fmt.bits}`);
  }
  const samples = new Int16Array(data.buffer, data.byteOffset, Math.floor(data.length / 2));
  return { ...fmt, samples, seconds: samples.length / fmt.sampleRate };
}

/** Огибающая: RMS по окнам WINDOW_MS. */
function envelope(wav) {
  const perWindow = Math.max(1, Math.round((wav.sampleRate * WINDOW_MS) / 1000));
  const count = Math.floor(wav.samples.length / perWindow);
  const out = new Float64Array(count);
  for (let w = 0; w < count; w += 1) {
    let sum = 0;
    const start = w * perWindow;
    for (let i = 0; i < perWindow; i += 1) {
      const v = wav.samples[start + i] / 32768;
      sum += v * v;
    }
    out[w] = Math.sqrt(sum / perWindow);
  }
  return out;
}

/** Средний уровень сигнала до нормализации. Нужен, чтобы отличить тишину от звука. */
function meanLevel(arr) {
  if (!arr.length) return 0;
  let sum = 0;
  for (const v of arr) sum += v;
  return sum / arr.length;
}

/** Доля окон, где сигнал заметно выше шума. */
function activeRatio(arr, threshold) {
  if (!arr.length) return 0;
  let active = 0;
  for (const v of arr) if (v > threshold) active += 1;
  return active / arr.length;
}

function normalize(arr) {
  let mean = 0;
  for (const v of arr) mean += v;
  mean /= arr.length || 1;
  let variance = 0;
  for (const v of arr) variance += (v - mean) ** 2;
  const sd = Math.sqrt(variance / (arr.length || 1)) || 1;
  return arr.map((v) => (v - mean) / sd);
}

/**
 * Ищет сдвиг a относительно b.
 *
 * Соглашение: если a отстаёт от b на N окон, то a[i] соответствует b[i - N],
 * и максимум корреляции достигается при lag = -N. То есть отрицательный lag
 * означает, что a отстаёт от b.
 *
 * Периодический сигнал даёт несколько почти равных пиков, кратных периоду.
 * Поэтому среди пиков, близких к максимуму, выбираем наименьший по модулю:
 * настоящий сдвиг всегда меньше периода повторения.
 */
function bestLag(a, b, maxLagWindows) {
  const n = Math.min(a.length, b.length);
  const scores = [];
  let bestScore = -Infinity;
  for (let lag = -maxLagWindows; lag <= maxLagWindows; lag += 1) {
    let sum = 0;
    let count = 0;
    for (let i = 0; i < n; i += 1) {
      const j = i + lag;
      if (j < 0 || j >= n) continue;
      sum += a[i] * b[j];
      count += 1;
    }
    if (count < n * 0.5) continue;
    const score = sum / count;
    scores.push({ lag, score });
    if (score > bestScore) bestScore = score;
  }
  if (!scores.length) return { lag: 0, score: -Infinity };

  // Порог 0.9 от максимума: пики-двойники отличаются от настоящего на шум.
  const threshold = bestScore > 0 ? bestScore * 0.9 : bestScore * 1.1;
  const candidates = scores.filter((s) => s.score >= threshold);
  candidates.sort((x, y) => Math.abs(x.lag) - Math.abs(y.lag) || y.score - x.score);
  return candidates[0];
}

function findPairs() {
  if (!fs.existsSync(dir)) return [];
  const files = fs.readdirSync(dir).filter((f) => f.endsWith('.wav'));
  const stamps = new Map();
  for (const file of files) {
    const match = file.match(/^(.*)-(mic|system)\.wav$/);
    if (!match) continue;
    const [, stamp, channel] = match;
    if (!stamps.has(stamp)) stamps.set(stamp, {});
    stamps.get(stamp)[channel] = path.join(dir, file);
  }
  return [...stamps.entries()]
    .filter(([, pair]) => pair.mic && pair.system)
    .map(([stamp, pair]) => ({ stamp, ...pair }));
}

const pairs = findPairs();
if (!pairs.length) {
  console.error(`Нет пар mic/system в ${dir}`);
  console.error('Сначала запустите: npm.cmd run spike');
  process.exit(1);
}

let failed = false;

for (const pair of pairs) {
  console.log(`\n=== ${pair.stamp} ===`);
  let mic;
  let system;
  try {
    mic = readWav(pair.mic);
    system = readWav(pair.system);
  } catch (error) {
    console.error(`  ошибка чтения: ${error.message}`);
    failed = true;
    continue;
  }

  console.log(`  mic:    ${mic.seconds.toFixed(2)} с, ${mic.sampleRate} Гц, ${mic.channels} кан.`);
  console.log(`  system: ${system.seconds.toFixed(2)} с, ${system.sampleRate} Гц, ${system.channels} кан.`);

  const lengthDiff = Math.abs(mic.seconds - system.seconds);
  console.log(`  разница длительности: ${(lengthDiff * 1000).toFixed(0)} мс`);

  const envMicRaw = envelope(mic);
  const envSystemRaw = envelope(system);
  const envMic = normalize(envMicRaw);
  const envSystem = normalize(envSystemRaw);

  const micLevel = meanLevel(envMicRaw);
  const systemLevel = meanLevel(envSystemRaw);
  const micActive = activeRatio(envMicRaw, 0.01);
  const systemActive = activeRatio(envSystemRaw, 0.01);

  console.log(`  уровень mic: ${micLevel.toFixed(4)} (активно ${(micActive * 100).toFixed(0)}% времени)`);
  console.log(`  уровень system: ${systemLevel.toFixed(4)} (активно ${(systemActive * 100).toFixed(0)}% времени)`);

  const micSilent = micLevel < 0.002 || micActive < 0.02;
  const systemSilent = systemLevel < 0.002 || systemActive < 0.02;

  if (micSilent) console.log('  ВНИМАНИЕ: микрофон почти тишина — рассинхрон измерить нельзя');
  if (systemSilent) console.log('  ВНИМАНИЕ: системный канал почти тишина — рассинхрон измерить нельзя');

  if (micSilent || systemSilent) {
    console.log('  ВЫВОД: нет сигнала в одном из каналов. Запустите тест со звуком.');
    failed = true;
    continue;
  }

  const maxLagWindows = Math.round(MAX_LAG_MS / WINDOW_MS);
  const { lag, score } = bestLag(envMic, envSystem, maxLagWindows);
  const lagMs = lag * WINDOW_MS;
  const absMs = Math.abs(lagMs);
  const direction = lagMs === 0 ? 'синхронно' : lagMs < 0 ? 'mic отстаёт' : 'mic опережает';

  console.log(`  сдвиг: ${lagMs} мс (${direction}), корреляция ${score.toFixed(3)}`);

  // Оконный анализ: считаем сдвиг в нескольких кусках записи.
  // Постоянный сдвиг — задержка старта. Растущий — дрейф часов устройства.
  const windowCount = 5;
  const windowLen = Math.floor(Math.min(envMic.length, envSystem.length) / windowCount);
  // Внутри окна ищем только локальный сдвиг: большой диапазон тут не нужен.
  const localMaxLag = Math.min(maxLagWindows, Math.round(300 / WINDOW_MS));
  if (windowLen > localMaxLag * 2) {
    const lags = [];
    for (let w = 0; w < windowCount; w += 1) {
      const from = w * windowLen;
      const to = from + windowLen;
      const sliceMic = envMic.slice(from, to);
      const sliceSystem = envSystem.slice(from, to);
      const local = bestLag(sliceMic, sliceSystem, localMaxLag);
      if (local.score > 0.15) lags.push({ at: (from * WINDOW_MS) / 1000, lagMs: local.lag * WINDOW_MS, score: local.score });
    }
    if (lags.length >= 2) {
      console.log('  по окнам:');
      for (const item of lags) {
        console.log(`    ${item.at.toFixed(1)} с: ${item.lagMs} мс (корреляция ${item.score.toFixed(2)})`);
      }
      const first = lags[0].lagMs;
      const last = lags[lags.length - 1].lagMs;
      const drift = last - first;
      const spanSeconds = lags[lags.length - 1].at - lags[0].at;
      console.log(`  изменение сдвига: ${drift} мс за ${spanSeconds.toFixed(1)} с`);
      if (Math.abs(drift) > 50) {
        console.log('  ВЫВОД: сдвиг меняется — это дрейф часов, а не задержка старта.');
      } else {
        console.log('  ВЫВОД: сдвиг постоянный — это задержка старта, её можно компенсировать.');
      }
    }
  }

  if (score < 0.15) {
    console.log('  ВЫВОД: сигналы не коррелируют. Либо каналы пишут разный звук, либо эхо мешает.');
    failed = true;
  } else if (absMs <= 100) {
    console.log('  ВЫВОД: рассинхрон в норме (не больше 100 мс).');
  } else {
    console.log(`  ВЫВОД: рассинхрон ${absMs} мс — больше цели 100 мс.`);
    failed = true;
  }
}

process.exit(failed ? 1 : 0);
