'use client';

import { poolReviewDate } from '../../lib/poolReviewDate';

import { useEffect, useRef, useState } from 'react';
import { request, me } from '../../lib/api';
import { useAppShell } from '../../components/app-shell/AppShellContext';
import styles from './pool-cash.module.css';

const dayNow=()=>{const p=Object.fromEntries(new Intl.DateTimeFormat('en-US',{timeZone:'Asia/Manila',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date()).map(x=>[x.type,x.value]));return p.year+'-'+p.month+'-'+p.day;};
const php=cents=>new Intl.NumberFormat('en-PH',{style:'currency',currency:'PHP'}).format(cents/100);
const timeLabel=value=>value?new Date(value).toLocaleString('en-PH',{timeZone:'Asia/Manila'}):'—';
function Work({user}) {
  const [day,setDay]=useState(()=>poolReviewDate() || dayNow()),[data,setData]=useState(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
  const [chosen,setChosen]=useState(null),[receipt,setReceipt]=useState(''),[amount,setAmount]=useState(''),[adults,setAdults]=useState(''),[childrenCount,setChildrenCount]=useState(''),[entered,setEntered]=useState(''),[note,setNote]=useState(''),[photo,setPhoto]=useState(null);
  const [closeCount,setCloseCount]=useState(''),[closeCash,setCloseCash]=useState(''),[closeNote,setCloseNote]=useState('');
  const seq=useRef(0),entryKey=useRef(null),closeKey=useRef(null),working=useRef(false);
  const auth=async()=>{
    const current=await me();
    if(current?.id!==user.id||current?.role!=='owner'||current?.must_change_password){setData(null);throw new Error('Account changed. Reopen this page.');}
  };
  const scoped=(path,init={})=>request('/pool-cash-certification'+path,{...init,headers:{...(init.headers||{}),'X-Pool-Cash-Operator':String(user.id)}});
  async function refresh(){
    const active=++seq.current;setData(null);setError('');
    if(document.hidden)return;
    try{await auth();const result=await scoped('/owner/'+day);if(active===seq.current)setData(result);}
    catch(e){if(active===seq.current)setError(e?.message||'Pool cash proof unavailable.');}
  }
  useEffect(()=>{
    setChosen(null);entryKey.current=null;closeKey.current=null;setPhoto(null);refresh();
    const onVisible=()=>{if(document.hidden){++seq.current;setData(null);setChosen(null);setPhoto(null);}else refresh();};
    const onFocus=()=>refresh();
    document.addEventListener('visibilitychange',onVisible);window.addEventListener('focus',onFocus);
    return()=>{++seq.current;document.removeEventListener('visibilitychange',onVisible);window.removeEventListener('focus',onFocus);};
    // Refresh is deliberately keyed by account and selected business date.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[day,user.id]);
  function select(r){setChosen(r);setReceipt('');setAmount('');setAdults('');setChildrenCount('');setEntered('');setNote('');setPhoto(null);entryKey.current=null;}
  async function save(e){
    e.preventDefault();if(working.current||!chosen||!photo||!entered||!adults.trim()||!childrenCount.trim())return;
    working.current=true;setBusy(true);setError('');
    try{
      await auth();if(photo.size>2*1024*1024||!['image/jpeg','image/png'].includes(photo.type))throw new Error('Choose a JPEG or PNG under 2 MB.');
      const content=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(String(reader.result).split(',')[1]);reader.onerror=reject;reader.readAsDataURL(photo);});
      const payload={business_date:day,receipt_no:receipt,amount,adults:Number(adults),children:Number(childrenCount),
        first_entry_at:entered+':00+08:00',proof_note:note,photo_mime:photo.type,photo_base64:content};
      const signature=JSON.stringify(payload);
      if(entryKey.current?.signature!==signature)entryKey.current={signature,key:crypto.randomUUID()};
      await scoped('/owner/receipt/'+chosen.id,{method:'POST',body:JSON.stringify({...payload,request_key:entryKey.current.key})});
      select(null);await refresh();
    }catch(e){setError(e?.message||'Receipt proof was not saved. Retry without changing it.');}
    finally{working.current=false;setBusy(false);}
  }
  async function close(e){
    e.preventDefault();if(working.current||!data?.custody||!closeCount.trim()||!closeCash.trim())return;
    working.current=true;setBusy(true);setError('');
    try{
      await auth();const payload={business_date:day,custody_id:data.custody.id,prior_id:data.latest_close_id,
        expected_receipt_count:Number(closeCount),expected_cash:closeCash,proof_note:closeNote};
      const signature=JSON.stringify(payload);
      if(closeKey.current?.signature!==signature)closeKey.current={signature,key:crypto.randomUUID()};
      await scoped('/owner/close',{method:'POST',body:JSON.stringify({...payload,request_key:closeKey.current.key})});
      setCloseCount('');setCloseCash('');setCloseNote('');await refresh();
    }catch(e){setError(e?.message||'Cash close was not recorded.');}
    finally{working.current=false;setBusy(false);}
  }
  return <main className={styles.page}>
    <header><div><span>Owner review</span><h1>Pool cash proof</h1></div><a href="/daily-cash-entry">Daily Cash</a></header>
    <label>Business date <input type="date" value={day} max={dayNow()} onChange={e=>setDay(e.target.value)}/></label>
    <p className={styles.hold}>Cash proof only. GCash, bank or mixed pool payments are not yet verified. Full pool reconciliation remains unavailable.</p>
    {error&&<p role="alert" className={styles.hold}>{error}</p>}
    {!data?<p>{error?'No current proof available.':'Checking proof…'}</p>:<>
      <p>{timeLabel(data.window[1])} – {timeLabel(data.window[2])} (Manila)</p>
      <section className={styles.card}><h2>Pool cash receipts</h2>
        {data.receipts.length===0?<p>No cash receipt records found. This is not a confirmed zero.</p>:<div className={styles.scroll}><table><thead><tr><th scope="col">Receipt</th><th scope="col">Cash</th><th scope="col">Adults</th><th scope="col">Children</th><th scope="col">Proof</th></tr></thead><tbody>
        {data.receipts.map(r=><tr key={r.id}><th scope="row">{r.receipt_no}</th><td>{php(Number(r.amount)*100)}</td><td>{r.adults}</td><td>{r.children}</td><td>{r.proof_valid?'Recorded':r.proof_id?'Needs review':r.status==='approved'?<button type="button" onClick={()=>select(r)}>Check receipt</button>:r.status==='cancelled'?'Cancelled':'Awaiting approval'}</td></tr>)}
        </tbody></table></div>}
        {chosen&&<form onSubmit={save} className={styles.form}><h3>Check original receipt</h3><p>Use the original receipt showing the first entry time. Do not guess from the payment time.</p>
        <label>Receipt number<input required value={receipt} onChange={e=>setReceipt(e.target.value)}/></label>
        <label>Cash amount (PHP)<input required type="number" min=".01" step=".01" value={amount} onChange={e=>setAmount(e.target.value)}/></label>
        <label>Paid adults<input required type="number" min="0" max="1000" step="1" value={adults} onChange={e=>setAdults(e.target.value)}/></label>
        <label>Paid children<input required type="number" min="0" max="1000" step="1" value={childrenCount} onChange={e=>setChildrenCount(e.target.value)}/></label>
        <label>Actual first entry (Manila)<input required type="datetime-local" value={entered} onChange={e=>setEntered(e.target.value)}/></label>
        <label>Original receipt photo<input type="file" accept="image/jpeg,image/png" required onChange={e=>setPhoto(e.target.files?.[0]||null)}/></label>
        <label>What confirms this first entry?<textarea required minLength={10} maxLength={500} value={note} onChange={e=>setNote(e.target.value)}/></label>
        <div className={styles.actions}><button disabled={busy} type="submit">Record proof</button><button type="button" onClick={()=>select(null)} disabled={busy}>Cancel</button></div></form>}
      </section>
      <section className={styles.card}><h2>Pool Money cash close</h2>
        {data.cash_close?<div className={styles.summary}><strong>{php(data.cash_close.cash_centavos)}</strong><span>{data.cash_close.adults} adults · {data.cash_close.children} children · {data.cash_close.receipt_count} receipts</span><span>Cash proof only · {timeLabel(data.cash_close.verified_at)}</span></div>:<p role="status">{data.hold_reason}</p>}
        {!data.cash_close&&data.custody?.reviewed?<form className={styles.form} onSubmit={close}>
          <p>Verified box: opening {data.custody.opening} · closing {data.custody.closing} PHP.</p>
          <label>Independently checked receipt count<input required type="number" min="0" max="1000" step="1" value={closeCount} onChange={e=>setCloseCount(e.target.value)}/></label>
          <label>Independently checked cash total (PHP)<input required type="number" min="0" step=".01" value={closeCash} onChange={e=>setCloseCash(e.target.value)}/></label>
          <label>Receipt register checked<textarea required minLength={10} maxLength={500} value={closeNote} onChange={e=>setCloseNote(e.target.value)}/></label>
          <button disabled={busy} type="submit">Record cash close proof</button>
        </form>:!data.cash_close?<p>Complete and independently review the Pool Money cash box counts first.</p>:null}
      </section>
    </>}
  </main>;
}
export default function Page(){const {user,loaded}=useAppShell();if(!loaded)return null;if(!user||user.role!=='owner')return <main className={styles.page}><h1>Owner review only</h1></main>;return <Work key={user.id} user={user}/>;}
