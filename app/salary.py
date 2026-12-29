"""CHF monthly payroll for ordinary Swiss employment in 2026 and 2027.

See AHV/IV Information Centre, contribution tables and leaflet 2.08.
Insurer and pension fund terms and the actual cantonal withholding amount
are employer inputs. This is a salary statement, not a filing engine.
"""

from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from .finance import decimal, number, percent
from .i18n import translate
from .validation import choice, object_data, text

LABELS = {
    "salary": ("Monthly salary", "Monatslohn", "Salaire mensuel", "Salario mensile"),
    "period_salary": ("Pay for this period", "Lohn für den Zeitraum", "Salaire de la période", "Salario del periodo"),
    "hourly": ("Hourly pay", "Stundenlohn", "Salaire horaire", "Salario orario"),
    "vacation": ("Vacation pay", "Ferienentschädigung", "Indemnité de vacances", "Indennità per vacanze"),
    "holiday": ("Public holiday pay", "Feiertagsentschädigung", "Indemnité pour jours fériés", "Indennità per giorni festivi"),
    "thirteenth": ("13th salary", "13. Monatslohn", "13ᵉ salaire", "Tredicesima"),
    "supplement": ("Pay supplement", "Lohnzulage", "Complément de salaire", "Supplemento salariale"),
    "one_off": ("Bonus", "Bonus", "Prime", "Bonus"),
    "bonus": ("Bonus / 13th salary", "Bonus / 13. Monatslohn", "Prime / 13ᵉ salaire", "Bonus / tredicesima"),
    "allowances": ("Family allowances", "Familienzulagen", "Allocations familiales", "Assegni familiari"),
    "reimbursement": ("Expense reimbursement", "Spesenvergütung", "Remboursement de frais", "Rimborso spese"),
    "ahv": ("OASI / DI / EO", "AHV / IV / EO", "AVS / AI / APG", "AVS / AI / IPG"),
    "alv": ("Unemployment insurance", "ALV", "Assurance-chômage", "Assicurazione disoccupazione"),
    "accident": ("Non-occupational accident", "Nichtberufsunfall (NBU)", "Accidents non professionnels", "Infortuni non professionali"),
    "sickness": ("Daily sickness allowance", "Krankentaggeld (KTG)", "Indemnités journalières maladie", "Indennità giornaliera malattia"),
    "pension": ("Occupational pension", "Pensionskasse (BVG)", "Prévoyance professionnelle", "Previdenza professionale"),
    "withholding": ("Tax at source", "Quellensteuer", "Impôt à la source", "Imposta alla fonte"),
    "deduction": ("Other deduction", "Weiterer Abzug", "Autre déduction", "Altra deduzione"),
    "charges": ("Other employer contributions", "Weitere Arbeitgeberbeiträge", "Autres charges patronales", "Altri contributi del datore"),
    "employer_extra": ("Additional employer costs", "Weitere Arbeitgeberkosten", "Autres frais de personnel", "Altri costi del personale"),
}
RECURRING = {"allowances": "0.00", "reimbursement": "0.00", "supplement": "0.00",
             "vacation_rate": "0", "holiday_rate": "0", "thirteenth": False, "additions": []}
ADDITION_KINDS = ("supplement", "allowance", "expense")
ADJUSTMENTS = {"salary", "bonus", *RECURRING, "pension", "employer_pension",
               "withholding", "deduction", "employer_extra", "ahv_base", "insured_base",
               "pay_type", "hourly_rate", "hours", "deductions"}
CENT = Decimal("0.01")
MONTHLY_CEILING = Decimal("12350")
AHV_RATE = Decimal("5.3")
ALV_RATE = Decimal("1.1")
STANDARD = ("ahv", "alv", "accident", "sickness", "pension", "withholding")
PAY_TYPES = ("monthly", "hourly")


def chf(value):
    return format(value.quantize(CENT, rounding=ROUND_HALF_UP), ".2f")


def amount(raw):
    return decimal(raw, scale=2, maximum="9999999.99", label="CHF")


def hours(raw):
    return decimal(raw, scale=2, maximum="99999.99", label="Hours")


