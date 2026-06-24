# M4：前端工作台

## 目标

把后端 M2/M3 的能力暴露给"测试工程师"日常使用：

1. 项目工作台：左侧目录/接口树 + 右侧详情，支持拖拽归类、批量移动。
2. 接口详情：方法/路径/匹配规则编辑 + Example 列表。
3. Example 编辑器：模板（JSON / 文本）+ 格式化 + 静态校验 + 实时预览。
4. 函数库面板与"试一试"调试器，从内置函数清单生成。
5. 用户手册抽屉（基于 markdown 渲染）。
6. 调用日志列表 + 详情 + 手动清理。

## 任务分组

### A. 工作台框架
| 任务 | 内容 |
|------|------|
| A1 | 新增 axios 接口模块：`api/directories.ts` `api/apis.ts` `api/examples.ts` `api/logs.ts` `api/template.ts` |
| A2 | 路由：`/projects/:id/workbench`（默认进入），保留 `/projects/:id`（设置） |
| A3 | `WorkbenchView.vue` 双栏布局：左侧 `DirectoryTree.vue`，右侧子路由 |
| A4 | 顶部导航增加"工作台 / 设置"切换 |

### B. 目录与接口树
| 任务 | 内容 |
|------|------|
| B1 | `DirectoryTree.vue` 基于 `el-tree`：渲染 `/projects/{id}/tree` 返回结构 |
| B2 | 支持节点拖拽（同/跨目录），调用 `apis/batch-move` 与 `directories PUT parent_id` |
| B3 | 右键菜单：新建子目录 / 新建接口 / 重命名 / 删除 |
| B4 | 选中节点同步路由参数（接口选中 → 进 `/apis/:apiId`）|

### C. 接口与 Example 编辑
| 任务 | 内容 |
|------|------|
| C1 | `ApiDetailView.vue`：方法 / 路径 / match_type / priority 编辑 |
| C2 | Example 列表 + 新增 / 删除 / 切换默认 |
| C3 | `ExampleEditor.vue`：左 Monaco 模板，右实时预览 + 错误高亮 |
| C4 | 工具栏：格式化 / 校验 / 预览 / 试一试 / 函数库 / 用户手册 |

### D. 模板辅助面板
| 任务 | 内容 |
|------|------|
| D1 | `FunctionLibrary.vue`：按分类 tab 列出函数，点击"插入"把示例插到编辑器光标处 |
| D2 | `TryRunner.vue`：单表达式调试器，调用 `POST /template/try` |
| D3 | `ManualDrawer.vue`：抽屉式手册，使用 `marked` 渲染 markdown |

### E. 日志面板
| 任务 | 内容 |
|------|------|
| E1 | `LogListView.vue`：表格 + 过滤（method / status / path / matched_rule / 时间）|
| E2 | `LogDetailDrawer.vue`：展示 request / response 完整内容 |
| E3 | 顶部"清理"按钮：弹窗确认后调 DELETE /logs，支持继承当前筛选 |

### F. 收尾
| 任务 | 内容 |
|------|------|
| F1 | `package.json` 增加 `monaco-editor` `marked` 等依赖 |
| F2 | `vite.config.ts` 配置 `/api` 代理到 `http://localhost:8000` |
| F3 | README 更新启动文档（`pnpm dev` / `npm run dev`） |

## 风格约定

- 所有新文件用 TypeScript（`.ts` / `.vue` script setup）
- 组件命名沿用 PascalCase，目录 kebab-case
- 所有 API 调用集中在 `api/*.ts`，组件不直接拼 URL
- 中文 UI 文案与注释，关键交互配 tooltip

## 不做（V1 暂缓）

- 多 tab 模板编辑（编辑多个 example）
- 编辑历史 / 撤销栈
- 接口导入导出 / 录制（用户已确认 v1 不做）
- WebSocket 实时日志推送（v2）
