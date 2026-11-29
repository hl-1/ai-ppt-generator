import { useState } from 'react'

/** Only an explicit user choice is persisted; DOM toggle events are not choices. */
export function useExecutionDisclosure(identity: string, defaultOpen = false) {
  const key = `workbench.activity:${identity}`
  const savedChoice = () => {
    try {
      const saved = sessionStorage.getItem(key)
      return saved === null ? defaultOpen : saved === 'true'
    } catch { return defaultOpen }
  }
  const [choices, setChoices] = useState<Record<string, boolean>>({})
  const open = choices[key] ?? savedChoice()
  const onOpenChange = (value: boolean) => {
    setChoices((previous) => ({ ...previous, [key]: value }))
    try { sessionStorage.setItem(key, String(value)) } catch { /* Current interaction still works. */ }
  }
  return { open, onOpenChange }
}
