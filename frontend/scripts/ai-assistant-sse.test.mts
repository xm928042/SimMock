/**
 * SSE 分帧器单测（Task 10 助手流式客户端）。
 *
 * 为什么单独测这一层：帧可能被 TCP/HTTP 切成任意边界（`event: del` + `ta: ...`），
 * 也可能一帧里来多条事件；分帧错了的表现是「助手一直转圈」或「内容重复」，
 * 而这两者都不会让类型检查变红。所以把纯分帧逻辑抽到 src/utils/sseFrames.ts，
 * 用真实字符串喂边界，而不是靠肉眼读 stream 循环。
 */
import { createSseParser } from '../src/utils/sseFrames.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

console.log('\n== 基本帧 ==')
{
  const p = createSseParser()
  const out = p.push('event: delta\ndata: {"delta":"你好"}\n\n')
  yes(out.length === 1, '一帧一条事件')
  yes(out[0]?.event === 'delta', 'event 名解析为 delta')
  yes(out[0]?.data === '{"delta":"你好"}', 'data 原样保留（含中文与 JSON 引号）')
}

console.log('\n== 帧被任意切分 ==')
{
  const p = createSseParser()
  yes(p.push('event: del').length === 0, '半帧不出事件')
  yes(p.push('ta\ndata: {"del').length === 0, '仍不完整时不出事件')
  const out = p.push('ta":"x"}\n\n')
  yes(out.length === 1, '补齐结尾空行后出 1 条')
  yes(out[0]?.event === 'delta' && out[0]?.data === '{"delta":"x"}', '跨块拼接结果正确')
}

console.log('\n== 一次读到多帧 ==')
{
  const p = createSseParser()
  const out = p.push(
    'event: open\ndata: {}\n\nevent: delta\ndata: {"delta":"a"}\n\nevent: delta\ndata: {"delta":"b"}\n\n',
  )
  yes(out.length === 3, '一次 push 出 3 条')
  yes(out.map((e) => e.event).join(',') === 'open,delta,delta', '顺序与帧一致')
  yes(out[2]?.data === '{"delta":"b"}', '最后一条是 b')
}

console.log('\n== CRLF ==')
{
  const p = createSseParser()
  const out = p.push('event: delta\r\ndata: {"delta":"a"}\r\n\r\n')
  yes(out.length === 1, 'CRLF 也能分帧')
  yes(out[0]?.event === 'delta', 'CRLF 下 event 名不带 \\r')
  yes(out[0]?.data === '{"delta":"a"}', 'CRLF 下 data 不带 \\r')
}

console.log('\n== 多行 data 与注释 ==')
{
  const p = createSseParser()
  const out = p.push(': keep-alive\nevent: delta\ndata: line1\ndata: line2\nid: 7\n\n')
  yes(out.length === 1, '注释行与未知字段不产生额外事件')
  yes(out[0]?.data === 'line1\nline2', '多条 data 用换行拼接（SSE 规范）')
}

console.log('\n== data 值里的冒号与空值 ==')
{
  const p = createSseParser()
  const out = p.push('event: delta\ndata:{"a":"b:c"}\n\n')
  yes(out[0]?.data === '{"a":"b:c"}', '冒号后无空格也能取值，且不截断值里的冒号')
}

console.log('\n== 末帧没有结尾空行 ==')
{
  const p = createSseParser()
  yes(p.push('event: done\ndata: {"answer":"x"}').length === 0, '没有空行时先攒着')
  const out = p.flush()
  yes(out.length === 1, 'flush 吐出末帧')
  yes(out[0]?.event === 'done', '末帧 event 正确')
  yes(p.flush().length === 0, 'flush 幂等，不重复吐')
}

console.log('\n== 空输入 ==')
{
  const p = createSseParser()
  yes(p.push('').length === 0, '空串不出事件')
  yes(p.push('\n\n').length === 0, '只有空行不出事件')
  yes(p.flush().length === 0, '没有内容时 flush 为空')
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
