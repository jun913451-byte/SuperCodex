const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('saDesktop', {
  pickFiles: () => ipcRenderer.invoke('pick-files'),
  revealSpacedFile: (file) => ipcRenderer.invoke('reveal-spaced-file', file),
  showSystemNotify: ({ title, body }) => ipcRenderer.invoke('show-system-notify', { title, body }),
  getWorkspaces: () => ipcRenderer.invoke('get-workspaces'),
  addWorkspace: () => ipcRenderer.invoke('add-workspace'),
  selectWorkspace: (p) => ipcRenderer.invoke('select-workspace', p),
  removeWorkspace: (p) => ipcRenderer.invoke('remove-workspace', p),
  restartWorkspace: (p) => ipcRenderer.invoke('restart-workspace', p),
  openFolder: (p) => ipcRenderer.invoke('open-folder', p),
  quitApp: () => ipcRenderer.invoke('quit-app'),
  startSystemDictation: () => ipcRenderer.invoke('start-system-dictation'),
  openExternalUrl: (url) => ipcRenderer.invoke('open-external-url', url),
  chatStart: () => ipcRenderer.invoke('chat-start'),
  chatSend: (payload) => ipcRenderer.invoke('chat-send', payload),
  chatStop: () => ipcRenderer.invoke('chat-stop'),
  chatExit: () => ipcRenderer.send('chat-exit'),
  onChatEvent: (cb) => {
    const listener = (_evt, data) => cb(data)
    ipcRenderer.on('chat-event', listener)
    return () => ipcRenderer.removeListener('chat-event', listener)
  },
  onWorkspacesChanged: (cb) => {
    const listener = (_evt, data) => cb(data)
    ipcRenderer.on('workspaces-changed', listener)
    return () => ipcRenderer.removeListener('workspaces-changed', listener)
  },
  getSetupStatus: () => ipcRenderer.invoke('setup-status'),
  setupDetect: () => ipcRenderer.invoke('setup-detect'),
  setupInstall: (target) => ipcRenderer.invoke('setup-install', target),
  setupSaveProvider: (payload) => ipcRenderer.invoke('setup-save-provider', payload),
  setupUseExisting: () => ipcRenderer.invoke('setup-use-existing'),
  setupComplete: (payload) => ipcRenderer.invoke('setup-complete', payload),
  onSetupLog: (cb) => {
    const listener = (_evt, line) => cb(line)
    ipcRenderer.on('setup-log', listener)
    return () => ipcRenderer.removeListener('setup-log', listener)
  },
})
