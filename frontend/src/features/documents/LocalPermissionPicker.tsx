import { Check, ChevronDown, ShieldCheck, ShieldAlert, Shield } from 'lucide-react'
import { MenuPopover } from '@/components/ui/MenuPopover'
import type { LocalPermission } from './api'

const modes = {
  ask: { label: '请求审批', description: '每次操作前确认目标和操作', icon: Shield },
  auto: { label: '自动审批', description: '明确的读取、保存和建目录自动执行，删除需确认', icon: ShieldCheck },
  full: { label: '完整访问', description: '授权目录内明确的读取、保存和建目录可直接执行，删除仍需确认', icon: ShieldAlert },
} as const

export function LocalPermissionPicker({ value, onChange, root, disabled }: {
  value: LocalPermission; onChange: (value: LocalPermission) => void; root: string; disabled?: boolean
}) {
  const Icon = modes[value].icon
  return <MenuPopover label="本地文件权限" align="left" side="top" className="w-[min(22rem,calc(100vw-3rem))] p-2"
    trigger={({ open, toggle }) => <button type="button" disabled={disabled} aria-haspopup="menu" aria-expanded={open}
      onClick={toggle} className="flex shrink-0 items-center gap-1.5 rounded-lg px-2 py-1.5 text-xs text-ink-soft hover:bg-surface-soft disabled:opacity-40">
      <Icon className={value === 'full' ? 'size-4 text-amber-600' : 'size-4'} />{modes[value].label}<ChevronDown className="size-3" />
    </button>}>
    {({ close }) => <>
      <div className="border-b border-line px-2 py-2">
        <p className="text-xs font-medium text-ink-soft">本地文件权限</p>
        <p className="mt-1 break-all text-xs text-ink-muted" title={root}>{root}</p>
      </div>
      {(Object.keys(modes) as LocalPermission[]).map((mode) => {
        const item = modes[mode]
        return <button type="button" key={mode} role="menuitemradio" aria-checked={mode === value}
          className="flex w-full items-start gap-2.5 rounded-lg px-2 py-2.5 text-left hover:bg-surface-soft aria-checked:bg-surface-soft"
          onClick={() => { onChange(mode); close() }}>
          <item.icon className="mt-0.5 size-4 shrink-0 text-ink-muted" />
          <span className="flex-1"><span className="block text-sm font-medium">{item.label}</span>
            <span className="mt-0.5 block text-xs leading-5 text-ink-muted">{item.description}</span></span>
          {mode === value && <Check className="mt-0.5 size-4 shrink-0 text-ink-soft" />}
        </button>
      })}
    </>}
  </MenuPopover>
}
