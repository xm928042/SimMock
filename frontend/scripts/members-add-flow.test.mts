/**
 * 成员管理入口守卫（2026-11-16）。
 *
 * 背景：添加成员的下拉曾经直接调 users/search，已加入项目的人仍出现在候选里
 * （用户截图：ww 已在成员表，输入框下拉仍列 admin/ww）。修法不是在下拉里补一次
 * 前端过滤，而是让候选接口从数据源头排除 owner + 现有成员，弹窗只消费它。
 *
 * 守卫的不变量：
 *   1) 添加弹窗的候选只来自 listMemberCandidates（后端已排除已加入者）；
 *      不得退回 users/search —— 那会重新带出已加入成员。
 *   2) 提交走批量接口 batchAddMembers（多选后一次提交）。
 *   3) 批量移除留在成员主列表：selection 列排除 owner，确认后调 batchRemoveMembers。
 *   4) 旧的单行输入 + 文本框批量入口保持移除，避免两套添加交互并存。
 *
 * 跑法：node --experimental-strip-types scripts/members-add-flow.test.mts
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

/** 去注释：注释里出现的接口名/函数名不算接线，否则守卫会被说明文字骗绿。 */
function stripComments(text: string): string {
  return text
    .replace(/<!--[\s\S]*?-->/g, '')
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/^\s*\/\/.*$/gm, '')
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (rel: string) => stripComments(readFileSync(`${root}${rel}`, 'utf8'))

const dialog = read('src/components/AddMembersDialog.vue')
const view = read('src/views/ProjectSettingsView.vue')
const api = read('src/api/members.ts')
const app = read('src/App.vue')
const workbench = read('src/views/WorkbenchView.vue')

console.log('\n== 0. 读到的确实是成员相关文件（防路径漂移后整组空转） ==')
yes(dialog.includes('addDialogTitle'), '0.1 弹窗文件可读且引用 addDialogTitle')
yes(view.includes('canManageMembers'), '0.2 项目设置页可读且含成员权限门')
yes(api.includes('listMemberCandidates'), '0.3 members api 文件可读且含候选接口')

