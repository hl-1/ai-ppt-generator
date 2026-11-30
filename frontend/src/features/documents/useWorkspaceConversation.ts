import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError } from '@/api/client'
import type { ConversationQuestionSpec, QuestionAnswer } from '@/components/ConversationQuestion'
import type { FileChange } from './api'
import { useNavigate } from 'react-router'
import { useRef } from 'react'
import { activeDocumentRun, documentApi, type DocumentBatch, type DocumentRun, type DocumentTemplate, type LocalPermission, type PandocTarget } from './api'
import type { WorkspacePlugin } from './plugins'
import { workbenchApi } from '@/features/workbench/api'

import type { KnowledgeOptions } from '@/features/knowledge/api'

type FileSelection = { id: string; name: string }

export function useWorkspaceConversation(runId: string | null, batchId: string | null, conversationId: string | null = null) {
  const navigate = useNavigate()
  const cache = useQueryClient()
  const request = useRef<{ signature: string; key: string } | null>(null)
  const uploaded = useRef(new WeakMap<File, string>())
  const pendingBatch = useRef<{ signature: string; key: string; itemKeys: string[] } | null>(null)
  const collectFiles = async (files: File[], picks: FileSelection[]) => {
    const fileIds = picks.map(({ id }) => id)
    for (const file of files) {
      let id = uploaded.current.get(file)
      if (!id) {
        id = (await documentApi.upload(file)).id
        uploaded.current.set(file, id)
      }
      fileIds.push(id)
    }
    return [...new Set(fileIds)]
  }
  const timeline = useQuery({
    queryKey: ['workbench-conversation', conversationId], enabled: !!conversationId,
    queryFn: () => workbenchApi.conversation(conversationId!),
    refetchInterval: (query) => query.state.data?.tasks.some((task) =>
      ['queued', 'running', 'waiting_dependencies'].includes(task.status)) ? 1200 : 3000,
  })
  const legacyTurns = useQuery({
    queryKey: ['workspace-conversation', runId],
    queryFn: () => documentApi.conversation(runId!),
    enabled: !!runId && !conversationId,
    refetchInterval: (query) =>
      query.state.data?.some(activeDocumentRun) ? 1200 : query.state.data?.some((run) => run.status === 'waiting_user') ? 3000 : false,
  })
  const turns = conversationId ? { ...timeline, data: timeline.data?.tasks.flatMap((task) => task.kind === 'document' && task.data ? [task.data] : []) } : legacyTurns
  const latest = turns.data?.findLast((run) => !run.request.batch_id && !run.request.operation)
  const prepareFileIds = async (instruction: string, files: File[], picks: FileSelection[]) => {
    const ids = await collectFiles(files, picks)
    if (!ids.length && latest && /刚才|刚刚|上述|上面|上一|这份|继续|沿用|把它|修改|改成|调整|接着/.test(instruction)) {
      const lastFiles = latest.result.files?.map((file) => file.file_id)
      ids.push(...(lastFiles?.length ? lastFiles : latest.request.file_ids).slice(0, 12))
    }
    return ids
  }
  const batch = useQuery({
    queryKey: ['workspace-batch', batchId],
    queryFn: () => documentApi.batch(batchId!),
    enabled: !!batchId,
    refetchInterval: (query) => query.state.data?.runs.some(activeDocumentRun) ? 1200 : query.state.data?.runs.some((run) => run.status === 'waiting_user') ? 3000 : false,
  })
  const sendBatch = useMutation({
    mutationFn: async ({ instruction, plugin, files, picks, template, contextTaskIds, knowledge }: {
      instruction: string; plugin?: WorkspacePlugin; files: File[]; picks: FileSelection[]; template?: DocumentTemplate;
      contextTaskIds?: string[]; knowledge?: KnowledgeOptions;
    }) => {
      if (plugin === 'local-files' || plugin === 'knowledge') throw new Error('此能力请逐项提交。')
      const ids = await collectFiles(files, picks)
      if (ids.length < 2 || ids.length > 8) throw new Error('请选择 2–8 个不同的文件。')
      const items = ids.map((id): DocumentRun['request'] => ({
        knowledge, mode: template ? 'create' : 'auto', plugin: plugin ?? 'auto', instruction, file_ids: [id], save_destination: 'workspace',
        ...(template ? { template_id: template.template_id, template_version: template.version } : {}),
        ...(contextTaskIds?.length ? { context_task_ids: contextTaskIds } : {}),
      }))
      const signature = JSON.stringify(items)
      if (pendingBatch.current?.signature !== signature) {
        pendingBatch.current = { signature, key: crypto.randomUUID(), itemKeys: items.map(() => crypto.randomUUID()) }
      }
      const { key, itemKeys } = pendingBatch.current
      return documentApi.startBatch(key, items.map((item, index) => ({ ...item, request_key: itemKeys[index] })), conversationId ?? undefined)
    },
    onSuccess: (result) => {
      pendingBatch.current = null
      cache.setQueryData(['workspace-batch', result.id], result)
      void cache.invalidateQueries({ queryKey: ['workspace-batches'] })
      void cache.invalidateQueries({ queryKey: ['workbench-history'] })
      void cache.invalidateQueries({ queryKey: ['workbench-conversation'] })
      const conversation = result.runs[0]?.request.workbench_conversation_id
      navigate(conversation ? `/create?conversation=${conversation}` : `/create?batch=${result.id}`)
    },
  })
  const cancelBatch = useMutation({
    mutationFn: documentApi.cancelBatch,
    onSuccess: (result) => {
      cache.setQueryData(['workspace-batch', result.id], result)
      void cache.invalidateQueries({ queryKey: ['workbench-conversation'] })
      void cache.invalidateQueries({ queryKey: ['workbench-history'] })
    },
  })
  const send = useMutation({
    mutationFn: async ({ instruction, plugin, files, picks, template, permission, conversionTarget, replyTo, renderOnly, contextTaskIds, knowledge, routeToken, preparedFileIds }: {
      instruction: string; plugin?: WorkspacePlugin; files: File[]; picks: FileSelection[]; template?: DocumentTemplate; permission?: LocalPermission;
      conversionTarget?: PandocTarget; replyTo?: string; renderOnly?: boolean;
      routeToken?: string; preparedFileIds?: string[];
      contextTaskIds?: string[]; knowledge?: KnowledgeOptions;
    }) => {
      if (files.length + picks.length > 12) throw new Error('每条消息最多添加 12 个文件。')
      if (plugin === 'knowledge') throw new Error('知识问答请使用知识库入口。')
      const file_ids = preparedFileIds ?? await collectFiles(files, picks)
      if (!preparedFileIds && !replyTo && !conversionTarget && !file_ids.length && latest && knowledge?.mode !== 'off'
        && /刚才|刚刚|上述|上面|上一|这份|继续|沿用|把它|修改|改成|调整|接着/.test(instruction)) {
        const lastFiles = latest.result.files?.map((file) => file.file_id)
        file_ids.push(...(lastFiles?.length ? lastFiles : latest.request.file_ids).slice(0, 12))
      }
      const body: DocumentRun['request'] = {
        knowledge,
        ...(routeToken ? { route_token: routeToken } : {}),
        mode: renderOnly ? 'render' : conversionTarget ? 'convert' : template ? 'create' : 'auto',
        plugin: plugin ?? 'auto', instruction: renderOnly ? '' : instruction || '阅读这些文件并概括内容。',
        file_ids, local_permission: permission ?? 'ask', ...(latest ? { parent_run_id: latest.id } : {}),
        ...(template ? { template_id: template.template_id, template_version: template.version } : {}),
        ...(conversionTarget ? { conversion_target: conversionTarget } : {}),
        ...(replyTo ? { reply_to: replyTo } : {}),
        ...(conversationId ? { workbench_conversation_id: conversationId } : {}),
        ...(contextTaskIds?.length ? { context_task_ids: contextTaskIds } : {}),
      }
      const signature = JSON.stringify(body)
      if (request.current?.signature !== signature) request.current = { signature, key: crypto.randomUUID() }
      return documentApi.start({ ...body, request_key: request.current.key })
    },
    onSuccess: (run) => {
      cache.setQueryData(['workspace-conversation', run.id], [...(turns.data ?? []), run])
      request.current = null
      void cache.invalidateQueries({ queryKey: ['workspace-history'] })
      void cache.invalidateQueries({ queryKey: ['workbench-history'] })
      void cache.invalidateQueries({ queryKey: ['workbench-conversation'] })
      const conversation = run.request.workbench_conversation_id
      navigate(conversation ? `/create?conversation=${conversation}` : `/create?thread=${run.id}`, { replace: !!runId || !!conversationId })
    },
  })
  const cancel = useMutation({
    mutationFn: documentApi.cancel,
    onSuccess: (run) => {
      cache.setQueryData<DocumentRun[]>(['workspace-conversation', runId], (old) =>
        old?.map((turn) => turn.id === run.id ? run : turn),
      )
      if (batchId) cache.setQueryData<DocumentBatch>(['workspace-batch', batchId], (old) =>
        old && { ...old, runs: old.runs.map((item) => item.id === run.id ? run : item) },
      )
      void cache.invalidateQueries({ queryKey: ['workspace-history'] })
      void cache.invalidateQueries({ queryKey: ['workspace-conversation'] })
      void cache.invalidateQueries({ queryKey: ['local-recoveries'] })
      void cache.invalidateQueries({ queryKey: ['workbench-conversation'] })
      void cache.invalidateQueries({ queryKey: ['workbench-history'] })
    },
  })
  const refreshLocal = async () => {
    await Promise.all([
      cache.invalidateQueries({ queryKey: ['workspace-conversation'] }),
      cache.invalidateQueries({ queryKey: ['workspace-history'] }),
      cache.invalidateQueries({ queryKey: ['local-recoveries'] }),
      cache.invalidateQueries({ queryKey: ['workspace-batch'] }),
      cache.invalidateQueries({ queryKey: ['file-change'] }),
      cache.invalidateQueries({ queryKey: ['workbench-conversation'] }),
      cache.invalidateQueries({ queryKey: ['workbench-history'] }),
    ])
  }
  const decision = useMutation({
    mutationFn: ({ id, approve }: { id: string; approve: boolean }) => documentApi.localDecision(id, approve),
    onSuccess: refreshLocal,
  })
  const rollback = useMutation({ mutationFn: documentApi.localRollback, onSuccess: refreshLocal })
  const answerKey = useRef<{ signature: string; key: string } | null>(null)
  const answer = useMutation({
    mutationFn: ({ id, question, value }: { id: string; question: ConversationQuestionSpec; value: QuestionAnswer }) => {
      const signature = JSON.stringify({ id, question: question.question_id, value })
      if (answerKey.current?.signature !== signature) answerKey.current = { signature, key: crypto.randomUUID() }
      return documentApi.answer(id, question, value, answerKey.current.key)
    },
    onSuccess: async () => { answerKey.current = null; await refreshLocal() },
    onError: async (error) => { if (error instanceof ApiError && error.status === 409) await refreshLocal() },
  })
  const undoKey = useRef<{ signature: string; key: string } | null>(null)
  const undo = useMutation({
    mutationFn: ({ id, change }: { id: string; change: FileChange }) => {
      const signature = `${id}:${change.change_id}`
      if (undoKey.current?.signature !== signature) undoKey.current = { signature, key: crypto.randomUUID() }
      return documentApi.undo(id, change, undoKey.current.key)
    },
    onSuccess: async () => { undoKey.current = null; await refreshLocal() },
    onError: async () => { await refreshLocal() },
  })
  return { turns, latest, send, cancel, batch, sendBatch, cancelBatch, decision, rollback, answer, undo, timeline, prepareFileIds }
}
