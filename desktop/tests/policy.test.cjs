const { test } = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')
const { apiPath, assetPath, trustedPage, serviceURL, externalURL } = require('../main/policy.cjs')
const { gateway } = require('../main/gateway.cjs')

test('privileged origins and service targets are exact', () => {
  assert.equal(trustedPage('app://desktop/create', false), true)
  for (const value of ['app://attacker/create', 'https://desktop/create', 'http://localhost:39173.attacker.test/', 'file:///tmp/index.html']) assert.equal(trustedPage(value, false), false)
  assert.equal(trustedPage('http://localhost:39173/create', true), true)
  assert.throws(() => serviceURL('http://127.0.0.1:39800', false))
  assert.throws(() => serviceURL('https://user:password@example.com', false))
  assert.equal(serviceURL('https://example.com', false), 'https://example.com')
})
test('API routing rejects traversal and server-side local disk operations', () => {
  for (const value of ['/api/v1/projects/%2e%2e/auth/me', '/api/v1/projects/%252e%252e/auth/me', '/api/v1/projects/../auth/me', '/api/v1/projects/%2fsecret', '/api/v1/documents/local-files/runs/id/decision', 'https://elsewhere.test/api/v1/auth/me']) assert.throws(() => apiPath(value, 'GET'))
  assert.throws(() => apiPath('/api/v1/auth/arbitrary-route', 'POST'))
  assert.throws(() => apiPath('/api/v1/auth/me', 'DELETE'))
  assert.equal(apiPath('/api/v1/model-selection', 'GET'), '/api/v1/model-selection')
  assert.equal(apiPath('/api/v1/projects/id/agent-runs/id/events?after_seq=5', 'GET'), '/api/v1/projects/id/agent-runs/id/events?after_seq=5')
})
test('static resource paths cannot escape or activate another scheme', () => {
  const root = path.resolve('/tmp/assets')
  assert.equal(assetPath(root, '/index.html'), path.join(root, 'index.html'))
  for (const value of ['/%2e%2e/secret', '/a/../secret', '/%5csecret', '/%00']) assert.throws(() => assetPath(root, value))
  assert.throws(() => externalURL('javascript:alert(1)'))
  assert.throws(() => externalURL('file:///tmp/a'))
})
function setup(fetcher) {
  const vault = { token: 'private-token', user: null, save: async function(token, user) { this.token = token; this.user = user }, clear: async function() { this.token = null } }
  return { vault, handler: gateway({ service: 'https://api.example.test', vault, root: '/tmp/assets', development: false, fetcher }) }
}
test('login keeps credentials in the main process and strips the renderer response', async () => {
  const user = { id: 'user-1', email: 'user@example.test' }
  const { handler, vault } = setup(async () => Response.json({ access_token: 'never-in-renderer', token_type: 'bearer', user }))
  const response = await handler(new Request('app://desktop/api/v1/auth/login', { method: 'POST', body: JSON.stringify({ email: user.email, password: 'test-only' }) }))
  const result = await response.json()
  assert.equal(result.access_token, undefined)
  assert.equal(result.desktop_session, true)
  assert.equal(vault.token, 'never-in-renderer')
})
test('main supplies authentication and never forwards caller authorization', async () => {
  const { handler } = setup(async (url, init) => {
    assert.equal(url, 'https://api.example.test/api/v1/auth/me')
    assert.equal(init.headers.get('Authorization'), 'Bearer private-token')
    assert.equal(init.redirect, 'manual')
    return Response.json({ id: 'user-1' })
  })
  assert.equal((await handler(new Request('app://desktop/api/v1/auth/me', { headers: { Authorization: 'Bearer injected' } }))).status, 200)
})
test('401 clears the main session; redirects and foreign origins are rejected', async () => {
  const { handler, vault } = setup(async () => new Response(null, { status: 401 }))
  assert.equal((await handler(new Request('app://desktop/api/v1/auth/me'))).status, 401)
  assert.equal(vault.token, null)
  const redirected = setup(async () => new Response(null, { status: 302, headers: { Location: 'https://elsewhere.test' } }))
  assert.equal((await redirected.handler(new Request('app://desktop/api/v1/auth/me'))).status, 502)
  assert.equal((await handler(new Request('app://desktop/api/v1/auth/me', { headers: { Origin: 'https://attacker.test' } }))).status, 403)
})
test('binary and SSE responses retain streaming and range headers', async () => {
  const bytes = new TextEncoder().encode('id: 1\ndata: {"seq":1}\n\n')
  const { handler } = setup(async () => new Response(new ReadableStream({ start(controller) { controller.enqueue(bytes); controller.close() } }), { status: 206, headers: { 'Content-Type': 'text/event-stream', 'Content-Range': 'bytes 0-2/3' } }))
  const response = await handler(new Request('app://desktop/api/v1/projects/id/agent-runs/id/events'))
  assert.equal(response.status, 206)
  assert.equal(response.headers.get('Content-Range'), 'bytes 0-2/3')
  assert.equal(await response.text(), new TextDecoder().decode(bytes))
})
