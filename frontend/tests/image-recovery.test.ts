import assert from 'node:assert/strict'
import test from 'node:test'
import type { AgentRecovery, AgentRun } from '../src/features/agents/api.ts'
import { recoveryActionLabel, recoveryError } from '../src/features/image-decks/recovery.ts'

test('legacy invalid output shows the recorded validation reason', () => {
  const run = {
    failure: { code: 'invalid_output', message: '模型输出无法解析' },
    error: '上屏文案超过页面文字限额，请缩短，解释移入讲稿',
  } as AgentRun
  assert.equal(recoveryError(run), run.error)
})

test('specific failures keep their message and missing details keep the fallback', () => {
  const message = '第 12 页上屏文案 476 字符，超过 360 字符限额'
  const run = { failure: { code: 'visible_text_limit', message }, error: '阶段执行失败' } as AgentRun
  assert.equal(recoveryError(run), message)
  assert.equal(recoveryError({ failure: { code: 'invalid_output', message: '模型输出无法解析' } } as AgentRun), '模型输出无法解析')
})

test('image quota recovery offers explicit extension while other blockers keep their action', () => {
  const run = { input: { image_action: 'all' } } as AgentRun
  const recovery = {
    eligible: false, code: 'quota_exhausted', action: 'none',
    image_budget: { used: 20, limit: 20, required_images: 2, additional_images: 2, page_ids: ['7', '9'] },
  } as AgentRecovery
  assert.equal(recoveryActionLabel(run, recovery), '追加额度并修复')
  assert.equal(recoveryActionLabel(run, { ...recovery, image_budget: null }), '查看中断原因')
  assert.equal(recoveryActionLabel(run, {
    ...recovery, eligible: true, code: 'visual_repair', action: 'resume',
    image_budget: { ...recovery.image_budget!, additional_images: 0 },
  }), '继续修复图片')
})
