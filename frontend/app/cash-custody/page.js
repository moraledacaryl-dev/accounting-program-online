'use client';
import useCashActionFocus from '../../components/cashflow/useCashActionFocus';
import {useCallback,useEffect,useRef,useState} from 'react';
import {request,me,logout} from '../../lib/api';
import {useAppShell} from '../../components/app-shell/AppShellContext';
import styles from '../daily-cash-entry/daily-cash.module.css';
import PHPDenominationInputs, {PHPDenominationEvidence} from '../../components/cashflow/PHPDenominationInputs';
import {countPHP} from '../../lib/cashDenominations.mjs';

const time=v=>v?new Date(v).toLocaleString('en-PH',{timeZone:'Asia/Manila',dateStyle:'medium',timeStyle:'short'}):'—';
const money=v=>'₱'+v;
const unconfirmed='Review not confirmed. Check the current count before trying again.';
function sameCount(a,b){
 const fields=['id','account','business_date','closing_business_date','opened_at','closed_at','opening','closing','actor','staff_id','opening_note','closing_note'];
 return fields.every(key=>a?.[key]===b?.[key])&&['opening_denominations','closing_denominations'].every(key=>
   JSON.stringify(a?.[key])===JSON.stringify(b?.[key]));
}
function reviewConfirmed(data,{box,body,result},username){
 const rows=data.entries.filter(r=>r.id===box.id);
 const row=rows[0];
 return data.mode==='owner'&&rows.length===1&&sameCount(box,row)&&sameCount(box,result)&&
   row.status===(body.decision==='verified'?'Verified':'Needs review')&&row.reviewer===username&&
   row.review_reason===body.reason.trim()&&Number.isFinite(Date.parse(row.reviewed_at))&&
   ['status','reviewer','review_reason','reviewed_at'].every(key=>row[key]===result[key]);
}
// A draft is an observation for one account, operator and Manila business date.
// Rechecking access must never silently carry its cash or note into a new day
// or a different custody/review record.
function selectionMatches(selection,data){
 if(!selection||!data||selection.businessDate!==data.business_date)return false;
 if(selection.kind==='review')return data.mode==='owner'&&data.entries.filter(r=>r.id===selection.box.id).length===1&&data.entries.some(r=>sameCount(r,selection.box)&&r.status==='Awaiting owner review');
 if(data.mode!=='staff')return false;
 const box=data.boxes.find(b=>b.key===selection.box.key);
 return selection.kind==='open'?box?.state==='Ready':box?.state==='Open'&&box.observation?.id===selection.box.observation?.id;
}
function Work({user}){
 const [data,setData]=useState(null),[status,setStatus]=useState('Checking access'),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 const [chosen,setChosen]=useState(null),[amount,setAmount]=useState(''),[note,setNote]=useState(''),[decision,setDecision]=useState(''),[opening,setOpening]=useState(''),[closing,setClosing]=useState('');
  const focus=useCashActionFocus(chosen);
 const [countMode,setCountMode]=useState('manual'),[pieces,setPieces]=useState({});
 const pieceResult=countPHP(pieces);
 const byPieces=countMode==='pieces'&&chosen?.kind!=='review';
 const sequence=useRef(0),working=useRef(false),safe=useRef(false),locked=useRef(false),token=useRef(null);
 const api=useCallback((path,init={})=>request('/cash-custody'+path,{...init,headers:{...(init.headers||{}),'X-Cash-Custody-Operator':String(user.id)}}),[user.id]);
 const reload=useCallback(async(eventOrMessage,review)=>{
   const savedMessage=typeof eventOrMessage==='string'?eventOrMessage:null;
   if(locked.current)return;
   const seq=++sequence.current;safe.current=false;setData(null);setError('');setStatus('Checking access');
   if(document.hidden)return;
   try{const current=await me();if(seq!==sequence.current)return;
    if(current?.id!==user.id||current.must_change_password){setChosen(null);setStatus('Account changed. Reopen cash counts.');return;}
    const result=await api('/today');if(seq!==sequence.current)return;
    if(!['staff','owner'].includes(result?.mode))throw new Error();
    if(review&&!reviewConfirmed(result,review,user.username)){
      setStatus(unconfirmed);return;
    }
    setData(result);setStatus(review?'Review saved. No ledger change.':savedMessage||'Ready');safe.current=true;
   }catch{if(seq===sequence.current)setStatus(review?unconfirmed:savedMessage?savedMessage+' Cash counts are unavailable. Check access before continuing.':'Cash counts are unavailable for this account.');}
 },[api,user.id,user.username]);
 useEffect(()=>{
   void reload();const restore=e=>{if(e.persisted)void reload();};
   document.addEventListener('visibilitychange',reload);window.addEventListener('focus',reload);window.addEventListener('pageshow',restore);
   return()=>{++sequence.current;safe.current=false;document.removeEventListener('visibilitychange',reload);window.removeEventListener('focus',reload);window.removeEventListener('pageshow',restore);};
 },[reload]);
 const currentChoice=selectionMatches(chosen,data)?chosen:null;
 useEffect(()=>{
   if(data&&chosen&&!selectionMatches(chosen,data)){
     setChosen(null);setError('');setStatus('Cash count details changed. Start a fresh count or review.');
   }
 },[data,chosen]);
 function choose(kind,box){if(!safe.current||busy||!data)return;setChosen({kind,box,businessDate:data.business_date});setCountMode('manual');setPieces({});setAmount('');setNote('');setOpening('');setClosing('');setDecision('');setError('');token.current=crypto.randomUUID();}
 async function save(e){
   e.preventDefault();if(working.current||!safe.current||!currentChoice||!data||(byPieces&&!pieceResult))return;
   working.current=true;setBusy(true);setError('');
   try{
     const {kind,box,businessDate}=currentChoice;let path,body;
     if(kind==='open'){path='/open';body={account:box.key,business_date:businessDate,amount,note,request_key:token.current};}
     else if(kind==='close'){path='/'+box.observation.id+'/close';body={business_date:businessDate,amount,note};}
     else{
       const {account,business_date,closing_business_date,closed_at}=box;
       path='/'+box.id+'/review';
       body={decision,opening:decision==='verified'?opening:null,closing:decision==='verified'?closing:null,reason:note,
         snapshot:{account,business_date,closing_business_date,closed_at,review_date:businessDate}};
     }
     if(byPieces){body.amount=pieceResult.total;body.denomination_counts=pieceResult.counts;}
     const result=await api(path,{method:'POST',body:JSON.stringify(body)});
     setChosen(null);
     if(kind==='review')await reload(null,{box,body,result});
     else await reload('Count saved. No money moved.');
   }catch(e){
     if(currentChoice.kind==='review'&&e.status!==422&&!e.message?.startsWith('Account changed.')){
       ++sequence.current;safe.current=false;setData(null);setChosen(null);setStatus(unconfirmed);return;
     }
     setError(e.message||'Could not save. Check before retrying.');if(e.message?.startsWith('Account changed.')){safe.current=false;setData(null);setChosen(null);setStatus('Account changed. Reopen cash counts.');}}
   finally{working.current=false;setBusy(false);}
 }
 const ownOpen=data?.mode==='staff'&&data.boxes.some(b=>b.state==='Open');
 const canSignOut=!!data&&!ownOpen;
 async function signOut(){
   if(working.current||(!locked.current&&!canSignOut))return;
   working.current=true;locked.current=true;safe.current=false;++sequence.current;setBusy(true);setData(null);setChosen(null);setStatus('Signing out');
   try{await logout();window.location.replace('/login');}
   catch{working.current=false;setBusy(false);setStatus('Sign out failed. Do not hand over this device.');}
 }
 const countForm=data&&currentChoice&&<form className={styles.card} onSubmit={save}>
    <h2 {...focus.titleProps}>{chosen.kind==='open'?'Opening count':chosen.kind==='close'?'Closing count':'Review count'} · {chosen.box.label}</h2>
    <fieldset className={styles.fields} disabled={busy||!safe.current}>
     {chosen.kind==='review'?<>
      <label>Decision<select required value={decision} onChange={e=>setDecision(e.target.value)}><option value="">Choose</option><option value="verified">Verified</option><option value="held">Hold for review</option></select></label>
      {decision==='verified'&&<><label>Actual opening amount<input type="number" min="0" step=".01" required value={opening} onChange={e=>setOpening(e.target.value)}/></label><label>Actual closing amount<input type="number" min="0" step=".01" required value={closing} onChange={e=>setClosing(e.target.value)}/></label></>}
     </>:<>
      <label>Count method<select value={countMode} onChange={e=>{setCountMode(e.target.value);setPieces({});setAmount('');}}><option value="manual">Enter total</option><option value="pieces">Count bills and coins</option></select></label>
      <label>Actual cash (PHP)<input type="number" min="0" max="9999999.99" step=".01" required readOnly={byPieces} value={byPieces?pieceResult?.total??'':amount} onChange={e=>setAmount(e.target.value)}/></label>
      {byPieces&&<div className={styles.full}><PHPDenominationInputs inputs={pieces} onChange={(id,value)=>setPieces(old=>({...old,[id]:value}))}/></div>}
     </>}
     <label className={styles.full}>{chosen.kind==='review'?'Review reason':chosen.kind==='close'?'Handover / discrepancy note':'Opening note'}<input required maxLength={400} value={note} onChange={e=>setNote(e.target.value)} placeholder={chosen.kind==='close'?'None if no outstanding issue':''}/></label>
    </fieldset>
    <button className="primary" disabled={busy||(byPieces&&(!pieceResult||Number(pieceResult.total)>9999999.99))}>Save {chosen.kind==='review'?'review':'count'}</button><button type="button" className="secondary" disabled={busy} onClick={()=>{focus.restore();setChosen(null);setError('');}}>Cancel</button>
  </form>;
 return <section className={styles.page}>
  <header className={styles.header}><div><h1>Cash counts</h1><p>{user.full_name||user.username} {data&&'· '+data.business_date}</p></div><button className="secondary" disabled={busy||(!canSignOut&&!locked.current)} onClick={signOut}>Sign out</button></header>
  <p role="status">{status}</p>{error&&<p role="alert">{error}</p>}
  {!data&&!locked.current&&<button className="secondary" disabled={busy} onClick={reload}>Check access</button>}
  {data?.mode==='staff'&&<section className={styles.card}><h2>My cash boxes</h2><p>Count actual cash. Close all open boxes before handing over.</p>
   {data.boxes.map(b=>{
    const kind=b.state==='Open'?'close':'open';
    const selected=currentChoice?.kind===kind&&currentChoice.box.key===b.key;
    return <article key={b.key} className={styles.entry}><strong>{b.label} · {b.state}</strong>
    {b.observation&&<PHPDenominationEvidence counts={b.observation.opening_denominations} label="Opening"/>}
    {b.observation&&<span>Opened {time(b.observation.opened_at)} · {money(b.observation.opening)}</span>}
    {b.state!=='In use'&&<button className="secondary" disabled={busy} {...focus.triggerProps(selected,()=>choose(kind,b))}>{b.state==='Open'?'Closing count':'Opening count'}: {b.label}</button>}
    {selected&&countForm}
    {b.state==='In use'&&<span>Another staff member has custody.</span>}
   </article>})}
   {ownOpen&&<p>Finish closing counts to sign out.</p>}
  </section>}
  {data?.mode==='owner'&&<section className={styles.card}><h2>Independent count review</h2><p>Compare physical evidence and the existing cash reconciliation. A reviewed count does not post or close the ledger.</p><a href="/cashflow/reconciliation">Open cash reconciliation</a>
   {data.has_more&&<p role="alert">Only 300 counts are shown. Older reviews may be missing.</p>}
   {data.entries.length===0&&<p>No count records.</p>}
   {data.entries.map(r=>{
    const selected=currentChoice?.kind==='review'&&currentChoice.box.id===r.id;
    return <article className={styles.entry} key={r.id}><strong>{r.label} · {r.status}</strong><span>{r.actor} · {r.business_date}</span>
     <span>Opening {money(r.opening)} · {time(r.opened_at)}</span>{r.closing!==null&&<span>Closing {money(r.closing)} · {time(r.closed_at)}</span>}
     <PHPDenominationEvidence counts={r.opening_denominations} label="Opening"/><PHPDenominationEvidence counts={r.closing_denominations} label="Closing"/>
     {r.opening_note&&<span>Opening note: {r.opening_note}</span>}{r.closing_note&&<span>Handover note: {r.closing_note}</span>}{r.closing_business_date&&r.closing_business_date!==r.business_date&&<span>Closing business date: {r.closing_business_date}</span>}{r.reviewed_at&&<span>{r.reviewer} · {time(r.reviewed_at)} · {r.review_reason}</span>}
     {r.status==='Awaiting owner review'&&<button className="secondary" disabled={busy} {...focus.triggerProps(selected,()=>choose('review',r))}>Review: {r.label}</button>}
     {selected&&countForm}
   </article>})}
  </section>}
  {data?.mode==='staff'&&<section className={styles.card}><h2>Today's counts</h2>{data.entries.length===0&&<p>No counts yet.</p>}
   {data.entries.map(r=><article key={r.id} className={styles.entry}><strong>{r.label} · {r.status}</strong><span>Opened {money(r.opening)} · {time(r.opened_at)}</span>{r.closed_at&&<span>Closed {money(r.closing)} · {time(r.closed_at)}</span>}<PHPDenominationEvidence counts={r.opening_denominations} label="Opening"/><PHPDenominationEvidence counts={r.closing_denominations} label="Closing"/></article>)}
  </section>}
 </section>
}
export default function CashCustodyPage(){const {user}=useAppShell();return user?.id?<Work key={user.id} user={user}/>:null;}
