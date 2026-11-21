/**
 * Проверка интерфейса: список встреч, расшифровка, заметка, поиск, удаление.
 *
 * Запуск: node_modules\electron\dist\electron.exe scripts\test-ui-recordings.mjs
 *
 * Sidecar не нужен: мост `window.mas` подменяется заглушкой через временный
 * preload. Так проверяется логика интерфейса, а не HTTP.
 */

import { app, BrowserWindow } from 'electron';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

let ok = 0;
let fail = 0;

function check(name, condition, detail = '') {
  if (condition) {
    ok += 1;
    console.log(`  OK   ${name}${detail ? ` — ${detail}` : ''}`);
  } else {
    fail += 1;
    console.log(`  FAIL ${name}${detail ? ` — ${detail}` : ''}`);
  }
}

// Данные заглушки: две встречи, у первой есть расшифровка и заметка.
const RECORDINGS = [
  {
    id: 'rec-1',
    title: 'Планёрка',
    started_at: 1762500000,
    duration: 44.8,
    status: 'done',
    model_id: 'tiny',
    error: null,
  },
  {
    id: 'rec-2',
    title: '',
    started_at: 1762400000,
    duration: 9.8,
    status: 'pending',
    model_id: 'small',
    error: 'Запись прервана',
  },
];

const DETAIL = {
  'rec-1': {
    id: 'rec-1',
    title: 'Планёрка',
    started_at: 1762500000,
    duration: 44.8,
    status: 'done',
    model_id: 'tiny',
    error: null,
    has_audio: true,
    channels: {},
    segments: [
      { channel: 'mic', start: 0, end: 2.9, text: 'Добрый день, коллеги.' },
      { channel: 'system', start: 3, end: 6.1, text: 'Начинаем планёрку по проекту.' },
    ],
    note: '# Итоги\n\n- Бюджет согласован\n- Сроки сдвигаются',
  },
  'rec-2': {
    id: 'rec-2',
    title: '',
    started_at: 1762400000,
    duration: 9.8,
    status: 'pending',
    model_id: 'small',
    error: 'Запись прервана',
    has_audio: true,
    channels: {},
    segments: [],
    note: null,
  },
};

// Заглушка моста. Живёт в preload: loadFile создаёт новый контекст страницы.
const STUB = `
window.mas = {
  start: async () => ({ recordingId: 'x' }),
  chunk: () => {},
  stop: async () => ({ channels: {}, transcription: null }),
  liveText: async () => ({ segments: [], error: null, lagging: false }),
  setRecordingState: () => {},
  onToggle: () => {},
  sidecarStatus: async () => ({ ready: true, port: 1234 }),
  sidecarRestart: async () => ({}),
  onSidecarStatus: () => {},
  listModels: async () => ({
    models: [
      { id: 'tiny', label: 'tiny', kind: 'local', size_mb: 75, available: true, description: 'быстрая' },
    ],
    default: 'tiny',
  }),
  listRecordings: async () => ({ recordings: ${JSON.stringify(RECORDINGS)} }),
  getRecording: async (id) => (${JSON.stringify(DETAIL)}[id] || { error: 'Запись не найдена' }),
  deleteRecording: async (id) => { window.__deleted = window.__deleted || []; window.__deleted.push(id); return { deleted: id }; },
  restoreRecording: async (id) => ({ restored: id }),
  deletePermanent: async (id) => ({ deleted: id }),
  listTrash: async () => ({ recordings: [] }),
  renameRecording: async (id, title) => ({ id, title }),
  generateNote: async () => ({ note: '' }),
  retranscribe: async () => ({ ok: true }),
  exportRecording: async () => ({ path: '' }),
  search: async (q) => ({
    query: q,
    results: q === 'бюджет'
      ? [{ recording_id: 'rec-1', channel: 'system', start: 6.1, text: 'Бюджет согласован', title: 'Планёрка', started_at: 1762500000 }]
      : [],
  }),
  getConfig: async () => ({ settings: { liveText: false, modelId: 'tiny' } }),
  setConfig: async (patch) => ({ settings: patch }),
  openDataDir: async () => ({}),
  openExportDir: async () => ({}),
  apiInfo: async () => ({ url: 'http://127.0.0.1:1234', hasToken: true }),
  copyToken: async () => true,
  copyText: async () => true,
  openLog: async () => ({}),
  pairPhone: async () => ({ ok: true }),
  helpList: async () => ({ pages: [] }),
  helpRead: async () => ({ content: '' }),
  quit: async () => ({}),
  onAutoTest: () => {},
};
`;

const STUB_PRELOAD = path.join(ROOT, '.tmp-stub-preload.cjs');
fs.writeFileSync(STUB_PRELOAD, STUB);

