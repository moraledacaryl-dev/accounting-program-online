from test_owner_account_setup import ctx
from app.models.entities import FinancialAccount,MoneyTransaction,AccountTransfer,JournalEntry,CashReconciliation
from app.models.historical_cash_evidence import HistoricalCashEvidence as Evidence
P='/api/historical-cash-evidence'
def h(uid):return {'X-Historical-Cash-Operator':str(uid)}
def source(ref='FIXTURE-R1',**extra):
    return {'source_ref':ref,'source_date':'2025-01-01','kind':'expense_candidate','amount':'125.00',
      'source_account':'Historical fictional cash','destination':'Unmapped','source_category':'Supplies',
      'source_note':'Fictional source','hold_reason':'Account not established','source_link':'https://docs.google.com/spreadsheets/d/FICT/edit',**extra}
def test_stage_retry_conflict_and_no_ledger_effect(ctx):
    db,state,client=ctx
    before=[(a.id,a.current_balance,a.opening_balance) for a in db.query(FinancialAccount).all()]
    r=client.post(P+'/stage',headers=h(1),json={'rows':[source(),source('FIXTURE-R2',kind='transfer_candidate')]})
    assert r.status_code==200,r.text
    assert r.json()=={'created':2,'already_staged':0,'ledger_state':'not_posted'}
    replay=client.post(P+'/stage',headers=h(1),json={'rows':[source(amount='125.0')]})
    assert replay.json()['already_staged']==1
    conflict=client.post(P+'/stage',headers=h(1),json={'rows':[source('FIXTURE-R3'),source(amount='126')]})
    assert conflict.status_code==409
    assert db.query(Evidence).count()==2
    listing=client.get(P+'/',headers=h(1));assert listing.status_code==200
    row=listing.json()['rows'][0]
    assert row['source']['amount']=='125.00' and row['ledger_state']=='not_posted'
    body={'decision':'evidence_checked','reason':'Fictional source read','content_hash':row['content_hash']}
    reviewed=client.post(P+'/'+str(row['id'])+'/review',headers=h(1),json=body)
    assert reviewed.status_code==200,reviewed.text
    assert reviewed.json()['review_decision']=='evidence_checked'
    assert client.post(P+'/'+str(row['id'])+'/review',headers=h(1),json=body).status_code==200
    assert client.post(P+'/'+str(row['id'])+'/review',headers=h(1),json={**body,'decision':'held'}).status_code==409
    assert [(a.id,a.current_balance,a.opening_balance) for a in db.query(FinancialAccount).all()]==before
    assert all(db.query(t).count()==0 for t in (MoneyTransaction,AccountTransfer,JournalEntry,CashReconciliation))
def test_owner_and_operator_scope(ctx):
    db,state,client=ctx
    assert client.get(P+'/',headers=h(2)).status_code==409
    for role_id in (2,3):
        state['id']=role_id
        assert client.get(P+'/',headers=h(role_id)).status_code==403
        assert client.post(P+'/stage',headers=h(role_id),json={'rows':[source()]}).status_code==403
    assert db.query(Evidence).count()==0
def test_no_post_inputs_bad_sources_and_multiple_conflict(ctx):
    db,state,client=ctx
    for row in [source(auto_post_accounting=True),source(financial_account_id=21),source(source_link='http://bad.example'),source(amount='-3'),source(amount='1.999')]:
        assert client.post(P+'/stage',headers=h(1),json={'rows':[row]}).status_code==422
    assert client.post(P+'/stage',headers=h(1),json={'rows':[source(),source(amount='126')]}).status_code==409
    assert db.query(Evidence).count()==0
