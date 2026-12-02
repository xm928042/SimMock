/**
 * 404 占位页（src/views/NotFoundView.vue）。
 *
 * 单独一个命名空间而不是塞进 common：这个页面是路由兜底，任何命名空间都
 * 说得通，而它只有 4 条文案。选 notFound 是为了 grep「404 相关文案」时
 * 一次命中，不必先猜它在哪个业务命名空间里。
 */
export default {
  code: '404',
  title: '页面不存在',
  back: '返回上一页',
  home: '返回项目列表',
}
