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
  review?: { acceptable: boolean; issues?: string[] }
  repair?: { method: string }
  source_review?: { acceptable: boolean; issues: { severity: string; message: string }[] }
}
export interface ImagePage {
  id: string
  position: number
  title: string
  status: 'pending' | 'generating' | 'ready' | 'failed' | 'awaiting_review'
  stage?: 'planning' | 'image' | 'reviewing' | 'repairing' | 'ready' | 'failed' | 'awaiting_review'
  failure_phase?: 'preparation' | 'image'
  url?: string
  prompt?: string
  speaker_notes: string
  error?: string
  selected_version?: string
  requires_regeneration?: boolean
  source_review?: { acceptable: boolean; issues: { severity: string; message: string }[] }
  versions: ImageVersion[]
  review_attempt?: { status: 'passed' | 'rejected' | 'error'; run_id: string; version_id: string; error?: string }
}
export function currentImageVersion(page?: ImagePage) {
  return page ? [...page.versions].reverse().find((version) => version.url === page.url) : undefined
}
export interface ImageSelection {
  x: number
  y: number
  width: number
  height: number
}
export interface ImageEditSelection {
  id: string
  pageId: string
  versionId: string
  rect: ImageSelection
}
export interface ImageEditTarget {
  page_id: string
  version_id: string
  selections: ImageSelection[]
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
  auto_complete?: boolean
  sample_approved?: boolean
  sample_candidate_version_id?: string | null
  fast_sample_available?: boolean
  workflow_review?: { run_id?: string; status: string; error?: string | null }
  active_run_id?: string
  pages: ImagePage[]
  repair_page_ids?: string[]
  local_repair_available?: boolean
  resume_page_count?: number
  review_page_count?: number
  review_all_page_count?: number
}
export const imageDeckKey = (id: string) => ['projects', id, 'image-deck']
export const imageGenerationKey = (id: string) => [...imageDeckKey(id), 'generate']

export interface ImageGenerateInput {
  request_key: string
  action: 'sample' | 'all' | 'slide' | 'repair' | 'edit' | 'review'
  revision: number
  slide_id?: string
  instruction?: string
  regenerate_all?: boolean
  review_all?: boolean
  sample_planning?: 'standard' | 'combined'
  sample_version_id?: string
  selection?: ImageSelection
  edit_targets?: ImageEditTarget[]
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
