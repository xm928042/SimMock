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
  - 「引用」列显示**引用它的响应模板数**（不是引用次数：同一份模板里写多次
    `asset:12` 只计 1）。字段由后端 `AssetListItem.ref_count` 每次聚合查询返回，
    `api/assets.ts` 有对应类型；无引用给 0。删除保护也靠同一列的语义 ——
    引用数 0 不等于一定删得掉（绕过 ORM 的写库会让派生列失准，见手册 §7.13）。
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
      <!--
        资源 ID：**显示的就是引用串 `asset:<id>`，不是裸数字**。
        用户往响应模板「资源」格式正文里要粘的就是这一串（后端严格口径见
        `services/asset_refs.py::_STRICT_RE`）；只给个 `12` 他还得自己拼语法，
        等于没解决问题——这正是「资源库里没展示 id，不知道用什么 id」那条反馈。

        点一下复制走，成功给 toast 说清复制的是哪一串（页面上不止一个资源）。
        **刻意不进 `canEdit` 的 gate**：`canEdit` 只管「操作」列的增删改，
        而只读用户（viewer / 公开项目访客）同样要在响应模板里引用资源。

        宽度 136：实测等宽 12px 下每字符 7.23px，格内可用 136 - 左右各 8px 边距 = 120px。
        用 124 的话可用只剩 108px，放不下 10 位 id（后端列宽是 INT，理论上界 10 位）；
        136 能把 `asset:9999999999` 整串放下不截断。给固定 width 而不是 min-width，
        是为了让「名称」继续吃掉剩余余量（窄屏布局见 8a01a3f）。
      -->
      <el-table-column label="资源 ID" width="136">
        <template #default="{ row }">
          <button type="button" class="al-ref" :title="REF_HINT" @click="onCopyRef(row)">
            {{ `asset:${row.id}` }}
          </button>
        </template>
      </el-table-column>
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
      <!--
        引用数：与 AssetPicker.vue 的那一列同源同语义（`ref_count`，
        后端每次列表查询按当前页 id 聚合一次，非 N+1）。
        语义是「**有几份响应模板引用了它**」，不是引用次数 —— 同一份模板里
        写多次 `asset:12` 只计 1。`?? 0` 是为了单条创建/改名响应
        （`AssetRead` 没有这个字段）被塞进 rows 时不显示空白。
        注意 0 **不等于一定删得掉**：绕过 ORM 的写库会让派生列失准，
        真正的删除保护口径见手册 §7.13。
      -->
      <el-table-column label="引用" width="76" align="right">
        <template #default="{ row }">{{ row.ref_count ?? 0 }}</template>
      </el-table-column>
      <!-- 「展示」档位改名（2026-10-09 用户提议并确认）：内联 → 预览、下载 → 下载。
           ⚠️ 只改**展示词**，DB 里的值仍是 inline / attachment：
           `mock.py:1129` 按 `asset_row.delivery == "attachment"` 决定要不要下发
           `Content-Disposition: attachment`（浏览器直接弹下载框），
           改值等于改行为、要配迁移，没有理由动。

           为什么改：「内联」这个词把「数据放哪儿」说成了「内容类型」，
           于是「图片也算资源吧」这种误解必然发生。而这一档真实的含义是
           **响应怎么交付** —— 预览 = 直接把这张图显示出来；
           下载 = 带下载头、浏览器自己弹框（不需要用户先点一下）。 -->
      <el-table-column label="展示" width="86">
        <template #default="{ row }">
          <el-tag size="small" :type="row.delivery === 'inline' ? 'primary' : 'info'">
            {{ row.delivery === 'inline' ? '预览' : '下载' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="200" fixed="right" align="center">
        <template #default="{ row }">
          <div v-if="canEdit" class="al-ops">
            <el-button link size="small" type="primary" @click="onRename(row)">重命名</el-button>
            <el-button link size="small" @click="onToggleDelivery(row)">
              {{ row.delivery === 'inline' ? '改为下载' : '改为预览' }}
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
import { copyToClipboard } from '@/utils/clipboard'
import { detailToUserText } from '@/utils/errorText'
import {
  THUMB_BYTES_BUDGET,
  THUMB_COUNT_MAX,
  cacheThumbBytes,
  createThumbCache,
  disposeThumbCache,
  errorTextOf,
  releaseThumb,
  reportUploadResult,
  thumbLimiter,
  thumbUrlFor,
  type UploadFailure,
} from '@/utils/assetLibrary'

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
/**
 * 缓存本体与预算都在 `utils/assetLibrary.ts`（纯函数、可被既有测试运行器 import）。
 * 本组件只负责调用 + 拿返回值去 revoke。
 *
 * 预算与淘汰策略**不要**在这里改数字或改策略：那里有测试钉住
 * 「当页条目不被驱逐」「累计字节与条目一致」「卸载后不再登记」等性质，
 * 改这边等于绕过测试。
 */
const cache = createThumbCache()

/** 当前页的 id 集合。淘汰时受保护 —— 否则同页先到的缩略图会互相挤掉。 */
let currentIds = new Set<number>()

function thumbOf(row: Asset): string {
  if (!row.mime.startsWith('image/')) return ''
  if (thumbBroken.value[row.id]) return ''
  return thumbUrlFor(cache, row.id) ?? ''
}

/** 淘汰并把回收的 url 同步出 thumbs（渲染用的映射）。 */
function syncThumbsFromCache(): void {
  const next: Record<number, string> = {}
  for (const entry of cache.entries.values()) next[entry.id] = entry.url
  thumbs.value = next
}

function releaseThumbUrl(url: string): void {
  const gone = releaseThumb(cache, url)
  if (gone === undefined) return
  URL.revokeObjectURL(gone.url)
  syncThumbsFromCache()
}

async function loadThumb(row: Asset) {
  if (!row.mime.startsWith('image/')) return
  if (thumbPending.has(row.id)) return
  thumbPending.add(row.id)
  try {
    const out = await cacheThumbBytes(
      cache,
      row.id,
      async () => {
        const { data } = await fetchAssetBlob(projectId.value, row.id)
        return data
      },
      // 注入而非直接用 URL.*：整段流程（含卸载后的就地 revoke）因此可被
      // node 下既有测试运行器覆盖 —— 上一版它待在 .vue 里，复审实测三个
      // 相关变异全部 ESCAPED。
      { createUrl: (b) => URL.createObjectURL(b), revokeUrl: (u) => URL.revokeObjectURL(u) },
      {
        budgetBytes: THUMB_BYTES_BUDGET,
        countMax: THUMB_COUNT_MAX,
        keepIds: currentIds, // 当页受保护：装不下时宁可短暂超出也不驱逐
      },
    )
    if (out.status === 'cached' || out.evicted > 0) syncThumbsFromCache()
    if (out.status === 'failed') {
      // 预览失败（403/404/字节损坏）不弹 toast：缩略图是装饰，一页 20 张图
      // 逐张弹提示等于把页面糊满。退回文件图标即可。
      thumbBroken.value = { ...thumbBroken.value, [row.id]: true }
    }
  } finally {
    thumbPending.delete(row.id)
  }
}

/** <img> 解码失败（脏数据被后端降级成 octet-stream 等）→ 退回文件图标 */
function onThumbError(row: Asset) {
  const url = thumbUrlFor(cache, row.id)
  if (url !== undefined) releaseThumbUrl(url)
  thumbBroken.value = { ...thumbBroken.value, [row.id]: true }
}

function revokeAllThumbs() {
  // disposeThumbCache 置 disposed 位并返回全部条目：在途请求回来时 putThumb
  // 会拒绝登记（就地 revoke），闸门队列里剩余任务也不再发请求。
  for (const entry of disposeThumbCache(cache)) URL.revokeObjectURL(entry.url)
  thumbs.value = {}
  thumbBroken.value = {}
}

onBeforeUnmount(revokeAllThumbs)

/**
 * 并发受限地预取整页缩略图。
 *
 * `thumbLimiter` 是 `utils/assetLibrary.ts` 的**模块级单例**（不在本组件里造），
 * 所以重叠调用的总并发也被限住 —— 每次调用各开一个池的话，连点分页 N 次
 * 就是 N × THUMB_CONCURRENCY 个 worker 同时在飞（复审 Important-2）。
 *
 * 用 `allSettled` 而非 `all`：一个条目失败不该让整批的其余结果被丢弃。
 */
async function prefetchThumbs(items: Asset[]) {
  const rows = items.filter((r) => r.mime.startsWith('image/'))
  await Promise.allSettled(rows.map((row) => thumbLimiter.run(() => loadThumb(row))))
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
    // 换页后当页保护集合随之更新：上一页的内容这才变成可驱逐对象
    currentIds = new Set(data.items.map((r) => r.id))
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
 * ⚠️ 但**「点名」只对部分文案成立**，别一概而论：
 * - 超单文件大小 → 后端文案已含净化后的文件名（页面不再前置，否则文案重复）
 * - 撞名（唯一索引）→ 「资源名已存在，请换一个名字」，不含文件名 → 页面前置
 * - 超项目配额 → 「项目资源已用 X MB / 上限 Y MB，请先清理」，不含文件名 → 页面前置
 *
 * 谁该负责点名由 `shouldPrefixFileName()` 判断，逻辑与测试都在
 * `utils/assetLibrary.ts`。
 *
 * 逐个串行（而不是并发）：既让按钮 loading 态有意义，也避免一次拖 20 个文件
 * 同时打满连接数。
 */
function onPick(file: File) {
  queue.push(file)
  void drainQueue()
  return false
}

/**
 * 逐个上传，一次一个。
 *
 * 用 `silent: true` 交出 toast 所有权：页面要组装**带文件名**的文案（后端撞名
 * 与超配额两类文案都不含文件名），逐条 toast 会把屏幕糊满。
 */
async function drainQueue() {
  if (uploading.value) return
  uploading.value = true
  let ok = 0
  const failures: UploadFailure[] = []
  try {
    while (queue.length) {
      const f = queue.shift() as File
      try {
        await uploadAssets(projectId.value, [f], undefined, true)
        ok += 1
      } catch (e) {
        failures.push({
          file: f.name,
          reason: errorTextOf(e, '上传失败，请稍后再试', detailToUserText),
        })
      }
    }
  } finally {
    uploading.value = false
  }
  if (ok > 0) await reload(1)
  const result = reportUploadResult(ok, failures)
  if (result.level === 'success') ElMessage.success(result.text)
  else if (result.level === 'warning') ElMessage.warning(result.text)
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

/* ---------- 引用串复制 ---------- */
/** 「资源 ID」列每格的 title：光显示 `asset:12` 说不清往哪儿粘，得说清去处 */
const REF_HINT = '填进响应模板「资源」格式正文的引用串（asset:<资源ID>），点一下复制'

/**
 * 复制资源引用串。
 *
 * **只读态也给复制**：viewer / 公开项目访客看不到「操作」列，却照样要在响应模板里
 * 引用资源，所以这一列不能进 `canEdit` 的 gate。
 *
 * 拼法 `asset:` + id 与模板里显示的那一串逐字相同，两处各写一次是刻意的：
 * 那边管「看得见」、这边管「粘得走」，`scripts/asset-library.test.mts` 第 11 组
 * 分别钉住两处，光钉一处等于没钉住「显示的和复制的是同一个串」。
 */
async function onCopyRef(row: Asset) {
  const ref = `asset:${row.id}`
  try {
    await copyToClipboard(ref)
    ElMessage.success(`资源引用 ${ref} 已复制`)
  } catch {
    // 非安全上下文/旧浏览器下 copyToClipboard 会抛；不提示等于点了没反应
    ElMessage.error('复制失败，请手动复制')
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
    const url = thumbUrlFor(cache, row.id)
    if (url !== undefined) releaseThumbUrl(url)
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

/* 引用串：等宽显示（它是一段代码，不是一串数字）+ 原生 button 的边框/背景全抹掉。
   仓里没有全局等宽类（`.mono` 是 ProjectListView 的 scoped），所以按各组件既有
   口径就地写一条（与 TemplateEditor/MatchCondRow 等同一份 font-family）。 */
.al-ref {
  padding: 0;
  border: none;
  background: none;
  cursor: pointer;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  line-height: 1.4;
  color: var(--mp-color-primary);
}
.al-ref:hover {
  text-decoration: underline;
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
