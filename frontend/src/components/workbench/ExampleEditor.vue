<!--
  ApiExample 编辑器：响应头 / 状态码 / 模板 / 预览 / 校验 / 函数库。

  设计取舍：
  - 模板用 el-input textarea 而不是 Monaco；M4 先把链路打通，编辑器升级留 V2。
  - 预览实时（debounce 400ms）调用 POST /template/preview。
  - 格式化对 JSON 模板做 JSON.parse + JSON.stringify(2)；非 JSON 跳过。
  - 校验调用 /template/validate；问题列表显示在右下。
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
    </header>

    <div class="ee-body">
      <section class="ee-left">
        <el-tabs v-model="activeTop" class="ee-tabs">
          <el-tab-pane label="匹配条件" name="match" :lazy="true">
        <!-- 路由匹配条件 -->
        <section class="ee-card ee-card-match">
          <div class="ee-card-title">
            路由匹配条件
            <el-radio-group v-model="matchMode" size="small" :disabled="readonly" class="ee-mode-toggle">
              <el-radio-button label="all">全部满足</el-radio-button>
              <el-radio-button label="any">任一满足</el-radio-button>
            </el-radio-group>
            <span class="ee-card-hint">按左侧模式路由，空条件兜底；
              字面比对，变量仅着色预览，去试一试验证</span>
            <help-icon tip="查看手册：响应模板级匹配条件" anchor="stub-conditions" />
          </div>
          <el-segmented v-model="activeMatch" :options="matchSegOptions" size="small" class="ee-sub-seg" />

          <!-- 四组共用同一张表结构（MatchCondRow 渲染行），差异只有 key 控件，
               由 key-mode / key-placeholder / suggestions / key-title 四个 prop 传入。
               组内不再有「Header 条件」这类标题——上方分段控件已写明分组。 -->
          <div v-show="activeMatch === 'headers'">
          <div class="ee-match-group">
            <div v-if="!matchConditions.headers.length" class="ee-match-empty">暂无 Header 条件，不限制请求头</div>
            <table v-else class="ee-match-tbl">
              <colgroup>
                <col style="width: 30%" /><col style="width: 92px" /><col /><col style="width: 96px" />
              </colgroup>
              <thead>
                <tr><th>key</th><th>运算符</th><th>value</th><th></th></tr>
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
                  :bank-vars="captureVarNames"
                  :bank-var-sources="bankVarSources"
                  :request-ctx="requestCtx"
                  @remove="removeMatchCondition('headers', idx)"
                />
              </tbody>
            </table>
            <el-button v-if="!readonly" size="small" class="ee-match-add" @click="addMatchCondition('headers')">新增</el-button>
          </div>
          </div>

          <!-- Query 条件 -->
          <div v-show="activeMatch === 'query'">
          <div class="ee-match-group">
            <div v-if="!matchConditions.query.length" class="ee-match-empty">暂无 Query 条件，不限制查询参数</div>
            <table v-else class="ee-match-tbl">
              <colgroup>
                <col style="width: 30%" /><col style="width: 92px" /><col /><col style="width: 96px" />
              </colgroup>
              <thead>
                <tr><th>key</th><th>运算符</th><th>value</th><th></th></tr>
              </thead>
              <tbody>
                <MatchCondRow
                  v-for="(item, idx) in matchConditions.query"
                  :key="item._key"
                  :item="item"
                  :readonly="readonly"
                  key-mode="input"
                  key-placeholder="Query 参数名"
                  :bank-vars="captureVarNames"
                  :bank-var-sources="bankVarSources"
                  :request-ctx="requestCtx"
                  @remove="removeMatchCondition('query', idx)"
                />
              </tbody>
            </table>
            <el-button v-if="!readonly" size="small" class="ee-match-add" @click="addMatchCondition('query')">新增</el-button>
          </div>
          </div>

          <!-- Path 条件：仅 path 里声明了 {param} 的接口展示 -->
          <div v-show="activeMatch === 'path'">
          <div v-if="hasPathParams" class="ee-match-group">
            <div v-if="!matchConditions.path.length" class="ee-match-empty">暂无 Path 条件，不限制路径参数（{{ apiPathParams.join('、') }}）</div>
            <table v-else class="ee-match-tbl">
              <colgroup>
                <col style="width: 30%" /><col style="width: 92px" /><col /><col style="width: 96px" />
              </colgroup>
              <thead>
                <tr><th>key</th><th>运算符</th><th>value</th><th></th></tr>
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
                  :bank-vars="captureVarNames"
                  :bank-var-sources="bankVarSources"
                  :request-ctx="requestCtx"
                  @remove="removeMatchCondition('path', idx)"
                />
              </tbody>
            </table>
            <el-button v-if="!readonly" size="small" class="ee-match-add" @click="addMatchCondition('path')">新增</el-button>
          </div>
          <div v-else class="ee-match-empty">当前接口无路径参数</div>
          <!-- Path 组隐藏但有存量条件：只提示不生效（不自动删，防误伤；逐条用行尾删除键清理） -->
          <div v-show="hasHiddenPathConditions" class="ee-body-hidden-warn">
            <span>当前接口 path 里没有 {"{param}"} 占位，此处 {{ matchConditions.path.length }} 条 Path 条件会导致匹配失败</span>
          </div>
          </div>

          <!-- Body 匹配条件：GET / HEAD / DELETE / OPTIONS 不展示 -->
          <div v-show="activeMatch === 'body'">
          <div v-if="canHaveBody" class="ee-match-group">
            <div v-if="!matchConditions.body.length" class="ee-match-empty">暂无 Body 条件，不限制请求体</div>
            <table v-else class="ee-match-tbl">
              <colgroup>
                <col style="width: 30%" /><col style="width: 92px" /><col /><col style="width: 96px" />
              </colgroup>
              <thead>
                <tr><th>key</th><th>运算符</th><th>value</th><th></th></tr>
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
                  :bank-vars="captureVarNames"
                  :bank-var-sources="bankVarSources"
                  :request-ctx="requestCtx"
                  @remove="removeMatchCondition('body', idx)"
                />
              </tbody>
            </table>
            <el-button v-if="!readonly" size="small" class="ee-match-add" @click="addMatchCondition('body')">新增</el-button>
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
            <el-segmented v-model="activeResp" :options="respSegOptions" size="small" class="ee-sub-seg" />
            <div v-show="activeResp === 'h'">
        <!-- 响应头：只保留 HTTP header 键值对，
             「模拟请求上下文」已迁到「试一试」抽屉，作为唯一入口 -->
        <section class="ee-card">
          <div class="ee-card-title">
            响应头
            <span class="ee-card-hint">附加在该响应模板上的 HTTP 头</span>
            <help-icon tip="查看手册：响应头" anchor="response-headers" />
          </div>
          <!-- ⚠️ 规格 §6 与 §8 **两处**都要求「Content-Type 响应头灰掉」。
               理由不是「不优雅」而是**填了也不生效**：image/asset 格式下运行时
               一律按字节/资源 mime 派发 CT 并忽略显式 CT（§6 的优先级反转）。
               让人白填一个被忽略的值，比不让人填更糟。
               `locked-keys` 的比对大小写不敏感 —— 用户手填的 `content-type`
               同样要锁住（ KvEditor 的 isLocked 就是这个口径）。 -->
          <kv-editor label="" :model-value="(form.response_headers as any) || {}" :readonly="readonly" :vars-enabled="true" :bank-vars="captureVarNames" :bank-var-sources="bankVarSources" :request-ctx="requestCtx" :locked-keys="isBinaryFormat ? CONTENT_TYPE_LOCK : []" :locked-hint="CONTENT_TYPE_LOCK_HINT" @update:model-value="form.response_headers = $event" />
        </section>
            </div>
            <div v-show="activeResp === 'b'">
        <!-- 响应模板工具条（框上）：原 toolbar 整块原样搬移，只换位置；
             tooltip/事件/显隐条件与 AI 呼吸类全部保留 -->
        <div class="tpl-head-row tpl-toolbar" style="margin-bottom:8px">
          <!-- 片段：把常用模板片段插到光标处。SnippetMenu 自带 small el-button 风格，
               与下面三个按钮视觉对齐（格式化只有代码卡工具栏里那个图标入口） -->
          <snippet-menu v-if="!readonly" @insert="onInsertSnippet" />
          <span class="tpl-toolbar-sep" aria-hidden="true" />
          <el-tooltip content="试一试：自动预填匹配条件与模板所需参数，再发送真实请求" placement="top">
            <el-button size="small" @click="onOpenTry">
              <el-icon><cpu /></el-icon><span class="btn-text">试一试</span>
            </el-button>
          </el-tooltip>
          <!-- ⚠️ 图片/资源格式下 AI 助手禁用（规格 §8）：它按 JSON/XML/HTML/Text 的
                 模板知识生成正文，套到 base64 或 asset:<id> 上只会产出垃圾。
                 同样必须包一层 span —— element-plus 的 tooltip 对 disabled
                 按钮不触发事件，包着才看得到原因。 -->
            <el-tooltip v-if="!readonly" :content="isBinaryFormat ? BINARY_FORMAT_HINT : 'AI 助手：用自然语言生成响应模板，有任务/未读结果时呼吸提醒'" placement="top">
              <span class="ee-code-action-wrap">
              <el-button size="small" :disabled="isBinaryFormat" :class="{ 'ai-btn-notify': aiNotifyCount > 0 }"
              @click="aiVisible = true">
              <el-icon><chat-dot-round /></el-icon><span class="btn-text">AI 助手</span>
              <span class="ai-dot" :class="{ on: aiEnabled, off: !aiEnabled }" :title="aiEnabled ? 'AI 已启用' : 'AI 未启用'" />
            </el-button>
              </span>
          </el-tooltip>
          <el-tooltip v-if="!readonly" content="函数库：查看可用模板函数，点「插入」到光标处（插完自动收起抽屉），点「试运行」当场看结果" placement="top">
            <el-button size="small" @click="functionVisible = true">
              <el-icon><magic-stick /></el-icon><span class="btn-text">函数库</span>
            </el-button>
          </el-tooltip>
          <el-tooltip content="历史版本：查看最近 50 版修改记录，可查看/回滚" placement="top">
            <el-button size="small" @click="openVersions">
              <el-icon><clock /></el-icon><span class="btn-text">历史版本</span>
            </el-button>
          </el-tooltip>
        </div>
        <!-- 响应模板 Code 卡：头部（格式下拉 + 5 图标）→ 编辑器 → 内嵌预览 -->
        <code-template-card :preview-collapsed="previewCollapsed" @toggle-preview="onTogglePreview">
          <template #format>
            <el-radio-group
              v-model="responseFormat"
              size="small"
              :disabled="readonly"
              @change="onFormatChange"
              class="tpl-format-switch"
            >
              <el-radio-button value="json">JSON</el-radio-button>
              <el-radio-button value="xml">XML</el-radio-button>
              <el-radio-button value="html">HTML</el-radio-button>
              <el-radio-button value="text">Text</el-radio-button>
              <!-- 2026-09-30 B4：图片 / 资源两个格式（规格 §8）。
                   正文形态分别是 base64 与 asset:<id>，都不是普通文本，
                   所以折叠条 + 预览卡按 isBinaryFormat 接管。 -->
              <el-radio-button value="image">图片</el-radio-button>
              <el-radio-button value="asset">资源</el-radio-button>
            </el-radio-group>
          </template>
          <template #actions>
            <!-- 「引用资源」：图片 / 资源**两种格式都有**（2026-10-09）。
                 原来只在 asset 格式出现、且是个 24×24 的裸图标没有文字 ——
                 实测用户根本找不到（这就是「点资源没反应」的由来：按钮其实
                 一直是好的，只是小到看不见）。改成带文字的按钮。
                 放在 actions 区而不是格式 tab 旁边，因为它是**这两种格式的
                 专属动作**，不是全局动作。两种格式塞进正文的东西语义不同，
                 见 onAssetPicked。 -->
            <el-tooltip v-if="!readonly && isBinaryFormat" :content="assetPickHint" placement="top">
              <el-button size="small" link class="ee-code-action" data-testid="tpl-asset-pick-btn" @click="assetPickerVisible = true">
                <el-icon><Picture /></el-icon>
              </el-button>
            </el-tooltip>
            <!-- ⚠️ 图片/资源格式下格式化无意义（body 是 base64 或 asset:<id>，
                 按 JSON/XML 去美化只会破坏它），所以禁用并说明原因。
                 tooltip 的 content 用动态绑定，否则禁用时用户看到的是
                 一个「为什么点不动」但没解释的灰按钮。 -->
            <el-tooltip v-if="!readonly" :content="isBinaryFormat ? BINARY_FORMAT_HINT : '格式化'" placement="top">
              <span class="ee-code-action-wrap">
                <el-button size="small" link class="ee-code-action" :disabled="isBinaryFormat" @click="onFormatBody()">
                  <el-icon><brush /></el-icon>
                </el-button>
              </span>
            </el-tooltip>
            <el-tooltip content="复制模板全文" placement="top">
              <el-button size="small" link class="ee-code-action" data-testid="tpl-copy-btn" @click="onCopyTemplate">
                <el-icon><document-copy /></el-icon>
              </el-button>
            </el-tooltip>
            <el-tooltip content="放大：大窗口编辑模板" placement="top">
              <el-button size="small" link class="ee-code-action" data-testid="tpl-expand-btn" @click="expandVisible = true">
                <el-icon><full-screen /></el-icon>
              </el-button>
            </el-tooltip>
            <el-tooltip content="自动换行：开/关（状态自动记忆）" placement="top">
              <el-button
                size="small" link class="ee-code-action" :class="{ 'is-wrap-on': wrapOn }"
                data-testid="tpl-wrap-btn" :aria-pressed="wrapOn ? 'true' : 'false'" @click="toggleWrap"
              >
                <span class="wrap-glyph" aria-hidden="true">⏎</span>
              </el-button>
            </el-tooltip>
            <el-tooltip content="试一试：自动预填匹配条件与模板所需参数，再发送真实请求" placement="top">
              <el-button size="small" link class="ee-code-action" @click="onOpenTry">
                <el-icon><cpu /></el-icon>
              </el-button>
            </el-tooltip>
          </template>
          <template #editor>
            <!-- 图片格式的 base64 折叠条：2MB base64 灌进 Monaco 会卡，
                 折叠态只渲染摘要，展开才 mount 编辑器（规格 §8）。
                 ⚠️ **用 v-if 而不是 v-show**：Monaco 一旦 mount 就常驻，
                 折叠掉编辑器只是让它看不见，实例与它持有的那份 2MB 文本
                 都还在内存里 —— 而「折叠是为了不卡」这个理由就落空了。
                 真正的节省是**不挂载**，所以下面编辑器那行也是 v-if。 -->
            <!-- 折叠条在**展开时也留着**：它是唯一的「收起」入口。
                 原来 v-if 带了 `&& !base64Expanded`，一点「展开原文」整条消失，
                 编辑器上方再没有任何收起的地方（实测用户反馈）。留着它不违反
                 「折叠是为了不挂载 Monaco」那条 —— 决定挂不挂的是下面那行
                 template-editor 的 v-if，不是这条。 -->
            <div v-if="isBinaryFormat" class="tpl-b64-fold">
              <el-icon><document /></el-icon>
              <span class="tpl-b64-sum">{{ base64Summary }}</span>
              <el-button link size="small" type="primary" data-testid="tpl-b64-expand-btn" @click="base64Expanded = !base64Expanded">
                {{ base64Expanded ? '收起原文' : '展开原文' }}
              </el-button>
            </div>
            <!-- 形态不符就说出来：原先切到图片/资源后正文区一片空白，
                 预览卡只给「有未保存的改动」，用户无法区分「我还没保存」
                 和「这个格式根本渲染不出来」—— 实测就是这么被报成
                 「点击没反应」的。 -->
            <p v-if="binaryShapeWarning" class="tpl-b64-warn" data-testid="tpl-b64-warn">
              <el-icon><warning /></el-icon>{{ binaryShapeWarning }}
            </p>
            <!-- 「怎么填」写在编辑器里，而不是只在手册里（2026-10-09）。
                 实测用户问「我要引用外部链接，这里怎么填」——手册资源库章节
                 写了「外部链接 → 302」，但编辑器从头到尾没出现过 `asset:<id>`
                 这个语法，也没提外部链接要走资源库。不明所以是必然的。

                 ⚠️ 与上面的告警**二选一**（v-else-if，不同时出现）：用户反馈
                 「描述只要一个就行」。形态不对时告警优先 —— 它更紧急，且自带
                 出路（点「引用资源」）；形态没问题、或正文为空（不告警）时，
                 才给这段参考说明。 -->
            <div v-else-if="isBinaryFormat" class="tpl-b64-howto" data-testid="tpl-b64-howto">
              <p class="tpl-b64-howto-lead">{{ binaryFormatHowto }}</p>
              <p v-if="!base64Expanded" class="tpl-b64-howto-sub">正文已折叠（{{ base64SizeLabel }}），点「展开原文」可直接编辑。</p>
            </div>
            <template-editor v-if="!isBinaryFormat || base64Expanded" ref="editorRef" :model-value="form.response_body || ''" class="tpl-monaco" :readonly="readonly" @update:model-value="onResponseBodyChange" />
          </template>

          <!-- 内嵌预览：各分支整体搬入 preview slot；空模板不传 slot（RULING-1），
               卡内 v-if="$slots.preview" 整块不渲染；校验面板删除，问题只经 markers + 此处错误展示 -->
          <!-- ⚠️ 图片/资源格式走**另一个分支**：slot 的 v-if 必须包含 isBinaryFormat，
               否则「正文为空的新建 asset 模板」整块预览区都不渲染，
               用户永远看不到「保存后可预览」这条提示 —— 而那正是他此刻最需要知道的事。
               预览卡自己内部处理空/未保存/加载中/错误各种形态。 -->
          <template v-if="hasPreviewBody || isBinaryFormat" #preview>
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
              <!-- 快照新鲜度标注（2026-10-02）。放**分支之外**：预览成功、
                   预览失败、加载中三种状态都必须看得见这个标注 —— 用户拿到
                   一个"能渲染的变量"时最需要知道它有多旧，放进 ok 分支里
                   等于失败时又把它藏了（那正是本项目吃过亏的形状）。
                   没有快照时 v-if 为 false，界面与 0042 之前逐字一致。 -->
              <p v-if="snapshotNote.text" class="preview-snapshot" :class="{ stale: snapshotNote.stale }">
                <span class="snapshot-text">{{ snapshotNote.text }}</span>
                <span v-if="snapshotNote.detail" class="snapshot-detail">{{ snapshotNote.detail }}</span>
              </p>
              <!-- F4：warning 级校验文本出口（琥珀色小字；error 行沿用上方 inline 红字，两者可共存）。
                   放分支之外：preview ok 但 validate 有 warning 时同样需要出口。 -->
              <ul v-if="warningIssues.length" class="preview-warns" aria-label="校验提醒">
                <li v-for="(w, idx) in warningIssues" :key="`${w.code}-${idx}`">
                  <span v-if="w.line" class="warn-loc">第 {{ w.line }} 行</span>
                  <span class="warn-msg">{{ w.message }}</span>
                  <span v-if="w.path" class="warn-path">@ {{ w.path }}</span>
                </li>
              </ul>
            </div>
          </template>
        </code-template-card>
        <!-- 放大编辑：第二个 TemplateEditor 经同一 update 链与卡内编辑器双向实时同步。
             F5：去掉 append-to-body 让弹层留在本组件 DOM 内，本文件 scoped 样式才能
             命中弹层 chrome（teleport 到 body 后 scoped 后代选择器无锚点）；定位仍是
             fixed 全屏遮罩，视觉与交互不变。 -->
        <el-dialog v-model="expandVisible" title="响应模板（放大编辑）" width="90%" destroy-on-close class="ee-expand-dark" @opened="applyWrap">
          <template-editor ref="expandEditorRef" :model-value="form.response_body || ''" :readonly="readonly" @update:model-value="onResponseBodyChange" />
        </el-dialog>
            </div>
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
        </el-tabs>
      </section>
    </div>

    <function-library
      v-model:visible="functionVisible"
      :request-ctx="requestCtx"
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
          <el-table-column label="时间" width="158">
            <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
          </el-table-column>
          <el-table-column prop="status_code" label="状态码" width="72" />
          <el-table-column prop="body_chars" label="正文字符" width="78" />
          <el-table-column label="操作" width="116">
            <template #default="{ row }">
              <el-button link size="small" type="primary" @click="viewVersion(row.version_no)">查看</el-button>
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
      :example-id="form.id ?? null"
      :risks="tryRisks"
      :project-id="props.projectId || 0"
      @update:request-ctx="schedulePreview"
      @refill="refillTryCtx"
    />
    <!-- 常驻挂载（不用 v-if）：生成中关闭抽屉后组件状态与请求保留，
         重开可继续看到生成占位与任务栏（2026-08-31 用户需求） -->
    <ai-assist-drawer
      v-model:visible="aiVisible"
      :readonly="readonly"
      :project-id="props.projectId || 0"
      :mode="responseFormat === 'json' ? 'json' : 'text'"
      :current-template="form.response_body || ''"
      :capture-vars="captureVarNames"
      @apply="onAiApply"
      @goto-bank="onGotoProjectAiSettings"
    />
    <data-bank-drawer
      v-if="bankVisible"
      v-model:visible="bankVisible"
      :readonly="readonly"
      :project-id="props.projectId || 0"
      @changed="loadBankOps"
    />
    <!-- 步骤行 ✏️ 专用：只开操作编辑弹窗，不连带开抽屉（2026-09-29 用户要求）。
         常驻挂载，不用 v-if —— 弹窗内部要按打开动作拉数据源/重置表单，v-if 会让
         每次开关都重建组件。与抽屉里的弹窗是同一个组件（BankOpDialog）。 -->
    <bank-op-dialog
      v-model="bankOpDialogVisible"
      :project-id="props.projectId || 0"
      :readonly="readonly"
      :op="bankOpEditing"
      @saved="loadBankOps"
    />
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, toRaw, watch, inject, nextTick } from 'vue'
import { ChatDotRound, Clock, Cpu, Delete, DocumentCopy, FullScreen, MagicStick, Promotion, QuestionFilled, Timer, Brush, Picture, Warning} from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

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
import { fetchAssetBlob, formatBytes, type Asset } from '@/api/assets'
import { smartFillCtx } from '@/utils/smartRequest'
import { readTasks, readUnread, checkTaskSilent, notifyCountOf } from '@/utils/aiNotify'
import { confirmAction } from '@/utils/confirm'
import { formatTime } from '@/utils/datetime'
import { snapshotLabel, type SnapshotLabel } from '@/utils/captureSnapshot'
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
  inlineImageRefusalFor,
  INLINE_IMAGE_MAX_BYTES,

  CONTENT_TYPE_LOCK,
  isReverseUnmappableFormat,
  RESP_FORMAT_TO_CT,
} from '@/utils/assetLibrary'
import { approveOperationRun } from '@/utils/bankWriteGuard'
import { buildStepTestFailure, buildStepTestResult, type StepTestResult } from '@/utils/stepTestFormat'
import type { ApiStep } from '@/api/apis'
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
const form = reactive<ApiExample>(_initial)
const saving = ref(false)
const preview = ref<PreviewResult | null>(null)
const issues = ref<ValidateIssue[]>([])
/** F4：warning 级校验问题的文本出口数据源（预览条内琥珀色小字列表） */
const warningIssues = computed(() => (issues.value || []).filter((i) => i.level === 'warning'))
/**
 * 快照新鲜度标注（2026-10-02）。独立于 preview.value：预览失败时它仍要
 * 留着（见 runPreview 的 catch 分支注释）。空串 = 没有快照，什么都不显示。
 */
