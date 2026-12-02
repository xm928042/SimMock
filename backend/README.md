# SimMock - Backend

后端基于 FastAPI + SQLAlchemy 2.x（异步），提供 RESTful Mock 服务。

## 本地开发

详见项目根目录 `README.md` 的「开发环境快速启动」章节。

简要步骤：
1. 启动 MySQL（见根 README「启动 MySQL (Docker)」）
2. `cd backend && source .venv/bin/activate && pip install -e ".[dev]"`
3. 配置 `backend/.env`（**若该文件不存在需先创建**——`.env` 已被 gitignore，git 拉取不含它）：

   ```bash
   # 新环境/clone：先复制入库模板再改（推荐），或直接新建
   cp backend/.env.example backend/.env
   # 编辑 backend/.env，至少保证两项：
   #   SIMMOCK_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/simmock
   #   SIMMOCK_JWT_SECRET=<至少 32 位随机串>
   ```
4. 导入建表脚本（含初始管理员 `admin` / `admin123`）：`mysql -h 127.0.0.1 -P 13306 -u mockuser -pmockpass simmock < ../simmock_schema.sql`
5. 启动服务：`uvicorn app.main:app --reload --host 127.0.0.1 --port 8000`
   （如需追加管理员账号，可运行 `python -m app.cli init-admin <用户名> <密码>`）

## 测试

```bash
source .venv/bin/activate
pytest -q   # 后端测试（模板引擎 / 数据银行 / AI / 加密 / SSRF 等）
```

## 目录结构

```
app/
  main.py         FastAPI 应用工厂
  config.py       配置（simmock_* 环境变量）
  db.py           数据库引擎 / Session 工厂
  models/         ORM 模型（user, project, api, example, log,
                  data_source, bank_operation, bank_variable, ai_config,
                  ai_conversation, example_version, ...）
  routers/        路由（auth, users, projects, apis, logs, mock, bank, ai,...）
  services/
    secret_box.py  数据源密码 / AI api_key 落库加密（Fernet；enc_master_key +
                   enc_legacy_keys 密钥版本化，轮换后历史密文可解）
    step_runner.py 数据银行操作执行（只读 SQL / HTTP）
    ai_assist.py   AI 助手（OpenAI 兼容）
  template/      模板引擎（Jinja2 沙箱 + JSON 指令 $if/$repeat/$set/$switch/$raw；
                  budget.py 全局渲染超时护栏；http_fns SSRF 防护）
  security.py     密码哈希 / JWT
tests/            测试（pytest + httpx + mock）
