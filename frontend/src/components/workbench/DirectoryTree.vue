<template>
  <div class="dir-tree">
    <div class="dir-tree-toolbar">
      <el-input
        v-model="filterText"
        size="small"
        :placeholder="t('workbench.searchPlaceholder')"
        clearable
        @keyup.enter="locateFirstHit"
      >
        <template #prefix>
          <el-icon><search /></el-icon>
        </template>
      </el-input>
      <!--
        工具条精简：「新建目录 / 新建接口」已经移到上方常显按钮区，
        这里只留一个刷新按钮，鼠标接近搜索框时就能顺手点到。
      -->
      <el-tooltip :content="t('common.action.refresh')" placement="bottom">
        <el-button size="small" @click="reload">
          <el-icon><refresh /></el-icon>
        </el-button>
      </el-tooltip>
      <el-tooltip :content="multiSelectMode ? t('common.action.exitMultiSelect') : t('common.action.multiSelect')" placement="bottom" v-if="!readonly">
        <el-button
          size="small"
          :type="multiSelectMode ? 'primary' : 'default'"
          :plain="multiSelectMode"
          @click="toggleMultiSelect"
        >
          <el-icon><operation /></el-icon>
        </el-button>
      </el-tooltip>
      <el-tooltip
        v-if="multiSelectMode"
        :content="allChecked ? t('common.action.unselectAll') : t('common.action.selectAll')"
        placement="bottom"
      >
        <el-button
          size="small"
          :type="allChecked ? 'primary' : 'default'"
          :plain="allChecked"
          @click="toggleSelectAll"
        >
          <el-icon><finished /></el-icon>
        </el-button>
      </el-tooltip>
      <!--
        批量删除：与"全选"保持距离（margin-left:auto 推到最右）+ 文字按钮明示数量，
        避免和全选图标按钮相邻误触；确认走居中模态框而非 popconfirm，
        防止误点后顺手把弹在原地的确认按钮也点了。
      -->
      <span v-if="multiSelectMode && checkedNodes.length > 0" class="dt-del-wrap">
        <el-tooltip :content="t('workbench.deleteSelectedTip', { n: checkedNodes.length })" placement="bottom">
          <el-button size="small" @click="onBatchDeleteAsk">
            <el-icon><delete /></el-icon><span>{{ t('workbench.deleteCount', { n: checkedNodes.length }) }}</span>
          </el-button>
        </el-tooltip>
      </span>
    </div>

    <el-tree
      ref="treeRef"
      v-loading="loading"
      class="dir-tree-body"
      :data="treeData"
      node-key="key"
      :props="{ children: 'children', label: 'label' }"
      :filter-node-method="filterNode"
      :expand-on-click-node="false"
      :current-node-key="currentKey"
      :default-expanded-keys="expandedKeys"
      :highlight-current="true"
      :show-checkbox="multiSelectMode"
      :draggable="!readonly"
      :allow-drop="allowDrop"
      @node-click="onNodeClick"
      @node-drop="onNodeDrop"
      @node-contextmenu="onContextMenu"
      @node-expand="onNodeExpand"
      @node-collapse="onNodeCollapse"
      @check="onCheck"
    >
      <template #default="{ data }">
        <span class="tree-node">
          <el-icon v-if="data.kind === 'dir'" class="node-icon"><folder /></el-icon>
          <span
            v-else
            :class="['method-tag', `method-${(data.method || '').toLowerCase()}`]"
          >
            {{ data.method }}
          </span>
          <span class="node-label" :title="data.label" v-html="labelHtml(data)"></span>
          <!-- 匹配方式 chip：极小尺寸，仅显示 1~2 个汉字
               * exact   → 精确（蓝灰）
               * template→ 参数（橙）
               * contains→ 含  （绿）
               * regex   → 正则（红）
               没有 match_type（目录节点）则不渲染 -->
          <span
            v-if="data.kind === 'api' && data.match_type"
            :class="['match-chip', `match-${data.match_type}`]"
            :title="matchChipTitle(data.match_type)"
          >{{ matchChipText(data.match_type) }}</span>
          <!-- ID 标签：贴在节点右侧，方便查看 -->
          <span class="node-id" :title="`ID: ${data.id}`">{{ data.id }}</span>
        </span>
      </template>
    </el-tree>

    <ul
      v-if="ctxMenu.visible"
      ref="ctxMenuEl"
      class="ctx-menu"
      :style="{ left: ctxMenu.x + 'px', top: ctxMenu.y + 'px' }"
      @click.stop
    >
      <li v-if="ctxMenu.node?.kind === 'dir'" @click="menuCreateDir">
        <el-icon><folder-add /></el-icon>{{ t('workbench.ctxNewDir') }}
      </li>
      <li v-if="ctxMenu.node?.kind === 'dir'" @click="menuCreateApi">
        <el-icon><plus /></el-icon>{{ t('workbench.ctxNewApi') }}
      </li>
      <li v-if="ctxMenu.node?.kind === 'api'" @click="menuCloneApi">
        <el-icon><copy-document /></el-icon>{{ t('workbench.ctxCloneApi') }}
      </li>
      <li @click="menuRename">
        <el-icon><edit /></el-icon>{{ t('workbench.ctxRename') }}
      </li>
      <li class="danger" @click="menuDelete">
        <el-icon><delete /></el-icon>{{ t('workbench.ctxDelete') }}
      </li>
    </ul>

    <!--
      新建接口：路径与名称在同一个对话框里填写，点一次「创建」即提交。
      早先是两次 ElMessageBox.prompt（路径 → 名称），两个框标题/按钮相同，
      用户会以为第一次确认没生效。
    -->
    <el-dialog
      v-model="newApiVisible"
      class="new-api-dialog"
      :title="t('workbench.newApiTitle')"
      width="480px"
      append-to-body
      :close-on-click-modal="false"
      :close-on-press-escape="!newApiSubmitting"
      :show-close="!newApiSubmitting"
      @opened="onNewApiOpened"
    >
      <el-form
        ref="newApiFormRef"
        :model="newApiForm"
        :rules="newApiRules"
        :validate-on-rule-change="false"
        label-position="top"
        @submit.prevent
      >
        <el-form-item :label="t('workbench.pathLabel')" prop="path">
          <el-input
            ref="newApiPathRef"
            v-model="newApiForm.path"
            :placeholder="t('workbench.pathPrompt')"
            @input="onNewApiPathInput"
            @keydown.enter="onNewApiPathEnter"
          />
        </el-form-item>
        <el-form-item :label="t('workbench.apiNamePrompt')" prop="name">
          <el-input
            ref="newApiNameRef"
            v-model="newApiForm.name"
            :placeholder="t('workbench.apiNamePlaceholder')"
            @input="newApiNameTouched = true"
            @keydown.enter="onNewApiNameEnter"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button :disabled="newApiSubmitting" :icon="Close" @click="newApiVisible = false">
          {{ t('common.action.cancel') }}
        </el-button>
        <el-button type="primary" :loading="newApiSubmitting" :icon="Check" @click="submitNewApi">
          {{ t('common.action.create') }}
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
/**
 * 项目目录 / 接口树。
 * 数据来源 GET /projects/{id}/tree；支持拖拽 + 右键菜单。
 * - 拖拽：目录 → 目录；接口 → 目录；禁止接口当容器；禁止目录拖到自己的子目录。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from 'vue'
import {
  Operation,
  Finished,
  Delete,
  Edit,
  Folder,
  FolderAdd,
  Plus,
  Refresh,
  Search,
  Check,
  Close,
} from '@/components/icons'
import { CopyDocument } from '@/components/icons'
import {
  ElMessage,
  ElMessageBox,
  ElNotification,
  type FormInstance,
  type FormRules,
} from 'element-plus'
import { useI18n } from 'vue-i18n'

import { useCtxMenu } from '@/utils/ctxMenu'
import { isCanceledError, specificErrorText } from '@/utils/errorText'
import { escapeHtml } from '@/utils/highlight'
import { getProjectTree, type TreeDirectory } from '@/api/tree'
import {
  createDirectory,
  deleteDirectory,
  updateDirectory,
} from '@/api/directories'
import {
  batchMoveApis,
  batchDelete,
  cloneApi,
  createApi,
  deleteApi,
  reorderTree,
  updateApi,
  type ApiItem,
  type HttpMethod,
} from '@/api/apis'
import { getExample } from '@/api/examples'
import {
  invalidateApiDetailCache,
  invalidatePreviewCacheForApi,
  invalidateProjectApiDetailCache,
  invalidateProjectPreviewCache,
} from '@/utils/apiDetailCache'

interface TreeNode {
  key: string
  kind: 'dir' | 'api'
  id: number
  label: string
  parent_id?: number
  directory_id?: number
  method?: HttpMethod
  path?: string
  /** 接口节点的匹配方式，用于在树节点旁渲染一个紧凑的 chip。
   *  把"是什么匹配方式"放到目录树里，详情页顶部就不用再额外占一行 tag 了。 */
  match_type?: 'exact' | 'template' | 'contains' | 'regex'
  children?: TreeNode[]
}

