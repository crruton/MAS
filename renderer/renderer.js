/**
 * Интерфейс MAS.
 *
 * Захват двух каналов на общем AudioContext (ADR 0004), отправка кадров в
 * sidecar, список встреч, карточка встречи, заметки, экспорт, настройки.
 * Стиль и состояния — ADR 0019 и критика impeccable
 * (docs/review/2026-11-17-critique.md).
 */

const SAMPLE_RATE = 48000;
const FRAME_MS = 100;
const FRAME_SAMPLES = (SAMPLE_RATE * FRAME_MS) / 1000;
const ACTIVE = new Set(['recording', 'queued', 'processing', 'transcribing']);

const $ = (id) => document.getElementById(id);
const el = {
  model: $('model'),
  modelHint: $('model-hint'),
  reloadModels: $('reload-models'),
  title: $('title'),
  micDevice: $('mic-device'),
  start: $('start'),
  startLabel: $('start-label'),
  stop: $('stop'),
  timer: $('timer'),
  seconds: $('seconds'),
  micLevel: $('mic-level'),
  systemLevel: $('system-level'),
  micInfo: $('mic-info'),
  systemInfo: $('system-info'),
  recBanner: $('rec-banner'),
  recTime: $('rec-time'),
  recordings: $('recordings'),
  search: $('search'),
  sidecarBadge: $('sidecar-badge'),
  log: $('log'),
  refresh: $('refresh'),
  openData: $('open-data'),
  diagOpen: $('diag-open'),
  diag: $('diag'),
  diagSidecar: $('diag-sidecar'),
  openLog: $('open-log'),

  detailEmpty: $('detail-empty'),
  detail: $('detail'),
  detailTitle: $('detail-title'),
  detailMeta: $('detail-meta'),
  rename: $('rename'),
  note: $('note'),
  transcript: $('transcript'),
  speakersHint: $('speakers-hint'),
  actionStatus: $('action-status'),
  noteGenerate: $('note-generate'),
  retranscribe: $('retranscribe'),
  export: $('export'),
  delete: $('delete'),
  processing: $('processing'),
  processingTitle: $('processing-title'),
  processingText: $('processing-text'),
  failed: $('failed'),
  failedText: $('failed-text'),
  failedRetry: $('failed-retry'),

  retranscribeDialog: $('retranscribe-dialog'),
  retranscribeModel: $('retranscribe-model'),
  retranscribeConfirm: $('retranscribe-confirm'),
  deleteDialog: $('delete-dialog'),
  deleteText: $('delete-text'),
  deleteConfirm: $('delete-confirm'),

  settingsOpen: $('settings-open'),
  settings: $('settings'),
  settingsStatus: $('settings-status'),
  settingsSave: $('settings-save'),
  settingsData: $('settings-data'),
  settingsExport: $('settings-export'),
  llmPreset: $('llm-preset'),
  llmBase: $('llm-base'),
  llmModel: $('llm-model'),
  llmKey: $('llm-key'),
  asrBase: $('asr-base'),
  asrKey: $('asr-key'),
  autoStart: $('auto-start'),
  keepModel: $('keep-model'),

  integrationsOpen: $('integrations-open'),
  integrations: $('integrations'),
  apiUrl: $('api-url'),
  tokenPath: $('token-path'),
  audiosocketAddr: $('audiosocket-addr'),
  copyUrl: $('copy-url'),
  copyToken: $('copy-token'),
  integrationsStatus: $('integrations-status'),

  noteTemplate: $('note-template'),
  livePanel: $('live-panel'),
  liveText: $('live-text'),
  liveState: $('live-state'),
  liveTextFlag: $('live-text-flag'),
  trashOpen: $('trash-open'),
  trash: $('trash'),
  trashList: $('trash-list'),
  trashHint: $('trash-hint'),
  helpOpen: $('help-open'),
  help: $('help'),
  helpNav: $('help-nav'),
  helpContent: $('help-content'),
  onboarding: $('onboarding'),
  onboardingMic: $('onboarding-mic'),
  onboardingLevel: $('onboarding-level'),
  onboardingMicStatus: $('onboarding-mic-status'),
  onboardingSettings: $('onboarding-settings'),
  onboardingHelp: $('onboarding-help'),
  onboardingDone: $('onboarding-done'),
  phoneUrl: $('phone-url'),
  phonePair: $('phone-pair'),
  phoneQr: $('phone-qr'),
  phoneQrImage: $('phone-qr-image'),
  phoneKeyId: $('phone-key-id'),
  emptyStart: $('empty-start'),
  emptySettings: $('empty-settings'),
  emptyIntegrations: $('empty-integrations'),
  toasts: $('toasts'),
};

let running = false;
let starting = false;
let startedAt = 0;
let timerId = null;
let autoStopId = null;
const channels = {};
let modelsById = new Map();
let modelsPayload = null;
// Модель по умолчанию приходит от sidecar. Значение ниже — запасное.
let defaultModelId = 'gigaam-v3-e2e-ctc';
let selectedId = null;
let currentDetail = null;
let settingsState = null;
let actionBusy = false;
let sidecarInfo = { ready: false };
let recordingsCache = [];
let autoTesting = false;
const watching = new Set();

const STATUS = {
  recording: { label: 'запись', kind: 'rec' },
  queued: { label: 'в очереди', kind: 'busy' },
  processing: { label: 'в обработке', kind: 'busy' },
  transcribing: { label: 'расшифровка', kind: 'busy' },
  done: { label: 'готово', kind: 'ok' },
  failed: { label: 'ошибка', kind: 'err' },
};
const SOURCES = { desktop: 'окно', mobile: 'телефон', api: 'API', telephony: 'звонок' };

function statusLabel(status) {
  return (STATUS[status] && STATUS[status].label) || status || '';
}

function speakerNames(detail) {
  return { mic: 'Вы', system: 'Собеседник', ...((detail && detail.speakers) || {}) };
}

// --- Общие помощники ---

