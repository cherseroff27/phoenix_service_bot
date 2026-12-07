/* Local preview only. Never execute edited text or send Telegram callbacks. */
(() => {
  'use strict';
  const form = document.querySelector('[data-ui-editor]');
  if (!form) return;
  const spec = JSON.parse(form.dataset.spec);
  const clone = v => JSON.parse(JSON.stringify(v));
  const original = clone(spec.groups);
  let groups = clone(original);
  const composition = form.elements.namedItem('composition');
  const layout = form.elements.namedItem('layout');
  const groupContainer = form.querySelector('[data-layout-groups]');
  const dirty = form.querySelector('[data-dirty]');
  const canvasText = document.querySelector('[data-preview-text]');
  const canvasRows = document.querySelector('[data-preview-rows]');
  const state = document.querySelector('[data-preview-state]');
  const field = name => form.elements.namedItem(name).value;
  const label = slot => field(spec.fields[slot]);
  const saved = () => JSON.stringify(Array.from(new FormData(form).entries()));
  composition.value = JSON.stringify(spec.home ? groups[0] : groups);
  const initial = saved();
  const make = (tag, cls, value) => {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (value !== undefined) el.textContent = value;
    return el;
  };
  const btn = (value, title, disabled, action) => {
    const el = make('button', 'secondary', value);
    el.type = 'button'; el.disabled = disabled; el.setAttribute('aria-label', title);
    el.addEventListener('click', action); return el;
  };
  const previewPhone = fallback => {
    const raw = field('contact_phone').trim();
    if (!raw) return fallback;
    const compact = raw.replace(/[ \u00a0\u202f-]/g, '');
    if (!/^\+?(?:[0-9]|\()[0-9() \u00a0\u202f-]*[0-9]$/.test(raw) || !/^(?:\+7|7|8)?(?:\([0-9]{3}\)|[0-9]{3})[0-9]{7}$/.test(compact)) return 'Номер диспетчерской: проверьте формат';
    return 'Телефон диспетчерской: +7' + compact.replace(/[+()]/g, '').slice(-10);
  };
  const renderPreview = () => {
    canvasText.textContent = spec.home ? field('screen_text') : spec.lines.map(l => l.phone ? previewPhone(l.text) : l.field ? field(l.field) : l.text).join('\n');
    canvasRows.replaceChildren();
    const row = labels => {
      const el = make('div', 'bot-ui-preview-row');
      labels.forEach(value => el.append(make('span','bot-ui-preview-button',value)));
      canvasRows.append(el);
    };
    let g = 0;
    spec.parts.forEach(part => {
      if (part.group) groups[g++].forEach(r => row(r.map(label)));
      else row(part.fixed.map(b => b.field ? field(b.field) : b.text));
    });
    const changed = saved() !== initial;
    dirty.textContent = changed ? 'Есть несохранённые изменения' : 'Нет несохранённых изменений';
    state.textContent = changed ? 'Предпросмотр несохранённых изменений. Кнопки не выполняют действий.' : 'Сохранённый черновик. Кнопки не выполняют действий.';
  };
  const sync = () => { composition.value = JSON.stringify(spec.home ? groups[0] : groups); renderPreview(); };
  const changedLayout = () => { if (layout) layout.value = 'custom'; sync(); renderControls(); };
  function renderControls() {
    groupContainer.replaceChildren();
    groups.forEach((rows, gi) => {
      if (rows.flat().length < 2) return;
      const section = make('div', 'bot-ui-group');
      section.append(make('strong', '', `Группа ${gi+1}`));
      rows.forEach((r, ri) => {
        const box = make('div','bot-ui-group-row');
        box.append(make('small','muted',`Строка ${ri+1}`));
        r.forEach((slot, ci) => {
          const item = make('div','bot-ui-group-item');
          item.append(make('span','',spec.labels[slot]));
          const flat = rows.flat(), index = flat.indexOf(slot);
          const shift = delta => {
            const other = flat[index+delta];
            const targetRow = rows.findIndex(x => x.includes(other));
            const targetCol = rows[targetRow].indexOf(other);
            rows[ri][ci] = other; rows[targetRow][targetCol] = slot;
            changedLayout();
          };
          item.append(btn('↑', `${spec.labels[slot]}: раньше`, index===0, () => shift(-1)), btn('↓', `${spec.labels[slot]}: позже`, index===flat.length-1, () => shift(1)));
          if (ci>0) item.append(btn('↵', `${spec.labels[slot]}: начать новую строку`, false, () => {
            rows.splice(ri+1,0,r.splice(ci)); changedLayout();
          }));
          box.append(item);
        });
        if (ri>0) box.append(btn('Объединить с предыдущей', `Объединить строки ${ri} и ${ri+1}`, rows[ri-1].length+r.length>3, () => {
          rows[ri-1].push(...r); rows.splice(ri,1); changedLayout();
        }));
        section.append(box);
      });
      groupContainer.append(section);
    });
    form.querySelector('[data-layout-editor]').hidden = !groups.some(g=>g.flat().length>1);
  }
  form.addEventListener('input', renderPreview);
  if (layout) layout.addEventListener('change', () => {
    if (spec.presets[layout.value]) groups = [clone(spec.presets[layout.value])];
    sync(); renderControls();
  });
  form.querySelector('[data-default-layout]').addEventListener('click', () => {
    groups=clone(spec.defaults); if(layout) layout.value='mixed'; sync(); renderControls();
  });
  form.addEventListener('reset', () => {
    // The browser restores text inputs after the reset event.
    setTimeout(() => { groups=clone(original); sync(); renderControls(); },0);
  });
  let submitting=false;
  form.addEventListener('submit',()=>{submitting=true;});
  window.addEventListener('beforeunload',event=>{
    if(!submitting && saved()!==initial){event.preventDefault(); event.returnValue='';}
  });
  renderControls(); renderPreview();
})();
