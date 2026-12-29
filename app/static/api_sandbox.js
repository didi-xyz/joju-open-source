(() => {
  const panel = document.querySelector('.sb-console')
  const find = id => panel.querySelector('#sb-' + id)
  const example = find('example'), body = find('body'), run = find('run'), end = find('end')
  const status = find('status'), output = find('result')
  const base = '/api/sandbox/'
  const invoice = 'workspace/v1/invoices/1'
  const presets = {
    read: ['v1/invoices/1'],
    send: ['workspace/v1/invoices/send', {customer_id:1,items:[{product_id:1,quantity:'2'}],link:false}],
    failure: ['workspace/v1/invoices/send', {customer_id:1,items:[{product_id:1}],recipient:'fail@example.test'}],
    inbox: ['inbox'],
    events: ['events'],
    draft: ['v1/invoices', {customer:{name:'Example Studio'}, currency:'CHF',
      items:[{name:'Design', quantity:'2', price:'120.00'}], issue:false}],
    quotes: ['workspace/v1/invoices?kind=quote'],
    email: [invoice+'/delivery/preview', {recipient:'accounts@example.test', link:false}],
    payment: [invoice+'/payments', {amount:'50.00', method:'Transfer', reference:'Sample payment'}],
    expenses: ['v1/expenses', {label:'Office rent', amount:'750.00', currency:'CHF',
      start_date:new Date().toISOString().slice(0,10)}]
  }
  let token = '', pending = false, attempt
  function reset() {
    attempt = crypto.randomUUID()
    const [path, data] = presets[example.value]
    find('route').textContent = (data ? 'POST ' : 'GET ') + base + path
    find('hint').hidden = !['send','failure'].includes(example.value)
    body.hidden = !data
    body.value = data ? JSON.stringify(data,null,2) : ''
    output.textContent = status.textContent = ''
    output.hidden = true
  }
  function clear() {
    token = ''
    end.hidden = true
    reset()
  }
  async function call(path, method, data) {
    const headers = {'Accept':'application/json'}
    if (token) headers.Authorization = 'Bearer ' + token
    if (data) headers['Content-Type'] = 'application/json'
    if (data && token) headers['Idempotency-Key'] = attempt
    const response = await fetch(base+path, {method,headers,body:data,credentials:'omit',redirect:'error',cache:'no-store'})
    const result = response.status === 204 ? null : await response.json().catch(() => null)
    if (response.status === 401) clear()
    if (!response.ok || (response.status !== 204 && !result)) {
      throw new Error(response.status + ' · ' + (result?.error || panel.dataset.offline))
    }
    return {code:response.status,result}
  }
  async function execute(close) {
    if (pending) return
    pending = run.disabled = end.disabled = example.disabled = body.disabled = true
    output.hidden = true
    status.textContent = '…'
    status.dataset.error = 'false'
    try {
      if (close) {
        await call('sessions','DELETE')
        clear()
        return
      }
      const [path, template] = presets[example.value]
      let data
      if (template) {
        try { data = JSON.parse(body.value) } catch { throw new Error(panel.dataset.invalid) }
        if (!data || Array.isArray(data) || typeof data !== 'object') throw new Error(panel.dataset.invalid)
      }
      if (!token) {
        token = (await call('sessions','POST','{}')).result.token
        end.hidden = false
      }
      if (data && path.startsWith(invoice + '/') && data.version === undefined) {
        data.version = (await call(invoice,'GET')).result.version
        body.value = JSON.stringify(data,null,2)
      }
      const {code,result} = await call(path, data ? 'POST' : 'GET', data && JSON.stringify(data))
      status.textContent = 'HTTP ' + code
      output.textContent = JSON.stringify(result,null,2)
      output.hidden = false
    } catch (error) {
      status.dataset.error = 'true'
      status.textContent = error instanceof TypeError ? panel.dataset.offline : error.message
    } finally {
      pending = run.disabled = end.disabled = example.disabled = body.disabled = false
    }
  }
  example.addEventListener('change', reset)
  body.addEventListener('input', () => { attempt = crypto.randomUUID() })
  run.addEventListener('click', () => execute(false))
  end.addEventListener('click', () => execute(true))
  reset()
})()
