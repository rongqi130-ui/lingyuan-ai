# 首次初始化：只允许创建全新的项目数据库目录，不允许覆盖已有数据。不要把初始化当作普通启动。
"""Initialize only a new, project-owned MySQL instance."""
import configparser
# 读取环境变量及系统信息；环境配置属于后端，不写进网页。
import os
# Path 用对象拼接和解析路径，避免手写不同系统的路径分隔符。
from pathlib import Path
# 安全随机数，适合密码盐和会话 token；不要用普通 random 生成登录凭证。
import secrets
import shutil
import socket
import subprocess
import time
import pymysql

# 从当前源码文件定位项目根目录，不依赖用户在哪个目录执行命令。
ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / '.runtime'
DATA = RUNTIME / 'mysql-data'
PORT = 33317
HIDDEN = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0

# 确认端口空闲和数据目录为空，再初始化数据库、创建专用账号并写入本地配置。
def main():
    if (ROOT / '.env').exists():
        print('Configuration already exists. Use start.cmd.')
        return
    executable = os.getenv('MYSQLD_PATH') or shutil.which('mysqld')
    if not executable:
        raise RuntimeError('Add mysqld to PATH or set MYSQLD_PATH.')
    executable = Path(executable).resolve()
    RUNTIME.mkdir(exist_ok=True)
    with socket.socket() as probe:
        if probe.connect_ex(('127.0.0.1', PORT)) == 0:
            raise RuntimeError('Port 33317 occupied; refusing to modify that instance.')
    if DATA.exists() and any(DATA.iterdir()):
        raise RuntimeError('Existing MySQL data found; refusing reinitialization. Inspect .runtime/mysql.log.')
    DATA.mkdir(exist_ok=True)
    args = [str(executable), '--no-defaults', f'--basedir={executable.parent.parent.as_posix()}', f'--datadir={DATA.as_posix()}']
    with (RUNTIME / 'mysql-initialize.log').open('ab') as log:
        subprocess.run(args + ['--initialize-insecure', '--console'], stdout=log, stderr=log, check=True, creationflags=HIDDEN)
    with (RUNTIME / 'mysql.log').open('ab') as log:
        # Popen 启动子进程后立即返回；接下来必须检测是否真正就绪，不能把启动命令成功当作服务成功。
        process = subprocess.Popen(args + [f'--port={PORT}', '--bind-address=127.0.0.1', '--skip-mysqlx', '--console'], stdout=log, stderr=log, creationflags=HIDDEN)
    for _ in range(60):
        if process.poll() is not None:
            raise RuntimeError('MySQL failed to start; see .runtime/mysql.log')
        try:
            conn = pymysql.connect(host='127.0.0.1', port=PORT, user='root', connect_timeout=2)
            break
        except pymysql.OperationalError:
            time.sleep(.5)
    else:
        raise RuntimeError('MySQL startup timed out.')
    cfg = configparser.ConfigParser()
    cfg.read(DATA / 'auto.cnf')
    root_password, password = secrets.token_urlsafe(40), secrets.token_urlsafe(32)
    with conn.cursor() as cursor:
        # 读取数据库实例唯一标识，与本地 auto.cnf 对比，避免端口被其他 MySQL 占用时操作错库。
        cursor.execute('SELECT @@server_uuid')
        if cursor.fetchone()[0] != cfg.get('auto', 'server-uuid'):
            raise RuntimeError('Unexpected database identity; refusing changes')
        cursor.execute('CREATE DATABASE prompt_studio CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci')
        cursor.execute('CREATE DATABASE test_prompt_studio CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci')
        cursor.execute("CREATE USER 'prompt_studio'@'localhost' IDENTIFIED BY %s", (password,))
        cursor.execute("GRANT ALL PRIVILEGES ON prompt_studio.* TO 'prompt_studio'@'localhost'")
        cursor.execute("GRANT ALL PRIVILEGES ON test_prompt_studio.* TO 'prompt_studio'@'localhost'")
        (RUNTIME / 'mysql-root.txt').write_text(root_password, encoding='utf-8')
        cursor.execute("ALTER USER 'root'@'localhost' IDENTIFIED BY %s", (root_password,))
    conn.close()
    config = (f'DB_HOST=127.0.0.1\nDB_PORT={PORT}\nDB_NAME=prompt_studio\nDB_USER=prompt_studio\nDB_PASSWORD={password}\n'
              'COMFY_URL=http://127.0.0.1:8188\nAPP_ORIGINS=http://127.0.0.1:8008,http://localhost:8008\nCOOKIE_SECURE=0\nJOB_TIMEOUT_SECONDS=1800\n'
              f'MYSQLD_PATH={executable.as_posix()}\n')
    (ROOT / '.env').write_text(config, encoding='utf-8')
    print('Isolated MySQL ready on 127.0.0.1:33317. Credentials saved locally, not printed.')
    print('Run start.cmd, then register your own website account.')

# 仅直接运行脚本时启动；被其他模块 import 时不会自动执行入口。
if __name__ == '__main__':
    main()
