/* A reminder is a snapshot. Fetch the current balance and next step when the user opens the form. */
function invoiceReminders() {
  'use strict';
  return {
    reminders: [],
    init() {
      const start = () => {
        const shortcut = location.hash === '#reminder';
        if (shortcut) history.replaceState(history.state, '', location.pathname + location.search);
        const create = shortcut && this.config.role !== 'viewer' && this.showPayment && this.record.reminder_count < 3;
        if (create || this.record.reminder_count) this.loadReminders(create);
      };
      if (this.loading) this.$watch('loading', loading => { if (!loading) start(); });
      else start();
    },
    get reminderUrl() { return '/api/invoices/' + this.record.id + '/reminders'; },
    get latestReminder() { return this.reminders.at(-1); },
    get paymentSinceReminder() {
      return this.latestReminder && (this.record.totals.paid !== this.latestReminder.received ||
        this.record.totals.credited !== this.latestReminder.credited);
    },
    loadReminders(create) {
      return this.run(async () => {
        const data = await api(this.reminderUrl);
        this.reminders = data.history;
        if (data.version !== this.record.version) await this.refresh();
        if (!create) return;
        const stage = data.defaults.find(item => item.level === data.next_level);
        if (!stage) return;
        this.openDialog('reminder', {
          ...stage, fee: '', version: data.version, balance: data.balance, today: data.today,
          previousDue: this.latestReminder?.due_date || this.record.due_date,
          save: () => this.saveReminder(),
        });
      });
    },
    saveReminder() {
      return this.run(async () => {
        const {level, body, due_date, version, fee} = this.form;
        const data = await api(this.reminderUrl, 'POST', {
          level, body: body.trim(), due_date, version, fee: fee.trim().replace(',', '.') || '0',
        });
        this.reminders = data.history;
        this.closeDialog();
        toast(tr('Reminder created', 'Mahnung erstellt', 'Rappel créé', 'Sollecito creato'));
        await this.refresh();
        this.$nextTick(() => this.$root.querySelector('.mg-reminders')?.scrollIntoView({block:'nearest'}));
      });
    },
  };
}

function reminderForm(currency) {
  const places = precision(currency);
  const pattern = '\\d{1,6}' + (places ? '([.,]\\d{1,' + places + '})?' : '');
  const valid = new RegExp('^' + pattern + '$');
  return {
    pattern,
    get newBalance() {
      const fee = this.form.fee || '0';
      if (!valid.test(fee) || Number(fee.replace(',', '.')) > 999999.99) return '—';
      const sum = this.minor(this.form.balance, places) + this.minor(fee.replace(',', '.'), places);
      return formatMoney(this.decimal(sum, places), currency);
    },
  };
}
