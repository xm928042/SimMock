<!--
  全局变量页：全局手动变量的独立管理页，复用 bank-variables 接口。
  2026-10-10 改版：加变量名查询 + 分页，页头/筛选行改用全局样式类。
  2026-10-10 二轮：标题字号对齐调用日志（全局 .page-title 22px → 14px）、
  筛选框加 label、「新建变量」挪进筛选行、查看/隐藏改图标式、
  值列加「放大」弹窗（照 BankOpDialog 的放大编辑）。

  约定：
  - 值列默认调 masked=true，显示掩码；“查看”拉明文（成员权限，403 则 toast）。
  - 新建/编辑/删除走既有 bank-variables 接口；来源列只读展示，不可编辑。
  - 编辑时若值尚未明文，先拉明文再开弹窗，避免把掩码串当真值存回去。
    ⚠️ 列表端点已分页（2026-10-10），所以「拉明文」要**翻页找**那一行，

  - 列表是服务端分页（PAGE_SIZE=20）：筛选在**后端**做，前端只筛当前这页
    是错的（total 还是未筛前的数，翻页会漏项）。见 api/bank.ts 的 listVariables。

    用户翻页是为了看别的变量，不是为了丢明文。只有三种情况会清：换项目
    （id 会撞车，见 watch）、编辑保存、删除。
  - 页头没有「刷新」按钮：查询/重置已经覆盖重取的需求（与资源库页同一处置）。
    同理页头也没有「新建变量」——它与筛选是同一组动作，已挪到筛选行末尾。
