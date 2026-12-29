// Local calculations and printing. No storage, background uploads or external libraries.
(() => {
  const byId = id => document.getElementById(id)
  const form = byId('wr-form')
  const field = name => form.elements.namedItem(name)
  const rows = byId('wr-rows')
  const paper = byId('wr-paper')
  const example = byId('wr-example')
  const money = new Intl.NumberFormat(document.documentElement.lang + '-CH', {
    minimumFractionDigits: 2, maximumFractionDigits: 2
  })
  const today = new Date()
  const date = [today.getFullYear(), String(today.getMonth()+1).padStart(2,'0'), String(today.getDate()).padStart(2,'0')].join('-')
  const duration = m => Math.floor(m / 60) + ' h ' + String(m % 60).padStart(2, '0') + ' min'
  const inputs = row => Array.from(row.querySelectorAll('input'))

  function add(day = date) {
    const row = byId('wr-template').content.firstElementChild.cloneNode(true)
    const [dayField] = inputs(row)
    dayField.value = day
    row.querySelector('button').addEventListener('click', () => {
      if (rows.childElementCount === 1) return
      row.remove()
      update()
      byId('wr-add').focus()
    })
    rows.append(row)
    return row
  }

  function update() {
    let minutes = 0
    let complete = true
    let invalidShift = null
    let overlap = null
    const shifts = []
    const entries = []
    for (const row of rows.children) {
      const [day, task, start, end, pause] = inputs(row)
      const elapsed = (end.valueAsNumber - start.valueAsNumber) / 60000 - Number(pause.value)
      const invalid = !pause.validity.valid || (start.value && end.value && (!Number.isInteger(elapsed) || elapsed <= 0))
      if (invalid && !invalidShift) invalidShift = end
      const collision = !invalid && day.value && start.value && end.value && shifts.some(
        s => s.day === day.value && start.value < s.end && s.start < end.value)
      if (collision && !overlap) overlap = start
      const ready = day.value && start.value && end.value && !invalid && !collision
      row.querySelector('strong').textContent = ready ? duration(elapsed) : '–'
      row.querySelector('button').disabled = rows.childElementCount === 1
      row.classList.toggle('wr-invalid', Boolean(invalid || collision))
      if (!ready) {
        complete = false
        continue
      }
      shifts.push({day:day.value, start:start.value, end:end.value})
      minutes += elapsed
      entries.push([day.value.split('-').reverse().join('.'), task.value.trim(), start.value, end.value, pause.value || '0', duration(elapsed)])
    }
    byId('wr-error').hidden = !invalidShift
    byId('wr-overlap').hidden = !overlap
    byId('wr-add').disabled = rows.childElementCount >= 31
    example.hidden = rows.childElementCount !== 1 || !!field('rate').value ||
      inputs(rows.firstElementChild).slice(1).some(input => input.value) || field('day').value !== date
    const rate = field('rate')
    const [francs, cents=''] = rate.value.split(/[.,]/)
    const hourly = Number(francs) * 100 + Number(cents.padEnd(2,'0'))
    // One rounding, after summing all minutes. All intermediates are safe integers.
    const amount = Math.floor((minutes * hourly + 30) / 60)
    const invalidRate = rate.validity.patternMismatch || (rate.value !== '' && (!hourly || (complete && !amount)))
    byId('wr-rate-error').hidden = !invalidRate
    byId('wr-hours').textContent = complete ? duration(minutes) : '–'
    byId('wr-net').textContent = complete && hourly && !invalidRate ? 'CHF ' + money.format(amount / 100) : '–'
    return {entries, complete, invalidShift, invalidRate, hourly, overlap}
  }

  function validate(invoice) {
    const state = update()
    if (!form.reportValidity()) return false
    if (state.invalidShift || state.overlap) {
      const shift = state.invalidShift || state.overlap
      shift.focus()
      return false
    }
    if (state.invalidRate || (invoice && !state.hourly)) {
      byId('wr-rate-error').hidden = false
      field('rate').focus()
      return false
    }
    return state.complete
  }

  function preparePaper(blank) {
    const {entries, hourly, complete, invalidRate} = update()
    const showTotals = !blank && complete && !invalidRate
    const setFields = (selector, values) => {
      paper.querySelectorAll(selector).forEach((el, i) => { el.textContent = blank ? '' : values[i] })
    }
    setFields('.wr-print-meta strong', ['business','customer','project'].map(key => field(key).value.trim()))
    setFields('.wr-print-total strong', [
      showTotals && hourly ? money.format(hourly / 100) : '',
      showTotals ? byId('wr-hours').textContent : '',
      showTotals && hourly ? byId('wr-net').textContent : ''
    ])
    const body = paper.querySelector('tbody')
    body.replaceChildren()
    const lines = blank ? Array.from({length:10}, () => Array(6).fill('')) : entries
    for (const values of lines) {
      const row = body.insertRow()
      for (const value of values) row.insertCell().textContent = value
    }
  }

  let printBlank = false
  function print(blank) {
    printBlank = blank
    preparePaper(blank)
    window.print()
  }
  window.addEventListener('beforeprint', () => preparePaper(printBlank))
  window.addEventListener('afterprint', () => { printBlank = false })
  byId('wr-blank').addEventListener('click', () => print(true))
  byId('wr-print').addEventListener('click', () => { if (validate(false)) print(false) })
  byId('wr-add').addEventListener('click', () => {
    if (rows.childElementCount >= 31) return
    const row = add(inputs(rows.lastElementChild)[0].value || date)
    update()
    inputs(row)[0].focus()
  })
  example.addEventListener('click', () => {
    field('start').value = '08:00'
    field('end').value = '12:00'
    field('pause').value = '15'
    field('rate').value = '100'
    update()
  })
  form.addEventListener('submit', event => {
    if (!byId('wr-invoice') || event.submitter !== byId('wr-invoice') || !validate(true)) event.preventDefault()
  })
  form.addEventListener('keydown', event => {
    if (event.key === 'Enter' && event.target.matches('input')) event.preventDefault()
  })
  form.addEventListener('input', update)
  add()
  update()
})()
