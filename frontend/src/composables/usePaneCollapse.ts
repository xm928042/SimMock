/**
 * 工作台侧栏收起 / 悬停预览 / 固定 —— 目录树与响应模板列表共用的一套状态机。
 *
 * 设计真源：docs/ui-proto/workbench-pane-rail.html（用户已评审的 demo）。
 * 两边必须同构，所以行为只在这里写一份；两个页面各自只负责「读哪个
 * localStorage 键、面板长什么样」。
 *
 * 状态：
 * - open：面板当前是否展开（视觉态；悬停预览也会打开它）
 * - pinned：展开后移开鼠标是否保持。点头部图钉切换；收起时 pinned=false，
 *   所以悬停预览移出会自动收回。
 *
 * 持久化只记「用户的显式意图」：
 * - pin / 程序化收起 / 悬停预览结束 → 调 persist(!open)
 * - 悬停预览打开本身不写盘（否则鼠标扫过就把偏好改了）
 *
 * 浮层模式（容器变窄，含打开 AI 助手）：两栏面板都转浮层。进入时把在流内
 * 展开的面板暂时收起（不写盘），退出时按记忆还原，避免突然被浮层盖住。
 */
import { computed, onBeforeUnmount, ref, watch, type Ref } from 'vue'

export interface PaneCollapseOptions {
  /** 初始是否收起（从 localStorage 读；无偏好=false） */
  initialCollapsed?: boolean
  /** 用户显式改变展开态时回调，参数是「收起」布尔值 */
  persist?: (collapsed: boolean) => void
  /** 悬停多久后预览展开（ms） */
  openDelay?: number
  /** 移出面板多久后自动收起（ms） */
  closeDelay?: number
}

interface PaneEntry {
  open: Ref<boolean>
  dismiss: () => void
}

/** 已挂载面板注册表：遮罩点击 / Esc 要能一次关掉两侧（分属两个组件） */
const registry = new Map<string, PaneEntry>()
/** 注册表版本号：Map 本身不是响应式，用它触发 anyPaneOpen 重算 */
const registryTick = ref(0)
/** 浮层模式：由 WorkbenchView 按容器宽度写，两个面板共同消费 */
const overlayMode = ref(false)

/** 任意一侧面板是否展开（浮层遮罩显隐用） */
export const anyPaneOpen = computed(() => {
  registryTick.value
  for (const pane of registry.values()) {
    if (pane.open.value) return true
  }
  return false
})

/** 浮层模式只读引用（PanelHandle 的提示文案也可按它调整） */
export const panesOverlay: Readonly<Ref<boolean>> = overlayMode

/** WorkbenchView 在容器宽度跨过断点时调用 */
export function setPanesOverlay(value: boolean) {
  overlayMode.value = value
}

/** 关闭所有面板（遮罩点击 / Esc） */
export function closeAllPanes() {
  for (const pane of registry.values()) pane.dismiss()
}

