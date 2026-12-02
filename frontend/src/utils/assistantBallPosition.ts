/**
 * AI 助手悬浮球的视口坐标：夹取、解析与 localStorage 持久化。
 *
 * 为什么拆成纯函数：组件里的 Pointer Events 无法在 node 守卫里跑，但
 * 位置夹取/存储格式是纯逻辑，必须能穷举边界（NaN、越界、坏 JSON、受限存储）。
 *
 * 口径：
 * - 位置是**视口坐标**（球左上角，含边框），不是相对父容器；
 * - 四边至少留 `AI_BALL_MARGIN`；视口比球还小时贴 0，不产生负坐标；
 * - 存储键沿用 `simmock.` 前缀，登出/401 的全量清扫会一并删掉。
 */

export interface BallPosition {
  x: number
  y: number
}

export interface BallSize {
  width: number
  height: number
}

export interface BallViewport {
  width: number
  height: number
}

/** 只依赖三个方法，便于测试注入 stub；与 DOM 的 Storage 结构兼容。 */
export interface BallStorage {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
  removeItem(key: string): void
}

export const AI_BALL_STORAGE_KEY = 'simmock.aiBall.pos'
export const AI_BALL_MARGIN = 8
/** 位移小于该值视为点击，不进入拖拽——避免轻点时球“抖一下”并吞掉打开面板。 */
export const AI_BALL_DRAG_THRESHOLD = 4

/**
 * 非有限数一律回落到 `min`（不是原样返回，否则 NaN 会一路传进 inline style）。
 */
function clampOne(value: number, min: number, max: number): number {
  const base = Number.isFinite(value) ? value : min
  return Math.min(Math.max(base, min), max)
}

/**
 * 把位置夹到视口内。`margin` 是四边最小留白；
 * 视口放不下“球 + 两侧留白”时，优先保证球完整可见（贴 0）。
 */
export function clampBallPosition(
  pos: BallPosition,
  ball: BallSize,
  viewport: BallViewport,
  margin = AI_BALL_MARGIN,
): BallPosition {
  const maxX = Math.max(0, viewport.width - ball.width - margin)
  const maxY = Math.max(0, viewport.height - ball.height - margin)
  const minX = Math.min(margin, maxX)
  const minY = Math.min(margin, maxY)
  return {
    x: clampOne(pos.x, minX, maxX),
    y: clampOne(pos.y, minY, maxY),
  }
}

/**
 * 视口尺寸：`position:fixed` 的包含块是**布局视口**，经典滚动条会从
 * `clientWidth/Height` 里扣掉，而 `innerWidth/Height` 仍把它算进来。
 * 用后者夹取会把球放到滚动条底下（Windows/Linux 非 overlay 滚动条），
 * 点击被滚动条接走，右边距实际为负。
 * 无 DOM（node 守卫）或 clientWidth 为 0 时回落到 innerWidth/Height。
 */
export function layoutViewportSize(
  root: { clientWidth: number; clientHeight: number } | null | undefined =
    typeof document !== 'undefined' ? document.documentElement : null,
  fallback: { innerWidth: number; innerHeight: number } | null | undefined =
    typeof window !== 'undefined' ? window : null,
): BallViewport {
  const width = root && root.clientWidth > 0 ? root.clientWidth : (fallback?.innerWidth ?? 0)
  const height = root && root.clientHeight > 0 ? root.clientHeight : (fallback?.innerHeight ?? 0)
  return { width, height }
}

/**
 * 解析已存位置。损坏、缺字段、负数、字符串数字一律当“没有记录”；
 * 只有“超出当前视口”保留下来交给 `clampBallPosition`（窗口可能只是变小了）。
 */
export function parseStoredBallPosition(raw: string | null): BallPosition | null {
  if (raw === null) return null
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    return null
  }
  if (typeof parsed !== 'object' || parsed === null) return null
  const { x, y } = parsed as { x?: unknown; y?: unknown }
  if (
    typeof x !== 'number'
    || typeof y !== 'number'
    || !Number.isFinite(x)
    || !Number.isFinite(y)
    || x < 0
    || y < 0
  ) {
    return null
  }
  return { x, y }
}

/** 落盘前取整：亚像素坐标没有意义，也会让守卫断言难写。 */
export function serializeBallPosition(pos: BallPosition): string {
  return JSON.stringify({ x: Math.round(pos.x), y: Math.round(pos.y) })
}

/** 取默认 storage：受限模式下连 getter 都可能抛，必须包在 try 里。 */
function defaultStorage(): BallStorage | null {
  try {
    return globalThis.localStorage ?? null
  } catch {
    return null
  }
}

export function readBallPosition(storage: BallStorage | null = defaultStorage()): BallPosition | null {
  if (!storage) return null
  try {
    return parseStoredBallPosition(storage.getItem(AI_BALL_STORAGE_KEY))
  } catch {
    return null
  }
}

export function saveBallPosition(pos: BallPosition, storage: BallStorage | null = defaultStorage()): void {
  if (!storage) return
  try {
    storage.setItem(AI_BALL_STORAGE_KEY, serializeBallPosition(pos))
  } catch {
    /* 无痕/受限存储：位置记忆失败不影响拖拽本身 */
  }
}

export function clearBallPosition(storage: BallStorage | null = defaultStorage()): void {
  if (!storage) return
  try {
    storage.removeItem(AI_BALL_STORAGE_KEY)
  } catch {
    /* 同上 */
  }
}
