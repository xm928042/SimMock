/** 访客/成员/管理员判定的纯逻辑守卫。跑法见文件末。 */
import {
  canManageProjectSettings, canViewProjectAudit, isProjectGuest,
  isProjectMember, resolveStepOpsState,
} from '../src/utils/guestAccess.ts'

let pass = 0, fails = 0
function yes(cond: boolean, label: string): void {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { fails++; console.error(`✗ ${label}`) }
}

const members = [
  { user_id: 2, role: 'member' },
  { user_id: 3, role: 'viewer' },
  { user_id: 4, role: 'admin' },
]
const base = { isAdmin: false, userId: 1, ownerId: 1 as number | null, members }

yes(isProjectGuest(null, 1) === false, '角色未回时 fail-open（不隐藏菜单）')
yes(isProjectGuest({ pid: 9, role: 'guest', is_admin: false }, 1) === false,
  '旧项目的 guest 不影响新项目')
yes(isProjectGuest({ pid: 1, role: 'guest', is_admin: true }, 1) === false,
  '平台管理员旁路：role=guest + is_admin 不算访客')
yes(isProjectGuest({ pid: 1, role: 'guest', is_admin: false }, 1) === true,
  '真访客')
yes(isProjectGuest({ pid: 1, role: 'viewer', is_admin: false }, 1) === false,
  'viewer 不是访客')

yes(canManageProjectSettings({ ...base, isAdmin: true, userId: 99, ownerId: null }) === true,
  '平台管理员恒可改')
yes(canManageProjectSettings(base) === true, 'owner 可改')
yes(canManageProjectSettings({ ...base, userId: 4, ownerId: 1 }) === true,
  '项目管理员可改')
yes(canManageProjectSettings({ ...base, userId: 2, ownerId: 1 }) === false,
  '普通成员不可改')
yes(canManageProjectSettings({ ...base, userId: 3, ownerId: 1 }) === false,
  'viewer 不可改')
yes(canManageProjectSettings({ ...base, userId: null, ownerId: 1 }) === false,
  '未登录不可改')

yes(canViewProjectAudit({ ...base, userId: 2, ownerId: 1 }) === true,
  '普通成员可读变更历史（后端 require_member_strict）')
yes(canViewProjectAudit({ ...base, userId: 3, ownerId: 1 }) === false,
  'viewer 不可读变更历史')
yes(canViewProjectAudit({ ...base, userId: 4, ownerId: 1 }) === true,
  '项目管理员可读变更历史')

yes(isProjectMember({ ...base, userId: 3, ownerId: 1 }) === true,
  'viewer 是成员（可看数据源只读）')
yes(isProjectMember({ ...base, userId: 9, ownerId: 1 }) === false,
  '访客不是成员')

yes(resolveStepOpsState(false, true) === 'restricted',
  '访客即使残留 loaded 也显示 restricted')
yes(resolveStepOpsState(undefined, true) === 'loading',
  '成员判定未回时是 loading（不谎报已删除）')
yes(resolveStepOpsState(true, true) === 'ready', '成员且已加载为 ready')
yes(resolveStepOpsState(true, false) === 'loading', '成员未加载为 loading')

console.log(`\n${pass} passed, ${fails} failed`)
if (fails > 0) process.exit(1)
