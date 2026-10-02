/**
 * 资源库的纯逻辑：缩略图缓存记账 + 上传失败文案组装。
 *
 * ============================ 改这个文件后必须重跑 ============================
 *   cd frontend && node --experimental-strip-types scripts/asset-library.test.mts
 *   # 或整组一起跑（CI 的 `npm test` 跑的就是这一串）：
 *   cd frontend && npm test
 * ===========================================================================
 *
 * ### 为什么这些函数住在 utils 而不是 SFC 的 `<script setup>` 里
 *
 * 纯函数写在 `.vue` 里 = **结构性地放弃可测性**。仓库没有 vitest/jsdom，
 * 现有测试全是 `node --experimental-strip-types` 直接 import 纯函数（见
 * `scripts/README.md`），这套完全够用 —— 前提是被测的东西得是能 import 的模块。
 *
 * 之前这几段逻辑关在 `AssetLibraryView.vue` 里，于是只能靠「在测试文件里重抄一遍」
 * 来验证，而重抄的副本**恒真**：改坏产品代码，测试照样全绿。已踩过一次
 * （复审实测：把预算改成 512MB / 去掉正则 `i` flag / 把 `slice(0,3)` 改成
 * `slice(0,9)`，12 条自测断言全部照样通过）。
 *
 * 所以规矩是：**能脱离组件独立验证的逻辑，一律放这里，并且测试必须 import 本文件**，
 * 不许在测试里重抄实现。
 *
 * ### 类型写法约束
 * `node --experimental-strip-types` 只做**类型擦除**，不做代码变换，所以：
 * - 可以：interface / type / 泛型 / `as` 断言 / `!` 非空断言
 * - 不可以：enum、namespace、构造器参数属性、`declare` 的运行时含义
 * 详见 `scripts/README.md`。
 *
 * 本文件**刻意零 import**（连 vue 都不引），这样 `node` 能直接加载它。
 *
 * ### 关于「共享」为什么是结构事实而不是测试断言
 *
 * 上一版把跨调用共享做成 `createLimiter(limit, shared?)` 的可选参数，结果：
 * 生产代码**根本不传** `shared`，而测试只造了一个 gate 往身上打 60 个 run ——
 * 「多个批次共享同一个闸门」这件事**测试区分不出修复前后**（复审 Important-2
 * 的尾巴）。一个只为测试存在、且被空用的参数，比没有这个参数更危险：
 * 它让人以为共享已被验证。
 *
 * 所以现在是**模块级单例 `thumbLimiter`**：`.vue` 直接用它、不再自己造。
 * 「共享」变成了结构事实（一个模块只加载一份，只有一个 state），
 * 不需要测试来证明，也不存在「忘了传参数」这种退化路径。
 */

/* ===========================================================================
 * 一、缩略图缓存
 * ========================================================================= */

/** 缓存里的一条：objectURL + 它占的字节 + 归属的资源 id。 */
export interface ThumbEntry {
  url: string
  bytes: number
  id: number
}

/**
 * 缓存本体。`entries` 用 Map 兼作 LRU 序（Map 保持插入序，淘汰从头取）。
 * `bytes` 是累计字节数，与 entries 里的和恒等 —— 任何一条记账路径漏了它，
 * 预算就会失准（表现为「淘汰停不下来」或「永远不淘汰」）。
 */
export interface ThumbCache {
  entries: Map<string, ThumbEntry>
  bytes: number
  /**
   * 已废弃（页面卸载）。置位后 `putThumb` 拒绝登记、`thumbUrlFor` 一律返回
   * undefined —— 在途请求回来不再往一个没人再 revoke 的 cache 里塞 objectURL。
   *
   * 不置这个标志的泄漏量：预算现在是 220MB，所以最坏就是**一整页原图**
   * （审查指出：这正是把预算从 32MB 抬到 220MB 放大的既有缺陷）。
   */
  disposed: boolean
}

/** 单文件字节硬顶。与后端 `system_settings.py` 的 asset_max_file_mb 一致（含 11 不含 12）。 */
export const MAX_FILE_BYTES = 11 * 1024 * 1024

/** 一页条数。与后端 `_PAGE_SIZE` 一致（见 `@/api/assets` 的 PAGE_SIZE）。 */
export const PAGE_SIZE = 20

