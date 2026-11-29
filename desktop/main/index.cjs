const { app, BrowserWindow, Menu, dialog, ipcMain, protocol, safeStorage, session, shell, powerMonitor } = require('electron')
const fs = require('node:fs/promises')
const path = require('node:path')
const { randomUUID, createHash } = require('node:crypto')
const { trustedPage, serviceURL, externalURL, DEV_ORIGIN } = require('./policy.cjs')
const { gateway } = require('./gateway.cjs')
const { Vault } = require('./vault.cjs')
const { CloudActions } = require('./cloud-actions.cjs')
const { LocalHost } = require('./local-host.cjs')
const validId = value => { if (typeof value !== 'string' || !/^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(value)) throw new Error('无效的资源标识'); return value }
const { localService } = require('./local-service.cjs')

protocol.registerSchemesAsPrivileged([{ scheme: 'app', privileges: { standard: true, secure: true, supportFetchAPI: true, corsEnabled: true, stream: true } }])
const development = !app.isPackaged && process.env.AIPPT_DESKTOP_DEV === '1'
const root = path.resolve(__dirname, '../..')
const smoke = !app.isPackaged && process.argv.includes('--smoke-test')
const config = require('../service.json')
if (process.env.AIPPT_DESKTOP_PROFILE && (!app.isPackaged || config.channel === 'preview')) app.setPath('userData', path.resolve(process.env.AIPPT_DESKTOP_PROFILE))
const service = serviceURL(!app.isPackaged && process.env.AIPPT_DESKTOP_SERVICE || config.origin, !app.isPackaged || config.channel === 'preview')
const serviceId = createHash('sha256').update(service).digest('hex').slice(0, 20)
const profileKey = user => `${serviceId}:${user?.id || 'device'}`
let window, host, local, vault, cloud, exiting = false, quitting = false
const downloads = new Set()
const inflight = new Set()
const notify = () => { if (window && !window.isDestroyed()) window.webContents.send('desktop:session-changed') }
if (!app.requestSingleInstanceLock()) app.quit()
else {
  app.on('second-instance', () => { if (window) { window.show(); window.focus() } })
  app.whenReady().then(start).catch(() => { dialog.showErrorBox('AI 工作台无法启动', '桌面资源或本地宿主未就绪，请重新安装或查看开发说明。'); app.exit(1) })
}

