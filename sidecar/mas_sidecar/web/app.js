/*
 * PWA-клиент MAS.
 *
 * Работает на том же адресе, что и sidecar: страницу отдаёт сам API.
 * Запись идёт через getUserMedia, звук переводится в WAV PCM16 16 кГц
 * и уходит в POST /api/v1/transcribe с Bearer-токеном.
 *
 * Токен хранится в localStorage этого браузера и не уходит никуда,
 * кроме самого MAS.
 */

const TOKEN_KEY = 'mas.token';
const HISTORY_KEY = 'mas.history';
const MODEL = 'gigaam-v3-e2e-ctc';
const MAX_SECONDS = 15 * 60;
const HISTORY_LIMIT = 30;

const el = (id) => document.getElementById(id);
const ui = {
  settings: el('settings'),
  settingsToggle: el('settings-toggle'),
  token: el('token'),
  saveToken: el('save-token'),
  check: el('check'),
  health: el('health'),
  record: el('record'),
  recordLabel: el('record-label'),
  timer: el('timer'),
  status: el('status'),
  file: el('file'),
  resultCard: el('result-card'),
  result: el('result'),
  copy: el('copy'),
  history: el('history'),
  historyEmpty: el('history-empty'),
  clear: el('clear'),
};

const state = {
  recorder: null,
  stream: null,
  chunks: [],
  startedAt: 0,
  timerId: 0,
  busy: false,
};

/* ---------- Состояние ---------- */

function getToken() {
  return (localStorage.getItem(TOKEN_KEY) || '').trim();
}

function setStatus(text, kind = '') {
  ui.status.textContent = text;
  ui.status.className = `hint${kind ? ` ${kind}` : ''}`;
}

function setHealth(text, kind = '') {
  ui.health.textContent = text;
  ui.health.className = `hint${kind ? ` ${kind}` : ''}`;
}

function formatTime(seconds) {
  const total = Math.max(0, Math.floor(seconds));
  const m = String(Math.floor(total / 60)).padStart(2, '0');
  const s = String(total % 60).padStart(2, '0');
  return `${m}:${s}`;
}

/**
 * Сигнал отмены по таймауту.
 * AbortSignal.timeout появился только в iOS 16. На более старых Safari его
 * нет, поэтому нужен запасной путь через AbortController.
 */
function timeoutSignal(ms) {
  if (typeof AbortSignal !== 'undefined' && typeof AbortSignal.timeout === 'function') {
    return AbortSignal.timeout(ms);
  }
  const controller = new AbortController();
  window.setTimeout(() => controller.abort(), ms);
  return controller.signal;
}

/**
 * Проверяет, что браузер умеет переводить запись в WAV.
 * Без Web Audio конвертация невозможна, и лучше сказать это сразу,
 * чем показать непонятную ошибку после записи.
 */
function audioSupportError() {
  if (typeof OfflineAudioContext === 'undefined') {
    return 'Браузер не умеет переводить звук в WAV. Обновите браузер.';
  }
  if (typeof MediaRecorder === 'undefined') {
    return 'Браузер не умеет записывать звук.';
  }
  return '';
}

/* ---------- Токен и связь ---------- */

ui.settingsToggle.addEventListener('click', () => {
  const hidden = ui.settings.classList.toggle('hidden');
  ui.settingsToggle.setAttribute('aria-expanded', String(!hidden));
  if (!hidden && !ui.token.value) ui.token.value = getToken();
});

ui.saveToken.addEventListener('click', () => {
  const value = ui.token.value.trim();
  if (!value) {
    localStorage.removeItem(TOKEN_KEY);
    setHealth('Токен удалён из этого браузера.', '');
    return;
  }
  localStorage.setItem(TOKEN_KEY, value);
  setHealth('Токен сохранён.', 'ok');
});

ui.check.addEventListener('click', async () => {
  const token = getToken();
  if (!token) {
    setHealth('Сначала вставьте токен.', 'error');
    return;
  }
  setHealth('Проверяю…');
  try {
    const response = await fetch('/api/v1/health', {
      headers: { Authorization: `Bearer ${token}` },
      signal: timeoutSignal(8000),
    });
    if (response.status === 401) {
      setHealth('MAS отклонил токен.', 'error');
      return;
    }
    if (!response.ok) {
      setHealth(`MAS ответил HTTP ${response.status}.`, 'error');
      return;
    }
    const body = await response.json();
    const model = body.model_loaded || 'модель ещё грузится';
    setHealth(`Связь есть: MAS ${body.version}, ${model}.`, 'ok');
  } catch {
    setHealth('MAS не отвечает. Проверьте адрес и туннель.', 'error');
  }
});

/* ---------- Запись ---------- */

function pickMimeType() {
  const candidates = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', ''];
  for (const type of candidates) {
    if (!type || (window.MediaRecorder && MediaRecorder.isTypeSupported(type))) {
      return type || undefined;
    }
  }
  return undefined;
}