const snapshotNote = ref<SnapshotLabel>({ text: '', stale: false, detail: '' })

/**
 * 空隐藏（RULING-1）：空模板不传 preview slot，卡内 v-if="$slots.preview"
 * 整块不渲染；有内容即回。禁传空 slot 糊弄。
 */
const hasPreviewBody = computed(() => !!((form.response_body || '').trim()))
/** 预览条收起态（卡内切换，localStorage 按项目隔离记忆） */
const previewCollapsedKey = `simmock:tpl-preview-collapsed:${props.projectId || 0}`
const previewCollapsed = ref(false)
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
/** 前置步骤会捕获的银行变量名（供 AI 助手本地试运行用样例值）：模板级遗留 + 接口级 */
const captureVarNames = computed(() => {
  const ids = [...(form.pre_steps || []), ...(props.apiPreSteps || []), ...(props.apiPostSteps || [])].map((s) => s.op_id)
  const names: string[] = []
  for (const op of bankOps.value) {
    if (ids.includes(op.id)) {
      for (const r of op.capture_rules || []) names.push(r.var)
    }
  }
  return names
})
/** 银行变量名→来源 op 名（供 VarInput hover 显示“来源：<op 名>”，o.name 无则用 `#${o.id}`） */
const bankVarSources = computed<Record<string, string>>(() =>
  Object.fromEntries(
    (bankOps.value || []).flatMap((o) => ((o.capture_rules || []) as { var: string }[]).map((r) => [r.var, o.name || `#${o.id}`])),
  ),
)

