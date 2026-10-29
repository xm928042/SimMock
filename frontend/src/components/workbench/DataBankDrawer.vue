<!--
  数据银行抽屉：操作资产 / 变量 两位一体管理（数据源与 AI 配置已平移到项目设置）。

  数据银行 = Postman 变量管理器的增强版（2026-08-29 产品裁决 B12）：
  - 操作：db_query（只读 SELECT）/ http_request，配置 JSONPath 捕获规则，
    试运行可直接调试并预览捕获出的银行变量
  - 变量：两个子面板 —— 「全局变量」是项目级（`${vars.global.变量名}`）、
    「接口变量」是按接口查的接口级（`${vars.interface.变量名}`）。
    （2026-10-14 订正：原写「接口变量子面板本期为骨架占位，底层由另一个 agent 落地」——
      二期 Task 8 已落地，不再是占位。）
  - 「编辑操作」弹窗是独立组件 BankOpDialog（前后置步骤行的 ✏️ 复用同一份
    表单，且不要连带开抽屉，见该组件头注）
-->
<template>
  <el-drawer
    class="db-drawer"
    :model-value="visible"
    :title="t('dataBank.title')"
    :size="drawerSize"
    :destroy-on-close="false"
    @update:model-value="$emit('update:visible', $event)"
    @open="onOpen"
  >
    <el-tabs ref="tabsRef" v-model="activeTab">
      
      <!-- ============ 操作 ============ -->
      <el-tab-pane :label="t('dataBank.tabOps', { n: opTotal })" name="operations">
        <!-- 2026-10-14 订正：原只写 ${vars.global.变量名}，而**不勾「全局」是多数**
             ——照原话写会拿到 undefined。
             ⚠️ 这种 changelog 括注**只能待在注释里**：写进 `<span>` 就是用户可见的，
             而且 SFC 的 `<span>` 不渲染 markdown，`**` 会原样显示成字面星号。 -->
        <div class="db-toolbar">
          <span class="db-hint">{{ t('dataBank.opsHint') }}</span>
        </div>
        <!-- 操作查询栏（2026-10-12 二轮）：list_operations 改成**服务端分页 + 服务端
             筛选**后，查询变成显式动作 —— 改输入框不发请求，点「查询」才发并回第 1 页。
             两条理由：① 与五页 .mp-query 口径一致（ProjectVarsView 的注释逐条写了
             「改字不查」：自动查会让用户搞不清当前列表对应哪组条件）；② 服务端分页下
             每敲一个字母打一次接口，而 total 还是上一轮的。
             「新建操作」从上方 toolbar 挪到此处：它与查询同属**列表数据**的动作
             （照 ProjectVarsView「新建变量放查询栏右侧」的同一条裁决），plain 与
             primary 的「查询」区分开。readonly 门禁照旧（不渲染，不是禁用）。 -->
        <div class="db-filter db-filter-ops">
          <el-input
            v-model="opKeyword"
            :placeholder="t('dataBank.opSearchPH')"
            clearable
            size="small"
            class="db-filter-kw"
            @keyup.enter="onQueryOps"
          />
          <el-select v-model="opTypeFilter" :placeholder="t('dataBank.typeAll')" clearable size="small" class="db-filter-type">
            <el-option :label="t('dataBank.typeDbQuery')" value="db_query" />
            <el-option :label="t('dataBank.typeHttp')" value="http_request" />
          </el-select>
          <div class="db-filter-acts">
            <el-button size="small" type="primary" :icon="Search" @click="onQueryOps">{{ t('dataBank.query') }}</el-button>
            <el-button v-if="!readonly" size="small" type="primary" plain :icon="Plus" @click="openOpDialog()">
              {{ t('dataBank.newOp') }}
            </el-button>
          </div>
        </div>
        <div class="db-table-scroll db-scroll-ops">
          <el-table ref="tableRef" class="db-ops-table" :data="operations" size="small" border>
          <el-table-column prop="name" :label="t('dataBank.colName')" min-width="120" resizable />
          <el-table-column :label="t('dataBank.colType')" width="110" resizable>
            <template #default="{ row }">
              <el-tag size="small" :type="row.op_type === 'db_query' ? 'success' : 'warning'">
                {{ row.op_type === 'db_query' ? t('dataBank.typeDbQuery') : t('dataBank.typeHttp') }}
              </el-tag>
              <el-tag v-if="row.is_write" size="small" type="danger">{{ t('dataBank.writeTag') }}</el-tag>
            </template>
          </el-table-column>
          <!-- 目标（2026-10-12 二轮）：与变量表的「值」列同一条理由弃用 show-overflow-tooltip
               （EP 默认浮层把换行压成空格、长 SQL 被裁）。这里额外给一枚「放大查看」——
               一条 SQL/URL 可能几百字符，单元格与浮层都看不全，而操作表原来**只有**
               备注列有 tooltip、目标列连放大都没有，用户要看全一条 SQL 只能去编辑弹窗。 -->
          <el-table-column :label="t('dataBank.colTarget')" min-width="200" resizable>
            <template #default="{ row }">
              <span v-if="row.op_type === 'db_query' ? row.sql_text : row.http_url"
                class="db-cell-link" @click="openExpandCell(row, 'target', row.op_type === 'db_query' ? row.sql_text : row.http_url)">
                {{ row.op_type === 'db_query' ? row.sql_text : row.http_url }}
              </span>
              <span v-else class="db-empty">—</span>
            </template>
          </el-table-column>
          <el-table-column :label="t('dataBank.colCapture')" width="70" resizable>
            <template #default="{ row }">{{ t('dataBank.captureItems', { n: (row.capture_rules || []).length }) }}</template>
          </el-table-column>
          <!-- 备注（2026-10-10 用户要求补列）：编辑弹窗里一直有这一栏，列表上看不到
               ＝「写了备注却以为没存」。列位与变量表一致（倒数第二列、操作列之前），
               两张表同一个位置放同一语义，扫读时不用重新找。show-overflow-tooltip：
               备注最长 500 字，截断但悬浮能看全，不把表撑宽。 -->
          <!-- 备注（2026-10-12 二轮）：同一条理由，且备注最长 500 字 —— 截断后想看全
               只能去编辑弹窗，而它本来就是只读信息，不该为"看一眼"开一个编辑表单。 -->
          <el-table-column prop="description" :label="t('dataBank.colNotes')" min-width="160" resizable>
            <template #default="{ row }">
              <span v-if="row.description" class="db-cell-link"
                @click="openExpandCell(row, 'description', row.description)">{{ row.description }}</span>
              <span v-else class="db-empty">—</span>
            </template>
          </el-table-column>
          <!-- 操作列（2026-10-12 二轮）：加一枚「放大查看」—— 放最前，与变量表操作列
               的按钮次序一致（放大在最左）。放大的是**目标**（SQL/URL）：它是这条操作
               最长最需要看全的字段，而备注仍可点单元格放大（见备注列）。
               ⚠️ 宽度 150 → 190：四枚 30px 按钮 + 三处 6px 间距 = 138，加单元格左右
                  padding 后 150 会把第四枚挤成两行（实测），190 才放得下一行。 -->
          <el-table-column :label="t('dataBank.colActions')" width="190" fixed="right" align="center" resizable>
            <template #default="{ row }">
              <div class="ai-ops">
                <el-tooltip :content="t('dataBank.expand')" placement="top">
                  <button type="button" class="ai-op"
                    @click="openExpandCell(row, 'target', row.op_type === 'db_query' ? row.sql_text : row.http_url)">
                    <el-icon :size="18"><full-screen /></el-icon>
                  </button>
                </el-tooltip>
                <el-tooltip :content="t('dataBank.run')" placement="top">
                  <button type="button" class="ai-op" :class="{ loading: runningId === row.id }"
                    :disabled="runningId === row.id" @click="onRunOp(row)">
                    <el-icon v-if="runningId !== row.id" :size="18"><video-play /></el-icon>
                  </button>
                </el-tooltip>
                <el-tooltip v-if="!readonly" :content="t('dataBank.edit')" placement="top">
                  <button type="button" class="ai-op" @click="openOpDialog(row)">
                    <el-icon :size="18"><edit /></el-icon>
                  </button>
                </el-tooltip>
                <el-tooltip v-if="!readonly" :content="t('dataBank.del')" placement="top">
                  <button type="button" class="ai-op is-danger" @click="onDeleteOp(row)">
                    <el-icon :size="18"><delete /></el-icon>
                  </button>
                </el-tooltip>
              </div>
            </template>
          </el-table-column>
          </el-table>
        </div>

        <!-- 操作分页器：total 是**筛选后**的总数（服务端 count），故直接驱动分页器；
             别用 items.length —— 那是当页条数，翻页时会自己变小。 -->
        <div class="db-pager">
          <el-pagination
            layout="prev, pager, next, sizes"
            :total="opTotal"
            :page-size="opPageSize"
            :page-sizes="[20, 50, 100, 200]"
            :current-page="opPage"
            @current-change="onOpPageChange"
            @size-change="onOpSizeChange"
          />
        </div>

        <!-- 试运行结果 -->
        <el-dialog v-model="runResultVisible" :title="t('dataBank.runResultTitle')" width="640px" append-to-body :close-on-click-modal="false">
          <template v-if="runResult && runResultView">
            <div class="db-run-capture">
              <strong>{{ t('dataBank.capturedVars') }}</strong>
              <el-tag v-for="(v, k) in runResult.capture" :key="k" size="small" class="db-cap-tag">
                {{ k }} = {{ JSON.stringify(v) }}
              </el-tag>
              <span v-if="!Object.keys(runResult.capture || {}).length" class="db-hint">{{ t('dataBank.noCaptured') }}</span>
              <!-- 第 53 轮：区分"真的没捕获到"与"预算耗尽、根本没跑" -->
              <span v-if="(runResult.capture_skipped || 0) > 0" class="db-hint">
                {{ t('dataBank.captureSkipped', { n: runResult.capture_skipped }) }}
              </span>
            </div>
            <!-- 状态摘要：措辞与前后置步骤的步骤预览头一致（成功 + 状态 + 耗时） -->
            <div class="db-run-head">
              <span class="db-run-op">{{ runResultView.opName }}</span>
              <span class="db-run-status is-ok">{{ t('dataBank.runOk') }}</span>
              <span class="db-run-detail">{{ runResultView.status }}</span>
              <span class="db-run-ms">{{ runResultView.ms }}ms</span>
            </div>
            <body-preview-box :text="runResultView.body" :format="runResultView.kind" />
            <p v-if="runResultView.truncated" class="db-run-truncated">{{ t('dataBank.runTruncated') }}</p>
            <!-- 静默落库的反馈（2026-10-14 二期 Task 10 并入项，Task 9 复审 Important）：
                 本抽屉的 ▶「运行」在接口页打开时会把接口级变量**立即写库**，而按钮
                 tooltip 只写「试运行」、上面的「捕获的银行变量」也不区分是否落库 ——
                 与操作编辑弹窗那句「只在本弹窗内预览，不写全局变量」语义相反。
                 用**结果面的一行**而不是 ElMessage：这个结果是常驻弹窗，toast 会
                 先消失、用户回头再看这块就又没有线索了。 -->
            <p v-if="runResultView.writeNote" class="db-run-write">{{ runResultView.writeNote }}</p>
          </template>
        </el-dialog>
      </el-tab-pane>

      <!-- ============ 变量 ============ -->
      <el-tab-pane :label="t('dataBank.tabVars')" name="variables">
        <div class="db-toolbar">
          <span class="db-hint">{{ t('dataBank.varsHint') }}</span>
        </div>
        <!-- 变量按作用域分两级（2026-10-12）：全局（项目内，scope=global）/
             接口（绑定具体接口，scope=interface）。各自带查询栏。 -->
        <el-tabs v-model="varSubTab" class="db-subtabs">
          <!-- 全局变量：现有 bank_variables。筛选走**服务端**（keyword/source 进 where，
               防 >200 条时前端筛漏），见 script 的 loadVariables；**不是**前端筛。 -->
          <el-tab-pane :label="t('dataBank.tabGlobal')" name="global">
            <!-- 全局变量：服务端分页 + 显式查询（与操作列表同口径，见那边的注释）。
                 ⚠️ 筛选仍在服务端：keyword/source 进 where。不能前端筛 —— 服务端分页
                 后前端只拿到当前这一页，筛它等于「只在第 1 页里搜」，用户搜一个确实
                 存在却排在第 20 条之后的变量会看到空列表（后端 docstring 明文禁止）。 -->
            <div class="db-filter db-filter-vars">
              <el-input v-model="varKeyword" :placeholder="t('dataBank.varSearchPH')" clearable size="small" class="db-filter-kw"
                @keyup.enter="onQueryVars" />
              <el-select v-model="varSourceFilter" :placeholder="t('dataBank.sourceAll')" clearable size="small" class="db-filter-type">
                <el-option v-for="o in varSourceOptions" :key="o" :label="o" :value="o" />
              </el-select>
              <div class="db-filter-acts">
                <el-button size="small" type="primary" :icon="Search" @click="onQueryVars">{{ t('dataBank.query') }}</el-button>
                <!-- 「新建变量」从外层 toolbar 挪到此处：与查询同属列表数据的动作。 -->
                <el-button v-if="!readonly" size="small" type="primary" plain :icon="Plus" @click="openVarDialog()">
                  {{ t('dataBank.newVar') }}
                </el-button>
              </div>
            </div>
            <!-- 有分页器之后不再需要「显示前 N 条」截断提示：翻页就能看到剩下的。 -->
            <div class="db-hint db-var-count">
              {{ (varKeyword || varSourceFilter) ? t('dataBank.countMatch', { n: varTotal }) : t('dataBank.countTotal', { n: varTotal }) }}
            </div>
            <div class="db-table-scroll db-scroll-vars">
              <el-table class="db-vars-table" :data="variables" size="small" border>
              <el-table-column prop="name" :label="t('dataBank.colVarName')" min-width="140" />
              <el-table-column :label="t('dataBank.colSource')" width="90">
                <template #default="{ row }">{{ row.source || t('dataBank.manualSource') }}</template>
              </el-table-column>
              <!-- 值列（2026-10-13 三轮）：**点击值本身**打开放大窗口，弃用悬浮层。
                   悬浮层（el-tooltip）的三个问题：多行值与 850 字符长值仍要靠着
                   窗口边缘才看得全、被 popper 的 max-width 截断、以及"看一眼而已"
                   也要等 150ms。放大窗口本来就有（openExpandValue + CodeExpandDialog，
                   与操作表的「目标」列同一个弹窗），只是值列一直挂在 tooltip 上没接入口。
                   ⚠️ 空值不挂点击：弹个空框是噪音。 -->
              <el-table-column prop="value" :label="t('dataBank.colValue')" min-width="200">
                <template #default="{ row }">
                  <span v-if="row.value" class="db-cell-text db-cell-clickable"
                    :title="t('dataBank.cellClickExpand')" @click="openExpandValue(row)">{{ row.value }}</span>
                  <span v-else class="db-empty">—</span>
                </template>
              </el-table-column>
              <el-table-column :label="t('dataBank.colRefs')" width="90">
                <template #default="{ row }">
                  <span v-if="varUseCount(row.name)">{{ t('dataBank.refCount', { n: varUseCount(row.name) }) }}</span>
                  <span v-else class="db-empty">0</span>
                </template>
              </el-table-column>
              <el-table-column prop="description" :label="t('dataBank.colNotes')" min-width="160" show-overflow-tooltip />
              <!-- 操作列加第三枚「放大查看」（2026-10-12 用户要求）：超长值在单元格里
                   被 show-overflow-tooltip 截断，而 tooltip 是纯文本、会被窗口边缘裁掉，
                   850 字符那种既看不全也复制不了。放**操作列**而不是值列里，与
                   ProjectVarsView 同一条裁决：值列 min-width 200 是最宽的一列，窄屏下
                   第一个被挤出去，按钮跟着消失；操作列 fixed="right" 永远在。
                   宽度 110 → 150 是三枚 30px 按钮 + 间距的量（不是拍脑袋）。 -->
              <el-table-column :label="t('dataBank.colActions')" width="150" fixed="right" align="center">
                <template #default="{ row }">
                  <div class="ai-ops">
                    <!-- 2026-10-12 二轮：**不按值长度决定要不要这枚按钮**。
                         原先只对 >60 字符的值渲染，于是短值行只有两枚按钮 —— 用户要看全
                         一个短值（或想复制它）时按钮时有时无，反而要猜"多长才有"。
                         一致的入口比"只在需要时出现"更重要：按钮一直在，点开可能是
                         一行也可能是 850 字符，行为可预期。 -->
                    <el-tooltip :content="t('dataBank.expand')" placement="top">
                      <button type="button" class="ai-op" @click="openExpandValue(row)">
                        <el-icon :size="18"><full-screen /></el-icon>
                      </button>
                    </el-tooltip>
                    <el-tooltip v-if="!readonly" :content="t('dataBank.edit')" placement="top">
                      <button type="button" class="ai-op" @click="openVarDialog(row)">
                        <el-icon :size="18"><edit /></el-icon>
                      </button>
                    </el-tooltip>
                    <el-tooltip v-if="!readonly" :content="t('dataBank.del')" placement="top">
                      <button type="button" class="ai-op is-danger" @click="onDeleteVar(row)">
                        <el-icon :size="18"><delete /></el-icon>
                      </button>
                    </el-tooltip>
                  </div>
                </template>
              </el-table-column>
              </el-table>
            </div>
          <!-- 变量分页器：与操作列表同款，varTotal 是筛选后总数。 -->
          <div class="db-pager">
            <el-pagination
              layout="prev, pager, next, sizes"
              :total="varTotal"
              :page-size="varPageSize"
              :page-sizes="[20, 50, 100, 200]"
              :current-page="varPage"
              @current-change="onVarPageChange"
              @size-change="onVarSizeChange"
            />
          </div>
        </el-tab-pane>

          <!-- 接口变量：**服务端分页 + 显式查询**（2026-10-14 二期 Task 8 落地）。
               与全局变量是同一个端点（`scope=interface` + `api_id`），见 api/bank.ts
               顶部说明。三个筛选（接口/变量名/页码）全部进后端 where ——
               ⚠️ 不能前端筛：服务端分页下前端只拿到当前这一页，前端 includes 等于
               「只在第 1 页里搜」，用户搜一个确实存在却排在第 20 条之后的变量会看到
               空列表（后端 list_variables docstring 明文禁止的形态）。 -->
          <el-tab-pane :label="t('dataBank.tabInterface')" name="interface">
            <div class="db-filter db-filter-iface">
              <!-- 接口下拉是**必选**的：接口级变量的身份是 (api, name) 两元组，
                   没有 api 就无从查起（后端 scope=interface 不带 api_id 直接 400）。
                   所以这里不发"全部接口"那种请求，未选时列表空着并给出提示。 -->
              <el-select v-model="ifaceApiFilter" :placeholder="t('dataBank.pickApiPH')" clearable filterable
                size="small" class="db-filter-api" @change="onQueryIfaceVars">
                <el-option v-for="a in apiOptions" :key="a.id" :label="a.label" :value="a.id" />
              </el-select>
              <el-input v-model="ifaceKeyword" :placeholder="t('dataBank.varSearchPH')" clearable size="small" class="db-filter-kw"
                @keyup.enter="onQueryIfaceVars" />
              <div class="db-filter-acts">
                <el-button size="small" type="primary" :icon="Search" @click="onQueryIfaceVars">{{ t('dataBank.query') }}</el-button>
                <el-button v-if="!readonly" size="small" type="primary" plain :icon="Plus" @click="openIfaceVarDialog()">
                  {{ t('dataBank.newVar') }}
                </el-button>
              </div>
            </div>
            <div class="db-hint db-var-count">
              {{ !ifaceApiFilter ? t('dataBank.pickApiHint') : (ifaceKeyword ? t('dataBank.countMatch', { n: ifaceTotal }) : t('dataBank.countTotal', { n: ifaceTotal })) }}
            </div>
            <div class="db-table-scroll db-scroll-iface">
              <el-table class="db-iface-table" :data="interfaceVars" size="small" border>
              <el-table-column :label="t('dataBank.colApi')" min-width="140" show-overflow-tooltip>
                <template #default="{ row }">{{ row.api_name || (row.api_id != null ? `#${row.api_id}` : '—') }}</template>
              </el-table-column>
              <el-table-column prop="name" :label="t('dataBank.colVarName')" min-width="140" />
              <!-- 值列（2026-10-13 三轮）：**点击值本身**打开放大窗口，弃用悬浮层。
                   悬浮层（el-tooltip）的三个问题：多行值与 850 字符长值仍要靠着
                   窗口边缘才看得全、被 popper 的 max-width 截断、以及"看一眼而已"
                   也要等 150ms。放大窗口本来就有（openExpandValue + CodeExpandDialog，
                   与操作表的「目标」列同一个弹窗），只是值列一直挂在 tooltip 上没接入口。
                   ⚠️ 空值不挂点击：弹个空框是噪音。 -->
              <el-table-column prop="value" :label="t('dataBank.colValue')" min-width="200">
                <template #default="{ row }">
                  <span v-if="row.value" class="db-cell-text db-cell-clickable"
                    :title="t('dataBank.cellClickExpand')" @click="openExpandValue(row)">{{ row.value }}</span>
                  <span v-else class="db-empty">—</span>
                </template>
              </el-table-column>
              <el-table-column :label="t('dataBank.colSource')" width="90">
                <template #default="{ row }">{{ row.source || t('dataBank.manualSource') }}</template>
              </el-table-column>
              <!-- 新鲜度：接口变量的值多半由 mock 请求写回，用户看的是"这值什么时候
                   变的"，所以与项目变量页同款给「更新时间」（formatTime + utcTitle）。 -->
              <el-table-column :label="t('dataBank.colUpdatedAt')" width="170">
                <template #default="{ row }">
                  <span v-if="row.updated_at" :title="utcTitle(row.updated_at)">{{ formatTime(row.updated_at) }}</span>
                  <span v-else class="db-empty">—</span>
                </template>
              </el-table-column>
              <el-table-column prop="description" :label="t('dataBank.colNotes')" min-width="140" show-overflow-tooltip />
              <el-table-column :label="t('dataBank.colActions')" width="110" fixed="right" align="center">
                <template #default="{ row }">
                  <div class="ai-ops">
                    <el-tooltip v-if="!readonly" :content="t('dataBank.edit')" placement="top">
                      <button type="button" class="ai-op" @click="openVarDialog(row)">
                        <el-icon :size="18"><edit /></el-icon>
                      </button>
                    </el-tooltip>
                    <el-tooltip v-if="!readonly" :content="t('dataBank.del')" placement="top">
                      <button type="button" class="ai-op is-danger" @click="onDeleteVar(row)">
                        <el-icon :size="18"><delete /></el-icon>
                      </button>
                    </el-tooltip>
                  </div>
                </template>
              </el-table-column>
              <template #empty>
                <div class="db-iface-empty">
                  {{ !ifaceApiFilter ? t('dataBank.emptyPickApi') : (ifaceKeyword ? t('dataBank.emptyNoMatch') : t('dataBank.emptyNoVars')) }}
                </div>
              </template>
              </el-table>
            </div>
            <!-- 接口变量分页器：与全局/操作列表同款，ifaceTotal 是筛选后总数。 -->
            <div class="db-pager">
              <el-pagination
                layout="prev, pager, next, sizes"
                :total="ifaceTotal"
                :page-size="ifacePageSize"
                :page-sizes="[20, 50, 100, 200]"
                :current-page="ifacePage"
                @current-change="onIfacePageChange"
                @size-change="onIfaceSizeChange"
              />
            </div>
          </el-tab-pane>
        </el-tabs>
      </el-tab-pane>
    </el-tabs>

    
    <!-- 操作编辑弹窗：独立组件，抽屉与前后置步骤行共用（见 BankOpDialog 头注）。
         常驻挂载、不用 v-if：v-if 会把已填一半的表单连同生成中的 AI 任务一起丢掉。
         2026-09-29：不再传 lastRun —— 弹窗里变量行的求值样例改成**自动取自本弹窗
         自己的试运行结果**（preview 端点），「跨操作串味」这个隐患从根上没了。 -->
    <bank-op-dialog
      v-model="opDialogVisible"
      :project-id="props.projectId"
      :readonly="readonly"
      :op="opDialogTarget"
      :api-id="props.apiId"
      @saved="onOpSaved"
      @vars-written="onVarsWritten"
    />

    <!-- 值放大查看：复用 CodeExpandDialog（与 BankOpDialog / ProjectVarsView 同一份实现，
         格式化/自动换行都在里面；复制/全选已按用户要求删掉）。readonly —— 它是查看器不是编辑器，
         真要改走上面那个「编辑」弹窗（那里有校验）。 -->
    <code-expand-dialog
      v-model="expandValueVisible"
      v-model:text="expandValueText"
      :title="expandValueTitle"
      :format="expandValueFormat"
      storage-key="simmock:db-var-value-wrap"
      readonly
    />

    <!-- 变量编辑对话框 -->
    <el-dialog v-model="varDialogVisible" :title="varForm.id ? t('dataBank.varDlgEdit') : t('dataBank.varDlgNew')" width="480px" append-to-body :close-on-click-modal="false">
      <el-form :model="varForm" label-width="80px" size="small">
        <el-form-item :label="t('dataBank.varNameLabel')" required>
          <el-input v-model="varForm.name" :placeholder="t('dataBank.varNamePH')" maxlength="100" />
        </el-form-item>
        <el-form-item :label="t('dataBank.varValueLabel')">
          <el-input v-model="varForm.value" type="textarea" :rows="3" />
        </el-form-item>
        <!-- 接口级变量必须选接口（后端硬校验：scope='interface' 不带 api_id → 400）。
             只在 scope='interface' 时出现 —— 全局变量弹窗里摆一个用不上的接口下拉，
             用户会以为"选了就是接口变量"。 -->
        <el-form-item v-if="varForm.scope === 'interface'" :label="t('dataBank.varApiLabel')" required>
          <el-select v-model="varForm.api_id" :placeholder="t('dataBank.pickApiPH')" filterable size="small" style="width: 100%">
            <el-option v-for="a in apiOptions" :key="a.id" :label="a.label" :value="a.id" />
          </el-select>
        </el-form-item>
        <el-form-item :label="t('dataBank.varNotesLabel')">
          <el-input v-model="varForm.description" type="textarea" :rows="2" maxlength="500" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button size="small" @click="varDialogVisible = false">{{ t('dataBank.cancel') }}</el-button>
        <el-button size="small" type="primary" :loading="saving" @click="onSaveVar">{{ t('dataBank.save') }}</el-button>
      </template>
    </el-dialog>
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useTableColumnResize } from '@/utils/useContainerNarrow'
import { useDrawerSize } from '@/composables/useDrawerSize'
import { ElMessage } from 'element-plus'
import { approveOperationRun } from '@/utils/bankWriteGuard'
import { confirmAction } from '@/utils/confirm'
import { Delete, Edit, FullScreen, Plus, Search, VideoPlay } from '@element-plus/icons-vue'
import {
  PAGE_SIZE,
  createVariable,
  deleteOperation,
  deleteVariable,
  listOperations,
  listVariables,
  listVariableSources,
  getBankUsage,
  runOperation,
  updateVariable,
  type BankOperation,
  type BankUsage,
  type BankVariable,
  type OperationRunResult,
} from '@/api/bank'
import { listApis } from '@/api/apis'
import { formatTime, utcTitle } from '@/utils/datetime'
import BankOpDialog from './BankOpDialog.vue'
import CodeExpandDialog from '@/components/common/CodeExpandDialog.vue'
import BodyPreviewBox from '@/components/common/BodyPreviewBox.vue'
import { buildStepTestResult, type StepTestResult } from '@/utils/stepTestFormat'

