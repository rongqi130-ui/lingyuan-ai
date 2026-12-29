'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../frontend/assistant.js'), 'utf8');
const appSource = fs.readFileSync(path.join(__dirname, '../frontend/app.js'), 'utf8');

function deferred() {
  let resolve, reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

function fixture() {
  const elements = new Map(), listeners = new Map(), chats = [], statuses = [], reused = [];
  class Element {
    constructor(tag) { this.tag = tag; this.children = []; this.textContent = ''; this.value = ''; this.hidden = false; this.disabled = false; }
    append(...nodes) { for (const n of nodes) { n.parent = this; this.children.push(n); } }
    remove() { if (this.parent) this.parent.children = this.parent.children.filter(n => n !== this); }
    replaceChildren() { this.children = []; }
    setAttribute() {}
    addEventListener() {}
    focus() {}
  }
  const get = id => {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  };
  let user = { id: 1 };
  const window = {
    LingyuanApp: {
      getUser: () => user,
      toast() {},
      reuse(job) { reused.push(job); },
      api() { const result = deferred(); statuses.push(result); return result.promise; },
      post(_url, payload) { const result = deferred(); chats.push({ ...result, payload }); return result.promise; },
    },
    addEventListener(name, fn) { listeners.set(name, fn); },
  };
  const document = { getElementById: get, createElement: tag => new Element(tag), querySelectorAll: () => [] };
  vm.runInNewContext(source, { window, document });
  return {
    chats, statuses, reused, get,
    change(next) { user = next; listeners.get('lingyuan:userchange')?.(); },
    send(message) { get('assistant-input').value = message; return get('assistant-form').onsubmit({ preventDefault() {} }); },
    text() { return get('assistant-messages').children.map(n => n.textContent).join(' '); },
  };
}

test('logout immediately clears the open assistant and unsent input', async () => {
  const f = fixture();
  const request = f.send('previous account prompt');
  f.get('assistant-input').value = 'unsent text';
  f.change(null);
  assert.equal(f.get('assistant-input').value, '');
  assert.equal(f.get('assistant-send').disabled, false);
  assert.ok(!f.text().includes('previous account prompt'));
  f.chats[0].resolve({ reply: 'stale reply' });
  await request;
  assert.ok(!f.text().includes('stale reply'));
});

test('old success/failure cannot change new conversation or re-enable its send button', async () => {
  for (const failure of [false, true]) {
    const f = fixture();
    const old = f.send('old message');
    f.change(null);
    f.change({ id: 1 }); // same user logging in again is still a new session
    const fresh = f.send('new message');
    assert.equal(f.chats.length, 2);
    assert.equal(f.chats[1].payload.history.length, 0);
    if (failure) f.chats[0].reject(new Error('old error'));
    else f.chats[0].resolve({ reply: 'old reply' });
    await old;
    assert.equal(f.get('assistant-send').disabled, true);
    assert.ok(!f.text().includes('old'));
    f.chats[1].resolve({ reply: 'new reply' });
    await fresh;
    assert.ok(f.text().includes('new reply'));
    assert.equal(f.get('assistant-send').disabled, false);
  }
});

test('delayed assistant status cannot overwrite guest status', async () => {
  const f = fixture();
  f.change({ id: 2 });
  assert.equal(f.statuses.length, 1);
  f.change(null);
  f.statuses[0].resolve({ configured: true, vector: { vector_enabled: true } });
  await Promise.resolve();
  assert.ok(f.get('assistant-status').textContent.includes('未登录'));
});

test('a stale 401 response cannot log out a newly authenticated account', async () => {
  // Extract the actual unified API function without initializing unrelated DOM controllers.
  const apiSource = appSource.slice(appSource.indexOf('async function api('), appSource.indexOf('function post('));
  const pending = deferred();
  const state = { authVersion: 1 };
  let logoutCount = 0;
  const api = vm.runInNewContext(apiSource + '\napi', {
    fetch: () => pending.promise, state, setUser: () => { logoutCount++; },
  });
  const result = api('/api/assistant/chat');
  state.authVersion++;
  pending.resolve({ ok: false, status: 401, json: async () => ({ detail: 'expired' }) });
  await assert.rejects(result, /expired/);
  assert.equal(logoutCount, 0);
  await assert.rejects(api('/api/assistant/chat'), /expired/);
  assert.equal(logoutCount, 1);
});

test('video reference uses video preview and reuses the full prompt, duration and first-frame URL', async () => {
  const f = fixture();
  const request = f.send('find a previous video');
  const prompt = 'a long original video prompt '.repeat(30);
  f.chats[0].resolve({reply: 'reference', refs: [{
    job_id:'vid', mode:'image_to_video', prompt, width:832, height:480,
    steps:35, seed:'42', frames:81, input_url:'/api/jobs/vid/input',
    thumbnail_url:'/api/jobs/vid/images/0'
  }]});
  await request;
  const card = f.get('assistant-messages').children.find(n => n.className === 'assistant-card');
  assert.equal(card.children[0].tag, 'video');
  const reuse = card.children.find(n => n.className === 'assistant-card-actions').children[0];
  reuse.onclick();
  assert.equal(f.reused[0].prompt, prompt);
  assert.equal(f.reused[0].frames, 81);
  assert.equal(f.reused[0].input_url, '/api/jobs/vid/input');
  f.change({id: 2});
  reuse.onclick();
  assert.equal(f.reused.length, 1);
});


test('configured providers become selectable, chosen provider is sent and fallback is shown', async () => {
  const f = fixture();
  f.change({id: 2});
  f.statuses[0].resolve({configured: true, providers: [
    {id:'groq', name:'Groq', model:'model-a'}, {id:'backup', name:'Backup', model:'model-b'}
  ], vector:{vector_enabled:false}});
  await new Promise(setImmediate);
  const select = f.get('assistant-provider');
  assert.equal(select.children.length, 3);
  assert.equal(select.disabled, false);
  select.value = 'backup';
  const reply = f.send('test backup');
  assert.equal(f.chats[0].payload.provider, 'backup');
  assert.equal(select.disabled, true);
  f.chats[0].resolve({reply:'ok', provider:{id:'backup', name:'Backup', model:'model-b'}, fallback:true});
  await reply;
  assert.ok(f.get('assistant-status').textContent.includes('已自动切换'));
  assert.equal(select.disabled, false);
  f.change(null);
  assert.equal(select.value, 'auto');
  assert.equal(select.disabled, true);
});
