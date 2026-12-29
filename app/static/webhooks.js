for (const group of document.querySelectorAll('.wh-group')) {
  const boxes = [...group.querySelectorAll('input[name="event"]')];
  const select = group.querySelector('[data-select]');
  const clear = group.querySelector('[data-clear]');
  const update = () => {
    const count = boxes.filter(box => box.checked).length;
    group.querySelector('summary span').textContent = count + ' / ' + boxes.length;
    select.disabled = count === boxes.length;
    clear.disabled = !count;
  };
  group.addEventListener('change', update);
  for (const button of [select, clear]) {
    button.hidden = false;
    button.addEventListener('click', () => {
      for (const box of boxes) box.checked = button === select;
      update();
    });
  }
  update();
}

const copySigningSecret = document.querySelector('[data-copy-secret]');
if (copySigningSecret) {
  copySigningSecret.hidden = false;
  copySigningSecret.addEventListener('click', async () => {
    const secret = document.getElementById('webhook-secret');
    const label = copySigningSecret.querySelector('span');
    try {
      await navigator.clipboard.writeText(secret.textContent);
      label.textContent = copySigningSecret.dataset.copied;
    } catch {
      window.getSelection().selectAllChildren(secret);
      label.textContent = copySigningSecret.dataset.selected;
    }
  });
}
