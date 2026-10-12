import { nextTick, onMounted, onUnmounted, ref, watch, type Ref } from 'vue'

/** `.el-table` 实例上本实现要用到的东西。
    用结构类型而不是 InstanceType<typeof ElTable>：调用方只须保证 ref 挂在
    `<el-table>` 上，不必 import EP 的类型。
    ⚠️ `store` 不是 EP 的公开 API，但列宽重置只能从这里拿列配置（见 resetDraggedWidths）。
     取值全部走可选链 + 运行期形状检查，EP 改了内部结构就静默不重置，不会崩。 */
interface ColumnLike {
  id?: string
  /** 模板声明的宽（width="220"）或 undefined（只写了 min-width） */
  width?: number | string
  minWidth?: number | string
  realWidth?: number | null
}
interface TableLike {
  doLayout?: () => void
  store?: { states?: { columns?: { value?: ColumnLike[] } } }
}

/** 每列**模板声明**的 width，按 column.id 记。用来区分「写死的定宽」与「用户拖出来的定宽」：
    拖拽会把 `column.width` 改成一个 px 数，与声明值不同的就是拖出来的，容器变化时清掉。 */
const declaredWidths = new Map<string, number | string | undefined>()

/** ref 可能挂在组件上（如 `<el-tabs ref>`），那时拿到的是组件实例而不是 DOM 元素，
    ResizeObserver 只能 observe Element。统一在这里解一次。 */
function asElement(v: unknown): Element | null {
  if (v instanceof Element) return v
  if (v && typeof v === 'object') {
    const el = (v as { $el?: unknown }).$el
    if (el instanceof Element) return el
  }
  return null
}

/** 同一帧内多个 useContainerNarrow（narrow / narrower 两档）只会让表格重排一次。
    模块级而非实例级：两档各持一个闭包变量就合并不到一起。
    存的是 `<el-table>` 的**组件实例**（EP 的 doLayout 挂在实例上，不在 DOM 元素上，
    所以不能存 querySelector 的结果）。 */
const pendingTables = new Set<TableLike>()
let relayoutFlushScheduled = false

function columnsOf(table: TableLike): ColumnLike[] {
  const cols = table.store?.states?.columns?.value
  return Array.isArray(cols) ? cols : []
}

/** 首次见到某列时记下它声明出来的 width。必须在任何拖拽之前跑（挂在 onMounted 上）。 */
function snapshotDeclaredWidths(table: TableLike) {
  for (const c of columnsOf(table)) {
    if (c && typeof c.id === 'string' && !declaredWidths.has(c.id)) {
      declaredWidths.set(c.id, c.width)
    }
  }
}

/**
 * 清掉用户拖出来的定宽，让列重新按声明的 min-width 弹性分配。
 *
 * 为什么必须清：EP 的 `scheduleLayout` 把 `isNumber(column.width)` 的列当**非弹性列**
 * （`flexColumns = flattenColumns.filter((column) => !isNumber(column.width))`），
 * 而列宽拖拽的收尾动作正是 `column.width = column.realWidth = <px>`
 * （`table-header/event-helper.mjs` 的 handleMouseUp）。于是一旦拖过，那一列就永远是
 * 那个 px 数，容器再窄也不缩，其余列被挤到没。
 * 实测（用户管理页）：用户名拖到 305px 后，容器 1303→903→703，它始终 305，
 * 姓名/角色/创建时间被逐个挤没，最后只剩 44+96+305+76+390=911 塞进 703 的容器。
 *
 * ⚠️ 只清与声明值不同的列：模板里写死 `width="220"` 的列（操作列等）本来就该是定宽，
 *    清了反而错。
 */
function resetDraggedWidths(table: TableLike) {
  for (const c of columnsOf(table)) {
    if (!c || typeof c.id !== 'string') continue
    if (!declaredWidths.has(c.id)) continue
    const declared = declaredWidths.get(c.id)
    if (c.width === declared) continue
    c.width = declared
    // realWidth 是 EP 上次算出来的缓存，不清掉它不会重算
    c.realWidth = null
  }
}

function flushRelayout() {
  relayoutFlushScheduled = false
  for (const table of pendingTables) {
    resetDraggedWidths(table)
    table.doLayout?.()
  }
  pendingTables.clear()
}