/**
 * 缓存字节预算。
 *
 * 取「一页最坏体积」= 20 × 11MB = 220MB，是**故意的**：预算必须能装下整整一页，
 * 否则会出现「一页 20 张里只有最后 2 张出图」—— 插入序淘汰会把同页先到的挤掉，
 * 而这个页面的核心功能就是预览（复审 Important-1）。
 *
 * 这不是「内存随便花」：220MB 是**单页最坏**而非稳态占用。真实项目里一张图
 * 远小于 11MB（默认单文件上限 10MB 是硬顶，多数图片几百 KB ~ 几 MB），
 * 220MB 预算能留住好几页，翻页基本不重下。
 */
export const THUMB_BYTES_BUDGET = PAGE_SIZE * MAX_FILE_BYTES

/** 条数兜底：应对「海量小图」——字节没满但条数疯涨。 */
export const THUMB_COUNT_MAX = 200

export function createThumbCache(): ThumbCache {
  return { entries: new Map(), bytes: 0, disposed: false }
}

/**
 * 标记 cache 已废弃并返回全部待回收条目（调用方逐个 revoke）。
 *
 * 必须在页面卸载时调用：在途 `fetchAssetBlob` 回来后还会调 `putThumb`，
 * 而那时已经没人会再 revoke 一次 —— objectURL 就此泄漏。
 */
export function disposeThumbCache(cache: ThumbCache): ThumbEntry[] {
  cache.disposed = true
  return drainThumbs(cache)
}

/**
 * 存入一条并返回当前累计字节。**调用方负责随后调 `evictThumbs`。**
 *
 * 已废弃时返回 `false`（`boolean`）而不是数字 —— 调用方据此知道「没登记」，
 * 可以直接 revoke 手里的 url 走人，不必再查一遍 cache。
 */
export function putThumb(cache: ThumbCache, id: number, url: string, bytes: number): number | false {
  if (cache.disposed) return false
  const prev = cache.entries.get(url)
  if (prev !== undefined) {
    // 同一 url 重复存入：先退旧账，别把 bytes 累加两次
    cache.bytes -= prev.bytes
  }
  cache.entries.set(url, { url, bytes, id })
  cache.bytes += bytes
  return cache.bytes
}

/**
 * 按资源 id 查 objectURL。线性扫 —— 上限 200 条，且只在渲染时调。
 *
 * 刻意**没有** `if (disposed) return undefined` 守卫：dispose 会先 drain 掉
 * entries，而 putThumb 又拒绝往 disposed 的 cache 登记，所以「disposed 且
 * entries 非空」这个状态根本不存在，该守卫是不可达的防御代码。
 * 不可达且写不出测试的防御分支正是本项目这几轮在清理的东西 —— 与其补一条
 * 靠手工戳内部 Map 才能成立的假断言，不如删掉。真正需要的短路在
 * `cacheThumbBytes()` 开头（那里 disposed 检查会顺带阻止发起请求）。
 */
export function thumbUrlFor(cache: ThumbCache, id: number): string | undefined {
  for (const entry of cache.entries.values()) {
    if (entry.id === id) return entry.url
  }
  return undefined
}

/**
 * 摘掉一条并返回它（**调用方负责 `URL.revokeObjectURL`**）。
 * 幂等：url 不在缓存里时返回 undefined，重复调用安全。
 */
export function releaseThumb(cache: ThumbCache, url: string): ThumbEntry | undefined {
  const entry = cache.entries.get(url)
  if (entry === undefined) return undefined
  cache.entries.delete(url)
  cache.bytes -= entry.bytes
  if (cache.bytes < 0) cache.bytes = 0 // 记账防御：负数会让预算永久失效
  return entry
}

/** 清空并返回全部条目（调用方逐个 revoke）。 */
export function drainThumbs(cache: ThumbCache): ThumbEntry[] {
  const all = [...cache.entries.values()]
  cache.entries.clear()
  cache.bytes = 0
  return all
}

/** 淘汰参数。`keepIds` 里的资源不可被驱逐 —— 通常传当前页的 id 集合。 */
export interface EvictOptions {
  budgetBytes: number
  countMax: number
  keepIds?: Set<number>
}

