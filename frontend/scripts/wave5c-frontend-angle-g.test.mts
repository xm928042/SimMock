/**
 * Wave 5C Angle G 前端修复源码守卫（G-1 ~ G-8）。
 *
 * 覆盖：
 * - G-1: ProjectVarsView onSave 新建跳末页使用 pageSize.value，不硬编码 PAGE_SIZE
 * - G-2: TryRunner onSend 入口同步防重入与 sendSeq 序号守卫
 * - G-3: DataBankDrawer reloadOpsOnly 独立 opsListSeq 序号守卫
 * - G-4: SystemSettingsView onSaveTab 保存后保留未落库/跳过草稿
 * - G-5: AuditLogsView / UserManagementView / SystemSettingsView.loadGrantCandidates 列表请求序号守卫
 * - G-6: AssetLibraryView drainQueue 卸载中止与队列清空
 * - G-7: SystemSettingsView onBeforeUnload 401 清理 token 后不拦截跳转
 * - G-8: ProjectDatasourceTab reload 序号/catch、开关 per-row loading 与 onSaveDs 防重入
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import { bodyOf, matchBrace, stripComments } from './guard-source.mts'

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (rel: string) => stripComments(readFileSync(`${root}${rel}`, 'utf8'))

const projectVars = read('src/views/ProjectVarsView.vue')
const tryRunner = read('src/components/workbench/TryRunner.vue')
const dataBank = read('src/components/workbench/DataBankDrawer.vue')
const sysSettings = read('src/views/SystemSettingsView.vue')
const auditLogs = read('src/views/AuditLogsView.vue')
const userMgmt = read('src/views/UserManagementView.vue')
const assetLib = read('src/views/AssetLibraryView.vue')
const dsTab = read('src/components/ProjectDatasourceTab.vue')

// G-1: ProjectVarsView 新建变量按 pageSize.value 算末页
{
  const fn = bodyOf(projectVars, 'async function onSave(')
  assert.ok(!/\/\s*PAGE_SIZE\b/.test(fn), 'onSave 不得硬编码除以 PAGE_SIZE')
  assert.match(fn, /\/\s*pageSize\.value\b/)
}

// G-2: TryRunner onSend 同步防重入与序号守卫
{
  const fn = bodyOf(tryRunner, 'async function onSend(')
  assert.match(fn, /^\s*if\s*\(\s*sending\.value\s*\)\s*return/m)
  assert.match(fn, /const\s+seq\s*=\s*\+\+sendSeq/)
  assert.match(fn, /if\s*\(\s*seq\s*!==\s*sendSeq\s*\)\s*return/)
  assert.match(fn, /if\s*\(\s*seq\s*===\s*sendSeq\s*\)\s*\{\s*sending\.value\s*=\s*false/)
}

// G-3: DataBankDrawer reloadOpsOnly 独立 opsListSeq 序号守卫
{
  const fn = bodyOf(dataBank, 'async function reloadOpsOnly(')
  assert.match(fn, /const\s+listSeq\s*=\s*\+\+opsListSeq/)
  assert.match(fn, /if\s*\(\s*listSeq\s*!==\s*opsListSeq\s*\)\s*return/)
  assert.ok(!/\+\+opSeq\b/.test(fn), 'reloadOpsOnly 不得改动 opSeq')
}

// G-4: SystemSettingsView onSaveTab 重载后保留未落库草稿（配对括号提取函数体）
{
  const sigStart = sysSettings.indexOf('async function onSaveTab(')
  const paramEnd = sysSettings.indexOf(')', sigStart)
  const openBrace = sysSettings.indexOf('{', paramEnd)
  const closeBrace = openBrace >= 0 ? matchBrace(sysSettings, openBrace) : -1
  const fn = openBrace >= 0 && closeBrace > openBrace ? sysSettings.slice(openBrace + 1, closeBrace) : ''
  assert.ok(fn.length > 0, 'onSaveTab body extraction failed')
  assert.match(fn, /const\s+unsavedDrafts\s*=\s*\{\s*\.\.\.drafts\.value\s*\}/)
  assert.match(fn, /await\s+loadSettingsOnly\(\)/)
  assert.match(fn, /drafts\.value\s*=\s*\{\s*\.\.\.drafts\.value,\s*\.\.\.unsavedDrafts\s*\}/)
}

// G-5: 三处列表 load 请求序号与 loading 护栏
{
  const auditFn = bodyOf(auditLogs, 'async function load(')
  assert.match(auditFn, /const\s+seq\s*=\s*\+\+loadSeq/)
  assert.match(auditFn, /if\s*\(\s*seq\s*!==\s*loadSeq\s*\)\s*return/)
  assert.match(auditFn, /if\s*\(\s*seq\s*===\s*loadSeq\s*\)\s*loading\.value\s*=\s*false/)

  const userFn = bodyOf(userMgmt, 'async function load(')
  assert.match(userFn, /const\s+seq\s*=\s*\+\+loadSeq/)
  assert.match(userFn, /if\s*\(\s*seq\s*!==\s*loadSeq\s*\)\s*return/)
  assert.match(userFn, /if\s*\(\s*seq\s*===\s*loadSeq\s*\)\s*loading\.value\s*=\s*false/)

  const grantFn = bodyOf(sysSettings, 'async function loadGrantCandidates(')
  assert.match(grantFn, /const\s+seq\s*=\s*\+\+grantLoadSeq/)
  assert.match(grantFn, /if\s*\(\s*seq\s*!==\s*grantLoadSeq\s*\)\s*return/)
  assert.match(grantFn, /if\s*\(\s*seq\s*===\s*grantLoadSeq\s*\)\s*grantLoading\.value\s*=\s*false/)
}

// G-6: AssetLibraryView drainQueue 卸载停止与队列清空
{
  const fn = bodyOf(assetLib, 'async function drainQueue(')
  assert.match(fn, /if\s*\(\s*uploading\.value\s*\|\|\s*drainUnmounted\s*\)\s*return/)
  assert.match(fn, /if\s*\(\s*drainUnmounted\s*\)\s*break/)
  assert.match(fn, /if\s*\(\s*drainUnmounted\s*\)\s*return/)
  assert.match(assetLib, /onBeforeUnmount\([\s\S]*drainUnmounted\s*=\s*true[\s\S]*queue\.length\s*=\s*0/)
}

// G-7: SystemSettingsView onBeforeUnload 与 onBeforeRouteLeave 检查 loadStoredToken
{
  const fn = bodyOf(sysSettings, 'function installLeaveGuards(')
  assert.match(fn, /onBeforeRouteLeave[\s\S]*if\s*\(\s*!loadStoredToken\(\)\s*\|\|\s*!anyDirty\(\)\s*\)\s*return\s+true/)
  assert.match(fn, /onBeforeUnload[\s\S]*if\s*\(\s*!loadStoredToken\(\)\s*\|\|\s*!anyDirty\(\)\s*\)\s*return/)
}

// G-8: ProjectDatasourceTab reload 序号、开关 per-row togglingIds 与 onSaveDs 防重入
{
  const reloadFn = bodyOf(dsTab, 'async function reload(')
  assert.match(reloadFn, /const\s+seq\s*=\s*\+\+reloadSeq/)
  assert.match(reloadFn, /if\s*\(\s*seq\s*!==\s*reloadSeq\s*\)\s*return/)
  assert.match(reloadFn, /try\s*\{[\s\S]*catch/)

  const toggleFn = bodyOf(dsTab, 'async function onToggleDsEnabled(')
  assert.match(toggleFn, /togglingIds\.value\[row\.id\]/)
  assert.match(toggleFn, /try\s*\{[\s\S]*catch[\s\S]*finally/)
  assert.match(dsTab, /:disabled="readonly\s*\|\|\s*Boolean\(togglingIds\[row\.id\]\)"/)

  const saveFn = bodyOf(dsTab, 'async function onSaveDs(')
  assert.match(saveFn, /if\s*\(\s*saving\.value\s*\)\s*return/)
  assert.match(dsTab, /onMounted\(\(\)\s*=>\s*\{\s*void\s+reload\(\)\s*\}\)/)
}

console.log('wave5c-frontend-angle-g: OK (all G-1..G-8 contracts verified)')
