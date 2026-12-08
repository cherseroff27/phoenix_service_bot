'use strict';
// Presentation preferences only. No credentials, requests or business data stored.
(() => {
  const root = document.body, toggle = document.querySelector('[data-shell-toggle]');
  const topbar = document.querySelector('.ph-topbar'), studioToolbar = document.querySelector('.studio-toolbar');
  function measureBars() {
    if (topbar) root.style.setProperty('--ph-header-height', `${Math.ceil(topbar.getBoundingClientRect().height)}px`);
    if (studioToolbar) root.style.setProperty('--ph-studio-toolbar-height', `${Math.ceil(studioToolbar.getBoundingClientRect().height)}px`);
  }
  measureBars();
  if (typeof ResizeObserver === 'function') {
    const observer = new ResizeObserver(measureBars);
    if (topbar) observer.observe(topbar);
    if (studioToolbar) observer.observe(studioToolbar);
  } else window.addEventListener('resize', measureBars, {passive:true});
  const sidebar = document.getElementById('staff-sidebar');
  if (toggle && sidebar) {
    const mobile = matchMedia('(max-width: 900px)'), key = 'phoenix.sidebar.collapsed.v1';
    let collapsed = false, opened = false;
    try { collapsed = localStorage.getItem(key) === 'true'; } catch (_) { /* private mode */ }
    function render() {
      root.dataset.shellCollapsed = String(collapsed);
      root.dataset.mobileNav = String(opened && mobile.matches);
      const expanded = mobile.matches ? opened : !collapsed;
      const label = mobile.matches ? (expanded ? 'Закрыть меню' : 'Открыть меню') : (expanded ? 'Свернуть меню' : 'Развернуть меню');
      toggle.setAttribute('aria-expanded', String(expanded));
      toggle.setAttribute('aria-label', label); toggle.title = label;
    }
    function close(restoreFocus = false) {
      if (!opened) return;
      opened = false; render();
      if (restoreFocus) toggle.focus();
    }
    root.dataset.shellJs = 'true'; render(); toggle.hidden = false;
    toggle.addEventListener('click', () => {
      if (mobile.matches) { opened = !opened; }
      else { collapsed = !collapsed; try { localStorage.setItem(key, String(collapsed)); } catch (_) {} }
      render();
      if (mobile.matches && opened) sidebar.querySelector("nav a")?.focus();
    });
    mobile.addEventListener('change', () => {
      const focusInNav = sidebar.contains(document.activeElement);
      opened = false; render();
      if (mobile.matches && focusInNav) toggle.focus();
    });
    document.addEventListener('keydown', event => { if (event.key === 'Escape' && mobile.matches) close(true); });
    document.addEventListener('pointerdown', event => { if (mobile.matches && opened && !sidebar.contains(event.target) && !toggle.contains(event.target)) close(sidebar.contains(document.activeElement)); });
    document.addEventListener('focusin', event => { if (mobile.matches && opened && !sidebar.contains(event.target) && !toggle.contains(event.target)) close(); });
  }
  const reveal = document.querySelector('[data-password-toggle]');
  if (reveal) {
    const password = document.getElementById(reveal.getAttribute('aria-controls'));
    if (!password || password.type !== 'password') return;
    reveal.hidden = false;
    reveal.addEventListener('click', () => {
      const visible = password.type === 'password';
      password.type = visible ? 'text' : 'password';
      reveal.textContent = visible ? 'Скрыть' : 'Показать';
      reveal.setAttribute('aria-pressed', String(visible));
    });
  }
})();
