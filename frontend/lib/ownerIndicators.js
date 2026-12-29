import { businessDateISO } from './businessDate';

// Display-only numbers. A recorded amount is not proof that all source transactions are posted.
const numeric = value => value !== null && value !== undefined && value !== '' && Number.isFinite(Number(value)) ? Number(value) : null;
const money = value => value === null ? '—' : `₱${value.toLocaleString('en-PH', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const percent = value => value === null ? '—' : `${value.toLocaleString('en-PH', { maximumFractionDigits: 1 })}%`;

export function recordedWaste(report, start, end) {
  const period = report?.period;
  const waste = report?.fnb?.waste_movements;
  const missing = {value:'—', note:'Waste cost unavailable'};
  if (!period || !waste) return missing;
  if ((period.start_date ?? '') !== start || (period.end_date ?? '') !== end)
    return {value:'—', note:'Refresh for selected dates'};
  const {count, costed_count: priced, cost_total: cost} = waste;
  if (!Number.isSafeInteger(count) || count < 0 || !Number.isSafeInteger(priced) || priced < 0 || priced > count)
    return missing;
  if (count === 0) return {value:'—', note:'No recorded waste in Accounting'};
  if (priced < count) return {value:'—', note:`Cost incomplete · ${priced} of ${count} priced`};
  if (!Number.isFinite(cost) || cost <= 0) return missing;
  return {value:cost < 0.01 ? '< ₱0.01' : money(cost), note:'Accounting records only'};
}

export function ownerIndicators({ summary, statements, management, loading = false }) {
  const p = statements?.profit_and_loss;
  const totals = p?.totals;
  const revenue = numeric(totals?.revenue);
  const cost = numeric(totals?.cost_of_sales);
  const profit = numeric(totals?.net_income);
  const hasCost = p?.cost_of_sales_identified === true && cost !== null;
  const gross = hasCost && revenue !== null && revenue > 0 ? (revenue - cost) / revenue * 100 : null;
  // Profit cannot be presented as reconciled; when COGS is absent even a posted result may overstate profit.
  const postedResult = hasCost && revenue !== null ? profit : null;
  const cash = numeric(summary?.cash_on_hand), bank = numeric(summary?.bank_balance);
  const today = businessDateISO();
  const waste = loading ? {value:'—', note:'Loading…'} : recordedWaste(management, today.slice(0,7)+'-01', today);
  const statementNote = !p ? (loading ? 'Loading…' : 'Not available') : 'Costs not posted';
  return [
    {label:'Posted revenue',value:money(revenue),note: revenue === null ? (loading ? 'Loading…' : 'Not available') : 'This month · posted journals',href:'/reports?view=statements'},
    {label:'Gross margin',value:percent(gross),note:gross === null ? (hasCost ? 'No positive revenue' : statementNote) : 'Posted costs only',href:'/reports?view=statements'},
    {label:'Net result',value:money(postedResult),note:postedResult === null ? statementNote : 'Posted journals only',href:'/reports?view=statements'},
    {label:'Cash and bank',value:money(cash !== null && bank !== null ? cash + bank : null),note:'Current recorded balance',href:'/cashflow'},
    {label:'Prime cost %',value:'—',note:'Needs matched food and labor costs',href:'/reports?view=payroll'},
    {label:'Recorded waste', ...waste, href:'/reports?view=operations'},
  ];
}
