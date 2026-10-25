# 登录记录辅助模块：从可信连接信息提取 IP，通过外部服务估算地区，解析 User-Agent 推测设备。
# 地区不是 GPS 定位，设备信息也可被客户端伪造，因此这些字段只能辅助用户识别登录活动。
import ipaddress
# 读取环境变量及系统信息；环境配置属于后端，不写进网页。
import os
import re
import time
from functools import lru_cache
# HTTP 客户端，用来请求 Groq、ComfyUI 或状态接口；异步路由里优先使用 AsyncClient。
import httpx

# 读取 Uvicorn 已处理的连接地址，不直接相信客户端可随意伪造的转发头。
def client_ip(request):
    # Use the ASGI peer resolved by Uvicorn's trusted proxy handling.
    # Never read arbitrary X-Forwarded-For or CF-Connecting-IP in the app.
    try:
        return str(ipaddress.ip_address(request.client.host))
    except (ValueError, AttributeError):
        return 'unknown'

# 查询公网 IP 的大致地区；hour 参与缓存键，实现按小时自然换新，外部服务失败不阻止登录。
@lru_cache(maxsize=1024)
def public_location(address, hour):
    if os.getenv('LOGIN_GEO_LOOKUP', '1') != '1':
        return '位置未知（IP 查询未启用）'
    try:
        with httpx.Client(timeout=2, trust_env=False) as client:
            response = client.get('https://ipwho.is/' + address,
                                  params={'fields': 'success,country,region,city', 'lang': 'zh-CN'})
            # 把 HTTP 4xx/5xx 转成异常，避免把错误响应当成正常结果继续处理。
            response.raise_for_status()
            data = response.json()
        if isinstance(data, dict) and data.get('success') is True:
            parts = list(dict.fromkeys(str(data[k]) for k in ('country', 'region', 'city') if data.get(k)))
            if parts:
                return (' · '.join(parts))[:240]
    except (httpx.HTTPError, ValueError, TypeError):
        pass
    return '位置未知（暂时无法查询）'

# 先区分本机、私有和公网地址；只有公网 IP 才交给外部地区查询服务。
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

# 根据 User-Agent 中的标志推测设备和浏览器；Edge 要先于 Chrome 匹配，因为它也包含 Chrome 标志。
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
