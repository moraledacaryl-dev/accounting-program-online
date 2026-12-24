'use client';

import { useEffect, useState } from 'react';
import Link from 'next/link';
import {
  fetchPayrollIntegrationReceipt,
  fetchPayrollIntegrationReceipts,
} from '../../../lib/api';

const tabs = ['For Review', 'Ready to Post', 'Posted', 'Rejected', 'Errors', 'Already Applied'];

function money(value) {
  return Number(value || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

export default function PayrollIntegrationReviewPage() {
  const [status, setStatus] = useState('For Review');
  const [rows, setRows] = useState([]);
  const [openPayloadId, setOpenPayloadId] = useState(null);
  const [payloads, setPayloads] = useState({});
  const [error, setError] = useState('');

  async function load(nextStatus = status) {
    setError('');
    try {
      setRows(await fetchPayrollIntegrationReceipts(nextStatus));
    } catch (err) {
      setError(err.message || 'Could not load payroll receipts.');
    }
  }

  useEffect(() => { load(status); }, [status]);

  async function togglePayload(event, row) {
    const isOpen = event.currentTarget.open;
    setOpenPayloadId(isOpen ? row.id : null);
    if (isOpen && !payloads[row.id]) {
      try {
        const detail = await fetchPayrollIntegrationReceipt(row.id);
        setPayloads((prev) => ({ ...prev, [row.id]: detail.payload || detail.outcome || {} }));
      } catch (err) {
        setError(err.message || 'Could not load raw payload.');
      }
    }
  }

  return (
    <div className="stack payroll-integration-page">
      <section className="section payroll-integration-header">
        <div className="payroll-integration-header__copy">
          <div className="eyebrow">Staff & Payroll intake</div>
          <h1>Payroll Receipt History</h1>
          <p className="muted">Old receipts are kept for reference. A receipt marked Posted is not proof of a posted journal. Use Review Inbox for current Staff & Payroll payments.</p>
        </div>
        <div className="payroll-integration-header__actions">
          <span className="badge">{rows.length} in {status.toLowerCase()}</span>
          <Link href="/review-inbox" className="button-link">Open Review Inbox</Link>
          <button className="secondary" type="button" onClick={() => load()}>Refresh</button>
        </div>
      </section>

      {error ? <div className="error-text">{error}</div> : null}

      <section className="section payroll-integration-workspace">
        <div className="payroll-integration-tabs" role="group" aria-label="Payroll review status">
          {tabs.map((tab) => (
            <button
              key={tab}
              type="button"
              aria-pressed={status === tab}
              className={`payroll-integration-tab ${status === tab ? 'active' : ''}`}
              onClick={() => setStatus(tab)}
            >
              {tab}
            </button>
          ))}
        </div>

        <div className="table-wrap payroll-integration-table-wrap">
          <table className="table payroll-integration-table">
            <thead>
              <tr>
                <th>Source</th>
                <th>Event</th>
                <th>External ID</th>
                <th className="numeric">Amount</th>
                <th>Status</th>
                <th>Journal preview</th>
                <th>Evidence</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => {
                const preview = (row.outcome?.journal_preview || []).slice(0, 3);
                return (
                  <tr key={row.id}>
                    <td><strong>{row.external_source || '-'}</strong></td>
                    <td>{row.event_type || '-'}</td>
                    <td className="payroll-external-id">{row.external_id || '-'}</td>
                    <td className="numeric payroll-amount">PHP {money(row.amount)}</td>
                    <td><span className="badge">{row.status}</span></td>
                    <td className="payroll-preview-cell">
                      <div className="payroll-preview-lines">
                        {preview.length ? preview.map((line, idx) => (
                          <div key={idx} className="payroll-preview-line">
                            <span>{line.debit_account} → {line.credit_account}</span>
                            <strong>PHP {money(line.amount)}</strong>
                          </div>
                        )) : <span className="small muted">No journal preview supplied.</span>}
                      </div>
                      <details className="payroll-payload" open={openPayloadId === row.id} onToggle={(event) => togglePayload(event, row)}>
                        <summary>Source payload</summary>
                        <pre>{JSON.stringify(payloads[row.id] || {}, null, 2)}</pre>
                      </details>
                    </td>
                    <td>
                      <span className="small muted">Reference only</span>
                    </td>
                  </tr>
                );
              })}
              {!rows.length ? <tr><td colSpan="7" className="empty">No historical receipts in this status.</td></tr> : null}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
