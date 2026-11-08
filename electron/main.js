const { app, BrowserWindow, ipcMain, desktopCapturer, session } = require('electron');
const path = require('node:path');
const fs = require('node:fs');
const { Sidecar } = require('./sidecar');

/**
 * MAS — оболочка.
 *
 * Этап 2: запись идёт в Python-sidecar, расшифровка локальная или облачная.
 * Модель выбирается в выпадающем списке: локальные и облачные в одном списке.
 *
 * Правило деградации: если sidecar не поднялся, запись всё равно работает —
 * кадры пишутся в WAV на диск.
 */

const CHANNELS = 1;
const BITS = 16;

let win = null;
let sidecar = null;
let currentRecordingId = null;
let sampleRate = 48000;
const autoTest = process.argv.includes('--auto-test');
// Модель для автотеста: --model=tiny. Без флага берётся модель по умолчанию.
const autoTestModel = (process.argv.find((arg) => arg.startsWith('--model=')) || '').split('=')[1] || null;

const OUT_DIR = path.join(app.getAppPath(), 'recordings');

function wavHeader(dataBytes, rate, channels, bits) {
  const byteRate = (rate * channels * bits) / 8;
  const blockAlign = (channels * bits) / 8;
  const buf = Buffer.alloc(44);
  buf.write('RIFF', 0);
  buf.writeUInt32LE(36 + dataBytes, 4);
  buf.write('WAVE', 8);
  buf.write('fmt ', 12);
  buf.writeUInt32LE(16, 16);
  buf.writeUInt16LE(1, 20);
  buf.writeUInt16LE(channels, 22);
  buf.writeUInt32LE(rate, 24);
  buf.writeUInt32LE(byteRate, 28);
  buf.writeUInt16LE(blockAlign, 32);
  buf.writeUInt16LE(bits, 34);
  buf.write('data', 36);
  buf.writeUInt32LE(dataBytes, 40);
  return buf;
}

function createWindow() {
  win = new BrowserWindow({
    width: 1000,
    height: 760,
    title: 'MAS',
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      autoplayPolicy: 'no-user-gesture-required',
    },
  });
  win.loadFile(path.join(__dirname, '..', 'renderer', 'index.html'));
  win.webContents.on('did-finish-load', () => {
    if (autoTest) win.webContents.send('app:auto-test', { model: autoTestModel });
  });
}