async function loadBankOps() {
  if (!props.projectId) return
  try {
    const { data } = await listOperations(props.projectId)
    bankOps.value = data
  } catch {
    /* 拦截器已提示 */
  }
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
    const { data } = await runOperation(pid, opId, approval.requestCtx)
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
    }
  })
}

/** 可编辑行 → 后端条件字典（空 key 的行丢弃；全空返回 null） */
function fromCondRows(rows: MatchCondition[]): Record<string, any> | null {
  const out: Record<string, any> = {}
  for (const c of rows) {
    if (c.key) out[c.key] = { operator: c.operator, value: c.value || '', caseInsensitive: c.caseInsensitive || false }
  }
  return Object.keys(out).length ? out : null
}

function initMatchConditions() {
  matchConditions.value = {
    headers: toCondRows((form.match_headers as any) || {}),
    query: toCondRows((form.match_query as any) || {}),
    body: toCondRows((form.match_body as any) || {}),
    path: toCondRows((form.match_path_params as any) || {}),
  }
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
  !canHaveBody.value && matchConditions.value.body.length > 0,
)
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
const matchSegOptions = computed(() => [
  { label: `Header(${matchConditions.value.headers.length})`, value: 'headers' },
  { label: `Query(${matchConditions.value.query.length})`, value: 'query' },
  { label: `Path(${matchConditions.value.path.length})`, value: 'path' },
  { label: `Body(${matchConditions.value.body.length})`, value: 'body' },
])
/** 响应子切换选项（响应头带计数） */
const respSegOptions = computed(() => [
  { label: `响应头(${respHeaderCount.value})`, value: 'h' },
  { label: '响应体', value: 'b' },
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
}
const editorRef = ref<TplEditorHandle | null>(null)
/** 放大抽屉内第二个编辑器：同 update 链双向同步，换行态经 @opened 同步下发 */
const expandEditorRef = ref<TplEditorHandle | null>(null)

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

function schedulePreview() {
  if (previewTimer) clearTimeout(previewTimer)
  previewTimer = setTimeout(runPreview, 400)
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
 * B4（规格 §8）：image / asset 两个格式的编辑器接入
 * ------------------------------------------------------------------------- */

/** image / asset：正文是 base64 或 asset:<id>，不是普通文本 */
const isBinaryFormat = computed(() => responseFormat.value === 'image' || responseFormat.value === 'asset')

/** 折叠态不把全文灌进 Monaco（2MB base64 会卡），只渲染摘要 */
const base64Expanded = ref(false)

/** 格式化 / AI 助手在图片格式下的统一提示文案（两处引用同一个常量，别各写一遍） */
const BINARY_FORMAT_HINT = '图片/资源内容是 base64 或资源引用，不做格式化'

const CONTENT_TYPE_LOCK_HINT = '图片/资源格式下 Content-Type 由字节内容决定，此处填写不会生效'

/**
 * 折叠条的摘要。**用整串长度**（`b.length`，含 `data:` 前缀与 MIME 折行）。
 *
 * ⚠️ 上一版的注释在这里论证「应该用载荷长度而不是整串长度」，而代码用的
 * 恰恰是整串长度 —— **注释在反对代码正在做的事**（复审 I-4）。
 * 上一版注释错在它假设「用户是拿这个数字核对有没有超 64KB」，其实不是：
 * 摘要条的职责是「让用户知道折叠着多大」，整串长度就是用户能对上的那个量
 * （复制出来粘到别处的长度就是它）。真要核对是否超限，看的是后端 422 文案。
 *
 * 所以**保留整串长度、把注释改成描述它**，而不是反过来实现载荷长度 ——
 * 后者的口径在 `asset_response.inline_payload_len`，在前端重抄一份
 * 正是本项目反复清理的形态，而这个数字只是展示、不是判据。
 * 纯展示，**不做闸门**：闸门在保存时（后端 422）与运行时（后端 400）。
 */
const base64Summary = computed(() => {
  const b = form.response_body || ''
  const head = b.slice(0, 48).replace(/\s+/g, ' ')
  return b.length > 200 ? `${head}…（共 ${Math.round(b.length / 1024)}KB）` : head
})
const base64SizeLabel = computed(() => {
  const n = (form.response_body || '').length
  // 原式直接 Math.round(n/1024) + 'KB'：正文 100 字节显示「0KB」，
  // 而它上方的折叠条摘要正把那段正文显示出来 —— 两处自相矛盾。
  if (n < 1024) return `${n} 字符`
  return `${Math.round(n / 1024)}KB`
})

const binaryShapeWarning = computed(() =>
  binaryShapeWarningFor(responseFormat.value, form.response_body),
)

const assetPickerVisible = ref(false)



/**
 * 预览卡的 dirty。**直接用 `hasUnsavedChanges()`，没有任何短路。**
 *
 * ## 这里曾经有一条「优化」，被本仓自己的测试推翻了**两次**（记录在此，
 *   是为了让下一个人别再想一遍）：
 *
 * 1. 第一版判 `len(body) > 65536`（= 后端 `INLINE_MAX_BYTES`，限的是**解码后
 *    的字节**）。注释声称「已保存行正文必然 <64KB」—— **该不变式不存在**：
 *    base64 文本整串上限是 `INLINE_MAX_BODY_CHARS = 174760`。一张 60000 字节的
 *    PNG（正文 80000 字符）合法可保存却被判成 dirty，刷新也救不回来。
 *    —— 复审 C-1（Critical）。
 * 2. 改成 174760 之后**仍然被推翻**。⚠️ **2026-10-05：本条原先引用的
 *    事实已失效，引用它的那句一并改掉**（**结论没改**，见下面那段）。
 *    原文写的是 `tests/test_asset_response.py` 的
 *    `test_update_without_delay_fields_still_checked`「断言一次**不带**
 *    `response_format` 的 PUT 写入 `INLINE_MAX_BYTES*2` 字节的图返回 **200**」
 *    —— **那条用例现在断言 400**：上一笔 `85503a5` 修的就是它原先能过的那个洞
 *    （请求不带 format 时生效格式取自**库里那一行**，路由层照样过闸门；
 *    同一条用例第二段显式带 `response_format=image` 才是 422）。
 *    所以「库里可以存在一条比上界多 4 字符的行」这个**具体证据已经没有了**：
 *    经 PUT 这条路，174764 字符的正文一个字节都进不去。
 *
 * **结论（不变）：上界在前端根本不可证。** 依据换成现在真实成立的那条 ——
 * 能落进库里的路径不止 Pydantic/路由层那一条：**版本回滚 / 回收站还原 /
 * 审计还原**三条直接 `setattr` / `ApiExample(**kwargs)`，既不经 Pydantic 也不经
 * `routers/examples.py` 那道闸门（同一份记录见 `examples.py::update_example`
 * 里「三条绕过路径不经这里」那段注释）。这三条一旦落进库里一行超上界的正文，
 * 前端就仍然会对着它显示「有未保存的改动」而用户存不回去。所以
 * 「前端长度 > 上界 ⇒ 必然未保存」这句话**永远修不稳** ——
 * 同一形态已经错了两次，第三次就该换掉机制而不是再换一个数字。
 *
 * **代价（如实记）**：2MB 正文时每帧 `JSON.stringify(整个 form)` 一次。
 * 那是**浪费，不是错**（结果是正确的），且折叠条本身已经把 Monaco 摘掉了。
 * 真要治，方向是给 `hasUnsavedChanges()` 换一条便宜的比较（先比长度、
 * 长度相同再比串），而不是在前端复刻一份会漂移的长度上限。
 */


/** 选中资源 → 往 body 写 asset:<id>。body 仍可见可改（专家可直接写） */
/**
 * 「引用资源」按格式分两条路 —— 塞进正文的东西**语义不同**，不能一套代码：
 *
 * - `asset`：正文填 `asset:<id>`，那只是一个**引用**，运行时才去取字节，
 *   所以多大的资源都能引。
 * - `image`：正文必须是资源的 base64 **本体**（该格式的正文形态就是内联数据，
 *   见 `asset_response.py`），因此受内联上限约束。
 *
 * 两条路的**判据都在 utils/assetLibrary.ts**（纯函数、可单测），这里只做副作用。
 */
async function onAssetPicked(a: Asset) {
  if (responseFormat.value === 'asset') {
    form.response_body = `asset:${a.id}`
    ElMessage.success(`已引用资源 #${a.id}`)
    return
  }
  // ---- image：内联 base64 ----
  // ⚠️ 先按 size_bytes 拒（不下载）；落地前再按实际字节数核一次，
  // 因为列表里的 size_bytes 可能是陈的（资源刚被替换过）。
  const refusal = inlineImageRefusalFor(a)
  if (refusal) {
    ElMessage.warning(refusal)
    return
  }
  try {
    const pid = props.projectId
    if (!pid) {
      ElMessage.error('缺少项目上下文，无法读取资源')
      return
    }
    const blob = (await fetchAssetBlob(pid, a.id)).data
    const late = inlineImageRefusalFor({ ...a, size_bytes: blob.size })
    if (late) {
      ElMessage.warning(late)
      return
    }
    form.response_body = await blobToBase64(blob)
    ElMessage.success(
      `已内联 ${formatBytes(blob.size)} 为 base64（${form.response_body.length} 字符）`,
    )
  } catch (e) {
    ElMessage.error(`读取资源失败：${(e as Error)?.message || e}；请改用「资源」格式引用它`)
  }
}

/** Blob → base64 文本。走 FileReader 而不是手写 charCode 循环：
 *  后者在 64KB 上要跑 65536 次 String.fromCharCode，而上限是会长的
 *  （INLINE_MAX_BYTES 是后端常量）。FileReader 交给浏览器原生实现。 */
function blobToBase64(blob: Blob): Promise<string> {
  return new Promise<string>((resolve, reject) => {
    const fr = new FileReader()
    fr.onload = () => resolve(String(fr.result || ''))
    fr.onerror = () => reject(fr.error || new Error('读取失败'))
    fr.readAsDataURL(blob)
  }).then((dataUrl) => {
    // readAsDataURL 会带上 `data:<mime>;base64,` 前缀。后端认这个前缀
    // （asset_response.py 有 RFC 2397 的解析），但**不带 mime** 的裸串也认，
    // 这里剥掉：留前缀会让正文凭空多出与格式无关的字符串，而 image 格式的
    // Content-Type 由后端按实际字节判定，不靠这个前缀
    const i = dataUrl.indexOf(',')
    return i >= 0 ? dataUrl.slice(i + 1) : dataUrl
  })
}

/** 按钮上的提示：说清「点了会发生什么」，两种格式的后果差别很大。 */
const assetPickHint = computed(() =>
  responseFormat.value === 'image'
    ? `从资源库选一张图，把它的字节以 base64 内联进正文（上限 ${formatBytes(INLINE_IMAGE_MAX_BYTES)}，超了请改用「资源」格式）`
    : '从资源库选素材，往正文插入 asset:<资源ID>（引用，不限大小）',
)

/**
 * 「这个格式该怎么填」—— 写在编辑器里，不只写在手册里。
 *
 * 两条都是实测用户问出来的：
 * - 「图片里我引用资源为什么不行？按理来说应该不用限制 64KB」
 *   → 因为图片格式**不是引用**，是把字节**内联进正文**。正文存在示例行里，
 *     而且每次保存都会被复制进 `example_versions`（保留最近 50 版）——
 *     3MB 正文 × 50 版 = 150MB。那个 64KB 是**后端既有不变式**
 *     （`asset_response.INLINE_MAX_BYTES`），不是前端定的，去掉会让版本表炸。
 *     要用大图就用「资源」格式，那是引用，没有这条限制。
 * - 「我要引用外部链接，这里怎么填？」
 *   → 路径存在，但编辑器从没告诉过任何人：资源库建「链接」型资源 → `asset:<id>`
 *     引用 → 运行时 302，平台服务端**永不请求**那个地址（所以没有 SSRF 面）。
 */
const binaryFormatHowto = computed(() =>
  responseFormat.value === 'image'
    ? '本格式是「把图片字节内联进正文」，不是引用：正文填 base64' +
      '（可带「data:image/png;base64,」前缀）。因此受 ' +
      `${formatBytes(INLINE_IMAGE_MAX_BYTES)} 限制 —— 正文存在示例行里，` +
      '每次保存还会复制进历史版本（留 50 版）。' +
      '大图请改用「资源」格式，那是引用、不受此限。'
    : '本格式是「引用」：正文填「asset:<资源ID>」，如「asset:12」。' +
      '要引用「外部链接」，先在资源库新建一个「链接」型资源填入地址，' +
      '再用「asset:<资源ID>」引用它 —— 运行时 302 跳到那个地址，' +
      '平台服务端不会去请求它（所以私网地址也能存）。',
)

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
function onFormatChange(fmt: string) {
  responseFormat.value = fmt
  // 切格式就复位折叠态：上一轮展开过的 2MB 正文不该带进新一轮，
  // 而且「折叠」这个状态只对 image/asset 有意义（其余格式永远展开）。
  base64Expanded.value = false
  // M18：把格式作为 example 的一等公民字段写入；保存后后端会以此为
  // Content-Type 派发依据（前提是用户没显式在响应头里写 Content-Type）。
  // 这条改动是修复"切了 XML 但请求仍返回 JSON"的根因——之前依赖响应头
  // 同步，一旦 key 写错（例如写成 "Content"），后端就走兜底 application/json。
  ;(form as any).response_format = fmt
  // ⚠️ asset 格式**不动 Content-Type**（规格 §9：它的 CT 由具体资源决定）。
  // 原来会掉进下面的兜底分支写出 `application/json` —— 那是纯错误信息：
  // 运行时会忽略显式 CT（§6 的优先级反转只在 image/asset 上），所以这个头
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
  // 反推优先级：
  //   1) example.response_format（M18 新字段，权威）
  //   2) response_headers.Content-Type（兼容老数据 / 用户手填的情况）
  //   3) 都没有：保持当前 responseFormat（默认 json）
  //
  // ⚠️ `asset` 只由第 1 步决定，**第 2 步对它跳过**（规格 §9 已定）。
  // 原因：asset 的 CT 由**具体那个资源**决定（png / pdf / text 都可能），
  // 从 CT 反推回去是**不可逆**的 —— 一个 `application/pdf` 的 CT 既可能是
  // asset，也可能是手填的普通文本响应；猜错就是「保存后格式被悄悄改掉」。
  //
  // 这一步**必须在**落到 CT 反推之前 return，否则下面的 `includes` 会拿
  // asset 模板里残留的 CT（比如 `application/json`）把 tab 拨回 JSON。
  const fmtField = ((form as any).response_format || '').toString().toLowerCase()
  if (fmtField && (isReverseUnmappableFormat(fmtField) || RESP_FORMAT_TO_CT[fmtField])) {
    responseFormat.value = fmtField
    return
  }
  // ⚠️ `image` 反过来是**要的**：`data:` URI 自称的 mime 不可信，但
  // response_format 字段本身是权威的（用户选的就是这个格式）。
  const hdrs: Record<string, any> = (form.response_headers as any) || {}
  const key = findContentTypeKey(hdrs)
  if (!key) return
  const ctValue = String(hdrs[key] || '').toLowerCase().trim()
  // 用 includes 是为了兼容 "application/json; charset=utf-8" 这种带参数的写法
  for (const [fmt, ct] of Object.entries(RESP_FORMAT_TO_CT)) {
    if (ctValue.includes(ct)) {
      responseFormat.value = fmt
      return
    }
  }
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
      // 先尝试 JSON.parse，如果内容不是合法 JSON 则做一个美化缩进
      let result = body.trim()
      try {
        const parsed = JSON.parse(result)
        result = JSON.stringify(parsed, null, 2)
      } catch {
        // 不是标准 JSON，但用户选了 JSON 格式——尝试兜底美化
        // 可能包含模板表达式 ${}，JSON.parse 会失败，只做简单 trim
        result = result
      }
      form.response_body = result
      notify.success('JSON 已格式化')
    } else if (fmt === 'xml') {
      // 复用 formatXml：叶子节点合并一行，不断开 <code>0</code> 这类行内元素
      form.response_body = formatXml(body)
      notify.success('XML 已格式化')
    } else if (fmt === 'html') {
      // 复用 formatXml（含 HTML 空元素处理）：叶子节点合并一行
      form.response_body = formatXml(body)
      notify.success('HTML 已格式化')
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
  const fmtMode: 'json' | 'text' = responseFormat.value === 'json' ? 'json' : 'text'
  if (!tpl.trim()) {
    preview.value = { ok: true, mode: 'text', output: '' }
    issues.value = []
    // 空模板 = 没有可被快照喂的 ${vars.bank.*}，标注必须一起清。
    // 留着它会让用户对着一个空预览还挂着「上次调用的值」，那是在说谎
    // （没有模板，就没有"上次调用的值"被用上了）
    snapshotNote.value = { text: '', stale: false, detail: '' }
    editorRef.value?.clearMarkers()
    return
  }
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
        request: requestCtx.value,
        // project_id 只用于读「上次快照」，让 ${vars.bank.*} 在编辑器里
        // 直接渲染得出来（不必每次点「试一试」）。没有项目上下文时不传，
        // 行为与 0042 之前一致。
        project_id: props.projectId || null,
      }, { silent: true }),
      validateTemplate({ template: tpl, mode: 'auto' }, { silent: true }),
    ])

    const previewData =
      previewRes.status === 'fulfilled'
        ? previewRes.value.data
        : ({ ok: false, mode: 'auto', error: previewRejectError(previewRes.reason) } as PreviewResult)
    preview.value = previewData
    // 新鲜度标注与 preview.value **分开存**：标注要在预览失败时也留着
    // （用户拿到一个报错的同时仍需要知道那个值有多旧），跟着 preview.value
    // 走会在失败分支里一起被换掉。
    snapshotNote.value = snapshotLabel(previewData.snapshot)

    const validateIssues =
      validateRes.status === 'fulfilled' ? validateRes.value.data.issues : []
    // 把后台校验问题写到右下角问题列表（与点"校验"按钮一致）
    issues.value = validateIssues

    syncCombinedMarkers(previewData, validateIssues)
  } catch {
    preview.value = {
      ok: false,
      mode: 'auto',
      error: { code: 'request_failed', message: '预览接口请求失败' },
    }
    // 标注**不清**：上一次成功拿到的快照仍然在界面上，而这次预览请求
    // 失败了 —— 清掉它等于让用户以为"这个变量从来没被捕获过"，
    // 与真相（只是这次请求没成）不符。
  }
}

