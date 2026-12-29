// Joju sandbox · Node.js 20+ · node invoice.mjs
const base = 'https://joju.invalid/api/sandbox'
const workspace = base + '/workspace/v1'
const order = 'sandbox-order-1042'
const start = await fetch(base + '/sessions', {
  method: 'POST', headers: {'Content-Type':'application/json'}, body:'{}',
  redirect:'error', signal:AbortSignal.timeout(30000)
})
if (!start.ok) throw Error('Start failed ' + start.status)
const auth = {Authorization:'Bearer ' + (await start.json()).token}

async function call(method, path, body, key) {
  const headers = {...auth}
  if (key) headers['Idempotency-Key'] = key
  if (body) headers['Content-Type'] = 'application/json'
  const response = await fetch(workspace + path, {
    method, headers, body:JSON.stringify(body), redirect:'error', signal:AbortSignal.timeout(30000)
  })
  if (!response.ok) throw Error(path + ' HTTP ' + response.status)
  return path.endsWith('/pdf') ? Buffer.from(await response.arrayBuffer()) : response.json()
}

try {
  const customers = await call('GET', '/customers?search=Alpine%20AG')
  const products = await call('GET', '/products?search=Design')
  if (customers.length !== 1 || products.length !== 1) throw Error('Expected one match')
  const customer = customers[0], product = products[0]
  const draft = await call('POST', '/invoices', {client_id:order, customer_id:customer.id}, order + '-draft')
  const path = '/invoices/' + draft.id
  const line = {product_id:product.id, name:product.name, quantity:'2',
    price:product.price, tax:product.tax}
  const edited = await call('PUT', path, {version:draft.version, items:[line]})
  const issued = await call('POST', path + '/issue', {version:edited.version}, order + '-issue')
  const pdf = await call('GET', path + '/pdf')
  if (pdf.toString('ascii',0,5) !== '%PDF-') throw Error('Invalid PDF')
  console.log(issued.number, pdf.length, 'PDF bytes')

  const mail = await call('GET', path + '/delivery')
  const options = {version:mail.version, last_delivery_id:mail.last_delivery_id,
    recipient:customer.email, sender:mail.sender, link:false}
  const preview = await call('POST', path + '/delivery/preview', options)
  if (!preview.attachments.length || preview.recipient !== customer.email) throw Error('Check preview')
  const sent = await call('POST', path + '/delivery', options, order + '-mail')
  if (sent.status !== 'accepted') throw Error('Check delivery history')

  // Simulate a separate bank confirmation.
  const current = await call('GET', path)
  const paid = await call('POST', path + '/payments', {
    version:current.version, amount:current.totals.balance, currency:current.currency, reference:order
  }, order + '-payment')
  if (paid.payment_state !== 'paid') throw Error('Check the outstanding balance')
  console.log('Sandbox: accepted, paid')
} finally {
  const end = await fetch(base + '/sessions', {method:'DELETE', headers:auth,
    redirect:'error', signal:AbortSignal.timeout(30000)})
  if (!end.ok) throw Error('Session cleanup failed ' + end.status)
}
