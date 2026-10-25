# 临时分享：只把网站 8008 端口转成 HTTPS 入口，不直接公开 MySQL 或 ComfyUI。
# 这里启动的子进程与网站任务不同；退出时只清理本次拥有的隧道及分享状态文件。
"""Run a temporary public HTTPS tunnel without exposing MySQL or ComfyUI."""
import msvcrt
# 读取环境变量及系统信息；环境配置属于后端，不写进网页。
import os
# Path 用对象拼接和解析路径，避免手写不同系统的路径分隔符。
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import time
# HTTP 客户端，用来请求 Groq、ComfyUI 或状态接口；异步路由里优先使用 AsyncClient。
import httpx

# 从当前源码文件定位项目根目录，不依赖用户在哪个目录执行命令。
ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / '.runtime'
ORIGIN = RUNTIME / 'share-origin.txt'
URL_FILE = ROOT / 'share-url.txt'
STOP = RUNTIME / 'share-stop'
HIDDEN = subprocess.CREATE_NO_WINDOW
PATTERN = r'https://[a-z0-9-]+\.trycloudflare\.com'

# 获取进程锁，检查网站状态，启动隧道并发布地址；停止标志或 Ctrl+C 会触发清理。
def main():
    RUNTIME.mkdir(exist_ok=True)
    if '--stop' in sys.argv:
        # 创建停止标记文件，分享主循环会看到它并结束；不直接杀掉网站或数据库。
        STOP.touch()
        print('Stop requested. Local website and ComfyUI remain running.', flush=True)
        return
    with (RUNTIME / 'share.lock').open('a+b') as lock:
        if lock.tell() == 0:
            lock.write(b'0')
            lock.flush()
        lock.seek(0)
        try:
            # Windows 非阻塞文件锁防止重复开启分享；已有进程持锁时直接提示正在运行。
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            print(URL_FILE.read_text(encoding='utf-8') if URL_FILE.exists() else 'Sharing is already starting.', flush=True)
            return
        STOP.unlink(missing_ok=True)
        ORIGIN.unlink(missing_ok=True)
        URL_FILE.write_text('Starting temporary sharing...\n',encoding='utf-8')
        tunnel = None
        try:
            with httpx.Client(timeout=4, trust_env=False) as client:
                try:
                    response = client.get('http://127.0.0.1:8008/api/health')
                    # 把 HTTP 4xx/5xx 转成异常，避免把错误响应当成正常结果继续处理。
                    response.raise_for_status()
                    health = response.json()
                    if 'database' not in health:
                        raise RuntimeError('Port 8008 is not the expected website.')
                except httpx.ConnectError:
                    with (RUNTIME / 'web-out.log').open('ab') as out, (RUNTIME / 'web-error.log').open('ab') as err:
                        web = subprocess.Popen([sys.executable,'-X','utf8','scripts/run_local.py'],cwd=ROOT,
                                                stdout=out,stderr=err,creationflags=HIDDEN)
                    for _ in range(60):
                        if web.poll() is not None:
                            raise RuntimeError('Website startup failed. See .runtime/web-error.log.')
                        try:
                            health=client.get('http://127.0.0.1:8008/api/health').json()
                            break
                        except httpx.HTTPError:
                            time.sleep(1)
                    else:
                        raise RuntimeError('Website startup timed out.')
                if not health.get('database'):
                    raise RuntimeError('MySQL is not ready. Start the local website first.')
                if not health.get('comfyui'):
                    print('ComfyUI is offline; start it before generating images.',flush=True)
            executable=RUNTIME/'cloudflared.exe'
            if not executable.is_file():
                raise RuntimeError('Missing .runtime/cloudflared.exe. See README.')
            tunnel=subprocess.Popen([str(executable),'tunnel','--no-autoupdate','--protocol','http2',
                '--url','http://127.0.0.1:8008'],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                text=True,encoding='utf-8',errors='replace',creationflags=HIDDEN)
            # 线程安全队列连接日志读取线程与主循环；避免主循环阻塞在 stdout.readline。
            lines=queue.Queue()
            # 专用线程持续读取子进程输出，通过线程安全队列交给主线程，避免主循环被日志读取阻塞。
            def reader():
                for line in tunnel.stdout:
                    lines.put(line)
            threading.Thread(target=reader,daemon=True).start()
            started=time.monotonic()
            url=None
            connected=False
            with (RUNTIME/'tunnel.log').open('w',encoding='utf-8') as log:
                while not STOP.exists():
                    if tunnel.poll() is not None:
                        raise RuntimeError('Tunnel exited. See .runtime/tunnel.log.')
                    try:
                        line=lines.get(timeout=.5)
                        log.write(line)
                        log.flush()
                    except queue.Empty:
                        line=''
                    match=re.search(PATTERN,line)
                    if match and not url:
                        url=match.group()
                        temporary=ORIGIN.with_suffix('.tmp')
                        temporary.write_text(url,encoding='utf-8')
                        # 先写 .part/临时文件再替换正式文件，降低读取到只写了一半内容的风险。
                        # 完整写好域名后再替换来源文件，后端不会读到半截临时域名。
                        temporary.replace(ORIGIN)
                    if 'Registered tunnel connection' in line:
                        connected=True
                    if url and connected and URL_FILE.read_text(encoding='utf-8').strip()!=url:
                        URL_FILE.write_text(url+'\n',encoding='utf-8')
                        print('Share this address: '+url,flush=True)
                        print('Keep this window open. Ctrl+C or stop-share.cmd ends public access.',flush=True)
                    if not connected and time.monotonic()-started>120:
                        raise RuntimeError('Tunnel could not connect within 120 seconds. Check the network and tunnel.log.')
        except KeyboardInterrupt:
            print('Stopping public access...',flush=True)
        finally:
            if tunnel and tunnel.poll() is None:
                tunnel.terminate()
                try:
                    tunnel.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    tunnel.kill()
            ORIGIN.unlink(missing_ok=True)
            STOP.unlink(missing_ok=True)
            URL_FILE.write_text('Sharing stopped. Run share.cmd to get a new link.\n',encoding='utf-8')
            lock.seek(0)
            msvcrt.locking(lock.fileno(),msvcrt.LK_UNLCK,1)

# 仅直接运行脚本时启动；被其他模块 import 时不会自动执行入口。
if __name__=='__main__':
    main()
