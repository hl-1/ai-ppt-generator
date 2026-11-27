import { FileText, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router'
import { request } from '@/api/client'
import { AssistantMessage, ConversationHeader, WorkspaceLayout } from '@/components/WorkspaceLayout'
import { ConversationComposer } from '@/components/ConversationComposer'
import { useGenerationMethods } from '@/features/image-decks/api'
import { parseSkillCommand } from '@/features/agents/skillCommands'
import { clearConversationSeed, useConversationSeed } from '@/features/agents/newConversationSeed'
import type { ProjectDetail } from '@/features/projects/types'
import { errorMessage } from '@/lib/errors'

export default function CreatePage() {
  const navigate = useNavigate()
  const cache = useQueryClient()
  const catalog = useGenerationMethods()
  const skills = catalog.data ?? []
  const seed = useConversationSeed()
  const [draft, setDraft] = useState(seed?.instruction ?? '')
  const [files, setFiles] = useState<File[]>(() => seed?.files ?? [])
  const [selectedSkill, setSelectedSkill] = useState(seed?.skill)
  const [chooseSkill, setChooseSkill] = useState(false)
  const pending = useRef<{ key: string; command: string; submittedAt: string } | null>(null)
  const created = useRef<ProjectDetail | null>(null)
  const uploaded = useRef(new Set<File>())
  const seedId = seed?.id
  useEffect(() => { clearConversationSeed(seedId) }, [seedId])

  const start = useMutation({
    mutationFn: async (selection: { skill: string; instruction: string }) => {
      const command = JSON.stringify(selection)
      if (pending.current?.command !== command) {
        pending.current = { key: crypto.randomUUID(), command, submittedAt: new Date().toISOString() }
        created.current = null
        uploaded.current.clear()
      }
      let project = created.current
      if (!project) {
        project = await request<ProjectDetail>('/skill-sessions', {
          method: 'POST', body: JSON.stringify({ ...selection, request_key: pending.current.key, submitted_at: selection.instruction || files.length ? pending.current.submittedAt : undefined }),
        })
        created.current = project
      }
      const waiting = files.filter((file) => !uploaded.current.has(file))
      const upload = async () => {
        for (let file = waiting.shift(); file; file = waiting.shift()) {
          const form = new FormData()
          form.append('file', file)
          await request(`/projects/${project.id}/sources/upload`, { method: 'POST', body: form })
          uploaded.current.add(file)
        }
      }
      const results = await Promise.allSettled(Array.from({ length: Math.min(3, waiting.length) }, upload))
      const failed = results.find((result) => result.status === 'rejected')
      if (failed?.status === 'rejected') throw failed.reason
      if (project.skill_session.phase === 'receiving') {
        return request<ProjectDetail>(`/projects/${project.id}/skill-session/submit`, { method: 'POST' })
      }
      if (files.length && project.skill_session.phase === 'material') {
        project = await request<ProjectDetail>(`/projects/${project.id}/skill-session/reply`, {
          method: 'POST', body: JSON.stringify({ request_key: `${pending.current.key}:files`, revision: project.skill_session.revision, value: '__uploaded__' }),
        })
      }
      return project
    },
    onSuccess: (project) => {
      cache.setQueryData(['projects', project.id], project)
      void cache.invalidateQueries({ queryKey: ['projects'] })
      navigate(`/projects/${project.id}`)
    },
  })
  const busy = start.isPending
  const send = () => {
    if (busy) return
    const typedCommand = parseSkillCommand(draft, skills)
    if (typedCommand) {
      start.mutate(typedCommand)
    } else if (selectedSkill && skills.some(({ id }) => id === selectedSkill)) {
      start.mutate({ skill: selectedSkill, instruction: draft.trim() })
    } else {
      setChooseSkill(true)
    }
  }
  return <WorkspaceLayout previewAvailable={false} chat={<>
    <ConversationHeader title="新建对话" showStatus={false} busy={busy} detail={busy ? '正在启动 Skill…' : undefined} error={start.isError} />
    <div className="conversation-scroll create-conversation-scroll">
      <div className="mx-auto w-full max-w-3xl">
        {!chooseSkill && !start.isError && <div className="create-conversation-welcome">
          <h2>想做一份什么样的演示？</h2>
          <p>输入 / 选择技能</p>
        </div>}
        {chooseSkill && <div className="space-y-5 py-6">
          {draft.trim() && <div className="flex justify-end"><p className="max-w-[94%] whitespace-pre-wrap rounded-xl bg-surface-soft px-3.5 py-2.5 text-[15px] leading-6">{draft}</p></div>}
          <AssistantMessage><p>在草稿开头输入 /，选择技能后再发送。</p></AssistantMessage>
        </div>}
        {start.isError && <div className="py-5"><p role="alert" className="text-sm text-negative">{errorMessage(start.error)}</p>
          {created.current && <button type="button" className="mt-3 text-sm text-accent" onClick={() => navigate(`/projects/${created.current!.id}`)}>进入已保存的对话，继续补充材料</button>}
        </div>}
        {files.length > 0 && <div className="flex flex-wrap gap-2 py-4">{files.map((file, index) => <span key={index} className="flex items-center gap-2 rounded-lg bg-surface-soft px-3 py-2 text-xs"><FileText className="size-3.5" />{file.name}
          <button type="button" aria-label={`移除 ${file.name}`} disabled={busy} onClick={() => setFiles((items) => items.filter((item) => item !== file))}><X className="size-3" /></button></span>)}</div>}
      </div>
    </div>
    {catalog.isError && !catalog.data && <div className="mx-auto flex w-full max-w-3xl items-center gap-2 px-4 pb-2 text-sm">
      <p role="alert" className="text-negative">Skill 列表加载失败。</p>
      <button type="button" className="text-accent" onClick={() => void catalog.refetch()}>重试</button>
    </div>}
    <ConversationComposer value={draft} onChange={setDraft} onSend={send} busy={busy}
      selectedSkill={selectedSkill} onSkillChange={(id) => { setSelectedSkill(id); if (id) setChooseSkill(false) }}
      onFiles={(incoming) => setFiles((current) => [...current, ...incoming])}
      canSend={skills.length > 0 && (!!selectedSkill || !!draft.trim() || files.length > 0)} sendLabel="启动 Skill" />
  </>}><></></WorkspaceLayout>
}
