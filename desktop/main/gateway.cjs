const fs = require('node:fs/promises')
const path = require('node:path')
const { apiPath, assetPath, APP_ORIGIN, DEV_ORIGIN } = require('./policy.cjs')

const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png', '.woff2': 'font/woff2', '.json': 'application/json' }
const CSP = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https:; font-src 'self' data:; connect-src 'self'; frame-src 'self' blob:; object-src 'none'; base-uri 'none'; form-action 'self'"

function gateway({ service, vault, root, development, fetcher = fetch, deviceId, beforeRequest = async () => {}, onSessionChange = async () => {} }) {
  return async request => {
    const url = new URL(request.url)
    if (url.protocol !== 'app:' || url.host !== 'desktop') return new Response('Not found', { status: 404 })
    const origin = request.headers.get('Origin')
    if (origin && origin !== APP_ORIGIN && !(development && origin === DEV_ORIGIN)) return new Response('Forbidden', { status: 403 })
    const cors = origin ? { 'Access-Control-Allow-Origin': origin, Vary: 'Origin' } : {}
    try {
      if (url.pathname.startsWith('/api/')) {
        apiPath(url.pathname + url.search, request.method)
        await beforeRequest(url.pathname, request.method)
        if (request.method === 'OPTIONS') return new Response(null, { status: 204, headers: { ...cors, 'Access-Control-Allow-Methods': 'GET,POST,PUT,PATCH,DELETE,HEAD', 'Access-Control-Allow-Headers': 'Content-Type,Accept,Range,Last-Event-ID' } })
        const headers = new Headers()
        for (const name of ['Accept', 'Content-Type', 'Range', 'Last-Event-ID']) {
          if (request.headers.has(name)) headers.set(name, request.headers.get(name))
        }
        if (vault.token) headers.set('Authorization', `Bearer ${vault.token}`)
        if (deviceId) headers.set('X-Desktop-Device', deviceId)
        const pathname = deviceId && request.method === 'POST' && url.pathname === '/api/v1/documents/runs' ? '/api/v1/desktop/runs' : url.pathname
        const options = { method: request.method, headers, redirect: 'manual', signal: request.signal }
        if (!['GET', 'HEAD'].includes(request.method) && request.body) {
          options.body = request.body
          options.duplex = 'half'
        }
        const response = await fetcher(service + pathname + url.search, options)
        if (response.status >= 300 && response.status < 400) return Response.json({ detail: '服务返回了不允许的重定向' }, { status: 502, headers: cors })
        if (response.status === 401) { await vault.clear(); await onSessionChange(null) }
        if (/^\/api\/v1\/auth\/(login|register)$/.test(url.pathname) && response.ok) {
          const { access_token, user } = await response.json()
          await vault.save(access_token, user)
          await onSessionChange(user)
          return Response.json({ user, token_type: 'bearer', desktop_session: true }, { headers: cors })
        }
        const output = new Headers(cors)
        for (const name of ['Content-Type', 'Content-Disposition', 'Content-Range', 'Accept-Ranges', 'Cache-Control']) {
          if (response.headers.has(name)) output.set(name, response.headers.get(name))
        }
        output.set('X-Content-Type-Options', 'nosniff')
        output.set('Content-Security-Policy', "default-src 'none'; sandbox")
        return new Response(response.body, { status: response.status, headers: output })
      }
      const target = assetPath(root, url.pathname)
      let filename = target
      try { if (!(await fs.stat(filename)).isFile()) throw new Error() } catch {
        if (path.extname(url.pathname)) return new Response('Not found', { status: 404 })
        filename = path.join(root, 'index.html')
      }
      return new Response(await fs.readFile(filename), { headers: { 'Content-Type': TYPES[path.extname(filename)] || 'application/octet-stream', 'Content-Security-Policy': CSP, 'X-Content-Type-Options': 'nosniff' } })
    } catch (error) {
      if (request.signal?.aborted) return new Response(null, { status: 499 })
      return Response.json({ detail: error instanceof TypeError ? '无法连接生成服务，请检查服务状态' : '请求未完成，请检查连接或权限' }, { status: 502, headers: cors })
    }
  }
}
module.exports = { gateway }