async function startRecording() {
  if (state.busy) return;
  if (!getToken()) {
    ui.settings.classList.remove('hidden');
    ui.settingsToggle.setAttribute('aria-expanded', 'true');
    setStatus('Нужен токен MAS. Откройте настройки.', 'error');
    return;
  }
  const supportError = audioSupportError();
  if (supportError) {
    setStatus(supportError, 'error');
    return;
  }
  if (!navigator.mediaDevices?.getUserMedia) {
    setStatus('Браузер не умеет записывать звук.', 'error');
    return;
  }

  try {
    // Простые ограничения: Safari на iPhone отвергает неизвестные ему
    // параметры, а моно и 16 кГц всё равно получаются при конвертации.
    state.stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (error) {
    const name = error?.name;
    const denied = name === 'NotAllowedError' || name === 'SecurityError';
    const busy = name === 'NotReadableError' || name === 'TrackStartError';
    setStatus(
      denied
        ? 'Нет доступа к микрофону. Разрешите его в настройках браузера.'
        : busy
          ? 'Микрофон занят другим приложением. Закройте его и повторите.'
          : 'Микрофон не найден.',
      'error',
    );
    return;
  }

  state.chunks = [];
  state.recorder = new MediaRecorder(state.stream, { mimeType: pickMimeType() });
  state.recorder.addEventListener('dataavailable', (event) => {
    if (event.data && event.data.size) state.chunks.push(event.data);
  });
  state.recorder.addEventListener('stop', () => {
    finishRecording().catch((error) => {
      setStatus(error?.message || 'Не удалось обработать запись.', 'error');
      resetRecordButton();
    });
  });

  state.startedAt = Date.now();
  state.recorder.start();
  ui.record.setAttribute('aria-pressed', 'true');
  ui.recordLabel.textContent = 'Остановить';
  setStatus('Идёт запись. Нажмите ещё раз, чтобы остановить.');
  state.timerId = window.setInterval(() => {
    const seconds = (Date.now() - state.startedAt) / 1000;
    ui.timer.textContent = formatTime(seconds);
    if (seconds >= MAX_SECONDS) stopRecording();
  }, 250);
}

function stopRecording() {
  if (!state.recorder || state.recorder.state === 'inactive') return;
  state.recorder.stop();
  state.stream?.getTracks().forEach((track) => track.stop());
  window.clearInterval(state.timerId);
  ui.recordLabel.textContent = 'Обработка…';
  setStatus('Собираю WAV и отправляю в MAS.');
}

function resetRecordButton() {
  ui.record.setAttribute('aria-pressed', 'false');
  ui.recordLabel.textContent = 'Записать';
  window.clearInterval(state.timerId);
  ui.timer.textContent = '00:00';
  state.recorder = null;
  state.stream = null;
  state.chunks = [];
}

async function finishRecording() {
  const seconds = (Date.now() - state.startedAt) / 1000;
  const blob = new Blob(state.chunks, { type: state.recorder?.mimeType || 'audio/webm' });
  resetRecordButton();

  if (seconds < 0.6 || !blob.size) {
    setStatus('Слишком короткая запись.', 'error');
    return;
  }
  setStatus('Расшифровываю…');
  const wav = await toWav(blob);
  await transcribe(wav, seconds);
}

/* ---------- WAV ---------- */

/**
 * Переводит запись браузера в WAV PCM16 16 кГц, моно.
 * MAS не читает WebM и MP4, поэтому конвертация обязательна.
 *
 * Расшифровка идёт через OfflineAudioContext: он не требует жеста
 * пользователя, а Safari не даёт создавать обычный AudioContext
 * вне обработчика нажатия.
 */
async function toWav(blob) {
  const buffer = await blob.arrayBuffer();
  const rate = 16000;
  const decoder = new OfflineAudioContext(1, 1, rate);
  let decoded;
  try {
    decoded = await decoder.decodeAudioData(buffer.slice(0));
  } finally {
    decoder.close?.();
  }

  const frames = Math.max(1, Math.ceil(decoded.duration * rate));
  const offline = new OfflineAudioContext(1, frames, rate);
  const source = offline.createBufferSource();
  source.buffer = decoded;
  source.connect(offline.destination);
  source.start();
  const rendered = await offline.startRendering();
  return encodeWav(rendered.getChannelData(0), rate);
}

function encodeWav(samples, sampleRate) {
  const bytes = samples.length * 2;
  const buffer = new ArrayBuffer(44 + bytes);
  const view = new DataView(buffer);

  const writeText = (offset, text) => {
    for (let i = 0; i < text.length; i += 1) view.setUint8(offset + i, text.charCodeAt(i));
  };

  writeText(0, 'RIFF');
  view.setUint32(4, 36 + bytes, true);
  writeText(8, 'WAVE');
  writeText(12, 'fmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeText(36, 'data');
  view.setUint32(40, bytes, true);

  let offset = 44;
  for (let i = 0; i < samples.length; i += 1) {
    const clamped = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(offset, clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff, true);
    offset += 2;
  }
  return new Blob([buffer], { type: 'audio/wav' });
}

/* ---------- Отправка ---------- */

async function transcribe(blob, seconds) {
  const token = getToken();
  if (!token) {
    setStatus('Нужен токен MAS.', 'error');
    return;
  }

  const form = new FormData();
  form.append('file', blob, 'voice.wav');
  form.append('model', MODEL);
  form.append('response_format', 'json');
  form.append('channel', 'mic');

  state.busy = true;
  ui.record.disabled = true;
  try {
    const response = await fetch('/api/v1/transcribe', {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: form,
      signal: timeoutSignal(180000),
    });

    if (response.status === 401) {
      setStatus('MAS отклонил токен. Проверьте настройки.', 'error');
      return;
    }
    if (!response.ok) {
      let detail = `HTTP ${response.status}`;
      try {
        const body = await response.json();
        if (body.detail) detail = body.detail;
      } catch {
        /* тело не JSON */
      }
      setStatus(`MAS: ${detail}`, 'error');
      return;
    }

    const body = await response.json();
    const text = String(body.text || '').trim();
    if (!text) {
      setStatus('Речь не распознана. Попробуйте ближе к микрофону.', 'error');
      return;
    }
    showResult(text);
    addHistory(text, seconds);
    setStatus('Готово.');
  } catch (error) {
    const timeout = error?.name === 'TimeoutError' || error?.name === 'AbortError';
    setStatus(
      timeout ? 'MAS не ответил за 3 минуты.' : 'Не удалось связаться с MAS.',
      'error',
    );
  } finally {
    state.busy = false;
    ui.record.disabled = false;
  }
}

ui.record.addEventListener('click', () => {
  if (ui.record.getAttribute('aria-pressed') === 'true') stopRecording();
  else startRecording();
});

ui.file.addEventListener('change', async () => {
  const file = ui.file.files?.[0];
  ui.file.value = '';
  if (!file) return;
  if (!getToken()) {
    setStatus('Нужен токен MAS.', 'error');
    return;
  }
  const isWav = file.type === 'audio/wav' || file.name.toLowerCase().endsWith('.wav');
  if (!isWav) {
    const supportError = audioSupportError();
    if (supportError) {
      setStatus(supportError, 'error');
      return;
    }
  }
  state.busy = true;
  ui.record.disabled = true;
  setStatus(`Отправляю ${file.name}…`);
  try {
    await transcribe(isWav ? file : await toWav(file), 0);
  } catch (error) {
    setStatus(error?.message || 'Не удалось прочитать файл.', 'error');
  } finally {
    state.busy = false;
    ui.record.disabled = false;
  }
});

/* ---------- Результат и история ---------- */

function showResult(text) {
  ui.result.textContent = text;
  ui.resultCard.classList.remove('hidden');
  ui.copy.onclick = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setStatus('Текст скопирован.');
    } catch {
      setStatus('Браузер не дал доступ к буферу обмена.', 'error');
    }
  };
}