app.whenReady().then(async () => {
  fs.mkdirSync(OUT_DIR, { recursive: true });

  session.defaultSession.setDisplayMediaRequestHandler(
    (_request, callback) => {
      desktopCapturer
        .getSources({ types: ['screen'] })
        .then((sources) => {
          if (!sources.length) return callback({});
          callback({ video: sources[0], audio: 'loopback' });
        })
        .catch(() => callback({}));
    },
    { useSystemPicker: false },
  );

  createWindow();

  // Sidecar стартует в фоне: окно не должно ждать Python.
  sidecar = new Sidecar({ root: app.getAppPath() });
  sidecar.start().then((info) => {
    if (win && !win.isDestroyed()) {
      win.webContents.send('sidecar:status', info);
    }
  });

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on('window-all-closed', () => {
  if (sidecar) sidecar.stop();
  app.quit();
});

app.on('before-quit', () => {
  if (sidecar) sidecar.stop();
});

// --- Sidecar ---

ipcMain.handle('sidecar:status', async () => {
  if (!sidecar) return { ready: false, error: 'Sidecar не инициализирован' };
  return sidecar.info();
});

ipcMain.handle('sidecar:restart', async () => {
  if (sidecar) sidecar.stop();
  sidecar = new Sidecar({ root: app.getAppPath() });
  return sidecar.start();
});

ipcMain.handle('models:list', async () => {
  try {
    return await sidecar.request('/models');
  } catch (error) {
    return { error: error.message, models: [], default: null };
  }
});

ipcMain.handle('recordings:list', async () => {
  try {
    return await sidecar.request('/recordings');
  } catch (error) {
    return { error: error.message, recordings: [] };
  }
});

ipcMain.handle('recordings:get', async (_event, id) => {
  try {
    return await sidecar.request(`/recordings/${id}`);
  } catch (error) {
    return { error: error.message };
  }
});

ipcMain.handle('recordings:delete', async (_event, id) => {
  try {
    return await sidecar.request(`/recordings/${id}`, { method: 'DELETE' });
  } catch (error) {
    return { error: error.message };
  }
});

ipcMain.handle('search', async (_event, query) => {
  try {
    return await sidecar.request(`/search?q=${encodeURIComponent(query)}`);
  } catch (error) {
    return { error: error.message, results: [] };
  }
});

// --- Запись ---

const writers = new Map();

ipcMain.handle('capture:start', async (_event, config) => {
  sampleRate = config?.sampleRate || 48000;
  const modelId = config?.modelId || 'small';
  const title = config?.title || '';

  const stamp = new Date().toISOString().replace(/[:.]/g, '-');
  const files = {};
  for (const channel of ['mic', 'system']) {
    const file = path.join(OUT_DIR, `${stamp}-${channel}.wav`);
    const fd = fs.openSync(file, 'w');
    fs.writeSync(fd, wavHeader(0, sampleRate, CHANNELS, BITS));
    writers.set(channel, { fd, file, bytes: 0, chunks: 0, firstT: null, lastT: null });
    files[channel] = file;
  }

  // Пытаемся создать запись в sidecar. Если он недоступен, пишем только WAV.
  currentRecordingId = null;
  let sidecarError = null;
  try {
    // Окно открывается быстрее, чем поднимается Python. Ждём готовности,
    // иначе запись не попадёт в базу и расшифровки не будет.
    await sidecar.waitReady(20000);
    const created = await sidecar.request('/recordings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title, model_id: modelId }),
    });
    currentRecordingId = created.id;
  } catch (error) {
    sidecarError = error.message;
  }

  return {
    files,
    sampleRate,
    channels: CHANNELS,
    bits: BITS,
    recordingId: currentRecordingId,
    sidecarError,
  };
});

ipcMain.on('capture:chunk', (_event, channel, buffer, t) => {
  const w = writers.get(channel);
  if (!w) return;
  const chunk = Buffer.from(buffer);
  fs.writeSync(w.fd, chunk);
  w.bytes += chunk.length;
  w.chunks += 1;
  if (w.firstT === null) w.firstT = t;
  w.lastT = t;

  // Параллельно отправляем кадр в sidecar. Ошибку сети не пробрасываем:
  // WAV уже записан, потеря кадра в sidecar не теряет аудио.
  if (currentRecordingId && sidecar && sidecar.ready) {
    fetch(`${sidecar.baseUrl}/recordings/${currentRecordingId}/chunk?channel=${channel}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream' },
      body: chunk,
    }).catch(() => {});
  }
});

ipcMain.handle('capture:stop', async () => {
  const result = {};
  const bytesPerSecond = (sampleRate * CHANNELS * BITS) / 8;
  for (const [channel, w] of writers) {
    const header = wavHeader(w.bytes, sampleRate, CHANNELS, BITS);
    fs.writeSync(w.fd, header, 0, header.length, 0);
    fs.closeSync(w.fd);
    result[channel] = {
      file: w.file,
      bytes: w.bytes,
      chunks: w.chunks,
      seconds: w.bytes / bytesPerSecond,
      wallSeconds: w.firstT === null ? 0 : (w.lastT - w.firstT) / 1000,
    };
  }
  writers.clear();

  let transcription = null;
  let transcriptionError = null;
  if (currentRecordingId) {
    try {
      transcription = await sidecar.request(`/recordings/${currentRecordingId}/stop`, {
        method: 'POST',
        timeout: 600000,
      });
    } catch (error) {
      transcriptionError = error.message;
    }
  }

  const recordingId = currentRecordingId;
  currentRecordingId = null;

  return { channels: result, recordingId, transcription, transcriptionError };
});

ipcMain.handle('app:quit', () => {
  app.quit();
});
