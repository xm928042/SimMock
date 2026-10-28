<!--
  调用统计（WP5）：把日志表里已有的 status/latency/api_id/example_id 聚合成
  可行动的指标——QPS、错误率、P95、404 Top、慢接口、僵尸 Stub。
  刻意不引入图表库：用 CSS 柱状条，首屏体积和依赖都更小。
-->
<template>
  <div class="mp-page">
    <div class="mp-sec mp-head">
      <h1 class="mp-title">调用统计</h1>
      <div class="mp-head-r">
        <el-select v-model="range" style="width: 130px" @change="load">
          <el-option label="最近 1 小时" value="1h" />
          <el-option label="最近 24 小时" value="24h" />
          <el-option label="最近 7 天" value="7d" />
          <el-option label="最近 30 天" value="30d" />
        </el-select>
        <el-button :loading="loading" @click="load">
          <el-icon><Refresh /></el-icon><span>刷新</span>
        </el-button>
      </div>
    </div>

    <!-- ⚠️ stats-scroll 是必须的：.mp-page 锁了 max-height + overflow:hidden
         （见 theme.css .mp-page 注释「卡片最高一屏，超出由表格内部滚」）。
         统计页内容天然比日志页高（5 卡片 + 趋势图 + 两张并排表 + 一张全宽表），
         1440×900 下实测超出 873px。不给它本地滚动的话，那 873px 是被 hidden
         **直接切掉**的 —— 趋势图下半、状态码分布、未命中路径、最慢接口表
         全部不可达，且页面自身不出现任何滚动条（documentElement.scrollHeight
         被祖先的 hidden 掩盖，读数是 900，看不出问题）。 -->
    <div class="mp-sec stats-body stats-scroll" v-loading="loading">
      <el-alert
        v-if="error"
        :title="error"
        type="error"
        :closable="false"
        show-icon
        class="stats-alert"
      />

      <template v-else-if="stats">
        <div class="stats-grid">
          <div class="stat-card">
            <div class="stat-label">总请求</div>
            <div class="stat-num">{{ stats.summary.total.toLocaleString() }}</div>
            <div class="stat-sub">命中 {{ stats.summary.matched.toLocaleString() }} · 未命中 {{ stats.summary.unmatched.toLocaleString() }}</div>
          </div>
          <div class="stat-card">
            <div class="stat-label">平均 QPS</div>
            <div class="stat-num">{{ stats.summary.qps.toFixed(2) }}</div>
            <div class="stat-sub">按所选时间范围均摊</div>
          </div>
          <div class="stat-card">
            <div class="stat-label">5xx 错误率</div>
            <div class="stat-num" :class="{ 'stat-bad': stats.summary.error_rate > 0.01 }">
              {{ (stats.summary.error_rate * 100).toFixed(2) }}%
            </div>
            <div class="stat-sub">{{ stats.summary.errors.toLocaleString() }} 次 5xx</div>
          </div>
          <div class="stat-card">
            <div class="stat-label">P95 耗时</div>
            <div class="stat-num">{{ formatMs(stats.summary.p95_ms) }}</div>
            <div class="stat-sub">P50 {{ formatMs(stats.summary.p50_ms) }} · P99 {{ formatMs(stats.summary.p99_ms) }}</div>
          </div>
          <div class="stat-card">
            <div class="stat-label">未命中</div>
            <div class="stat-num" :class="{ 'stat-warn': stats.summary.unmatched > 0 }">
              {{ stats.summary.unmatched.toLocaleString() }}
            </div>
            <div class="stat-sub">可能是缺 Mock 或路径写错</div>
          </div>
        </div>

        <section class="stats-sec">
          <div class="stats-sec-head">
            <h2>请求趋势</h2>
            <span class="stats-hint">每个点：总请求 / 其中 5xx；悬停看详情</span>
          </div>
          <div v-if="stats.timeline.length" class="timeline">
            <div
              v-for="p in stats.timeline"
              :key="p.bucket"
              class="tl-col"
              :title="`${formatBucket(p.bucket)}：总 ${p.total}，5xx ${p.errors}，未命中 ${p.unmatched}`"
            >
              <div class="tl-track">
                <div class="tl-bar" :style="{ height: barHeight(p.total) }"></div>
                <div class="tl-err" :style="{ height: barHeight(p.errors) }"></div>
              </div>
              <div class="tl-label">{{ formatBucket(p.bucket) }}</div>
            </div>
          </div>
          <el-empty v-else description="所选范围没有请求" :image-size="60" />
        </section>

        <div class="stats-two">
          <section class="stats-sec">
            <div class="stats-sec-head"><h2>状态码分布</h2></div>
            <el-table :data="stats.status_codes" size="small" empty-text="暂无数据">
              <el-table-column prop="status" label="状态码" width="100">
                <template #default="{ row }">
                  <el-tag :type="statusType(row.status)" size="small">{{ row.status }}</el-tag>
                </template>
              </el-table-column>
              <el-table-column prop="count" label="次数" />
              <el-table-column label="占比" width="100">
                <template #default="{ row }">{{ percent(row.count, stats.summary.total) }}</template>
              </el-table-column>
            </el-table>
          </section>

          <section class="stats-sec">
            <div class="stats-sec-head">
              <h2>未命中路径 Top 10</h2>
              <span class="stats-hint">优先补这些 Mock</span>
            </div>
            <el-table :data="stats.top_unmatched" size="small" empty-text="没有未命中，很好">
              <el-table-column prop="path" label="路径" min-width="180" show-overflow-tooltip />
              <el-table-column prop="count" label="次数" width="90" />
            </el-table>
          </section>
        </div>

        <section class="stats-sec">
          <div class="stats-sec-head">
            <h2>最慢接口 Top 10</h2>
            <span class="stats-hint">按平均耗时排序，含模板渲染与延迟策略</span>
          </div>
          <el-table :data="stats.top_slow" size="small" empty-text="暂无数据">
            <el-table-column prop="api_name" label="接口" min-width="140">
              <template #default="{ row }">{{ row.api_name || `#${row.api_id}` }}</template>
            </el-table-column>
            <el-table-column prop="method" label="方法" width="80" />
            <el-table-column prop="path" label="请求路径" min-width="180" show-overflow-tooltip />
            <el-table-column prop="count" label="次数" width="80" />
            <el-table-column label="平均" width="90">
              <template #default="{ row }">{{ formatMs(row.avg_ms) }}</template>
            </el-table-column>
            <el-table-column label="最大" width="90">
              <template #default="{ row }">{{ formatMs(row.max_ms) }}</template>
            </el-table-column>
          </el-table>
        </section>

        <section class="stats-sec">
          <div class="stats-sec-head">
            <h2>僵尸 Stub（所选范围从未命中）</h2>
            <span class="stats-hint">考虑删除，或补一条测试覆盖</span>
          </div>
          <el-table :data="stats.never_hit_stubs" size="small" empty-text="所有 Stub 都命中过">
            <el-table-column prop="name" label="Stub" min-width="160" />
            <el-table-column prop="api_name" label="所属接口" min-width="140">
              <template #default="{ row }">{{ row.api_name || `#${row.api_id}` }}</template>
            </el-table-column>
            <el-table-column prop="method" label="方法" width="80" />
            <el-table-column prop="path" label="路径" min-width="180" show-overflow-tooltip />
          </el-table>
        </section>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
