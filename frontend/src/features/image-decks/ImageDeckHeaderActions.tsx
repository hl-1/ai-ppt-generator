import {
  ChevronDown,
  Download,
  FileText,
  Loader2,
  MoreHorizontal,
  Presentation,
  Square,
} from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { MenuItem, MenuPopover } from '@/components/ui/MenuPopover'

export interface ImageDeckAction {
  label: string
  onSelect: () => void
  disabled?: boolean
  pending?: boolean
  hint?: string
  kind?: 'cancel'
}

export function ImageDeckHeaderActions({
  primary,
  secondary,
  exportDisabled,
  exporting,
  onExport,
  moreActions,
}: {
  primary?: ImageDeckAction
  secondary?: ImageDeckAction
  exportDisabled: boolean
  exporting: boolean
  onExport: (format: 'pptx' | 'pdf') => void
  moreActions: ImageDeckAction[]
}) {
  return (
    <div className="flex shrink-0 items-center gap-2">
      {primary?.pending ? <span role="status" className="inline-flex max-w-36 items-center gap-1.5 text-xs text-ink-muted">
        <Loader2 className="size-3.5 shrink-0 animate-spin" /><span className="truncate">{primary.label}</span>
      </span> : primary && (
        <Button size="sm" disabled={primary.disabled} onClick={primary.onSelect}>
          {primary.pending && <Loader2 className="size-3.5 animate-spin" />}
          {primary.label}
        </Button>
      )}
      {secondary?.kind === 'cancel' && <button type="button" aria-label="停止当前任务" title="停止当前任务" disabled={secondary.disabled}
        onClick={secondary.onSelect} className="workspace-icon-button disabled:opacity-40">
        {secondary.pending ? <Loader2 className="size-4 animate-spin" /> : <Square className="size-3.5" />}
      </button>}
      {(!exportDisabled || exporting) && <MenuPopover
        label="导出演示文稿"
        className="w-64"
        trigger={({ open, toggle }) => (
          <Button
            size="sm"
            variant={primary ? 'ghost' : 'primary'}
            aria-haspopup="menu"
            aria-expanded={open}
            disabled={exportDisabled}
            onClick={toggle}
          >
            {exporting ? (
              <Loader2 className="size-4 animate-spin" />
            ) : (
              <Download className="size-4" />
            )}
            导出
            <ChevronDown className="size-3.5" />
          </Button>
        )}
      >
        {({ close }) => (
          <>
            <MenuItem
              icon={Presentation}
              disabled={exportDisabled}
              hint="包含完整页面图片与演讲备注"
              onSelect={() => {
                close()
                onExport('pptx')
              }}
            >
              PowerPoint（.pptx）
            </MenuItem>
            <MenuItem
              icon={FileText}
              disabled={exportDisabled}
              hint="适合阅读与分享"
              onSelect={() => {
                close()
                onExport('pdf')
              }}
            >
              PDF 文档（.pdf）
            </MenuItem>
          </>
        )}
      </MenuPopover>}
      <MenuPopover
        label="更多操作"
        className="w-64"
        trigger={({ open, toggle }) => (
          <button
            type="button"
            aria-label="更多操作"
            aria-haspopup="menu"
            aria-expanded={open}
            onClick={toggle}
            className="workspace-icon-button"
          >
            <MoreHorizontal className="size-4.5" />
          </button>
        )}
      >
        {({ close }) =>
          [...(secondary && secondary.kind !== 'cancel' ? [secondary] : []), ...moreActions].map((action) => (
            <MenuItem
              key={action.label}
              disabled={action.disabled}
              hint={action.hint}
              onSelect={() => {
                close()
                action.onSelect()
              }}
            >
              {action.label}
            </MenuItem>
          ))
        }
      </MenuPopover>
    </div>
  )
}
