/**
 * Интерфейс MAS.
 *
 * Захват двух каналов на общем AudioContext (ADR 0004), отправка кадров в
 * sidecar, выбор модели из общего списка, заметки, список встреч, экспорт.
 */

const SAMPLE_RATE = 48000;
const FRAME_MS = 100;
const FRAME_SAMPLES = (SAMPLE_RATE * FRAME_MS) / 1000;

const el = {
  model: document.getElementById('model'),
  modelHint: document.getElementById('model-hint'),
  reloadModels: document.getElementById('reload-models'),
  title: document.getElementById('title'),
  micDevice: document.getElementById('mic-device'),
  start: document.getElementById('start'),
  stop: document.getElementById('stop'),
  timer: document.getElementById('timer'),
  seconds: document.getElementById('seconds'),
  micLevel: document.getElementById('mic-level'),
  systemLevel: document.getElementById('system-level'),
  micInfo: document.getElementById('mic-info'),
  systemInfo: document.getElementById('system-info'),
  recBanner: document.getElementById('rec-banner'),
  recTime: document.getElementById('rec-time'),
  recordings: document.getElementById('recordings'),
  search: document.getElementById('search'),
  sidecarBadge: document.getElementById('sidecar-badge'),
  log: document.getElementById('log'),
  refresh: document.getElementById('refresh'),
  openData: document.getElementById('open-data'),

  detailEmpty: document.getElementById('detail-empty'),
  detail: document.getElementById('detail'),
  detailTitle: document.getElementById('detail-title'),
  detailMeta: document.getElementById('detail-meta'),
  rename: document.getElementById('rename'),
  note: document.getElementById('note'),
  transcript: document.getElementById('transcript'),
  actionStatus: document.getElementById('action-status'),
  noteGenerate: document.getElementById('note-generate'),
  retranscribe: document.getElementById('retranscribe'),
  export: document.getElementById('export'),
  delete: document.getElementById('delete'),

  settingsOpen: document.getElementById('settings-open'),
  settings: document.getElementById('settings'),
  settingsForm: document.getElementById('settings-form'),
  settingsStatus: document.getElementById('settings-status'),
  settingsSave: document.getElementById('settings-save'),
  settingsCancel: document.getElementById('settings-cancel'),
  settingsData: document.getElementById('settings-data'),
  settingsExport: document.getElementById('settings-export'),
  llmPreset: document.getElementById('llm-preset'),
  llmBase: document.getElementById('llm-base'),
  llmModel: document.getElementById('llm-model'),
  llmKey: document.getElementById('llm-key'),
  asrBase: document.getElementById('asr-base'),
  asrKey: document.getElementById('asr-key'),
  autoStart: document.getElementById('auto-start'),
  keepModel: document.getElementById('keep-model'),
};

let running = false;
let startedAt = 0;
let timerId = null;
let autoStopId = null;
const channels = {};
let modelsById = new Map();
// Модель по умолчанию приходит от sidecar. Значение ниже — запасное.
let defaultModelId = 'gigaam-v3-e2e-ctc';
let selectedId = null;
let currentDetail = null;
let settingsState = null;
let actionBusy = false;
const watching = new Set();

const STATUS_LABELS = {
  recording: 'запись',
  processing: 'в обработке',
  transcribing: 'расшифровка',
  done: 'готово',
  failed: 'ошибка',
};

