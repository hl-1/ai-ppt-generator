import { ChevronDown, Image, Layers, Loader2, RefreshCw, Sparkles } from 'lucide-react'
import { cn } from '@/lib/utils'
import { type GenerationMethod, useGenerationMethods } from './api'

const METHODS = [
  {
    id: 'native',
    label: '可编辑',
    name: '标准可编辑',
    hint: '自由编辑内容',
    icon: Layers,
  },
  {
    id: 'baoyu-slide-deck',
    label: 'Baoyu',
    name: 'Baoyu 幻灯片',
    hint: '17 种视觉风格',
    icon: Image,
  },
  {
    id: 'codex-ppt',
    label: 'Codex PPT',
    name: 'Codex 图片 PPT',
    hint: '先确认样张',
    icon: Sparkles,
  },
] as const

export function GenerationPicker({
  method,
  style,
  onChange,
  disabled = false,
}: {
  method: GenerationMethod
  style: string | null
  onChange: (method: GenerationMethod, style: string | null) => void
  disabled?: boolean
}) {
  const options = useGenerationMethods()
  const current = options.data?.find((item) => item.id === method)
  const unavailable = !current || !current.styles.length

  return (
    <section aria-label="生成方式与风格" className="space-y-2.5">
      <div className="flex items-center gap-2.5">
        <span className="shrink-0 text-[11px] font-medium text-ink-muted">生成方式</span>
        <div
          role="group"
          aria-label="生成方式"
          className="grid min-w-0 flex-1 grid-cols-3 gap-1 rounded-lg bg-surface-soft p-1"
        >
          {METHODS.map(({ id, label, name, hint, icon: Icon }) => (
            <button
              key={id}
              type="button"
              aria-pressed={method === id}
              aria-label={name}
              title={`${name} · ${hint}`}
              disabled={disabled}
              onClick={() => {
                if (id === method) return
                onChange(
                  id,
                  id === 'native' ? null : id === 'baoyu-slide-deck' ? 'blueprint' : '清爽专业风',
                )
              }}
              className={cn(
                'flex min-w-0 items-center justify-center gap-1 rounded-md border px-1 py-1.5 transition-colors disabled:opacity-50',
                'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent',
                method === id
                  ? 'border-accent/20 bg-white text-accent shadow-sm'
                  : 'border-transparent text-ink-muted hover:text-ink',
              )}
            >
              <Icon aria-hidden className="size-3 shrink-0" />
              <span className="text-[11px] font-medium leading-5 whitespace-nowrap">{label}</span>
            </button>
          ))}
        </div>
      </div>
      {method !== 'native' && (
        <div>
          <div className="flex items-center gap-2.5">
            <label
              htmlFor="skill-style"
              className="shrink-0 text-[11px] font-medium text-ink-muted"
            >
              页面风格
            </label>
            <div className="relative min-w-0 flex-1">
              <select
                id="skill-style"
                aria-label="页面风格"
                aria-busy={options.isFetching}
                className="h-8 w-full appearance-none rounded-lg border border-line bg-surface py-1 pr-8 pl-2.5 text-xs text-ink disabled:text-ink-muted"
                disabled={disabled || unavailable}
                value={unavailable ? '' : (style ?? '')}
                onChange={(event) => onChange(method, event.target.value)}
              >
                {unavailable ? (
                  <option value="">{options.isPending ? '正在加载风格…' : '风格暂不可用'}</option>
                ) : (
                  current.styles.map((item) => (
                    <option value={item.id} key={item.id}>
                      {item.name}
                    </option>
                  ))
                )}
              </select>
              {options.isFetching && unavailable ? (
                <Loader2
                  aria-hidden
                  className="pointer-events-none absolute top-2.5 right-2.5 size-3 animate-spin text-ink-muted"
                />
              ) : (
                <ChevronDown
                  aria-hidden
                  className="pointer-events-none absolute top-2.5 right-2.5 size-3 text-ink-muted"
                />
              )}
            </div>
          </div>
          <p className="mt-1.5 text-[10px] leading-4 text-ink-muted">
            {method === 'codex-ppt'
              ? '先确认样张，再生成整份图片页面'
              : '生成整页图片，可逐页调整要求重新生成'}
          </p>
          {options.isError && (
            <div
              role="alert"
              className="mt-2 flex items-center justify-between gap-2 rounded-lg bg-negative/5 px-2.5 py-2 text-xs text-negative"
            >
              <span>风格加载失败，请重试。</span>
              <button
                type="button"
                disabled={options.isFetching}
                className="inline-flex shrink-0 items-center gap-1 font-medium disabled:opacity-50"
                onClick={() => void options.refetch()}
              >
                <RefreshCw className={cn('size-3', options.isFetching && 'animate-spin')} />
                重试
              </button>
            </div>
          )}
        </div>
      )}
    </section>
  )
}