function escapeHtml(text) {
  return String(text ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function formatDuration(seconds) {
  const total = Math.max(0, Math.floor(seconds || 0));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  const pad = (value) => String(value).padStart(2, '0');
  return hours ? `${hours}:${pad(minutes)}:${pad(secs)}` : `${pad(minutes)}:${pad(secs)}`;
}

function formatDate(timestamp) {
  const date = new Date(timestamp * 1000);
  const today = new Date();
  const sameDay = date.toDateString() === today.toDateString();
  const yesterday = new Date(today.getTime() - 86400000).toDateString() === date.toDateString();
  const time = date.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
  if (sameDay) return `сегодня, ${time}`;
  if (yesterday) return `вчера, ${time}`;
  return `${date.toLocaleDateString('ru-RU', { day: 'numeric', month: 'short' })}, ${time}`;
}

function log(message) {
  const line = `${new Date().toLocaleTimeString('ru-RU')}  ${message}`;
  const lines = `${line}\n${el.log.textContent}`.split('\n').slice(0, 400);
  el.log.textContent = lines.join('\n');
}

function toast(message, kind = '', action = null) {
  const node = document.createElement('div');
  node.className = `toast ${kind}${action ? ' with-action' : ''}`;
  const text = document.createElement('span');
  text.textContent = message;
  node.appendChild(text);
  if (action) {
    // Кнопка в уведомлении: например, «Отменить» после удаления (UX-17).
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn small';
    button.textContent = action.label;
    button.addEventListener('click', () => {
      node.remove();
      action.run();
    });
    node.appendChild(button);
  }
  el.toasts.appendChild(node);
  setTimeout(() => node.remove(), action ? 10000 : kind === 'err' ? 6000 : 3500);
}

function setActionStatus(text, isError = false) {
  el.actionStatus.textContent = text || '';
  el.actionStatus.classList.toggle('err', Boolean(isError));
}

// --- Окна ---

let lastFocus = null;

function openModal(node, focusTarget) {
  lastFocus = document.activeElement;
  node.hidden = false;
  const target = focusTarget || node.querySelector('input, select, button:not(.x)');
  if (target) setTimeout(() => target.focus(), 0);
}

function closeModal(node) {
  node.hidden = true;
  if (lastFocus && typeof lastFocus.focus === 'function') lastFocus.focus();
}

for (const backdrop of document.querySelectorAll('.modal-backdrop')) {
  backdrop.addEventListener('click', (event) => {
    if (event.target === backdrop || event.target.closest('[data-close]')) closeModal(backdrop);
  });
}

document.addEventListener('keydown', (event) => {
  const open = [...document.querySelectorAll('.modal-backdrop')].find((node) => !node.hidden);
  if (open) {
    if (event.key === 'Escape') {
      event.preventDefault();
      closeModal(open);
    } else if (event.key === 'Tab') {
      // Фокус не уходит из открытого окна.
      const focusable = [...open.querySelectorAll('button, input, select, textarea, summary, [tabindex="0"]')].filter(
        (item) => !item.disabled && item.offsetParent !== null,
      );
      if (!focusable.length) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }
    return;
  }
  const ctrl = event.ctrlKey || event.metaKey;
  if (ctrl && event.key.toLowerCase() === 'f') {
    event.preventDefault();
    el.search.focus();
    el.search.select();
  } else if (ctrl && event.key.toLowerCase() === 'e' && selectedId) {
    event.preventDefault();
    el.export.click();
  } else if (ctrl && event.key === 'Enter' && selectedId && !el.noteGenerate.disabled) {
    event.preventDefault();
    el.noteGenerate.click();
  } else if (event.key === 'F2' && selectedId) {
    event.preventDefault();
    el.detailTitle.focus();
    el.detailTitle.select();
  }
});

// --- Модели ---

function formatSize(mb) {
  if (!mb) return '';
  return mb >= 1024 ? `${(mb / 1024).toFixed(1)} ГБ` : `${mb} МБ`;
}

function fillModelSelect(select, payload, selected) {
  select.innerHTML = '';
  const groups = [
    { label: 'Локальные — без сети и ключа', kind: 'local' },
    { label: 'Облачные — нужны ключ и сеть', kind: 'api' },
  ];
  for (const group of groups) {
    const items = payload.models.filter((model) => model.kind === group.kind);
    if (!items.length) continue;
    const optgroup = document.createElement('optgroup');
    optgroup.label = group.label;
    for (const model of items) {
      const option = document.createElement('option');
      option.value = model.id;
      const parts = [model.label];
      if (model.size_mb) parts.push(formatSize(model.size_mb));
      if (!model.available) parts.push('недоступна');
      option.textContent = parts.join(' · ');
      option.disabled = !model.available;
      if (!model.available) option.title = model.unavailable_reason || 'недоступна';
      optgroup.appendChild(option);
    }
    select.appendChild(optgroup);
  }
  if (selected && [...select.options].some((option) => option.value === selected && !option.disabled)) {
    select.value = selected;
  }
}

function renderModels(payload) {
  modelsById = new Map();
  if (payload.error) {
    el.model.innerHTML = '<option value="">распознавание недоступно</option>';
    el.modelHint.textContent = 'Распознавание не запущено. Запись сохранится, расшифровка будет позже.';
    el.modelHint.classList.add('warn');
    return;
  }
  modelsPayload = payload;
  for (const model of payload.models) modelsById.set(model.id, model);
  if (payload.default) defaultModelId = payload.default;
  fillModelSelect(el.model, payload, el.model.value || payload.default);
  updateModelHint();
}

function updateModelHint() {
  const model = modelsById.get(el.model.value);
  if (!model) {
    el.modelHint.textContent = '';
    return;
  }
  const parts = [];
  if (model.kind === 'api') parts.push('Облачная модель: звук уйдёт на внешний сервер.');
  if (!model.available) parts.push(`Недоступна: ${model.unavailable_reason}`);
  el.modelHint.textContent = parts.join(' ');
  el.modelHint.classList.toggle('warn', parts.length > 0);
}

async function loadModels() {
  const payload = await window.mas.listModels();
  renderModels(payload);
  if (payload.models) {
    const local = payload.models.filter((model) => model.kind === 'local').length;
    const api = payload.models.filter((model) => model.kind === 'api').length;
    log(`Модели: ${local} локальных, ${api} облачных`);
  }
}

/** Ждёт загрузки списка моделей. Sidecar может подняться позже окна. */
async function waitModels(timeoutMs = 25000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (modelsById.size) return true;
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  return modelsById.size > 0;
}

// --- Состояние sidecar ---

function renderSidecar(info) {
  sidecarInfo = info || { ready: false };
  const text = el.sidecarBadge.querySelector('span');
  if (info.ready) {
    text.textContent = 'Распознавание работает';
    el.sidecarBadge.className = 'conn ok';
    el.sidecarBadge.title = `sidecar: порт ${info.port}, протокол ${info.protocol ?? '?'}`;
    el.diagSidecar.textContent = `sidecar работает: порт ${info.port}, протокол ${info.protocol ?? '?'}`;
  } else {
    text.textContent = 'Распознавание не отвечает';
    el.sidecarBadge.className = 'conn bad';
    el.sidecarBadge.title = info.error || '';
    el.diagSidecar.textContent = `sidecar не работает: ${info.error || 'нет ответа'}`;
    if (info.error) log(`Sidecar: ${info.error}`);
  }
}

// --- Захват ---

/** Один AudioContext на оба канала — ADR 0004. */
let sharedCtx = null;

function getContext() {
  if (!sharedCtx || sharedCtx.state === 'closed') {
    sharedCtx = new AudioContext({ sampleRate: SAMPLE_RATE });
  }
  return sharedCtx;
}

function setInfo(channel, text, bad = false) {
  const node = channel === 'mic' ? el.micInfo : el.systemInfo;
  node.textContent = text;
  node.classList.toggle('bad', bad);
}

function setLevel(channel, value) {
  const bar = channel === 'mic' ? el.micLevel : el.systemLevel;
  const percent = Math.min(100, Math.round(value * 100));
  bar.style.width = `${percent}%`;
  bar.parentElement.setAttribute('aria-valuenow', String(percent));
}

function createFramer(channel, onFrame) {
  let pending = new Float32Array(0);
  return (samples) => {
    const merged = new Float32Array(pending.length + samples.length);
    merged.set(pending, 0);
    merged.set(samples, pending.length);
    let offset = 0;
    while (merged.length - offset >= FRAME_SAMPLES) {
      onFrame(merged.subarray(offset, offset + FRAME_SAMPLES), channel);
      offset += FRAME_SAMPLES;
    }
    pending = merged.slice(offset);
  };
}

function floatToPcm16(samples) {
  const out = new Int16Array(samples.length);
  for (let i = 0; i < samples.length; i += 1) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
  }
  return out;
}

function rms(samples) {
  let sum = 0;
  for (let i = 0; i < samples.length; i += 1) sum += samples[i] * samples[i];
  return Math.sqrt(sum / samples.length);
}

function attach(stream, channel) {
  const ctx = getContext();
  const source = ctx.createMediaStreamSource(stream);
  const processor = ctx.createScriptProcessor(4096, 1, 1);
  const framer = createFramer(channel, (frame) => {
    const pcm = floatToPcm16(frame);
    window.mas.chunk(channel, pcm.buffer);
  });
  processor.onaudioprocess = (event) => {
    const input = event.inputBuffer.getChannelData(0);
    setLevel(channel, rms(input) * 4);
    framer(new Float32Array(input));
  };
  source.connect(processor);
  const mute = ctx.createGain();
  mute.gain.value = 0;
  processor.connect(mute);
  mute.connect(ctx.destination);
  channels[channel] = { source, processor, mute, stream };
}

async function getMicStream() {
  const deviceId = el.micDevice.value || undefined;
  return navigator.mediaDevices.getUserMedia({
    audio: {
      deviceId: deviceId ? { exact: deviceId } : undefined,
      echoCancellation: false,
      noiseSuppression: false,
      autoGainControl: false,
      channelCount: 1,
    },
    video: false,
  });
}

async function getSystemStream() {
  const stream = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: true });
  for (const track of stream.getVideoTracks()) track.stop();
  return stream;
}

