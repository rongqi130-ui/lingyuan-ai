# 本地启动器：先检查项目专属 MySQL，再启动 FastAPI；此文件运行在你的电脑上，不在浏览器中执行。
import configparser
# 读取环境变量及系统信息；环境配置属于后端，不写进网页。
import os
# Path 用对象拼接和解析路径，避免手写不同系统的路径分隔符。
from pathlib import Path
import shutil
import subprocess
import sys
import time
import pymysql
from dotenv import load_dotenv

# 从当前源码文件定位项目根目录，不依赖用户在哪个目录执行命令。
ROOT = Path(__file__).resolve().parents[1]
# 读取本地 .env；默认不覆盖进程已有环境变量，所以服务器可用容器环境变量配置。
load_dotenv(ROOT / '.env')
HIDDEN = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0

# 按环境配置连接专属 MySQL；密码来自本地 .env，日志中不打印。
def connect():
    return pymysql.connect(host=os.getenv('DB_HOST', '127.0.0.1'), port=int(os.getenv('DB_PORT', '33317')),
        user=os.getenv('DB_USER', 'prompt_studio'), password=os.getenv('DB_PASSWORD', ''),
        database=os.getenv('DB_NAME', 'prompt_studio'), connect_timeout=3)

# 数据库未启动时仅启动已确认属于本项目的实例，然后以单 worker 启动网站。
def main():
    if not (ROOT / '.env').exists():
        raise RuntimeError('Run setup.cmd first, or configure .env from .env.example.')
    data = ROOT / '.runtime/mysql-data'
    # 自动启动仅限本机固定端口并存在项目数据标识的实例；远程数据库失败时不能擅自启动本机替代。
    owned = os.getenv('DB_HOST') == '127.0.0.1' and os.getenv('DB_PORT') == '33317' and (data / 'auto.cnf').exists()
    try:
        conn = connect()
    except pymysql.OperationalError as exc:
        # 只有连接失败且实例属于项目才尝试启动；密码错误等其他错误应修配置而不是另开数据库。
        if not owned or exc.args[0] != 2003:
            raise RuntimeError('Cannot connect to MySQL; check .env and the service.') from exc
        executable = Path(os.getenv('MYSQLD_PATH') or shutil.which('mysqld') or '')
        if not executable.is_file():
            raise RuntimeError('Set MYSQLD_PATH to mysqld.')
        with (ROOT / '.runtime/mysql.log').open('ab') as log:
            # Popen 启动子进程后立即返回；接下来必须检测是否真正就绪，不能把启动命令成功当作服务成功。
            process = subprocess.Popen([str(executable), '--no-defaults', f'--basedir={executable.parent.parent.as_posix()}',
                f'--datadir={data.as_posix()}', '--port=33317', '--bind-address=127.0.0.1', '--skip-mysqlx', '--console'],
                stdout=log, stderr=log, creationflags=HIDDEN)
        for _ in range(60):
            if process.poll() is not None:
                raise RuntimeError('MySQL failed; see .runtime/mysql.log')
            try:
                conn = connect()
                break
            except pymysql.OperationalError:
                time.sleep(.5)
        else:
            raise RuntimeError('MySQL startup timed out.')
    if owned:
        config = configparser.ConfigParser()
        config.read(data / 'auto.cnf')
        with conn.cursor() as cursor:
            # 读取数据库实例唯一标识，与本地 auto.cnf 对比，避免端口被其他 MySQL 占用时操作错库。
            cursor.execute('SELECT @@server_uuid')
            if cursor.fetchone()[0] != config.get('auto', 'server-uuid'):
                raise RuntimeError('Unexpected database identity on port 33317.')
    conn.close()
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    import uvicorn
    print('Open http://127.0.0.1:8008/ in your browser. Ctrl+C stops the website.', flush=True)
    uvicorn.run('backend.main:app', host='127.0.0.1', port=8008, workers=1)

# 仅直接运行脚本时启动；被其他模块 import 时不会自动执行入口。
if __name__ == '__main__':
    main()
