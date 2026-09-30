# 易摹 SimMock - Frontend

前端基于 Vue 3 + TypeScript + Element Plus + Vite，提供「项目 → 目录 → 接口 →
Example → 日志」的 Mock 管理工作台，内置**数据银行**（数据源 / 操作资产 / 变量 /
AI 配置）与 **AI 模板助手**（会话式生成 / 修复）。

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

生产环境由后端单容器聚合前端 dist（`MOCKAPI_SERVE_STATIC=true`），同源零跨域，
详见根目录 `DEPLOY.md`。

## 目录结构

```
src/
  api/            请求封装（axios）
                   apis.ts / examples.ts / logs.ts / directories.ts / members.ts /
                   audit.ts / bank.ts（数据银行）/ auth.ts / crypto.ts（登录 RSA 加密）/
                   client.ts（请求实例）
  components/
    workbench/    工作台组件：
                   DataBankDrawer（数据银行：操作资产 / 变量 Tab）
                   BankOpDialog（操作编辑页：抽屉与前后置步骤行的 ✏️ 共用，
                                 步骤行只开它、不开抽屉）
                   AiAssistDrawer（AI 模板助手：外壳是 common/AiPanelShell，
                                  自己只管解析、进度、三动作等业务内容）
                   TemplateEditor / ExampleEditor / TryRunner / FunctionLibrary /
                   ManualDrawer / DirectoryTree / KvEditor / RequestContextForm /
                   SnippetMenu / LogDetailDrawer ...
    AppShell.vue / AuditDiff.vue / PasswordStrength.vue /
    common/         跨工作台复用的组件：
                    AiPanelShell（AI 面板的共享外壳：居中弹窗 + 左侧会话历史列 +
                                 右侧消息流 + 顶部状态标签。响应模板的 AiAssistDrawer
                                 与 BankOpDialog 里的 AI 面板共用它，前者走 #top /
                                 #side-actions / #assistant / #composer，后者多接一个
                                 #footer 放回填按钮）
  router.ts       路由配置
  stores/         Pinia 状态管理
  views/          页面视图（WorkbenchView / WorkbenchHome / ApiDetailView /
                   LogListView / AuditLogsView / ProjectListView /
                   ProjectSettingsView / UserManagementView / LoginView ...）
  styles/         全局样式
  utils/          工具函数
  types/          TS 类型
```

## 功能要点

- **工作台**：左侧目录树 → 接口 → Example 编辑与调试；匹配条件、响应头、模板语法、
  `$repeat / $if / $switch / $set / $raw`、内置函数库均支持（见 `docs/user-manual.md`）。
- **数据银行**：数据源（密码经服务端公钥 RSA 加密传输）、操作资产（只读 SQL / HTTP）、
  项目级变量 `$vars.project.*`、AI 供应商配置（`public` / 项目 `scope` 激活切换）。
- **AI 助手**：基于 OpenAI 兼容协议，会话式生成 / 修复响应模板；思考开关由后端
  自动探测（`thinking_meta`），是否展示由探测结果决定。响应模板的 AI 面板与数据银行操作
  编辑页里的 AI 面板**共用一个外壳组件** `common/AiPanelShell.vue`（容器、左侧会话历史列、
  消息流骨架归壳，业务内容走插槽）—— 改外壳只改这一处，两边一起变。
- **响应模板历史版本**：Example 每次保存自动生成快照，可查看 / 回滚（每模板最近 50 版）。