async function listMics() {
  try {
    const devices = await navigator.mediaDevices.enumerateDevices();
    const mics = devices.filter((device) => device.kind === 'audioinput');
    const current = el.micDevice.value;
    el.micDevice.innerHTML = '<option value="">по умолчанию</option>';
    for (const mic of mics) {
      if (!mic.deviceId || mic.deviceId === 'default') continue;
      const option = document.createElement('option');
      option.value = mic.deviceId;
      option.textContent = mic.label || `микрофон ${mic.deviceId.slice(0, 6)}`;
      el.micDevice.appendChild(option);
    }
    if (current) el.micDevice.value = current;
  } catch (error) {
    log(`Не удалось перечислить микрофоны: ${error.message}`);
  }
}

function startTimer() {
  startedAt = performance.now();
  const tick = () => {
    const text = formatDuration((performance.now() - startedAt) / 1000);
    el.timer.textContent = text;
    el.recTime.textContent = text;
    el.startLabel.textContent = `Остановить · ${text}`;
  };
  tick();
  timerId = setInterval(tick, 250);
}

function stopTimer() {
  if (timerId) clearInterval(timerId);
  timerId = null;
}

function setRecordingUi(value) {
  el.recBanner.hidden = !value;
  el.stop.disabled = !value;
  el.start.classList.toggle('recording', value);
  el.start.classList.toggle('primary', !value);
  el.start.setAttribute('aria-pressed', String(value));
  el.startLabel.textContent = value ? 'Остановить · 00:00' : 'Новая запись';
  el.title.disabled = value;
  el.model.disabled = value;
  el.micDevice.disabled = value;
}

async function start() {
  if (running || starting) return;
  starting = true;
  el.start.disabled = true;
  log('Запуск захвата');
  let micStream = null;
  let systemStream = null;
  try {
    try {
      micStream = await getMicStream();
      log(`Микрофон: ${micStream.getAudioTracks()[0]?.label || 'без имени'}`);
      await listMics();
    } catch (error) {
      log(`ОШИБКА микрофона: ${error.message}`);
    }
    try {
      systemStream = await getSystemStream();
      const track = systemStream.getAudioTracks()[0];
      if (!track) {
        log('ОШИБКА: системный поток без звуковой дорожки');
        for (const item of systemStream.getTracks()) item.stop();
        systemStream = null;
      } else {
        log(`Системный звук: ${track.label || 'без имени'}`);
      }
    } catch (error) {
      log(`ОШИБКА системного звука: ${error.message}`);
    }

    // Без единого потока запись не начинается (REL-6): пользователь не
    // должен думать, что встреча пишется, когда звука нет.
    if (!micStream && !systemStream) {
      toast('Запись не началась: нет доступа ни к микрофону, ни к системному звуку. Проверьте разрешения Windows.', 'err');
      return;
    }

    const info = await window.mas.start({
      sampleRate: SAMPLE_RATE,
      modelId: el.model.value || defaultModelId,
      title: el.title.value.trim(),
    });
    if (info.sidecarError) {
      log(`Sidecar недоступен, пишем только WAV: ${info.sidecarError}`);
      toast('Распознавание недоступно: звук пишется в файл, расшифровка будет позже.', 'err');
    } else {
      log(`Запись ${info.recordingId} создана в sidecar`);
    }

    const ctx = getContext();
    if (ctx.state === 'suspended') await ctx.resume();
    if (micStream) attach(micStream, 'mic');
    if (systemStream) attach(systemStream, 'system');
    setInfo('mic', micStream ? 'пишется' : 'нет доступа', !micStream);
    setInfo('system', systemStream ? 'пишется' : 'нет доступа', !systemStream);

    running = true;
    setRecordingUi(true);
    window.mas.setRecordingState(true);
    startTimer();
    if (info.live && info.recordingId) startLive(info.recordingId);
  } catch (error) {
    log(`Запись не началась: ${error.message}`);
    toast(`Запись не началась: ${error.message}`, 'err');
    for (const stream of [micStream, systemStream]) {
      if (stream) for (const track of stream.getTracks()) track.stop();
    }
  } finally {
    starting = false;
    el.start.disabled = false;
    // Фокус остаётся на кнопке записи: она теперь «Остановить».
    if (document.activeElement === document.body) el.start.focus();
  }
}

