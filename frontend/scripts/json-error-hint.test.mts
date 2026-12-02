/**
 * 异常提示的形状守卫（2026-11-08）。
 *
 * 起因：用户截图里的「试一试 → Headers」把 `JSON.parse` 的引擎原文直接印在
 * 输入框下方——`Headers 不是合法 JSON: Expected property name or '}' in JSON at
 * position 2 (line 1 column 3)`。三宗罪：
 *   ① 英文实现文案，不是系统语言；
 *   ② 没有定位（第几行第几列要用户自己数）；
 *   ③ 一条 12px 裸红字，和改版后的紧凑 alert 皮肤不是一套东西。
 *
 * 本文件同时钉三件事：
 *   A. 翻译层（utils/jsonErrorText.ts）把常见引擎文案翻成中文并取出行列，
 *      未识别形态**不回显英文**；
 *   B. 三个仍在前端 JSON.parse 的入口（Headers 页签 / 请求上下文输入框 /
 *      新建操作的格式化）不再拼 `e.message`；
 *   C. 字段级错误条走 InlineErrorHint（复用全局 el-alert 皮肤），不各写一份红字。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/json-error-hint.test.mts
 * 预期末行「N 条断言全部通过」，退出码 0。
 */
import { readFileSync } from 'node:fs'

import { i18n } from '../src/locales/index.ts'
import {
  jsonErrorInlineText, normalizeJsonEdgeWhitespace, parseJsonError,
} from '../src/utils/jsonErrorText.ts'
import { parseHeadersText } from '../src/utils/tryRequestCard.ts'

const FE = new URL('..', import.meta.url)
const read = (p: string) => readFileSync(new URL(p, FE), 'utf8')

const TRY_CARD = read('src/components/workbench/TryRequestCard.vue')
const TRY_UTIL = read('src/utils/tryRequestCard.ts')
const BANK_WRITE = read('src/utils/bankWriteGuard.ts')
const BANK_OP = read('src/components/workbench/BankOpDialog.vue')
const INLINE_HINT = read('src/components/common/InlineErrorHint.vue')
const ZH_JSON = read('src/locales/zh-CN/jsonError.ts')
const EN_JSON = read('src/locales/en/jsonError.ts')

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}
function eq(actual: unknown, expected: unknown, label: string) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected)
  if (a === e) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}\n    实际 ${a}\n    期望 ${e}`); fails++ }
}
/** 引擎英文的回显形态：这些词出现即视为把实现细节漏给了用户 */
const ENGINE_EN = /Expected|Unexpected|position \d|at line|at character|is not valid JSON|double-quoted/i

/** 真实 JSON.parse 异常（不手写文案：不同 Node/浏览器版本的措辞会变） */
function caught(src: string): unknown {
  try {
    JSON.parse(src)
  } catch (e) {
    return e
  }
  throw new Error('expected JSON.parse to throw: ' + src)
}

/** 从 `open` 处的 `{` 起花括号配平，返回整块（跳过字符串里的括号） */
function braceBlock(src: string, open: number): string {
  let depth = 0
  let quote = ''
  for (let i = open; i < src.length; i++) {
    const ch = src[i]
    if (quote) {
      if (ch === '\\') { i++; continue }
      if (ch === quote) quote = ''
      continue
    }
    if (ch === "'" || ch === '"' || ch === '`') { quote = ch; continue }
    if (ch === '{') depth++
    else if (ch === '}') {
      depth--
      if (depth === 0) return src.slice(open, i + 1)
    }
  }
  throw new Error('unbalanced braces')
}

/** 花括号配平地截取一个函数体：跨行判断整段实现，而不是只看某一行。
 *  `bodyAnchor` 是函数体第一条语句：用它反查最近的 `{`，
 *  跳过带对象字面量的返回类型注解（那里会先命中一个 `{`）。 */
function functionBody(src: string, signature: string, bodyAnchor?: string): string {
  const start = src.indexOf(signature)
  if (start < 0) throw new Error(`signature not found: ${signature}`)
  const anchor = bodyAnchor ? src.indexOf(bodyAnchor, start) : start
  const open = bodyAnchor ? src.lastIndexOf('{', anchor) : src.indexOf('{', start)
  if (anchor < 0 || open < 0) throw new Error(`no body: ${signature}`)
  return braceBlock(src, open)
}

/**
 * catch 块是否把原始错误对象用在了翻译层之外。
 *
 * 不枚举 `.message` / `String(e)` 这些写法（永远会有下一句等价写法），
 * 而是要求：catch 绑定的变量**只能**作为 parseJsonError / jsonErrorInlineText
 * 的第一个实参出现。一旦挪作他用（拼字符串、取属性、模板插值），就红。
 */