/**
 * 把 validate + preview 错误合并成 monaco markers。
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

  if (markers.length === 0) {
    editorRef.value.clearMarkers()
  } else {
    editorRef.value.setMarkers(markers)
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
    onFormatBody({ silent: true })
    const payload = toRaw(form)
    const { data } = await updateExample(payload.id, payload, opts.source)
    // silent：被「保存并试一试/填入并保存」等复合动作复用时不弹本提示，
    // 由调用方弹一个带完整语义的提示（避免双弹窗，2026-08-31 用户反馈）
    if (!opts.silent) ElMessage.success(`模板「${form.name || ''}」已保存`)
    // 先把服务器返回值合入 form，再用 form 当前状态做 snapshot，
    // 保证 snapshot 的属性顺序与 form 一致，避免对比误判为有修改
    Object.assign(form, data)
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
    preview.value = null
    issues.value = []
    // 切到另一条接口 → 快照标注跟着清。留着上一条的标注就是在指着
    // 别人的值说话（哪怕同一个项目，不同接口的前置步骤也不同）
    snapshotNote.value = { text: '', stale: false, detail: '' }
    // 反推 responseFormat：让"返回格式"和响应头里的 Content-Type 一致
    syncFormatFromHeaders()
    schedulePreview()
    // modelValue 变化时同步路由匹配条件
    initMatchConditions()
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

/* 两层页签（Postman 风格）：顶层 el-tabs + 页内 segmented 子切换。
 * 子切换用 v-show 显隐（非 v-if），Monaco / KvEditor 实例常驻不重建；
 * el-tab-pane 开 lazy，未进过的页签不初始化 Monaco。 */
