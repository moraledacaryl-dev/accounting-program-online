"use client";
import Link from "next/link";
import AccountingVideoPrelesson from "../../components/AccountingVideoPrelesson";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { request as api, logout } from "../../lib/api";
import { rememberTrainingAttempt } from "../../lib/training-session";
import { mastery, trainingEnabled } from "../../lib/accounting-training";
import { trainingQuestions, trainingTerms } from "../../lib/training-reference";
import { readinessReviewDate, trainingReadinessFor } from "../../lib/training-readiness.mjs";
import "./training.css";
export default function TrainingPage() {
    const [catalogue, setCatalogue] = useState(null);
    const [profile, setProfile] = useState(null);
    const [selected, setSelected] = useState(null);
    const [pathId, setPathId] = useState("role-accounting_admin");
    const [name, setName] = useState("");
    const [search, setSearch] = useState("");
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState("");
    const [tab, setTab] = useState("course");
    const [videoReady,setVideoReady]=useState(false);
    const [refresher,setRefresher]=useState("");
    const [previewKey,setPreviewKey]=useState("");
    const lessonDialog = useRef(null);
    useEffect(() => {setVideoReady(false);},[selected?.id]);
    useEffect(() => { if (selected && !lessonDialog.current?.open)
        lessonDialog.current?.showModal(); }, [selected]);
    const load = useCallback(async () => {
        if (!trainingEnabled)
            return;
        try {
            const result = await api("/training/catalogue");
            if (result.environment !== "isolated-training")
                throw new Error("This server is not the training environment.");
            setCatalogue(result);
            const me = await api("/training/me").catch(() => null);
            setProfile(me);
            if (me) {
                setName(me.learner.name);
                setPathId(me.learner.path_id || "role-" + me.learner.role);
                if (me.attempt)
                    rememberTrainingAttempt(me.attempt.id);
            }
        }
        catch (exception) {
            setError(exception.message);
        }
    }, []);
    useEffect(() => { void load(); }, [load]);
    const activePath = catalogue?.paths.find(path => path.id === (profile?.learner.path_id || pathId));
    const chosenPath = catalogue?.paths.find(path => path.id === pathId);
    const role = profile?.learner.role || chosenPath?.role || "accounting_admin";
    const readiness = trainingReadinessFor(profile?.learner.role);
    const lessons = useMemo(() => catalogue?.lessons.filter(lesson => lesson.roles.includes(role) && (!activePath || activePath.lessons.includes(lesson.id)) && `${lesson.title} ${lesson.concept} ${lesson.rule}`.toLowerCase().includes(search.toLowerCase())) || [], [catalogue, activePath, role, search]);
    const assigned = catalogue?.lessons.filter(lesson => lesson.roles.includes(role) && (!activePath || activePath.lessons.includes(lesson.id))) || [];
    const references = trainingQuestions.filter(row => row.lessons.some(id => assigned.some(lesson => lesson.id === id)) && `${row.question} ${row.answer} ${row.checklist.join(" ")}`.toLowerCase().includes(search.trim().toLowerCase()));
    const terms = trainingTerms.filter(row => `${row.term} ${row.meaning}`.toLowerCase().includes(search.trim().toLowerCase()));
    const completed = assigned.filter(lesson => mastery(profile?.history || [], lesson, profile?.learner.role || role).independent).length;
    const next = assigned.find(lesson => !mastery(profile?.history || [], lesson, profile?.learner.role || role).independent);
    async function enrol(targetPath = pathId) {
        setBusy(true);
        setError("");
        try {
            const path = catalogue?.paths.find(row => row.id === targetPath);
            if (!path)
                throw new Error("Choose your assigned duty course.");
            await api("/training/enrol", { method: "POST", body: JSON.stringify({ name, role: path.role, path_id: path.id }) });
            setSelected(null);
            await load();
        }
        catch (exception) {
            setError(exception.message);
        }
        finally {
            setBusy(false);
        }
    }
    async function start(lesson, mode) {
        setBusy(true);
        setError("");
        try {
            const result = await api("/training/start", { method: "POST", body: JSON.stringify({ lesson_id: lesson.id, mode }) });
            rememberTrainingAttempt(result.attempt_id);
            window.location.assign(result.lesson.route);
        }
        catch (exception) {
            setError(exception.message);
            setBusy(false);
        }
    }
    if (!trainingEnabled)
        return <main className="accounting-training"><h1>Open Accounting Training</h1><p>Use your resort&apos;s Accounting Training link.</p><Link href="/">Return home</Link></main>;
    return <main className="accounting-training">
    <header className="training-masthead"><Link href="/training" className="training-brand">Hidden Oasis <span>Accounting training</span></Link><span className="training-environment">TRAINING ONLY</span></header>
    {error && <div className="training-error" role="alert"><p>{error}</p><button onClick={() => void load()}>Try again</button></div>}
    {!catalogue && !error && <p role="status">Preparing your training…</p>}
    {catalogue && !profile && <section className="training-welcome">
      <h1>Accounting training</h1>
      <p>Practise your assigned tasks. Practice records do not change your live accounts.</p>
      <form onSubmit={event => { event.preventDefault(); void enrol(); }} className="training-enrol">
        <label>Your name<input autoComplete="given-name" required maxLength={80} value={name} onChange={event => setName(event.target.value)}/></label>
        <label>Your training responsibilities<select value={pathId} onChange={event => setPathId(event.target.value)}>{catalogue.paths.map(path => <option key={path.id} value={path.id}>{path.title}</option>)}</select></label><p>{chosenPath?.description}</p>
        <p>Choose the work assigned by your supervisor.</p>
        <button className="training-primary" disabled={busy}>{busy ? "Preparing…" : "Start training"}</button>
      </form>
    </section>}
    {catalogue && profile && <>
      <section className="training-overview"><div><p className="training-eyebrow">{activePath?.title || catalogue.roles[profile.learner.role]}</p><h1>Welcome back, {profile.learner.name}.</h1><p>Continue your next task below.</p></div><div className="training-progress"><strong>{completed} / {assigned.length}</strong><span>skills demonstrated independently</span><progress aria-label="Training progress" value={completed} max={Math.max(1, assigned.length)}/></div></section>
      <section className="training-next"><div><span>Your next step</span><h2>{profile.attempt?.status === "active" ? profile.lesson?.title : next?.title || "Review your training"}</h2><p>{profile.attempt?.status === "active" ? "Your saved practice is ready to continue." : "Read the task, then start practising."}</p></div>{profile.attempt?.status === "active" && profile.lesson ? <Link className="training-primary" href={profile.lesson.route}>Continue practice →</Link> : next ? <button className="training-primary" onClick={() => setSelected(next)}>Continue training →</button> : <Link className="training-primary" href="/training/assessments">Open final checks →</Link>}</section>
      {role === 'front_desk' && profile.learner.path_id === 'role-front_desk' && catalogue.orientation && <section className="training-reference" aria-label="Start Here video">
        <details><summary>Start Here: using Accounting Training</summary>
          <p>This tour shows how to find your lessons and practise. It is optional and does not count towards your assessment. Practice account names are fictional and may differ from the current live cash boxes.</p>
          <video controls playsInline preload="metadata" style={{width:"100%",maxHeight:"45vh"}} src={"/api/training/orientation-video?rev="+encodeURIComponent(catalogue.orientation.revision)} aria-label="Front Desk training navigation tutorial"/>
        </details>
      </section>}
      <p className="training-final-link"><Link href="/training/assessments">Module and duty-course final checks →</Link></p>
      {readiness && <section className="training-reference" aria-label="Live work readiness">
        <details>
          <summary>{readiness.title}</summary>
          <p className="training-eyebrow">Readiness review · {readinessReviewDate} · Owner review</p>
          <p>{readiness.note}</p>
          <p>{readiness.intro}</p>
          <ol>{readiness.steps.map(step => <li key={step}>{step}</li>)}</ol>
          <details><summary>Quick check: {readiness.question}</summary><p>{readiness.answer}</p></details>
          <p>Reading this guide does not complete a lesson or change your saved progress.</p>
        </details>
      </section>}
      <nav className="training-tabs" aria-label="Training library"><button aria-current={tab === "course" ? "page" : undefined} onClick={() => setTab("course")}>Your course</button><button aria-current={tab === "reference" ? "page" : undefined} onClick={() => setTab("reference")}>Quick reference</button><button aria-current={tab === "simulations" ? "page" : undefined} onClick={() => setTab("simulations")}>Practice sequences</button></nav>
      {role==='front_desk'&&!catalogue.breakfast_preview_unlocked&&<details className="training-example"><summary>Supervisor: breakfast preview</summary><p>Owner approval and your supervisor’s local key are required.</p><form onSubmit={async e=>{e.preventDefault();setError('');try{await api('/training/breakfast-preview/unlock',{method:'POST',headers:{'X-Training-Manager-Key':previewKey}});setPreviewKey('');await load();}catch(err){setPreviewKey('');setError(err.message);}}}><label>Supervisor key<input type="password" value={previewKey} autoComplete="off" onChange={e=>setPreviewKey(e.target.value)}/></label><button disabled={!previewKey}>Unlock breakfast preview</button></form></details>}
      <details className="training-example"><summary>Approved video library</summary><p>Watch demonstrations separately for review. Library playback does not grade your knowledge or practice.</p>
        {assigned.some(lesson=>catalogue.videos?.[lesson.id])?<><label>Demonstration<select value={refresher} onChange={event=>setRefresher(event.target.value)}><option value="">Select approved video</option>{assigned.filter(lesson=>catalogue.videos?.[lesson.id]).map(lesson=><option key={lesson.id} value={lesson.id}>{lesson.title}</option>)}</select></label>{assigned.some(lesson=>lesson.id===refresher)&&catalogue.videos?.[refresher]&&<video controls playsInline preload="metadata" style={{width:"100%",maxHeight:"45vh"}} src={"/api/training/video?lesson_id="+encodeURIComponent(refresher)+"&rev="+encodeURIComponent(catalogue.videos[refresher].revision)} aria-label="Approved refresher demonstration"/>}</>:<p>No approved demonstration videos published for this role yet.</p>}
      </details>
      {tab !== "simulations" && <label className="training-search">Find a lesson or situation<input type="search" placeholder="Try receipt, partial payment, variance…" value={search} onChange={event => setSearch(event.target.value)}/></label>}
      {tab === "reference" && <section className="training-reference" aria-label="Practical reference">
        {references.length > 0 && <><h2>Common questions and checks</h2><p>Find a quick answer or repeat a lesson.</p>{references.map(row => <details key={row.question}><summary>{row.question}</summary><p>{row.answer}</p><ol>{row.checklist.map(line => <li key={line}>{line}</li>)}</ol><div className="training-course-choices">{assigned.filter(lesson => row.lessons.includes(lesson.id)).map(lesson => <button key={lesson.id} onClick={() => setSelected(lesson)}>Review {lesson.title}</button>)}</div></details>)}</>}
        {terms.length > 0 && <details><summary>Words used in Accounting</summary><dl>{terms.map(row => <div key={row.term}><dt>{row.term}</dt><dd>{row.meaning}</dd></div>)}</dl></details>}
      </section>}
      {tab === "simulations" ? <div className="training-simulations">{catalogue.capstones.map(capstone => <section key={capstone.id}><h2>{capstone.title}</h2><p>{capstone.linked ? "Complete a workday scenario. Some colleague actions are provided for the exercise." : "Practise this sequence of tasks. Each lesson starts with its own fictional records."}</p><ol>{capstone.lessons.map(id => { const lesson = catalogue.lessons.find(row => row.id === id); const allowed = lesson.roles.includes(profile.learner.role); return <li key={id}>{allowed ? <button onClick={() => setSelected(lesson)}>{lesson.title}</button> : <span>{lesson.title} · another role</span>}</li>; })}</ol></section>)}</div> : <div className="training-lessons">{lessons.map(lesson => { const status = mastery(profile.history, lesson, profile.learner.role); return <article key={lesson.id}><span className="training-module">{lesson.module}</span><div><button className="training-lesson-title" onClick={() => setSelected(lesson)}>{lesson.title}</button><p>{tab === "reference" ? lesson.rule : lesson.concept}</p><span className="training-skill-status">{status.independent ? "Independent task passed" : status.assisted ? "Ready for independent assessment" : status.guided ? "Guided practice passed" : "Ready to learn"}</span></div><button className="training-open" onClick={() => setSelected(lesson)} aria-label={`Open ${lesson.title}`}>→</button></article>; })}{!lessons.length && <p>No matching lessons. Try a shorter word or clear the search.</p>}</div>}
      <details className="training-change"><summary>Practise another training path</summary><p>Your previous attempts stay in your history. The current practice closes when you change paths.</p><label>Responsibilities<select value={pathId} onChange={event => setPathId(event.target.value)}>{catalogue.paths.map(path => <option key={path.id} value={path.id}>{path.title}</option>)}</select></label><p>{chosenPath?.description}</p><button disabled={busy} onClick={() => void enrol()}>Use this training path</button></details>
      {profile.assignments.length > 1 && <section className="training-change"><h2>Your duty courses</h2><p>Your shared skills and earlier course results stay in your history.</p><div className="training-course-choices">{profile.assignments.map(assignment => { const path = catalogue.paths.find(row => row.id === assignment.path_id); if (!path)
            return null; const completed = catalogue.lessons.filter(lesson => path.lessons.includes(lesson.id) && mastery(profile.history, lesson, path.role).independent).length; return <button key={path.id} disabled={busy || path.id === profile.learner.path_id} onClick={() => void enrol(path.id)}>{path.title} · {completed}/{path.lessons.length}</button>; })}</div></section>}
      <footer className="training-footer"><button onClick={async () => {try {const report=await api("/training/report");const url=URL.createObjectURL(new Blob([JSON.stringify(report,null,2)],{type:"application/json"}));const anchor=document.createElement("a");anchor.href=url;anchor.download="accounting-training-progress.json";anchor.click();URL.revokeObjectURL(url);}catch(e){setError(e.message);}}}>Download my progress</button><Link href="/training/management">Trainer progress</Link><button disabled={busy} onClick={() => { setBusy(true); void logout().catch(exception => { setError(exception.message); setBusy(false); }); }}>Sign out for another employee</button></footer>
    </>}
    {selected && profile && <dialog ref={lessonDialog} onCancel={() => setSelected(null)} className="training-lesson" aria-label="Lesson overview"><button className="training-back" onClick={() => setSelected(null)}>← Back to your course</button><p className="training-eyebrow">Module {selected.module} · {catalogue.modules[selected.module]}</p><h2>{selected.title}</h2>{catalogue.videos?.[selected.id] ? <AccountingVideoPrelesson key={selected.id+catalogue.videos[selected.id].revision} lesson={selected} video={catalogue.videos[selected.id]} onReady={setVideoReady}/> : <p className="training-rule">Approved demonstration video not published yet. Guided practice is available; ask your trainer to review the workflow.</p>}<h3>Your task</h3><p>{selected.situation}</p><p className="training-rule">{selected.rule}</p><details className="training-example"><summary>Example and tips</summary><p>{selected.concept}</p><p>{selected.example}</p></details>
      <div className="training-levels">{["guided", "assisted", "independent"].map((mode, index) => { const status = mastery(profile.history, selected, profile.learner.role); const disabled = busy || (Boolean(catalogue.videos?.[selected.id]) && !videoReady) || (mode === "assisted" && !status.guided) || (mode === "independent" && (!status.guided || !status.assisted)); return <div key={mode}><strong>{index + 1}. {mode === "guided" ? "Guided practice" : mode === "assisted" ? "Try with help available" : "Independent assessment"}</strong><p>{mode === "guided" ? "Follow one highlighted action at a time." : mode === "assisted" ? "Use the situation; request a hint if needed." : "A different task, without step-by-step guidance."}</p><button className={mode === "guided" ? "training-primary" : ""} disabled={disabled} onClick={() => void start(selected, mode)}>{status[mode] ? "Repeat" : "Start"} {mode} practice</button></div>; })}</div>
      <p>Start guided practice for a step-by-step walkthrough of the actual Accounting controls.</p>
    </dialog>}
  </main>;
}
