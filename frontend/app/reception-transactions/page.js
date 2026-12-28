'use client';

import { useEffect, useState } from 'react';
import styles from './drawer.module.css';
import { request } from '../../lib/api';
import { useAppShell } from '../../components/app-shell/AppShellContext';

const rows = [
  ['Opening ledger balance', 'opening_ledger'],
  ['Posted money in', 'money_in'],
  ['Posted money out', 'money_out'],
  ['Transfers in', 'transfer_in'],
  ['Transfers out', 'transfer_out'],
  ['Expected ledger cash', 'expected_cash'],
  ['Closed physical cash count', 'counted_cash'],
  ['Closed variance', 'variance'],
];

// An invalid response must fail closed, rather than crash the screen or
// render ambiguous balances. The server remains the source of authority.
function validDrawerSummary(data) {
  if (!data || typeof data !== 'object' || data.currency !== 'PHP' ||
      typeof data.business_date !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(data.business_date) ||
      !['missing', 'open', 'counted', 'reviewed', 'discrepancy_flagged', 'reversed', 'closed', 'ambiguous', 'unavailable'].includes(data.reconciliation_status)) return false;
  const amount = value => typeof value === 'string' && /^-?\d+\.\d{4}$/.test(value);
  return rows.every(([, key]) => key === 'counted_cash' || key === 'variance'
    ? data[key] === null || amount(data[key]) : amount(data[key]));
}

const workflows = [
  ['counts', '/cash-custody', 'Open or close a cash box'],
  ['cash', '/daily-cash-entry', 'Record a cash receipt'],
  ['online', '/reception-payments', 'Report an online payment'],
];

function DrawerView({ operator }) {
  const [summary, setSummary] = useState(null);
  const [status, setStatus] = useState('Loading');
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    let active = true;
    let controller;
    async function load() {
      controller?.abort();
      controller = new AbortController();
      const current = controller;
      setSummary(null);
      setStatus('Loading');
      if (document.hidden) { setStatus('Refresh to view'); return; }
      try {
        const data = await request('/reception-transactions/daily-drawer-summary', { signal: current.signal, headers: {'X-Reception-Operator': String(operator)} });
        if (!validDrawerSummary(data)) throw new Error('Invalid drawer summary');
        if (active && !current.signal.aborted) { setSummary(data); setStatus('Ready'); }
      } catch (error) {
        if (active && !current.signal.aborted) {
          setStatus(error.status === 409 ? 'Account changed. Reopen Reception Transactions.' : error.status === 403 ? 'Access restricted' : 'Unavailable');
        }
      }
    }
    void load();
    const timer = setInterval(load, 60_000);
    const restore = event => { if (event.persisted) void load(); };
    window.addEventListener('pageshow', restore);
    document.addEventListener('visibilitychange', load);
    return () => {
      active = false;
      controller?.abort();
      clearInterval(timer);
      window.removeEventListener('pageshow', restore);
      document.removeEventListener('visibilitychange', load);
    };
  }, [refresh, operator]);
  const links = workflows.filter(([key]) => Array.isArray(summary?.workflows) && summary.workflows.includes(key));
  return (
    <section className={`section ${styles.drawer}`}>
      <h1>Reception Transactions</h1>
      <p className="muted">Reception Drawer · Manila business day · Read-only summary</p>
      <div className={styles.refresh}><button type="button" onClick={() => setRefresh(value => value + 1)}>Refresh drawer</button>
      <p role="status">{status === 'Ready' ? 'Current ledger summary' : status}</p></div>
      {links.length > 0 && <nav aria-label="Reception tasks" className={styles.tasks}>
        {links.map(([key, href, label]) => <a className="button" key={key} href={href}>{label}</a>)}
      </nav>}
      {summary && <div className="card">
        <h2>{summary.business_date}</h2>
        <dl>{rows.map(([label, key]) => <div key={key}><dt>{label}</dt><dd>{summary[key] == null ? 'Unavailable' : 'PHP ' + summary[key]}</dd></div>)}</dl>
        <p>Reconciliation: {summary.reconciliation_status.replaceAll('_', ' ')}</p>
        <p>Ledger totals include transfers. Check receipts for collections and count the cash separately.</p>
      </div>}
      <p>Switch back to the Reception tab to continue.</p>
    </section>
  );
}

export default function ReceptionTransactionsPage() {
  const { user } = useAppShell();
  return user?.id ? <DrawerView key={user.id} operator={user.id} /> : null;
}
