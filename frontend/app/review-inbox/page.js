'use client';

import { useEffect, useState } from 'react';
import Drawer from '../../components/ui/Drawer';
import {
  acceptIntegrationReviewItem,
  fetchIntegrationReviewPage,
  fetchIntegrationReviewItem,
  fetchIntegrationReviewSummary,
  rejectIntegrationReviewItem,
  retryIntegrationReviewItem,
} from '../../lib/api';
import { fetchFinancialAccounts } from '../../lib/cashflowApi';
import { useCurrentUser } from '../../lib/useCurrentUser';

const effectLabels = {
  cash_in: 'Cash In',
  cash_out: 'Cash Out',
  settlement: 'Settlement',
  journal_only: 'Journal Only',
  receivable: 'Receivable',
  payable: 'Payable',
  folio_charge: 'Folio Charge',
  reference_only: 'Reference',
};

const MONETARY_ACCOUNT_TYPES = new Set(['cash_drawer', 'petty_cash', 'safe', 'bank', 'ewallet']);

function eligibleMonetaryAccount(account, currency) {
  return account?.is_active === true
    && MONETARY_ACCOUNT_TYPES.has(String(account.account_type || '').trim().toLowerCase())
    && String(account.currency || 'PHP').toUpperCase() === String(currency || 'PHP').toUpperCase();
}

function formatMoney(item) {
  return Number(item.amount || 0).toLocaleString(undefined, {
    style: 'currency',
    currency: item.currency || 'PHP',
  });
}

function sourceInitials(value) {
  return String(value || '?').slice(0, 3);
}

function payrollDetails(item) {
  const payload = item?.payload || {};
  const run = payload.run || payload.payload?.run || {};
  const rows = payload.items || payload.payload?.items || [];
  const start = run.period_start || run.start_date || run.payroll_start || run.date_from || run.from_date || run.cutoff_start;
  const end = run.period_end || run.end_date || run.payroll_end || run.date_to || run.to_date || run.cutoff_end;
  const payment = run.payment_date || run.paid_at || run.paid_date || payload.payment_date;
  return { run, rows: Array.isArray(rows) ? rows : [], start, end, payment };
}

function roundedUpAmount(value) {
  return Math.ceil(Number(value || 0));
}

