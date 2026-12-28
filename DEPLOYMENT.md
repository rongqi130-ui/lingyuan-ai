# 灵元造境 AI：网站、安卓和 Windows 部署说明

本项目已采用 PWA：一份网站支持普通浏览器、安卓主屏幕应用、Windows 独立窗口。不是 APK/EXE 安装包，也不需要把 Python、MySQL 或模型装到每台用户设备。手机与电脑访问同一个网站、登录同一个账号即可查看相同作品；各设备需分别登录。生成仍需联网连接后端和 ComfyUI，离线页仅说明连接状态，不离线生成、不会缓存私人作品或账号接口。

## 1. 先在当前电脑试用

1. 启动现有 ComfyUI。
2. 如果网站尚未运行，在 PowerShell 执行：

   ```powershell
   cd E:\123\prompt-studio
   .\start.cmd
   ```

   如果已经运行，不要重复启动；修改 `.env` 后需要关闭旧网站进程，再启动一次。

3. Windows 使用 Edge 或 Chrome 打开 `http://127.0.0.1:8008/`，点头像旁 **⋯ → 安装应用**。支持时会显示安装按钮，也可使用浏览器地址栏安装图标或浏览器菜单。安装后的窗口独立于普通浏览器标签页。
4. 安卓手机不能用 `127.0.0.1` 连接电脑，那指向手机自身。临时测试时，在电脑另开 PowerShell：

   ```powershell
   cd E:\123\prompt-studio
   .\share.cmd
   ```

   等待 `Share this address: https://…trycloudflare.com`，把**完整 HTTPS 网址**发到手机，在 Chrome 或 Edge 打开，再选择 **⋯ → 安装应用**，或浏览器“安装应用 / 添加到主屏幕”。如果当前手机浏览器不支持安装，换 Chrome/Edge 或继续使用网页版。

5. 分享期间电脑、网站、ComfyUI 和分享进程需保持运行。结束分享执行 `.\stop-share.cmd`。新临时隧道通常有新域名；旧应用仍指向旧域名，需从新网址重新安装。因此临时网址适合测试，正式安装使用固定域名。

PWA 安装需要 HTTPS；当前电脑上的 localhost/127.0.0.1 是开发例外。直接用手机访问 `http://192.168…:8008` 不满足正式安装的 HTTPS 条件，而且当前本地启动器只监听 loopback。不要为此随意把数据库或 ComfyUI 端口开放到公网。

## 2. 正式部署结构

```text
安卓 PWA / Windows PWA / 浏览器
              ↓ 同一个 https://你的域名
          Caddy（80/443、证书、WebSocket）
              ↓ 内部网络
          FastAPI（单进程）
            ├─ MySQL：账号、头像、签到、任务记录（向量库的唯一数据源）
            ├─ storage：图片、视频、首帧
            ├─ .runtime：智能创作助手的向量索引与 Embedding 模型缓存（派生数据）
            ├─ Groq：可选的后台提示词优化与创作助手 Function Calling 对话
            └─ ComfyUI：GPU 推理服务及现有模型
```

推荐 Linux 服务器 + Docker Engine + Compose v2。`compose.production.yaml` 是独立的正式配置；不要与旧的 `compose.yaml` 混合叠加。正式配置不对公网发布 MySQL 3306 或 FastAPI 8008，仅发布 Caddy 80/443。Caddy 自动申请与续期 HTTPS 证书，原有 WebSocket 通过反向代理工作。

ComfyUI **不包含在 Docker 网站镜像中**，需要你自己准备 GPU、模型和节点。现有工作流在 `backend/workflows/`，请先确认它们能在目标 ComfyUI 独立完成文生图、图生视频，并支持本项目使用的按任务取消接口。

## 3. 准备域名、服务器和 ComfyUI

1. 将固定域名（例如 `ai.example.com`，只是示例）DNS A 记录指向服务器公网 IPv4；如果有 AAAA 记录，IPv6 也必须实际可访问。初次部署建议先使用直接 DNS 解析，避免代理层干扰排查。
2. 服务器安装 Docker Engine 和 Compose v2。开放 TCP 80、443 供网站与证书签发使用，保留自己的 SSH 管理入口。
3. 在服务器选择部署目录，例如 `/opt/lingyuan`，上传 `backend/`、`frontend/`、`deploy/`、`Dockerfile`、`.dockerignore`、`requirements.lock.txt`、`compose.production.yaml`。可以上传整个源码项目，但不要上传本地 `.env`、`.runtime/` 或测试数据来覆盖生产配置。
4. 选择 ComfyUI 的连接方式：
   - **同一台 GPU 服务器**：`COMFY_URL=http://host.docker.internal:8188`。Linux 容器不能访问宿主机只监听 `127.0.0.1` 的服务；需要让 ComfyUI 监听容器可达的宿主机地址。若使用 `--listen 0.0.0.0 --port 8188`，务必通过云安全组及主机防火墙限制 8188 仅允许 Docker 内网访问，公网不要开放。不要停止已有 ComfyUI 后盲目更改参数，先确认启动环境及监听地址。
   - **独立 GPU 机器 / 家里的电脑**：通过服务器与 GPU 机器间的私有网络或 VPN 连接，设置 `COMFY_URL=http://GPU机器私网IP:8188`。ComfyUI 需监听该私网地址，并允许网站服务器访问。家中电脑关闭、VPN 断开或休眠后，网站能打开但不能出图。

   正式站点的前端无需填写 ComfyUI 地址；只有后端连接它。不建议把无鉴权的 ComfyUI 8188 直接发布到互联网。

