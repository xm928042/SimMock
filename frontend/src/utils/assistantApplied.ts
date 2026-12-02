/**
 * 统一助手写操作完成后的页面刷新信号。
 *
 * 背景：助手 dock 应用模板/SQL 后，当前工作台
 * 页面不会重新拉取 example——编辑器与「Pre-steps」页签停在旧数据，而
 * Save 按钮仍可点。后端已改为落 ai_apply 版本（旧编辑器再保存会 409），
 * 但页面显示仍然骗人，所以应用成功后广播一次「哪个 example 变了」，
 * 由当前页决定是否安全刷新（编辑器有未保存修改时只提示、不覆盖）。
 */
export interface AssistantAppliedDetail {
  /** 能力名（response_template / pre_steps / sql …），仅用于日志与调试。 */
  capability: string
  /** 动作所属项目；跨项目页面收到时直接忽略。 */
  project_id: number | null
  /** 受影响的示例 id；C8 新建操作时是挂载的目标示例。 */
  example_id: number | null
  /**
   * 受影响资源的类别。旧事件没有这个字段 —— 消费者必须把
   * 「缺省」当作旧语义（例如工作台目录树照旧刷新、数据银行不刷新）。
   */
  resource_kind?: string
  /** 受影响资源 id（bank_op 时是操作 id）；非 number 一律按 null 处理。 */
  resource_id?: number | null
  /** 批量删除时携带全部已删 id；单条时省略，与 resource_id 兼容。 */
  resource_ids?: number[]
  /** 动作类型（create / update / delete / restore / prefill / noop …）。 */
  action?: string
  /** 资源名（toast / 日志展示用）；拿不到时为 null。 */
  name?: string | null
  /**
   * 响应模板所属接口 id。详情页在「模板还不在当前列表里」时
   * 用它判断这个新建模板是否属于当前接口；其它消费者可忽略。
   */
  api_id?: number | null
}

/**
 * 数据银行抽屉是否该因这条事件刷新操作列表。
 *
 * 纯函数：不掺 visible / dirty（那是自动打开弹窗的门，见
 * `shouldAutoOpenBankOp`）。旧事件（无 resource_kind）返回 false，避免
 * 任何一次 AI 写操作都误刷新银行列表；prefill 只是「载荷已生成」，不是落库。
 */
export function shouldReloadBankOps(
  detail: AssistantAppliedDetail,
  projectId: number,
): boolean {
  return detail.project_id === projectId
    && detail.resource_kind === 'bank_op'
    && detail.action !== 'prefill'
}

/**
 * 数据银行变量列表是否该因这条事件刷新。
 *
 * 与操作列表分开：变量事件只需要重拉两个变量列表（全局/接口），
 * 不能复用操作的「切到 operations 页 + 高亮 + 自动打开弹窗」逻辑。
 */
export function shouldReloadBankVariables(
  detail: AssistantAppliedDetail,
  projectId: number,
): boolean {
  return detail.project_id === projectId
    && detail.resource_kind === 'bank_variable'
    && detail.action !== 'prefill'
}

/** `bankOpAppliedDetail` 只需要步骤的这两个字段（V2Step 结构兼容）。 */
export interface AssistantAppliedStepLike {
  tool_name?: string | null
  output?: Record<string, unknown> | null
}

/**
 * 从「可见完成步骤」派生数据银行的资源事件；非银行操作返回 null。
 *
 * 只有 `bank_operation.create/update` 有落库的资源：create 带新 id，
 * update 带被改的 id。`resource_id` 必须是 number（否则 null）——字符串
 * id 会让下游 `getOperation` 拼出错误 URL；`name` 同理只认 string。
 */
