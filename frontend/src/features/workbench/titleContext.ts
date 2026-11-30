import { createContext, useContext } from 'react'

export const ConversationTitleContext = createContext<string | undefined>(undefined)
export const useConversationTitle = () => useContext(ConversationTitleContext)
