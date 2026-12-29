const locales = { en: 'en-GB', de: 'de-CH', fr: 'fr-CH', it: 'it-CH' }
let language, locale, dateFormat, uiLabels
function setUiLanguage(code, labels, pattern = document.documentElement.dataset.dateFormat) {
  language = Object.hasOwn(locales, code) ? code : 'en'
  locale = locales[language]
  dateFormat = pattern || 'dd.mm.yyyy'
  document.documentElement.lang = language
  document.documentElement.dataset.dateFormat = dateFormat
  uiLabels = labels || {}
}
setUiLanguage(document.documentElement.lang, JSON.parse(document.getElementById('translations')?.textContent || '{}'))
function translate(lang, en, de, fr, it) {
  const explicit = { en, de, fr, it }[lang]
  if (explicit != null) return explicit
  return language === lang && Object.hasOwn(uiLabels, en) ? uiLabels[en] : en
}
const tr = (en, de, fr, it) => translate(language, en, de, fr, it)
function documentTitle(kind, lang = language) {
  return kind === 'quote'
    ? translate(lang, 'Quote', 'Angebot', 'Devis', 'Preventivo')
    : translate(lang, 'Invoice', 'Rechnung', 'Facture', 'Fattura')
}
const csrf = document.querySelector('meta[name="csrf-token"]').content
const workspaceId = document.querySelector('meta[name="workspace"]')?.content
// Probe for files, not just link sharing. Recheck the exact files before handing them off.
function canShareFiles(files) {
  try {
    if (!navigator.share || !navigator.canShare) return false
    return navigator.canShare({files: files || [new File(['%PDF'], 'invoice.pdf', {type: 'application/pdf'})]})
  } catch {
    return false
  }
}
async function fetchShareFile({url, name}, signal) {
  const headers = workspaceId ? {'X-Joju-Workspace': workspaceId} : {}
  const res = await fetch(url, {headers, signal, mode:'same-origin', cache:'no-store', redirect:'error'})
  const type = res.headers.get('Content-Type')?.split(';')[0]
  if (!res.ok || !/^(application\/pdf|image\/(png|jpeg|webp))$/.test(type)) return null
  return new File([await res.blob()], name, {type})
}
function errorMessage(message) {
  const numeric = /^(Amount|Price|Percentage|Number|Quantity|Fee) must be (?:a nonnegative decimal string|at most ([\d.]+) with up to (\d+) decimal places)\.$/.exec(message)
  if (numeric) {
    const [,key,max,scale] = numeric
    const name = {
      Price:tr('Price','Preis'), Amount:tr('Amount','Betrag'), Percentage:tr('Percentage','Prozentsatz'),
        Fee:tr('Fee','Gebühr','Frais','Spese'),
      Quantity:tr('Quantity','Menge'), Number:tr('Number','Zahl','Nombre','Numero')
    }[key]
    return name+' · '+(max
      ? tr(`Maximum ${max}, up to ${scale} decimal places.`,`Maximal ${max}, bis zu ${scale} Dezimalstellen.`,`Maximum ${max}, jusqu’à ${scale} décimales.`,`Massimo ${max}, fino a ${scale} decimali.`)
      : tr('Enter zero or a positive number.','Null oder eine positive Zahl eingeben.','Saisissez zéro ou un nombre positif.','Inserisci zero o un numero positivo.'))
  }
  if (/^Enter a valid (issue|due|payment) date\.$/.test(message)) {
    const label = message.includes('issue') ? tr('Issue date','Datum') : message.includes('due') ? tr('Due date','Fällig am') : tr('Payment date','Zahlungsdatum')
    return label+' · '+tr('Choose a valid date.','Gültiges Datum wählen.','Choisissez une date valide.','Scegli una data valida.')
  }
  return tr(message)
}
async function api(path, method='GET', data, {autosave, ...options}={}) {
  const headers = {'X-CSRFToken':csrf, 'X-UI-Language':language, 'Accept':'application/json'}
  if (autosave) headers['X-Joju-Autosave'] = '1'
  if (workspaceId) headers['X-Joju-Workspace'] = workspaceId
  const form = data instanceof FormData
  if (data !== undefined && !form) headers['Content-Type']='application/json'
  const res = await fetch(path, {method, headers, body:form ? data : JSON.stringify(data), ...options})
  if (res.status===204) return null
  const result = await res.json().catch(()=>null)
  if (!res.ok || result===null) {
    const expired = res.status===401 || res.redirected
    const fallback = expired ? tr('Sign in again to continue.', 'Bitte erneut anmelden.') : tr('Request failed. Try again.', 'Anfrage fehlgeschlagen. Erneut versuchen.')
    const error = new Error(result?.error ? errorMessage(result.error) : fallback)
    error.status=res.status
    throw error
  }
  return result
}
function toast(message,type='success') {
  const node = document.createElement('div')
  node.className='toast '+type
  node.textContent=message
  node.role=type==='error' ? 'alert':'status'
  document.querySelector('#notifications').append(node)
  setTimeout(()=>node.remove(),type==='error' ? 6500:3200)
}
function refreshIcons() {
  if(document.querySelector('i[data-lucide]')) {
    // Keep already rendered SVGs out of subsequent Lucide passes.
    document.querySelectorAll('svg[data-lucide]').forEach(el=>el.removeAttribute('data-lucide'))
    lucide.createIcons({attrs:{'stroke-width':1.8,'aria-hidden':'true'}})
  }
}
const precision = code => ({JPY:0,ISK:0,KWD:3}[code] ?? 2)
const numberFormats = new Map()
function formatNumber(value, minimum, maximum = minimum) {
  const key = [locale, minimum, maximum].join('/')
  if (!numberFormats.has(key)) {
    numberFormats.set(key, new Intl.NumberFormat(locale, {
      useGrouping: 'always', minimumFractionDigits: minimum, maximumFractionDigits: maximum,
    }))
  }
  // Browser locale data varies. Keep Swiss grouping identical to the PDF renderer.
  const formatted = numberFormats.get(key).format(String(value || 0))
  return language === 'en' ? formatted : formatted.replace(/[\u00a0\u202f’]/g, "'")
}
function formatAmount(value,currency='CHF') {
  return formatNumber(value, precision(currency))
}
function formatMoney(value,currency='CHF') {
  return currency+' '+formatAmount(value,currency)
}
function formatDate(iso, pattern = dateFormat) {
  if (!iso) return '—'
  const [year, month, day] = iso.slice(0,10).split('-')
  return (pattern || dateFormat).replace('yyyy', year).replace('mm', month).replace('dd', day)
}
refreshIcons()
document.addEventListener('alpine:initialized',refreshIcons)

