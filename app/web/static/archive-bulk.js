"use strict";
const archiveForm = document.getElementById("bulk-archive-form");
if (archiveForm) {
    const all = document.getElementById("bulk-select-all");
    const choices = Array.from(archiveForm.querySelectorAll('input[name="selected"]'));
    const sync = () => {
        all.checked = choices.every(input => input.checked);
        all.indeterminate = !all.checked && choices.some(input => input.checked);
    };
    all.addEventListener("change", () => { choices.forEach(input => { input.checked = all.checked; }); sync(); });
    choices.forEach(input => input.addEventListener("change", sync));
    sync();
}
