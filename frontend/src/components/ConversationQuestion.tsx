import { useId, useState, type ReactNode } from 'react'
import { Loader2 } from 'lucide-react'

export interface QuestionField {
  type: 'text' | 'path' | 'number'
  label?: string
  placeholder?: string
  required?: boolean
  min?: number
  max?: number
  max_length?: number
}

export interface QuestionOption {
  id: string
  label: string
  disabled?: boolean
  reason?: string
  input?: QuestionField
}

export interface ConversationQuestionSpec {
  question_id: string
  revision?: number
  kind?: string
  prompt: string
  description?: string
  options?: QuestionOption[]
  input?: QuestionField
}

export interface QuestionAnswer { option_id?: string; text?: string }

/** Key this form by question ID/revision so a new question starts empty. */
export function ConversationQuestion({ question, busy, error, notice, onSubmit, actions }: {
  question: ConversationQuestionSpec
  busy?: boolean
  error?: string | null
  notice?: string | null
  onSubmit: (answer: QuestionAnswer) => void
  actions?: ReactNode
}) {
  const group = useId()
  const [selected, setSelected] = useState('')
  const [values, setValues] = useState<Record<string, string>>({})
  const options = question.options ?? []
  const option = options.find((item) => item.id === selected)
  const field = options.length ? option?.input : question.input
  const valueKey = options.length ? selected : 'text'
  const value = values[valueKey] ?? ''
  const number = Number(value)
  const invalid = (!options.length && !question.input) || (options.length > 0 && (!option || option.disabled))
    || (field && field.required !== false && !value.trim())
    || (field?.type === 'number' && !!value.trim() && (!Number.isInteger(number)
      || (field.min !== undefined && number < field.min) || (field.max !== undefined && number > field.max)))
  const renderField = (spec: QuestionField, key: string) => <label className="block space-y-1.5">
    {spec.label && <span className="block text-sm text-ink-muted">{spec.label}</span>}
    <input aria-label={spec.label ?? question.prompt} type={spec.type === 'number' ? 'number' : 'text'}
      value={values[key] ?? ''} onChange={(event) => {
        const next = event.currentTarget.value
        setValues((old) => ({ ...old, [key]: next }))
      }}
      disabled={busy} required={spec.required !== false} min={spec.min} max={spec.max} step={spec.type === 'number' ? 1 : undefined}
      maxLength={spec.max_length ?? 4000} placeholder={spec.placeholder} autoComplete="off"
      className="w-full rounded-lg border border-line bg-surface px-3 py-2 text-sm outline-none focus:border-ink-muted disabled:opacity-50" />
  </label>

  return <div className="max-h-[min(55dvh,32rem)] shrink-0 overflow-y-auto border-t border-line bg-surface px-4 py-4 sm:px-6" data-conversation-question={question.question_id}>
    <form className="mx-auto w-full max-w-3xl" onSubmit={(event) => {
      event.preventDefault()
      if (!busy && !invalid) onSubmit({ ...(option ? { option_id: option.id } : {}), ...(field ? { text: value.trim() } : {}) })
    }}>
      <fieldset disabled={busy} className="min-w-0 border-l-4 border-line pl-5">
        <legend className="sr-only">{question.prompt}</legend>
        <p className="text-base font-semibold leading-7 text-ink">{question.prompt}</p>
        {question.description && <p className="mt-1 whitespace-pre-wrap text-sm leading-6 text-ink-muted">{question.description}</p>}
        <div className="mt-2 space-y-2.5">
          {options.map((item) => <div key={item.id}>
            <label className={`flex cursor-pointer items-start gap-2.5 text-[15px] leading-6 ${item.disabled ? 'cursor-not-allowed text-ink-muted opacity-60' : 'text-ink'}`}>
              <input type="radio" name={group} value={item.id} checked={selected === item.id} disabled={item.disabled}
                onChange={() => setSelected(item.id)} className="mt-1 size-4 shrink-0 accent-current" />
              <span>{item.label}{item.reason && <span className="block text-xs text-ink-muted">{item.reason}</span>}</span>
            </label>
            {selected === item.id && item.input && <div className="mt-2 pl-6.5">{renderField(item.input, item.id)}</div>}
          </div>)}
          {!options.length && question.input && renderField(question.input, 'text')}
        </div>
        {notice && <p role="status" className="mt-3 text-xs leading-5 text-ink-muted">{notice}</p>}
        {error && <p role="alert" className="mt-3 whitespace-pre-wrap text-sm text-negative">{error}</p>}
        <button type="submit" disabled={!!invalid || busy} className="mt-3 inline-flex items-center gap-2 rounded px-0.5 py-0.5 text-base font-semibold text-ink hover:underline focus-visible:outline-2 disabled:cursor-not-allowed disabled:opacity-40 disabled:no-underline">
          {busy && <Loader2 aria-hidden="true" className="size-4 animate-spin" />}{busy ? '正在提交…' : '提交回答'}
        </button>
        {actions && <div className="mt-3 flex flex-wrap gap-3 text-sm">{actions}</div>}
      </fieldset>
    </form>
  </div>
}
