<!--
  数据银行「操作」编辑弹窗（2026-09-29 从 DataBankDrawer 抽出，独立挂载）。

  为什么必须独立成一个组件：前后置步骤行上的 ✏️ 要求「只开这个操作的编辑弹窗，
  不开数据银行抽屉」。但 Element Plus 的 el-drawer 首开前不渲染 body（rendered 门），
  弹窗只要还挂在抽屉模板里，就必然连带把抽屉打开（此前就是靠 openOpById 先
  bankVisible=true 才画得出来）。抽出后抽屉与步骤行复用同一份表单，两边口径一致。

  ============================ 2026-09-29 Code 卡改造 ============================
  改造成调试闭环：**写 SQL → 试运行（不用保存）→ 在结果预览里点值回填成变量 → 保存**。
  四件事与它们的**承重前提**（改动时先读这四条，违反即返工）：

  1) **写操作必须「先计数 → 带票确认」两跳，且防重**。
     `previewOperation` 在 is_write=true 时第一次**只跑计数、绝不执行**，回
     `need_confirm` + `confirm_token`；确认后**重发同一请求**带
     `confirm_write/confirm_token` 才真执行（后端票据一次性，重放 409）。
     防重三道闸：`:loading` + 同步 `if (runLoading) return` + 请求序号丢弃
     （`runSeq`）。少任何一道，「快速点两下 ▶ = 两次写入」。

  2) **点值回填必须判 `kind` 而非 `typeof value`**。`PickableBodyBox` 发的
     `{path, value, kind}`：json 叶子也可能是字符串（`typeof` 判不出来），
     而 `kind:'text'` 的 path 恒为 `$.body`、value 是**整行字符串**。
     见 `applyPick` 里那段注释 —— 分派逻辑在**弹窗层**（组件无从知道自己挂
     db 还是 http 侧）。

  3) **http 侧的路径要补 `$.body` 前缀**。§4.7 裁决 http 预览只显示 body，
     所以 json 叶子的 path 是**相对 body** 的（`$.data.token`），而 capture
     是对**整个 result**（`{status, headers, body}`）求值的，真路径是
     `$.body.data.token`。漏这一步 = 静默零命中（→ 变量 null，无报错）。

  4) **`regex` 往返不得丢失**。映射在 `utils/opCaptureRules.ts`（展开式，
     有断言钉住），**不要**在本文件里再手抄一份字段表 —— 那正是当初
     「编辑任一已有操作再保存，所有正则静默消失」的成因。

  为什么编辑器用 textarea 而不用 TemplateEditor(Monaco)：那个组件注册的是
  **模板 DSL** 的自定义 Monarch（LANG_ID='mockapi-template'），拿来写 SQL
  会高亮成模板语法。Code 卡的深色外壳（#1e1e1e/#3e3e3e/圆角12）由
  `CodeTemplateCard` 提供，编辑器本体只需要一个同样深色的 textarea。
  Monaco 仍被用到，但只用在**格式化判定关键字**那一处（`utils/sqlTokens.ts`，
  按需动态 import，不进首屏）。

  搬来时顺带修掉的三处（都在本组件内闭环，不影响外部）：
  - AI 会话 id 每次打开重置：原实现跨操作复用 conversation_id，给 A 生成过 SQL
    再编辑 B 会把 B 的需求续到 A 的会话里（可能还是另一个数据源）。
  - 「用上次试运行结果填充」那个全局 tester 卡片已删：样例自动来自
    **本弹窗自己的**试运行结果，跨操作串味的可能从根上没了（父组件不再传
    lastRun，理由见 props 的注释）。
  - AI 未启用的提示指向「项目设置 → AI 配置」：AI 配置早已平移出抽屉，
    原文案指的 Tab 已经不存在。

  ============================ 2026-10-10 样式清理 ============================
   - `.op-code-input` 抽到 styles/theme.css 的**全局**定义（本地副本已删）。
     全局变量页的「放大查看」弹窗要复用同一套暗色代码框；留在本组件 scoped 里
     那边拿不到，只能重抄一份，而重抄的那份迟早会漂。声明逐字未改，变的只是
     作用域（详见 theme.css 里那段注释）。
   - 放大弹窗上那个 `class="op-expand-dark"` 是**死类**：全仓零条 CSS 定义它，
     挂在那儿纯属误导（看着像弹窗壳有暗色样式，其实暗色来自内部 textarea）。
     已删。删之前 grep 过全仓 src/ + scripts/ + docs/，只有这一处使用。
