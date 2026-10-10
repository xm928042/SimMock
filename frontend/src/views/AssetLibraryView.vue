<!--
  资源库页（规格 §8）：上传一次、多处引用。

  口径（别在没读规格的情况下改）：
  - **不生成服务端缩略图**。`<img>` 直接吃资源原字节 + CSS 缩放，
    服务端不做任何图像处理，前端也不引图像库。
  - **预览必须走 `fetchAssetBlob()`**，不能用 `rawUrl()` 直接喂 `<img>` ——
    预览端点要成员权限，而 `<img>` 发不了 Authorization 头（Bearer-only 鉴权）。
    详见 `@/api/assets` 的模块头注释。
  - **配额条按原始字节展示**，并把「实际入库约 ×1.33」这条口径放在 info 图标的
    悬浮提示里（2026-10-10 从常驻正文搬进去）：库里存的是 base64，体积比原始字节
    大 1.33 倍，不说清楚用户会以为配额算错了；只是它只值得在有人细究时出现，
    不该常驻占一行宽度、还跟页头标题抢同一档视觉权重。
  - **超限只提示不删**：管理员把配额调小后，已有资源照常可用，只是新上传被拦。
  - 「引用」列显示**引用它的响应模板数**（不是引用次数：同一份模板里写多次
    `asset:12` 只计 1）。字段由后端 `AssetListItem.ref_count` 每次聚合查询返回，
    `api/assets.ts` 有对应类型；无引用给 0。删除保护也靠同一列的语义 ——
    引用数 0 不等于一定删得掉（绕过 ORM 的写库会让派生列失准，见手册 §7.13）。
  - **筛选「点了才查」**（2026-10-10 用户确认）：只有「查询」按钮与名称框 / ID 框的
    Enter 会查；改字、改类型下拉、点 ✕ clear 都不查。原因是不一致的行为
    （改字不查、改下拉查）会让用户搞不清当前列表对应哪组条件。
  - **档位（预览 / 下载）只由操作列那个滑块呈现**（2026-10-10 删掉了并列的只读
    「展示」列：同一信息显示两遍）。DB 里仍是 inline / attachment，别动值。
