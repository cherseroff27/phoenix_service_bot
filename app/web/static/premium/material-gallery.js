'use strict';
// One native top-layer dialog, also works above an already modal request drawer.
(() => {
  const dialog = document.createElement('dialog');
  if (typeof dialog.showModal !== 'function') return;
  dialog.className = 'pm-viewer';
  dialog.setAttribute('aria-labelledby','pm-viewer-title');
  // Constant trusted markup, never insert names/URLs from clients as HTML.
  dialog.innerHTML = '<header class="pm-viewer-header"><div><h2 id="pm-viewer-title">Сопроводительные материалы</h2><p data-pm-label></p></div><button type="button" class="pm-control" data-pm-close aria-label="Закрыть просмотр">✕</button></header><div class="pm-stage"><p class="pm-viewer-status" role="status" aria-live="polite"></p></div><div class="pm-viewer-footer" role="group" aria-label="Управление просмотром"><button type="button" class="pm-control" data-pm-prev aria-label="Предыдущий материал">←</button><span class="pm-count" aria-live="polite"></span><button type="button" class="pm-control" data-pm-next aria-label="Следующий материал">→</button><button type="button" class="pm-control" data-pm-retry hidden>Повторить</button><a class="pm-control" data-pm-original target="_blank" rel="noopener noreferrer">Оригинал ↗</a></div>';
  document.body.append(dialog);
  const stage=dialog.querySelector('.pm-stage'), status=dialog.querySelector('.pm-viewer-status');
  const label=dialog.querySelector('[data-pm-label]'), counter=dialog.querySelector('.pm-count');
  const close=dialog.querySelector('[data-pm-close]'), prev=dialog.querySelector('[data-pm-prev]'), next=dialog.querySelector('[data-pm-next]');
  const retry=dialog.querySelector('[data-pm-retry]'), original=dialog.querySelector('[data-pm-original]');
  let items=[], index=0, opener=null, media=null, generation=0, loadTimer=null;
  function clearMedia() {
    generation++; clearTimeout(loadTimer); loadTimer=null;
    if (!media) return;
    if (media.tagName==='VIDEO') { media.pause(); media.removeAttribute('src'); media.load(); }
    else media.removeAttribute('src');
    media.remove(); media=null;
  }
  function show() {
    clearMedia(); const seq=generation, item=items[index];
    if (!item) return;
    label.textContent=item.label; counter.textContent=`${index+1} / ${items.length}`;
    prev.disabled=index===0; next.disabled=index===items.length-1;
    retry.hidden=true; original.href=item.href;
    status.textContent='Загрузка материала…';
    const node=document.createElement(item.kind==='video'?'video':'img');
    node.hidden=true;
    if (item.kind==='video') { node.controls=true; node.playsInline=true; node.preload='metadata'; node.setAttribute('aria-label',item.label); }
    else { node.alt=item.label; node.decoding='async'; }
    function ready() { if(seq===generation){clearTimeout(loadTimer); loadTimer=null; node.hidden=false;status.textContent='';} }
    function failed() { if(seq===generation){clearMedia();status.textContent='Не удалось загрузить материал. Проверьте соединение и повторите попытку.';retry.hidden=false;} }
    node.addEventListener(item.kind==='video'?'loadeddata':'load',ready,{once:true});
    // Metadata is enough to expose the controls when the browser defers video data.
    if(item.kind==='video') node.addEventListener('loadedmetadata',ready,{once:true});
    node.addEventListener('error',failed,{once:true});
    media=node; stage.insertBefore(node,status); loadTimer=setTimeout(failed,30000); node.src=item.href;
  }
  function move(delta) { const i=index+delta; if(i>=0&&i<items.length){index=i;show();} }
  function getItem(link) {
    const href=link.getAttribute('href'), kind=link.dataset.materialKind;
    if(!/^\/requests\/[1-9][0-9]*\/materials\/[1-5]$/.test(href||'')||!['photo','video'].includes(kind))return null;
    return {href,kind,label:link.dataset.materialLabel||'Материал'};
  }
  // Capture before the drawer's dirty-form link handler. Viewing is not leaving the form.
  document.addEventListener('click',e=>{
    const link=e.target.closest?.('[data-material-gallery] a[data-material-kind]');
    if(!link||e.defaultPrevented||e.button!==0||e.ctrlKey||e.metaKey||e.shiftKey||e.altKey||dialog.open)return;
    const links=Array.from(link.closest('[data-material-gallery]').querySelectorAll('a[data-material-kind]'));
    const parsed=links.map(getItem); if(parsed.some(x=>!x))return;
    try{dialog.showModal();}catch{return;}
    e.preventDefault(); e.stopPropagation(); opener=link;items=parsed;index=links.indexOf(link);show();close.focus();
  },true);
  function thumbError(img){img.hidden=true;const thumb=img.closest('.pm-thumb');if(thumb){thumb.setAttribute('title','Миниатюра временно недоступна. Нажмите для просмотра оригинала.');const text=thumb.querySelector('.pm-placeholder span');if(text)text.textContent='Миниатюра недоступна';}}
  document.addEventListener('error',e=>{if(e.target.matches?.('[data-material-thumb]'))thumbError(e.target);},true);
  function checkThumbs(root){root.querySelectorAll('[data-material-thumb]').forEach(img=>{if(img.complete&&!img.naturalWidth)thumbError(img);});}
  checkThumbs(document);
  document.addEventListener('ph:mount',e=>checkThumbs(e.target));
  close.addEventListener('click',()=>dialog.close());prev.addEventListener('click',()=>move(-1));next.addEventListener('click',()=>move(1));retry.addEventListener('click',show);
  dialog.addEventListener('keydown',e=>{
    if(e.target.tagName==='VIDEO')return; // preserve native playback/seek keyboard controls
    if(e.key==='ArrowLeft'||e.key==='ArrowRight'){e.preventDefault();move(e.key==='ArrowLeft'?-1:1);}
  });
  dialog.addEventListener('close',()=>{clearMedia();items=[];status.textContent='';original.removeAttribute('href');if(opener?.isConnected)opener.focus();opener=null;});
})();
