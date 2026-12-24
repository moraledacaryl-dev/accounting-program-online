'use client';
import {useEffect,useState} from 'react';
import {request as api} from '../lib/api';
export default function AccountingVideoPrelesson({lesson,video,onReady}) {
  const [state,setState]=useState(null),[ended,setEnded]=useState(false),[answers,setAnswers]=useState({}),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const query='?lesson_id='+encodeURIComponent(lesson.id)+'&rev='+encodeURIComponent(video.revision);
  useEffect(()=>{let active=true;onReady(false);api('/training/prelesson'+query).then(x=>{if(active){setState(x);onReady(x.passed);}}).catch(e=>{if(active)setError(e.message);});return()=>{active=false;};},[query,onReady]);
  async function send(action) {
    setBusy(true);setError('');
    try {const x=await api('/training/prelesson',{method:'POST',body:JSON.stringify({lesson_id:lesson.id,revision:video.revision,action,answers:action==='check'?[answers[0]||'',answers[1]||'']:[]})});setState(x);onReady(x.passed);}
    catch(e){setError(e.message);}finally{setBusy(false);}
  }
  return <section className="training-example" aria-label="Video pre-lesson">
    <p className="training-eyebrow">Watch → Questions → Practice → Feedback</p>
    <video controls playsInline preload="metadata" style={{width:'100%',maxHeight:'45vh'}} src={'/api/training/video'+query} onEnded={()=>setEnded(true)} onError={()=>setError('Approved video is unavailable. Ask your trainer.')} aria-label={lesson.title+' demonstration'} />
    <p>Sample workflow. Your acknowledgement records your declaration, not proof of attention.</p>
    {error&&<p role="alert">{error}</p>}
    {state&&!state.acknowledged&&<button disabled={busy||!ended} onClick={()=>send('acknowledge')}>I finished watching</button>}
    {state?.acknowledged&&!state.passed&&<div><h3>Check understanding</h3>{state.questions?.map(q=><label key={q.id}>{q.prompt}<input value={answers[q.id]||''} onChange={e=>setAnswers({...answers,[q.id]:e.target.value})}/></label>)}<button disabled={busy||!answers[0]?.trim()||!answers[1]?.trim()} onClick={()=>send('check')}>Check both answers</button><p role="status">{state.feedback}</p></div>}
    {state?.passed&&<p role="status">Knowledge check passed. You may start practice.</p>}
  </section>;
}
