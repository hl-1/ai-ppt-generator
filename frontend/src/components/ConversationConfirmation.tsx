import { useRef, useState } from 'react'
import { ArrowRight, Loader2 } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Dialog } from '@/components/ui/Dialog'
import { cn } from '@/lib/utils'

interface Choice {
  label: string
  disabled?: boolean
  dismiss?: boolean
  onSelect: () => void
}

export function ConversationConfirmation({ title, description, choices, busy, notice, error }: {
  title: string
  description?: string
  choices: Choice[]
  busy?: boolean
  notice?: string | null
  error?: string | null
}) {
  const [open, setOpen] = useState(true)
  const trigger = useRef<HTMLButtonElement>(null)

  const close = (restoreFocus = true) => {
    if (busy) return
    setOpen(false)
    if (restoreFocus) window.requestAnimationFrame(() => trigger.current?.focus())
  }

  if (!open) return (
    <div className="shrink-0 border-t border-line bg-surface px-4 py-2 text-right">
      <Button ref={trigger} type="button" size="sm" variant="ghost" aria-haspopup="dialog" onClick={() => setOpen(true)}>
        {title}<ArrowRight aria-hidden="true" className="size-3.5" />
      </Button>
    </div>
  )

  return <Dialog title={title} description={description} onClose={() => close()} withinConversation className="rounded-2xl">
    <div className="space-y-1.5" role="group" aria-label="选择下一步">
      {choices.map((choice, index) => (
        <button key={choice.label} type="button" disabled={busy || choice.disabled}
          className={cn('flex w-full items-center justify-between gap-3 rounded-lg border border-line px-3 py-2.5 text-left text-sm transition-colors hover:bg-surface-soft disabled:opacity-45',
            index === 0 && 'border-accent/30 bg-accent-soft/45 text-ink')}
          onClick={() => { if (choice.dismiss) close(false); choice.onSelect() }}>
          <span>{choice.label}</span>
          {busy && index === 0 && <Loader2 aria-hidden="true" className="size-3.5 shrink-0 animate-spin" />}
        </button>
      ))}
    </div>
    {notice && <p role="status" className="mt-3 text-xs leading-5 text-ink-muted">{notice}</p>}
    {error && <p role="alert" className="mt-3 text-sm leading-5 text-negative">{error}</p>}
  </Dialog>
}
