import type { ProjectDetail } from '@/features/projects/types'

export const PRESENTATION_SKILLS = [
  { name: 'baoyu-slide-deck', label: 'Baoyu Slide Deck', description: '选择视觉风格，逐页生成 PPT', source: '内置' },
  { name: 'codex-ppt', label: 'Codex PPT', description: '确认代表样张，统一生成整套 PPT', source: '内置' },
] as const

export type PresentationSkill = typeof PRESENTATION_SKILLS[number]['name']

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

export function parseSkillCommand(value: string): { skill: PresentationSkill; instruction: string } | null {
  const match = value.trimStart().match(/^\/(baoyu-slide-deck|codex-ppt)(?:\s+([\s\S]*))?$/)
  return match ? { skill: match[1] as PresentationSkill, instruction: (match[2] ?? '').trim() } : null
}

export function matchingSkills(value: string) {
  const match = value.trimStart().match(/^\/([^\s]*)$/)
  return match ? PRESENTATION_SKILLS.filter((skill) => skill.name.startsWith(match[1])) : []
}
