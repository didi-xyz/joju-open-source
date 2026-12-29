(() => {
  const range = document.querySelector('.rp-range')
  const preset = range.querySelector('#rp-period')
  const { start, end } = range.elements
  const open = document.querySelector('#rp-export')
  const dialog = document.querySelector('#rp-dialog')
  const form = dialog.querySelector('form')
  const count = form.querySelector('output')
  const pending = document.querySelector('.rp-pending')
  const appliedCurrency = range.elements.currency.querySelector('option[selected]').value

  function validate() {
    for (const field of [start,end]) {
      field.nextElementSibling.firstElementChild.textContent = formatDate(field.value)
    }
    end.min = start.value
    const changed = start.value !== start.defaultValue || end.value !== end.defaultValue ||
      range.elements.currency.value !== appliedCurrency
    open.disabled = changed || !open.hasAttribute('data-available')
    pending.hidden = !changed
  }
  preset.addEventListener('change', () => {
    if (preset.value === 'custom') {
      start.focus()
      return
    }
    const period = preset.selectedOptions[0].dataset
    start.value = period.start
    end.value = period.end
    validate()
  })
  for (const field of [start, end]) {
    field.addEventListener('input', () => {
      preset.value = 'custom'
      validate()
    })
  }
  range.elements.currency.addEventListener('change', validate)

  function refresh() {
    if (!count) return
    const {currency, cancelled} = form.elements
    const selected = currency.selectedOptions[0].dataset
    const files = Number(selected.count) + (cancelled?.checked ? Number(selected.cancelled) : 0)
    count.value = String(files)
    for (const button of form.querySelectorAll('[formaction]')) button.disabled = !files
  }
  open.addEventListener('click', () => {
    refresh()
    dialog.showModal()
  })
  validate()
  window.addEventListener('pageshow', validate)
  form.addEventListener('change', refresh)
  form.querySelector('.icon-btn').addEventListener('click', () => dialog.close())
  form.addEventListener('submit', () => {
    dialog.close()
    toast(tr('Preparing download…', 'Download wird vorbereitet…', 'Préparation du téléchargement…', 'Preparazione del download…'))
  })
  for (const button of document.querySelectorAll('.rp-bucket')) {
    button.addEventListener('click', () => button.focus())
    button.addEventListener('keydown', event => {
      if (event.key === 'Escape') button.blur()
    })
  }
})()
