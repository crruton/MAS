const {
  app,
  BrowserWindow,
  ipcMain,
  desktopCapturer,
  session,
  Tray,
  Menu,
  nativeImage,
  nativeTheme,
  globalShortcut,
  dialog,
  powerSaveBlocker,
  shell,
  clipboard,
} = require('electron');
const path = require('node:path');
const fs = require('node:fs');
const { Sidecar } = require('./sidecar');

/**
 * MAS — оболочка.
 *
 * Возможности: запись двух каналов, расшифровка, заметки, список встреч,
 * экспорт в Markdown, трей с индикатором записи и глобальный хоткей.
 *
 * Правило деградации: если sidecar не поднялся, запись всё равно работает —
 * кадры пишутся в WAV на диск.
 */

const CHANNELS = 1;
const BITS = 16;
const HOTKEY = 'CommandOrControl+Alt+R';

const isDev = !app.isPackaged;
const USER_DATA = app.getPath('userData');
const SETTINGS_FILE = path.join(USER_DATA, 'settings.json');
const DATA_DIR = isDev ? path.join(app.getAppPath(), 'data') : path.join(USER_DATA, 'data');
const OUT_DIR = isDev ? path.join(app.getAppPath(), 'recordings') : path.join(USER_DATA, 'recordings');
let EXPORT_DIR = null;
const LOG_FILE = path.join(USER_DATA, 'mas.log');

const DEFAULT_SETTINGS = {
  llmBaseUrl: '',
  llmModel: '',
  llmApiKey: '',
  asrBaseUrl: '',
  asrApiKey: '',
  // Запускать MAS при входе в Windows: 40 с старта уходят в фон.
  autoStart: true,
  // Держать модель в памяти: первая фраза не ждёт загрузку.
  keepModel: true,
  // Живой текст во время записи (UX-19). Нагружает процессор: выключен.
  liveText: false,
  // Публичный адрес MAS для телефона (Funnel или Caddy), для QR-кода.
  phoneUrl: '',
};

let win = null;
let tray = null;
let sidecar = null;
let currentRecordingId = null;
let sampleRate = 48000;
let isRecording = false;
let isQuitting = false;
let powerBlockerId = null;
let settings = { ...DEFAULT_SETTINGS };

const autoTest = process.argv.includes('--auto-test');
// Модель для автотеста: --model=tiny. Без флага берётся модель по умолчанию.
const autoTestModel = (process.argv.find((arg) => arg.startsWith('--model=')) || '').split('=')[1] || null;
// Автозапуск передаёт --hidden: окно живёт в трее и не мешает входу.
const startHidden = process.argv.includes('--hidden');
// Первое окно при автозапуске остаётся скрытым. Флаг снимается, когда
// пользователь сам открывает окно.
let pendingHiddenShow = startHidden;

function logToFile(message) {
  try {
    fs.appendFileSync(LOG_FILE, `${new Date().toISOString()} ${message}\n`, 'utf8');
  } catch {
    // Лог не должен ломать приложение.
  }
}

process.on('uncaughtException', (error) => {
  logToFile(`uncaught: ${error && error.stack ? error.stack : error}`);
});
process.on('unhandledRejection', (reason) => {
  logToFile(`unhandled rejection: ${reason}`);
});

// --- Настройки ---

/** Приводит настройки к типам по умолчанию: строки и флаги. */
function normalizeSettings(raw) {
  const next = {};
  for (const [key, fallback] of Object.entries(DEFAULT_SETTINGS)) {
    if (typeof fallback === 'boolean') {
      // Старый settings.json не знал про флаги: тогда действует значение
      // по умолчанию. Строку «false» за флаг не принимаем.
      next[key] = typeof raw[key] === 'boolean' ? raw[key] : fallback;
    } else {
      next[key] = typeof raw[key] === 'string' ? raw[key].trim() : fallback;
    }
  }
  return next;
}

function readSettings() {
  try {
    let raw = fs.readFileSync(SETTINGS_FILE, 'utf8');
    // Блокнот и PowerShell могут записать BOM. JSON.parse на нём падает.
    if (raw.charCodeAt(0) === 0xfeff) raw = raw.slice(1);
    const parsed = JSON.parse(raw);
    settings = normalizeSettings({ ...DEFAULT_SETTINGS, ...parsed });
  } catch {
    settings = { ...DEFAULT_SETTINGS };
  }
  return settings;
}

