/**
 * 响应模板的预览字节（规格 §7 端点 `GET .../examples/{id}/image`）。
 *
 * 复用同一个端点给两处用：编辑器的预览卡、调用日志的「查看图片」。第二处是
 * **必须**的而不是顺手：调用日志不存 base64 全文（免认证端点会把日志表灌爆），
 * 日志详情手上只有 example_id、没有 body 可解 —— 所以这条端点既要能解
 * `data:`/裸 base64，也**要能解 `asset:<id>`**。只认 image 格式的实现会让
 * 「查看图片」对资源格式的响应完全失灵。
 *
 * ## 三条承重约定，改本文件前先读
 *
 * 1. **不要把 `exampleImageUrl()` 直接喂给 `<img :src>`**：该端点要成员权限
 *    （`require_member`），而全站鉴权只有 Bearer 头（`api/client.ts`，**没有**
 *    cookie / xsrf / withCredentials）。`<img>` 发不了自定义请求头，必然 401。
 *    预览要走 `fetchExampleImage()`（axios → 带 Bearer → Blob → objectURL），
 *    与 `@/api/assets` 的 `fetchAssetBlob` 同一形态。
 *
 * 2. **响应可能不是字节**：`asset` 格式引用 URL 型资源时，后端回一个 JSON
 *    指针 `{"kind":"url","url":…}` 而不是字节（URL 型只存地址不代抓，服务端
 *    永不请求它）。所以拿到 Blob 之后必须判形态，判读逻辑在
 *    `utils/assetLibrary.ts` 的 `readExampleImagePayload()`（纯函数、可单测）。
 *
 * 3. **错误体也是 Blob**：用了 `responseType: 'blob'` 之后，axios 拒收时
 *    `error.response.data` 是 **Blob 而不是对象**。直接读 `data.message` 恒为
 *    undefined → 用户看到一句笼统的「预览不可用」，而后端那句可排障的文案
 *    （「内联图片上限 64KB，请改用资源库引用」）被整条丢掉。必须先 `.text()`
 *    再 JSON.parse —— 见 `exampleImageErrorText()`。
 */
import api from './client'

/** 预览端点的相对地址。调试/拼地址用；**当预览地址用会 401**（见上文第 1 条）。 */
export function exampleImageUrl(projectId: number, exampleId: number): string {
  return `/api/v1/projects/${projectId}/examples/${exampleId}/image`
}

/**
 * 取预览响应体。**返回的是未经判读的 Blob**：可能是字节，也可能是 URL 指针
 * （见模块头第 2 条）。调用方必须经 `readExampleImagePayload()` 判形态 ——
 * 直接 `createObjectURL(blob)` 会把一段 JSON 当图片渲染。
 *
 * `silent` 默认 true：预览失败由调用方自己显示（错误文案要从 Blob 里抠，见
 * 模块头第 3 条），走拦截器默认 toast 会弹一句英文的 axios 兜底文案。
 */
export function fetchExampleImage(projectId: number, exampleId: number, silent = true) {
  return api.get<Blob>(exampleImageUrl(projectId, exampleId), {
    responseType: 'blob',
    silent,
  })
}

/**
 * 从 axios 错误里取后端文案。**必须处理 Blob 形态的响应体**（模块头第 3 条）。
 *
 * 判据的宽度：走的是与 `utils/assetLibrary.ts` 的 `errorTextOf` **相同**的取值
 * 链（`data.message` → `data.detail` → 纯字符串），而本仓统一错误体是
 * `{"error": …, "message": …}`（`app/errors.py:66`），所以 `message` 分支
 * 是承重的那一个。这里只做「先把 Blob 变成对象」，其余交给同一个函数 ——
 * 两处各写一套取值链必然分叉（那是任务 6 已经清掉过的形态）。
 *
 * ⚠️ 判 Blob 的依据是 `instanceof Blob`，不是 `typeof data === 'string'`：
 * 代理/拦截器换了响应类型时，data 可能是普通对象或字符串，取值链要都能走。
 * 返回值恒为字符串（fallback 兜底），调用方不必判空。
 */
export async function exampleImageErrorText(e: unknown, fallback: string): Promise<string> {
  const data = (e as { response?: { data?: unknown } })?.response?.data
  let parsed: unknown = data
  if (typeof Blob !== 'undefined' && data instanceof Blob) {
    try {
      parsed = JSON.parse(await data.text())
    } catch {
      // 不是 JSON（例如反代塞了 HTML 错误页）：按纯文本处理，交给下面的取值链
      parsed = await data.text()
    }
  }
  const obj = parsed as { message?: unknown; detail?: unknown } | null
  if (obj !== null && typeof obj === 'object') {
    if (typeof obj.message === 'string' && obj.message) return obj.message
    if (typeof obj.detail === 'string' && obj.detail) return obj.detail
  }
  if (typeof parsed === 'string' && parsed) return parsed
  return fallback
}