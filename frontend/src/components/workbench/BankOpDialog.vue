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
-->
<template>
  <el-dialog
    v-model="dialogVisible"
    :title="opForm.id ? '编辑操作' : '新建操作'"
    width="min(920px, 94vw)"
    append-to-body
    :close-on-click-modal="false"
  >
    <el-form :model="opForm" label-width="90px" size="small">
      <el-form-item label="名称" required>
        <el-input v-model="opForm.name" maxlength="100" :disabled="readonly" />
      </el-form-item>
      <el-form-item label="类型" required>
        <el-radio-group v-model="opForm.op_type" :disabled="!!opForm.id || readonly">
          <el-radio-button value="db_query">数据库查询</el-radio-button>
          <el-radio-button value="http_request">接口请求</el-radio-button>
        </el-radio-group>
      </el-form-item>

      <template v-if="opForm.op_type === 'db_query'">
        <el-form-item label="数据源" required>
          <el-select v-model="opForm.datasource_id" :disabled="readonly" placeholder="选择项目数据源（项目设置 → 数据源）">
            <el-option v-for="d in datasources" :key="d.id" :value="d.id"
              :label="`${d.name}（${d.host}:${d.port}/${d.database_name}）`" />
          </el-select>
        </el-form-item>

        <!-- SQL Code 卡：头栏（左 类型标识·行数 / 右 ✎⧉⛶ ▶ ✦）→ 编辑器 → 预览 -->
        <el-form-item :label="opForm.is_write ? 'SQL（写入）' : 'SQL（只读）'" required>
          <code-template-card
            class="op-code-card"
            :preview-collapsed="previewCollapsed"
            @toggle-preview="togglePreviewCollapsed"
          >
            <template #format>
              <span class="cc-type">SQL</span>
              <span class="cc-sep">·</span>
              <span class="cc-lines">{{ lineCount(opForm.sql_text) }} 行</span>
              <el-tag v-if="opForm.is_write" size="small" type="danger" effect="dark">写入</el-tag>
            </template>
            <template #actions>
              <el-tooltip content="格式化：关键字大写 + 按括号缩进" placement="top">
                <el-button size="small" link class="cc-btn" :loading="formatting === 'sql'" :disabled="readonly" @click="onFormat('sql')">
                  <el-icon><brush /></el-icon>
                </el-button>
              </el-tooltip>
              <el-tooltip content="复制 SQL" placement="top">
                <el-button size="small" link class="cc-btn" @click="onCopy(opForm.sql_text, 'SQL')">
                  <el-icon><document-copy /></el-icon>
                </el-button>
              </el-tooltip>
              <el-tooltip content="放大编辑" placement="top">
                <el-button size="small" link class="cc-btn" :disabled="readonly" @click="expandField = 'sql'">
                  <el-icon><full-screen /></el-icon>
                </el-button>
              </el-tooltip>
              <span class="cc-sep" />
              <el-tooltip :content="runTip" placement="top">
                <!-- span 包一层：disabled 的按钮不派发 mouseenter，tooltip 会失灵 -->
                <span>
                  <el-button
                    size="small" type="primary" plain class="cc-btn cc-run"
                    :loading="runLoading" :disabled="readonly || runDisabled" @click="onRun"
                  >
                    <el-icon><video-play /></el-icon>试运行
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
              <span class="cc-sep" />
              <!-- 清除入口不能藏进折叠区，理由见 Body 卡同名注释 -->
              <button v-if="hasPreview" type="button" class="cc-link" @click="clearRun">清空试运行</button>
            </template>
            <template #editor>
              <textarea
                v-model="opForm.sql_text" class="op-code-input" rows="6" spellcheck="false"
                :readonly="readonly"
                :placeholder="opForm.is_write
                  ? '单条 INSERT / UPDATE / DELETE，例如：\nUPDATE users SET status = 1 WHERE id = 1'
                  : '仅允许 SELECT 语句，例如：\nSELECT id, name FROM users WHERE status = 1'"
              />
              <p v-if="formatErr?.field === 'sql'" class="cc-err">{{ formatErr.msg }}</p>
            </template>
            <template v-if="hasPreview" #preview>
              <p class="cc-preview-status">
                <el-tag v-if="runError" size="small" type="danger">失败</el-tag>
                <el-tag v-else size="small" type="success">{{ runView.status }}</el-tag>
                <span v-if="runElapsed" class="cc-dim">{{ runElapsed }} ms</span>
              </p>
              <el-alert v-if="runError" type="error" :closable="false" :title="runError" class="cc-err-alert" />
              <template v-else>
                <pickable-body-box
                  :text="runView.body" :format="runView.kind"
                  :truncated="runView.truncated"
                  :pickable="!readonly"
                  max-height="320px"
                  empty-text="（结果为空）"
                  @pick="applyPick" @pick-range="applyPick"
                />
                <div v-if="captureEntries.length" class="cc-capture">
                  <span class="cc-dim">捕获：</span>
                  <el-tag v-for="c in captureEntries" :key="c.name" size="small" type="info">
                    {{ c.name }} = {{ c.value }}
                  </el-tag>
                </div>
              </template>
            </template>
          </code-template-card>
        </el-form-item>

        <el-form-item label="允许写入">
          <el-switch v-model="opForm.is_write" :disabled="readonly" />
          <span class="db-hint">仅允许单条写 SQL，仅自建源；试运行会先给行数再让你确认</span>
        </el-form-item>
      </template>

      <template v-else>
        <el-form-item label="方法" required>
          <el-select v-model="opForm.http_method" style="width: 110px" :disabled="readonly">
            <el-option v-for="m in ['GET', 'POST', 'PUT', 'PATCH', 'DELETE']" :key="m" :value="m" :label="m" />
          </el-select>
          <!-- http 三编辑器各带自己的头（CodeTemplateCard 只有一个 editor slot），
               ▶ 与 ✦ 没法塞进三张卡里的任何一张而不重复三次，故单列一条共享行。 -->
          <div class="op-action-row">
            <el-tooltip :content="runTip" placement="top">
              <span>
                <el-button
                  size="small" type="primary" plain class="cc-run"
                  :loading="runLoading" :disabled="readonly || runDisabled" @click="onRun"
                >
                  <el-icon><video-play /></el-icon>试运行
                </el-button>
              </span>
            </el-tooltip>
            <el-tooltip :content="aiTip" placement="top">
              <span>
                <el-button size="small" link :disabled="readonly || aiDisabled" @click="openAiSql">
                  <el-icon><promotion /></el-icon>AI
                </el-button>
              </span>
            </el-tooltip>
            <span class="db-hint">预览只显示响应正文（与前后置步骤的试运行同口径）</span>
          </div>
        </el-form-item>

        <el-form-item label="URL" required>
          <code-template-card class="op-code-card">
            <template #format>
              <span class="cc-type">URL</span>
              <span class="cc-sep">·</span>
              <span class="cc-lines">{{ opForm.http_url ? 1 : 0 }} 行</span>
            </template>
            <template #actions>
              <el-tooltip content="复制 URL" placement="top">
                <el-button size="small" link class="cc-btn" @click="onCopy(opForm.http_url, 'URL')">
                  <el-icon><document-copy /></el-icon>
                </el-button>
              </el-tooltip>
              <el-tooltip content="放大编辑" placement="top">
                <el-button size="small" link class="cc-btn" :disabled="readonly" @click="expandField = 'url'">
                  <el-icon><full-screen /></el-icon>
                </el-button>
              </el-tooltip>
            </template>
            <template #editor>
              <textarea
                v-model="opForm.http_url" class="op-code-input" rows="2" spellcheck="false"
                :readonly="readonly" placeholder="https://example.com/api/xxx"
              />
            </template>
          </code-template-card>
        </el-form-item>

        <el-form-item label="Headers">
          <code-template-card class="op-code-card">
            <template #format>
              <span class="cc-type">Headers</span>
              <span class="cc-sep">·</span>
              <span class="cc-lines">{{ lineCount(opForm.httpHeadersText) }} 行</span>
            </template>
            <template #actions>
              <el-tooltip content="格式化：JSON 缩进美化" placement="top">
                <el-button size="small" link class="cc-btn" :loading="formatting === 'headers'" :disabled="readonly || !canFormatHeaders" @click="onFormat('headers')">
                  <el-icon><brush /></el-icon>
                </el-button>
              </el-tooltip>
              <el-tooltip content="复制 Headers" placement="top">
                <el-button size="small" link class="cc-btn" @click="onCopy(opForm.httpHeadersText, 'Headers')">
                  <el-icon><document-copy /></el-icon>
                </el-button>
              </el-tooltip>
              <el-tooltip content="放大编辑" placement="top">
                <el-button size="small" link class="cc-btn" :disabled="readonly" @click="expandField = 'headers'">
                  <el-icon><full-screen /></el-icon>
                </el-button>
              </el-tooltip>
            </template>
            <template #editor>
              <textarea
                v-model="opForm.httpHeadersText" class="op-code-input" rows="4" spellcheck="false"
                :readonly="readonly" placeholder='{"Authorization": "Bearer xxx"}'
              />
              <p v-if="formatErr?.field === 'headers'" class="cc-err">{{ formatErr.msg }}</p>
            </template>
          </code-template-card>
        </el-form-item>

        <el-form-item label="Body">
          <code-template-card class="op-code-card" :preview-collapsed="previewCollapsed" @toggle-preview="togglePreviewCollapsed">
            <template #format>
              <span class="cc-type">Body</span>
              <span class="cc-sep">·</span>
              <span class="cc-lines">{{ lineCount(opForm.http_body) }} 行</span>
            </template>
            <template #actions>
              <el-tooltip :content="bodyFormatTip" placement="top">
                <span>
                  <el-button size="small" link class="cc-btn" :loading="formatting === 'body'" :disabled="readonly || !canFormatBody" @click="onFormat('body')">
                    <el-icon><brush /></el-icon>
                  </el-button>
                </span>
              </el-tooltip>
              <el-tooltip content="复制 Body" placement="top">
                <el-button size="small" link class="cc-btn" @click="onCopy(opForm.http_body, 'Body')">
                  <el-icon><document-copy /></el-icon>
                </el-button>
              </el-tooltip>
              <el-tooltip content="放大编辑" placement="top">
                <el-button size="small" link class="cc-btn" :disabled="readonly" @click="expandField = 'body'">
                  <el-icon><full-screen /></el-icon>
                </el-button>
              </el-tooltip>
              <!-- 「清空试运行」必须在**折叠区之外**（CodeTemplateCard 用 v-show 包住
                   preview body）：折叠态下它是唯一的清除入口，跟着结果一起被藏进
                   折叠条，用户就再也回不到「没有结果」的状态。头栏是唯一两处
                   永远可见的 slot 之一，且与 ▶ 同一排，语义上也挨着。 -->
              <span v-if="hasPreview" class="cc-sep" />
              <button v-if="hasPreview" type="button" class="cc-link" @click="clearRun">清空试运行</button>
            </template>
            <template #editor>
              <textarea
                v-model="opForm.http_body" class="op-code-input" rows="6" spellcheck="false" :readonly="readonly"
              />
              <p v-if="formatErr?.field === 'body'" class="cc-err">{{ formatErr.msg }}</p>
            </template>
            <!-- http 的预览挂在 Body 卡上：响应正文就是 body（§4.7 裁决 A 案），
                 点值回填的路径也是相对 body 的（见文件头承重前提 3） -->
            <template v-if="hasPreview" #preview>
              <p class="cc-preview-status">
                <el-tag v-if="runError" size="small" type="danger">失败</el-tag>
                <el-tag v-else size="small" type="success">{{ runView.status }}</el-tag>
                <span v-if="runElapsed" class="cc-dim">{{ runElapsed }} ms</span>
              </p>
              <el-alert v-if="runError" type="error" :closable="false" :title="runError" class="cc-err-alert" />
              <template v-else>
                <pickable-body-box
                  :text="runView.body" :format="runView.kind"
                  :truncated="runView.truncated"
                  :pickable="!readonly"
                  max-height="320px"
                  empty-text="（响应正文为空）"
                  @pick="applyPick" @pick-range="applyPick"
                />
                <div v-if="captureEntries.length" class="cc-capture">
                  <span class="cc-dim">捕获：</span>
                  <el-tag v-for="c in captureEntries" :key="c.name" size="small" type="info">
                    {{ c.name }} = {{ c.value }}
                  </el-tag>
                </div>
              </template>
            </template>
          </code-template-card>
        </el-form-item>
      </template>

      <!-- 变量表：点值回填的落点。活动行是承重概念，必须有键盘路径（上下方向键）。 -->
      <div class="op-vars">
        <div class="db-section-title">
          变量
          <span class="db-hint">在上面的结果预览里点一个值，它会填进高亮的那一行</span>
          <el-button v-if="!readonly" size="small" class="op-add-var" @click="addRule()">
            <el-icon><plus /></el-icon>新增变量
          </el-button>
        </div>
        <div class="op-var-table" role="grid" aria-label="变量表">
          <div class="op-var-head" role="row">
            <span role="columnheader">变量名</span>
            <span role="columnheader">路径</span>
            <span role="columnheader">正则</span>
            <span role="columnheader">填到…</span>
            <span role="columnheader">操作</span>
          </div>
          <!-- aria-label 是**行**的：role 族（grid/row/cell）只给读屏结构，不给名字，
               不写的话焦点落在行上只会念「row」—— 与它承载的信息（这是第几行变量）
               完全无关。行的可及名是「第 N 行变量」，不塞变量名：名字是行内输入框的
               内容，会逐字变，让容器名跟着变只会多念一次还没输完的东西。 -->
          <div
            v-for="(r, i) in opForm.captureRules" :key="r.uid"
            class="op-var-row" role="row"
            :class="{ 'is-active': i === activeRule }"
            :aria-label="`第 ${i + 1} 行变量`"
            :aria-selected="i === activeRule" tabindex="0"
            :ref="(el) => setRowEl(i, el as HTMLElement | null)"
            @click="activeRule = i"
            @keydown="onRowKeydown($event, i)"
          >
            <span class="op-var-cell op-var-name" role="cell">
              <span v-if="i === activeRule" class="op-var-caret" aria-hidden="true">▶</span>
              <el-input
                v-model="r.var" size="small" :readonly="readonly"
                placeholder="裸名进 bank，global. 写回项目"
              />
            </span>
            <span class="op-var-cell op-var-path" role="cell">
              <el-input
                v-model="r.path" size="small" :readonly="readonly"
                placeholder="JSONPath，如 $.rows[0].id"
              />
            </span>
            <span v-if="showRegex(i)" class="op-var-cell op-var-regex" role="cell">
              <el-input
                v-model="r.regex" size="small" :readonly="readonly"
                placeholder="可选：从值里再抠一段"
              />
            </span>
            <span v-else class="op-var-cell op-var-regex is-empty" role="cell">
              <button
                v-if="!readonly" type="button" class="cc-link" @click.stop="revealRegex(r.uid)"
                title="这个变量需要一个正则（例如从 Bearer eyJ... 里只取 JWT 本体）"
              >＋正则</button>
            </span>
            <!-- 「填到…」= 回填目标行（规格 §4.3 的兜底：不点行也能指定落点）。
                 它显示的是**全局**活动行，所以每行显示同一个值 —— 看着冗余，
                 但它是给键盘用户的显式入口（点行是纯鼠标交互，零键盘路径）。
                 改它 = 切活动行。 -->
            <span class="op-var-cell op-var-fill" role="cell">
              <el-select
                :model-value="activeRule" size="small" :disabled="readonly" @click.stop
                @update:model-value="setActiveRule"
              >
                <el-option v-for="(x, j) in opForm.captureRules" :key="x.uid" :value="j"
                  :label="x.var?.trim() || `第 ${j + 1} 行`" />
              </el-select>
            </span>
            <span class="op-var-cell op-var-ops" role="cell">
              <el-tooltip :content="testTip" placement="top">
                <span>
                  <el-button
                    size="small" :loading="testState[r.uid]?.loading" :disabled="readonly || !canTest"
                    @click.stop="onTestRule(i)"
                  >测试</el-button>
                </span>
              </el-tooltip>
              <el-button v-if="!readonly" size="small" text type="danger" @click.stop="removeRule(i)">
                <el-icon><delete /></el-icon>
              </el-button>
            </span>
            <div v-if="testState[r.uid]?.shown" class="op-var-test">
              <p class="op-var-test-head">
                <el-tag
                  v-if="testState[r.uid]!.error" size="small" type="danger"
                >求值失败</el-tag>
                <el-tag
                  v-else-if="!testState[r.uid]!.values.length" size="small" type="info"
                >无命中</el-tag>
                <el-tag
                  v-else-if="testState[r.uid]!.values.length === 1" size="small" type="success"
                >命中 1 个</el-tag>
                <el-tag v-else size="small" type="warning">命中 {{ testState[r.uid]!.values.length }} 个</el-tag>
                <span class="cc-dim">{{ testState[r.uid]!.path }}{{ testState[r.uid]!.regex ? ` + ${testState[r.uid]!.regex}` : '' }}</span>
                <button type="button" class="cc-link" @click.stop="hideTest(r.uid)">收起</button>
              </p>
              <el-alert
                v-if="testState[r.uid]!.error" type="error" :closable="false"
                :title="testState[r.uid]!.error" class="cc-err-alert"
              />
              <body-preview-box
                v-else-if="testState[r.uid]!.values.length"
                :text="testText(testState[r.uid]!.values)" format="auto" max-height="180px"
              />
            </div>
          </div>
        </div>
        <p v-if="!opForm.captureRules.length" class="db-hint op-var-empty">
          还没有变量。点上面的「＋新增变量」，或在结果预览里点一个值（会自动新建一行）。
        </p>
      </div>

      <el-form-item label="超时(ms)">
        <el-input-number v-model="opForm.timeout_ms" :min="100" :max="30000" :step="500" :disabled="readonly" />
      </el-form-item>
      <el-form-item v-if="opForm.op_type === 'db_query'" label="行数上限">
        <el-input-number v-model="opForm.max_rows" :min="1" :max="1000" :disabled="readonly" />
      </el-form-item>
      <el-form-item label="备注">
        <el-input v-model="opForm.description" type="textarea" :rows="2" maxlength="500" :disabled="readonly" />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button size="small" @click="dialogVisible = false">取消</el-button>
      <el-button size="small" type="primary" :loading="saving" :disabled="readonly" @click="onSaveOp">保存</el-button>
    </template>
  </el-dialog>

  <!-- 放大编辑：三个多行编辑器共用一个弹窗（字段少，写三份弹窗不值）。
       v-model 走 expandModel 的 getter/setter，编辑内容与卡内实时同步。 -->
  <el-dialog
    v-model="expandVisible" :title="expandTitle" width="80%" append-to-body
    :close-on-click-modal="false" class="op-expand-dark"
  >
    <textarea v-model="expandModel" class="op-code-input op-expand-input" rows="24" spellcheck="false" :readonly="readonly" />
    <template #footer>
      <el-button size="small" @click="expandVisible = false">关闭</el-button>
    </template>
  </el-dialog>

  <!-- AI 生成 SQL：与操作表单同生命周期（要用 opForm.datasource_id），故同组件 -->
  <el-dialog v-model="aiSqlVisible" title="AI 生成 SQL" width="640px" append-to-body :close-on-click-modal="false">
    <el-alert v-if="aiStatusInfo && !aiStatusInfo.enabled" type="info" :closable="false" show-icon
      title="AI 未启用"
      description="请先到「项目设置 → AI 配置」新建并启用一个 AI 供应商配置。" class="db-hint-alert" />
    <el-form label-position="top" size="small">
      <el-form-item :label="aiSqlConvId ? '继续对话：描述要修改的地方（同一数据源）' : '想查什么？（自然语言描述，AI 会自动读取本数据源的表结构）'" required>
        <el-input v-model="aiSqlIntent" type="textarea" :rows="3"
          placeholder="例如：查最近 10 个注册用户的用户名和创建时间" />
      </el-form-item>
      <el-form-item label="AI 源">
        <ai-source-select v-model="aiSqlSource" :sources="aiSqlSources" :loading="aiSqlSourcesLoading" />
      </el-form-item>
    </el-form>
    <div class="db-sql-actions">
      <el-button type="primary" size="small" :loading="aiSqlLoading" :disabled="!aiSqlIntent.trim() || !opForm.datasource_id"
        @click="onGenerateSql">
        <el-icon><promotion /></el-icon>{{ aiSqlConvId ? '发送（继续修复）' : '生成并在本数据源试运行' }}
      </el-button>
    </div>
    <template v-if="aiSqlResult">
      <div class="db-section-title">
        试运行结果
        <el-tag v-if="aiSqlResult.run_ok" size="small" type="success">通过（{{ aiSqlResult.row_count }} 行样例）</el-tag>
        <el-tag v-else size="small" type="danger">未通过（第 {{ aiSqlResult.attempts }} 轮）</el-tag>
      </div>
      <el-alert v-if="aiSqlResult.error" type="error" :closable="false" :title="aiSqlResult.error" />
      <template v-if="aiSqlResult.run_ok">
        <div class="db-section-title">生成的 SQL</div>
        <body-preview-box :text="aiSqlResult.sql" format="text" max-height="180px" />
        <div v-if="aiSqlResult.sample_rows.length" class="db-section-title">样例数据</div>
        <body-preview-box v-if="aiSqlResult.sample_rows.length"
          :text="formatJson(aiSqlResult.sample_rows)" format="json" max-height="260px" />
        <div v-if="(aiSqlResult.capture_suggestions || []).length" class="db-section-title">捕获建议（点击应用）</div>
        <div v-if="(aiSqlResult.capture_suggestions || []).length" class="db-var-list">
          <div v-for="(s, i) in aiSqlResult.capture_suggestions" :key="i" class="db-var-row">
            <el-tag size="small">{{ s.var }}</el-tag>
            <span class="db-hint">{{ s.path }}</span>
            <el-button size="small" text type="primary"
              @click="applyCaptureSuggestion(s)">应用</el-button>
          </div>
        </div>
      </template>
    </template>
    <template #footer>
      <el-button size="small" @click="aiSqlVisible = false">关闭</el-button>
      <el-button size="small" type="primary" :disabled="!aiSqlResult || !aiSqlResult.run_ok"
        @click="onApplyAiSql">应用到 SQL</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  Brush, Delete, DocumentCopy, FullScreen, Plus, Promotion, VideoPlay,
} from '@element-plus/icons-vue'
import {
  aiSources,
  aiSqlAssist,
  createOperation,
  currentAIConfig,
  listDataSources,
  previewOperation,
  testJsonPath,
  updateOperation,
  type AISourceItem,
  type BankOperation,
  type CurrentAIConfig,
  type DataSource,
  type OperationPreviewPayload,
  type OperationPreviewResult,
  type SqlAssistResult,
} from '@/api/bank'
import AiSourceSelect, { type SourceValue } from './AiSourceSelect.vue'
import BodyPreviewBox from '@/components/common/BodyPreviewBox.vue'
import PickableBodyBox from '@/components/common/PickableBodyBox.vue'
import CodeTemplateCard from './CodeTemplateCard.vue'
import { INTENT_HINT, meaninglessIntent } from '@/utils/intentGuard'
import { copyToClipboard } from '@/utils/clipboard'
import { formatSql } from '@/utils/sqlFormat'
import { loadSqlKeywordSource } from '@/utils/sqlTokens'

