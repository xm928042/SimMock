# Mock API Platform Frontend

Vue 3 + TypeScript + Pinia + Vue Router + Element Plus 的最小前端，
负责 M1 阶段的登录、项目列表、项目设置三个核心界面。

## 本地开发

```bash
cd frontend
npm install
npm run dev
# 访问 http://localhost:5173
# /api 请求会被 Vite 代理到 http://localhost:8000（后端）
```

确保后端已通过 `cd backend && uvicorn app.main:app --reload` 启动，
或者直接用 `docker compose up -d` 一键起完整环境。

## 构建

```bash
npm run build
# 产物在 dist/
```

## 目录结构

```
src/
  api/        # axios 实例 + 业务接口封装
  stores/     # Pinia store（当前仅 auth）
  views/      # 页面组件
  components/ # 复用组件（AppShell 等）
  router.ts   # 路由 + 鉴权守卫
  main.ts     # 应用入口
```
