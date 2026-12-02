/**
 * 个人 AI 配置不再暴露价格字段（2026-11-11）。
 *
 * 价格仍被 AI 用量成本统计使用（后端 ai_usage._cost、DB 列、API DTO），
 * 但个人配置表单不再让用户填写。存量配置的价格必须原样保留 ——
 * 因此提交载荷也不能再带这两个字段，否则「编辑一次 = 清空价格」。
 *
 * P1-7 allowlist：src/api/aiProviders.ts 与 src/api/bank.ts 的价格字段是
 * API DTO，必须保留。本守卫刻意不做「整个 src 对字段名 grep 无输出」的
 * 断言 —— 那会误删 DTO，并把 API 类型与表单混为一谈。
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')

const COMPONENT = 'src/components/assistant/PersonalAiSettingsContent.vue'
const LOCALES = ['src/locales/zh-CN/aiAssistant.ts', 'src/locales/en/aiAssistant.ts']
const DTO_ALLOWLIST = ['src/api/aiProviders.ts', 'src/api/bank.ts']

const FIELD_KEYS = [
  'input_price_per_1m',
  'output_price_per_1m',
  'personalFieldInputPrice',
  'personalFieldOutputPrice',
  'personalPricePlaceholder',
]
const LOCALE_KEYS = [
  'personalFieldInputPrice',
  'personalFieldOutputPrice',
  'personalPricePlaceholder',
]

/** 收集所有违规再一次性报出：断言若逐条 throw，只能看到第一条。 */
const violations: string[] = []

// 1) 组件模板 + form 类型/初值/回填 + 提交载荷：整份文件不得出现价格字段。
const component = read(COMPONENT)
for (const key of FIELD_KEYS) {
  if (component.includes(key)) violations.push(`${COMPONENT} 仍残留：${key}`)
}

// 2) 提交载荷单独钉住：即使模板删了，onSave 还在发价格也会清空存量值。
const saveStart = component.indexOf('async function onSave')
const saveEnd = component.indexOf('async function onToggleEnabled')
if (saveStart < 0 || saveEnd < saveStart) {
  violations.push(`${COMPONENT} 找不到 onSave / onToggleEnabled 边界，守卫无法定位提交载荷`)
} else {
  const submit = component.slice(saveStart, saveEnd)
  for (const key of ['input_price_per_1m', 'output_price_per_1m']) {
    if (submit.includes(key)) violations.push(`${COMPONENT} 的提交载荷仍发送：${key}`)
  }
}

// 3) zh/en 两份 locale 的三个 key 同时删除；其它键的增删不归本守卫。
for (const file of LOCALES) {
  const text = read(file)
  for (const key of LOCALE_KEYS) {
    if (text.includes(key)) violations.push(`${file} 仍残留 locale key：${key}`)
  }
}

// 4) P1-7 allowlist：DTO 价格字段必须保留（避免把「表单下线」扩大成「API 下线」）。
for (const file of DTO_ALLOWLIST) {
  const text = read(file)
  for (const key of ['input_price_per_1m', 'output_price_per_1m']) {
    if (!text.includes(key)) {
      violations.push(`${file} 的 DTO 价格字段被误删（P1-7 allowlist 必须保留）：${key}`)
    }
  }
}

assert.deepEqual(
  violations,
  [],
  `个人 AI 配置价格字段下线守卫失败：\n  - ${violations.join('\n  - ')}`,
)

console.log(
  `✓ 价格字段已从 ${COMPONENT}、zh/en locale 与提交载荷下线；` +
  'aiProviders.ts / bank.ts 的 DTO 价格字段仍保留',
)