async function stop() {
  if (!running) return;
  running = false;
  el.stop.disabled = true;
  el.start.disabled = true;
  stopTimer();
  stopLive();
  if (autoStopId) clearTimeout(autoStopId);
  try {
    for (const [name, node] of Object.entries(channels)) {
      node.processor.disconnect();
      node.mute.disconnect();
      node.source.disconnect();
      for (const track of node.stream.getTracks()) track.stop();
      setLevel(name, 0);
      delete channels[name];
    }
    if (sharedCtx && sharedCtx.state !== 'closed') {
      await sharedCtx.close();
      sharedCtx = null;
    }
    setRecordingUi(false);
    window.mas.setRecordingState(false);

    const result = await window.mas.stop();
    for (const [name, data] of Object.entries(result.channels || {})) {
      const drift = data.wallSeconds ? data.seconds - data.wallSeconds : 0;
      log(`${name}: ${data.seconds.toFixed(2)} с, ${data.chunks} кадров, дрейф ${(drift * 1000).toFixed(0)} мс`);
    }
    if (result.transcriptionError) {
      log(`Ошибка расшифровки: ${result.transcriptionError}`);
      toast(`Запись сохранена, но расшифровка не запущена: ${result.transcriptionError}`, 'err');
    } else if (result.transcription) {
      log(`Встреча сохранена, статус: ${statusLabel(result.transcription.status)}`);
    }
    el.title.value = '';
    await loadRecordings();
    if (result.recordingId) {
      await openRecording(result.recordingId);
      watchProcessing(result.recordingId);
    }
  } catch (error) {
    log(`Остановка: ${error.message}`);
    toast(`Ошибка остановки: ${error.message}. Звук сохранён в папке recordings.`, 'err');
    setRecordingUi(false);
    window.mas.setRecordingState(false);
  } finally {
    el.start.disabled = false;
  }
}

// --- Живой текст (UX-19) ---

let liveTimer = null;

function startLive(recordingId) {
  el.livePanel.hidden = false;
  el.liveText.innerHTML = '<p class="hint-text">Текст появится через 5–7 секунд.</p>';
  el.liveState.textContent = '';
  liveTimer = setInterval(async () => {
    const body = await window.mas.liveText(recordingId);
    if (!running) return;
    if (body.error && !body.segments?.length) {
      el.liveState.textContent = body.error;
      return;
    }
    el.liveState.textContent = body.lagging ? 'Процессор не успевает: часть текста пропущена' : '';
    if (!body.segments || !body.segments.length) return;
    const names = { mic: 'Вы', system: 'Собеседник' };
    el.liveText.innerHTML = body.segments
      .slice(-8)
      .map((item) => `<div class="line ${item.channel}"><span class="who">${names[item.channel] || item.channel}</span><span>${escapeHtml(item.text)}</span></div>`)
      .join('');
    el.liveText.scrollTop = el.liveText.scrollHeight;
  }, 2000);
}

function stopLive() {
  if (liveTimer) clearInterval(liveTimer);
  liveTimer = null;
  el.livePanel.hidden = true;
}

function toggleRecording() {
  if (running) stop();
  else start();
}

// --- Markdown ---

function inlineMarkdown(text) {
  return escapeHtml(text)
    .replace(/!\[[^\]]*\]\([^)]*\)/g, '')
    .replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_match, label, href) => {
      if (/^https?:\/\//i.test(href)) return `<a href="${href}" target="_blank" rel="noopener">${label}</a>`;
      const doc = href.split('#')[0];
      // Ссылки между страницами справки открываются в окне справки.
      if (/^[\w.-]+\.md$/.test(doc)) return `<a href="#" data-doc="${doc}">${label}</a>`;
      return label;
    })
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/\*([^*]+)\*/g, '<em>$1</em>');
}