async function start() {
  const profile = app.getPath('userData')
  const staging = path.join(profile, 'staging')
  await fs.mkdir(staging, { recursive: true, mode: 0o700 })
  let deviceId
  const deviceFile = path.join(profile, 'device.json')
  try { deviceId = JSON.parse(await fs.readFile(deviceFile, 'utf8')).id } catch { deviceId = randomUUID(); await fs.writeFile(deviceFile, JSON.stringify({ id: deviceId }), { mode: 0o600 }) }
  vault = new Vault(profile, safeStorage, service)
  await vault.load()
  host = new LocalHost({ packaged: app.isPackaged, resources: process.resourcesPath, root, data: path.join(profile, 'files') })
  const hello = await host.call('hello')
  if (hello.protocol !== 1 || hello.schema !== 1) throw new Error('宿主协议不兼容')
  await host.call('profile', { profile: profileKey(vault.user) })
  const isolated = session.fromPartition('persist:aippt-desktop')
  isolated.setPermissionRequestHandler((_wc, _permission, callback) => callback(false))
  isolated.setPermissionCheckHandler(() => false)
  local = localService({ host, dialog, window: () => window, staging })
  cloud = new CloudActions({ service, deviceId, vault, host, local, staging, profile: () => profileKey(vault.user) })
  const receipts = setInterval(() => { void cloud.flush() }, 15000)
  receipts.unref()
  void cloud.flush()
  const handler = gateway({ service, deviceId, vault, beforeRequest: async (pathname, method) => { const match = /^\/api\/v1\/documents\/runs\/([\da-f-]+)\/(force-stop|cancel)$/.exec(pathname); if (match && method === 'POST') await cloud.stopRun(match[1]) }, root: app.isPackaged ? path.join(process.resourcesPath, 'dist') : path.join(root, 'frontend/dist'), development, onSessionChange: async user => {
    await host.call('profile', { profile: profileKey(user) })
    local.clear()
    notify()
  } })
  isolated.protocol.handle('app', async request => {
    if (new URL(request.url).pathname.startsWith('/local-resource/')) return local.resource(request)
    const controller = new AbortController()
    inflight.add(controller)
    request.signal.addEventListener('abort', () => controller.abort(), { once: true })
    try {
      const response = await handler(new Request(request, { signal: controller.signal, ...(request.body ? { duplex: 'half' } : {}) }))
      if (!response.body) { inflight.delete(controller); return response }
      const reader = response.body.getReader()
      const body = new ReadableStream({
        async pull(stream) {
          try {
            const next = await reader.read()
            if (next.done) { inflight.delete(controller); stream.close() }
            else stream.enqueue(next.value)
          } catch (error) { inflight.delete(controller); stream.error(error) }
        },
        async cancel() { inflight.delete(controller); controller.abort(); await reader.cancel().catch(() => {}) },
      })
      return new Response(body, { status: response.status, headers: response.headers })
    } catch (error) { inflight.delete(controller); throw error }
  })
  isolated.on('will-download', (_event, item) => {
    const target = path.join(staging, randomUUID())
    item.setSavePath(target)
    downloads.add(item)
    let oversized = false
    item.on('updated', () => {
      if (item.getReceivedBytes() > 20 * 1024 * 1024 || item.getTotalBytes() > 20 * 1024 * 1024) { oversized = true; item.cancel() }
    })
    item.once('done', async (_event, state) => {
      downloads.delete(item)
      try {
        if (oversized) await dialog.showMessageBox(window, { type: 'info', message: '文件超过本地保存上限', detail: '当前预览版支持不超过 20 MiB 的文件。' })
        else if (state === 'completed') {
          const result = await local.save(target, item.getFilename())
          if (result && result.state !== 'committed') await dialog.showMessageBox(window, { type: 'error', message: '文件未保存', detail: result.message || '请查看本地文件记录' })
        }
      } catch { await dialog.showMessageBox(window, { type: 'error', message: '文件未保存', detail: '文件过大、目录权限或目标冲突，请查看本地文件记录。' }) }
      finally { await fs.rm(target, { force: true }) }
    })
  })
  ipcMain.handle('desktop:call', async (event, payload) => {
    if (event.sender !== window?.webContents || event.senderFrame !== window.webContents.mainFrame || !trustedPage(event.senderFrame.url, development)) throw new Error('不允许的调用来源')
    if (!payload || Object.keys(payload).some(k => !['method', 'args'].includes(k))) throw new Error('请求格式错误')
    switch (payload.method) {
      case 'status': {
        let online = false
        try { online = (await fetch(service + '/api/v1/health', { signal: AbortSignal.timeout(2500), redirect: 'error' })).ok } catch { /* Show disconnected status. */ }
        return { online, service, version: app.getVersion(), local: hello, signed: config.channel === 'release' }
      }
      case 'session': return { authenticated: !!vault.token, user: vault.user }
      case 'logout':
        for (const controller of inflight) controller.abort()
        for (const item of downloads) item.cancel()
        await host.call('profile', { profile: profileKey(null) })
        await vault.clear()
        local.clear()
        notify()
        return true
      case 'proposals': return cloud.pending()
      case 'propose': return cloud.propose(validId(payload.args.run_id), validId(payload.args.file_id))
      case 'perform': return cloud.perform(validId(payload.args.proposal_id), payload.args.target)
      case 'local': return local.invoke(payload.args.method, payload.args.args)
      default: throw new Error('不支持的请求')
    }
  })
  makeWindow(isolated)
  Menu.setApplicationMenu(Menu.buildFromTemplate([
    { label: app.name, submenu: [{ role: 'about' }, { type: 'separator' }, { label: '本地文件与恢复', click: () => window.loadURL((development ? DEV_ORIGIN : 'app://desktop') + '/local-files') }, { type: 'separator' }, { role: 'hide' }, { role: 'quit' }] },
    { role: 'editMenu' }, { role: 'viewMenu' }, { role: 'windowMenu' },
  ]))
  app.on('activate', () => { if (window?.isDestroyed()) makeWindow(isolated); else window?.show() })
  powerMonitor.on('resume', () => { host.call('reconcile').catch(() => {}); notify() })
  app.on('before-quit', event => {
    if (exiting) return
    event.preventDefault()
    if (quitting) return
    quitting = true
    void (async () => {
      const operations = await host.call('operations')
      const active = operations.filter(x => !['committed', 'failed', 'cancelled', 'needs_review'].includes(x.state))
      if (active.length || downloads.size) {
        const answer = await dialog.showMessageBox(window, { type: 'warning', message: '停止本地任务后退出？', detail: '已提交的文件会保留。在线任务将继续执行，重新打开后可以查看或终止。', buttons: ['继续等待', '停止本地任务并退出'], defaultId: 0, cancelId: 0 })
        if (answer.response === 0) { quitting = false; return }
      }
      for (const item of downloads) item.cancel()
      await host.close()
      exiting = true
      app.quit()
    })().catch(() => { quitting = false })
  })
}
function makeWindow(isolated) {
  window = new BrowserWindow({ width: 1440, height: 960, minWidth: 860, minHeight: 620, show: !smoke, title: 'AI 工作台', webPreferences: { preload: path.join(__dirname, '../preload/index.cjs'), session: isolated, contextIsolation: true, sandbox: true, nodeIntegration: false, webSecurity: true } })
  window.webContents.on('will-navigate', (event, url) => { if (!trustedPage(url, development) || /^\/(api|local-resource)\//.test(new URL(url).pathname)) event.preventDefault() })
  window.webContents.on('will-attach-webview', event => event.preventDefault())
  window.webContents.setWindowOpenHandler(({ url }) => { if (trustedPage(url, development)) { void window.loadURL(url); return { action: 'deny' } } try { void shell.openExternal(externalURL(url)) } catch { /* Native privileged pages never navigate to arbitrary content. */ } return { action: 'deny' } })
  window.on('closed', () => { local.clear(); for (const controller of inflight) controller.abort() })
  const route = (development ? DEV_ORIGIN : 'app://desktop') + (smoke ? '/local-files' : '/create')
  void window.loadURL(route)
  if (smoke) window.webContents.once('did-finish-load', async () => {
    try {
      const result = await window.webContents.executeJavaScript("({title:document.title, bridge:window.desktop?.version, node:typeof require, text:document.body.innerText.slice(0,500)})")
      process.stdout.write(JSON.stringify({ smoke: result }) + '\n')
      await host.close()
      app.exit(result.bridge === 1 && result.node === 'undefined' ? 0 : 2)
    } catch { app.exit(3) }
  })
}
