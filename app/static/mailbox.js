// Preview locally with sample data. Empty fields stay empty on save so each
// document can still use its language and current payment status.
for (const section of document.querySelectorAll('.mail-template')) {
  const example = JSON.parse(section.dataset.example);
  const subject = section.querySelector('input');
  const body = section.querySelector('textarea');
  const state = section.querySelector('[data-standard]');
  const fields = section.querySelector('select');
  const reset = section.querySelector('[data-reset]');
  const title = section.querySelector('.mail-example strong');
  const message = section.querySelector('.mail-example p');
  let target = body;
  let previous;

  function expand(value) {
    return value.trim().replace(/\{(\w+)\}/g, (token, key) =>
      Object.hasOwn(example.fields, key) ? example.fields[key] : token);
  }

  function refresh() {
    const custom = subject.value.trim() || body.value.trim();
    state.textContent = custom ? state.dataset.custom : state.dataset.standard;
    reset.hidden = !custom && !previous;
    reset.textContent = previous ? reset.dataset.undo : reset.dataset.reset;
    title.textContent = expand(subject.value).replace(/\s+/g, ' ').slice(0, 240) || example.subject;
    message.textContent = expand(body.value) || example.body;
  }

  for (const field of [subject, body]) {
    field.addEventListener('focus', () => { target = field; });
    field.addEventListener('input', () => {
      previous = null;
      refresh();
    });
  }

  fields.addEventListener('focus', () => {
    const room = target.maxLength - target.value.length + target.selectionEnd - target.selectionStart;
    for (const option of fields.options) {
      if (option.value) option.disabled = option.value.length > room;
    }
  });
  fields.addEventListener('change', () => {
    const token = fields.value;
    fields.value = '';
    target.focus();
    target.setRangeText(token, target.selectionStart, target.selectionEnd, 'end');
    target.dispatchEvent(new Event('input', {bubbles: true}));
  });

  reset.addEventListener('click', () => {
    if (previous) {
      [subject.value, body.value] = previous;
      previous = null;
    } else {
      previous = [subject.value, body.value];
      subject.value = body.value = '';
    }
    refresh();
  });
  refresh();
}
