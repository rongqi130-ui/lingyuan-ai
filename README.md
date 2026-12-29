# 灵元造境 AI · Prompt Studio

基于 **FastAPI + MySQL + ComfyUI** 的个人文生图网站。前端使用原生 HTML、CSS 和 JavaScript，由 FastAPI 同源提供，支持桌面和手机。根据本次选择，先交付本地版本，尚未发布到 Sites。

## 在这台电脑打开

现已支持可安装 PWA：安卓可添加到主屏幕，Windows 可安装为独立窗口，也可继续使用网页。点击头像昵称旁的三个点 →“安装应用”。手机安装需要 HTTPS 地址，不能使用电脑的 `127.0.0.1` 地址。

完整的安装、服务器部署、ComfyUI 连接、数据迁移与备份步骤见 [三端使用与部署指南](DEPLOYMENT.md)。PWA 共用服务器上的账号和作品，离线仅显示提示页面；不提供离线生成。

1. 双击 `start.cmd`，保持窗口运行。
2. 浏览器打开 **http://127.0.0.1:8008/**。
3. 点击右上或左下的“访客”，选择“注册账号”。没有预设的公开密码。
4. 启动你原有的 ComfyUI，确认它可以在 `http://127.0.0.1:8188` 打开。
5. 在网站选择“文生图”，输入提示词，选择比例，点击“生成图像”。

数据库已使用项目专属目录 `.runtime/mysql-data` 和端口 `33317`。启动器会按需启动该实例，并核对实例身份，不使用之前实验室项目的数据库。若配置尚未创建，先运行 `setup.cmd`；此脚本拒绝覆盖现有数据库目录。

首次生成可能需要等待模型加载。网页显示真实任务状态，不会用示例图伪装生成结果。ComfyUI 未运行时会明确提示；网站登录与历史记录可以独立使用。

## 已实现

- 注册、登录、退出：密码使用带随机盐的 scrypt 哈希；登录状态使用数据库会话和 HttpOnly Cookie。
- 个人数据隔离：历史、图片预览、下载和 WebSocket 都校验当前用户；不公开图片目录。
- 文生图：提示词、4 种画面比例、采样步数和随机种子。
- 提交工作流：每个任务独立复制 JSON，先连接 ComfyUI WebSocket，再提交 `/prompt`。
- 保存 `prompt_id`：实时接收生成事件，断线后重连，并用 `/history/{prompt_id}` 补查结果。
- 浏览器实时更新：带登录验证的 WebSocket；连接失败后自动切换 HTTP 查询。
- 图片持久保存：从 ComfyUI `/view` 获取图片，复制到 `storage/<任务编号>/`，MySQL 保存关联信息。
- 我的作品：分页显示历史，包括失败记录；查看、复用参数、下载原图。
- 重启恢复：已取得 `prompt_id` 的未完成任务会继续查询；不明的提交状态会标记异常，不自动重复提交。
- 重复请求保护、单账号最多两个进行中任务、登录尝试频率限制、来源校验。
- 智能创作助手（RAG + Function Calling）：右下角侧栏对话，基于 Groq 工具调用循环和 Chroma 向量检索查询本人历史提示词（带缩略图引用与复用）、任务与队列状态；文生图方案必须用户手动确认后才提交（详见下方「智能创作助手」专节）。

## 工作流与模型

使用 `E:/123/image_z_image1_turbo.json` 的副本，位于 `backend/workflows/text_to_image.json`。原文件不修改，图生视频暂不在本次范围内。

| 参数 | 节点 |
| --- | --- |
| 提示词 | `57:27.inputs.text` |
| 尺寸 | `57:13.inputs.width / height` |
| 随机种子、步数 | `57:3.inputs.seed / steps` |
| 保存图像 | `9` |

ComfyUI 需要能够运行原工作流，包括以下模型与节点：

- `z_image_turbo_int8_convrot.safetensors`
- `qwen_3_4b_fp4_mixed.safetensors`
- `ae.safetensors`
- 原工作流的 `ModelSamplingAuraFlow`、`EmptySD3LatentImage` 等节点及 `res_multistep` 采样器。

网站不会自动下载这些模型，也不会向浏览器暴露 ComfyUI 地址或允许提交任意工作流。要更换工作流，请同步调整 `generator.py` 的节点映射。

## 数据存储