/** objectURL 的创建/回收。注入是为了让这段流程在 node 下可测（node 无 createObjectURL）。 */
export interface UrlIo {
  createUrl: (blob: Blob) => string
  revokeUrl: (url: string) => void
}

export type CacheThumbStatus = 'cached' | 'skipped' | 'disposed' | 'failed'

export interface CacheThumbOutcome {
  status: CacheThumbStatus
  /** 本次顺带淘汰掉的条目数（调用方据此同步渲染映射） */
  evicted: number
}

/**
 * 取字节 → 建 objectURL → 登记 → 淘汰超预算的，返回结果。**不抛异常。**
 *
 * ### 为什么整段流程要放在这里，而不是留在 `.vue` 里
 *
 * 因为这段流程里有本项目最阴的一条缺陷路径：**在途请求 + 页面卸载**。
 * 卸载把 cache 标成 disposed 之后，在途的 `fetchBytes()` 回来仍然拿着一个
 * 已经没人再回收的 objectURL —— 漏掉那一句 `revokeUrl` 就是一次静默泄漏，
 * 而预算 220MB 意味着最坏泄漏一整页原图。
 *
 * 上一版这段在 `.vue` 里，于是复审实测三个变异全部 ESCAPED（改坏组件、
 * 测试全绿）。抽进模块后这三条都能被断言住 —— 这也是本轮抽它的唯一理由，
 * 不是为了「代码好看」。
 */
export async function cacheThumbBytes(
  cache: ThumbCache,
  id: number,
  fetchBytes: () => Promise<Blob>,
  io: UrlIo,
  opts: EvictOptions,
): Promise<CacheThumbOutcome> {
  if (cache.disposed) return { status: 'disposed', evicted: 0 }
  if (thumbUrlFor(cache, id) !== undefined) return { status: 'skipped', evicted: 0 }
  let url: string
  let bytes: number
  try {
    const blob = await fetchBytes()
    // createObjectURL 只吃 Blob：拿到别的东西（代理换了响应类型、mock 返回字符串）
    // 会直接抛，而那个抛点若在调用方 try 之外就是 unhandledrejection，缩略图永远不出来。
    if (!(blob instanceof Blob)) throw new TypeError('预览响应不是 Blob')
    url = io.createUrl(blob)
    bytes = blob.size
  } catch {
    return { status: 'failed', evicted: 0 }
  }
  // 卸载发生在请求在途期间：putThumb 拒绝登记 → 这条 url 必须就地回收
  if (putThumb(cache, id, url, bytes) === false) {
    io.revokeUrl(url)
    return { status: 'disposed', evicted: 0 }
  }
  const evicted = evictThumbs(cache, opts)
  for (const gone of evicted) io.revokeUrl(gone.url)
  return { status: 'cached', evicted: evicted.length }
}

/**
 * 淘汰直到回到预算内，返回**被淘汰的条目**（调用方逐个 revoke）。
 *
 * `keepIds`（当前页）是关键的一条：预取是按行顺序插入的，若允许淘汰当页条目，
 * 一页 20 张满尺寸图会互相挤掉 —— 先到的被踢掉，最后只剩预算能装下的 2 张，
 * 用户看到的是「这一行不是图片」，且无法自查（见复审 Important-1）。
 *
 * 当超限条目**全部**受 keepIds 保护时返回空数组：此时宁可短暂超预算，
 * 也不驱逐正在显示的内容（驱逐只会造成「刚出图又消失」的抖动，且必然重下）。
 * 预算的真值仍然是字节记账，超出部分会在翻页后（当页不再受保护）被回收。
 */
export function evictThumbs(cache: ThumbCache, opts: EvictOptions): ThumbEntry[] {
  if (cache.disposed) return []
  const evicted: ThumbEntry[] = []
  const keep = opts.keepIds
  const over = () => cache.entries.size > opts.countMax || cache.bytes > opts.budgetBytes
  while (over()) {
    let victim: ThumbEntry | undefined
    for (const entry of cache.entries.values()) {
      if (keep === undefined || !keep.has(entry.id)) {
        victim = entry
        break
      }
    }
    if (victim === undefined) break // 能驱逐的都驱逐完了，剩下的是当页内容
    const gone = releaseThumb(cache, victim.url)
    if (gone !== undefined) evicted.push(gone)
  }
  return evicted
}

