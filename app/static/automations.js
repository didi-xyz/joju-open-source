function automationInbox() {
  return {
    tab:'inbox', busy:false,
    init() {this.selectTab()},
    previewSchedule(form) {
      const { number, first, months } = form.elements
      const customer = form.querySelector('[data-customer]')
      const option = Array.from(form.querySelector('datalist').options).find(o => o.value === number.value.trim())
      customer.textContent = option?.label || ''
      customer.hidden = !option
      const dates = form.querySelector('[data-dates]')
      dates.hidden = !first.valueAsDate || !first.validity.valid
      if (dates.hidden) return
      const start = first.valueAsDate
      const anchor = first.value === first.defaultValue ? Number(form.dataset.anchor) : start.getUTCDate()
      const next = new Date(Date.UTC(start.getUTCFullYear(), start.getUTCMonth() + Number(months.value) + 1, 0))
      next.setUTCDate(Math.min(anchor, next.getUTCDate()))
      dates.querySelector('span').textContent = [start, next].map(date => formatDate(date.toISOString())).join(' · ')
    },
    selectTab() {
      const name = location.hash.slice(1)
      this.tab = ['schedule','rules','history'].includes(name) ? name : 'inbox'
      if (this.tab === 'inbox') {
        this.$nextTick(() => document.querySelector('#due-drafts')?.requestSubmit())
      }
    },
    async submitTask(event) {
      const form = event.target
      if (!form.matches('form[data-task]')) return
      event.preventDefault()
      if (this.busy) return
      this.busy = true
      const button = event.submitter || form.querySelector('button')
      const data = new FormData(form)
      if (event.submitter?.name) data.set(event.submitter.name, event.submitter.value)
      button.disabled = true
      try {
        const result = await api(form.getAttribute('action'), 'POST', data)
        const next = new URL(result.next, location.origin)
        if (next.origin !== location.origin) throw new Error()
        if (next.pathname === location.pathname && next.search === location.search) {
          history.replaceState(null, '', next.href)
          location.reload()
        } else location.assign(next.href)
      } catch(error) {
        this.busy = false
        button.disabled = false
        const scheduling = form.querySelector('[name="first"]')
        const message = scheduling && [404,409].includes(error.status)
          ? tr('Choose an active issued invoice without an existing schedule, or check the next date.',
            'Wähle eine aktive, ausgestellte Rechnung ohne Zeitplan oder prüfe das nächste Datum.',
            'Choisissez une facture active émise sans planification ou vérifiez la prochaine date.',
            'Scegli una fattura emessa attiva senza pianificazione o verifica la prossima data.')
          : error.status === 409
            ? tr('This task changed. Reload the inbox before continuing.',
              'Die Aufgabe wurde geändert. Lade den Posteingang neu.',
              'Cette tâche a changé. Rechargez la boîte de réception.',
              'L’attività è cambiata. Ricarica la posta in arrivo.')
            : (error.message || tr('Request failed. Try again.','Anfrage fehlgeschlagen. Erneut versuchen.'))
        toast(message, 'error')
      }
    }
  }
}
