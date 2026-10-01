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
  return { entries: new Map(), bytes: 0 }
}

/** 存入一条并返回当前累计字节。**调用方负责随后调 `evictThumbs`。** */
export function putThumb(cache: ThumbCache, id: number, url: string, bytes: number): number {
  const prev = cache.entries.get(url)
  if (prev !== undefined) {
    // 同一 url 重复存入：先退旧账，别把 bytes 累加两次
    cache.bytes -= prev.bytes
  }
  cache.entries.set(url, { url, bytes, id })
  cache.bytes += bytes
  return cache.bytes
}

/** 按资源 id 查 objectURL。线性扫 —— 上限 200 条，且只在渲染时调。 */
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

/* ===========================================================================
 * 二、并发闸门
 * ========================================================================= */

export interface Limiter {
  /** 跑一个任务：到达上限时排队。返回任务的返回值。 */
  run<T>(task: () => Promise<T>): Promise<T>
  /** 当前在飞 + 排队的总数。测试用它断言上限真的生效。 */
  pending(): number
}

/**
 * 全局并发闸门，**跨所有调用共享**。
 *
 * 关键：必须是**模块级单例**而非「每次调用开一个池」。每次调用各开一个池的话，
 * 连点分页 N 次就有 N×limit 个 worker 同时在飞 —— 而被约束的恰恰是
 * 「大字节并发预取」这件事本身（复审 Important-2）。
 *
 * @param limit 同时在飞的上限
 * @param shared 传同一个对象即可跨调用共享；默认内部持有单例状态
 */
export function createLimiter(limit: number, shared?: { active: number; queue: Array<() => void> }): Limiter {
  const state = shared ?? { active: 0, queue: [] as Array<() => void> }
  return {
    async run<T>(task: () => Promise<T>): Promise<T> {
      if (state.active >= limit) {
        await new Promise<void>((resolve) => state.queue.push(resolve))
      } else {
        state.active += 1
      }
      try {
        return await task()
      } finally {
        const next = state.queue.shift()
        if (next !== undefined) {
          // 交接名额：active 不动，槽位直接转给队首
          next()
        } else {
          state.active -= 1
        }
      }
    },
    pending() {
      return state.active + state.queue.length
    },
  }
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
 * 后端文案**分两类**：
 * - 超单文件大小（`_size_reject_message`）→ 已含净化后的文件名
 * - 撞名（唯一索引 → CONFLICT）→ 「资源名已存在，请换一个名字」，**不含文件名**
 * - 超配额（`check_quota`）→「项目资源已用 X MB / 上限 Y MB，请先清理」，**不含文件名**
 *
 * 所以只在**后端没点名**时前置文件名。无条件前置会产出
 * `「logo.png」（logo.png 为 11.2MB，超过单文件上限 10MB）` —— 而超文件大小是
 * 最常见的上传失败，等于每个用户都要看一次这种重复（复审 Minor）。
 *
 * 判断方式用「文案里是否出现该文件名」；取净化前的原始名与 stem 都试，
 * 因为后端用的是净化后的名字（`sanitize_filename` 改过路径分隔符与穿越片段）。
 */
export function shouldPrefixFileName(file: string, reason: string): boolean {
  if (!reason) return true
  // File.name 只给末段，但测试/调用方可能传完整路径，所以两种分隔符都要切。
  // ⚠️ 之前只切了 '\\'：传 'sub/dir/logo.png' 时 name 仍是整串，
  //    `reason.includes(name)` 判否 → 误判为「后端未点名」→ 产出重复文案。
  const name = file.split('\\').pop()?.split('/').pop() ?? file
  if (name && reason.includes(name)) return false
  const dot = name.lastIndexOf('.')
  const stem = dot > 0 ? name.slice(0, dot) : ''
  if (stem && reason.includes(stem)) return false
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
