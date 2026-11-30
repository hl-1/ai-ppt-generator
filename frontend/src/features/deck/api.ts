import { useConversationMutation, useConversationTasks } from '@/components/conversationTaskContext'
import { type QueryClient, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { type AgentRun, AGENT_UI_ENABLED, agentRunsKey, createAgentRun, runIsActive, cancelAgentRun } from '@/features/agents/api'
import { request, requestBinary } from '@/api/client'
import { replaceSlideInDeck, replaceSlidesInDeck } from '@/features/deck/cache'
import type { FlexBlockType } from '@/features/deck/flexTree'
import type {
  AiEditProposal,
  BlockUpdateBody,
  Deck,
  DeckGenerateAccepted,
  DeckPageResult,
  DeckSlide,
  ExportCheckReport,
  LayoutCandidate,
  RelayoutProposal,
} from '@/features/deck/types'
import { outlineKey } from '@/features/outline/api'
import { filenameFromDisposition, saveBlob } from '@/lib/download'
import type { BlockStyle } from '@/render/blockStyle'
import type { FlexContainer } from '@/render/flexLayout'

export const deckKey = (projectId: string) => ['projects', projectId, 'deck'] as const
const projectKey = (projectId: string) => ['projects', projectId] as const
const slideLayoutsKey = (projectId: string, slideId: string) =>
  ['projects', projectId, 'deck', 'slides', slideId, 'layouts'] as const
export const deckQualityKey = (projectId: string) =>
  ['projects', projectId, 'deck', 'quality'] as const

/**
 * 单页更新后写回 deck 缓存。
 *
 * 用 setQueryData 而不是 invalidate，是为了不冲掉正在编辑的 DOM；
 * 但质量报告依赖页面内容，必须跟着失效，否则用户改完问题仍看到旧报告。
 */
export function commitSlideToCache(
  queryClient: QueryClient,
  projectId: string,
  slide: DeckSlide,
) {
  queryClient.setQueryData<Deck>(deckKey(projectId), (current) =>
    replaceSlideInDeck(current, slide),
  )
  void queryClient.invalidateQueries({ queryKey: deckQualityKey(projectId) })
}

export function useDeck(projectId: string, enabled = true) {
  return useQuery({
    queryKey: deckKey(projectId),
    queryFn: () => request<Deck>(`/projects/${projectId}/deck`),
    enabled,
    refetchInterval: (query) => query.state.data?.slides.some((slide) =>
      slide.blocks.some((block) => block.type === 'image' && block.image_status === 'queued'
        && Date.now() / 1000 - (block.image_job_started_at ?? 0) < 15 * 60),
    ) ? 2000 : false,
  })
}

export interface PptxPreviewResult {
  status: 'missing' | 'queued' | 'rendering' | 'ready' | 'failed' | 'unavailable'
  fingerprint: string
  page_count: number
  message?: string
}

export const pptxPreviewKey = (projectId: string, deck?: Deck) => ['pptx-preview', projectId, deck] as const

/** Mounted in the conversation so closing the export panel cannot stop polling. */
export function usePptxPreview(projectId: string, deck?: Deck) {
  return useQuery({
    queryKey: pptxPreviewKey(projectId, deck),
    queryFn: () => request<PptxPreviewResult>(`/projects/${projectId}/deck/preview`),
    enabled: !!deck && ['ready', 'partial'].includes(deck.status),
    refetchInterval: (query) => ['queued', 'rendering'].includes(query.state.data?.status ?? '') ? 2000 : false,
  })
}

/** 写操作共用：路径与请求体由调用方提供，成功后刷新页面列表与项目状态 */
function useDeckMutation<TVariables>(
  projectId: string,
  toRequest: (variables: TVariables) => { path: string; body?: unknown },
) {
  const queryClient = useQueryClient()
  return useConversationMutation({
    mutationFn: (variables: TVariables) => {
      const { path, body } = toRequest(variables)
      return request<DeckGenerateAccepted | null>(path, {
        method: 'POST',
        body: body === undefined ? undefined : JSON.stringify(body),
      })
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: deckKey(projectId) })
      void queryClient.invalidateQueries({ queryKey: projectKey(projectId) })
    },
  }, '提交页面任务', '请求已提交，执行进度在对应任务中更新。')
}

export function useGenerateDeck(projectId: string) {
  return useDeckMutation<{ regenerateAll: boolean }>(projectId, ({ regenerateAll }) => ({
    path: `/projects/${projectId}/deck/generate`,
    body: { regenerate_all: regenerateAll },
  }))
}

export function useRetrySlide(projectId: string) {
  return useDeckMutation<string>(projectId, (slideId) => ({
    path: `/projects/${projectId}/deck/slides/${slideId}/retry`,
  }))
}

