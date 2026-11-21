/**
 * Проверка интерфейса этапа 5: индикатор записи, живой текст, мост.
 *
 * Запуск: node_modules\electron\dist\electron.exe scripts\test-ui-stage5.mjs
 *
 * Тест поднимает настоящее окно приложения и проверяет DOM. Sidecar не нужен:
 * проверяются элементы интерфейса и мост, а не расшифровка.
 */

import { app, BrowserWindow } from 'electron';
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

app.whenReady().then(async () => {
  const win = new BrowserWindow({
    width: 1000,
    height: 900,
    show: false,
    webPreferences: {
      preload: path.join(ROOT, 'electron', 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  const errors = [];
  win.webContents.on('console-message', (event) => {
    if (event.level === 'error' || event.level === 'warning') errors.push(event.message);
  });

  await win.loadFile(path.join(ROOT, 'renderer', 'index.html'));
  // Даём скрипту отрисоваться.
  await new Promise((resolve) => setTimeout(resolve, 1200));

  const run = (code) => win.webContents.executeJavaScript(code, true);

  console.log('\n[1] Индикатор записи');
  check('панель записи #rec-banner есть', await run('!!document.getElementById("rec-banner")'));
  check('панель скрыта до записи', await run('document.getElementById("rec-banner").hidden'));
  check(
    'текст панели содержит «Идёт запись»',
    await run('document.getElementById("rec-banner").textContent.includes("Идёт запись")'),
  );
  check(
    'предупреждение о согласии участников есть',
    await run('document.getElementById("rec-banner").textContent.includes("Предупредите участников")'),
  );

  // Показываем панель так же, как это делает start().
  await run('document.getElementById("rec-banner").hidden = false');
  const visible = await run(`(() => {
    const el = document.getElementById('rec-banner');
    const style = getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0;
  })()`);
  check('панель видна, когда запись идёт', visible);

  const dot = await run(`(() => {
    const el = document.querySelector('.rec-dot');
    return el ? getComputedStyle(el).backgroundColor : '';
  })()`);
  check('точка записи красная', dot.includes('248, 113, 113'), dot);

  check(
    'кнопка «Остановить» есть в панели',
    await run('!!document.getElementById("stop")'),
  );

  console.log('\n[2] Живой текст');
  check('панель живого текста есть', await run('!!document.getElementById("live-panel")'));
  check('область текста есть', await run('!!document.getElementById("live-text")'));
  check('статус живого текста есть', await run('!!document.getElementById("live-state")'));
  check('чекбокс живого текста есть', await run('!!document.getElementById("live-text-flag")'));
  check(
    'живой текст выключен по умолчанию',
    await run('document.getElementById("live-text-flag").checked === false'),
  );

  // Рисуем фрагмент так же, как startLive().
  await run(`(() => {
    const box = document.getElementById('live-text');
    box.innerHTML = '<div class="line mic"><span class="who">Вы</span><span>проверка живого текста</span></div>';
  })()`);
  check(
    'фрагмент отрисован',
    await run('document.getElementById("live-text").textContent.includes("проверка живого текста")'),
  );
  check(
    'метка говорящего на месте',
    await run('document.querySelector("#live-text .who").textContent === "Вы"'),
  );

  console.log('\n[3] Мост');
  check('mas.liveText доступен', await run('typeof window.mas.liveText === "function"'));
  check('mas.onToggle доступен', await run('typeof window.mas.onToggle === "function"'));
  check('mas.setRecordingState доступен', await run('typeof window.mas.setRecordingState === "function"'));
  check('mas.onSidecarStatus доступен', await run('typeof window.mas.onSidecarStatus === "function"'));

  console.log('\n[4] Ошибки в консоли');
  check('нет ошибок JS', errors.length === 0, errors.slice(0, 3).join(' | '));

  console.log(`\nИтог: ${ok} OK, ${fail} FAIL`);
  win.destroy();
  app.exit(fail === 0 ? 0 : 1);
});
