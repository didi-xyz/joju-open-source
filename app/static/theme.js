// Select a palette before the first paint. Store only an explicit choice.
(() => {
  const key = 'joju:theme'
  const system = matchMedia('(prefers-color-scheme: dark)')
  const root = document.documentElement
  const bar = document.querySelector('meta[name="theme-color"]')
  let choice

  function apply() {
    const dark = choice === 'dark' || (choice !== 'light' && system.matches)
    root.dataset.theme = dark ? 'dark' : 'light'
    bar.content = dark ? '#0f1d1c' : '#f8f8f5'
  }

  try { choice = localStorage.getItem(key) } catch {}
  apply()
  system.addEventListener?.('change', apply)
  window.addEventListener('storage', event => {
    if (event.key === key || event.key === null) {
      choice = event.newValue
      apply()
    }
  })
  // The free editor replaces its header on language changes.
  document.addEventListener('click', event => {
    if (!event.target.closest('[data-theme-switch]')) return
    choice = root.dataset.theme === 'light' ? 'dark' : 'light'
    apply()
    try { localStorage.setItem(key, choice) } catch {}
  })
})()
