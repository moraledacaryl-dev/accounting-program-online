import assert from 'node:assert/strict';
import {test} from 'node:test';
import {trainingReadinessFor, readinessReviewDate} from '../lib/training-readiness.mjs';
test('all existing role paths receive non-actionable guidance; unknown roles denied',()=>{
  for(const role of ['front_desk','cashier','accounting_admin','manager','auditor','owner']){
    const guide=trainingReadinessFor(role);
    assert.ok(guide.title && guide.steps.length>0 && guide.answer);
    assert.match(guide.note, /fictional local records/);
    for(const step of guide.steps)assert.doesNotMatch(step,/https?:\/\//);
  }
  for(const role of [null,undefined,'staff','admin','__proto__','constructor','toString'])assert.equal(trainingReadinessFor(role),null);
  assert.equal(readinessReviewDate,'29 December 2026');
});
test('only owner guide contains setup and evidence-only actions',()=>{
  for(const role of ['front_desk','cashier','accounting_admin','manager','auditor']){
    assert.doesNotMatch(trainingReadinessFor(role).steps.join(' '),/Save scope review|Account identity setup|Stage evidence only/);
  }
  const owner=trainingReadinessFor('owner').steps.join(' ');
  assert.match(owner,/Save scope review records intent only; it does not grant access/);
  assert.match(owner,/Evidence checked is still not posted/);
});
test('staff stays held and reception separates pool visitor types',()=>{
  for(const role of ['front_desk','cashier'])assert.match(trainingReadinessFor(role).intro,/were not enabled for named staff/);
  const front=trainingReadinessFor('front_desk').steps.join(' ');
  assert.match(front,/Staying guests have complimentary pool access. Outside day visitors pay admission/);
  assert.match(front,/Security entrance counts are separate/);
  assert.match(front,/never edit a guard’s record/);
  assert.doesNotMatch(trainingReadinessFor('cashier').steps.join(' '),/Security entrance counts/);
});

test('newer source guidance separates count submission from independent review without claiming activation',()=>{
  for(const role of ['front_desk','cashier']){
    const text=trainingReadinessFor(role).steps.join(' ');
    assert.match(text,/once your supervisor confirms the release and your access/);
    assert.match(text,/Saving a count does not approve or close it/);
    assert.match(text,/different authorized named user in Approvals/);
  }
  for(const role of ['accounting_admin','manager','auditor']){
    const text=trainingReadinessFor(role).steps.join(' ');
    assert.match(text,/once that release and access are confirmed/);
    assert.match(text,/different authorized named user may review or close/);
    assert.match(text,/previous review no longer applies/);
  }
  const owner=trainingReadinessFor('owner').steps.join(' ');
  assert.match(owner,/Before distributing instruction for the newer Accounting source/);
  assert.match(owner,/replacing the count invalidates its previous review/);
});

test('only owner readiness explains newer complete-day evidence holds',()=>{
  const owner=trainingReadinessFor('owner').steps.join(' ');
  assert.match(owner,/after the release and assigned access are verified/);
  assert.match(owner,/Other \(non-Pool\) receipt remains excluded only while its original checked report is still valid/);
  assert.match(owner,/linked correction the next day, hold the day’s proof for review/);
  assert.match(owner,/instead of keeping the old total or showing zero/);
  assert.match(owner,/An unrelated receipt is not a linked correction/);
  for(const role of ['front_desk','cashier','accounting_admin','manager','auditor'])assert.doesNotMatch(trainingReadinessFor(role).steps.join(' '),/complete-day Pool receipt review/);
});
