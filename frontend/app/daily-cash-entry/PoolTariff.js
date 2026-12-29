import styles from './daily-cash.module.css';

const php = cents => '₱' + (cents / 100).toFixed(2);
const rates = price => `Adult ${php(price.adult_centavos)} · Child ${php(price.child_centavos)}`;

function cents(value) {
  if (!/^\d+(\.\d{1,2})?$/.test(value)) return null;
  const [whole, fraction = ''] = value.split('.');
  return Number(whole) * 100 + Number(fraction.padEnd(2, '0'));
}

export function PoolSettings({schedule, day, busy, save}) {
  function submit(event) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    save({
      previous_revision: schedule.revision,
      effective_from: fields.get('start'),
      adult_centavos: cents(fields.get('adult')),
      child_centavos: cents(fields.get('child')),
    });
  }
  return <section className={styles.card}>
    <h2>Pool admission rates</h2>
    <p>{schedule.current ? rates(schedule.current) + ' · From ' + schedule.current.effective_from : 'No rate in effect today.'}</p>
    {schedule.upcoming.map(price => <p key={price.revision}>From {price.effective_from} · {rates(price)}</p>)}
    <details>
      <summary>Set rates</summary>
      <form onSubmit={submit} className={styles.rateForm}>
        <p>Choose a Manila date. Changes apply only to new Pool Money receipts. Saving for the same date replaces that scheduled rate.</p>
        <fieldset className={styles.fields} disabled={busy}>
          <label className={styles.full}>Effective from<input name="start" type="date" min={day} required/></label>
          <label>Adult (PHP)<input name="adult" type="number" inputMode="decimal" min=".01" max="999999.99" step=".01" required placeholder="150.00"/></label>
          <label>Child (PHP)<input name="child" type="number" inputMode="decimal" min=".01" max="999999.99" step=".01" required placeholder="100.00"/></label>
        </fieldset>
        <button className="primary" disabled={busy}>Save rates</button>
      </form>
    </details>
  </section>;
}

export function PoolEstimate({price, adults, children, amount}) {
  if (!price) return <p className={styles.full}>No rate in effect. Use the original receipt.</p>;
  const ready = adults !== '' && children !== '' && Number(adults)+Number(children)>0;
  const expected = ready ? Number(adults)*price.adult_centavos + Number(children)*price.child_centavos : null;
  const actual = cents(amount);
  return <div className={styles.full}>
    <p>{rates(price)}</p>
    <strong aria-live="polite">{ready ? 'Standard total '+php(expected) : 'Enter both counts, including zero.'}</strong>
    {ready && actual !== null && actual !== expected && <>
      <label>Reason for difference<select key={actual < expected ? 'lower' : 'higher'} name="difference" required defaultValue="">
        <option value="">Choose a reason</option>
        {actual < expected && <option value="discount">Discount</option>}
        <option value="exception">Other exception</option>
      </select></label>
      <p>Explain the difference in the note. Record refunds separately against the original payment.</p>
    </>}
  </div>;
}

export function ReceiptPrice({row}) {
  const price = row.pool_tariff;
  if (!price) return null;
  return <span>{rates(price)} · Standard {php(price.expected_centavos)} · {{
    standard:'Rate matches', discount:'Discount reported', exception:'Exception reported'
  }[price.kind]}</span>;
}
