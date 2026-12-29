// Read public specifications only. This view never accepts credentials or runs an API call.
(() => {
  const root = document.getElementById('api-explorer')
  const get = id => document.getElementById('api-' + id)
  const lang = ['en', 'de', 'fr', 'it'].indexOf(document.documentElement.lang)
  const tr = (...strings) => strings[lang] || strings[0]
  const sources = {scoped:'/openapi.json', workspace:'/api-docs/workspace.json'}
  const query = get('search'), api = get('source'), verb = get('method')
  const results = get('operations'), pages = root.querySelector('.api-pages')
  const perPage = 6
  const links = new Map()
  let operations = [], page = 0

  function el(tag, value, cls) {
    const node = document.createElement(tag)
    if (cls) node.className = cls
    if (value != null) node.textContent = value
    return node
  }

  function block(parent, value, label) {
    const wrap = el('div', null, 'api-example')
    const title = el('div', label, 'api-example-title')
    const button = el('button', tr('Copy','Kopieren','Copier','Copia'))
    const pre = el('pre')
    const code = el('code', typeof value === 'string' ? value : JSON.stringify(value, null, 2))
    let timer
    button.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(code.textContent)
        button.textContent = tr('Copied','Kopiert','Copié','Copiato')
      } catch {
        const range = document.createRange()
        range.selectNodeContents(code)
        const selection = window.getSelection()
        selection.removeAllRanges()
        selection.addRange(range)
        button.textContent = tr('Text selected','Text ausgewählt','Texte sélectionné','Testo selezionato')
      }
      clearTimeout(timer)
      timer = setTimeout(() => { button.textContent = tr('Copy','Kopieren','Copier','Copia') }, 2100)
    })
    button.setAttribute('aria-live', 'polite')
    pre.tabIndex = 0
    title.append(button)
    pre.append(code)
    wrap.append(title, pre)
    parent.append(wrap)
  }

  // Resolve only same-document JSON pointers, never network references.
  function resolve(doc, schema = {}) {
    if (!schema?.$ref?.startsWith('#/')) return schema || {}
    const value = schema.$ref.slice(2).split('/').reduce((item, key) => {
      key = key.replaceAll('~1','/').replaceAll('~0','~')
      return item && Object.hasOwn(item, key) ? item[key] : null
    }, doc)
    return {...value, ...schema}
  }

  function fold(parent, text, build) {
    const panel = el('details')
    panel.append(el('summary', text))
    panel.addEventListener('toggle', () => {
      if (panel.open && panel.childElementCount === 1) build(panel)
    })
    parent.append(panel)
    return panel
  }

  function constraints(schema) {
    const rules = ['format','minimum','maximum','exclusiveMinimum','exclusiveMaximum','multipleOf',
      'minLength','maxLength','pattern','minItems','maxItems','minProperties','maxProperties',
      'uniqueItems','const','default','enum','readOnly','writeOnly']
    return rules.filter(key => Object.hasOwn(schema,key)).map(key => {
      const value = schema[key]
      return key + ' ' + (Array.isArray(value) ? value.join(', ') : JSON.stringify(value))
    }).join(' · ')
  }

  function field(parent, doc, name, value, required, location='') {
    const data = resolve(doc, value)
    const row = el('div', null, 'api-field')
    const title = el('div', null, 'api-field-name')
    const type = [data.type || (data.properties && 'object'), data.items && resolve(doc,data.items).type]
      .filter(Boolean).flat().join(' / ')
    title.append(el('code', name))
    if (required) title.append(el('span', tr('Required','Pflichtfeld','Obligatoire','Obbligatorio')))
    const notes = el('div')
    if (location || type) notes.append(el('b', [location,type].filter(Boolean).join(' · ')))
    if (data.description) notes.append(el('p', data.description))
    const rules = constraints(data)
    if (rules) notes.append(el('code', rules))
    if (data.example != null) notes.append(el('code', tr('Example','Beispiel','Exemple','Esempio') + ' ' + JSON.stringify(data.example)))
    if (data.items || data.properties || data.oneOf || data.allOf || data.anyOf || data.additionalProperties) {
      fold(notes, tr('Schema','Schema','Schéma','Schema'), node => fields(node,doc,data))
    }
    row.append(title,notes)
    parent.append(row)
  }

  function fields(node, doc, schema) {
    const data = resolve(doc,schema)
    if (data.items) {
      const nested = resolve(doc, data.items)
      if (nested.properties) fields(node, doc, nested)
      else field(node, doc, 'items', nested)
    }
    for (const [name, item] of Object.entries(data.properties || {}))
      field(node, doc, name, item, data.required?.includes(name))
    for (const key of ['oneOf','anyOf','allOf']) {
      data[key]?.forEach((item,i) => field(node,doc,item.title || key + ' ' + (i + 1),item))
    }
    if (typeof data.additionalProperties === 'object')
      field(node,doc,'additionalProperties',data.additionalProperties)
    if (data.additionalProperties === false) node.append(el('small', tr(
      'Only the listed fields are accepted.', 'Nur die aufgelisteten Felder sind erlaubt.',
      'Seuls les champs indiqués sont acceptés.', 'Sono ammessi solo i campi elencati.')))
    if (!node.querySelector('.api-field')) node.append(el('code', [data.type,constraints(data)].filter(Boolean).join(' · ')))
  }

  function content(node, doc, body) {
    for (const [mime, item] of Object.entries(body.content || {})) {
      const schema = resolve(doc, item.schema)
      const label = el('code', mime, 'api-media')
      node.append(label)
      if (schema.description) node.append(el('p', schema.description))
      if (schema.format === 'binary') continue
      const example = item.example ?? schema.example ?? schema.examples?.[0]
      if (example != null) block(node, example, tr('Example','Beispiel','Exemple','Esempio'))
      for (const [key, sample] of Object.entries(item.examples || {})) {
        const data = resolve(doc,sample)
        if (data.value != null) block(node, data.value, data.summary || key)
      }
      if (item.schema) fold(node, tr('Fields & validation','Felder und Validierung','Champs et validation','Campi e convalida'),
        target => fields(target, doc, schema))
    }
  }

  function sandboxLink(actions, item) {
    const choices = {
      'GET /api/v1/invoices/{id}': 'read',
      'POST /api/v1/invoices': 'draft',
      'POST /api/v1/expenses': 'expenses',
      'GET /api/workspace/v1/invoices': 'quotes',
      'POST /api/workspace/v1/invoices/send': 'send',
      'POST /api/workspace/v1/invoices/{invoice_id}/delivery/preview': 'email',
      'POST /api/workspace/v1/invoices/{invoice_id}/payments': 'payment',
    }
    const preset = choices[item.method + ' ' + item.path]
    const select = document.getElementById('sb-example')
    if (!preset || !select?.querySelector('option[value="' + preset + '"]')) return
    const link = el('a',tr('Open in sandbox','In Sandbox öffnen','Ouvrir dans le bac à sable','Apri nella sandbox'))
    link.href = '#sandbox'
    link.addEventListener('click', event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || select.disabled || select.value === preset) return
      select.value = preset
      select.dispatchEvent(new Event('change'))
    })
    actions.append(link)
  }

  function describe(panel, item) {
    const {doc, op, path, method, source, id} = item
    const body = el('div', null, 'api-operation')
    const actions = el('div', null, 'api-op-top')
    const permission = el('a', source === 'workspace' ?
      tr('Custom access','Eigene Berechtigungen','Accès personnalisé','Accesso personalizzato') :
      tr('Key','Schlüssel','Clé','Chiave') + ' · ' + op['x-key-scope'])
    permission.href = source === 'workspace' ? '#workspace' : '#access'
    const link = el('a', tr('Permalink','Direktlink','Lien direct','Link diretto'))
    link.href = '#' + id
    actions.append(permission)
    sandboxLink(actions,item)
    actions.append(link)
    body.append(actions)
    if (op['x-permission']) {
      const text = el('p',tr('Permission','Berechtigung','Autorisation','Permesso') + ' · ', 'api-permission')
      text.append(el('code',op['x-permission']))
      body.append(text)
    }
    if (op.description) body.append(el('p',op.description))
    const params = (op.parameters || []).map(p => resolve(doc,p))
    const endpoint = [method + ' ' + new URL(doc.servers[0].url).origin + path, 'Authorization: Bearer <API_KEY>']
    const request = resolve(doc,op.requestBody)
    const mime = Object.keys(request.content || {})[0]
    if (mime) endpoint.push('Content-Type: ' + mime)
    for (const p of params.filter(p=>p.in === 'header' && p.required))
      endpoint.push(p.name + ': ' + (p.example || '<' + p.name + '>'))
    block(body, endpoint.join('\n'), tr('Request','Anfrage','Requête','Richiesta'))
    for (const p of params) {
      const data = resolve(doc,p.schema)
      field(body,doc,p.name,{...data,description:p.description || data.description,example:p.example ?? data.example},p.required,p.in)
    }
    if (op.requestBody) {
      body.append(el('h3',tr('Request body','Anfragedaten','Corps de la requête','Corpo della richiesta')))
      if (request.description) body.append(el('p',request.description))
      content(body,doc,request)
    }
    body.append(el('h3',tr('Responses','Antworten','Réponses','Risposte')))
    for (const [status, response] of Object.entries(op.responses)) {
      const data = resolve(doc,response)
      const title = status + ' · ' + data.description
      if (!data.content && !data.headers) {
        body.append(el('p',title))
        continue
      }
      fold(body,title,node=>{
        for (const [name, header] of Object.entries(data.headers || {})) {
          const val = resolve(doc,header)
          field(node,doc,name,{...val.schema,description:val.description},false,'header')
        }
        content(node,doc,data)
      })
    }
    panel.append(body)
  }

  // The contracts are written in English. Also match common business terms in each portal language.
  const topics = {
    invoices: 'rechnung rechnungen facture factures fattura fatture',
    quotes: 'angebot angebote offerten devis preventivo preventivi',
    products: 'produkte artikel produits prodotti',
    customers: 'kunde kunden client clients cliente clienti',
    reminders: 'mahnung mahnungen rappel rappels sollecito solleciti',
    payments: 'zahlung zahlungen paiement paiements pagamento pagamenti',
    expenses: 'ausgabe ausgaben dépenses dépense spese spesa',
    receipts: 'belege beleg justificatif justificatifs ricevute ricevuta',
    payroll: 'lohn löhne lohnabrechnung paie salaire stipendi busta paga',
    projects: 'projekt projekte projet projets progetto progetti',
    delivery: 'send email mail senden versand envoyer envoi inviare invio',
    'bank-imports': 'bankabgleich rapprochement bancaire riconciliazione camt',
    reports: 'statistik berichte rapports statistiche',
    'credit-notes': 'gutschrift gutschriften avoirs nota di credito',
    refunds: 'erstattung rückzahlung remboursement rimborsi',
    webhooks: 'ereignis événement evento',
  }
  const starters = [
    'POST /api/v1/invoices','GET /api/v1/invoices/{id}','GET /api/v1/invoices/{id}/pdf',
    'GET /api/workspace/v1/invoices','POST /api/workspace/v1/invoices/{invoice_id}/delivery/preview',
    'POST /api/workspace/v1/invoices/{invoice_id}/delivery',
  ]
  // Index only contract metadata. Never index examples, entered data or sandbox results.
  function termsFor(doc, op, parameters) {
    const words = [op.description, op['x-permission'], 'Authorization Bearer']
    const refs = new Set()
    function visit(schema) {
      if (!schema || typeof schema !== 'object') return
      if (schema.$ref) {
        if (refs.has(schema.$ref)) return
        refs.add(schema.$ref)
        words.push(schema.$ref.split('/').pop())
        schema = resolve(doc, schema)
      }
      words.push(schema.name, schema.description)
      for (const [key, value] of Object.entries(schema)) {
        if (key === 'properties' || key === 'headers') {
          for (const [name, child] of Object.entries(value)) {
            words.push(name)
            visit(child)
          }
        } else if (key === 'content') {
          for (const [type, media] of Object.entries(value)) {
            words.push(type)
            visit(media.schema)
          }
        } else if (['schema','items','additionalProperties'].includes(key)) visit(value)
        else if (['allOf','anyOf','oneOf'].includes(key)) value.forEach(visit)
        else if (key === 'enum') words.push(...value)
      }
    }
    parameters?.forEach(visit)
    op.parameters?.forEach(visit)
    visit(op.requestBody)
    for (const [status, response] of Object.entries(op.responses)) {
      words.push(status)
      visit(response)
    }
    return words.join(' ')
  }

  const normalize = value => value.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '')
  const guides = [...document.querySelectorAll('.api-index a')].flatMap(link => {
    const section = document.getElementById(link.hash.slice(1))
    if (!section || section.id === 'reference' || section.id === 'overview') return []
    const title = link.textContent.trim()
    const body = section.querySelectorAll('h3,p,li,dt,dd,summary,td,th,.api-header')
    return [{hash:link.hash,title,text:normalize(title + ' ' + [...body].map(n => n.textContent).join(' '))}]
  })
  function showGuides(terms) {
    const panel = get('guide-matches')
    const items = !terms.length || api.value || verb.value ? [] :
      guides.filter(guide => terms.every(word => guide.text.includes(word)))
    panel.hidden = !items.length
    panel.replaceChildren()
    if (items.length) panel.append(el('b',tr('Guides','Anleitungen','Guides','Guide')))
    for (const item of items) {
      const link = el('a',item.title)
      link.href = item.hash
      panel.append(link)
    }
    return items.length
  }

  function collect(doc, source) {
    const rows = []
    const base = new URL(doc.servers[0].url).pathname.replace(/\/$/, '')
    for (const [relative, entry] of Object.entries(doc.paths)) {
      for (const [verb, op] of Object.entries(entry)) {
        if (!op.operationId || !op.responses) continue
        const method = verb.toUpperCase(), path = base + relative
        const id = 'operation-' + source + '-' + op.operationId
        const keys = [method, path, op.operationId, op.summary, op['x-key-scope'], ...(op.tags || []),
          termsFor(doc, op, entry.parameters)]
        for (const [topic,aliases] of Object.entries(topics)) {
          if (path.includes('/' + topic) || (topic === 'quotes' && path === '/api/workspace/v1/invoices')) keys.push(topic,aliases)
        }
        const index = starters.indexOf(method + ' ' + path)
        rows.push({doc,source,op,method,path,id,search:normalize(keys.join(' ')),rank:index < 0 ? starters.length : index})
      }
    }
    return rows
  }

  function operation(item) {
    const panel = fold(results, null, node => describe(node,item))
    panel.id = item.id
    const title = panel.querySelector('summary')
    const route = el('span')
    const address = el('code')
    for (const segment of item.path.slice(1).split('/')) address.append(el('wbr'), '/' + segment)
    route.append(address)
    if (item.op.summary) route.append(el('small',item.op.summary))
    title.append(el('b',item.method,'api-verb api-' + item.method.toLowerCase()), route)
    links.set(item.id, panel)
  }

  function render() {
    const terms = normalize(query.value.trim()).split(/\s+/).filter(Boolean)
    const guideCount = showGuides(terms)
    const matching = operations.filter(item => (!api.value || api.value === item.source) &&
      (!verb.value || verb.value === item.method) && terms.every(word =>
        word.includes('/') && !word.startsWith('application/') ? item.path.toLowerCase().includes(word) : item.search.includes(word)))
    const count = matching.length
    const total = Math.ceil(count / perPage)
    if (page >= total) page = 0
    get('count').textContent = !operations.length ? '' : count || guideCount ? count + ' ' + (count === 1 ? tr('operation','Operation','opération','operazione') : tr('operations','Operationen','opérations','operazioni')) :
      tr('No results. Try another path or method.', 'Kein Treffer. Versuche einen anderen Pfad oder eine andere Methode.',
        'Aucun résultat. Essayez un autre chemin ou une autre méthode.', 'Nessun risultato. Prova un altro percorso o metodo.')
    get('reset').hidden = !(query.value || api.value || verb.value)
    links.clear()
    results.replaceChildren()
    matching.slice(page * perPage, (page + 1) * perPage).forEach(operation)
    pages.hidden = total <= 1
    get('page').textContent = (page+1) + ' / ' + total
    get('prev').disabled = !page
    get('next').disabled = page+1 >= total
  }

  function matchHash() {
    const id = location.hash.slice(1)
    const index = operations.findIndex(op => op.id === id)
    if (index < 0) return
    if (!links.has(id)) {
      query.value = api.value = verb.value = ''
      page = Math.floor(index / perPage)
      render()
    }
    const target = links.get(id)
    target.open = true
    target.scrollIntoView()
  }

  function filter() {
    if (location.hash.startsWith('#operation-')) history.replaceState(null,'','#reference')
    page = 0
    render()
  }
  function step(delta) {
    if (location.hash.startsWith('#operation-')) history.replaceState(null,'','#reference')
    page += delta
    render()
    results.querySelector('summary')?.focus({preventScroll:true})
    get('search').scrollIntoView({block:'start'})
  }

  async function load() {
    get('load-error').hidden = true
    get('count').textContent = tr('Loading…','Wird geladen…','Chargement…','Caricamento…')
    const contracts = await Promise.allSettled(Object.entries(sources).map(async ([key,url]) => {
      const response = await fetch(url, {credentials:'omit',redirect:'error',mode:'same-origin'})
      if (!response.ok) throw Error(response.status)
      return collect(await response.json(),key)
    }))
    operations = contracts.flatMap(result => result.value || []).sort((a,b) => a.rank - b.rank)
    get('load-error').hidden = contracts.every(result => result.status === 'fulfilled')
    const methods = [...new Set(operations.map(item => item.method))].sort()
    for (const method of methods) {
      if (![...verb.options].some(o => o.value === method)) verb.append(new Option(method,method))
    }
    render()
    matchHash()
    // Preserve guide links if remote contract data arrives after fragment navigation.
    if (location.hash && !location.hash.startsWith('#operation-') && !query.value) {
      const section = document.getElementById(location.hash.slice(1))
      if (section?.matches('section,details') && scrollY > 0) section.scrollIntoView()
    }
  }

  root.hidden = false
  query.addEventListener('input',filter)
  for (const select of [api,verb]) select.addEventListener('change',filter)
  get('reset').addEventListener('click', () => {
    query.value = api.value = verb.value = ''
    filter()
    query.focus()
  })
  get('prev').addEventListener('click', () => step(-1))
  get('next').addEventListener('click', () => step(1))
  get('reload').addEventListener('click',load)
  window.addEventListener('hashchange', matchHash)
  load()
})()