const { t } = useI18n()

const props = defineProps<{
  projectId: number
  selectedApiId?: number | null
  /** 只读（公开项目访客）：禁拖拽/右键菜单/多选/新建 */
  readonly?: boolean
}>()

const emit = defineEmits<{ (e: 'select', apiId: number): void }>()

const treeRef = ref<any>(null)
const treeData = shallowRef<TreeNode[]>([])
const loading = ref(false)

/* 目录展开态按项目持久化（只记目录 key） */
const expandedKeys = ref<string[]>([])
function expandedKey(): string {
  return `simmock:tree-expanded:${props.projectId || 0}`
}
function loadExpandedKeys() {
  try {
    const raw = localStorage.getItem(expandedKey())
    const arr = raw ? JSON.parse(raw) : []
    expandedKeys.value = Array.isArray(arr) ? arr.filter((k) => typeof k === 'string') : []
  } catch {
    expandedKeys.value = []
  }
}
function saveExpandedKeys() {
  try {
    localStorage.setItem(expandedKey(), JSON.stringify(expandedKeys.value.slice(0, 200)))
  } catch { /* ignore */ }
}
function onNodeExpand(data: TreeNode) {
  if (data?.kind === 'dir') syncExpandedKey(data.key, true)
}
function onNodeCollapse(data: TreeNode) {
  if (data?.kind === 'dir') syncExpandedKey(data.key, false)
}
loadExpandedKeys()
const filterText = ref('')
const multiSelectMode = ref(false)
const checkedNodes = ref<TreeNode[]>([])

/** 扁平化整棵树，用于全选 / 判断是否已全选 */
function flattenNodes(nodes: TreeNode[]): TreeNode[] {
  const out: TreeNode[] = []
  const walk = (list: TreeNode[]) => {
    for (const n of list) {
      out.push(n)
      if (n.children?.length) walk(n.children)
    }
  }
  walk(nodes)
  return out
}

const flatNodes = computed(() => flattenNodes(treeData.value))
const parsedSearch = computed(() =>
  parseSearchTokens((filterText.value || '').toLowerCase().trim()),
)

/** 是否已全选：有节点且勾选数 == 全部可选节点数 */
const allChecked = computed(() => {
  const total = flattenNodes(treeData.value).length
  return total > 0 && checkedNodes.value.length === total
})

