import { createContext, type ReactNode } from 'react'

export type WorkspacePane = 'chat' | 'preview'

export const WorkspaceContext = createContext<{
  previewOpen: boolean
  previewAvailable: boolean
  togglePreview: () => void
  visibleActionPane: WorkspacePane
  panelActions?: ReactNode
  showChat: () => void
} | null>(null)
