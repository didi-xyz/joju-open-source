// No form submission or storage. Only the visitor can open their own mail app.
(() => {
  const byId = id => document.getElementById('reminder-' + id)
  const fields = document.querySelector('.reminder-fields')
  const articles = Array.from(byId('letters').querySelectorAll('article'))
  const number = byId('number'), amount = byId('amount'), currency = byId('currency')
  const deadline = byId('deadline'), mail = byId('mail'), status = byId('status')
  const feedback = byId('feedback')
  const copy = byId('copy')
  const missing = input => '[' + input.labels[0].textContent.trim() + ']'
  let message = ''

  function formatBalance(raw) {
    const match = /^(\d{1,12}|\d{1,3}(?:['’ \u00a0\u202f]\d{3}){1,3})(?:[.,](\d{1,2}))?$/.exec(raw)
    if (!match || !/[1-9]/.test(raw)) return ''
    const unit = match[1].replace(/\D/g, '').replace(/^0+(?=\d)/, '')
    const separator = document.documentElement.lang === 'fr' ? ',' : '.'
    return currency.value + ' ' + unit + separator + (match[2] || '').padEnd(2, '0')
  }

  function update() {
    const active = Number(fields.querySelector('input:checked').value)
    articles.forEach((article, index) => { article.hidden = index !== active })
    const raw = amount.value.trim()
    const values = {
      number: number.value.trim(),
      amount: formatBalance(raw),
      deadline: deadline.value.split('-').reverse().join('.'),
    }
    const example = !values.number && !raw && !deadline.value && currency.value === 'CHF'
    const complete = values.number && values.amount && values.deadline
    const invalid = Boolean(raw && !values.amount)
    byId('error').hidden = !invalid
    amount.setAttribute('aria-invalid', String(invalid))
    status.textContent = example ? status.dataset.example : status.dataset.preview
    feedback.textContent = ''
    const [subject, body] = Array.from(articles[active].querySelectorAll('[data-pattern]'), el => {
      if (!el.dataset.example) el.dataset.example = el.textContent
      el.textContent = example ? el.dataset.example : el.dataset.pattern.replace(
        /\{(number|amount|deadline)\}/g, (_, key) => values[key] || missing(byId(key)))
      return el.textContent
    })
    message = subject + '\n\n' + body
    mail.setAttribute('aria-disabled', String(!complete))
    if (complete) {
      const encode = text => encodeURIComponent(text.toWellFormed ? text.toWellFormed() : text)
      mail.href = 'mailto:?subject=' + encode(subject) + '&body=' + encode(body.replace(/\n/g, '\r\n'))
    } else {
      mail.removeAttribute('href')
    }
  }
  copy.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(message)
      feedback.textContent = feedback.dataset.copied
    } catch {
      window.getSelection()?.selectAllChildren(byId('letters').querySelector('article:not([hidden])'))
      feedback.textContent = feedback.dataset.manual
    }
  })
  fields.addEventListener('input', update)
  fields.addEventListener('change', update)
  window.addEventListener('pageshow', update)
  update()
  fields.hidden = false
  document.querySelector('.reminder-actions').hidden = false
})()