export function useCancelDeck(projectId: string) {
  return useDeckMutation<void>(projectId, () => ({
    path: `/projects/${projectId}/deck/cancel`,
  }))
}

interface ReplaceImageInput {
  slideId: string
  blockId: string
  revision: number
  file: File
}

export function useReplaceSlideImage(projectId: string) {
  const queryClient = useQueryClient()
  return useConversationMutation({
    mutationFn: ({ slideId, blockId, revision, file }: ReplaceImageInput) => {
      const form = new FormData()
      form.append('file', file)
      // 带上版本号：换图期间这一页可能刚被 AI 改过，冲突要由服务端判定
      form.append('revision', String(revision))
      return request<DeckSlide>(
        `/projects/${projectId}/deck/slides/${slideId}/blocks/${blockId}/image`,
        { method: 'PUT', body: form },
      )
    },
    onSuccess: (slide) => commitSlideToCache(queryClient, projectId, slide),
  }, '替换页面图片')
}

export interface ImageCandidate {
  id: string
  url: string
  thumbnail_url: string
  description: string
  width: number
  height: number
  credit: string
  credit_url: string
  author_url: string
  match_reason: string
  metadata_matched: boolean
}

interface ImageSearchResult {
  search_id: string
  candidates: ImageCandidate[]
  queries: string[]
}

export function useImageSearch(projectId: string) {
  return useConversationMutation({
    mutationFn: (body: { query: string; aspect_ratio: number }) => request<ImageSearchResult>(
      `/projects/${projectId}/deck/images/search`,
      { method: 'POST', body: JSON.stringify(body) },
    ),
  }, '检索候选图片', '图片检索完成，可在右侧选择候选图片。')
}

type ImageAction =
  | { action: 'apply'; search_id: string; candidate_id: string }
  | { action: 'generate'; query: string; source: 'auto' | 'stock' | 'generated' }
  | { action: 'lock'; locked: boolean }

export function useImageAction(projectId: string) {
  const queryClient = useQueryClient()
  return useConversationMutation({
    mutationFn: ({ slideId, blockId, revision, ...input }:
      ImageAction & { slideId: string; blockId: string; revision: number }) => {
      const { action, ...body } = input
      return request<DeckSlide>(
        `/projects/${projectId}/deck/slides/${slideId}/blocks/${blockId}/image/${action}`,
        { method: action === 'lock' ? 'PATCH' : 'POST', body: JSON.stringify({ revision, ...body }) },
      )
    },
    onSuccess: (slide) => commitSlideToCache(queryClient, projectId, slide),
    onError: () => { void queryClient.invalidateQueries({ queryKey: deckKey(projectId) }) },
  }, '提交图片操作', '图片操作请求已提交，配图进度会在对话中更新。')
}

export function useAddSlideImage(projectId: string) {
  const queryClient = useQueryClient()
  return useConversationMutation({
    mutationFn: ({ slideId, revision, subject }:
      { slideId: string; revision: number; subject: string }) => request<DeckSlide>(
      `/projects/${projectId}/deck/slides/${slideId}/images`,
      { method: 'POST', body: JSON.stringify({ revision, subject }) },
    ),
    onSuccess: (slide) => commitSlideToCache(queryClient, projectId, slide),
  }, '添加页面配图', '配图请求已提交，配图进度会在对话中更新。')
}

export function updateSlideBlock(
  projectId: string,
  slideId: string,
  blockId: string,
  body: BlockUpdateBody & { revision: number },
) {
  return request<DeckSlide>(
    `/projects/${projectId}/deck/slides/${slideId}/blocks/${blockId}`,
    { method: 'PATCH', body: JSON.stringify(body) },
  )
}

export function updateSlideBlockStyle(
  projectId: string,
  slideId: string,
  blockId: string,
  body: { revision: number; style: BlockStyle | null },
) {
  return request<DeckSlide>(
    `/projects/${projectId}/deck/slides/${slideId}/blocks/${blockId}/style`,
    { method: 'PATCH', body: JSON.stringify(body) },
  )
}

export function useReorderSlides(projectId: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (slideIds: string[]) =>
      request<DeckSlide[]>(`/projects/${projectId}/deck/slides/order`, {
        method: 'PUT',
        body: JSON.stringify({ slide_ids: slideIds }),
      }),
    onMutate: async (slideIds) => {
      await queryClient.cancelQueries({ queryKey: deckKey(projectId) })
      const previous = queryClient.getQueryData<Deck>(deckKey(projectId))
      if (previous) {
        const byId = new Map(previous.slides.map((slide) => [slide.id, slide]))
        const slides = slideIds.flatMap((id, index) => {
          const slide = byId.get(id)
          return slide ? [{ ...slide, position: index + 1 }] : []
        })
        queryClient.setQueryData<Deck>(deckKey(projectId), { ...previous, slides })
      }
      return { previous }
    },
    onError: (_error, _slideIds, context) => {
      if (context?.previous) {
        queryClient.setQueryData(deckKey(projectId), context.previous)
      }
    },
    onSuccess: (slides) => {
      queryClient.setQueryData<Deck>(deckKey(projectId), (current) =>
        replaceSlidesInDeck(current, slides),
      )
      // 页序参与页面重复判定，排序后报告同样要重算
      void queryClient.invalidateQueries({ queryKey: deckQualityKey(projectId) })
    },
  })
}

