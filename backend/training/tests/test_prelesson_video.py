import hashlib,json
from training.curriculum import BY_ID


def test_video_acknowledgement_requires_correct_answers_and_hash(learner):
    root=learner.app.state.training_store.path.parent
    lesson='prepaid-reference'
    media=root/'approved-media';media.mkdir(exist_ok=True)
    file=media/'fixture.mp4'
    file.write_bytes(b'test-only-not-a-real-video')
    sha=hashlib.sha256(file.read_bytes()).hexdigest()
    manifest=media/'manifest.json'
    manifest.write_text(json.dumps({lesson:{'approved':True,'file':file.name,'sha256':sha}}))
    try:
        assert learner.post('/api/training/enrol',json={'name':'Fictional video learner','role':'owner'}).status_code==200
        params={'lesson_id':lesson,'rev':sha}
        p={'lesson_id':lesson,'revision':sha}
        assert learner.get('/api/training/prelesson',params=params).json().get('questions') is None
        assert learner.post('/api/training/start',json={'lesson_id':lesson}).status_code==409
        assert learner.post('/api/training/prelesson',json={**p,'action':'check','answers':['no','no']}).status_code==409
        assert len(learner.get('/api/training/video',params=params).content)==len(file.read_bytes())
        ack=learner.post('/api/training/prelesson',json={**p,'action':'acknowledge'}).json()
        assert len(ack['questions'])==2 and not ack['passed']
        wrong=learner.post('/api/training/prelesson',json={**p,'action':'check','answers':['yes','yes']}).json()
        assert not wrong['passed']
        correct=learner.post('/api/training/prelesson',json={**p,'action':'check','answers':['no','no']}).json()
        assert correct['passed']
        assert learner.post('/api/training/start',json={'lesson_id':lesson}).status_code==200
        file.write_bytes(b'changed-test-bytes')
        assert learner.get('/api/training/video',params=params).status_code==404
    finally:
        manifest.unlink(missing_ok=True);file.unlink(missing_ok=True)


def test_owner_dashboard_video_owner_only_and_gates_questions(learner):
    root=learner.app.state.training_store.path.parent
    lesson='owner-overview'
    media=root/'approved-media';media.mkdir(exist_ok=True)
    file=media/'dashboard-fixture.mp4';file.write_bytes(b'dashboard-training-test')
    sha=hashlib.sha256(file.read_bytes()).hexdigest()
    manifest=media/'manifest.json'
    manifest.write_text(json.dumps({lesson:{'approved':True,'file':file.name,'sha256':sha}}))
    try:
        assert learner.post('/api/training/enrol',json={'name':'Dashboard employee','role':'accounting_admin'}).status_code==200
        assert learner.get('/api/training/video',params={'lesson_id':lesson,'rev':sha}).status_code==403
        assert learner.post('/api/training/enrol',json={'name':'Dashboard owner','role':'owner'}).status_code==200
        p={'lesson_id':lesson,'revision':sha}
        assert learner.post('/api/training/start',json={'lesson_id':lesson}).status_code==409
        ack=learner.post('/api/training/prelesson',json={**p,'action':'acknowledge'}).json()
        assert 'food and labor' in ack['questions'][1]['prompt']
        assert not learner.post('/api/training/prelesson',json={**p,'action':'check','answers':['no','yes']}).json()['passed']
        assert learner.post('/api/training/prelesson',json={**p,'action':'check','answers':['no','no']}).json()['passed']
        assert learner.post('/api/training/start',json={'lesson_id':lesson}).status_code==200
    finally:
        manifest.unlink(missing_ok=True);file.unlink(missing_ok=True)
