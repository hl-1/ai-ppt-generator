import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef } from 'react'
import { request } from '@/api/client'
import { deckKey } from '@/features/deck/api'
import type {
  Project,
  ProjectCreate,
  ProjectDetail,
  ProjectSource,
  ProjectUpdate,
} from '@/features/projects/types'
import type { ThemeOverrides } from '@/render/themeOverrides'
import type { GenerationMethod } from '@/features/image-decks/api'

const listKey = ['projects'] as const
const detailKey = (id: string) => ['projects', id] as const

export function useProjects() {
  const query = useQuery({
    queryKey: listKey,
    queryFn: () => request<Project[]>('/projects'),
    refetchInterval: (query) => query.state.data?.some((project) => ['queued', 'running'].includes(project.title_status)) ? 2000 : false,
  })
  useAutomaticTitles(query.data?.slice(0, 20))
  return query
}

export function useProject(id: string) {
  const query = useQuery({
    queryKey: detailKey(id),
    queryFn: () => request<ProjectDetail>(`/projects/${id}`),
    refetchInterval: (query) => {
      const project = query.state.data
      const delivery = project?.skill_session?.delivery as { status?: string } | undefined
      return ['queued', 'running'].includes(project?.title_status ?? '') || delivery?.status === 'generating' ? 1000 : false
    },
  })
  useAutomaticTitles(query.data ? [query.data] : undefined)
  return query
}

function useAutomaticTitles(projects: Project[] | undefined) {
  const cache = useQueryClient()
  const attempted = useRef(new Set<string>())
  useEffect(() => {
    for (const project of projects?.filter((project) => project.needs_title_generation).slice(0, 3) ?? []) {
      const key = `${project.id}:${project.title_generation_key}`
      if (attempted.current.has(key)) continue
      attempted.current.add(key)
      void request<ProjectDetail>(`/projects/${project.id}/conversation-title`, { method: 'POST' })
        .then((updated) => {
          cache.setQueryData(detailKey(updated.id), updated)
          cache.setQueryData<Project[]>(listKey, (items) => items?.map((item) => item.id === updated.id ? { ...item, ...updated } : item))
        }).catch(() => {})
    }
  }, [projects, cache])
}

export function useUpdateProject(id: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (body: ProjectUpdate) =>
      request<ProjectDetail>(`/projects/${id}`, {
        method: 'PATCH',
        body: JSON.stringify(body),
      }),
    onSuccess: (project) => {
      queryClient.setQueryData(detailKey(id), project)
      void queryClient.invalidateQueries({ queryKey: listKey })
      void queryClient.invalidateQueries({ queryKey: deckKey(id) })
    },
  })
}

export function useUpdateProjectTheme(id: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (body: { theme_id?: string; overrides?: ThemeOverrides }) =>
      request<ProjectDetail>(`/projects/${id}/theme`, {
        method: 'PATCH',
        body: JSON.stringify(body),
      }),
    onSuccess: (project) => {
      queryClient.setQueryData(detailKey(id), project)
      void queryClient.invalidateQueries({ queryKey: listKey })
      // 主题改变字体和组件尺寸后，服务端会重排并推进页 revision。
      void queryClient.invalidateQueries({ queryKey: deckKey(id) })
    },
  })
}

export function useDeleteProject() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => request<void>(`/projects/${id}`, { method: 'DELETE' }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: listKey }),
  })
}

export type DraftMode = 'topic' | 'text' | 'document'

export interface DraftInput {
  generationMethod?: GenerationMethod
  skillStyle?: string | null
  mode: DraftMode
  /** topic / text 模式的正文；document 模式忽略 */
  content: string
  files: File[]
  title: string
  audience: string | null
  tone: NonNullable<ProjectCreate['tone']>
  pageCount: number
  pageCountMode?: 'fixed' | 'auto'
  themeId: string
  layoutMode?: 'fixed' | 'flex'
  contentDensity?: 'concise' | 'medium' | 'detailed'
  reportBrief?: ProjectCreate['report_brief']
  travelConditions?: ProjectCreate['travel_conditions']
  onStep?: (step: string) => void
}

/**
 * 自动页数保存素材后进入对话讨论；固定页数直接启动大纲任务。
 * 素材读取失败时清理本次创建的空项目。
 */
export function useCreateDraft() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (input: DraftInput): Promise<ProjectDetail> => {
      input.onStep?.('正在创建 PPT…')
      const project = await request<ProjectDetail>('/projects', {
        method: 'POST',
        body: JSON.stringify({
          title: input.title,
          auto_title: true,
          generation_method: input.generationMethod ?? 'native',
          skill_style: input.skillStyle,
          travel_conditions: input.travelConditions,
          audience: input.audience,
          tone: input.tone,
          page_count: input.pageCount,
          page_count_mode: input.pageCountMode ?? 'fixed',
          discuss_before_outline: input.pageCountMode === 'auto',
          theme_id: input.themeId,
          layout_mode: input.layoutMode ?? 'flex',
          content_density: input.contentDensity ?? 'medium',
          report_brief: input.reportBrief,
        }),
      })

      try {
        if (input.mode === 'document') {
          for (const [index, file] of input.files.entries()) {
            input.onStep?.(`正在读取文档（${index + 1}/${input.files.length}）…`)
            const form = new FormData()
            form.append('file', file)
            await request<ProjectSource>(`/projects/${project.id}/sources/upload`, {
              method: 'POST',
              body: form,
            })
          }
        } else {
          input.onStep?.(input.mode === 'topic' ? '正在整理主题要求…' : '正在整理内容…')
          await request<ProjectSource>(`/projects/${project.id}/sources`, {
            method: 'POST',
            body: JSON.stringify({ kind: input.mode, content: input.content }),
          })
        }

        if (input.pageCountMode === 'auto') {
          input.onStep?.('正在准备讨论方案…')
        } else {
          input.onStep?.('正在生成大纲…')
          await request(`/projects/${project.id}/outline/generate`, { method: 'POST' })
        }
      } catch (error) {
        await request<void>(`/projects/${project.id}`, {
          method: 'DELETE',
        }).catch(() => {})
        throw error
      }

      return project
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: listKey }),
  })
}
