function keySettings(keys, grants, defaultCurrency, operations) {
  const apiURL = window.location.origin + '/api/v1/invoices'
  const timestamp = new Intl.DateTimeFormat(locale, { dateStyle: 'short', timeStyle: 'medium' })
  return {
    keys, name: '', scope:'invoices', canIssue:false, canManage:false, target:null, secret:'', busy:false, error:'', copied:false,
    grants, permissions:[], mode:'create', duration:'', maxAmount:'', currency:defaultCurrency,
    restrict:false, filter:'',
    get needsExpiry() { return ['custom','workspace'].includes(this.scope) },
    get selecting() { return this.scope === 'custom' || this.restrict },
    resetPermissions() {
      this.permissions = []
      this.restrict = false
      this.filter = ''
      this.fullAccess = false
    },
    operationName(id) {
      const op = operations.find(row => row.id === id)
      return op ? op.method + ' ' + op.path : id
    },
    get options() {
      const search = this.filter.toLowerCase().trim()
      return operations.filter(op => op.scope === this.scope &&
        (op.method+' '+op.path+' '+op.label+' '+op.id).toLowerCase().includes(search))
    },
    emailPreset() {
      this.filter = 'delivery'
      this.permissions = ['get_invoices_invoice_id_delivery','post_invoices_invoice_id_delivery_preview',
        'post_invoices_invoice_id_delivery']
    },
    history:[], historyName:'', fullAccess:false,
    noExpiry:tr('No expiry','Unbefristet','Sans expiration','Nessuna scadenza'),
    expiryPrompt:tr('Choose expiry','Ablauf wählen','Choisir une durée','Scegli durata'),
    keepExpiry:tr('Keep current expiry','Gültigkeit beibehalten','Conserver la validité','Mantieni validità attuale'),
    expiredLabel:tr('Expired','Abgelaufen','Expirée','Scaduta'),
    revokedLabel:tr('Revoked','Widerrufen','Révoquée','Revocata'),
    copyLabel: tr('Copy', 'Kopieren', 'Copier', 'Copia'),
    copiedLabel: tr('Copied', 'Kopiert', 'Copié', 'Copiata'),
    example: [
      'curl "' + apiURL + '" \\',
      '  -H "Authorization: Bearer $JOJU_API_KEY" \\',
      '  -H "Content-Type: application/json" \\',
      '  -H "Idempotency-Key: order-1052" \\',
      "  -d '{",
      '    "customer": {"name": "Alpine AG"},',
      '    "currency": "CHF",',
      '    "items": [{',
      '      "name": "Design", "quantity": "2",',
      '      "price": "120.00", "tax": "8.1"',
      '    }]',
      "  }'",
    ].join('\n'),
    localTime(value) {
      return value ? timestamp.format(new Date(value)) : ''
    },
    eventLabel(value) {
      return {
        created:tr('Created','Erstellt','Créée','Creata'),
        revoked:this.revokedLabel,
        rotated:tr('Key rotated','Schlüssel erneuert','Clé renouvelée','Chiave rinnovata'),
      }[value] || value
    },
    get supportsLimit() {
      return this.scope === 'invoices' || this.scope === 'expenses' ||
        (this.scope === 'assistant' && this.permissions.some(p =>
          ['invoice_drafts','quote_drafts','reminder_drafts','product_drafts','payment_drafts'].includes(p)))
    },
    get heading() {
      if (this.secret) return tr('Your API key', 'Dein API-Schlüssel', 'Votre clé API', 'La tua chiave API')
      if (this.mode === 'rotate') return tr('Rotate key?', 'Schlüssel erneuern?', 'Renouveler la clé ?', 'Rinnovare la chiave?')
      if (this.target) return tr('Revoke key?', 'Schlüssel widerrufen?', 'Révoquer la clé ?', 'Revocare la chiave?')
      return tr('New API key', 'Neuer API-Schlüssel', 'Nouvelle clé API', 'Nuova chiave API')
    },
    get action() {
      if (this.secret) return tr('Done', 'Fertig', 'Terminé', 'Fine')
      if (this.mode === 'rotate') return tr('Rotate key', 'Schlüssel erneuern', 'Renouveler la clé', 'Rinnova chiave')
      if (this.target) return tr('Revoke key', 'Widerrufen', 'Révoquer', 'Revoca chiave')
      return tr('Create key', 'Schlüssel erstellen', 'Créer une clé', 'Crea chiave')
    },
    forget() {
      if (this.$refs.token) this.$refs.token.value = ''
      this.name = this.error = this.secret = ''
      this.mode = 'create'
      this.resetPermissions()
      this.maxAmount = this.duration = ''
      this.currency = defaultCurrency
      this.scope = 'invoices'
      this.fullAccess = false
      this.canIssue = this.canManage = this.copied = false
      this.target = null
    },
    open(entry = null, mode = 'create') {
      if (this.busy) return
      this.forget()
      this.target = entry
      this.mode = mode
      if (entry?.expired) this.duration = '30'
      this.$nextTick(() => {
        this.$refs.modal.showModal()
        this.$refs.modal.scrollTop = 0
      })
    },
    async showActivity(entry) {
      if (this.busy) return
      this.busy = true
      try {
        this.history = await api('/api/settings/keys/' + entry.id + '/activity')
        this.historyName = entry.name
        this.$nextTick(() => this.$refs.history.showModal())
      } catch (error) {
        toast(error.message, 'error')
      } finally {
        this.busy = false
      }
    },
    async submit() {
      if (this.busy) return
      if (this.secret) return this.$refs.modal.close()
      this.busy = true
      this.error = ''
      try {
        if (this.mode === 'revoke') {
          const metadata = await api('/api/settings/keys/' + this.target.id, 'DELETE')
          this.keys = this.keys.map(k => k.id === metadata.id ? metadata : k)
          this.$refs.modal.close()
          toast(tr('Key revoked', 'Schlüssel widerrufen', 'Clé révoquée', 'Chiave revocata'))
        } else {
          const path = this.target ? '/api/settings/keys/' + this.target.id + '/rotate' : '/api/settings/keys'
          const payload = this.target ? { prefix:this.target.prefix } : {
            name:this.name.trim(), scope:this.scope,
            can_issue:this.scope === 'invoices' && this.canIssue,
            can_manage:this.scope === 'invoices' && this.canManage,
          }
          if (!this.target && (this.scope === 'assistant' || this.selecting)) payload.permissions = this.permissions
          if (this.scope === 'workspace' && !this.target) payload.full_access = this.fullAccess
          if (this.duration) payload.expires_in_days = this.duration
          if (this.supportsLimit && this.maxAmount !== '') {
            payload.max_amount = String(this.maxAmount)
            payload.limit_currency = this.currency
          }
          const result = await api(path, 'POST', payload)
          if (!this.$refs.modal.open) return
          if (this.target) this.keys = this.keys.map(k => k.id === result.key.id ? result.key : k)
          else this.keys.unshift(result.key)
          this.secret = result.secret
          this.$nextTick(() => this.$refs.token.focus())
        }
      } catch (error) {
        this.error = error.message
      } finally {
        this.busy = false
      }
    },
    async copy(value) {
      try {
        await navigator.clipboard.writeText(value)
        if (this.secret) this.copied = true
        else toast(this.copiedLabel)
      } catch {
        const message = tr('Select and copy the text manually.', 'Text markieren und manuell kopieren.',
          'Sélectionnez et copiez le texte manuellement.', 'Seleziona e copia il testo manualmente.')
        if (this.secret) {
          this.error = message
          this.$refs.token.select()
        } else toast(message, 'error')
      }
    },
  }
}