const { t } = useI18n()

const props = defineProps<{
  visible: boolean
  projectId: number
  /** 只读（公开项目访客）：隐藏新建/编辑/删除/激活，测试连接与试运行照常用 */
  readonly?: boolean
  /**
   * 当前接口 id（2026-10-14 二期，可空）。
   *
   * **同一个 prop 服务抽屉里所有需要 api 上下文的地方**，不按挂载点写 if 分支
   * （Task 6 复审的硬约束）：抽屉今天有两个挂载点 —— ExampleEditor（接口页，
   * 传 `props.modelValue?.api_id`）与 WorkbenchView（全局入口，不传 → 降级）。
   * 「按挂载点分支」的做法会让同一份组件在两条路径上有两套行为，而其中一套
   * 永远没有测试盯着。
   *
   * 消费点：①「运行」按钮（试运行时把 api_id 透传给后端 → 写接口级变量）；
   * ② 下面挂的 BankOpDialog（写入按钮的落库层级与文案）。
   */
  apiId?: number | null
}>()

const emit = defineEmits<{
  (e: 'update:visible', v: boolean): void
  /** 任何资产变更后通知父级（例：前置步骤下拉需要刷新） */
  (e: 'changed'): void
}>()

const activeTab = ref('operations')
/**
 * 抽屉宽度：桌面 64%，窄屏（<900px）95%。
 * 2026-10-28 从写死 size="64%" 改为 useDrawerSize —— 64% 在 390px 视口下
 * 只有 250px，而这是全仓最宽的抽屉（三个 Tab + 两张表 + 分页），
 * 250px 下完全不可用。
 * ⚠️ 下面 tabsRef 的注释写着"宽度随抽屉（size=64%）变"，那句已过时：
 * 桌面仍是 64%，但窄屏不再是 64% —— 列宽拖拽的收缩逻辑靠
 * useContainerNarrow 感知真实容器宽，不受影响。
 */
