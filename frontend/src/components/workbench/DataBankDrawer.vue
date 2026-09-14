<!--
  数据银行抽屉：数据源 / 操作资产 / 变量 / AI 配置 四位一体管理。

  数据银行 = Postman 变量管理器的增强版（2026-08-29 产品裁决 B12）：
  - 数据源：数据库连接配置（密码只写不读；测试连接按钮验证连通性）
  - 操作：db_query（只读 SELECT）/ http_request，配置 JSONPath 捕获规则，
    试运行可直接调试并预览捕获出的银行变量
  - 变量：项目级手动变量，模板里 ${vars.project.xxx} 引用
-->
<template>
  <el-drawer
    :model-value="visible"
    title="数据银行"
    size="64%"
    :destroy-on-close="false"
    @update:model-value="$emit('update:visible', $event)"
    @open="onOpen"
  >
    <el-tabs v-model="activeTab">
      <!-- ============ 数据源 ============ -->
      <el-tab-pane label="数据源" name="datasources">
        <div class="db-toolbar">
          <el-button v-if="!readonly" size="small" type="primary" @click="openDsDialog()">
            <el-icon><plus /></el-icon>新建数据源
          </el-button>
          <span class="db-hint">数据库连接配置归数据银行管理；密码加密存储、永不回显。</span>
        </div>
        <el-table :data="datasources" size="small" border>
          <el-table-column prop="name" label="名称" min-width="120" />
          <el-table-column label="地址" min-width="160">
            <template #default="{ row }">{{ row.host }}:{{ row.port }}</template>
          </el-table-column>
          <el-table-column prop="database_name" label="数据库" min-width="110" />
          <el-table-column prop="username" label="用户" min-width="90" />
          <el-table-column prop="description" label="备注" min-width="120" show-overflow-tooltip />
          <el-table-column label="操作" width="150" fixed="right" align="center">
            <template #default="{ row }">
              <div class="ai-ops">
                <el-tooltip content="测试连接" placement="top">
                  <button type="button" class="ai-op" :class="{ loading: testingId === row.id }"
                    :disabled="testingId === row.id" @click="onTestDs(row)">
                    <el-icon v-if="testingId !== row.id" :size="18"><connection /></el-icon>
                  </button>
                </el-tooltip>
                <el-tooltip v-if="!readonly" content="编辑" placement="top">
                  <button type="button" class="ai-op" @click="openDsDialog(row)">
                    <el-icon :size="18"><edit /></el-icon>
                  </button>
                </el-tooltip>
                <el-tooltip v-if="!readonly" content="删除" placement="top">
                  <button type="button" class="ai-op is-danger" @click="onDeleteDs(row)">
                    <el-icon :size="18"><delete /></el-icon>
                  </button>
                </el-tooltip>
              </div>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>

      <!-- ============ 操作 ============ -->
      <el-tab-pane :label="`操作（${operations.length}）`" name="operations">
        <div class="db-toolbar">
          <el-button v-if="!readonly" size="small" type="primary" @click="openOpDialog()">
            <el-icon><plus /></el-icon>新建操作
          </el-button>
          <span class="db-hint">
            操作产出 JSON 后按捕获规则提取银行变量；在前置步骤里引用后，模板用 ${vars.bank.变量名} 取值。
          </span>
        </div>
        <el-table :data="operations" size="small" border>
          <el-table-column prop="name" label="名称" min-width="120" />
          <el-table-column label="类型" width="90">
            <template #default="{ row }">
              <el-tag size="small" :type="row.op_type === 'db_query' ? 'success' : 'warning'">
                {{ row.op_type === 'db_query' ? '数据库查询' : '接口请求' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="目标" min-width="200" show-overflow-tooltip>
            <template #default="{ row }">{{ row.op_type === 'db_query' ? row.sql_text : row.http_url }}</template>
          </el-table-column>
          <el-table-column label="捕获" width="70">
            <template #default="{ row }">{{ (row.capture_rules || []).length }} 项</template>
          </el-table-column>
          <el-table-column label="引用" width="120">
            <template #default="{ row }">
              <el-tooltip
                v-if="opUsedBy(row.id).length"
                :content="opUsedBy(row.id).map((u) => u.name).join('\n')"
                placement="top"
              >
                <el-tag size="small" type="success">{{ opUsedBy(row.id).length }} 个模板</el-tag>
              </el-tooltip>
              <span v-else class="db-empty">未被引用</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="150" fixed="right" align="center">
            <template #default="{ row }">
              <div class="ai-ops">
                <el-tooltip content="试运行" placement="top">
                  <button type="button" class="ai-op" :class="{ loading: runningId === row.id }"
                    :disabled="runningId === row.id" @click="onRunOp(row)">
                    <el-icon v-if="runningId !== row.id" :size="18"><video-play /></el-icon>
                  </button>
                </el-tooltip>
                <el-tooltip v-if="!readonly" content="编辑" placement="top">
                  <button type="button" class="ai-op" @click="openOpDialog(row)">
                    <el-icon :size="18"><edit /></el-icon>
                  </button>
                </el-tooltip>
                <el-tooltip v-if="!readonly" content="删除" placement="top">
                  <button type="button" class="ai-op is-danger" @click="onDeleteOp(row)">
                    <el-icon :size="18"><delete /></el-icon>
                  </button>
                </el-tooltip>
              </div>
            </template>
          </el-table-column>
        </el-table>

        <!-- 试运行结果 -->
        <el-dialog v-model="runResultVisible" title="试运行结果" width="640px" append-to-body :close-on-click-modal="false">
          <template v-if="runResult">
            <div class="db-run-capture">
              <strong>捕获的银行变量：</strong>
              <el-tag v-for="(v, k) in runResult.capture" :key="k" size="small" class="db-cap-tag">
                {{ k }} = {{ JSON.stringify(v) }}
              </el-tag>
              <span v-if="!Object.keys(runResult.capture || {}).length" class="db-hint">（无捕获规则或全部未命中）</span>
            </div>
            <div class="db-section-title">原始结果 JSON</div>
            <pre class="db-pre">{{ formatJson(runResult.result) }}</pre>
          </template>
        </el-dialog>
      </el-tab-pane>

      <!-- ============ 变量 ============ -->
      <el-tab-pane label="变量" name="variables">
        <div class="db-toolbar">
          <el-button v-if="!readonly" size="small" type="primary" @click="openVarDialog()">
            <el-icon><plus /></el-icon>新建变量
          </el-button>
          <span class="db-hint">项目级手动变量，模板里用 ${vars.project.变量名} 引用。</span>
        </div>
        <el-table :data="variables" size="small" border>
          <el-table-column prop="name" label="变量名" min-width="140" />
          <el-table-column prop="value" label="值" min-width="200" show-overflow-tooltip />
          <el-table-column label="引用" width="90">
            <template #default="{ row }">
              <span v-if="varUseCount(row.name)">{{ varUseCount(row.name) }} 处</span>
              <span v-else class="db-empty">0</span>
            </template>
          </el-table-column>
          <el-table-column prop="description" label="备注" min-width="160" show-overflow-tooltip />
          <el-table-column label="操作" width="110" fixed="right" align="center">
            <template #default="{ row }">
              <div class="ai-ops">
                <el-tooltip v-if="!readonly" content="编辑" placement="top">
                  <button type="button" class="ai-op" @click="openVarDialog(row)">
                    <el-icon :size="18"><edit /></el-icon>
                  </button>
                </el-tooltip>
                <el-tooltip v-if="!readonly" content="删除" placement="top">
                  <button type="button" class="ai-op is-danger" @click="onDeleteVar(row)">
                    <el-icon :size="18"><delete /></el-icon>
                  </button>
                </el-tooltip>
              </div>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>

      <!-- ============ AI 配置（数据银行） ============ -->
      <el-tab-pane label="AI 配置" name="ai">
        <div class="db-toolbar">
          <el-button v-if="!readonly" size="small" type="primary" @click="openAiDialog()">
            <el-icon><plus /></el-icon>新建 AI 配置
          </el-button>
          <span class="db-hint">
            生效优先级：项目激活配置 &gt; 公共激活配置 &gt; 环境变量。公共配置仅管理员可改，key 加密存储、永不回显。
          </span>
        </div>
        <el-table :data="aiConfigs" size="small" border>
          <el-table-column prop="name" label="名称" min-width="110" />
          <el-table-column label="作用域" width="80">
            <template #default="{ row }">
              <el-tag size="small" :type="row.scope === 'public' ? 'info' : 'success'">
                {{ row.scope === 'public' ? '公共' : '项目' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="model" label="模型" min-width="120" show-overflow-tooltip />
          <el-table-column label="API 地址" min-width="170" show-overflow-tooltip>
            <template #default="{ row }">{{ row.base_url }}</template>
          </el-table-column>
          <el-table-column label="状态" width="80">
            <template #default="{ row }">
              <el-tag v-if="row.is_active" size="small" type="success">已激活</el-tag>
              <el-tag v-else size="small" type="info">备用</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="思考" width="90">
            <template #default="{ row }">
              <el-switch
                v-if="row.thinking_meta?.supported"
                size="small"
                :model-value="(row.thinking_meta?.preferred || 'on') !== 'off'"
                active-text="思考"
                inline-prompt
                @change="(v: boolean) => onToggleThinking(row, !v)"
              />
              <span v-else-if="row.thinking_meta && !row.thinking_meta.supported" class="ai-no-think">不支持</span>
              <span v-else class="ai-no-think">自动探测</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="150" fixed="right" align="center">
            <template #default="{ row }">
              <div class="ai-ops">
                <el-tooltip content="测试连通" placement="top">
                  <button type="button" class="ai-op" :class="{ loading: testingAiId === row.id }"
                    :disabled="testingAiId === row.id" @click="onTestAi(row)">
                    <el-icon :size="18"><connection /></el-icon>
                  </button>
                </el-tooltip>
                <el-tooltip v-if="!row.is_active" content="激活" placement="top">
                  <button v-if="!readonly" type="button" class="ai-op is-success" @click="onActivateAi(row)">
                    <el-icon :size="18"><circle-check /></el-icon>
                  </button>
                </el-tooltip>
                <el-tooltip v-if="!readonly" content="编辑" placement="top">
                  <button type="button" class="ai-op" @click="openAiDialog(row)">
                    <el-icon :size="18"><edit /></el-icon>
                  </button>
                </el-tooltip>
                <el-tooltip v-if="!readonly" content="删除" placement="top">
                  <button type="button" class="ai-op is-danger" @click="onDeleteAi(row)">
                    <el-icon :size="18"><delete /></el-icon>
                  </button>
                </el-tooltip>
              </div>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>
    </el-tabs>

    <!-- 数据源编辑对话框 -->
    <el-dialog v-model="dsDialogVisible" :title="dsForm.id ? '编辑数据源' : '新建数据源'" width="520px" append-to-body :close-on-click-modal="false">
      <el-form :model="dsForm" label-width="90px" size="small">
        <el-form-item label="名称" required>
          <el-input v-model="dsForm.name" maxlength="100" />
        </el-form-item>
        <el-form-item label="类型">
          <el-select v-model="dsForm.db_type" @change="onDsTypeChange">
            <el-option label="MySQL" value="mysql" />
            <el-option label="PostgreSQL" value="postgres" />
            <el-option label="SQLite（本地文件）" value="sqlite" />
            <el-option label="Redis（只读命令）" value="redis" />
          </el-select>
        </el-form-item>
        <el-form-item label="主机" required>
          <el-input v-model="dsForm.host" placeholder="127.0.0.1" />
        </el-form-item>
        <el-form-item v-if="dsForm.db_type !== 'sqlite'" label="端口" required>
          <el-input-number v-model="dsForm.port" :min="1" :max="65535" />
        </el-form-item>
        <el-form-item :label="dsForm.db_type === 'redis' ? '库编号' : '数据库'" required>
          <el-input v-model="dsForm.database_name"
            :placeholder="dsForm.db_type === 'redis' ? '0（db index）' : dsForm.db_type === 'sqlite' ? '/data/app.db 或 :memory:' : ''" />
        </el-form-item>
        <el-form-item v-if="dsForm.db_type !== 'sqlite'" label="用户名" :required="dsForm.db_type !== 'redis'">
          <el-input v-model="dsForm.username" :placeholder="dsForm.db_type === 'redis' ? '无密码可留空' : ''" />
        </el-form-item>
        <el-form-item v-if="dsForm.db_type !== 'sqlite'" :label="dsForm.id ? '新密码' : '密码'" :required="!dsForm.id && dsForm.db_type !== 'redis'">
          <el-input v-model="dsForm.password" type="password" show-password
            :placeholder="dsForm.id ? '留空表示不修改' : dsForm.db_type === 'redis' ? '无密码留空' : ''" />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="dsForm.description" type="textarea" :rows="2" maxlength="500" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button size="small" @click="dsDialogVisible = false">取消</el-button>
        <el-button size="small" type="primary" :loading="saving" @click="onSaveDs">保存</el-button>
      </template>
    </el-dialog>

    <!-- 操作编辑对话框 -->
    <el-dialog v-model="opDialogVisible" :title="opForm.id ? '编辑操作' : '新建操作'" width="680px" append-to-body :close-on-click-modal="false">
      <el-form :model="opForm" label-width="90px" size="small">
        <el-form-item label="名称" required>
          <el-input v-model="opForm.name" maxlength="100" />
        </el-form-item>
        <el-form-item label="类型" required>
          <el-radio-group v-model="opForm.op_type" :disabled="!!opForm.id">
            <el-radio-button value="db_query">数据库查询</el-radio-button>
            <el-radio-button value="http_request">接口请求</el-radio-button>
          </el-radio-group>
        </el-form-item>

        <template v-if="opForm.op_type === 'db_query'">
          <el-form-item label="数据源" required>
            <el-select v-model="opForm.datasource_id" placeholder="选择数据银行中的数据源">
              <el-option v-for="d in datasources" :key="d.id" :value="d.id"
                :label="`${d.name}（${d.host}:${d.port}/${d.database_name}）`" />
            </el-select>
          </el-form-item>
          <el-form-item label="SQL（只读）" required>
            <div class="db-sql-wrap">
              <el-input v-model="opForm.sql_text" type="textarea" :rows="5"
                placeholder="仅允许 SELECT 语句，例如：&#10;SELECT id, name FROM users WHERE status = 1" />
              <div class="db-sql-actions">
                <el-button size="small" type="primary" plain :loading="aiSqlLoading" @click="aiSqlVisible = true; loadStatusHint()">
                  <el-icon><promotion /></el-icon>AI 生成 SQL
                </el-button>
                <span class="db-hint">生成后会用本数据源真实试运行校验，通过才可应用</span>
              </div>
            </div>
          </el-form-item>
        </template>
        <template v-else>
          <el-form-item label="方法" required>
            <el-select v-model="opForm.http_method" style="width: 110px">
              <el-option v-for="m in ['GET', 'POST', 'PUT', 'PATCH', 'DELETE']" :key="m" :value="m" :label="m" />
            </el-select>
          </el-form-item>
          <el-form-item label="URL" required>
            <el-input v-model="opForm.http_url" placeholder="https://example.com/api/xxx" />
          </el-form-item>
          <el-form-item label="Headers">
            <el-input v-model="opForm.httpHeadersText" type="textarea" :rows="2" placeholder='{"Authorization": "Bearer xxx"}' />
          </el-form-item>
          <el-form-item label="Body">
            <el-input v-model="opForm.http_body" type="textarea" :rows="3" />
          </el-form-item>
        </template>

        <el-form-item label="捕获规则">
          <div class="db-capture-list">
            <div v-for="(rule, i) in opForm.captureRules" :key="i" class="db-capture-row">
              <el-input v-model="rule.var" placeholder="变量名，如 token（模板用 ${vars.bank.token} 引用）" style="width: 240px" />
              <el-input v-model="rule.path" placeholder="JSONPath，如 $.rows[0].id" style="flex: 1" />
              <el-button size="small" @click="fillTester(rule.path)">测试</el-button>
              <el-button size="small" text type="danger" @click="opForm.captureRules.splice(i, 1)">删除</el-button>
            </div>
            <el-button size="small" @click="opForm.captureRules.push({ var: '', path: '' })">
              <el-icon><plus /></el-icon>添加捕获
            </el-button>
            <div class="db-tester">
              <div class="db-tester-row">
                <el-input v-model="testerPath" placeholder="JSONPath，如 $.rows[0].id" size="small" style="flex: 1" />
                <el-button size="small" type="primary" plain :loading="testerRunning" @click="onTestPath">求值</el-button>
              </div>
              <el-input
                v-model="testerSample"
                type="textarea"
                :rows="3"
                size="small"
                placeholder="样例 JSON（可点试运行后按“用结果填充”）"
              />
              <div class="db-tester-row">
                <el-button size="small" link type="primary" @click="fillTesterFromRun">用上次试运行结果填充</el-button>
                <span v-if="testerResult" class="db-tester-result">取值：{{ testerResult }}</span>
              </div>
            </div>
          </div>
        </el-form-item>

        <el-form-item label="超时(ms)">
          <el-input-number v-model="opForm.timeout_ms" :min="100" :max="30000" :step="500" />
        </el-form-item>
        <el-form-item v-if="opForm.op_type === 'db_query'" label="行数上限">
          <el-input-number v-model="opForm.max_rows" :min="1" :max="1000" />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="opForm.description" type="textarea" :rows="2" maxlength="500" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button size="small" @click="opDialogVisible = false">取消</el-button>
        <el-button size="small" type="primary" :loading="saving" @click="onSaveOp">保存</el-button>
      </template>
    </el-dialog>

    <!-- 变量编辑对话框 -->
    <el-dialog v-model="varDialogVisible" :title="varForm.id ? '编辑变量' : '新建变量'" width="480px" append-to-body :close-on-click-modal="false">
      <el-form :model="varForm" label-width="80px" size="small">
        <el-form-item label="变量名" required>
          <el-input v-model="varForm.name" placeholder="字母开头，含字母/数字/下划线" maxlength="100" />
        </el-form-item>
        <el-form-item label="值">
          <el-input v-model="varForm.value" type="textarea" :rows="3" />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="varForm.description" type="textarea" :rows="2" maxlength="500" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button size="small" @click="varDialogVisible = false">取消</el-button>
        <el-button size="small" type="primary" :loading="saving" @click="onSaveVar">保存</el-button>
      </template>
    </el-dialog>
    <!-- AI 配置编辑对话框 -->
    <el-dialog v-model="aiDialogVisible" :title="aiForm.id ? '编辑 AI 配置' : '新建 AI 配置'" width="560px" append-to-body :close-on-click-modal="false">
      <el-form :model="aiForm" label-width="90px" size="small">
        <el-form-item label="名称" required>
          <el-input v-model="aiForm.name" maxlength="100" placeholder="如：DeepSeek 主力 / 通义千问" />
        </el-form-item>
        <el-form-item label="作用域" required>
          <el-radio-group v-model="aiForm.scope">
            <el-radio-button value="public">公共（管理员）</el-radio-button>
            <el-radio-button value="project">本项目</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="API 地址" required>
          <el-input v-model="aiForm.base_url" placeholder="https://api.deepseek.com/v1" />
        </el-form-item>
        <el-form-item :label="aiForm.id ? '新 Key' : 'API Key'" :required="!aiForm.id">
          <el-input v-model="aiForm.api_key" type="password" show-password
            :placeholder="aiForm.id ? '留空表示不修改' : ''" />
        </el-form-item>
        <el-form-item label="模型" required>
          <el-input v-model="aiForm.model" placeholder="deepseek-chat / qwen-plus / glm-4 等" />
        </el-form-item>
        <el-form-item label="超时(秒)">
          <el-input-number v-model="aiForm.timeout_s" :min="5" :max="300" :step="5" />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="aiForm.remark" type="textarea" :rows="2" maxlength="500" />
        </el-form-item>
        <el-form-item v-if="!aiForm.id" label="激活">
          <el-switch v-model="aiForm.activate" />
          <span class="db-hint" style="margin-left:8px">保存后立即作为{{ aiForm.scope === 'public' ? '公共' : '本项目' }}生效配置</span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button size="small" @click="aiDialogVisible = false">取消</el-button>
        <el-button size="small" type="primary" :loading="saving" @click="onSaveAi">保存</el-button>
      </template>
    </el-dialog>
    <!-- AI 生成 SQL 对话框 -->
    <el-dialog v-model="aiSqlVisible" title="AI 生成 SQL" width="640px" append-to-body :close-on-click-modal="false">
      <el-alert v-if="aiStatusInfo && !aiStatusInfo.enabled" type="info" :closable="false" show-icon
        title="AI 未启用"
        description="请先到「AI 配置」Tab 新建并激活一个 AI 供应商配置。" class="db-hint-alert" />
      <el-form label-position="top" size="small">
        <el-form-item :label="aiSqlConvId ? '继续对话：描述要修改的地方（同一数据源）' : '想查什么？（自然语言描述，AI 会自动读取本数据源的表结构）'" required>
          <el-input v-model="aiSqlIntent" type="textarea" :rows="3"
            placeholder="例如：查最近 10 个注册用户的用户名和创建时间" />
        </el-form-item>
        <el-form-item label="AI 源">
          <ai-source-select v-model="aiSqlSource" :sources="aiSqlSources" />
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
          <pre class="db-pre">{{ aiSqlResult.sql }}</pre>
          <div v-if="aiSqlResult.sample_rows.length" class="db-section-title">样例数据</div>
          <pre v-if="aiSqlResult.sample_rows.length" class="db-pre">{{ formatJson(aiSqlResult.sample_rows) }}</pre>
          <div v-if="(aiSqlResult.capture_suggestions || []).length" class="db-section-title">捕获建议（点击应用）</div>
          <div v-if="(aiSqlResult.capture_suggestions || []).length" class="db-capture-list">
            <div v-for="(s, i) in aiSqlResult.capture_suggestions" :key="i" class="db-capture-row">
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
  </el-drawer>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { encryptField, withFreshPubkey } from '@/api/crypto'
import { INTENT_HINT, meaninglessIntent } from '@/utils/intentGuard'
import { confirmAction } from '@/utils/confirm'
import { Connection, CircleCheck, Delete, Edit, Plus, Promotion, VideoPlay } from '@element-plus/icons-vue'
import {
  activateAIConfig,
  createAIConfig,
  createDataSource,
  createOperation,
  createVariable,
  deleteAIConfig,
  deleteDataSource,
  deleteOperation,
  deleteVariable,
  listAIConfigs,
  listDataSources,
  listOperations,
  listVariables,
  getBankUsage,
  runOperation,
  testJsonPath,
  testDataSource,
  updateOperation,
  updateVariable,
  aiSqlAssist,
  aiSources,
  currentAIConfig,
  type AISourceItem,
  type CurrentAIConfig,
  type SqlAssistResult,
  type BankOperation,
  type BankUsage,
  type BankVariable,
  type DataSource,
} from '@/api/bank'
import AiSourceSelect, { type SourceValue } from './AiSourceSelect.vue'

const props = defineProps<{
  visible: boolean
  projectId: number
  /** 只读（公开项目访客）：隐藏新建/编辑/删除/激活，测试连接与试运行照常用 */
  readonly?: boolean
}>()

const emit = defineEmits<{
  (e: 'update:visible', v: boolean): void
  /** 任何资产变更后通知父级（例：前置步骤下拉需要刷新） */
  (e: 'changed'): void
}>()

const activeTab = ref('datasources')
const datasources = ref<DataSource[]>([])
const operations = ref<BankOperation[]>([])
const variables = ref<BankVariable[]>([])
const aiConfigs = ref<AIConfigItem[]>([])
const saving = ref(false)
const testingId = ref<number | null>(null)
const runningId = ref<number | null>(null)

async function reload() {
  const [ds, ops, vars, ais] = await Promise.all([
    listDataSources(props.projectId),
    listOperations(props.projectId),
    listVariables(props.projectId),
    listAIConfigs(),
  ])
  datasources.value = ds.data
  operations.value = ops.data
  variables.value = vars.data
  aiConfigs.value = ais.data
  try {
    usage.value = (await getBankUsage(props.projectId)).data
  } catch { /* 看板失败不挡主列表 */ }
}
/** REQ-049：引用计数（操作被哪些模板引用 / 变量被引用次数） */
const usage = ref<BankUsage | null>(null)
function opUsedBy(opId: number): { api_id: number; example_id: number; name: string }[] {
  return usage.value?.operations.find((o) => o.op_id === opId)?.used_by || []
}
function varUseCount(name: string): number {
  return usage.value?.variables.find((v) => v.name === name)?.used_by_count || 0
}

function onOpen() {
  reload().catch(() => {/* axios 拦截器已提示 */})
}

// 组件用 v-if 挂载时抽屉已处于打开态，open 事件不会触发——挂载即加载
onMounted(() => {
  onOpen()
})

// ---- 数据源 ----
const dsDialogVisible = ref(false)
const dsForm = ref<Partial<DataSourcePayload> & { id?: number; password?: string }>({})

function openDsDialog(row?: DataSource) {
  dsForm.value = row
    ? { id: row.id, name: row.name, db_type: row.db_type, host: row.host, port: row.port,
        database_name: row.database_name, username: row.username, password: '', description: row.description }
    : { db_type: 'mysql', port: 3306, password: '' }
  dsDialogVisible.value = true
}

// 类型切换联动默认端口；sqlite 无端口/账密，redis 默认 6379
const DS_DEFAULT_PORTS: Record<string, number | null> = { mysql: 3306, postgres: 5432, redis: 6379, sqlite: null }
function onDsTypeChange() {
  const t = dsForm.value.db_type || 'mysql'
  dsForm.value.port = DS_DEFAULT_PORTS[t] ?? undefined as unknown as number
  if (t === 'sqlite') {
    dsForm.value.host = dsForm.value.host || 'localhost'
    dsForm.value.username = dsForm.value.username || '-'
    dsForm.value.password = '-'
  } else if (t === 'redis' && !dsForm.value.id) {
    dsForm.value.username = dsForm.value.username || ''
  }
}

async function onSaveDs() {
  if (props.readonly) return
  saving.value = true
  try {
    const f = dsForm.value
    await withFreshPubkey(async () => {
      // password 传输加密：RSA-OAEP 密文提交（明文不过线）
      const pwEnc = await encryptField(f.password)
      if (f.id) {
        const payload = { ...f } as Record<string, unknown>
        if (!f.password) delete payload.password
        delete payload.password
        if (pwEnc) {
          payload.password_cipher = pwEnc.cipher
          payload.key_id = pwEnc.key_id
        }
        await updateDataSource(props.projectId, f.id, payload)
      } else if (pwEnc) {
        const payload = { ...f } as Record<string, unknown>
        delete payload.password
        payload.password_cipher = pwEnc.cipher
        payload.key_id = pwEnc.key_id
        await createDataSource(props.projectId, payload as Required<DataSourcePayload>)
      } else {
        // 公钥获取失败等极端场景：明文直传兜底（兼容明文协议）
        await createDataSource(props.projectId, f as Required<DataSourcePayload>)
      }
    })
    ElMessage.success('数据源已保存')
    dsDialogVisible.value = false
    await reload()
    emit('changed')
  } finally {
    saving.value = false
  }
}

async function onDeleteDs(row: DataSource) {
  if (props.readonly) return
  if (!(await confirmAction(`删除数据源「${row.name}」？引用它的操作将缺少数据源（执行时会失败），可重新编辑绑定。`, '删除确认'))) return
  await deleteDataSource(props.projectId, row.id)
  ElMessage.success('已删除')
  await reload()
  emit('changed')
}

async function onTestDs(row: DataSource) {
  testingId.value = row.id
  try {
    const { data } = await testDataSource(props.projectId, row.id)
    if (data.ok) ElMessage.success('连接成功')
    else ElMessage.error(`连接失败：${JSON.stringify(data.detail)}`)
  } finally {
    testingId.value = null
  }
}

// ---- 操作 ----
const opDialogVisible = ref(false)
const opForm = ref<Partial<BankOperation> & { captureRules: { var: string; path: string }[]; httpHeadersText: string }>(
  { captureRules: [], httpHeadersText: '' } as never,
)

function openOpDialog(row?: BankOperation) {
  if (row) {
    opForm.value = {
      ...row,
      captureRules: (row.capture_rules || []).map((r) => ({ ...r })),
      httpHeadersText: row.http_headers ? JSON.stringify(row.http_headers) : '',
    }
  } else {
    opForm.value = {
      op_type: 'db_query',
      http_method: 'GET',
      timeout_ms: 5000,
      max_rows: 100,
      captureRules: [],
      httpHeadersText: '',
    } as never
  }
  opDialogVisible.value = true
}

async function onSaveOp() {
  if (props.readonly) return
  saving.value = true
  try {
    const f = opForm.value as Partial<BankOperation> & {
      captureRules: { var: string; path: string }[]
      httpHeadersText: string
    }
    const captureRules = (f.captureRules || [])
      .filter((r) => r.var && r.path)
      .map((r) => ({ var: r.var.trim(), path: r.path.trim() }))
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
    opDialogVisible.value = false
    await reload()
    emit('changed')
  } finally {
    saving.value = false
  }
}

async function onDeleteOp(row: BankOperation) {
  if (props.readonly) return
  if (!(await confirmAction(`删除操作「${row.name}」？已引用它的前置步骤会失效。`, '删除确认'))) return
  await deleteOperation(props.projectId, row.id)
  ElMessage.success('已删除')
  await reload()
  emit('changed')
}

const runResultVisible = ref(false)
const runResult = ref<{ result: unknown; capture: Record<string, unknown> } | null>(null)

/** REQ-050：JSONPath 即时求值（捕获规则保存前验证） */
const testerPath = ref('')
const testerSample = ref('')
const testerResult = ref('')
const testerRunning = ref(false)
function fillTester(path: string) {
  testerPath.value = path || ''
  testerResult.value = ''
}
function fillTesterFromRun() {
  if (runResult.value) {
    testerSample.value = formatJson(runResult.value.result)
    testerResult.value = ''
  }
}
async function onTestPath() {
  if (!testerPath.value.trim()) return
  testerRunning.value = true
  try {
    const { data } = await testJsonPath(props.projectId, testerSample.value, testerPath.value.trim())
    const vals = data.values ?? []
    testerResult.value = vals.length ? vals.map((v) => JSON.stringify(v)).join('、') : '（无命中）'
  } finally {
    testerRunning.value = false
  }
}

async function onRunOp(row: BankOperation) {
  runningId.value = row.id
  try {
    const { data } = await runOperation(props.projectId, row.id)
    runResult.value = data
    runResultVisible.value = true
  } finally {
    runningId.value = null
  }
}

// ---- 变量 ----
const varDialogVisible = ref(false)
const varForm = ref<Partial<BankVariable> & { id?: number }>({})

function openVarDialog(row?: BankVariable) {
  varForm.value = row ? { id: row.id, name: row.name, value: row.value, description: row.description } : {}
  varDialogVisible.value = true
}

async function onSaveVar() {
  if (props.readonly) return
  saving.value = true
  try {
    const f = varForm.value
    if (f.id) await updateVariable(props.projectId, f.id, f as Partial<BankVariable>)
    else await createVariable(props.projectId, f as Partial<BankVariable>)
    ElMessage.success('变量已保存')
    varDialogVisible.value = false
    await reload()
    emit('changed')
  } finally {
    saving.value = false
  }
}

async function onDeleteVar(row: BankVariable) {
  if (props.readonly) return
  if (!(await confirmAction(`删除变量「${row.name}」？模板里引用它的位置将取不到值。`, '删除确认'))) return
  await deleteVariable(props.projectId, row.id)
  ElMessage.success('已删除')
  await reload()
  emit('changed')
}

// ---- AI 配置（数据银行） ----
const testingAiId = ref<number | null>(null)
const aiDialogVisible = ref(false)
const aiForm = ref<Partial<AIConfigPayload> & { id?: number; activate?: boolean }>({})

function openAiDialog(row?: AIConfigItem) {
  aiForm.value = row
    ? {
        id: row.id,
        name: row.name,
        scope: row.scope,
        project_id: row.project_id,
        base_url: row.base_url,
        api_key: '',
        model: row.model,
        timeout_s: row.timeout_s,
        remark: row.remark,
      }
    : { scope: 'public', timeout_s: 60, api_key: '', activate: true }
  aiDialogVisible.value = true
}

/** 思考开关切换（仅已探测支持的配置展示）：写入 thinking_meta.preferred */
async function onToggleThinking(row: AIConfigItem, disable: boolean) {
  const meta = { ...(row.thinking_meta || {}), preferred: disable ? 'off' : 'on' }
  await updateAIConfig(row.id, { thinking_meta: meta } as Partial<AIConfigPayload>)
  row.thinking_meta = meta
  ElMessage.success(disable ? '已关闭思考模式（提速）' : '已开启思考模式')
}

async function onSaveAi() {
  if (props.readonly) return
  saving.value = true
  try {
    const f = aiForm.value
    const payload: Record<string, unknown> = {
      name: f.name,
      scope: f.scope,
      base_url: (f.base_url || '').trim(),
      model: f.model,
      timeout_s: f.timeout_s,
      remark: f.remark,
    }
    if (f.scope === 'project') payload.project_id = props.projectId
    // api_key 传输加密：RSA-OAEP 公钥加密后以 {api_key_cipher, key_id} 提交
    await withFreshPubkey(async () => {
      const aiEnc = await encryptField(f.api_key)
      if (aiEnc) {
        payload.api_key_cipher = aiEnc.cipher
        payload.key_id = aiEnc.key_id
      }
      if (f.id) {
        await updateAIConfig(f.id, payload)
      } else {
        payload.activate = f.activate !== false
        await createAIConfig(payload as unknown as AIConfigPayload)
      }
    })
    ElMessage.success('AI 配置已保存')
    aiDialogVisible.value = false
    await reload()
    emit('changed')
  } finally {
    saving.value = false
  }
}

async function onTestAi(row: AIConfigItem) {
  testingAiId.value = row.id
  try {
    const { data } = await testAIConfigConnectivity(row.id)
    if (data.ok) {
      const models = data.models.length ? `，可用模型（前 ${data.models.length} 个）：${data.models.join('、')}` : ''
      ElMessage.success(`连通成功（${data.url}）${models}`)
    } else {
      ElMessageBox.alert(data.detail || '连通失败', `「${row.name}」连通失败`, { type: 'error' })
    }
  } finally {
    testingAiId.value = null
  }
}

async function onActivateAi(row: AIConfigItem) {
  if (props.readonly) return
  await activateAIConfig(row.id)
  ElMessage.success(`已激活「${row.name}」`)
  await reload()
  emit('changed')
}

async function onDeleteAi(row: AIConfigItem) {
  if (props.readonly) return
  if (!(await confirmAction(`删除 AI 配置「${row.name}」？正在使用它的项目将回退到其他激活配置或环境变量。`, '删除确认'))) return
  await deleteAIConfig(row.id)
  ElMessage.success('已删除')
  await reload()
  emit('changed')
}

// ---- AI 生成 SQL（db_query 操作） ----
const aiSqlVisible = ref(false)
const aiSqlIntent = ref('')
const aiSqlConvId = ref(0) // SQL 会话续用：生成后保存，下轮透传
const aiSqlLoading = ref(false)
const aiSqlResult = ref<SqlAssistResult | null>(null)
const aiStatusInfo = ref<CurrentAIConfig | null>(null)
// SQL 生成的 AI 源切换（与模板助手抽屉复用同一组件）
const aiSqlSource = ref<SourceValue>({ kind: 'default', key: 'default:' })
const aiSqlSources = ref<AISourceItem[]>([])
async function loadAiSqlSources() {
  try {
    aiSqlSources.value = (await aiSources(props.projectId)).data.sources
  } catch {
    aiSqlSources.value = []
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
    ElMessage.error(`变量名「${s.var}」不合法（需字母开头，仅字母/数字/下划线）`)
    return
  }
  opForm.value.captureRules.push({ var: s.var, path: s.path })
  ElMessage.success(`已添加捕获规则 ${s.var}`)
}

function onApplyAiSql() {
  if (aiSqlResult.value?.run_ok) {
    opForm.value.sql_text = aiSqlResult.value.sql
    aiSqlVisible.value = false
    ElMessage.success('已应用到 SQL（记得保存操作）')
  }
}

function formatJson(v: unknown): string {
  try {
    return JSON.stringify(v, null, 2)
  } catch {
    return String(v)
  }
}
</script>

<style scoped>
.db-toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}
.db-hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.db-empty {
  font-size: 12px;
  color: var(--el-text-color-placeholder);
}
.db-section-title {
  font-size: 13px;
  font-weight: 600;
  margin: 10px 0 6px;
}
.db-pre {
  background: var(--el-fill-color-light);
  border-radius: 4px;
  padding: 10px;
  font-size: 12px;
  max-height: 320px;
  overflow: auto;
  margin: 0;
}
.db-run-capture {
  margin-bottom: 8px;
}
.db-cap-tag {
  margin: 2px 4px 2px 0;
}
.db-capture-list {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.db-sql-wrap {
  width: 100%;
}
.db-sql-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 6px;
}
.db-hint-alert {
  margin-bottom: 10px;
}
.db-capture-row {
  display: flex;
  gap: 6px;
  align-items: center;
}
/* REQ-050：JSONPath 即时求值 */
.db-tester {
  margin-top: 8px;
  padding: 8px;
  background: #f8fafc;
  border-radius: 6px;
}
.db-tester-row {
  display: flex;
  gap: 6px;
  align-items: center;
  margin-bottom: 6px;
}
.db-tester-row:last-child { margin-bottom: 0; }
.db-tester-result {
  font-size: 12px;
  color: #67c23a;
  overflow-wrap: anywhere;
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
.ai-op.is-danger {
  color: var(--el-color-danger);
}
.ai-op.is-danger:hover {
  border-color: var(--el-color-danger);
  background: var(--el-color-danger-light-9);
}
.ai-op:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
</style>