function writeSettings(patch) {
  settings = normalizeSettings({ ...settings, ...patch });
  fs.mkdirSync(path.dirname(SETTINGS_FILE), { recursive: true });
  const tmp = `${SETTINGS_FILE}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(settings, null, 2), 'utf8');
  fs.renameSync(tmp, SETTINGS_FILE);
  return settings;
}

/** Прописывает или убирает MAS из автозапуска Windows. */
function applyAutoStart() {
  if (process.platform !== 'win32' || !app.isPackaged) return;
  try {
    app.setLoginItemSettings({
      openAtLogin: Boolean(settings.autoStart),
      // Имя значения в реестре. Без него Electron пишет electron.app.MAS.
      name: 'MAS',
      path: process.execPath,
      args: ['--hidden'],
    });
    // Ранняя сборка писала значение electron.app.MAS. Убираем дубль.
    app.setLoginItemSettings({ openAtLogin: false, name: 'electron.app.MAS' });
  } catch (error) {
    logToFile(`Автозапуск не изменён: ${error.message}`);
  }
}

/** Переменные окружения для sidecar: только заполненные значения. */
function sidecarEnv() {
  const env = {};
  if (settings.llmBaseUrl) env.MAS_LLM_BASE_URL = settings.llmBaseUrl;
  if (settings.llmModel) env.MAS_LLM_MODEL = settings.llmModel;
  if (settings.llmApiKey) env.MAS_LLM_API_KEY = settings.llmApiKey;
  if (settings.asrBaseUrl) env.MAS_ASR_BASE_URL = settings.asrBaseUrl;
  if (settings.asrApiKey) env.MAS_ASR_API_KEY = settings.asrApiKey;
  if (EXPORT_DIR) env.MAS_EXPORT_DIR = EXPORT_DIR;
  if (settings.keepModel) {
    // Модель не выгружается по простою и прогревается сразу после старта.
    env.MAS_ASR_KEEPALIVE_S = 'never';
    env.MAS_ASR_PRELOAD = '1';
  }
  return env;
}

function createSidecar() {
  const exeName = process.platform === 'win32' ? 'mas-sidecar.exe' : 'mas-sidecar';
  const exePath = app.isPackaged ? path.join(process.resourcesPath, 'sidecar', exeName) : null;
  return new Sidecar({
    root: app.getAppPath(),
    exePath,
    dataDir: DATA_DIR,
    env: sidecarEnv(),
  });
}

// --- Трей ---

function makeCircleIcon(color) {
  const size = 16;
  const buffer = Buffer.alloc(size * size * 4);
  const [r, g, b] = color;
  const cx = size / 2 - 0.5;
  const cy = size / 2 - 0.5;
  const radius = 6;
  for (let y = 0; y < size; y += 1) {
    for (let x = 0; x < size; x += 1) {
      const distance = Math.hypot(x - cx, y - cy);
      const index = (y * size + x) * 4;
      // BGRA. Края сглаживаем по расстоянию.
      const alpha = Math.max(0, Math.min(1, radius + 0.5 - distance));
      buffer[index] = Math.round(b * alpha);
      buffer[index + 1] = Math.round(g * alpha);
      buffer[index + 2] = Math.round(r * alpha);
      buffer[index + 3] = Math.round(255 * alpha);
    }
  }
  return nativeImage.createFromBitmap(buffer, { width: size, height: size });
}

const ICONS = {
  idle: makeCircleIcon([47, 210, 122]),
  recording: makeCircleIcon([248, 113, 113]),
};

function trayMenu() {
  return Menu.buildFromTemplate([
    { label: 'Открыть MAS', click: showWindow },
    {
      label: isRecording ? 'Остановить запись' : 'Начать запись',
      click: () => {
        showWindow();
        sendToggle();
      },
    },
    { type: 'separator' },
    { label: 'Папка данных', click: () => shell.openPath(DATA_DIR) },
    { label: 'Журнал', click: () => shell.openPath(LOG_FILE) },
    { type: 'separator' },
    {
      label: 'Выход',
      click: () => {
        isQuitting = true;
        app.quit();
      },
    },
  ]);
}

function createTray() {
  tray = new Tray(ICONS.idle);
  tray.setToolTip('MAS — не записывает');
  tray.setContextMenu(trayMenu());
  tray.on('click', showWindow);
}

function setRecordingState(value) {
  const next = Boolean(value);
  if (next === isRecording) return;
  isRecording = next;

  if (tray) {
    tray.setImage(next ? ICONS.recording : ICONS.idle);
    tray.setToolTip(next ? 'MAS — идёт запись' : 'MAS — не записывает');
    tray.setContextMenu(trayMenu());
  }
  if (win && !win.isDestroyed()) {
    win.setTitle(next ? 'MAS — идёт запись' : 'MAS');
  }
  if (next && powerBlockerId === null) {
    powerBlockerId = powerSaveBlocker.start('prevent-display-sleep');
  } else if (!next && powerBlockerId !== null) {
    powerSaveBlocker.stop(powerBlockerId);
    powerBlockerId = null;
  }
}

function sendToggle() {
  if (win && !win.isDestroyed()) {
    win.webContents.send('recording:toggle');
  }
}

// --- Окно ---

function showWindow() {
  pendingHiddenShow = false;
  if (!win || win.isDestroyed()) {
    createWindow();
    return;
  }
  if (win.isMinimized()) win.restore();
  win.show();
  win.focus();
}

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
    width: 1180,
    height: 820,
    minWidth: 900,
    minHeight: 600,
    title: 'MAS',
    // Иконка окна и панели задач. Без неё Electron показывает свою иконку.
    // В собранном exe иконка вшита в ресурсы, но в dev-режиме нужен файл.
    icon: path.join(__dirname, '..', 'assets', 'icon.png'),
    backgroundColor: '#0f1117',
    show: false,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      autoplayPolicy: 'no-user-gesture-required',
    },
  });
  // Окно показывает только свой интерфейс (SEC-9). Внешние ссылки
  // открываются в браузере, переходы внутри окна запрещены.
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:\/\//i.test(url)) shell.openExternal(url);
    return { action: 'deny' };
  });
  win.webContents.on('will-navigate', (event, url) => {
    if (!url.startsWith('file://')) event.preventDefault();
  });
  win.loadFile(path.join(__dirname, '..', 'renderer', 'index.html'));

  win.once('ready-to-show', () => {
    // При автозапуске окно не показываем: пользователь откроет его из трея.
    if (!pendingHiddenShow) win.show();
    pendingHiddenShow = false;
  });
  win.on('close', (event) => {
    // Закрытие окна прячет приложение в трей. Выход — через меню трея.
    if (!isQuitting) {
      event.preventDefault();
      win.hide();
    }
  });

  win.webContents.on('did-finish-load', () => {
    if (autoTest) win.webContents.send('app:auto-test', { model: autoTestModel });
  });
}

// --- Настройка сессии ---

function configureDisplayMedia() {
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
}

// --- Старт приложения ---

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
} else {
  app.on('second-instance', () => showWindow());

  app.whenReady().then(async () => {
    nativeTheme.themeSource = 'dark';
    readSettings();
    applyAutoStart();
    fs.mkdirSync(OUT_DIR, { recursive: true });
    fs.mkdirSync(DATA_DIR, { recursive: true });
    EXPORT_DIR = path.join(app.getPath('desktop'), 'MAS');
    fs.mkdirSync(EXPORT_DIR, { recursive: true });

    configureDisplayMedia();
    createTray();
    createWindow();

    const registered = globalShortcut.register(HOTKEY, () => {
      showWindow();
      sendToggle();
    });
    if (!registered) logToFile(`Не удалось зарегистрировать хоткей ${HOTKEY}`);

    sidecar = createSidecar();
    sidecar.start().then((info) => {
      if (win && !win.isDestroyed()) win.webContents.send('sidecar:status', info);
    });

    app.on('activate', () => showWindow());
  });

  app.on('before-quit', () => {
    isQuitting = true;
    if (sidecar) sidecar.stop();
    if (powerBlockerId !== null) powerSaveBlocker.stop(powerBlockerId);
  });

  app.on('will-quit', () => {
    globalShortcut.unregisterAll();
    if (tray) tray.destroy();
  });

  // Приложение живёт в трее после закрытия окна.
  app.on('window-all-closed', () => {});
}

// --- IPC: sidecar и данные ---

function requireSidecar() {
  if (!sidecar) throw new Error('Sidecar не инициализирован');
  return sidecar;
}

ipcMain.handle('sidecar:status', async () => {
  if (!sidecar) return { ready: false, error: 'Sidecar не инициализирован' };
  return sidecar.info();
});

ipcMain.handle('sidecar:restart', async () => {
  if (sidecar) sidecar.stop();
  sidecar = createSidecar();
  const info = await sidecar.start();
  if (win && !win.isDestroyed()) win.webContents.send('sidecar:status', info);
  return info;
});

ipcMain.handle('models:list', async () => {
  try {
    return await requireSidecar().request('/models');
  } catch (error) {
    return { error: error.message, models: [], default: null };
  }
});

ipcMain.handle('recordings:list', async () => {
  try {
    return await requireSidecar().request('/recordings');
  } catch (error) {
    return { error: error.message, recordings: [] };
  }
});

ipcMain.handle('recordings:get', async (_event, id) => {
  try {
    return await requireSidecar().request(`/recordings/${id}`);
  } catch (error) {
    return { error: error.message };
  }
});

ipcMain.handle('recordings:delete', async (_event, id) => {
  try {
    return await requireSidecar().request(`/recordings/${id}`, { method: 'DELETE' });
  } catch (error) {
    return { error: error.message };
  }
});

ipcMain.handle('recordings:restore', async (_event, id) => {
  try {
    return await requireSidecar().request(`/recordings/${id}/restore`, { method: 'POST' });
  } catch (error) {
    return { error: error.message };
  }
});

ipcMain.handle('recordings:deletePermanent', async (_event, id) => {
  try {
    return await requireSidecar().request(`/recordings/${id}?permanent=true`, { method: 'DELETE' });
  } catch (error) {
    return { error: error.message };
  }
});

ipcMain.handle('trash:list', async () => {
  try {
    return await requireSidecar().request('/trash');
  } catch (error) {
    return { error: error.message, recordings: [] };
  }
});

ipcMain.handle('recordings:live', async (_event, id) => {
  try {
    return await requireSidecar().request(`/recordings/${id}/live`, { timeout: 5000 });
  } catch (error) {
    return { error: error.message, segments: [] };
  }
});

ipcMain.handle('recordings:rename', async (_event, id, title) => {
  try {
    return await requireSidecar().request(`/recordings/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title }),
    });
  } catch (error) {
    return { error: error.message };
  }
});

