import type { AgentRun } from './api'

export const skillLabels: Record<string, string> = {
  'outline-planning': '大纲规划', 'slide-writing': '幻灯片生成',
  'slide-editing': '幻灯片修改', 'slide-content': '页面内容撰写',
  'slide-design': '页面视觉设计', 'flowchart-generation': '流程图生成',
  'deck-review': '整稿审核', 'material-research': '资料研究',
  'visual-assets': '视觉素材规划', 'travel-planning': '旅行规划',
  'baoyu-slide-deck': 'Baoyu 幻灯片生成', 'codex-ppt': 'Codex PPT 生成',
  'document-workflow': '文档处理', 'local-file-workflow': '本地文件管理',
}

export const roleLabels: Record<string, string> = {
  pandoc: 'Pandoc',
  coordinator: '统筹智能体', researcher: '资料智能体', content: '内容智能体',
  design: '设计智能体', reviewer: '审核智能体',
  'local-file-agent': '本地文件 Agent',
  'text-assistant': '文字助手', 'document-editor': '文档 Agent',
  'pdf-editor': 'PDF Agent', 'spreadsheet-editor': '表格 Agent', 'presentation-editor': '演示文稿 Agent',
}

export const stageLabels: Record<string, string> = {
  react_coordinate: '规划与委派任务', content_plan_review: '审核整稿计划', dependency_review: '核对跨页关系', flowchart: '构建流程图', visual_assets: '检索视觉素材',
  outline_proposal: '建议页数与结构', outline_draft: '生成详细大纲',
  content_research: '补充资料', content_baseline: '整理内容与整稿审核',
  content_batch: '编排文案与构图', content_batch_review: '审核分组内容', approved_content: '读取已审核内容',
  saved_review: '复核已有图片', auto_text_repair: '自动修复图片文字', plan: '确认计划', sample_bundle: '规划代表样张',
  sample_review: '检查代表样张', evidence: '核对资料', content: '撰写内容',
  content_review: '校验内容来源', design: '编排页面', assets: '准备配图',
  visual_system: '统一视觉方案', visual_plan: '设计页面', image: '生成图片',
  review_image: '检查图片', review: '汇总审核结果',
}

export const statusLabels: Record<string, string> = {
  pending: '等待中', queued: '排队中', running: '执行中', completed: '已完成',
  failed: '执行失败', blocked: '未执行', cancelled: '已取消', budget_exhausted: '任务预算达到上限',
  superseded: '已失效', waiting_user: '等待确认', waiting_dependencies: '等待前序任务',
  partial: '部分完成',
  unavailable: '资料已不可用', draft: '待完善', outline_ready: '大纲已就绪', ready: '已就绪',
}

export function statusLabel(status: string, failure?: AgentRun['failure']) {
  if (['failed', 'budget_exhausted'].includes(status)) {
    const labels: Record<string, string> = {
      time_limit: '执行超时', timeout: '执行超时', model_timeout: '执行超时',
      tokens: 'Token 预算不足', images: '生图次数达到上限',
      model_calls: '模型调用次数达到上限', tool_calls: '工具调用次数达到上限',
      attempts: '修复次数达到上限', credits_exhausted: '服务商额度不足',
      review_rejected: '复核未通过', page_review_failed: '页面审核未通过', review_execution_failed: '复核执行中断',
    }
    if (failure?.code && labels[failure.code]) return labels[failure.code]
  }
  return statusLabels[status] ?? status
}

export const toolLabels: Record<string, string> = {
  search_knowledge: '查找相关资料', read_knowledge: '读取资料',
  list_capabilities: '查看可用能力', load_skill: '加载任务技能', delegate_task: '委派专业任务', get_task_results: '查看任务结果', request_review: '安排独立审核', submit_result: '提交角色成果', read_task_artifact: '读取任务材料', build_content_baseline: '建立共享依据', review_content_plan: '审核整稿计划', review_page_dependencies: '核对跨页关系', draft_page_content: '准备页面文案', plan_visual_slide: '准备页面设计', review_visual_slide: '检查页面图片',
  generate_outline: '生成大纲', validate_outline: '检查大纲',
  inspect_slide_text: '识别页面文字', edit_slide_regions: '修改选中内容',
  erase_slide_regions: '清除选中内容', replace_slide_text: '替换页面文字',
  review_saved_slide: '复核图片与来源', search_project_sources: '检索项目资料',
  search_web: '搜索网页', read_source: '读取参考资料', generate_image: '生成图片',
  generate_slide_image: '生成页面图片', review_image: '检查页面图片',
  repair_slide_citations: '清理内部编号', validate_slide: '检查页面', review_deck: '检查整稿',
  backup_local_file: '创建独立恢复备份',
  list_local_files: '列出本地目录', read_local_file: '读取本地文件', save_local_file: '保存本地文件',
  create_local_directory: '创建本地目录', delete_local_file: '移入恢复区', rollback_local_file: '回滚本地操作',
  read_document: '读取文件', create_document: '创建文件', edit_document: '编辑文件',
  convert_document: '转换格式', process_pdf: '处理 PDF',
  render_document: '生成页面预览', check_document: '检查文件',
}

