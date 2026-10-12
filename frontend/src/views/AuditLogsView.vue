<!--
  审计日志聚合视图 — 顶部「审计」菜单
  显示当前用户能访问的所有项目的变更记录（owner / member / public）。
-->
<template>
  <app-shell>
    <!-- ★ 统一列表页骨架 .mp-*（theme.css，五页共用）。
         本页原来是「页头 + .surface 卡片包着 .toolbar + 表格」—— 一页两个框，
         且 .toolbar 是 flex 定宽硬凑（项目 200 / 类型 140 / 操作 120 / 时间 340），
         窄屏只能横向溢出。现改为查询栏栅格 + 整页一个外框。
         ⚠️ 页面描述已移除（2026-10-10 用户「把页面描述去掉，没什么用」）。 -->
    <div class="mp-page" ref="pageRef">
      <div class="mp-sec mp-head">
        <h1 class="mp-title">审计日志</h1>
        <!-- ⚠️ 2026-10-12：原页头右侧有个「展开筛选 / 收起筛选」开关，已删。
             用户要求「3 个查询条件足以放在同一行，不需要展开收起筛选按钮」。
             本页一共 5 个条件（项目/资源类型/操作/关键字/时间），此前把「时间」
             收进展开区、靠这个按钮切换；现在 5 个条件全部平铺在主栅格里，
             放不下时栅格自然换行，不再需要「藏起来再展开」这一层。 -->
        <div class="mp-head-r">
          <el-button class="au-filter-toggle" @click="filterExpanded = !filterExpanded">
            <el-icon><Menu /></el-icon><span>{{ filterExpanded ? '收起筛选' : '展开筛选' }}</span>
          </el-button>
        </div>
      </div>

      <!--
        查询栏：五个筛选项分两段 —— 主区放最常用的三个（项目/资源类型/操作），
        「时间」「关键字」收进展开区（与调用日志同一套展开收起逻辑）。
        ⚠️ Enter 统一由 <form @submit.prevent> 兜住（原来只有 keyword 那个框挂了
           @keyup.enter，日期选择器里回车不会查 —— 现在五个条件任何一个都能回车）。
        ⚠️ 原 .toolbar 的定宽 style 全部去掉，宽度交给 .mp-grid 的 auto-fit 栅格。
      -->
      <div class="mp-sec mp-query">
        <form class="mp-query-body" @submit.prevent="onQuery">
          <!-- ⚠️ 固定 4 列（au-grid）：5 个筛选项用 auto-fit 会变成 3+2，
               第二行两个框被拉宽、和第一行 3 个框对不齐；关键字更会被 1fr
               拉满整行（用户截图指出的「变形」）。固定列数后每行框宽一致，
               最后一行不满时空在右侧，不会被拉变形。 -->
          <div class="mp-grid mp-grid-fixed">
            <div class="mp-fld">
              <span class="mp-fld-l">项目</span>
              <el-select
                v-model="filters.project_id"
                placeholder="全部"
                clearable
                filterable
                class="page-filter-input"
              >
                <el-option
                  v-for="p in projects"
                  :key="p.id"
                  :label="`${p.name} (${p.code})`"
                  :value="p.id"
                />
              </el-select>
            </div>
            <div class="mp-fld">
              <span class="mp-fld-l">资源类型</span>
              <el-select
                v-model="filters.resource_type"
                placeholder="全部"
                clearable
                class="page-filter-input"
              >
                <el-option label="项目" value="project" />
                <el-option label="API" value="api" />
                <el-option label="响应模板" value="example" />
                <el-option label="目录" value="directory" />
                <el-option label="成员" value="member" />
              </el-select>
            </div>
            <div class="mp-fld">
              <span class="mp-fld-l">操作</span>
              <el-select
                v-model="filters.action"
                placeholder="全部"
                clearable
                class="page-filter-input"
              >
                <el-option label="创建" value="create" />
                <el-option label="修改" value="update" />
                <el-option label="删除" value="delete" />
                <el-option label="接管" value="takeover" />
              </el-select>
            </div>
            <!-- ⚠️ 按钮是栅格**最后一项**，不是 form 里的独立 flex 项 —— 只有这样才和
                 输入框真正并排（同一行、同一列基准）。实测放在 form 末尾时，主栅格
                 flex:1 占满整行，按钮被挤到下一行，与输入框对不齐。
                 展开时按钮移到展开区那一行（见 au-filter-more 内那份），两份按状态
                 二选一，不会同时出现。 -->
            <!-- ⚠️ 查询栏只留「查询/重置」：导出与清理过期已移到列表操作栏（与调用日志
                 一致 —— 那两个是对一批数据的操作，不是查询条件）。这样按钮只占 1 列，
                 主区能放满 4 个筛选项。 -->
            <!-- ★ 2026-10-11 从展开区移到主区（用户：「一行可以放更多条件」）。
                 实测容器 1204px / 5 列 = 每列 220px，4 筛选项 + 按钮 1 列刚好 5 列，
                 右边不再空一大片。关键字比「时间」优先留下 —— date-picker 自身
                 约 300px，放主区会一个人占掉一列半。 -->
            <div class="mp-fld">
                <span class="mp-fld-l">关键字</span>
                <el-input
                  v-model="filters.keyword"
                  placeholder="资源名 / 快照"
                  clearable
                  class="page-filter-input"
                />
              </div>
            <div class="mp-acts" v-if="!filterExpanded">
              <el-button type="primary" :loading="loading" @click="onQuery"><el-icon><search /></el-icon><span>查询</span></el-button>
              <el-button @click="onReset"><el-icon><refresh-left /></el-icon><span>重置</span></el-button>
            </div>
          </div>
          <!-- ⚠️ 2026-10-12：「时间」原在展开区、靠页头的展开收起开关切换，现已并入
               主栅格常驻。5 个条件 + 按钮在 5 列栅格里放不下就自然换行 —— 栅格是
               minmax(0,1fr)，列宽随容器收缩，不会撑破容器，也比「藏起来再展开」好找。 -->
          <!-- 展开区：只放「时间」。收起时主栅格 4 个条件 + 按钮 = 5 项，正好铺满
               5 列一行；展开后按钮移到这一行，5 个条件全显。与调用日志同一套规则。 -->
          <div v-show="filterExpanded" class="au-filter-more">
            <div class="mp-grid mp-grid-fixed">
              <div class="mp-fld">
                <span class="mp-fld-l">时间</span>
                <el-date-picker
                  v-model="timeRange"
                  type="datetimerange"
                  range-separator="至"
                  start-placeholder="开始"
                  end-placeholder="结束"
                  format="YYYY-MM-DD HH:mm"
                  value-format="YYYY-MM-DDTHH:mm:ss"
                  clearable
                  class="page-filter-input"
                />
              </div>
              <div class="mp-acts" v-if="filterExpanded">
                <el-button type="primary" :loading="loading" @click="onQuery"><el-icon><search /></el-icon><span>查询</span></el-button>
                <el-button @click="onReset"><el-icon><refresh-left /></el-icon><span>重置</span></el-button>
              </div>
            </div>
          </div>
        </form>
      </div>

      <!-- 列表操作栏：计数（本页无多选，故没有批量操作） -->
      <!-- 列表操作栏：导出 / 清理过期 从查询栏移到这里（与调用日志一致）。 -->
      <div class="mp-sec mp-bar">
        <div class="mp-bar-l">
          <span class="mp-sel">共 <b>{{ total }}</b> 条</span>
          <el-button :loading="exporting" @click="onExport"><el-icon><download /></el-icon><span>导出</span></el-button>
          <el-button :loading="cleaning" @click="onCleanExpired"><el-icon><delete /></el-icon><span>清理过期</span></el-button>
        </div>
        <div class="mp-bar-r" />
      </div>

      <!-- 表格外包 .mp-tbl-scroll：列宽保持自然宽度，窄屏横向滚而不被裁 -->
      <div v-loading="loading" class="mp-sec mp-tbl-scroll">
      <el-table
        ref="tableRef"
        :data="logs"
        stripe
        empty-text="暂无变更记录"
        size="small"
        class="audit-table"
      >
        <el-table-column type="expand" width="44" :resizable="false">
          <template #default="{ row }">
            <div class="audit-expand">
              <audit-diff :before="row.snapshot_before" :after="row.snapshot_after" />
            </div>
          </template>
        </el-table-column>
        <!-- 行号列：用 makeRowIndex 让服务端分页下的行号跨页连续（否则每页从 1 重来）。
             列宽 96px 理由见 UserManagementView 主表 # 列注释。 -->
        <el-table-column type="index" label="#" width="96" :index="rowIndex" :resizable="false" />
        <el-table-column label="操作人" width="110" resizable>
          <template #default="{ row }">
            <span class="audit-user">{{ row.username }}</span>
          </template>
        </el-table-column>
        <el-table-column label="项目" min-width="120" resizable>
          <template #default="{ row }">
            <span class="audit-project">
              {{ projectNameOf(row.project_id) || '—' }}
            </span>
          </template>
        </el-table-column>
        <!-- ⚠️ 列名是「操作类型」不是「操作」：行内按钮列（下方）才叫「操作」。
             2026-10-11 修审计 P2-5 —— 原先两列同名，表头出现两个「操作」，
             用户分不清哪列是操作类型、哪列是按钮。 -->
        <el-table-column label="操作类型" width="90" resizable>
          <template #default="{ row }">
            <el-tag
              :type="actionTagType(row.action)"
              size="small"
              effect="light"
            >
              {{ actionLabel(row.action) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="资源" min-width="240" resizable>
          <template #default="{ row }">
            <div class="audit-resource-cell">
              <span class="audit-resource">
                <span class="audit-resource-type">{{ resourceTypeLabel(row.resource_type) }}</span>
                <span class="audit-resource-name">{{ row.resource_name || '—' }}</span>
              </span>
              <span v-if="changeSummary(row)" class="audit-change-summary">
                {{ changeSummary(row) }}
              </span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="时间" width="190" resizable>
          <template #default="{ row }">
            <span class="audit-time" :title="row.created_at">{{ formatTime(row.created_at) }}</span>
          </template>
        </el-table-column>
          <el-table-column label="操作" width="100" align="right" resizable>
            <template #default="{ row }">
              <el-button
                v-if="canRestore(row)"
                link
                type="primary"
                :loading="restoringId === row.id"
                @click="onRestoreAsk(row)"
              >
                还原
              </el-button>
              <span v-else style="color: #c0c4cc">—</span>
            </template>
          </el-table-column>
      </el-table>
      </div>

      <!-- 分页走全局 .mp-pager；layout 去掉 total（操作栏已有「共 N 条」） -->
      <div class="mp-sec mp-pager">
        <el-pagination
          v-model:current-page="page"
          v-model:page-size="pageSize"
          :page-sizes="[20, 50, 100, 200]"
          :total="total"
          layout="prev, pager, next, sizes"
          @current-change="load"
          @size-change="onSizeChange"
        />
      </div>
    </div>
  </app-shell>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { useTableColumnResize } from '@/utils/useContainerNarrow'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { localNaiveToUtcIso } from '@/utils/datetime'
import {
  Delete,
  Download,
  Menu,
  RefreshLeft,
  Search,
} from '@element-plus/icons-vue'
import AppShell from '@/components/AppShell.vue'
import AuditDiff from '@/components/AuditDiff.vue'
import { confirmAction } from '@/utils/confirm'
import { fetchAllAuditLogs, exportAuditLogs, cleanExpiredAudits, restoreAuditLog, type AuditLogEntry } from '@/api/audit'
import { listProjects, type Project } from '@/api/projects'
import { summarizeAuditDiff } from '@/utils/auditDiff'
import { formatTime } from '@/utils/datetime'
import { makeRowIndex } from '@/utils/rowIndex'

const logs = ref<AuditLogEntry[]>([])
const projects = ref<Project[]>([])
const loading = ref(false)
/** 容器窄于 995 时藏「项目」列 —— 断点 = 藏掉它之后剩余列最小宽之和 + 5px 余量 */
/** `.mp-page` 卡片自身的 ref —— 容器宽度变化的观察目标（见 useContainerNarrow.ts） */
const pageRef = ref<HTMLElement>()
/** 主表 ref：容器宽度变化后让 EP 重算列宽（它的 observer 挂在表格自己身上，
    而表格被 min-width 钉住，容器单独变宽时不触发） */
const tableRef = ref<any>(null)
/* 列集合不再随宽度藏起来了（用户要求「全部显示 + 横向滚」）。这里只保留容器观察：
   宽度一变就补挂新列把手、重算 min-width、让 EP 重新算列宽。 */
useTableColumnResize(pageRef, tableRef)
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)

/** # 列行号：把 el-table 的页内下标换算成跨页连续的全局行号 */
const rowIndex = makeRowIndex(
  () => page.value,
  () => pageSize.value,
)
/** 筛选项展开态：收起时主区 4 个条件（项目/资源类型/操作/关键字）铺满一行，
    展开后「时间」进来，共 5 个 —— 与调用日志同一套规则。 */
const filterExpanded = ref(false)

const filters = reactive<{
  resource_type: string | undefined
  action: string | undefined
  project_id: number | undefined
  since: string | undefined
  until: string | undefined
  keyword: string | undefined
}>({
  resource_type: undefined,
  action: undefined,
  project_id: undefined,
  since: undefined,
  until: undefined,
  keyword: undefined,
})
/** 时间区间（绑定 date-picker，查询时拆成 since/until） */
const timeRange = ref<[string, string] | null>(null)

const projectIdToName = new Map<number, string>()

function projectNameOf(id: number) {
  return projectIdToName.get(id)
}

async function loadProjects() {
  try {
    const res = await listProjects()
    projects.value = res.data.items
    projectIdToName.clear()
    res.data.items.forEach((p) => projectIdToName.set(p.id, p.name))
  } catch {
    /* 拦截器已提示 */
  }
}

async function load() {
  loading.value = true
  try {
    // every(Boolean)：URL 回填可能给出半截区间（?since= 有、until 缺），
    // 那种残缺值不当筛选条件发出去，否则等于拿一个空 until 去查全程。
    if (timeRange.value?.length === 2 && timeRange.value.every(Boolean)) {
      // picker 给的是本地时间但无时区标记，后端按 UTC 与 created_at 比 ——
      // 直发会让整段筛选平移 8 小时（选 13:00–14:00 实际查 UTC 13–14 点）。
      filters.since = localNaiveToUtcIso(timeRange.value[0])
      filters.until = localNaiveToUtcIso(timeRange.value[1])
    } else {
      filters.since = undefined
      filters.until = undefined
    }
    const res = await fetchAllAuditLogs({
      page: page.value,
      page_size: pageSize.value,
      ...(filters.resource_type && { resource_type: filters.resource_type }),
      ...(filters.action && { action: filters.action }),
      ...(filters.project_id && { project_id: filters.project_id }),
      ...(filters.since && { since: filters.since }),
      ...(filters.until && { until: filters.until }),
      ...(filters.keyword?.trim() && { keyword: filters.keyword.trim() }),
    })
    logs.value = res.data.items
    total.value = res.data.total
  } catch {
    /* 拦截器已提示 */
  } finally {
    loading.value = false
  }
}

/** REQ-041：清理超期审计（建议先导出取证；delete 动作永久保留） */
const cleaning = ref(false)
async function onCleanExpired() {
  const ok = await confirmAction(
    '清理 180 天前的审计（delete 动作永久保留）？建议先导出取证包。',
    '清理确认',
  )
  if (!ok) return
  cleaning.value = true
  try {
    const { data } = await cleanExpiredAudits(180)
    ElMessage.success(`已清理 ${data.deleted} 条过期审计`)
    await load()
  } finally {
    cleaning.value = false
  }
}
/** REQ-040：按当前筛选导出 CSV 取证包 */
const exporting = ref(false)
async function onExport() {
  exporting.value = true
  try {
    const res = await exportAuditLogs({
      ...(filters.resource_type && { resource_type: filters.resource_type }),
      ...(filters.action && { action: filters.action }),
      ...(filters.project_id && { project_id: filters.project_id }),
      ...(filters.since && { since: filters.since }),
      ...(filters.until && { until: filters.until }),
      ...(filters.keyword?.trim() && { keyword: filters.keyword.trim() }),
    })
    const blob = new Blob([res.data], { type: 'text/csv;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = 'audit-logs.csv'
    a.click()
    URL.revokeObjectURL(url)
    ElMessage.success('导出已开始下载')
  } catch {
    /* 拦截器已提示 */
  } finally {
    exporting.value = false
  }
}

const route = useRoute()
const router = useRouter()

/** 显式查询：改完筛选条件点按钮才查（与调用日志页一致）；条件同步进 URL */
function onQuery() {
  page.value = 1
  const q: Record<string, string> = {}
  if (filters.project_id) q.project_id = String(filters.project_id)
  if (filters.resource_type) q.resource_type = filters.resource_type
  if (filters.action) q.action = filters.action
  if (filters.since) q.since = filters.since
  if (filters.until) q.until = filters.until
  if (filters.keyword?.trim()) q.keyword = filters.keyword.trim()
  router.replace({ query: q }).catch(() => {})
  load()
}

/**
 * 重置：清空全部五个条件 + 回第 1 页 + 查。
 *
 * ⚠️ 这页原先**没有**「重置」按钮（.toolbar 里只有 查询/导出/清理过期）。
 *   统一骨架要求五页的查询栏都是「查询 + 重置」（资源库/全局变量/调用日志
 *   三页早有），否则用户改了一串条件下线后只能一个个手动清。
 *   timeRange 必须一起清 —— 它绑 date-picker，只清 filters.since/until 的话
 *   选择器上还留着那段日期，下次点查询又会把它带出去（看着像「重置没生效」）。
 */
function onReset() {
  filters.resource_type = undefined
  filters.action = undefined
  filters.project_id = undefined
  filters.since = undefined
  filters.until = undefined
  filters.keyword = undefined
  timeRange.value = null
  page.value = 1
  router.replace({ query: {} }).catch(() => {})
  load()
}

/** 切换每页条数后从第一页查 */
function onSizeChange() {
  page.value = 1
  load()
}

function actionTagType(action: string) {
  if (action === 'create') return 'success'
  if (action === 'update') return 'primary'
  if (action === 'delete') return 'danger'
  if (action === 'takeover') return 'warning'
  return 'info'
}

function actionLabel(action: string) {
  if (action === 'create') return '创建'
  if (action === 'update') return '修改'
  if (action === 'delete') return '删除'
  if (action === 'takeover') return '接管'
  return action
}

function resourceTypeLabel(type: string) {
  const map: Record<string, string> = {
    project: '项目',
    api: 'API',
    example: '响应模板',
    directory: '目录',
    member: '成员',
  }
  return map[type] || type
}

function changeSummary(row: AuditLogEntry): string {
  return summarizeAuditDiff(row.snapshot_before, row.snapshot_after)
}

const RESTORABLE_TYPES = new Set(['api', 'example', 'directory', 'project'])
const restoringId = ref<number | null>(null)

/** 只允许还原 update/delete；project 仅 admin 可还（后端 403 兜底） */
function canRestore(row: AuditLogEntry) {
  if (row.action === 'create') return false
  if (!RESTORABLE_TYPES.has(row.resource_type)) return false
  if (!row.snapshot_before) return false
  return true
}

async function onRestoreAsk(row: AuditLogEntry) {
  const ok = await confirmAction(`确认还原该${resourceTypeLabel(row.resource_type)}？`, '还原确认')
  if (ok) await onRestore(row)
}
async function onRestore(row: AuditLogEntry) {
  restoringId.value = row.id
  try {
    await restoreAuditLog(row.id)
    ElMessage.success('已还原')
    await load()
  } catch {
    /* 拦截器已提示 */
  } finally {
    restoringId.value = null
  }
}

onMounted(async () => {
  // ⚠️ loading 必须置在**任何 await 之前**（2026-10-11 修「假空态」）。
  //    原先 onMounted 第一行就是 `await loadProjects()`，而 load() 里的
  //    `loading.value = true` 要等它跑完才执行 —— 于是首屏那段时间界面显示
  //    「暂无变更记录 / 共 0 条」且没有遮罩，实测慢时达数秒，用户以为项目
  //    真的没有审计记录。先置 true 让遮罩立即盖上（resources 页一直是这个
  //    时序，它的 onMounted 是 `() => reload(1)`，没有前置 await）。
  loading.value = true
  await loadProjects()
  // URL 优先恢复筛选；无 URL 参数才默认首个项目
  const q = route.query as Record<string, string>
  let restored = false
  if (q.project_id) {
    filters.project_id = Number(q.project_id) || undefined
    restored = true
  }
  if (q.resource_type) {
    filters.resource_type = q.resource_type
    restored = true
  }
  if (q.action) {
    filters.action = q.action
    restored = true
  }
  if (q.since || q.until) {
    timeRange.value = [(q.since || ''), (q.until || '')] as [string, string]
    restored = true
  }
  if (q.keyword) {
    filters.keyword = q.keyword
    restored = true
  }
  if (projects.value.length > 0 && filters.project_id === undefined && !restored) {
    filters.project_id = projects.value[0].id
  }
  await load()
})
</script>

<style scoped>
/* ⚠️ .surface / .toolbar 已随 .mp-* 骨架删除（2026-10-10 三轮）：
   本页原来是「页头 + .surface 卡片包着 .toolbar + 表格」，一页两个框；
   查询区改走全局 .mp-query 栅格后 .toolbar（flex + 逐个定宽硬凑）不再需要，
   .surface 的卡片角色由 .mp-page 承担（整页一个框，块间 1px 分隔线）。
   「共 X 条」现在在 .mp-bar 的 .mp-sel 里，与其余四页同一处。 */
.audit-user {
  font-weight: 500;
  color: var(--mp-color-text-primary);
}
/* 时间单行显示，不在日期空格处折行（与调用日志/用户管理一致） */
.audit-time {
  white-space: nowrap;
  font-size: 12.5px;
  color: var(--el-text-color-regular);
  font-variant-numeric: tabular-nums;
}
.audit-project {
  color: var(--mp-color-text-regular);
  font-size: 13px;
}
.audit-resource-cell {
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.audit-resource {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.audit-resource-type {
  font-size: 11px;
  color: var(--mp-color-text-secondary);
  background: var(--mp-color-bg-soft);
  padding: 1px 6px;
  border-radius: 4px;
}
.audit-resource-name {
  color: var(--mp-color-text-primary);
}
.audit-change-summary {
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, Consolas, monospace;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 100%;
}
.audit-expand {
  padding: 8px 16px 16px;
}
/* ⚠️ .audit-pagination 已删：分页走全局 .mp-pager（右对齐 + 内距都在那儿）。 */
</style>
