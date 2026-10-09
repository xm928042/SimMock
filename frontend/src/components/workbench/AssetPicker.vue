<!--
  资源选择器（规格 §8）：选中后往响应模板 body 插入 `asset:<id>`。

  ## 为什么它是「省得手打」而不是「必经之路」

  body 始终可见可改 —— 专家可以直接写 `asset:12`。这个弹层只是把
  「去资源库找那张图 → 复制它的 id」这两步省掉。所以它**刻意没有**
  「只允许从列表选」的强约束，也不阻止手工编辑。

  ## 缩略图为什么经 axios 而不是 <img :src>

  `/assets/{id}/raw` 要成员权限，而全站鉴权只有 Bearer 头（`api/client.ts`，
  没有 cookie / withCredentials）。`<img>` 发不了自定义请求头 → 必然 401。
  所以缩略图走 `fetchAssetBlob` + objectURL，与 `utils/assetLibrary.ts` 的
  `cacheThumbBytes` / `thumbLimiter` 同一套（**不引图像库、不在服务端生成缩略图**）。

  ## ⚠️ 关闭弹层必须释放缩略图

  弹层的生命周期比页面短得多（一开一关就是一轮），
  `disposeThumbCache` 不跑就是每开一次泄漏一整页原图（最坏 220MB）。
  这一条是本组件最容易漏的：page 级卸载有 `onUnmounted` 兜着，
  弹层级只能靠 watch 那个 visible。
