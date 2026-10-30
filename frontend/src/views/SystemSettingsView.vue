<!--
  系统设置 - 仅系统管理员可访问（路由守卫 requiresAdmin + 本页 v-if 兜底）

  分组卡片渲染后端 SETTING_DEFS 注册项：
  - bool → 开关；int → 数字输入；str → 文本输入
  - 环境变量强制项（source=env）开关置灰
-->
<template>
  <app-shell>
    <section v-if="auth.user?.is_admin" class="sys-settings set-page">
      <header class="mp-page-head mp-sec ss-head">
        <div class="ss-title">
          <h1 class="mp-title">{{ t('settings.title') }}</h1>
        </div>
      </header>

      <!-- 每个后端分组一个 Tab + AI 配置 Tab：模块多了一页放不下时按 Tab 切，不再整页堆叠 -->
      <el-tabs v-model="activeTab" class="ss-tabs" @tab-change="onTabChange">
        <el-tab-pane
          v-for="g in groups"
          :key="g.name"
          :label="g.label"
          :name="g.name"
        >
          <el-card class="ss-card" shadow="never">
            <template v-for="it in g.items" :key="it.key">
            <div v-if="it.key !== 'http_allowlist'" class="ss-row">
              <div class="ss-row-main">
                <div class="ss-row-label mp-item-name">
                  {{ it.label_en && currentLocale === 'en' ? it.label_en : it.label }}
                  <el-tag size="small" :type="sourceTag(it)">{{ sourceText(it) }}</el-tag>
                  <el-tag v-if="isDirty(it)" size="small" type="warning" effect="plain">{{ t('settings.unsaved') }}</el-tag>
                  <el-tooltip
                    v-if="it.key === 'ai_allow_private_urls' && it.effective === true"
                    :content="t('settings.privateNetTip')"
                    placement="top"
                    :show-after="150"
                  >
                    <span class="ss-warn-dot" :aria-label="t('settings.privateNetAria')"><el-icon><WarningFilled /></el-icon></span>
                  </el-tooltip>
                </div>
                <div class="ss-row-desc mp-item-desc">{{ it.description_en && currentLocale === 'en' ? it.description_en : it.description }}</div>
              </div>
              <div class="ss-ctrl">
                <el-tooltip
                  v-if="it.type === 'bool'"
                  :disabled="!(it.source === 'env' && it.effective === true)"
                  :content="t('settings.envLocked')"
                  placement="top"
                >
                  <el-switch
                    :model-value="boolDraft(it)"
                    :disabled="switching || isEnvLocked(it)"
                    @update:modelValue="(v: boolean) => setDraft(it.key, v ? 'true' : 'false')"
                  />
                </el-tooltip>
                <el-input
                  v-else-if="it.type === 'int' && unitOf(it.key)"
                  :model-value="draftOf(it)"
                  :disabled="switching"
                  style="width: 220px"
                  class="ss-unit"
                  @update:modelValue="(v: string) => setDraft(it.key, v)"
                >
                  <template #append>{{ unitOf(it.key) }}</template>
                </el-input>
                <el-input-number
                  v-else-if="it.type === 'int'"
                  :model-value="intDraft(it)"
                  :min="it.min ?? undefined"
                  :max="it.max ?? undefined"
                  :disabled="switching"
                  controls-position="right"
                  style="width: 220px"
                  @update:modelValue="(v: number | undefined) => setDraft(it.key, v == null ? '' : String(v))"
                />
                <el-input
                  v-else-if="it.key !== 'login_rate_limit'"
                  :model-value="draftOf(it)"
                  :placeholder="placeholderOf(it)"
                  :disabled="switching"
                  style="width: 220px"
                  @update:modelValue="(v: string) => setDraft(it.key, v)"
                />
                <!-- 限流：双根拼框（次数后缀 + 独立下拉，接缝压边），后端仍存 N/second|minute|hour。
                     次数与单位写的是**同一个**草稿键 `N/unit`，保存时合成一个 PUT ——
                     不会拆成「改了单位次数没跟上」的两段式。 -->
                <div v-else class="ss-rate">
                  <el-input
                    :model-value="rateCount(it)"
                    :disabled="switching"
                    style="width: 149px"
                    class="ss-rate-count"
                    @update:modelValue="(v: string) => setRateCount(it, v)"
                  >
                    <template #suffix><span class="ss-rate-ci">{{ t('settings.rateCountSuffix') }}</span></template>
                  </el-input>
                  <el-select
                    :model-value="rateUnit(it)"
                    :disabled="switching"
                    style="width: 72px; margin-left: -1px"
                    class="ss-rate-unit"
                    @update:modelValue="(u: string) => setRateUnit(it, u)"
                  >
                    <el-option :label="t('settings.unitSecond')" value="second" />
                    <el-option :label="t('settings.unitMinute')" value="minute" />
                    <el-option :label="t('settings.unitHour')" value="hour" />
                  </el-select>
                </div>
              </div>
            </div>
            </template>
            <!-- g.name 来自后端 setting.group（数据而非界面文案）；
                 分组名的多语言随 P3 后端元数据一起做，这里比对的是原始值 -->
            <div v-if="g.name === '出站安全'" class="ss-row">
              <div class="ss-row-main">
                <div class="ss-row-label mp-item-name">{{ t('settings.allowlistName') }}</div>
                <div class="ss-row-desc mp-item-desc">{{ t('settings.allowlistCount', { n: allowlistCount }) }}</div>
              </div>
              <div class="ss-ctrl">
                <el-button size="small" :disabled="!httpPrivateAllowed" @click="allowVisible = true">{{ t('settings.manage') }}</el-button>
              </div>
            </div>
            <!-- 每 Tab 一条操作条（2026-10-10：由「改一下存一下」改为显式提交）。
                 只提交**本 Tab** 改过的项 —— 跨 Tab 攒着一起存会让用户不知道
                 刚才那下保存到底存了哪些。 -->
            <div class="ss-actions">
              <span class="ss-actions-tip">
                {{ dirtyOf(g).length ? t('settings.dirtyCount', { n: dirtyOf(g).length }) : t('settings.noChanges') }}
              </span>
              <el-button size="small" :disabled="dirtyOf(g).length === 0" @click="resetTab(g)">{{ t('common.action.reset') }}</el-button>
              <el-button
                size="small"
                type="primary"
                :loading="switching"
                :disabled="dirtyOf(g).length === 0"
                @click="onSaveTab(g)"
              >{{ t('common.action.save') }}</el-button>
            </div>
          </el-card>
        </el-tab-pane>
        <el-tab-pane :label="t('settings.tabAi')" name="providers">
          <el-card class="ss-card" shadow="never">
            <!-- 2026-10-13 用户要求：**只删第一行标题**（"系统配置（Key 由系统托管）"，
                 那行字号较大），下面那行描述保留。
                 ⚠️ .ss-row-main 必须留着：.ss-row 是 justify-content:space-between，
                    只剩 .ss-ctrl 一个子项时按钮会落到**左侧起点**而不是右侧。 -->
            <div class="ss-row">
              <div class="ss-row-main">
                <div class="ss-row-desc">{{ t('settings.providersIntro') }}</div>
              </div>
              <div class="ss-ctrl">
                <el-button size="small" type="primary" @click="provDialogVisible = true; provForm = { api_format: 'openai_chat', is_enabled: true, default_timeout_s: 180, default_max_tokens: undefined }">{{ t('settings.newProvider') }}</el-button>
              </div>
            </div>
        <el-table :data="providers" size="small" border style="margin-top: 12px">
          <el-table-column prop="name" :label="t('settings.colName')" min-width="120" />
          <el-table-column prop="model" :label="t('settings.colModel')" min-width="120" show-overflow-tooltip />
          <el-table-column :label="t('settings.colProtocol')" width="110">
            <template #default="{ row }">{{ provProto(row.api_format) }}</template>
          </el-table-column>
          <el-table-column :label="t('settings.colAddress')" min-width="170" show-overflow-tooltip>
            <template #default="{ row }">{{ row.base_url }}</template>
          </el-table-column>
          <el-table-column :label="t('settings.colStatus')" width="80">
            <template #default="{ row }">
              <el-tag size="small" :type="row.is_enabled ? 'success' : 'info'">{{ row.is_enabled ? t('settings.enabled') : t('settings.disabled') }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column :label="t('settings.colHostedKey')" width="90">
            <template #default="{ row }">
              <el-tag size="small" :type="row.has_hosted_key ? 'success' : 'info'">{{ row.has_hosted_key ? t('settings.configured') : t('settings.unconfigured') }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column :label="t('settings.colPersonalUse')" width="100" align="center">
            <template #default="{ row }">
              <el-tooltip :content="t('settings.personalUseHint')" placement="top" :show-after="150">
                <el-switch
                  :model-value="!!row.allow_personal_use"
                  :loading="personalUseSaving.has(row.id)"
                  @update:modelValue="(v: boolean) => onTogglePersonalUse(row, v)"
                />
              </el-tooltip>
            </template>
          </el-table-column>
          <el-table-column :label="t('settings.colOps')" width="220" align="center">
            <template #default="{ row }">
              <el-button link type="primary" size="small" @click="openProvDialog(row)">{{ t('common.action.edit') }}</el-button>
              <el-button link type="success" size="small" @click="onTestProv(row)">{{ t('settings.test') }}</el-button>
              <el-button link type="warning" size="small" @click="openGrantDialog('ai', row)">{{ t('settings.grant') }}</el-button>
              <el-button link type="danger" size="small" @click="onDeleteProv(row)">{{ t('common.action.delete') }}</el-button>
            </template>
          </el-table-column>
        </el-table>
          </el-card>
        </el-tab-pane>
        <el-tab-pane :label="t('settings.tabDs')" name="dspresets">
          <el-card class="ss-card" shadow="never">
            <!-- 同上：只删标题行「系统级数据源模板（不存密码）」，描述保留；
                 .ss-row-main 留着把按钮顶回右侧。 -->
            <div class="ss-row">
              <div class="ss-row-main">
                <div class="ss-row-desc">{{ t('settings.dsPresetsIntro') }}</div>
              </div>
              <div class="ss-ctrl">
                <el-button size="small" type="primary" @click="dsProvDialogVisible = true; dsProvForm = { db_type: 'mysql' }">{{ t('settings.newPreset') }}</el-button>
              </div>
            </div>
        <el-table :data="dsPresets" size="small" border style="margin-top: 12px">
          <el-table-column prop="name" :label="t('settings.colName')" min-width="120" />
          <el-table-column prop="db_type" :label="t('settings.colType')" width="100" />
          <el-table-column :label="t('settings.colAddress')" min-width="150" show-overflow-tooltip>
            <template #default="{ row }">{{ row.host }}:{{ row.port ?? '-' }}</template>
          </el-table-column>
          <el-table-column prop="database_name" :label="t('settings.colDatabase')" min-width="110" />
          <el-table-column :label="t('settings.colStatus')" width="80">
            <template #default="{ row }">
              <el-tag size="small" :type="row.is_enabled ? 'success' : 'info'">{{ row.is_enabled ? t('settings.enabled') : t('settings.disabled') }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column :label="t('settings.colOps')" width="180" align="center">
            <template #default="{ row }">
              <el-button link type="primary" size="small" @click="openDsProvDialog(row)">{{ t('common.action.edit') }}</el-button>
              <el-button link type="warning" size="small" @click="openGrantDialog('ds', row)">{{ t('settings.grant') }}</el-button>
              <el-button link type="danger" size="small" @click="onDeleteDsProv(row)">{{ t('common.action.delete') }}</el-button>
            </template>
          </el-table-column>
        </el-table>
          </el-card>
        </el-tab-pane>
      </el-tabs>
      <el-dialog v-model="provDialogVisible" :title="provForm.id ? t('settings.dialogEditProvider') : t('settings.dialogNewProvider')" width="520px" append-to-body class="ss-form-dialog">
        <el-form :model="provForm" label-width="90px" size="small">
          <el-form-item :label="t('settings.fieldName')" required>
            <el-input v-model="provForm.name" maxlength="100" />
          </el-form-item>
          <el-form-item :label="t('settings.fieldProtocol')" required>
            <el-select v-model="provForm.api_format" style="width: 100%">
              <el-option :label="t('settings.protocolOpenaiOption')" value="openai_chat" />
              <el-option :label="t('settings.protocolAnthropicOption')" value="anthropic" />
              <el-option :label="t('settings.protocolResponsesOption')" value="openai_responses" />
            </el-select>
          </el-form-item>
          <el-form-item :label="t('settings.fieldApiUrl')" required>
            <el-input v-model="provForm.base_url" placeholder="https://api.example.com/v1" />
            <span class="ss-hint">{{ t('settings.versionHint') }}</span>
          </el-form-item>
          <el-form-item :label="t('settings.fieldModel')" required>
            <el-input v-model="provForm.model" />
          </el-form-item>
          <el-form-item :label="t('settings.fieldApiKey')">
            <el-input v-model="provForm.api_key" type="password" show-password autocomplete="new-password"
              :placeholder="t('settings.keyPlaceholder')" />
            <span class="ss-hint">{{ t('settings.keyHint') }}</span>
          </el-form-item>
          <el-form-item :label="t('settings.fieldTimeout')">
            <el-input-number v-model="provForm.default_timeout_s" :min="5" :max="300" />
          </el-form-item>
          <!-- Token预算（2026-10-13）：与项目域 AI 配置同义同源（同一张 AIConfig 表）。
               留空 = **不限制**（用模型自己的输出上限）。填了就把生成压到那个数。 -->
          <el-form-item :label="t('settings.fieldBudget')">
            <el-input-number v-model="provForm.default_max_tokens" :min="256" :max="200000"
              :step="1000" controls-position="right" :placeholder="t('settings.budgetEmpty')" />
            <span class="ss-hint ss-hint-inline">{{ t('settings.budgetEmpty') }}</span>
          </el-form-item>
          <el-form-item :label="t('settings.fieldProxy')">
            <el-input v-model="provForm.default_proxy_url" :placeholder="t('settings.proxyPlaceholder')" />
          </el-form-item>
          <el-form-item :label="t('settings.fieldEnabled')">
            <el-switch v-model="provForm.is_enabled" />
          </el-form-item>
          <el-form-item :label="t('common.field.notes')">
            <el-input v-model="provForm.remark" type="textarea" :rows="2" maxlength="500" />
          </el-form-item>
        </el-form>
        <template #footer>
          <el-button
            v-if="provForm.id && provEditingHasKey"
            size="small" type="danger" plain :loading="provSaving" @click="onClearProvKey"
          >{{ t('settings.clearHostedKey') }}</el-button>
          <el-button size="small" @click="provDialogVisible = false">{{ t('common.action.cancel') }}</el-button>
          <el-button size="small" type="primary" :loading="provSaving" @click="onSaveProv">{{ t('common.action.save') }}</el-button>
        </template>
      </el-dialog>
      <el-dialog v-model="provTestVisible" :title="t('settings.testDialogTitle')" width="440px" append-to-body>
        <el-form label-width="90px" size="small">
          <el-form-item :label="t('settings.keySource')">
            <el-radio-group v-model="provTestMode">
              <el-radio value="stored" :disabled="!provTestHasKey">{{ t('settings.useStoredKey') }}</el-radio>
              <el-radio value="input">{{ t('settings.useInputKey') }}</el-radio>
            </el-radio-group>
          </el-form-item>
          <el-form-item v-if="provTestMode === 'input'" label="API Key" required>
            <el-input v-model="provTestKey" type="password" show-password :placeholder="t('settings.testKeyPlaceholder')" />
          </el-form-item>
          <el-alert v-else-if="!provTestHasKey" type="warning" :closable="false" show-icon
            :title="t('settings.noHostedKeyAlert')" />
          <div class="ss-row-desc">{{ t('settings.testCostHint') }}</div>
        </el-form>
        <template #footer>
          <el-button size="small" @click="provTestVisible = false">{{ t('common.action.cancel') }}</el-button>
          <el-button size="small" type="primary" :loading="provSaving" :disabled="provTestMode === 'stored' && !provTestHasKey" @click="onDoTestProv">{{ t('settings.test') }}</el-button>
        </template>
      </el-dialog>
      <el-dialog v-model="dsProvDialogVisible" :title="dsProvForm.id ? t('settings.dialogEditPreset') : t('settings.dialogNewPreset')" width="520px" append-to-body class="ss-form-dialog">
        <el-form :model="dsProvForm" label-width="90px" size="small">
          <el-form-item :label="t('settings.fieldName')" required>
            <el-input v-model="dsProvForm.name" maxlength="100" />
          </el-form-item>
          <el-form-item :label="t('settings.fieldType')" required>
            <el-select v-model="dsProvForm.db_type" style="width: 100%">
              <el-option label="MySQL" value="mysql" />
              <el-option label="PostgreSQL" value="postgres" />
              <el-option :label="t('settings.typeSqlite')" value="sqlite" />
              <el-option :label="t('settings.typeRedis')" value="redis" />
            </el-select>
          </el-form-item>
          <el-form-item :label="t('settings.fieldHost')" required>
            <el-input v-model="dsProvForm.host" placeholder="127.0.0.1" />
          </el-form-item>
          <el-form-item v-if="dsProvForm.db_type !== 'sqlite'" :label="t('settings.fieldPort')">
            <el-input-number v-model="dsProvForm.port" :min="1" :max="65535" />
          </el-form-item>
          <el-form-item :label="dsProvForm.db_type === 'redis' ? t('settings.fieldDbIndex') : t('settings.fieldDatabase')">
            <el-input v-model="dsProvForm.database_name" />
          </el-form-item>
          <el-form-item v-if="dsProvForm.db_type !== 'sqlite'" :label="t('settings.fieldUser')">
            <el-input v-model="dsProvForm.username" />
          </el-form-item>
          <el-form-item :label="t('settings.fieldEnabled')">
            <el-switch v-model="dsProvForm.is_enabled" />
          </el-form-item>
          <el-form-item :label="t('common.field.notes')">
            <el-input v-model="dsProvForm.remark" type="textarea" :rows="2" maxlength="500" />
          </el-form-item>
        </el-form>
        <template #footer>
          <el-button size="small" @click="dsProvDialogVisible = false">{{ t('common.action.cancel') }}</el-button>
          <el-button size="small" type="primary" :loading="dsProvSaving" @click="onSaveDsProv">{{ t('common.action.save') }}</el-button>
        </template>
      </el-dialog>
      <!-- 授权管理：已授权项目列表 + 按名称搜索批量授权 -->
      <el-dialog v-model="grantVisible" :title="t('settings.grantTitle', { name: grantTargetName })" width="560px" append-to-body>
        <el-input
          v-model="grantSearch"
          :placeholder="t('settings.grantSearchPlaceholder')"
          clearable
          size="small"
          style="margin-bottom: 12px"
          @keyup.enter="onGrantSearch"
          @clear="onGrantSearch"
        />
        <el-table :data="grantCandidates" size="small" max-height="260" :empty-text="t('settings.noMatchProjects')">
          <el-table-column prop="name" :label="t('settings.colProject')" min-width="160" />
          <el-table-column prop="code" :label="t('settings.colCode')" min-width="120" />
          <el-table-column :label="t('settings.colStatus')" width="100">
            <template #default="{ row }">
              <el-tag v-if="grantedIds.has(row.id)" size="small" type="success">{{ t('settings.granted') }}</el-tag>
              <span v-else class="grant-un">{{ t('settings.ungranted') }}</span>
            </template>
          </el-table-column>
          <el-table-column :label="t('settings.colOps')" width="90" align="right">
            <template #default="{ row }">
              <el-button
                v-if="!grantedIds.has(row.id)"
                link type="primary" size="small" :loading="grantSaving" @click="onGrantOne(row)"
              >{{ t('settings.grant') }}</el-button>
              <el-button
                v-else
                link type="danger" size="small" :loading="grantSaving" @click="onRevokeOne(row)"
              >{{ t('settings.revoke') }}</el-button>
            </template>
          </el-table-column>
        </el-table>
        <div v-if="grantKind === 'ai'" class="grant-hint">{{ t('settings.grantHintAi') }}</div>
        <div v-else class="grant-hint">{{ t('settings.grantHintDs') }}</div>
        <!-- 用户级授权（仅 AI 托管 Key）：按项目逐成员授权，负责人/管理员短路默认可用 -->
        <template v-if="grantKind === 'ai'">
          <el-divider content-position="left">{{ t('settings.membersTitle') }}</el-divider>
          <div class="grant-usersub">{{ t('settings.membersSub') }}</div>
          <el-select
            v-model="userGrantProjectId"
            :placeholder="t('settings.selectGrantedProject')"
            size="small"
            style="width: 100%; margin-bottom: 8px"
            @change="refreshUserGrants"
          >
            <el-option
              v-for="p in grantedProjects"
              :key="p.id"
              :value="p.id"
              :label="t('settings.projectOption', { name: p.name, code: p.code })"
            />
          </el-select>
          <el-table :data="projectMembers" size="small" max-height="220" :empty-text="t('settings.noProjectSelected')">
            <el-table-column :label="t('settings.colMember')" min-width="140">
              <template #default="{ row }">{{ row.username }}{{ row.display_name ? `（${row.display_name}）` : '' }}</template>
            </el-table-column>
            <el-table-column :label="t('settings.colRole')" width="90">
              <template #default="{ row }">{{ memberRoleText(row.role) }}</template>
            </el-table-column>
            <el-table-column :label="t('settings.colSystemKey')" width="150">
              <template #default="{ row }">
                <el-tag v-if="isPrivilegedMember(row)" size="small" type="success">{{ t('settings.defaultAvailable') }}</el-tag>
                <el-tag v-else-if="grantedUserIds.has(row.user_id)" size="small" type="success">{{ t('settings.granted') }}</el-tag>
                <span v-else class="grant-un">{{ t('settings.ungranted') }}</span>
              </template>
            </el-table-column>
            <el-table-column :label="t('settings.colOps')" width="90" align="right">
              <template #default="{ row }">
                <template v-if="!isPrivilegedMember(row)">
                  <el-button
                    v-if="!grantedUserIds.has(row.user_id)"
                    link type="primary" size="small" :loading="userGrantSaving" @click="onGrantUser(row)"
                  >{{ t('settings.grant') }}</el-button>
                  <el-button
                    v-else
                    link type="danger" size="small" :loading="userGrantSaving" @click="onRevokeUser(row)"
                  >{{ t('settings.revoke') }}</el-button>
                </template>
              </template>
            </el-table-column>
          </el-table>
        </template>
        <template #footer>
          <el-button size="small" @click="grantVisible = false">{{ t('settings.close') }}</el-button>
        </template>
      </el-dialog>
      <!-- HTTP 回调白名单：总开关关闭时不可管理；非法条目标红且阻止保存 -->
      <el-dialog v-model="allowVisible" :title="t('settings.allowTitle')" width="560px" append-to-body @open="openAllow">
        <div class="allow-hint">{{ t('settings.allowHint') }}</div>
        <el-table :data="allowRows" size="small" max-height="260" :empty-text="t('settings.noEntries')">
          <el-table-column :label="t('settings.colValue')" min-width="220">
            <template #default="{ row, $index }">
              <el-input
                v-model="allowRows[$index]"
                size="small"
                :placeholder="t('settings.valuePlaceholder')"
                :class="{ 'allow-bad': allowEntryError(row) }"
              />
            </template>
          </el-table-column>
          <el-table-column :label="t('settings.colType')" width="90">
            <template #default="{ row }">
              <el-tooltip :content="allowEntryError(row)" placement="top" :disabled="!allowEntryError(row)">
                <el-tag size="small" :type="allowTypeTag(row)">{{ allowEntryType(row) }}</el-tag>
              </el-tooltip>
            </template>
          </el-table-column>
          <el-table-column :label="t('settings.colOps')" width="70" align="right">
            <template #default="{ $index }">
              <el-button link type="danger" size="small" @click="removeAllow($index)">{{ t('common.action.delete') }}</el-button>
            </template>
          </el-table-column>
        </el-table>
        <div class="allow-add">
          <el-input
            v-model="allowNew"
            size="small"
            :placeholder="t('settings.addPlaceholder')"
            @keyup.enter="addAllow"
          />
          <el-button size="small" :disabled="!allowNewParts.length || !!allowNewError" @click="addAllow">{{ t('settings.add') }}</el-button>
        </div>
        <div v-if="allowNewError" class="allow-err">{{ allowNewError }}</div>
        <div v-if="allowInvalidCount > 0" class="allow-err">{{ t('settings.invalidCount', { n: allowInvalidCount }) }}</div>
        <template #footer>
          <el-button size="small" @click="allowVisible = false">{{ t('common.action.cancel') }}</el-button>
          <el-button size="small" type="primary" :loading="allowSaving" :disabled="allowInvalidCount > 0" @click="onSaveAllow">{{ t('common.action.save') }}</el-button>
        </template>
      </el-dialog>
    </section>
  </app-shell>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { WarningFilled } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useI18n } from 'vue-i18n'
import { currentLocale } from '@/locales/index.ts'
import AppShell from '@/components/AppShell.vue'
import { useAuthStore } from '@/stores/auth'
import {
  fetchSystemSettings,
  updateSystemSetting,
  type SystemSettingItem,
} from '@/api/systemSettings'
import {
  createAIProvider,
  createDSPreset,
  deleteAIProvider,
  deleteDSPreset,
  grantAIProvider,
  grantAIUsers,
  grantDSPreset,
  listAIGrants,
  listAIProviders,
  listAIUserGrants,
  listDSGrants,
  listDSPresets,
  revokeAIGrant,
  revokeAIUserGrant,
  revokeDSGrant,
  testAIProvider,
  updateAIProvider,
  updateDSPreset,
  type AIProvider,
  type AIProviderPayload,
  type AIUserGrant,
  type DSPreset,
  type DSPresetPayload,
} from '@/api/aiProviders'
import { confirmAction } from '@/utils/confirm'
import { specificErrorText, userFacingErrorText } from '@/utils/errorText'
import {
  boolDraft as draftBool,
  describeSkip,
  dirtyOf as draftDirtyOf,
  draftOf as rawDraftOf,
  intDraft as draftInt,
  isDirty as draftIsDirty,
  isEnvLocked,
  parseRate,
  planTabSave,
  rateCount as draftRateCount,
  rateUnit as draftRateUnit,
  setRateCount as applyRateCount,
  setRateUnit as applyRateUnit,
} from '@/utils/systemSettingsDraft'
import { listProjects } from '@/api/projects'
import { listMembers, type ProjectMember } from '@/api/members'

const { t } = useI18n()

/** 按当前语言取设置项文案；后端未提供英文时退回中文（`label_en` 为空串也算未提供）。 */
function labelOf(it: SystemSettingItem): string {
  return currentLocale.value === 'en' && it.label_en ? it.label_en : it.label
}

/** 输入框提示同理。后端 `placeholder_en` 缺省时等于 `placeholder`（中文）。 */
function placeholderOf(it: SystemSettingItem): string {
  return currentLocale.value === 'en' && it.placeholder_en ? it.placeholder_en : (it.placeholder ?? '')
}
const auth = useAuthStore()
const loading = ref(false)
const switching = ref(false)
const settings = ref<SystemSettingItem[]>([])
/** 当前 Tab：默认第一个后端分组；后端新增分组自动成为新 Tab */
const activeTab = ref('')

/**
 * 分组：Tab 的 `name` 仍用后端中文原值（`activeTab` 与之比对，且后端分组是
 * 稳定标识），**显示的 label 走当前语言**。双语都从后端拿（`group` /
 * `group_en`），前端不维护第二张分组译名表 —— 新增分组时漏译会比漏一个
 * label 更显眼，而两张表必然漂移。
 */
const groups = computed(() => {
  const order: string[] = []
  const map = new Map<string, SystemSettingItem[]>()
  for (const it of settings.value) {
    if (!map.has(it.group)) {
      map.set(it.group, [])
      order.push(it.group)
    }
    map.get(it.group)!.push(it)
  }
  return order.map((name) => ({
    name,
    label: currentLocale.value === 'en' ? (map.get(name)![0].group_en ?? name) : name,
    items: map.get(name)!,
  }))
})

function sourceTag(it: SystemSettingItem) {
  return it.source === 'db' ? 'success' : it.source === 'env' ? 'warning' : 'info'
}
function sourceText(it: SystemSettingItem) {
  return it.source === 'db' ? t('settings.sourceDb') : it.source === 'env' ? t('settings.sourceEnv') : t('settings.sourceDefault')
}

/** 草稿：key → 用户本次输入的字符串。控件唯一真值来源，只在 setDraft 被写。 */
const drafts = ref<Record<string, string>>({})
/** 模板用的薄壳：把 ref 摊平传给纯函数（逻辑与断言都在 util 里） */
const draftOf = (it: SystemSettingItem) => rawDraftOf(it, drafts.value)
const boolDraft = (it: SystemSettingItem) => draftBool(it, drafts.value)
const intDraft = (it: SystemSettingItem) => draftInt(it, drafts.value)
const rateCount = (it: SystemSettingItem) => draftRateCount(it, drafts.value)
const rateUnit = (it: SystemSettingItem) => draftRateUnit(it, drafts.value)
function setDraft(key: string, v: string) {
  drafts.value[key] = v
}
function setRateCount(it: SystemSettingItem, v: string) {
  drafts.value = applyRateCount(it, drafts.value, v)
}
function setRateUnit(it: SystemSettingItem, u: string) {
  drafts.value = applyRateUnit(it, drafts.value, u)
}

async function load() {
  loading.value = true
  try {
    const s = await fetchSystemSettings()
    settings.value = s.data.settings
    drafts.value = {}
    if (!groups.value.some((g) => g.name === activeTab.value)) {
      activeTab.value = groups.value[0]?.name ?? 'providers'
    }
    // prevTab 与 activeTab 对齐：load() 可能把 Tab 拨到第一个分组，
    // 不同步的话 onTabChange 的回滚会指向一个已经不存在的 Tab。
    prevTab.value = activeTab.value
  } catch (e: any) {
    ElMessage.error(specificErrorText(e) || t('settings.loadFailed'))
  } finally {
    loading.value = false
  }
  try {
    providers.value = (await listAIProviders()).data
  } catch {
    providers.value = []
  }
  try {
    dsPresets.value = (await listDSPresets()).data
  } catch {
    dsPresets.value = []
  }
}

// ---- AI 配置 ----
const providers = ref<AIProvider[]>([])
const provDialogVisible = ref(false)
const provSaving = ref(false)
const provForm = ref<Partial<AIProviderPayload> & { id?: number }>({})
const provTestVisible = ref(false)
const provTestKey = ref('')
const provTestId = ref(0)
/** 测试 Key 来源：stored=用已存托管 Key（不传 Key），input=本次输入 */
const provTestMode = ref<'stored' | 'input'>('input')
const provTestHasKey = ref(false)
/** 编辑态是否有托管 Key（清除按钮显隐用；Key 本体永不回显） */
const provEditingHasKey = ref(false)

function provProto(fmt?: string) {
  if (fmt === 'anthropic') return 'Anthropic'
  if (fmt === 'openai_responses') return 'Responses'
  return t('settings.protocolOpenai')
}

function openProvDialog(row?: AIProvider) {
  if (row) {
    // Key 永不回显：编辑态清空 Key 框，留空提交表示不轮换
    const { has_hosted_key: _hk, ...rest } = row
    provForm.value = { ...rest, api_key: '' }
    provEditingHasKey.value = !!row.has_hosted_key
  } else {
    provForm.value = { api_format: 'openai_chat', is_enabled: true, default_timeout_s: 180, default_max_tokens: undefined }
    provEditingHasKey.value = false
  }
  provDialogVisible.value = true
}

/** 个人可用开关：只发这一个字段（后端 partial update），失败回滚避免界面说谎 */
const personalUseSaving = reactive(new Set<number>())

async function onTogglePersonalUse(row: AIProvider, value: boolean) {
  const prev = !!row.allow_personal_use
  row.allow_personal_use = value
  personalUseSaving.add(row.id)
  try {
    await updateAIProvider(row.id, { allow_personal_use: value })
    ElMessage.success(t('settings.personalUseSaved'))
  } catch (e: unknown) {
    row.allow_personal_use = prev
    ElMessage.error(specificErrorText(e) || t('settings.personalUseFailed'))
  } finally {
    personalUseSaving.delete(row.id)
  }
}

async function onSaveProv() {
  provSaving.value = true
  try {
    const f = provForm.value
    // 显式白名单组装：不把 id/has_hosted_key 等回显字段发给后端；api_key 有填才发（写-only）
    const payload: Record<string, unknown> = {
      name: f.name,
      api_format: f.api_format,
      base_url: f.base_url,
      model: f.model,
      default_timeout_s: f.default_timeout_s,
      // token 预算：空串/未填 → null（后端按"清空=回落后端默认"处理）。
      // ⚠️ 不能省：这个页面是显式白名单组装，漏一个字段就等于界面上能填但保存无效。
      default_max_tokens: f.default_max_tokens ?? null,
      default_proxy_url: (f.default_proxy_url || '').trim() || null,
      is_enabled: f.is_enabled ?? true,
      remark: f.remark,
    }
    if (((f.api_key as string | undefined) || '').trim()) {
      payload.api_key = ((f.api_key as string) || '').trim()
    }
    if (f.id) {
      await updateAIProvider(f.id, payload)
    } else {
      await createAIProvider(payload as unknown as AIProviderPayload)
    }
    ElMessage.success(t('settings.saved'))
    provDialogVisible.value = false
    providers.value = (await listAIProviders()).data
  } finally {
    provSaving.value = false
  }
}

/** 清除托管 Key：转为无 Key 配置（被授项目将无法使用该 Key，需二次确认；空串语义后端支持） */
async function onClearProvKey() {
  const f = provForm.value
  if (!f.id) return
  const ok = await confirmAction(
    t('settings.clearKeyConfirm'),
    t('settings.clearKeyTitle'),
  )
  if (!ok) return
  provSaving.value = true
  try {
    await updateAIProvider(f.id, { api_key: '' })
    ElMessage.success(t('settings.clearedKey'))
    provEditingHasKey.value = false
    provForm.value.api_key = ''
    provDialogVisible.value = false
    providers.value = (await listAIProviders()).data
  } catch (e: unknown) {
    ElMessage.error(specificErrorText(e) || t('settings.clearFailed'))
  } finally {
    provSaving.value = false
  }
}

async function onDeleteProv(row: AIProvider) {
  if (!(await confirmAction(t('settings.deleteConfirm', { name: row.name }), t('settings.deleteTitle')))) return
  const { data } = await deleteAIProvider(row.id)
  ElMessage.success(t('settings.deletedDetail', { revoked: data.revoked_projects, defaults: data.cleared_defaults }))
  providers.value = (await listAIProviders()).data
}

function onTestProv(row: AIProvider) {
  provTestId.value = row.id
  provTestKey.value = ''
  // 有托管 Key 默认用已存 Key 测；未配置只能本次输入
  provTestHasKey.value = !!row.has_hosted_key
  provTestMode.value = row.has_hosted_key ? 'stored' : 'input'
  provTestVisible.value = true
}

async function onDoTestProv() {
  const key = provTestMode.value === 'stored' ? undefined : provTestKey.value.trim()
  if (provTestMode.value === 'input' && !key) {
    ElMessage.warning(t('settings.keyRequired'))
    return
  }
  provSaving.value = true
  try {
    const { data } = await testAIProvider(provTestId.value, key)
    if (data.ok) ElMessage.success(t('settings.testOk', { url: data.url }))
    else ElMessageBox.alert(data.detail || t('settings.testFailed'), t('settings.testAlertTitle'), { type: 'error' })
  } finally {
    provSaving.value = false
  }
}

/** int 型配置的框内单位（秒/分钟）；无单位走数字步进器 */
function unitOf(key: string): string {
  if (key === 'ai_timeout_s') return t('settings.unitSecond')
  if (key === 'jwt_expires_min') return t('settings.unitMinute')
  return ''
}

/** 次数输入转整数：非法/越界回 undefined（上限沿用原步进器 100000） */
function toCount(v: string): number | undefined {
  const n = Math.floor(Number(v))
  if (!Number.isFinite(n) || n > 100000) return undefined
  return n
}

/* ---------------------------------------------------------------------------
 * 草稿模型（2026-10-10：改一下存一下 → 点保存才提交）
 *
 * 原实现每个控件的 @change 直接 PUT 单个 key，存完 load() 全量回读。三个毛病：
 *   1. 改错立即生效，没有反悔的机会；
 *   2. 一屏改多项就是 N 次 PUT + N 次全量 GET，浪费且慢；
 *   3. 半路失败时 load() 把用户**正在输入的其它项**一起冲掉。
 *
 * 现在 drafts 是所有类型的唯一真值来源，控件只写草稿、不发请求；
 * 「脏」= 有草稿且与库里值不同；保存按 Tab 分组串行提交。
 *
 * 纯逻辑（脏判定 / 限流双控件合成 / 提交前校验）都在
 * `utils/systemSettingsDraft.ts`，那里有 node 断言钉住。
 * 下面这些只是把 drafts 的 ref 传进去的薄壳。
 * ------------------------------------------------------------------------ */

/** 某项是否有未保存改动（env 锁定项永不算脏）。 */
function isDirty(it: SystemSettingItem): boolean {
  return draftIsDirty(it, drafts.value)
}

/** 某 Tab 内所有脏项。 */
function dirtyOf(g: { items: SystemSettingItem[] }): SystemSettingItem[] {
  return draftDirtyOf(g.items, drafts.value)
}

function anyDirty(): boolean {
  return settings.value.some(isDirty)
}

/** 丢弃某 Tab 的草稿（不碰库里值）。 */
function resetTab(g: { items: SystemSettingItem[] }) {
  for (const it of dirtyOf(g)) delete drafts.value[it.key]
}

/**
 * 保存某 Tab 的脏项。**串行**而不是 Promise.all：
 * 每项独立 PUT，任意一项失败都不该让已成功的项被回滚（它们已经落库了）。
 * 失败项保留草稿，让用户看得见「哪几项没存上」，而不是整页弹回原值。
 */
async function onSaveTab(g: { items: SystemSettingItem[] }) {
  const plan = planTabSave(g.items, drafts.value)
  if (!plan.length || switching.value) return
  switching.value = true
  const failed: string[] = []
  let ok = 0
  try {
    for (const step of plan) {
      if (step.kind === 'skip') {
        // 前端就能判定的非法值：根本不发请求（发出去注定 4xx，
        // 提示还会从「这里填错了」退化成「后端说不行」）
        failed.push(describeSkip(step.item, drafts.value[step.item.key] ?? ''))
        continue
      }
      try {
        await updateSystemSetting(step.item.key, step.value)
        delete drafts.value[step.item.key]
        ok++
      } catch (e: any) {
        failed.push(t('settings.stepFailed', { label: step.item.label, message: specificErrorText(e) || t('settings.saveFailed') }))
      }
    }
  } finally {
    switching.value = false
  }
  // 回读库里的真实值（成功项的值变了，env 生效值也可能被环境刷新）
  await load()
  if (!failed.length) {
    ElMessage.success(t('settings.savedCount', { n: ok }))
  } else {
    ElMessage.error(t('settings.partialSaved', { ok, failed: failed.length, list: failed.join(t('common.sep.semicolon')) }))
  }
}

/**
 * 切 Tab 前拦一道。
 *
 * ⚠️ 这里**不能**用 `activeTab.value` 去反查「切走前是哪个 Tab」：
 * el-tabs 的 `setCurrentName` 是先 emit `tab-change`、父组件的 activeTab
 * **已经**是新值了，于是 `groups.find(g => g.name === activeTab.value)`
 * 拿到的是新 Tab（没有脏项），弹窗里会出现「「」有未保存的修改」——
 * 实测踩过。所以 prevTab 只在本函数里、且**仅在确认切换后**才更新，
 * 它的值天然等于「用户当前所处的 Tab」，不依赖 emit 顺序。
 */
const prevTab = ref('')

async function onTabChange(next: string) {
  if (!anyDirty()) {
    prevTab.value = next
    return
  }
  const names = settings.value.filter(isDirty).map((it) => labelOf(it))
  const ok = await confirmAction(
    t('settings.unsavedSwitch', { names: names.join(t('common.sep.list')) }),
    t('settings.unsavedTitle'),
  )
  if (ok) {
    // 用户确认放弃：清掉全部脏项，免得离开拦截反复弹
    for (const it of settings.value.filter(isDirty)) delete drafts.value[it.key]
    prevTab.value = next
  } else {
    // 回滚 Tab。el-tabs 此刻已经把高亮移到新 Tab 了，改回 prevTab 即可；
    // 下一个 tick 再兜一次，覆盖「父组件 v-model 尚未提交」的时序。
    activeTab.value = prevTab.value
    nextTick(() => { activeTab.value = prevTab.value })
  }
}

onMounted(() => {
  load()
})

/** 离开页面前拦一道（路由离开 / 关闭标签页都走这里）。 */
function installLeaveGuards() {
  onBeforeRouteLeave(async () => {
    if (!anyDirty()) return true
    return await confirmAction(t('settings.leaveConfirm'), t('settings.unsavedTitle'))
  })
  const onBeforeUnload = (e: BeforeUnloadEvent) => {
    if (!anyDirty()) return
    e.preventDefault()
    e.returnValue = ''
  }
  window.addEventListener('beforeunload', onBeforeUnload)
  onBeforeUnmount(() => window.removeEventListener('beforeunload', onBeforeUnload))
}

installLeaveGuards()

// ---- 数据源 ----
const dsPresets = ref<DSPreset[]>([])
const dsProvDialogVisible = ref(false)
const dsProvSaving = ref(false)
const dsProvForm = ref<Partial<DSPresetPayload> & { id?: number }>({})

function openDsProvDialog(row?: DSPreset) {
  dsProvForm.value = row
    ? { ...row }
    : { db_type: 'mysql', host: '127.0.0.1', port: 3306, is_enabled: true }
  dsProvDialogVisible.value = true
}

async function onSaveDsProv() {
  dsProvSaving.value = true
  try {
    const f = dsProvForm.value
    if (f.id) {
      await updateDSPreset(f.id, f)
    } else {
      await createDSPreset(f as DSPresetPayload)
    }
    ElMessage.success(t('settings.presetSaved'))
    dsProvDialogVisible.value = false
    dsPresets.value = (await listDSPresets()).data
  } finally {
    dsProvSaving.value = false
  }
}

async function onDeleteDsProv(row: DSPreset) {
  if (!(await confirmAction(t('settings.presetDeleteConfirm', { name: row.name }), t('settings.deleteTitle')))) return
  await deleteDSPreset(row.id)
  ElMessage.success(t('settings.deleted'))
  dsPresets.value = (await listDSPresets()).data
}

// ---- 授权管理（Q1 显式授权） ----
type GrantKind = 'ai' | 'ds'
const grantVisible = ref(false)
const grantKind = ref<GrantKind>('ai')
const grantTargetId = ref(0)
const grantTargetName = ref('')
const grantSearch = ref('')
const grantCandidates = ref<{ id: number; name: string; code: string }[]>([])
const grantedIds = ref<Set<number>>(new Set())
const grantSaving = ref(false)

async function openGrantDialog(kind: GrantKind, row: AIProvider | DSPreset) {
  grantKind.value = kind
  grantTargetId.value = row.id
  grantTargetName.value = row.name
  grantSearch.value = ''
  grantVisible.value = true
  // 用户级授权状态重置，下拉待 refreshGrants 后自动选中
  userGrantProjectId.value = null
  projectMembers.value = []
  userGrants.value = []
  await refreshGrants()
}
async function refreshGrants() {
  const id = grantTargetId.value
  const grants = grantKind.value === 'ai'
    ? (await listAIGrants(id)).data
    : (await listDSGrants(id)).data
  grantedIds.value = new Set(grants.map((g) => g.project_id))
  await onGrantSearch()
}
async function onGrantSearch() {
  const { data } = await listProjects({
    search: grantSearch.value.trim() || undefined, page_size: 50,
  })
  grantCandidates.value = (data.items ?? data ?? []).map((p: { id: number; name: string; code: string }) => ({
    id: p.id, name: p.name, code: p.code,
  }))
  // 用户级授权的项目下拉默认选中首个已授权项目
  if (grantKind.value === 'ai' && userGrantProjectId.value == null) {
    const first = grantCandidates.value.find((p) => grantedIds.value.has(p.id))
    if (first) {
      userGrantProjectId.value = first.id
      await refreshUserGrants()
    }
  }
}
async function onGrantOne(row: { id: number; name: string }) {
  grantSaving.value = true
  try {
    if (grantKind.value === 'ai') await grantAIProvider(grantTargetId.value, [row.id])
    else await grantDSPreset(grantTargetId.value, [row.id])
    ElMessage.success(t('settings.grantedProject', { name: row.name }))
    await refreshGrants()
  } finally {
    grantSaving.value = false
  }
}
async function onRevokeOne(row: { id: number; name: string }) {
  // 二次确认：AI 取消授权=项目无法使用该系统配置（用户授权一并清理，可重授恢复）；
  // 数据源取消授权=跟随行转快照（不断服务）。精确影响数执行后告知
  const aiKind = grantKind.value === 'ai'
  const ok = await confirmAction(
    t('settings.revokeConfirm', {
      name: row.name,
      target: grantTargetName.value,
      detail: aiKind ? t('settings.revokeDetailAi') : t('settings.revokeDetailDs'),
    }),
    t('settings.revokeTitle'),
  )
  if (!ok) return
  grantSaving.value = true
  try {
    const res = aiKind
      ? await revokeAIGrant(grantTargetId.value, row.id)
      : await revokeDSGrant(grantTargetId.value, row.id)
    if (aiKind) {
      const d = res.data as unknown as { revoked_user_grants: number; cleared_defaults: number }
      ElMessage.success(t(
        d.cleared_defaults ? 'settings.revokedDetailDefaults' : 'settings.revokedDetail',
        { n: d.revoked_user_grants },
      ))
    } else {
      const n = (res.data as unknown as { affected_follow_rows: number }).affected_follow_rows
      ElMessage.success(n ? t('settings.revokedSnap', { n }) : t('settings.revokedPlain'))
    }
    await refreshGrants()
  } finally {
    grantSaving.value = false
  }
}

// ---- 用户级授权（仅 AI 托管 Key；owner/admin 短路默认可用，普通成员逐人授权） ----
const userGrantProjectId = ref<number | null>(null)
const projectMembers = ref<ProjectMember[]>([])
const userGrants = ref<AIUserGrant[]>([])
const userGrantSaving = ref(false)
const grantedProjects = computed(() =>
  grantCandidates.value.filter((p) => grantedIds.value.has(p.id)),
)
const grantedUserIds = computed(() => new Set(userGrants.value.map((g) => g.user_id)))

function memberRoleText(role?: string) {
  if (role === 'owner') return t('settings.roleOwner')
  if (role === 'viewer') return t('settings.roleViewer')
  return t('settings.roleMember')
}
/** 项目负责人默认可用（短路免查）；系统管理员同样免查（成员表不体现，见上方说明） */
function isPrivilegedMember(row: ProjectMember) {
  return row.role === 'owner'
}

async function refreshUserGrants() {
  const pid = userGrantProjectId.value
  if (pid == null) {
    projectMembers.value = []
    userGrants.value = []
    return
  }
  try {
    const [ms, gs] = await Promise.all([
      listMembers(pid),
      listAIUserGrants(grantTargetId.value, pid),
    ])
    projectMembers.value = ms.data ?? []
    userGrants.value = gs.data ?? []
  } catch (e: unknown) {
    const msg = userFacingErrorText(e)
    ElMessage.error(msg || t('settings.membersLoadFailed'))
  }
}
async function onGrantUser(row: ProjectMember) {
  if (userGrantProjectId.value == null) return
  userGrantSaving.value = true
  try {
    await grantAIUsers(grantTargetId.value, userGrantProjectId.value, [row.user_id])
    ElMessage.success(t('settings.userGranted', { name: row.username }))
    await refreshUserGrants()
  } catch (e: unknown) {
    const msg = userFacingErrorText(e)
    ElMessage.error(msg || t('settings.grantFailed'))
  } finally {
    userGrantSaving.value = false
  }
}
async function onRevokeUser(row: ProjectMember) {
  const g = userGrants.value.find((x) => x.user_id === row.user_id)
  if (!g) {
    await refreshUserGrants()
    return
  }
  const ok = await confirmAction(
    t('settings.userRevokeConfirm', { name: row.username, target: grantTargetName.value }),
    t('settings.userRevokeTitle'),
  )
  if (!ok) return
  userGrantSaving.value = true
  try {
    await revokeAIUserGrant(grantTargetId.value, g.id)
    ElMessage.success(t('settings.userRevoked'))
    await refreshUserGrants()
  } catch (e: unknown) {
    const msg = userFacingErrorText(e)
    ElMessage.error(msg || t('settings.revokeFailed'))
  } finally {
    userGrantSaving.value = false
  }
}

// ---- HTTP 回调白名单（出站安全；总开关关闭时不可管理） ----
const allowVisible = ref(false)
const allowSaving = ref(false)
const allowRows = ref<string[]>([])
const allowNew = ref('')

function settingOf(key: string): SystemSettingItem | undefined {
  return settings.value.find((s) => s.key === key)
}
/** 总开关生效值：库已保存优先，未保存沿用环境变量（后端 effective 已折叠） */
const httpPrivateAllowed = computed(() => settingOf('http_allow_private')?.effective === true)
/** 名单生效串：逗号分隔，全角逗号容错 */
const allowlistRaw = computed(() => String(settingOf('http_allowlist')?.effective ?? ''))
function splitAllowlist(text: string): string[] {
  return text.replace(/，/g, ',').split(',').map((s) => s.trim()).filter(Boolean)
}
const allowlistCount = computed(() => splitAllowlist(allowlistRaw.value).length)

/** 后端 parse_allowlist_entry 的前端镜像（预检用，最终以后端 400 为准） */
const ALLOW_DOMAIN_RE = /^(?!-)[A-Za-z0-9-]{1,63}(?<!-)(?:\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*$/
function isIPv4Addr(v: string): boolean {
  const parts = v.split('.')
  if (parts.length !== 4) return false
  return parts.every((p) => {
    if (!/^\d{1,3}$/.test(p)) return false
    if (p.length > 1 && p.startsWith('0')) return false
    return Number(p) <= 255
  })
}
/** 浏览器 URL 解析器做 IPv6 判定（天然覆盖压缩形态） */
function isIPv6Addr(v: string): boolean {
  if (!v.includes(':')) return false
  try {
    return new URL(`http://[${v}]/`).hostname.toLowerCase() === `[${v.toLowerCase()}]`
  } catch {
    return false
  }
}
function isCidrEntry(v: string): boolean {
  const i = v.lastIndexOf('/')
  if (i < 0) return false
  if (!/^\d{1,3}$/.test(v.slice(i + 1))) return false
  const n = Number(v.slice(i + 1))
  const addr = v.slice(0, i)
  if (isIPv4Addr(addr)) return n >= 0 && n <= 32
  if (isIPv6Addr(addr)) return n >= 0 && n <= 128
  return false
}
/** 单条目校验：返回 '' 表示合法，否则为原因（与后端同口径） */
function allowEntryError(raw: string): string {
  const v = (raw || '').trim().replace(/\.+$/, '')
  if (!v) return t('settings.allowEmpty')
  if (v.length > 253) return t('settings.allowTooLong')
  if (v.includes('://')) return t('settings.allowHasScheme')
  if (v.includes('/')) return isCidrEntry(v) ? '' : t('settings.allowBadCidr')
  if (isIPv4Addr(v) || isIPv6Addr(v)) return ''
  if (/^[0-9.]+$/.test(v)) return t('settings.allowBadIp')
  if (ALLOW_DOMAIN_RE.test(v)) return ''
  return t('settings.allowBadEntry')
}
type AllowKind = 'invalid' | 'ip' | 'cidr' | 'domain'
function allowEntryKind(raw: string): AllowKind {
  const v = (raw || '').trim().replace(/\.+$/, '')
  if (!v || allowEntryError(raw)) return 'invalid'
  if (v.includes('/')) return 'cidr'
  if (isIPv4Addr(v) || isIPv6Addr(v)) return 'ip'
  return 'domain'
}
const ALLOW_KIND_KEY: Record<AllowKind, string> = {
  invalid: 'settings.kindInvalid',
  ip: 'settings.kindIp',
  cidr: 'settings.kindCidr',
  domain: 'settings.kindDomain',
}
function allowEntryType(raw: string): string {
  return t(ALLOW_KIND_KEY[allowEntryKind(raw)])
}
function allowTypeTag(raw: string): 'success' | 'info' | 'warning' | 'danger' {
  const kind = allowEntryKind(raw)
  if (kind === 'ip') return 'info'
  if (kind === 'cidr') return 'warning'
  if (kind === 'domain') return 'success'
  return 'danger'
}
const allowInvalidCount = computed(() => allowRows.value.filter((r) => allowEntryError(r)).length)
const allowNewParts = computed(() => splitAllowlist(allowNew.value))
/** 新增框校验：切分后逐段求 allowEntryError（空段跳过）；有任一非法才置灰，报错精确到段 */
const allowNewError = computed(() => {
  const bad = allowNewParts.value.find((p) => allowEntryError(p))
  return bad === undefined ? '' : t('settings.allowNewError', { entry: bad, reason: allowEntryError(bad) })
})

function openAllow() {
  allowRows.value = splitAllowlist(allowlistRaw.value)
  allowNew.value = ''
}
function addAllow() {
  const parts = splitAllowlist(allowNew.value)
  if (!parts.length) return
  const bad = parts.find((p) => allowEntryError(p))
  if (bad) {
    ElMessage.warning(t('settings.allowBadEntryMsg', { reason: allowEntryError(bad) }))
    return
  }
  const seen = new Set(allowRows.value.map((r) => r.toLowerCase()))
  for (const p of parts) {
    if (seen.has(p.toLowerCase())) continue
    seen.add(p.toLowerCase())
    allowRows.value.push(p)
  }
  allowNew.value = ''
}
function removeAllow(i: number) {
  allowRows.value.splice(i, 1)
}
async function onSaveAllow() {
  if (allowInvalidCount.value > 0) return
  allowSaving.value = true
  try {
    await updateSystemSetting('http_allowlist', allowRows.value.join(','))
    allowVisible.value = false
    await load()
    ElMessage.success(t('settings.allowSaved', { n: allowlistCount.value }))
  } catch (e: unknown) {
    const msg = userFacingErrorText(e)
    ElMessage.error(msg || t('settings.saveFailed'))
  } finally {
    allowSaving.value = false
  }
}
</script>

<style scoped>
.sys-settings {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
  /* ⚠️ 原来这里是 padding: 16px 20px，叠在 .app-main 的 28px 32px 之上
   * → 实际 52px，比项目设置宽出一圈。「两页长得不一样」的一半原因。
   * 现在两页都吃 .app-main 的 32px。 */
  /* 容器查询基准：量**本页自己的宽度**，不是视口。左侧栏收起/展开时
     内容宽度变了而视口没变，用视口断点会判错（同 WorkbenchView 的 .mp-page）。 */
  container-type: inline-size;
  container-name: ss-page;
}
/* 页头规格搬去 theme.css 的 .mp-page-head（与项目设置共用），此处只留布局。 */
.ss-head {
  flex: none;
}
/* 卡片化后 ss-card 只是内容容器：外观全部透明（卡片外壳已是 .set-page），
   内边距也清零（左右内距由 theme.css 的 .set-page .el-tabs__content 提供）。 */
.ss-card {
  margin-bottom: 0;
  border: 0;
  background: transparent;
  box-shadow: none;
  border-radius: 0;
}
.ss-card :deep(.el-card__body) {
  padding: 0;
}
/* hint 与输入框同排（原先独占一行，把那一项撑高一倍）。
   ⚠️ 这条留 scoped 没问题：hint 是弹窗**内部**的元素，dialog 虽 Teleport 出去，
      但 EP 会把 dialog 的内容渲染在 .el-dialog 里、且继承不到 data-v —— 实测
      .ss-hint-inline 在 scoped 下**不生效**，所以也挪到下面的非 scoped 块了。 */
.ss-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding: 8px 0;
}
/* ⚠️ 这条是 2026-10-10 补的，之前根本没有 —— 于是 .ss-row-main 作为 flex 子项
 *   带着默认的 `min-width: auto`，在左侧栏展开（内容变窄）时被 .ss-ctrl 的
 *   固定 300px 挤到接近 0 宽，中文逐字换行成一根竖线。
 *   `flex: 1` 抢剩余空间，`min-width: 0` 允许它被压到 0 而不是撑破 flex。 */
.ss-row-main {
  flex: 1;
  min-width: 0;
}
.ss-row + .ss-row {
  border-top: 1px solid var(--mp-color-border-light);
}
/* 窄到放不下「说明 + 控件」并排时改为上下堆叠，而不是把中文压成竖条 */
@container ss-page (max-width: 760px) {
  .ss-row {
    flex-direction: column;
    align-items: stretch;
  }
  .ss-ctrl {
    width: 100%;
  }
}
/* 字号/字重/颜色走 theme.css 的 .mp-item-name / .mp-item-desc，
   这里只保留「标签与 tag、警告图标同一行」的布局。 */
.ss-row-label {
  display: flex;
  align-items: center;
  gap: 8px;
}
.ss-row-desc {
  display: block;
  /* ⚠️ 必须显式给字号：不写就继承 Element Plus 的 14px，而同一张卡里的表头与
     表格都是 12px（size="small"）—— 说明文字比正文还大，读起来像另一套组件。
     2026-10-13 用户实测截图指出（AI 配置 / 数据源两个 Tab 都有）。 */
  font-size: 12px;
  color: var(--el-text-color-secondary);
  line-height: 1.6;
}
.ss-warn-dot {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  color: var(--el-color-warning);
  font-size: 14px;
  line-height: 1;
  cursor: help;
  vertical-align: middle;
}
.ss-warn-dot:hover {
  background: color-mix(in srgb, var(--el-color-warning) 12%, transparent);
}
.ss-ctrl {
  width: 300px;
  flex-shrink: 0;
  display: flex;
  justify-content: flex-end;
  padding-top: 2px;
}
.ss-rate {
  display: flex;
  align-items: center;
  justify-content: flex-end;
}

/* 每 Tab 底部操作条 .ss-actions / .ss-actions-tip 已提炼到 theme.css 作全局共用类（2026-10-11，两页统一）。 */
.ss-rate-ci {
  color: var(--el-text-color-regular);
  font-size: 14px;
  white-space: nowrap;
}
/* 双根拼框：去相邻圆角，接缝压边 */
.ss-rate-count :deep(.el-input__wrapper) {
  border-top-right-radius: 0;
  border-bottom-right-radius: 0;
}
.ss-rate-unit :deep(.el-select__wrapper) {
  border-top-left-radius: 0;
  border-bottom-left-radius: 0;
}
/* 聚焦整框变蓝：两段都刷整圈，接缝叠成一条蓝线（统一用 --el-color-primary：
   select 子树没有 --el-input-focus-border-color，未定义会整条作废；该变量本就指向 primary） */
.ss-unit:focus-within :deep(.el-input__wrapper),
.ss-unit:focus-within :deep(.el-input-group__append),
.ss-rate:focus-within .ss-rate-count :deep(.el-input__wrapper),
.ss-rate:focus-within .ss-rate-unit :deep(.el-select__wrapper) {
  box-shadow: 0 0 0 1px var(--el-color-primary) inset;
}
/* 表单内辅助说明：同系统次级文本 */
.ss-hint {
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  line-height: 1.5;
}
/* 授权 dialog */
.grant-un {
  font-size: 12px;
  color: var(--mp-color-text-secondary);
}
.grant-hint {
  margin-top: 12px;
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  line-height: 1.5;
}
/* 用户级授权子说明：同系统次级文本 */
.grant-usersub {
  margin-bottom: 8px;
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  line-height: 1.5;
}
/* 白名单抽屉：说明、新增行、非法提示、非法输入红框 */
.allow-hint {
  margin-bottom: 8px;
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  line-height: 1.5;
}
.allow-add {
  display: flex;
  gap: 8px;
  margin-top: 12px;
}
.allow-err {
  margin-top: 6px;
  font-size: 12px;
  color: var(--el-color-danger);
  line-height: 1.5;
}
.allow-bad :deep(.el-input__wrapper) {
  box-shadow: 0 0 0 1px var(--el-color-danger) inset;
}
</style>

<!--
  表单弹窗限高（2026-10-13）。

  ⚠️⚠️ 这个块**刻意不加 scoped**，是全文唯一一个非 scoped 样式块。原因：
  这两个 el-dialog 都带 `append-to-body`，内容经 Teleport 挂到 <body> 下，不在本组件
  的 DOM 树里 —— scoped 会把每条规则编译成 `[data-v-x] .ss-form-dialog`，而 Teleport
  出去的节点不带这个 data-v 属性，于是**一条都匹配不上**。
  实测症状（第一版就是写在 scoped 里）：加了 max-height 后弹窗仍是 668px、矮窗口下
  底部被切掉，像"CSS 没写对"，其实整条链从未生效。

  要解决的事：系统配置/数据源预设字段多（10 项），EP 的 dialog **没有默认高度约束**，
  窗口一矮整块就超出视口 → 出现**页面级**滚动条，要把页面滚到底才看得完一个弹窗。

  为什么限在 .el-dialog 而不是 .el-dialog__body：EP 把高度放在外层 .el-dialog 上，
  且它有 margin-top:15vh。只限 body 时外层照样按内容长高，必须**外层限高**，
  让 15vh 顶距与限高后的高度一起收进视口。
-->
<style>
.ss-form-dialog.el-dialog {
  max-height: min(calc(100vh - 15vh - 40px), 560px);
  display: flex;
  flex-direction: column;
  /* 弹窗成为 flex 容器后，body 才能吃到"剩余高度"并内部滚 */
}
.ss-form-dialog .el-dialog__body {
  overflow-y: auto;
  min-height: 0;
  padding-right: 6px; /* 内部滚动时留点气，别让滚动条贴着内容 */
}
/* Token预算 的 hint 与输入框同排：原先独占一行，把那一项撑高近一倍 */
.ss-hint-inline {
  margin-left: 8px;
  white-space: nowrap;
}
</style>
