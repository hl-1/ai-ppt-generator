import { useQuery } from '@tanstack/react-query'
import { request } from '@/api/client'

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
}
export interface ImagePage {
  id: string
  position: number
  title: string
  status: 'pending' | 'generating' | 'ready' | 'failed'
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
  stale: boolean
  model: string
  sample_id?: string
  sample_approved?: boolean
  active_run_id?: string
  pages: ImagePage[]
}
export const imageDeckKey = (id: string) => ['projects', id, 'image-deck']
export function useImageDeck(id: string) {
  return useQuery({
    queryKey: imageDeckKey(id),
    queryFn: () => request<ImageDeck>(`/projects/${id}/image-deck`),
    refetchInterval: (q) => (q.state.data?.active_run_id ? 1500 : 5000),
  })
}