-->
<template>
  <el-dialog
    v-model="dialogVisible"
    :title="opForm.id ? t('bankOp.titleEdit') : t('bankOp.titleNew')"
    width="min(920px, 94vw)"
    append-to-body
    :close-on-click-modal="false"
  >
    <el-form :model="opForm" label-width="90px" size="small">
      <el-form-item :label="t('common.field.name')" required>
        <el-input v-model="opForm.name" maxlength="100" :disabled="readonly" />
      </el-form-item>
      <el-form-item :label="t('bankOp.type')" required>
        <el-radio-group v-model="opForm.op_type" :disabled="!!opForm.id || readonly">
          <el-radio-button value="db_query">{{ t('bankOp.typeDbQuery') }}</el-radio-button>
          <el-radio-button value="http_request">{{ t('bankOp.typeHttpRequest') }}</el-radio-button>
        </el-radio-group>
      </el-form-item>

      <template v-if="opForm.op_type === 'db_query'">
        <el-form-item :label="t('bankOp.datasource')" required>
          <el-select v-model="opForm.datasource_id" :disabled="readonly" :placeholder="t('bankOp.datasourcePlaceholder')">
            <el-option v-for="d in datasources" :key="d.id" :value="d.id"
              :label="`${d.name}（${d.host}:${d.port}/${d.database_name}）`" />
          </el-select>
        </el-form-item>

        <!-- SQL Code 卡：头栏（左 类型标识·行数 / 右 ✎⧉⛶ ▶ ✦）→ 编辑器 → 预览 -->
        <el-form-item :label="opForm.is_write ? t('bankOp.sqlLabelWrite') : t('bankOp.sqlLabelRead')" required>
          <code-template-card
            class="op-code-card"
            :preview-collapsed="previewCollapsed"
            @toggle-preview="togglePreviewCollapsed"
          >
            <template #format>
              <span class="cc-type">SQL</span>
              <span class="cc-sep">·</span>
              <!--
                超时 / 行数上限：原本在下方表单里（两行、各带标签），现在收进
                头部替代信息量很低的「N 行」。

                行内就地编辑：默认纯文本，点击原地换成输入框，失焦/回车确认、
                Esc 取消。不用 popover（浮层会遮住下方编辑器、还得再点一次才能
                关闭），也不用 el-input-number 的上下加减控件（头部空间窄，
                加减按钮挤掉数值；且它 type=number 时浏览器还会自带 spinner）。
                用普通 text input + inputmode=numeric，无任何附加控件。
              -->
              <span
                class="cc-knob"
                :class="{ 'is-readonly': readonly, 'is-editing': editingKnob === 'timeout' }"
                role="button"
                :tabindex="readonly ? -1 : 0"
                @click="startEditKnob('timeout')"
                @keydown.enter.prevent="startEditKnob('timeout')"
              >
                <template v-if="editingKnob === 'timeout'">
                  <input
                    ref="knobInputEl"
                    v-model="knobDraft"
                    class="cc-knob-input"
                    type="text"
                    inputmode="numeric"
                    :aria-label="t('bankOp.timeoutAria')"
                    @click.stop
                    @blur="commitKnob('timeout', 100, 30000)"
                    @keydown.enter.prevent.stop="commitKnob('timeout', 100, 30000)"
                    @keydown.esc.prevent.stop="cancelKnob"
                  >
                  <span class="cc-knob-unit">ms</span>
                </template>
                <template v-else>{{ t('bankOp.timeoutLabel') }} <b>{{ opForm.timeout_ms }}</b> ms</template>
              </span>
              <span
                v-if="opForm.op_type === 'db_query'"
                class="cc-knob"
                :class="{ 'is-readonly': readonly, 'is-editing': editingKnob === 'maxRows' }"
                role="button"
                :tabindex="readonly ? -1 : 0"
                @click="startEditKnob('maxRows')"
                @keydown.enter.prevent="startEditKnob('maxRows')"
              >
                <template v-if="editingKnob === 'maxRows'">
                  <input
                    ref="knobInputEl"
                    v-model="knobDraft"
                    class="cc-knob-input"
                    type="text"
                    inputmode="numeric"
                    :aria-label="t('bankOp.maxRowsAria')"
                    @click.stop
                    @blur="commitKnob('maxRows', 1, 1000)"
                    @keydown.enter.prevent.stop="commitKnob('maxRows', 1, 1000)"
                    @keydown.esc.prevent.stop="cancelKnob"
                  >
                </template>
                <template v-else>{{ t('bankOp.maxRowsLabel') }} <b>{{ opForm.max_rows }}</b></template>
              </span>
              <el-tag v-if="opForm.is_write" size="small" type="danger" effect="dark">{{ t('bankOp.writeTag') }}</el-tag>
            </template>
            <template #actions>
              <el-tooltip :content="t('common.action.format')" placement="top">
                <el-button size="small" link class="cc-btn" :loading="formatting === 'sql'" :disabled="readonly" @click="onFormat('sql')">
                  <el-icon><brush /></el-icon>
                </el-button>
              </el-tooltip>
              <el-tooltip :content="t('bankOp.copySql')" placement="top">
                <el-button size="small" link class="cc-btn" @click="onCopy(opForm.sql_text, 'SQL')">
                  <el-icon><document-copy /></el-icon>
                </el-button>
              </el-tooltip>
              <el-tooltip :content="t('common.action.expand')" placement="top">
                <el-button size="small" link class="cc-btn" :disabled="readonly" :aria-label="t('common.action.expand')" @click="expandField = 'sql'">
                  <el-icon><full-screen /></el-icon>
                </el-button>
              </el-tooltip>
              <span class="cc-sep" />
              <el-tooltip :content="runTip" placement="top">
                <!-- span 包一层：disabled 的按钮不派发 mouseenter，tooltip 会失灵 -->
                <span>
                  <!--
                    仅图标 + 中性色。文字「试运行」去掉后头部收紧，可发现性靠
                    tooltip（runTip）补。

                    颜色：**不用蓝色**。早先这里用 type="primary"（蓝底白字），
                    但深色卡（#1e1e1e）上那一块蓝格外跳；同时原先的备选
                    plain（浅蓝底 + 浅天蓝字）实测对比度只有 1.37:1，读不出来。

                    现在的做法：去掉 type，用 .cc-run 自己定一套中性配色 ——
                    浅边框 + 亮文字 + 极淡底，靠边框和亮度与旁边的 link 辅助
                    按钮区分（辅助按钮无边框、无底），保持「主操作」的层级感
                    又不引入色相。
                  -->
                  <el-button
                    size="small" class="cc-run"
                    :loading="runLoading" :disabled="readonly || runDisabled" @click="onRun"
                  >
                    <el-icon><video-play /></el-icon>
                  </el-button>
                </span>
              </el-tooltip>
              <!-- 「写入变量」（无接口上下文时渲染成「写入全局」）（2026-10-12）。
                   为什么单独一个按钮而不是让 ▶ 试运行顺手写：▶ 是草稿预览端点
                   （preview_operation，契约"不落库"），且它跑的是**表单里未保存的
                   SQL**；写入全局变量是项目级共享状态的改动，必须走已保存操作
                   （run_operation）并由用户明确点下。两个按钮服务两件事。

                   **位置承重**：必须放在这个 `#top` 工具栏里（db_query 的 SQL 卡），
                   不能放到下面 `label="请求"` 那个 el-form-item —— 后者是 http_request
                   专属区域（方法/URL），db_query 操作下整块不渲染。曾经放错过一次：
                   弹窗打开、变量表齐全，唯独这个按钮不存在，而静态说明里又有
                   "试运行"三个字，肉眼检查会误判成"有了"。

                   显示条件是 `opForm.id` 存在 —— 只有已保存的操作才有东西可写。
                   新建的操作先保存，按钮自然出现（不用"保存后不关弹窗"那套流程：
                   保存成功路径是直线且必然关弹窗，改它会牵连三处注释）。

                   图标 + 短文字（不学 ▶ 的纯图标）：这个按钮是本次改动的核心动作，
                   可发现性优先。⚠️ 2026-10-14 订正：tooltip 里**没有**"试运行并写入
                   全局变量"这个全称（`writeRunTip` 是两版说明文案，见下），
                   按钮文字是 `hasApiId ? '写入变量' : '写入全局'` ——
                   上面两处静态说明**必须用同一个名字**，否则用户会去找一个不存在的按钮。

                   2026-10-14 二期：标签与 tooltip 都是**两版**（有 apiId 时这个
                   按钮还会写当前接口的接口级变量，仍叫「写入全局」就是名不副实）。 -->

              <el-tooltip v-if="opForm.id" :content="writeRunTip" placement="top">
                <span>
                  <el-button
                    size="small" link class="cc-btn cc-run-write"
                    :loading="writeRunLoading" :disabled="readonly || runDisabled"
                    @click="onRunAndWrite"
                  >
                    <el-icon><upload /></el-icon>{{ hasApiId ? t('bankOp.writeBtnWithApi') : t('bankOp.writeBtnNoApi') }}
                  </el-button>
                </span>
              </el-tooltip>
              <el-tooltip :content="aiTip" placement="top">
                <span>
                  <el-button size="small" link class="cc-btn" :disabled="readonly || aiDisabled" @click="openAiSql">
                    <el-icon><promotion /></el-icon>AI
                  </el-button>
                </span>
              </el-tooltip>
            </template>
            <template #editor>
              <textarea
                v-model="opForm.sql_text" class="op-code-input" rows="6" spellcheck="false"
                :readonly="readonly"
                :placeholder="opForm.is_write
                  ? t('bankOp.sqlPlaceholderWrite')
                  : t('bankOp.sqlPlaceholderRead')"
              />
              <p v-if="formatErr?.field === 'sql'" class="cc-err">{{ formatErr.msg }}</p>
            </template>
            <template v-if="hasPreview" #preview>
              <p class="cc-preview-status">
                <el-tag v-if="runError" size="small" type="danger">{{ t('common.state.failed') }}</el-tag>
                <el-tag v-else size="small" type="success">{{ runView.status }}</el-tag>
                <span v-if="runElapsed" class="cc-dim">{{ runElapsed }} ms</span>
              </p>
              <el-alert v-if="runError" type="error" :closable="false" :title="runError" class="cc-err-alert" />
              <template v-else>
                <pickable-body-box
                  :text="runView.body" :format="runView.kind"
                  :truncated="runView.truncated"
                  :pickable="!readonly"
                  :target-kind="dragKind"
                  :target-path="dragPath"
                  :test-derived="testDerived"
                  max-height="320px"
                  :empty-text="t('bankOp.emptyResult')"
                  @pick="applyPick" @pick-range="applyPick"
                />
                <div v-if="captureEntries.length" class="cc-capture">
                  <span class="cc-dim">{{ t('bankOp.captureLabel') }}</span>
                  <el-tag v-for="c in captureEntries" :key="c.name" size="small" type="info">
                    {{ c.name }} = {{ c.value }}
                  </el-tag>
                </div>
                <!-- 第 53 轮：预算耗尽被短路的规则条数（否则与"真没捕获到"不可区分） -->
                <div v-if="runCaptureSkipped > 0" class="cc-capture">
                  <span class="cc-dim">{{ t('bankOp.captureSkipped', { n: runCaptureSkipped }) }}</span>
                </div>
              </template>
            </template>
          </code-template-card>
        </el-form-item>

        <el-form-item :label="t('bankOp.allowWrite')">
          <el-switch v-model="opForm.is_write" :disabled="readonly" />
          <span class="db-hint">{{ t('bankOp.allowWriteHint') }}</span>
        </el-form-item>
      </template>

      <template v-else>
        <!-- 一个深色框装下整个请求：方法 + URL + 试运行在第一行，页签条第二行，
             编辑器与实时预览在下。与 Postman 的 URL 行 + 页签区同一形态 ——
             拆成「白底上的方法行 / 白底上的 URL 行 / 一张深色卡」三块时，看起来是
             三个各管一段的物体；合成一块之后「这个请求长什么样」一眼看完。

             原来是三张各自带卡壳的卡（URL/Headers/Body），三个问题：
             ① 不是每个请求都有 Body（GET/DELETE 常见），三张卡却永远全占一屏；
             ② 实时预览挂在 Body 卡上，切去改 Headers 就看不见刚跑出来的结果；
             ③ ✎/⧉/⛶ 三个动作在三张卡上各出现一遍。

             ▶ 试运行与 ✦AI 放第一行（URL 右侧）而不是某个页签里：试运行与当前在
             哪个页签无关，任何页签下都得能点；塞进页签就会只对那一个可见。
             label 用「请求」而不是「URL」：这一行里现在有方法、URL、试运行三样，
             必填标记盖的是整行（真正必填的只有 URL，方法有默认值）。 -->
        <el-form-item :label="t('bankOp.requestLabel')" required>
          <code-template-card
            class="op-code-card"
            :preview-collapsed="previewCollapsed"
            @toggle-preview="togglePreviewCollapsed"
          >
            <template #top>
              <div class="op-req-row">
                <!-- 原生 select 而不是 el-select：EP 那套 wrapper 的底色/描边走自己的
                     变量与规则，在深色卡上要一路覆盖，而覆盖一旦不生效就是一块白。
                     原生控件 + 自己的类，样式 100% 可控。 -->
                <select
                  v-model="opForm.http_method" class="op-native-sel op-method"
                  :disabled="readonly" :aria-label="t('bankOp.methodAria')"
                >
                  <option v-for="m in ['GET', 'POST', 'PUT', 'PATCH', 'DELETE']" :key="m" :value="m">{{ m }}</option>
                </select>
                <div class="op-url-field">
                  <input
                    v-model="opForm.http_url" class="op-native-input op-url-input" type="text"
                    placeholder="https://example.com/api/xxx" :disabled="readonly" spellcheck="false"
                    :aria-label="t('bankOp.urlAria')"
                  />
                  <span class="op-url-acts">
                    <el-tooltip :content="t('bankOp.copyUrl')" placement="top">
                      <el-button size="small" link class="cc-btn" @click="onCopy(opForm.http_url || '', 'URL')">
                        <el-icon><document-copy /></el-icon>
                      </el-button>
                    </el-tooltip>
                    <el-tooltip :content="t('common.action.expand')" placement="top">
                      <el-button size="small" link class="cc-btn" :disabled="readonly" :aria-label="t('common.action.expand')" @click="expandField = 'url'">
                        <el-icon><full-screen /></el-icon>
                      </el-button>
                    </el-tooltip>
                  </span>
                </div>
                <el-tooltip :content="runTip" placement="top">
                  <span>
                    <el-button
                      size="small" type="primary" class="op-run"
                      :loading="runLoading" :disabled="readonly || runDisabled" @click="onRun"
                    >
                      <el-icon><video-play /></el-icon>{{ t('bankOp.run') }}
                    </el-button>
                  </span>
                </el-tooltip>
              </div>
            </template>

            <template #format>
              <!-- 手写页签条而不用 el-tabs：EP 的 nav 结构（自带 nav-wrap、下边框、
                   pane 包装）与「页签必须落在卡片自己的分隔线上、卡壳/actions/预览
                   都由 CodeTemplateCard 提供」不匹配，:deep() 改造成本高于页签条本身。
                   ARIA 按变量表同一套工艺补（roving tabindex + 方向键）。 -->
              <div class="op-tabs" role="tablist" :aria-label="t('bankOp.tabsAria')">
                <button
                  v-for="tab in httpTabs" :key="tab.key" type="button" class="op-tab"
                  :class="{ 'is-on': activeTab === tab.key }" role="tab"
                  :id="`op-tab-${tab.key}`" :aria-controls="`op-pane-${tab.key}`"
                  :aria-selected="activeTab === tab.key ? 'true' : 'false'"
                  :tabindex="activeTab === tab.key ? 0 : -1"
                  @click="activeTab = tab.key" @keydown="onTabKeydown($event, tab.key)"
                >
                  {{ tab.label }}
                  <!-- 徽标 = 「会发出去多少条」。0 与 null（解析不出/没有条目）
                       都不显示，不显示一个错的数。 -->
                  <span v-if="tab.count" class="op-tab-n">{{ tab.count }}</span>
                  <span v-if="tab.key === 'body' && bodyHasBody" class="op-tab-dot" :aria-label="t('bankOp.bodySetAria')" />
                </button>
              </div>
            </template>

            <template #actions>
              <el-tooltip :content="fmtTip" placement="top">
                <span>
                  <el-button
                    size="small" link class="cc-btn" :loading="formatting === fmtField"
                    :disabled="readonly || !canFormat" @click="onFormat(fmtField)"
                  >
                    <el-icon><brush /></el-icon>
                  </el-button>
                </span>
              </el-tooltip>
              <el-tooltip :content="t('bankOp.copyTabTip')" placement="top">
                <span>
                  <el-button size="small" link class="cc-btn" :disabled="readonly || !canCopyTab" @click="onCopyTab()">
                    <el-icon><document-copy /></el-icon>
                  </el-button>
                </span>
              </el-tooltip>
              <el-tooltip :content="t('common.action.expand')" placement="top">
                <span>
                  <el-button size="small" link class="cc-btn" :disabled="readonly || !canExpandTab" @click="onExpandTab()">
                    <el-icon><full-screen /></el-icon>
                  </el-button>
                </span>
              </el-tooltip>
            </template>

            <template #editor>
              <!-- v-show 而不是 hidden 属性：.pane 的 display:flex 会赢过 hidden
                   （原型里实测踩过——三个面板同时显示）。v-show 还顺带保住每个
                   文本框的光标/滚动/撤销栈。 -->
              <div v-show="activeTab === 'params'" id="op-pane-params" role="tabpanel" aria-labelledby="op-tab-params">
                <body-kv-rows
                  v-model="paramRows" mode="params" :project-id="projectId" :readonly="readonly"
                />
                <p class="op-pane-note">
                  {{ t('bankOp.paramsHint') }}
                </p>
              </div>

              <div v-show="activeTab === 'headers'" id="op-pane-headers" role="tabpanel" aria-labelledby="op-tab-headers">
                <textarea
                  v-model="opForm.httpHeadersText" class="op-code-input" rows="4" spellcheck="false"
                  :readonly="readonly" placeholder='{"Authorization": "Bearer xxx"}'
                />
                <p v-if="formatErr?.field === 'headers'" class="cc-err">{{ formatErr.msg }}</p>
              </div>

              <div v-show="activeTab === 'body'" id="op-pane-body" role="tabpanel" aria-labelledby="op-tab-body">
                <div class="op-fmt-row">
                  <!-- 不用 el-radio-button：EP 那套的底色/描边走自己的变量与规则，
                       在深色卡上要靠一路覆盖才能变深，而覆盖一旦不生效就是一块白
                       （用户连着五轮反馈的就是它）。改成普通 button + 自己的类，
                       样式 100% 可控。ARIA 按 radio 组补：roving tabindex + 方向键。 -->
                  <div class="op-fmt-group" role="radiogroup" :aria-label="t('bankOp.bodyFormatAria')" @keydown="onFmtKeydown">
                    <button
                      v-for="f in BODY_FORMATS" :key="f.value" type="button" class="op-fmt-btn"
                      :class="{ 'is-on': bodyFormat === f.value }"
                      role="radio" :aria-checked="bodyFormat === f.value ? 'true' : 'false'"
                      :tabindex="bodyFormat === f.value ? 0 : -1"
                      :disabled="readonly" @click="bodyFormat = f.value"
                    >
                      {{ f.label }}
                    </button>
                  </div>
                  <select
                    v-if="bodyFormat === 'raw'" v-model="bodyRawType"
                    class="op-native-sel op-fmt-raw" :disabled="readonly" :aria-label="t('bankOp.rawTypeAria')"
                  >
                    <option v-for="r in RAW_TYPES" :key="r.value" :value="r.value">{{ r.label }}</option>
                  </select>
                </div>

                <p v-if="bodyFormat === 'none'" class="op-pane-note">
                  {{ t('bankOp.bodyNoneHint') }}
                </p>
                <template v-else-if="bodyFormat === 'raw'">
                  <textarea
                    v-model="opForm.http_body" class="op-code-input" rows="6" spellcheck="false"
                    :readonly="readonly" :placeholder="rawPlaceholder"
                  />
                  <p v-if="formatErr?.field === 'body'" class="cc-err">{{ formatErr.msg }}</p>
                </template>
                <template v-else-if="bodyFormat === 'urlencoded'">
                  <body-kv-rows
                    v-model="urlencRows" mode="urlencoded" :project-id="projectId" :readonly="readonly"
                  />
                </template>
                <template v-else-if="bodyFormat === 'form_data'">
                  <body-kv-rows
                    v-model="formDataRows" mode="form_data" :project-id="projectId" :readonly="readonly"
                  />
                  <p class="op-pane-note">
                    <i18n-t keypath="bankOp.formDataHint" tag="span">
                      <template #files><code>files=</code></template>
                      <template #data><code>data=</code></template>
                      <template #upload><b>{{ t('bankOp.uploadAsset') }}</b></template>
                    </i18n-t>
                  </p>
                </template>
              </div>
            </template>

            <!-- 实时预览：从 Body 卡上摘下来常驻，切到任何页签都看得见。
                 响应正文就是 body（§4.7 裁决 A 案），点值回填的路径也是相对 body 的
                 （见文件头承重前提 3） -->
            <template v-if="hasPreview" #preview>
              <p class="cc-preview-status">
                <el-tag v-if="runError" size="small" type="danger">{{ t('common.state.failed') }}</el-tag>
                <el-tag v-else size="small" type="success">{{ runView.status }}</el-tag>
                <span v-if="runElapsed" class="cc-dim">{{ runElapsed }} ms</span>
              </p>
              <el-alert v-if="runError" type="error" :closable="false" :title="runError" class="cc-err-alert" />
              <template v-else>
                <pickable-body-box
                  :text="runView.body" :format="runView.kind"
                  :truncated="runView.truncated"
                  :pickable="!readonly"
                  :target-kind="dragKind"
                  :target-path="dragPath"
                  :test-derived="testDerived"
                  max-height="320px"
                  :empty-text="t('bankOp.emptyResp')"
                  @pick="applyPick" @pick-range="applyPick"
                />
                <div v-if="captureEntries.length" class="cc-capture">
                  <span class="cc-dim">{{ t('bankOp.captureLabel') }}</span>
                  <el-tag v-for="c in captureEntries" :key="c.name" size="small" type="info">
                    {{ c.name }} = {{ c.value }}
                  </el-tag>
                </div>
                <!-- 第 53 轮：预算耗尽被短路的规则条数（否则与"真没捕获到"不可区分） -->
                <div v-if="runCaptureSkipped > 0" class="cc-capture">
                  <span class="cc-dim">{{ t('bankOp.captureSkipped', { n: runCaptureSkipped }) }}</span>
                </div>
              </template>
            </template>
          </code-template-card>
        </el-form-item>
      </template>

      <!-- 变量表：点值回填的落点。活动行是承重概念，必须有键盘路径（上下方向键）。

           包在 el-form-item 里（label 留空）而不是裸 div：裸 div 会被 el-form 当成
           无标签槽的子元素，整块从 x=form 左边界起排，比上面所有表单项的内容列
           整整左探一个 label-width，看上去就是「歪的」。Element Plus 对
           「无 label 无 label slot」的 form-item 会把表单的 label-width 写进
           .el-form-item__content 的 margin-left（form-item 源码里那一行
           `if (!props.label && !slots.label) return { marginLeft: labelWidth }`），
           所以它跟着 :59 的 label-width 走，不是写死的数字；顺带白拿
           .el-form-item 的 margin-bottom:18px，表格底边不再贴着「超时(ms)」。 -->
      <el-form-item>
        <div class="op-vars">
          <div class="db-section-title">
            {{ t('bankOp.varsTitle') }}
            <span class="db-hint">{{ t('bankOp.varsHint') }}</span>
            <el-button v-if="!readonly" size="small" class="op-add-var" @click="addRule()">
              <el-icon><plus /></el-icon>{{ t('bankOp.addVar') }}
            </el-button>
          </div>
          <!-- 「全局」列的静态说明（2026-10-12）。为什么必须写出来：全局变量的写入
               条件是「本操作被挂到接口的前置/后置步骤 + 该接口被真实调用」，而这套
               机制在改造前**界面上一处都没有**。用户配好 global.bcd、点了试运行、
               全局变量页却没有，只会以为自己规则写错了。
               这里是静态文案、不查当前挂载状态：要知道"有没有接口挂我"得再加一个
               后端接口，为一行说明付这个代价不成比例。 -->
          <p class="op-var-global-hint">
            <!-- 两版文案（2026-10-14 二期，spec §5.2）：有没有 api 上下文决定
                 「不勾」是什么语义 —— 有接口上下文时不勾 = 写**当前接口**的接口级
                 变量（立即落库）；没有时「不勾」= 不落库（降级预览）。
                 无 apiId 时**只渲染 global 半句**，绝不渲染一个空的 interface
                 区块 —— 渲染了用户会以为接口变量也写进去了。
                 措辞里不出现"不落库"以外的第三种说法：旧模型「不勾 = 请求期不落库」
                 在新模型已不成立（fallback 只进内存是唯一例外）。 -->
            <template v-if="hasApiId">
              <span class="hint-lead">{{ t('bankOp.globalLeadWithApi') }}</span>
              <i18n-t keypath="bankOp.globalBodyWithApi" tag="span">
                <template #iface><code>{{ t('bankOp.refInterface') }}</code></template>
                <template #glob><code>{{ t('bankOp.refGlobal') }}</code></template>
                <template #strong><b>{{ t('bankOp.apiCalledWhen') }}</b></template>
              </i18n-t>
            </template>
            <template v-else>
              <span class="hint-lead">{{ t('bankOp.globalLeadNoApi') }}</span>
              <i18n-t keypath="bankOp.globalBodyNoApi" tag="span">
                <template #glob><code>{{ t('bankOp.refGlobal') }}</code></template>
                <template #strong><b>{{ t('bankOp.apiCalledWhen') }}</b></template>
              </i18n-t>
            </template>
          </p>
          <div class="op-var-table" role="grid" :aria-label="t('bankOp.varsGridAria')">
            <div class="op-var-head" role="row">
              <span role="columnheader">{{ t('bankOp.colVar') }}</span>
              <span role="columnheader" class="op-var-global" :title="t('bankOp.globalColTitle')">{{ t('bankOp.colGlobal') }}</span>
              <span role="columnheader">{{ t('bankOp.colPath') }}</span>
              <span role="columnheader">{{ t('bankOp.colRegex') }}</span>
              <span role="columnheader">{{ t('common.actions') }}</span>
            </div>
            <!-- aria-label 是**行**的：role 族（grid/row/cell）只给读屏结构，不给名字，
                 不写的话焦点落在行上只会念「row」—— 与它承载的信息（这是第几行变量）
                 完全无关。行的可及名是「第 N 行变量」，不塞变量名：名字是行内输入框的
                 内容，会逐字变，让容器名跟着变只会多念一次还没输完的东西。 -->
            <div
              v-for="(r, i) in opForm.captureRules" :key="r.uid"
              class="op-var-row" role="row"
              :class="{ 'is-active': i === activeRule }"
              :aria-label="t('bankOp.rowAria', { n: i + 1 })"
              :aria-selected="i === activeRule" tabindex="0"
              :ref="(el) => setRowEl(i, el as HTMLElement | null)"
              @click="activeRule = i"
              @keydown="onRowKeydown($event, i)"
            >
              <span class="op-var-cell op-var-name" role="cell">
                <span v-if="i === activeRule" class="op-var-caret" aria-hidden="true">▶</span>
                <el-input
                  v-model="r.var" size="small" :readonly="readonly"
                  :placeholder="t('bankOp.varNamePlaceholder')"
                />
              </span>
              <!-- 「全局」复选框（2026-10-12），取代手输 `global.` 前缀。前缀那套
                   读不出来：用户从模板 ${vars.global.x} 顺手下抄成
                   vars.global.latest_user_id，被 VAR_NAME_RE 打回，而报错只说
                   "字母开头，仅字母数字下划线"——既不指路也不说明那串是引用形态。
                   复选框把"设为全局变量"变成一步可见的动作。
                   @click.stop：勾选不该冒泡到行的 @click 去改 activeRule ——
                   点一行末尾的复选框就顺带把"活动行"挪走的话，上面的结果预览
                   回填会跟着换目标行，用户毫无预告地填错地方。 -->
              <span class="op-var-cell op-var-global" role="cell">
                <el-checkbox
                  v-model="r.global" size="small" :disabled="readonly"
                  :aria-label="t('bankOp.rowGlobalAria', { n: i + 1 })"
                  @click.stop
                />
              </span>
              <span class="op-var-cell op-var-path" role="cell">
                <el-input
                  v-model="r.path" size="small" :readonly="readonly"
                  :placeholder="t('bankOp.pathPlaceholder')"
                />
              </span>
              <span v-if="showRegex(i)" class="op-var-cell op-var-regex" role="cell">
                <el-input
                  v-model="r.regex" size="small" :readonly="readonly"
                  :placeholder="t('bankOp.regexPlaceholder')"
                />
              </span>
              <span v-else class="op-var-cell op-var-regex is-empty" role="cell">
                <button
                  v-if="!readonly" type="button" class="cc-link" @click.stop="revealRegex(r.uid)"
                  :title="t('bankOp.revealRegexTitle')"
                >{{ t('bankOp.revealRegex') }}</button>
              </span>
              <!-- 原来这里有一列「填到…」下拉（每行一个 el-select），2026-09-30 用户要求删掉。
                   删的理由是它把**全局** activeRule 显示成**每行一格**：界面上看着像
                   「这一行的落点是…」，实际是弹窗级状态，是最坏的组合。它当初留下的
                   理由是「键盘用户唯一的显式入口」——那条理由现在不成立了：上下键切
                   活动行的路径（onRowKeydown → setActiveRule）是后来加的。 -->
              <span class="op-var-cell op-var-ops" role="cell">
                <!-- 图标按钮（2026-10-10 用户要求「按钮改成图标样式」）：这一列只有两个
                     都是纯动作，一个「测试」文字按钮把图标按钮撑得不成比例。名称只留在
                     aria-label 与 tooltip 里，视觉上不再占位。
                     图标用 Aim（靶心）而不是放大镜：这一列的语义是「拿当前 SQL
                     跑一遍看这条变量命中几个」，是**打靶**；放大镜在项目里已经
                     一律是「查列表」（见 ProjectListView/LogListView），同形不同义。 -->
                <el-tooltip :content="testTip" placement="top">
                  <span>
                    <el-button
                      size="small" text :icon="Aim"
                      :loading="testState[r.uid]?.loading || autoRunUid === r.uid"
                      :disabled="!canTest" :aria-label="t('bankOp.rowTestAria', { n: i + 1 })"
                      @click.stop="onTestRule(i)"
                    />
                  </span>
                </el-tooltip>
                <el-button v-if="!readonly" size="small" text type="danger" @click.stop="removeRule(i)">
                  <el-icon><delete /></el-icon>
                </el-button>
              </span>
              <div v-if="testState[r.uid]?.shown" class="op-var-test">
                <!-- 过期（D4）：note 条下方那条绿标是**上次测试时**的正则的结论。
                     改了路径或正则就转黄，不让旧结论替当前这条背书。
                     判定在 `isStaleTest`（判据只有 captureTargets.testNoteStale 一处），
                     「收起」按钮仍在，用户看得到「上次测出 1 个」这个事实。 -->
                <el-alert
                  v-if="isStaleTest(r.uid)" type="warning" :closable="false"
                  :title="t('bankOp.staleTest')" class="cc-err-alert"
                />
                <p v-else class="op-var-test-head">
                  <el-tag
                    v-if="testState[r.uid]!.error" size="small" type="danger"
                  >{{ t('bankOp.evalFailed') }}</el-tag>
                  <el-tag
                    v-else-if="!testState[r.uid]!.values.length" size="small" type="info"
                  >{{ t('bankOp.noHit') }}</el-tag>
                  <el-tag
                    v-else-if="testState[r.uid]!.values.length === 1" size="small" type="success"
                  >{{ t('bankOp.hitOne') }}</el-tag>
                  <el-tag v-else size="small" type="warning">{{ t('bankOp.hitN', { n: testState[r.uid]!.values.length }) }}</el-tag>
                  <!-- 2026-10-10 删掉这里的「整段正文 + path + regex」回显：
                       它逐字重复**上一行**输入框里的内容，而这行结论只可能在
                       path/regex 没被改过的时候显示（改过走 isStaleTest 那条
                       黄条），所以两者永远一致 —— 是纯冗余，还把「收起」挤远。
                       快照本身没丢：isStaleTest 判过期、note 条靠它对比。 -->
                  <button type="button" class="cc-link" @click.stop="hideTest(r.uid)">{{ t('bankOp.hideTest') }}</button>
                </p>
                <el-alert
                  v-if="testState[r.uid]!.error" type="error" :closable="false"
                  :title="testState[r.uid]!.error" class="cc-err-alert"
                />
                <!-- 0 命中的出路说明：灰色，不是红框（2026-09-30 修缺陷 2 的两处模式同色）。
                     用 `cc-dim` 而不是 `el-alert`：alert 只有 info/warning/success/error
                     四档，没有一档是「这件事没发生，但你可以改改再试」的灰。 -->
                <p v-else-if="testState[r.uid]!.hint" class="cc-dim op-var-test-hint">
                  {{ testState[r.uid]!.hint }}
                </p>
                <body-preview-box
                  v-else-if="testState[r.uid]!.values.length"
                  :text="testText(testState[r.uid]!.values)" format="auto" max-height="180px"
                />
              </div>
            </div>
          </div>
          <p v-if="!opForm.captureRules.length" class="db-hint op-var-empty">
            {{ t('bankOp.varsEmpty') }}
          </p>
        </div>
      </el-form-item>

      <!-- 超时 / 行数上限已移进 SQL 卡片头部（替代「N 行」），此处不再重复，
           避免同一个值两处可编辑导致口径打架。 -->
      <el-form-item :label="t('common.field.notes')">
        <el-input v-model="opForm.description" type="textarea" :rows="2" maxlength="500" :disabled="readonly" />
      </el-form-item>
    </el-form>
    <template #footer>
      <div class="op-foot">
        <!-- 语义分开（规格 §4.6）：这里是「重置表单」，「清空对话」在 AI 面板。
             放页脚而不是 AI 面板里：它清的是**表单**，面板关闭时也得能用。
             试运行结果没有独立的手动清除入口：重置表单会带上预览区，再点一次 ▶ 也能刷新。 -->
        <el-button v-if="!readonly" size="small" text @click="onResetForm">{{ t('bankOp.resetTitle') }}</el-button>
        <span class="op-foot-right">
          <el-button size="small" @click="dialogVisible = false">{{ t('common.action.cancel') }}</el-button>
          <el-button size="small" type="primary" :loading="saving" :disabled="readonly || detailLoadFailed || detailLoading" @click="onSaveOp">{{ t('common.action.save') }}</el-button>
        </span>
      </div>
    </template>
  </el-dialog>

  <!-- 放大编辑：三个多行编辑器共用一个弹窗（字段少，写三份弹窗不值）。
       v-model 走 expandModel 的 getter/setter，编辑内容与卡内实时同步。
       ⚠️ 原先这里挂过一个 `class="op-expand-dark"` —— 全仓零条 CSS 定义它，
       是纯死类（2026-10-10 清理）。弹窗的暗色来自内部 textarea 的 .op-code-input，
       壳本身仍是 EP 默认浅色弹窗，别再以为外面那层壳有暗色样式。 -->
  <!-- 放大编辑：2026-10-12 换成共享的 CodeExpandDialog（与 ProjectVarsView /
       DataBankDrawer 同一份实现），于是这里也一并有了格式化/自动换行
       （复制/全选两个按钮 2026-10-12 二轮已按用户要求删掉，别照早期注释加回来）。
       v-model:text 走 expandModel 的 getter/setter，编辑内容与卡内 textarea 实时同步；
       readonly 时 setter 自己会挡（见 expandModel 定义处的兜底闸）。
       format 按字段给：sql 走 SQL 那套（utils/sqlFormat），headers/body 是 JSON，
       url 是纯文本（格式化按钮不渲染）。 -->
  <code-expand-dialog
    v-model="expandVisible"
    v-model:text="expandModel"
    :title="expandTitle"
    :format="expandFormat"
    :readonly="readonly"
    storage-key="simmock:bank-op-expand-wrap"
  />

  <!-- ==================== AI 生成 SQL：四态面板（规格 §4.6） ====================
       壳（AiPanelShell）只管「长什么样」：dialog 容器、左历史列、消息流骨架、页脚位。
       这一侧只管「是什么」：四态判定、会话加载、消息解析、回填与试运行联动 ——
       编排函数一行没少（loadAiConvs / openAiConv / enterAiPanel / onGenerateSql /
       onBackfillAiSql / lateBindAiConv …），规格 §3.3。

       左列 = **当前操作**的会话历史（按 op_id 过滤；新建操作没有 op_id → 空列）；
       右列 = 会话区，随四态变化：
         关闭   → 不渲染
         新会话 → 空白输入框（该 op 无历史 / 点了「新开窗口」）
         上次记录 → 该 op 最近一次会话的完整消息流（可接着追问）
         历史浏览 → 只读，点「继续编辑」才接上
       判定与解析都走 utils/aiSqlPanel 的纯函数（有断言），这里只做编排。

       ⚠️ scoped 的分界线（规格 §5.1，本次改造最容易**静默**炸掉的地方）：
       插槽内容在**本组件的模板里**编译、带本组件的 scope id，所以 #assistant /
       #composer / #footer 里的 `.db-*` / `.cc-*` / `.db-ai-*` 规则原样继续生效。
       反过来，壳自己模板里的元素带壳的 data-v，本组件的 scoped 规则**碰不到**它们 ——
       所以壳用到的两个外部类名（`db-hint` → `aip-hint`、`cc-err-alert` → `aip-err`）
       已在壳里改名并自带规则，**别把它们写回壳的标记上**（那样只是掉样式，不报错）。 -->
  <ai-panel-shell
    ref="aiShellRef"
    v-model="aiSqlVisible"
    :title="t('bankOp.aiTitle')"
    :mode="aiMode"
    :head-title="aiHeadTitle"
    :empty-hint="aiEmptyHint"
    :history-hint="aiHistoryHint"
    :loading-hint="t('bankOp.aiLoadingHint')"
    :stream-error="aiMsgsError"
    :loading="aiSqlLoading"
    :convs="aiConvs"
    :convs-loading="aiConvsLoading"
    :active-conv-id="aiSqlConvId"
    :active-turn-count="aiTurnCount"
    :messages="aiShellMessages"
    @new-conv="onNewAiWindow"
    @select-conv="openAiConv"
    @resume-conv="onResumeAiConv"
  >
    <!-- 横跨两栏的全宽内容，位置与改造前**逐字一致**（它原本挂在 el-dialog body
         顶部）。壳的 #top 就在 .aip-body 之上，宽度语义完全相同。
         仍可达：openAiSql 只挡 readonly / 非 db_query / 没选数据源，**不看 AI 是否启用**。 -->
    <template #top>
      <el-alert v-if="aiStatusInfo && !aiStatusInfo.enabled" type="info" :closable="false" show-icon
        :title="t('bankOp.aiNotEnabled')"
        :description="t('bankOp.aiNotEnabledDesc')" class="db-hint-alert" />
    </template>

    <!-- 每条 AI 消息的内部内容。壳给的 `msg` 只有 `{key, role}`（它不认识
         SqlTurnView，规格 §3.3），所以用单元素数组 v-for 把 `aiTurns` 里那一条
         取回来起个 `m` —— 目的只有一个：让下面这十几行与改造前**逐字一致**，
         便于逐行 diff 复核。序号即下标（`aiShellMessages` 是 `aiTurns` 的一一映射，
         同序同长，壳是 `v-for` 同一份数组渲染出来的）。 -->
    <template #assistant="{ index }">
      <template v-for="m in [aiTurnAt(index)]" :key="m.key">
        <div class="db-ai-msg-status">
          <el-tag v-if="m.turn.runOk" size="small" type="success">{{ t('bankOp.aiRunOk') }}</el-tag>
          <el-tag v-else size="small" type="danger">{{ t('bankOp.aiRunFail') }}<template v-if="m.turn.attempts">{{ t('bankOp.aiAttempt', { n: m.turn.attempts }) }}</template></el-tag>
        </div>
        <el-alert v-if="m.turn.error" type="error" :closable="false" :title="m.turn.error" class="cc-err-alert" />
        <div v-if="m.turn.sql" class="db-section-title">{{ t('bankOp.aiGeneratedSql') }}</div>
        <body-preview-box v-if="m.turn.sql" :text="m.turn.sql" format="text" max-height="180px" />
        <div v-if="m.sampleRows.length" class="db-section-title">{{ t('bankOp.aiSampleRows', { n: m.sampleRows.length }) }}</div>
        <body-preview-box v-if="m.sampleRows.length" :text="formatJson(m.sampleRows)" format="json" max-height="220px" />
        <div v-if="m.turn.explain" class="db-section-title">{{ t('bankOp.aiExplain') }}</div>
        <p v-if="m.turn.explain" class="db-ai-explain">{{ m.turn.explain }}</p>
        <template v-if="m.turn.suggestions.length">
          <div class="db-section-title">{{ t('bankOp.aiSuggestions') }}</div>
          <div class="db-var-list">
            <div v-for="(s, si) in m.turn.suggestions" :key="si" class="db-var-row">
              <el-tag size="small">{{ s.var }}</el-tag>
              <span class="db-hint">{{ s.path }}</span>
              <el-button size="small" text type="primary" @click="applyCaptureSuggestion(s)">{{ t('bankOp.aiApply') }}</el-button>
            </div>
          </div>
        </template>
      </template>
    </template>

    <template #composer>
      <!-- 输入区：历史浏览态是只读的（要接上先点「继续编辑」） -->
      <div v-if="aiMode === 'browse'" class="db-ai-browse-tip">
        <span class="db-hint">{{ t('bankOp.aiBrowseTip') }}</span>
      </div>
      <template v-else>
        <el-form label-position="top" size="small" @submit.prevent>
          <el-form-item
            :label="aiSqlConvId ? t('bankOp.aiContinueLabel') : t('bankOp.aiIntentLabel')"
            required
          >
            <el-input
              ref="aiInputRef" v-model="aiSqlIntent" type="textarea" :rows="3" class="db-ai-input"
              :placeholder="t('bankOp.aiIntentPlaceholder')"
              @keydown="onAiIntentKeydown"
            />
          </el-form-item>
          <el-form-item :label="t('bankOp.aiSourceLabel')">
            <ai-source-select v-model="aiSqlSource" :sources="aiSqlSources" :loading="aiSqlSourcesLoading" />
          </el-form-item>
        </el-form>
        <div class="db-sql-actions">
          <el-button
            type="primary" size="small" :loading="aiSqlLoading"
            :disabled="!canSendAi || aiSqlLoading" @click="onGenerateSql"
          >
            <el-icon><promotion /></el-icon>{{ aiSqlConvId ? t('bankOp.aiSendContinue') : t('bankOp.aiSendNew') }}
          </el-button>
          <span class="db-hint">{{ t('bankOp.aiShortcut') }}</span>
          <span class="cc-sep" />
          <!-- 两个「清空」语义分开（规格 §4.6）：这里是「清空对话」，
               「重置表单」在表单页脚。 -->
          <button
            type="button" class="cc-link" :disabled="!aiSqlConvId || aiClearingConv || aiSqlLoading"
            @click="onClearAiConversation"
          >{{ aiClearingConv ? t('bankOp.aiClearing') : t('bankOp.aiClear') }}</button>
        </div>
      </template>
    </template>

    <template #footer>
      <span class="db-ai-foot-hint">{{ aiBackfillTip }}</span>
      <el-button size="small" @click="aiSqlVisible = false">{{ t('common.action.close') }}</el-button>
      <el-button size="small" :disabled="!aiFillable" @click="onBackfillAiSql(false)">{{ t('bankOp.backfill') }}</el-button>
      <el-button size="small" type="primary" :disabled="!aiFillable" @click="onBackfillAiSql(true)">
        {{ t('bankOp.backfillRun') }}
      </el-button>
    </template>
  </ai-panel-shell>