/**
 * 缩略图预取的并发上限。
 *
 * 放在这里而不是 `.vue` 里，是因为上一版把它写在组件里 → 测试够不着 →
 * 复审实测把它从 4 改成 40 时，**所有断言照样全绿**。凡是「改错了没人会发现」
 * 的常量，都得能被 import 到测试里。
 *
 * 原字节一张可到 11MB，所以这个数字约束的是**同时在飞的字节数**，不是请求数。
 */
export const THUMB_CONCURRENCY = 4

/**
 * 缩略图预取的并发闸门：**模块级单例，跨所有调用方共享**。
 *
 * 为什么不能是「每次调用开一个池」：那等于没有闸门 —— 连点分页 N 次就有
 * N × THUMB_CONCURRENCY 个 worker 同时在飞，每路都可能是 11MB 原图。
 * 而被约束的恰恰是「大字节并发预取」这件事本身（复审 Important-2）。
 *
 * 「共享」这里是**结构事实**：ES 模块只求值一次，全进程只有一个 state。
 * 调用方直接 `thumbLimiter.run(...)`，没有「忘了传 shared」这种退化路径
 * —— 上一版正因为把共享做成可选参数，生产代码不传、测试也测不到，等于没约束。
 *
 * 调用方必须自己检查 `isDisposed()`：队列里排着的任务在页面卸载后仍会被执行。
 */
export const thumbLimiter: Limiter = (() => {
  let active = 0
  const queue: Array<() => void> = []
  return {
    async run<T>(task: () => Promise<T>): Promise<T> {
      if (active >= THUMB_CONCURRENCY) {
        await new Promise<void>((resolve) => queue.push(resolve))
      } else {
        active += 1
      }
      try {
        return await task()
      } finally {
        const next = queue.shift()
        if (next !== undefined) {
          next() // 交接名额：active 不动，槽位直接转给队首
        } else {
          active -= 1
        }
      }
    },
    pending() {
      return active + queue.length
    },
  }
})()

/* ===========================================================================
 * 一之二、预览端点的判读（B4）
 * ========================================================================= */

/**
 * **可内联渲染成 `<img>`** 的 mime 白名单。
 *
 * ⚠️ 刻意**不是** `mime.startsWith('image/')`。前缀判定会把
 * `image/svg+xml` 划进「可渲染」那一侧，而 `X-Content-Type-Options: nosniff`
 * 只禁止浏览器「纠正 CT」、**不禁止**它按 CT 去执行 SVG 里的 `<script>`。
 * 预览卡渲染在**平台自己的域名**下，那一步就是存储型 XSS。
 *
 * 与后端 `asset_store.is_bitmap_mime` 判的是**同一个集合**
 * （`asset_sniff.IMAGE_MIME_WHITELIST` 六个值）。
 *
 * 为什么不 import 后端的常量：那是 Python，跨不过来。
 * **代价是这个集合有两份** —— 所以下面钉了一条不变式式用例
 * （`asset-library.test.mts::test_previewable_mime_matches_backend_whitelist`）
 * 把这份字面量与后端 `asset_sniff.py` 的集合**逐项比对**，
 * 后端加一个 mime 而前端没跟，那条会红。这是两份能共存的前提。
 */
export const PREVIEWABLE_IMAGE_MIMES: ReadonlySet<string> = new Set([
  'image/png',
  'image/jpeg',
  'image/gif',
  'image/webp',
  'image/bmp',
  'image/x-icon',
])

/** 同上，返回布尔。参数容忍 `null`/`''`/带参数（`image/png; charset=x`）。 */
export function isPreviewableImageMime(mime: string | null | undefined): boolean {
  if (!mime) return false
  // 取 `;` 前的媒体类型并去空白：响应头里的 CT 常带 charset 等参数
  const base = mime.split(';')[0].trim().toLowerCase()
  return PREVIEWABLE_IMAGE_MIMES.has(base)
}

