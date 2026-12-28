// Values are integer centavos to avoid floating point rounding in a count.
export const PHP_DENOMINATIONS = [
  ['bill_1000', '₱1,000', 100000, 'Bills'], ['bill_500', '₱500', 50000, 'Bills'],
  ['bill_200', '₱200', 20000, 'Bills'], ['bill_100', '₱100', 10000, 'Bills'],
  ['bill_50', '₱50', 5000, 'Bills'], ['bill_20', '₱20', 2000, 'Bills'],
  ['coin_20', '₱20', 2000, 'Coins'], ['coin_10', '₱10', 1000, 'Coins'],
  ['coin_5', '₱5', 500, 'Coins'], ['coin_1', '₱1', 100, 'Coins'],
  ['coin_025', '25¢', 25, 'Coins'], ['coin_010', '10¢', 10, 'Coins'],
  ['coin_005', '5¢', 5, 'Coins'], ['coin_001', '1¢', 1, 'Coins'],
];
export function isPhysicalPHP(account) {
  return !!account && account.is_active !== false && account.requires_physical_count
    && ['cash_drawer', 'petty_cash', 'safe'].includes(account.account_type) && account.currency === 'PHP';
}
export function countPHP(inputs = {}) {
  const counts = {};
  let cents = 0;
  for (const [id, , value] of PHP_DENOMINATIONS) {
    const raw = inputs[id] ?? '';
    if (raw === '') continue;
    if (!/^\d{1,6}$/.test(String(raw))) return null;
    counts[id] = Number(raw);
    cents += counts[id] * value;
  }
  return Object.keys(counts).length ? { counts, total: (cents / 100).toFixed(2) } : null;
}