</template>

<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  Brush, Delete, DocumentCopy, FullScreen, Promotion, Aim, VideoPlay, Upload, Plus,
} from '@element-plus/icons-vue'
import {
  aiSources,
  aiSqlAssist,
  bindConversationOp,
  createOperation,
  currentAIConfig,
  deleteAIConversation,
  getAIConversationMessages,
  getOperation,
  listAIConversations,
  listDataSources,
  previewOperation,
  runOperation,
  testJsonPath,
  updateOperation,
  type AIConversationBrief,
  type AISourceItem,
  type BankOperation,
  type CurrentAIConfig,
  type DataSource,
  type OperationPreviewPayload,
  type OperationPreviewResult,
} from '@/api/bank'
import AiSourceSelect, { type SourceValue } from './AiSourceSelect.vue'
import BodyPreviewBox from '@/components/common/BodyPreviewBox.vue'
import CodeExpandDialog from '@/components/common/CodeExpandDialog.vue'
import AiPanelShell, { type ShellMessage } from '@/components/common/AiPanelShell.vue'
import PickableBodyBox from '@/components/common/PickableBodyBox.vue'
import BodyKvRows from './BodyKvRows.vue'
import CodeTemplateCard from './CodeTemplateCard.vue'
import { intentHint, meaninglessIntent } from '@/utils/intentGuard'
// 裸数字判定：与放大窗（CodeExpandDialog）、响应模板编辑器共用一份 ——
// 三处的 parse→stringify 都曾被 20 位以上整数换成科学计数法（2026-10-12 实测）。
import { isBareNumber } from '@/utils/codeFormat'
// 保精度的 JSON 美化（纯文本扫描，数字字面量原样复制）
import { prettyJsonLossless } from '@/utils/jsonPretty'
import {
  applyQueryRows, contentTypeOfFormat, countHeaderKeys, deriveBodyFormat, formatHasBody,
  mergeQueryRows,
  queryPairsFromUrl, rowToWire, serializeUrlencoded, setContentTypeHeader, splitUrl,
  wireToRow, BODY_FORMATS, RAW_TYPES,
  type BodyFormat, type BodyFormRow, type RawType,
} from '@/utils/httpBodyFormat'
import { copyToClipboard } from '@/utils/clipboard'
import { userFacingErrorText } from '@/utils/errorText.ts'
import { formatSql } from '@/utils/sqlFormat'
import { loadSqlKeywordSource } from '@/utils/sqlTokens'

import { buildStepTestResult, type StepTestResult } from '@/utils/stepTestFormat'
import type { PickDetail, PickRangeDetail } from '@/utils/pickRule'
import {
  GLOBAL_PREFIX,
  buildCaptureRules, capturePathForPick, pickTargetRow, suggestVarName, toFormCaptureRules,
  type FormCaptureRule,
} from '@/utils/opCaptureRules'
import {
  applyGateOpen, canonicalTextFromSource, dragTarget, matchDocument, ruleTestNote,
  testNoteStale, literalInPattern,
  type DerivedTestRequest, type DerivedTestResult, type DragTargetKind,
} from '@/utils/captureTargets'
import {
  countUnavailableText, draftWriteConfirmText, promptRequestContext,
} from '@/utils/bankWriteGuard'
import {
  captureMergeNote, convTitle, discardTurnHint, lateBindOpId,
  latestFillableTurn, needsOverwriteConfirm, panelMode, parseSqlTurn, planCaptureMerge,
  sortConvsByRecency, turnCount, type AiPanelMode, type SqlTurnView,
} from '@/utils/aiSqlPanel'

const { t } = useI18n()

const props = defineProps<{
  /** 弹窗开关（v-model） */
  modelValue: boolean
  projectId: number
  /** 要编辑的操作行；空 = 新建 */
  op?: BankOperation | null
  /**
   * 只读（公开项目访客）。
   *
   * 关掉的是**所有能改到 opForm 的入口**，缺一不可：▶ 试运行（后端 preview 端点是
   * require_member_strict，访客打过去必然 403；前端也绝不能让它看起来"能点"）、
   * ✦ AI（会产生会话记录）、变量行（点值回填是**写**表单的动作，访客改了也保存不了）、
   * **放大编辑**（⛶ 与它那个 textarea —— 走 expandModel 的 setter，与卡内
   * textarea 是**同一份** opForm，漏了它就等于给访客开了一条绕过所有 `:readonly`
   * 的写入通道；保存虽也守着，但前提是「界面上不可写的就真不可写」）。
   * 每加一个能改 opForm 的控件，都要在这里和组件内 `:disabled="readonly"` /
   * `:readonly="readonly"` 的清单里各落一次。
   */
  readonly?: boolean
  /**
   * 当前接口 id（2026-10-14 二期，可空）。
   *
   * **有值** = 这个操作是在某个接口的上下文里被打开的（ExampleEditor 的前后置
   * 步骤面板、由接口页打开的数据银行抽屉），于是写入按钮会把不勾「全局」的捕获
   * **自动**写进该接口的接口级变量；**无值** = 全局入口（WorkbenchView 的数据银行
   * 抽屉），降级为只写全局变量。
   *
   * 为什么是 prop 而不是从别处推：同一份「有没有接口上下文」既决定发不发 api_id、
   * 又决定这里渲染哪一版文案，两处各推一次必然漂。
   */
  apiId?: number | null
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  /** 保存成功后通知父级刷新（操作名/捕获规则可能已变，步骤下拉要跟着更新） */
  (e: 'saved'): void
  /**
   * 「写入变量」（无接口上下文时渲染成「写入全局」）成功写入后触发（2026-10-12）。
   * 变量列表在父级（DataBankDrawer 的「变量」Tab）手里，不通知的话它用的还是
   * 打开抽屉时那一份 —— 用户切过去看不到刚写入的变量，会再次以为没写进去。
   */
  (e: 'vars-written'): void
}>()

const dialogVisible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

/** 表单里的一个变量行。`uid` 只给 v-for 的 key 与每行求值结果用（不发给后端）。 */
interface RuleRow extends FormCaptureRule {
  uid: number
}

/** 表单模型：Partial<BankOperation> + 展示态字段。
 *
 * http_body_format 等五个（0047）直接走 BankOperation 的字段名，保存时原样带回，
 * 不在表单里另存一份 —— 另存一份就会出现「两份真相对不上」。
 * paramRows / urlencRows / formDataRows 是纯 UI 态，由 watcher 同步回上面那五个。
 */
type OpForm = Partial<BankOperation> & {
  is_write: boolean
  captureRules: RuleRow[]
  httpHeadersText: string
}

let uidSeq = 0
function newRule(patch: Partial<FormCaptureRule> = {}): RuleRow {
  uidSeq += 1
  // global 显式给 false 而不是留 undefined：el-checkbox 的 v-model 拿到
  // undefined 时"未勾选"是对的，但 RuleRow 这个字段从此半有半无，
  // 读它的人每次都要多判一次。
  return { var: '', path: '', regex: '', global: false, uid: uidSeq, ...patch }
}

const opForm = ref<OpForm>(blankForm())
/** 打开时按 id 拉到的**未脱敏**那一份（列表行的 Header 值是掩码 "***"）。
 *  重置表单也读它，否则点一下重置就把密钥打回掩码值。 */
const editRow = ref<BankOperation | null>(null)
const datasources = ref<DataSource[]>([])
const saving = ref(false)
/** 详情接口失败时列表行含掩码值，禁止保存回填。 */
const detailLoadFailed = ref(false)
const detailLoading = ref(false)
// 详情请求的代次：慢响应回来时若用户已关窗/打开另一条，不能覆盖新表单。
let detailEpoch = 0

function blankForm(): OpForm {
  return {
    op_type: 'db_query',
    http_method: 'GET',
    timeout_ms: 5000,
    // 2026-09-30：100 → 1000，与后端 schema 默认值（`schemas/bank.py`）一致。
    // 两侧不一致的后果不是报错而是「界面显示 1000、实际按 100 跑」——
    // 用户以为拿满了 1000 行，变量里其实只有前 100 行。
    max_rows: 1000,
    is_write: false,
    captureRules: [],
    httpHeadersText: '',
    // 新建操作默认 raw · json（最常见形态）。**不写 null**：null 是「存量行」的
    // 口径，新操作写 null 会让下次打开时走一遍推导，平白多一条歧义。
    http_body_format: 'raw',
    http_raw_type: 'json',
    http_urlencoded: [],
    http_form_data: [],
    http_body_asset_id: null,
  } as OpForm
}

function fillForm(row: BankOperation): OpForm {
  return {
    ...row,
    is_write: !!row.is_write,
    // 映射在 utils/opCaptureRules（展开式 + 有断言）：`scope==='project'` 的行
    // 置 `global: true`、`var` 保持**裸名**（2026-10-12 起作用域由布尔承载，
    // 不再拼 `global.` 前缀）；**`regex` 原样带过来**。这里再手抄一遍字段表就是
    // 「编辑任一已有操作再保存，所有正则静默消失」的复刻。
    captureRules: toFormCaptureRules(row.capture_rules).map((r) => ({ ...r, uid: ++uidSeq })),
    httpHeadersText: row.http_headers ? JSON.stringify(row.http_headers) : '',
  }
}

/**
 * 「已保存的捕获规则」指纹：`onRunAndWrite` 靠它判断表单有没有未保存的改动。
 * 见该函数里那段注释 —— 没有它，用户改了复选框没保存就点写入，会看到一句
 * 与屏幕上的勾选状态**相反**的结论。
 */
const savedRulesFingerprint = ref('')

/** 当前表单的捕获规则指纹（与 savedRulesFingerprint 同一种算法才能比）。 */
function rulesFingerprint(rules: RuleRow[] | undefined): string {
  const built = buildCaptureRules(rules || [])
  return built.ok ? JSON.stringify(built.rules) : ''
}

/**
 * 手输 `global.` 前缀 → 立即归一成复选框（2026-10-12）。
 *
 * 为什么需要这个 watcher：`buildCaptureRules` 对前缀有**自愈**（剥掉并按
 * project 发），但那是保存时才跑的。只靠它的话，用户在新行按老习惯打
 * `global.token` 而复选框没勾，他看到的是「未勾」（= bank 作用域），
 * 落库却是 `scope:'project'` —— **界面与落库相反**，而且想改回 bank 只有把
 * 前缀从输入框里删掉这一条路。复选框是界面上唯一的开关显示，必须随时反映
 * 真实语义，不能只在保存那刻才算数。
 *
 * 只在 bare **非空**时剥：用户正打到 `global.` 那一刻不能动他的输入框，
 * 否则那个点永远打不进去。
 */
watch(
  () => opForm.value.captureRules,
  (rows) => {
    for (const r of rows || []) {
      const raw = (r.var || '').trim()
      if (raw.length > GLOBAL_PREFIX.length && raw.startsWith(GLOBAL_PREFIX)) {
        r.var = raw.slice(GLOBAL_PREFIX.length).trim()
        r.global = true
      }
    }
  },
  { deep: true },
)

/** 打开时把表单里的格式字段搬到 UI 态（页签选中项、键值行、选中的资产）。 */
function syncFormatStateFromForm() {
  const f = opForm.value
  const derived = deriveBodyFormat({
    http_body_format: f.http_body_format,
    http_raw_type: f.http_raw_type,
    http_body: f.http_body,
    http_headers: f.http_headers ?? undefined,
  })
  bodyFormat.value = derived.format
  bodyRawType.value = derived.rawType
  urlencRows.value = (f.http_urlencoded ?? []).map(wireToRow)
  formDataRows.value = (f.http_form_data ?? []).map(wireToRow)
  // Params 从 URL 反解析：查询串的唯一真相在 URL 里（后端也只存 http_url）
  paramRows.value = mergeQueryRows(paramRows.value, queryPairsFromUrl(f.http_url || ''))
  syncContentType()
}

/* ==================== 接口请求：页签 + 正文格式（0047） ==================== */

type HttpTabKey = 'params' | 'headers' | 'body'

const activeTab = ref<HttpTabKey>('headers')
const paramRows = ref<BodyFormRow[]>([])
const urlencRows = ref<BodyFormRow[]>([])
const formDataRows = ref<BodyFormRow[]>([])
const bodyFormat = ref<BodyFormat>('raw')
const bodyRawType = ref<RawType>('json')
const rawPlaceholder = computed(() =>
  bodyRawType.value === 'json' ? '{"key": "value"}'
    : bodyRawType.value === 'xml' ? '<root>\n  <item/>\n</root>' : t('bankOp.rawTextPlaceholder'))

/** Params ↔ URL 双向同步的相等性判据：内容一致就不再赋值，否则两个 watcher 会互相触发。 */
const sameRows = (a: BodyFormRow[], b: BodyFormRow[]) => JSON.stringify(a) === JSON.stringify(b)

watch(paramRows, (rows) => {
  const next = applyQueryRows(opForm.value.http_url || '', rows)
  if (next !== opForm.value.http_url) opForm.value.http_url = next
}, { deep: true })

watch(() => opForm.value.http_url, (url) => {
  const next = mergeQueryRows(paramRows.value, queryPairsFromUrl(url || ''))
  if (!sameRows(next, paramRows.value)) paramRows.value = next
})

/** urlencoded：序列化后的字符串就是 http_body（执行端零改动的那一半）。
 *
 *  **只在 urlencoded 格式下写**。少了这个判断会出一个很难查的 bug：打开一条 raw
 *  操作时 syncFormatStateFromForm 会把 urlencRows 赋成新数组（内容是 []），而
 *  watcher 按引用比较、照样触发 → http_body 被清成空串 → 用户打开自己那条
 *  raw 操作，正文没了。 */
watch(urlencRows, (rows) => {
  if (bodyFormat.value !== 'urlencoded') return
  opForm.value.http_body = serializeUrlencoded(rows)
}, { deep: true })

/** form-data 的行原样带回（后端按行编码 multipart）。 */
watch(formDataRows, (rows) => {
  opForm.value.http_form_data = rows.map((r) => ({
    key: r.key, value: r.value, enabled: r.enabled,
    type: r.type === 'file' ? 'file' : 'text', asset_id: r.assetId ?? null,
  }))
}, { deep: true })

watch([bodyFormat, bodyRawType], () => {
  opForm.value.http_body_format = bodyFormat.value
  opForm.value.http_raw_type = bodyRawType.value
  syncContentType()
})

/**
 * raw 正文的「切走暂存、切回还原」。
 *
 * 为什么需要：urlencoded 的序列化结果就存在 http_body 里（后端只认那一列），
 * 所以从 raw 切到 urlencoded 再填两行，原来那串 JSON 会被 `a=1&b=2` 覆盖；
 * 直接切回 raw 看到的就不是用户写的东西了，而他会以为「我的 JSON 呢」。
 * 暂存一份、切回时还原，代价是一个 ref。
 */
const rawBodyStash = ref<string | null>(null)
watch(bodyFormat, (f, old) => {
  if (old === 'raw' && f !== 'raw') {
    rawBodyStash.value = opForm.value.http_body ?? ''
    return
  }
  if (f === 'raw' && rawBodyStash.value !== null) {
    opForm.value.http_body = rawBodyStash.value
    rawBodyStash.value = null
  }
})

/**
 * 把格式对应的 Content-Type 写进 Headers JSON 文本。
 *
 * **只在我们有确定值可写时动手**（raw / urlencoded）：form-data 的 boundary 由
 * 执行端生成，前端写任何值都是抢执行端的活。用户那段不是
 * 合法 JSON 时原样不动，只把 chips 变成警示色 —— 覆盖他半截的 JSON 比不同步糟得多。
 */
function syncContentType() {
  const ct = contentTypeOfFormat(
    bodyFormat.value, bodyFormat.value === 'raw' ? bodyRawType.value : null)
  const text = opForm.value.httpHeadersText || ''
  if (!ct) return
  const res = setContentTypeHeader(text, ct)
  if (res.ok && res.text !== text) opForm.value.httpHeadersText = res.text
}


const bodyHasBody = computed(() => formatHasBody(
  bodyFormat.value,
  bodyFormat.value === 'form_data' ? formDataRows.value : urlencRows.value,
  opForm.value.http_body || '',
))

/** 页签徽标数：Headers 用文本行数（沿用原来「N 行」的口径），其余用行数。 */
const httpTabs = computed(() => {
  const f = opForm.value
  const rows = bodyFormat.value === 'form_data' ? formDataRows.value : urlencRows.value
  return [
    // 徽标一律是「会发出去多少条」，不是「编辑器里多少行」：
    //   Params → 启用中的行；Headers → JSON 里的键个数；Body → 表单格式的行数，
    //   raw 没有条目可数（有没有正文看旁边的蓝点）。
    { key: 'params' as HttpTabKey, label: 'Params',
      count: paramRows.value.filter((r) => r.enabled).length },
    { key: 'headers' as HttpTabKey, label: 'Headers',
      count: countHeaderKeys(f.httpHeadersText || '') },
    { key: 'body' as HttpTabKey, label: 'Body',
      count: bodyFormat.value === 'urlencoded' || bodyFormat.value === 'form_data'
        ? rows.filter((r) => r.enabled).length : null },
  ]
})

/** 格式单选的键盘路径（与页签条同一套工艺：roving tabindex + ←/→/Home/End）。 */
function onFmtKeydown(e: KeyboardEvent) {
  const keys = BODY_FORMATS.map((f) => f.value)
  const i = keys.indexOf(bodyFormat.value)
  let next: string | null = null
  if (e.key === 'ArrowRight' || e.key === 'ArrowDown') next = keys[(i + 1) % keys.length]
  else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') next = keys[(i - 1 + keys.length) % keys.length]
  else if (e.key === 'Home') next = keys[0]
  else if (e.key === 'End') next = keys[keys.length - 1]
  if (!next) return
  e.preventDefault()
  bodyFormat.value = next as BodyFormat
  nextTick(() => {
    const el = document.querySelector('.op-fmt-btn.is-on') as HTMLElement | null
    el?.focus()
  })
}

/** 页签条键盘路径：←/→/Home/End。焦点落在按钮上，不在输入框里，所以不用像变量表
    那样判 event.target —— 那条判据是给行内输入框用的。 */
function onTabKeydown(e: KeyboardEvent, key: HttpTabKey) {
  const keys = httpTabs.value.map((t) => t.key)
  const i = keys.indexOf(key)
  let next: HttpTabKey | null = null
  if (e.key === 'ArrowRight') next = keys[(i + 1) % keys.length]
  else if (e.key === 'ArrowLeft') next = keys[(i - 1 + keys.length) % keys.length]
  else if (e.key === 'Home') next = keys[0]
  else if (e.key === 'End') next = keys[keys.length - 1]
  if (!next) return
  e.preventDefault()
  activeTab.value = next
  nextTick(() => document.getElementById(`op-tab-${next}`)?.focus())
}

/* ---- 卡壳右上角三个动作：跟着当前页签走 ---- */
const fmtField = computed<'headers' | 'body'>(() =>
  activeTab.value === 'body' ? 'body' : 'headers')

const canFormat = computed(() => {
  if (activeTab.value === 'headers') return canFormatHeaders.value
  if (activeTab.value === 'body') return bodyFormat.value === 'raw' && bodyRawType.value === 'json'
  return false
})

const fmtTip = computed(() => {
  if (activeTab.value === 'params') return t('bankOp.fmtTipParams')
  if (activeTab.value === 'body' && !(bodyFormat.value === 'raw' && bodyRawType.value === 'json')) {
    return t('bankOp.fmtTipRawJsonOnly')
  }
  return t('common.action.format')
})

const canCopyTab = computed(() =>
  !(activeTab.value === 'body' && ['none', 'form_data'].includes(bodyFormat.value)))

const canExpandTab = computed(() => {
  if (activeTab.value === 'params') return false
  if (activeTab.value === 'body') return ['raw', 'urlencoded'].includes(bodyFormat.value)
  return true
})

function currentTabText(): string {
  if (activeTab.value === 'headers') return opForm.value.httpHeadersText || ''
  if (activeTab.value === 'body') {
    return opForm.value.http_body || ''
  }
  // Params：复制查询串本身
  const { query } = splitUrl(opForm.value.http_url || '')
  return query
}

function onCopyTab() {
  const label = activeTab.value === 'headers' ? 'Headers'
    : activeTab.value === 'body' ? 'Body' : t('bankOp.queryTabLabel')
  onCopy(currentTabText(), label)
}

function onExpandTab() {
  if (activeTab.value === 'headers') { expandField.value = 'headers'; return }
  if (activeTab.value === 'body') { expandField.value = 'body'; return }
}



async function onSaveOp() {
  if (props.readonly || detailLoadFailed.value || detailLoading.value) return
  saving.value = true
  // 这一代弹窗的代号：**在第一个 await 之前**取。在飞响应到达时要靠它把「这次保存
  // 落在了哪条操作上」查回来（见 aiSavedOpByEpoch），取晚了就可能记到下一代名下。
  const saveEpoch = aiBindEpoch
  try {
    const f = opForm.value
    // 变量名 / global. 前缀拆分 / regex 三件事一次做完，校验失败给中文提示
    const built = buildCaptureRules(f.captureRules)
    if (!built.ok) {
      ElMessage.error(built.error)
      return
    }
    const captureRules = built.rules
    let headers: Record<string, string> | null = null
    if (f.httpHeadersText && f.httpHeadersText.trim()) {
      try {
        headers = JSON.parse(f.httpHeadersText)
      } catch {
        ElMessage.error(t('bankOp.headersInvalid'))
        return
      }
    }
    const payload: Record<string, unknown> = {
      name: f.name,
      op_type: f.op_type,
      description: f.description,
      capture_rules: captureRules,
      timeout_ms: f.timeout_ms,
      is_write: !!f.is_write,
    }
    if (f.op_type === 'db_query') {
      payload.datasource_id = f.datasource_id
      payload.sql_text = f.sql_text
      payload.max_rows = f.max_rows
    } else {
      payload.http_method = f.http_method
      payload.http_url = f.http_url
      payload.http_headers = headers
      // http_body 此时已被 watcher 同步成「当前格式下真正要发的那份」：
      // urlencoded 是序列化串，其余格式是原样文本。
      payload.http_body = f.http_body
      // 正文格式五列（0047）。四处都必须显式给值（含 null/空数组）：
      // 保存走的是 PUT，而后端用 exclude_unset 判定「改没改」—— 少给一个字段
      // 等于「这项不改」，用户切了格式却存不下去。
      payload.http_body_format = bodyFormat.value
      payload.http_raw_type = bodyRawType.value
      payload.http_urlencoded = urlencRows.value.map(rowToWire)
      payload.http_form_data = formDataRows.value.map(rowToWire)
    }
    const saved = f.id
      ? await updateOperation(props.projectId, f.id, payload as Partial<BankOperation>)
      : await createOperation(props.projectId, payload as Partial<BankOperation>)
    // 保存成功之后把本次用过的 AI 会话绑到这个操作上。**必须在保存之后**：
    // 新建操作时后端才有 id，绑定接口要的就是 op_id。
    // 「这一代保存出的 op_id」要在**补绑之前**记：补绑是一个 await，而迟到响应随时可能
    // 在这个 await 里到达 —— 那时它要靠这张表找到「刚才那次保存」（见 lateBindAiConv）。
    rememberAiSavedOp(saveEpoch, saved.data.id)
    const bindFail = await bindAiSessionsToOp(saved.data.id)
    opForm.value.id = saved.data.id
    // 保存成功 ⇒ 库里那份就是眼前这份，指纹对齐。之后 onRunAndWrite 才敢放行。
    savedRulesFingerprint.value = rulesFingerprint(opForm.value.captureRules)
    ElMessage.success(t('bankOp.saved'))
    if (bindFail) ElMessage.warning(aiBindFailText())
    dialogVisible.value = false
    emit('saved')
  } finally {
    saving.value = false
  }
}