app.whenReady().then(async () => {
  const win = new BrowserWindow({
    width: 1000,
    height: 1200,
    show: false,
    webPreferences: {
      preload: STUB_PRELOAD,
      contextIsolation: false,
      nodeIntegration: false,
    },
  });

  const errors = [];
  win.webContents.on('console-message', (event) => {
    if (event.level === 'error' || event.level === 3) errors.push(event.message);
  });

  await win.loadFile(path.join(ROOT, 'renderer', 'index.html'));
  await new Promise((resolve) => setTimeout(resolve, 1500));

  const run = (code) => win.webContents.executeJavaScript(code, true);

  console.log('\n[1] Список встреч');
  const count = await run('document.querySelectorAll("#recordings .session").length');
  check('список отрисован', count === 2, `${count} записи`);
  check(
    'название показано',
    await run('document.querySelector("#recordings .session .session-title").textContent === "Планёрка"'),
  );
  check(
    'встреча без названия подписана',
    await run('document.querySelectorAll("#recordings .session .session-title")[1].textContent === "Без названия"'),
  );
  check(
    'записи кликабельны',
    await run('document.querySelector("#recordings .session").tagName === "BUTTON"'),
  );

  console.log('\n[2] Открытие встречи');
  await run('document.querySelector("#recordings .session").click()');
  await new Promise((resolve) => setTimeout(resolve, 400));

  check('карточка встречи показана', await run('document.getElementById("detail").hidden === false'));
  check(
    'расшифровка загружена',
    await run('document.getElementById("transcript").textContent.includes("Добрый день, коллеги")'),
  );
  check(
    'второй сегмент на месте',
    await run('document.getElementById("transcript").textContent.includes("Начинаем планёрку")'),
  );
  check(
    'метки говорящих верные',
    await run('document.querySelector("#transcript .segment.mic .who").textContent === "Вы"'),
  );
  check(
    'название в поле карточки',
    await run('document.getElementById("detail-title").value === "Планёрка"'),
  );
  check(
    'встреча подсвечена как активная',
    await run('document.querySelector("#recordings .session").getAttribute("aria-current") === "true"'),
  );

  console.log('\n[3] Заметка');
  check(
    'заметка показана',
    await run('document.getElementById("note").textContent.includes("Бюджет согласован")'),
  );
  check(
    'заголовок заметки отрисован',
    await run('!!document.querySelector("#note h2")'),
  );

  console.log('\n[4] Встреча без заметки');
  await run('document.querySelectorAll("#recordings .session")[1].click()');
  await new Promise((resolve) => setTimeout(resolve, 400));
  check(
    'встреча со сбоем открывается',
    await run('document.getElementById("detail-title").value === ""'),
  );
  check(
    'пустая заметка объяснена',
    await run('document.getElementById("note").textContent.includes("Заметок нет")'),
  );
  check(
    'пустая расшифровка объяснена',
    await run('document.getElementById("transcript").textContent.includes("Речь не найдена")'),
  );
  console.log('\n[5] Поиск');
  await run(`(() => {
    const input = document.getElementById('search');
    input.value = 'бюджет';
    input.dispatchEvent(new Event('input'));
  })()`);
  await new Promise((resolve) => setTimeout(resolve, 700));
  check(
    'результат поиска найден',
    await run('document.getElementById("recordings").textContent.includes("Бюджет согласован")'),
  );
  check(
    'результат поиска кликабелен',
    await run('document.querySelector("#recordings .session").dataset.id === "rec-1"'),
  );

  await run(`(() => {
    const input = document.getElementById('search');
    input.value = 'нетакого';
    input.dispatchEvent(new Event('input'));
  })()`);
  await new Promise((resolve) => setTimeout(resolve, 700));
  check(
    'пустой результат объяснён',
    await run('document.getElementById("recordings").textContent.includes("Ничего не найдено")'),
  );

  // Возвращаем список.
  await run(`(() => {
    const input = document.getElementById('search');
    input.value = '';
    input.dispatchEvent(new Event('input'));
  })()`);
  await new Promise((resolve) => setTimeout(resolve, 700));

  console.log('\n[6] Удаление');
  await run('document.querySelector("#recordings .session").click()');
  await new Promise((resolve) => setTimeout(resolve, 400));
  await run('document.getElementById("delete").click()');
  await new Promise((resolve) => setTimeout(resolve, 300));
  check(
    'диалог удаления открыт',
    await run('document.getElementById("delete-dialog").hidden === false'),
  );
  check(
    'диалог объясняет корзину',
    await run('document.getElementById("delete-text").textContent.includes("корзину")'),
  );

  await run('document.getElementById("delete-confirm").click()');
  await new Promise((resolve) => setTimeout(resolve, 600));

  const deletedIds = await run('window.__deleted || []');
  check('удаление вызвано', deletedIds.includes('rec-1'), JSON.stringify(deletedIds));
  check(
    'карточка закрыта после удаления',
    await run('document.getElementById("detail").hidden === true'),
  );

  console.log('\n[7] Ошибки в консоли');
  check('нет ошибок JS', errors.length === 0, errors.slice(0, 3).join(' | '));

  console.log(`\nИтог: ${ok} OK, ${fail} FAIL`);
  win.destroy();
  try { fs.unlinkSync(STUB_PRELOAD); } catch {}
  app.exit(fail === 0 ? 0 : 1);
});
