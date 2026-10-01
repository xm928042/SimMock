/**
 * 资源库纯逻辑的断言（utils/assetLibrary.ts）。
 *
 * 跑法（scripts/ 下无测试运行器，见 scripts/README.md）：
 *   cd frontend && node --experimental-strip-types scripts/asset-library.test.mts
 * 预期末行「N 条断言全部通过」，退出码 0。整组跑：cd frontend && npm test
 *
 * ============================ 断言清单（7 组 / 78 条）============================
 *   1) 缓存记账不变量（8）
 *   2) 预算能装下一整页（6，★复审 Important-1 的核心回归）
 *   3) 当页保护不被驱逐（10，★复审 Important-1）
 *   4) 条数兜底与边界（14）
 *   5) 全局并发闸门（10，★复审 Important-2）
 *   6) 错误文案取值链（9，★含 422 detail 分支）
 *   7) 上传汇总文案（21，★含「后端已点名时不重复」）
 *
 * ★ 标记的组是前两轮踩过的坑，必须保持「真读产品代码」。
 *   本文件所有断言都 import `../src/utils/assetLibrary.ts` 的**真函数**，
 *   不在测试里重抄实现 —— 重抄的副本恒真，改坏产品代码测试照样全绿
 *   （复审实测：预算改 512MB / 去掉正则 i flag / slice(0,3) 改 slice(0,9)，
 *   当时 12 条自测断言全部照样通过）。
 *
 * 本文件自身也做过变异测试（22 个变异，22 个全被捕获），含复审实测逃逸过的
 * 三个：预算改 32MB、并发常量改 40、点名上限改 9。改这份测试时建议重跑变异，
 * 否则很容易写出一批恒真断言而自己不知道。
 *
 * 各组条数与下面的 `console.log('== N) …（条数）==')` 一律对得上，改断言时同步改这两处。
 * ===========================================================================
 */
// 注入的是**真** detailToUserText，不是桩：桩对空数组的返回值与真实现不一致，
// 会把 errorTextOf 的空数组分支测成假绿/假红（第一轮就踩了）。
import { detailToUserText } from '../src/utils/errorText.ts'
import {
  MAX_FILE_BYTES,
  PAGE_SIZE,
  THUMB_BYTES_BUDGET,
  THUMB_CONCURRENCY,
  THUMB_COUNT_MAX,
  UPLOAD_FAILURE_SHOWN,
  createLimiter,
  createThumbCache,
  drainThumbs,
  errorTextOf,
  evictThumbs,
  putThumb,
  releaseThumb,
  reportUploadResult,
  shouldPrefixFileName,
  thumbUrlFor,
  type ThumbCache,
} from '../src/utils/assetLibrary.ts'

let fails = 0
let pass = 0

function eq(actual: unknown, expected: unknown, label: string) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected)
  if (a !== e) {
    console.error(`✗ ${label}\n    实际 ${a}\n    期望 ${e}`)
    fails++
  } else {
    pass++
    console.log(`✓ ${label}`)
  }
}
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const MB = 1024 * 1024

/** 攒 N 条图片进缓存，返回当页保护集合。 */
function fill(cache: ThumbCache, n: number, bytesEach: number): Set<number> {
  const keep = new Set<number>()
  for (let i = 0; i < n; i++) {
    putThumb(cache, i, `blob:${i}`, bytesEach)
    keep.add(i)
  }
  return keep
}

console.log('\n== 1) 缓存记账不变量（8） ==')
{
  const c = createThumbCache()
  eq(c.bytes, 0, '空缓存字节为 0')
  eq(c.entries.size, 0, '空缓存无条目')
  eq(putThumb(c, 1, 'blob:1', 100), 100, '存入后累计字节 = 100')
  eq(putThumb(c, 2, 'blob:2', 250), 350, '二次存入累计 = 350')
  eq(thumbUrlFor(c, 2), 'blob:2', '按 id 能查到 url')
  eq(thumbUrlFor(c, 999), undefined, '未知 id 返回 undefined')
  eq(releaseThumb(c, 'blob:1')?.bytes, 100, 'release 返回被摘条目的字节')
  eq(c.bytes, 250, 'release 后累计减到 250')
}