// Keep as many permitted tabs as fit. Measure the actual translated labels,
// including after web fonts load, instead of hiding the row at a fixed width.
function fitWorkspaceTabs(nav) {
  const tabs = [...nav.querySelectorAll(':scope > a')]
  const more = nav.querySelector('.nav-more')
  const overflow = more.querySelector('.nav-overflow').children
  const hasExtras = !!more.querySelector('.nav-panel > a, .nav-tools')
  const fit = () => {
    if (!nav.clientWidth) return
    const gap = parseFloat(getComputedStyle(nav).columnGap)
    const widths = tabs.map(tab => tab.getBoundingClientRect().width)
    let space = nav.clientWidth + gap
    const showMore = hasExtras || widths.reduce((total, width) => total + width + gap, 0) > space
    if (showMore) space -= more.getBoundingClientRect().width + gap
    more.classList.toggle('off-row', !showMore)
    tabs.forEach((tab, i) => {
      space -= widths[i] + gap
      tab.classList.toggle('off-row', space < 0)
      overflow[i].hidden = space >= 0
    })
  }
  const observer = new ResizeObserver(fit)
  for (const element of [nav, ...tabs, more]) observer.observe(element)
  fit()
}
const workspaceNav = document.querySelector('.main-links')
if (workspaceNav) fitWorkspaceTabs(workspaceNav)
