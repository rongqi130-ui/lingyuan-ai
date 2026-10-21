import configparser
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import pymysql
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / '.env')
HIDDEN = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0

def connect():
    return pymysql.connect(host=os.getenv('DB_HOST', '127.0.0.1'), port=int(os.getenv('DB_PORT', '33317')),
        user=os.getenv('DB_USER', 'prompt_studio'), password=os.getenv('DB_PASSWORD', ''),
        database=os.getenv('DB_NAME', 'prompt_studio'), connect_timeout=3)

def main():
    if not (ROOT / '.env').exists():
        raise RuntimeError('Run setup.cmd first, or configure .env from .env.example.')
    data = ROOT / '.runtime/mysql-data'
    owned = os.getenv('DB_HOST') == '127.0.0.1' and os.getenv('DB_PORT') == '33317' and (data / 'auto.cnf').exists()
    try:
        conn = connect()
    except pymysql.OperationalError as exc:
        if not owned or exc.args[0] != 2003:
            raise RuntimeError('Cannot connect to MySQL; check .env and the service.') from exc
        executable = Path(os.getenv('MYSQLD_PATH') or shutil.which('mysqld') or '')
        if not executable.is_file():
            raise RuntimeError('Set MYSQLD_PATH to mysqld.')
        with (ROOT / '.runtime/mysql.log').open('ab') as log:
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
            cursor.execute('SELECT @@server_uuid')
            if cursor.fetchone()[0] != config.get('auto', 'server-uuid'):
                raise RuntimeError('Unexpected database identity on port 33317.')
    conn.close()
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    import uvicorn
    print('Open http://127.0.0.1:8008/ in your browser. Ctrl+C stops the website.', flush=True)
    uvicorn.run('backend.main:app', host='127.0.0.1', port=8008, workers=1)

if __name__ == '__main__':
    main()
