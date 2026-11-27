import { CircleAlert, ListChecks, Loader2 } from 'lucide-react'
import type { ReactNode } from 'react'
import { MenuPopover } from '@/components/ui/MenuPopover'
import { cn } from '@/lib/utils'

export function TaskProgressPopover({
  running,
  failed,
  children,
}: {
  running?: boolean
  failed?: boolean
  children: (close: () => void) => ReactNode
}) {
  const label = '任务进度'
  const Icon = failed ? CircleAlert : running ? Loader2 : ListChecks

  return (
    <MenuPopover
      label={label}
      panelRole="dialog"
      rootClassName="static shrink-0"
      className="workspace-task-progress"
      trigger={({ open, toggle }) => (
        <button
          type="button"
          aria-label={label}
          aria-haspopup="dialog"
          aria-expanded={open}
          title={label}
          className={cn('workspace-icon-button', open && 'bg-surface-soft')}
          onClick={toggle}
        >
          <Icon aria-hidden="true" className={cn('size-4.5', failed ? 'text-negative' : running && 'animate-spin text-accent')} />
        </button>
      )}
    >
      {({ close }) => children(close)}
    </MenuPopover>
  )
}