const drawerSize = useDrawerSize('64%', '95%')
/** 抽屉内容容器：宽度随抽屉宽变，列宽拖拽后要能重新收缩 */
const tabsRef = ref<HTMLElement>()
const tableRef = ref<any>(null)
useTableColumnResize(tabsRef, tableRef)
const operations = ref<BankOperation[]>([])
const variables = ref<BankVariable[]>([])
const saving = ref(false)
const testingId = ref<number | null>(null)
const runningId = ref<number | null>(null)
/** REQ-049：引用计数（操作被哪些模板引用 / 变量被引用次数）。**必须在 reload 之前声明**——
 *  reload 读 usage.value，const 晚声明会 TDZ（目前无同步路径才没炸，属潜在雷）。 */
const usage = ref<BankUsage | null>(null)
function varUseCount(name: string): number {
  return usage.value?.variables.find((v) => v.name === name)?.used_by_count || 0
}

// ---- 查询栏 + 服务端分页（2026-10-12 二轮）----
// 操作：筛选与分页都在**服务端**（list_operations 的 page/page_size/keyword/op_type）。
// ⚠️ 不要改回前端筛：服务端分页后前端手里只有当前这一页，筛它等于「只在第 1 页里
//    搜」，而分页器上的 total 还是未筛前的数 —— 用户搜一个确实存在的操作却看到空
//    列表，正是后端 docstring 明文禁止的形态。四字段 OR 的转义也在服务端（like.py）。
// 查询是**显式**的：改输入框不自动发请求，点「查询」才发并回第 1 页（与五页
// .mp-query 口径一致）。回车等同于「查询」（输入框里敲完按回车是肌肉记忆）。
const opKeyword = ref('')
const opTypeFilter = ref<'db_query' | 'http_request' | ''>('')
/** 服务端分页：page 从 1 起；opTotal 是**筛选后**总数，驱动分页器（不是 items.length） */
const opPage = ref(1)
const opPageSize = ref(PAGE_SIZE)
const opTotal = ref(0)
function onQueryOps() {
  opPage.value = 1
  void reload()
}
/**
 * 只拉操作列表（翻页 / 切页长走这条）。
 *
 * ⚠️ 刻意**不发** `getBankUsage`：那个端点要扫全项目 Api + ApiExample + 逐条正则扫
 * response_body + 全量 BankOperation/BankVariable（见后端 bank_usage），耗时随模板数
 * 线性增长。翻页是纯"看下一页"的动作，为它跑一遍全项目扫描是浪费 —— 2026-10-12 审计
 * 实测：连续点 2、3、4 页，每页都多背一个最重的请求。
 * bank-usage 的语义是"引用看板"，该在**数据可能变了**的时候刷新（开抽屉 / 建 / 删 /
 * 写入变量），那几条路仍走 reload()。
 */
