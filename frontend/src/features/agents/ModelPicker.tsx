import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, ChevronDown, Loader2 } from 'lucide-react'
import { request } from '@/api/client'
import { MenuPopover } from '@/components/ui/MenuPopover'
import { errorMessage } from '@/lib/errors'
import { cn } from '@/lib/utils'

type ModelSelection = {
  enabled: boolean
  active: string
  reasoning_effort: string | null
  options: { id: string; label: string; reasoning_effort: string | null }[]
  config_error?: string | null
}

const selectionKey = ['model-selection'] as const
const reasoningLabels: Record<string, string> = {
  none: '无', minimal: '极轻', low: '轻度', medium: '中等', high: '高', xhigh: '极高',
}

export function ModelPicker({ disabled }: { disabled?: boolean }) {
  const cache = useQueryClient()
  const query = useQuery({
    queryKey: selectionKey,
    queryFn: () => request<ModelSelection>('/model-selection'),
    staleTime: 15_000,
    refetchInterval: 3000,
    refetchOnWindowFocus: 'always',
  })
  const update = useMutation({
    mutationKey: selectionKey,
    mutationFn: (model: string) => request<ModelSelection>('/model-selection', {
      method: 'PUT',
      body: JSON.stringify({ model }),
    }),
    onSuccess: (selection) => cache.setQueryData(selectionKey, selection),
  })
  const state = query.data
  if (!state?.enabled) return null
  const active = state.options.find((option) => option.id === state.active)
  const effort = state.reasoning_effort && (reasoningLabels[state.reasoning_effort] ?? state.reasoning_effort)

  return <MenuPopover label="选择模型" side="top" className="w-52 p-1.5"
    trigger={({ open, toggle }) => (
      <button type="button" aria-label={`选择模型，当前 ${active?.label} ${effort || ''}`}
        aria-haspopup="menu" aria-expanded={open} disabled={disabled || update.isPending}
        onClick={() => { update.reset(); void query.refetch(); toggle() }}
        className={cn(
          'flex h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full bg-surface-soft px-2.5 text-xs text-ink hover:bg-line/50 disabled:opacity-45',
          open && 'bg-line/50',
        )}>
        {active?.label}
        {effort && <span className="text-ink-muted">{effort}</span>}
        {update.isPending ? <Loader2 className="size-3 animate-spin" /> : <ChevronDown className="size-3 text-ink-muted" />}
      </button>
    )}>
    {({ close }) => <>
      <div className="px-2.5 py-1.5 text-xs text-ink-muted">项目模型</div>
      <div className="max-h-[min(55vh,24rem)] overflow-y-auto">
        {state.options.map((option) => (
          <button key={option.id} type="button" role="menuitemradio" aria-checked={option.id === state.active}
            disabled={update.isPending}
            onClick={() => {
              if (option.id === state.active) close()
              else update.mutate(option.id, { onSuccess: close })
            }}
            className="flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-sm text-ink hover:bg-surface-soft focus-visible:bg-surface-soft disabled:opacity-60">
            <span className="flex items-center gap-1.5">
              {option.label}
              {option.reasoning_effort && <span className="text-xs text-ink-muted">
                {reasoningLabels[option.reasoning_effort] ?? option.reasoning_effort}
              </span>}
            </span>
            {option.id === state.active && <Check className="size-4 shrink-0 text-accent" />}
          </button>
        ))}
      </div>
      {update.isError && <p role="alert" className="px-2.5 py-1.5 text-xs text-negative">{errorMessage(update.error)}</p>}
      {state.config_error && <p role="alert" className="px-2.5 py-1.5 text-xs text-negative">{state.config_error}</p>}
    </>}
  </MenuPopover>
}
