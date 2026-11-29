import { useLayoutEffect, useRef, type ReactNode } from 'react'
import { cn } from '@/lib/utils'
import { ConversationTaskLog } from './ConversationTasks'

type Position = { top: number; follow: boolean; anchor?: string; offset?: number }
const positions = new Map<string, Position>()

/** Project stages share a reading position; follow new content only at the bottom. */
export function ConversationLog({ projectId, children, className }: { projectId: string; children: ReactNode; className?: string }) {
  const scroll = useRef<HTMLDivElement>(null)
  const content = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const node = scroll.current!
    const body = content.current!
    let position = positions.get(projectId) ?? { top: 0, follow: true }
    let restoring = true
    const entries = () => Array.from(body.querySelectorAll<HTMLElement>('[data-conversation-entry]'))
    const restore = () => {
      if (position.follow) node.scrollTop = node.scrollHeight
      else {
        const anchor = entries().find((entry) => entry.dataset.conversationEntry === position.anchor)
        node.scrollTop = anchor
          ? node.scrollTop + anchor.getBoundingClientRect().top - node.getBoundingClientRect().top - (position.offset ?? 0)
          : position.top
      }
    }
    const save = () => {
      const top = node.getBoundingClientRect().top
      const anchor = entries().find((entry) => entry.getBoundingClientRect().bottom > top)
      position = { top: node.scrollTop, follow: node.scrollHeight - node.clientHeight - node.scrollTop < 64,
        anchor: anchor?.dataset.conversationEntry, offset: anchor ? anchor.getBoundingClientRect().top - top : undefined }
      positions.set(projectId, position)
    }
    const onScroll = () => { if (!restoring) save() }
    const onRead = () => { restoring = false; save() }
    restore()
    const observer = new ResizeObserver(() => {
      restoring = true
      restore()
      requestAnimationFrame(() => { restoring = false; save() })
    })
    observer.observe(body)
    node.addEventListener('scroll', onScroll)
    for (const type of ['wheel', 'touchstart', 'pointerdown', 'keydown']) node.addEventListener(type, onRead)
    return () => {
      save()
      observer.disconnect()
      node.removeEventListener('scroll', onScroll)
      for (const type of ['wheel', 'touchstart', 'pointerdown', 'keydown']) node.removeEventListener(type, onRead)
    }
  }, [projectId])
  return <div ref={scroll} role="log" aria-label="工作台对话" aria-live="polite" aria-relevant="additions text" className="conversation-scroll">
    <div ref={content} className={cn('space-y-5', className)}>{children}<ConversationTaskLog /></div>
  </div>
}
