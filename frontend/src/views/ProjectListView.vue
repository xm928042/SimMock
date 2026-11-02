<!--
  项目列表页 - 当前用户可见的所有项目，支持新建/进入设置/删除。

  视觉：顶部 page-header（标题 + 描述 + 主操作）+ filter bar + 卡片表格。
  注意：所有视觉 token 走 styles/theme.css；这里只放页面专属的间距。
-->
<template>
  <app-shell>
    <!-- ★ 统一列表页骨架 .mp-*（2026-10-11 接入，与其余五页一致）。
         ⚠️ 页面描述已移除（五页统一口径：用户「没什么用」）。 -->
    <div class="mp-page" ref="pageRef">
      <div class="mp-sec mp-head">
        <h1 class="mp-title">{{ t('projects.title') }}</h1>
        <div class="mp-head-r" />
      </div>

      <!--
        ★ 视图范围条（2026-10-11 重构，用户反馈「查询栏突兀变形」）。

        scope 分段器**不是筛选项**，而是「看哪一拨项目」的视图切换 —— 它原先和
        关键字挤在同一个 mp-grid 里，4 个 radio-button 合计约 320px 占掉近一整行，
        把查询栏撑到 93~127px（其余五页 57~59px），且 label「范围」+ 分段器的
        形态和其他页的「label + 输入框」完全不是一种节奏，看着就突兀。

        改成独立一行后：查询栏只剩「关键字 + 查询/重置/新建」，与其余五页完全同构；
        分段器的快捷切换优势保留，语义也更准（它是视图，不是条件）。
      -->
      <div class="mp-sec mp-scope">
        <el-radio-group v-model="scope" size="default" class="scope-seg" @change="onQuery">
          <el-radio-button value="all">{{ t('projects.scope.all') }}</el-radio-button>
          <el-radio-button value="mine">{{ t('projects.scope.mine') }}</el-radio-button>
          <el-radio-button value="joined">{{ t('projects.scope.joined') }}</el-radio-button>
          <el-radio-button value="public">{{ t('projects.scope.public') }}</el-radio-button>
        </el-radio-group>
      </div>

      <!-- 查询栏：关键字 + 查询/重置（与其余五页同构）。
           ⚠️ 按钮组是栅格的最后一项，由主题用负索引钉在末列（`.mp-acts` 默认
             `-2 / -1`，不挂 `--wide`）；「新建项目」在下方列表操作栏左侧。 -->
      <div class="mp-sec mp-query">
        <form class="mp-query-body" @submit.prevent="onQuery">
          <div class="mp-grid mp-grid-fixed mp-grid--4">
            <div class="mp-fld">
              <span class="mp-fld-l">{{ t('projects.query.keyword') }}</span>
              <el-input
                v-model="keyword"
                :placeholder="t('projects.query.keywordPlaceholder')"
                clearable
                class="page-filter-input"
                :prefix-icon="Search"
              />
            </div>
            <!-- ⚠️ 不挂 --wide：`--4` 下 1 项 + span1 = 2 格，挂 --wide 只会
                 让按钮组占 2 列、把空洞再拉大一列。「新建项目」2026-10-29
                 移到列表操作栏（用户要求：查询栏只留查询/重置）。 -->
            <div class="mp-acts">
              <el-button type="primary" :loading="loading" @click="onQuery">
                <el-icon><search /></el-icon><span>{{ t('common.action.search') }}</span>
              </el-button>
              <el-button @click="onResetFilters">
                <el-icon><refresh-left /></el-icon><span>{{ t('common.action.reset') }}</span>
              </el-button>
            </div>
          </div>
        </form>
      </div>

      <div ref="barRef" class="mp-sec mp-bar">
        <!-- 2026-10-29（用户：「之前让你改的几个页面新增功能都有问题，应该放在左侧，
             和批量重置等功能一样放在同一个背景里」）：新增类按钮归操作行**左侧**，
             与计数 / 批量操作同组；右侧（.mp-bar-r）不再单挂一个主按钮 ——
             那会让它在窄屏压到批量按钮上（用户截图：新建用户盖住批量禁用）。
             ⚠️ 顺序放在批量操作之后：批量按钮作用于「已选中的行」，新增作用于
             整张表，视觉上从"对选中做什么"收尾到"造一条新的"。 -->
        <div class="mp-bar-l">
          <i18n-t keypath="common.count.total" tag="span" class="mp-sel" v-if="!loading"><template #n><b>{{ total }}</b></template></i18n-t>
          <el-button type="primary" plain @click="openCreateDialog">
            <el-icon><plus /></el-icon><span>{{ t('projects.bar.create') }}</span>
          </el-button>
        </div>
      </div>

      <div v-loading="loading" class="mp-sec mp-tbl-scroll">
      <el-table
        ref="tableRef"
        :data="projects"
        :show-overflow-tooltip="false"
        class="project-table"
      >
        <!-- ★ 2026-10-29（/impeccable polish）：空态原来只有一句写死的
             「暂无项目」，把四种完全不同的处境说成同一句话。最糟的是第一种：
             后端挂了、请求超时、无权限，用户看到的也是「暂无项目」——
             会以为是自己没建过项目，而不是"加载失败，可以重试"。
             四种：加载失败 / 搜索无结果 / 我加入的为空 / 我创建的为空 /
             无公开项目 / 兜底。
             ⚠️ 用 #empty 插槽而不是 :empty-text —— 只有插槽能放副行说明和
                重试按钮（:empty-text 只吃一个字符串）。
             ⚠️ 文案要"指出下一步"，不只描述现状：「暂无项目」+「点上方
                『新建项目』创建第一个」才是一条完整的话。 -->
        <template #empty>
          <div class="pl-empty">
            <template v-if="error">
              <p class="pl-empty-t">{{ t('projects.empty.loadFailed') }}</p>
              <p class="pl-empty-d">{{ error }}</p>
              <el-button size="small" :loading="loading" @click="loadProjects">{{ t('common.action.retry') }}</el-button>
            </template>
            <template v-else-if="keyword.trim()">
              <p class="pl-empty-t">{{ t('projects.empty.noMatch', { keyword: keyword.trim() }) }}</p>
              <p class="pl-empty-d">{{ t('projects.empty.noMatchHint') }}</p>
            </template>
            <template v-else-if="scope === 'joined'">
              <p class="pl-empty-t">{{ t('projects.empty.joined') }}</p>
              <p class="pl-empty-d">{{ t('projects.empty.joinedHint') }}</p>
            </template>
            <template v-else-if="scope === 'mine'">
              <p class="pl-empty-t">{{ t('projects.empty.mine') }}</p>
              <p class="pl-empty-d">{{ t('projects.empty.mineHint') }}</p>
            </template>
            <template v-else-if="scope === 'public'">
              <p class="pl-empty-t">{{ t('projects.empty.public') }}</p>
              <p class="pl-empty-d">{{ t('projects.empty.publicHint') }}</p>
            </template>
            <template v-else>
              <p class="pl-empty-t">{{ t('projects.empty.fallback') }}</p>
              <p class="pl-empty-d">{{ t('projects.empty.fallbackHint') }}</p>
            </template>
          </div>
        </template>
        <el-table-column prop="code" :label="t('projects.columns.code')" min-width="110" show-overflow-tooltip resizable>
          <template #default="{ row }">
            <span class="mono">{{ row.code }}</span>
          </template>
        </el-table-column>
        <!-- ⚠️ 名称列里原先挂了一个「已禁用」tag，状态独立成列后已删除 ——
             同一信息在一行里显示两遍是本仓反复在治的问题（参照「展示」列的教训）。 -->
        <el-table-column prop="name" :label="t('projects.columns.name')" min-width="160" show-overflow-tooltip resizable>
          <template #default="{ row }">
            <span class="cell-strong">{{ row.name }}</span>
          </template>
        </el-table-column>
        <!-- ⚠️ 窄屏隐藏（mp-col-opt）+ min-width 而非 width：路径前缀与描述是
             优先级最低的两列，窄屏先收掉它们，表格才不横滚（用户：「不要横向
             滚动条，做成兼容一屏」）。列名改中文，与其余表头一致（审计 P3-6）。 -->
        <el-table-column prop="base_path" :label="t('projects.columns.basePath')" min-width="120" show-overflow-tooltip resizable>
          <template #default="{ row }">
            <span class="mono mono-muted">{{ row.base_path || '/' }}</span>
          </template>
        </el-table-column>
        <el-table-column :label="t('projects.columns.visibility')" width="100" resizable>
          <template #default="{ row }">
            <el-tag
              :type="row.is_public ? 'success' : 'info'"
              size="small"
              effect="light"
            >
              {{ row.is_public ? t('projects.visibility.public') : t('projects.visibility.private') }}
            </el-tag>
          </template>
        </el-table-column>
        <!-- 状态列（2026-10-11 新增，用户要求）：回显禁用 / 正常。
             口径与后端 is_disabled 一致 —— 禁用后 Mock 引擎返回 503，管理端照常可用。 -->
        <el-table-column :label="t('projects.columns.status')" width="100" resizable>
          <template #default="{ row }">
            <el-tag
              :type="row.is_disabled ? 'danger' : 'success'"
              size="small"
              effect="light"
            >
              {{ row.is_disabled ? t('projects.status.disabled') : t('projects.status.normal') }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="description" :label="t('projects.columns.description')" min-width="160" show-overflow-tooltip resizable />
        <!-- 操作列：图标按钮（2026-10-29 用户要求「几个按钮都换成和全局变量
             一样、图表示的按钮，不展示文字」）。规格走全局 .mp-ops/.mp-op
             （theme.css），与全局变量页那套 30×30 一致。
             列宽从 220 收到 96：文字按钮「工作台」自带约 70px 宽，两个按钮
             加间距要 200+；换成 30×30 图标后 2 枚 = 64，96 已含 .cell 的 24px
             内距与右侧拖拽把手热区。让出的 124px 直接缓解整表溢出。 -->
        <el-table-column :label="t('projects.columns.actions')" width="96" align="center" resizable>
          <template #default="{ row }">
            <div class="mp-ops">
              <el-tooltip :content="t('projects.ops.workbench')" placement="top">
                <button type="button" class="mp-op" :aria-label="t('projects.ops.workbench')" @click="openWorkbench(row)">
                  <el-icon :size="18"><Monitor /></el-icon>
                </button>
              </el-tooltip>
              <el-tooltip v-if="canManage(row)" :content="t('projects.ops.settings')" placement="top">
                <button type="button" class="mp-op" :aria-label="t('projects.ops.settings')" @click="openSettings(row)">
                  <el-icon :size="18"><Setting /></el-icon>
                </button>
              </el-tooltip>
            </div>
          </template>
        </el-table-column>
      </el-table>
      </div>

      <!-- 分页走全局 .mp-pager；layout 去掉 total（操作栏已有「共 N 个」） -->
      <div class="mp-sec mp-pager">
        <el-pagination
          v-model:current-page="page"
          v-model:page-size="pageSize"
          :page-sizes="[20, 50, 100, 200]"
          :total="total"
          layout="prev, pager, next, sizes"
          @current-change="loadProjects"
          @size-change="onSizeChange"
        />
      </div>
    </div>

    <!-- 新建项目对话框 -->
    <el-dialog v-model="createDialogVisible" :title="t('projects.create.title')" width="480px">
      <el-form ref="createFormRef" :model="createForm" :rules="createRules" label-width="90px">
        <el-form-item :label="t('projects.columns.code')" prop="code">
          <el-input v-model="createForm.code" :placeholder="t('projects.create.codePlaceholder')" />
        </el-form-item>
        <el-form-item :label="t('projects.columns.name')" prop="name">
          <el-input v-model="createForm.name" :placeholder="t('projects.create.namePlaceholder')" />
        </el-form-item>
        <el-form-item label="Base Path" prop="base_path">
          <el-input v-model="createForm.base_path" :placeholder="t('projects.create.basePathPlaceholder', { code: t('projects.columns.code') })" @input="onBasePathInput" />
        </el-form-item>
        <el-form-item :label="t('projects.columns.description')">
          <el-input
            v-model="createForm.description"
            type="textarea"
            :rows="3"
          />
        </el-form-item>
        <el-form-item :label="t('projects.columns.visibility')">
          <el-switch v-model="createForm.is_public" :active-text="t('projects.create.publicText')" :inactive-text="t('projects.create.privateText')" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createDialogVisible = false">{{ t('common.action.cancel') }}</el-button>
        <el-button type="primary" :loading="creating" @click="onCreate">
          {{ t('common.action.create') }}
        </el-button>
      </template>
    </el-dialog>
  </app-shell>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useScrollHint } from '@/composables/useScrollHint'
