const fs = require('node:fs/promises')
const path = require('node:path')
const { randomUUID } = require('node:crypto')

class CloudActions {
  constructor({ service, deviceId, vault, host, local, staging, profile = () => vault.user?.id || 'device', fetcher = fetch }) {
    Object.assign(this, { service, deviceId, vault, host, local, staging, profile, fetcher })
    this.active = new Map()
    this.syncing = false
    this.cancelledRuns = new Set()
  }
  async stopRun(runId) {
    this.cancelledRuns.add(runId)
    for (const item of this.active.values()) {
      if (item?.proposal?.run_id === runId && item.operationId) await this.host.call('cancel', { operation_id: item.operationId })
    }
  }
  async request(route, body, account = this.vault.user?.id) {
    if (account !== this.vault.user?.id) throw new Error('账号已切换，结果将保留待原账号同步')
    if (!this.vault.token) throw new Error('请先登录在线服务')
    const response = await this.fetcher(this.service + '/api/v1/desktop' + route, {
      method: body ? 'POST' : 'GET', headers: { Authorization: `Bearer ${this.vault.token}`, 'Content-Type': 'application/json', 'X-Desktop-Device': this.deviceId },
      body: body ? JSON.stringify(body) : undefined, redirect: 'error', signal: AbortSignal.timeout(15000),
    })
    if (account !== this.vault.user?.id) throw new Error('账号已切换，请刷新本机提议')
    if (!response.ok) throw new Error(response.status === 409 ? '提议已失效或已有执行结果，请核对记录' : '无法同步桌面提议，请检查登录与网络')
    return response.json()
  }
  async pending() { await this.flush(); return this.request('/proposals') }
  async propose(runId, fileId) { return this.request(`/runs/${runId}/proposals?file_id=${encodeURIComponent(fileId)}`, {}) }
  async flush() {
    if (this.syncing || !this.vault.token) return
    this.syncing = true
    const account = this.vault.user?.id
    try {
      const items = await this.host.call('outbox')
      for (const item of items) {
        if (this.active.has(item.proposal.proposal_id)) continue
        let state = item.state
        if (item.operationId) {
          const operation = await this.host.call('operation', { operation_id: item.operationId })
          if (['staging', 'committing', 'awaiting_approval'].includes(operation.state)) continue
          state = operation.state
        }
        // A claimed action with no durable operation was interrupted before its outcome could be known.
        if (!state) state = 'needs_review'
        await this.report({ ...item, operationId: item.operationId || item.receiptId, state }, account)
      }
    } catch { /* Retry receipts on the next successful service connection; never repeat file actions. */ }
    finally { this.syncing = false }
  }
  async report(item, account = item.account) {
    const p = item.proposal
    await this.request(`/runs/${p.run_id}/proposals/${p.proposal_id}/receipt`, { revision: p.revision, operation_id: item.operationId, claim_token: item.token, state: item.state }, account)
    await this.host.call('outbox_remove', { proposal_id: p.proposal_id })
  }
  async perform(proposalId, target) {
    if (this.active.has(proposalId)) throw new Error('这份提议正在处理')
    const account = this.vault.user?.id
    this.active.set(proposalId, true)
    try {
      const profile = this.profile()
      const pending = await this.request('/proposals', undefined, account)
      const p = pending.find(row => row.proposal_id === proposalId && row.state === 'pending')
      if (!p) throw new Error('提议已认领或已有结果，请先核对执行记录')
      const claim = await this.request(`/runs/${p.run_id}/proposals/${p.proposal_id}/claim`, { revision: p.revision }, account)
      const item = { profile, account, proposal: p, token: claim.claim_token, operationId: null, receiptId: randomUUID(), state: null }
      await this.host.call('outbox_put', { proposal_id: p.proposal_id, operation_id: item.receiptId, payload: item })
      this.active.set(proposalId, item)
      const prepared = async operation => {
        if (this.vault.user?.id !== account || this.cancelledRuns.has(p.run_id)) { await this.host.call('cancel', { operation_id: operation.id }); throw new Error('账号或任务状态已变化，请重新核对') }
        item.operationId = operation.id
        await this.host.call('outbox_put', { proposal_id: p.proposal_id, operation_id: operation.id, payload: item })
      }
      const renewal = setInterval(() => { void this.request(`/runs/${p.run_id}/proposals/${p.proposal_id}/renew`, { revision: p.revision, operation_id: item.operationId || item.receiptId, claim_token: item.token, state: 'needs_review' }, account).catch(() => {
        if (item.operationId) void this.host.call('cancel', { operation_id: item.operationId })
      }) }, 30000)
      let result = null
      try {
        if (p.operation === 'delete') {
          result = await this.local.invoke('delete', target, prepared)
        } else if (p.operation === 'save') {
          const response = await this.fetcher(this.service + `/api/v1/documents/files/${p.file_id}/download`, { headers: { Authorization: `Bearer ${this.vault.token}` }, signal: AbortSignal.timeout(60000), redirect: 'error' })
          if (!response.ok || !response.body) throw new Error('无法下载指定文件版本')
          const source = path.join(this.staging, randomUUID())
          const file = await fs.open(source, 'wx', 0o600)
          let total = 0
          try {
            for await (const chunk of response.body) {
              total += chunk.length
              if (total > 20 * 1024 * 1024) throw new Error('本地另存暂支持不超过 20 MiB 的文件')
              await file.write(chunk)
            }
            await file.sync()
            await file.close()
            result = await this.local.save(source, p.filename, null, prepared)
          } finally { await file.close().catch(() => {}); await fs.rm(source, { force: true }) }
        } else throw new Error('当前提议类型尚未支持')
        item.state = result?.state || 'cancelled'
      } catch (error) {
        item.state = item.operationId ? (await this.host.call('operation', { operation_id: item.operationId })).state : 'failed'
        if (['awaiting_approval', 'staging', 'committing'].includes(item.state)) {
          await this.host.call('cancel', { operation_id: item.operationId })
          item.state = 'needs_review'
        }
        throw error
      } finally {
        clearInterval(renewal)
        await this.host.call('outbox_put', { proposal_id: p.proposal_id, operation_id: item.operationId || item.receiptId, payload: item })
        await this.report({ ...item, operationId: item.operationId || item.receiptId }).catch(() => {})
      }
      return result
    } finally { this.active.delete(proposalId) }
  }
}
module.exports = { CloudActions }
