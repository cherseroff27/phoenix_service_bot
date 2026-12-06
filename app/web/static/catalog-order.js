(() => {
  'use strict';
  const form = document.getElementById('order-form');
  if (!form) return;
  const list = document.getElementById('order-list');
  const raw = document.getElementById('raw-order');
  const save = document.getElementById('order-save');
  const reset = document.getElementById('order-reset');
  const status = document.getElementById('order-status');
  const preview = document.getElementById('order-preview');
  const rows = () => Array.from(list.children);
  const pageSize = Number(form.dataset.pageSize);
  const original = rows();
  const originalOrder = raw.value;
  let submitting = false;
  let drag = null;

  function refresh() {
    const items = rows();
    raw.value = items.map(row => row.dataset.id).join(',');
    const dirty = raw.value !== originalOrder;
    save.disabled = !dirty || submitting;
    reset.disabled = !dirty || submitting;
    items.forEach((row, i) => {
      row.querySelector('.order-position').textContent = i + 1;
      row.querySelectorAll('[data-move]').forEach(button => {
        button.disabled = submitting || (['first', 'up'].includes(button.dataset.move) ? i === 0 : i === items.length - 1);
      });
    });
    status.textContent = dirty ? 'Есть несохранённые изменения.' : 'Порядок не изменён.';
    preview.replaceChildren();
    const visible = form.dataset.parentActive === 'yes' ? items.filter(row => row.dataset.active === 'yes') : [];
    if (!visible.length) {
      const p = document.createElement('p');
      p.textContent = 'Нет доступных позиций.';
      preview.append(p);
    }
    visible.forEach((row, i) => {
      if (i % pageSize === 0) {
        const heading = document.createElement('p');
        heading.className = 'preview-page';
        heading.textContent = `Страница ${Math.floor(i / pageSize) + 1} из ${Math.ceil(visible.length / pageSize)}`;
        preview.append(heading);
      }
      const item = document.createElement('div');
      item.className = 'preview-item';
      item.textContent = row.querySelector('.order-name').textContent.trim();
      preview.append(item);
    });
  }

  list.addEventListener('click', event => {
    const button = event.target.closest('[data-move]');
    if (!button || submitting) return;
    const row = button.closest('.order-item');
    const items = rows();
    const i = items.indexOf(row);
    const target = {first: 0, up: i - 1, down: i + 1, last: items.length - 1}[button.dataset.move];
    if (target < 0 || target >= items.length || target === i) return;
    list.insertBefore(row, target < i ? items[target] : items[target].nextElementSibling);
    refresh();
    // Keep focus on the moved item even when the previous control is now disabled.
    (button.disabled ? row.querySelector('.order-name') : button).focus();
    status.textContent = `Позиция ${target + 1} из ${items.length}. ${status.textContent}`;
  });

  // Pointer events support mouse, pen and touch. Only the handle intercepts gestures.
  list.addEventListener('pointerdown', event => {
    const handle = event.target.closest('.drag-handle');
    if (!handle || !event.isPrimary || event.button !== 0 || submitting || drag) return;
    const row = handle.closest('.order-item');
    drag = {row, id: event.pointerId, before: rows(), y: event.clientY};
    list.setPointerCapture(event.pointerId);
    row.classList.add('is-dragging');
    scrollTimer = window.setInterval(autoScroll, 35);
    event.preventDefault();
  });
  function dragMove(y) {
    if (!drag) return;
    const others = rows().filter(row => row !== drag.row);
    const next = others.find(row => y < row.getBoundingClientRect().top + row.getBoundingClientRect().height / 2);
    if (drag.row.nextElementSibling !== (next || null)) list.insertBefore(drag.row, next || null);
  }
  list.addEventListener('pointermove', event => {
    if (!drag || drag.id !== event.pointerId) return;
    drag.y = event.clientY;
    dragMove(drag.y);
  });
  function autoScroll() {
    if (!drag) return;
    const edge = 64;
    const dy = drag.y < edge ? -10 : drag.y > window.innerHeight - edge ? 10 : 0;
    if (dy) { window.scrollBy(0, dy); dragMove(drag.y); }
  }
  let scrollTimer = null;
  function endDrag(event, cancelled) {
    if (!drag || drag.id !== event.pointerId) return;
    const active = drag;
    drag = null;
    window.clearInterval(scrollTimer);
    scrollTimer = null;
    if (cancelled) active.before.forEach(row => list.append(row));
    active.row.classList.remove('is-dragging');
    if (list.hasPointerCapture(active.id)) list.releasePointerCapture(active.id);
    refresh();
  }
  list.addEventListener('pointerup', event => endDrag(event, false));
  list.addEventListener('pointercancel', event => endDrag(event, true));
  list.addEventListener('lostpointercapture', event => endDrag(event, true));
  reset.addEventListener('click', () => { original.forEach(row => list.append(row)); refresh(); });
  form.addEventListener('submit', event => {
    if (submitting || raw.value === originalOrder || drag) { event.preventDefault(); return; }
    submitting = true;
    refresh();
  });
  window.addEventListener('beforeunload', event => {
    if (!submitting && raw.value !== originalOrder) { event.preventDefault(); event.returnValue = ''; }
  });
  window.addEventListener('pageshow', () => { submitting = false; refresh(); });
  window.addEventListener('pagehide', () => window.clearInterval(scrollTimer));
  refresh();
})();