async function reloadOpsOnly() {
  // ⚠️ 这里**不自己取代际号**。早先它 ++opSeq，结果 reload() 也持有一个 seq：
  //    reload 一进来取到 5，reloadOpsOnly 立刻把它顶成 6，于是 reload 后面那几处
  //    `if (seq === opSeq)` 永远不成立 —— **来源下拉（listVariableSources）与引用
  //    看板（bank-usage）会静默不刷新**，而且没有任何报错。
  //    代际号统一由最外层入口取：reload() 自己取，翻页/切页长走 onOpPageChange 那条
  //    路时没有并发写者（同一时刻只有一个分页交互），不需要额外取号。
  try {
    let target = opPage.value
    let r = await listOperations(props.projectId, {
      page: target,
      pageSize: opPageSize.value,
      keyword: opKeyword.value.trim() || undefined,
      opType: opTypeFilter.value || undefined,
    })
    if (r.data.items.length === 0 && target > 1) {
      target -= 1
      r = await listOperations(props.projectId, {
        page: target,
        pageSize: opPageSize.value,
        keyword: opKeyword.value.trim() || undefined,
        opType: opTypeFilter.value || undefined,
      })
    }
    operations.value = r.data.items
    opTotal.value = r.data.total
    opPage.value = Math.min(target, Math.max(1, Math.ceil(r.data.total / opPageSize.value)))
  } catch { /* 主列表失败已由 axios 拦截器提示 */ }
}
function onOpPageChange(p: number) {
  opPage.value = p
  void reloadOpsOnly()
}
function onOpSizeChange(size: number) {
  opPageSize.value = size
  opPage.value = 1
  void reloadOpsOnly()
}

