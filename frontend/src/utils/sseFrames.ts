/**
 * SSE 分帧器（纯逻辑，零依赖）。
 *
 * 为什么单独成文件：帧可能被 TCP/HTTP 切成任意边界（`event: del` + `ta: ...`），
 * 一次读取也可能拿到多帧。分帧错了的表现是「助手一直转圈」或「内容重复」，
 * 类型检查看不出来 —— 所以抽出来用真实字符串做边界测试
 * （见 `scripts/ai-assistant-sse.test.mts`）。
 *
 * 只做分帧，不做 JSON 解析：解析失败属于「两端契约漂移」，由调用方决定怎么报错。
 */
export interface SseEvent {
  /** 缺省为 `message`（SSE 规范）。 */
  event: string
  /** 多行 `data:` 已按规范用换行拼接。 */
  data: string
}

export interface SseParser {
  /** 喂一段新文本，返回本次凑齐的完整事件（可能 0 条）。 */
  push(chunk: string): SseEvent[]
  /** 流结束时调用：吐出没有结尾空行的末帧；幂等。 */
  flush(): SseEvent[]
}

const SEP = '\n\n'

function takeFrame(raw: string): SseEvent | null {
  let event = 'message'
  const dataLines: string[] = []
  for (const line of raw.split('\n')) {
    if (line.startsWith(':')) continue // 注释 / keep-alive
    const colon = line.indexOf(':')
    if (colon < 0) continue // 无字段名的行按规范忽略
    const field = line.slice(0, colon)
    // 规范：冒号后若有一个空格则去掉它，其余原样（值里的冒号不截断）
    const value = line.slice(colon + 1).replace(/^ /, '')
    if (field === 'event') event = value
    else if (field === 'data') dataLines.push(value)
  }
  if (dataLines.length === 0) return null
  return { event, data: dataLines.join('\n') }
}

export function createSseParser(): SseParser {
  let buffer = ''

  function drain(final: boolean): SseEvent[] {
    const out: SseEvent[] = []
    for (;;) {
      const cut = buffer.indexOf(SEP)
      if (cut < 0) break
      const raw = buffer.slice(0, cut)
      buffer = buffer.slice(cut + SEP.length)
      const ev = takeFrame(raw)
      if (ev) out.push(ev)
    }
    if (final && buffer.trim()) {
      const ev = takeFrame(buffer)
      buffer = ''
      if (ev) out.push(ev)
    }
    return out
  }

  return {
    push(chunk: string): SseEvent[] {
      // 在**整个缓冲**上折叠 CRLF：`\r` 与 `\n` 可能分属两次读取，
      // 只对本次 chunk 做替换会漏掉跨块的 `\r\n`。折叠后 takeFrame 只需认 `\n`。
      buffer = (buffer + chunk).replace(/\r\n/g, '\n')
      return drain(false)
    },
    flush(): SseEvent[] {
      return drain(true)
    },
  }
}
