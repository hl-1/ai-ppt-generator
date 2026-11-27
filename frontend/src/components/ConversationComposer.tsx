import { ArrowUp, Loader2, Package, Paperclip, Plus, X } from 'lucide-react'
import { useIsMutating } from '@tanstack/react-query'
import { useId, useRef, useState, type ChangeEvent, type ReactNode, type RefObject } from 'react'
import { MenuItem, MenuPopover } from '@/components/ui/MenuPopover'
import { ACCEPTED_UPLOAD } from '@/features/projects/types'
import { useGenerationMethods } from '@/features/image-decks/api'
import { ModelPicker } from '@/features/agents/ModelPicker'
import { useStartConversation } from '@/features/agents/newConversationSeed'
import { matchingSkills, parseSkillCommand, type PresentationSkill } from '@/features/agents/skillCommands'

/** Shared composer for starting and continuing a presentation conversation. */
export function ConversationComposer({
  value, onChange, onSend, disabled, busy, placeholder, onFiles, selectedSkill, onSkillChange,
  sendLabel = '发送', canSend = !!value.trim(), ariaLabel = '对话输入',
  maxLength = 20100, beforeInput, textareaRef, hint,
}: {
  value: string
  onChange: (value: string) => void
  onSend: () => void
  disabled?: boolean
  busy?: boolean
  placeholder?: string
  onFiles?: (files: File[]) => void
  selectedSkill?: string
  onSkillChange?: (id: string | undefined) => void
  sendLabel?: string
  canSend?: boolean
  ariaLabel?: string
  maxLength?: number
  beforeInput?: ReactNode
  textareaRef?: RefObject<HTMLTextAreaElement | null>
  hint?: ReactNode
}) {
  const choosingModel = useIsMutating({ mutationKey: ['model-selection'] }) > 0
  const sendDisabled = !canSend || disabled || busy || choosingModel
  const localInput = useRef<HTMLTextAreaElement>(null)
  const input = textareaRef ?? localInput
  const files = useRef<HTMLInputElement>(null)
  const catalog = useGenerationMethods()
  const startConversation = useStartConversation()
  const commandListId = useId()
  const [highlight, setHighlight] = useState(0)
  const [dismissed, setDismissed] = useState(false)
  const skills = catalog.data ?? []
  const skill = skills.find((item) => item.id === selectedSkill)
  const matches = onSkillChange && !dismissed && !disabled && !busy ? matchingSkills(value, skills) : []
  const pick = (item: PresentationSkill) => {
    if (!onSkillChange) {
      startConversation({ skill: item.id })
      return
    }
    const parsed = parseSkillCommand(value, skills)
    if (parsed) onChange(parsed.instruction)
    else if (matches.length) onChange('')
    onSkillChange(item.id)
    setDismissed(true)
    input.current?.focus()
  }
  const upload = (event: ChangeEvent<HTMLInputElement>) => {
    const incoming = Array.from(event.target.files ?? [])
    event.target.value = ''
    if (!incoming.length) return
    if (onFiles) onFiles(incoming)
    else startConversation({ files: incoming })
  }
  return <div className="conversation-composer">
    <div className="relative mx-auto w-full max-w-3xl">
      {hint && <p className="mb-2 text-xs leading-5 text-ink-muted">{hint}</p>}
      {matches.length > 0 && <div className="absolute inset-x-0 bottom-full z-20 pb-2"><div id={commandListId} role="listbox" aria-label="选择 Skill"
        className="rounded-2xl border border-line bg-surface p-1.5 shadow-card">
        <p className="px-3 pt-2 pb-1.5 text-xs text-ink-muted">技能</p>
        {matches.map((skill, index) => <button type="button" key={skill.id} role="option"
          title={`/${skill.id} · ${skill.description}`}
          id={`${commandListId}-${index}`} aria-selected={Math.min(highlight, matches.length - 1) === index}
          onMouseDown={(event) => event.preventDefault()} onClick={() => pick(skill)}
          onMouseEnter={() => setHighlight(index)}
          className={`flex w-full items-center gap-2.5 rounded-xl px-3 py-2.5 text-left ${Math.min(highlight, matches.length - 1) === index ? 'bg-surface-soft' : 'hover:bg-surface-soft'}`}>
          <Package className="activity-entity-icon-skill size-4 shrink-0" />
          <span className="shrink-0 text-[13px] text-ink-soft">{skill.name}</span>
          <span className="min-w-0 truncate text-[13px] text-ink-muted">{skill.description}</span>
        </button>)}
      </div></div>}
      <div className="composer-box">
        {beforeInput}
        {skill && <span className="mb-2 inline-flex max-w-full items-center gap-1.5 rounded-lg bg-surface-soft px-2 py-1 text-xs text-ink-soft">
          <Package className="activity-entity-icon-skill size-3.5 shrink-0" />
          <span className="truncate">{skill.name}</span>
          <button type="button" aria-label={`移除 ${skill.name}`} disabled={disabled || busy}
            onClick={() => { onSkillChange?.(undefined); input.current?.focus() }}
            className="grid size-5 shrink-0 place-items-center rounded hover:bg-line disabled:opacity-40"><X className="size-3" /></button>
        </span>}
        <textarea ref={input} value={value} rows={3} maxLength={maxLength} disabled={disabled || busy}
          aria-label={ariaLabel} placeholder={placeholder ?? '描述你想做的 PPT…'}
          aria-controls={matches.length ? commandListId : undefined}
          aria-activedescendant={matches.length ? `${commandListId}-${Math.min(highlight, matches.length - 1)}` : undefined}
          onChange={(event) => { onChange(event.target.value); setHighlight(0); setDismissed(false) }}
          onKeyDown={(event) => {
            if (event.nativeEvent.isComposing) return
            if (matches.length && ['ArrowDown', 'ArrowUp'].includes(event.key)) {
              event.preventDefault()
              setHighlight((current) => (current + (event.key === 'ArrowDown' ? 1 : matches.length - 1)) % matches.length)
            } else if (matches.length && (event.key === 'Tab' || (event.key === 'Enter' && !event.shiftKey))) {
              event.preventDefault()
              pick(matches[Math.min(highlight, matches.length - 1)])
            } else if (event.key === 'Escape') { setDismissed(true) }
            else if (event.key === 'Enter' && !event.shiftKey) {
              event.preventDefault()
              if (!sendDisabled) onSend()
            }
          }}
          className="block w-full resize-none bg-transparent text-[15px] leading-7 placeholder:text-ink-muted focus:outline-none" />
        <div className="composer-toolbar mt-2 flex items-center gap-2">
          <input ref={files} type="file" multiple hidden accept={ACCEPTED_UPLOAD} onChange={upload} />
          <MenuPopover label="添加" side="top" align="left" className="max-h-[50vh] w-[min(18rem,100cqi)] overflow-y-auto p-1"
            trigger={({ open, toggle }) => <button type="button" aria-label="添加" title="添加" aria-haspopup="menu"
              aria-expanded={open} disabled={disabled || busy} onClick={() => { setDismissed(true); toggle() }}
              className="grid size-8 shrink-0 place-items-center rounded-full text-ink-muted hover:bg-surface-soft aria-expanded:bg-surface-soft disabled:opacity-40"><Plus className="size-5" /></button>}
          >
            {({ close }) => <>
              <MenuItem icon={Paperclip} onSelect={() => { close(); files.current?.click() }}>
                {onFiles ? '上传参考文档' : '为新对话上传参考文档'}
              </MenuItem>
              <div className="mt-1 border-t border-line px-4 pt-2 pb-1 text-xs text-ink-muted">
                {onSkillChange ? '技能' : '用技能开始新对话'}
              </div>
              {catalog.isPending && <p role="status" className="px-4 py-2 text-xs text-ink-muted">正在加载技能…</p>}
              {catalog.isError && !skills.length && <MenuItem onSelect={() => void catalog.refetch()}>重试加载技能</MenuItem>}
              {skills.map((item) => <MenuItem key={item.id} icon={Package} hint={item.description}
                onSelect={() => { close(); pick(item) }}>{item.name}</MenuItem>)}
            </>}
          </MenuPopover>
          <div className="ml-auto flex items-center gap-2">
            <span className="composer-key-hint whitespace-nowrap text-[11px] text-ink-muted">Shift + Enter 换行</span>
            <ModelPicker disabled={disabled || busy} />
          </div>
          <button type="button" aria-label={sendLabel} title={sendLabel} disabled={sendDisabled} onClick={onSend}
            className="grid size-8 shrink-0 place-items-center rounded-full bg-ink text-white disabled:opacity-30">
            {busy ? <Loader2 className="size-4 animate-spin" /> : <ArrowUp className="size-4" />}
          </button>
        </div>
      </div>
    </div>
  </div>
}