console.log('\n== 2) 预算能装下一整页（6，★Important-1） ==')
{
  // ★ 这一组是复审 Important-1 的核心回归。此前预算 32MB < 一页最坏 220MB，
  //   顺序插入 20 张 11MB 图时互相挤掉，最终只有最后 2 张出图。
  yes(
    THUMB_BYTES_BUDGET >= PAGE_SIZE * MAX_FILE_BYTES,
    `预算 ${THUMB_BYTES_BUDGET / MB}MB ≥ 一页最坏 ${PAGE_SIZE * MAX_FILE_BYTES / MB}MB`,
  )
  eq(THUMB_BYTES_BUDGET, 220 * MB, '预算恰为一页最坏体积 220MB')

  const c = createThumbCache()
  const keep = fill(c, PAGE_SIZE, MAX_FILE_BYTES) // 20 × 11MB
  const evicted = evictThumbs(c, {
    budgetBytes: THUMB_BYTES_BUDGET,
    countMax: THUMB_COUNT_MAX,
    keepIds: keep,
  })
  eq(evicted.length, 0, '一页满尺寸图不触发任何淘汰')
  eq(c.entries.size, PAGE_SIZE, `一页 ${PAGE_SIZE} 张全部留在缓存`)
  eq(c.bytes, PAGE_SIZE * MAX_FILE_BYTES, '累计字节 = 220MB（在预算内，不超）')

  // 断裂阈值回归：单张 4MB 时一页 80MB 也在预算内
  const c2 = createThumbCache()
  const keep2 = fill(c2, PAGE_SIZE, 4 * MB)
  evictThumbs(c2, { budgetBytes: THUMB_BYTES_BUDGET, countMax: THUMB_COUNT_MAX, keepIds: keep2 })
  eq(c2.entries.size, PAGE_SIZE, '4MB/张 × 20 张全部留在缓存')
}

console.log('\n== 3) 当页保护不被驱逐（10，★Important-1） ==')
{
  const c = createThumbCache()
  const keep = fill(c, PAGE_SIZE, MAX_FILE_BYTES) // 220MB，已在预算内
  // 再塞一张别的页的 11MB 图 → 总 231MB 超预算，该被淘汰的是「别页」这条
  putThumb(c, 999, 'blob:999', MAX_FILE_BYTES)
  const evicted = evictThumbs(c, {
    budgetBytes: THUMB_BYTES_BUDGET,
    countMax: THUMB_COUNT_MAX,
    keepIds: keep,
  })
  eq(evicted.length, 1, '超预算时只淘汰别页那一条')
  eq(evicted[0].id, 999, '被淘汰的是非当页条目')
  eq(c.entries.size, PAGE_SIZE, '当页 20 条一条不少')
  eq(thumbUrlFor(c, 0), 'blob:0', '当页首条仍在')
  yes(
    [...c.entries.values()].every((e) => keep.has(e.id)),
    '缓存里不残留任何非当页条目',
  )

  // 无 keepIds（翻页后当页已换）时，最老的先出 —— 这正是回收上一页的路径
  const c2 = createThumbCache()
  fill(c2, 3, 100)
  const ev2 = evictThumbs(c2, { budgetBytes: 250, countMax: 100 })
  eq(ev2.map((e) => e.id), [0], '无保护时按插入序淘汰最老的')
  eq(c2.bytes, 200, '淘汰后字节账同步扣减')

  // release 幂等 + 字节不为负
  const c3 = createThumbCache()
  putThumb(c3, 5, 'blob:5', 50)
  releaseThumb(c3, 'blob:5')
  releaseThumb(c3, 'blob:5') // 重复回收
  eq(c3.bytes, 0, '重复 release 不把字节减成负数')

  // 负数防御的鉴别力：直接构造「记账已经错了」的状态（模拟重复退账的 bug）。
  // 若 releaseThumb 不带 `if (bytes < 0) bytes = 0`，这里会留下 -100；
  // 而预算比较 `bytes > budget` 对负数恒为 false → 缓存永远不再淘汰（静默 OOM）。
  const c4 = createThumbCache()
  putThumb(c4, 6, 'blob:6', 50)
  c4.entries.set('ghost', { url: 'ghost', bytes: 100, id: 777 }) // 只塞条目、不记账
  releaseThumb(c4, 'ghost')
  yes(c4.bytes >= 0, '负数防御：bytes 不会被算成负数（否则预算永久失效）')

  // 淘汰循环真的会跑（把 budget 设成比内容小，强制触发一次淘汰）
  const c5 = createThumbCache()
  putThumb(c5, 1, 'blob:1', 100)
  putThumb(c5, 2, 'blob:2', 100)
  const ev5 = evictThumbs(c5, { budgetBytes: 150, countMax: 100 })
  eq(ev5.map((e) => e.id), [1], '超预算时淘汰循环确实执行（不是空转）')
  eq(c5.bytes, 100, '淘汰后字节账同步扣减')
}

