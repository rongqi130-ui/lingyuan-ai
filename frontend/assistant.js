// 智能创作助手前端：仅使用同源外部脚本（符合 CSP script-src 'self'），所有文本经 textContent 渲染。
(() => {
  'use strict';
  const app = window.LingyuanApp;
  if (!app) return;

  const $ = (id) => document.getElementById(id);
  const panel = $('assistant-panel');
  const fab = $('assistant-fab');
  const closeBtn = $('assistant-close');
  const messagesEl = $('assistant-messages');
  const form = $('assistant-form');
  const input = $('assistant-input');
  const sendBtn = $('assistant-send');
  const statusEl = $('assistant-status');
  const providerSelect = $('assistant-provider');
  let providerReady = false;

  let history = [];
  let lastUserId;
  let conversationVersion = 0;
  let sending = false;
  const isCurrent = version => version === conversationVersion;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function scrollBottom() { messagesEl.scrollTop = messagesEl.scrollHeight; }

  function addBubble(role, text, pending = false) {
    const bubble = el('div', 'assistant-msg ' + role + (pending ? ' pending' : ''), text);
    messagesEl.append(bubble);
    scrollBottom();
    return bubble;
  }

  function renderRefs(refs) {
    const version = conversationVersion;
    for (const ref of refs.slice(0, 4)) {
      const card = el('div', 'assistant-card');
      if (ref.thumbnail_url) {
        const video = ref.mode === 'image_to_video';
        const media = el(video ? 'video' : 'img', 'assistant-ref-thumb');
        media.src = ref.thumbnail_url;
        if (video) { media.controls = true; media.preload = 'metadata'; media.playsInline = true; }
        else { media.alt = '历史参考作品缩略图'; media.loading = 'lazy'; }
        card.append(media);
      }
      card.append(el('div', 'assistant-card-meta', '参考作品 · ' + ref.width + ' × ' + ref.height + ' · 步数 ' + ref.steps));
      card.append(el('div', 'assistant-card-text', ref.prompt.length > 200 ? ref.prompt.slice(0, 200) + '…' : ref.prompt));
      const actions = el('div', 'assistant-card-actions');
      const reuseBtn = el('button', 'secondary-button', '复用到创作台');
      reuseBtn.type = 'button';
      reuseBtn.onclick = () => {
        if (!isCurrent(version)) return;
        app.reuse({ mode: ref.mode || 'text_to_image', prompt: ref.prompt, width: ref.width,
                    height: ref.height, steps: ref.steps, seed: ref.seed, frames: ref.frames || 49, input_url: ref.input_url });
      };
      actions.append(reuseBtn);
      card.append(actions);
      messagesEl.append(card);
    }
    scrollBottom();
  }

  function renderProposals(proposals) {
    const version = conversationVersion;
    for (const item of proposals) {
      const body = item.body || {};
      const card = el('div', 'assistant-card');
      card.append(el('div', 'assistant-card-meta', '待确认文生图方案（未提交）'));
      card.append(el('div', 'assistant-card-text', body.prompt || ''));
      const spec = body.width + ' × ' + body.height + ' · 步数 ' + body.steps + (body.seed != null ? ' · 编号 ' + body.seed : '');
      card.append(el('div', 'assistant-card-meta', spec));
      const actions = el('div', 'assistant-card-actions');
      const okBtn = el('button', 'primary-button', '确认生成');
      okBtn.type = 'button';
      const noBtn = el('button', 'secondary-button', '忽略');
      noBtn.type = 'button';
      const statusText = el('span', 'assistant-done', '');
      okBtn.onclick = async () => {
        if (!isCurrent(version)) return;
        okBtn.disabled = true; noBtn.disabled = true;
        try {
          const res = await app.post('/api/assistant/confirm', { proposal_id: item.proposal_id, approved: true });
          if (!isCurrent(version)) return;
          const jobId = res.job ? res.job.id.slice(0, 8) : '';
          card.querySelector('.assistant-card-meta').textContent = '方案已确认并提交';
          okBtn.remove(); noBtn.remove();
          statusText.textContent = '已提交到创作队列（编号 ' + jobId + '），可在「我的作品」查看进度';
          app.toast('创作任务已提交，生成需要一些时间');
        } catch (error) {
          if (!isCurrent(version)) return;
          okBtn.disabled = false; noBtn.disabled = false;
          app.toast(error.message || '提交失败，请稍后重试', true);
        }
      };
      noBtn.onclick = async () => {
        if (!isCurrent(version)) return;
        okBtn.disabled = true; noBtn.disabled = true;
        try { await app.post('/api/assistant/confirm', { proposal_id: item.proposal_id, approved: false }); } catch (e) { /* 忽略取消失败不影响本地隐藏 */ }
        if (!isCurrent(version)) return;
        okBtn.remove(); noBtn.remove();
        statusText.textContent = '已忽略此方案';
      };
      actions.append(okBtn, noBtn, statusText);
      card.append(actions);
      messagesEl.append(card);
    }
    scrollBottom();
  }

  function resetConversation(user) {
    conversationVersion++;
    history = [];
    sending = false;
    sendBtn.disabled = false;
    input.value = '';
    providerReady = false;
    providerSelect.replaceChildren();
    const autoOption = el('option', '', '自动切换');
    autoOption.value = 'auto';
    providerSelect.append(autoOption);
    providerSelect.value = 'auto';
    providerSelect.disabled = true;
    statusEl.textContent = user ? '正在检查助手状态…' : '未登录 · 登录后可检索你的个人提示词';
    messagesEl.replaceChildren();
    if (user) {
      addBubble('assistant', '你好，我是你的创作助手。我可以帮你找以前写过的提示词、查最近的失败任务，或者准备一份文生图方案供你确认。');
    } else {
      addBubble('assistant', '请先登录你的账号，我才能读取你的个人历史提示词并帮你准备生成任务。');
    }
  }

  function syncUser() {
    const user = app.getUser();
    const uid = user ? user.id : null;
    if (uid !== lastUserId) {
      lastUserId = uid;
      resetConversation(user);
    }
    return user;
  }

  function setOpen(open) {
    panel.hidden = !open;
    fab.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) {
      syncUser();
      refreshStatus();
      input.focus();
    }
  }

  async function refreshStatus() {
    const version = conversationVersion;
    if (!app.getUser()) { statusEl.textContent = '未登录 · 登录后可检索你的个人提示词'; return; }
    try {
      const s = await app.api('/api/assistant/status');
      if (!isCurrent(version)) return;
      const selected = providerSelect.value || 'auto';
      const choices = [el('option', '', '自动切换（主服务优先）')];
      choices[0].value = 'auto';
      for (const p of s.providers || []) {
        const option = el('option', '', p.name + ' · ' + p.model);
        option.value = p.id;
        choices.push(option);
      }
      providerSelect.replaceChildren();
      providerSelect.append(...choices);
      providerSelect.value = choices.some(o => o.value === selected) ? selected : 'auto';
      providerReady = !!s.configured;
      providerSelect.disabled = sending || !providerReady;
      statusEl.textContent = !s.configured ? '尚未配置模型，请点击管理模型' : s.vector?.vector_enabled ? '已配置 · 支持历史提示词语义检索' : '已配置 · 工具查询模式';
    } catch (e) {
      if (isCurrent(version)) statusEl.textContent = e.message || '状态检查失败';
    }
  }

  window.addEventListener('lingyuan:userchange', () => {
    syncUser();
    if (!panel.hidden) refreshStatus();
  });
  window.addEventListener('lingyuan:modelchange', () => {
    if (!panel.hidden) refreshStatus();
  });

  fab.onclick = () => setOpen(panel.hidden);
  closeBtn.onclick = () => setOpen(false);

  document.querySelectorAll('.assistant-chips button').forEach(btn => {
    btn.onclick = () => {
      syncUser();
      input.value = btn.getAttribute('data-prompt') || '';
      input.focus();
    };
  });

  form.onsubmit = async event => {
    event.preventDefault();
    if (sending) return;
    const user = syncUser();
    if (!user) { app.toast('请先登录后再使用创作助手', true); return; }
    const message = input.value.trim();
    if (!message) return;

    const version = conversationVersion;
    sending = true;
    sendBtn.disabled = true;
    providerSelect.disabled = true;
    input.value = '';
    addBubble('user', message);
    const pendingBubble = addBubble('assistant', '正在思考与调用工具…', true);
    try {
      const payloadHistory = history.slice(-6).map(t => ({ role: t.role, content: t.content.slice(0, 500) }));
      const data = await app.post('/api/assistant/chat', { message, history: payloadHistory, provider: providerSelect.value || 'auto' });
      if (!isCurrent(version)) return;
      pendingBubble.remove();
      addBubble('assistant', data.reply || '（模型未返回文字）');
      if (data.provider) statusEl.textContent = (data.fallback ? '已自动切换 · ' : '当前回复 · ') + data.provider.name + ' · ' + data.provider.model;
      if (Array.isArray(data.refs) && data.refs.length) renderRefs(data.refs);
      if (Array.isArray(data.proposals) && data.proposals.length) renderProposals(data.proposals);
      history.push({ role: 'user', content: message.slice(0, 500) }, { role: 'assistant', content: (data.reply || '').slice(0, 500) });
      history = history.slice(-6);
    } catch (error) {
      if (!isCurrent(version)) return;
      pendingBubble.remove();
      addBubble('assistant', '出错了：' + (error.message || '请求失败，请稍后重试'));
    } finally {
      if (isCurrent(version)) {
        sending = false;
        sendBtn.disabled = false;
        providerSelect.disabled = !providerReady;
        scrollBottom();
      }
    }
  };

  input.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      form.requestSubmit();
    }
  });

  syncUser();
})();
