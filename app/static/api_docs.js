(() => {
  const guide = document.querySelector('.api-docs')
  for (const sample of guide.querySelectorAll('.api-code')) {
    const panels = sample.querySelectorAll('.api-snippet')
    const tabs = sample.querySelectorAll('[data-shell]')
    const copy = sample.querySelector('.api-codebar > button')
    const label = copy.querySelector('span')
    const original = label.textContent
    let timer
    function choose(name) {
      for (const item of panels) item.hidden = item.id !== name
      for (const tab of tabs) tab.setAttribute('aria-pressed', String(tab.dataset.shell === name))
      label.textContent = original
    }
    for (const tab of tabs) tab.addEventListener('click', () => choose(tab.dataset.shell))
    choose(tabs[0].dataset.shell)
    sample.querySelector('.api-codebar').hidden = false

    copy.addEventListener('click', async () => {
      const code = sample.querySelector('.api-snippet:not([hidden]) code')
      try {
        await navigator.clipboard.writeText(code.textContent)
        label.textContent = sample.dataset.copied
      } catch {
        const range = document.createRange()
        range.selectNodeContents(code)
        const selection = window.getSelection()
        selection.removeAllRanges()
        selection.addRange(range)
        label.textContent = sample.dataset.select
      }
      clearTimeout(timer)
      timer = setTimeout(() => { label.textContent = original }, 2400)
    })
  }

  const nav = guide.querySelector('.api-index')
  const links = [...nav.querySelectorAll('a')].filter(link => document.getElementById(link.hash.slice(1)))
  const sections = links.map(link => document.querySelector(link.hash))
  let current
  function highlight() {
    let active = 0
    sections.forEach((el, i) => {
      if (el.getBoundingClientRect().top < 100) active = i
    })
    if (innerHeight + scrollY >= document.documentElement.scrollHeight - 2) active = links.length - 1
    if (current === active) return
    links[current]?.removeAttribute('aria-current')
    links[active].setAttribute('aria-current', 'location')
    current = active
    const box = links[active].getBoundingClientRect()
    const container = nav.getBoundingClientRect()
    if (nav.scrollWidth > nav.clientWidth && (box.left < container.left || box.right > container.right)) {
      nav.scrollLeft += box.left - container.left - 16
    } else if (nav.scrollHeight > nav.clientHeight && (box.top < container.top || box.bottom > container.bottom)) {
      nav.scrollTop += box.top - container.top - 20
    }
  }
  window.addEventListener('scroll', highlight, {passive:true})
  window.addEventListener('resize', highlight)
  highlight()
})()