import { buildStepTestResult, type StepTestResult } from '@/utils/stepTestFormat'
import type { PickDetail, PickRangeDetail } from '@/utils/pickRule'
import {
  buildCaptureRules, capturePathForPick, suggestVarName, toFormCaptureRules,
  type FormCaptureRule,
} from '@/utils/opCaptureRules'
import {
  COUNT_UNAVAILABLE_TEXT, draftWriteConfirmText, promptRequestContext,
} from '@/utils/bankWriteGuard'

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
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  /** 保存成功后通知父级刷新（操作名/捕获规则可能已变，步骤下拉要跟着更新） */
  (e: 'saved'): void
}>()

const dialogVisible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

/** 表单里的一个变量行。`uid` 只给 v-for 的 key 与每行求值结果用（不发给后端）。 */
interface RuleRow extends FormCaptureRule {
  uid: number
}

/** 表单模型：Partial<BankOperation> + 四个纯前端的展示态字段 */
type OpForm = Partial<BankOperation> & {
  is_write: boolean
  captureRules: RuleRow[]
  httpHeadersText: string
}

let uidSeq = 0
function newRule(patch: Partial<FormCaptureRule> = {}): RuleRow {
  uidSeq += 1
  return { var: '', path: '', regex: '', uid: uidSeq, ...patch }
}

