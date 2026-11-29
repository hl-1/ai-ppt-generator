import { createContext } from 'react'

export type WorkspacePane = 'chat' | 'preview'

export const WorkspaceContext = createContext<{
  previewOpen: boolean
  previewAvailable: boolean
  togglePreview: () => void
  visibleActionPane: WorkspacePane
  showChat: () => void
} | null>(null)