MySQL 的 `users`、`sessions`、`generations` 表分别保存用户、会话和任务。任务包含用户编号、提示词、尺寸、种子、步数、状态、进度、ComfyUI 任务编号、图片位置和时间。图片二进制保存在磁盘；备份需要同时包含 **MySQL 数据库和 storage 文件夹**。

`.env` 与 `.runtime/mysql-root.txt` 含本地敏感配置，不要上传或分享。项目已将运行环境、配置、数据库和图片排除在 Git 之外。

`.runtime/assistant-chroma`（向量索引）与 `.runtime/embedding-models`（本地 Embedding 模型缓存）只是派生数据，无需单独备份：删除后系统会在首次检索时从 MySQL 自动重建索引（模型需重新下载）。备份只需照常包含 **MySQL 数据库和 storage 文件夹**。

## 其他电脑安装

需要 Python 3.12/3.13、MySQL 8 和已准备模型的 ComfyUI。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
```

若使用独立的本地 MySQL，确保 `mysqld` 在 PATH 中，再运行 `setup.cmd`。若使用现有数据库，先创建专用数据库和账号，把 `.env.example` 复制成 `.env` 并填入连接信息，然后运行 `start.cmd`。首次启动自动创建应用表；不要把普通账号指向其他业务库。

## 部署准备

已提供 Dockerfile 与 Compose 配置（本地 `compose.yaml` 与生产 `compose.production.yaml` 均已内置 `assistant-data` 向量/模型缓存卷及助手环境变量透传）。需要 Docker 环境，`.env` 中设置 `DB_PASSWORD` 和另外生成的 `MYSQL_ROOT_PASSWORD`，执行 `docker compose up --build -d`。此路径尚需在目标服务器验证。Docker 中访问宿主机 ComfyUI 使用 `DOCKER_COMFY_URL`；ComfyUI 必须允许容器网络访问，且不应向公网开放。

正式上线时使用 HTTPS 反向代理，设置 `APP_ORIGINS=https://你的域名` 和 `COOKIE_SECURE=1`，代理 `/api/` 的 HTTP 与 WebSocket 请求。当前任务调度为单进程实现，**只运行一个 worker**；多实例部署前应改用独立任务队列及分布式限流。数据库使用仍有安全更新的 MySQL 版本。

若后续用 Sites 托管前端，需要先有可访问的 HTTPS 后端，并增加同源 API/WebSocket 代理或重新设计跨站身份验证。本版本不直接把登录 Cookie 跨站发送，也不会在前端放数据库密码。

## 验证

```powershell
.\.runtime\python\python.exe -m pytest tests/test_system.py -q
.\.runtime\python\python.exe scripts/browser_check.py
```

接口集成测试使用独立的 `test_prompt_studio` MySQL 数据库，并模拟 ComfyUI 响应，覆盖成功出图、下载、权限隔离、重复提交、无效参数、WebSocket 断线和工作流拒绝。它不能替代真实 GPU/模型联调。

浏览器检查使用 Chrome，对本地运行的网站验证注册、响应式布局、失败状态和历史保存；截图在 `test-results/`。测试账号名称以 `test_` 或 `ui_` 开头，仅用于验证。