/** 补绑失败的那一句（保存时与迟到响应时**同一句**，两处各写一遍必然漂）。 */
const aiBindFailText = () => t('bankOp.aiBindFail')

/**
 * 把本次弹窗里用过的 AI 会话逐个绑到刚保存的操作上。
 *
 * 为什么需要：`sql-assist` 只在**建会话**那一发落 op_id，而新建操作那时还没 id，
 * 发不出 op_id → 会话 op_id=NULL → 面板按 op_id 过滤时永远看不见它（「上次记录」
 * 永远是空的，生成历史等于白丢）。绑完再点 ✦ 才看得到。
 *
 * `ids` 缺省 = 待绑名单（`aiSessionConvIds`）；迟到响应那次**只传它自己那一个**
 * （名单里的其他条目在保存时已经逐个绑过了，见 lateBindAiConv 的注释）。
 *
 * 返回「有没有绑失败」而不是抛错：操作**已经保存成功**了，绑定是附属品，
 * 抛出去会让用户以为保存失败（进而重复点保存）。
 */
async function bindAiSessionsToOp(opId: number, ids?: number[]): Promise<boolean> {
  const list = (ids ?? aiSessionConvIds.value).filter((x) => x > 0)
  if (!opId || !list.length || !props.projectId) return false
  const results = await Promise.allSettled(
    list.map((cid) => bindConversationOp(props.projectId, cid, opId)),
  )
  return results.some((r) => r.status === 'rejected')
}

/**
 * 「保存恰好发生在生成飞行途中」这一格：**响应到达的当场**把这一轮补绑到那条操作上
 * （判据在 `utils/aiSqlPanel` 的 `lateBindOpId`，有断言钉住）。
 *
 * 原来这一格是句兑现不了的话：那次保存会**关掉弹窗**，而下一次打开时 `modelValue`
 * watch 把待绑名单 `aiSessionConvIds` 清空 ⇒ 这一轮刚记进去的会话再没有机会被
 * `bindAiSessionsToOp` 绑上，永久停在 `op_id=NULL`，而左列按 op_id 过滤 ⇒
 * 「保存这次操作后可在历史里找到它」是句兑现不了的话（丢弃路径那一句）或一次
 * 无人知晓的静默丢失（成功路径那一句）。
 *
 * **丢弃路径与成功路径都要调**：面板有没有被归零（`aiGenSeq`）只决定响应往哪条路走，
 * 两者留下的孤儿一模一样，而孤儿只有这一处能捞。
 *
 * **只补这一轮自己的会话 id**，不重绑整份名单：名单里的其他条目在保存那一刻已经
 * 逐个绑过了（`onSaveOp` 的 `bindAiSessionsToOp`），重绑一遍除了多几次请求，还会把
 * 「重置表单后保存会把上一条操作的会话搬走」这个既有口子**扩大**到新路径上。
 *
 * 判据三道（少一道就会绑错，见 `lateBindOpId`）：跨代次不绑、没保存不绑、
 * 那一发已经带过编号不绑（已在正确的名下）。
 *
 * 失败只 `warning` 一次，与保存时同一句：操作**已经保存成功**了，绑定是附属品，
 * 抛出去会让用户以为保存失败。
 *
 * **刻意不刷历史列**：能走到这里就说明这一代保存过（判据 3），而 `onSaveOp` 的最后
 * 一句就是 `dialogVisible = false` —— 弹窗此刻必然是关着的，`aiConvs` 会在下一次打开
 * 时被 watch 清空、由 `enterAiPanel` 重新拉。多发一次请求换不到任何界面上看得见的
 * 东西，那就不发。
 */
async function lateBindAiConv(
  convId: number, epoch: number, sentOpId: number | null,
): Promise<void> {
  const opId = lateBindOpId({
    sentOpId, epoch, curEpoch: aiBindEpoch,
    savedOpId: aiSavedOpByEpoch.get(epoch) ?? null,
  })
  if (!opId) return
  if (await bindAiSessionsToOp(opId, [convId])) ElMessage.warning(aiBindFailText())
}

// ---- 试运行（草稿预览，不落库）----
/**
 * 结果展示形态复用 `stepTestFormat`（http 只显示 body 的口径**不允许**在两处各写
 * 一遍：那里分的是 200KB 截断与四类格式，抄一份必然漂）。
 */
const runView = ref<StepTestResult>(emptyView())
const runError = ref('')
const runElapsed = ref(0)
const runLoading = ref(false)
/** 捕获结果（预览区下方展示）。取不到就空着，不编。 */
const runCapture = ref<Record<string, unknown> | null>(null)
/** 第 53 轮：本次因请求预算耗尽被短路的规则条数（0 = 没有发生短路）。 */
const runCaptureSkipped = ref(0)
/**
 * 请求序号。每次 ▶ 自增；响应回来时序号对不上就整份丢弃。
 *
 * 为什么需要它：写操作是**两跳**（计数 → 带票执行），两跳之间隔着红框
 * （用户可能停留几秒）。这期间用户完全可以关掉弹窗、换一个操作、再点 ▶。
 * 没有序号，迟到的第一跳响应会把**别的操作**的结果画到当前卡上 ——
 * 而第二跳可能正在对另一个数据源执行写操作。
 */
let runSeq = 0
/** 试运行成功后的原始 result：变量行的「测试」用它当样例（自动来自本弹窗）。 */
const lastResult = ref<unknown | null>(null)

function emptyView(): StepTestResult {
  return {
    stepIdx: 0, opName: '', ok: true, ms: 0, status: '',
    kind: 'text', body: '', truncated: false,
    // 本弹窗的 ▶ 试运行走 /preview，**不写任何变量**（写走 onRunAndWrite 的 /run），
    // 所以这里恒为空 —— 与 hasPreview 的判据一致，不参与渲染。
    writeNote: '',
  }
}

/** 只有试过才有结果；没试过不挂 preview slot（Code 卡也不渲染折叠条）。 */
const hasPreview = computed(() => runView.value.status !== '' || !!runError.value)

const runTip = computed(() => (props.readonly
  ? t('bankOp.runTipReadonly')
  : t('bankOp.runTip')))
const runDisabled = computed(() => {
  if (props.readonly) return true
  if (opForm.value.op_type === 'db_query') {
    return !opForm.value.datasource_id || !opForm.value.sql_text?.trim()
  }
  return !opForm.value.http_url?.trim()
})
/**
 * 写入按钮的提示（两版，2026-10-14 二期）。按钮本身有 v-if（只对已保存操作
 * 出现），所以这里不必重复"要先保存"那半句；只讲它比 ▶ 多做了什么、以及**会覆盖**。
 *
 * 有 api 上下文时不勾的那半句必须点明"立即落库"：新模型**没有「不落库」选项**
 * （旧模型「不勾 = 请求期不落库」已不成立），不说破的话用户会以为不勾就是"不写"。
 */
const hasApiId = computed(() => props.apiId != null)
const writeRunTip = computed(() => (hasApiId.value
  ? t('bankOp.writeRunTipWithApi')
  : t('bankOp.writeRunTipNoApi')))
const writeRunLoading = ref(false)

/**
 * 写入按钮：试运行 + 落库（2026-10-14 二期起写**两层**）。
 *
 * 走 `run_operation` + `write_project_vars=true`，**不是** ▶ 试运行那条草稿链路：
 * 草稿端点（preview_operation）的契约是"不落库"，且它执行的是**表单里未保存的**
 * SQL。写入是项目级/接口级共享状态的改动，必须跑已保存的操作、由用户明确点下。
 *
 * 落哪一层由 props.apiId 决定（spec §5.2 矩阵第 1 行）：有 api 上下文时接口级
 * 变量自动写（无需勾选），全局变量仍要勾；没有 api 上下文时只写全局变量。
 *
 * 回报写入结果而不是只报"成功"：值超 65535 字节时后端会跳过该变量，不说的话
 * 用户看到"成功"却在整个项目里找不到它 —— 正是这次改造要消灭的那种
 * 「没写进去，也没人告诉我为什么」。
 */
async function onRunAndWrite() {
  // 带 api 上下文（有值）时接口级变量**自动**写入，无需用户勾任何东西 ——
  // 这正是 4 路径矩阵第 1 行的语义（spec §5.2）。
  if (props.readonly) return
  const opId = opForm.value.id
  if (!opId) return
  // **未保存的改动不生效**（审计纠错，2026-10-12）：这个按钮跑的是**库里那份**
  // capture_rules（后端按 op_id 读），不是表单里这份。少了这道关，用户勾了
  // 「全局」却没点保存就按下去，后端按旧规则一条都不写，于是弹出
  // 「没有勾选『全局』的变量」——而屏幕上那行复选框明明勾着，结论与界面相反。
  // 拦下来比放行后说反话要好：反话会让人怀疑自己眼睛。
  if (rulesFingerprint(opForm.value.captureRules) !== savedRulesFingerprint.value) {
    ElMessage.warning(t('bankOp.rulesUnsaved'))
    return
  }
  writeRunLoading.value = true
  try {
    const { data } = await runOperation(props.projectId, opId, {
      write_project_vars: true,
      // api_id 为 null/undefined 时 runOperation 不发这个键（后端按"没带 api
      // 上下文"处理）——降级路径与一期逐字一致。
      api_id: props.apiId ?? undefined,
    })
    // 两个命名空间分开报（2026-10-14 二期）：有 api 上下文时这一发会**同时**
    // 写接口级与全局，合成一句会让用户分不清哪个变量落在哪一层 —— 而"落在哪
    // 一层"决定了他要去哪个 Tab 找它。
    const iWritten = Object.keys(data.interface_written_vars || {})
    const gWritten = Object.keys(data.written_vars || {})
    const writtenText = [
      iWritten.length ? t('bankOp.writtenInterface', { list: iWritten.join(t('common.sep.list')) }) : '',
      gWritten.length ? t('bankOp.writtenGlobal', { list: gWritten.join(t('common.sep.list')) }) : '',
    ].filter(Boolean).join(t('common.sep.semicolon'))
    const skipped = [
      ...(data.interface_skipped_vars || []), ...(data.skipped_vars || []),
    ]
    // 第 54 轮 P3-5：预算耗尽与"真没捕获到"要区分（与 DataBankDrawer 的
    // /run 面板同一口径），否则用户会把"预算不够没跑"当成"规则写错了"。
    const captureSkipped = data.capture_skipped || 0
    const budgetHint = captureSkipped > 0
      ? t('bankOp.budgetMore', { n: captureSkipped })
      : ''
    if (skipped.length) {
      ElMessage.warning(t('bankOp.writtenMixed', {
        written: writtenText || t('bankOp.writtenNone'),
        skipped: skipped.map((sk) => t('bankOp.skippedItem', { name: sk.name, reason: sk.reason }))
          .join(t('common.sep.semicolon')),
      }) + budgetHint)
    } else if (writtenText) {
      ElMessage.success(t('bankOp.writtenDone', { written: writtenText }) + budgetHint)
    } else if (hasApiId.value) {
      // 带接口上下文却一条都没写：捕获规则全零命中，或这个操作压根没有规则。
      ElMessage.info(t('bankOp.writeNothingWithApi') + budgetHint)
    } else {
      // 一条都没写：多半是没有任何规则勾了「全局」。这也是个结论，该说。
      ElMessage.info(t('bankOp.writeNothingNoApi') + budgetHint)
    }
    // 通知抽屉刷变量列表：写入成功了，但变量 Tab 用的还是打开抽屉时那一份，
    // 不刷的话用户切过去看不到新变量，会再次以为"没写进去"——正是这次改造
    // 要消灭的那种结局。（DataBankDrawer 监听这个事件并 reload。）
    if (writtenText || skipped.length) emit('vars-written')
  } catch (e) {
    // 参数化操作（SQL 含 :request.*）这条路**没有** ▶ 试运行那套参数采集，
    // 后端会 400「需在 request_ctx…」。前端刻意不前置判定占位（判据的唯一真相
    // 是后端 sql_bind_placeholders，见 utils/bankWriteGuard.ts:108 的同一立场），
    // 所以只在这句后面补一条可操作的指引，不让用户对着一句 request_ctx 发呆。
    const msg = errText(e, t('bankOp.writeFailed'))
    ElMessage.error(/request_ctx/.test(msg) ? t('bankOp.writeNeedsCtx', { msg }) : msg)
  } finally {
    writeRunLoading.value = false
  }
}
const aiTip = computed(() => {
  if (props.readonly) return t('bankOp.aiTipReadonly')
  if (opForm.value.op_type !== 'db_query') return t('bankOp.aiTipNotDbQuery')
  if (!opForm.value.datasource_id) return t('bankOp.aiTipNoDatasource')
  return t('bankOp.aiTip')
})
const aiDisabled = computed(() => props.readonly
  || opForm.value.op_type !== 'db_query' || !opForm.value.datasource_id)

/** 组装 payload。**不含** confirm_* —— 那两个字段只在确认后那一发里给。 */
function buildPayload(requestCtx?: Record<string, unknown> | null): OperationPreviewPayload | { error: string } {
  const f = opForm.value
  const built = buildCaptureRules(f.captureRules)
  if (!built.ok) return { error: built.error }
  const base: OperationPreviewPayload = {
    op_type: f.op_type === 'http_request' ? 'http_request' : 'db_query',
    timeout_ms: f.timeout_ms ?? 5000,
    // 2026-09-30：兜底 100 → 1000，与新表单初值和后端默认**三处同值**。
    // 漏这一处的症状是「界面写 1000、实际发 100」。
    max_rows: f.max_rows ?? 1000,
    is_write: !!(f.is_write && f.op_type === 'db_query'),
    capture_rules: built.rules,
    op_name: f.name || null,
  }
  if (f.op_type === 'db_query') {
    base.datasource_id = f.datasource_id ?? null
    base.sql_text = f.sql_text ?? null
  } else {
    let headers: Record<string, string> | null = null
    if (f.httpHeadersText && f.httpHeadersText.trim()) {
      try {
        headers = JSON.parse(f.httpHeadersText)
      } catch {
        return { error: t('bankOp.headersInvalidRun') }
      }
    }
    base.http_method = f.http_method ?? 'GET'
    base.http_url = f.http_url ?? null
    base.http_headers = headers
    base.http_body = f.http_body ?? null
    // 与保存路径同一份格式态：草稿试运行也要按当前格式发，否则「配好了 form-data
    // 点试一试」发出去的是 raw —— 界面与真实行为不一致，最难查的那类。
    base.http_body_format = bodyFormat.value
    base.http_raw_type = bodyRawType.value
    base.http_urlencoded = urlencRows.value.map(rowToWire)
    base.http_form_data = formDataRows.value.map(rowToWire)
  }
  // 有绑定占位时一定要给 ctx：不给就是后端 400「缺占位」，用户没处填
  if (requestCtx && Object.keys(requestCtx).length > 0) base.request_ctx = requestCtx
  return base
}

async function onRun(): Promise<boolean> {
  if (props.readonly) return false
  // 防重第 1 道（同步闸）：:loading 之前的那一瞬，第二次点击仍会进函数
  if (runLoading.value) return false
  runLoading.value = true
  const seq = ++runSeq
  runError.value = ''
  try {
    // 参数化 SQL 要先采集请求上下文（与「试运行这一步」同一份实现/同一句文案）
    let requestCtx: Record<string, unknown> | undefined
    if (opForm.value.op_type === 'db_query') {
      const prompt = await promptRequestContext(opForm.value.sql_text || '')
      if (prompt.status === 'cancelled') { clearRun(); return false }
      if (prompt.status === 'given') requestCtx = prompt.ctx
    }
    if (seq !== runSeq) return false   // 防重第 3 道：采集期间用户已经又点了一次

    const payload = buildPayload(requestCtx)
    if ('error' in payload) {
      // 先 clearRun 再置 runError：runError 与 runElapsed 渲染在**同一条**状态行里
      // （v-if/v-else 只分叉下面那块正文），只置 runView 会让上一轮成功试运行的
      // 毫秒数挂在「失败」标签旁边 —— 那数字属于上一轮，不是这次。
      clearRun()
      runError.value = payload.error
      return false
    }
    const t0 = performance.now()
    const { data } = await previewOperation(props.projectId, payload)
    if (seq !== runSeq) return false

    if (!data.need_confirm) {
      applyPreview(data, t0)
      return true
    }
    // ---- 写操作：红框 → 带票重发 ----
    const ok = await confirmDraftWrite(payload, data, requestCtx)
    if (seq !== runSeq) return false
    if (!ok) { clearRun(); return false }   // 取消 = 真的不执行
    const { data: confirmed } = await previewOperation(props.projectId, {
      ...payload,
      confirm_write: true,
      // 票据一次性：只在这一发里给，给完不留在任何 state 里（后端重放会 409）
      confirm_token: data.confirm_token,
    })
    if (seq !== runSeq) return false
    applyPreview(confirmed, t0)
    return true
  } catch (e: any) {
    if (seq !== runSeq) return false
    clearRun()
    runError.value = errText(e, t('bankOp.runFailed'))
    return false
  } finally {
    // 只有当前这一发才放下 loading：被丢弃的旧请求不该把新请求的转圈停掉
    if (seq === runSeq) runLoading.value = false
  }
}

function applyPreview(data: OperationPreviewResult, t0: number) {
  // 承重：**新样例一到，旧样例的一切结论当场作废**。
  // 不清 testState 的话，「命中 1 个」能活得比它度量的样例还久 ——
  // ▶样例A → 行1测试 → 改 SQL → ▶样例B，那行仍挂着 A 的通过结论，而
  // 面板上展示的 path/regex 是**发出时**的快照，界面上没有任何「已过期」线索。
  // 那正是 onTestRule 里那句「不发明正则会让人相信一条错规则」的翻版：
  // 让人相信一条**测过但没测当前这条**的规则。
  clearRun()
  const f = opForm.value
  const view = buildStepTestResult(
    { name: f.name || t('bankOp.draftName'), op_type: f.op_type } as BankOperation,
    0, Math.round(performance.now() - t0), data,
  )
  // 不拼「影响 N 行」：那要求后端在**带票执行**后回填 affected_rows，
  // 而 bank.py 的执行分支构造 PreviewResult 时并不给这个字段（恒 None）。
  // 一段永不渲染的分支 + 一句「比预估值更有信息量」的注释，比没有更坏。
  runView.value = view
  runElapsed.value = view.ms
  lastResult.value = data.result
  runCapture.value = data.capture && Object.keys(data.capture).length ? data.capture : null
  runCaptureSkipped.value = data.capture_skipped || 0
}

/**
 * 草稿写操作的红框。文案来自 `bankWriteGuard.draftWriteConfirmText` ——
 * 与「试运行这一步」弹的是**逐字相同**的一句，两处各写一遍必然漂。
 */
async function confirmDraftWrite(
  payload: OperationPreviewPayload,
  data: OperationPreviewResult,
  requestCtx: Record<string, unknown> | undefined,
): Promise<boolean> {
  const sql = payload.sql_text || ''
  const hasWhere = /\bwhere\b/i.test(sql)
  // 空 ctx = 根本没绑参数（正则误报 + 用户留空时可达），此时 count 算的是全表，
  // 标上「按你给的参数预览」就是在撒谎 —— 与 confirmWriteRun 同一道判据
  const byParam = Object.keys(requestCtx ?? {}).length > 0
  const countText = data.count_unavailable || data.affected_rows == null
    ? countUnavailableText()
    : byParam
      ? t('bankOp.countRowsPreview', { n: data.affected_rows })
      : t('bankOp.countRows', { n: data.affected_rows })
  try {
    await ElMessageBox.confirm(
      draftWriteConfirmText(sql, countText, hasWhere),
      t('bankOp.confirmWriteTitle'),
      { type: 'error', confirmButtonText: t('bankOp.confirmWriteOk'), cancelButtonText: t('common.action.cancel') },
    )
    return true
  } catch {
    return false
  }
}

function clearRun() {
  runView.value = emptyView()
  runError.value = ''
  runElapsed.value = 0
  lastResult.value = null
  runCapture.value = null
  runCaptureSkipped.value = 0
  // 每行「测试」的结论是**对某个样例**的判断。样例没了（被替换或被清空），
  // 结论就必须一起没 —— 留着 = 让「通过」活得比它度量的东西更久。
  // 变量**不**清：试运行结果与变量是**分开的**两件事
  // （规格 §4.6 明确：换样例/失败/重置表单都不动变量）。
  testState.value = {}
  testSeq += 1   // 作废在飞的求值：它回来时会把条目重新造出来
}

function errText(e: any, fallback: string): string {
  // 2026-10-29 对抗审计 P0-3：这里原先自己拼取值链
  //   `const d = e?.response?.data` → `d?.message || … || e?.message || fallback`
  // 两个问题：(a) `e?.message` 是 axios 的英文引擎原文
  //   （"Request failed with status code 500" / "Network Error"），
  //   规格 §8 明令 vendor-neutral；(b) 拆成两行的写法让 error-text-usage
  //   守卫的 RAW_RE 完全失配，输出"0 处绕过真源"—— 假绿。
  // 现在改走真源 `userFacingErrorText`（它已经按 message_key → message →
  // detail → 传输层 → 兜底的顺序处理，且永不透传 e.message）。
  const fromSource = userFacingErrorText(e)
  // 真源给不出人话时（例如 detail 是我们自己的中文字符串、它按 type 查不到），
  // 用调用方给的中文兜底，而不是回退到 e?.message。
  return fromSource || fallback
}

// ---- 放大编辑 ----
type ExpandField = 'sql' | 'headers' | 'body' | 'url'
const expandField = ref<ExpandField | null>(null)
const expandVisible = computed({
  get: () => expandField.value !== null,
  set: (v: boolean) => { if (!v) expandField.value = null },
})
const expandTitle = computed(() => t('bankOp.expandTitle', {
  field: { sql: 'SQL', headers: 'Headers', body: 'Body', url: 'URL' }[expandField.value || 'sql'],
}))
/** 放大弹窗里的格式化规则：sql 走 SQL 那套、headers/body 是 JSON、url 是纯文本。
 *  与卡内那排 ✎ 的规则逐字段一致（onFormat 里 field==='sql' 走 formatSql）——
 *  同一个字段在卡内和弹窗里按不同规则美化，用户会以为其中一个是坏的。
 *  ⚠️ url 不给 'json'：URL 里带 `?`/`&` 但不是 JSON，按 JSON 美化只会得到一句
 *     「不是合法 JSON」的警告，而那对用户没有任何信息量。 */
const expandFormat = computed<'json' | 'xml' | 'html' | 'text' | 'sql'>(() => ({
  sql: 'sql', headers: 'json', body: 'json', url: 'text',
}[expandField.value || 'sql']) as 'json' | 'xml' | 'html' | 'text' | 'sql')
const expandModel = computed<string>({
  get: () => {
    const f = opForm.value
    return ({
      sql: f.sql_text, url: f.http_url,
      headers: f.httpHeadersText, body: f.http_body,
    } as Record<ExpandField, string | null | undefined>)[expandField.value || 'sql'] || ''
  },
  set: (v: string) => {
    // 兜底闸：⛶ 与这个 textarea 都已按 readonly 禁用，这里再挡一次。
    // 为什么值得：expandModel 是**卡内 textarea 的同一条写入通道**，
    // 将来谁加一个别的打开方式（快捷键、右键菜单）忘了守 readonly，
    // 至少值不会真的落进 opForm。
    if (props.readonly) return
    const f = opForm.value
    if (expandField.value === 'sql') f.sql_text = v
    else if (expandField.value === 'url') f.http_url = v
    else if (expandField.value === 'headers') f.httpHeadersText = v
    else if (expandField.value === 'body') f.http_body = v
  },
})

