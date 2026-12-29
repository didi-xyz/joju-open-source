(() => {
  const tool = document.querySelector('.vat-tool')
  const amount = tool.querySelector('#vat-amount')
  const error = tool.querySelector('#vat-error')
  const base = tool.querySelector('#vat-base-label')
  const result = tool.querySelector('#vat-result-label')
  const [netLabel, grossLabel] = [base.textContent, result.textContent]
  const french = document.documentElement.lang === 'fr'

  function cents(raw) {
    let value = raw.trim().replace(/^CHF\s*|\s*CHF$/i, '').replace(/[’ \u202f\u00a0]/g, "'")
    if (/^[.,]\d{1,2}$/.test(value)) value = '0' + value
    // A pasted price can have continental or English grouping. A single
    // point or comma is always a decimal separator, never a thousands guess.
    if (/^\d{1,3}(,\d{3})+\.\d{1,2}$/.test(value)) value = value.replaceAll(',', '')
    if (/^\d{1,3}(\.\d{3})+,\d{1,2}$/.test(value)) value = value.replaceAll('.', '')
    const parts = /^(\d{1,12}|\d{1,3}(?:'\d{3}){1,3})(?:[.,](\d{0,2}))?$/.exec(value)
    if (!parts) return null
    return BigInt(parts[1].replaceAll("'", '')) * 100n + BigInt((parts[2] || '').padEnd(2, '0'))
  }

  function money(value) {
    const major = String(value / 100n).replace(/\B(?=(\d{3})+(?!\d))/g, french ? ' ' : '’')
    return 'CHF ' + major + (french ? ',' : '.') + String(value % 100n).padStart(2, '0')
  }

  function calculate() {
    const entered = cents(amount.value)
    const included = tool.querySelector('[name=vat-mode]:checked').value === 'gross'
    const rate = tool.querySelector('[name=vat-rate]:checked')
    error.hidden = entered !== null || !amount.value.trim()
    amount.setAttribute('aria-invalid', String(!error.hidden))
    base.textContent = included ? grossLabel : netLabel
    result.textContent = included ? netLabel : grossLabel
    tool.querySelector('#vat-percent').textContent = rate.labels[0].querySelector('b').textContent

    let values = ['—', '—', '—']
    if (entered !== null) {
      // Exact cents and rates in tenths of a percent. Round VAT once, half up.
      const factor = BigInt(rate.value)
      const divisor = included ? 1000n + factor : 1000n
      const tax = (entered * factor + divisor / 2n) / divisor
      values = [entered, tax, included ? entered - tax : entered + tax].map(money)
    }
    tool.querySelector('#vat-base').textContent = values[0]
    tool.querySelector('#vat-tax').textContent = values[1]
    tool.querySelector('#vat-result').textContent = values[2]
  }

  tool.addEventListener('input', calculate)
  calculate()
})()