export function bankOpAppliedDetail(
  step: AssistantAppliedStepLike,
  projectId: number | null,
): AssistantAppliedDetail | null {
  const toolName = step.tool_name
  if (toolName === 'bank_operation.delete') {
    // 删除输出是 deleted_ids / target_ids（框架统一形状），没有 id/name；列表按 id 移除。
    const ids = extractDeleteIds(step.output)
    if (ids.length === 0) return null
    return {
      capability: 'v2_task',
      project_id: positiveIntId(step.output?.project_id) ?? projectId,
      example_id: null,
      resource_kind: 'bank_op',
      resource_id: ids[0],
      ...(ids.length > 1 ? { resource_ids: ids } : {}),
      action: 'delete',
      name: null,
    }
  }
  if (toolName !== 'bank_operation.create' && toolName !== 'bank_operation.update') {
    return null
  }
  const rawId = step.output?.id
  const rawName = step.output?.name
  return {
    capability: 'v2_task',
    project_id: positiveIntId(step.output?.project_id) ?? projectId,
    example_id: null,
    resource_kind: 'bank_op',
    resource_id: typeof rawId === 'number' && Number.isFinite(rawId) ? rawId : null,
    action: toolName === 'bank_operation.create' ? 'create' : 'update',
    name: typeof rawName === 'string' ? rawName : null,
  }
}

/** 正整数 id 才可用于拼 URL / 定位资源；字符串、0、负数、小数、NaN 一律拒绝。 */
function positiveIntId(value: unknown): number | null {
  return typeof value === 'number'
    && Number.isFinite(value)
    && Number.isInteger(value)
    && value > 0
    ? value
    : null
}

/**
 * 提取删除步骤的实际删除 id 列表（优先读 own property `deleted_ids`，缺失时回落 `target_ids`）。
 *
 * 若后端显式返回 `deleted_ids: []`（零删除），必须返回空数组而非回落 `target_ids`，
 * 否则页面会把未删除的资源当成已删除。
 */
function extractDeleteIds(output: Record<string, unknown> | null | undefined): number[] {
  if (!output) return []
  const rawList = Object.prototype.hasOwnProperty.call(output, 'deleted_ids')
    && Array.isArray(output.deleted_ids)
    ? output.deleted_ids
    : output.target_ids
  if (!Array.isArray(rawList)) return []
  const seen = new Set<number>()
  for (const item of rawList) {
    const id = positiveIntId(item)
    if (id != null) seen.add(id)
  }
  return [...seen]
}

/** 从资源事件读取全部受影响的正整数 id（支持批量 `resource_ids` 与单条 `resource_id`）。 */
export function deletedResourceIds(detail: AssistantAppliedDetail): number[] {
  if (Array.isArray(detail.resource_ids) && detail.resource_ids.length > 0) {
    const seen = new Set<number>()
    for (const item of detail.resource_ids) {
      const id = positiveIntId(item)
      if (id != null) seen.add(id)
    }
    if (seen.size > 0) return [...seen]
  }
  const single = positiveIntId(detail.resource_id ?? detail.example_id)
  return single != null ? [single] : []
}

/**
 * 从「可见完成步骤」派生响应模板（示例）的资源事件。
 *
 * 用户实拍：在接口详情页批准一条「修改响应」的 v2 步骤后，步骤
 * 执行成功、接口目录也刷新了，但当前页编辑器仍是旧响应体。根因是 v2 完成
 * 广播只派生 bank_op 资源，`api_example.*` 落进无 example_id 的旧形态事件，
 * 详情页的监听器第一行 `example_id == null → return` 直接忽略了。
 *
 * create 与 update 都带 id/api_id：update 让详情页按 id 重拉；create 在
 * 「当前列表还没有这条」时由详情页用 api_id 判断是否属于当前接口再追加。
 * delete 只有 output.target_ids（没有 api_id/name）：详情页按 id 从列表移除，
 * 当前选中项被删时回落到有效默认。id 非正整数 → 返回 null（退回旧形态事件，
 * 至少目录树仍会刷新）。
 */
export function exampleAppliedDetail(
  step: AssistantAppliedStepLike,
  projectId: number | null,
): AssistantAppliedDetail | null {
  const toolName = step.tool_name
  if (toolName === 'api_example.delete') {
    const ids = extractDeleteIds(step.output)
    if (ids.length === 0) return null
    return {
      capability: 'response_template',
      project_id: positiveIntId(step.output?.project_id) ?? projectId,
      example_id: ids[0],
      api_id: positiveIntId(step.output?.api_id),
      resource_kind: 'example',
      resource_id: ids[0],
      ...(ids.length > 1 ? { resource_ids: ids } : {}),
      action: 'delete',
      name: null,
    }
  }
  if (toolName !== 'api_example.create' && toolName !== 'api_example.update') return null
  const exampleId = positiveIntId(step.output?.id)
  if (exampleId == null) return null
  return {
    capability: 'response_template',
    project_id: positiveIntId(step.output?.project_id) ?? projectId,
    example_id: exampleId,
    api_id: positiveIntId(step.output?.api_id),
    resource_kind: 'example',
    resource_id: exampleId,
    action: toolName === 'api_example.create' ? 'create' : 'update',
    name: typeof step.output?.name === 'string' ? step.output.name : null,
  }
}

