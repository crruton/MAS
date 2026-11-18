/**
 * Подмена моста `window.mas` для просмотра интерфейса в браузере без Electron.
 *
 * Скрипт подключает `shoot.mjs` через `page.addInitScript`. Данные — вымышленные
 * встречи. Состояние выбирается параметром `?state=` в адресе страницы:
 *   empty      — нет встреч, sidecar работает;
 *   list       — список встреч, карточка не выбрана;
 *   detail     — выбрана встреча с заметками и расшифровкой;
 *   processing — встреча в фоновой обработке;
 *   offline    — sidecar не отвечает.
 */
(() => {
  const params = new URLSearchParams(location.search);
  const state = params.get('state') || 'detail';
  const now = Math.floor(Date.now() / 1000);

  const recordings = [
    {
      id: 'a1b2c3d4e5f6',
      title: 'Планёрка отдела продаж',
      started_at: now - 3600 * 3,
      duration: 1834,
      status: 'done',
      model_id: 'gigaam-v3-e2e-ctc',
      error: null,
      has_note: true,
      has_audio: true,
    },
    {
      id: 'b2c3d4e5f6a1',
      title: 'Звонок клиенту: ООО «Северный ветер»',
      started_at: now - 3600 * 26,
      duration: 642,
      status: state === 'processing' ? 'transcribing' : 'done',
      model_id: 'gigaam-v3-e2e-ctc',
      error: null,
      has_note: false,
      has_audio: true,
    },
    {
      id: 'e5f6a1b2c3d4',
      title: 'Входящий +7 900 123-45-67',
      started_at: now - 3600 * 5,
      duration: 212,
      status: 'done',
      model_id: 'gigaam-v3-e2e-ctc',
      error: null,
      has_note: true,
      has_audio: true,
      source: 'telephony',
      external_id: 'ast-1763400000.42',
      speakers: { mic: 'Оператор', system: 'Клиент' },
    },
    {
      id: 'c3d4e5f6a1b2',
      title: '',
      started_at: now - 3600 * 50,
      duration: 95,
      status: 'failed',
      model_id: 'whisper-small',
      error: 'Модель недоступна: нет OPENAI_API_KEY',
      has_note: false,
      has_audio: true,
    },
    {
      id: 'd4e5f6a1b2c3',
      title: 'Разбор архитектуры интеграции с АТС и очень длинное название встречи, которое не помещается',
      started_at: now - 3600 * 74,
      duration: 4210,
      status: 'done',
      model_id: 'gigaam-v3-e2e-rnnt',
      error: null,
      has_note: true,
      has_audio: false,
    },
  ];

  const segments = [
    ['mic', 0, 4.2, 'Добрый день, коллеги. Начнём с итогов прошлой недели.'],
    ['system', 4.6, 11.1, 'Да, по плану закрыли двенадцать сделок, две перенесли на декабрь.'],
    ['mic', 11.5, 16.0, 'Какие причины переноса у этих двух?'],
    ['system', 16.4, 27.9, 'У первого клиента бюджет утверждают только в декабре. Второй ждёт согласования юристов.'],
    ['mic', 28.3, 33.0, 'Хорошо. Тогда фиксируем: Анна готовит коммерческое предложение до пятницы.'],
    ['system', 33.4, 38.2, 'Принято. Ещё вопрос по интеграции с телефонией.'],
  ].map(([channel, start, end, text]) => ({ channel, start, end, text, language: 'ru', probability: null }));

  const note = `## Кратко
Команда закрыла 12 сделок. Две сделки перенесены на декабрь.

## Решения
- Перенос двух сделок согласован.
- Интеграцию с телефонией обсуждаем отдельно.

## Задачи
| Кто | Что | Срок |
|---|---|---|
| Анна | Подготовить коммерческое предложение | пятница |
| Игорь | Собрать требования к АТС | 20 ноября |

> Бюджет первого клиента утверждают в декабре.`;

  const models = {
    default: 'gigaam-v3-e2e-ctc',
    models: [
      { id: 'gigaam-v3-e2e-ctc', label: 'GigaAM-v3 CTC', kind: 'local', size_mb: 215, available: true, description: 'Русский язык, быстрая.', notes: '' },
      { id: 'gigaam-v3-e2e-rnnt', label: 'GigaAM-v3 RNN-T', kind: 'local', size_mb: 230, available: true, description: 'Русский язык, точнее, медленнее.', notes: '' },
      { id: 'whisper-small', label: 'Whisper small', kind: 'local', size_mb: 466, available: true, description: 'Много языков.', notes: '' },
      { id: 'openai-whisper-1', label: 'OpenAI whisper-1', kind: 'api', available: false, unavailable_reason: 'нет OPENAI_API_KEY', description: 'Облако OpenAI.' },
      { id: 'groq-whisper-large-v3', label: 'Groq whisper-large-v3', kind: 'api', available: false, unavailable_reason: 'нет GROQ_API_KEY', description: 'Облако Groq.' },
    ],
  };

  const offline = state === 'offline';
  const list = state === 'empty' ? [] : recordings;
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const handlers = { toggle: null, status: null };

  window.__MAS_PREVIEW__ = { state, select: state === 'detail' || state === 'processing' ? (state === 'processing' ? 'b2c3d4e5f6a1' : 'a1b2c3d4e5f6') : null };

  window.mas = {
    start: async () => ({ recordingId: 'new000000001', live: params.has('live') }),
    chunk: () => {},
    stop: async () => ({ channels: {}, transcription: { status: 'processing' }, recordingId: 'new000000001' }),
    setRecordingState: () => {},
    onToggle: (cb) => { handlers.toggle = cb; },
    sidecarStatus: async () => (offline ? { ready: false, error: 'ECONNREFUSED 127.0.0.1:8765' } : { ready: true, port: 8765, protocol: 2 }),
    sidecarRestart: async () => ({ ready: !offline, port: 8765, protocol: 2 }),
    onSidecarStatus: (cb) => { handlers.status = cb; },
    listModels: async () => (offline ? { error: 'sidecar недоступен', models: [] } : models),
    listRecordings: async () => (offline ? { error: 'sidecar недоступен' } : { recordings: list }),
    getRecording: async (id) => {
      const item = recordings.find((r) => r.id === id);
      if (!item) return { error: 'Запись не найдена' };
      return {
        ...item,
        channels: { mic: { seconds: item.duration }, system: { seconds: item.duration } },
        segments: item.status === 'done' ? segments : [],
        note: item.has_note ? note : null,
        source: item.source || 'desktop',
        speakers: item.speakers || {},
        queue: { queued: item.status === 'done' ? 0 : 2, running: 1 },
      };
    },
    deleteRecording: async (id) => ({ deleted: id }),
    renameRecording: async (id, title) => ({ id, title }),
    generateNote: async () => { await sleep(300); return { note, model: 'deepseek-v4.1-flash' }; },
    retranscribe: async () => ({ segments }),
    exportRecording: async () => ({ path: 'C:\\Users\\user\\Desktop\\MAS\\2026-11-17\\planerka.md' }),
    search: async (query) => ({
      results: segments
        .filter((s) => s.text.toLowerCase().includes(query.toLowerCase()))
        .map((s) => ({ recording_id: 'a1b2c3d4e5f6', channel: s.channel, start: s.start, text: s.text, title: 'Планёрка отдела продаж', started_at: now })),
    }),
    getConfig: async () => ({
      settings: { llmBaseUrl: 'https://api-ai.mai.ru/v1', llmModel: 'deepseek-v4.1-flash', asrBaseUrl: '', autoStart: true, keepModel: true },
      hasKeys: { llm: true, asr: false },
      runtime: offline ? null : { llm: { configured: true, model: 'deepseek-v4.1-flash' } },
      dataDir: 'C:\\Users\\user\\AppData\\Roaming\\MAS\\data',
    }),
    setConfig: async () => ({ ok: true }),
    openDataDir: async () => {},
    openExportDir: async () => {},
    quit: async () => {},
    onAutoTest: () => {},
    // Новые методы моста (ADR 0016+). Старый интерфейс их не вызывает.
    apiInfo: async () => ({ url: 'http://127.0.0.1:8765', tokenPath: 'C:\\Users\\user\\AppData\\Roaming\\MAS\\data\\api-token', audiosocket: 'tcp://127.0.0.1:9092' }),
    copyText: async () => true,
    copyToken: async () => true,
    openLog: async () => {},
    restoreRecording: async (id) => ({ id }),
    deletePermanent: async (id) => ({ deleted: id }),
    listTrash: async () => ({
      trash_days: 30,
      recordings: [
        { id: 't1', title: 'Черновой созвон', started_at: now - 86400 * 4, deleted_at: now - 86400 * 2, duration: 300 },
        { id: 't2', title: '', started_at: now - 86400 * 9, deleted_at: now - 86400 * 8, duration: 42 },
      ],
    }),
    liveText: async () => ({
      active: true,
      lagging: false,
      segments: [
        { channel: 'mic', start: 0, end: 3, text: 'Коллеги, начинаем: у нас полчаса.' },
        { channel: 'system', start: 3.5, end: 7, text: 'Да, я подготовила цифры по продажам за октябрь.' },
        { channel: 'mic', start: 7.4, end: 9, text: 'Отлично, покажите первый слайд.' },
      ],
    }),
    pairPhone: async () => ({ image: window.__QR__ || '', url: 'https://mas.example.ts.net/app/', keyId: 'k-3f9a12bc' }),
    helpList: async () => [
      { name: 'README.md', title: 'Руководство пользователя MAS' },
      { name: '01-install.md', title: 'Установка и первый запуск' },
      { name: '02-recording.md', title: 'Запись встречи' },
      { name: '03-meetings.md', title: 'Встречи: поиск, заметки, экспорт' },
      { name: '04-settings.md', title: 'Настройки' },
      { name: '05-phone.md', title: 'Запись с телефона' },
      { name: '06-integrations.md', title: 'Интеграции: API, вебхуки, телефония' },
      { name: '07-faq.md', title: 'Вопросы и решения проблем' },
    ],
    helpRead: async (name) => ({ name, text: window.__HELP__?.[name] || '# Страница\n\nТекст справки.' }),
  };
})();