/**
 * 整页增删复制：响应里带整份 deck，直接换掉缓存。
 *
 * 后端同一事务里还改了 page_count 与大纲页列表，所以项目详情与大纲也要失效。
 * 项目的 key 是 deck key 的前缀，必须 exact，否则会顺带把刚写进去的 deck 冲掉。
 */
function useDeckPageMutation<TVariables>(
  projectId: string,
  toRequest: (variables: TVariables) => {
    path: string
    method: 'POST' | 'DELETE'
    body?: unknown
  },
) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (variables: TVariables) => {
      const { path, method, body } = toRequest(variables)
      return request<DeckPageResult>(path, {
        method,
        body: body === undefined ? undefined : JSON.stringify(body),
      })
    },
    onSuccess: (result) => {
      queryClient.setQueryData(deckKey(projectId), result.deck)
      void queryClient.invalidateQueries({ queryKey: projectKey(projectId), exact: true })
      void queryClient.invalidateQueries({ queryKey: outlineKey(projectId) })
      void queryClient.invalidateQueries({ queryKey: deckQualityKey(projectId) })
    },
  })
}

/** afterSlideId 为 null 表示追加到末尾 */
export function useInsertSlide(projectId: string) {
  return useDeckPageMutation<string | null>(projectId, (afterSlideId) => ({
    path: `/projects/${projectId}/deck/slides`,
    method: 'POST',
    body: { after_slide_id: afterSlideId },
  }))
}

export function useDuplicateSlide(projectId: string) {
  return useDeckPageMutation<string>(projectId, (slideId) => ({
    path: `/projects/${projectId}/deck/slides/${slideId}/duplicate`,
    method: 'POST',
  }))
}

export function useDeleteSlide(projectId: string) {
  return useDeckPageMutation<string>(projectId, (slideId) => ({
    path: `/projects/${projectId}/deck/slides/${slideId}`,
    method: 'DELETE',
  }))
}

export function useSlideLayouts(projectId: string, slideId: string, enabled: boolean) {
  return useQuery({
    queryKey: slideLayoutsKey(projectId, slideId),
    queryFn: () =>
      request<LayoutCandidate[]>(`/projects/${projectId}/deck/slides/${slideId}/layouts`),
    enabled,
  })
}

export function useSwitchSlideLayout(projectId: string, slideId: string) {
  const queryClient = useQueryClient()
  return useConversationMutation({
    mutationFn: (body: { layout_id: string; revision: number }) =>
      request<DeckSlide>(`/projects/${projectId}/deck/slides/${slideId}/layout`, {
        method: 'PUT',
        body: JSON.stringify(body),
      }),
    onSuccess: (slide) => {
      commitSlideToCache(queryClient, projectId, slide)
      void queryClient.invalidateQueries({ queryKey: slideLayoutsKey(projectId, slideId) })
    },
  }, '切换页面版式')
}

