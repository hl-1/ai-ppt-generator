import assert from 'node:assert/strict'
import test from 'node:test'
import { matchingSkills, parseSkillCommand } from '../src/features/agents/skillCommands.ts'

test('only a complete leading slash command invokes a presentation Skill', () => {
  assert.deepEqual(parseSkillCommand('/codex-ppt'), { skill: 'codex-ppt', instruction: '' })
  assert.deepEqual(parseSkillCommand(' /baoyu-slide-deck  原始要求\n保留原文'), { skill: 'baoyu-slide-deck', instruction: '原始要求\n保留原文' })
  for (const input of ['/codex-ppt-extra', '/codex', '文字 /codex-ppt', '/unknown', '/codex-ppt内容']) assert.equal(parseSkillCommand(input), null)
})

test('slash menu filters commands and closes when entering the instruction', () => {
  assert.equal(matchingSkills('/').length, 2)
  assert.deepEqual(matchingSkills('/baoyu').map((skill) => skill.name), ['baoyu-slide-deck'])
  assert.equal(matchingSkills('/codex-ppt 内容').length, 0)
  assert.equal(matchingSkills('普通内容').length, 0)
})
