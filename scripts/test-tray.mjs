/**
 * Проверка трея и хоткея.
 *
 * Запуск: node_modules\electron\dist\electron.exe scripts\test-tray.mjs
 *
 * Что проверяем и почему:
 * - иконки существуют и не пустые: пустая иконка ломает трей на Windows;
 * - nativeImage читает PNG: SVG он не декодирует (урок проекта);
 * - хоткей регистрируется: занятую комбинацию надо показать пользователю;
 * - повторная регистрация не падает: смена хоткея должна быть безопасной.
 */

import { app, Tray, Menu, nativeImage, globalShortcut } from 'electron';
import path from 'node:path';
import fs from 'node:fs';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const ASSETS = path.join(ROOT, 'assets');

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

app.whenReady().then(() => {
  console.log('\n[1] Файлы иконок');
  const idlePath = path.join(ASSETS, 'tray-idle.png');
  const recPath = path.join(ASSETS, 'tray-recording.png');

  check('tray-idle.png существует', fs.existsSync(idlePath));
  check('tray-recording.png существует', fs.existsSync(recPath));

  console.log('\n[2] nativeImage читает PNG');
  const idle = nativeImage.createFromPath(idlePath);
  const rec = nativeImage.createFromPath(recPath);

  check('иконка ожидания не пустая', !idle.isEmpty());
  check('иконка записи не пустая', !rec.isEmpty());

  const idleSize = idle.getSize();
  check('размер 16x16', idleSize.width === 16 && idleSize.height === 16, `${idleSize.width}x${idleSize.height}`);

  // Иконки должны отличаться: иначе индикатор записи не виден.
  const idleBytes = idle.toPNG();
  const recBytes = rec.toPNG();
  check('иконки различаются', !idleBytes.equals(recBytes), `${idleBytes.length} и ${recBytes.length} байт`);

  console.log('\n[3] Трей');
  let tray = null;
  try {
    tray = new Tray(idle);
    check('трей создан', true);
    tray.setToolTip('MAS — проверка');
    check('подсказка установлена', true);

    const menu = Menu.buildFromTemplate([
      { label: 'Начать запись', click: () => {} },
      { label: 'Показать окно', click: () => {} },
      { type: 'separator' },
      { label: 'Выход', click: () => {} },
    ]);
    tray.setContextMenu(menu);
    check('меню установлено', menu.items.length === 4, `${menu.items.length} пункта`);

    // Смена иконки на ходу: так работает индикатор записи.
    tray.setImage(rec);
    check('иконка меняется на «запись»', true);
    tray.setImage(idle);
    check('иконка возвращается в «ожидание»', true);
  } catch (error) {
    check('трей создан', false, error.message);
  }

  console.log('\n[4] Хоткей');
  const accelerator = 'CommandOrControl+Alt+R';
  let registered = false;
  try {
    registered = globalShortcut.register(accelerator, () => {});
    check(`хоткей ${accelerator} зарегистрирован`, registered);
    check('isRegistered подтверждает', globalShortcut.isRegistered(accelerator) === registered);
  } catch (error) {
    check(`хоткей ${accelerator} зарегистрирован`, false, error.message);
  }

  // Повторная регистрация: смена хоткея не должна падать.
  try {
    globalShortcut.unregister(accelerator);
    const again = globalShortcut.register(accelerator, () => {});
    check('повторная регистрация не падает', true, again ? 'зарегистрирован' : 'занят');
    globalShortcut.unregister(accelerator);
  } catch (error) {
    check('повторная регистрация не падает', false, error.message);
  }

  // Занятый хоткей: второй раз та же комбинация не регистрируется.
  try {
    globalShortcut.register(accelerator, () => {});
    const second = globalShortcut.register(accelerator, () => {});
    check('занятый хоткей не регистрируется повторно', second === false);
    globalShortcut.unregister(accelerator);
  } catch (error) {
    check('занятый хоткей не регистрируется повторно', false, error.message);
  }

  console.log('\n[5] Уборка');
  globalShortcut.unregisterAll();
  check('все хоткеи сняты', globalShortcut.isRegistered(accelerator) === false);
  if (tray) {
    tray.destroy();
    check('трей уничтожен', true);
  }

  console.log(`\nИтог: ${ok} OK, ${fail} FAIL`);
  app.exit(fail === 0 ? 0 : 1);
});