const opForm = ref<OpForm>(blankForm())
const datasources = ref<DataSource[]>([])
const saving = ref(false)

function blankForm(): OpForm {
  return {
    op_type: 'db_query',
    http_method: 'GET',
    timeout_ms: 5000,
    max_rows: 100,
    is_write: false,
    captureRules: [],
    httpHeadersText: '',
  } as OpForm
}

function fillForm(row: BankOperation): OpForm {
  return {
    ...row,
    is_write: !!row.is_write,
    // 映射在 utils/opCaptureRules（展开式 + 有断言）：`scope==='project'` 的行
    // 拼回 `global.` 前缀显示；**`regex` 原样带过来**。这里再手抄一遍字段表就是
    // 「编辑任一已有操作再保存，所有正则静默消失」的复刻。
    captureRules: toFormCaptureRules(row.capture_rules).map((r) => ({ ...r, uid: ++uidSeq })),
    httpHeadersText: row.http_headers ? JSON.stringify(row.http_headers) : '',
  }
}

async function onSaveOp() {
  if (props.readonly) return
  saving.value = true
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
        ElMessage.error('Headers 不是合法 JSON')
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
      payload.http_body = f.http_body
    }
    if (f.id) await updateOperation(props.projectId, f.id, payload as Partial<BankOperation>)
    else await createOperation(props.projectId, payload as Partial<BankOperation>)
    ElMessage.success('操作已保存')
    dialogVisible.value = false
    emit('saved')
  } finally {
    saving.value = false
  }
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
  }
}

