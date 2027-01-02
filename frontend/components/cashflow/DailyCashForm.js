import AccountSelector from './AccountSelector';
import CashVarianceBadge from './CashVarianceBadge';
import PHPDenominationInputs from './PHPDenominationInputs';
import { countPHP, isPhysicalPHP } from '../../lib/cashDenominations.mjs';
import { shouldPreventEnterSubmit } from '../../lib/formBehavior';

function money(value) {
  return Number(value || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

export default function DailyCashForm({ accounts = [], form, setForm, preview = null, onSubmit }) {
  const physical = isPhysicalPHP(accounts.find(a => String(a.id) === String(form.financial_account_id)));
  const byPieces = physical && form.count_mode === 'pieces';
  const result = countPHP(form.denomination_inputs);
  const valid = byPieces ? !!result : form.actual_counted !== '' && Number.isFinite(Number(form.actual_counted));
  function changeMode(mode) {
    setForm(f => ({ ...f, count_mode: mode, denomination_inputs: {}, actual_counted: '', denomination_counts: null }));
  }
  function changePiece(id, value) {
    setForm(f => {
      const inputs = { ...(f.denomination_inputs || {}), [id]: value };
      const next = countPHP(inputs);
      return { ...f, denomination_inputs: inputs, actual_counted: next?.total ?? '', denomination_counts: next?.counts ?? null };
    });
  }
  return (
    <form
      onSubmit={event => { if (!valid) { event.preventDefault(); return; } onSubmit(event); }}
      className="stack"
      onKeyDown={(event) => shouldPreventEnterSubmit(
        event,
        () => !!(
          Number(form.financial_account_id || 0) > 0
          && !!form.reconciliation_date
          && valid
        ),
      )}
    >
      <div className="form-grid">
        <AccountSelector
          label="Account"
          required
          accounts={accounts}
          value={form.financial_account_id}
          onChange={(value) => setForm((f) => ({ ...f, financial_account_id: value, count_mode: 'manual', denomination_inputs: {}, denomination_counts: null, actual_counted: f.count_mode === 'pieces' ? '' : f.actual_counted }))}
        />
        <label>
          Date
          <input required type="date" value={form.reconciliation_date} onChange={(e) => setForm((f) => ({ ...f, reconciliation_date: e.target.value }))} />
        </label>
        <label>
          Shift
          <input value={form.shift_name} onChange={(e) => setForm((f) => ({ ...f, shift_name: e.target.value }))} placeholder="Day / Night" />
        </label>
        {physical && <label>
          Count method
          <select value={byPieces ? 'pieces' : 'manual'} onChange={e => changeMode(e.target.value)}>
            <option value="manual">Enter total</option>
            <option value="pieces">Count bills and coins</option>
          </select>
        </label>}
        <label>
          Counted Amount
          <input required type="number" step="0.01" readOnly={byPieces} value={form.actual_counted} onChange={(e) => setForm((f) => ({ ...f, actual_counted: e.target.value }))} />
        </label>
        <label>
          Status
          <select value={form.status} onChange={(e) => setForm((f) => ({ ...f, status: e.target.value }))}>
            <option value="open">Open</option>
            <option value="counted">Counted</option>
            <option value="discrepancy_flagged">Difference needs review</option>
          </select>
        </label>
      </div>
      <p className="small muted">Save the count here. A different named user reviews or closes it in Approvals.</p>
      {byPieces && <PHPDenominationInputs inputs={form.denomination_inputs} onChange={changePiece}/>}
      {preview && (
        <div className="card">
          <div className="row wrap">
            <span className="small muted">Opening: P{money(preview.opening_balance)}</span>
            <span className="small muted">Expected In: P{money(preview.expected_in)}</span>
            <span className="small muted">Expected Out: P{money(preview.expected_out)}</span>
            <span className="small muted">Expected: P{money(preview.expected_closing)}</span>
            <CashVarianceBadge variance={preview.variance} />
          </div>
        </div>
      )}
      <label>
        Notes
        <textarea value={form.notes} onChange={(e) => setForm((f) => ({ ...f, notes: e.target.value }))} />
      </label>
      <button type="submit" disabled={!valid}>Save Count</button>
    </form>
  );
}
