// Used by the invoice list too. Cancellation is intentional and needs no fallback.
async function shareDocumentFile(doc, reminder = null, mail = documentMail(reminder)) {
  if (!['draft', 'issued'].includes(doc.state) || (reminder && doc.state !== 'issued')) return false;
  await mail.prepareFiles(doc);
  if (!mail.native || navigator.userActivation?.isActive === false) return false;
  return mail.shareFiles(doc);
}

function documentSharing() {
  return {
    nativePicker: canShareFiles(),
    preparingShare: false,
    shareOptions(reminder = null, mail = null) {
      this.openDialog('mail', {email: this.record.customer?.email || '', reminder, mail});
    },
    async shareNow(reminder = null) {
      if (this.config.mail && this.record.state === 'draft') return this.shareOptions();
      return this.run(async () => {
        this.preparingShare = true;
        const mail = documentMail(reminder);
        try {
          // If loading took too long for the browser to allow the picker, the
          // next tap in the dialog reuses the files without another download.
          if (!await shareDocumentFile(this.record, reminder, mail)) this.shareOptions(reminder, mail);
        } finally {
          this.preparingShare = false;
        }
      });
    },
  };
}

function documentMail(reminder) {
  'use strict';
  const pending = new AbortController();
  const headers = workspaceId ? {'X-Joju-Workspace': workspaceId} : {};
  const subject = doc => ((reminder?.title || doc.title) + ' ' + doc.number).replace(/\s+/g, ' ').trim();
  const name = doc => (doc.number.replace(/[^\p{L}\p{N}_.-]+/gu, '_') || doc.kind)
    + (reminder ? '-reminder-' + reminder.level : '');
  const pdfUrl = doc => reminder ? reminder.pdf_url + '?for_share=1'
    : '/invoices/' + doc.id + '/pdf' + (doc.state === 'draft' ? '?version=' + doc.version : '');
  const separate = doc => reminder ? [] : doc.attachments.filter(f => !f.append_to_pdf);
  const failed = () => tr('Download failed. Please try again.', 'Download fehlgeschlagen. Bitte erneut versuchen.',
    'Échec du téléchargement. Réessayez.', 'Download non riuscito. Riprova.');
  let files = [];

  return {
    native: false, preparing: false, prepared: false, shareError: '', pdfUrl, separate, fileName: name,
    destroy() {
      pending.abort();
      files = [];
    },
    async prepareFiles(doc) {
      if (this.prepared || !canShareFiles()) return;
      this.prepared = true;
      try {
        this.native = this.preparing = true;
        const pdf = {url: pdfUrl(doc), name: name(doc) + '.pdf'};
        const prepared = await Promise.all([pdf, ...separate(doc)].map(f => fetchShareFile(f, pending.signal)));
        if (prepared.includes(null)) throw new Error(failed());
        if (!pending.signal.aborted && canShareFiles(prepared)) files = prepared;
        else this.native = false;
      } catch {
        // A blocked share permission or unsupported file must never drop a file silently.
        this.native = false;
        if (!pending.signal.aborted) this.shareError = reminder ? tr(
          'Could not prepare this reminder. Refresh the invoice and check the balance.',
          'Mahnung konnte nicht vorbereitet werden. Lade die Rechnung neu und prüfe den offenen Betrag.',
          'Impossible de préparer ce rappel. Actualisez la facture et vérifiez le solde.',
          'Impossibile preparare il sollecito. Aggiorna la fattura e verifica il saldo.') : failed();
      } finally {
        this.preparing = false;
      }
    },
    async shareFiles(doc) {
      if (this.preparing || !files.length) return false;
      this.shareError = '';
      try {
        await navigator.share({files, title: subject(doc)});
        return true;
      } catch (err) {
        if (err.name === 'AbortError') return true;
        this.shareError = tr('Choose another option to share these files.',
          'Wähle eine andere Option zum Teilen.', 'Choisissez une autre option de partage.', 'Scegli un’altra opzione per condividere.');
        return false;
      }
    },
    async prepareText(doc, form) {
      if (form.subject !== undefined) return;
      const url = '/api/invoices/' + doc.id + '/email-text' + (reminder ? '?reminder_id=' + reminder.id : '');
      try {
        const text = await api(url, 'GET', undefined, {signal:pending.signal});
        if (text.version !== doc.version) throw Error(tr('The document changed. Reload before sharing.',
          'Dokument geändert. Bitte vor dem Teilen neu laden.', 'Le document a changé. Rechargez-le avant le partage.',
          'Il documento è cambiato. Ricaricalo prima di condividerlo.'));
        form.subject = text.subject;
        form.body = text.body;
      } catch (err) {
        if (!pending.signal.aborted) this.shareError = err.message;
      }
    },
    openMail(recipient, form) {
      const title = form.subject.replace(/\s+/g, ' ').trim();
      const body = form.body.replace(/\r?\n/g, '\r\n');
      const to = encodeURIComponent(recipient.trim()).replace('%40', '@');
      window.location.href = 'mailto:' + to + '?subject=' + encodeURIComponent(title) + '&body=' + encodeURIComponent(body);
    },
    downloadDraft(doc, form) {
      return this.run(async () => {
        const path = '/api/invoices/' + doc.id + (reminder ? '/reminders/' + reminder.id : '');
        const response = await fetch(path + '/email-draft', {
          method: 'POST', redirect: 'error', mode: 'same-origin',
          headers: {...headers, 'X-CSRFToken': csrf, 'Content-Type': 'application/json'},
          body: JSON.stringify({email: form.email.trim(), version:doc.version,
            subject:form.subject, body:form.body}),
        });
        if (!response.ok || !response.headers.get('content-type')?.startsWith('message/rfc822')) {
          const data = await response.json().catch(() => null);
          throw new Error(data?.error ? errorMessage(data.error) : failed());
        }
        const a = document.createElement('a');
        a.href = URL.createObjectURL(await response.blob());
        a.download = name(doc) + '.eml';
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 60000);
      });
    },
  };
}
