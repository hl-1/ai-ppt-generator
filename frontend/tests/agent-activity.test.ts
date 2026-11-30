import assert from 'node:assert/strict'
import test from 'node:test'
import { activityEntries, executedRoleProgress, executionStarted, parseActivityFrames, runElapsedSeconds, skillExecutionStatus, statusLabel, toolActivityStatus } from '../src/features/agents/activity.ts'
import type { AgentRun } from '../src/features/agents/api.ts'

test('timeouts, task budgets and provider credits have distinct status labels', () => {
  const timeout = { code: 'time_limit', message: '当前阶段执行超时，已停止任务' }
  assert.equal(statusLabel('failed', timeout), '执行超时')
  assert.equal(statusLabel('budget_exhausted', timeout), '执行超时') // Historical status.
  assert.equal(statusLabel('budget_exhausted', { code: 'tokens', message: '预算不足' }), 'Token 预算不足')
  assert.equal(statusLabel('failed', { code: 'credits_exhausted', message: '额度不足' }), '服务商额度不足')
  assert.equal(statusLabel('budget_exhausted'), '任务预算达到上限')
  assert.equal(statusLabel('completed', timeout), '已完成')
  assert.equal(statusLabel('failed', { code: 'review_rejected' }), '复核未通过')
  assert.equal(statusLabel('failed', { code: 'review_execution_failed' }), '复核执行中断')
  const events = [{ seq: 1, type: 'skill_loaded' }, { seq: 2, type: 'budget_exhausted' }]
  assert.equal(skillExecutionStatus(events, 'budget_exhausted', undefined, timeout), '执行超时')
})

test('finished clocks ignore later updates and exclude pauses across recovery', () => {
  const run = { status: 'failed', created_at: '2026-11-25T00:00:00Z', finished_at: '2026-11-25T00:02:00Z', updated_at: '2026-11-25T01:00:00Z', paused_seconds: 30 } as AgentRun
  assert.equal(runElapsedSeconds(run, Date.parse('2026-11-26T00:00:00Z')), 90)
  assert.equal(runElapsedSeconds({ ...run, status: 'waiting_user', paused_at: '2026-11-25T00:01:00Z' }), 30)
  assert.equal(runElapsedSeconds({ ...run, status: 'running', finished_at: null }, Date.parse('2026-11-25T00:03:00Z')), 150)
})

test('activity contains actual executions and keeps interrupted attempts without listing scheduled nodes', () => {
  const run = (id: string, status: string, execution_started: boolean, agent_role = 'content') =>
    ({ id, status, execution_started, agent_role } as AgentRun)
  const rows = [
    run('pending', 'pending', false), run('queued', 'queued', false),
    run('blocked', 'blocked', false), run('cancelled-before-start', 'cancelled', false),
    run('running', 'running', true), run('completed', 'completed', true),
    run('failed', 'failed', true, 'reviewer'), run('cancelled-after-start', 'cancelled', true),
    run('retry-deferred', 'pending', true),
  ]
  assert.deepEqual(rows.filter(executionStarted).map((row) => row.id), [
    'running', 'completed', 'failed', 'cancelled-after-start', 'retry-deferred',
  ])
  assert.deepEqual(executedRoleProgress(rows), {
    content: { total: 4, completed: 1, failed: 0 },
    reviewer: { total: 1, completed: 0, failed: 1 },
  })
  // During an API update, avoid inferring execution from terminal status alone.
  assert.equal(executionStarted({ status: 'cancelled', loaded_skills: [] } as unknown as AgentRun), false)
  assert.equal(executionStarted({ status: 'failed', loaded_skills: [] } as unknown as AgentRun), false)
  assert.equal(executionStarted({ status: 'cancelled', loaded_skills: ['slide-content'] } as unknown as AgentRun), true)
})

test('interleaved tool calls are paired by call id and retain their actual outcome', () => {
  const rows = activityEntries([
    { seq: 1, type: 'tool_started', tool: 'inspect_slide_text', call_id: 'read' },
    { seq: 2, type: 'model_started', message: '正在核对来源' },
    { seq: 3, type: 'tool_started', tool: 'review_saved_slide', call_id: 'review' },
    { seq: 4, type: 'tool_completed', tool: 'review_saved_slide', call_id: 'review', acceptable: false },
    { seq: 5, type: 'tool_completed', tool: 'inspect_slide_text', call_id: 'read', ok: true },
  ], false)
  assert.equal(rows.length, 3)
  assert.equal(rows[0].status, 'completed')
  assert.equal(rows[1].kind, 'model')
  assert.equal(rows[2].status, 'failed')
})

