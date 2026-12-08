'use strict';
// Progressive enhancement. The normal detail page and POST forms remain usable.
(() => {
  const workspace = document.querySelector('[data-dispatch]');
  const drawer = document.querySelector('#pd-drawer');
  if (!workspace || !drawer || typeof drawer.showModal !== 'function' || !window.fetch) return;
  const content = document.querySelector('#pd-drawer-content'), message = document.querySelector('#pd-drawer-message');
  const fullLink = document.querySelector('#pd-full-link');
  const reload = drawer.querySelector('[data-drawer-reload]');
  let generation = 0, activePath = '', busy = false, dirty = false, opener = null, readController = null, blocked = false;
  const tell = text => { message.textContent = text; };
  function loading(value) {
    content.setAttribute('aria-busy', String(value));
    message.dataset.loading = String(value);
  }
  function uncertain(text) {
    blocked=true; reload.hidden=false;
    content.querySelectorAll('button[type="submit"],input[type="submit"]').forEach(b=>b.disabled=true);
    tell(text);
  }
  function mayLeave() {
    if (busy) { tell('Дождитесь завершения операции.'); return false; }
    return !dirty || window.confirm('Есть несохранённые изменения. Закрыть карточку?');
  }
  function close() { if (mayLeave()) drawer.close(); }
  drawer.querySelectorAll('[data-drawer-close]').forEach(button => button.addEventListener('click', close));
  drawer.addEventListener('cancel', e => { e.preventDefault(); close(); });
  drawer.addEventListener('close', () => {
    generation++; readController?.abort(); readController=null; activePath = ''; content.replaceChildren(); dirty = false; busy = false; blocked=false; loading(false); reload.hidden=true;
    if (opener && opener.isConnected) opener.focus();
  });
  drawer.addEventListener('click', e => { if (e.target === drawer) { const r=drawer.getBoundingClientRect(); if (e.clientX<r.left || e.clientX>r.right || e.clientY<r.top || e.clientY>r.bottom) close(); } });
  drawer.addEventListener('input', e => { if (e.target.closest('form')) dirty = true; });
  drawer.addEventListener('change', e => { if (e.target.closest('form')) dirty = true; });
  drawer.addEventListener('click', e => {
    const link=e.target.closest('a[href]');
    if (link && !link.getAttribute('href').startsWith('tel:') && !mayLeave()) e.preventDefault();
  });
  window.addEventListener('beforeunload', e => { if (drawer.open && (dirty || busy)) { e.preventDefault(); e.returnValue=''; } });
  function parseDetail(html) {
    const doc = new DOMParser().parseFromString(html, 'text/html');
    return doc.querySelector('[data-request-detail]');
  }
  function install(detail) {
    content.replaceChildren(document.importNode(detail, true));
    content.dispatchEvent(new CustomEvent('ph:mount', {bubbles:true}));
    dirty=false;
  }
  function expectedURL(response, path) {
    const url=new URL(response.url,location.href);
    return url.origin===location.origin && url.pathname===path;
  }
  async function openRequest(path, source, proposed=null) {
    if (!/^\/requests\/[1-9][0-9]*$/.test(path) || (drawer.open && !mayLeave())) return;
    readController?.abort(); readController=new AbortController();
    const controller=readController, seq=++generation; activePath=path; opener=source; fullLink.href=path;
    content.replaceChildren(); dirty=false; blocked=false; reload.hidden=true; loading(true); tell('Загружаем актуальную карточку…');
    if (!drawer.open) drawer.showModal();
    try {
      const {response,html}=await window.PhoenixUI.requestHTML(path,{credentials:'same-origin',cache:'no-store'},15000,controller.signal);
      const detail=response.ok && expectedURL(response,path) ? parseDetail(html) : null;
      if (seq!==generation || !drawer.open) return;
      if (!detail) { tell('Карточка недоступна. Откройте её полностью или войдите заново.'); return; }
      install(detail); tell('');
      if (proposed) {
        const current=content.querySelector('[data-request-detail]');
        const select=content.querySelector('select[name="target_status"]');
        const take=content.querySelector('button[name="action"][value="take"]');
        if (current.dataset.detailVersion!==proposed.version) {
          tell('Заявка изменилась после загрузки списка. Проверьте актуальные данные и выберите действие.');
        } else if (select && Array.from(select.options).some(option=>option.value===proposed.target)) {
          select.value=proposed.target; dirty=true;
          tell('Предложен новый статус. Проверьте данные и нажмите «Изменить статус».');
        } else if (take && proposed.target==='in_progress') {
          tell('Чтобы принять заявку, нажмите «Взять в работу».');
        } else { tell('Этот переход больше недоступен. Проверьте актуальную карточку.'); }
      }
    } catch { if (seq===generation) tell('Не удалось загрузить карточку. Попробуйте открыть её полностью.'); }
    finally { if (seq===generation) {loading(false); readController=null;} }
  }
  workspace.addEventListener('click', e => {
    const link=e.target.closest('a[data-open-request]');
    if (!link || e.defaultPrevented || e.button!==0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault(); openRequest(link.getAttribute('href'),link);
  });
  drawer.addEventListener('submit', async e => {
    const form=e.target;
    if (!(form instanceof HTMLFormElement)) return;
    const path=activePath;
    const action=new URL(form.getAttribute('action'),document.baseURI);
    if (action.origin!==location.origin || ![path+'/action',path+'/archive'].includes(action.pathname) || form.method.toLowerCase()!=='post') return;
    e.preventDefault(); if (busy || blocked) return;
    const data=new URLSearchParams(new FormData(form));
    if (e.submitter?.name) data.append(e.submitter.name,e.submitter.value);
    if (!data.has('action')) { tell('Выберите действие.'); return; }
    busy=true; const buttons=Array.from(content.querySelectorAll('button[type="submit"]')).filter(b=>!b.disabled); buttons.forEach(b=>b.disabled=true);
    loading(true); tell('Сохраняем изменения…');
    try {
      const {response,html}=await window.PhoenixUI.requestHTML(action.pathname,{method:'POST',credentials:'same-origin',body:data,cache:'no-store'},30000);
      if (response.ok && response.redirected && expectedURL(response,path) && new URL(response.url).searchParams.get('saved')==='1') {
        // Refresh the original list URL (filters, view, page), not the detail route.
        dirty=false; busy=false; location.replace(workspace.dataset.returnUrl); return;
      }
      const detail=expectedURL(response,action.pathname) && [400,403,409,422].includes(response.status) ? parseDetail(html) : null;
      if (detail) { install(detail); tell('Изменения не сохранены. Проверьте сообщение об ошибке и актуальные данные.'); }
      else { uncertain('Не удалось подтвердить сохранение. Обновите список и проверьте состояние заявки перед повтором.'); }
    } catch { uncertain('Связь прервана или истекло время ожидания. Результат операции неизвестен. Обновите список перед повтором.'); }
    finally { busy=false; loading(false); if(!blocked) buttons.forEach(b=>{if(b.isConnected)b.disabled=false;}); }
  });
  const board=workspace.querySelector('.pd-board');
  if (!board || !window.Sortable || typeof window.Sortable.create!=='function') return;
  const columns=Array.from(board.querySelectorAll('[data-column]'));
  const reduced=matchMedia('(prefers-reduced-motion: reduce)');
  const targets=item=> (item.dataset.targets||'').split(' ').filter(Boolean);
  let original=null, index=0;
  const sortables=[];
  try {
    columns.forEach(column=>sortables.push(window.Sortable.create(column,{
      group:'phoenix-requests',sort:false,draggable:'.pd-card[data-targets]:not([data-targets=""])',handle:'.pd-drag',
      animation:reduced.matches?0:160,ghostClass:'ph-sort-ghost',chosenClass:'ph-sort-chosen',delayOnTouchOnly:true,delay:120,touchStartThreshold:5,
      onStart:e=>{original=e.from; index=Array.from(original.children).indexOf(e.item); board.classList.add('pd-dragging'); columns.forEach(c=>c.classList.toggle('pd-drop-ok',targets(e.item).includes(c.dataset.column)));},
      onMove:e=>e.to!==original && targets(e.dragged).includes(e.to.dataset.column),
      onEnd:e=>{
        const source=original, target=e.to.dataset.column, item=e.item;
        board.classList.remove('pd-dragging'); columns.forEach(c=>c.classList.remove('pd-drop-ok'));
        original=null;
        if (!source) return;
        // Restore the original DOM regardless of drop outcome. No status or order is written on drag.
        const siblings=Array.from(source.children).filter(c=>c!==item);
        source.insertBefore(item,siblings[index]||null);
        if (e.to!==source && targets(item).includes(target)) {
          openRequest('/requests/'+item.dataset.requestId,item.querySelector('a[data-open-request]'),{target,version:item.dataset.version});
        }
      }
    })));
    board.classList.add('pd-sort-ready');
    workspace.querySelector('#pd-drag-state').textContent='Перетаскивание активно. Разрешённые столбцы подсвечиваются; окончательное изменение — только через форму.';
    reduced.addEventListener('change',e=>sortables.forEach(s=>s.option('animation',e.matches?0:160)));
  } catch { sortables.forEach(s=>s.destroy()); board.classList.remove('pd-sort-ready'); }
})();
