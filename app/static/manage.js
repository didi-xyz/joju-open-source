/* Alpine controllers for the business workspace. Keep money as decimal strings. */
(() => {
  'use strict';

  function minor(value, places) {
    const [whole, fraction = ''] = String(value || '0').split('.');
    return BigInt(whole + fraction.padEnd(places, '0').slice(0, places));
  }

  function decimal(value, places) {
    const digits = value.toString().padStart(places + 1, '0');
    return places ? digits.slice(0, -places) + '.' + digits.slice(-places) : digits;
  }

  function totalsByCurrency(invoices, currency) {
    const result = new Map();
    const active = currency => {
      if (!result.has(currency)) {
        const precision = new Intl.NumberFormat('en', {style: 'currency', currency})
          .resolvedOptions().maximumFractionDigits;
        result.set(currency, {precision, outstanding: 0n, overdue: 0n, paid: 0n});
      }
      return result.get(currency);
    };
    if (!invoices.length) active(currency);
    for (const invoice of invoices) {
      const total = active(invoice.currency);
      if (['draft', 'cancelled'].includes(invoice.status)) continue;
      const balance = minor(invoice.totals.balance, total.precision);
      total.outstanding += balance;
      total.paid += minor(invoice.totals.paid, total.precision);
      if (invoice.is_overdue) total.overdue += balance;
    }
    return Object.fromEntries(Array.from(result, ([code, total]) => [code, {
      outstanding: decimal(total.outstanding, total.precision),
      overdue: decimal(total.overdue, total.precision),
      paid: decimal(total.paid, total.precision),
    }]));
  }

  function today() {
    return new Intl.DateTimeFormat('sv-SE', {timeZone:'Europe/Zurich'}).format(new Date());
  }

  const methods = () => ({
    'Bank transfer': tr('Bank transfer', 'Überweisung'),
    'Cash': tr('Cash', 'Barzahlung'),
    'Card': tr('Card', 'Karte'),
    'Other': tr('Other', 'Sonstige'),
  });

  const statuses = () => ({
    draft: tr('Draft', 'Entwurf'), issued: tr('Issued', 'Ausgestellt'),
    sent: tr('Sent', 'Gesendet'), viewed: tr('Viewed', 'Angesehen'),
    partial: tr('Partially paid', 'Teilbezahlt'), paid: tr('Paid', 'Bezahlt'),
    overdue: tr('Overdue', 'Überfällig'), cancelled: tr('Cancelled', 'Storniert'),
  });

  const quoteStages = () => ({
    awaiting: tr('Awaiting reply', 'Antwort offen', 'En attente de réponse', 'In attesa di risposta'),
    accepted: tr('Accepted', 'Angenommen', 'Accepté', 'Accettato'),
    declined: tr('Declined', 'Abgelehnt', 'Refusé', 'Rifiutato'),
    expired: tr('Expired', 'Abgelaufen', 'Expiré', 'Scaduto'),
    invoice_draft: tr('Invoice draft', 'Rechnungsentwurf', 'Facture en brouillon', 'Bozza di fattura'),
    invoiced: tr('Invoiced', 'Verrechnet', 'Facturé', 'Fatturato'),
  });

  const listing = {
    rows: [], payments: [], rates: [], summary: {}, featuredCurrency: '',
    documents: [], quotes: [], filing: 'active', customerKind: 'invoice',
    statementCurrency: '', statementScope: 'all',
    get openItems() {
      return this.documents.filter(row => row.state === 'issued' && row.filing !== 'trash' &&
        minor(row.totals.balance, 4) > 0n);
    },
    get statementCurrencies() {
      return [...new Set(this.openItems.map(row => row.currency))];
    },
    get statementItems() {
      return this.openItems.filter(row => row.currency === this.statementCurrency &&
        (this.statementScope === 'all' || row.is_overdue));
    },
    get statementBalance() {
      return decimal(this.statementItems.reduce((sum, row) => sum + minor(row.totals.balance, 4), 0n), 4);
    },
    openStatement() {
      this.statementCurrency = this.statementCurrencies.includes(this.featuredCurrency)
        ? this.featuredCurrency : this.statementCurrencies[0];
      this.statementScope = this.status === 'overdue' && this.statementCurrency === this.featuredCurrency ? 'overdue' : 'all';
      this.$nextTick(() => this.$refs.statement.showModal());
    },
    showCustomerList(kind, status = '') {
      this.customerKind = kind;
      this.clearFilters();
      this.rows = kind === 'quote' ? this.quotes : this.documents;
      this.status = status;
      this.currency = status ? this.featuredCurrency : '';
      this.sort = ['outstanding','overdue'].includes(status) ? 'due_date:asc' : '';
      const url = new URL(location.href);
      url.hash = kind === 'quote' ? 'quotes' : 'invoices';
      history.replaceState(history.state, '', url);
      this.$nextTick(() => refreshIcons());
    },
    search: '', status: '', currency: '', sort: '', current: 1, limit: 12,
    get currencies() { return Object.keys(this.summary); },
    matchesStatus(row) {
      if (!this.status) return true;
      if (row.kind === 'quote' && Object.hasOwn(this.quoteStages, this.status))
        return row.quote_stage === this.status;
      if (this.status === 'overdue') return row.is_overdue;
      if (['paid', 'partial', 'open'].includes(this.status)) return row.payment_state === this.status;
      if (this.status === 'issued') return row.state === 'issued';
      if (['sent', 'viewed'].includes(this.status))
        return row.state === 'issued' && row.delivery_status === this.status;
      if (this.status === 'outstanding' || this.status === 'received') {
        const value = this.status === 'outstanding' ? 'balance' : 'paid';
        return row.state === 'issued' && minor(row.totals[value], 4) > 0n;
      }
      return row.status === this.status;
    },
    metricURL(key) {
      const status = key === 'paid' ? 'received' : key;
      return '/invoices?' + new URLSearchParams({filing:'all', status, currency:this.featuredCurrency});
    },
    get companyTaxes() { return itemTaxes.copy(this.rates.filter(rate => rate.is_default)); },
    get companyTax() { return itemTaxes.total(this.companyTaxes); },
    sharingId: null,
    shareRow(row) {
      return this.run(async () => {
        this.sharingId = row.id;
        try {
          const doc = await api('/api/invoices/' + row.id);
          if (doc.state === 'cancelled' || doc.filing === 'trash') return this.refresh();
          if (this.canEmail(doc)) return await this.reviewEmail(doc);
          const mail = documentMail();
          if ((this.config.mail && doc.state === 'draft') || !await shareDocumentFile(doc, null, mail)) {
            this.openDialog('mail', {email: doc.customer?.email || '', document: doc, mail});
          }
        } finally {
          this.sharingId = null;
        }
      });
    },
    get filtered() {
      const term = this.search.trim().toLocaleLowerCase();
      const filtered = this.rows.filter(row => {
        if (!this.matchesStatus(row)) return false;
        if (this.currency && row.currency !== this.currency) return false;
        if (!term) return true;
        return [row.name, row.customer?.name, row.customer_name, row.number, row.contact,
          row.email, row.description, row.reference, row.payment_reference?.value, row.payment_reference?.display,
          row.city, row.phone, row.method, row.external_id, row.sku]
          .some(value => value && value.toLocaleLowerCase().includes(term));
      });
      const [field, order] = this.sort.split(':');
      if (field) {
        const collator = new Intl.Collator(document.documentElement.lang, {numeric: true, sensitivity: 'base'});
        const get = row => {
          if (field === 'customer') return row.customer?.name || row.customer_name || '';
          if (field === 'balance' || field === 'total') return minor(row.totals[field], 4);
          if (field === 'price' || field === 'amount') return minor(row[field], 4);
          return row[field] || '';
        };
        filtered.sort((a, b) => {
          const x = get(a), y = get(b);
          const diff = typeof x === 'bigint' ? (x > y ? 1 : x < y ? -1 : 0) : collator.compare(x, y);
          return (diff || (a.id - b.id)) * (order === 'desc' ? -1 : 1);
        });
      }
      return filtered;
    },
    get pageCount() { return Math.max(1, Math.ceil(this.filtered.length / this.limit)); },
    get pageRows() { return this.filtered.slice((this.current - 1) * this.limit, this.current * this.limit); },
    get overdueRows() { return this.rows.filter(row => row.is_overdue).sort((a, b) => a.due_date.localeCompare(b.due_date)); },
    clearFilters() { this.search = this.status = this.currency = ''; this.current = 1; },
    visibleDocuments() {
      return this.config.area === 'customer' || this.filing === 'all' ? this.documents
        : this.documents.filter(row => row.filing === this.filing);
    },
    rememberInvoiceFilters() {
      // Only whitelisted filters belong in a link. Search terms can contain personal details.
      const url = new URL(location.href);
      for (const [key, value] of Object.entries({filing: this.filing === 'active' ? '' : this.filing,
        status: this.status, currency: this.currency, sort: this.sort})) {
        if (value) url.searchParams.set(key, value);
        else url.searchParams.delete(key);
      }
      history.replaceState(history.state, '', url);
    },
    openFolder(value) {
      this.filing = value;
      this.clearFilters();
      this.rows = this.visibleDocuments();
      this.rememberInvoiceFilters();
      this.$nextTick(refreshIcons);
    },
    jump(page) {
      this.current = Math.max(1, Math.min(page, this.pageCount));
      this.$nextTick(() => { refreshIcons(); this.$refs.list.scrollIntoView({block: 'start'}); });
    },
    setInvoices(rows) {
      this.documents = rows.sort((a, b) => b.updated_at.localeCompare(a.updated_at));
      this.rows = this.visibleDocuments();
      // Filing changes visibility only. Totals must agree with the accounting records.
      this.summary = totalsByCurrency(rows, this.config.currency);
      const chosen = this.currency || this.featuredCurrency || this.config.currency;
      this.featuredCurrency = this.currencies.includes(chosen) ? chosen : this.currencies[0];
    },
    async refresh() {
      const {area, id, kind} = this.config;
      switch (area) {
        case 'dashboard':
        case 'invoices':
          this.setInvoices(await api('/api/invoices?kind=' + kind + '&filing=all&view=compact'));
          break;
        case 'customer': {
          const [record, rows, quotes, payments] = await Promise.all([
            api('/api/customers/' + id),
            this.config.invoices ? api('/api/invoices?kind=invoice&filing=all&view=compact&customer_id=' + id) : [],
            this.config.quotes ? api('/api/invoices?kind=quote&filing=all&view=compact&customer_id=' + id) : [],
            this.config.payments ? api('/api/payments?customer_id=' + id) : [],
          ]);
          this.record = record;
          this.setInvoices(rows);
          this.quotes = quotes;
          if (this.config.quotes && (!this.config.invoices || location.hash === '#quotes' ||
              (!location.hash && !rows.length && quotes.length))) {
            this.customerKind = 'quote';
            this.rows = quotes;
          }
          this.payments = payments;
          break;
        }
        case 'detail':
          this.record = await api('/api/invoices/' + id);
          await this.loadPreview();
          break;
        case 'settings': {
          const [profile, rates] = await Promise.all([api('/api/profile'), api('/api/tax-rates')]);
          this.setProfile(profile);
          this.rates = rates;
          break;
        }
        case 'setup':
          this.record = await api('/api/profile');
          break;
        case 'products':
        case 'customers':
          [this.rates, this.rows] = await Promise.all([
            area === 'products' ? api('/api/tax-rates') : [],
            api('/api/' + area + (this.filing === 'archived' ? '?filing=archived' : '')),
          ]);
          break;
        default:
          this.rows = await api('/api/' + area);
      }
    },
  };

  const actions = {
    busy: false, loading: true, error: '', dialogError: '', dialog: '', form: {}, record: null,
    async run(task) {
      if (this.busy) return;
      this.error = this.dialogError = '';
      this.busy = true;
      try {
        await task();
      } catch (error) {
        if (this.dialog) this.dialogError = error.message;
        else {
          this.error = error.message;
          this.$nextTick(() => this.$refs.error.scrollIntoView({block: 'nearest'}));
        }
      } finally {
        this.busy = false;
        this.$nextTick(() => refreshIcons());
      }
    },
    canEmail(doc) {
      return !!(this.config.mail && doc?.state === 'issued' && doc.filing === 'active');
    },
    composeEmail(reminder = null) {
      return this.run(() => this.reviewEmail(this.record, reminder));
    },
    async reviewEmail(doc, reminder = null) {
      const id = reminder?.id;
      const data = await api('/api/invoices/' + doc.id + '/delivery' + (id ? '?reminder_id=' + id : ''));
      if (data.version !== doc.version) {
        throw new Error(tr('The document changed. Reload before sending.', 'Das Dokument hat sich geändert. Lade es vor dem Versand neu.',
          'Le document a changé. Rechargez-le avant l’envoi.', 'Il documento è cambiato. Ricaricalo prima di inviarlo.'));
      }
      this.openDialog('send-email', {...data, document: doc, reminder, savedRecipient: data.recipient, cc:'', bcc:'',
        previous: data.history.find(entry => entry.reminder_id === (id || null)),
        link: doc.quote_stage === 'awaiting' && doc.kind === 'quote', submitted: false, request_id: crypto.randomUUID()});
    },
    switchSharing(mode) {
      const dialog = this.$refs.dialog;
      if (mode === 'mail') this.form.email = this.form.recipient.split(/[,;]/)[0].trim();
      this.dialog = mode;
      this.dialogError = '';
      this.$nextTick(() => {
        dialog.scrollTop = 0;
        this.focusSharing(dialog);
        refreshIcons();
      });
    },
    focusSharing(dialog) {
      const needsAddress = this.dialog === 'send-email' && !this.form.recipient.trim();
      dialog.querySelector(needsAddress ? 'input[name=recipient]' : 'header button')?.focus({preventScroll:true});
    },
    addresses(value) {
      return value.split(/[,;]/).map(address => address.trim()).filter(Boolean);
    },
    removeAddress(field, index) {
      const entries = this.addresses(this.form[field]);
      entries.splice(index, 1);
      this.form[field] = entries.join(', ');
      this.form.edited = true;
    },
    hasCopies() {
      return Boolean(this.form.cc || this.form.bcc || /[,;]/.test(this.form.recipient));
    },
    checkSigningLink(event) {
      const input = event.target;
      if (input.value.includes(';')) {
        input.value = input.value.replaceAll(';', ',');
        this.form[input.name] = input.value;
      }
      if (this.form.document.kind === 'quote' && (this.hasCopies() || input.name !== 'recipient' || input.value.includes(','))) {
        this.form.link = false;
      }
    },
    mailTime(value) {
      const date = new Date(value);
      const timeZone = 'Europe/Zurich';
      const day = new Intl.DateTimeFormat('sv-SE', {timeZone}).format(date);
      const time = date.toLocaleTimeString('de-CH', {timeZone, hour:'2-digit', minute:'2-digit'});
      return formatDate(day) + ' · ' + time + ' · Zürich';
    },
    deliverEmail() {
      if (this.dialog !== 'send-email' || this.form.submitted || !this.form.recipient.trim()) return;
      this.run(async () => {
        const {document: doc, sender, recipient, version, reminder, link, subject, body, request_id, cc, bcc} = this.form;
        const addresses = value => this.addresses(value);
        const [primary, ...additional_to] = addresses(recipient);
        const all = [primary, ...additional_to, ...addresses(cc), ...addresses(bcc)];
        if (all.length > 11) throw new Error(tr('Choose up to 11 recipients.', 'Wähle höchstens 11 Empfänger.',
          'Choisissez 11 destinataires au maximum.', 'Scegli al massimo 11 destinatari.'));
        if (new Set(all.map(addr => addr.toLowerCase())).size !== all.length) {
          throw new Error(tr('Enter each address only once.', 'Gib jede Adresse nur einmal ein.',
            'Saisissez chaque adresse une seule fois.', 'Inserisci ogni indirizzo una sola volta.'));
        }
        const result = await api('/api/invoices/' + doc.id + '/delivery', 'POST',
          {version, reminder_id:reminder?.id, link, subject, body, request_id, additional_to, cc:addresses(cc), bcc:addresses(bcc),
           sender, recipient:primary, expected_sender:this.form.senders[0], last_delivery_id:this.form.last_delivery_id});
        this.form.submitted = true;
        if (result.status === 'accepted') {
          if (this.config.area === 'detail') {
            history.replaceState({...history.state, acceptedMail:result.id}, '');
            return location.reload();
          }
          this.closeDialog();
          const label = result.sent_copy === 'unconfirmed'
            ? tr('Email sent. Check your Sent folder.', 'E-Mail gesendet. Prüfe den Ordner «Gesendet».',
              'E-mail envoyé. Vérifiez les messages envoyés.', 'E-mail inviata. Verifica la posta inviata.')
            : tr('Email sent','E-Mail gesendet','E-mail envoyé','E-mail inviata');
          toast(label + ' · ' + this.mailTime(result.at));
          await this.refresh();
          return;
        }
        if (result.status === 'partial') {
          this.dialogError = tr('Some addresses were refused. Check email history before resending.',
            'Einzelne Adressen wurden abgelehnt. Prüfe vor erneutem Versand den E-Mail-Verlauf.',
            'Certaines adresses ont été refusées. Vérifiez l’historique avant de renvoyer.',
            'Alcuni indirizzi sono stati rifiutati. Controlla la cronologia prima di reinviare.')
            + ' ' + Object.keys(result.failures).join(', ');
          return;
        }
        this.dialogError = result.status === 'failed'
          ? tr('Sending failed. Check your email settings and reopen the message.', 'Versand fehlgeschlagen. Prüfe die E-Mail-Einstellungen und öffne die Nachricht erneut.', 'Échec. Vérifiez les paramètres et rouvrez le message.', 'Invio non riuscito. Verifica le impostazioni e riapri il messaggio.')
          : tr('Unconfirmed. Check your mailbox before resending.', 'Unbestätigt. Prüfe vor erneutem Versand dein Postfach.', 'Envoi incertain. Vérifiez avant de renvoyer.', 'Invio incerto. Verifica prima di reinviare.');
      });
    },
    changeFollowUp(days=0, last=1) {
      this.run(async () => {
        await api('/api/invoices/' + this.record.id + '/followup', 'POST',
          {version:this.record.version, days:Number(days), last_level:Number(last)});
        location.reload();
      });
    },
    openDialog(name, fields = {}) {
      this.dialog = name;
      this.dialogError = '';
      this.form = {...fields};
      this.$nextTick(() => {
        const dialog = this.$refs.dialog;
        dialog.showModal();
        if (['mail', 'send-email'].includes(name)) this.focusSharing(dialog);
        else dialog.querySelector('input:not([readonly]), textarea, select')?.focus();
        refreshIcons();
      });
    },
    closeDialog() {
      this.$refs.dialog.close();
      this.dialog = '';
    },
    fileDocument(action, doc = this.form) {
      return this.run(async () => {
        const remove = action === 'delete';
        const path = '/api/invoices/' + doc.id + (remove ? '' : '/' + action);
        const result = await api(path, remove ? 'DELETE' : 'POST', {version: doc.version});
        if (this.dialog) this.closeDialog();
        if (this.config.area === 'detail' && remove) {
          return window.location.assign(doc.kind === 'quote' ? '/quotes' : '/invoices');
        }
        await this.refresh();
        this.current = Math.min(this.current, this.pageCount);
        toast({
          active: tr('Restored', 'Wiederhergestellt', 'Document restauré', 'Documento ripristinato'),
          archived: tr('Archived', 'Archiviert', 'Document archivé', 'Documento archiviato'),
          trash: tr('Moved to trash', 'Im Papierkorb', 'Placé dans la corbeille', 'Spostato nel cestino'),
          deleted: tr('Draft deleted', 'Entwurf gelöscht', 'Brouillon supprimé', 'Bozza eliminata'),
        }[result.filing]);
      });
    },
    async duplicate(id, convert = false) {
      return this.run(async () => {
        const draft = await api('/api/invoices/' + id + '/duplicate', 'POST', convert ? {kind: 'invoice'} : {});
        window.location.assign(this.url(draft));
      });
    },
    openCatalog(folder) {
      if (this.filing === folder) return;
      return this.run(async () => {
        const rows = await api('/api/' + this.config.area + '?filing=' + folder);
        this.filing = folder;
        this.clearFilters();
        this.rows = rows;
        const url = new URL(location.href);
        if (folder === 'active') url.searchParams.delete('filing');
        else url.searchParams.set('filing', folder);
        history.replaceState(history.state, '', url);
        const link = document.querySelector('[data-customer-export]');
        if (link) {
          const download = new URL(link.href);
          download.searchParams.set('filing', folder);
          link.href = download.href;
        }
      });
    },
    restoreRecord(row) {
      return this.run(async () => {
        const resource = this.config.area === 'products' ? 'products' : 'customers';
        await api('/api/' + resource + '/' + row.id + '/restore', 'POST', {});
        if (this.config.area === 'customer') return location.reload();
        this.rows = this.rows.filter(item => item.id !== row.id);
        this.current = Math.min(this.current, this.pageCount);
        toast(tr('Restored','Wiederhergestellt','Document restauré','Voce ripristinata'));
      });
    },
    newRecord() {
      const {currency, country, terms, area} = this.config;
      this.openDialog('edit', area === 'products'
        ? {price: '', tax: this.companyTax, taxes: this.companyTaxes, inherit_tax: true, unit: ''} : {currency, country, terms});
    },
    saveRecord(archive = false) {
      return this.run(async () => {
        const payload = {...this.form};
        const resource = this.config.area === 'products' ? 'products' : 'customers';
        if (resource === 'products' && !archive) {
          payload.price = String(payload.price).trim().replace(',', '.');
          Object.assign(payload, itemTaxes.productValues(this.form));
        }
        const url = '/api/' + resource + (payload.id ? '/' + payload.id : '');
        const saved = await api(url, archive ? 'DELETE' : payload.id ? 'PUT' : 'POST', archive ? undefined : payload);
        this.closeDialog();
        if (this.config.area === 'customer') {
          if (archive) return window.location.assign('/customers');
          this.record = saved;
        } else if (archive) {
          this.rows = this.rows.filter(row => row.id !== payload.id);
          this.current = Math.min(this.current, this.pageCount);
        } else if (payload.id) {
          this.rows = this.rows.map(row => row.id === payload.id ? saved : row);
          this.current = Math.min(this.current, this.pageCount);
        } else {
          this.rows.unshift(saved);
          this.clearFilters();
        }
        toast(archive ? tr('Moved to archive', 'Ins Archiv verschoben', 'Déplacé dans les archives', 'Spostato in archivio') : tr('Changes saved', 'Änderungen gespeichert'));
      });
    },
  };

  const detail = {
    async decideQuote(select) {
      const {id, version} = this.record;
      await this.run(async () => {
        this.record = await api('/api/invoices/' + id + '/quote-decision', 'POST', {version, decision: select.value});
        toast(tr('Response saved', 'Antwort gespeichert', 'Réponse enregistrée', 'Risposta salvata'));
      });
      select.value = this.record.quote_decision || 'awaiting';
    },
    minor, decimal,
    shareURL: '', methods: {}, today: today(),
    previewHTML: '', warning: '',
    async loadPreview() {
      const response = await api('/api/preview', 'POST', this.record);
      this.previewHTML = response.html;
      this.warning = response.warning;
    },
    watchPreview(element) {
      const observer = new ResizeObserver(entries => {
        const width = entries[0].contentRect.width;
        const page = this.record.branding.paper === 'Letter' ? 816 : 794;
        element.style.setProperty('--page-zoom', Math.min(1, width / page));
      });
      observer.observe(element);
    },
    eventName(event) {
      return ({
        from_quote: tr('Created from a quote', 'Aus Angebot erstellt', 'Créée à partir d’un devis', 'Creata da un preventivo'),
        quote_accepted: tr('Marked as accepted', 'Als angenommen markiert', 'Marqué comme accepté', 'Segnato come accettato'),
        quote_signed: tr('Signed online', 'Online unterschrieben', 'Signé en ligne', 'Firmato online'),
        quote_declined: tr('Marked as declined', 'Als abgelehnt markiert', 'Marqué comme refusé', 'Segnato come rifiutato'),
        quote_awaiting: tr('Response cleared', 'Antwort zurückgesetzt', 'Réponse effacée', 'Risposta rimossa'),
        created: tr('Draft created', 'Entwurf erstellt'), duplicated: tr('Duplicated from', 'Dupliziert von'),
        issued: tr('Issued', 'Ausgestellt'), sent: tr('Sent by email', 'Per E-Mail gesendet'),
        marked_sent: tr('Marked as sent','Als gesendet markiert','Marqué comme envoyé','Segnato come inviato'),
        email_requested: tr('Email prepared','E-Mail vorbereitet','E-mail préparé','E-mail preparata'),
        email_accepted: tr('Email sent','E-Mail gesendet','E-mail envoyé','E-mail inviata'),
        email_partial: tr('Some addresses refused','Einzelne Adressen abgelehnt','Certaines adresses refusées','Alcuni indirizzi rifiutati'),
        email_bounced: tr('Email returned','E-Mail zurückgewiesen','E-mail rejeté','Email respinta'),
        email_unknown: tr('Delivery unconfirmed','Versand unbestätigt','Envoi non confirmé','Invio non confermato'),
        email_failed: tr('Sending failed','Versand fehlgeschlagen','Échec de l’envoi','Invio non riuscito'),
        followup_scheduled: tr('Reminders scheduled','Mahnungen geplant','Rappels planifiés','Solleciti pianificati'),
        followup_stopped: tr('Reminders stopped','Mahnungen gestoppt','Rappels arrêtés','Solleciti fermati'),
        reminder_created: tr('Reminder created', 'Mahnung erstellt', 'Rappel créé', 'Sollecito creato'),
        shared: tr('Link created', 'Link erstellt'), link_revoked: tr('Link revoked', 'Link deaktiviert'),
        viewed: tr('Viewed via link', 'Über Link angesehen'), payment: tr('Payment received', 'Zahlung eingegangen'),
        payment_reversed: tr('Payment reversed', 'Zahlung storniert', 'Paiement annulé', 'Pagamento stornato'),
        credit_note_issued: tr('Credit note issued', 'Gutschrift erstellt', 'Avoir émis', 'Nota di credito emessa'),
        refund_recorded: tr('Refund recorded', 'Rückzahlung erfasst', 'Remboursement enregistré', 'Rimborso registrato'),
        cancelled: tr('Cancelled', 'Storniert'), revision_started: tr('Correction started', 'Korrektur begonnen'),
        archived: tr('Archived','Archiviert','Archivé','Archiviato'),
        restored: tr('Restored','Wiederhergestellt','Restauré','Ripristinato'),
        trashed: tr('Moved to trash','In den Papierkorb verschoben','Placé dans la corbeille','Spostato nel cestino'),
        correction_discarded: tr('Correction discarded','Korrektur verworfen','Correction supprimée','Correzione eliminata'),
        revision: tr('Correction of', 'Korrektur von'), attachment_added: tr('File attached', 'Datei angehängt'),
        attachment_removed: tr('File removed', 'Datei entfernt'),
        attachment_appended: tr('Added to PDF', 'Zum PDF hinzugefügt', 'Ajout au PDF', 'Aggiunto al PDF'),
        attachment_separate: tr('Separate email attachment', 'Separater E-Mail-Anhang', 'Pièce jointe séparée', 'Allegato e-mail separato'),
      })[event] || event.replaceAll('_', ' ');
    },
    get issued() { return this.record && this.record.filing !== 'trash' && this.record.state === 'issued'; },
    get hasPaid() { return minor(this.record?.totals?.paid, 4) > 0n; },
    get showPayment() { return this.issued && this.record.kind === 'invoice' && minor(this.record.totals.balance, 4) > 0n; },
    beginAction(action) {
      switch (action) {
        case 'mark-sent': return this.openDialog(action, {version: this.record.version});
        case 'payments': return this.openDialog(action, {version: this.record.version, amount: this.record.totals.balance, date: today(), method: 'Bank transfer', reference: ''});
        default: this.openDialog(action, {reason: ''});
      }
    },
    saveAction() {
      return this.run(async () => {
        const op = this.dialog;
        const correction = op === 'correct-payment';
        const path = correction ? 'payments/' + this.form.payment.id + '/correct' : op;
        const body = correction ? {version: this.form.version, reason: this.form.reason.trim()} : {...this.form};
        if (op === 'payments') body.amount = String(body.amount).replace(',', '.').trim();
        const response = await api('/api/invoices/' + this.record.id + '/' + path, 'POST', body);
        if (op === 'revise') return window.location.assign('/invoices/' + response.id + '/edit');
        this.record = response;
        this.closeDialog();
        toast({
          payments: tr('Payment recorded', 'Zahlung erfasst'),
          'correct-payment': tr('Entry reversed', 'Buchung storniert', 'Écriture contrepassée', 'Registrazione stornata'),
          'mark-sent': tr('Marked as sent','Als gesendet markiert','Marqué comme envoyé','Segnato come inviato'),
          cancel: tr('Document cancelled', 'Dokument storniert'),
        }[op]);
        if (op !== 'mark-sent') await this.loadPreview();
      });
    },
    share(revoke = false) {
      return this.run(async () => {
        const response = await api('/api/invoices/' + this.record.id + '/share', revoke ? 'DELETE' : 'POST');
        this.shareURL = revoke ? '' : response.url;
        this.record.active_link = !revoke;
        if (revoke) {
          this.closeDialog();
          toast(tr('Link revoked', 'Link deaktiviert'));
        } else this.dialog = 'share';
        this.record = await api('/api/invoices/' + this.record.id);
      });
    },
    async copyLink() {
      try {
        await navigator.clipboard.writeText(this.shareURL);
        this.closeDialog();
        toast(tr('Link copied', 'Link kopiert'));
      } catch {
        this.$refs.publicLink.select();
        this.dialogError = tr('Copy the selected link manually.', 'Kopiere den markierten Link manuell.');
      }
    },
  };

  const settings = {
    tab: 'business', rate: {name: '', rate: ''}, changed: false, initialNumbers: {},
    saveSetup(next) {
      return this.run(async () => {
        const fields = ['name', 'address', 'postal_code', 'city', 'currency', 'iban'];
        const data = Object.fromEntries(fields.map(key => [key, this.record[key]]));
        if (this.record.country === 'CH') data.branding = {swiss_qr: this.record.branding.swiss_qr};
        await api('/api/profile', 'PUT', {...data, check_invoice_setup: true});
        this.changed = false;
        location.assign(next === 'invoice' ? '/invoices/new' : '/dashboard');
      });
    },
    setProfile(profile) {
      this.initialNumbers = {next_number: profile.next_number, quote_next_number: profile.quote_next_number};
      this.record = profile;
    },
    exampleNumber(prefix, next) {
      return next > 0 ? prefix + String(Number(next)).padStart(4, '0') : '–';
    },
    revealField(event) {
      const field = event.target;
      const panel = field.closest('[data-tab]');
      if (!panel) return;
      const extra = field.closest('details');
      if (extra) extra.open = true;
      if (this.tab !== panel.dataset.tab) {
        event.preventDefault();
        window.location.hash = this.tab = panel.dataset.tab;
        this.$nextTick(() => field.reportValidity());
      }
    },
    uploadLogo(input) {
      const file = input.files[0];
      if (!file) return;
      return this.run(async () => {
        const form = new FormData();
        form.append('file', file);
        input.value = '';
        this.record.logo = (await api('/api/logo', 'POST', form)).url;
        this.changed = true;
      });
    },
    saveProfile() {
      return this.run(async () => {
        const data = {...this.record};
        // Another user may have created a draft since opening this page.
        // Only submit an explicit change to a document sequence.
        for (const [key, original] of Object.entries(this.initialNumbers))
          if (Number(data[key]) === original) delete data[key];
        const saved = await api('/api/profile', 'PUT', data);
        this.changed = false;
        this.setProfile(saved);
        // The server renders the Payroll links only for Swiss businesses.
        const payrollChanged = (saved.country === 'CH') !== (this.config.country === 'CH');
        if (payrollChanged || saved.language !== this.config.language || saved.name !== this.config.name ||
            saved.logo !== this.config.logo || saved.date_format !== dateFormat)
          return window.location.reload();
        toast(tr('Settings saved', 'Einstellungen gespeichert'));
      });
    },
    saveRate() {
      return this.run(async () => {
        const item = await api('/api/tax-rates', 'POST', {
          name: this.rate.name, rate: this.rate.rate.trim().replace(',', '.'),
        });
        this.rates.push(item);
        this.rate = {name: '', rate: ''};
        toast(tr('Tax rate saved', 'Steuersatz gespeichert'));
      });
    },
    chooseRate(id, checkbox) {
      return this.run(async () => {
        try {
          const defaults = this.rates.filter(rate => rate.id === id ? checkbox.checked : rate.is_default);
          this.rates = await api('/api/tax-rates', 'PUT', {default_ids: defaults.map(rate => rate.id)});
          toast(tr('Settings saved', 'Einstellungen gespeichert'));
        } finally {
          checkbox.checked = this.rates.some(rate => rate.id === id && rate.is_default);
        }
      });
    },
    removeRate(id) {
      return this.run(async () => {
        await api('/api/tax-rates/' + id, 'DELETE');
        this.rates = this.rates.filter(rate => rate.id !== id);
        toast(tr('Tax rate removed', 'Steuersatz entfernt'));
      });
    },
  };

  window.management = config => Object.defineProperties({
    get lockDialog() {
      return ['edit', 'send-email', 'credit', 'refund'].includes(this.dialog) || (this.dialog === 'mail' && this.form.edited);
    },
    ...actions, ...settings, config, statuses: {}, quoteStages: {},
    async init() {
      this.methods = methods();
      this.statuses = statuses();
      this.quoteStages = quoteStages();
      if (!config.invoices) {
        delete this.quoteStages.invoice_draft;
        delete this.quoteStages.invoiced;
      }
      if (config.area === 'detail' && document.referrer) {
        const back = document.querySelector('.mg-detail-back');
        const from = new URL(document.referrer);
        if (back && from.origin === location.origin && from.pathname === back.pathname) {
          const filters = new URLSearchParams();
          for (const key of ['status', 'filing', 'currency', 'sort']) {
            const value = from.searchParams.get(key);
            if (value && /^[a-zA-Z_:]{1,32}$/.test(value)) filters.set(key, value);
          }
          if (filters.size) {
            back.setAttribute('href', from.pathname + '?' + filters);
            back.querySelector('span').textContent = tr('Back to results', 'Zurück zur Liste', 'Retour aux résultats', 'Torna ai risultati');
          }
        }
      }
      if (config.area === 'settings') {
        const select = () => {
          const hash = window.location.hash.slice(1);
          this.tab = ['business', 'billing', 'quotes', 'branding', 'taxes'].includes(hash) ? hash : 'business';
        };
        select();
        window.addEventListener('hashchange', select);
      }
      if (['settings', 'setup'].includes(config.area)) {
        window.addEventListener('beforeunload', event => {
          if (this.changed) { event.preventDefault(); event.returnValue = ''; }
        });
      }
      if (['customers','products'].includes(config.area) && new URLSearchParams(location.search).get('filing') === 'archived')
        this.filing = 'archived';
      if (config.area === 'invoices') {
        const params = new URLSearchParams(location.search);
        const invoice = config.kind === 'invoice';
        if (['archived','trash'].includes(params.get('filing')) || (invoice && params.get('filing') === 'all'))
          this.filing = params.get('filing');
        const status = params.get('status');
        if (Object.hasOwn(this.statuses, status) || (invoice && ['outstanding','received','open'].includes(status))
            || (!invoice && Object.hasOwn(this.quoteStages, status)))
          this.status = status;
        const sort = params.get('sort');
        if (['number:asc','number:desc','customer:asc','issue_date:desc','issue_date:asc','due_date:asc',
             'total:desc','total:asc',...(invoice ? ['balance:desc'] : [])].includes(sort)) this.sort = sort;
        else if (sort === null && ['outstanding', 'overdue'].includes(this.status)) this.sort = 'due_date:asc';
      }
      for (const field of ['search', 'status', 'sort', 'currency'])
        this.$watch(field, () => { this.current = 1; this.$nextTick(() => refreshIcons()); });
      if (config.area === 'customer')
        this.$watch('featuredCurrency', code => { if (this.status) this.currency = code; });
      await this.run(() => this.refresh());
      if (config.area === 'invoices' && !this.error) {
        const currency = new URLSearchParams(location.search).get('currency');
        if (this.currencies.includes(currency)) this.currency = this.featuredCurrency = currency;
        this.$watch('currency', code => { if (code) this.featuredCurrency = code; });
        this.$watch('featuredCurrency', code => {
          // A single-currency list follows its overview. Keep "All currencies" available.
          if (this.currency && this.currency !== code) this.currency = code;
        });
        for (const field of ['status', 'currency', 'sort']) this.$watch(field, () => this.rememberInvoiceFilters());
      }
      this.loading = false;
      if (config.area === 'detail' && history.state?.acceptedMail) {
        const {acceptedMail, ...state} = history.state;
        history.replaceState(state, '');
        this.$nextTick(() => {
          const confirmation = document.querySelector('#email-history .mg-mail-accepted[data-mail-id="' + acceptedMail + '"] strong');
          if (confirmation) toast(confirmation.textContent);
        });
      }
      if (config.area === 'detail' && location.hash === '#review-email') {
        history.replaceState(history.state, '', location.pathname + location.search);
        if (this.canEmail(this.record)) await this.composeEmail();
      }
      this.$nextTick(() => refreshIcons());
    },
    url(row) { return '/invoices/' + row.id + (row.state === 'draft' && row.filing === 'active' && config.role !== 'viewer' ? '/edit' : ''); },
    badge(row) {
      return row.quote_stage && row.quote_stage !== 'awaiting' ? row.quote_stage : row.status;
    },
    badgeLabel(row) {
      if (row.totals?.credited) {
        if (Number(row.totals.refundable) > 0)
          return tr('Refund due', 'Rückzahlung offen', 'À rembourser', 'Da rimborsare');
        if (Number(row.totals.total) === 0)
          return tr('Credited', 'Gutgeschrieben', 'Créditée', 'Accreditata');
      }
      if (row.is_overdue && row.payment_state === 'partial')
        return this.statuses.overdue + ' · ' + this.statuses.partial;
      const key = this.badge(row);
      return this.quoteStages[key] || this.statuses[key];
    },
    initials(name) { return name ? name.trim().split(/\s+/).slice(0, 2).map(part => part[0]).join('').toLocaleUpperCase() : '–'; },
    hue(name) { return name ? name.charCodeAt(0) % 5 : 0; },
    terms(days) {
      if (!days) return tr('On receipt', 'Sofort');
      return days + (days === 1 ? tr(' day', ' Tag', ' jour', ' giorno') : tr(' days', ' Tage'));
    },
    unitPrice(value) {
      return config.currency + ' ' + formatNumber(value, precision(config.currency), 4);
    },
    percent(rate) { return formatNumber(rate, 0, 3) + '%'; },
    timestamp(date) {
      const local = new Date(date);
      const day = new Date(local.valueOf() - local.getTimezoneOffset() * 60000).toISOString();
      return formatDate(day) + ' · ' + local.toLocaleTimeString(locale, {hour: '2-digit', minute: '2-digit'});
    },
  }, {...Object.getOwnPropertyDescriptors(listing), ...Object.getOwnPropertyDescriptors(detail)});
})();
