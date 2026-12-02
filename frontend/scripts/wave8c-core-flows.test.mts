import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const srcRoot = resolve(import.meta.dirname, '../src')
const readSrc = (rel: string) => readFileSync(resolve(srcRoot, rel), 'utf8')

// 1. LogListView: filtered clear uses buildFilterOnlyParams (with hitStatus -> matched_only / unmatched_only),
//    onReset resets matched_rule / unmatched_only / matched_only, and clearing guards re-entry.
{
  const logView = readSrc('views/LogListView.vue')
  const logApi = readSrc('api/logs.ts')
  assert.match(logApi, /matched_only\?:\s*boolean/)
  assert.match(logView, /buildFilterOnlyParams\(\)/)
  assert.match(logView, /const filterParams = buildFilterOnlyParams\(\)[\s\S]*clearLogs\(projectId\.value,\s*filterParams\)/)
  assert.match(logView, /else if \(hitStatus\.value === 'matched'\)\s*\{\s*out\.matched_only = true\s*\}/)
  assert.match(logView, /matched_rule:\s*undefined/)
  assert.match(logView, /unmatched_only:\s*undefined/)
  assert.match(logView, /matched_only:\s*undefined/)
  assert.match(logView, /const clearing = ref\(false\)/)
  assert.doesNotMatch(logView, /function normalize\(/)
}

// 2. 401 / logout leave guards bypass dirty-check deadlock in ApiDetailView & ExampleEditor
{
  const apiDetail = readSrc('views/ApiDetailView.vue')
  const exampleEditor = readSrc('components/workbench/ExampleEditor.vue')
  assert.match(apiDetail, /import\s*\{\s*loadStoredToken\s*\}\s*from\s*'@\/api\/client'/)
  assert.match(apiDetail, /function onPageBeforeUnload\([^)]*\)\s*\{\s*if\s*\(!loadStoredToken\(\)\)\s*return/)
  assert.match(apiDetail, /async function confirmDiscardIfDirty\(\)[^{]*\{\s*if\s*\(!loadStoredToken\(\)\)\s*return true/)
  assert.match(apiDetail, /onBeforeRouteLeave\(async \([^)]*\)\s*=>\s*\{\s*if\s*\(!loadStoredToken\(\)\)\s*\{\s*next\(true\)[\s;]*return[\s;]*\}/)
  assert.match(exampleEditor, /loadStoredToken\s*\}\s*from\s*'@\/api\/client'/)
  assert.match(exampleEditor, /function onBeforeUnload\([^)]*\)\s*\{\s*if\s*\(!loadStoredToken\(\)\)\s*return/)
}

// 3. TaskStepCard: unmount polling guard, cross-task continueTask guard, and approve/continue re-entry lock
{
  const card = readSrc('components/assistant/TaskStepCard.vue')
  assert.match(card, /let unmounted = false/)
  assert.match(card, /let continueRunSeq = 0/)
  assert.match(card, /let approveActionSeq = 0/)
  assert.match(card, /let batchApproveSeq = 0/)
  assert.match(card, /const approvingStepKey = ref<string \| null>\(null\)/)
  assert.match(card, /const continuingTask = ref\(false\)/)
  assert.match(card, /onUnmounted\(\(\)\s*=>\s*\{[\s\S]{0,80}unmounted = true/)
  assert.match(card, /function syncPolling\(\):\s*void\s*\{\s*if\s*\(unmounted\)/)
  assert.match(card, /async function applyTask\(next:\s*V2Task\)[^{]*\{\s*if\s*\(unmounted/)
  assert.match(card, /if\s*\(unmounted \|\| runSeq !== continueRunSeq \|\| \(task\.value != null && task\.value\.id !== start\.id\)\)\s*break/)
}

// 4. ProjectSettingsView: independent basic/advanced savedBasic merge & fallback_upstream sync
{
  const projSettings = readSrc('views/ProjectSettingsView.vue')
  assert.match(projSettings, /savedBasic\.value\s*=\s*\{\s*\.\.\.savedBasic\.value,\s*\.\.\.submittedBasic\s*,?\s*\}/)
  assert.match(projSettings, /if\s*\(!submittedFallbackEnabled\)\s*\{\s*form\.fallback_upstream = null/)
  assert.match(projSettings, /savedBasic\.value\s*=\s*\{\s*\.\.\.savedBasic\.value,\s*\.\.\.submittedAdvanced\s*,?\s*\}/)
}

// 5. SystemSettingsView: monotonic DS grant/search sequence guards
{
  const sysSettings = readSrc('views/SystemSettingsView.vue')
  assert.match(sysSettings, /let dsGrantSeq = 0/)
  assert.match(sysSettings, /let dsSearchSeq = 0/)
  assert.match(sysSettings, /seq !== dsGrantSeq \|\| grantTargetId\.value !== targetId \|\| !grantVisible\.value/)
  assert.match(sysSettings, /seq !== dsSearchSeq \|\| grantTargetId\.value !== targetId \|\| !grantVisible\.value/)
}

// 6. ApiDetailView: match_type rollback on cancel & pre-request snapshot freeze
{
  const apiDetail = readSrc('views/ApiDetailView.vue')
  assert.match(apiDetail, /form\.match_type = prevMatchType\.value as any/)
  assert.match(apiDetail, /const submittedBasicSnapshot = JSON\.stringify\(form\)\s*await updateApi\(apiId\.value,\s*form\)\s*savedBasicSnapshot = submittedBasicSnapshot/)
}

// 7. router.ts & WorkbenchView.vue
{
  const router = readSrc('router.ts')
  const workbench = readSrc('views/WorkbenchView.vue')
  assert.match(router, /if\s*\(!auth\.user\?\.is_admin && router\.currentRoute\.value\.meta\.requiresAdmin\)/)
  assert.match(workbench, /if\s*\(!parsed \|\| typeof parsed !== 'object' \|\| Array\.isArray\(parsed\)\)/)
}

console.log('wave8c-core-flows OK: all 7 guards verified')