-->
<template>
  <div class="al-page">
    <!--
      页头（2026-10-10 改版）：改用全局 `.page-header` / `.page-title` /
      `.page-subtitle`（`styles/theme.css`），**本页不再自带那三段的副本**。

      原来这里是自己一套 16px/700 的 `.al-title` + `.al-hint`，标题与副标题
      同一行 baseline 并排 —— 与项目列表 / 审计日志那套 22px/600 上下堆叠
      对不上，是「标题规格三套并存」的来源之一。现在全项目一套。
      上传 / 添加外部链接的位置、样式、canEdit 门禁**一字未动**；
      原先的「刷新」按钮已删：它的作用被筛选行的「查询」「重置」完全覆盖。
    -->
    <header class="page-header">
      <div>
        <h1 class="page-title">资源库</h1>
        <p class="page-subtitle">上传一次，响应模板多处引用</p>
      </div>
      <div class="al-actions">
        <el-upload
          v-if="canEdit"
          multiple
          :show-file-list="false"
          :before-upload="onPick"
          :http-request="noop"
        >
          <el-button size="small" type="primary" :loading="uploading">
            <el-icon><upload /></el-icon><span>上传文件</span>
          </el-button>
        </el-upload>
        <el-button v-if="canEdit" size="small" @click="openUrlDialog">
          <el-icon><Link /></el-icon><span>添加外部链接</span>
        </el-button>
      </div>
    </header>

    <!-- 配额：超限变红告警。管理员调小配额后不自动删已有资源，只提示 -->
    <el-alert
      v-if="overQuota"
      type="error"
      show-icon
      :closable="false"
      :title="quotaText"
      description="管理员已把配额调小。已有资源照常可用（不会自动删），但新上传会被拦。请先清理。"
      class="al-quota"
    />
    <p v-else class="al-quota-hint">
      {{ quotaText }}
      <!--
        ×1.33 的口径说明（2026-10-10）从常驻正文搬进 tooltip：
        它只是细究时才需要的解释，常驻占一行宽度、还把这一行拉到和页头标题
        同一档的视觉权重，抢注意力。悬浮在一个 info 图标上，信息一点没少。
      -->
      <el-tooltip content="按原始字节计；库里存的是 base64，实际入库约 ×1.33">
        <span class="al-quota-note"><el-icon><info-filled /></el-icon></span>
      </el-tooltip>
    </p>

    <!--
      筛选行（2026-10-10 改版，照 LogListView 的写法）：`el-form :inline` +
      `.page-filters` 栅格 + 「查询」「重置」两按钮。

      **触发规则（2026-10-10 用户确认「点了才查」）**：
        · Enter        → 查（保留为快捷键，但不是唯一入口）
        · 改字 / 改下拉 → **不查**（原来改下拉会查，改字不会 ——
          这套不一致的行为会让用户搞不清当前列表对应哪组条件）
        · 点 ✕ clear   → 不查（条件已空，等点查询）
        · 点「查询」    → 查；点「重置」→ 清空三条件 + 回第 1 页 + 查
      ⚠️ 类型下拉**不再**绑 @change="applyFilters()"。
    -->
    <el-form :inline="true" class="page-filters al-filters" label-width="72px" @submit.prevent>
      <el-form-item label="资源名">
        <el-input
          v-model="keyword"
          placeholder="搜索资源名"
          clearable
          class="page-filter-input"
          @keyup.enter="applyFilters()"
        />
      </el-form-item>
      <el-form-item label="类型">
        <el-select v-model="kindFilter" class="page-filter-input">
          <el-option v-for="o in ASSET_KIND_OPTIONS" :key="o.value" :label="o.label" :value="o.value" />
        </el-select>
      </el-form-item>
      <el-form-item label="资源 ID">
        <el-input
          v-model="assetIdRaw"
          placeholder="资源 ID"
          clearable
          class="page-filter-input"
          @keyup.enter="applyFilters()"
        />
      </el-form-item>
      <!-- 按钮组只是**普通栅格项**，与三个条件同排；不 `grid-column: 1 / -1`
           独占整行 —— LogListView 为此踩过坑（600~1600px 区间按钮与条件同行、
           中间留 700~800px 空白），记在 LogListView 的 .filter-actions 注释里。
           本页 3 条件 + 2 按钮，1280px 容器下 minmax(200px,1fr) 恰好 4 列一行。 -->
      <el-form-item class="filter-actions">
        <el-button type="primary" :loading="loading" @click="applyFilters()">
      <!-- ⚠️ **刻意不用 size="small"**：它给 24px 高，与 32px 的输入框不等高、
           基线错位 4px（对抗审计 D 项实测；logs/audit 两页都是 32px）。
           「参考调用日志」在这一条上就是参考 32px 那一档。 -->
          <el-icon><search /></el-icon><span>查询</span>
        </el-button>
        <el-button @click="onResetFilters">
          <el-icon><refresh-left /></el-icon><span>重置</span>
        </el-button>
      </el-form-item>
    </el-form>
    <p v-if="idError" class="al-err" data-testid="al-id-error">{{ idError }}</p>

    <el-table :data="rows" v-loading="loading" size="small" border row-key="id">
      <el-table-column label="预览" width="72" align="center">
        <template #default="{ row }">
          <!-- 图片：原字节 + CSS 缩放，不生成服务端缩略图。
               刻意不加 loading="lazy"：字节在 prefetchThumbs 里就已进缓存，
               lazy 拦不到任何网络请求，只给人虚假的安全感。真正的懒加载
               由 prefetchThumbs 的并发上限 + 字节预算承担。 -->
          <img
            v-if="thumbOf(row)"
            class="al-thumb"
            :src="thumbOf(row)"
            :alt="row.name"
            @error="onThumbError(row)"
          />
          <!--
            外部链接：给个能看目标地址的出口，否则用户无从确认自己填了什么。

            ⚠️ 提示从原生 `:title` 换成了 el-tooltip（2026-10-09）。原生 title 的四条毛病：
            ①悬停约 1 秒才出，扫一眼列表的节奏里根本等不到；
            ②系统样式、深色底上白底黑字，而且**不可选中** —— 想复制一段长 URL 做不到；
            ③单行不换行，超过一屏的地址只能看到开头，等于没给全；
            ④窄屏与键盘焦点下不触发。
            换掉之后：等宽 + 换行 + 可选中（样式见文件末尾 `:global(.al-url-tip)`）。
            链接本身**照旧可点**（新标签打开），只把提示从原生换成 tooltip。
          -->
          <el-tooltip
            v-else-if="row.kind === 'url' && row.url"
            :content="row.url"
            placement="top"
            popper-class="al-url-tip"
          >
            <a
              class="al-external"
              :href="row.url"
              target="_blank"
              rel="noopener noreferrer"
            >
              <el-icon :size="20"><Link /></el-icon>
            </a>
          </el-tooltip>
          <el-icon v-else class="al-icon"><document /></el-icon>
        </template>
      </el-table-column>
      <el-table-column prop="name" label="名称" min-width="160" show-overflow-tooltip />
      <!--
        资源 ID：**显示的就是引用串 `asset:<id>`，不是裸数字**。
        用户往响应模板「资源」格式正文里要粘的就是这一串（后端严格口径见
        `services/asset_refs.py::_STRICT_RE`）；只给个 `12` 他还得自己拼语法，
        等于没解决问题——这正是「资源库里没展示 id，不知道用什么 id」那条反馈。

        点一下复制走，成功给 toast 说清复制的是哪一串（页面上不止一个资源）。
        **刻意不进 `canEdit` 的 gate**：`canEdit` 只管「操作」列的增删改，
        而只读用户（viewer / 公开项目访客）同样要在响应模板里引用资源。

        实现抽在 `AssetRefCell.vue`：响应编辑器的「选择资源」弹窗要显示同一串，
        各写一份必然分叉（文案/样式改一处忘一处）。

        宽度 136：实测等宽 12px 下每字符 7.23px，格内可用 136 - 左右各 8px 边距 = 120px。
        用 124 的话可用只剩 108px，放不下 10 位 id（后端列宽是 INT，理论上界 10 位）；
        136 能把 `asset:9999999999` 整串放下不截断。给固定 width 而不是 min-width，
        是为了让「名称」继续吃掉剩余余量（窄屏布局见 8a01a3f）。
      -->
      <el-table-column label="资源 ID" width="136">
        <template #default="{ row }"><AssetRefCell :id="row.id" /></template>
      </el-table-column>
      <el-table-column label="类型" width="110">
        <template #default="{ row }">
          <el-tag size="small" :type="row.kind === 'upload' ? 'success' : 'warning'">
            {{ row.kind === 'upload' ? '本地上传' : '外部链接' }}
          </el-tag>
        </template>
      </el-table-column>
      <!--
        文件格式（原「MIME」列，2026-10-09 改名）：从「协议里的那个串」改成
        「这个文件是什么格式」，用户读的是格式而不是 content-type 的内部标识。

        ⚠️ **url 型显示 `—`，不是 `application/octet-stream`**：
        URL 型资源不存字节，mime 是后端硬编码的兜底值
        （`services/asset_store.py` 建 URL 型时写死 octet-stream），
        按扩展名推断是没有依据的 —— 那个值只表示「判不出来」，
        把它显示出来等于告诉用户「这是个二进制文件」，而他填的是张 png。
        与「大小」列对 url 型的同一套写法（那里是 size_bytes 恒为 0）。
      -->
      <el-table-column label="文件格式" width="120">
        <template #default="{ row }">
          {{ row.kind === 'url' ? '—' : row.mime }}
        </template>
      </el-table-column>
      <el-table-column label="大小" width="96" align="right">
        <template #default="{ row }">
          {{ row.kind === 'url' ? '—' : formatBytes(row.size_bytes) }}
        </template>
      </el-table-column>
      <el-table-column label="尺寸" width="96" align="right">
        <template #default="{ row }">
          {{ row.width && row.height ? `${row.width}×${row.height}` : '—' }}
        </template>
      </el-table-column>
      <!--
        引用数：与 AssetPicker.vue 的那一列同源同语义（`ref_count`，
        后端每次列表查询按当前页 id 聚合一次，非 N+1）。
        语义是「**有几份响应模板引用了它**」，不是引用次数 —— 同一份模板里
        写多次 `asset:12` 只计 1。`?? 0` 是为了单条创建/改名响应
        （`AssetRead` 没有这个字段）被塞进 rows 时不显示空白。
        注意 0 **不等于一定删得掉**：绕过 ORM 的写库会让派生列失准，
        真正的删除保护口径见手册 §7.13。
      -->
      <el-table-column label="引用" width="76" align="right">
        <template #default="{ row }">{{ row.ref_count ?? 0 }}</template>
      </el-table-column>
      <!--
        档位列（2026-10-10 删）：原先有一列 `label="展示"` 的**只读 tag**，
        而操作列里那个滑块显示的是**同一件事**（`inline-prompt` + active-text
        「预览」/ inactive-text「下载」），而且能改。同一信息在一张表里出现两遍，
        「预览与展示合二为一」这条反馈的根因就在这儿。

        删掉的是**列**，不是信息：档位仍由操作列的滑块独占呈现，且那是可改控件，
        用户可发现性比只读 tag 更高。

        ⚠️ 两处**没变**的语义，别顺手改回去：
        ① **只改展示词，DB 里的值仍是 inline / attachment**（`mock.py:1129` 按
           `asset_row.delivery == "attachment"` 决定要不要下发
           `Content-Disposition: attachment`，浏览器直接弹下载框）；
           改值等于改行为、要配迁移，没有理由动。
        ② 「内联 → 预览、下载 → 下载」这个改名（2026-10-09 用户确认）**继续成立**，
           只是现在只体现在滑块的 `active-text` / `inactive-text` 上。
           改它的理由：「内联」把「数据放哪儿」说成了「内容类型」，于是
           「图片也算资源吧」这种误解必然发生；这一档真实的含义是
           **响应怎么交付** —— 预览 = 直接把这张图显示出来；
           下载 = 带下载头、浏览器自己弹框（不需要用户先点一下）。
      -->
      <!--
        操作列：编辑（改名 + 改网址）/ 展示档位滑块 / 删除。

        ⚠️ 仍受 `canEdit` 管，且**只有**它受管：「资源 ID」列刻意留在 gate 外
        （只读用户也要能在响应模板里引用资源，见那一列的注释）。

        「改展示」从两个互斥按钮换成 el-switch（2026-10-09）：
        两个按钮（改为下载/改为预览）在这一行里挤掉近一半宽度，而用户读到的是
        **否定式**表述 —— 「改为下载」得在脑子里取一次反才知道当前是预览。
        滑块把当前档位直接画出来，开/关两态一目了然。

        宽度 200 → 130（2026-10-10）：档位列删掉后这一列只剩
        编辑(≈32) + 滑块(40) + 删除(32) + gap(8×2) + 内边距(16) ≈ 130。
        滑块本身一个字都没动（两态值 / inline-prompt / 两态文案 / @change 全在）。
      -->
      <!-- 148：编辑(≈28) + gap10 + 滑块(≈40) + gap10 + 删除(≈28) = 116，
               加格内左右各 8px 边距 = 132。原 130 是**三个控件零间距**
               时代的值（.al-ops 当时没有 gap），挤在一起看着像一坨
               （对抗审计 D/E 项截图实测）。 --><el-table-column label="操作" width="148" fixed="right" align="center">
        <template #default="{ row }">
          <div v-if="canEdit" class="al-ops">
            <el-button link size="small" type="primary" @click="openEdit(row)">编辑</el-button>
            <!-- 资源库这一级是**默认值来源**，模板级可以覆盖它，所以这里没有
                 「继承」这一态 —— 两态滑块就是完整的取值域。 -->
            <el-tooltip content="响应的展示方式：预览=直接显示，下载=带下载头" placement="top">
              <el-switch
                :model-value="row.delivery"
                active-value="inline"
                inactive-value="attachment"
                active-text="预览"
                inactive-text="下载"
                inline-prompt
                @change="onDeliveryChange(row, $event as Delivery)"
              />
            </el-tooltip>
            <el-button link size="small" type="danger" @click="onDelete(row)">删除</el-button>
          </div>
          <span v-else class="al-empty">只读</span>
        </template>
      </el-table-column>
    </el-table>

    <el-pagination
      class="al-page-bar"
      layout="prev, pager, next, total"
      :total="total"
      :page-size="PAGE_SIZE"
      :current-page="page"
      @current-change="reload"
    />

    <!--
      编辑弹窗（2026-10-09，原先只有「重命名」一个 prompt）：

      为什么不是 prompt：URL 型资源的地址此前**根本改不了** —— 填错了只能删掉重建，
      而删掉会连引用串一起没掉，所有引用它的模板都得改。prompt 也只有一个输入框，
      塞不下第二个字段，且没有位置放引用警告。
    -->
    <el-dialog
      v-model="editDialog"
      title="编辑资源"
      width="520px"
      :close-on-click-modal="false"
      @closed="resetEditForm"
    >
      <!--
        引用警告：**只在 `kind === 'url' && ref_count > 0` 时出现**。

        为什么必须有 `kind === 'url'` 这一半（2026-10-09 修）：
        原文案讲的是「改网址」，而**本地上传型压根没有网址字段** —— 对它说
        「改网址后它们会全部指向新地址」是句空转的话，用户会去找一个不存在的输入框。

        为什么 `ref_count > 0` 单独也不够：这条警告真正在提醒的副作用是
        「**下游行为会静默改变**」，而 PUT 只会改 `name` / `delivery` / `url`
        三个字段，**`filename` 全程不动**（见 `routers/assets.py` 的 PUT）。
        所以改名字**不会**改变下游收到的下载文件名，改展示档位也不改 ——
        唯独改 url 会让所有引用它的模板立刻指向新地址。
        警告只该出现在那个真的会出事的地方。
      -->
      <el-alert
        v-if="editRow?.kind === 'url' && (editRow?.ref_count ?? 0) > 0"
        type="warning"
        show-icon
        :closable="false"
        class="al-edit-warn"
        :title="`该资源被 ${editRow?.ref_count} 个响应模板引用，改网址后它们会全部指向新地址`"
      />
      <el-form ref="editFormRef" :model="editForm" :rules="editRules" label-width="64px" size="small">
        <el-form-item label="名称" prop="name">
          <el-input v-model="editForm.name" placeholder="字母/数字/下划线/连字符/中文" maxlength="100" />
        </el-form-item>
        <el-form-item v-if="editRow?.kind === 'url'" label="网址" prop="url">
          <el-input v-model="editForm.url" placeholder="https://example.com/a.png" maxlength="2048" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button size="small" @click="editDialog = false">取消</el-button>
        <el-button size="small" type="primary" :loading="editSaving" @click="onSaveEdit">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="urlDialog"
      title="添加外部链接"
      width="520px"
      :close-on-click-modal="false"
      @closed="resetUrlForm"
    >
      <el-form ref="urlFormRef" :model="urlForm" :rules="urlRules" label-width="64px" size="small">
        <el-form-item label="名称" prop="name">
          <el-input v-model="urlForm.name" placeholder="字母/数字/下划线/连字符/中文" maxlength="100" />
        </el-form-item>
        <el-form-item label="网址" prop="url">
          <el-input v-model="urlForm.url" placeholder="https://example.com/a.png" maxlength="2048" />
        </el-form-item>
      </el-form>
      <el-alert
        type="info"
        :closable="false"
        show-icon
        title="外部链接不会被平台抓取"
        description="响应时直接 302 跳转到该地址。外部站点挂了，这个资源也会失效；浏览器可能因对方 CORS 而无法直接预览。"
      />
      <template #footer>
        <el-button size="small" @click="urlDialog = false">取消</el-button>
        <el-button size="small" type="primary" :loading="urlSaving" @click="onCreateUrl">创建</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, inject, onBeforeUnmount, onMounted, ref, watch, type Ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { Document, InfoFilled, Link, RefreshLeft, Search, Upload } from '@element-plus/icons-vue'
