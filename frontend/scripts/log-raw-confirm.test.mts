/**
 * 日志录制原文确认守卫。
 *
 * 钉住 P2 的四件事：
 *   1. 只有后端明确给出 `errors.log.rawConfirmRequired` 才进确认流程，
 *      普通 409 / 其它错误不能被误当成“可确认”；
 *   2. 抽屉先按默认（不确认）调接口，确认后必须带 confirmRaw=true 重发；
 *   3. 用户取消不得写模板、不得弹“已录成”，也不得报成失败；
 *   4. 中英文目录都有确认标题；API 客户端真的把 confirm_raw 发出去。
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { bodyOf, countOf, stripComments } from './guard-source.mts'
import { isRawConfirmRequired } from '../src/utils/logRecording.ts'
import { i18n } from '../src/locales/index.ts'
import { hasKeyInCurrentLocale } from '../src/utils/errorText.ts'

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')
const drawer = read('src/components/workbench/LogDetailDrawer.vue')
const api = stripComments(read('src/api/logs.ts'))

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

function errWithKey(key: string | undefined) {
  return { response: { data: key === undefined ? { error: 'conflict' } : { error: 'conflict', message_key: key } } }
}

yes(isRawConfirmRequired(errWithKey('errors.log.rawConfirmRequired')), '精确命中确认键才返回 true')
yes(!isRawConfirmRequired(errWithKey(undefined)), '普通 409（无 message_key）不触发确认')
yes(!isRawConfirmRequired(errWithKey('errors.log.maskedBody')), '其它日志错误键不触发确认')
yes(!isRawConfirmRequired(null) && !isRawConfirmRequired('boom'), '非 axios 错误形态安全返回 false')

yes(/confirm_raw:\s*confirmRaw/.test(api), 'API 客户端发送 confirm_raw=confirmRaw')
const apiFn = bodyOf(api, 'export function logToExample')
yes(apiFn.length > 0, '能定位 logToExample 函数体')
yes(/silent:\s*true/.test(apiFn), 'logToExample 自身静默，错误由抽屉统一展示（409 不先弹红）')
yes(/logToExample\([\s\S]*?confirmRaw\s*=\s*false/.test(api), 'API 默认不确认（向后兼容）')

const record = bodyOf(drawer, 'async function onRecord()')
yes(record.length > 0, '抽屉存在 onRecord 实现')
yes(countOf(record, 'await logToExample(props.projectId, d.id)') === 1, '先按默认不确认调用一次')
yes(record.includes('isRawConfirmRequired(e)'), '捕获错误后按精确键判定是否需确认')
const confirmIdx = record.indexOf('await confirmAction(')
yes(confirmIdx > 0, '需要确认时调用统一 confirmAction')
yes(record.includes("t('logs.recordRawConfirmTitle')"), '确认弹窗使用目录标题')
const secondIdx = record.indexOf('logToExample(props.projectId, d.id, true)')
yes(secondIdx > confirmIdx, '确认后才带 true 重发')
const confirmCall = record.slice(confirmIdx, secondIdx)
yes(confirmCall.includes('specificErrorText(e)'), '确认弹窗正文使用后端本地化说明（含未脱敏/公开可读）')
yes(!confirmCall.includes('recordFailed'), '确认弹窗正文不是泛化失败文案')
const successIdx = record.indexOf('ElMessage.success')
yes(successIdx > secondIdx, '成功提示只出现在重发之后')
const cancelWindow = record.slice(confirmIdx, successIdx)
yes(/if \(!ok\) return/.test(cancelWindow), '取消分支在成功提示前直接返回（不写、不提示成功）')
yes(countOf(record, 'confirmAction') === 1, 'confirmAction 全函数只调用一次')
yes(
  /if\s*\(\s*!isRawConfirmRequired\(e\)\s*\)\s*throw e/.test(
    record.slice(0, confirmIdx),
  ),
  '确认前先对非确认键 rethrow（泛化错误不进确认）',
)

for (const locale of ['zh-CN', 'en'] as const) {
  i18n.global.locale.value = locale
  yes(hasKeyInCurrentLocale('logs.recordRawConfirmTitle'), `${locale} 有确认标题`)
  yes(hasKeyInCurrentLocale('errors.log.rawConfirmRequired'), `${locale} 有后端确认文案键`)
}

console.log(`\n${pass} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails) process.exitCode = 1
