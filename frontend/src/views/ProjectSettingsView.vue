<!--
  项目设置页 - 基本信息编辑 + 成员管理
-->
<template>
  <app-shell>
    <section class="set-page">
    <!-- 页头：与系统设置同一套 .mp-page-head（见 theme.css）。
         2026-10-10 补上 —— 此前本页直接从 Tab 条开始，与系统设置并排看时
         「一个有大标题一个小标题、一个什么都没有」，像两个产品。 -->
    <header class="mp-page-head mp-sec ps-head">
      <div>
        <h1 class="mp-title">{{ t('projects.settings.title') }}</h1>
      </div>
    </header>
    <el-tabs v-model="activeTab" v-loading="loading">
      <el-tab-pane :label="t('projects.settings.tabBasic')" name="basic" class="basic-pane">
        <el-alert
          v-if="!canManage"
          type="info"
          show-icon
          :closable="false"
          :title="t('projects.settings.readonlyTip')"
          style="max-width: 640px; margin-top: 16px"
        />
        <el-form
          :model="form"
          label-width="100px"
          style="max-width: 640px; margin-top: 16px"
          :disabled="!canManage"
        >
          <el-form-item :label="t('projects.columns.code')">
            <el-input v-model="form.code" disabled />
          </el-form-item>
          <el-form-item :label="t('projects.columns.name')">
            <el-input v-model="form.name" :disabled="!canManage" />
          </el-form-item>
          <el-form-item :label="t('projects.columns.description')">
            <el-input v-model="form.description" type="textarea" :rows="3" :disabled="!canManage" />
          </el-form-item>
          <el-form-item label="Base Path">
            <el-input v-model="form.base_path" :disabled="!canManage" />
          </el-form-item>
          <el-form-item :label="t('projects.columns.visibility')">
            <el-switch v-model="form.is_public" :active-text="t('projects.create.publicText')" :inactive-text="t('projects.create.privateText')" :disabled="!canManage" />
          </el-form-item>
        </el-form>

        <!-- REQ-031：访客申请加入卡 -->
        <el-alert
          v-if="showApplyCard"
          type="info"
          :closable="false"
          show-icon
          style="max-width: 640px; margin-top: 16px"
        >
          <template #title>{{ t('projects.settings.readonlyTip') }}</template>
          <template #default>
            <div>{{ ownerName ? t('projects.settings.ownerLine', { name: ownerName }) : t('projects.settings.ownerLineUnknown') }}</div>
            <el-button link type="primary" size="small" @click="copyProjectLink">{{ t('projects.settings.copyLink') }}</el-button>
          </template>
        </el-alert>
        <!-- 底部操作条（保存身份字段）：与系统设置 .ss-actions 同规格 -->
        <div class="ss-actions" v-if="canManage">
          <span class="ss-actions-tip">
            {{ basicDirtyBasic.length ? t('common.unsavedCount', { n: basicDirtyBasic.length }) : t('common.noChanges') }}
          </span>
          <el-button size="small" :disabled="basicDirtyBasic.length === 0" @click="onResetBasic">{{ t('common.action.reset') }}</el-button>
          <el-button size="small" type="primary" :loading="saving" :disabled="basicDirtyBasic.length === 0" @click="onSaveBasic">{{ t('common.action.save') }}</el-button>
        </div>
      </el-tab-pane>

      <el-tab-pane :label="t('projects.settings.tabAdvanced')" name="advanced" class="advanced-pane">
        <el-form
          :model="form"
          label-width="100px"
          style="max-width: 640px; margin-top: 16px"
          :disabled="!canManage"
        >
          <el-form-item :label="t('projects.settings.fakerLabel')">
            <el-select
              v-model="form.faker_locale"
              :disabled="!canManage || localesLoading"
              filterable
              :filter-method="onLocaleFilter"
              :loading="localesLoading"
              :placeholder="t('projects.settings.fakerSearchPlaceholder')"
              style="width: 320px"
              @visible-change="onLocaleDropdownToggle"
              @change="localeQuery = ''"
              @clear="localeQuery = ''"
            >
              <template #prefix><el-icon><search /></el-icon></template>
              <template #label="{ label, value }">
                <span class="lo-selected">{{ label }}</span>
                <span v-if="value" class="lo-selected-code">{{ value }}</span>
              </template>
              <el-option
                v-for="it in filteredLocales"
                :key="it.code"
                :label="it.label"
                :value="it.code"
              >
                <div class="lo-row">
                  <span class="lo-label">
                    <span v-if="it.deprecated" class="lo-dep" :title="it.deprecated">⚠</span>
                    <span v-html="highlightMatch(it.label, localeQuery)" />
                  </span>
                  <span class="lo-code">{{ it.code }}</span>
                </div>
                <div v-if="localeQuery && matchField(it) === 'native'" class="lo-native">
                  {{ t('projects.settings.nativeLabel', { native: it.native }) }}
                </div>
                <div v-if="it.deprecated" class="lo-dep-tip">{{ it.deprecated }}</div>
              </el-option>
              <template #empty>
                <div class="lo-empty">
                  {{ t('projects.settings.noLocaleMatch', { query: localeQuery }) }}
                  <div class="lo-empty-tip">
                    <i18n-t keypath="projects.settings.localeHint" tag="span">
                      <template #code1><code>de</code></template>
                      <template #code2><code>Deutsch</code></template>
                    </i18n-t>
                  </div>
                </div>
              </template>
            </el-select>
            <div class="form-tip">
              <i18n-t keypath="projects.settings.fakerHelp" tag="span">
                <template #code><code>faker</code></template>
              </i18n-t>
              <i18n-t keypath="projects.settings.fakerHelp2" tag="span">
                <template #code><code>faker("ja_JP").name()</code></template>
              </i18n-t>
            </div>
          </el-form-item>
          <el-form-item :label="t('projects.settings.logRetention')">
            <div class="retention-row">
              <el-input-number
                v-model="retentionDays"
                :min="1"
                :max="3650"
                :step="1"
                step-strictly
                :precision="0"
                :disabled="!canManage || retentionForever"
                controls-position="right"
                :placeholder="t('projects.settings.daysPlaceholder')"
                style="width: 150px"
              />
              <span class="retention-unit">{{ t('projects.settings.daysUnit') }}</span>
              <el-checkbox
                v-model="retentionForever"
                class="retention-forever"
                :disabled="!canManage"
              >{{ t('projects.settings.keepForever') }}</el-checkbox>
            </div>
            <div class="form-tip">
              {{ t('projects.settings.retentionHelp') }}
            </div>
          </el-form-item>
          <el-form-item :label="t('projects.settings.globalHeaders')">
            <div style="width: 100%">
              <kv-editor
                :model-value="form.global_headers || {}"
                :readonly="!canManage"
                @update:model-value="(v) => { form.global_headers = v }"
              />
              <div class="form-tip">{{ t('projects.settings.globalHeadersHelp') }}</div>
            </div>
          </el-form-item>
          <el-form-item :label="t('projects.settings.fallback')">
            <div style="width: 100%">
              <el-switch
                v-model="fallbackEnabled"
                :disabled="!canManage"
                :active-text="t('projects.settings.enabled')"
                :inactive-text="t('projects.settings.disabled')"
              />
              <div class="form-tip">
                {{ t('projects.settings.fallbackHelp') }}
              </div>
              <template v-if="fallbackEnabled">
                <el-input
                  v-model="fallbackBaseUrl"
                  :disabled="!canManage"
                  placeholder="https://api.example.com/v1"
                  style="max-width: 420px; margin-top: 8px"
                />
                <div style="display: flex; gap: 16px; align-items: center; margin-top: 8px; flex-wrap: wrap">
                  <span>{{ t('projects.settings.timeout') }}</span>
                  <el-input-number v-model="fallbackTimeout" :min="1" :max="30" :disabled="!canManage" size="small" />
                  <span>{{ t('projects.settings.seconds') }}</span>
                  <el-checkbox v-model="fallbackAllowPrivate" :disabled="!canManage">{{ t('projects.settings.allowPrivate') }}</el-checkbox>
                </div>
              </template>
            </div>
          </el-form-item>
          <el-form-item :label="t('projects.settings.recordMisses')">
            <div style="width: 100%">
              <el-switch v-model="form.record_misses" :disabled="!canManage" />
              <div class="form-tip">
                {{ t('projects.settings.recordMissesHelp') }}
              </div>
            </div>
          </el-form-item>
          <el-form-item :label="t('projects.settings.corsOrigins')">
            <div style="width: 100%">
              <el-input
                v-model="corsText"
                type="textarea"
                :rows="3"
                :disabled="!canManage"
                placeholder="https://app.example.com&#10;http://localhost:3000"
              />
              <div class="form-tip">
                {{ t('projects.settings.corsHelp') }}
                {{ t('projects.settings.corsHelp2') }}
              </div>
            </div>
          </el-form-item>
        </el-form>
        <!-- 底部操作条（保存配置字段） -->
        <div class="ss-actions" v-if="canManage">
          <span class="ss-actions-tip">
            {{ basicDirtyAdvanced.length ? t('common.unsavedCount', { n: basicDirtyAdvanced.length }) : t('common.noChanges') }}
          </span>
          <el-button size="small" :disabled="basicDirtyAdvanced.length === 0" @click="onResetAdvanced">{{ t('common.action.reset') }}</el-button>
          <el-button size="small" type="primary" :loading="saving" :disabled="basicDirtyAdvanced.length === 0" @click="onSaveAdvanced">{{ t('common.action.save') }}</el-button>
        </div>

        <!-- 危险操作：去掉顶部标题与说明，保留禁用/删除项的名称与描述 -->
        <div v-if="canDeleteProject" class="mp-danger-zone">
          <div class="dz-item">
            <span class="dz-item-icon" :class="{ 'is-off': form.is_disabled }" aria-hidden="true">
              <el-icon><component :is="form.is_disabled ? VideoPlay : VideoPause" /></el-icon>
            </span>
            <div class="dz-item-body">
              <div class="dz-item-name">{{ form.is_disabled ? t('projects.settings.enableProject') : t('projects.settings.disableProject') }}</div>
              <div class="dz-item-desc">{{ t('projects.settings.disableDesc') }}</div>
            </div>
            <el-button
              :type="form.is_disabled ? 'success' : 'warning'"
              plain
              :loading="togglingDisable"
              @click="onToggleDisable"
            >{{ form.is_disabled ? t('projects.settings.enabled') : t('projects.settings.disabled') }}</el-button>
          </div>
          <div class="dz-item dz-item--destructive">
            <span class="dz-item-icon is-danger" aria-hidden="true"><el-icon><Delete /></el-icon></span>
            <div class="dz-item-body">
              <div class="dz-item-name">{{ t('projects.settings.deleteProject') }}</div>
              <div class="dz-item-desc">{{ t('projects.settings.deleteDesc') }}</div>
            </div>
            <el-button type="danger" plain @click="onDeleteProjectAsk">{{ t('common.action.delete') }}</el-button>
          </div>
        </div>
      </el-tab-pane>

      <el-tab-pane :label="t('projects.settings.tabMembers')" name="members">
        <el-alert
          v-if="!canManageMembers"
          type="info"
          show-icon
          :closable="false"
          :title="t('projects.settings.memberReadonlyTip')"
          style="margin-bottom: 12px"
        />
        <div v-if="canManageMembers" class="member-toolbar">
          <!--
            用户名输入用 el-autocomplete：
              - 聚焦时立即拉一批候选（fetch-suggestions 在空串也会触发）
              - 输入时按 q 模糊查（用户名 / 姓名都能匹配）
              - 键盘上下键可逐项选择，回车直接添加
              - 显示行：用户名 + 灰色姓名/管理员标签，多账号一眼分清
          -->
          <el-autocomplete
            v-model="newMemberUsername"
            :fetch-suggestions="queryUsers"
            :trigger-on-focus="true"
            value-key="username"
            :placeholder="t('projects.members.userPlaceholder')"
            style="width: 280px; margin-right: 8px"
            @select="onSelectUser"
            @keyup.enter="onAddMember"
          >
            <template #default="{ item }">
              <div class="user-suggest">
                <span class="us-name">{{ item.username }}</span>
                <span v-if="item.display_name" class="us-display">{{ item.display_name }}</span>
                <el-tag v-if="item.is_admin" size="small" type="warning" class="us-role">{{ t('projects.members.adminTag') }}</el-tag>
              </div>
            </template>
          </el-autocomplete>
          <el-button type="primary" :loading="addingMember" @click="onAddMember">
            {{ t('projects.members.add') }}
          </el-button>
          <el-button plain @click="batchAddVisible = true">
            {{ t('projects.members.batchAdd') }}
          </el-button>
          <el-button plain @click="transferDirectVisible = true">
            {{ t('projects.members.transfer') }}
          </el-button>
        </div>

        <el-table :data="pagedMembers" stripe :empty-text="t('projects.members.empty')">
          <!-- 行号列：用 makeRowIndex 让分页下的行号跨页连续（否则每页从 1 重来）。
               列宽 96px 理由见 UserManagementView 主表 # 列注释。 -->
          <el-table-column type="index" label="#" width="96" :index="rowIndex" />
          <el-table-column prop="username" :label="t('projects.members.username')" min-width="120" />
          <el-table-column prop="display_name" :label="t('projects.members.displayName')" min-width="100">
            <template #default="{ row }">
              <span v-if="row.display_name">{{ row.display_name }}</span>
              <span v-else class="member-empty">—</span>
            </template>
          </el-table-column>
          <el-table-column :label="t('projects.members.role')" width="100">
            <template #default="{ row }">
              <el-tag
                :type="row.role === 'owner' ? 'success' : row.role === 'viewer' ? 'warning' : row.role === 'admin' ? 'danger' : 'info'"
                size="small"
              >
                {{ row.role === 'owner' ? t('projects.members.owner') : row.role === 'viewer' ? t('projects.members.viewer') : row.role === 'admin' ? t('projects.members.admin') : t('projects.members.member') }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column :label="t('projects.members.joinedAt')" prop="joined_at" width="180">
            <template #default="{ row }">
              <span class="member-time" :title="utcTitle(row.joined_at)">{{ formatTime(row.joined_at) }}</span>
            </template>
          </el-table-column>
          <el-table-column :label="t('common.actions')" width="330" class-name="member-actions" v-if="canManageMembers">
            <template #default="{ row }">
              <template v-if="row.role !== 'owner'">
                <el-button
                  link
                  type="primary"
                  @click="onTransferAsk(row)"
                >{{ t('projects.members.makeOwner') }}</el-button>
                <el-button
                  v-if="row.role === 'viewer'"
                  link
                  type="success"
                  @click="onSetRole(row, 'member')"
                >{{ t('projects.members.makeMember') }}</el-button>
                <el-button
                  v-else
                  link
                  type="warning"
                  @click="onSetRole(row, 'viewer')"
                >{{ t('projects.members.makeViewer') }}</el-button>
                <el-button
                  v-if="row.role !== 'admin'"
                  link
                  type="danger"
                  @click="onSetRole(row, 'admin')"
                >{{ t('projects.members.makeAdmin') }}</el-button>
                <el-button
                  v-else
                  link
                  type="info"
                  @click="onSetRole(row, 'member')"
                >{{ t('projects.members.removeAdmin') }}</el-button>
                <el-button
                  link
                  type="danger"
                  @click="onRemoveMemberAsk(row)"
                >{{ t('projects.members.remove') }}</el-button>
              </template>
              <el-button
                v-else
                link
                type="warning"
                :disabled="transferCandidates.length === 0"
                :title="transferCandidates.length === 0 ? t('projects.members.noTransferCandidate') : t('projects.members.transferTip')"
                @click="onDemoteAsk"
              >{{ t('projects.members.makeMember') }}</el-button>
            </template>
          </el-table-column>
        </el-table>

        <el-pagination
          v-model:current-page="memberPage"
          v-model:page-size="memberPageSize"
          :page-sizes="[20, 50, 100, 200]"
          :total="members.length"
          layout="prev, pager, next, sizes, total"
          class="member-pagination"
          @size-change="onMemberSizeChange"
        />
      </el-tab-pane>

      <el-tab-pane :label="t('projects.settings.tabAudit')" name="audit" lazy>
        <div class="audit-toolbar">
          <el-select
            v-model="auditFilters.resource_type"
            :placeholder="t('projects.audit.resourcePlaceholder')"
            clearable
            style="width: 140px"
          >
            <el-option :label="t('projects.audit.all')" value="" />
            <el-option :label="t('projects.audit.project')" value="project" />
            <el-option label="API" value="api" />
            <el-option :label="t('projects.audit.example')" value="example" />
            <el-option :label="t('projects.audit.directory')" value="directory" />
            <el-option :label="t('projects.audit.member')" value="member" />
            <el-option :label="t('projects.audit.aiGrant')" value="ai_grant" />
            <el-option :label="t('projects.audit.dsGrant')" value="ds_grant" />
          </el-select>
          <el-select
            v-model="auditFilters.action"
            :placeholder="t('projects.audit.actionPlaceholder')"
            clearable
            style="width: 120px"
          >
            <el-option :label="t('projects.audit.all')" value="" />
            <el-option :label="t('projects.audit.create')" value="create" />
            <el-option :label="t('projects.audit.update')" value="update" />
            <el-option :label="t('projects.audit.delete')" value="delete" />
          </el-select>
          <el-button type="primary" :icon="Search" :loading="auditLoading" @click="onAuditQuery">{{ t('common.action.search') }}</el-button>
          <span class="audit-count" v-if="!auditLoading">
            {{ t('common.count.items', { n: auditTotal }) }}
          </span>
        </div>

        <el-table
          v-loading="auditLoading"
          :data="auditLogs"
          :empty-text="t('projects.audit.empty')"
          class="audit-table"
          @expand-change="onAuditExpand"
        >
          <el-table-column type="expand">
            <template #default="{ row }">
              <div class="audit-expand">
                <audit-diff :before="row.snapshot_before" :after="row.snapshot_after" />
              </div>
            </template>
          </el-table-column>
          <el-table-column :label="t('projects.audit.actor')" width="120">
            <template #default="{ row }">
              <span class="audit-user">{{ row.username }}</span>
            </template>
          </el-table-column>
          <el-table-column :label="t('projects.audit.action')" width="100">
            <template #default="{ row }">
              <el-tag
                :type="actionTagType(row.action)"
                size="small"
                effect="light"
              >
                {{ actionLabel(row.action) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column :label="t('projects.audit.resource')" min-width="240">
            <template #default="{ row }">
              <div class="audit-resource-cell">
                <span class="audit-resource">
                  <span class="audit-resource-type">{{ resourceTypeLabel(row.resource_type) }}</span>
                  <span class="audit-resource-name">{{ row.resource_name || '—' }}</span>
                </span>
                <span v-if="changeSummary(row)" class="audit-change-summary">
                  {{ changeSummary(row) }}
                </span>
              </div>
            </template>
          </el-table-column>
          <el-table-column :label="t('projects.audit.time')" width="180">
            <template #default="{ row }">
              <span :title="utcTitle(row.created_at)">{{ formatTime(row.created_at) }}</span>
            </template>
          </el-table-column>
          <el-table-column :label="t('common.actions')" width="100" align="right">
            <template #default="{ row }">
              <el-button
                v-if="canRestoreAudit(row) && canEditContent"
                link
                type="primary"
                :loading="auditRestoringId === row.id"
                @click="onRestoreAuditAsk(row)"
              >
                {{ t('projects.audit.restore') }}
              </el-button>
              <span v-else class="audit-empty">—</span>
            </template>
          </el-table-column>
        </el-table>

        <el-pagination
          v-if="auditTotal > 0"
          v-model:current-page="auditPage"
          :page-size="auditPageSize"
          :total="auditTotal"
          layout="prev, pager, next"
          class="audit-pagination"
          @current-change="loadAuditLogs"
        />
      </el-tab-pane>
      <el-tab-pane v-if="canManage" :label="t('projects.settings.tabTokens')" name="tokens" lazy>
        <div class="member-toolbar">
          <el-button type="primary" size="small" @click="tokenDialogVisible = true">
            {{ t('projects.tokens.create') }}
          </el-button>
          <span class="form-tip">{{ t('projects.tokens.tip') }}</span>
        </div>
        <el-table :data="tokens" stripe :empty-text="t('projects.tokens.empty')">
          <el-table-column prop="name" :label="t('projects.tokens.name')" min-width="140" />
          <el-table-column prop="scopes" :label="t('projects.tokens.scopes')" width="130">
            <template #default="{ row }">
              <el-tag size="small" :type="row.scopes.includes('write') ? 'success' : 'info'">
                {{ row.scopes.includes('write') ? t('projects.tokens.readWrite') : t('projects.tokens.readOnly') }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column :label="t('projects.tokens.expires')" width="150">
            <template #default="{ row }">{{ row.expires_at ? formatTime(row.expires_at) : t('projects.tokens.neverExpires') }}</template>
          </el-table-column>
          <el-table-column :label="t('projects.tokens.status')" width="90">
            <template #default="{ row }">
              <el-tag size="small" :type="row.revoked ? 'danger' : 'success'">
                {{ row.revoked ? t('projects.tokens.revoked') : t('projects.tokens.active') }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column :label="t('common.actions')" width="90" align="right">
            <template #default="{ row }">
              <el-button v-if="!row.revoked" link type="danger" size="small" @click="onRevokeToken(row)">{{ t('projects.tokens.revoke') }}</el-button>
            </template>
          </el-table-column>
        </el-table>
        <el-alert
          v-if="newTokenRaw"
          type="success"
          :closable="false"
          show-icon
          style="max-width: 860px; margin-top: 12px"
        >
          <template #title>{{ t('projects.tokens.createdTitle') }}</template>
          <template #default>
            <code class="token-raw">{{ newTokenRaw }}</code>
            <el-button link type="primary" size="small" @click="copyTokenRaw">{{ t('projects.tokens.copy') }}</el-button>
          </template>
        </el-alert>
      </el-tab-pane>
      <el-tab-pane :label="t('projects.settings.tabAi')" name="ai" lazy>
        <project-ai-data-tab
          :project-id="projectId"
          :readonly="!canManage"
          initial-tab="ai"
          hide-nav
        />
      </el-tab-pane>
      <el-tab-pane :label="t('projects.settings.tabDatasource')" name="datasources" lazy>
        <project-ai-data-tab
          :project-id="projectId"
          :readonly="!canManage"
          initial-tab="datasources"
          hide-nav
        />
      </el-tab-pane>
    </el-tabs>
    </section>

    <el-dialog v-model="tokenDialogVisible" :title="t('projects.tokens.dialogTitle')" width="440px">
      <el-form :model="tokenForm" label-width="80px">
        <el-form-item :label="t('projects.columns.name')">
          <el-input v-model="tokenForm.name" :placeholder="t('projects.tokens.namePlaceholder')" maxlength="100" />
        </el-form-item>
        <el-form-item :label="t('projects.tokens.scopes')">
          <el-radio-group v-model="tokenForm.scopes">
            <el-radio-button value="read">{{ t('projects.tokens.scopeRead') }}</el-radio-button>
            <el-radio-button value="write">{{ t('projects.tokens.scopeWrite') }}</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item :label="t('projects.tokens.validity')">
          <el-select v-model="tokenForm.expires_days" :placeholder="t('projects.tokens.neverExpires')" clearable style="width: 100%">
            <!-- value 用 '' 而不是 null：EP 的 el-option value 类型声明不含 null，
                 传 null 会在控制台报 type check 警告。'' 同时是 el-select clearable
                 清除时 emit 的默认值（EP valueOnClear 默认 ''），哨兵天然对齐。 -->
            <el-option :label="t('projects.tokens.neverExpires')" value="" />
            <el-option :label="t('projects.tokens.days30')" :value="30" />
            <el-option :label="t('projects.tokens.days90')" :value="90" />
            <el-option :label="t('projects.tokens.days365')" :value="365" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="tokenDialogVisible = false">{{ t('common.action.cancel') }}</el-button>
        <el-button type="primary" :loading="tokenCreating" @click="onCreateToken">{{ t('common.action.create') }}</el-button>
      </template>
    </el-dialog>

    <!-- 批量添加成员：一行一个用户名，也支持逗号分隔 -->
    <el-dialog v-model="batchAddVisible" :title="t('projects.members.batchTitle')" width="520px">
      <el-input
        v-model="batchAddText"
        type="textarea"
        :rows="6"
        :placeholder="t('projects.members.batchPlaceholder')"
      />
      <div v-if="batchAddResult" class="batch-add-result">
        <p>{{ t('projects.members.batchSummary', { added: batchAddResult.added.length, failed: batchAddResult.failed.length }) }}</p>
        <el-table v-if="batchAddResult.failed.length" :data="batchAddResult.failed" size="small" max-height="200">
          <el-table-column prop="username" :label="t('projects.members.username')" min-width="140" />
          <el-table-column prop="message" :label="t('projects.members.batchReason')" min-width="180" />
        </el-table>
      </div>
      <template #footer>
        <el-button @click="batchAddVisible = false">{{ t('projects.members.close') }}</el-button>
        <el-button type="primary" :loading="batchAdding" @click="onBatchAdd">{{ t('projects.members.batchSubmit') }}</el-button>
      </template>
    </el-dialog>

        <!-- 直接指定用户名转让（非成员自动先加入，一步完成） -->
    <el-dialog v-model="transferDirectVisible" :title="t('projects.members.transfer')" width="440px">
      <el-autocomplete
        v-model="transferDirectName"
        :fetch-suggestions="queryUsers"
        :trigger-on-focus="true"
        value-key="username"
        :placeholder="t('projects.members.transferPlaceholder')"
        style="width: 100%"
      >
        <template #default="{ item }">
          <div class="user-suggest">
            <span class="us-name">{{ item.username }}</span>
            <span v-if="item.display_name" class="us-display">{{ item.display_name }}</span>
          </div>
        </template>
      </el-autocomplete>
      <template #footer>
        <el-button @click="transferDirectVisible = false">{{ t('common.action.cancel') }}</el-button>
        <el-button type="primary" :loading="transferring" @click="onTransferDirect">{{ t('projects.members.transfer') }}</el-button>
      </template>
    </el-dialog>

    <!-- 负责人主动让位：必须选一位成员接任，保证项目始终有负责人 -->
    <el-dialog v-model="transferDialogVisible" :title="t('projects.members.transferDialogTitle')" width="440px">      <p style="margin: 0 0 12px; color: var(--mp-color-text-regular); font-size: 13.5px">
        {{ t('projects.members.transferDialogText') }}
      </p>
      <el-select
        v-model="transferTargetId"
        :placeholder="t('projects.members.transferPlaceholder')"
        style="width: 100%"
      >
        <el-option
          v-for="m in transferCandidates"
          :key="m.user_id"
          :value="m.user_id"
          :label="m.username || String(m.user_id)"
        />
      </el-select>
      <template #footer>
        <el-button @click="transferDialogVisible = false">{{ t('common.action.cancel') }}</el-button>
        <el-button
          type="primary"
          :loading="transferring"
          :disabled="transferTargetId == null"
          @click="onTransferConfirm"
        >
          {{ t('projects.members.confirmTransfer') }}
        </el-button>
      </template>
    </el-dialog>
    <!-- 删除项目：二次确认（输入项目名称防误触） -->
    <el-dialog v-model="deleteDialogVisible" :title="t('projects.settings.deleteProject')" width="440px" :show-close="true">
      <div class="delete-confirm">
        <p class="delete-confirm-text">
          {{ t('projects.settings.deleteConfirmText', { name: form.name }) }}
        </p>
        <el-input
          v-model="deleteConfirmName"
          :placeholder="t('projects.settings.deleteConfirmPlaceholder', { name: form.name || t('projects.settings.projectName') })"
          clearable
          @keyup.enter="onDeleteProjectConfirm"
        />
      </div>
      <template #footer>
        <el-button @click="deleteDialogVisible = false">{{ t('common.action.cancel') }}</el-button>
        <el-button type="danger" :disabled="!deleteConfirmed" @click="onDeleteProjectConfirm">
          {{ t('projects.settings.deleteConfirm') }}
        </el-button>
      </template>
    </el-dialog>
  </app-shell>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Search, VideoPlay, VideoPause, Delete } from '@element-plus/icons-vue'

import AppShell from '@/components/AppShell.vue'
import AuditDiff from '@/components/AuditDiff.vue'
import ProjectAiDataTab from '@/components/ProjectAiDataTab.vue'
import KvEditor from '@/components/workbench/KvEditor.vue'
import { confirmAction } from '@/utils/confirm'
import { listApis } from '@/api/apis'
import {
  deleteProject,
  getProject,
  updateProject,
  type Project,
} from '@/api/projects'
import {
  addMember,
  batchAddMembers,
  listMembers,
  removeMember,
  setMemberRole,
  transferOwner,
  type ProjectMember,
} from '@/api/members'
import { searchUsers, type UserBrief } from '@/api/auth'
import { fetchAuditLogs, restoreAuditLog, type AuditLogEntry } from '@/api/audit'
import {
  createProjectToken,
  listProjectTokens,
  revokeProjectToken,
} from '@/api/project-tokens'
import { snapshotPayloadEqual, summarizeAuditDiff } from '@/utils/auditDiff'
import { listFakerLocales, type FakerLocale } from '@/api/template'
import { copyToClipboard } from '@/utils/clipboard'
import { formatTime, utcTitle } from '@/utils/datetime'
import { makeRowIndex } from '@/utils/rowIndex'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const router = useRouter()
const { t } = useI18n()
const auth = useAuthStore()
const projectId = computed(() => Number(route.params.id))

const activeTab = ref<'basic' | 'members' | 'audit' | 'tokens' | 'ai' | 'datasources' | 'aidata'>('basic')
const loading = ref(false)
const saving = ref(false)

/* ---------- 日志保留期 ----------
 *
 * 数据模型仍是 `log_retention_days: number | null`（NULL=永久保留），但控件从
 * 「固定档位下拉」换成「任意天数输入框 + 永久保留勾选」，因为合规要求常是
 * 「N 天」这种非档位值（90 / 180 / 365 常见，45 / 120 / 1000 也会出现）。
 *
 * 为什么用两个 computed 而不是直接绑 form：
 * el-input-number 不能绑 null（会 NaN/告警），而「永久保留」在数据层就是
 * null。拆成 number 输入 + boolean 勾选两个视图，中间做一次映射，
 * form 里始终只存后端认识的形态。
 */
const DEFAULT_RETENTION_DAYS = 30

const form = reactive<Partial<Project>>({
  code: '',
  name: '',
  description: '',
  base_path: '/',
  is_public: false,
  is_disabled: false,
  global_headers: {},
  cors_origins: [],
  fallback_upstream: null,
  record_misses: false,
  // 30 天：与后端 ProjectCreate.log_retention_days 的默认值一致
  // （新建项目 → 后端落库 30；此处只是让「加载前」也不闪空）
  log_retention_days: DEFAULT_RETENTION_DAYS,
  faker_locale: '',
})

const retentionForever = computed({
  get: () => form.log_retention_days == null,
  set: (v: boolean) => {
    if (v) form.log_retention_days = null
    // 从「永久保留」切回来时给个可用值；用 30 而不是最小值 1：
    // 1 天等于「日志一进来就被判过期」，几乎必然是误操作。
    else if (form.log_retention_days == null) form.log_retention_days = DEFAULT_RETENTION_DAYS
  },
})
const retentionDays = computed({
  get: () => form.log_retention_days ?? undefined,
  set: (v: number | undefined) => { form.log_retention_days = v ?? null },
})
// 未命中透传：用独立开关 + 字段，保存时组装成 fallback_upstream 对象。
const fallbackEnabled = computed({
  get: () => !!form.fallback_upstream?.enabled,
  set: (v: boolean) => {
    form.fallback_upstream = {
      enabled: v,
      base_url: form.fallback_upstream?.base_url || '',
      timeout_s: form.fallback_upstream?.timeout_s || 10,
      headers: form.fallback_upstream?.headers || {},
      allow_private: form.fallback_upstream?.allow_private || false,
    }
  },
})
const fallbackBaseUrl = computed({
  get: () => form.fallback_upstream?.base_url || '',
  set: (v: string) => {
    form.fallback_upstream = {
      enabled: form.fallback_upstream?.enabled || false,
      base_url: v,
      timeout_s: form.fallback_upstream?.timeout_s || 10,
      headers: form.fallback_upstream?.headers || {},
      allow_private: form.fallback_upstream?.allow_private || false,
    }
  },
})
const fallbackTimeout = computed({
  get: () => form.fallback_upstream?.timeout_s || 10,
  set: (v: number | undefined) => {
    form.fallback_upstream = {
      enabled: form.fallback_upstream?.enabled || false,
      base_url: form.fallback_upstream?.base_url || '',
      timeout_s: v ?? 10,
      headers: form.fallback_upstream?.headers || {},
      allow_private: form.fallback_upstream?.allow_private || false,
    }
  },
})
const fallbackAllowPrivate = computed({
  get: () => !!form.fallback_upstream?.allow_private,
  set: (v: boolean) => {
    form.fallback_upstream = {
      enabled: form.fallback_upstream?.enabled || false,
      base_url: form.fallback_upstream?.base_url || '',
      timeout_s: form.fallback_upstream?.timeout_s || 10,
      headers: form.fallback_upstream?.headers || {},
      allow_private: v,
    }
  },
})
/** 加载时的原始值：保存前对比 base_path / 可见性是否变更（REQ-029 高危预警） */
const orig = reactive({ base_path: '/', is_public: false })

/* ---------- 基本信息「未保存改动」：服务端快照 + 逐字段对比 ----------
 *
 * 与系统设置的 drafts 中间层不同，本页 form 直接绑定控件，故用「服务端快照 +
 * 逐字段对比」判脏（参照 ApiDetailView 的 savedBasicSnapshot）。但**不用它的
 * JSON.stringify(form) 全量对比**——底部操作条的 tip / 按钮 disabled 需实时
 * 反映脏状态，全量序列化会在每次击键时重算（ApiDetailView:530-531 踩过此坑），
 * 故改为逐字段轻量 computed（7 字段 === + global_headers 浅比），与系统设置
 * dirtyOf(g).length（逐项比、computed、同驱 tip 与 disabled）同思路。
 *
 * 归一化陷阱：global_headers 比前须 null→{} 且丢空 key 行（KvEditor 会丢空 key）；
 * log_retention_days 把 undefined 归一成 null（el-input-number 清空给 undefined）。 */
type BasicSnap = {
  name: string
  description: string
  base_path: string
  is_public: boolean
  faker_locale: string
  log_retention_days: number | null
  global_headers: Record<string, string>
  cors_origins: string[]
  fallback_enabled: boolean
  fallback_base_url: string
  fallback_timeout_s: number
  fallback_allow_private: boolean
  record_misses: boolean
}
/** global_headers 归一：null→{}、丢空 key 行，保证「空表」与 null 判为相等 */
function normHeaders(h: Record<string, string> | null | undefined): Record<string, string> {
  const out: Record<string, string> = {}
  for (const k in (h || {})) if (k) out[k] = (h as Record<string, string>)[k]
  return out
}
/** global_headers 浅比（一层 Record<string,string>，比较 key 集合与各值） */
function headersEqual(
  a: Record<string, string> | null | undefined,
  b: Record<string, string> | null | undefined,
): boolean {
  const na = normHeaders(a)
  const nb = normHeaders(b)
  const ka = Object.keys(na)
  if (ka.length !== Object.keys(nb).length) return false
  return ka.every((k) => na[k] === nb[k])
}
/** 从当前 form 抓一份归一化快照（加载后 / 保存成功后写入 savedBasic） */
function snapBasic(): BasicSnap {
  return {
    name: form.name || '',
    description: form.description || '',
    base_path: form.base_path || '/',
    is_public: !!form.is_public,
    faker_locale: form.faker_locale || '',
    log_retention_days: form.log_retention_days ?? null,
    global_headers: normHeaders(form.global_headers),
    cors_origins: [...(form.cors_origins || [])],
    fallback_enabled: !!form.fallback_upstream?.enabled,
    fallback_base_url: form.fallback_upstream?.base_url || '',
    fallback_timeout_s: form.fallback_upstream?.timeout_s || 10,
    fallback_allow_private: !!form.fallback_upstream?.allow_private,
    record_misses: !!form.record_misses,
  }
}
/** 基本信息 7 字段的服务端原始态；loadProject / onSave 成功后刷新为基准 */
const savedBasic = ref<BasicSnap>(snapBasic())
/** 基本信息 Tab 改动过的身份字段 key，length 即「N 项未保存」（仅计数；将来展示时按 key 翻译） */
const basicDirtyBasic = computed<string[]>(() => {
  const s = savedBasic.value
  const out: string[] = []
  if ((form.name || '') !== s.name) out.push('name')
  if ((form.description || '') !== s.description) out.push('description')
  if ((form.base_path || '/') !== s.base_path) out.push('base_path')
  if (!!form.is_public !== s.is_public) out.push('visibility')
  return out
})
/** 高级设置 Tab 改动过的配置字段 key（同上，仅计数） */
const basicDirtyAdvanced = computed<string[]>(() => {
  const s = savedBasic.value
  const out: string[] = []
  if ((form.faker_locale || '') !== s.faker_locale) out.push('faker_locale')
  if ((form.log_retention_days ?? null) !== s.log_retention_days) out.push('log_retention_days')
  if (!headersEqual(form.global_headers, s.global_headers)) out.push('global_headers')
  if ((form.cors_origins || []).join('\n') !== s.cors_origins.join('\n')) out.push('cors_origins')
  if (!!form.fallback_upstream?.enabled !== s.fallback_enabled) out.push('fallback_enabled')
  if ((form.fallback_upstream?.base_url || '') !== s.fallback_base_url) out.push('fallback_base_url')
  if ((form.fallback_upstream?.timeout_s || 10) !== s.fallback_timeout_s) out.push('fallback_timeout_s')
  if (!!form.fallback_upstream?.allow_private !== s.fallback_allow_private) out.push('fallback_allow_private')
  if (!!form.record_misses !== s.record_misses) out.push('record_misses')
  return out
})
/** 基本信息 Tab：丢弃改动，还原 4 个身份字段为服务端原始态 */
function onResetBasic() {
  const s = savedBasic.value
  form.name = s.name
  form.description = s.description
  form.base_path = s.base_path
  form.is_public = s.is_public
}
/** 高级设置 Tab：丢弃改动，还原 3 个配置字段为服务端原始态 */
function onResetAdvanced() {
  const s = savedBasic.value
  form.faker_locale = s.faker_locale
  form.log_retention_days = s.log_retention_days
  // 拷贝而非直接引用：避免 form 与快照共享同一对象，后续编辑相互污染
  form.global_headers = { ...s.global_headers }
  form.cors_origins = [...s.cors_origins]
  form.fallback_upstream = s.fallback_enabled
    ? {
        enabled: true,
        base_url: s.fallback_base_url,
        timeout_s: s.fallback_timeout_s,
        headers: form.fallback_upstream?.headers || {},
        allow_private: s.fallback_allow_private,
      }
    : null
  form.record_misses = s.record_misses
}

/* ---------- 假数据语言（faker_locale） ----------
 *
 * 93 个 locale 的下拉。两个要点决定了这个控件长什么样：
 *
 * 1. **收起态必须带代码**：da_DK 与 dk_DK 的中文名都是「丹麦语」，
 *    只显示 label 时用户分不清自己选中的是哪个。所以选中后显示
 *    「丹麦语 · dk_DK」。
 * 2. **搜索要能匹配三个字段**：中文名（德语）、代码（de）、
 *    自称（Deutsch）—— 用户三种都会试，只匹配一种会让另外两种「像是坏了」。
 */
const localeOptions = ref<FakerLocale[]>([])
const localesLoading = ref(false)
/** el-select 的搜索词。**不用 filter-method**，因为要「命中高亮」：
   filter-method 只能决定留不留，拦不住"哪个字段命中"。 */
const localeQuery = ref('')

async function loadFakerLocales() {
  localesLoading.value = true
  try {
    const { data } = await listFakerLocales()
    localeOptions.value = data.locales ?? []
    // 后端给了 default；存量项目若拿到空值（极老数据）兜到它
    if (!form.faker_locale) form.faker_locale = data.default || 'zh_CN'
  } catch {
    localeOptions.value = []
    ElMessage.warning(t('projects.settings.fakerLoadFailed'))
  } finally {
    localesLoading.value = false
  }
}

/** 判断某项被哪个字段命中（用于高亮 & 提示自称）。优先级：label > code > native */
function matchField(it: FakerLocale): 'label' | 'code' | 'native' | null {
  const q = localeQuery.value.trim().toLowerCase()
  if (!q) return null
  if (it.label.toLowerCase().includes(q)) return 'label'
  if (it.code.toLowerCase().includes(q)) return 'code'
  if (it.native.toLowerCase().includes(q)) return 'native'
  return null
}

/**
 * 三字段匹配，任一命中即保留；**命中的更短的排前面**
 * （搜 `de` 时 `de` 应在 `de_AT` 前）。
 *
 * 不用 el-select 自带的 filter：它按 label 匹配，
 * 输 `de` 或 `Deutsch` 会一条都搜不出来。
 */
const filteredLocales = computed(() => {
  const q = localeQuery.value.trim().toLowerCase()
  if (!q) return localeOptions.value
  return localeOptions.value
    .filter((it) => matchField(it) !== null)
    .sort((a, b) => {
      // 命中字段的字符长度：精确的那条（短）排前
      const la = matchField(a) === 'code' ? a.code.length : a.label.length
      const lb = matchField(b) === 'code' ? b.code.length : b.label.length
      return la - lb
    })
})

/**
 * el-select 的 filter-method：**只用它把搜索词取出来**，过滤由
 * `filteredLocales` + `v-for` 完成。
 *
 * ⚠️ 两个坑（都实测踩过）：
 *
 * 1. **不能靠 v-model 拿搜索词**：el-select 的 filterable 内部维护自己的
 *    query，`@change` 抛出来的是**选中的值**不是搜索词。绑一个本地 ref
 *    到 v-model 上会得到永远为空的 computed —— 症状是「搜『德语』能筛出
 *    4 条（那是 el-select 自带的 label 过滤），搜『de』却把 93 条全放出来」。
 *
 * 2. **不能指望 filterMethod 的返回值**：查 element-plus 的
 *    `useSelect.mjs`，调用是 `props.filterMethod(val)` —— **返回值被丢弃**，
 *    它只是个 void 通知。返回过滤数组不会有任何效果（实测：93 项恒定不变）。
 *    所以真正决定显示哪些的是 `v-for` 绑的 `filteredLocales`。
 */
function onLocaleFilter(query: string): void {
  localeQuery.value = query ?? ''
}

/** 转义后包一层 <mark>，避免用户输入被当成 HTML（v-html 是有风险的）。 */
function escapeHtml(s: string): string {
  return s.replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c] as string
  ))
}

function highlightMatch(label: string, query: string): string {
  const safe = escapeHtml(label)
  const q = query.trim()
  if (!q) return safe
  const idx = safe.toLowerCase().indexOf(escapeHtml(q).toLowerCase())
  if (idx < 0) return safe
  return (
    safe.slice(0, idx)
    + '<mark>' + safe.slice(idx, idx + q.length) + '</mark>'
    + safe.slice(idx + q.length)
  )
}

/** 下拉打开时才加载 —— 93 条一次性拉，用户未必会点开这个下拉。 */
function onLocaleDropdownToggle(visible: boolean) {
  if (visible && localeOptions.value.length === 0) void loadFakerLocales()
}

const members = ref<ProjectMember[]>([])
const newMemberUsername = ref('')
const addingMember = ref(false)

/* 成员列表前端分页（项目内成员量小，一次拉全量再切片；转让选接任人用全量不受影响） */
const memberPage = ref(1)
const memberPageSize = ref(20)
const pagedMembers = computed(() => {
  const start = (memberPage.value - 1) * memberPageSize.value
  return members.value.slice(start, start + memberPageSize.value)
})
/** # 列行号：把 el-table 的页内下标换算成跨页连续的全局行号 */
const rowIndex = makeRowIndex(
  () => memberPage.value,
  () => memberPageSize.value,
)
/** 切换每页条数后从第一页看 */
function onMemberSizeChange() {
  memberPage.value = 1
}

/**
 * 项目设置（基本信息 / 透传 / 保留期 / API 令牌）仅 owner 与平台管理员可改，
 * 对齐后端 require_owner；项目 admin 只能管理成员，不能改这些设置。
 */
const canManage = computed(() => {
  const u = auth.user
  if (!u) return false
  if (u.is_admin) return true
  return form.owner_id != null && form.owner_id === u.id
})

/** 成员管理：owner、项目 admin 或平台管理员（后端 require_project_admin）。 */
const canManageMembers = computed(() => {
  if (canManage.value) return true
  const u = auth.user
  if (!u) return false
  return members.value.some(m => m.user_id === u.id && m.role === 'admin')
})

/**
 * 内容可编辑（审计还原用）：负责人 / 成员 / 管理员。
 * 公开项目访客只能看变更历史，还原会 403，故按钮直接隐藏。
 */
const canEditContent = computed(() => {
  const u = auth.user
  if (!u) return false
  if (u.is_admin) return true
  if (form.owner_id != null && form.owner_id === u.id) return true
  return members.value.some(m => m.user_id === u.id && m.role !== 'viewer')
})

/** 删除项目仅 owner / 平台管理员可见（后端 require_owner）。 */
const canDeleteProject = computed(() => {
  const u = auth.user
  if (!u) return false
  if (u.is_admin) return true
  return form.owner_id != null && form.owner_id === u.id
})

/** 跨域来源 textarea <-> string[]（一行一个；空行忽略） */
const corsText = computed({
  get: () => (form.cors_origins || []).join('\n'),
  set: (v: string) => {
    form.cors_origins = v.split('\n').map((s) => s.trim()).filter(Boolean)
  },
})

const auditLogs = ref<AuditLogEntry[]>([])
const auditLoading = ref(false)
const auditTotal = ref(0)
const auditPage = ref(1)
const auditPageSize = 20
const auditFilters = reactive({
  resource_type: '',
  action: '',
})

async function loadProject() {
  loading.value = true
  try {
    const res = await getProject(projectId.value)
    Object.assign(form, res.data)
    if (!form.global_headers) form.global_headers = {}
    if (!form.cors_origins) form.cors_origins = []
    // 存量项目可能拿到空值（老数据 / 后端回退），兜到默认语言，
    // 免得下拉显示空白、用户以为没设置
    if (!form.faker_locale) form.faker_locale = 'zh_CN'
    orig.base_path = res.data.base_path || '/'
    orig.is_public = !!res.data.is_public
    savedBasic.value = snapBasic()
  } catch {
    /* 拦截器已提示 */
  } finally {
    loading.value = false
  }
}

async function loadMembers() {
  try {
    const res = await listMembers(projectId.value)
    members.value = res.data
    // 当前页因移除变空时自动退一页（第一页除外）
    if (pagedMembers.value.length === 0 && memberPage.value > 1) {
      memberPage.value -= 1
    }
  } catch {
    /* 拦截器已提示 */
  }
}

async function onSaveBasic() {
  if (!canManage.value) return
  // REQ-029：高危变更先确认。base_path 变更 → 旧 Mock URL 全断；
  // 私有转公开 → 全站登录用户可读可导出。（这两个字段都归基本信息 Tab。）
  if ((form.base_path || '/') !== orig.base_path) {
    let apiTotal = 0
    try {
      const lr = await listApis(projectId.value)
      apiTotal = lr.data.total ?? (lr.data.items || []).length
    } catch { /* 计数失败不阻断，用笼统文案 */ }
    try {
      await ElMessageBox.confirm(
        apiTotal
          ? t('projects.settings.urlChangeText', { from: orig.base_path, to: form.base_path, n: apiTotal })
          : t('projects.settings.urlChangeTextNoApis', { from: orig.base_path, to: form.base_path }),
        t('projects.settings.highRiskTitle'),
        { type: 'warning', confirmButtonText: t('projects.settings.confirmSave'), cancelButtonText: t('common.action.cancel') },
      )
    } catch { return }
  }
  if (!orig.is_public && form.is_public) {
    try {
      await ElMessageBox.confirm(
        t('projects.settings.publicConfirm'),
        t('projects.settings.highRiskTitle'),
        { type: 'warning', confirmButtonText: t('projects.settings.confirmSave'), cancelButtonText: t('common.action.cancel') },
      )
    } catch { return }
  }
  saving.value = true
  try {
    // 只提交身份字段；后端部分更新（exclude_unset），配置字段不被触碰。
    await updateProject(projectId.value, {
      name: form.name,
      description: form.description,
      base_path: form.base_path,
      is_public: form.is_public,
    })
    orig.base_path = form.base_path || '/'
    orig.is_public = !!form.is_public
    savedBasic.value = snapBasic()
    ElMessage.success(t('projects.settings.saved'))
  } catch {
    /* 拦截器已提示 */
  } finally {
    saving.value = false
  }
}

async function onSaveAdvanced() {
  if (!canManage.value) return
  saving.value = true
  try {
    // 只提交配置字段；后端部分更新，身份字段不被触碰。
    await updateProject(projectId.value, {
      faker_locale: form.faker_locale || 'zh_CN',
      log_retention_days: form.log_retention_days ?? null,
      // ⚠️ global_headers 传 {} = 清空（用户删空即为意图）；「不传」才保留，这里总传当前值。
      global_headers: form.global_headers || {},
      cors_origins: form.cors_origins || [],
      fallback_upstream: form.fallback_upstream?.enabled
        ? {
            enabled: true,
            base_url: (form.fallback_upstream.base_url || '').trim(),
            timeout_s: form.fallback_upstream.timeout_s || 10,
            headers: form.fallback_upstream.headers || {},
            allow_private: !!form.fallback_upstream.allow_private,
          }
        : null,
      record_misses: !!form.record_misses,
    })
    savedBasic.value = snapBasic()
    ElMessage.success(t('projects.settings.saved'))
  } catch {
    /* 拦截器已提示 */
  } finally {
    saving.value = false
  }
}

async function onAddMember() {
  if (!canManage.value) return
  const input = newMemberUsername.value.trim()
  if (!input) return
  addingMember.value = true
  try {
    // 输入框承诺"用户名或姓名"都能加，但后端只认 username：
    // 输入是精确用户名则直接用，否则用搜索接口把姓名解析成用户名。
    // 不解析就提交是之前"用姓名加人永远报用户不存在"的根因。
    let username = input
    const isExactUsername = members.value.some(m => m.username === input)
    if (!isExactUsername) {
      const { data: candidates } = await searchUsers(input, 10)
      const byUsername = candidates.filter(c => c.username === input)
      if (byUsername.length > 0) {
        username = byUsername[0].username
      } else if (candidates.length === 1) {
        username = candidates[0].username
      } else if (candidates.length > 1) {
        ElMessage.warning(t('projects.members.userAmbiguous'))
        return
      } else {
        ElMessage.error(t('projects.members.userNotFound', { name: input }))
        return
      }
    }
    await addMember(projectId.value, username)
    ElMessage.success(t('projects.members.added'))
    newMemberUsername.value = ''
    await loadMembers()
  } catch {
    /* 拦截器已提示 */
  } finally {
    addingMember.value = false
  }
}

/**
 * el-autocomplete 的取数函数：cb 接受候选数组；
 * 失败时回 []，让下拉里显示"暂无候选"而不是把页面带崩。
 */
async function queryUsers(
  q: string,
  cb: (items: UserBrief[]) => void,
) {
  try {
    const res = await searchUsers(q || '', 10)
    cb(res.data)
  } catch {
    cb([])
  }
}

/**
 * 选中候选时，输入框默认会被 value-key="username" 自动填上；
 * 这里再显式把 model 同步成 username，避免使用 Object 模式时塞进整对象。
 */
function onSelectUser(item: UserBrief) {
  newMemberUsername.value = item.username
}

/** REQ-033：成员/访客互转 */
async function onSetRole(row: ProjectMember, role: 'member' | 'viewer' | 'admin') {
  if (!canManage.value) return
  const label = role === 'viewer'
    ? t('projects.members.roleViewer')
    : role === 'admin' ? t('projects.members.roleAdmin') : t('projects.members.roleMember')
  const ok = await confirmAction(
    t('projects.members.confirmRole', { name: row.username, role: label }),
    t('projects.members.roleConfirmTitle'),
  )
  if (!ok) return
  await setMemberRole(projectId.value, row.user_id, role)
  ElMessage.success(t('projects.members.roleUpdated'))
  await loadMembers()
}

async function onRemoveMemberAsk(row: ProjectMember) {
  if (!canManage.value) return
  const ok = await confirmAction(
    t('projects.members.confirmRemove', { name: row.username }),
    t('projects.members.removeConfirmTitle'),
  )
  if (ok) await onRemoveMember(row)
}
async function onRemoveMember(row: ProjectMember) {
  try {
    await removeMember(projectId.value, row.user_id)
    ElMessage.success(t('projects.members.removed'))
    await loadMembers()
  } catch {
    /* 拦截器已提示 */
  }
}

/** 可接任负责人的候选（除负责人外的所有成员） */
const transferCandidates = computed(() =>
  members.value.filter(m => m.role !== 'owner'),
)
const transferDialogVisible = ref(false)
const transferTargetId = ref<number | null>(null)
const transferring = ref(false)

/** 成员行「设为负责人」：二次确认后直接转让，原负责人自动变成员 */
async function onTransferAsk(row: ProjectMember) {
  const ok = await confirmAction(
    t('projects.members.transferConfirm', { name: row.username }),
    t('projects.members.transferTitle'),
  )
  if (!ok) return
  await doTransfer(row.user_id)
}

/** 负责人行「设为成员」：必须先选接任者 */
function onDemoteAsk() {
  if (transferCandidates.value.length === 0) return
  transferTargetId.value = null
  transferDialogVisible.value = true
}
async function onTransferConfirm() {
  if (transferTargetId.value == null) return
  await doTransfer(transferTargetId.value)
  transferDialogVisible.value = false
}

/** 直接指定用户名转让：精确用户名直转；否则解析一次，非成员自动先加入 */
const transferDirectVisible = ref(false)
const transferDirectName = ref('')
async function onTransferDirect() {
  const input = transferDirectName.value.trim()
  if (!input) {
    ElMessage.warning(t('projects.members.inputRequired'))
    return
  }
  let userId: number | null = null
  const { data: candidates } = await searchUsers(input, 10)
  const byUsername = candidates.filter(c => c.username === input)
  if (byUsername.length > 0) userId = byUsername[0].id
  else if (candidates.length === 1) userId = candidates[0].id
  else {
    ElMessage.warning(candidates.length > 1 ? t('projects.members.userAmbiguousExact') : t('projects.members.userNotFound', { name: input }))
    return
  }
  const ok = await confirmAction(
    t('projects.members.transferConfirmDirect', { name: input }),
    t('projects.members.transferTitle'),
  )
  if (!ok) return
  transferDirectVisible.value = false
  transferDirectName.value = ''
  await doTransfer(userId)
}

async function doTransfer(userId: number) {
  transferring.value = true
  try {
    await transferOwner(projectId.value, userId)
    ElMessage.success(t('projects.members.transferred'))
    // owner_id 变了：基本信息的可编辑态 + 成员列表都要重拉
    await Promise.all([loadProject(), loadMembers()])
  } catch {
    /* 拦截器已提示 */
  } finally {
    transferring.value = false
  }
}

/** REQ-032：批量添加成员 */
const batchAddVisible = ref(false)
const batchAdding = ref(false)
const batchAddText = ref('')
const batchAddResult = ref<{ added: string[]; failed: { username: string; message: string }[] } | null>(null)
async function onBatchAdd() {
  const names = batchAddText.value.split(/[\n,，]/).map((s) => s.trim()).filter(Boolean)
  if (!names.length) {
    ElMessage.warning(t('projects.members.inputRequired'))
    return
  }
  batchAdding.value = true
  try {
    const { data } = await batchAddMembers(projectId.value, [...new Set(names)])
    batchAddResult.value = data
    if (data.failed.length === 0) ElMessage.success(t('projects.members.addedCount', { n: data.added.length }))
    await loadMembers()
  } finally {
    batchAdding.value = false
  }
}
/** REQ-031：访客申请加入卡 + 危险区 */
const showApplyCard = computed(() => {
  const u = auth.user
  return !!u && !canManage.value && !canEditContent.value
})
const ownerName = computed(() => {
  const o = members.value.find((m) => m.user_id === form.owner_id)
  return o?.username || o?.display_name || ''
})
function copyProjectLink() {
  const url = window.location.href
  copyToClipboard(url).then(
    () => ElMessage.success(t('projects.members.copyLinkSuccess')),
    () => ElMessage.error(t('projects.members.copyLinkFailed')),
  )
}
async function onDeleteProjectAsk() {
  deleteConfirmName.value = ''
  deleteDialogVisible.value = true
}
/** 二次确认：输入项目名称后方可删除（防误触） */
const deleteDialogVisible = ref(false)
const deleteConfirmName = ref('')
const deleteConfirmed = computed(
  () => deleteConfirmName.value.trim() === (form.name || '').trim() && (form.name || '').trim() !== '',
)
async function onDeleteProjectConfirm() {
  if (!deleteConfirmed.value) return
  deleteDialogVisible.value = false
  deleteConfirmName.value = ''
  await deleteProject(projectId.value)
  ElMessage.success(t('projects.settings.deletedMsg'))
  router.replace('/projects')
}
/** 禁用 / 启用项目：禁用后 Mock 返回 503，管理端照常可用 */
const togglingDisable = ref(false)
async function onToggleDisable() {
  if (!canManage.value) return
  const toDisable = !form.is_disabled
  const ok = await confirmAction(
    toDisable
      ? t('projects.settings.disableConfirm', { name: form.name })
      : t('projects.settings.enableConfirm', { name: form.name }),
    toDisable ? t('projects.settings.disableTitle') : t('projects.settings.enableTitle'),
  )
  if (!ok) return
  togglingDisable.value = true
  try {
    const { data } = await updateProject(projectId.value, { is_disabled: toDisable })
    form.is_disabled = data.is_disabled
    ElMessage.success(toDisable ? t('projects.settings.disabledMsg') : t('projects.settings.enabledMsg'))
  } catch {
    /* 拦截器已提示 */
  } finally {
    togglingDisable.value = false
  }
}
/** REQ-058：项目级 API 令牌（CI 服务账号），仅负责人管理 */
interface ProjectToken {
  id: number
  project_id: number
  name: string
  scopes: string
  expires_at: string | null
  revoked: boolean
  created_at: string
}
const tokens = ref<ProjectToken[]>([])
const tokenDialogVisible = ref(false)
const tokenCreating = ref(false)
// expires_days 用 '' 表示「永不过期」（对应 el-option 的 value=""），
// 提交时才 || null 转成后端要的 null；直接用 null 会让 EP 报 value 类型警告。
const tokenForm = reactive<{ name: string; scopes: 'read' | 'write'; expires_days: number | '' }>({
  name: '',
  scopes: 'read',
  expires_days: '',
})
const newTokenRaw = ref('')
async function loadTokens() {
  try {
    const { data } = await listProjectTokens(projectId.value)
    tokens.value = data
  } catch { /* 拦截器已提示 */ }
}
async function onCreateToken() {
  if (!tokenForm.name.trim()) {
    ElMessage.warning(t('projects.tokens.nameRequired'))
    return
  }
  tokenCreating.value = true
  try {
    const { data } = await createProjectToken(projectId.value, {
      name: tokenForm.name.trim(),
      scopes: tokenForm.scopes,
      // '' / undefined（clearable 清除）都归一成 null；选项里没有 0，|| 不会误伤
      expires_days: tokenForm.expires_days || null,
    })
    newTokenRaw.value = data.raw
    tokenForm.name = ''
    tokenDialogVisible.value = false
    await loadTokens()
  } finally {
    tokenCreating.value = false
  }
}
async function onRevokeToken(row: ProjectToken) {
  const ok = await confirmAction(
    t('projects.tokens.confirmRevoke', { name: row.name }),
    t('projects.tokens.revokeTitle'),
  )
  if (!ok) return
  await revokeProjectToken(projectId.value, row.id)
  ElMessage.success(t('projects.tokens.revokedMsg'))
  await loadTokens()
}
function copyTokenRaw() {
  copyToClipboard(newTokenRaw.value).then(
    () => ElMessage.success(t('projects.tokens.copied')),
    () => ElMessage.error(t('projects.tokens.copyFailed')),
  )
}

async function loadAuditLogs() {
  auditLoading.value = true
  try {
    const res = await fetchAuditLogs(projectId.value, {
      page: auditPage.value,
      page_size: auditPageSize,
      ...(auditFilters.resource_type && { resource_type: auditFilters.resource_type }),
      ...(auditFilters.action && { action: auditFilters.action }),
    })
    auditLogs.value = res.data.items
    auditTotal.value = res.data.total
  } catch {
    /* 拦截器已提示 */
  } finally {
    auditLoading.value = false
  }
}

function actionTagType(action: string) {
  if (action === 'create') return 'success'
  if (action === 'update') return 'primary'
  if (action === 'delete') return 'danger'
  return 'info'
}

function actionLabel(action: string) {
  if (action === 'create') return t('projects.audit.create')
  if (action === 'update') return t('projects.audit.update')
  if (action === 'delete') return t('projects.audit.delete')
  return action
}

function resourceTypeLabel(type: string) {
  const map: Record<string, string> = {
    project: t('projects.audit.project'),
    api: 'API',
    example: t('projects.audit.example'),
    directory: t('projects.audit.directory'),
    member: t('projects.audit.member'),
    ai_grant: t('projects.audit.aiGrant'),
    ds_grant: t('projects.audit.dsGrant'),
  }
  return map[type] || type
}

function changeSummary(row: AuditLogEntry): string {
  return summarizeAuditDiff(row.snapshot_before, row.snapshot_after)
}

function onAuditExpand(_row: AuditLogEntry) {
  // Expand toggle — no extra fetch needed; snapshots are inline
}

const AUDIT_RESTORABLE_TYPES = new Set(['api', 'example', 'directory'])
const auditRestoringId = ref<number | null>(null)

function canRestoreAudit(row: AuditLogEntry) {
  if (row.action === 'create') return false
  // AI 助手写入的删除/撤销留痕快照不显示还原按钮，与后端同口径。
  if (row.action === 'delete' && row.user_id == null && row.username?.startsWith('ai:')) return false
  const snap = row.snapshot_before
  if (snap && (snap.undone_action_id !== undefined || snap.__restore_blocked__)) return false
  // 旧 M-2 AI update：before/after 双双失真成新值，后端拒绝，前端同口径隐藏。
  if (
    row.action === 'update' &&
    row.user_id == null &&
    row.username?.startsWith('ai:') &&
    snapshotPayloadEqual(row.snapshot_before, row.snapshot_after)
  ) return false
  if (!AUDIT_RESTORABLE_TYPES.has(row.resource_type)) return false
  if (!row.snapshot_before) return false
  return true
}

async function onRestoreAuditAsk(row: AuditLogEntry) {
  const ok = await confirmAction(
    t('projects.audit.confirmRestore', { type: resourceTypeLabel(row.resource_type) }),
    t('projects.audit.restoreTitle'),
  )
  if (ok) await onRestoreAudit(row)
}
async function onRestoreAudit(row: AuditLogEntry) {
  auditRestoringId.value = row.id
  try {
    await restoreAuditLog(row.id)
    ElMessage.success(t('projects.audit.restored'))
    await loadAuditLogs()
  } catch {
    /* 拦截器已提示 */
  } finally {
    auditRestoringId.value = null
  }
}

watch(activeTab, (tab) => {
  if (tab === 'audit') {
    auditPage.value = 1
    loadAuditLogs()
  }
  if (tab === 'tokens') {
    newTokenRaw.value = ''
    loadTokens()
  }
})

/** 变更历史显式查询：改完筛选条件点按钮才查（与审计日志页一致） */
function onAuditQuery() {
  auditPage.value = 1
  loadAuditLogs()
}

onMounted(async () => {
  if (!auth.user) {
    await auth.fetchUser()
  }
  // 支持 ?tab=ai / datasources 直达；旧 ?tab=aidata 兼容到 ai（AI 助手未启用跳转用）
  const qtab = String(route.query.tab || '')
  if (qtab === 'ai' || qtab === 'datasources') activeTab.value = qtab
  else if (qtab === 'aidata') activeTab.value = 'ai'
  await Promise.all([loadProject(), loadMembers()])
})
</script>

<style scoped>
/* 基本信息底部操作条 .ss-actions / .ss-actions-tip 已提炼到 theme.css 作全局共用类（2026-10-11，两页统一）。 */
.member-toolbar {
  margin-bottom: 16px;
}
/* 操作列强制单行：3 个链接按钮不换行（列宽 250 + nowrap 双保险） */
:deep(.member-actions .cell) {
  white-space: nowrap;
}
/* 时间单行显示，不在日期空格处折行（与调用日志列表一致） */
.member-time {
  white-space: nowrap;
  font-size: 12.5px;
  color: var(--el-text-color-regular);
  font-variant-numeric: tabular-nums;
}
.member-empty {
  color: var(--el-text-color-placeholder);
}
/* 提示文字走系统次级文本 token，不再用 Element 默认灰 var(--mp-color-text-secondary) */
.form-tip {
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  margin-top: 4px;
}
/* 日志保留：输入框 + 「天」+ 永久保留勾选排成一行 */
.retention-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.retention-unit {
  color: var(--mp-color-text-secondary);
  font-size: 13px;
  /* 与输入框的下沿视觉对齐，而不是跟着行高居中 */
  margin-left: -4px;
}
/* el-checkbox 自带 margin-right: 30px / margin-bottom: 12px，间距交给上面的 flex gap。
   字重问题已在 theme.css 里全局处理（.el-checkbox / .el-switch__label → 400）。 */
.retention-forever {
  margin-right: 0;
  margin-bottom: 0;
}
/* ---------- 假数据语言下拉 ---------- */
/* 一行两栏：左中文名（可高亮）、右 locale 代码。
   代码右对齐成一列，93 项扫读时能快速比对 —— 而代码是区分
   da_DK / dk_DK（中文名都是「丹麦语」）的唯一依据。 */
.lo-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-height: 22px;
}
.lo-label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.lo-label :deep(mark) {
  background: var(--el-color-warning-light-9);
  color: var(--el-color-warning-dark-2);
  border-radius: 2px;
  padding: 0 1px;
}
/* 等宽：它是一段标识符，不是一个词。与全站 asset:<id> 同一套 font-family。 */
.lo-code {
  flex-shrink: 0;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  color: var(--mp-color-text-secondary);
}
.lo-dep {
  color: var(--el-color-warning);
  cursor: help;
}
.lo-native {
  font-size: 11px;
  color: var(--mp-color-text-secondary);
  padding-left: 2px;
}
.lo-dep-tip {
  font-size: 11px;
  color: var(--el-color-warning);
  padding-left: 2px;
}
/* 空态要给出路：「没找到」会被当成功能坏了 */
.lo-empty {
  padding: 12px 8px;
  font-size: 13px;
  color: var(--mp-color-text-secondary);
  text-align: center;
}
.lo-empty-tip {
  margin-top: 6px;
  font-size: 12px;
  color: var(--mp-color-text-secondary);
}
.lo-empty-tip code {
  background: var(--mp-color-bg-soft, #f5f7fa);
  padding: 0 4px;
  border-radius: 3px;
}
/* 收起态：中文名 + 代码 */
.lo-selected-code {
  margin-left: 6px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  color: var(--mp-color-text-secondary);
}
/* 变更历史无操作占位 */
.audit-empty {
  color: var(--el-text-color-placeholder);
}
/* 危险区（通栏、淡化视觉）：2026-10-11 从右列白卡片改为基本信息底部通栏分区，
   去卡中卡 + 去浓烈红/橙警示色，与全站中性风格统一；上方一条分隔线与内容隔开。 */
.mp-danger-zone {
  margin-top: 20px;
  padding-top: 16px;
  border-top: 1px solid var(--mp-color-border-light);
}
/* 操作项：图标 + 右侧按钮；项之间细分隔线；左右贴齐表单 */
.dz-item {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 14px 0;
}
.dz-item + .dz-item {
  border-top: 1px solid var(--mp-color-border-light);
}
/* 破坏性项悬停：极淡中性底（去原淡红 #fff7f7） */
.dz-item--destructive {
  transition: background 150ms ease;
}
.dz-item--destructive:hover {
  background: var(--mp-color-bg-soft);
}
.dz-item-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  flex: none;
  border-radius: var(--mp-radius-md);
  background: var(--mp-color-bg-soft);
  color: var(--mp-color-text-secondary);
  font-size: 16px;
}
/* 已禁用态：图标转绿，暗示"当前停机、可恢复" */
.dz-item-icon.is-off {
  background: var(--mp-color-success-soft);
  color: var(--mp-color-success);
}
/* 删除项图标：中性 soft（去原淡红底 + 红字；破坏性由按钮的 plain danger 传达） */
.dz-item-icon.is-danger {
  background: var(--mp-color-bg-soft);
  color: var(--mp-color-text-secondary);
}
.dz-item-body {
  flex: 1;
  min-width: 0;
}
.dz-item-name {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--mp-color-text-primary);
}
.dz-item-desc {
  margin-top: 2px;
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  line-height: 1.5;
}
/* 删除二次确认框文案 */
.delete-confirm-text {
  margin: 0 0 12px;
  font-size: 13.5px;
  line-height: 1.65;
  color: var(--mp-color-text-regular);
}
.delete-confirm-text strong {
  color: var(--mp-color-danger);
}
.token-raw {
  display: inline-block;
  max-width: 100%;
  overflow-wrap: anywhere;
  font-family: ui-monospace, Menlo, Consolas, monospace;
  background: var(--mp-color-bg-soft);
  padding: 4px 8px;
  border-radius: 4px;
  margin-right: 8px;
}
.member-pagination {
  padding: 8px 12px;
  border-top: 1px solid var(--mp-color-border-light);
  justify-content: flex-end;
}

/* 自动联想里的一行：用户名加粗，姓名灰色辅助，管理员 tag 在右侧 */
.user-suggest {
  display: flex;
  align-items: center;
  gap: 8px;
  line-height: 1.6;
}
.us-name {
  font-weight: 500;
  color: var(--mp-color-text-primary);
}
.us-display {
  color: var(--mp-color-text-secondary);
  font-size: 12.5px;
}
.us-role {
  margin-left: auto;
}

.audit-toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 16px;
}
.audit-count {
  font-size: 12.5px;
  color: var(--mp-color-text-secondary);
  margin-left: auto;
}
.audit-user {
  font-weight: 500;
  color: var(--mp-color-text-primary);
}
.audit-resource-cell {
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.audit-resource {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.audit-resource-type {
  font-size: 11px;
  color: var(--mp-color-text-secondary);
  background: var(--mp-color-bg-soft);
  padding: 1px 6px;
  border-radius: 4px;
}
.audit-resource-name {
  color: var(--mp-color-text-primary);
}
.audit-change-summary {
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, Consolas, monospace;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 100%;
}
.audit-expand {
  padding: 8px 16px 16px;
}
.audit-pagination {
  margin-top: 16px;
  justify-content: flex-end;
}
</style>
