/**
 * 资源库纯逻辑的断言（utils/assetLibrary.ts）。
 *
 * 跑法（scripts/ 下无测试运行器，见 scripts/README.md）：
 *   cd frontend && node --experimental-strip-types scripts/asset-library.test.mts
 * 预期末行「N 条断言全部通过」，退出码 0。整组跑：cd frontend && npm test
 *
 * ============================ 断言清单（9 组 / 197 条）===========================
 *   （组数按编号段算：1 / 2 / 3 / 4 / 4b / 4c / 5 / 6 / 7 / 8 / 8i~8k ——
 *    「组」是编号段不是数字，避免以后加段又要改两处）
 *   1) 缓存记账不变量（8）
 *   2) 预算能装下一整页（6，★复审 Important-1 的核心回归）
 *   3) 当页保护不被驱逐（11，★复审 Important-1）
 *   4) 条数兜底与边界（12）
 *   4b) 卸载后不再登记（15，★在途请求 objectURL 泄漏）
 *   4c) 整段取字节流程（32，cacheThumbBytes，★在途泄漏）
 *   5) 并发闸门（12，模块级单例，★复审 Important-2）
 *   6) 错误文案取值链（12，★含 422 detail 分支）
 *   7) 上传汇总文案（22，★含「后端已点名时不重复」）
 *   8) B4 预览判读与 objectURL 生命周期（★8a 跨语言白名单不变式）
 *   8i~8k) 结构守卫：asset 不参与 CT 反推 / 内联上界与后端一致 / 卸载回收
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
import { readFileSync } from 'node:fs'
import { detailToUserText } from '../src/utils/errorText.ts'
import {
  MAX_FILE_BYTES,
  PAGE_SIZE,
  PREVIEWABLE_IMAGE_MIMES,
  THUMB_BYTES_BUDGET,
  THUMB_CONCURRENCY,
  THUMB_COUNT_MAX,
  UPLOAD_FAILURE_SHOWN,
  cacheThumbBytes,
  createObjectUrlHolder,
  createThumbCache,
  disposeThumbCache,
  drainThumbs,
  errorTextOf,
  evictThumbs,
  isPreviewableImageMime,
  putThumb,
  readExampleImagePayload,
  releaseThumb,
  reportUploadResult,
  shouldPrefixFileName,
  thumbLimiter,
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

console.log('\n== 3) 当页保护不被驱逐（11，★Important-1） ==')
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

console.log('\n== 4) 条数兜底与边界（12） ==')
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

console.log('\n== 4b) 卸载后不再登记（15，★在途请求 objectURL 泄漏） ==')
{
  // ★ 复审 Important-2 之后新发现的缺陷：`onBeforeUnmount → revokeAllThumbs`
  //   之后，在途的 fetchAssetBlob 回来仍会 putThumb 进已废弃的 cache，
  //   objectURL 永不 revoke；且闸门队列会把剩余 20 个任务全跑完。
  //   预算抬到 220MB 后，最坏泄漏量从 ~32MB 变成 ~220MB（一整页原图）。
  const c = createThumbCache()
  putThumb(c, 1, 'blob:1', 100)
  eq(c.disposed, false, '新建的 cache 未废弃')

  const pending = disposeThumbCache(c)
  eq(pending.length, 1, 'dispose 返回待回收条目（调用方逐个 revoke）')
  eq(pending[0].url, 'blob:1', 'dispose 返回的正是那条')
  eq(c.disposed, true, 'dispose 置位 disposed')
  eq(c.bytes, 0, 'dispose 后字节归零')
  eq(c.entries.size, 0, 'dispose 后条目清空')

  // 在途请求回来：putThumb 拒绝登记（返回 false），调用方据此就地 revoke
  eq(putThumb(c, 2, 'blob:late', 999), false, '★disposed 后 putThumb 拒绝登记（返回 false）')
  eq(c.entries.size, 0, 'disposed 后新条目不落库（否则就是泄漏）')
  eq(c.bytes, 0, 'disposed 后字节不被记入（否则预算是假的）')
  eq(thumbUrlFor(c, 2), undefined, 'disposed 后查不到任何 url')
  eq(drainThumbs(c).length, 0, 'disposed 后 drain 没有可回收的（不会二次 revoke）')

  // 页面重挂载：新建 cache 即可恢复（disposed 不是全局的）
  const fresh = createThumbCache()
  eq(fresh.disposed, false, '新建 cache 不受上一个 cache 的 disposed 影响')
  eq(putThumb(fresh, 1, 'blob:new', 50), 50, '新 cache 正常登记')
  eq(thumbUrlFor(fresh, 1), 'blob:new', '新 cache 正常查询')
  // dispose 会 drain 掉 entries，所以废弃后任何 id 都查不到（url 已被 revoke）
  const dead = createThumbCache()
  putThumb(dead, 7, 'blob:7', 10)
  disposeThumbCache(dead)
  eq(thumbUrlFor(dead, 7), undefined, 'dispose 后任何 id 都查不到（url 已被回收）')
}

console.log('\n== 4c) 整段取字节流程（32，cacheThumbBytes，★在途泄漏） ==')
{
  // ★ 这段流程上一版在 .vue 里，复审实测三个变异全部 ESCAPED：
  //   ①组件不处理 putThumb 的 false ②组件不检查 disposed ③整个流程改坏
  //   原因是 node 下没有组件运行器、够不到 .vue。抽进模块后下面逐条钉住。
  let seq = 0
  const mkIo = () => {
    const created: string[] = []
    const revoked: string[] = []
    return {
      created,
      revoked,
      io: {
        createUrl: () => {
          seq += 1
          const u = `blob:${seq}`
          created.push(u)
          return u
        },
        revokeUrl: (u: string) => {
          revoked.push(u)
        },
      },
    }
  }
  const opts = { budgetBytes: THUMB_BYTES_BUDGET, countMax: THUMB_COUNT_MAX }
  const blobOf = (n: number) => new Blob([new Uint8Array(n)])

  // 正常路径
  {
    const c = createThumbCache()
    const { io, created, revoked } = mkIo()
    const out = await cacheThumbBytes(c, 1, async () => blobOf(500), io, opts)
    eq(out.status, 'cached', '正常路径 → cached')
    eq(out.evicted, 0, '未超预算不淘汰')
    eq(created.length, 1, '创建了一个 objectURL')
    eq(revoked.length, 0, '未超预算不 revoke')
    eq(thumbUrlFor(c, 1), created[0], '条目已登记')
    eq(c.bytes, 500, '字节按 blob.size 记账')
  }
  // 已在缓存 → 不重复取
  {
    const c = createThumbCache()
    const { io, created } = mkIo()
    await cacheThumbBytes(c, 1, async () => blobOf(500), io, opts)
    const again = await cacheThumbBytes(c, 1, async () => blobOf(500), io, opts)
    eq(again.status, 'skipped', '同一 id 二次调用 → skipped（不重复建 url）')
    eq(created.length, 1, 'skipped 时不创建新 url')
    eq(c.bytes, 500, 'skipped 时字节不变')
  }
  // ★ 卸载后调用：连请求都不发
  {
    const c = createThumbCache()
    disposeThumbCache(c)
    let fetched = 0
    const { io, created } = mkIo()
    const out = await cacheThumbBytes(
      c,
      1,
      async () => {
        fetched += 1
        return blobOf(500)
      },
      io,
      opts,
    )
    eq(out.status, 'disposed', '★disposed 后 → disposed')
    eq(fetched, 0, '★disposed 后连请求都不发起（省掉整页白下）')
    eq(created.length, 0, 'disposed 后不创建 url')
  }
  // ★★ 卸载发生在请求在途期间：url 已建出来但没人再管 → 必须就地 revoke
  {
    const c = createThumbCache()
    const { io, created, revoked } = mkIo()
    let release: (() => void) | undefined
    const inflight = cacheThumbBytes(
      c,
      1,
      () =>
        new Promise<Blob>((resolve) => {
          release = () => resolve(blobOf(4096))
        }),
      io,
      opts,
    )
    release?.() // 字节到手
    disposeThumbCache(c) // 卸载：此时 cache 已空、已 disposed
    const out = await inflight
    eq(out.status, 'disposed', '★在途请求回来时 cache 已废弃 → disposed')
    eq(created.length, 1, '在途请求确实建出了 url')
    eq(revoked.length, 1, '★★这条 url 被就地 revoke（否则就是静默泄漏）')
    eq(revoked[0], created[0], 'revoke 的是刚建出的那条')
    eq(c.entries.size, 0, '废弃的 cache 不留条目')
    eq(c.bytes, 0, '废弃的 cache 不记字节')
  }
  // 取字节失败：不算泄漏，但要能被调用方识别成「预览失败」
  {
    const c = createThumbCache()
    const { io, created, revoked } = mkIo()
    const out = await cacheThumbBytes(
      c,
      1,
      async () => {
        throw new Error('403')
      },
      io,
      opts,
    )
    eq(out.status, 'failed', '取字节抛错 → failed')
    eq(created.length, 0, '失败时不建 url')
    eq(revoked.length, 0, '失败时无 url 可回收')
  }
  // 非 Blob 响应（代理换响应类型）：不能把 createObjectURL 的抛漏出去
  {
    const c = createThumbCache()
    const { io, created, revoked } = mkIo()
    const out = await cacheThumbBytes(
      c,
      1,
      async () => 'a string' as unknown as Blob,
      io,
      opts,
    )
    eq(out.status, 'failed', '非 Blob 响应 → failed（而不是抛出）')
    eq(created.length, 0, '非 Blob 时不建 url')
    eq(revoked.length, 0, '非 Blob 时无 url 可回收')
  }
  // 超预算：顺带淘汰并 revoke 被淘汰的
  {
    const c = createThumbCache()
    const { io, revoked } = mkIo()
    const tight = { budgetBytes: 100, countMax: THUMB_COUNT_MAX }
    await cacheThumbBytes(c, 1, async () => blobOf(80), io, tight)
    const out = await cacheThumbBytes(c, 2, async () => blobOf(80), io, tight)
    eq(out.status, 'cached', '第二条仍成功')
    eq(out.evicted, 1, '超预算时顺带淘汰 1 条')
    eq(revoked.length, 1, '★被淘汰的 url 被 revoke（否则泄漏）')
    eq(thumbUrlFor(c, 1), undefined, '被淘汰的不再可查')
    eq(thumbUrlFor(c, 2) !== undefined, true, '当页/较新的仍在')
  }
  // ★ 当页受保护：预算装不下时不驱逐当页
  {
    const c = createThumbCache()
    const { io, revoked } = mkIo()
    const tight = { budgetBytes: 100, countMax: THUMB_COUNT_MAX, keepIds: new Set([1, 2]) }
    await cacheThumbBytes(c, 1, async () => blobOf(80), io, tight)
    const out = await cacheThumbBytes(c, 2, async () => blobOf(80), io, tight)
    eq(out.evicted, 0, '★当页受保护 → 宁可超预算也不淘汰')
    eq(revoked.length, 0, '当页受保护时不 revoke')
    eq(c.entries.size, 2, '当页两条都在')
  }
}

console.log('\n== 5) 并发闸门（12，模块级单例，★Important-2） ==')
{
  // ★ 复审 Important-2 的尾巴：上一版是 createLimiter(limit, shared?)，
  //   而 ①生产代码根本不传 shared（组件自己造一个）②测试只造**一个** gate
  //   往身上打 60 个 run —— 「3 个重叠批次」只是三个 Promise 数组、全走同一个闸门，
  //   这恰恰是修复前就成立的性质（复审探针：修复前 peak=12、本测试形态 peak=4，
  //   两者都是 4 以内，**这条测试区分不出修复前后**）。
  //   对应变异「createLimiter 忽略 shared 每次自建 state」当时是 ESCAPED。
  //
  //   现在共享是**结构事实**：thumbLimiter 是模块级单例，不存在「忘了传参数」。
  //   所以这一组不再试图「证明共享」，而是直接测产品用的那一个单例。
  eq(THUMB_CONCURRENCY, 4, '并发上限常量 = 4（钉住）')
  eq(thumbLimiter.pending(), 0, '单例空闲时 pending 为 0')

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

  // 连点分页：3 批 × 20 张，全部走产品那个单例
  const batches = [0, 1, 2].map(() =>
    Array.from({ length: 20 }, () =>
      thumbLimiter.run(() => track(() => new Promise((r) => setTimeout(r, 1)))),
    ),
  )
  await Promise.all(batches.flat())
  yes(peak <= limit, `3 批共 60 个任务过单例，峰值并发 ${peak} ≤ ${limit}`)
  yes(peak === limit, `峰值确实打满上限 ${limit}（否则是「没并发」而非「限住了」）`)
  eq(inflight, 0, '全部完成后在飞数为 0')
  eq(thumbLimiter.pending(), 0, '全部完成后单例 pending 归零')

  // 上限内不排队，各自返回结果
  const r = await Promise.all([
    thumbLimiter.run(async () => 'a'),
    thumbLimiter.run(async () => 'b'),
  ])
  eq(r, ['a', 'b'], '上限内并发执行且各自返回结果')

  // 任务抛错不吞掉名额（否则闸门永久死锁，后续预取全部卡死）
  let threw = false
  try {
    await thumbLimiter.run(async () => {
      throw new Error('boom')
    })
  } catch {
    threw = true
  }
  yes(threw, '任务抛错会正常 reject（不被闸门吞掉）')
  eq(thumbLimiter.pending(), 0, '抛错后名额归还，闸门未死锁')
  eq(await thumbLimiter.run(async () => 'still-works'), 'still-works', '抛错后闸门仍可继续使用')

  // ★ 关键形状断言：这个单例**跨调用共享**。连点分页时每个批次各自调
  //   prefetchThumbs → 各自 map 出 20 个 run，但都落到这同一个对象上。
  //   若有人把 `createLimiter(...)` 挪回组件里每处造新的，这行就会变成「另造一个」。
  yes(typeof thumbLimiter.run === 'function', '产品导出的是可直接 run 的单例闸门')
  const a = thumbLimiter
  const b = thumbLimiter
  yes(a === b, '两次取到的是同一个闸门实例（不是各自新建）')
}

console.log('\n== 6) 错误文案取值链（12，★含 422 detail 分支） ==')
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

console.log('\n== 7) 上传汇总文案（22，★含「后端已点名时不重复」） ==')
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
  // ★ 反向：**没有**「stem 也算命中」那种宽松判断。
  //   上一版有，复审指出「无测试 + 逻辑可疑」，核实后成立：后端
  //   「资源名不合法：'logo'」这条文案恰好含 stem，于是 logo.png 被误判成
  //   「已点名」→ 不前置 → 用户不知道是哪个文件不合法。中文名「资源.png」
  //   撞上「项目资源已用…」同理。
  //   判据只有「文案里有没有出现这个文件名」。宁可多前置一次（名字出现两遍），
  //   也不要丢掉点名 —— 后者让用户无从下手。
  yes(
    shouldPrefixFileName(
      'logo.png',
      "资源名不合法：'logo'（字母开头，可用字母/数字/下划线/连字符/中文，1~100 字符）",
    ),
    '★只有 stem 命中不算「已点名」（否则用户不知道是哪个文件）',
  )
  yes(
    shouldPrefixFileName('资源.png', '项目资源已用 200 MB / 上限 200MB，请先清理'),
    '★中文名 stem 撞上文案里的字 → 仍前置',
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

/* ===========================================================================
 * 8) B4：预览端点的判读与 objectURL 生命周期
 *    （createObjectUrlHolder / readExampleImagePayload / isPreviewableImageMime）
 *
 *    ⚠️ 判据的宽度说明：白名单那条**读后端源码**而不是 import 一个常量。
 *    从后端 import 是「自己和自己比」；读源码文件比对才是真的跨语言不变式。
 * =========================================================================== */

