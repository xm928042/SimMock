<!--
  资源库页（规格 §8）：上传一次、多处引用。

  口径（别在没读规格的情况下改）：
  - **不生成服务端缩略图**。`<img>` 直接吃资源原字节 + CSS 缩放，
    服务端不做任何图像处理，前端也不引图像库。
  - **预览必须走 `fetchAssetBlob()`**，不能用 `rawUrl()` 直接喂 `<img>` ——
    预览端点要成员权限，而 `<img>` 发不了 Authorization 头（Bearer-only 鉴权）。
    详见 `@/api/assets` 的模块头注释。
  - **配额条按原始字节展示**，并明写「实际入库约 ×1.33」：库里存的是 base64，
    体积比原始字节大 1.33 倍，不说清楚用户会以为配额算错了。
  - **超限只提示不删**：管理员把配额调小后，已有资源照常可用，只是新上传被拦。
  - 本页**不显示「引用数」**：字段尚未实现，等引用侧落地再加。
-->
<template>
  <div class="al-page">
    <header class="al-head">
      <div class="al-title-row">
        <span class="al-title">资源库</span>
        <span class="al-hint">上传一次，响应模板多处引用</span>
      </div>
      <div class="al-actions">
        <el-upload
          v-if="canEdit"
          multiple
          :show-file-list="false"
          :before-upload="onPick"
          :http-request="noop"
        >
          <el-button size="small" type="primary" :loading="uploading">
            <el-icon><upload /></el-icon><span>上传文件</span>
          </el-button>
        </el-upload>
        <el-button v-if="canEdit" size="small" @click="openUrlDialog">
          <el-icon><Link /></el-icon><span>添加外部链接</span>
        </el-button>
        <el-button size="small" :loading="loading" @click="reload()">
          <el-icon><refresh /></el-icon><span>刷新</span>
        </el-button>
      </div>
    </header>

    <!-- 配额：超限变红告警。管理员调小配额后不自动删已有资源，只提示 -->
    <el-alert
      v-if="overQuota"
      type="error"
      show-icon
      :closable="false"
      :title="quotaText"
      description="管理员已把配额调小。已有资源照常可用（不会自动删），但新上传会被拦。请先清理。"
      class="al-quota"
    />
    <p v-else class="al-quota-hint">
      {{ quotaText }}
      <span class="al-quota-note">（按原始字节计，实际入库约 ×1.33）</span>
    </p>

    <el-input
      v-model="keyword"
      placeholder="搜索资源名"
      clearable
      class="al-search"
      @keyup.enter="reload(1)"
      @clear="reload(1)"
    >
      <template #prefix><el-icon><search /></el-icon></template>
    </el-input>

    <el-table :data="rows" v-loading="loading" size="small" border row-key="id">
      <el-table-column label="预览" width="72" align="center">
        <template #default="{ row }">
          <!-- 图片：原字节 + CSS 缩放，不生成服务端缩略图。
               刻意不加 loading="lazy"：字节在 prefetchThumbs 里就已进缓存，
               lazy 拦不到任何网络请求，只给人虚假的安全感。真正的懒加载
               由 prefetchThumbs 的并发上限 + 字节预算承担。 -->
          <img
            v-if="thumbOf(row)"
            class="al-thumb"
            :src="thumbOf(row)"
            :alt="row.name"
            @error="onThumbError(row)"
          />
          <!-- 外部链接：给个能看目标地址的出口，否则用户无从确认自己填了什么 -->
          <a
            v-else-if="row.kind === 'url' && row.url"
            class="al-external"
            :href="row.url"
            target="_blank"
            rel="noopener noreferrer"
            :title="row.url"
          >
            <el-icon :size="20"><Link /></el-icon>
          </a>
          <el-icon v-else class="al-icon"><document /></el-icon>
        </template>
      </el-table-column>
      <el-table-column prop="name" label="名称" min-width="160" show-overflow-tooltip />
      <el-table-column label="类型" width="110">
        <template #default="{ row }">
          <el-tag size="small" :type="row.kind === 'upload' ? 'success' : 'warning'">
            {{ row.kind === 'upload' ? '本地上传' : '外部链接' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="mime" label="MIME" width="150" show-overflow-tooltip />
      <el-table-column label="大小" width="96" align="right">
        <template #default="{ row }">
          {{ row.kind === 'url' ? '—' : formatBytes(row.size_bytes) }}
        </template>
      </el-table-column>
      <el-table-column label="尺寸" width="96" align="right">
        <template #default="{ row }">
          {{ row.width && row.height ? `${row.width}×${row.height}` : '—' }}
        </template>
      </el-table-column>
      <el-table-column label="展示" width="86">
        <template #default="{ row }">
          <el-tag size="small" :type="row.delivery === 'inline' ? 'primary' : 'info'">
            {{ row.delivery === 'inline' ? '内联' : '下载' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="200" fixed="right" align="center">
        <template #default="{ row }">
          <div v-if="canEdit" class="al-ops">
            <el-button link size="small" type="primary" @click="onRename(row)">重命名</el-button>
            <el-button link size="small" @click="onToggleDelivery(row)">
              {{ row.delivery === 'inline' ? '改为下载' : '改为内联' }}
            </el-button>
            <el-button link size="small" type="danger" @click="onDelete(row)">删除</el-button>
          </div>
          <span v-else class="al-empty">只读</span>
        </template>
      </el-table-column>
    </el-table>

    <el-pagination
      class="al-page-bar"
      layout="prev, pager, next, total"
      :total="total"
      :page-size="PAGE_SIZE"
      :current-page="page"
      @current-change="reload"
    />

    <el-dialog
      v-model="urlDialog"
      title="添加外部链接"
      width="520px"
      :close-on-click-modal="false"
      @closed="resetUrlForm"
    >
      <el-form ref="urlFormRef" :model="urlForm" :rules="urlRules" label-width="64px" size="small">
        <el-form-item label="名称" prop="name">
          <el-input v-model="urlForm.name" placeholder="字母/数字/下划线/连字符/中文" maxlength="100" />
        </el-form-item>
        <el-form-item label="网址" prop="url">
          <el-input v-model="urlForm.url" placeholder="https://example.com/a.png" maxlength="2048" />
        </el-form-item>
      </el-form>
      <el-alert
        type="info"
        :closable="false"
        show-icon
        title="外部链接不会被平台抓取"
        description="响应时直接 302 跳转到该地址。外部站点挂了，这个资源也会失效；浏览器可能因对方 CORS 而无法直接预览。"
      />
      <template #footer>
        <el-button size="small" @click="urlDialog = false">取消</el-button>
        <el-button size="small" type="primary" :loading="urlSaving" @click="onCreateUrl">创建</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, inject, onBeforeUnmount, onMounted, ref, watch, type Ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox, type FormInstance, type FormRules } from 'element-plus'
import { Document, Link, Refresh, Search, Upload } from '@element-plus/icons-vue'
import {
  MAX_PAGE,
  PAGE_SIZE,
  createUrlAsset,
  deleteAsset,
  fetchAssetBlob,
  formatBytes,
  listAssets,
  updateAsset,
  uploadAssets,
  type Asset,
} from '@/api/assets'
import { confirmAction } from '@/utils/confirm'

const route = useRoute()

/** 项目 id 挂在父路由上；切项目时同一组件会复用，所以要跟着 route 走 */
const projectId = computed(() => Number(route.params.id) || 0)

/** 写权限沿用工作台注入：viewer 与公开访客只读；后端写接口另有 403 兜底 */
const canEdit = inject<Ref<boolean>>('canEditProject', ref(true))

const rows = ref<Asset[]>([])
const total = ref(0)
const usedBytes = ref(0)
const quotaBytes = ref(0)
const loading = ref(false)
const page = ref(1)
const keyword = ref('')

const quotaText = computed(
  () => `已用 ${formatBytes(usedBytes.value)} / 上限 ${formatBytes(quotaBytes.value)}`,
)
/** 超限判定放在页面而不是后端：后端只给两个数字，「超没超」由前端比 */
const overQuota = computed(() => quotaBytes.value > 0 && usedBytes.value > quotaBytes.value)

/* ---------- 缩略图 ----------
 * 预览端点要成员权限（Bearer 头），<img src> 发不了这个头，所以先经 axios
 * 取字节再转 objectURL。**按 asset.id 缓存**：后端只有 PUT 能改资源，而它
 * 只改 name/delivery，字节不可变 —— 所以同一 id 的 blob 可以一直复用，
 * 翻页/重命名不必重新拉。objectURL 在组件卸载时统一 revoke。
 */
const thumbs = ref<Record<number, string>>({})
const thumbBroken = ref<Record<number, boolean>>({})
const thumbPending = new Set<number>()
/** objectURL → 字节数。Map 保插入序，淘汰时丢最老的。 */
const createdUrls = new Map<string, number>()
let thumbBytesTotal = 0
/**
 * 缓存上限**按字节累计**，条数上限只做兜底。
 *
 * 为什么不按条数：单文件上限硬顶 11MB（`asset_max_file_mb`），按条数算
 * 120 × 11MB ≈ **1.3GB 常驻**，且一页就是 20 张原图 —— 量纲选错就成了
 * 「慢慢涨到 OOM」。字节才是这批数据的真实成本。
 *
 * 32MB ≈ 3 张满尺寸图，或几十张小图，够一屏翻页不重复拉，又不吃内存。
 */
const THUMB_BYTES_BUDGET = 32 * 1024 * 1024
/** 兜底：小图海量场景下条数也会涨，给一个硬顶。 */
const THUMB_COUNT_MAX = 200
/**
 * 缩略图并发上限。原先 `Promise.all(items.map(loadThumb))` 会并发预取整页
 * 20 张**完整原图**，一轮就把几十 MB 拉进堆。降到 4。
 */
const THUMB_CONCURRENCY = 4

function evictThumbsIfNeeded() {
  // 只在被新条目挤出来时才淘汰；条数/字节任一超限都触发
  while (
    createdUrls.size > THUMB_COUNT_MAX ||
    thumbBytesTotal > THUMB_BYTES_BUDGET
  ) {
    const oldest = createdUrls.entries().next()
    if (oldest.done) break
    releaseThumbUrl(oldest.value[0])
  }
}

/** 回收一个 objectURL 并从 thumbs 里摘掉。幂等。 */
function releaseThumbUrl(url: string) {
  const size = createdUrls.get(url)
  if (size === undefined) return
  createdUrls.delete(url)
  thumbBytesTotal -= size
  for (const [id, u] of Object.entries(thumbs.value)) {
    if (u === url) {
      const next = { ...thumbs.value }
      delete next[id as unknown as number]
      thumbs.value = next
    }
  }
}

function thumbOf(row: Asset): string {
  if (!row.mime.startsWith('image/')) return ''
  if (thumbBroken.value[row.id]) return ''
  return thumbs.value[row.id] ?? ''
}

async function loadThumb(row: Asset) {
  if (!row.mime.startsWith('image/')) return
  if (thumbs.value[row.id] !== undefined || thumbPending.has(row.id)) return
  thumbPending.add(row.id)
  try {
    const { data } = await fetchAssetBlob(projectId.value, row.id)
    // createObjectURL 只吃 Blob：拿到别的东西（代理换了响应类型、mock 返回
    // 字符串）会直接抛，那一次 catch 兜不住 —— 抛在 createObjectURL 里就
    // 变成 unhandledrejection，缩略图永远不出来。所以先判类型。
    if (!(data instanceof Blob)) throw new TypeError('预览响应不是 Blob')
    const url = URL.createObjectURL(data)
    createdUrls.set(url, data.size)
    thumbBytesTotal += data.size
    thumbs.value = { ...thumbs.value, [row.id]: url }
    evictThumbsIfNeeded()
  } catch {
    // 预览失败（403/404/字节损坏）不弹 toast：缩略图是装饰，一页 20 张图
    // 逐张弹提示等于把页面糊满。退回文件图标即可。
    thumbBroken.value = { ...thumbBroken.value, [row.id]: true }
  } finally {
    thumbPending.delete(row.id)
  }
}

/** <img> 解码失败（脏数据被后端降级成 octet-stream 等）→ 退回文件图标 */
function onThumbError(row: Asset) {
  const url = thumbs.value[row.id]
  if (url) {
    URL.revokeObjectURL(url)
    releaseThumbUrl(url)
  }
  thumbBroken.value = { ...thumbBroken.value, [row.id]: true }
}

function revokeAllThumbs() {
  for (const url of createdUrls.keys()) URL.revokeObjectURL(url)
  createdUrls.clear()
  thumbBytesTotal = 0
  thumbs.value = {}
  thumbBroken.value = {}
}

onBeforeUnmount(revokeAllThumbs)

/**
 * 并发受限地预取整页缩略图。
 *
 * 原先是 `Promise.all(items.map(loadThumb))` —— 并发无上限，一页 20 张
 * **完整原图**同时进堆，一轮几十 MB。降到 THUMB_CONCURRENCY 个 worker。
 */
async function prefetchThumbs(items: Asset[]) {
  const queue = items.filter((r) => r.mime.startsWith('image/'))
  let cursor = 0
  const worker = async () => {
    while (cursor < queue.length) {
      const row = queue[cursor]
      cursor += 1
      await loadThumb(row)
    }
  }
  const workers = Math.min(THUMB_CONCURRENCY, queue.length)
  await Promise.all(Array.from({ length: workers }, () => worker()))
}

/* ---------- 列表 ---------- */
async function reload(p = 1) {
  if (!projectId.value) return
  // 后端 page 上界 1_000_000，越界是 422 不是空集，所以前端自己钳住
  let target = Math.min(Math.max(1, Math.floor(p)), MAX_PAGE)
  loading.value = true
  try {
    let { data } = await listAssets(projectId.value, target, keyword.value)
    // 删掉本页最后一条后回退一页重取，别把用户晾在空白页上。
    // 只回退一级：列表在重取期间不会变得更空，一级足够，且不给请求放大留口子。
    if (data.items.length === 0 && target > 1) {
      target -= 1
      ;({ data } = await listAssets(projectId.value, target, keyword.value))
    }
    page.value = target
    rows.value = data.items
    total.value = data.total
    usedBytes.value = data.used_bytes
    quotaBytes.value = data.quota_bytes
    void prefetchThumbs(data.items)
  } catch {
    // 拦截器已提示；列表保持上一帧，不清空成「假空态」
  } finally {
    loading.value = false
  }
}

/* ---------- 上传 ---------- */
const uploading = ref(false)
const queue: File[] = []

/** el-upload 的 http-request 置空：真正提交走 uploadAssets，便于自己控错误与文案 */
function noop() {
  /* 见上方注释 */
}

/**
 * `:before-upload` 自行提交，**一次一个**。
 * 一次传一整批时，超限/超大小的错误文案说不清是哪个文件，拒了用户也不知道
 * 该换哪个；逐个传则只需拒绝这一个。
 * 批量条数由后端 check_batch_size 兜底，这里不重复实现。
 *
 * 逐个串行（而不是并发）：既让按钮 loading 态有意义，也避免一次拖 20 个文件
 * 同时打满连接数。
 */
function onPick(file: File) {
  queue.push(file)
  void drainQueue()
  return false
}

/** 从 axios 错误里取后端文案；取不到就退回通用说法，绝不把 [object Object] 抛给用户 */
function errorTextOf(e: unknown, fallback: string): string {
  const data = (e as { response?: { data?: { message?: string } } })?.response?.data
  return typeof data?.message === 'string' && data.message ? data.message : fallback
}

async function drainQueue() {
  if (uploading.value) return
  uploading.value = true
  let ok = 0
  const failures: { file: string; reason: string }[] = []
  try {
    while (queue.length) {
      const f = queue.shift() as File
      try {
        // silent：页面自己组装文案（要带上是哪个文件），不让拦截器逐条 toast
        await uploadAssets(projectId.value, [f], undefined, true)
        ok += 1
      } catch (e) {
        failures.push({
          file: f.name,
          reason: errorTextOf(e, '上传失败，请稍后再试'),
        })
      }
    }
  } finally {
    uploading.value = false
  }
  if (ok > 0) await reload(1)
  reportUploadResult(ok, failures)
}

/**
 * 汇总成**一条**消息。
 *
 * 两个坑：
 * - 失败时不能用 success（绿色）报「成功 3 个，失败 2 个」，那是在报喜。
 *   有失败就走 warning，全成功才走 success。
 * - 逐文件 toast 会把屏幕糊满（20 个文件全失败 = 20 个弹窗），所以只报一次，
 *   最多点名 3 个文件，其余折叠成「另有 N 个」。
 */
function reportUploadResult(ok: number, failures: { file: string; reason: string }[]) {
  if (failures.length === 0) {
    if (ok > 0) ElMessage.success(`已上传 ${ok} 个文件`)
    return
  }
  const shown = failures
    .slice(0, 3)
    .map((x) => `${x.file}（${x.reason}）`)
    .join('；')
  const rest = failures.length > 3 ? `；另有 ${failures.length - 3} 个失败` : ''
  const prefix = ok > 0 ? `成功 ${ok} 个，` : ''
  ElMessage.warning(`${prefix}${failures.length} 个上传失败：${shown}${rest}`)
}

/* ---------- 外部链接 ---------- */
const urlDialog = ref(false)
const urlSaving = ref(false)
const urlFormRef = ref<FormInstance>()
const urlForm = ref({ name: '', url: '' })
const urlRules: FormRules = {
  name: [
    { required: true, message: '请输入名称', trigger: 'blur' },
    // 同 onRename：与后端 `_NAME_RE` 对齐，别让用户靠一次 400 去 learn 规则
    {
      pattern: /^[A-Za-z0-9_\u4e00-\u9fa5-]{1,100}$/,
      message: '只能含字母/数字/下划线/连字符/中文，1~100 字符',
      trigger: 'blur',
    },
  ],
  url: [
    { required: true, message: '请输入网址', trigger: 'blur' },
    // i flag 不可省：后端 `_URL_RE` 带 re.IGNORECASE，`HTTPS://x.com` 后端收，
    // 这里漏了 i 就会假拒用户一个后端认可的地址。
    {
      pattern: /^https?:\/\/\S+$/i,
      message: '网址需以 http:// 或 https:// 开头',
      trigger: 'blur',
    },
  ],
}

function openUrlDialog() {
  urlDialog.value = true
}
function resetUrlForm() {
  urlForm.value = { name: '', url: '' }
  urlFormRef.value?.clearValidate()
}

async function onCreateUrl() {
  if (!urlFormRef.value) return
  const valid = await urlFormRef.value.validate().catch(() => false)
  if (!valid) return
  urlSaving.value = true
  try {
    await createUrlAsset(projectId.value, {
      name: urlForm.value.name,
      url: urlForm.value.url,
    })
    ElMessage.success('已创建')
    urlDialog.value = false
    await reload(1)
  } catch {
    // 拦截器已提示（含「网址不能含中文或特殊字符」等后端文案）
  } finally {
    urlSaving.value = false
  }
}

/* ---------- 行操作 ---------- */
async function onRename(row: Asset) {
  let value: string
  try {
    const r = await ElMessageBox.prompt('新名称', '重命名', {
      inputValue: row.name,
      // 与后端 `_NAME_RE`（asset_store.py:23）逐字对齐：字母/数字/下划线/连字符/中文，
      // 1~100 字符。注意该正则**没有**「字母开头」约束，别擅自收紧成那样。
      // 不在前端先卡一道的话，用户要靠一次 400 才 learn 到命名规则。
      inputPattern: /^[A-Za-z0-9_\u4e00-\u9fa5-]{1,100}$/,
      inputErrorMessage: '只能含字母/数字/下划线/连字符/中文，1~100 字符',
      confirmButtonText: '保存',
      cancelButtonText: '取消',
    })
    value = r.value
  } catch {
    return // 用户取消
  }
  try {
    await updateAsset(projectId.value, row.id, { name: value })
    ElMessage.success('已重命名')
    await reload(page.value)
  } catch {
    // 拦截器已提示
  }
}

async function onToggleDelivery(row: Asset) {
  const next = row.delivery === 'inline' ? 'attachment' : 'inline'
  try {
    await updateAsset(projectId.value, row.id, { delivery: next })
    await reload(page.value)
  } catch {
    // 拦截器已提示（非图片资源改内联会被 400 拒）
  }
}

async function onDelete(row: Asset) {
  if (!(await confirmAction(`删除资源「${row.name}」？`, '删除确认'))) return
  try {
    await deleteAsset(projectId.value, row.id)
    ElMessage.success('已删除')
    // 缩略图缓存按 id 存，删掉后顺手回收它的 objectURL
    const url = thumbs.value[row.id]
    if (url) {
      URL.revokeObjectURL(url)
      releaseThumbUrl(url)
    }
    if (thumbs.value[row.id] !== undefined) {
      const nextThumbs = { ...thumbs.value }
      delete nextThumbs[row.id]
      thumbs.value = nextThumbs
    }
    if (thumbBroken.value[row.id] !== undefined) {
      const nextBroken = { ...thumbBroken.value }
      delete nextBroken[row.id]
      thumbBroken.value = nextBroken
    }
    await reload(page.value)
  } catch {
    // 拦截器原样呈现后端文案：被引用时 400 且逐个点名引用位置，不在此处复述
  }
}

/* ---------- 生命周期 ---------- */
onMounted(() => reload(1))
watch(projectId, () => {
  // 切项目：缩略图缓存按 asset.id 存，换项目后同一 id 指向别的资源。
  // 注意这只清掉**已到手的**缓存；在途的 fetchAssetBlob 没有被取消，
  // 它们回来后仍会按自己的 id 进缓存（受字节预算约束，不会无界增长）。
  revokeAllThumbs()
  page.value = 1
  void reload(1)
})
</script>

<style scoped>
.al-page {
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.al-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}
.al-title-row {
  display: flex;
  align-items: baseline;
  gap: 10px;
  min-width: 0;
}
.al-title {
  font-size: 16px;
  font-weight: 700;
  color: var(--mp-color-text-primary);
}
.al-hint {
  font-size: 12px;
  color: var(--mp-color-text-placeholder);
}
.al-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}
.al-actions :deep(.el-upload) {
  display: inline-flex;
}

/* 配额：常态一行小字，超限换成 el-alert */
.al-quota {
  margin-bottom: 12px;
}
.al-quota-hint {
  margin: 0 0 12px;
  font-size: 12px;
  color: var(--mp-color-text-secondary);
}
/* ×1.33 是 base64 入库的膨胀系数，必须跟着配额一起出现，否则用户以为算错了 */
.al-quota-note {
  color: var(--mp-color-text-placeholder);
}

.al-search {
  max-width: 320px;
  margin-bottom: 12px;
}

/* 缩略图：原字节 + CSS 缩放，服务端不生成任何缩略图 */
.al-thumb {
  width: 48px;
  height: 48px;
  object-fit: cover;
  border-radius: var(--mp-radius-md);
  border: 1px solid var(--mp-color-border-light);
  background: var(--mp-color-bg-soft);
  display: block;
}
.al-icon {
  font-size: 20px;
  color: var(--mp-color-text-placeholder);
  vertical-align: middle;
}
.al-external {
  color: var(--mp-color-primary);
  font-size: 20px;
  display: inline-flex;
  vertical-align: middle;
}

.al-ops {
  display: flex;
  align-items: center;
  justify-content: center;
}
.al-empty {
  font-size: 12px;
  color: var(--mp-color-text-placeholder);
}

.al-page-bar {
  margin-top: 12px;
  justify-content: flex-end;
}
</style>
