import {
  type QueryClient,
  useMutation,
  useMutationState,
  useQuery,
  useQueryClient,
} from '@tanstack/react-query'
import { request } from '@/api/client'
import { agentRunsKey, type AgentRun } from '@/features/agents/api'

export type GenerationMethod = 'native' | 'baoyu-slide-deck' | 'codex-ppt'
export const METHOD_NAMES: Record<GenerationMethod, string> = {
  native: '标准可编辑',
  'baoyu-slide-deck': 'Baoyu 幻灯片',
  'codex-ppt': 'Codex 图片 PPT',
}
export interface GenerationOption {
  id: Exclude<GenerationMethod, 'native'>
  name: string
  styles: { id: string; name: string }[]
  input_modes: ('topic' | 'text' | 'document')[]
  sample_required: boolean
  configured: boolean
}
export function useGenerationMethods() {
  return useQuery({
    queryKey: ['generation-methods'],
    queryFn: () => request<GenerationOption[]>('/design/generation-methods'),
    staleTime: 60_000,
  })
}
export interface ImageVersion {
  id: string
  url: string
  prompt: string
  speaker_notes: string
  width: number
  height: number
  model: string
  text_model?: string
}
export interface ImagePage {
  id: string
  position: number
  title: string
  status: 'pending' | 'generating' | 'ready' | 'failed'
  stage?: 'planning' | 'image' | 'reviewing' | 'ready' | 'failed'
  url?: string
  prompt?: string
  speaker_notes: string
  error?: string
  selected_version?: string
  versions: ImageVersion[]
}
export interface ImageDeck {
  revision: number
  phase: string
  method: GenerationMethod
  style: string
  configured: boolean
  image_configured: boolean
  text_configured: boolean
  text_model: string | null
  stale: boolean
  model: string
  sample_id?: string
  sample_approved?: boolean
  active_run_id?: string
  pages: ImagePage[]
}
export const imageDeckKey = (id: string) => ['projects', id, 'image-deck']
export const imageGenerationKey = (id: string) => [...imageDeckKey(id), 'generate']

export interface ImageGenerateInput {
  request_key: string
  action: 'sample' | 'all' | 'slide'
  revision: number
  slide_id?: string
  instruction?: string
  regenerate_all?: boolean
}

export const generateImageDeck = (id: string, body: ImageGenerateInput) =>
  request<AgentRun>(`/projects/${id}/image-deck/generate`, {
    method: 'POST',
    body: JSON.stringify(body),
  })

export async function refreshImageDeck(cache: QueryClient, id: string) {
  await Promise.all([
    cache.invalidateQueries({ queryKey: imageDeckKey(id) }),
    cache.invalidateQueries({ queryKey: agentRunsKey(id) }),
    cache.invalidateQueries({ queryKey: ['projects'] }),
  ])
}

export function useGenerateImageDeck(id: string) {
  const cache = useQueryClient()
  return useMutation({
    mutationKey: imageGenerationKey(id),
    mutationFn: (body: ImageGenerateInput) => generateImageDeck(id, body),
    onSettled: () => refreshImageDeck(cache, id),
  })
}

// The outline editor unmounts as soon as it confirms. Keep launch progress and
// failures visible in the image workspace that replaces it.
export function useImageGenerationStatus(id: string) {
  const mutations = useMutationState({
    filters: { mutationKey: imageGenerationKey(id), exact: true },
    select: (mutation) => ({ status: mutation.state.status, error: mutation.state.error }),
  })
  return mutations.at(-1)
}

export function useImageDeck(id: string) {
  return useQuery({
    queryKey: imageDeckKey(id),
    queryFn: () => request<ImageDeck>(`/projects/${id}/image-deck`),
    refetchInterval: (q) => (q.state.data?.active_run_id ? 1500 : 5000),
  })
}