// ---- 格式化 / 复制 ----
type FormatField = 'sql' | 'headers' | 'body'
const formatting = ref<FormatField | null>(null)
const formatErr = ref<{ field: FormatField; msg: string } | null>(null)

/** Headers 必须是合法 JSON 才能美化（本来就是 JSON，没得可选） */
const canFormatHeaders = computed(() => {
  const s = (opForm.value.httpHeadersText || '').trim()
  if (!s) return false
  try { JSON.parse(s); return true } catch { return false }
})
/**
 * Body 可能是任意文本（表单/纯文本/JWT 串），只有**能 parse 成 JSON** 才格式化；
 * 解析不了就把 ✎ 置灰（按钮禁用而不是点了报错：这不是错误，是「不是 JSON」）。
 */
const canFormatBody = computed(() => {
  const s = (opForm.value.http_body || '').trim()
  if (!s) return false
  try { JSON.parse(s); return true } catch { return false }
})
const bodyFormatTip = computed(() => (canFormatBody.value
  ? t('common.action.format')
  : t('bankOp.bodyNotJson')))

async function onFormat(field: FormatField) {
  if (formatting.value) return
  const f = opForm.value
  const src = field === 'sql' ? f.sql_text : field === 'headers' ? f.httpHeadersText : f.http_body
  if (!src?.trim()) return
  formatting.value = field
  formatErr.value = null
  try {
    if (field === 'sql') {
      // Monaco tokenizer 拿不到就降级用 sqlFormat 自带表（两条腿都不是唯一防线）
      const predicate = await loadSqlKeywordSource(src)
      const r = formatSql(src, predicate ?? undefined)
      if (!r.ok) {
        // 「括号或引号未闭合」：一个字都不动，只报红条（重排可能把 SQL 改成另一条）
        formatErr.value = { field, msg: r.error }
        return
      }
      f.sql_text = r.text
      return
    }
    // ⚠️ 裸数字优先短路（2026-10-12 用户报的科学计数法 bug）：`1231123123123123123123`
    //    是合法 JSON number，parse→stringify 一趟会按 IEEE 754 重排，20 位以上的整数
    //    变成 `1.231123123123123e+21` —— 数字被悄悄改坏。判定函数与放大窗共用一份
    //    （utils/codeFormat.ts::isBareNumber），不在这里另抄正则。
    if (isBareNumber(src)) {
      if (field === 'headers') f.httpHeadersText = src.trim()
      else f.http_body = src.trim()
      return
    }
    let parsed: unknown
    try {
      parsed = JSON.parse(src)
    } catch (e: any) {
      formatErr.value = { field, msg: t('bankOp.formatJsonFailed', { detail: e?.message || e }) }
      return
    }
    // ⚠️ 保精度美化：不用 JSON.stringify(parsed, null, 2) —— 那一趟会把 20 位以上的
    //    整数换成科学计数法，对象里的长数字也一样（RESULTMSG 实测）。
    const pretty = prettyJsonLossless(src.trim())
    if (field === 'headers') f.httpHeadersText = pretty
    else f.http_body = pretty
  } finally {
    formatting.value = null
  }
}

async function onCopy(text: string | null | undefined, what: string) {
  if (!text) {
    ElMessage.warning(t('bankOp.whatEmpty', { what }))
    return
  }
  try {
    await copyToClipboard(text)
    ElMessage.success(t('bankOp.copied', { what }))
  } catch {
    ElMessage.warning(t('common.copy.failed'))
  }
}

function lineCount(text: string | null | undefined): number {
  return text ? text.split('\n').length : 0
}

/**
 * 头部「超时」「行数上限」的**行内就地编辑**状态。
 *
 * 不用 el-popover：浮层会盖住下方编辑器要点的地方，而且点开后还得再点别处
 * 才能收起，多一次操作。改成点击原地把文本换成输入框。
 *
 * 只在 commit 时才写回 opForm —— 编辑期间改动的是草稿 knobDraft，
 * 所以 Esc 取消天然干净（草稿丢弃、原值没被动过），不用额外回滚逻辑。
 */
type KnobKey = 'timeout' | 'maxRows'
const editingKnob = ref<KnobKey | null>(null)
const knobDraft = ref('')
const knobInputEl = ref<HTMLInputElement | null>(null)

function startEditKnob(k: KnobKey) {
  if (props.readonly) return
  editingKnob.value = k
  // 注意 opForm 是 computed（模板里能直接写 opForm.timeout_ms 是模板自动解包），
  // 脚本里必须走 opForm.value.x —— 写成 opForm.timeout_ms.value 会被当成
  // Ref 再取一次 .value，TS 直接报「timeout_ms 不存在于 Ref 上」。
  knobDraft.value = String(k === 'timeout' ? opForm.value.timeout_ms : opForm.value.max_rows)
  // 输入框是刚渲染出来的，要等 DOM 落位才能 select（否则全选会先于聚焦丢失）
  nextTick(() => knobInputEl.value?.select())
}

/** 提交并收起。非数字输入直接放弃（保留原值），越界则夹到 [min, max]。 */
function commitKnob(k: KnobKey, min: number, max: number) {
  // 失焦与回车会连着触发两次，第二次靠这个判断短路（此时 editingKnob 已是 null）
  if (editingKnob.value !== k) return
  const n = Number(knobDraft.value.trim())
  if (Number.isFinite(n)) {
    const v = Math.min(max, Math.max(min, Math.round(n)))
    if (k === 'timeout') opForm.value.timeout_ms = v
    else opForm.value.max_rows = v
  }
  editingKnob.value = null
}

function cancelKnob() {
  editingKnob.value = null
}

// ---- 预览区折叠态（按项目隔离记 localStorage，重载后保持） ----
const previewKey = computed(() => `mp:opPreviewCollapsed:${props.projectId || 0}`)
const previewCollapsed = ref(false)
function togglePreviewCollapsed() {
  previewCollapsed.value = !previewCollapsed.value
  try {
    localStorage.setItem(previewKey.value, previewCollapsed.value ? '1' : '0')
  } catch { /* 隐私模式 / 配额满：记忆不了不影响功能 */ }
}

// ---- 变量表 ----
/**
 * 活动行下标。`-1` 是「还没有活动行」的哨兵（**不是**「永远有一行是活动行，
 * 没有行时为 -1」—— 见 utils/opCaptureRules.pickTargetRow 的注释）：
 * 打开一条已配好变量的操作时活动行就是 -1，此时点值会**新建**一行。
 * 它是「回填归属」的承重概念，所以除了点击还必须有键盘路径。
 * **两条路径缺一不可**（点行 / onRowKeydown 的 ↑↓）：原先还有第三条 —— 每行的
 * 「填到…」下拉，但它显示的是同一个全局值（每行渲染同一个 activeRule），
 * 既冗余又误导，已于 2026-09-30 移除。所以 ↑↓ 是键盘用户的**唯一**入口。
 */
const activeRule = ref(-1)
const rowEls: (HTMLElement | null)[] = []
function setRowEl(i: number, el: HTMLElement | null) {
  rowEls[i] = el
}

function addRule(patch: Partial<FormCaptureRule> = {}): number {
  opForm.value.captureRules.push(newRule(patch))
  const i = opForm.value.captureRules.length - 1
  activeRule.value = i
  return i
}

function removeRule(i: number) {
  opForm.value.captureRules.splice(i, 1)
  // 删掉的正是活动行时，把活动行挪到同一位置（末尾删则退到新末行）
  if (activeRule.value === i) {
    const len = opForm.value.captureRules.length
    activeRule.value = len ? Math.min(i, len - 1) : -1
  } else if (activeRule.value > i) {
    activeRule.value -= 1
  }
}

/**
 * 设活动行：**唯一**的越界/脏值收口（下标必须是 [0, 行数) 的整数才认）。
 *
 * 模板里原先有个每行渲染的「填到…」下拉通过 `@update:model-value` 调它，
 * 该列已于 2026-09-30 移除 —— 现在唯一调用方是 `onRowKeydown`（↑↓ 切活动行，
 * 键盘用户唯一的路径）。**删掉这个函数会连带删掉键盘路径**，不要因为
 * 「模板里搜不到调用」就当成死代码清掉。
 */
function setActiveRule(v: unknown) {
  const n = Number(v)
  if (Number.isInteger(n) && n >= 0 && n < opForm.value.captureRules.length) activeRule.value = n
}

function onRowKeydown(e: KeyboardEvent, i: number) {
  if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return
  // 输入框里的上下键归输入框（移动光标 / 选历史）：劫持它比没有键盘路径更糟。
  // 键盘用户 Tab 到**行**本身（tabindex=0）时，上下键就是切活动行。
  const t = e.target as HTMLElement | null
  if (t && ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName)) return
  e.preventDefault()
  const delta = e.key === 'ArrowUp' ? -1 : 1
  const next = i + delta
  if (next < 0 || next >= opForm.value.captureRules.length) return
  setActiveRule(next)
  void nextTick(() => rowEls[next]?.focus())
}

/**
 * 「＋正则」点开过的行（按 uid 记，不按下标 —— 下标会随删除漂移）。
 * 与 `r.regex` 分开：用户可能想**先看到**输入框再决定填不填，
 * 用 `r.regex = ' '` 那种占位 hack 会在保存时被 trim 掉、也会让「填了正则」
 * 的判据（`!!r.regex?.trim()`）说谎。
 */
const regexRevealed = ref<Set<number>>(new Set())
function revealRegex(uid: number) {
  regexRevealed.value = new Set(regexRevealed.value).add(uid)
}

/**
 * 正则输入框的显示条件：已有正则 / 用户点过「＋正则」/ 路径是 `$.body`
 * （纯文本正文 —— §4.7 裁决 A 案下纯文本正文最常要抠子串）。
 *
 * **不含**「是不是活动行」：活动行每次点一下就变，把它的显示条件挂上去会让
 * 输入框在点击的瞬间凭空出现/消失 —— 版式跳动比少一个输入框难受得多。
 * 「＋正则」是显式入口，已经够。
 */
function showRegex(i: number): boolean {
  const r = opForm.value.captureRules[i]
  if (!r) return false
  return !!r.regex?.trim() || regexRevealed.value.has(r.uid) || r.path === '$.body'
}

/**
 * 当前活动行的**框选模式**（规格 §5.1）。判据在 `utils/captureTargets.dragTarget`：
 *
 * - 活动行有 path（哪怕也有正则）→ `value`：正则跑在那个值上，框选限值内
 * - 活动行**没有** path、正则有值（或用户点过「＋正则」）→ `document`：
 *   正则跑在整段规范文本 `T` 上，框选任意范围（含跨行）
 * - 其余（新建的空行）→ `none`，组件里与 `value` 同义（沿用存量值内推导）
 *
 * **没有活动行时给 `value`**：那时点值会新建一行并填上路径，落进「整段」模式
 * 只会让「点一下就变成只填正则」变得难以预期。
 */
const dragKind = computed<DragTargetKind>(() => {
  const r = opForm.value.captureRules[activeRule.value]
  if (!r) return 'value'
  return dragTarget(r, { regexRevealed: regexRevealed.value.has(r.uid) }).kind
})
/**
 * 活动行的路径，**只**给跨行选区被拒时的提示用（`crossLineRefusal`）。
 *
 * 为什么必须有它：原文案是「请只在一个值内部拖选」—— 一条死路，用户只能反复
 * 重拖。带上路径 + 「清空路径就能跨行」才是出路。
 * 与 `dragKind` 同源（同一个活动行），不会两处指向不同的行。
 */
const dragPath = computed<string>(() => {
  const r = opForm.value.captureRules[activeRule.value]
  return r?.path ?? ''
})

/**
 * 「测试」能不能点：**不再看有没有试运行过**。
 *
 * 2026-10-10 用户原话「这里的测试应无需先试一试，点击测试的时候直接调用试一试就行了」——
 * 原来把 `lastResult === null` 当禁用条件，等于让用户先猜「我该去点上面那个 ▶」；
 * 而试运行就是测试的**前置步骤**，把它藏起来只会让人以为功能坏了。
 * 现在缺样例时 onTestRule 会自己跑一次，跑不出来才停。
 */
const canTest = computed(() => !props.readonly && !runDisabled.value)
/** 悬浮注释只说「干了什么」，不复述样例来源、也不给操作指引。 */
const testTip = computed(() => (props.readonly
  ? t('bankOp.testTipReadonly')
  : (runDisabled.value ? t('bankOp.testTipDisabled') : t('bankOp.testTip'))))
/** 正在为这一行代跑试运行的 uid：让图标按钮转圈（testState.loading 那时还没建）。 */
const autoRunUid = ref<number | null>(null)

interface RuleTestState {
  loading: boolean
  shown: boolean
  values: unknown[]
  error: string
  /**
   * 灰色出条文案，**只**给「测过了、零命中」用（2026-09-30 修缺陷 2）。
   *
   * 为什么不能塞进 `error`：那会让 0 命中显示成**红色「求值失败」**，而「有 path」
   * 那条分支的 0 命中显示**灰色「无命中」** —— 同一件事实、两种颜色，用户会以为
   * 「只填正则这条路坏了」。判据与两分支的接线在 `captureTargets.ruleTestNote`。
   */
  hint: string
  path: string
  regex: string
}
const testState = ref<Record<number, RuleTestState>>({})

/**
 * 样例代次。`clearRun` 自增（「这个样例及其一切结论作废」）。
 *
 * 为什么光清 testState 不够：求值是**在飞**的异步请求，它回来时会
 * `testState.value[uid] = {...}` 把条目**重新造出来** —— 那样「▶ 样例B」之后
 * 又凭空长出一块基于**样例A**的「命中 1 个」，比不清还坏。
 * 与 `runSeq` 同一道闸：序号对不上就整份丢弃。
 */
let testSeq = 0

/** 样例上限：与前端预览切片上限同数量级。后端 json.loads 全量解析，超大样例会拖垮它。 */
const SAMPLE_MAX = 1_000_000

/**
 * 只填正则的行在**预览那段规范文本 T** 上求值（本地，与后端
 * `apply_capture_regex_document` 同语义：finditer 全取、0 命中是空结果不是错误）。
 *
 * 为什么本地算而不发请求：`bank-jsonpath-test` 的 `path` 是必填（min_length=1），
 * 而这一行**没有** path；发过去只能报一个与用户无关的校验错。
 *
 * 为什么跑在 T 而不是界面上那段 2 空格缩进文本：跨行选区在缩进版上必然匹配不上
 * （少了前导空格），拿它当测试目标会把一条好正则说成坏的（规格 §3.2）。
 *
 * 截断时**直接拒绝**：预览只有前 200KB，规则将来匹配的是全文，
 * 在截断视图上求值给出的命中数是骗人的（规格 §3.5）。
 */
function evaluateOnDocument(regex: string): DerivedTestResult {
  if (runView.value.truncated) {
    return { ok: false, hits: 0, message: t('bankOp.testTruncated') }
  }
  const T = canonicalTextFromSource(runView.value.body)
  if (T === null) {
    return { ok: false, hits: 0, message: t('bankOp.testNotJson') }
  }
  const r = matchDocument(T, regex)
  if (!r.ok) return { ok: false, hits: 0, message: r.reason }
  if (!r.values.length) {
    // `zeroHit` 显式标出「测过了、零命中」：**不是**故障（2026-09-30 修缺陷 2）。
    // `ok` 仍是 false —— 应用闸必须继续关着，零命中的规则落库后每次捕获都是 null。
    return {
      ok: false, hits: 0, zeroHit: true, values: [],
      message: t('bankOp.testZeroHit'),
    }
  }
  return { ok: true, hits: r.values.length, message: t('bankOp.testHitDocument', { n: r.values.length }), values: r.values }
}

/**
 * 给 `PickableBodyBox` 的 note 条用的「测这条推导产物」（规格 §5.4 的闸）。
 *
 * 两种模式各跑各该跑的文本 —— **测试必须跑在规则将来会匹配的同一段文字上**，
 * 否则这道闸是假的：
 * - `document`：预览那段 T（本地，同 `evaluateOnDocument`）
 * - `value`：走**真后端**求值（与行内「测试」同一个接口、同一个 `$.body` 前缀分派），
 *   样例用本次试运行结果
 */
async function testDerived(req: DerivedTestRequest): Promise<DerivedTestResult> {
  if (req.scope === 'document') return evaluateOnDocument(req.regex)
  if (props.readonly) return { ok: false, hits: 0, message: t('bankOp.testTipReadonly') }
  const target = capturePathForPick(
    opForm.value.op_type === 'http_request' ? 'http_request' : 'db_query', req.kind, req.path,
  )
  if (!target.ok) return { ok: false, hits: 0, message: target.reason }
  if (lastResult.value === null) {
    return { ok: false, hits: 0, message: t('bankOp.testNeedRun') }
  }
  const sample = safeStringify(lastResult.value)
  if (sample.length > SAMPLE_MAX) {
    return { ok: false, hits: 0, message: t('bankOp.sampleTooLarge', { n: sample.length, max: SAMPLE_MAX }) }
  }
  try {
    const { data } = await testJsonPath(props.projectId, sample, target.path, req.regex)
    const values = data.values ?? []
    return {
      ok: values.length > 0,
      hits: values.length,
      // 零命中标 `zeroHit`：与「只填正则」那条同口径（2026-09-30 修缺陷 2）。
      // `ok:false` 依旧关着应用闸。
      zeroHit: values.length === 0,
      message: values.length ? t('bankOp.hitN', { n: values.length }) : t('bankOp.testZeroHit'),
      values,
    }
  } catch (e: any) {
    return { ok: false, hits: 0, message: errText(e, t('bankOp.evalFailed')) }
  }
}

async function onTestRule(i: number) {
  const r = opForm.value.captureRules[i]
  if (!r) return
  const path = (r.path || '').trim()
  // regex 先取快照：请求回来后界面要显示的是**发出去的那条**，
  // 期间用户改了输入框也不能让「测的是哪条」变得不可知
  const regex = (r.regex || '').trim()
  // 2026-09-30：`path` 可选（规格 §2.1），所以**两者都空**才提示，
  // 不再是「缺 path 就拒」—— 只填正则的行照样能测。
  if (!path && !regex) {
    ElMessage.warning(t('bankOp.needPathOrRegex'))
    return
  }
  const uid = r.uid
  // 缺样例就地代跑一次试运行（2026-10-10：不再要求用户先手工点 ▶）。
  // 跑不出来就地停：失败原因已经画在上面的结果预览里，不重复弹提示。
  if (lastResult.value === null) {
    autoRunUid.value = uid
    try {
      if (!await onRun()) return
    } finally {
      autoRunUid.value = null
    }
    // 代跑期间用户可能已经改了输入框/删了这一行：结论会挂到错的地方。
    // **不比对 testSeq**：代跑成功会走 applyPreview → clearRun → testSeq+1，
    // 那正是「样例换新、旧结论作废」的机制，不是「有人抢跑」。拿它当闸会让
    // 代跑那一发永远作废自己 —— 症状是「要点两下才出结果」。
    if (opForm.value.captureRules[i]?.uid !== uid) return
  }
  // 求值序号在代跑**之后**取：清样例的 clearRun 会 +1，在它之前取就等于
  // 自己把自己作废（2026-10-10 修「要点两下」）。
  const seq = testSeq
  // ---- 只填正则：本地在预览那段 T 上求值（不发给后端，见 evaluateOnDocument）----
  if (!path) {
    // 只填正则：本地在预览那段 T 上求值（不发给后端）
    const out = evaluateOnDocument(regex)
    const note = ruleTestNote(out)
    testState.value[uid] = {
      loading: false, shown: true, values: note.values, error: note.error,
      // 零命中时补一句「哪个字面量数据里根本没有」（D5）。这条正则是本地求值的、
      // 后端那条路压根没走，所以只能在前端补 —— 判据与后端同源
      // （captureTargets.literalInPattern）。允许误报，只追加不改 ok。
      hint: zeroHitDocHint(regex) || note.hint,
      path: '', regex,
    }
    return
  }
  const sample = safeStringify(lastResult.value)
  if (sample.length > SAMPLE_MAX) {
    // 「行数上限」是 db_query 独有的控件（`v-if="opForm.op_type === 'db_query'"`），
    // http_request 的表单里**根本没有它**，而超 1MB 恰恰是 http 响应的常态 ——
    // 对着不存在的输入框让人去调，比不说还糟。两条路各给各的出路。
    const how = opForm.value.op_type === 'db_query'
      ? t('bankOp.rowsAdjust')
      : t('bankOp.httpNoRowLimit')
    ElMessage.warning(t('bankOp.sampleTooLargeHow', { n: sample.length, max: SAMPLE_MAX, how }))
    return
  }
  const prev = testState.value[uid] || {
    loading: false, shown: false, values: [], error: '', hint: '', path: '', regex: '',
  }
  testState.value[uid] = { ...prev, loading: true, shown: true, path, regex }
  try {
    // regex 一并发出（后端 2026-09-29 已支持）：不发的后果是「测试通过」但
    // 真正捕获时正则不匹配 —— 比报错更坏，因为它让人相信了一条错规则
    const { data } = await testJsonPath(props.projectId, sample, path, regex)
    if (seq !== testSeq) return   // 样例已换（clearRun）：这份结论度量的是上一个样例
    // 走同一个 ruleTestNote：0 命中 → 灰色「无命中」，与只填正则那条同口径
    const note = ruleTestNote({
      ok: (data.values ?? []).length > 0,
      hits: (data.values ?? []).length,
      zeroHit: (data.values ?? []).length === 0,
      message: (data.values ?? []).length
        ? t('bankOp.hitN', { n: (data.values ?? []).length })
        : t('bankOp.testZeroHit'),
      values: data.values ?? [],
    })
    testState.value[uid] = {
      ...testState.value[uid],
      loading: false, shown: true, values: note.values, error: note.error, hint: note.hint,
    }
  } catch (e: any) {
    // 原来这里没有 catch：400 被静默吞成 unhandled rejection（结果不更新、无提示）
    if (seq !== testSeq) return
    testState.value[uid] = {
      ...testState.value[uid], loading: false,
      values: [], error: errText(e, t('bankOp.evalFailed')), hint: '',
    }
  }
}

function hideTest(uid: number) {
  const s = testState.value[uid]
  if (s) testState.value[uid] = { ...s, shown: false }
}

/**
 * 这一行的测试结论是否已**过期**（改了路径或正则就会）。
 *
 * 缺陷本体：note 条渲染的是 `testState[uid].regex` —— **上次测试时的快照**，
 * 而 testState 只在 clearRun（换试运行样例）时清空。改输入框不会让它失效，
 * 于是上一轮的绿色「命中 1 个」一直替**当前**这条从没测过的正则背书。
 * 判据在 `captureTargets.testNoteStale`（纯函数，可钉）。
 *
 * 过期**不清空**旧结论 —— 用户要看到「上次测出 1 个」这个事实。
 */
function isStaleTest(uid: number): boolean {
  const s = testState.value[uid]
  if (!s?.shown) return false
  const r = opForm.value.captureRules.find((x) => x.uid === uid)
  if (!r) return false
  return testNoteStale(
    { path: s.path, regex: s.regex },
    { path: (r.path || '').trim(), regex: (r.regex || '').trim() },
  )
}