/**
 * 预览端点的响应体有**两种形态**，必须在建 objectURL 之前判出来。
 *
 * - `{kind:'url'}`：引用的是 URL 型资源。后端**只回指针、绝不代抓**
 *   （服务端永不请求那个地址，有 fetch 就是 SSRF 原语）。
 * - `{kind:'bytes'}`：真正的字节，可以 createObjectURL。
 *
 * ⚠️ 直接 `createObjectURL(blob)` 会把一段 JSON 当图片渲染 —— 拿到
 * 一张「坏图」且没有任何信号说明发生了什么。判读必须是**先于**建 URL 的一步。
 */
export type ExampleImagePayload =
  | { kind: 'url'; url: string }
  | { kind: 'bytes'; blob: Blob }

/**
 * 判读预览响应体。**永不抛**：形态不认识时给 `bytes`（原样交给调用方），
 * 错误由调用方自己的错误通道显示 —— 这里抛的话，抛点会落在
 * `try` 之外变成 unhandledrejection，预览卡永远空着。
 *
 * 判 JSON 的依据是**媒体的 mime**，不是「内容看起来像不像 JSON」：
 * 后端对指针形态发的 CT 是 `application/json`，对字节形态发的是图片 mime。
 * 两者在响应里互斥，所以 mime 是可靠判据；嗅探内容则会在
 * 「字节恰好是一段 JSON」时误判。
 */
export async function readExampleImagePayload(data: Blob): Promise<ExampleImagePayload> {
  const mime = (data?.type || '').split(';')[0].trim().toLowerCase()
  if (mime !== 'application/json' && mime !== 'text/json') {
    return { kind: 'bytes', blob: data }
  }
  let parsed: unknown
  try {
    parsed = JSON.parse(await data.text())
  } catch {
    // 声称是 JSON 却不是 JSON：当成字节，交给下游（多半渲染不出来，
    // 但那是后端的形态问题，不该在这里被改写成「外链」）
    return { kind: 'bytes', blob: data }
  }
  const obj = parsed as { kind?: unknown; url?: unknown } | null
  if (obj !== null && typeof obj === 'object' && obj.kind === 'url'
      && typeof obj.url === 'string' && obj.url) {
    return { kind: 'url', url: obj.url }
  }
  return { kind: 'bytes', blob: data }
}

/**
 * objectURL 生命周期：**加载期间切换 example / 组件卸载**时的正确处理。
 *
 * ## 为什么抽出来
 *
 * 这是本项目最阴的一条缺陷路径：「切一次 example 就泄漏一个 objectURL」。
 * 而泄漏量不是小数字 —— 资源可达 11MB，一页 20 张就是 220MB。
 * 留在 `.vue` 里时它够不着，于是「在途请求 + 卸载」这条路径无人守。
 *
 * ## 用法（**顺序不能改**）
 *
 * ```
 * const holder = createObjectUrlHolder({ createUrl, revokeUrl })
 * const ticket = holder.begin()              // 发起请求前
 * try   { ...; if (!holder.isCurrent(ticket)) return   // 回来先判是否过期
 *         const url = holder.adopt(ticket, blob)       // 登记（可能返回 ''）
 * } finally { if (holder.isCurrent(ticket)) loading = false }
 * ```
 *
 * `adopt` 在「本次已过期/已废弃」时返回 `''`。注意它**先判后建**：
 * 被拒时**根本不会调用 `createUrl`**，所以调用方**不需要**（也无法）
 * 去 revoke 一个自己没拿到的 url —— 没有孤儿 url 产生（用例断的是
 * `created === 0`，不是「revoke 被调用过」）。空串在这里就是全部的信号，
 * 比抛异常更容易在调用点被看见。
 *
 * `dispose()` 之后所有 `begin`/`adopt` 都不再接管，**但 dispose 不 revoke
 * 已登记的 url** —— 它无法判断那些 url 是否还在被渲染（可能有个 `<img>`
 * 正指着它）。所以卸载的完整写法是 **`release()` 再 `dispose()`**：
 * 漏掉 release 就是漏掉回收（这条漏过一次：`ImagePreviewCard` 的
 * `onBeforeUnmount` 起初只调 dispose，那张图就永远留在内存里）。
 */
export interface ObjectUrlHolderIo {
  createUrl: (blob: Blob) => string
  revokeUrl: (url: string) => void
}