def _additions(rows):
    if not isinstance(rows, list) or len(rows) > 30:
        raise ValueError("Use up to 30 additional pay items.")
    result = []
    for row in rows:
        if object_data(row).keys() != {"kind", "label", "amount"}:
            raise ValueError("Provide a type, name and amount for each pay item.")
        kind = choice(row["kind"], ADDITION_KINDS, "pay item type")
        label = text(row["label"], "pay item", required=True, maximum=80)
        value = amount(row["amount"])
        if not value:
            raise ValueError("Enter a positive pay item amount.")
        result.append({"kind": kind, "label": " ".join(label.split()), "amount": chf(value)})
    return result


def recurring_pay(person, inputs):
    """Resolve optional employee defaults. An explicit zero or false overrides this period only."""
    result = {}
    for key, default in RECURRING.items():
        if key == "additions":
            # An empty list explicitly opts out for this period.
            result[key] = _additions(inputs.get(key, person.get(key, default)))
            continue
        value = inputs.get(key) if inputs.get(key) not in (None, "") else person.get(key, default)
        if key == "thirteenth":
            if key in inputs and not isinstance(inputs[key], bool):
                raise ValueError("thirteenth must be true or false.")
            result[key] = value
        elif key.endswith("_rate"):
            result[key] = number(percent(value))
        else:
            result[key] = chf(amount(value))
    return result


def default_rules(person):
    """Translate previous employee settings without rewriting existing records."""
    if "deductions" in person:
        return person["deductions"]
    rows = []
    for code, unit, value in (
        ("ahv", "percent", number(AHV_RATE)), ("alv", "percent", number(ALV_RATE)),
        ("accident", "percent", person.get("accident_rate", "0")),
        ("sickness", "percent", person.get("sickness_rate", "0")),
        ("pension", "fixed", person.get("pension", "0")),
        ("withholding", "fixed", person.get("withholding", "0")),
    ):
        if Decimal(value):
            rows.append({"code": code, "kind": unit, "value": value})
    return rows


def deduction_rules(rows):
    if not isinstance(rows, list) or len(rows) > 30:
        raise ValueError("Use up to 30 deductions.")
    result = []
    seen = set()
    for row in rows:
        if object_data(row).keys() - {"code", "kind", "label", "value"}:
            raise ValueError("Unexpected deduction field.")
        code = choice(row.get("code", "custom"), (*STANDARD, "custom"), "deduction")
        kind = choice(row.get("kind"), ("fixed", "percent"), "deduction type")
        if code != "custom" and code in seen:
            raise ValueError("Duplicate deduction.")
        seen.add(code)
        raw = row.get("value")
        if raw in (None, ""):
            raise ValueError("Enter a deduction amount.")
        rule = {"code": code, "kind": kind,
                "value": number(percent(raw)) if kind == "percent" else chf(amount(raw))}
        if code == "custom":
            label = text(row.get("label"), "deduction", maximum=80, required=True)
            rule["label"] = " ".join(label.split())
        result.append(rule)
    return result


def _days(person, end):
    """ALV's 30/360 convention only. Contract salary is supplied separately."""
    first = end.replace(day=1)
    start = max(first, date.fromisoformat(person["start_date"])) if person["start_date"] else first
    last = min(end, date.fromisoformat(person["end_date"])) if person["end_date"] else end
    if start > last:
        return 0
    return (30 if last == end else min(last.day, 30)) - min(start.day, 30) + 1


