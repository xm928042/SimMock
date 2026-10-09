<!--
  全局变量页：项目级手动变量的独立管理页，复用 bank-variables 接口。
  2026-10-10 改版：加变量名查询 + 分页，页头/筛选行改用全局样式类。

  约定：
  - 值列默认调 masked=true，显示掩码；“查看”拉明文（成员权限，403 则 toast）。
  - 新建/编辑/删除走既有 bank-variables 接口；来源列只读展示，不可编辑。
  - 编辑时若值尚未明文，先拉明文再开弹窗，避免把掩码串当真值存回去。
    ⚠️ 列表端点已分页（2026-10-10），所以「拉明文」要**翻页找**那一行，
    只取第 1 页会把第 3 页的变量误判成「取不到明文」——见 ensurePlaintext。
  - 列表是服务端分页（PAGE_SIZE=20）：筛选在**后端**做，前端只筛当前这页
    是错的（total 还是未筛前的数，翻页会漏项）。见 api/bank.ts 的 listVariables。
  - 切页/查询/重置**不清空**明文缓存（revealedIds / plainCache 按 id 存）：
    用户翻页是为了看别的变量，不是为了丢明文。只有三种情况会清：换项目
    （id 会撞车，见 watch）、编辑保存、删除。
  - 页头没有「刷新」按钮：查询/重置已经覆盖重取的需求（与资源库页同一处置）。
