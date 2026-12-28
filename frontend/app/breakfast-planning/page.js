'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import BreakfastPlanCard from '../../components/BreakfastPlanCard';
import { useAppShell } from '../../components/app-shell/AppShellContext';
import { logout, me, request } from '../../lib/api';
import { businessDateISO } from '../../lib/businessDate';

const prefix = '/breakfast/staff-planning';

function StaffPlanning({user, planRequest, signOut}) {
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
    planRequest(prefix + '/' + day,{signal:controller.signal}).then(result => {
      if (!active) return;
      if (result?.service_date !== day || !Array.isArray(result.rooms)) throw new Error('Invalid room list');
      setData(result);setStatus('Ready');
    }).catch(error => {
      if(active && !controller.signal.aborted) setStatus(error.status===403?'Access restricted':'Unavailable');
    });
    return () => {active=false;controller.abort();};
  },[day,refresh,planRequest]);
  const selected=data?.service_date===day ? data.rooms.find(room=>String(room.booking_id)===booking) : null;
  return <section className="section">
    <div className="row wrap" style={{justifyContent:'space-between',alignItems:'center'}}>
      <div><h1>Breakfast choices</h1><strong>{user.full_name || user.username}</strong></div>
      <button className="secondary" type="button" onClick={signOut} style={{minHeight:44}}>Sign out</button>
    </div>
    <p className="muted">Save meal and drink choices here. Reception sends included tickets in POS. The cashier handles extras.</p>
    <div className="row wrap">
      <label>Service day<select aria-label="Service day" value={day} onChange={e=>{setData(null);setBooking('');setStatus('Loading');setDay(e.target.value);}}><option value={today}>Today</option><option value={tomorrow}>Tomorrow</option></select></label>
      <button type="button" className="secondary" onClick={()=>{setData(null);setBooking('');setStatus('Loading');setRefresh(n=>n+1);}}>Refresh rooms</button>
    </div>
    <p role="status">{status==='Ready'&&data?(data.rooms.length?'Choose a confirmed room':'No confirmed rooms for this day'):status}</p>
    {data?.service_date===day&&data.rooms.length>0&&<label>Room<select aria-label="Room" value={booking} onChange={e=>setBooking(e.target.value)}><option value="">Choose a room</option>{data.rooms.map(room=><option key={room.booking_id} value={room.booking_id}>{room.room_name||'Room'} · Booking {room.booking_id}</option>)}</select></label>}
    {selected&&<BreakfastPlanCard key={day+':'+booking} bookingId={selected.booking_id} day={day} allowance={selected} canEdit endpointPrefix={prefix} planRequest={planRequest}/>}

  </section>;
}

function NamedPlanning({user}) {
  const [state,setState] = useState('ready');
  const sequence = useRef(0);
  const keepDraft = ['ready','checking','offline'].includes(state);
  const check = useCallback(async () => {
    if (!keepDraft) return;
    const current = ++sequence.current;
    setState('checking');
    if (document.hidden) return;
    try {
      const next = await me();
      if (sequence.current !== current) return;
      setState(next?.id === user.id && !next.must_change_password ? 'ready' : 'changed');
    } catch {
      if (sequence.current === current) setState('offline');
    }
  },[keepDraft,user.id]);

  useEffect(() => {
    const restore = event => { if (event.persisted) void check(); };
    window.addEventListener('focus',check);
    window.addEventListener('pageshow',restore);
    document.addEventListener('visibilitychange',check);
    return () => {
      ++sequence.current;
      window.removeEventListener('focus',check);
      window.removeEventListener('pageshow',restore);
      document.removeEventListener('visibilitychange',check);
    };
  },[check]);

  const planRequest = useCallback(async (path, init={}) => {
    try {
      return await request(path, {...init, headers:{...init.headers,'X-Planning-Operator':String(user.id)}});
    } catch (error) {
      if (error.status === 409 && error.message?.startsWith('Account changed.')) {
        ++sequence.current;
        setState('changed');
      } else if (error.status === 403) {
        ++sequence.current;
        setState('denied');
      }
      throw error;
    }
  },[user.id]);

  async function signOut() {
    ++sequence.current;
    setState('leaving');
    try {
      await logout();
      window.location.replace('/login');
    } catch { setState('logoutFailed'); }
  }

  const message = {
    changed:'Account changed. Reopen breakfast choices.',
    denied:'Access restricted',
    offline:'Could not check this account.',
    logoutFailed:'Sign out failed. Check the account before handing over this device.',
    leaving:'Signing out…',
    checking:'Checking account…',
  };
  return <>
    {state !== 'ready' && <section className="section">
      <p role="status">{message[state]}</p>
      {state === 'offline' && <button type="button" onClick={check}>Check again</button>}
      {['changed','denied','logoutFailed'].includes(state) &&
        <button type="button" onClick={()=>window.location.reload()}>Reopen breakfast choices</button>}
    </section>}
    {keepDraft && <div style={{display:state==='ready'?'block':'none'}}>
      <StaffPlanning user={user} planRequest={planRequest} signOut={signOut}/>
    </div>}
  </>;
}

export default function StaffBreakfastPlanningPage() {
  const {user}=useAppShell();
  return user?.id ? <NamedPlanning key={user.id} user={user}/> : null;
}
