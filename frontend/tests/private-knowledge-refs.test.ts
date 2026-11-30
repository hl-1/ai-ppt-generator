import assert from 'node:assert/strict'
import test from 'node:test'
import { unified } from 'unified'
import remarkParse from 'remark-parse'
import { remarkPrivateKnowledgeRefs } from '../src/features/knowledge/remarkPrivateKnowledgeRefs.ts'

test('internal references are hidden while prose, normal links and code remain intact', async () => {
  const processor = unified().use(remarkParse).use(remarkPrivateKnowledgeRefs)
  const tree = await processor.run(processor.parse('预算是80万元[K1]。\n\n[K2，版本1，行15]\n\n[说明](https://example.com) 和 `data[K1]`。'))
  const text = JSON.stringify(tree)
  assert.match(text, /预算是80万元。/)
  assert.doesNotMatch(text, /版本1/)
  assert.match(text, /https:\/\/example.com/)
  assert.match(text, /data\[K1\]/)
})
