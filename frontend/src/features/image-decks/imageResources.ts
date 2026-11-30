/** Share requests and decoded images across history and editing surfaces. */
const resources = new Map<string, Promise<HTMLImageElement>>()
const complete = new Set<string>()
let waiting: string[] = []
let prefetching = 0
const MAX_DECODED_IMAGES = 8

export function loadImage(url: string): Promise<HTMLImageElement> {
  const existing = resources.get(url)
  if (existing) {
    resources.delete(url)
    resources.set(url, existing)
    return existing
  }
  const promise = new Promise<HTMLImageElement>((resolve, reject) => {
    const image = new Image()
    image.decoding = 'async'
    image.onload = async () => {
      try {
        await image.decode()
        complete.add(url)
        resolve(image)
      } catch { reject(new Error('图片解码失败')) }
    }
    image.onerror = () => reject(new Error('图片加载失败'))
    image.src = url
  })
  resources.set(url, promise)
  void promise.then(() => {
    for (const key of resources.keys()) {
      if (complete.size <= MAX_DECODED_IMAGES) break
      if (key !== url && complete.has(key)) {
        complete.delete(key)
        resources.delete(key)
      }
    }
  }, () => {
    if (resources.get(url) === promise) resources.delete(url)
    complete.delete(url)
  })
  return promise
}

function drain() {
  while (prefetching < 2 && waiting.length) {
    const url = waiting.shift()!
    if (resources.has(url)) continue
    prefetching++
    void loadImage(url).catch(() => {}).finally(() => { prefetching--; drain() })
  }
}

export function prefetchImages(urls: string[]) {
  // Dropping queued work prevents rapid navigation from downloading an entire deck.
  waiting = [...new Set(urls)].filter((url) => !resources.has(url))
  drain()
}