-->
<template>
  <!-- ★ 统一列表页骨架 .mp-*（theme.css，五页共用）。
       整页一个外框，块间 1px 分隔线：页头 → 查询栏 → 操作栏 → 表格 → 分页。
       此前的 .page-header/.page-filters 是本页与资源库页各写一份的旧骨架，
       已由 .mp-* 取代（本页不再自带副本，见 page-style.test.mts 负向守卫）。
       ⚠️ 页面描述已移除（2026-10-10 用户决定「没什么用」）——
          所以本页只有标题，没有副标题。 -->
  <div class="mp-page" ref="pageRef">
    <div class="mp-sec mp-head">
      <h1 class="mp-title">{{ t('projectVars.pageTitle') }}</h1>
      <div class="mp-head-r" />
    </div>

    <!--
      查询栏（统一骨架）：前置「查询栏」label + 变量名框，按钮组在右侧。

      触发规则（与资源库页一致，「点了才查」）：
        · Enter      → 查（保留快捷键；<form @submit.prevent> 兜住所有输入框）
        · 改字 / ✕   → **不查**（条件已填好，等点查询；自动查会让用户搞不清
                       当前列表对应哪组条件）
        · 点「查询」  → 查（回第 1 页）
        · 点「重置」  → 清空关键词 + 回第 1 页 + 查

      ⚠️「新建变量」原本放查询栏右侧（2026-10-10 用户原话「新增变量
        丢在查询后面」）。2026-10-29 搬进**列表操作栏左侧** .mp-bar-l，
        与计数 / 批量删除同组同背景（用户：「新增功能应该放在左侧，和批量
        重置等功能一样放在同一个背景里」）—— 曾短暂放右侧 .mp-bar-r，窄屏
        会压到批量按钮上。查询栏只承载「查询/重置」这类对当前条件的动作。
        canEdit 门禁照旧保留（template 上）—— 只读用户这个按钮不渲染。

      ⚠️ 按钮**刻意不用 size="small"**：24px 与 30px 的输入框不等高、基线
         错位（对抗审计 D 项实测）。高度由 theme.css 的容器查询分档给
         （L 32 / M 30 / XS 28），不逐页写死。
    -->
    <div class="mp-sec mp-query">
      <form class="mp-query-body" @submit.prevent="onQuery()">
        <div class="mp-grid mp-grid-fixed mp-grid--4">
          <div class="mp-fld">
            <span class="mp-fld-l">{{ t('projectVars.fieldVarName') }}</span>
            <el-input
              v-model="keyword"
              :placeholder="t('projectVars.searchVarPH')"
              clearable
              class="page-filter-input"
            />
          </div>
          <!-- 来源筛选（2026-10-11 用户要求「加回来」）。
               ⚠️ 放在变量名之后、按钮之前：栅格里按钮钉末尾列，筛选项按顺序填充，
               所以新增项必须加在按钮之前，否则会把按钮挤到下一行。 -->
          <div class="mp-fld">
            <span class="mp-fld-l">{{ t('projectVars.fieldSource') }}</span>
            <el-select v-model="sourceFilter" :placeholder="t('projectVars.sourceAll')" clearable class="page-filter-input">
              <el-option
                v-for="o in sourceOptions"
                :key="o.value"
                :label="o.label"
                :value="o.value"
              />
            </el-select>
          </div>
          <!-- 按钮是栅格最后一项。2026-10-29：查询栏只留「查询/重置」两个按钮
               （用户要求「查询栏只展示 2 个按钮」），「新建变量」搬到下方列表
               操作栏左侧 .mp-bar-l。按钮从 3 个减到 2 个，--wide（span2）也不再
               需要，用普通 .mp-acts（span1）即可。 -->
          <div class="mp-acts">
            <el-button type="primary" :loading="loading" @click="onQuery()">
              <el-icon><search /></el-icon><span>{{ t('common.action.search') }}</span>
            </el-button>
            <el-button @click="onResetFilters">
              <el-icon><refresh-left /></el-icon><span>{{ t('projectVars.reset') }}</span>
            </el-button>
          </div>
        </div>
      </form>
    </div>

    <!--
      列表操作栏：计数 + 批量删除。
      ⚠️ 只读用户整组不渲染（连 :disabled 都不给）—— 与行内删除同一个 canEdit
         门禁，只是这里更严：批量删除对只读用户是没有意义的功能，摆个灰按钮
         只会让人以为「权限差一点」。
      ⚠️ 删除后必须同时清选中态与明文缓存：选中不清就会显示「已选 3 个」而
         那三条已经没了；明文缓存按 id 存，不清等于把已删变量的明文留在内存里。
    -->
    <div ref="barRef" class="mp-sec mp-bar">
      <div class="mp-bar-l">
        <i18n-t keypath="projectVars.countTotal" tag="span" class="mp-sel">
          <template #n><b>{{ total }}</b></template>
        </i18n-t>
        <template v-if="canEdit">
          <!-- 计数可点：弹出来看选了哪些、能单条移除。与调用日志/资源库同一处置。 -->
          <span class="mp-sel"><i18n-t keypath="projectVars.selectedCount" tag="span">
            <template #n>
              <el-button
                link
                type="primary"
                class="vars-sel-count"
                :disabled="selectedIds.length === 0"
                @click="selectedVisible = true"
              >{{ selectedIds.length }}</el-button>
            </template>
          </i18n-t></span>
          <el-button link type="primary" :disabled="selectedIds.length === 0" @click="clearSelection">
            <el-icon><close /></el-icon><span>{{ t('projectVars.clear') }}</span>
          </el-button>
          <el-button
            type="danger"
            plain
            :disabled="selectedIds.length === 0"
            :loading="batchDeleting"
            @click="onBatchDelete"
          >
            <el-icon><delete /></el-icon><span>{{ t('projectVars.deleteSelected') }}</span>
          </el-button>
          <!-- 2026-10-29（用户：「之前让你改的几个页面新增功能都有问题，应该放在左侧，
             和批量重置等功能一样放在同一个背景里」）：新增类按钮归操作行**左侧**，
             与计数 / 批量操作同组；右侧（.mp-bar-r）不再单挂一个主按钮 ——
             那会让它在窄屏压到批量按钮上（用户截图：新建用户盖住批量禁用）。
             ⚠️ 顺序放在批量操作之后：批量按钮作用于「已选中的行」，新增作用于
             整张表，视觉上从"对选中做什么"收尾到"造一条新的"。 -->
          <el-button type="primary" plain @click="openDialog()">
            <el-icon><plus /></el-icon><span>{{ t('projectVars.newVar') }}</span>
          </el-button>
        </template>
      </div>
    </div>

    <!-- 表格外包 .mp-tbl-scroll：列宽保持自然宽度，窄屏在容器内横向滚。
         此前 .app-main 是 overflow-x:hidden，宽表格是被裁掉而不是滚动。 -->
    <div v-loading="loading" class="mp-sec mp-tbl-scroll">
      <el-table
        ref="tableRef"
        :data="rows"
        size="small"
        stripe
        row-key="id"
        @selection-change="onSelectionChange"
      >
        <!-- 多选列（批量删除用）。⚠️ 必须配 row-key="id"（上面已有）——
             el-table 跨页保留选中靠它，没有 row-key 时翻页会静默丢选中。 -->
        <el-table-column type="selection" width="44" :selectable="() => canEdit" :resizable="false" />
        <!-- 行号列：跨页连续（服务端分页，否则每页都从 1 重来）。
             列宽 96px 与调用日志/用户管理一致。 -->
        <el-table-column type="index" label="#" width="96" :index="rowIndex" :resizable="false" />
      <el-table-column prop="name" :label="t('projectVars.colVarName')" min-width="140" resizable />
      <el-table-column :label="t('projectVars.colValue')" min-width="220" show-overflow-tooltip resizable>
        <template #default="{ row }">
          <!-- 2026-10-13：点击值本身打开放大窗口（原来放大入口只在操作列的图标里，
               要瞄着一行末尾点；数据银行抽屉那边同步改成点值）。 -->
          <span v-if="row.value" class="vars-value vars-value-clickable"
            :title="t('projectVars.cellClickExpand')" @click="openExpand(row)">{{ row.value }}</span>
          <span v-else class="vars-empty">—</span>
          <!--
            查看/隐藏改图标式（2026-10-10）：原来是文字按钮「查看」/「隐藏」，
            一行里两枚 60px 宽的文字按钮把值本身挤成几十像素（一行变量值根本
            看不全）。改图标 + tooltip 后常驻宽度只剩两枚 30×30。

            ⚠️ **两枚按钮都用 `<span>` 包一层**：disabled 的按钮不派发
              mouseenter，tooltip 会失灵 —— 用户看到的是一个「灰着、没有
              解释、也点不动」的按钮。BankOpDialog:168 有同样先例。
              拉明文是一次成员权限请求 + 翻页扫描，可能几百毫秒，这段时间
              既要看得见在动（:loading 转圈）又要能问出为什么（tooltip 仍在）。
          -->
        </template>
      </el-table-column>
      <!-- 来源列：值由后端归一成受控枚举（手动 / 自动写入），见 sourceOptions 注释。
           `|| '手动'` 是 2026-10-12 之前的兜底习惯，归一后已不可达（后端永不返回
           空串），保留只为防空值渲染出空白单元格。 -->
      <el-table-column :label="t('projectVars.colSource')" width="110" resizable>
        <template #default="{ row }">
          <span>{{ sourceLabel(row.source) }}</span>
        </template>
      </el-table-column>
      <el-table-column :label="t('projectVars.colUpdatedAt')" width="170" resizable>
        <template #default="{ row }">
          <span v-if="row.updated_at" :title="utcTitle(row.updated_at)">{{ formatTime(row.updated_at) }}</span>
          <span v-else class="vars-empty">—</span>
        </template>
      </el-table-column>
      <!-- 190：查看(30) + 放大(30) + gap + 编辑(30) + gap + 删除(30)，加格内边距。
           操作列是 **sticky** 的一位（固定在右），所以横向滚动时不会被挤出可视区。 -->
      <el-table-column :label="t('projectVars.colActions')" width="190" align="center" resizable>
        <template #default="{ row }">
          <div class="vars-ops">
            <!-- 从值列搬来的两枚。操作列可见性优先于值列：
                 值列 min-width 220 是最宽的一列，窄屏下它是第一个被挤出去的。
                 且两者都是「看这一行」的操作，放在一起不拆。 -->
            <span class="vars-value-ops">
              <!-- 放大：值可能极长（一整份 JSON / 私钥），单元格看不完、列的
                   overflow-tooltip 也会被窗口裁掉。⚠️ 没点过「查看」时**先拉
                   明文** —— 掩码串放大没意义，弹窗里就是一串 abc***。

                   ⚠️ 文案是「放大查看」而不是照抄 BankOpDialog 的「放大编辑」：
                   那边的弹窗能改能存，这边是**只读**查看器（textarea readonly、
                   页脚只有关闭）。写「编辑」会让人以为进去能改，改完还能保存，
                       而实际上改动静默丢失 —— 文案比图标更早被当成承诺。 -->
              <el-tooltip :content="t('projectVars.expand')" placement="top">
                <span class="vars-op-wrap">
                  <el-button
                    link
                    class="vars-op-btn"
                    :icon="FullScreen"
                    :loading="false"
                    :aria-label="t('projectVars.expand')"
                    @click="openExpand(row)"
                  />
                </span>
              </el-tooltip>
            </span>

            <el-tooltip v-if="canEdit" :content="t('common.action.edit')" placement="top">
              <button type="button" class="vars-op" @click="openDialog(row)">
                <el-icon :size="18"><edit /></el-icon>
              </button>
            </el-tooltip>
            <el-tooltip v-if="canEdit" :content="t('common.action.delete')" placement="top">
              <button type="button" class="vars-op is-danger" @click="onDelete(row)">
                <el-icon :size="18"><delete /></el-icon>
              </button>
            </el-tooltip>
            <span v-if="!canEdit" class="vars-empty">{{ t('projectVars.readonly') }}</span>
          </div>
        </template>
      </el-table-column>
    </el-table>
    </div>

    <!-- 页长固定 20，不开 sizes：变量是人工维护的项目级数据，
         「一个项目几十上百条就到头」，改档位的收益抵不上多一个控件。 -->
    <div class="mp-sec mp-pager">
      <el-pagination
        layout="prev, pager, next, sizes"
        :total="total"
        :page-size="pageSize"
        :page-sizes="[20, 50, 100, 200]"
        :current-page="page"
        @current-change="onPageChange"
        @size-change="onSizeChange"
      />
    </div>
  </div>

  <!-- ⚠️ 弹窗放在 .mp-page **外面**：.mp-page 有 overflow:hidden（圆角裁切用），
       弹窗留在里面会被它裁掉一角。el-dialog 本就该是页面的兄弟节点而不是子节点。 -->
  <!-- 新建/编辑对话框：三字段 + 来源只读行（照抄 DataBankDrawer 变量弹窗） -->
    <!-- 已选变量：与调用日志/资源库同一处置（可核对、可单条移除）。
         ⚠️ 放在 .mp-page **外面**：.mp-page 有 overflow:hidden，留在里面会被裁。
         2026-10-13：掩码机制已整体移除，弹窗与主表都直接用 row.value。
            突然露出明文会造成「这里不用权限」的错觉。 -->
    <!-- ⚠️ 列宽合计必须 < 弹窗内容宽（720 - 左右 padding 40 = 680），否则弹窗里
         出横向滚动条（用户反馈「尽量不要有横向滚动条一屏展示」）。
         EP 的 min-width 会**叠加单元格 padding**（small 档约 12px×2），所以
         名义 72+140+180+90+70=552，实际约 552+5×24=672 < 680，刚好放得下。
         原来写的是 72+150+200+110+80=612 名义，实际 752 > 680 → 必出滚动条。 -->
    <el-dialog v-model="selectedVisible" :title="t('projectVars.selectedTitle')" width="820px">
      <el-table :data="selectedRows" :empty-text="t('projectVars.emptySelected')" max-height="360">
        <el-table-column type="index" label="#" width="56" />
        <el-table-column prop="name" :label="t('projectVars.colVarName')" min-width="140" show-overflow-tooltip />
        <el-table-column :label="t('projectVars.colValue')" min-width="180" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="vars-value">{{ row.value }}</span>
          </template>
        </el-table-column>
        <el-table-column :label="t('projectVars.colSource')" width="90">
          <template #default="{ row }">{{ sourceLabel(row.source) }}</template>
        </el-table-column>
        <el-table-column :label="t('projectVars.colActions')" width="70" align="right">
          <template #default="{ row }">
            <el-button link type="danger" size="small" @click="unselectVariable(row.id)">{{ t('projectVars.remove') }}</el-button>
          </template>
        </el-table-column>
      </el-table>
      <template #footer>
        <el-button @click="clearSelection">{{ t('projectVars.clear') }}</el-button>
        <el-button type="primary" @click="selectedVisible = false">{{ t('projectVars.close') }}</el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="dialogVisible"
      :title="form.id ? t('projectVars.dlgEdit') : t('projectVars.dlgNew')"
      width="480px"
      :close-on-click-modal="false"
    >
      <el-form ref="formRef" :model="form" :rules="rules" label-width="80px" size="small">
        <el-form-item :label="t('projectVars.colVarName')" prop="name">
          <el-input v-model="form.name" :placeholder="t('projectVars.namePH')" maxlength="100" :disabled="!!form.id" />
        </el-form-item>
        <el-form-item :label="t('projectVars.colValue')" prop="value">
          <el-input v-model="form.value" type="textarea" :rows="3" />
        </el-form-item>
        <el-form-item :label="t('projectVars.colNotes')" prop="description">
          <el-input v-model="form.description" type="textarea" :rows="2" maxlength="500" />
        </el-form-item>
        <el-form-item v-if="form.id" :label="t('projectVars.colSource')">
          <span class="vars-ro">{{ sourceLabel(editingSource) }}{{ t('projectVars.readonlySuffix') }}</span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button size="small" @click="dialogVisible = false">{{ t('common.action.cancel') }}</el-button>
        <el-button size="small" type="primary" :loading="saving" @click="onSave">{{ t('common.action.save') }}</el-button>
      </template>
    </el-dialog>

    <!--
      放大查看（2026-10-10，照 BankOpDialog 的「放大编辑」）：
      变量的值可能是一整份 JSON / 私钥，单元格与列 tooltip 都放不下，
      用户需要一处能**完整看 + 全选复制**的地方。

      与 BankOpDialog 的两处不同（都只读，不改数据）：
        · **只读**，不绑 v-model —— 它是查看器不是编辑器，写不进去的东西
          就不该长得像能编辑（真要改走上面那个「编辑」弹窗，那里有校验）。
        · 页脚只有「关闭」，没有保存 —— 同上。
      暗色代码框 `.op-code-input` 走 theme.css 的全局定义（BankOpDialog 的
      本地 scoped 副本本轮已删），`min-height: 60vh` 是本页自己的一条高度。
    -->
    <!-- 值放大查看：2026-10-12 换成共享的 CodeExpandDialog（与 BankOpDialog /
         DataBankDrawer 同一份实现）。原来这里只有一个裸 textarea + 关闭按钮，
         没有格式化/自动换行/复制 —— 用户要「格式化」时另外两处有了、这里没有，
         而它们在他眼里是同一个功能。readonly 仍是查看器，不是编辑器。 -->
    <code-expand-dialog
      v-model="expandVisible"
      v-model:text="expandText"
      :title="expandTitle"
      format="json"
      storage-key="simmock:pv-var-value-wrap"
      readonly
    />