/**
 * 容器（`.mp-page` 卡片自身）是否窄于指定断点。
 *
 * 用途：`el-table-column` 的 `v-if` 收列。
 *
 * ⚠️ 为什么不能用 CSS 隐藏列（`display:none` on td/th）：Element Plus 的列宽由
 *    `colgroup` 里的 `<col>` 决定，而 `el-table-column` 的 `class-name` 只应用到
 *    td/th，**不会**应用到 `<col>`。所以 CSS 能把格子藏起来，却减不掉表格宽度
 *    —— 实测给列加 class-name + `display:none` 后，表格仍保持 1172px 自然宽、
 *    仍横滚 29px，等于没收。要真正收窄表格，只能让列从 DOM 里消失（v-if）。
 *
 * ⚠️ 为什么量容器而不是视口（2026-10-12 改）：此前这个 composable 读
 *    `window.innerWidth`，而同一批页面的其余响应式全部走 `.mp-page` 的 CSS
 *    容器查询（`theme.css` 的 `container-type: inline-size`）。两条标尺的直接
 *    冲突有实测：
 *      · 左侧栏收起（233px → 64px）会改变内容宽度 169px，但**不触发
 *        window.resize**（`AppShell.vue` 的 `collapsed` 由手动开关与悬停 peek
 *        定时器驱动）→ 卡片变宽了，`v-if` 的列集合却不更新；
 *      · 视口 1400 收起侧栏后容器 1103 → 1271，CSS 已切到宽档，JS 仍按
 *        `innerWidth=1400 ≤ 1500` 藏着 3 列 —— 有空位也不把列放回来。
 *    `.mp-page` 上那条容器查询的注释原话就是「用视口断点会判错，容器查询量卡片
 *    自己，rail 收不收起都准」。所以这里改成同一把尺：ResizeObserver 量卡片自己。
 *
 * ⚠️ 判定是 `<=` 而不是 `<`：整数常见宽度必须算"窄"。用 `<` 会把它们恰好漏掉。
 *
 * ⚠️ 宽度取 `clientWidth`（不含 border）而不是 `getBoundingClientRect().width`：
 *    后者含 `.mp-page` 的 1px 边框，与 CSS 容器查询量的 inline size 差 2px，
 *    在档位边界上会与 CSS 差一档。
 *
 * ⚠️ 容器一变宽/窄还要**手动让 el-table 重算列宽**（见下方 `tableRef`），否则列宽
 *    会停在旧值上。EP 只在「`.el-table` 自身宽度变化」时重算
 *    （`table/style-helper.mjs` 里 `useResizeObserver(table.vnode.el, resizeListener)`），
 *    而 theme.css 给 `.mp-tbl-scroll .el-table` 钉了 `min-width: max-content` ——
 *    容器变宽时表格宽度仍等于旧的自然宽、不变化，那个 observer 就不触发。
 *    实测：视口 1400 收起左侧栏，容器 1103→1271，列从 6 列变回 9 列，但表格仍按
 *    1103 布局，横滚 111px。所以这里补一次 `doLayout()`（EP 公开方法）。
 *
 * @param el         `.mp-page` 元素的模板 ref。6 个视图的根结构不统一（3 个的根是
 *                   `<app-shell>`、`.mp-page` 是后代；另 3 个的根是 `.mp-page`
 *                   本身但弹窗是兄弟节点，属片段根），所以必须由调用方显式传 ref，
 *                   不能靠 `$el` 猜。
 * @param breakpoint 容器宽度断点，`<=` 判为窄。
 * @param tableRef   `<el-table>` 的模板 ref，用于容器变化后补一次 doLayout()。
 *                   不传则只收列、不重排（列宽可能停在旧值）。
 */