/**
 * 数据银行变量：create/update/delete 都带 id（delete 输出 {id, deleted:true}）。
 * scope/api_id 只有 create/update 有；消费者刷新两个变量列表即可，不依赖它们。
 */
export function bankVariableAppliedDetail(
  step: AssistantAppliedStepLike,
  projectId: number | null,
): AssistantAppliedDetail | null {
  const toolName = step.tool_name
  if (toolName !== 'bank_variable.create'
    && toolName !== 'bank_variable.update'
    && toolName !== 'bank_variable.delete') return null
  const varId = positiveIntId(step.output?.id)
  if (varId == null) return null
  return {
    capability: 'variables',
    project_id: positiveIntId(step.output?.project_id) ?? projectId,
    example_id: null,
    api_id: positiveIntId(step.output?.api_id),
    resource_kind: 'bank_variable',
    resource_id: varId,
    action: toolName.endsWith('.create') ? 'create'
      : toolName.endsWith('.update') ? 'update' : 'delete',
    name: typeof step.output?.name === 'string' ? step.output.name : null,
  }
}

/**
 * 前置/后置步骤（api_steps.update）。
 *
 * - target=example_pre：影响的是示例本身（示例级 pre_steps），复用一个 example
 *   事件，详情页按 example_id 重拉，编辑器会一并更新；
 * - target=api_pre/api_post：只影响接口级 pre/post 列表，发 api_steps 事件
 *   （example_id 为 null），详情页只更新 form.pre_steps/post_steps 两个字段，
 *   不动其它表单内容与示例编辑器草稿。
 */
export function apiStepsAppliedDetail(
  step: AssistantAppliedStepLike,
  projectId: number | null,
): AssistantAppliedDetail | null {
  if (step.tool_name !== 'api_steps.update') return null
  const apiId = positiveIntId(step.output?.api_id)
  if (apiId == null) return null
  const resolvedProjectId = positiveIntId(step.output?.project_id) ?? projectId
  const target = step.output?.target
  if (target === 'example_pre') {
    const exampleId = positiveIntId(step.output?.example_id)
    if (exampleId == null) return null
    return {
      capability: 'pre_steps',
      project_id: resolvedProjectId,
      example_id: exampleId,
      api_id: apiId,
      resource_kind: 'example',
      resource_id: exampleId,
      action: 'update',
      name: null,
    }
  }
  if (target !== 'api_pre' && target !== 'api_post') return null
  return {
    capability: 'pre_steps',
    project_id: resolvedProjectId,
    example_id: null,
    api_id: apiId,
    resource_kind: 'api_steps',
    resource_id: apiId,
    action: 'update',
    name: null,
  }
}

/**
 * 接口（api.create / api.update / api.delete）。
 *
 * update 由 ApiDetailView 用 applyApiToForm 整表写回（保留草稿门）；
 * delete 由当前接口页导航回工作台首页、DataBankDrawer 清下拉/接口变量筛选；
 * 全部动作同时刷新工作台目录树。
 */
export function apiAppliedDetail(
  step: AssistantAppliedStepLike,
  projectId: number | null,
): AssistantAppliedDetail | null {
  const toolName = step.tool_name
  if (toolName === 'api.delete') {
    const ids = extractDeleteIds(step.output)
    if (ids.length === 0) return null
    return {
      capability: 'project',
      project_id: positiveIntId(step.output?.project_id) ?? projectId,
      example_id: null,
      api_id: ids[0],
      resource_kind: 'api',
      resource_id: ids[0],
      ...(ids.length > 1 ? { resource_ids: ids } : {}),
      action: 'delete',
      name: null,
    }
  }
  if (toolName !== 'api.create' && toolName !== 'api.update') return null
  const apiId = positiveIntId(step.output?.id)
  if (apiId == null) return null
  return {
    capability: 'project',
    project_id: positiveIntId(step.output?.project_id) ?? projectId,
    example_id: null,
    api_id: apiId,
    resource_kind: 'api',
    resource_id: apiId,
    action: toolName === 'api.create' ? 'create' : 'update',
    name: typeof step.output?.name === 'string' ? step.output.name : null,
  }
}

