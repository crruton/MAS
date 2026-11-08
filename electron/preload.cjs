const { contextBridge, ipcRenderer } = require('electron');

/**
 * Мост между renderer и main. Наружу отдаём только нужное.
 * Никаких node-модулей в renderer.
 */
contextBridge.exposeInMainWorld('mas', {
  // Запись
  start: (config) => ipcRenderer.invoke('capture:start', config),
  chunk: (channel, buffer, t) => ipcRenderer.send('capture:chunk', channel, buffer, t),
  stop: () => ipcRenderer.invoke('capture:stop'),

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
  search: (query) => ipcRenderer.invoke('search', query),

  quit: () => ipcRenderer.invoke('app:quit'),
  onAutoTest: (cb) => ipcRenderer.on('app:auto-test', (_e, options) => cb(options || {})),
});
