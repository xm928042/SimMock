# UI 自动化截图验证进度（2026-10-10）

任务：验证提交 `ebf70e2` 的六项 UI 调整。
状态：**全部完成，无 rate limit，未回滚任何改动，未 git commit，未改任何源文件。**

## 工具

browser 桌面工具未使用，直接用 **Playwright**（`frontend/node_modules/playwright` 1.62.1
+ chromium-1223）脚本驱动 `http://localhost:5173`（唯一一个 vite，`lsof` 已确认）。
脚本与截图全部在 `/tmp/ui-shots/`，工作区 `git status` 干净。

## 产物

- 42 张矩阵截图 `/tmp/ui-shots/{page}-{width}.png`（7 页 × 6 宽度）
- 9 张 E 段窗口化对照 `/tmp/ui-shots/E-{page}-{size}.png`
- 6 张 F 段交互截图 `/tmp/ui-shots/F-*.png` + `/tmp/ui-shots/cols-{width}.png`
- 原始数值 `/tmp/ui-shots/{matrix.json,probe-1920.json,F-*.json,E-window.json}`

## 测试数据

造了 1 条 `__shot_long`（1719 字符超长值），测完已 DELETE（HTTP 204），
复查 `keyword=__shot_` 返回 `leftover: []`。

## 结论摘要

| 项 | 结论 |
|---|---|
| A 多分辨率截图 | PASS（42/42） |
| B 横向溢出 | PASS（0/42，documentElement + body 双查） |
| C 标题字号 | 部分 PASS：4 页均 14px；但 `/projects/81`、`/projects/81/workbench` 根本没有页面标题 |
| D 与调用日志像素对照 | **FAIL**：标题 color/line-height 不同；按钮 24px vs 32px；栅格 vs flex |
| E 窗口化 vs 全屏 | PASS（assets 在 960px 换行，1920/1280 不换行） |
| F 新交互 | **部分 FAIL**：label/tooltip/弹窗/明文/只读/全选/768 不溢出全部 PASS；375px 值列两图标不可达 |
| G 回归 | 截图已出（project-list-1440.png / audit-1440.png），标题 14px 观感可接受但层级偏平 |

详见回报正文。