</template>

<script setup lang="ts">
// WorkbenchView 在 router-view 上统一挂了 @api-basic-saved（保存接口基本信息后刷新目录树）。
// 只有 ApiDetailView 会真的 emit 它；这里声明只为吃掉透传的监听，
// 否则本页根节点是 fragment，Vue 会报 extraneous non-emits listener 告警。
defineEmits<{ (e: 'api-basic-saved'): void }>()
import { inject, onMounted, ref, useTemplateRef, watch, type Ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useTableColumnResize } from '@/utils/useContainerNarrow'
import { useScrollHint } from '@/composables/useScrollHint'
import { useRoute } from 'vue-router'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import {
  Close,
  Delete,
  Edit,
  FullScreen,
  Plus,
  RefreshLeft,
  Search,
} from '@element-plus/icons-vue'
import {
  MAX_PAGE,
  MAX_PAGE_SIZE,
  PAGE_SIZE,
  batchDeleteVariables,
  createVariable,
  deleteVariable,
  listVariables,
  updateVariable,
  type BankVariable,
} from '@/api/bank'
import { confirmAction } from '@/utils/confirm'
import { invalidateBankVars } from '@/utils/bankVarNames'
import { formatTime, utcTitle } from '@/utils/datetime'
import { makeRowIndex } from '@/utils/rowIndex'
import { sourceLabel, sourceOptions as sourceOptionList } from '@/utils/varSource'
import CodeExpandDialog from '@/components/common/CodeExpandDialog.vue'