/** 切换多选模式；退出时清空已勾选，避免残留 */
function toggleMultiSelect() {
  multiSelectMode.value = !multiSelectMode.value
  if (!multiSelectMode.value) {
    checkedNodes.value = []
    treeRef.value?.setCheckedKeys([])
  }
}

/** 全选 / 取消全选整棵树 */
function toggleSelectAll() {
  if (allChecked.value) {
    treeRef.value?.setCheckedKeys([])
    checkedNodes.value = []
  } else {
    const all = flattenNodes(treeData.value)
    treeRef.value?.setCheckedKeys(all.map(n => n.key))
    checkedNodes.value = all
  }
}

const currentKey = computed(() =>
  props.selectedApiId ? `api-${props.selectedApiId}` : '',
)

/**
 * 树节点 chip 显示文本。
 * 只用 1~2 个汉字保证不撑宽窄边栏；
 * 完整含义通过 title tooltip 暴露。
 */
function matchChipText(kind: string | undefined): string {
  switch (kind) {
    case 'exact': return t('workbench.chipExact')
    case 'template': return t('workbench.chipTemplate')
    case 'contains': return t('workbench.chipContains')
    case 'regex': return t('workbench.chipRegex')
    default: return ''
  }
}
function matchChipTitle(kind: string | undefined): string {
  switch (kind) {
    case 'exact': return t('workbench.tipExact')
    case 'template': return t('workbench.tipTemplate')
    case 'contains': return t('workbench.tipContains')
    case 'regex': return t('workbench.tipRegex')
    default: return ''
  }
}

let stubLookupTimer: ReturnType<typeof setTimeout> | null = null
let stubLookupController: AbortController | null = null
let stubLookupSeq = 0

function cancelPendingStubLookup() {
  stubLookupSeq += 1
  if (stubLookupTimer) {
    clearTimeout(stubLookupTimer)
    stubLookupTimer = null
  }
  stubLookupController?.abort()
  stubLookupController = null
}

onBeforeUnmount(() => {
  cancelPendingStubLookup()
  cancelPendingReload()
})

watch(filterText, (v) => {
  cancelPendingStubLookup()
  const trimmed = v.trim()
  // 检查是否是 stub: 前缀或纯数字（可能是 stub ID）
  const stubIdMatch = trimmed.match(/^(?:stub:)?(\d+)$/i)
  const isExplicitStub = trimmed.toLowerCase().startsWith('stub:')
  const isPureNumber = /^\d+$/.test(trimmed)

  if (stubIdMatch && (isExplicitStub || isPureNumber)) {
    const stubId = parseInt(stubIdMatch[1])
    // 纯数字：文本子串优先——"001" 应先命中 "XXXPDA_001" 这类接口，
    // 避免误跳到 stub 1 对应的接口。只有零文本命中时才走 ID/stub 逻辑。
    if (isPureNumber) {
      const lowered = trimmed.toLowerCase()
      const hasTextMatch = flatNodes.value.some(
        (n) =>
          n.label.toLowerCase().includes(lowered) ||
          (n.kind === 'api' && (n.path?.toLowerCase().includes(lowered) ?? false)),
      )
      if (hasTextMatch) {
        stubSearchApiId.value = null
        treeRef.value?.filter(v)
        return
      }
      const hasApiMatch = flatNodes.value.some(
        (n) => n.kind === 'api' && n.id === stubId
      )
      if (hasApiMatch) {
        stubSearchApiId.value = null
        treeRef.value?.filter(v)
        return
      }
    }
    // 先即时过滤本地树，仅对远程 stub 回退查询做 200ms 防抖与 AbortController 取消
    stubSearchApiId.value = null
    treeRef.value?.filter(v)
    const seq = ++stubLookupSeq
    stubLookupTimer = setTimeout(async () => {
      stubLookupTimer = null
      const ac = new AbortController()
      stubLookupController = ac
      try {
        const { data: example } = await getExample(stubId, { silent: true, signal: ac.signal })
        if (seq !== stubLookupSeq || ac.signal.aborted) return
        const nodeKey = `api-${example.api_id}`
        const apiInTree = flatNodes.value.some(
          (n) => n.kind === 'api' && n.id === example.api_id
        )
        if (apiInTree) {
          stubSearchApiId.value = example.api_id
          await nextTick()
          if (seq !== stubLookupSeq || ac.signal.aborted) return
          let node = treeRef.value?.getNode(nodeKey)
          while (node?.parent) {
            node.parent.expanded = true
            node = node.parent
          }
          treeRef.value?.filter(v)
          await nextTick()
          if (seq !== stubLookupSeq || ac.signal.aborted) return
          node = treeRef.value?.getNode(nodeKey)
          while (node?.parent) {
            node.parent.expanded = true
            node = node.parent
          }
          treeRef.value?.setCurrentKey(nodeKey)
          emit('select', example.api_id)
        } else {
          // Stub 属于其他项目：不跳转，过滤显示无结果
          stubSearchApiId.value = null
          treeRef.value?.filter(v)
        }
      } catch (err: any) {
        if (isCanceledError(err) || ac.signal.aborted || seq !== stubLookupSeq) return
        stubSearchApiId.value = null
        treeRef.value?.filter(v)
      } finally {
        if (stubLookupController === ac) stubLookupController = null
      }
    }, 200)
  } else {
    stubSearchApiId.value = null
    treeRef.value?.filter(v)
  }
})

watch(
  () => props.selectedApiId,
  async (id) => {
    if (!id) return
    await nextTick()
    treeRef.value?.setCurrentKey(`api-${id}`)
  },
)

// 切项目时换展开记忆并重拉树
watch(
  () => props.projectId,
  () => {
    loadExpandedKeys()
    reload()
  },
)

onMounted(reload)

