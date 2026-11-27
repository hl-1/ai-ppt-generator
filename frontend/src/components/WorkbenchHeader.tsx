import { ListTree } from 'lucide-react'
import type { ReactNode } from 'react'
import { PreviewToggle, WorkspaceHeaderActions } from '@/components/WorkspaceLayout'

/** 大纲预览顶栏，项目切换由外层历史导航负责。 */
export function WorkbenchHeader({
  title,
  meta,
  children,
}: {
  title: string
  meta?: ReactNode
  children?: ReactNode
}) {
  return (
    <header className="workspace-panel-header">
      <ListTree className="size-4 shrink-0 text-accent" />

      <div className="flex min-w-0 flex-1 items-center gap-3">
        <h2 className="shrink-0 text-base font-semibold tracking-tight" title={title}>
          大纲预览
        </h2>
        <span className="workspace-header-meta hidden sm:contents">{meta}</span>
      </div>

      <div className="ml-auto flex items-center gap-2">{children}</div>
      <WorkspaceHeaderActions placement="preview" />
      <PreviewToggle placement="preview" />
    </header>
  )
}
