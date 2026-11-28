const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('arbrellisDesktop', Object.freeze({
  getUpdateStatus: force => ipcRenderer.invoke('updates:check', Boolean(force)),
  installUpdate: () => ipcRenderer.invoke('updates:install'),
}));