ipcMain.handle('notes:generate', async (_event, id, template) => {
  try {
    const query = ['meeting', 'call', 'interview'].includes(template) ? `?template=${template}` : '';
    return await requireSidecar().request(`/recordings/${id}/note${query}`, {
      method: 'POST',
      timeout: 180000,
    });
  } catch (error) {
    return { error: error.message };
  }
});

ipcMain.handle('recordings:retranscribe', async (_event, id, modelId) => {
  try {
    return await requireSidecar().request(`/recordings/${id}/retranscribe`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model_id: modelId || null }),
      timeout: 1800000,
    });
  } catch (error) {
    return { error: error.message };
  }
});

function safeFilename(title, id) {
  const base = String(title || '')
    .replace(/[<>:"/\\|?*\u0000-\u001f]/g, '-')
    .replace(/\s+/g, ' ')
    .replace(/\s*-\s*/g, '-')
    .replace(/-{2,}/g, '-')
    .replace(/^[ .-]+|[ .-]+$/g, '')
    .slice(0, 80);
  return `${base || `встреча-${String(id).slice(0, 8)}`}.md`;
}

ipcMain.handle('recordings:export', async (_event, id) => {
  try {
    const detail = await requireSidecar().request(`/recordings/${id}`);
    const markdown = await requireSidecar().requestText(`/recordings/${id}/export.md`);
    const result = await dialog.showSaveDialog(win, {
      title: 'Экспорт встречи',
      defaultPath: path.join(app.getPath('downloads'), safeFilename(detail.title, id)),
      filters: [{ name: 'Markdown', extensions: ['md'] }],
    });
    if (result.canceled || !result.filePath) return { canceled: true };
    fs.writeFileSync(result.filePath, markdown, 'utf8');
    return { path: result.filePath };
  } catch (error) {
    return { error: error.message };
  }
});

ipcMain.handle('search', async (_event, query) => {
  try {
    return await requireSidecar().request(`/search?q=${encodeURIComponent(query)}`);
  } catch (error) {
    return { error: error.message, results: [] };
  }
});

ipcMain.handle('config:get', async () => {
  let runtime = null;
  try {
    runtime = await requireSidecar().request('/config');
  } catch {
    runtime = null;
  }
  return {
    settings: { ...settings, llmApiKey: settings.llmApiKey ? '***' : '', asrApiKey: settings.asrApiKey ? '***' : '' },
    hasKeys: {
      llm: Boolean(settings.llmApiKey || process.env.MAS_LLM_API_KEY || process.env.OPENAI_API_KEY),
      asr: Boolean(settings.asrApiKey || process.env.MAS_ASR_API_KEY),
    },
    sidecar: sidecar ? sidecar.info() : null,
    runtime,
    dataDir: DATA_DIR,
    exportDir: EXPORT_DIR,
  };
});

ipcMain.handle('config:set', async (_event, patch) => {
  const allowed = {};
  for (const [key, fallback] of Object.entries(DEFAULT_SETTINGS)) {
    const value = patch?.[key];
    if (typeof fallback === 'boolean') {
      // Флаг принимаем только настоящим boolean, не строкой.
      if (typeof value === 'boolean') allowed[key] = value;
    } else if (typeof value === 'string') {
      allowed[key] = value;
    }
  }
  // Маска означает «не менять ключ».
  if (allowed.llmApiKey === '***') delete allowed.llmApiKey;
  if (allowed.asrApiKey === '***') delete allowed.asrApiKey;
  writeSettings(allowed);
  applyAutoStart();
  return { ok: true };
});

ipcMain.handle('app:openDataDir', async () => {
  fs.mkdirSync(DATA_DIR, { recursive: true });
  return shell.openPath(DATA_DIR);
});

ipcMain.handle('app:openExportDir', async () => {
  if (!EXPORT_DIR) return { error: 'Папка экспорта ещё не готова.' };
  fs.mkdirSync(EXPORT_DIR, { recursive: true });
  return shell.openPath(EXPORT_DIR);
});

// --- IPC: интеграции (ADR 0017) ---
// Токен не уходит в окно: копирование идёт в главном процессе.
ipcMain.handle('app:apiInfo', async () => ({
  url: sidecar && sidecar.ready ? sidecar.baseUrl : null,
  tokenPath: path.join(sidecar ? sidecar.dataPath : DATA_DIR, 'api-token'),
  audiosocket: sidecar && sidecar.audiosocket ? `tcp://${sidecar.audiosocket}` : null,
}));
ipcMain.handle('app:copyToken', async () => {
  const token = sidecar ? sidecar.readToken() : null;
  if (!token) return false;
  clipboard.writeText(token);
  return true;
});
ipcMain.handle('app:copyText', async (_event, text) => {
  if (typeof text !== 'string' || text.length > 2000) return false;
  clipboard.writeText(text);
  return true;
});
ipcMain.handle('app:openLog', async () => shell.openPath(LOG_FILE));

/**
 * Вход с телефона по QR-коду (SEC-10, ADR 0020). MAS выпускает отдельный
 * ключ «Телефон»: только записи с источником mobile, срок 365 дней. Главный
 * токен в QR не попадает. Значение ключа живёт только в картинке.
 */
ipcMain.handle('phone:pair', async (_event, publicUrl) => {
  const base = String(publicUrl || settings.phoneUrl || '').trim().replace(/\/+$/, '');
  if (!/^https:\/\//i.test(base)) {
    return { error: 'Нужен публичный адрес HTTPS: телефон не откроет 127.0.0.1. Настройте Tailscale Funnel или Caddy.' };
  }
  try {
    const stamp = new Date().toLocaleDateString('ru-RU');
    const created = await requireSidecar().request('/api/v2/keys', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name: `Телефон ${stamp}`,
        scopes: ['transcribe', 'recordings:read', 'recordings:write'],
        sources: ['mobile'],
        expires_in_days: 365,
      }),
    });
    if (base !== settings.phoneUrl) writeSettings({ phoneUrl: base });
    const QRCode = require('qrcode');
    const link = `${base}/app/#token=${encodeURIComponent(created.key)}`;
    const image = await QRCode.toDataURL(link, { margin: 2, width: 280, errorCorrectionLevel: 'M' });
    return { image, url: `${base}/app/`, keyId: created.id, expiresAt: created.expires_at };
  } catch (error) {
    return { error: error.message };
  }
});