/** 只有试过才有结果；没试过不挂 preview slot（Code 卡也不渲染折叠条）。 */
const hasPreview = computed(() => runView.value.status !== '' || !!runError.value)

const runTip = computed(() => (props.readonly
  ? '只读模式下不能试运行'
  : '先看结果再保存：不用保存就能跑'))
const runDisabled = computed(() => {
  if (props.readonly) return true
  if (opForm.value.op_type === 'db_query') {
    return !opForm.value.datasource_id || !opForm.value.sql_text?.trim()
  }
  return !opForm.value.http_url?.trim()
})
const aiTip = computed(() => {
  if (props.readonly) return '只读模式下不能使用 AI'
  if (opForm.value.op_type !== 'db_query') return 'AI 生成目前只支持数据库查询操作'
  if (!opForm.value.datasource_id) return '先选择数据源'
  return '用自然语言生成 SQL'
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
    max_rows: f.max_rows ?? 100,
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
        return { error: 'Headers 不是合法 JSON，无法试运行' }
      }
    }
    base.http_method = f.http_method ?? 'GET'
    base.http_url = f.http_url ?? null
    base.http_headers = headers
    base.http_body = f.http_body ?? null
  }
  // 有绑定占位时一定要给 ctx：不给就是后端 400「缺占位」，用户没处填
  if (requestCtx && Object.keys(requestCtx).length > 0) base.request_ctx = requestCtx
  return base
}

