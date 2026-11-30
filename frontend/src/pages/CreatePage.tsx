import { FileText, Paperclip, Repeat2, X } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate, useSearchParams } from 'react-router'
import { request } from '@/api/client'
import { AssistantMessage, ConversationHeader, WorkspaceLayout } from '@/components/WorkspaceLayout'
import { ConversationQuestion, type ConversationQuestionSpec } from '@/components/ConversationQuestion'
import { FileChangePreview } from '@/features/documents/FileChangePreview'
import { ConversationComposer } from '@/components/ConversationComposer'
import { ConversationLog } from '@/components/ConversationLog'
import { useCallableSkills, usePresentationMethods } from '@/features/agents/capabilities'
import { parseSkillCommand } from '@/features/agents/skillCommands'
import { clearConversationSeed, useConversationSeed } from '@/features/agents/newConversationSeed'
import type { ProjectDetail } from '@/features/projects/types'
import { errorMessage } from '@/lib/errors'
import { activeDocumentRun, documentApi, type DocumentTemplate, type LocalPermission, type PandocTarget, type FileChange } from '@/features/documents/api'
import { LocalRecoveries } from '@/features/documents/LocalRecoveries'
import { LocalPermissionPicker } from '@/features/documents/LocalPermissionPicker'
import { TaskStopControl } from '@/features/agents/ForceStopButton'
import { TemplatePicker } from '@/features/documents/TemplatePicker'
import { WorkspaceRunResult } from '@/features/documents/WorkspaceRunResult'
import { WorkspaceFilePreview } from '@/features/documents/WorkspaceFilePreview'
import { workspaceArtifactHref, workspaceArtifacts, type WorkspaceArtifact } from '@/features/documents/workspaceArtifacts'
import { useWorkspaceConversation } from '@/features/documents/useWorkspaceConversation'
import { workspaceAgents, workspacePlugins, type WorkspacePlugin } from '@/features/documents/plugins'
import { workbenchApi, type IntentInput, type ResolvedIntent, type PresentationHistoryItem } from '@/features/workbench/api'
import { HistoryPreview } from '@/features/workbench/HistoryPreview'
import { WorkbenchTaskResult } from '@/features/workbench/WorkbenchTaskResult'
import { KnowledgeScopePicker } from '@/features/workbench/KnowledgeScopePicker'
import { knowledgeApi } from '@/features/knowledge/api'

const pandocExtensions = ['.md', '.markdown', '.html', '.htm', '.tex', '.latex']
const isPandocSource = (file: File) => pandocExtensions.some((suffix) => file.name.toLowerCase().endsWith(suffix))

