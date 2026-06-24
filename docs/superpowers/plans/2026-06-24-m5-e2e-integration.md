# M5：端到端联调

## 目标

把"前端 + 后端 + Mock 引擎"串成一条可被测试工程师真实使用的工作流：

1. 后端可独立启动，且首次跑通的 admin 账号能登录。
2. 前端 `npm run dev` → 登录 → 建项目 → 建目录 / 接口 → 编辑模板 → 命中 mock → 看日志。
3. 沿途冒出的小问题（404、null safety、空状态、空 token 跳转）就地修掉。
4. 完整链路通过后，把 README 的"开发态启动手册"补齐，让任何人能复现。

## 任务分组

### A. 联调前置
| 任务 | 内容 |
|------|------|
| A1 | 确认 `backend/.venv` 与依赖；执行 `pytest -q` 保持 165 绿 |
| A2 | `python -m app.cli init-admin --username admin --password admin123` |
| A3 | `uvicorn app.main:app --reload` 起后端，`GET /api/v1/health` 200 |

### B. 前端联调
| 任务 | 内容 |
|------|------|
| B1 | `npm run dev` 起前端；浏览器登录 admin / admin123 |
| B2 | 走"建项目 → 建目录 → 建接口 → 写 example → 试一试 → curl 命中"链路 |
| B3 | 沿途记录所有交互层小问题（按钮、提示、刷新、跳转），就地修复 |

### C. 已知风险点
| 任务 | 内容 |
|------|------|
| C1 | `LogListView` 路由变化 watch；首次进入未触发 load 的兜底 |
| C2 | 拖拽失败要给出明确错误提示，而不是静默回滚 |
| C3 | `WorkbenchView` 切项目时目录树/编辑器需要清空缓存 |
| C4 | axios 401 跳转之前要清缓存 token / project store |
| C5 | `ExampleEditor` 在切换 example 时保留 details 折叠态、避免输入丢失 |

### D. 文档收尾
| 任务 | 内容 |
|------|------|
| D1 | `README.md`：补"开发态启动手册"两栏速查 + 常见问题 |
| D2 | 记录默认 admin 账号 / 端口 / 健康检查路径 |
| D3 | 标注下一里程碑预告（M6：多 example 切换、路径参数预览、KV 详情展示）|

## 不做（V1 仍暂缓）

- WebSocket 实时日志推送
- 接口导入导出 / 录制
- 多 tab 模板编辑、撤销栈
- 历史版本回滚