// 变量：全局 / 接口 两个子列表
const varSubTab = ref('global')
// 全局变量筛选：走后端（keyword/source 进 where）。⚠️ 不能前端筛 —— 服务端分页下
// 前端只拿到**当前这一页**，前端 includes 会让「搜一个确实存在、却排在第 20 条之后
// 的变量」显示空列表，正是后端 docstring 明文禁止的形态。
const varKeyword = ref('')
const varSourceFilter = ref('')
/** 服务端分页：与操作列表同口径（显式查询，见 onQueryVars） */
const varPage = ref(1)
const varPageSize = ref(PAGE_SIZE)
/** 筛选后总数，驱动分页器 */
const varTotal = ref(0)
function onQueryVars() {
  varPage.value = 1
  void loadVariables()
}
function onVarPageChange(p: number) {
  varPage.value = p
  void loadVariables()
}
function onVarSizeChange(size: number) {
  varPageSize.value = size
  varPage.value = 1
  void loadVariables()
}
// source 选项走后端固定枚举端点（2026-10-12）：listVariableSources 恒定返回
// 「手动 / 自动写入」两项、空库也有。前端 distinct 在项目没有回写变量时下拉只剩
// 「手动」，筛选失效——与 backend list_variable_sources、ProjectVarsView 同源。
const varSourceOptions = ref<string[]>([])
// 变量列表加载（自带代际号防竞态：reload 与翻页/切页长会并发触发，先发后至丢弃旧响应）。
let varSeq = 0
async function loadVariables() {
  const seq = ++varSeq
  try {
    const vars = await listVariables(props.projectId, {
      page: varPage.value,
      pageSize: varPageSize.value,
      keyword: varKeyword.value.trim() || undefined,
      source: varSourceFilter.value || undefined,
    })
    if (seq === varSeq) {
      variables.value = vars.data.items
      varTotal.value = vars.data.total
      // 末页夹逼：删完最后一条后 total 变 0 → 页码回 1。
      // ⚠️ 这里**不**做"空页退一页再拉"：loadVariables 的调用方（翻页/查询）传的就是
      //    用户刚点的页码，那时数据不会凭空变少；真会变少的是 reload() 那条路，而它
      //    由调用方先退一页再进来（见 onDeleteVar）。
      varPage.value = Math.min(varPage.value, Math.max(1, Math.ceil(vars.data.total / varPageSize.value)))
    }
  } catch { /* 拦截器已提示 */ }
}
// 2026-10-12 二轮：原来这里是 watch([varKeyword, varSourceFilter]) + 300ms 防抖
// 自动查询。改成显式查询后整段删除 —— 「改字不发请求」正是现在的预期（点「查询」
// 或回车才发），留着 watch 会把显式查询变回自动查询，用户又搞不清列表对应哪组条件。