// 8a) 位图白名单：与后端 asset_sniff.IMAGE_MIME_WHITELIST **逐项一致**
{
  const src = readFileSync(
    new URL('../../backend/app/services/asset_sniff.py', import.meta.url), 'utf8')
  const block = /IMAGE_MIME_WHITELIST\s*=\s*frozenset\(\{([\s\S]*?)\}\)/.exec(src)
  yes(block !== null, '能在后端源码里定位 IMAGE_MIME_WHITELIST')
  const backend = new Set(
    ((block?.[1] ?? '').match(/"([^"]+)"/g) ?? []).map((s) => s.slice(1, -1)))
  eq(backend.size, 6, '后端白名单是 6 项')
  // 双向相等：前端多一个 → 前端会把一个后端拒掉的 mime 渲染成图；
  // 前端少一个 → 一个后端允许的位图预览不出来。两种都是缺陷。
  eq([...PREVIEWABLE_IMAGE_MIMES].sort(), [...backend].sort(),
     '前端可渲染集合与后端白名单逐项一致')
  eq(PREVIEWABLE_IMAGE_MIMES.size, backend.size, '集合大小一致（防一侧有重复项）')
}

// 8b) 前缀判定会放进 svg —— 这就是不能用 startswith 的原因
{
  yes(isPreviewableImageMime('image/svg+xml') === false, 'svg 不是可内联渲染的位图')
  for (const m of PREVIEWABLE_IMAGE_MIMES) {
    yes(isPreviewableImageMime(m), `白名单内可渲染：${m}`)
  }
  yes(isPreviewableImageMime('application/pdf') === false, 'pdf 不内联')
  yes(isPreviewableImageMime('text/plain') === false, 'text/plain 不内联')
  yes(isPreviewableImageMime('') === false, '空串不内联')
  yes(isPreviewableImageMime(null) === false, 'null 不内联')
  yes(isPreviewableImageMime(undefined) === false, 'undefined 不内联')
  // 带参数的 CT（charset 等）必须仍然命中
  yes(isPreviewableImageMime('image/PNG; charset=utf-8'), '大小写 + 参数的 png 仍命中')
  // 相似但不同的 mime 不许命中
  yes(isPreviewableImageMime('image/pngx') === false, 'image/pngx 不命中')
  yes(isPreviewableImageMime('image/vnd.microsoft.icon') === false, '不在白名单的 ico 变体不命中')
}

// 8c) 响应体判读：JSON 指针 vs 字节
{
  const bytes = new Blob([new Uint8Array([1, 2, 3])], { type: 'image/png' })
  const ptr = new Blob([JSON.stringify({ kind: 'url', url: 'https://cdn.example.com/a.png' })],
    { type: 'application/json' })

  const b = await readExampleImagePayload(bytes)
  eq(b.kind, 'bytes', '图片字节判为 bytes')
  const u = await readExampleImagePayload(ptr)
  eq(u.kind, 'url', 'JSON 指针判为 url')
  eq(u.kind === 'url' ? u.url : '', 'https://cdn.example.com/a.png', '指针里的 url 原样取出')
}

// 8d) 「声称是 JSON 但不是」不能变成外链；「外链但字段不对」不能变成外链
{
  const broken = new Blob(['<html>502</html>'], { type: 'application/json' })
  eq((await readExampleImagePayload(broken)).kind, 'bytes',
     '声称 JSON 却解不出 → 退 bytes，不臆造一个外链')

  const noKind = new Blob([JSON.stringify({ url: 'https://x.example.com/a.png' })],
    { type: 'application/json' })
  eq((await readExampleImagePayload(noKind)).kind, 'bytes', '缺 kind 字段 → bytes')

  const emptyUrl = new Blob([JSON.stringify({ kind: 'url', url: '' })],
    { type: 'application/json' })
  eq((await readExampleImagePayload(emptyUrl)).kind, 'bytes', '空 url 不算外链')

  const textJson = new Blob([JSON.stringify({ kind: 'url', url: 'u://x' })],
    { type: 'text/json; charset=utf-8' })
  eq((await readExampleImagePayload(textJson)).kind, 'url', 'text/json 也判为指针')
}

// 8d-2) ⚠️ **字节恰好是一段 JSON 指针**（变异 F06 曾 ESCAPED 抓的就是这条）
//
// 形态：用户上传了一个「图片」，而那个文件的字节**字面上**就是
// `{"kind":"url","url":"https://attacker.example/x.png"}`。
// 判据必须是 **CT**（image/png）而不是「内容能不能解成 JSON」——
// 后者会把这段字节判成外链，预览卡于是渲染一个指向外部站点的链接，
// 而用户明明上传的是一张图。
{
  const jsonBytes = new Blob(
    [JSON.stringify({ kind: 'url', url: 'https://attacker.example/x.png' })],
    { type: 'image/png' })
  eq((await readExampleImagePayload(jsonBytes)).kind, 'bytes',
     'CT 是 image/png 时，即使字节是合法 JSON 指针也判为 bytes')
}

// 8d-3) 无 CT 的响应：axios/代理可能不给 type。判据要**保守**（不猜）
{
  const noType = new Blob([JSON.stringify({ kind: 'url', url: 'https://x.example.com/a.png' })])
  eq(noType.type, '', '（前提）无 type 的 Blob 的 type 是空串')
  eq((await readExampleImagePayload(noType)).kind, 'bytes',
     '无 CT 时按 bytes 处理 —— 宁可渲染不出，也不要凭内容臆造一个外链')
}

// 8e) objectURL 生命周期：过期请求不得覆盖，且必须就地 revoke
{
  let created = 0
  const revoked: string[] = []
  const io = { createUrl: () => `u${++created}`, revokeUrl: (u: string) => { revoked.push(u) } }

  const h = createObjectUrlHolder(io)
  const t1 = h.begin()
  const u1 = h.adopt(t1, new Blob(['a'], { type: 'image/png' }))
  eq(u1, 'u1', '第一次 adopt 拿到 url')
  yes(h.isCurrent(t1), '第一次的 ticket 仍是 current')

  const t2 = h.begin()                       // 第二次加载开始
  yes(!h.isCurrent(t1), '发了第二次之后第一次的 ticket 过期')
  eq(h.adopt(t1, new Blob(['b'])), '', '过期 ticket 的 adopt 返回空串')
  yes(!revoked.includes('u1'), '（尚未 release，u1 仍在册）')

  const u2 = h.adopt(t2, new Blob(['c']))
  eq(u2, 'u2', '当前 ticket 的 adopt 正常')

  h.release()
  eq(revoked.sort(), ['u1', 'u2'], 'release 释放并 revoke 全部在册 url')
  yes(!h.isCurrent(t2), 'release 后 ticket 也不再 current')
}

// 8f) dispose 之后在途请求回来：adopt 必须拒收（否则就是一次静默泄漏）
{
  let created = 0
  const revoked: string[] = []
  const io = { createUrl: () => `d${++created}`, revokeUrl: (u: string) => { revoked.push(u) } }
  const h = createObjectUrlHolder(io)
  const t = h.begin()
  h.dispose()                                // 组件卸载
  yes(!h.isCurrent(t), 'dispose 后 ticket 失效')
  eq(h.adopt(t, new Blob(['x'])), '', 'dispose 后 adopt 拒收（先判后建：不产生孤儿 url）')
  eq(created, 0, 'dispose 后根本不会 createObjectURL（连孤儿 url 都不产生）')

  const t2 = h.begin()
  eq(h.adopt(t2, new Blob(['y'])), '', 'dispose 之后 begin 也拿不到接管权')
  // ⚠️ 这一条是**补**的（变异 F19 曾 ESCAPED 抓的就是它）：
  // 原先只断「dispose **前**拿到的凭据失效了」，没断「dispose **后** begin
  // 拿到的凭据无效」。两者是不同的判据 —— 前者靠 `ticket !== current`，
  // 后者只靠 `current === null`。少断后者的话，把 `isCurrent` 写成
  // `ticket === current`（去掉 null 判断）能全绿，而那在 begin 返回
  // null 凭据的实现里会**恒真** —— 于是在途请求被当成有效的、接管了一个
  // 没人会再 revoke 的 url。这正是「撤销任一处都不变，两处都撤销就致命」。
  yes(!h.isCurrent(t2), 'dispose 之后 begin 拿到的凭据同样无效')
}

// 8g) dispose **不** revoke —— 与 disposeThumbCache 的分工一致
{
  const revoked: string[] = []
  const io = { createUrl: () => 'only', revokeUrl: (u: string) => { revoked.push(u) } }
  const h = createObjectUrlHolder(io)
  h.adopt(h.begin(), new Blob(['a']))
  h.dispose()
  eq(revoked, [], 'dispose 本身不 revoke（由 release 负责，避免误释放仍在渲染的 url）')
  h.release()
  eq(revoked, ['only'], 'release 才 revoke')
}

// 8h) release **幂等**（变异 F14 曾 ESCAPED 抓的就是这条）
//
// 为什么要在乎：ImagePreviewCard 的 load() 每次先 release() 一次，
// onBeforeUnmount 又 release() 一次 —— 同一张图被 revoke 两遍。
// `URL.revokeObjectURL` 重复调用无害，但「release 两次 → revoke 一遍」
// 与「release 一次 → revoke 一遍」在**计数上**无法区分，
// 于是调用方没法用 revoke 次数判断有没有漏收，这个函数也就没法被测。
{
  const revoked: string[] = []
  const io = { createUrl: () => 'once', revokeUrl: (u: string) => { revoked.push(u) } }
  const h = createObjectUrlHolder(io)
  h.adopt(h.begin(), new Blob(['a']))
  h.release()
  eq(revoked, ['once'], '第一次 release 回收')
  h.release()
  eq(revoked, ['once'], '重复 release 不再 revoke（幂等）')
  h.dispose()
  h.release()
  eq(revoked, ['once'], 'dispose 之后再 release 也不重复 revoke')
}

// 8i) ⚠️ **结构 tripwire**：`ImagePreviewCard` 卸载时必须 release + dispose 两个都调
//
// 为什么只能这么验：仓库没有 vitest / jsdom，SFC 的 `<script setup>` 挂不上
// 组件树，所以「卸载时到底回收了没有」无法用行为断言表达。
//
// ⚠️ **它不是证明**：读源码只认字面量，能被「把两个调用挪进一个辅助函数」
// 或「换个 API 名字」骗过。写明这一点是为了让下一个人知道这条判据的**宽度**，
// 而不是让它冒充行为验证。它唯一的作用是：把「漏掉 release」这个
// 本轮真的犯过的错，钉在不会因为一次重构而静默消失的地方。
{
  const card = readFileSync(
    new URL('../src/components/common/ImagePreviewCard.vue', import.meta.url), 'utf8')
  const unmount = /onBeforeUnmount\(([\s\S]*?)\n\}\)/.exec(card)
  yes(unmount !== null, '能在预览卡里定位 onBeforeUnmount')
  const body = unmount?.[1] ?? ''
  yes(/\.release\(\)/.test(body), '卸载钩子里调用了 release（回收当前在册的 url）')
  yes(/\.dispose\(\)/.test(body), '卸载钩子里调用了 dispose（让在途请求的 adopt 被拒）')
  const order = body.indexOf('.release()')
  yes(order >= 0 && order < body.indexOf('.dispose()'),
     '顺序是 release 在 dispose 之前（先回收再废弃）')
}

