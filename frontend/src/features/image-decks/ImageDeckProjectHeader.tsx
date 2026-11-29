import { MoreHorizontal } from 'lucide-react'
import type { ReactNode } from 'react'
import { SidebarToggle } from '@/components/AppShell'
import { WorkbenchReturn } from '@/features/workbench/WorkbenchReturn'
import { PreviewToggle } from '@/components/WorkspaceLayout'
import { MenuItem, MenuPopover } from '@/components/ui/MenuPopover'
import type { AgentRun } from '@/features/agents/api'
import type { ProjectDetail } from '@/features/projects/types'
import type { ImageDeckAction } from './ImageDeckHeaderActions'

export function ImageDeckProjectHeader({
  project, title, moreActions,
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
  taskDetails?: ReactNode
}) {
  return (
    <header className="workspace-panel-header image-deck-project-header">
      <SidebarToggle />
      <h1 className="min-w-0 flex-1 break-words text-base font-medium leading-5" title={title}>{title}</h1>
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
                <dt className="text-ink-muted">生成方式</dt><dd>{project.presentation?.name ?? project.generation_method}</dd>
                <dt className="text-ink-muted">页面风格</dt><dd className="break-words">{project.skill_style}</dd>
                <dt className="text-ink-muted">页面规格</dt><dd>16:9 · {project.page_count} 页</dd>
              </dl>
            </div>
            {moreActions.map((item) => <MenuItem key={item.label} disabled={item.disabled} hint={item.hint}
              onSelect={() => { close(); item.onSelect() }}>{item.label}</MenuItem>)}
          </>
        )}
      </MenuPopover>
      <WorkbenchReturn />
      <PreviewToggle />
    </header>
  )
}
