import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { ConversationTurn } from './ConversationTurn'
import { ActivityDisclosure } from '@/features/agents/ExecutionActivity'
import { useExecutionDisclosure } from '@/features/agents/useExecutionDisclosure'
import { useActivityClock } from '@/features/agents/useActivityClock'
import { formatActivityDuration } from '@/features/agents/activity'
import { errorMessage } from '@/lib/errors'
import { createPortal } from 'react-dom'
import { ConversationTaskContext, useConversationTasks, type ConversationRequest as Task, type RequestDescription as TaskRequest } from './conversationTaskContext'

/** Keep request records when an editor panel closes; only real responses settle them. */
export function ConversationTasksProvider({ scope, children }: { scope: string; children: ReactNode }) {
  const [tasks, setTasks] = useState<Task[]>([])
  const [revision, setRevision] = useState(0)
  const [host, setHost] = useState<HTMLDivElement | null>(null)
  const reveal = useCallback(() => setRevision((value) => value + 1), [])
  const track = useCallback(async <T,>(request: TaskRequest, operation: () => Promise<T>): Promise<T> => {
    const id = crypto.randomUUID()
    setTasks((items) => [...items, { id, scope, title: request.title, status: 'running', started: Date.now() }])
    reveal()
    try {
      const result = await operation()
      setTasks((items) => items.map((task) => task.id === id ? { ...task, status: 'completed', finished: Date.now(), message: request.completed ?? '处理完成。' } : task))
      return result
    } catch (cause) {
      setTasks((items) => items.map((task) => task.id === id ? { ...task, status: 'failed', finished: Date.now(), message: errorMessage(cause) } : task))
      throw cause
    }
  }, [scope, reveal])
  return <ConversationTaskContext value={{ tasks: tasks.filter((task) => task.scope === scope), revision, host, setHost, track, reveal }}>{children}</ConversationTaskContext>
}

/** Live execution feedback from a preview/editor always belongs to the chat log. */
export function ConversationProcessPortal({ children }: { children: ReactNode }) {
  const { host } = useConversationTasks()
  return host ? createPortal(children, host) : null
}

export function ConversationProcessPanel({ title, description, onClose, footer, children }: {
  title: string; description?: string; onClose: () => void; footer?: ReactNode; children: ReactNode;
}) {
  const { reveal } = useConversationTasks()
  useEffect(() => { reveal() }, [reveal])
  return <ConversationProcessPortal><section aria-label={title} className="space-y-4 rounded-xl border border-line bg-surface p-4">
    <header className="flex items-start justify-between gap-3"><div><h2 className="text-sm font-medium">{title}</h2>
      {description && <p className="mt-1 text-xs text-ink-muted">{description}</p>}</div>
      <button type="button" onClick={onClose} className="shrink-0 text-xs text-ink-muted">关闭{title}</button>
    </header>
    {children}
    {footer && <footer className="flex flex-wrap items-center gap-3">{footer}</footer>}
  </section></ConversationProcessPortal>
}

export function ConversationTaskLog() {
  const { tasks, setHost } = useConversationTasks()
  return <><div ref={setHost} className="space-y-4" data-conversation-processes />{tasks.map((task) => <article key={task.id} data-conversation-entry={`request:${task.id}`} className="space-y-3">
    <p className="text-sm font-medium">{task.title}</p>
    <TaskRecord task={task} />
  </article>)}</>
}

function TaskRecord({ task }: { task: Task }) {
  const { open, onOpenChange } = useExecutionDisclosure(`request:${task.id}`)
  const active = task.status === 'running'
  const now = useActivityClock(active)
  const duration = formatActivityDuration(Math.max(0, Math.floor(((task.finished ?? now) - task.started) / 1000)))
  return <ConversationTurn status={task.status} progress={task.title} activity={
    <ActivityDisclosure status={task.status} active={active} open={open} onOpenChange={onOpenChange} duration={duration}>
      <p className="activity-line text-ink-muted">{task.title}</p>
    </ActivityDisclosure>
  }>
    {task.message && <p role={task.status === 'failed' ? 'alert' : undefined} className={task.status === 'failed' ? 'text-sm text-negative' : 'text-sm text-ink-soft'}>{task.message}</p>}
  </ConversationTurn>
}
