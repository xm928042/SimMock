import test from 'node:test'
import assert from 'node:assert/strict'
import { SCENES, SHOTS } from './scenes.mjs'

test('four gif scenes with expected durations', () => {
  assert.deepEqual(SCENES.map((s) => s.key), ['hero', 'template', 'try-log', 'databank'])
  for (const scene of SCENES) {
    assert.ok(scene.duration_s >= 10 && scene.duration_s <= 15)
  }
})

test('six screenshots', () => {
  assert.deepEqual(SHOTS.map((s) => s.key), ['projects', 'api-stub', 'template', 'databank', 'logs', 'ai'])
})
