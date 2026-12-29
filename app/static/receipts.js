/* The original is immutable. The editable filing details are versioned separately. */
function receiptShelf() {
  let ticket = 0, original
  const settings = JSON.parse(document.getElementById('receipt-settings').textContent)
  const periods = new Intl.DateTimeFormat(locale, {month:'long', year:'numeric', timeZone:'UTC'})
  return {
    ...settings, rows:[], counts:{}, page:1, pages:1, total:0, folder:'all', query:'',
    uploaders:[], uploaderId:'',
    loading:true, drag:false, working:false, saving:false, error:'', message:'', progress:'',
    draft:null, sheet:1, modalError:'', deleteError:'', editYear:'', editMonth:'', scope:'all', from:'', to:'',
    init(){
      this.refresh(1).then(()=>{
        const params = new URLSearchParams(location.search)
        const dates = ['start','end'].map(key=>params.get(key))
        if (!this.error && dates.every(d=>/^\d{4}-\d{2}-\d{2}$/.test(d||''))) {
          this.scope='custom'
          this.from=dates[0]
          this.to=dates[1]
          this.$refs.exportDialog.showModal()
        }
      })
      window.addEventListener('beforeunload', event=>{
        if(this.working){event.preventDefault(); event.returnValue=true}
      })
      window.addEventListener('pageshow', event=>{
        if(event.persisted)this.refresh(this.page)
      })
    },
    get years(){
      const years = Object.keys(this.counts).filter(k=>/^\d{4}$/.test(k))
      if (this.year && !years.includes(this.year)) years.push(this.year)
      return years.sort().reverse()
    },
    get uploader(){return this.uploaders.find(person => String(person.id)===this.uploaderId)},
    get employeeFilter(){return this.uploaderId ? {uploaded_by:this.uploaderId} : {}},
    uploaderName(person){
      if (!person) return ''
      const duplicate = this.uploaders.some(p => p.id !== person.id && p.name === person.name)
      return person.name + (duplicate ? ' · #'+person.id : '')
    },
    get year(){return /^\d{4}/.test(this.folder)?this.folder.slice(0,4):''},
    get month(){return this.year?this.folder.slice(5):''},
    get imageUrl(){return this.draft?'/receipts/'+this.draft.id+'/preview?page='+this.sheet:''},
    monthName(value){return value?periods.format(new Date(value+'-01T00:00:00Z')):''},
    sourceName(name){
      return {manual:tr('Manual','Manuell','Manuel','Manuale'),openai:'OpenAI',pdf:'PDF',ocr:'OCR'}[name]
    },
    async refresh(page){
      const seq=++ticket
      this.loading=true
      try{
        const params = new URLSearchParams({page,folder:this.folder,q:this.query,...this.employeeFilter})
        const data=await api('/api/receipts?'+params)
        if(seq!==ticket)return
        if(this.uploaderId && !data.uploaders?.some(person=>String(person.id)===this.uploaderId)){
          // Deleting the last upload can remove this option or the filter itself.
          this.uploaderId=''
          this.message=tr('Employee filter cleared.','Mitarbeiterfilter zurückgesetzt.',
            'Filtre de collaborateur réinitialisé.','Filtro collaboratore azzerato.')
          return this.refresh(1)
        }
        Object.assign(this,data)
        this.$nextTick(refreshIcons)
      } catch(e){if(seq===ticket)this.error=e.message}
      finally{if(seq===ticket)this.loading=false}
    },
    choose(folder){
      this.folder=folder
      this.query=this.error=''
      return this.refresh(1)
    },
    chooseUploader(id){
      this.uploaderId=id
      this.message=this.error=''
      return this.refresh(1)
    },
    async upload(chosen){
      const files=Array.from(chosen)
      if(!files.length || this.working)return
      this.working=true
      this.message=this.error=''
      let filed=0, pending=0, duplicates=0, fallback=false
      const failed=[]
      for(const [i,file] of files.entries()){
        this.progress=(i+1)+' / '+files.length
        try{
          if(file.size>12*1024*1024)throw Error('12 MB max.')
          const data=new FormData()
          data.append('file',file)
          const result=await api('/api/receipts','POST',data)
          if(result.duplicate)duplicates++
          else if(result.receipt.period)filed++
          else pending++
          fallback ||= !!result.fallback
          this.query=this.uploaderId=''
          this.folder='all'
          await this.refresh(1)
        } catch(e){failed.push(file.name+' · '+e.message)}
      }
      this.working=false
      this.error=failed.join(' · ')
      this.message=[
        filed&&filed+' '+tr('filed','zugeordnet','classé(s)','classificati'),
        pending&&pending+' '+tr('to review','zu prüfen','à vérifier','da verificare'),
        duplicates&&duplicates+' '+tr('already uploaded (check Archive too)','bereits vorhanden (auch im Archiv prüfen)','déjà importé(s), voir aussi les archives','già presenti, controlla anche l’archivio'),
        fallback&&tr('OpenAI unavailable. Used local recognition.','OpenAI nicht erreichbar. Lokal gelesen.','OpenAI indisponible. Lecture locale utilisée.','OpenAI non disponibile. Lettura locale.')
      ].filter(Boolean).join(' · ')
    },
    async toggleCloud(input){
      this.saving=true
      try{
        const data=await api('/api/receipts/preferences','PUT',{ai:input.checked})
        this.cloud=data.ai
      }catch(e){input.checked=this.cloud;this.error=e.message}
      finally{this.saving=false}
    },
    open(row){
      this.sheet=1
      this.modalError=''
      original=row
      this.draft={...row}
      const period=row.period||row.day.slice(0,7)
      this.editMonth=period.slice(5)
      this.editYear=period.slice(0,4)
      this.$nextTick(()=>{refreshIcons();this.$refs.detail.showModal()})
    },
    async findDate(){
      const target=this.draft
      this.saving=true
      this.modalError=''
      try{
        const {day}=await api('/api/receipts/'+target.id+'/find-date','POST',{})
        if(this.draft!==target)return
        if(!day)throw Error(tr('No clear date found. Choose a month and year.','Kein eindeutiges Datum gefunden. Monat und Jahr auswählen.','Date incertaine. Choisissez le mois et l’année.','Data incerta. Seleziona mese e anno.'))
        this.draft.day=day
        this.setDay(day)
      }catch(e){this.modalError=e.message}
      finally{this.saving=false}
    },
    setDay(value){
      if(value){
        this.editYear=value.slice(0,4)
        this.editMonth=value.slice(5,7)
      }
    },
    setMonth(){
      this.$nextTick(()=>{
        if(this.draft.day.slice(0,7)!==this.editYear+'-'+this.editMonth)this.draft.day=''
      })
    },
    archive(){return this.commit({archived:!this.draft.archived})},
    askToDelete(){
      if(!this.draft || this.saving || this.draft.can_delete===false)return
      this.deleteError=''
      this.$refs.deleteDialog.showModal()
    },
    async deleteReceipt(){
      if(!this.draft || this.saving || !this.$refs.deleteDialog.open)return
      const {id,version}=this.draft
      this.saving=true
      try{
        await api('/api/receipts/'+id,'DELETE',{version})
        this.$refs.deleteDialog.close()
        this.$refs.detail.close()
        this.rows=this.rows.filter(row=>row.id!==id)
        this.message=this.error=''
        await this.refresh(this.page)
        toast(tr('Receipt deleted','Beleg gelöscht','Justificatif supprimé','Giustificativo eliminato'))
      }catch(e){
        if(e.status===409 || e.status===404){
          this.$refs.deleteDialog.close()
          this.$refs.detail.close()
          await this.refresh(this.page)
          toast(tr('The receipt changed or is no longer available. Check the updated list.',
            'Der Beleg wurde geändert oder ist nicht mehr verfügbar. Prüfe die aktualisierte Liste.',
            'Le justificatif a changé ou n’est plus disponible. Vérifiez la liste mise à jour.',
            'Il giustificativo è cambiato o non è più disponibile. Controlla l’elenco aggiornato.'),'error')
        }else this.deleteError=e.message
      }finally{this.saving=false}
    },
    save(prepareExpense=false){
      const {merchant,amount,currency,vat,category,day,note}=this.draft
      const period=this.editMonth && this.editYear ? this.editYear+'-'+this.editMonth : ''
      return this.commit({merchant,amount,currency,vat,category,day,note,period},prepareExpense)
    },
    async commit(fields,prepareExpense=false){
      if(this.saving || !this.draft)return
      this.saving=true
      this.modalError=''
      try{
        // Opening the expense editor alone must preserve the scan source and revision.
        const unchanged=prepareExpense && Object.keys(fields).every(key=>fields[key]===original[key])
        const row=unchanged?original:await api('/api/receipts/'+this.draft.id,'PUT',{...fields,version:this.draft.version})
        this.$refs.detail.close()
        if(prepareExpense){
          location.assign('/expenses?'+new URLSearchParams({receipt:row.id,version:row.version,workspace:workspaceId}))
          return
        }
        this.message=''
        this.error=''
        await this.refresh(this.page)
        toast(row.archived?tr('Archived','Archiviert','Archivé','Archiviato'):tr('Saved','Gespeichert'))
      }catch(e){this.modalError=e.message}
      finally{this.saving=false}
    },
    openExport(){
      this.modalError=''
      this.scope=this.month?'custom':this.folder
      if(this.scope==='all' && !this.counts.all)this.scope='archive'
      this.from=this.month?this.folder+'-01':''
      this.to=this.month?new Date(Date.UTC(+this.year,+this.month,0)).toISOString().slice(0,10):''
      this.$refs.exportDialog.showModal()
    },
    async download(format){
      if(this.saving)return
      const params=this.scope==='custom'?{start:this.from,end:this.to}:{folder:this.scope}
      const suffix='?'+new URLSearchParams({...params,...this.employeeFilter,workspace:workspaceId})
      this.saving=true
      try{
        const {count}=await api('/api/receipts/export-count'+suffix)
        if(!count)throw Error(tr('No receipts for this period.','Keine Belege für diesen Zeitraum.','Aucun justificatif pour cette période.','Nessun documento nel periodo.'))
        const link=document.createElement('a')
        link.href='/receipts/export.'+format+suffix
        link.download=''
        link.click()
        this.$refs.exportDialog.close()
      }catch(e){this.modalError=e.message}
      finally{this.saving=false}
    }
  }
}