// 请求序号与 AbortController：AI 广播/切项目短时间内触发多次重拉时中止过期 HTTP 请求。
let reloadSequence = 0
let reloadController: AbortController | null = null

function cancelPendingReload() {
  reloadSequence += 1
  reloadController?.abort()
  reloadController = null
}

async function reload() {
  reloadController?.abort()
  const ac = new AbortController()
  reloadController = ac
  const sequence = ++reloadSequence
  loading.value = true
  try {
    const { data } = await getProjectTree(props.projectId, { signal: ac.signal })
    if (sequence !== reloadSequence) return
    if (ac.signal.aborted) return
    treeData.value = [
      ...data.directories.map(dirToNode),
      ...data.root_apis.map(apiToNode),
    ]
  } catch (err: any) {
    if (isCanceledError(err) || ac.signal.aborted || sequence !== reloadSequence) return
    throw err
  } finally {
    if (reloadController === ac) reloadController = null
    if (sequence === reloadSequence) loading.value = false
  }
}

// 把 reload 暴露给父组件：导入/导出完成后 WorkbenchView 需要刷新树
defineExpose({
  reload,
  // 暴露"新建目录 / 新建接口"给父组件调用：WorkbenchView 把这两个动作
  // 提到了顶部常显按钮，避免侧栏工具条信息过密；传 0 表示在根节点下创建
  promptCreateDir,
  promptCreateApi,
})

function dirToNode(d: TreeDirectory): TreeNode {
  return {
    key: `dir-${d.id}`,
    kind: 'dir',
    id: d.id,
    parent_id: d.parent_id,
    label: d.name,
    children: [
      ...d.children.map(dirToNode),
      ...d.apis.map(apiToNode),
    ],
  }
}

function apiToNode(a: ApiItem): TreeNode {
  return {
    key: `api-${a.id}`,
    kind: 'api',
    id: a.id,
    directory_id: a.directory_id,
    method: a.method,
    path: a.path,
    // 把 match_type 透到节点上，模板里渲染 chip
    match_type: a.match_type,
    label: a.name || a.path,
  }
}

// stub ID 搜索时，通过 API 查到对应的 api_id 后缓存，用于 filterNode 过滤
const stubSearchApiId = ref<number | null>(null)

/** 递归检查 node 或其子树中是否包含指定 API ID */
function nodeOrDescendantHasApi(node: TreeNode, apiId: number): boolean {
  if (node.kind === 'api' && node.id === apiId) return true
  if (node.children?.length) {
    return node.children.some(child => nodeOrDescendantHasApi(child, apiId))
  }
  return false
}

function filterNode(value: string, data: TreeNode) {  if (!value) return true
  const v = value.toLowerCase().trim()
  // 带前缀的搜索：api:123 / stub:123
  if (v.startsWith('api:')) {
    const id = v.slice(4).trim()
    if (!id) return data.kind === 'api'
    const apiId = parseInt(id)
    // 让包含目标 API 的父目录也返回 true，否则子树会被隐藏
    return nodeOrDescendantHasApi(data, apiId)
  }
  if (v.startsWith('stub:')) {
    const id = v.slice(5).trim()
    if (!id) return data.kind === 'api'
    if (stubSearchApiId.value !== null) {
      return nodeOrDescendantHasApi(data, stubSearchApiId.value)
    }
    return false
  }
  // 纯数字：先匹配 API ID，如果没有则尝试作为 Stub ID 查找；
  // 同时保留子串兜底，否则 "001" 无法命中 "XXXPDA_001" 这类 path/name。
  if (/^\d+$/.test(v)) {
    const numId = parseInt(v, 10)
    if (data.kind === 'api') {
      if (data.id === numId) return true
      if (stubSearchApiId.value !== null && data.id === stubSearchApiId.value) return true
      return (
        data.label.toLowerCase().includes(v) ||
        (data.path?.toLowerCase().includes(v) ?? false)
      )
    }
    // 目录：自身名命中，或子孙有 ID / stub / 文本命中（否则子树会被整片隐藏）
    if (data.label.toLowerCase().includes(v)) return true
    if (nodeOrDescendantHasApi(data, numId)) return true
    if (
      stubSearchApiId.value !== null &&
      nodeOrDescendantHasApi(data, stubSearchApiId.value)
    ) {
      return true
    }
    return (data.children || []).some((c) => subtreeHasHit(c, '', v))
  }
  // 方法 token（POST / method:POST）+ 文本混合搜索（同一过滤批次只分词一次）
  const { methodTok, text } = value === filterText.value
    ? parsedSearch.value
    : getCachedSearchTokens(v)
  if (data.kind === 'api') {
    if (methodTok && (data.method || '').toUpperCase() !== methodTok) return false
    if (!text) return true
    return (
      data.label.toLowerCase().includes(text) ||
      (data.path?.toLowerCase().includes(text) ?? false)
    )
  }
  // 目录：自身名命中，或子孙有命中接口（否则子树会被整片隐藏）
  const selfHit = !text || data.label.toLowerCase().includes(text)
  if (selfHit && !methodTok) return true
  return (data.children || []).some((c) => subtreeHasHit(c, methodTok, text))
}

/** 子树是否存在命中（目录自身名也算命中，但 method token 限定只看接口） */
function subtreeHasHit(node: TreeNode, methodTok: string, text: string): boolean {
  if (node.kind === 'api') {
    if (methodTok && (node.method || '').toUpperCase() !== methodTok) return false
    if (!text) return true
    return node.label.toLowerCase().includes(text) ||
      (node.path?.toLowerCase().includes(text) ?? false)
  }
  if (!methodTok && (!text || node.label.toLowerCase().includes(text))) return true
  return (node.children || []).some((c) => subtreeHasHit(c, methodTok, text))
}

