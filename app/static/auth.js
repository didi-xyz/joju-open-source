lucide.createIcons()
document.addEventListener('change', event => {
  if (event.target.matches('select[name=lang]')) {
    const url = new URL(window.location.href)
    url.searchParams.set('lang', event.target.value)
    window.location.assign(url)
  }
})