/**
 * 零命中的补充提示：点名模式里数据中**根本不存在**的那个字面量（D5）。
 *
 * 用户实测踩到的坑：正则写成 `v([A-Za-z0-9]+¡)`，`¡` 是字面量、数据里没有，
 * 于是零命中 → 变量恒为 `null` 且**不报错**。运行期那条语义是存量契约、
 * 不许改，但这里正是用户发现自己写错的地方，补一句人话成本最低。
 *
 * 抽取是启发式、**允许误报**，所以只在零命中时追加一句，不改 ok、不关闸门。
 * 求值对象与 `evaluateOnDocument` 完全一致（同一段 T）—— 拿别的文本去对会
 * 得出与实际求值不符的结论，那比不提示更坏。
 */
function zeroHitDocHint(pattern: string): string {
  const T = canonicalTextFromSource(runView.value.body)
  if (T === null) return ''
  const lit = literalInPattern(pattern, T)
  if (!lit) return ''
  const shown = lit.length <= 20 ? lit : lit.slice(0, 20) + '…'
  return t('bankOp.literalAbsent', { lit: shown })
}

function testText(values: unknown[]): string {
  return safeStringify(values.length === 1 ? values[0] : values)
}

function safeStringify(v: unknown): string {
  try {
    return JSON.stringify(v, null, 2) ?? String(v)
  } catch {
    return String(v)
  }
}

/**
 * 点值回填 / 拖选回填（`pick` 与 `pick-range` 共用；后者多带 regex）。
 *
 * ### 承重一：路径分派判 `kind`，**不判 `typeof value`**
 * 规则本体在 `utils/opCaptureRules.capturePathForPick`（有断言钉着），这里只做编排：
 * 组件层无从知道自己挂 db 还是 http 侧，而 §4.7 裁决 http 预览只显示 body ——
 * 于是 http 的 json 叶子 path 是**相对 body** 的（`$.data.token`），
 * capture 却是相对整个 result（`{status,headers,body}`）求值的，
 * 真路径是 `$.body.data.token`。漏前缀 = 静默零命中（变量变 null，无任何报错）。
 *
 * ### 承重二：**判 `scope`，不判 `path` 空不空**（2026-09-30，规格 §5.2）
 * `kind:'text'` 的虚拟叶子 path 恒为 `$.body`，而只填正则的 payload path 恒为**空串**
 * —— 两者都不是「普通的非空路径」，判错任何一个都会静默写出一条错规则。
 * 只填正则的行**不经过** `capturePathForPick`：那条分派是给「预览里的一个值」的，
 * 而只填正则没有值、没有 path，正则的作用对象是整段规范正文。
 *
 * ### 承重三：只填正则的闸在这里**再判一次**
 * note 条的「应用」按钮已经 disabled，但那是 UI 层的门。这里是值真正写进
 * `capture_rules` 之前的最后一道，用的是**同一个判据函数**
 * （`captureTargets.applyGateOpen`）—— 将来谁把按钮的 disabled 改漏了，
 * 值也落不下去。
 */
function applyPick(d: PickDetail | PickRangeDetail) {
  if (props.readonly) return
  const isRange = 'regex' in d
  const documentScope = isRange && (d as PickRangeDetail).scope === 'document'
  if (documentScope) {
    const det = d as PickRangeDetail
    // 闸的**最后一道**：值真正写进 capture_rules 之前再判一次「测过且有命中」。
    // 判据与按钮同一个函数（captureTargets.applyGateOpen），命中数由 note 条那次
    // 测试回传 —— 将来谁把按钮的 disabled 改漏了，值也落不下去。
    if (!applyGateOpen({ tested: (det.testedHits ?? 0) > 0, ok: (det.testedHits ?? 0) > 0 })) {
      ElMessage.warning(t('bankOp.gateClosed'))
      return
    }
    let i = pickTargetRow(activeRule.value, opForm.value.captureRules.length)
    if (i < 0) i = addRule()
    const row = opForm.value.captureRules[i]
    // 只填正则：**path 保持空**。写一条非空 path 会让后端走 path+正则 分支，
    // 正则的作用对象从「整段规范正文」整个换成「那个值」，且多半匹配不上。
    row.path = ''
    row.regex = det.regex
    // 变量名给不出建议（没有路径可推末段）→ 留空让用户自己想一个，比塞一个
    // 叫 `regex` 的变量然后被校验打回要好。
    activeRule.value = i
    ElMessage.info(t('bankOp.backfilledRegexOnly'))
    return
  }
  const target = capturePathForPick(opForm.value.op_type === 'http_request' ? 'http_request' : 'db_query', d.kind, d.path)
  if (!target.ok) {
    ElMessage.warning(target.reason)
    return
  }
  const path = target.path
  // 没有活动行就新建一行（判据见 utils/opCaptureRules.pickTargetRow 的注释：
  // 「新建一行可逆、覆盖别人配好的规则不可逆」）。打开已有规则的操作时活动行
  // 就是 -1，此时点值**新建**而不是写进第 0 行。
  let i = pickTargetRow(activeRule.value, opForm.value.captureRules.length)
  if (i < 0) i = addRule()
  const r = opForm.value.captureRules[i]
  r.path = path
  if (isRange) r.regex = (d as PickRangeDetail).regex
  // 变量名：只在**空名**时给建议，已有名字绝不覆盖（用户永远能看到并改）
  if (!r.var?.trim()) {
    const s = suggestVarName(path)
    if (s) r.var = s
  }
  activeRule.value = i
  if (d.kind === 'text' && !isRange) {
    // 「整段正文」而不是「整行」：纯文本路径恒为 `$.body`（见
    // opCaptureRules.capturePathForPick 的 text 分支），点第 3 行拿到的仍是
    // **整个** $.body。说「整行」会让用户以为只回填了那一行，然后去核对
    // 正则命中范围时对不上——文案在描述一个并不存在的粒度。
    ElMessage.info(t('bankOp.backfilledBody'))
  }
}

// ---- AI 生成 SQL 面板：四态（规格 §4.6）----
//
//   关闭 / 新会话 / 上次记录 / 历史浏览。判定与解析全在 utils/aiSqlPanel（有断言），
//   本段只做编排 + 与表单的联动（写 SQL、加变量、触发试运行）。
//
//   三条承重前提（改这段前先读）：
//   1) **历史列只列当前操作**：`listAIConversations(project, 'sql', opForm.id)`。
//      新建操作还没有 id → 不传 op_id → 空列（宁可空，也不要把别的操作的会话挂上来）。
//   2) **回填只认 `run_ok`**：AI 修复失败的那一轮也带 SQL，写进编辑器就是一段
//      没验证过的东西。可回填轮次的判定在 `latestFillableTurn`。
//   3) **回填要重置会话 id**：不重置的话，下次点 ✦ 会续到刚回填的那个会话上，
//      而面板此刻显示的是「上一次记录」——两者对不上，追问会续错上下文。
const aiSqlVisible = ref(false)
const aiSqlIntent = ref('')
/** 正在看的会话 id（0 = 还没建会话 / 新窗口）。历史浏览时也非 0（浏览的就是它）。 */
const aiSqlConvId = ref(0)
/** 历史浏览态：只读，要接上得先点「继续编辑」 */
const aiSqlBrowsing = ref(false)
const aiSqlLoading = ref(false)
const aiClearingConv = ref(false)
/**
 * 本次打开弹窗以来**用到**的会话 id（可能不止一个：点过「新开窗口」）。
 * 保存操作时逐个补绑 op_id —— 后端只在**建会话**那一发落 op_id，而新建操作
 * 那时还没有 id，发不出去，会话就成了 op_id=NULL 的孤儿（面板永远查不到它）。
 */
const aiSessionConvIds = ref<number[]>([])
const aiStatusInfo = ref<CurrentAIConfig | null>(null)
// SQL 生成的 AI 源切换（与模板助手抽屉复用同一组件）
// `key` 必须与 AiSourceSelect 自己生成的 vkey 对齐：`${kind}:${bindingId ?? ''}`
// ⇒ default 是 `'default:'`（**带冒号**）。写成 `'default'` 时 `resolveSource()` 的
// 兜底分支会纠正它（所以功能没坏），但纠正发生在 sources 到位之后，那之前
// `value-key` 一个都匹配不上，默认项不高亮。
const aiSqlSource = ref<SourceValue>({ kind: 'default', key: 'default:' })
const aiSqlSources = ref<AISourceItem[]>([])
const aiSqlSourcesLoading = ref(false)

/** 当前操作的会话历史（按最近更新倒序）。 */
const aiConvs = ref<AIConversationBrief[]>([])
const aiConvsLoading = ref(false)
/**
 * 历史列的请求序号（与试运行那侧的 `runSeq` 同一道闸）。
 *
 * 没有它会踩到「先返回的请求把 loading 放下」：生成完成后的 `void loadAiConvs()`
 * 与用户手动重开面板的 `loadAiConvs()` 可以重叠，两发都改同一个 `aiConvsLoading`，
 * **先完成的 finally 把它置 false**，历史列就在第二发还在飞的时候渲染 ——
 * 显示的是上一次的结果（甚至空列表被读成「这个操作没有历史」）。
 * `aiConvs.value =` 同样是后写覆盖先写，所以两处都要判序号。
 */
let aiConvsSeq = 0

/**
 * AI 生成的请求序号（`onRun` 的 `runSeq` 在 AI 侧的对等物）。
 *
 * 面板整体归零时（`resetAiPanelState`：关弹窗重开、回填后收面板）自增，
 * 在飞的那一发回来时序号对不上 → 整份丢弃。补的是「比会话 id」判不住的漏网：
 * 新会话发起时 `conv` 恰为 0，归零后仍为 0，只比 id 的话响应会落进刚重开的空面板。
 */
let aiGenSeq = 0

/**
 * 「本次弹窗」代号（`aiSessionConvIds` 这份待绑名单的代次）：打开弹窗时随清空自增。
 *
 * 迟到响应也会走 `onGenerateSql` 的丢弃分支，而那条会话**不一定属于本次弹窗** ——
 * 上一条操作留在飞的请求，关掉弹窗、为别的操作重开之后才回来。
 * 无条件记进名单 = 保存新操作时把上一条操作的会话绑过去（用户在左列里看到
 * 别的操作的对话，删也不是自己那条）。所以记之前先对代号。
 */
let aiBindEpoch = 0

/**
 * 「这一代弹窗保存下来的操作编号」：键 = 代次（`aiBindEpoch`）。
 *
 * 为什么记这张表、而不是在迟到响应到达时读 `opForm.value.id`：`opForm.id` 答的是
 * 「**现在这个表单**是哪条操作」，这里要答的是「**这一代**保存时落成了哪条」。在代次闸
 * 之内两者今天必然相等（`onSaveOp` 的最后一句就是 `dialogVisible = false`，要改表单
 * 就得重开 ⇒ 代次就变了），但那是一条**可达性论证**而不是不变量：哪天加一条
 * 「保存不关弹窗」的路子，论证就断了，而这一格是那句承诺的唯一兑现手段。
 * 这张表在保存那一刻写一次、之后只读，谁也改不动它。
 *
 * **键必须是代次而不是单槽**：单槽只有一个格子，存的是「最近一次保存落成的编号」——
 * **上一代保存过、本代从没保存过**时它仍然是上一代那条，而本代草稿在飞的那一轮回来后
 * 三道判据全过（同代次、发起时没带编号、有编号可绑）⇒ 被绑到**上一条**操作名下，把这一条
 * 草稿的对话挂到别的操作的左列里。这正是「绑错比绑不上危险得多」那一类（漏绑只是这一轮
 * 列不出来，绑错不可自愈）。
 * 换个方向说：**「上一代在飞时保存了、关掉重开又保存了另一条」那种形状不需要这张表来救**
 * —— 先回来的那一发 `epoch !== curEpoch`，判据 2 在单槽与代次键下**都**挡住。
 *
 * 只在迟到响应回来时查；封顶 8 代，组件常驻挂载也不会涨。
 */
const aiSavedOpByEpoch = new Map<number, number>()
const AI_SAVED_OP_KEEP = 8

/**
 * 记下「这一代弹窗保存出了哪条操作」。
 *
 * **同一代只认第一次保存**：第二次要么是同一条的 PUT（改表单不换操作），要么是
 * 「重置表单 → 保存」建出来的**另一条**操作（草稿被清空后保存 = 新建）—— 而在飞的
 * 那一轮属于**前**一条。「重置后保存会把上一条操作的会话搬走」是既有的另一个口子
 * （待绑名单在重置时不清），这里**不把它扩大**到新路径上：新路径只按第一次保存绑。
 */
function rememberAiSavedOp(epoch: number, opId: number) {
  if (!Number.isInteger(opId) || opId <= 0 || aiSavedOpByEpoch.has(epoch)) return
  aiSavedOpByEpoch.set(epoch, opId)
  while (aiSavedOpByEpoch.size > AI_SAVED_OP_KEEP) {
    aiSavedOpByEpoch.delete(Math.min(...aiSavedOpByEpoch.keys()))
  }
}

const aiMsgsError = ref('')
/** 壳的实例：只为了「消息区滚到底」—— 容器搬进壳的模板后 ref 不在本组件手上，
 *  壳把滚法 expose 出来了（见 AiPanelShell.scrollToEnd）。 */
const aiShellRef = ref<InstanceType<typeof AiPanelShell> | null>(null)
/** el-input 的实例（只为「继续编辑」后聚焦；Element Plus 暴露 focus()） */
const aiInputRef = ref<{ focus?: () => void } | null>(null)

/** 本地拼的 user 消息没有后端 id，用它占位（runOk=false ⇒ 不会被当成可回填轮次）。 */
const EMPTY_TURN: SqlTurnView = {
  sql: '', explain: '', suggestions: [], runOk: false, error: '', attempts: 0,
}

/**
 * 消息流里的一条。
 *
 * `key` 是本地唯一键，不能拿后端 id 当 —— 本地拼的 user 消息压根没有 id
 * （后端 sql 会话目前只落 assistant 消息，见 onGenerateSql 里的注释）。
 */
interface AiTurn {
  key: string
  role: 'user' | 'assistant'
  raw: string
  turn: SqlTurnView
  /** 只有本轮刚生成的结果才有样例数据（历史消息里不存，也不编） */
  sampleRows: Record<string, unknown>[]
}
const aiTurns = ref<AiTurn[]>([])
/** 本地消息的 key 序号（本地拼的消息没有后端 id，见 AiTurn.key 的注释） */
let aiTurnSeq = 0

/** 轮数只数 assistant（用户那句不算「轮」）—— 与 utils 的 turnCount 同一口径。
 *  只给**打开的那条**会话显示（壳的 activeTurnCount）：列表接口不返回消息数，
 *  为此逐个拉 `/conversations/{id}/messages` 会在每次点 ✦ 时打出最多 50 个
 *  满屏消息的请求（见 2026-09-27 任务 9 报告的偏离项）。 */
const aiTurnCount = computed(() => turnCount(aiTurns.value))

/**
 * 归一化成壳认识的 `ShellMessage`（规格 §4.3，壳只认 `{key, role, userText?}`）。
 *
 * 壳的 user 行由它自己渲染（`.aip-user-text`），所以 `raw` 在这里映射成 `userText`；
 * assistant 行的内部内容走 `#assistant` 插槽，壳不碰我们的 `turn` / `sampleRows`。
 * 一一映射、同序同长 —— 模板里 `#assistant="{ index }"` 的序号即 `aiTurns` 的下标。
 */
const aiShellMessages = computed<ShellMessage[]>(() => aiTurns.value.map((m) => ({
  key: m.key,
  role: m.role,
  userText: m.raw,
})))

/** `#assistant` 插槽里按序号取回那一条（壳给的 `msg` 只有 `{key, role}`，没有业务字段）。 */
function aiTurnAt(i: number): AiTurn {
  return aiTurns.value[i]
}

/** 当前操作的 id：新建操作没有 id（历史列因此为空，回填也不会绑 op_id）。 */
const aiOpId = computed(() => {
  const id = opForm.value.id
  return typeof id === 'number' && id > 0 ? id : null
})

const aiMode = computed<AiPanelMode>(() => panelMode({
  visible: aiSqlVisible.value, convId: aiSqlConvId.value, browsing: aiSqlBrowsing.value,
}))

// 四态的标签与配色**在壳里**（AiPanelShell 的 MODE_LABEL / MODE_TAG，值与这里
// 原来那份逐字相同）。原来这两张表留在本组件是纯死代码：模板已经不再渲染状态 tag。
// `last` 刻意写「最近会话」而不是「上次记录」的理由随表一起搬进壳了 —— 面板有两种
// 进入 `last` 的方式：再点一次 ✦（确实是「上一次」），或**刚点发送**（这一秒之前
// 根本没有「上次」）。「上次记录」会让用户以为看到的是别人/上一轮的记录。

const aiDatasourceLabel = computed(() => {
  const id = opForm.value.datasource_id
  const ds = datasources.value.find((d) => d.id === id)
  return ds ? ds.name : (id ? t('bankOp.aiDatasourceFallback', { id }) : t('bankOp.aiNoDatasource'))
})
/** 头栏标题：会话标题（= 首条意图）；新会话没有会话，说清楚从哪开始。 */
const aiHeadTitle = computed(() => {
  if (aiMode.value === 'new') return t('bankOp.aiHeadNew', { ds: aiDatasourceLabel.value })
  return convTitle(aiConvs.value.find((c) => c.id === aiSqlConvId.value))
})
const aiHistoryHint = computed(() => {
  if (!aiOpId.value) return t('bankOp.aiHistoryNoId')
  return t('bankOp.aiHistoryOnlyCurrent', { ds: aiDatasourceLabel.value })
})
const aiEmptyHint = computed(() => {
  if (aiMode.value === 'browse') return t('bankOp.aiEmptyBrowse')
  if (aiMode.value === 'last') return t('bankOp.aiEmptyLast')
  return t('bankOp.aiEmptyNew')
})
const canSendAi = computed(() => !!aiSqlIntent.value.trim() && !!opForm.value.datasource_id)

/** 可回填的那一轮（最近一条 `run_ok=true`）。null = 两个回填按钮都置灰。 */
const aiFillable = computed(() => !!latestFillableTurn(aiTurns.value))
const aiBackfillTip = computed(() => (aiFillable.value
  ? t('bankOp.aiBackfillTip')
  : t('bankOp.aiBackfillUnavailable')))

async function openAiSql() {
  if (props.readonly || aiDisabled.value) return
  aiSqlVisible.value = true
  aiSqlBrowsing.value = false
  await Promise.all([loadStatusHint(), enterAiPanel()])
}

/**
 * 进面板（点 ✦）：拉该操作的历史，**有历史就自动展开最近一次会话**。
 *
 * 为什么自动展开：规格 §4.6 明写「再次点 ✦ 自动看到该操作的上一次执行记录」——
 * 这是本次改造的用户故事（生成错了要能接着追问），不是可选增强。
 */
async function enterAiPanel() {
  aiMsgsError.value = ''
  const convs = await loadAiConvs()
  if (!aiSqlVisible.value) return   // 期间被关掉了，响应丢弃
  const first = convs[0]
  if (!first) {
    aiSqlConvId.value = 0
    aiTurns.value = []
    return
  }
  await openAiConv(first.id, false)
}

/**
 * 拉历史（只列当前操作）。失败就空着，面板其余部分照常用。
 *
 * **没有 op_id 就不发请求**（新建操作）：不传 op_id 时后端返回的是**本项目全部**
 * sql 会话，直接列出来就等于把这个项目的 AI 历史整个搬到「新建操作」名下 ——
 * 规格 §4.6 要求「新建操作 op_id 为空 → 列表为空」。
 * 会话 id 存到组件 state 这条路兜底：保存后会补绑 op_id，那时才查得到。
 *
 * **序号闸**（`aiConvsSeq`）：两发可以重叠（生成完成后的后台刷新 vs 用户重开
 * 面板），只有最新那发才允许写 `aiConvs` 与放 `aiConvsLoading`。
 * 提前返回给调用方的**也是这份最新结果**，否则 `enterAiPanel` 会拿着上一轮
 * 的列表去 `openAiConv(convs[0].id)`，把面板展开到别人的会话上。
 */
async function loadAiConvs(): Promise<AIConversationBrief[]> {
  if (!props.projectId || !aiOpId.value) {
    // 作废在飞的那一发的回写（它回来时序号已对不上 ⇒ 不会替你放下 loading），
    // 所以这里**必须自己把转圈停掉**，否则切到新建操作后历史列永远卡在「载入历史…」
    aiConvsSeq += 1
    aiConvs.value = []
    aiConvsLoading.value = false
    return []
  }
  const seq = ++aiConvsSeq
  aiConvsLoading.value = true
  let out: AIConversationBrief[] = []
  try {
    const { data } = await listAIConversations(props.projectId, 'sql', aiOpId.value)
    out = sortConvsByRecency(data || [])
  } catch {
    out = []
  } finally {
    // 只有当前这一发才落 state 并放下 loading：被丢弃的旧请求不该把
    // 新请求的转圈停掉，也不该用它的结果覆盖更新的那份
    if (seq === aiConvsSeq) {
      aiConvs.value = out
      aiConvsLoading.value = false
    }
  }
  return seq === aiConvsSeq ? out : aiConvs.value
}

/**
 * 打开某个会话（点历史项 / 打开 ✦ 自动展开最近一次）。
 *
 * `browse=true` → 历史浏览（只读）；`browse=false` → 可继续追问。
 * 两者都**不动** `aiSqlIntent`：用户正在打的那句不能因为点了一下历史就没了。
 *
 * **生成在飞时整条拒绝**（模板里按钮也 `:disabled`，这里是第二道）：生成要几十秒，
 * 这期间点历史项会把 `aiSqlConvId` 换成另一个会话，而 `onGenerateSql` 回来时
 * 无条件 `aiSqlConvId = data.conversation_id` + 往 `aiSqlTurns` 里追加 ——
 * 那一刻 `aiSqlTurns` 装的是**别的会话**的消息流，于是 B 的对话下面挂上 A 的 SQL。
 * 与试运行那侧的 `runSeq` 是同一类闸，只是这里守卫的判据是「会话有没有被换掉」。
 */
async function openAiConv(id: number, browse = true) {
  if (!props.projectId || !id) return
  if (aiSqlLoading.value) return
  aiSqlConvId.value = id
  aiSqlBrowsing.value = browse
  aiMsgsError.value = ''
  aiTurns.value = []
  try {
    const { data } = await getAIConversationMessages(props.projectId, id)
    // 迟到的响应：期间已经切到别的会话/新窗口了，整份丢弃（否则会画到错的流上）
    if (aiSqlConvId.value !== id) return
    aiTurns.value = (data.messages || []).map((m, i) => ({
      key: `s${m.id}-${i}`,
      role: m.role === 'user' ? 'user' : 'assistant',
      raw: m.content || '',
      turn: parseSqlTurn(m.content, m.meta),
      sampleRows: [],
    }))
    await scrollAiStreamToEnd()
  } catch (e: any) {
    if (aiSqlConvId.value !== id) return
    aiMsgsError.value = errText(e, t('bankOp.aiReadFailed'))
  }
}

/** 「继续编辑」：从只读浏览接上同一个会话（不新建）。生成在飞时不动（模板已禁用）。 */
function onResumeAiConv() {
  if (aiSqlLoading.value) return
  aiSqlBrowsing.value = false
  void nextTick(() => aiInputRef.value?.focus?.())
}

/**
 * 「新开窗口」：**旧会话自动进历史**（不删除 —— 它已经落库了，面板只是不再续它），
 * 右边换成空白新会话。
 */
function onNewAiWindow() {
  // 生成在飞时不动（模板已禁用，这里是第二道，与 openAiConv / onResumeAiConv 同规格）：
  // 把 `aiSqlConvId` 归零会让在飞那一发的「会话有没有被换掉」判据失效 —— 新会话发起时
  // conv 恰为 0，响应回来时**判不出**换过，迟到的结果会落进这个刚开的空窗口。
  if (aiSqlLoading.value) return
  aiSqlConvId.value = 0
  aiSqlBrowsing.value = false
  aiTurns.value = []
  aiMsgsError.value = ''
  aiSqlIntent.value = ''
  // 历史列不动：它本来就是「这个操作的全部会话」，新窗口不是其中一条
}

