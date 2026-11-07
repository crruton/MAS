/**
 * Захват двух каналов: микрофон и системный звук.
 *
 * Оба потока приводим к одному формату (16 бит PCM, моно, 48 кГц) и режем на
 * кадры по 100 мс. Каждый кадр уходит в main с меткой времени performance.now().
 * Метка нужна, чтобы потом сравнить время по часам с временем по числу сэмплов.
 */

const SAMPLE_RATE = 48000;
const FRAME_MS = 100;
const FRAME_SAMPLES = (SAMPLE_RATE * FRAME_MS) / 1000;

const el = {
  start: document.getElementById('start'),
  stop: document.getElementById('stop'),
  timer: document.getElementById('timer'),
  seconds: document.getElementById('seconds'),
  micDevice: document.getElementById('mic-device'),
  micLevel: document.getElementById('mic-level'),
  systemLevel: document.getElementById('system-level'),
  micInfo: document.getElementById('mic-info'),
  systemInfo: document.getElementById('system-info'),
  log: document.getElementById('log'),
};

let running = false;
let startedAt = 0;
let timerId = null;
let autoStopId = null;
const channels = {};

/**
 * Один AudioContext на оба канала.
 *
 * Почему так: у каждого AudioContext свои часы и свой момент старта. Если
 * создать два контекста, каналы получают независимую временную базу, и
 * рассинхрон растёт. Общий контекст даёт общие часы — это обязательное
 * условие для сведения каналов.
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
  el.log.textContent = `${line}\n${el.log.textContent}`.slice(0, 8000);
}

function setInfo(channel, text) {
  if (channel === 'mic') el.micInfo.textContent = text;
  else el.systemInfo.textContent = text;
}

function setLevel(channel, value) {
  const bar = channel === 'mic' ? el.micLevel : el.systemLevel;
  bar.style.width = `${Math.min(100, Math.round(value * 100))}%`;
}

/**
 * Собирает Float32-сэмплы в буфер и отдаёт кадры фиксированного размера.
 * Остаток переносим в следующий вызов, чтобы не терять сэмплы на границе.
 */
function createFramer(channel, onFrame) {
  let pending = new Float32Array(0);
  return (samples) => {
    const merged = new Float32Array(pending.length + samples.length);
    merged.set(pending, 0);
    merged.set(samples, pending.length);

    let offset = 0;
    while (merged.length - offset >= FRAME_SAMPLES) {
      const frame = merged.subarray(offset, offset + FRAME_SAMPLES);
      onFrame(frame, channel);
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

/**
 * Подключает поток к framer'у на общем AudioContext.
 */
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
  // Без подключения к destination ScriptProcessor не вызывается в Chromium.
  // Узел с нулевой громкостью, чтобы не было эха.
  const mute = ctx.createGain();
  mute.gain.value = 0;
  processor.connect(mute);
  mute.connect(ctx.destination);

  channels[channel] = { source, processor, mute, stream };
  return channels[channel];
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

/**
 * Заполняет список микрофонов. Имена устройств доступны только после
 * разрешения на микрофон, поэтому вызываем после первого getUserMedia.
 */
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
    log(`Найдено микрофонов: ${mics.length}`);
  } catch (error) {
    log(`Не удалось перечислить микрофоны: ${error.message}`);
  }
}

async function getSystemStream() {
  // audio: 'loopback' подставляет main через setDisplayMediaRequestHandler.
  const stream = await navigator.mediaDevices.getDisplayMedia({
    video: true,
    audio: true,
  });
  // Видео нам не нужно: сразу останавливаем дорожку, чтобы не тратить ресурсы.
  for (const track of stream.getVideoTracks()) track.stop();
  return stream;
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

  // Сначала получаем оба потока. Подключаем их только после того, как оба
  // готовы: иначе первый канал начнёт писать раньше второго, и появится
  // задержка старта.
  let micStream = null;
  let systemStream = null;

  try {
    micStream = await getMicStream();
    log(`Микрофон: ${micStream.getAudioTracks()[0]?.label || 'без имени'}`);
    // Имена устройств становятся доступны после разрешения.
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

  const info = await window.mas.start({ sampleRate: SAMPLE_RATE });
  log(`Файлы: ${info.files.mic}`);
  log(`Файлы: ${info.files.system}`);

  // Общий контекст создаём до подключения и сразу возобновляем.
  const ctx = getContext();
  if (ctx.state === 'suspended') await ctx.resume();

  // Подключаем оба канала подряд, без await между ними.
  if (micStream) attach(micStream, 'mic');
  if (systemStream) attach(systemStream, 'system');

  running = true;
  el.stop.disabled = false;
  startTimer();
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

  // Общий контекст закрываем после отключения всех узлов.
  if (sharedCtx && sharedCtx.state !== 'closed') {
    await sharedCtx.close();
    sharedCtx = null;
  }

  const result = await window.mas.stop();
  for (const [name, data] of Object.entries(result)) {
    const drift = data.wallSeconds ? data.seconds - data.wallSeconds : 0;
    log(
      `${name}: ${data.seconds.toFixed(2)} с, ${data.chunks} кадров, ` +
        `дрейф ${(drift * 1000).toFixed(0)} мс`,
    );
    setInfo(name, `${data.seconds.toFixed(2)} с · ${(data.bytes / 1024).toFixed(0)} КБ`);
  }
  log('Запись остановлена');
  el.start.disabled = false;
}

el.start.addEventListener('click', start);
el.stop.addEventListener('click', stop);

window.mas.onAutoTest(async () => {
  const seconds = Number(el.seconds.value) || 10;
  log(`Автотест: ${seconds} с`);
  await start();
  autoStopId = setTimeout(async () => {
    await stop();
    log('Автотест завершён');
  }, seconds * 1000);
});