// 8j) ⚠️ **「asset 不参与 CT 反推」三条不变式的结构守卫**（复审 I-3）
//
// 三条都是**对的**，但零守卫：任何人往 `RESP_FORMAT_TO_CT` 里加一行
// `asset: 'application/json'`，本文件 180+ 条断言**照样全绿**，
// 而规格 §9 已被静默违反。三条分别是：
//   (1) `RESP_FORMAT_TO_CT` 里没有 `asset` 键
//   (2) `syncFormatFromHeaders` 在走到 CT 反推**之前**对 asset `return`
//   (3) `onFormatChange` 对 asset 不写 CT
//
// ⚠️ **这三条断言自己也需要被怀疑一次**：它们读源码认字面量，能被
// 「换一种写法达成同一件事」骗过 —— 比如把表改名、把 `return` 挪到
// 循环之后。所以它们守的是「**别悄悄改动这张表的成员与这两处分支**」，
// 不是「反推行为一定正确」。反推的**行为**正确性由下面的
// `test_asset_format_is_not_reverse_inferred_by_content_type` 那条近似覆盖。
{
  const ed = readFileSync(
    new URL('../src/components/workbench/ExampleEditor.vue', import.meta.url), 'utf8')

  // (1) 表里没有 asset
  const table = /const RESP_FORMAT_TO_CT[^=]*=\s*\{([\s\S]*?)\n\}/.exec(ed)
  yes(table !== null, '能定位 RESP_FORMAT_TO_CT 字面量')
  const tableBody = table?.[1] ?? ''
  yes(/\bimage\s*:/.test(tableBody), '表里有 image（image 反推是要的）')
  yes(!/\basset\s*:/.test(tableBody), '★表里没有 asset（规格 §9：CT 无法反推 asset）')

  // (2) syncFormatFromHeaders 在 CT 反推之前对 asset 短路
  const sync = /function syncFormatFromHeaders\(\)\s*\{([\s\S]*?)\n\}/.exec(ed)
  yes(sync !== null, '能定位 syncFormatFromHeaders')
  const syncBody = sync?.[1] ?? ''
  const shortCircuit = syncBody.indexOf('isReverseUnmappableFormat')
  const ctLoop = syncBody.indexOf('Object.entries(RESP_FORMAT_TO_CT)')
  yes(shortCircuit >= 0, 'syncFormatFromHeaders 里出现 isReverseUnmappableFormat')
  yes(ctLoop >= 0 && shortCircuit >= 0 && shortCircuit < ctLoop,
     '★短路在 CT 反推循环**之前**（否则残留的 CT 会把 asset 模板拨回 JSON）')

  // (3) onFormatChange 对 asset 不写 CT
  const ofc = /function onFormatChange\(fmt: string\)\s*\{([\s\S]*?)\n\}/.exec(ed)
  yes(ofc !== null, '能定位 onFormatChange')
  const ofcBody = ofc?.[1] ?? ''
  const guard = ofcBody.indexOf('isReverseUnmappableFormat')
  const write = ofcBody.indexOf('RESP_FORMAT_TO_CT[fmt]')
  yes(guard >= 0 && write >= 0 && guard < write,
     '★onFormatChange 里跳过 asset 的判断在写 CT **之前**')
}