/** Scheduling a node does not mean its Agent or Skill has run. */
export function executionStarted(run: AgentRun) {
  if (typeof run.execution_started === 'boolean') return run.execution_started
  return ['running', 'completed', 'waiting_user'].includes(run.status) ||
    !!run.loaded_skills?.length || run.result != null ||
    ['model_calls', 'tool_calls', 'images'].some((kind) => (run.usage?.[kind] ?? 0) > 0)
}

export function executedRoleProgress(runs: AgentRun[]) {
  const progress: Record<string, { total: number; completed: number; failed: number }> = {}
  for (const run of runs.filter(executionStarted)) {
    const role = run.agent_role ?? 'task'
    const row = progress[role] ??= { total: 0, completed: 0, failed: 0 }
    row.total += 1
    row.completed += Number(run.status === 'completed')
    row.failed += Number(['failed', 'budget_exhausted'].includes(run.status))
  }
  return progress
}

export function runElapsedSeconds(run: AgentRun, now = Date.now()) {
  const end = run.status === 'waiting_user' ? run.paused_at ?? run.updated_at
    : ['pending', 'queued', 'running', 'waiting_dependencies'].includes(run.status) ? now
    : run.finished_at ?? run.updated_at
  return Math.max(0, Math.floor(((typeof end === 'number' ? end : Date.parse(end)) - Date.parse(run.created_at)) / 1000 - (run.paused_seconds ?? 0)))
}

export function formatActivityDuration(seconds: number) {
  if (!Number.isFinite(seconds)) return ''
  return seconds < 60 ? `${seconds} 秒` : `${Math.floor(seconds / 60)} 分${seconds % 60 ? ` ${seconds % 60} 秒` : ''}`
}

export function runDuration(run: AgentRun) {
  return formatActivityDuration(runElapsedSeconds(run))
}

export interface ActivityEvent {
  seq: number
  type: string
  message?: string
  code?: string
  tool?: string
  call_id?: string
  child_run_id?: string
  ok?: boolean
  acceptable?: boolean
  skill?: string
  version?: string
  attempt?: number
  status?: string
  failure?: AgentRun['failure']
}

export interface ActivityEntry {
  id: string
  kind: 'thought' | 'tool' | 'model' | 'skill'
  label: string
  name?: string
  message?: string
  code?: string
  status: 'running' | 'completed' | 'failed' | 'cancelled' | 'interrupted'
}

export function toolActivityStatus(entry: ActivityEntry) {
  if (entry.status === 'running') return '执行中'
  if (entry.status === 'cancelled') return '已取消'
  if (entry.status === 'interrupted') return '结果未确认'
  if (entry.code === 'retrieval_budget') return '读取额度已用完'
  if (entry.status === 'failed') return '执行失败'
  if (entry.code === 'no_matches') return '未找到相关内容'
  if (entry.code === 'partial_read') return '已读取部分'
  return '已完成'
}

/** A queued or cancelled-before-start run must not imply that its Skill executed. */
export function skillExecutionStatus(events: ActivityEvent[], runStatus: string, runId?: string, failure?: AgentRun['failure']): string {
  const own = (event: ActivityEvent) => !event.child_run_id || event.child_run_id === runId
  const started = events.some((event) => ['started', 'running', 'skill_loaded', 'model_started', 'tool_started'].includes(event.type) && own(event))
  const terminal = [...events].reverse().find((event) => ['completed', 'partial', 'cancelled', 'failed', 'budget_exhausted', 'superseded'].includes(event.type) && own(event))
  if (!started) return terminal?.type === 'cancelled' ? '未执行' : ['queued', 'pending', 'waiting_dependencies'].includes(runStatus) ? '等待执行' : '状态未确认'
  if (!terminal && ['queued', 'pending'].includes(runStatus)) return '执行中'
  return statusLabel(terminal?.type ?? runStatus, terminal?.failure ?? failure)
}