test('a missing completion record is never shown as a successful call', () => {
  const events = [{ seq: 1, type: 'tool_started', tool: 'edit_slide_regions' }]
  assert.equal(activityEntries(events, true)[0].status, 'running')
  assert.equal(activityEntries(events, false)[0].status, 'interrupted')
})

test('repeated tools without call ids still pair independently', () => {
  const rows = activityEntries([
    { seq: 1, type: 'tool_started', tool: 'review_saved_slide' },
    { seq: 2, type: 'tool_completed', tool: 'review_saved_slide', acceptable: true },
    { seq: 3, type: 'tool_started', tool: 'review_saved_slide' },
    { seq: 4, type: 'tool_completed', tool: 'review_saved_slide', acceptable: false },
  ], false)
  assert.deepEqual(rows.map((row) => row.status), ['completed', 'failed'])
})

test('nested agent progress and repeated status summaries do not flood the parent record', () => {
  const rows = activityEntries([
    { seq: 1, type: 'decision', message: '正在整理内容' },
    { seq: 2, type: 'decision', message: '正在整理内容' },
    { seq: 3, type: 'child_progress', child_run_id: 'child', message: '正在整理内容' },
    { seq: 4, type: 'artifact_ready' },
  ], false)
  assert.equal(rows.length, 1)
})

test('cancelled executions retain the actual started tool and model, without implying completion', () => {
  const rows = activityEntries([
    { seq: 1, type: 'running', skill: 'outline-planning' },
    { seq: 2, type: 'tool_started', tool: 'generate_outline' },
    { seq: 3, type: 'model_started', message: '正在生成 Skill 内容大纲' },
    { seq: 4, type: 'cancelled' },
  ], false, 'cancelled')
  assert.deepEqual(rows.map((row) => [row.kind, row.status]), [['tool', 'cancelled'], ['model', 'cancelled']])
  assert.equal(rows[0].name, 'generate_outline')
})

test('model responses close only a matching request and preserve separate attempts', () => {
  const rows = activityEntries([
    { seq: 1, type: 'model_started', call_id: 'first' },
    { seq: 2, type: 'model_started', call_id: 'second' },
    { seq: 3, type: 'model_completed', call_id: 'second' },
  ], false)
  assert.deepEqual(rows.map((row) => row.status), ['interrupted', 'completed'])
  assert.deepEqual(activityEntries([
    { seq: 1, type: 'model_started' }, { seq: 2, type: 'model_completed' },
  ], false).map((row) => row.status), ['completed'])
  assert.deepEqual(activityEntries([
    { seq: 1, type: 'model_started' }, { seq: 2, type: 'model_started' }, { seq: 3, type: 'model_completed' },
  ], false).map((row) => row.status), ['interrupted', 'interrupted'])
})

test('Skill state follows execution evidence, including cancellation before and after starting', () => {
  assert.equal(skillExecutionStatus([{ seq: 1, type: 'queued' }], 'queued'), '等待执行')
  assert.equal(skillExecutionStatus([{ seq: 1, type: 'queued' }, { seq: 2, type: 'cancelled' }], 'cancelled'), '未执行')
  const started = [{ seq: 1, type: 'running', skill: 'outline-planning' }]
  assert.equal(skillExecutionStatus(started, 'queued'), '执行中')
  assert.equal(skillExecutionStatus(started, 'running'), '执行中')
  assert.equal(skillExecutionStatus(started, 'cancelled'), '已取消')
  assert.equal(skillExecutionStatus([...started, { seq: 2, type: 'completed' }], 'running'), '已完成')
  assert.equal(skillExecutionStatus([], 'failed'), '状态未确认')
  assert.equal(skillExecutionStatus([
    { seq: 1, type: 'skill_loaded', child_run_id: 'self', skill: 'slide-content' },
    { seq: 2, type: 'completed', child_run_id: 'self' },
  ], 'completed', 'self'), '已完成')
  assert.equal(skillExecutionStatus([
    { seq: 1, type: 'skill_loaded', child_run_id: 'other', skill: 'slide-content' },
  ], 'failed', 'self'), '状态未确认')
})

