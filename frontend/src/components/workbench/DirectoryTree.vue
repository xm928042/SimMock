<template>
  <div class="dir-tree">
    <div class="dir-tree-toolbar">
      <el-input
        v-model="filterText"
        size="small"
        placeholder="搜索接口或目录"
        clearable
      >
        <template #prefix>
          <el-icon><search /></el-icon>
        </template>
      </el-input>
      <el-button-group>
        <el-tooltip content="新建根目录" placement="bottom">
          <el-button size="small" @click="promptCreateDir(0)">
            <el-icon><folder-add /></el-icon>
          </el-button>
        </el-tooltip>
        <el-tooltip content="在根目录新建接口" placement="bottom">
          <el-button size="small" @click="promptCreateApi(0)">
            <el-icon><plus /></el-icon>
          </el-button>
        </el-tooltip>
        <el-tooltip content="刷新" placement="bottom">
          <el-button size="small" @click="reload">
            <el-icon><refresh /></el-icon>
          </el-button>
        </el-tooltip>
      </el-button-group>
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
      :highlight-current="true"
      draggable
      :allow-drop="allowDrop"
      @node-click="onNodeClick"
      @node-drop="onNodeDrop"
      @node-contextmenu="onContextMenu"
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
          <span class="node-label" :title="data.label">{{ data.label }}</span>
        </span>
      </template>
    </el-tree>

    <ul
      v-if="ctxMenu.visible"
      class="ctx-menu"
      :style="{ left: ctxMenu.x + 'px', top: ctxMenu.y + 'px' }"
      @click.stop
    >
      <li v-if="ctxMenu.node?.kind === 'dir'" @click="menuCreateDir">
        <el-icon><folder-add /></el-icon>新建子目录
      </li>
      <li v-if="ctxMenu.node?.kind === 'dir'" @click="menuCreateApi">
        <el-icon><plus /></el-icon>在此新建接口
      </li>
      <li v-if="ctxMenu.node?.kind === 'api'" @click="menuCloneApi">
        <el-icon><copy-document /></el-icon>克隆接口
      </li>
      <li @click="menuRename">
        <el-icon><edit /></el-icon>重命名
      </li>
      <li class="danger" @click="menuDelete">
        <el-icon><delete /></el-icon>删除
      </li>
    </ul>
  </div>
</template>

<script setup lang="ts">
/**
 * 项目目录 / 接口树。
 * 数据来源 GET /projects/{id}/tree；支持拖拽 + 右键菜单。
 * - 拖拽：目录 → 目录；接口 → 目录；禁止接口当容器；禁止目录拖到自己的子目录。
 */
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import {
  Delete,
  Edit,
  Folder,
  FolderAdd,
  Plus,
  Refresh,
  Search,
} from '@element-plus/icons-vue'
import { CopyDocument } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import { getProjectTree, type TreeDirectory } from '@/api/tree'
import {
  createDirectory,
  deleteDirectory,
  updateDirectory,
} from '@/api/directories'
import {
  batchMoveApis,
  cloneApi,
  createApi,
  deleteApi,
  updateApi,
  type ApiItem,
  type HttpMethod,
} from '@/api/apis'

interface TreeNode {
  key: string
  kind: 'dir' | 'api'
  id: number
  label: string
  parent_id?: number
  directory_id?: number
  method?: HttpMethod
  path?: string
  children?: TreeNode[]
}

const props = defineProps<{
  projectId: number
  selectedApiId?: number | null
}>()

const emit = defineEmits<{ (e: 'select', apiId: number): void }>()

const treeRef = ref<any>(null)
const treeData = ref<TreeNode[]>([])
const loading = ref(false)
const filterText = ref('')

const currentKey = computed(() =>
  props.selectedApiId ? `api-${props.selectedApiId}` : '',
)

watch(filterText, (v) => treeRef.value?.filter(v))

watch(
  () => props.selectedApiId,
  async (id) => {
    if (!id) return
    await nextTick()
    treeRef.value?.setCurrentKey(`api-${id}`)
  },
)

onMounted(reload)

async function reload() {
  loading.value = true
  try {
    const { data } = await getProjectTree(props.projectId)
    treeData.value = [
      ...data.directories.map(dirToNode),
      ...data.root_apis.map(apiToNode),
    ]
  } finally {
    loading.value = false
  }
}

// 把 reload 暴露给父组件：导入/导出完成后 WorkbenchView 需要刷新树
defineExpose({ reload })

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
    label: a.name || a.path,
  }
}

function filterNode(value: string, data: TreeNode) {
  if (!value) return true
  const v = value.toLowerCase()
  return (
    data.label.toLowerCase().includes(v) ||
    (data.path?.toLowerCase().includes(v) ?? false)
  )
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
  if (node) node.expanded = !node.expanded
}

