# 生产镜像构建流程：安装锁定依赖，复制后端与前端，以普通用户运行单进程网站。模型和数据库不打入镜像。
# 选用包含 Python 的基础镜像；slim 体积较小，但不包含 GPU 模型或 ComfyUI。
FROM python:3.13-slim
# 设置容器工作目录，后续相对路径以此为起点。
WORKDIR /app
# 先复制依赖文件，使仅修改源码时能够复用依赖安装层。
COPY requirements.lock.txt /app/requirements.lock.txt
# 安装锁定版本；no-cache-dir 避免把 pip 下载缓存留在镜像中。
RUN pip install --no-cache-dir -r requirements.lock.txt
# 复制服务器 Python 代码与工作流。
COPY backend /app/backend
# 复制 HTML、CSS、JavaScript 和 PWA 静态资源。
COPY frontend /app/frontend
# 创建普通用户及可写作品/向量索引目录，降低进程使用 root 权限的范围。
RUN useradd --create-home studio && mkdir -p /app/storage /app/.runtime && chown -R studio:studio /app/storage /app/.runtime
# 后续进程使用 studio 用户身份运行。
USER studio
# 声明应用端口；这本身不会把端口发布到宿主机公网。
EXPOSE 8008
# 默认启动命令，数组形式不经过 shell；workers=1 与进程内任务去重方式配套。
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8008", "--workers", "1"]
