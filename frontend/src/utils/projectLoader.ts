/**
 * 项目详情「同一次导航内只发一个请求」的共享加载器。
 *
 * 为什么需要：App.vue 的 router-view 以 route.path 为 key，点一次菜单会
 * 整棵重建页面。同一次重建里至少有两个消费者要项目详情：
 * AppShell：侧栏项目卡（名称 / code / 可见性）
 * WorkbenchView / ProjectSettingsView / ProjectDatasourceTab：
 * 页面标题、权限与表单初值
 * 各组件在 setup/onMounted 里各自 getProject → 用户实测每点一次菜单 2 个
 * GET /api/v1/projects/:id（项目设置页曾有 3 个）。
 *
 * 去重按**导航纪元**而不是时间窗：
 * 同一个 route.fullPath 下，先到者发请求，后到者拿结果（无论两者相隔
 * 10ms 还是 3s——Vite 冷启动时页面 chunk 解析可能比后端慢得多，用
 * TTL 会漏）；
 * 每次导航（App.vue 监听 fullPath）纪元 +1，上一页的快照立刻作废，
 * 下一次导航仍拿服务端最新值，不会出现「项目改名了侧栏还是旧名」。
 *
 * 写操作后的刷新必须传 `{ force: true }`（owner 转让、默认数据源变更），
 * 否则会同纪元读到变更前的快照。force 不共享在途请求：它可能早于写操作
 * 发起，不能拿来当写后的结果。
 */
import { getProject, type Project } from '@/api/projects'

let navEpoch = 0
const inflight = new Map<number, Promise<Project>>()
const done = new Map<number, { epoch: number; project: Project }>()
const invEpoch = new Map<number, number>()

/** 路由变化时由 App.vue 调用：让上一页的项目快照失效 */
export function beginProjectNav(): void {
  navEpoch += 1
}

/** AI 变更/删除项目后立即作废共享项目缓存（保证强刷或重入拿到最新值，且阻断失效前在途响应回写）。 */
export function invalidateProjectCache(id: number): void {
  done.delete(id)
  inflight.delete(id)
  invEpoch.set(id, (invEpoch.get(id) ?? 0) + 1)
}

export function loadProjectShared(id: number, opts: { force?: boolean } = {}): Promise<Project> {
  if (!opts.force) {
    const hit = done.get(id)
    if (hit && hit.epoch === navEpoch) return Promise.resolve(hit.project)
    const pending = inflight.get(id)
    if (pending) return pending
  }
  const epochAtCall = navEpoch
  const invAtCall = invEpoch.get(id) ?? 0
  const req = getProject(id)
    .then((res) => {
      if (epochAtCall === navEpoch && (invEpoch.get(id) ?? 0) === invAtCall) {
        done.set(id, { epoch: epochAtCall, project: res.data })
      }
      return res.data
    })
    .finally(() => {
      // 只清理自己：force 刷新会替换表项，别误删新的
      if (inflight.get(id) === req) inflight.delete(id)
    })
  inflight.set(id, req)
  return req
}
