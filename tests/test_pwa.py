import json
from pathlib import Path
from PIL import Image
from test_system import client

ROOT = Path(__file__).resolve().parents[1]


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
