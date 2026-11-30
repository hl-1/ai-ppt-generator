import type { PresentationHistoryItem } from './api'

/** Only links backed by this result's owned inventory may open a historical preview. */
export function historyPreviewItem(href: string | undefined, items: PresentationHistoryItem[] = []) {
  return href ? items.find((item) => item.href === href) : undefined
}
