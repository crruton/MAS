/*
 * PWA-РєР»РёРµРЅС‚ MAS.
 *
 * Р Р°Р±РѕС‚Р°РµС‚ РЅР° С‚РѕРј Р¶Рµ Р°РґСЂРµСЃРµ, С‡С‚Рѕ Рё sidecar: СЃС‚СЂР°РЅРёС†Сѓ РѕС‚РґР°С‘С‚ СЃР°Рј API.
 * Р—Р°РїРёСЃСЊ РёРґС‘С‚ С‡РµСЂРµР· getUserMedia, Р·РІСѓРє РїРµСЂРµРІРѕРґРёС‚СЃСЏ РІ WAV PCM16 16 РєР“С†
 * Рё СѓС…РѕРґРёС‚ РІ POST /api/v1/transcribe СЃ Bearer-С‚РѕРєРµРЅРѕРј.
 *
 * РўРѕРєРµРЅ С…СЂР°РЅРёС‚СЃСЏ РІ localStorage СЌС‚РѕРіРѕ Р±СЂР°СѓР·РµСЂР° Рё РЅРµ СѓС…РѕРґРёС‚ РЅРёРєСѓРґР°,
 * РєСЂРѕРјРµ СЃР°РјРѕРіРѕ MAS.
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

/* ---------- РЎРѕСЃС‚РѕСЏРЅРёРµ ---------- */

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

/* ---------- РўРѕРєРµРЅ Рё СЃРІСЏР·СЊ ---------- */

ui.settingsToggle.addEventListener('click', () => {
  const hidden = ui.settings.classList.toggle('hidden');
  ui.settingsToggle.setAttribute('aria-expanded', String(!hidden));
  if (!hidden && !ui.token.value) ui.token.value = getToken();
});

ui.saveToken.addEventListener('click', () => {
  const value = ui.token.value.trim();
  if (!value) {
    localStorage.removeItem(TOKEN_KEY);
    setHealth('РўРѕРєРµРЅ СѓРґР°Р»С‘РЅ РёР· СЌС‚РѕРіРѕ Р±СЂР°СѓР·РµСЂР°.', '');
    return;
  }
  localStorage.setItem(TOKEN_KEY, value);
  setHealth('РўРѕРєРµРЅ СЃРѕС…СЂР°РЅС‘РЅ.', 'ok');
});

ui.check.addEventListener('click', async () => {
  const token = getToken();
  if (!token) {
    setHealth('РЎРЅР°С‡Р°Р»Р° РІСЃС‚Р°РІСЊС‚Рµ С‚РѕРєРµРЅ.', 'error');
    return;
  }
  setHealth('РџСЂРѕРІРµСЂСЏСЋвЂ¦');
  try {
    const response = await fetch('/api/v1/health', {
      headers: { Authorization: `Bearer ${token}` },
      signal: AbortSignal.timeout(8000),
    });
    if (response.status === 401) {
      setHealth('MAS РѕС‚РєР»РѕРЅРёР» С‚РѕРєРµРЅ.', 'error');
      return;
    }
    if (!response.ok) {
      setHealth(`MAS РѕС‚РІРµС‚РёР» HTTP ${response.status}.`, 'error');
      return;
    }
    const body = await response.json();
    const model = body.model_loaded || 'РјРѕРґРµР»СЊ РµС‰С‘ РіСЂСѓР·РёС‚СЃСЏ';
    setHealth(`РЎРІСЏР·СЊ РµСЃС‚СЊ: MAS ${body.version}, ${model}.`, 'ok');
  } catch {
    setHealth('MAS РЅРµ РѕС‚РІРµС‡Р°РµС‚. РџСЂРѕРІРµСЂСЊС‚Рµ Р°РґСЂРµСЃ Рё С‚СѓРЅРЅРµР»СЊ.', 'error');
  }
});

