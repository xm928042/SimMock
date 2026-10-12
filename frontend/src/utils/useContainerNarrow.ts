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
  /** el-table-column 的 resizable prop：本实现拿它当「这一列可拖」的声明式标记 */
  resizable?: boolean
}
interface TableLike {
  doLayout?: () => void
  /** 组件根 DOM 元素（EP 实例上有 $el） */
  $el?: unknown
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

/**
 * 让表格的最小宽度等于「各列声明最小宽之和」。
 *
 * 为什么需要：EP 的 `.el-table` 是 `width:100%`，列宽总和放不下时它不会变宽，
 * 而是把行内容撑到 bodyWidth 后**裁掉**——横向滚动落在 EP 自己的
 * `.el-scrollbar__wrap` 上，而那个滚动条默认只在悬停时显形（thumb 用 vShow +
 * visible ref 控制）。实测容器 511 时删除按钮在 right=814、容器右边界 607，
 * 用户看不到任何滚动提示，操作列像被吞掉一样。
 * 把 `.el-table` 的 min-width 抬到列宽之和后，放不下时表格整体变宽，横向滚动
 * 回到 `.mp-tbl-scroll`（它 overflow:auto），滚动条是浏览器原生的、始终可见。
 *
 * ⚠️ 用「声明的最小宽之和」而不是 CSS 的 `min-width:max-content`：后者取的是
 *    自然内容宽度，会被 EP 写在 `<col>` 上的陈旧 realWidth 灌水 —— 而 EP 的列宽
 *    预算正是 `table.clientWidth`（table-layout.mjs: updateColumnsWidth），
 *    一灌水它就按比容器大的数分列，列宽总和反而超容器。实测容器 1271 时表格被
 *    顶到 1378、溢出 109px，而 9 列最小宽之和只有 1180，本来放得下。
 *    声明值之和是确定数，不依赖任何陈旧状态：放得下时 ≤ 容器、min-width 不起作用；
 *    放不下时 > 容器、表格变宽交给外层滚。两种情态都对。
 */
function applyColumnMinWidth(table: TableLike) {
  const root = asElement(table.$el)
  // min-width 要写到 DOM 上，必须是 HTMLElement（Element 没有 style）
  if (!(root instanceof HTMLElement)) return
  let sum = 0
  for (const c of columnsOf(table)) {
    const w = Number(c.width ?? c.minWidth ?? 0)
    if (Number.isFinite(w) && w > 0) sum += w
  }
  if (sum <= 0) return
  /* ⚠️ min-width 必须写在**表格自己**身上，由最近的那个 overflow 容器去滚它。
     曾经改成「表格在 .el-tabs__content 里就写到那一层上」，理由是 EP 给
     `.el-tabs__content` 设了 overflow:hidden、会吞掉溢出。那个修法是错的：把
     `.el-tabs__content` 撑到 810px 后，整条链（content → tab-pane → 滚动容器）
     都被撑宽，滚动容器自身变成 810 宽、内容和它一样宽反而不滚，最外层
     `.el-drawer__body` 又是 overflow:hidden —— 实测操作列在 960/640/375 三个宽度
     下整列不可达，滚轮/键盘/程序化 scrollLeft 全部无效。
     数据银行抽屉里表格外包着 `.db-table-scroll{overflow:auto}`（见 DataBankDrawer
     的 scoped 样式），它就是那个滚动容器：写在表格上，它保持抽屉内容宽、
     内部滚 810px 的表格即可。 */
  root.style.minWidth = `${sum}px`
}

function flushRelayout() {
  relayoutFlushScheduled = false
  for (const table of pendingTables) {
    resetDraggedWidths(table)
    applyColumnMinWidth(table)
    table.doLayout?.()
  }
  pendingTables.clear()
}

/* =========================================================================
 * 列宽拖拽：可见把手
 * =========================================================================
 * 为什么不用 EP 自带的列宽拖拽：它以 table 的 `border` prop 为硬门槛
 * （table-header/event-helper.mjs 的 handleMouseMove/MouseDown 都有
 *  `if (!props.border) return`），而 border 模式会多画竖线和外框，本项目六页的
 * 观感是「只有横向行线」，为了一个拖拽去改观感不值。更致命的是它的热区：
 *   `const isResizeHandleActive = rect.width > 12 && rect.right - event.clientX < 8`
 * 只有表头单元格**右边界 8px**、且表头里没有任何可见把手元素。实测一个 177px
 * 宽的列，只有右端 6px 能触发（3.4%），鼠标放在表头中间光标毫无变化 —— 用户
 * 视角就是「根本没有拖拽功能」。
 * 所以这里自己渲染一个 10px 宽、可见的把手，自己完成拖拽。
 * ------------------------------------------------------------------------- */

const HANDLE_CLASS = 'mp-col-resizer'

/** 从 th 的 class 里取列 id。
    EP 给 th 加的 class 是 `el-table_{tableId}_column_{seed}`（util.mjs:
    createTableColumnId），而 column.id 正是**同一串**。所以直接在 classList 里
    找形如 `el-table_*_column_*` 的那个 token 即可。
    这是 Order 无关的映射，比「第几个 th 对应第几列」稳 —— v-if 收列后两者的
    下标会对不上，而 id 不会。
    ⚠️ 分隔符是**下划线**不是连字符：实测 th.className = "el-table_1_column_1
    is-leaf el-table__cell"，column.id = "el-table_1_column_1"。写成
    `el-table-(...)` 会一个都匹配不上（踩过，把手全没渲染出来）。 */
function columnIdOfTh(th: Element): string | null {
  for (const c of th.classList) {
    if (/^el-table_.+_column_\d+$/.test(c)) return c
  }
  return null
}

/** 给可拖列的表头补一个把手（已补过的跳过）。列集合因 v-if 变化后要再调一次。 */
function syncResizeHandles(table: TableLike) {
  const root = asElement(table.$el)
  if (!root) return
  // 只认主表头：EP 还会为 fixed 列渲染另一张表，那些列的把手由 EP 自己管
  const header = root.querySelector('.el-table__header')
  if (!header) return
  const cols = columnsOf(table)
  for (const th of header.querySelectorAll('th')) {
    if (th.querySelector(`:scope > .${HANDLE_CLASS}`)) continue
    const id = columnIdOfTh(th)
    if (!id) continue
    const col = cols.find((c) => c.id === id)
    if (!col?.resizable) continue
    const handle = document.createElement('span')
    handle.className = HANDLE_CLASS
    handle.title = '拖拽调整列宽'
    th.appendChild(handle)
    bindHandleDrag(handle, col, table)
  }
}

function bindHandleDrag(handle: HTMLElement, col: ColumnLike, table: TableLike) {
  handle.addEventListener('mousedown', (e: MouseEvent) => {
    // 拦住冒泡：否则 EP 的 handleHeaderClick / 排序 / 全选会跟着触发
    e.preventDefault()
    e.stopPropagation()
    const startX = e.clientX
    const startW = Number(col.realWidth ?? col.width ?? col.minWidth ?? 80)
    /* 拖拽下限取该列**声明**的 minWidth，不取写死的 40px。
       实测写死 40px 的后果：users 的 ID 列（min-width 96、装 5 位数字如 56071）
       被拖到 40px 后数字换行，行高 34→55px、同表行高极差 21px；assets 累积拖
       5 列到 40px 后行高极差 18→37px；表头 cell 也会被撑高（logs/assets/vars
       55→101px）。声明的最小宽本来就是「这一列内容放得下的下限」，拿它当地板
       既保住内容不换行，也仍然允许用户自由拖窄。 */
    const floor = Number(col.minWidth ?? 40) || 40
    document.body.classList.add('mp-col-resizing')
    let raf = 0
    let nextW = startW
    const apply = () => {
      raf = 0
      col.width = nextW
      col.realWidth = nextW
      // 列宽变了，「声明最小宽之和」也要跟着涨，否则拖宽后 min-width 还是旧的，
      // 表格不会变宽、外层滚动条也不出来
      applyColumnMinWidth(table)
      table.doLayout?.()
    }
    const onMove = (ev: MouseEvent) => {
      nextW = Math.max(floor, Math.round(startW + (ev.clientX - startX)))
      if (!raf) raf = requestAnimationFrame(apply)
    }
    const onUp = () => {
      if (raf) cancelAnimationFrame(raf)
      apply()
      document.removeEventListener('mousemove', onMove)
      document.removeEventListener('mouseup', onUp)
      document.body.classList.remove('mp-col-resizing')
    }
    document.addEventListener('mousemove', onMove)
    document.addEventListener('mouseup', onUp)
  })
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
 *    （`table/style-helper.mjs` 里 `useResizeObserver(table.vnode.el, resizeListener)`）。
 *    而本文件会给表格写 `min-width = 各列声明最小宽之和`（applyColumnMinWidth）——
 *    列宽放不下时表格整体变宽，容器再变窄/宽它都不一定变，那个 observer 就不触发。
 *    实测（改动前）：视口 1400 收起左侧栏，容器 1103→1271，列从 6 列变回 9 列，
 *    但表格仍按 1103 布局，横滚 111px。所以这里补一次 `doLayout()`（EP 公开方法）。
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
  let mo: MutationObserver | null = null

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

  /** 补/撤拖拽把手。列集合因 v-if 收列而变化后也要再跑一次，所以挂在
      MutationObserver 上，而不是只在 onMounted 跑一次。 */
  function syncHandles() {
    const table = tableRef?.value
    if (!table) return
    syncResizeHandles(table)
    const root = asElement(table.$el)
    const header = root?.querySelector('.el-table__header')
    if (header && !mo) {
      /* 列集合一变（v-if 收列/放列）就要同时补把手**和重算 min-width**。
         只挂在容器 ResizeObserver 上不够：收列由多个 useContainerNarrow 断点各自
         驱动、侧栏还有 CSS width 过渡，一回收列会跨好几个重排帧才定型，而容器宽度
         早在第一帧就变完了 —— 于是 min-width 只在某个**中间列集**上算一次，之后
         再也没有容器变化去触发重算。实测（只改视口不刷新）：audit 停在 870px
         （7 列集的和）而实际只剩 5 列，溢出恒 209px；users 停在 724px（中间列集），
         溢出恒 63px；projects/vars/assets 同样残留 11/29/13px。刷新后全部为 0。 */
      mo = new MutationObserver(() => {
        syncResizeHandles(table)
        applyColumnMinWidth(table)
        table.doLayout?.()
      })
      mo.observe(header, { childList: true, subtree: true })
    }
  }

  function measure() {
    const node = asElement(el.value)
    if (!node) return
    // 首次量到时记下各列声明出来的 width（此时还没人拖过，记到的就是声明值）
    snapshotDeclaredWidths(tableRef?.value ?? ({} as TableLike))
    scheduleRelayout()
    syncHandles()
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
    mo?.disconnect()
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
