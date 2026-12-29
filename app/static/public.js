document.querySelectorAll('select[data-language-path]').forEach(select => {
  select.addEventListener('change', () => {
    const url = new URL(select.dataset.languagePath, location.origin)
    if (url.pathname === '/') url.pathname = '/' + select.value + '/'
    else url.searchParams.set('lang', select.value)
    url.hash = location.hash
    location.assign(url)
  })
})
if (window.lucide) lucide.createIcons({attrs:{'stroke-width':1.8, 'aria-hidden':'true'}})

// Share the fixed public URL only. It never includes form data, query strings
// supplied by the visitor, or private links from another page.
document.querySelectorAll('.tool-share').forEach(section => {
  const button = section.querySelector('button')
  const link = section.querySelector('input')
  const status = section.querySelector('[role=status]')
  const hint = status.textContent
  let reset
  section.hidden = false
  button.addEventListener('click', async () => {
    clearTimeout(reset)
    status.textContent = hint
    try {
      await navigator.clipboard.writeText(link.value)
      link.hidden = true
      status.textContent = button.dataset.copied
      reset = setTimeout(() => { status.textContent = hint }, 3500)
    } catch {
      link.hidden = false
      link.focus()
      link.select()
    }
  })
})
