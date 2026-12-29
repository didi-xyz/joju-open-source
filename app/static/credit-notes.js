/* A credit changes revenue. A refund records an external payout separately. */
function invoiceCredits() {
  'use strict';
  const decimal = value => value.trim().replace(',', '.');
  return {
    ledger: null,
    get creditUrl() { return '/api/invoices/' + this.record.id + '/credit-notes'; },
    get canCredit() {
      const totals = this.record.totals;
      return !this.record.revision_id &&
        this.minor(totals.invoice_total || totals.total, 3) > this.minor(totals.credited || 0, 3);
    },
    async loadCredits() {
      this.ledger = await api(this.creditUrl);
      if (this.ledger.version !== this.record.version) await this.refresh();
      this.$nextTick(() => refreshIcons());
    },
    init() {
      if (this.issued && this.record.totals.credited) {
        this.loadCredits().catch(error => { this.error = error.message; });
      }
    },
    beginCredit() {
      return this.run(async () => {
        await this.loadCredits();
        if (!this.ledger.available.length) return;
        this.openDialog('credit', {
          version: this.ledger.version, date: this.today, reason: '', mode: 'full',
          lines: this.ledger.available.map(line => ({...line, value: ''})),
          preview: null, save: () => this.reviewCredit(),
        });
      });
    },
    reviewCredit() {
      return this.run(async () => {
        const form = this.form;
        if (!form.preview) {
          const body = {version: form.version, date: form.date, reason: form.reason.trim()};
          if (form.mode === 'partial') {
            body.lines = form.lines.filter(line => line.value.trim()).map(line =>
              ({position: line.position, amount: decimal(line.value)}));
            if (!body.lines.length) throw new Error(tr(
              'Enter a credit amount for at least one item.', 'Gib für mindestens eine Position einen Betrag ein.',
              'Saisissez un montant pour au moins une ligne.', 'Inserisci un importo per almeno una voce.'));
          }
          form.preview = await api(this.creditUrl + '/preview', 'POST', body);
          form.request = body;
          this.$nextTick(() => this.$refs.dialog.scrollTo(0, 0));
          return;
        }
        await api(this.creditUrl, 'POST', form.request);
        this.closeDialog();
        toast(tr('Credit note issued', 'Gutschrift erstellt', 'Avoir émis', 'Nota di credito emessa'));
        await this.loadCredits();
      });
    },
    beginRefund() {
      this.openDialog('refund', {
        version: this.record.version, date: this.today, amount: this.record.totals.refundable,
        method: 'Bank transfer', reference: '', save: () => this.saveRefund(),
      });
    },
    saveRefund() {
      return this.run(async () => {
        const {version, date, amount, method, reference} = this.form;
        await api('/api/invoices/' + this.record.id + '/refunds', 'POST',
          {version, date, amount: decimal(amount), method, reference: reference.trim()});
        this.closeDialog();
        toast(tr('Refund recorded', 'Rückzahlung erfasst', 'Remboursement enregistré', 'Rimborso registrato'));
        await this.loadCredits();
      });
    },
  };
}
