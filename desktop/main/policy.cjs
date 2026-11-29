const path = require('node:path')

const APP_ORIGIN = 'app://desktop'
const DEV_ORIGIN = 'http://localhost:39173'
const API_ROUTES = Object.entries(require('./api-routes.json')).map(([template, methods]) => ({
  pattern: new RegExp('^' + template.split(/(\{[^}]+\})/).map(part => part.startsWith('{') ? (template === '/api/v1/media/{key}' ? '.+' : '[^/]+') : part.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('') + '$'),
  methods,
}))
const METHODS = new Set(['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'])

function serviceURL(value, development) {
  const url = new URL(value)
  if (url.username || url.password || url.search || url.hash || url.pathname !== '/') throw new Error('服务地址必须是独立来源')
  if (url.protocol !== 'https:' && !(development && url.origin === 'http://127.0.0.1:39800')) throw new Error('服务地址必须使用 HTTPS')
  return url.origin
}
function trustedPage(value, development) {
  try {
    const url = new URL(value)
    return !/^\/(api|local-resource)(\/|$)/.test(url.pathname) && url.origin === (development ? DEV_ORIGIN : 'null') && (development || url.protocol === 'app:' && url.host === 'desktop')
  } catch { return false }
}
function apiPath(value, method) {
  if (typeof value !== 'string' || value.length > 12000 || !value.startsWith('/api/v1/')) throw new Error('无效的 API 路径')
  if (/[\\\x00-\x20#]/.test(value) || /%(?:2f|5c|00|25)/i.test(value)) throw new Error('无效的 API 路径')
  const decoded = decodeURIComponent(value.split('?')[0])
  if (decoded.split('/').some(part => part === '.' || part === '..')) throw new Error('无效的 API 路径')
  if (!METHODS.has(method) || !API_ROUTES.some(route => route.pattern.test(decoded) && (method === 'OPTIONS' || route.methods.includes(method === 'HEAD' ? 'GET' : method)))) throw new Error('不支持的 API 请求')
  if (decoded.startsWith('/api/v1/documents/local-files')) throw new Error('桌面文件操作必须在当前设备执行')
  return value
}
function assetPath(root, pathname) {
  const decoded = decodeURIComponent(pathname)
  if (/[\\\x00]/.test(decoded) || decoded.split('/').includes('..')) throw new Error('非法资源路径')
  const result = path.resolve(root, '.' + decoded)
  if (result !== root && !result.startsWith(root + path.sep)) throw new Error('非法资源路径')
  return result
}
function externalURL(value) {
  const url = new URL(value)
  if (url.protocol !== 'https:' || url.username || url.password) throw new Error('只支持安全的网页链接')
  return url.href
}
module.exports = { APP_ORIGIN, DEV_ORIGIN, apiPath, assetPath, externalURL, serviceURL, trustedPage }
