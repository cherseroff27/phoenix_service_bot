/* Phoenix Studio: data-only preview. Never executes edited text or callbacks. */
(() => {
  'use strict';
  const form=document.querySelector('[data-ui-editor]'), studio=document.querySelector('[data-studio]');
  if(!form || !studio) return;
  const spec=JSON.parse(form.dataset.spec), clone=v=>JSON.parse(JSON.stringify(v));
  const original=clone(spec.groups); let groups=clone(original), selected=null, sortables=[], submitting=false;
  const composition=form.elements.namedItem('composition'), layout=form.elements.namedItem('layout');
  const fields=[...form.querySelectorAll('[data-field]')], field=name=>form.elements.namedItem(name), value=name=>field(name).value;
  const canvasText=studio.querySelector('[data-preview-text]'), canvasRows=studio.querySelector('[data-preview-rows]');
  const dirty=studio.querySelector('[data-dirty]'), previewState=studio.querySelector('[data-preview-state]');
  const controls=form.querySelector('[data-layout-groups]'), undo=studio.querySelector('[data-undo]'), redo=studio.querySelector('[data-redo]');
  const stateLabel=studio.querySelector('[data-selected]');
  const make=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e;};
  const button=(text,title,disabled,fn)=>{const e=make('button','secondary',text);e.type='button';e.disabled=disabled;e.setAttribute('aria-label',title);e.addEventListener('click',fn);return e;};
  function syncComposition(){composition.value=JSON.stringify(spec.home?groups[0]:groups);}
  const snapshot=()=>({groups:clone(groups),layout:layout?.value,values:Object.fromEntries(fields.map(e=>[e.dataset.field,value(e.dataset.field)]))});
  const same=(a,b)=>JSON.stringify(a)===JSON.stringify(b);
  syncComposition();const initial=snapshot();let history=[clone(initial)],index=0;
  function record(){const current=snapshot();if(same(history[index],current))return;history=history.slice(0,index+1);history.push(current);if(history.length>81)history.shift();index=history.length-1;}
  function status(){const changed=!same(snapshot(),initial);dirty.textContent=changed?'Есть несохранённые изменения':'Нет несохранённых изменений';studio.dataset.dirtyState=String(changed);previewState.textContent=changed?'Предпросмотр несохранённых изменений.':'Сохранённый черновик. Кнопки не выполняют действий.';undo.disabled=index===0;redo.disabled=index===history.length-1;}
  const tabs=[...studio.querySelectorAll('[data-studio-tab]')];
  function tab(name){studio.dataset.tab=name;tabs.forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.studioTab===name)));}
  function expand(name){studio.dataset[name+'Collapsed']='false';const b=studio.querySelector(`[data-collapse="${name}"]`);b.setAttribute('aria-expanded','true');b.setAttribute('aria-label',name==='registry'?'Свернуть навигатор':'Свернуть свойства');b.textContent=name==='registry'?'‹':'›';}
  function select(name, focus=false){selected=name;fields.forEach(el=>{el.hidden=name!==null&&el.dataset.field!==name;});stateLabel.textContent=name===null?'Все редактируемые поля':name==='protected'?'Защищённый элемент: программное действие или данные не редактируются.':fields.find(el=>el.dataset.field===name)?.firstChild?.textContent?.trim()||'Свойства элемента';
    form.querySelector('[data-layout-option]')?.toggleAttribute('hidden',name!==null);
    canvasText.querySelectorAll('[data-select-field]').forEach(e=>e.classList.toggle('studio-selected-element',name!==null&&e.dataset.selectField===name));
    canvasRows.querySelectorAll('[data-select-field]').forEach(e=>e.classList.toggle('studio-selected-element',name!==null&&e.dataset.selectField===name));
    if(focus){expand('properties');tab('properties');if(name&&name!=='protected')field(name)?.focus({preventScroll:true});else studio.querySelector('[data-all-fields]').focus({preventScroll:true});}
  }
  function pick(el,name){el.dataset.selectField=name;el.type='button';el.addEventListener('click',()=>select(name,true));return el;}
  function previewPhone(fallback){const raw=value('contact_phone').trim();if(!raw)return fallback;const compact=raw.replace(/[ \u00a0\u202f-]/g,'');if(!/^\+?(?:[0-9]|\()[0-9() \u00a0\u202f-]*[0-9]$/.test(raw)||!/^(?:\+7|7|8)?(?:\([0-9]{3}\)|[0-9]{3})[0-9]{7}$/.test(compact))return 'Номер диспетчерской: проверьте формат';return 'Телефон диспетчерской: +7'+compact.replace(/[+()]/g,'').slice(-10);}
  function destroySortables(){sortables.forEach(s=>s.destroy());sortables=[];}
  function validRows(rows,expected){const flat=rows.flat();return rows.length>0&&rows.length<=expected.length&&rows.every(r=>r.length>=1&&r.length<=3)&&flat.length===expected.length&&new Set(flat).size===flat.length&&flat.every(v=>expected.includes(v));}
  function renderPreview(){destroySortables();canvasText.replaceChildren();canvasRows.replaceChildren();
    if(spec.home)canvasText.append(pick(make('button','studio-text-part',value('screen_text')),'screen_text'));
    else spec.lines.forEach((line,i)=>{if(i)canvasText.append(document.createTextNode('\n'));if(line.field||line.phone)canvasText.append(pick(make('button','studio-text-part',line.phone?previewPhone(line.text):value(line.field)),line.phone?'contact_phone':line.field));else canvasText.append(make('span','studio-protected-text',line.text));});
    let gi=0;
    function fixed(part){const row=make('div','bot-ui-preview-row');part.fixed.forEach(b=>{const el=pick(make('button','bot-ui-preview-button studio-fixed',b.field?value(b.field):b.text),b.field||'protected');if(!b.field){el.setAttribute('aria-label',b.text+' — защищённый элемент');const lock=make('span','studio-lock','🔒');lock.setAttribute('aria-hidden','true');el.append(lock);}row.append(el);});canvasRows.append(row);}
    spec.parts.forEach(part=>{if(!part.group){fixed(part);return;}const groupIndex=gi++, wrapper=make('div','studio-drag-group');wrapper.dataset.group=groupIndex;const rows=groups[groupIndex];
      const canMove=rows.flat().length>1&&typeof window.Sortable==='function';
      function rowElement(items,newRow=false){const row=make('div',newRow?'studio-drop-row':'bot-ui-preview-row');row.dataset.sortRow='true';if(newRow)row.setAttribute('aria-label','Создать строку');items.forEach(slot=>{const el=pick(make('button','bot-ui-preview-button studio-movable'),spec.fields[slot]);el.dataset.slot=slot;if(canMove){const handle=make('span','studio-handle','⠿');handle.setAttribute('aria-hidden','true');el.append(handle);}el.append(document.createTextNode(value(spec.fields[slot])));row.append(el);});wrapper.append(row);if(canMove){sortables.push(new window.Sortable(row,{group:{name:'studio-'+groupIndex,pull:true,put:true},draggable:'[data-slot]',handle:'.studio-handle',animation:matchMedia('(prefers-reduced-motion: reduce)').matches?0:150,emptyInsertThreshold:10,fallbackTolerance:4,delayOnTouchOnly:true,delay:100,onMove:e=>e.from===e.to||e.to.querySelectorAll('[data-slot]').length<3,onStart:()=>{studio.dataset.dragging='true';},onEnd:()=>{delete studio.dataset.dragging;const next=[...wrapper.querySelectorAll('[data-sort-row]')].map(r=>[...r.querySelectorAll('[data-slot]')].map(b=>b.dataset.slot)).filter(r=>r.length);if(validRows(next,original[groupIndex].flat())&&!same(next,groups[groupIndex])){groups[groupIndex]=next;setTimeout(changedLayout,0);}else setTimeout(renderPreview,0);}}));}}
      if(canMove)rowElement([],true);rows.forEach(r=>{rowElement(r);if(canMove)rowElement([],true);});canvasRows.append(wrapper);
    });select(selected);status();
  }
  function changedLayout(){if(layout)layout.value='custom';syncComposition();record();renderControls();renderPreview();}
  function renderControls(){controls.replaceChildren();groups.forEach((rows,gi)=>{if(rows.flat().length<2)return;const section=make('div','bot-ui-group');section.append(make('strong','','Группа '+(gi+1)));rows.forEach((r,ri)=>{const box=make('div','bot-ui-group-row');box.append(make('small','muted','Строка '+(ri+1)));r.forEach((slot,ci)=>{const item=make('div','bot-ui-group-item');item.append(make('span','',spec.labels[slot]));const flat=rows.flat(),pos=flat.indexOf(slot);const shift=delta=>{const other=flat[pos+delta],tr=rows.findIndex(x=>x.includes(other)),tc=rows[tr].indexOf(other);rows[ri][ci]=other;rows[tr][tc]=slot;changedLayout();};item.append(button('↑',spec.labels[slot]+': раньше',pos===0,()=>shift(-1)),button('↓',spec.labels[slot]+': позже',pos===flat.length-1,()=>shift(1)));if(ci>0)item.append(button('↵',spec.labels[slot]+': начать новую строку',false,()=>{rows.splice(ri+1,0,r.splice(ci));changedLayout();}));box.append(item);});if(ri>0)box.append(button('Объединить с предыдущей','Объединить строки '+ri+' и '+(ri+1),rows[ri-1].length+r.length>3,()=>{rows[ri-1].push(...r);rows.splice(ri,1);changedLayout();}));section.append(box);});controls.append(section);});form.querySelector('[data-layout-editor]').hidden=!groups.some(g=>g.flat().length>1);}
  function restore(s){groups=clone(s.groups);Object.entries(s.values).forEach(([k,v])=>field(k).value=v);if(layout)layout.value=s.layout;syncComposition();renderControls();renderPreview();}
  undo.hidden=redo.hidden=false;undo.addEventListener('click',()=>{if(index>0)restore(history[--index]);});redo.addEventListener('click',()=>{if(index<history.length-1)restore(history[++index]);});
  form.addEventListener('input',e=>{if(e.target===layout)return;record();renderPreview();});
  if(layout)layout.addEventListener('change',()=>{if(spec.presets[layout.value])groups=[clone(spec.presets[layout.value])];syncComposition();record();renderControls();renderPreview();});
  form.querySelector('[data-default-layout]').addEventListener('click',()=>{groups=clone(spec.defaults);if(layout)layout.value='mixed';syncComposition();record();renderControls();renderPreview();});
  form.addEventListener('reset',e=>{e.preventDefault();restore(initial);record();status();});
  form.addEventListener('invalid',e=>{const name=e.target.name;if(name){select(name,true);}},true);
  form.addEventListener('submit',()=>{submitting=true;});
  window.addEventListener('beforeunload',e=>{if(!submitting&&!same(snapshot(),initial)){e.preventDefault();e.returnValue='';}});
  studio.querySelector('[data-all-fields]').hidden=false;stateLabel.hidden=false;studio.querySelector('[data-all-fields]').addEventListener('click',()=>select(null));
  studio.querySelector('[data-search-box]').hidden=false;studio.querySelector('[data-screen-search]').addEventListener('input',e=>{const q=e.target.value.trim().toLocaleLowerCase('ru');let visible=0;studio.querySelectorAll('[data-screen-group]').forEach(g=>{let count=0;g.querySelectorAll('a').forEach(a=>{a.hidden=!(a.textContent+' '+g.querySelector('h3').textContent).toLocaleLowerCase('ru').includes(q);if(!a.hidden)count++;});g.hidden=!count;visible+=count;});studio.querySelector('[data-no-screens]').hidden=visible!==0;});
  studio.querySelectorAll('[data-collapse]').forEach(b=>{b.hidden=false;b.addEventListener('click',()=>{const name=b.dataset.collapse;if(studio.dataset[name+'Collapsed']==='true'){expand(name);return;}studio.dataset[name+'Collapsed']='true';b.setAttribute('aria-expanded','false');b.setAttribute('aria-label',name==='registry'?'Развернуть навигатор':'Развернуть свойства');b.textContent=name==='registry'?'›':'‹';});});
  studio.querySelector('.studio-mobile-tabs').hidden=false;tabs.forEach(b=>b.addEventListener('click',()=>tab(b.dataset.studioTab)));
  studio.querySelector('[data-drag-notice]').hidden=typeof window.Sortable==='function'||!groups.some(g=>g.flat().length>1);studio.dataset.js='true';tab('canvas');renderControls();renderPreview();select(spec.home?'screen_text':null);
})();
