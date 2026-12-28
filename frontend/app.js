// 前端业务入口：DOM 事件 → api/post → FastAPI → 更新 state 和界面。
// 学习顺序：api → 登录 → generate → watchJob/showJob → 历史/回收站 → 个人资料。
// 后端接口才是权限与数据规则的最终裁决者，前端校验主要用于及时反馈。
'use strict';
// 用一个短函数按 id 获取 DOM 元素；这里只是项目自定义助手，不是 jQuery。
const $ = (id) => document.getElementById(id);
// 集中保存页面状态；watchId/historyVersion/profileVersion 用来识别并忽略过期异步响应。
const state = { authVersion: 0, inputVersion: 0, profile: null, profileVersion: 0, user: null, job: null, page: 1, authMode: 'login', pendingGenerate: false, busy: false, socket: null, watchTimer: null, watchId: 0, toastTimer: null, historyVersion: 0 };
// 把后端状态编码映射成中文；存储用稳定编码，显示用可替换文案。
const labels = { optimizing: '正在优化描述', cancelling: '正在终止', cancelled: '已终止', queued: '队列中', submitting: '正在提交', running: '生成中', completed: '已完成', failed: '未完成' };
// 终态包括成功、失败、取消；到达终态后停止监听，但仍保留历史记录。
const terminal = (job) => ['completed', 'failed', 'cancelled'].includes(job.status);
const examples = [
  '一座被云海环绕的未来城市，日出时分，柔和的金色光线，广角镜头，电影质感，精细的建筑细节。',
  '一只银白色的小机器人站在雨后的街道上，霓虹灯倒映在水洼中，蓝紫色调，浅景深，电影摄影。',
  '一间安静的山间书房，巨大的落地窗外是雾中的森林，橡木书桌与一杯热茶，自然柔光，写实摄影。'
];
// 显示短时提示并清掉旧计时器，避免上一条提示的计时器提前隐藏新提示。
function toast(message, error = false) {
  clearTimeout(state.toastTimer); $('toast').textContent = message; $('toast').classList.toggle('error', error); $('toast').hidden = false;
  state.toastTimer = setTimeout(() => { $('toast').hidden = true; }, 5000);
}
// 统一请求入口：同源 Cookie 自动随请求发送；统一解析 JSON 与错误，不让各页面重复写错误处理。
async function api(path, options = {}) {
  const authVersion = state.authVersion;
  // await 等待网络结果；展开运算符 ... 合并选项，后面的同名字段覆盖前面的值。
  const response = await fetch(path, { credentials: 'same-origin', ...options, headers: { ...(options.body ? { 'Content-Type': 'application/json' } : {}), ...options.headers } });
  let data;
  try { data = await response.json(); } catch { throw new Error('服务返回异常，请稍后重试'); }
  if (!response.ok) {
    if (response.status === 401 && !path.includes('/auth/') && authVersion === state.authVersion) setUser(null);
    const message = Array.isArray(data.detail) ? '输入格式不正确，请检查用户名、密码或生成参数' : data.detail || '请求失败，请稍后重试';
    throw Object.assign(new Error(message), { status: response.status });
  }
  return data;
}
// 把 JavaScript 对象序列化为 JSON 发给后端；JSON.stringify 是 JSON 编码，不是 HTML 或 shell 转义。
function post(path, data = {}) { return api(path, { method: 'POST', body: JSON.stringify(data) }); }
// 更新当前身份；退出或切换账号时清空作品、首帧和旧请求版本，避免旧账号数据留在界面。
function setUser(user) {
  closeAccountMenu();
  const prior = state.user;
  const identityChanged = prior?.id !== user?.id;
  if (identityChanged) state.authVersion++;
  state.user = user;
  $('user-name').textContent = user?.username || '访客';
  $('avatar').textContent = user ? user.username[0].toUpperCase() : '访';
  $('user-subtitle').textContent = user ? '个人创作空间' : '登录后保存你的创作';
  $('login-history-button').hidden = !user;
  $('logout-button').hidden = !user; $('password-button').hidden = !user;
  $('save-hint').textContent = user ? '生成结果会自动保存至「我的作品」' : '登录后，作品将自动保存至个人历史';
  if (!user || (prior && prior.id !== user.id)) {
    $('login-history-dialog').close(); $('login-records').replaceChildren(); loginRecordsVersion++;
    profileAvatarData = null; profileRemoveAvatar = false; profileEditVersion++; profileDirty = false;
    $('profile-save-error').textContent = ''; $('profile-error').textContent = ''; $('profile-guest').hidden = Boolean(user);
    state.profile = null; state.profileVersion++; $('profile-content').hidden = true; $('profile-form').reset();
    if (identityChanged) {
      state.busy = false; state.pendingGenerate = false;
      $('generate-button').disabled = false; $('generate-label').textContent = isVideo() ? '生成视频' : '生成图像';
      $('prompt').value = ''; updatePromptCount();
      $('profile-save').disabled = false;
      for (const id of ['profile-avatar-file', 'profile-gender', 'profile-remove-avatar']) $(id).disabled = false;
      state.deleteJob = null; $('delete-dialog').close();
      $('confirm-delete').disabled = false; $('cancel-delete').disabled = false;
    }
    clearInput(); stopWatching(); state.job = null; state.historyVersion++; $('history-grid').replaceChildren(); resetPreview();
  }
  if (identityChanged) window.dispatchEvent(new Event('lingyuan:userchange'));
  if (user) refreshProfile();
}
// 清理预览，暂停视频并移除 src，防止旧视频继续播放或被误认为新结果。
function resetPreview() {
  $('optimization-warning').hidden = true;
  $('stop-generation').hidden = true;
  $('result-video').pause(); $('result-video').removeAttribute('src'); $('result-video').load(); $('result-video').hidden = true;
  $('empty-preview').hidden = false; $('result-image').hidden = true; $('result-image').removeAttribute('src');
  $('generation-status').hidden = true; $('download-button').hidden = true; $('reuse-button').hidden = true;
  $('result-details').hidden = true; $('preview-meta').textContent = '你的下一幅作品，从这里开始';
  $('result-caption').textContent = '生成后可查看原图与下载';
}
// 判断当前哈希路由是否为作品列表或回收站，用于决定是否刷新列表。
function collectionOpen() { return ['#history', '#trash'].includes(location.hash); }
// 用 URL 的 # 部分切换视图，不重新加载整页；权限仍由后端检查，隐藏页面不等于安全隔离。
function route() {
  closeAccountMenu();
  if (location.hash === '#optimize') window.history.replaceState(null, '', '#create');
  const profile = location.hash === '#profile';
  $('profile-view').hidden = !profile; $('profile-guest').hidden = Boolean(state.user);
  if (profile && state.user) refreshProfile();
  const trash = location.hash === '#trash';
  const history = collectionOpen();
  const title = profile ? '个人主页' : trash ? '回收站' : history ? '我的作品' : '创作工作台';
  const collection = trash ? 'trash' : 'history';
  if (state.collection !== collection) { state.page = 1; state.collection = collection; }
  $('create-view').hidden = history || profile; $('history-view').hidden = !history;
  for (const [id, selected] of [['nav-create', !history && !profile], ['nav-history', history && !trash], ['nav-trash', trash]]) {
    $(id).classList.toggle('active', selected); $(id).setAttribute('aria-current', selected ? 'page' : 'false');
  }
  $('breadcrumb-current').textContent = title;
  $('history-title').textContent = trash ? '回收站。' : '我的作品。';
  $('history-view').querySelector('.eyebrow').textContent = trash ? 'RECYCLE / 03' : 'COLLECTION / 02';
  $('history-empty').querySelector('h2').textContent = trash ? '回收站是空的' : '你的创作收藏夹';
  $('refresh-history').textContent = trash ? '刷新回收站' : '刷新作品';
  document.title = title + ' · 灵元造境 AI';
  if (history) loadHistory();
}
// 打开原生 dialog 登录弹窗，并把键盘焦点移到用户名输入框。
function openAuth(mode = 'login') {
  setAuthMode(mode); $('auth-error').textContent = ''; $('password').value = '';
  if (!$('auth-dialog').open) $('auth-dialog').showModal();
  $('username').focus();
}
// 切换登录/注册文案和密码自动填充类型，两种流程共用同一个表单。
function setAuthMode(mode) {
  state.authMode = mode;
  const registration = mode === 'register';
  $('login-tab').classList.toggle('active', !registration); $('register-tab').classList.toggle('active', registration);
  $('login-tab').setAttribute('aria-pressed', String(!registration)); $('register-tab').setAttribute('aria-pressed', String(registration));
  $('auth-title').textContent = registration ? '开启你的创作空间' : '欢迎回到灵元造境 AI';
  $('auth-subtitle').textContent = registration ? '创建账号，收藏每一次想象。' : '登录，继续你的下一次想象。';
  $('auth-submit').textContent = registration ? '注册并开始创作' : '登录';
  $('password').autocomplete = registration ? 'new-password' : 'current-password'; $('auth-error').textContent = '';
}
// 绑定 auth-form 的 submit 事件；注册回调后，用户操作时才执行处理逻辑。
$('auth-form').addEventListener('submit', async (event) => {
  event.preventDefault(); $('auth-submit').disabled = true; $('auth-error').textContent = '';
  try {
    const user = await post(`/api/auth/${state.authMode}`, { username: $('username').value.trim(), password: $('password').value, remember_me: $('remember-me').checked });
    setUser(user); $('auth-dialog').close(); $('password').value = ''; toast(`欢迎，${user.username}`);
    if (user.remember_me) {
      $('remember-details').textContent = '此浏览器将保持登录至 ' + new Date(user.expires_at).toLocaleString('zh-CN') + '。';
      await new Promise(resolve => { $('remember-dialog').addEventListener('close', resolve, {once: true}); $('remember-dialog').showModal(); });
    }
    if (state.pendingGenerate) { state.pendingGenerate = false; await generate(); } else if (collectionOpen()) loadHistory();
  } catch (error) { $('auth-error').textContent = error.message; }
  finally { $('auth-submit').disabled = false; }
});
// 绑定 login-tab 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('login-tab').onclick = () => setAuthMode('login'); $('register-tab').onclick = () => setAuthMode('register');
// 绑定 close-auth 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('close-auth').onclick = () => { state.pendingGenerate = false; $('auth-dialog').close(); };
// 绑定 auth-dialog 的 cancel 事件；注册回调后，用户操作时才执行处理逻辑。
$('auth-dialog').addEventListener('cancel', () => { state.pendingGenerate = false; });
// 隐藏三点菜单并同步 aria-expanded，让辅助技术知道菜单已关闭。
function closeAccountMenu() {
  $('account-menu').hidden = true; $('account-more').setAttribute('aria-expanded', 'false');
}
// 切换菜单显示；打开后主动移动焦点，便于键盘操作。
function toggleAccountMenu() {
  const open = $('account-menu').hidden;
  $('account-menu').hidden = !open; $('account-more').setAttribute('aria-expanded', String(open));
  if (open) $('account-profile').focus();
}
// 绑定 account-button 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('account-button').onclick = () => { if (!state.user) openAuth(); else toggleAccountMenu(); };
// 绑定 account-more 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('account-more').onclick = toggleAccountMenu;
// 绑定 account-profile 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('account-profile').onclick = () => { closeAccountMenu(); location.hash = '#profile'; };
document.addEventListener('click', event => { if (!event.target.closest('.account-area')) closeAccountMenu(); });
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && !$('account-menu').hidden) { closeAccountMenu(); $('account-more').focus(); }
});
document.addEventListener('focusin', event => { if (!event.target.closest('.account-area')) closeAccountMenu(); });
// 绑定 toggle-password 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('toggle-password').onclick = () => {
  const show = $('password').type === 'password'; $('password').type = show ? 'text' : 'password';
  $('toggle-password').textContent = show ? '隐藏' : '显示'; $('toggle-password').setAttribute('aria-label', show ? '隐藏密码' : '显示密码');
};
// 绑定 logout-button 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('logout-button').onclick = async () => {
  closeAccountMenu();
  try { await post('/api/auth/logout'); setUser(null); route(); toast('已退出登录'); } catch (error) { toast(error.message, true); }
};
// 更新中文描述长度计数；前端只是提示，后端仍独立检查长度与空白输入。
function updatePromptCount() { $('prompt-count').textContent = `${$('prompt').value.length} / 3000`; }
// 绑定 prompt 的 input 事件；注册回调后，用户操作时才执行处理逻辑。
$('prompt').addEventListener('input', updatePromptCount);
// 绑定 example-button 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('example-button').onclick = () => { $('prompt').value = examples[Math.floor(Math.random() * examples.length)]; updatePromptCount(); $('prompt').focus(); };
document.querySelectorAll('input[name="ratio"]').forEach((input) => input.addEventListener('change', () => { $('output-spec').textContent = input.value.replace(',', ' × ') + ' · 1 张'; }));
// 绑定 generate-form 的 submit 事件；注册回调后，用户操作时才执行处理逻辑。
$('generate-form').addEventListener('submit', (event) => { event.preventDefault(); generate(); });
document.addEventListener('keydown', (event) => { if ((event.ctrlKey || event.metaKey) && event.key === 'Enter' && !$('create-view').hidden && !document.querySelector('dialog[open]')) { event.preventDefault(); $('generate-form').requestSubmit(); } });
// 读取创作模式；统一封装判断，避免到处重复比较字符串。
function isVideo() { return $('mode').value === 'image_to_video'; }
// 清空首帧数据和预览，防止切换账号后继续引用旧图片。
function clearInput() {
  state.inputVersion++; state.inputData = null; $('input-image').value = '';
  $('input-preview').hidden = true; $('input-preview').removeAttribute('src');
}
// 用户看到质量档位，后端使用采样步数。新增档位时必须同步后端 Generate 的预设规则。
const qualitySteps = {text_to_image: {fast: 6, standard: 8, detailed: 12}, image_to_video: {fast: 20, standard: 35, detailed: 45}};
// 根据图像/视频模式更新可选尺寸、质量档位和界面说明；defaults=false 用于保留用户当前选择。
function setMode(defaults = true) {
  const video = isVideo();
  $('video-input').hidden = !video; document.querySelector('.ratios').hidden = video;
  $('generate-label').textContent = video ? '生成视频' : '生成图像';
  $('steps').max = video ? '50' : '30';
  if (defaults) $('quality').value = 'standard';
  if ($('quality').value !== 'original') $('steps').value = qualitySteps[$('mode').value][$('quality').value];
  $('steps-hint').textContent = '更细致通常需要更久，不保证效果一定更好';
  document.querySelector('.model-card strong').textContent = video ? 'Wan Image to Video' : 'Z-Image Turbo';
  document.querySelector('.model-card > span:last-child').textContent = video ? '图生视频 · 让静态画面动起来' : '文生图 · 轻量快速生成';
  $('output-spec').textContent = video ? '832 × 480 · 约 ' + $('duration').value + ' 秒 / MP4' : document.querySelector('input[name="ratio"]:checked').value.replace(',', ' × ') + ' · 1 张';
}
// 绑定 mode 的 change 事件；注册回调后，用户操作时才执行处理逻辑。
$('mode').addEventListener('change', () => { clearInput(); setMode(); });
// 绑定 quality 的 change 事件；注册回调后，用户操作时才执行处理逻辑。
$('quality').addEventListener('change', () => setMode(false));
// 绑定 duration 的 change 事件；注册回调后，用户操作时才执行处理逻辑。
$('duration').addEventListener('change', () => setMode(false));
// 绑定 variation 的 change 事件；注册回调后，用户操作时才执行处理逻辑。
$('variation').addEventListener('change', () => {
  const fixed = $('variation').value === 'fixed';
  $('seed-field').hidden = !fixed; $('seed').required = fixed;
  if (!fixed) $('seed').value = '';
});
// 将 FileReader 回调包装为 Promise，以便调用处用 await；返回 data URL，上传时只取逗号后的 Base64。
function readFile(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader(); reader.onload = () => resolve(reader.result); reader.onerror = () => reject(new Error('图片读取失败')); reader.readAsDataURL(file);
  });
}
// 绑定 input-image 的 change 事件；注册回调后，用户操作时才执行处理逻辑。
$('input-image').addEventListener('change', async () => {
  const version = ++state.inputVersion;
  const file = $('input-image').files[0];
  state.inputData = null; $('input-preview').hidden = true;
  if (!file) return;
  if (!['image/png', 'image/jpeg', 'image/webp'].includes(file.type) || file.size > 10 * 1024 * 1024) { clearInput(); toast('请选择不超过 10 MB 的 PNG、JPEG 或 WebP 图片', true); return; }
  try { const data = await readFile(file); if (version !== state.inputVersion || $('input-image').files[0] !== file) return; state.inputData = data.split(',')[1]; $('input-preview').src = data; $('input-preview').hidden = false; }
  catch (error) { if (version === state.inputVersion) toast(error.message, true); }
});
// 检查表单与登录，构造生成请求并开始监听；这里仅提交中文输入，英文优化完全由后端完成。
async function generate() {
  if (state.busy || !$('generate-form').reportValidity()) return;
  if (!$('prompt').value.trim()) { $('prompt').focus(); toast('先写下你想生成的画面', true); return; }
  if (!state.user) { state.pendingGenerate = true; openAuth(); return; }
  if (isVideo() && !state.inputData) { toast('请先上传首帧图片', true); return; }
  const authVersion = state.authVersion;
  state.busy = true; $('generate-button').disabled = true; $('generate-label').textContent = '正在提交';
  try {
    const [width, height] = isVideo() ? [832, 480] : document.querySelector('input[name="ratio"]:checked').value.split(',').map(Number);
    // request_id 是本次提交标识，可用于后端幂等检查；当前每次调用都新建 UUID。
    // 若增加网络重试，同一次提交应复用 UUID；重新生成一幅新作品则应该生成新 UUID。
    const job = await post('/api/jobs', { request_id: crypto.randomUUID(), mode: $('mode').value, quality: $('quality').value === 'original' ? null : $('quality').value, duration_seconds: Number($('duration').value), input_image: isVideo() ? state.inputData : null, prompt: $('prompt').value.trim(), width, height, steps: Number($('steps').value), seed: $('variation').value === 'random' || $('seed').value === '' ? null : Number($('seed').value) });
    if (authVersion !== state.authVersion) return;
    showJob(job); watchJob(job.id); toast('任务已提交，生成后会自动保存');
  } catch (error) {
    if (authVersion === state.authVersion) { toast(error.message, true); if (error.status === 401) openAuth(); }
  } finally {
    if (authVersion === state.authVersion) { state.busy = false; $('generate-button').disabled = false; $('generate-label').textContent = isVideo() ? '生成视频' : '生成图像'; }
  }
}
// 根据服务器任务状态刷新预览、下载和取消按钮；只有 completed 且有输出文件才显示结果。
function showJob(job) {
  $('optimization-warning').hidden = !job.optimization_fallback;
  $('stop-generation').hidden = terminal(job);
  $('stop-generation').disabled = job.status === 'cancelling';
  $('stop-generation').textContent = job.status === 'cancelling' ? '正在终止…' : '终止生成';
  state.job = job; $('empty-preview').hidden = true; $('preview-meta').textContent = `${job.width} × ${job.height} · ${labels[job.status] || job.status}`;
  const video = job.mode === 'image_to_video';
  const complete = job.status === 'completed' && job.images.length > 0;
  $('generation-status').hidden = complete; $('result-image').hidden = !complete || video;
  $('result-video').hidden = !complete || !video;
  if (!complete || !video) { $('result-video').pause(); $('result-video').removeAttribute('src'); $('result-video').load(); }
  $('preview-title').textContent = video ? '视频预览' : '图像预览';
  $('download-button').textContent = video ? '下载视频' : '下载原图';
  $('download-button').hidden = !complete; $('reuse-button').hidden = false;
  $('result-details').hidden = false; $('result-details').textContent = job.prompt;
  $('result-caption').textContent = `画面编号 ${job.seed}` + (video ? ` · 约 ${Math.round((job.frames || 49) / 16)} 秒` : '');
  if (complete && video) {
    if ($('result-video').getAttribute('src') !== job.images[0].url) $('result-video').src = job.images[0].url;
    $('download-button').href = job.images[0].url + '?download=true';
  } else if (complete) {
    if ($('result-image').getAttribute('src') !== job.images[0].url) $('result-image').src = job.images[0].url;
    $('result-image').alt = job.prompt; $('download-button').href = job.images[0].url + '?download=true';
  } else {
    $('result-image').removeAttribute('src'); $('job-status-label').textContent = labels[job.status] || '处理中';
    $('job-message').textContent = job.message; $('job-progress').value = job.progress;
    $('job-progress').hidden = terminal(job); $('generation-status').classList.toggle('failed', job.status === 'failed');
    $('job-description').textContent = ['failed', 'cancelled'].includes(job.status) ? '记录已保留，可复用参数重新生成' : '无需停留在此页面，任务与结果会自动保存';
    $('job-percent').textContent = ['failed', 'cancelled'].includes(job.status) ? '本次未生成图片' : job.progress ? `${job.progress}% · 采样进度` : '等待服务处理，首次加载模型可能较慢';
  }
}
// 向服务器表达取消意愿，等待状态更新；收到响应不代表 GPU 已经停止。
async function stopGeneration(job, button) {
  if (!job || terminal(job) || button.disabled) return;
  const authVersion = state.authVersion;
  button.disabled = true;
  try {
    const result = await post('/api/jobs/' + job.id + '/cancel');
    if (authVersion !== state.authVersion) return;
    if (state.job?.id === job.id) { showJob(result); if (!terminal(result)) watchJob(job.id); }
    if (collectionOpen()) loadHistory();
    toast(terminal(result) ? '任务已经结束' : '已请求终止，正在等待生成服务确认');
  } catch (error) { if (authVersion === state.authVersion) { toast(error.message, true); button.disabled = false; } }
}
// 绑定 stop-generation 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('stop-generation').onclick = () => stopGeneration(state.job, $('stop-generation'));
// 绑定 remember-ok 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('remember-ok').onclick = () => $('remember-dialog').close();
// 绑定 password-button 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('password-button').onclick = () => { closeAccountMenu(); $('password-form').reset(); $('password-error').textContent = ''; $('password-dialog').showModal(); };
// 绑定 close-password 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('close-password').onclick = () => $('password-dialog').close();
// 绑定 password-dialog 的 cancel 事件；注册回调后，用户操作时才执行处理逻辑。
$('password-dialog').addEventListener('cancel', event => { if ($('password-submit').disabled) event.preventDefault(); });
// 绑定 password-form 的 submit 事件；注册回调后，用户操作时才执行处理逻辑。
$('password-form').addEventListener('submit', async event => {
  event.preventDefault(); $('password-error').textContent = '';
  if ($('new-password').value !== $('confirm-password').value) { $('password-error').textContent = '两次输入的新密码不一致'; return; }
  $('password-submit').disabled = true; $('close-password').disabled = true;
  try {
    await post('/api/auth/password', {current_password: $('current-password').value, new_password: $('new-password').value, confirm_password: $('confirm-password').value});
    $('password-form').reset(); $('password-dialog').close(); setUser(null); route(); openAuth();
    toast('密码已修改，请使用新密码重新登录');
  } catch (error) {
    $('password-error').textContent = error.message;
    if (error.status === 401) { $('password-dialog').close(); setUser(null); route(); openAuth(); }
  } finally { $('password-submit').disabled = false; $('close-password').disabled = false; }
});
// 绑定 result-image 的 error 事件；注册回调后，用户操作时才执行处理逻辑。
$('result-image').addEventListener('error', () => { $('result-caption').textContent = '图片加载失败，请重新登录或检查文件存储'; });
// 增加监听版本号并关闭旧连接/计时器，使旧任务的迟到消息失效。
function stopWatching() {
  state.watchId++; clearTimeout(state.watchTimer);
  if (state.socket) { state.socket.onclose = null; state.socket.close(); state.socket = null; }
}
// 先用 WebSocket 获取进度，连接多次失败后改为 HTTP 轮询；两种方式读取同一份任务状态。
function watchJob(id) {
  stopWatching(); const version = state.watchId; let retries = 0;
  const active = () => version === state.watchId && state.user;
  const update = (job) => { if (!active()) return; showJob(job); if (terminal(job)) { stopWatching(); if (collectionOpen()) loadHistory(); } };
  // 轮询兜底：请求完成后再安排下一次，避免 setInterval 在网络很慢时堆积并发请求。
  async function poll() {
    if (!active()) return;
    try { update(await api(`/api/jobs/${id}`)); } catch (error) { if (!active()) return; if (error.status === 401 || error.status === 404) { stopWatching(); toast(error.message, true); return; } }
    if (active()) state.watchTimer = setTimeout(poll, 3000);
  }
  // 建立当前网站同源 WebSocket；HTTPS 页面必须使用 wss，避免浏览器拦截混合内容。
  function connect() {
    if (!active()) return;
    const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/api/jobs/${id}/ws`);
    state.socket = ws;
    ws.onmessage = (event) => { try { update(JSON.parse(event.data)); } catch { /* HTTP fallback preserves the latest state. */ } };
    ws.onerror = () => ws.close();
    ws.onclose = () => { if (!active()) return; if (retries++ < 3) state.watchTimer = setTimeout(connect, 1500 * retries); else { toast('实时连接已断开，正在自动查询进度'); poll(); } };
  }
  connect();
}
// 把历史作品参数回填表单；视频还要读取原首帧，不会在回填时自动提交生成。
async function reuse(job) {
  $('mode').value = job.mode || 'text_to_image'; setMode(); clearInput();
  const inputVersion = state.inputVersion;
  // entries 把对象变成键值对数组；find 找到步数对应档位，?.[0] 在未找到时返回 undefined。
  // 其他写法：?? 只替换 null/undefined；|| 还会替换 0、false、空字符串，不可无条件互换。
  const preset = Object.entries(qualitySteps[job.mode || 'text_to_image']).find(([,steps]) => steps === job.steps)?.[0];
  if (!preset && !$('quality').querySelector('option[value="original"]')) {
    const option = element('option', '', '沿用作品设置'); option.value = 'original'; $('quality').append(option);
  }
  $('quality').value = preset || 'original';
  $('duration').value = String((job.frames || 49) > 49 ? 5 : 3);
  setMode(false);
  $('variation').value = 'fixed'; $('variation').dispatchEvent(new Event('change'));
  $('prompt').value = job.prompt; $('steps').value = job.steps; $('seed').value = job.seed; updatePromptCount();
  const match = document.querySelector(`input[name="ratio"][value="${job.width},${job.height}"]`);
  if (match) { match.checked = true; match.dispatchEvent(new Event('change')); }
  location.hash = '#create'; $('prompt').focus(); toast('已填入原始提示词与参数');
  if (job.mode === 'image_to_video' && job.input_url) {
    try {
      const response = await fetch(job.input_url, {credentials: 'same-origin'});
      if (!response.ok) throw new Error('首帧读取失败，请重新上传');
      const data = await readFile(await response.blob());
      if (inputVersion !== state.inputVersion) return;
      state.inputData = data.split(',')[1]; $('input-preview').src = data; $('input-preview').hidden = false;
    } catch (error) { if (inputVersion === state.inputVersion) toast(error.message, true); }
  }
}
// 绑定 reuse-button 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('reuse-button').onclick = () => { if (state.job) reuse(state.job); };
// 用 createElement 与 textContent 构建节点，用户提示词会作为文本显示。
// 其他写法：只有内容完全可信或经过可靠净化时才考虑 innerHTML；不要直接插入用户输入。
function element(tag, className, text) { const node = document.createElement(tag); if (className) node.className = className; if (text != null) node.textContent = text; return node; }
// 读取当前用户作品或回收站，动态创建卡片；版本号防止翻页后旧请求覆盖新列表。
async function loadHistory() {
  // 先递增再保存版本号；例如用户连续点两页，只允许最后一次请求更新页面。
  const version = ++state.historyVersion;
  const trash = location.hash === '#trash';
  $('history-grid').replaceChildren(); $('pagination').hidden = true;
  if (!state.user) { $('history-empty').hidden = false; $('history-empty-text').textContent = '登录后查看属于你的生成记录。'; $('history-start').hidden = false; $('history-start').textContent = '登录查看'; $('history-summary').textContent = '每一次想象，都值得留存。'; return; }
  $('history-empty').hidden = false; $('history-empty-text').textContent = '正在加载作品…'; $('history-start').hidden = true;
  try {
    const data = await api(`/api/jobs?page=${state.page}&trash=${trash}`);
    // 异步响应返回时再次核对版本，拒绝已经过期的请求结果。
    if (version !== state.historyVersion) return;
    state.page = data.page;
    $('history-summary').textContent = trash ? `共 ${data.total} 条已删除记录 · 可恢复，永久删除后无法找回` : `共 ${data.total} 条创作记录 · 仅自己可见`;
    $('history-empty').hidden = data.total > 0; $('history-empty-text').textContent = trash ? '移入回收站的记录会显示在这里，不会自动清空。' : '还没有作品，写下第一个提示词吧。';
    $('history-start').textContent = '开始创作'; $('history-start').hidden = false;
    for (const job of data.items) {
      const card = element('article', 'history-card');
      if (job.status === 'completed' && job.images.length) {
        const image = element(job.mode === 'image_to_video' ? 'video' : 'img', 'history-thumb'); if (job.mode === 'image_to_video') { image.controls = true; image.preload = 'metadata'; image.playsInline = true; } image.src = job.images[0].url; image.alt = job.prompt; image.loading = 'lazy'; card.append(image);
      } else { const holder = element('div', 'history-placeholder'); holder.append(element('span', 'empty-icon', '✳'), element('span', 'status-badge', labels[job.status] || job.status)); card.append(holder); }
      const body = element('div', 'history-card-body'); body.append(element('span', 'small muted', job.mode === 'image_to_video' ? '图生视频 · 约 ' + Math.round((job.frames || 49) / 16) + ' 秒' : '文生图')); body.append(element('p', '', job.prompt));
      if (job.optimization_fallback) body.append(element('div', 'history-optimization-note', '本次未完成智能优化，已使用原始描述生成'));
      const meta = element('div', 'history-meta'); meta.append(element('span', '', `${job.width} × ${job.height}`), element('time', '', new Date(job.created_at).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }))); body.append(meta);
      const actions = element('div', 'history-actions');
      if (!trash) {
      const view = element('button', 'secondary-button', '查看作品'); view.onclick = () => { showJob(job); location.hash = '#create'; if (!terminal(job)) watchJob(job.id); else stopWatching(); }; actions.append(view);
      const use = element('button', 'secondary-button', '复用参数'); use.onclick = () => reuse(job); actions.append(use);
      if (job.status === 'completed' && job.images.length) { const download = element('a', 'secondary-button', '下载'); download.href = job.images[0].url + '?download=true'; download.download = ''; actions.append(download); }
      if (!terminal(job)) {
        const stop = element('button', 'secondary-button danger-button', job.status === 'cancelling' ? '正在终止…' : '终止生成');
        stop.disabled = job.status === 'cancelling'; stop.onclick = () => stopGeneration(job, stop); actions.append(stop);
      }
      const remove = element('button', 'secondary-button danger-button', '移入回收站');
      remove.disabled = !terminal(job);
      remove.title = terminal(job) ? '记录和图片将保留在回收站' : '请等待生成结束后再删除';
      remove.onclick = () => changeRecord(job, 'trash', remove); actions.append(remove);
      } else {
        const restore = element('button', 'secondary-button', '恢复');
        restore.onclick = () => changeRecord(job, 'restore', restore); actions.append(restore);
        const destroy = element('button', 'secondary-button danger-button', '永久删除');
        destroy.onclick = () => confirmDeletion(job); actions.append(destroy);
        const deleted = element('div', 'history-meta', '删除于 ' + new Date(job.deleted_at).toLocaleString('zh-CN'));
        body.append(deleted);
      }
      body.append(actions); card.append(body); $('history-grid').append(card);
    }
    $('pagination').hidden = data.total <= 12; $('page-label').textContent = `${data.page} / ${Math.max(1, Math.ceil(data.total / 12))}`;
    $('previous-page').disabled = state.page <= 1; $('next-page').disabled = state.page * 12 >= data.total;
  } catch (error) {
    // 异步响应返回时再次核对版本，拒绝已经过期的请求结果。
    if (version !== state.historyVersion) return;
    $('history-empty-text').textContent = error.message; $('history-start').textContent = state.user ? '开始创作' : '登录查看'; $('history-start').hidden = false;
  }
}
// 执行移入回收站、恢复或永久删除，完成后刷新列表；按钮暂时禁用防止重复点击。
async function changeRecord(job, action, button) {
  if (button.disabled) return false;
  button.disabled = true;
  const authVersion = state.authVersion;
  try {
    if (action === 'restore') await post('/api/jobs/' + job.id + '/restore');
    else await api('/api/jobs/' + job.id + (action === 'permanent' ? '?permanent=true' : ''), { method: 'DELETE', body: '{}' });
    if (authVersion !== state.authVersion) return false;
    if (state.job?.id === job.id) { stopWatching(); state.job = null; resetPreview(); }
    toast(action === 'restore' ? '已恢复至我的作品' : action === 'permanent' ? '已永久删除记录和网站保存的图片' : '已移入回收站，可随时恢复');
    await loadHistory();
    return true;
  } catch (error) {
    if (authVersion !== state.authVersion) return false;
    if (action === 'permanent') $('delete-error').textContent = error.message;
    else toast(error.message, true);
    return false;
  } finally { if (authVersion === state.authVersion) button.disabled = false; }
}
// 永久删除前先弹出确认框；默认聚焦取消按钮，降低误操作风险。
function confirmDeletion(job) {
  state.deleteJob = job; $('delete-error').textContent = '';
  $('delete-dialog').showModal(); $('cancel-delete').focus();
}
// 绑定 cancel-delete 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('cancel-delete').onclick = () => $('delete-dialog').close();
// 绑定 delete-dialog 的 cancel 事件；注册回调后，用户操作时才执行处理逻辑。
$('delete-dialog').addEventListener('cancel', (event) => { if ($('confirm-delete').disabled) event.preventDefault(); });
// 绑定 confirm-delete 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('confirm-delete').onclick = async () => {
  const job = state.deleteJob;
  if (!job) return;
  const authVersion = state.authVersion;
  $('cancel-delete').disabled = true;
  try { if (await changeRecord(job, 'permanent', $('confirm-delete')) && authVersion === state.authVersion) $('delete-dialog').close(); }
  finally { if (authVersion === state.authVersion) $('cancel-delete').disabled = false; }
};
// 绑定 history-start 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('history-start').onclick = () => { if (state.user) location.hash = '#create'; else openAuth(); };
// 绑定 refresh-history 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('refresh-history').onclick = () => loadHistory();
// 绑定 previous-page 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('previous-page').onclick = () => { state.page = Math.max(1, state.page - 1); loadHistory(); };
// 绑定 next-page 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('next-page').onclick = () => { state.page++; loadHistory(); };
// 分别显示网站数据库和 ComfyUI 的状态；网站可访问不等于 GPU 已就绪。
async function health() {
  $('recheck').disabled = true;
  try {
    const status = await api('/api/health'); const ready = status.database && status.comfyui;
    $('connection').classList.toggle('online', ready); $('connection-text').textContent = ready ? '生成服务已就绪' : '服务尚未就绪';
    $('setup-notice').hidden = ready;
    $('setup-notice').textContent = !status.database ? 'MySQL 尚未连接。请完成本地数据库初始化并重启网站，再注册或登录。' : !status.comfyui ? 'ComfyUI 尚未连接。你可以先登录并编写提示词，启动 ComfyUI 后即可生成。' : '';
  } catch { $('connection-text').textContent = '网站服务连接失败'; $('connection').classList.remove('online'); $('setup-notice').hidden = false; $('setup-notice').textContent = '无法连接网站服务，请确认启动窗口仍在运行。'; }
  finally { $('recheck').disabled = false; }
}
// 绑定 recheck 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('recheck').onclick = health;
window.addEventListener('hashchange', route);
window.addEventListener('pagehide', stopWatching);
// 初始化路由和健康检查，尝试恢复登录及进行中的任务；访客也能先填写描述。
async function init() {
  route(); health();
  const initialAuthVersion = state.authVersion;
  try {
    const user = await api('/api/auth/me');
    if (initialAuthVersion !== state.authVersion) return;
    setUser(user);
    if (collectionOpen()) loadHistory();
    else {
      const authVersion = state.authVersion;
      const recent = await api('/api/jobs');
      if (authVersion !== state.authVersion) return;
      const active = recent.items.find((job) => !terminal(job));
      if (active) { showJob(active); watchJob(active.id); }
    }
  } catch { /* Visitors can use the composer before signing in. */ }
  // 可选的浏览器集成功能：只填写描述，不自动提交付费生成；不支持时普通按钮仍可用。
  const context = document.modelContext;
  if (context?.registerTool) {
    try { await context.registerTool({
      name: 'stage_image_prompt', title: '填写文生图提示词', description: '填写画面描述并打开创作工作台，不提交生成任务。',
      inputSchema: { type: 'object', properties: { prompt: { type: 'string', minLength: 1, maxLength: 3000 } }, required: ['prompt'], additionalProperties: false },
      annotations: { readOnlyHint: false }, execute(input) {
        if (!input || typeof input.prompt !== 'string' || !input.prompt.trim() || input.prompt.length > 3000) throw new Error('提示词须为 1–3000 个字符');
        $('prompt').value = input.prompt.trim(); updatePromptCount(); location.hash = '#create'; route();
        return { staged: true, prompt: $('prompt').value, submitted: false };
      }
    }); } catch { /* Browsers without WebMCP retain all visible controls. */ }
  }
}


let loginRecordsPage = 1, loginRecordsVersion = 0;
// 按页读取当前账号登录流水；响应版本检查防止退出后迟到数据重新出现在页面上。
async function loadLoginRecords(page = 1) {
  const version = ++loginRecordsVersion;
  const list = $('login-records');
  list.textContent = '正在读取登录记录…';
  $('login-records-prev').disabled = true; $('login-records-next').disabled = true;
  $('login-records-page').textContent = '';
  try {
    const result = await api('/api/auth/login-history?page=' + page);
    // 异步响应返回时再次核对版本，拒绝已经过期的请求结果。
    if (version !== loginRecordsVersion || !state.user) return;
    loginRecordsPage = result.page; list.replaceChildren();
    if (!result.items.length) list.textContent = '暂无登录记录，下次登录后将显示在这里。';
    for (const item of result.items) {
      const card = document.createElement('article'); card.className = 'login-record';
      const title = document.createElement('strong');
      title.textContent = new Date(item.created_at).toLocaleString('zh-CN') + (item.current ? ' · 当前登录' : '');
      card.append(title);
      for (const text of [
        item.device + ' · ' + item.browser,
        item.location + ' · IP：' + item.ip_address,
        (item.event === 'register' ? '注册并登录' : '登录成功') + ' · ' + (item.remember_me ? '保持登录 7 天' : '普通登录')
      ]) { const line = document.createElement('p'); line.textContent = text; card.append(line); }
      list.append(card);
    }
    $('login-records-page').textContent = result.page + ' / ' + Math.max(1, Math.ceil(result.total / result.page_size)) + ' · 共 ' + result.total + ' 条';
    $('login-records-prev').disabled = result.page <= 1;
    $('login-records-next').disabled = result.page * result.page_size >= result.total;
  } catch (error) {
    if (version !== loginRecordsVersion) return;
    list.textContent = error.message;
    if (error.status === 401) { $('login-history-dialog').close(); setUser(null); openAuth(); }
  }
}
// 绑定 login-history-button 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('login-history-button').onclick = () => { closeAccountMenu(); $('login-history-dialog').showModal(); loadLoginRecords(); };
// 绑定 close-login-history 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('close-login-history').onclick = () => $('login-history-dialog').close();
// 绑定 login-records-prev 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('login-records-prev').onclick = () => loadLoginRecords(loginRecordsPage - 1);
// 绑定 login-records-next 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('login-records-next').onclick = () => loadLoginRecords(loginRecordsPage + 1);


let profileAvatarData = null, profileRemoveAvatar = false, profileEditVersion = 0, profileDirty = false;
// 显示服务器头像或用户名首字母；replaceChildren 清除旧图片节点。
function renderAvatar(target, url, username) {
  target.replaceChildren();
  if (url) { const image = document.createElement('img'); image.src = url; image.alt = '个人头像'; target.append(image); }
  else target.textContent = username ? username[0].toUpperCase() : '客';
}
// 把后端计算的等级、签到奖励与记录展示出来；不在浏览器中自行增加经验。
function paintProfile(profile) {
  state.profile = profile;
  $('profile-content').hidden = !state.user; $('profile-guest').hidden = Boolean(state.user);
  $('profile-username').textContent = profile.username;
  $('profile-gender').value = profile.gender;
  renderAvatar($('avatar'), profile.avatar_url, profile.username);
  renderAvatar($('profile-avatar'), profile.avatar_url, profile.username);
  $('user-subtitle').textContent = 'Lv.' + profile.level + ' · 个人主页';
  $('profile-level').textContent = 'Lv.' + profile.level;
  $('profile-experience').textContent = '累计经验 ' + profile.experience;
  $('profile-progress').value = profile.level_progress;
  $('profile-next-level').textContent = '距离下一级还需 ' + profile.next_level_remaining + ' 经验';
  $('profile-streak').textContent = profile.streak;
  $('profile-multiplier').textContent = profile.multiplier + '×';
  $('profile-next-reward').textContent = profile.next_reward;
  $('profile-next-reward-label').textContent = profile.checked_today ? '明日连续签到经验' : '今日签到经验';
  const today = profile.history.find(item => item.day === profile.today);
  $('profile-checkin-status').textContent = profile.checked_today ? '今日已签到 +' + (today?.experience || 0) : '今日尚未签到';
  $('profile-checkin-history').replaceChildren();
  for (const item of profile.history) {
    const card = document.createElement('div'); card.className = 'checkin-item';
    const day = document.createElement('span'); day.textContent = item.day;
    const amount = document.createElement('strong'); amount.textContent = '+' + item.experience;
    const streak = document.createElement('small'); streak.textContent = '连续 ' + item.streak + ' 天';
    card.append(day, amount, streak); $('profile-checkin-history').append(card);
  }
  if (!profile.history.length) $('profile-checkin-history').textContent = '暂无签到记录';
}
// 后台签到并刷新资料；保留尚未保存的性别和头像修改，不覆盖用户正在编辑的内容。
async function refreshProfile() {
  if (!state.user || $('profile-save').disabled) return;
  const version = ++state.profileVersion;
  $('profile-error').textContent = '';
  try {
    const profile = await post('/api/profile/checkin');
    // 异步响应返回时再次核对版本，拒绝已经过期的请求结果。
    if (version !== state.profileVersion || !state.user) return;
    // Keep unsaved profile changes while updating experience in the background.
    const gender = $('profile-gender').value;
    paintProfile(profile);
    if (profileDirty) {
      $('profile-gender').value = gender;
      renderAvatar($('profile-avatar'), profileRemoveAvatar ? null : profileAvatarData ? 'data:image/jpeg;base64,' + profileAvatarData : profile.avatar_url, profile.username);
    }
  } catch (error) {
    if (version === state.profileVersion) $('profile-error').textContent = error.message;
  }
}
// 绑定 profile-login 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('profile-login').onclick = () => openAuth();
// 绑定 profile-logins 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('profile-logins').onclick = () => $('login-history-button').click();
// 绑定 profile-password 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('profile-password').onclick = () => $('password-button').click();
// 绑定 profile-gender 的 onchange 事件；注册回调后，用户操作时才执行处理逻辑。
$('profile-gender').onchange = () => { profileEditVersion++; profileDirty = true; };
// 绑定 profile-avatar-file 的 onchange 事件；注册回调后，用户操作时才执行处理逻辑。
$('profile-avatar-file').onchange = async () => {
  const file = $('profile-avatar-file').files[0];
  if (!file) return;
  const version = ++profileEditVersion;
  $('profile-save-error').textContent = '';
  if (file.size > 2 * 1024 * 1024 || !['image/png','image/jpeg','image/webp'].includes(file.type)) {
    $('profile-avatar-file').value = ''; $('profile-save-error').textContent = '请选择 2 MB 以内的 PNG、JPEG 或 WebP 图片'; return;
  }
  try {
    const data = await readFile(file);
    // 异步响应返回时再次核对版本，拒绝已经过期的请求结果。
    if (version !== profileEditVersion) return;
    profileAvatarData = data.split(',')[1]; profileRemoveAvatar = false; profileDirty = true;
    renderAvatar($('profile-avatar'), data, state.user?.username);
  } catch (error) { if (version === profileEditVersion) $('profile-save-error').textContent = error.message; }
};
// 绑定 profile-remove-avatar 的 onclick 事件；注册回调后，用户操作时才执行处理逻辑。
$('profile-remove-avatar').onclick = () => {
  profileEditVersion++; profileDirty = true; profileRemoveAvatar = true; profileAvatarData = null; $('profile-avatar-file').value = '';
  renderAvatar($('profile-avatar'), null, state.user?.username);
};
// 绑定 profile-form 的 onsubmit 事件；注册回调后，用户操作时才执行处理逻辑。
$('profile-form').onsubmit = async event => {
  event.preventDefault(); $('profile-save').disabled = true; $('profile-save-error').textContent = '';
  const authVersion = state.authVersion; state.profileVersion++;
  for (const id of ['profile-avatar-file', 'profile-gender', 'profile-remove-avatar']) $(id).disabled = true;
  try {
    const profile = await post('/api/profile', {gender: $('profile-gender').value, avatar: profileAvatarData, remove_avatar: profileRemoveAvatar});
    if (state.authVersion !== authVersion) return;
    profileAvatarData = null; profileRemoveAvatar = false; profileEditVersion++; profileDirty = false; $('profile-avatar-file').value = '';
    paintProfile(profile); toast('个人资料已保存');
  } catch (error) { if (state.authVersion === authVersion) $('profile-save-error').textContent = error.message; }
  finally { if (state.authVersion === authVersion) { $('profile-save').disabled = false; for (const id of ['profile-avatar-file', 'profile-gender', 'profile-remove-avatar']) $(id).disabled = false; } }
};
// 页面重新可见或计时器触发时检查北京时间日期，跨天后请求服务器签到。
function refreshDailyProfile() {
  const chinaDay = new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10);
  if (!document.hidden && state.user && state.profile?.today !== chinaDay) refreshProfile();
}
document.addEventListener('visibilitychange', refreshDailyProfile);
setInterval(refreshDailyProfile, 60000);

// 暴露最小前端桥接接口给创作助手脚本（同为同源外部脚本，遵守 CSP script-src 'self'）。
window.LingyuanApp = { api, post, reuse, toast, getUser: () => state.user };

init();
