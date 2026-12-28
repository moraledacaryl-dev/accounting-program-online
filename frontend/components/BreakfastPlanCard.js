'use client';
import {useEffect,useState} from 'react';
import {request} from '../lib/api';
import {businessDateISO} from '../lib/businessDate';

export default function BreakfastPlanCard({bookingId,day,allowance,canEdit,endpointPrefix='/breakfast/plans',planRequest=request}){
 const [data,setData]=useState(null),[error,setError]=useState(''),[draft,setDraft]=useState({}),[busy,setBusy]=useState(false);
 const endpoint=endpointPrefix+'/'+bookingId+'/'+day;
 const tomorrow=new Date(Date.parse(businessDateISO()+'T00:00:00Z')+86400000).toISOString().slice(0,10);
 const editable=canEdit&&day>=businessDateISO()&&day<=tomorrow;
 async function load(){try{setData(await planRequest(endpoint));setError('')}catch(e){setError(e.message)}}
 useEffect(()=>{setData(null);setDraft({});load()},[endpoint]);
 if(!allowance.confirmed)return null;
 const plans=data?.plans||[],used=new Set(allowance.used_slots||[]);
 const slots=[...new Set([...Array.from({length:allowance.included_count},(_,i)=>i+1),...plans.map(p=>p.guest_slot),...Object.keys(draft).map(Number)])].sort((a,b)=>a-b);
 function change(slot,key,val){const old=plans.find(p=>p.guest_slot===slot);setDraft(d=>({...d,[slot]:{catalog_item_id:'',drink_choice:'',note:'',...old,...d[slot],[key]:val}}));}
 async function save(slot,cancel=false){
  const old=plans.find(p=>p.guest_slot===slot),row=draft[slot]||old||{};
  setBusy(true);setError('');
  try{await planRequest(endpoint,{method:'PUT',body:JSON.stringify({guest_slot:slot,expected_revision:old?.revision||0,cancel,...(!cancel?{catalog_item_id:Number(row.catalog_item_id),drink_choice:row.drink_choice,note:row.note||''}:{})})});setDraft(d=>{const next={...d};delete next[slot];return next});await load();}
  catch(e){setError(e.message)}finally{setBusy(false)}
 }
 function add(){let slot=allowance.included_count+1;while(slots.includes(slot)||used.has(slot))slot++;if(slot<=100)change(slot,'catalog_item_id','')}
 return <div className="stack" style={{marginTop:18}}><h3>Breakfast choices · {day===tomorrow?'Tomorrow':day===businessDateISO()?'Today':day}</h3><p className="muted">Choose one meal and one drink per guest. Saving a plan does not charge or send an order.</p>
 {error&&<p role="alert" className="error-text">{error}</p>}
 {data&&slots.map(slot=>{const old=plans.find(p=>p.guest_slot===slot),row=draft[slot]||old||{},locked=used.has(slot)||['reserved','ticketed','expired'].includes(old?.status);return <div className="card stack" key={slot}><strong>Guest {slot} · {slot<=allowance.included_count?'Included':'Additional'} {old?.status==='planned'?'· Saved':old?.status==='ticketed'?'· Order sent':old?.status==='reserved'?'· Order pending':old?.status==='cancelled'?'· Cancelled':old?.status==='expired'?'· Not ordered':''}</strong>
 <label>Meal<select aria-label={'Meal for guest '+slot} disabled={busy||!editable||locked} value={row.catalog_item_id||''} onChange={e=>change(slot,'catalog_item_id',e.target.value)}><option value="">Choose meal</option>{data.catalog.meals.map(m=><option key={m.catalog_item_id} value={m.catalog_item_id}>{m.name}</option>)}</select></label>
 <label>Included drink<select aria-label={'Drink for guest '+slot} disabled={busy||!editable||locked} value={row.drink_choice||''} onChange={e=>change(slot,'drink_choice',e.target.value)}><option value="">Choose drink</option>{Object.entries(data.catalog.drinks).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></label>
 <label>Meal note (optional)<input value={row.note||''} disabled={busy||!editable||locked} maxLength={500} onChange={e=>change(slot,'note',e.target.value)}/></label>
 {editable&&!locked&&<div className="row wrap"><button disabled={busy||!row.catalog_item_id||!row.drink_choice} onClick={()=>save(slot)}>Save choice</button>{old?.status==='planned'&&<button className="secondary" disabled={busy} onClick={()=>save(slot,true)}>Cancel choice</button>}</div>}</div>})}
 {data&&editable&&<button className="secondary" disabled={busy} onClick={add}>+ Additional guest</button>}</div>
}
