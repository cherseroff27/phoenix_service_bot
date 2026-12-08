'use strict';
(() => {
  const list = document.querySelector('#demo-sort'), up = document.querySelector('#move-up'), down = document.querySelector('#move-down');
  const initial = Array.from(list.children), dialog = document.querySelector('#demo-dialog');
  let selected = initial[0], toastTimer;
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  function update() {
    const items = Array.from(list.children);
    items.forEach(item => item.querySelector('.ph-select').setAttribute('aria-pressed', String(item === selected)));
    up.disabled = items.indexOf(selected) === 0; down.disabled = items.indexOf(selected) === items.length - 1;
    document.querySelector('#order-status').textContent = items.map((item,i) => `${i+1}. ${item.querySelector('.ph-select').textContent}`).join(' · ');
  }
  list.addEventListener('click', e => { const button = e.target.closest('.ph-select'); if (button) { selected = button.closest('li'); update(); } });
  up.addEventListener('click', () => { if (selected.previousElementSibling) list.insertBefore(selected, selected.previousElementSibling); update(); });
  down.addEventListener('click', () => { if (selected.nextElementSibling) list.insertBefore(selected.nextElementSibling, selected); update(); });
  document.querySelector('#reset-order').addEventListener('click', () => { list.append(...initial); selected = initial[0]; update(); });
  if (window.Sortable && typeof window.Sortable.create === 'function') {
    try {
      const sortable = window.Sortable.create(list, {handle: '.ph-handle', draggable: '.ph-sort-item', animation: reduced.matches ? 0 : 160,
        ghostClass: 'ph-sort-ghost', chosenClass: 'ph-sort-chosen', delayOnTouchOnly: true, delay: 120, touchStartThreshold: 5,
        onEnd: e => { selected = e.item; update(); }});
      reduced.addEventListener('change', e => sortable.option('animation', e.matches ? 0 : 160));
      list.classList.add('ph-sort-ready'); document.querySelector('#drag-state').textContent = 'SortableJS активен: перетащите за маркер.';
    } catch { document.querySelector('#drag-state').textContent = 'Перетаскивание недоступно. Используйте кнопки выше и ниже.'; }
  } else { document.querySelector('#drag-state').textContent = 'Базовый режим: выберите элемент и используйте кнопки выше и ниже.'; }
  update();
  const toast = document.querySelector('.ph-toast');
  function notify(text) { clearTimeout(toastTimer); toast.textContent = text; toast.hidden = false; toastTimer = setTimeout(() => { toast.hidden = true; }, 3000); }
  document.querySelectorAll('[data-demo]').forEach(button => button.addEventListener('click', () => notify(button.dataset.demo)));
  document.querySelector('[data-confirm]').addEventListener('click', () => dialog.showModal());
  document.querySelector('[data-cancel]').addEventListener('click', () => dialog.close());
  document.querySelector('[data-delete]').addEventListener('click', () => { dialog.close(); notify('Демонстрация подтверждена. Данные не изменены.'); });
})();