/* 搜索分词：独立的 method 单词（或 method: 前缀）拆出来，其余拼回文本 */
const HTTP_METHODS = ['GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'HEAD', 'OPTIONS']
function parseSearchTokens(v: string): { methodTok: string; text: string } {
  let methodTok = ''
  const rest: string[] = []
  for (const tok of v.split(/\s+/).filter(Boolean)) {
    const m = tok.match(/^method:(.+)$/i)
    const word = (m ? m[1] : tok).toUpperCase()
    if (HTTP_METHODS.includes(word) && !methodTok) {
      methodTok = word
    } else {
      rest.push(tok.toLowerCase())
    }
  }
  return { methodTok, text: rest.join(' ') }
}

let _filterTokKey = ''
let _filterTokVal: { methodTok: string; text: string } = { methodTok: '', text: '' }
function getCachedSearchTokens(v: string): { methodTok: string; text: string } {
  if (v !== _filterTokKey) {
    _filterTokKey = v
    _filterTokVal = parseSearchTokens(v)
  }
  return _filterTokVal
}

/* 命中片段高亮（转义后包 <b>，防 XSS） */
function highlightText(): string {
  return parsedSearch.value.text
}
function labelHtml(data: TreeNode): string {
  const label = data.label || ''
  const q = highlightText()
  if (!q || data.kind !== 'api') return escapeHtml(label)
  const idx = label.toLowerCase().indexOf(q)
  if (idx < 0) return escapeHtml(label)
  return escapeHtml(label.slice(0, idx)) +
    `<b class="hl">${escapeHtml(label.slice(idx, idx + q.length))}</b>` +
    escapeHtml(label.slice(idx + q.length))
}

/* 回车定位首个命中的接口（展开父链 + 选中） */
function locateFirstHit() {
  const v = (filterText.value || '').toLowerCase().trim()
  if (!v || v.startsWith('api:') || v.startsWith('stub:')) return
  // 纯数字：ID 精确命中优先，否则退化为子串搜索（"001" → "XXXPDA_001"）
  if (/^\d+$/.test(v)) {
    const numId = parseInt(v, 10)
    const flat = flattenNodes(treeData.value)
    const hit =
      flat.find((n) => n.kind === 'api' && n.id === numId) ??
      (stubSearchApiId.value !== null
        ? flat.find((n) => n.kind === 'api' && n.id === stubSearchApiId.value)
        : undefined) ??
      flat.find(
        (n) =>
          n.kind === 'api' &&
          (n.label.toLowerCase().includes(v) ||
            (n.path?.toLowerCase().includes(v) ?? false)),
      )
    if (!hit) return
    const nodeKey = `api-${hit.id}`
    const node = treeRef.value?.getNode(nodeKey)
    let p = node?.parent
    while (p) {
      p.expanded = true
      p = p.parent
    }
    treeRef.value?.setCurrentKey(nodeKey)
    emit('select', hit.id)
    return
  }
  const { methodTok, text } = parseSearchTokens(v)
  const hit = flattenNodes(treeData.value).find(
    (n) => {
      if (n.kind !== 'api') return false
      if (methodTok && (n.method || '').toUpperCase() !== methodTok) return false
      if (!text) return true
      return n.label.toLowerCase().includes(text) ||
        (n.path?.toLowerCase().includes(text) ?? false)
    },
  )
  if (!hit) return
  const nodeKey = `api-${hit.id}`
  const node = treeRef.value?.getNode(nodeKey)
  let p = node?.parent
  while (p) {
    p.expanded = true
    p = p.parent
  }
  treeRef.value?.setCurrentKey(nodeKey)
  emit('select', hit.id)
}

/**
 * 节点点击：
 * - 接口节点：emit('select', id) 触发右侧详情切换
 * - 目录节点：整行作为一个大的展开/收起开关，比只能点小三角更顺手；
 *   依赖 el-tree 暴露的 node.expanded 即可，不需要手工维护 expandedKeys。
 */
function onNodeClick(data: TreeNode, node: any) {
  if (data.kind === 'api') {
    emit('select', data.id)
    return
  }
  if (node) {
    node.expanded = !node.expanded
    // 整行点击是程序化展开，不触发 node-expand 事件，这里手动同步记忆
    syncExpandedKey(data.key, node.expanded)
  }
}

/** 展开记忆同步（事件与程序化两路共用） */
function syncExpandedKey(key: string, expanded: boolean) {
  if (!key) return
  if (expanded) {
    if (!expandedKeys.value.includes(key)) expandedKeys.value.push(key)
  } else {
    expandedKeys.value = expandedKeys.value.filter((k) => k !== key)
  }
  saveExpandedKeys()
}

function allowDrop(
  draggingNode: any,
  dropNode: any,
  type: 'prev' | 'inner' | 'next',
) {
  const dragging: TreeNode = draggingNode.data
  const dropping: TreeNode = dropNode.data
  // prev/next: 允许同级排序（拖到前后）
  if (type === 'prev' || type === 'next') return true
  // inner: 必须拖入目录
  if (dropping.kind !== 'dir') return false
  if (dragging.kind === 'dir' && isDescendant(dragging, dropping)) return false
  return true
}

function isDescendant(parent: TreeNode, candidate: TreeNode): boolean {
  if (!parent.children) return false
  for (const c of parent.children) {
    if (c.key === candidate.key) return true
    if (isDescendant(c, candidate)) return true
  }
  return false
}

// ----------- 右键菜单 -----------
const ctxMenu = ref<{
  visible: boolean
  x: number
  y: number
  node: TreeNode | null
}>({ visible: false, x: 0, y: 0, node: null })

const ctxMenuEl = ref<HTMLElement | null>(null)
const { open: openCtxMenu, close: closeCtxMenu } = useCtxMenu(ctxMenu, ctxMenuEl)

function onContextMenu(event: MouseEvent, data: TreeNode) {
  if (props.readonly) return
  event.preventDefault()
  ctxMenu.value.node = data
  // capture 阶段监听关闭，见 @/utils/ctxMenu
  openCtxMenu(event.clientX, event.clientY)
}

async function menuCreateDir() {
  const node = ctxMenu.value.node
  closeCtxMenu()
  if (!node || node.kind !== 'dir') return
  await promptCreateDir(node.id)
}

async function menuCreateApi() {
  const node = ctxMenu.value.node
  closeCtxMenu()
  if (!node || node.kind !== 'dir') return
  await promptCreateApi(node.id)
}

/**
 * 克隆当前右键命中的接口。
 *
 * 后端会保持 path 不变，在名称后追加（副本）并复制所有 example。
 * 克隆成功后刷新树并把焦点切到新建出来的接口，让用户直接进入编辑。
 */
async function menuCloneApi() {
  const node = ctxMenu.value.node
  closeCtxMenu()
  if (!node || node.kind !== 'api') return
  try {
    const { data } = await cloneApi(node.id)
    ElMessage.success(t('workbench.clonedAs', { name: data.name || `${data.method} ${data.path}` }))
    await reload()
    emit('select', data.id)
  } catch {
    /* axios 拦截器已弹错误提示 */
  }
}

async function menuRename() {
  const node = ctxMenu.value.node
  closeCtxMenu()
  if (!node) return
  try {
    const { value } = await ElMessageBox.prompt(t('workbench.renamePrompt'), t('workbench.renameTitle'), {
      inputValue: node.label,
      inputValidator: (v: string) =>
        (v && v.trim().length > 0) || t('workbench.nameEmpty'),
    })
    if (node.kind === 'dir') {
      await updateDirectory(node.id, { name: value.trim() })
    } else {
      await updateApi(node.id, { name: value.trim() })
      invalidateApiDetailCache(node.id)
      invalidatePreviewCacheForApi(node.id)
    }
    ElMessage.success(t('workbench.renamed'))
    await reload()
  } catch {
    /* 用户取消 */
  }
}

async function menuDelete() {
  const node = ctxMenu.value.node
  closeCtxMenu()
  if (!node) return
  try {
    await ElMessageBox.confirm(
      node.kind === 'dir'
        ? t('workbench.deleteDirConfirm', { name: node.label })
        : t('workbench.deleteApiConfirm', { name: node.label }),
      t('workbench.deleteTitle'),
      { type: 'warning' },
    )
    if (node.kind === 'dir') {
      await deleteDirectory(node.id)
      invalidateProjectApiDetailCache(props.projectId)
      invalidateProjectPreviewCache(props.projectId)
    } else {
      await deleteApi(node.id)
      invalidateApiDetailCache(node.id)
      invalidatePreviewCacheForApi(node.id)
    }
    ElNotification.success({
      title: t('workbench.deletedTitle'),
      message: t('workbench.deletedMsg'),
      duration: 6000,
    })
    await reload()
  } catch {
    /* 用户取消 */
  }
}

async function promptCreateDir(parentId: number) {
  if (props.readonly) return
  try {
    const { value } = await ElMessageBox.prompt(t('workbench.dirNamePrompt'), t('workbench.newDirTitle'), {
      inputValidator: (v: string) =>
        (v && v.trim().length > 0) || t('workbench.nameEmpty'),
    })
    await createDirectory(props.projectId, {
      name: value.trim(),
      parent_id: parentId,
    })
    ElMessage.success(t('workbench.created'))
    await reload()
  } catch {
    /* 用户取消 */
  }
}

/* 新建接口对话框 ---- */
const newApiVisible = ref(false)
const newApiSubmitting = ref(false)
const newApiDirectoryId = ref(0)
const newApiNameTouched = ref(false)
/** 每次打开对话框自增：旧提交的 reload 结束后不要拽走已重开的用户。 */
const newApiOpenSeq = ref(0)
const newApiPathRef = ref<{ focus: () => void } | null>(null)
const newApiNameRef = ref<{ focus: () => void } | null>(null)
const newApiFormRef = ref<FormInstance>()
const newApiForm = reactive({ path: '', name: '' })
const newApiRules = computed<FormRules>(() => ({
  path: [
    {
      validator: (_rule: unknown, value: string, callback: (error?: string | Error) => void) => {
        if ((value || '').trim().length > 0) callback()
        else callback(new Error(t('workbench.pathRequired')))
      },
      trigger: 'blur',
    },
  ],
  name: [
    {
      validator: (_rule: unknown, value: string, callback: (error?: string | Error) => void) => {
        const v = (value || '').trim()
        if (v.length >= 1 && v.length <= 64) callback()
        else callback(new Error(t('workbench.nameLengthRule')))
      },
      trigger: 'blur',
    },
  ],
}))

function promptCreateApi(directoryId: number) {
  if (props.readonly) return
  newApiOpenSeq.value++
  newApiDirectoryId.value = directoryId
  newApiForm.path = ''
  newApiForm.name = ''
  newApiNameTouched.value = false
  newApiVisible.value = true
}

function onNewApiOpened() {
  newApiFormRef.value?.clearValidate()
  newApiPathRef.value?.focus()
}

/** 名称默认跟随路径（先 trim、去掉开头的一个或多个 /）；用户手动改过名称后停止联动。 */
function onNewApiPathInput(value: string) {
  if (!newApiNameTouched.value) newApiForm.name = value.trim().replace(/^\/+/, '')
}

function focusNewApiName() {
  newApiNameRef.value?.focus()
}

/** 输入法组合态的回车（选候选词）不能触发跳转/提交。 */
function isComposingEnter(e: KeyboardEvent) {
  return e.isComposing || e.keyCode === 229
}

function onNewApiPathEnter(e: KeyboardEvent) {
  if (isComposingEnter(e)) return
  focusNewApiName()
}

function onNewApiNameEnter(e: KeyboardEvent) {
  if (isComposingEnter(e)) return
  submitNewApi()
}

async function submitNewApi() {
  if (newApiSubmitting.value) return
  // 先同步置位，防止双击/连按 Enter 在 validate 的 await 窗口里重复提交
  newApiSubmitting.value = true
  const seq = newApiOpenSeq.value
  let p = ''
  try {
    await newApiFormRef.value?.validate()
    p = newApiForm.path.trim()
  } catch {
    newApiSubmitting.value = false
    return
  }
  // 新建接口默认 HTTP 方法为 GET，用户可在右侧详情页修改
  // 路径含 {x} 自动选 template；否则 exact
  const match_type = /\{[^/]+\}/.test(p) ? 'template' : 'exact'
  let createdId: number | null = null
  try {
    const { data } = await createApi(props.projectId, {
      method: 'GET',
      path: p,
      match_type,
      directory_id: newApiDirectoryId.value,
      name: newApiForm.name.trim(),
    })
    createdId = data.id
  } catch {
    // 创建失败：保持弹窗；错误提示由 axios 拦截器负责
    newApiSubmitting.value = false
    return
  }
  // 请求一结束就释放锁：reload 慢时用户重开弹窗不能被旧提交卡住
  newApiSubmitting.value = false
  ElMessage.success(t('workbench.created'))
  newApiVisible.value = false
  await reload()
  // 期间重开 / 再次提交则不再把用户拽回上一个接口
  if (createdId !== null && seq === newApiOpenSeq.value) emit('select', createdId)
}

async function onNodeDrop(
  draggingNode: any,
  dropNode: any,
  type: 'prev' | 'inner' | 'next',
) {
  const dragging: TreeNode = draggingNode.data
  const target: TreeNode = dropNode.data
  // prev/next: 拖拽排序
  if (type !== 'inner') {
    try {
      const parentNode = dropNode.parent
      const siblings = parentNode?.childNodes || []
      const parentId = parentNode?.data?.kind === 'dir' ? parentNode.data.id : 0
      const items = siblings.map((n: any, idx: number) => ({
        type: n.data.kind === 'dir' ? 'dir' : 'api',
        id: n.data.id,
        sort_order: idx,
        parent_id: parentId,
      }))
      await reorderTree(props.projectId, { items })
      ElMessage.success(t('workbench.sorted'))
    } catch {
      ElMessage.error(t('workbench.sortFailed'))
    }
    await reload()
    return
  }

  // inner: 必须拖入目录
  if (target.kind !== 'dir') {
    ElMessage.warning(t('workbench.dropIntoDirOnly'))
    await reload()
    return
  }

  // （比如同名冲突、循环引用、目录被删等）。这里捕获 axios 错误体，
  // 显示精确文案而不是默认的"请求失败"。
  try {
    if (dragging.kind === 'dir') {
      await updateDirectory(dragging.id, { parent_id: target.id }, { silent: true })
    } else {
      await batchMoveApis(
        props.projectId,
        { api_ids: [dragging.id], target_directory_id: target.id },
        { silent: true },
      )
    }
    ElMessage.success(t('workbench.movedTo', { name: target.label }))
    await reload()
  } catch (err: any) {
    // axios 响应错误体一般是 { code, message } 或 { detail: [...] }
    const data = err?.response?.data
    // ⚠️ 走真源：`data.message` 是中文原文，
    // `err.message` 是 axios 引擎英文。英文界面原来会显示「英文句式 + 中文片段」。
    const msg =
      specificErrorText(err) ||
      (Array.isArray(data?.detail)
        ? data.detail.map((d: any) => d.msg).join('; ')
        : data?.detail) ||
      t('workbench.moveFailed')
    ElMessage.error(t('workbench.moveFailedDetail', { message: msg }))
    await reload()
  }
}
/** 多选：勾选节点时收集 checkedNodes */
function onCheck(_node: any, checkedInfo: any) {
  checkedNodes.value = (checkedInfo.checkedNodes || []).filter(
    (n: any) => n && n.kind,
  )
}

/** 批量删除选中的节点：先经居中模态二次确认（含目录连带删除警告） */
async function onBatchDeleteAsk() {
  const total = checkedNodes.value.length
  if (!total) return
  const dirCount = checkedNodes.value.filter((n) => n.kind === 'dir').length
  try {
    await ElMessageBox.confirm(
      t('workbench.batchDeleteConfirm', {
        n: total,
        dirHint: dirCount ? t('workbench.batchDeleteDirHint', { n: dirCount }) : '',
      }),
      t('workbench.batchDeleteTitle'),
      { type: 'warning', confirmButtonText: t('workbench.batchDeleteButton'), cancelButtonText: t('common.action.cancel') },
    )
  } catch {
    return /* 用户取消 */
  }
  await onBatchDelete()
}

/** 批量删除选中的节点 */
async function onBatchDelete() {
  const apiIds = checkedNodes.value.filter(n => n.kind === 'api').map(n => n.id)
  const dirIds = checkedNodes.value.filter(n => n.kind === 'dir').map(n => n.id)
  if (!apiIds.length && !dirIds.length) return
  try {
    await batchDelete(props.projectId, {
      api_ids: apiIds,
      directory_ids: dirIds,
    })
    if (dirIds.length > 0) {
      invalidateProjectApiDetailCache(props.projectId)
      invalidateProjectPreviewCache(props.projectId)
    } else {
      for (const aid of apiIds) {
        invalidateApiDetailCache(aid)
        invalidatePreviewCacheForApi(aid)
      }
    }
    ElMessage.success(t('workbench.deletedNodes', { n: apiIds.length + dirIds.length }))
    checkedNodes.value = []
    multiSelectMode.value = false
    await reload()
  } catch {
    /* axios 拦截器处理错误 */
  }
}
</script>

<style scoped>
.dir-tree {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.dir-tree-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border-bottom: 1px solid var(--mp-color-border-light);
  background: var(--mp-color-bg-card);
}
/* 让 el-input 撑满剩余空间，刷新按钮固定宽度 */
.dir-tree-toolbar > .el-input { flex: 1; min-width: 0; }
/* 批量删除推到工具条最右，与全选按钮拉开距离防误触 */
.dt-del-wrap { margin-left: auto; display: inline-flex; flex: none; }

.dir-tree-body {
  flex: 1;
  overflow: auto;
  padding: 6px 4px;
}

/*
 * 空态（暂无数据 / 搜索无结果）垂直居中：
 * el-tree 默认 .el-tree__empty-block 只有 60px 高，文字 absolut 居中在
 * 这 60px 里，整棵树很高时文字就贴在顶部（或因 height:100% 解析异常
 * 被挤到底部）。这里强制空块撑满剩余高度并用 flex 居中，文字改回
 * 静态定位，避免 absolute 相对错位。
 */
.dir-tree-body :deep(.el-tree__empty-block) {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 280px;
  height: calc(100% - 12px);
}
.dir-tree-body :deep(.el-tree__empty-text) {
  position: static;
  transform: none;
}

/*
 * 选中行与侧边栏菜单（.nav-item.active）、响应模板列表（.sl-item.active）
 * 同一口径：bg-soft 底 + 左侧 2px 内嵌条 + 主文字色。
 * EP 自带的 highlight-current 只是一层 --el-color-primary-light-9 的透明色：
 * 深色主题下实测 rgba(143,179,217,0.12)，几乎看不见。
 * 圆角只给 4px：树行高 26px，左右仍保持满宽，避免选中块被缩成小药丸。
 */
.dir-tree-body :deep(.el-tree-node.is-current > .el-tree-node__content) {
  background: var(--mp-color-bg-soft);
  color: var(--mp-color-text-primary);
  box-shadow: inset 2px 0 0 var(--mp-color-text-primary);
  border-radius: var(--mp-radius-sm);
}
/* EP 的 hover 规则命中同一元素时会把选中底盖掉，显式钉住选中态。 */
.dir-tree-body :deep(.el-tree-node.is-current > .el-tree-node__content:hover) {
  background: var(--mp-color-bg-soft);
}

.tree-node {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  width: 100%;
}

.node-icon {
  color: var(--mp-chip-template);
}

.node-label {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* 搜索命中高亮 */
.node-label .hl {
  background: #fef3c7;
  color: #b45309;
  border-radius: 2px;
  padding: 0 1px;
}

/* HTTP 方法标签。字号 11px：10px 是检测器 undersized-ui-text 报的那一档，
   侧栏节点行本来就窄，方法名（DELETE/OPTIONS）读不出就等于这个标签白画了。 */
.method-tag {
  font-size: 11px;
  font-weight: 700;
  padding: 1px 5px;
  border-radius: 3px;
  color: #fff;
  letter-spacing: 0.5px;
  flex-shrink: 0;
}
.method-get { background: var(--mp-chip-get-solid); }
.method-post { background: var(--mp-chip-post-solid); }
.method-put { background: var(--mp-chip-put-solid); }
.method-delete { background: var(--mp-chip-delete-solid); }
.method-patch { background: var(--mp-chip-patch-solid); }
.method-head, .method-options { background: var(--mp-chip-head-solid); }

/* 匹配方式 chip：极简方形小标，紧贴节点 label 右侧
   * 字号 11px（10px 在内网笔记本屏上读不出），padding 极小，避免在窄侧栏里撑宽
   * 配色与详情页顶部 tag 同源，但取 theme.css 的 --mp-chip-* 档位：
   白字压 EP 默认饱和色只有 2.2~3.1:1，这里全部 ≥4.5:1（见 page-style.test.mts） */
.match-chip {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  min-width: 14px;
  height: 14px;
  padding: 0 4px;
  margin-left: 4px;
  border-radius: 3px;
  font-size: 11px;
  line-height: 14px;
  color: #fff;
  font-weight: 600;
}
.match-exact    { background: var(--mp-chip-exact-solid); }
.match-template { background: var(--mp-chip-template-solid); }
.match-contains { background: var(--mp-chip-contains-solid); }
.match-regex    { background: var(--mp-chip-regex-solid); }

/* ID 标签：贴在节点右侧，方便查看 */
.node-id {
  flex-shrink: 0;
  font-size: 11px;
  font-weight: 600;
  color: var(--mp-on-soft-info);
  background: var(--mp-color-primary-soft);
  border: 1px solid var(--mp-color-primary-soft);
  padding: 0 5px;
  border-radius: 3px;
  line-height: 16px;
  white-space: nowrap;
}

.ctx-menu {
  position: fixed;
  list-style: none;
  margin: 0;
  padding: 4px 0;
  background: var(--mp-color-bg-card);
  border: 1px solid var(--mp-color-border);
  border-radius: 4px;
  box-shadow: 0 4px 12px rgba(0, 0, 0, 0.12);
  z-index: 9999;
  min-width: 140px;
}

.ctx-menu li {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  cursor: pointer;
  font-size: 13px;
  color: var(--mp-color-text-primary);
}

.ctx-menu li:hover {
  background: var(--mp-color-bg-soft);
}

.ctx-menu li.danger {
  color: var(--mp-chip-delete);
}
</style>
