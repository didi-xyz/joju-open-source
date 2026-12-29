// Session-only workspace assistant. User input and records are always rendered as text.
(() => {
  const launch = document.getElementById('open-chat')
  const template = document.getElementById('joju-chat')
  if (!launch || !template) return
  launch.addEventListener('click', () => {
    const dialog = template.content.firstElementChild.cloneNode(true)
    const log = dialog.querySelector('.ju-log')
    const form = dialog.querySelector('form')
    const input = form.querySelector('input')
    const suggestions = dialog.querySelector('.ju-start')
    const controller = new AbortController()
    const {signal} = controller

    function append(parent, tag, text, className) {
      const el = document.createElement(tag)
      if (className) el.className = className
      if (text) el.textContent = text
      parent.append(el)
      return el
    }

    function respond(box, answer) {
      if (answer.title) {
        const title = append(box, 'h3', answer.title)
        if (answer.count != null) append(title, 'span', String(answer.count))
      }
      if (answer.note) append(box, 'p', answer.note)
      for (const amount of answer.totals || []) append(box, 'strong', amount)
      for (const row of answer.items || []) {
        const item = append(box, row.href ? 'a' : 'div', null, 'ju-item')
        if (row.href) item.href = row.href
        const label = append(item, 'div', row.label)
        if (row.note) append(label, 'small', row.note)
        if (row.value) append(item, 'span', row.value)
      }
      if (answer.href) {
        const text = tr('Open in Joju', 'In Joju öffnen', 'Ouvrir dans Joju', 'Apri in Joju')
        append(box, 'a', text + ' →', 'ju-link').href = answer.href
      }
    }

    async function ask(question) {
      if (!question || form.ariaBusy === 'true') return
      form.ariaBusy = 'true'
      form.querySelector('button').disabled = true
      suggestions.hidden = true
      const turn = append(log, 'div', null, 'ju-turn')
      append(turn, 'div', question, 'ju-question')
      const box = append(turn, 'div', '…', 'ju-reply')
      input.value = ''
      input.focus({preventScroll: true})
      turn.scrollIntoView({block:'start'})
      try {
        const answer = await api('/api/chat', 'POST', {question}, {signal, cache:'no-store'})
        box.replaceChildren()
        respond(box, answer)
      } catch (err) {
        if (signal.aborted) return
        box.textContent = err.status === 409 || err.status === 401
          ? tr('Reload this page to continue.', 'Bitte lade die Seite neu.', 'Rechargez la page pour continuer.', 'Ricarica la pagina per continuare.')
          : tr('Please try again in a moment.', 'Versuche es gleich nochmals.', 'Réessayez dans un instant.', 'Riprova tra un momento.')
      } finally {
        form.ariaBusy = 'false'
        form.querySelector('button').disabled = false
        if (log.childElementCount > 20) log.firstElementChild.remove()
        turn.scrollIntoView({block:'start'})
      }
    }
    for (const button of suggestions.querySelectorAll('button'))
      button.addEventListener('click', () => ask(button.textContent.trim()))
    form.addEventListener('submit', event => {
      event.preventDefault()
      ask(input.value.trim())
    })
    dialog.querySelector('.ju-head button').addEventListener('click', () => dialog.close())
    dialog.addEventListener('close', () => {
      controller.abort()
      dialog.remove()
    })
    window.addEventListener('pagehide', () => dialog.close(), {signal})
    // Keep the composer reachable with a mobile on-screen keyboard.
    if (window.visualViewport) {
      const fit = () => {
        dialog.style.setProperty('--visible', visualViewport.height + 'px')
        dialog.style.setProperty('--top', visualViewport.offsetTop + 'px')
      }
      visualViewport.addEventListener('resize', fit, {signal})
      visualViewport.addEventListener('scroll', fit, {signal})
      fit()
    }
    document.body.append(dialog)
    refreshIcons()
    dialog.showModal()
  })
})()
