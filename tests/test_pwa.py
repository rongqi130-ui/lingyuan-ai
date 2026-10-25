# PWA 接口测试：检查清单、图标尺寸、缓存响应头与离线页面；真机安装仍需单独验证。
import json
# Path 用对象拼接和解析路径，避免手写不同系统的路径分隔符。
from pathlib import Path
from PIL import Image
from test_system import client

# 从当前源码文件定位项目根目录，不依赖用户在哪个目录执行命令。
ROOT = Path(__file__).resolve().parents[1]


# 验证：PWA 文件可访问、图标正确以及 API 禁止缓存。使用 assert 检查实际结果是否符合这个目标。
def test_pwa_public_routes_headers_and_icons(client):
    manifest = client.get('/manifest.webmanifest')
    assert manifest.status_code == 200
    data = manifest.json()
    assert data['id'] == '/' and data['scope'] == '/' and data['display'] == 'standalone'
    assert data['start_url'] == '/#create'
    assert manifest.headers['cache-control'] == 'no-cache'
    worker = client.get('/sw.js')
    assert worker.status_code == 200 and worker.headers['service-worker-allowed'] == '/'
    assert worker.headers['cache-control'] == 'no-cache'
    for icon in data['icons']:
        assert client.get(icon['src']).status_code == 200
        size = tuple(map(int, icon['sizes'].split('x')))
        with Image.open(ROOT / 'frontend' / icon['src'].lstrip('/')) as image:
            assert image.size == size and image.format == 'PNG'
    assert client.get('/offline.html').status_code == 200
    assert client.get('/api/auth/me').headers['cache-control'] == 'no-store'