function loadHistory() {
  try {
    const raw = JSON.parse(localStorage.getItem(HISTORY_KEY) || '[]');
    return Array.isArray(raw) ? raw.filter((item) => item && item.text) : [];
  } catch {
    return [];
  }
}

function saveHistory(items) {
  localStorage.setItem(HISTORY_KEY, JSON.stringify(items.slice(0, HISTORY_LIMIT)));
}

function addHistory(text, seconds) {
  const items = loadHistory();
  items.unshift({ text, at: Date.now(), seconds: Math.round(seconds || 0) });
  saveHistory(items);
  renderHistory();
}

function renderHistory() {
  const items = loadHistory();
  ui.history.replaceChildren();
  ui.historyEmpty.classList.toggle('hidden', items.length > 0);

  for (const item of items) {
    const li = document.createElement('li');
    const time = document.createElement('span');
    time.className = 'time';
    const date = new Date(item.at);
    time.textContent = `${date.toLocaleString('ru-RU')}${
      item.seconds ? ` · ${formatTime(item.seconds)}` : ''
    }`;
    const text = document.createElement('p');
    text.textContent = item.text;
    li.append(time, text);
    ui.history.append(li);
  }
}

ui.clear.addEventListener('click', () => {
  localStorage.removeItem(HISTORY_KEY);
  renderHistory();
  setStatus('История очищена.');
});

/* ---------- Запуск ---------- */

ui.token.value = getToken();
renderHistory();

if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('sw.js').catch(() => {
      /* Офлайн-режим не критичен. */
    });
  });
}

// Метка для проверки в тестах: скрипт дошёл до конца без ошибок.
window.__masReady = true;

// Диагностический доступ к конвертеру: нужен для проверки WAV без микрофона.
if (new URLSearchParams(location.search).has('debug')) {
  window.__masDebug = { toWav, encodeWav };
}