async function onRun() {
  if (props.readonly) return
  // 防重第 1 道（同步闸）：:loading 之前的那一瞬，第二次点击仍会进函数
  if (runLoading.value) return
  runLoading.value = true
  const seq = ++runSeq
  runError.value = ''
  try {
    // 参数化 SQL 要先采集请求上下文（与「试运行这一步」同一份实现/同一句文案）
    let requestCtx: Record<string, unknown> | undefined
    if (opForm.value.op_type === 'db_query') {
      const prompt = await promptRequestContext(opForm.value.sql_text || '')
      if (prompt.status === 'cancelled') { clearRun(); return }
      if (prompt.status === 'given') requestCtx = prompt.ctx
    }
    if (seq !== runSeq) return   // 防重第 3 道：采集期间用户已经又点了一次

    const payload = buildPayload(requestCtx)
    if ('error' in payload) {
      // 先 clearRun 再置 runError：runError 与 runElapsed 渲染在**同一条**状态行里
      // （v-if/v-else 只分叉下面那块正文），只置 runView 会让上一轮成功试运行的
      // 毫秒数挂在「失败」标签旁边 —— 那数字属于上一轮，不是这次。
      clearRun()
      runError.value = payload.error
      return
    }
    const t0 = performance.now()
    const { data } = await previewOperation(props.projectId, payload)
    if (seq !== runSeq) return

    if (!data.need_confirm) {
      applyPreview(data, t0)
      return
    }
    // ---- 写操作：红框 → 带票重发 ----
    const ok = await confirmDraftWrite(payload, data, requestCtx)
    if (seq !== runSeq) return
    if (!ok) { clearRun(); return }   // 取消 = 真的不执行
    const { data: confirmed } = await previewOperation(props.projectId, {
      ...payload,
      confirm_write: true,
      // 票据一次性：只在这一发里给，给完不留在任何 state 里（后端重放会 409）
      confirm_token: data.confirm_token,
    })
    if (seq !== runSeq) return
    applyPreview(confirmed, t0)
  } catch (e: any) {
    if (seq !== runSeq) return
    clearRun()
    runError.value = errText(e, '试运行失败')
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
    { name: f.name || '草稿', op_type: f.op_type } as BankOperation,
    0, Math.round(performance.now() - t0), data,
  )
  // 不拼「影响 N 行」：那要求后端在**带票执行**后回填 affected_rows，
  // 而 bank.py 的执行分支构造 PreviewResult 时并不给这个字段（恒 None）。
  // 一段永不渲染的分支 + 一句「比预估值更有信息量」的注释，比没有更坏。
  runView.value = view
  runElapsed.value = view.ms
  lastResult.value = data.result
  runCapture.value = data.capture && Object.keys(data.capture).length ? data.capture : null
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
    ? COUNT_UNAVAILABLE_TEXT
    : `${data.affected_rows} 行${byParam ? '（按你给的参数预览）' : ''}`
  try {
    await ElMessageBox.confirm(
      draftWriteConfirmText(sql, countText, hasWhere),
      '写入确认',
      { type: 'error', confirmButtonText: '确认执行', cancelButtonText: '取消' },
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
  // 每行「测试」的结论是**对某个样例**的判断。样例没了（被替换或被清空），
  // 结论就必须一起没 —— 留着 = 让「通过」活得比它度量的东西更久。
  // 变量**不**清：试运行结果与变量是**分开的**两件事
  // （规格 §4.6「清空试运行」明确要保留 SQL、变量、AI 对话）。
  testState.value = {}
  testSeq += 1   // 作废在飞的求值：它回来时会把条目重新造出来
}

function errText(e: any, fallback: string): string {
  const d = e?.response?.data
  const detail = Array.isArray(d?.detail) ? d.detail[0]?.msg : d?.detail
  return String(d?.message || (typeof detail === 'string' ? detail : '') || e?.message || fallback)
}

// ---- 放大编辑 ----
type ExpandField = 'sql' | 'headers' | 'body' | 'url'
const expandField = ref<ExpandField | null>(null)
const expandVisible = computed({
  get: () => expandField.value !== null,
  set: (v: boolean) => { if (!v) expandField.value = null },
})
const expandTitle = computed(() => ({
  sql: 'SQL（放大编辑）', headers: 'Headers（放大编辑）',
  body: 'Body（放大编辑）', url: 'URL（放大编辑）',
}[expandField.value || 'sql']))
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
  ? '格式化：JSON 缩进美化'
  : 'Body 不是合法 JSON，无法格式化（可以原样保存）'))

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
    let parsed: unknown
    try {
      parsed = JSON.parse(src)
    } catch (e: any) {
      formatErr.value = { field, msg: `不是合法 JSON，已保留原文不动：${e?.message || e}` }
      return
    }
    const pretty = JSON.stringify(parsed, null, 2)
    if (field === 'headers') f.httpHeadersText = pretty
    else f.http_body = pretty
  } finally {
    formatting.value = null
  }
}

