<!--
  调用统计（WP5）：把日志表里已有的 status/latency/api_id/example_id 聚合成
  可行动的指标——QPS、错误率、P95、404 Top、慢接口、僵尸 Stub。
  刻意不引入图表库：用 CSS 柱状条，首屏体积和依赖都更小。
-->
<template>
  <div class="mp-page">
    <div class="mp-sec mp-head">
      <h1 class="mp-title">{{ t('logs.statsTitle') }}</h1>
      <div class="mp-head-r">
        <!-- 2026-10-29（用户：「改成日期时间，可以选择时间范围的那种」）：
             固定四档下拉 → 日期时间范围选择器。四档保留为快捷项
             （shortcuts），点一下仍是原来那四个范围，但要查任意区间
             （比如「昨天下班到今早上班」）现在也能选。
             ⚠️ :clearable="false" 是必须的：清空后 v-model 变 null，
                load() 就没有区间可用；统计页没有「全部时间」这个语义
                （数据量随项目生命周期增长，不给上界会扫全表）。
             ⚠️ 时区：date-picker 给的是本地 Date，toISOString() 转 UTC，
                与改动前 `new Date().toISOString()` 的口径一致。 -->
        <el-date-picker
          v-model="range"
          type="datetimerange"
          :shortcuts="RANGE_SHORTCUTS"
          :range-separator="t('logs.rangeSeparator')"
          :start-placeholder="t('logs.startTime')"
          :end-placeholder="t('logs.endTime')"
          :clearable="false"
          class="stats-range"
          @change="load"
        />
        <el-button :loading="loading" @click="load">
          <el-icon><Refresh /></el-icon><span>{{ t('common.action.refresh') }}</span>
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
            <div class="stat-label">{{ t('logs.totalRequests') }}</div>
            <div class="stat-num">{{ stats.summary.total.toLocaleString() }}</div>
            <div class="stat-sub">{{ t('logs.hitSummary', { hit: stats.summary.matched.toLocaleString(), miss: stats.summary.unmatched.toLocaleString() }) }}</div>
          </div>
          <div class="stat-card">
            <div class="stat-label">{{ t('logs.avgQps') }}</div>
            <div class="stat-num">{{ stats.summary.qps.toFixed(2) }}</div>
            <div class="stat-sub">{{ t('logs.qpsHint') }}</div>
          </div>
          <div class="stat-card">
            <div class="stat-label">{{ t('logs.errRate') }}</div>
            <div class="stat-num" :class="{ 'stat-bad': stats.summary.error_rate > 0.01 }">
              {{ (stats.summary.error_rate * 100).toFixed(2) }}%
            </div>
            <div class="stat-sub">{{ t('logs.errCount', { n: stats.summary.errors.toLocaleString() }) }}</div>
          </div>
          <div class="stat-card">
            <div class="stat-label">{{ t('logs.p95') }}</div>
            <div class="stat-num">{{ formatMs(stats.summary.p95_ms) }}</div>
            <div class="stat-sub">P50 {{ formatMs(stats.summary.p50_ms) }} · P99 {{ formatMs(stats.summary.p99_ms) }}</div>
          </div>
          <div class="stat-card">
            <div class="stat-label">{{ t('logs.unmatched') }}</div>
            <div class="stat-num" :class="{ 'stat-warn': stats.summary.unmatched > 0 }">
              {{ stats.summary.unmatched.toLocaleString() }}
            </div>
            <div class="stat-sub">{{ t('logs.unmatchedHint') }}</div>
          </div>
        </div>

        <section class="stats-sec">
          <div class="stats-sec-head">
            <h2>{{ t('logs.trend') }}</h2>
            <span class="stats-hint">{{ t('logs.trendHint') }}</span>
          </div>
          <div v-if="stats.timeline.length" class="timeline">
            <div
              v-for="p in stats.timeline"
              :key="p.bucket"
              class="tl-col"
              :title="t('logs.trendPoint', { time: formatBucket(p.bucket), total: p.total, errors: p.errors, unmatched: p.unmatched })"
            >
              <div class="tl-track">
                <div class="tl-bar" :style="{ height: barHeight(p.total) }"></div>
                <div class="tl-err" :style="{ height: barHeight(p.errors) }"></div>
              </div>
              <div class="tl-label">{{ formatBucket(p.bucket) }}</div>
            </div>
          </div>
          <el-empty v-else :description="t('logs.emptyRange')" :image-size="60" />
        </section>

        <div class="stats-two">
          <section class="stats-sec">
            <div class="stats-sec-head"><h2>{{ t('logs.statusDist') }}</h2></div>
            <el-table :data="stats.status_codes" size="small" :empty-text="t('logs.noData')">
              <el-table-column prop="status" :label="t('logs.statusCode')" width="100">
                <template #default="{ row }">
                  <el-tag :type="statusType(row.status)" size="small">{{ row.status }}</el-tag>
                </template>
              </el-table-column>
              <el-table-column prop="count" :label="t('logs.count')" />
              <el-table-column :label="t('logs.share')" width="100">
                <template #default="{ row }">{{ percent(row.count, stats.summary.total) }}</template>
              </el-table-column>
            </el-table>
          </section>

          <section class="stats-sec">
            <div class="stats-sec-head">
              <h2>{{ t('logs.topUnmatched') }}</h2>
              <span class="stats-hint">{{ t('logs.topUnmatchedHint') }}</span>
            </div>
            <el-table :data="stats.top_unmatched" size="small" :empty-text="t('logs.noUnmatched')">
              <el-table-column prop="path" :label="t('logs.path')" min-width="180" show-overflow-tooltip />
              <el-table-column prop="count" :label="t('logs.count')" width="90" />
            </el-table>
          </section>
        </div>

        <!-- 2026-10-29（用户：「调用统计里面也不要展示接口列表，保持和调用日志
             等目录页一样」）：删掉「最慢接口 Top 10」与「僵尸 Stub」两张表。
             它们都是**接口维度的明细列表** —— 那是调用日志页的职责（那边有完整
             筛选、分页、请求详情）。统计页只留聚合：指标卡 / 趋势 / 状态码分布 /
             未命中路径（后者是「该补哪些 Mock」的行动项，不是接口清单）。 -->
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
// 同 ProjectVarsView / AssetLibraryView：声明只为吃掉 WorkbenchView 经 router-view
// 透传的 @api-basic-saved，避免 fragment 根节点下的 extraneous non-emits listener 告警。
// 本页不会 emit 该事件。
defineEmits<{ (e: 'api-basic-saved'): void }>()
import { userFacingErrorText } from '@/utils/errorText'
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { Refresh } from '@element-plus/icons-vue'
import { getLogStats, type LogStatsResponse } from '@/api/logs'