export interface ObjectUrlHolder {
  /** 本次加载的接管凭据。并发多次 begin 时，只有最后一次是 current。 */
  begin(): symbol
  /** 该凭据是否仍是当前的那一次（未被更新的 begin / dispose 取代）。 */
  isCurrent(ticket: symbol): boolean
  /** 登记一个 url 并返回它。过期/已废弃时返回 ''，调用方必须 revoke 手里那个。 */
  adopt(ticket: symbol, blob: Blob): string
  /** 释放并 revoke 当前登记的全部 url。 */
  release(): void
  /** 废弃：此后 begin/adopt 不再接管。**不** revoke（要用 release）。 */
  dispose(): void
}

export function createObjectUrlHolder(io: ObjectUrlHolderIo): ObjectUrlHolder {
  let current: symbol | null = null
  let disposed = false
  // 用 Set 不用数组：同一 url 理论上可能被 adopt 两次（两个 blob 映射到同一串），
  // 数组会 revoke 两遍，而「一个 url 只回收一次」是这条不变式的全部内容。
  const live = new Set<string>()
  return {
    begin() {
      // 恒返回**真的** symbol。写成 `current as symbol` 是把 null 谎报成 symbol：
      // dispose 之后拿到的「凭据」是个 null，后续 `ticket !== current` 恰好为
      // false，把「已废弃」这层判据悄悄废掉了（变异 F16）。
      const ticket = Symbol('load')
      current = disposed ? null : ticket
      return ticket
    },
    isCurrent(ticket) {
      // **单一机制**：`current === null` 就是「此刻没人接管」。dispose 与 release
      // 都只通过置空来表达它，所以这里与 adopt 都**不需要**再看 disposed ——
      // 两个标志就要有两处同步，漏掉一处的后果正是「卸载后仍在途的请求
      // 还是接管了」那条泄漏。
      return current !== null && ticket === current
    },
    adopt(ticket, blob) {
      if (current === null || ticket !== current) return ''
      const url = io.createUrl(blob)
      live.add(url)
      return url
    },
    release() {
      // 幂等：抽干后重复 release 不再 revoke（`URL.revokeObjectURL` 重复调用
      // 本身无害，但「release 两次 → revoke 两遍」会让调用方没法用 revoke
      // 次数判断有没有漏收，这条函数的语义也就依赖了调用次数）
      for (const u of live) io.revokeUrl(u)
      live.clear()
      current = null
    },
    dispose() {
      disposed = true
      current = null
    },
  }
}

/* ===========================================================================
 * 一之三、响应格式 ↔ Content-Type（供编辑器与测试共用）
 * ========================================================================= */

/**
 * 响应格式 → Content-Type（与「格式化 / 校验 / 预览」使用同一套语义）。
 *
 * ## 为什么从 SFC 搬出来
 *
 * 它原本是 `ExampleEditor.vue` 里的局部 const，两个消费者：
 * `onFormatChange` 按它写 CT、`syncFormatFromHeaders` 按它**反推**格式。
 * 留在组件里时，第二条只能靠**读源码**去守（上一版就是这么做的），而读源码
 * 只认字面量 —— 复审实测出两条真实逃逸：
 * **表里写 `"asset":`（带引号的键）** 与
 * **`isReverseUnmappableFormat` 改成 `return fmt === 'asset' && false`**。
 * 搬出来之后两条都变成**行为断言**（`Object.keys()` 不含 asset /
 * `isReverseUnmappableFormat('asset') === true`），源码形状不再重要。
 *
 * ## ⚠️ `asset` **刻意缺席**，而且必须缺席这张表（而不是加一个错的 CT）
 *
 * 这张表有**两个**消费者，缺席对两者的意义不同：
 * 1) `onFormatChange`：加了就给 asset 写死一个 CT。而 asset 的 CT 由**具体那个
 *    资源**决定（png / pdf / text 都可能），写死的那个必然与实际不符，
 *    且运行时**会忽略显式 CT** —— 所以它是纯粹的错误信息。
 * 2) `syncFormatFromHeaders`：这张表是反推的**权威名单**，表里没有的格式
 *    不会被 CT 反推出来（规格 §9 已定：asset 的 CT 无法反推）。
 * 两处都靠「asset 不在这张表里」达成，不需要额外的标志位。
 *
 * 这几个值就是编辑器顶部那几个 tab 的格式名，与后端
 * `models/example.py` 的 `response_format` 列取值一一对应。
 */
