// PWA 安装与更新：安装入口、网络提示、Service Worker 注册。外层立即执行函数隔离变量。
(() => {
  'use strict';
  const byId = id => document.getElementById(id);
  const standalone = window.matchMedia('(display-mode: standalone)');
  let installPrompt = null, registration = null, requestedUpdate = false;
  // 判断是否已在独立窗口、是否安全上下文，以及浏览器是否提供安装事件，显示对应说明。
  function updateInstallState() {
    const installed = standalone.matches || navigator.standalone === true;
    byId('pwa-install-action').hidden = installed || !installPrompt;
    byId('pwa-install-message').textContent = installed
      ? '你正在独立应用窗口中使用灵元造境 AI。'
      : !window.isSecureContext
        ? '请通过 HTTPS 网站地址打开，才能安装到设备。本机 localhost 可用于测试。'
        : installPrompt ? '此浏览器支持安装，点击下方按钮即可添加应用。'
        : '如果浏览器没有显示安装按钮，请按下面的方法操作。部分浏览器不支持安装，可继续使用网页版。';
  }
  byId('install-app-button').onclick = () => {
    window.closeAccountMenu?.();
    updateInstallState(); byId('install-app-dialog').showModal();
  };
  byId('close-install-app').onclick = () => byId('install-app-dialog').close();
  // 保存浏览器发出的安装事件，延迟到用户点击安装时再调用 prompt；不能自行伪造正式安装权限。
  window.addEventListener('beforeinstallprompt', event => {
    event.preventDefault(); installPrompt = event; updateInstallState();
  });
  window.addEventListener('appinstalled', () => { installPrompt = null; updateInstallState(); });
  standalone.addEventListener('change', updateInstallState);
  byId('pwa-install-action').onclick = async () => {
    if (!installPrompt) return;
    const prompt = installPrompt; installPrompt = null;
    try { await prompt.prompt(); await prompt.userChoice; updateInstallState(); }
    catch {
      updateInstallState();
      byId('pwa-install-message').textContent = '安装没有完成，可使用浏览器菜单重试。';
    }
  };
  // navigator.onLine 只代表浏览器认为网络可用，不保证网站服务器或 ComfyUI 可连接。
  function onlineState() { byId('pwa-offline-notice').hidden = navigator.onLine; }
  window.addEventListener('online', onlineState); window.addEventListener('offline', onlineState); onlineState();
  byId('pwa-update-now').onclick = () => {
    if (!registration?.waiting) return;
    requestedUpdate = true; byId('pwa-update-now').disabled = true;
    registration.waiting.postMessage({type: 'ACTIVATE_UPDATE'});
  };
  if ('serviceWorker' in navigator && window.isSecureContext) {
    navigator.serviceWorker.addEventListener('controllerchange', () => {
      // Never reload a user's prompt or selected image without their update click.
      // 仅用户点击刷新后重载页面；自动强制刷新可能丢失描述和已选图片。
      if (requestedUpdate) location.reload();
    });
    // 注册根路径 worker；updateViaCache=none 让更新检查不依赖旧 HTTP 缓存。
    navigator.serviceWorker.register('/sw.js', {scope: '/', updateViaCache: 'none'}).then(reg => {
      registration = reg;
      if (reg.waiting) byId('pwa-update-notice').hidden = false;
      reg.addEventListener('updatefound', () => {
        const worker = reg.installing;
        worker?.addEventListener('statechange', () => {
          if (worker.state === 'installed' && navigator.serviceWorker.controller) byId('pwa-update-notice').hidden = false;
        });
      });
    }).catch(() => { /* The ordinary website remains usable if installation support fails. */ });
  }
})();