import { useTableColumnResize } from '@/utils/useContainerNarrow'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { Monitor, Plus, RefreshLeft, Search, Setting } from '@element-plus/icons-vue'

import AppShell from '@/components/AppShell.vue'
import {
  createProject,
  listProjects,
  type Project,
} from '@/api/projects'
import { useAuthStore } from '@/stores/auth'
import { specificErrorText } from '@/utils/errorText'

const router = useRouter()
const { t } = useI18n()
/* 当前控件在 390px 下实测不溢出（scroll == client），但接入成本一行：
   一旦以后加筛选条件，按钮就会静默藏到右侧。守卫按"有几个 .mp-bar 使用者"
   穷举，新增页面不接会被 scroll-hint.test.mts 拦下。 */
const barRef = ref<HTMLElement | null>(null)
const syncBarHint = useScrollHint(barRef)
const auth = useAuthStore()

const projects = ref<Project[]>([])
const loading = ref(false)
/** 页面内错误说明。响应拦截器只弹 toast（几秒就消失），不落到页面上 ——
 *  于是"加载失败"在页面上与"确实没有数据"完全同形。见 #empty 插槽。 */
const error = ref('')
const scope = ref<'all' | 'mine' | 'joined' | 'public'>('all')
const keyword = ref('')
const page = ref(1)
const pageSize = ref(20)
/** 容器窄于 975 时藏「描述」列 —— 断点 = 藏掉它之后剩余列最小宽之和 + 5px 余量 */
/** `.mp-page` 卡片自身的 ref —— 容器宽度变化的观察目标（见 useContainerNarrow.ts） */
const pageRef = ref<HTMLElement>()
/** 主表 ref：容器宽度变化后让 EP 重算列宽（它的 observer 挂在表格自己身上，
    而表格被 min-width 钉住，容器单独变宽时不触发） */
