/**
 * 资源库请求封装（规格 §7）。
 *
 * 三条承重约定，改本文件前先读：
 *
 * 1. **`content_b64` 永不出现在任何响应体里**（`schemas/asset.py` 的
 * `AssetRead` 刻意没有这个字段）。base64 只是入库形态 —— 为了塞进
 * MEDIUMTEXT —— 不是 API 契约。字节一律走预览端点按需取。
 *
 * 2. **列表是分页的**：默认 20 条/页（后端 `_PAGE_SIZE = 20`），起
 * 后端开放 `page_size`（ge=1, le=200），前端可切档；`page` 上界 1_000_000
 * （后端 `pagination.MAX_PAGE`）。
 * 越界不是"返回空集"而是 **422** —— 前端别把页码拼过头。
 * 分页元数据只有 `total`，没有 page/page_size，自己用 `PAGE_SIZE` 兜。
 *
 * 3. **全站鉴权只有 Bearer 头**：`api/client.ts` 的请求拦截器塞
 * `Authorization`，**没有 withCredentials、没有 cookie、没有 xsrf**。
 * 直接后果 —— `rawUrl()` 那种相对地址**给浏览器原生 `<img>` 用不了**：
 * `<img>` 发不了自定义请求头，必然 401「缺少 Authorization 请求头」。
 * 所以预览要走 `fetchAssetBlob()`（走 axios → 带 Bearer → blob → objectURL）。
 * `rawUrl()` 保留导出给「免认证的 mock 端点」与调试用，不要当预览地址。
 */
import api from './client'

export type AssetKind = 'upload' | 'url'
export type Delivery = 'inline' | 'attachment'

/**
 * 与后端 `AssetRead` 逐字段对齐。`content_b64` 不在列表里，见模块头注释。
 *
 * ⚠️ **`ref_count` 是列表项独有的字段**（后端 `AssetListItem`），单条返回
 * （POST 建 / POST 建 URL / PUT 改）用的是 `AssetRead`，**没有**这个字段 ——
 * 那三条路径没查过引用数，给了就是「看起来像数出来的 0」的假信息。
 * 所以声明成可选，用的时候判 `!== undefined`，别当必有。
 *
 * 语义是「**有几份响应模板引用了它**」，不是引用出现次数：一个模板里
 * `asset:5` 写 3 次仍然只计 1。展示文案要说「N 处引用」，不是「N 次引用」。
 */
export interface Asset {
  id: number
  project_id: number
  /** upload = 存字节；url = 只存地址，运行时 302（服务端不代抓） */
  kind: AssetKind
  name: string
  mime: string
  filename: string
  size_bytes: number
  url: string | null
  delivery: Delivery
  width: number | null
  height: number | null
  /** 引用它的响应模板数（仅列表项有，见上方注释） */
  ref_count?: number
  created_at?: string | null
  updated_at?: string | null
}

/** 列表 + 配额概览。`used_bytes`/`quota_bytes` 由后端算好，前端不自己累加。 */
export interface AssetList {
  items: Asset[]
  total: number
  used_bytes: number
  quota_bytes: number
}

/** 与后端 `_PAGE_SIZE` 一致。改这里要同步改后端，否则每页条数会错位。 */
export const PAGE_SIZE = 20

/** 后端 `app/utils/pagination.py` 的 `MAX_PAGE`：page 上界。前端做钳制，避免打 422。 */
export const MAX_PAGE = 1_000_000

/**
 * 列表查询条件。
 *
 * ## 为什么是对象而不是继续加位置参数
 *
 * 原来只有 `(projectId, page, keyword)`。加类型与 ID 后会变成 5 个位置参数 ——
 * `listAssets(pid, 1, '', 'upload', 12)` 里两个数字和两个字符串紧挨着，
 * 传错顺序编译器不报错，只在运行时安静地筛错。这类 bug 极难查。
 */
