/* All payroll figures and eligibility are verified by the server.
   An edit invalidates approval. Never put salary data in browser storage. */
function payroll(currentMonth) {
  const root = '/api/payroll';
  const config = JSON.parse(document.getElementById('payroll-config').textContent);
  const rulesCopy = rows => rows.map(row => ({...row,uid:++nextRule}));
  let nextRule = 0, timer, calculation = 0, shareRequest = 0;
  const months = Array.from({length:24}, (_, i) =>
    String(2026 + Math.floor(i / 12)) + '-' + String(i % 12 + 1).padStart(2,'0'));
  const periods = new Intl.DateTimeFormat(locale, {month:'long', year:'numeric', timeZone:'UTC'});
  const additions = ['allowances','reimbursement','supplement','vacation_rate','holiday_rate'];
  const fields = ['salary','pension','withholding','employer_pension','accident_rate','sickness_rate','employer_rate','hours','hourly_rate',...additions];
  const overrides = ['salary','hours','hourly_rate','bonus',...additions,'withholding','deduction','pension',
    'employer_pension','employer_extra','ahv_base','insured_base'];
  const downloadError = () => tr('Refresh the payslip and try again.', 'Aktualisiere die Abrechnung und versuche es erneut.',
    'Actualisez la fiche et réessayez.', 'Aggiorna la busta paga e riprova.');
  function amounts(model, keys) {
    const result = {};
    for (const key of keys) {
      const raw = String(model[key] ?? '').trim();
      if (!raw) continue;
      const rate = key.endsWith('_rate') && key !== 'hourly_rate';
      // Never interpret a grouped "5,000" salary as CHF 5.00.
      const value = /^\d{1,3}(?:['’\s]\d{3})+(?:[.,]\d+)?$/.test(raw)
        ? raw.replace(/['’\s]/g, '') : raw;
      const valid = rate
        ? /^(?:\d+|\d*[.,]\d{1,3})$/.test(value) && Number(value.replace(',','.')) <= 100
        : /^(?:\d{1,7}|\d{0,7}[.,]\d{1,2})$/.test(value);
      if (!valid) {
        throw new Error(rate
          ? tr('Enter a rate from 0 to 100 with up to three decimal places.',
            'Gib einen Prozentsatz von 0 bis 100 mit höchstens drei Nachkommastellen ein.',
            'Indiquez un taux de 0 à 100 avec trois décimales au maximum.',
            'Inserisci una percentuale da 0 a 100 con al massimo tre decimali.')
          : tr('Check the CHF amounts. Use up to seven digits and two decimal places, e.g. 5000.00.',
            'Prüfe die CHF-Beträge. Verwende bis zu sieben Stellen und zwei Nachkommastellen, z. B. 5000.00.',
            'Vérifiez les montants en CHF. Utilisez au maximum sept chiffres et deux décimales, p. ex. 5000,00.',
            'Verifica gli importi in CHF. Usa al massimo sette cifre e due decimali, ad es. 5000.00.'));
      }
      result[key] = value.replace(',','.');
    }
    return result;
  }

  function payItems(model) {
    return model.additions.map(item => {
      const label = item.label.trim();
      const amount = amounts(item,['amount']).amount;
      if (!label || !Number(amount)) throw new Error(tr(
        'Enter a name and a positive amount or remove the item.',
        'Gib einen Namen und einen positiven Betrag ein oder entferne die Position.',
        'Indiquez un nom et un montant positif ou supprimez la ligne.',
        'Inserisci un nome e un importo positivo oppure rimuovi la voce.'));
      return {kind:item.kind, label, amount};
    });
  }
  function payData(data) {
    const active = data.pay_type === 'hourly' ? ['hours','hourly_rate'] : ['salary'];
    const pay = {pay_type:data.pay_type, ...amounts(data,active), thirteenth:!!data.thirteenth};
    // Clearing a prefilled entry overrides the saved amount for this payslip.
    const extras = amounts(data,additions);
    for (const key of additions) {
      pay[key] = key.endsWith('_rate') && data.pay_type !== 'hourly' ? '0' : extras[key] || '0';
    }
    pay.additions = payItems(data);
    pay.deductions = data.deductions.map(row => {
      const key = row.kind === 'percent' ? 'custom_rate' : 'amount';
      const value = amounts({[key]:row.value},[key])[key];
      const rule = {code:row.code, kind:row.kind, value};
      if (row.code === 'custom') rule.label = row.label.trim();
      if (value === undefined || rule.label === '') {
        throw new Error(tr('Complete or remove the empty deduction.',
          'Ergänze oder entferne den leeren Abzug.', 'Complétez ou supprimez la retenue vide.',
          'Completa o rimuovi la trattenuta vuota.'));
      }
      return rule;
    });
    return pay;
  }
  function defaultsFor(data) {
    const pay = payData(data);
    // Hours worked belong to one period. Usual hours are set on the employee.
    delete pay.hours;
    return pay;
  }
  function defaultSignature(data) {
    const pay = defaultsFor(data);
    for (const key of [...additions,'salary','hourly_rate']) pay[key] = Number(pay[key] || 0);
    pay.additions.forEach(row => { row.amount = Number(row.amount); });
    return JSON.stringify({...pay,deductions:pay.deductions.map(d=>({...d,value:Number(d.value)}))});
  }
  function monthDates(month) {
    const [year, n] = month.split('-').map(Number);
    return {start:month+'-01',end:new Date(Date.UTC(year,n,0)).toISOString().slice(0,10)};
  }
  const emptySheet = () => ({...monthDates(currentMonth), pay_type:'monthly',
    salary:'', hours:'', hourly_rate:'', bonus:'', thirteenth:false,
    ...Object.fromEntries(additions.map(key=>[key,''])), note:'', deductions:[], additions:[]});

  return {
    tab:config.monthly?'month':'generator', month:months.includes(currentMonth) ? currentMonth : months.at(-1), periods:months,
    employees:[], payslips:[], historyId:null, slips:[], person:{deductions:[],additions:[]}, selected:{}, search:'', showArchived:false,
    monthLabels: Array.from({length:12}, (_,i) => new Intl.DateTimeFormat(locale,{month:'long', timeZone:'UTC'}).format(new Date(Date.UTC(2026,i,1)))),
    ruleNames:config.rules, sheet:emptySheet(), customPeriod:false, result:null, calcError:'', calculating:false,
    entries:[], review:{rows:[]}, approved:false, defaults:{}, adjust:{additions:[]}, adjustName:'',
    recipient:'', shareSupported:false, reason:'', busy:false, ready:false,
    error:'', dialogError:'', adjustError:'',
    autoLabel:tr('Automatic','Automatisch','Automatique','Automatico'),

    init() {
      this.$watch('sheet', () => this.queueCalculation());
      this.reload();
    },
    get currentEmployee() { return this.employees.find(e => e.id===this.sheet.employee_id); },
    get rateLabel() {
      try {
        const rate = amounts(this.sheet,['hourly_rate']).hourly_rate;
        return rate ? formatMoney(rate) : '–';
      } catch { return '–'; }
    },
    get changedDefaults() {
      if (!this.currentEmployee) return false;
      try {
        return defaultSignature(this.sheet) !== defaultSignature(this.currentEmployee);
      } catch { return true; }
    },
    dateLabel(data) {
      if (!data?.start || !data.end) return '';
      const month = data.start.slice(0,7);
      const full = monthDates(month);
      return data.start===full.start && data.end===full.end
        ? this.monthName(month) : formatDate(data.start) + ' – ' + formatDate(data.end);
    },
    statementLabel(slip) {
      if (slip.generated) return this.dateLabel(slip);
      return slip.month ? this.monthName(slip.month) + ' · v' + slip.revision : '';
    },
    syncPeriod() {
      const [year,month] = this.sheet.start.split('-');
      this.$nextTick(() => {
        this.$refs.genMonth.value = month;
        this.$refs.genYear.value = year;
        this.$refs.sheetPerson.value = this.sheet.employee_id;
      });
    },
    chooseMonth(month, year) {
      if (!/^[1-9]\d{3}$/.test(year) || !month) { this.syncPeriod(); return; }
      const next = monthDates(year+'-'+month);
      if (next.start !== this.sheet.start) this.selectEmployee(this.currentEmployee,next);
      else this.syncPeriod();
    },
    offsetMonth(offset) {
      const d = new Date(this.sheet.start+'T00:00:00Z');
      d.setUTCMonth(d.getUTCMonth()+offset);
      const iso = d.toISOString();
      if (/^[1-9]\d{3}-/.test(iso)) this.chooseMonth(iso.slice(5,7),iso.slice(0,4));
    },
    togglePeriod() {
      this.customPeriod = !this.customPeriod;
      if (!this.customPeriod) {
        Object.assign(this.sheet,monthDates(this.sheet.start?.slice(0,7) || this.month));
        this.syncPeriod();
      }
    },
    selectEmployee(person, preserve=null, open=true) {
      if (!person) return;
      this.result=null;
      const dates = preserve ? {start:preserve.start,end:preserve.end} : monthDates(this.month);
      if (open) this.tab='generator';
      this.historyId=person.id;
      this.sheet={...emptySheet(), ...dates, employee_id:person.id, pay_type:person.pay_type,
        salary:Number(person.salary)?person.salary:'', hourly_rate:Number(person.hourly_rate)?person.hourly_rate:'',
        hours:Number(person.hours)?person.hours:'', deductions:rulesCopy(person.deductions),
        thirteenth:!!person.thirteenth, additions:rulesCopy(person.additions),
        ...Object.fromEntries(additions.map(key=>[key,Number(person[key])?person[key]:'']))};
      if (!preserve) this.customPeriod=false;
      this.syncPeriod();
      this.$refs.extras.open = false;
    },
    resetDefaults() {
      const {bonus,note,hours,pay_type} = this.sheet;
      this.selectEmployee(this.currentEmployee,this.sheet);
      Object.assign(this.sheet,{bonus,note});
      if (pay_type==='hourly' && this.sheet.pay_type==='hourly') this.sheet.hours=hours;
    },
    addPayItem(model, kind, button) {
      if (model.additions.length >= 30) return;
      model.additions.push({kind, label:'', amount:'', uid:++nextRule});
      this.$nextTick(() => {
        refreshIcons();
        Array.from(button.closest('.pr-extras').querySelectorAll('.pr-extra-name')).at(-1)?.focus();
      });
    },
    addRule(model, code) {
      if (!code || model.deductions.length>=30) return;
      const preset = config.defaults.find(r=>r.code===code);
      model.deductions.push({code, label:'', kind:code==='pension'?'fixed':'percent',
        value:preset?.value || '',uid:++nextRule});
      this.$nextTick(() => {
        refreshIcons();
        const holder = model===this.sheet ? this.$refs.extras.parentElement : this.$refs.deductFields;
        Array.from(holder.querySelectorAll('.pr-rule')).at(-1)?.querySelector('input')?.focus();
      });
    },
    statementInput() {
      const raw = this.sheet;
      return {employee_id:raw.employee_id,version:this.currentEmployee.version,
        start:raw.start,end:raw.end,note:raw.note,...payData(raw),...amounts(raw,['bonus'])};
    },
    queueCalculation() {
      clearTimeout(timer);
      const seq = ++calculation;
      this.calcError='';
      this.calculating=false;
      if (!this.currentEmployee || this.tab!=='generator') return;
      this.calculating=true;
      timer=setTimeout(async () => {
        try {
          const data = this.statementInput();
          if (!data.start || !data.end || data.start>data.end) throw new Error(tr(
            'Check the pay period.','Prüfe den Zeitraum.','Vérifiez la période.','Verifica il periodo.'));
          if (data.pay_type==='monthly' && !data.salary) throw new Error(tr(
            'Enter the salary.','Gib den Lohn ein.','Indiquez le salaire.','Inserisci il salario.'));
          if (data.pay_type==='hourly' && (!Number(data.hours)||!Number(data.hourly_rate))) throw new Error(tr(
            'Enter the hourly rate and hours worked.','Gib Stundenlohn und Arbeitsstunden ein.',
            'Indiquez le taux horaire et les heures travaillées.','Inserisci la tariffa oraria e le ore lavorate.'));
          const answer=await api(root+'/calculate','POST',data);
          if (seq===calculation) this.result=answer;
        } catch(err) {
          if (seq===calculation) { this.result=null; this.calcError=err.message; }
        } finally {
          if (seq===calculation) this.calculating=false;
        }
      },220);
    },
    rememberPay() {
      return this.run(async () => {
        const pay=defaultsFor(this.sheet);
        const person=this.currentEmployee;
        if (!(Number(pay.pay_type==='hourly' ? pay.hourly_rate : pay.salary)>0)) {
          throw new Error(tr('Enter a salary or hourly rate.','Gib einen Monats- oder Stundenlohn ein.',
            'Indiquez un salaire ou un taux horaire.','Inserisci uno stipendio o una tariffa oraria.'));
        }
        const saved=await api(root+'/employees/'+person.id,'PUT',{
          version:person.version, ...pay,
        });
        this.employees=this.employees.map(e=>e.id===saved.id?saved:e);
        this.resetDefaults();
        toast(tr('Defaults saved','Vorgaben gespeichert','Valeurs enregistrées','Valori salvati'));
      });
    },
    recordStatement() {
      if (!this.result?.bookable || this.calculating) return;
      return this.run(async () => {
        const {start,end,version,...entry}=this.statementInput();
        await this.loadMonth(start.slice(0,7));
        if (version!==this.currentEmployee?.version) {
          this.selectEmployee(this.currentEmployee);
          throw new Error(downloadError());
        }
        await this.recalculate([entry]);
        this.show(this.$refs.reviewDialog);
      });
    },
    reuse(slip) {
      return this.run(async () => {
        const source=await api(root+'/generated/'+slip.id);
        const person=this.employees.find(e=>e.id===source.employee_id);
        this.selectEmployee(person);
        Object.assign(this.sheet,{thirteenth:false,...Object.fromEntries(additions.map(k=>[k,'']))},
          source,{deductions:rulesCopy(source.deductions), additions:rulesCopy(source.additions)});
        this.customPeriod=this.dateLabel(source)!==this.monthName(source.start.slice(0,7));
        this.$refs.extras.open=true;
        this.syncPeriod();
      });
    },
    async generate(download) {
      if (!this.result || this.calculating) return;
      const headers={'X-CSRFToken':csrf,'Content-Type':'application/json','X-UI-Language':language};
      if (workspaceId) headers['X-Joju-Workspace']=workspaceId;
      const response=await fetch(root+'/generate',{method:'POST', headers,mode:'same-origin',redirect:'error',
        cache:'no-store',body:JSON.stringify(this.statementInput())});
      if (!response.ok || !response.headers.get('Content-Type')?.startsWith('application/pdf')) {
        const data=await response.json().catch(()=>null);
        throw new Error(data?.error?errorMessage(data.error):downloadError());
      }
      const file=await response.blob();
      const slip={...this.sheet,id:Number(response.headers.get('X-Payslip-ID')),generated:true,
        name:this.currentEmployee.name,email:this.currentEmployee.email,month:this.sheet.start.slice(0,7)};
      if (!download) { this.openSharing(slip); return; }
      const a=document.createElement('a');
      a.href=URL.createObjectURL(file);
      a.download='Joju-'+slip.start+'-'+slip.end+'-'+slip.employee_id+'.pdf';
      a.click();
      setTimeout(()=>URL.revokeObjectURL(a.href),60000);
      toast(tr('PDF saved in History','PDF im Verlauf gespeichert','PDF enregistré dans l’historique','PDF salvato nello storico'));
    },
    downloadStatement() { return this.run(()=>this.generate(true)); },
    shareStatement() { return this.run(()=>this.generate(false)); },
    get currentIndex() { return months.indexOf(this.month); },
    get reportUrl() {
      const [year, month] = this.month.split('-').map(Number);
      const end = new Date(Date.UTC(year, month, 0)).toISOString().slice(0, 10);
      return this.scopedUrl('/statistics?' + new URLSearchParams({
        view:'business', currency:'CHF', start:this.month + '-01', end,
      }));
    },
    monthName(value) {
      return value ? periods.format(new Date(value + '-01T00:00:00Z')) : '';
    },
    initials(name) {
      return name.trim().split(/\s+/).slice(0,2).map(part => Array.from(part)[0]).join('').toUpperCase();
    },
    identity(employee) { return [employee.number, employee.job || employee.email].filter(Boolean).join(' · '); },
    scopedUrl(path) {
      return workspaceId ? path + (path.includes('?') ? '&' : '?') + 'workspace=' + encodeURIComponent(workspaceId) : path;
    },
    pdfUrl(slip) { return this.scopedUrl('/payroll/' + (slip.generated?'generated/':'') + slip.id + '.pdf'); },
    total(rows, field) {
      const cents = rows.reduce((sum,row) => sum + BigInt(row[field].replace('.','')), 0n);
      const digits = cents.toString().padStart(3,'0');
      return formatMoney(digits.slice(0,-2) + '.' + digits.slice(-2));
    },
    basis(line) {
      if (line.hours) return formatNumber(line.hours,0,2)+' h × '+formatMoney(line.hourly_rate);
      if (line.code==='thirteenth') return formatMoney(line.base)+' × 1/12';
      const rate = line.rate ? formatNumber(line.rate,0,3) + ' %' : '';
      return [line.base && formatMoney(line.base),rate].filter(Boolean).join(' × ');
    },
    get issued() { return this.payslips.filter(slip => !slip.voided); },
    get monthly() {
      const issued = new Map(this.issued.map(slip => [slip.employee_id,slip]));
      const active = e => !e.archived && (!e.start_date || e.start_date.slice(0,7) <= this.month)
        && (!e.end_date || e.end_date.slice(0,7) >= this.month);
      return this.employees.filter(e => active(e) || issued.has(e.id))
        .map(employee => ({employee,slip:issued.get(employee.id)}));
    },
    get pending() { return this.monthly.filter(item => !item.slip && (item.employee.pay_type!=='hourly' || Number(item.employee.hours))).map(item => item.employee).slice(0,100); },
    get directory() {
      const query = this.search.trim().toLocaleLowerCase();
      return this.employees.filter(e => (!e.archived || this.showArchived) &&
        (!query || [e.name,e.number].some(value => value.toLocaleLowerCase().includes(query))));
    },
    async run(task) {
      if (this.busy) return;
      this.busy = true;
      this.error = this.dialogError = this.adjustError = '';
      try {
        await task();
      } catch (error) {
        const level = this.$refs.adjustDialog.open ? 'adjustError'
          : this.$root.querySelector('dialog[open]') ? 'dialogError' : 'error';
        this[level] = error.message;
        this.$nextTick(() => {
          const element = level === 'error' ? this.$refs.error
            : this.$root.querySelector('dialog[open] [role=alert]:not([style*="display: none"])');
          element?.scrollIntoView({block:'center'});
        });
      } finally {
        this.busy = false;
        this.$nextTick(refreshIcons);
      }
    },
    async loadMonth(value) {
      const data = await api(root + '?month=' + value);
      this.month = value;
      this.employees = data.employees;
      this.payslips = data.payslips;
      this.ready = true;
      this.$nextTick(() => { this.$refs.month.value = value; });
    },
    reload() {
      return this.run(async () => {
        await this.loadMonth(this.month);
        if (this.tab === 'history') await this.loadHistory(this.historyId);
        else this.selectEmployee(this.currentEmployee || this.employees[0],null,false);
      });
    },
    changeMonth(value) {
      return this.run(async () => {
        try { await this.loadMonth(value); }
        finally { this.$refs.month.value = this.month; }
      });
    },
    switchTab(tab) {
      if (tab === 'history') return this.showHistory(this.historyId || this.employees[0].id);
      this.error = '';
      this.tab = tab;
      if (tab==='generator') this.queueCalculation();
    },
    async loadHistory(id) {
      try {
        this.slips = await api(root + '/employees/' + id + '/history');
        this.historyId = id;
        this.tab = 'history';
      } finally {
        this.$nextTick(() => { this.$refs.history.value = this.historyId; });
      }
    },
    showHistory(id) { return this.run(() => this.loadHistory(id)); },
    deleting:[],
    get removable() { return this.slips.filter(slip => slip.can_delete).slice(0,500); },
    openDelete(slip) {
      this.deleting = slip ? [slip] : this.removable;
      if (this.deleting.length) this.show(this.$refs.historyDelete);
    },
    deleteHistory() {
      return this.run(async () => {
        const id = this.historyId;
        const slips = this.deleting.map(({id, generated, created_at}) => ({id, generated, created_at}));
        await api(root + '/employees/' + id + '/history', 'DELETE', {slips});
        this.$refs.historyDelete.close();
        const removed = new Set(slips.filter(s => !s.generated).map(s => s.id));
        this.payslips = this.payslips.filter(s => !removed.has(s.id));
        this.slips = this.slips.filter(s => !this.deleting.includes(s));
        this.deleting = [];
        toast(tr('Deleted from history','Aus dem Verlauf gelöscht','Supprimé de l’historique','Eliminato dallo storico'));
        await this.loadHistory(id);
      });
    },
    show(dialog) {
      this.dialogError = '';
      this.$nextTick(() => {
        refreshIcons();
        dialog.showModal();
        dialog.scrollTop = 0;
      });
    },
    openEmployee(employee) {
      this.person = employee ? {...employee,deductions:rulesCopy(employee.deductions),additions:rulesCopy(employee.additions)} : {
        name:'', email:'', number:'', ahv_number:'', job:'', address:'', language, start_date:'', end_date:'', thirteenth:false,
        pay_type:'monthly', deductions:rulesCopy(config.defaults), additions:[],
        ...Object.fromEntries(fields.map(key=>[key,''])),
      };
      const dialog = this.$refs.employeeDialog;
      dialog.querySelectorAll('details').forEach(el=>el.open=false);
      this.show(dialog);
    },
    saveEmployee() {
      return this.run(async () => {
        const data = {...this.person, ...amounts(this.person,fields), ...payData(this.person)};
        const saved = this.person.id ? await api(root + '/employees/' + this.person.id,'PUT',data)
          : await api(root + '/employees','POST',data);
        this.$refs.employeeDialog.close();
        this.search = '';
        this.historyId = saved.id;
        const month = !this.person.id && saved.start_date && saved.start_date.slice(0,7) > this.month
          && months.includes(saved.start_date.slice(0,7)) ? saved.start_date.slice(0,7) : this.month;
        await this.loadMonth(month);
        if (!this.person.id) this.selectEmployee(saved);
        else if (this.sheet.employee_id===saved.id) {
          const {bonus,note,hours} = this.sheet;
          this.selectEmployee(saved,this.sheet,false);
          Object.assign(this.sheet,{bonus,note});
          if (saved.pay_type==='hourly' && !Number(saved.hours)) this.sheet.hours=hours;
        }
        toast(tr('Employee saved','Mitarbeiter gespeichert','Employé enregistré','Dipendente salvato'));
      });
    },
    archiveEmployee() {
      return this.run(async () => {
        const record = this.employees.find(e => e.id === this.person.id);
        const archived = !record.archived;
        await api(root + '/employees/' + record.id,'PUT',{version:record.version,archived});
        this.$refs.employeeDialog.close();
        this.showArchived = archived;
        this.tab = 'employees';
        await this.loadMonth(this.month);
        this.selectEmployee(this.employees[0],null,false);
      });
    },
    async recalculate(entries) {
      const result = await api(root + '/preview','POST',{month:this.month,entries});
      this.approved = false;
      this.entries = entries;
      this.review = result;
    },
    openReview(people) {
      return this.run(async () => {
        await this.recalculate(people.map(employee => ({employee_id:employee.id})));
        this.show(this.$refs.reviewDialog);
      });
    },
    exclude(row) {
      return this.run(() => this.recalculate(this.entries.filter(item => item.employee_id !== row.employee_id)));
    },
    openAdjustments(row) {
      this.defaults = this.employees.find(e => e.id === row.employee_id);
      this.adjust = {...Object.fromEntries(overrides.map(k=>[k,''])),note:'',
        pay_type:this.defaults.pay_type,thirteenth:!!this.defaults.thirteenth,
        ...this.entries.find(item => item.employee_id === row.employee_id)};
      this.adjust.additions = rulesCopy(this.adjust.additions ?? this.defaults.additions);
      this.adjustName = row.name;
      this.adjustError = '';
      this.$refs.adjustDialog.querySelector('details').open = false;
      this.show(this.$refs.adjustDialog);
    },
    applyChanges() {
      return this.run(async () => {
        const entry = {employee_id:this.adjust.employee_id, pay_type:this.adjust.pay_type,
          note:this.adjust.note, thirteenth:this.adjust.thirteenth, additions:payItems(this.adjust),
          ...amounts(this.adjust,overrides)};
        if (this.adjust.deductions) entry.deductions = this.adjust.deductions;
        await this.recalculate(this.entries.map(item => item.employee_id === entry.employee_id ? entry : item));
        this.$refs.adjustDialog.close();
      });
    },
    issue() {
      if (!this.approved || !this.review.token) return;
      return this.run(async () => {
        try {
          await api(root + '/confirm','POST',{month:this.month,entries:this.entries,token:this.review.token});
        } catch (err) {
          this.approved = false;
          this.review.token = '';
          throw err;
        }
        this.$refs.reviewDialog.close();
        this.approved = false;
        this.historyId = this.entries[0].employee_id;
        this.review = {rows:[]};
        this.tab='month';
        await this.loadMonth(this.month);
        toast(tr('Payroll recorded','Lohnlauf erfasst','Salaires enregistrés','Salari registrati'));
      });
    },
    openVoid(slip) {
      this.selected = slip;
      this.reason = '';
      this.show(this.$refs.voidDialog);
    },
    voidPayslip() {
      return this.run(async () => {
        const slip = this.selected;
        await api(root + '/' + slip.id + '/void','POST',{reason:this.reason.trim()});
        this.$refs.voidDialog.close();
        await this.loadMonth(slip.month);
        await this.loadHistory(slip.employee_id);
        toast(tr('Payslip voided','Abrechnung storniert','Fiche annulée','Busta paga annullata'));
      });
    },
    payMail:null, payConsent:false, payMailResult:'',
    openSharing(slip) {
      this.selected = slip;
      this.recipient = slip.email || '';
      this.shareSupported = canShareFiles();
      this.show(this.$refs.shareDialog);
      const ticket = ++shareRequest;
      if (config.direct && slip.email) {
        const route = root + (slip.generated ? '/generated/' : '/') + slip.id + '/delivery';
        api(route).then(result => {
          if (ticket === shareRequest) this.payMail = {...result, route, request_id:crypto.randomUUID()};
        }).catch(error => {
          if (ticket === shareRequest) this.dialogError = error.message;
        });
      }
    },
    sendPayslip() {
      if (!this.payConsent || !this.payMail || this.payMailResult) return;
      return this.run(async () => {
        const {route, last_id, recipient, request_id} = this.payMail;
        const result = await api(route,'POST',{last_id,confirm:recipient,request_id,expected_sender:this.payMail.sender});
        this.payMailResult = result.status;
        this.payConsent = false;
      });
    },
    forgetShare() {
      ++shareRequest;
      this.recipient = ''; this.selected = {};
      this.payMail = null; this.payConsent = false; this.payMailResult = '';
    },
    shareFile() {
      return this.run(async () => {
        const slip = this.selected;
        const file = await fetchShareFile({url:this.pdfUrl(slip), name:'joju-' + slip.month + '-' + slip.id + '.pdf'});
        if (!file || !canShareFiles([file])) throw new Error(downloadError());
        try {
          await navigator.share({files:[file],title:slip.month});
          this.$refs.shareDialog.close();
        } catch (err) {
          if (err.name !== 'AbortError') throw new Error(downloadError());
        }
      });
    },
    emailDraft() {
      return this.run(async () => {
        const slip = this.selected;
        const headers = {'X-CSRFToken':csrf,'Content-Type':'application/json','X-UI-Language':language};
        if (workspaceId) headers['X-Joju-Workspace'] = workspaceId;
        const response = await fetch(root + (slip.generated?'/generated/':'/') + slip.id + '/email-draft',{
          method:'POST', headers, mode:'same-origin', redirect:'error', cache:'no-store',
          body:JSON.stringify({email:this.recipient.trim()}),
        });
        if (!response.ok || !response.headers.get('Content-Type')?.startsWith('message/rfc822')) {
          const data = await response.json().catch(() => null);
          throw new Error(data?.error ? errorMessage(data.error) : downloadError());
        }
        const a = document.createElement('a');
        a.href = URL.createObjectURL(await response.blob());
        a.download = 'joju-' + slip.month + '-' + slip.id + '.eml';
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href),60000);
        this.$refs.shareDialog.close();
      });
    },
  };
}
