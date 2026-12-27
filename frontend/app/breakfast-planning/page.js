'use client';

import { useEffect, useState } from 'react';
import BreakfastPlanCard from '../../components/BreakfastPlanCard';
import { useAppShell } from '../../components/app-shell/AppShellContext';
import { request } from '../../lib/api';
import { businessDateISO } from '../../lib/businessDate';

const prefix = '/breakfast/staff-planning';

function StaffPlanning() {
  const today = businessDateISO();
  const tomorrow = new Date(Date.parse(today + 'T00:00:00Z') + 86400000).toISOString().slice(0,10);
  const [day,setDay] = useState(today);
  const [data,setData] = useState(null);
  const [booking,setBooking] = useState('');
  const [status,setStatus] = useState('Loading');
  const [refresh,setRefresh] = useState(0);
  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    setData(null);setBooking('');setStatus('Loading');
    request(prefix + '/' + day,{signal:controller.signal}).then(result => {
      if (!active) return;
      if (result?.service_date !== day || !Array.isArray(result.rooms)) throw new Error('Invalid room list');
      setData(result);setStatus('Ready');
    }).catch(error => {
      if(active && !controller.signal.aborted) setStatus(error.status===403?'Access restricted':'Unavailable');
    });
    return () => {active=false;controller.abort();};
  },[day,refresh]);
  const selected=data?.service_date===day ? data.rooms.find(room=>String(room.booking_id)===booking) : null;
  return <section className="section">
    <h1>Breakfast choices</h1>
    <p className="muted">Reception and Security can save meal and drink choices for confirmed rooms. Saving a choice does not send a kitchen ticket or charge the guest.</p>
    <div className="row wrap">
      <label>Service day<select aria-label="Service day" value={day} onChange={e=>{setData(null);setBooking('');setStatus('Loading');setDay(e.target.value);}}><option value={today}>Today</option><option value={tomorrow}>Tomorrow</option></select></label>
      <button type="button" className="secondary" onClick={()=>{setData(null);setBooking('');setStatus('Loading');setRefresh(n=>n+1);}}>Refresh rooms</button>
    </div>
    <p role="status">{status==='Ready'&&data?(data.rooms.length?'Choose a confirmed room':'No confirmed rooms for this day'):status}</p>
    {data?.service_date===day&&data.rooms.length>0&&<label>Room<select aria-label="Room" value={booking} onChange={e=>setBooking(e.target.value)}><option value="">Choose a room</option>{data.rooms.map(room=><option key={room.booking_id} value={room.booking_id}>{room.room_name||'Room'} · Booking {room.booking_id}</option>)}</select></label>}
    {selected&&<BreakfastPlanCard key={day+':'+booking} bookingId={selected.booking_id} day={day} allowance={selected} canEdit endpointPrefix={prefix}/>}
    <p>Return to Operations by switching to the original browser tab.</p>
  </section>;
}

export default function StaffBreakfastPlanningPage() {
  const {user}=useAppShell();
  return user?.id ? <StaffPlanning key={user.id}/> : null;
}
