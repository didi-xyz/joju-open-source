function projectTracker() {
  const config = JSON.parse(document.getElementById('project-config').textContent)
  let requestId = 0
  let interval, timerOrigin = 0
  let searchDelay, searchRequest
  const filters = () => ({ project_id:'', user_id:'', start:'', end:'' })
  const tracker = () => ({ project_id:'', billable:true, description:'' })
  const numeric = value => String(value).trim().replace(',', '.')
  return {
    ...config, tab:'time', projects:[], employees:[], assignees:[], my_id:null, entries:[], page:1, pages:1,
    count:0, seconds:0, billable:0, available:0, elapsed:0, timer:null, fingerprint:'',
    loading:true, saving:false, error:'', dialogError:'', loaded:false,
    filter:filters(), activity:tracker(), entry:{}, project:{}, rate:'', tax:'0', timesheet:false, includeEmployees:false,
    customer:null, choosingCustomer:false, searching:false, matches:[], searchError:'',
    init(){
      const params = new URLSearchParams(location.search)
      const project = params.get('project_id')
      if (/^[1-9]\d{0,9}$/.test(project || '') && params.get('workspace') === workspaceId) {
        this.filter.project_id = project
        if (/^\d{4}-\d{2}-\d{2}$/.test(params.get('end') || '')) this.filter.end = params.get('end')
      }
      this.refresh()
      interval = setInterval(() => {
        if (this.timer) this.elapsed = Math.max(0, Math.floor((Date.now() - timerOrigin) / 1000))
      }, 500)
    },
    destroy(){ clearInterval(interval); this.stopCustomerSearch() },
    get active(){ return this.projects.filter(p => p.status === 'active') },
    get selected(){ return this.projects.find(p => p.id == this.filter.project_id) },
    get canAssign(){
      return !!this.my_id && (!this.entry.id || this.entry.reassignable)
    },
    personLabel(person){
      const me = person.id === this.my_id ? ' ('+tr('Me','Ich','Moi','Io')+')' : ''
      const duplicate = this.assignees.some(p => p.id !== person.id && p.name === person.name)
      return person.name + me + (duplicate ? ' · #'+person.id : '')
    },
    get filtered(){ return Object.values(this.filter).some(Boolean) },
    get exportUrl(){
      return '/projects/export.xlsx?' + new URLSearchParams({...this.filter, workspace:workspaceId})
    },
    clock(seconds){
      const h = Math.floor(seconds / 3600)
      const m = Math.floor(seconds % 3600 / 60)
      const s = seconds % 60
      return [h,m,s].map(v => String(v).padStart(2,'0')).join(':')
    },
    duration(seconds){
      if (!seconds) return '0 h'
      const h = Math.floor(seconds / 3600)
      const m = Math.floor(seconds % 3600 / 60)
      const s = seconds % 60
      return [h && h+' h', m && m+' min', s && s+' s'].filter(Boolean).join(' ')
    },
    status(value){
      return {
        active:tr('Active','Aktiv','Actif','Attivo'),
        paused:tr('Paused','Pausiert','En pause','In pausa'),
        completed:tr('Completed','Abgeschlossen','Terminé','Completato')
      }[value]
    },
    async refresh(page=1){
      const ticket = ++requestId
      this.loading = true
      this.error = this.fingerprint = ''
      try {
        const params = new URLSearchParams({...this.filter, page})
        const result = await api('/api/projects/time?' + params)
        if (ticket !== requestId) return
        Object.assign(this, result)
        this.loaded = true
        this.elapsed = result.timer?.elapsed || 0
        timerOrigin = Date.now() - this.elapsed * 1000
        if (!this.active.some(p => p.id == this.activity.project_id)) {
          this.activity.project_id = String(this.active[0]?.id || '')
        }
        this.$nextTick(() => {
          // Restore selection after Alpine has inserted dynamic option elements.
          if (this.$refs.activity) this.$refs.activity.value = this.activity.project_id
          refreshIcons()
        })
      } catch (e) {
        if (ticket === requestId) this.error = e.message
      } finally {
        if (ticket === requestId) this.loading = false
      }
    },
    chooseProject(id=''){
      this.tab = 'time'
      this.filter = filters()
      this.filterProject(id)
    },
    filterProject(id){
      this.filter.project_id = String(id)
      if (this.active.some(p => p.id == id)) this.activity.project_id = String(id)
      this.refresh()
    },
    async save(action, dialog){
      if (this.saving) return
      this.saving = true
      this.dialogError = ''
      try {
        await action()
        dialog?.close()
        await this.refresh()
      } catch(e) {
        if (dialog) this.dialogError = e.message
        else toast(e.message,'error')
        if (e.status === 409) await this.refresh()
      } finally {
        this.saving = false
      }
    },
    toggleTimer(){
      this.save(async () => {
        if (this.timer) {
          const saved = await api('/api/projects/timer/' + this.timer.id + '/stop','POST')
          this.activity = {...tracker(), project_id:String(saved.project_id)}
          toast(tr('Time saved','Zeit gespeichert','Temps enregistré','Tempo salvato')+' · '+this.duration(saved.seconds))
        } else {
          await api('/api/projects/timer/start','POST',this.activity)
        }
      })
    },
    openProject(row){
      this.dialogError = ''
      this.project = row ? {...row, hours:row.budget_minutes ? String(+(row.budget_minutes / 60).toFixed(4)) : ''}
        : {name:'', customer:'', hours:'', status:'active'}
      this.$nextTick(() => this.$refs.projectDialog.showModal())
    },
    saveProject(){
      const {id, name, customer, status, hours, version} = this.project
      const budget_minutes = hours ? Math.round(Number(numeric(hours)) * 60) : null
      if (hours && (!Number.isInteger(budget_minutes) || budget_minutes < 1)) {
        this.dialogError = tr('Enter at least one minute.','Mindestens eine Minute eingeben.',
          'Indiquez au moins une minute.', 'Inserisci almeno un minuto.')
        return
      }
      this.save(async () => {
        const project = await api('/api/projects'+(id ? '/'+id : ''), id ? 'PATCH' : 'POST',
          {name, customer, status, budget_minutes, version})
        if (!id && project.status === 'active') this.activity.project_id = String(project.id)
        if (!id && this.projects.length) this.tab = 'projects'
      }, this.$refs.projectDialog)
    },
    openEntry(row){
      this.dialogError = ''
      this.entry = row ? {...row, project_id:String(row.project_id), duration:this.clock(row.seconds)}
        : {...this.activity, day:this.today, duration:'', description:this.timer ? '' : this.activity.description}
      if (this.my_id) {
        const worker = this.assignees.find(p => p.id == this.filter.user_id)
        this.entry.originalUser = row?.user_id
        this.entry.user_id = String(row?.user_id || worker?.id || this.my_id)
      }
      this.$nextTick(() => {
        this.$refs.entryProject.value = this.entry.project_id
        if (this.canAssign) this.$refs.entryEmployee.value = this.entry.user_id
        this.$refs.entryDialog.showModal()
      })
    },
    saveEntry(){
      const {id, project_id, day, description, duration, billable, version} = this.entry
      const value = duration.trim()
      const parts = value.match(/^(\d{1,6}):([0-5]\d)(?::([0-5]\d))?$/)
      const seconds = parts ? +parts[1]*3600 + +parts[2]*60 + +(parts[3]||0)
        : /^\d+(?:[.,]\d+)?$/.test(value) && Math.round(Number(numeric(value))*3600)
      if (!seconds || seconds > Math.max(86400, this.entry.seconds || 0)) {
        this.dialogError = tr('Use 1:30 or 1.5 for 90 minutes. Maximum 24 hours.',
          '1:30 oder 1,5 für 90 Minuten eingeben. Maximal 24 Stunden.',
          'Pour 90 minutes, tapez 1:30 ou 1,5. Maximum 24 heures.',
          'Per 90 minuti inserisci 1:30 o 1,5. Massimo 24 ore.')
        return
      }
      this.save(async () => {
        const payload = {project_id, day, description, seconds, billable, version}
        if (this.canAssign && this.entry.user_id != this.entry.originalUser) {
          payload.user_id = this.entry.user_id
        }
        await api('/api/projects/time'+(id ? '/'+id : ''),id ? 'PATCH' : 'POST',
          payload)
        if (!id && !this.timer) this.activity = {...tracker(), project_id}
        toast(tr('Time saved','Zeit gespeichert','Temps enregistré','Tempo salvato'))
      }, this.$refs.entryDialog)
    },
    deleteEntry(){
      if (!confirm(tr('Delete this entry?', 'Eintrag löschen?', 'Supprimer cette saisie ?', 'Eliminare questa voce?'))) return
      this.save(() => api('/api/projects/time/'+this.entry.id,'DELETE',{version:this.entry.version}), this.$refs.entryDialog)
    },
    openBilling(){
      this.dialogError = this.rate = ''
      this.customer = null
      this.choosingCustomer = false
      this.timesheet = this.includeEmployees = false
      this.tax = config.companyTax
      this.$refs.billing.showModal()
    },
    get billingCurrency(){ return this.customer?.currency || config.currency },
    contactLabel(c){
      const terms = c.terms ? c.terms + (c.terms === 1 ? tr(' day',' Tag',' jour',' giorno')
        : tr(' days',' Tage',' jours',' giorni')) : tr('On receipt','Sofort','À réception','Alla ricezione')
      return [c.email || c.contact, c.city || c.address, c.currency, terms].filter(Boolean).join(' · ')
    },
    stopCustomerSearch(){
      clearTimeout(searchDelay)
      searchRequest?.abort()
      this.matches = []
      this.choosingCustomer = false
    },
    toggleCustomers(){
      if (this.choosingCustomer) return this.stopCustomerSearch()
      this.choosingCustomer = true
      const input = this.$refs.customerSearch
      input.value = this.customer?.name || this.selected.customer
      this.searchCustomers(input.value, 0)
      this.$nextTick(() => { input.focus(); input.select() })
    },
    searchCustomers(value, delay=200){
      clearTimeout(searchDelay)
      searchRequest?.abort()
      this.matches = []
      this.searchError = ''
      this.searching = true
      searchDelay = setTimeout(async () => {
        searchRequest = new AbortController()
        const {signal} = searchRequest
        try {
          const query = new URLSearchParams({q:value.trim(), limit:12})
          const rows = await api('/api/customers?'+query, 'GET', undefined, {signal})
          if (!signal.aborted) this.matches = rows
        } catch (e) {
          if (!signal.aborted) this.searchError = e.message
        } finally {
          if (!signal.aborted) this.searching = false
        }
      }, delay)
    },
    useCustomer(customer){
      const previous = this.billingCurrency
      this.customer = customer
      // A numeric rate entered in one currency should not silently change units.
      if (this.billingCurrency !== previous) this.rate = ''
      this.dialogError = ''
      const rate = this.$refs.hourlyRate
      this.stopCustomerSearch()
      this.$nextTick(() => rate.focus())
    },
    invoice(){
      if (this.choosingCustomer) return
      this.save(async () => {
        const {user_id, start, end} = this.filter
        const doc = await api('/api/projects/'+this.selected.id+'/invoice','POST',{
          user_id, start, end, version:this.selected.version, fingerprint:this.fingerprint,
          rate:numeric(this.rate), tax:numeric(this.tax), timesheet:this.timesheet,
          ...(this.customer ? {customer:this.customer} : {}),
          taxes:this.tax === config.companyTax ? config.companyTaxes : [],
          include_employees:this.timesheet && this.includeEmployees
        })
        window.location.assign(doc.url)
      }, this.$refs.billing)
    }
  }
}
