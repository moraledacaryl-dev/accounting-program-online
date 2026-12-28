
'use client';

import { useEffect, useRef, useState } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import AccountLedgerTable from '../../components/cashflow/AccountLedgerTable';
import MoneyInForm from '../../components/cashflow/MoneyInForm';
import MoneyOutForm from '../../components/cashflow/MoneyOutForm';
import TransferForm from '../../components/cashflow/TransferForm';
import DailyCashForm from '../../components/cashflow/DailyCashForm';
import {
  approveMoneyTransaction, approveReconciliation, approveTransfer, cancelMoneyTransaction, cancelTransfer, closeReconciliation,
  createMoneyTransaction, createReconciliation, createTransfer, fetchCashLedger, fetchCashflowSummary, fetchFinancialAccounts,
  fetchMoneyTransaction, fetchMoneyTransactions, fetchReconciliations, fetchTransfers, reverseMoneyTransaction, reverseReconciliation, reverseTransfer,
  updateFinancialAccount, fetchCashflowTemplates,
} from '../../lib/cashflowApi';
import { fetchModuleTaxonomy } from '../../lib/api';
import { todayISO } from './shared';
import { cashDisplayAmount, displayCount } from '../../lib/financePresentation';
import { useAppShell } from '../../components/app-shell/AppShellContext';

const TABS = ['overview', 'ledger', 'transfers', 'close', 'settings'];
const TAB_LABELS = { overview: 'Cash Overview', ledger: 'Cash Ledger', transfers: 'Transfers', close: 'Daily Close & Reconciliation', settings: 'Cash Settings' };
const TAB_TITLES = { overview: 'Cash & Treasury', ledger: 'Cash Ledger', transfers: 'Transfers', close: 'Daily Close', settings: 'Money account settings' };
const EMPTY_TX = { transaction_date: todayISO(), transaction_at: '', direction: 'in', financial_account_id: '', module: 'finance', category: '', subcategory: '', level3_item: '', amount: '', payment_method: 'cash', reference_no: '', counterparty_name: '', notes: '', linked_record_type: '', linked_record_id: '', receivable_id: '', payable_id: '', bir_include: false, status: 'posted', auto_post_accounting: false, allow_overdraw: false };
const EMPTY_TRANSFER = { transfer_date: todayISO(), transfer_at: '', from_account_id: '', to_account_id: '', amount: '', reference_no: '', notes: '', status: 'posted', auto_post_accounting: false, allow_overdraw: false };

function badge(status) { return <span className={`badge status-${String(status || '').toLowerCase().replaceAll(' ', '-')}`}>{status || '-'}</span>; }
function Drawer({ title, children, onClose }) { return <div className="workspace-drawer-backdrop" onClick={onClose}><aside className="workspace-drawer" onClick={(e)=>e.stopPropagation()}><div className="workspace-drawer-head"><div><div className="eyebrow">Cash & Treasury</div><h2>{title}</h2></div><button className="secondary" onClick={onClose}>Close</button></div><div className="workspace-drawer-body">{children}</div></aside></div>; }

