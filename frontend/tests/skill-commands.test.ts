import assert from 'node:assert/strict'
import test from 'node:test'
import { matchingSkills, parseSkillCommand } from '../src/features/agents/skillCommands.ts'

const skills = [
  { id: 'baoyu-slide-deck', name: 'Baoyu 幻灯片', description: '风格选项' },
  { id: 'codex-ppt', name: 'Codex 图片 PPT', description: '先生成样张' },
]

test('only a complete leading slash command invokes a registered presentation Skill', () => {
  assert.deepEqual(parseSkillCommand('/codex-ppt', skills), { skill: 'codex-ppt', instruction: '' })
  assert.deepEqual(parseSkillCommand(' /baoyu-slide-deck  原始要求\n保留原文', skills), { skill: 'baoyu-slide-deck', instruction: '原始要求\n保留原文' })
  for (const input of ['/codex-ppt-extra', '/codex', '文字 /codex-ppt', '/unknown', '/codex-ppt内容']) {
    assert.equal(parseSkillCommand(input, skills), null)
  }
})

test('the slash menu and command parser both accept new entries from the server', () => {
  const extra = { id: 'training-image-deck', name: '培训演示', description: '培训风格' }
  const catalog = [...skills, extra]
  assert.deepEqual(matchingSkills('/', catalog), catalog)
  assert.deepEqual(matchingSkills('/training', catalog), [extra])
  assert.deepEqual(parseSkillCommand('/training-image-deck 课程材料', catalog), { skill: extra.id, instruction: '课程材料' })
  assert.equal(parseSkillCommand('/training-image-deck', skills), null)
  assert.equal(matchingSkills('/codex-ppt 内容', catalog).length, 0)
  assert.equal(matchingSkills('普通内容', catalog).length, 0)
})

test('a slash before a draft opens the Skill list at the cursor', () => {
  const draft = 'https://example.com/docs 生成 PPT'
  assert.deepEqual(matchingSkills(`/${draft}`, skills, 1), skills)
  assert.deepEqual(matchingSkills(`/ ${draft}`, skills, 1), skills)
  assert.deepEqual(matchingSkills(`/cod ${draft}`, skills, 4), [skills[1]])
  assert.deepEqual(matchingSkills(draft, skills, draft.indexOf('/') + 1), [])
})
