/* Local-only scenario navigation. Never send data or invoke Telegram callbacks. */
(() => {
  'use strict';
  const root = document.querySelector('[data-ui-simulator]');
  if (!root) return;
  const graphs = JSON.parse(root.dataset.graphs);
  const q = name => root.querySelector(`[data-sim-${name}]`);
  const start = q('start'), mode = q('mode'), back = q('back');
  let current, trail = [];
  const graph = () => graphs[mode.value];
  const node = () => graph().nodes[current];
  const makeButton = (item, preview) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = preview ? 'bot-ui-preview-button' : 'secondary';
    button.textContent = item.text;
    button.addEventListener('click', () => go(item.next));
    return button;
  };
  function render() {
    const item = node();
    q('text').textContent = item.text;
    const image = q('media');
    if (image) {
      const keys = JSON.parse(root.dataset.mediaKeys || '[]');
      image.hidden = !keys.includes(item.screen);
      if (image.hidden) image.removeAttribute('src');
      else image.src = '/bot-ui/media/' + encodeURIComponent(item.screen) + '/' + root.dataset.revision;
    }
    const rows = item.rows.map(row => {
      const div = document.createElement('div');
      div.className = 'bot-ui-preview-row';
      row.forEach(b => div.append(makeButton(b, true)));
      return div;
    });
    q('buttons').replaceChildren(...rows);
    q('extra').hidden = !item.extra.length;
    q('extra-buttons').replaceChildren(...item.extra.map(b => makeButton(b, false)));
    back.disabled = !trail.length;
    const entries = [...trail, current].slice(-15).map(key => {
      const li = document.createElement('li');
      li.textContent = graph().nodes[key].title;
      return li;
    });
    q('trail').replaceChildren(...entries);
    q('location').textContent = `Текущий экран: ${item.title}`;
    q('edit').hidden = !item.screen;
    q('edit').href = item.screen === 'home' || !item.screen ? '/bot-ui' : '/bot-ui/screens/' + encodeURIComponent(item.screen);
  }
  function go(target) {
    if (!Object.hasOwn(graph().nodes, target)) return;
    if (target !== current) {
      trail.push(current);
      if (trail.length > 100) trail.shift();
      current = target;
    }
    render();
  }
  function reset() { trail = []; current = start.value; render(); }
  start.addEventListener('change', reset);
  mode.addEventListener('change', reset);
  q('reset').addEventListener('click', reset);
  back.addEventListener('click', () => { if (trail.length) { current = trail.pop(); render(); } });
  reset();
})();