def calculate(person, end, inputs, prior, language, *, manual_period=False):
    def tr(*labels):
        return translate(language, *labels)

    def value(key, default=0):
        raw = inputs.get(key)
        return amount(person.get(key, default) if raw is None or raw == "" else raw)

    days = 30 if manual_period else _days(person, end)
    if not days or (person["archived"] and not manual_period):
        raise ValueError(tr("This employee is inactive for the selected month.",
                            "Diese Person ist im gewählten Monat nicht aktiv.",
                            "Cette personne est inactive pour ce mois.", "Dipendente non attivo per il mese scelto."))
    pay_type = choice(inputs.get("pay_type", person.get("pay_type", "monthly")), PAY_TYPES, "pay type")
    if pay_type == "hourly":
        rate = value("hourly_rate")
        worked = hours(inputs.get("hours", person.get("hours")))
        if not rate or not worked or Decimal(chf(rate * worked)) <= 0:
            raise ValueError(tr("Enter the hourly rate and hours worked.", "Gib Stundenlohn und Arbeitsstunden ein.",
                                "Indiquez le taux horaire et les heures travaillées.",
                                "Inserisci la tariffa oraria e le ore lavorate."))
        salary = amount(chf(rate * worked))
    else:
        salary = value("salary")
    earnings, deductions, employer = [], [], []

    def add(group, key, fixed=None, *, base=None, rate=None, prior_base=Decimal(0), label=None):
        if rate is not None:
            # Reconcile cent rounding on cumulative statutory contributions.
            fixed = ((prior_base + base) * rate / 100).quantize(CENT, rounding=ROUND_HALF_UP)
            if prior_base:
                fixed -= (prior_base * rate / 100).quantize(CENT, rounding=ROUND_HALF_UP)
        if fixed:
            group.append({"code": key, "label": label or tr(*LABELS[key]), "amount": chf(fixed),
                          "base": chf(base) if base is not None else "",
                          "rate": number(rate) if rate is not None else ""})

    recurring = recurring_pay(person, inputs)

    def add_named(group, kind):
        for row in recurring["additions"]:
            if row["kind"] == kind:
                add(group, "custom", Decimal(row["amount"]), label=row["label"])

    if pay_type == "hourly":
        add(earnings, "hourly", salary)
        earnings[-1].update(hours=number(worked), hourly_rate=chf(rate))
        # The contract can specify either or both. Each uses base earnings only.
        add(earnings, "vacation", base=salary, rate=Decimal(recurring["vacation_rate"]))
        add(earnings, "holiday", base=salary, rate=Decimal(recurring["holiday_rate"]))
    else:
        add(earnings, "period_salary" if manual_period else "salary", salary)
    if recurring["thirteenth"]:
        add(earnings, "thirteenth", (salary / 12).quantize(CENT, rounding=ROUND_HALF_UP), base=salary)
    add(earnings, "supplement", Decimal(recurring["supplement"]))
    add_named(earnings, "supplement")
    bonus = value("bonus")
    add(earnings, "one_off" if recurring["thirteenth"] else "bonus", bonus)
    # Sum the displayed CHF lines so contributions and totals agree to the cent.
    # AHV/IV leaflet 2.01 sections 10–11 distinguish customary family allowances.
    contributory = sum((Decimal(row["amount"]) for row in earnings), Decimal(0))
    add(earnings, "allowances", Decimal(recurring["allowances"]))
    add_named(earnings, "allowance")
    gross = sum((Decimal(row["amount"]) for row in earnings), Decimal(0))
    ahv = value("ahv_base", contributory)
    if gross <= 0 or ahv > contributory:
        raise ValueError(tr("Check the salary and OASI basis.", "Prüfe Lohn und AHV-Basis.",
                            "Vérifiez le salaire et la base AVS.", "Verifica salario e base AVS."))
    # Monthly catch-up for fluctuations such as a thirteenth salary. Do not
    # assume any unrecorded months were worked or contributions were deducted.
    total_days = days + sum(row["days"] for row in prior)
    ceiling = (MONTHLY_CEILING * total_days / 30).quantize(CENT, rounding=ROUND_HALF_UP)
    previous = sum(Decimal(row["insured"]) for row in prior)
    wages = previous + ahv + (Decimal(prior[-1]["carry"]) if prior else 0)
    available = ahv if manual_period else max(Decimal(0), min(ceiling, wages) - previous)
    insured = available if inputs.get("insured_base") in (None, "") else value("insured_base")
    if insured > available:
        raise ValueError(tr("The insured salary exceeds the available contribution basis.",
                            "Der versicherte Lohn übersteigt die verfügbare Beitragsbasis.",
                            "Le salaire assuré dépasse la base disponible.", "Il salario assicurato supera la base disponibile."))
    # Carry only wages deferred by the annual ceiling. An explicit reduction
    # of the insured basis must not be silently charged again next month.
    carry = max(Decimal(0), wages - ceiling) if insured == available else Decimal(0)
    prior_ahv = sum(Decimal(row["ahv"]) for row in prior)
    add(employer, "ahv", base=ahv, rate=AHV_RATE, prior_base=prior_ahv)
    add(employer, "alv", base=insured, rate=ALV_RATE, prior_base=previous)
    rules = deduction_rules(inputs["deductions"]) if "deductions" in inputs else default_rules(person)
    bases = {"ahv": ahv, "alv": insured, "accident": insured, "sickness": contributory}
    prior_bases = {"ahv": prior_ahv, "alv": previous}
    for rule in rules:
        code = rule["code"]
        if code in ("pension", "withholding") and inputs.get(code) not in (None, ""):
            continue
        deduction = Decimal(rule["value"])
        if rule["kind"] == "fixed":
            add(deductions, code, deduction, label=rule.get("label"))
        else:
            add(deductions, code, rate=deduction, base=bases.get(code, gross),
                prior_base=prior_bases.get(code, 0), label=rule.get("label"))
    for code in ("pension", "withholding"):
        if inputs.get(code) not in (None, ""):
            add(deductions, code, value(code))
    add(deductions, "deduction", value("deduction"))
    add(employer, "pension", value("employer_pension"))
    add(employer, "charges", base=contributory, rate=Decimal(person["employer_rate"]))
    add(employer, "employer_extra", value("employer_extra"))
    withheld = sum((Decimal(line["amount"]) for line in deductions), Decimal(0))
    charges = sum((Decimal(line["amount"]) for line in employer), Decimal(0))
    net = gross - withheld
    if net < 0:
        raise ValueError(tr("Deductions exceed gross pay.", "Die Abzüge übersteigen den Bruttolohn.",
                            "Les déductions dépassent le brut.", "Le deduzioni superano il lordo."))
    expenses = []
    add(expenses, "reimbursement", Decimal(recurring["reimbursement"]))
    add_named(expenses, "expense")
    reimbursement = sum((Decimal(line["amount"]) for line in expenses), Decimal(0))
    warnings = []
    start_month = max(person["start_date"][:7], f"{end.year}-01")
    if len(prior) < end.month - int(start_month[-2:]):
        warnings.append(tr("Earlier payslips are missing. The insurance ceiling uses recorded months only.",
                           "Frühere Lohnabrechnungen fehlen. Die Obergrenze berücksichtigt nur erfasste Monate.",
                           "Des fiches antérieures manquent. Le plafond tient compte des seuls mois saisis.",
                           "Mancano cedolini precedenti. Il massimale considera solo i mesi registrati."))
    if days != 30:
        warnings.append(tr("Confirm the actual salary for this partial month.",
                           "Prüfe den effektiven Lohn für diesen Teilmonat.",
                           "Vérifiez le salaire effectif pour ce mois incomplet.",
                           "Verifica il salario effettivo per il mese parziale."))
    applied = {row["code"] for row in deductions}
    if "pension" not in applied or not value("employer_pension") or person["employer_rate"] == "0":
        warnings.append(tr("Check pension and employer contributions. Only configured amounts are included.",
                           "Prüfe BVG und Arbeitgeberbeiträge. Nur erfasste Beträge sind berücksichtigt.",
                           "Vérifiez la LPP et les charges patronales. Seuls les montants saisis sont inclus.",
                           "Verifica LPP e contributi del datore. Sono inclusi solo gli importi inseriti."))
    if "withholding" in applied or bonus or inputs.get("insured_base") not in (None, "") or wages >= ceiling:
        warnings.append(tr("Check the insured salary and any tax at source against your payroll records.",
                           "Gleiche versicherten Lohn und allfällige Quellensteuer mit deinen Lohnunterlagen ab.",
                           "Contrôlez le salaire assuré et l’éventuel impôt à la source.",
                           "Verifica il salario assicurato e l’eventuale imposta alla fonte."))
    return {
        "employee_id": person["id"], "number": person["number"], "name": person["name"],
        "month": end.isoformat()[:7], "earnings": earnings, "deductions": deductions, "employer": employer,
        "gross": chf(gross), "deducted": chf(withheld), "net": chf(net), "reimbursement": chf(reimbursement),
        "payout": chf(net + reimbursement), "charges": chf(charges), "cost": chf(gross + charges + reimbursement),
        "basis": {"days": days, "ahv": chf(ahv), "insured": chf(insured), "carry": chf(carry)},
        **({"expenses": expenses} if expenses else {}),
        "note": text(inputs.get("note"), "note", maximum=600), "warnings": warnings,
    }
