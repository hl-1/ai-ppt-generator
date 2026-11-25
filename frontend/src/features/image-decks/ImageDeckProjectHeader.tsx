import { Check, CircleAlert, ListTodo, Loader2, MoreHorizontal } from 'lucide-react'
import type { ReactNode } from 'react'
import { SidebarToggle } from '@/components/AppShell'
import { PreviewToggle } from '@/components/WorkspaceLayout'
import { Button } from '@/components/ui/Button'
import { MenuItem, MenuPopover } from '@/components/ui/MenuPopover'
import { runIsActive, type AgentRun } from '@/features/agents/api'
import type { ProjectDetail } from '@/features/projects/types'
import { cn } from '@/lib/utils'
import { METHOD_NAMES } from './api'
import type { ImageDeckAction } from './ImageDeckHeaderActions'

export function ImageDeckProjectHeader({
  project, title, ready, busy, needsAttention, detail, primary, secondary, moreActions, runs, taskDetails,
}: {
  project: ProjectDetail
  title: string
  ready: boolean
  busy: boolean
  needsAttention: boolean
  detail: string
  primary?: ImageDeckAction
  secondary?: ImageDeckAction
  moreActions: ImageDeckAction[]
  runs: AgentRun[]
  taskDetails: ReactNode
}) {
  const status = busy ? '正在处理' : needsAttention ? '需要处理' : ready ? '已完成' : '等待生成'
  return (
    <header className="workspace-panel-header image-deck-project-header">
      <SidebarToggle />
      <h1 className="min-w-0 flex-1 break-words text-base font-medium leading-5" title={title}>{title}</h1>
      {primary && !primary.pending && (
        <Button size="sm" disabled={primary.disabled} onClick={primary.onSelect}>{primary.label}</Button>
      )}
      <MenuPopover label="文稿信息与操作" className="image-deck-project-menu w-72"
        trigger={({ open, toggle }) => (
          <button type="button" aria-label="文稿更多操作" title="文稿信息与操作" aria-haspopup="menu" aria-expanded={open}
            onClick={toggle} className="workspace-icon-button rounded-xl bg-surface-soft"><MoreHorizontal className="size-4.5" /></button>
        )}>
        {({ close }) => (
          <>
            <div role="presentation" className="border-b border-line px-4 py-4">
              <p className="mb-3 text-xs text-ink-muted">文稿信息</p>
              <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-xs leading-5">
                <dt className="text-ink-muted">生成方式</dt><dd>{METHOD_NAMES[project.generation_method]}</dd>
                <dt className="text-ink-muted">页面风格</dt><dd className="break-words">{project.skill_style}</dd>
                <dt className="text-ink-muted">页面规格</dt><dd>16:9 · {project.page_count} 页</dd>
              </dl>
            </div>
            {moreActions.map((item) => <MenuItem key={item.label} disabled={item.disabled} hint={item.hint}
              onSelect={() => { close(); item.onSelect() }}>{item.label}</MenuItem>)}
          </>
        )}
      </MenuPopover>
      <MenuPopover label="任务与进度" panelRole="dialog" className="image-deck-task-panel w-96"
        trigger={({ open, toggle }) => (
          <button type="button" aria-label="查看任务" title={`${status}：${detail}`} aria-haspopup="dialog" aria-expanded={open}
            onClick={toggle} className="workspace-icon-button relative">
            <ListTodo className="size-4.5" />
            {(busy || needsAttention) && <span className={cn('absolute right-0.5 top-0.5 size-1.5 rounded-full', busy ? 'animate-pulse bg-accent' : 'bg-warning')} />}
          </button>
        )}>
        {() => (
          <div className="max-h-[min(70vh,640px)] space-y-5 overflow-y-auto p-5 text-sm">
            <div>
              <h2 className="mb-3 font-medium">任务与进度</h2>
              <div className="flex items-center gap-2">
                {busy ? <Loader2 className="size-4 animate-spin text-accent" /> : needsAttention ? <CircleAlert className="size-4 text-warning" /> : ready ? <Check className="size-4 text-positive" /> : null}
                <span>{status}</span>
              </div>
              <p className="mt-2 text-xs leading-6 text-ink-muted">{detail}</p>
              {(primary || secondary) && <div className="mt-3 flex flex-wrap gap-2">
                {primary && <Button size="sm" disabled={primary.disabled} onClick={primary.onSelect}>
                  {primary.pending && <Loader2 className="size-3.5 animate-spin" />}{primary.label}
                </Button>}
                {secondary && <Button size="sm" variant="ghost" disabled={secondary.disabled} onClick={secondary.onSelect}>
                  {secondary.pending && <Loader2 className="size-3.5 animate-spin" />}{secondary.label}
                </Button>}
              </div>}
            </div>
            {taskDetails}
            {!!runs.length && <div className="space-y-3 border-t border-line pt-4">
              <h3 className="text-xs text-ink-muted">最近任务</h3>
              {runs.slice(0, 5).map((run) => <div key={run.id} className="flex items-start gap-2 text-xs leading-5">
                {runIsActive(run) ? <Loader2 className="mt-0.5 size-3.5 shrink-0 animate-spin text-accent" /> : run.status === 'completed' ? <Check className="mt-0.5 size-3.5 shrink-0 text-positive" /> : <CircleAlert className="mt-0.5 size-3.5 shrink-0 text-ink-muted" />}
                <span className="min-w-0 flex-1 break-words line-clamp-2" title={run.instruction}>{run.instruction || ({ prepare: '准备文案与讲稿', sample: '生成代表样张', all: '生成演示文稿', slide: '重新生成本页', repair: '批量修复页面', edit: '修改页面', review: '复核已有图片与来源' }[run.input.image_action ?? 'all'])}</span>
                <span className="shrink-0 text-ink-muted">{runIsActive(run) ? run.status === 'waiting_user' ? '等待确认' : '进行中' : run.status === 'completed' ? '已完成' : run.status === 'cancelled' ? '已取消' : '未完成'}</span>
              </div>)}
            </div>}
          </div>
        )}
      </MenuPopover>
      <span role="status" aria-label="创作状态" aria-live="polite" className="sr-only">{status} · {detail}</span>
      <PreviewToggle />
    </header>
  )
}