// 同 ProjectVarsView / AssetLibraryView：声明只为吃掉 WorkbenchView 经 router-view
// 透传的 @api-basic-saved，避免 fragment 根节点下的 extraneous non-emits listener 告警。
// 本页不会 emit 该事件。
defineEmits<{ (e: 'api-basic-saved'): void }>()
import { onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { Refresh } from '@element-plus/icons-vue'
import { getLogStats, type LogStatsResponse } from '@/api/logs'

const route = useRoute()
const projectId = Number(route.params.id)
const range = ref<'1h' | '24h' | '7d' | '30d'>('24h')
const loading = ref(false)
const error = ref('')
const stats = ref<LogStatsResponse | null>(null)

const RANGE_HOURS: Record<string, number> = { '1h': 1, '24h': 24, '7d': 168, '30d': 720 }

async function load() {
  loading.value = true
  error.value = ''
  try {
    const until = new Date()
    const since = new Date(until.getTime() - RANGE_HOURS[range.value] * 3600_000)
    const { data } = await getLogStats(projectId, {
      since: since.toISOString(),
      until: until.toISOString(),
    })
    stats.value = data
  } catch (e: any) {
    error.value = e?.response?.data?.message || e?.message || '统计加载失败'
  } finally {
    loading.value = false
  }
}

function barHeight(v: number): string {
  const max = Math.max(1, ...(stats.value?.timeline.map((p) => p.total) || [1]))
  return `${Math.max(v > 0 ? 3 : 0, Math.round((v / max) * 100))}%`
}

function formatMs(v?: number | null): string {
  if (v === null || v === undefined) return '—'
  return v >= 1000 ? `${(v / 1000).toFixed(2)}s` : `${Math.round(v)}ms`
}

function formatBucket(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const mm = String(d.getMonth() + 1).padStart(2, '0')
  const dd = String(d.getDate()).padStart(2, '0')
  if (stats.value?.bucket === 'day') return `${mm}-${dd}`
  return `${mm}-${dd} ${String(d.getHours()).padStart(2, '0')}:00`
}

function percent(n: number, total: number): string {
  return total ? `${((n / total) * 100).toFixed(1)}%` : '0%'
}

function statusType(status: number): 'success' | 'warning' | 'danger' | 'info' {
  if (status >= 500) return 'danger'
  if (status >= 400) return 'warning'
  if (status >= 300) return 'info'
  return 'success'
}

onMounted(load)
</script>

<style scoped>
/* ⚠️ stats-scroll 与 .mp-tbl-scroll 同一套口径（flex:1 1 auto + min-height:0
   + overflow:auto），不是新发明：.mp-page 已锁 max-height + overflow:hidden，
   统计页必须自己成为那个滚动区，否则超出部分被 hidden 直接切掉、不可达。
   2026-10-28 实测：不加这条，1440×900 下 .stats-body 高 1633px、.mp-page
   scrollHeight 1721 vs 高 848 —— 873px 内容用户没有任何办法看到，
   而 documentElement.scrollHeight 仍是 900（被祖先 hidden 掩盖），看不出异常。
   shrink 必须是 1 而不是 0：0 表示"内容再高也不压缩"，会把整张卡片顶出视口。 */
.stats-body.stats-scroll {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior-x: contain;
}
.stats-body { padding: 16px; }
.stats-alert { margin-bottom: 12px; }
.stats-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 12px;
  margin-bottom: 18px;
}
.stat-card {
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;
  padding: 14px;
  background: var(--el-bg-color);
}
.stat-label { color: var(--el-text-color-secondary); font-size: 12px; }
.stat-num { font-size: 26px; font-weight: 600; margin: 6px 0 4px; font-variant-numeric: tabular-nums; }
.stat-num.stat-bad { color: var(--el-color-danger); }
.stat-num.stat-warn { color: var(--el-color-warning); }
.stat-sub { color: var(--el-text-color-secondary); font-size: 12px; }
.stats-sec { margin-bottom: 18px; }
.stats-sec-head { display: flex; align-items: baseline; gap: 10px; margin-bottom: 8px; }
.stats-sec-head h2 { font-size: 14px; font-weight: 600; margin: 0; }
.stats-hint { color: var(--el-text-color-secondary); font-size: 12px; }
.timeline { display: flex; align-items: flex-end; gap: 2px; height: 150px; overflow-x: auto; padding: 4px 0; }
.tl-col { flex: 1; min-width: 10px; height: 100%; display: flex; flex-direction: column; justify-content: flex-end; }
.tl-track { position: relative; height: 120px; display: flex; align-items: flex-end; }
.tl-bar { width: 100%; background: var(--el-color-primary-light-3); border-radius: 2px 2px 0 0; min-height: 2px; }
.tl-err { position: absolute; bottom: 0; left: 0; width: 100%; background: var(--el-color-danger); border-radius: 0 0 0 0; min-height: 0; }
.tl-label { font-size: 10px; color: var(--el-text-color-secondary); white-space: nowrap; overflow: hidden; text-align: center; margin-top: 4px; }
.stats-two { display: grid; grid-template-columns: 1fr 1fr; gap: 18px; }
@media (max-width: 1100px) {
  .stats-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .stats-two { grid-template-columns: 1fr; }
}
</style>
