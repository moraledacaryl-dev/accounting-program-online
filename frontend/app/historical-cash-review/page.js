'use client';
import {useCallback,useEffect,useRef,useState} from 'react';
import {request,me} from '../../lib/api';
import {useAppShell} from '../../components/app-shell/AppShellContext';
import useCashActionFocus from '../../components/cashflow/useCashActionFocus';
import styles from '../daily-cash-entry/daily-cash.module.css';

function kind(value,category,note){
 const s=value.toLowerCase(), c=category.toLowerCase(), n=note.toLowerCase(), combined=s+' '+c+' '+n;
 if(s.includes('noncash')||c.includes('discount'))return 'noncash_discount';
 if(s.includes('transfer')||s.includes('remittance')||s.includes('custody'))return 'transfer_candidate';
 if(combined.includes('refund')||combined.includes('cash back'))return 'refund_candidate';
 if(combined.includes('cash advance')||combined.includes('salary advance'))return 'cash_advance_candidate';
 if(s.includes('correction')||s.includes('owner review')||c.includes('reconcile')||c.includes('sales')||c.includes('other income')||c.includes('donations')||n.includes('discount'))return 'other_hold';
 if(s.includes('expense')||s.includes('money out'))return 'expense_candidate';
 if(s.includes('receipt'))return 'receipt_candidate';
 return 'other_hold';
}
// Paste a Google Sheets staging range A:M. Preserve source strings; do not infer dates/accounts.
function parseStaging(input){
 const rows=[];let cells=[],value='',quoted=false;
 for(let i=0;i<input.length;i++){
   const c=input[i];
   if(quoted){if(c==='"'&&input[i+1]==='"'){value+='"';i++}else if(c==='"'){quoted=false}else value+=c}
   else if(c==='"'&&value===''){quoted=true}
   else if(c==='\t'){cells.push(value);value=''}
   else if(c==='\n'){cells.push(value.replace(/\r$/,''));if(cells.some(Boolean))rows.push(cells);cells=[];value=''}
   else value+=c;
 }
 if(quoted)throw new Error('Unclosed quote in source range.');
 cells.push(value.replace(/\r$/,''));if(cells.some(Boolean))rows.push(cells);
 const data=rows.filter(r=>r[1]&&r[1]!=='Stable review ref');
 if(!data.length)throw new Error('Paste at least one data row from columns A:M.');
 if(data.length>2400)throw new Error('Choose no more than 2,400 rows at a time.');
 return data.map(r=>{
   if(r.length<12||r.length>13||!r[1]||!r[10]||!r[11])throw new Error('Each source row needs all 13 tab-separated columns, including its evidence and hold reason.');
   const amount=r[7]?.trim().replaceAll(',','').replace(/^₱/,'')||null;
   if(amount!==null&&!/^\d+(\.\d{1,2})?$/.test(amount))throw new Error('Use a positive source amount or leave unknown blank.');
   return {source_ref:r[1].trim(),source_date:r[2]?.trim()||'Undated source — unresolved',kind:kind(r[3]||'',r[6]||'',r[8]||''),amount,
     source_account:r[4]||'',destination:r[5]||'',source_category:r[6]||'',source_note:r[8]||'',
     hold_reason:r[10],source_link:r[11],other_source_link:r[12]||''};
 });
}
function Workspace({user}){
 const [raw,setRaw]=useState(''),[preview,setPreview]=useState([]),[rows,setRows]=useState([]),[total,setTotal]=useState(0),[offset,setOffset]=useState(0),[notice,setNotice]=useState('Checking owner access'),[error,setError]=useState(''),[busy,setBusy]=useState(false),[ready,setReady]=useState(false),[selection,setSelection]=useState(null),[decision,setDecision]=useState('held'),[reason,setReason]=useState('');
 const focus=useCashActionFocus(selection);
 const requestedOffset=useRef(0);
 const [readFailed,setReadFailed]=useState(false);
 const safe=useRef(false),seq=useRef(0),working=useRef(false);
 const api=useCallback((path,init={})=>request('/historical-cash-evidence'+path,{...init,headers:{...(init.headers||{}),'X-Historical-Cash-Operator':String(user.id)}}),[user.id]);
 const check=useCallback(async()=>{
   const current=await me();
   if(current?.id!==user.id||current.role!=='owner'||current.must_change_password)throw new Error('Account changed. Reopen historical cash review.');
 },[user.id]);
 const load=useCallback(async(page=requestedOffset.current)=>{
   requestedOffset.current=page;
   setReadFailed(false);
   const n=++seq.current;safe.current=false;setReady(false);setRows([]);setSelection(null);setRaw('');setPreview([]);setNotice('Checking owner access');if(document.hidden)return;
   try{await check(); const result=await api('/?offset='+page+'&limit=50');if(n!==seq.current)return;
     if(!Array.isArray(result?.rows))throw new Error('Historical review unavailable.');
     setRows(result.rows);setTotal(result.total);setOffset(page);safe.current=true;setReady(true);setNotice('Source evidence only · Nothing posted.');
   }catch(e){if(n===seq.current){setReadFailed(true);setNotice(e.message||'Historical review unavailable.');}}
 },[api,check]);
 useEffect(()=>{void load();const reload=()=>{if(document.hidden){safe.current=false;++seq.current;setReady(false);setRows([]);setSelection(null);setRaw('');setPreview([]);setNotice('Reopen after checking owner access.');return;}if(!working.current)void load()};const restore=e=>{if(e.persisted)reload()};window.addEventListener('focus',reload);document.addEventListener('visibilitychange',reload);window.addEventListener('pageshow',restore);return()=>{safe.current=false;++seq.current;window.removeEventListener('focus',reload);document.removeEventListener('visibilitychange',reload);window.removeEventListener('pageshow',restore)}},[load]);
 function validate(){try{setError('');setPreview(parseStaging(raw));}catch(e){setPreview([]);setError(e.message)}}
 async function stage(){
   if(!safe.current||working.current||!preview.length)return;
   working.current=true;setBusy(true);setError('');let count=0,replayed=0;
   try{
     for(let i=0;i<preview.length;i+=100){
       if(!safe.current||document.hidden)throw new Error('Browser session changed or hidden; remaining rows not saved.');
       await check();
       const result=await api('/stage',{method:'POST',body:JSON.stringify({rows:preview.slice(i,i+100)})});
       count+=result.created;replayed+=result.already_staged;setNotice(count+' new source rows staged · '+replayed+' already staged · Nothing posted.');
     }
     await load(0);setNotice(count+' new source rows staged · '+replayed+' already staged · Nothing posted.');
   }catch(e){setError((e.message||'Could not stage all rows.')+' '+count+' new rows saved before stop. Retry the exact range safely.');safe.current=false;setReady(false);setRows([]);setSelection(null);setRaw('');setPreview([]);}
   finally{working.current=false;setBusy(false)}
 }
 async function review(e){e.preventDefault();if(!safe.current||working.current||!selection||!reason.trim())return;working.current=true;setBusy(true);setError('');
   try{await check();await api('/'+selection.id+'/review',{method:'POST',body:JSON.stringify({decision,reason,content_hash:selection.content_hash})});await load(offset);setReason('');setNotice('Evidence review saved · Nothing posted.')}
   catch(err){setError(err.message||'Review unavailable.');safe.current=false;setReady(false);setRows([]);setSelection(null)}
   finally{working.current=false;setBusy(false)}
 }
 return <section className={styles.page}>
 <header className={styles.header}><div><h1>Historical cash review</h1><p>Evidence only. No cash balances, journals, or posted transactions change.</p></div><a href="/account-setup">Account identities</a></header>
 <p role="status">{notice}</p>{error&&<p role="alert">{error}</p>}
 {readFailed&&<button type="button" className="secondary" disabled={busy} onClick={()=>load()}>Retry evidence list</button>}
 {ready&&<>
 <section className={styles.card}><h2>Stage source rows</h2><p>Copy columns A:M from your reviewed historical staging sheet and paste below. Every source reference is immutable. Exact retries are safe; a changed reference is blocked.</p>
 <label>Historical source rows<textarea style={{width:'100%',minWidth:0}} aria-label="Historical source rows" rows={7} value={raw} disabled={busy} onChange={e=>{setRaw(e.target.value);setPreview([])}}/></label>
 <div className="row wrap"><button type="button" className="secondary" onClick={validate} disabled={!raw.trim()||busy}>Preview rows</button><button type="button" onClick={stage} disabled={!preview.length||busy}>Stage evidence only</button></div>
 {!!preview.length&&<div><strong>{preview.length} source rows ready to stage</strong><p>All retain their source hold reasons; not posted.</p>{preview.slice(0,5).map((r,i)=><article className={styles.entry} key={i}><strong>{r.source_ref} · {r.amount??'Amount unknown'}</strong><span>{r.kind.replaceAll('_',' ')} · {r.source_account||'Unmapped source'}</span><span>{r.hold_reason}</span></article>)}</div>}
 </section>
 <section className={styles.card}><h2>Staged evidence ({total})</h2><p>Source observations never affect the ledger. Review confirms what the evidence shows, not a posting or permission to move money.</p>
 {total===0&&<p>No historical evidence staged yet.</p>}
 {rows.map(r=><article className={styles.entry} key={r.id}><strong>{r.source.source_ref} · {r.source.amount??'Amount unknown'}</strong><span>{r.source.source_date} · {r.source.kind.replaceAll('_',' ')} · {r.source.source_account||'Unmapped source'} → {r.source.destination||'Unmapped destination'}</span><span>{r.source.source_category} · {r.source.source_note}</span><span>{r.source.hold_reason}</span><a href={r.source.source_link} target="_blank" rel="noreferrer">Source evidence</a>{r.source.other_source_link&&<a href={r.source.other_source_link} target="_blank" rel="noreferrer">Related evidence</a>}<span>Staged by {r.created_by} · {r.created_at}</span><span>{r.review_decision?r.review_decision.replaceAll('_',' ')+' · '+r.review_reason+' · '+r.reviewed_by+' · '+r.reviewed_at:'Awaiting evidence review'} · Not posted</span>{!r.review_decision&&<button type="button" className="secondary" disabled={busy} {...focus.triggerProps(selection?.id===r.id,()=>{setSelection(r);setDecision('held');setReason('')})}>Review source {r.source.source_ref}</button>}
   {selection?.id===r.id&&<form className={styles.card} onSubmit={review}><h2 {...focus.titleProps}>Review {selection.source.source_ref}</h2><label>Evidence decision<select value={decision} onChange={e=>setDecision(e.target.value)}><option value="held">Keep held</option><option value="evidence_checked">Evidence checked; still not posted</option><option value="excluded_duplicate">Exclude duplicate/noncash</option></select></label><label>Review reason<textarea style={{width:'100%',minWidth:0}} value={reason} required maxLength={1000} onChange={e=>setReason(e.target.value)}/></label><button disabled={busy||!reason.trim()}>Save evidence review</button><button type="button" className="secondary" onClick={()=>{focus.restore();setSelection(null)}}>Cancel</button></form>}
 </article>)}
 <div className="row wrap"><button type="button" className="secondary" disabled={offset===0||busy} onClick={()=>load(Math.max(0,offset-50))}>Previous</button><span>{total?offset+1:0}–{Math.min(total,offset+50)} of {total}</span><button type="button" className="secondary" disabled={offset+50>=total||busy} onClick={()=>load(offset+50)}>Next</button></div>
 </section>
 </>}
 </section>
}
export default function Page(){const {user,loaded}=useAppShell();if(!loaded)return null;if(user?.role!=='owner')return <p>Owner access only.</p>;return <Workspace key={user.id} user={user}/>}
