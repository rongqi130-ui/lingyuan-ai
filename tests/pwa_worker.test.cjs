// 使用 Node 内置测试框架与 VM，模拟缓存、网络及生命周期；无需安装真实 PWA 就能检查缓存边界。
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const code = fs.readFileSync(path.join(__dirname, '../frontend/sw.js'), 'utf8');

// 在 Node VM 中模拟 Service Worker 环境，用可控网络和内存缓存测试行为，不访问真实用户数据。
function worker(network = async () => { throw new Error('Offline'); }) {
  const handlers = {}, stores = new Map();
  let claimed = 0, skipped = 0;
  const caches = {
    keys: async () => [...stores.keys()],
    delete: async key => stores.delete(key),
    open: async key => {
      if (!stores.has(key)) stores.set(key, new Map());
      const entries = stores.get(key);
      return {
        addAll: async urls => urls.forEach(url => entries.set(url, new Response(url === '/offline.html' ? 'Public offline page' : 'Public asset'))),
        put: async (url, response) => entries.set(url, response),
        match: async url => entries.get(url)?.clone(),
      };
    },
  };
  vm.runInNewContext(code, {
    self: {location: {origin: 'https://studio.example'}, addEventListener: (name, handler) => handlers[name] = handler,
      clients: {claim: async () => claimed++}, skipWaiting: () => skipped++},
    caches, URL, Response, fetch: network,
  });
  // 捕获 waitUntil 接收的 Promise 并等待，模拟浏览器等待生命周期任务完成。
  async function lifecycle(name) { let pending; handlers[name]({waitUntil: promise => pending = promise}); await pending; }
  // 模拟 fetch 事件；未调用 respondWith 表示 Service Worker 放行，由浏览器正常请求。
  function request(url, extra = {}) {
    let result;
    handlers.fetch({request: {method: 'GET', url: 'https://studio.example' + url, mode: 'cors', ...extra}, respondWith: response => result = response});
    return result;
  }
  return {handlers, stores, lifecycle, request, counters: () => ({claimed, skipped})};
}

test('only public assets cached; private APIs and uploads bypass service worker', async () => {
  const app = worker(); await app.lifecycle('install');
  for (const url of ['/api/auth/me', '/api/jobs', '/api/profile/avatar', '/api/jobs/1/images/0', '/api/jobs/1/input']) {
    assert.equal(app.request(url), undefined);
    assert.equal(app.request(url, {mode: 'navigate'}), undefined);
  }
  assert.equal(app.request('/api/jobs', {method: 'POST'}), undefined);
  assert.equal(app.request('/anything', {url: 'https://other.example/'}), undefined);
  for (const entries of app.stores.values()) for (const url of entries.keys()) assert.ok(!url.startsWith('/api/'));
  assert.equal(await (await app.request('/', {mode: 'navigate'})).text(), 'Public offline page');
  assert.equal(app.request('/unrelated', {mode: 'navigate'}), undefined);
});

test('activation cleans only own old caches; update activation requires message', async () => {
  const app = worker();
  app.stores.set('lingyuan-public-v0', new Map()); app.stores.set('unrelated-app', new Map());
  await app.lifecycle('install'); assert.equal(app.counters().skipped, 0);
  await app.lifecycle('activate');
  assert.ok(!app.stores.has('lingyuan-public-v0'));
  assert.ok(app.stores.has('unrelated-app')); assert.equal(app.counters().claimed, 1);
  app.handlers.message({data: {type: 'ACTIVATE_UPDATE'}}); assert.equal(app.counters().skipped, 1);
});

test('online page returned fresh; server failure gets offline explanation', async () => {
  const online = worker(async () => new Response('Latest website'));
  await online.lifecycle('install');
  assert.equal(await (await online.request('/', {mode: 'navigate'})).text(), 'Latest website');
  const down = worker(async () => new Response('upstream failed', {status: 502}));
  await down.lifecycle('install');
  assert.equal(await (await down.request('/', {mode: 'navigate'})).text(), 'Public offline page');
});
