import type { ProjectDetail } from '@/features/projects/types'

export interface PresentationSkill {
  id: string
  name: string
  description: string
}

export interface SkillSession {
  id: string
  skill: string
  revision: number
  phase: 'material' | 'style' | 'pages' | 'ready' | 'receiving' | 'started'
  delivery?: { id: string; status: string; submitted_at: string | null; deadline: string | null; error?: string; available_at?: string }
  style_name?: string
  page_label?: string
  messages: { id: string; role: 'user' | 'assistant'; content: string }[]
}

export function skillSession(project: ProjectDetail): SkillSession | null {
  return project.skill_session?.id ? project.skill_session as unknown as SkillSession : null
}

export function parseSkillCommand(
  value: string,
  skills: readonly PresentationSkill[],
): { skill: string; instruction: string } | null {
  const match = value.trimStart().match(/^\/([a-z][a-z0-9]*(?:-[a-z0-9]+)*)(?:\s+([\s\S]*))?$/)
  if (!match || !skills.some(({ id }) => id === match[1])) return null
  return { skill: match[1], instruction: (match[2] ?? '').trim() }
}

export function matchingSkills<T extends PresentationSkill>(
  value: string,
  skills: readonly T[],
  cursor = value.length,
) {
  const match = value.slice(0, cursor).trimStart().match(/^\/([^\s]*)$/)
  return match ? skills.filter(({ id }) => id.startsWith(match[1])) : []
}