function renderMarkdown(markdown) {
  const lines = String(markdown || '').split(/\r?\n/);
  const out = [];
  let list = null;
  let table = null;
  const flushList = () => {
    if (!list) return;
    out.push(`<${list.tag}>${list.items.map((item) => `<li>${inlineMarkdown(item)}</li>`).join('')}</${list.tag}>`);
    list = null;
  };
  const flushTable = () => {
    if (!table || !table.rows.length) {
      table = null;
      return;
    }
    const rows = table.rows.filter((cells) => !cells.every((cell) => /^:?-{2,}:?$/.test(cell.replace(/\s/g, ''))));
    if (!rows.length) {
      table = null;
      return;
    }
    const head = rows[0];
    const body = rows.slice(1);
    out.push(
      `<table><thead><tr>${head.map((cell) => `<th>${inlineMarkdown(cell)}</th>`).join('')}</tr></thead>` +
        `<tbody>${body.map((cells) => `<tr>${cells.map((cell) => `<td>${inlineMarkdown(cell)}</td>`).join('')}</tr>`).join('')}</tbody></table>`,
    );
    table = null;
  };
  const flushAll = () => {
    flushList();
    flushTable();
  };
  let fence = null;
  for (const line of lines) {
    if (/^\s*```/.test(line)) {
      if (fence) {
        out.push(`<pre><code>${escapeHtml(fence.join('\n'))}</code></pre>`);
        fence = null;
      } else {
        flushAll();
        fence = [];
      }
      continue;
    }
    if (fence) {
      fence.push(line);
      continue;
    }
    if (!line.trim()) {
      flushAll();
      continue;
    }
    const heading = line.match(/^(#{1,4})\s+(.*)$/);
    if (heading) {
      flushAll();
      const level = Math.min(4, heading[1].length + 1);
      out.push(`<h${level}>${inlineMarkdown(heading[2])}</h${level}>`);
      continue;
    }
    if (/^\s*\|.*\|\s*$/.test(line)) {
      flushList();
      const cells = line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((cell) => cell.trim());
      if (!table) table = { rows: [] };
      table.rows.push(cells);
      continue;
    }
    const bullet = line.match(/^\s*[-*+]\s+(.*)$/);
    if (bullet) {
      flushTable();
      if (!list || list.tag !== 'ul') {
        flushList();
        list = { tag: 'ul', items: [] };
      }
      list.items.push(bullet[1]);
      continue;
    }
    const ordered = line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (ordered) {
      flushTable();
      if (!list || list.tag !== 'ol') {
        flushList();
        list = { tag: 'ol', items: [] };
      }
      list.items.push(ordered[1]);
      continue;
    }
    if (line.startsWith('>')) {
      flushAll();
      out.push(`<blockquote>${inlineMarkdown(line.replace(/^>\s?/, ''))}</blockquote>`);
      continue;
    }
    flushAll();
    out.push(`<p>${inlineMarkdown(line)}</p>`);
  }
  flushAll();
  return out.join('');
}

// --- Список встреч ---

function statusChip(status) {
  const info = STATUS[status] || { label: status, kind: '' };
  return `<span class="chip ${info.kind}">${escapeHtml(info.label)}</span>`;
}

function sessionButton(item) {
  const current = item.id === selectedId ? ' aria-current="true"' : '';
  const source = item.source && item.source !== 'desktop' ? `<span class="chip src">${escapeHtml(SOURCES[item.source] || item.source)}</span>` : '';
  const status = item.status === 'done' ? '' : statusChip(item.status);
  const title = item.title || 'Без названия';
  return `<button type="button" class="session" data-id="${escapeHtml(item.id)}"${current} title="${escapeHtml(title)}">
      <span class="session-title">${escapeHtml(title)}</span>
      <span class="session-meta">${escapeHtml(formatDate(item.started_at))}<span class="sep">·</span>${escapeHtml(formatDuration(item.duration))}${source}${status}</span>
    </button>`;
}

function highlight(text, query) {
  const safe = escapeHtml(text);
  const words = query.split(/\s+/).filter((word) => word.length > 1).map((word) => word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
  if (!words.length) return safe;
  return safe.replace(new RegExp(`(${words.join('|')})`, 'gi'), '<mark>$1</mark>');
}

async function loadRecordings(query = el.search.value.trim()) {
  if (query) {
    const found = await window.mas.search(query);
    if (found.error) {
      el.recordings.innerHTML = `<p class="empty-list">${escapeHtml(found.error)}</p>`;
      return;
    }
    if (!found.results.length) {
      el.recordings.innerHTML = '<p class="empty-list">Ничего не найдено. Попробуйте другое слово.</p>';
      return;
    }
    el.recordings.innerHTML = found.results
      .map((item) => {
        const who = item.channel === 'mic' ? 'Вы' : 'Собеседник';
        const current = item.recording_id === selectedId ? ' aria-current="true"' : '';
        return `<button type="button" class="session" data-id="${escapeHtml(item.recording_id)}"${current}>
          <span class="session-title">${escapeHtml(item.title || 'Без названия')}</span>
          <span class="session-meta">${item.started_at ? `${escapeHtml(formatDate(item.started_at))}<span class="sep">·</span>` : ''}${who} · ${formatDuration(item.start)}</span>
          <span class="session-text">${highlight(item.text, query)}</span>
        </button>`;
      })
      .join('');
    return;
  }

  const payload = await window.mas.listRecordings();
  if (payload.error) {
    el.recordings.innerHTML = `<p class="empty-list">Список недоступен: распознавание не отвечает.</p>`;
    return;
  }
  recordingsCache = payload.recordings;
  if (!payload.recordings.length) {
    el.recordings.innerHTML = '<p class="empty-list">Записей пока нет. Нажмите «Новая запись» или Ctrl+Alt+R.</p>';
    return;
  }
  el.recordings.innerHTML = payload.recordings.map(sessionButton).join('');
}

function markSelected() {
  for (const node of el.recordings.querySelectorAll('.session')) {
    if (node.dataset.id === selectedId) node.setAttribute('aria-current', 'true');
    else node.removeAttribute('aria-current');
  }
}

el.recordings.addEventListener('click', (event) => {
  const item = event.target.closest('.session[data-id]');
  if (item) openRecording(item.dataset.id);
});

el.recordings.addEventListener('keydown', (event) => {
  // Стрелки двигают фокус по списку: так быстрее, чем Tab.
  if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
  const items = [...el.recordings.querySelectorAll('.session')];
  const index = items.indexOf(document.activeElement);
  if (index < 0) return;
  event.preventDefault();
  const next = items[Math.max(0, Math.min(items.length - 1, index + (event.key === 'ArrowDown' ? 1 : -1)))];
  next.focus();
});

// --- Карточка встречи ---

function renderTranscript(detail) {
  const segments = detail.segments || [];
  if (ACTIVE.has(detail.status) && !segments.length) {
    el.transcript.innerHTML = '<div class="skeleton" aria-hidden="true"><i></i><i></i><i></i></div><p class="skeleton-note">Текст появится после расшифровки.</p>';
    return;
  }
  if (!segments.length) {
    el.transcript.innerHTML =
      detail.status === 'failed'
        ? '<p class="empty-note">Расшифровки нет: обработка не удалась.</p>'
        : '<p class="empty-note">Речь не найдена. Если звук был, проверьте уровень микрофона и расшифруйте заново.</p>';
    return;
  }
  const names = speakerNames(detail);
  el.transcript.innerHTML = segments
    .map(
      (segment) => `<div class="segment ${segment.channel === 'mic' ? 'mic' : 'system'}">
        <span class="who">${escapeHtml(names[segment.channel] || segment.channel)}</span>
        <span class="time">${formatDuration(segment.start)}</span>
        <span class="text">${escapeHtml(segment.text)}</span>
      </div>`,
    )
    .join('');
}

function renderNote(detail) {
  if (detail.note) {
    el.note.innerHTML = renderMarkdown(detail.note);
  } else if (ACTIVE.has(detail.status)) {
    el.note.innerHTML = '<p class="empty-note">Заметки соберутся после расшифровки, если LLM настроена.</p>';
  } else {
    el.note.innerHTML = '<p class="empty-note">Заметок нет. Нажмите «Собрать заметки» или Ctrl+Enter.</p>';
  }
}

function renderMeta(detail) {
  const parts = [
    `<span>${escapeHtml(formatDate(detail.started_at))}</span>`,
    `<span>${escapeHtml(formatDuration(detail.duration))}</span>`,
  ];
  if (detail.source && detail.source !== 'desktop') parts.push(`<span class="chip src">${escapeHtml(SOURCES[detail.source] || detail.source)}</span>`);
  parts.push(statusChip(detail.status));
  const model = modelsById.get(detail.model_id);
  parts.push(`<span title="${escapeHtml(detail.model_id || '')}">${escapeHtml(model ? model.label : detail.model_id || 'модель не указана')}</span>`);
  if (!detail.has_audio) parts.push('<span class="chip">аудио нет</span>');
  if (detail.external_id) parts.push(`<span class="chip" title="Внешний идентификатор">${escapeHtml(detail.external_id)}</span>`);
  el.detailMeta.innerHTML = parts.join('<span class="dot" aria-hidden="true">·</span>');
}

function renderDetail(detail) {
  currentDetail = detail;
  selectedId = detail.id;
  el.detailEmpty.hidden = true;
  el.detail.hidden = false;
  if (document.activeElement !== el.detailTitle) el.detailTitle.value = detail.title || '';
  el.detailTitle.placeholder = 'Без названия';
  el.rename.hidden = true;
  renderMeta(detail);
  renderNote(detail);
  renderTranscript(detail);

  const active = ACTIVE.has(detail.status);
  el.processing.hidden = !active || detail.status === 'recording';
  if (active) {
    const queued = detail.queue ? detail.queue.queued : 0;
    el.processingTitle.textContent = detail.status === 'transcribing' ? 'Расшифровываем' : 'Ждём очереди';
    el.processingText.textContent =
      (queued > 1 ? `Впереди заданий: ${queued - 1}. ` : '') + 'Окно можно закрыть: MAS закончит в фоне и сохранит результат.';
  }
  el.failed.hidden = detail.status !== 'failed';
  el.failedText.textContent = detail.error || 'Причина неизвестна. Подробности — в «Диагностике».';
  el.speakersHint.hidden = detail.source === 'telephony';

  const hasText = Boolean(detail.segments && detail.segments.length);
  el.noteGenerate.disabled = actionBusy || !hasText || active;
  el.noteGenerate.title = hasText ? '' : 'Сначала нужна расшифровка';
  el.retranscribe.disabled = actionBusy || !detail.has_audio || active;
  el.delete.disabled = actionBusy || detail.status === 'recording';
  el.export.disabled = actionBusy;
  markSelected();
}

async function openRecording(id) {
  const detail = await window.mas.getRecording(id);
  // Поле error у встречи — причина сбоя обработки, а не отказ запроса.
  if (!detail || !detail.id) {
    toast(`Не удалось открыть встречу: ${detail?.error || 'нет ответа'}`, 'err');
    return;
  }
  setActionStatus('');
  renderDetail(detail);
  if (ACTIVE.has(detail.status) && detail.status !== 'recording') watchProcessing(id);
}

/** Системное уведомление, если окно скрыто или не в фокусе (UX-16). */
function notifySystem(detail) {
  if (document.hasFocus() || typeof Notification === 'undefined') return;
  try {
    const note = new Notification('MAS: расшифровка готова', {
      body: detail.title || 'Без названия',
      silent: true,
    });
    note.onclick = () => {
      window.focus();
      openRecording(detail.id);
    };
  } catch {
    // Уведомления выключены в системе: тост в окне остаётся.
  }
}

/** Следит за фоновой обработкой и обновляет карточку и список. */
async function watchProcessing(id) {
  if (watching.has(id)) return;
  watching.add(id);
  try {
    for (let tick = 0; tick < 7200; tick += 1) {
      await new Promise((resolve) => setTimeout(resolve, 2000));
      const detail = await window.mas.getRecording(id);
      if (!detail || !detail.id) return;
      if (selectedId === id) renderDetail(detail);
      if (!ACTIVE.has(detail.status)) {
        if (detail.status === 'done') {
          toast(detail.note ? 'Расшифровка и заметки готовы' : 'Расшифровка готова', 'ok');
          notifySystem(detail);
          log(`Обработка завершена: ${detail.segments.length} сегментов`);
        } else {
          toast(`Обработка не удалась: ${detail.error || 'неизвестная ошибка'}`, 'err');
          log(`Обработка не удалась: ${detail.error || 'неизвестная ошибка'}`);
        }
        await loadRecordings();
        return;
      }
      if (tick % 5 === 0) await loadRecordings();
    }
  } finally {
    watching.delete(id);
  }
}

// --- Действия ---

async function runAction(label, action) {
  if (actionBusy || !selectedId) return;
  actionBusy = true;
  for (const button of [el.noteGenerate, el.retranscribe, el.export, el.delete]) button.disabled = true;
  setActionStatus(label);
  try {
    await action();
  } catch (error) {
    setActionStatus(`Ошибка: ${error.message}`, true);
    log(`${label} ${error.message}`);
  } finally {
    actionBusy = false;
    if (currentDetail) renderDetail(currentDetail);
  }
}

el.noteGenerate.addEventListener('click', () =>
  runAction('LLM собирает заметки…', async () => {
    const result = await window.mas.generateNote(selectedId, el.noteTemplate.value || undefined);
    if (result.error) throw new Error(result.error);
    currentDetail = { ...currentDetail, note: result.note };
    setActionStatus(`Заметки собраны моделью ${result.model}`);
    log(`Заметки собраны: ${result.model}`);
    await loadRecordings();
  }),
);

el.retranscribe.addEventListener('click', () => {
  if (!modelsPayload) return;
  fillModelSelect(el.retranscribeModel, modelsPayload, currentDetail?.model_id || defaultModelId);
  openModal(el.retranscribeDialog, el.retranscribeModel);
});

el.retranscribeConfirm.addEventListener('click', () => {
  const modelId = el.retranscribeModel.value;
  closeModal(el.retranscribeDialog);
  runAction('Ставим в очередь…', async () => {
    const result = await window.mas.retranscribe(selectedId, modelId);
    if (result.error) throw new Error(result.error);
    setActionStatus('Повторная расшифровка в очереди');
    const detail = await window.mas.getRecording(selectedId);
    if (!detail.error) currentDetail = detail;
    watchProcessing(selectedId);
    await loadRecordings();
  });
});

el.failedRetry.addEventListener('click', () => el.retranscribe.click());

el.export.addEventListener('click', async () => {
  if (!selectedId) return;
  const result = await window.mas.exportRecording(selectedId);
  if (result.error) {
    setActionStatus(`Ошибка экспорта: ${result.error}`, true);
    return;
  }
  if (result.canceled) return;
  toast(`Сохранено: ${result.path}`, 'ok');
  log(`Экспорт: ${result.path}`);
});

async function saveTitle() {
  if (!selectedId || !currentDetail) return;
  const title = el.detailTitle.value.trim();
  if (title === (currentDetail.title || '')) return;
  const result = await window.mas.renameRecording(selectedId, title);
  if (result.error) {
    setActionStatus(`Название не сохранено: ${result.error}`, true);
    return;
  }
  currentDetail = { ...currentDetail, title };
  setActionStatus('Название сохранено');
  await loadRecordings();
}

el.detailTitle.addEventListener('keydown', (event) => {
  if (event.key === 'Enter') {
    event.preventDefault();
    el.detailTitle.blur();
  } else if (event.key === 'Escape') {
    el.detailTitle.value = currentDetail?.title || '';
    el.detailTitle.blur();
  }
});
el.detailTitle.addEventListener('blur', saveTitle);
el.rename.addEventListener('click', saveTitle);

el.delete.addEventListener('click', () => {
  const title = currentDetail?.title || 'Без названия';
  el.deleteText.textContent = `«${title}» попадёт в корзину на 30 дней. Вернуть встречу можно из корзины.`;
  openModal(el.deleteDialog, el.deleteDialog.querySelector('[data-close].btn'));
});

el.deleteConfirm.addEventListener('click', async () => {
  closeModal(el.deleteDialog);
  const id = selectedId;
  const result = await window.mas.deleteRecording(id);
  if (result.error) {
    setActionStatus(`Ошибка удаления: ${result.error}`, true);
    return;
  }
  log(`Встреча ${id} в корзине`);
  toast('Встреча в корзине', 'ok', {
    label: 'Отменить',
    run: async () => {
      const restored = await window.mas.restoreRecording(id);
      if (restored.error) {
        toast(`Не удалось вернуть: ${restored.error}`, 'err');
        return;
      }
      await loadRecordings();
      await openRecording(id);
    },
  });
  selectedId = null;
  currentDetail = null;
  el.detail.hidden = true;
  el.detailEmpty.hidden = false;
  await loadRecordings();
  el.search.focus();
});

// --- Настройки ---

const LLM_PRESETS = {
  mai: { base: 'https://api-ai.mai.ru/v1', model: 'deepseek-v4.1-flash' },
  agentrouter: { base: 'https://agentrouter.org/v1', model: 'gpt-6.1-sol' },
};

function detectPreset(base) {
  for (const [key, preset] of Object.entries(LLM_PRESETS)) if (preset.base === base) return key;
  return '';
}

el.llmPreset.addEventListener('change', () => {
  const preset = LLM_PRESETS[el.llmPreset.value];
  if (!preset) return;
  el.llmBase.value = preset.base;
  el.llmModel.value = preset.model;
});

async function loadConfig() {
  settingsState = await window.mas.getConfig();
  return settingsState;
}

async function openSettings() {
  const config = await loadConfig();
  el.llmBase.value = config.settings.llmBaseUrl || '';
  el.llmModel.value = config.settings.llmModel || '';
  el.llmPreset.value = detectPreset(el.llmBase.value);
  el.llmKey.value = '';
  el.llmKey.placeholder = config.hasKeys.llm ? 'ключ сохранён — оставьте пустым' : 'ключ не задан';
  el.asrBase.value = config.settings.asrBaseUrl || '';
  el.asrKey.value = '';
  el.asrKey.placeholder = config.hasKeys.asr ? 'ключ сохранён — оставьте пустым' : 'обычно не нужен';
  el.autoStart.checked = config.settings.autoStart !== false;
  el.keepModel.checked = config.settings.keepModel !== false;
  el.liveTextFlag.checked = config.settings.liveText === true;
  el.settingsStatus.textContent = config.runtime
    ? `Заметки: ${config.runtime.llm.configured ? config.runtime.llm.model : 'ключ не задан'}`
    : 'Распознавание не отвечает: настройки применятся после перезапуска.';
  openModal(el.settings, el.llmPreset);
}

el.settingsOpen.addEventListener('click', openSettings);
el.emptySettings.addEventListener('click', openSettings);
el.settingsData.addEventListener('click', () => window.mas.openDataDir());
el.settingsExport.addEventListener('click', () => window.mas.openExportDir());

el.settingsSave.addEventListener('click', async () => {
  const patch = {
    llmBaseUrl: el.llmBase.value.trim(),
    llmModel: el.llmModel.value.trim(),
    asrBaseUrl: el.asrBase.value.trim(),
    autoStart: el.autoStart.checked,
    keepModel: el.keepModel.checked,
    liveText: el.liveTextFlag.checked,
  };
  if (patch.llmBaseUrl && !/^https?:\/\//i.test(patch.llmBaseUrl)) {
    el.settingsStatus.textContent = 'Адрес API должен начинаться с http:// или https://';
    el.llmBase.focus();
    return;
  }
  if (el.llmKey.value) patch.llmApiKey = el.llmKey.value;
  else if (settingsState?.hasKeys.llm) patch.llmApiKey = '***';
  if (el.asrKey.value) patch.asrApiKey = el.asrKey.value;
  else if (settingsState?.hasKeys.asr) patch.asrApiKey = '***';

  if (running) {
    el.settingsStatus.textContent = 'Идёт запись. Сохраните настройки после остановки: распознавание перезапускается.';
    return;
  }
  el.settingsSave.disabled = true;
  el.settingsStatus.textContent = 'Сохраняем и перезапускаем распознавание…';
  try {
    const saved = await window.mas.setConfig(patch);
    if (saved.error) {
      el.settingsStatus.textContent = `Ошибка: ${saved.error}`;
      return;
    }
    const info = await window.mas.sidecarRestart();
    renderSidecar(info);
    if (info.ready) {
      await loadModels();
      await loadConfig();
      closeModal(el.settings);
      toast('Настройки сохранены', 'ok');
    } else {
      el.settingsStatus.textContent = `Распознавание не запустилось: ${info.error || 'неизвестная ошибка'}`;
    }
  } finally {
    el.settingsSave.disabled = false;
  }
});

// --- Интеграции ---

async function openIntegrations() {
  el.integrationsStatus.textContent = '';
  const info = (await window.mas.apiInfo?.()) || {};
  el.apiUrl.textContent = info.url || 'распознавание не запущено';
  el.tokenPath.textContent = info.tokenPath || '—';
  el.audiosocketAddr.textContent = info.audiosocket || 'выключен';
  el.phoneQr.hidden = true;
  if (!el.phoneUrl.value) {
    const config = settingsState || (await loadConfig());
    el.phoneUrl.value = config?.settings?.phoneUrl || '';
  }
  openModal(el.integrations, el.copyUrl);
}

el.integrationsOpen.addEventListener('click', openIntegrations);
el.emptyIntegrations.addEventListener('click', openIntegrations);
el.copyUrl.addEventListener('click', async () => {
  const ok = await window.mas.copyText?.(el.apiUrl.textContent);
  el.integrationsStatus.textContent = ok ? 'Адрес скопирован' : 'Не удалось скопировать';
});
el.copyToken.addEventListener('click', async () => {
  const ok = await window.mas.copyToken?.();
  el.integrationsStatus.textContent = ok
    ? 'Токен скопирован. Не отправляйте его в чаты: он даёт полный доступ.'
    : 'Токена нет: запустите распознавание.';
});

el.phonePair.addEventListener('click', async () => {
  el.phonePair.disabled = true;
  el.integrationsStatus.textContent = 'Выпускаем ключ для телефона…';
  try {
    const result = await window.mas.pairPhone(el.phoneUrl.value.trim());
    if (result.error) {
      el.integrationsStatus.textContent = result.error;
      return;
    }
    el.phoneQrImage.src = result.image;
    el.phoneKeyId.textContent = result.keyId;
    el.phoneQr.hidden = false;
    el.integrationsStatus.textContent = `Откройте ${result.url} на телефоне через QR-код.`;
  } finally {
    el.phonePair.disabled = false;
  }
});

// --- Корзина (UX-17) ---

async function renderTrash() {
  const payload = await window.mas.listTrash();
  if (payload.error) {
    el.trashList.innerHTML = `<p class="hint-text">Корзина недоступна: ${escapeHtml(payload.error)}</p>`;
    return;
  }
  el.trashHint.textContent = `Удалённые встречи хранятся ${payload.trash_days || 30} дней, затем удаляются вместе с аудио.`;
  if (!payload.recordings.length) {
    el.trashList.innerHTML = '<p class="hint-text">Корзина пуста.</p>';
    return;
  }
  el.trashList.innerHTML = payload.recordings
    .map(
      (item) => `<div class="list-item" data-id="${escapeHtml(item.id)}">
        <div><div class="title">${escapeHtml(item.title || 'Без названия')}</div>
        <div class="sub">${escapeHtml(formatDate(item.started_at))} · удалена ${escapeHtml(formatDate(item.deleted_at))}</div></div>
        <div class="actions-inline">
          <button class="btn small" type="button" data-action="restore">Вернуть</button>
          <button class="btn small danger" type="button" data-action="purge">Удалить навсегда</button>
        </div>
      </div>`,
    )
    .join('');
}

el.trashOpen.addEventListener('click', async () => {
  await renderTrash();
  openModal(el.trash, el.trash.querySelector('.list-item button') || el.trash.querySelector('[data-close].btn'));
});

el.trashList.addEventListener('click', async (event) => {
  const button = event.target.closest('button[data-action]');
  if (!button) return;
  const id = button.closest('.list-item').dataset.id;
  if (button.dataset.action === 'restore') {
    const result = await window.mas.restoreRecording(id);
    if (result.error) toast(`Не удалось вернуть: ${result.error}`, 'err');
    else toast('Встреча возвращена', 'ok');
  } else {
    if (!window.confirm('Удалить встречу навсегда? Аудио и текст будут стёрты.')) return;
    const result = await window.mas.deletePermanent(id);
    if (result.error) toast(`Ошибка удаления: ${result.error}`, 'err');
  }
  await renderTrash();
  await loadRecordings();
});

// --- Справка (DOC-5) ---

async function showHelpPage(name) {
  const page = await window.mas.helpRead(name);
  el.helpContent.innerHTML = page.error ? `<p class="empty-note">${escapeHtml(page.error)}</p>` : renderMarkdown(page.text);
  for (const button of el.helpNav.querySelectorAll('button')) {
    if (button.dataset.doc === name) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  }
  el.helpContent.scrollTop = 0;
}

async function openHelp(name = 'README.md') {
  const pages = await window.mas.helpList();
  el.helpNav.innerHTML = pages
    .map((page) => `<button type="button" data-doc="${escapeHtml(page.name)}">${escapeHtml(page.title)}</button>`)
    .join('');
  await showHelpPage(pages.some((page) => page.name === name) ? name : pages[0]?.name || name);
  openModal(el.help, el.helpNav.querySelector('[aria-current="page"]') || el.helpContent);
}

el.helpOpen.addEventListener('click', () => openHelp());
el.helpNav.addEventListener('click', (event) => {
  const button = event.target.closest('button[data-doc]');
  if (button) showHelpPage(button.dataset.doc);
});
el.helpContent.addEventListener('click', (event) => {
  const link = event.target.closest('a[data-doc]');
  if (!link) return;
  event.preventDefault();
  showHelpPage(link.dataset.doc);
});
document.addEventListener('keydown', (event) => {
  if (event.key === 'F1') {
    event.preventDefault();
    openHelp();
  }
});

// --- Первый запуск (UX-20) ---

const ONBOARDED_KEY = 'mas.onboarded';
let onboardingStream = null;

function stopOnboardingMic() {
  if (onboardingStream) for (const track of onboardingStream.getTracks()) track.stop();
  onboardingStream = null;
}

el.onboardingMic.addEventListener('click', async () => {
  stopOnboardingMic();
  try {
    onboardingStream = await getMicStream();
    const ctx = new AudioContext();
    const source = ctx.createMediaStreamSource(onboardingStream);
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 2048;
    source.connect(analyser);
    const data = new Float32Array(analyser.fftSize);
    let peak = 0;
    const started = performance.now();
    const tick = () => {
      if (!onboardingStream) {
        ctx.close();
        return;
      }
      analyser.getFloatTimeDomainData(data);
      const level = Math.min(100, Math.round(rms(data) * 400));
      peak = Math.max(peak, level);
      el.onboardingLevel.style.width = `${level}%`;
      el.onboardingLevel.parentElement.setAttribute('aria-valuenow', String(level));
      if (performance.now() - started > 1500) {
        el.onboardingMicStatus.textContent = peak > 8 ? 'Микрофон слышит вас.' : 'Звука почти нет: проверьте микрофон в настройках Windows.';
      }
      requestAnimationFrame(tick);
    };
    el.onboardingMicStatus.textContent = 'Слушаем…';
    tick();
  } catch (error) {
    el.onboardingMicStatus.textContent = `Нет доступа к микрофону: ${error.message}`;
  }
});

function finishOnboarding() {
  stopOnboardingMic();
  try {
    localStorage.setItem(ONBOARDED_KEY, '1');
  } catch {
    // Хранилище недоступно: окно покажется при следующем запуске.
  }
}

el.onboardingDone.addEventListener('click', () => {
  finishOnboarding();
  closeModal(el.onboarding);
});
el.onboardingSettings.addEventListener('click', () => {
  finishOnboarding();
  closeModal(el.onboarding);
  openSettings();
});
el.onboardingHelp.addEventListener('click', () => {
  finishOnboarding();
  closeModal(el.onboarding);
  openHelp();
});
el.onboarding.addEventListener('click', (event) => {
  if (event.target === el.onboarding || event.target.closest('[data-close]')) finishOnboarding();
});

function maybeOnboard() {
  let seen = '1';
  try {
    seen = localStorage.getItem(ONBOARDED_KEY);
  } catch {
    seen = '1';
  }
  if (!seen) openModal(el.onboarding, el.onboardingMic);
}

// --- Диагностика ---

el.diagOpen.addEventListener('click', () => openModal(el.diag, el.log));
el.openLog.addEventListener('click', () => window.mas.openLog?.());

// --- События ---

el.start.addEventListener('click', toggleRecording);
el.emptyStart.addEventListener('click', () => start());
el.stop.addEventListener('click', stop);
el.model.addEventListener('change', updateModelHint);
el.reloadModels.addEventListener('click', loadModels);
el.refresh.addEventListener('click', () => loadRecordings());
el.openData.addEventListener('click', () => window.mas.openDataDir());

let searchTimer = null;
el.search.addEventListener('input', () => {
  if (searchTimer) clearTimeout(searchTimer);
  searchTimer = setTimeout(() => loadRecordings(), 250);
});
el.search.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && el.search.value) {
    el.search.value = '';
    loadRecordings();
  } else if (event.key === 'ArrowDown') {
    const first = el.recordings.querySelector('.session');
    if (first) {
      event.preventDefault();
      first.focus();
    }
  }
});

window.mas.onToggle(toggleRecording);

window.mas.onSidecarStatus((info) => {
  renderSidecar(info);
  if (info.ready) {
    loadModels();
    loadConfig();
    loadRecordings();
  }
});

window.mas.onAutoTest(async (options = {}) => {
  autoTesting = true;
  const seconds = Number(el.seconds.value) || 10;
  await waitModels();
  if (options.model) {
    el.model.value = options.model;
    updateModelHint();
    log(`Автотест: модель ${options.model}`);
  }
  log(`Автотест: ${seconds} с`);
  await start();
  autoStopId = setTimeout(async () => {
    await stop();
    log('Автотест завершён');
  }, seconds * 1000);
});

// --- Старт ---

(async () => {
  // Без обработчиков IPC (тест интерфейса, сбой main) окно обязано остаться живым.
  let status = { ready: false, error: 'sidecar:status недоступен' };
  try {
    status = await window.mas.sidecarStatus();
  } catch (error) {
    log(`Статус sidecar недоступен: ${error.message}`);
  }
  renderSidecar(status);
  try {
    await listMics();
  } catch (error) {
    log(`Список микрофонов недоступен: ${error.message}`);
  }
  if (status.ready) {
    await loadModels();
    await loadRecordings();
    await loadConfig();
  } else {
    el.recordings.innerHTML = '<p class="empty-list">Распознавание запускается. Запись уже работает.</p>';
    log('Sidecar не готов. Модели и расшифровка недоступны, запись WAV работает.');
  }
  // Автотест не должен упираться в окно первого запуска.
  setTimeout(() => {
    if (!autoTesting && !running) maybeOnboard();
  }, 300);
})();
