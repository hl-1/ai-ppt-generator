import { Bot, Loader2, Package, Workflow, Wrench } from 'lucide-react'
import { cn } from '@/lib/utils'

const entityTypes = {
  skill: { icon: Package, description: '完成任务所用的能力与规则' },
  agent: { icon: Bot, description: '负责执行任务的角色' },
  tool: { icon: Wrench, description: '执行一次具体操作的工具' },
  stage: { icon: Workflow, description: '任务流程中的一个步骤' },
}

/** Show the entity type and real name together, with explanations on hover. */
export function ActivityIdentity({ kind, name, identifier, description, status, working, failed, warning }: {
  kind: keyof typeof entityTypes
  name: string
  identifier?: string | null
  description?: string
  status?: string
  working?: boolean
  failed?: boolean
  warning?: boolean
}) {
  const { icon: Icon, description: typeDescription } = entityTypes[kind]
  return <>
    <Icon aria-hidden="true" className={`activity-entity-icon activity-entity-icon-${kind}`} />
    <span className="activity-entity-label" title={[typeDescription, name, description].filter(Boolean).join(' · ')}>
      {status && <><span className={cn('activity-entity-status', failed && 'text-negative', warning && 'text-warning')}>
        {working && <Loader2 aria-hidden="true" className="size-3 shrink-0 animate-spin" />}{status}
      </span>{' '}</>}
      <span className="activity-entity-name" title={identifier ?? undefined}>{name}{kind !== 'stage' && ` · ${kind}`}</span>
    </span>
  </>
}
