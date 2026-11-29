import { useLocation, useNavigate } from 'react-router'
import { create } from 'zustand'
import type { WorkspacePlugin } from '@/features/documents/plugins'

interface ConversationSeed {
  skill?: string
  instruction?: string
  files?: File[]
  conversationId?: string
  contextTaskIds?: string[]
  plugin?: WorkspacePlugin
  knowledgeSpaceIds?: string[]
}

// Keep selected files in memory until the new conversation opens.
const useSeed = create<{ pending?: ConversationSeed & { id: string } }>(() => ({}))

export function useStartConversation() {
  const navigate = useNavigate()
  return (seed: ConversationSeed) => {
    const id = crypto.randomUUID()
    useSeed.setState({ pending: { id, ...seed } })
    navigate(seed.conversationId ? `/create?conversation=${seed.conversationId}` : '/create', { state: { seedId: id } })
  }
}

export function useConversationSeed() {
  const location = useLocation()
  const pending = useSeed.getState().pending
  return pending?.id === location.state?.seedId ? pending : undefined
}

export function clearConversationSeed(id?: string) {
  if (id && useSeed.getState().pending?.id === id) useSeed.setState({ pending: undefined })
}