const { t } = useI18n()

const route = useRoute()
const projectId = ref(Number(route.params.id))
/** 写权限沿用工作台注入：viewer 与公开访客只读，后端写接口另有 403 兜底 */
const canEdit = inject<Ref<boolean>>('canEditProject', ref(true))

const rows = ref<BankVariable[]>([])
const loading = ref(false)
const saving = ref(false)
/** 服务端分页：page 从 1 起，total 是**筛选后**的总数（不是当页条数） */
const page = ref(1)
/** `.mp-page` 卡片自身的 ref —— 容器宽度变化的观察目标（见 useContainerNarrow.ts） */
const pageRef = ref<HTMLElement>()
/* 列表操作栏的横向溢出提示（2026-10-29）：操作栏右半新增了「新建变量」按钮，
   窄容器下 计数/已选/清空/删除选中 + 新建 会超出一行 —— 溢出时加
   .mp-bar--scrollable 让用户看得出右边还有内容。与其余五页同一处置。 */
const barRef = ref<HTMLElement | null>(null)
const syncBarHint = useScrollHint(barRef)
/** 主表 ref：容器宽度变化时让 EP 重算列宽（它的 observer 挂在表格自己身上，
    而表格被 min-width:max-content 钉住，容器单独变宽时不触发） */
const tableRef = useTemplateRef<{
  clearSelection?: () => void
  toggleRowSelection?: (row: unknown, selected?: boolean) => void
  doLayout?: () => void
}>('tableRef')
/* 列集合不再随宽度藏起来了（用户要求「全部显示 + 横向滚」）。这里只保留容器观察：
   宽度一变就补挂新列把手、重算 min-width、让 EP 重新算列宽。 */
