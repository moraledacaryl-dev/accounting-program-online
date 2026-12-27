// Presentation only: an unavailable amount/count must not present as a verified zero.
const numberFormat = new Intl.NumberFormat('en-PH', {
  style: 'currency', currency: 'PHP', minimumFractionDigits: 2, maximumFractionDigits: 2,
});
function providedNumber(value) {
  if ((typeof value !== 'number' && typeof value !== 'string') || String(value).trim() === '') return null;
  const result = Number(value);
  return Number.isFinite(result) ? result : null;
}
export function cashDisplayAmount(value) {
  const amount = providedNumber(value);
  return amount == null ? '—' : numberFormat.format(amount);
}
export function displayCount(value) {
  const count = providedNumber(value);
  return count == null || !Number.isInteger(count) || count < 0 ? '—' : count.toLocaleString('en-PH');
}
