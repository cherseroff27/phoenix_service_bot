'use strict';
(() => {
  const index = document.querySelector('[data-guide-index]');
  if (index && matchMedia('(max-width: 900px)').matches) index.open = false;
  const guides = [...document.querySelectorAll('[data-guide]')];
  guides.forEach(guide => {
    const steps = [...guide.querySelectorAll('[data-guide-step]')];
    const progress = guide.querySelector('progress');
    const count = guide.querySelector('[data-guide-count]');
    const reset = guide.querySelector('[data-guide-reset]');
    function update() {
      const completed = steps.filter(x => x.checked).length;
      progress.value = completed;
      count.textContent = `${completed} / ${steps.length}`;
    }
    steps.forEach(step => step.addEventListener('change', update));
    reset.addEventListener('click', () => { steps.forEach(x => { x.checked = false; }); update(); });
    reset.hidden = false;
    guide.querySelector('.ph-guide-progress').hidden = false;
    update();
  });
  function reveal() {
    const guide = guides.find(x => '#' + x.id === location.hash);
    if (guide) guide.open = true;
  }
  window.addEventListener('hashchange', reveal);
  reveal();
})();
