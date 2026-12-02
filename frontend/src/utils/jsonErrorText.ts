/**
 * 浏览器 `JSON.parse` 异常 → 当前语言的「人话」提示 + 行列位置。
 *
 * 为什么需要这一层：
 *   `JSON.parse` 抛的是引擎实现文案（V8 / Firefox / Safari 各不相同），例如
 *   `Expected double-quoted property name in JSON at position 2 (line 2 column 1)`。
 *   直接上屏既不是系统语言，也不告诉用户该改哪。后端已有一层 Python
 *   `JSONDecodeError` 的友好化（backend/app/template/errors.py），但**前端自己
 *   调 JSON.parse 的地方**（Headers 页签、请求上下文输入框）此前仍把
 *   `e.message` 原样拼进红字里。
 *
 * 约定：
 *   - 返回值全部是当前语言的成品文案；**不**把英文原文交给 UI；
 *   - 未识别的形态统一说「请检查引号、括号与逗号是否配对」，不让实现细节上屏；
 *   - 行列优先取引擎给的值；只给 `position` 时按传入的源文本换算（0 基 → 1 基）。
 *
 * 纯逻辑、无 Vue 依赖（只读 i18n 字典），可被 scripts/ 下的 node 测试直接 import。
 */
import { i18n } from '../locales/index.ts'

/** 取译文。**调用时**取：模块级常量会把语言冻住。 */
const tr = (key: string, named?: Record<string, unknown>): string =>
  i18n.global.t(key, named ?? {}) as string

export interface JsonErrorParts {
  /** 简短原因，如「属性名必须用双引号包裹」 */
  detail: string
  /** 「第 2 行第 1 列」；取不到行列时为空串 */
  location: string
  /** 命中的细分类别（单测/后续扩展用） */
  kind: string
}

/**
 * 引擎文案 → 语义类别。顺序有讲究：
 *   - `Unexpected token ... is not valid JSON` 同时含 `Unexpected token` 与
 *     `is not valid JSON`，必须让 token 规则先命中，否则会丢 token；
 *   - 旧版 V8 的 `Expected double-quoted property name` 与新版的
 *     `Expected property name or '}'` 是同一类，但前者更具体，先判。
 */
const RULES: Array<{ re: RegExp; kind: string }> = [
  { re: /Expected double-quoted property name/i, kind: 'propertyNameUnquoted' },
  { re: /Expected property name or/i, kind: 'propertyNameOrBrace' },
  { re: /Expected ',' or '\}' after property value/i, kind: 'expectedCommaOrClose' },
  { re: /Expected ',' or '\]' after array element/i, kind: 'expectedCommaOrArrayClose' },
  { re: /Expected ':' after property name/i, kind: 'expectedColon' },
  { re: /Unexpected end of JSON input|Unexpected end of input|end of data/i, kind: 'unexpectedEnd' },
  { re: /Unexpected non-whitespace character after JSON|Extra data/i, kind: 'trailingContent' },
  { re: /Unexpected token|Unexpected identifier/i, kind: 'unexpectedToken' },
  { re: /Expected value|is not valid JSON/i, kind: 'expectedValue' },
]

function messageOf(err: unknown): string {
  if (typeof err === 'string') return err
  if (err instanceof Error) return err.message
  return ''
}

/**
 * 保持字符数与换行的「去掉首尾空白」。
 *
 * `JSON.parse` 只认空格 / 制表 / 换行 / 回车；用户从文件里粘来的 BOM（﻿）、
 * NBSP 等首尾空白会让它报错。`String#trim()` 虽然能去掉这些，但行列会随之偏移
 * （粘贴带两行前导空行的 JSON，第 4 行会被报成第 2 行）。这里把首尾 JSON 不认识
 * 的原文逐字符对齐，引擎给的 line/column 才能直接上屏。
 */
export function normalizeJsonEdgeWhitespace(text: string): string {
  return text.replace(/^\s+|\s+$/g, (m) => m.replace(/[^\n]/g, ' '))
}

/**
 * 引擎消息里的定位信息。
 *
 * ⚠️ 只认**消息末尾**的定位：新版 V8 会把源片段原样嵌进消息
 * （`Unexpected token 'x', "{"at position 1":x}" is not valid JSON`），
 * 不锚定末尾就会把用户数据里的 `at position 1` 当成引擎给的偏移。
 * V8 / Firefox 的已知格式都把定位放在末尾。
 */