/** Справка внутри приложения (DOC-5): страницы docs/user-guide. */
const HELP_DIR = path.join(__dirname, '..', 'docs', 'user-guide');
ipcMain.handle('help:list', async () => {
  try {
    return fs
      .readdirSync(HELP_DIR)
      .filter((name) => name.endsWith('.md'))
      .sort()
      .map((name) => {
        const text = fs.readFileSync(path.join(HELP_DIR, name), 'utf8');
        const title = (text.match(/^#\s+(.+)$/m) || [null, name])[1];
        return { name, title };
      });
  } catch (error) {
    return [];
  }
});
ipcMain.handle('help:read', async (_event, name) => {
  if (typeof name !== 'string' || !/^[\w.-]+\.md$/.test(name)) return { error: 'Нет такой страницы' };
  try {
    return { name, text: fs.readFileSync(path.join(HELP_DIR, name), 'utf8') };
  } catch {
    return { error: 'Нет такой страницы' };
  }
});

ipcMain.handle('app:quit', () => {
  isQuitting = true;
  app.quit();
});

ipcMain.on('recording:state', (_event, value) => setRecordingState(value));

// --- Запись ---

const writers = new Map();
// Очередь отправки кадров на канал: Promise последнего кадра.
const chunkQueues = new Map();
let droppedChunks = 0;

ipcMain.handle('capture:start', async (_event, config) => {
  sampleRate = config?.sampleRate || 48000;
  const modelId = config?.modelId || 'gigaam-v3-e2e-ctc';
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
  droppedChunks = 0;
  chunkQueues.clear();
  let sidecarError = null;
  try {
    await requireSidecar().waitReady(20000);
    const created = await requireSidecar().request('/recordings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title, model_id: modelId, live: Boolean(settings.liveText) }),
    });
    currentRecordingId = created.id;
  } catch (error) {
    sidecarError = error.message;
  }

  setRecordingState(true);

  return {
    files,
    sampleRate,
    channels: CHANNELS,
    bits: BITS,
    recordingId: currentRecordingId,
    sidecarError,
    live: Boolean(settings.liveText) && Boolean(currentRecordingId),
  };
});

ipcMain.on('capture:chunk', (_event, channel, buffer) => {
  const w = writers.get(channel);
  if (!w) return;
  const chunk = Buffer.from(buffer);
  fs.writeSync(w.fd, chunk);
  w.bytes += chunk.length;
  w.chunks += 1;
  const now = performance.now();
  if (w.firstT === null) w.firstT = now;
  w.lastT = now;

  // Кадр уходит в sidecar через очередь канала: следующий кадр ждёт
  // предыдущий, поэтому порядок звука не нарушается (REL-1). Ошибку сети не
  // пробрасываем: WAV уже записан, потеря кадра в sidecar не теряет аудио.
  if (currentRecordingId && sidecar && sidecar.ready) {
    const recordingId = currentRecordingId;
    const target = sidecar;
    const previous = chunkQueues.get(channel) || Promise.resolve();
    const next = previous.then(async () => {
      const ok = await target.sendChunk(recordingId, channel, chunk);
      if (!ok) {
        droppedChunks += 1;
        if (droppedChunks === 1 || droppedChunks % 50 === 0) {
          logToFile(`Кадры не дошли до sidecar: ${droppedChunks}. WAV в recordings сохранён.`);
        }
      }
    });
    chunkQueues.set(channel, next);
  }
});

/** Ждёт, пока все кадры уйдут в sidecar. Нужно перед командой stop. */
async function flushChunkQueues(timeoutMs = 15000) {
  const pending = Promise.all([...chunkQueues.values()]);
  await Promise.race([pending, new Promise((resolve) => setTimeout(resolve, timeoutMs))]);
  chunkQueues.clear();
}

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
  setRecordingState(false);

  let transcription = null;
  let transcriptionError = null;
  if (currentRecordingId) {
    try {
      transcription = await requireSidecar().request(`/recordings/${currentRecordingId}/stop`, {
        method: 'POST',
        timeout: 60000,
      });
    } catch (error) {
      transcriptionError = error.message;
    }
  }

  const recordingId = currentRecordingId;
  currentRecordingId = null;

  return { channels: result, recordingId, transcription, transcriptionError };
});
