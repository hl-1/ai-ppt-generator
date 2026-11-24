import assert from 'node:assert/strict'
import test from 'node:test'
import { draftTitle, projectTitle } from '../src/features/projects/title.ts'

test('URL requests wait for an extracted title instead of exposing URL and commands', () => {
  const request = 'https://java.agentscope.io/v2/zh/docs/harness/workspace 根据这个生成 PPT'
  assert.equal(draftTitle('text', request, []), '网页内容解读')
  assert.equal(projectTitle({ title: request, display_title: 'AgentScope Java：理解 Workspace' }), 'AgentScope Java：理解 Workspace')
})

test('topic requests and markdown headings produce readable provisional subjects', () => {
  assert.equal(draftTitle('topic', '请帮我生成一份关于智能体长期记忆的 PPT', []), '智能体长期记忆')
  assert.equal(draftTitle('text', '\n# 智能体长期记忆\n\n详细内容', []), '智能体长期记忆')
  assert.equal(draftTitle('text', 'https://example.com/doc\n标题为《智能体的长期记忆》', []), '智能体的长期记忆')
})

test('filenames and manual/API titles remain compatible', () => {
  assert.equal(draftTitle('document', '', [{ name: '季度复盘.md' }]), '季度复盘')
  assert.equal(projectTitle({ title: '季度复盘' }), '季度复盘')
  assert.equal(projectTitle({ title: '季度复盘', display_title: '  ' }), '季度复盘')
})

test('provisional names fit compact sidebar width without punctuation or ellipsis', () => {
  const value = draftTitle('text', '# 智能体工作区的分层加载与覆盖机制以及持久化实践', [])
  assert.ok(Array.from(value).reduce((width, char) => width + (/[^\x00-\x7f]/.test(char) ? 2 : 1), 0) <= 22)
  assert.match(value, /^[\p{L}\p{N}\s]+$/u)
})