function engineLocator(
  msg: string,
): { line: number; column: number } | { position: number } | null {
  // V8: "(line 2 column 1)"；Firefox: "at line 2 column 1 of the JSON data"
  const lc = /\(line (\d+) column (\d+)\)\s*$/i.exec(msg)
    || /at line (\d+) column (\d+)\s+of the JSON data\s*$/i.exec(msg)
    || /at line (\d+) column (\d+)\s*$/i.exec(msg)
  if (lc) return { line: Number(lc[1]), column: Number(lc[2]) }
  // 旧版 V8 只给 0 基字符偏移；`at position N` 后只允许紧跟行列表述或消息结束
  const pos = /at position (\d+)(?=\s*(?:\(line |$))/i.exec(msg)
    || /at character (\d+)\s*$/i.exec(msg)
  if (pos) return { position: Number(pos[1]) }
  return null
}

/** 0 基字符偏移 → 1 基行列。 */
function offsetToLineColumn(p: number, source: string): { line: number; column: number } {
  const before = source.slice(0, p)
  const nl = before.lastIndexOf('\n')
  return { line: (before.match(/\n/g)?.length ?? 0) + 1, column: p - nl }
}

function locate(msg: string, source: string): { line?: number; column?: number } {
  const loc = engineLocator(msg)
  if (!loc) return {}
  if ('line' in loc) return { line: loc.line, column: loc.column }
  if (!source) return {}
  return offsetToLineColumn(Math.max(0, Math.min(loc.position, source.length)), source)
}

function tokenOf(msg: string): string {
  // 旧版 V8: `Unexpected token } in JSON at position 2`
  // 新版 V8: `Unexpected token 'x', "..." is not valid JSON`
  // Safari:  `Unexpected identifier 'foo'`
  const m = /Unexpected token '?([^'\s,]+)'?/i.exec(msg)
    || /Unexpected identifier '?([^'\s,]+)'?/i.exec(msg)
  return m ? m[1] : ''
}

/** 1 基行列 → 0 基字符偏移；行号越界返回 -1。 */
function offsetOf(line: number, column: number, source: string): number {
  let idx = 0
  for (let l = 1; l < line; l++) {
    const nl = source.indexOf('\n', idx)
    if (nl < 0) return -1
    idx = nl + 1
  }
  return idx + column - 1
}

/**
 * 尾随逗号会被 V8 报成「Expected ... property name」——照字面翻会给用户
 * **错误的修改建议**（让他去给 `}` 加引号）。这里按错误位置回看源文本：
 * 出错点前一个非空白字符是 `,`、后一个非空白字符是 `}` / `]`，就判定为尾随逗号。
 */
function isTrailingComma(msg: string, source: string): boolean {
  if (!source) return false
  let offset = -1
  const loc = engineLocator(msg)
  if (loc) {
    offset = 'line' in loc ? offsetOf(loc.line, loc.column, source) : loc.position
  }
  // 没有位置信息时只认「逗号后只剩闭合括号」这种明确形态（`[1,]` / `{"a":[1,]}`）
  if (offset < 0 || offset > source.length) {
    return /,\s*[}\]]\s*[}\]]*\s*$/.test(source)
  }
  let i = offset - 1
  while (i >= 0 && /\s/.test(source[i])) i--
  if (source[i] !== ',') return false
  let j = offset
  while (j < source.length && /\s/.test(source[j])) j++
  return source[j] === '}' || source[j] === ']'
}

/**
 * 解析一条 JSON.parse 异常。
 *
 * @param err    catch 到的值（Error / string / 其它）
 * @param source 被 parse 的原文；只在引擎没给行列、只给 position 时用到
 */
export function parseJsonError(err: unknown, source = ''): JsonErrorParts {
  const msg = messageOf(err)
  const { line, column } = locate(msg, source)
  const location = line != null && column != null
    ? tr('jsonError.location', { line, column })
    : ''

  const rule = RULES.find((r) => r.re.test(msg))
  if (!rule) {
    return { detail: tr('jsonError.unknown'), location, kind: 'unknown' }
  }
  // 尾随逗号先纠偏：V8 对对象报「属性名」、对数组报「Unexpected token ']'」，
  // 照字面翻都会给出错误的修改建议。
  const mayBeTrailingComma = rule.kind === 'propertyNameUnquoted'
    || rule.kind === 'propertyNameOrBrace'
    || rule.kind === 'unexpectedToken'
  if (mayBeTrailingComma && isTrailingComma(msg, source)) {
    return { detail: tr('jsonError.trailingComma'), location, kind: 'trailingComma' }
  }
  if (rule.kind === 'unexpectedToken') {
    const token = tokenOf(msg)
    if (token) {
      return { detail: tr('jsonError.unexpectedToken', { token }), location, kind: rule.kind }
    }
    return { detail: tr('jsonError.unknown'), location, kind: 'unknown' }
  }
  return { detail: tr(`jsonError.${rule.kind}`), location, kind: rule.kind }
}

/**
 * 单行提示：「第 2 行第 1 列：属性名必须用双引号包裹」。
 *
 * 适合 prompt 的 inputValidator / ElMessage 这类只有一行文本的位置；
 * 有结构化渲染需求的地方（字段下方的错误条）请用 `parseJsonError` 的
 * detail / location 分开显示。
 */
export function jsonErrorInlineText(err: unknown, source = ''): string {
  const { detail, location } = parseJsonError(err, source)
  return location ? tr('jsonError.inline', { location, detail }) : detail
}