export interface AssetListQuery {
  page?: number
  /* 每页条数。不传 = 后端默认 20。后端才开放这个参数（此前刻意不开放）。 */
  pageSize?: number
  keyword?: string
  /** 不传 / undefined / null = 不过滤。后端用 Literal，非法值会 422。 */
  kind?: AssetKind | null
  /** 资源 ID **精确**匹配。不传 / undefined / null = 不限。 */
  assetId?: number | null
}

export function listAssets(projectId: number, query: AssetListQuery = {}) {
  const { page = 1, pageSize, keyword, kind, assetId } = query
  return api.get<AssetList>(`/api/v1/projects/${projectId}/assets`, {
    params: {
      page,
      // 不传时**不要**发 page_size=PAGE_SIZE：后端默认值就是同一个常量，
      // 发出去只是多一个 query 参数，且会让「默认值只有一个真源」这件事变糊。
      page_size: pageSize || undefined,
      keyword: keyword || undefined,
      kind: kind || undefined,
      // ⚠️ **线上参数名是 `asset_id`（下划线）**，不是驼峰。
      // 写 `assetId` 的话 axios 会照原样发出 `?assetId=12`，后端把它当未知 query
      // 忽略 → 筛选静默失效、列表返回全量，界面上看不出任何异常。
      asset_id: assetId || undefined,
    },
  })
}

/**
 * 批量上传（multipart）。**页面侧一次只传一个文件**，逐个串行，理由有二：
 *
 * 1. 一次只传一个，则只需拒绝这一个，用户明确知道该换哪个。
 * 2. 一次拖 20 个文件并发打满连接数既无必要也让 loading 态失去意义。
 *
 * ⚠️ **逐个上传的已知副作用（已在页面侧补偿，勿照搬「逐个即完美」的说法）**：
 * 同 stem 不同扩展名（`logo.png` + `logo.jpg`）的**批内**点名检查
 * （`assets.py` 的 `seen_names`）是单次请求内局部的，一次一个永远进不去。
 * 于是撞名改由唯一索引拦下 → **409「资源名已存在，请换一个名字」，不含文件名**。
 *
 * ### 三类上传失败文案里，哪几类带文件名（别一概而论）
 *
 * | 触发 | 文案 | 含文件名？ |
 * |---|---|---|
 * | 超单文件大小 | `{name} 为 11.2MB，超过单文件上限 10MB` | **含**（净化后的名字） |
 * | 超项目配额 | `项目资源已用 X MB / 上限 Y MB，请先清理` | 不含 |
 * | 撞名（唯一索引） | `资源名已存在，请换一个名字` | 不含 |
 *
 * 所以「点名」不能靠后端兜：不含文件名的两类由调用方补。该判断见
 * `utils/assetLibrary.ts` 的 `shouldPrefixFileName()`。
 *
 * `name` 是「一批共用一个资源名」的单数字段：不给就用归一化后的文件名 stem。
 * 页面目前走不给 name 的路径（逐个上传、按文件名自动命名）。
 *
 * `silent`：默认 false（走拦截器默认 toast）。页面传 true —— 它要**自己**组装
 * 带文件名的错误文案并汇总成一条，逐个 toast 会把屏幕糊满。
 */
export interface AssetInstantUploadResult {
  matched: boolean
  asset: Asset | null
}

/**
 * SHA-256 预检秒传：仅传入文件哈希、文件名与大小；命中当前用户有权限访问的
 * 既有资产字节时直接创建资源行并跳过文件体上传（返回 `matched: true`）。
 */
export function instantUploadAsset(
  projectId: number,
  body: { sha256: string; filename: string; size_bytes: number; name?: string },
  silent = false,
) {
  return api.post<AssetInstantUploadResult>(
    `/api/v1/projects/${projectId}/assets/instant`,
    body,
    { silent },
  )
}