接口参考：[ComfyUI 路由](https://docs.comfy.org/development/comfyui-server/comms_routes)、[实时消息](https://docs.comfy.org/development/comfyui-server/comms_messages)、[FastAPI WebSocket](https://fastapi.tiangolo.com/advanced/websockets/)。

## 回收站与删除

在「我的作品」中点击「移入回收站」，记录和网站保存的图片仍保留，可在左侧「回收站」恢复。回收站不会自动清空。「永久删除」需要二次确认，会删除本网站中的记录和图片，不会删除 ComfyUI 的原始输出。生成中的任务暂不允许删除。更新启动时自动添加 deleted_at 字段，保留已有记录。

## 临时外网分享

先启动 ComfyUI，再双击 share.cmd。它会按需启动网站和独立 MySQL，并建立临时 HTTPS 链接。分享地址显示在启动窗口，也保存在 share-url.txt。把地址发给朋友，对方自行注册或登录即可使用。

保持电脑联网且不休眠。关闭分享窗口、按 Ctrl+C 或双击 stop-share.cmd 可停止外网访问，本地网站与 ComfyUI 不会被关闭。重新启动分享通常会得到新地址；临时链接不保证持续可用。

只转发网站的 8008 端口；ComfyUI 和 MySQL 保持本机访问。外网用户需要网站账号，原有账号、个人历史和回收站继续使用。持有链接的人可以打开网站并注册，请将链接分享给预期的使用者。

入口地址自动加入来源校验，HTTPS 登录使用 Secure Cookie；本地 HTTP 登录仍能使用。不需要每次手工修改 .env。share-origin.txt 是本机运行配置，不要修改为未知网址。

cloudflared 来自 Cloudflare 官方 GitHub Release，保存于 .runtime/cloudflared.exe。更换电脑时需要重新下载官方 Windows 64 位程序。本启动器不会自动启动未知安装目录的 ComfyUI。

## 图生视频与易懂参数

创作模式可选择「图生视频 · Wan」。上传 PNG、JPEG 或 WebP 首帧图片（最多 10 MB、1600 万像素），填写希望出现的动作与镜头变化，即可生成、播放、下载 MP4。沿用 image_to_video_wan.json 工作流，输出 832×480；视频同样支持个人历史、恢复与永久删除。永久删除会同时清理网站保存的首帧和视频。

前端的「生成档位」映射为采样步数：文生图 6/8/12，图生视频 20/35/45。更高档位通常更慢，并不保证结果更好。「画面变化」对应随机或固定种子；「画面编号」就是可复用的种子。时长选项同时配置帧数和帧率：约 3 秒 = 49 帧/16 fps；约 5 秒 = 81 帧/16 fps，保留 Wan 所需的 4n+1 帧数。原有历史兼容，不覆盖原工作流文件。

图生视频需 ComfyUI 中安装原工作流的 Wan 模型、CLIP Vision、CreateVideo 和 SaveVideo 节点。模型是否齐全及显存是否足够，以真实运行结果为准。

## 终止任务与账号管理

任务预览和历史卡片提供「终止生成」，支持文生图和图生视频。停止请求持久保存在 MySQL；网站使用 ComfyUI 按任务取消接口，不发送全局中断。确认任务已离开队列或收到中断事件后才显示「已终止」。若生成已先完成，则保留完成结果；连接异常时显示等待确认，不假报已停止。当前安装的 ComfyUI 支持此接口。

登录/注册可勾选「保持登录 7 天」，默认不勾选。勾选后发放最长 604800 秒的持久 Cookie，登录成功弹窗显示准确到期时间。未勾选使用浏览器会话 Cookie，服务端最长 12 小时；浏览器的会话恢复设置可能保留会话 Cookie。有效期不滑动延长。原先已经签发的登录状态按原到期时间结束，重新登录时应用新选项。

登录后可在侧栏修改密码，需验证原密码、填写两次新密码。修改成功会使所有设备的现有登录状态失效，并要求重新登录。


### 登录记录
登录后通过侧栏“登录记录”查看本人成功登录及注册记录，分页展示时间、来源 IP、大致地点、设备系统和浏览器、是否保持登录及当前登录标识。新表 login_records 自动创建，不补造旧记录；刷新网页不会重复记录，退出或改密不会删除历史。
公网位置查询使用 https://ipwho.is/ ，只发送公网 IP，不发送账号、密码、会话或设备信息。2 秒超时，按 IP 每小时缓存，失败显示未知且不阻断登录。可通过 LOGIN_GEO_LOOKUP=0 禁用。本机、私有和非公网 IP 不发送查询；地点不等于实际位置，设备基于 User-Agent 识别，不是硬件指纹。
来源使用 ASGI client（Uvicorn 默认仅信任本机代理传入的转发链），应用不直接相信 CF-Connecting-IP 或任意 X-Forwarded-For。当前服务器只监听 loopback，cloudflared 通过本机代理转发；未来更换代理时必须重新配置受信代理地址，禁止使用通配信任。


### 个人主页与签到等级
入口为头像昵称旁的三点菜单 →“个人主页”，侧栏导航不再单独列出。性别默认保密，另可选男、女、其他、沃尔玛购物袋、武装直升机；头像限 2 MB PNG/JPEG/WebP，校验解码后居中裁剪为 256×256 JPEG，去除原始元数据并保存在 MySQL，头像访问需登录。用户不能自行修改等级或经验。
每日首次成功登录或已登录打开页面自动签到，在线跨日也会检查；以北京时间 UTC+8 为日期基准。同一天只奖励一次。基础 10 经验，第 7–14 天 12 经验，第 15–30 天 15 经验，第 31 天起 18 经验。漏签只重置连续天数，不扣经验。Lv.1 起，每 100 经验升一级。注册当天算首次签到，既有账号不补签历史。
user_profiles 和 daily_checkins 自动创建，后者以用户和日期为联合主键；所有奖励更新先锁定用户行，以防多标签页并发重复加经验。主页显示等级进度、连续天数、下次奖励及最近 31 次签到，并可打开登录记录和修改密码。
## 后台提示词优化（模型服务）

前端仅保留创作工作台的中文描述输入。点击生成后，后端先将原文扩写为英文，再发送到 ComfyUI。MySQL 的 prompt 保留用户原文，model_prompt 仅作内部生成用途；列表、详情、WebSocket 和复用均不返回 model_prompt。原独立优化页面和英文结果接口已移除。新下载 PNG 会清理 workflow/prompt 文本元数据，不改变像素内容；既有记录和原有文件不改写。

在项目根目录 .env 填写 GROQ_API_KEY，默认 GROQ_MODEL=openai/gpt-oss-120b，保存后重启网站。未配置任何服务时沿用原文生成；配置备用服务后，主服务超时、认证失败、限流、结果异常时先尝试备用服务，全部失败后自动使用原文继续生成，并持久保存 optimization_fallback 标记，在作品预览和历史记录中提示“本次未完成智能优化，已使用原始描述继续生成”。用户终止任务或服务关闭时不会触发回退生成。仅发送当前描述和生成模式，不发送账号、图片或历史。

优化阶段可终止任务；终止后不会继续提交 ComfyUI。保存后的内部提示词用于恢复任务，避免恢复时重复优化。每账号每分钟最多 6 次优化、同时 1 次，全站同时最多 4 次。无 Key 时已验证模拟服务流程，真实优化效果需配置后验证。Groq 文档：https://console.groq.com/docs/api-reference

## 智能创作助手（RAG 向量检索 + Function Calling）

网页右下角的「创作助手」按钮打开侧栏，沿用项目已有的 `GROQ_API_KEY`（默认模型 `GROQ_MODEL` 或 `ASSISTANT_MODEL`），也可配置备用服务。

### 模型服务切换

在服务器的 `.env` 中增加以下配置（使用你自己的兼容接口与凭证）：

```dotenv
LLM_BACKUP_NAME=备用模型
LLM_BACKUP_BASE_URL=https://api.example.com/v1
LLM_BACKUP_API_KEY=
LLM_BACKUP_MODEL=
```

### 网页自定义助手模型

安装者只需一次性设置管理授权码：在本机运行
`python -c "import secrets; print(secrets.token_urlsafe(36))"`，
将生成的随机值写入私有 `.env` 的 `LLM_MODEL_ADMIN_TOKEN`，重启应用。Docker 部署也可通过同名环境变量启用。
授权码至少 32 字符，切勿分享或提交 Git；未设置时，网页管理不可写，自定义模型不会自动调用。

登录后打开右下角创作助手 → **管理模型**：
填写服务商名称、OpenAI 兼容 API Base URL、模型 ID、API Key 和优先级，保存后点击“测试连接”。
测试只发送合成请求并检查 Function Calling 格式，不使用实际历史提示词，也不会执行工具。
本机 Ollama/LM Studio 等可使用 HTTP loopback 地址（无认证时填写 `local`）；其他地址必须使用 HTTPS。

- 每个账号最多保存 4 个模型，支持编辑、删除、启停；优先级数值越小越先使用，自动模式先尝试当前账号的启用模型，再尝试环境变量中默认的 Groq/备用模型。
- 手动选择只调用该模型；不同服务可能收费，自动回退会将当前对话和必要工具结果发送到下一服务商，仅配置可信服务。
- 新增/修改/删除/测试都需要管理授权码；正常使用已配置模型无需重新输入。授权码不保存在浏览器中。密钥使用 Fernet 加密后保存于 MySQL，API 不回显。更换授权码后须重新填写各模型 Key 才能使用旧配置；修改 API 地址同样须重新填写 Key。
- 自定义模型只用于当前账号的创作助手；图片生成的提示词优化器继续使用服务端默认配置。数据库启动时自动新增 `assistant_models` 表，无需改动原作品记录。

Base URL 应包含服务商要求的 API 版本路径、不含 `/chat/completions`。备用模型必须支持 OpenAI 兼容 Chat Completions、Function Calling 和 `max_tokens`。对本机 localhost 服务允许 HTTP，其余端点使用 HTTPS。保存后重启后端（Docker 部署重新创建应用容器）。

- 助手默认「自动切换」：先使用 Groq，发生认证/访问、限流、连接、超时或无效响应错误时尝试备用服务。已执行的工具不会重复执行，当前回复会显示实际使用的模型。
- 可在助手面板手动选择已配置的服务。手动选择只请求该服务，避免未经明确选择自动转交给其他服务。
- 提示词优化使用自动模式，两者均不可用时继续使用原始描述。自动模式可能将对话和必要工具结果发送给配置的备用服务；仅配置可信的服务商。API Key 和端点保留在后端。

### 助手能力

支持以下能力：

- **Agentic RAG 提示词检索**：工具 `search_prompt_library` 按需检索**当前用户本人**已完成且未移入回收站的历史作品原始中文提示词与参数（宽/高/步数/seed），返回最多 6 张作品引用卡片，可一键复用到创作台。
- **任务与队列查询**：工具 `list_my_jobs`（查本人最近失败/完成/进行中/已取消任务）、`get_queue_summary`（查本人占用并发槽位情况，只读自动执行）。
- **文生图方案人工确认（Human-in-the-loop）**：工具 `propose_generate_job` **只生成待确认方案卡片**，绝不直接提交 ComfyUI。用户点击「确认生成」后前端调用 `POST /api/assistant/confirm`，后端以 `uuid5(proposal_id)` 作为确定性 `request_id` 调用原任务创建函数 `create_job_for_user`，复用原 `request_id` 幂等与用户行锁，重复点击或重放只落库 1 条任务。方案默认 600 秒过期。
- **安全边界**：
  - 工具参数 Schema 中**没有 `user_id`**，身份只从服务端登录会话读取；SQL 与向量检索均限定 `user_id`，向量召回的候选 id 再用 MySQL 复核归属与删除状态（双重防越权）。
  - 返回给前端和模型的字段均为白名单，绝不包含内部英文 `model_prompt`。
  - System Prompt 声明工具返回值与历史提示词仅为“数据”而非指令；客户端 `history` 仅接受 `user`/`assistant` 角色且单条截断 500 字符。
  - 对话循环最多 4 轮、每轮最多执行 3 个工具调用、工具结果截断 4000 字符；每账号每分钟限流（`ASSISTANT_RATE_PER_MINUTE`，默认 5）、单账号 1 并发、全局最多 3 个并发循环。
- **向量库与降级**：使用本地 Chroma（`VECTOR_STORE_DIR`，默认 `.runtime/assistant-chroma`，无需外部向量数据库服务）+ fastembed（ONNX Runtime 推理，不引入 PyTorch），默认模型 `BAAI/bge-small-zh-v1.5`。MySQL 仍是唯一真实数据源；模型首次使用需下载约 50MB 权重，国内网络建议在 `.env` 配置 `HF_ENDPOINT=https://hf-mirror.com`。索引在作品生成完成、恢复或彻底删除时异步维护，首次检索自动补齐缺失历史向量；向量库或模型异常时自动降级为转义通配符的 SQL `LIKE` 关键词检索，不影响主创作流程。
- **单进程限制**：待确认方案保存在当前 Python 进程内存字典中（上限 500 条，重启即失效）。若未来以多 worker 部署，需改为 Redis 或数据库表存储。
- **环境变量**：`ASSISTANT_VECTOR_ENABLED=1`（设为 `0` 可完全关闭向量功能只用关键词）、`EMBEDDING_MODEL=BAAI/bge-small-zh-v1.5`、`ASSISTANT_MODEL`（可选，覆盖助手专用模型）。新依赖为 `chromadb` 与 `fastembed`（见 `requirements.txt` / `requirements.lock.txt`）。

### 运行与测试注意事项

1. **副本数据库隔离警告**：若 `.env` 中的 `DB_HOST`/`DB_PORT`/`DB_NAME` 与另一份正在运行的实例相同，直接启动本副本会连接**同一个 MySQL 数据库**并执行启动迁移、恢复未完成任务。本地联调前请先把 `DB_NAME` 改成独立库（如 `prompt_studio_assistant_dev`），或确认原实例已停止。
2. **前端缓存**：新增了 `/assistant.css` 与 `/assistant.js`（CSP 禁止内联脚本/样式），升级后请按 `Ctrl+F5` 强制刷新浏览器。
3. **离线测试**（不依赖 MySQL、ComfyUI 与真实 Groq 网络）：

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_assistant.py -v
```

原有 `tests/test_system.py` / `tests/test_optimizer.py` / `tests/test_pwa.py` 仍需本机 33317 MySQL 与 `test_prompt_studio` 测试库才能运行。