export function usePaneCollapse(name: string, opts: PaneCollapseOptions = {}) {
  /** 持久化偏好：这个面板希望展开吗（与当前是否浮层无关） */
  const wantOpen = !(opts.initialCollapsed ?? false)
  /**
   * 浮层态下首次挂载不能按偏好直接展开：窄窗口从调用日志返回接口页、或
   * AI 助手开着时切回工作台，模板面板会以浮层弹出并带一层遮罩盖住编辑器。
   * 偏好记进 remembered，退出浮层时再还原（与 restore 同一口径）。
   */
  const open = ref(wantOpen && !overlayMode.value)
  const pinned = ref(open.value)
  const openDelay = opts.openDelay ?? 120
  const closeDelay = opts.closeDelay ?? 240
  /**
   * 预览刚展开的宽限期（ms）：这段时间内把手不卸载，而是绝对定位盖在
   * 面板左缘（见 PaneHandle 的 ghost）。它接住「悬停展开后紧接着的
   * 点击」，否则点击会落到刚滑到指针下的目录树/接口列表上误选节点。
   * 400ms 覆盖一次正常的「悬停→看清→点击」手势，又不长期挡住面板左缘。
   */
  const GHOST_MS = 400

  let openTimer: ReturnType<typeof setTimeout> | null = null
  let closeTimer: ReturnType<typeof setTimeout> | null = null
  let ghostTimer: ReturnType<typeof setTimeout> | null = null
  /** 宽限期内是否仍保留把手命中区（只由悬停预览产生，固定/关闭即清） */
  const ghostHit = ref(false)
  /**
   * 关闭后短暂忽略悬停：面板收起后把手会出现在鼠标下方，浏览器可能在
   * 指针没动的情况下触发 mouseenter，把刚关掉的面板又拉开（Esc 会看起来
   * 「关不掉」）。360ms 足够指针离开那条线。
   */
  let suppressHoverUntil = 0
  /**
   * 进入浮层前的「在流内」状态，退出浮层时还原（不写盘）。
   * 首挂载就处于浮层态时也先存偏好，等退出浮层再还原；两条挂载路径
   * （先流内再入浮层 / 直接浮层挂载）因此结果一致。
   */
  let remembered: { open: boolean; pinned: boolean } | null =
    overlayMode.value ? { open: wantOpen, pinned: wantOpen } : null

  function clearGhost() {
    if (ghostTimer !== null) {
      clearTimeout(ghostTimer)
      ghostTimer = null
    }
    ghostHit.value = false
  }
  function clearOpenTimer() {
    if (openTimer !== null) {
      clearTimeout(openTimer)
      openTimer = null
    }
  }
  function clearCloseTimer() {
    if (closeTimer !== null) {
      clearTimeout(closeTimer)
      closeTimer = null
    }
  }
  function persist(collapsed: boolean) {
    // 浮层态下的开关是临时视图状态，不改「在流内」的持久化偏好
    if (overlayMode.value) return
    opts.persist?.(collapsed)
  }
  function setOpen(value: boolean, save = false) {
    open.value = value
    if (save) persist(!value)
  }

  /** 固定展开：点头部图钉打开、点击把手的出口 */
  function pin() {
    clearCloseTimer()
    clearOpenTimer()
    clearGhost()
    pinned.value = true
    setOpen(true, true)
  }

  /** 收起（自动收起开关 / 程序化收起）：同时取消固定，下次悬停是预览、移出自动收回 */
  function close() {
    clearOpenTimer()
    clearCloseTimer()
    clearGhost()
    suppressHoverUntil = Date.now() + 360
    pinned.value = false
    setOpen(false, true)
  }

  /** 浮层关闭（遮罩 / Esc）：只收视图，不写盘、不清 remembered */
  function dismiss() {
    clearOpenTimer()
    clearCloseTimer()
    clearGhost()
    /**
     * 已经关着就什么都不做：浮层里按 Esc 关下拉/弹窗时 closeAllPanes 也会走到
     * 这里，若无条件写 360ms 抑制，会制造一段「悬停没反应」的死区。
     */
    if (!open.value) {
      pinned.value = false
      return
    }
    suppressHoverUntil = Date.now() + 360
    /**
     * 同时取消固定。浮层里的固定只是临时视图状态：若留着 pinned，
     * 遮罩/Esc 关掉后指针再扫过竖线，悬停预览会以「已固定」身份打开，
     * 移出也不收回——面板会黏在编辑器上（实测复现）。
     */
    pinned.value = false
    setOpen(false)
  }

  /** 图钉开关：取消固定后不立刻关（指针还在面板里），移出时才收 */
  function togglePin() {
    pinned.value = !pinned.value
    if (pinned.value) pin()
  }

  /** 悬停把手：延迟预览展开 */
  function handleEnter() {
    if (Date.now() < suppressHoverUntil) return
    clearOpenTimer()
    openTimer = setTimeout(() => {
      openTimer = null
      if (!open.value) {
        setOpen(true)
        ghostHit.value = true
        ghostTimer = setTimeout(() => {
          ghostTimer = null
          ghostHit.value = false
        }, GHOST_MS)
      }
    }, openDelay)
  }
  function handleLeave() {
    clearOpenTimer()
  }
  /** 指针进入面板：取消即将执行的收起 */
  function panelEnter() {
    clearCloseTimer()
    if (!open.value) setOpen(true)
  }
  /** 指针离开面板：未固定则延迟收起 */
  function panelLeave() {
    clearCloseTimer()
    /**
     * 已经关掉了（头部收起按钮 / Esc / 遮罩）就直接返回。
     * 否则面板塌缩动画把指针「甩出」面板还会再触发一次本函数：它会
     * 在 240ms 后再写一次 suppressHoverUntil，把 close() 的 360ms 抑制
     * 推到 ~600ms——用户点完收起立刻去悬停竖线会没反应（实测复现）。
     */
    if (!open.value) return
    if (pinned.value) return
    closeTimer = setTimeout(() => {
      closeTimer = null
      clearGhost()
      // 与 close() 同理：收起后把手可能正好出现在指针下，短暂忽略悬停
      suppressHoverUntil = Date.now() + 360
      setOpen(false, true)
    }, closeDelay)
  }

  /** 从持久化状态恢复（切项目 / 切接口）；不写盘 */
  function restore(collapsed: boolean) {
    clearOpenTimer()
    clearCloseTimer()
    clearGhost()
    suppressHoverUntil = 0
    const wantOpen = !collapsed
    if (overlayMode.value) {
      /**
       * 浮层里切接口/切项目不自动弹面板：那会盖住刚打开的编辑器还要再关一次
       * （实测：窄窗口点目录换接口，模板列表直接以 280px 浮层弹出）。
       * 偏好记进 remembered，退出浮层时再还原。
       */
      remembered = { open: wantOpen, pinned: wantOpen }
      open.value = false
      pinned.value = false
    } else {
      remembered = null
      open.value = wantOpen
      pinned.value = wantOpen
    }
    registryTick.value += 1
  }

  watch(overlayMode, (overlay) => {
    if (overlay) {
      /**
       * 只记「显式展开」（= 固定态）：悬停预览产生的 open 是临时态，
       * 若照抄进 remembered，退出浮层时面板会永久展开，与持久偏好相反。
       */
      const explicitOpen = open.value && pinned.value
      remembered = { open: explicitOpen, pinned: explicitOpen }
      clearOpenTimer()
      clearCloseTimer()
      clearGhost()
      if (open.value) setOpen(false)
      pinned.value = false
    } else if (remembered) {
      pinned.value = remembered.pinned
      setOpen(remembered.open)
      remembered = null
    }
  })

  watch(open, () => {
    registryTick.value += 1
  })

  registry.set(name, { open, dismiss })
  registryTick.value += 1
  onBeforeUnmount(() => {
    clearOpenTimer()
    clearCloseTimer()
    clearGhost()
    if (registry.get(name)?.open === open) registry.delete(name)
    registryTick.value += 1
  })

  return {
    open,
    pinned,
    /** 预览宽限期内是否保留把手命中区（见 PaneHandle ghost） */
    ghostHit,
    pin,
    close,
    dismiss,
    togglePin,
    handleEnter,
    handleLeave,
    panelEnter,
    panelLeave,
    restore,
  }
}
