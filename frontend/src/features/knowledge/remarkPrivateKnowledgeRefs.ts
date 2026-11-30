import type { Parent, Root, RootContent } from 'mdast'

/** Internal evidence IDs remain in the audit record, never in the user-facing prose. */
export function remarkPrivateKnowledgeRefs() {
  function visit(node: Parent) {
    node.children = node.children.flatMap<RootContent>((child) => {
      if (child.type === 'text') return [{ ...child, value: child.value.replace(
        /\[(?:K\d+)(?:[，,、;；][^\]\n]*)?\]/g, '',
      ) }]
      if (child.type !== 'link' && 'children' in child) visit(child)
      return [child]
    })
  }
  return (tree: Root) => visit(tree)
}