import {
  MAX_PAGE,
  PAGE_SIZE,
  createUrlAsset,
  deleteAsset,
  fetchAssetBlob,
  formatBytes,
  listAssets,
  updateAsset,
  uploadAssets,
  type Asset,
  type Delivery,
} from '@/api/assets'
import { confirmAction } from '@/utils/confirm'
import { detailToUserText } from '@/utils/errorText'
import AssetRefCell from '@/components/workbench/AssetRefCell.vue'
import {
  ASSET_KIND_OPTIONS,
  THUMB_BYTES_BUDGET,
  THUMB_COUNT_MAX,
  assetKindParam,
  cacheThumbBytes,
  createThumbCache,
  disposeThumbCache,
  errorTextOf,
  parseAssetIdFilter,
  releaseThumb,
  reportUploadResult,
  thumbLimiter,
  thumbUrlFor,
  type UploadFailure,
} from '@/utils/assetLibrary'

const route = useRoute()

/** 项目 id 挂在父路由上；切项目时同一组件会复用，所以要跟着 route 走 */
const projectId = computed(() => Number(route.params.id) || 0)

/** 写权限沿用工作台注入：viewer 与公开访客只读；后端写接口另有 403 兜底 */
const canEdit = inject<Ref<boolean>>('canEditProject', ref(true))

