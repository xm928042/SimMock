<!--
  调用日志列表 + 详情抽屉 + 手动清理。

  设计要点：
  - 过滤条件下沉到 LogFilter；列表分页；点击行打开详情抽屉
  - "清理"按钮二次确认；会带上当前筛选条件，仅清理可见集合
-->
<template>
  <!-- ★ 统一列表页骨架 .mp-*（theme.css，五页共用）：页头 → 查询栏 → 操作栏
       → 表格 → 分页，整页一个外框，块间 1px 分隔线。
       本页是这套骨架的**参照物**（.lg-title 的 14px/600 当年就是被对齐的那一端），
       现在反过来了：它自己接入骨架，标题类从 .lg-title 换成 .mp-title。
       ⚠️ 页面描述已移除（2026-10-10 用户「把页面描述去掉，没什么用」）。 -->
  <div class="mp-page" ref="pageRef">
    <div class="mp-sec mp-head">
      <h1 class="mp-title">调用日志</h1>
      <!-- 折叠开关放在页头右侧（2026-10-09 从标题行搬来）：它是**整个筛选区**
           的显隐开关，不是哪个筛选字段的动作，放在字段栅格里语义不对，
           而且占掉一个格子。 -->
      <div class="mp-head-r">
        <!-- 展开/收起筛选项。图标与样式按用户给的参照图：☰ 三横线 + 文字，
             普通按钮（不是 link 纯文字）—— 一个可点的开关要看起来能点。 -->
        <el-button class="lg-filter-toggle" @click="filterExpanded = !filterExpanded">
          <el-icon><Menu /></el-icon><span>{{ filterExpanded ? '收起筛选' : '展开筛选' }}</span>
        </el-button>
      </div>
    </div>

    <!--
      查询栏（统一骨架）：默认三条（命中状态 / 接口名称 / 路径）刚好在常见窗口下
      占满一行，定位日志最常用；其余（状态码、方法、接口 ID、模板 ID）收进
      「展开」，展开区用一条虚线与主筛选区分隔。

      ⚠️ Enter 统一由 <form @submit.prevent> 兜住（原来逐个 el-form-item 靠
         el-form 的 submit 行为）—— 与其余四页同一种写法。
    -->
    <div class="mp-sec mp-query">
      <form class="mp-query-body" @submit.prevent="onSearch">
        <div class="mp-grid mp-grid-fixed">
          <div class="mp-fld">
            <span class="mp-fld-l">命中状态</span>
            <el-select v-model="hitStatus" placeholder="全部" clearable class="page-filter-input">
              <el-option label="命中" value="matched" />
              <el-option label="未命中" value="unmatched" />
            </el-select>
          </div>
          <div class="mp-fld">
            <span class="mp-fld-l">接口名称</span>
            <el-input v-model="filter.api_name" placeholder="如 订单" class="page-filter-input" />
          </div>
          <div class="mp-fld">
            <span class="mp-fld-l">路径</span>
            <el-input v-model="filter.path" placeholder="如 /orders" class="page-filter-input" />
          </div>
          <div class="mp-fld">
            <span class="mp-fld-l">状态</span>
            <el-input-number v-model="filter.status" :min="100" :max="599" :controls="false" class="page-filter-input" placeholder="如 404" />
          </div>
          <!-- 第 5 个筛选项：收起时隐藏（v-show），展开后主区正好满 5 个。
               这样「带按钮时一排 4 个、展开后一排 5 个」才对得上。 -->
          <div class="mp-fld" v-show="filterExpanded">
            <span class="mp-fld-l">方法</span>
            <el-select v-model="filter.method" placeholder="全部" clearable class="page-filter-input">
              <el-option v-for="m in METHODS" :key="m" :label="m" :value="m" />
            </el-select>
          </div>
          <!-- ⚠️ 按钮是栅格的**最后一项**，不是 flex 行内的独立项 —— 只有这样才和
               输入框真正并排（同一行、同一列基准）。之前 .mp-acts 单独占一行，
               用户反馈「查询按钮和输入框应该并排啊」。
               展开时按钮移到展开区那一行（见下方 v-if="filterExpanded" 的那份），
               两份按状态二选一，不会同时出现。 -->
          <div class="mp-acts" v-if="!filterExpanded">
            <el-button type="primary" :loading="loading" @click="onSearch">
              <el-icon><search /></el-icon><span>查询</span>
            </el-button>
            <el-button @click="onReset">
              <el-icon><refresh-left /></el-icon><span>重置</span>
            </el-button>
          </div>
        </div>
        <!-- ⚠️ 展开筛选时按钮换到整行右对齐（filterExpanded 控制）。
             两个原因，都是实测出来的：
             ① 不换的话主栅格宽 974（右侧被按钮区占走 173），而展开区是整行
                1163 —— 两行输入框宽差 189px，左右对不齐（用户反馈）；
                按钮换行后主栅格也吃满 1163，两行自然对齐。
             ② 展开后人是在下面几行填条件，按钮孤零零留在第一行右侧，要往上看。 -->
      <!-- 展开区：只有展开时才渲染（v-show 会留下空行，这里要的是真的收起来） -->
      <div v-show="filterExpanded" class="lg-filter-more">
        <div class="mp-grid mp-grid-fixed">
          <div class="mp-fld">
            <span class="mp-fld-l">接口 ID</span>
            <el-input-number v-model="filter.api_id" :min="1" :controls="false" class="page-filter-input" placeholder="请输入" />
          </div>
          <div class="mp-fld">
            <span class="mp-fld-l">模板 ID</span>
            <el-input-number v-model="filter.example_id" :min="1" :controls="false" class="page-filter-input" placeholder="请输入" />
          </div>
          <!-- 展开时按钮跟着到这一行 -->
          <div class="mp-acts" v-if="filterExpanded">
            <el-button type="primary" :loading="loading" @click="onSearch">
              <el-icon><search /></el-icon><span>查询</span>
            </el-button>
            <el-button @click="onReset">
              <el-icon><refresh-left /></el-icon><span>重置</span>
            </el-button>
          </div>
        </div>
      </div>

      </form>
    </div>

    <!--
      列表操作栏（统一骨架 .mp-bar）：只放**批量操作**与选中计数。
      查询 / 重置已归查询栏；导出按图 3 的决定也归查询栏一侧 —— 但本页导出是
      带下拉（CSV / JSON）的复合按钮，和「删除选中」「清理」同属「对一批数据
      做什么」，放操作栏更贴近语义，故留在这里。
    -->
    <div class="mp-sec mp-bar">
      <div class="mp-bar-l">
        <!-- ⚠️ 「共 N 条」必须在最前：其余四页都是这个顺序，调用日志原来把它放在
             操作栏末尾，五页扫过去起点不齐（用户反馈）。 -->
        <span class="mp-sel">共 <b>{{ total }}</b> 条</span>
        <span class="mp-sel">已选
          <el-button
            link
            type="primary"
            :disabled="selectedCount === 0"
            @click="selectedVisible = true"
          >{{ selectedCount }}</el-button>
          条</span>
        <el-button
          link
          type="primary"
          :disabled="selectedCount === 0"
          @click="clearSelection"
        ><el-icon><close /></el-icon><span>清空</span></el-button>
        <el-button
          type="danger"
          plain
          :disabled="selectedCount === 0"
          @click="onDeleteSelected"
        >
          <el-icon><delete /></el-icon><span>删除选中</span>
        </el-button>
        <el-dropdown trigger="click" @command="onClearCommand">
          <el-button type="danger" plain>
            <el-icon><delete /></el-icon><span>清理</span><el-icon class="lg-cd-arrow"><ArrowDown /></el-icon>
          </el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="expired">清理过期日志（按保留期）</el-dropdown-item>
              <el-dropdown-item command="filtered">按当前筛选清理</el-dropdown-item>
              <el-dropdown-item command="all" divided>清空全部日志</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        <el-dropdown trigger="click" @command="onExportCommand">
          <el-button plain :loading="exporting">
            <el-icon><download /></el-icon><span>导出</span><el-icon class="lg-cd-arrow"><ArrowDown /></el-icon>
          </el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="csv">按当前筛选导出 CSV</el-dropdown-item>
              <el-dropdown-item command="json">按当前筛选导出 JSON</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>
      <!-- 总数只在这里报：分页器 layout 里的 total 与它重复（实测同一个 69），
           重复一遍只会挤占按钮行。故分页器 layout 去掉 total。
           ⚠️ 位置与其余四页一致放在 .mp-bar-l 左侧（用 .mp-sel 而不是 .mp-total：
           后者在 XS 档会被 display:none 藏掉，而窄屏才更需要知道总数）。 -->
    </div>

    <!-- 表格外包 .mp-tbl-scroll：11 列在窄屏下横向滚，不被 .app-main 裁掉 -->
    <div v-loading="loading" class="mp-sec mp-tbl-scroll">
    <el-table
      ref="tableRef"
      :data="rows"
      stripe
      row-key="id"
      size="small"
      @row-click="onRowClick"
      @selection-change="onSelectionChange"
      >
      <el-table-column type="selection" width="44" :selectable="() => true" :reserve-selection="true" :resizable="false" />
      <!-- 行号列：用 makeRowIndex 让服务端分页下的行号跨页连续（否则每页从 1 重来）。
           列宽 96px 理由见 UserManagementView 主表 # 列注释。 -->
      <el-table-column type="index" label="#" width="96" :index="rowIndex" :resizable="false" />
      <el-table-column v-if="!hideMethod" prop="request_method" label="方法" width="76" resizable>
        <template #default="{ row }">
          <span :class="['m-tag', `m-${row.request_method.toLowerCase()}`]">
            {{ row.request_method }}
          </span>
        </template>
      </el-table-column>
      <el-table-column prop="request_path" label="路径" min-width="150" show-overflow-tooltip resizable>
        <template #default="{ row }">
          <span>{{ row.request_path }}</span>
        </template>
      </el-table-column>
      <el-table-column prop="api_name" label="接口名称" min-width="110" show-overflow-tooltip resizable>
        <template #default="{ row }">
          <span v-if="row.api_name" class="lg-api-name">{{ row.api_name }}</span>
          <span v-else class="lg-stub-empty">-</span>
        </template>
      </el-table-column>
      <el-table-column v-if="!hideStatus" prop="response_status" label="状态" width="72" resizable>
        <template #default="{ row }">
          <el-tag :type="row.response_status >= 500 ? 'danger' : row.response_status >= 400 ? 'warning' : 'success'" size="small">
            {{ row.response_status }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column v-if="!hideHit" label="是否命中" width="84" resizable>
        <template #default="{ row }">
          <el-tag v-if="row.api_id" size="small" type="success" effect="plain">命中</el-tag>
          <el-tag v-else size="small" type="warning" effect="plain">未命中</el-tag>
        </template>
      </el-table-column>
      <el-table-column v-if="!hideStub" label="命中响应模板" min-width="150" show-overflow-tooltip resizable>
        <template #default="{ row }">
          <span v-if="row.example_id && row.api_id" class="lg-stub">
            <span class="lg-stub-id">#{{ row.example_id }}</span>
            <span v-if="row.example_name" class="lg-stub-name">{{ row.example_name }}</span>
            <el-tooltip content="查看响应模板" placement="top">
              <el-button
                link
                type="primary"
                size="small"
                class="lg-stub-go"
                @click.stop="goExample(row)"
              ><el-icon><TopRight /></el-icon></el-button>
            </el-tooltip>
          </span>
          <span v-else-if="row.example_id" class="lg-stub">
            <span class="lg-stub-id">#{{ row.example_id }}</span>
            <span v-if="row.example_name" class="lg-stub-name">{{ row.example_name }}</span>
          </span>
          <span v-else class="lg-stub-empty">—</span>
        </template>
      </el-table-column>
        <el-table-column v-if="!hideLatency" label="耗时(ms)" width="110" resizable>
          <template #default="{ row }">
            <el-tooltip
              :content="`渲染 ${row.latency_ms ?? '-'} + 延迟 ${row.delay_ms ?? 0}`"
              placement="top"
            >
              <span>{{ row.total_ms ?? row.latency_ms }}</span>
            </el-tooltip>
          </template>
        </el-table-column>
      <el-table-column v-if="!hideClient" prop="client_ip" label="客户端" width="120" resizable>
        <template #default="{ row }">
          <span>{{ row.client_ip }}</span>
        </template>
      </el-table-column>
      <el-table-column prop="created_at" label="时间" width="160" resizable>
        <template #default="{ row }">
          <span class="lg-time" :title="row.created_at">{{ formatTime(row.created_at) }}</span>
        </template>
      </el-table-column>
    </el-table>
    </div>

    <!-- 分页走全局 .mp-pager。layout 去掉 total：操作栏已经有「共 N 条」，
         两处显示同一个数是冗余（原注释即此理由）。 -->
    <div class="mp-sec mp-pager">
      <el-pagination
        :current-page="filter.page"
        :page-size="filter.page_size"
        :total="total"
        layout="prev, pager, next, sizes"
        :page-sizes="[20, 50, 100, 200]"
        @current-change="onPage"
        @size-change="onSize"
      />
    </div>
  </div>

  <!-- ⚠️ 抽屉与弹窗放在 .mp-page **外面**：.mp-page 有 overflow:hidden（圆角裁切用），
       留在里面会被它裁掉一角。 -->
  <log-detail-drawer v-model:visible="detailOpen" :detail="detail" :project-id="projectId" />

    <!-- 已选清单：点“已选 N 条”查看，可逐个取消勾选 -->
    <el-dialog v-model="selectedVisible" title="已选日志" width="920px">
      <el-table :data="selectedList" empty-text="暂无已选" max-height="360">
        <!-- 行号列：本表不分页，页内下标即全局行号，无需 :index。
             列宽 96px 理由见本文件上方主表。 -->
        <el-table-column type="index" label="#" width="96" />
        <el-table-column prop="request_method" label="方法" width="76" />
        <el-table-column prop="api_name" label="接口名称" min-width="110" show-overflow-tooltip>
          <template #default="{ row }">
            {{ row.api_name || '—' }}
          </template>
        </el-table-column>
        <el-table-column prop="request_path" label="路径" min-width="150" show-overflow-tooltip />
        <el-table-column prop="example_name" label="命中模板" min-width="120" show-overflow-tooltip>
          <template #default="{ row }">
            {{ row.example_name || '—' }}
          </template>
        </el-table-column>
        <el-table-column prop="response_status" label="状态" width="72" />
        <el-table-column prop="created_at" label="时间" width="160">
          <template #default="{ row }">
            <span class="lg-time" :title="row.created_at">{{ formatTime(row.created_at) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="80" align="right">
          <template #default="{ row }">
            <el-button link type="danger" size="small" @click="unselectLog(row.id)">移除</el-button>
          </template>
        </el-table-column>
      </el-table>
      <template #footer>
        <el-button @click="clearSelection">清空</el-button>
        <el-button type="primary" @click="selectedVisible = false">关闭</el-button>
      </template>
    </el-dialog>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { useContainerNarrow } from '@/utils/useContainerNarrow'
import { useRoute, useRouter } from 'vue-router'
import {
  ArrowDown,
  Close,
  Delete,
  Download,
  Menu,
  RefreshLeft,
  Search,
  TopRight,
} from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
    clearLogs,
    cleanExpiredLogs,
    exportLogs,
    getLogDetail,
  listLogs,
  type LogBrief,
  type LogDetail,
  type LogFilter,
} from '@/api/logs'
import LogDetailDrawer from '@/components/workbench/LogDetailDrawer.vue'
import { formatTime } from '@/utils/datetime'
import { makeRowIndex } from '@/utils/rowIndex'

const METHODS = ['GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'HEAD', 'OPTIONS']

const hitStatus = ref<'matched' | 'unmatched' | ''>('')

const route = useRoute()
const router = useRouter()
// 项目 id 跟着路由参数走，切项目时 watch 会重新触发 load。
// 之前直接 ``Number(route.params.id)`` 一次取值，路由变化时 projectId 不变，
// 会出现进了 B 项目还在拉 A 项目日志的诡异问题。
const projectId = computed(() => Number(route.params.id))

const filter = reactive<LogFilter>({
  method: undefined,
  status: undefined,
  path: undefined,
  api_name: undefined,
  api_id: undefined,
  example_id: undefined,
  page: 1,
  // ⚠️ 默认 20，与其余四页一致（资源库/全局变量/审计日志/用户管理都是 20）。
  //    此前这里是 50，是五页里唯一的例外 —— 用户反馈「默认选中了展示 50 条」。
  page_size: 20,
})

/**
 * 窄屏收列（两档）。断点由**容器宽度**决定（`.mp-page` 卡片自身），不是视口 ——
 * 左侧栏收起会改变内容宽度 169px 却不触发 window.resize，用视口会判错，
 * 见 utils/useContainerNarrow.ts。
 *
 * 两档的理由：一档收 4 列后 6 列合计约 690px，768px 视口（容器 599px）仍超；
 * 所以第二档再收 2 列，只剩 4 列约 516px，768 及以下都放得下。
 */
const pageRef = ref<HTMLElement>()
/** 主表 ref：容器宽度变化时让 EP 重算列宽（它的 observer 挂在表格自己身上，
    而表格被 min-width:max-content 钉住，容器单独变宽时不触发） */
const tableRef = ref<any>(null)
/** 容器窄于 1177 时藏「耗时(ms)」列 —— 断点 = 藏掉它之后剩余列最小宽之和 + 5px 余量 */
const hideLatency = useContainerNarrow(pageRef, 1177, tableRef)
/** 容器窄于 1067 时藏「客户端」列 —— 断点 = 藏掉它之后剩余列最小宽之和 + 5px 余量 */
const hideClient = useContainerNarrow(pageRef, 1067, tableRef)
/** 容器窄于 947 时藏「是否命中」列 —— 断点 = 藏掉它之后剩余列最小宽之和 + 5px 余量 */
const hideHit = useContainerNarrow(pageRef, 947, tableRef)
/** 容器窄于 863 时藏「命中响应模板」列 —— 断点 = 藏掉它之后剩余列最小宽之和 + 5px 余量 */
const hideStub = useContainerNarrow(pageRef, 863, tableRef)
/** 容器窄于 713 时藏「状态」列 —— 断点 = 藏掉它之后剩余列最小宽之和 + 5px 余量 */
const hideStatus = useContainerNarrow(pageRef, 713, tableRef)
/** 容器窄于 641 时藏「方法」列 —— 断点 = 藏掉它之后剩余列最小宽之和 + 5px 余量 */
const hideMethod = useContainerNarrow(pageRef, 641, tableRef)
const rows = ref<LogBrief[]>([])
const total = ref(0)
const loading = ref(false)
const detail = ref<LogDetail | null>(null)
const detailOpen = ref(false)
const filterExpanded = ref(false)

/** # 列行号：把 el-table 的页内下标换算成跨页连续的全局行号（本表分页状态在 filter 上） */
const rowIndex = makeRowIndex(
  () => filter.page,
  () => filter.page_size,
)

/** REQ-024：从 URL 恢复筛选（分享链接可复现） */
function restoreFromQuery() {
  const q = route.query as Record<string, string>
  if (q.method) filter.method = q.method
  if (q.status) filter.status = Number(q.status) || undefined
  if (q.path) filter.path = q.path
  if (q.api_name) filter.api_name = q.api_name
  if (q.api_id) filter.api_id = Number(q.api_id) || undefined
  if (q.example_id) filter.example_id = Number(q.example_id) || undefined
  if (q.matched_rule) filter.matched_rule = q.matched_rule
  if (q.unmatched_only) filter.unmatched_only = q.unmatched_only === 'true'
  if (q.hit === 'matched' || q.hit === 'unmatched') hitStatus.value = q.hit
}

/** 收在「展开」里的筛选字段：默认不可见 */
const COLLAPSED_KEYS = ['status', 'method', 'api_id', 'example_id'] as const

/**
 * 折叠区带值时自动撑开「展开」。
 * 状态码这类条件已挪进折叠区，若带着 ?status=404 打开页面却看不到条件，
 * 用户会以为列表莫名变空——所以从 URL 恢复后只要折叠区有值就自动展开。
 */
function autoExpandIfHiddenFilter() {
  const has = COLLAPSED_KEYS.some((k) => {
    const v = filter[k]
    return v !== undefined && v !== null && v !== ('' as unknown)
  })
  if (has) filterExpanded.value = true
}

onMounted(() => {
  restoreFromQuery()
  autoExpandIfHiddenFilter()
  load()
})
// immediate:false 是为了不和 onMounted 重复拉一次
watch(() => route.params.id, load, { immediate: false })

async function load() {
  // 兜底：路由参数尚未就绪时直接返回，避免 NaN 进入查询
  if (!projectId.value || Number.isNaN(projectId.value)) return
  loading.value = true
  try {
    const params = buildParams()
    const { data } = await listLogs(projectId.value, params)
    rows.value = data.items
    total.value = data.total
    // 用本页新鲜数据刷新缓存里的同 id 记录
    for (const r of rows.value) {
      if (selectedMap.value.has(r.id)) selectedMap.value.set(r.id, r)
    }
    // 按缓存回显本页勾选（双向同步）
    await nextTick()
    if (tableRef.value?.toggleRowSelection) {
      for (const r of rows.value) {
        tableRef.value.toggleRowSelection(r, selectedMap.value.has(r.id))
      }
    }
  } finally {
    loading.value = false
  }
}

function buildParams(): LogFilter {
  const out: LogFilter = { ...filter }
  if (hitStatus.value === 'unmatched') {
    out.unmatched_only = true
  }
  // 去掉空值字段
  const clean: any = {}
  Object.entries(out).forEach(([k, v]) => {
    if (v === '' || v === null || v === undefined) return
    clean[k] = v
  })
  return clean
}

function normalize(f: LogFilter): LogFilter {
  // 去掉空字符串字段，避免后端 422
  const out: any = {}
  Object.entries(f).forEach(([k, v]) => {
    if (v === '' || v === null || v === undefined) return
    out[k] = v
  })
  return out
}

function onSearch() {
  filter.page = 1
  // REQ-024：筛选进 URL，分享可复现
  const q: Record<string, string> = {}
  const params = buildParams() as Record<string, unknown>
  for (const [k, v] of Object.entries(params)) {
    if (k === 'page' || k === 'page_size') continue
    if (v !== undefined && v !== null && v !== '') q[k] = String(v)
  }
  if (hitStatus.value) q.hit = hitStatus.value
  router.replace({ query: q }).catch(() => {})
  load()
}

function onReset() {
  Object.assign(filter, {
    method: undefined,
    status: undefined,
    path: undefined,
    api_name: undefined,
    api_id: undefined,
    example_id: undefined,
    page: 1,
  })
  hitStatus.value = ''
  router.replace({ query: {} }).catch(() => {})
  load()
}

function onPage(p: number) {
  filter.page = p
  load()
}
function onSize(s: number) {
  filter.page_size = s
  filter.page = 1
  load()
}

async function onRowClick(row: LogBrief) {
  const { data } = await getLogDetail(row.id)
  detail.value = data
  detailOpen.value = true
}

/** 跳到命中模板：打开对应接口详情并选中该模板（止冒泡，避免同时打开详情抽屉） */
function goExample(row: LogBrief) {
  if (!row.api_id || !row.example_id || !projectId.value) return
  router.push({
    name: 'workbench-api',
    params: { id: projectId.value, apiId: row.api_id },
    query: { exampleId: String(row.example_id) },
  })
}

/** 跨页勾选缓存（翻页/重查不丢），存整行以便已选清单展示 */
const selectedMap = ref(new Map<number, LogBrief>())
const selectedCount = computed(() => selectedMap.value.size)
const selectedList = computed(() => [...selectedMap.value.values()])
const selectedVisible = ref(false)

/** 合并本页勾选变化进缓存：本页出现但未选中的剔除，选中的并入 */
function onSelectionChange(pageRows: LogBrief[]) {
  const pageIds = new Set(rows.value.map((r) => r.id))
  const checked = new Set(pageRows.map((r) => r.id))
  for (const r of rows.value) {
    if (checked.has(r.id)) selectedMap.value.set(r.id, r)
    else selectedMap.value.delete(r.id)
  }
  for (const r of pageRows) {
    if (!pageIds.has(r.id)) selectedMap.value.set(r.id, r)
  }
}
function clearSelection() {
  selectedMap.value.clear()
  tableRef.value?.clearSelection?.()
}
/** 已选清单里逐个取消勾选 */
function unselectLog(id: number) {
  selectedMap.value.delete(id)
  const row = rows.value.find((r) => r.id === id)
  if (row) tableRef.value?.toggleRowSelection(row, false)
}

/**
 * 删除勾选的日志。
 * 直接调后端 DELETE /projects/{id}/logs?ids=... 走"按 id 删除"分支，
 * 忽略当前筛选条件，防止勾选的行不在筛选范围内被误漏。
 */
async function onDeleteSelected() {
  if (selectedMap.value.size === 0) return
  try {
    await ElMessageBox.confirm(
      `确认删除选中的 ${selectedMap.value.size} 条日志？此操作不可恢复`,
      '删除选中日志',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  const { data } = await clearLogs(projectId.value, undefined, [...selectedMap.value.keys()])
  ElMessage.success(`已删除 ${data.deleted} 条日志`)
  clearSelection()
  await load()
}

/**
 * 下拉「导出」：按当前筛选导出 CSV/JSON（后端上限 2 万条），浏览器直接下载。
 */
const exporting = ref(false)
async function onExportCommand(cmd: 'csv' | 'json') {
  exporting.value = true
  try {
    const res = await exportLogs(projectId.value, buildParams(), cmd)
    const blob = new Blob([res.data], {
      type: cmd === 'csv' ? 'text/csv;charset=utf-8' : 'application/json',
    })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `logs-${projectId.value}.${cmd}`
    a.click()
    URL.revokeObjectURL(url)
    ElMessage.success('导出已开始下载')
  } catch {
    /* 拦截器已提示 */
  } finally {
    exporting.value = false
  }
}

/**
 * 下拉「清理」两个动作：
 * - filtered：按当前筛选条件删（含 method/status/path/rule/since/until）
 * - all：删除本项目全部日志（更严格的二次确认）
 */
async function onClearCommand(cmd: 'filtered' | 'all' | 'expired') {
  if (cmd === 'expired') {
    try {
      const { data } = await cleanExpiredLogs(projectId.value)
      ElMessage.success(`已清理 ${data.deleted} 条过期日志`)
      await load()
    } catch {
      /* 未设保留期 400 由拦截器提示 */
    }
    return
  }
  if (cmd === 'filtered') {
    try {
      await ElMessageBox.confirm(
        '按当前筛选条件清理日志？此操作不可恢复',
        '清理筛选结果',
        { type: 'warning', confirmButtonText: '清理', cancelButtonText: '取消' },
      )
    } catch {
      return
    }
    const { data } = await clearLogs(projectId.value, normalize(filter))
    ElMessage.success(`已清理 ${data.deleted} 条日志`)
    clearSelection()
    await load()
    return
  }
  // 全部清空：不带任何筛选也不带 ids
  try {
    await ElMessageBox.confirm(
      '将清空本项目的全部调用日志，此操作不可恢复。是否继续？',
      '清空全部日志',
      {
        type: 'error',
        confirmButtonText: '清空全部',
        cancelButtonText: '取消',
        confirmButtonClass: 'el-button--danger',
      },
    )
  } catch {
    return
  }
  const { data } = await clearLogs(projectId.value, undefined)
  ElMessage.success(`已清空 ${data.deleted} 条日志`)
  clearSelection()
  await load()
}

</script>

<style scoped>

/* el-input-number 默认居中（is-center），与 el-input / el-select 的左对齐不一致，
   统一为左。本规则与 EP 的 `.el-input.is-center .el-input__inner` 特异度相同
   (0,3,0)，只能靠样式表先后顺序取胜 —— dev 与 prod 打包顺序不保证一致，
   故加 !important 断掉这个隐患。
   选择器从 .lg-filter-input 改为 .mp-query（控件已不用 .lg-filter-input 包着，
   但左对齐这件事与包它的类无关）。 */
.mp-query :deep(.el-input__inner) { text-align: left !important; }

/* 折叠开关（仍在模板里用，只是从标题行搬到了 .mp-head-r） */
/* ⚠️ 2026-10-11：.lg-filter-toggle 的样式整块删除，统一走 theme.css。
   原先这里是 `font-size:12px !important; padding:0 !important; height:auto`
   （配 link 型按钮的旧写法）—— 带 !important，把 theme.css 里两页统一的
   「☰ 图标 + 文字 + 普通按钮」规格全压掉了。结果调用日志的开关是纯文字
   link 样式，审计日志是普通按钮样式，两页不一致（用户实测发现）。
   scoped 样式的 !important 会跨作用域赢过全局样式，这是它能压住的根本原因。 */



/* 时间单行显示，不在日期空格处折行 */
.lg-time {
  white-space: nowrap;
  font-size: 12.5px;
  color: var(--el-text-color-regular);
  font-variant-numeric: tabular-nums;
}


.m-tag {
  font-size: 10px;
  font-weight: 700;
  padding: 1px 5px;
  border-radius: 3px;
  color: #fff;
}
.m-get { background: #67c23a; }
.m-post { background: #409eff; }
.m-put { background: #e6a23c; }
.m-delete { background: #f56c6c; }
.m-patch { background: #909399; }
.m-head, .m-options { background: #606266; }

/* 规则字段 label 旁的问号图标 + tooltip 文案 */
.lg-stub {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
}
/* 模板列查看按钮：紧凑，不撑行高 */
.lg-stub-go {
  padding: 0;
  min-height: 0;
}
.lg-stub-id {
  flex-shrink: 0;
  padding: 0 6px;
  border-radius: 4px;
  background: #ecf5ff;
  color: #409eff;
  font-family: var(--el-font-family-mono, monospace);
  font-weight: 600;
}
.lg-stub-name {
  color: #303133;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.lg-stub-empty {
  color: #c0c4cc;
}
.lg-api-name {
  font-size: 12px;
  color: #303133;
}
/* ⚠️ .lg-back-row / .lg-title 已随 .mp-* 骨架删除（2026-10-10 三轮）：
   标题改用全局 .mp-title，标题行那层 flex 容器由 .mp-head 承担。
   .lg-title 曾是「与全局 .page-title 对齐」的那个参照物（14px/600/token 色），
   现在五页共用同一个 .mp-title，不存在「两个地方要对齐」这件事了。 */
.lg-cd-arrow {
  margin-left: 4px;
  font-size: 12px;
}
</style>
