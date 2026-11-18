const { contextBridge, ipcRenderer } = require('electron');

/**
 * Мост между renderer и main. Наружу отдаём только нужное.
 * Никаких node-модулей в renderer.
 */
contextBridge.exposeInMainWorld('mas', {
  // Запись
  start: (config) => ipcRenderer.invoke('capture:start', config),
  chunk: (channel, buffer) => ipcRenderer.send('capture:chunk', channel, buffer),
  stop: () => ipcRenderer.invoke('capture:stop'),
  setRecordingState: (value) => ipcRenderer.send('recording:state', Boolean(value)),
  onToggle: (cb) => ipcRenderer.on('recording:toggle', () => cb()),

  // Sidecar
  sidecarStatus: () => ipcRenderer.invoke('sidecar:status'),
  sidecarRestart: () => ipcRenderer.invoke('sidecar:restart'),
  onSidecarStatus: (cb) => ipcRenderer.on('sidecar:status', (_e, info) => cb(info)),

  // Модели: локальные и облачные в одном списке
  listModels: () => ipcRenderer.invoke('models:list'),

  // Записи
  listRecordings: () => ipcRenderer.invoke('recordings:list'),
  getRecording: (id) => ipcRenderer.invoke('recordings:get', id),
  deleteRecording: (id) => ipcRenderer.invoke('recordings:delete', id),
  renameRecording: (id, title) => ipcRenderer.invoke('recordings:rename', id, title),
  generateNote: (id, template) => ipcRenderer.invoke('notes:generate', id, template),
  restoreRecording: (id) => ipcRenderer.invoke('recordings:restore', id),
  deletePermanent: (id) => ipcRenderer.invoke('recordings:deletePermanent', id),
  listTrash: () => ipcRenderer.invoke('trash:list'),
  liveText: (id) => ipcRenderer.invoke('recordings:live', id),
  retranscribe: (id, modelId) => ipcRenderer.invoke('recordings:retranscribe', id, modelId),
  exportRecording: (id) => ipcRenderer.invoke('recordings:export', id),
  search: (query) => ipcRenderer.invoke('search', query),

  // Настройки и данные
  getConfig: () => ipcRenderer.invoke('config:get'),
  setConfig: (patch) => ipcRenderer.invoke('config:set', patch),
  openDataDir: () => ipcRenderer.invoke('app:openDataDir'),
  openExportDir: () => ipcRenderer.invoke('app:openExportDir'),

  // Интеграции: адрес API и токен. Значение токена в окно не передаётся.
  apiInfo: () => ipcRenderer.invoke('app:apiInfo'),
  copyToken: () => ipcRenderer.invoke('app:copyToken'),
  copyText: (text) => ipcRenderer.invoke('app:copyText', text),
  openLog: () => ipcRenderer.invoke('app:openLog'),
  pairPhone: (publicUrl) => ipcRenderer.invoke('phone:pair', publicUrl),

  // Справка: страницы руководства пользователя
  helpList: () => ipcRenderer.invoke('help:list'),
  helpRead: (name) => ipcRenderer.invoke('help:read', name),

  quit: () => ipcRenderer.invoke('app:quit'),
  onAutoTest: (cb) => ipcRenderer.on('app:auto-test', (_e, options) => cb(options || {})),
});