/* ---------- Р—Р°РїРёСЃСЊ ---------- */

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
    setStatus('РќСѓР¶РµРЅ С‚РѕРєРµРЅ MAS. РћС‚РєСЂРѕР№С‚Рµ РЅР°СЃС‚СЂРѕР№РєРё.', 'error');
    return;
  }
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
    setStatus('Р‘СЂР°СѓР·РµСЂ РЅРµ СѓРјРµРµС‚ Р·Р°РїРёСЃС‹РІР°С‚СЊ Р·РІСѓРє.', 'error');
    return;
  }

  try {
    state.stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
    });
  } catch (error) {
    const denied = error?.name === 'NotAllowedError' || error?.name === 'SecurityError';
    setStatus(
      denied
        ? 'РќРµС‚ РґРѕСЃС‚СѓРїР° Рє РјРёРєСЂРѕС„РѕРЅСѓ. Р Р°Р·СЂРµС€РёС‚Рµ РµРіРѕ РІ РЅР°СЃС‚СЂРѕР№РєР°С… Р±СЂР°СѓР·РµСЂР°.'
        : 'РњРёРєСЂРѕС„РѕРЅ РЅРµ РЅР°Р№РґРµРЅ.',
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
      setStatus(error?.message || 'РќРµ СѓРґР°Р»РѕСЃСЊ РѕР±СЂР°Р±РѕС‚Р°С‚СЊ Р·Р°РїРёСЃСЊ.', 'error');
      resetRecordButton();
    });
  });

  state.startedAt = Date.now();
  state.recorder.start();
  ui.record.setAttribute('aria-pressed', 'true');
  ui.recordLabel.textContent = 'РћСЃС‚Р°РЅРѕРІРёС‚СЊ';
  setStatus('РРґС‘С‚ Р·Р°РїРёСЃСЊ. РќР°Р¶РјРёС‚Рµ РµС‰С‘ СЂР°Р·, С‡С‚РѕР±С‹ РѕСЃС‚Р°РЅРѕРІРёС‚СЊ.');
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
  ui.recordLabel.textContent = 'РћР±СЂР°Р±РѕС‚РєР°вЂ¦';
  setStatus('РЎРѕР±РёСЂР°СЋ WAV Рё РѕС‚РїСЂР°РІР»СЏСЋ РІ MAS.');
}

function resetRecordButton() {
  ui.record.setAttribute('aria-pressed', 'false');
  ui.recordLabel.textContent = 'Р—Р°РїРёСЃР°С‚СЊ';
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
    setStatus('РЎР»РёС€РєРѕРј РєРѕСЂРѕС‚РєР°СЏ Р·Р°РїРёСЃСЊ.', 'error');
    return;
  }
  setStatus('Р Р°СЃС€РёС„СЂРѕРІС‹РІР°СЋвЂ¦');
  const wav = await toWav(blob);
  await transcribe(wav, seconds);
}

/* ---------- WAV ---------- */

/**
 * РџРµСЂРµРІРѕРґРёС‚ Р·Р°РїРёСЃСЊ Р±СЂР°СѓР·РµСЂР° РІ WAV PCM16 16 РєР“С†, РјРѕРЅРѕ.
 * MAS РЅРµ С‡РёС‚Р°РµС‚ WebM Рё MP4, РїРѕСЌС‚РѕРјСѓ РєРѕРЅРІРµСЂС‚Р°С†РёСЏ РѕР±СЏР·Р°С‚РµР»СЊРЅР°.
 */