const rows = ref<Asset[]>([])
const total = ref(0)
const usedBytes = ref(0)
const quotaBytes = ref(0)
const loading = ref(false)
const page = ref(1)
const keyword = ref('')

/* ---------- 筛选（2026-10-09）---------- */
/** 类型筛选。空串 = 不过滤（与 AssetPicker 同一口径与同一个选项表） */
const kindFilter = ref<'' | 'upload' | 'url'>('')
/** ID 输入框原始串；校验要针对用户实际敲的东西，所以不直接存 number */
const assetIdRaw = ref('')
/** 校验通过、真正发给后端的 id */
const assetIdFilter = ref<number | null>(null)
const idError = ref('')

/**
 * 应用筛选并回到第一页。**唯一的查询入口**（2026-10-10：「点了才查」）：
 * 「查询」按钮、名称框 / ID 框的 Enter 都落到这里；改字、改下拉、点 ✕ 都不查。
 *
 * ⚠️ ID 校验因此从「输入时」挪到了**这个函数入口**（2026-10-10）：
 * 填到一半（先输 `1` 再改成 `12`）不该红着提示「不是数字」——那是在用户还没
 * 打算查的时候替他下结论。非法时不发请求、照旧显示 `idError`：
 * 前端这道拦体验，后端 `asset_id: int = Query(None, ge=1)` 拦契约，互不依赖。
 */