export const RESP_FORMAT_TO_CT: Readonly<Record<string, string>> = {
  json: 'application/json',
  xml: 'application/xml',
  html: 'text/html',
  text: 'text/plain',
  // 2026-09-30：image 加 image/png（规格 §9）
  image: 'image/png',
}

/**
 * 这个格式**无法从 Content-Type 反推**吗？（`asset` 是唯一一个）
 *
 * 与「不在 `RESP_FORMAT_TO_CT` 里」是**两件事**，不要合并：
 * - 表里没有它 ⇒ 反推的权威名单不含它（名单侧）
 * - 本函数说它不可反推 ⇒ `onFormatChange` 跳过写 CT，**且**必须在反推**之前**
 *   短路，否则模板里残留的 CT 会把 asset 模板拨回 JSON（分支侧）
 *
 * 抽成一个函数的理由是复审实测出来的：把它改成
 * `return fmt === 'asset' && false` 会**同时**破坏上面两条行为，
 * 而当时那两条「位置判据」（读源码比对下标先后）都抓不到 ——
 * 它们只看代码在哪，没看它返回什么。有独立落点才谈得上被单测盯住。
 */
export function isReverseUnmappableFormat(fmt: string): boolean {
  return fmt === 'asset'
}

/** 图片/资源格式下被锁住的响应头（规格 §6 与 §8 都要求「Content-Type 灰掉」）。 */
export const CONTENT_TYPE_LOCK: readonly string[] = ['content-type']

/**
 * 某个 key 是否被锁住（锁定 ⇒ 置灰 + 隐藏删除 + tooltip 说明原因）。
 *
 * ## 为什么锁而不是删掉那一行
 *
 * 让人白填一个**不生效**的值比不让人填更糟：图片/资源格式下运行时一律
 * 按字节 / 资源 mime 派发 CT 并**忽略**显式 CT（规格 §6 的优先级反转）。
 * 但**只锁 CT 这一个键** —— 同一反转不针对 `X-` 开头那些、缓存控制、CORS，
 * 它们在图片响应里照样生效，锁掉是误伤。
 *
 * ## 三条边界，每条都有行为断言（上一版全是「读源码认字面量」，能被绕）
 *
 * 1. **空 key 永不锁定**：否则「+ 新增」那一行空行会被锁死，用户连键都打不进去。
 * 2. **大小写不敏感**：HTTP 头名不区分大小写，而用户手填的 `content-type`
 *    与规格、注释里的主口径 `Content-Type` **都合法** —— 最容易漏的就是这条。
 * 3. **只比已列出的键**：其它行（X- 头、CORS）照常可编辑。
 */
export function isHeaderKeyLocked(key: string, lockedKeys: readonly string[]): boolean {
  const k = (key || '').trim().toLowerCase()
  if (!k) return false
  return lockedKeys.some((x) => String(x || '').trim().toLowerCase() === k)
}

/* ===========================================================================
 * 二、并发闸门
 * ========================================================================= */

export interface Limiter {
  /** 跑一个任务：到达上限时排队。返回任务的返回值。 */
  run<T>(task: () => Promise<T>): Promise<T>
  /** 当前在飞 + 排队的总数。测试用它断言上限真的生效。 */
  pending(): number
}

/* ===========================================================================
 * 三、上传失败文案
 * ========================================================================= */

export interface UploadFailure {
  /** 出错的那个文件名（本地拿得到，后端重名文案里没有） */
  file: string
  /** 后端给的原因 */
  reason: string
}

export type UploadResultLevel = 'success' | 'warning' | 'none'

export interface UploadResult {
  level: UploadResultLevel
  text: string
}

/**
 * 从 axios 错误里取后端文案。
 *
 * 取值链与 `api/client.ts` 的响应拦截器**保持一致**：
 * `data.message` → 422 的 `data.detail`（数组，交给 `detailToUserText` 翻成人话）
 * → 纯字符串 body → fallback。
 *
 * `detailToText` 由调用方注入（生产传 `detailToUserText`，测试传桩）：因为本文件
 * 刻意零 import，而 `detailToUserText` 住在 `utils/errorText.ts` 里。
 */