useTableColumnResize(pageRef, tableRef)
const total = ref(0)
/** 每页条数。默认仍是 PAGE_SIZE(20)，但用户可切档（与其余四页统一）。
 *  ⚠️ 2026-10-10 前这里是**刻意不给切档**的：注释写「变量是人工维护的项目级
 *  数据，一个项目几十上百条就到头，改档位的收益抵不上多一个控件」。后来用户
 *  要求五页页脚一致，于是加回来 —— 后端 list_variables 本来就有 page_size
 *  （ge=1, le=200），前端 listVariables 也早就透传，所以这只是把已有的能力
 *  接到界面上，不是新加一条数据通路。 */
const pageSize = ref(PAGE_SIZE)
/** 行号跨页连续：(page-1)*pageSize + 页内下标 + 1。见 utils/rowIndex.ts */
const rowIndex = makeRowIndex(
  () => page.value,
  () => pageSize.value,
)
/** 变量名关键字。只在 onQuery / onResetFilters 时才真正发给后端（见模板注释） */
const keyword = ref('')
/**
 * 来源筛选。2026-10-11 新增 —— 用户要求「把来源加回来」。
 * ⚠️ 空串表示「全部」，不要发空串给后端（`source = ''` 一条都不返回）。
 */
const sourceFilter = ref('')
/**
 * 来源下拉的可选项，从后端取（GET bank-variables/sources），**恒为两项**：
 * 「手动」与「自动写入」，空库也返回两项。
 *
 * 2026-10-12 翻转：原先这里是 `SELECT distinct source` 动态取，注释还写着
 * 「不能硬编码」。那条理由的前提是 source 不是固定枚举 —— 而来源已收窄成
 * 受控枚举（后端 `app/models/bank_variable.py` 顶部有完整理由），前提没了：
 * 动态取在项目没有接口写回的变量时，下拉只剩「手动」一项，筛选等于失效
 * （用户 2026-10-12 实测报的就是这个）。
 *
 * 仍然不前端硬编码：枚举的唯一真相在后端 `VARIABLE_SOURCES`，前端再抄一份就是
 * 第二个会漂的副本；后端 `list_variables` 也只接受这两个值（别的 400），
 * 前端万一拿到过期标签会当场报错，而不是安静地筛出 0 条。
 *
 * ⚠️ 历史上「硬编码手动/导入」踩过的坑（库里根本没有「导入」，那一项永远筛出
 * 0 条）正是这次翻转要避免复发的东西：选项必须与库里**能出现**的值同源。
 */