function applyFilters() {
  const res = parseAssetIdFilter(assetIdRaw.value)
  if (!res.ok) {
    idError.value = res.message
    return
  }
  idError.value = ''
  assetIdFilter.value = res.value
  void reload(1)
}

/**
 * 「重置」：清空三个条件 + 回第 1 页 + 查（照 LogListView 的 `onReset`）。
 *
 * ⚠️ `assetIdFilter` 也必须一起清，规格 §3.3 的清单里漏了它：
 *   `reload()` 读的是 `assetIdFilter` 而不是 `assetIdRaw`，只清输入框的话，
 *   「重置」之后三个框看着都是空的、列表却仍按旧 id 过滤 —— 用户没地方查错。
 */
function onResetFilters() {
  keyword.value = ''
  kindFilter.value = ''
  assetIdRaw.value = ''
  idError.value = ''
  assetIdFilter.value = null
  void reload(1)
}

const quotaText = computed(
  () => `已用 ${formatBytes(usedBytes.value)} / 上限 ${formatBytes(quotaBytes.value)}`,
)
/** 超限判定放在页面而不是后端：后端只给两个数字，「超没超」由前端比 */
const overQuota = computed(() => quotaBytes.value > 0 && usedBytes.value > quotaBytes.value)

/* ---------- 缩略图 ----------
 * 预览端点要成员权限（Bearer 头），<img src> 发不了这个头，所以先经 axios
 * 取字节再转 objectURL。**按 asset.id 缓存**：后端只有 PUT 能改资源，而它
 * 只改 name/delivery，字节不可变 —— 所以同一 id 的 blob 可以一直复用，
 * 翻页/重命名不必重新拉。objectURL 在组件卸载时统一 revoke。
 */
const thumbs = ref<Record<number, string>>({})
const thumbBroken = ref<Record<number, boolean>>({})
const thumbPending = new Set<number>()
/**
 * 缓存本体与预算都在 `utils/assetLibrary.ts`（纯函数、可被既有测试运行器 import）。
 * 本组件只负责调用 + 拿返回值去 revoke。
 *
 * 预算与淘汰策略**不要**在这里改数字或改策略：那里有测试钉住
 * 「当页条目不被驱逐」「累计字节与条目一致」「卸载后不再登记」等性质，
 * 改这边等于绕过测试。
 */
const cache = createThumbCache()

/** 当前页的 id 集合。淘汰时受保护 —— 否则同页先到的缩略图会互相挤掉。 */
let currentIds = new Set<number>()

function thumbOf(row: Asset): string {
  if (!row.mime.startsWith('image/')) return ''
  if (thumbBroken.value[row.id]) return ''
  return thumbUrlFor(cache, row.id) ?? ''
}

/** 淘汰并把回收的 url 同步出 thumbs（渲染用的映射）。 */
function syncThumbsFromCache(): void {
  const next: Record<number, string> = {}
  for (const entry of cache.entries.values()) next[entry.id] = entry.url
  thumbs.value = next
}

function releaseThumbUrl(url: string): void {
  const gone = releaseThumb(cache, url)
  if (gone === undefined) return
  URL.revokeObjectURL(gone.url)
  syncThumbsFromCache()
}

async function loadThumb(row: Asset) {
  if (!row.mime.startsWith('image/')) return
  if (thumbPending.has(row.id)) return
  thumbPending.add(row.id)
  try {
    const out = await cacheThumbBytes(
      cache,
      row.id,
      async () => {
        const { data } = await fetchAssetBlob(projectId.value, row.id)
        return data
      },
      // 注入而非直接用 URL.*：整段流程（含卸载后的就地 revoke）因此可被
      // node 下既有测试运行器覆盖 —— 上一版它待在 .vue 里，复审实测三个
      // 相关变异全部 ESCAPED。
      { createUrl: (b) => URL.createObjectURL(b), revokeUrl: (u) => URL.revokeObjectURL(u) },
      {
        budgetBytes: THUMB_BYTES_BUDGET,
        countMax: THUMB_COUNT_MAX,
        keepIds: currentIds, // 当页受保护：装不下时宁可短暂超出也不驱逐
      },
    )
    if (out.status === 'cached' || out.evicted > 0) syncThumbsFromCache()
    if (out.status === 'failed') {
      // 预览失败（403/404/字节损坏）不弹 toast：缩略图是装饰，一页 20 张图
      // 逐张弹提示等于把页面糊满。退回文件图标即可。
      thumbBroken.value = { ...thumbBroken.value, [row.id]: true }
    }
  } finally {
    thumbPending.delete(row.id)
  }
}

/** <img> 解码失败（脏数据被后端降级成 octet-stream 等）→ 退回文件图标 */
function onThumbError(row: Asset) {
  const url = thumbUrlFor(cache, row.id)
  if (url !== undefined) releaseThumbUrl(url)
  thumbBroken.value = { ...thumbBroken.value, [row.id]: true }
}

function revokeAllThumbs() {
  // disposeThumbCache 置 disposed 位并返回全部条目：在途请求回来时 putThumb
  // 会拒绝登记（就地 revoke），闸门队列里剩余任务也不再发请求。
  for (const entry of disposeThumbCache(cache)) URL.revokeObjectURL(entry.url)
  thumbs.value = {}
  thumbBroken.value = {}
}

onBeforeUnmount(revokeAllThumbs)

/**
 * 并发受限地预取整页缩略图。
 *
 * `thumbLimiter` 是 `utils/assetLibrary.ts` 的**模块级单例**（不在本组件里造），
 * 所以重叠调用的总并发也被限住 —— 每次调用各开一个池的话，连点分页 N 次
 * 就是 N × THUMB_CONCURRENCY 个 worker 同时在飞（复审 Important-2）。
 *
 * 用 `allSettled` 而非 `all`：一个条目失败不该让整批的其余结果被丢弃。
 */
