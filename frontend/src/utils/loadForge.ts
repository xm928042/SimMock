/**
 * 按需加载 `node-forge` 单例：避免首屏主包引入大体积纯 JS 加密库。
 * 导入失败时清缓存以允许调用方后续重试。
 */
let _forgePromise: Promise<any> | null = null

export async function loadForge(): Promise<any> {
  if (!_forgePromise) {
    _forgePromise = import('node-forge')
      .then((m: any) => m.default ?? m)
      .catch((err) => {
        _forgePromise = null
        throw err
      })
  }
  return _forgePromise
}
