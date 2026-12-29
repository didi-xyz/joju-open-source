// Count visible pages without cookies, browser storage, account IDs or navigation history.
(() => {
  const area = document.currentScript?.dataset.area
  if (!area || navigator.doNotTrack === '1' || navigator.globalPrivacyControl || !globalThis.crypto) return
  const page = Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join('')
  let shown = false
  let opened = false
  function sourceGroup() {
    if (!['home', 'free', 'guides', 'docs', 'report'].includes(area)) return
    if (area === 'free' && document.getElementById('work-prefill')) return 'wr'
    // Some apps omit the referrer. Only forward a fixed category, never a URL
    // or a caller-supplied campaign name.
    const source = new URLSearchParams(location.search).get('utm_source')
    switch (source) {
      case 'chatgpt.com': return 'ai'
      case 'linkedin': return 'li'
      case 'community': return 'co'
      case 'partner': return 'pa'
      case 'joju-share': return 'sh'
      case 'github': return 'gh'
    }
    if (!document.referrer) return
    let origin
    try { origin = new URL(document.referrer) } catch { return }
    if (!['https:', 'http:'].includes(origin.protocol)) return
    const host = origin.hostname.replace(/\.$/, '')
    const matches = domain => host === domain || host.endsWith('.' + domain)
    if (matches('linkedin.com') || matches('lnkd.in')) return 'li'
    if (['chatgpt.com', 'chat.openai.com', 'claude.ai', 'perplexity.ai', 'copilot.microsoft.com',
         'gemini.google.com', 'chat.mistral.ai', 'grok.com'].some(matches)) return 'ai'
    if (/^(www\.)?google\.(com|ch|de|fr|it|at|co\.uk|es|nl|be|li)$/.test(host)) return 'gg'
    if (['bing.com', 'duckduckgo.com', 'ecosia.org', 'search.yahoo.com', 'qwant.com',
         'search.brave.com'].some(matches)) return 'se'
  }
  function report(visible, renew = false, editing = false) {
    if (!renew && visible === shown) return
    shown = visible
    const headers = {'Content-Type': 'application/json', 'X-Joju-Page': '1'}
    // Only the first visible signal counts, including tabs opened in the background.
    if (visible && !opened) {
      headers['X-Joju-Opened'] = '1'
      const group = sourceGroup()
      if (group) headers['X-Joju-Source'] = group
      opened = true
    }
    if (editing) headers['X-Joju-Editing'] = '1'
    fetch('/presence', {
      method: 'POST', mode: 'same-origin', credentials: 'omit', referrerPolicy: 'no-referrer',
      headers,
      body: JSON.stringify({page, area, visible}), keepalive: !visible,
    }).catch(() => {})
  }
  // A first edit is a single signal per loaded editor. Never inspect field values.
  if (area === 'free') {
    function firstEdit(event) {
      if (!event.isTrusted || document.hidden || !event.target.closest('.workbench')) return
      document.removeEventListener('input', firstEdit, true)
      report(true, true, true)
    }
    document.addEventListener('input', firstEdit, true)
  }
  const update = () => report(document.visibilityState === 'visible')
  addEventListener('pageshow', update)
  addEventListener('pagehide', () => report(false))
  document.addEventListener('visibilitychange', update)
  setInterval(() => { if (shown && !document.hidden) report(true, true) }, 35000)
  update()
})()