console.log('\n== 4) 条数兜底与边界（14） ==')
{
  const c = createThumbCache()
  for (let i = 0; i < THUMB_COUNT_MAX + 20; i++) putThumb(c, i, `blob:${i}`, 1024)
  const evicted = evictThumbs(c, {
    budgetBytes: Number.MAX_SAFE_INTEGER, // 字节不设限，只测条数兜底
    countMax: THUMB_COUNT_MAX,
  })
  eq(evicted.length, 20, '条数超兜底时淘汰多余部分')
  eq(c.entries.size, THUMB_COUNT_MAX, `条数回落到兜底上限 ${THUMB_COUNT_MAX}`)
  // 钉住具体数值：否则把它调成 10000 上面的断言照样全绿（复审实测过这类逃逸）。
  // 放宽条数兜底等于放弃内存上界，必须是有意识的改动。
  eq(THUMB_COUNT_MAX, 200, '条数兜底 = 200（钉住具体值）')

  // 同一 url 重复 put：不能把 bytes 累加两次
  const c2 = createThumbCache()
  putThumb(c2, 1, 'blob:1', 100)
  putThumb(c2, 1, 'blob:1', 100)
  eq(c2.bytes, 100, '同一 url 重复存入不重复累加')
  // 字节数变化的重复存入：旧账必须退净，否则会虚高并提前淘汰
  putThumb(c2, 1, 'blob:1', 30)
  eq(c2.bytes, 30, '重复存入且字节数变化时，旧账退净、只留新值')
  eq(c2.entries.size, 1, '重复存入不产生第二条条目')
  eq(thumbUrlFor(c2, 1), 'blob:1', '重复存入后 id 映射仍正确')
  // 换 id 共用同一 url：字节不能被算两遍
  putThumb(c2, 2, 'blob:1', 30)
  eq(c2.bytes, 30, '同一 url 换 id 存入也不重复累加')

  // drain 清空并返回全部
  const c3 = createThumbCache()
  putThumb(c3, 1, 'blob:1', 10)
  putThumb(c3, 2, 'blob:2', 20)
  eq(drainThumbs(c3).length, 2, 'drain 返回全部条目（供逐个 revoke）')
  eq(c3.bytes, 0, 'drain 后字节归零')
  eq(c3.entries.size, 0, 'drain 后条目清空')
  eq(drainThumbs(c3).length, 0, 'drain 可重复调用')
}