function statusLabel(status) {
  return STATUS_LABELS[status] || status || '';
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

/** Один AudioContext на оба канала — ADR 0004. */
let sharedCtx = null;

function getContext() {
  if (!sharedCtx || sharedCtx.state === 'closed') {
    sharedCtx = new AudioContext({ sampleRate: SAMPLE_RATE });
  }
  return sharedCtx;
}

function log(message) {
  const line = `${new Date().toLocaleTimeString('ru-RU')}  ${message}`;
  el.log.textContent = `${line}\n${el.log.textContent}`.slice(0, 16000);
}

function setInfo(channel, text) {
  if (channel === 'mic') el.micInfo.textContent = text;
  else el.systemInfo.textContent = text;
}

function setLevel(channel, value) {
  const bar = channel === 'mic' ? el.micLevel : el.systemLevel;
  bar.style.width = `${Math.min(100, Math.round(value * 100))}%`;
}

function escapeHtml(text) {
  return String(text)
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
  return hours ? `${hours}:${pad(minutes)}:${pad(secs)}` : `${minutes}:${pad(secs)}`;
}

// --- Модели ---

function formatSize(mb) {
  if (!mb) return '';
  return mb >= 1024 ? `${(mb / 1024).toFixed(1)} ГБ` : `${mb} МБ`;
}

function renderModels(payload) {
  el.model.innerHTML = '';
  modelsById = new Map();

  if (payload.error) {
    const option = document.createElement('option');
    option.textContent = 'sidecar недоступен';
    el.model.appendChild(option);
    el.modelHint.textContent = payload.error;
    return;
  }

  const groups = [
    { label: 'Локальные (без сети, без ключа)', kind: 'local' },
    { label: 'Облачные (нужен ключ и сеть)', kind: 'api' },
  ];

  for (const group of groups) {
    const items = payload.models.filter((model) => model.kind === group.kind);
    if (!items.length) continue;

    const optgroup = document.createElement('optgroup');
    optgroup.label = group.label;

    for (const model of items) {
      modelsById.set(model.id, model);
      const option = document.createElement('option');
      option.value = model.id;

      const parts = [model.label];
      if (model.size_mb) parts.push(formatSize(model.size_mb));
      if (!model.available) parts.push('— недоступна');
      option.textContent = parts.join(' · ');
      if (!model.available) option.title = model.unavailable_reason || 'недоступна';
      optgroup.appendChild(option);
    }
    el.model.appendChild(optgroup);
  }

  if (payload.default) {
    el.model.value = payload.default;
    defaultModelId = payload.default;
  }
  updateModelHint();
}

function updateModelHint() {
  const model = modelsById.get(el.model.value);
  if (!model) {
    el.modelHint.textContent = '';
    return;
  }
  const parts = [model.description];
  if (model.notes) parts.push(model.notes);
  if (!model.available) parts.push(`Недоступна: ${model.unavailable_reason}`);
  if (model.kind === 'api') parts.push('Данные уйдут на внешний сервер.');
  el.modelHint.textContent = parts.join(' ');
  el.modelHint.classList.toggle('warn', !model.available);
}

async function loadModels() {
  el.model.innerHTML = '<option value="">загрузка…</option>';
  const payload = await window.mas.listModels();
  renderModels(payload);
  const local = payload.models ? payload.models.filter((model) => model.kind === 'local').length : 0;
  const api = payload.models ? payload.models.filter((model) => model.kind === 'api').length : 0;
  log(`Модели: ${local} локальных, ${api} облачных`);
}

// --- Sidecar ---

function renderSidecar(info) {
  if (info.ready) {
    const protocol = info.protocol ? `, протокол ${info.protocol}` : '';
    el.sidecarBadge.textContent = `sidecar: работает, порт ${info.port}${protocol}`;
    el.sidecarBadge.className = 'badge ok';
  } else {
    el.sidecarBadge.textContent = 'sidecar: не работает';
    el.sidecarBadge.className = 'badge bad';
    if (info.error) log(`Sidecar: ${info.error}`);
  }
}

// --- Захват ---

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
  timerId = setInterval(() => {
    const text = `${((performance.now() - startedAt) / 1000).toFixed(1)} с`;
    el.timer.textContent = text;
    el.recTime.textContent = text;
  }, 100);
}

function stopTimer() {
  if (timerId) clearInterval(timerId);
  timerId = null;
}

