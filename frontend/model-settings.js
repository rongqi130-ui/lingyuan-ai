// Account-scoped model management. Secrets exist only in the open form, never in storage or URLs.
(() => {
  'use strict';
  const app = window.LingyuanApp;
  if (!app) return;
  const $ = id => document.getElementById(id);
  const dialog = $('model-settings-dialog'), form = $('model-settings-form');
  const message = $('model-settings-message'), list = $('model-settings-list');
  const token = $('model-admin-token'), key = $('model-key');
  let version = 0, editing = null, busy = false, enabled = false;
  const current = v => version === v && dialog.open;
  const say = text => { message.textContent = text; };
  const node = (tag, text, cls) => {
    const el = document.createElement(tag); el.textContent = text;
    if (cls) el.className = cls;
    return el;
  };
  function reset() {
    editing = null;
    $('model-name').value = ''; $('model-url').value = ''; $('model-id').value = '';
    key.value = ''; $('model-priority').value = '10'; $('model-enabled').checked = true;
    $('model-save').textContent = '添加模型';
  }
  function edit(model) {
    editing = model.id;
    $('model-name').value = model.name; $('model-url').value = model.base_url;
    $('model-id').value = model.model; key.value = '';
    $('model-priority').value = String(model.priority); $('model-enabled').checked = model.enabled;
    $('model-save').textContent = '保存修改';
    $('model-name').focus();
  }
  function setBusy(value) {
    busy = value;
    for (const el of [...form.elements, ...list.querySelectorAll('button')]) el.disabled = value || !enabled;
  }
  function action(label, fn) {
    const button = node('button', label, 'text-button');
    button.type = 'button'; button.onclick = fn;
    return button;
  }
  async function load(v) {
    const data = await app.api('/api/assistant/models');
    if (!current(v)) return;
    enabled = data.enabled;
    list.replaceChildren();
    form.hidden = !enabled;
    if (!enabled) {
      say('网页模型管理尚未启用。请安装者在 .env 设置 LLM_MODEL_ADMIN_TOKEN（至少 32 位随机字符）并重启。');
      setBusy(false); return;
    }
    for (const model of data.models) {
      const card = node('div', '', 'model-entry');
      card.append(node('strong', model.name),
        node('p', model.model + ' · 优先级 ' + model.priority + ' · ' + (model.enabled ? '已启用' : '已停用'), 'small muted'),
        node('p', model.base_url, 'small muted'));
      const actions = node('div', '', 'model-settings-actions');
      actions.append(action('编辑', () => edit(model)),
        action('测试连接', () => mutate('/' + model.id + '/test', 'POST', {}, false)),
        action('删除', () => { if (window.confirm('删除该自定义模型？')) mutate('/' + model.id, 'DELETE', {}, true); }));
      card.append(actions); list.append(card);
    }
    if (!data.models.length) list.append(node('p', '还没有自定义模型。', 'muted small'));
    setBusy(busy);
  }
  async function mutate(suffix, method, body, reload) {
    if (busy || !enabled) return;
    if (!token.value) { say('请输入管理授权码'); token.focus(); return; }
    const v = version;
    setBusy(true); say(reload ? '正在保存…' : '正在测试连接和工具调用…');
    try {
      const data = await app.api('/api/assistant/models' + suffix, {
        method, body: JSON.stringify(body), headers: {'X-Model-Admin-Token': token.value}
      });
      if (!current(v)) return;
      if (reload) {
        reset(); await load(v);
        if (!current(v)) return;
        window.dispatchEvent(new Event('lingyuan:modelchange'));
      }
      say(data.message || '操作成功');
    } catch (e) {
      if (current(v)) say(e.message || '操作失败');
    } finally {
      if (current(v)) { key.value = ''; setBusy(false); }
    }
  }
  form.onsubmit = event => {
    event.preventDefault();
    mutate(editing ? '/' + editing : '', editing ? 'PUT' : 'POST', {
      name: $('model-name').value, base_url: $('model-url').value, model: $('model-id').value,
      api_key: key.value, priority: Number($('model-priority').value), enabled: $('model-enabled').checked
    }, true);
  };
  $('model-reset').onclick = reset;
  function clear() {
    version++; token.value = ''; key.value = ''; enabled = false; busy = false;
    reset(); list.replaceChildren(); say(''); form.hidden = true;
  }
  $('model-settings-open').onclick = async () => {
    if (!app.getUser()) { app.toast('请先登录', true); return; }
    clear(); dialog.showModal(); say('正在加载…');
    const v = version;
    try { await load(v); if (current(v) && enabled) say(''); }
    catch(e) { if (current(v)) say(e.message || '加载失败'); }
  };
  $('model-settings-close').onclick = () => { clear(); dialog.close(); };
  dialog.addEventListener('cancel', clear);
  dialog.addEventListener('close', clear);
  window.addEventListener('lingyuan:userchange', () => {
    if (dialog.open) { clear(); dialog.close(); }
  });
})();
