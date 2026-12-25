'use client';
import {useEffect,useState} from 'react';
import {request} from '../lib/api';
import BreakfastPlanCard from './BreakfastPlanCard';
import {businessDateISO} from '../lib/businessDate';

export default function BreakfastAllowanceCard({booking,canEdit}) {
 const [day,setDay]=useState(businessDateISO());
 const [count,setCount]=useState('');
 const [info,setInfo]=useState(null);
 const [busy,setBusy]=useState(false);
 const [error,setError]=useState('');
 const [confirmed,setConfirmed]=useState(false);
 const bookingCount=Number(booking.breakfast_included ?? 0);
 const start=String(booking.check_in||'').slice(0,10), end=String(booking.check_out||'').slice(0,10);
 const firstMorning=/^\d{4}-\d{2}-\d{2}$/.test(start)&&Number.isFinite(Date.parse(start+'T00:00:00Z'))?new Date(Date.parse(start+'T00:00:00Z')+86400000).toISOString().slice(0,10):'';
 const inStay=firstMorning&&end&&day>=firstMorning&&day<=end&&(booking.status!=='checked_out'||(day===end&&day===businessDateISO()));
 const endpoint='/breakfast/allowances/'+booking.id+'/'+day;
 useEffect(()=>{
  let active=true; setInfo(null);setCount('');setConfirmed(false);setError('');
  if(!day)return;
  request(endpoint).then(row=>{if(active){setInfo(row);if(row.confirmed)setCount(String(row.included_count));}}).catch(err=>{if(active)setError(err.message);});
  return()=>{active=false};
 },[endpoint,day]);
 async function save(){
  setBusy(true);setError('');
  try{const row=await request(endpoint,{method:'PUT',body:JSON.stringify({included_count:Number(count),confirmed:true})});setInfo(row);setConfirmed(false);}
  catch(e){setError(e.message);}finally{setBusy(false);}
 }
 return <section className="section">
   <div className="row wrap" style={{justifyContent:'space-between',alignItems:'flex-start'}}>
    <div><h2>Breakfast allowance</h2><p className="muted">Confirm included meals for each morning after check-in through checkout. Do not count every person automatically.</p></div>
    {info?.configured&&<a className="button-link secondary-link" href={(process.env.NEXT_PUBLIC_POS_APP_URL || 'https://pos.hiddenoasis.app')+'/breakfast'}>Open POS Breakfast</a>}
   </div>
   <div className="row wrap"><button className="secondary" type="button" onClick={()=>setDay(businessDateISO())}>Today</button><button className="secondary" type="button" onClick={()=>setDay(new Date(Date.parse(businessDateISO()+'T00:00:00Z')+86400000).toISOString().slice(0,10))}>Tomorrow</button></div>
   <div className="form-grid"><label>Service date<input type="date" value={day} min={firstMorning} max={end} onChange={e=>setDay(e.target.value)}/></label><div><span className="small muted">Booking included count</span><strong style={{display:'block',fontSize:22}}>{bookingCount}</strong></div></div>
   {error&&<p className="error-text" role="alert">{error}</p>}
   {info&&!info.configured&&<p className="muted" role="status">Breakfast connection is not active. Keep using the existing process until it is approved.</p>}
   {info?.confirmed?<div className="card-grid booking-service-kpis" style={{marginTop:10}}>
    <div className="card"><div className="small muted">Included confirmed</div><strong className="kpi compact-kpi">{info.included_count}</strong></div>
    <div className="card"><div className="small muted">Included still available</div><strong className="kpi compact-kpi">{info.included_remaining}</strong></div>
    <div className="card"><div className="small muted">Guest slots reserved</div><strong className="kpi compact-kpi">{info.used_slots?.length||0}</strong></div>
   </div>:<p className="muted">{info?'Not confirmed for this date.':'Loading allowance…'}</p>}
   {canEdit&&inStay&&info?.configured&&(!info.used_slots?.length)&&<div className="stack" style={{marginTop:12}}>
    <label>Confirmed included meals<input type="number" min="0" max={bookingCount} step="1" value={count} onChange={e=>{setCount(e.target.value);setConfirmed(false)}}/></label>
    <label style={{display:'flex',flexDirection:'row',alignItems:'center',gap:8}}><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/> I checked the booking and this exact service date.</label>
    <button type="button" disabled={busy||!confirmed||count===''||!Number.isInteger(Number(count))||Number(count)<0||Number(count)>bookingCount} onClick={save}>{busy?'Confirming…':'Confirm allowance'}</button>
   </div>}
   {info?.planning_enabled&&info?.confirmed&&<BreakfastPlanCard bookingId={booking.id} day={day} allowance={info} canEdit={canEdit&&inStay}/>}
   {!inStay&&<p className="small muted">Choose an eligible morning after check-in through checkout.</p>}
   <p className="small muted">Additional breakfast: {info?.additional_price!=null?Number(info.additional_price).toLocaleString('en-PH',{style:'currency',currency:'PHP'}):'current owner-set price'} per guest, plus separately priced add-ons. Reserved meals are not marked served or paid here. If you already logged these meals in the old breakfast screen, ask Accounting before confirming.</p>
 </section>;
}
