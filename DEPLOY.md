# Mock API Platform 部署指南

## 你需要准备什么

- 一台服务器（Linux x86\_64 或 arm64），装好 Docker
- 一个 MySQL（5.7+ / 8.0）

---

## 第一步：MySQL 建库

```sql
CREATE DATABASE IF NOT EXISTS mockapi CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS 'mockuser'@'%' IDENTIFIED BY 'your-password-here';
GRANT ALL PRIVILEGES ON mockapi.* TO 'mockuser'@'%';
FLUSH PRIVILEGES;
```

---

## 第二步：创建数据库连接配置文件

在宿主机上创建一个文件，写入 MySQL 连接串。这个文件不会打包进镜像，
只在 `docker run` 时只读挂载进容器，`docker inspect` 和 `ps` 都看不到内容。

```bash
# 创建配置目录
mkdir -p /opt/mockapi/secrets

# 写入连接串（改成你的实际信息）
echo 'mysql+aiomysql://mockuser:your-password@MySQL-IP:3306/mockapi' > /opt/mockapi/secrets/db_url

# 只允许 root 读取
chmod 600 /opt/mockapi/secrets/db_url
```

> 部署成功后，这个文件可以安全删除。
> 注意：如果后续需要 `docker rm` 后重新 `docker run` 重建容器，需要文件还在。
> `docker restart` 不需要。

---

## 第三步：部署

### 在线部署（服务器有网）

```bash
# 1) 上传代码
scp -r /path/to/Ww-MockPlatfrom user@your-server:/opt/mockapi

# 2) 构建镜像
cd /opt/mockapi
docker build -t mockapi-platform:latest .

# 3) 一条命令启动（密码通过文件挂载，不暴露在命令行）
docker run -d \
  --name mockapi-app \
  --restart unless-stopped \
  -p 80:80 \
  -v mockapi-data:/app/data \
  -v /opt/mockapi/secrets/db_url:/app/secrets/db_url:ro \
  -e MOCKAPI_DB_URL_FILE=/app/secrets/db_url \
  mockapi-platform:latest

# 4) 初始化管理员
# 这条命令在容器内执行，用的是容器自带的 Python，不需要宿主机装 Python
docker exec mockapi-app python -m app.cli init-admin admin admin123

# 5) 验证
curl http://localhost/api/v1/health
# 浏览器 → http://你的服务器IP
```

---

### 离线部署

适用于目标服务器无网络。

#### 在开发机上打包

```bash
cat > pack-for-offline.sh << 'SCRIPT'
#!/usr/bin/env bash
# 用法: ./pack-for-offline.sh [目标架构]
# 架构可选: amd64(默认/Intel) | arm64(ARM/苹果M/树莓派)
set -euo pipefail
ARCH="${1:-amd64}"
echo "=== 目标架构: linux/${ARCH} ==="

# 构建
docker build --platform linux/${ARCH} -t mockapi-platform:latest .

# 导出
docker save mockapi-platform:latest | gzip > mockapi-platform-${ARCH}.tar.gz

echo "=== 完成: mockapi-platform-${ARCH}.tar.gz ==="
SCRIPT
chmod +x pack-for-offline.sh

# 打包
./pack-for-offline.sh amd64     # Intel 服务器
# 或
./pack-for-offline.sh arm64     # ARM 服务器
```

#### 在目标服务器部署

```bash
# 1) 拷贝镜像到服务器
scp mockapi-platform-amd64.tar.gz user@server:/opt/mockapi/

# 2) 导入镜像
cd /opt/mockapi
docker load < mockapi-platform-amd64.tar.gz

# 3) 启动（密码通过文件挂载，不暴露在命令行）
docker run -d \
  --name mockapi-app \
  --restart unless-stopped \
  -p 80:80 \
  -v mockapi-data:/app/data \
  -v /opt/mockapi/secrets/db_url:/app/secrets/db_url:ro \
  -e MOCKAPI_DB_URL_FILE=/app/secrets/db_url \
  mockapi-platform:latest

# 4) 初始化管理员
# 这条命令在容器内执行，用的是容器自带的 Python，不需要宿主机装 Python
docker exec mockapi-app python -m app.cli init-admin admin admin123
```

---

## 配置说明

连接串写在 `/opt/mockapi/secrets/db_url` 文件里（第二步创建），格式：

```
mysql+aiomysql://用户名:密码@MySQL-IP:3306/数据库名
```

| 字段 | 示例 | 说明 |
|------|------|------|
| 用户名 | `mockuser` | MySQL 用户名 |
| 密码 | `your-password` | MySQL 密码 |
| MySQL-IP | `10.0.0.5` | MySQL 服务器地址 |
| 端口 | `3306` | MySQL 端口 |
| 数据库 | `mockapi` | 数据库名 |

> 也兼容旧方式 `-e MOCKAPI_DB_URL=...`，但文件方式更安全。

改端口的话改 `-p`：比如 `-p 6080:80` 外部用 6080 访问。

其余自动处理：
- JWT 密钥自动生成，持久化在 volume 里
- 数据库表自动创建（alembic migration）
- 静态资源内嵌在镜像里

---

## 多架构交叉打包

### Intel Mac → ARM 服务器

```bash
docker run --privileged --rm tonistiigi/binfmt --install all
./pack-for-offline.sh arm64
```

### ARM Mac（M系列）→ Intel 服务器

```bash
docker run --privileged --rm tonistiigi/binfmt --install all
./pack-for-offline.sh amd64
```

验证架构：
```bash
docker inspect mockapi-platform:latest | grep Architecture
```

---

## 常用命令

```bash
# 查看日志
docker logs -f mockapi-app

# 重启
docker restart mockapi-app

# 停止
docker stop mockapi-app

# 停止并删除
docker rm -f mockapi-app

# 启动（停止后）
docker start mockapi-app

# 重新构建
docker build -t mockapi-platform:latest .
```
