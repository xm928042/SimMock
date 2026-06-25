<!--
  调用日志列表 + 详情抽屉 + 手动清理。

  设计要点：
  - 过滤条件下沉到 LogFilter；列表分页；点击行打开详情抽屉
  - "清理"按钮二次确认；会带上当前筛选条件，仅清理可见集合
-->
<template>
  <div class="log-list">
    <header class="lg-head">
      <el-form :inline="true" :model="filter" class="filter-bar">
        <el-form-item label="方法">
          <el-select v-model="filter.method" placeholder="全部" clearable style="width: 110px">
            <el-option v-for="m in METHODS" :key="m" :label="m" :value="m" />
          </el-select>
        </el-form-item>
        <el-form-item label="状态">
          <el-input-number v-model="filter.status" :min="100" :max="599" :controls="false" style="width: 100px" />
        </el-form-item>
        <el-form-item label="路径包含">
          <el-input v-model="filter.path" placeholder="例如 /users" style="width: 200px" />
        </el-form-item>
        <el-form-item>
          <template #label>
            <span class="lg-rule-label">
              规则
              <el-tooltip placement="top" :show-after="100">
                <template #content>
                  <div class="lg-rule-tip">
                    <p><b>exact</b>：method + 完整 path 精确命中</p>
                    <p><b>template</b>：含路径参数（如 <code>/orders/{id}</code>）的接口被命中</p>
                    <p><b>regex</b>：path 使用正则匹配规则命中</p>
                    <p><b>not_matched</b>：未匹配到任何接口，走兜底 404</p>
                    <p><b>render_failed</b>：命中接口但模板渲染失败</p>
                  </div>
                </template>
                <el-icon class="lg-rule-icon"><question-filled /></el-icon>
              </el-tooltip>
            </span>
          </template>
          <el-select v-model="filter.matched_rule" placeholder="全部" clearable style="width: 130px">
            <el-option v-for="r in RULES" :key="r" :label="r" :value="r" />
          </el-select>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="loading" @click="onSearch">查询</el-button>
          <el-button @click="onReset">重置</el-button>
        </el-form-item>
      </el-form>
      <div class="lg-actions">
        <span class="lg-stats">共 {{ total }} 条</span>
        <el-popconfirm
          title="按当前筛选清理日志？此操作不可恢复"
          @confirm="onClear"
        >
          <template #reference>
            <el-button type="danger" plain>
              <el-icon><delete /></el-icon>清理
            </el-button>
          </template>
        </el-popconfirm>
      </div>
    </header>

    <el-table
      v-loading="loading"
      :data="rows"
      stripe
      height="100%"
      @row-click="onRowClick"
    >
      <el-table-column type="index" label="#" width="48" />
      <el-table-column prop="request_method" label="方法" width="80">
        <template #default="{ row }">
          <span :class="['m-tag', `m-${row.request_method.toLowerCase()}`]">
            {{ row.request_method }}
          </span>
        </template>
      </el-table-column>
      <el-table-column prop="request_path" label="路径" min-width="200" show-overflow-tooltip />
      <el-table-column prop="response_status" label="状态" width="80">
        <template #default="{ row }">
          <el-tag :type="row.response_status >= 500 ? 'danger' : row.response_status >= 400 ? 'warning' : 'success'" size="small">
            {{ row.response_status }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="matched_rule" label="规则" width="120" />
      <el-table-column prop="latency_ms" label="耗时(ms)" width="100" />
      <el-table-column prop="client_ip" label="客户端" width="140" />
      <el-table-column prop="created_at" label="时间" width="160">
        <template #default="{ row }">
          <span :title="row.created_at">{{ formatTime(row.created_at) }}</span>
        </template>
      </el-table-column>
    </el-table>

    <el-pagination
      class="lg-page"
      :current-page="filter.page"
      :page-size="filter.page_size"
      :total="total"
      layout="prev, pager, next, sizes, total"
      :page-sizes="[20, 50, 100, 200]"
      @current-change="onPage"
      @size-change="onSize"
    />

    <log-detail-drawer v-model:visible="detailOpen" :detail="detail" />
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { Delete, QuestionFilled } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

import {
  clearLogs,
  getLogDetail,
  listLogs,
  type LogBrief,
  type LogDetail,
  type LogFilter,
} from '@/api/logs'
import LogDetailDrawer from '@/components/workbench/LogDetailDrawer.vue'

const METHODS = ['GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'HEAD', 'OPTIONS']
const RULES = ['exact', 'template', 'regex', 'not_matched', 'render_failed']

const route = useRoute()
// 项目 id 跟着路由参数走，切项目时 watch 会重新触发 load。
// 之前直接 ``Number(route.params.id)`` 一次取值，路由变化时 projectId 不变，
// 会出现进了 B 项目还在拉 A 项目日志的诡异问题。
const projectId = computed(() => Number(route.params.id))

const filter = reactive<LogFilter>({
  method: undefined,
  status: undefined,
  path: undefined,
  matched_rule: undefined,
  page: 1,
  page_size: 50,
})

const rows = ref<LogBrief[]>([])
const total = ref(0)
const loading = ref(false)
const detail = ref<LogDetail | null>(null)
const detailOpen = ref(false)

onMounted(load)
// immediate:false 是为了不和 onMounted 重复拉一次
watch(() => route.params.id, load, { immediate: false })

async function load() {
  // 兜底：路由参数尚未就绪时直接返回，避免 NaN 进入查询
  if (!projectId.value || Number.isNaN(projectId.value)) return
  loading.value = true
  try {
    const { data } = await listLogs(projectId.value, normalize(filter))
    rows.value = data.items
    total.value = data.total
  } finally {
    loading.value = false
  }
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
  load()
}

function onReset() {
  Object.assign(filter, {
    method: undefined,
    status: undefined,
    path: undefined,
    matched_rule: undefined,
    page: 1,
  })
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

async function onClear() {
  const { data } = await clearLogs(projectId.value, normalize(filter))
  ElMessage.success(`已清理 ${data.deleted} 条日志`)
  await load()
}

/**
 * 时间格式化：后端 created_at 形如 `2026-06-24T08:31:57.250254`。
 * - 当天的日志只看时分秒（HH:mm:ss），减少视觉噪声
 * - 跨日 / 解析失败时回退成 MM-DD HH:mm:ss
 * 整列右侧 title 仍保留原始 ISO 字符串，方便复制
 */
function pad(n: number) {
  return n < 10 ? `0${n}` : String(n)
}
function formatTime(raw: string | null | undefined): string {
  if (!raw) return ''
  const d = new Date(raw)
  if (Number.isNaN(d.getTime())) return raw
  const now = new Date()
  const sameDay =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate()
  const hms = `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
  if (sameDay) return hms
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hms}`
}
</script>

<style scoped>
.log-list {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.lg-head {
  padding: 8px 12px;
  border-bottom: 1px solid #ebeef5;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.filter-bar :deep(.el-form-item) { margin-bottom: 4px; }

.lg-actions { display: flex; align-items: center; gap: 12px; }
.lg-stats { color: #909399; font-size: 13px; }

.lg-page {
  padding: 8px 12px;
  border-top: 1px solid #ebeef5;
  justify-content: flex-end;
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
.lg-rule-label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.lg-rule-icon {
  color: var(--mp-color-text-secondary, #909399);
  font-size: 14px;
  cursor: help;
}
.lg-rule-tip {
  max-width: 260px;
  font-size: 12px;
  line-height: 1.6;
}
.lg-rule-tip p { margin: 0; }
.lg-rule-tip code {
  padding: 0 4px;
  border-radius: 3px;
  background: rgba(255, 255, 255, 0.12);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
</style>