/**
 * 目录（directory.create / directory.update / directory.delete）。
 *
 * delete 会级联删除目录下所有接口与接口级变量，详情页与数据银行抽屉据此自查并退避/重拉。
 */
export function directoryAppliedDetail(
  step: AssistantAppliedStepLike,
  projectId: number | null,
): AssistantAppliedDetail | null {
  const toolName = step.tool_name
  if (toolName === 'directory.delete') {
    const ids = extractDeleteIds(step.output)
    if (ids.length === 0) return null
    return {
      capability: 'project',
      project_id: positiveIntId(step.output?.project_id) ?? projectId,
      example_id: null,
      resource_kind: 'directory',
      resource_id: ids[0],
      ...(ids.length > 1 ? { resource_ids: ids } : {}),
      action: 'delete',
      name: null,
    }
  }
  if (toolName !== 'directory.create' && toolName !== 'directory.update') return null
  const dirId = positiveIntId(step.output?.id)
  if (dirId == null) return null
  return {
    capability: 'project',
    project_id: positiveIntId(step.output?.project_id) ?? projectId,
    example_id: null,
    resource_kind: 'directory',
    resource_id: dirId,
    action: toolName === 'directory.create' ? 'create' : 'update',
    name: typeof step.output?.name === 'string' ? step.output.name : null,
  }
}

/**
 * 项目（project.create / project.update / project.delete / project.undo_delete）。
 *
 * ⚠️ project_id 必须取自被操作项目本身的 id（而非调用方任务上下文 projectId）：
 * 用户停留在项目 A 或项目列表页时操作项目 B，绝不能把事件错派给项目 A。
 */
export function projectAppliedDetail(
  step: AssistantAppliedStepLike,
  _projectId: number | null = null,
): AssistantAppliedDetail | null {
  const toolName = step.tool_name
  if (toolName === 'project.delete') {
    const ids = extractDeleteIds(step.output)
    if (ids.length === 0) return null
    return {
      capability: 'project',
      project_id: ids[0],
      example_id: null,
      resource_kind: 'project',
      resource_id: ids[0],
      ...(ids.length > 1 ? { resource_ids: ids } : {}),
      action: 'delete',
      name: null,
    }
  }
  if (
    toolName !== 'project.create'
    && toolName !== 'project.update'
    && toolName !== 'project.undo_delete'
  ) {
    return null
  }
  const targetProjectId = positiveIntId(step.output?.id)
  if (targetProjectId == null) return null
  const action = toolName === 'project.create'
    ? 'create'
    : toolName === 'project.update'
      ? 'update'
      : 'restore'
  return {
    capability: 'project',
    project_id: targetProjectId,
    example_id: null,
    resource_kind: 'project',
    resource_id: targetProjectId,
    action,
    name: typeof step.output?.name === 'string' ? step.output.name : null,
  }
}

/** 资源库资源（asset.create / asset.update / asset.delete）。 */
export function assetAppliedDetail(
  step: AssistantAppliedStepLike,
  projectId: number | null,
): AssistantAppliedDetail | null {
  const toolName = step.tool_name
  if (toolName !== 'asset.create' && toolName !== 'asset.update' && toolName !== 'asset.delete') {
    return null
  }
  const assetId = positiveIntId(step.output?.id)
  if (assetId == null) return null
  return {
    capability: 'assets',
    project_id: positiveIntId(step.output?.project_id) ?? projectId,
    example_id: null,
    resource_kind: 'asset',
    resource_id: assetId,
    action: toolName.endsWith('.create') ? 'create' : toolName.endsWith('.update') ? 'update' : 'delete',
    name: typeof step.output?.name === 'string' ? step.output.name : null,
  }
}

