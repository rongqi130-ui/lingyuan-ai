import ipaddress
import os
import re
import time
from functools import lru_cache
import httpx

def client_ip(request):
    # Use the ASGI peer resolved by Uvicorn's trusted proxy handling.
    # Never read arbitrary X-Forwarded-For or CF-Connecting-IP in the app.
    try:
        return str(ipaddress.ip_address(request.client.host))
    except (ValueError, AttributeError):
        return 'unknown'

@lru_cache(maxsize=1024)
def public_location(address, hour):
    if os.getenv('LOGIN_GEO_LOOKUP', '1') != '1':
        return '位置未知（IP 查询未启用）'
    try:
        with httpx.Client(timeout=2, trust_env=False) as client:
            response = client.get('https://ipwho.is/' + address,
                                  params={'fields': 'success,country,region,city', 'lang': 'zh-CN'})
            response.raise_for_status()
            data = response.json()
        if isinstance(data, dict) and data.get('success') is True:
            parts = list(dict.fromkeys(str(data[k]) for k in ('country', 'region', 'city') if data.get(k)))
            if parts:
                return (' · '.join(parts))[:240]
    except (httpx.HTTPError, ValueError, TypeError):
        pass
    return '位置未知（暂时无法查询）'

def location_for(address):
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return '位置未知'
    if ip.is_loopback:
        return '本机访问'
    if ip.is_private or ip.is_link_local:
        return '局域网 / 私有网络'
    if not ip.is_global:
        return '位置未知（非公网地址）'
    return public_location(address, int(time.time() // 3600))

def device_for(user_agent):
    ua = user_agent[:2048]
    if 'iPad' in ua:
        device = 'iPad / iPadOS'
    elif 'iPhone' in ua:
        device = 'iPhone / iOS'
    elif 'Android' in ua:
        device = ('手机' if 'Mobile' in ua else '平板') + ' / Android'
    elif 'Windows' in ua:
        device = '电脑 / Windows'
    elif 'Macintosh' in ua or 'Mac OS X' in ua:
        device = '电脑 / macOS'
    elif 'Linux' in ua:
        device = '电脑 / Linux'
    else:
        device = '未知设备'
    for name, pattern in [('Edge', r'Edg(?:A|iOS)?/([0-9.]+)'),
                          ('Opera', r'(?:OPR|Opera)/([0-9.]+)'),
                          ('Firefox', r'(?:Firefox|FxiOS)/([0-9.]+)'),
                          ('Chrome', r'(?:Chrome|CriOS)/([0-9.]+)'),
                          ('Safari', r'Version/([0-9.]+).*Safari')]:
        match = re.search(pattern, ua)
        if match:
            return device, name + ' ' + match.group(1)[:30]
    return device, '未知浏览器'
