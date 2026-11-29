import { useState, type ReactNode } from 'react'
import { ConversationQuestion } from './ConversationQuestion'

interface Choice {
  label: string
  disabled?: boolean
  dismiss?: boolean
  onSelect: () => void
}

/** Adapts existing revision-checked confirmation handlers to the shared form. */
export function ConversationConfirmation({ title, description, choices, busy, notice, error, actions }: {
  title: string
  description?: string
  choices: Choice[]
  busy?: boolean
  notice?: string | null
  error?: string | null
  actions?: ReactNode
}) {
  const [adjusting, setAdjusting] = useState(false)
  if (adjusting) return <div className="shrink-0 border-t border-line bg-surface px-4 py-2 text-right">
    <button type="button" className="text-sm text-ink-muted hover:underline" onClick={() => setAdjusting(false)}>返回{title}</button>
  </div>
  return <ConversationQuestion question={{ question_id: title, prompt: title, description,
    options: choices.map((choice, index) => ({ id: String(index), label: choice.label, disabled: choice.disabled })),
  }} busy={busy} notice={notice} error={error} actions={actions} onSubmit={({ option_id }) => {
    const choice = choices[Number(option_id)]
    if (!choice || choice.disabled || busy) return
    if (choice.dismiss) setAdjusting(true)
    choice.onSelect()
  }} />
}
