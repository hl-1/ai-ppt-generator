import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { request } from '@/api/client'
import { AGENT_UI_ENABLED, cancelAgentRun, createAgentRun, runIsActive, useAgentRuns } from './api'
import { AgentRunDetails } from './AgentRunDetails'
import { ForceStopButton } from './ForceStopButton'
import { errorMessage } from '@/lib/errors'
import { SharedDiagramView } from '@/render/SharedDiagramView'
import { themeList } from '@/render/design'
import type { DiagramBlock } from '@/render/types'

const labels: Record<string, string> = {
  'deck-review': '检查整稿', 'material-research': '检索材料',
  'visual-assets': '规划配图', 'travel-planning': '更新旅行资料',
  'outline-planning': '规划大纲', 'slide-writing': '生成正文',
  'flowchart-generation': '生成流程图',
}

export function AgentTaskCenter({ projectId }: { projectId: string }) {
  const runs = useAgentRuns(projectId)
  const cache = useQueryClient()
  const [error, setError] = useState<string | null>(null)
  const [pending, setPending] = useState(false)
  const [instruction, setInstruction] = useState('')
  const [skill, setSkill] = useState('deck-review')
  const previous = useRef<Record<string, boolean>>({})
  useEffect(() => {
    for (const run of runs.data ?? []) {
      if (previous.current[run.id] && !runIsActive(run)) {
        void cache.invalidateQueries({ queryKey: ['projects', projectId] })
      }
      previous.current[run.id] = runIsActive(run)
    }
  }, [runs.data, cache, projectId])
  const start = async () => {
    setPending(true)
    setError(null)
    try {
      await createAgentRun(projectId, { skill, instruction, request_key: crypto.randomUUID() })
      setInstruction('')
      await runs.refetch()
    } catch (cause) { setError(errorMessage(cause)) }
    finally { setPending(false) }
  }
  if (!AGENT_UI_ENABLED) return null
  return <details className="rounded-lg border border-line p-3 text-sm">
    <summary className="cursor-pointer text-ink-soft">项目任务与历史</summary>
    <div className="mt-3 space-y-3">
      <label className="block">任务类型
        <select className="ml-2 rounded border border-line bg-surface p-1" value={skill} onChange={(e) => setSkill(e.target.value)}>
          {Object.entries(labels).map(([value, label]) => <option value={value} key={value}>{label}</option>)}
        </select>
      </label>
      <input aria-label="项目任务要求" className="w-full rounded border border-line bg-surface p-2" maxLength={2000} value={instruction} onChange={(e) => setInstruction(e.target.value)} placeholder="可填写检查重点、检索主题或配图要求" />
      <button type="button" disabled={pending} onClick={() => void start()} className="text-accent disabled:opacity-40">发起任务</button>
      {(error || runs.error) && <p role="alert" className="text-negative">{error ?? errorMessage(runs.error)}</p>}
      {runs.data?.filter((r) => r.skill_name !== 'slide-editing').slice(0, 12).map((run) => <div key={run.id} className="border-t border-line pt-2">
        <p>{labels[run.skill_name] ?? run.skill_name} · {runIsActive(run) ? run.status === 'queued' ? '排队中' : run.status === 'waiting_user' ? '等待确认' : '处理中' : run.status === 'completed' ? '已完成' : run.status === 'cancelled' ? '已取消' : run.error ?? '处理结束'}</p>
        {run.execution_mode === 'multi' && <AgentRunDetails projectId={projectId} run={run} />}
        {runIsActive(run) ? <div className="flex flex-wrap items-center gap-3"><button type="button" className="text-accent" onClick={() => void cancelAgentRun(projectId, run.id).then(() => runs.refetch()).catch((cause) => setError(errorMessage(cause)))}>取消任务</button><ForceStopButton projectId={projectId} /></div>
          : run.status !== 'completed' && <button type="button" className="text-accent" onClick={() => void request(`/projects/${projectId}/agent-runs/${run.id}/retry`, { method: 'POST', body: JSON.stringify({ request_key: crypto.randomUUID() }) }).then(() => runs.refetch()).catch((cause) => setError(errorMessage(cause)))}>重试</button>}
        {run.result?.tools && <details><summary className="cursor-pointer text-accent" onClick={() => { void cache.invalidateQueries({ queryKey: ['projects', projectId] }) }}>查看结果</summary><TaskResult tools={run.result.tools} /></details>}
      </div>)}
    </div>
  </details>
}