/** 消息区滚到底。触发时机仍归本组件（响应回来、会话载入、报错后），
 *  滚动容器与「怎么滚」在壳里（AiPanelShell.scrollToEnd）。 */
async function scrollAiStreamToEnd() {
  await nextTick()
  aiShellRef.value?.scrollToEnd()
}

/**
 * 记下「这个会话是本弹窗里生成的」，保存时补绑 op_id 用。
 *
 * **只记生成的，不记浏览的**：浏览到的会话本来就出现在按 op_id 过滤后的列表里，
 * 说明它已经绑在这个操作上，再 PATCH 一次是白写。真正会漏绑的只有一种 ——
 * 新建操作时生成的会话（那时还没有 id，发不出 op_id）。
 *
 * **丢弃分支里「续用」的那一条也照记，不收窄入参**（2026-09-29 复审判为 nit，
 * 核过之后选择保持不动）：那一轮已经建好并落在库里，丢弃丢的只是它在面板里的位置。
 * 续用的会话恰好分两种，而**两种都得记** ——
 * (1) 早已绑在这个操作上的：PATCH 绑同一个 op 是幂等的（后端 `conv.op_id = payload.op_id`
 *     无条件赋值，绑同值即 no-op），多一次请求没有代价；
 * (2) 本次弹窗里建出、还没等到保存的孤儿：不记它就永远列不出来（漏绑是不可恢复的，
 *     多一次 PATCH 是可恢复的 —— 这类不对称才是这里保持保守的理由）。
 * 唯一会失败的模式是会话已被删（PATCH 404），而它不可达：面板内删除会同步把 id 从
 * 这份名单里摘掉、删操作是数据银行列表的另一个入口、生成在飞时又禁着删当前会话。
 */
function rememberAiConv(id: number) {
  if (id > 0 && !aiSessionConvIds.value.includes(id)) {
    aiSessionConvIds.value = [...aiSessionConvIds.value, id]
  }
}

async function loadAiSqlSources() {
  aiSqlSourcesLoading.value = true
  try {
    aiSqlSources.value = (await aiSources(props.projectId)).data.sources
  } catch {
    aiSqlSources.value = []
  } finally {
    aiSqlSourcesLoading.value = false
  }
}

async function loadStatusHint() {
  try {
    const { data } = await currentAIConfig(props.projectId)
    aiStatusInfo.value = data
  } catch {
    aiStatusInfo.value = null
  }
  await loadAiSqlSources()
}

/** ⌘/Ctrl + Enter 发送（规格 §4.6「继续编辑」）。Shift/Alt 留给换行与 IME，不抢。 */
function onAiIntentKeydown(e: KeyboardEvent) {
  if (e.key !== 'Enter' || !(e.metaKey || e.ctrlKey)) return
  if (e.shiftKey || e.altKey) return
  e.preventDefault()
  if (!canSendAi.value || aiSqlLoading.value) return
  void onGenerateSql()
}

async function onGenerateSql() {
  if (props.readonly) return
  if (meaninglessIntent(aiSqlIntent.value)) {
    ElMessage.warning(intentHint())
    return
  }
  if (!props.projectId || !opForm.value.datasource_id) {
    ElMessage.warning(t('bankOp.aiNeedDatasource'))
    return
  }
  if (aiSqlLoading.value) return
  const intent = aiSqlIntent.value.trim()
  // **发起时把会话钉住**：这一发的结果只属于它。生成期间面板上的历史项与
  // 「继续编辑」已被禁用，但 state 仍可能被别的路径换掉（resetAiPanelState /
  // 关闭弹窗再打开 / 未来新增的入口），回来时对不上就整份丢弃。
  //
  // 两道判据缺一不可：
  // - `conv !== aiSqlConvId.value`：会话被换成**另一个**（与 openAiConv 的守卫同源）
  // - `seq !== aiGenSeq`：面板被整体归零重开（`resetAiPanelState`）—— 这条
  //   判据专治「开始时 conv 恰为 0（新会话），归零后仍是 0」的漏网：只比 conv
  //   的话响应会落进一个刚重开的空面板，用户看到凭空冒出的一条 AI 消息。
  const conv = aiSqlConvId.value
  const seq = ++aiGenSeq
  // 待绑名单的代号（见 aiBindEpoch）：这一发的会话只配记进**本次弹窗**那份名单
  const epoch = aiBindEpoch
  // 发起时这个操作的编号：弹窗被换掉之后，靠它分辨「还是同一条操作」与「换了一条」
  const opIdAt = aiOpId.value
  aiMsgsError.value = ''
  // 先把我方那句钉进流里：生成 + 真实试运行要几十秒，界面上不能毫无动静。
  // 后端 sql 会话**目前不落 user 消息**（`sql_assist` 只调 `_append_messages`，
  // 没调 `_append_user_message`，那条路径只有模板助手有），不本地补一条的话
  // 面板里只看得到 AI 自说自话，追问时也不知道上一句问的是什么。
  aiTurns.value = [
    ...aiTurns.value,
    { key: `local-u${++aiTurnSeq}`, role: 'user', raw: intent, turn: EMPTY_TURN, sampleRows: [] },
  ]
  aiSqlLoading.value = true
  try {
    const { data } = await aiSqlAssist(props.projectId, {
      intent,
      datasource_id: Number(opForm.value.datasource_id),
      conversation_id: conv || undefined,
      // 新会话才带 op_id：后端只在**建会话**那一发落库，续用时那条会话的
      // op_id 已经定了（传了也不生效，白传反而让人以为会改）。
      op_id: conv ? undefined : (aiOpId.value ?? undefined),
      source: aiSqlSource.value.kind === 'default'
        ? undefined
        : { kind: aiSqlSource.value.kind, binding_id: aiSqlSource.value.binding_id ?? undefined },
    })
    // 迟到的响应：期间面板已经切到别的会话/新窗口了，整份丢弃。
    // 不丢弃的话 `aiSqlConvId = data.conversation_id` 会把用户正在看的会话顶掉，
    // 紧接着的 `aiTurns.value = [...aiSqlTurns.value, …]` 追加的却是**别的**会话
    // 的消息流 —— 用户会看到 B 的对话下面挂着 A 的 SQL 与解释。必须说一声，
    // 否则用户看到「点了没反应」，而这一轮其实已经落库了。
    if (seq !== aiGenSeq || conv !== aiSqlConvId.value) {
      // 历史仍要刷：这一轮**确实落库了**（后端已经建好会话、写好消息），
      // 不刷的话下面那句「还在历史里」是假的 —— 用户点开左列根本看不到它。
      void loadAiConvs()
      // 面板被换成了**另一条操作**（关掉弹窗、为别的操作重开之后这一发才回来）：那条会话
      // 不属于眼前这个操作 —— 记进它的补绑名单 = 保存新操作时把上一条操作的对话绑过去，
      // 而任何「去哪找它」的说法在这时都是句假话。不记、不提示。
      // 「还是同一条操作」（编号没变）是例外：那条会话本来就在这个操作名下，提示依然属实。
      const sameOp = opIdAt !== null && opIdAt === aiOpId.value
      if (epoch === aiBindEpoch || sameOp) {
        // **和成功路径一样要记**：丢弃只丢的是面板里的位置，内容还在库里。未保存的
        // 操作那时发不出 op_id（见上面 op_id 那行），会话成了 op_id=NULL 的孤儿，
        // 而历史列按 op_id 过滤 —— 唯一能把它捞回来的就是保存时的 bindAiSessionsToOp。
        // 漏了这一句的真实代价：「新开窗口」后发的那一轮（它建的是**新**会话）在飞时
        // 被重置表单/回填归零，那一轮就永远列不出来。
        rememberAiConv(data.conversation_id)
        // 提示语按「**发起时**这个操作有没有编号」分叉，判据是 `opIdAt` 而不是当前的
        // `aiOpId.value`：`op_id` 只在**建会话**那一发落库（后端 `if conv is None` 才写），
        // 而「会不会出现在左列」只由那一列 `op_id` 决定。拿当前编号判会在「在飞期间
        // 保存了操作」这一格上说假话：那一轮落库时还没有编号（`op_id=NULL` 的孤儿），
        // 左列按新编号过滤永远列不到它。判据推导与两档措辞见 `aiSqlPanel.ts` 的
        // `discardTurnHint`（那里有这条回归路径的完整时序）。
        ElMessage.warning(discardTurnHint(opIdAt))
        // ★这一档的承诺就靠下面这句兑现。**必须排在提示语之后**：绑定是个 await，
        // 放在前面的话绑定失败的那句告警会盖掉「已丢弃」提示，而后者才是用户此刻最需要
        // 知道的那一句（这一轮已经落库、只是没画到面板上）。判据见 lateBindAiConv。
        await lateBindAiConv(data.conversation_id, epoch, opIdAt)
      }
      return
    }
    aiSqlConvId.value = data.conversation_id
    aiSqlBrowsing.value = false
    rememberAiConv(data.conversation_id)
    aiTurns.value = [
      ...aiTurns.value,
      {
        key: `local-a${++aiTurnSeq}`,
        role: 'assistant',
        raw: '',
        turn: parseSqlTurn(JSON.stringify({
          sql: data.sql || '',
          explain: data.explain || '',
          capture_suggestions: data.capture_suggestions || [],
          run_ok: data.run_ok,
        }), { error: data.error || null, attempts: data.attempts }),
        sampleRows: data.sample_rows || [],
      },
    ]
    aiSqlIntent.value = ''
    await scrollAiStreamToEnd()
    void loadAiConvs()   // 不 await：刷新历史不该挡住用户看刚生成的结果
    // ★同一条补绑，**成功路径也要走**（判据不变，见 lateBindAiConv）。
    // 为什么这一格也需要：面板没有被归零时响应不会被丢弃，于是走的是这里 —— 但结局
    // 一模一样。那次飞行途中保存会**关掉弹窗**（`onSaveOp` 的最后一句），这一轮刚记进
    // 的会话在下一次打开时随待绑名单一起被清空，永久停在 `op_id=NULL`、界面上永远列
    // 不出来，而这一格**一句提示都没有**（面板关着，用户看不到这一轮画到哪儿去了）。
    // 放在最后：先让用户看到刚生成的结果（一个 PATCH 的往返不该挡住渲染）。
    await lateBindAiConv(data.conversation_id, epoch, opIdAt)
  } catch (e: any) {
    // 拦截器已弹过一次错误；这里再把**这一条**钉在流上方，下一句重试时能看到
    // 上一句问的是什么、为什么没成（不弹第二遍 toast）。
    // 会话已经换掉 / 面板被归零时同样丢弃：这条报错属于别的会话，不能钉到它的流上方。
    if (seq !== aiGenSeq || conv !== aiSqlConvId.value) return
    aiMsgsError.value = errText(e, t('bankOp.aiGenFailed'))
    await scrollAiStreamToEnd()
  } finally {
    aiSqlLoading.value = false
  }
}

/** 「清空对话」：删掉**当前会话**（含它的全部消息）。SQL、变量、试运行结果都不动。 */
async function onClearAiConversation() {
  const id = aiSqlConvId.value
  // `aiSqlLoading` 这道是第二道（模板已禁用）：生成在飞时删掉当前会话，删的正是
  // 还在往里写的那一条，而响应回来只会被丢弃 —— 用户白等一次，还丢了一段对话。
  if (props.readonly || !id || aiClearingConv.value || aiSqlLoading.value) return
  // **确认文案点名是哪一条**（「清空对话」四个字没说是哪个）：这是不可恢复的删除，
  // 而头栏标题可能被截到 50 字、或本来就是「（无标题会话）」，用户在确认框里
  // 必须能核对自己要删的是哪一条，而不是回头去数左列。
  const name = convTitle(aiConvs.value.find((c) => c.id === id))
  const ok = await confirmDialog(
    t('bankOp.aiClearConfirm', { name }),
    t('bankOp.aiClearTitle'),
    t('bankOp.aiClearOk'),
  )
  if (!ok) return
  aiClearingConv.value = true
  try {
    await deleteAIConversation(props.projectId, id)
    // 本地这份名单也要摘掉：否则保存时会去绑一个已经不存在的会话（PATCH 404）
    aiSessionConvIds.value = aiSessionConvIds.value.filter((x) => x !== id)
    aiSqlConvId.value = 0
    aiSqlBrowsing.value = false
    aiTurns.value = []
    await loadAiConvs()
    ElMessage.success(t('bankOp.aiCleared'))
  } catch (e: any) {
    ElMessage.error(errText(e, t('bankOp.aiClearFailed')))
  } finally {
    aiClearingConv.value = false
  }
}

/**
 * 回填 / 回填并试运行（规格 §4.6）。
 *
 * 顺序是承重的：**先确认覆盖 → 写 SQL → 加变量 → 最后才关面板跑试运行**。
 * 面板一关，用户就再也看不到「哪几条建议被跳过」这类提示了。
 */
async function onBackfillAiSql(alsoRun: boolean) {
  if (props.readonly) return
  const fill = latestFillableTurn(aiTurns.value)
  if (!fill) {
    ElMessage.warning(t('bankOp.aiBackfillNeedRun'))
    return
  }
  const cur = opForm.value.sql_text || ''
  if (needsOverwriteConfirm(cur, fill.sql)) {
    const ok = await confirmDialog(
      t('bankOp.aiOverwriteConfirm', { n: lineCount(cur) }),
      t('bankOp.aiOverwriteTitle'),
      t('bankOp.aiOverwriteOk'),
    )
    if (!ok) return
  }
  opForm.value.sql_text = fill.sql
  const plan = planCaptureMerge(opForm.value.captureRules, fill.suggestions)
  for (const r of plan.rows) {
    if (r.action === 'add') addRule({ var: r.var, path: r.path })
  }
  resetAiPanelState()
  aiSqlVisible.value = false
  const note = captureMergeNote(plan)
  if (plan.skipped > 0) {
    ElMessage.warning(t('bankOp.aiBackfilledWithSkips', { note }))
  } else if (plan.added > 0) {
    ElMessage.success(t('bankOp.aiBackfilledAdded', { note }))
  } else {
    ElMessage.success(t('bankOp.aiBackfilled'))
  }
  if (alsoRun) await runAfterBackfill()
}

/**
 * 回填并试运行：跑完关面板，**成功失败都给提示**。
 *
 * 判据读的是 onRun 留下的状态而不是它的返回值 —— onRun 是两跳 + 可取消的流程，
 * 改它的签名会碰到刚审过的两跳防重逻辑：
 * - runError 非空 → 失败（Code 卡里还有红条，这里再给一次 toast）
 * - hasPreview → 成功
 * - 两者都空 → 用户在参数采集那一步取消了（onRun 会 clearRun 后直接 return）
 */
async function runAfterBackfill() {
  await onRun()
  if (runError.value) {
    ElMessage.error(t('bankOp.aiBackfillRunFailed', { msg: runError.value }))
  } else if (hasPreview.value) {
    ElMessage.success(t('bankOp.aiBackfillRunOk'))
  } else {
    ElMessage.info(t('bankOp.aiBackfillRunCancelled'))
  }
}

/** 面板本地状态归零（回填后 / 重置表单 / 换操作共用，避免漏清某一个字段）。 */
function resetAiPanelState() {
  // 在飞的生成响应立刻作废（见 aiGenSeq）：面板都归零了，那条结果不再属于任何人
  aiGenSeq += 1
  aiSqlConvId.value = 0
  aiSqlBrowsing.value = false
  aiTurns.value = []
  aiMsgsError.value = ''
  aiSqlIntent.value = ''
}

/** 单条「应用」捕获建议：走同一套合并判据（同名跳过并提示，绝不加出第二行同名变量）。 */
function applyCaptureSuggestion(s: { var: string; path: string }) {
  if (props.readonly) return
  const plan = planCaptureMerge(opForm.value.captureRules, [s])
  const row = plan.rows[0]
  if (!row || row.action === 'invalid') {
    ElMessage.error(t('bankOp.varNameInvalid', { name: s.var }))
    return
  }
  if (row.action === 'conflict') {
    ElMessage.warning(t('bankOp.varNameConflict', { name: row.var }))
    return
  }
  addRule({ var: row.var, path: row.path })
  ElMessage.success(t('bankOp.varAdded', { name: row.var }))
}

/**
 * 现有两个「清空」里最重的一个：**重置表单**（SQL + 变量 + 预览 + 关面板）。
 * 库里已保存的操作**不受影响** —— 要删得去数据银行删操作，那是另一个入口。
 * 丢的是未保存的改动，所以必须二次确认。
 */
async function onResetForm() {
  if (props.readonly) return
  const isSaved = !!opForm.value.id
  const scope = t('bankOp.resetScope')
  const ok = await confirmDialog(
    isSaved
      ? t('bankOp.resetConfirmSaved', { scope })
      : t('bankOp.resetConfirmNew', { scope }),
    t('bankOp.resetTitle'),
    t('bankOp.resetOk'),
  )
  if (!ok) return
  // 重置同样要走未脱敏那一份：直接 fillForm(props.op) 会把 Header 打回掩码值，
  // 用户点一下「重置表单」就丢一遍密钥（与打开时的坑同源）。
  opForm.value = editRow.value ? fillForm(editRow.value)
    : props.op ? fillForm(props.op) : blankForm()
  syncFormatStateFromForm()
  clearRun()
  activeRule.value = -1
  regexRevealed.value = new Set()
  rowEls.length = 0
  resetAiPanelState()
  aiSqlVisible.value = false
  ElMessage.success(t('bankOp.resetDone'))
}

/** 统一确认框：返回 false = 用户取消（内部消化，避免 unhandled rejection）。 */
async function confirmDialog(message: string, title: string, okText: string): Promise<boolean> {
  try {
    await ElMessageBox.confirm(message, title, {
      type: 'warning', confirmButtonText: okText, cancelButtonText: t('common.action.cancel'),
    })
    return true
  } catch {
    return false
  }
}

function formatJson(v: unknown): string {
  try {
    return JSON.stringify(v, null, 2)
  } catch {
    return String(v)
  }
}

/** 捕获结果摘要（预览区下方）。取不到就空着，不编。 */
const captureEntries = computed<{ name: string; value: string }[]>(() => {
  const raw = runCapture.value || {}
  return Object.keys(raw).map((k) => {
    const v = raw[k]
    const s = typeof v === 'string' ? v : safeStringify(v)
    return { name: k, value: s.length > 60 ? `${s.slice(0, 60)}…` : s }
  })
})

/**
 * 每次打开都重置表单、AI 会话与试运行结果。
 * 组件是常驻挂载的（不用 v-if），不重置的话上一条操作的未保存改动、
 * 甚至它的 AI 会话 id 会漏到下一条上。
 * 放在脚本末尾：它要用到下面才声明的 resetAiPanelState / runSeq。
 */
watch(() => props.modelValue, async (open) => {
  if (!open) {
    detailEpoch += 1
    detailLoading.value = false
    return
  }
  // 编辑已有操作时**必须**按 id 拉一次未脱敏原文：props.op 来自列表行，而列表把
  // http_headers 的每个值掩码成 "***"（公开项目里任何登录用户都能读）。拿掩码值
  // 回填再保存 = 把用户所有密钥头静默写成 "***"（这个 bug 从 2026-08-29 躺到现在）。
  // 拉不到（无写权限 / 网络）仍回退列表行让弹窗打开，但保存会被禁用：
  // 列表行的这些字段是脱敏值，回填保存等于把 *** 写进库。
  let row: BankOperation | null = props.op ?? null
  const myDetailEpoch = ++detailEpoch
  detailLoadFailed.value = false
  detailLoading.value = !!row?.id && !props.readonly
  if (row?.id && !props.readonly) {
    try {
      const { data } = await getOperation(props.projectId, row.id)
      if (myDetailEpoch !== detailEpoch || !props.modelValue) return
      row = data
    } catch {
      if (myDetailEpoch !== detailEpoch || !props.modelValue) return
      // 列表行里的 http_url/http_body/sql_text 是掩码值，绝不能当原文回填保存：
      // 详情拉不到就禁用保存，否则用户改一个字段会把 "***" 静默写进库。
      detailLoadFailed.value = true
      ElMessage.warning(t('bankOp.detailLoadFailed'))
    } finally {
      // 迟到响应不能把新一次打开的 loading 关掉；代次相同才收尾。
      if (myDetailEpoch === detailEpoch) detailLoading.value = false
    }
  }
  editRow.value = row
  opForm.value = row ? fillForm(row) : blankForm()
  // 打开时把「已保存的规则」指纹对齐到刚加载的那一份，否则 onRunAndWrite 的
  // 脏检测会把「刚打开、什么都没改」误判成有未保存改动，用户一步没走就被拦下。
  savedRulesFingerprint.value = rulesFingerprint(opForm.value.captureRules)
  // 格式态（页签选中项/键值行/选中资产）必须从表单搬一遍。少了这一步，打开一条
  // form-data 操作会看到 raw·JSON 的空编辑器，而一保存就把五列写回成 raw/[]/[]/null
  // —— 配置被静默清空。Params 那一半侥幸不会丢（URL watcher 会补），格式五列没人补。
  syncFormatStateFromForm()
  // 面板整块归零（会话 id / 浏览态 / 消息流 / 输入框）+ 本次用过的会话名单
  resetAiPanelState()
  aiSessionConvIds.value = []
  // 名单换了一份，代号就得变：上一条操作留在飞的响应回来时（onGenerateSql 的丢弃
  // 分支）代号对不上 ⇒ 不会把它的会话记进这一份名单
  aiBindEpoch += 1
  // 同理作废在飞的历史列请求（见 aiConvsSeq）：上一条操作那一发回来时序号对不上，
  // 既不会把它的会话写进这次的左列，也不会替我们放下 loading —— 所以这里要自己放，
  // 否则面板跨代次还开着（aiSqlVisible 不归零）时，历史列永远卡在「载入历史…」
  aiConvsSeq += 1
  aiConvs.value = []
  aiConvsLoading.value = false
  clearRun()
  // 旧请求的响应一律作废（用户可能在上一次试运行的等待期里关了弹窗）
  runSeq += 1
  runLoading.value = false
  activeRule.value = -1
  regexRevealed.value = new Set()
  rowEls.length = 0
  try {
    previewCollapsed.value = localStorage.getItem(previewKey.value) === '1'
  } catch {
    previewCollapsed.value = false
  }
  if (props.projectId) {
    try {
      datasources.value = (await listDataSources(props.projectId)).data
    } catch {
      /* 拦截器已提示；下拉空着，用户自会知道 */
    }
  }
})

/**
 * 切类型时把**只属于上一类**的东西清掉。
 *
 * 不清的后果不是"多显示一行"，而是**看起来对、存下去错**：
 * - 上一次的试运行结果会挂到新类型的预览卡上（db 的 `{rows}` 画在 http 的
 *   响应正文位置），用户会照着一个不属于当前操作的结果填变量；
 * - `is_write=true` 会跟着 http 操作一起存进库。http 根本不执行写路径
 *   （`execute_operation` 的 http 分支不读 `is_write`），所以它是一条
 *   **永远无法在界面上关掉**的死状态（类型切到 http 后「允许写入」开关不显示），
 *   而用户以为它是生效的。
 *
 * 变量**不清**：变量是对「这次响应」的捕获规则，与操作类型无关
 * （http 的 `$.body.x` 换成 db 的 `$.rows[0].x` 一样是同一件事）。
 *
 * 「测试」结论**清**（在 clearRun 里）：它是对上一个样例的判断，样例都换了。
 */
watch(() => opForm.value.op_type, (type, old) => {
  if (type === old) return
  clearRun()
  if (type === 'http_request') opForm.value.is_write = false
})
</script>

