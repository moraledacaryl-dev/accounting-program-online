import { PHP_DENOMINATIONS, countPHP } from '../../lib/cashDenominations.mjs';

export default function PHPDenominationInputs({ inputs = {}, onChange }) {
  const result = countPHP(inputs);
  return <div className="card stack">
    <p className="small muted">Enter the number of pieces. Leave unused denominations blank. For an empty drawer, enter 0 on any denomination.</p>
    {['Bills', 'Coins'].map(group => <fieldset key={group} className="form-grid" style={{ border: 0, padding: 0, margin: 0 }}>
      <legend>{group}</legend>
      {PHP_DENOMINATIONS.filter(row => row[3] === group).map(([id, label]) =>
        <label key={id}>{label}<input aria-label={label + ' ' + group.toLowerCase() + ' pieces'}
          inputMode="numeric" pattern="[0-9]{0,6}" maxLength={6}
          value={inputs[id] ?? ''} onChange={e => onChange(id, e.target.value)} placeholder="0" />
        </label>)}
    </fieldset>)}
    <div aria-live="polite"><strong>Counted total: {result ? '₱' + Number(result.total).toLocaleString('en-PH', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : '—'}</strong></div>
  </div>;
}

export function PHPDenominationEvidence({ counts, label }) {
  if (!counts) return null;
  return <details><summary>{label} denomination breakdown</summary>
    <ul>{PHP_DENOMINATIONS.filter(([id]) => Object.hasOwn(counts,id)).map(([id, denomination,,group]) =>
      <li key={id}>{denomination} {group === 'Bills' ? 'bill' : 'coin'} × {counts[id]}</li>)}</ul>
  </details>;
}
