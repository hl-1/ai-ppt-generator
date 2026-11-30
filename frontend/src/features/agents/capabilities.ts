import { useQuery } from '@tanstack/react-query'
import { request } from '@/api/client'

export interface Capability {
  id: string
  name: string
  description: string
  user_invocable: boolean
  available: boolean
  unavailable_reason?: string | null
  invocation: { executor: 'image-session' | 'document'; plugin?: 'auto' | 'local-files' | null } | null
}

export function useCallableSkills() {
  return useQuery({
    queryKey: ['workbench-capabilities'],
    queryFn: () => request<Capability[]>('/workbench/capabilities'),
    select: (items) => items.filter((item) => item.user_invocable),
    staleTime: 60_000,
  })
}

export interface PresentationMethod { id: string; name: string; description: string; executor: 'native-project' | 'image-session' }
export function usePresentationMethods() {
  return useQuery({
    queryKey: ['workbench-presentation-methods'],
    queryFn: () => request<PresentationMethod[]>('/workbench/presentation-methods'),
    staleTime: 60_000,
  })
}