// ---- 接口变量（2026-10-14 二期 Task 8 落地）----
// 与全局变量**同一个端点**：listVariables({ scope: 'interface', apiId })。
// 三条筛选全进后端（见模板注释），所以这里照全局变量的口径：显式查询 + 服务端分页。
const ifaceKeyword = ref('')
// ⚠️ 类型里必须有 undefined：el-select 的 clearable 清空时 emit 的是 **undefined**
//    （EP 的 DEFAULT_VALUE_ON_CLEAR，不是空串），只按 '' 判会让"清空接口"走进
//    「带 scope=interface 但不带 api_id」的请求 → 后端 400。
const ifaceApiFilter = ref<number | '' | undefined>('')
const ifacePage = ref(1)
const ifacePageSize = ref(PAGE_SIZE)
/** 筛选后总数，驱动分页器（与 varTotal/opTotal 同口径） */
const ifaceTotal = ref(0)
/** 当前页的接口变量（行的形状就是 BankVariable，它本就有 api_id/api_name）。 */
const interfaceVars = ref<BankVariable[]>([])
/** 接口下拉数据源：项目下的接口列表（既有端点 listApis，不新开接口）。 */
const apiOptions = ref<{ id: number; label: string }[]>([])
function apiLabel(a: { name?: string | null; method: string; path: string }) {
  // 与后端 `_api_label_of` / bank_usage 同口径（name or path），再带上方法
  // 消歧义（同名不同方法的两个接口在下拉里必须分得出来）。
  return a.name ? `${a.name}（${a.method} ${a.path}）` : `${a.method} ${a.path}`
}
function onQueryIfaceVars() {
  // 查询/切接口都回第 1 页：带着第 3 页的页码换条件，用户看到的是「筛完还是这些东西」
  ifacePage.value = 1
  void loadInterfaceVars()
}
function onIfacePageChange(p: number) {
  ifacePage.value = p
  void loadInterfaceVars()
}
function onIfaceSizeChange(size: number) {
  ifacePageSize.value = size
  ifacePage.value = 1
  void loadInterfaceVars()
}
// 代际号：切接口/翻页/查询会并发触发，先发后至会把新接口的列表覆盖成旧接口的
// （与 loadVariables 的 varSeq、reload 的 opSeq 同款）。
let ifaceSeq = 0
async function loadInterfaceVars() {
  const apiId = ifaceApiFilter.value
  if (!apiId) {
    // 未选接口：不发请求（后端对 scope=interface 不带 api_id 是 400，
    // 发出去只会在界面上弹一个用户看不懂的错），直接清空列表。
    ifaceSeq++
    interfaceVars.value = []
    ifaceTotal.value = 0
    return
  }
  const seq = ++ifaceSeq
  try {
    const r = await listVariables(props.projectId, {
      page: ifacePage.value,
      pageSize: ifacePageSize.value,
      keyword: ifaceKeyword.value.trim() || undefined,
      scope: 'interface',
      apiId,
    })
    if (seq === ifaceSeq) {
      interfaceVars.value = r.data.items ?? []
      ifaceTotal.value = r.data.total
      // 末页夹逼：删完最后一条后 total 变 0 → 页码回 1（与 loadVariables 同款）
      ifacePage.value = Math.min(ifacePage.value, Math.max(1, Math.ceil(r.data.total / ifacePageSize.value)))
    }
  } catch { /* 拦截器已提示 */ }
}
// 操作列表 + 引用看板的代际号（reload 可被 onOpen/onOpSaved/onSaveVar/onDeleteVar/
// onVarsWritten 多处触发，先发后至会让旧响应覆盖新响应——删完立刻新建，删除的 reload
// 回来会把已删的行复活）。每次取号、赋值前比对，只认最新一次。变量列表的竞态由
// loadVariables 内的 varSeq 各自负责。
let opSeq = 0
async function reload() {
  const seq = ++opSeq
  // 次要数据先各自独立发、失败静默，不被主列表的成败连坐（主列表 403/500 时它们仍要出）
  listVariableSources(props.projectId)
    .then((r) => { if (seq === opSeq) varSourceOptions.value = r.data.items ?? [] })
    .catch(() => { /* 下拉留空，不弹错打扰 */ })
  // 接口下拉的数据源同样是"次要数据"：拉失败只是下拉空着，不挡列表。
  // 一次拉全量：后端默认 20/页，接口多的项目会被截断，而下拉里少一个接口就意味着
  // 那个接口下的变量**在界面上永远看不见**（本 Tab 的入口就是先选接口）。
  // 传 page_size 上界 200（与分页器档位、后端 le=200 一致）。
  listApis(props.projectId, 200)
    .then((r) => {
      if (seq !== opSeq) return
      apiOptions.value = (r.data.items ?? []).map((a) => ({ id: a.id, label: apiLabel(a) }))
    })
    .catch(() => { /* 下拉留空，不弹错打扰 */ })
  // 接口变量列表也**纳入 await**（2026-10-14 二期门 P2-2）：原先它是 fire-and-forget，
  // 于是 `await reload()` 返回时 `ifaceTotal` 还是上一次的旧值 —— 调用方（onSaveVar
  // 要按总数跳末页）读到的是过期数字。loadInterfaceVars 用自己的 ifaceSeq，与这里的
  // opSeq 无关，纳入 await 不影响代际号语义。
  const ifaceP = loadInterfaceVars()
  // 操作与变量两个列表并行拉；reloadOpsOnly 内部自带空页退页逻辑（见那边的注释），
  // 且**不自己取代际号** —— 否则会把本函数持有的 seq 顶过期，后面 listVariableSources
  // 与 bank-usage 的 `seq === opSeq` 就永远不成立，那两处会静默不刷新。
  const opsP = reloadOpsOnly()
  const varsP = loadVariables()
  await Promise.all([opsP, varsP, ifaceP])
  try {
    const u = await getBankUsage(props.projectId)
    if (seq === opSeq) usage.value = u.data
  } catch { /* 看板失败不挡主列表 */ }
}
function onOpen() {
  reload().catch(() => {/* axios 拦截器已提示 */})
}

// 组件用 v-if 挂载时抽屉已处于打开态，open 事件不会触发——挂载即加载
onMounted(() => {
  onOpen()
})

// ---- 操作 ----
const opDialogVisible = ref(false)
/** 弹窗要编辑的行；null = 新建（新建/编辑走同一个弹窗，靠它区分标题与提交） */
const opDialogTarget = ref<BankOperation | null>(null)

function openOpDialog(row?: BankOperation) {
  if (props.readonly) return
  opDialogTarget.value = row || null
  opDialogVisible.value = true
}

/** 保存成功后由弹窗抛出：刷新列表并通知父级（步骤下拉要跟着变） */
function onOpSaved() {
  reload().catch(() => {/* 拦截器已提示 */})
  emit('changed')
}

/** BankOpDialog「写入变量」（无接口上下文时渲染成「写入全局」）成功后触发（仅在实际有写入时）：刷新列表，
 *  让用户切到「变量」Tab 立刻看到新写入的变量 + 更新引用计数/来源选项，不必关抽屉重开。
 *  ⚠️ 先清筛选再 reload：刚写入的变量来源是「自动写入」、名字也未必匹配当前关键字，
 *     带着旧筛选 reload 会把它筛掉，用户切过去什么也看不到→以为没写进去（与本函数意图矛盾）。 */
function onVarsWritten() {
  varKeyword.value = ''
  varSourceFilter.value = ''
  // 清筛选后回第 1 页：新写入的变量按 id 排在最后，留在第 3 页照样看不到它。
  varPage.value = 1
  reload().catch(() => {/* 拦截器已提示 */})
}

async function onDeleteOp(row: BankOperation) {
  if (props.readonly) return
  if (!(await confirmAction(t('dataBank.deleteOpConfirm', { name: row.name }), t('dataBank.deleteConfirmTitle')))) return
  await deleteOperation(props.projectId, row.id)
  ElMessage.success(t('dataBank.deleted'))
  // 删的是当前页最后一条 → 先退一页再 reload，否则这一页已经不存在了
  // 另有一道在 reload 里：拿到空页就退一页再拉一次（见 reload 的注释）。
  if (operations.value.length <= 1 && opPage.value > 1) opPage.value -= 1
  await reload()
  emit('changed')
}

const runResultVisible = ref(false)
const runResult = ref<OperationRunResult | null>(null)
/** 展示用视图模型：kind/status/body/truncated 由 stepTestFormat 统一判定
 *  （与前后置步骤的步骤预览同一条代码路径，响应体分形逻辑不允许两处各写一遍） */
const runResultView = ref<StepTestResult | null>(null)

/** 试运行前先过统一入口：参数化操作采集 ctx → 写操作再过红框闸门 */
// 采集 ctx 与红框闸门都抽到 utils/bankWriteGuard，与前后置步骤的
// 「试运行这一步」共用同一份实现（破坏性路径不允许两处各写一遍）


async function onRunOp(row: BankOperation) {
  const approval = await approveOperationRun(props.projectId, row)
  if (!approval) return
  runningId.value = row.id
  const t0 = performance.now()
  try {
    const { data } = await runOperation(props.projectId, row.id, {
      request_ctx: approval.requestCtx,
      // api_id 透传（4 路径矩阵第 3 行）：抽屉由接口页打开时这里带值 → 后端写
      // 接口级变量；由 WorkbenchView 打开时不带 → 降级预览。**不勾
      // write_project_vars**：这条路径只想看结果，不该动项目级共享变量。
      api_id: props.apiId ?? undefined,
    })
    const ms = Math.round(performance.now() - t0)
    runResult.value = data
    runResultView.value = buildStepTestResult(row, -1, ms, data)
    runResultVisible.value = true
  } finally {
    runningId.value = null
  }
}

// ---- 变量 ----
const varDialogVisible = ref(false)
const varForm = ref<Partial<BankVariable> & { id?: number }>({})