/** 筛选项：恒定两项（手动 / 自动写入），空库也两项。
 *  ⚠️ 取自 utils/varSource.ts 的固定枚举，**不再请求后端 sources 端点**：
 *  那个端点返回的是后端的中文原值，英文界面下直接渲染就是中文（2026-10-30
 *  实测），而前端拿着它做筛选参数又必须用中文 —— 同一个值两种身份，交给
 *  单一入口处理：`value` 用中文原值发请求，`label` 走 i18n 显示。
 *  后端 `list_variables` 仍只认这两个值，故这里的 value 与它逐字一致。 */
const sourceOptions = sourceOptionList()
/** 已明文展示的行 id；掩码行不在此集合 */
// 2026-10-13：去掉「值掩码 + 查看明文」整套机制（用户要求全局变量直接显示明文）。
// 列表统一 masked=false（2026-10-13 起去掉掩码/查看明文整套机制），值列与弹窗直接用 row.value。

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
  const query = { keyword: keyword.value, source: sourceFilter.value }
  const size = pageSize.value
  try {
    let { data } = await listVariables(projectId.value, {
      page: target, pageSize: size, masked: false, ...query,
    })
    if (data.items.length === 0 && target > 1) {
      target -= 1
      ;({ data } = await listVariables(projectId.value, {
        page: target, pageSize: size, masked: false, ...query,
      }))
    }
    rows.value = data.items
    total.value = data.total
    // 页码不得越过末页（删完最后一页 / 筛选后条目变少时，分页器会自己纠正）
    page.value = Math.min(target, Math.max(1, Math.ceil(data.total / size)))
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
  sourceFilter.value = ''
  void reload(1)
}

/** 分页器切页。**不清明文**（理由见 reload 的注释） */
function onPageChange(p: number) {
  void reload(p)
}

/** 切每页条数：必须回第 1 页。停在原页码会「跳页」—— 原来在第 5 页、每页
 *  从 20 变 200 后总页数可能只剩 1 页，用户看到的是莫名其妙的一页数据。 */
function onSizeChange(size: number) {
  pageSize.value = size
  void reload(1)
}

