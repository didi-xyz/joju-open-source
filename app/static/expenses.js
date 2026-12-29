function expenseBook() {
  const config = JSON.parse(document.querySelector('#expense-config').textContent)
  const months = new Intl.DateTimeFormat(locale, {month:'long',year:'numeric',timeZone:'UTC'})
  const empty = (day, currency) => ({
    label:'', amount:'', currency, category:'other', frequency:'once',
    start_date:day, end_date:'', vat:'', supplier:'', note:''
  })
  let lookup = 0, current = 0
  return {
    ...config, code:config.currency, period:config.today.slice(0,7), query:'', limit:30, recurring:false,
    busy:false, error:'', summary:{}, rows:[], entry:empty(config.today,config.currency),
    editing:false, series:false, schedule:null, editError:'', saving:false, scanning:false,
    selectedReceipt:null, reused:false, fileReceipt:false, touched:{},
    receipts:[], receiptQuery:'', receiptError:'', receiptPage:1, receiptMore:false, loading:false,

    async init() {
      const url = new URL(location.href)
      if (!url.searchParams.has('receipt')) return this.refresh()
      const receipt = config.prefill
      this.period = receipt?.period || this.period
      this.code = receipt?.currency || this.code
      await this.refresh()
      if (this.error) return
      url.searchParams.delete('receipt')
      url.searchParams.delete('version')
      history.replaceState(history.state, '', url)
      if (!receipt) {
        this.error = tr('This receipt changed or is no longer available. Check Receipts.',
          'Dieser Beleg wurde geändert oder ist nicht mehr verfügbar. Prüfe die Belegliste.',
          'Ce justificatif a changé ou n’est plus disponible. Consultez les justificatifs.',
          'Questo giustificativo è cambiato o non è più disponibile. Controlla i giustificativi.')
        return
      }
      this.openExpense()
      this.attachReceipt(receipt)
    },
    get monthTitle() { return months.format(new Date(this.period+'-01T12:00:00Z')) },
    get reportPath() {
      const {start,end,currency} = this.summary
      return '/statistics?' + new URLSearchParams({view:'business',start,end,currency,workspace:workspaceId})
    },
    get receiptLink() {
      return this.entry.receipt_id ? '/expenses/receipts/'+this.entry.receipt_id+'/original?workspace='+encodeURIComponent(workspaceId) : null
    },
    get canAttach() {
      if (this.entry.receipt_id || this.entry.has_receipt) return false
      if (!this.series) return this.entry.frequency === 'once'
      return this.entry.frequency === this.schedule.frequency && this.entry.end_date === this.schedule.end_date
    },
    get filtered() {
      const q = this.query.trim().toLocaleLowerCase()
      if (!q) return this.rows
      return this.rows.filter(row=>[row.label,row.supplier,this.categories[row.category],row.note]
        .some(value=>value.toLocaleLowerCase().includes(q)))
    },
    get shown() { return this.filtered.slice(0,this.limit) },
    get emptyLabel() {
      if (this.query) return tr('No matching expenses','Keine passenden Ausgaben','Aucune dépense correspondante','Nessuna spesa corrispondente')
      if (this.recurring) return tr('No recurring expenses','Keine wiederkehrenden Ausgaben','Aucune dépense récurrente','Nessuna spesa ricorrente')
      if (this.summary.payroll && this.summary.payroll!=='0') return tr('No other expenses this month','Keine weiteren Ausgaben in diesem Monat','Aucune autre dépense ce mois-ci','Nessun’altra spesa questo mese')
      return tr('No expenses this month','Keine Ausgaben in diesem Monat','Aucune dépense ce mois-ci','Nessuna spesa questo mese')
    },
    get removeLabel() {
      return this.series ? tr('Stop recurring expense','Wiederholung beenden','Arrêter la récurrence','Interrompi ripetizione')
        : tr('Remove expense','Ausgabe entfernen','Supprimer la dépense','Elimina spesa')
    },
    get removeHint() {
      if (this.series) return tr('Remove this and all later occurrences from','Diese und alle späteren Ausgaben entfernen ab',
        'Supprimer cette dépense et les suivantes à partir du','Rimuovi questa spesa e le successive dal')+' '+formatDate(this.entry.day)+'?'
      return tr('Remove this expense from reports? The original receipt will be kept.',
        'Diese Ausgabe aus den Berichten entfernen? Der Originalbeleg bleibt erhalten.',
        'Retirer cette dépense des rapports ? Le justificatif original sera conservé.',
        'Rimuovere questa spesa dai rapporti? Il giustificativo originale verrà conservato.')
    },
    moveMonth(step) {
      const first = new Date(this.period+'-01T12:00:00Z')
      first.setUTCMonth(first.getUTCMonth()+step)
      this.period = first.toISOString().slice(0,7)
      return this.refresh()
    },
    setPeriod(input) {
      if (input.validity.valid && /^[1-9]\d{3}-(0[1-9]|1[0-2])$/.test(input.value)) {
        this.period = input.value
        return this.refresh()
      }
      input.value = this.period
    },
    setView(recurring) {
      if (recurring === this.recurring) return
      this.recurring = recurring
      this.query = ''
      return this.refresh()
    },
    async refresh() {
      const version = ++current
      const filters = '?' + new URLSearchParams({month:this.period,currency:this.code})
      this.busy = true
      this.limit = 30
      this.error = ''
      try {
        const [month, series] = await Promise.all([
          api('/api/expenses'+filters),
          this.recurring ? api('/api/expenses/schedules'+filters) : null
        ])
        if (version !== current) return
        this.summary = month
        this.rows = series || month.rows
        this.$nextTick(refreshIcons)
      } catch (err) {
        if (version !== current) return
        this.error = err.message
        this.summary = {}
        this.rows = []
      } finally {
        if (version === current) this.busy = false
      }
    },
    openExpense(row) {
      if (this.busy || this.saving || this.scanning) return
      this.editError = ''
      this.editing = !!row
      this.schedule = row || null
      this.series = !!row && row.frequency !== 'once'
      this.selectedReceipt = null
      this.touched = {}
      const day = this.today.startsWith(this.period) ? this.today : this.period+'-01'
      this.entry = row ? {...row, start_date:row.day} : empty(day,this.code)
      if (!row && this.recurring) this.entry.frequency='monthly'
      this.$nextTick(()=>{
        if (!this.$refs.editor.open) this.$refs.editor.showModal()
        this.$refs.editor.scrollTop = 0
        if (!row) this.$refs.label.focus()
      })
    },
    async saveExpense(remove=false) {
      if (this.saving || this.scanning) return
      this.saving = true
      this.editError = ''
      const entry = this.entry
      const form = {...entry}
      if (this.selectedReceipt) {
        form.receipt_version = this.selectedReceipt.version
        form.file_receipt = this.fileReceipt
        if (this.series) form.receipt_for_day = true
      } else delete form.receipt_id
      try {
        const url = '/api/expenses'+(this.editing ? '/'+entry.id : '')
        const result = await api(url,remove ? 'DELETE' : this.editing ? 'PUT' : 'POST',
          remove ? {version:entry.version,day:entry.day} : form)
        this.$refs.editor.close()
        if (!remove) {
          this.period = result.day.slice(0,7)
          this.code = result.currency
          this.recurring = false
        }
        this.query = ''
        toast(remove ? tr('Expenses updated','Ausgaben aktualisiert','Dépenses mises à jour','Spese aggiornate')
          : tr('Expense saved','Ausgabe gespeichert','Dépense enregistrée','Spesa salvata'))
        await this.refresh()
      } catch(err) {
        this.editError = err.message
        this.$refs.editor.scrollTop = 0
      } finally {
        this.saving = false
      }
    },
    clearPicker() {
      lookup++
      this.receipts = []
      this.receiptQuery = this.receiptError = ''
      this.receiptMore = this.loading = false
    },
    async uploadReceipt(input) {
      const file = input.files[0]
      input.value = ''
      if (!file || this.scanning || this.saving) return
      this.editError = ''
      this.scanning = true
      try {
        if (!file.size || file.size > 12 * 1024 * 1024) {
          throw new Error(tr('Choose a file up to 12 MB.', 'Wähle eine Datei bis 12 MB.',
            'Choisissez un fichier de 12 Mo maximum.', 'Scegli un file fino a 12 MB.'))
        }
        const form = new FormData()
        form.append('file',file)
        const result = await api('/api/expenses/receipt-upload','POST',form)
        this.attachReceipt(result.receipt, result.duplicate)
      } catch (error) {
        this.editError = error.message
        this.$refs.editor.scrollTop = 0
      } finally {
        this.scanning = false
      }
    },
    attachReceipt(receipt, duplicate=false) {
      this.selectedReceipt = receipt
      this.reused = duplicate
      this.editError = ''
      this.fileReceipt = receipt.can_file && !this.editing
      this.entry.receipt_id = receipt.id
      if (!this.editing) {
        // Choosing a scan after typing should never discard a manual correction.
        this.entry.frequency = 'once'
        this.entry.end_date = ''
        const fields = {
          label:receipt.supplier || receipt.filename.slice(0,160),
          supplier:receipt.supplier, category:receipt.category, amount:receipt.amount, vat:receipt.vat,
          currency:receipt.currency || this.code, start_date:receipt.start_date
        }
        for (const [key,value] of Object.entries(fields)) {
          if (!this.touched[key]) this.entry[key] = value
        }
      }
      this.$refs.editor.scrollTop = 0
    },
    clearAttachment() {
      this.entry.receipt_id = null
      this.selectedReceipt = null
      this.fileReceipt = this.reused = false
    },
    pickReceipt() {
      this.clearPicker()
      this.$refs.receipts.showModal()
      this.searchReceipts()
    },
    async searchReceipts(page=1) {
      if (!this.$refs.receipts.open) return
      const version = ++lookup
      this.loading = true
      this.receiptError = ''
      try {
        const found = await api('/api/expenses/receipts?' + new URLSearchParams({page,q:this.receiptQuery}))
        if (version !== lookup) return
        this.receipts = page===1 ? found.rows : [...this.receipts,...found.rows]
        this.receiptMore = found.more
        this.receiptPage = page
        this.$nextTick(refreshIcons)
      } catch(err) {
        if (version === lookup) this.receiptError = err.message
      } finally {
        if (version === lookup) this.loading = false
      }
    },
    selectReceipt(row) {
      this.$refs.receipts.close()
      if (!this.$refs.editor.open) this.openExpense()
      this.attachReceipt(row)
    }
  }
}