async function start() {
  if (running) return;
  el.start.disabled = true;
  log('Запуск захвата');

  let micStream = null;
  let systemStream = null;

  try {
    micStream = await getMicStream();
    log(`Микрофон: ${micStream.getAudioTracks()[0]?.label || 'без имени'}`);
    await listMics();
  } catch (error) {
    log(`ОШИБКА микрофона: ${error.message}`);
    setInfo('mic', 'недоступен');
  }

  try {
    systemStream = await getSystemStream();
    const track = systemStream.getAudioTracks()[0];
    if (!track) {
      log('ОШИБКА: системный поток без звуковой дорожки');
      setInfo('system', 'нет звуковой дорожки');
      systemStream = null;
    } else {
      log(`Системный звук: ${track.label || 'без имени'}`);
    }
  } catch (error) {
    log(`ОШИБКА системного звука: ${error.message}`);
    setInfo('system', 'недоступен');
  }

  const info = await window.mas.start({
    sampleRate: SAMPLE_RATE,
    modelId: el.model.value || defaultModelId,
    title: el.title.value || '',
  });

  if (info.sidecarError) {
    log(`Sidecar недоступен, пишем только WAV: ${info.sidecarError}`);
  } else {
    log(`Запись ${info.recordingId} создана в sidecar`);
  }

  const ctx = getContext();
  if (ctx.state === 'suspended') await ctx.resume();

  if (micStream) attach(micStream, 'mic');
  if (systemStream) attach(systemStream, 'system');

  running = true;
  el.stop.disabled = false;
  el.recBanner.hidden = false;
  window.mas.setRecordingState(true);
  startTimer();
}

function renderTranscript(segments) {
  if (!segments || !segments.length) {
    el.transcript.innerHTML = '<p class="empty">Речь не распознана.</p>';
    return;
  }
  el.transcript.innerHTML = segments
    .map((segment) => {
      const who = segment.channel === 'mic' ? 'Вы' : 'Собеседник';
      return `<div class="segment ${segment.channel}">
        <span class="who">${who}</span>
        <span class="time">${formatDuration(segment.start)}</span>
        <span class="text">${escapeHtml(segment.text)}</span>
      </div>`;
    })
    .join('');
}

// --- Markdown ---

