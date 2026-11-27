import { ArrowUp, Loader2, Package, Paperclip, Slash } from 'lucide-react'
import { useIsMutating } from '@tanstack/react-query'
import { useRef, useState, type ChangeEvent, type ReactNode, type RefObject } from 'react'
import { ACCEPTED_UPLOAD } from '@/features/projects/types'
import { cn } from '@/lib/utils'
import { ModelPicker } from './ModelPicker'
import { matchingSkills, parseSkillCommand, PRESENTATION_SKILLS, type PresentationSkill } from './skillCommands'

/** Shared composer for starting and continuing a presentation conversation. */
export function SkillComposer({
  value, onChange, onSend, disabled, busy, placeholder, onFiles, commands = false,
  sendLabel = '发送', canSend = !!value.trim(), ariaLabel = '对话输入',
  maxLength = 20100, beforeInput, className, modifierToSend = false, textareaRef, hint,
}: {
  value: string
  onChange: (value: string) => void
  onSend: () => void
  disabled?: boolean
  busy?: boolean
  placeholder?: string
  onFiles?: (files: File[]) => void
  commands?: boolean
  sendLabel?: string
  canSend?: boolean
  ariaLabel?: string
  maxLength?: number
  beforeInput?: ReactNode
  className?: string
  modifierToSend?: boolean
  textareaRef?: RefObject<HTMLTextAreaElement | null>
  hint?: ReactNode
}) {
  const choosingModel = useIsMutating({ mutationKey: ['model-selection'] }) > 0
  const sendDisabled = !canSend || disabled || busy || choosingModel
  const localInput = useRef<HTMLTextAreaElement>(null)
  const input = textareaRef ?? localInput
  const files = useRef<HTMLInputElement>(null)
  const [highlight, setHighlight] = useState(0)
  const [dismissed, setDismissed] = useState(false)
  const [menuOpen, setMenuOpen] = useState(false)
  const matches = commands ? menuOpen ? PRESENTATION_SKILLS : !dismissed ? matchingSkills(value) : [] : []
  const pick = (name: PresentationSkill) => {
    const parsed = parseSkillCommand(value)
    const instruction = parsed?.instruction ?? (value.trimStart().startsWith('/') ? '' : value.trim())
    onChange(`/${name} ${instruction}`)
    setDismissed(true)
    setMenuOpen(false)
    input.current?.focus()
  }
  const upload = (event: ChangeEvent<HTMLInputElement>) => {
    if (event.target.files) onFiles?.(Array.from(event.target.files))
    event.target.value = ''
  }
  return <div className={cn('conversation-composer', className)}>
    <div className="relative mx-auto w-full max-w-3xl" onMouseLeave={() => setMenuOpen(false)}>
      {hint && <p className="mb-2 text-xs leading-5 text-ink-muted">{hint}</p>}
      {matches.length > 0 && <div className="absolute inset-x-0 bottom-full z-20 pb-2"><div id="skill-commands" role="listbox" aria-label="选择 Skill"
        className="rounded-2xl border border-line bg-surface p-1.5 shadow-card">
        <p className="px-3 pt-2 pb-1.5 text-xs text-ink-muted">技能</p>
        {matches.map((skill, index) => <button type="button" key={skill.name} role="option"
          title={`/${skill.name} · ${skill.description}`}
          id={`skill-option-${index}`} aria-selected={Math.min(highlight, matches.length - 1) === index}
          onMouseDown={(event) => event.preventDefault()} onClick={() => pick(skill.name)}
          onMouseEnter={() => setHighlight(index)}
          className={`flex w-full items-center gap-2.5 rounded-xl px-3 py-2.5 text-left ${Math.min(highlight, matches.length - 1) === index ? 'bg-surface-soft' : 'hover:bg-surface-soft'}`}>
          <Package className="activity-entity-icon-skill size-4 shrink-0" />
          <span className="shrink-0 text-[13px] text-ink-soft">{skill.label}</span>
          <span className="min-w-0 truncate text-[13px] text-ink-muted">{skill.description}</span>
          <span className="ml-auto shrink-0 pl-2 text-xs text-ink-muted">{skill.source}</span>
        </button>)}
      </div></div>}
      <div className="composer-box">
        {beforeInput}
        <textarea ref={input} value={value} rows={3} maxLength={maxLength} disabled={disabled || busy}
          aria-label={ariaLabel} placeholder={placeholder ?? '输入 / 选择 Skill，或描述你想做的 PPT…'}
          aria-controls={matches.length ? 'skill-commands' : undefined}
          aria-activedescendant={matches.length ? `skill-option-${Math.min(highlight, matches.length - 1)}` : undefined}
          onChange={(event) => { onChange(event.target.value); setHighlight(0); setDismissed(false); setMenuOpen(false) }}
          onKeyDown={(event) => {
            if (event.nativeEvent.isComposing) return
            if (matches.length && ['ArrowDown', 'ArrowUp'].includes(event.key)) {
              event.preventDefault()
              setHighlight((current) => (current + (event.key === 'ArrowDown' ? 1 : matches.length - 1)) % matches.length)
            } else if (matches.length && (event.key === 'Tab' || (event.key === 'Enter' && !event.shiftKey))) {
              event.preventDefault()
              pick(matches[Math.min(highlight, matches.length - 1)].name)
            } else if (event.key === 'Escape') { setDismissed(true); setMenuOpen(false) }
            else if (event.key === 'Enter' && !event.shiftKey && (!modifierToSend || event.metaKey || event.ctrlKey)) {
              event.preventDefault()
              if (!sendDisabled) onSend()
            }
          }}
          className="block w-full resize-none bg-transparent text-[15px] leading-7 placeholder:text-ink-muted focus:outline-none" />
        <div className="mt-2 flex items-center gap-2">
          {onFiles && <><button type="button" aria-label="上传参考文档" disabled={disabled || busy}
            onClick={() => files.current?.click()} className="grid size-8 place-items-center rounded-lg text-ink-muted hover:bg-surface-soft disabled:opacity-40"><Paperclip className="size-4" /></button>
            <input ref={files} type="file" multiple hidden accept={ACCEPTED_UPLOAD} onChange={upload} /></>}
          {commands && <button type="button" aria-label="选择 Skill" disabled={disabled || busy}
            aria-haspopup="listbox" aria-expanded={matches.length > 0} aria-controls="skill-commands"
            onMouseEnter={() => { if (!disabled && !busy) { setMenuOpen(true); setHighlight(0) } }}
            onFocus={() => { if (!disabled && !busy) setMenuOpen(true) }}
            onClick={() => { setMenuOpen(true); setHighlight(0); input.current?.focus() }}
            className="grid size-8 place-items-center rounded-lg text-ink-muted hover:bg-surface-soft disabled:opacity-40"><Slash className="size-4" /></button>}
          <div className="ml-auto flex items-center gap-2">
            <span className="hidden text-[11px] text-ink-muted sm:inline">{modifierToSend ? '⌘ / Ctrl ↵' : 'Shift + Enter 换行'}</span>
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
