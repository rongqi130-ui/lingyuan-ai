# 更新记录

## 2026-12-28 · 智能创作助手（RAG 向量检索 + Function Calling）

- 新增网页右下角「创作助手」侧栏：支持自然语言查找本人历史提示词（带作品缩略图引用与一键复用）、查询任务状态与队列占用、生成文生图方案卡片。
- 接入 Groq Function Calling 工具循环（Agentic RAG）：提供 `search_prompt_library`、`list_my_jobs`、`get_queue_summary` 三个只读工具与 `propose_generate_job` 一个写提案工具；对话最多 4 轮、每轮最多 3 个工具调用，单账号每分钟默认限流 5 次、单账号 1 并发、全局 3 并发。
- 本地向量检索：采用 Chroma（`PersistentClient`）与 fastembed（ONNX Runtime，不依赖 PyTorch）+ `BAAI/bge-small-zh-v1.5` 中文向量模型；首次检索自动补齐历史已完成作品向量，作品完成/恢复/删除时同步更新索引；向量库或模型异常时自动降级为转义通配符的 SQL `LIKE` 检索，不阻断主创作流程。
- 安全与幂等闭环：写工具只生成 10 分钟有效期的待确认方案，必须由用户点击「确认生成」后才会提交；确认时以 `proposal_id` 推导 UUID5 作为原 `request_id` 调用复用后的 `create_job_for_user`，重复确认或并发重放只落库一条任务。工具参数不含 `user_id`，SQL 与向量结果均按会话身份过滤并经 MySQL 二次复核，不对外返回 `model_prompt`；历史消息角色与长度受限，System Prompt 声明工具返回数据不可作为指令执行。
- 部署适配：`requirements.txt` / `requirements.lock.txt` 新增 `chromadb`、`fastembed`（共锁定 97 个应用依赖）；生产镜像为 `studio` 用户预建 `/app/.runtime` 目录，`compose.production.yaml` 与本地 `compose.yaml` 均新增 `assistant-data` 持久卷保存向量索引与模型缓存，并支持助手相关环境变量透传。
- 说明同步：更新 `README.md`、`DEPLOYMENT.md`、本更新记录、PWA 清单 `manifest.webmanifest` 应用描述、FastAPI `/docs` 接口文档简介与 GitHub 仓库 About 说明。

验证记录：新增 `tests/test_assistant.py` 11 项离线测试全部通过（覆盖工具循环上限、跨用户隔离、未确认不落库、重复确认幂等、`model_prompt` 白名单、非法工具/JSON 参数容错、来源与 Content-Type 守卫、向量异常降级及真实 Chroma 索引读写）；`BAAI/bge-small-zh-v1.5` 模型下载与语义检索冒烟通过；前端脚本通过 `node --check`。原有依赖本机 MySQL 的集成测试与生产 Docker 构建本次尚未在真实环境重跑验证。

## 2026-10-25 · 中文学习注释

- 在后端、前端、启动脚本、测试与部署配置中补充中文注释，解释职责、关键语句和调用流程。
- 添加不同写法的适用案例：字典取值、事务提交、并发任务、缓存边界、异步响应版本与模型参数映射。
- 保留原有业务代码；JSON 工作流与 PWA 清单保持标准 JSON，相关解释放在读取和使用它们的代码旁。

## 2026-10-21 · 首次版本归档

- FastAPI、MySQL 与 ComfyUI 文生图、图生视频工作流。
- 中文提示词输入，后端英文提示词优化及失败回退。
- 注册登录、保持登录、密码修改、登录记录、个人资料与签到等级。
- 生成状态、终止任务、作品下载、历史记录与回收站。
- 安卓和 Windows 可安装 PWA，离线提示与受控更新。
- Docker Compose 生产部署、HTTPS 代理和部署操作指南。

本次归档仅包含源代码、示例配置、测试和文档，不包含真实密钥、数据库、用户作品、模型或本地运行环境。

验证记录：42 项 Python 测试、3 项 Service Worker 测试通过；已检查 Chrome 安装条件、移动布局、离线重连及私人接口不缓存。生产 Docker 部署和安卓真机安装尚未验证。