export function createSlideBlock(
  projectId: string,
  slideId: string,
  body: {
    revision: number
    type: FlexBlockType
    parent_id: string
    index?: number
  },
) {
  return request<DeckSlide>(`/projects/${projectId}/deck/slides/${slideId}/blocks`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function deleteSlideBlock(
  projectId: string,
  slideId: string,
  blockId: string,
  body: { revision: number },
) {
  return request<DeckSlide>(
    `/projects/${projectId}/deck/slides/${slideId}/blocks/${blockId}`,
    { method: 'DELETE', body: JSON.stringify(body) },
  )
}

export function updateFlexLayout(
  projectId: string,
  slideId: string,
  body: { revision: number; layout_tree: FlexContainer },
) {
  return request<DeckSlide>(
    `/projects/${projectId}/deck/slides/${slideId}/flex-layout`,
    { method: 'PUT', body: JSON.stringify(body) },
  )
}

export function updateFlexState(
  projectId: string,
  slideId: string,
  body: {
    revision: number
    blocks: DeckSlide['blocks']
    layout_tree: FlexContainer
  },
) {
  return request<DeckSlide>(
    `/projects/${projectId}/deck/slides/${slideId}/flex-state`,
    { method: 'PUT', body: JSON.stringify(body) },
  )
}

export function unlockSlideFlex(
  projectId: string,
  slideId: string,
  body: { revision: number },
) {
  return request<DeckSlide>(
    `/projects/${projectId}/deck/slides/${slideId}/unlock-flex`,
    { method: 'POST', body: JSON.stringify(body) },
  )
}

export function useUnlockSlideFlex(projectId: string, slideId: string) {
  const queryClient = useQueryClient()
  return useConversationMutation({
    mutationFn: (body: { revision: number }) => unlockSlideFlex(projectId, slideId, body),
    onSuccess: (slide) => {
      commitSlideToCache(queryClient, projectId, slide)
      void queryClient.invalidateQueries({ queryKey: slideLayoutsKey(projectId, slideId) })
    },
  }, '转换为自由编辑页面')
}

export function useProposeRelayout(projectId: string, slideId: string) {
  return useConversationMutation({
    mutationFn: (body: { revision: number }) =>
      request<RelayoutProposal>(`/projects/${projectId}/deck/slides/${slideId}/relayout`, {
        method: 'POST',
        body: JSON.stringify(body),
      }),
  }, '生成页面排布', '排布方案已生成，可在右侧预览候选方案。')
}

export function useProposeAiEdit(projectId: string, slideId: string) {
  const queryClient = useQueryClient()
  const [activeRun, setActiveRun] = useState<AgentRun | null>(null)
  const mutation = useMutation({
    mutationFn: async (body: {
      revision: number
      instruction: string
      request_key?: string
      history?: Array<{ instruction: string; note?: string | null }>
    }) => {
      if (!AGENT_UI_ENABLED) {
        return request<AiEditProposal>(`/projects/${projectId}/deck/slides/${slideId}/ai-edit`, {
          method: 'POST', body: JSON.stringify(body),
        })
      }
      let run = await createAgentRun(projectId, {
        skill: 'slide-editing', slide_id: slideId, revision: body.revision,
        instruction: body.instruction, request_key: body.request_key ?? crypto.randomUUID(),
      })
      setActiveRun(run)
      void queryClient.invalidateQueries({ queryKey: agentRunsKey(projectId) })
      while (runIsActive(run)) {
        await new Promise((resolve) => setTimeout(resolve, 1200))
        run = await request<AgentRun>(`/projects/${projectId}/agent-runs/${run.id}`)
        setActiveRun(run)
      }
      if (!run.result || !['completed', 'budget_exhausted'].includes(run.status)) {
        throw new Error(run.error ?? (run.status === 'cancelled' ? '本次修改已取消' : '任务未完成，请重试'))
      }
      return run.result as AiEditProposal
    },
    onSettled: () => { void queryClient.invalidateQueries({ queryKey: agentRunsKey(projectId) }) },
  })
  return { ...mutation, activeRun, cancel: () => activeRun && cancelAgentRun(projectId, activeRun.id) }
}

export function useApplyAiEdit(projectId: string, slideId: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (body: {
      revision: number
      proposal_id?: string | null
      request_key?: string
      op: 'replace' | 'add' | 'delete' | 'change_type'
      block_id: string
      after_block_id?: string | null
      side: 'before' | 'after'
      replace?: Record<string, unknown> | null
      block?: Record<string, unknown> | null
    }) =>
      request<DeckSlide>(body.proposal_id
        ? `/projects/${projectId}/proposals/${body.proposal_id}/apply`
        : `/projects/${projectId}/deck/slides/${slideId}/ai-edit/apply`, {
        method: 'POST',
        body: JSON.stringify({ ...body, request_key: body.request_key ?? crypto.randomUUID() }),
      }),
    onSuccess: (slide) => {
      commitSlideToCache(queryClient, projectId, slide)
      void queryClient.invalidateQueries({ queryKey: agentRunsKey(projectId) })
    },
  })
}

/** 仅在页面生成结束后拉取；生成中不请求，避免刷接口 */
export function useDeckQuality(projectId: string, enabled: boolean) {
  const { track } = useConversationTasks()
  return useQuery({
    queryKey: deckQualityKey(projectId),
    queryFn: () => track({ title: '检查演示文稿导出条件', completed: '检查完成，可查看导出检查结果。' }, () => request<ExportCheckReport>(`/projects/${projectId}/deck/quality`)),
    enabled,
  })
}

export function useExportDeck(projectId: string, fallbackName = 'export.pptx') {
  const cache = useQueryClient()
  return useConversationMutation({
    mutationFn: async () => {
      const response = await requestBinary(`/projects/${projectId}/deck/export`)
      const blob = await response.blob()
      const filename = filenameFromDisposition(
        response.headers.get('content-disposition'),
        fallbackName,
      )
      saveBlob(blob, filename)
    },
    onSuccess: () => { void cache.invalidateQueries({ queryKey: ['presentation-history'] }) },
  }, '导出演示文稿', '文件已生成，已开始下载。')
}
