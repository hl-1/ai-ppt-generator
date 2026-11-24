/** Readable names are separate from the input title used by frozen generations. */
export function projectTitle(project: { title: string; display_title?: string }): string {
  return project.display_title?.trim() || project.title
}

function plainTitle(value: string): string {
  return value.replace(/[^\p{L}\p{N}\s]/gu, ' ').replace(/\s+/g, ' ').trim()
}

function shortTitle(value: string): string {
  let width = 0
  let result = ''
  for (const char of plainTitle(value)) {
    width += /[\u1100-\u115f\u2e80-\ua4cf\uac00-\ud7a3\uf900-\ufaff\ufe10-\ufe6f\uff01-\uff60]/u.test(char) ? 2 : 1
    if (width > 22) break
    result += char
  }
  return result.trim()
}

/** A provisional subject until the backend has extracted the material/cover. */
export function draftTitle(mode: 'topic' | 'text' | 'document', content: string, files: { name: string }[]): string {
  if (mode === 'document') return shortTitle(files[0]?.name.replace(/\.[^.]+$/, '') ?? '') || '未命名 PPT'
  const lines = content.split('\n').map((line) => line.trim()).filter(Boolean)
  const explicit = (content.length <= 500 && (mode === 'topic' || /https?:\/\//i.test(content)))
    ? content.match(/(?:标题|题目)(?:为|是|叫作|叫|[:：])\s*[《“"]([^》”"\n]{2,80})[》”"]/)
    : null
  if (explicit) return shortTitle(explicit[1])
  for (const line of lines) {
    if (/https?:\/\//i.test(line)) continue
    const subject = line
      .replace(/^#{1,6}\s+/, '')
      .replace(/^(?:请帮我|请(?:你)?|帮我|麻烦(?:你)?)(?:去|来)?\s*/, '')
      .replace(/^(?:制作|生成|做|整理)(?:一份|一个|一套)?(?:关于|有关)?\s*/, '')
      .replace(/(?:的)?\s*(?:PPT|幻灯片|演示文稿)(?:[，,。\s].*)?$/i, '')
      .trim()
    if (subject && !/^(?:根据|基于|提取|抓取|读取|爬取|访问|打开|获取|解析)/.test(subject)) {
      return shortTitle(subject) || '未命名 PPT'
    }
  }
  return /https?:\/\//i.test(content) ? '网页内容解读' : '未命名 PPT'
}