async function prefetchThumbs(items: Asset[]) {
  const rows = items.filter((r) => r.mime.startsWith('image/'))
  await Promise.allSettled(rows.map((row) => thumbLimiter.run(() => loadThumb(row))))
}

/* ---------- 列表 ---------- */
async function reload(p = 1) {
  if (!projectId.value) return
  // 后端 page 上界 1_000_000，越界是 422 不是空集，所以前端自己钳住
  let target = Math.min(Math.max(1, Math.floor(p)), MAX_PAGE)
  loading.value = true
  const query = {
    keyword: keyword.value,
    kind: assetKindParam(kindFilter.value),
    assetId: assetIdFilter.value,
  }
  try {
    let { data } = await listAssets(projectId.value, { page: target, ...query })
    // 删掉本页最后一条后回退一页重取，别把用户晾在空白页上。
    // 只回退一级：列表在重取期间不会变得更空，一级足够，且不给请求放大留口子。
    if (data.items.length === 0 && target > 1) {
      target -= 1
      ;({ data } = await listAssets(projectId.value, { page: target, ...query }))
    }
    page.value = target
    rows.value = data.items
    // 换页后当页保护集合随之更新：上一页的内容这才变成可驱逐对象
    currentIds = new Set(data.items.map((r) => r.id))
    total.value = data.total
    usedBytes.value = data.used_bytes
    quotaBytes.value = data.quota_bytes
    void prefetchThumbs(data.items)
  } catch {
    // 拦截器已提示；列表保持上一帧，不清空成「假空态」
  } finally {
    loading.value = false
  }
}

/* ---------- 上传 ---------- */
const uploading = ref(false)
const queue: File[] = []

/** el-upload 的 http-request 置空：真正提交走 uploadAssets，便于自己控错误与文案 */
function noop() {
  /* 见上方注释 */
}

/**
 * `:before-upload` 自行提交，**一次一个**。
 * 一次传一整批时，超限/超大小的错误文案说不清是哪个文件，拒了用户也不知道
 * 该换哪个；逐个传则只需拒绝这一个。
 * 批量条数由后端 check_batch_size 兜底，这里不重复实现。
 *
 * ⚠️ 但**「点名」只对部分文案成立**，别一概而论：
 * - 超单文件大小 → 后端文案已含净化后的文件名（页面不再前置，否则文案重复）
 * - 撞名（唯一索引）→ 「资源名已存在，请换一个名字」，不含文件名 → 页面前置
 * - 超项目配额 → 「项目资源已用 X MB / 上限 Y MB，请先清理」，不含文件名 → 页面前置
 *
 * 谁该负责点名由 `shouldPrefixFileName()` 判断，逻辑与测试都在
 * `utils/assetLibrary.ts`。
 *
 * 逐个串行（而不是并发）：既让按钮 loading 态有意义，也避免一次拖 20 个文件
 * 同时打满连接数。
 */
function onPick(file: File) {
  queue.push(file)
  void drainQueue()
  return false
}

/**
 * 逐个上传，一次一个。
 *
 * 用 `silent: true` 交出 toast 所有权：页面要组装**带文件名**的文案（后端撞名
 * 与超配额两类文案都不含文件名），逐条 toast 会把屏幕糊满。
 */
async function drainQueue() {
  if (uploading.value) return
  uploading.value = true
  let ok = 0
  const failures: UploadFailure[] = []
  try {
    while (queue.length) {
      const f = queue.shift() as File
      try {
        await uploadAssets(projectId.value, [f], undefined, true)
        ok += 1
      } catch (e) {
        failures.push({
          file: f.name,
          reason: errorTextOf(e, '上传失败，请稍后再试', detailToUserText),
        })
      }
    }
  } finally {
    uploading.value = false
  }
  if (ok > 0) await reload(1)
  const result = reportUploadResult(ok, failures)
  if (result.level === 'success') ElMessage.success(result.text)
  else if (result.level === 'warning') ElMessage.warning(result.text)
}

/* ---------- 表单校验口径（全文件唯一一份） ----------
 * 两个弹窗（添加外部链接 / 编辑）都要校验「名称 + 网址」，两条正则各写一份
 * 必然漂移 —— 所以提成常量，下面两处 rules 都从这里派生。
 *
 * ⚠️ 名字与后端 `_NAME_RE` / `_URL_RE`（asset_store.py）逐字对齐：
 * 不在前端先卡一道的话，用户要靠一次 400 才 learn 到规则。
 * 两条正则**都没有**「字母开头」约束，别擅自收紧成那样。
 */

/** 名称：字母/数字/下划线/连字符/中文，1~100 字符 */
const NAME_PATTERN = /^[A-Za-z0-9_\u4e00-\u9fa5-]{1,100}$/
const NAME_MSG = '只能含字母/数字/下划线/连字符/中文，1~100 字符'
/**
 * 网址：http/https 开头 + 不含空白。
 * ⚠️ **i flag 不可省**：后端 `_URL_RE` 带 `re.IGNORECASE`，
 * `HTTPS://x.com` 后端收，这里漏了 i 就会假拒用户一个后端认可的地址。
 */
const URL_PATTERN = /^https?:\/\/\S+$/i
const URL_MSG = '网址需以 http:// 或 https:// 开头'

/* ---------- 外部链接 ---------- */
const urlDialog = ref(false)
const urlSaving = ref(false)
const urlFormRef = ref<FormInstance>()
const urlForm = ref({ name: '', url: '' })
const urlRules: FormRules = {
  name: [
    { required: true, message: '请输入名称', trigger: 'blur' },
    { pattern: NAME_PATTERN, message: NAME_MSG, trigger: 'blur' },
  ],
  url: [
    { required: true, message: '请输入网址', trigger: 'blur' },
    { pattern: URL_PATTERN, message: URL_MSG, trigger: 'blur' },
  ],
}

