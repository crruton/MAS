const { contextBridge, ipcRenderer } = require('electron');

/**
 * Мост между renderer и main. Наружу отдаём только то, что нужно для захвата.
 * Никаких node-модулей в renderer.
 */
contextBridge.exposeInMainWorld('mas', {
  start: () => ipcRenderer.invoke('capture:start'),
  chunk: (channel, buffer, t) => ipcRenderer.send('capture:chunk', channel, buffer, t),
  stop: () => ipcRenderer.invoke('capture:stop'),
  quit: () => ipcRenderer.invoke('app:quit'),
  onAutoTest: (cb) => ipcRenderer.on('app:auto-test', () => cb()),
});