function openVarDialog(row?: BankVariable) {
  // scope/api_id 一并带上：编辑接口变量时后端要按 (scope, api_id) 复核一致性，
  // 漏掉它们会被判成"把接口级变量降级成项目级"（api_id 缺省 = 不清空 → 400）。
  varForm.value = row
    ? {
        id: row.id, name: row.name, value: row.value, description: row.description,
        scope: row.scope, api_id: row.api_id,
      }
    : {}
  varDialogVisible.value = true
}

/** 接口变量 Tab 的「新建变量」：预置 scope='interface' + 当前筛选的接口。
 *
 *  为什么预置当前筛选而不是留空：用户是在**某个接口的列表**上点的新建，意图就是
 *  「给这个接口加一个变量」；留空还要他在弹窗里再选一次同一个接口。
 *  未选接口时 api_id 留空 —— 弹窗里那个下拉是必填项，用户当场选。 */
function openIfaceVarDialog() {
  if (props.readonly) return
  varForm.value = {
    scope: 'interface',
    api_id: ifaceApiFilter.value || undefined,
  }
  varDialogVisible.value = true
}

async function onSaveVar() {
  if (props.readonly) return
  const f = varForm.value
  // 接口级变量没选接口 → 后端 400。这里先拦，报错文案是用户能懂的那句。
  if (f.scope === 'interface' && !f.api_id) {
    ElMessage.warning(t('dataBank.ifaceVarNeedsApi'))
    return
  }
  saving.value = true
  try {
    // 先取出 id 再判：直接用 `!f.id` 分支会让 TS 丢掉 `f.id` 的非空收窄
    // （vue-tsc 报 TS2345），而这个 id 要当 number 传给 updateVariable。
    const existingId = f.id
    if (existingId) await updateVariable(props.projectId, existingId, f as Partial<BankVariable>)
    else await createVariable(props.projectId, f as Partial<BankVariable>)
    const isCreate = !existingId
    ElMessage.success(t('dataBank.varSaved'))
    varDialogVisible.value = false
    // 保存后清筛选再 reload：否则带着旧条件会把刚保存的变量筛掉，用户看不到→以为没存。
    // 接口 Tab 只清关键词、**不动接口筛选** —— 接口是这一屏的上下文（用户在"某接口
    // 的列表"上操作），把它清掉会让刚保存的变量连同整个列表一起消失。
    varKeyword.value = ''
    varSourceFilter.value = ''
    ifaceKeyword.value = ''
    // 页码策略（2026-10-14 二期门 P2-2，**二轮真机实测后重写**）：
    //
    // 原注释写的是"回第 1 页：新变量按 id 排在最后，留在后面的页照样看不到它"
    // —— **理由与动作正好相反**：那句话本身就在说"回第 1 页没用"。列表按 id
    // **升序**，新建的变量排在最末，回第 1 页恰恰是**看不到它**的那一页。
    // 用户最初的反馈"接口变量展示不出来"，有一半就是这个：建完看不见，以为没存上。
    //
    // **新建 → reload 回来后按新 total 算末页，显式再拉一次。**
    //
    // ⚠️ 我第一版把页码顶成哨兵值、指望下面的"末页夹逼"落回末页 —— **被三轮复审
    //    真机打回**，两个原因：
    //    ① 哨兵取 `Number.MAX_SAFE_INTEGER`，而后端 `page` 是 `le=MAX_PAGE`
    //       （1e6）→ **422**；这里的 catch 是静默的，于是每次保存变量都弹一条
    //       "参数不能大于：page（1000000）"的错误 toast。
    //    ② 更根本：**夹逼发生在取完数据之后，不会重拉**。页码被改成 2，表格还是
    //       第 1 页的内容 —— 页码与内容对不上，新变量照样看不见。
    //       既有夹逼是给"删除后回退"设计的（调用方先自己退一页再进来），
    //       当"自动跳末页"用是错的。
    //    所以这里必须**自己算、自己拉**，不能借道夹逼。
    //
    // **编辑 → 不动页码**：行还在原处，跳页只会让人丢失位置。
    await reload()
    if (isCreate) {
      if (f.scope === 'interface') {
        const last = Math.max(1, Math.ceil(ifaceTotal.value / ifacePageSize.value))
        if (ifacePage.value !== last) {
          ifacePage.value = last
          await loadInterfaceVars()
        }
      } else {
        const last = Math.max(1, Math.ceil(varTotal.value / varPageSize.value))
        if (varPage.value !== last) {
          varPage.value = last
          await loadVariables()
        }
      }
    }
    emit('changed')
  } finally {
    saving.value = false
  }
}

const expandValueVisible = ref(false)
const expandValueTitle = ref('')
const expandValueText = ref('')
/** 放大弹窗按哪种规则格式化。变量值可能是 JSON；操作的目标列是 SQL/URL、备注是纯文本。 */
const expandValueFormat = ref<'json' | 'xml' | 'html' | 'text' | 'sql'>('json')
/**
 * 打开值放大弹窗。**直接显示 row.value，不另拉接口** —— 本抽屉的 listVariables
 * 走的是明文（不传 masked），手里就是真值；ProjectVarsView 那边要先 ensurePlaintext
 * 是因为它的列表默认掩码，两条路径的前提不同，别照抄那段。
 */
function openExpandValue(row: BankVariable) {
  expandValueTitle.value = t('dataBank.expandValueTitle', { name: row.name })
  expandValueText.value = row.value ?? ''
  expandValueFormat.value = 'json'
  expandValueVisible.value = true
}

/**
 * 打开任意单元格的放大查看（2026-10-12 二轮：操作表的「目标」与「备注」列）。
 *
 * ⚠️ 与变量值的放大**共用同一个弹窗**（CodeExpandDialog 是单例挂载的），靠
 *    expandValueFormat 区分格式化规则：SQL 走 sqlFormat、URL/备注是纯文本
 *    （format='text' 时格式化按钮不渲染 —— 去首尾空白没意义）。
 * ⚠️ 只读：这里改了 text 不写回操作，要改走「编辑」弹窗。
 */
/** 放大查看的字段枚举（与显示文案解耦：以前直接比 `column === '目标'`，改语言就断） */
const EXPAND_FIELD_KEY: Record<'target' | 'description', string> = {
  target: 'dataBank.colTarget',
  description: 'dataBank.colNotes',
}
function openExpandCell(row: BankOperation, field: 'target' | 'description', text: string | null | undefined) {
  const isSql = row.op_type === 'db_query' && field === 'target'
  expandValueTitle.value = t('dataBank.expandTitle', { field: t(EXPAND_FIELD_KEY[field]), name: row.name })
  expandValueText.value = text ?? ''
  expandValueFormat.value = isSql ? 'sql' : 'text'
  expandValueVisible.value = true
}

async function onDeleteVar(row: BankVariable) {
  if (props.readonly) return
  if (!(await confirmAction(t('dataBank.deleteVarConfirm', { name: row.name }), t('dataBank.deleteConfirmTitle')))) return
  await deleteVariable(props.projectId, row.id)
  ElMessage.success(t('dataBank.deleted'))
  // 删的是当前页最后一条 → 先退一页（理由同 onDeleteOp）。
  // 两个子 Tab 各有自己的分页状态：接口级行只动 ifacePage，项目级行只动 varPage
  // （判据用行的 scope，不看当前在哪个 Tab —— 同一个弹窗/删除入口两处共用）。
  if (row.scope === 'interface') {
    if (interfaceVars.value.length <= 1 && ifacePage.value > 1) ifacePage.value -= 1
  } else if (variables.value.length <= 1 && varPage.value > 1) {
    varPage.value -= 1
  }
  await reload()
  emit('changed')
}

</script>

<style scoped>
.db-toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}
/* 查询栏：抽屉内紧凑一行（不套 .mp-* 全屏骨架，那是五页专用）。
   关键词输入占主要宽度、类型/来源下拉定宽。 */
