import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError, request } from '@/api/client'
import type { Outline, OutlineGenerateAccepted, OutlineUpdate } from '@/features/outline/types'

export const outlineKey = (projectId: string) => ['projects', projectId, 'outline'] as const
const projectKey = (projectId: string) => ['projects', projectId] as const
const projectListKey = ['projects'] as const

export function useOutline(projectId: string) {
  const queryClient = useQueryClient()
  return useQuery({
    queryKey: outlineKey(projectId),
    queryFn: async () => {
      try {
        const outline = await request<Outline>(`/projects/${projectId}/outline`)
        if (outline.status === 'draft' || outline.status === 'confirmed') {
          // 自动规划会在保存大纲时同步项目页数；轮询也要更新，兼容 SSE 断线。
          void queryClient.invalidateQueries({ queryKey: projectKey(projectId), exact: true })
        }
        return outline
      } catch (error) {
        if (error instanceof ApiError && error.status === 404) return null
        throw error
      }
    },
    retry: false,
    refetchInterval: (query) => (query.state.data?.status === 'generating' ? 2500 : false),
  })
}

export function useGenerateOutline(projectId: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () =>
      request<OutlineGenerateAccepted>(`/projects/${projectId}/outline/generate`, {
        method: 'POST',
      }),
    onSettled: () => queryClient.invalidateQueries({ queryKey: outlineKey(projectId) }),
  })
}

export function useCancelOutline(projectId: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () =>
      request<Outline>(`/projects/${projectId}/outline/cancel`, {
        method: 'POST',
      }),
    onSuccess: (outline) => queryClient.setQueryData(outlineKey(projectId), outline),
    onSettled: () => queryClient.invalidateQueries({ queryKey: outlineKey(projectId) }),
  })
}

export function useUpdateOutline(projectId: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (body: OutlineUpdate) =>
      request<Outline>(`/projects/${projectId}/outline`, {
        method: 'PATCH',
        body: JSON.stringify(body),
      }),
    onSuccess: (outline) => queryClient.setQueryData(outlineKey(projectId), outline),
  })
}

export function useRefitOutlinePage(projectId: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (input: {
      pageId: string
      revision: number
      evidenceKind: 'trend' | 'chart'
      visualType?:
        | 'auto'
        | 'line'
        | 'column'
        | 'bar'
        | 'pie'
        | 'flow'
        | 'timeline'
        | 'financial_table'
        | 'waterfall'
        | 'combo_chart'
    }) =>
      request<Outline>(`/projects/${projectId}/outline/pages/${input.pageId}/fit-evidence`, {
        method: 'POST',
        body: JSON.stringify({
          revision: input.revision,
          evidence_kind: input.evidenceKind,
          visual_type: input.visualType,
        }),
      }),
    onSuccess: (outline) => queryClient.setQueryData(outlineKey(projectId), outline),
  })
}

function useRevisionMutation(projectId: string, action: 'confirm' | 'unconfirm') {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (revision: number) =>
      request<Outline>(`/projects/${projectId}/outline/${action}`, {
        method: 'POST',
        body: JSON.stringify({ revision }),
      }),
    onSuccess: (outline) => {
      queryClient.setQueryData(outlineKey(projectId), outline)
      void queryClient.invalidateQueries({ queryKey: projectKey(projectId) })
      void queryClient.invalidateQueries({ queryKey: projectListKey })
    },
  })
}

export function useConfirmOutline(projectId: string) {
  return useRevisionMutation(projectId, 'confirm')
}

export function useUnconfirmOutline(projectId: string) {
  return useRevisionMutation(projectId, 'unconfirm')
}
