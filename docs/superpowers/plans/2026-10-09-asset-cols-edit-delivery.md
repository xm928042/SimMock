# 资源库 / 选择资源 / 响应模板 三处增强（2026-10-09）

四项需求，一轮实现。规格已在对话中确认，此处只记**切分与文件所有权**（并行 agent 不共享文件）。

## 文件所有权（4 个 agent 互不重叠）

| Agent | 独占文件 |
|---|---|
| A 后端 | `backend/app/schemas/asset.py`、`backend/app/routers/assets.py`、`backend/app/schemas/example.py`、`backend/app/models/api_example.py`、`backend/app/routers/examples.py`、`backend/app/routers/mock.py`、新 alembic 迁移、`mockapi_schema.sql`、`backend/tests/test_assets_api.py` |
| B 选择资源 | `frontend/src/components/workbench/AssetPicker.vue`、新测试 `frontend/scripts/asset-picker-cols.test.mts` |
| C 资源库 | `frontend/src/views/AssetLibraryView.vue`、`frontend/src/api/assets.ts`、新测试 `frontend/scripts/asset-library-edit.test.mts` |
| D 响应模板 | `frontend/src/components/workbench/ExampleEditor.vue`、`frontend/src/api/examples.ts`、新测试 `frontend/scripts/asset-delivery-toggle.test.mts` |
| 我（收口） | `frontend/package.json`（测试注册）、`docs/user-manual.md`、最终验证、审计 |

## 跨端契约（各 agent 照此实现，互不等待）

### PUT `/api/v1/projects/{pid}/assets/{aid}`
```jsonc
// A 实现。C 消费。
{ "name": "新名字",              // 已有
  "delivery": "attachment",    // 已有：inline | attachment
  "url": "https://example.com/a.png" }  // 新增：仅 kind=="url"
```
- `url` 只给 `kind == "url"`；`upload` 型传了 → 400 中文文案
- scheme 复用 `_URL_RE`；长度 ≤ 2048
- 三个字段都可省，省略 = 不改

### Example 三处 schema（A 实现，D 消费）
```
asset_delivery: str | None = None   # "inline" | "attachment" | None(=继承资源库)
```
- `ExampleBase` / `ExampleCreate` / `ExampleUpdate` / `ExampleRead` 都加
- `examples.py:253` 是无白名单 setattr 循环 → 路由**不用改**
- 「重置为跟随」必须显式发 `asset_delivery: null`（`exclude_unset` 语义）

## 四项需求

1. **文件格式列**：资源库 `MIME`→`文件格式`（width 150→120）；选择资源新增（width 110，类型之后）；两页 `kind==='url'` 显示 `—`
2. **编辑弹窗**：替换「重命名」，`el-dialog` + 名称 +（仅 url 型）网址，正则逐字复用 `urlRules`；`ref_count>0` 警告
3. **URL 悬浮**：资源库原生 `:title` → `el-tooltip`；选择资源图标包 `el-tooltip`，**只悬浮不做链接**
4. **预览/下载两级**：资源库两按钮 → 2 态滑块；模板 code 卡 `#format` 插槽三段控件 `跟随资源库|预览|下载`，仅 `asset` 格式显示

## 已验证的关键事实（别重新查）

- `asset` 格式是**唯一**解析引用的路径（`mock.py:1016` `fmt == "asset"`），且整串必须是一个 `asset:<id>` → 模板有且仅有一个引用，标量字段够用
- 白名单在 `backend/app/services/asset_sniff.py:21` `IMAGE_MIME_WHITELIST`（6 项，**不含 svg**）
- 前端已有 `PREVIEWABLE_IMAGE_MIMES` + 跨语言双向比对断言（`asset-library.test.mts:668-681`）→ **不新增 `previewable` 字段**，两份共存机制已建好
- 「试一试」预览端点（`assets.py`）**刻意不改**：delivery 传字面量 `attachment`，成员权限 vs 免认证公开的保守度差异是设计意图
- 历史版本快照 = `ExampleRead.model_dump()` 全字段 → `asset_delivery` 自动跟随
- 选择资源弹窗 720px，现有列 634px，加 110 → 744 < 768 内容区
- `setattr(example, field, value)` 无白名单（`examples.py:253`）