'use client';

import { PoolEstimate, ReceiptPrice } from '../daily-cash-entry/PoolTariff';
import { poolReviewDate } from '../../lib/poolReviewDate';

import { useCallback, useEffect, useRef, useState } from 'react';
import Drawer from '../../components/ui/Drawer';
import { useAppShell } from '../../components/app-shell/AppShellContext';
import { API_BASE, logout, me, request } from '../../lib/api';
import { todayISO } from '../cashflow/shared';
import styles from './reception-payments.module.css';

const PATH='/reception-payment-observations';
const PAGE_SIZE=25;
const STATUS={
  unconfirmed:'Awaiting confirmation',
  discrepancy:'Discrepancy',
  received_pending_posting:'Received • posting pending',
  linked_existing:'Linked to existing payment',
};
const METHODS={gcash:'GCash',bank_transfer:'Bank transfer'};
const SOURCE_LINKS={pos:[process.env.NEXT_PUBLIC_POS_APP_URL||'https://pos.hiddenoasis.app','Open POS'],beds24:['https://beds24.com/control2.php','Open Beds24'],inventory:[process.env.NEXT_PUBLIC_INVENTORY_APP_URL||'https://inventory.hiddenoasis.app','Open Inventory'],accounting:['/cashflow/ledger','Open Accounting']};
const EMPTY_FILTERS={status:'',method:'',start:'',end:''};
const EMPTY_DECISION={action:'confirm_online_credit',reason:'',credit_date:'',credit_amount:'',credit_reference:'',receiving_account_id:'',existing_transaction_id:'',destination_correction_acknowledged:false,pool_verified_adults:'',pool_verified_children:'',pool_first_entry_at:'',pool_original_receipt_no:''};
const money=v=>v===null||v===undefined||!Number.isFinite(Number(v))?'—':new Intl.NumberFormat('en-PH',{style:'currency',currency:'PHP'}).format(Number(v));
const blank=()=>({payment_date:todayISO(),method:'gcash',reported_destination_key:'',amount:'',source:'manual',issuer_receipt_no:'',online_reference:'',missing_reference_reason:'',booking_reference:'',folio_reference:'',note:'',payment_purpose:'',pool_adults:'',pool_children:'',pool_service_date:''});
const photoHref=(id,owner)=>API_BASE+PATH+'/'+encodeURIComponent(id)+'/photo'+(owner?'?owner_view=true':'');
const optional=v=>v.trim()||null;
const query=(filters,offset)=>new URLSearchParams({...Object.fromEntries(Object.entries(filters).filter(([,v])=>v)),offset:String(offset),limit:String(PAGE_SIZE)}).toString();
const toB64=file=>new Promise((resolve,reject)=>{
  const reader=new FileReader();
  reader.onerror=()=>reject(new Error('Could not read the selected photo.'));
  reader.onload=()=>resolve(String(reader.result).split(',')[1]);
  reader.readAsDataURL(file);
});

function initialFilters(owner) {
  const day = owner && poolReviewDate();
  return day ? {...EMPTY_FILTERS,start:day,end:day} : EMPTY_FILTERS;
}

