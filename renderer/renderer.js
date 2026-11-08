/**
 * Интерфейс MAS.
 *
 * Захват двух каналов на общем AudioContext (ADR 0004), отправка кадров в
 * sidecar, выбор модели из общего списка: локальные и облачные.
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
  transcript: document.getElementById('transcript'),
  transcriptStatus: document.getElementById('transcript-status'),
  recordings: document.getElementById('recordings'),
  search: document.getElementById('search'),
  sidecarBadge: document.getElementById('sidecar-badge'),
  log: document.getElementById('log'),
};

let running = false;
let startedAt = 0;
let timerId = null;
let autoStopId = null;
const channels = {};
let modelsById = new Map();

/**
 * Ждёт загрузки списка моделей. Опрос по факту надёжнее промиса: sidecar
 * может подняться позже окна, и тогда список загружается вторым заходом.
 */
async function waitModels(timeoutMs = 25000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (modelsById.size) return true;
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  return modelsById.size > 0;
}

/**
 * Один AudioContext на оба канала — ADR 0004.
 * С отдельными контекстами рассинхрон был 210 мс.
 */
let sharedCtx = null;

function getContext() {
  if (!sharedCtx || sharedCtx.state === 'closed') {
    sharedCtx = new AudioContext({ sampleRate: SAMPLE_RATE });
  }
  return sharedCtx;
}

function log(message) {
  const line = `${new Date().toLocaleTimeString('ru-RU')}  ${message}`;
  el.log.textContent = `${line}\n${el.log.textContent}`.slice(0, 12000);
}

function setInfo(channel, text) {
  if (channel === 'mic') el.micInfo.textContent = text;
  else el.systemInfo.textContent = text;
}

function setLevel(channel, value) {
  const bar = channel === 'mic' ? el.micLevel : el.systemLevel;
  bar.style.width = `${Math.min(100, Math.round(value * 100))}%`;
}

// --- Модели ---

function formatSize(mb) {
  if (!mb) return '';
  return mb >= 1024 ? `${(mb / 1024).toFixed(1)} ГБ` : `${mb} МБ`;
}

/**
 * Строит выпадающий список: две группы, локальные и облачные.
 * Недоступные модели не скрываем — помечаем причиной.
 */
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
    const items = payload.models.filter((m) => m.kind === group.kind);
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
      if (!model.available) {
        option.title = model.unavailable_reason || 'недоступна';
      }
      optgroup.appendChild(option);
    }
    el.model.appendChild(optgroup);
  }

  if (payload.default) el.model.value = payload.default;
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
  const local = payload.models ? payload.models.filter((m) => m.kind === 'local').length : 0;
  const api = payload.models ? payload.models.filter((m) => m.kind === 'api').length : 0;
  log(`Модели: ${local} локальных, ${api} облачных`);
}

// --- Sidecar ---

function renderSidecar(info) {
  if (info.ready) {
    el.sidecarBadge.textContent = `sidecar: работает, порт ${info.port}`;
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
    window.mas.chunk(channel, pcm.buffer, performance.now());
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
    const mics = devices.filter((d) => d.kind === 'audioinput');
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
    el.timer.textContent = `${((performance.now() - startedAt) / 1000).toFixed(1)} с`;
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
    modelId: el.model.value || 'small',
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
  startTimer();
}

function renderTranscript(segments) {
  if (!segments || !segments.length) {
    el.transcript.innerHTML = '<p class="empty">Речь не распознана.</p>';
    return;
  }
  const rows = segments.map((segment) => {
    const who = segment.channel === 'mic' ? 'Вы' : 'Собеседник';
    const time = `${Math.floor(segment.start / 60)}:${String(Math.floor(segment.start % 60)).padStart(2, '0')}`;
    return `<div class="segment ${segment.channel}">
      <span class="who">${who}</span>
      <span class="time">${time}</span>
      <span class="text">${escapeHtml(segment.text)}</span>
    </div>`;
  });
  el.transcript.innerHTML = rows.join('');
}

function escapeHtml(text) {
  return String(text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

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

  el.transcriptStatus.textContent = 'расшифровка…';
  const result = await window.mas.stop();

  for (const [name, data] of Object.entries(result.channels)) {
    const drift = data.wallSeconds ? data.seconds - data.wallSeconds : 0;
    log(
      `${name}: ${data.seconds.toFixed(2)} с, ${data.chunks} кадров, ` +
        `дрейф ${(drift * 1000).toFixed(0)} мс`,
    );
    setInfo(name, `${data.seconds.toFixed(2)} с · ${(data.bytes / 1024).toFixed(0)} КБ`);
  }

  if (result.transcriptionError) {
    el.transcriptStatus.textContent = 'ошибка';
    log(`Ошибка расшифровки: ${result.transcriptionError}`);
    el.transcript.innerHTML = `<p class="empty">${escapeHtml(result.transcriptionError)}</p>`;
  } else if (result.transcription) {
    const t = result.transcription;
    if (t.status === 'done') {
      el.transcriptStatus.textContent = `${t.segments.length} сегментов`;
      renderTranscript(t.segments);
      log(`Расшифровка готова: ${t.segments.length} сегментов`);
    } else {
      el.transcriptStatus.textContent = t.status;
      el.transcript.innerHTML = `<p class="empty">${escapeHtml(t.error || 'Расшифровка не выполнена')}</p>`;
      log(`Расшифровка: ${t.status} — ${t.error || ''}`);
    }
  } else {
    el.transcriptStatus.textContent = '';
  }

  await loadRecordings();
  el.start.disabled = false;
}

// --- Встречи ---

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
        (item) => `<div class="recording">
          <div class="rec-title">${escapeHtml(item.title || 'без названия')}</div>
          <div class="rec-meta">${item.channel === 'mic' ? 'Вы' : 'Собеседник'} · ${item.start.toFixed(1)} с</div>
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
    .map((item) => {
      const date = new Date(item.started_at * 1000).toLocaleString('ru-RU');
      const status = item.status === 'done' ? '' : ` · ${item.status}`;
      return `<div class="recording" data-id="${item.id}">
        <div class="rec-title">${escapeHtml(item.title || 'без названия')}</div>
        <div class="rec-meta">${date} · ${item.duration.toFixed(1)} с · ${escapeHtml(item.model_id)}${status}</div>
      </div>`;
    })
    .join('');
}

// --- События ---

el.start.addEventListener('click', start);
el.stop.addEventListener('click', stop);
el.model.addEventListener('change', updateModelHint);
el.reloadModels.addEventListener('click', loadModels);

let searchTimer = null;
el.search.addEventListener('input', () => {
  if (searchTimer) clearTimeout(searchTimer);
  searchTimer = setTimeout(() => loadRecordings(el.search.value.trim()), 300);
});

window.mas.onSidecarStatus((info) => {
  renderSidecar(info);
  if (info.ready) loadModels();
});

window.mas.onAutoTest(async (options = {}) => {
  const seconds = Number(el.seconds.value) || 10;
  // Ждём список моделей: иначе выбранная модель не применится.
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
  if (status.ready) {
    await loadModels();
    await loadRecordings();
  } else {
    log('Sidecar не готов. Модели и расшифровка недоступны, запись WAV работает.');
  }
})();
