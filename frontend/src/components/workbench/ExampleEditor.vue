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
          <el-input v-model="form.name" style="width: 150px" />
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
            <span class="ee-card-hint">按左侧模式路由到本响应模板（含默认模板）；条件全空的默认模板作为纯兜底。打开右侧“试一试”抽屉可执行命中测试。匹配值后端按字面比对，变量写法仅用于编辑态着色与悬浮预览。</span>
            <help-icon tip="查看手册：响应模板级匹配条件" anchor="stub-conditions" />
          </div>
          <el-segmented v-model="activeMatch" :options="matchSegOptions" size="small" class="ee-sub-seg" />

          <!-- Header 条件 -->
          <div v-show="activeMatch === 'headers'">
          <div class="ee-match-group">
            <div class="ee-match-group-title">
             Header 条件
            </div>
            <div class="ee-match-items">
              <div v-if="!matchConditions.headers.length" class="ee-match-empty">暂无 Header 条件，不限制请求头</div>
              <div v-for="(item, idx) in matchConditions.headers" :key="item._key" class="ee-match-item">
                <el-autocomplete v-model="item.key" :disabled="readonly" :fetch-suggestions="headerNameSuggestions" placeholder="Header 名（联想）" size="small" class="ee-match-key" clearable @select="(v: any) => { item.key = v.value }" />
                <el-tooltip :content="getMatchOperatorHelp(item.operator)" placement="top" :disabled="!getMatchOperatorHelp(item.operator)">
                  <el-select v-model="item.operator" size="small" class="ee-match-op" :disabled="readonly">
                    <el-option label="等于" value="equalTo" />
                    <el-option label="不等于" value="notEqual" />
                    <el-option label="包含" value="contains" />
                    <el-option label="不包含" value="notContains" />
                    <el-option label="正则" value="matches" />
                    <el-option label="存在" value="exists" />
                    <el-option label="不存在" value="absent" />
                  </el-select>
                </el-tooltip>
               <VarInput v-if="!['absent','exists'].includes(item.operator)" v-model="item.value" :readonly="readonly" :placeholder="getMatchValuePlaceholder(item.operator)" :bank-vars="captureVarNames" :bank-var-sources="bankVarSources" :request-ctx="requestCtx" class="ee-match-val" />
              <el-tooltip v-if="['equalTo','notEqual','contains','notContains'].includes(item.operator)" content="忽略大小写" placement="top">
                 <button type="button" class="ci-toggle" :class="{ active: item.caseInsensitive }" :disabled="readonly" @click="item.caseInsensitive = !item.caseInsensitive">Aa</button>
               </el-tooltip>
               <el-tooltip v-if="item.operator === 'matches'" content="测试正则（浏览器端校验，仅供参考）" placement="top">
                 <el-button size="small" link type="primary" @click="testMatchRegex(item)">测</el-button>
               </el-tooltip>
               <el-button size="small" link type="danger" v-if="!readonly" @click="removeMatchCondition('headers', idx)"><el-icon><delete /></el-icon></el-button>
             </div>
           </div>
            <el-button v-if="!readonly" size="small" class="ee-match-add" @click="addMatchCondition('headers')"><el-icon><plus /></el-icon>添加 Header</el-button>
          </div>
          </div>

          <!-- Query 条件 -->
          <div v-show="activeMatch === 'query'">
          <div class="ee-match-group">
           <div class="ee-match-group-title">
            Query 条件
           </div>
           <div class="ee-match-items">
             <div v-if="!matchConditions.query.length" class="ee-match-empty">暂无 Query 条件，不限制查询参数</div>
             <div v-for="(item, idx) in matchConditions.query" :key="item._key" class="ee-match-item">
               <el-input v-model="item.key" :disabled="readonly" placeholder="Query 参数名" size="small" class="ee-match-key" />
               <el-tooltip :content="getMatchOperatorHelp(item.operator)" placement="top" :disabled="!getMatchOperatorHelp(item.operator)">
                 <el-select v-model="item.operator" size="small" class="ee-match-op" :disabled="readonly">
                   <el-option label="等于" value="equalTo" />
                   <el-option label="不等于" value="notEqual" />
                   <el-option label="包含" value="contains" />
                    <el-option label="不包含" value="notContains" />
                   <el-option label="正则" value="matches" />
                   <el-option label="存在" value="exists" />
                   <el-option label="不存在" value="absent" />
                 </el-select>
               </el-tooltip>
              <VarInput v-if="!['absent','exists'].includes(item.operator)" v-model="item.value" :readonly="readonly" :placeholder="getMatchValuePlaceholder(item.operator)" :bank-vars="captureVarNames" :bank-var-sources="bankVarSources" :request-ctx="requestCtx" class="ee-match-val" />
               <el-tooltip v-if="['equalTo','notEqual','contains','notContains'].includes(item.operator)" content="忽略大小写" placement="top">
                 <button type="button" class="ci-toggle" :class="{ active: item.caseInsensitive }" :disabled="readonly" @click="item.caseInsensitive = !item.caseInsensitive">Aa</button>
               </el-tooltip>
               <el-tooltip v-if="item.operator === 'matches'" content="测试正则（浏览器端校验，仅供参考）" placement="top">
                 <el-button size="small" link type="primary" @click="testMatchRegex(item)">测</el-button>
               </el-tooltip>
               <el-button size="small" link type="danger" v-if="!readonly" @click="removeMatchCondition('query', idx)"><el-icon><delete /></el-icon></el-button>
             </div>
           </div>
            <el-button v-if="!readonly" size="small" class="ee-match-add" @click="addMatchCondition('query')"><el-icon><plus /></el-icon>添加 Query</el-button>
          </div>
          </div>

          <!-- Path 条件：仅 path 里声明了 {param} 的接口展示 -->
          <div v-show="activeMatch === 'path'">
          <div v-if="hasPathParams" class="ee-match-group">
            <div class="ee-match-group-title">
              Path 条件
            </div>
           <div class="ee-match-items">
              <div v-if="!matchConditions.path.length" class="ee-match-empty">暂无 Path 条件，不限制路径参数（{{ apiPathParams.join('、') }}）</div>
              <div v-for="(item, idx) in matchConditions.path" :key="item._key" class="ee-match-item">
                <el-autocomplete v-model="item.key" :disabled="readonly" :fetch-suggestions="pathParamSuggestions" placeholder="路径参数名" size="small" class="ee-match-key" clearable @select="(v: any) => { item.key = v.value }" />
                <el-tooltip :content="getMatchOperatorHelp(item.operator)" placement="top" :disabled="!getMatchOperatorHelp(item.operator)">
                  <el-select v-model="item.operator" size="small" class="ee-match-op" :disabled="readonly">
                    <el-option label="等于" value="equalTo" />
                    <el-option label="不等于" value="notEqual" />
                    <el-option label="包含" value="contains" />
                     <el-option label="不包含" value="notContains" />
                    <el-option label="正则" value="matches" />
                    <el-option label="存在" value="exists" />
                    <el-option label="不存在" value="absent" />
                  </el-select>
                </el-tooltip>
               <VarInput v-if="!['absent','exists'].includes(item.operator)" v-model="item.value" :readonly="readonly" :placeholder="getMatchValuePlaceholder(item.operator)" :bank-vars="captureVarNames" :bank-var-sources="bankVarSources" :request-ctx="requestCtx" class="ee-match-val" />
                <el-tooltip v-if="['equalTo','notEqual','contains','notContains'].includes(item.operator)" content="忽略大小写" placement="top">
                  <button type="button" class="ci-toggle" :class="{ active: item.caseInsensitive }" :disabled="readonly" @click="item.caseInsensitive = !item.caseInsensitive">Aa</button>
                </el-tooltip>
                <el-tooltip v-if="item.operator === 'matches'" content="测试正则（浏览器端校验，仅供参考）" placement="top">
                  <el-button size="small" link type="primary" @click="testMatchRegex(item)">测</el-button>
                </el-tooltip>
                <el-button size="small" link type="danger" v-if="!readonly" @click="removeMatchCondition('path', idx)"><el-icon><delete /></el-icon></el-button>
              </div>
            </div>
             <el-button v-if="!readonly" size="small" class="ee-match-add" @click="addMatchCondition('path')"><el-icon><plus /></el-icon>添加 Path</el-button>
           </div>
           <div v-else class="ee-match-empty">当前接口无路径参数</div>
           <!-- Path 组隐藏但有存量条件：提示不生效，可一键清除（不自动删，防误伤） -->
           <div v-show="hasHiddenPathConditions" class="ee-body-hidden-warn">
             <span>当前接口 path 里没有 {"{param}"} 占位，此处 {{ matchConditions.path.length }} 条 Path 条件会导致匹配失败</span>
             <el-button v-if="!readonly" link type="danger" size="small" @click="clearPathConditions">清除</el-button>
           </div>
           </div>

          <!-- Body 匹配条件：GET / HEAD / DELETE / OPTIONS 不展示 -->
          <div v-show="activeMatch === 'body'">
          <div v-if="canHaveBody" class="ee-match-group">
            <div class="ee-match-group-title">
             Body 匹配
            </div>
           <div class="ee-match-items">
             <div v-if="!matchConditions.body.length" class="ee-match-empty">暂无 Body 条件，不限制请求体</div>
             <div v-for="(item, idx) in matchConditions.body" :key="item._key" class="ee-match-item">
               <el-input
                 v-model="item.key" :disabled="readonly"
                 placeholder="字段路径：JSON 点号 / 表单 key / XML 标签 / $raw 整文"
                 size="small"
                 class="ee-match-key"
                 title="Body 字段路径：JSON 点号访问嵌套（user.address.city），数组下标（items[0]），也支持 JSONPath（$.data.id）；表单 body 直接写 key 名；XML 写标签路径（order.id，属性用 @id）；纯文本用 $raw 对整个原文做包含/正则匹配"
               />
               <el-tooltip :content="getMatchOperatorHelp(item.operator)" placement="top" :disabled="!getMatchOperatorHelp(item.operator)">
                 <el-select v-model="item.operator" size="small" class="ee-match-op" :disabled="readonly">
                   <el-option label="等于" value="equalTo" />
                   <el-option label="不等于" value="notEqual" />
                   <el-option label="包含" value="contains" />
                    <el-option label="不包含" value="notContains" />
                   <el-option label="正则" value="matches" />
                   <el-option label="存在" value="exists" />
                   <el-option label="不存在" value="absent" />
                 </el-select>
               </el-tooltip>
                 <VarInput
                   v-if="!['absent','exists'].includes(item.operator)"
                   v-model="item.value" :readonly="readonly"
                   :placeholder="getMatchValuePlaceholder(item.operator)"
                   :bank-vars="captureVarNames"
                   :bank-var-sources="bankVarSources"
                   :request-ctx="requestCtx"
                   class="ee-match-val"
                 />
               <el-tooltip v-if="['equalTo','notEqual','contains','notContains'].includes(item.operator)" content="忽略大小写" placement="top">
                 <button type="button" class="ci-toggle" :class="{ active: item.caseInsensitive }" :disabled="readonly" @click="item.caseInsensitive = !item.caseInsensitive">Aa</button>
               </el-tooltip>
               <el-tooltip v-if="item.operator === 'matches'" content="测试正则（浏览器端校验，仅供参考）" placement="top">
                <el-button size="small" link type="primary" @click="testMatchRegex(item)">测</el-button>
              </el-tooltip>
              <el-button size="small" link type="danger" v-if="!readonly" @click="removeMatchCondition('body', idx)"><el-icon><delete /></el-icon></el-button>
             </div>
           </div>
             <el-button v-if="!readonly" size="small" class="ee-match-add" @click="addMatchCondition('body')"><el-icon><plus /></el-icon>添加 Body 匹配</el-button>
            </div>
           <div v-else class="ee-match-empty">当前接口一般不带请求体</div>
           <!-- Body 组隐藏但有存量条件：提示不生效，可一键清除（不自动删，防误伤） -->
           <div v-show="hasHiddenBodyConditions" class="ee-body-hidden-warn">
             <span>{{ (apiMethod || 'GET').toUpperCase() }} 请求一般不带 body，此处 {{ matchConditions.body.length }} 条 Body 条件会导致匹配失败</span>
             <el-button v-if="!readonly" link type="danger" size="small" @click="clearBodyConditions">清除</el-button>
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
          <kv-editor label="" :model-value="(form.response_headers as any) || {}" :readonly="readonly" :vars-enabled="true" :bank-vars="captureVarNames" :bank-var-sources="bankVarSources" :request-ctx="requestCtx" @update:model-value="form.response_headers = $event" />
        </section>
            </div>
            <div v-show="activeResp === 'b'">
        <!-- 响应模板工具条（框上）：原 toolbar 整块原样搬移，只换位置；
             tooltip/事件/显隐条件与 AI 呼吸类全部保留 -->
        <div class="tpl-head-row tpl-toolbar" style="margin-bottom:8px">
          <!-- 片段：把常用模板片段插到光标处。SnippetMenu 自带 small el-button 风格，
               与下面四个按钮视觉对齐 -->
          <snippet-menu v-if="!readonly" @insert="onInsertSnippet" />
          <span class="tpl-toolbar-sep" aria-hidden="true" />
          <el-tooltip content="试一试：自动预填匹配条件与模板所需参数，再发送真实请求" placement="top">
            <el-button size="small" @click="onOpenTry">
              <el-icon><cpu /></el-icon><span class="btn-text">试一试</span>
            </el-button>
          </el-tooltip>
          <el-tooltip v-if="!readonly" content="AI 助手：用自然语言生成响应模板，有任务/未读结果时呼吸提醒" placement="top">
            <el-button size="small" :class="{ 'ai-btn-notify': aiNotifyCount > 0 }"
              @click="aiVisible = true">
              <el-icon><chat-dot-round /></el-icon><span class="btn-text">AI 助手</span>
              <span class="ai-dot" :class="{ on: aiEnabled, off: !aiEnabled }" :title="aiEnabled ? 'AI 已启用' : 'AI 未启用'" />
            </el-button>
          </el-tooltip>
          <el-tooltip v-if="!readonly" content="格式化：JSON 模板按 2 空格缩进整理" placement="top">
            <el-button size="small" @click="onFormatBody()">
              <el-icon><brush /></el-icon><span class="btn-text">格式化</span>
            </el-button>
          </el-tooltip>
          <el-tooltip v-if="!readonly" content="函数库：查看可用模板函数，点击插入到光标处" placement="top">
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
            </el-radio-group>
          </template>
          <template #actions>
            <el-tooltip v-if="!readonly" content="格式化：JSON 模板按 2 空格缩进整理" placement="top">
              <el-button size="small" link class="ee-code-action" @click="onFormatBody()">
                <el-icon><brush /></el-icon>
              </el-button>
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
            <el-tooltip v-if="!readonly" content="删除模板：清空响应模板内容（需二次确认）" placement="top">
              <el-button size="small" link type="danger" class="ee-code-action ee-code-action-danger" @click="onClearTemplate">
                <el-icon><delete /></el-icon>
              </el-button>
            </el-tooltip>
          </template>
          <template #editor>
            <template-editor ref="editorRef" :model-value="form.response_body || ''" class="tpl-monaco" :readonly="readonly" @update:model-value="onResponseBodyChange" />
          </template>

          <!-- 内嵌预览：各分支整体搬入 preview slot；空模板不传 slot（RULING-1），
               卡内 v-if="$slots.preview" 整块不渲染；校验面板删除，问题只经 markers + 此处错误展示 -->
          <template v-if="hasPreviewBody" #preview>
            <div class="preview-output">
              <div v-if="preview?.ok && responseFormat === 'json'" class="preview-box preview-json">
                <json-tree-view :text="preview.output || ''" format="json" />
              </div>
              <div v-else-if="preview?.ok && responseFormat === 'xml'" class="preview-box preview-xml">
                <json-tree-view :text="preview.output || ''" format="xml" />
              </div>
              <div v-else-if="preview?.ok && responseFormat === 'html'" class="preview-html-wrap">
                <div class="preview-html-view">
                  <div class="preview-html-bar">
                    <span class="preview-html-label">页面效果</span>
                    <button type="button" class="preview-html-open" @click="openPreviewNewWindow">新窗口打开</button>
                  </div>
                  <iframe class="preview-html-frame" sandbox="" :srcdoc="preview.output || ''"></iframe>
                </div>
                <div class="preview-html-label">源码</div>
                <div class="preview-box preview-html-src">
                  <json-tree-view :text="preview.output || ''" format="xml" />
                </div>
              </div>
              <pre v-else-if="preview?.ok" class="preview-box">{{ formatPreview(preview.output) }}</pre>
              <div v-else-if="preview?.error" class="preview-error">
                <el-alert type="error" :closable="false" show-icon>
                  <template #title>{{ preview!.error!.message }}</template>
                  <p v-if="preview!.error!.path" class="err-path">位置：{{ preview!.error!.path }}</p>
                </el-alert>
              </div>
              <div v-else class="preview-empty">预览加载中…</div>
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
              <span :class="{ 'ee-pre-over': preStepsBudget > 5000 }">前置步骤({{ preStepsCount }})</span>
            </template>
        <!-- 数据银行前置步骤：渲染前按序执行，产出注入 ${vars.bank.*} -->
        <section class="ee-card ee-card-match">
          <div class="ee-card-title">
            前置步骤（数据银行）
            <help-icon tip="查看手册：前置步骤与数据银行" anchor="data-bank" />
          </div>
          <div class="ee-prestep-desc">按顺序执行选中的数据银行操作，捕获的变量在模板里用 ${vars.bank.变量名} 引用。</div>
          <div v-if="(form.pre_steps || []).length" class="ee-prestep-budget">
            <span>累计超时预算 {{ preStepsBudget }} / 5000ms</span>
            <el-progress
              :percentage="Math.min(100, Math.round((preStepsBudget / 5000) * 100))"
              :status="preStepsBudget > 5000 ? 'exception' : 'success'"
              :show-text="false"
              class="ee-prestep-bar"
            />
            <span v-if="preStepsBudget > 5000" class="ee-prestep-over">超预算：串行总和超过网关 5s 线，可能整体超时</span>
          </div>
          <div class="ee-prestep-list">
            <div v-for="(step, i) in form.pre_steps || []" :key="i" class="ee-prestep-row">
              <span class="ee-prestep-idx">{{ i + 1 }}</span>
              <el-select v-model="step.op_id" size="small" placeholder="选择数据银行操作" style="flex: 1" :disabled="readonly">
                <el-option v-for="op in bankOps" :key="op.id" :value="op.id"
                  :label="`#${op.id} ${op.name}（${op.op_type === 'db_query' ? '数据库查询' : '接口请求'}）`" />
              </el-select>
              <el-tooltip content="失败继续：该步骤失败时跳过（用兜底变量）而不是整单 500" placement="top">
                <el-checkbox
                  :model-value="step.required === false"
                  :disabled="readonly"
                  size="small"
                  class="ee-prestep-optional"
                  @change="(v: boolean) => { step.required = v ? false : undefined }"
                >失败继续</el-checkbox>
              </el-tooltip>
              <el-button v-if="!readonly" size="small" text type="danger" @click="removePreStep(i)">移除</el-button>
            </div>
            <div class="ee-prestep-actions">
              <el-button v-if="!readonly" size="small" @click="addPreStep" :disabled="!bankOps.length">
                <el-icon><plus /></el-icon>添加步骤
              </el-button>
              <el-button v-if="!readonly" size="small" plain type="primary" @click="bankVisible = true; loadBankOps()">
                <el-icon><collection /></el-icon>管理数据银行
              </el-button>
            </div>
            <div v-if="!bankOps.length" class="ee-prestep-empty">{{ readonly ? '暂无数据银行操作' : '还没有数据银行操作——先到「管理数据银行」里新建一个' }}</div>
          </div>
        </section>
          </el-tab-pane>
        </el-tabs>
      </section>
    </div>

    <function-library
      v-model:visible="functionVisible"
      :request-ctx="requestCtx"
      @insert="onInsertSnippet"
    />
    <el-dialog
      v-model="versionsVisible"
      title="历史版本（保留最近 50 版）"
      width="760px"
      append-to-body
    >
      <template v-if="!versionDetail">
        <el-table :data="versions" size="small" v-loading="versionsLoading" max-height="420">
          <el-table-column prop="version_no" label="版本" width="76">
            <template #default="{ row }">
              <el-tag size="small" :type="row.version_no === versions[0]?.version_no ? 'success' : 'info'">
                v{{ row.version_no }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="来源" width="96">
            <template #default="{ row }">
              <el-tag size="small" :type="sourceTagType(row.source)">{{ sourceLabel(row.source) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="created_by_name" label="操作人" width="100" />
          <el-table-column label="时间" width="170">
            <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
          </el-table-column>
          <el-table-column prop="status_code" label="状态码" width="78" />
          <el-table-column prop="body_chars" label="正文字符" width="84" />
          <el-table-column label="操作" width="130" fixed="right">
            <template #default="{ row }">
              <el-button link size="small" type="primary" @click="viewVersion(row.version_no)">查看</el-button>
              <el-button v-if="!readonly" link size="small" type="warning" @click="onRollback(row.version_no)">回滚</el-button>
            </template>
          </el-table-column>
        </el-table>
        <div class="ver-hint">回滚会立即保存并记一条「回滚」版本——错误修改仍在历史中，可再次回滚。</div>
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
        <pre class="ver-body">{{ prettyBody(versionDetail.snapshot.response_body) }}</pre>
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
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, toRaw, watch, inject } from 'vue'
import { ChatDotRound, Clock, Cpu, Delete, DocumentCopy, FullScreen, MagicStick, Plus, Promotion, QuestionFilled, Timer, Brush} from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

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
import { smartFillCtx } from '@/utils/smartRequest'
import { readTasks, readUnread, checkTaskSilent, notifyCountOf } from '@/utils/aiNotify'
import { confirmAction } from '@/utils/confirm'
import { formatTime } from '@/utils/datetime'
import {
  escapeHtml,
  formatPreview,
  formatXml,
} from '@/utils/highlight'
import KvEditor from './KvEditor.vue'
import VarInput from './VarInput.vue'
import TemplateEditor from './TemplateEditor.vue'
import CodeTemplateCard from './CodeTemplateCard.vue'
import { copyToClipboard } from '@/utils/clipboard'
import HelpIcon from '@/components/common/HelpIcon.vue'
import JsonTreeView from '@/components/common/JsonTreeView.vue'
import SnippetMenu from './SnippetMenu.vue'
import AiAssistDrawer from './AiAssistDrawer.vue'
import DataBankDrawer from './DataBankDrawer.vue'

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
  const w = window.open(url, '_blank', 'noopener')
  if (!w) {
    URL.revokeObjectURL(url)
    ElMessage.error('新窗口被浏览器拦截，请允许弹出窗口后重试')
    return
  }
  window.setTimeout(() => URL.revokeObjectURL(url), 10000)
}

/** 删除模板：二次确认后置空（ElMessageBox.confirm；保存后才真正落库） */
async function onClearTemplate() {
  if (props.readonly) return
  try {
    await ElMessageBox.confirm(
      '确认清空响应模板？清空后需保存才生效，历史版本中仍可找回。',
      '删除模板',
      { type: 'warning', confirmButtonText: '确认清空', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  onResponseBodyChange('')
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

/** AI 未启用时跳项目设置 AI 配置 tab（新开页，保留当前编辑器状态） */
function onGotoProjectAiSettings() {
  const pid = props.projectId || 0
  if (pid) window.open(`/projects/${pid}?tab=ai`, '_blank')
}

/** REQ-017：试发送外呼风险项（前置步骤 + 模板 http_ 外呼函数） */
const tryRisks = computed<string[]>(() => {
  const risks: string[] = []
  const nSteps = (form.pre_steps || []).length
  if (nSteps > 0) risks.push(`含 ${nSteps} 个前置步骤（查库/外呼将真实执行）`)
  if (/\bhttp_(get|post)\s*\(/.test(form.response_body || '')) {
    risks.push('模板调用 http_ 函数（真实外部请求）')
  }
  return risks
})

/** REQ-050：前置步骤累计超时预算（Σtimeout vs 5s 网关线） */
const preStepsBudget = computed(() => {
  const byId = new Map((bankOps.value || []).map((o) => [o.id, o.timeout_ms || 0]))
  return (form.pre_steps || []).reduce((s, st: any) => s + (byId.get(st?.op_id) || 0), 0)
})
/** 前置步骤会捕获的银行变量名（供 AI 助手本地试运行用样例值） */
const captureVarNames = computed(() => {
  const ids = (form.pre_steps || []).map((s) => s.op_id)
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
onMounted(loadBankOps)
// REQ-025：带回放槽落地时自动打开试一试（一次性消费）
onMounted(() => {
  if (consumeReplaySlot()) tryVisible.value = true
})

function addPreStep() {
  if (!Array.isArray(form.pre_steps)) form.pre_steps = []
  form.pre_steps.push({ op_id: bankOps.value[0]?.id ?? 0 })
}
function removePreStep(i: number) {
  ;(form.pre_steps || []).splice(i, 1)
}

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
    ElMessage.success('已填入编辑器（未保存，可继续编辑后手动保存）')
    return
  }
  try {
    await onSave({ silent: true, source: 'ai_apply' }) // 版本历史里标记「AI 应用」
  } catch {
    ElMessage.error('保存失败，已填入编辑器，请检查表单修正后再试')
    return
  }
  if (mode === 'try') {
    onOpenTry()
    ElMessage.success('已保存并打开试一试，点「测试发送」验证的将是新模板')
  } else {
    ElMessage.success('已填入并保存')
  }
}

/** REQ-052：AI 覆盖落库前并排预览（当前 vs AI 生成），空模板直接过 */
async function confirmAiApply(template: string): Promise<boolean> {
  const old = (editorRef.value?.getValue?.() ?? form.response_body ?? '') as string
  if (!old.trim()) return true
  const LIMIT = 1500
  const cut = (t: string) => t.length > LIMIT ? t.slice(0, LIMIT) + '\n……（已截断）' : t
  try {
    await ElMessageBox.confirm(
      `<div style="margin-bottom:8px">当前模板 ${old.split('\n').length} 行 → AI 生成 ${template.split('\n').length} 行，确认覆盖？</div>` +
      `<div style="display:flex;gap:8px;max-height:320px;overflow:auto">` +
      `<pre style="flex:1;margin:0;padding:8px;background:#f5f7fa;border-radius:4px;font-size:12px;white-space:pre-wrap;word-break:break-all">${escapeHtml(cut(old))}</pre>` +
      `<pre style="flex:1;margin:0;padding:8px;background:#f0f9eb;border-radius:4px;font-size:12px;white-space:pre-wrap;word-break:break-all">${escapeHtml(cut(template))}</pre>` +
      `</div>`,
      '应用前确认',
      {
        dangerouslyUseHTMLString: true,
        confirmButtonText: '确认覆盖',
        cancelButtonText: '取消',
        customStyle: { width: '720px', maxWidth: '90vw' },
      },
    )
    return true
  } catch {
    return false
  }
}

// M14：命中测试相关状态
// 用本组件局部 ref 而不是塞到 form 里，因为它跟「未保存修改」无关，
// 不进入未保存对比；matchResult 重新点测试按钮时整体替换。
const exampleId = computed(() => form.id)

// ===== 路由匹配条件（参考 wiremock-ui predicate 设计） =====
interface MatchCondition {
  _key: string
  key: string
  operator: string
  value: string
  caseInsensitive?: boolean
}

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

/** REQ-016：正则行内测试（JS RegExp，search 语义，与 Python 基本一致） */
async function testMatchRegex(item: MatchCondition) {
  try {
    const { value } = await ElMessageBox.prompt(
      '输入样例值试匹配（浏览器端校验，仅供参考）',
      '正则测试',
      { confirmButtonText: '测试', cancelButtonText: '取消' },
    )
    let hit = false
    try {
      hit = new RegExp(item.value || '', item.caseInsensitive ? 'i' : '').test(value || '')
    } catch (e: any) {
      ElMessage.error(`正则非法：${e?.message || e}`)
      return
    }
    if (hit) ElMessage.success('命中：样例符合该正则')
    else ElMessage.warning('未命中：样例不符合该正则')
  } catch { /* 用户取消 */ }
}

function getMatchOperatorHelp(op: string): string {  const help: Record<string, string> = {
    equalTo: '精确匹配值，可开启忽略大小写',
    contains: '值包含指定子串即命中',
    notContains: '值不包含指定子串即命中',
    matches: '正则表达式匹配',
    absent: '请求中不包含该字段即命中',
    exists: '请求体中包含该字段路径即命中（不校验值）',
    notEqual: '值不等于指定值',
    equalToJson: 'JSON 深度相等：忽略 key 顺序、空格、缩进差异，例如 {"a":1,"b":2} 匹配 {"b":2,"a":1}',
    matchesJsonPath: 'JSONPath 表达式匹配请求体 JSON，例如 $.data.items[0].id 提取嵌套字段的值',
    equalToXml: 'XML 语义相等（忽略属性顺序）',
  }
  return help[op] || ''
}

function getMatchValuePlaceholder(op: string): string {
  const ph: Record<string, string> = {
    matches: '输入正则表达式，如 ^\d+$',
    equalToJson: '输入 JSON，如 {"key": "value"}',
    matchesJsonPath: '输入 JSONPath，如 $.data.items[0].id',
    equalToXml: '输入 XML',
  }
  return ph[op] || '输入匹配值'
}

function getMatchValueType(op: string): string {
  return (['equalToJson', 'matchesJsonPath', 'equalToXml'].includes(op)) ? 'textarea' : 'text'
}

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
/** Body 组被隐藏但还有存量条件：提示不生效，可一键清除 */
const hasHiddenBodyConditions = computed(() =>
  !canHaveBody.value && matchConditions.value.body.length > 0,
)
function clearBodyConditions() {
  matchConditions.value.body = []
  syncMatchConditionsToForm()
}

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
function clearPathConditions() {
  matchConditions.value.path = []
  syncMatchConditionsToForm()
}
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
/** 前置步骤条数（顶层 tab 计数用） */
const preStepsCount = computed(() => (form.pre_steps || []).length)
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

function onResponseBodyChange(next: string) {
  form.response_body = next
  schedulePreview()
}

/**
 * 响应格式 → Content-Type 映射（与"格式化/校验/预览"使用同一套语义）
 * 单独提出来：onFormatChange 和首次进入时反向推断都依赖这张表
 */
const RESP_FORMAT_TO_CT: Record<string, string> = {
  json: 'application/json',
  xml: 'application/xml',
  html: 'text/html',
  text: 'text/plain',
}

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
  // M18：把格式作为 example 的一等公民字段写入；保存后后端会以此为
  // Content-Type 派发依据（前提是用户没显式在响应头里写 Content-Type）。
  // 这条改动是修复"切了 XML 但请求仍返回 JSON"的根因——之前依赖响应头
  // 同步，一旦 key 写错（例如写成 "Content"），后端就走兜底 application/json。
  ;(form as any).response_format = fmt
  const ct = RESP_FORMAT_TO_CT[fmt] || 'application/json'
  const hdrs: Record<string, any> = { ...((form.response_headers as any) || {}) }
  const existing = findContentTypeKey(hdrs)
  if (existing) {
    hdrs[existing] = ct
  } else {
    hdrs['Content-Type'] = ct
  }
  form.response_headers = hdrs as any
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
  const fmtField = ((form as any).response_format || '').toString().toLowerCase()
  if (fmtField && RESP_FORMAT_TO_CT[fmtField]) {
    responseFormat.value = fmtField
    return
  }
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
      previewTemplate({ template: tpl, mode: 'auto', request: requestCtx.value }, { silent: true }),
      validateTemplate({ template: tpl, mode: 'auto' }, { silent: true }),
    ])

    const previewData =
      previewRes.status === 'fulfilled'
        ? previewRes.value.data
        : ({ ok: false, mode: 'auto', error: previewRejectError(previewRes.reason) } as PreviewResult)
    preview.value = previewData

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


// 第一次进编辑器立刻预览一次
schedulePreview()

// 父组件切换 example 时重置本组件状态
watch(
  () => props.modelValue,
  (next) => {
    Object.assign(form, next)
    preview.value = null
    issues.value = []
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
.tpl-toolbar .btn-text { margin-left: 4px; }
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

.preview-box {
  flex: 1;
  margin: 0;
  background: #262626;
  color: #d4d4d4;
  padding: 10px 12px;
  border: 1px solid #3e3e3e;
  border-radius: 8px;
  font-size: 12.5px;
  overflow: auto;
}
.preview-html-wrap { display: flex; flex-direction: column; gap: 6px; }
.preview-html-label { font-size: 12px; color: #909399; }
/* 页面效果暗框：白页面嵌在深色 chrome 里就不突兀（与 code 卡同 scale） */
.preview-html-view { background: #262626; border: 1px solid #3e3e3e; border-radius: 8px; padding: 10px 12px; }
.preview-html-bar { display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; }
.preview-html-bar .preview-html-label { margin: 0; }
.preview-html-open { background: none; border: 0; color: #9cdcfe; cursor: pointer; font-size: 12px; padding: 4px 6px; border-radius: 4px; }
.preview-html-open:hover { color: #fff; background: rgba(255,255,255,.08); }
.preview-html-frame { width: 100%; min-height: 220px; background: #fff; border: 0; border-radius: 6px; display: block; }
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
.ee-code-action-danger.el-button.is-link {
  --el-button-hover-link-text-color: #f56c6c;
  --el-button-active-color: #f56c6c;
}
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

/* 前置步骤（数据银行）：标题 + 独立说明行 + 行式列表 */
.ee-prestep-desc {
  font-size: 12px;
  font-weight: normal;
  color: #909399;
  line-height: 1.6;
  margin: 0 0 8px;
}
.ee-prestep-list {
  margin-top: 6px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.ee-prestep-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.ee-prestep-idx {
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--mp-color-primary-soft, #ecf5ff);
  color: var(--mp-color-primary, #409eff);
  font-size: 12px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: 0 0 auto;
}
.ee-prestep-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.ee-prestep-empty {
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-secondary);
}
/* REQ-050：超时预算条 */
.ee-prestep-budget {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: #909399;
  margin: 6px 0 2px;
}
.ee-prestep-bar { flex: 1; max-width: 220px; }
.ee-prestep-over { color: #f56c6c; }
/* F2：前置预算超 5000ms 时顶层页签 label 红色警示（pane 内预算条不动） */
.ee-pre-over { color: #f56c6c; font-weight: 600; }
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
.ee-match-group-title {
  font-size: 13px;
  font-weight: 600;
  color: #303133;
  margin-bottom: 8px;
  display: flex;
  align-items: center;
  gap: 6px;
}
.ee-match-item {
  display: flex;
  align-items: center;
  flex-wrap: nowrap;
  gap: 6px;
  margin-bottom: 2px;
  padding: 3px 4px;
  border-radius: 6px;
  background: transparent;
  border: 1px solid transparent;
  border-bottom: 1px solid #f0f2f5;
  transition: background .15s, border-color .15s;
}
.ee-match-item:hover {
  background: #f5f7fa;
  border-bottom-color: #dcdfe6;
}
/* 字段路径输入框：用等宽字体，因为 header/query/body 的 key 通常是
   代码标识符（如 I_MBLNR、X-Request-Id），等宽更易辨识 */
.ee-match-item :deep(.el-input__inner),
.ee-match-item :deep(.el-autocomplete .el-input__inner),
.ee-match-item :deep(.el-select__placeholder),
.ee-match-item :deep(.el-select__selected-item) {
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
  font-size: 13px;
}
/* 统一三组（header/query/body）控件宽度：单行不换行，key/val 允许收缩，
   Aa 与删除键固定在行尾，窄栏挤压输入框而不是换行/溢出 */
.ee-match-item :deep(.ee-match-key) { width: 150px; flex: 0 1 150px; min-width: 0; }
.ee-match-item :deep(.ee-match-op) { width: 104px; flex: 0 0 auto; }
.ee-match-item :deep(.ee-match-val) { width: auto; flex: 1 1 120px; min-width: 0; }
.ee-match-item :deep(.el-input),
.ee-match-item :deep(.el-select),
.ee-match-item :deep(.el-autocomplete) { min-width: 0; }
/* select 根设宽后内部 wrapper 撑满 */
.ee-match-item :deep(.ee-match-op .el-input__wrapper) { width: 100%; }
/* 操作符下拉：统一宽度、加圆角，配 wiremock-ui 风格的标签感 */
.ee-match-item :deep(.el-select .el-input__wrapper) {
  border-radius: 4px;
  box-shadow: 0 0 0 1px #dcdfe6 inset;
}
.ee-match-item :deep(.el-select .el-input__wrapper:hover) {
  box-shadow: 0 0 0 1px #c0c4cc inset;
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
.ci-toggle {
  width: 28px;
  height: 28px;
  border: 1px solid #dcdfe6;
  border-radius: 4px;
  background: #fff;
  color: #c0c4cc;
  font-size: 12px;
  font-weight: 700;
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
 cursor: pointer;
 flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: all .15s;
}
.ci-toggle:hover {
  border-color: #c0c4cc;
  color: #909399;
}
.ci-toggle.active {
  background: #ecf5ff;
  border-color: #409eff;
  color: #409eff;
}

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
.ver-body {
  max-height: 360px;
  overflow: auto;
  margin: 0;
  padding: 10px;
  background: #f5f7fa;
  border-radius: 4px;
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-all;
}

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
</style>
