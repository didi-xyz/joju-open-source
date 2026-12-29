/* Items keep their own rate names and values, even after a company rate changes. */
const itemTaxes = (() => {
  'use strict';
  const units = tax => Math.round(Number(tax.rate) * 1000);
  const key = tax => JSON.stringify([tax.name.toLowerCase(), units(tax)]);
  const sum = taxes => taxes.reduce((total, tax) => total + units(tax), 0);
  const total = taxes => String(sum(taxes) / 1000);
  const copy = taxes => (taxes || []).map(({name, rate}) => ({name, rate}));

  function matches(item, defaults) {
    const current = new Set((item.taxes || []).map(key));
    return Number(item.tax) === Number(total(defaults)) && current.size === defaults.length
      && defaults.every(tax => current.has(key(tax)));
  }

  function apply(item, taxes, inherit = false) {
    item.taxes = copy(taxes);
    item.tax = total(taxes);
    if ('inherit_tax' in item) item.inherit_tax = inherit;
  }

  function productValues(form) {
    if (form.inherit_tax) return {tax: null, taxes: []};
    return {tax: String(form.tax).trim().replace(',', '.'), taxes: copy(form.taxes)};
  }

  function label(tax) {
    // Seeded and older catalogs may already include the percentage in the name.
    const suffix = tax.name.match(/(\d+(?:[.,]\d+)?)\s*%$/);
    return suffix && Number(suffix[1].replace(',', '.')) === Number(tax.rate)
      ? tax.name : tax.name + ' ' + formatNumber(tax.rate, 0, 3) + '%';
  }

  function picker(item) {
    return {
      get taxChoices() {
        const selected = item.taxes || [];
        const selectedKeys = new Set(selected.map(key));
        const amount = sum(selected);
        const available = new Map(this.rates.map(tax => [key(tax), tax]));
        // A renamed or removed rate must still be removable on the saved item.
        for (const tax of selected) available.set(key(tax), tax);
        return Array.from(available, ([id, tax]) => {
          const checked = selectedKeys.has(id);
          return {id, tax, label: label(tax), checked,
            disabled: !checked && (selected.length >= 10 || amount + units(tax) > 100000)};
        });
      },
      toggleTax(choice, checked) {
        const selected = (item.taxes || []).filter(tax => key(tax) !== choice.id);
        if (checked) selected.push(choice.tax);
        apply(item, selected);
      },
      clearTaxes() { apply(item, []); },
    };
  }

  return {copy, total, matches, apply, productValues, label, picker};
})();
