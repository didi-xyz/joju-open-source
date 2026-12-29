/* Autosave uses one writer per draft, with optimistic locking on the server. */
const boot = JSON.parse(document.querySelector('#editor-data').textContent)
const guestMode = boot.guest === true
const numeric = e => e.target.value = e.target.value.replace(/[’'\s]/g,'').replace(',', '.')
const initials = name => (name || '').trim().split(/\s+/).slice(0,2).map(w=>w[0]).join('').toUpperCase()
const positive = value => !!value && new Decimal(value).gt(0)
// A trailing empty row (e.g. after pressing Enter on the price) isn't part of a guest PDF.
const guestExportLine = row => row.name.trim() || row.description.trim() || row.price&&!/^0*(\.0*)?$/.test(row.price)
const uid = () => crypto.getRandomValues(new Uint32Array(4)).join('-')
const blankItem = () => ({
  uid:uid(),name:'',description:'',quantity:'1',unit:'',price:'0',discount:'0',product_id:null,
  tax:boot.company_tax,...(guestMode ? {} : {taxes:itemTaxes.copy(boot.company_taxes)}),
})
Decimal.set({precision:50,rounding:Decimal.ROUND_HALF_UP})

// Instant feedback. Replace these provisional numbers with the server response.
function estimate(d) {
  const digits=precision(d.currency)
  const round=x=>x.toDecimalPlaces(digits)
  const val=x=>new Decimal(x||'0')
  const minor=val(10).pow(-digits)
  const groups=new Map(), components=new Map()
  const component=({name='',rate})=>{
    const value=val(rate),key=value.toString()+':'+name
    if(!components.has(key)) components.set(key,{key,name,rate:value,amount:val(0),carry:val(0)})
    return components.get(key)
  }
  // Mirror the server's (rate, name) ordering, including non-BMP characters.
  const byPart=(a,b)=>{
    const delta=a.rate.cmp(b.rate)
    if(delta)return delta
    for(let i=0;i<Math.min(a.name.length,b.name.length);i++){
      const code=a.name.codePointAt(i)-b.name.codePointAt(i)
      if(code)return code
    }
    return a.name.length-b.name.length
  }
  const byGroup=({parts:a},{parts:b})=>{
    for(let i=0;i<Math.min(a.length,b.length);i++){
      const delta=byPart(a[i],b[i])
      if(delta)return delta
    }
    return a.length-b.length
  }
  const lines=d.items.map(row=>{
    const value=round(val(row.price).mul(val(row.quantity===undefined?1:row.quantity)).mul(val(100).minus(val(row.discount))).div(100))
    const parts=(row.taxes?.length?row.taxes:[{rate:row.tax}]).map(component).sort(byPart)
    const key=JSON.stringify(parts.map(p=>p.key))
    groups.set(key,{parts,amount:(groups.get(key)?.amount||val(0)).plus(value)})
    return value.toFixed(digits)
  })
  const subtotal=[...groups.values()].reduce((a,b)=>a.plus(b.amount),val(0))
  const discount=d.discount_type==='fixed' ? Decimal.min(subtotal,val(d.discount)) : round(subtotal.mul(val(d.discount)).div(100))
  let accumulated=val(0),allocated=val(0),taxTotal=val(0)
  for(const {parts,amount} of [...groups.values()].sort(byGroup)){
    accumulated=accumulated.plus(amount)
    const target=subtotal.isZero()?val(0):round(discount.mul(accumulated).div(subtotal))
    const net=amount.minus(target.minus(allocated))
    allocated=target
    if(!d.tax_inclusive){
      for(const p of parts)p.amount=p.amount.plus(net.mul(p.rate).div(100))
      continue
    }
    const combined=parts.reduce((sum,p)=>sum.plus(p.rate),val(0))
    const denominator=combined.plus(100)
    let remaining=round(net.mul(combined).div(denominator))
    const candidates=[]
    for(const p of parts){
      const exact=net.mul(p.rate).div(denominator)
      const share=exact.toDecimalPlaces(digits,Decimal.ROUND_DOWN)
      p.amount=p.amount.plus(share)
      remaining=remaining.minus(share)
      if(!exact.eq(share)){
        p.carry=p.carry.plus(exact.minus(share))
        candidates.push(p)
      }
    }
    candidates.sort((a,b)=>b.carry.cmp(a.carry))
    for(const p of candidates.slice(0,remaining.div(minor).toNumber())){
      p.amount=p.amount.plus(minor)
      p.carry=p.carry.minus(minor)
    }
  }
  const taxes=[...components.values()].sort(byPart).map(p=>{
    const tax=round(p.amount)
    taxTotal=taxTotal.plus(tax)
    return {...(p.name?{name:p.name}:{}),rate:p.rate.toString(),amount:tax.toFixed(digits)}
  })
  const total=subtotal.minus(discount).plus(val(d.shipping)).plus(d.tax_inclusive?0:taxTotal)
  return {lines,subtotal:subtotal.toFixed(digits),discount:discount.toFixed(digits),shipping:val(d.shipping).toFixed(digits),
          taxes,tax:taxTotal.toFixed(digits),total:total.toFixed(digits)}
}

function catalogPicker(collection) {
  const scopedCustomers = collection === 'customers' && boot.limited_customers
  let timer,requestId=0
  return {
    opened:false,records:[],active:-1,query:'',
    close(){this.opened=false;clearTimeout(timer);requestId++},
    open(value) {
      const ticket=++requestId
      this.opened=true
      this.query=value
      this.active=-1
      this.records=[]
      clearTimeout(timer)
      timer=setTimeout(async()=>{
        try {
          const matches=scopedCustomers
            ? value.trim().length<2 ? [] : await api(this.endpoint+'/customers/search','POST',{query:value})
            : await api('/api/'+collection+'?limit=20&q='+encodeURIComponent(value))
          if(ticket!==requestId)return
          this.records=matches.slice(0,20)
          this.$nextTick(()=>{
            const list=this.$el.querySelector('.results')
            if(!list) return
            const field=list.parentElement.getBoundingClientRect()
            const space=innerHeight-field.bottom
            const flip=space<190 && field.top>300
            list.classList.toggle('flip',flip)
            list.style.maxHeight=Math.max(120,Math.min(244,flip?field.top-120:space-12))+'px'
          })
        } catch(e){if(ticket===requestId)toast(e.message,'error')}
      },value?65:0)
    },
    key(e,select){
      if(e.key==='Tab'){ this.close(); return }
      if(!this.opened && e.key==='ArrowDown'){ this.open(''); return }
      if(!this.opened)return
      if(e.key==='Enter'){
        e.preventDefault()
        const chosen=this.records[this.active<0?0:this.active]
        if(chosen) select(chosen)
        this.close()
      } else if(e.key==='ArrowDown'||e.key==='ArrowUp'){
        e.preventDefault()
        if(!this.records.length)return
        this.active=(this.active+(e.key==='ArrowDown'?1:-1)+this.records.length)%this.records.length
        this.$nextTick(()=>e.target.closest('.picker').querySelector('[aria-selected=true]')?.scrollIntoView({block:'nearest'}))
      }
    }
  }
}

function invoiceEditor() {
  let customerChoice=0
  let writer=null,saveTimer,previewTimer,previewSeq=0,lastObserved='',lastSaved='',version=0
  let recoveryKey='',fileWrite=false,leaving=false
  let viewerObserver,paperObserver,guestLogo='',undoTimer,previewRequest
  let shareBundle=null
  const workspaceHeaders=!guestMode && workspaceId ? {'X-Joju-Workspace':workspaceId} : {}
  function readRecovery(id){
    if(boot.demo)return null
    const suffix=':unsaved:'+boot.user+':'+id
    recoveryKey='joju'+suffix
    try{
      // Old interrupted edits should also expire when a different document opens.
      for (const key of Object.keys(localStorage)) {
        if (!/^(joju|folio):unsaved:\d+:\d+$/.test(key)) continue
        try {
          const saved=JSON.parse(localStorage.getItem(key))
          if (Number.isFinite(saved?.ts) && Date.now()-saved.ts>=86400000) localStorage.removeItem(key)
        } catch { /* Leave unreadable records alone. */ }
      }
      let record=localStorage.getItem(recoveryKey)
      // Keep an interrupted edit from before the rename recoverable on this device.
      if(!record){
        const legacy='folio'+suffix
        record=localStorage.getItem(legacy)
        if(record){
          try{
            localStorage.setItem(recoveryKey,record)
            localStorage.removeItem(legacy)
          }catch{recoveryKey=legacy}
        }
      }
      return JSON.parse(record)
    }catch{return null}
  }
  const store=(raw)=>{
    if(guestMode||boot.demo)return
    try{
      if(raw) localStorage.setItem(recoveryKey,JSON.stringify({raw,version,ts:Date.now(),owner:boot.client}))
      else if(JSON.parse(localStorage.getItem(recoveryKey)||'null')?.owner===boot.client) localStorage.removeItem(recoveryKey)
    } catch { /* The unsaved-change guard remains active if storage is unavailable. */ }
  }
  return {
    d:null,totals:{lines:[],taxes:[]},rates:[],error:'',warning:'',state:'saving',busy:false,conflict:false,
    more:false,tab:'details',mobilePreview:false,expanded:false,zoom:1,viewWidth:0,sheetHeight:1123,
    previewFailure:'',previewLoading:false,
    modal:'',modalError:'',form:{},rowOpen:null,productTarget:null,removedLines:[],
    get sheetWidth(){return this.d?.branding.paper==='Letter'?816:210*96/25.4},
    get scale(){return this.zoom*Math.min(1, Math.max(.2, this.viewWidth/this.sheetWidth))},
    get endpoint(){return '/api/invoices/'+this.d.id},
    get includedFiles(){return this.d.attachments.filter(a=>a.append_to_pdf).length},
    get separateFiles(){return (this.d?.attachments || []).filter(a=>!a.append_to_pdf)},
    get exportName(){return this.d?.number?.replace(/[^\p{L}\p{N}._ -]/gu,'_') || 'invoice'},
    showAttachment(id){
      if(matchMedia('(max-width:895px)').matches)this.mobilePreview=true
      this.$nextTick(()=>requestAnimationFrame(()=>{
        const viewer=this.$refs.viewer
        const target=viewer.querySelector(id ? '[data-file="'+id+'"]' : '.attachment-pages')
        if(!target)return
        target.focus({preventScroll:true})
        viewer.scrollBy({top:target.getBoundingClientRect().top-viewer.getBoundingClientRect().top})
      }))
    },
    observe(el){
      viewerObserver?.disconnect()
      viewerObserver=new ResizeObserver(([entry])=>{if(entry.contentRect.width)this.viewWidth=entry.contentRect.width})
      viewerObserver.observe(el)
    },
    observePaper(el){
      paperObserver?.disconnect()
      paperObserver=new ResizeObserver(([entry])=>{if(entry.contentRect.height)this.sheetHeight=entry.contentRect.height})
      paperObserver.observe(el)
    },
    selectTab(name){
      if(name!==this.tab)this.$refs.fields.scrollTop=0
      this.tab=name
      this.mobilePreview=false
    },
    amount(value){return formatAmount(value,this.d.currency)},
    shortcut(){if(!this.busy)return guestMode?this.download():this.saveNow()},
    init(){
      this.start()
      if(guestMode){
        window.addEventListener('pageshow',event=>{if(event.persisted)location.reload()})
        window.addEventListener('beforeunload',event=>{
          if(lastSaved!==lastObserved){event.preventDefault();event.returnValue=true}
        })
        return
      }
      document.querySelectorAll('form[action="/logout"]').forEach(logout=>logout.addEventListener('submit',async event=>{
        if(!this.d)return
        event.preventDefault()
        const saved=await this.saveNow()
        if(saved || confirm(tr('Discard unsaved edits and sign out?','Ungespeicherte Änderungen verwerfen und abmelden?'))){
          leaving=true
          store(null)
          logout.submit()
        }
      }))
      window.addEventListener('beforeunload',event=>{
        if(!leaving && (lastObserved!==lastSaved || writer || fileWrite)){
          event.preventDefault()
          event.returnValue=true
        }
      })
      document.addEventListener('visibilitychange',()=>{
        // A failed save is already in local recovery. Starting another keepalive
        // while closing the tab can race with the restored copy in a new tab.
        if(document.hidden && this.state==='saving' && lastSaved!==lastObserved && !this.conflict)this.saveNow()
      })
      window.addEventListener('online',()=>{if(this.state==='error'&&!this.conflict)this.saveNow()})
      document.addEventListener('click',async event=>{
        const link=event.target.closest('a[href]')
        if(!link||event.defaultPrevented||link.target||event.metaKey||event.ctrlKey||event.button!==0||!this.d)return
        if(lastSaved!==lastObserved||writer||fileWrite){
          event.preventDefault()
          if(!fileWrite && await this.saveNow()) location.href=link.href
        }
      })
    },
    async start(){
      this.error=''
      if(guestMode){
        this.blankGuest()
        const report=document.getElementById('work-prefill')
        if(report){
          const data=JSON.parse(report.textContent)
          this.d.business.name=data.business
          this.d.customer.name=data.customer
          this.d.items=[{...data.item,uid:uid()}]
          lastObserved=this.snapshot()
          this.totals=estimate(this.d)
        }
        this.$watch('d',()=>this.changed())
        return
      }
      try{
        const key=history.state?.creationKey||boot.client
        if(!boot.invoice)history.replaceState({creationKey:key},'')
        const initial={kind:boot.kind,client_id:key}
        if(boot.customer_id)initial.customer_id=boot.customer_id
        const data=boot.invoice||await api('/api/invoices','POST',initial)
        const emailRequested = boot.mail && location.hash==='#email'
        history.replaceState({},'', '/invoices/'+data.id+'/edit')
        version=data.version
        const pending=readRecovery(data.id)
        this.totals=data.totals
        this.d={...data,items:data.items.map(row=>({...row,uid:uid()}))}
        lastObserved=lastSaved=this.snapshot()
        this.state='saved'
        this.$watch('d',()=>this.changed())
        this.$nextTick(()=>{refreshIcons();this.preview(lastObserved)})
        api('/api/tax-rates').then(r=>this.rates=r).catch(e=>toast(e.message,'error'))
        if(pending && Date.now()-pending.ts>=86400000) {
          try {localStorage.removeItem(recoveryKey)}catch{}
        } else if(pending && pending.raw===lastSaved) {
          localStorage.removeItem(recoveryKey)
        } else if(pending && pending.version===version) {
          if(confirm(tr('Restore edits that were not saved on this device?','Ungespeicherte Änderungen auf diesem Gerät wiederherstellen?'))){
            const recovered=JSON.parse(pending.raw)
            this.d={...this.d,...recovered,items:recovered.items.map(row=>({...row,uid:uid()}))}
            this.saveNow()
          } else localStorage.removeItem(recoveryKey)
        }
        if(emailRequested)this.$nextTick(()=>this.startEmailReview())
      } catch(e){this.error=e.message;this.state='error'}
    },
    blankGuest(){
      // Discard pending edits and clear the previous invoice even if the next request fails.
      clearTimeout(previewTimer)
      previewRequest?.abort()
      this.clearUndo()
      previewSeq++
      if(this.d){
        this.$refs.paper?.firstElementChild?.replaceChildren()
        this.removeLogo()
      }
      const doc=structuredClone(boot.invoice)
      this.d={...doc,items:doc.items.map(row=>({...row,uid:uid()}))}
      this.totals=doc.totals
      this.state='guest'
      this.form={}
      this.more=false
      this.previewFailure=this.warning=this.error=''
      this.rowOpen=null
      lastObserved=lastSaved=this.snapshot()
      this.$nextTick(()=>{refreshIcons();this.preview(lastObserved)})
    },
    clearGuest(){
      if(lastObserved!==lastSaved && !confirm(tr('Clear this invoice?','Rechnung leeren?','Effacer cette facture ?','Cancellare questa fattura?')))return
      this.blankGuest()
      this.selectTab('details')
      this.$refs.fields.scrollTop=0
      this.$refs.fields.querySelectorAll('details').forEach(el=>el.open=false)
    },
    async switchInterface(code){
      if(!guestMode || code===language || this.busy)return
      this.busy=true
      try{
        // Load labels and blank markup only. Keep entered data in the live Alpine component.
        const url='/free?lang='+encodeURIComponent(code)+(new URLSearchParams(location.search).get('qr')==='1'?'&qr=1':'')
        const response=await fetch(url,{cache:'no-store'})
        if(!response.ok)throw Error(response.statusText)
        const next=new DOMParser().parseFromString(await response.text(),'text/html')
        const labels=JSON.parse(next.querySelector('#translations').textContent)
        const fresh=JSON.parse(next.querySelector('#editor-data').textContent)
        const clean=lastSaved===lastObserved
        if(this.d.language===language)this.changeLanguage(code)
        setUiLanguage(code,labels)
        boot.invoice=fresh.invoice
        document.title=next.title
        const schema=document.querySelector('#page-schema'), translatedSchema=next.querySelector('#page-schema')
        if(schema && translatedSchema) schema.textContent=translatedSchema.textContent
        for(const tag of next.querySelectorAll('meta[name=description],meta[property^="og:"],link[rel=canonical]')){
          const attr=tag.hasAttribute('property')?'property':tag.hasAttribute('name')?'name':'rel'
          document.head.querySelector(tag.localName+'['+attr+'="'+tag.getAttribute(attr)+'"]')?.replaceWith(document.importNode(tag,true))
        }
        document.querySelector('#translations').textContent=JSON.stringify(labels)
        if(clean)lastSaved=this.snapshot()
        history.replaceState(null,'',url)
        Alpine.mutateDom(()=>{
          for(const selector of ['.masthead','.app-main']){
            const container=document.querySelector(selector)
            for(const child of container.children)Alpine.destroyTree(child)
            container.replaceChildren(...Array.from(next.querySelector(selector).children).map(n=>document.importNode(n,true)))
            for(const child of container.children)Alpine.initTree(child)
          }
        })
        this.$nextTick(()=>{refreshIcons();this.preview(this.snapshot())})
      }catch(e){toast(e.message,'error')}finally{this.busy=false}
    },
    snapshot(doc=this.d){
      // A draft's content is independent of delivery, timestamps and audit history.
      const keys=['id','kind','business','customer','branding','title','issue_date','due_date','date_format',
        'terms','reference','currency','language','discount','discount_type','shipping',
        'tax_inclusive','notes','conditions','signature','payment_instructions']
      const fields=Object.fromEntries(keys.map(key=>[key,doc[key]]))
      if(guestMode)fields.number=doc.number
      return JSON.stringify({...fields,items:doc.items.map(({uid,...item})=>item)})
    },
    changed(){
      const raw=this.snapshot()
      if(raw===lastObserved)return
      lastObserved=raw
      try {this.totals=estimate(this.d)} catch { /* Server validation gives precise field errors. */ }
      clearTimeout(previewTimer)
      previewTimer=setTimeout(()=>this.preview(raw),guestMode?180:135)
      if(guestMode){this.error='';return}
      store(raw)
      if(this.conflict)return
      this.state='saving'
      clearTimeout(saveTimer)
      saveTimer=setTimeout(()=>this.saveNow(),470)
    },
    async preview(raw){
      // An older delayed callback must not invalidate a more recent in-flight request.
      if(raw!==lastObserved)return
      previewRequest?.abort()
      previewRequest=new AbortController()
      const seq=++previewSeq
      this.previewLoading=true
      try{
        const doc=JSON.parse(raw)
        if(guestMode && doc.business.logo){
          doc.local_logo=true
          doc.business.logo=''
        }
        const result=await api(guestMode?'/free/preview':'/api/preview','POST',doc,{signal:previewRequest.signal})
        if(seq!==previewSeq || raw!==lastObserved)return
        this.totals=result.totals
        this.previewFailure=''
        this.warning=result.warning||''
        const paper=this.$refs.paper.firstElementChild
        paper.innerHTML=result.html
        const logo=paper.querySelector('img[data-local-logo]')
        if(guestMode && logo)logo.src=this.d.business.logo
      }catch(e){
        // Our own cancellations already advance previewSeq. A browser-initiated
        // cancellation of the current request still needs a retry path.
        if(seq!==previewSeq || raw!==lastObserved)return
        // A failed render must never leave an earlier amount labelled as a live preview.
        this.previewFailure=e.status===422?'input':'request'
        this.warning=e.status?e.message:tr('Check your connection and try again.','Verbindung prüfen und erneut versuchen.',
          'Vérifiez votre connexion et réessayez.','Controlla la connessione e riprova.')
      }finally{if(seq===previewSeq)this.previewLoading=false}
    },
    async saveNow(){
      if(guestMode || !this.d || this.conflict || fileWrite)return false
      this.changed()
      clearTimeout(saveTimer)
      if(writer)return writer
      writer=this.flush()
      try{return await writer}finally{writer=null}
    },
    async flush(){
      try{
        while(lastSaved!==lastObserved){
          this.state='saving'
          const raw=lastObserved
          let data
          try{
            data=await api(this.endpoint,'PUT',{...JSON.parse(raw),version},{autosave:true, keepalive:raw.length<18000})
          }catch(e){
            if(e.status!==409)throw e
            // A closing tab can commit its keepalive request after the next tab loads.
            // Recognize an exact replay, but never overwrite another editor's changes.
            data=await api(this.endpoint)
            if(data.status!=='draft' || this.snapshot(data)!==raw)throw e
            this.d.attachments=data.attachments
          }
          version=data.version
          lastSaved=raw
          if(raw===lastObserved)this.totals=data.totals
          else store(lastObserved)
        }
        store(null)
        this.state='saved'
        this.error=''
        return true
      }catch(e){
        this.state='error'
        this.error=e.message
        this.conflict=e.status===409
        return false
      }
    },
    async saveCopy(){
      if(this.busy)return
      this.busy=true
      try{
        const copy=await api('/api/invoices','POST',{kind:this.d.kind,client_id:uid()})
        await api('/api/invoices/'+copy.id,'PUT',{...JSON.parse(this.snapshot()),version:copy.version})
        store(null)
        leaving=true
        location.href='/invoices/'+copy.id+'/edit'
      }catch(e){toast(e.message,'error')}finally{this.busy=false}
    },
    reload(){
      if(confirm(tr('Discard your unsaved edits and reload?','Ungespeicherte Änderungen verwerfen?'))){
        leaving=true;store(null);location.reload()
      }
    },
    async exportFile(raw,mail){
      const path=guestMode ? (mail?'/free/email-draft':'/free/pdf') :
        (mail?this.endpoint+'/email-draft':'/invoices/'+this.d.id+'/pdf?version='+version)
      let options={cache:'no-store',mode:'same-origin',redirect:'error',headers:workspaceHeaders}
      if(guestMode || mail){
        const data=guestMode ? JSON.parse(raw) : {version,email:this.d.customer?.email || ''}
        if(guestMode){
          data.business.logo=guestLogo
          data.items=data.items.filter(guestExportLine)
        }
        options={...options,method:'POST',headers:{...workspaceHeaders,'Content-Type':'application/json',
          'X-CSRFToken':csrf,'X-UI-Language':language},body:JSON.stringify(data)}
      }
      const res=await fetch(path,options)
      const type=mail?'message/rfc822':'application/pdf'
      if(!res.ok || res.headers.get('Content-Type')?.split(';')[0]!==type){
        const data=await res.json().catch(()=>null)
        throw Error(data?.error ? errorMessage(data.error) : tr('Cannot generate PDF. Check the document and try again.','PDF konnte nicht erstellt werden. Bitte Dokument prüfen.'))
      }
      return res.blob()
    },
    async download(format='pdf'){
      if(this.busy || !this.d || (guestMode && !this.checkDetails()))return
      const mail=format==='eml'
      this.busy=true
      try{
        if(!guestMode && !await this.saveNow()){
          if(mail)this.$refs.shareDialog.close()
          return
        }
        const raw=this.snapshot()
        const filename=this.exportName+(mail?'.eml':'.pdf')
        const file=await this.exportFile(raw,mail)
        if(raw!==this.snapshot())throw Error(tr('The document changed. Download it again.','Dokument geändert. Bitte erneut herunterladen.',
          'Le document a changé. Téléchargez-le à nouveau.','Il documento è cambiato. Scaricalo di nuovo.'))
        const a=document.createElement('a')
        a.href=URL.createObjectURL(file)
        a.download=filename
        a.click()
        if(mail)this.$refs.shareDialog.close()
        if(guestMode){lastSaved=raw;this.error=''}
        setTimeout(()=>URL.revokeObjectURL(a.href),30000)
      } catch(e){
        if(mail)this.shareError=e.message
        else if(guestMode)this.error=e.message
        else toast(e.message,'error')
      } finally{this.busy=false}
    },
    sharing:false,shareReady:false,shareError:'',
    clearShare(){
      shareBundle=null
      this.shareReady=false
      this.shareError=''
    },
    reviewEmail:false, offerPicker:false,
    startEmailReview(){
      if(boot.mail && this.checkDetails())this.openModal('finalize',{email:true})
    },
    async sharePdf(usePicker=false){
      if(this.busy || !this.d || (guestMode && !this.checkDetails()))return
      this.clearShare()
      // Never pre-render private data, especially the guest's local-only logo.
      this.offerPicker=boot.mail && !usePicker && canShareFiles()
      if((boot.mail && !usePicker) || !canShareFiles()){
        this.$refs.shareDialog.showModal()
        return
      }
      this.sharing=this.busy=true
      try{
        if(!guestMode && !await this.saveNow())return
        const raw=this.snapshot()
        const name=this.exportName+'.pdf'
        const [pdf,...extras]=await Promise.all([this.exportFile(raw,false),...this.separateFiles.map(f=>fetchShareFile(f))])
        if(raw!==this.snapshot())throw Error(tr('The document changed. Share again.','Dokument geändert. Bitte erneut teilen.',
          'Le document a changé. Partagez-le à nouveau.','Il documento è cambiato. Condividilo di nuovo.'))
        const files=[new File([pdf], name, {type:'application/pdf'}),...extras]
        if(extras.includes(null) || !canShareFiles(files)){this.$refs.shareDialog.showModal();return}
        shareBundle={raw,files,title:(this.d.title+' '+this.d.number).trim()}
        this.shareReady=true
        // On some browsers PDF rendering outlasts the initial tap's activation.
        if(navigator.userActivation?.isActive===false)this.$refs.shareDialog.showModal()
        else await this.openSharePicker()
      }catch(e){
        if(this.$refs.shareDialog.open)this.shareError=e.message
        else if(guestMode)this.error=e.message
        else toast(e.message,'error')
      }
      finally{this.sharing=this.busy=false}
    },
    async openSharePicker(){
      if(!shareBundle)return
      const {raw,files,title}=shareBundle
      const dialog=this.$refs.shareDialog
      this.busy=true
      try{
        await navigator.share({files,title})
        if(guestMode){lastSaved=raw;this.error=''}
      }catch(e){
        if(e.name!=='AbortError'){
          if(e.name==='NotAllowedError' && !dialog.open){
            dialog.showModal()
            return
          }
          this.clearShare()
          if(!dialog.open)dialog.showModal()
          return
        }
      }finally{this.busy=false}
      if(dialog.open)dialog.close()
      this.clearShare()
    },
    async selectCustomer(record,query){
      const choice=++customerChoice
      if(boot.limited_customers && query!==undefined){
        try {
          record=await api(this.endpoint+'/customers/search','POST',{query,id:record.id})
        } catch(error) {
          if(choice===customerChoice)toast(error.message,'error')
          return
        }
        if(choice!==customerChoice)return
      }
      this.d.customer={...record}
      this.d.currency=record.currency
      if(this.d.kind!=='quote')this.setTerms(record.terms)
    },
    setTerms(days){
      this.d.terms=days
      if(!this.d.issue_date || days==='' || days>3650 || days<0)return
      const due=new Date(this.d.issue_date+'T00:00:00Z')
      due.setUTCDate(due.getUTCDate()+Number(days))
      this.d.due_date=due.toISOString().slice(0,10)
    },
    updateTerms(){
      if(this.d.issue_date && this.d.due_date){
        const delta=(Date.parse(this.d.due_date)-Date.parse(this.d.issue_date))/86400000
        if(delta>=0)this.d.terms=delta
      }
    },
    changeLanguage(lang){
      if(this.d.title===documentTitle(this.d.kind,this.d.language))
        this.d.title=documentTitle(this.d.kind,lang)
      this.d.language=lang
    },
    addItem(index=this.d.items.length){
      const line=blankItem()
      this.rowOpen=null
      this.d.items.splice(index,0,line)
      this.$nextTick(()=>{
        refreshIcons()
        const el=document.querySelector('[data-line="'+line.uid+'"] .line-name')
        el?.scrollIntoView({block:'nearest'})
        el?.focus()
      })
    },
    useProduct(line,product){
      const {id,name,description,unit,price,tax,taxes}=product
      Object.assign(line,{product_id:id,name,description,unit,price,tax,taxes:itemTaxes.copy(taxes)})
      this.$nextTick(()=>document.querySelector('[data-line="'+line.uid+'"] input[inputmode]')?.focus())
    },
    pauseUndo(){clearTimeout(undoTimer)},
    scheduleUndo(){
      this.pauseUndo()
      if(this.removedLines.length)undoTimer=setTimeout(()=>this.clearUndo(),12000)
    },
    clearUndo(){this.pauseUndo();this.removedLines=[]},
    remove(index){
      // Undo is private to this tab and never part of a saved draft.
      const [line]=this.d.items.splice(index,1)
      if(!line)return
      if(this.rowOpen===line.uid)this.rowOpen=null
      this.removedLines.push({line,index})
      if(this.removedLines.length>10)this.removedLines.shift()
      this.scheduleUndo()
    },
    undoRemove(){
      const removed=this.removedLines.pop()
      if(!removed)return
      this.d.items.splice(removed.index,0,removed.line)
      this.scheduleUndo()
      this.$nextTick(()=>{
        refreshIcons()
        this.$refs.fields.querySelector('[data-line="'+removed.line.uid+'"]')?.scrollIntoView({block:'nearest'})
      })
    },
    move(i,step){const [row]=this.d.items.splice(i,1);this.d.items.splice(i+step,0,row)},
    copyItem(i){
      const copy={...this.d.items[i],uid:uid()}
      if(!guestMode)copy.taxes=itemTaxes.copy(copy.taxes)
      this.d.items.splice(i+1,0,copy)
      this.rowOpen=null
      this.$nextTick(refreshIcons)
    },
    checkDetails(){
      // Guide guests before export, and signed-in users only when finalizing a draft.
      // The server still validates the document and controls issuance.
      const prompt=(selector,message)=>{
        this.expanded=false
        this.selectTab('details')
        if(guestMode)this.error=message
        this.$nextTick(()=>{
          const field=this.$refs.fields.querySelector(selector)
          field?.scrollIntoView({block:'center'})
          field?.focus({preventScroll:true})
          if(!guestMode)toast(message,'error')
        })
        return false
      }
      if(guestMode){
        if(!this.d.business.name.trim())
          return prompt('[x-model="d.business.name"]',this.d.customer.name.trim()
            ? tr('Enter your business name.','Firmennamen eingeben.','Indiquez le nom de votre entreprise.','Inserisci il nome della tua azienda.')
            : tr('Enter the invoice number, your business name and the customer’s name.','Geben Sie Rechnungsnummer, Firmenname und Kundenname ein.',
              'Indiquez le numéro de facture, votre entreprise et le nom du client.','Inserisci il numero di fattura, il nome della tua azienda e del cliente.'))
        if(!this.d.customer.name.trim())
          return prompt('[x-model="d.customer.name"]',tr('Enter the customer’s name.','Kundennamen eingeben.','Indiquez le nom du client.','Inserisci il nome del cliente.'))
        if(!this.d.number.trim())
          return prompt('.doc-number input',tr('Enter an invoice number.','Rechnungsnummer eingeben.','Indiquez le numéro de facture.','Inserisci il numero di fattura.'))
        if(!this.d.issue_date || !this.d.due_date)
          return prompt(!this.d.issue_date?'[x-model="d.issue_date"]':'[x-model="d.due_date"]',
            tr('Choose a valid date.','Gültiges Datum wählen.','Choisissez une date valide.','Scegli una data valida.'))
        if(this.d.due_date<this.d.issue_date)
          return prompt('[x-model="d.due_date"]',tr('Due date cannot precede the issue date.','Die Fälligkeit darf nicht vor dem Rechnungsdatum liegen.',
            'La date d’échéance ne peut pas précéder la date de facturation.','La scadenza non può precedere la data della fattura.'))
      }else if(!this.d.customer?.name?.trim())
        return prompt('.customer-search input',tr('Select or add a customer.','Kunden auswählen oder hinzufügen.','Sélectionnez ou ajoutez un client.','Seleziona o aggiungi un cliente.'))
      if(!this.d.items.length)
        return prompt('.add-item',tr('Add your first item.','Erste Position hinzufügen.','Ajoutez un premier article.','Aggiungi la prima voce.'))
      const hasItems=guestMode && this.d.items.some(guestExportLine)
      for(const line of this.d.items){
        if(hasItems && !guestExportLine(line))continue
        const row='[data-line="'+line.uid+'"] '
        if(!line.name.trim())
          return prompt(row+'.line-name',tr('Enter an item name.','Artikelbezeichnung eingeben.','Indiquez le nom de l’article.','Inserisci il nome della voce.'))
        if(!(Number(line.quantity)>0))
          return prompt(row+'.line-qty input',tr('Enter a quantity above zero.','Menge grösser als null eingeben.','Indiquez une quantité supérieure à zéro.','Inserisci una quantità superiore a zero.'))
      }
      if(!guestMode && !this.d.title.trim()){
        this.more=true
        return prompt('[x-ref=titleInput]',tr('Enter a document title.','Dokumenttitel eingeben.','Saisissez un titre.','Inserisci un titolo.'))
      }
      return true
    },
    get dialogTitle(){
      return {customer:tr('New customer','Neuer Kunde'),billing:tr('Billing details','Rechnungsadresse'),
        sender:tr('Business details','Firmendetails'),product:tr('New product or service','Neuer Artikel'),
        finalize:tr('Finalize document','Dokument abschliessen')}[this.modal]
    },
    get submitText(){
      return this.modal==='finalize'?tr('Finalize','Abschliessen'):['billing','sender'].includes(this.modal)?
        tr('Apply changes','Übernehmen'):tr('Save and use','Speichern und verwenden')
    },
    openModal(type,source={}){
      this.modalError=''
      if(type==='finalize')this.reviewEmail=!!source.email
      if(type==='product'){
        this.productTarget=source
        this.form={...source,taxes:itemTaxes.copy(source.taxes),inherit_tax:itemTaxes.matches(source,boot.company_taxes)}
      }
      if(type==='sender')this.form={...this.d.business}
      if(type==='billing')this.form={...this.d.customer}
      if(type==='customer' || (type==='billing' && !this.d.customer))this.form={name:'',contact:'',email:'',phone:'',address:'',city:'',postal_code:'',tax_id:'',
        country:this.d.business.country,currency:this.d.currency,
        terms:this.d.kind==='quote'?this.d.business.terms:this.d.terms,...source}
      this.modal=type
      this.$nextTick(()=>{
        refreshIcons()
        this.$refs.dialog.showModal()
        this.$refs.dialog.querySelector('input:not([type=hidden])')?.focus()
      })
    },
    async submitModal(){
      if(this.busy)return
      this.busy=true
      this.modalError=''
      try{
        if(this.modal==='finalize'){
          if(!await this.saveNow())throw Error(this.error)
          const data=await api(this.endpoint+'/issue','POST',{version})
          location.href='/invoices/'+data.id+(this.reviewEmail?'#review-email':'')
          return
        }
        if(this.modal==='customer'){
          const path=boot.limited_customers ? this.endpoint+'/customers' : '/api/customers'
          await this.selectCustomer(await api(path,'POST',this.form))
        }
        if(this.modal==='billing')this.d.customer={...this.form}
        if(this.modal==='sender'){
          this.d.business={...this.form}
          if(this.form.country!=='CH')this.d.branding.swiss_qr=false
        }
        if(this.modal==='product'){
          const {name,description,unit,price}=this.form
          const product={name,description,unit,price,...itemTaxes.productValues(this.form)}
          this.useProduct(this.productTarget,await api('/api/products','POST',product))
        }
        this.$refs.dialog.close()
      }catch(e){this.modalError=e.message}finally{this.busy=false}
    },
    async saveBranding(){
      this.busy=true
      try{
        await api('/api/profile','PUT',{branding:this.d.branding,logo:this.d.business.logo})
        toast(tr('Default design saved','Standarddesign gespeichert'))
      }catch(e){toast(e.message,'error')}finally{this.busy=false}
    },
    removeLogo(){
      if(guestMode && this.d.business.logo){
        URL.revokeObjectURL(this.d.business.logo)
        guestLogo=''
      }
      this.d.business.logo=''
    },
    async logo(input){
      if(!input.files.length)return
      this.busy=true
      try{
        if(guestMode){
          const file=input.files[0]
          if(!['image/png','image/jpeg'].includes(file.type)||file.size>2097152)
            throw Error(tr('Choose a PNG or JPEG logo up to 2 MB.','Wähle ein PNG oder JPEG bis 2 MB.','Choisissez un logo PNG ou JPEG de 2 Mo maximum.','Scegli un logo PNG o JPEG fino a 2 MB.'))
          const image=await createImageBitmap(file).catch(()=>null)
          const valid=image && image.width*image.height<=12000000
          image?.close()
          if(!valid)throw Error(tr('Choose a valid image up to 12 megapixels.','Gültiges Bild bis 12 Megapixel wählen.','Choisissez une image valide de 12 mégapixels au maximum.','Scegli un’immagine valida fino a 12 megapixel.'))
          const encoded=await new Promise((resolve,reject)=>{
            const reader=new FileReader()
            reader.onload=()=>resolve(reader.result)
            reader.onerror=()=>reject(reader.error)
            reader.readAsDataURL(file)
          })
          this.removeLogo()
          guestLogo=encoded
          this.d.business.logo=URL.createObjectURL(file)
          return
        }
        const body=new FormData()
        body.append('file',input.files[0])
        this.d.business.logo=(await api('/api/logo','POST',body)).url
      }catch(e){toast(e.message,'error')}finally{input.value='';this.busy=false}
    },
    uploadingFile:'',
    async attachment(input,id){
      const upload=input && !id
      const toggle=input && id
      if(this.busy || (upload && !input.files.length))return
      this.busy=true
      try{
        if(!await this.saveNow())return
        fileWrite=true
        const path=this.endpoint+'/attachments'+(id?'/'+id:'')
        const accept=data=>{
          this.d.attachments=data.attachments
          version=data.version
          this.$nextTick(refreshIcons)
        }
        if(upload){
          const files=Array.from(input.files)
          if(files.length+this.d.attachments.length>10)
            throw Error(tr('Attach up to 10 files.','Bis zu 10 Dateien anhängen.','Joignez 10 fichiers au maximum.','Allega fino a 10 file.'))
          // Send one file per revision, in selection order, alongside the draft autosaver.
          for(const [index,file] of files.entries()){
            this.uploadingFile=(index+1)+' / '+files.length+' · '+file.name
            if(file.size>15*1024*1024)
              throw Error(tr('Choose a file up to 15 MB.','Datei bis 15 MB wählen.','Choisissez un fichier de 15 Mo maximum.','Scegli un file fino a 15 MB.'))
            const body=new FormData()
            body.append('file',file)
            accept(await api(path+'?version='+version,'POST',body))
          }
        }else if(toggle){
          accept(await api(path,'PATCH',{version,append_to_pdf:input.checked}))
        }else accept(await api(path+'?version='+version,'DELETE'))
      }catch(e){toast((this.uploadingFile?this.uploadingFile+' · ':'')+e.message,'error')}finally{
        this.uploadingFile=''
        if(upload)input.value=''
        if(toggle)input.checked=this.d.attachments.find(a=>a.id===id)?.append_to_pdf
        fileWrite=false
        this.busy=false
        if(lastObserved!==lastSaved)this.saveNow()
      }
    }
  }
}