async function onCopy(text: string | null | undefined, what: string) {
  if (!text) {
    ElMessage.warning(`${what} 是空的，没有可复制的内容`)
    return
  }
  try {
    await copyToClipboard(text)
    ElMessage.success(`已复制${what}`)
  } catch {
    ElMessage.warning('复制失败，请手动选中复制')
  }
}

function lineCount(text: string | null | undefined): number {
  return text ? text.split('\n').length : 0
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
 * 活动行下标。**永远有一行是活动行**（没有行时为 -1，第一次点值会自动新建一行）。
 * 它是「回填归属」的承重概念，所以除了点击还必须有键盘路径。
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

/** 「测试」需要样例，而样例自动来自本弹窗的试运行结果（不再让用户自己贴 JSON）。 */
const canTest = computed(() => lastResult.value !== null)
const testTip = computed(() => (canTest.value
  ? '用本次试运行的结果当样例求值（带本行的正则）'
  : '请先试运行：求值用的样例来自试运行结果'))

interface RuleTestState {
  loading: boolean
  shown: boolean
  values: unknown[]
  error: string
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

async function onTestRule(i: number) {
  const r = opForm.value.captureRules[i]
  if (!r) return
  const path = (r.path || '').trim()
  if (!path) {
    ElMessage.warning('先填路径，或在上面的结果预览里点一个值')
    return
  }
  if (lastResult.value === null) {
    ElMessage.warning('请先试运行，测试用的样例来自试运行结果')
    return
  }
  // regex 先取快照：请求回来后界面要显示的是**发出去的那条**，
  // 期间用户改了输入框也不能让「测的是哪条」变得不可知
  const regex = (r.regex || '').trim()
  const sample = safeStringify(lastResult.value)
  if (sample.length > SAMPLE_MAX) {
    ElMessage.warning(`试运行结果有 ${sample.length} 字符，超过 ${SAMPLE_MAX}，无法作为求值样例（调小「行数上限」再试）`)
    return
  }
  const uid = r.uid
  const seq = testSeq
  const prev = testState.value[uid] || {
    loading: false, shown: false, values: [], error: '', path: '', regex: '',
  }
  testState.value[uid] = { ...prev, loading: true, shown: true, path, regex }
  try {
    // regex 一并发出（后端 2026-09-29 已支持）：不发的后果是「测试通过」但
    // 真正捕获时正则不匹配 —— 比报错更坏，因为它让人相信了一条错规则
    const { data } = await testJsonPath(props.projectId, sample, path, regex)
    if (seq !== testSeq) return   // 样例已换（clearRun）：这份结论度量的是上一个样例
    testState.value[uid] = {
      ...testState.value[uid],
      loading: false, shown: true, values: data.values ?? [], error: '',
    }
  } catch (e: any) {
    // 原来这里没有 catch：400 被静默吞成 unhandled rejection（结果不更新、无提示）
    if (seq !== testSeq) return
    testState.value[uid] = {
      ...testState.value[uid], loading: false,
      values: [], error: errText(e, '求值失败'),
    }
  }
}

function hideTest(uid: number) {
  const s = testState.value[uid]
  if (s) testState.value[uid] = { ...s, shown: false }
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
 * ### 承重：路径分派判 `kind`，**不判 `typeof value`**
 * 规则本体在 `utils/opCaptureRules.capturePathForPick`（有断言钉着），这里只做编排：
 * 组件层无从知道自己挂 db 还是 http 侧，而 §4.7 裁决 http 预览只显示 body ——
 * 于是 http 的 json 叶子 path 是**相对 body** 的（`$.data.token`），
 * capture 却是相对整个 result（`{status,headers,body}`）求值的，
 * 真路径是 `$.body.data.token`。漏前缀 = 静默零命中（变量变 null，无任何报错）。
 */
function applyPick(d: PickDetail | PickRangeDetail) {
  if (props.readonly) return
  const isRange = 'regex' in d
  const target = capturePathForPick(opForm.value.op_type === 'http_request' ? 'http_request' : 'db_query', d.kind, d.path)
  if (!target.ok) {
    ElMessage.warning(target.reason)
    return
  }
  const path = target.path
  // 没有行就新建一行（「永远有一行是活动行」：用户第一次点值就该有落点）
  let i = activeRule.value
  if (i < 0 || i >= opForm.value.captureRules.length) i = addRule()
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
    ElMessage.info('已按整行回填到 $.body；要抠出一段，在预览里拖选或手写正则')
  }
}

// ---- AI 生成 SQL（db_query 操作）----
const aiSqlVisible = ref(false)
const aiSqlIntent = ref('')
const aiSqlConvId = ref(0) // SQL 会话续用：生成后保存，下轮透传（每次打开弹窗重置）
const aiSqlLoading = ref(false)
const aiSqlResult = ref<SqlAssistResult | null>(null)
const aiStatusInfo = ref<CurrentAIConfig | null>(null)
// SQL 生成的 AI 源切换（与模板助手抽屉复用同一组件）
const aiSqlSource = ref<SourceValue>({ kind: 'default', key: 'default:' })
const aiSqlSources = ref<AISourceItem[]>([])
const aiSqlSourcesLoading = ref(false)

async function openAiSql() {
  if (props.readonly || aiDisabled.value) return
  aiSqlVisible.value = true
  await loadStatusHint()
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

async function onGenerateSql() {
  if (meaninglessIntent(aiSqlIntent.value)) {
    ElMessage.warning(INTENT_HINT)
    return
  }
  if (!props.projectId || !opForm.value.datasource_id) {
    ElMessage.warning('请先选择数据源')
    return
  }
  aiSqlLoading.value = true
  aiSqlResult.value = null
  try {
    const { data } = await aiSqlAssist(props.projectId, {
      intent: aiSqlIntent.value,
      datasource_id: Number(opForm.value.datasource_id),
      conversation_id: aiSqlConvId.value || undefined,
      source: aiSqlSource.value.kind === 'default'
        ? undefined
        : { kind: aiSqlSource.value.kind, binding_id: aiSqlSource.value.binding_id ?? undefined },
    })
    aiSqlResult.value = data
    aiSqlConvId.value = data.conversation_id
  } finally {
    aiSqlLoading.value = false
  }
}

function applyCaptureSuggestion(s: { var: string; path: string }) {
  if (!/^[a-zA-Z_][a-zA-Z0-9_]*$/.test(s.var)) {
    ElMessage.error(`变量名${s.var}不合法：字母开头，仅字母数字下划线`)
    return
  }
  addRule({ var: s.var, path: s.path })
  ElMessage.success(`已添加变量 ${s.var}`)
}

function onApplyAiSql() {
  if (aiSqlResult.value?.run_ok) {
    opForm.value.sql_text = aiSqlResult.value.sql
    aiSqlVisible.value = false
    ElMessage.success('已应用到 SQL（记得点「试运行」看一眼结果，再保存）')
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
 * 放在脚本末尾：它要用到下面才声明的 aiSqlConvId / aiSqlResult / runSeq。
 */
watch(() => props.modelValue, async (open) => {
  if (!open) return
  opForm.value = props.op ? fillForm(props.op) : blankForm()
  aiSqlConvId.value = 0
  aiSqlResult.value = null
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
.cc-btn {
  color: #d4d4d4;
}
.cc-run {
  color: #9cdcfe;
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
.op-action-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-left: 12px;
}
/* 深色壳里的编辑器：与 CodeTemplateCard 的 #1e1e1e 同底，靠 1px 边框分隔 */
.op-code-input {
  width: 100%;
  box-sizing: border-box;
  background: #262626;
  border: 1px solid #3e3e3e;
  border-radius: 8px;
  color: #d4d4d4;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px;
  line-height: 1.55;
  padding: 8px 10px;
  resize: vertical;
  white-space: pre;
  overflow-wrap: normal;
  overflow-x: auto;
}
.op-code-input:focus {
  outline: none;
  border-color: var(--mp-color-primary, #2563eb);
}
.op-code-input[readonly] {
  background: #232323;
  color: #b5b5b5;
}
.op-expand-input {
  min-height: 60vh;
}

/* ---- 变量表 ---- */
.op-vars {
  width: 100%;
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
  grid-template-columns: 1.1fr 1.4fr 1.3fr 108px 104px;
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
.op-var-caret {
  color: var(--mp-color-primary, #2563eb);
  font-size: 10px;
  flex: none;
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
</style>
