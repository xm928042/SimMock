/**
 * Assistant stream lifecycle regression guard.
 *
 * A stopped request may finish after a replacement request has started. The old
 * request must only mutate its own message and must never clear the new request's
 * controller/sending state.
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('..', import.meta.url))
const store = readFileSync(`${root}src/stores/assistant.ts`, 'utf8')
const sendStart = store.indexOf('async function send(text: string)')
const sendEnd = store.indexOf('/**\n   * 挂确认卡', sendStart)
assert.ok(sendStart >= 0 && sendEnd > sendStart, 'send() source range exists')
const send = store.slice(sendStart, sendEnd)

assert.match(send, /const requestController = new AbortController\(\)/,
  'each send owns a local AbortController')
assert.match(send, /controller = requestController/,
  'the active controller points at the current request')
assert.match(send, /signal: requestController\.signal/,
  'streamAssistant receives the local request signal')
assert.match(send, /if \(requestController\.signal\.aborted\) return/,
  'late delta/done/error callbacks are ignored after abort')
assert.match(send, /if \(controller === requestController\) \{\s*controller = null\s*sending\.value = false\s*\}/,
  'only the active request may clear global sending state')
assert.match(send, /return !requestController\.signal\.aborted && reply\.error === null/,
  'an aborted request reports failure so the input draft can be restored')
assert.doesNotMatch(send, /controller\?\.signal\.aborted/,
  'catch/finally never inspect a potentially replaced global controller')

console.log('Assistant stream lifecycle regression guard: 7 assertions passed')