async function toWav(blob) {
  const buffer = await blob.arrayBuffer();
  const context = new AudioContext();
  let decoded;
  try {
    decoded = await context.decodeAudioData(buffer.slice(0));
  } finally {
    context.close().catch(() => {});
  }

  const rate = 16000;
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

/* ---------- РћС‚РїСЂР°РІРєР° ---------- */

async function transcribe(blob, seconds) {
  const token = getToken();
  if (!token) {
    setStatus('РќСѓР¶РµРЅ С‚РѕРєРµРЅ MAS.', 'error');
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
      signal: AbortSignal.timeout(180000),
    });

    if (response.status === 401) {
      setStatus('MAS РѕС‚РєР»РѕРЅРёР» С‚РѕРєРµРЅ. РџСЂРѕРІРµСЂСЊС‚Рµ РЅР°СЃС‚СЂРѕР№РєРё.', 'error');
      return;
    }
    if (!response.ok) {
      let detail = `HTTP ${response.status}`;
      try {
        const body = await response.json();
        if (body.detail) detail = body.detail;
      } catch {
        /* С‚РµР»Рѕ РЅРµ JSON */
      }
      setStatus(`MAS: ${detail}`, 'error');
      return;
    }

    const body = await response.json();
    const text = String(body.text || '').trim();
    if (!text) {
      setStatus('Р РµС‡СЊ РЅРµ СЂР°СЃРїРѕР·РЅР°РЅР°. РџРѕРїСЂРѕР±СѓР№С‚Рµ Р±Р»РёР¶Рµ Рє РјРёРєСЂРѕС„РѕРЅСѓ.', 'error');
      return;
    }
    showResult(text);
    addHistory(text, seconds);
    setStatus('Р“РѕС‚РѕРІРѕ.');
  } catch (error) {
    const timeout = error?.name === 'TimeoutError';
    setStatus(
      timeout ? 'MAS РЅРµ РѕС‚РІРµС‚РёР» Р·Р° 3 РјРёРЅСѓС‚С‹.' : 'РќРµ СѓРґР°Р»РѕСЃСЊ СЃРІСЏР·Р°С‚СЊСЃСЏ СЃ MAS.',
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
    setStatus('РќСѓР¶РµРЅ С‚РѕРєРµРЅ MAS.', 'error');
    return;
  }
  state.busy = true;
  ui.record.disabled = true;
  setStatus(`РћС‚РїСЂР°РІР»СЏСЋ ${file.name}вЂ¦`);
  try {
    await transcribe(file.type === 'audio/wav' ? file : await toWav(file), 0);
  } catch (error) {
    setStatus(error?.message || 'РќРµ СѓРґР°Р»РѕСЃСЊ РїСЂРѕС‡РёС‚Р°С‚СЊ С„Р°Р№Р».', 'error');
  } finally {
    state.busy = false;
    ui.record.disabled = false;
  }
});

/* ---------- Р РµР·СѓР»СЊС‚Р°С‚ Рё РёСЃС‚РѕСЂРёСЏ ---------- */

function showResult(text) {
  ui.result.textContent = text;
  ui.resultCard.classList.remove('hidden');
  ui.copy.onclick = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setStatus('РўРµРєСЃС‚ СЃРєРѕРїРёСЂРѕРІР°РЅ.');
    } catch {
      setStatus('Р‘СЂР°СѓР·РµСЂ РЅРµ РґР°Р» РґРѕСЃС‚СѓРї Рє Р±СѓС„РµСЂСѓ РѕР±РјРµРЅР°.', 'error');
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
      item.seconds ? ` В· ${formatTime(item.seconds)}` : ''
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
  setStatus('РСЃС‚РѕСЂРёСЏ РѕС‡РёС‰РµРЅР°.');
});

/* ---------- Р—Р°РїСѓСЃРє ---------- */

ui.token.value = getToken();
renderHistory();

if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('sw.js').catch(() => {
      /* РћС„Р»Р°Р№РЅ-СЂРµР¶РёРј РЅРµ РєСЂРёС‚РёС‡РµРЅ. */
    });
  });
}

// РњРµС‚РєР° РґР»СЏ РїСЂРѕРІРµСЂРєРё РІ С‚РµСЃС‚Р°С…: СЃРєСЂРёРїС‚ РґРѕС€С‘Р» РґРѕ РєРѕРЅС†Р° Р±РµР· РѕС€РёР±РѕРє.
window.__masReady = true;

// Р”РёР°РіРЅРѕСЃС‚РёС‡РµСЃРєРёР№ РґРѕСЃС‚СѓРї Рє РєРѕРЅРІРµСЂС‚РµСЂСѓ: РЅСѓР¶РµРЅ РґР»СЏ РїСЂРѕРІРµСЂРєРё WAV Р±РµР· РјРёРєСЂРѕС„РѕРЅР°.
if (new URLSearchParams(location.search).has('debug')) {
  window.__masDebug = { toWav, encodeWav };
}
