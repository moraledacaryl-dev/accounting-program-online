import hashlib,json
from training.curriculum import BREAKFAST_PREVIEW_ID,LESSONS,VERSION
from training.scenarios import values
from training.curriculum import BREAKFAST_PREVIEW


def test_reception_preview_requires_owner_video_supervisor_key_and_saved_daily_allowance(learner):
    root=learner.app.state.training_store.path.parent
    key=(root/'manager-key').read_text().strip()
    unlock='/api/training/breakfast-preview/unlock';start='/api/training/start'
    assert learner.post('/api/training/enrol',json={'name':'Fictional reception','role':'front_desk'}).status_code==200
    before=learner.get('/api/training/catalogue').json()
    assert before['version']==VERSION and len(before['lessons'])==len(LESSONS)
    assert BREAKFAST_PREVIEW_ID not in [x['id'] for x in before['lessons']]
    assert learner.post(unlock,headers={'x-training-manager-key':key}).status_code==409
    media=root/'approved-media';media.mkdir(exist_ok=True)
    file=media/'reception-fixture.mp4';file.write_bytes(b'fixture-only-caption-placeholder');sha=hashlib.sha256(file.read_bytes()).hexdigest()
    manifest=media/'manifest.json';manifest.write_text(json.dumps({BREAKFAST_PREVIEW_ID:{'approved':True,'file':file.name,'sha256':sha}}))
    try:
        assert learner.post(unlock,headers={'x-training-manager-key':'wrong'}).status_code==403
        assert learner.post(start,json={'lesson_id':BREAKFAST_PREVIEW_ID}).status_code==403
        assert learner.post('/api/training/enrol',json={'name':'Fictional cashier','role':'cashier'}).status_code==200
        assert learner.post(unlock,headers={'x-training-manager-key':key}).status_code==403
        assert learner.get('/api/training/video',params={'lesson_id':BREAKFAST_PREVIEW_ID,'rev':sha}).status_code==403
        assert learner.post('/api/training/enrol',json={'name':'Fictional reception','role':'front_desk'}).status_code==200
        assert learner.post(unlock,headers={'x-training-manager-key':key}).json()['unlocked']
        cat=learner.get('/api/training/catalogue').json();assert cat['breakfast_preview_unlocked'];assert len(cat['lessons'])==len(LESSONS)+1
        assert cat['lessons'][:-1]==before['lessons']
        params={'lesson_id':BREAKFAST_PREVIEW_ID,'revision':sha}
        assert learner.post(start,json={'lesson_id':BREAKFAST_PREVIEW_ID}).status_code==409
        assert learner.post('/api/training/prelesson',json={**params,'action':'check','answers':['no','no']}).status_code==409
        assert learner.post('/api/training/prelesson',json={**params,'action':'acknowledge'}).status_code==200
        assert not learner.post('/api/training/prelesson',json={**params,'action':'check','answers':['yes','no']}).json()['passed']
        assert learner.post('/api/training/prelesson',json={**params,'action':'check','answers':['no','no']}).json()['passed']
        result=learner.post(start,json={'lesson_id':BREAKFAST_PREVIEW_ID});assert result.status_code==200,result.text
        assert result.json()['lesson']['route']=='/bookings/551'
        learner.headers['x-training-attempt']=result.json()['attempt_id'];learner.headers['x-csrf-token']=learner.cookies.get('accounting_training_csrf')
        v=values(BREAKFAST_PREVIEW);base='/api/breakfast/allowances/551/'
        yesterday=learner.get(base+v['previous_morning']);assert yesterday.status_code==200,yesterday.text
        assert yesterday.json()['included_count']==3 and yesterday.json()['included_remaining']==2 and yesterday.json()['used_slots']==[1]
        assert learner.get(base+v['date']).json()['confirmed'] is False
        assert learner.put(base+v['arrival'],json={'included_count':2,'confirmed':True}).status_code==403
        assert learner.get('/api/breakfast/service/allowances/'+v['date']).status_code==403
        assert learner.put(base+v['date'],json={'included_count':4,'confirmed':True}).status_code==400
        assert learner.post('/api/training/check',json={'answer':'no'}).json()['passed'] is False
        r=learner.put(base+v['date'],json={'included_count':2,'confirmed':True});assert r.status_code==200,r.text
        assert r.json()['configured'] is True and r.json()['included_remaining']==2
        assert learner.put(base+v['date'],json={'included_count':2,'confirmed':True}).status_code==200
        assert learner.get(base+v['previous_morning']).json()==yesterday.json()
        assert learner.post('/api/training/check',json={'answer':'no'}).json()['passed'] is True
        file.write_bytes(b'unapproved-replacement')
        assert not learner.get('/api/training/catalogue').json()['breakfast_preview_unlocked']
        assert learner.get(base+v['date']).status_code==403
    finally:
        manifest.unlink(missing_ok=True);file.unlink(missing_ok=True)


def test_checked_out_checkout_morning_fixture_and_eligibility(application,tmp_path):
    from datetime import date
    from sqlalchemy.orm import Session
    from app.services.breakfast_entitlement import ConfirmAllowance,confirm,eligible_booking,state
    from app.models.entities import Booking,BreakfastAllowance
    from training.scenarios import prepare,engine_for,verify
    import uuid
    root=application.state.training_store.path.parent
    path=root/f'attempt-{uuid.uuid4()}.sqlite'
    prepare(path,BREAKFAST_PREVIEW,'front_desk','independent')
    engine=engine_for(path)
    try:
        with Session(engine) as db:
            v=values(BREAKFAST_PREVIEW,'independent');booking=db.get(Booking,v['booking'])
            assert booking.status=='checked_out'
            assert eligible_booking(booking,date.fromisoformat(v['date']))
            assert not eligible_booking(booking,date.fromisoformat(v['arrival']))
            assert not eligible_booking(booking,date.fromisoformat(v['previous_morning']))
            new=confirm(db,booking.id,date.fromisoformat(v['date']),ConfirmAllowance(included_count=1,confirmed=True),'training_actor')
            assert new['included_remaining']==1 and new['service_date']==v['date']
            before=db.query(BreakfastAllowance).filter_by(service_date=v['previous_morning']).one()
            assert state(db,before)['included_remaining']==2
            assert verify(db,BREAKFAST_PREVIEW,'independent')[0]
    finally:
        engine.dispose();path.unlink(missing_ok=True)
