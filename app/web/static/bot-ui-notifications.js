(() => {
  'use strict';
  const preview = document.querySelector('[data-notice-preview]');
  const input = document.querySelector('[data-notice-heading]');
  if (!preview || !input) return;
  const samples = JSON.parse(preview.dataset.samples);
  const mode = document.querySelector('[data-notice-mode]');
  function render() {
    const lines = samples[mode.value].split('\n');
    // Builders put the event heading on line 3, followed by the protected request number.
    const prefix = preview.dataset.original + ' № ';
    if (lines[2].startsWith(prefix)) lines[2] = input.value + ' № ' + lines[2].slice(prefix.length);
    preview.querySelector('[data-notice-text]').textContent = lines.join('\n');
  }
  input.addEventListener('input', render);
  mode.addEventListener('change', render);
  const reset = document.querySelector('[data-notice-default]');
  reset.addEventListener('click', () => { input.value = reset.dataset.noticeDefault; input.dispatchEvent(new Event('input', {bubbles:true})); });
})();
