"""Editable email examples for the public payment reminder tool."""

REMINDER_EXAMPLE = {"number": "0025", "amount": "CHF 864.80", "deadline": "15.04.2026"}

REMINDER_TEMPLATES = {
    "de": [
        {
            "label": "Zahlungserinnerung",
            "subject": "Zahlungserinnerung für Rechnung {number}",
            "body": (
                "Guten Tag\n\n"
                "Für die Rechnung {number} sind noch {amount} offen. "
                "Könnten Sie den Betrag bitte bis zum {deadline} überweisen?\n\n"
                "Falls Sie bereits bezahlt haben, vielen Dank. Dann brauchen Sie nichts weiter zu tun.\n\n"
                "Freundliche Grüsse"
            ),
        },
        {
            "label": "2. Mahnung",
            "subject": "2. Mahnung für Rechnung {number}",
            "body": (
                "Guten Tag\n\n"
                "Wir haben Sie bereits an die Rechnung {number} erinnert. "
                "Bitte überweisen Sie den noch offenen Betrag von {amount} bis zum {deadline}.\n\n"
                "Fehlt Ihnen die Rechnung oder haben Sie Fragen dazu? Antworten Sie gerne auf diese E-Mail.\n\n"
                "Freundliche Grüsse"
            ),
        },
        {
            "label": "Letzte Mahnung",
            "subject": "Letzte Mahnung für Rechnung {number}",
            "body": (
                "Guten Tag\n\n"
                "Die Rechnung {number} ist weiterhin offen. Wir bitten Sie letztmals, "
                "den Restbetrag von {amount} bis spätestens zum {deadline} zu überweisen.\n\n"
                "Falls Sie bereits bezahlt haben, teilen Sie uns bitte das Zahlungsdatum mit.\n\n"
                "Freundliche Grüsse"
            ),
        },
    ],
    "fr": [
        {
            "label": "Premier rappel",
            "subject": "Rappel de paiement pour la facture n° {number}",
            "body": (
                "Bonjour,\n\n"
                "Il reste {amount} à régler sur la facture n° {number}. "
                "Pourriez-vous effectuer le versement d’ici au {deadline} ?\n\n"
                "Si vous avez déjà réglé la facture, merci de ne pas tenir compte de ce message.\n\n"
                "Meilleures salutations"
            ),
        },
        {
            "label": "Deuxième rappel",
            "subject": "Deuxième rappel pour la facture n° {number}",
            "body": (
                "Bonjour,\n\n"
                "Nous revenons vers vous au sujet de la facture n° {number}. "
                "Merci de verser le solde de {amount} d’ici au {deadline}.\n\n"
                "Vous avez une question ou besoin d’une copie de la facture ? "
                "Vous pouvez répondre directement à ce message.\n\n"
                "Meilleures salutations"
            ),
        },
        {
            "label": "Dernier rappel",
            "subject": "Dernier rappel pour la facture n° {number}",
            "body": (
                "Bonjour,\n\n"
                "La facture n° {number} présente toujours un solde de {amount}. "
                "Nous vous demandons une dernière fois de le régler au plus tard le {deadline}.\n\n"
                "Si vous avez déjà effectué le versement, merci de nous en préciser la date.\n\n"
                "Meilleures salutations"
            ),
        },
    ],
    "it": [
        {
            "label": "Primo sollecito",
            "subject": "Promemoria di pagamento per la fattura n. {number}",
            "body": (
                "Buongiorno,\n\n"
                "Per la fattura n. {number} restano da versare {amount}. "
                "Potreste effettuare il pagamento entro il {deadline}?\n\n"
                "Se avete già saldato la fattura, vi ringraziamo e vi invitiamo a ignorare questo messaggio.\n\n"
                "Cordiali saluti"
            ),
        },
        {
            "label": "Secondo sollecito",
            "subject": "Secondo sollecito per la fattura n. {number}",
            "body": (
                "Buongiorno,\n\n"
                "Vi abbiamo già scritto in merito alla fattura n. {number}. "
                "Vi chiediamo di versare il saldo di {amount} entro il {deadline}.\n\n"
                "Se avete domande o vi serve una copia della fattura, rispondete pure a questa e-mail.\n\n"
                "Cordiali saluti"
            ),
        },
        {
            "label": "Ultimo sollecito",
            "subject": "Ultimo sollecito per la fattura n. {number}",
            "body": (
                "Buongiorno,\n\n"
                "La fattura n. {number} risulta ancora aperta. "
                "Vi chiediamo per l’ultima volta di versare il saldo di {amount} entro il {deadline}.\n\n"
                "Se avete già effettuato il pagamento, vi preghiamo di comunicarci la data del versamento.\n\n"
                "Cordiali saluti"
            ),
        },
    ],
    "en": [
        {
            "label": "First reminder",
            "subject": "Payment reminder for invoice {number}",
            "body": (
                "Hello,\n\n"
                "Our records show a balance of {amount} on invoice {number}. "
                "Could you please arrange payment by {deadline}?\n\n"
                "If you’ve already paid, thank you. No further action is needed.\n\n"
                "Kind regards,"
            ),
        },
        {
            "label": "Second reminder",
            "subject": "Second reminder for invoice {number}",
            "body": (
                "Hello,\n\n"
                "We’re following up on our earlier reminder about invoice {number}. "
                "Please pay the remaining {amount} by {deadline}.\n\n"
                "If you have a question or need another copy of the invoice, just reply to this email.\n\n"
                "Kind regards,"
            ),
        },
        {
            "label": "Final reminder",
            "subject": "Final reminder for invoice {number}",
            "body": (
                "Hello,\n\n"
                "This is our final reminder about invoice {number}. "
                "Please pay the outstanding balance of {amount} by {deadline}.\n\n"
                "If you’ve already paid, please let us know the payment date so we can check our records.\n\n"
                "Kind regards,"
            ),
        },
    ],
}
