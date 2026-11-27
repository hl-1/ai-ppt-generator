import { Check, ChevronDown, Image, Layers, Loader2, Palette, RefreshCw, Sparkles } from 'lucide-react'
import { MenuPopover } from '@/components/ui/MenuPopover'
import { getTheme, themeList } from '@/render/design'
import { cn } from '@/lib/utils'
import { type GenerationMethod, useGenerationMethods } from './api'

const NATIVE_METHOD = {
  id: 'native',
  label: '可编辑',
  hint: '内容可自由编辑',
  icon: Layers,
  color: 'text-accent',
  defaultStyle: null,
}

function ThemeSwatch({ themeId }: { themeId: string }) {
  const { palette } = getTheme(themeId)
  return <span aria-hidden="true" className="create-theme-swatch">
    {[palette.accent, palette.surface, palette.background].map((color, index) => (
      <span key={index} style={{ backgroundColor: color }} />
    ))}
  </span>
}

export function GenerationPicker({
  method,
  style,
  themeId,
  onThemeChange,
  onChange,
  disabled = false,
}: {
  method: GenerationMethod
  style: string | null
  themeId: string
  onThemeChange: (themeId: string) => void
  onChange: (method: GenerationMethod, style: string | null) => void
  disabled?: boolean
}) {
  const options = useGenerationMethods()
  const current = options.data?.find((item) => item.id === method)
  const native = method === 'native'
  const styles = native ? themeList : current?.styles ?? []
  const unavailable = !native && !styles.length
  const selectedStyle = styles.find((item) => item.id === (native ? themeId : style))
  const styleLabel = unavailable
    ? options.isPending ? '正在加载风格…' : '风格暂不可用'
    : selectedStyle?.name ?? '选择风格'
  const methods = [
    NATIVE_METHOD,
    ...(options.data ?? []).map((item) => ({
      id: item.id,
      label: item.name,
      hint: item.description,
      icon: item.sample_required ? Sparkles : Image,
      color: item.sample_required ? 'text-violet-500/80' : 'text-ink-muted',
      defaultStyle: item.default_style,
    })),
  ]
  const selectedMethod = methods.find((item) => item.id === method) ?? {
    label: method, icon: Image, color: 'text-ink-muted',
  }
  const MethodIcon = selectedMethod.icon

  return <div className="create-composer-pickers" aria-label="生成方式与风格">
    <MenuPopover label="生成方式" align="left" side="top" className="create-picker-menu create-method-menu"
      trigger={({ open, toggle }) => (
        <button type="button" disabled={disabled} onClick={toggle}
          aria-label={`生成方式：${selectedMethod.label}`} aria-haspopup="menu" aria-expanded={open}
          className="create-composer-control" data-open={open || undefined}>
          <MethodIcon aria-hidden="true" className={cn('size-4 shrink-0', selectedMethod.color)} />
          <span className="truncate">{selectedMethod.label}</span>
          <ChevronDown aria-hidden="true" className="size-3 shrink-0 text-ink-muted" />
        </button>
      )}>
      {({ close }) => <div className="p-1.5">
        {methods.map(({ id, label, hint, icon: Icon, color, defaultStyle }) => (
          <button key={id} type="button" role="menuitemradio" aria-checked={method === id}
            disabled={disabled} className="create-picker-option"
            onClick={() => {
              if (id !== method) onChange(id, defaultStyle)
              close()
            }}>
            <Icon aria-hidden="true" className={cn('size-4.5 shrink-0', color)} />
            <span className="min-w-0 flex-1">
              <span className="block text-[13px] font-medium">{label}</span>
              <span className="mt-0.5 block text-xs text-ink-muted">{hint}</span>
            </span>
            {method === id && <Check aria-hidden="true" className="size-4 shrink-0" />}
          </button>
        ))}
      </div>}
    </MenuPopover>
    <MenuPopover key={method} label="页面风格" align="right" side="top" className="create-picker-menu create-style-menu"
      trigger={({ open, toggle }) => (
        <button type="button" disabled={disabled} onClick={toggle} title={styleLabel}
          aria-label={`页面风格：${styleLabel}`} aria-haspopup="menu" aria-expanded={open}
          aria-busy={!native && options.isFetching} className="create-composer-control create-style-control" data-open={open || undefined}>
          {native ? <ThemeSwatch themeId={themeId} />
            : options.isPending ? <Loader2 aria-hidden="true" className="size-4 shrink-0 animate-spin" />
              : <Palette aria-hidden="true" className="size-4 shrink-0 text-ink-muted" />}
          <span className="truncate">{styleLabel}</span>
          <ChevronDown aria-hidden="true" className="size-3 shrink-0 text-ink-muted" />
        </button>
      )}>
      {({ close }) => <div className="p-1.5">
        {unavailable ? <p role="status" className="px-3 py-4 text-xs text-ink-muted">{styleLabel}</p>
          : styles.map((item) => (
            <button key={item.id} type="button" role="menuitemradio" aria-checked={selectedStyle?.id === item.id}
              disabled={disabled} className="create-picker-option"
              onClick={() => {
                if (native) onThemeChange(item.id)
                else onChange(method, item.id)
                close()
              }}>
              {native && <ThemeSwatch themeId={item.id} />}
              <span className="min-w-0 flex-1 text-[13px]">{item.name}</span>
              {selectedStyle?.id === item.id && <Check aria-hidden="true" className="size-4 shrink-0" />}
            </button>
          ))}
        {!native && options.isError && <div className="border-t border-line px-3 py-2 text-xs">
          <p role="alert" className="mb-2 text-negative">风格加载失败，请重试。</p>
          <button type="button" role="menuitem" disabled={disabled || options.isFetching}
            onClick={() => void options.refetch()} className="flex items-center gap-1.5 text-ink-soft disabled:opacity-50">
            <RefreshCw aria-hidden="true" className={cn('size-3', options.isFetching && 'animate-spin')} />重新加载风格
          </button>
        </div>}
      </div>}
    </MenuPopover>
  </div>
}
