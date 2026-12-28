'use client';

import Link from 'next/link';
import { useEffect, useState } from 'react';
import { me, request } from '../../lib/api';
import { businessDateISO } from '../../lib/businessDate';

const SOURCES = [
  { key:'cash', title:'Cash receipt confirmation', href:'/daily-cash-entry', link:'Review original cash receipts' },
  { key:'online', title:'Online payment evidence', href:'/reception-payments', link:'Review bank and e-wallet receipts' },
  { key:'custody', title:'Cash box handover', href:'/cash-custody', link:'Review opening and closing counts' },
  { key:'pool', title:'Pool register reconciliation', href:'/pool-day-close', link:'Review complete Pool register' },
];
const waiting = () => Object.fromEntries(SOURCES.map(s => [s.key, {state:'loading'}]));
const checked = (note, tone = 'info') => ({state:'ready', note, tone});
const bounded = (count, limit) => count >= limit ? 'At least ' + count : String(count);
function ownerEntries(data, day) {
  if (data?.mode !== 'owner' || data.business_date !== day || !Array.isArray(data.entries)) throw Error('Unavailable');
  return data.entries;
}
function guardRows(data, predicate) {
  if (!Array.isArray(data) || !data.every(predicate)) throw Error('Unavailable');
  return data;
}

function reviewChecks(user, day) {
  const call = (path, header) => request(path,{headers:{[header]:String(user.id)}});
  const cash = async () => {
    const rows=ownerEntries(await call('/daily-cash-entry/today','X-Daily-Cash-Operator'),day);
    guardRows(rows,r=>r?.status==='pending_approval');
    return checked(bounded(rows.length,100)+' awaiting independent confirmation.',rows.length?'warn':'ok');
  };
  const online = async () => {
    // Each query asks whether a matching observation exists. The endpoint is
    // paginated and does not expose an authoritative total. Never count a page.
    const states=['unconfirmed','discrepancy','received_pending_posting'];
    const rows=await Promise.all(states.map(status=>call('/reception-payment-observations/owner?status='+status+'&limit=1','X-Payment-Operator')));
    const found=rows.map((r,i)=>guardRows(r,x=>x?.status===states[i]).length>0);
    const labels=['Awaiting confirmation','Discrepancies','Received; posting pending'];
    return checked(found.some(Boolean)?labels.filter((_,i)=>found[i]).join(' · '):'No outstanding observations found.',found.some(Boolean)?'warn':'ok');
  };
  const custody = async () => {
    const rows=ownerEntries(await call('/cash-custody/today','X-Cash-Custody-Operator'),day);
    guardRows(rows,r=>['Open','Awaiting owner review','Needs review','Verified'].includes(r?.status));
    const n=s=>rows.filter(r=>r.status===s).length;
    const prefix=rows.length>=300?'Latest 300 records: ':'';
    return checked(prefix+n('Open')+' open · '+n('Awaiting owner review')+' awaiting review · '+n('Needs review')+' held',n('Awaiting owner review')||n('Needs review')?'warn':'info');
  };
  const pool = async () => {
    const r=await call('/pool-complete-day/owner/'+day,'X-Pool-Register-Operator');
    if(r?.business_date!==day||typeof r.complete!=='boolean')throw Error('Unavailable');
    return checked(r.complete?'Complete register proof verified.':'Independent register proof not complete.',r.complete?'ok':'warn');
  };
  return {cash, online, custody, pool};
}

export default function OwnerResolutionSources({user, refresh}) {
  const [snapshot,setSnapshot]=useState(null);
  useEffect(()=>{
    if(user?.role!=='owner'||!user.id||user.must_change_password)return undefined;
    let active=true, sequence=0;
    const reload=async()=>{
      const seq=++sequence, day=businessDateISO();
      // Clear previous account/date data before checking the existing session.
      setSnapshot({actor:user.id,day,sources:waiting()});
      if(document.hidden)return;
      try{
        const current=await me();
        if(!active||seq!==sequence)return;
        if(current?.id!==user.id||current.role!=='owner'||current.must_change_password)throw Error('Account changed');
        const checks=reviewChecks(user,day);
        await Promise.all(SOURCES.map(async ({key})=>{
          let result;
          try{result=await checks[key]()}catch{result={state:'unavailable'}}
          if(active&&seq===sequence&&!document.hidden){
            setSnapshot(prev=>prev?.actor===user.id&&prev.day===day?{...prev,sources:{...prev.sources,[key]:result}}:prev);
          }
        }));
      }catch{
        if(active&&seq===sequence)setSnapshot({actor:user.id,day,sources:Object.fromEntries(SOURCES.map(s=>[s.key,{state:'unavailable'}]))});
      }
    };
    void reload();
    const restore=e=>{if(e.persisted)void reload()};
    document.addEventListener('visibilitychange',reload);window.addEventListener('focus',reload);window.addEventListener('pageshow',restore);
    return ()=>{active=false;++sequence;document.removeEventListener('visibilitychange',reload);window.removeEventListener('focus',reload);window.removeEventListener('pageshow',restore)};
  },[user?.id,user?.role,user?.must_change_password,refresh]);
  if(user?.role!=='owner'||!user.id||user.must_change_password)return null;
  const data=snapshot?.actor===user.id?snapshot:null;
  const today=businessDateISO();
  return <section className="section" aria-labelledby="owner-resolution-title">
    <div className="section-title-row"><div><div className="eyebrow">Owner review · {today}</div><h2 id="owner-resolution-title">Daily exceptions</h2></div></div>
    <p className="small muted">Open the original workflow to resolve each issue once. These separate checks do not create or confirm any entries.</p>
    <div className="control-center-list">
      {SOURCES.map(source=>{
        const result=data?.day===today?data.sources[source.key]:null;
        return <article className="control-center-work" key={source.key}>
          <div className="control-center-work-head"><h3>{source.title}</h3><span className={'control-source-status '+(result?.state==='ready'?'ready':result?.state==='unavailable'?'error':'loading')}>{result?.state==='ready'?'Checked':result?.state==='unavailable'?'Unavailable':'Checking…'}</span></div>
          <p>{result?.note||(result?.state==='unavailable'?'Source not enabled, access not verified or unavailable.':'Checking the authorized source…')}</p>
          {result?.state==='ready'&&<Link href={source.key==='pool'?source.href+'?pool_day='+today:source.href} className="button-link secondary-link">{source.link} →</Link>}
        </article>;
      })}
    </div>
  </section>;
}