-->
<template>
  <div class="vars-page">
    <!-- 标题与副标题上下堆叠（`.page-header` / `.page-title` / `.page-subtitle`
         是 styles/theme.css 的全局类，本页不自带副本——各页各抄一份正是
         「标题规格分叉」的成因，见 page-style.test.mts 的负向守卫。 -->
    <header class="page-header">
      <div>
        <h1 class="page-title">全局变量</h1>
        <p class="page-subtitle">模板用 ${vars.project.名} 引用，值掩码显示</p>
      </div>
      <div class="vars-actions">
        <el-button v-if="canEdit" size="small" type="primary" @click="openDialog()">
          <el-icon><plus /></el-icon><span>新建变量</span>
        </el-button>
      </div>
    </header>

    <!--
      筛选行（照资源库页）：一个变量名框 + 「查询」「重置」。

      触发规则（与资源库页一致，「点了才查」）：
        · Enter      → 查（保留快捷键）
        · 改字 / ✕   → **不查**（条件已填好，等点查询；自动查会让用户搞不清
                       当前列表对应哪组条件）
        · 点「查询」  → 查（回第 1 页）
        · 点「重置」  → 清空关键词 + 回第 1 页 + 查
      不用 label：只有一个筛选项，placeholder 已经说明。
    -->
    <el-form :inline="true" class="page-filters" @submit.prevent>
      <el-form-item>
        <el-input
          v-model="keyword"
          placeholder="搜索变量名"
          clearable
          class="page-filter-input"
          @keyup.enter="onQuery()"
        />
      </el-form-item>
      <el-form-item class="filter-actions">
        <el-button type="primary" size="small" :loading="loading" @click="onQuery()">
          <el-icon><search /></el-icon><span>查询</span>
        </el-button>
        <el-button size="small" @click="onResetFilters">
          <el-icon><refresh-left /></el-icon><span>重置</span>
        </el-button>
      </el-form-item>
    </el-form>

    <el-table :data="rows" v-loading="loading" size="small" border row-key="id">
      <el-table-column prop="name" label="变量名" min-width="140" />
      <el-table-column label="值" min-width="220" show-overflow-tooltip>
        <template #default="{ row }">
          <span class="vars-value">{{ displayValue(row) }}</span>
          <el-button
            link
            type="primary"
            size="small"
            :loading="revealingId === row.id"
            @click="toggleReveal(row)"
          >
            {{ revealedIds.has(row.id) ? '隐藏' : '查看' }}
          </el-button>
        </template>
      </el-table-column>
      <el-table-column label="来源" width="110">
        <template #default="{ row }">
          <span>{{ row.source || '手动' }}</span>
        </template>
      </el-table-column>
      <el-table-column label="更新时间" width="170">
        <template #default="{ row }">
          <span v-if="row.updated_at" :title="row.updated_at">{{ formatTime(row.updated_at) }}</span>
          <span v-else class="vars-empty">—</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="130" fixed="right" align="center">
        <template #default="{ row }">
          <div class="vars-ops">
            <el-tooltip v-if="canEdit" content="编辑" placement="top">
              <button type="button" class="vars-op" @click="openDialog(row)">
                <el-icon :size="18"><edit /></el-icon>
              </button>
            </el-tooltip>
            <el-tooltip v-if="canEdit" content="删除" placement="top">
              <button type="button" class="vars-op is-danger" @click="onDelete(row)">
                <el-icon :size="18"><delete /></el-icon>
              </button>
            </el-tooltip>
            <span v-if="!canEdit" class="vars-empty">只读</span>
          </div>
        </template>
      </el-table-column>
    </el-table>

    <!-- 页长固定 20，不开 sizes：变量是人工维护的项目级数据，
         「一个项目几十上百条就到头」，改档位的收益抵不上多一个控件。 -->
    <el-pagination
      class="vars-page-bar"
      layout="prev, pager, next, total"
      :total="total"
      :page-size="PAGE_SIZE"
      :current-page="page"
      @current-change="onPageChange"
    />

    <!-- 新建/编辑对话框：三字段 + 来源只读行（照抄 DataBankDrawer 变量弹窗） -->
    <el-dialog
      v-model="dialogVisible"
      :title="form.id ? '编辑变量' : '新建变量'"
      width="480px"
      :close-on-click-modal="false"
    >
      <el-form ref="formRef" :model="form" :rules="rules" label-width="80px" size="small">
        <el-form-item label="变量名" prop="name">
          <el-input v-model="form.name" placeholder="字母开头，含字母/数字/下划线" maxlength="100" :disabled="!!form.id" />
        </el-form-item>
        <el-form-item label="值" prop="value">
          <el-input v-model="form.value" type="textarea" :rows="3" />
        </el-form-item>
        <el-form-item label="备注" prop="description">
          <el-input v-model="form.description" type="textarea" :rows="2" maxlength="500" />
        </el-form-item>
        <el-form-item v-if="form.id" label="来源">
          <span class="vars-ro">{{ editingSource || '手动' }}（只读）</span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button size="small" @click="dialogVisible = false">取消</el-button>
        <el-button size="small" type="primary" :loading="saving" @click="onSave">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { inject, onMounted, ref, watch, type Ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { Delete, Edit, Plus, RefreshLeft, Search } from '@element-plus/icons-vue'
import {
  MAX_PAGE,
  MAX_PAGE_SIZE,
  PAGE_SIZE,
  createVariable,
  deleteVariable,
  listVariables,
  updateVariable,
  type BankVariable,
} from '@/api/bank'
import { confirmAction } from '@/utils/confirm'
import { formatTime } from '@/utils/datetime'

const route = useRoute()
const projectId = ref(Number(route.params.id))
/** 写权限沿用工作台注入：viewer 与公开访客只读，后端写接口另有 403 兜底 */
const canEdit = inject<Ref<boolean>>('canEditProject', ref(true))

const rows = ref<BankVariable[]>([])
const loading = ref(false)
const saving = ref(false)
/** 服务端分页：page 从 1 起，total 是**筛选后**的总数（不是当页条数） */
const page = ref(1)
const total = ref(0)
/** 变量名关键字。只在 onQuery / onResetFilters 时才真正发给后端（见模板注释） */
const keyword = ref('')
/** 已明文展示的行 id；掩码行不在此集合 */
const revealedIds = ref<Set<number>>(new Set())
/** 明文缓存（id → 明文值），只在内存里放，不落盘 */
const plainCache = ref<Record<number, string>>({})
const revealingId = ref<number | null>(null)

function displayValue(row: BankVariable): string {
  if (revealedIds.value.has(row.id)) return plainCache.value[row.id] ?? row.value ?? ''
  return row.value ?? ''
}

/** 丢掉所有已揭示的明文。只在**值可能来自别的项目**时才能调（见下方两处）。 */
function clearPlaintext() {
  revealedIds.value = new Set()
  plainCache.value = {}
}

/**
 * 拉当页数据（掩码口径）。
 *
 * ⚠️ **不在这里清明文缓存**：翻页 / 查询 / 重置后用户还得回来继续看那些明文，
 * 清掉等于逼他重新拉一次（点一次「查看」是一次成员权限请求）。
 * 只有两种情况必须清：换项目（id 会撞车，见 watch）与值真的变了（保存/删除）。
 *
 * 删掉当页最后一条后回退一页重取，别把用户晾在空白页上（只回退一级：列表在
 * 重取期间不会变得更空）。照资源库页 `AssetLibraryView.reload` 的同一写法。
 */
async function reload(p = 1) {
  if (!projectId.value) return
  // 后端 page 上界 1_000_000，越界是 422 不是空集，所以前端自己钳住
  let target = Math.min(Math.max(1, Math.floor(p)), MAX_PAGE)
  loading.value = true
  const query = { keyword: keyword.value }
  try {
    let { data } = await listVariables(projectId.value, {
      page: target, pageSize: PAGE_SIZE, masked: true, ...query,
    })
    if (data.items.length === 0 && target > 1) {
      target -= 1
      ;({ data } = await listVariables(projectId.value, {
        page: target, pageSize: PAGE_SIZE, masked: true, ...query,
      }))
    }
    rows.value = data.items
    total.value = data.total
    // 页码不得越过末页（删完最后一页 / 筛选后条目变少时，分页器会自己纠正）
    page.value = Math.min(target, Math.max(1, Math.ceil(data.total / PAGE_SIZE)))
  } catch {
    // 拦截器已提示；列表保持上一帧，不清空成「假空态」
  } finally {
    loading.value = false
  }
}

/** 「查询」：回第 1 页再查（换了关键字还停在第 5 页，多半是空列表） */
function onQuery() {
  void reload(1)
}

/** 「重置」：清空关键字 + 回第 1 页 + 查（照资源库页的 onResetFilters） */
function onResetFilters() {
  keyword.value = ''
  void reload(1)
}

/** 分页器切页。**不清明文**（理由见 reload 的注释） */
function onPageChange(p: number) {
  void reload(p)
}

/**
 * 取明文（成员权限；后端 403 则 toast，不依赖全局拦截器避免重复提示）。
 *
 * ⚠️ 列表端点已分页（2026-10-10），所以这里**必须翻页找到目标行**：只取第 1 页
 * 的话，第 3 页的变量会被判成「取不到明文」，用户点「编辑」直接打不开弹窗。
 * 按 `page_size=200`（后端上界）一页页翻，翻到就停；翻过的行顺手进明文缓存，
 * 同一个项目里再点别的行就不用重新拉了。`silent: true` 是为了 403 只弹一次。
 */
async function ensurePlaintext(row: BankVariable): Promise<boolean> {
  if (plainCache.value[row.id] !== undefined) return true
  revealingId.value = row.id
  try {
    for (let p = 1; ; p++) {
      const { data } = await listVariables(projectId.value, {
        page: p, pageSize: MAX_PAGE_SIZE, masked: false, silent: true,
      })
      for (const v of data.items) plainCache.value[v.id] = v.value ?? ''
      if (plainCache.value[row.id] !== undefined) return true
      // 翻完了还没有 → 真没有，不是「还没翻到」（total 是筛选后总数，这里不过滤）
      if (p * MAX_PAGE_SIZE >= data.total) break
    }
    ElMessage.error('未取到该变量的明文，请刷新后重试')
    return false
  } catch (e: unknown) {
    const status = (e as { response?: { status?: number } })?.response?.status
    ElMessage.error(status === 403 ? '无权查看变量明文' : '加载明文失败，请稍后再试')
    return false
  } finally {
    revealingId.value = null
  }
}

async function revealValue(row: BankVariable) {
  if (await ensurePlaintext(row)) revealedIds.value.add(row.id)
}

function toggleReveal(row: BankVariable) {
  if (revealedIds.value.has(row.id)) revealedIds.value.delete(row.id)
  else void revealValue(row)
}

// ---- 新建/编辑 ----
const dialogVisible = ref(false)
const formRef = ref<FormInstance>()
const form = ref<{ id?: number; name: string; value: string; description: string }>({
  name: '',
  value: '',
  description: '',
})
const editingSource = ref('')
const rules: FormRules = {
  name: [{ required: true, message: '请输入变量名', trigger: 'blur' }],
}

async function openDialog(row?: BankVariable) {
  if (!canEdit.value) return
  if (row) {
    // 先拿明文再开弹窗：否则值框里是掩码串，保存会把掩码当真值写回去
    if (!(await ensurePlaintext(row))) return
    form.value = {
      id: row.id,
      name: row.name,
      value: plainCache.value[row.id] ?? '',
      description: row.description ?? '',
    }
    editingSource.value = row.source || ''
  } else {
    form.value = { name: '', value: '', description: '' }
    editingSource.value = ''
  }
  dialogVisible.value = true
}

async function onSave() {
  if (!formRef.value) return
  const valid = await formRef.value.validate().catch(() => false)
  if (!valid) return
  saving.value = true
  try {
    const f = form.value
    const payload = { name: f.name, value: f.value, description: f.description || undefined }
    if (f.id) await updateVariable(projectId.value, f.id, payload)
    else await createVariable(projectId.value, payload)
    ElMessage.success('变量已保存')
    dialogVisible.value = false
    // 值变了，旧明文就是脏的：按 id 精确作废（别的一律留着，见 reload 的注释）
    if (f.id) {
      revealedIds.value.delete(f.id)
      delete plainCache.value[f.id]
      await reload(page.value)
    } else {
      // 新建后必须翻到**最后一页**：列表按 id 升序、每页 20 条，新变量必然排在
      // 最末，留在当前页多半看不见它 —— 用户会以为「保存了但没出现」。
      // （编辑相反：留在当前页，越界页码由 reload 自己按新 total 纠正。）
      await reload(Math.max(1, Math.ceil((total.value + 1) / PAGE_SIZE)))
    }
  } finally {
    saving.value = false
  }
}

async function onDelete(row: BankVariable) {
  if (!canEdit.value) return
  if (!(await confirmAction(`删除变量「${row.name}」？模板里引用它的位置将取不到值。`, '删除确认'))) return
  await deleteVariable(projectId.value, row.id)
  ElMessage.success('已删除')
  revealedIds.value.delete(row.id)
  delete plainCache.value[row.id]
  await reload(page.value)
}

onMounted(() => reload())
watch(
  () => route.params.id,
  (id) => {
    projectId.value = Number(id)
    // ⚠️ 换项目必须清：明文缓存是**按 id 存**的，两个项目的变量 id 会撞车，
    // 不清就会出现「在新项目里看到上一个项目的变量明文」。
    clearPlaintext()
    keyword.value = ''
    page.value = 1
    void reload(1)
  },
)
</script>

<style scoped>
/* 筛选行栅格与控件内框几何走全局 .page-filters / .page-filter-input
   （styles/theme.css），本页不再自带副本 —— 各页各抄一份正是「标题规格分叉」
   的成因，由 scripts/page-style.test.mts 的负向守卫挡住。 */
.vars-page {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-height: 0;
}
.vars-actions {
  display: flex;
  gap: 8px;
  align-items: center;
}
/* 按钮组栅格项：min-width:auto 会让它被内部按钮撑开、挤窄上一列 */
.filter-actions {
  min-width: 0;
}
.vars-value {
  margin-right: 8px;
  word-break: break-all;
}
.vars-empty {
  color: var(--mp-color-text-placeholder);
}
/* 弹窗里那行只读来源的说明文字 */
.vars-ro {
  font-size: 12px;
  color: var(--mp-color-text-secondary);
}
.vars-ops {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
}
.vars-op {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border: none;
  border-radius: var(--mp-radius-md);
  background: transparent;
  color: var(--mp-color-text-secondary);
  cursor: pointer;
}
.vars-op:hover {
  background: var(--mp-color-bg-soft);
  color: var(--mp-color-primary);
}
/* 删除按钮：静止用中性色（原先误继承 .vars-op 的 primary 蓝，看着不像删除），
   红色留给悬停——与全站删除图标口径一致 */
.vars-op.is-danger {
  color: var(--mp-color-text-secondary);
}
.vars-op.is-danger:hover {
  background: #fef2f2;
  color: var(--mp-color-danger);
}
.vars-page-bar {
  margin-top: 12px;
  justify-content: flex-end;
}
</style>