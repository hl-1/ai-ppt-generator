const { randomUUID } = require('node:crypto')
const fs = require('node:fs/promises')
const path = require('node:path')
const MIME = { '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp', '.gif': 'image/gif', '.pdf': 'application/pdf', '.txt': 'text/plain; charset=utf-8', '.md': 'text/plain; charset=utf-8', '.csv': 'text/plain; charset=utf-8' }
const uuid = value => {
  if (typeof value !== 'string' || !/^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(value)) throw new Error('无效的操作标识')
  return value
}
const relative = value => {
  if (typeof value !== 'string' || value.length > 4000 || !value || value.startsWith('/') || /[\\\x00-\x1f]/.test(value) || value.split('/').some(p => p === '..' || p.startsWith('.'))) throw new Error('请选择授权目录内的普通文件')
  return value
}
function localService({ host, dialog, window, staging }) {
  const resources = new Map()
  let confirming = false
  let epoch = 0
  const checkEpoch = value => { if (value !== epoch) throw new Error('会话已变化，请重新选择目录或文件') }
  async function choose(permissions = ['read']) {
    const current = epoch
    const result = await dialog.showOpenDialog(window(), { title: '选择允许应用访问的目录', properties: ['openDirectory'] })
    checkEpoch(current)
    if (result.canceled) return null
    const granted = await host.call('grant', { path: result.filePaths[0], permissions })
    return granted.at(-1)
  }
  async function save(source, filename, restores = null, prepared = async () => {}) {
    const current = epoch
    const result = await dialog.showSaveDialog(window(), { title: restores ? '恢复到其他位置' : '另存文件', defaultPath: path.basename(filename), buttonLabel: '保存新文件' })
    checkEpoch(current)
    if (result.canceled || !result.filePath) return null
    const target = result.filePath
    const grants = await host.call('grant', { path: path.dirname(target), permissions: ['read', 'create'] })
    const grant = grants.at(-1)
    const operation = await host.call('prepare_save', { grant_id: grant.id, relative: path.basename(target), source, restores })
    await prepared(operation)
    return host.call('execute', { operation_id: operation.id })
  }
  async function invoke(method, args, prepared = async () => {}) {
    if (!args || typeof args !== 'object' || Array.isArray(args)) throw new Error('无效的请求参数')
    const fields = {
      choose: ['write', 'delete'], grants: [], list: ['grant_id', 'relative'], read: ['grant_id', 'relative'],
      revoke: ['grant_id'], delete: ['grant_id', 'relative'], operations: [], events: ['operation_id', 'after_seq'],
      cancel: ['operation_id'], restore: ['operation_id'], restoreElsewhere: ['operation_id'], reconcile: [],
    }[method]
    if (!fields || Object.keys(args).some(key => !fields.includes(key))) throw new Error('不支持的本地请求')
    if (args.grant_id !== undefined) uuid(args.grant_id)
    if (args.operation_id !== undefined) uuid(args.operation_id)
    if (method === 'choose') {
      if (typeof args.write !== 'boolean' || typeof args.delete !== 'boolean') throw new Error('请选择目录权限')
      return choose(['read', ...(args.write ? ['create'] : []), ...(args.delete ? ['delete'] : [])])
    }
    if (method === 'grants' || method === 'operations' || method === 'reconcile') return host.call(method)
    if (method === 'revoke') return host.call(method, args)
    if (method === 'list') return host.call('list', { grant_id: args.grant_id, relative: args.relative === '.' || !args.relative ? '.' : relative(args.relative) })
    if (method === 'events') {
      if (!Number.isSafeInteger(args.after_seq ?? 0) || (args.after_seq ?? 0) < 0) throw new Error('无效的事件游标')
      return host.call('events', args)
    }
    if (method === 'cancel') return host.call('cancel', args)
    if (method === 'read') {
      const name = relative(args.relative)
      const mime = MIME[path.extname(name).toLowerCase()]
      if (!mime) throw new Error('此格式请提交到在线工作台预览，支持本地查看图片、PDF 和文本')
      const content = await host.call('read', { grant_id: args.grant_id, relative: name })
      const id = randomUUID()
      resources.set(id, { bytes: Buffer.from(content, 'base64'), mime, expires: Date.now() + 300000 })
      for (const [key, value] of resources) if (value.expires < Date.now()) resources.delete(key)
      while (resources.size > 8) resources.delete(resources.keys().next().value)
      return { url: `app://desktop/local-resource/${id}`, mime, name: path.basename(name) }
    }
    if (confirming) throw new Error('请先完成当前确认')
    confirming = true
    const current = epoch
    try {
      if (method === 'delete') {
        const operation = await host.call('prepare_delete', { grant_id: args.grant_id, relative: relative(args.relative) })
        await prepared(operation)
        const answer = await dialog.showMessageBox(window(), { type: 'warning', title: '移入恢复区', message: `将“${path.basename(operation.action.path)}”移入恢复区？`, detail: `${operation.action.path}\n\n执行前会创建独立备份，可从本地恢复记录恢复。`, buttons: ['取消', '移入恢复区'], defaultId: 0, cancelId: 0, noLink: true })
        checkEpoch(current)
        return host.call(answer.response === 1 ? 'execute' : 'cancel', { operation_id: operation.id })
      }
      const original = await host.call('operation', { operation_id: args.operation_id })
      const answer = await dialog.showMessageBox(window(), { type: 'question', title: '恢复本地文件', message: '恢复这份文件？', detail: `${original.action.path}\n\n当前设备的恢复副本将被使用。已有文件会保留。`, buttons: ['取消', '恢复'], defaultId: 0, cancelId: 0, noLink: true })
      checkEpoch(current)
      if (answer.response !== 1) return null
      if (method === 'restoreElsewhere') {
        const data = await host.call('backup', { operation_id: args.operation_id })
        const source = path.join(staging, randomUUID())
        await fs.writeFile(source, Buffer.from(data, 'base64'), { mode: 0o600 })
        try { return await save(source, path.basename(original.action.path), original.id) } finally { await fs.rm(source, { force: true }) }
      }
      let grant = (await host.call('grants')).find(g => g.path === original.action.root && g.permissions.includes('create'))
      if (!grant) {
        grant = await choose(['read', 'create'])
        if (!grant) return null
      }
      return host.call('restore', { identifier: original.id, grant_id: grant.id })
    } finally { confirming = false }
  }
  function resource(request) {
    const url = new URL(request.url)
    const value = resources.get(url.pathname.split('/').at(-1))
    if (!value || value.expires < Date.now()) return new Response('资源已失效，请重新打开', { status: 404 })
    const range = request.headers.get('Range')
    const headers = { 'Content-Type': value.mime, 'Accept-Ranges': 'bytes', 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff', 'Content-Security-Policy': "default-src 'none'; frame-ancestors 'self'; sandbox" }
    if (range) {
      const match = /^bytes=(\d+)-(\d*)$/.exec(range)
      if (!match) return new Response(null, { status: 416 })
      const start = Number(match[1]), end = Math.min(match[2] ? Number(match[2]) : value.bytes.length - 1, value.bytes.length - 1)
      if (start > end || start >= value.bytes.length) return new Response(null, { status: 416 })
      return new Response(value.bytes.subarray(start, end + 1), { status: 206, headers: { ...headers, 'Content-Range': `bytes ${start}-${end}/${value.bytes.length}` } })
    }
    return new Response(value.bytes, { headers })
  }
  return { invoke, resource, save, clear: () => { epoch++; resources.clear() } }
}
module.exports = { localService }