function openUrlDialog() {
  urlDialog.value = true
}
function resetUrlForm() {
  urlForm.value = { name: '', url: '' }
  urlFormRef.value?.clearValidate()
}

async function onCreateUrl() {
  if (!urlFormRef.value) return
  const valid = await urlFormRef.value.validate().catch(() => false)
  if (!valid) return
  urlSaving.value = true
  try {
    await createUrlAsset(projectId.value, {
      name: urlForm.value.name,
      url: urlForm.value.url,
    })
    ElMessage.success('已创建')
    urlDialog.value = false
    await reload(1)
  } catch {
    // 拦截器已提示（含「网址不能含中文或特殊字符」等后端文案）
  } finally {
    urlSaving.value = false
  }
}

/* 引用串（`asset:<id>`）的显示与复制已搬进 components/workbench/AssetRefCell.vue：
   「选择资源」弹窗要显示同一串，各写一份必然分叉（改文案/样式只改一处）。
   组件的只读态说明见那里的文件头注释。 */

/* ---------- 编辑（改名 + 改网址） ---------- */
const editDialog = ref(false)
const editSaving = ref(false)
const editFormRef = ref<FormInstance>()
/** 正在编辑的那一行。null = 弹窗关着（此时「网址」字段整个不渲染） */
const editRow = ref<Asset | null>(null)
const editForm = ref({ name: '', url: '' })

/**
 * 编辑弹窗的 rules：**从上面那一份共享常量派生**，不另抄正则。
 * 「网址」只在 url 型才有校验规则 —— upload 型没有这个输入框，
 * 挂一条它看不见的规则进来，用户改个名字却被一条不存在的字段拦住。
 */
const editRules = computed<FormRules>(() => {
  const rules: FormRules = {
    name: [
      { required: true, message: '请输入名称', trigger: 'blur' },
      { pattern: NAME_PATTERN, message: NAME_MSG, trigger: 'blur' },
    ],
  }
  if (editRow.value?.kind === 'url') {
    rules.url = [
      { required: true, message: '请输入网址', trigger: 'blur' },
      { pattern: URL_PATTERN, message: URL_MSG, trigger: 'blur' },
    ]
  }
  return rules
})

function openEdit(row: Asset) {
  editRow.value = row
  editForm.value = { name: row.name, url: row.url ?? '' }
  editDialog.value = true
}

function resetEditForm() {
  editRow.value = null
  editForm.value = { name: '', url: '' }
  editFormRef.value?.clearValidate()
}

async function onSaveEdit() {
  if (!editFormRef.value || !editRow.value) return
  const valid = await editFormRef.value.validate().catch(() => false)
  if (!valid) return
  editSaving.value = true
  // ⚠️ url **只在 url 型带上**：后端 AssetUpdate 规定「只有 kind == "url" 的
  // 资源能改 url」，upload 型带了会被 400 拒（而用户只想改个名字）。
  const body: { name: string; url?: string } = { name: editForm.value.name }
  if (editRow.value.kind === 'url') body.url = editForm.value.url
  try {
    await updateAsset(projectId.value, editRow.value.id, body)
    ElMessage.success(body.url === undefined ? '已改名' : '已更新名称与网址')
    editDialog.value = false
    await reload(page.value)
  } catch {
    // 拦截器已提示后端文案（含「资源名已存在，请换一个名字」等）。
    // 这里只补一句兜底：否则在「拦截器恰好没提示」的路径下用户点了没反应，
    // 会以为已经改成功了（页面上的名字却没动）。
    ElMessage.error('保存失败，请手动确认当前资源信息')
  } finally {
    editSaving.value = false
  }
}

/* ---------- 行操作 ---------- */
/**
 * 展示档位（2 态滑块）。
 *
 * 资源库这一级是**默认值来源** —— 模板级可以覆盖它，所以没有「继承」这一态，
 * inline/attachment 两态就是完整取值域（DB 里也仍是这两个值，不要改语义）。
 *
 * `:model-value` 是单向绑的：切换后靠 reload 用后端的真值回填。
 * 这样失败时界面自动弹回原档位，不会停在一个后端根本没存下来的错档位上。
 */
async function onDeliveryChange(row: Asset, next: Delivery) {
  try {
    await updateAsset(projectId.value, row.id, { delivery: next })
  } catch {
    // 拦截器已提示（非图片资源改内联会被 400 拒）
  }
  // ⚠️ **无条件**重取，且只重取一次：成功要用后端的新档位，失败要把开关弹回真值。
  //   放在 catch 里重取会漏掉成功路径（开关停在没存下来的错档位上），
  //   try 与 catch 各写一次则两次请求都是多余的。
  await reload(page.value)
}

async function onDelete(row: Asset) {
  if (!(await confirmAction(`删除资源「${row.name}」？`, '删除确认'))) return
  try {
    await deleteAsset(projectId.value, row.id)
    ElMessage.success('已删除')
    // 缩略图缓存按 id 存，删掉后顺手回收它的 objectURL
    const url = thumbUrlFor(cache, row.id)
    if (url !== undefined) releaseThumbUrl(url)
    if (thumbBroken.value[row.id] !== undefined) {
      const nextBroken = { ...thumbBroken.value }
      delete nextBroken[row.id]
      thumbBroken.value = nextBroken
    }
    await reload(page.value)
  } catch {
    // 拦截器原样呈现后端文案：被引用时 400 且逐个点名引用位置，不在此处复述
  }
}

/* ---------- 生命周期 ---------- */
onMounted(() => reload(1))
watch(projectId, () => {
  // 切项目：缩略图缓存按 asset.id 存，换项目后同一 id 指向别的资源。
  // 注意这只清掉**已到手的**缓存；在途的 fetchAssetBlob 没有被取消，
  // 它们回来后仍会按自己的 id 进缓存（受字节预算约束，不会无界增长）。
  revokeAllThumbs()
  page.value = 1
  void reload(1)
})
</script>

