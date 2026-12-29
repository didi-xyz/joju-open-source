"""Short, localized answers for the workspace assistant. Only internal links."""

# Topic, required permission, destination, answer (en, de, fr, it).
GUIDES = {
    "recurring": ("owner", "/automations#schedule", (
        "Choose an issued invoice, the first date and how often to repeat it. Keep the draft for review or enable automatic issuance. Scheduling alone doesn’t send emails.",
        "Wähle eine ausgestellte Rechnung, den ersten Termin und das Intervall. Prüfe die Entwürfe oder aktiviere die automatische Ausstellung. Der Zeitplan allein versendet keine E-Mails.",
        "Choisissez une facture émise, la première date et la fréquence. Vérifiez les brouillons ou activez l’émission automatique. La planification seule n’envoie pas d’e-mail.",
        "Scegli una fattura emessa, la prima data e la frequenza. Controlla le bozze o attiva l’emissione automatica. La pianificazione da sola non invia email.")),
    "reminder": ("invoices", "/invoices?filing=all&status=overdue", (
        "Open an unpaid invoice and select a reminder level. Review the text and any fee. For automatic reminders, connect a mailbox first.",
        "Öffne eine unbezahlte Rechnung und wähle die Mahnstufe. Prüfe Text und Gebühr. Für automatische Mahnungen zuerst ein Postfach verbinden.",
        "Ouvrez une facture impayée et choisissez le niveau de rappel. Vérifiez le texte et les frais. Pour les rappels automatiques, connectez d’abord une boîte mail.",
        "Apri una fattura non pagata e scegli il livello di sollecito. Verifica il testo e le spese. Per i solleciti automatici collega prima una casella email.")),
    "email": ("owner", "/settings/email", (
        "Connect each company mailbox via SMTP. Open an issued invoice and choose Send email. With several mailboxes, select From. Edit To for this email only. Joju attaches the PDF.",
        "Verbinde jedes Firmenpostfach per SMTP. Öffne eine ausgestellte Rechnung und wähle E-Mail senden. Bei mehreren Postfächern wählst du den Absender unter Von. Änderungen unter An gelten nur für diese E-Mail. Joju hängt das PDF an.",
        "Connectez chaque boîte professionnelle par SMTP. Ouvrez une facture émise et choisissez Envoyer par e-mail. Si vous avez plusieurs adresses, choisissez l’expéditeur. Vous pouvez modifier le destinataire pour cet envoi uniquement. Joju joint le PDF.",
        "Collega ogni casella aziendale tramite SMTP. Apri una fattura emessa e scegli Invia e-mail. Se hai più caselle, scegli il mittente. Puoi cambiare il destinatario per questo invio. Joju allega il PDF.")),
    "api": ("owner", "/settings/api", (
        "Create a separate key for each integration. Select only the permissions it needs and store the key in a password manager.",
        "Erstelle pro Integration einen eigenen Schlüssel. Wähle nur die nötigen Rechte und speichere den Schlüssel in einem Passwortmanager.",
        "Créez une clé par intégration. Limitez ses droits au nécessaire et conservez-la dans un gestionnaire de mots de passe.",
        "Crea una chiave per ogni integrazione. Concedi solo i permessi necessari e salvala in un gestore di password.")),
    "team": ("owner", "/settings/access", (
        "Invite a colleague or bookkeeper by email. Choose the areas they can access before sending the invitation.",
        "Lade Mitarbeitende oder deine Treuhand per E-Mail ein. Wähle vor dem Versand die erlaubten Bereiche aus.",
        "Invitez un collègue ou une fiduciaire par e-mail. Sélectionnez les rubriques accessibles avant d’envoyer l’invitation.",
        "Invita colleghi o fiduciari via email. Scegli le sezioni a cui dare accesso prima di inviare l’invito.")),
    "qr": ("owner", "/settings", (
        "Check the full IBAN against your bank statement, including its check digits. For a Swiss company, enable the QR-bill in invoice settings.",
        "Prüfe die ganze IBAN inklusive Prüfziffern anhand des Kontoauszugs. Bei einer Schweizer Firma kannst du die QR-Rechnung in den Rechnungseinstellungen aktivieren.",
        "Vérifiez tout l’IBAN sur le relevé bancaire, y compris les chiffres de contrôle. Pour une société suisse, activez la QR-facture dans les paramètres de facturation.",
        "Controlla tutto l’IBAN sull’estratto conto, comprese le cifre di controllo. Per le aziende svizzere attiva la fattura QR nelle impostazioni di fatturazione.")),
    "settings": ("owner", "/settings", (
        "Edit your company details, default currency, taxes, numbering and document design in Settings. Save changes for new documents.",
        "Ändere Firmendaten, Währung, Steuern, Nummerierung und Layout in den Einstellungen. Speichere die Änderungen für neue Dokumente.",
        "Modifiez les coordonnées, la devise, les taxes, la numérotation et le modèle dans les paramètres. Enregistrez pour les nouveaux documents.",
        "Modifica dati aziendali, valuta, imposte, numerazione e grafica nelle impostazioni. Salva per applicare le modifiche ai nuovi documenti.")),
    "payments": ("payments", "/payments", (
        "Record a payment on an issued invoice. To reconcile a statement, import a CAMT file under Payments and review the matches before confirming.",
        "Erfasse eine Zahlung auf der ausgestellten Rechnung. Für den Bankabgleich importiere unter Zahlungen eine CAMT-Datei und prüfe die Zuordnung vor dem Bestätigen.",
        "Enregistrez le paiement sur la facture émise. Pour le rapprochement, importez un fichier CAMT dans Paiements et vérifiez les correspondances avant de confirmer.",
        "Registra il pagamento sulla fattura emessa. Per la riconciliazione importa un file CAMT in Pagamenti e verifica le corrispondenze prima di confermare.")),
    "quotes": ("quotes", "/quotes", (
        "Create a quote, add the customer and items, then issue it. Share the link for acceptance. You can turn an accepted quote into an invoice draft.",
        "Erstelle ein Angebot mit Kunde und Positionen. Stelle es aus und teile den Link zur Annahme. Aus einem angenommenen Angebot kannst du einen Rechnungsentwurf erstellen.",
        "Créez un devis avec le client et les articles. Émettez-le et partagez le lien d’acceptation. Vous pouvez convertir le devis accepté en brouillon de facture.",
        "Crea un preventivo con cliente e voci. Emettilo e condividi il link per l’accettazione. Puoi trasformare il preventivo accettato in una bozza di fattura.")),
    "receipts": ("receipts", "/receipts", (
        "Take a photo or upload an image or PDF. Check the date and amount. Assign a month to any unfiled receipts.",
        "Fotografiere den Beleg oder lade ein Bild oder PDF hoch. Prüfe Datum und Betrag. Ordne nicht abgelegte Belege einem Monat zu.",
        "Prenez une photo ou importez une image ou un PDF. Vérifiez la date et le montant. Attribuez un mois aux justificatifs non classés.",
        "Scatta una foto o carica un’immagine o un PDF. Verifica data e importo. Assegna un mese ai giustificativi da archiviare.")),
    "expenses": ("expenses", "/expenses", (
        "Enter the amount, date and category. Choose a repeat interval for regular costs and add a receipt if needed.",
        "Gib Betrag, Datum und Kategorie ein. Wähle für laufende Kosten ein Intervall und füge bei Bedarf einen Beleg hinzu.",
        "Saisissez le montant, la date et la catégorie. Choisissez la fréquence des frais récurrents et ajoutez un justificatif si besoin.",
        "Inserisci importo, data e categoria. Scegli la frequenza dei costi ricorrenti e allega un giustificativo se necessario.")),
    "projects": ("projects", "/projects", (
        "Select a project and start the timer or enter hours manually. Mark time as billable to include it on an invoice.",
        "Wähle ein Projekt und starte den Timer oder erfasse Stunden manuell. Markiere die Zeit als verrechenbar, um sie in Rechnung zu stellen.",
        "Choisissez un projet et lancez le minuteur ou saisissez les heures. Marquez les heures à facturer pour les inclure dans une facture.",
        "Scegli un progetto e avvia il timer o inserisci le ore. Segna le ore da fatturare per includerle in una fattura.")),
    "payroll": ("payroll", "/payroll", (
        "Choose an employee, set the period and review the pay and deductions. Preview the payslip before saving the PDF.",
        "Wähle die Person und den Zeitraum. Prüfe Lohn und Abzüge und kontrolliere die Vorschau, bevor du das PDF speicherst.",
        "Sélectionnez la personne et la période. Vérifiez le salaire, les déductions et l’aperçu avant d’enregistrer le PDF.",
        "Scegli il dipendente e il periodo. Verifica la paga, le deduzioni e l’anteprima prima di salvare il PDF.")),
    "statistics": ("statistics", "/statistics", (
        "Choose the period and currency in Statistics. Overdue and partially paid can both apply to the same invoice.",
        "Wähle Zeitraum und Währung in der Statistik. Eine Rechnung kann gleichzeitig überfällig und teilbezahlt sein.",
        "Choisissez la période et la devise dans Statistiques. Une facture peut être à la fois en retard et partiellement payée.",
        "Seleziona periodo e valuta in Statistiche. Una fattura può essere sia scaduta sia parzialmente pagata.")),
    "customers": ("customers", "/customers", (
        "Save a customer once to reuse their address and terms. Open the customer to review their history.",
        "Speichere den Kunden einmal, um Adresse und Konditionen wiederzuverwenden. Öffne ihn für die Übersicht.",
        "Enregistrez un client pour réutiliser ses coordonnées et conditions. Ouvrez sa fiche pour consulter l’historique.",
        "Salva un cliente per riutilizzare i dati e le condizioni. Apri la sua scheda per consultare lo storico.")),
    "products": ("products", "/products", (
        "Save a product or service with a unit price, unit and taxes. Select it when adding an invoice item.",
        "Speichere ein Produkt oder eine Leistung mit Preis, Einheit und Steuern. Wähle den Eintrag als Rechnungsposition aus.",
        "Enregistrez un article ou service avec son prix, son unité et ses taxes. Sélectionnez-le dans les lignes de facture.",
        "Salva un prodotto o servizio con prezzo, unità e imposte. Selezionalo quando aggiungi una voce alla fattura.")),
    "invoices": ("invoices", "/invoices", (
        "Choose New invoice, add a customer and at least one item. Check the preview and issue the invoice. Drafts save automatically.",
        "Wähle «Neue Rechnung», füge einen Kunden und mindestens eine Position hinzu. Prüfe die Vorschau und stelle die Rechnung aus. Entwürfe werden automatisch gespeichert.",
        "Sélectionnez Nouvelle facture, ajoutez un client et au moins un article. Vérifiez l’aperçu et émettez la facture. Les brouillons sont enregistrés automatiquement.",
        "Scegli Nuova fattura, aggiungi un cliente e almeno una voce. Verifica l’anteprima ed emetti la fattura. Le bozze si salvano automaticamente.")),
}