/** Pair call completions without displaying duplicate started/completed rows. */
export function activityEntries(events: ActivityEvent[], active: boolean, runStatus?: string): ActivityEntry[] {
  const entries: ActivityEntry[] = []
  for (const event of events) {
    if (event.child_run_id && event.type.startsWith('child_')) continue
    if (event.type === 'tool_started' || event.type === 'tool_completed') {
      const name = event.tool ?? '工具调用'
      const key = event.call_id ?? name
      const existing = event.type === 'tool_completed'
        ? [...entries].reverse().find((entry) => entry.kind === 'tool' && entry.id === key && entry.status === 'running')
        : undefined
      if (existing) {
        existing.status = event.ok === false || event.acceptable === false ? 'failed' : 'completed'
        existing.message = event.message
        existing.code = event.code
      } else {
        entries.push({ id: key, kind: 'tool', name, label: toolLabels[name] ?? name,
          status: event.type === 'tool_started' ? 'running' : event.ok === false || event.acceptable === false ? 'failed' : 'completed',
          message: event.message, code: event.code })
      }
    } else if (event.type === 'model_started') {
      entries.push({ id: event.call_id ?? `model-${event.seq}`, kind: 'model', label: event.message || '正在请求模型', status: 'running' })
    } else if (event.type === 'model_completed') {
      const pending = entries.filter((entry) => entry.kind === 'model' && entry.status === 'running' && (!event.call_id || entry.id === event.call_id))
      // Without call ids, associate only an unambiguous request.
      if (pending.length === 1) {
        pending[0].status = event.ok === false ? 'failed' : 'completed'
        pending[0].message = event.message
        pending[0].code = event.code
      }
    } else if (event.type === 'skill_loaded') {
      entries.push({ id: `skill-${event.seq}`, kind: 'skill', name: event.skill,
        label: event.message || `已加载 ${event.skill ?? '任务技能'}${event.version ? ` · v${event.version}` : ''}`, status: 'completed' })
    } else if (event.type === 'repair_started' || event.type === 'repair_completed') {
      const resultLabels: Record<string, string> = {
        accepted: '修正通过复检', rejected: '修正未通过复检，保留原版本',
        unchanged: '未修改文件，保留原版本', interrupted: '修正中断，保留原版本',
      }
      const label = event.type === 'repair_started' ? '开始修正并复检文件'
        : resultLabels[event.status ?? ''] ?? '修正结束'
      entries.push({ id: `repair-${event.seq}`, kind: 'thought', label: event.attempt ? `第 ${event.attempt} 次修正 · ${label}` : label, status: 'completed' })
    } else if (['decision', 'cache_hit', 'retry_requested', 'model_retry', 'context_compacted', 'recovery_started', 'recovery_completed', 'collection_limited'].includes(event.type)) {
      const label = event.message || '检查下一步操作'
      // Repeated progress messages do not add another indistinguishable line.
      if (entries.at(-1)?.kind === 'thought' && entries.at(-1)?.label === label) continue
      entries.push({ id: `event-${event.seq}`, kind: 'thought', label, status: 'completed' })
    }
  }
  const cancelled = runStatus === 'cancelled' || events.some((event) => event.type === 'cancelled' && !event.child_run_id)
  return entries.map((entry) => entry.status === 'running' && (!active || cancelled) ? { ...entry, status: cancelled ? 'cancelled' : 'interrupted' } : entry)
}

/** Leave an incomplete SSE frame buffered, including CRLF split across network chunks. */
export function parseActivityFrames(input: string): { events: ActivityEvent[]; rest: string } {
  let rest = input.replace(/\r\n/g, '\n')
  const events: ActivityEvent[] = []
  let boundary: number
  while ((boundary = rest.indexOf('\n\n')) >= 0) {
    const block = rest.slice(0, boundary)
    rest = rest.slice(boundary + 2)
    const data = block.split('\n').filter((line) => line.startsWith('data:')).map((line) => line.slice(5).trimStart()).join('\n')
    if (!data) continue
    const value = JSON.parse(data) as ActivityEvent
    if (value && Number.isInteger(value.seq) && typeof value.type === 'string') events.push(value)
  }
  return { events, rest }
}