export function uploadAssets(
  projectId: number,
  files: File[],
  name?: string,
  silent = false,
) {
  const fd = new FormData()
  files.forEach((f) => fd.append('files', f))
  if (name) fd.append('name', name)
  return api.post<Asset[]>(`/api/v1/projects/${projectId}/assets`, fd, { silent })
}

/** URL 型：只存地址，服务端永不代抓（所以没有 SSRF 面，私网地址也允许存）。 */
export function createUrlAsset(projectId: number, body: { name: string; url: string }) {
  return api.post<Asset>(`/api/v1/projects/${projectId}/assets/url`, body)
}

/**
 * 改名 / 改展示方式 / 改网址。三个字段都可空 → 空 body 是合法 no-op。
 *
 * ⚠️ `url` **只有 `kind === 'url'` 的资源能带**（后端 `AssetUpdate` 会在
 * upload 型收到 url 时回 400）。所以调用方必须按 kind 分支拼 body，
 * 别无脑把表单里的所有字段一起发出去 —— 用户只想改个名字也会被拒。
 */
export function updateAsset(
  projectId: number,
  id: number,
  body: Partial<Pick<Asset, 'name' | 'delivery' | 'url'>>,
) {
  return api.put<Asset>(`/api/v1/projects/${projectId}/assets/${id}`, body)
}

/** 删除。被引用的资源返回 400 且文案逐个点名，交给拦截器原样呈现。 */
export function deleteAsset(projectId: number, id: number) {
  return api.delete(`/api/v1/projects/${projectId}/assets/${id}`)
}

/** 批量删除的逐条结果：删成功的 id + 失败的原因（后端逐条判定，不整批原子）。 */
export interface AssetBatchDeleteResult {
  deleted: number[]
  failed: { id: number; reason: string }[]
}

/**
 * 批量删除资源。
 *
 * ⚠️ **不保证整批成功**：后端逐条跑与单删完全相同的引用判定，被引用的那几条
 *    会进 `failed` 并点名「正被哪些响应引用」，其余照常删除。所以前端拿到
 *    结果后必须把 `failed` 逐条提示出来 —— 只显示「已删除 N 条」的话，
 *    用户以为自己选中的都删了，回头发现被引用的还在。
 */
export function batchDeleteAssets(projectId: number, ids: number[]) {
  return api.post<AssetBatchDeleteResult>(
    `/api/v1/projects/${projectId}/assets/batch-delete`,
    { ids },
  )
}

/**
 * 预览端点的相对地址。**不要直接喂给 `<img :src>`** —— 该端点要成员权限
 * （`require_member`），而 `<img>` 发不了 Authorization 头，必 401。
 * 预览走 `fetchAssetBlob()`；这个函数留给调试和「免认证的 mock 端点」拼地址用。
 */
export function rawUrl(projectId: number, id: number): string {
  return `/api/v1/projects/${projectId}/assets/${id}/raw`
}

/**
 * 取资源字节（blob）。这是**唯一**能正常预览带鉴权资源的路径。
 *
 * `silent` 默认 true：缩略图是装饰性的，一页 20 张图若逐张失败就弹 20 个
 * toast。调用方需要看清失败原因时显式传 false。
 */
export function fetchAssetBlob(projectId: number, id: number, silent = true) {
  return api.get<Blob>(`/api/v1/projects/${projectId}/assets/${id}/raw`, {
    responseType: 'blob',
    silent,
  })
}

/**
 * 字节数格式化成人类可读，用于「已用 213.4MB / 上限 200.0MB」。
 *
 * KB/MB 保留一位小数是刻意的：配额上限调小是常见操作，`toFixed(0)` 会把
 * 「200MB」和「213MB」都显示成整数，1MB 以内的差异直接被抹平，
 */
export function formatBytes(n: number): string {
  if (!Number.isFinite(n) || n < 0) return '—'
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)}KB`
  if (n < 1024 * 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)}MB`
  return `${(n / 1024 / 1024 / 1024).toFixed(2)}GB`
}
