const { test } = require('node:test')
const assert = require('node:assert/strict')
const { CloudActions } = require('../main/cloud-actions.cjs')

test('lost receipt retries persisted result without executing the file again', async () => {
  const proposal = { proposal_id: 'p1', run_id: 'r1', revision: 1, operation: 'delete', state: 'pending' }
  const outbox = new Map()
  let executions = 0, receipts = 0, failReceipt = true
  const host = { call: async (method, args) => {
    if (method === 'outbox_put') outbox.set(args.proposal_id, args.payload)
    if (method === 'outbox_remove') outbox.delete(args.proposal_id)
    if (method === 'outbox') return [...outbox.values()]
    if (method === 'operation') return { id: 'o1', state: 'committed' }
  } }
  const client = new CloudActions({ service: 'https://api.test', deviceId: 'device', vault: { token: 'private', user: { id: 'account' } }, host, staging: '/tmp', local: { invoke: async (_method, _args, prepared) => { await prepared({ id: 'o1' }); executions++; return { id: 'o1', state: 'committed' } } }, fetcher: async (url, init) => {
    assert.equal(init.headers.Authorization, 'Bearer private')
    if (url.endsWith('/claim')) return Response.json({ claim_token: 'secret' })
    if (url.endsWith('/receipt')) { receipts++; if (failReceipt) throw new Error('offline'); return Response.json({ recorded: true }) }
    return Response.json([proposal])
  } })
  assert.equal((await client.perform('p1', { grant_id: 'g1', relative: 'file.txt' })).state, 'committed')
  assert.equal(executions, 1)
  assert.equal(outbox.size, 1)
  failReceipt = false
  await client.flush()
  assert.equal(outbox.size, 0)
  assert.equal(executions, 1)
  assert.equal(receipts, 2)
})
test('duplicate claim or an interrupted claim does not re-execute an operation', async () => {
  let executions = 0
  const client = new CloudActions({ service: 'https://api.test', deviceId: 'device', vault: { token: 'private' }, host: { call: async () => [] }, local: { invoke: async () => { executions++ } }, fetcher: async () => Response.json([{ proposal_id: 'p1', state: 'claimed' }]) })
  await assert.rejects(client.perform('p1', {}), /已认领/)
  assert.equal(executions, 0)
})


test('account switching leaves the receipt in its original profile', async () => {
  const vault = { token: 'private', user: { id: 'original' } }
  const persisted = []
  let reported = 0
  const proposal = { proposal_id: 'p1', run_id: 'r1', state: 'pending', revision: 1, operation: 'delete' }
  const client = new CloudActions({ service: 'https://api.test', deviceId: 'device', vault,
    profile: () => vault.user.id, staging: '/tmp',
    host: { call: async (method, args) => { if (method === 'outbox_put') persisted.push(structuredClone(args.payload)); if (method === 'operation') return { state: 'committed' } } },
    local: { invoke: async (_method, _args, prepared) => { await prepared({ id: 'o1' }); vault.user = { id: 'different' }; return { state: 'committed' } } },
    fetcher: async url => { if (url.endsWith('/claim')) return Response.json({ claim_token: 'secret' }); if (url.endsWith('/receipt')) reported++; return Response.json([proposal]) },
  })
  await client.perform('p1', {})
  assert.equal(reported, 0)
  assert.equal(persisted.at(-1).profile, 'original')
  assert.equal(persisted.at(-1).state, 'committed')
})