.db-filter {
  display: flex;
  align-items: center;
  gap: 8px;
  /* 窄抽屉下**换行**，而不是把关键词输入框挤到 0（2026-10-14 二期门 P2-1 实测：
     接口 Tab 多出的 240px 接口下拉把输入框压到 800px 视口时只剩 8px、≤750px 直接
     消失，而「查询/新建」按钮还在 —— 一排按钮配一个看不见的输入框。对照「全局变量」
     Tab（下拉仅 140px）同档位还有 44px，即接口 Tab 把崩溃点提前了约 150px）。 */
  flex-wrap: wrap;
  margin-bottom: 10px;
}
.db-filter-kw {
  flex: 1;
  /* 下限是**换行的触发器**：`min-width: 0` 的语义是"允许被压到 0"，那正是挤压的
     成因本身。给 140px 下限后，一行塞不下就换行，输入框不再消失。 */
  min-width: 140px;
  max-width: 320px;
}
.db-filter-type {
  width: 140px;
}
/* 接口下拉：比来源/类型宽（接口名 + 方法 + 路径拼出来的标签长），
   与关键词输入框同排时仍给它固定宽度，避免挤压输入框。 */
.db-filter-api {
  width: 240px;
}
/* 值列单元格：单行截断（不放纵表格行高），完整内容交给悬浮浮层与放大弹窗 */
.db-cell-text {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* 可点击的值单元格（2026-10-13）：cursor + hover 底色给出"这里能点"的 affordance。
   原来靠 tooltip 看完整值，现在点开是放大窗口（openExpandValue → CodeExpandDialog）。 */
.db-cell-clickable { cursor: pointer; border-radius: 3px; }
.db-cell-clickable:hover { background: rgba(64, 158, 255, 0.12); text-decoration: underline; text-decoration-style: dotted; }
/* 可点击放大的单元格（2026-10-12 二轮：操作表的目标/备注列）。
   下虚线 + pointer 明示"这里能点开看全"—— 只改颜色不够，用户不知道截断的文本可点。 */
.db-cell-link {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: pointer;
  border-bottom: 1px dashed transparent;
}
.db-cell-link:hover {
  border-bottom-color: var(--el-color-primary);
  color: var(--el-color-primary);
}
/* 值放大弹窗的代码框高度：抽屉里弹窗默认偏矮，长值一屏看不完就要滚，
   固定成 60vh（照 ProjectVarsView 的 .vars-expand-input）。 */
.db-expand-input {
  min-height: 60vh;
}
/* 查询栏右侧动作区：查询（primary）+ 新建（plain）推到行尾，
   与输入框/下拉同一行、同一高度（都是 size="small"）。 */
.db-filter-acts {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-left: auto;
}
/* 分页器：抽屉内右对齐（不套 .mp-pager 全屏骨架，那是五页专用）。
   sizes 档位与五页一致（[20, 50, 100, 200]），后端 page_size 上界也是 200。 */
.db-pager {
  display: flex;
  justify-content: flex-end;
  margin-top: 10px;
}
/* 变量二级 Tab（全局/接口）：压扁头部下边距，让查询栏与表格更贴近 */
.db-subtabs :deep(.el-tabs__header) {
  margin-bottom: 10px;
}
.db-iface-empty {
  padding: 24px 0;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.db-var-count {
  margin-bottom: 8px;
}
.db-hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.db-empty {
  font-size: 12px;
  color: var(--el-text-color-placeholder);
}
/* 状态摘要行：与步骤预览头同款措辞与配色 */
.db-run-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin: 8px 0 6px;
  font-size: 12px;
}
.db-run-op { color: var(--mp-color-text-primary); font-weight: 600; }
.db-run-status.is-ok { color: var(--mp-chip-get); }
.db-run-detail, .db-run-ms { color: var(--mp-color-text-secondary); }
.db-run-ms { margin-left: auto; }
.db-run-truncated { margin: 4px 0 0; font-size: 11px; color: var(--mp-chip-template); }
/* 落库反馈（与 ApiStepsPane 的 .ad-steps-preview-write 同一套口径：信息色、
   与截断提示同级显眼度）——两处措辞由 stepTestFormat.writeNoteOf 单点产出，
   所以这里只负责"看得见"。 */
.db-run-write { margin: 6px 0 0; font-size: 12px; color: var(--el-color-primary); }
.db-run-capture {
  margin-bottom: 8px;
}
.db-cap-tag {
  margin: 2px 4px 2px 0;
}

/* AI 配置操作列：18px 图标按钮组（hover 高亮，单行居中） */
.ai-ops {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.ai-op {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
  background: #fff;
  color: var(--el-color-primary);
  cursor: pointer;
  transition: all 0.15s;
}
.ai-op:hover {
  border-color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
}
.ai-op.is-success {
  color: var(--el-color-success);
}
.ai-op.is-success:hover {
  border-color: var(--el-color-success);
  background: var(--el-color-success-light-9);
}
/* 删除按钮与同排其它图标按钮同色（中性），红色留给悬停——
   与全站删除图标口径一致（theme.css 的 .mp-icon-danger 注释） */
.ai-op.is-danger:hover {
  border-color: var(--el-color-danger);
  background: var(--el-color-danger-light-9);
}
.ai-op:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
</style>

<!--
  一屏布局（2026-10-12 用户要求：列表固定一屏、页码在屏幕下方、超出用滚动条）。

  ⚠️⚠️ 这个块**刻意不加 scoped**，是全文件唯一一个非 scoped 样式块。原因：
  el-drawer 的默认插槽经 Teleport 挂到 <body> 下，不在本组件的 DOM 树里，
  scoped 会给每条规则编译成 `[data-v-x] .el-drawer__body`，而 Teleport 出去的
  节点不带这个 data-v 属性 → **一条都匹配不上**。实测症状：抽屉内容被
  overflow:hidden 裁掉，但分页器仍在 y≈1157px（屏幕外），因为 flex 链从未生效，
  元素只是被裁、没被压回来。theme.css 里 `.el-drawer .el-table__header th`
  走的是同一条路（全局 + 裸后代选择器）。

  链条：.el-drawer__body（flex column）→ .el-tabs → .el-tabs__content →
        .el-tab-pane → [查询栏固定 / .db-table-scroll 吃掉剩余高度 / 分页器沉底]
  思路与五页 .mp-page 一致（theme.css 的 max-height 注释里有实测数据），但抽屉
  **不套 .mp-page** —— page-style.test.mts 钉死「恰有 6 个页面接入 .mp-page」。

  ⚠️ 一律用 `.db-drawer` 开头限定：非 scoped 会泄到全站每个 el-drawer
     （变量编辑弹窗、试运行结果等也是 el-dialog 但不受影响，drawer 只有这一个）。
-->
<style>
.db-drawer .el-drawer__body {
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
/* EP 的 tabs 默认不是 flex 容器，不改这条 flex:1 传不到 content 里 */
.db-drawer .el-tabs {
  display: flex;
  flex-direction: column;
  flex: 1 1 auto;
  min-height: 0;
}
.db-drawer .el-tabs__header {
  flex: 0 0 auto;
}
.db-drawer .el-tabs__content {
  flex: 1 1 auto;
  min-height: 0;
  overflow: hidden;
}
.db-drawer .el-tab-pane {
  display: flex;
  flex-direction: column;
  min-height: 0;
  height: 100%;
}
/* 表格滚动区：吃掉剩余高度，把分页器推到抽屉底部。
   ⚠️ min-height:0 不能省 —— flex 子项默认 min-height:auto，「内容更高也不收缩」，
      表格会把抽屉顶高、分页器被推出屏幕外，正是要修的那个形态。 */
.db-drawer .db-table-scroll {
  flex: 1 1 auto;
  min-height: 0;
  overflow: auto;
  overscroll-behavior-x: contain;
}
</style>
