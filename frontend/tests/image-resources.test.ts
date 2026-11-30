import assert from 'node:assert/strict'
import test from 'node:test'
import { loadImage, prefetchImages } from '../src/features/image-decks/imageResources.ts'

test('shares decoded images, retries failures and bounds queued prefetch', async () => {
  const pending = new Map<string, FakeImage>()
  const started: string[] = []
  class FakeImage {
    decoding = ''
    onload?: () => void
    onerror?: () => void
    set src(url: string) { started.push(url); pending.set(url, this) }
    decode() { return Promise.resolve() }
  }
  Object.defineProperty(globalThis, 'Image', { value: FakeImage, configurable: true })
  const finish = async (url: string) => {
    pending.get(url)!.onload!()
    await new Promise((resolve) => setImmediate(resolve))
  }
  const first = loadImage('current')
  assert.equal(loadImage('current'), first)
  await finish('current')
  assert.equal(loadImage('current'), first)
  assert.equal(started.filter((url) => url === 'current').length, 1)
  const failed = loadImage('failed')
  pending.get('failed')!.onerror!()
  await assert.rejects(failed)
  const retry = loadImage('failed')
  await finish('failed')
  await retry
  assert.equal(started.filter((url) => url === 'failed').length, 2)
  prefetchImages(['previous', 'next', 'outdated'])
  assert.equal(started.includes('outdated'), false)
  prefetchImages(['latest'])
  await finish('previous')
  assert.equal(started.includes('outdated'), false)
  assert.equal(started.includes('latest'), true)
  await finish('next')
  await finish('latest')
  for (let index = 0; index < 9; index++) {
    void loadImage(`extra-${index}`)
    await finish(`extra-${index}`)
  }
  void loadImage('current')
  assert.equal(started.filter((url) => url === 'current').length, 2)
  await finish('current')
})