<style scoped>
.al-page {
  display: flex;
  flex-direction: column;
  min-height: 0;
}

/*
  页头的 `.page-header` / `.page-title` / `.page-subtitle` 已抽到
  `styles/theme.css`（2026-10-10）—— 本文件原先那份 `.al-head` /
  `.al-title-row` / `.al-title` / `.al-hint` 副本**已删**，别再写回来：
  那正是「全项目三套标题规格并存」的成因。
  只留 `.al-actions`（上传 / 添加外部链接那一组）。

  ⚠️ 这里原本写的是 HTML 注释 `<!-- … -->`，而它**在 `<style>` 段里**：
  Vue 的 SFC 编译器把 style 段交给 postcss，postcss 认 HTML 注释但认不完整，
  `npm run build` 直接挂在 `Unexpected '!'`（`npm test` / `vue-tsc` 都不碰 CSS，
  所以那两道闸门全绿，只有打包才炸）。CSS 段里一律写 C 风格块注释。
*/
.al-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}
.al-actions :deep(.el-upload) {
  display: inline-flex;
}

/* 配额：常态一行**次级**小字，超限换成 el-alert（那是真要人处理的事，别降级） */
.al-quota {
  margin-bottom: 12px;
}
.al-quota-hint {
  margin: 0 0 12px;
  font-size: 12px;
  color: var(--mp-color-text-secondary);
}
/* ×1.33 的口径说明（2026-10-10）：从常驻正文搬进 tooltip 的 info 图标。
   信息一点没少（正文 → 悬浮），但不再常驻占一行宽度、也不再抢注意力。 */
.al-quota-note {
  margin-left: 2px;
  cursor: help;
  color: var(--mp-color-text-placeholder);
  vertical-align: -1px;
}

/* 筛选行的栅格与控件几何（.page-filters / .page-filter-input）在全局
   theme.css —— 与项目列表 / 调用日志同源，各页不再各抄一份。
   这里只留本页特有的：按钮组参与栅格流时不允许被内容撑宽。
   ⚠️ **不要**在这里写 `.page-filters { … }`：那五个类是全局唯一定义，
   本地再写一份就是「第三份副本」，`page-style.test.mts` 的负向守卫会红。
   所以下外边距挂在页面私有的 .al-filters 上（原来它也带 margin-bottom: 12px，
   改用全局栅格后这层间距没了，表格会贴上来）。 */
/* 筛选轨流头通用的 200px 是给「无 label」页面定的；本页三个筛选项都带 label
   （label-width 72px），轨宽到 272px 才能让输入框保持可用宽度（否则只剩 128px）。
   与 ProjectVarsView 同设，同理。 */
.al-filters {
  margin-bottom: 12px;
  grid-template-columns: repeat(auto-fit, minmax(min(272px, 100%), 1fr));
}
/* 动作区自身没有 label，补 72px 空栏位才能与各列输入框左边缘成一条纵线
   （否则按钮比上方输入框向左突出一截，一列列扫过去全是锯齿）。 */
.filter-actions :deep(.el-form-item__content) {
  padding-left: 72px;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
  box-sizing: border-box;
}
.filter-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}
.filter-actions {
  min-width: 0;
}
/* 错误提示独立成行，不挤动表格 —— 表格跳动会让「哪行被筛掉了」更难判断 */
.al-err {
  margin: 12px 0 12px;
  font-size: 12px;
  color: var(--mp-color-danger, #f56c6c);
}

/* 缩略图：原字节 + CSS 缩放，服务端不生成任何缩略图 */
.al-thumb {
  width: 48px;
  height: 48px;
  object-fit: cover;
  border-radius: var(--mp-radius-md);
  border: 1px solid var(--mp-color-border-light);
  background: var(--mp-color-bg-soft);
  display: block;
}
.al-icon {
  font-size: 20px;
  color: var(--mp-color-text-placeholder);
  vertical-align: middle;
}
.al-external {
  color: var(--mp-color-primary);
  font-size: 20px;
  display: inline-flex;
  vertical-align: middle;
}

/*
  URL 悬浮提示（需求③，替代原生 title）。
  ⚠️ 必须 `:global(...)`：tooltip 的 popper 被 teleport 到 body 上，
  scoped 的 data-v 属性不在它身上 —— 写成 `.al-url-tip{...}` 会编译成
  `.al-url-tip[data-v-xxx]` 而永不命中（样式写了、界面上一点变化都没有）。
  等宽栈与 TemplateEditor / MatchCondRow / AssetRefCell 一致
  （仓里没有全局等宽类，`.mono` 是 ProjectListView 的 scoped）。
  ⚠️ 类名不能叫 `.al-ref` —— 那个已经被 AssetRefCell.vue 用了。
*/
:global(.al-url-tip) {
  max-width: 420px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  line-height: 1.5;
  /* 长 URL 要能看完；也让鼠标能进去选中复制（原生提示做不到这件事） */
  word-break: break-all;
  user-select: text;
}

/* 编辑弹窗：引用警告与表单之间留一点间距 */
.al-edit-warn {
  margin-bottom: 12px;
}

/* 「引用串」一格的等宽样式已搬进 AssetRefCell.vue（弹窗那一格要用同一份） */

/* gap 是必须的：原先这里**没有间距**，编辑/滑块/删除三个控件直接贴死，
   在 130px 格里读起来像一坨而不是三个动作（对抗审计实测）。 */
.al-ops {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
}
.al-empty {
  font-size: 12px;
  color: var(--mp-color-text-placeholder);
}

.al-page-bar {
  margin-top: 12px;
  justify-content: flex-end;
}
</style>
