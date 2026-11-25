import type { ProjectSource } from './types'

const WEB_LOCATOR_PREFIX = '网页来源：'

/** Imported evidence is generation input, never a message authored by the user. */
export function sourceMessageText(source: Pick<ProjectSource, 'kind' | 'sections'>): string {
  const sections = source.sections.filter((section) => !section.locator.startsWith(WEB_LOCATOR_PREFIX))
  const topic = sections.find((section) => section.heading === '主题与要求')
  if (topic) return topic.text
  if (source.kind === 'topic') {
    const legacy = sections.find((section) => section.heading === '样稿说明')
    const original = legacy?.text.match(/^本材料为围绕“(.+?)”自动生成的模拟汇报素材/s)
    if (original) return original[1]
  }
  return sections.map((section) => section.text).join('\n\n')
}

export function sourceWebPages(source: Pick<ProjectSource, 'sections'>): string[] {
  return [...new Set(source.sections
    .filter((section) => section.locator.startsWith(WEB_LOCATOR_PREFIX))
    .map((section) => section.locator.slice(WEB_LOCATOR_PREFIX.length).split('｜')[0]))]
}
