<!--
  项目设置页 - 基本信息编辑 + 成员管理
-->
<template>
  <app-shell>
    <el-tabs v-model="activeTab" v-loading="loading">
      <el-tab-pane label="基本信息" name="basic" class="basic-pane">
        <div class="basic-layout">
          <div class="basic-main">
        <el-alert
          v-if="!canManage"
          type="info"
          show-icon
          :closable="false"
          title="仅项目负责人可编辑，你当前为只读查看"
          style="max-width: 640px; margin-top: 16px"
        />
        <el-form
          :model="form"
          label-width="100px"
          style="max-width: 640px; margin-top: 16px"
          :disabled="!canManage"
        >
          <el-form-item label="编码">
            <el-input v-model="form.code" disabled />
          </el-form-item>
          <el-form-item label="名称">
            <el-input v-model="form.name" :disabled="!canManage" />
          </el-form-item>
          <el-form-item label="描述">
            <el-input v-model="form.description" type="textarea" :rows="3" :disabled="!canManage" />
          </el-form-item>
          <el-form-item label="Base Path">
            <el-input v-model="form.base_path" :disabled="!canManage" />
          </el-form-item>
          <el-form-item label="假数据语言">
            <el-select
              v-model="form.faker_locale"
              :disabled="!canManage || localesLoading"
              filterable
              :filter-method="onLocaleFilter"
              :loading="localesLoading"
              placeholder="简体中文"
              style="width: 320px"
              @visible-change="onLocaleDropdownToggle"
              @change="localeQuery = ''"
              @clear="localeQuery = ''"
            >
              <template #prefix><el-icon><search /></el-icon></template>
              <!--
                收起态**必须带代码**：da_DK 与 dk_DK 的中文名都是「丹麦语」，
                只显示 label 时两行长得一模一样，用户不知道自己选的是哪个。
              -->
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
                <!--
                  一行两栏：左中文名、右 locale 代码。

                  代码**必须常显**：da_DK 与 dk_DK 的中文名都是「丹麦语」
                  （后者标注「旧代码」），只有代码能区分；用户也可能从别处
                  看到 `ja_JP` 这个串。代码右对齐成一列，扫读时可快速比对。
                -->
                <div class="lo-row">
                  <span class="lo-label">
                    <span v-if="it.deprecated" class="lo-dep" :title="it.deprecated">⚠</span>
                    <span v-html="highlightMatch(it.label, localeQuery)" />
                  </span>
                  <span class="lo-code">{{ it.code }}</span>
                </div>
                <!-- 命中哪个字段就把哪个字段亮出来 -->
                <div v-if="localeQuery && matchField(it) === 'native'" class="lo-native">
                  自称：{{ it.native }}
                </div>
                <div v-if="it.deprecated" class="lo-dep-tip">{{ it.deprecated }}</div>
              </el-option>
              <template #empty>
                <!--
                  空态要给**出路**而不是干巴巴一句「无匹配」：用户很可能
                  输了代码（de）或语言自称（Deutsch），只告诉他「没找到」
                  会让人以为功能坏了。
                -->
                <div class="lo-empty">
                  没有匹配「{{ localeQuery }}」的语言
                  <div class="lo-empty-tip">
                    可试试：中文名（如「德语」）、代码（如 <code>de</code>）
                    或语言自称（如 <code>Deutsch</code>）
                  </div>
                </div>
              </template>
            </el-select>
            <div class="form-tip">
              决定模板里 <code>faker</code> 生成的姓名、地址等用什么语言。默认简体中文。
              单个模板可用 <code>faker("ja_JP").name()</code> 显式指定其它语言。
            </div>
          </el-form-item>
          <el-form-item label="可见性">
            <el-switch v-model="form.is_public" active-text="公开" inactive-text="私有" :disabled="!canManage" />
          </el-form-item>
          <el-form-item label="日志保留">
            <el-select v-model="form.log_retention_days" placeholder="永久保留" clearable :disabled="!canManage" style="width: 220px">
              <el-option label="永久保留" :value="null" />
              <el-option label="7 天" :value="7" />
              <el-option label="30 天" :value="30" />
              <el-option label="90 天" :value="90" />
              <el-option label="180 天" :value="180" />
            </el-select>
            <div class="form-tip">超过保留期的调用日志可随时在日志页手动清理。</div>
          </el-form-item>
          <el-form-item label="全局响应头">
            <div style="width: 100%">
              <kv-editor
                :model-value="form.global_headers || {}"
                :readonly="!canManage"
                @update:model-value="(v) => { form.global_headers = v }"
              />
              <div class="form-tip">附加到本项目所有 mock 响应；模板里同名响应头会覆盖它。</div>
            </div>
          </el-form-item>
          <el-form-item>
            <el-button v-if="canManage" type="primary" :loading="saving" @click="onSave">保存</el-button>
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
          <template #title>你是访客（只读），可查看、可试调用，不可编辑</template>
          <template #default>
            <div>负责人：{{ ownerName }}，可联系其将你加为成员{{ ownerName ? '' : '（暂无负责人信息）' }}</div>
            <el-button link type="primary" size="small" @click="copyProjectLink">复制项目链接发给负责人</el-button>
          </template>
        </el-alert>
          </div>

        <!-- 禁用和删除统一收口在此（项目列表已去掉删除按钮） -->
        <div v-if="canManage" class="mp-danger-zone">
          <div class="dz-header">
            <span class="dz-header-icon" aria-hidden="true"><el-icon><WarningFilled /></el-icon></span>
            <div class="dz-header-text">
              <div class="dz-title">
                危险区
                <el-tag size="small" :type="form.is_disabled ? 'warning' : 'success'" effect="light">
                  {{ form.is_disabled ? '已禁用' : '运行中' }}
                </el-tag>
              </div>
              <div class="dz-sub">以下操作会影响线上服务或不可逆，请谨慎操作</div>
            </div>
          </div>
          <div class="dz-item">
            <span class="dz-item-icon" :class="{ 'is-off': form.is_disabled }" aria-hidden="true">
              <el-icon><component :is="form.is_disabled ? VideoPlay : VideoPause" /></el-icon>
            </span>
            <div class="dz-item-body">
              <div class="dz-item-name">{{ form.is_disabled ? '启用项目' : '禁用项目' }}</div>
              <div class="dz-item-desc">禁用后 Mock 停止服务（返回 503），管理端照常可用，可随时重新启用。</div>
            </div>
            <el-button
              :type="form.is_disabled ? 'success' : 'warning'"
              plain
              :loading="togglingDisable"
              @click="onToggleDisable"
            >{{ form.is_disabled ? '启用' : '禁用' }}</el-button>
          </div>
          <div class="dz-item dz-item--destructive">
            <span class="dz-item-icon is-danger" aria-hidden="true"><el-icon><Delete /></el-icon></span>
            <div class="dz-item-body">
              <div class="dz-item-name">删除项目</div>
              <div class="dz-item-desc">删除全部目录 / 接口 / 模板，可在审计日志中还原。</div>
            </div>
            <el-button type="danger" plain @click="onDeleteProjectAsk">删除</el-button>
          </div>
        </div>
        </div>
      </el-tab-pane>

      <el-tab-pane label="成员" name="members">
        <el-alert
          v-if="!canManage"
          type="info"
          show-icon
          :closable="false"
          title="仅项目负责人可管理成员，你当前为只读查看"
          style="margin-bottom: 12px"
        />
        <div v-if="canManage" class="member-toolbar">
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
            placeholder="输入用户名或姓名"
            style="width: 280px; margin-right: 8px"
            @select="onSelectUser"
            @keyup.enter="onAddMember"
          >
            <template #default="{ item }">
              <div class="user-suggest">
                <span class="us-name">{{ item.username }}</span>
                <span v-if="item.display_name" class="us-display">{{ item.display_name }}</span>
                <el-tag v-if="item.is_admin" size="small" type="warning" class="us-role">管理员</el-tag>
              </div>
            </template>
          </el-autocomplete>
          <el-button type="primary" :loading="addingMember" @click="onAddMember">
            添加成员
          </el-button>
          <el-button plain @click="batchAddVisible = true">
            批量添加
          </el-button>
          <el-button plain @click="transferDirectVisible = true">
            转让负责人
          </el-button>
        </div>

        <el-table :data="pagedMembers" stripe empty-text="暂无成员">
          <!-- 行号列：用 makeRowIndex 让分页下的行号跨页连续（否则每页从 1 重来）。
               列宽 96px 理由见 UserManagementView 主表 # 列注释。 -->
          <el-table-column type="index" label="#" width="96" :index="rowIndex" />
          <el-table-column prop="username" label="用户名" min-width="120" />
          <el-table-column prop="display_name" label="姓名" min-width="100">
            <template #default="{ row }">
              <span v-if="row.display_name">{{ row.display_name }}</span>
              <span v-else class="member-empty">—</span>
            </template>
          </el-table-column>
          <el-table-column label="角色" width="100">
            <template #default="{ row }">
              <el-tag
                :type="row.role === 'owner' ? 'success' : row.role === 'viewer' ? 'warning' : 'info'"
                size="small"
              >
                {{ row.role === 'owner' ? '负责人' : row.role === 'viewer' ? '访客' : '成员' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="加入时间" prop="joined_at" width="180">
            <template #default="{ row }">
              <span class="member-time" :title="row.joined_at">{{ formatTime(row.joined_at) }}</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="250" class-name="member-actions" v-if="canManage">
            <template #default="{ row }">
              <template v-if="row.role !== 'owner'">
                <el-button
                  link
                  type="primary"
                  @click="onTransferAsk(row)"
                >设为负责人</el-button>
                <el-button
                  v-if="row.role === 'viewer'"
                  link
                  type="success"
                  @click="onSetRole(row, 'member')"
                >设为成员</el-button>
                <el-button
                  v-else
                  link
                  type="warning"
                  @click="onSetRole(row, 'viewer')"
                >设为访客</el-button>
                <el-button
                  link
                  type="danger"
                  @click="onRemoveMemberAsk(row)"
                >移除</el-button>
              </template>
              <el-button
                v-else
                link
                type="warning"
                :disabled="transferCandidates.length === 0"
                :title="transferCandidates.length === 0 ? '暂无其他成员可接任' : '转让负责人并设自己为成员'"
                @click="onDemoteAsk"
              >设为成员</el-button>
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

      <el-tab-pane label="变更历史" name="audit" lazy>
        <div class="audit-toolbar">
          <el-select
            v-model="auditFilters.resource_type"
            placeholder="资源类型"
            clearable
            style="width: 140px"
          >
            <el-option label="全部" value="" />
            <el-option label="项目" value="project" />
            <el-option label="API" value="api" />
            <el-option label="响应模板" value="example" />
            <el-option label="目录" value="directory" />
            <el-option label="成员" value="member" />
            <el-option label="AI 授权" value="ai_grant" />
            <el-option label="数据源授权" value="ds_grant" />
          </el-select>
          <el-select
            v-model="auditFilters.action"
            placeholder="操作类型"
            clearable
            style="width: 120px"
          >
            <el-option label="全部" value="" />
            <el-option label="创建" value="create" />
            <el-option label="修改" value="update" />
            <el-option label="删除" value="delete" />
          </el-select>
          <el-button type="primary" :icon="Search" :loading="auditLoading" @click="onAuditQuery">查询</el-button>
          <span class="audit-count" v-if="!auditLoading">
            共 {{ auditTotal }} 条
          </span>
        </div>

        <el-table
          v-loading="auditLoading"
          :data="auditLogs"
          empty-text="暂无变更记录"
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
          <el-table-column label="操作人" width="120">
            <template #default="{ row }">
              <span class="audit-user">{{ row.username }}</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="100">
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
          <el-table-column label="资源" min-width="240">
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
          <el-table-column label="时间" width="180">
            <template #default="{ row }">
              <span :title="row.created_at">{{ formatTime(row.created_at) }}</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="100" align="right">
            <template #default="{ row }">
              <el-button
                v-if="canRestoreAudit(row) && canEditContent"
                link
                type="primary"
                :loading="auditRestoringId === row.id"
                @click="onRestoreAuditAsk(row)"
              >
                还原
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
      <el-tab-pane v-if="canManage" label="API 令牌" name="tokens" lazy>
        <div class="member-toolbar">
          <el-button type="primary" size="small" @click="tokenDialogVisible = true">
            新建令牌
          </el-button>
          <span class="form-tip">CI 服务账号：只读可导出，可写可导入；明文只显示一次，泄漏可单独吊销。</span>
        </div>
        <el-table :data="tokens" stripe empty-text="暂无令牌">
          <el-table-column prop="name" label="名称" min-width="140" />
          <el-table-column prop="scopes" label="权限" width="130">
            <template #default="{ row }">
              <el-tag size="small" :type="row.scopes.includes('write') ? 'success' : 'info'">
                {{ row.scopes.includes('write') ? '读写' : '只读' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="过期" width="150">
            <template #default="{ row }">{{ row.expires_at ? formatTime(row.expires_at) : '永不过期' }}</template>
          </el-table-column>
          <el-table-column label="状态" width="90">
            <template #default="{ row }">
              <el-tag size="small" :type="row.revoked ? 'danger' : 'success'">
                {{ row.revoked ? '已吊销' : '有效' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="90" align="right">
            <template #default="{ row }">
              <el-button v-if="!row.revoked" link type="danger" size="small" @click="onRevokeToken(row)">吊销</el-button>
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
          <template #title>令牌已创建，请立即复制保存（只显示一次）</template>
          <template #default>
            <code class="token-raw">{{ newTokenRaw }}</code>
            <el-button link type="primary" size="small" @click="copyTokenRaw">复制</el-button>
          </template>
        </el-alert>
      </el-tab-pane>
      <el-tab-pane label="AI 配置" name="ai" lazy>
        <project-ai-data-tab
          :project-id="projectId"
          :readonly="!canManage"
          initial-tab="ai"
          hide-nav
        />
      </el-tab-pane>
      <el-tab-pane label="数据源" name="datasources" lazy>
        <project-ai-data-tab
          :project-id="projectId"
          :readonly="!canManage"
          initial-tab="datasources"
          hide-nav
        />
      </el-tab-pane>
    </el-tabs>

    <el-dialog v-model="tokenDialogVisible" title="新建 API 令牌" width="440px">
      <el-form :model="tokenForm" label-width="80px">
        <el-form-item label="名称">
          <el-input v-model="tokenForm.name" placeholder="如 ci-nightly" maxlength="100" />
        </el-form-item>
        <el-form-item label="权限">
          <el-radio-group v-model="tokenForm.scopes">
            <el-radio-button label="read">只读（导出）</el-radio-button>
            <el-radio-button label="write">读写（导入）</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="有效期">
          <el-select v-model="tokenForm.expires_days" placeholder="永不过期" clearable style="width: 100%">
            <el-option label="永不过期" :value="null" />
            <el-option label="30 天" :value="30" />
            <el-option label="90 天" :value="90" />
            <el-option label="365 天" :value="365" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="tokenDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="tokenCreating" @click="onCreateToken">创建</el-button>
      </template>
    </el-dialog>

    <!-- 批量添加成员：一行一个用户名，也支持逗号分隔 -->
    <el-dialog v-model="batchAddVisible" title="批量添加成员" width="520px">
      <el-input
        v-model="batchAddText"
        type="textarea"
        :rows="6"
        placeholder="每行一个用户名，也可用逗号分隔"
      />
      <div v-if="batchAddResult" class="batch-add-result">
        <p>成功 {{ batchAddResult.added.length }} 个，失败 {{ batchAddResult.failed.length }} 个</p>
        <el-table v-if="batchAddResult.failed.length" :data="batchAddResult.failed" size="small" max-height="200">
          <el-table-column prop="username" label="用户名" min-width="140" />
          <el-table-column prop="message" label="原因" min-width="180" />
        </el-table>
      </div>
      <template #footer>
        <el-button @click="batchAddVisible = false">关闭</el-button>
        <el-button type="primary" :loading="batchAdding" @click="onBatchAdd">添加</el-button>
      </template>
    </el-dialog>

        <!-- 直接指定用户名转让（非成员自动先加入，一步完成） -->
    <el-dialog v-model="transferDirectVisible" title="转让负责人" width="440px">
      <el-autocomplete
        v-model="transferDirectName"
        :fetch-suggestions="queryUsers"
        :trigger-on-focus="true"
        value-key="username"
        placeholder="输入用户名或姓名（非成员会自动先加入）"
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
        <el-button @click="transferDirectVisible = false">取消</el-button>
        <el-button type="primary" :loading="transferring" @click="onTransferDirect">转让</el-button>
      </template>
    </el-dialog>

    <!-- 负责人主动让位：必须选一位成员接任，保证项目始终有负责人 -->
    <el-dialog v-model="transferDialogVisible" title="设为成员" width="440px">      <p style="margin: 0 0 12px; color: var(--mp-color-text-regular); font-size: 13.5px">
        选择一位成员接任负责人，你将自动变为成员。
      </p>
      <el-select
        v-model="transferTargetId"
        placeholder="选择接任成员"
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
        <el-button @click="transferDialogVisible = false">取消</el-button>
        <el-button
          type="primary"
          :loading="transferring"
          :disabled="transferTargetId == null"
          @click="onTransferConfirm"
        >
          确认转让
        </el-button>
      </template>
    </el-dialog>
    <!-- 删除项目：二次确认（输入项目名称防误触） -->
    <el-dialog v-model="deleteDialogVisible" title="删除项目" width="440px" :show-close="true">
      <div class="delete-confirm">
        <p class="delete-confirm-text">
          此操作将删除项目 <strong>「{{ form.name }}」</strong> 的全部目录 / 接口 / 模板，
          可在审计日志中还原。请在下方输入项目名称以确认。
        </p>
        <el-input
          v-model="deleteConfirmName"
          :placeholder="`输入 ${form.name || '项目名称'} 以确认删除`"
          clearable
          @keyup.enter="onDeleteProjectConfirm"
        />
      </div>
      <template #footer>
        <el-button @click="deleteDialogVisible = false">取消</el-button>
        <el-button type="danger" :disabled="!deleteConfirmed" @click="onDeleteProjectConfirm">
          确认删除
        </el-button>
      </template>
    </el-dialog>
  </app-shell>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Search, WarningFilled, VideoPlay, VideoPause, Delete } from '@element-plus/icons-vue'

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
import { summarizeAuditDiff } from '@/utils/auditDiff'
import { listFakerLocales, type FakerLocale } from '@/api/template'
import { copyToClipboard } from '@/utils/clipboard'
import { formatTime } from '@/utils/datetime'
import { makeRowIndex } from '@/utils/rowIndex'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const projectId = computed(() => Number(route.params.id))

const activeTab = ref<'basic' | 'members' | 'audit' | 'tokens' | 'ai' | 'datasources' | 'aidata'>('basic')
const loading = ref(false)
const saving = ref(false)

const form = reactive<Partial<Project>>({
  code: '',
  name: '',
  description: '',
  base_path: '/',
  is_public: false,
  is_disabled: false,
  global_headers: {},
  log_retention_days: null as number | null,
  faker_locale: '',
})
/** 加载时的原始值：保存前对比 base_path / 可见性是否变更（REQ-029 高危预警） */
const orig = reactive({ base_path: '/', is_public: false })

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
    ElMessage.warning('假数据语言清单加载失败，下拉暂不可用')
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
 * 是否可编辑项目设置（基本信息 / 成员管理）。
 * 对齐后端 require_owner：owner 本人或系统管理员可编辑，
 * 普通成员 / 公开项目访客只能查看。变更历史的还原走成员权限，
 * 不受此限制（成员本来就能改接口/模板/目录）。
 */
const canManage = computed(() => {
  const u = auth.user
  if (!u) return false
  if (u.is_admin) return true
  return form.owner_id != null && form.owner_id === u.id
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
  return members.value.some(m => m.user_id === u.id)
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
    // 存量项目可能拿到空值（老数据 / 后端回退），兜到默认语言，
    // 免得下拉显示空白、用户以为没设置
    if (!form.faker_locale) form.faker_locale = 'zh_CN'
    orig.base_path = res.data.base_path || '/'
    orig.is_public = !!res.data.is_public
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

async function onSave() {
  if (!canManage.value) return
  // REQ-029：高危变更先确认。base_path 变更 → 旧 Mock URL 全断；
  // 私有转公开 → 全站登录用户可读可导出。
  if ((form.base_path || '/') !== orig.base_path) {
    let apiTotal = 0
    try {
      const lr = await listApis(projectId.value)
      apiTotal = lr.data.total ?? (lr.data.items || []).length
    } catch { /* 计数失败不阻断，用笼统文案 */ }
    try {
      await ElMessageBox.confirm(
        `Base Path 将从 ${orig.base_path} 改为 ${form.base_path}，` +
          (apiTotal ? `本项目 ${apiTotal} 个接口的旧 Mock URL 将全部失效。` : '历史 Mock URL 将全部失效。') +
          `确认保存？`,
        '高危变更确认',
        { type: 'warning', confirmButtonText: '确认保存', cancelButtonText: '取消' },
      )
    } catch { return }
  }
  if (!orig.is_public && form.is_public) {
    try {
      await ElMessageBox.confirm(
        '项目将从私有转为公开：全部登录用户可读、可导出、可试调用。确认保存？',
        '高危变更确认',
        { type: 'warning', confirmButtonText: '确认保存', cancelButtonText: '取消' },
      )
    } catch { return }
  }
  saving.value = true
  try {
    await updateProject(projectId.value, {
      name: form.name,
      description: form.description,
      base_path: form.base_path,
      is_public: form.is_public,
      global_headers: form.global_headers || {},
      log_retention_days: form.log_retention_days ?? null,
      // ⚠️ 这个 payload 是**白名单式**的：不加这一行，改了下拉点保存
      // 也不会落库（且没有报错，看起来像"保存了但没生效"）。
      faker_locale: form.faker_locale || 'zh_CN',
    })
    orig.base_path = form.base_path || '/'
    orig.is_public = !!form.is_public
    ElMessage.success('保存成功')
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
        ElMessage.warning('找到多个匹配用户，请从下拉候选中选择后再添加')
        return
      } else {
        ElMessage.error(`用户 ${input} 不存在`)
        return
      }
    }
    await addMember(projectId.value, username)
    ElMessage.success('已添加')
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
async function onSetRole(row: ProjectMember, role: 'member' | 'viewer') {
  if (!canManage.value) return
  const label = role === 'viewer' ? '访客（不可编辑，仅查看+试一试+导出）' : '成员（可编辑）'
  const ok = await confirmAction(`确认将「${row.username}」设为${label}？`, '角色确认')
  if (!ok) return
  await setMemberRole(projectId.value, row.user_id, role)
  ElMessage.success('已更新角色')
  await loadMembers()
}

async function onRemoveMemberAsk(row: ProjectMember) {
  if (!canManage.value) return
  const ok = await confirmAction(`确认移除成员「${row.username}」？`, '移除确认')
  if (ok) await onRemoveMember(row)
}
async function onRemoveMember(row: ProjectMember) {
  try {
    await removeMember(projectId.value, row.user_id)
    ElMessage.success('已移除')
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
    `确认将负责人转让给「${row.username}」？原负责人将变为成员。`,
    '转让确认',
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
    ElMessage.warning('请先输入用户名')
    return
  }
  let userId: number | null = null
  const { data: candidates } = await searchUsers(input, 10)
  const byUsername = candidates.filter(c => c.username === input)
  if (byUsername.length > 0) userId = byUsername[0].id
  else if (candidates.length === 1) userId = candidates[0].id
  else {
    ElMessage.warning(candidates.length > 1 ? '找到多个匹配用户，请输入精确用户名' : '用户不存在')
    return
  }
  const ok = await confirmAction(`确认将负责人转让给「${input}」？非成员会自动先加入。`, '转让确认')
  if (!ok) return
  transferDirectVisible.value = false
  transferDirectName.value = ''
  await doTransfer(userId)
}

async function doTransfer(userId: number) {
  transferring.value = true
  try {
    await transferOwner(projectId.value, userId)
    ElMessage.success('已转让负责人')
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
    ElMessage.warning('请先输入用户名')
    return
  }
  batchAdding.value = true
  try {
    const { data } = await batchAddMembers(projectId.value, [...new Set(names)])
    batchAddResult.value = data
    if (data.failed.length === 0) ElMessage.success(`已添加 ${data.added.length} 个成员`)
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
    () => ElMessage.success('项目链接已复制，发给负责人申请加入吧'),
    () => ElMessage.error('复制失败，请手动复制地址栏'),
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
  ElMessage.success('项目已删除')
  router.replace('/projects')
}
/** 禁用 / 启用项目：禁用后 Mock 返回 503，管理端照常可用 */
const togglingDisable = ref(false)
async function onToggleDisable() {
  if (!canManage.value) return
  const toDisable = !form.is_disabled
  const ok = await confirmAction(
    toDisable
      ? `确认禁用项目「${form.name}」？禁用后全部 Mock URL 返回 503，管理端照常可用。`
      : `确认启用项目「${form.name}」？启用后 Mock 恢复服务。`,
    toDisable ? '禁用确认' : '启用确认',
  )
  if (!ok) return
  togglingDisable.value = true
  try {
    const { data } = await updateProject(projectId.value, { is_disabled: toDisable })
    form.is_disabled = data.is_disabled
    ElMessage.success(toDisable ? '项目已禁用，Mock 停止服务' : '项目已启用，Mock 恢复服务')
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
const tokenForm = reactive<{ name: string; scopes: 'read' | 'write'; expires_days: number | null }>({
  name: '',
  scopes: 'read',
  expires_days: null,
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
    ElMessage.warning('请填写令牌名称')
    return
  }
  tokenCreating.value = true
  try {
    const { data } = await createProjectToken(projectId.value, {
      name: tokenForm.name.trim(),
      scopes: tokenForm.scopes,
      expires_days: tokenForm.expires_days,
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
  const ok = await confirmAction(`确认吊销令牌「${row.name}」？使用中的 CI 将立即失效`, '吊销确认')
  if (!ok) return
  await revokeProjectToken(projectId.value, row.id)
  ElMessage.success('已吊销')
  await loadTokens()
}
function copyTokenRaw() {
  copyToClipboard(newTokenRaw.value).then(
    () => ElMessage.success('已复制'),
    () => ElMessage.error('复制失败，请手动复制'),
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
  if (action === 'create') return '创建'
  if (action === 'update') return '修改'
  if (action === 'delete') return '删除'
  return action
}

function resourceTypeLabel(type: string) {
  const map: Record<string, string> = {
    project: '项目',
    api: 'API',
    example: '响应模板',
    directory: '目录',
    member: '成员',
    ai_grant: 'AI 授权',
    ds_grant: '数据源授权',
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
  if (!AUDIT_RESTORABLE_TYPES.has(row.resource_type)) return false
  if (!row.snapshot_before) return false
  return true
}

async function onRestoreAuditAsk(row: AuditLogEntry) {
  const ok = await confirmAction(`确认还原该${resourceTypeLabel(row.resource_type)}？`, '还原确认')
  if (ok) await onRestoreAudit(row)
}
async function onRestoreAudit(row: AuditLogEntry) {
  auditRestoringId.value = row.id
  try {
    await restoreAuditLog(row.id)
    ElMessage.success('已还原')
    await loadAuditLogs()
  } catch {
    /* 拦截器已提示 */
  } finally {
    auditRestoringId.value = null
  }
}

/**
 * §4 吸顶开关（终审必须修复-2）：sticky 需 .app-main 与 .el-tabs__content 全链路
 * overflow 可见，但常开会波及其他 Tab 的宽表裁剪。pane 切 Tab 只是 display:none
 * （DOM 常在），故不用 :has，而由 JS 显式管理外壳专用类：仅 activeTab 为基本
 * 信息页时挂上，切 Tab/离页必摘；CSS 侧两条 :global 规则都窄作用域到该类。
 */
const STICKY_SHELL_CLASS = 'allow-basic-sticky'
function syncStickyShell(tab: string) {
  document.querySelector('.app-main')?.classList.toggle(STICKY_SHELL_CLASS, tab === 'basic')
}

watch(activeTab, (tab) => {
  syncStickyShell(tab)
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
  syncStickyShell(activeTab.value)
})

/* 离页必摘外壳吸顶类，避免残留影响其他页面 */
onUnmounted(() => {
  document.querySelector('.app-main')?.classList.remove(STICKY_SHELL_CLASS)
})
</script>

<style scoped>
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
/* 提示文字走系统次级文本 token，不再用 Element 默认灰 #909399 */
.form-tip {
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  margin-top: 4px;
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
  color: var(--mp-color-text-placeholder);
}
.lo-dep {
  color: var(--el-color-warning);
  cursor: help;
}
.lo-native {
  font-size: 11px;
  color: var(--mp-color-text-placeholder);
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
  color: var(--mp-color-text-placeholder);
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
  color: var(--mp-color-text-placeholder);
}
/* 变更历史无操作占位 */
.audit-empty {
  color: var(--el-text-color-placeholder);
}
/* 基本信息 Tab 双列：左列表单 640px，右列危险区约 320px（§4） */
.basic-layout {
  display: flex;
  align-items: flex-start;
  gap: 24px;
  min-width: 0;
}
.basic-main {
  flex: 0 1 640px;
  min-width: 0;
}
/* 单 pane 钩子（终审必须修复-1）：只标识基本信息 pane，不做 overflow 放开
   （pane 默认即 visible；真正的截停点是共享父盒 .el-tabs__content，见下） */
:deep(.basic-pane) {
  overflow: visible;
}
/* 吸顶生效前提：sticky 要求 .el-tabs__content 与外壳 .app-main 全链路 overflow 可见
   （任一为 hidden/auto 即成不滚动的 scrollport，卡片随页滚走，实测 top=-106）。
   但 .el-tabs__content 为各 Tab 共享父盒，常开会让成员/审计/令牌宽表溢出逃逸，
   故改为仅 JS 挂类时放开（挂类逻辑见 script 的 syncStickyShell，
   仅基本信息 Tab 在位，其余 Tab 恢复 Element Plus 默认 hidden 裁剪） */
:global(.app-main.allow-basic-sticky .el-tabs__content) {
  overflow: visible;
}
/* 同上：外壳 .app-main 的 overflow-x:hidden 会把 overflow-y 计算成 auto，
   同样截停吸顶。窄作用域到 JS 专用类（终审必须修复-2），切 Tab/离页必摘 */
:global(.app-main.allow-basic-sticky) {
  overflow-x: visible;
  overflow-y: visible;
}
/* 危险区：系统风格卡片（中性边框 + 顶部警示条，不再用全红描边） */
.mp-danger-zone {
  flex: 0 0 320px;
  width: 320px;
  margin-top: 16px;
  align-self: start;
  position: sticky;
  top: 16px;
  background: var(--mp-color-bg-card);
  border: 1px solid var(--mp-color-border);
  border-radius: var(--mp-radius-lg);
  box-shadow: var(--mp-shadow-sm);
  overflow: hidden;
}
/* 断点 1100px 以下回落上下堆叠，危险区回到底部 */
@media (max-width: 1100px) {
  .basic-layout {
    flex-direction: column;
  }
  .basic-main {
    flex: none;
    width: 100%;
    max-width: 640px;
  }
  .mp-danger-zone {
    flex: none;
    width: 100%;
    max-width: 640px;
    margin-top: 24px;
    position: static;
  }
}
/* 顶部警示条：危险色 soft 底 + 细分隔线 */
.dz-header {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 14px 16px;
  background: #fef2f2;
  border-bottom: 1px solid var(--mp-color-border-light);
}
.dz-header-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  flex: none;
  border-radius: var(--mp-radius-md);
  background: var(--mp-color-danger);
  color: #fff;
  font-size: 15px;
}
.dz-header-text {
  min-width: 0;
}
.dz-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  font-weight: 600;
  color: var(--mp-color-text-primary);
}
.dz-sub {
  margin-top: 2px;
  font-size: 12px;
  color: var(--mp-color-text-secondary);
}
/* 操作项：图标 + 文案 + 右侧按钮；项之间细分隔线 */
.dz-item {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 14px 16px;
}
.dz-item + .dz-item {
  border-top: 1px solid var(--mp-color-border-light);
}
/* 最后一项悬停给极淡的红色底，暗示破坏性 */
.dz-item--destructive {
  transition: background 150ms ease;
}
.dz-item--destructive:hover {
  background: #fff7f7;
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
.dz-item-icon.is-danger {
  background: #fee2e2;
  color: var(--mp-color-danger);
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