export function errorTextOf(
  e: unknown,
  fallback: string,
  detailToText?: (detail: unknown) => string,
): string {
  const data = (e as { response?: { data?: unknown } })?.response?.data
  const obj = data as { message?: unknown; detail?: unknown } | undefined
  if (obj !== undefined && obj !== null && typeof obj === 'object') {
    if (typeof obj.message === 'string' && obj.message) return obj.message
    if (obj.detail !== undefined && obj.detail !== null && detailToText !== undefined) {
      const text = detailToText(obj.detail)
      if (text) return text
    }
    if (typeof obj.detail === 'string' && obj.detail) return obj.detail
  }
  if (typeof data === 'string' && data) return data
  return fallback
}

/**
 * 原因前面该不该加文件名。
 *
 * 后端上传路径只有这几类文案（已逐一核对 `routers/assets.py` 与
 * `services/asset_store.py`，穷举而非抽样）：
 *
 * | 触发 | 文案 | 含文件名？ |
 * |---|---|---|
 * | 超单文件大小 | `{filename} 为 11.2MB，超过单文件上限 10MB` | **含**（且是净化后的全名） |
 * | 撞名（唯一索引） | `资源名已存在，请换一个名字` | 不含 |
 * | 超项目配额 | `项目资源已用 200 MB / 上限 200MB，请先清理` | 不含 |
 * | 资源名不合法 | `资源名不合法：'logo'（…）` | 不含**文件名**，只含归一化后的**资源名** |
 *
 * 所以判据只有一个：**文案里有没有出现这个文件名**。
 *
 * ⚠️ **不要**再加「stem 也算命中」那种宽松判断。上一版有这一支，复审指出它逻辑
 * 有问题，成立，而且比「无测试」严重：后端那两条不含文件名的文案里，
 * `资源名不合法：'logo'` 恰好含 stem `logo` → 误判「已点名」→ **不前置** →
 * 一次拖 5 个文件时用户根本不知道是哪一个 `logo` 不合法。同理中文名
 * `资源.png` 撞上 `项目资源已用…` 也会误判。**宁可多前置一次，也不要丢掉点名** ——
 * 前置的最坏结果是文案里名字出现两遍，丢掉的最坏结果是用户无从下手。
 */
export function shouldPrefixFileName(file: string, reason: string): boolean {
  if (!reason) return true
  // File.name 只给末段，但调用方可能传完整路径，所以两种分隔符都要切。
  // ⚠️ 只切 '\\' 会漏掉 '/'：传 'sub/dir/logo.png' 时 name 仍是整串，
  //    `reason.includes(name)` 判否 → 误判「后端未点名」→ 产出冗长重复文案。
  const name = file.split('\\').pop()?.split('/').pop() ?? file
  if (name && reason.includes(name)) return false
  return true
}

/** 汇总最多点名几个失败文件，其余折叠成计数。 */
export const UPLOAD_FAILURE_SHOWN = 3

/**
 * 把一批上传结果汇总成**一条**消息。
 *
 * 两个坑（都踩过）：
 * - 有失败时不能走 success（绿色）报「成功 3 个，失败 2 个」—— 那是在报喜。
 *   有失败一律 warning。
 * - 逐文件 toast 会把屏幕糊满（20 个文件全失败 = 20 个弹窗）。所以只报一次，
 *   最多点名 `UPLOAD_FAILURE_SHOWN` 个文件。
 */
export function reportUploadResult(ok: number, failures: UploadFailure[]): UploadResult {
  if (failures.length === 0) {
    return ok > 0 ? { level: 'success', text: `已上传 ${ok} 个文件` } : { level: 'none', text: '' }
  }
  const shown = failures
    .slice(0, UPLOAD_FAILURE_SHOWN)
    .map((x) => (shouldPrefixFileName(x.file, x.reason) ? `${x.file}（${x.reason}）` : x.reason))
    .join('；')
  const rest =
    failures.length > UPLOAD_FAILURE_SHOWN
      ? `；另有 ${failures.length - UPLOAD_FAILURE_SHOWN} 个失败`
      : ''
  const prefix = ok > 0 ? `成功 ${ok} 个，` : ''
  return {
    level: 'warning',
    text: `${prefix}${failures.length} 个上传失败：${shown}${rest}`,
  }
}