<style scoped>
.db-hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.db-section-title {
  font-size: 13px;
  font-weight: 600;
  margin: 10px 0 6px;
  display: flex;
  align-items: center;
  gap: 8px;
}
.db-var-list {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.db-var-row {
  display: flex;
  gap: 6px;
  align-items: center;
}
.db-hint-alert {
  margin-bottom: 10px;
}
.db-sql-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 6px;
}

/* ---- 弹窗页脚（重置表单在左，保存/取消在右）---- */
.op-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.op-foot-right {
  display: flex;
  align-items: center;
  gap: 8px;
}

/* ---- AI 面板的**插槽内容**（#assistant / #composer / #footer）----
   壳自己那部分（两栏骨架、左历史列、消息行骨架、user 原文、空态与载入中提示）已随
   AiPanelShell 搬走，前缀由 `op-ai` 系改成壳的 `aip` 系（规格 §5.5）。留下的这几条
   只服务于插槽里的业务块：它们在**本组件的模板里**编译、带本组件的 scope id，所以留在
   本文件继续生效（规格 §5.1）。前缀一并从 `op-ai` 系改成 `db-ai` 系（跟着本组件其余
   弹窗内样式一个前缀，免得本文件残留一个「op 是 operation」而壳已不是 operation 专用
   的误导前缀；断言组 ④ 用 lacks 把「本文件零残留」钉住）。 */
.db-ai-msg-status {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 4px;
}
.db-ai-explain {
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-regular);
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
}
.db-ai-browse-tip {
  padding: 8px 0;
}
.db-ai-foot-hint {
  float: left;
  font-size: 12px;
  color: var(--el-text-color-secondary);
  line-height: 32px;
  max-width: 46%;
}

/* ---- Code 卡 ---- */
.op-code-card {
  width: 100%;
}
.cc-type {
  font-size: 12px;
  font-weight: 600;
  color: #9cdcfe;
}
.cc-sep {
  color: #6b6b6b;
  margin: 0 2px;
}
.cc-lines {
  font-size: 12px;
  color: #9ca3af;
}

/* 头部可点数值（超时 / 行数上限）：默认纯文本，点击原地换输入框。
   用 span + role=button 而不是 button —— 编辑态里要放一个原生 input，
   嵌进 button 点击会冒泡、且 input 在 button 里语义上不合法。 */
.cc-knob {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 1px 4px;
  border-radius: 4px;
  font-size: 12px;
  line-height: 18px;
  color: #9ca3af;
  cursor: pointer;
  transition: background-color 0.15s, color 0.15s;
}
.cc-knob b {
  font-weight: 600;
  color: #e8e8e8;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
.cc-knob:hover {
  background: rgba(255, 255, 255, 0.08);
  color: #d4d4d4;
}
/* 编辑态：光标变文本，且不再叠 hover 底色（会和输入框自身边框混在一起） */
.cc-knob.is-editing {
  cursor: text;
  background: transparent;
  color: #d4d4d4;
}
.cc-knob.is-readonly {
  cursor: default;
}
.cc-knob.is-readonly:hover {
  background: transparent;
  color: #9ca3af;
}
.cc-knob:focus-visible {
  outline: 2px solid #8a8a8a;
  outline-offset: 1px;
}

/* 行内编辑用的输入框。
   深色卡上不能用 Element Plus 默认白底（刺眼），也不要上下加减控件 —— 所以
   type 用 text 而不是 number：number 会带来浏览器原生 spinner。宽度按
   「5 位数（超时上限 30000）」定，右对齐便于扫读位数。 */
.cc-knob-input {
  width: 54px;
  padding: 0 4px;
  border: 1px solid #8a8a8a;
  border-radius: 3px;
  background: #1a1a1a;
  color: #e8e8e8;
  font-size: 12px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  line-height: 17px;
  text-align: right;
  outline: none;
  -moz-appearance: textfield;
}
.cc-knob-input:focus {
  border-color: #b0b0b0;
}
/* 兜底：万一将来有人改成 type=number，把原生 spinner 也去掉 */
.cc-knob-input::-webkit-outer-spin-button,
.cc-knob-input::-webkit-inner-spin-button {
  -webkit-appearance: none;
  margin: 0;
}
.cc-knob-unit {
  color: #9ca3af;
  font-size: 12px;
}
.cc-btn {
  color: #d4d4d4;
}

/*
 * 试运行按钮：深色卡上的中性主操作样式。
 *
 * 刻意不用 Element Plus 的 primary（蓝）——那一块蓝在 #1e1e1e 上格外跳；
 * 也不用 plain（浅蓝底 + 浅天蓝字，实测对比度仅 1.37:1，读不出来）。
 * 按需求也不要边框，于是只剩「更亮 + hover 才出底色」两条线索表达主次：
 *   常态  #ffffff vs #1e1e1e = 16.67:1；旁边 .cc-btn 是 #d4d4d4（11.25:1），
 *          亮度差一档，在一排图标里能看出主辅。
 *   hover 加一层 rgba(255,255,255,.12) 底 —— 辅助按钮 hover 只变色不换底，
 *          这个「手感」差异比单纯调亮更容易被注意到。
 *
 * border 写 transparent 而不是 0：el-button 默认 1px 边框，直接删会让本按钮
 * 比旁边的 link 按钮窄 2px，视觉上错位；transparent 占住盒子但不画线。
 */
.op-code-card :deep(.cc-run.el-button) {
  color: #ffffff;
  background: transparent;
  border: 1px solid transparent;
}
.op-code-card :deep(.cc-run.el-button:hover:not(.is-disabled)) {
  color: #ffffff;
  background: rgba(255, 255, 255, 0.12);
}
.op-code-card :deep(.cc-run.el-button:active:not(.is-disabled)) {
  background: rgba(255, 255, 255, 0.2);
}
.op-code-card :deep(.cc-run.el-button.is-disabled) {
  color: #6b6b6b;
  background: transparent;
}
.op-code-card :deep(.cc-run.el-button:focus-visible) {
  outline: 2px solid #8a8a8a;
  outline-offset: 1px;
}
/*
 * 「写入全局」按钮：比 ▶ 试运行低一档、比旁边的辅助按钮高一档。
 *
 * 为什么不套 .cc-run 那套（#ffffff + hover 出底）：它会把"写入全局"和"试运行"
 * 摆成同一级别，而这两个动作的代价差得远 —— ▶ 只是预览，这个会改项目级共享状态。
 * 也不套 .cc-btn 的纯 link（#d4d4d4）：本次改动的核心动作不该埋在辅助按钮里。
 *
 * 取中间一档 #f0f0f0 + hover 出底：读得出是"能点的实义按钮"，又不会抢 ▶ 的地位。
 */
.op-code-card :deep(.cc-run-write.el-button) {
  color: #f0f0f0;
  background: transparent;
  border: 1px solid transparent;
}
.op-code-card :deep(.cc-run-write.el-button:hover:not(.is-disabled)) {
  color: #ffffff;
  background: rgba(255, 255, 255, 0.1);
}
.op-code-card :deep(.cc-run-write.el-button.is-disabled) {
  color: #6b6b6b;
  background: transparent;
}
.cc-dim {
  font-size: 12px;
  color: #9ca3af;
}
.cc-link {
  background: none;
  border: 0;
  padding: 0;
  font-size: 12px;
  color: var(--el-color-primary);
  cursor: pointer;
}
.cc-link:hover { text-decoration: underline; }
.cc-err {
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--el-color-danger);
}
.cc-err-alert {
  margin-top: 6px;
}
.cc-preview-status {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0 0 6px;
}
.cc-capture {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-top: 6px;
}
/* ===== 深色卡内的原生控件（把 EP 请出去）=====
   为什么不接着用 el-radio-button / el-select / el-input：它们的底色与描边走 EP
   自己的变量和规则，在 #1e1e1e 上要靠一路覆盖才能变深；只要哪一环没生效（特异性、
   规则顺序、变量作用域，任一环不对），退回的就是一块白。用户连着五轮反馈白块，
   根因全在这一类博弈上。原生控件 + 自己的类，样式 100% 由这里决定。 */
.op-native-sel, .op-native-input {
  background: #262626;
  border: 1px solid #3e3e3e;
  border-radius: 6px;
  color: #d4d4d4;
  font: inherit;
  font-size: 12.5px;
  padding: 5px 8px;
  min-width: 0;
  box-sizing: border-box;
}
.op-native-sel { cursor: pointer; }
.op-native-input::placeholder { color: #7a7a7a; }
.op-native-sel:disabled, .op-native-input:disabled {
  background: #232323; color: #8a8a8a; cursor: default;
}
.op-native-sel:hover:not(:disabled), .op-native-input:hover:not(:disabled) { border-color: #4a4a4a; }
.op-native-sel:focus-visible, .op-native-input:focus-visible {
  outline: none; border-color: var(--mp-color-primary, #2563eb);
}
/* 原生 select 的箭头在深色下几乎看不见，自己画一个 */
.op-native-sel {
  appearance: none; -webkit-appearance: none;
  background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='10' height='6' viewBox='0 0 10 6'%3E%3Cpath d='M1 1l4 4 4-4' fill='none' stroke='%239ca3af' stroke-width='1.5' stroke-linecap='round'/%3E%3C/svg%3E");
  background-repeat: no-repeat;
  background-position: right 8px center;
  padding-right: 24px;
}

/* ---- 接口请求：第一行（方法 + URL + 试运行）（0047）---- */
/* 一行里塞四样，靠 flex + min-width:0 让 URL 输入框吃掉剩余宽度；
   窄屏时整行换行（flex-wrap），不会把 URL 压成一条缝。 */
.op-req-row {
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  /* 与 .op-fmt-row 同一条理由：喂 EP 的变量而不是压它的规则。
     input/select 的底色走 var(--el-input-bg-color, var(--el-fill-color-blank)。 */
  --el-fill-color-blank: #262626;
  --el-input-bg-color: #262626;
  --el-input-border-color: #3e3e3e;
  --el-input-text-color: #d4d4d4;
  --el-input-placeholder-color: #7a7a7a;
}
.op-req-row .op-method { flex: 0 0 auto; width: 104px; }
.op-req-row .op-run { flex: 0 0 auto; }

/* ---- 接口请求：URL 单行输入（0047）---- */
/* 深色与 .op-code-input 同源（#262626/#3e3e3e/8px 圆角/等宽），但**不复用那个全局类**：
   page-style.test.mts 钉死全仓恰有 2 个文件用 class="op-code-input"，多一个使用点就红。 */
/* URL 输入框要铺满剩余宽度。原生 input 默认按 size 属性撑宽（约 20 字符），
   **不会**自动撑满容器 —— EP 的 el-input 是靠内部那条 width:100% 做到的，
   换成原生控件后这条得自己写，否则就是「输入框只占一半、右边空一大块」。
   select 不铺满（方法/子类型按内容宽即可），所以只给 input。 */
.op-url-field { position: relative; flex: 1 1 auto; min-width: 140px; }
.op-url-field > .op-native-input { width: 100%; }
.op-url-field :deep(.op-url-input .el-input__wrapper) {
  background: #262626; border: 1px solid #3e3e3e; border-radius: 8px;
  box-shadow: none; padding: 1px 66px 1px 10px;
}
.op-url-field :deep(.op-url-input .el-input__inner) {
  color: #d4d4d4; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px; height: 30px;
}
.op-url-field :deep(.op-url-input .el-input__inner::placeholder) { color: #7a7a7a; }
.op-url-acts { position: absolute; right: 6px; top: 50%; transform: translateY(-50%); display: flex; gap: 2px; }

/* ---- 接口请求：页签条（0047）---- */
/* 落在卡片自己的分隔线上：页签底边贴住 code-card__header 的 border-bottom，
   所以用 align-items:flex-end + 负 bottom 把蓝色指示条压到那条线上。 */
.op-tabs { display: flex; align-items: flex-end; gap: 2px; min-width: 0; }
.op-tab {
  position: relative; border: 0; background: none; cursor: pointer; font: inherit;
  font-size: 12.5px; font-weight: 600; color: #9ca3af; padding: 6px 10px 8px;
  border-radius: 6px 6px 0 0; display: inline-flex; align-items: center; gap: 6px;
  white-space: nowrap;
}
.op-tab:hover { color: #ececec; background: rgba(255, 255, 255, 0.06); }
.op-tab.is-on { color: #9cdcfe; }
.op-tab.is-on::after {
  content: ''; position: absolute; left: 10px; right: 10px; bottom: -11px;
  height: 2px; border-radius: 2px; background: #9cdcfe;
}
.op-tab-n {
  font-size: 11px; font-weight: 600; color: #9ca3af; background: #2a2a2a;
  border: 1px solid #3a3a3a; border-radius: 999px; padding: 0 6px; line-height: 15px;
  font-variant-numeric: tabular-nums;
}
.op-tab.is-on .op-tab-n { color: #9cdcfe; border-color: #3f5a6b; background: #22323d; }
/* 「已设置正文」的蓝点：扫一眼就知道哪个请求带 body */
.op-tab-dot { width: 5px; height: 5px; border-radius: 50%; background: #9cdcfe; display: inline-block; }

/* ---- 接口请求：Body 格式行（0047）---- */
.op-fmt-row {
  display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 8px;
  /* ★喂 EP 自己的变量，而不是去压它的规则。
     EP 的radio 规则是 `background:var(--el-button-bg-color,var(--el-fill-color-blank))`
     （白底）。把变量在本容器上设成深色，**EP 那条规则生效出来也是深的** —— 不依赖
    特异性谁赢、不依赖 !important、也不依赖规则在样式表里的先后。之前只写
     :deep() 覆盖，用户在真实浏览器里看到的一直是白块，这条路才是不依赖运气的那条。 */
  --el-button-bg-color: #262626;
  --el-button-text-color: #9ca3af;
  --el-button-border-color: #3e3e3e;
  /* 边框同理：EP 那条 border 用的是 var(--el-border-color)（浅灰 #e2e8f0）。
     只在本容器内改，不影响别处。 */
  --el-border-color: #3e3e3e;
  /* 本行的 JSON 子类型下拉同样吃这几个 */
  --el-fill-color-blank: #262626;
  --el-input-border-color: #3e3e3e;
}
.op-fmt-raw { width: 96px; }

/* ===== 深色面上的 Element Plus 控件 =====
   EP 的 radio-button / select 默认是**白底**（--el-fill-color-blank / __wrapper），
   放在 #1e1e1e 的代码卡上就是一块块白。按卡片自己的配色重画：底 #262626、
   边 #3e3e3e、字 #9ca3af，选中态用卡内一贯的 #9cdcfe（页签条、类型标识、
   预览折叠条都是它）。**不引入新色相**——整张卡只有蓝灰两色，加第三种就花了。
   边框用 border 而不是 EP 的 box-shadow：那层 shadow 是白底设计，留着会在深色面
   上描出一道灰边。 */

/* 输入框（URL）：wrapper 类是 el-input__wrapper */
.op-req-row :deep(.el-input__wrapper.el-input__wrapper),
.op-fmt-row :deep(.el-input__wrapper.el-input__wrapper) {
  background: #262626;
  /* !important：EP 那条 .el-input__wrapper{box-shadow:0 0 0 1px …} 实测赢过普通
     特异性覆盖，浅色 1px 内描边留在深色面上就是一道亮边（用户说的「白块」感）。 */
  box-shadow: none !important;
  border: 1px solid #3e3e3e;
  border-radius: 6px;
  padding: 1px 10px;
}
.op-req-row :deep(.el-input__inner),
.op-fmt-row :deep(.el-input__inner) { color: #d4d4d4; }
.op-req-row :deep(.el-input__inner::placeholder),
.op-fmt-row :deep(.el-input__inner::placeholder) { color: #7a7a7a; }
.op-req-row :deep(.el-input__wrapper:hover),
.op-fmt-row :deep(.el-input__wrapper:hover) { border-color: #4a4a4a; }
.op-req-row :deep(.el-input__wrapper.is-focus),
.op-fmt-row :deep(.el-input__wrapper.is-focus) { border-color: var(--mp-color-primary, #2563eb); }

/* 下拉选择器（方法 / raw 子类型）：EP 2.9 起 wrapper 类是 **el-select__wrapper**，
   不是 el-input__wrapper —— 写错一个字整块规则静默不生效（这次踩过）。 */
.op-req-row :deep(.el-select__wrapper.el-select__wrapper),
.op-fmt-row :deep(.el-select__wrapper.el-select__wrapper) {
  background: #262626;
  box-shadow: none !important;
  border: 1px solid #3e3e3e;
  border-radius: 6px;
  padding: 4px 10px;
  min-height: 28px;
}
.op-req-row :deep(.el-select__placeholder),
.op-fmt-row :deep(.el-select__placeholder),
.op-req-row :deep(.el-select__selected-item),
.op-fmt-row :deep(.el-select__selected-item) { color: #d4d4d4; font-size: 12.5px; line-height: 20px; }
.op-req-row :deep(.el-select__icon),
.op-fmt-row :deep(.el-select__icon) { color: #9ca3af; }
.op-req-row :deep(.el-select__wrapper:hover),
.op-fmt-row :deep(.el-select__wrapper:hover) { border-color: #4a4a4a; }
.op-req-row :deep(.el-select__wrapper.is-focused),
.op-fmt-row :deep(.el-select__wrapper.is-focused) { border-color: var(--mp-color-primary, #2563eb); }

/* 格式单选：一组连体的原生按钮（不再是 el-radio-button）。选中态用卡内一贯的
   #9cdcfe（页签条、类型标识都是它），不引入新色相。 */
.op-fmt-group { display: inline-flex; }
.op-fmt-btn {
  background: #262626; border: 1px solid #3e3e3e; color: #9ca3af;
  font: inherit; font-size: 12px; padding: 5px 12px; cursor: pointer;
  margin-left: -1px; white-space: nowrap;
}
.op-fmt-btn:first-child { border-radius: 6px 0 0 6px; margin-left: 0; }
.op-fmt-btn:last-child { border-radius: 0 6px 6px 0; }
.op-fmt-btn:hover:not(:disabled) { color: #d4d4d4; background: #2d2d2d; }
/* 选中态**不改字重**：改字重会让按钮变宽（实测 +7px），整组宽度跟着跳。 */
.op-fmt-btn.is-on {
  background: #22323d; border-color: #3f5a6b; color: #9cdcfe;
  position: relative; z-index: 1;
}
.op-fmt-btn:disabled { color: #6b6b6b; cursor: default; }
.op-fmt-btn:focus-visible { outline: 2px solid var(--mp-color-primary, #2563eb); outline-offset: 1px; z-index: 2; }
.op-pane-note {
  font-size: 12px; color: #9ca3af; background: rgba(255, 255, 255, 0.04);
  border: 1px solid #3e3e3e; border-radius: 6px; padding: 6px 9px; margin-top: 8px;
}
.op-pane-note.ok { color: #a7d7b5; border-color: rgba(22, 163, 74, 0.3); background: rgba(22, 163, 74, 0.08); }
.op-pane-note.warn { color: #e0c48c; border-color: rgba(245, 158, 11, 0.3); background: rgba(245, 158, 11, 0.08); }
.op-pane-note code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 11.5px; }
.op-pane-note b { color: #d4d4d4; }

.op-action-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-left: 12px;
}
/* 深色壳里的编辑器（`.op-code-input`：深色卡 #1e1e1e 同底 + 1px 边框）已抽到
   styles/theme.css 的全局定义（2026-10-10）—— 全局变量页的「放大查看」弹窗要复用
   同一套暗色代码框，放在本组件 scoped 里的话那边拿不到，只能重抄，而重抄的那份
   迟早会漂。本地副本已删，这里只留它自己那份高度。 */
.op-expand-input {
  min-height: 60vh;
}

/* ---- 变量表 ---- */
.op-vars {
  width: 100%;
  /* 现在它是 .el-form-item__content(display:flex) 的 flex item 了。flex item 的
     min-width:auto 会取 min-content，而这张表里有 108px + 104px 两个固定列加五个
     输入框，min-content 比可用宽还大 —— 不钉 min-width:0，窄窗口下这一项会把
     弹窗撑出横向滚动条。 */
  min-width: 0;
}
.op-add-var {
  margin-left: auto;
}
.op-var-table {
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
  overflow: hidden;
}
.op-var-head,
.op-var-row {
  display: grid;
  /* 5 列 = 变量名 | 全局 | 路径 | 正则 | 操作。原先有第 4 档 108px 给「填到…」
     下拉，该列已于 2026-09-30 移除；2026-10-12 在变量名右侧插入「全局」复选框
     （52px：一个 checkbox 加左右留白，不抢路径的宽度）。
     表头与行的档数必须与模板里的 cell 数一致，否则「操作」列会被挤进正则列
     （多出来的档在 grid 里自动生成）。 */
  grid-template-columns: 1.1fr 52px 1.4fr 1.3fr 104px;
  align-items: center;
  gap: 6px;
  padding: 5px 8px;
}
.op-var-head {
  background: var(--el-fill-color-light);
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.op-var-row {
  border-top: 1px solid var(--el-border-color-lighter);
  cursor: pointer;
}
.op-var-row:focus-visible {
  outline: 2px solid var(--mp-color-primary, #2563eb);
  outline-offset: -2px;
}
.op-var-row.is-active {
  border-left: 3px solid var(--mp-color-primary, #2563eb);
  /* 这条 3px 左边框要从内容宽里扣掉：行和表头的 border-box 一样宽，但活动行
     少了 3px 给轨道，于是前三个 fr 列各窄约 1px，表头「变量名/路径/正则」的
     文字和它下面的输入框差 2px 上下，对不齐（后两个固定列不动，所以只有前三列
     看得见）。把 padding 从 8px 收到 5px，让 border(3) + padding(5) = 表头的
     padding(8) + border(0)：内容起点回到 307，可用宽也回到和表头一样。
     非活动行没有这条边框，padding 本来就是 8px —— 两边都落在 8 上，才都对得上。 */
  padding-left: 5px;
  background: var(--el-color-primary-light-9);
}
.op-var-cell {
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 4px;
}
.op-var-name {
  position: relative;
}
/* 「全局」列（2026-10-12）：复选框本身只有 ~14px，52px 档里居中即可。
   justify-content 用 center 而不是 flex-start —— 贴左会与变量名的 caret 视觉
   连成一片，分不出"这格是另一列"。 */
.op-var-global {
  /* 两条各管一面，别合并：
     - 行内 cell 是 `.op-var-cell { display:flex }`（flex 容器）→ justify-content
     - 表头那个 span 是 **grid item**，justify-content 对它无效 → justify-self
   只写前一条的症状是表头「全局」两字贴 52px 轨道左沿、下方复选框居中，
   肉眼可见错位（审计实测）。 */
  justify-content: center;
  justify-self: center;
}
.op-var-caret {
  color: var(--mp-color-primary, #2563eb);
  font-size: 10px;
  flex: none;
}
/* 「全局」列的静态说明。刻意用 .db-hint-alert 那套警示色而不是普通 hint 灰：
   这行讲的是"为什么我配了却没生效"，看不见它的代价是用户反复试错。 */
.op-var-global-hint {
  margin: 0 0 6px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-secondary);
}
.op-var-global-hint .hint-lead {
  font-weight: 600;
  color: var(--el-text-color-regular);
}
.op-var-global-hint code {
  padding: 0 3px;
  border-radius: 3px;
  background: var(--el-fill-color-light);
  font-family: var(--el-font-family-mono, monospace);
}
.op-var-regex.is-empty {
  justify-content: center;
}
.op-var-ops {
  justify-content: flex-end;
}
.op-var-empty {
  margin: 6px 0 0;
}
.op-var-test {
  grid-column: 1 / -1;
  margin-top: 6px;
}
.op-var-test-head {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0 0 4px;
}
/* 0 命中的出路说明（2026-09-30 修缺陷 2）。刻意不套红框：它是「没匹配上」这个
   **结果**的说明，不是「求值失败」这个**故障**。 */
.op-var-test-hint {
  margin: 0;
}
</style>
