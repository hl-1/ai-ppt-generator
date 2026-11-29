import type { Parent, PhrasingContent, Root, RootContent } from 'mdast'
import type { WorkspaceArtifact } from './workspaceArtifacts'

export function artifactNames(current: WorkspaceArtifact[], history: WorkspaceArtifact[], removed: WorkspaceArtifact[]) {
  const names = new Map<string, string>()
  const blocked = new Set(removed.flatMap(({ filename, localPath }) => localPath ? [filename, localPath] : [filename]))
  for (const [index, artifacts] of [current, history].entries()) {
    const candidates = new Map<string, Set<string>>()
    for (const { filename, localPath, fileId } of artifacts) {
      for (const label of [filename, localPath]) {
        if (!label || label === '原文件') continue
        const urls = candidates.get(label) ?? new Set()
        urls.add(label === localPath ? label.split('/').map(encodeURIComponent).join('/')
          : '/documents/files/' + fileId + '/download')
        candidates.set(label, urls)
      }
    }
    for (const [label, urls] of candidates) {
      if (names.has(label) || (index > 0 && blocked.has(label))) continue
      if (urls.size === 1) names.set(label, urls.values().next().value!)
      else blocked.add(label)
    }
  }
  return names
}

export function remarkArtifactNames(names: Map<string, string>) {
  if (!names.size) return
  const alternatives = Array.from(names.keys()).sort((a, b) => b.length - a.length)
    .map((name) => name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')
  // ASCII word boundaries allow a filename to sit directly next to Chinese prose.
  const pattern = new RegExp('(?<![\\w./\\\\-])(' + alternatives + ')(?:(?::|#L)([1-9][0-9]{0,7}))?(?![\\w/\\\\-]|\\.[\\w.])', 'g')

  function links(value: string): PhrasingContent[] {
    const result: PhrasingContent[] = []
    let end = 0
    for (const { 0: label, 1: name, 2: line, index } of value.matchAll(pattern)) {
      if (index > end) result.push({ type: 'text', value: value.slice(end, index) })
      result.push({
        type: 'link',
        url: names.get(name)! + (line ? '#L' + line : ''),
        children: [{ type: 'text', value: label }],
      })
      end = index + label.length
    }
    if (end < value.length) result.push({ type: 'text', value: value.slice(end) })
    return result
  }

  function visit(node: Parent) {
    node.children = node.children.flatMap<RootContent>((child) => {
      if (child.type === 'text') return links(child.value)
      if (child.type === 'inlineCode') {
        const matched = links(child.value)
        return matched.length === 1 && matched[0].type === 'link' ? matched : [child]
      }
      if (child.type !== 'link' && child.type !== 'linkReference' && 'children' in child) visit(child)
      return [child]
    })
  }
  return (tree: Root) => visit(tree)
}
