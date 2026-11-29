const { contextBridge, ipcRenderer } = require('electron')
const call = (method, args = {}) => ipcRenderer.invoke('desktop:call', { method, args })
contextBridge.exposeInMainWorld('desktop', Object.freeze({
  version: 1,
  apiOrigin: 'app://desktop',
  proposals: () => call('proposals'),
  propose: (run_id, file_id) => call('propose', { run_id, file_id }),
  perform: (proposal_id, target) => call('perform', { proposal_id, target }),
  status: () => call('status'),
  session: () => call('session'),
  logout: () => call('logout'),
  local: (method, args = {}) => call('local', { method, args }),
  onSessionChanged: listener => {
    const callback = () => listener()
    ipcRenderer.on('desktop:session-changed', callback)
    return () => ipcRenderer.removeListener('desktop:session-changed', callback)
  },
}))
