"""Initialize only a new, project-owned MySQL instance."""
import configparser
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import time
import pymysql

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / '.runtime'
DATA = RUNTIME / 'mysql-data'
PORT = 33317
HIDDEN = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0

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

if __name__ == '__main__':
    main()