.ee-tabs { padding: 0 4px; }
.ee-tabs :deep(.el-tabs__header) { margin-bottom: 10px; }
/* 与卡片标题（13px）对齐：顶层页签默认 14px 在本卡偏大 */
.ee-tabs :deep(.el-tabs__item) { font-size: 13px; }
.ee-sub-seg { margin-bottom: 10px; }
/* 子切换与 small 控件（输入框/按钮 12px）对齐，size=small 兜底之外再锁一行 */
.ee-sub-seg :deep(.el-segmented__item-label) { font-size: 12px; }
/* 分段外框圆角向系统输入框（8px）看齐：容器 8px，滑动指示与选项 6px */
.ee-sub-seg.el-segmented { border-radius: 8px; }
.ee-sub-seg :deep(.el-segmented__item-selected) { border-radius: 6px; }
.ee-sub-seg :deep(.el-segmented__item) { border-radius: 6px; }

.ee-section-title {
  font-size: 13px;
  font-weight: 600;
  color: #606266;
  margin-bottom: 6px;
  display: inline-flex;
  gap: 6px;
  align-items: center;
}

/* 响应模板「现代化卡片头」：分两行
 * - 第一行：标题左 + 返回格式分段控件右；视觉上呼应卡片标题感
 * - 第二行：工具按钮带；左对齐紧凑排布，按语义分组用浅色竖线分隔
 *
 * 选择两行而不是一行，是因为单行在中等宽度（如 800~1000px）下挤压
 * 会让"分段控件"和"按钮带"同时换行，反而出现错位。两行布局即便在
 * 窄屏依然干净：第一行始终是 标题 ↔ 格式切换，第二行才是工具。
 */
