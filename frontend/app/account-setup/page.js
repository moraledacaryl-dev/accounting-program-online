'use client';
import {useEffect,useRef,useState,useCallback} from 'react';
import {request,me} from '../../lib/api';
import {useAppShell} from '../../components/app-shell/AppShellContext';
import styles from '../daily-cash-entry/daily-cash.module.css';
function Setup({user}){
 const [data,setData]=useState(null),[notice,setNotice]=useState('Checking owner access'),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 const [action,setAction]=useState(''),[key,setKey]=useState(''),[name,setName]=useState(''),[code,setCode]=useState(''),[kind,setKind]=useState(''),[account,setAccount]=useState(''),[reason,setReason]=useState(''),[verified,setVerified]=useState(false);
 const safe=useRef(false),sequence=useRef(0),working=useRef(false);
 const api=useCallback((path,init={})=>request('/account-setup'+path,{...init,headers:{...(init.headers||{}),'X-Account-Setup-Operator':String(user.id)}}),[user.id]);
 const load=useCallback(async()=>{
  const seq=++sequence.current;safe.current=false;setVerified(false);setData(null);setError('');setNotice('Checking owner access');if(document.hidden)return;
  try{const current=await me();if(seq!==sequence.current)return;
   if(current?.id!==user.id||current.role!=='owner'||current.must_change_password){setNotice('Account changed. Reopen owner setup.');return;}
   const result=await api('/review');if(seq!==sequence.current)return;
   if(!Array.isArray(result?.accounts)||!Array.isArray(result?.identities))throw new Error();
   setData(result);safe.current=true;setNotice('Ready');
  }catch{if(seq===sequence.current)setNotice('Owner setup is unavailable.');}
 },[api,user.id]);
 useEffect(()=>{void load();const restore=e=>{if(e.persisted)void load()};window.addEventListener('focus',load);document.addEventListener('visibilitychange',load);window.addEventListener('pageshow',restore);
  return()=>{++sequence.current;safe.current=false;window.removeEventListener('focus',load);document.removeEventListener('visibilitychange',load);window.removeEventListener('pageshow',restore)};
 },[load]);
 const identity=data?.identities?.find(i=>i.key===key&&!i.assigned);
 const choices=data?.accounts?.filter(a=>a.decision==='Not reviewed'&&(action==='legacy_hold'||(a.active&&a.currency==='PHP'&&identity?.types.includes(a.type))))||[];
 const selectionReady=action==='new'?!!identity&&identity.types.includes(kind)&&!!name.trim()&&!!code.trim():
  (action==='reuse'||action==='legacy_hold')&&(action==='legacy_hold'||!!identity)&&choices.some(a=>String(a.id)===account);
 function reset(){setAction('');setKey('');setName('');setCode('');setKind('');setAccount('');setReason('');setVerified(false)}
 async function submit(e){e.preventDefault();if(!safe.current||working.current||!verified||!reason.trim()||!selectionReady)return;
  working.current=true;setBusy(true);setError('');
  try{const body=action==='new'?{key,name,code,account_type:kind,reason,distinct_verified:true}:{decision:action,account_id:Number(account),key:action==='reuse'?key:null,reason,verified:true};
   await api(action==='new'?'/draft':'/review-existing',{method:'POST',body:JSON.stringify(body)});
   reset();await load();setNotice('Saved for review. No money moved or opening balance recorded.');
  }catch(e){setError(e.message||'Could not save. Refresh and check existing identities.');if(e.message?.startsWith('Account changed.')){safe.current=false;setData(null);setNotice('Account changed. Reopen owner setup.');}}
  finally{working.current=false;setBusy(false)}
 }
 return <section className={styles.page}>
  <header className={styles.header}><div><h1>Account identity setup</h1><p>Choose one bookkeeping identity. Existing history stays unchanged.</p></div><div><a href="/cashflow?tab=settings">Cash settings</a><br/><a href="/staff-scope-setup">Review named staff scope</a><br/><a href="/historical-cash-review">Review historical cash evidence</a></div></header>
  <p role="status">{notice}</p>{error&&<p role="alert">{error}</p>}
  {data&&<>
    <section className={styles.card}><h2>Existing accounts</h2><p>Check every active and inactive account before creating a separate identity.</p>{data.accounts.map(a=><article className={styles.entry} key={a.id}><strong>{a.name} · {a.code}</strong><span>{a.type} · {a.active?'Active':'Inactive'} · {a.decision}</span>{a.identity_key&&<span>{data.identities.find(i=>i.key===a.identity_key)?.label}</span>}{a.reviewed_at&&<span>Reviewed by {a.reviewed_by} · {new Date(a.reviewed_at).toLocaleString('en-PH',{timeZone:'Asia/Manila'})}</span>}</article>)}</section>
    <form className={styles.card} onSubmit={submit}><h2>Review an identity</h2><p>Confirm the exact identity and reason after entering the details. Access refreshes or edits require confirmation again.</p>
     <fieldset className={styles.fields} disabled={busy||!safe.current}>
      <label className={styles.full}>Decision<select aria-label="Decision" required value={action} onChange={e=>{reset();setAction(e.target.value)}}><option value="">Choose</option><option value="reuse">Reuse verified existing account</option><option value="new">Create separate inactive identity draft</option><option value="legacy_hold">Hold historical identity for review</option></select></label>
      {action&&action!=='legacy_hold'&&<label>Intended account<select required value={key} onChange={e=>{setKey(e.target.value);setKind('');setAccount('');setVerified(false)}}><option value="">Choose</option>{data.identities.filter(i=>!i.assigned).map(i=><option key={i.key} value={i.key}>{i.label}</option>)}</select></label>}
      {action==='new'&&<><label>Account type<select required disabled={!identity} value={kind} onChange={e=>{setKind(e.target.value);setVerified(false)}}><option value="">Choose</option>{identity?.types.map(t=><option key={t} value={t}>{t.replaceAll('_',' ')}</option>)}</select></label><label>Display label<input required maxLength={100} value={name} onChange={e=>{setName(e.target.value);setVerified(false)}} placeholder="Short name / last 4 only"/></label><label>Unique internal code<input required maxLength={60} value={code} onChange={e=>{setCode(e.target.value);setVerified(false)}} placeholder="Example: DRW-POOL-MONEY"/></label><p className={styles.full}>The account stays inactive. Opening remains unestablished.</p></>}
      {action&&action!=='new'&&<label>Existing account<select required value={account} onChange={e=>{setAccount(e.target.value);setVerified(false)}}><option value="">Choose</option>{choices.map(a=><option key={a.id} value={a.id}>{a.name} · {a.code}</option>)}</select></label>}
      {action&&<><label className={styles.full}>Review reason<input required maxLength={400} value={reason} onChange={e=>{setReason(e.target.value);setVerified(false)}} placeholder="How the identity was verified"/></label><label className={styles.full}><span><input type="checkbox" disabled={!selectionReady||!reason.trim()} checked={verified} onChange={e=>setVerified(e.target.checked)}/> {action==='new'?'I verified this is separate from every existing account.':'I reviewed the actual identity and history.'}</span></label></>}
     </fieldset><button className="primary" disabled={busy||!verified||!reason.trim()||!selectionReady}>Save identity review</button>
    </form>
  </>}
 </section>
}
export default function AccountSetup(){const {user}=useAppShell();return user?.role==='owner'?<Setup key={user.id} user={user}/>:<section><h1>Owner setup</h1><p>Owner access only.</p></section>}