const tableRef = ref<any>(null)
/* 列集合不再随宽度藏起来了（用户要求「全部显示 + 横向滚」）。这里只保留容器观察：
   宽度一变就补挂新列把手、重算 min-width、让 EP 重新算列宽。 */
useTableColumnResize(pageRef, tableRef)
const total = ref(0)

const createDialogVisible = ref(false)
const creating = ref(false)
const createFormRef = ref<FormInstance>()
const createForm = reactive({
  code: '',
  name: '',
  description: '',
  base_path: '/',
  is_public: false,
})

const createRules = computed<FormRules>(() => ({
  code: [
    { required: true, message: t('projects.create.codeRequired'), trigger: 'blur' },
    {
      pattern: /^[a-zA-Z0-9_-]{3,50}$/,
      message: t('projects.create.codeInvalid'),
      trigger: 'blur',
    },
  ],
  name: [{ required: true, message: t('projects.create.nameRequired'), trigger: 'blur' }],
  base_path: [
    { required: true, message: t('projects.create.basePathRequired'), trigger: 'blur' },
    {
      pattern: /^\/[A-Za-z0-9_\-/]*$/,
      message: t('projects.create.basePathInvalid'),
      trigger: 'blur',
    },
  ],
}))

/**
 * 用户是否手动改过 base_path。
 * true 后不再随编码自动回填，避免覆盖用户输入。
 */