.tpl-head {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-bottom: 8px;
}
.tpl-head-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.tpl-head-row-top {
  justify-content: space-between;
}
.tpl-head-title {
  font-size: 13px;
  font-weight: 600;
  color: #606266;
  letter-spacing: 0.2px;
}
.tpl-format-switch { flex: 0 0 auto; }

/* 工具栏：左对齐紧凑按钮带；浅色背景营造"工具区"语义 */
.tpl-toolbar {
  gap: 4px;
  padding: 4px 6px;
  background: #fafbfc;
  border: 1px solid #ebeef5;
  border-radius: 6px;
}
.tpl-toolbar .el-button {
  padding-left: 8px;
  padding-right: 10px;
}
/* Element Plus 默认的 .el-button + .el-button { margin-left: 12px } 会漏进工具条：
   el-tooltip 只有一个子节点时不产生包裹元素，按钮成了相邻兄弟，
   于是「试一试」之后每个按钮各多 12px，与本行 gap 叠成 16px 间距——
   单行因此差 6px 就把「历史版本」折到第二行。间距统一交给 gap，这里抹平。 */
.tpl-toolbar .el-button + .el-button { margin-left: 0; }
.tpl-toolbar .btn-text { margin-left: 4px; }
/* B4：base64 折叠条。底色跟着 CodeTemplateCard 的深色代码卡（#1e1e1e），
   不用浅色 —— 折叠态下面就是深色区，浅色块会割裂。 */
