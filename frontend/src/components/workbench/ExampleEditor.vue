<!--
  ApiExample 编辑器：响应头 / 状态码 / 模板 / 预览 / 校验 / 函数库。

  设计取舍：
  - 模板用 Monaco（自定义语言 `mockapi-template`，见 TemplateEditor.vue）；
    「放大编辑」弹窗里是第二个编辑器实例。
  - 预览实时（debounce）调用 POST /template/preview。
  - 格式化对 JSON 模板做 JSON.parse + JSON.stringify(2)；非 JSON 跳过。
  - 校验调用 /template/validate；**问题只以编辑器红线（marker）呈现**，
    右下角的文本问题列表已在 F2 删除。哪些 marker 要显示由
    `utils/previewMarkers.filterMarkersForDisplay`（纯函数、有单测）决定。
-->
<template>
  <div class="example-editor">
    <header class="ee-meta">
      <el-form :inline="true" :model="form" class="meta-form" size="small" :disabled="readonly">
        <el-form-item label="名称">
          <el-input v-model="form.name" class="meta-name-input" />
        </el-form-item>
        <el-form-item label="状态码">
          <el-autocomplete
            v-model="form.status_code"
            :fetch-suggestions="statusCodeSuggestions"
            placeholder="输入或选择"
            style="width: 100px"
            value-key="value"
            @select="(item: any) => { form.status_code = Number(item.value) }"
          >
            <template #default="{ item }">
              <span style="font-weight: 600">{{ item.value }}</span>
              <span style="color: #909399; margin-left: 8px; font-size: 12px">{{ item.label }}</span>
            </template>
          </el-autocomplete>
        </el-form-item>
        <el-form-item label="延迟">
          <div class="delay-row">
            <el-select
              v-model="form.delay_strategy"
              size="small"
              style="width: 96px; flex: 0 0 auto"
              @change="onDelayStrategyChange"
            >
              <el-option label="无延时" value="none" />
              <el-option label="固定延时" value="fixed" />
              <el-option label="随机延时" value="random_range" />
            </el-select>
            <span class="delay-gap"></span>
            <!-- 固定：单输入 ms -->
            <template v-if="form.delay_strategy === 'fixed'">
              <el-input-number
                v-model="form.delay_min"
                :min="0"
                :max="600000"
                size="small"
                class="delay-num"
                placeholder="毫秒"
              />
              <span class="delay-unit">ms</span>
            </template>
            <!-- 随机：min ~ max；下限默认 0 -->
            <template v-else-if="form.delay_strategy === 'random_range'">
              <el-input-number
                v-model="form.delay_min"
                :min="0"
                :max="600000"
                size="small"
                class="delay-num"
                placeholder="下限"
              />
              <span class="delay-sep">~</span>
              <el-input-number
                v-model="form.delay_max"
                :min="1"
                :max="600000"
                size="small"
                class="delay-num"
                placeholder="上限"
              />
              <span class="delay-unit">ms</span>
              <el-tooltip content="一键填入弱网典型值 800 ~ 3000ms" placement="top">
                <el-button v-if="!readonly" :icon="Timer" link type="primary" class="delay-preset" @click="applyWeakNetworkPreset" />
              </el-tooltip>
            </template>
          </div>
        </el-form-item>
      </el-form>
      <!-- 第 58 轮：「试一试」放在**顶部字段行右侧** —— 四个页签下都点得到，
           且不会像放在页签行那样挤掉页签/卡片的宽度（实测会挡住「后置步骤」）。 -->
      <el-tooltip content="按当前模板断言跑一次契约校验（不改变 Mock 响应）" placement="top">
        <el-button size="small" class="ee-meta-try" :loading="verifying" @click="onVerify">
          <el-icon><circle-check /></el-icon><span class="btn-text">校验</span>
        </el-button>
      </el-tooltip>
      <el-tooltip content="试一试：自动预填匹配条件与模板所需参数，再发送真实请求" placement="top">
        <el-button size="small" class="ee-meta-try" @click="onOpenTry">
          <el-icon><cpu /></el-icon><span class="btn-text">试一试</span>
        </el-button>
      </el-tooltip>
    </header>

    <div class="ee-body">
      <section class="ee-left">
        <el-tabs v-model="activeTop" class="ee-tabs">
          <el-tab-pane label="匹配条件" name="match" :lazy="true">
        <!-- 路由匹配条件 -->
        <section class="ee-card ee-card-dark ee-card-match">
          <!-- 第 56 轮：标题行重排。
               原来「标题 + 模式下拉 + 两行长提示 + 帮助图标」挤在同一行：提示被压成
               两行、与下拉贴在一起，视觉上互不相干。现在拆成两层：
               ① 标题行 = 标题 + 模式下拉（靠左）…… 帮助图标（靠右）；
               ② 说明行 = 独占一行的小字。 -->
          <div class="ee-card-head">
            <div class="ee-card-title-row">
              <span class="ee-card-title-text">路由匹配条件</span>
              <!-- 原生 <select> 的下拉面板在 macOS 上不吃 color-scheme，仍是白底，
                   所以换成 el-select + 深色 popper（.ee-dark-popper）。 -->
              <el-select
                v-model="matchMode" class="ee-mode-sel" size="small" :disabled="readonly"
                popper-class="ee-dark-popper" aria-label="匹配模式" :title="MATCH_MODE_HINT"
              >
                <el-option label="全部满足" value="all" />
                <el-option label="任一满足" value="any" />
              </el-select>
              <!-- 靠右用外层 span 兜底：help-icon 自己的 .ee-card-help 带 margin-left:6px，
                   直接给它加类会被那条同特异性规则盖掉（实测 ? 仍贴着下拉）。 -->
              <span class="ee-card-help-slot">
                <help-icon
                  :tip="MATCH_MODE_DETAIL" anchor="stub-conditions"
                />
              </span>
            </div>
            <p class="ee-card-hint ee-card-hint--block">
              按左侧模式路由，空条件兜底；字面比对，变量仅着色预览，去试一试验证
            </p>
          </div>
          <p v-if="pathTemplateUnderExact" class="ee-match-warn" data-testid="path-template-warn">
            ⚠ 当前「路由匹配」不是<strong>路径参数</strong>（精确 / 包含 / 正则都不会解析 <code>{…}</code>）：
            路径里的占位符会被当成字面量，Path 条件也不会生效（请求通常 404）。
            请把上方「路由匹配」改成<strong>路径参数</strong>后保存。
          </p>
          <!-- 第 53 轮：分段控件 → 下划线页签（与「试一试」「响应」同构；计数用固定宽高徽标占位） -->
          <div class="ee-sub-tabs" role="tablist" aria-label="匹配条件分组">
            <button
              v-for="o in matchSegOptions" :key="o.value" type="button" role="tab"
              :id="`ee-match-tab-${o.value}`" :aria-controls="`ee-match-pane-${o.value}`"
              class="ee-sub-tab" :class="{ 'is-on': activeMatch === o.value }"
              :aria-selected="activeMatch === o.value ? 'true' : 'false'"
              :tabindex="activeMatch === o.value ? 0 : -1"
              @click="activeMatch = o.value"
              @keydown="onSubTabKeydown($event, matchSegOptions.map((x) => x.value), activeMatch, (v) => (activeMatch = v as typeof activeMatch))"
            >
              {{ o.label }}<span class="ee-cnt" :class="{ 'is-blank': !o.count }">{{ o.count || '' }}</span>
            </button>
          </div>

          <!-- 四组共用同一张表结构（MatchCondRow 渲染行），差异只有 key 控件，
               由 key-mode / key-placeholder / suggestions / key-title 四个 prop 传入。
               组内不再有「Header 条件」这类标题——上方分段控件已写明分组。 -->
          <div
          v-show="activeMatch === 'headers'" :id="`ee-match-pane-headers`" role="tabpanel"
          :aria-labelledby="`ee-match-tab-headers`"
        >
          <div class="ee-match-group">
            <div v-if="!matchConditions.headers.length" class="ee-match-empty">暂无 Header 条件，不限制请求头</div>
            <table v-else class="ee-match-tbl">
              <colgroup>
                <col style="width: 32px" /><col style="width: 30%" /><col style="width: 92px" /><col /><col style="width: 96px" />
              </colgroup>
              <thead>
                <tr><th></th><th>key</th><th>运算符</th><th>value</th><th></th></tr>
              </thead>
              <tbody>
                <MatchCondRow
                  v-for="(item, idx) in matchConditions.headers"
                  :key="item._key"
                  :item="item"
                  :readonly="readonly"
                  key-mode="autocomplete"
                  key-placeholder="Header 名（联想）"
                  :suggestions="headerNameSuggestions"
                  :interface-vars="captureVarNames"
                  :interface-var-sources="interfaceVarSources" :global-var-sources="globalVarSources"
                  :project-id="props.projectId || 0"
                  :request-ctx="requestCtx"
                  @remove="removeMatchCondition('headers', idx)"
                />
              </tbody>
            </table>
            <el-button v-if="!readonly" size="small" class="ee-match-add" @click="addMatchCondition('headers')">+ 新增</el-button>
          </div>
          </div>

          <!-- Query 条件 -->
          <div
          v-show="activeMatch === 'query'" :id="`ee-match-pane-query`" role="tabpanel"
          :aria-labelledby="`ee-match-tab-query`"
        >
          <div class="ee-match-group">
            <div v-if="!matchConditions.query.length" class="ee-match-empty">暂无 Query 条件，不限制查询参数</div>
            <table v-else class="ee-match-tbl">
              <colgroup>
                <col style="width: 32px" /><col style="width: 30%" /><col style="width: 92px" /><col /><col style="width: 96px" />
              </colgroup>
              <thead>
                <tr><th></th><th>key</th><th>运算符</th><th>value</th><th></th></tr>
              </thead>
              <tbody>
                <MatchCondRow
                  v-for="(item, idx) in matchConditions.query"
                  :key="item._key"
                  :item="item"
                  :readonly="readonly"
                  key-mode="input"
                  key-placeholder="Query 参数名"
                  :interface-vars="captureVarNames"
                  :interface-var-sources="interfaceVarSources" :global-var-sources="globalVarSources"
                  :project-id="props.projectId || 0"
                  :request-ctx="requestCtx"
                  @remove="removeMatchCondition('query', idx)"
                />
              </tbody>
            </table>
            <el-button v-if="!readonly" size="small" class="ee-match-add" @click="addMatchCondition('query')">+ 新增</el-button>
          </div>
          </div>

          <!-- Path 条件：仅 path 里声明了 {param} 的接口展示 -->
          <div
          v-show="activeMatch === 'path'" :id="`ee-match-pane-path`" role="tabpanel"
          :aria-labelledby="`ee-match-tab-path`"
        >
          <div v-if="hasPathParams" class="ee-match-group">
            <div v-if="!matchConditions.path.length" class="ee-match-empty">暂无 Path 条件，不限制路径参数（{{ apiPathParams.join('、') }}）</div>
            <table v-else class="ee-match-tbl">
              <colgroup>
                <col style="width: 32px" /><col style="width: 30%" /><col style="width: 92px" /><col /><col style="width: 96px" />
              </colgroup>
              <thead>
                <tr><th></th><th>key</th><th>运算符</th><th>value</th><th></th></tr>
              </thead>
              <tbody>
                <MatchCondRow
                  v-for="(item, idx) in matchConditions.path"
                  :key="item._key"
                  :item="item"
                  :readonly="readonly"
                  key-mode="autocomplete"
                  key-placeholder="路径参数名"
                  :suggestions="pathParamSuggestions"
                  :interface-vars="captureVarNames"
                  :interface-var-sources="interfaceVarSources" :global-var-sources="globalVarSources"
                  :project-id="props.projectId || 0"
                  :request-ctx="requestCtx"
                  @remove="removeMatchCondition('path', idx)"
                />
              </tbody>
            </table>
            <el-button v-if="!readonly" size="small" class="ee-match-add" @click="addMatchCondition('path')">+ 新增</el-button>
          </div>
          <div v-else class="ee-match-empty">当前接口无路径参数</div>
          <!-- Path 组隐藏但有存量条件：只提示不生效（不自动删，防误伤；逐条用行尾删除键清理） -->
          <div v-show="hasHiddenPathConditions" class="ee-body-hidden-warn">
            <span>当前接口 path 里没有 {"{param}"} 占位，此处 {{ matchConditions.path.length }} 条 Path 条件会导致匹配失败</span>
          </div>
          </div>

          <!-- Body 匹配条件：GET / HEAD / DELETE / OPTIONS 不展示 -->
          <div
          v-show="activeMatch === 'body'" :id="`ee-match-pane-body`" role="tabpanel"
          :aria-labelledby="`ee-match-tab-body`"
        >
          <div v-if="canHaveBody" class="ee-match-group">
            <div v-if="!matchConditions.body.length" class="ee-match-empty">暂无 Body 条件，不限制请求体</div>
            <table v-else class="ee-match-tbl">
              <colgroup>
                <col style="width: 32px" /><col style="width: 30%" /><col style="width: 92px" /><col /><col style="width: 96px" />
              </colgroup>
              <thead>
                <tr><th></th><th>key</th><th>运算符</th><th>value</th><th></th></tr>
              </thead>
              <tbody>
                <MatchCondRow
                  v-for="(item, idx) in matchConditions.body"
                  :key="item._key"
                  :item="item"
                  :readonly="readonly"
                  key-mode="input"
                  key-placeholder="字段路径：JSON 点号 / 表单 key / XML 标签 / $raw 整文"
                  :key-title="'Body 字段路径：JSON 点号访问嵌套（user.address.city），数组下标（items[0]），也支持 JSONPath（$.data.id）；表单 body 直接写 key 名；XML 写标签路径（order.id，属性用 @id）；纯文本用 $raw 对整个原文做包含/正则匹配'"
                  :interface-vars="captureVarNames"
                  :interface-var-sources="interfaceVarSources" :global-var-sources="globalVarSources"
                  :project-id="props.projectId || 0"
                  :request-ctx="requestCtx"
                  @remove="removeMatchCondition('body', idx)"
                />
              </tbody>
            </table>
            <el-button v-if="!readonly" size="small" class="ee-match-add" @click="addMatchCondition('body')">+ 新增</el-button>
          </div>
          <div v-else class="ee-match-empty">当前接口一般不带请求体</div>
          <!-- Body 组隐藏但有存量条件：只提示不生效（不自动删，防误伤；逐条用行尾删除键清理） -->
          <div v-show="hasHiddenBodyConditions" class="ee-body-hidden-warn">
            <span>{{ (apiMethod || 'GET').toUpperCase() }} 请求一般不带 body，此处 {{ matchConditions.body.length }} 条 Body 条件会导致匹配失败</span>
          </div>
          </div>

          <!--
            命中测试结果 alert 已完全迁到「试一试」抽屉内渲染，不再在路由匹配
            卡下方展示。原因：
              1) 用户说"试一试的时候不应该在这个地方展示"——抽屉里一次性看到了
                 命中结论 + 响应返回，路由卡保留旧结论是多余的信息回音。
              2) 用户也提到样式问题：旧 alert 横跨整个左栏宽度，文案和「路由
                 匹配条件」卡的排版气质不搭。
            父组件仍然接收 @match-result 事件更新 matchResult ref，留作
            未来某处需要"外部能看到命中状态"时再用。目前不渲染。
          -->
        </section>
          </el-tab-pane>
          <el-tab-pane label="响应" name="resp" :lazy="true">
        <!-- 响应模板 Code 卡：头部（格式下拉 + 5 图标）→ 编辑器 → 内嵌预览 -->
        <code-template-card :preview-collapsed="previewCollapsed" @toggle-preview="onTogglePreview">
          <template #format>
            <!-- 第 55 轮：响应头 / 响应体 的页签**收进卡头部**，两个分区合成一张卡
                 （原来它们是卡外的一组页签 + 两张各自独立的卡）。 -->
            <div class="ee-sub-tabs ee-sub-tabs--in-card" role="tablist" aria-label="响应分区">
              <button
                v-for="o in respSegOptions" :key="o.value" type="button" role="tab"
                :id="`ee-resp-tab-${o.value}`" :aria-controls="`ee-resp-pane-${o.value}`"
                class="ee-sub-tab" :class="{ 'is-on': activeResp === o.value }"
                :aria-selected="activeResp === o.value ? 'true' : 'false'"
                :tabindex="activeResp === o.value ? 0 : -1"
                @click="activeResp = o.value"
                @keydown="onSubTabKeydown($event, respSegOptions.map((x) => x.value), activeResp, (v) => (activeResp = v as typeof activeResp))"
              >
                {{ o.label }}<span class="ee-cnt" :class="{ 'is-blank': !o.count }">{{ o.count || '' }}</span>
              </button>
            </div>
            <!-- 第 53 轮：5 个格式药丸 → 一个下拉（把头部一行还给内容）。
                 格式清单与语义不变：JSON/XML/HTML/Text/资源。
                 ⚠️ 曾有一个「图片」格式（正文贴 base64，≤64KB），2026-10-09 下线：
                 它与「资源」的区别只是「内联本体」vs「引用」，而内联那条既限大小、
                 又只能走 JSON 那侧的资源库流程，还多一整套 base64 解析与闸门。
                 保留两个标签的代价是用户必须先想清「我要的是内联还是引用」——
                 而这两件事在界面上长得一模一样（实测反馈：「图片应该也属于资源
                 类型，有必要区分吗」）。现在只有一个格式、一个语法。 -->
            <el-select
              v-if="activeResp === 'b'"
              v-model="responseFormat" class="ee-dark-sel" size="small" :disabled="readonly"
              popper-class="ee-dark-popper" aria-label="响应体格式"
              @change="onFormatChange"
            >
              <el-option label="JSON" value="json" />
              <el-option label="XML" value="xml" />
              <el-option label="HTML" value="html" />
              <el-option label="Text" value="text" />
              <el-option label="资源" value="asset" />
            </el-select>
            <!-- tpl-asset-delivery:begin -->
            <!-- 模板级「预览 / 下载」覆盖，三段：跟随资源库 | 预览 | 下载。
                 仅资产格式显示（资源格式是**唯一**解析资源引用的路径，见 mock.py 的
                 `fmt == "asset"`），别的格式下这个开关没有任何运行时含义。

                 ## 为什么是**三段**而不是两态滑块

                 若滑块位置只是**镜像资源库的值**，「我在继承」与「我显式设成了
                 和库里一样的值」在界面上分不出来 —— 两者都停在同一个格子上。
                 但区别是真实的：将来有人在资源库改了 delivery，**继承**的模板会
                 跟着变，**显式覆盖**的不会，而两个界面长得一模一样。所以必须给
                 「继承」一个独立的位置，并把资源库当前值显示在括号里，让用户在
                 改动资源库之前就能看出自己这条会不会跟着动。

                 ## 「跟随资源库（当前：X）」的 X 从哪来

                 编辑器手上只有 example，不知道被引用的资源那一级的 delivery。
                 所以：正文**整串**是合法 `asset:<id>` 时，按 id 发一次
                 `listAssets({ assetId })` 定向取，取引用变化时重取（见
                 loadReferencedAsset）。标量字段够用 —— 一个模板恰好一个引用。

                 ⚠️ **已知陈旧性（如实记）**：资源库里改了 delivery 而这个编辑器
                 没重新打开时，括号里显示的是**打开时那一份**。重新打开编辑器
                 （或切换 example）会重新取。这是有意接受的：为了一个括号里的
                 提示去做轮询/订阅，代价大于收益；真正生效的值由后端在运行时读
                 资源行，不依赖这个显示。 -->
            <div v-if="isBinaryFormat" class="tpl-delivery-wrap">
              <el-radio-group
                v-model="assetDelivery"
                size="small"
                :disabled="deliveryControlDisabled"
                class="tpl-delivery-switch"
              >
                <el-radio-button value="inherit">{{ inheritDeliveryLabel }}</el-radio-button>
                <!-- 「预览」这一段在**非位图**时禁用：后端 mock.py 的下发条件是
                     `asset_row.delivery == "attachment" or not is_bitmap_mime(mime)`，
                     mime 不是位图时**强制下载**，拖到「预览」也没用 —— 不禁用就是
                     让控件许愿。判据用 utils 里那个与后端白名单同源的函数
                     `isPreviewableImageMime`，**不自己写 `startsWith('image/')`**：
                     前缀判定会把 `image/svg+xml` 放进来，而 nosniff 只禁止浏览器
                     「纠正 CT」、不禁止它按 CT 执行 SVG 里的 `<script>` ——
                     预览卡渲染在平台自己的域名下，那就是存储型 XSS。 -->
                <el-radio-button value="inline" :disabled="deliveryPreviewDisabled">预览</el-radio-button>
                <el-radio-button value="attachment">下载</el-radio-button>
              </el-radio-group>
              <!-- 禁用必须给出「为什么」：只给一个点不动的按钮，用户只能猜。 -->
              <span v-if="deliveryDisabledNote" class="tpl-delivery-note">{{ deliveryDisabledNote }}</span>
            </div>
            <!-- tpl-asset-delivery:end -->
          </template>
          <template #actions>
            <!-- 第 54 轮：原来卡片上方那一行工具栏（片段 / 试一试 / AI 助手 /
                 函数库 / 历史版本）并进卡片头部，做成**图标 + 悬浮说明**，
                 与「试一试」抽屉的 3 个图标同构 —— 少一行、动作与内容同框。 -->
            <snippet-menu v-if="!readonly && activeResp === 'b'" @insert="onInsertSnippet" />
            <el-tooltip
              v-if="!readonly && activeResp === 'b'"
              :content="isBinaryFormat ? BINARY_FORMAT_HINT : 'AI 助手：用自然语言生成响应模板'"
              placement="top"
            >
              <span class="ee-code-action-wrap">
                <el-button
                  size="small" link class="ee-code-action" :disabled="isBinaryFormat"
                  :class="{ 'ai-btn-notify': aiRunning }" aria-label="AI 助手"
                  @click="aiVisible = true"
                >
                  <el-icon><chat-dot-round /></el-icon>
                  <!-- 绿点 = **有未读结果**（不是"已启用"，也不是"运行中"）；
                       运行中用呼吸态（`.ai-btn-notify`）表示，两者是两件事。 -->
                  <span v-if="aiNotifyCount > 0" class="ai-dot on" />
                </el-button>
              </span>
            </el-tooltip>
            <el-tooltip
              v-if="!readonly && activeResp === 'b'"
              content="函数库：查看可用模板函数，点「插入」到光标处；可当场试运行" placement="top"
            >
              <el-button size="small" link class="ee-code-action" aria-label="函数库" @click="functionVisible = true">
                <el-icon><magic-stick /></el-icon>
              </el-button>
            </el-tooltip>
            <el-tooltip content="历史版本：查看最近 50 版修改记录，可查看/回滚" placement="top">
              <el-button size="small" link class="ee-code-action" aria-label="历史版本" @click="openVersions">
                <el-icon><clock /></el-icon>
              </el-button>
            </el-tooltip>
            <el-tooltip content="评论：和同事讨论这个模板" placement="top">
              <el-button size="small" link class="ee-code-action" aria-label="评论" @click="openComments">
                <el-icon><chat-line-square /></el-icon>
              </el-button>
            </el-tooltip>
            <!-- 「引用资源」：图片 / 资源**两种格式都有**（2026-10-09）。
                 原来只在 asset 格式出现、且是个 24×24 的裸图标没有文字 ——
                 实测用户根本找不到（这就是「点资源没反应」的由来：按钮其实
                 一直是好的，只是小到看不见）。改成带文字的按钮。
                 放在 actions 区而不是格式 tab 旁边，因为它是**这两种格式的
                 专属动作**，不是全局动作。两种格式塞进正文的东西语义不同，
                 见 onAssetPicked。 -->
            <el-tooltip v-if="!readonly && activeResp === 'b' && isBinaryFormat" :content="assetPickHint" placement="top">
              <el-button size="small" link class="ee-code-action" data-testid="tpl-asset-pick-btn" @click="assetPickerVisible = true">
                <el-icon><Picture /></el-icon>
              </el-button>
            </el-tooltip>
            <!-- ⚠️ 资源格式下格式化无意义（body 是 asset:<id>，
                 按 JSON/XML 去美化只会破坏它），所以禁用并说明原因。
                 tooltip 的 content 用动态绑定，否则禁用时用户看到的是
                 一个「为什么点不动」但没解释的灰按钮。 -->
            <el-tooltip v-if="!readonly && activeResp === 'b'" :content="isBinaryFormat ? BINARY_FORMAT_HINT : '格式化'" placement="top">
              <span class="ee-code-action-wrap">
                <el-button size="small" link class="ee-code-action" :disabled="isBinaryFormat" @click="onFormatBody()">
                  <el-icon><brush /></el-icon>
                </el-button>
              </span>
            </el-tooltip>
            <el-tooltip v-if="activeResp === 'b'" content="复制模板全文" placement="top">
              <el-button size="small" link class="ee-code-action" data-testid="tpl-copy-btn" @click="onCopyTemplate">
                <el-icon><document-copy /></el-icon>
              </el-button>
            </el-tooltip>
            <el-tooltip v-if="activeResp === 'b'" content="放大：大窗口编辑模板" placement="top">
              <el-button size="small" link class="ee-code-action" data-testid="tpl-expand-btn" @click="expandVisible = true">
                <el-icon><full-screen /></el-icon>
              </el-button>
            </el-tooltip>
            <el-tooltip v-if="activeResp === 'b'" content="自动换行：开/关（状态自动记忆）" placement="top">
              <el-button
                size="small" link class="ee-code-action" :class="{ 'is-wrap-on': wrapOn }"
                data-testid="tpl-wrap-btn" :aria-pressed="wrapOn ? 'true' : 'false'" @click="toggleWrap"
              >
                <span class="wrap-glyph" aria-hidden="true">⏎</span>
              </el-button>
            </el-tooltip>
          </template>
          <template #editor>
            <!-- 响应头页签：内容与响应体在**同一张卡**内切换 -->
            <div
              v-show="activeResp === 'h'" id="ee-resp-pane-h" role="tabpanel"
              aria-labelledby="ee-resp-tab-h"
            >
              <div class="ee-card-title ee-card-title--in-card">
                响应头
                <span class="ee-card-hint">附加在该响应模板上的 HTTP 头</span>
                <help-icon tip="查看手册：响应头" anchor="response-headers" />
              </div>
              <kv-editor label="" :model-value="(form.response_headers as any) || {}" :readonly="readonly" :vars-enabled="true" :interface-vars="captureVarNames" :interface-var-sources="interfaceVarSources" :global-var-sources="globalVarSources" :request-ctx="requestCtx" :project-id="props.projectId || 0" :locked-keys="isBinaryFormat ? CONTENT_TYPE_LOCK : []" :locked-hint="CONTENT_TYPE_LOCK_HINT" @update:model-value="form.response_headers = $event" />
            </div>
            <div
              v-show="activeResp === 'b'" id="ee-resp-pane-b" role="tabpanel"
              aria-labelledby="ee-resp-tab-b"
            >
            <!-- 原先这里有两条只服务 base64 的东西，2026-10-09 随「图片」格式一起下线：
                 1) 折叠条（摘要 + 展开/收起）：它存在的唯一理由是 2MB base64 正文
                    把 Monaco 拖卡（规格 §8）。正文只剩 `asset:<id>` 十来个字符后，
                    没有要折的东西，留着只是让资源格式比 JSON 多一道无用开关。
                 2) 编辑器上那道 `v-if="!isBinaryFormat || base64Expanded"`：
                    同样只为「折叠时不挂载 Monaco」，折叠条一撤就该去掉 ——
                    否则资源格式下编辑器默认不挂载，进来是一片空白。
                 现在与 JSON 一样：编辑器始终可编辑，不挂载判断一律取消。 -->
            <!-- 只在**形态确实不对**时说一句。它不是用法说明（用法归手册，入口是
                 actions 那排的 ?），而是「你眼前这个值有问题」—— 没有它，切到资源
                 格式后正文空白与「坏了」无法区分，实测就是被报成「点击没反应」的。
                 正文合法时返回空串，不占地方。 -->
            <p v-if="binaryShapeWarning" class="tpl-b64-warn" data-testid="tpl-b64-warn">
              <el-icon><warning /></el-icon>{{ binaryShapeWarning }}
            </p>
            <template-editor ref="editorRef" :model-value="form.response_body || ''" class="tpl-monaco" :project-id="props.projectId || 0" :capture-vars="captureVarNames" :readonly="readonly" @update:model-value="onResponseBodyChange" />
            </div>
          </template>

          <!-- 内嵌预览：各分支整体搬入 preview slot；空模板不传 slot（RULING-1），
               卡内 v-if="$slots.preview" 整块不渲染；校验面板删除，问题只经 markers + 此处错误展示 -->
          <!-- ⚠️ 资源格式走**另一个分支**：slot 的 v-if 必须包含 isBinaryFormat，
               否则「正文为空的新建 asset 模板」整块预览区都不渲染，
               用户永远看不到「保存后可预览」这条提示 —— 而那正是他此刻最需要知道的事。
               预览卡自己内部处理空/未保存/加载中/错误各种形态。 -->
          <template v-if="activeResp === 'b' && (hasPreviewBody || isBinaryFormat)" #preview>
            <div v-if="isBinaryFormat" class="preview-output">
              <image-preview-card
                :project-id="props.projectId || 0"
                :example-id="form.id ?? null"
                :dirty="hasUnsavedChanges()"
                :alt="`响应预览 #${form.id}`"
              />
            </div>
            <div v-else class="preview-output">
              <body-preview-box v-if="preview?.ok && responseFormat === 'json'" :text="preview.output || ''" format="json" />
              <body-preview-box v-else-if="preview?.ok && responseFormat === 'xml'" :text="preview.output || ''" format="xml" />
              <body-preview-box v-else-if="preview?.ok && responseFormat === 'html'" :text="preview.output || ''" format="xml">
                <template #head>
                  <span class="preview-html-label">源码</span>
                  <button type="button" class="preview-html-open" @click="openPreviewNewWindow">预览</button>
                </template>
              </body-preview-box>
              <body-preview-box v-else-if="preview?.ok" :text="preview.output || ''" format="text" />
              <div v-else-if="preview?.error" class="preview-error">
                <el-alert type="error" :closable="false" show-icon>
                  <template #title>{{ preview!.error!.message }}</template>
                  <p v-if="preview!.error!.path" class="err-path">位置：{{ preview!.error!.path }}</p>
                </el-alert>
              </div>
              <div v-else class="preview-empty">预览加载中…</div>
              <!-- F4：warning 级校验文本出口（琥珀色小字；error 行沿用上方 inline 红字，两者可共存）。
                   放分支之外：preview ok 但 validate 有 warning 时同样需要出口。 -->
              <!-- 被抑制的「模板文本不是合法 JSON」误报：给一个文本出口，
                   否则用户完全不知道原始文本其实不是合法 JSON（审计建议 3）。 -->
              <p v-if="suppressedParseCount > 0" class="preview-suppressed" data-testid="preview-suppressed-hint">
                原始文本不是合法 JSON（含引号外的 <code>${…}</code>），已按 JSON 正常渲染。
              </p>
              <ul v-if="warningIssues.length" class="preview-warns" aria-label="校验提醒">
                <li v-for="(w, idx) in warningIssues" :key="`${w.code}-${idx}`">
                  <span v-if="w.line" class="warn-loc">第 {{ w.line }} 行</span>
                  <span class="warn-msg">{{ w.message }}</span>
                  <span v-if="w.path" class="warn-path">@ {{ w.path }}</span>
                </li>
              </ul>
            </div>
          </template>

          <!-- 预览标题行右侧的放大按钮（图标）：不随预览内容滚动 -->
          <template v-if="activeResp === 'b'" #preview-actions>
            <el-tooltip :content="previewZoomed ? '收起放大' : '放大预览'" placement="top">
              <!-- 用 el-button link + .ee-code-action，与卡片头部那排图标完全同款；
                   裸 <button> 会带上浏览器默认的 2px 边框和灰底（实测 rgb(239,239,239)）。 -->
              <el-button
                ref="previewZoomBtnRef"
                size="small" link class="ee-code-action"
                :aria-label="previewZoomed ? '收起放大预览' : '放大预览'"
                @click="previewZoomed = !previewZoomed"
              >
                <el-icon><full-screen /></el-icon>
              </el-button>
            </el-tooltip>
          </template>
        </code-template-card>

        <!-- 放大后的预览：独立浮层（标题栏 + 内容），与编辑器的「放大编辑」同形 -->
        <!-- 遮罩：点空白处关闭（用户反馈"不能点击旁边关闭"） -->
        <div v-if="previewZoomed" class="preview-modal-mask" @click.self="previewZoomed = false">
        <div class="preview-modal" role="dialog" aria-modal="true" aria-label="实时预览（放大）" tabindex="-1" ref="previewModalRef" @click.stop>
          <div class="preview-modal__head">
            <span>实时预览</span>
            <button
              type="button" class="preview-modal__close"
              title="关闭（Esc）" aria-label="关闭预览（Esc）"
              data-testid="preview-modal-close" @click="previewZoomed = false"
            >
              <el-icon><close /></el-icon>
            </button>
          </div>
          <div class="preview-modal__body">
            <div v-if="isBinaryFormat" class="preview-output">
              <image-preview-card
                :project-id="props.projectId || 0" :example-id="form.id ?? null"
                :dirty="hasUnsavedChanges()" :alt="`响应预览 #${form.id}`"
              />
            </div>
            <div v-else class="preview-output">
              <body-preview-box v-if="preview?.ok && responseFormat === 'json'" :text="preview.output || ''" format="json" />
              <body-preview-box v-else-if="preview?.ok && responseFormat === 'xml'" :text="preview.output || ''" format="xml" />
              <body-preview-box v-else-if="preview?.ok && responseFormat === 'html'" :text="preview.output || ''" format="xml">
                <template #head>
                  <span class="preview-html-label">源码</span>
                  <button type="button" class="preview-html-open" @click="openPreviewNewWindow">预览</button>
                </template>
              </body-preview-box>
              <body-preview-box v-else-if="preview?.ok" :text="preview.output || ''" format="text" />
              <div v-else-if="preview?.error" class="preview-error">
                <el-alert type="error" :closable="false" show-icon>
                  <template #title>{{ preview!.error!.message }}</template>
                </el-alert>
              </div>
              <div v-else class="preview-empty">预览加载中…</div>
            </div>
          </div>
        </div>
        </div>
        <!-- 放大编辑：第二个 TemplateEditor 经同一 update 链与卡内编辑器双向实时同步。
             F5：去掉 append-to-body 让弹层留在本组件 DOM 内，本文件 scoped 样式才能
             命中弹层 chrome（teleport 到 body 后 scoped 后代选择器无锚点）；定位仍是
             fixed 全屏遮罩，视觉与交互不变。 -->
        <!-- 与「实时预览放大」同一口径：88vw × 84vh，点遮罩/✕ 都能关 -->
        <el-dialog
          v-model="expandVisible" title="响应模板（放大编辑）" width="88%" top="8vh"
          destroy-on-close class="ee-expand-dark" @opened="onExpandOpened"
        >
          <!-- 放大框里的工具条：格式化 / 自动换行。
               与卡内那排图标同一套动作（onFormatBody / toggleWrap），
               原来放大后这两件事就做不了了。 -->
          <div class="ee-expand-bar">
            <el-tooltip v-if="!readonly" :content="isBinaryFormat ? BINARY_FORMAT_HINT : '格式化'" placement="top">
              <el-button
                size="small" link class="ee-code-action" data-testid="tpl-expand-format-btn"
                :disabled="isBinaryFormat" @click="onFormatBody()"
              >
                <el-icon><brush /></el-icon>
              </el-button>
            </el-tooltip>
            <el-tooltip content="自动换行：开/关（状态自动记忆）" placement="top">
              <el-button
                size="small" link class="ee-code-action" :class="{ 'is-wrap-on': wrapOn }"
                data-testid="tpl-expand-wrap-btn" :aria-pressed="wrapOn ? 'true' : 'false'" @click="toggleWrap"
              >
                <span class="wrap-glyph" aria-hidden="true">⏎</span>
              </el-button>
            </el-tooltip>
          </div>
          <template-editor ref="expandEditorRef" :model-value="form.response_body || ''" :project-id="props.projectId || 0" :capture-vars="captureVarNames" :readonly="readonly" @update:model-value="onResponseBodyChange" />
        </el-dialog>
          </el-tab-pane>
          <el-tab-pane name="pre" :lazy="true">
            <template #label>
              <span>前置步骤({{ (props.apiPreSteps || []).length }})</span>
            </template>
        <ApiStepsPane kind="pre" :steps="props.apiPreSteps" :bank-ops="bankOps" :can-edit="!readonly"
          :results="stepTestResults.pre" :testing-step-idx="testingStepIdx.pre"
          @manage-bank="openBank" @edit-op="onEditStepOp" @test-step="(opId: number, i: number) => onTestStep('pre', opId, i)" />
          </el-tab-pane>
          <el-tab-pane name="post" :lazy="true">
            <template #label>
              <span>后置步骤({{ (props.apiPostSteps || []).length }})</span>
            </template>
        <ApiStepsPane kind="post" :steps="props.apiPostSteps" :bank-ops="bankOps" :can-edit="!readonly"
          :results="stepTestResults.post" :testing-step-idx="testingStepIdx.post"
          @manage-bank="openBank" @edit-op="onEditStepOp" @test-step="(opId: number, i: number) => onTestStep('post', opId, i)" />
          </el-tab-pane>
          <el-tab-pane name="fault" :lazy="true">
            <template #label>
              <span>场景/故障</span>
            </template>
            <section class="ee-card ee-card-dark">
              <div class="ee-card-head">
                <div class="ee-card-title-row">
                  <span class="ee-card-title-text">场景与故障注入</span>
                </div>
              </div>
              <div class="scenario-pane">
                <div class="scenario-row">
                  <span class="scenario-label">场景</span>
                  <el-input
                    v-model="form.scenario"
                    :disabled="readonly"
                    maxlength="50"
                    clearable
                    placeholder="留空 = 默认场景"
                    style="max-width: 260px"
                  />
                  <span class="scenario-hint">
                    请求头 X-Mock-Scenario（项目可配）或 query __scenario 命中；未命中回退默认模板。
                  </span>
                </div>
                <div class="scenario-row">
                  <span class="scenario-label">故障</span>
                  <el-select
                    v-model="form.fault_type"
                    :disabled="readonly"
                    style="width: 150px"
                    @change="onFaultTypeChange"
                  >
                    <el-option label="不注入" value="none" />
                    <el-option label="错误响应" value="error" />
                    <el-option label="超时" value="timeout" />
                    <el-option label="连接中断" value="abort" />
                    <el-option label="畸形 JSON" value="malformed" />
                  </el-select>
                  <template v-if="form.fault_type !== 'none'">
                    <span class="scenario-label">触发概率</span>
                    <el-input-number
                      v-model="faultConfig.error_rate"
                      :disabled="readonly"
                      :min="0"
                      :max="100"
                      :step="10"
                      size="small"
                      controls-position="right"
                      style="width: 110px"
                    />
                    <span class="scenario-hint">%</span>
                  </template>
                </div>
                <div v-if="form.fault_type === 'error'" class="scenario-row">
                  <span class="scenario-label">状态码</span>
                  <el-input-number
                    v-model="faultConfig.status_code"
                    :disabled="readonly"
                    :min="100"
                    :max="599"
                    size="small"
                    controls-position="right"
                    style="width: 120px"
                  />
                  <span class="scenario-label">响应体</span>
                  <el-input
                    v-model="faultConfig.body"
                    :disabled="readonly"
                    type="textarea"
                    :rows="2"
                    maxlength="10000"
                    placeholder="留空 = 内置 JSON 错误体"
                    style="flex: 1; min-width: 220px"
                  />
                </div>
                <div class="scenario-row">
                  <span class="scenario-label">有状态</span>
                  <span class="scenario-hint">
                    命中后按序原子更新计数器，模板里用 ${state.变量名} 读取；每个模板最多 10 条。
                  </span>
                </div>
                <div
                  v-for="(op, idx) in stateOps"
                  :key="idx"
                  class="scenario-row state-row"
                >
                  <el-input
                    v-model="op.name"
                    :disabled="readonly"
                    maxlength="64"
                    placeholder="变量名，如 n"
                    style="width: 180px"
                  />
                  <el-select v-model="op.op" :disabled="readonly" style="width: 90px">
                    <el-option label="累加" value="inc" />
                    <el-option label="设为" value="set" />
                  </el-select>
                  <el-input-number
                    v-model="op.value"
                    :disabled="readonly"
                    :min="-1000000000"
                    :max="1000000000"
                    size="small"
                    controls-position="right"
                    style="width: 150px"
                  />
                  <el-button
                    v-if="!readonly"
                    :icon="Delete"
                    link
                    type="danger"
                    @click="removeStateOp(idx)"
                  />
                </div>
                <el-button
                  v-if="!readonly && stateOps.length < 10"
                  :icon="Plus"
                  size="small"
                  @click="addStateOp"
                >
                  添加计数器
                </el-button>
              </div>
            </section>
          </el-tab-pane>
          <el-tab-pane name="assert" :lazy="true">
            <template #label>
              <span>断言({{ assertions.length }})</span>
            </template>
            <section class="ee-card ee-card-dark">
              <div class="ee-card-head">
                <div class="ee-card-title-row">
                  <span class="ee-card-title-text">契约校验断言</span>
                </div>
              </div>
              <div class="scenario-pane">
                <div class="scenario-row">
                  <span class="scenario-hint">
                    status/header/body 三类，最多 20 条；body.path 支持 $.a.b[0]。用 CLI verify 或 POST /verify 批量跑。
                  </span>
                </div>
                <div v-for="(a, idx) in assertions" :key="idx" class="scenario-row assert-row">
                  <el-select v-model="a.source" :disabled="readonly" style="width: 100px">
                    <el-option label="状态码" value="status" />
                    <el-option label="响应头" value="header" />
                    <el-option label="响应体" value="body" />
                  </el-select>
                  <el-input
                    v-if="a.source !== 'status'"
                    v-model="a.path"
                    :disabled="readonly"
                    maxlength="200"
                    placeholder="$.data.id 或响应头名"
                    style="width: 200px"
                  />
                  <el-select v-model="a.op" :disabled="readonly" style="width: 110px">
                    <el-option label="等于" value="eq" />
                    <el-option label="包含" value="contains" />
                    <el-option label="正则" value="regex" />
                    <el-option label="存在" value="exists" />
                  </el-select>
                  <el-input
                    v-if="a.op !== 'exists'"
                    v-model="a.expected"
                    :disabled="readonly"
                    maxlength="500"
                    placeholder="期望值"
                    style="width: 180px"
                  />
                  <el-button
                    v-if="!readonly"
                    :icon="Delete"
                    link
                    type="danger"
                    @click="removeAssertion(idx)"
                  />
                </div>
                <el-button
                  v-if="!readonly && assertions.length < 20"
                  :icon="Plus"
                  size="small"
                  @click="addAssertion"
                >
                  添加断言
                </el-button>
              </div>
            </section>
          </el-tab-pane>
        </el-tabs>
      </section>
    </div>

    <el-dialog v-model="diffVisible" :title="`版本对比 v${diffBase} → v${diffTarget}`" width="820px" append-to-body>
      <el-table :data="diffRows" size="small" v-loading="diffLoading" max-height="460">
        <el-table-column prop="field" label="字段" width="180" />
        <el-table-column :label="`v${diffBase}`" min-width="280">
          <template #default="{ row }"><pre class="diff-cell">{{ prettyDiff(row.base) }}</pre></template>
        </el-table-column>
        <el-table-column :label="`v${diffTarget}`" min-width="280">
          <template #default="{ row }"><pre class="diff-cell">{{ prettyDiff(row.target) }}</pre></template>
        </el-table-column>
      </el-table>
      <el-empty v-if="!diffLoading && !diffRows.length" description="两个版本没有差异" :image-size="64" />
    </el-dialog>

    <el-drawer v-model="commentsVisible" title="模板评论" size="420px" append-to-body>
      <div v-loading="commentsLoading" class="cmt-list">
        <div v-for="c in comments" :key="c.id" class="cmt-item">
          <div class="cmt-head">
            <span class="cmt-user">{{ c.username || '已注销用户' }}</span>
            <span class="cmt-time">{{ formatTime(c.created_at) }}</span>
            <el-button v-if="c.can_delete" link type="danger" size="small" @click="removeComment(c.id)">删除</el-button>
          </div>
          <div class="cmt-body">{{ c.body }}</div>
        </div>
        <el-empty v-if="!commentsLoading && !comments.length" description="还没有评论" :image-size="64" />
      </div>
      <div class="cmt-editor">
        <el-input v-model="commentDraft" type="textarea" :rows="3" maxlength="4000"
          show-word-limit placeholder="写下修改建议、边界值或验收结论…" />
        <el-button type="primary" size="small" :loading="commentPosting" :disabled="!commentDraft.trim()" @click="postComment">
          发表评论
        </el-button>
      </div>
    </el-drawer>

    <function-library
      v-model:visible="functionVisible"
      :request-ctx="requestCtx"
      :project-id="props.projectId"
      :api-id="props.modelValue?.api_id"
      @insert="onInsertSnippet"
      @closed="focusTplEditor"
    />
    <!-- 资源选择器：选中往 body 写 asset:<id>。挂在本组件内（不 teleport），
         与放大编辑抽屉同理由：teleport 到 body 后 scoped 样式打不中。 -->
    <asset-picker
      v-model="assetPickerVisible"
      :project-id="props.projectId || 0"
      @pick="onAssetPicked"
    />
    <el-dialog
      v-model="versionsVisible"
      title="历史版本（保留最近 50 版）"
      width="760px"
      append-to-body
    >
      <template v-if="!versionDetail">
        <!-- 列宽合计 672px < 弹窗可用宽 760-22*2=716px：留 44px 余量，
           否则表格横向溢出、底部出滚动条。也不加 fixed="right"，
           不溢出时固定列只会在「操作」左侧多一道阴影竖线 -->
      <el-table :data="versions" size="small" v-loading="versionsLoading" max-height="420">
          <el-table-column prop="version_no" label="版本" width="68">
            <template #default="{ row }">
              <el-tag size="small" :type="row.version_no === versions[0]?.version_no ? 'success' : 'info'">
                v{{ row.version_no }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="来源" width="88">
            <template #default="{ row }">
              <el-tag size="small" :type="sourceTagType(row.source)">{{ sourceLabel(row.source) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="created_by_name" label="操作人" width="92" />
          <el-table-column label="时间" width="150">
            <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
          </el-table-column>
          <el-table-column prop="status_code" label="状态码" width="68" />
          <el-table-column prop="body_chars" label="正文字符" width="74" />
          <el-table-column label="操作" width="160">
            <template #default="{ row }">
              <el-button link size="small" type="primary" @click="viewVersion(row.version_no)">查看</el-button>
              <el-button v-if="hasPrevVersion(row.version_no)" link size="small" @click="openDiff(row.version_no - 1, row.version_no)">对比</el-button>
              <el-button v-if="!readonly" link size="small" type="warning" @click="onRollback(row.version_no)">回滚</el-button>
            </template>
          </el-table-column>
        </el-table>
        <div class="ver-hint">回滚即保存并记版本，可再次回滚</div>
      </template>
      <template v-else>
        <div class="ver-detail-head">
          <el-button link size="small" @click="versionDetail = null">← 返回列表</el-button>
          <span class="ver-detail-title">
            v{{ versionDetail.version_no }} · {{ sourceLabel(versionDetail.source) }} ·
            {{ formatTime(versionDetail.created_at) }} · {{ versionDetail.created_by_name || '-' }}
          </span>
        </div>
        <div class="ver-detail-meta">
          <el-tag size="small">状态码 {{ versionDetail.snapshot.status_code ?? '-' }}</el-tag>
          <el-tag v-if="versionDetail.snapshot.response_format" size="small" type="success">
            {{ versionDetail.snapshot.response_format }}
          </el-tag>
          <span class="ver-name">{{ versionDetail.snapshot.name }}</span>
        </div>
        <body-preview-box :text="prettyBody(versionDetail.snapshot.response_body)"
          format="auto" max-height="360px" />
      </template>
    </el-dialog>
    <!-- AI 覆盖前的并排对比：与响应预览同一套行号树 -->
    <el-dialog
      v-model="aiCompareVisible"
      title="应用前确认"
      width="720px"
      append-to-body
      @close="resolveAiCompare(false)"
    >
      <template v-if="aiCompare">
        <p class="ai-compare-hint">
          当前模板 {{ countLines(aiCompare.old) }} 行 → AI 生成 {{ countLines(aiCompare.gen) }} 行，确认覆盖？
        </p>
        <div class="ai-compare-pair">
          <div class="ai-compare-col">
            <div class="ai-compare-label">当前模板</div>
            <body-preview-box :text="cutForCompare(aiCompare.old)" format="auto" />
          </div>
          <div class="ai-compare-col">
            <div class="ai-compare-label">AI 生成</div>
            <body-preview-box :text="cutForCompare(aiCompare.gen)" format="auto" />
          </div>
        </div>
      </template>
      <template #footer>
        <el-button @click="resolveAiCompare(false)">取消</el-button>
        <el-button type="primary" @click="resolveAiCompare(true)">确认覆盖</el-button>
      </template>
    </el-dialog>
    <try-runner
      v-model:visible="tryVisible"
      v-model:request-ctx="requestCtx"
      :mock-base-url="props.mockBaseUrl || ''"
      :api-path="props.apiPath || '/'"
      :api-match-type="props.apiMatchType"
      :example-id="form.id ?? null"
      :risks="tryRisks"
      :project-id="props.projectId || 0"
      @update:request-ctx="schedulePreview"
      @refill="refillTryCtx"
      @sent="schedulePreview"
    />
    <!-- 常驻挂载（不用 v-if）：生成中关闭抽屉后组件状态与请求保留，
         重开可继续看到生成占位与任务栏（2026-08-31 用户需求） -->
    <ai-assist-drawer
      v-model:visible="aiVisible"
      :readonly="readonly"
      :project-id="props.projectId || 0"
      :mode="responseFormat === 'json' ? 'json' : 'text'"
      :current-template="form.response_body || ''"
      :capture-vars="globalCaptureVarNames"
      :interface-capture-vars="captureVarNames"
      :api-id="props.modelValue?.api_id"
      @apply="onAiApply"
      @goto-bank="onGotoProjectAiSettings"
      @busy-change="aiRunning = $event"
    />
    <data-bank-drawer
      v-if="bankVisible"
      v-model:visible="bankVisible"
      :readonly="readonly"
      :project-id="props.projectId || 0"
      :api-id="props.modelValue?.api_id"
      @changed="onBankChanged"
    />
    <!-- 步骤行 ✏️ 专用：只开操作编辑弹窗，不连带开抽屉（2026-09-29 用户要求）。
         常驻挂载，不用 v-if —— 弹窗内部要按打开动作拉数据源/重置表单，v-if 会让
         每次开关都重建组件。与抽屉里的弹窗是同一个组件（BankOpDialog）。 -->
    <bank-op-dialog
      v-model="bankOpDialogVisible"
      :project-id="props.projectId || 0"
      :readonly="readonly"
      :op="bankOpEditing"
      :api-id="props.modelValue?.api_id"
      @saved="loadBankOps"
    />
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, toRaw, watch, inject, nextTick } from 'vue'
// ⚠️ 图标必须逐个 import：本仓没有 `app.component()` 全局注册图标（main.ts 只装
// ElementPlus 本体），模板里写一个没 import 的标签（如曾经的 `<close />`）Vue 只会
// 打一条 resolveComponent 警告并**渲染成空**——按钮还在 DOM 里但 0 宽 0 高，
// 用户看到的就是"浮层没有关闭按钮"（2026-10-22 用户反馈的实拍故障）。
import { Brush, ChatDotRound, ChatLineSquare, CircleCheck, Clock, Close, Cpu, Delete, DocumentCopy, FullScreen, MagicStick, Picture, Plus, Promotion, QuestionFilled, Timer, Warning} from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

import { verifyExamples } from '@/api/verify'
import { createComment, deleteComment, listComments, type ProjectComment } from '@/api/comments'
import { diffExampleVersions, type ExampleVersionDiff } from '@/api/examples'
import {
  updateExample,
  listExampleVersions,
  getExampleVersion,
  rollbackExample,
  type ApiExample,
  type ExampleVersionMeta,
  type ExampleVersionDetail,
} from '@/api/examples'
import {
  MAX_PAGE_SIZE,
  aiStatus,
  listOperations,
  runOperation,
  type BankOperation,
} from '@/api/bank'
import {
  previewTemplate,
  validateTemplate,
  type PreviewResult,
  type RequestCtx,
  type ValidateIssue,
} from '@/api/template'
import FunctionLibrary from './FunctionLibrary.vue'
import TryRunner from './TryRunner.vue'
import { fetchAssetBlob, formatBytes, listAssets, type Asset } from '@/api/assets'
import { smartFillCtx } from '@/utils/smartRequest'
import { readTasks, readUnread, checkTaskSilent, notifyCountOf } from '@/utils/aiNotify'
import { filterMarkersForDisplay } from '@/utils/previewMarkers'
import { formatTime } from '@/utils/datetime'
import { confirmAction } from '@/utils/confirm'
// 裸数字判定：与 BankOpDialog、放大窗（CodeExpandDialog）共用一份 ——
// 三处的 parse→stringify 都曾被 20 位以上整数换成科学计数法（2026-10-12 实测）。
import { isBareNumber } from '@/utils/codeFormat'
// 保精度的 JSON 美化（纯文本扫描，数字字面量原样复制）
import { prettyJsonLossless } from '@/utils/jsonPretty'
import {
  formatXml,
} from '@/utils/highlight'
import KvEditor from './KvEditor.vue'
import MatchCondRow from './MatchCondRow.vue'
import { type MatchCond as MatchCondition } from '@/utils/matchOps'
import VarInput from './VarInput.vue'
import TemplateEditor from './TemplateEditor.vue'
import CodeTemplateCard from './CodeTemplateCard.vue'
import ApiStepsPane from './ApiStepsPane.vue'
import {
  binaryShapeWarningFor,

  CONTENT_TYPE_LOCK,
  isPreviewableImageMime,
  isReverseUnmappableFormat,
  RESP_FORMAT_TO_CT,
  resolveFormatOnLoad,
} from '@/utils/assetLibrary'
import { approveOperationRun } from '@/utils/bankWriteGuard'
import { buildStepTestFailure, buildStepTestResult, type StepTestResult } from '@/utils/stepTestFormat'
import type { ApiStep, MatchType } from '@/api/apis'
import { copyToClipboard } from '@/utils/clipboard'
import HelpIcon from '@/components/common/HelpIcon.vue'
import BodyPreviewBox from '@/components/common/BodyPreviewBox.vue'
import ImagePreviewCard from '@/components/common/ImagePreviewCard.vue'
import AssetPicker from './AssetPicker.vue'
import SnippetMenu from './SnippetMenu.vue'
import AiAssistDrawer from './AiAssistDrawer.vue'
import DataBankDrawer from './DataBankDrawer.vue'
import BankOpDialog from './BankOpDialog.vue'

/**
 * 由 WorkbenchView provide 的手册打开器。
 * 传入 heading id 可定位到手册相应小节；传空则打开首页。
 */
const openManual = inject<(anchor?: string) => void>('openManual', () => {})

const props = defineProps<{
  modelValue: ApiExample
  /** 所属项目 id：数据银行（前置步骤/AI 助手）按项目拉取操作资产 */
  projectId?: number
  /** Mock 端点的基础 URL（origin + project.base_path），用于试一试抽屉
   *  里"测试发送"按钮拼出完整 URL；试一试里的模拟 path 拼在它后面。 */
  mockBaseUrl?: string
  /** 当前 API 的 path（如 /test），试一试打开时填进模拟上下文的 path 默认值 */
  apiPath?: string
  /** 当前 API 的匹配方式：试一试的 path_params 回显只在 template 路由才推导 */
  apiMatchType?: MatchType
  /** 当前 API 的 method（GET/POST/...），试一试打开时对齐模拟请求方式 */
  apiMethod?: string
  /** 只读（公开项目访客）：表单禁用 + 隐藏写操作按钮，试一试/AI 生成等照常用 */
  readonly?: boolean
  /** 接口级前后置步骤（ApiDetailView 透传，与 form.pre_steps/post_steps 同引用，原地编辑） */
  apiPreSteps?: ApiStep[] | null
  apiPostSteps?: ApiStep[] | null
}>()
const emit = defineEmits<{
  (e: 'saved', value: ApiExample): void
}>()

/**
 * form：本编辑器维护的可写副本。
 * 对于老数据（没有 delay_strategy）按业务规则补默认：
 *   - response_delay > 0  →  fixed（沿用原延迟值）
 *   - response_delay = 0  →  none
 * 这样老数据进入编辑器时延迟下拉始终有值，UI 不出现空白选项。
 */
const _initial = { ...props.modelValue }
if (!_initial.delay_strategy) {
  // 老数据没填策略：靠 response_delay 反推
  _initial.delay_strategy = (_initial.response_delay || 0) > 0 ? 'fixed' : 'none'
  if (_initial.delay_strategy === 'fixed' && _initial.delay_min == null) {
    _initial.delay_min = _initial.response_delay || 0
  }
}
// 归并已废弃的策略到 random_range，避免 UI 下拉显示空白
if ((_initial.delay_strategy as string) === 'random_max') {
  _initial.delay_strategy = 'random_range'
  _initial.delay_min = 0
}
if ((_initial.delay_strategy as string) === 'weak_network') {
  _initial.delay_strategy = 'random_range'
  if (_initial.delay_min == null) _initial.delay_min = 800
  if (_initial.delay_max == null) _initial.delay_max = 3000
}
if (!_initial.fault_type) _initial.fault_type = 'none'
if (!_initial.fault_config || typeof _initial.fault_config !== 'object') _initial.fault_config = {}
if (!Array.isArray(_initial.state_ops)) _initial.state_ops = []
if (!Array.isArray(_initial.assertions)) _initial.assertions = []
const form = reactive<ApiExample>(_initial)
const faultConfig = computed(() => {
  if (!form.fault_config || typeof form.fault_config !== 'object') form.fault_config = {}
  return form.fault_config
})
const stateOps = computed(() => form.state_ops || [])
const assertions = computed(() => form.assertions || [])
const verifying = ref(false)
async function onVerify() {
  if (!props.projectId) {
    ElMessage.info('缺少项目上下文')
    return
  }
  if (!form.id) {
    ElMessage.info('先保存模板再校验')
    return
  }
  if (!assertions.value.length) {
    ElMessage.info('这个模板还没有断言')
    return
  }
  verifying.value = true
  try {
    const res = await verifyExamples(props.projectId, [form.id])
    const item = res.results[0]
    if (res.failed === 0 && item?.passed) {
      ElMessage.success(`校验通过（${item.assertions.length} 条断言）`)
    } else {
      const first = item?.assertions.find(a => !a.passed)
      ElMessage.error(first?.message || item?.error || '校验失败')
    }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '校验请求失败')
  } finally {
    verifying.value = false
  }
}
function addAssertion() {
  if (!form.assertions) form.assertions = []
  if (form.assertions.length >= 20) return
  form.assertions.push({ source: 'status', path: '', op: 'eq', expected: 200 })
}
function removeAssertion(idx: number) {
  form.assertions?.splice(idx, 1)
}
function addStateOp() {
  if (!form.state_ops) form.state_ops = []
  if (form.state_ops.length >= 10) return
  form.state_ops.push({ name: '', op: 'inc', value: 1 })
}
function removeStateOp(idx: number) {
  form.state_ops?.splice(idx, 1)
}
function onFaultTypeChange(value: string) {
  if (!form.fault_config) form.fault_config = {}
  if (value === 'none') {
    form.fault_config = {}
    return
  }
  if (form.fault_config.error_rate == null) form.fault_config.error_rate = 100
  if (value === 'error' && form.fault_config.status_code == null) {
    form.fault_config.status_code = 500
  }
}
// 载入时的正文基线：保存前只在“用户真的改过正文”时才静默格式化。
// 不能用长度阈值判断（P2-1）：600KB~1MB 的紧凑 JSON 美化后会膨胀过 1MB，
// 用户只改名字也会被后端判成“改大了”。基线随载入/回滚/保存成功同步。
let loadedBody = _initial.response_body || ''
const saving = ref(false)
const preview = ref<PreviewResult | null>(null)
const issues = ref<ValidateIssue[]>([])
/** F4：warning 级校验问题的文本出口数据源（预览条内琥珀色小字列表） */
const warningIssues = computed(() => (issues.value || []).filter((i) => i.level === 'warning'))
/**
 * 空隐藏（RULING-1）：空模板不传 preview slot，卡内 v-if="$slots.preview"
 * 整块不渲染；有内容即回。禁传空 slot 糊弄。
 */
const hasPreviewBody = computed(() => !!((form.response_body || '').trim()))
/** 预览条收起态（卡内切换，localStorage 按项目隔离记忆） */
const previewCollapsedKey = `simmock:tpl-preview-collapsed:${props.projectId || 0}`
const previewCollapsed = ref(false)
/** 实时预览是否放大（浮层） */
const previewZoomed = ref(false)
/** 浮层本体（tabindex=-1，打开后把焦点收进来）与「放大预览」按钮（关闭后把焦点还回去） */
const previewModalRef = ref<HTMLElement | null>(null)
const previewZoomBtnRef = ref<{ $el?: HTMLElement } | null>(null)

/**
 * 纯函数：给定"可见弹层的 z-index 列表"与浮层基准 z，判断是否有弹层压在浮层**之上**。
 * 抽成纯函数只为可测（真值表见 frontend/scripts/icon-imports.test.mts 的 ①-c 组）。
 */
function anyOverlayAbove(visibleZs: number[], baseZ: number): boolean {
  return visibleZs.some((z) => Number.isFinite(z) && z > baseZ)
}

/**
 * 是否存在"压在实时预览浮层上面"的 Element Plus 弹层（el-dialog / el-drawer /
 * el-message-box）。用于 onKeyDown 决定这次 Esc 要不要礼让。
 *
 * ⚠️ 当前层级下这个判据**恒为 false**，是有意的（别当成"已经修好了"）：
 *   EP 弹层的 z-index 基数是 2000、每次开弹层 +1（node_modules/element-plus/es/
 *   hooks/use-z-index/index.mjs `defaultInitialZIndex = 2e3`），本仓 main.ts 没有
 *   覆盖；而浮层是 3000/3001。所以「放大编辑」dialog 与浮层同开时 dialog 是 2025，
 *   永远在浮层**下面** —— 此时浮层才是最上层，Esc 就该由浮层消费（否则用户按 Esc
 *   会觉得"什么都没发生"，因为 dialog 在遮罩底下关掉了）。
 *   换言之：**「一次 Esc 关两层」在本层级下依然会发生**（EP 自己的 document 级
 *   handler 照样关它那个 dialog），只是被关掉的第二层本来就看不见，净效果可接受；
 *   本判据是为将来把浮层改成走 EP 的 nextZIndex()、或引入更高层弹层时预留的，
 *   那时它才会真正生效。要现在就彻底避免两层同关，只能在 window **capture** 阶段
 *   截住 Esc 并 stopPropagation —— 代价是连 Monaco 等其它 Esc 消费者一起吞掉，
 *   收益不抵成本，故不做。
 *
 * 判据两条缺一不可：
 * ① 该 `.el-overlay` 真的可见 —— EP 关闭态的 overlay 仍留在 DOM 里但 display:none，
 *    零盒子，不能用"存在即开着"；
 * ② 它的 z-index 严格大于浮层遮罩自身的 computed z-index（阈值现取 DOM，CSS 改了
 *    也不会失配；浮层关闭时 ref 为 null → 落到 body → 'auto' → 回退 3000）。
 */
function elDialogLayerAbovePreview(): boolean {
  const maskZ = Number(getComputedStyle(previewModalRef.value?.parentElement ?? document.body).zIndex)
  const base = Number.isFinite(maskZ) ? maskZ : 3000
  const visibleZs = Array.from(document.querySelectorAll<HTMLElement>('.el-overlay'))
    .filter((el) => el.getClientRects().length > 0)
    .map((el) => Number(getComputedStyle(el).zIndex))
  return anyOverlayAbove(visibleZs, base)
}

// 焦点管理：打开时焦点进浮层（读屏与键盘用户才知道上下文变了），关闭时还给放大按钮。
// ⚠️ 已知差距（有意 defer，别当成做完了）：没有 Tab 陷阱 / inert，Tab 仍能走出浮层。
// 严格说"声明 aria-modal 却不 inert"比不声明更容易误导读屏；补 Tab 循环约 15 行，
// 与全站其它弹层（el-dialog 同样无陷阱）一并做更合适，单独给这一个浮层加反而割裂。
// 残留边角：浮层开着时切到「响应头」页签会让放大按钮卸载 → 关闭时 ref 为 null，
// 焦点落回 body（用户点不到那个按钮，概率极低，暂不处理）。
watch(previewZoomed, async (open) => {
  await nextTick()
  if (open) previewModalRef.value?.focus()
  else previewZoomBtnRef.value?.$el?.focus?.()
})
try {
  previewCollapsed.value = localStorage.getItem(previewCollapsedKey) === '1'
} catch { /* 非浏览器环境忽略 */ }
function onTogglePreview() {
  previewCollapsed.value = !previewCollapsed.value
  try {
    localStorage.setItem(previewCollapsedKey, previewCollapsed.value ? '1' : '0')
  } catch { /* 配额异常忽略 */ }
}
/** 放大编辑抽屉开关（抽屉内第二个 TemplateEditor 经同一链双向同步） */
const expandVisible = ref(false)

/**
 * 换行开关（code 头 ⏎ 按钮，切 wordWrap on/off，默认 off）。
 * - 卡内 + 抽屉内两个编辑器同步下发（抽屉编辑器每次打开重建，
 *   经 @opened 补下发；monaco 未就绪时由 TemplateEditor 排队）。
 * - 按项目隔离记 localStorage，重载/切换后保持。
 */
const wrapKey = `simmock:tpl-wrap:${props.projectId || 0}`
const wrapOn = ref(false)
try {
  wrapOn.value = localStorage.getItem(wrapKey) === '1'
} catch { /* 非浏览器环境忽略 */ }
function applyWrap() {
  const opt: { wordWrap: 'on' | 'off' } = { wordWrap: wrapOn.value ? 'on' : 'off' }
  editorRef.value?.updateOptions?.(opt)
  expandEditorRef.value?.updateOptions?.(opt)
}
/** 放大弹窗每次打开：补下发换行设置 + marker（destroy-on-close 会重建实例） */
function onExpandOpened() {
  applyWrap()
  applyMarkersToEditors()
}

function toggleWrap() {
  wrapOn.value = !wrapOn.value
  try {
    localStorage.setItem(wrapKey, wrapOn.value ? '1' : '0')
  } catch { /* 配额异常忽略 */ }
  applyWrap()
}

/** 复制模板全文（空模板给 warning，不 toast 成功误导；空口径对齐 onFormatBody） */
async function onCopyTemplate() {
  const body = form.response_body || ''
  if (!body.trim()) {
    ElMessage.warning('模板为空')
    return
  }
  try {
    await copyToClipboard(body)
    ElMessage.success('已复制模板')
  } catch {
    ElMessage.error('复制失败，请手动复制')
  }
}

/** HTML 页面效果新窗口打开：Blob URL + 用户手势 window.open（不被拦截）；
 * 无预览输出时直接提示；URL 延时释放（新窗口已加载完，10s 足够）。 */
function openPreviewNewWindow() {
  const html = preview.value?.output || ''
  if (!html.trim()) {
    ElMessage.warning('暂无可预览的页面')
    return
  }
  const url = URL.createObjectURL(new Blob([html], { type: 'text/html;charset=utf-8' }))
  // 注意：features 里不能带 noopener——Chrome 对带 noopener 的 open 直接返回 null，
  // 会误判为拦截。改用拿到句柄后手动断开 opener（防模板页脚本反控本页 tabnabbing）。
  const w = window.open(url, '_blank')
  if (!w) {
    URL.revokeObjectURL(url)
    ElMessage.error('新窗口被浏览器拦截，请允许弹出窗口后重试')
    return
  }
  try {
    w.opener = null
  } catch {
    /* 旧内核不支持置空则保持原样，不阻断预览 */
  }
  window.setTimeout(() => URL.revokeObjectURL(url), 10000)
}

const functionVisible = ref(false)
const tryVisible = ref(false)
const aiVisible = ref(false)
/** REQ-051：顶栏 AI 状态灯（绿=已启用，灰=未启用） */
const aiEnabled = ref(false)
/** AI 助手是否正在生成（由抽屉的 busy-change 事件同步） */
const aiRunning = ref(false)
async function loadAiEnabled() {
  if (!props.projectId) return
  try {
    const { data } = await aiStatus(props.projectId)
    aiEnabled.value = !!data.enabled
  } catch {
    aiEnabled.value = false
  }
}
onMounted(loadAiEnabled)

/**
 * 卸载时打断在途预览：组件没了而请求还在跑，会浪费渲染池；迟到响应还会往
 * 已销毁的 ref 写值。定时器同理（原本只 clear 不 abort）。
 */
onBeforeUnmount(() => {
  if (previewTimer) clearTimeout(previewTimer)
  previewAbort?.abort()
  previewAbort = null
})

const bankVisible = ref(false)
const bankOps = ref<BankOperation[]>([])
/** 步骤行 ✏️ 的弹窗状态：待编辑行 + 开关（与抽屉各自独立，互不牵连） */
const bankOpDialogVisible = ref(false)
const bankOpEditing = ref<BankOperation | null>(null)

/** AI 未启用时跳项目设置 AI 配置 tab（新开页，保留当前编辑器状态） */
function onGotoProjectAiSettings() {
  const pid = props.projectId || 0
  if (pid) window.open(`/projects/${pid}?tab=ai`, '_blank')
}

/** REQ-017：试发送外呼风险项（模板级前置 + 接口级前后置 + 模板 http_ 外呼函数） */
const tryRisks = computed<string[]>(() => {
  const risks: string[] = []
  const nSteps = (form.pre_steps || []).length
    + (props.apiPreSteps || []).length + (props.apiPostSteps || []).length
  if (nSteps > 0) risks.push(`含 ${nSteps} 个前后置步骤（查库/外呼将真实执行）`)
  if (/\bhttp_(get|post)\s*\(/.test(form.response_body || '')) {
    risks.push('模板调用 http_ 函数（真实外部请求）')
  }
  return risks
})

/** 单步超时已下沉到 ApiStepsPane 的行内输入（每步独立），此处不重复计算 */
/** 当前接口引用到的操作会捕获的**接口级**变量名（供模板补全 + AI 助手本地试运行用样例值）。
 *
 * ⚠️ 按 scope 拆（2026-10-14）：只收 `scope !== 'global'` 的规则（缺省即 interface）。
 * 混进 global 规则会让 `${vars.interface.` 联想出/回显成本该用 `vars.global.` 引用的
 * 名字 —— 用户照着补全写下的模板，后端渲染时是「接口级未定义」，而界面上一点提示都没有。
 */
const captureVarNames = computed(() => {
  const ids = [...(form.pre_steps || []), ...(props.apiPreSteps || []), ...(props.apiPostSteps || [])].map((s) => s.op_id)
  const names: string[] = []
  for (const op of bankOps.value) {
    if (ids.includes(op.id)) {
      for (const r of op.capture_rules || []) {
        if (r.scope !== 'global') names.push(r.var)
      }
    }
  }
  return names
})
/** 抽屉「全局变量示例值」用的**项目级**名单：只收 `scope === 'global'` 的规则。
 *
 * ⚠️ 为什么不复用 captureVarNames（2026-10-14 复审 Critical）：抽屉对 `capture-vars`
 * 的语义是**全局级** —— `AiAssistDrawer.vue` 的全局区块标题写着「喂 `${vars.global.变量名}`」，
 * 它写进 `sample_vars.global` 那一键（Task 7 起 payload 是双键，接口级那份另走
 * `interface-capture-vars` → `sample_vars.interface`）。把只含接口级的名单喂进去有两个后果：
 *   ① 名字 100% 错位（接口级变量名被当成项目级变量发出去）；
 *   ② 若某操作**只**捕获 global 变量（典型：登录 op 把 token 写回全局），
 *      `captureVars.length === 0` → 整个区块 `v-if` 不渲染，用户无从提供样例值。
 * 与 captureVarNames 同一套 ids 过滤（"当前接口引用到的操作"），只是 scope 相反。
 */
const globalCaptureVarNames = computed(() => {
  const ids = [...(form.pre_steps || []), ...(props.apiPreSteps || []), ...(props.apiPostSteps || [])].map((s) => s.op_id)
  const names: string[] = []
  for (const op of bankOps.value) {
    if (ids.includes(op.id)) {
      for (const r of op.capture_rules || []) {
        if (r.scope === 'global') names.push(r.var)
      }
    }
  }
  return names
})
/** 两个作用域**各一张**来源映射（供 VarInput hover 显示“来源：<op 名>”，o.name 无则用 `#${o.id}`）。
 *
 * ⚠️ 必须分开（2026-10-14）：同一张表里放两种 scope 时，同名变量（一个接口级规则
 * 叫 `token`、一个 global 规则也叫 `token`）会互相覆盖，hover 于是指出**另一个作用域**
 * 的来源（`Object.fromEntries` 后写覆盖先写，连"谁赢"都不确定）。
 */
const interfaceVarSources = computed<Record<string, string>>(() =>
  Object.fromEntries(
    (bankOps.value || []).flatMap((o) =>
      ((o.capture_rules || []) as { var: string; scope?: string }[])
        .filter((r) => r.scope !== 'global')
        .map((r) => [r.var, o.name || `#${o.id}`])),
  ),
)
/** `scope === 'global'` 的规则 → 来源映射（`${vars.global.*}` 的 hover 用它）。 */
const globalVarSources = computed<Record<string, string>>(() =>
  Object.fromEntries(
    (bankOps.value || []).flatMap((o) =>
      ((o.capture_rules || []) as { var: string; scope?: string }[])
        .filter((r) => r.scope === 'global')
        .map((r) => [r.var, o.name || `#${o.id}`])),
  ),
)

/**
 * 加载全量操作（步骤下拉 + 变量来源映射都按 op 遍历，见 interfaceVarSources / globalVarSources）。
 *
 * 带**代际号**：这个函数有 5 个调用方（onMounted / openBank / 抽屉 @changed /
 * @saved / onEditStepOp 的失败兜底），连点两下就会并发。没有代革号时先发后至会把
 * bankOps 覆盖成旧全集 —— 后果轻（两份都是全量，只是旧几秒），但会让"刚建的操作
 * 在下拉里找不到"，而用户会以为自己没保存成功。2026-10-12 审计补上。
 */
let bankOpsSeq = 0
async function loadBankOps() {
  if (!props.projectId) return
  const seq = ++bankOpsSeq
  try {
    // 2026-10-12 起 list_operations 是服务端分页端点，故按 page_size 上界一页页
    // 翻完，翻到就停 —— 与 `ProjectVarsView.ensurePlaintext` 同一手法。
    // ⚠️ 不能只拉第一页：下拉会静默缺后半截操作，用户选不到，且没有任何报错。
    const all: BankOperation[] = []
    let p = 1
    while (true) {
      const { data } = await listOperations(props.projectId, {
        page: p,
        pageSize: MAX_PAGE_SIZE,
      })
      if (seq !== bankOpsSeq) return // 已有更新的加载在飞，丢弃这次
      all.push(...data.items)
      if (p * MAX_PAGE_SIZE >= data.total) break
      p += 1
    }
    if (seq === bankOpsSeq) bankOps.value = all
  } catch {
    /* 拦截器已提示 */
  }
}

/**
 * 数据银行里「操作/变量」增删改成功。
 *
 * 除了原有的步骤下拉刷新（loadBankOps），还要让两个模板编辑器的补全名册失效
 * 重拉：否则刚在抽屉里新建的全局变量，回到编辑器打 `${vars.global.` 时列表里
 * 没有它——名册的缓存只在 projectId 变化或整页刷新时才换，用户看不到因果。
 */
function onBankChanged() {
  loadBankOps()
  // 省略实参 = force：绕过缓存重拉，不能复用刚才那份旧的
  editorRef.value?.refreshBankVars?.()
  expandEditorRef.value?.refreshBankVars?.()
}
/** 步骤试运行结果：按步号存，重跑同一步覆盖旧结果；父级持有，两个页签各自一份 */
const stepTestResults = ref<Record<'pre' | 'post', StepTestResult[]>>({ pre: [], post: [] })
const testingStepIdx = ref<Record<'pre' | 'post', number | null>>({ pre: null, post: null })

/**
 * 试运行某一步引用的操作，结果进本区间的公共预览框（不弹窗）。
 * 参数化操作先采集 request_ctx，写操作再过红框确认——与数据银行抽屉的
 * 「试运行」同一条闸门（approveOperationRun 抽到 utils/bankWriteGuard
 * 共用，避免两处实现漂移）。
 */
async function onTestStep(phase: 'pre' | 'post', opId: number, stepIdx: number) {
  const pid = props.projectId
  if (!pid || props.readonly) return
  const op = bankOps.value.find((o) => o.id === opId)
  if (!op) {
    ElMessage.warning(`操作 #${opId} 不存在或已被删除`)
    return
  }
  // 参数化操作先采集 request_ctx（试运行没有真实请求），写操作再过红框
  const approval = await approveOperationRun(pid, op)
  if (!approval) return
  testingStepIdx.value = { ...testingStepIdx.value, [phase]: stepIdx }
  const t0 = performance.now()
  try {
    const { data } = await runOperation(pid, opId, {
      request_ctx: approval.requestCtx,
      // api_id（4 路径矩阵第 2 行）：本组件永远在某个接口的上下文里（props.modelValue
      // 就是那个接口的模板），所以这里带值 —— 接口级变量照写，而**不勾**
      // write_project_vars（只想看结果，不动项目级共享变量）。
      api_id: props.modelValue?.api_id ?? undefined,
    })
    const ms = Math.round(performance.now() - t0)
    upsertResult(phase, buildStepTestResult(op, stepIdx, ms, data))
  } catch (e: any) {
    const ms = Math.round(performance.now() - t0)
    // 只取错误首句：axios 拦截器已经弹过 toast，这里不再整页倾倒
    const msg = e?.response?.data?.message || e?.message || '试运行失败'
    upsertResult(phase, buildStepTestFailure(op, stepIdx, ms, msg))
  } finally {
    testingStepIdx.value = { ...testingStepIdx.value, [phase]: null }
  }
}
/** 同一步重跑覆盖旧结果，其余步骤的结果保留（用户要对比多步） */
function upsertResult(phase: 'pre' | 'post', r: StepTestResult) {
  const rest = stepTestResults.value[phase].filter((x) => x.stepIdx !== r.stepIdx)
  stepTestResults.value = {
    ...stepTestResults.value,
    [phase]: [...rest, r].sort((a, b) => a.stepIdx - b.stepIdx),
  }
}
function clearTestResults(phase: 'pre' | 'post') {
  stepTestResults.value = { ...stepTestResults.value, [phase]: [] }
}

/** 前后置页签里的「管理数据银行」：开抽屉并重拉一次，保证下拉是最新操作列表 */
function openBank() {
  if (props.readonly) return
  bankVisible.value = true
  loadBankOps()
}

/** 步骤行 ✏️：只开这一个操作的编辑弹窗，不开数据银行抽屉。
 *  行数据取自 bankOps —— 那正是下拉的数据源，行上的 ✏️ 也只在该操作存在时出现，
 *  取不到说明它刚被删（另一端并发），给个提示而不是静默无反应。 */
function onEditStepOp(opId: number) {
  if (props.readonly) return
  const row = (bankOps.value || []).find((o) => o.id === opId)
  if (!row) {
    ElMessage.warning(`操作 #${opId} 不存在或已被删除`)
    loadBankOps()
    return
  }
  bankOpEditing.value = row
  bankOpDialogVisible.value = true
}
onMounted(loadBankOps)
// REQ-025：带回放槽落地时自动打开试一试（一次性消费）
onMounted(() => {
  if (consumeReplaySlot()) tryVisible.value = true
})

/**
 * AI 助手结果应用（2026-08-31 三种动作）：
 * - editor：只填入编辑器（草稿），不保存
 * - try：先自动保存再打开试一试——「测试发送」真打 mock 端点读的是
 *   数据库里的模板，不保存的话命中的仍是旧模板（用户实测踩坑）
 * - save：填入并保存，不打开抽屉
 * try/save 失败（校验不通过等）不打开试一试，避免误导。
 */
async function onAiApply(template: string, mode: 'editor' | 'try' | 'save') {
  if (props.readonly && mode !== 'editor') {
    ElMessage.warning('公开项目仅项目成员可编辑')
    return
  }
  // REQ-052：try/save 会落库，先并排预览 diff 再覆盖（editor 模式仅填入不确认）
  if (mode !== 'editor') {
    const ok = await confirmAiApply(template)
    if (!ok) return
  }
  onResponseBodyChange(template)
  if (mode === 'editor') {
    ElMessage.success('已填入编辑器，未保存需手动保存')
    return
  }
  try {
    await onSave({ silent: true, source: 'ai_apply' }) // 版本历史里标记「AI 应用」
  } catch {
    ElMessage.error('保存失败已填入编辑器，检查表单再试')
    return
  }
  if (mode === 'try') {
    onOpenTry()
    ElMessage.success('已保存并打开试一试，点「测试发送」验证新模板')
  } else {
    ElMessage.success('已填入并保存')
  }
}

/** REQ-052：AI 覆盖落库前并排预览（当前 vs AI 生成），空模板直接过。
 *  原先用 ElMessageBox 拼 HTML 字符串：弹窗里没有 Vue 宿主，三角折叠做不到，
 *  只能两段死文本；改 el-dialog 后与响应预览同一套行号树。 */
const aiCompareVisible = ref(false)
const aiCompare = ref<{ old: string; gen: string } | null>(null)
let aiCompareResolve: ((v: boolean) => void) | null = null

/** 只 resolve 一次：确认 / 取消 / 右上 ✕ / ESC / 点遮罩（@close）全走这里。
 *  确认时先置空再关弹窗，@close 二次触发即空操作。 */
function resolveAiCompare(apply: boolean) {
  aiCompareVisible.value = false
  const r = aiCompareResolve
  aiCompareResolve = null
  aiCompare.value = null
  r?.(apply)
}

/** 沿用原口径：单侧超 1500 字截断，避免超长模板把弹窗撑爆 */
const COMPARE_LIMIT = 1500
function cutForCompare(t: string): string {
  return t.length > COMPARE_LIMIT ? t.slice(0, COMPARE_LIMIT) + '\n……（已截断）' : t
}
function countLines(t: string): number {
  return t.split('\n').length
}

async function confirmAiApply(template: string): Promise<boolean> {
  const old = (editorRef.value?.getValue?.() ?? form.response_body ?? '') as string
  if (!old.trim()) return true
  aiCompare.value = { old, gen: template }
  aiCompareVisible.value = true
  return new Promise<boolean>((resolve) => { aiCompareResolve = resolve })
}

// M14：命中测试相关状态
// 用本组件局部 ref 而不是塞到 form 里，因为它跟「未保存修改」无关，
// 不进入未保存对比；matchResult 重新点测试按钮时整体替换。
const exampleId = computed(() => form.id)
/** WP10：当前最新版本号，保存时作为 If-Match；null=未取到，退回 last-write-wins */
const latestVersion = ref<number | null>(null)

async function loadLatestVersion() {
  const id = props.modelValue?.id
  if (!id) {
    latestVersion.value = null
    return
  }
  try {
    const { data } = await listExampleVersions(id)
    latestVersion.value = data[0]?.version_no ?? null
  } catch {
    latestVersion.value = null
  }
}
watch(() => props.modelValue?.id, loadLatestVersion, { immediate: true })

// ===== 路由匹配条件（参考 wiremock-ui predicate 设计） =====

function createMatchCondition(): MatchCondition {
  return {
    _key: Math.random().toString(36).slice(2, 9),
    key: '',
    operator: 'equalTo',
    value: '',
    caseInsensitive: false,
  }
}

/** 后端条件字典 → 可编辑行（headers/query/body/path 四组同形） */
function toCondRows(obj: Record<string, any>): MatchCondition[] {
  return Object.entries(obj || {}).map(([k, v]) => {
    const vv = v as any
    return {
      _key: Math.random().toString(36).slice(2, 9),
      key: k,
      operator: typeof vv === 'object' && vv ? (vv.operator || 'equalTo') : 'equalTo',
      value: typeof vv === 'object' && vv ? (vv.value || '') : (typeof vv === 'string' ? vv : ''),
      caseInsensitive: typeof vv === 'object' && vv ? (vv.caseInsensitive || false) : false,
      // 「保留但不生效」：缺省 true；后端契约 enabled:false（兼容 disabled:true）
      enabled: typeof vv === 'object' && vv ? (vv.enabled !== false && vv.disabled !== true) : true,
    }
  })
}

/** 可编辑行 → 后端条件字典（空 key 的行丢弃；全空返回 null） */
function fromCondRows(rows: MatchCondition[]): Record<string, any> | null {
  const out: Record<string, any> = {}
  for (const c of rows) {
    if (!c.key) continue
    const cond: Record<string, any> = { operator: c.operator, value: c.value || '', caseInsensitive: c.caseInsensitive || false }
    // 只有「不生效」才落盘这个键；生效时省略 = 缺省生效（与存量数据同形）
    if (c.enabled === false) cond.enabled = false
    out[c.key] = cond
  }
  return Object.keys(out).length ? out : null
}

/** 空行（不落盘：fromCondRows 丢弃空 key） */
function blankCondRow(): MatchCondition {
  return { _key: Math.random().toString(36).slice(2, 9), key: '', operator: 'equalTo', value: '', caseInsensitive: false, enabled: true }
}
/** 有 key 的条件才算「真实条件」（空行只是占位） */
function condCount(rows: MatchCondition[]): number {
  return rows.filter((r) => !!r.key).length
}

function initMatchConditions() {
  const groups = {
    headers: toCondRows((form.match_headers as any) || {}),
    query: toCondRows((form.match_query as any) || {}),
    body: toCondRows((form.match_body as any) || {}),
    path: toCondRows((form.match_path_params as any) || {}),
  }
  // 每组至少展示一行（用户：默认这个时候有一个空行）
  for (const k of Object.keys(groups) as (keyof typeof groups)[]) {
    if (!groups[k].length) groups[k].push(blankCondRow())
  }
  matchConditions.value = groups
}

type MatchGroup = 'headers' | 'query' | 'body' | 'path'

const matchConditions = ref<Record<MatchGroup, MatchCondition[]>>({
  headers: [],
  query: [],
  body: [],
  path: [],
})

const matchHeaderPreset = ref('')




const COMMON_HEADERS = [
  { value: 'Content-Type' },
  { value: 'Accept' },
  { value: 'Authorization' },
  { value: 'X-Request-Id' },
  { value: 'User-Agent' },
  { value: 'Cookie' },
  { value: 'Referer' },
  { value: 'Origin' },
  { value: 'Cache-Control' },
  { value: 'Accept-Language' },
]

function headerNameSuggestions(query: string, cb: (results: { value: string }[]) => void) {
  const q = query.toLowerCase()
  const filtered = COMMON_HEADERS.filter(h => h.value.toLowerCase().includes(q))
  cb(filtered.length > 0 ? filtered : COMMON_HEADERS)
}

// 常用 HTTP 状态码列表，用于状态码输入框的下拉建议
const COMMON_STATUS_CODES = [
  { value: '200', label: '200 - OK' },
  { value: '201', label: '201 - Created' },
  { value: '204', label: '204 - No Content' },
  { value: '301', label: '301 - Moved Permanently' },
  { value: '302', label: '302 - Found' },
  { value: '304', label: '304 - Not Modified' },
  { value: '400', label: '400 - Bad Request' },
  { value: '401', label: '401 - Unauthorized' },
  { value: '403', label: '403 - Forbidden' },
  { value: '404', label: '404 - Not Found' },
  { value: '405', label: '405 - Method Not Allowed' },
  { value: '409', label: '409 - Conflict' },
  { value: '422', label: '422 - Unprocessable Entity' },
  { value: '429', label: '429 - Too Many Requests' },
  { value: '500', label: '500 - Internal Server Error' },
  { value: '502', label: '502 - Bad Gateway' },
  { value: '503', label: '503 - Service Unavailable' },
  { value: '504', label: '504 - Gateway Timeout' },
]

function statusCodeSuggestions(query: string, cb: (results: { value: string; label: string }[]) => void) {
  const q = query.trim()
  if (!q) {
    cb(COMMON_STATUS_CODES)
    return
  }
  const filtered = COMMON_STATUS_CODES.filter(
    item => item.value.startsWith(q) || item.label.toLowerCase().includes(q.toLowerCase())
  )
  cb(filtered.length > 0 ? filtered : COMMON_STATUS_CODES)
}

initMatchConditions()

// 监听匹配条件变化，自动同步到 form（修复编辑 key/value 不同步的 bug）
watch(matchConditions, () => syncMatchConditionsToForm(), { deep: true, flush: 'sync' })

function syncMatchConditionsToForm() {
  form.match_headers = fromCondRows(matchConditions.value.headers) as any
  form.match_query = fromCondRows(matchConditions.value.query) as any
  form.match_body = fromCondRows(matchConditions.value.body) as any
  form.match_path_params = fromCondRows(matchConditions.value.path) as any
}

function addMatchCondition(type: MatchGroup) {
  matchConditions.value[type].push(createMatchCondition())
  syncMatchConditionsToForm()
}

function removeMatchCondition(type: MatchGroup, idx: number) {
  matchConditions.value[type].splice(idx, 1)
  syncMatchConditionsToForm()
}

/**
 * 按接口请求方法裁剪匹配条件组：GET / HEAD / DELETE / OPTIONS 一般不带 body，
 * 不展示 Body 匹配（存量数据保留，切回 POST 等方法仍在）。
 */
const canHaveBody = computed(() =>
  !['GET', 'HEAD', 'DELETE', 'OPTIONS'].includes((props.apiMethod || 'GET').toUpperCase()),
)
/** Body 组被隐藏但还有存量条件：提示不生效（不自动删，需逐条清理） */
const hasHiddenBodyConditions = computed(() =>
  !canHaveBody.value && condCount(matchConditions.value.body) > 0,
)
/** 匹配模式的完整口径（下拉 title + 帮助图标）——语义容易误解，写死一处 */
const MATCH_MODE_HINT =
  '全部满足（AND）：每条条件都要满足；任一满足（OR）：四组里任意一条满足即可（跨分组混合计数）'
const MATCH_MODE_DETAIL =
  '全部满足（AND）：Header / Query / Path / Body 里**每一条**声明条件都要满足。\n' +
  '任一满足（OR）：四组条件**混在一起**计数，**任意一条**满足即可 —— ' +
  '不是「Header 全部满足」或「Query 全部满足」再取或。\n' +
  '例：Header 有 a=1、b=2，Query 有 c=3；任一满足下只要 a=1 成立就命中（不必 b、c 也成立）。\n' +
  '空条件兜底；字面比对，变量仅着色预览。详见手册：响应模板级匹配条件。'

/** 路由模式：all=全部满足（默认），any=任一满足 */
const matchMode = computed<'all' | 'any'>({
  get: () => (form.match_mode === 'any' ? 'any' : 'all'),
  set: (v) => { form.match_mode = v },
})

/** 接口 path 里声明的 {param} 占位名（如 /orders/{id} → ['id']） */
const apiPathParams = computed<string[]>(() => {
  const names: string[] = []
  for (const m of (props.apiPath || '').matchAll(/\{([a-zA-Z_][a-zA-Z0-9_]*)\}/g)) {
    if (!names.includes(m[1])) names.push(m[1])
  }
  return names
})
/**
 * 路径里写了 `{xx}` 但「路由匹配」是**精确匹配** —— 这是本项目最容易踩的静默坑：
 * 精确匹配把 `/seed/95/{id}` 当**字面量**比较，于是 `/seed/95/22` 直接 404
 * `not_found_api`，而 Path 条件（id=22）永远不会被求值。用户看到的是
 * 「我明明配了条件却没命中」，且没有任何提示。
 * 这里给一条明确警告，并告诉他去哪儿改（上方「路由匹配」下拉）。
 */
const pathTemplateUnderExact = computed(
  () => (props.apiMatchType || 'exact') !== 'template' && /\{[^}]+\}/.test(props.apiPath || ''),
)

/** 有路径参数可配时才展示 Path 条件组 */
const hasPathParams = computed(() => apiPathParams.value.length > 0)
const hasHiddenPathConditions = computed(() =>
  !hasPathParams.value && matchConditions.value.path.length > 0,
)
function pathParamSuggestions(query: string, cb: (results: { value: string }[]) => void) {
  const all = apiPathParams.value.map((p) => ({ value: p }))
  const q = query.toLowerCase()
  const filtered = all.filter((h) => h.value.toLowerCase().includes(q))
  cb(filtered.length > 0 ? filtered : all)
}

/**
 * 两层页签本地状态（Postman 风格）：
 * - activeTop/activeResp/activeMatch 只控制展示，不写入 form，
 *   不进 savedSnapshot / hasUnsavedChanges 对比，切换页签永不触发未保存提示。
 * - 默认落「响应 / 响应体」（Monaco 首屏可见初始化，避免隐藏容器量高异常）。
 */
const activeTop = ref<'match' | 'resp' | 'pre'>('resp')
const activeResp = ref<'h' | 'b'>('b')
const activeMatch = ref<'headers' | 'query' | 'path' | 'body'>('headers')
/** 响应头条数（响应子切换计数用） */
const respHeaderCount = computed(() => Object.keys((form.response_headers as any) || {}).length)
/** 匹配子切换选项（带计数） */
/**
 * 页签按「这个接口能不能用得上」显隐：
 *
 * - **Path**：只有 `match_type === 'template'` 才会从 URL 解析 `{xx}`
 *   （后端 `_match_template`）；其它模式下 Path 条件**永远不会被求值**。
 * - **Body**：GET / HEAD / DELETE / OPTIONS 一般不带请求体（`canHaveBody`）。
 *
 * ⚠️ 但**有存量条件时一律保留页签**：隐藏了用户就没法删掉那条永远不会生效的
 * 条件，只能靠改库。所以是「用不上且没有存量」才隐藏。
 */
const matchSegOptions = computed<{ label: string; count: number; value: 'headers' | 'query' | 'path' | 'body' }[]>(() => {
  const isTemplate = (props.apiMatchType || 'exact') === 'template'
  const all: { label: string; count: number; value: 'headers' | 'query' | 'path' | 'body' }[] = [
    { label: 'Header', count: condCount(matchConditions.value.headers), value: 'headers' },
    { label: 'Query', count: condCount(matchConditions.value.query), value: 'query' },
    { label: 'Path', count: condCount(matchConditions.value.path), value: 'path' },
    { label: 'Body', count: condCount(matchConditions.value.body), value: 'body' },
  ]
  return all.filter((o) => {
    if (o.value === 'path') return isTemplate || o.count > 0
    if (o.value === 'body') return canHaveBody.value || o.count > 0
    return true
  })
})

/** Path 页签被隐藏时把选中态挪走，避免停在看不见的页签上。 */
watch(matchSegOptions, (opts) => {
  if (!opts.some((o) => o.value === activeMatch.value)) activeMatch.value = 'headers'
})
/** 响应子切换选项（响应头带计数） */
const respSegOptions = computed<{ label: string; count: number; value: 'h' | 'b' }[]>(() => [
  { label: '响应头', count: respHeaderCount.value, value: 'h' },
  { label: '响应体', count: 0, value: 'b' },
])

// 编辑器实例引用：函数库插入片段时用 editorRef.value?.insert(text)；
// 换行开关用 updateOptions 下发 wordWrap（TemplateEditor 已 expose，monaco 未就绪时排队）
interface TplEditorHandle {
  insert: (t: string) => void
  getValue: () => string
  setValue: (v: string) => void
  focus: () => void
  setMarkers: (m: any[]) => void
  clearMarkers: () => void
  updateOptions: (opts: { wordWrap: 'on' | 'off' }) => void
  /** 数据银行变量增删改后重拉补全名册（force 默认 true） */
  refreshBankVars: (force?: boolean) => void
}
const editorRef = ref<TplEditorHandle | null>(null)
/** 放大抽屉内第二个编辑器：同 update 链双向同步，换行态经 @opened 同步下发 */
const expandEditorRef = ref<TplEditorHandle | null>(null)
/**
 * 最近一次算出的「要显示」的 marker（第 83 轮）。
 * 放大编辑弹窗是 `destroy-on-close`，每次打开都新建一个 TemplateEditor 实例，
 * 之前只在打开时下发 wordWrap，**没下发 marker** —— 于是卡内有红线、弹窗里干干净净
 * （审计 Q4 指出的既有缺陷）。这里缓存一份，打开时补下发。
 */
type MarkerForEditor = { severity: 'warning' | 'error'; message: string; code?: string; line?: number; column?: number; endLine?: number; endColumn?: number }
const lastMarkers = ref<MarkerForEditor[]>([])
/** 被抑制的 json_parse_error 条数（>0 时在预览区给一条说明） */
const suppressedParseCount = ref(0)
/**
 * 预览/校验是否在途（第 88 轮审计 N6-4）。
 *
 * `onSave` 的「仍有 N 处错误」告警读的是 `lastMarkers`，而它只由 `runPreview`
 * 更新（400ms 防抖 + 渲染 0.2~1.5s）。粘贴坏模板后立刻 Cmd+S 时计数还是上一版的
 * → 不告警（或误报）。所以在途时改弹一句"正在校验"，不要用陈旧计数。
 */
const previewInFlight = ref(0)
/**
 * 在途时点过保存 → 结果落地后补一次告警（第 89 轮审计 N7-4）。
 * 存**保存时的模板文本**而不是 bool（第 91 轮审计 N8-4）：用户保存后可能继续编辑，
 * 被 abort 的旧结果不会走到 `syncCombinedMarkers`，于是 bool 会挂起到**下一轮**
 * （针对未保存的新文本）才消费 → 告警数字指向错误版本。
 */
const pendingSaveTpl = ref<string | null>(null)
/**
 * 预览要用的 `is_json`（第 87 轮审计 N1-b）。
 *
 * 真跑的 `is_json_mode` 取的是**合并后的响应头**里的 Content-Type
 * （显式头最高权威，其次按 responseFormat 派发），而预览原来只看 responseFormat。
 * 用户在「响应头」里手写 `Content-Type: text/plain` 而格式仍是 JSON 时，
 * 真跑走文本、预览却按 JSON → 假红线。
 */
const effectiveIsJson = computed(() => {
  const headers = (form.response_headers || {}) as Record<string, unknown>
  let explicit = ''
  for (const [k, v] of Object.entries(headers)) {
    if (k.toLowerCase() !== 'content-type') continue
    // ⚠️ 与后端一致：**未勾选（enabled:false）的响应头不参与**（第 88 轮自查）。
    // 后端先跳过禁用头再 `_pick_content_type`，前端若不跳会拿一个"不会下发"的 CT
    // 去推断 is_json → 预览与真跑方向不一致。
    if (v !== null && typeof v === 'object' && (v as any).enabled === false) continue
    explicit = typeof v === 'string' ? v : String((v as any)?.value ?? '')
    break
  }
  // 与后端逐条对齐（第 88 轮审计 N6-2）：
  // ① 显式 CT 是**空串** → 后端 `str(v) or "application/json"` 回落 JSON；
  // ② 显式 CT 是**可渲染模板**（含 `${`）→ 前端求不了值，退回「按格式派发」，
  //    不能当成 text（否则真跑 JSON、预览 text → 漏红线）。
  const fromFormat = RESP_FORMAT_TO_CT[responseFormat.value] || 'application/json'
  let ct: string
  if (explicit === '') ct = 'application/json'
  else if (explicit.includes('${')) ct = fromFormat
  else ct = explicit
  return ct.toLowerCase().split(';', 1)[0].trim() === 'application/json'
})

/**
 * "未保存修改"追踪（按需对比，无持续监听）：
 * - savedSnapshot 是上一次"已保存"的快照 JSON 字符串
 * - hasUnsavedChanges() 在保存 / 切换 / 离开等离散时机才做一次
 *   JSON 对比；任何字段（包含 KV 嵌套）变了都算 dirty
 * - 用 JSON.stringify 而不是浅比较，主要因为 response_headers / match_*
 *   是嵌套对象，浅比较会漏检。之前用 deep watch 常驻监听，每次击键都全量
 *   序列化，纯属多余消耗——离开/切换时的确认弹窗只需要在那一刻对比一次。
 */
function snapshotOf(v: ApiExample): string {
  return JSON.stringify(v)
}
let savedSnapshot = snapshotOf(props.modelValue)
/** 按需对比：当前 form 与已保存快照是否一致 */
function hasUnsavedChanges(): boolean {
  return snapshotOf(toRaw(form)) !== savedSnapshot
}

// 模拟请求上下文：method/path 默认对齐所属 API（R3 前端验证 2c：此前硬编码
// GET /demo 导致 POST 接口悬浮 request.method 显示 GET）；headers/query/body 保持空。
// 用 ref 而不是 reactive，方便整体替换；初始打开折叠态由 ctxOpen 控制
const requestCtx = ref<RequestCtx>({
  method: (props.apiMethod || 'GET').toUpperCase(),
  path: props.apiPath && props.apiPath !== '/' ? props.apiPath : '/demo',
  headers: {},
  query: {},
  path_params: {},
  body: '',
  client_ip: '',
})
// method/path 跟随 apiMethod/apiPath（用户在试一试里手动改过则不再覆盖——
// 沿用 smartFillCtx“只补缺不覆盖”口径，避免洗掉用户手工上下文）
let lastSyncedMethod = requestCtx.value.method
let lastSyncedPath = requestCtx.value.path
watch([() => props.apiMethod, () => props.apiPath], ([m, p]) => {
  const nm = (m || 'GET').toUpperCase()
  const np = p && p !== '/' ? p : '/demo'
  if (requestCtx.value.method === lastSyncedMethod) {
    requestCtx.value.method = nm
    lastSyncedMethod = nm
  }
  if (requestCtx.value.path === lastSyncedPath) {
    requestCtx.value.path = np
    lastSyncedPath = np
  }
})

/**
 * 打开「试一试」前智能预填（2026-08-31 用户需求）：
 * 把命中该模板所必需的请求信息自动带进模拟上下文，减少手填——
 * - method/path 对齐所属 API（apiMethod/apiPath）
 * - match_headers/match_query 的可还原条件回填（如 header num 必须=1 → 自动填 num=1）
 * - body 两层合成：match_body 条件 + 模板里 request.json.* 引用的建议值
 *   （如 repeat(request.json.num) 或 default(request.json.num, 3) → 生成 {"num": 3}）
 * 只补缺不覆盖：用户已调过的 header/query/body 键保持不动。
 */
// ===== AI 任务呼吸提醒（抽屉关闭后依然生效）=====
// 与 AiAssistDrawer 共享 localStorage 任务/未读数据；抽屉内轮询负责
// 打开时的即时反馈，这里负责抽屉关闭后的常驻检测 + 按钮呼吸。
const aiNotifyCount = ref(0)
let aiNotifyTimer: ReturnType<typeof setInterval> | null = null

async function refreshAiNotify() {
  if (!props.projectId) return
  for (const t of readTasks(props.projectId)) {
    try {
      await checkTaskSilent(props.projectId, t)
    } catch {
      /* 静默重试 */
    }
  }
  aiNotifyCount.value = notifyCountOf(props.projectId)
}

function startAiNotify() {
  if (aiNotifyTimer) return
  void refreshAiNotify()
  aiNotifyTimer = setInterval(refreshAiNotify, 8000)
}

function stopAiNotify() {
  if (aiNotifyTimer) {
    clearInterval(aiNotifyTimer)
    aiNotifyTimer = null
  }
}

function onOpenTry() {
  // REQ-025：日志回放优先——有回放槽且对准本接口时直接采用，不做智能预填
  if (consumeReplaySlot()) {
    tryVisible.value = true
    return
  }
  requestCtx.value = smartFillCtx(requestCtx.value, makeFillInput())
  tryVisible.value = true
}

/** 智能预填输入（打开与重填共用） */
function makeFillInput() {
  return {
    apiMethod: props.apiMethod,
    apiPath: props.apiPath,
    matchHeaders: (form.match_headers as any) || null,
    matchQuery: (form.match_query as any) || null,
    matchBody: (form.match_body as any) || null,
    template: form.response_body,
  }
}

/**
 * REQ-018：抽屉内按当前模板重填（不关抽屉）。
 * merge=仅补缺（默认），overwrite=覆盖并报告被改的键。
 */
function refillTryCtx(mode: 'merge' | 'overwrite') {
  const base = mode === 'overwrite'
    ? { method: 'GET', path: '/', headers: {}, query: {}, path_params: {}, body: '', client_ip: '' }
    : requestCtx.value
  const beforeH = { ...(requestCtx.value.headers || {}) }
  const beforeQ = { ...(requestCtx.value.query || {}) }
  const next = smartFillCtx(base as any, makeFillInput())
  requestCtx.value = next
  if (mode === 'overwrite') {
    const changed: string[] = []
    for (const [k, v] of Object.entries(next.headers || {})) {
      if (beforeH[k] !== v) changed.push(`头:${k}`)
    }
    for (const [k, v] of Object.entries(next.query || {})) {
      if (beforeQ[k] !== v) changed.push(`参:${k}`)
    }
    ElMessage.success(
      changed.length ? `已覆盖重填，改动：${changed.slice(0, 8).join('、')}${changed.length > 8 ? '…' : ''}` : '已重填，无改动',
    )
  } else {
    ElMessage.success('已按当前模板补缺重填')
  }
}

/**
 * REQ-025 日志回放槽（sessionStorage，一次性）：
 * 日志详情点"用此请求试一试"后写入，打开抽屉时若对准本接口则直接采用。
 */
const REPLAY_KEY = 'simmock:replay'
function strRecord(v: unknown): Record<string, string> {
  const out: Record<string, string> = {}
  if (v && typeof v === 'object') {
    for (const [k, val] of Object.entries(v as Record<string, unknown>)) {
      if (k) out[k] = val == null ? '' : String(val)
    }
  }
  return out
}
function consumeReplaySlot(): boolean {
  try {
    const raw = sessionStorage.getItem(REPLAY_KEY)
    if (!raw) return false
    const slot = JSON.parse(raw)
    const apiId = props.modelValue?.api_id ?? (form as any).api_id
    // P1-4：双比对 apiId + projectId，防止跨项目同 api_id 污染
    if (!slot || slot.apiId !== apiId) return false
    if (slot.projectId != null && props.projectId != null && slot.projectId !== props.projectId) return false
    const c = slot.ctx || {}
    requestCtx.value = {
      method: c.method || 'GET',
      path: c.path || '/',
      headers: strRecord(c.headers),
      query: strRecord(c.query),
      path_params: {},
      body: typeof c.body === 'string' ? c.body : '',
      client_ip: '',
    }
    sessionStorage.removeItem(REPLAY_KEY)
    return true
  } catch {
    return false
  }
}

// ===== 版本对比（WP10） =====
const diffVisible = ref(false)
const diffLoading = ref(false)
const diffBase = ref(0)
const diffTarget = ref(0)
const diffRows = ref<ExampleVersionDiff['changes']>([])

function prettyDiff(v: unknown) {
  if (v === null || v === undefined) return '—'
  if (typeof v === 'string') return v
  try { return JSON.stringify(v, null, 2) } catch { return String(v) }
}

function hasPrevVersion(no: number) {
  return versions.value.some((v) => v.version_no === no - 1)
}

async function openDiff(baseNo: number, targetNo: number) {
  const exampleId = props.modelValue?.id
  if (!exampleId) return
  diffBase.value = baseNo
  diffTarget.value = targetNo
  diffVisible.value = true
  diffLoading.value = true
  diffRows.value = []
  try {
    const { data } = await diffExampleVersions(exampleId, baseNo, targetNo)
    diffRows.value = data.changes
  } catch {
    diffVisible.value = false
  } finally {
    diffLoading.value = false
  }
}

// ===== 评论（WP10） =====
const commentsVisible = ref(false)
const comments = ref<ProjectComment[]>([])
const commentsLoading = ref(false)
const commentPosting = ref(false)
const commentDraft = ref('')

async function openComments() {
  commentsVisible.value = true
  await loadComments()
}

async function loadComments() {
  const projectId = props.projectId
  const exampleId = props.modelValue?.id
  if (!projectId || !exampleId) return
  commentsLoading.value = true
  try {
    const { data } = await listComments(projectId, { example_id: exampleId })
    comments.value = data
  } catch {
    comments.value = []
  } finally {
    commentsLoading.value = false
  }
}

async function postComment() {
  const body = commentDraft.value.trim()
  const projectId = props.projectId
  const exampleId = props.modelValue?.id
  if (!body || !projectId || !exampleId) return
  commentPosting.value = true
  try {
    await createComment(projectId, { body, example_id: exampleId })
    commentDraft.value = ''
    await loadComments()
    ElMessage.success('评论已发表')
  } finally {
    commentPosting.value = false
  }
}

async function removeComment(id: number) {
  if (!(await confirmAction('确定删除这条评论？'))) return
  try {
    await deleteComment(id)
    comments.value = comments.value.filter((c) => c.id !== id)
  } catch {
    // 全局拦截器已提示具体原因，这里不重复弹
  }
}

// ===== 历史版本（2026-08-31）：查看 / 回滚 =====
const versionsVisible = ref(false)
const versions = ref<ExampleVersionMeta[]>([])
const versionsLoading = ref(false)
const versionDetail = ref<ExampleVersionDetail | null>(null)

async function openVersions() {
  versionsVisible.value = true
  versionDetail.value = null
  await loadVersions()
}

async function loadVersions() {
  versionsLoading.value = true
  try {
    const { data } = await listExampleVersions(exampleId.value)
    versions.value = data
  } catch {
    versions.value = []
  } finally {
    versionsLoading.value = false
  }
}

async function viewVersion(no: number) {
  const { data } = await getExampleVersion(exampleId.value, no)
  versionDetail.value = data
}

async function onRollback(no: number) {
  if (props.readonly) return
  if (
    !(await confirmAction(
      `回滚到版本 v${no}？回滚会立即保存并记一条「回滚」版本（错误修改仍在历史中，可再次回滚）。`,
      '回滚确认',
    ))
  ) {
    return
  }
  versionsLoading.value = true
  try {
    const { data } = await rollbackExample(exampleId.value, no)
    Object.assign(form, data)
    loadedBody = data.response_body || ''
    savedSnapshot = snapshotOf(toRaw(form)) // 回滚即保存态，后续对比以此为准
    versionDetail.value = null
    versionsVisible.value = false
    ElMessage.success(`已回滚到 v${no} 并保存`)
  } finally {
    versionsLoading.value = false
  }
}

const _SOURCE_LABELS: Record<string, string> = {
  create: '创建',
  manual: '手动保存',
  ai_apply: 'AI 应用',
  rollback: '回滚',
}
function sourceLabel(s: string): string {
  return _SOURCE_LABELS[s] || s
}
function sourceTagType(s: string): string {
  return ({ create: 'info', manual: '', ai_apply: 'success', rollback: 'warning' })[s] || 'info'
}
function prettyBody(body: unknown): string {
  if (typeof body !== 'string' || !body) return ''
  try {
    return JSON.stringify(JSON.parse(body), null, 2)
  } catch {
    return body
  }
}

let previewTimer: ReturnType<typeof setTimeout> | null = null

/**
 * 在途预览请求的中断器（2026-10-18 对抗审计 P1-3 的后续修复）。
 *
 * ⚠️ debounce（400ms）只防"未发出的请求"，**不取消已发出、还在路上的请求**。
 * 快速打字时服务器渲染要 0.2–1.5s，于是在途请求会堆积：实测 10 个在途并发
 * 即出现 `render_busy`（渲染池只有 2 个 worker）。加 abort 后每次新预览先打断
 * 上一个，在途数量恒为 1。
 *
 * 与 AiAssistDrawer 的 `currentAbort` 同模式，但这里不需要"停止按钮"——
 * 语义就是"旧预览自动作废"，不告诉用户"你取消了什么"。
 */
let previewAbort: AbortController | null = null

function schedulePreview() {
  if (previewTimer) clearTimeout(previewTimer)
  // ⚠️ 触发后必须置 null（第 88 轮审计 N6-4）：原来从不置空，
  // 于是 `previewTimer` 永远非空、无法当"在途"指示器，onSave 只能读陈旧 marker。
  previewTimer = setTimeout(() => {
    previewTimer = null
    runPreview()
  }, 400)
}

/**
 * 响应模板编辑器内容变化时的统一回调。
 *
 * 历史 bug：原来这里写 ``v-model="form.response_body as any"``，
 * Vue 编译器会把它展开成 ``form.response_body as any = $event``，
 * 这是非法 JS，等价于回写被静默丢弃 —— 用户改了模板，``form.response_body``
 * 永远不变，保存会被误判为"无修改"而直接返回。
 *
 * 改回显式的 ``:model-value`` + ``@update:model-value``：在 handler 里
 * 既写回 form，又顺便调度预览，行为和原 v-model 一致但绑定可靠。
 */
const responseFormat = ref('json')

/* ---------------------------------------------------------------------------
 * B4（规格 §8）：资源格式的编辑器接入
 * ------------------------------------------------------------------------- */

/** asset：正文是 `asset:<id>` 一个引用，不是普通文本 */
const isBinaryFormat = computed(() => responseFormat.value === 'asset')

/** 格式化 / AI 助手在资源格式下的统一提示文案（两处引用同一个常量，别各写一遍） */
const BINARY_FORMAT_HINT = '资源格式的正文是 asset:<资源ID> 引用，不做格式化'

const CONTENT_TYPE_LOCK_HINT = '资源格式下 Content-Type 由所引用资源的字节内容决定，此处填写不会生效'

/**
 * 正文形态与所选格式对不上时的提示。
 *
 * 它**不是用法说明**（用法说明归手册），而是「你眼前这个值有问题」：
 * 切到资源后正文若是别的东西，保存后预览必然失败，而界面只给「有未保存的
 * 改动」—— 用户无法区分「我还没保存」和「这格式根本渲染不出来」。
 * 正文合法时返回空串，不占地方。
 */
const binaryShapeWarning = computed(() =>
  binaryShapeWarningFor(responseFormat.value, form.response_body),
)

const assetPickerVisible = ref(false)

/**
 * 选中资源 → 往 body 写 `asset:<id>`。body 始终可见可改（专家可直接手写）。
 *
 * 2026-10-09 原本还有一条「image → 内联 base64」的路，一并下线：
 * 内联既受 64KB 上限约束（正文存在示例行里、每次保存还会复制进历史版本），
 * 又要多一套 base64 解析与体积闸门；而它换来的「不依赖资源库」这个好处，
 * 直接改成「先在资源库里建一条」就覆盖了。现在只有一种形态。
 */
function onAssetPicked(a: Asset) {
  form.response_body = `asset:${a.id}`
  ElMessage.success(`已引用资源 #${a.id}`)
}

/** 按钮上的提示：说清「点了会发生什么」。 */
const assetPickHint = computed(
  () => '从资源库选素材，往正文插入 asset:<资源ID>（引用，不限大小）',
)

/* ---------------------------------------------------------------------------
 * 模板级「预览 / 下载」覆盖（asset_delivery，2026-10-09）
 *
 * 分层：资源库那一级是 `asset.delivery`（默认），模板这一级是
 * `example.asset_delivery`，**只覆盖这一个模板**，不回写资源库。
 * ------------------------------------------------------------------------- */

/**
 * UI 上的三态取值。`'inherit'` **不是**后端的值 —— 后端只有
 * `'inline' | 'attachment' | null`，UI 需要一个独立的格子表示「我在继承」。
 *
 * ## 为什么必须三态（这是本题最容易做错的地方）
 *
 * 若做成两态滑块、位置**镜像资源库的值**：「我在继承」和「我显式设成了和库里
 * 一样的值」会停在同一个格子上，界面上分不出来。但区别是真实的 ——
 * 将来有人在资源库改了 delivery，**继承**的模板跟着变，**显式覆盖**的不变，
 * 而两个界面长得一模一样。所以「继承」必须有自己的位置。
 *
 * ## 为什么用可写 computed 而不是 ref + watch 同步
 *
 * 单一真源就是 `form.asset_delivery`：读写它就等于读写表单，载入
 * （`Object.assign(form, next)`）、保存（`payload = toRaw(form)`）、
 * 未保存检测（`JSON.stringify(form)` 对比快照）三条路径自动全对。
 * 用 ref 的话还得额外写 watch 双向同步，漏一处就是「界面改了、保存没带」。
 */
const assetDelivery = computed<'inherit' | 'inline' | 'attachment'>({
  // 存量行 / 后端尚未上线该字段时字段缺失（undefined），与显式 null 一律归成继承。
  // ⚠️ 收窄成联合类型而不是断言成 `string`：断言成 string 会让 TS 拒绝整个
  // computed（返回类型与声明的三态值域不符），这个控件就会连编译都过不了。
  get: (): 'inherit' | 'inline' | 'attachment' => {
    const v = (form as any).asset_delivery as 'inline' | 'attachment' | null | undefined
    return v === 'inline' || v === 'attachment' ? v : 'inherit'
  },
  set: (v: 'inherit' | 'inline' | 'attachment') => {
    // ⚠️ 「重置为跟随」写的是**显式 null**，不是 `delete`、不是 `undefined`：
    // 后端 `routers/examples.py` 的 update 走 `body.model_dump(exclude_unset=True)`，
    // **不发这个 key 等于「这次没改它」** —— 库里原来的 inline/attachment 原样留着，
    // 而界面显示「跟随」。省略 ≠ 设为 null，两者在这条路径上是两件不同的事。
    // 同理不能用 `undefined`：axios 的 `JSON.stringify` 会**丢掉** undefined 这个
    // key，于是「显式发 null」在序列化那一步又被退回成「省略」，重置静默失效。
    ;(form as any).asset_delivery = v === 'inherit' ? null : v
  },
})

/**
 * 正文里的资源引用 id。**整串**必须是 `asset:<数字>`，与后端
 * `services/asset_response._STRICT_RE` 同一形态（`\A\s*asset:([1-9]\d{0,9})\s*\Z`）。
 *
 * ⚠️ 必须整串：后端 `mock.py` 只在 `fmt == "asset"` 时才解析引用，而正文里
 * 出现两个引用 / 前后带别的东西都判不出 id —— 界面上却会「看起来有引用」。
 * 一条模板因此**至多一个**引用，标量 ref 够用，不需要数组。
 */
const STRICT_ASSET_REF_RE = /^\s*asset:([1-9]\d{0,9})\s*$/
const referencedAssetId = computed<number | null>(() => {
  if (!isBinaryFormat.value) return null
  const m = STRICT_ASSET_REF_RE.exec(form.response_body || '')
  return m ? Number(m[1]) : null
})

/** 取资源的状态。用来在「取不到」时**说清为什么**，而不是让控件默默许愿。 */
const refState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const referencedAsset = ref<Asset | null>(null)
/** 请求序号：慢的旧响应不能覆盖新的（连着改两次引用，先发的后到是常态）。 */
let refSeq = 0

/**
 * 按 id 定向取一次被引用的资源 —— 为了拿到资源库那一级的 delivery，
 * 让「跟随资源库（当前：X）」里的 X 有值可显示。
 *
 * 用 `listAssets({ assetId })` 而不是取全量再前端过滤：全量是分页的（20/页），
 * 「翻到某一页找到 id 5」既慢又不可靠。
 *
 * ⚠️ **已知陈旧性（如实记，不掩饰）**：资源库里改了 delivery 而这个编辑器
 * **没有重新打开**时，括号里显示的是**打开时那一份**。重新打开编辑器或切换
 * example 会重新取。这是**有意接受**的：为了一个括号里的提示去做轮询或订阅，
 * 代价（请求量 + 一套失效同步）大于收益；真正生效的值由后端在运行时读资源行，
 * 不依赖这里的显示 —— 这里显示旧值不会让响应行为出错，只会让提示过期。
 */
async function loadReferencedAsset() {
  const id = referencedAssetId.value
  const seq = ++refSeq
  if (id == null || !props.projectId) {
    referencedAsset.value = null
    refState.value = 'idle'
    return
  }
  refState.value = 'loading'
  try {
    const { data } = await listAssets(props.projectId, { assetId: id })
    if (seq !== refSeq) return // 竞态：过期的响应直接丢
    referencedAsset.value = data?.items?.[0] || null
    refState.value = 'ready'
  } catch {
    if (seq !== refSeq) return
    referencedAsset.value = null
    refState.value = 'error'
  }
}
// 引用变化就重取。非资源格式 / 正文为空时 id 为 null，loadReferencedAsset 直接
// 短路成 idle，**不发请求** —— 绝大多数模板是 JSON 格式，编辑器打开时零额外开销。
watch([referencedAssetId, () => props.projectId], loadReferencedAsset, { immediate: true })

/** 资源库那一级当前的 delivery 的中文名，取不到时如实说「未知」而不是假装知道。 */
const libraryDeliveryText = computed(() => {
  const a = referencedAsset.value
  if (!a) return '未知'
  return a.delivery === 'attachment' ? '下载' : '预览'
})
const inheritDeliveryLabel = computed(() => `跟随资源库（当前：${libraryDeliveryText.value}）`)

/**
 * url 型（`kind === 'url'`）：运行时固定 302 跳转，delivery **完全不起作用** ——
 * 后端只回指针、绝不代抓（服务端去请求那个地址就是 SSRF 原语）。控件禁用。
 */
const deliveryIsUrlKind = computed(() => referencedAsset.value?.kind === 'url')

/**
 * 非位图 mime：后端 `mock.py` 的下发条件是
 * `asset_row.delivery == "attachment" or not is_bitmap_mime(mime)` ——
 * mime 不是位图时**强制下载**，拖到「预览」也没用。
 *
 * 判据用 `isPreviewableImageMime`（与后端白名单 `asset_sniff.IMAGE_MIME_WHITELIST`
 * 有跨语言双向比对断言保证一致），**不自己写 `startsWith('image/')`**：
 * 前缀判定会把 `image/svg+xml` 划进可内联那一侧，而 `nosniff` 只禁止浏览器
 * 「纠正 CT」、**不禁止**它按 CT 去执行 SVG 里的 `<script>` —— 预览渲染在平台
 * 自己的域名下，那就是存储型 XSS。白名单六项里没有 svg，正是为此。
 *
 * ⚠️ 取不到资源时（还没填引用 / 仍在加载 / 拉取失败）也**判为不可预览**：
 * 控件承诺不了它做不到的事。与其让用户先设好「预览」、保存后才发现被强制下载，
 * 不如先不给选，并把原因写在旁边。
 */
const deliveryIsBitmap = computed(() =>
  !!referencedAsset.value && isPreviewableImageMime(referencedAsset.value.mime),
)

/** 整组禁用：只读（公开项目访客），或 url 型（外链固定跳转，选了也没用）。 */
const deliveryControlDisabled = computed(() => !!props.readonly || deliveryIsUrlKind.value)

/** 「预览」这一段单独禁用：外链 / 只读 / 非位图 / 还没取到资源。 */
const deliveryPreviewDisabled = computed(() => deliveryControlDisabled.value || !deliveryIsBitmap.value)

/**
 * 禁用原因。**禁用必须给理由**：一个点不动又不说话的按钮，用户只能猜，
 * 而「我明明拖了预览为什么不生效」正是要避免的误报。
 */
const deliveryDisabledNote = computed(() => {
  if (deliveryIsUrlKind.value) return '外部链接固定跳转，不受预览/下载影响'
  if (props.readonly) return '只读模式下不可修改'
  if (referencedAsset.value && !deliveryIsBitmap.value) {
    return `「${referencedAsset.value.mime || '未知类型'}」不是位图，运行时一律强制下载，预览不生效`
  }
  if (refState.value === 'loading') return '正在读取所引用资源…'
  if (refState.value === 'error') return '读取所引用资源失败，预览/下载判断暂不可用'
  if (refState.value === 'idle') return '正文还不是合法的 asset:<资源ID> 引用，取到资源后才能判断'
  // ⚠️ 2026-10-09 浏览器实测补的分支：接口查得到、但**返回空集**。
  // 那只有两种情形 —— 资源不存在，或**它不属于当前项目**（`listAssets` 带的是
  // 项目 id，跨项目的资源在这里查不到，运行时同样取不到）。
  // 走到这里 referencedAsset 是 null 而状态是 ready，所以上面那几条都不匹配 ——
  // 没有这一句的话，界面会给一个**点不动又不解释**的「预览」，用户无从判断
  // 是自己写错了 id，还是这条引用压根不成立。
  if (!referencedAsset.value) return '引用的资源不存在或不属于当前项目，预览/下载判断不可用'
  return ''
})

function onResponseBodyChange(next: string) {
  form.response_body = next
  schedulePreview()
}

/**
 * 响应格式 → Content-Type 映射（与"格式化/校验/预览"使用同一套语义）
 * 单独提出来：onFormatChange 和首次进入时反向推断都依赖这张表
 */

/**
 * 在响应头里"大小写不敏感"地找 Content-Type 这个 key。
 * - HTTP header key 大小写不敏感（RFC 7230），但 JS 对象 key 严格
 * - 找到返回真实存在的 key（保留用户原始写法）；找不到返回 undefined
 */
function findContentTypeKey(headers: Record<string, any>): string | undefined {
  for (const k of Object.keys(headers || {})) {
    if (k.toLowerCase() === 'content-type') return k
  }
  return undefined
}

/**
 * 切换响应格式时：
 *  1. 更新 responseFormat ref
 *  2. 同步响应头里的 Content-Type；
 *     - 已有任意大小写写法的 Content-Type：原地更新它的 value（保留 key 大小写）
 *     - 没有：以标准写法 "Content-Type" 新增一行
 *  通过整体替换 response_headers 引用，保证 KvEditor 子组件感知到变化。
 */
/** 子页签的方向键/Home/End 导航（APG tablist 口径；Enter/Space 由 button 原生处理）。 */
function onSubTabKeydown(
  e: KeyboardEvent,
  order: string[],
  current: string,
  setActive: (v: string) => void,
) {
  const at = order.indexOf(current)
  let next = at
  if (e.key === 'ArrowRight') next = (at + 1) % order.length
  else if (e.key === 'ArrowLeft') next = (at - 1 + order.length) % order.length
  else if (e.key === 'Home') next = 0
  else if (e.key === 'End') next = order.length - 1
  else return
  e.preventDefault()
  const v = order[next]
  setActive(v)
  document.getElementById(e.currentTarget instanceof HTMLElement ? (e.currentTarget as HTMLElement).id.replace(/-tab-.*$/, `-tab-${v}`) : '')?.focus()
}

function onFormatChange(fmt: string) {
  responseFormat.value = fmt
  // M18：把格式作为 example 的一等公民字段写入；保存后后端会以此为
  // Content-Type 派发依据（前提是用户没显式在响应头里写 Content-Type）。
  // 这条改动是修复"切了 XML 但请求仍返回 JSON"的根因——之前依赖响应头
  // 同步，一旦 key 写错（例如写成 "Content"），后端就走兜底 application/json。
  ;(form as any).response_format = fmt
  // ⚠️ asset 格式**不动 Content-Type**（规格 §9：它的 CT 由具体资源决定）。
  // 原来会掉进下面的兜底分支写出 `application/json` —— 那是纯错误信息：
  // 运行时会忽略显式 CT（§6 的优先级反转只在资源格式上），所以这个头
  // 不会生效，却会让用户在「响应头」里看到一个与实际不符的值，
  // 也会让 syncFormatFromHeaders 的反推落到 json 上（见该函数）。
  // 存量已有的 CT 也**不清掉**：不清是保守的（用户自己填的），而反推侧
  // 已经对 asset 短路，两者不冲突。
  if (!isReverseUnmappableFormat(fmt)) {
    const ct = RESP_FORMAT_TO_CT[fmt] || 'application/json'
    const hdrs: Record<string, any> = { ...((form.response_headers as any) || {}) }
    const existing = findContentTypeKey(hdrs)
    if (existing) {
      hdrs[existing] = ct
    } else {
      hdrs['Content-Type'] = ct
    }
    form.response_headers = hdrs as any
  }
  // ⚠️ 切离「资源」格式 → 把模板级 asset_delivery **清成 null（= 回到继承）**。
  //
  // ## 为什么必须清
  // 这个字段只在资源格式下有意义（`mock.py` 只在 `fmt == "asset"` 时解析引用）。
  // 留着不清的后果不是「多一个无害字段」：用户切到 JSON 又切回来时，那个覆盖会
  // **原地复活**，而他中间已经看过一遍界面、以为设置重置过了 —— 于是又是一条
  // 「我明明什么都没选，它却变了」的报告。
  //
  // ## 为什么条件里有 `!= null`
  // 存量 JSON 模板压根没有这个键，不该因为「切了下格式」就被凭空写一个 null 出去
  // —— 那会给一条与资源无关的模板带上一辈子垃圾字段。已经 null 的更是别碰。
  //
  // ## ★ 这里**只清前端 state，绝不发请求**
  // 用户还没点保存，改个格式不该产生一次写库（那会让「取消编辑」也留下痕迹）。
  // 真正落库是 onSave 把 `toRaw(form)` 整体 PUT，那一刻 payload 里带的是显式的
  // `asset_delivery: null` —— 后端 `exclude_unset` 下这是「设为继承」而不是「没改」。
  // 所以这里**不需要**自己调接口，加一条就等于多一条绕过保存的写路径。
  if (fmt !== 'asset' && (form as any).asset_delivery != null) {
    (form as any).asset_delivery = null
  }
  // 切换格式后立即按新格式重跑预览+校验（防抖 400ms 内合并），
  // 否则问题列表和预览还停在旧格式的结果上，得手动点格式化才刷新。
  schedulePreview()
}

/**
 * 反向推断：从已有的 Content-Type 反推 responseFormat。
 * 用在首次进入 example / 切换 example 时，确保 tab 高亮跟数据一致。
 * 找不到任何映射时不动 responseFormat（保留上一轮选择 / 默认 json）。
 */
function syncFormatFromHeaders() {
  // ⚠️ 2026-10-09：判定逻辑搬进 `utils/assetLibrary.ts::resolveFormatOnLoad`。
  //
  // 搬动理由（实测，不是推测）：原先它内联在这里，而测试运行器**无法 import
  // .vue**（没有 SFC 编译），于是「把短路条件 `|| RESP_FORMAT_TO_CT[fmtField]`
  // 去掉」这条变异全绿逃逸 —— 而去掉的后果是存量 json 模板遇到用户手填的
  // `Content-Type: application/xml` 时，tab 被拨到 xml，**格式被悄悄改掉**。
  // 现在它是纯函数，值断言盯得住。
  const next = resolveFormatOnLoad(
    (form as any).response_format,
    form.response_headers as Record<string, unknown> | null | undefined,
  )
  if (next) responseFormat.value = next
}

function onFormatBody(opts: { silent?: boolean } = {}) {
  const silent = !!opts.silent
  const notify = {
    success: (msg: string) => { if (!silent) ElMessage.success(msg) },
    warning: (msg: string) => { if (!silent) ElMessage.warning(msg) },
    error: (msg: string) => { if (silent) console.warn("[ExampleEditor] 自动格式化：", msg); else ElMessage.error(msg) },
  }
  const body = form.response_body || ''
  const fmt = responseFormat.value
  if (!body.trim()) {
    notify.warning('模板为空')
    return
  }
  try {
    if (fmt === 'json') {
      // ⚠️ 裸数字优先短路（2026-10-12 用户报的科学计数法 bug）：23 位整数是合法 JSON
      //    number，parse→stringify 一趟按 IEEE 754 重排会变成 1.23e+21。
      //    判定函数与另外两处编辑器共用一份（utils/codeFormat.ts::isBareNumber）。
      // 不是合法 JSON 时（多半是文本里带 ${} 模板表达式）退化成只去首尾空白，
      //    并照旧报成功 —— 用户点的是「格式化」这个动作，不是「必须是 JSON」。
      // ⚠️ 保精度美化：不用 JSON.stringify(JSON.parse(x), null, 2) —— 那一趟会把
      //    20 位以上的整数换成科学计数法，对象里的长数字也一样（RESULTMSG 实测）。
      let result = body.trim()
      if (!isBareNumber(result)) {
        try {
          JSON.parse(result) // 验合法性
          result = prettyJsonLossless(result)
        } catch {
          result = body.trim()
        }
      }
      form.response_body = result
      notify.success('已格式化')
    } else if (fmt === 'xml') {
      // 复用 formatXml：叶子节点合并一行，不断开 <code>0</code> 这类行内元素
      form.response_body = formatXml(body)
      notify.success('已格式化')
    } else if (fmt === 'html') {
      // 复用 formatXml（含 HTML 空元素处理）：叶子节点合并一行
      form.response_body = formatXml(body)
      notify.success('已格式化')
    } else {
      form.response_body = body.trim()
      notify.success('已格式化')
    }
  } catch (e: any) {
    notify.error(`格式化失败：${e?.message || e}`)
  }
}

/**
 * 预览请求被 axios reject 时，尽量把真实原因（HTTP 状态 + 后端消息 / 422
 * detail / 网络错误）抠出来给用户看，而不是一句笼统的"预览接口请求失败"。
 * 同时把完整 reason 打到控制台，便于排查偶发的请求失败。
 */
function previewRejectError(reason: any): { code: string; message: string; path?: string | null } {
  console.error('[ExampleEditor] 预览请求被拒绝', reason)
  const status = reason?.response?.status
  const data = reason?.response?.data
  const detail = data?.detail
  const detailMsg = Array.isArray(detail)
    ? detail[0]?.msg ?? ''
    : typeof detail === 'string'
      ? detail
      : ''
  const msg =
    data?.message ||
    detailMsg ||
    (typeof data === 'string' ? data : '') ||
    reason?.message ||
    '未知原因'
  return {
    code: 'request_failed',
    message: status ? `预览请求失败（HTTP ${status}）：${msg}` : `预览请求失败：${msg}`,
  }
}

async function runPreview() {
  const tpl = form.response_body ?? ''
  // ⚠️ abort 必须在空模板早退**之前**（第 86 轮审计 D3）：
  // 否则在途的慢预览（0.2~1.5s）落地后会把旧模板的 marker 重新画回去，
  // 竞态下「清空后重开弹窗又出现红线」。
  previewAbort?.abort()
  previewAbort = null
  if (!tpl.trim()) {
    preview.value = { ok: true, mode: 'text', output: '' }
    issues.value = []
    // ⚠️ 必须走统一的 applyMarkersToEditors（第 85 轮审计 B）：
    // 原来只清卡内编辑器，没更新 lastMarkers / suppressedParseCount，
    // 于是「弹窗里把内容删空」→ 卡内 0 条、弹窗仍 1 条；
    // 关掉再打开还会把旧红线经 @opened 重放回来（连卡内也被污染）。
    lastMarkers.value = []
    suppressedParseCount.value = 0
    pendingSaveTpl.value = null
    applyMarkersToEditors()
    return
  }
  // （在途请求已在函数开头 abort 过，这里只需建新的）
  const abort = new AbortController()
  previewAbort = abort
  // 用**计数**而不是 bool（第 89 轮自查）：连续快速输入时会有多轮并发，
  // 单个 bool 会被先结束的那一轮 finally 清掉，导致后一轮被当成"不在途"。
  previewInFlight.value += 1
  try {
    // M10-B：preview 与 validate 并行跑，markers 合并显示
    //   - preview 反映"实际渲染时会不会失败"，含表达式求值错误
    //   - validate 反映"模板结构是否合法"，含 JSON 解析、$if/$switch 形状等
    // 两者侧重不同：纯静态错误（比如多写个逗号）validate 能命中；
    // 动态错误（比如 ${undefined_fn()}）只有 preview 才能看到。
    const [previewRes, validateRes] = await Promise.allSettled([
      // 预览与校验都用 auto，由后端嗅探内容类型——XML/HTML/TXT 模板在 JSON 页签下
      // 若强制 json 会报 json_parse_error 整行红线（2026-09-20 实证），而后端本就
      // 支持嗅探回退。页签仅决定展示分区与保存的 response_format，不参与本次调用
      //（preview.value.mode 无任何消费，展示分区看 responseFormat）。
      // silent 让偶发失败不再触发全局 ElMessage，统一由下面的 previewRejectError 展示真因。
      previewTemplate({
        template: tpl,
        mode: 'auto',
        // 与真跑的 Content-Type 判据同源（含用户在响应头里显式覆盖 CT 的情况）
        is_json: effectiveIsJson.value,
        // asset 格式真跑**不渲染**、只做严格解析，预览必须同语义
        format: responseFormat.value,
        // 原始响应头交给后端推算 CT→is_json（前端自算在模板渲染/空串/禁用行上对不齐）
        response_headers: (form.response_headers || {}) as Record<string, unknown>,
        request: requestCtx.value,
        // project_id 只用于读该项目的**项目级持久变量**，让
        // ${vars.global.*} 在编辑器里直接渲染得出来（不必每次点「试一试」）。
        // 没有项目上下文时不传。
        project_id: props.projectId || null,
        // api_id 用于读**本接口**的接口级持久值喂 ${vars.interface.*}。
        // 不给它，预览会把接口级值当项目级渲染、同时把正确的
        // ${vars.interface.X} 判成未定义 —— 两个结论都与真跑相反，用户会照
        // 预览去"修"一个本来正确的模板（2026-10-14 一期返工）。
        api_id: props.modelValue?.api_id ?? null,
      }, { silent: true, signal: abort.signal }),
      validateTemplate({ template: tpl, mode: 'auto' }, { silent: true, signal: abort.signal }),
    ])

    const previewData =
      previewRes.status === 'fulfilled'
        ? previewRes.value.data
        : abort.signal.aborted
          // 被我们自己 abort：不是错误，别把"preview failed"画成一条红线。
          //
          // ⚠️ 这里**不能**沿用旧的 `preview.value`（2026-10-18 第 3 轮审计 P1-2）：
          // 用户打字中途的预览几乎必然是失败态，于是上一轮的 `previewData.error`
          // 会被原样交给 `syncCombinedMarkers`。而 `issues.value = validateIssues`
          // 是**整体替换**（带行号的 validate marker 会正确清掉），唯独这条
          // **无行号**的 preview 红线没人清 —— 用户已修好模板，只要不再打字，
          // 那条"变量未定义 x"就一直钉在编辑器里。
          // 清成"没有错误、也没有新输出"的中性态，等下一轮真实结果来覆盖。
          // ok=false 且 error=null：预览区走"预览加载中…"分支，
          // 而不是假装这一轮成功、给一个空输出。
          ? { ok: false, mode: 'auto', error: null }
          : ({ ok: false, mode: 'auto', error: previewRejectError(previewRes.reason) } as PreviewResult)
    // ⚠️ 第 87 轮审计 N3（D3 的残留）：`abort` 只中和了 preview 结果，
    // 而 `Promise.allSettled` 要**两个都 settle** 才返回 —— validate 通常几十毫秒就
    // fulfilled，preview 慢（渲染子进程 0.2~1.5s）。用户清空模板 → 空分支同步 abort+清空
    // → 迟到的这里仍把**旧模板的 validate issues** 写回 `issues` 并画回红线，
    // 再经 `lastMarkers` 被 @opened 重放。所以这里必须先看 abort 信号。
    if (abort.signal.aborted) {
      issues.value = []
      lastMarkers.value = []
      suppressedParseCount.value = 0
      applyMarkersToEditors()
      return
    }
    preview.value = previewData

    const validateIssues =
      validateRes.status === 'fulfilled' ? validateRes.value.data.issues : []
    // 把后台校验问题写到右下角问题列表（与点"校验"按钮一致）
    issues.value = validateIssues

    syncCombinedMarkers(previewData, validateIssues, tpl)
  } catch {
    preview.value = {
      ok: false,
      mode: 'auto',
      error: { code: 'request_failed', message: '预览接口请求失败' },
    }
  } finally {
    // 在途计数递减（N6-4）：无论成功/失败/提前 return 都要减
    previewInFlight.value = Math.max(0, previewInFlight.value - 1)
  }
}

/**
 * 把 validate + preview 错误合并成 monaco markers。
 *
 * 显示与否交给 `utils/previewMarkers.filterMarkersForDisplay`（纯函数、有单测）。
 *
 * 合并策略：
 *   - validate 的每条 issue 单独一条 marker
 *   - 如果 preview 也失败：再加一条 preview 错误 marker（多半是表达式/
 *     渲染期错误，validate 抓不到）
 *   - 完全干净时清空，避免上一轮的红线残留
 */
function syncCombinedMarkers(
  previewData: PreviewResult | null,
  validateIssues: ValidateIssue[],
  previewedTpl: string,
) {
  if (!editorRef.value) return
  // 统一一个本地形状，line/column 全部允许 undefined；TemplateEditor.setMarkers
  // 内部会再做默认值处理。
  type LocalMarker = {
    severity: 'warning' | 'error'
    message: string
    code?: string
    line?: number
    column?: number
    endLine?: number
    endColumn?: number
  }
  const markers: LocalMarker[] = validateIssues.map((i) => ({
    severity: i.level === 'warning' ? 'warning' : 'error',
    message: (i.line ? `第 ${i.line} 行 ` : '') + i.message + (i.path ? `  @ ${i.path}` : ''),
    line: i.line ?? undefined,
    column: i.column ?? undefined,
    endLine: i.end_line ?? undefined,
    endColumn: i.end_column ?? undefined,
    code: i.code,
  }))

  if (previewData && !previewData.ok && previewData.error) {
    const e = previewData.error
    const dup = markers.some(
      (m) => m.code === e.code && m.message.includes(e.message),
    )
    if (!dup) {
      markers.push({
        severity: 'error',
        message: e.message + (e.path ? `  @ ${e.path}` : ''),
        code: e.code,
      })
    }
  }

  // 预览成功 = 模板**确实能渲染**。此时把 error 级 marker 全部丢掉，只留 warning。
  //
  // 典型场景（用户 2026-10-21 反馈）：`"EBELN": 410${random_float(0,1,4)}004306`
  // 把 `${...}` 写在引号外 —— 原始文本不是合法 JSON，validate 报 JSON 语法错，
  // 但渲染后是合法数字，预览完全成功。这种"红线"只会误导用户去改一个没问题的模板。
  // 预览失败时仍然全部展示（那才是真有问题）。
  // 显示哪些 marker 由纯函数决定（可单测，见 utils/previewMarkers.ts）：
  // 只抑制「模板文本不是合法 JSON」且「渲染结果本身是合法 JSON」的误报；
  // `orphan_branch_key` / `set_not_first` / `sibling_key_dropped` 这类
  // 引擎静默丢键的 error 永远保留（preview 看不到它们，validate 才有）。
  const visible = filterMarkersForDisplay(
    markers,
    { ok: previewData?.ok, mode: previewData?.mode, output: previewData?.output },
    responseFormat.value,
  )

  // asset 格式：引用语法合法但**资源不存在**时，真跑会 500（invalid_asset_body），
  // 而 preview 只做语法解析 → 绿。前端已经查过资源（referencedAsset），据此补一条红线
  // （第 89 轮审计 N7-6，既有缺陷）。
  // ⚠️ 抑制计数必须在 push **之前**算（第 90 轮自查）：push 会改变 visible.length，
  // 算在后面会让「被抑制的 parse 错」计数偏小（甚至为 0），琥珀提示就不出现了。
  const suppressedCount = markers.length - visible.length
  if (isBinaryFormat.value && refState.value === 'ready' && !referencedAsset.value) {
    visible.push({
      severity: 'error',
      message: '引用的资源不存在或已被删除，真跑会 500',
      code: 'invalid_asset_body',
    } as MarkerForEditor)
  }
  lastMarkers.value = visible as MarkerForEditor[]
  suppressedParseCount.value = suppressedCount
  applyMarkersToEditors()
  // 在途时点过保存 → 现在结果到了，补一次告警（否则这次保存的"仍有错误"提示永不出现）
  if (pendingSaveTpl.value !== null && pendingSaveTpl.value === previewedTpl) {
    pendingSaveTpl.value = null
    const errCount = visible.filter((m) => m.severity === 'error').length
    if (errCount > 0) {
      ElMessage.warning({
        message: `刚才保存的模板仍有 ${errCount} 处错误，真跑可能失败，请按编辑器红线修正`,
        duration: 5000,
      })
    }
  }
}

/** 把 `lastMarkers` 下发给卡内 + 放大弹窗两个编辑器（弹窗实例可能还没建） */
function applyMarkersToEditors() {
  const list = lastMarkers.value
  for (const ed of [editorRef.value, expandEditorRef.value]) {
    if (!ed) continue
    if (list.length === 0) ed.clearMarkers()
    else ed.setMarkers(list)
  }
}

async function onSave(opts: { silent?: boolean; source?: 'manual' | 'ai_apply' } = {}) {
  if (props.readonly) {
    ElMessage.warning('公开项目仅项目成员可编辑')
    return
  }
  saving.value = true
  try {
    // 保存前自动格式化（静默）：JSON 美化缩进；含 ${} 模板表达式
    // 无法标准解析时保持原文，不阻断保存
    // 2026-10-22 P3-4/P2-1：只在用户真的改过正文时格式化。存量 >1MB 或
    // 600KB~1MB 的紧凑 JSON 若被“保存前美化”改动，后端会把用户没改过的
    // 大模板判成“改大了”而 400；未改正文时整表单原样回传，改个名字仍能保存。
    // 用户真编辑了正文则照常格式化/提交，由后端给出明确的上限错误。
    if ((form.response_body || '') !== loadedBody) {
      onFormatBody({ silent: true })
    }
    const payload = toRaw(form)
    // ⚠️ 快照必须在 `await` **之前**取（第 92 轮审计 N9-4）：保存请求在途时
    // 用户仍可继续编辑（saving 不锁编辑器），`await` 之后读 `form` 拿到的是
    // **未保存的新文本** → 落地时版本比对会把告警指向错误版本。
    const savedTplSnapshot = form.response_body || ''
    const resp = await updateExample(payload.id, payload, opts.source, latestVersion.value)
    const data = resp.data
    const etag = String(resp.headers?.etag || '').replace(/"/g, '')
    if (etag && Number.isFinite(Number(etag))) latestVersion.value = Number(etag)
    // silent：被「保存并试一试/填入并保存」等复合动作复用时不弹本提示，
    // 由调用方弹一个带完整语义的提示（避免双弹窗，2026-08-31 用户反馈）
    if (!opts.silent) {
      ElMessage.success(`模板「${form.name || ''}」已保存`)
      // 审计 Q2：保存**不拦**坏模板（允许存草稿是刻意的），但至少要提醒 ——
      // 否则用户看到"已保存"以为没问题，真跑才 500。
      const errCount = lastMarkers.value.filter((m) => m.severity === 'error').length
      if (previewTimer || previewInFlight.value > 0) {
        // 结果还没回来：不要用陈旧计数（粘贴后立刻保存是常见路径）
        pendingSaveTpl.value = savedTplSnapshot
        ElMessage.info({ message: '正在校验最新模板，结果稍后看编辑器红线', duration: 3000 })
      } else if (errCount > 0) {
        ElMessage.warning({
          message: `模板仍有 ${errCount} 处错误，已保存；真跑可能失败，请按编辑器红线修正`,
          duration: 5000,
        })
      }
    }
    // 先把服务器返回值合入 form，再用 form 当前状态做 snapshot，
    // 保证 snapshot 的属性顺序与 form 一致，避免对比误判为有修改
    Object.assign(form, data)
    loadedBody = data.response_body || ''
    savedSnapshot = snapshotOf(toRaw(form))
    emit('saved', data)
  } finally {
    saving.value = false
  }
}

/**
 * M14：用上方「模拟请求上下文」里的 headers + query 做一次命中测试。
 *
 * 关键判断：
 * - 用 saved 后的 example id 调后端（exampleId）；如果当前有未保存修改，
 *   后端拿到的还是上次保存的 match_headers/match_query，结果可能与
 *   屏幕上正在编辑的不一致 —— 给用户一个温和提示，让他先保存
 * - 把 requestCtx 里复杂结构（path_params/body）有意忽略：本接口只看
 *   header/query 是否被满足，避免把 UI 上的杂项数据传过去引发误解
 */
/**
 * 切换延迟策略时补齐字段默认：
 *   - none          清空 min/max
 *   - fixed         缺失时给 0
 *   - random_range  缺失时给 0/1000
 * 同步把 response_delay 维持成 delay_min（fixed）或 0（其它），让兼容字段
 * 在后端也保持一份合理值。
 */
function onDelayStrategyChange(v: string) {
  switch (v) {
    case 'none':
      form.delay_min = null
      form.delay_max = null
      form.response_delay = 0
      break
    case 'fixed':
      if (form.delay_min == null) form.delay_min = 0
      form.delay_max = form.delay_min
      form.response_delay = form.delay_min || 0
      break
    case 'random_range':
      if (form.delay_min == null) form.delay_min = 0
      if (!form.delay_max) form.delay_max = 1000
      form.response_delay = 0
      break
  }
}

/** 「弱网典型值」快捷：填入业界常用的 800~3000ms 移动弱网仿真 */
function applyWeakNetworkPreset() {
  form.delay_min = 800
  form.delay_max = 3000
}

function onInsertSnippet(snippet: string) {
  // 如果编辑器已经初始化，把片段插到光标处；否则降级到追加末尾。
  if (editorRef.value) {
    editorRef.value.insert(snippet)
  } else {
    form.response_body = (form.response_body || '') + snippet
  }
  schedulePreview()
}

/**
 * 函数库抽屉关闭后把焦点交还给响应体模板编辑器，用户不点鼠标就能接着敲模板。
 *
 * 为什么等 closed 事件、且要调两次 focus：
 *  - 抽屉可见性一 false，element-plus 的 focus-trap 立刻 stopTrap()，把焦点
 *    tryFocus 回"打开抽屉的那个按钮"（实测点击后 ~50ms 就发生）；
 *  - closed 是关闭动画结束后才发，晚于上面那次抢焦点，所以能覆盖它；
 *  - 但 monaco 在"抽屉刚隐藏"这一帧的 focus() 可能不生效（编辑器可见性判定
 *    滞后一帧），实测同步调完 activeElement 还停在按钮上，下一帧再调才落稳。
 * 稳定态下 editor.focus() 是同步生效的，多这一次调用不花钱，只买保险。
 */
function focusTplEditor() {
  editorRef.value?.focus()
  nextTick(() => editorRef.value?.focus())
}

// 第一次进编辑器立刻预览一次
schedulePreview()

// 父组件切换 example 时重置本组件状态
watch(
  () => props.modelValue,
  (next) => {
    Object.assign(form, next)
    loadedBody = next.response_body || ''
    preview.value = null
    issues.value = []
    // 反推 responseFormat：让"返回格式"和响应头里的 Content-Type 一致
    syncFormatFromHeaders()
    schedulePreview()
    // modelValue 变化时同步路由匹配条件
    initMatchConditions()
    // ⚠️ `Object.assign` **不会删除**目标上多出来的键：从一条 asset 模板
    // （asset_delivery='inline'）切到一条 JSON 模板（后端没这个键 → undefined），
    // 赋值覆盖不了「目标上原本就有」的值，于是上一条模板的覆盖会**跟着走**，
    // 保存时写进一条与资源无关的模板。缺键一律显式归位成 null（= 继承）。
    if ((next as any).asset_delivery === undefined) {
      (form as any).asset_delivery = null
    }
    // 所有 form 修改完成后再取 snapshot，作为新的干净基线
    savedSnapshot = snapshotOf(toRaw(form))
  },
)

/**
 * 全局快捷键：⌘/Ctrl+S 触发保存。
 *
 * - 仅在编辑器挂载期间生效；卸载时移除监听，避免离开后还拦截浏览器原生
 *   "保存网页"
 * - 即使不 dirty 也会阻断浏览器默认行为：在 mock 平台里"保存网页"几乎
 *   没有意义，拦掉更好
 */
function onKeyDown(e: KeyboardEvent) {
  // Esc 关掉「实时预览（放大）」浮层：与「放大编辑」el-dialog 的 Esc 语义对齐。
  // ① 只在浮层开着时吃这次按键；② 有 Element Plus 弹层**压在浮层上面**时礼让给它
  //    （否则一次 Esc 关两层，审计实测过；层级比较见 elDialogLayerAbovePreview）；
  // ③ 不 preventDefault，别处想收 Esc 照收。
  if (e.key === 'Escape' && previewZoomed.value && !elDialogLayerAbovePreview()) {
    previewZoomed.value = false
    return
  }
  const isSave = (e.metaKey || e.ctrlKey) && (e.key === 's' || e.key === 'S')
  if (!isSave) return
  e.preventDefault()
  if (!saving.value && hasUnsavedChanges()) onSave()
}

/**
 * 离开页面（关闭/刷新/导航）时若有未保存修改，触发浏览器原生确认弹窗。
 * 注意浏览器只看 returnValue 是否被设置，不会展示自定义文案。
 */
function onBeforeUnload(e: BeforeUnloadEvent) {
  if (hasUnsavedChanges()) {
    e.preventDefault()
    e.returnValue = ''
  }
}

onMounted(() => {
  window.addEventListener('keydown', onKeyDown)
  window.addEventListener('beforeunload', onBeforeUnload)
  startAiNotify()
  // 首次挂载：根据已有 Content-Type 反推格式 tab
  syncFormatFromHeaders()
  // 换行记忆态下发（monaco 未就绪时 TemplateEditor 侧排队，挂载后补下发）
  applyWrap()
})
onBeforeUnmount(() => {
  stopAiNotify()
  window.removeEventListener('keydown', onKeyDown)
  window.removeEventListener('beforeunload', onBeforeUnload)
  // AI 覆盖确认弹窗还开着就卸载（切路由/关外层抽屉）时，el-dialog 随组件树
  // 一起销毁，close 不触发 → 存起来的 resolve 永不调用 →
  // await confirmAiApply(...) 永久挂起：不保存、不报错、无任何提示。
  // 卸载时按「用户没确认」收口，调用方走取消分支。
  if (aiCompareResolve) {
    aiCompareResolve(false)
    aiCompareResolve = null
  }
})

// 通过 defineExpose 把 hasUnsavedChanges / onSave / saving 暴露给父组件，
 // 父组件的「保存」按钮与离开确认统一调用按需对比
defineExpose({ hasUnsavedChanges, onSave, saving, openTry: onOpenTry })
</script>

<style scoped>
.example-editor {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.ee-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  row-gap: 8px;
  padding: 6px 12px;
  border-bottom: 1px solid #ebeef5;
  overflow: hidden;
}

.meta-form :deep(.el-form-item) { margin-bottom: 0; margin-right: 14px; flex-shrink: 0; }
/* 「名称」默认保持原来的 150px 定宽：宽屏下铺满整行反而不像「名称」字段。 */
.meta-name-input { width: 150px; }
/* 窄屏改让它独占一行并铺满，把「状态码/延迟」挤到第二行并排 ——
   实测 800px 视口、容器 354px：死白 227px → 62px，且总高度不变（仍两行）。
   注意只能限窄屏用 flex-basis:100%：它在任何宽度下都会让后两项换行。 */
@media (max-width: 900px) {
  .meta-form :deep(.el-form-item:first-child) { flex: 1 1 100%; min-width: 0; max-width: none; }
  .meta-name-input { width: 100%; }
}
.meta-form :deep(.el-form-item:last-child) { margin-right: 0; }
/* 窄分栏兜底：只允许整项换到第二行（延迟整坨一起下去），行与行左对齐、垂直居中 */
.meta-form { display: flex; align-items: center; align-content: flex-start; flex-wrap: wrap; row-gap: 8px; gap: 0; flex: 1; min-width: 0; }

.ee-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
}

.ee-left {
  padding: 12px 16px 24px;
  display: flex;
  flex-direction: column;
}

.ee-right { border-left: 1px solid #ebeef5; }

/* 模板级「预览/下载」三段控件（仅资源格式出现，紧跟格式单选组之后）。
 * 竖线分隔 + 一点左间距：不加的话它会和格式 tab 糊成一条 8 连段的按钮墙，
 * 用户分不清「切格式」和「切这一条模板的下发方式」是两种操作。 */
.tpl-delivery-wrap {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  margin-left: 10px;
  padding-left: 10px;
  border-left: 1px solid #dcdfe6;
  vertical-align: middle;
}
/* 三段控件字号比格式 tab 再小一档：它是更细一级的设置，不该与格式 tab 抢眼。 */
.tpl-delivery-switch :deep(.el-radio-button__inner) { font-size: 11px; padding: 5px 9px; }
/* 禁用理由就地显示，不走 tooltip：这三段控件在小号下 tooltip 很难命中，
 * 而「为什么点不动」正是用户此刻最需要的信息。 */
.tpl-delivery-note {
  font-size: 11px;
  color: #909399;
  line-height: 1.4;
  max-width: 260px;
}

/* 两层页签（Postman 风格）：顶层 el-tabs + 页内 segmented 子切换。
 * 子切换用 v-show 显隐（非 v-if），Monaco / KvEditor 实例常驻不重建；
 * el-tab-pane 开 lazy，未进过的页签不初始化 Monaco。 */
.ee-tabs { padding: 0 4px; }
.ee-tabs :deep(.el-tabs__header) { margin-bottom: 10px; }
/* 与卡片标题（13px）对齐：顶层页签默认 14px 在本卡偏大 */
.ee-tabs :deep(.el-tabs__item) { font-size: 13px; }
/* ---- 第 53 轮：子页签（浅色页面上，与主 el-tabs 同色） ---- */
.ee-sub-tabs {
  display: flex;
  gap: 2px;
  align-items: flex-end;
  border-bottom: 1px solid var(--el-border-color-lighter);
  margin-bottom: 10px;
}
.ee-sub-tab {
  border: 0;
  border-bottom: 2px solid transparent;
  background: none;
  cursor: pointer;
  font: inherit;
  font-size: 13px;
  font-weight: 600;
  color: #606266;
  padding: 6px 12px;
  border-radius: 6px 6px 0 0;
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.ee-sub-tab:hover { color: #303133; }
.ee-sub-tab.is-on {
  color: var(--mp-color-primary, #2563eb);
  border-bottom-color: var(--mp-color-primary, #2563eb);
}
/* 计数徽标：固定宽高 + 空值占位，切组时页签宽度不跳 */
.ee-cnt {
  min-width: 20px;
  height: 17px;
  box-sizing: border-box;
  display: inline-grid;
  place-items: center;
  padding: 0 5px;
  font-size: 11px;
  font-weight: 600;
  color: #909399;
  background: #f0f2f5;
  border: 1px solid #e4e7ed;
  border-radius: 999px;
  line-height: 1;
}
.ee-sub-tab.is-on .ee-cnt {
  color: var(--mp-color-primary, #2563eb);
  background: #ecf3ff;
  border-color: #c6dcff;
}
.ee-cnt.is-blank { visibility: hidden; }
/* ---- 卡头部内的「响应头 / 响应体」页签（第 55 轮合并进同一张卡） ---- */
.ee-sub-tabs--in-card {
  border-bottom: 0;
  margin-bottom: 0;
}
.ee-sub-tabs--in-card .ee-sub-tab { color: #9ca3af; }
.ee-sub-tabs--in-card .ee-sub-tab:hover { color: #ececec; }
.ee-sub-tabs--in-card .ee-sub-tab.is-on { color: #9cdcfe; border-bottom-color: #9cdcfe; }
.ee-sub-tabs--in-card .ee-cnt { color: #9ca3af; background: #2a2a2a; border-color: #3a3a3a; }
.ee-sub-tabs--in-card .ee-sub-tab.is-on .ee-cnt {
  color: #9cdcfe;
  background: #22323d;
  border-color: #3f5a6b;
}
/* 卡内标题（响应头）：深色卡上要浅字。
   用复合选择器提高特异性 —— 只写 .ee-card-title--in-card 与 .ee-card-title 同级，
   而后者在样式表里更靠后，会把它盖回去（实测标题仍是 #303133，深底上看不见）。 */
.ee-card-title.ee-card-title--in-card { color: #e8e8e8; margin-bottom: 8px; }
.ee-card-title.ee-card-title--in-card .ee-card-hint { color: #8a8a8a; }
/* 响应头面板现在在深色卡内，原来挂在 .ee-card-dark 下的深色口径要跟过来 */
#ee-resp-pane-h {
  --el-fill-color-blank: #262626;
  --el-input-bg-color: #262626;
  --el-input-border-color: #3e3e3e;
  --el-input-text-color: #d4d4d4;
  --el-input-placeholder-color: #7a7a7a;
  --el-text-color-regular: #d4d4d4;
  --el-border-color: #3e3e3e;
}
#ee-resp-pane-h :deep(.el-input__wrapper) {
  box-shadow: none !important;
  border: 1px solid #3e3e3e;
  background: #262626;
}
#ee-resp-pane-h :deep(.el-input__inner) { color: #d4d4d4; }
/* 第 66 轮：让黑色卡片**跟着窗口撑满**（用户：全屏后编辑体可以适当放大）。
   链路：.ee-body(flex:1) → .ee-left → .el-tabs → .el-tabs__content → .el-tab-pane → .code-card
   逐层给高度，卡片用 flex 列布局，编辑器吃剩余空间、预览固定在下。
   min-height 兜底：窗口太矮时仍按 460 起步、由 .ee-body 滚动。 */
.ee-left :deep(.el-tabs) {
  display: flex;
  flex-direction: column;
  height: 100%;
}
.ee-left :deep(.el-tabs__content) {
  flex: 1;
  min-height: 0;
}
.ee-left :deep(.el-tab-pane) { height: 100%; }
.ee-left :deep(.code-card) {
  height: 100%;
  display: flex;
  flex-direction: column;
}
.ee-left :deep(.code-card__editor) {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

/* 实时预览放大（第 68 轮重做）：按钮在**标题行**（图标），内容在独立浮层里。
   原来按钮在内容区、跟着滚动看不见；浮层也没有标题栏，样式不像"预览"。 */
.preview-modal {
  position: fixed;
  inset: 6vh 8vw;
  z-index: 3000;
  display: flex;
  flex-direction: column;
  background: #1e1e1e;
  border: 1px solid #3e3e3e;
  border-radius: 12px;
  box-shadow: 0 18px 48px rgba(0, 0, 0, 0.55);
  overflow: hidden;
}
.preview-modal__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 10px 14px;
  border-bottom: 1px solid #3e3e3e;
  font-size: 13px;
  font-weight: 600;
  color: #e8e8e8;
}
.preview-modal__close {
  border: 0;
  background: none;
  color: #9ca3af;
  cursor: pointer;
  display: inline-flex;
  /* 图标本身就是按钮的全部内容，所以必须给它一个**有形的**点击区：
     原来只写 padding:2px，图标一旦没解析出来（未 import）按钮就是 0 尺寸，
     连"这里有个看不见的按钮"都点不到。26px 与 el-dialog 的 ✕ 同量级。 */
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  padding: 0;
  border-radius: 6px;
  font-size: 16px;
  transition: background-color 0.15s, color 0.15s;
}
.preview-modal__close:hover { color: #ffffff; background: rgba(255, 255, 255, 0.1); }
.preview-modal__close:focus-visible { outline: 2px solid #409eff; outline-offset: 1px; }
.preview-modal__body {
  flex: 1;
  min-height: 0;
  /* ⚠️ 审计实测：浮层里曾有**两个都在滚**的容器 —— 这个 body(665/673) 和
     .mp-body-box(657/3235)，用户看到两条滚动条。外层改为不滚，只让内容框滚。 */
  overflow: hidden;
  padding: 14px;
  display: flex;
  flex-direction: column;
}
/* 浮层里的预览内容铺满，不再受 120~240px 限高。
   ⚠️ BodyPreviewBox 的 max-height 是**内联 style**（:style="{ maxHeight }"），
   普通类选择器压不过它，必须 !important。 */
.preview-modal__body,
.preview-modal__body .preview-output {
  height: 100%;
}
.preview-modal__body .mp-body-box {
  max-height: none !important;
  height: 100%;
}

/* 第 66 轮：让黑色卡片**跟着窗口撑满**（用户：全屏后编辑体可以适当放大）。
   链路：.ee-body(flex:1) → .ee-left → .el-tabs → .el-tabs__content → .el-tab-pane → .code-card
   逐层给高度，卡片用 flex 列布局，编辑器吃剩余空间、预览固定在下。
   min-height 兜底：窗口太矮时仍按 460 起步、由 .ee-body 滚动。 */
.ee-left :deep(.el-tabs) {
  display: flex;
  flex-direction: column;
  height: 100%;
}
.ee-left :deep(.el-tabs__content) {
  flex: 1;
  min-height: 0;
}
.ee-left :deep(.el-tab-pane) { height: 100%; }
.scenario-pane { padding: 14px; display: flex; flex-direction: column; gap: 12px; }
.scenario-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.scenario-label { color: var(--el-text-color-regular); font-size: 13px; white-space: nowrap; }
.scenario-hint { color: var(--el-text-color-secondary); font-size: 12px; line-height: 1.5; }
.state-row { padding: 4px 0; border-bottom: 1px dashed var(--el-border-color-lighter); }
.ee-left :deep(.code-card) {
  height: 100%;
  display: flex;
  flex-direction: column;
}
.ee-left :deep(.code-card__editor) {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

/* 实时预览放大（第 65 轮）：浮层铺开，不再受 120~240px 限高 */
.preview-output { position: relative; }
.preview-zoom {
  position: absolute;
  top: 2px;
  right: 4px;
  z-index: 3;
  font-size: 11px;
  line-height: 1;
  padding: 4px 8px;
  border-radius: 4px;
  border: 1px solid #3e3e3e;
  background: #262626;
  color: #9ca3af;
  cursor: pointer;
}
.preview-zoom:hover { color: #ffffff; border-color: #4a4a4a; }
.preview-output.is-zoomed {
  position: fixed;
  inset: 8vh 8vw;
  z-index: 3000;
  background: #1e1e1e;
  border: 1px solid #3e3e3e;
  border-radius: 12px;
  padding: 16px;
  overflow: auto;
  box-shadow: 0 18px 48px rgba(0, 0, 0, 0.55);
}

/* 第 64 轮：前置/后置步骤两张卡高度统一。
   两页内容不一样（前置的说明有 3 行、后置 1 行），实测卡片 215 vs 195，
   切页签时高度会跳。给一个共同的最小高度，谁都不会比它矮。 */
.ee-left :deep(.ad-steps-pane) { min-height: 260px; }

/* 第 62 轮：响应头与「匹配条件」视觉对齐 ——
   表格 + 新增按钮装进**同一个圆角灰边容器**（匹配条件那边是 .ee-match-group），
   表头/边框/输入框文字色同一套口径。 */
#ee-resp-pane-h :deep(.kv-editor) {
  border: 1px solid #3e3e3e;
  border-radius: 8px;
  padding: 10px 12px 6px;
  background: #262626;
}
#ee-resp-pane-h :deep(.kv-table) { background: transparent; }
#ee-resp-pane-h :deep(.kv-table th) {
  background: #2a2a2a;
  color: #9ca3af;
  border-color: #3e3e3e;
}
/* 「+ 新增」做成框内最后一行（与匹配条件同款）：无自身边框/圆角、等宽、居中，
   外框由 .kv-editor 统一提供，线条才连贯。 */
#ee-resp-pane-h :deep(.kv-editor > .el-button) {
  width: 100%;
  margin: 0;
  border: 0;
  border-radius: 0;
  /* 与匹配条件的「新增」同口径：表头同色 + 顶部分隔线 */
  background: #2a2a2a;
  border-top: 1px solid #3e3e3e;
  color: #d4d4d4;
  display: flex;
  justify-content: center;
  align-items: center;
  gap: 4px;
  min-height: 32px;
}
#ee-resp-pane-h :deep(.kv-editor > .el-button:hover) {
  background: #333333;
  color: #ffffff;
}

#ee-resp-pane-h :deep(.kv-table),
#ee-resp-pane-h :deep(.kv-table th),
#ee-resp-pane-h :deep(.kv-table td) { border-color: #3e3e3e; }
#ee-resp-pane-h :deep(.kv-table th) { background: #2a2a2a; color: #9ca3af; }
#ee-resp-pane-h :deep(.kv-table tr.is-locked td) { background: #232323; }

/* 第 59 轮：响应头 / 响应体共用同一张卡，但两页内容高度差很多
   （响应头只有几行表格、响应体是一整块编辑器）→ 切页签时卡片高度会跳。
   给卡内编辑区一个稳定的最小高度，两边都不低于它。 */
.ee-left :deep(.code-card) { min-height: 460px; }
.ee-left :deep(.code-card__editor) { min-height: 0; }

/* 「试一试」放在顶部字段行最右（.ee-meta 是 flex-wrap，auto 外边距即可靠右） */
.ee-meta-try { margin-left: auto; white-space: nowrap; }

/* 匹配条件卡标题区（第 56 轮重排：标题行 + 独立说明行） */
.ee-card-head { margin-bottom: 10px; }
.ee-card-title-row {
  display: flex;
  align-items: center;
  gap: 10px;
}
.ee-card-title-row .ee-card-title-text {
  font-weight: 600;
  font-size: 13px;
  color: #e8e8e8;
  white-space: nowrap;
}
.ee-card-title-row .ee-mode-sel { flex: 0 0 auto; }
.ee-card-help-slot { margin-left: auto; display: inline-flex; align-items: center; }
.ee-card-hint--block {
  display: block;
  margin: 6px 0 0;
  font-size: 11.5px;
  line-height: 1.6;
  color: #8a8a8a;
}

/* 匹配条件卡内的警告（深底琥珀色）：精确匹配 + 路径含 {xx} 时提示 */
.ee-match-warn {
  margin: 0 0 10px;
  padding: 7px 10px;
  font-size: 12px;
  line-height: 1.6;
  color: #f0c37a;
  background: rgba(240, 195, 122, 0.1);
  border: 1px solid rgba(240, 195, 122, 0.35);
  border-radius: 6px;
}
.ee-match-warn code {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  color: #ffd79a;
}

/* 匹配模式下拉（深色卡内，el-select 版本） */
.ee-mode-sel {
  width: 108px;
  flex: 0 0 auto;
}
.ee-mode-sel :deep(.el-select__wrapper) {
  box-shadow: none !important;
  border: 1px solid #3e3e3e;
  background: #262626;
  min-height: 26px;
  padding: 2px 8px;
}
.ee-mode-sel :deep(.el-select__selected-item) { color: #d4d4d4; font-size: 12px; }
/* 响应体格式下拉（el-select 版本，深色卡内） */
.ee-dark-sel {
  width: 104px;
  flex: 0 0 auto;
}
.ee-dark-sel :deep(.el-select__wrapper) {
  box-shadow: none !important;
  border: 1px solid #3e3e3e;
  background: #262626;
  min-height: 28px;
}
.ee-dark-sel :deep(.el-select__selected-item) { color: #d4d4d4; font-size: 12.5px; }

/* 旧的原生 select 口径（保留给其它地方用，不再用于这两处） */
.ee-dark-sel-native {
  background: #262626;
  border: 1px solid #3e3e3e;
  border-radius: 6px;
  color: #d4d4d4;
  font: inherit;
  font-size: 12.5px;
  padding: 5px 26px 5px 10px;
  cursor: pointer;
  appearance: none;
  -webkit-appearance: none;
  background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='10' height='6' viewBox='0 0 10 6'%3E%3Cpath d='M1 1l4 4 4-4' fill='none' stroke='%239ca3af' stroke-width='1.5' stroke-linecap='round'/%3E%3C/svg%3E");
  background-repeat: no-repeat;
  background-position: right 8px center;
}
.ee-dark-sel:hover:not(:disabled) { border-color: #4a4a4a; }
.ee-dark-sel:disabled { color: #8a8a8a; cursor: default; }

.ee-sub-seg { margin-bottom: 10px; }
/* 子切换与 small 控件（输入框/按钮 12px）对齐，size=small 兜底之外再锁一行 */
.ee-sub-seg :deep(.el-segmented__item-label) { font-size: 12px; }
/* 分段外框圆角向系统输入框（8px）看齐：容器 8px，滑动指示与选项 6px */
.ee-sub-seg.el-segmented { border-radius: 8px; }
.ee-sub-seg :deep(.el-segmented__item-selected) { border-radius: 6px; }
.ee-sub-seg :deep(.el-segmented__item) { border-radius: 6px; }/* 形态不符告警：深色底 + 警告色，与折叠条区分开。
   不用 el-alert —— 那个自带边框和图标区，在这条 1px 细缝里太重。 */
.tpl-b64-warn {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 8px 0 0;
  padding: 8px 12px;
  border-radius: 8px;
  border: 1px solid var(--el-color-warning-light-5);
  background: var(--el-color-warning-light-9);
  color: var(--el-color-warning-dark-2);
  font-size: 12px;
  line-height: 1.5;
}
.tpl-b64-warn :deep(.el-icon) {
  flex: 0 0 auto;
  font-size: 14px;
}

/* tooltip 的触发包一层：element-plus 对 disabled 按钮不派发鼠标事件，
   不包就看不到禁用原因。inline-flex 让 span 本身不撑满整行。 */
.ee-code-action-wrap {
  display: inline-flex;
}

.tpl-toolbar-sep {
  display: inline-block;
  width: 1px;
  height: 16px;
  background: #e4e7ed;
  margin: 0 2px;
}

.tpl-area :deep(textarea) {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px;
}

.tpl-monaco {
  /* 第 61 轮：改成跟视口联动 —— 固定 420/360 时，838 高的窗口里
     「编辑器 + 实时预览」会把整页撑到 1030，必须滚动；大屏又用不满。 */
  /* 第 70 轮：编辑器**吃满卡片剩余高度**（卡片撑满一屏）。不再用 clamp(…vh) 定高，
     那样窗口变大编辑区不变、还会把整页撑出滚动条。 */
  flex: 1;
  min-height: 200px;
  height: auto;
  margin-bottom: 8px;
  display: flex;
  /* 第 59 轮：窄面板下 Monaco/工具栏会把卡片撑宽 11px，导致溢出 →
     整块内容被挤得左移（实测 1100px 视口切到响应体，卡片左边界 916→905）。
     给这几层都补 min-width:0，允许收缩到容器宽度以内。 */
  min-width: 0;
}
.ee-left :deep(.code-card),
.ee-left :deep(.code-card__editor),
.ee-left :deep(.code-card__header) {
  min-width: 0;
}
/* 第 61 轮：实时预览限高。
   实测 1510×838 下切到「响应体」时整块面板从 642 撑到 945（超视口 → 页面要滚动），
   而「响应头」只有 642 不用滚 —— 这就是"响应体时有问题"的来源。
   预览区给个上限、内部滚动，配合编辑器高度下调，让整卡装进一屏。 */
.ee-left :deep(.code-card__preview-body) {
  max-height: clamp(120px, 14vh, 240px);
  overflow: auto;
}

/* 第 60 轮：卡头部是 `space-between + flex-wrap`，图标行放不下时会**换到第二行并靠左** ——
   实测 1510×838 切到「响应体」时，图标行从右边缘（left=1419）跳到第二行最左（left=931），
   看起来就是"切页签后整体往右/往左漂了一下"。加 margin-left:auto 让它换行后仍贴右。 */
.ee-left :deep(.code-card__actions) {
  margin-left: auto;
}

.preview-html-label { font-size: 12px; color: #909399; }
.preview-html-open { background: none; border: 0; color: #9cdcfe; cursor: pointer; font-size: 12px; padding: 4px 6px; border-radius: 4px; }
.preview-html-open:hover { color: #fff; background: rgba(255,255,255,.08); }
.preview-empty {
  flex: 1;
  color: #909399;
  font-size: 13px;
  border: 1px dashed #ebeef5;
  border-radius: 4px;
  display: flex;
  align-items: center;
  justify-content: center;
}

.preview-error { margin-bottom: 8px; }
/* 错误提示压到 12px：系统 hint 一律这个尺（.ee-card-hint / .db-hint / .err-path），
   EP alert 默认 13px 在深色编辑器下方偏大、显得突兀（2026-10-12 用户反馈）。 */
.preview-error :deep(.el-alert__title) { font-size: 12px; line-height: 1.5; }
.preview-error :deep(.el-alert__content) { font-size: 12px; }
.err-path { margin: 4px 0 0; font-size: 12px; color: #606266; }

/* F4：warning 级校验文本出口——预览条内琥珀色小字，与 error 红字共存 */
.preview-warns {
  list-style: none;
  margin: 6px 0 0;
  padding: 0;
  font-size: 12px;
  line-height: 1.6;
}
.preview-warns li {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px;
  color: #e6a23c;
}
.preview-warns .warn-loc { font-weight: 600; }
.preview-warns .warn-path { color: #a8abb2; }

/* F1 的图标按钮样式（.ee-code-action / .wrap-glyph）2026-10-12 已抽到 theme.css
   全局：第二个消费者 CodeExpandDialog（三处放大窗口共用）也要同一排图标，而 scoped
   的定义到不了别的组件 —— 它在自己那儿借了 class 却拿不到样式，两处图标一个灰一个
   小。留在本地就意味着每个新消费者重抄一遍，副本必然漂。 */

/* F5：放大抽屉深色化——与 code 卡同底 #1e1e1e、圆角 12px 一致。
 * 抽屉已去 append-to-body（见模板注释），弹层留在本组件 DOM 内；
 * 弹层 chrome 由 el-dialog 子组件渲染、不带本文件 scope 属性，故用 :deep()
 * 把 scope 锚定在 .example-editor 祖先上，只影响本抽屉，不碰全局。 */
.example-editor :deep(.ee-expand-dark) {
  background: #1e1e1e;
  border: 1px solid #3e3e3e;
  border-radius: 12px;
}
.example-editor :deep(.ee-expand-dark .el-dialog__header) {
  border-bottom: 1px solid #3e3e3e;
  padding-bottom: 12px;
  margin-bottom: 6px;
}
.example-editor :deep(.ee-expand-dark .el-dialog__title) { color: #d4d4d4; }
.example-editor :deep(.ee-expand-dark .el-dialog__headerbtn .el-dialog__close) { color: #858585; }
.example-editor :deep(.ee-expand-dark .el-dialog__headerbtn:hover .el-dialog__close),
.example-editor :deep(.ee-expand-dark .el-dialog__headerbtn:focus-visible .el-dialog__close) { color: #fff; }

.ee-extra {
  margin-top: 12px;
  border: 1px dashed #ebeef5;
  padding: 6px 10px;
  border-radius: 4px;
}

/*
 * M14：把响应头 / 匹配条件改成两张并列卡片
 * - 普通卡片用浅边框
 * - 匹配条件卡片用稍粗一点的左边框做颜色提示，
 *   提醒「这块影响 mock 路由是否选你」
 */
.ee-card {
  /* 第 63 轮：这里原本有 `margin-top: 12px`，导致「匹配条件」页签下的白边是 22px，
     而「响应 / 前置 / 后置」是 10px（它们的内容卡没有上边距）—— 四个页签切换时
     卡片起始位置不一致。统一交给 `.el-tabs__header` 的 margin-bottom 提供间距。 */
  margin-top: 0;
  border: 1px solid #ebeef5;
  border-radius: 4px;
  padding: 10px 12px;
  background: #fafbfc;
}

/* 第 55 轮：匹配条件卡改深色，与「响应」「试一试」的深色代码卡统一（用户选型）。
   做法是**喂 EP 自己的变量**（与 BankOpDialog 同一条思路）：卡片内的 el-input /
   el-select 直接变深，不用逐个覆盖它们的内部类。 */
.ee-card-dark {
  background: #1e1e1e;
  border: 1px solid #3e3e3e;
  border-radius: 12px;
  padding: 12px 14px;
  --el-fill-color-blank: #262626;
  --el-input-bg-color: #262626;
  --el-input-border-color: #3e3e3e;
  --el-input-text-color: #d4d4d4;
  --el-input-placeholder-color: #7a7a7a;
  --el-text-color-regular: #d4d4d4;
  --el-text-color-placeholder: #7a7a7a;
  --el-border-color: #3e3e3e;
  --el-border-color-light: #3e3e3e;
  --el-border-color-lighter: #3e3e3e;
}
.ee-card-dark .ee-card-title { color: #e8e8e8; }
.ee-card-dark .ee-card-hint { color: #8a8a8a; }
.ee-card-dark .ee-match-tbl th { background: #2a2a2a; color: #9ca3af; border-color: #3e3e3e; }
.ee-card-dark .ee-match-tbl td { border-color: #2c2c2c; }
.ee-card-dark .ee-match-empty { color: #8a8a8a; }
/* 空态/表格容器原来是一块浅灰底（#f7f9fc），深色卡里会亮成一块白 */
.ee-card-dark .ee-match-group {
  background: #262626;
  border-color: #3e3e3e;
}
/* 表格本身写死了白底（`.ee-match-tbl { background: #fff }`）—— 深色卡里就是一块白。
   注意类名：表在父组件（`.ee-match-tbl`），单元格在子组件（`.mcr-td`，要 :deep）。 */
.ee-card-dark .ee-match-tbl { background: transparent; }
.ee-card-dark .ee-match-tbl th,
.ee-card-dark .ee-match-tbl td { border-color: #3e3e3e; }
.ee-card-dark :deep(.mcr-td) { border-color: #3e3e3e; }
.ee-card-dark :deep(.mcr-del) { color: #9ca3af; }
/* 「Aa 忽略大小写」是个自绘 button（浅色底 #fff / 边 #dcdfe6），深色卡里要跟着变 */
.ee-card-dark :deep(.ci-toggle) {
  background: #262626;
  border-color: #3e3e3e;
  color: #9ca3af;
}
.ee-card-dark :deep(.ci-toggle:hover:not(:disabled)) { border-color: #4a4a4a; color: #d4d4d4; }
.ee-card-dark :deep(.ci-toggle.active) {
  background: #22323d;
  border-color: #3f5a6b;
  color: #9cdcfe;
}
/* 响应头的 KvEditor：表头 #fafafa / 单元格线 #ebeef5 / 锁行 #f5f7fa 都要换深 */
.ee-card-dark :deep(.kv-table),
.ee-card-dark :deep(.kv-table th),
.ee-card-dark :deep(.kv-table td) { border-color: #3e3e3e; }
.ee-card-dark :deep(.kv-table th) { background: #2a2a2a; color: #9ca3af; }
.ee-card-dark :deep(.kv-table tr.is-locked td) { background: #232323; }
/* 页签/徽标/模式下拉在深色卡内换深色口径（浅色口径仍服务「响应」那组） */
.ee-card-dark .ee-sub-tabs { border-bottom-color: #3e3e3e; }
.ee-card-dark .ee-sub-tab { color: #9ca3af; }
.ee-card-dark .ee-sub-tab:hover { color: #ececec; }
.ee-card-dark .ee-sub-tab.is-on { color: #9cdcfe; border-bottom-color: #9cdcfe; }
.ee-card-dark .ee-cnt { color: #9ca3af; background: #2a2a2a; border-color: #3a3a3a; }
.ee-card-dark .ee-sub-tab.is-on .ee-cnt { color: #9cdcfe; background: #22323d; border-color: #3f5a6b; }
.ee-card-dark .ee-mode-sel { background: #262626; border-color: #3e3e3e; color: #d4d4d4; }
/* EP 输入框在深色面上的 1px 亮内描边（box-shadow）要去掉 */
.ee-card-dark :deep(.el-input__wrapper),
.ee-card-dark :deep(.el-select__wrapper) {
  box-shadow: none !important;
  border: 1px solid #3e3e3e;
  background: #262626;
}
.ee-card-dark :deep(.el-input__inner),
.ee-card-dark :deep(.el-select__selected-item) { color: #d4d4d4; }
.ee-card-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-weight: 600;
  font-size: 13px;
  color: #303133;
  margin-bottom: 6px;
}
.ee-card-help {
  margin-left: 6px;
  font-size: 14px;
  color: var(--el-color-primary);
  cursor: pointer;
  vertical-align: middle;
  transition: color .2s;
}
.ee-card-help:hover { color: var(--el-color-primary-light-3); }

.ee-card-hint {
  font-weight: normal;
  font-size: 12px;
  color: #909399;
  flex: 1;
}
.ee-match-result {
  margin-top: 10px;
}
.ee-match-actual {
  margin-top: 4px;
  font-size: 12px;
  color: #606266;
}

/* F2 已清理：.ee-issues 死 CSS 随校验面板删除（模板内已无引用） */

/* ===== 路由匹配条件（predicate 模式） ===== */
.ee-match-group {
  margin-top: 12px;
  padding: 10px 12px 4px;
  background: #f7f9fc;
  border: 1px solid #ebeef5;
  border-radius: 8px;
}
.ee-match-group + .ee-match-group {
  margin-top: 10px;
}
/* 匹配条件表：与响应头 KvEditor 的 .kv-table 同一套框线语言
 * （border-collapse + 每格 1px solid #ebeef5 + 表头 #fafafa）。
 * 列宽由 <colgroup> 声明，配 table-layout: fixed，列宽不随内容跳。
 * 这里只管 table/th：<tr>/<td> 的样式在 MatchCondRow.vue（.mcr-*）——
 * 那些元素由子组件渲染，本组件的 scoped 规则够不到。
 *
 * 操作列 96px 的来历（2026-09-27 Playwright 实测，非手算，1440 视口）：
 *   改前 66px：内容盒 62，「正则」行三控件 Aa24+测14.5+🗑14.5 = 53 实占，
 *     最小需求 53 + gap 2×2 = 57 → 只剩 5px 富余（看着像填满、余量为 0，
 *     下一个人加任何控件立刻溢出）。
 *   改后 96px：内容盒 92，同样三控件 53 实占，最小需求仍是 57 → 富余 35px。
 *     **别用 clientWidth − scrollWidth 量余量**：.mcr-acts 是 space-between 的
 *     flex 容器，剩余空间全被吞进间隙，scrollWidth 恒等于 clientWidth
 *     （实测 92/92），那个差值永远是 0。逐控件实测见 MatchCondRow.vue 的
 *     .mcr-acts 上方注释（那条预算的权威处）。
 *   相邻列未被挤坏：key 30% 列 124.5px 不变（固定百分比），value 列
 *   132.5 → 102.5px（-30px 恰为操作列增量，表格总宽 416px 不变），
 *   四个视口（1280/1366/1600/1920）下操作列与 .mcr-acts 均无横向溢出。
 * 窄视口（1280）value 列本就所剩无几（20.5px → 0），那是 30% + 92px 两列
 * 固定宽在窄容器里的既有挤压，与本次放宽无关：放宽前同样是 0。 */
.ee-match-tbl {
  width: 100%;
  border-collapse: collapse;
  table-layout: fixed;
  font-size: 12.5px;
  background: #fff;
}
.ee-match-tbl th {
  border: 1px solid #ebeef5;
  padding: 3px 4px;
  background: #fafafa;
  font-weight: 500;
  color: #606266;
  text-align: left;
}
.ee-match-add {
  margin-top: 6px;
  margin-bottom: 2px;
}
/* 条件组为空时的占位提示 */
.ee-match-empty {
  font-size: 12px;
  color: #a8abb2;
  padding: 2px 0 4px;
}
/* 路由模式切换（全部满足/任一满足） */
.ee-mode-toggle {
  margin-left: 10px;
  flex-shrink: 0;
}
/* Body 组被方法裁掉但还有存量条件时的提示条 */
.ee-body-hidden-warn {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
  padding: 8px 12px;
  font-size: 12px;
  color: #e6a23c;
  background: #fdf6ec;
  border: 1px solid #faecd8;
  border-radius: 8px;
}
.ee-match-result {
  margin-top: 12px;
}

.ee-match-help {
  color: #c0c4cc;
  cursor: help;
  font-size: 14px;
  margin-left: 4px;
}
.ee-match-help:hover {
  color: #409eff;
}
.ee-match-op-help {
  color: #c0c4cc;
  cursor: help;
  font-size: 13px;
}
.ee-match-op-help:hover {
  color: #409eff;
}

/* 延迟策略 UI：现代化紧凑布局
 * - 输入框统一 100px，与下拉视觉对齐
 * - sep "~" 用更轻的灰，避免和数字争注意力
 * - 「弱网典型值」用 link 按钮，跟主操作分层
 */
/* 延迟整坨是一个单元：内部永不换行，要换由外层整项换下去，避免下拉和数字框分居两行 */
.delay-row {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex-wrap: nowrap;
  flex-shrink: 0;
  max-width: 100%;
}
.delay-gap {
  display: inline-block;
  width: 8px;
}
.delay-num {
  width: 92px;
  max-width: 100%;
  flex-shrink: 0;
}
.delay-num :deep(.el-input__inner) {
  min-width: 0;
}
.delay-sep {
  color: #c0c4cc;
  font-size: 13px;
  margin: 0 4px;
}
.delay-unit {
  color: #909399;
  font-size: 12px;
  margin-left: 6px;
}
.delay-preset {
  margin-left: 4px;
  font-size: 14px;
}

/* 忽略大小写切换按钮：Aa 图标，激活时高亮 */
/* 版本对比（WP10） */
.diff-cell { margin: 0; white-space: pre-wrap; word-break: break-word; max-height: 180px; overflow: auto; font-size: 12px; }

/* 评论抽屉（WP10） */
.cmt-list { min-height: 120px; }
.cmt-item { padding: 10px 0; border-bottom: 1px solid var(--el-border-color-lighter); }
.cmt-head { display: flex; align-items: center; gap: 8px; font-size: 12px; color: var(--el-text-color-secondary); }
.cmt-user { font-weight: 600; color: var(--el-text-color-primary); }
.cmt-time { flex: 1; }
.cmt-body { margin-top: 6px; white-space: pre-wrap; word-break: break-word; font-size: 13px; }
.cmt-editor { margin-top: 14px; display: flex; flex-direction: column; gap: 8px; align-items: flex-end; }

/* 历史版本弹窗（2026-08-31） */
.ver-hint {
  margin-top: 8px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.ver-detail-head {
  display: flex;
  align-items: center;
  margin-bottom: 8px;
}
.ver-detail-title {
  margin-left: 8px;
  font-size: 13px;
  color: var(--el-text-color-regular);
}
.ver-detail-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 8px;
}
.ver-name {
  font-size: 13px;
  color: var(--el-text-color-secondary);
}
/* AI 覆盖前的并排对比（两栏等宽，行号天然对齐） */
.ai-compare-hint { margin: 0 0 8px; font-size: 13px; color: #303133; }
.ai-compare-pair { display: flex; gap: 8px; }
.ai-compare-col { flex: 1; min-width: 0; }
.ai-compare-label { margin-bottom: 4px; font-size: 12px; font-weight: 600; color: #606266; }
/* AI 助手按钮提醒（有未读新结果时）：红色边框+底色脉冲，比呼吸更凸显 */
@keyframes ai-btn-alert {
  0%, 100% {
    box-shadow: 0 0 0 0 rgba(245, 108, 108, 0);
    background-color: transparent;
  }
  50% {
    box-shadow: 0 0 0 5px rgba(245, 108, 108, 0.28);
    background-color: var(--el-color-danger-light-9);
  }
}
.ai-btn-notify {
  border-color: var(--el-color-danger);
  animation: ai-btn-alert 1.2s infinite ease-in-out;
}
/* REQ-051：AI 状态灯 */
.ai-dot {
  display: inline-block;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  margin-left: 4px;
  flex-shrink: 0;
}
.ai-dot.on { background: #67c23a; }
.ai-dot.off { background: #c0c4cc; }
.tpl-b64-howto-lead { margin: 0; color: #c0c4cc; }
.tpl-b64-howto-sub { margin: 6px 0 0; color: #808080; }

/* ---- 第 70 轮：四类卡片统一「撑满一屏」（放最后，同特异性后写生效） ----
   上层 flex 链在 el-tabs 内部断掉（EP 的 `.el-tabs__content` 不是 flex 项，
   `height:100%` 传不下去），所以直接用视口算：卡片高 = 100vh − 顶部 chrome。
   实测顶部 chrome（含页签条与底部 padding）约 350px；窗口越大卡片越高，
   且始终留出余量，不产生滚动条。 */
.ee-left :deep(.code-card),
.ee-left :deep(.ee-card),
.ee-left :deep(.ad-steps-pane) {
  height: calc(100vh - 378px);
  min-height: 300px;
  display: flex;
  flex-direction: column;
}


/* ---- 第 71 轮：响应体卡片内部「编辑器 : 实时预览」= 1 : 1 ----
   用户要求对半分。之前编辑器 flex:1 吃满、预览被 max-height 压在底部，
   中间会留一大块空白。现在两边都是 `flex: 1 1 50%`，各自内部滚动。 */
.ee-left :deep(.code-card__editor) {
  flex: 1 1 50%;
  min-height: 0;
}
.ee-left :deep(.code-card__preview) {
  flex: 1 1 50%;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.ee-left :deep(.code-card__preview-body) {
  flex: 1;
  min-height: 0;
  max-height: none;
  overflow: auto;
}


/* ---- 第 72 轮：卡片撑满后，内部「圆角框」也要吃满剩余高度 ----
   否则匹配条件/响应头这类内容少的页签，下半张卡是一片空黑。 */
.ee-left :deep(.ee-card-match) {
  display: flex;
  flex-direction: column;
}
.ee-left :deep(.ee-card-match > .ee-card-head),
.ee-left :deep(.ee-card-match > .ee-sub-tabs),
.ee-left :deep(.ee-card-match > .ee-match-warn) {
  flex: none;
}
.ee-left :deep(.ee-card-match > [role="tabpanel"]) {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.ee-left :deep(.ee-card-match .ee-match-group) {
  flex: 1;
  min-height: 0;
  overflow: auto;
}
/* 响应头页签：键值框同样吃满 */
.ee-left :deep(#ee-resp-pane-h) {
  height: 100%;
  display: flex;
  flex-direction: column;
  min-height: 0;
}
.ee-left :deep(#ee-resp-pane-h .kv-editor) {
  flex: 1;
  min-height: 0;
  overflow: auto;
}


/* ---- 第 73 轮：匹配条件「空态」向响应头的键值表看齐 ----
   ① 空态文案做成**表格行**（有下边框、行高与真实行一致），不再是一句浮在空框里的话；
   ② 「新增」按钮与列表**等宽、文字居中**（原来是个靠左的小按钮，视觉上吊着）。 */
.ee-left :deep(.ee-card-match .ee-match-empty) {
  display: flex;
  align-items: center;
  min-height: 34px;
  padding: 0 8px;
  border-bottom: 1px solid #3e3e3e;
  color: #8a8a8a;
  font-size: 12.5px;
}
/* 「新增」做成表格内的最后一行：**去掉自身边框/圆角/外边距**，
   外框由 .ee-match-group 统一提供，线条才连贯（否则看起来是两个盒子）。 */
.ee-left :deep(.ee-card-match .ee-match-add) {
  width: 100%;
  margin: 0;
  border: 0;
  border-radius: 0;
  /* 用户：透明底不明显，但 #2f2f2f 又太突兀 —— 取**与表头同色** #2a2a2a，
     再加一条顶部分隔线，读起来是"表格的最后一行"，不是一条独立亮带。 */
  background: #2a2a2a;
  border-top: 1px solid #3e3e3e;
  color: #d4d4d4;
  display: flex;
  justify-content: center;
  align-items: center;
  gap: 4px;
  min-height: 32px;
}
.ee-left :deep(.ee-card-match .ee-match-add:hover) {
  background: #333333;
  color: #ffffff;
}


/* ---- 第 75 轮：匹配条件表 与 响应头表 **完全同一套外观** ----
   两张表的外框、圆角、内边距、表头、行高、新增行都对齐，切页签不再有观感差异。 */
.ee-left :deep(.ee-card-match .ee-match-group),
.ee-left :deep(#ee-resp-pane-h .kv-editor) {
  border: 1px solid #3e3e3e;
  border-radius: 8px;
  padding: 8px 8px 0;
  background: #262626;
}
.ee-left :deep(.ee-card-match .ee-match-tbl),
.ee-left :deep(#ee-resp-pane-h .kv-table) {
  background: transparent;
  border-collapse: collapse;
}
.ee-left :deep(.ee-card-match .ee-match-tbl th),
.ee-left :deep(#ee-resp-pane-h .kv-table th) {
  background: #2a2a2a;
  color: #9ca3af;
  border: 1px solid #3e3e3e;
  height: 32px;
  font-weight: 500;
}
.ee-left :deep(.ee-card-match .ee-match-tbl td),
.ee-left :deep(#ee-resp-pane-h .kv-table td) {
  border: 1px solid #3e3e3e;
  padding: 4px 6px;
}


/* ---- 第 76 轮：编辑器必须**长满**自己的那一半 ----
   实测 `.code-card__editor` 高度 300+，但里面的 `.tpl-monaco` 停在 min-height 202，
   中间留一大块空 —— 原因是编辑器容器不是 flex 容器（后写规则把它覆盖了）。
   这里末尾兜一条，保证「容器 flex 列 + 编辑器 flex:1」。 */
.ee-left :deep(.code-card__editor) {
  display: flex;
  flex-direction: column;
  flex: 1 1 50%;
  min-height: 0;
}
.ee-left :deep(.code-card__editor) .tpl-monaco {
  /* 确定性公式：卡片高 = 100vh − 378，其中头部约 100px，剩下一半给编辑器。
     （flex:1 / height:100% 都试过：前者不生效停在 min-height，后者会解析到更高的祖先。） */
  height: calc((100vh - 478px) / 2);
  flex: none;
  min-height: 180px;
  margin-bottom: 0;
}


/* ---- 第 77 轮：表格表头文字**居中**（原来靠左，与下面的输入框不对齐） ---- */
.ee-left :deep(.ee-card-match .ee-match-tbl th),
.ee-left :deep(#ee-resp-pane-h .kv-table th) {
  text-align: center;
}


/* ---- 第 79 轮：预览放大浮层统一口径（用户：有的能点旁边关、有的不能；尺寸不一） ----
   ① 加遮罩，点遮罩关闭（原来只能点右上角 ✕，而且那个 ✕ 在内容滚走后容易看不见）；
   ② 尺寸固定为 88vw × 84vh（与「放大编辑」弹窗一致，全屏/窗口化都按百分比）；
   ③ 只保留**一层**滚动：浮层本身不滚，内容区滚（原来 mask+body 双滚动条）。 */
.preview-modal-mask {
  position: fixed;
  inset: 0;
  z-index: 3000;
  background: rgba(0, 0, 0, 0.45);
  display: flex;
  align-items: center;
  justify-content: center;
}
.preview-modal {
  position: relative;
  inset: auto;
  width: 88vw;
  height: 84vh;
  z-index: 3001;
  display: flex;
  flex-direction: column;
  background: #1e1e1e;
  border: 1px solid #3e3e3e;
  border-radius: 12px;
  box-shadow: 0 18px 48px rgba(0, 0, 0, 0.55);
  overflow: hidden;
}
.preview-modal__body {
  flex: 1;
  min-height: 0;
  /* ⚠️ 审计实测：浮层里曾有**两个都在滚**的容器 —— 这个 body(665/673) 和
     .mp-body-box(657/3235)，用户看到两条滚动条。外层改为不滚，只让内容框滚。 */
  overflow: hidden;
  padding: 14px;
  display: flex;
  flex-direction: column;
}


/* 放大编辑弹窗：与「实时预览放大」同一口径（88% 宽 × 84vh 高）。
   ⚠️ 必须用 :global() —— el-dialog 是 **teleport 到 body** 渲染的，
   scoped 的 `.ee-expand-dark :deep(.el-dialog)` 根本匹配不到，
   实测弹窗高度只有 461px（内容撑的），而不是 84vh(704)。 */
:global(.ee-expand-dark) {
  height: 84vh;
  display: flex;
  flex-direction: column;
  margin-bottom: 0;
  margin-top: 8vh;
}
:global(.ee-expand-dark .el-dialog__body) {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
:global(.ee-expand-dark .el-dialog__body .tpl-editor) {
  flex: 1;
  min-height: 0;
}


/* ---- 第 80 轮：内嵌实时预览的两个毛病 ----
   ① 双层滚动条：外层 `.code-card__preview-body` 与内层 `.mp-body-box` 都在滚 →
      外层改为不滚，只让内容框滚；
   ② 底色不一致：`.mp-body-box` 是 #262626，而编辑器区是 #1e1e1e →
      预览框改成 #1e1e1e，与编辑框同色。 */
.ee-left :deep(.code-card__preview-body) {
  overflow: hidden;
  height: 100%;
  min-height: 0;
}
/* 中间还有一层 .preview-output（高度 auto），不约束它的话，
   下面 mp-body-box 的 height:100% 解析不出来 —— 这是滚动条不出现的真正原因。 */
.ee-left :deep(.code-card__preview-body .preview-output) {
  height: 100%;
  min-height: 0;
  overflow: hidden;
}
.ee-left :deep(.code-card__preview-body .mp-body-box) {
  /* ⚠️ 实测（注入 2000px 内容）：只写 flex:1 时盒子会**长到 2235px**
     （clientHeight === scrollHeight），根本不出滚动条，内容被外层 hidden 裁掉。
     必须用 height/max-height:100% 把它硬约束在父容器里，滚动条才会出现。 */
  height: 100%;
  max-height: 100% !important;
  overflow: auto;
  background: #1e1e1e;
  border-color: #3e3e3e;
}


/* 预览浮层内：只让 .mp-body-box 滚（配合上面 body overflow:hidden） */
.preview-modal__body .preview-output {
  height: 100%;
  min-height: 0;
  overflow: hidden;
}
.preview-modal__body .mp-body-box {
  height: 100%;
  max-height: 100% !important;
  overflow: auto;
  /* 审计实测：这里仍是 BodyPreviewBox 默认的 #262626，而编辑器/内嵌预览是 #1e1e1e，
     放大后一眼能看出色差。统一成 #1e1e1e。 */
  background: #1e1e1e;
  border-color: #3e3e3e;
}


/* 放大编辑弹窗内的工具条（格式化 / 自动换行） */
.ee-expand-bar {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 0 2px 8px;
}


/* 被抑制的「模板文本不是合法 JSON」提示（琥珀色小字，与 warning 同一视觉层级） */
.preview-suppressed {
  margin: 6px 0 0;
  font-size: 12px;
  line-height: 1.5;
  color: #e6a23c;
}
.preview-suppressed code {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  background: rgba(230, 162, 60, 0.14);
  padding: 0 3px;
  border-radius: 3px;
}

</style>
