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
  <!-- ★ 统一列表页骨架 .mp-*（theme.css，五页共用）：整页一个外框，块间 1px
       分隔线 —— 页头 → 查询栏 → 操作栏 → 表格 → 分页。
       旧的 .al-page + .page-header 是本次改版前的老骨架，已由 .mp-* 取代。
       ⚠️ 页面描述已移除（2026-10-10 用户「把页面描述去掉，没什么用」）。 -->
  <div class="mp-page" ref="pageRef">
    <div class="mp-sec mp-head">
      <h1 class="mp-title">{{ t('assets.title') }}</h1>
      <!-- 页头右侧：存储配额。原来是页面上方一整条 el-alert / <p>，
           常驻占一行宽度、还和标题抢视觉权重；改成小号计量条后只在
           超限时才变红告警（超限的那条 alert 仍在，见下方 mp-query 之后）。 -->
      <div class="mp-head-r">
        <span class="al-quota-inline">
          {{ quotaText }}
          <!--
            ×1.33 的口径说明从常驻正文搬进 tooltip：它只是细究时才需要的解释，
            常驻占一行宽度。悬浮在一个 info 图标上，信息一点没少。
          -->
          <el-tooltip :content="t('assets.quotaTip')">
            <span class="al-quota-note"><el-icon><info-filled /></el-icon></span>
          </el-tooltip>
        </span>
      </div>
    </div>

    <!--
      命令式上传：上传动作现在由「新增」下拉触发，文件选择框交给一个**原生
      隐藏 input** 持住，onAddCommand 里调 fileInput.value.click() 打开它。

      ⚠️ 为什么必须换掉 el-upload（2026-10-11 回归修复，根因已对 EP 2.14.2
         源码实证，不是猜的）：
        el-upload 的 submit() **根本不是打开文件框** ——
        `element-plus/es/components/upload/src/use-handlers.mjs:87`：
          uploadFiles.value.filter(({ status }) => status === 'ready')
                             .forEach(({ raw }) => raw && uploadRef.value.upload(raw))
        它只把**已经在 EP 内部列表里、状态还是 ready** 的文件重新提交一遍。
        而 `:before-upload` 返回 false 时，EP 在
        `upload-content.vue_vue_type_script_setup_true_lang.mjs:63` 走
        `props.onRemove(rawFile); return` —— 文件被踢出列表。于是 submit()
        过滤出来的是空数组，什么都不做：用户点「上传文件」毫无反应。
        （载体还被 .al-upload-hidden 藏成 0×0 + pointer-events:none，
         用户也没法直接点它选文件，两条路都是死的。）
        原生 input 没这套内部状态机：脚本 click() 直接开文件框，
        display:none 也不影响。
      ⚠️ 刻意不写 accept：后端按**内容嗅探**定类型，没有扩展名白名单（只拒
        脚本类），写任何 accept 都会把后端本来收的文件挡在选择框外。
    -->
    <input
      v-if="canEdit"
      ref="fileInput"
      type="file"
      multiple
      style="display: none"
      @change="onFilesPicked"
    />

    <!-- 配额超限告警：只在超限时出现，管理员调小配额后不自动删已有资源，只提示 -->
    <div v-if="overQuota" class="mp-sec al-quota-sec">
      <el-alert
        type="error"
        show-icon
        :closable="false"
        :title="quotaText"
        :description="t('assets.overQuotaDesc')"
        class="al-quota"
      />
    </div>

    <!--
      查询栏（统一骨架）：前置「查询栏」label + 三个筛选项，按钮组在右侧。

      **触发规则（2026-10-10 用户确认「点了才查」）**：
        · Enter        → 查（保留为快捷键，但不是唯一入口；<form @submit.prevent>
                          兜住所有输入框，新增筛选项不用再补 @keyup.enter）
        · 改字 / 改下拉 → **不查**（原来改下拉会查、改字不会 —— 这套不一致的
          行为会让用户搞不清当前列表对应哪组条件）
        · 点 ✕ clear   → 不查（条件已空，等点查询）
        · 点「查询」    → 查；点「重置」→ 清空三条件 + 回第 1 页 + 查

      ⚠️ 上传 / 添加外部链接 从页头搬到查询栏右侧（图 3 决定：查询、重置、
         新增、导入导出都在查询栏）。它们与筛选/查询是同一组「准备数据」的
         动作；放页头右侧会被读成页面级操作。canEdit 门禁与位置迁移前一致。
      ⚠️ 按钮**刻意不用 size="small"**：24px 与 30px 的输入框不等高、基线错位
         4px（对抗审计 D 项实测）。高度由 theme.css 容器查询分档给
         （L 32 / M 30 / XS 28），不逐页写死。
    -->
    <div class="mp-sec mp-query">
      <form class="mp-query-body" @submit.prevent="applyFilters()">
        <div class="mp-grid mp-grid-fixed mp-grid--4">
          <div class="mp-fld">
            <span class="mp-fld-l">{{ t('assets.nameLabel') }}</span>
            <el-input
              v-model="keyword"
              :placeholder="t('assets.namePlaceholder')"
              clearable
              class="page-filter-input"
            />
          </div>
          <div class="mp-fld">
            <span class="mp-fld-l">{{ t('assets.colKind') }}</span>
            <el-select v-model="kindFilter" class="page-filter-input">
              <el-option v-for="o in ASSET_KIND_OPTIONS" :key="o.value" :label="t(o.labelKey)" :value="o.value" />
            </el-select>
          </div>
          <div class="mp-fld">
            <span class="mp-fld-l">{{ t('assets.idPlaceholder') }}</span>
            <el-input
              v-model="assetIdRaw"
              :placeholder="t('assets.idPlaceholder')"
              clearable
              class="page-filter-input"
            />
          </div>
          <!-- ⚠️ 按钮是栅格最后一项，与输入框共享列基准、真正并排。
               只剩「查询/重置」两个，但仍保留 --wide（占 2 列）：5 列档
               3 筛选项 + 2 列 = 5 满行；4 列档 --wide 的 span 已降到 1 列
               （见 theme.css 1199 档），3 + 1 = 4 也满行。
               「新增」2026-10-29 移到列表操作栏（用户要求：查询栏只留查询/重置）。 -->
          <div class="mp-acts">
            <el-button type="primary" :loading="loading" @click="applyFilters()">
              <el-icon><search /></el-icon><span>{{ t('common.action.search') }}</span>
            </el-button>
            <el-button @click="onResetFilters">
              <el-icon><refresh-left /></el-icon><span>{{ t('common.action.reset') }}</span>
            </el-button>
          </div>
        </div>
      </form>
    </div>
    <div v-if="idError" class="mp-sec al-err-sec">
      <p class="al-err" data-testid="al-id-error">{{ idError }}</p>
    </div>

    <!--
      列表操作栏：计数 + 批量删除。
      ⚠️ 与全局变量页同一套交互（选中计数 / 清空 / 删除选中）。
      ⚠️ 只读用户整组不渲染 —— 本页的删除还带缩略图 objectURL 回收，只读用户
         点不了删除，给个灰按钮只会误导。
    -->
    <div ref="barRef" class="mp-sec mp-bar">
      <div class="mp-bar-l">
        <i18n-t keypath="common.list.totalItems" tag="span" class="mp-sel">
          <template #n><b>{{ total }}</b></template>
        </i18n-t>
        <template v-if="canEdit">
          <!-- 计数可点：弹出来看选了哪些、能单条移除。与调用日志页同一处置 ——
               只显示一个数字的话，选多了想核对得回表格里逐行找。 -->
          <i18n-t keypath="logs.selectedItems" tag="span" class="mp-sel">
            <template #n>
              <el-button
                link
                type="primary"
                class="al-sel-count"
                :disabled="selectedIds.length === 0"
                @click="selectedVisible = true"
              >{{ selectedIds.length }}</el-button>
            </template>
          </i18n-t>
          <el-button link type="primary" :disabled="selectedIds.length === 0" @click="clearSelection">
            <el-icon><close /></el-icon><span>{{ t('logs.clear') }}</span>
          </el-button>
          <el-button
            type="danger"
            plain
            :disabled="selectedIds.length === 0"
            :loading="batchDeleting"
            @click="onBatchDelete"
          >
            <el-icon><delete /></el-icon><span>{{ t('logs.deleteSelected') }}</span>
          </el-button>
          <!-- 2026-10-29（用户：「之前让你改的几个页面新增功能都有问题，应该放在左侧，
             和批量重置等功能一样放在同一个背景里」）：新增类按钮归操作行**左侧**，
             与计数 / 批量操作同组；右侧（.mp-bar-r）不再单挂一个主按钮 ——
             那会让它在窄屏压到批量按钮上（用户截图：新建用户盖住批量禁用）。
             ⚠️ 顺序放在批量操作之后：批量按钮作用于「已选中的行」，新增作用于
             整张表，视觉上从"对选中做什么"收尾到"造一条新的"。 -->
          <el-dropdown trigger="click" @command="onAddCommand">
            <el-button type="primary" plain>
              <el-icon><plus /></el-icon><span>{{ t('assets.newAsset') }}</span>
              <el-icon class="mp-act-arrow"><ArrowDown /></el-icon>
            </el-button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="upload">
                  <el-icon><upload /></el-icon>{{ t('assets.uploadFile') }}
                </el-dropdown-item>
                <el-dropdown-item command="url">
                  <el-icon><Link /></el-icon>{{ t('assets.addUrl') }}
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </template>
      </div>
    </div>

    <!-- 表格外包 .mp-tbl-scroll：列宽保持自然宽度，窄屏在容器内横向滚。
         .app-main 是 overflow-x:hidden，不包这一层宽表格会被裁掉而不是滚动。 -->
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
             列宽 96px 与调用日志/用户管理一致 —— .cell 左右各 12px padding 吃掉
             24px，数字放不下会逐字换行；96px 覆盖到 7 位数。 -->
        <el-table-column type="index" label="#" min-width="64" :index="rowIndex" :resizable="false" />
      <el-table-column :label="t('assets.colPreview')" width="72" align="center" resizable>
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
      <el-table-column prop="name" :label="t('common.field.name')" min-width="160" show-overflow-tooltip resizable />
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
      <el-table-column :label="t('assets.idPlaceholder')" width="136" resizable>
        <template #default="{ row }"><AssetRefCell :id="row.id" /></template>
      </el-table-column>
      <el-table-column :label="t('assets.colKind')" width="90" resizable>
        <template #default="{ row }">
          <el-tag size="small" :type="row.kind === 'upload' ? 'success' : 'warning'">
            {{ row.kind === 'upload' ? t('assets.kindUpload') : t('assets.kindUrl') }}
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
      <el-table-column :label="t('assets.colFormat')" width="120" resizable>
        <template #default="{ row }">
          {{ row.kind === 'url' ? '—' : row.mime }}
        </template>
      </el-table-column>
      <el-table-column :label="t('assets.colSize')" width="96" align="right" resizable>
        <template #default="{ row }">
          {{ row.kind === 'url' ? '—' : formatBytes(row.size_bytes) }}
        </template>
      </el-table-column>
      <el-table-column :label="t('assets.colDimensions')" width="80" align="right" resizable>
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
      <el-table-column :label="t('assets.colRefs')" width="68" align="right" resizable>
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
      <!-- 操作列：编辑（改名 + 改网址）/ 展示档位滑块 / 删除。
           宽度沿革 200 → 148（2026-10-10 删档位列）→ 136（2026-10-29 图标化）。
           仍受 `canEdit` 管，且**只有**它受管：「资源 ID」列刻意留在 gate 外
           （只读用户也要能在响应模板里引用资源）。
           「改展示」从两个互斥按钮换成 el-switch（2026-10-09）：两个按钮读起来
           是**否定式**表述（「改为下载」得在脑子里取反才知道当前是预览），
           滑块把当前档位直接画出来。 -->
      <!-- 「交付方式」独立一列（2026-10-29，用户：「下载开关和编辑按钮换个
           位置，或单独一列」）。选后者，理由：
           ① 滑块是**行级属性**（这条资源怎么交付），编辑/删除是**动作**，
              性质不同，挤在同一格里只是历史遗留（2026-10-09 从两个互斥按钮
              换成滑块时顺手留在了操作列）；
           ② 三控件 108px 挤在 136px 格里，图标只有 30px 见方，滑块紧贴
              编辑/删除，误点风险高；
           ③ 只读用户此前**看不到**这一档（整格被 canEdit 挡住只显示「只读」），
              但「这条资源是怎么交付的」是他本来就该读到的信息。拆出来后滑块
              对只读可见、置灰不可动（:disabled），比整格消失更准确。
           列宽 84 = 滑块 40 + .cell 24 + 余量 20。 -->
      <el-table-column :label="t('assets.colDelivery')" width="84" align="center" resizable>
        <template #default="{ row }">
          <!-- 资源库这一级是**默认值来源**，模板级可以覆盖它，所以这里没有
               「继承」这一态 —— 两态滑块就是完整的取值域。 -->
          <el-tooltip
            :content="t('assets.deliveryTip', { current: row.delivery === 'inline' ? t('assets.deliveryPreview') : t('assets.deliveryDownload') })"
            placement="top"
          >
            <el-switch
              :model-value="row.delivery"
              active-value="inline"
              inactive-value="attachment"
              :disabled="!canEdit"
              @change="onDeliveryChange(row, $event as Delivery)"
            />
          </el-tooltip>
        </template>
      </el-table-column>

      <!-- 操作列：图标按钮（2026-10-29 与其余四页统一，规格见 theme.css
           的 .mp-ops/.mp-op）。滑块搬走后这里只剩编辑/删除两枚，
           列宽 136 → 96（2×30 + gap 4 + .cell 24 = 88，留 8 余量）。 -->
      <el-table-column :label="t('common.actions')" width="96" align="center" resizable>
        <template #default="{ row }">
          <div v-if="canEdit" class="mp-ops">
            <el-tooltip :content="t('assets.editAsset')" placement="top">
              <button type="button" class="mp-op" :aria-label="t('assets.editAsset')" @click="openEdit(row)">
                <el-icon :size="18"><Edit /></el-icon>
              </button>
            </el-tooltip>
            <el-tooltip :content="t('assets.deleteAsset')" placement="top">
              <button type="button" class="mp-op is-danger" :aria-label="t('assets.deleteAsset')" @click="onDelete(row)">
                <el-icon :size="18"><Delete /></el-icon>
              </button>
            </el-tooltip>
          </div>
          <span v-else class="al-empty">{{ t('assets.readonly') }}</span>
        </template>
      </el-table-column>
    </el-table>
    </div>

    <!-- 分页走全局 .mp-pager；「共 N 条」已移到列表操作栏，故 layout 不带 total -->
    <div class="mp-sec mp-pager">
      <el-pagination
        layout="prev, pager, next, sizes"
        :total="total"
        :page-size="pageSize"
        :page-sizes="[20, 50, 100, 200]"
        :current-page="page"
        @current-change="reload"
        @size-change="onSizeChange"
      />
    </div>
  </div>

  <!-- ⚠️ 弹窗放在 .mp-page **外面**：.mp-page 有 overflow:hidden（圆角裁切用），
       弹窗留在里面会被它裁掉一角。 -->
  <!--
      编辑弹窗（2026-10-09，原先只有「重命名」一个 prompt）：

      为什么不是 prompt：URL 型资源的地址此前**根本改不了** —— 填错了只能删掉重建，
      而删掉会连引用串一起没掉，所有引用它的模板都得改。prompt 也只有一个输入框，
      塞不下第二个字段，且没有位置放引用警告。
    -->
    <!-- 已选资源：与调用日志页同一处置（可核对、可单条移除）。
         ⚠️ 放在 .mp-page **外面**：.mp-page 有 overflow:hidden，留在里面会被裁。 -->
    <el-dialog v-model="selectedVisible" :title="t('assets.selectedTitle')" width="920px">
      <el-table :data="selectedRows" :empty-text="t('assets.emptySelected')" max-height="360">
        <el-table-column type="index" label="#" width="72" />
        <el-table-column prop="name" :label="t('common.field.name')" min-width="160" show-overflow-tooltip />
        <!-- ⚠️ 资源 ID / 类型两列必须与主表**同一套渲染**：主表用 AssetRefCell
             渲染成 `asset:14`（可点复制），类型用 el-tag 上色。早前这里写的是
             裸 `prop="id"`（显示 14）和纯文字标签，用户截图对比出不一致。
             弹窗里少一层 tag 颜色还能忍，但 ID 的表示法必须一致 —— 同一个东西
             在同一个页面两种写法会让人以为是两个字段。 -->
        <el-table-column :label="t('assets.idPlaceholder')" width="136">
          <template #default="{ row }"><AssetRefCell :id="row.id" /></template>
        </el-table-column>
        <el-table-column :label="t('assets.colKind')" width="110">
          <template #default="{ row }">
            <el-tag :type="row.kind === 'url' ? 'warning' : 'success'" size="small" effect="light">
              {{ kindLabel(row.kind) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="updated_at" :label="t('assets.colUpdated')" width="170">
          <template #default="{ row }">
            <span v-if="row.updated_at" :title="utcTitle(row.updated_at)">{{ formatTime(row.updated_at) }}</span>
            <span v-else>—</span>
          </template>
        </el-table-column>
        <el-table-column :label="t('common.actions')" width="80" align="right">
          <template #default="{ row }">
            <el-button link type="danger" size="small" @click="unselectAsset(row.id)">{{ t('common.action.remove') }}</el-button>
          </template>
        </el-table-column>
      </el-table>
      <template #footer>
        <el-button @click="clearSelection">{{ t('logs.clear') }}</el-button>
        <el-button type="primary" @click="selectedVisible = false">{{ t('common.action.close') }}</el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="editDialog"
      :title="t('assets.editTitle')"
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
        :title="t('assets.refWarn', { n: editRow?.ref_count })"
      />
      <el-form ref="editFormRef" :model="editForm" :rules="editRules" label-width="64px" size="small">
        <el-form-item :label="t('assets.fieldName')" prop="name">
          <el-input v-model="editForm.name" :placeholder="t('assets.nameRulePlaceholder')" maxlength="100" />
        </el-form-item>
        <el-form-item v-if="editRow?.kind === 'url'" :label="t('assets.fieldUrl')" prop="url">
          <el-input v-model="editForm.url" placeholder="https://example.com/a.png" maxlength="2048" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button size="small" @click="editDialog = false">{{ t('common.action.cancel') }}</el-button>
        <el-button size="small" type="primary" :loading="editSaving" @click="onSaveEdit">{{ t('common.action.save') }}</el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="urlDialog"
      :title="t('assets.addUrl')"
      width="520px"
      :close-on-click-modal="false"
      @closed="resetUrlForm"
    >
      <el-form ref="urlFormRef" :model="urlForm" :rules="urlRules" label-width="64px" size="small">
        <el-form-item :label="t('assets.fieldName')" prop="name">
          <el-input v-model="urlForm.name" :placeholder="t('assets.nameRulePlaceholder')" maxlength="100" />
        </el-form-item>
        <el-form-item :label="t('assets.fieldUrl')" prop="url">
          <el-input v-model="urlForm.url" placeholder="https://example.com/a.png" maxlength="2048" />
        </el-form-item>
      </el-form>
      <el-alert
        type="info"
        :closable="false"
        show-icon
        :title="t('assets.urlWarnTitle')"
        :description="t('assets.urlWarnDesc')"
      />
      <template #footer>
        <el-button size="small" @click="urlDialog = false">{{ t('common.action.cancel') }}</el-button>
        <el-button size="small" type="primary" :loading="urlSaving" @click="onCreateUrl">{{ t('common.action.create') }}</el-button>
      </template>
    </el-dialog>
</template>

<script setup lang="ts">
// 同 ProjectVarsView：声明只为吃掉 WorkbenchView 经 router-view 透传的 @api-basic-saved，
// 避免 fragment 根节点下的 extraneous non-emits listener 告警。本页不会 emit 该事件。
defineEmits<{ (e: 'api-basic-saved'): void }>()
import { computed, inject, onBeforeUnmount, onMounted, ref, useTemplateRef, watch, type Ref } from 'vue'
import { useScrollHint } from '@/composables/useScrollHint'
import { useTableColumnResize } from '@/utils/useContainerNarrow'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import {
  ArrowDown,
  Close,
  Delete,
  Document,
  Edit,
  InfoFilled,
  Link,
  Plus,
  RefreshLeft,
  Search,
  Upload,
} from '@element-plus/icons-vue'
import {
  MAX_PAGE,
  PAGE_SIZE,
  batchDeleteAssets,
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
import { formatTime, utcTitle } from '@/utils/datetime'
import { makeRowIndex } from '@/utils/rowIndex'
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

const { t } = useI18n()
const route = useRoute()

/** 类型筛选项的文案：值（'' / upload / url）是后端契约，文案走目录键 */
function kindLabel(kind: string): string {
  const opt = ASSET_KIND_OPTIONS.find((o) => o.value === kind)
  return opt ? t(opt.labelKey) : kind
}

/** 项目 id 挂在父路由上；切项目时同一组件会复用，所以要跟着 route 走 */
const projectId = computed(() => Number(route.params.id) || 0)

/** 写权限沿用工作台注入：viewer 与公开访客只读；后端写接口另有 403 兜底 */
const canEdit = inject<Ref<boolean>>('canEditProject', ref(true))

const rows = ref<Asset[]>([])
/* 窄屏下工具条横向溢出时，useScrollHint 会加 .mp-bar--scrollable，
   theme.css 用 mask 做右端渐隐。不加这个，按钮能滚但用户不知道要滚。 */
const barRef = ref<HTMLElement | null>(null)
const syncBarHint = useScrollHint(barRef)
/** `.mp-page` 卡片自身的 ref —— 容器宽度变化的观察目标（见 useContainerNarrow.ts） */
const pageRef = ref<HTMLElement>()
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
const usedBytes = ref(0)
const quotaBytes = ref(0)
const loading = ref(false)
const page = ref(1)
/** 每页条数。默认仍是 PAGE_SIZE(20)，但用户可切档（2026-10-10 五页页脚统一）。
 *  ⚠️ 此前这里**刻意不给切档**，理由是「资源库一页 20 条够看」；后端也一直没开放
 *  page_size（前端 assets.ts 的注释写「固定 20 条/页」）。这次前后端一起补：
 *  后端 list_assets 加 page_size(ge=1, le=200)，前端 listAssets 透传。 */
const pageSize = ref(PAGE_SIZE)
/** 行号跨页连续：(page-1)*pageSize + 页内下标 + 1。见 utils/rowIndex.ts */
const rowIndex = makeRowIndex(
  () => page.value,
  () => pageSize.value,
)
const keyword = ref('')

/** 切每页条数：必须回第 1 页。停在原页码会「跳页」—— 原来在第 5 页、每页
 *  从 20 变 200 后总页数可能只剩 1 页，用户看到的是莫名其妙的一页数据。 */
function onSizeChange(size: number) {
  pageSize.value = size
  void reload(1)
}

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
/**
 * 「新增」下拉的命令分发：upload 打开文件选择框，url 打开外链弹窗。
 *
 * ⚠️ 上传走**原生隐藏 file input** 的 click()，不用 el-upload 的 submit()：
 *    混合按钮（el-dropdown + el-button）的点击被 dropdown 接管，el-upload 的
 *    触发区套不上去；而它「命令式 submit()」那条路也走不通 —— EP 2.14.2 的
 *    submit() 只重传内部列表里 status === 'ready' 的文件（use-handlers.mjs:87），
 *    而 before-upload 返回 false 会把文件踢出列表（upload-content…mjs:63），
 *    所以 submit() 是空操作（2026-10-11 回归：点「上传文件」没反应）。
 *    原生 input 没有这层内部状态机，脚本 click() 直接开文件框。
 */
async function onAddCommand(command: 'upload' | 'url') {
  if (command === 'url') {
    openUrlDialog()
    return
  }
  fileInput.value?.click()
}

function onResetFilters() {
  keyword.value = ''
  kindFilter.value = ''
  assetIdRaw.value = ''
  idError.value = ''
  assetIdFilter.value = null
  void reload(1)
}

const quotaText = computed(
  () => t('assets.quotaText', { used: formatBytes(usedBytes.value), quota: formatBytes(quotaBytes.value) }),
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
  // 读响应式的 thumbs（syncThumbsFromCache 从 cache 同步出来专供渲染），**不直接读
  // 非响应式的 cache** —— 否则 loadThumb 完成后只更新 thumbs.value，而 thumbOf 没依赖
  // 它，Vue 不重渲染，缩略图 src 停在 ''，要等翻页/刷新才显示（本地上传预览第一次
  // 不展示的根因）。已缓存的资源因 reload 时 cache 已有值、重渲染即读到，故翻页回看正常。
  return thumbs.value[row.id] ?? ''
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
  const size = pageSize.value
  const query = {
    keyword: keyword.value,
    kind: assetKindParam(kindFilter.value),
    assetId: assetIdFilter.value,
  }
  try {
    let { data } = await listAssets(projectId.value, { page: target, pageSize: size, ...query })
    // 删掉本页最后一条后回退一页重取，别把用户晾在空白页上。
    // 只回退一级：列表在重取期间不会变得更空，一级足够，且不给请求放大留口子。
    if (data.items.length === 0 && target > 1) {
      target -= 1
      ;({ data } = await listAssets(projectId.value, { page: target, pageSize: size, ...query }))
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

/**
 * 选完文件后入队，**一次一个**地传。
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
 *
 * ⚠️ `input.value = ''` 不可省：不清空的话，同一个文件第二次再选不会触发
 *    change（浏览器认为「值没变」），用户会遇到「选了没反应」。
 */
function onFilesPicked(e: Event) {
  const input = e.target as HTMLInputElement
  // 先取数组再清空：FileList 是实况视图，input.value = '' 会把它清掉
  const picked = Array.from(input.files ?? [])
  input.value = ''
  if (!picked.length) return
  picked.forEach((f) => queue.push(f))
  void drainQueue()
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
          reason: errorTextOf(e, t('assets.uploadFailed'), detailToUserText),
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
const nameMsg = () => t('assets.nameRuleMsg')
/**
 * 网址：http/https 开头 + 不含空白。
 * ⚠️ **i flag 不可省**：后端 `_URL_RE` 带 `re.IGNORECASE`，
 * `HTTPS://x.com` 后端收，这里漏了 i 就会假拒用户一个后端认可的地址。
 */
const URL_PATTERN = /^https?:\/\/\S+$/i
const URL_MSG = () => t('assets.urlSchemeError')

/* ---------- 外部链接 ---------- */
const urlDialog = ref(false)
const urlSaving = ref(false)
const urlFormRef = ref<FormInstance>()
const urlForm = ref({ name: '', url: '' })
const urlRules: FormRules = {
  name: [
    { required: true, message: t('assets.nameRequired'), trigger: 'blur' },
    { pattern: NAME_PATTERN, message: nameMsg(), trigger: 'blur' },
  ],
  url: [
    { required: true, message: t('assets.urlRequired'), trigger: 'blur' },
    { pattern: URL_PATTERN, message: URL_MSG(), trigger: 'blur' },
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
    ElMessage.success(t('assets.created'))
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
      { required: true, message: t('assets.nameRequired'), trigger: 'blur' },
      { pattern: NAME_PATTERN, message: nameMsg(), trigger: 'blur' },
    ],
  }
  if (editRow.value?.kind === 'url') {
    rules.url = [
      { required: true, message: t('assets.urlRequired'), trigger: 'blur' },
      { pattern: URL_PATTERN, message: URL_MSG(), trigger: 'blur' },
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
    ElMessage.success(body.url === undefined ? t('assets.renamed') : t('assets.updated'))
    editDialog.value = false
    await reload(page.value)
  } catch {
    // 拦截器已提示后端文案（含「资源名已存在，请换一个名字」等）。
    // 这里只补一句兜底：否则在「拦截器恰好没提示」的路径下用户点了没反应，
    // 会以为已经改成功了（页面上的名字却没动）。
    ElMessage.error(t('assets.saveFailedManual'))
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

// ---- 批量删除（2026-10-10 新增，与调用日志/全局变量同一套交互）----
/** 隐藏的文件选择器（见 onAddCommand）：原生 input，display:none 也能被脚本 click() */
const fileInput = useTemplateRef<HTMLInputElement>('fileInput')
/** 当前勾选的资源 id */
const selectedIds = ref<number[]>([])
/** 批量删除进行中（与 uploading 分开，那是上传的 loading） */
const batchDeleting = ref(false)

/** 已选弹窗显隐 */
const selectedVisible = ref(false)
/** 已选行快照。必须另存：翻页后上一页的选中不在 rows 里，只存 id 取不到行数据。 */
const selectedRows = ref<Asset[]>([])

function onSelectionChange(sel: Asset[]) {
  selectedRows.value = sel
  selectedIds.value = sel.map((r) => r.id)
}

/** 单条移除。⚠️ 必须调 toggleRowSelection：el-table 的 reserve-selection 靠
    row-key 跨页保留，只改我们自己的状态的话，翻页回来那行又变成选中态。 */
function unselectAsset(id: number) {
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
 * ⚠️ **不假设整批成功，且失败原因比全局变量页重要得多**：资源有引用判定，
 *    被响应模板引用的那几条删不掉，后端会在 `failed` 里点名「正被哪些响应
 *    引用」。所以三种情况必须分开提示（全成 / 部分成并点名 / 全败）——
 *    只显示「已删除 N 条」的话，用户会以为自己选中的都删了，回头发现被引用的
 *    还在，而那条引用点名才是他要的信息。
 * ⚠️ 删成功的那几条要顺手回收缩略图 objectURL，否则浏览器里那个 blob  URL
 *    一直不释放（onDelete 单条删除时也是这么做的）。
 */
async function onBatchDelete() {
  if (selectedIds.value.length === 0) return
  const n = selectedIds.value.length
  if (!(await confirmAction(t('assets.batchDeleteConfirm', { n }), t('assets.batchDeleteTitle')))) return
  batchDeleting.value = true
  try {
    // ⚠️ api.post 返回的是 AxiosResponse，正文在 .data（本仓的信封约定，
    //   见 scripts/project-vars.test.mts 里「读 .data.items 而不是整个 .data」那条）
    const res = (await batchDeleteAssets(projectId.value, selectedIds.value)).data
    for (const id of res.deleted) {
      const url = thumbUrlFor(cache, id)
      if (url !== undefined) releaseThumbUrl(url)
      if (thumbBroken.value[id] !== undefined) {
        const nextBroken = { ...thumbBroken.value }
        delete nextBroken[id]
        thumbBroken.value = nextBroken
      }
    }
    if (res.failed.length === 0) {
      ElMessage.success(t('assets.deletedCount', { n: res.deleted.length }))
    } else if (res.deleted.length === 0) {
      ElMessage.error(t('assets.allFailed', { reasons: res.failed.map((f) => `#${f.id} ${f.reason}`).join(t('common.sep.semicolon')) }))
    } else {
      ElMessage.warning(
        t('assets.partialFailed', {
          deleted: res.deleted.length,
          failed: res.failed.length,
          reasons: res.failed.map((f) => `#${f.id} ${f.reason}`).join(t('common.sep.semicolon')),
        }),
      )
    }
    clearSelection()
    await reload(page.value)
  } finally {
    batchDeleting.value = false
  }
}

async function onDelete(row: Asset) {
  if (!(await confirmAction(t('assets.deleteConfirm', { name: row.name }), t('assets.deleteTitle')))) return
  try {
    await deleteAsset(projectId.value, row.id)
    ElMessage.success(t('assets.deleted'))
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
/* 「新增」混合按钮里下拉箭头与文字的间距（与调用日志的「清理」「导出」一致） */
.mp-act-arrow {
  margin-left: 2px;
  width: 11px;
  height: 11px;
}

/*
  页头的三段标题类已抽到 `styles/theme.css`（2026-10-10）—— 本文件原先那份
  `.al-head` / `.al-title-row` / `.al-title` / `.al-hint` 副本**已删**，别再写
  回来：那正是「全项目三套标题规格并存」的成因。
  2026-10-10 三轮：`.al-actions` 也随之删除 —— 上传 / 添加外部链接两个按钮
  已搬进查询栏右侧的 `.mp-acts`（图 3 决定：查询、重置、新增都在查询栏），
  页头右侧现在只剩配额计量条。
  2026-10-29 四轮（用户要求「查询栏只留查询/重置」）：新增（上传/外部链接）
  从查询栏移到**列表操作栏左侧** `.mp-bar-l` —— 用户随后明确「新增功能应该
  放在左侧，和批量重置等功能一样放在同一个背景里」（放右侧 `.mp-bar-r` 时，
  窄屏会压到批量按钮上）。查询栏只留 2 个按钮，故去掉 `mp-acts--wide`
  （span2）；栅格此时统一为 `mp-grid--4`，3 项 + span1 = 4 格满行。

  ⚠️ 这里原本写的是 HTML 注释 `<!-- … -->`，而它**在 `<style>` 段里**：
  Vue 的 SFC 编译器把 style 段交给 postcss，postcss 认 HTML 注释但认不完整，
  `npm run build` 直接挂在 `Unexpected '!'`（`npm test` / `vue-tsc` 都不碰 CSS，
  所以那两道闸门全绿，只有打包才炸）。CSS 段里一律写 C 风格块注释。
*/

/* 配额：常态一行**次级**小字，超限换成 el-alert（那是真要人处理的事，别降级） */
.al-quota-sec .al-quota {
  margin: 0;
}
/* 页头右侧的配额小号计量条（2026-10-10 三轮）：原来是一整条 el-alert / <p>，
   常驻占一行宽度、还和标题抢视觉权重；现在收进 .mp-head-r，只有超限时才在
   查询栏下方另出一条 error alert。 */
.al-quota-inline {
  display: inline-flex;
  align-items: center;
  margin-left: auto;
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  white-space: nowrap;
}
/* ×1.33 的口径说明（2026-10-10）：从常驻正文搬进 tooltip 的 info 图标。
   信息一点没少（正文 → 悬浮），但不再常驻占一行宽度、也不再抢注意力。 */
.al-quota-note {
  margin-left: 2px;
  cursor: help;
  color: var(--mp-color-text-secondary);
  vertical-align: -1px;
}

/* 查询栏的栅格与控件几何（.mp-grid / .mp-query / .page-filter-input）在全局
   theme.css —— 五页同源，各页不再各抄一份。
   2026-10-10 三轮：本页私有的 .al-filters（抬轨宽到 272 给 72px label 让位）
   与 .filter-actions（补 72px 空标签位）**整套删除** —— 新骨架里 label 由
   .mp-fld 自带的 <span class="mp-fld-l"> 承担，不再借 el-form-item 的 label
   位，所以「给 label 让位」这件事不复存在，两页的 272px 覆盖也不需要了。 */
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
  color: var(--mp-color-text-secondary);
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

/* 2026-10-29：.al-ops 已删 —— 操作列改用全局 .mp-ops/.mp-op
   （theme.css），间距 10px 随之变成统一的 4px（图标按钮比文字按钮窄，
   10px 在 30×30 的小方块之间会显得散）。 */
.al-empty {
  font-size: 12px;
  color: var(--mp-color-text-secondary);
}

</style>
