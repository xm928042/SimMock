# Mock API Platform - Frontend

前端基于 Vue 3 + TypeScript + Element Plus + Vite。

## 本地开发

详见项目根目录 `README.md` 的「开发环境快速启动」章节。

```bash
npm install
npm run dev
```

开发服务器默认运行在 http://localhost:5173，Vite 自动将 `/api/*` 代理到后端。

## 构建

```bash
npm run build   # vue-tsc 类型检查 + vite build
```

## 目录结构

```
src/
  api/            API 请求封装（axios）
  components/     通用组件
  router/         路由配置
  stores/         Pinia 状态管理
  views/          页面视图
  styles/         全局样式
  utils/          工具函数
