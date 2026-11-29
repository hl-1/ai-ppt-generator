import { createContext, useContext } from 'react'
import { useMutation, type UseMutationOptions } from '@tanstack/react-query'

export interface ConversationRequest {
  id: string; scope: string; title: string; status: 'running' | 'completed' | 'failed';
  started: number; finished?: number; message?: string;
}
export interface RequestDescription { title: string; completed?: string }
const fallback = {
  tasks: [] as ConversationRequest[], revision: 0, host: null as HTMLDivElement | null,
  setHost: (_node: HTMLDivElement | null) => {},
  reveal: () => {},
  track: <T,>(_request: RequestDescription, operation: () => Promise<T>) => operation(),
}
export const ConversationTaskContext = createContext(fallback)

export function useConversationTasks() { return useContext(ConversationTaskContext) }

export function useConversationMutation<TData, TVariables = void, TContext = unknown>(
  options: UseMutationOptions<TData, Error, TVariables, TContext>, title: string, completed?: string,
) {
  const { track } = useConversationTasks()
  const operation = options.mutationFn
  return useMutation({ ...options, mutationFn: (variables: TVariables, context) => track(
    { title, completed }, () => operation!(variables, context),
  ) })
}