function allowDrop(
  draggingNode: any,
  dropNode: any,
  type: 'prev' | 'inner' | 'next',
) {
  const dragging: TreeNode = draggingNode.data
  const dropping: TreeNode = dropNode.data
  if (type !== 'inner') return false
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

function onContextMenu(event: MouseEvent, data: TreeNode) {
  event.preventDefault()
  ctxMenu.value = { visible: true, x: event.clientX, y: event.clientY, node: data }
  // 点击页面其它位置自动关闭
  window.addEventListener('click', closeCtxMenu, { once: true })
}

function closeCtxMenu() {
  ctxMenu.value.visible = false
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
 * 后端会自动避开 path 冲突（在同 method 下追加 -copy/-copy-2/...），
 * 并把所有 example 一起复制（is_default 强制置 false）。
 * 克隆成功后刷新树并把焦点切到新建出来的接口，让用户直接进入编辑。
 */
async function menuCloneApi() {
  const node = ctxMenu.value.node
  closeCtxMenu()
  if (!node || node.kind !== 'api') return
  try {
    const { data } = await cloneApi(node.id)
    ElMessage.success(`已克隆为 ${data.method} ${data.path}`)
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
    const { value } = await ElMessageBox.prompt('新名称', '重命名', {
      inputValue: node.label,
      inputValidator: (v: string) =>
        (v && v.trim().length > 0) || '名称不能为空',
    })
    if (node.kind === 'dir') {
      await updateDirectory(node.id, { name: value.trim() })
    } else {
      await updateApi(node.id, { name: value.trim() })
    }
    ElMessage.success('已重命名')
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
        ? `删除目录 "${node.label}" 及其下全部内容？`
        : `删除接口 "${node.label}"？`,
      '确认删除',
      { type: 'warning' },
    )
    if (node.kind === 'dir') {
      await deleteDirectory(node.id)
    } else {
      await deleteApi(node.id)
    }
    ElMessage.success('已删除')
    await reload()
  } catch {
    /* 用户取消 */
  }
}

async function promptCreateDir(parentId: number) {
  try {
    const { value } = await ElMessageBox.prompt('目录名称', '新建目录', {
      inputValidator: (v: string) =>
        (v && v.trim().length > 0) || '名称不能为空',
    })
    await createDirectory(props.projectId, {
      name: value.trim(),
      parent_id: parentId,
    })
    ElMessage.success('已创建')
    await reload()
  } catch {
    /* 用户取消 */
  }
}

async function promptCreateApi(directoryId: number) {
  try {
    const path = await ElMessageBox.prompt('路径，例如 /users/{id}', '新建接口', {
      inputValidator: (v: string) =>
        (v && v.trim().startsWith('/')) || "路径必须以 '/' 开头",
    })
    const method = await ElMessageBox.prompt(
      'HTTP 方法（GET / POST / PUT / DELETE 等）',
      '选择方法',
      { inputValue: 'GET' },
    )
    const m = method.value.trim().toUpperCase() as HttpMethod
    const p = path.value.trim()
    // 路径含 {x} 自动选 template；否则 exact
    const match_type = /\{[^/]+\}/.test(p) ? 'template' : 'exact'
    const { data } = await createApi(props.projectId, {
      method: m,
      path: p,
      match_type,
      directory_id: directoryId,
    })
    ElMessage.success('已创建')
    await reload()
    emit('select', data.id)
  } catch {
    /* 用户取消 */
  }
}

async function onNodeDrop(
  draggingNode: any,
  dropNode: any,
  type: 'prev' | 'inner' | 'next',
) {
  const dragging: TreeNode = draggingNode.data
  const target: TreeNode = dropNode.data
  // el-tree 的 allowDrop 已经挡住非法 type；但用户可能用键盘或脚本绕开，
  // 这里再 defensive 拒一次，避免发出错误请求
  if (type !== 'inner' || target.kind !== 'dir') {
    ElMessage.warning('只能把节点拖入目录内部')
    await reload()
    return
  }

  // 把后端报错的 message 透出来：之前一律静默 reload，用户看不到原因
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
    ElMessage.success(`已移动到「${target.label}」`)
    await reload()
  } catch (err: any) {
    // axios 响应错误体一般是 { code, message } 或 { detail: [...] }
    const data = err?.response?.data
    const msg =
      data?.message ||
      (Array.isArray(data?.detail)
        ? data.detail.map((d: any) => d.msg).join('; ')
        : data?.detail) ||
      err?.message ||
      '移动失败'
    ElMessage.error(`移动失败：${msg}`)
    await reload()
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
  gap: 8px;
  padding: 8px 10px;
  border-bottom: 1px solid #f0f0f0;
  background: #fff;
}

.dir-tree-body {
  flex: 1;
  overflow: auto;
  padding: 6px 4px;
}

.tree-node {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  width: 100%;
}

.node-icon {
  color: #e6a23c;
}

.node-label {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.method-tag {
  font-size: 10px;
  font-weight: 700;
  padding: 1px 5px;
  border-radius: 3px;
  color: #fff;
  letter-spacing: 0.5px;
  flex-shrink: 0;
}
.method-get { background: #67c23a; }
.method-post { background: #409eff; }
.method-put { background: #e6a23c; }
.method-delete { background: #f56c6c; }
.method-patch { background: #909399; }
.method-head, .method-options { background: #606266; }

.ctx-menu {
  position: fixed;
  list-style: none;
  margin: 0;
  padding: 4px 0;
  background: #fff;
  border: 1px solid #e4e7ed;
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
  color: #303133;
}

.ctx-menu li:hover {
  background: #f5f7fa;
}

.ctx-menu li.danger {
  color: #f56c6c;
}
</style>