.tpl-b64-fold {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 12px;
  border-radius: 8px;
  background: #252526;
  color: #9cdcfe;
  font-size: 12px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
.tpl-b64-sum {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tpl-b64-placeholder {
  padding: 10px 12px;
  border-radius: 8px;
  background: #252526;
  color: #808080;
  font-size: 12px;
}
/* 形态不符告警：深色底 + 警告色，与折叠条区分开。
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
  flex: 1;
  min-height: 360px;
  margin-bottom: 8px;
  display: flex;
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
.err-path { margin: 4px 0 0; font-size: 12px; color: #606266; }

/* 快照新鲜度标注（2026-10-02）
   正常态用中性灰（它是"辅助信息"，不该抢预览本身的注意力）；
   stale 用琥珀 + ⚠ —— 因为 stale 时预览**照样能渲染**，那份值看起来完全正常，
   唯一能让用户意识到"它不是当前这条配置的产物"的线索就是这一行。
   这正是 AGENTS.md 说的「让人相信一条测过但没测当前这一条的规则」的防线。 */
.preview-snapshot {
  margin: 6px 0 0;
  font-size: 12px;
  line-height: 1.6;
  color: #909399;
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px;
}
.preview-snapshot .snapshot-text { font-weight: 600; }
.preview-snapshot .snapshot-detail { color: #a8abb2; }
.preview-snapshot.stale { color: #e6a23c; }
.preview-snapshot.stale .snapshot-detail { color: #b8823a; }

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

/* F1：code 卡头部图标——深底浅灰 #858585（vs #1e1e1e 对比度约 4.5:1，≥3:1），
 * hover/focus 变白，删除 hover 保持红系；点击区（含 padding）≥24×24。
 * 只覆写 element-plus link 按钮的 CSS 变量（不写 color 明文），避免 scoped 高
 * 特异性 base 规则压住人家的 :hover 规则导致 hover 不变色。 */
.ee-code-action.el-button.is-link {
  --el-button-text-color: #858585;
  --el-button-hover-link-text-color: #fff;
  --el-button-active-color: #fff;
  min-width: 24px;
  min-height: 24px;
  padding: 4px;
}
/* 删除类图标的配色统一走 theme.css 的 .mp-icon-danger（静止灰、悬停红），
   原先这里靠覆写 --el-button-hover-link-text-color 单独实现，已随口径统一移除 */
/* 换行开关 glyph：⏎ 文字符号，等宽、与图标视觉对齐；开启态用主题蓝高亮，
 * 沿用 CSS 变量覆写（同 F1，不写 color 明文，hover 仍变白） */
.wrap-glyph {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 14px;
  line-height: 1;
  font-style: normal;
}
.ee-code-action.is-wrap-on.el-button.is-link {
  --el-button-text-color: #409eff;
}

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
  margin-top: 12px;
  border: 1px solid #ebeef5;
  border-radius: 4px;
  padding: 10px 12px;
  background: #fafbfc;
}

.ee-card-match {
  border-left: 3px solid #409eff;
}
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

/* 「怎么填」引导区：比折叠条深一档的字色，主次分明又不抢正文。
   要照着写的字面量（asset:<资源ID>）沿用全站惯例加「」，不用 code 标签 ——
   这里是纯文本插值，<code> 得靠 v-html 才能生效，而那等于给一段含用户
   可控内容的字符串开 HTML 口子，不值得。 */
.tpl-b64-howto {
  margin: 8px 0 0;
  padding: 10px 12px;
  border-radius: 8px;
  background: #252526;
  font-size: 12px;
  line-height: 1.7;
}
.tpl-b64-howto-lead { margin: 0; color: #c0c4cc; }
.tpl-b64-howto-sub { margin: 6px 0 0; color: #808080; }
</style>
