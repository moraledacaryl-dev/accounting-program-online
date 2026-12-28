'use client';

import { poolReviewDate } from '../../lib/poolReviewDate';

import {useEffect,useRef,useState} from 'react';
import {useAppShell} from '../../components/app-shell/AppShellContext';
import {me,request,API_BASE} from '../../lib/api';
import styles from '../pool-cash-proof/pool-cash.module.css';
const methods={cash:'Cash',gcash:'GCash',bank_transfer:'Bank transfer'};
const newDay=()=>{const p=Object.fromEntries(new Intl.DateTimeFormat('en-US',{timeZone:'Asia/Manila',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date()).map(x=>[x.type,x.value]));return p.year+'-'+p.month+'-'+p.day;};
const blank=()=>Object.fromEntries(Object.keys(methods).map(x=>[x,{receipt_count:'',adults:'',children:'',amount:''}]));
const php=n=>new Intl.NumberFormat('en-PH',{style:'currency',currency:'PHP'}).format(n/100);
const cents=s=>{const p=s.match(/^(\d+)(?:\.(\d{1,2}))?$/);if(!p)throw Error('Enter amounts with up to two decimal places.');return Number(p[1])*100+Number((p[2]||'').padEnd(2,'0'));};
const photo=file=>new Promise((resolve,reject)=>{const r=new FileReader();r.onload=()=>resolve(String(r.result).split(',')[1]);r.onerror=reject;r.readAsDataURL(file);});
function Work({user}){
 const [day,setDay]=useState(()=>poolReviewDate() || newDay()),[data,setData]=useState(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 const [selected,setSelected]=useState([]),[proof,setProof]=useState(blank),[file,setFile]=useState(null),[note,setNote]=useState(''),[plain,setPlain]=useState(false);
 const seq=useRef(0),working=useRef(false),retry=useRef(null);
 const check=async()=>{const current=await me();if(current?.id!==user.id||current?.role!=='owner'||current?.must_change_password){setData(null);throw Error('Account changed. Reopen Pool register.');}};
 const scoped=(path,init={})=>request('/pool-complete-day'+path,{...init,headers:{...(init.headers||{}),'X-Pool-Register-Operator':String(user.id)}});
 function reset(){setSelected([]);setProof(blank());setFile(null);setNote('');setPlain(false);retry.current=null;}
 async function read(){const id=++seq.current;setData(null);setError('');if(document.hidden)return;try{await check();const r=await scoped('/owner/'+day);if(id===seq.current)setData(r);}catch(e){if(id===seq.current)setError(e.message||'Complete Pool register unavailable.');}}
 useEffect(()=>{reset();read();const focus=async()=>{try{await check();}catch(e){reset();setError(e.message||'Account changed.');}};const visibility=()=>{if(document.hidden){++seq.current;setData(null);reset();}else read();};window.addEventListener('focus',focus);document.addEventListener('visibilitychange',visibility);return()=>{++seq.current;window.removeEventListener('focus',focus);document.removeEventListener('visibilitychange',visibility);}; // eslint-disable-next-line react-hooks/exhaustive-deps
 },[day,user.id]);
 async function submit(e){
  e.preventDefault();if(working.current||!data?.candidate||!file||!plain)return;
  working.current=true;setBusy(true);setError('');
  try{
   await check();if(file.size>5*1024*1024||!['application/pdf','image/jpeg','image/png'].includes(file.type))throw Error('Choose the complete original register PDF or image, up to 5 MB.');
   const totals={};for(const [method,p] of Object.entries(proof)){if(Object.values(p).some(v=>!v.trim()))throw Error('Enter each actual register total, including zero when shown.');totals[method]={receipt_count:Number(p.receipt_count),adults:Number(p.adults),children:Number(p.children),centavos:cents(p.amount)};}
   const payload={business_date:day,prior_id:data.certificate_id,selected_transaction_ids:selected,totals,no_adjustments:true,registry_note:note,register_mime:file.type,register_base64:await photo(file)};
   const signature=JSON.stringify(payload);if(retry.current?.signature!==signature)retry.current={signature,key:crypto.randomUUID()};
   await scoped('/owner/certify',{method:'POST',body:JSON.stringify({...payload,request_key:retry.current.key})});
   reset();await read();
  }catch(e){setError(e.message||'Register certificate not saved. Retry without changing the evidence.');}finally{working.current=false;setBusy(false);}
 }
 return <main className={styles.page}><header><div><span>Owner review</span><h1>Complete Pool register</h1></div><nav aria-label="Resolve Pool receipts" className={styles.links}>
   <a href="/daily-cash-entry">Review cash entries</a>
   <a href={'/pool-cash-proof?pool_day='+day}>Pool cash proof</a>
   <a href={'/reception-payments?pool_day='+day}>Review online receipts</a>
  </nav></header>
  <label>Business date<input type="date" max={newDay()} value={day} onChange={e=>setDay(e.target.value)}/></label>
  <p>Check the complete actual Pool receipt register. This does not use the Security count or post any payment.</p>
  {error&&<p role="alert" className={styles.hold}>{error}</p>}
  {!data?<p>{error?'No current complete proof.':'Checking sources…'}</p>:data.complete?<section className={styles.summary}><strong>Complete recorded receipt source verified</strong><span>Current source still matches the independent register.</span><a href={API_BASE+'/pool-complete-day/owner/register/'+data.certificate_id}>Open original register</a></section>:<p className={styles.hold}>{data.hold_reason}</p>}
  {!data?.complete&&data?.candidate&&<form onSubmit={submit} className={styles.card}>
   <h2>Match the original register</h2><p>Select the exact receipts shown on the complete register. All channels must be covered.</p>
   {data.candidate.members.length?<div className={styles.scroll}><table><thead><tr><th scope="col">Include</th><th scope="col">Receipt</th><th scope="col">Tender</th><th scope="col">Adults</th><th scope="col">Children</th><th scope="col">Amount</th></tr></thead><tbody>
    {data.candidate.members.map(row=><tr key={row.transaction_id}><td><input aria-label={'Match receipt '+row.receipt_no} type="checkbox" checked={selected.includes(row.transaction_id)} onChange={e=>setSelected(old=>e.target.checked?[...old,row.transaction_id]:old.filter(x=>x!==row.transaction_id))}/></td><th scope="row">{row.receipt_no}</th><td>{methods[row.method]}</td><td>{row.adults}</td><td>{row.children}</td><td>{php(row.centavos)}</td></tr>)}
   </tbody></table></div>:<p>No eligible receipt records. A real zero register is still required.</p>}
   {Object.entries(methods).map(([method,label])=><fieldset key={method} className={styles.form}><legend>{label} — actual register totals</legend>{[['receipt_count','Receipts'],['adults','Paid adults'],['children','Paid children'],['amount','Amount (PHP)']].map(([key,title])=><label key={key}>{title}<input aria-label={label+' '+title} type="number" min="0" step={key==='amount'?'0.01':'1'} required value={proof[method][key]} onChange={e=>setProof(old=>({...old,[method]:{...old[method],[key]:e.target.value}}))}/></label>)}</fieldset>)}
   <div className={styles.form}><label>Original complete register PDF or photo<input required type="file" accept="application/pdf,image/jpeg,image/png" onChange={e=>setFile(e.target.files?.[0]||null)}/></label><label>What complete register was checked?<textarea required minLength={10} maxLength={1000} value={note} onChange={e=>setNote(e.target.value)}/></label>
   <label><input required type="checkbox" checked={plain} onChange={e=>setPlain(e.target.checked)}/>The original register shows no unresolved discounts, adjustments, refunds or mixed payments.</label>
   <button disabled={busy||selected.length!==data.candidate.members.length} type="submit">Record complete register proof</button></div>
  </form>}
  {!data?.complete&&!data?.candidate&&data&&<p>Cash or online evidence is incomplete. Keep the total unavailable until the original source is verified.</p>}
 </main>;
}
export default function Page(){const {user,loaded}=useAppShell();if(!loaded)return null;if(!user||user.role!=='owner')return <main className={styles.page}><h1>Owner review only</h1></main>;return <Work key={user.id} user={user}/>;}