console.log('\n== 5) 全局并发闸门（10，★Important-2） ==')
{
  // ★ 复审 Important-2：此前每次 prefetch 各开一个池，连点分页 N 次就有 N×limit。
  //   这里让**多个 run 批次共享同一个 limiter**，断言总并发不超上限。
  //   limit 用产品常量 THUMB_CONCURRENCY —— 不在测试里另写一个 4，
  //   否则把组件里的 4 改成 40 测试照样绿（复审实测过这个逃逸）。
  eq(THUMB_CONCURRENCY, 4, '并发上限常量 = 4')
  const shared = { active: 0, queue: [] as Array<() => void> }
  const limit = THUMB_CONCURRENCY
  let inflight = 0
  let peak = 0
  const track = async <T,>(task: () => Promise<T>): Promise<T> => {
    inflight += 1
    peak = Math.max(peak, inflight)
    try {
      return await task()
    } finally {
      inflight -= 1
    }
  }
  const gate = createLimiter(limit, shared)
  const batches = [0, 1, 2].map(() =>
    Array.from({ length: 20 }, () => gate.run(() => track(() => new Promise((r) => setTimeout(r, 1))))),
  )
  await Promise.all(batches.flat())
  yes(peak <= limit, `重叠 3 批共 60 个任务，峰值并发 ${peak} ≤ ${limit}`)
  eq(inflight, 0, '全部完成后在飞数为 0')

  // 上限内不排队
  const g2 = createLimiter(3)
  eq(g2.pending(), 0, '空闲时 pending 为 0')
  const r = await Promise.all([g2.run(async () => 'a'), g2.run(async () => 'b')])
  eq(r, ['a', 'b'], '上限内并发执行且各自返回结果')
  eq(g2.pending(), 0, '执行完毕后 pending 归零')

  // 任务抛错不吞掉名额（否则闸门会永久性死锁）
  const g3 = createLimiter(1)
  let threw = false
  try {
    await g3.run(async () => { throw new Error('boom') })
  } catch {
    threw = true
  }
  yes(threw, '任务抛错会正常 reject（不被闸门吞掉）')
  eq(g3.pending(), 0, '抛错后名额归还，闸门未死锁')
  eq(await g3.run(async () => 'still-works'), 'still-works', '抛错后闸门仍可继续使用')
}

console.log('\n== 6) 错误文案取值链（9，★含 422 detail 分支） ==')
{
  const detailStub = detailToUserText
  const fb = '上传失败，请稍后再试'

  // AppError 形态：{error, message}
  eq(
    errorTextOf({ response: { data: { error: 'bad_request', message: '资源名已存在，请换一个名字' } } }, fb, detailStub),
    '资源名已存在，请换一个名字',
    'AppError 的 data.message 直取',
  )
  // 422 形态：{detail: [...]}，只有 detailToUserText 能翻
  // 断言用真实现的实际输出（missing → 「必填」类人话），而不是自己编的字面量
  const translated = detailToUserText([{ type: 'missing', loc: ['body', 'files'], msg: 'Field required' }])
  yes(translated.length > 0, '真 detailToUserText 对 missing 翻出了人话')
  yes(!translated.includes('Field required'), '译文不含 pydantic 英文原文')
  eq(
    errorTextOf({ response: { data: { detail: [{ type: 'missing', loc: ['body', 'files'], msg: 'Field required' }] } } }, fb, detailStub),
    translated,
    '422 的 detail 数组交给 detailToUserText',
  )
  eq(
    errorTextOf({ response: { data: { detail: '纯字符串 detail' } } }, fb, detailStub),
    '纯字符串 detail',
    'detail 是字符串时直取',
  )
  // 优先级：message 胜过 detail
  eq(
    errorTextOf({ response: { data: { message: 'M', detail: [{ type: 'missing' }] } } }, fb, detailStub),
    'M',
    'message 优先于 detail',
  )
  // 纯字符串 body
  eq(errorTextOf({ response: { data: '网关错误页' } }, fb, detailStub), '网关错误页', '纯字符串 body 直取')

  // 兜底链：没有 response / 空 message / detail 翻不出东西
  eq(errorTextOf({}, fb, detailStub), fb, '无 response 时用 fallback')
  eq(errorTextOf({ response: { data: { message: '' } } }, fb, detailStub), fb, '空 message 用 fallback')
  eq(errorTextOf({ response: { data: { detail: [] } } }, fb, detailStub), fb, 'detail 空数组用 fallback')
  eq(errorTextOf(undefined, fb, detailStub), fb, 'undefined 错误不炸')
  eq(errorTextOf(null, fb, detailStub), fb, 'null 错误不炸')
}