function rawErrorLeaks(fnBody: string): boolean {
  const m = /catch\s*\(\s*([A-Za-z_$][\w$]*)/.exec(fnBody)
  if (!m) return true // 这三个函数都应有 catch；找不到视为形状异常
  const param = m[1]
  const open = fnBody.indexOf('{', m.index + m[0].length)
  if (open < 0) return true
  const block = braceBlock(fnBody, open)
  const allowed = new RegExp(`(?:parseJsonError|jsonErrorInlineText)\\(\\s*${param}\\s*,`, 'g')
  return new RegExp(`\\b${param}\\b`).test(block.replace(allowed, ''))
}

console.log('\n== A) 翻译层：常见引擎文案 → 中文 + 行列（26 条）==')
{
  {
    const e = caught('{\ncode: 1\n}')
    const p = parseJsonError(e, '{\ncode: 1\n}')
    yes(p.kind === 'propertyNameUnquoted' || p.kind === 'propertyNameOrBrace',
      `★真实 V8 属性名错误被归类（实际 ${p.kind}）`)
    yes(p.location === '第 2 行第 1 列', `★行列是 1 基且从源文本取（实际 ${p.location}）`)
    yes(/属性名|大括号/.test(p.detail) && !ENGINE_EN.test(p.detail),
      '原因说人话且不含引擎英文')
  }
  {
    // 旧版 V8 文案（用户截图里那条）
    const p = parseJsonError(
      new SyntaxError('Expected double-quoted property name in JSON at position 2 (line 2 column 1)'),
      '{\ncode: 1\n}',
    )
    eq(p.kind, 'propertyNameUnquoted', '★旧版 V8「Expected double-quoted property name」→ 属性名未加引号')
    eq(p.location, '第 2 行第 1 列', '旧版 V8 的 (line column) 被采用')
  }
  {
    const p = parseJsonError(
      'Unexpected token c in JSON at position 4',
      '{\n  code: 1\n}',
    )
    eq(p.location, '第 2 行第 3 列', '★只有 position 时按源文本换算行列（0 基 → 1 基）')
  }
  {
    const p = parseJsonError(
      "JSON.parse: expected property name or '}' at line 7 column 4 of the JSON data",
    )
    eq(p.kind, 'propertyNameOrBrace', 'Firefox 的「at line N column M」也被识别')
    eq(p.location, '第 7 行第 4 列', 'Firefox 行列被采用')
  }
  {
    const p = parseJsonError('Unexpected end of JSON input')
    eq(p.kind, 'unexpectedEnd', '内容截断 → unexpectedEnd')
    eq(p.location, '', '没有位置信息时 location 为空（不瞎编）')
  }
  {
    const p = parseJsonError('Unexpected token \'x\', "{"a":x}" is not valid JSON')
    eq(p.kind, 'unexpectedToken', '新版 V8 的 token 文案被识别')
    yes(p.detail.includes('x') && !ENGINE_EN.test(p.detail), 'token 进了中文句子（不丢信息）')
  }
  {
    const p = parseJsonError('Something exploded in a way we have never seen')
    yes(p.detail === '请检查引号、括号与逗号是否配对', '★未识别形态给通用中文，不回显原文')
    yes(!p.detail.includes('Something'), '未识别形态不泄露英文原文')
  }
  {
    const text = jsonErrorInlineText(
      new SyntaxError('Expected double-quoted property name in JSON at position 2 (line 2 column 1)'),
      '{\ncode: 1\n}',
    )
    eq(text, '第 2 行第 1 列，属性名必须用双引号包裹', '单行提示是「行列，原因」且只有一个分隔符')
    yes(!ENGINE_EN.test(text), '单行提示不含引擎英文')
  }
  {
    // 尾随逗号：V8 会说成「属性名」问题，照字面翻会给出错误建议
    const src = '{"a":1,}'
    const p = parseJsonError(caught(src), src)
    eq(p.kind, 'trailingComma', '★对象尾随逗号被纠偏（不是「属性名必须加引号」）')
    eq(p.detail, '最后一项后面多了一个逗号', '尾随逗号的文案正确')
  }
  {
    const src = '{"a": [1,]}'
    const p = parseJsonError(caught(src), src)
    eq(p.kind, 'trailingComma', '★数组尾随逗号同样纠偏')
  }
  {
    // 审计 P1：定位必须相对用户看到的原文，trim 会吞掉前导空行
    const src = '\n\n{\ncode: 1\n}'
    const p = parseJsonError(caught(src), src)
    eq(p.location, '第 4 行第 1 列', '★前导空行不吞：行列按原文算（不是 trim 后的第 2 行）')
  }
  {
    // 新版 V8 会把源片段嵌进消息：不能把用户数据里的 at position 当成引擎定位
    const src = '{"at position 1":x}'
    const p = parseJsonError(caught(src), src)
    eq(p.location, '', '★源文本里的 at position 不会被当成引擎偏移')
    yes(p.detail.includes('x'), '仍有 token 级原因')
  }
  {
    const src = '["at position 1",]'
    const p = parseJsonError(caught(src), src)
    eq(p.kind, 'trailingComma', '★内嵌 at position 的尾随逗号仍被纠偏')
    eq(p.location, '', '尾随逗号没有可信定位时不瞎编')
  }
  {
    const src = '﻿  {"a":1}  '
    const norm = normalizeJsonEdgeWhitespace(src)
    eq(norm.length, src.length, '★边缘空白规范化保持字符数（BOM/NBSP 换成空格）')
    eq(norm, '   {"a":1}  ', 'BOM 被等长替换，不影响行列')
  }
}

console.log('\n== B) Headers 解析：界面拿到的每个字段都不含英文实现（12 条）==')
{
  {
    const r = parseHeadersText('{\ncode: 1\n}')
    yes(!r.ok, '非法 JSON → not ok')
    if (!r.ok) {
      eq(r.title, 'Headers 不是合法 JSON', 'title 是结论（可直接做错误条标题）')
      eq(r.location, '第 2 行第 1 列', 'location 单独给出（不塞进标题里）')
      yes(/属性名|大括号/.test(r.detail), 'detail 单独给出原因')
      yes(!ENGINE_EN.test(r.error) && !ENGINE_EN.test(r.detail),
        '★error/detail 都不含 Expected/Unexpected/position')
      yes(r.error.includes('第 2 行第 1 列'), '单行 error 保留定位（tooltip/禁用原因要用）')
    }
  }
  {
    const r = parseHeadersText('{ code: 1 }')
    yes(!r.ok && !ENGINE_EN.test(r.error), '★单行内联 JSON 也不漏英文')
  }
  {
    const r = parseHeadersText('{"a":')
    yes(!r.ok && !ENGINE_EN.test(r.error), '截断 JSON 不漏英文')
  }
  {
    const r = parseHeadersText('[1,2]')
    yes(!r.ok && r.title === 'Headers 必须是 JSON 对象', '数组 → 结论是「必须是对象」')
    yes(!r.ok && r.location === '' && r.detail.includes('Content-Type'),
      '非对象错误没有行列，detail 给正确示例')
  }
  {
    // 审计 P1：trim 后再 parse 会把第 4 行报成第 2 行
    const r = parseHeadersText('\n\n{\ncode: 1\n}')
    yes(!r.ok, '带前导空行的非法 JSON → not ok')
    if (!r.ok) eq(r.location, '第 4 行第 1 列', '★parseHeadersText 的行列对得上原文（第 4 行）')
  }
}

console.log('\n== C) 源码形状：三个 JSON.parse 入口不再拼 e.message（17 条）==')
{
  const TRY_PARSE = functionBody(TRY_UTIL, 'export function parseHeadersText(')
  yes(TRY_UTIL.includes('parseJsonError') && TRY_UTIL.includes('jsonErrorInlineText'),
    'tryRequestCard.ts 走统一翻译层')
  yes(/JSON\.parse\(\s*src\s*\)/.test(TRY_PARSE), 'parseHeadersText 用保持偏移的 src 解析')
  yes(/parseJsonError\(e,\s*src\)/.test(TRY_PARSE), 'parseHeadersText 用 parseJsonError(e, src)')
  yes(!rawErrorLeaks(TRY_PARSE),
    '★parseHeadersText 的 catch 只把错误对象交给翻译层（String(e)/模板插值/取属性都红）')

  yes(/jsonParseFailed['"],\s*\{\s*msg:\s*jsonErrorInlineText\(/.test(BANK_WRITE),
    '★bankWriteGuard 的 jsonParseFailed 用 jsonErrorInlineText')
  const PARSE_CTX = functionBody(
    BANK_WRITE,
    'export function parseRequestContextInput(',
    'const src = String(',
  )
  yes(/JSON\.parse\(\s*srcForParse\s*\)/.test(PARSE_CTX),
    'parseRequestContextInput 用保持偏移的 srcForParse 解析')
  yes(/jsonErrorInlineText\(e,\s*srcForParse\)/.test(PARSE_CTX),
    'parseRequestContextInput 把保持偏移的原文交给翻译层')
  yes(!rawErrorLeaks(PARSE_CTX),
    '★parseRequestContextInput 的 catch 只把错误对象交给翻译层')

  yes((BANK_OP.match(/<inline-error-hint/g) || []).length === 3,
    'BankOpDialog 的 SQL/Headers/Body 三处错误条都换成 InlineErrorHint')
  yes(!/<p[^>]*class="cc-err"/.test(BANK_OP), '★BankOpDialog 不再有裸红字 .cc-err')
  const ON_FORMAT = functionBody(BANK_OP, 'async function onFormat(')
  yes(/parseJsonError\(e,\s*src\)/.test(ON_FORMAT), 'onFormat 用 parseJsonError(e, src)')
  yes(/title:\s*t\('bankOp\.formatJsonFailedTitle'\)[\s\S]{0,120}detail:\s*parts\.detail[\s\S]{0,120}location:\s*parts\.location/.test(ON_FORMAT),
    'onFormat 把 parts.detail / parts.location 交给错误条')
  yes(!rawErrorLeaks(ON_FORMAT),
    '★onFormat 的 catch 只把错误对象交给翻译层（多行/等价写法都红）')

  yes(/<inline-error-hint/.test(TRY_CARD) && !/class="trc-err"/.test(TRY_CARD),
    '★TryRequestCard 的 Headers 错误条换成 InlineErrorHint（不再有 .trc-err 裸红字）')
  yes(/:class="\{ 'is-invalid': !!headersErr \}"/.test(TRY_CARD)
    && /\.trc-fill-ta\.is-invalid\s*\{[^}]*var\(--mp-color-danger\)/.test(TRY_CARD),
    '★非法 Headers 时文本框进入错误态（边框走语义 token）')
  yes(TRY_CARD.includes('prettyJsonLossless(currentText.value)'),
    '★试一试的格式化走保精度实现')
  yes(!/JSON\.stringify\(\s*JSON\.parse\(/.test(TRY_CARD),
    '★试一试不再用 JSON.stringify(JSON.parse(...))（会改坏大整数）')
}

console.log('\n== D) InlineErrorHint：复用全局 alert 皮肤，不造第二份色值（9 条）==')
{
  yes(INLINE_HINT.includes('<el-alert') && INLINE_HINT.includes('show-icon'),
    '错误条用 el-alert + show-icon（与全站 alert 同一套皮肤）')
  yes(INLINE_HINT.includes(':closable="false"'), '字段级错误条不可关闭（错误还在，提示不能消失）')
  const tpl = INLINE_HINT.slice(
    INLINE_HINT.indexOf('<template>'),
    // ⚠️ 用 lastIndexOf：模板里还有 `<template #title>` 的内层闭合标签
    INLINE_HINT.lastIndexOf('</template>') + '</template>'.length,
  )
  yes(/\{\{\s*title\s*\}\}/.test(tpl), '★标题真的渲染 title')
  yes(/<span[^>]*v-if="location"[^>]*>\s*\{\{\s*location\s*\}\}\s*<\/span>/.test(tpl),
    '★行列节点真的渲染 location（删掉节点必红，不是只查 prop 声明）')
  yes(/<p[^>]*v-if="detail"[^>]*>\s*\{\{\s*detail\s*\}\}\s*<\/p>/.test(tpl),
    '★原因节点真的渲染 detail')
  yes(!/font-family/.test(INLINE_HINT), '不另设字体（不回到「红色等宽原文」）')
  yes(!/#[0-9a-fA-F]{3,8}\b/.test(INLINE_HINT), '不写死色值（深浅色由 token 切换）')
  yes(/\.mp-inline-hint__loc\s*\{[^}]*font-size:\s*11px/.test(INLINE_HINT),
    '行列是辅助信息（11px，不与结论同级）')
  yes(!/\.mp-inline-hint__loc\s*\{[^}]*opacity/.test(INLINE_HINT),
    '★行列不靠 opacity 弱化（实测 0.85 会把 11px 对比度打到 3.95:1 / 4.34:1）')
}

console.log('\n== E) 语言目录：规则类别两条语言都齐（15 条）==')
{
  const kinds = [
    'propertyNameUnquoted', 'propertyNameOrBrace', 'trailingComma', 'unexpectedToken',
    'unexpectedEnd', 'expectedCommaOrClose', 'expectedCommaOrArrayClose',
    'expectedColon', 'expectedValue', 'trailingContent', 'unknown',
    'location', 'inline',
  ]
  for (const k of kinds) {
    yes(new RegExp(`\\b${k}:`).test(ZH_JSON) && new RegExp(`\\b${k}:`).test(EN_JSON),
      `zh/en 都有 jsonError.${k}`)
  }
  // 英文界面也要说英文，不能掉回中文（后端那轮的教训）
  const prev = i18n.global.locale.value
  try {
    i18n.global.locale.value = 'en'
    const p = parseJsonError(
      new SyntaxError('Expected double-quoted property name in JSON at position 2 (line 2 column 1)'),
      '{\ncode: 1\n}',
    )
    eq(p.location, 'line 2, column 1', '切 en 后行列文案变英文')
    yes(!/[一-鿿]/.test(p.detail), '切 en 后原因不含中文')
  } finally {
    i18n.global.locale.value = prev
  }
}

console.log(`\n${fails === 0 ? '✅' : '❌'} ${pass} 条断言全部通过${fails ? `，${fails} 条失败` : ''}`)
if (fails) process.exit(1)