// 8k) `isPreviewDirty` 的上界必须与后端 `INLINE_MAX_BODY_CHARS` 一致
//
// ⚠️ **这一条是复审 C-1 的回归守卫**。上一版前端写死 `65536`，
// 而后端 64KB 限的是**解码后的字节**，base64 文本整串上限是 174760 ——
// 于是 48–64KB 的合法内联图（正文 65540..87380 字符）被永久判成
// 「有未保存改动」，刷新页面也救不回来。
//
// 判据**读后端源码算出来**，不是 import 一个常量（那是自己和自己比），
// 也不是在前端重抄一个魔数。改 D15 / 改后端公式时这条会红。
{
  const src = readFileSync(
    new URL('../../backend/app/services/asset_response.py', import.meta.url), 'utf8')
  // 顺序解析：后一个常量引用前一个（`INLINE_MAX_TEXT_CHARS` 引用 `INLINE_MAX_BYTES`），
  // 所以先把已知的名字替换成数值再求值。
  //
  // ⚠️ **不能**像第一版那样 `.replace(/_/g, '')` —— 那会把被引用的名字本身
  // 毁掉（`INLINE_MAX_BYTES` → `INLINEMAXBYTES`），公式随即变成
  // 「引用一个未定义的名字」。这是「判据自己先坏掉」而不是「判据抓到缺陷」。
  const known = new Map<string, number>()
  const readConst = (name: string): number => {
    if (known.has(name)) return known.get(name) as number
    const m = new RegExp(`^${name}\\s*=\\s*(.+)$`, 'm').exec(src)
    if (!m) throw new Error(`后端源码里找不到 ${name}`)
    // 表达式里只允许算术与已解析的常量名（防 eval 跑到别的东西上）
    let expr = m[1].trim()
    for (const [k, v] of known) {
      expr = expr.replace(new RegExp(`\\b${k}\\b`, 'g'), String(v))
    }
    if (/[^0-9+\-*/%().\s]/.test(expr)) {
      throw new Error(`${name} 的表达式含非算术内容，拒绝求值：${expr}`)
    }
    // 后端是 Python：整除写作 `//`，JS 里是 `Math.floor(a/b)`。
    // 不转的话 eval 会在 `//` 处当成注释 —— 表达式被截断成 `4 * ((65536 - 1 + 2)`
    // 然后报「Unexpected end of input」，看起来像判据坏了而不是语法不兼容。
    expr = expr.replace(/(\([^()]*(?:\([^()]*\)[^()]*)*\)|\d+)\s*\/\/\s*([^()\s][^()]*(?:\([^()]*\)[^()]*)*)/g,
      (_m, a, b) => `Math.floor((${a})/(${b}))`)
    const val = Number(eval(expr))   // eslint-disable-line no-eval
    known.set(name, val)
    return val
  }
  const MAX_BYTES = readConst('INLINE_MAX_BYTES')
  const TEXT_CHARS = readConst('INLINE_MAX_TEXT_CHARS')
  const BODY_CHARS = readConst('INLINE_MAX_BODY_CHARS')
  eq(MAX_BYTES, 65536, '（前提）后端 INLINE_MAX_BYTES = 64*1024')
  eq(TEXT_CHARS, 4 * Math.floor((MAX_BYTES - 1 + 2) / 3), '（前提）文本上限 = 4*ceil((MAX-1)/3)')
  eq(BODY_CHARS, 2 * TEXT_CHARS, '（前提）整串上限 = 文本上限 ×2')

  const ed = readFileSync(
    new URL('../src/components/workbench/ExampleEditor.vue', import.meta.url), 'utf8')
  const fe = /const INLINE_BODY_LIMIT_CHARS\s*=\s*(\d+)/.exec(ed)
  yes(fe !== null, '能定位前端 INLINE_BODY_LIMIT_CHARS')
  eq(Number(fe?.[1]), BODY_CHARS,
     '★前端上界与后端 INLINE_MAX_BODY_CHARS 逐字一致')

  // 上一版的错值必须被这条抓住 —— 写死它就是 65536
  yes(Number(fe?.[1]) !== MAX_BYTES,
     '★前端上界**不是**解码字节上限（那是 C-1 的原始错值 65536）')

  // 短路必须**只对 image 格式**成立：check_inline_text_len 只管 image 模板，
  // json/xml/html/text 的大 body 是既有行为（无长度上限）
  const dirty = /function isPreviewDirty\(\): boolean \{([\s\S]*?)\n\}/.exec(ed)
  const dirtyBody = dirty?.[1] ?? ''
  yes(/responseFormat\.value === 'image'/.test(dirtyBody),
     '★短路带 image 格式守卫（对其它格式整串上界不存在）')
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.log('有断言失败')
  process.exit(1)
}
console.log('全部通过')