/** AI 试发模拟请求（api.try_send）：写一条调用日志，不改目录树。 */
export function requestLogAppliedDetail(
  step: AssistantAppliedStepLike,
  projectId: number | null,
): AssistantAppliedDetail | null {
  if (step.tool_name !== 'api.try_send') return null
  const apiId = positiveIntId(step.output?.api_id)
  const resolvedProjectId = positiveIntId(step.output?.project_id) ?? projectId
  if (apiId == null && resolvedProjectId == null) return null
  return {
    capability: 'project',
    project_id: resolvedProjectId,
    example_id: null,
    api_id: apiId,
    resource_kind: 'request_log',
    resource_id: null,
    action: 'create',
    name: null,
  }
}

/** 人工检查点（workflow.manual_checkpoint）：零写库，不刷新目录树或页面数据。 */
export function checkpointAppliedDetail(
  step: AssistantAppliedStepLike,
  projectId: number | null,
): AssistantAppliedDetail | null {
  if (step.tool_name !== 'workflow.manual_checkpoint') return null
  return {
    capability: 'manual_checkpoint',
    project_id: positiveIntId(step.output?.project_id) ?? projectId,
    example_id: null,
    resource_kind: 'checkpoint',
    resource_id: null,
    action: 'noop',
    name: null,
  }
}

/**
 * 单一步骤 → 页面刷新事件（v2 完成广播的唯一派生入口）。
 *
 * 十个派生函数工具名互不相交，覆盖全部 25 个 V2 工具；
 * 返回 null 的步骤仍由调用方补旧形态事件（目录树等旧消费者靠它刷新）。
 */
export function appliedDetailForStep(
  step: AssistantAppliedStepLike,
  projectId: number | null,
): AssistantAppliedDetail | null {
  return bankOpAppliedDetail(step, projectId)
    ?? exampleAppliedDetail(step, projectId)
    ?? bankVariableAppliedDetail(step, projectId)
    ?? apiStepsAppliedDetail(step, projectId)
    ?? apiAppliedDetail(step, projectId)
    ?? directoryAppliedDetail(step, projectId)
    ?? projectAppliedDetail(step, projectId)
    ?? assetAppliedDetail(step, projectId)
    ?? requestLogAppliedDetail(step, projectId)
    ?? checkpointAppliedDetail(step, projectId)
}

const NON_TREE_RESOURCE_KINDS = new Set([
  'bank_op',
  'bank_variable',
  'api_steps',
  'project',
  'asset',
  'request_log',
  'checkpoint',
])

/**
 * 工作台目录树是否该因这条事件重拉接口目录。
 *
 * 仅 api / directory / example 以及无 resource_kind 的旧事件重拉目录树；
 * 银行操作/变量、前后置步骤、项目元信息、资源库、调用日志、检查点都不改变目录结构。
 */
export function shouldReloadWorkbenchTree(detail: AssistantAppliedDetail): boolean {
  if (!detail.resource_kind) return true
  return !NON_TREE_RESOURCE_KINDS.has(detail.resource_kind)
}

/** 资源库列表 / 选择器 / 引用提示是否该因这条事件刷新。 */
export function shouldReloadAssets(
  detail: AssistantAppliedDetail,
  projectId: number,
): boolean {
  return detail.project_id === projectId
    && detail.resource_kind === 'asset'
    && detail.action !== 'prefill'
    && detail.action !== 'noop'
}

/** 调用日志 / 统计 / 模板命中数是否该因这条事件刷新。 */
export function shouldReloadRequestLogs(
  detail: AssistantAppliedDetail,
  projectId: number,
): boolean {
  return detail.project_id === projectId
    && detail.resource_kind === 'request_log'
    && detail.action !== 'noop'
}

/** 项目列表页是否该因这条事件重拉。 */
export function shouldReloadProjectList(detail: AssistantAppliedDetail): boolean {
  return detail.resource_kind === 'project'
    && detail.action !== 'prefill'
    && detail.action !== 'noop'
}

/** 当前项目详情（侧栏卡 / 工作台头 / 设置表单）是否该重拉。 */
export function shouldRefreshProjectDetail(
  detail: AssistantAppliedDetail,
  projectId: number,
): boolean {
  return detail.project_id === projectId
    && detail.resource_kind === 'project'
    && detail.action !== 'delete'
    && detail.action !== 'prefill'
    && detail.action !== 'noop'
}