const basePathTouched = ref(false)

function onBasePathInput() {
  basePathTouched.value = true
}

// 编码变化时自动回填 base_path = /{code}，仅在用户未手动改过时生效
watch(
  () => createForm.code,
  (code) => {
    if (basePathTouched.value) return
    createForm.base_path = code ? `/${code}` : '/'
  },
)

async function loadProjects() {
  loading.value = true
  error.value = ''
  try {
    // 后端返回 PaginatedResponse：{items, total, page, page_size}
    // 之前误把整个分页对象当成 Project[] 赋给 el-table，会让表格
    // 一直显示空 / 加载中，dialog 也连带渲染异常。这里取 items 即可。
    // 注意：后端 query 名是 view，不是 scope；前端 scope.value 复用作为视图
    // 关键词走服务端 search（编码 / 名称模糊），与分页正交。
    const q = keyword.value.trim()
    const res = await listProjects({
      ...(scope.value === 'all' ? {} : { view: scope.value }),
      ...(q ? { search: q } : {}),
      page: page.value,
      page_size: pageSize.value,
    })
    projects.value = res.data.items
    total.value = res.data.total
    // 当前页因删除变空时自动退一页（第一页除外）
    if (projects.value.length === 0 && page.value > 1) {
      page.value -= 1
      await loadProjects()
    }
  } catch (e: any) {
    // 拦截器的 toast 保留（用户在页面任何滚动位置都能看到）；这里再落一份到
    // 页面上，让"失败"与"空"在视觉上分得开，并给出重试入口。
    error.value = specificErrorText(e) || t('projects.create.networkError')
    // ⚠️ 必须清空列表与计数：留着上一次成功的数据，页面会显示"共 N 个"+旧行，
    //    失败被伪装成"有数据"。（当前只有翻页会走到这里，第 1 页失败时本就没有数据，
    //    但「手动刷新按钮 + 将来加轮询」都可能触发这种脏状态。）
    projects.value = []
    total.value = 0
  } finally {
    loading.value = false
  }
}