/**
 * 容器宽度一变，就让 `.el-table` 重新算列宽。
 *
 * 两件事必须一起做，少一件都不对：
 *   ① 清掉用户拖出来的定宽（`resetDraggedWidths`）—— 否则那一列被 EP 当非弹性列，
 *      容器再窄也不缩；
 *   ② `table.doLayout()` —— EP 只在「表格自身宽度变化」时重算，容器单独变宽/窄时
 *      不触发（`table/style-helper.mjs` 的 `useResizeObserver(table.vnode.el, …)`）。
 *
 * ⚠️ 必须等 Vue 把新的列集合渲染完再重排：`v-if` 收列时列要先进 DOM，EP 的
 *    onUpdated→onColumnsChange 也要先把旧 realWidth 写到 `<col>` 上，早一步调
 *    doLayout 拿到的还是旧列集。
 *
 * ⚠️ 观察的是**容器**而不是表格自身：表格自身宽度在拖拽后也会变，拿它当触发器会把
 *    刚拖好的宽度立刻清掉。
 *
 * @param el       容器元素的模板 ref（列表页传 `.mp-page`，抽屉传 `.el-tabs` 之类）
 * @param tableRef `<el-table>` 的模板 ref
 */
export function useTableColumnResize(
  el: Ref<Element | null | undefined>,
  tableRef?: Ref<TableLike | null | undefined>,
) {
  let ro: ResizeObserver | null = null

  function scheduleRelayout() {
    const table = tableRef?.value
    if (!table || typeof table.doLayout !== 'function') return
    // 用 table 当去重键：同一张表可能被多个调用方（narrow/narrower 两档）登记，
    // 按它去重才能把多次调用合并成一帧一次
    pendingTables.add(table)
    if (relayoutFlushScheduled) return
    relayoutFlushScheduled = true
    nextTick(flushRelayout)
  }

  function measure() {
    const node = asElement(el.value)
    if (!node) return
    // 首次量到时记下各列声明出来的 width（此时还没人拖过，记到的就是声明值）
    snapshotDeclaredWidths(tableRef?.value ?? ({} as TableLike))
    scheduleRelayout()
  }

  onMounted(() => {
    // 先同步量一次：ResizeObserver 的首个回调是异步的，不预量会闪一帧错列
    measure()
    if (typeof ResizeObserver === 'undefined') {
      // 兜底（老浏览器 / 测试环境）：退回视口，至少不比改动前差
      window.addEventListener('resize', measure)
      return
    }
    ro = new ResizeObserver(measure)
    const node = asElement(el.value)
    if (node) ro.observe(node)
  })

  onUnmounted(() => {
    ro?.disconnect()
    window.removeEventListener('resize', measure)
  })

  // ref 可能晚于 onMounted 才就绪（异步组件 / 抽屉没打开 / v-if 包裹的容器），补挂一次
  watch(
    el,
    (v) => {
      const node = asElement(v)
      // ⚠️ measure 必须在 observe 之前：observe 对非 Element 会抛 TypeError，
      //    抛在后面就把 measure 跳过了（实测踩过：抽屉的 ref 挂在 el-tabs 上，
      //    拿到的是组件实例，于是快照始终没记上，拖过的列一直不缩）。
      measure()
      ro?.disconnect()
      if (node && ro) ro.observe(node)
    },
    { immediate: true },
  )
}

export function useContainerNarrow(
  el: Ref<Element | null | undefined>,
  breakpoint: number,
  tableRef?: Ref<TableLike | null | undefined>,
) {
  const width = ref(0)
  const narrow = ref(false)
  // 容器宽度变化这件事由 useTableColumnResize 统一听着，这里只补断点判定，
  // 避免同一个元素上挂两个 ResizeObserver
  useTableColumnResize(el, tableRef)

  function measure() {
    const node = el.value
    if (!node) return
    width.value = (node as HTMLElement).clientWidth
    narrow.value = width.value <= breakpoint
  }

  let ro: ResizeObserver | null = null

  onMounted(() => {
    // 先同步量一次：ResizeObserver 的首个回调是异步的，不预量会闪一帧错列
    measure()
    if (typeof ResizeObserver === 'undefined') {
      // 兜底（老浏览器 / 测试环境）：退回视口，至少不比改动前差
      window.addEventListener('resize', measure)
      return
    }
    ro = new ResizeObserver(measure)
    if (el.value) ro.observe(el.value)
  })

  onUnmounted(() => {
    ro?.disconnect()
    window.removeEventListener('resize', measure)
  })

  // ref 可能晚于 onMounted 才就绪（异步组件 / v-if 包裹的容器），补挂一次
  watch(
    el,
    (node) => {
      ro?.disconnect()
      if (node && ro) ro.observe(node)
      measure()
    },
    { immediate: true },
  )

  return narrow
}
