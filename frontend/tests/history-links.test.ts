import assert from 'node:assert/strict'
import test from 'node:test'
import { historyPreviewItem } from '../src/features/workbench/historyLinks.ts'
import type { PresentationHistoryItem } from '../src/features/workbench/api.ts'

test('retained project and file links resolve to preview targets without conversation navigation', () => {
  const items = [
    { id: 'project', kind: 'project', href: '/projects/project' },
    { id: 'root', kind: 'file', href: '/create?thread=source', file_id: 'file', run_id: 'source' },
  ] as PresentationHistoryItem[]
  assert.equal(historyPreviewItem('/projects/project', items), items[0])
  assert.equal(historyPreviewItem('/create?thread=source', items), items[1])
  assert.equal(historyPreviewItem('/projects/not-in-this-result', items), undefined)
  assert.equal(historyPreviewItem('https://example.com/projects/project', items), undefined)
  assert.equal(historyPreviewItem(undefined, items), undefined)
})
