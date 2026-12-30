'use client';

import {PoolEstimate,PoolSettings,ReceiptPrice} from './PoolTariff';
import useCashActionFocus from '../../components/cashflow/useCashActionFocus';
import {useCallback,useEffect,useRef,useState} from 'react';
import {request,me,logout} from '../../lib/api';
import {useAppShell} from '../../components/app-shell/AppShellContext';
import styles from './daily-cash.module.css';

const cashLabel=type=>type==='Expense'?'Cash paid':type==='Intake'?'Cash received':'Cash amount';
const fmt=value=>'PHP '+value;
const manilaTime=value=>{const stamp=value?new Date(value):null;return stamp&&!Number.isNaN(stamp.getTime())?stamp.toLocaleString('en-PH',{timeZone:'Asia/Manila',year:'numeric',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit'})+' (Manila)':'Time unavailable';};
const readable=value=>({'pending_approval':'Awaiting owner review','approved':'Confirmed','cancelled':'Not approved','posted':'Posted','reversed':'Reversed'})[value]||'Review required';

function Work({user}) {
  const [data,setData]=useState(null),[status,setStatus]=useState('Checking access'),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const [account,setAccount]=useState(''),[category,setCategory]=useState(''),[amount,setAmount]=useState(''),[receipt,setReceipt]=useState(''),[note,setNote]=useState(''),[adults,setAdults]=useState(''),[childrenCount,setChildrenCount]=useState('');
  const [chosen,setChosen]=useState(null),[decision,setDecision]=useState(''),[proof,setProof]=useState(''),[proofAmount,setProofAmount]=useState(''),[reason,setReason]=useState(''),[proofAdults,setProofAdults]=useState(''),[proofChildren,setProofChildren]=useState('');
  const focus=useCashActionFocus(chosen);
  const sequence=useRef(0),working=useRef(false),safe=useRef(true),handoverLocked=useRef(false);
  const scoped=useCallback((path,init={})=>request('/daily-cash-entry'+path,{...init,headers:{...(init.headers||{}),'X-Daily-Cash-Operator':String(user.id)}}),[user.id]);
  const reload=useCallback(async ()=>{
    if(handoverLocked.current)return;
    const id=++sequence.current;
    setData(null);setError('');setStatus('Checking access');safe.current=false;
    if(document.hidden)return;
    try{
      const current=await me();
      if(sequence.current!==id)return;
      if(current?.id!==user.id||current.must_change_password){setStatus('Account changed. Reopen daily cash.');return;}
      const result=await scoped('/today');
      if(sequence.current!==id)return;
      if(!result||!['staff','owner'].includes(result.mode)||!Array.isArray(result.entries))throw new Error('Invalid response');
      safe.current=true;setData(result);setStatus('Ready');
    }catch(e){
      if(sequence.current===id)setStatus(e.status===403||e.status===404?'Daily cash is not available for this account.':'Could not verify daily cash access.');
    }
  },[scoped,user.id]);
  useEffect(()=>{
    void reload();
    const restore=e=>{if(e.persisted)void reload();};
    document.addEventListener('visibilitychange',reload);window.addEventListener('focus',reload);window.addEventListener('pageshow',restore);
    return()=>{++sequence.current;safe.current=false;document.removeEventListener('visibilitychange',reload);window.removeEventListener('focus',reload);window.removeEventListener('pageshow',restore);};
  },[reload]);
  const accountOptions=data?.mode==='staff'?(data.accounts||[]):[];
  const categories=accountOptions.find(a=>a.key===account)?.categories||[];
  const selected=categories.find(c=>c.key===category);
  async function saveRates(change){
    if(working.current||!safe.current||data?.mode!=='owner')return;
    working.current=true;setBusy(true);setError('');
    try{
      await scoped('/owner/pool-tariff',{method:'POST',body:JSON.stringify(change)});
      setChosen(null);
      await reload();
      setStatus('Pool rates saved. Previous receipts are unchanged.');
    }catch(e){
      setError(e.message);
      if(e.message?.startsWith('Account changed.')){safe.current=false;setData(null);setChosen(null);}
    }finally{working.current=false;setBusy(false);}
  }
  async function submit(event){
    event.preventDefault();
    if(working.current||!safe.current||!selected||!receipt||!amount||!note)return;
    const pool=category==='pool_sales';
    if(pool&&(adults===''||childrenCount===''))return;
    const price=pool&&data.pool_tariff?.current;
    const difference=new FormData(event.currentTarget).get('difference');
    working.current=true;setBusy(true);setError('');
    try{
      await scoped('/submit',{method:'POST',body:JSON.stringify({business_date:data.business_date,account,category,amount,receipt_no:receipt,note,...(pool?{pool_adults:Number(adults),pool_children:Number(childrenCount)}:{}),
        ...(price?{tariff_revision:price.revision,tariff_exception:difference}:{})})});
      setAmount('');setReceipt('');setNote('');setAdults('');setChildrenCount('');await reload();setStatus('Receipt saved for owner review. No money posted.');
    }catch(e){
      setError(e.message+' Check this receipt before retrying. Do not create a second one.');
      if(e.message?.startsWith('Account changed.')){safe.current=false;setData(null);setStatus('Account changed. Reopen daily cash.');}
    }finally{working.current=false;setBusy(false);}
  }
  function openReview(row){
    setChosen(row);setDecision('');setProof('');setProofAmount('');setReason('');setProofAdults('');setProofChildren('');setError('');
  }
  async function review(event){
    event.preventDefault();
    if(working.current||!safe.current||!chosen||!decision||!reason)return;
    working.current=true;setBusy(true);setError('');
    try{
      await scoped('/owner/'+chosen.id+'/review',{method:'POST',body:JSON.stringify({decision,receipt_no:proof||null,amount:proofAmount||null,reason,...(decision==='approve'&&chosen.category==='pool_sales'?{pool_adults:Number(proofAdults),pool_children:Number(proofChildren)}:{})})});
      setChosen(null);await reload();setStatus(decision==='approve'?'Receipt confirmed in cash ledger. No automatic journal entry.':'Receipt not approved.');
    }catch(e){setError(e.message);if(e.message?.startsWith('Account changed.')){safe.current=false;setData(null);setStatus('Account changed. Reopen daily cash.');}}
    finally{working.current=false;setBusy(false);}
  }
  async function signOut(){
    if(working.current)return;
    working.current=true;safe.current=false;handoverLocked.current=true;++sequence.current;setBusy(true);setData(null);setStatus('Signing out');
    try{await logout();window.location.replace('/login');}
    catch{working.current=false;setBusy(false);setStatus('Sign out failed. Do not hand over this device. Try signing out again.');}
  }
  return <section className={styles.page}>
    <header className={styles.header}><div><h1>Daily cash</h1><p>{user.full_name||user.username} {data?.business_date&&'· '+data.business_date}</p></div>
      <button type="button" className="secondary" disabled={busy} onClick={signOut}>Sign out</button></header>
    <p role="status">{status}</p>
    {error&&<p role="alert" className="error-text">{error}</p>}
    {!data&&!handoverLocked.current&&status!=='Signing out'&&<button disabled={busy} onClick={reload} className="secondary">Check access again</button>}
    {data?.mode==='staff'&&<>
      <form className={styles.card} onSubmit={submit}><h2>Record cash receipt</h2><p>Only actual cash received or spent outside POS and booking payments. Pool quantities must relate to today's admissions, not a prepayment. Do not enter anything twice.</p>
        <fieldset disabled={busy||!safe.current} className={styles.fields}>
          <label>Cash account<select required value={account} onChange={e=>{setAccount(e.target.value);setCategory('');}}><option value="">Choose account</option>{accountOptions.map(a=><option key={a.key} value={a.key}>{a.label}</option>)}</select></label>
          <label>Category<select required value={category} disabled={!account||busy} onChange={e=>setCategory(e.target.value)}><option value="">Choose category</option>{categories.map(c=><option key={c.key} value={c.key}>{c.type} · {c.label}</option>)}</select></label>
          <label>Receipt / voucher number<input required maxLength={120} value={receipt} onChange={e=>setReceipt(e.target.value)}/></label>
          <label>{cashLabel(selected?.type)} (PHP)<input required type="number" min=".01" max="9999999.99" step=".01" inputMode="decimal" value={amount} onChange={e=>setAmount(e.target.value)}/></label>
          {category==='pool_sales'&&<><label>Paid adults<input required type="number" min="0" max="1000" step="1" value={adults} onChange={e=>setAdults(e.target.value)}/></label><label>Paid children<input required type="number" min="0" max="1000" step="1" value={childrenCount} onChange={e=>setChildrenCount(e.target.value)}/></label></>}
          {category==='pool_sales'&&data.pool_tariff&&<PoolEstimate key={data.pool_tariff.current?.revision} price={data.pool_tariff.current} adults={adults} children={childrenCount} amount={amount}/>}
          <label className={styles.full}>Short note<input required maxLength={400} value={note} onChange={e=>setNote(e.target.value)} placeholder="What was paid or received?"/></label>
        </fieldset><button type="submit" className="primary" disabled={busy||!selected||!receipt||!amount||!note}>Save for owner review</button></form>
      <div className={styles.card}><h2>My receipts today</h2>{data.entries.length===0?<p>No receipts recorded.</p>:data.entries.map(r=><article className={styles.entry} key={r.id}><strong>{r.category_label} · {cashLabel(r.type)} {fmt(r.amount)}</strong><span>{r.account_label} · {r.receipt_no}</span>{r.category==='pool_sales'&&<span>{r.pool_adults} paid adults · {r.pool_children} paid children</span>}<ReceiptPrice row={r}/><span>{readable(r.status)}</span><span>Recorded {manilaTime(r.captured_at)}</span>{r.reviewed_at&&<span>Reviewed {manilaTime(r.reviewed_at)}</span>}</article>)}</div>
      <div className={styles.card}><h2>Online receipts, transfers and daily close</h2><ul><li>{data.online_status}</li><li>{data.transfer_status}</li><li>{data.close_status}</li></ul>
        {accountOptions.some(a=>a.key==='reception_drawer')&&<a href="/reception-transactions">Open verified Reception drawer summary</a>}
      </div>
    </>}
    {data?.mode==='owner'&&<>
      {data.pool_tariff&&<PoolSettings schedule={data.pool_tariff} day={data.business_date} busy={busy||!!chosen} save={saveRates}/>}
      <section className={styles.card}><h2>Pending confirmation</h2><p>Check the original receipt and cash evidence before confirming. Staff evidence alone does not post money.</p>
        {data.entries.length===0?<p>No receipts awaiting review.</p>:data.entries.map(r=><article className={styles.entry} key={r.id}><strong>{r.category_label} · {fmt(r.amount)}</strong><span>{r.date} · {r.account_label} · {r.receipt_no}</span><span>{r.staff} · {r.note}</span><span>Recorded {manilaTime(r.captured_at)}</span>{r.category==='pool_sales'&&<span>{r.pool_adults} paid adults · {r.pool_children} paid children</span>}<ReceiptPrice row={r}/><button disabled={busy} {...focus.triggerProps(chosen?.id===r.id,()=>openReview(r))}>Review</button>
        {chosen?.id===r.id&&<form className={styles.card} onSubmit={review} aria-label="Independent cash receipt review">
        <h2 {...focus.titleProps}>Review receipt #{chosen.id}</h2><p>{chosen.category_label} · {chosen.account_label}</p>
        <fieldset disabled={busy} className={styles.fields}>
          <label>Decision<select aria-label="Decision" value={decision} required onChange={e=>setDecision(e.target.value)}><option value="">Choose</option><option value="approve">Confirm received / paid</option><option value="reject">Do not approve</option></select></label>
          {decision==='approve'&&<><label>Actual receipt number<input required value={proof} onChange={e=>setProof(e.target.value)}/></label>
          <label>Actual amount (PHP)<input required type="number" min=".01" step=".01" value={proofAmount} onChange={e=>setProofAmount(e.target.value)}/></label>
          {chosen.category==='pool_sales'&&<><label>Verified paid adults<input required type="number" min="0" max="1000" step="1" value={proofAdults} onChange={e=>setProofAdults(e.target.value)}/></label><label>Verified paid children<input required type="number" min="0" max="1000" step="1" value={proofChildren} onChange={e=>setProofChildren(e.target.value)}/></label></>}</>}
          <label className={styles.full}>Review reason<input required maxLength={400} value={reason} onChange={e=>setReason(e.target.value)}/></label>
        </fieldset><button className="primary" disabled={busy||!decision||!reason||(decision==='approve'&&(!proof||!proofAmount||(chosen.category==='pool_sales'&&(proofAdults===''||proofChildren===''))))}>Save review</button> <button type="button" className="secondary" disabled={busy} onClick={()=>{focus.restore();setChosen(null);setError('');}}>Cancel</button>
        </form>}
        </article>)}
      </section>
      {data.history?.length>0&&<section className={styles.card}><h2>Recent reviews</h2>{data.history.map(r=><article className={styles.entry} key={r.id}><strong>{r.category_label} · {fmt(r.amount)} · {readable(r.status)}</strong><span>{r.account_label} · {r.receipt_no}</span><ReceiptPrice row={r}/><span>Recorded by {r.staff} · {manilaTime(r.captured_at)}</span><span>Reviewed by {r.reviewer||'Unavailable'} · {manilaTime(r.reviewed_at)}</span></article>)}</section>}
      <section className={styles.card}><h2>Category routing</h2>{data.categories.map(c=><div className={styles.entry} key={c.key}><strong>{c.type} · {c.label}</strong><span>{c.workflow==='manual'?'Manual cash only if assigned and mapped':c.workflow}</span></div>)}</section>
    </>}
  </section>
}
export default function DailyCashPage(){
  const {user}=useAppShell();
  return user?.id?<Work key={user.id} user={user}/>:null;
}