function TaskResult({ tools }: { tools: Record<string, unknown> }) {
  const object = (v: unknown): Record<string, unknown> => v && typeof v === 'object' ? v as Record<string, unknown> : {}
  const rows = (v: unknown): Record<string, unknown>[] => Array.isArray(v) ? v.map(object) : []
  const text = (v: unknown) => typeof v === 'string' || typeof v === 'number' ? String(v) : ''
  return <div className="mt-2 max-h-80 space-y-3 overflow-auto text-sm">
    {Object.entries(tools).map(([name, value]) => {
      if (name === 'validate_slide' && tools.review_deck) return null
      const result = object(value)
      if (name === 'generate_flowchart') {
        const diagram = result.diagram as DiagramBlock | undefined
        return <div key={name}>
          {diagram?.geometry && <div className="aspect-[2/1] min-w-72"><SharedDiagramView block={diagram} theme={themeList[0]} /></div>}
          <p>来源：{Array.isArray(result.source_refs) ? result.source_refs.join('、') : ''}</p>
          {Array.isArray(result.warnings) && result.warnings.map((warning, i) => <p key={i}>{text(warning)}</p>)}
        </div>
      }
      if (name === 'validate_flowchart') return <p key={name}>流程图检查通过：{text(result.node_count)} 个节点，{text(result.edge_count)} 条连线。</p>
      if (name === 'generate_deck') return <p key={name}>已生成 {text(result.ready)} / {text(result.total)} 页，可在画布继续编辑。</p>
      if (name === 'generate_outline') return <ol key={name} className="list-inside list-decimal">{rows(result.pages).map((p, i) => <li key={i}>{text(p.title)}</li>)}</ol>
      if (name === 'review_deck' || name === 'validate_slide') return <div key={name}><p>{result.export_allowed ? '已通过导出检查' : '请先处理以下问题'}</p><ul>{rows(result.issues).map((i, n) => <li key={n} className="mt-1">{text(i.message)}</li>)}</ul></div>
      if (name === 'search_project_sources') return <div key={name}>{rows(result.matches).map((s, i) => <div key={i} className="mb-2"><p className="font-medium">{text(s.ref)} {text(s.heading)}</p><p className="whitespace-pre-wrap text-ink-muted">{text(s.text)}</p></div>)}{rows(result.matches).length === 0 && <p>未找到匹配材料。</p>}</div>
      if (name === 'search_web') return <div key={name}>{result.available === false && <p>{text(result.message)}</p>}{rows(result.sources).map((s, i) => <div key={i}><a href={text(s.url)} target="_blank" rel="noreferrer" className="text-accent">{text(s.title)}</a><p className="text-ink-muted">{text(s.text).slice(0, 1200)}</p></div>)}</div>
      if (name === 'plan_visual_assets') return <ul key={name}>{rows(result.pages).filter((p) => p.image_plan).map((p, i) => <li key={i}>{text(p.title)}：{text(object(p.image_plan).subject)}</li>)}</ul>
      if (name === 'search_images') return <div key={name} className="grid grid-cols-2 gap-2">{rows(result.candidates).map((c, i) => <a key={i} href={text(c.credit_url) || text(c.url)} target="_blank" rel="noreferrer"><img loading="lazy" src={text(c.thumbnail_url)} alt={text(c.description)} className="h-24 w-full rounded object-cover" /><span>{text(c.credit)}</span></a>)}</div>
      if (name === 'research_travel') return <p key={name}>旅行资料已更新，可在旅行规划中查看并确认待核实项目。</p>
      if (name === 'validate_outline') return <p key={name}>{result.valid ? '大纲页数检查通过' : '请检查大纲页数与状态'}</p>
      return null
    })}
  </div>
}