## 4. 配置并启动

在 Linux 服务器项目目录运行：

```bash
cp deploy/.env.production.example deploy/.env.production
nano deploy/.env.production
```

修改以下内容：

```dotenv
APP_DOMAIN=你的真实域名
ACME_EMAIL=你的邮箱
DB_PASSWORD=一个足够长的随机数据库密码
MYSQL_ROOT_PASSWORD=另一个不同的随机管理员密码
COMFY_URL=http://host.docker.internal:8188
GROQ_API_KEY=你的Groq密钥
GROQ_MODEL=openai/gpt-oss-120b

# 智能创作助手可选配置（留默认即可）
ASSISTANT_VECTOR_ENABLED=1
ASSISTANT_RATE_PER_MINUTE=5
# ASSISTANT_MODEL=openai/gpt-oss-120b
# HF_ENDPOINT=https://hf-mirror.com
```

`APP_DOMAIN` 只填写域名，不带 `https://`、端口或路径。Groq Key 可留空，此时直接使用中文原文生成，创作助手也会显示未启用（不影响其他功能）。网站会自动设置 `APP_ORIGINS=https://域名` 和安全 Cookie，前端无需重新编译。不要在聊天、截图或源码仓库中公布密码或 Key。

智能创作助手说明：

- 助手复用 `GROQ_API_KEY`（也可用 `ASSISTANT_MODEL` 指定独立的工具调用模型），写操作只生成方案卡片，必须由用户在网页点击「确认生成」后才会真正提交 ComfyUI。
- 向量检索使用镜像内本地 Chroma 与 ONNX Embedding 模型（`BAAI/bge-small-zh-v1.5`，无需 PyTorch 或外部向量数据库），数据保存在命名卷 `assistant-data`（挂载到 `/app/.runtime`）。生产 Compose 默认配置 `HF_ENDPOINT=https://hf-mirror.com` 方便国内服务器首次下载约 50MB 模型权重；若服务器海外网络可直连 HuggingFace，可在 `.env.production` 把 `HF_ENDPOINT` 改为 `https://huggingface.co`。
- 首次对话触发向量检索时会下载模型并补齐本人历史向量，首次请求可能需要几十秒；若服务器完全无法下载模型，或不想运行向量检索，把 `ASSISTANT_VECTOR_ENABLED` 设为 `0` 并重建 web 容器即可自动使用关键词检索（其余工具与确认闭环照常工作）。
- 更新代码新增 `chromadb`、`fastembed` 依赖后，必须执行下方带 `--build` 的命令重建镜像（仅 `restart` 不会安装新依赖）。镜像已预建 `/app/.runtime` 并授权给普通用户 `studio`，首次挂载命名卷会自动继承权限。

```bash
chmod 600 deploy/.env.production
docker compose --env-file deploy/.env.production -f compose.production.yaml config --quiet
docker compose --env-file deploy/.env.production -f compose.production.yaml up -d --build
docker compose --env-file deploy/.env.production -f compose.production.yaml ps
```

初次启动 MySQL 需要时间。查看启动情况：

```bash
docker compose --env-file deploy/.env.production -f compose.production.yaml logs --tail=80 web proxy
```

浏览器打开 `https://你的域名/`，注册账号，验证登录、生成、取消、下载、历史和三点菜单。也可访问 `/api/health`，应看到 `database: true`；要生成还需 `comfyui: true`。健康接口仅检查连通性，不能证明模型、节点和显存都满足要求，必须实际测试两种工作流。

在网站容器中检查 ComfyUI：

```bash
docker compose --env-file deploy/.env.production -f compose.production.yaml exec web python -c 'import os,httpx; r=httpx.get(os.environ["COMFY_URL"]+"/system_stats", timeout=10); print(r.status_code)'
```

然后用安卓、Windows 的 Chrome/Edge 打开**同一个 HTTPS 域名**，安装应用。PWA 不需要额外编译或另行启动安卓/Windows 服务。

## 5. 更新、停止、备份

更新代码后，在相同目录、使用同一份环境文件执行：

```bash
docker compose --env-file deploy/.env.production -f compose.production.yaml up -d --build
```

网站保持单进程运行，因为任务调度、限流和助手待确认方案（内存存储，10 分钟过期）都在当前进程内。不要直接扩容多个 web 副本，也不要把 CMD 的 `--workers` 改成大于 1（否则用户确认方案时可能打到另一个进程而提示方案不存在）。现有 MySQL、作品和助手向量数据（`assistant-data` 卷）使用命名卷保存；同一部署重新构建不会清空。换域名会更换浏览器的存储与安装身份，各设备需从新域名重新登录及安装。

