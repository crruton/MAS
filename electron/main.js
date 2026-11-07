const { app, BrowserWindow, ipcMain, desktopCapturer, session } = require('electron');
const path = require('node:path');
const fs = require('node:fs');

/**
 * Этап 1: спайк захвата звука.
 *
 * Задача — проверить, что Electron на этой машине отдаёт два независимых
 * потока: микрофон и системный звук (WASAPI loopback). Пишем оба в WAV,
 * чтобы потом измерить рассинхрон скриптом scripts/analyze-sync.mjs.
 *
 * Ничего не отправляем в сеть. Файлы кладём в recordings/.
 */

const OUT_DIR = path.join(app.getAppPath(), 'recordings');
const CHANNELS = 1;
const BITS = 16;

let win = null;
const autoTest = process.argv.includes('--auto-test');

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

function createWindow() {
  win = new BrowserWindow({
    width: 900,
    height: 680,
    title: 'MAS — спайк захвата звука',
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      autoplayPolicy: 'no-user-gesture-required',
    },
  });
  win.loadFile(path.join(__dirname, '..', 'renderer', 'index.html'));
  win.webContents.on('did-finish-load', () => {
    if (autoTest) win.webContents.send('app:auto-test');
  });
}

app.whenReady().then(() => {
  fs.mkdirSync(OUT_DIR, { recursive: true });

  // Разрешаем захват экрана и системного звука без диалога выбора.
  // audio: 'loopback' — это WASAPI loopback на Windows.
  session.defaultSession.setDisplayMediaRequestHandler(
    (request, callback) => {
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

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on('window-all-closed', () => {
  app.quit();
});

// --- Приём кадров из renderer ---

const writers = new Map();
let sampleRate = 48000;

ipcMain.handle('capture:start', async (_event, config) => {
  sampleRate = config?.sampleRate || 48000;
  const stamp = new Date().toISOString().replace(/[:.]/g, '-');
  const files = {};
  for (const channel of ['mic', 'system']) {
    const file = path.join(OUT_DIR, `${stamp}-${channel}.wav`);
    const fd = fs.openSync(file, 'w');
    // Заголовок пишем сразу, размеры поправим при закрытии.
    fs.writeSync(fd, wavHeader(0, sampleRate, CHANNELS, BITS));
    writers.set(channel, { fd, file, bytes: 0, chunks: 0, firstT: null, lastT: null });
    files[channel] = file;
  }
  return { files, sampleRate, channels: CHANNELS, bits: BITS };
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
});

ipcMain.handle('capture:stop', async () => {
  const result = {};
  const bytesPerSecond = (sampleRate * CHANNELS * BITS) / 8;
  for (const [channel, w] of writers) {
    // Переписываем заголовок с настоящим размером данных.
    const header = wavHeader(w.bytes, sampleRate, CHANNELS, BITS);
    fs.writeSync(w.fd, header, 0, header.length, 0);
    fs.closeSync(w.fd);
    result[channel] = {
      file: w.file,
      bytes: w.bytes,
      chunks: w.chunks,
      seconds: w.bytes / bytesPerSecond,
      // Разница между временем по часам renderer и временем по числу сэмплов.
      // Большое расхождение означает дрейф часов устройства.
      wallSeconds: w.firstT === null ? 0 : (w.lastT - w.firstT) / 1000,
    };
  }
  writers.clear();
  return result;
});

ipcMain.handle('app:quit', () => {
  app.quit();
});