export default function ReviewInboxPage() {
  const { can, refresh, user } = useCurrentUser();
  const [items, setItems] = useState([]);
  const [summary, setSummary] = useState(null);
  const [accounts, setAccounts] = useState([]);
  const [selected, setSelected] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [filters, setFilters] = useState({ status: 'ready_for_review', source_app: '', financial_effect: '', q: '' });
  const [appliedFilters, setAppliedFilters] = useState({ status: 'ready_for_review', source_app: '', financial_effect: '', q: '' });
  const [refreshCount, setRefreshCount] = useState(0);
  const [page, setPage] = useState(1);
  const [pageInfo, setPageInfo] = useState({ page: 1, total: 0, total_pages: 0, page_size: 25, has_previous: false, has_next: false });

  useEffect(() => {
    // Ignore out-of-order responses when the reviewer changes filters quickly.
    let active = true;
    setLoading(true);
    setError('');
    setItems([]);
    Promise.all([
      fetchIntegrationReviewPage({ ...appliedFilters, page, page_size: 25 }),
      fetchIntegrationReviewSummary(),
      fetchFinancialAccounts().catch((err) => {
        if (err.status === 403) return [];
        throw err;
      }),
    ]).then(([result, resultSummary, financialAccounts]) => {
      if (!active) return;
      if (!result.items?.length && result.total > 0 && page > 1) {
        setPage((current) => Math.max(1, Math.min(current - 1, result.total_pages || 1)));
        return;
      }
      setItems(Array.isArray(result.items) ? result.items : []);
      setPageInfo(result);
      setSummary(resultSummary);
      setAccounts(Array.isArray(financialAccounts) ? financialAccounts : []);
    }).catch((err) => {
      if (!active) return;
      setItems([]);
      setSummary(null);
      setPageInfo((prev) => ({ ...prev, total: 0, total_pages: 0, has_next: false, has_previous: false }));
      setError(err.message || 'Failed to load Review Inbox.');
    }).finally(() => {
      if (active) setLoading(false);
    });
    return () => { active = false; };
  }, [appliedFilters, refreshCount, page]);

  function applyFilters(next = filters) {
    setSelected(null);
    setPage(1);
    setAppliedFilters({ ...next });
  }
  function refreshInbox() {
    setSelected(null);
    setRefreshCount((n) => n + 1);
  }
  const dirty = Object.keys(filters).some((key) => filters[key] !== appliedFilters[key]);

  const counts = summary?.by_status || {};
  const summaryAvailable = Number.isInteger(summary?.needs_review) && summary?.by_status && !Array.isArray(summary.by_status);
  const isCashReview = ['cash_in', 'cash_out', 'settlement'].includes(selected?.financial_effect);
  const eligibleAccounts = accounts.filter((account) => eligibleMonetaryAccount(account, selected?.currency));
  const selectedAccountValid = eligibleAccounts.some((account) => Number(account.id) === Number(selected?.proposed_account_id));
  const deliveryReview = selected?.delivery_reconciliation;
  const staffPurchase = selected?.source_entity_type === 'staff_supply_purchase';
  const ownerCodReview = !(selected?.proposed_links?.payment_mode === 'cod' || staffPurchase) || ['owner','admin'].includes(user?.role);
  const canAccept = selected?.status === 'ready_for_review' && !busy
    && (deliveryReview ? ownerCodReview && !!deliveryReview.can_link && selected.confirm_original_payment === true
      : Boolean(selected.transaction_date)
        && (!isCashReview || (selectedAccountValid && Boolean(String(selected.review_payment_method || '').trim()))));

  async function accept(item) {
    const cashEffect = ['cash_in', 'cash_out', 'settlement'].includes(item.financial_effect);
    if (item.delivery_reconciliation && !item.confirm_original_payment) return;
    if (!item.delivery_reconciliation && (!item.transaction_date || (cashEffect && (
      !accounts.some((account) => Number(account.id) === Number(item.proposed_account_id)
        && eligibleMonetaryAccount(account, item.currency))
      || !String(item.review_payment_method || '').trim()
    )))) {
      setError('Confirm the posting date, and for cash events the actual monetary account and payment method.');
      return;
    }
    setBusy(true);
    try {
      await acceptIntegrationReviewItem(item.id, {
        original_payable_id: item.delivery_reconciliation && item.confirm_original_payment ? item.delivery_reconciliation.original_payable_id || null : null,
        original_payment_id: item.delivery_reconciliation && item.confirm_original_payment ? item.delivery_reconciliation.original_transaction_id || null : null,
        account_id: item.proposed_account_id || null,
        actual_amount_paid: item.actual_amount_paid === '' || item.actual_amount_paid == null ? null : Number(item.actual_amount_paid),
        transaction_date: item.transaction_date,
        payment_method: item.review_payment_method?.trim() || undefined,
        notes: item.review_notes?.trim() || undefined,
        category: item.proposed_links?.category || 'Connected App',
      });
      setSelected(null);
      refreshInbox();
    } catch (err) {
      if (err.status === 403 && String(err.message).includes('review_inbox.act')) await refresh();
      setError(err.message || 'Acceptance failed.');
    } finally {
      setBusy(false);
    }
  }

  async function reject(item) {
    setBusy(true);
    try {
      await rejectIntegrationReviewItem(item.id, { reason: item.review_rejection_reason.trim() });
      setSelected(null);
      refreshInbox();
    } catch (err) {
      if (err.status === 403 && String(err.message).includes('review_inbox.act')) await refresh();
      setError(err.message || 'Rejection failed.');
    } finally {
      setBusy(false);
    }
  }

  async function retry(item) {
    setBusy(true);
    try {
      await retryIntegrationReviewItem(item.id, {});
      setSelected(null);
      refreshInbox();
    } catch (err) {
      setError(err.message || 'Retry failed.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack review-inbox-page">
      <section className="section page-header review-inbox-hero">
        <div>
          <div className="eyebrow">Integration review</div>
          <h1>Review Inbox</h1>
          <p className="muted">
            Review each external financial event once. Cash items enter Cash & Treasury; non-cash items become journals,
            payables, receivables, folio links, or accounting references.
          </p>
        </div>
        <button type="button" onClick={refreshInbox} disabled={loading}>Refresh inbox</button>
      </section>

      <section className="metric-grid review-metric-grid" aria-label="Review event counts">
        <div className="metric-card"><span>Needs review</span><strong>{summaryAvailable ? summary.needs_review : '—'}</strong></div>
        <div className="metric-card"><span>Accepted</span><strong>{summaryAvailable ? (counts.accepted ?? 0) : '—'}</strong></div>
        <div className="metric-card"><span>Failed validation</span><strong>{summaryAvailable ? (counts.validation_failed ?? 0) : '—'}</strong></div>
        <div className="metric-card"><span>Rejected</span><strong>{summaryAvailable ? (counts.rejected ?? 0) : '—'}</strong></div>
      </section>

      {summary?.by_source && Object.keys(summary.by_source).length > 0 && (
        <section className="section review-source-coverage" aria-label="Received integration events by source">
          <div className="section-title-row">
            <div><h2>Received events by application</h2>
              <p className="small muted">{summary.source_coverage_note || 'Counts reflect retained Accounting review items only, not live connection health.'}</p>
            </div>
          </div>
          <div className="review-source-coverage-grid">
            {Object.entries(summary.by_source).map(([source, values]) => (
              <button type="button" key={source} className="review-source-coverage-card unstyled-button"
                disabled={loading}
                onClick={() => { const next = { ...filters, source_app: source }; setFilters(next); applyFilters(next); }}>
                <strong>{source.replaceAll('_', ' ')}</strong>
                <span>{Number(values.needs_review || 0).toLocaleString()} needs review</span>
                <small>{Number(values.validation_failed || 0).toLocaleString()} failed · {Number(values.accepted || 0).toLocaleString()} accepted · {Number(values.total || 0).toLocaleString()} retained</small>
              </button>
            ))}
          </div>
        </section>
      )}

      <section className="section">
        <div className="section-title-row">
          <div>
            <h2>Financial intake queue</h2>
            <p className="small muted">Filter by source, effect, or status. Navigate all matching retained events, 25 per page.</p>
          </div>
          <button type="button" className="secondary" disabled={loading}
            onClick={() => { const next = { ...filters, status: 'validation_failed' }; setFilters(next); applyFilters(next); }}>
            Review failed validations
          </button>
        </div>

        <div className="review-inbox-toolbar">
          <select aria-label="Status" value={filters.status} onChange={(event) => setFilters({ ...filters, status: event.target.value })}>
            <option value="">All statuses</option>
            <option value="ready_for_review">Needs review</option>
            <option value="accepted">Accepted</option>
            <option value="validation_failed">Failed validation</option>
            <option value="rejected">Rejected</option>
          </select>
          <select aria-label="Source application" value={filters.source_app} onChange={(event) => setFilters({ ...filters, source_app: event.target.value })}>
            <option value="">All apps</option>
            <option value="pos">POS</option>
            <option value="inventory">Inventory</option>
            <option value="staff">Staff & Payroll</option>
            <option value="beds24">Beds24</option>
            <option value="operations">Operations</option>
          </select>
          <select aria-label="Financial effect" value={filters.financial_effect} onChange={(event) => setFilters({ ...filters, financial_effect: event.target.value })}>
            <option value="">All effects</option>
            {Object.entries(effectLabels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
          <input aria-label="Search review items" placeholder="Search source ID or payload" value={filters.q} onChange={(event) => setFilters({ ...filters, q: event.target.value })} />
          <button type="button" onClick={() => applyFilters()} disabled={loading}>Apply filters</button>
        </div>

        {dirty && <p className="small muted" role="status">Filters changed. Select Apply filters to update the queue.</p>}
        {loading && <p className="small muted" role="status">Refreshing the filtered review queue…</p>}
        {error ? <p className="error-text" role="alert">{error}</p> : null}

        <div className="table-wrap">
          <table className="table review-inbox-table">
            <thead>
              <tr><th>Received</th><th>Source</th><th>Financial effect</th><th>Amount</th><th>Suggested result</th><th>Status</th><th>Action</th></tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr key={item.id}>
                  <td>{item.created_at?.slice(0, 16).replace('T', ' ') || '-'}</td>
                  <td>
                    <div className="review-source">
                      <span className="review-source__mark">{sourceInitials(item.source_app)}</span>
                      <span><strong>{item.source_app}</strong><span className="small muted" style={{ display: 'block' }}>{item.source_event_id}</span></span>
                    </div>
                  </td>
                  <td><span className="badge">{effectLabels[item.financial_effect] || item.financial_effect}</span></td>
                  <td className="review-amount">{formatMoney(item)}</td>
                  <td>{item.proposed_account_name || (item.accepted_journal_entry_id && 'Journal') || (item.accepted_receivable_id && 'Receivable') || (item.accepted_payable_id && 'Payable') || 'Review required'}</td>
                  <td><span className={`review-status review-status--${item.status}`}>{String(item.status || '').replaceAll('_', ' ')}</span></td>
                  <td><button type="button" className="secondary" onClick={() => setSelected(item)}>Review</button></td>
                </tr>
              ))}
              {!items.length && !loading && !error ? <tr><td colSpan="7" className="muted">No items match the filters.</td></tr> : null}
              {loading ? <tr><td colSpan="7" className="muted">Loading review events…</td></tr> : null}
            </tbody>
          </table>
        </div>
        <nav className="review-pagination" aria-label="Review Inbox pages">
          <span className="small muted" role="status">
            {loading ? 'Loading page…' : error ? 'Page unavailable' :
              pageInfo.total > 0
                ? 'Showing ' + ((page - 1) * pageInfo.page_size + 1) + '–' +
                  Math.min(page * pageInfo.page_size, pageInfo.total) + ' of ' +
                  pageInfo.total.toLocaleString('en-PH') + ' matching events'
                : 'No matching events'}
          </span>
          <div className="row wrap">
            <button type="button" className="secondary" disabled={loading || busy || !pageInfo.has_previous}
              onClick={() => setPage((n) => Math.max(1, n - 1))}>Previous</button>
            <span className="small muted">Page {page} of {Math.max(1, pageInfo.total_pages || 1)}</span>
            <button type="button" className="secondary" disabled={loading || busy || !pageInfo.has_next}
              onClick={() => setPage((n) => n + 1)}>Next</button>
          </div>
        </nav>
      </section>

      <Drawer
        open={!!selected}
        onClose={() => setSelected(null)}
        title={deliveryReview ? staffPurchase ? 'Staff purchase follow-up' : 'Expected delivery reconciliation' : selected?.source_event_id || 'Review item'}
        description={deliveryReview ? 'Review original evidence only. No new financial posting.' : selected ? `Review the ${selected.source_app} event before it enters accounting.` : ''}
        size="large"
        footer={selected ? (
          <div className="row wrap">
            {selected.status === 'ready_for_review' && can('review_inbox.act') ? (
              <>
                <button type="button" disabled={!canAccept} onClick={() => accept(selected)}>{busy ? 'Processing…' : deliveryReview ? staffPurchase ? (selected.proposed_links?.payment_mode==='staff_paid' ? 'Link existing reimbursement' : 'Link existing payable') : 'Link original payment' : 'Accept into accounting'}</button>
                {!deliveryReview && <button type="button" className="danger" disabled={busy || !selected.review_rejection_reason?.trim()} onClick={() => reject(selected)}>Reject</button>}
              </>
            ) : null}
            {['validation_failed', 'rejected'].includes(selected.status) && can('integrations.manage') ? <button type="button" disabled={busy} onClick={() => retry(selected)}>Retry processing</button> : null}
          </div>
        ) : null}
      >
        {selected ? (
          <div className="stack">
            <div className="review-detail-summary">
              <div>
                <strong>{deliveryReview ? (staffPurchase ? 'Staff purchase · owner follow-up' : 'Expected delivery · payment reference only') : effectLabels[selected.financial_effect] || selected.financial_effect}</strong>
                <span className="small muted">Entity: {selected.source_entity_type} {selected.source_entity_id || ''}</span>
              </div>
              <div className="review-detail-amount">{formatMoney(selected)}</div>
            </div>

            {(selected.validation?.errors?.length || selected.validation?.warnings?.length) ? (
              <section className="review-validation-findings" aria-label="Intake validation findings">
                <strong>Intake validation findings</strong>
                <p className="small muted">These were recorded when Accounting received the event. The server rechecks its financial rules on acceptance.</p>
                {(selected.validation.errors || []).map((message, index) => <p key={`error-${index}`} className="error-text">{message}</p>)}
                {(selected.validation.warnings || []).map((message, index) => <p key={`warning-${index}`} className="small">{message}</p>)}
              </section>
            ) : null}

            {deliveryReview ? <section className="review-routing-card" aria-label="Original payment reconciliation">
              <strong>{staffPurchase ? (selected.proposed_links?.payment_mode==='staff_paid' ? 'Staff paid · reimbursement review' : 'Supplier unpaid · invoice review') : ['linked_original_payment','linked_cod_payment','linked_cod_receipt'].includes(deliveryReview.status) ? 'Original payment linked' : 'Original payment review'}</strong>
              <p>{deliveryReview.message}</p>
              {staffPurchase && <p className="small muted">This proposal cannot post a payment, reimbursement, or payable.</p>}
              {selected.proposed_links?.accepted_value != null && <p>Accepted receipt value: {formatMoney({amount:selected.proposed_links.accepted_value,currency:selected.currency})}</p>}
              {staffPurchase && <div className="stack"><p>Reported amount: {formatMoney({amount:deliveryReview.reported_amount,currency:selected.currency})}</p><p>Receipt / invoice: {deliveryReview.receipt_reference}</p>{selected.proposed_links?.supplier_name && <p>Supplier: {selected.proposed_links.supplier_name}</p>}<p className="small">Owner approved this for follow-up, not for posting or reimbursement.</p><p>Staff: {selected.payload?.data?.submitted_by_name || 'Not supplied'}{deliveryReview.recorded_beneficiary && <> · Accounting recipient: {deliveryReview.recorded_beneficiary}</>}</p></div>}
              {deliveryReview.payment_reference && <p>Original payment reference: {deliveryReview.payment_reference}</p>}
              {deliveryReview.original_transaction_id && <div className="stack">
                <p>Accounting payment #{deliveryReview.original_transaction_id} · {deliveryReview.original_payment_date || 'Date unavailable'}</p>
                <p>Original paid: {formatMoney({amount:deliveryReview.original_amount,currency:selected.currency})}</p>
                <p>Remaining to reconcile: {formatMoney({amount:staffPurchase ? deliveryReview.remaining_to_review : deliveryReview.unallocated_after_receipt,currency:selected.currency})}</p>
              </div>}
              {deliveryReview.original_payable_id && <div className="stack">
                <p>Existing supplier payable #{deliveryReview.original_payable_id} · {deliveryReview.existing_payable_status}</p>
                <p>Invoice value: {formatMoney({amount:deliveryReview.original_amount,currency:selected.currency})}</p>
                <p>Recorded paid: {formatMoney({amount:deliveryReview.existing_amount_paid,currency:selected.currency})}</p>
                <p>Outstanding: {formatMoney({amount:deliveryReview.existing_balance_due,currency:selected.currency})}</p>
              </div>}
              {staffPurchase && <div className="stack">
                <p className="small muted">Find existing source-linked record: {deliveryReview.source_reference}</p>
                <a className="secondary" href={deliveryReview.workbench==='cash_ledger'?'/cashflow?tab=ledger':'/cashflow/payables'} target="_blank" rel="noopener noreferrer">{deliveryReview.workbench==='cash_ledger'?'Review existing payments in Cash Ledger ↗':'Review existing supplier bills in Payables ↗'}</a>
                <p className="small muted">Opening the workbench does not authorize or prefill a new payment. Return and refresh after the original record is independently verified.</p>
              </div>}
              {deliveryReview.linked_review_id && <button type="button" className="secondary" onClick={async()=>{try{setSelected(await fetchIntegrationReviewItem(deliveryReview.linked_review_id));}catch(err){setError(err.message||'Original source review not available.');}}}>Open original source review #{deliveryReview.linked_review_id}</button>}
              {deliveryReview.refund_reference && <p>Reported actual refund reference: {deliveryReview.refund_reference} · {formatMoney({amount:deliveryReview.refund_amount,currency:selected.currency})} (review only)</p>}
              {deliveryReview.existing_refund_transaction_id && <p>Existing Accounting refund #{deliveryReview.existing_refund_transaction_id} (review only)</p>}
              {!staffPurchase && deliveryReview.workbench==='cash_ledger' && <a className="secondary" href="/cashflow?tab=ledger" target="_blank" rel="noopener noreferrer">Review existing refund in Cash Ledger ↗</a>}
              {deliveryReview.stock_document_id && <p className="small muted">Linked Inventory stock document: {deliveryReview.stock_document_id}</p>}
              {deliveryReview.refund_review_required && <p className="small">Partial or rejected receipt: verify remaining deliveries or a separate refund. Nothing is refunded or expensed automatically.</p>}
              {selected.proposed_links?.cod_amount_due != null && <p>COD due (review only): {formatMoney({amount:selected.proposed_links.cod_amount_due,currency:selected.currency})}</p>}
              {selected.proposed_links?.actual_amount != null && <p>Reported COD payment: {formatMoney({amount:selected.proposed_links.actual_amount,currency:selected.currency})}</p>}
              {!ownerCodReview && <p className="small">Owner authorization is required for COD or staff-purchase reconciliation.</p>}
              {ownerCodReview && deliveryReview.can_link && can('review_inbox.act') && <label style={{display:'flex',flexDirection:'row',alignItems:'center',justifyContent:'flex-start',gap:12,padding:'12px 0',textAlign:'left'}}>
                <input type="checkbox" style={{width:22,height:22,flex:'0 0 22px'}} checked={!!selected.confirm_original_payment} onChange={event => setSelected({...selected,confirm_original_payment:event.target.checked})}/>
                <span>{staffPurchase ? selected.proposed_links?.payment_mode==='staff_paid' ? 'I verified this is the original business reimbursement to the named staff member.' : 'I verified this is the original supplier invoice and existing payable.' : 'I verified this is the original paid order and payment evidence.'}</span>
              </label>}
              {!deliveryReview.can_link && selected.status==='ready_for_review' && <p className="small">{staffPurchase ? 'Keep this proposal pending until an independently verified existing record is available, and do not create another payment or payable from this review.' : 'Keep this item pending while investigating. Refresh inbox after the original payment is correctly recorded.'}</p>}
              {can('review_inbox.act') && <label>Review note<input value={selected.review_notes || ''} onChange={e=>setSelected({...selected,review_notes:e.target.value})}/></label>}
            </section> : null}
            {!deliveryReview && (can('review_inbox.act') ? <div className="review-routing-card">
              <strong>Acceptance result</strong>
              <p className="small muted">
                Cash and settlement events create one Money Transaction. Journal-only events create a journal entry.
                Receivable and payable events create an open balance. Folio and reference effects retain their source link.
              </p>
              {selected.status === 'ready_for_review' ? (
                <label>
                  Accounting posting date (required)
                  <input type="date" value={selected.transaction_date || ''}
                    onChange={(event) => setSelected({ ...selected, transaction_date: event.target.value })} />
                  <span className="small muted">Use the documented transaction date; the current date is not filled in automatically.</span>
                </label>
              ) : null}
              {isCashReview ? (
                <>
                  <label>
                    Financial account (required)
                    <select aria-label="Financial account" value={selectedAccountValid ? selected.proposed_account_id : ''}
                      onChange={(event) => setSelected({ ...selected, proposed_account_id: Number(event.target.value) || null })}>
                      <option value="">Select the actual receiving or paying account</option>
                      {eligibleAccounts.map((account) => <option key={account.id} value={account.id}>{account.name}</option>)}
                    </select>
                  </label>
                  {selected.proposed_account_id && !selectedAccountValid ? (
                    <p className="error-text" role="status">The previously proposed account is unavailable, inactive, nonmonetary, or uses a different currency. Select a valid account supported by evidence.</p>
                  ) : null}
                  <label>
                    Verified payment method (required)
                    <input aria-label="Verified payment method" type="text" value={selected.review_payment_method || ''}
                      placeholder="e.g. cash, bank_transfer, gcash" autoComplete="off"
                      onChange={(event) => setSelected({ ...selected, review_payment_method: event.target.value })} />
                  </label>
                  {selected.proposed_links?.payment_method ? (
                    <p className="small muted">Source suggested: {selected.proposed_links.payment_method}. Verify against the original evidence before entering the method above.</p>
                  ) : null}
                </>
              ) : null}
              {selected.status === 'ready_for_review' ? (
                <>
                  <label>
                    Review notes or evidence reference (optional)
                    <input aria-label="Review notes" type="text" value={selected.review_notes || ''}
                      onChange={(event) => setSelected({ ...selected, review_notes: event.target.value })} />
                  </label>
                  <label>
                    Rejection reason (required to reject)
                    <input aria-label="Rejection reason" type="text" value={selected.review_rejection_reason || ''}
                      onChange={(event) => setSelected({ ...selected, review_rejection_reason: event.target.value })} />
                  </label>
                </>
              ) : null}
              {selected.source_app === 'staff' && selected.financial_effect === 'cash_out' && selected.source_event_id?.endsWith(':Paid') ? (
                <div className="stack" style={{ gap: '0.5rem' }}>
                  {(() => {
                    const details = payrollDetails(selected);
                    const roundedTotal = details.rows.reduce((sum, employee) => sum + roundedUpAmount(employee.net_pay), 0);
                    return (
                      <>
                        <div className="review-detail-summary">
                          <div><strong>Payroll period</strong><span className="small muted">{details.start || 'Not supplied'} → {details.end || 'Not supplied'}</span></div>
                          <div><strong>Source payment date</strong><span className="small muted">{details.payment || 'Not supplied'}</span></div>
                        </div>
                        {details.rows.length ? (
                          <div>
                            <strong>Employee round-up preview</strong>
                            <p className="small muted">Automatically rounds each employee's exact net pay up to the next whole peso. Payslips remain exact.</p>
                            <div className="table-wrap">
                              <table className="table">
                                <thead><tr><th>Employee</th><th>Exact net</th><th>Rounded up</th><th>Difference</th></tr></thead>
                                <tbody>
                                  {details.rows.map((employee, index) => {
                                    const exact = Number(employee.net_pay || 0);
                                    const rounded = roundedUpAmount(exact);
                                    return (
                                      <tr key={employee.id || employee.employee_id || index}>
                                        <td>{employee.full_name || employee.employee_name || employee.employee_code || `Employee ${index + 1}`}</td>
                                        <td>{exact.toLocaleString(undefined, { style: 'currency', currency: selected.currency || 'PHP' })}</td>
                                        <td>{rounded.toLocaleString(undefined, { style: 'currency', currency: selected.currency || 'PHP' })}</td>
                                        <td>{(rounded - exact).toLocaleString(undefined, { style: 'currency', currency: selected.currency || 'PHP', signDisplay: 'always' })}</td>
                                      </tr>
                                    );
                                  })}
                                </tbody>
                              </table>
                            </div>
                            <button type="button" className="secondary" onClick={() => setSelected({ ...selected, actual_amount_paid: roundedTotal.toFixed(2) })}>
                              Use employee-by-employee rounded total ({roundedTotal.toLocaleString(undefined, { style: 'currency', currency: selected.currency || 'PHP' })})
                            </button>
                          </div>
                        ) : <p className="small muted">Employee-level payroll rows were not supplied with this event, so automatic per-employee rounding is unavailable.</p>}
                      </>
                    );
                  })()}
                  <p className="small muted">
                    This one review settles the matching approved payroll liability, so you do not need to process a separate Approved row.
                  </p>
                  <label>
                    Actual amount paid
                    <input
                      type="number"
                      min={Number(selected.amount || 0).toFixed(2)}
                      step="0.01"
                      placeholder={Number(selected.amount || 0).toFixed(2)}
                      value={selected.actual_amount_paid ?? ''}
                      onChange={(event) => setSelected({ ...selected, actual_amount_paid: event.target.value })}
                    />
                  </label>
                  <p className="small muted">
                    Exact payroll remains {formatMoney(selected)}. Enter the amount actually handed or transferred only when you rounded the payment; Accounting records the difference without changing Staff & Payroll or the payslip.
                  </p>
                  {selected.actual_amount_paid ? (
                    <p className="small">
                      Rounding difference: {(Number(selected.actual_amount_paid) - Number(selected.amount || 0)).toLocaleString(undefined, { style: 'currency', currency: selected.currency || 'PHP', signDisplay: 'always' })}
                    </p>
                  ) : null}
                </div>
              ) : null}
            </div> : (
              <div className="review-routing-card">
                <strong>Read-only review</strong>
                <p className="small muted">Review Inbox approval permission is required to accept or reject this event.</p>
              </div>
            ))}

            {deliveryReview ? <details>
              <summary>Original source evidence (technical details)</summary>
              <pre className="review-payload">{JSON.stringify(selected.payload || {}, null, 2)}</pre>
            </details> : <div>
              <strong>Source payload</strong>
              <pre className="review-payload">{JSON.stringify(selected.payload || {}, null, 2)}</pre>
            </div>}
          </div>
        ) : null}
      </Drawer>
    </div>
  );
}