const { t } = useI18n()
const route = useRoute()
const projectId = Number(route.params.id)
const HOUR = 3600_000
/** 选中的时间区间。默认最近 24 小时（与改动前的默认档一致）。 */
const range = ref<[Date, Date]>([new Date(Date.now() - 24 * HOUR), new Date()])
const loading = ref(false)
const error = ref('')
const stats = ref<LogStatsResponse | null>(null)

/** 快捷项：保留改动前那四档，点一下即得同一区间（省掉手选两次的力气）。 */
const RANGE_SHORTCUTS = computed(() => [
  { text: t('logs.range1h'), value: () => [new Date(Date.now() - HOUR), new Date()] },
  { text: t('logs.range24h'), value: () => [new Date(Date.now() - 24 * HOUR), new Date()] },
  { text: t('logs.range7d'), value: () => [new Date(Date.now() - 168 * HOUR), new Date()] },
  { text: t('logs.range30d'), value: () => [new Date(Date.now() - 720 * HOUR), new Date()] },
])

async function load() {
  loading.value = true
  error.value = ''
  try {
    // clearable=false + shortcuts 保证 range 始终是 [Date, Date]；
    // 万一被外部置空（比如将来的路由回填），退回最近 24 小时而不是崩掉。
    const [since, until] = range.value ?? [new Date(Date.now() - 24 * HOUR), new Date()]
    const { data } = await getLogStats(projectId, {
      since: since.toISOString(),
      until: until.toISOString(),
    })
    stats.value = data
  } catch (e: any) {
    error.value = userFacingErrorText(e) || t('logs.loadFailed')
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
/* 日期范围选择器：360px 是 EP 双日期框的舒适宽（两个 YYYY-MM-DD HH:mm:ss
   各约 140px + 分隔符 + 图标）。窄屏用 min() 收，避免把页头的「刷新」挤下去。 */
.stats-range { width: min(360px, 46vw); }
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
