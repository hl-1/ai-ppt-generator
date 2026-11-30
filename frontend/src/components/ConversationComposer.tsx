import { ArrowUp, FileStack, FileText, Loader2, Package, Paperclip, Plus, Repeat2, X } from 'lucide-react'
import { useIsMutating } from '@tanstack/react-query'
import { useId, useRef, useState, type ChangeEvent, type ReactNode, type RefObject } from 'react'
import { MenuItem, MenuPopover } from '@/components/ui/MenuPopover'
import { WORKSPACE_UPLOAD, workspacePlugins, type WorkspacePlugin } from '@/features/documents/plugins'
import { cn } from '@/lib/utils'
import { ACCEPTED_UPLOAD } from '@/features/projects/types'
import { useCallableSkills } from '@/features/agents/capabilities'
import { ModelPicker } from '@/features/agents/ModelPicker'
import { useStartConversation } from '@/features/agents/newConversationSeed'
import { matchingSkills, parseSkillCommand, type PresentationSkill } from '@/features/agents/skillCommands'

/** Shared composer for starting and continuing a presentation conversation. */
export function ConversationComposer({
  value, onChange, onSend, disabled, busy, placeholder, onFiles, selectedSkill, onSkillChange,
  sendLabel = '发送', canSend = !!value.trim(), ariaLabel = '对话输入',
  maxLength = 20100, beforeInput, textareaRef, hint, plugin, onPluginChange, onTemplates, onBatch, onPandoc, toolbar,
  localFilesEnabled = false, showTextInput = true, filePicker,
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
  plugin?: WorkspacePlugin
  onPluginChange?: (id: WorkspacePlugin | undefined) => void
  onTemplates?: () => void
  onBatch?: () => void
  onPandoc?: () => void
  toolbar?: ReactNode
  localFilesEnabled?: boolean
  showTextInput?: boolean
  filePicker?: { ref: RefObject<HTMLInputElement | null>; accept: string; multiple: boolean }
}) {
  const choosingModel = useIsMutating({ mutationKey: ['model-selection'] }) > 0
  const sendDisabled = !canSend || disabled || busy || (showTextInput && choosingModel)
  const localInput = useRef<HTMLTextAreaElement>(null)
  const input = textareaRef ?? localInput
  const defaultFiles = useRef<HTMLInputElement>(null)
  const files = filePicker?.ref ?? defaultFiles
  const catalog = useCallableSkills()
  const startConversation = useStartConversation()
  const commandListId = useId()
  const [highlight, setHighlight] = useState(0)
  const [dismissed, setDismissed] = useState(false)
  const [cursor, setCursor] = useState<number | null>(null)
  const skills = catalog.data ?? []
  const skill = skills.find((item) => item.id === selectedSkill)
  const selectedPlugin = plugin ? workspacePlugins[plugin] : undefined
  const matches = showTextInput && !plugin && !dismissed && !disabled && !busy && cursor !== null
    ? matchingSkills(value, skills, cursor)
    : []
  const updateCursor = ({ selectionStart, selectionEnd }: HTMLTextAreaElement) => {
    setCursor(selectionStart === selectionEnd ? selectionStart : null)
  }
  const pick = (item: PresentationSkill) => {
    if ('available' in item && !item.available) return
    if (cursor === null) return
    const parsed = parseSkillCommand(value, skills)
    const instruction = parsed?.instruction ?? value.slice(cursor).trimStart()
    if (!onSkillChange) {
      startConversation({ skill: item.id, instruction })
      return
    }
    onChange(instruction)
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
        <p className="px-3 pt-2 pb-1.5 text-xs text-ink-muted">{onSkillChange ? '技能' : '用技能开始新对话'}</p>
        {matches.map((skill, index) => <button type="button" key={skill.id} role="option"
          title={`/${skill.id} · ${skill.unavailable_reason ?? skill.description}`} disabled={!skill.available}
          id={`${commandListId}-${index}`} aria-selected={Math.min(highlight, matches.length - 1) === index}
          onMouseDown={(event) => event.preventDefault()} onClick={() => pick(skill)}
          onMouseEnter={() => setHighlight(index)}
          className={`flex w-full items-center gap-2.5 rounded-xl px-3 py-2.5 text-left disabled:opacity-40 ${Math.min(highlight, matches.length - 1) === index ? 'bg-surface-soft' : 'hover:bg-surface-soft'}`}>
          <Package className="activity-entity-icon-skill size-4 shrink-0" />
          <span className="shrink-0 text-[13px] text-ink-soft">{skill.name}</span>
          <span className="min-w-0 truncate text-[13px] text-ink-muted">{skill.description}</span>
        </button>)}
      </div></div>}
      <div className="composer-box">
        {beforeInput}
        {selectedPlugin && <span className="mb-2 inline-flex max-w-full items-center gap-1.5 rounded-lg bg-surface-soft px-2 py-1 text-xs text-ink-soft">
          <selectedPlugin.icon className={cn('size-4 shrink-0 rounded', selectedPlugin.tone)} />
          <span className="truncate">{selectedPlugin.label}</span>
          <button type="button" aria-label={`移除 ${selectedPlugin.label}插件`} disabled={disabled || busy}
            onClick={() => { onPluginChange?.(undefined); input.current?.focus() }}
            className="grid size-5 shrink-0 place-items-center rounded hover:bg-line disabled:opacity-40"><X className="size-3" /></button>
        </span>}
        {skill && <span className="mb-2 inline-flex max-w-full items-center gap-1.5 rounded-lg bg-surface-soft px-2 py-1 text-xs text-ink-soft">
          <Package className="activity-entity-icon-skill size-3.5 shrink-0" />
          <span className="truncate">{skill.name}</span>
          <button type="button" aria-label={`移除 ${skill.name}`} disabled={disabled || busy}
            onClick={() => { onSkillChange?.(undefined); input.current?.focus() }}
            className="grid size-5 shrink-0 place-items-center rounded hover:bg-line disabled:opacity-40"><X className="size-3" /></button>
        </span>}
        {showTextInput && <textarea ref={input} value={value} rows={3} maxLength={maxLength} disabled={disabled || busy}
          aria-label={ariaLabel} placeholder={placeholder ?? '描述你想做的 PPT…'}
          aria-controls={matches.length ? commandListId : undefined}
          aria-activedescendant={matches.length ? `${commandListId}-${Math.min(highlight, matches.length - 1)}` : undefined}
          onSelect={(event) => updateCursor(event.currentTarget)}
          onChange={(event) => {
            updateCursor(event.currentTarget)
            onChange(event.currentTarget.value)
            setHighlight(0)
            setDismissed(false)
          }}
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
          className="block w-full resize-none bg-transparent text-[15px] leading-7 placeholder:text-ink-muted focus:outline-none" />}
        <div className="composer-toolbar mt-2 flex items-center gap-2">
          <input ref={files} type="file" multiple={filePicker?.multiple ?? true} hidden
            accept={filePicker?.accept ?? (onPluginChange ? WORKSPACE_UPLOAD : ACCEPTED_UPLOAD)} onChange={upload} />
          <MenuPopover label="添加" side="top" align="left" className="max-h-[52vh] w-[min(23rem,calc(100vw-3rem))] overflow-y-auto p-1.5"
            trigger={({ open, toggle }) => <button type="button" aria-label="添加" title="添加" aria-haspopup="menu"
              aria-expanded={open} disabled={disabled || busy} onClick={() => { setDismissed(true); toggle() }}
              className="grid size-8 shrink-0 place-items-center rounded-full text-ink-muted hover:bg-surface-soft aria-expanded:bg-surface-soft disabled:opacity-40"><Plus className="size-5" /></button>}
          >
            {({ close }) => (
              <>
                <MenuItem icon={Paperclip} onSelect={() => { close(); files.current?.click() }}>
                  {onFiles ? '上传文件' : '为新对话上传参考文档'}
                </MenuItem>
                {onPandoc && <MenuItem icon={Repeat2} onSelect={() => { close(); onPandoc() }}>Pandoc 格式转换</MenuItem>}
                {onTemplates && <MenuItem icon={FileText} onSelect={() => { close(); onTemplates() }}>Word 模板</MenuItem>}
                {onBatch && <MenuItem icon={FileStack} onSelect={() => { close(); onBatch() }}>批量处理文件</MenuItem>}
                {onPluginChange && <div role="group" aria-label="插件" className="mt-1 border-t border-line pt-1.5">
                  <p className="px-3 py-1.5 text-xs text-ink-muted" aria-hidden="true">插件</p>
                  {(Object.keys(workspacePlugins) as WorkspacePlugin[]).filter((id) => id !== 'local-files' || localFilesEnabled).map((id) => {
                    const item = workspacePlugins[id]
                    return <button key={id} type="button" role="menuitemradio" aria-checked={id === plugin}
                      className="flex w-full min-w-0 items-center gap-2.5 rounded-lg px-3 py-2 text-left hover:bg-surface-soft aria-checked:bg-surface-soft"
                      onClick={() => { close(); onPluginChange(id); input.current?.focus() }}>
                      <span className={cn('grid size-7 shrink-0 place-items-center rounded-lg', item.tone)}><item.icon className="size-4" /></span>
                      <span className="shrink-0 text-sm font-medium">{item.label}</span>
                      <span className="min-w-0 truncate text-xs text-ink-muted">{item.description}</span>
                    </button>
                  })}
                </div>}
              </>
            )}
          </MenuPopover>
          {toolbar}
          {showTextInput && <div className="ml-auto flex items-center gap-2">
            <span className="composer-key-hint whitespace-nowrap text-[11px] text-ink-muted">Shift + Enter 换行</span>
            <ModelPicker disabled={disabled || busy} />
          </div>}
          <button type="button" aria-label={sendLabel} title={sendLabel} disabled={sendDisabled} onClick={onSend}
            className={cn('grid size-8 shrink-0 place-items-center rounded-full bg-ink text-white disabled:opacity-30', !showTextInput && 'ml-auto')}>
            {busy ? <Loader2 className="size-4 animate-spin" /> : <ArrowUp className="size-4" />}
          </button>
        </div>
      </div>
    </div>
  </div>
}