export default function CashTreasuryPage() {
  const router = useRouter(); const search = useSearchParams();
  // Display only the actions already permitted by the existing server checks.
  // This does not establish a named Reception drawer scope or new grants.
  const { can, user } = useAppShell();
  const canReceive = can('cashflow.money_in');
  const canPay = can('cashflow.money_out');
  const canTransfer = can('cashflow.transfers');
  const canReconcile = can('cashflow.reconcile');
  const canReverse = can('money.reverse');
  const requested = search.get('tab'); const tab = TABS.includes(requested) ? requested : 'overview';
  const [accounts, setAccounts] = useState([]);
  const activeAccounts = accounts.filter(account=>account.is_active !== false);
  const [accountChanging, setAccountChanging] = useState(false);
  const [retireConfirm, setRetireConfirm] = useState(null);
  const accountMutation = useRef(false);
  const [summary, setSummary] = useState(null); const [transactions, setTransactions] = useState([]);
  const [transfers, setTransfers] = useState([]); const [reconciliations, setReconciliations] = useState([]); const [templates, setTemplates] = useState([]);
  const [selectedAccount, setSelectedAccount] = useState(null); const [ledger, setLedger] = useState(null); const [detail, setDetail] = useState(null);
  const ledgerRequest = useRef(0);
  const [drawer, setDrawer] = useState(''); const [error, setError] = useState(''); const [busy, setBusy] = useState(false);
  const [taxonomy, setTaxonomy] = useState({}); const [txForm, setTxForm] = useState(EMPTY_TX); const [transferForm, setTransferForm] = useState(EMPTY_TRANSFER);
  const [countForm, setCountForm] = useState(null);
  const [filters, setFilters] = useState({ start_date: '', end_date: '', direction: '', module: '', status: '', payment_method: '', category: '', q: '', sort: 'desc' });
  const action = search.get('action');
  const deniedAction = (action === 'money-in' && !canReceive) || (action === 'money-out' && !canPay) || (action === 'transfer' && !canTransfer);
  const canActOnDetail = detail?.direction === 'in' ? canReceive : detail?.direction === 'out' ? canPay : false;
  function openMoney(direction) {
    if (direction === 'in' ? !canReceive : !canPay) return;
    setTxForm({...EMPTY_TX, direction, financial_account_id: tab === 'ledger' && activeAccounts.some(a=>a.id===selectedAccount?.id) ? selectedAccount.id : ''});
    setDrawer(direction === 'in' ? 'money-in' : 'money-out');
  }

  async function loadBase() {
    setError('');
    try {
      const [a,s,t,tr,r,tpl,tax] = await Promise.all([fetchFinancialAccounts({only_active:false}), fetchCashflowSummary({date:todayISO()}), fetchMoneyTransactions({limit:200}), fetchTransfers({limit:100}), fetchReconciliations({limit:100}), fetchCashflowTemplates({active_only:false}), fetchModuleTaxonomy('finance').catch(()=>({}))]);
      setAccounts(a||[]); setSummary(s); setTransactions(t||[]); setTransfers(tr||[]); setReconciliations(r||[]); setTemplates(tpl||[]); setTaxonomy(tax||{});

    } catch(e){ setSummary(null); setError(e.message || 'Failed to load Cash & Treasury.'); }
  }
  async function changeMainSafe(account, confirmed = false) {
    if (user?.role !== 'owner' || account.code !== 'SAFE-MAIN' || account.account_type !== 'safe' || accountMutation.current) return;
    const retiring = account.is_active === true;
    if (retiring && !confirmed) { setRetireConfirm(account.id); return; }
    accountMutation.current = true; setAccountChanging(true); setError('');
    try {
      await updateFinancialAccount(account.id,{is_active:!retiring});
      await loadBase();
    } catch(e) { setError(e.message || 'Could not change Main Safe.'); }
    finally { accountMutation.current = false; setAccountChanging(false); setRetireConfirm(null); }
  }
  async function loadLedger(account=selectedAccount, filterOverride=null) {
    const requestId = ++ledgerRequest.current;
    // Never label a previously loaded account ledger as the newly selected account.
    setLedger(null);
    setError('');
    try {
      const activeFilters=filterOverride||filters;
      const result = await fetchCashLedger({...activeFilters,account_id:account?.id||'',include_reconciliations:true,limit:1000});
      if (requestId === ledgerRequest.current) setLedger(result);
    } catch(e){if (requestId === ledgerRequest.current) setError(e.message||'Failed to load ledger.');}
  }
  useEffect(()=>{loadBase();},[]);
  useEffect(()=>{
    if (deniedAction) { setDrawer(''); return; }
    if (action==='money-in' && canReceive){setTxForm({...EMPTY_TX,direction:'in'});setDrawer('money-in');}
    if (action==='money-out' && canPay){setTxForm({...EMPTY_TX,direction:'out'});setDrawer('money-out');}
    if (action==='transfer' && canTransfer) setDrawer('transfer');
  },[action, deniedAction, canReceive, canPay, canTransfer]);
  useEffect(()=>{ if(tab==='ledger') loadLedger(selectedAccount); else ++ledgerRequest.current; },[tab, selectedAccount]);
  function chooseTab(next){setDrawer(''); if (next !== 'ledger') ++ledgerRequest.current;router.push(`/cashflow?tab=${next}`,{scroll:false});}
  function closeDrawer(){setDrawer('');if(action){const params=new URLSearchParams(search.toString());params.delete('action');router.replace(`/cashflow?${params}`,{scroll:false});}}
  async function submitTx(e){e.preventDefault();setBusy(true);try{await createMoneyTransaction({...txForm,financial_account_id:Number(txForm.financial_account_id),amount:Number(txForm.amount),linked_record_id:txForm.linked_record_id?Number(txForm.linked_record_id):null,receivable_id:txForm.receivable_id?Number(txForm.receivable_id):null,payable_id:txForm.payable_id?Number(txForm.payable_id):null});closeDrawer();setTxForm(EMPTY_TX);await loadBase();if(tab==='ledger')await loadLedger();}catch(e2){setError(e2.message);}finally{setBusy(false);}}
  async function submitTransfer(e){e.preventDefault();setBusy(true);try{await createTransfer({...transferForm,from_account_id:Number(transferForm.from_account_id),to_account_id:Number(transferForm.to_account_id),amount:Number(transferForm.amount)});closeDrawer();setTransferForm(EMPTY_TRANSFER);await loadBase();if(tab==='ledger')await loadLedger();}catch(e2){setError(e2.message);}finally{setBusy(false);}}
  async function openTx(id){try{setDetail(await fetchMoneyTransaction(id));setDrawer('detail');}catch(e){setError(e.message);}}
  useEffect(()=>{if(drawer==='count' && selectedAccount) setCountForm({financial_account_id:selectedAccount.id,reconciliation_date:todayISO(),shift_name:'day',actual_counted:'',status:'counted',notes:'',lines:[]});},[drawer,selectedAccount]);
  async function submitCount(e){e.preventDefault();setBusy(true);try{await createReconciliation({...countForm,financial_account_id:Number(countForm.financial_account_id),actual_counted:Number(countForm.actual_counted)});closeDrawer();await loadBase();}catch(error){setError(error.message);}finally{setBusy(false);}}
  const physicalDue=(summary?.accounts_requiring_reconciliation||[]);
  const totals=summary?.summary_cards||{};
  const closeCount = displayCount(totals.unreconciled_accounts);
  const countAccount=accounts.find(account=>String(account.id)===String(countForm?.financial_account_id))||selectedAccount;
  return <div className="stack cash-workspace" data-cash-tab={tab}>
    <section className={`section workspace-hero cash-page-hero${tab==='overview'?'':' cash-page-hero--compact'}`}>
      <div><div className="eyebrow">Cash management</div><h1>{TAB_TITLES[tab]}</h1>
        {tab==='overview' && <p className="muted">Manage account balances, cash transactions, transfers, ledger activity, and reconciliations.</p>}
      </div>
      {(canReceive || canPay || canTransfer) && <div className="row wrap cash-entry-actions" role="group" aria-label="Cash entry actions">
        {canPay && <button type="button" className="secondary" onClick={()=>openMoney('out')}>Money Out</button>}
        {canTransfer && <button type="button" className={tab==='transfers'?'':'secondary'} onClick={()=>setDrawer('transfer')}>{tab==='transfers'?'New Transfer':'Transfer'}</button>}
        {canReceive && <button type="button" className={tab==='transfers'?'secondary':''} onClick={()=>openMoney('in')}>Money In</button>}
      </div>}
    </section>
    {error && <section className="section error-text" role="alert">{error}</section>}
    {deniedAction && <section className="section" role="status">This cash entry action is not available for your role. <button type="button" className="secondary" onClick={closeDrawer}>Dismiss</button></section>}
    {tab==='overview' && <section className="metric-grid cash-overview-metrics">
      <div className="metric-card"><span>Cash on hand</span><strong>{cashDisplayAmount(totals.total_cash_on_hand)}</strong></div>
      <div className="metric-card"><span>Bank balance</span><strong>{cashDisplayAmount(totals.total_bank_balance)}</strong></div>
      <div className="metric-card"><span>Money in today</span><strong>{cashDisplayAmount(totals.todays_money_in)}</strong></div>
      <div className="metric-card"><span>Needs close/check</span><strong>{closeCount}</strong></div>
    </section>}
    <section className="section cash-view-nav"><div className="tabs unified-tabs" role="group" aria-label="Cash workspace views">{TABS.map(x=><button key={x} type="button" aria-pressed={tab===x} className={tab===x?'tab active':'tab'} onClick={()=>chooseTab(x)}>{TAB_LABELS[x]}</button>)}</div></section>
    {tab==='overview' && <><div className="grid"><section className="section"><div className="section-title-row"><div><h2>Account position</h2><p className="small muted">Select an account to view its ledger.</p></div><button className="secondary" onClick={()=>chooseTab('ledger')}>Open ledger</button></div><div className="cash-account-grid">{activeAccounts.map(a=><button className="cash-account-card" key={a.id} onClick={()=>{setSelectedAccount(a);chooseTab('ledger')}}><span>{a.name}</span><strong>{cashDisplayAmount(a.current_balance)}</strong><small>{a.account_type} · {a.reconciliation_mode||'daily'}</small></button>)}</div></section><section className="section"><div className="section-title-row"><h2>Today&apos;s close</h2><button className="secondary" onClick={()=>chooseTab('close')}>Open</button></div>{physicalDue.slice(0,8).map(a=><div className="command-row" key={a.id}><span><strong>{a.name}</strong><small>{a.requires_physical_count?'Physical count':'Scheduled reconciliation'} · {a.reconciliation_mode||'daily'}</small></span>{badge(a.reconciliation_status||'missing')}</div>)}{!physicalDue.length&&<p className="muted">{Array.isArray(summary?.accounts_requiring_reconciliation)?'No accounts are due today.':'Close status is unavailable.'}</p>}</section></div><section className="section"><div className="section-title-row"><h2>Recent ledger activity</h2><button className="secondary" onClick={()=>chooseTab('ledger')}>Full ledger</button></div><table className="table dense-table"><thead><tr><th>Date</th><th>Account</th><th>Description</th><th>Source</th><th>In</th><th>Out</th><th>Status</th></tr></thead><tbody>{transactions.slice(0,12).map(r=><tr key={r.id} onClick={()=>openTx(r.id)} className="clickable-row"><td>{r.transaction_date}</td><td>{r.financial_account_name}</td><td>{r.category||'-'} / {r.subcategory||'-'}</td><td>{r.linked_record_type||r.module||'manual'} {r.linked_record_id||''}</td><td>{r.direction==='in'?`${cashDisplayAmount(r.amount)}`:'-'}</td><td>{r.direction==='out'?`${cashDisplayAmount(r.amount)}`:'-'}</td><td>{badge(r.status)}</td></tr>)}</tbody></table></section></>}
    {tab==='ledger' && <section className="section ledger-workspace"><div className="section-title-row"><div><h2>Transaction register</h2><p className="small muted">{selectedAccount ? `${selectedAccount.name} running balance and reconciliation history.` : 'Transactions and reconciliations across all financial accounts. Running balances are account-specific.'}</p></div></div><div className="ledger-scope-bar"><label><span>Account</span><select aria-label="Account" value={selectedAccount?.id||''} onChange={e=>setSelectedAccount(accounts.find(a=>String(a.id)===e.target.value)||null)}><option value="">All Accounts</option>{accounts.map(a=><option key={a.id} value={a.id}>{a.name}{a.is_active===false?' (Inactive)':''} · {cashDisplayAmount(a.current_balance)}</option>)}</select></label><label><span>Order</span><select aria-label="Order" value={filters.sort} onChange={e=>{const sort=e.target.value;setFilters(f=>({...f,sort}));loadLedger(selectedAccount,{...filters,sort});}}><option value="desc">Newest first</option><option value="asc">Oldest first</option></select></label></div><div className="filter-bar ledger-filter-bar"><input aria-label="Start date" type="date" value={filters.start_date} onChange={e=>setFilters(f=>({...f,start_date:e.target.value}))}/><input aria-label="End date" type="date" value={filters.end_date} onChange={e=>setFilters(f=>({...f,end_date:e.target.value}))}/><select aria-label="Flow" value={filters.direction} onChange={e=>setFilters(f=>({...f,direction:e.target.value}))}><option value="">All flows</option><option value="in">Money In</option><option value="out">Money Out</option></select><select aria-label="Source" value={filters.module} onChange={e=>setFilters(f=>({...f,module:e.target.value}))}><option value="">All sources</option><option value="finance">Finance</option><option value="rooms">Rooms</option><option value="restaurant">Restaurant</option><option value="inventory">Inventory</option><option value="payroll">Payroll</option><option value="events">Events</option></select><select aria-label="Status" value={filters.status} onChange={e=>setFilters(f=>({...f,status:e.target.value}))}><option value="">All statuses</option><option value="draft">Draft</option><option value="posted">Posted</option><option value="cancelled">Cancelled</option><option value="reversed">Reversed</option></select><select aria-label="Payment method" value={filters.payment_method} onChange={e=>setFilters(f=>({...f,payment_method:e.target.value}))}><option value="">All payment methods</option><option value="cash">Cash</option><option value="gcash">GCash</option><option value="bank_transfer">Bank transfer</option><option value="transfer">Transfer</option></select><input aria-label="Category" placeholder="Category" value={filters.category} onChange={e=>setFilters(f=>({...f,category:e.target.value}))}/><input aria-label="Search ledger" placeholder="Search guest, supplier, reference or description" value={filters.q} onChange={e=>setFilters(f=>({...f,q:e.target.value}))}/><button className="secondary" onClick={()=>loadLedger()}>Apply filters</button></div>{!ledger&&!error&&<p className="small muted" role="status">Loading ledger…</p>}{ledger&&<><div className="ledger-summary-strip"><span><strong>{displayCount(ledger.transaction_count)}</strong> movements</span><span><strong>{displayCount(ledger.reconciliation_count)}</strong> close/check boundaries</span><span>Money In <strong>{cashDisplayAmount(ledger.money_in_total)}</strong></span><span>Money Out <strong>{cashDisplayAmount(ledger.money_out_total)}</strong></span></div><div onClick={e=>{const tr=e.target.closest('tr[data-entry-id]');if(tr&&tr.dataset.entryType==='money_transaction')openTx(tr.dataset.entryId)}}><AccountLedgerTable rows={ledger.rows||[]} interactive showAccount={!selectedAccount} /></div></>}</section>}
    {tab==='close' && <><section className="section"><div className="section-title-row"><div><h2>Accounts to count or reconcile</h2><p className="small muted">Physical drawers appear daily. Other accounts appear only when their configured rule is due.</p></div></div><table className="table"><thead><tr><th>Account</th><th>Rule</th><th>Book balance</th><th>Last count/check</th><th>Variance</th><th>Action</th></tr></thead><tbody>{activeAccounts.filter(a=>a.requires_physical_count||physicalDue.some(d=>d.id===a.id)).map(a=>{const r=reconciliations.find(x=>x.financial_account_id===a.id);return <tr key={a.id}><td>{a.name}</td><td>{a.requires_physical_count?'Physical count':a.reconciliation_mode}</td><td>{cashDisplayAmount(a.current_balance)}</td><td>{r?.actual_counted!=null?`${cashDisplayAmount(r.actual_counted)}`:'-'}{r?.lines?.some(line=>line.line_label.startsWith('PHP denomination:'))&&<details><summary>Saved denomination breakdown</summary><ul>{r.lines.filter(line=>line.line_label.startsWith('PHP denomination:')).map(line=><li key={line.id}>{line.line_label.replace('PHP denomination: ','')} · {line.notes} · {cashDisplayAmount(line.amount)}</li>)}</ul></details>}</td><td>{r?`${cashDisplayAmount(r.variance)}`:'-'}</td><td>{canReconcile?<button className="secondary" onClick={()=>{setSelectedAccount(a);setDrawer('count')}}>{r?'View / update':'Count / reconcile'}</button>:<span className="muted">Read only</span>}</td></tr>})}</tbody></table></section></>}
    {tab==='transfers' && <><section className="section"><div className="section-title-row"><h2>Transfer register</h2></div><table className="table dense-table"><thead><tr><th>Date</th><th>From</th><th>To</th><th>Amount</th><th>Status</th><th>Actions</th></tr></thead><tbody>{transfers.map(t=><tr key={t.id}><td>{t.transfer_date}</td><td>{t.from_account_name}</td><td>{t.to_account_name}</td><td>{cashDisplayAmount(t.amount)}</td><td>{badge(t.status)}</td><td className="row wrap">{canTransfer&&t.status==='draft'&&<button className="secondary" onClick={async()=>{await approveTransfer(t.id,{});loadBase()}}>Approve</button>}{canTransfer&&!t.is_reversed&&t.status!=='cancelled'&&<button className="secondary" onClick={async()=>{await reverseTransfer(t.id,{reason:'Correction'});loadBase()}}>Reverse</button>}{canTransfer&&t.status==='draft'&&<button className="secondary" onClick={async()=>{await cancelTransfer(t.id,{});loadBase()}}>Cancel</button>}</td></tr>)}</tbody></table></section></>}
    {tab==='settings' && <><section className="section"><div className="section-title-row"><div><h2>Accounts & reconciliation</h2><p className="small muted">Configure physical counting and reconciliation only where needed.</p></div>{user?.role==='owner'&&<a className="button-link secondary-link" href="/account-setup">Review account identities</a>}</div><table className="table"><thead><tr><th>Account</th><th>Type</th><th>Physical count</th><th>Reconciliation</th><th>Tolerance</th><th>Active</th></tr></thead><tbody>{accounts.map(a=><tr key={a.id}><td>{a.name}<div className="small muted">{a.code}</div></td><td>{a.account_type}</td><td><input type="checkbox" disabled={!canTransfer||a.is_active===false} checked={!!a.requires_physical_count} onChange={async e=>{await updateFinancialAccount(a.id,{requires_physical_count:e.target.checked});loadBase()}}/></td><td><select disabled={!canTransfer||a.is_active===false} value={a.reconciliation_mode||'daily'} onChange={async e=>{await updateFinancialAccount(a.id,{reconciliation_mode:e.target.value,requires_daily_reconciliation:e.target.value==='daily'});loadBase()}}><option value="daily">Daily</option><option value="weekly">Weekly</option><option value="monthly">Monthly</option><option value="per_settlement">Per settlement</option><option value="manual">Manual</option><option value="none">Not required</option></select></td><td><input className="short-input" disabled={!canTransfer||a.is_active===false} type="number" value={a.variance_tolerance||0} onChange={e=>setAccounts(rows=>rows.map(x=>x.id===a.id?{...x,variance_tolerance:e.target.value}:x))} onBlur={async e=>{await updateFinancialAccount(a.id,{variance_tolerance:Number(e.target.value||0)})}}/></td><td>{badge(a.is_active?'Active':String(a.notes||'').startsWith('[Identity draft: opening not established]')?'Identity draft — opening not established':'Inactive')}{user?.role==='owner'&&a.code==='SAFE-MAIN'&&a.account_type==='safe'&&(retireConfirm===a.id?<div className="stack"><span className="small muted">Keep ledger history; remove from active accounts?</span><div className="row wrap"><button type="button" disabled={accountChanging} onClick={()=>changeMainSafe(a,true)}>Confirm retirement</button><button type="button" className="secondary" disabled={accountChanging} onClick={()=>setRetireConfirm(null)}>Cancel</button></div></div>:<button type="button" className="secondary" disabled={accountChanging} onClick={()=>changeMainSafe(a)}>{a.is_active?'Retire Main Safe':'Restore Main Safe'}</button>)}</td></tr>)}</tbody></table></section><section className="section"><div className="section-title-row"><div><h2>Recurring Money Templates</h2><p className="small muted">Reusable defaults; launching a template still creates one normal ledger transaction.</p></div><a className="button-link secondary-link" href="/cashflow/templates">Manage templates</a></div><table className="table dense-table"><thead><tr><th>Name</th><th>Direction</th><th>Account</th><th>Category</th><th>Status</th></tr></thead><tbody>{templates.map(t=><tr key={t.id}><td>{t.name}</td><td>{t.direction}</td><td>{t.default_account_name||'-'}</td><td>{t.default_category||'-'}</td><td>{badge(t.is_active?'Active':'Inactive')}</td></tr>)}</tbody></table></section></>}
    {canReceive&&drawer==='money-in'&&<Drawer title="Money In" onClose={closeDrawer}><MoneyInForm accounts={activeAccounts} financeTaxonomy={taxonomy} form={txForm} setForm={setTxForm} receivables={[]} onSubmit={submitTx} submitLabel={busy?'Saving...':'Save Money In'}/></Drawer>}
    {canPay&&drawer==='money-out'&&<Drawer title="Money Out" onClose={closeDrawer}><MoneyOutForm accounts={activeAccounts} financeTaxonomy={taxonomy} form={txForm} setForm={setTxForm} payables={[]} onSubmit={submitTx} submitLabel={busy?'Saving...':'Save Money Out'}/></Drawer>}
    {canTransfer&&drawer==='transfer'&&<Drawer title="Transfer" onClose={closeDrawer}><TransferForm accounts={activeAccounts} form={transferForm} setForm={setTransferForm} onSubmit={submitTransfer} submitLabel={busy?'Saving...':'Save Transfer'}/></Drawer>}
    {canReconcile&&drawer==='count'&&countForm&&<Drawer title={`${countAccount?.name||''} Close`} onClose={closeDrawer}><p className="small muted">Current book balance: {cashDisplayAmount(countAccount?.current_balance)}. The saved reconciliation uses the selected count date.</p><DailyCashForm accounts={activeAccounts} form={countForm} setForm={setCountForm} onSubmit={submitCount}/></Drawer>}
    {drawer==='detail'&&detail&&<Drawer title={`Transaction #${detail.id}`} onClose={closeDrawer}><div className="stack"><div className="metric-grid compact"><div className="metric-card"><span>Status</span><strong>{detail.status}</strong></div><div className="metric-card"><span>Account</span><strong>{detail.financial_account_name}</strong></div><div className="metric-card"><span>Amount</span><strong>{cashDisplayAmount(detail.amount)}</strong></div><div className="metric-card"><span>Direction</span><strong>{detail.direction}</strong></div></div><div className="section"><p><strong>Source:</strong> {detail.linked_record_type||detail.module||'manual'} {detail.linked_record_id||''}</p><p><strong>Reference:</strong> {detail.reference_no||'-'}</p><p><strong>Counterparty:</strong> {detail.counterparty_name||'-'}</p><p><strong>Journal:</strong> {detail.journal_entry_id||'Not posted'}</p></div><div className="row wrap">{canActOnDetail&&detail.status==='draft'&&<button onClick={async()=>{await approveMoneyTransaction(detail.id,{});closeDrawer();loadBase()}}>Approve</button>}{canActOnDetail&&detail.status==='draft'&&<button className="secondary" onClick={async()=>{await cancelMoneyTransaction(detail.id,{});closeDrawer();loadBase()}}>Cancel</button>}{canReverse&&!detail.is_reversed&&detail.status!=='cancelled'&&<button className="secondary" onClick={async()=>{await reverseMoneyTransaction(detail.id,{reason:'Correction'});closeDrawer();loadBase()}}>Reverse</button>}</div></div></Drawer>}
  </div>;
}