-->
<template>
  <el-dialog v-model="visible" title="选择资源" width="720px" class="ap-dialog" @open="onOpen">
    <!-- 三个筛选条件一行：名称 / 类型 / 资源ID。窄屏（<900px）下 flex-wrap 换行，
         不会把 ID 框挤出弹窗 —— 那样用户会以为筛选不存在。 -->
    <div class="ap-filters">
      <el-input v-model="keyword" placeholder="搜索资源名" clearable class="ap-search"
                @keyup.enter="search()" @clear="search()" />
      <el-select v-model="kindFilter" class="ap-kind" @change="search()">
        <el-option v-for="o in ASSET_KIND_OPTIONS" :key="o.value" :label="o.label" :value="o.value" />
      </el-select>
      <el-input v-model="assetIdRaw" placeholder="资源 ID" clearable class="ap-id"
                @keyup.enter="search()" @clear="search()" />
    </div>
    <p v-if="idError" class="ap-err" data-testid="ap-id-error">{{ idError }}</p>
    <!-- `row-key="id"` 不是可选项，是**筛选能正确工作的前提**（实测踩出来的）。
         el-table 缺 row-key 时按**数组下标**识别行：`?asset_id=6` 筛出 1 行后
         再筛 `?asset_id=1`，下标 0 的那行被复用成新数据，但 DOM 节点没重建，
         结果停在上一帧 —— 界面上是「筛了没反应」，请求其实每次都发出去了。
         资源库页一直有 row-key="id"，只有这个弹窗漏了。 -->
    <el-table :data="items" v-loading="loading" border height="380"
              row-key="id" @row-click="onPick" highlight-current-row>
      <el-table-column label="" width="56">
        <template #default="{ row }">
          <img v-if="thumbUrlForRow(row.id) && isPreviewableImageMime(row.mime)"
               class="ap-thumb" :src="thumbUrlForRow(row.id)" :alt="row.name" loading="lazy" />
          <el-icon v-else-if="row.kind === 'url'"><LinkIcon /></el-icon>
          <el-icon v-else><Document /></el-icon>
        </template>
      </el-table-column>
      <el-table-column prop="name" label="名称" min-width="160" />
      <!-- 资源 ID：显示可复制的 `asset:<id>` 而不是裸数字 —— 用户要往正文里粘
           就是这一整串。与资源库页同一份实现（AssetRefCell），不各写一份。
           宽度 136 = 10 位 id 整串不截断的理由见 AssetLibraryView 同列注释。 -->
      <el-table-column label="资源 ID" width="136">
        <template #default="{ row }"><AssetRefCell :id="row.id" /></template>
      </el-table-column>
      <el-table-column label="类型" width="110">
        <template #default="{ row }">
          <el-tag size="small" :type="row.kind === 'upload' ? 'success' : 'warning'">
            {{ row.kind === 'upload' ? '本地上传' : '外部链接' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="大小" width="96">
        <template #default="{ row }">
          {{ row.kind === 'url' ? '—' : formatBytes(row.size_bytes) }}
        </template>
      </el-table-column>
      <!-- ref_count 的语义是「**有几份响应模板引用了它**」，不是引用次数 -->
      <el-table-column label="引用" width="76">
        <template #default="{ row }">{{ row.ref_count ?? 0 }}</template>
      </el-table-column>
    </el-table>
    <div class="ap-foot">
      <span class="ap-total">共 {{ total }} 个</span>
      <el-pagination small layout="prev, pager, next" :total="total" :page-size="PAGE_SIZE"
                     :current-page="page" @current-change="goPage" />
    </div>
    <p class="ap-hint">选中后插入 <code>asset:&lt;资源ID&gt;</code> 到响应模板；正文仍可直接编辑</p>
  </el-dialog>
</template>

<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
// ⚠️ `Link` 在 setup 里起别名 LinkIcon，模板里用 `<LinkIcon />` 而不是 `<link />`：
// `link` 是 HTML 原生 **void 标签**，Vue 编译器不把它当组件解析 —— 渲染成空元素，
// 而 `vue-tsc` 与 `vite build` **都不报错**（本项目已踩过这个坑）。
// 这个坑只对**与原生标签同名**的组件名成立，`document` / `picture` 不受影响。
import { Link as LinkIcon, Document } from '@element-plus/icons-vue'
import {
  listAssets,
  fetchAssetBlob,
  formatBytes,
  PAGE_SIZE,
  type Asset,
} from '@/api/assets'
import {
  assetKindParam,
  ASSET_KIND_OPTIONS,
  cacheThumbBytes,
  createThumbCache,
  disposeThumbCache,
  evictThumbs,
  isPreviewableImageMime,
  parseAssetIdFilter,
  thumbLimiter,
  thumbUrlFor,
  THUMB_BYTES_BUDGET as THUMB_BUDGET,
  THUMB_COUNT_MAX,
  type ThumbCache,
} from '@/utils/assetLibrary'
import AssetRefCell from './AssetRefCell.vue'

const visible = defineModel<boolean>({ default: false })
const props = defineProps<{ projectId: number }>()
const emit = defineEmits<{ (e: 'pick', asset: Asset): void }>()

const items = ref<Asset[]>([])
const total = ref(0)
const page = ref(1)
const keyword = ref('')
const loading = ref(false)

/* ---------- 筛选（2026-10-09）---------- */
/** 类型筛选。空串 = 不过滤（不是「什么都不返回」，那会被当成 bug 报上来） */
const kindFilter = ref<'' | 'upload' | 'url'>('')
/** ID 输入框的**原始**字符串：单独存是因为校验要针对用户实际敲的东西 */
const assetIdRaw = ref('')
/** 校验通过、真正发给后端的 id。null = 不过滤 */
const assetIdFilter = ref<number | null>(null)
/** ID 非法时的就地提示；非空时**不发请求** */
const idError = ref('')

/** 缩略图缓存与资源库页共用同一套记账/淘汰逻辑（模块级单例闸门） */
let cache: ThumbCache = createThumbCache()
/** 当前这一页的 id：淘汰时受保护，否则一整页原图会互相挤掉（见 evictThumbs） */
const keepIds = new Set<number>()

/**
 * 读 ID 输入框。
 *
 * 返回 `undefined` 表示「**不要发请求**」—— 非法值就地提示就停。
 * 这是前端那道防线；后端 `asset_id: int = Query(None, ge=1)` 是第二道，
 * 两者互不依赖（前端拦体验，后端拦契约）。
 */
function readIdFilter(): number | null | undefined {
  const res = parseAssetIdFilter(assetIdRaw.value)
  if (!res.ok) {
    idError.value = res.message
    return undefined
  }
  idError.value = ''
  return res.value
}

async function search() {
  const id = readIdFilter()
  if (id === undefined) return
  assetIdFilter.value = id
  page.value = 1
  await load(1)
}

function goPage(p: number) {
  // 翻页也走一遍校验：用户可能先搜成功了、再把 ID 改成非法值然后点下一页。
  // 那时若照发，上一页的结果会带着一个**根本没生效**的筛选条件显示出来。
  const id = readIdFilter()
  if (id === undefined) return
  assetIdFilter.value = id
  load(p)
}

async function load(p: number) {
  if (!props.projectId) return
  loading.value = true
  page.value = p
  try {
    const { data } = await listAssets(props.projectId, {
      page: p,
      keyword: keyword.value,
      kind: assetKindParam(kindFilter.value),
      assetId: assetIdFilter.value,
    })
    items.value = data.items
    total.value = data.total
    keepIds.clear()
    for (const a of data.items) keepIds.add(a.id)
    // 换页后先回收上一页的缩略图，再按需预取本页 —— 否则两页叠加
    // 会超过预算，而预取本来就只需要当前页
    const stale = evictThumbs(cache, { budgetBytes: THUMB_BUDGET, countMax: THUMB_COUNT_MAX })
    for (const gone of stale) URL.revokeObjectURL(gone.url)
    prefetch(data.items)
  } catch {
    items.value = []
    total.value = 0
  } finally {
    loading.value = false
  }
}

function prefetch(list: Asset[]) {
  for (const a of list) {
    if (a.kind !== 'upload') continue                       // URL 型只有地址，没有字节
    if (!isPreviewableImageMime(a.mime)) continue          // 非位图不出缩略图（也不建 URL）
    if (thumbUrlFor(cache, a.id) !== undefined) continue
    void thumbLimiter.run(async () => {
      await cacheThumbBytes(
        cache, a.id,
        // fetchAssetBlob 回的是 AxiosResponse，要的是 .data（Blob）——
        // 直接传它会让 createObjectURL 拿到一个「不是 Blob」的对象
        async () => (await fetchAssetBlob(props.projectId, a.id)).data,
        { createUrl: (b) => URL.createObjectURL(b), revokeUrl: (u) => URL.revokeObjectURL(u) },
        { budgetBytes: THUMB_BUDGET, countMax: THUMB_COUNT_MAX, keepIds },
      )
      // 渲染层读的是普通对象 cache（不是响应式），所以每次预取完都要
      // bump 一下让模板重算 —— 否则新到的那格永远是占位图标。
      // 淘汰也顺带在这里重算：被 revoke 的 URL 必须从已渲染的格里消失。
      bumpThumbTick()
    })
  }
}

/** 缩略图增删的信号量：缓存是普通对象不是响应式，模板要靠它重渲染 */
const thumbTick = ref(0)
function bumpThumbTick() { thumbTick.value += 1 }
function thumbUrlForRow(id: number): string | undefined {
  void thumbTick.value   // 建立依赖：tick 变则重算
  return thumbUrlFor(cache, id)
}

function onPick(row: Asset) {
  emit('pick', row)
  visible.value = false
}

function onOpen() {
  // 每次打开都从第一页重新查 —— 上次的筛选不该悄悄留着。
  // 四个都要重置：漏掉任何一个，用户会看到「上次筛出来的结果」却毫无提示。
  keyword.value = ''
  kindFilter.value = ''
  assetIdRaw.value = ''
  assetIdFilter.value = null
  idError.value = ''
  load(1)
}

// 关掉弹层即释放：否则「一开一关」就是一轮泄漏（一页最坏 220MB）
watch(visible, (v) => {
  if (!v) {
    for (const gone of disposeThumbCache(cache)) URL.revokeObjectURL(gone.url)
    cache = createThumbCache()
  }
})
onBeforeUnmount(() => {
  for (const gone of disposeThumbCache(cache)) URL.revokeObjectURL(gone.url)
})

</script>

<style scoped>
/* 筛选栏：名称输入自适应占满余量，另两个定宽。窄屏换行而不是把 ID 框挤出去。 */
.ap-filters {
  display: flex;
  gap: 8px;
  margin-bottom: 8px;
  flex-wrap: wrap;
  align-items: center;
}
.ap-search { flex: 1 1 220px; min-width: 0; }
.ap-kind { flex: 0 0 118px; }
.ap-id { flex: 0 0 130px; }
/* 错误提示占独立一行，不挤动表格 —— 表格在跳动会让「哪行被筛掉了」更难判断 */
.ap-err {
  margin: 0 0 8px;
  font-size: 12px;
  color: var(--mp-color-danger, #f56c6c);
}
.ap-thumb { width: 32px; height: 32px; object-fit: cover; border-radius: 4px; }
.ap-foot { display: flex; align-items: center; justify-content: space-between; margin-top: 8px; }
.ap-total { font-size: 12px; color: #909399; }
.ap-hint { font-size: 12px; color: #909399; margin: 8px 0 0; }
.ap-hint code { background: #f5f7fa; padding: 0 4px; border-radius: 3px; }
</style>
