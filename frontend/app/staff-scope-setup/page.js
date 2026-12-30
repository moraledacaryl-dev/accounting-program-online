'use client';
import {useCallback,useEffect,useRef,useState} from 'react';
import {request,me} from '../../lib/api';
import {useAppShell} from '../../components/app-shell/AppShellContext';
import styles from '../daily-cash-entry/daily-cash.module.css';
function Setup({user}){
 const [data,setData]=useState(null),[status,setStatus]=useState('Checking owner access'),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 const [local,setLocal]=useState(''),[canonical,setCanonical]=useState(''),[profile,setProfile]=useState(''),[keys,setKeys]=useState([]),[manual,setManual]=useState(false),[custody,setCustody]=useState(false),[online,setOnline]=useState(false),[reason,setReason]=useState(''),[verified,setVerified]=useState(false);
 const safe=useRef(false),seq=useRef(0),working=useRef(false);
 const api=useCallback((path,init={})=>request('/staff-scope-setup'+path,{...init,headers:{...(init.headers||{}),'X-Staff-Scope-Operator':String(user.id)}}),[user.id]);
 const reload=useCallback(async()=>{const n=++seq.current;safe.current=false;setVerified(false);setData(null);setError('');setStatus('Checking owner access');if(document.hidden)return;
  try{const current=await me();if(n!==seq.current)return;if(current?.id!==user.id||current.role!=='owner'||current.must_change_password){setStatus('Account changed. Reopen staff scope review.');return}
   const result=await api('/readiness');if(n!==seq.current)return;setData(result);safe.current=true;setStatus('Review loaded');}
  catch{if(n===seq.current)setStatus('Staff scope review unavailable.')}
 },[api,user.id]);
 useEffect(()=>{void reload();const restore=e=>{if(e.persisted)void reload()};window.addEventListener('focus',reload);document.addEventListener('visibilitychange',reload);window.addEventListener('pageshow',restore);return()=>{++seq.current;safe.current=false;window.removeEventListener('focus',reload);document.removeEventListener('visibilitychange',reload);window.removeEventListener('pageshow',restore)}},[reload]);
 const candidate=data?.users?.find(r=>String(r.id)===local&&r.zero_generic_roles&&!r.reviewed);
 const ref=data?.canonical?.find(r=>r.staff_id===canonical&&!r.reviewed);
 const preset=data?.profiles?.find(p=>p.key===profile&&ref?.profiles.includes(p.key));
 const selectionReady=!!candidate&&!!ref&&!!preset&&keys.every(k=>preset.account_keys.includes(k))&&
  (manual||custody||online)&&(!(manual||custody)||keys.length>0)&&(!online||(preset.online_receipts_allowed&&keys.includes('reception_drawer')));
 function changeProfile(value){setProfile(value);setKeys([]);setManual(false);setCustody(false);setOnline(false);setVerified(false)}
 function reset(){setLocal('');setCanonical('');changeProfile('');setReason('')}
 async function save(e){e.preventDefault();if(working.current||!safe.current||!verified||!reason.trim()||!selectionReady)return;
  working.current=true;setBusy(true);setError('');
  try{await api('/review',{method:'POST',body:JSON.stringify({local_user_id:Number(local),canonical_staff_id:canonical,profile,account_keys:keys,manual_cash:manual,custody,online_receipts:online,reason,identity_verified:true})});
   reset();await reload();setStatus('Scope review saved. No access granted.');}
  catch(e){setError(e.message||'Could not save review.');if(e.message?.startsWith('Account changed.')){safe.current=false;setData(null);setStatus('Account changed. Reopen staff scope review.');}}
  finally{working.current=false;setBusy(false)}
 }
 return <section className={styles.page}><header className={styles.header}><div><h1>Named staff readiness</h1><p>Review identity and assigned duties. This does not grant access.</p></div><a href="/account-setup">Account identities</a></header>
 <p role="status">{status}</p>{error&&<p role="alert">{error}</p>}
 {data&&<>
  {data.reception_setup&&<section className={styles.card}>
   <h2>Reception setup</h2>
   <div className={styles.fields}>{Object.entries(data.reception_setup).map(([label,status])=>
    <div className={styles.entry} key={label}><strong>{label}</strong><span>{status}</span></div>)}</div>
   <p>Online receipts · {data.flags_enabled.online_receipts?'Configured on':'Off'}</p>
   <p>Setup only. Verify opening counts, custody handover and Operations shift closure separately.</p>
   <div className={styles.fields}><a href="#named-review">Review an employee</a><a href="#scopes">Check reviewed scopes</a></div>
  </section>}
  <section className={styles.card}><h2>Current readiness</h2><p>{data.users.length} active named Staff accounts · {data.canonical.length} eligible canonical staff references</p>
   <p>{data.users.length===0?'No actual named bare Staff accounts found. Create named logins only with owner approval.':''}</p>
   {data.users.map(r=><article key={r.id} className={styles.entry}><strong>{r.full_name||r.username}</strong><span>{r.username} · {r.password_change_required?'Password change required':'Password setup complete'}</span><span>{r.zero_generic_roles?'No generic grants':'Generic role/override must be resolved'} · {r.reviewed?'Review recorded':'Not reviewed'}</span></article>)}
   <p>Manual cash: {data.flags_enabled.manual_cash?'Configured on':'Off'} · Custody: {data.flags_enabled.custody?'Configured on':'Off'} · Online receipts: {data.flags_enabled.online_receipts?'Configured on':'Off'}</p>
  </section>
  <form id="named-review" className={styles.card} onSubmit={save}><h2>Review a named staff member</h2><p>Confirm the selected employee, cash boxes, requested duties and reason. Access refreshes or edits require confirmation again.</p><fieldset disabled={busy||!safe.current} className={styles.fields}>
   <label>Accounting login<select required value={local} onChange={e=>{setLocal(e.target.value);setVerified(false)}}><option value="">Choose</option>{data.users.filter(r=>r.zero_generic_roles&&!r.reviewed).map(r=><option key={r.id} value={r.id}>{r.full_name||r.username} · {r.username}</option>)}</select></label>
   <label>Canonical Staff<select required value={canonical} onChange={e=>{setCanonical(e.target.value);changeProfile('')}}><option value="">Choose</option>{data.canonical.filter(r=>!r.reviewed).map(r=><option key={r.staff_id} value={r.staff_id}>{r.name} · {r.employee_code}</option>)}</select></label>
   <label>Department duties<select required disabled={!ref} value={profile} onChange={e=>changeProfile(e.target.value)}><option value="">Choose</option>{data.profiles.filter(p=>ref?.profiles.includes(p.key)).map(p=><option key={p.key} value={p.key}>{p.label}</option>)}</select></label>
   {preset&&<div className={styles.full}><strong>Assigned cash boxes</strong>{preset.account_keys.map(k=><label key={k}><span><input type="checkbox" checked={keys.includes(k)} onChange={e=>{setKeys(old=>e.target.checked?[...old,k]:old.filter(x=>x!==k));setVerified(false)}}/> {k.replaceAll('_',' ')} · {data.accounts[k]?.ready?'Ready mapping':'Not ready'}</span></label>)}
    <label><span><input type="checkbox" checked={manual} onChange={e=>{setManual(e.target.checked);setVerified(false)}}/> Request manual cash review</span></label>
    <label><span><input type="checkbox" checked={custody} onChange={e=>{setCustody(e.target.checked);setVerified(false)}}/> Request physical cash counts</span></label>
    {preset.online_receipts_allowed&&<label><span><input type="checkbox" checked={online} onChange={e=>{setOnline(e.target.checked);setVerified(false)}}/> Request online receipt evidence</span></label>}
   </div>}
   <label className={styles.full}>Review reason<input required maxLength={400} value={reason} onChange={e=>{setReason(e.target.value);setVerified(false)}}/></label>
   <label className={styles.full}><span><input type="checkbox" disabled={!selectionReady||!reason.trim()} checked={verified} onChange={e=>setVerified(e.target.checked)}/> I verified these are the same named employee and approved duties.</span></label>
  </fieldset><button className="primary" disabled={busy||!verified||!reason.trim()||!selectionReady}>Save scope review</button></form>
  <section className={styles.card}><h2 id="scopes">Reviewed scopes</h2>
   {data.drafts.length===0?<p>No scope reviews yet.</p>:<p>Checked against Accounting’s last Staff import. Live Staff status and sign-in remain unverified.</p>}
   {data.drafts.map(r=><article className={styles.entry} key={r.id}>
    <strong>{r.username} · {r.state}</strong>
    <span>{r.employee_code} · {r.profile} · Staff ID {r.canonical_staff_id}</span>
    <span>Identity · {r.current_identity||'Unknown'}</span>
    {r.online_receipts&&<span>Online receipts · {r.online_link||'Unknown'}</span>}
    {Object.entries(r.reception_checks||{}).map(([label,status])=><span key={label}>{label} · {status}</span>)}
    <details><summary>At the time of review</summary>{r.blockers.map((v,i)=><p key={i}>{v}</p>)}</details>
   </article>)}
  </section>
 </>}
 </section>
}
export default function StaffScope(){const {user}=useAppShell();return user?.role==='owner'?<Setup key={user.id} user={user}/>:<section><h1>Staff scope review</h1><p>Owner access only.</p></section>}