/** 改视图 / 关键词后从第一页查 */
function onQuery() {
  page.value = 1
  loadProjects()
}

/**
 * 重置：清空关键字 + 范围回「全部」+ 回第 1 页 + 查。
 * 2026-10-11 接入统一骨架时新增 —— 五页查询栏都是「查询/重置」成对，
 * 少一个就不统一。scope 必须一起回默认，只清 keyword 的话范围筛选还生效，
 * 用户看到的是「重置了但列表没变全」。
 */
function onResetFilters() {
  keyword.value = ''
  scope.value = 'all'
  page.value = 1
  loadProjects()
}

/** 切换每页条数后从第一页查 */
function onSizeChange() {
  page.value = 1
  loadProjects()
}

function openCreateDialog() {
  createDialogVisible.value = true
  basePathTouched.value = false
  Object.assign(createForm, {
    code: '',
    name: '',
    description: '',
    base_path: '/',
    is_public: false,
  })
}

async function onCreate() {
  if (!createFormRef.value) return
  const valid = await createFormRef.value.validate().catch(() => false)
  if (!valid) return

  creating.value = true
  try {
    await createProject(createForm)
    ElMessage.success(t('projects.create.success'))
    createDialogVisible.value = false
    await loadProjects()
  } catch {
    /* 拦截器已提示 */
  } finally {
    creating.value = false
  }
}

function openSettings(row: Project) {
  router.push({ name: 'project-settings', params: { id: row.id } })
}

/**
 * 是否可管理项目（设置 / 删除按钮可见性）。
 * 对齐后端 require_owner：owner 本人或系统管理员可见；
 * 普通成员 / 公开项目访客仅保留「工作台」入口。
 */
function canManage(row: Project) {
  const u = auth.user
  if (!u) return false
  if (u.is_admin) return true
  return row.owner_id === u.id
}

/** 进入项目工作台（接口编辑 + 模板调试 + 日志）。*/
function openWorkbench(row: Project) {
  router.push({ name: 'workbench-home', params: { id: row.id } })
}

onMounted(async () => {
  // ⚠️ loading 必须置在**任何 await 之前**（2026-10-11 修「假空态」）。
  //    原先第一行是 `await auth.fetchUser()`，loadProjects() 里的
  //    `loading.value = true` 要等它跑完才执行 —— 首屏那段时间界面显示
  //    「暂无项目 / 共 0 个」且没有遮罩。先置 true 让遮罩立即盖上。
  loading.value = true
  if (!auth.user) {
    await auth.fetchUser()
  }
  await loadProjects()
})
</script>

<style scoped>
/* 空态：标题一行 + 说明一行（加载失败时多一个重试按钮）。
   居中由 EP 的 .el-table__empty-block 负责（它需要容器是 flex column，
   见 theme.css .mp-tbl-scroll 的注释），这里只管纵向节奏与文字层级：
   标题用 text-regular + 600，说明用 text-secondary + 12px —— 两级就够，
   再加一级就等于没有层级。 */
.pl-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  padding: 8px 0;
}
.pl-empty-t {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--mp-color-text-regular);
}
.pl-empty-d {
  margin: 0;
  font-size: 12px;
  color: var(--mp-color-text-secondary);
}
.pl-empty .el-button { margin-top: 4px; }

