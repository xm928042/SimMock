import { nextTick, onBeforeUnmount } from 'vue'

/**
 * 自定义右键菜单的通用开关逻辑。
 *
 * 背景：之前各菜单用 `window.addEventListener('click', close, { once: true })`
 * （冒泡阶段）实现"点击别处自动关闭"。但 el-tree 节点内部、以及所有带
 * `@click.stop` 的元素都会截断冒泡，导致"右键模板弹菜单后，左键点接口树
 * 菜单关不掉"（反过来也一样：树菜单弹着时点树节点也关不掉）。
 *
 * 这里改用捕获阶段监听（`stopPropagation` 拦不住捕获阶段），并对"菜单自身
 * 内部的点击"放行——由菜单项自己的 handler 负责关闭，否则 `v-if` 会先把
 * 菜单卸载掉，导致 `li` 的 `click` 事件丢失。
 *
 * 附带行为：别处再点右键 / 按 Escape / 滚动 / 窗口 resize 失焦 / 贴边自动
 * 回拉防溢出；组件卸载时自动解绑。
 */
export interface CtxMenuState {
  visible: boolean
  x: number
  y: number
}

/** 离可视区边缘的最小距离 */
const EDGE = 8

export function useCtxMenu<S extends CtxMenuState>(
  state: { value: S },
  menuEl: { readonly value: HTMLElement | null | undefined },
) {
  let armed = false

  function disarm() {
    if (!armed) return
    armed = false
    window.removeEventListener('click', onClickCapture, true)
    window.removeEventListener('contextmenu', onCtxCapture, true)
    window.removeEventListener('keydown', onKeydown)
    window.removeEventListener('resize', close)
    window.removeEventListener('scroll', close, true)
    window.removeEventListener('blur', close)
  }

  /**
   * 捕获阶段收点击：能收到被 `@click.stop` / el-tree 内部截断的点击。
   * 点在菜单自己身上则放行，由菜单项 handler 显式 close。
   */
  function onClickCapture(e: MouseEvent) {
    const el = menuEl.value
    if (el && e.target instanceof Node && el.contains(e.target)) return
    close()
  }

  /** 别处再点右键：先关当前菜单；新菜单随后在冒泡阶段打开，不冲突 */
  function onCtxCapture() {
    close()
  }

  function onKeydown(e: KeyboardEvent) {
    if (e.key === 'Escape') close()
  }

  function arm() {
    if (armed) return
    armed = true
    window.addEventListener('click', onClickCapture, true)
    window.addEventListener('contextmenu', onCtxCapture, true)
    window.addEventListener('keydown', onKeydown)
    window.addEventListener('resize', close)
    // scroll 不冒泡，但捕获阶段可以收到所有后代滚动
    window.addEventListener('scroll', close, true)
    window.addEventListener('blur', close)
  }

  /** 打开：调用方先把 payload（如 node / stub）填好再调 */
  function open(clientX: number, clientY: number) {
    state.value.visible = true
    state.value.x = clientX
    state.value.y = clientY
    arm()
    // 等菜单挂载后按实际尺寸回拉，防止贴边时溢出可视区
    nextTick(() => {
      const el = menuEl.value
      if (!el || !state.value.visible) return
      const w = el.offsetWidth
      const h = el.offsetHeight
      if (w > 0) state.value.x = Math.max(EDGE, Math.min(state.value.x, window.innerWidth - w - EDGE))
      if (h > 0) state.value.y = Math.max(EDGE, Math.min(state.value.y, window.innerHeight - h - EDGE))
    })
  }

  function close() {
    disarm()
    state.value.visible = false
  }

  onBeforeUnmount(disarm)

  return { open, close }
}
