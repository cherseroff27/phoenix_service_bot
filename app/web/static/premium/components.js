'use strict';
// A timeout is not evidence that a write failed. Callers must treat it as uncertain.
window.PhoenixUI = Object.freeze({
  async requestHTML(path, options = {}, timeout = 20000, cancelSignal = null) {
    const controller = new AbortController();
    const cancel = () => controller.abort();
    if (cancelSignal?.aborted) cancel();
    else cancelSignal?.addEventListener('abort', cancel, {once:true});
    const timer = setTimeout(cancel, timeout);
    try {
      const response = await fetch(path, {...options, signal:controller.signal});
      const html = await response.text();
      return {response, html};
    } finally {
      clearTimeout(timer);
      cancelSignal?.removeEventListener('abort', cancel);
    }
  }
});
// Shared help: no innerHTML, no inline handlers, no remote dependencies.
(() => {
  let active = null, pinned = false, timer;
  function close() {
    clearTimeout(timer);
    if (!active) return;
    active.querySelector('.ph-tooltip').hidden = true;
    active.querySelector('button').setAttribute('aria-expanded', 'false');
    active = null; pinned = false;
  }
  function position() {
    if (!active) return;
    if (!active.isConnected) { close(); return; }
    const button = active.querySelector('button'), tip = active.querySelector('.ph-tooltip');
    const r = button.getBoundingClientRect();
    if (!r.width || !r.height || r.bottom < 0 || r.top > innerHeight || r.right < 0 || r.left > innerWidth) { close(); return; }
    const x = Math.max(8, Math.min(r.left, innerWidth - tip.offsetWidth - 8));
    const y = r.bottom + 8 + tip.offsetHeight <= innerHeight ? r.bottom + 8 : Math.max(8, r.top - tip.offsetHeight - 8);
    tip.style.left = `${x}px`; tip.style.top = `${y}px`;
  }
  function open(root, pin = false) {
    if (active !== root) close();
    clearTimeout(timer); active = root; pinned = pin || pinned;
    root.querySelector('.ph-tooltip').hidden = false;
    root.querySelector('button').setAttribute('aria-expanded', 'true'); position();
  }
  function delayedClose(root) {
    clearTimeout(timer); timer = setTimeout(() => {
      if (active === root && !pinned && !root.matches(':hover') && !root.contains(document.activeElement)) close();
    }, 180);
  }
  const mounted = new WeakSet();
  function mount(scope) { scope.querySelectorAll('[data-ph-help]').forEach(root => {
    if (mounted.has(root)) return;
    mounted.add(root);
    const button = root.querySelector('button');
    root.addEventListener('pointerenter', e => { if (e.pointerType !== 'touch') open(root); });
    root.addEventListener('pointerleave', () => delayedClose(root));
    button.addEventListener('focus', () => open(root));
    button.addEventListener('blur', () => { if (active === root) close(); });
    button.addEventListener('click', () => { if (active === root && pinned) close(); else open(root, true); });
  }); }
  mount(document);
  document.addEventListener('ph:mount', e => { close(); mount(e.target); });
  document.addEventListener('pointerdown', e => { if (active && !active.contains(e.target)) close(); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') close(); });
  let frame = 0;
  function queuePosition() {
    if (!active || frame) return;
    frame = requestAnimationFrame(() => { frame = 0; position(); });
  }
  window.addEventListener('resize', queuePosition); window.addEventListener('scroll', queuePosition, {capture:true, passive:true});
})();