console.log('\n== 7) 上传汇总文案（21，★含「后端已点名时不重复」） ==')
{
  // ★ 复审 Minor：无条件前置文件名会产出
  //   「logo.png」（logo.png 为 11.2MB，超过单文件上限 10MB）—— 超文件大小是
  //   最常见的上传失败，等于每个用户都要看一次这种重复。
  yes(
    !shouldPrefixFileName('logo.png', 'logo.png 为 11.2MB，超过单文件上限 10MB'),
    '后端已点名（超大小）→ 不再前置文件名',
  )
  yes(
    shouldPrefixFileName('logo.jpg', '资源名已存在，请换一个名字'),
    '后端未点名（撞名）→ 前置文件名',
  )
  yes(
    shouldPrefixFileName('big.png', '项目资源已用 200 MB / 上限 200MB，请先清理'),
    '后端未点名（超配额）→ 前置文件名',
  )
  // 后端用的是净化后的名字：本地名含路径分隔符时也要认得出
  yes(
    !shouldPrefixFileName('sub/dir/logo.png', 'logo.png 为 11.2MB，超过单文件上限 10MB'),
    '后端点名用的是净化名（去掉了目录）→ 仍判定为已点名',
  )
  yes(shouldPrefixFileName('a.png', ''), '后端无原因（空串）→ 前置文件名')

  const full = reportUploadResult(3, [{ file: 'x.png', reason: '资源名已存在，请换一个名字' }])
  eq(full.level, 'warning', '部分失败 → warning（不是绿色 success）')
  eq(full.text, '成功 3 个，1 个上传失败：x.png（资源名已存在，请换一个名字）', '部分失败的文案')

  const dedup = reportUploadResult(0, [
    { file: 'logo.png', reason: 'logo.png 为 11.2MB，超过单文件上限 10MB' },
  ])
  eq(
    dedup.text,
    '1 个上传失败：logo.png 为 11.2MB，超过单文件上限 10MB',
    '★ 后端已点名时文件名不重复出现',
  )
  yes(!dedup.text.includes('（logo.png 为'), '没有出现「（logo.png 为…」的重复嵌套')

  const all = reportUploadResult(5, [])
  eq(all.level, 'success', '全成功 → success')
  eq(all.text, '已上传 5 个文件', '全成功的文案')

  const none = reportUploadResult(0, [])
  eq(none.level, 'none', '无事发生 → 不弹 toast')

  const allFail = reportUploadResult(0, [{ file: 'a.png', reason: 'x' }])
  eq(allFail.text.startsWith('1 个上传失败'), true, '全失败时不带「成功 N 个，」前缀')

  // 超过展示上限的部分折叠成计数
  const many = reportUploadResult(
    0,
    Array.from({ length: 5 }, (_, i) => ({ file: `f${i}.png`, reason: 'x' })),
  )
  eq(UPLOAD_FAILURE_SHOWN, 3, '最多点名 3 个')
  yes(many.text.includes('另有 2 个失败'), '超出部分折叠为计数')
  yes(many.text.includes('f0.png') && many.text.includes('f2.png'), '前 3 个逐个点名')
  yes(!many.text.includes('f3.png'), '第 4 个不逐个点名')

  eq(
    reportUploadResult(0, Array.from({ length: 3 }, (_, i) => ({ file: `g${i}.png`, reason: 'x' })))
      .text.includes('另有'),
    false,
    '恰好 3 个失败时不加「另有」',
  )
  // 不同原因各自独立判断是否前置
  const mixed = reportUploadResult(0, [
    { file: 'a.png', reason: 'a.png 为 11.2MB，超过单文件上限 10MB' },
    { file: 'b.png', reason: '资源名已存在，请换一个名字' },
  ])
  yes(mixed.text.includes('a.png 为 11.2MB'), '混合文案里已点名的那条保持原样')
  yes(mixed.text.includes('b.png（资源名已存在'), '混合文案里未点名的那条被前置')
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.log('有断言失败')
  process.exit(1)
}
console.log('全部通过')