/**
 * 取明文（成员权限；后端 403 则 toast，不依赖全局拦截器避免重复提示）。
 *
 * ⚠️ 列表端点已分页（2026-10-10），所以这里**必须翻页找到目标行**：只取第 1 页
 * 的话，第 3 页的变量会被判成「取不到明文」，用户点「编辑」直接打不开弹窗。
 * 按 `page_size=200`（后端上界）一页页翻，翻到就停；翻过的行顺手进明文缓存，
 * 同一个项目里再点别的行就不用重新拉了。`silent: true` 是为了 403 只弹一次。
 */

// ---- 放大查看（2026-10-10）----
const expandVisible = ref(false)
const expandTitle = ref('')
const expandText = ref('')

/**
 * 放大弹窗。2026-10-13 掩码机制整体移除后不再需要"先拉明文"—— 列表本身就是
 * masked=false，row.value 即明文，直接开弹窗。
 */
function openExpand(row: BankVariable) {
  expandTitle.value = t('projectVars.expandTitle', { name: row.name })
  expandText.value = row.value ?? ''
  expandVisible.value = true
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
  name: [{ required: true, message: t('projectVars.nameRequired'), trigger: 'blur' }],
}

async function openDialog(row?: BankVariable) {
  if (!canEdit.value) return
  if (row) {
    form.value = {
      id: row.id,
      name: row.name,
      value: row.value ?? '',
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
    ElMessage.success(t('projectVars.saved'))
    // 模板补全的变量名册缓存必须同步失效：否则回工作台打 ${vars.global. 时
    // 列出的还是旧名单（缓存只在切项目/整页刷新时才换），且是「新建了却看不见」
    // 这种没有报错的静默失效。省略参数 = 全清。
    invalidateBankVars()
    dialogVisible.value = false
    if (f.id) {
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
  if (!(await confirmAction(t('projectVars.deleteConfirm', { name: row.name }), t('projectVars.deleteConfirmTitle')))) return
  await deleteVariable(projectId.value, row.id)
  ElMessage.success(t('projectVars.deleted'))
  invalidateBankVars()
  await reload(page.value)
}

// ---- 批量删除（2026-10-10 新增，与调用日志页同一套交互）----
/** 当前勾选的变量 id。el-table 的 selection-change 给的是行对象，这里只留 id */
const selectedIds = ref<number[]>([])
/** 批量删除进行中：与 saving 分开，避免和单条编辑弹窗的 loading 互相抢占 */
const batchDeleting = ref(false)

/** 已选弹窗显隐 */
const selectedVisible = ref(false)
/** 已选行快照。必须另存：翻页后上一页的选中不在 rows 里，只存 id 取不到行数据。 */
const selectedRows = ref<BankVariable[]>([])

function onSelectionChange(sel: BankVariable[]) {
  selectedRows.value = sel
  selectedIds.value = sel.map((r) => r.id)
}

/** 单条移除。⚠️ 必须调 toggleRowSelection：el-table 的 reserve-selection 靠
    row-key 跨页保留，只改我们自己的状态的话，翻页回来那行又变成选中态。 */
function unselectVariable(id: number) {
  selectedRows.value = selectedRows.value.filter((r) => r.id !== id)
  selectedIds.value = selectedIds.value.filter((x) => x !== id)
  tableRef.value?.toggleRowSelection?.(rows.value.find((r) => r.id === id), false)
}

function clearSelection() {
  selectedVisible.value = false
  selectedIds.value = []
  tableRef.value?.clearSelection?.()
}

/**
 * 批量删除。
 *
 * ⚠️ **不假设整批成功**：后端逐条删、逐条记账（变量没有引用判定，唯一的失败
 *    原因是「不存在 / 已被别人删掉」）。所以这里必须分三种情况提示：
 *      全成 → 成功几条；部分成 → 警告并点名失败的 id；全败 → 错误。
 *    只显示「已删除 N 条」的话，用户以为自己选中的都删了。
 * ⚠️ 删完必须清选中态与明文缓存，理由见 clearSelection 与 onDelete。
 */
async function onBatchDelete() {
  if (!canEdit.value || selectedIds.value.length === 0) return
  const n = selectedIds.value.length
  if (!(await confirmAction(t('projectVars.batchConfirm', { n }), t('projectVars.batchConfirmTitle')))) return
  batchDeleting.value = true
  try {
    // ⚠️ api.post 返回的是 AxiosResponse，正文在 .data（本仓的信封约定，
    //   见 scripts/project-vars.test.mts 里「读 .data.items 而不是整个 .data」那条）
    const res = (await batchDeleteVariables(projectId.value, selectedIds.value)).data
    if (res.failed.length === 0) {
      ElMessage.success(t('projectVars.batchDeleted', { n: res.deleted.length }))
    } else if (res.deleted.length === 0) {
      ElMessage.error(t('projectVars.batchNoneDeleted', { list: res.failed.map((f) => `#${f.id} ${f.reason_key ? t(f.reason_key) : f.reason}`).join(t('common.sep.semicolon')) }))
    } else {
      ElMessage.warning(
        t('projectVars.batchPartial', {
          del: res.deleted.length,
          fail: res.failed.length,
          list: res.failed.map((f) => `#${f.id} ${f.reason_key ? t(f.reason_key) : f.reason}`).join(t('common.sep.semicolon')),
        }),
      )
    }
    clearSelection()
    invalidateBankVars()
    await reload(page.value)
  } finally {
    batchDeleting.value = false
  }
}

onMounted(() => {
  reload()
  // 来源下拉的选项要单独取（与列表并行，不互相阻塞）
  // 来源筛选项是固定枚举（见 sourceOptions 注释），无需加载
})
watch(
  () => route.params.id,
  (id) => {
    projectId.value = Number(id)
    // ⚠️ 换项目必须清：明文缓存是**按 id 存**的，两个项目的变量 id 会撞车，
    // 不清就会出现「在新项目里看到上一个项目的变量明文」。
    keyword.value = ''
    sourceFilter.value = ''
    page.value = 1
    // 来源筛选项是固定枚举（见 sourceOptions 注释），换项目不变；要清的是
    // **已选值**，否则上一项目选的「自动写入」会被带到新项目。
    void reload(1)
  },
)
</script>

<style scoped>
/* 查询栏栅格与控件内框几何走全局 .mp-grid / .mp-query / .page-filter-input
   （styles/theme.css），本页不再自带副本 —— 各页各抄一份正是「标题规格分叉」
   的成因，由 scripts/page-style.test.mts 的负向守卫挡住。
   2026-10-10 三轮：旧的 .vars-page / .vars-filters / .filter-actions /
   .vars-page-bar 随 .mp-* 骨架一起删掉（筛选项现在由 .mp-fld 自带 label，
   不再借 el-form-item 的 label 位，所以「给 label 让 72px」这件事不存在了）。 */
.vars-value {
  margin-right: 8px;
  word-break: break-all;
}
/* 可点击的值单元格（2026-10-13）：点值本身开放大窗口，不再只靠操作列那枚图标。
   与数据银行抽屉的 .db-cell-clickable 同一套 affordance。 */
.vars-value-clickable { cursor: pointer; border-radius: 3px; }
.vars-value-clickable:hover { background: rgba(64, 158, 255, 0.12); text-decoration: underline; text-decoration-style: dotted; }
/* 值列右侧那两枚图标按钮：inline-flex + 4px 间距，跟着值一起排在一行末尾。
   原来是两枚文字按钮（各约 60px 宽），值本身被挤到只剩几十像素 —— 这一列
   的主内容恰恰是值。 */
.vars-value-ops {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  vertical-align: middle;
}
/* tooltip 的触发包裹层（见模板注释）：那层 `<span>` 是为了兜住 disabled 时
   不派发 mouseenter 的坑。这条规则只负责把它摆正成行内块 —— tooltip 的
   定位基准取自触发元素的盒子，span 若是裸 inline，它的盒子会被里面的
   el-button 撑成一条窄缝，tooltip 会贴着缝的中心弹出而不是按钮中心。 */
.vars-op-wrap {
  display: inline-flex;
  align-items: center;
}
/* 复用操作列 .vars-op 的 30×30 规格与 hover 变色，但本体换 el-button：
   值列要 :loading 转圈与 aria-label，原生 <button> 给不了。
   EP 的 link 按钮自带 padding:2px/height:auto，这里拉回 30×30 方块；
   相邻按钮的 margin-left:12px 归零，间距统一交给父容器的 gap。 */
.vars-op-btn.el-button.is-link {
  width: 30px;
  height: 30px;
  margin-left: 0;
  padding: 0;
  border-radius: var(--mp-radius-md);
  color: var(--mp-color-text-secondary);
}
.vars-op-btn.el-button.is-link:hover:not(.is-disabled) {
  background: var(--mp-color-bg-soft);
  color: var(--mp-color-primary);
}
/* 放大弹窗里的暗色代码框：底色/边框/字号走全局 .op-code-input
   （theme.css，BankOpDialog 的 scoped 副本本轮已删），这里只补高度。
   60vh 与 BankOpDialog 的 .op-expand-input 同值 —— 屏幕的六成，
   再多滚动条要滚两屏才看完。 */
.vars-expand-input {
  min-height: 60vh;
}
.vars-empty {
  color: var(--mp-color-text-secondary);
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
</style>
