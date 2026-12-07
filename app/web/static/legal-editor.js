'use strict';
const editor = document.getElementById('legal-template');
if (editor) {
  document.querySelectorAll('.legal-variable').forEach(button => {
    button.addEventListener('click', () => {
      editor.setRangeText(button.dataset.token, editor.selectionStart, editor.selectionEnd, 'end');
      editor.focus();
    });
  });
}