export default function CreatePage() {
  const navigate = useNavigate()
  const cache = useQueryClient()
  const [params] = useSearchParams()
  const thread = params.get('thread')
  const batchId = params.get('batch')
  const conversationId = params.get('conversation')
  const linkedArtifactKey = params.get('artifact')
  const linkedLine = Number(params.get('line')) || undefined
  const workspace = useWorkspaceConversation(thread, batchId, conversationId)
  const capability = useQuery({ queryKey: ['local-files-capability'], queryFn: documentApi.localCapability })
  const [permission, setPermission] = useState<LocalPermission>('ask')
  const catalog = useCallableSkills()
  const methods = usePresentationMethods()
  const skills = catalog.data ?? []
  const seed = useConversationSeed()
  const [draft, setDraft] = useState(seed?.instruction ?? '')
  const [files, setFiles] = useState<File[]>(() => seed?.files ?? [])
  const [selectedSkill, setSelectedSkill] = useState(seed?.skill)
  const [plugin, setPlugin] = useState<WorkspacePlugin | undefined>(seed?.plugin)
  const [knowledgeSpaces, setKnowledgeSpaces] = useState<string[]>(seed?.knowledgeSpaceIds ?? [])
  const [contextTasks, setContextTasks] = useState<string[]>(seed?.contextTaskIds ?? [])
  const [template, setTemplate] = useState<DocumentTemplate>()
  const [templatesOpen, setTemplatesOpen] = useState(false)
  const [batchMode, setBatchMode] = useState(false)
  const [pandoc, setPandoc] = useState<{ target: PandocTarget; file?: File; error?: string }>()
  const [picks, setPicks] = useState<{ id: string; name: string }[]>([])
  const [downloadError, setDownloadError] = useState('')
  const [previewSelection, setPreviewSelection] = useState<{ scope: string; artifactKey: string; line?: number }>()
  const [changeSelection, setChangeSelection] = useState<{ scope: string; runId: string; change: FileChange }>()
  const [versionSelection, setVersionSelection] = useState<{ scope: string; artifact: WorkspaceArtifact }>()
  const [historySelection, setHistorySelection] = useState<{ scope: string; item: PresentationHistoryItem }>()
  const seenUndo = useRef(new Set<string>())
  const [paneRequest, setPaneRequest] = useState<{ pane: 'preview'; key: number }>()
  const draftInput = useRef<HTMLTextAreaElement>(null)
  const pandocInput = useRef<HTMLInputElement>(null)
  const [chooseSkill, setChooseSkill] = useState(false)
  const pending = useRef<{ key: string; command: string; submittedAt: string } | null>(null)
  const created = useRef<ProjectDetail | null>(null)
  const [routed, setRouted] = useState<{ input: IntentInput; result: ResolvedIntent }>()
  const [clarification, setClarification] = useState('')
  const routeCache = useRef<{ signature: string; result: ResolvedIntent } | undefined>(undefined)
  const seedId = seed?.id
  useEffect(() => { clearConversationSeed(seedId) }, [seedId])
  const currentConversation = async () => conversationId ?? (thread
    ? (await workbenchApi.resolve('document', thread)).conversation_id
    : undefined)
  const clearInput = () => { routeCache.current = undefined; setRouted(undefined); setClarification(''); setChooseSkill(false); setDraft(''); setFiles([]); setPicks([]); setContextTasks([]); setTemplate(undefined); setTemplatesOpen(false) }
  const refreshTimeline = () => {
    void cache.invalidateQueries({ queryKey: ['workbench-conversation'] })
    void cache.invalidateQueries({ queryKey: ['workbench-history'] })
  }
  const knowledgeRequest = useRef<{ signature: string; key: string } | null>(null)
  const askKnowledge = useMutation({
    mutationFn: async () => {
      if (!knowledgeSpaces.length) throw new Error('请选择知识资料范围。')
      const signature = JSON.stringify([draft.trim(), knowledgeSpaces, conversationId])
      if (knowledgeRequest.current?.signature !== signature) knowledgeRequest.current = { signature, key: crypto.randomUUID() }
      return knowledgeApi.query(draft.trim(), { space_ids: knowledgeSpaces }, 'answer', await currentConversation(), knowledgeRequest.current.key)
    },
    onSuccess: (answer) => {
      knowledgeRequest.current = null
      clearInput(); refreshTimeline()
      if (answer.workbench_conversation_id) navigate(`/create?conversation=${answer.workbench_conversation_id}`)
    },
  })

  const start = useMutation({
    mutationFn: async (selection: { skill: string; input: IntentInput; result: ResolvedIntent }) => {
      const command = JSON.stringify([selection.skill, selection.input])
      if (pending.current?.command !== command) {
        pending.current = { key: crypto.randomUUID(), command, submittedAt: new Date().toISOString() }
        created.current = null
      }
      const project = selection.skill === 'native'
        ? await request<ProjectDetail>('/workbench/presentations', {
          method: 'POST', body: JSON.stringify({ request_key: pending.current.key, route_token: selection.result.route_token, method: 'native' }),
        })
        : await request<ProjectDetail>('/skill-sessions', {
          method: 'POST', body: JSON.stringify({
            skill: selection.skill, instruction: selection.input.instruction,
            request_key: pending.current.key, route_token: selection.result.route_token,
            workbench_conversation_id: selection.input.workbench_conversation_id,
            context_task_ids: selection.input.context_task_ids ?? [],
          }),
        })
      created.current = project
      return project
    },
    onSuccess: (project) => {
      clearInput()
      cache.setQueryData(['projects', project.id], project)
      void cache.invalidateQueries({ queryKey: ['projects'] })
      refreshTimeline()
      navigate(`/projects/${project.id}`)
    },
  })
  const route = useMutation({
    mutationFn: async () => {
      const typed = !plugin && parseSkillCommand(draft, skills)
      const skillId = typed ? typed.skill : selectedSkill
      const entry = skills.find((item) => item.id === skillId)
      if (skillId && (!entry || !entry.available)) throw new Error(entry?.unavailable_reason ?? '所选 Skill 暂不可用，请刷新或移除选择。')
      const instruction = typed ? typed.instruction : draft.trim()
      const submittedInstruction = instruction || (files.length || picks.length ? '阅读这些文件并概括内容。' : '')
      const fileIds = await workspace.prepareFileIds(instruction, files, picks)
      const selectedPlugin = plugin ?? (entry?.invocation?.plugin === 'local-files' ? 'local-files' : undefined)
      const input: IntentInput = {
        instruction: submittedInstruction, file_ids: fileIds, plugin: selectedPlugin ?? 'auto', selected_skill: skillId,
        explicit_command: !!typed, workbench_conversation_id: await currentConversation(), context_task_ids: contextTasks,
        clarification_context: routed && routed.input.instruction !== submittedInstruction && ['clarify', 'create-presentation'].includes(routed.result.action)
          ? `此前请求：${routed.input.instruction}\n待补充事项：${routed.result.clarification ?? '选择演示文稿制作方式'}\n本轮输入为当前最新要求。`.slice(0, 8000)
          : undefined,
      }
      const signature = JSON.stringify(input)
      const result = routeCache.current?.signature === signature
        ? routeCache.current.result : await workbenchApi.route(input)
      routeCache.current = { signature, result }
      setRouted({ input, result })
      if (result.action === 'clarify') {
        setClarification(result.clarification ?? '请补充具体要求。')
      } else if (result.action === 'create-presentation') {
        if (result.method) start.mutate({ skill: result.method, input, result })
        else setChooseSkill(true)
      } else {
        await workspace.send.mutateAsync({ instruction: submittedInstruction, files: [], picks: [], plugin: selectedPlugin,
          permission, contextTaskIds: contextTasks, preparedFileIds: fileIds, routeToken: result.route_token,
        }, { onSuccess: clearInput })
      }
    },
  })
  const recentBatches = useQuery({ queryKey: ['workspace-batches'], queryFn: documentApi.batches, enabled: batchMode })
  const batch = workspace.batch.data
  const running = !!workspace.turns.data?.some(activeDocumentRun) || !!batch?.runs.some(activeDocumentRun)
    || !!workspace.timeline.data?.tasks.some((task) => ['queued', 'running', 'waiting_dependencies'].includes(task.status))
  const busy = route.isPending || start.isPending || askKnowledge.isPending || workspace.send.isPending || workspace.sendBatch.isPending || workspace.decision.isPending || workspace.rollback.isPending || workspace.answer.isPending || workspace.undo.isPending
  const localRoot = capability.data?.enabled ? capability.data.root : null
  const turns = useMemo(() => batchId ? batch?.runs ?? [] : workspace.turns.data ?? [], [batchId, batch?.runs, workspace.turns.data])
  const waitingRun = turns.find((run) => run.status === 'waiting_user') ?? turns.find((run) =>
    ['completed', 'failed'].includes(run.status) && !run.result.pending_input?.question_id && !run.result.answered_input && (run.result.pending_input?.kind === 'local_delete_path' || run.result.local_clarification === 'delete_path')
    && !turns.some((child) => child.request.parent_run_id === run.id))
  const awaitingApproval = !!waitingRun
  const waitingAction = waitingRun?.result.local_action
  const pendingQuestion: ConversationQuestionSpec | undefined = waitingRun && (
    waitingRun.result.pending_input?.prompt ? waitingRun.result.pending_input
    : waitingAction?.state === 'pending' ? {
      question_id: waitingRun.id, prompt: '是否允许这次本地文件操作？',
      description: `${({ save: '保存文件', mkdir: '创建目录', delete: '移入恢复区', read: '读取文件', list: '读取目录' })[waitingAction.operation]} · ${waitingAction.path}`,
      options: [{ id: 'approve', label: '允许执行' }, { id: 'reject', label: '拒绝' }],
    } : { question_id: waitingRun.id, prompt: '请提供要操作的本地文件路径', input: { type: 'path', label: '本地文件路径' } }
  ) || undefined

  const removedArtifacts: WorkspaceArtifact[] = []
  const artifactsByRun = new Map(turns.map((run) => {
    const removed = new Set(run.removed_artifact_file_ids)
    const available = workspaceArtifacts(run).filter((artifact) => {
      if (!removed.has(artifact.fileId)) return true
      removedArtifacts.push(artifact)
      return false
    })
    return [run.id, available]
  }))
  const entries = Array.from(artifactsByRun.values()).reverse().flat()
  const previews = new Map(entries.filter((item) => item.preview?.pages.length).map((item) => [item.fileId, item]))
  const localPaths = new Map<string, Map<string, string>>()
  for (const { fileId, localPath, runId } of entries) {
    if (!localPath) continue
    const paths = localPaths.get(fileId) ?? new Map()
    if (!paths.has(localPath)) paths.set(localPath, runId)
    localPaths.set(fileId, paths)
  }
  const baseArtifacts = entries.map((item) => {
    const source = previews.get(item.fileId)
    const paths = localPaths.get(item.fileId)
    const knownPath = !item.localPath && paths?.size === 1 ? paths.entries().next().value : undefined
    return {
      ...item,
      ...(source && !item.preview?.pages.length ? { preview: source.preview, previewRunId: source.runId } : {}),
      ...(knownPath ? { localPath: knownPath[0], localRunId: knownPath[1] } : {}),
    }
  })
  const previewScope = conversationId ?? batchId ?? turns[0]?.id ?? ''
  const artifacts = versionSelection?.scope === previewScope && !baseArtifacts.some((item) => item.key === versionSelection.artifact.key)
    ? [...baseArtifacts, versionSelection.artifact] : baseArtifacts
  const selectedChange = changeSelection?.scope === previewScope ? changeSelection : undefined
  const selectedHistory = historySelection?.scope === previewScope ? historySelection.item : undefined
  const linkedArtifactRemoved = removedArtifacts.some((item) => item.key === linkedArtifactKey)
  const selectedArtifact = (
    previewSelection?.scope === previewScope
      ? artifacts.find((item) => item.key === previewSelection.artifactKey)
      : undefined
  ) ?? (linkedArtifactRemoved ? undefined : artifacts.find((item) => item.key === linkedArtifactKey)
    ?? artifacts.find((item) => !item.inputOnly && item.preview?.pages.length)
    ?? artifacts.find((item) => !item.inputOnly) ?? artifacts[0])
  const previewLine = previewSelection?.scope === previewScope && previewSelection.artifactKey === selectedArtifact?.key
    ? previewSelection.line : selectedArtifact?.key === linkedArtifactKey ? linkedLine : undefined
  const linkRequestedPane = useMemo(() => linkedArtifactKey ? { pane: 'preview' as const, key: 0 } : undefined, [linkedArtifactKey])
  const previewAvailable = !!(selectedHistory || batchId || (plugin && plugin !== 'knowledge') || pandoc || template || files.length || picks.length || artifacts.length || linkedArtifactRemoved ||
    turns.some((run) => run.request.file_ids.length || run.request.template_id ||
      (run.result.agent && run.result.agent !== 'text-assistant') ||
      (run.request.plugin && run.request.plugin !== 'auto') ||
      (run.request.mode !== 'auto' && run.request.mode !== 'read')))
  const conversationTitle = workspace.timeline.data?.display_title ?? turns[0]?.request.instruction.slice(0, 45)
  const lastStatus = workspace.latest?.status
  useEffect(() => {
    if (thread && lastStatus && !running) void cache.invalidateQueries({ queryKey: ['workspace-history'] })
  }, [cache, lastStatus, running, thread])

  const send = () => {
    if (busy || running || awaitingApproval) return
    if (plugin === 'knowledge') { askKnowledge.mutate(); return }
    if (pandoc) {
      if (!pandoc.file) return
      const label = pandoc.target === 'docx' ? 'Word' : 'PDF'
      workspace.send.mutate({
        instruction: `将《${pandoc.file.name}》转换为 ${label}`,
        conversionTarget: pandoc.target, files: [pandoc.file], picks: [], template,
      }, {
        onSuccess: () => { setPandoc(undefined); setTemplatesOpen(false); setTemplate(undefined) },
      })
      return
    }
    if (batchMode) {
      workspace.sendBatch.mutate({ instruction: draft.trim(), files, picks, plugin, template, contextTaskIds: contextTasks }, {
        onSuccess: () => {
          setBatchMode(false); setTemplatesOpen(false); setTemplate(undefined)
          clearInput()
        },
      })
      return
    }
    setChooseSkill(false)
    setClarification('')
    if (template) {
      workspace.send.mutate({ instruction: draft.trim(), files, picks, plugin, template, permission, contextTaskIds: contextTasks }, { onSuccess: clearInput })
    } else route.mutate()

  }

  const onDownload = (id: string, name: string) => {
    setDownloadError('')
    void documentApi.download(id, name).catch((error: Error) => setDownloadError(errorMessage(error, '下载失败。')))
  }
  const onUseFile = (id: string, name: string) => {
    setPandoc(undefined)
    setPicks((current) => current.some((item) => item.id === id) || current.length + files.length >= (batchMode ? 8 : 12)
      ? current : [...current, { id, name }])
    requestAnimationFrame(() => draftInput.current?.focus())
  }
  const onOpenArtifact = (artifact: WorkspaceArtifact, line?: number) => {
    setHistorySelection(undefined)
    setDownloadError('')
    setChangeSelection(undefined)
    setPreviewSelection({ scope: previewScope, artifactKey: artifact.key, line })
    setPaneRequest((current) => ({ pane: 'preview', key: (current?.key ?? 0) + 1 }))
  }
  const onCompare = (runId: string, change: FileChange) => {
    setHistorySelection(undefined)
    const artifact = artifacts.find((item) => item.fileId === change.after_file_id)
    if (artifact) setPreviewSelection({ scope: previewScope, artifactKey: artifact.key })
    setChangeSelection({ scope: previewScope, runId, change })
    setPaneRequest((current) => ({ pane: 'preview', key: (current?.key ?? 0) + 1 }))
  }
  useEffect(() => {
    for (const id of [workspace.undo.data?.id, workspace.rollback.data?.id]) {
      if (!id || seenUndo.current.has(id)) continue
      const run = turns.find((item) => item.id === id && ['completed', 'partial'].includes(item.status))
      const artifact = run && workspaceArtifacts(run).find((item) => !item.inputOnly)
      if (artifact) {
        seenUndo.current.add(id)
        setPreviewSelection({ scope: previewScope, artifactKey: artifact.key })
        setChangeSelection(undefined)
        setPaneRequest((current) => ({ pane: 'preview', key: (current?.key ?? 0) + 1 }))
      }
    }
  }, [workspace.undo.data?.id, workspace.rollback.data?.id, turns, previewScope])
  const sendError = workspace.send.error || workspace.sendBatch.error
  const messageError = route.error || start.error || askKnowledge.error || sendError || workspace.turns.error || workspace.cancel.error || workspace.batch.error || workspace.cancelBatch.error || workspace.decision.error || workspace.rollback.error || workspace.undo.error || workspace.answer.error
  const showWelcome = !conversationId && !thread && !batchId && !chooseSkill && !route.isPending && !start.isError && !sendError
  const timelineEntries = workspace.timeline.data?.tasks ?? turns.map((run) => ({ id: run.id, kind: 'document' as const, data: run }))
  return <WorkspaceLayout previewAvailable={previewAvailable} previewLabel="文件工作区" paneRequest={paneRequest ?? linkRequestedPane} chat={<>
    <ConversationHeader title={batchId ? '批量处理文件' : conversationTitle || '新建对话'} showStatus={false} badge={null} busy={busy || running}
      detail={route.isPending ? '正在理解请求…' : start.isPending ? '正在准备演示文稿…' : undefined} error={!!messageError} />
    <ConversationLog projectId={conversationId ?? batchId ?? turns[0]?.request.conversation_id ?? thread ?? 'new'} className="create-conversation-scroll">
      <div className="mx-auto w-full max-w-3xl">
        {showWelcome && <div className="create-conversation-welcome">
          <h2>今天想处理什么？</h2>
          <p>直接输入问题，或点「添加」选择工具</p>
        </div>}
        {(((thread || conversationId) && workspace.turns.isPending) || (batchId && workspace.batch.isPending)) && <p role="status" className="py-5 text-sm text-ink-muted">正在加载对话…</p>}
        {timelineEntries.length > 0 && <div className="space-y-6 py-6">
          {batch && <div className="flex items-start justify-between gap-4">
            <div><p className="whitespace-pre-wrap text-sm">{turns[0].request.instruction}</p>
              <p className="mt-1 text-xs text-ink-muted">已结束 {turns.filter((run) => !activeDocumentRun(run) && run.status !== 'waiting_user').length}/{turns.length} 项</p>
            </div>
            {running && <TaskStopControl pending={workspace.cancelBatch.isPending} onStop={() => workspace.cancelBatch.mutate(batch.id)} />}
          </div>}
          {timelineEntries.map((entry) => {
            const useResult = () => {
              setContextTasks((items) => items.includes(entry.id) ? items : [...items, entry.id].slice(0, 8))
              if (entry.kind === 'document' && entry.data) {
                const removed = new Set(entry.data.removed_artifact_file_ids)
                const selected = workspaceArtifacts(entry.data).filter((artifact) => !artifact.inputOnly && !removed.has(artifact.fileId))
                setPicks((items) => Array.from(new Map([...items, ...selected.map((artifact) => ({ id: artifact.fileId, name: artifact.filename }))].map((item) => [item.id, item])).values()).slice(0, Math.max(0, 12 - files.length)))
              }
              draftInput.current?.focus()
            }
            if (entry.kind !== 'document') return <section key={entry.id} data-conversation-entry={`task:${entry.id}`} className="space-y-4">
              <div className="flex justify-end"><p className="max-w-[94%] whitespace-pre-wrap rounded-xl bg-surface-soft px-3.5 py-2.5 text-[15px] leading-6">{entry.instruction}</p></div>
              <AssistantMessage><WorkbenchTaskResult task={entry} onUseResult={useResult} onRefresh={refreshTimeline} /></AssistantMessage>
            </section>
            const run = entry.data
            if (!run) return <p key={entry.id} className="text-sm text-ink-muted">原任务已不可用。</p>
            const groupId = run.request.batch_id
            const group = groupId ? turns.filter((item) => item.request.batch_id === groupId) : []
            return <section key={run.id} data-conversation-entry={`run:${run.id}`} className="space-y-4">
            {!batchId && groupId && group[0]?.id === run.id && <div className="flex items-center justify-between gap-3 border-b border-line py-2 text-xs text-ink-muted">
              <span>批量处理 · 已结束 {group.filter((item) => !activeDocumentRun(item) && item.status !== 'waiting_user').length}/{group.length} 项</span>
              {group.some(activeDocumentRun) && <TaskStopControl pending={workspace.cancelBatch.isPending} onStop={() => workspace.cancelBatch.mutate(groupId)} />}
            </div>}
            <div className="flex justify-end">
              <p className="max-w-[94%] whitespace-pre-wrap rounded-xl bg-surface-soft px-3.5 py-2.5 text-[15px] leading-6">
                {run.request.mode === 'render' && !run.request.instruction
                  ? `预览 ${run.request.input_filenames?.[0] ?? '文件'}`
                  : (batchId || groupId) ? run.request.input_filenames?.join('、') || run.request.instruction : run.request.instruction}
              </p>
            </div>
            <AssistantMessage author={workspaceAgents[run.result.agent ?? run.events.find((event) => event.agent)?.agent ?? ''] ?? 'AI 助手'}>
              <WorkspaceRunResult run={run} onCancel={() => workspace.cancel.mutate(run.id)}
                onOpenHistoryItem={(item) => {
                  setHistorySelection({ scope: previewScope, item }); setChangeSelection(undefined)
                  setPaneRequest((current) => ({ pane: 'preview', key: (current?.key ?? 0) + 1 }))
                }}
                cancelling={workspace.cancel.isPending}
                artifacts={artifactsByRun.get(run.id) ?? []} selectedArtifact={selectedArtifact?.key} onOpenArtifact={onOpenArtifact}
                linkableArtifacts={artifacts} removedArtifacts={removedArtifacts}
                artifactHref={(artifact, line) => workspaceArtifactHref(artifact, { batch: batchId, conversation: conversationId, line })}
                actionBusy={busy || running} rollbackRun={turns.find((item) => item.id === run.result.local_action?.rollback_id)}
                runs={turns} onCompare={(change) => onCompare(run.id, change)}
                onUndo={(change) => workspace.undo.mutate({ id: run.id, change })}
                undoPending={workspace.undo.isPending ? workspace.undo.variables?.change.change_id : undefined}
                undoError={workspace.undo.error && workspace.undo.variables?.id === run.id ? { id: workspace.undo.variables.change.change_id, message: errorMessage(workspace.undo.error) } : undefined}
                onRollback={() => workspace.rollback.mutate(run.id)} />
              {conversationId && ['completed', 'partial'].includes(run.status) && <button type="button" onClick={useResult} className="mt-3 text-xs text-ink-muted hover:text-accent">将此结果用于下一步</button>}
            </AssistantMessage>
          </section>})}
        </div>}
        {clarification && <AssistantMessage><p>{clarification}</p></AssistantMessage>}
        {chooseSkill && routed && <div className="space-y-4 py-6">
          <div className="flex justify-end"><p className="max-w-[94%] whitespace-pre-wrap rounded-xl bg-surface-soft px-3.5 py-2.5 text-[15px] leading-6">{routed.input.instruction}</p></div>
          <AssistantMessage>
            {routed.result.history_message && <p className="whitespace-pre-wrap">{routed.result.history_message}</p>}
            <p>请选择演示文稿制作方式，也可以继续输入补充或纠正要求。</p>
          </AssistantMessage>
          {methods.isPending && <p role="status">正在加载制作方式…</p>}
          {methods.isError && <button type="button" onClick={() => void methods.refetch()}>加载失败，点击重试</button>}
          <div className="flex flex-wrap gap-3">{methods.data?.map((method) => <button type="button" key={method.id}
            disabled={busy || running} className="max-w-xs rounded-xl border border-line px-4 py-3 text-left hover:bg-surface-soft disabled:opacity-40"
            onClick={() => start.mutate({ skill: method.id, ...routed })}>
            <span className="block font-semibold">{method.name}</span><span className="mt-1 block text-sm text-ink-muted">{method.description}</span>
          </button>)}</div>
          <button type="button" disabled={busy} className="text-sm text-ink-muted hover:underline" onClick={() => { setChooseSkill(false); setRouted(undefined); routeCache.current = undefined }}>取消制作</button>
        </div>}
        {messageError && <div className="py-5">
          <p role="alert" className="text-sm text-negative">{errorMessage(messageError, sendError?.message || undefined)}</p>
          {created.current && <button type="button" className="mt-3 text-sm text-accent" onClick={() => navigate(`/projects/${created.current!.id}`)}>进入已保存的对话，继续补充材料</button>}
        </div>}
      </div>
    </ConversationLog>
    {pendingQuestion && waitingRun ? <ConversationQuestion key={`${waitingRun.id}:${pendingQuestion.question_id}`} question={pendingQuestion}
      busy={workspace.answer.isPending || workspace.decision.isPending || workspace.send.isPending || workspace.cancel.isPending}
      error={workspace.answer.error ? errorMessage(workspace.answer.error) : workspace.decision.error ? errorMessage(workspace.decision.error) : workspace.send.error ? errorMessage(workspace.send.error) : null}
      onSubmit={(value) => {
        if (waitingAction?.state === 'pending') workspace.decision.mutate({ id: waitingRun.id, approve: value.option_id === 'approve' })
        else if (waitingRun.result.pending_input?.question_id) workspace.answer.mutate({ id: waitingRun.id, question: pendingQuestion, value })
        else workspace.send.mutate({ instruction: value.text ?? '', files: [], picks: [], replyTo: waitingRun.id })
      }} /> : <ConversationComposer value={draft} onChange={(value) => { setDraft(value); setChooseSkill(false); setClarification('') }} onSend={send} busy={busy} disabled={running || awaitingApproval}
      showTextInput={!pandoc}
      filePicker={pandoc ? { ref: pandocInput, accept: pandocExtensions.join(','), multiple: false } : undefined}
      localFilesEnabled={!!localRoot && !batchMode}
      toolbar={localRoot && !batchMode && !pandoc && <><LocalPermissionPicker value={permission} onChange={setPermission} root={localRoot} disabled={busy || running || awaitingApproval} />
        <LocalRecoveries onOpenRun={(id) => navigate(`/create?thread=${id}`)} /></>}
      textareaRef={draftInput} maxLength={selectedSkill ? 20100 : 12000}
      placeholder={plugin ? `${workspacePlugins[plugin].label} · 说说你想做什么…` : '输入消息，或添加文件…'}
      plugin={plugin} onPluginChange={(id) => {
        setPandoc(undefined)
        setPlugin(id)
        if (id === 'local-files' || id === 'knowledge') setBatchMode(false)
        if (id) { setSelectedSkill(undefined); setChooseSkill(false) }
        if (id !== 'documents' && id !== 'pdf') setTemplate(undefined)
      }}
      onPandoc={() => {
        if (pandoc) return
        setPandoc({ target: 'docx', file: files.length === 1 && !picks.length && isPandocSource(files[0]) ? files[0] : undefined })
        setContextTasks([])
        setBatchMode(false); setPlugin(undefined); setSelectedSkill(undefined); setChooseSkill(false)
      }}
      onTemplates={() => setTemplatesOpen((open) => !open)}
      onBatch={() => {
        setPandoc(undefined)
        setBatchMode((open) => !open)
        if (plugin === 'local-files' || plugin === 'knowledge') setPlugin(undefined)
        setSelectedSkill(undefined); setChooseSkill(false)
      }}
      selectedSkill={selectedSkill} onSkillChange={(id) => {
        setSelectedSkill(id)
        if (id) { setChooseSkill(false); setTemplate(undefined); setBatchMode(false) }
      }}
      onFiles={(incoming) => {
        if (pandoc) {
          const [file] = incoming
          setPandoc(isPandocSource(file)
            ? { target: pandoc.target, file }
            : { ...pandoc, file: undefined, error: '请选择 Markdown、HTML 或 LaTeX 文件。' })
        } else {
          setFiles((current) => [...current, ...incoming].slice(0, Math.max(current.length, (batchMode ? 8 : 12) - picks.length)))
        }
      }}
      beforeInput={<>
        {plugin === 'knowledge' && <KnowledgeScopePicker selected={knowledgeSpaces} onChange={setKnowledgeSpaces} disabled={busy || running} />}
        {plugin === 'knowledge' && (!!files.length || !!picks.length || !!contextTasks.length) && <p role="status" className="mb-2 text-xs text-ink-muted">知识问答使用上面选择的资料范围。请移除附件和任务参考后发送，或切换到文档能力处理这些材料。</p>}
        {!!contextTasks.length && <div className="mb-2 flex flex-wrap gap-2">{contextTasks.map((id) => <span key={id} className="flex max-w-full items-center gap-2 rounded-lg bg-surface-soft px-2 py-1 text-xs">
          <span className="truncate">参考：{workspace.timeline.data?.tasks.find((task) => task.id === id)?.instruction.slice(0, 35) ?? '已选任务结果'}</span>
          <button type="button" aria-label="移除参考结果" disabled={busy || running} onClick={() => setContextTasks((items) => items.filter((value) => value !== id))}><X className="size-3" /></button>
        </span>)}</div>}
        {pandoc && <section aria-label="Pandoc 格式转换" className="mb-2 space-y-2 rounded-xl border border-line px-3 py-2">
          <div className="flex items-center gap-2">
            <Repeat2 className="size-4 shrink-0 text-ink-muted" />
            <p className="flex-1 text-sm font-medium">Pandoc 格式转换</p>
            <button type="button" aria-label="关闭 Pandoc 格式转换" disabled={busy || running || awaitingApproval}
              onClick={() => { setPandoc(undefined); requestAnimationFrame(() => draftInput.current?.focus()) }}
              className="rounded p-1 hover:bg-surface-soft disabled:opacity-40"><X className="size-4" /></button>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" disabled={busy || running || awaitingApproval} onClick={() => pandocInput.current?.click()}
              aria-label={pandoc.file ? `更换源文件 ${pandoc.file.name}` : '选择源文件'}
              className="flex min-w-0 max-w-full items-center gap-1.5 rounded-lg border border-line px-2 py-1.5 text-xs hover:bg-surface-soft disabled:opacity-40">
              <Paperclip className="size-3.5 shrink-0" /><span className="truncate">{pandoc.file?.name ?? '选择源文件'}</span>
            </button>
            <label className="flex shrink-0 items-center gap-1.5 text-xs text-ink-muted">
              转换为
              <select value={pandoc.target} disabled={busy || running || awaitingApproval}
                onChange={(event) => setPandoc({ ...pandoc, target: event.currentTarget.value as PandocTarget })}
                className="rounded-lg border border-line bg-surface px-2 py-1.5 text-ink disabled:opacity-40">
                <option value="docx">Word (.docx)</option>
                <option value="pdf">PDF (.pdf)</option>
              </select>
            </label>
          </div>
          {!pandoc.file && <p className="text-xs text-ink-muted">支持 Markdown、HTML 和 LaTeX。每次转换一个文件。</p>}
          {pandoc.error && <p role="alert" className="text-xs text-negative">{pandoc.error}</p>}
        </section>}
        {batchMode && <section aria-label="批量处理文件" className="mb-3 rounded-xl border border-line bg-surface px-3 py-2">
          <div className="flex items-center justify-between gap-2">
            <p className="text-sm">添加 2–8 个文件。每个文件使用同一条指令，分别处理。</p>
            <button type="button" aria-label="关闭批量模式" disabled={busy} onClick={() => setBatchMode(false)} className="rounded p-1 hover:bg-surface-soft"><X className="size-4" /></button>
          </div>
          {!!recentBatches.data?.length && <details className="mt-1 text-xs">
            <summary className="cursor-pointer text-ink-muted">最近批量任务</summary>
            <ul className="mt-1 max-h-28 overflow-y-auto">{recentBatches.data.map((item) => <li key={item.id}>
              <button type="button" className="block w-full truncate rounded px-2 py-1 text-left hover:bg-surface-soft" onClick={() => {
                setBatchMode(false); navigate(`/create?batch=${item.id}`)
              }}>{item.title}</button>
            </li>)}</ul>
          </details>}
        </section>}
        {templatesOpen && <TemplatePicker onClose={() => { setTemplatesOpen(false); draftInput.current?.focus() }}
          onPick={(item) => {
            setTemplate(item); setTemplatesOpen(false); setSelectedSkill(undefined)
            if (!pandoc) setPlugin('documents')
            setChooseSkill(false); draftInput.current?.focus()
          }} />}
        {template && <span className="mb-2 inline-flex max-w-full items-center gap-2 rounded-lg bg-surface-soft px-3 py-1.5 text-xs">
          <FileText className="size-3.5 shrink-0" /><span className="truncate">{template.name} · v{template.version}</span>
          <button type="button" aria-label={`移除模板 ${template.name}`} disabled={busy || running} onClick={() => setTemplate(undefined)}><X className="size-3" /></button>
        </span>}
        {!pandoc && files.length + picks.length > 0 && <div className="mb-2 flex flex-wrap gap-2">
        {[...files.map((file, index) => ({ key: `local-${index}`, name: file.name, remove: () => setFiles((items) => items.filter((_, i) => i !== index)) })),
          ...picks.map((file) => ({ key: file.id, name: file.name, remove: () => setPicks((items) => items.filter(({ id }) => id !== file.id)) }))].map((file) => (
          <span key={file.key} className="flex max-w-full items-center gap-2 rounded-lg bg-surface-soft px-3 py-1.5 text-xs">
            <FileText className="size-3.5 shrink-0" /><span className="truncate">{file.name}</span>
            <button type="button" aria-label={`移除 ${file.name}`} disabled={busy || running} onClick={file.remove}><X className="size-3" /></button>
          </span>
        ))}
      </div>}
      </>}
      canSend={plugin === 'knowledge' ? !!draft.trim() && !!knowledgeSpaces.length && !files.length && !picks.length && !contextTasks.length : pandoc
        ? (!thread || !!workspace.latest) && !!pandoc.file
        : batchMode
        ? !!draft.trim() && files.length + picks.length >= 2 && files.length + picks.length <= 8
        : (!thread || !!workspace.latest) && (!!selectedSkill || !!draft.trim() || (!template && (files.length > 0 || picks.length > 0)))}
      sendLabel={pandoc ? '开始转换' : '发送'} />}
  </>}>
    {previewAvailable && (selectedHistory ? <HistoryPreview item={selectedHistory} conversationId={conversationId}
      onDownload={onDownload} onUseFile={onUseFile} onRender={(artifact) => {
        setHistorySelection(undefined)
        workspace.send.mutate({ instruction: '', files: [], picks: [{ id: artifact.fileId, name: artifact.filename }], renderOnly: true })
      }} /> : selectedChange ? <FileChangePreview runId={selectedChange.runId} change={
      turns.find((run) => run.id === selectedChange.runId)?.result.file_changes?.find((change) => change.change_id === selectedChange.change.change_id)
      ?? (selectedChange.change.local_action ? { ...selectedChange.change, local_action: turns.find((run) => run.id === selectedChange.runId)?.result.local_action ?? selectedChange.change.local_action,
        undo: { ...selectedChange.change.undo, status: turns.find((run) => run.id === selectedChange.runId)?.result.local_action?.state === 'rolled_back' ? 'done' : selectedChange.change.undo.status } } : selectedChange.change)}
      onPreview={() => setChangeSelection(undefined)} onVersion={(id) => {
        const artifact = artifacts.find((item) => item.fileId === id) ?? { key: `${selectedChange.runId}:${id}`, fileId: id,
          runId: selectedChange.runId, filename: selectedChange.change.filename, format: selectedChange.change.format ?? '' }
        setVersionSelection({ scope: previewScope, artifact })
        onOpenArtifact(artifact)
      }} /> : <WorkspaceFilePreview artifacts={artifacts} selected={selectedArtifact}
      running={running || busy || awaitingApproval} downloadError={downloadError} onSelect={onOpenArtifact}
      removed={!selectedArtifact && (linkedArtifactRemoved || removedArtifacts.length > 0 && artifacts.length === 0)}
      onDownload={onDownload} onUseFile={onUseFile} line={previewLine} localEnabled={!!localRoot}
      onOpenChange={selectedArtifact ? (() => {
        const run = turns.find((item) => item.result.file_changes?.some((change) => change.after_file_id === selectedArtifact.fileId))
        const change = run?.result.file_changes?.find((item) => item.after_file_id === selectedArtifact.fileId)
        return run && change ? () => onCompare(run.id, change) : undefined
      })() : undefined}
      onRender={!batchId ? (artifact) => workspace.send.mutate({
        instruction: '', files: [], picks: [{ id: artifact.fileId, name: artifact.filename }], renderOnly: true,
      }) : undefined}
      artifactHref={(artifact) => workspaceArtifactHref(artifact, { batch: batchId, line: previewLine })} />)}
  </WorkspaceLayout>
}
