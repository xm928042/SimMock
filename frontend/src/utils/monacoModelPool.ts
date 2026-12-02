/**
 * Monaco Editor ITextModel LRU 缓存池 + 空闲模块预加载。
 *
 * 设计要点：
 * - 按示例 key（例如 `p:<projectId>:ex:<exampleId>`）缓存已创建的 ITextModel 与
 *   编辑器视图状态（光标、选区、滚动条），切换示例时走 `editor.setModel()` 秒级切换，
 *   避免整棵销毁重建 Monaco DOM 与测量开销，同时保持每个示例独立的撤销栈（Ctrl+Z 不串）。
 * - 超过 `maxModels`（默认 20）时自动淘汰并 `dispose()` 最久未使用的未挂载模型，防止内存无限增长。
 * - 若命中缓存但传入正文或语言已变化（如放弃草稿重进或服务端更新），立即丢弃旧 model 并重建，
 *   防止通过撤销把已放弃的内容复活回来。
 * - 纯 TS 实现，仅含 `import type`，可在 Node 单测环境直接运行。
 */
import type * as MonacoType from 'monaco-editor/esm/vs/editor/editor.api'

export const DEFAULT_MAX_CACHED_MODELS = 20

export interface PoolableModel {
  getValue(): string
  getLanguageId(): string
  isDisposed(): boolean
  dispose(): void
}

interface PoolEntry<M extends PoolableModel, V> {
  model: M
  viewState: V | null
  pinned: number
}

export interface AcquireModelResult<M extends PoolableModel, V> {
  model: M
  viewState: V | null
  reused: boolean
  pooled: boolean
}

export function createMonacoModelPool<M extends PoolableModel, V = unknown>(
  maxModels = DEFAULT_MAX_CACHED_MODELS,
) {
  const limit = Math.max(1, maxModels)
  const entries = new Map<string, PoolEntry<M, V>>()
  const detachedModels = new Set<M>()

  function safeDispose(model: M): void {
    try {
      if (!model.isDisposed()) model.dispose()
    } catch {
      /* ignore dispose errors */
    }
  }

  function evictIfNeeded(): void {
    if (entries.size <= limit) return
    for (const [k, entry] of entries) {
      if (entries.size <= limit) break
      if (entry.pinned > 0) continue
      entries.delete(k)
      safeDispose(entry.model)
    }
  }

  function acquire(
    key: string,
    value: string,
    language: string,
    createModel: (v: string, lang: string) => M,
  ): AcquireModelResult<M, V> {
    const existing = entries.get(key)
    if (existing) {
      if (existing.model.isDisposed()) {
        entries.delete(key)
      } else if (existing.model.getValue() === value && existing.model.getLanguageId() === language) {
        // 移到 Map 尾部标记为最近使用（MRU）
        entries.delete(key)
        existing.pinned += 1
        entries.set(key, existing)
        return {
          model: existing.model,
          viewState: existing.viewState,
          reused: true,
          pooled: true,
        }
      } else if (existing.pinned === 0) {
        // 内容或语言已与入参不一致（例如用户放弃过未保存编辑）：销毁旧模型，防 Ctrl+Z 复活旧草稿
        entries.delete(key)
        safeDispose(existing.model)
      } else {
        // 极少数双实例同 key 并发且内容不同：返回一次性非池化 model，不污染池
        return {
          model: createModel(value, language),
          viewState: null,
          reused: false,
          pooled: false,
        }
      }
    }

    const model = createModel(value, language)
    entries.set(key, { model, viewState: null, pinned: 1 })
    evictIfNeeded()
    return {
      model,
      viewState: null,
      reused: false,
      pooled: true,
    }
  }

  function release(key: string, model: M | null | undefined, viewState: V | null): void {
    if (!model) return
    if (detachedModels.has(model)) {
      detachedModels.delete(model)
      safeDispose(model)
      return
    }
    const existing = entries.get(key)
    if (!existing || existing.model !== model) return
    existing.viewState = viewState
    existing.pinned = Math.max(0, existing.pinned - 1)
    if (existing.model.isDisposed()) {
      entries.delete(key)
      return
    }
    // 刷新 MRU 顺序并在归还后触发超限淘汰
    entries.delete(key)
    entries.set(key, existing)
    evictIfNeeded()
  }

  function invalidate(key: string): void {
    const existing = entries.get(key)
    if (!existing) return
    if (existing.pinned > 0) {
      entries.delete(key)
      detachedModels.add(existing.model)
      return
    }
    entries.delete(key)
    safeDispose(existing.model)
  }

  function clear(): void {
    for (const [k, entry] of entries) {
      entries.delete(k)
      if (entry.pinned > 0) {
        detachedModels.add(entry.model)
      } else {
        safeDispose(entry.model)
      }
    }
  }

  function stats(): { size: number; maxModels: number; keys: string[] } {
    return {
      size: entries.size,
      maxModels: limit,
      keys: Array.from(entries.keys()),
    }
  }

  return {
    acquire,
    release,
    invalidate,
    clear,
    stats,
  }
}

export const sharedTemplateModelPool = createMonacoModelPool<
  MonacoType.editor.ITextModel,
  MonacoType.editor.ICodeEditorViewState
>(DEFAULT_MAX_CACHED_MODELS)

export function clearTemplateModelPool(): void {
  sharedTemplateModelPool.clear()
}

let _preloadPromise: Promise<void> | null = null

/**
 * 工作台空闲时预加载 Monaco 核心模块与常用 contribution，
 * 避免用户第一次点击接口模板时临时拉取/解析 JS 抢占主线程。
 */
export function preloadMonacoModules(): Promise<void> {
  if (_preloadPromise) return _preloadPromise
  _preloadPromise = Promise.allSettled([
    import('monaco-editor/esm/vs/editor/editor.api'),
    import('monaco-editor/esm/vs/editor/contrib/folding/browser/folding.js'),
    import('monaco-editor/esm/vs/editor/contrib/suggest/browser/suggestController.js'),
    import('monaco-editor/esm/vs/editor/contrib/hover/browser/hoverContribution.js'),
  ]).then(() => undefined)
  return _preloadPromise
}