/** 当前项目是否被 AI 删除（支持单条与批量 id）。 */
export function isProjectDeletedEvent(
  detail: AssistantAppliedDetail,
  projectId: number | null | undefined,
): boolean {
  if (!projectId || !Number.isInteger(projectId) || projectId <= 0) return false
  return detail.resource_kind === 'project'
    && detail.action === 'delete'
    && deletedResourceIds(detail).includes(projectId)
}

/** 当前接口是否被 AI 删除（支持单条与批量 id）。 */
export function isApiDeletedEvent(
  detail: AssistantAppliedDetail,
  apiId: number | null | undefined,
): boolean {
  if (!apiId || !Number.isInteger(apiId) || apiId <= 0) return false
  return detail.resource_kind === 'api'
    && detail.action === 'delete'
    && deletedResourceIds(detail).includes(apiId)
}

/** 数据银行「接口变量」页签的接口下拉与列表是否受接口/目录删改影响。 */
export function shouldRefreshBankApiOptions(
  detail: AssistantAppliedDetail,
  projectId: number,
): boolean {
  if (detail.project_id !== projectId) return false
  if (detail.action === 'prefill' || detail.action === 'noop') return false
  return detail.resource_kind === 'api'
    || (detail.resource_kind === 'directory' && detail.action === 'delete')
}

/** `shouldAutoOpenBankOp` 的运行时上下文（全部由抽屉在刷新后求值）。 */
export interface BankOpAutoOpenContext {
  projectId: number
  visible: boolean
  readonly: boolean
  dirty: boolean
  inCurrentPage: boolean
  batchSize: number
}

/**
 * 从一批资源 id 里取「当前页命中」的最后一条；没有命中返回 null。
 *
 * 批量事件可能同时包含 update（在当前页）与 create（不在当前页）：
 * 必须先求命中集合再取最后一条，否则「最后一条事件恰好不在当前页」
 * 会让当前页上确实存在的更新漏掉高亮。
 */
export function lastResourceIdInPage(
  resourceIds: readonly number[],
  pageIds: readonly number[],
): number | null {
  const page = new Set(pageIds)
  for (let i = resourceIds.length - 1; i >= 0; i--) {
    if (page.has(resourceIds[i])) return resourceIds[i]
  }
  return null
}

/**
 * 刷新后是否自动打开刚建的操作编辑弹窗。
 *
 * 只对「单条 create」成立：update 只刷新/高亮，批量只汇总
 * 不逐条弹窗；隐藏实例、只读项目、表单有未保存修改、新记录已在当前页
 * （已在眼前就只高亮）都不打开 —— 这些门缺一个就会覆盖用户输入或
 * 在错误的项目里弹窗。
 *
 * `resource_id` 必须是**有限正整数**：导出的契约函数可能被外部 producer
 * 调用，NaN/Infinity/负数/小数会拼出非法 URL。
 */
export function shouldAutoOpenBankOp(
  detail: AssistantAppliedDetail,
  ctx: BankOpAutoOpenContext,
): boolean {
  return shouldReloadBankOps(detail, ctx.projectId)
    && detail.action === 'create'
    && typeof detail.resource_id === 'number'
    && Number.isFinite(detail.resource_id)
    && Number.isInteger(detail.resource_id)
    && detail.resource_id > 0
    && ctx.visible
    && !ctx.readonly
    && !ctx.dirty
    && !ctx.inCurrentPage
    && ctx.batchSize === 1
}

export const ASSISTANT_APPLIED_EVENT = 'mp-assistant-applied'

/** 应用成功后广播；非浏览器环境（测试）静默跳过。 */
export function emitAssistantApplied(detail: AssistantAppliedDetail): void {
  if (typeof window === 'undefined') return
  window.dispatchEvent(new CustomEvent(ASSISTANT_APPLIED_EVENT, { detail }))
}

/** 订阅；返回取消函数（组件卸载时必须调用，避免重复监听）。 */
export function onAssistantApplied(
  handler: (detail: AssistantAppliedDetail) => void,
): () => void {
  if (typeof window === 'undefined') return () => {}
  const listener = (event: Event) => {
    handler((event as CustomEvent<AssistantAppliedDetail>).detail)
  }
  window.addEventListener(ASSISTANT_APPLIED_EVENT, listener)
  return () => window.removeEventListener(ASSISTANT_APPLIED_EVENT, listener)
}
