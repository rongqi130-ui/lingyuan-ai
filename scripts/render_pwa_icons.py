"""Rasterize the repository's SVG logo for PWA icons (developer tool only).

Run with the existing local development Python + Playwright/Chrome.
No model credentials or external network are used.
"""
import base64
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
source = 'data:image/svg+xml;base64,' + base64.b64encode((ROOT / 'frontend/logo.svg').read_bytes()).decode()
output = ROOT / 'frontend/icons'
output.mkdir(exist_ok=True)
with sync_playwright() as p:
    browser = p.chromium.launch(channel='chrome', headless=True)
    page = browser.new_page()
    for size, maskable, name in [(192, False, 'icon-192.png'), (512, False, 'icon-512.png'), (512, True, 'maskable-512.png')]:
        data = page.evaluate('''async ({source, size, maskable}) => {
            const img = new Image(); img.src = source; await img.decode();
            const canvas = document.createElement('canvas'); canvas.width = canvas.height = size;
            const ctx = canvas.getContext('2d');
            ctx.fillStyle = '#111310'; ctx.fillRect(0, 0, size, size);
            const edge = maskable ? size * .14 : 0;
            ctx.drawImage(img, edge, edge, size - 2 * edge, size - 2 * edge);
            return canvas.toDataURL('image/png').split(',')[1];
        }''', {'source': source, 'size': size, 'maskable': maskable})
        (output / name).write_bytes(base64.b64decode(data))
    browser.close()
print('PWA icons rendered: 192, 512 and maskable 512.')
