/**
 * Wave 4B 前端异步竞态、未保存状态防覆写、XSS 与监听清理守卫。
 *
 * 覆盖 FE-01 ~ FE-11：
 * - FE-01: LogListView onRowClick 序号保护与 catch
 * - FE-02: ProjectSettingsView loadTokens / loadAuditLogs 序号与 loading 护栏
 * - FE-03: ProjectSettingsView 保留 fallback_upstream.allow_private（非硬编码 false）
 * - FE-04: ApiDetailView onCreateExample / onCloneExample 前 confirmDiscardIfDirty 校验
 * - FE-05: ApiDetailView onExampleSaved 原地更新列表，不调用 load() 冲掉顶层表单编辑
 * - FE-06: ExampleEditor runPreview abort 护栏 & onSave 在途编辑不被 Object.assign 覆写
 * - FE-07: ManualDrawer 私有 Marked 实例、errorDoc XSS 转义、定时器卸载清理
 * - FE-08: AiAssistantDock 切会话/新会话复位 planning，finally 序号保护，主动 abort 不回填草稿
 * - FE-09: ExampleEditor openDiff / loadVersions / viewVersion / loadComments 序号保护
 * - FE-10: AiAssistantDock onActionGrant 防重入 + apiMetaCache 短 TTL/LRU 上限
 * - FE-11: useContainerNarrow 卸载时清理拖拽监听/RAF/body cursor class
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { Marked, marked } from 'marked'

import { bodyOf, stripComments } from './guard-source.mts'

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (rel: string) => readFileSync(`${root}${rel}`, 'utf8')

const logList = stripComments(read('src/views/LogListView.vue'))
const projSettings = stripComments(read('src/views/ProjectSettingsView.vue'))
const apiDetail = stripComments(read('src/views/ApiDetailView.vue'))
const editor = stripComments(read('src/components/workbench/ExampleEditor.vue'))
const manualDrawer = stripComments(read('src/components/workbench/ManualDrawer.vue'))
const dock = stripComments(read('src/components/assistant/AiAssistantDock.vue'))
const containerNarrow = stripComments(read('src/utils/useContainerNarrow.ts'))

// FE-01
{
  const fn = bodyOf(logList, 'async function onRowClick(')
  assert.match(fn, /const seq = \+\+detailSeq/)
  assert.match(fn, /if \(seq !== detailSeq\) return/)
  assert.match(fn, /try\s*\{[\s\S]*catch/)
}

// FE-02
{
  const tokensFn = bodyOf(projSettings, 'async function loadTokens(')
  assert.match(tokensFn, /const seq = \+\+tokensSeq[\s\S]*if \(seq !== tokensSeq\) return/)
  const auditFn = bodyOf(projSettings, 'async function loadAuditLogs(')
  assert.match(auditFn, /const seq = \+\+auditSeq[\s\S]*if \(seq !== auditSeq\) return/)
  assert.match(auditFn, /if \(seq === auditSeq\) auditLoading\.value = false/)
}

// FE-03
{
  assert.ok(!/allow_private:\s*false/.test(bodyOf(projSettings, 'function onResetAdvanced(')),
    'onResetAdvanced 不得硬编码 allow_private: false')
  assert.ok(!/allow_private:\s*false/.test(bodyOf(projSettings, 'async function onSaveAdvanced(')),
    'onSaveAdvanced 不得硬编码 allow_private: false')
  assert.ok(!/allow_private:\s*false/.test(projSettings.slice(projSettings.indexOf('const fallbackTimeout'), projSettings.indexOf('const orig ='))),
    'fallbackTimeout setter 不得硬编码 allow_private: false')
  assert.match(projSettings, /fallback_allow_private:\s*boolean/)
  assert.match(projSettings, /fallback_allow_private:\s*!!form\.fallback_upstream\?\.allow_private/)
}

// FE-04 & FE-05
{
  const createFn = bodyOf(apiDetail, 'async function onCreateExample(')
  const cloneFn = bodyOf(apiDetail, 'async function onCloneExample(')
  assert.match(createFn, /confirmDiscardIfDirty\(\)/)
  assert.match(cloneFn, /confirmDiscardIfDirty\(\)/)
  const savedFn = bodyOf(apiDetail, 'function onExampleSaved(')
  assert.ok(!/\bload\(\)/.test(savedFn), 'onExampleSaved 不得调用 load() 冲掉顶层接口编辑')
  assert.match(savedFn, /updated\.is_default/)
}

// FE-06 & FE-09
{
  const previewFn = bodyOf(editor, 'async function runPreview(')
  assert.match(previewFn, /const seq = \+\+previewSeq/)
  assert.match(previewFn, /if \(abort\.signal\.aborted\)\s*\{\s*if \(seq === previewSeq\)/)

  const saveStart = editor.indexOf('async function onSave(')
  const saveEnd = editor.indexOf('} finally {', saveStart)
  assert.ok(saveStart >= 0 && saveEnd > saveStart)
  const saveFn = editor.slice(saveStart, saveEnd)
  assert.match(saveFn, /const snapBeforeSave = snapshotOf\(/)
  assert.match(saveFn, /const editedWhileSaving = snapshotOf\(toRaw\(form\)\) !== snapBeforeSave/)
  assert.match(saveFn, /if \(!editedWhileSaving\)\s*\{[\s\S]*Object\.assign\(form, data\)/)
  assert.match(saveFn, /skipNextModelSyncForId = data\.id/)
  assert.match(saveFn, /baseForSnapshot = \{\s*\.\.\.toRaw\(form\),\s*\.\.\.data\s*\}/)
  assert.match(editor, /if \(skipNextModelSyncForId !== null && next\.id === skipNextModelSyncForId\)/)

  assert.match(bodyOf(editor, 'async function openDiff('), /const seq = \+\+diffSeq[\s\S]*if \(seq !== diffSeq\) return/)
  assert.match(bodyOf(editor, 'async function loadComments('), /const seq = \+\+commentsSeq[\s\S]*if \(seq !== commentsSeq\) return/)
  assert.match(bodyOf(editor, 'async function loadVersions('), /const seq = \+\+versionsSeq[\s\S]*if \(seq !== versionsSeq\) return/)
  assert.match(bodyOf(editor, 'async function viewVersion('), /const seq = \+\+versionDetailSeq[\s\S]*if \(seq !== versionDetailSeq\) return/)
}

// FE-07
{
  assert.ok(!/\bmarked\.use\(/.test(manualDrawer), 'ManualDrawer 不得调用全局 marked.use()')
  assert.match(manualDrawer, /new Marked\(/)
  const errFn = bodyOf(manualDrawer, 'function errorDoc(')
  assert.match(errFn, /escapeHtmlFull\(body\)/)
  assert.match(manualDrawer, /clearTimeout\(_bindScrollTimer\)/)
  assert.match(manualDrawer, /clearTimeout\(_scrollTimer\)/)
  assert.match(manualDrawer, /if \(!v\)[\s\S]{0,180}_boundScrollEl\.removeEventListener\('scroll',\s*onScroll\)/)

  // 运行时验证私有 Marked 实例不会污染默认 marked
  let touchedGlobal = false
  const localMarked = new Marked({
    renderer: {
      heading() {
        touchedGlobal = true
        return '<h1>x</h1>'
      },
    },
  })
  const out = localMarked.parse('hello **world**', { async: false }) as string
  assert.match(out, /<strong>world<\/strong>/)
  touchedGlobal = false
  const globalHtml = marked.parse('# clean', { async: false }) as string
  assert.equal(touchedGlobal, false)
  assert.match(globalHtml, /<h1>clean<\/h1>/)
}

// FE-08 & FE-10
{
  const selFn = bodyOf(dock, 'function onSelectConversation(')
  const newFn = bodyOf(dock, 'function startNewChat(')
  assert.match(selFn, /abortInFlightPlan\(\)[\s\S]{0,60}planning\.value = false/)
  assert.match(newFn, /abortInFlightPlan\(\)[\s\S]{0,60}planning\.value = false/)
  assert.match(dock, /if \(controller\.signal\.aborted && seq !== planSeq\) return/)
  assert.match(dock, /if \(seq === planSeq\) planning\.value = false/)

  const grantFn = bodyOf(dock, 'async function onActionGrant(')
  assert.match(grantFn, /if \(grantingCards\.has\(card\)\) return/)
  assert.match(grantFn, /grantingCards\.add\(card\)/)
  assert.match(grantFn, /grantingCards\.delete\(card\)/)
  assert.match(dock, /API_META_TTL_MS/)
  assert.match(dock, /apiMetaCache\.size > API_META_MAX_ENTRIES[\s\S]{0,100}apiMetaCache\.delete/)
}

// FE-11
{
  assert.ok(!/let activeDragCleanup/.test(containerNarrow), 'drag cleanup 应绑定到 composable 实例而非模块单例')
  assert.match(containerNarrow, /localDragCleanup/)
  assert.match(bodyOf(containerNarrow, 'onUnmounted('), /localDragCleanup\?\.\(\)/)
}

console.log('Wave 4B frontend race, XSS & listener cleanup guards passed')
