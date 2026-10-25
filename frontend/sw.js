// Service Worker 在独立上下文运行，不能直接访问页面 DOM。只缓存公开离线资源，不缓存 API 或私人作品。
'use strict';
// Cache only public offline assets. Never cache API responses, private media or accounts.
// 缓存使用项目专属前缀，升级清理时不能删除同源其他应用的缓存。
const CACHE_PREFIX = 'lingyuan-public-';
// 缓存版本号：修改离线资产策略时可升级版本，activate 阶段清除旧版本。
const CACHE_NAME = CACHE_PREFIX + 'v1';
// 明确列出可缓存的公开资源；不要把 /api/、头像、生成图片或视频加入这个数组。
const PUBLIC_ASSETS = ['/offline.html', '/offline.css', '/logo.svg', '/icons/icon-192.png', '/icons/icon-512.png', '/icons/maskable-512.png'];
// 首次安装预缓存离线页面和图标；waitUntil 告诉浏览器等待异步缓存完成。
self.addEventListener('install', event => {
  event.waitUntil(caches.open(CACHE_NAME).then(cache => cache.addAll(PUBLIC_ASSETS)));
});
// 激活时清理本项目旧缓存，并接管页面；安装时不强行跳过等待阶段。
self.addEventListener('activate', event => {
  event.waitUntil((async () => {
    const keys = await caches.keys();
    await Promise.all(keys.filter(key => key.startsWith(CACHE_PREFIX) && key !== CACHE_NAME).map(key => caches.delete(key)));
    await self.clients.claim();
  })());
});
// 只有收到页面明确发出的更新消息才 skipWaiting，避免刷新丢失未提交的输入。
self.addEventListener('message', event => {
  if (event.data?.type === 'ACTIVATE_UPDATE') self.skipWaiting();
});
// 拦截范围严格限定：同源 GET 的公开资源或应用首页；其他请求保持原有网络行为。
self.addEventListener('fetch', event => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== 'GET' || url.origin !== self.location.origin) return;
  // All API paths (including image/video downloads) go directly to the network.
  if (url.pathname.startsWith('/api/')) return;
  if (request.mode === 'navigate' && (url.pathname === '/' || url.pathname === '/index.html')) {
    event.respondWith((async () => {
      try {
        const response = await fetch(request);
        if (response.status < 500) return response;
      } catch { /* Offline fallback contains no user data. */ }
      return (await caches.open(CACHE_NAME)).match('/offline.html');
    })());
    return;
  }
  if (PUBLIC_ASSETS.includes(url.pathname)) {
    event.respondWith((async () => {
      try {
        const response = await fetch(request);
        if (response.ok && response.type === 'basic') {
          const cache = await caches.open(CACHE_NAME);
          // Response 的响应体通常只能消费一次，clone 后一份用于缓存，另一份返回浏览器。
          await cache.put(url.pathname, response.clone());
        }
        return response;
      } catch {
        const cached = await (await caches.open(CACHE_NAME)).match(url.pathname);
        return cached || Response.error();
      }
    })());
  }
});