function inlineMarkdown(text) {
  return escapeHtml(text)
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
    const rows = table.rows.filter(
      (cells) => !cells.every((cell) => /^:?-{2,}:?$/.test(cell.replace(/\s/g, ''))),
    );
    if (!rows.length) {
      table = null;
      return;
    }
    const head = rows[0];
    const body = rows.slice(1);
    out.push(
      `<table><thead><tr>${head.map((cell) => `<th>${inlineMarkdown(cell)}</th>`).join('')}</tr></thead>` +
        `<tbody>${body
          .map((cells) => `<tr>${cells.map((cell) => `<td>${inlineMarkdown(cell)}</td>`).join('')}</tr>`)
          .join('')}</tbody></table>`,
    );
    table = null;
  };
  const flushAll = () => {
    flushList();
    flushTable();
  };

  for (const line of lines) {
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

// --- Остановка ---

async function stop() {
  if (!running) return;
  running = false;
  el.stop.disabled = true;
  stopTimer();
  if (autoStopId) clearTimeout(autoStopId);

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

  el.recBanner.hidden = true;
  window.mas.setRecordingState(false);
  el.actionStatus.textContent = 'остановка…';

  const result = await window.mas.stop();

  for (const [name, data] of Object.entries(result.channels)) {
    const drift = data.wallSeconds ? data.seconds - data.wallSeconds : 0;
    log(
      `${name}: ${data.seconds.toFixed(2)} с, ${data.chunks} кадров, ` +
        `дрейф ${(drift * 1000).toFixed(0)} мс`,
    );
    setInfo(name, `${data.seconds.toFixed(2)} с · ${(data.bytes / 1024).toFixed(0)} КБ`);
  }

  let statusText = '';
  if (result.transcriptionError) {
    log(`Ошибка расшифровки: ${result.transcriptionError}`);
    statusText = `Ошибка расшифровки: ${result.transcriptionError}`;
  } else if (result.transcription) {
    const transcription = result.transcription;
    if (transcription.status === 'processing' || transcription.status === 'transcribing') {
      log('Расшифровка и заметки выполняются в фоне');
      statusText = 'Расшифровка и заметки выполняются в фоне';
    } else if (transcription.status === 'done') {
      log(`Расшифровка готова: ${transcription.segments.length} сегментов`);
      if (transcription.note_error) log(`Заметки не собраны: ${transcription.note_error}`);
      statusText = 'Расшифровка готова';
    } else {
      log(`Расшифровка: ${transcription.status} — ${transcription.error || ''}`);
      statusText = `Расшифровка: ${statusLabel(transcription.status)}`;
    }
  }

  await loadRecordings();
  if (result.recordingId) {
    await openRecording(result.recordingId);
    if (result.transcription?.status === 'processing' || result.transcription?.status === 'transcribing') {
      watchProcessing(result.recordingId);
    }
  }
  el.actionStatus.textContent = statusText;
  el.start.disabled = false;
}

/** Ждёт завершения фоновой обработки и обновляет карточку встречи. */
async function watchProcessing(id) {
  if (watching.has(id)) return;
  watching.add(id);
  try {
    for (let tick = 0; tick < 3600; tick += 1) {
      await new Promise((resolve) => setTimeout(resolve, 2000));
      const detail = await window.mas.getRecording(id);
      if (detail.error) {
        log(`Не удалось получить состояние встречи: ${detail.error}`);
        return;
      }
      if (detail.status === 'done' || detail.status === 'failed') {
        if (selectedId === id) {
          renderDetail(detail);
          el.actionStatus.textContent =
            detail.status === 'done'
              ? detail.note
                ? 'Расшифровка и заметки готовы'
                : 'Расшифровка готова, заметки не собраны'
              : `Ошибка: ${detail.error || 'неизвестная'}`;
        }
        log(
          detail.status === 'done'
            ? `Фоновая обработка завершена: ${detail.segments.length} сегментов`
            : `Фоновая обработка не удалась: ${detail.error || 'неизвестная ошибка'}`,
        );
        await loadRecordings(el.search.value.trim());
        return;
      }
      if (tick % 5 === 0) await loadRecordings(el.search.value.trim());
      if (tick % 15 === 0) {
        log(`Обработка встречи: ${statusLabel(detail.status)}`);
      }
    }
  } finally {
    watching.delete(id);
  }
}

// --- Встречи ---

function recordingMeta(item) {
  const date = new Date(item.started_at * 1000).toLocaleString('ru-RU');
  const status = item.status === 'done' ? '' : ` · ${statusLabel(item.status)}`;
  const note = item.has_note ? ' · есть заметки' : '';
  return `${date} · ${formatDuration(item.duration)} · ${item.model_id || 'модель не указана'}${status}${note}`;
}

async function loadRecordings(query = '') {
  if (query) {
    const found = await window.mas.search(query);
    if (found.error) {
      el.recordings.innerHTML = `<p class="empty">${escapeHtml(found.error)}</p>`;
      return;
    }
    if (!found.results.length) {
      el.recordings.innerHTML = '<p class="empty">Ничего не найдено.</p>';
      return;
    }
    el.recordings.innerHTML = found.results
      .map(
        (item) => `<div class="recording search-hit" data-id="${item.recording_id}">
          <div class="rec-title">${escapeHtml(item.title || 'без названия')}</div>
          <div class="rec-meta">${item.channel === 'mic' ? 'Вы' : 'Собеседник'} · ${formatDuration(item.start)}</div>
          <div class="rec-text">${escapeHtml(item.text)}</div>
        </div>`,
      )
      .join('');
    return;
  }

  const payload = await window.mas.listRecordings();
  if (payload.error) {
    el.recordings.innerHTML = `<p class="empty">${escapeHtml(payload.error)}</p>`;
    return;
  }
  if (!payload.recordings.length) {
    el.recordings.innerHTML = '<p class="empty">Записей пока нет.</p>';
    return;
  }
  el.recordings.innerHTML = payload.recordings
    .map(
      (item) => `<div class="recording${item.id === selectedId ? ' selected' : ''}" data-id="${item.id}">
        <div class="rec-title">${escapeHtml(item.title || 'без названия')}</div>
        <div class="rec-meta">${escapeHtml(recordingMeta(item))}</div>
      </div>`,
    )
    .join('');
}

function setActionsDisabled(value) {
  for (const button of [el.noteGenerate, el.retranscribe, el.export, el.delete, el.rename]) {
    button.disabled = value;
  }
}

function renderDetail(detail) {
  currentDetail = detail;
  selectedId = detail.id;
  el.detailEmpty.hidden = true;
  el.detail.hidden = false;

  el.detailTitle.value = detail.title || '';
  const date = new Date(detail.started_at * 1000).toLocaleString('ru-RU');
  el.detailMeta.textContent =
    `${date} · ${formatDuration(detail.duration)} · ${detail.model_id || 'модель не указана'}` +
    ` · ${statusLabel(detail.status)}` +
    (detail.error ? ` · ${detail.error}` : '') +
    (detail.has_audio ? ' · аудио сохранено' : ' · аудио нет');

  if (detail.note) {
    el.note.innerHTML = renderMarkdown(detail.note);
  } else {
    el.note.innerHTML = '<p class="empty">Заметок нет. Нажмите «Собрать заметки».</p>';
  }
  renderTranscript(detail.segments);
  el.actionStatus.textContent = '';
}

async function openRecording(id) {
  const detail = await window.mas.getRecording(id);
  if (detail.error) {
    log(`Не удалось открыть встречу: ${detail.error}`);
    return;
  }
  renderDetail(detail);
  await loadRecordings();
}

el.recordings.addEventListener('click', (event) => {
  const item = event.target.closest('.recording[data-id]');
  if (item) openRecording(item.dataset.id);
});

// --- Действия с встречей ---

async function runAction(label, action) {
  if (actionBusy) return;
  actionBusy = true;
  setActionsDisabled(true);
  el.actionStatus.textContent = label;
  try {
    await action();
  } catch (error) {
    el.actionStatus.textContent = `Ошибка: ${error.message}`;
    log(`${label}: ${error.message}`);
  } finally {
    actionBusy = false;
    setActionsDisabled(false);
  }
}

el.noteGenerate.addEventListener('click', () =>
  runAction('LLM собирает заметки…', async () => {
    const result = await window.mas.generateNote(selectedId);
    if (result.error) throw new Error(result.error);
    el.note.innerHTML = renderMarkdown(result.note);
    el.actionStatus.textContent = `Заметки собраны моделью ${result.model}`;
    log(`Заметки собраны: ${result.model}`);
    await loadRecordings();
  }),
);

el.retranscribe.addEventListener('click', () =>
  runAction('Повторная расшифровка…', async () => {
    const result = await window.mas.retranscribe(selectedId, el.model.value);
    if (result.error) throw new Error(result.error);
    const detail = await window.mas.getRecording(selectedId);
    if (!detail.error) renderDetail(detail);
    el.actionStatus.textContent = `Расшифровано заново: ${result.segments.length} сегментов`;
    log(`Повторная расшифровка: ${result.segments.length} сегментов`);
    await loadRecordings();
  }),
);

el.export.addEventListener('click', async () => {
  const result = await window.mas.exportRecording(selectedId);
  if (result.error) {
    el.actionStatus.textContent = `Ошибка экспорта: ${result.error}`;
    return;
  }
  if (result.canceled) return;
  el.actionStatus.textContent = `Экспортировано: ${result.path}`;
  log(`Экспорт: ${result.path}`);
});

el.rename.addEventListener('click', () =>
  runAction('Сохранение названия…', async () => {
    const result = await window.mas.renameRecording(selectedId, el.detailTitle.value);
    if (result.error) throw new Error(result.error);
    el.actionStatus.textContent = 'Название сохранено';
    await loadRecordings();
  }),
);

el.delete.addEventListener('click', async () => {
  if (!window.confirm('Удалить встречу, расшифровку и заметки? Аудио будет удалено.')) return;
  const result = await window.mas.deleteRecording(selectedId);
  if (result.error) {
    el.actionStatus.textContent = `Ошибка удаления: ${result.error}`;
    return;
  }
  log(`Удалена встреча ${selectedId}`);
  selectedId = null;
  currentDetail = null;
  el.detail.hidden = true;
  el.detailEmpty.hidden = false;
  await loadRecordings();
});

// --- Настройки ---

const LLM_PRESETS = {
  mai: { base: 'https://api-ai.mai.ru/v1', model: 'deepseek-v4.1-flash' },
  agentrouter: { base: 'https://agentrouter.org/v1', model: 'gpt-6.1-sol' },
};

function detectPreset(base) {
  for (const [key, preset] of Object.entries(LLM_PRESETS)) {
    if (preset.base === base) return key;
  }
  return '';
}

el.llmPreset.addEventListener('change', () => {
  const preset = LLM_PRESETS[el.llmPreset.value];
  if (!preset) return;
  el.llmBase.value = preset.base;
  el.llmModel.value = preset.model;
});

async function loadConfig() {
  const config = await window.mas.getConfig();
  settingsState = config;
  return config;
}

el.settingsOpen.addEventListener('click', async () => {
  const config = await loadConfig();
  el.llmBase.value = config.settings.llmBaseUrl || '';
  el.llmModel.value = config.settings.llmModel || '';
  el.llmPreset.value = detectPreset(el.llmBase.value);
  el.llmKey.value = '';
  el.llmKey.placeholder = config.hasKeys.llm ? 'ключ сохранён (оставьте пустым)' : 'ключ не задан';
  el.asrBase.value = config.settings.asrBaseUrl || '';
  el.asrKey.value = '';
  el.asrKey.placeholder = config.hasKeys.asr ? 'ключ сохранён (оставьте пустым)' : 'обычно не нужен';
  el.autoStart.checked = config.settings.autoStart !== false;
  el.keepModel.checked = config.settings.keepModel !== false;
  el.settingsStatus.textContent = config.runtime
    ? `LLM: ${config.runtime.llm.configured ? config.runtime.llm.model : 'ключ не задан'} · данные: ${config.dataDir}`
    : 'sidecar недоступен';
  el.settings.showModal();
});

el.settingsCancel.addEventListener('click', () => el.settings.close());
el.settingsData.addEventListener('click', () => window.mas.openDataDir());
el.settingsExport.addEventListener('click', () => window.mas.openExportDir());

el.settingsSave.addEventListener('click', async () => {
  const patch = {
    llmBaseUrl: el.llmBase.value,
    llmModel: el.llmModel.value,
    asrBaseUrl: el.asrBase.value,
    autoStart: el.autoStart.checked,
    keepModel: el.keepModel.checked,
  };
  if (el.llmKey.value) patch.llmApiKey = el.llmKey.value;
  else if (settingsState?.hasKeys.llm) patch.llmApiKey = '***';
  if (el.asrKey.value) patch.asrApiKey = el.asrKey.value;
  else if (settingsState?.hasKeys.asr) patch.asrApiKey = '***';

  el.settingsStatus.textContent = 'Сохранение и перезапуск sidecar…';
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
    el.settingsStatus.textContent = 'Сохранено. Sidecar перезапущен.';
    setTimeout(() => el.settings.close(), 800);
  } else {
    el.settingsStatus.textContent = `Sidecar не стартовал: ${info.error || 'неизвестная ошибка'}`;
  }
});

// --- События ---

el.start.addEventListener('click', start);
el.stop.addEventListener('click', stop);
el.model.addEventListener('change', updateModelHint);
el.reloadModels.addEventListener('click', loadModels);
el.refresh.addEventListener('click', () => loadRecordings(el.search.value.trim()));
el.openData.addEventListener('click', () => window.mas.openDataDir());

let searchTimer = null;
el.search.addEventListener('input', () => {
  if (searchTimer) clearTimeout(searchTimer);
  searchTimer = setTimeout(() => loadRecordings(el.search.value.trim()), 300);
});

window.mas.onToggle(() => {
  if (running) stop();
  else start();
});

window.mas.onSidecarStatus((info) => {
  renderSidecar(info);
  if (info.ready) {
    loadModels();
    loadConfig();
  }
});

window.mas.onAutoTest(async (options = {}) => {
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
  const status = await window.mas.sidecarStatus();
  renderSidecar(status);
  await listMics();
  if (status.ready) {
    await loadModels();
    await loadRecordings();
    await loadConfig();
  } else {
    log('Sidecar не готов. Модели и расшифровка недоступны, запись WAV работает.');
  }
})();