function PaymentsWorkspace({user, evidenceRequest, signOut, visible}){
  const owner=user?.role==='owner';
  const actorKey=user?.id!=null?String(user.id)+':'+user.role:'';
  const [access,setAccess]=useState(null);
  const [rows,setRows]=useState([]);
  const [filters,setFilters]=useState(()=>initialFilters(owner));
  const [offset,setOffset]=useState(0);
  const [loading,setLoading]=useState(false);
  const [error,setError]=useState('');
  const [notice,setNotice]=useState('');
  const [formOpen,setFormOpen]=useState(false);
  const [form,setForm]=useState(blank);
  const [file,setFile]=useState(null);
  const [poolFile,setPoolFile]=useState(null);
  const [laterCandidate,setLaterCandidate]=useState(''),[laterReason,setLaterReason]=useState('');
  const laterRequest=useRef(null);
  const [requestKey,setRequestKey]=useState('');
  const [detail,setDetail]=useState(null);
  const [detailError,setDetailError]=useState('');
  const [decision,setDecision]=useState(EMPTY_DECISION);
  const [destinations,setDestinations]=useState([]);
  const [staffDestinationScope,setStaffDestinationScope]=useState(null);
  const [busy,setBusy]=useState(false);
  const listRequest=useRef(0),detailRequest=useRef(0),saving=useRef(false),currentActor=useRef(actorKey);
  const actorChanged=currentActor.current!==actorKey;
  currentActor.current=actorKey;
  const ready=access===actorKey&&!!actorKey&&!actorChanged;
  const allowedRef=useRef(false);
  useEffect(()=>{
    listRequest.current+=1; detailRequest.current+=1;
    allowedRef.current=false; saving.current=false;
    setAccess(null);setRows([]);setError('');setNotice('');setFormOpen(false);setDetail(null);
    setFile(null);setPoolFile(null);setLaterCandidate('');setLaterReason('');laterRequest.current=null;setRequestKey('');setForm(blank());setDecision(EMPTY_DECISION);setDestinations([]);setStaffDestinationScope(null);setBusy(false);setOffset(0);setFilters(initialFilters(owner));
  },[actorKey]);

  const reload=useCallback(async()=>{
    if(!actorKey)return;
    const seq=++listRequest.current;
    setLoading(true);setError('');
    try {
      const [result,staffScope]=await Promise.all([evidenceRequest(PATH+(owner?'/owner':'/own')+'?'+query(filters,offset)),owner?Promise.resolve(null):evidenceRequest(PATH+'/destinations')]);
      if(seq!==listRequest.current||currentActor.current!==actorKey)return;
      if(!Array.isArray(result)||(!owner&&(typeof staffScope?.required!=='boolean'||!Array.isArray(staffScope.destinations))))throw new Error('Payment evidence response unavailable.');
      if(!owner)setStaffDestinationScope(staffScope);
      allowedRef.current=true;setAccess(actorKey);setRows(result);
    }catch(e){
      if(seq!==listRequest.current||currentActor.current!==actorKey)return;
      setRows([]);setStaffDestinationScope(null);
      // Only an exact successful server check can open this page.
      if([401,403,404,503].includes(e.status)||!allowedRef.current){
        allowedRef.current=false;setAccess('denied:'+actorKey);setFormOpen(false);setDetail(null);
      }
      setError('Payment evidence is unavailable for this account or connection.');
    }finally{if(seq===listRequest.current&&currentActor.current===actorKey)setLoading(false);}
  },[actorKey,owner,filters,offset,evidenceRequest]);
  useEffect(()=>{reload();},[reload]);

  const closeForm=useCallback(()=>{setFormOpen(false);setFile(null);setDetailError('');},[]);
  const closeDetail=useCallback(()=>{detailRequest.current+=1;setDetail(null);setDetailError('');setDecision(EMPTY_DECISION);setPoolFile(null);setLaterCandidate('');setLaterReason('');laterRequest.current=null;setDestinations([]);},[]);
  function openForm(){
    if(!ready||owner||saving.current)return;
    setForm(blank());setRequestKey(crypto.randomUUID());setFile(null);setDetailError('');setNotice('');setFormOpen(true);
  }
  function setField(name,value){setForm(old=>({...old,[name]:value}));}
  function updateDecision(name,value){setDecision(old=>({...old,[name]:value}));}
  function selectFile(event){
    const picked=event.target.files?.[0];
    if(!picked){setFile(null);return;}
    if(!['image/jpeg','image/png'].includes(picked.type)||picked.size>2*1024*1024){
      event.target.value='';setFile(null);setDetailError('Choose a JPEG or PNG photo up to 2 MB.');return;
    }
    setFile(picked);setDetailError('');
  }
  const schedule=staffDestinationScope?.pool_tariff;
  const price=form.payment_purpose==='pool'&&schedule&&schedule.day===form.payment_date&&
    schedule.day===form.pool_service_date?schedule.current:null;
  async function submit(e){
    e.preventDefault();
    if(!visible||!ready||owner||saving.current||form.source!=='manual'||!requestKey||!staffDestinationScope||(staffDestinationScope.required&&!form.reported_destination_key))return;
    if(!form.online_reference.trim()&&(!file||!form.missing_reference_reason.trim())){
      setDetailError('Add a receipt photo and explain why the online reference is missing.');return;
    }
    saving.current=true;setBusy(true);setDetailError('');setNotice('');
    const key=actorKey;
    const difference=new FormData(e.currentTarget).get('difference');
    try {
      const data=file?await toB64(file):null;
      if(currentActor.current!==key)return;
      await evidenceRequest(PATH+'/submit',{method:'POST',body:JSON.stringify({
        request_key:requestKey,payment_date:form.payment_date,method:form.method,amount:form.amount,source:form.source,
        ...(price?{tariff_revision:price.revision,tariff_exception:difference}:{}),
        ...(staffDestinationScope.required?{reported_destination_key:form.reported_destination_key}:{}),
        ...(staffDestinationScope.pool_purpose_enabled?{payment_purpose:form.payment_purpose,...(form.payment_purpose==='pool'?{pool_adults:Number(form.pool_adults),pool_children:Number(form.pool_children),pool_service_date:form.pool_service_date}:{})}:{}),
        issuer_receipt_no:optional(form.issuer_receipt_no),online_reference:optional(form.online_reference),
        missing_reference_reason:form.online_reference.trim()?null:optional(form.missing_reference_reason),
        booking_reference:optional(form.booking_reference),folio_reference:optional(form.folio_reference),
        note:optional(form.note),photo_mime:file?.type||null,photo_base64:data,
      })});
      if(currentActor.current!==key)return;
      setFormOpen(false);setRequestKey('');setFile(null);setNotice('Saved for owner review. Not yet confirmed.');reload();
    }catch(e){if(currentActor.current===key)setDetailError(e.message||'Could not save. Check your existing entries before retrying.');}
    finally{if(currentActor.current===key){saving.current=false;setBusy(false);}}
  }
  async function openReview(row){
    if(!ready||!owner||saving.current)return;
    const key=actorKey,seq=++detailRequest.current;
    setDetail(null);setDecision(EMPTY_DECISION);setPoolFile(null);setLaterCandidate('');setLaterReason('');laterRequest.current=null;setDestinations([]);setDetailError('');setNotice('');
    try {
      const [result,allowedAccounts]=await Promise.all([evidenceRequest(PATH+'/owner/'+encodeURIComponent(row.id)),evidenceRequest(PATH+'/owner/destinations')]);
      if(seq===detailRequest.current&&currentActor.current===key){setDetail(result);if(result.pool_price_hold)setDecision({...EMPTY_DECISION,action:'flag'});setDestinations(Array.isArray(allowedAccounts)?allowedAccounts:[]);}
    }catch(e){if(seq===detailRequest.current&&currentActor.current===key)setError(e.message||'Could not open this payment.');}
  }
  const selectedProofAccount=destinations.find(x=>String(x.id)===decision.receiving_account_id);
  const destinationMismatch=!!(selectedProofAccount&&detail?.reported_destination_account_id&&(selectedProofAccount.id!==detail.reported_destination_account_id||selectedProofAccount.code!==detail.reported_destination_account_code));
  async function saveDecision(e){
    e.preventDefault();
    if(!visible||!ready||!owner||!detail||saving.current)return;
    saving.current=true;setBusy(true);setDetailError('');
    const key=actorKey;
    const checking=decision.action!=='flag';
    try {
      const checkingPool=checking&&detail.payment_purpose==='pool';
      if(checkingPool&&(!poolFile||!['image/jpeg','image/png'].includes(poolFile.type)||poolFile.size>2*1024*1024))throw new Error('Choose the original Pool receipt photo, JPEG or PNG up to 2 MB.');
      const poolPhoto=checkingPool?await toB64(poolFile):null;
      if(currentActor.current!==key)return;
      await evidenceRequest(PATH+'/owner/'+encodeURIComponent(detail.id)+'/review',{method:'POST',body:JSON.stringify({
        expected_revision:detail.revision,action:decision.action,reason:decision.reason,
        credit_date:checking?decision.credit_date:null,credit_amount:checking?decision.credit_amount:null,
        credit_reference:checking?decision.credit_reference:null,
        receiving_account_id:checking?Number(decision.receiving_account_id):null,
        existing_transaction_id:decision.action==='link_existing'?Number(decision.existing_transaction_id):null,
        ...(checking&&destinationMismatch?{destination_correction_acknowledged:decision.destination_correction_acknowledged}:{}),
        ...(checkingPool?{pool_verified_adults:Number(decision.pool_verified_adults),pool_verified_children:Number(decision.pool_verified_children),pool_first_entry_at:decision.pool_first_entry_at+(decision.pool_first_entry_at.length===16?':00':'')+'+08:00',pool_original_receipt_no:decision.pool_original_receipt_no,pool_receipt_photo_mime:poolFile.type,pool_receipt_photo_base64:poolPhoto}:{}),
      })});
      if(currentActor.current!==key)return;
      closeDetail();setNotice(decision.action==='confirm_online_credit'?'Credit confirmed; accounting posting is still pending.':decision.action==='link_existing'?'Linked to the existing payment. No new payment created.':'Discrepancy recorded.');reload();
    }catch(e){if(currentActor.current===key)setDetailError(e.message||'Could not review. Refresh and try again.');}
    finally{if(currentActor.current===key){saving.current=false;setBusy(false);}}
  }
  async function saveLaterLink(e){
    e.preventDefault();
    if(!visible||!ready||!owner||!detail?.pool_later_link_available||saving.current||!laterCandidate||!laterReason.trim())return;
    saving.current=true;setBusy(true);setDetailError('');
    const key=actorKey;
    try{
      const payload={expected_revision:detail.revision,existing_transaction_id:Number(laterCandidate),reason:laterReason.trim()};
      const signature=JSON.stringify(payload);
      if(laterRequest.current?.signature!==signature)laterRequest.current={signature,key:crypto.randomUUID()};
      const result=await evidenceRequest(PATH+'/owner/'+encodeURIComponent(detail.id)+'/pool-link-canonical',{method:'POST',body:JSON.stringify({...payload,request_key:laterRequest.current.key})});
      if(currentActor.current!==key)return;
      closeDetail();setNotice(result.pool_evidence_status==='verified_linked'?'Linked to the posted Pool payment. No payment was created.':'Link recorded; source needs review.');reload();
    }catch(e){if(currentActor.current===key)setDetailError(e.message||'Could not link. Check the existing payment before retrying.');}
    finally{if(currentActor.current===key){saving.current=false;setBusy(false);}}
  }
  if(!ready)return <section className="section"><h1>Payment evidence</h1><p role="status">{loading||access===null?'Checking access…':'This work area is unavailable for your account.'}</p>{access!==null&&<button type="button" className="secondary" onClick={reload}>Check again</button>}</section>;

  const setFilter=(k,v)=>{setFilters(old=>({...old,[k]:v}));setOffset(0);};
  const terminal=detail&&['received_pending_posting','linked_existing'].includes(detail.status);
  return <div className={'stack '+styles.workspace}>
    <section className="section">
      <div className="section-title-row">
        <div><h1>{owner?'Pending Confirmation':'My payment evidence'}</h1>
          <p className="muted">{owner?'Check actual bank and GCash credits before confirming.':'Enter payments not already recorded in another app.'}</p></div>
        {!owner&&<div className="row wrap"><strong>{user.full_name || user.username}</strong><button type="button" className="secondary" onClick={signOut} disabled={busy}>Sign out</button><button type="button" onClick={openForm}>Record payment</button></div>}
      </div>
      {!!notice&&<p role="status" className="success-text">{notice}</p>}
      {!!error&&<p role="alert" className="error-text">{error}</p>}
    </section>
    <section className="section">
      <div className={styles.filters}>
        <label>Status<select aria-label="Status filter" value={filters.status} onChange={e=>setFilter('status',e.target.value)}><option value="">All statuses</option>{Object.entries(STATUS).map(([v,l])=><option key={v} value={v}>{l}</option>)}</select></label>
        <label>Method<select aria-label="Method filter" value={filters.method} onChange={e=>setFilter('method',e.target.value)}><option value="">All methods</option>{Object.entries(METHODS).map(([v,l])=><option key={v} value={v}>{l}</option>)}</select></label>
        <label>From<input aria-label="From date" type="date" value={filters.start} onChange={e=>setFilter('start',e.target.value)}/></label>
        <label>To<input aria-label="To date" type="date" value={filters.end} onChange={e=>setFilter('end',e.target.value)}/></label>
        <button type="button" className="secondary" onClick={reload}>Refresh</button>
      </div>
      {loading?<p role="status" className="muted">Loading evidence…</p>:rows.length===0?<p className="muted">No matching payment evidence.</p>:
        <div className="table-wrap" role="region" aria-label="Payment evidence register" tabIndex={0}>
        <table className="table"><thead><tr><th>Date</th><th>Payment</th><th>References</th>{owner&&<th>Reported by</th>}<th>Status</th><th>Actions</th></tr></thead>
          <tbody>{rows.map(row=><tr key={row.id}>
            <td>{row.payment_date}</td><td className={styles.amount}><strong>{money(row.amount)}</strong><div className="small muted">{row.reported_destination_label||METHODS[row.method]||row.method}</div>{row.payment_purpose==='pool'&&<div className="small muted">Pool · {row.pool_adults} adults / {row.pool_children} children</div>}</td>
            <td className={styles.reference}>{row.online_reference||'No online reference'}{row.issuer_receipt_no&&<div className="small muted">Receipt {row.issuer_receipt_no}</div>}{row.booking_reference&&<div className="small muted">Booking {row.booking_reference}</div>}</td>
            {owner&&<td className={styles.reference}>{row.actor_display_name||row.canonical_staff_id}</td>}
            <td><span className="badge">{STATUS[row.status]||'Unavailable'}</span></td>
            <td>{owner?<button type="button" className="secondary" onClick={()=>openReview(row)}>{['linked_existing','received_pending_posting'].includes(row.status)?'View':'Review'}</button>:row.has_photo?<a className="button-link secondary-link" href={photoHref(row.id,false)}>Photo</a>:<span className="muted">—</span>}</td>
          </tr>)}</tbody></table></div>}
      <div className="row wrap" style={{justifyContent:'flex-end',marginTop:12}}>
        <button type="button" className="secondary" disabled={!offset||loading} onClick={()=>setOffset(x=>Math.max(0,x-PAGE_SIZE))}>Previous</button>
        <button type="button" className="secondary" disabled={rows.length<PAGE_SIZE||loading} onClick={()=>setOffset(x=>x+PAGE_SIZE)}>Next</button>
      </div>
    </section>
    {!owner&&<Drawer open={visible&&formOpen} onClose={closeForm} title="Record payment" description="Save evidence for the owner. Do not enter a payment twice." size="large" busy={busy}
      dirty={!!file||JSON.stringify(form)!==JSON.stringify(blank())} footer={<button type="submit" form="reception-payment-form" disabled={busy||form.source!=='manual'||!staffDestinationScope||(staffDestinationScope.required&&!form.reported_destination_key)}>Save for review</button>}>
      {!!detailError&&<p className="error-text" role="alert">{detailError}</p>}
      <form id="reception-payment-form" className="stack" onSubmit={submit}>
        <label>Where was this payment recorded?<select aria-label="Payment source" value={form.source} onChange={e=>setField('source',e.target.value)}><option value="manual">Not recorded yet</option><option value="pos">POS</option><option value="beds24">Beds24</option><option value="inventory">Inventory</option><option value="accounting">Accounting</option></select></label>
        {form.source!=='manual'?<div className="stack"><p role="status">Open the original payment in that app. No new record is needed.</p><a href={SOURCE_LINKS[form.source][0]} className="button-link secondary-link" target="_blank" rel="noopener noreferrer">{SOURCE_LINKS[form.source][1]}</a></div>:<>
        <div className="form-grid">
          <label>Payment date<input aria-label="Payment date" type="date" value={form.payment_date} required onChange={e=>setField('payment_date',e.target.value)}/></label>
          <label>Amount (PHP)<input aria-label="Amount (PHP)" type="number" min="0.01" step="0.01" value={form.amount} required onChange={e=>setField('amount',e.target.value)}/></label>
          {staffDestinationScope?.required?<label>Receiving account<select aria-label="Reported receiving account" required value={form.reported_destination_key} onChange={e=>{const option=staffDestinationScope.destinations.find(x=>x.key===e.target.value);setForm(old=>({...old,reported_destination_key:option?.key||'',method:option?.method||'gcash'}));}}><option value="">Choose where the money was sent</option>{staffDestinationScope.destinations.map(option=><option key={option.key} value={option.key}>{option.label}</option>)}</select></label>:<label>Method<select aria-label="Payment method" value={form.method} onChange={e=>setField('method',e.target.value)}><option value="gcash">GCash</option><option value="bank_transfer">Bank transfer</option><option value="cash" disabled aria-disabled="true">Cash (not available yet)</option></select></label>}
          {staffDestinationScope?.pool_purpose_enabled&&<label>Payment purpose<select required aria-label="Payment purpose" value={form.payment_purpose} onChange={e=>{const value=e.target.value;setForm(old=>({...old,payment_purpose:value,pool_service_date:value==='pool'?old.payment_date:'',pool_adults:'',pool_children:'',...(value==='pool'?{booking_reference:'',folio_reference:''}:{})}));}}><option value="">Choose purpose</option><option value="pool">Pool entrance</option><option value="other">Other payment</option></select></label>}
          {form.payment_purpose==='pool'&&staffDestinationScope?.pool_purpose_enabled&&<><label>Pool service date<input type="date" required aria-label="Pool service date" value={form.pool_service_date} onChange={e=>setField('pool_service_date',e.target.value)}/></label><label>Paid adults<input type="number" required min="0" max="1000" step="1" aria-label="Paid adults" value={form.pool_adults} onChange={e=>setField('pool_adults',e.target.value)}/></label><label>Paid children<input type="number" required min="0" max="1000" step="1" aria-label="Paid children" value={form.pool_children} onChange={e=>setField('pool_children',e.target.value)}/></label></>}
          {form.payment_purpose==='pool'&&schedule&&(schedule.unavailable?
            <p role="alert">Pool rates unavailable. Ask the owner to check the account and rates.</p>:price?
            <PoolEstimate price={price} amount={form.amount} adults={form.pool_adults} children={form.pool_children}/>:
            <p>No rate comparison for these dates. Check the original receipt.</p>)}
          <label>{form.payment_purpose==='pool'?'Pool receipt number':'Receipt number (if issued)'}<input aria-label="Receipt number" required={form.payment_purpose==='pool'} maxLength={120} value={form.issuer_receipt_no} onChange={e=>setField('issuer_receipt_no',e.target.value)}/></label>
          <label>Online reference<input aria-label="Online reference" maxLength={120} value={form.online_reference} onChange={e=>setField('online_reference',e.target.value)}/></label>
          {form.payment_purpose!=='pool'&&<><label>Booking reference (if applicable)<input aria-label="Booking reference" maxLength={120} value={form.booking_reference} onChange={e=>setField('booking_reference',e.target.value)}/></label>
          <label>Folio reference (if applicable)<input aria-label="Folio reference" maxLength={120} value={form.folio_reference} onChange={e=>setField('folio_reference',e.target.value)}/></label></>}
          <label>Receipt photo {!form.online_reference.trim()?'(required)':'(if available)'}<input aria-label="Receipt photo" type="file" accept="image/png,image/jpeg" required={!form.online_reference.trim()&&!file} onChange={selectFile}/></label>
        </div>
        {!form.online_reference.trim()&&<label>Why is the online reference missing?<textarea aria-label="Missing reference reason" required maxLength={1000} value={form.missing_reference_reason} onChange={e=>setField('missing_reference_reason',e.target.value)}/></label>}
        <label>Notes<textarea aria-label="Notes" maxLength={1000} value={form.note} onChange={e=>setField('note',e.target.value)}/></label>
        </>}
      </form>
    </Drawer>}
    {owner&&<Drawer open={visible&&!!detail} onClose={closeDetail} title="Payment confirmation" description="Verify the actual received credit. Confirmation does not post or settle an account." size="large" busy={busy}
      dirty={!!poolFile||!!laterCandidate||!!laterReason||JSON.stringify(decision)!==JSON.stringify(EMPTY_DECISION)} footer={!terminal?<button type="submit" form="payment-review-form" disabled={busy}>Save review</button>:null}>
      {detail&&<>
        {!!detailError&&<p className="error-text" role="alert">{detailError}</p>}
        <section className={"card "+styles.evidenceDetail}><strong>{money(detail.amount)} · {METHODS[detail.method]}</strong><p>{detail.payment_date} · {detail.actor_display_name||detail.canonical_staff_id}</p>
          {detail.reported_destination_label&&<p>Staff reported: {detail.reported_destination_label} (not verified)</p>}<p>Online reference: {detail.online_reference||'Not supplied'}</p><p>Receipt: {detail.issuer_receipt_no||'Not supplied'}</p>
          {detail.payment_purpose==='pool'&&<><p>Pool entrance · {detail.pool_service_date} · {detail.pool_adults} adults / {detail.pool_children} children (reported)</p><p>{detail.pool_evidence_status==='verified_linked'?'Individually verified and linked':detail.pool_evidence_status==='received_pending_canonical'?'Credit received, source posting is held':detail.pool_evidence_status==='held'?'Pool proof needs review':'Pool quantities not verified'}</p>{terminal&&detail.pool_evidence_status!=='reported_only'&&<a className="button-link secondary-link" href={API_BASE+PATH+'/owner/'+encodeURIComponent(detail.id)+'/pool-receipt-photo'}>Open original Pool receipt proof</a>}</>}
          {detail.pool_tariff&&<ReceiptPrice row={detail}/>}
          {detail.pool_price_hold&&<p role="alert">{detail.pool_price_hold}</p>}
          {detail.payment_purpose==='pool'&&detail.pool_evidence_status==='held'&&!detail.pool_price_hold&&
            <p>Recheck the original payment and posted credit. Reversed or unallocated refunds cannot verify admissions.</p>}
          {detail.booking_reference&&<p>Booking: {detail.booking_reference}</p>}{detail.folio_reference&&<p>Folio: {detail.folio_reference}</p>}
          {detail.missing_reference_reason&&<p>Missing reference: {detail.missing_reference_reason}</p>}{detail.note&&<p>{detail.note}</p>}
          {detail.has_photo&&<a className="button-link secondary-link" href={photoHref(detail.id,true)}>Open receipt photo</a>}
          {detail.has_candidate_duplicate&&<p className="error-text">Possible existing payment. Review its original reference before confirming.</p>}
        </section>
        {!terminal&&<form id="payment-review-form" className="stack" onSubmit={saveDecision}>
          <label>Decision<select aria-label="Decision" value={decision.action} onChange={e=>updateDecision('action',e.target.value)}>
            <option disabled={!!detail.pool_price_hold} value="confirm_online_credit">Confirm received credit</option><option value="flag">Flag discrepancy</option><option disabled={!!detail.pool_price_hold} value="link_existing">Link existing payment</option>
          </select></label>
          {decision.action!=='flag'&&<div className="form-grid"><label>Actual credit date<input aria-label="Actual credit date" required type="date" value={decision.credit_date} onChange={e=>updateDecision('credit_date',e.target.value)}/></label>
            <label>Actual credit amount<input aria-label="Actual credit amount" type="number" min="0.01" step="0.01" required value={decision.credit_amount} onChange={e=>updateDecision('credit_amount',e.target.value)}/></label>
            <label>Receiving account<select aria-label="Receiving account" required value={decision.receiving_account_id} onChange={e=>setDecision(old=>({...old,receiving_account_id:e.target.value,destination_correction_acknowledged:false}))}><option value="">Choose the verified receiving account</option>{destinations.filter(account=>account.method===detail.method).map(account=><option key={account.id} value={account.id}>{account.friendly_label||account.name} · {account.code}</option>)}</select></label>
            <label>Actual credit reference<input aria-label="Actual credit reference" maxLength={120} required value={decision.credit_reference} onChange={e=>updateDecision('credit_reference',e.target.value)}/></label></div>}
          {decision.action!=='flag'&&destinationMismatch&&<label><input type="checkbox" required checked={decision.destination_correction_acknowledged} onChange={e=>updateDecision('destination_correction_acknowledged',e.target.checked)}/>I independently verified a different receiving account. Record the correction.</label>}
          {decision.action==='link_existing'&&<><label>Existing transaction ID<input aria-label="Existing transaction ID" type="number" min="1" step="1" required value={decision.existing_transaction_id} onChange={e=>updateDecision('existing_transaction_id',e.target.value)}/></label>
            {!!detail.existing_payment_candidates?.length&&<div className="stack">{detail.existing_payment_candidates.map(item=><button key={item.id} type="button" className={"secondary "+styles.candidate} onClick={()=>updateDecision('existing_transaction_id',String(item.id))}>Use #{item.id} • {money(item.amount)} • {item.payment_date} • {item.reference}</button>)}</div>}
            <a href="/cashflow/ledger">Open Accounting ledger</a></>}
          {detail.payment_purpose==='pool'&&decision.action!=='flag'&&<section className="card stack"><h3>Check original Pool admission receipt</h3><p>Confirm actual counts and first entry from the original receipt. Do not guess from payment time.</p><div className="form-grid"><label>Original Pool receipt number<input required value={decision.pool_original_receipt_no} onChange={e=>updateDecision('pool_original_receipt_no',e.target.value)}/></label><label>Verified paid adults<input required type="number" min="0" max="1000" step="1" value={decision.pool_verified_adults} onChange={e=>updateDecision('pool_verified_adults',e.target.value)}/></label><label>Verified paid children<input required type="number" min="0" max="1000" step="1" value={decision.pool_verified_children} onChange={e=>updateDecision('pool_verified_children',e.target.value)}/></label><label>Actual first entry (Manila)<input required type="datetime-local" step="1" value={decision.pool_first_entry_at} onChange={e=>updateDecision('pool_first_entry_at',e.target.value)}/></label><label>Original Pool receipt photo<input required type="file" accept="image/png,image/jpeg" onChange={e=>setPoolFile(e.target.files?.[0]||null)}/></label></div></section>}
          <label>{decision.action==='flag'?'Reason':'Independent credit evidence / review note'}<textarea aria-label="Review reason" required maxLength={2000} value={decision.reason} onChange={e=>updateDecision('reason',e.target.value)}/></label>
        </form>}
        {!!detail.review_history?.length&&<section className={"card "+styles.evidenceDetail}><h3>Review history</h3><ul>{detail.review_history.map(item=><li key={item.revision}>{item.action.replaceAll('_',' ')} · {item.reason} · reviewer #{item.reviewer_id}{item.receiving_account_code?' · '+item.receiving_account_code:''}</li>)}</ul></section>}
        {terminal&&<p role="status">{STATUS[detail.status]}</p>}
        {detail.pool_later_link_available&&<section className="card stack"><h3>Link posted Pool payment</h3><p>The original Pool receipt and credit are already checked. Select the matching posted payment; no new payment is created.</p>{detail.existing_payment_candidates?.some(item=>['posted','approved'].includes(item.status)&&item.method===detail.method)?<form className="stack" onSubmit={saveLaterLink}><label>Posted payment<select required value={laterCandidate} onChange={e=>setLaterCandidate(e.target.value)}><option value="">Choose the existing payment</option>{detail.existing_payment_candidates.filter(item=>['posted','approved'].includes(item.status)&&item.method===detail.method).map(item=><option key={item.id} value={item.id}>#{item.id} · {money(item.amount)} · {item.payment_date} · {item.reference}</option>)}</select></label><label>Link review note<textarea required maxLength={2000} value={laterReason} onChange={e=>setLaterReason(e.target.value)}/></label><button type="submit" disabled={busy}>Link existing posted payment</button></form>:<p role="status">No posted candidate found. Keep this credit pending until the original payment is posted.</p>}<a href="/cashflow/ledger">Open Accounting ledger</a></section>}
        {detail.verified_credit_reference&&<p className={styles.evidenceDetail}>Verified credit: {detail.verified_credit_reference}</p>}
        {detail.receiving_account_code&&<p>Receiving account: {detail.receiving_account_code}</p>}
        {detail.existing_transaction_id&&<p>Existing Accounting payment #{detail.existing_transaction_id} · <a href="/cashflow/ledger">Open ledger</a></p>}
        {detail.status==='received_pending_posting'&&<a href="/cashflow/ledger">Open Accounting ledger</a>}
      </>}
    </Drawer>}
  </div>;
}

// Recheck identity when a shared device becomes active. The header is compared
// against the authenticated actor server-side on every JSON request.
function NamedPayments({user}) {
  const [state,setState]=useState('ready');
  const sequence=useRef(0);
  const keepDraft=['ready','checking','offline'].includes(state);
  const stateRef=useRef(state);
  stateRef.current=state;
  const check=useCallback(async()=>{
    if(!['ready','checking','offline'].includes(stateRef.current))return;
    const seq=++sequence.current;
    setState('checking');
    if(document.hidden)return;
    try {
      const next=await me();
      if(seq!==sequence.current)return;
      setState(next?.id===user.id&&next.role===user.role&&!next.must_change_password?'ready':'changed');
    } catch { if(seq===sequence.current)setState('offline'); }
  },[user.id,user.role]);
  useEffect(()=>{
    const restored=event=>{if(event.persisted)void check();};
    window.addEventListener('focus',check);
    window.addEventListener('pageshow',restored);
    document.addEventListener('visibilitychange',check);
    return ()=>{++sequence.current; window.removeEventListener('focus',check);window.removeEventListener('pageshow',restored);document.removeEventListener('visibilitychange',check);};
  },[check]);
  const evidenceRequest=useCallback(async(path,init={})=>{
    try {return await request(path,{...init,headers:{...init.headers,'X-Payment-Operator':String(user.id)}});}
    catch(error){
      if(error.status===409&&error.message?.startsWith('Account changed.')){++sequence.current;setState('changed');}
      throw error;
    }
  },[user.id]);
  async function signOut(){
    ++sequence.current;setState('leaving');
    try {await logout();window.location.replace('/login');}
    catch {setState('logoutFailed');}
  }
  const messages={changed:'Account changed. Reopen payment evidence.',offline:'Could not check this account.',logoutFailed:'Sign out failed. Check the account before handing over this device.',leaving:'Signing out…',checking:'Checking account…'};
  return <>
    {state!=='ready'&&<section className="section"><p role="status">{messages[state]}</p>
      {state==='offline'&&<button type="button" onClick={check}>Check again</button>}
      {state==='changed'&&<button type="button" onClick={()=>window.location.reload()}>Reopen payment evidence</button>}
      {state==='logoutFailed'&&<button type="button" onClick={signOut}>Try signing out again</button>}
    </section>}
    {keepDraft&&<div hidden={state!=='ready'}><PaymentsWorkspace user={user} evidenceRequest={evidenceRequest} signOut={signOut} visible={state==='ready'}/></div>}
  </>;
}
export default function ReceptionPaymentsPage(){
  const {user}=useAppShell();
  return user?.id?<NamedPayments key={user.id+':'+user.role} user={user}/>:null;
}
