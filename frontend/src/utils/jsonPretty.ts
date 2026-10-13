/**
 * 保精度的 JSON 美化（纯文本扫描，不经过 JSON.parse/stringify）。
 *
 * 为什么不能用 `JSON.stringify(JSON.parse(s), null, 2)`：
 * 那一趟会按 IEEE 754 双精度重排每一个数字字面量，20 位以上的整数**变成科学计数法、
 * 低位被抹平**：
 *
 *   `{"RESULTMSG": 1231123123123123123123}` → `{"RESULTMSG": "1.231123123123123e+23"}`
 *
 * 用户看到的数字已经被悄悄改坏了，而他只是想格式化一下。订单号、身份证、雪花 ID、
 * 第三方流水号全是这一形态 —— 这不是边角情况。
 *
 * 实现：逐字符扫描，只在**结构 token** 处插换行与缩进，其余字符（尤其是数字字面量）
 * 原样复制。所以输出与输入在"去掉空白后"逐字相同，只是排了版。
 * 与 `utils/sqlFormat.ts`、`utils/highlight.ts::formatXml` 同一条路线（纯文本变换），
 * 不依赖 parse 的数值语义。
 *
 * ⚠️ 输入必须是**合法 JSON**（调用方先用 JSON.parse 验过；这里为了不抛异常只做
 *    "尽力美化"，非法输入原样返回）。
 */

/** 美化一段 JSON 文本。非法 JSON 原样返回（不抛）。 */
export function prettyJsonLossless(src: string): string {
  const s = src ?? ''
  if (!s.trim()) return s

  const out: string[] = []
  let depth = 0
  /** 是否在字符串内（字符串里的结构 token 不算结构） */
  let inStr = false
  /** 字符串内是否刚读到一个反斜杠（下一个字符被转义，不当闭合引号） */
  let escaped = false
  let i = 0

  const pad = () => '  '.repeat(Math.max(0, depth))

  while (i < s.length) {
    const ch = s[i]

    if (inStr) {
      out.push(ch)
      if (escaped) escaped = false
      else if (ch === '\\') escaped = true
      else if (ch === '"') inStr = false
      i += 1
      continue
    }

    if (ch === '"') {
      out.push(ch)
      inStr = true
      escaped = false
      i += 1
      continue
    }

    // 空白：结构点自己会产出换行，其余空白一律丢掉（数字/关键字内部的空白不存在）
    if (ch === ' ' || ch === '\t' || ch === '\n' || ch === '\r') {
      i += 1
      continue
    }

    if (ch === '{' || ch === '[') {
      // 空容器 `{}` / `[]`：不换行，直接跟着写完（否则会产出 `{\n}` 这种破排班）。
      // ⚠️ 必须跳过中间空白、定位闭合符的**下标**，再 `i = 下标 + 1`。
      //    早先这里写 `i += 2`，那是假设 `{` 与 `}` 紧邻 —— 输入 `{ }`（中间有空格）时
      //    i 只前进 2 格，那个 `}` 稍后会被当成闭合 token **再处理一次**，产出
      //    `{}\n}` 这种非法 JSON，被下方 JSON.parse 兜底拦下 → 整段原样返回。
      //    用户看到的就是"点了格式化什么都没发生"，而调用方照样报"已格式化"。
      const closer = ch === '{' ? '}' : ']'
      const j = skipSpaces(s, i + 1)
      if (s[j] === closer) {
        out.push(ch, closer)
        i = j + 1
        continue
      }
      out.push(ch, '\n')
      depth += 1
      out.push(pad())
      i += 1
      continue
    }

    if (ch === '}' || ch === ']') {
      depth = Math.max(0, depth - 1)
      // 去掉刚才那一层最后一个元素后面的缩进，换成"换行 + 父层缩进"
      trimTrailingSpaces(out)
      out.push('\n', pad(), ch)
      i += 1
      continue
    }

    if (ch === ',') {
      out.push(ch, '\n', pad())
      i += 1
      continue
    }

    if (ch === ':') {
      // `"key": value` —— 冒号后一个空格
      out.push(ch, ' ')
      i += 1
      continue
    }

    // 数字 / true / false / null：原样复制到下一个结构 token 或空白
    const stop = scanScalarEnd(s, i)
    out.push(s.slice(i, stop))
    i = stop
  }

  const result = out.join('')
  // 扫描结果必须是合法 JSON 才敢用；否则原样返回（保守，不把用户内容改坏）
  try {
    JSON.parse(result)
    return result
  } catch {
    return s
  }
}

/** 从 i 起找下一个非空白字符的**下标**（用于看空容器）。越界返回 s.length。 */
function skipSpaces(s: string, i: number): number {
  while (i < s.length) {
    const c = s[i]
    if (c !== ' ' && c !== '\t' && c !== '\n' && c !== '\r') break
    i += 1
  }
  return i
}

/** 标量（数字/true/false/null）的结束位置：下一个结构 token 或空白。 */
function scanScalarEnd(s: string, i: number): number {
  let j = i
  while (j < s.length) {
    const c = s[j]
    if (c === ',' || c === '}' || c === ']' || c === ':' ||
        c === ' ' || c === '\t' || c === '\n' || c === '\r') break
    j += 1
  }
  return j
}

/** 去掉 out 末尾刚加的纯空格（换行前的那层缩进）。 */
function trimTrailingSpaces(out: string[]): void {
  while (out.length) {
    const t = out[out.length - 1]
    if (t === '' || /^ +$/.test(t)) out.pop()
    else break
  }
}
