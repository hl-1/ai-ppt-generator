import assert from 'node:assert/strict'
import test from 'node:test'
import { sourceMessageText, sourceWebPages } from '../src/features/projects/sourceMessages.ts'

const request = 'https://java.agentscope.io/v2/zh/docs/harness/memory 根据这个网址的内容，生成ppt'
const original = { level: 0, text: request, locator: '第 1 段' }
const web = { level: 1, heading: 'Documentation Index', text: 'Fetch the complete documentation index at: /llms.txt', locator: '网页来源：https://java.agentscope.io/v2/zh/docs/harness/memory｜第 1 段 · 1' }

test('scraped pages stay out of the user message, including repeated imports and refreshes', () => {
  const source = { kind: 'text' as const, sections: [original, web, { ...web, text: '网页正文' }] }
  assert.equal(sourceMessageText(source), request)
  assert.equal(sourceMessageText({ ...source, sections: [...source.sections, web] }), request)
  assert.deepEqual(sourceWebPages(source), ['https://java.agentscope.io/v2/zh/docs/harness/memory'])
  assert.equal(source.sections[1].text, web.text)
})

test('user text is not filtered based on wording that resembles website content', () => {
  const text = 'Documentation Index\n这是我自己输入的内容。'
  assert.equal(sourceMessageText({ kind: 'text', sections: [{ ...original, text }] }), text)
  assert.equal(sourceMessageText({ kind: 'text', sections: [original, { ...original, text: '补充第二段' }] }), `${request}\n\n补充第二段`)
})

test('topic and legacy simulated sources show the original requirement', () => {
  assert.equal(sourceMessageText({ kind: 'text', sections: [{ ...original, heading: '主题与要求' }, web] }), request)
  assert.equal(sourceMessageText({ kind: 'topic', sections: [
    { ...original, heading: '样稿说明', text: '本材料为围绕“我的原始主题”自动生成的模拟汇报素材。' },
    { ...original, text: '系统扩写的示例内容' },
  ] }), '我的原始主题')
  assert.equal(sourceMessageText({ kind: 'text', sections: [web] }), '')
})
