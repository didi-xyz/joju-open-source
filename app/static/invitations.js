/* Invitation secrets exist only in memory. Never put them in request paths,
   storage, analytics or DOM attributes on the acceptance page. */
(() => {
  const token = location.hash.slice(1)
  if (location.pathname === '/invite' && location.hash)
    history.replaceState(null, '', location.pathname + location.search)

  const bookkeeper = () => ({role: 'viewer', permissions: []})
  const grant = row => ({role: row.role, permissions: row.role === 'editor' ? row.permissions : []})
  window.invitationManager = () => ({
    email: '', recipient: '', members: JSON.parse(document.getElementById('members').textContent),
    link: '', delivery: '', error: '', busy: false, copied: false,
    invite: bookkeeper(), draft: bookkeeper(), editError: '',
    adminWarning: tr('Their API keys and unused invitations in this company will also be revoked.',
      'Auch die API-Schlüssel und offenen Einladungen dieser Person in der Firma werden widerrufen.',
      'Ses clés API et ses invitations en attente dans cette entreprise seront aussi révoquées.',
      'Anche le sue chiavi API e gli inviti in sospeso in questa azienda verranno revocati.'),
    valid(row) {
      return row.role !== 'editor' || row.permissions.length > 0
    },
    showDelivery(result, email) {
      this.recipient = email.trim().toLowerCase()
      this.delivery = result.delivery
      this.link = result.link ? new URL(result.link, location.origin).href : ''
      this.copied = false
      this.$nextTick(() => this.$refs.delivery.scrollIntoView({block: 'nearest'}))
    },
    async send() {
      if (this.busy || !this.valid(this.invite)) return
      this.busy = true
      this.error = ''
      try {
        const result = await api('/settings/access', 'POST', {email: this.email, ...grant(this.invite)})
        this.members = result.members
        this.showDelivery(result, this.email)
        this.email = ''
        this.invite = bookkeeper()
      } catch (error) {
        this.error = error.message
      } finally {
        this.busy = false
        this.$nextTick(() => refreshIcons())
      }
    },
    edit(row) {
      this.draft = {...row, previous: row.role, permissions: [...row.permissions]}
      this.editError = ''
      this.$nextTick(() => this.$refs.dialog.showModal())
    },
    async update() {
      if (this.busy || !this.valid(this.draft)) return
      this.busy = true
      this.editError = ''
      try {
        const result = await api('/settings/access/' + this.draft.id + '/update', 'POST', grant(this.draft))
        this.members = result.members
        this.busy = false
        await this.$nextTick()
        this.$refs.dialog.close()
        if (result.delivery) this.showDelivery(result, this.draft.email)
        else {
          if (this.recipient === this.draft.email) this.link = this.delivery = ''
          toast(tr('Access updated', 'Zugriff geändert', 'Accès modifié', 'Accesso aggiornato'))
        }
      } catch (error) {
        this.editError = error.message
      } finally {
        this.busy = false
      }
    },
    async copy() {
      try {
        await navigator.clipboard.writeText(this.link)
        this.copied = true
      } catch {
        this.$refs.link.select()
      }
    },
    async revoke(row) {
      const question = tr('Revoke access for ', 'Zugriff entziehen für ',
        'Révoquer l’accès de ', 'Revocare l’accesso a ')
      const warning = row.state === 'active' && row.role === 'owner' ? '\n\n' + this.adminWarning : ''
      if (this.busy || !confirm(question + row.email + '?' + warning)) return
      this.busy = true
      this.error = ''
      try {
        const result = await api('/settings/access/' + row.id + '/revoke', 'POST', {})
        this.members = result.members
        if (this.recipient === row.email) this.link = this.delivery = ''
        toast(tr('Access revoked', 'Zugriff entzogen', 'Accès révoqué', 'Accesso revocato'))
      } catch (error) {
        toast(error.message, 'error')
      } finally {
        this.busy = false
      }
    },
  })

  window.invitationAcceptance = () => ({
    mode: '', email: '', company: '', role: '', access: '', name: '', password: '', error: '', busy: false,
    async init() {
      try {
        const result = await api('/invite/check', 'POST', {token})
        this.company = result.company
        this.role = result.role
        this.access = result.access
        this.email = result.email
        this.mode = result.mode
      } catch (error) {
        this.error = error.message
        this.mode = 'unavailable'
      }
    },
    async accept(form) {
      if (this.busy) return
      this.error = ''
      this.busy = true
      try {
        const result = await api('/invite/accept', 'POST', {token, name: this.name, password: this.password,
          accept_terms: new FormData(form).get('accept_terms')})
        location.replace(result.url)
      } catch (error) {
        this.error = error.message
        if (error.status === 410) this.mode = 'unavailable'
        this.busy = false
      } finally {
        this.password = ''
      }
    },
    async signOut() {
      if (this.busy) return
      this.busy = true
      try {
        const response = await fetch('/logout', {
          method: 'POST', headers: {'X-CSRFToken': csrf}, redirect: 'manual',
        })
        if (response.type !== 'opaqueredirect') throw new Error()
        // Continue in the newly anonymous session with a fresh CSRF token.
        history.replaceState(null, '', location.pathname + location.search + '#' + token)
        location.reload()
      } catch {
        this.error = tr('Please sign out and reopen the invitation.', 'Bitte abmelden und die Einladung erneut öffnen.',
          'Déconnectez-vous et rouvrez l’invitation.', 'Esci e riapri l’invito.')
        this.busy = false
      }
    },
  })
})()
