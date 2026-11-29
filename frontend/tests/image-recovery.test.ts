import assert from 'node:assert/strict'
import test from 'node:test'
import type { AgentRun } from '../src/features/agents/api.ts'
import { recoveryError } from '../src/features/image-decks/recovery.ts'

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
