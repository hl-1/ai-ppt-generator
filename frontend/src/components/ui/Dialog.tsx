import { X } from 'lucide-react'
import { type ReactNode, type RefObject, useEffect, useId, useRef } from 'react'
import { cn } from '@/lib/utils'

/** 轻量模态：只做遮罩、Esc、滚动锁与标题关联，样式交给调用方 */
export function Dialog({
  title,
  description,
  onClose,
  children,
  footer,
  className,
  withinConversation = false,
  initialFocusRef,
}: {
  title: string
  description?: string
  onClose: () => void
  children: ReactNode
  footer?: ReactNode
  className?: string
  withinConversation?: boolean
  initialFocusRef?: RefObject<HTMLInputElement | null>
}) {
  const titleId = useId()
  const dialogRef = useRef<HTMLDivElement>(null)
  const closeRef = useRef<HTMLButtonElement>(null)
  const onCloseRef = useRef(onClose)
  onCloseRef.current = onClose

  useEffect(() => {
    if (initialFocusRef?.current) {
      initialFocusRef.current.focus()
      initialFocusRef.current.select()
    } else closeRef.current?.focus()
    const previous = document.body.style.overflow
    if (!withinConversation) document.body.style.overflow = 'hidden'
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && (!withinConversation || dialogRef.current?.contains(document.activeElement))) {
        onCloseRef.current()
      }
    }
    document.addEventListener('keydown', onKeyDown)
    return () => {
      if (!withinConversation) document.body.style.overflow = previous
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [withinConversation, initialFocusRef])

  return (
    <div className={cn('inset-0 z-50 flex justify-center p-4', withinConversation ? 'absolute items-end' : 'fixed items-center')}>
      <button
        type="button"
        aria-label="关闭"
        aria-hidden="true"
        tabIndex={-1}
        onClick={onClose}
        className={cn('absolute inset-0 cursor-default', withinConversation ? 'bg-ink/10' : 'bg-ink/25 backdrop-blur-sm')}
      />
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal={!withinConversation}
        aria-labelledby={titleId}
        onKeyDown={withinConversation ? (event) => {
          if (event.key !== 'Tab') return
          const focusable = event.currentTarget.querySelectorAll<HTMLElement>('button:not([disabled])')
          const first = focusable[0]
          const last = focusable[focusable.length - 1]
          if (event.shiftKey && document.activeElement === first) {
            event.preventDefault()
            last?.focus()
          } else if (!event.shiftKey && document.activeElement === last) {
            event.preventDefault()
            first?.focus()
          }
        } : undefined}
        className={cn(
          'relative flex w-full max-w-xl flex-col overflow-hidden rounded-3xl',
          withinConversation ? 'max-h-full' : 'max-h-[85vh]',
          'border border-line bg-surface shadow-pop',
          className,
        )}
      >
        <div className="flex items-start gap-4 px-6 pt-5 pb-4">
          <div className="min-w-0 flex-1">
            <h2 id={titleId} className="text-lg font-semibold tracking-tight">
              {title}
            </h2>
            {description && <p className="mt-1 text-sm leading-6 text-ink-muted">{description}</p>}
          </div>
          <button
            ref={closeRef}
            type="button"
            aria-label="关闭"
            onClick={onClose}
            className="grid size-8 shrink-0 place-items-center rounded-lg text-ink-muted transition-colors hover:bg-surface-soft hover:text-ink"
          >
            <X className="size-4" />
          </button>
        </div>

        <div className="scrollbar-slim min-h-0 flex-1 overflow-auto px-6 pb-5">{children}</div>

        {footer && (
          <div className="flex items-center justify-end gap-3 border-t border-line px-6 py-4">
            {footer}
          </div>
        )}
      </div>
    </div>
  )
}