console.log('\n== 1. 添加弹窗：候选来源与提交接口 ==')
yes(/listMemberCandidates\s*\(/.test(dialog),
  '1.1 候选来自 listMemberCandidates（后端排除 owner 与现有成员）')
yes(!/searchUsers\s*\(/.test(dialog),
  '1.2 弹窗不调 users/search —— 全量搜索会重新带出已加入成员')
yes(/batchAddMembers\s*\(/.test(dialog),
  '1.3 多选后调用 batchAddMembers 提交')
yes(/member-candidates/.test(api) && /\/projects\/\$\{projectId\}\/member-candidates/.test(api),
  '1.4 api 层命中 /projects/{id}/member-candidates')

console.log('\n== 2. 批量移除：主列表接线 ==')
yes(/<AddMembersDialog[\s\S]{0,300}?v-model="addMembersVisible"/.test(view),
  '2.1 项目设置页挂载 AddMembersDialog 并绑定 addMembersVisible')
yes(/type="selection"[\s\S]{0,200}?:selectable="isMemberSelectable"/.test(view),
  '2.2 成员表有多选列且 selectable 指向 isMemberSelectable')
yes(/function isMemberSelectable\(row: ProjectMember\) \{\s*return row\.role !== 'owner'\s*\}/.test(view),
  '2.3 isMemberSelectable 明确排除 owner（负责人只能走转让）')
yes(/row-key="user_id"/.test(view) && /reserve-selection/.test(view),
  '2.4 成员表 row-key=user_id + reserve-selection —— 翻页才能保留跨页选中')
yes(/@click="onBatchRemoveMembers"/.test(view),
  '2.5 批量移除按钮接到 onBatchRemoveMembers')
yes(/batchRemoveMembers\s*\(\s*projectId\.value\s*,\s*ids\s*\)/.test(view),
  '2.6 批量移除调用 batchRemoveMembers(projectId, ids)')

console.log('\n== 3. 旧入口必须保持移除（两套添加交互不能并存） ==')
yes(!/batchAddText/.test(view), '3.1 旧文本框批量添加入口已移除')
yes(!/newMemberUsername/.test(view), '3.2 旧单行输入入口已移除')
yes(!/@click="onBatchAdd"/.test(view), '3.3 旧 onBatchAdd 接线已移除')

console.log('\n== 4. 跨项目/陈旧选中/上限（审计 P0+P1 回归） ==')
yes(
  /<router-view\s+:key="topRouteKey"/.test(app)
    && /top\?\.name\s*===\s*'project-workbench'[\s\S]{0,120}?route\.params\.id/.test(app)
    && /return\s+route\.path/.test(app)
    && /<router-view\s+:key="workbenchChildKey"/.test(workbench)
    && /route\.name\s*===\s*'workbench-api'[\s\S]{0,120}?route\.params\.id/.test(workbench)
    && /return\s+route\.path/.test(workbench),
  '4.1 router-view 跨项目按 id/path 重建 —— 不同项目 id 不复用页面实例（防跨项目误删）')
yes(/async function onRemoveMember[\s\S]{0,500}?clearMemberSelection\(\)/.test(view),
  '4.2 单条移除成功后清空选中（reserve-selection 会保留已删行）')
yes(/async function doTransfer[\s\S]{0,700}?clearMemberSelection\(\)/.test(view),
  '4.3 转让负责人成功后清空选中（角色与 owner 行都变了）')
yes(/if \(ids\.length > 50\)[\s\S]{0,120}?errors\.member\.batchTooLarge/.test(view),
  '4.4 批量移除前端先拦 50 上限并给可读提示')
yes(/selected\.value\.size > 50[\s\S]{0,120}?errors\.member\.batchTooLarge/.test(dialog),
  '4.5 添加弹窗前端先拦 50 上限并给可读提示')
yes(/:show-close="!submitting"[\s\S]{0,120}?:close-on-press-escape="!submitting"/.test(dialog),
  '4.6 提交中禁止关闭弹窗（避免响应回写到已关闭会话）')
yes(/@click="clearSelected"/.test(dialog),
  '4.7 跨搜索词的已选项有显式清除入口（按钮接线，不只是函数定义）')

console.log('\n== 5. 已选成员弹窗（与资源库/调用日志同一处置） ==')
yes(/projects\.members\.selectedMembers[\s\S]{0,700}?@click="memberSelectedVisible = true"/.test(view),
  '5.1 操作栏的已选人数是按钮，点击打开已选成员弹窗（不是纯文本）')
yes(/v-model="memberSelectedVisible"[\s\S]{0,200}?projects\.members\.selectedTitle/.test(view),
  '5.2 已选弹窗挂载且标题走 i18n')
yes(/projects\.members\.selectedEmpty/.test(view),
  '5.3 空态文案走 i18n（选中被清空时不留空白弹窗）')
yes(/@click="unselectMember\(row\.user_id\)"/.test(view),
  '5.4 弹窗内每行「取消选择」接到 unselectMember')
yes(/function unselectMember\(userId: number\)[\s\S]{0,700}?toggleRowSelection/.test(view),
  '5.5 单条取消同步表格选中 —— row-key+reserve-selection 会在翻页后恢复勾选')
yes(/function clearMemberSelection\(\)[\s\S]{0,300}?memberSelectedVisible\.value = false/.test(view),
  '5.6 「清空」同时收起已选弹窗（清空后弹窗里没有可核对的内容）')
yes(/useAssistantOverlay\(\(\) =>[\s\S]{0,400}?memberSelectedVisible\.value/.test(view),
  '5.7 已选弹窗打开时助手浮层让位（与其它弹窗同口径）')

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.log('有断言失败')
  process.exit(1)
}
console.log('全部通过')
