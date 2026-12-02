/**
 * 项目角色判定纯函数。
 *
 * 口径必须与后端 deps.py 对齐：
 * 访客判定用 `/projects/{id}/my-role`，平台管理员旁路；
 * 项目设置修改 = owner ∪ 项目管理员（ProjectMember.role='admin'）∪ 平台管理员
 * my-role 把 admin 折叠成 member，所以设置页必须用 members 名单判定；
 * 变更历史可读 = owner ∪ 非 viewer 成员 ∪ 平台管理员（require_member_strict）。
 */

export type ProjectRole = 'owner' | 'member' | 'viewer' | 'guest'

export interface MyRoleInfo {
  role: ProjectRole
  is_admin: boolean
}

/** 角色所属项目 id 一并带上：切项目窗口期的旧响应不得生效。 */
export interface ProjectRoleState extends MyRoleInfo {
  pid: number
}

export interface ProjectMemberLike {
  user_id: number
  role: string
}

export interface ProjectPermissionInput {
  isAdmin: boolean
  userId: number | null | undefined
  ownerId: number | null | undefined
  members: ProjectMemberLike[]
}

/** 只有「确实是 guest 且不是平台管理员」才算访客；未回/旧项目一律 fail-open。 */
export function isProjectGuest(
  state: ProjectRoleState | null | undefined,
  currentProjectId: number | null | undefined,
): boolean {
  if (!state || currentProjectId == null || state.pid !== currentProjectId) return false
  return state.role === 'guest' && !state.is_admin
}

/** 真实成员（含 viewer）；平台管理员旁路。 */
export function isProjectMember(p: ProjectPermissionInput): boolean {
  if (p.isAdmin) return true
  if (p.userId == null) return false
  if (p.ownerId != null && p.ownerId === p.userId) return true
  return p.members.some((m) => m.user_id === p.userId)
}

/** 项目设置可改：平台管理员 ∪ owner ∪ 项目管理员（role=admin）。 */
export function canManageProjectSettings(p: ProjectPermissionInput): boolean {
  if (p.isAdmin) return true
  if (p.userId == null) return false
  if (p.ownerId != null && p.ownerId === p.userId) return true
  return p.members.some((m) => m.user_id === p.userId && m.role === 'admin')
}

/** 变更历史可读：与后端 require_member_strict 同口径（owner ∪ 非 viewer 成员 ∪ 平台管理员）。 */
export function canViewProjectAudit(p: ProjectPermissionInput): boolean {
  if (p.isAdmin) return true
  if (p.userId == null) return false
  if (p.ownerId != null && p.ownerId === p.userId) return true
  return p.members.some((m) => m.user_id === p.userId && m.role !== 'viewer')
}

export type StepOpsState = 'ready' | 'loading' | 'restricted'

/** 步骤行「已删除」只在 ready 时才允许出现。 */
export function resolveStepOpsState(
  strictMember: boolean | undefined,
  opsLoaded: boolean,
): StepOpsState {
  if (strictMember === false) return 'restricted'
  if (strictMember === undefined) return 'loading'
  return opsLoaded ? 'ready' : 'loading'
}
