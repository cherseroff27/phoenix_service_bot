(() => {
  'use strict';
  const root = document.querySelector('.ph-studio-tools');
  if (!root) return;
  const forms = [...root.querySelectorAll('form[data-studio-guard]')];
  const changed = form => [...form.querySelectorAll('input:not([type=hidden])')].some(input => input.type === 'file' ? input.files.length > 0 : input.value !== input.defaultValue);
  const dirty = () => forms.some(changed);
  let submitting = false;
  function update(form) {
    const note = form.querySelector('[data-studio-dirty]');
    if (note) { note.hidden = false; note.dataset.dirty = String(changed(form)); note.textContent = changed(form) ? 'Есть несохранённые изменения' : 'Нет несохранённых изменений'; }
    const file = form.querySelector('input[type=file]'), info = form.querySelector('[data-studio-file]');
    if (file && info) {
      const item = file.files[0]; info.hidden = !item;
      if (item) info.textContent = `${item.name} · ${(item.size / 1048576).toFixed(2)} МиБ. ${item.size > 2097152 ? 'Превышен лимит 2 МиБ.' : 'Будет проверено сервером при сохранении.'}`;
    }
  }
  forms.forEach(form => { form.addEventListener('input', () => update(form)); form.addEventListener('change', () => update(form)); update(form); });
  window.addEventListener('beforeunload', event => { if (!submitting && dirty()) { event.preventDefault(); event.returnValue = ''; } });
  window.addEventListener('pageshow', () => { submitting = false; forms.forEach(update); });
  root.addEventListener('submit', event => {
    const form = event.target;
    if (form.matches('[data-studio-remove]') && !window.confirm('Удалить изображение из сохранённого черновика? Опубликованная версия не изменится.')) { event.preventDefault(); return; }
    if (forms.some(other => other !== form && changed(other)) && !window.confirm('Есть другие несохранённые изменения. Продолжить и потерять их?')) { event.preventDefault(); return; }
    submitting = true;
  });
})();