PWA 的 Service Worker 更新会提示用户刷新，不强制刷新未提交的描述/图片。每次修改 `frontend/sw.js` 的离线资源列表或离线资源内容时，同时递增 `CACHE_NAME` 版本。页面、主脚本和样式要求重新验证缓存；用户刷新即可读取线上版本。

普通停止：

```bash
docker compose --env-file deploy/.env.production -f compose.production.yaml stop
```

**不要使用 `down -v`**，它会删除数据库及作品卷。正式备份需同时保留 SQL、storage 和单独安全保存的环境配置。以下在 Linux 上执行，短暂停止网站以取得一致备份，ComfyUI 不会被停止：

```bash
mkdir -p backups
stamp=$(date +%Y%m%d-%H%M%S)
docker compose --env-file deploy/.env.production -f compose.production.yaml stop proxy web
docker compose --env-file deploy/.env.production -f compose.production.yaml exec -T db sh -c 'MYSQL_PWD="$MYSQL_PASSWORD" exec mysqldump -u"$MYSQL_USER" --single-transaction --no-tablespaces --hex-blob "$MYSQL_DATABASE"' > "backups/database-$stamp.sql"
docker compose --env-file deploy/.env.production -f compose.production.yaml run --rm --no-deps -T web tar -C /app/storage -czf - . > "backups/storage-$stamp.tar.gz"
docker compose --env-file deploy/.env.production -f compose.production.yaml start web proxy
```

检查两个备份命令退出成功、文件大小合理，并将备份复制到另一台设备；不能仅以“文件存在”判断备份成功。`assistant-data` 卷（向量索引和模型缓存）属于派生数据，可以不备份：恢复后首次检索会自动从 MySQL 重新补齐向量。恢复操作会覆盖数据，只在确认目标是准备恢复的新/空实例后进行：先启动数据库，停止 web/proxy，将 SQL 导入 `prompt_studio`，再把对应 storage 归档解压到 `image-data` 卷，保持文件所有者为镜像中的 studio 用户，最后启动 web/proxy。两个备份必须配套，不要混用不同日期。

当前本地 Windows 项目已有账号和作品时，Docker 首次启动不会自动迁移它们。迁移前停止本地网站写入，使用 MySQL 导出工具连接 `127.0.0.1:33317`，导出 `prompt_studio`（包括头像二进制数据），并复制 `E:\123\prompt-studio\storage`。不要直接把 Windows 的 `.runtime/mysql-data` 覆盖到 Linux 的数据库卷；应使用 SQL 导入。

## 6. 常见情况

| 现象 | 检查位置 |
| --- | --- |
| 手机不能安装 | 必须使用可访问的 HTTPS 域名；Chrome/Edge 打开，别在聊天软件内置浏览器中安装 |
| 本地正常、手机打不开 | 手机的 127.0.0.1 不是电脑；使用公网 HTTPS 地址 |
| 站点打开但生成失败 | `/api/health`、ComfyUI 私网连通性、模型/节点、显存、后台日志 |
| 登录或提交返回来源不可信 | 使用 APP_DOMAIN 对应的 HTTPS 域名；不要混用 IP、旧临时链接、其他域名 |
| 密码改了但数据库连不上 | MySQL 已有数据卷时，修改环境文件不会自动修改数据库用户密码，需要在数据库中同步修改 |
| Caddy 证书未签发 | DNS、80/443、防火墙、AAAA 记录、proxy 日志 |
| Docker 网络创建冲突 | 生产配置使用 172.30.88.0/24；若与现有网络冲突，同时修改 subnet、proxy 固定 IP 和 web 的 forwarded-allow-ips，三者保持一致 |
| 离线后无法看历史 | 预期行为：不将账号、作品、下载文件缓存在 Service Worker；联网后重新登录或查看 |
| 网页右下角没有助手按钮 | 确认拉取的是最新代码，浏览器按 Ctrl+F5 强制刷新；检查 `/assistant.js`、`/assistant.css` 返回 200 |
| 助手提示未启用或 503 | 检查 `deploy/.env.production` 是否填写了 `GROQ_API_KEY` 并重新执行 `up -d` 使容器环境变量生效 |
| 点「确认生成」提示方案不存在或已过期 | 方案默认 10 分钟过期，或重启/多 worker 导致内存提案丢失；重新对话生成方案即可，确认只运行 1 个 web worker |
| 向量检索没命中但关键词能查到 | 首次索引正在补齐或模型未下载完成；查看 `logs web` 中向量降级告警，必要时设 `ASSISTANT_VECTOR_ENABLED=0` 或检查 `HF_ENDPOINT` |

配置中的 172.30.88.10 是专门给 Caddy 的容器 IP，FastAPI 只信任该代理提供的转发头，避免公网任意伪造来源 IP。不要直接改为通配信任。

参考：[PWA 安装要求](https://developer.mozilla.org/en-US/docs/Web/Progressive_web_apps/Guides/Making_PWAs_installable)、[Caddy HTTPS](https://caddyserver.com/docs/automatic-https)、[Caddy WebSocket 代理](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy)、[Docker Engine 安装](https://docs.docker.com/engine/install/)。