test('Skill versions, reused results and recovery remain visible in activity history', () => {
  const rows = activityEntries([
    { seq: 1, type: 'skill_loaded', skill: 'slide-content', version: '2.0.0', message: '已加载 slide-content · v2.0.0' },
    { seq: 2, type: 'cache_hit', message: '已复用同版本的规划结果' },
    { seq: 3, type: 'retry_requested', message: '只补做失败任务，保留已有产物和累计用量' },
  ], false)
  assert.deepEqual(rows.map((row) => row.kind), ['skill', 'thought', 'thought'])
  assert.match(rows[0].label, /v2.0.0/)
  assert.match(rows[1].label, /复用/)
  assert.match(rows[2].label, /保留/)
})

test('document execution uses the same model, tool, and repair history', () => {
  const rows = activityEntries([
    { seq: 1, type: 'skill_loaded', skill: 'document-workflow' },
    { seq: 2, type: 'model_started', call_id: 'model-1', message: '正在整理内容' },
    { seq: 3, type: 'model_completed', call_id: 'model-1' },
    { seq: 4, type: 'tool_started', tool: 'create_document' },
    { seq: 5, type: 'tool_completed', tool: 'create_document', ok: true },
    { seq: 6, type: 'repair_started', attempt: 1 },
    { seq: 7, type: 'repair_completed', attempt: 1, status: 'rejected' },
  ], false, 'partial')
  assert.equal(rows[1].status, 'completed')
  assert.equal(rows[2].label, '创建文件')
  assert.equal(rows[2].status, 'completed')
  assert.match(rows[4].label, /保留原版本/)
  assert.equal(statusLabel('partial'), '部分完成')
})

test('SSE parsing retains split messages and ignores heartbeat frames', () => {
  const first = parseActivityFrames(': heartbeat\r\n\r\ndata: {"seq":1,"type":"model_started","message":"正在核对"}\r')
  assert.deepEqual(first.events, [])
  const second = parseActivityFrames(first.rest + '\n\r\ndata: {"seq":2,"type":"decision"}\n\ndata: {"seq":3')
  assert.deepEqual(second.events.map((event) => event.seq), [1, 2])
  assert.equal(second.events[0].message, '正在核对')
  const third = parseActivityFrames(second.rest + ',"type":"tool_started"}\n\n')
  assert.equal(third.events[0].seq, 3)
  assert.equal(third.rest, '')
})

test('knowledge tools use the shared activity and preserve a failed preparation model', () => {
  const rows = activityEntries([
    { seq: 1, type: 'model_started', call_id: 'prepare', message: '正在判断资料需求' },
    { seq: 2, type: 'model_completed', call_id: 'prepare', ok: true },
    { seq: 3, type: 'tool_started', call_id: 'search', tool: 'search_knowledge' },
    { seq: 4, type: 'tool_completed', call_id: 'search', tool: 'search_knowledge', ok: true },
    { seq: 5, type: 'tool_started', call_id: 'read', tool: 'read_knowledge' },
    { seq: 6, type: 'tool_completed', call_id: 'read', tool: 'read_knowledge', ok: true },
    { seq: 7, type: 'model_started', call_id: 'retry', message: '正在判断资料需求' },
    { seq: 8, type: 'model_completed', call_id: 'retry', ok: false },
  ], false, 'completed')
  assert.deepEqual(rows.map((e) => [e.label, e.status]), [
    ['正在判断资料需求', 'completed'], ['查找相关资料', 'completed'], ['读取资料', 'completed'],
    ['正在判断资料需求', 'failed'],
  ])
})

test('partial reading and empty retrieval preserve successful tool status and details', () => {
  const entries = activityEntries([
    { seq: 1, type: 'tool_completed', tool: 'read_knowledge', ok: true, code: 'partial_read', message: '请沿续读位置继续' },
    { seq: 2, type: 'tool_completed', tool: 'search_knowledge', ok: true, code: 'no_matches', message: '未找到相关资料' },
    { seq: 3, type: 'model_started', call_id: 'retry', message: '正在判断资料需求' },
    { seq: 4, type: 'model_completed', call_id: 'retry', ok: false, code: 'model_timeout', message: '模型请求超时' },
    { seq: 5, type: 'recovery_started', message: '正在重试' },
    { seq: 6, type: 'recovery_completed', message: '已恢复' },
  ], false, 'completed')
  assert.equal(entries[0].status, 'completed')
  assert.equal(toolActivityStatus(entries[0]), '已读取部分')
  assert.equal(toolActivityStatus(entries[1]), '未找到相关内容')
  assert.equal(entries[2].message, '模型请求超时')
  assert.deepEqual(entries.slice(3).map(entry => entry.label), ['正在重试', '已恢复'])
})
