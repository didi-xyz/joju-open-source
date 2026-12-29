/* Keep the statement in memory until the user cancels or confirms it. The
   server recalculates the whole batch after every change to an allocation. */
window.bankImport = () => {
  const root = '/api/bank-imports';
  let file, choices = {}, previous = {};

  function upload(source, selections, token) {
    const form = new FormData();
    form.append('file', source);
    form.append('choices', JSON.stringify(selections));
    if (token) form.append('token', token);
    return api(root + (token ? '/confirm' : '/preview'), 'POST', form);
  }

  return {
    batch: null, pastImports: null, older: false, stale: false, bankPage: 1, bankLimit: 12, bankFilter: '',
    matching: null, query: '', choiceLimit: 20,
    labels: {
      matched: tr('Matched', 'Zugeordnet', 'Rapproché', 'Abbinato'),
      partial: tr('Partially paid', 'Teilbezahlt', 'Partiellement payé', 'Pagamento parziale'),
      overpaid: tr('Overpaid', 'Überbezahlt', 'Trop-perçu', 'Eccedenza'),
      unmatched: tr('Unmatched', 'Nicht zugeordnet', 'Non rapproché', 'Non abbinato'),
      duplicate: tr('Duplicate', 'Duplikat', 'Doublon', 'Duplicato'),
      possible_duplicate: tr('Possible duplicate', 'Mögliches Duplikat', 'Doublon possible', 'Possibile duplicato'),
      before_issue: tr('Before invoice date', 'Vor Rechnungsdatum', 'Avant la date de facture', 'Prima della fattura'),
      currency_mismatch: tr('Different currency', 'Andere Währung', 'Devise différente', 'Valuta diversa'),
      reversal: tr('Reversal', 'Storno', 'Annulation', 'Storno'),
      unmatched_reversal: tr('Unmatched reversal', 'Storno ohne Zuordnung', 'Annulation non rapprochée', 'Storno non abbinato'),
      ambiguous: tr('Multiple matches', 'Mehrere Treffer', 'Plusieurs correspondances', 'Più corrispondenze'),
      paid: tr('Already paid', 'Bereits bezahlt', 'Déjà payé', 'Già pagato'),
      future: tr('Future date', 'Zukünftiges Datum', 'Date future', 'Data futura'),
      skipped: tr('Skipped', 'Übersprungen', 'Ignoré', 'Ignorato'),
    },
    get reviewing() { return !!this.batch && !this.batch.id; },
    get transactions() { return this.batch?.rows || []; },
    get selectedRows() { return this.transactions.filter(row => row.selected); },
    get selectedAmount() {
      if (!this.batch?.currency) return '';
      const places = precision(this.batch.currency);
      const amount = this.selectedRows.reduce((sum, row) => sum + this.minor(row.applied, places), 0n);
      const value = amount < 0n ? '-' + this.decimal(-amount, places) : this.decimal(amount, places);
      return formatMoney(value, this.batch.currency);
    },
    get displayed() {
      if (this.bankFilter === 'selected') return this.selectedRows;
      if (this.bankFilter === 'other') return this.transactions.filter(row => !row.selected);
      return this.transactions;
    },
    get bankPages() { return Math.max(1, Math.ceil(this.displayed.length / this.bankLimit)); },
    get bankRows() {
      const end = this.bankPage * this.bankLimit;
      return this.displayed.slice(end - this.bankLimit, end);
    },
    bankJump(page) {
      this.bankPage = page;
      this.$nextTick(() => {
        refreshIcons();
        this.$refs.bankList.scrollIntoView({block: 'start'});
      });
    },
    resetBank() {
      file = null;
      choices = {};
      previous = {};
      this.stale = false;
      this.batch = this.pastImports = this.matching = null;
      this.bankFilter = this.query = this.error = '';
      this.bankPage = 1;
    },
    closeBank() {
      this.resetBank();
      this.$nextTick(() => this.$refs.bankUpload.focus());
    },
    async openFile(input) {
      const source = input.files[0];
      input.value = '';
      if (!source) return;
      return this.run(async () => {
        if (source.size > 5 * 1024 * 1024) {
          throw new Error(tr('Choose an XML file up to 5 MB.', 'Wähle eine XML-Datei bis 5 MB.',
            'Choisissez un fichier XML de 5 Mo maximum.', 'Scegli un file XML di massimo 5 MB.'));
        }
        const preview = await upload(source, {});
        this.resetBank();
        file = source;
        this.batch = preview;
        this.focusBank();
      });
    },
    previewBank(next = choices) {
      return this.run(async () => {
        const preview = await upload(file, next);
        choices = next;
        this.batch = preview;
        this.stale = false;
        this.bankPage = Math.min(this.bankPage, this.bankPages);
        if (!this.displayed.length) this.bankFilter = '';
      });
    },
    canSelect(row) {
      return row.selected || row.status === 'skipped' ||
        (row.status === 'overpaid' && !!(row.invoice_id || row.suggested_id));
    },
    selectLabel(row) {
      const action = row.status === 'overpaid'
        ? tr('Apply balance only', 'Nur offenen Betrag buchen', 'Imputer le solde uniquement', 'Registra solo il saldo')
        : tr('Select transaction', 'Buchung auswählen', 'Sélectionner l’opération', 'Seleziona movimento');
      const amount = row.status === 'overpaid' ? row.balance : row.amount;
      return [action, row.number || row.index + 1, formatMoney(amount, row.currency)].join(' · ');
    },
    toggleEntry(row) {
      const next = {...choices};
      if (row.selected) {
        previous[row.index] = next[row.index];
        next[row.index] = false;
      } else if (row.status === 'overpaid') {
        next[row.index] = true;
      } else if (previous[row.index]) {
        next[row.index] = previous[row.index];
      } else {
        delete next[row.index];
      }
      return this.previewBank(next);
    },
    canMatch(row) {
      return !row.reversal && !['duplicate', 'future', 'unmatched_reversal'].includes(row.status);
    },
    openPicker(row) {
      this.matching = row;
      this.query = '';
      this.choiceLimit = 20;
      this.$nextTick(() => {
        this.$refs.bankPicker.showModal();
        this.$refs.bankQuery.focus();
        this.$refs.bankPicker.scrollTop = 0;
      });
    },
    get candidates() {
      if (!this.matching) return [];
      const q = this.query.trim().toLocaleLowerCase();
      // Earlier rows can settle an invoice or reopen it through a reversal.
      const open = new Map(this.batch.invoices.map(item => [item.id, item]));
      for (const row of this.transactions) {
        if (row.index >= this.matching.index) break;
        if (row.selected) open.set(row.invoice_id, {
          id: row.invoice_id, number: row.number, customer: row.customer,
          currency: row.currency, balance: row.remaining,
        });
      }
      return Array.from(open.values()).filter(item =>
        item.currency === this.matching.currency && this.minor(item.balance, 4) > 0n &&
        (!q || [item.number, item.customer].some(value => value?.toLocaleLowerCase().includes(q))));
    },
    chooseInvoice(id) {
      const index = this.matching.index;
      this.$refs.bankPicker.close();
      return this.previewBank({...choices, [index]: id});
    },
    confirmBank() {
      if (this.stale || !this.reviewing || !this.batch.token || !this.selectedRows.length) return;
      return this.run(async () => {
        let saved;
        try {
          saved = await upload(file, choices, this.batch.token);
        } catch (error) {
          // A retry after a stale preview or an ambiguous network failure must
          // first check for changes and payments that may already be recorded.
          this.stale = true;
          throw error;
        }
        this.resetBank();
        this.batch = saved;
        this.focusBank();
        toast(tr('Payments updated', 'Zahlungen aktualisiert', 'Paiements mis à jour', 'Pagamenti aggiornati'));
        this.clearFilters();
        await this.refresh();
      });
    },
    showImports() {
      return this.run(async () => {
        const history = await api(root);
        this.resetBank();
        this.pastImports = history;
        this.older = history.length === 50;
        this.focusBank();
      });
    },
    loadOlder() {
      return this.run(async () => {
        const entries = await api(root + '?before=' + this.pastImports.at(-1).id);
        this.pastImports.push(...entries);
        this.older = entries.length === 50;
      });
    },
    showImport(id) {
      return this.run(async () => {
        const saved = await api(root + '/' + id);
        this.resetBank();
        this.batch = saved;
        this.focusBank();
      });
    },
    focusBank() {
      const header = this.$refs.bankHeader;
      this.$nextTick(() => {
        header.focus({preventScroll: true});
        header.scrollIntoView({block: 'nearest'});
      });
    },
  };
};