/* ★ 2026-10-29（/impeccable polish）：本页查询栏只有「关键字」一个条件，
   而 .mp-grid--4 有 4 列。单列时输入框 263px、按钮组钉在末列右对齐，
   两者之间空 688px（实测 1440 视口：输入框右边界 549 / 按钮组左边界 1237）——
   4 列结构直接裸露出来，看着像排版没做完。让关键字跨 2 列：
   输入框 199 → 479px（搜索框本来就需要宽度），空洞 688 → 409px，
   剩下的那一列空白读作"按钮靠右"，而不是"中间掉了一块"。
   实测过第三种写法——关键字跨到 `1 / -2`（输入框 758px）：按钮贴住输入框了，
   但 758px 的搜索框像评论输入框，视线要横跨整页才知道往哪打字，故弃用。
   ⚠️ 不能无条件 span 2：≤559 容器档里 `.mp-grid--4` 只有 1 列，此时 span 2
      会溢出到**隐式列**（与上一轮 `.mp-acts--tail` 写 `-1 / -1` 零跨度造隐式列
      是同一类错误：显式列数之外凭空多一条），窄屏会多出一条空列、正文被挤。
      所以只在 ≥560 生效 —— 该档起栅格至少 3 列，span 2 一定落在显式列内。 */
@container mp-page (min-width: 560px) {
  .mp-query .mp-grid--4 > .mp-fld { grid-column: span 2; }
}

/* ⚠️ 2026-10-11：.surface / .toolbar / .count 三段整块删除 —— 本页接入统一
   骨架 .mp-* 后，卡片外壳、查询栏、计数分别由 theme.css 的 .mp-page /
   .mp-query / .mp-sel 承担（五页共用一份，本页不再自带）。
   .project-table / .project-pagination 的改动见下方保留段。 */

/* ★ 视图范围条（2026-10-11 从查询栏里独立出来，用户反馈「查询栏突兀变形」）。
   独立一行的理由：4 个 radio-button 合计约 320px，并回查询栏的 mp-grid 会把
   查询栏撑到 93~127px（其余五页 57~59px），且「label + 分段器」与其余页的
   「label + 输入框」不是一种节奏。独立后查询栏与其余五页完全同构。 */
.mp-scope {
  padding: 12px 20px;
  border-bottom: 1px solid var(--mp-color-border-light);
}

/* scope 分段：选中态走主色实心，强化"当前视图"感知 */
/* ⚠️ min-width:0 + nowrap + overflow-x：scope 有 4 个 radio-button（合计约 320px），
   容器窄于它时会撑破宽度。
   ⚠️ flex-wrap:nowrap 是承重的一条：EP 的 .el-radio-group 默认 flex-wrap:wrap，
   只写 overflow-x:auto 根本不生效（子项直接换行，scrollWidth 恒等于 clientWidth，
   实测 768/360 折成 4 行 120px，而且非单调 —— 560 时 1 行、414 时 2 行、768 时
   4 行）。nowrap 让子项溢出，overflow-x 才有东西可滚。 */
.scope-seg {
  min-width: 0;
  max-width: 100%;
  flex-wrap: nowrap;
  overflow-x: auto;
  scrollbar-width: none;
}
.scope-seg::-webkit-scrollbar { display: none; }
.scope-seg :deep(.el-radio-button__inner) {
  border-color: var(--mp-color-border);
  color: var(--mp-color-text-regular);
  font-weight: 500;
  box-shadow: none;
}
.scope-seg :deep(.el-radio-button__orig-radio:checked + .el-radio-button__inner) {
  background: var(--mp-color-primary);
  border-color: var(--mp-color-primary);
  color: #fff;
  box-shadow: none;
}

/* 表格嵌在 surface 内，去掉自己的 border / radius，由父容器控形状 */
.project-table {
  --el-table-border-color: var(--mp-color-border-light);
  width: 100%;
}
.cell-strong {
  font-weight: 500;
  color: var(--mp-color-text-primary);
}
.mono {
  font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, Consolas, monospace;
  font-size: 12.5px;
  color: var(--mp-color-text-regular);
}
.mono-muted {
  color: var(--mp-color-text-secondary);
}
.project-pagination {
  margin-top: 16px;
  justify-content: flex-end;
  padding: 0 16px 16px;
}
</style>
